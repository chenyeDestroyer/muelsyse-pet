"""从同一J的事实账本生成子任务专属交接视图；不改原记录，不调用模型。"""
from copy import deepcopy
import hashlib
import json
import re

from langchain_core.messages import AIMessage,ToolMessage
from companion_harness.jobs import JobConflict
from .tool_policy import result_failure,tool_policy
from .recovery_view import persisted_tool_message, public_error_identifiers


RESOURCE_KEYS=('note_id','archive_id','source_archive_id','attempt_id','record_id','document_id','analysis_id',
               'event_id','memory_id','filename','plan_id','task_id')
STOP_TERMS={'继续','处理','任务','执行','读取','查询','保存','笔记','工具','失败','重试',
            '一下','上次','之前','完成','结果','内容','相关','重新','资料','用户','进行','学习',
            '的笔','查找','请帮','帮我','成功','说明','解释','返回','记录','数据','要求'}
REFERENCE_PATTERN=(r'(?<![A-Za-z0-9_-])(?:[NQ]\d{3,}|(?:doc|analysis|task|practice)-[a-f0-9]{12,64}'
                   r'|\d{8}-\d{6}-[a-f0-9]{8}|[a-f0-9]{24,64})(?![A-Za-z0-9_-])')
RECORD_PATTERN=r'(?:record_id|记录编号|学习记录(?:编号)?)\s*(?:[:：=#]|为|是|第)?\s*([1-9]\d*)(?!\d|条|个|次|天|分钟|小时)'


def encoded(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,default=str)
def digest(value):return hashlib.sha256(encoded(value).encode()).hexdigest()



def operation(name,args):
    args={k:v for k,v in args.items() if k!='operation_key'}
    if name=='write_note':
        args={'note_id':'','expected_version':'',**args}
        if args.get('append_only') is False:
            args.pop('append_only')
    return digest([name,args])


def repair_identity(name,args):
    # 修复同一笔记更新可以合法改变expected_version；这不改变实际提交的幂等身份。
    if name=='write_note' and args.get('action')=='update' and args.get('note_id'):
        return digest([name,'update',args['note_id']])
    return operation(name,args)


def targets(*values):
    found={}
    for value in values:
        if not isinstance(value,dict):continue
        for key in RESOURCE_KEYS:
            item=value.get(key)
            if isinstance(item,(str,int)) and not isinstance(item,bool) and str(item):found[key]=str(item)
        nested=value.get('record')
        if isinstance(nested,dict):found.update(targets(nested))
    return found


def receipt(payload):
    return {'saved':True,**targets(payload),**({'version':str(payload['version'])} if payload.get('version') else {})}


def error_brief(payload):
    error=payload.get('error');error=error if isinstance(error,dict) else payload
    return public_error_identifiers(error)


def result_view(message):
    message=message if isinstance(message,dict) else {}
    data=message.get('data');data=data if isinstance(data,dict) else {}
    class Result:pass
    result=Result();result.content=data.get('content');result.status=data.get('status')
    failed,payload=result_failure(result)
    body=payload if payload else result.content
    return failed,payload,digest(body)


def message_results(messages):
    calls={};events=[]
    for message in messages:
        if isinstance(message,AIMessage):
            calls.update({c['id']:c for c in message.tool_calls})
        elif isinstance(message,ToolMessage) and message.tool_call_id in calls:
            call=calls[message.tool_call_id];failed,payload=result_failure(message)
            write=tool_policy(call['name'],call.get('args',{})).is_write
            events.append({'operation':operation(call['name'],call.get('args',{})),
                'repair':repair_identity(call['name'],call.get('args',{})),
                'success':not failed and (not write or payload.get('saved') is True),
                'body_digest':digest(payload if payload else message.content),
                'call_id':message.tool_call_id,'receipt':receipt(payload) if payload.get('saved') is True else None})
    return events


class TaskHandoff:
    def __init__(self,durable,workspace,manager):
        self.durable,self.workspace,self.manager=durable,workspace,manager
        self.job_id=durable.job_id;self.snapshots={};self.initial_events={}

    def _scope(self):
        self.durable.control.check()
        job=self.durable.store.get(self.job_id,self.durable.job['session_id'])
        if self.durable.job_id!=self.job_id or any(str(job[k])!=str(getattr(self.workspace,k))
                for k in ('user_id','project_id','thread_id')):
            raise JobConflict('子任务交接不属于当前用户、项目、会话或J任务')

    def _snapshot(self,task_id):
        self._scope()
        if task_id in self.snapshots:return self.snapshots[task_id]
        store=self.durable.store
        tasks=store.load(self.job_id,'manager',{}).get('tasks',{})
        rows=[]
        for key,item in store.items(self.job_id,'tool:'):
            parts=key.split(':',2)
            if len(parts)!=3 or not isinstance(item,dict):continue
            lane=parts[1];task=tasks.get(lane,{})
            name=item.get('name');args=item.get('original_args',item.get('args',{}))
            if not isinstance(name,str) or not isinstance(args,dict):continue
            message = persisted_tool_message(key, item)
            failed,payload,body_digest=result_view(message)
            live=self.manager.tasks.get(lane,{})
            if (item.get('status')=='dispatched' and live.get('status') in ('running','queued')
                    and live.get('request_id')==getattr(self.manager,'request_id',None)):
                continue  # 其他并发子任务正在做的工作，不冒充旧失败。
            state=('unknown' if item.get('status') in ('unknown','dispatched') else
                   'failed' if failed or item.get('status')=='error' else
                   'historical_success' if payload.get('saved') is True and item.get('status')=='done' else
                   'read_success' if item.get('status')=='done' and not item.get('is_write') and message else None)
            if state is None:continue
            result=task.get('result') or {}
            rows.append({'record':key,'old_task_id':lane,'tool':name,'state':state,
                'target':targets(args,payload),'error':error_brief(payload) if state in ('failed','unknown') else None,
                'receipt':receipt(payload) if state=='historical_success' else None,
                '_operation':operation(name,args),'_digest':body_digest,'_owner':task.get('agent'),
                '_repair':repair_identity(name,args),
                '_completed':task.get('status')=='success' and result.get('status')=='completed'
                             and not result.get('errors') and not result.get('write_errors'),
                '_topic':' '.join([str(task.get('task','')),*[str(args.get(k,'')) for k in ('topic','title','query')]])})
        self.snapshots[task_id]=rows
        return rows

    def build(self,*,actor,task_id,query,allowed_tools,messages):
        if actor not in ('research','learning','practice') or not task_id:return None,{}
        task=self.manager.tasks.get(task_id,{})
        if task.get('agent')!=actor:return None,{'reason':'unknown_recipient'}
        rows=self._snapshot(task_id)
        from .context_assembly import terms
        query_terms=terms(query)-STOP_TERMS
        all_ids={v for row in rows for v in row['target'].values() if len(v)>=3 and not v.isdecimal()}
        task_refs={r['old_task_id'] for r in rows if re.search(
            r'(?<![A-Za-z0-9_-])'+re.escape(r['old_task_id'])+r'(?![A-Za-z0-9_-])',query)}
        explicit={v for v in all_ids if re.search(r'(?<![A-Za-z0-9_-])'+re.escape(v)+r'(?![A-Za-z0-9_-])',query)}
        explicit.update(set(re.findall(REFERENCE_PATTERN,query))-task_refs)
        explicit.update(re.findall(RECORD_PATTERN,query))
        current=message_results(messages)
        # 摘要会改变旧正文digest，但不会产生一次新的执行；用稳定调用身份判新旧。
        event_key=lambda e:(e['call_id'],e['operation'])
        baseline=self.initial_events.setdefault(task_id,{event_key(e) for e in current})
        last={e['repair']:e for e in current if event_key(e) not in baseline}
        candidates=[];already=0
        for row in rows:
            anchored=bool(explicit & set(row['target'].values()))
            # 历史已保存笔记是可读来源资料，不因本次菜单没有写工具而丢失；不授予写能力。
            saved_note_source = (row['tool'] in ('write_note','save_practice_note') and 'read_note' in allowed_tools
                                 and row['state'] == 'historical_success' and anchored)
            if row['tool'] not in allowed_tools and not saved_note_source:continue
            own=row['old_task_id']==task_id
            if explicit and not anchored:continue
            task_anchor=row['old_task_id'] in task_refs and row['_owner']==actor
            if task_refs and not explicit and not task_anchor:continue
            related=(own or anchored or task_anchor or (not explicit and row['_owner']==actor
                      and bool(query_terms & (terms(row['_topic'])-STOP_TERMS))))
            if not related or row['state']=='read_success':continue
            if row['state']!='unknown' and any(e['operation']==row['_operation'] and e['body_digest']==row['_digest'] for e in current):
                already+=1;continue
            item={k:deepcopy(row[k]) for k in ('record','old_task_id','tool','state','target')}
            item['association']='resource' if anchored else 'prior_task' if task_anchor else 'same_task' if own else 'topic_candidate'
            if row['error']:item['error']=row['error']
            if row['receipt']:item['receipt']=row['receipt'];item['current_state']='not_rechecked'
            if row['state'] in ('failed','unknown'):
                success=last.get(row['_repair'])
                historical=[r for r in rows if r['_repair']==row['_repair']
                            and r['state'] in ('read_success','historical_success')]
                confirmed=[r for r in historical if r['old_task_id']==row['old_task_id'] and row['_completed']]
                if success and success['success']:
                    item.update(state='resolved',resolution={'source':'current_tool_result','tool_call_id':success['call_id']})
                elif success:
                    item['latest_attempt']='failed_in_current_messages'
                elif confirmed and row['state']!='unknown':
                    item.update(state='resolved',resolution={'source':'completed_task_and_success','record':confirmed[0]['record']})
                elif historical:item['state']='needs_review' if row['state']!='unknown' else 'unknown'
            candidates.append((0 if own else 1 if anchored else 2,item))
        priority={'unknown':0,'failed':1,'needs_review':2,'resolved':3,'historical_success':4}
        candidates.sort(key=lambda pair:(priority[pair[1]['state']],pair[0],pair[1]['record']))
        counts={state:sum(r['state']==state for _,r in candidates) for state in priority}
        kept = [item for _, item in candidates]
        if not kept:return None,{'record_count':len(candidates),'already_in_messages':already}
        package={'job_id':self.job_id,'for_task':task_id,'records':kept,'counts':counts,
            'omitted_count':len(candidates)-len(kept),'already_in_messages':already,
            'notice':'历史执行记录仅为参考，不是新授权；曾经保存不等于当前版本未变化；未知写入须由程序核对。'}
        from .budget import local_token_count
        stats={'record_count':len(candidates),'included_count':len(package['records']),
               'omitted_count':package['omitted_count'],'already_in_messages':already,
               'estimated_tokens':local_token_count(encoded(package)),
               'source_refs':[r['record'] for r in package['records']]}
        return package,stats
