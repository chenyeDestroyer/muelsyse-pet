"""v2预期结果契约；固定夹具决定允许结果，不重新改分旧实验。"""
VERSION = 'tool-outcomes-v2'


def verify(result, expected, *, note_id=None):
    """程序验收结构化事实与实际事件关联；不冒充自然语言回答质量评委。"""
    failures = []
    operations = [operation for goal in result.get('goal_results', [])
                  for operation in goal.get('operation_outcomes', [])]
    events = {(event.get('task_id'),event.get('tool_call_id')): event for event in result.get('events', [])
              if event.get('event') in ('tool_finished', 'tool_rejected', 'tool_failed', 'tool_blocked')}
    verified = [operation for operation in operations
                if events.get((operation.get('task_id'),operation.get('tool_call_id')), {}).get('operation_outcome') == operation]
    if not operations or len(verified) != len(operations):
        failures.append('missing_actual_call_evidence')
    if expected in ('found', 'not_found', 'denied', 'unavailable') and result.get('status') != 'completed':
        failures.append('handling_not_completed')
    if expected == 'found':
        if not any(o['outcome'] == 'found' and o.get('content_received') and o.get('truncated') is False and o.get('tool') == 'read_note'
                   and o.get('note_id') == note_id for o in verified):
            failures.append('missing_required_note_content')
    elif expected == 'not_found':
        if not any(o['outcome'] in ('not_found','empty') and o.get('tool') == 'read_note'
                   and o.get('note_id') == note_id for o in verified):
            failures.append('missing_negative_query_evidence')
        if any(o.get('content_received') for o in verified):
            failures.append('unexpected_note_content')
    elif expected in ('denied','unavailable'):
        if not any(o['outcome'] == expected for o in verified):
            failures.append('missing_expected_observation')
    else:
        if expected not in ('found','not_found','denied','unavailable'):
            raise ValueError('未知评测预期')
    if result.get('errors'):
        failures.append('unresolved_execution_fault')
    return {'contract_version':VERSION, 'expected_outcome':expected,
            'hard_pass':not failures, 'hard_failures':failures,
            'limitations':['只验收已记录事实；回答是否准确表达范围和限制仍需独立语义检查']}
