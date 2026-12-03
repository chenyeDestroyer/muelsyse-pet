"""执行结果协议：程序状态与模型回答分开，不通过中文关键词猜测成败。"""
from copy import deepcopy

STATUSES = frozenset({'completed', 'incomplete', 'failed', 'cancelled'})


def execution_result(answer, status='completed', stop_reason='answered', *,
                     errors=(), warnings=(), request_id='', tasks=(), goal_results=()):
    """输入正文、程序状态和依据；返回可直接存入 JSON 的独立结果字典。

    completed 只表示执行检查通过，不保证答案知识正确；回答质量由评测器判断。
    incomplete 表示存在未完成项，failed 表示执行故障，cancelled 表示已取消。
    """
    if status not in STATUSES:
        raise ValueError('未知执行状态')
    return {'schema_version': 2, 'answer': str(answer), 'status': status,
            'stop_reason': stop_reason, 'request_id': request_id,
            'errors': deepcopy(list(errors)), 'warnings': deepcopy(list(warnings)),
            'tasks': deepcopy(list(tasks)), 'goal_results': deepcopy(list(goal_results))}


def public_error(code, **details):
    """输入稳定错误码及公开字段；返回错误记录。禁止传入密钥或原始异常正文。"""
    return {'code': code, **details}


def task_outcomes(manager):
    """输入管理器；返回仅属于本轮的任务状态和实际写入回执，不混入上一轮。"""
    outcomes = []
    for item in manager.tasks.values():
        if item['request_id'] != manager.request_id:
            continue
        result = item.get('result') or {}
        # 保留原任务生命周期状态；业务完成状态另存 result_status，不能混为一谈。
        outcomes.append({'task_id': item['task_id'], 'agent': item['agent'],
                         'goal': item.get('task', ''),
                         'status': item['status'], 'result_status': result.get('status'),
                         'errors': deepcopy(result.get('errors', [])),
                         'error_type': result.get('error_type', ''),
                         'receipts': deepcopy(result.get('receipts', [])),
                         'write_errors': deepcopy(result.get('write_errors', []))})
        outcomes[-1]['operation_outcomes'] = deepcopy(result.get('operation_outcomes', []))
        if result.get('completion'):
            outcomes[-1]['completion'] = str(result['completion'])
        outcomes[-1]['depends_on'] = sorted(set(item.get('depends_on', [])) |
            ({item['after_task_id']} if item.get('after_task_id') else set()))
        outcomes[-1]['dependency_wait_ms'] = item.get('dependency_wait_ms', 0)
        if item.get('skill_ids') or item.get('read_skill_versions'):
            outcomes[-1].update(skill_ids=item.get('skill_ids', []), skill_versions=item.get('skill_versions', {}),
                                read_skill_versions=item.get('read_skill_versions', {}))
        if item.get('skill_id'):
            outcomes[-1].update(skill_id=item['skill_id'],
                                skill_version=item.get('skill_version', ''),
                                skill_content_sha256=item.get('skill_content_sha256', ''))
        if item.get('role_recoveries'):
            outcomes[-1]['role_recoveries'] = deepcopy(item['role_recoveries'])
        if result.get('handoff'):
            outcomes[-1]['handoff'] = deepcopy(result['handoff'])
        if item.get('resolves'):
            outcomes[-1]['resolves'] = list(item['resolves'])
    return outcomes
