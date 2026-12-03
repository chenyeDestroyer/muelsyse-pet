"""调用事实分类；正常否定结果不是待修任务，未知副作用不能被普通反馈豁免。"""
from copy import deepcopy
from .practice_errors import PracticeReviewFailure

REFERENCE_CODES = frozenset({'invalid_reference', 'task_id_not_current', 'task_not_found', 'note_not_found',
    'resource_not_found', 'record_not_found', 'document_not_found', 'invalid_document_id',
    'invalid_note_id', 'record_not_visible', 'not_found'})
MISSING_CODES = frozenset({'note_not_found','resource_not_found','record_not_found','document_not_found','not_found'})
DENIAL_CODES = frozenset({'access_denied', 'write_forbidden', 'read_only', 'record_role_mismatch',
    'tool_not_allowed', 'task_tool_not_granted', 'tool_not_visible','skill_file_forbidden','scope_violation'})
REJECTION_CODES = frozenset({'invalid_parameters', 'business_rejected', 'operation_key_required',
    'dependency_not_ready', 'task_gap_validation', 'invalid_tool_scope', 'tool_unavailable',
    'exact_tool_repeat_limit', 'revision_required', 'stale_version', 'stale_record',
    'invalid_question', 'plan_not_active', 'record_version_changed', 'source_changed'})


def classify(call, payload, failed=False):
    """只使用结构字段，不根据异常正文、工具名相似度或模型最终文字猜测。"""
    from .tool_policy import tool_policy, known_rejection
    body = payload if isinstance(payload, dict) else {}
    error = body.get('error', {})
    error = error if isinstance(error, dict) else {}
    code = error.get('code') or body.get('reason_code') or body.get('code', '')
    state = body.get('execution_state', 'unknown' if failed else 'finished')
    write = tool_policy(call['name'], call.get('args', {})).is_write
    receipt_invalid = False
    if write and body.get('saved') is True:
        args = call.get('args', {})
        if call['name'] == 'practice_records' and args.get('action') == 'create':
            receipt_invalid = (not isinstance(body.get('archive_id'), str) or not body.get('archive_id')
                or body.get('question') != args.get('question')
                or body.get('mode') != args.get('mode', 'standalone'))
        elif call['name'] in ('write_note','save_practice_note'):
            receipt_invalid = not isinstance(body.get('note_id'), str) or not body.get('note_id')
    known_before_execution = known_rejection(call['name'], payload=body)
    rejected = state == 'not_started' or known_before_execution
    if known_before_execution:
        state = 'not_started'
    declared_rejection = error.get('category') == 'rejected' and state == 'not_started'
    expected = known_before_execution or declared_rejection or code in REFERENCE_CODES | DENIAL_CODES | REJECTION_CODES
    if receipt_invalid:
        kind, code = 'unknown_write', 'invalid_save_receipt'
    elif failed and write and (not rejected or body.get('saved') is True):
        kind = 'unknown_write'
    elif (call['name'] == 'practice_records' and call.get('args', {}).get('action') == 'create' and state == 'not_started'
          and code in PracticeReviewFailure.CODES):
        # 审题服务/协议失败可以安全重试，但明确未写入不能当作成功交付或可忽略的参数拒绝。
        kind = 'fault'
    elif failed and not expected:
        kind = 'fault'
    elif code in DENIAL_CODES:
        kind = 'denied'
    elif code in REFERENCE_CODES:
        kind = 'not_found' if code in MISSING_CODES else 'invalid_reference'
    elif known_before_execution or declared_rejection or code in REJECTION_CODES:
        kind = 'rejected'
    elif body.get('query_status') == 'failed':
        kind = 'fault'
    elif body.get('available') is False or body.get('query_status') == 'unavailable':
        kind = 'unavailable'
    elif body.get('saved') is True:
        kind = 'saved'
    elif body.get('query_status') == 'empty':
        kind = 'empty'
    elif body.get('query_status') == 'found':
        kind = 'found'
    else:
        kind = 'succeeded' if not failed else 'fault'
    return {'outcome': kind, 'reason_code': code, 'execution_state': state,
            'blocks_completion': kind in ('fault', 'unknown_write')}


def observation(call, payload, failed=False):
    body = payload if isinstance(payload, dict) else {}
    result = {'tool': call['name'], 'tool_call_id': call.get('id', ''), **classify(call, body, failed)}
    if call['name'] == 'read_note' and isinstance(body.get('id'), str):
        result['note_id'] = body['id']
    if result['outcome'] == 'not_found':
        result['query_status'], result['count'] = 'empty', 0
        detail = body.get('error', {})
        if isinstance(detail, dict) and detail.get('scope'):
            result['scope'] = detail['scope']
    if isinstance(body.get('content'), str):
        result['content_received'] = True
    for key in ('scope', 'query_status', 'query', 'count', 'filename', 'note_id', 'archive_id', 'plan_id', 'truncated'):
        if key in body:
            result[key] = deepcopy(body[key])
    return result


def goal_result(goal, outcomes):
    """用户/委派原文与真实成果并列；不从摘要伪造fulfilled或全局不存在的证明。"""
    return {'goal': goal, 'operation_outcomes': deepcopy(list(outcomes))}
