"""当前子任务编号归属校验；不要求模型通过额外查询清空历史错误。"""
import hashlib
import json

from .context import policy_text
from companion_harness.document_errors import DocumentError


class TaskKeyConflict(DocumentError):
    def __init__(self, message, existing):
        super().__init__('task_key_conflict',message,field='key',execution_state='not_started',
                         category='rejected',existing_task_id=existing['task_id'],
                         existing_status=existing.get('status'))


def policy_version(turn):
    if turn is None:
        return ''
    source=[turn.user_id,turn.thread_id,turn.message_id,turn.request_message_id,policy_text(turn)]
    return hashlib.sha256(json.dumps(source,ensure_ascii=False).encode()).hexdigest()


def authorization_key(call,turn):
    """Identify an authorization decision. A retry's idempotency key and wording are not new permission."""
    args=call.get('args') or {}
    identity={k:args[k] for k in ('plan_id','stage_id','archive_id','note_id','topic_key','record_id',
                                 'expected_version','expected_revision','revision') if args.get(k) is not None}
    target=[call['name'],args.get('action'),identity]
    return policy_version(turn)+':'+hashlib.sha256(json.dumps(target,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def repeated_authorization_failure(manager):
    """Only count confirmed, pre-execution user-policy refusals across independently stalled children."""
    version=policy_version(getattr(manager,'turn',None))
    if not version:
        return None
    saved=set()
    denials={}
    for task in manager.tasks.values():
        if task.get('request_id')!=manager.request_id:
            continue
        result=task.get('result') or {}
        for receipt in result.get('operation_outcomes',[]):
            key=receipt.get('authorization_key') or ''
            if not key.startswith(version+':'):
                continue
            if receipt.get('outcome')=='saved':
                saved.add(key)
                continue
            reason=receipt.get('reason_code')
            if (result.get('stop_reason')!='tool_no_progress' or receipt.get('execution_state')!='not_started'
                    or reason not in ('intent_needs_clarification','write_forbidden')):
                continue
            group=denials.setdefault((key,reason),{'tool':receipt.get('tool'),'reason':reason,'attempts':0,'tasks':set()})
            group['attempts']+=1
            group['tasks'].add(task['task_id'])
    for (key,_),group in denials.items():
        if key not in saved and group['attempts']>=3 and len(group['tasks'])>=2:
            return {**group,'tasks':sorted(group['tasks'])}
    return None


def read_only_delegation(task):
    """Only an explicit grant consisting entirely of known read operations qualifies."""
    from .tool_policy import tool_policy
    grants = task.get('tool_scope') or []
    return bool(grants) and all(
        tool_policy(grant['name'], {'action': action}).kind == 'read'
        for grant in grants for action in (grant.get('actions') or [None]))


def replacement_read_reviews(manager, failures, offered):
    """Offer verified read receipts for a supervisor decision, preserving open gaps until then."""
    from .tool_policy import tool_policy

    reviews = []
    for origin in failures:
        result = origin.get('result') or {}
        has_fault = any(row.get('blocks_completion') or row.get('outcome') in ('unknown_write', 'fault')
                        for row in result.get('operation_outcomes', []))
        if origin.get('request_id') != manager.request_id or result.get('write_errors') or has_fault:
            continue
        for gap in (result.get('handoff') or {}).get('gaps', []):
            if gap.get('status') != 'open':
                continue
            route = gap.get('request') or {}
            if (gap.get('code') == 'reported_gap' and gap.get('reported_by') == 'specialist'
                    and (gap['gap_id'], origin['task_id']) not in offered
                    and route.get('tool') and tool_policy(route['tool'], route.get('arguments') or {}).kind == 'read'):
                empty = [proof for proof in result.get('successful_operations', [])
                         if proof.get('request') == route and proof.get('tool_call_id') and proof.get('saved') is False
                         and proof.get('query_status') == 'empty' and type(proof.get('count')) is int and proof['count'] == 0]
                if empty:
                    reviews.append({'gap_id': gap['gap_id'], 'task_id': origin['task_id'],
                                    'basis': 'scoped_empty_query', 'successful_operations': empty})
            if gap.get('code') != 'tool_no_progress' or not read_only_delegation(origin):
                continue
            for task_id in gap.get('attempt_task_ids', []):
                task = manager.tasks.get(task_id, {})
                child = task.get('result') or {}
                if ((gap['gap_id'], task_id) in offered or gap['gap_id'] not in task.get('resolves', [])
                        or task.get('request_id') != manager.request_id or task.get('status') != 'success'
                        or child.get('status') != 'completed' or child.get('errors') or child.get('write_errors')
                        or not read_only_delegation(task)):
                    continue
                proofs = []
                for proof in child.get('successful_operations', []):
                    request = proof.get('request') or {}
                    if (proof.get('tool_call_id') and proof.get('saved') is False and
                            tool_policy(request.get('tool'), request.get('arguments') or {}).kind == 'read'):
                        proofs.append(proof)
                if proofs:
                    reviews.append({'gap_id': gap['gap_id'], 'task_id': task_id,
                                    'successful_operations': proofs})
    return reviews


def stalled_dispatch(counts, calls, receipts, *, pending):
    """Count rounds which only replay completed work or get the same rejection."""
    if pending:
        return None
    reasons = set()
    for call in calls:
        receipt = receipts[call['id']]
        name = call['name']
        detail = receipt.get('error')
        if receipt.get('ok') is False and isinstance(detail,dict):
            fields = sorted(str(f.get('path')) for f in detail.get('fields',[]) if isinstance(f,dict))
            reason = [name,detail.get('code'),detail.get('field'),fields,detail.get('tool_name'),
                      call.get('args',{}).get('agent')]
        elif receipt.get('duplicate') is True:
            reason = [name,'duplicate',receipt.get('task_id')]
        else:
            counts.clear()
            return None
        reasons.add(json.dumps(reason,ensure_ascii=False,sort_keys=True))
    for reason in reasons:
        counts[reason]=counts.get(reason,0)+1
    return next((reason for reason in sorted(reasons) if counts[reason]>=3),None)


class TaskReferenceError(ValueError):
    code = 'task_id_not_current'

    def feedback(self, manager):
        current = [item for item in manager.tasks.values()
                   if item.get('request_id') == manager.request_id]
        return {'code': self.code, 'identifier_namespace': 'current_subtask',
                'message': '这里只接受当前请求的子任务task_id；job_id、request_id、笔记编号和历史子任务编号不能代用。'
                           '从current_task_ids选择；没有当前子任务时，按用户要求重新委派。',
                'current_task_ids': [item['task_id'] for item in current],
                'current_tasks': [{key: item.get(key) for key in ('task_id', 'agent', 'status')}
                                  for item in current],
                'current_tasks_truncated': False}


def current_task(manager, task_id):
    item = manager.tasks.get(task_id)
    if item is None or item.get('request_id') != manager.request_id:
        raise TaskReferenceError('任务编号不属于当前请求')
    return item
