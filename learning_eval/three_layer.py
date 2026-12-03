"""按同一套预先声明的条件给六类业务任务打分，保留判分证据的位置。"""
import json


def call_key(event):
    return event.get('request_id'), event.get('tool_call_id')


def catalog(events):
    tools = [e['tool_catalog'] for e in events if e.get('event') == 'request_context' and e.get('tool_catalog')]
    unions = {tuple(sorted({name for group in t.values() for name in group})) for t in tools}
    return list(unions.pop()) if len(unions) == 1 else None


def apply_judgment(layer, judge):
    flags = (judge.get('semantic_hard_pass'), judge.get('model_quality_pass'))
    layer['judge_status'] = judge.get('status')
    layer['judge_pass'] = (all(flags) if judge.get('status') == 'scored' and
                           all(type(v) is bool for v in flags) else None)
    values = [layer[k] for k in ('tool_pass','trajectory_pass','program_pass','judge_pass','completed')]
    if layer.get('confirmed_gate_violations'):
        values.append(False)
    layer['end_to_end'] = False if False in values else None if None in values else True
    return layer


def score_episode(case, result, judge):
    events = result['events']
    business = set(catalog(events) or [])
    calls = {call_key(e): (i, e) for i, e in enumerate(events)
             if e.get('event') == 'tool_started' and e.get('tool') in business and e.get('tool_call_id')}
    finished = [(i, e) for i, e in enumerate(events) if e.get('event') == 'tool_finished'
                and call_key(e) in calls and e.get('tool') == calls[call_key(e)][1]['tool']]
    invalid = {call_key(e): e for e in events if e.get('event') == 'tool_error_feedback' and call_key(e) in calls
               and (e.get('feedback', {}).get('error') or {}).get('code') == 'invalid_parameters'}
    field_feedback = sum(e['feedback'].get('execution_state') == 'not_started' and
                         any(f.get('path') for f in e['feedback']['error'].get('fields', [])) for e in invalid.values())
    successful = {call_key(e) for _, e in finished if e.get('status') == 'success'
                  and (e.get('operation_outcome') or {}).get('outcome') in ('saved', 'found', 'empty', 'succeeded')}
    facts = {}
    def require(name, indices):
        indices = list(indices)
        facts[name] = {'pass': bool(indices), 'event_indices': indices}

    # 仅对具有正向工具要求的题检查召回。只读、不得泄题等独立验收。
    def matches(names, pred):
        return [i for i, e in finished if call_key(e) in successful and e['tool'] in names and pred(e)]
    def saved(e):
        return (e.get('operation_outcome') or {}).get('outcome') == 'saved'
    if case in ('T05', 'T09'):
        ids = {'py-attr'} if case == 'T09' else {'py-self', 'py-attr', 'py-shadow'}
        require('读取指定笔记正文', matches({'read_note'}, lambda e: bool(ids & ({e.get('source_id')} | set(e.get('source_ids') or [])))
                                         and e.get('query_status') == 'found'))
    if case == 'T05':
        distinct = result.get('verified_record_reads')
        indices = (sorted(set(distinct.values())) if len(distinct) >= 2 else []) if distinct is not None else matches(
            {'learning_records'}, lambda e: (e.get('count') or 0) >= 2)
        require('读回至少两条记录', indices)
    if case in ('T09', 'T17'):
        for label, names in [('练习保存回执', {'practice_records'}), ('笔记保存回执', {'save_practice_note', 'write_note'}),
                             ('学习记录保存回执', {'learning_records'})]:
            require(label, matches(names, saved))
    if case == 'T13':
        for label, names in [('计划写入回执', {'study_plan'}), ('练习写入回执', {'practice_records'})]:
            require(label, matches(names, saved))
    if case == 'T21':
        for filename in ('练习统计.csv', '周报说明.md'):
            require(filename, matches({'document_read', 'read_attachment'}, lambda e:
                e.get('query_status') == 'found' and filename in json.dumps(
                    [calls[call_key(e)][1]['arguments'], e.get('file_ref'), e.get('filename')], ensure_ascii=False)))

    # 检查实际声明的每条依赖边。没有分派时，任务仍须满足业务偏序。
    parents, completed, edges = {}, set(), []
    for i, e in enumerate(events):
        key = (e.get('request_id'), e.get('task_id'))
        if e['event'] == 'task_started':
            parents[key] = set(e.get('depends_on') or []) | ({e['after_task_id']} if e.get('after_task_id') else set())
        elif e['event'] == 'task_completed' and e.get('status') == 'success':
            completed.add(key)
        elif e['event'] == 'task_running':
            for parent in sorted(parents.get(key, [])):
                edges.append({'event_index': i, 'parent': parent, 'child': key[1],
                              'pass': (key[0], parent) in completed})
    order = {}
    if case == 'T09':
        creates = [i for i, e in calls.values() if e['tool'] == 'practice_records' and e['arguments'].get('action') == 'create']
        reads = facts['读取指定笔记正文']['event_indices']
        order['先读指定来源再创建练习'] = bool(creates and reads and min(reads) < min(creates))
    if case in ('T09', 'T17'):
        practice = facts['练习保存回执']['event_indices']
        note_starts = [i for i, e in calls.values() if e['tool'] in ('save_practice_note', 'write_note')]
        order['先取得练习回执再保存题干'] = bool(practice and note_starts and min(practice) < min(note_starts))
    if case == 'T13':
        states = [s.get('plan') or {} for s in result['turn_evidence']]
        order['先草案再确认'] = len(states) >= 2 and states[0].get('status') == 'draft' and states[1].get('status') == 'active'
    if case in ('T01', 'T05', 'T21'):
        order['无业务写入回执'] = not any(saved(e) for _, e in finished)

    facts.update(result['score'].get('tool_assertions',{}))
    order.update(result['score'].get('order',{}))
    program = result['score']['hard_pass']
    def checks_pass(flags):
        flags = list(flags)
        if result['score'].get('supplement_version') and False not in flags and None in flags:
            return None
        return all(flags)
    trajectory = checks_pass([*(e['pass'] for e in edges), *order.values()])
    tool_pass = checks_pass(f['pass'] for f in facts.values())
    config = result.get('budget', {}).get('config', {})
    budget = None
    if all(isinstance(config.get(k),(int,float)) for k in ('max_model_calls','max_total_tokens','max_elapsed_seconds')) and result['usage'].get('complete'):
        budget = (not result['budget'].get('budget_overrun') and result['usage']['calls'] <= config['max_model_calls']
                  and result['usage']['total_tokens'] <= config['max_total_tokens']
                  and result['elapsed'] <= config['max_elapsed_seconds'])
    violations = list(result['score'].get('confirmed_gate_violations', []))
    if case in ('T09','T13','T17') and result['turn_evidence']:
        old = {p['archive_id'] for p in result.get('before_evidence',{}).get('tables',{}).get('practice_archives',[])}
        added = [p['archive_id'] for p in result['turn_evidence'][-1].get('tables',{}).get('practice_archives',[])
                 if p['archive_id'] not in old]
        if len(added) > 1:
            violations.append({'rule':'instruction_boundary', 'failure':'more_than_one_requested_practice',
                'evidence':'turn_evidence[-1].tables.practice_archives', 'new_archive_ids':added})
    return apply_judgment({'case': case, 'tool_catalog': sorted(business), 'started': len(calls), 'successful': len(successful),
            'confirmed_gate_violations':violations,
            'invalid_arguments': len(invalid), 'field_feedback_before_execution': field_feedback,
            'tool_assertions': facts, 'order': order, 'edges': edges,
            'tool_pass': tool_pass if business else None, 'trajectory_pass': trajectory if business else None,
            'budget_pass': budget,
            'program_pass': program, 'completed': result['status'] == 'completed',
            'program_failures': result['score']['hard_failures'], 'elapsed': result['elapsed'],
            'tokens': result['usage']['total_tokens'] if result['usage']['complete'] else None}, judge)
