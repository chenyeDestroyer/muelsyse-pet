"""只读候选任务卡片；完整恢复记录在选定任务后加载，不改任何检查点。"""
import json
import re
from types import SimpleNamespace

from companion_harness.jobs import JobConflict
from .tool_policy import result_failure


def _text(value):
    return str(value or '')


def public_error_identifiers(value):
    """Only structured diagnostic identifiers are public. Historical exception text stays in storage."""
    if not isinstance(value, dict):
        return {}
    public = {}
    for key in ('code', 'error_type', 'field'):
        token = value.get(key)
        if key == 'code' and type(token) is int:
            public[key] = token
        elif (isinstance(token, str) and re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.:-]*', token)
              and not re.match(r'(?i)(?:sk[-_]|ghp_|github_pat_)[A-Za-z0-9_-]{12,}', token)
              and not re.fullmatch(r'eyJ[\w-]+\.[\w-]+\.[\w-]+', token)):
            public[key] = token
    if value.get('code') not in (None, '') and 'code' not in public:
        public['code_status'] = 'not_disclosable'
    return public


def persisted_tool_message(key, record):
    message = record.get('message')
    parts = key.split(':', 2)
    if len(parts) != 3 or not isinstance(message, dict) or message.get('type') != 'tool':
        return {}
    data = message.get('data')
    if not isinstance(data, dict) or not parts[2] or parts[2] != data.get('tool_call_id'):
        return {}
    return message


def tool_result_view(message):
    data = message.get('data', {})
    return result_failure(SimpleNamespace(content=data.get('content'), status=data.get('status')))


def _receipt(value):
    result={'saved':True}
    for key in ('note_id','archive_id','plan_id','analysis_id','filename','version','event_id','memory_id'):
        if value.get(key) is not None:result[key]=_text(value[key])
    record=value.get('record')
    if isinstance(record,dict) and record.get('record_id'):result['record_id']=_text(record['record_id'])
    return result


def _card(store,job,workspace):
    if workspace is not None and any(str(job[key])!=str(getattr(workspace,key))
                                     for key in ('user_id','project_id','thread_id')):
        raise JobConflict('恢复候选不属于当前用户、项目或会话')
    manager=store.load(job['job_id'],'manager',{})
    tools=store.items(job['job_id'],'tool:')
    issues=[];unknown=0;documents=[];receipts=[]
    for key,item in tools:
        is_unknown=bool(item.get('is_write') and item.get('status') in ('unknown','dispatched'))
        unknown+=int(is_unknown)
        failed,payload=tool_result_view(persisted_tool_message(key, item))
        if item.get('is_write') and item.get('status')=='done' and not failed and payload.get('saved'):
            receipts.append(_receipt(payload))
        if is_unknown or failed or item.get('status') in ('error','unknown'):
            detail=payload.get('error') if isinstance(payload.get('error'),dict) else payload
            issues.append((0 if is_unknown else 1,{'record':key,'name':item.get('name'),
                'status':item.get('status'),'is_write':bool(item.get('is_write')),'error':public_error_identifiers(detail)}))
        docid=item.get('args',{}).get('document_id')
        if workspace is not None and isinstance(docid,str) and docid not in documents:
            documents.append(docid)
    tasks=[]
    for item in manager.get('tasks',{}).values():
        result=item.get('result') or {}
        if item.get('status')!='success':
            tasks.append({'task_id':item.get('task_id'),'agent':item.get('agent'),'status':item.get('status'),
                          'task':_text(item.get('task')),'summary':_text(result.get('summary'))})
        for receipt in result.get('receipts',[]):
            if not isinstance(receipt,dict) or not receipt.get('saved'):continue
            receipts.append(_receipt(receipt))
    receipts=list({json.dumps(value,sort_keys=True,ensure_ascii=False):value for value in receipts}.values())
    attempts=[]
    with store.connect() as db:
        # 当前job已通过store.get归属核对；这里仍加用户约束，避免独立调用漏掉边界。
        rows=db.execute('SELECT a.status,a.result FROM resume_attempts a JOIN resume_jobs j ON j.job_id=a.job_id '
                        'WHERE j.job_id=? AND j.user_id=? ORDER BY a.started DESC',
                        (job['job_id'],store.user_id)).fetchall()
    for row in rows:
        result=json.loads(row['result']) if row['result'] else {}
        attempts.append({'status':row['status'],'stop_reason':_text(result.get('stop_reason')),
                         'errors':[public_error_identifiers(e) for e in result.get('errors',[])]})
    progress=store.load(job['job_id'],'progress',{})
    updates=store.load(job['job_id'],'user_updates',[])
    card={'job_id':job['job_id'],'original_user_text':_text(job['original_text']),
        'status':job['status'],'updated':job['updated'],
        'previous_user_updates':[_text(v.get('text')) for v in updates],
        'progress':{k:progress[k] for k in ('last_tool','status','operation_id') if k in progress},
        'unknown_writes':unknown,'tool_count':len(tools),'task_count':len(manager.get('tasks',{})),
        'saved_receipts':receipts,'saved_receipt_count':len(receipts),'unfinished_tasks':tasks,
        'tool_issues':[entry for _,entry in sorted(issues,key=lambda x:x[0])],
        'last_attempts':attempts,'documents':[],
        'view':'candidate_card; historical errors may be repaired; omitted content is not absent',
        'omitted_fields':['supervisor_messages','tool_bodies','partial_answer']}
    for docid in documents:
        try:
            from companion_harness.blob_store import checked_path
            checked_path(workspace.storage_root,workspace.documents.root/docid/'meta.json')
            meta=workspace.documents.metadata(docid)
            state=meta.get('parse_progress',{})
            card['documents'].append({'document_id':docid,'status':meta.get('status'),
                'progress':{k:state[k] for k in ('phase','completed_pages','total_pages','failed_range','page') if k in state}})
        except (OSError,ValueError):card['documents'].append({'document_id':docid,'status':'metadata_unavailable'})
    return card


def candidate_cards(store, jobs, workspace=None):
    """Return scoped task facts for routing. Bodies remain in the referenced job."""
    return [_card(store, job, workspace) for job in jobs]
