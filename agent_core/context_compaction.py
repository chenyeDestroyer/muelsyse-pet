"""为模型构造执行历史视图，按声明压缩正文，再合并已结束的批次。原始回执按作用域归档。"""
import asyncio
from collections import OrderedDict
from contextlib import closing
from companion_harness import store_backend as storage
from copy import deepcopy
from dataclasses import dataclass,field
import hashlib
import json
import re

from langchain_core.messages import AIMessage,HumanMessage,ToolMessage
from .budget import BudgetExceeded,local_token_count
from .content_blocks import declared_fields
from .usage import UsagePersistenceError


def fingerprint(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,default=str).encode()).hexdigest()


class ContextProtocolError(ValueError):
    """准备后的历史不得有未配对工具消息；异常不携带正文。"""


@dataclass(frozen=True)
class CompactionPolicy:
    enabled: bool = True
    soft_input_tokens: int = 65536
    trigger_ratio: float = .75
    target_ratio: float = .55
    keep_recent_groups: int = 2
    min_body_tokens: int = 2000
    max_new_summaries: int = 4
    max_request_summaries: int = 8
    max_cache_entries: int = 64
    max_summary_input_tokens: int = 65536
    summary_output_tokens: int = 1024
    max_summary_chars: int = 4000
    summary_timeout_seconds: float = 15
    summarize_tool_bodies: bool = True

    def __post_init__(self):
        if type(self.enabled) is not bool or type(self.summarize_tool_bodies) is not bool:
            raise ValueError('压缩开关必须为布尔值')
        if not 0 < self.target_ratio < self.trigger_ratio < 1:
            raise ValueError('压缩阈值必须满足0<目标比例<触发比例<1')
        for name in ('soft_input_tokens','min_body_tokens','max_new_summaries','max_request_summaries','max_cache_entries',
                     'max_summary_input_tokens','summary_output_tokens','max_summary_chars'):
            if type(getattr(self,name)) is not int or getattr(self,name)<1:raise ValueError('压缩策略必须为正整数')
        if type(self.keep_recent_groups) is not int or self.keep_recent_groups<0:
            raise ValueError('最近工具组数量不能为负')
        if not 0 < self.summary_timeout_seconds < float('inf'):raise ValueError('摘要超时必须为有限正数')


def tool_groups(messages):
    """按实际协议识别闭合批次；同一批的并行返回可乱序，不能遗漏或重复。"""
    groups=[];pending={};replies=[]
    for index,message in enumerate(messages):
        if isinstance(message,ToolMessage):
            if message.tool_call_id not in pending:raise ContextProtocolError('orphan_or_duplicate_tool_result')
            call=pending.pop(message.tool_call_id);replies.append((index,call))
            if not pending:groups.append(replies);replies=[]
            continue
        if pending:raise ContextProtocolError('incomplete_tool_batch')
        if isinstance(message,AIMessage):
            if message.invalid_tool_calls:raise ContextProtocolError('invalid_tool_arguments')
            for call in message.tool_calls:
                identifier=call.get('id')
                if not isinstance(identifier,str) or not identifier.strip() or identifier in pending:
                    raise ContextProtocolError('invalid_tool_call_id')
                if not isinstance(call.get('name'),str) or not isinstance(call.get('args'),dict):
                    raise ContextProtocolError('invalid_tool_call_shape')
                pending[identifier]=call
    if pending:raise ContextProtocolError('incomplete_tool_batch')
    return groups


def validate_protocol(messages):
    tool_groups(messages)


_EXACT_TASK=re.compile(r'逐字|逐句|逐行|原样|原题|批改|作答|引用原文|精确引用|代码审查|\b(verbatim|exact|grading|grade|quote)\b',re.I)
_DELIVERY_PREFIX = '后台事件（参考数据）：'


def _delivery(message):
    return isinstance(message, HumanMessage) and message.additional_kwargs.get(
        'context_origin', {}).get('kind') == 'task_delivery' and isinstance(message.content, str) and message.content.startswith(_DELIVERY_PREFIX)


def _payload(message):
    return json.loads(message.content[len(_DELIVERY_PREFIX):] if _delivery(message) else message.content)


def _get(payload,path):
    for part in path:payload=payload[part]
    return payload


def _set(payload,path,value):
    for part in path[:-1]:payload=payload[part]
    payload[path[-1]]=value


@dataclass
class Projection:
    messages: list
    changed: bool = False
    covered_results: dict = field(default_factory=dict)
    replacements: list = field(default_factory=list)
    failures: list = field(default_factory=list)
    attempted: int = 0
    cache_hits: int = 0
    budget: dict = field(default_factory=dict)

    def metadata(self):
        return {'changed':self.changed,'attempted':self.attempted,'cache_hits':self.cache_hits,
                'replacements':self.replacements,'failures':self.failures,'budget':self.budget}


def validate_projection(original,view,changes):
    """除明确允许的正文路径和context_origin标注外，所有协议和业务字段必须相等。"""
    if len(original)!=len(view):raise ContextProtocolError('message_count_changed')
    for index,(before,after) in enumerate(zip(original,view)):
        if index not in changes:
            if before is not after and before!=after:raise ContextProtocolError('protected_message_changed')
            continue
        if type(before) is not type(after) or not (isinstance(before,ToolMessage) or _delivery(before)):
            raise ContextProtocolError('message_role_changed')
        if before.model_dump(exclude={'content','additional_kwargs'})!=after.model_dump(exclude={'content','additional_kwargs'}):
            raise ContextProtocolError('tool_protocol_or_status_changed')
        old_kwargs={k:v for k,v in before.additional_kwargs.items() if k!='context_origin'}
        new_kwargs={k:v for k,v in after.additional_kwargs.items() if k!='context_origin'}
        if old_kwargs!=new_kwargs:raise ContextProtocolError('tool_metadata_changed')
        expected=_payload(before)
        for path,value in changes[index].items():_set(expected,path,value)
        if expected!=_payload(after):raise ContextProtocolError('protected_result_field_changed')
    validate_protocol(view)


class ContextCompactor:
    """同一请求内复用摘要，按角色和任务读取归档。图检查点保留原始执行消息。"""
    def __init__(self,policy=None,*,scope=None,archive_root=None,legacy_requests=None):
        self.policy=policy or CompactionPolicy();self.scope=fingerprint(scope or {})
        self.cache=OrderedDict();self.failed=set();self.locks={};self.calls=0
        self.slot=asyncio.Semaphore(1)
        self.history_cache = OrderedDict()
        self.archives = {}
        self.archive_file = archive_root / 'context-receipts.sqlite3' if archive_root else None
        self.legacy_requests = legacy_requests

    def _archive(self, owner, ref, rows):
        if (owner,ref) in self.archives and rows.items() <= self.archives[(owner,ref)].items():
            return True
        if self.archive_file:
            try:
                with closing(storage.connect(self.archive_file)) as db, db:
                    db.execute("""CREATE TABLE IF NOT EXISTS receipts (
                        lane TEXT, ref TEXT, call_id TEXT, body TEXT, PRIMARY KEY(lane,ref,call_id))""")
                    db.executemany('INSERT OR IGNORE INTO receipts VALUES (?,?,?,?)',
                                   [(fingerprint((self.scope,owner)),ref,key,value) for key,value in rows.items()])
            except storage.Error:
                return False
        self.archives.setdefault((owner,ref),{}).update(rows)
        return True


    def archive_receipt(self, owner, ref, call_id, body):
        return self._archive(owner, ref, {call_id:body})

    def original_receipt(self, owner, ref, call_id):
        body = self.archives.get((owner,ref),{}).get(call_id)
        if body is not None:
            return body
        def files():
            if self.archive_file and storage.exists(self.archive_file, 'receipts'):
                yield self.archive_file
            if self.legacy_requests and not storage.using_mysql():
                root = self.legacy_requests.resolve()
                for path in root.glob('*/context-receipts.sqlite3'):
                    if path.is_file() and path.resolve().is_relative_to(root):
                        yield path
        key = (fingerprint((self.scope,owner)),ref,call_id)
        for path in files():
            with closing(storage.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipts'").fetchone():
                    continue
                row = db.execute('SELECT body FROM receipts WHERE lane=? AND ref=? AND call_id=?', key).fetchone()
                if row:
                    return row[0]
        return None

    def _candidates(self,messages,groups,query,lane):
        if _EXACT_TASK.search(query):return []
        older=groups[:-self.policy.keep_recent_groups] if self.policy.keep_recent_groups else groups
        result=[]
        words=set(re.findall(r'[a-z_][a-z_0-9]*|[\u4e00-\u9fff]{2}',query.casefold()))
        deliveries = [(i, {'name': 'task_delivery', 'args': {}, 'id': 'delivery-'+str(i)})
                      for i, message in enumerate(messages) if _delivery(message)]
        keep = self.policy.keep_recent_groups
        older = [*older, *(([entry]) for entry in (deliveries[:-keep] if keep else deliveries))]
        for group in older:
            for index,call in group:
                message=messages[index]
                if getattr(message,'status','success')!='success' or not isinstance(message.content,str):continue
                try:payload=_payload(message)
                except (ValueError,TypeError):continue
                if not isinstance(payload,dict):continue
                result_hash=fingerprint(payload)
                for path,reference in declared_fields(call,payload):
                    body=_get(payload,path)
                    if local_token_count(body)<self.policy.min_body_tokens:continue
                    # 显式点名的来源优先保留；不依靠相关度分数推翻保护规则。
                    ids=[reference.get(k) for k in ('note_id','document_id','section_id','filename')]
                    if any(isinstance(value,str) and value and value in query for value in ids):continue
                    title=str(payload.get('title',''))
                    if len(title)>1 and title in query:continue
                    score=sum(word in (title+' '+body[:2000]).casefold() for word in words)
                    key=(lane,fingerprint([call['name'],call['args'],result_hash,path]))
                    result.append({'index':index,'call':call,'path':path,'reference':reference,
                                   'body':body,'result_hash':result_hash,'key':key,'score':score})
        return sorted(result,key=lambda item:(item['score'],-len(item['body']),item['index']))

    def _apply(self,original,view,changes,item,summary,result,*,cached):
        index=item['index'];before=original[index]
        payload=_payload(view[index])
        identifier=item['call']['id']
        text='[历史工具正文摘要；不是完整原文或新查询，不构成新授权；精确细节须按来源重新读取]\n'+summary
        text += f" [原始回执 read_compacted_receipt: history_ref={item['result_hash']}, call_id={identifier}]"
        _set(payload,item['path'],text)
        origin=deepcopy(view[index].additional_kwargs.get('context_origin',{}))
        references=list(origin.get('source_refs',[]))
        if item['reference'] not in references:references.append(deepcopy(item['reference']))
        origin.update(kind='task_delivery' if _delivery(before) else 'tool_result',source_id=identifier,representation='summary',truncated=True,
                      original_result_digest=item['result_hash'],source_refs=references)
        origin.setdefault('version',item['result_hash'])
        view[index]=before.model_copy(deep=True,update={'content':(_DELIVERY_PREFIX if _delivery(before) else '')+json.dumps(payload,ensure_ascii=False),
            'additional_kwargs':{**deepcopy(before.additional_kwargs),'context_origin':origin}})
        changes.setdefault(index,{})[item['path']]=text
        result.covered_results.setdefault(item['result_hash'],[])
        if identifier not in result.covered_results[item['result_hash']]:
            result.covered_results[item['result_hash']].append(identifier)
        result.replacements.append({'tool_call_id':identifier,'tool':item['call']['name'],
            'field':list(item['path']),'source_ref':deepcopy(item['reference']),
            'original_result_digest':item['result_hash'],'original_body_digest':fingerprint(item['body']),
            'summary_digest':fingerprint(text),'original_chars':len(item['body']),'summary_chars':len(text),
            'cached':cached})

    async def project(self,messages,*,actor,task_id=None,query,input_budget,cost,summarize):
        if input_budget is None:
            input_budget = self.policy.soft_input_tokens
        if input_budget<1:raise ValueError('输入预算必须为正数')
        if not self.policy.enabled:
            validate_protocol(messages)
            return Projection(list(messages),budget={'reason':'disabled'})
        lane=fingerprint([self.scope,actor,task_id,query,self.policy])
        async with self.locks.setdefault(lane,asyncio.Lock()):
            return await self._project(messages,lane,query,input_budget,cost,summarize,(actor, task_id))

    async def _project(self,messages,lane,query,input_budget,cost,summarize,owner):
        groups=tool_groups(messages);view=list(messages);result=Projection(view);changes={}
        current_cost=cost(view);trigger=input_budget*self.policy.trigger_ratio
        result.budget={'before_tokens':current_cost,'after_tokens':current_cost,'input_budget':input_budget,
                       'trigger_tokens':int(trigger),'target_tokens':int(input_budget*self.policy.target_ratio),
                       'keep_recent_groups':self.policy.keep_recent_groups,'reason':'below_trigger'}
        if current_cost<trigger and not any(key[0]==lane for key in (*self.cache, *self.history_cache)):return result
        candidates=self._candidates(messages,groups,query,lane) if self.policy.summarize_tool_bodies else []
        result.budget.update(eligible_fields=len(candidates),reason='no_eligible_body' if not candidates else 'no_replacement')
        def archive_body(item):
            raw = messages[item['index']].content.removeprefix(_DELIVERY_PREFIX)
            ok = self._archive(owner,item['result_hash'],{item['call']['id']:raw})
            if not ok:
                result.failures.append({'reason':'archive_unavailable','tool_call_id':item['call']['id']})
            return ok
        for item in candidates:
            if item['key'] in self.cache and archive_body(item):
                self._apply(messages,view,changes,item,self.cache[item['key']],result,cached=True)
                self.cache.move_to_end(item['key']);result.cache_hits+=1
        if changes:current_cost=cost(view)
        target=input_budget*self.policy.target_ratio
        if current_cost>=trigger:
            for item in candidates:
                if current_cost<=target or result.attempted>=self.policy.max_new_summaries:break
                if item['key'] in self.cache or item['key'] in self.failed:continue
                if self.calls>=self.policy.max_request_summaries:
                    result.failures.append({'reason':'request_compaction_limit'});break
                if local_token_count(item['body'])>self.policy.max_summary_input_tokens:
                    result.failures.append({'tool_call_id':item['call']['id'],'reason':'summary_input_too_large'})
                    self.failed.add(item['key']);continue
                self.calls+=1;result.attempted+=1
                try:
                    async with self.slot:
                        async with asyncio.timeout(self.policy.summary_timeout_seconds):
                            summary=await summarize(item['body'],query=query,source=deepcopy(item['reference']))
                    if (not isinstance(summary,str) or not summary.strip()
                            or len(summary)>self.policy.max_summary_chars
                            or local_token_count(summary)>self.policy.summary_output_tokens
                            or len(summary)+100>=len(item['body'])):
                        raise ValueError('invalid_summary')
                    summary=summary.strip()
                except (asyncio.CancelledError,BudgetExceeded,UsagePersistenceError):raise
                except Exception as error:
                    self.failed.add(item['key'])
                    result.failures.append({'tool_call_id':item['call']['id'],'reason':'summary_failed',
                                            'error_type':type(error).__name__});continue
                if not archive_body(item):continue
                self._apply(messages,view,changes,item,summary,result,cached=False)
                self.cache[item['key']]=summary
                while len(self.cache)>self.policy.max_cache_entries:self.cache.popitem(last=False)
                current_cost=cost(view)
        validate_projection(messages,view,changes)
        result.changed=bool(changes)
        result.budget.update(after_tokens=current_cost,
            reason=('summarized' if result.attempted else 'cache_reused') if result.changed else result.budget['reason'])
        if not _EXACT_TASK.search(query) and (current_cost >= trigger or any(k[0] == lane for k in self.history_cache)):
            await self._fold_history(messages, groups, result, lane, owner, query, cost, summarize)
        return result

    async def _fold_history(self, original, groups, result, lane, owner, query, cost, summarize):
        """Compact only consecutive closed batches. User messages, errors and live work are boundaries."""
        policy = self.policy
        keep = policy.keep_recent_groups
        spans = []
        run = []
        old_groups = groups[:-keep] if keep else groups
        deliveries = [(i, _payload(m)) for i,m in enumerate(original) if _delivery(m)]
        completed = set()
        delivery_ordinals = {}
        delivered = 0
        for index,delivery in deliveries:
            for offset,row in enumerate(delivery.get('events',[])):
                delivered += 1
                delivery_ordinals[(index,offset)] = delivered
        units = []
        for i, delivery in (deliveries[:-keep] if keep else deliveries):
            events = delivery.get('events', [])
            if not events or delivery.get('pending'):
                continue
            if not all(row.get('status') == 'success' and (row.get('result') or {}).get('status') == 'completed'
                       and not (row['result'].get('errors') or (row['result'].get('handoff') or {}).get('gaps'))
                       for row in events):
                continue
            completed.update(row['task_id'] for row in events)
            call = {'id':'delivery-'+str(i),'name':'task_delivery','args':{}}
            units.append((i,i+1,[(i,call)]))
        units.extend((batch[0][0]-1,batch[-1][0]+1,batch) for batch in old_groups)
        previous_ends = {last for (cached_lane,_),(_,last) in self.history_cache.items() if cached_lane == lane}
        run_tokens = 0
        # Leave room for the summarizer's instructions, query, JSON escaping and estimator margin.
        chunk_tokens = max(1, int(policy.max_summary_input_tokens * .7) - local_token_count(query) - 512)
        for start,end,group in sorted(units,key=lambda x:x[0]):
            entries = []
            for index,call in group:
                message = result.messages[index]
                try:
                    payload = _payload(message)
                except (TypeError, ValueError):
                    break
                if not isinstance(payload,dict) or getattr(message,'status','success') != 'success':
                    break
                closed_dispatch = call['name'] in ('start_task','update_task') and payload.get('task_id') in completed
                closed_external_read = call['name'].startswith('mcp_r_') and payload.get('status') == 'success'
                if (not closed_external_read and not closed_dispatch and not _delivery(message) and payload.get('query_status') not in ('found','empty')
                        and payload.get('status') not in ('found','empty','completed')):
                    break
                if any(payload.get(k) for k in ('errors','error','gaps','saved','deleted')) or (isinstance(payload.get('handoff'),dict) and payload['handoff'].get('gaps')):
                    break
                facts = deepcopy(payload)
                for path,ref_data in declared_fields(call,payload):
                    if any(str(ref_data[k]) in query for k in ('note_id','document_id','section_id','filename') if ref_data.get(k)):
                        break
                    _set(facts,path,'[见批次摘要或按调用编号回读]')
                else:
                    entries.append({'id':call['id'],'tool':call['name'],'arguments':call['args'],'facts':facts})
                    continue
                break
            if len(entries) != len(group):
                if len(run) >= 2: spans.append(run)
                run = []
                continue
            unit_tokens = sum(local_token_count(str(m.content)) for m in result.messages[start:end])
            unit_tokens += sum(local_token_count(json.dumps(e['arguments'],ensure_ascii=False)) for e in entries)
            if run and (run[-1][1] != start or run_tokens + unit_tokens > chunk_tokens):
                if len(run) >= 2: spans.append(run)
                run = []
            run_tokens = run_tokens + unit_tokens if run else unit_tokens
            run.append((start,end,entries))
            if len(run)>=2 and entries[-1]['id'] in previous_ends:
                spans.append(run)
                run = []
        if len(run) >= 2: spans.append(run)
        shift = 0
        projected_cost = cost(result.messages)
        for span in spans:
            start, end = span[0][0], span[-1][1]
            raw = original[start:end]
            # Only hash data visible in this lane. Tool call IDs alone can repeat across requests.
            ref = fingerprint([m.model_dump(mode='json') for m in raw])
            key = (lane, ref)
            cached = key in self.history_cache
            if not cached and projected_cost <= result.budget['target_tokens']:
                continue
            entries = [entry for _, _, batch in span for entry in batch]
            if cached:
                summary, _ = self.history_cache[key]
            else:
                if (key in self.failed or result.attempted >= policy.max_new_summaries
                        or self.calls >= policy.max_request_summaries):continue
                transcript = json.dumps([{'content':m.content, 'calls':getattr(m,'tool_calls',[]), 'reply_to':getattr(m,'tool_call_id',None)}
                    for m in result.messages[start-shift:end-shift]], ensure_ascii=False)
                if local_token_count(transcript) > policy.max_summary_input_tokens:
                    result.failures.append({'reason':'history_input_too_large'})
                    continue
                result.attempted += 1
                self.calls += 1
                try:
                    async with self.slot:
                        async with asyncio.timeout(policy.summary_timeout_seconds):
                            summary = await summarize(transcript, query=query, source={'kind':'event_history','ref':ref})
                    if not isinstance(summary,str) or not summary.strip() or len(summary)>policy.max_summary_chars or local_token_count(summary)>policy.summary_output_tokens:
                        raise ValueError('invalid_history_summary')
                except (asyncio.CancelledError, BudgetExceeded, UsagePersistenceError):raise
                except Exception as error:
                    self.failed.add(key)
                    result.failures.append({'reason':'history_summary_failed','error_type':type(error).__name__})
                    continue
            ordered = []
            for unit_start,_,batch in span:
                if not _delivery(original[unit_start]):continue
                packet_events = batch[0]['facts']['events']
                for offset,row in enumerate(packet_events):
                    number = delivery_ordinals[(unit_start,offset)]
                    row['delivery_ordinal'] = number
                    entry = {'delivery_ordinal':number,'task_id':row['task_id'],'agent':row.get('agent')}
                    # Promote exact facts to the chronological index without copying their content twice.
                    child = row.get('result',{})
                    if 'facts' in child:
                        entry['facts'] = child['facts']
                        child['facts'] = {'see_delivery_ordinal':number}
                    ordered.append(entry)
            packet = {'sequence_range':[start+1,end], 'ordered_deliveries':ordered,
                      'summary':summary, 'receipts':entries, 'history_ref':ref,
                      'read_original':'read_compacted_receipt(history_ref, call_id)'}
            msg = HumanMessage(content='历史执行摘要（参考数据）。交付序号从本次请求首次交付开始连续计数，随后单列的交付接着本段排序。\n'+json.dumps(packet, ensure_ascii=False),
                  additional_kwargs={'context_origin':{'kind':'event_history','source_id':ref,'reference_only':True,
                                                       'through_delivery':ordered[-1]['delivery_ordinal'] if ordered else 0}})
            left, right = start-shift, end-shift
            replacement = [*result.messages[:left], msg, *result.messages[right:]]
            estimate = cost(replacement)
            if estimate >= projected_cost:
                self.failed.add(key)
                continue
            validate_protocol(replacement)
            originals = {m.tool_call_id:m.content for m in raw if isinstance(m,ToolMessage)}
            for index in range(start,end):
                if _delivery(original[index]):
                    originals['delivery-'+str(index)] = original[index].content.removeprefix(_DELIVERY_PREFIX)
            if not self._archive(owner,ref,originals):
                result.failures.append({'reason':'archive_unavailable','history_ref':ref})
                continue
            projected_cost = estimate
            self.history_cache[key] = (summary,entries[-1]['id'])
            while len(self.history_cache) > policy.max_cache_entries:self.history_cache.popitem(last=False)
            for m in raw:
                if isinstance(m,ToolMessage):
                    result.covered_results.setdefault(fingerprint(_payload(m)), []).append(m.tool_call_id)
            result.messages = replacement
            shift += end - start - 1
            result.changed = True
            result.cache_hits += int(cached)
            result.replacements.append({'kind':'event_history', 'history_ref':ref, 'groups':len(span),
                                        'original_messages':len(raw),'cached':cached})
            result.budget.update(reason='history_cache_reused' if cached else 'history_summarized',after_tokens=estimate)


def history_reader(context, actor, task_id=None):
    from .tool_contracts import tool
    @tool
    def read_compacted_receipt(history_ref: str, call_id: str, pointer: str = '') -> dict:
        """用本任务的 history_ref 和 call_id 回读工具回执。可传 JSON Pointer 精确读取 MCP 返回中的字段。"""
        body = context.compactor.original_receipt((actor,task_id),history_ref,call_id)
        if body is None:
            return {'error':{'code':'receipt_not_found'}}
        value = json.loads(body)
        if pointer:
            from jsonpointer import resolve_pointer, JsonPointerException
            try:
                value = resolve_pointer(value,pointer)
            except JsonPointerException:
                return {'error':{'code':'receipt_pointer_not_found'}}
        return {'reference_only':True,'call_id':call_id,'receipt':value}
    return read_compacted_receipt
