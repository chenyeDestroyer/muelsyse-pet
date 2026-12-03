"""Read-only model-input snapshots at the LangChain callback boundary.

Bodies stay beside existing request artifacts; ordinary trace events contain IDs only.
No reconstruction from assistant summaries, no extra model call, no database migration.
"""
import hashlib
import json
import re
import time
from difflib import SequenceMatcher
from pathlib import Path
from threading import RLock

from langchain_core.callbacks import BaseCallbackHandler

from .budget import local_token_count
from .usage import response_usage
from .usage_journal import atomic_json

CATEGORIES = ('system', 'tools', 'user', 'context', 'assistant', 'tool_result')
IDENTIFIER = re.compile(r'^[a-zA-Z0-9_-]{1,100}$')


def display_value(value):
    """Keep visible request content; omit binary payloads and common credential values."""
    if isinstance(value, dict):
        return {str(k): ('[凭据已隐藏]' if re.fullmatch(r'(?i)(api[_-]?key|authorization|access_token|secret)', str(k))
                         else display_value(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [display_value(v) for v in value]
    if isinstance(value, str):
        value = re.sub(r'data:[^\s"<>]+', '[附件二进制已省略]', value)
        value = re.sub(r'(?i)Bearer\s+[a-z0-9._~+/=-]+', 'Bearer [已隐藏]', value)
        value = re.sub(r'\bsk-[A-Za-z0-9_-]{12,}', '[凭据已隐藏]', value)
        value = re.sub(r'(?i)((?:api[_-]?key|access_token|secret)\s*[=:]\s*)[^\s,;]+', r'\1[已隐藏]', value)
        return value
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)


def text(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)


def input_blocks(messages, tools):
    blocks = []
    def add(category, title, content, **fields):
        raw = text(content)
        shown = text(display_value(content))
        blocks.append(dict(index=len(blocks), category=category, title=title, content=shown,
                           estimated_tokens=local_token_count(raw), redacted=raw != shown, **fields))
    for tool in tools:
        function = tool.get('function', tool) if isinstance(tool, dict) else {}
        add('tools', function.get('name', '工具定义'), tool)
    for index, message in enumerate(messages):
        kind = message.type
        extra = message.additional_kwargs
        origin = extra.get('context_origin') or extra.get('context_history') or {}
        if extra.get('lc_source') == 'pinned_skill' and isinstance(extra.get('skill'), dict):
            origin = {'kind':'pinned_skill', 'skill_id':extra['skill'].get('name'), 'path':extra['skill'].get('path')}
        category = {'system': 'system', 'ai': 'assistant', 'tool': 'tool_result'}.get(kind, 'user')
        if kind == 'human' and origin.get('kind') not in (None, 'current_user', 'current_user_update', 'history_message'):
            category = 'context'
        # Older program-generated envelopes have no origin metadata.
        if kind == 'human' and isinstance(message.content, str) and message.content.startswith((
                '后台事件（', '继续处理后台结果：', '程序工具协议反馈', '当前委派及交付要求：')):
            category = 'context'
        payload = {'content': message.content}
        if getattr(message, 'tool_calls', None): payload['tool_calls'] = message.tool_calls
        if getattr(message, 'invalid_tool_calls', None): payload['invalid_tool_calls'] = message.invalid_tool_calls
        if kind == 'tool':
            payload.update(tool_call_id=message.tool_call_id, status=getattr(message, 'status', 'success'))
        # Hidden provider reasoning is not shown; explicitly disclose its presence.
        if extra.get('reasoning_content'): payload['hidden_reasoning_omitted'] = True
        add(category, origin.get('kind') or getattr(message, 'name', None) or kind,
            payload, message_index=index, role=kind, message_type=type(message).__name__,
            protocol_role={'human':'user','ai':'assistant'}.get(kind, getattr(message,'role',kind)),
            message_id=message.id, origin=display_value(origin))
    return blocks


def compare_blocks(before, after, manifest=None):
    """Align displayed inputs, preserving occurrence order and tool-call identities."""
    def exact(block):
        return (block['role'] if 'role' in block else 'tools', block['title'] if block['category']=='tools' else '', block['content'])
    def identity(block):
        if block['category']=='tools': return ('tools', block['title'])
        payload=json.loads(block['content'])
        return (block.get('role'), payload.get('tool_call_id') or block.get('message_id')
                or tuple(c.get('id') for c in payload.get('tool_calls', []))
                or block.get('origin', {}).get('kind') or block['title'])
    rows=[]
    def emit(old, new):
        status='added' if old is None else 'removed' if new is None else 'unchanged' if exact(before[old])==exact(after[new]) else 'modified'
        rows.append({'before':old,'after':new,'status':status})
    for tag,i,j,k,l in SequenceMatcher(None,[exact(b) for b in before],[exact(b) for b in after],autojunk=False).get_opcodes():
        if tag=='equal':
            for old,new in zip(range(i,j),range(k,l)):emit(old,new)
        elif tag=='replace':
            # Match changed messages only within compatible identities. Unrelated
            # envelopes remain separate removals/additions instead of false edits.
            for op,a,b,c,d in SequenceMatcher(None,[identity(x) for x in before[i:j]],
                    [identity(x) for x in after[k:l]],autojunk=False).get_opcodes():
                if op=='equal':
                    for old,new in zip(range(i+a,i+b),range(k+c,k+d)):emit(old,new)
                else:
                    for old in range(i+a,i+b):emit(old,None)
                    for new in range(k+c,k+d):emit(None,new)
        else:
            for old in range(i,j):emit(old,None)
            for new in range(k,l):emit(None,new)
    removed={}
    for row in rows:
        if row['status']=='removed':removed.setdefault(exact(before[row['before']]),[]).append(row)
    for row in rows:
        matches=removed.get(exact(after[row['after']]),[]) if row['status']=='added' else []
        if matches:
            old=matches.pop(0);row.update(before=old['before'],status='moved');old['status']='paired'
    rows=[r for r in rows if r['status']!='paired']
    # History may change representation: a standalone AI/Human message becomes
    # an original-text record inside the assembled background envelope.
    embedded=[]
    for index,block in enumerate(after):
        if block.get('origin',{}).get('kind')!='assembled_background':continue
        try:
            body=json.loads(block['content'])['content']
            materials=json.loads(body.split('\n',1)[1])
            for source in materials:
                if source.get('kind')=='history_pair':
                    for record in source['content']:embedded.append((index,record))
        except (ValueError,KeyError,IndexError,TypeError):continue
    for row in rows:
        if row['status']!='removed':continue
        block=before[row['before']];origin=block.get('origin',{});payload=json.loads(block['content'])
        match=next(((index,record) for index,record in embedded
            if origin.get('source_id') and record.get('source_id')==origin['source_id']
            and record.get('role')==block.get('role') and record.get('text')==payload.get('content')),None)
        if match:
            row.update(status='repacked',embedded_after=match[0],source_id=origin['source_id'],
                       reason='原角色、来源编号及完整正文在背景历史记录中匹配')
        else:
            excluded=next((m for m in (manifest or {}).get('omitted',[])
                if m.get('source_id') and m['source_id'] in (origin.get('source_id'),origin.get('group_id'))),None)
            row['reason']=(excluded or {}).get('reason','not_in_final_messages')
    return {'rows':rows,'counts':{s:sum(r['status']==s for r in rows) for s in ('added','removed','modified','moved','repacked','unchanged')},
            'basis':'displayed_content', 'note':'按消息身份、工具调用编号和展示正文对齐；移除表示未进入本次输入，原始记录仍保留。'}


class ContextInputCapture(BaseCallbackHandler):
    run_inline = True

    def __init__(self, manager, workspace):
        self.manager = manager
        self.scope = {key: str(getattr(workspace, key)) for key in ('user_id', 'project_id', 'thread_id')}
        self.root = Path(manager.root) / 'context_inputs'
        self.lock, self.active = RLock(), {}
        self.prepared = {}
        manager.input_capture = self

    def before_assembly(self, messages, tools, *, actor, step, task_id=None, system=None):
        try:
            # Serialize immediately: later mutation/compression cannot alter the baseline.
            blocks=input_blocks(([system] if system else []) + list(messages), tools)
            with self.lock:
                self.prepared[(actor,task_id or '')]={'step':step,'blocks':blocks}
        except Exception as error:
            with self.lock:self.prepared.pop((actor,task_id or ''),None)
            self.manager.log('model_input_capture_failed', phase='before_assembly', error_type=type(error).__name__)

    def on_chat_model_start(self, serialized, messages, *, run_id, tags=None, metadata=None, invocation_params=None, **kwargs):
        try:
            with self.lock:
                metadata, params = metadata or {}, invocation_params or {}
                tagged_actor = next((t[6:] for t in tags or [] if t in ('usage:single','usage:supervisor')), None)
                phase = metadata.get('phase')
                actor = tagged_actor if phase == 'skill_routing' and tagged_actor else phase or next(
                    (t[6:] for t in tags or [] if t.startswith('usage:')), 'model')
                task_id = metadata.get('task_id') or ''
                context = getattr(self.manager, 'context', None)
                manifest = next((m for m in reversed(getattr(context, 'manifests', []))
                                 if m['actor'] == actor and (m.get('task_id') or '') == task_id), {})
                call_id = str(run_id)
                if not IDENTIFIER.fullmatch(call_id): return
                rows = messages[0] if messages else []
                blocks = input_blocks(rows, params.get('tools') or [])
                baseline=self.prepared.get((actor,task_id))
                original=baseline['blocks'] if baseline and baseline['step']==manifest.get('step') else None
                comparison=compare_blocks(original,blocks,manifest) if original is not None else None
                totals = {key: sum(b['estimated_tokens'] for b in blocks if b['category'] == key) for key in CATEGORIES}
                snapshot = dict(schema_version=2, call_id=call_id, request_id=self.manager.request_id,
                    scope=self.scope, actor=actor, task_id=task_id, step=manifest.get('step'), at=time.time(),
                    model=metadata.get('ls_model_name') or params.get('model') or '', status='running',
                    boundary='langchain_on_chat_model_start', estimated_tokens=sum(totals.values()), composition=totals,
                    window_tokens=manifest.get('window_tokens'), manifest=display_value(manifest), blocks=blocks,
                    original_blocks=original, comparison=comparison,
                    compaction_changed=bool(manifest.get('compaction',{}).get('changed')),
                    history_compacted=any(r.get('kind') == 'event_history' for r in
                                          manifest.get('compaction', {}).get('replacements', [])),
                    original_boundary='before_context_assembly; separate system prompt and tool schemas included',
                    estimator='cl100k_base; category estimates exclude protocol overhead and image tokens',
                    disclosure='输入文本与工具定义的调用前快照；凭据、附件二进制及隐藏推理不展示。',
                    input_hash=hashlib.sha256(text([b['content'] for b in blocks]).encode()).hexdigest())
                self.root.mkdir(parents=True, exist_ok=True)
                if task_id and getattr(self.manager, 'tasks', {}).get(task_id, {}).get('agent') == actor:
                    thread = getattr(self.manager, 'opened_task_threads', {}).get(task_id)
                    if thread:
                        snapshot['task_thread'] = dict(thread)
                task = getattr(self.manager, 'tasks', {}).get(task_id, {})
                snapshot['skills'] = {'requested':getattr(self.manager, 'selected_skill_ids', []),
                                      'bound':task.get('skill_ids') or ([task['skill_id']] if task.get('skill_id') else []),
                                      'read':list(task.get('read_skill_versions', {}))}
                snapshot['skills']['in_messages'] = list(dict.fromkeys(
                    block['origin']['skill_id'] for block in blocks
                    if (block.get('origin') or {}).get('kind') == 'pinned_skill' and block['origin'].get('skill_id')))
                if actor=='single':
                    snapshot['skills']['catalog'] = getattr(self.manager, 'single_skill_catalog', [])
                    snapshot['skills']['bound'] = list(snapshot['skills']['requested'])
                elif task:
                    snapshot['skills']['catalog'] = task.get('skill_catalog_ids', [])
                if phase:
                    snapshot['phase'] = phase
                if getattr(self.manager, 'defer_practice_answers', False):
                    snapshot['answer_disclosure'] = 'withheld'
                atomic_json(self.root / (call_id + '.json'), snapshot)
                summary = {k: v for k, v in snapshot.items() if k not in ('blocks', 'manifest', 'original_blocks', 'comparison')}
                summary['has_original'] = original is not None
                summary['manifest_id'] = manifest.get('manifest_id')
                atomic_json(self.root / (call_id + '.meta.json'), summary)
                self.active[call_id] = summary
                from .context_assembly import input_digest
                self.manager.log('model_input_captured', call_id=call_id, agent=actor, task_id=task_id,
                                 step=manifest.get('step'), estimated_tokens=snapshot['estimated_tokens'],
                                 input_digest=input_digest(rows), boundary='final_model_input')
        except Exception as error:
            self.manager.log('model_input_capture_failed', error_type=type(error).__name__)

    def finish(self, run_id, status, usage=None):
        with self.lock:
            summary = self.active.pop(str(run_id), None)
            if summary:
                summary.update(status=status, usage=usage, elapsed_ms=round((time.time()-summary['at'])*1000))
                atomic_json(self.root / (str(run_id) + '.meta.json'), summary)

    def on_llm_end(self, response, *, run_id, **kwargs):
        usage, _, _ = response_usage(response)
        self.finish(run_id, 'completed', usage)

    def on_llm_error(self, error, *, run_id, **kwargs):
        self.finish(run_id, 'failed')


def matches_scope(row, workspace):
    return all(row.get('scope', {}).get(k) == str(getattr(workspace, k)) for k in ('user_id', 'project_id', 'thread_id'))


def list_inputs(workspace, *, offset=0, limit=100):
    rows = []
    for path in (workspace.root / 'requests').glob('*/context_inputs/*.meta.json'):
        try:
            row = json.loads(path.read_text(encoding='utf-8'))
            if matches_scope(row, workspace): rows.append(row)
        except (OSError, ValueError): continue
    rows.sort(key=lambda r: (r['at'], r['call_id']), reverse=True)
    return {'calls': rows[offset:offset+limit], 'total': len(rows), 'has_more': offset+limit < len(rows)}


def read_input(workspace, request_id, call_id, *, student_view=False):
    if not IDENTIFIER.fullmatch(request_id) or not IDENTIFIER.fullmatch(call_id): raise ValueError('输入快照编号无效')
    folder = (workspace.root / 'requests' / request_id / 'context_inputs').resolve()
    if not folder.is_relative_to(workspace.root.resolve()): raise ValueError('快照路径无效')
    try:
        snapshot = json.loads((folder / (call_id + '.json')).read_text(encoding='utf-8'))
        summary = json.loads((folder / (call_id + '.meta.json')).read_text(encoding='utf-8'))
    except (OSError, ValueError) as error: raise KeyError('快照不存在') from error
    if not matches_scope(snapshot, workspace) or not matches_scope(summary, workspace): raise KeyError('快照不存在')
    from .practice_delivery import DISCLOSURE_MARKER
    if student_view and (summary.get('answer_disclosure') == 'withheld' or (folder.parent / DISCLOSURE_MARKER).is_file()):
        return {**summary, 'answer_disclosure':'withheld', 'blocks':[], 'has_original':False, 'source_locations':{},
                'disclosure':'本轮练习已按要求暂缓揭晓。调用参数、内部解法和材料保留在本地审计文件。'}
    result={**snapshot, **summary}
    # Also explain old captures without rewriting their original evidence files.
    if result.get('original_blocks') is not None:
        result['comparison']=compare_blocks(result['original_blocks'],result['blocks'],result.get('manifest'))
    from .context_sources import source_locations,components
    result['source_locations']=source_locations(workspace,result)
    if result.get('manifest',{}).get('compaction'):
        result['compaction_components']=components({'kind':'context_compaction'})
    return result
