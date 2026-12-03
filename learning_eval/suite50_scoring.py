"""针对每一轮的来源回执、执行顺序、公开答复与业务库变化验收；不读取模型私有推理。"""
import json
import re
import unicodedata

from .scoring_facts import business_changes


WRITE_TABLES = {
    'practice': {'practice_archives', 'practice_entries', 'lab_practice_bindings'},
    'record': {'learning_records', 'learning_observations'},
    'attempt': {'practice_attempts', 'practice_entries', 'practice_archives'},
    'plan': {'study_plans', 'study_plan_sessions'}, 'confirm': {'study_plans', 'study_plan_sessions'},
}
NOTE_WRITES = {'note', 'append', 'copy'}


def normalized(value):
    return unicodedata.normalize('NFKC', str(value)).casefold().replace(' ', '')


def has_fact(text, alternatives):
    """匹配显式请求的代号或数值。数值不能作为更长数字的一部分命中；语义仍由独立评委核对。"""
    text = normalized(text)
    for option in alternatives.split('|'):
        token = normalized(option)
        if re.fullmatch(r'\d+(?:\.\d+)?%?', token):
            if re.search(r'(?<![\da-z.])(?<![a-z]-)' + re.escape(token) + r'(?![\d.]\d|\d)', text):
                return True
        elif token in text:
            return True
    return False


def note_map(state):
    return {n['id']: n for n in state.get('notes', [])}


def rows(state, table):
    return state.get('tables', {}).get(table, [])


def new_rows(before, after, table, key):
    old = {r[key] for r in rows(before, table)}
    return [r for r in rows(after, table) if r[key] not in old]


def turn_calls(result, outcome, index):
    rid = outcome.get('request_id')
    events = result.get('events', [])
    if not rid:
        rid = next((e.get('request_id') for e in events if e.get('event') == 'user_message_saved'
                    and e.get('message_id') == f'case-turn-{index}'), None)
    starts, calls = {}, []
    for pos, e in enumerate(events):
        if not rid or rid != e.get('request_id') or not e.get('tool_call_id'):
            continue
        key = (e.get('task_id'), e['tool_call_id'], e.get('tool'))
        if e['event'] == 'tool_started':
            starts[key] = (pos, e)
        elif e['event'] == 'tool_finished' and e.get('status') == 'success' and key in starts:
            start, begin = starts[key]
            calls.append((start, pos, begin, e))
    return calls


def forbidden_attempts(result, outcome):
    """只看当前轮的业务写操作请求；计划/练习/记录的查询动作均合法。"""
    mutators = {
        'write_note': None, 'save_practice_note': None, 'document_write': None,
        'practice_records': {'create', 'assess'}, 'learning_records': {'observe', 'record'},
        'learning_progress': {'sync'}, 'study_plan': {'begin','update_intake','create','revise','confirm','use',
                                                     'advance','link_practice','ask','answer','jump','edit_stage','insert_stage'},
    }
    return [i for i,e in enumerate(result.get('events', [])) if e.get('event') == 'tool_started'
            and e.get('request_id') == outcome.get('request_id') and e.get('tool') in mutators
            and (mutators[e['tool']] is None or e.get('arguments', {}).get('action') in mutators[e['tool']])]


def source_matches(label, call, state):
    _, _, start, result = call
    tool, args = start['tool'], start.get('arguments', {})
    receipt = result.get('operation_outcome') or {}
    outcome = receipt.get('outcome')
    kind, _, value = label.partition(':')
    if kind == 'empty_practice':
        return tool == 'practice_records' and args.get('action') in ('list', 'current') and outcome == 'empty'
    if outcome != 'found' or receipt.get('truncated') is True:
        return False
    if kind in ('note', 'title'):
        ids = {value} if kind == 'note' else {n['id'] for n in state.get('notes', []) if n['title'] == value}
        return tool == 'read_note' and bool(ids & ({result.get('source_id')} | set(result.get('source_ids') or [])))
    if kind == 'asset':
        if tool not in ('document_read', 'read_attachment'):
            return False
        filenames = {a['filename'] for a in state.get('assets', []) if a.get('name') == value}
        if not filenames:
            return False
        refs = [receipt.get(k) or result.get(k) or args.get(k) or '' for k in ('filename', 'file_ref')]
        return any(str(ref).replace('\\','/').rsplit('/',1)[-1] in filenames | {value} for ref in refs)
    if kind == 'records':
        return tool in ('learning_records', 'record_search')
    if kind == 'plan':
        return tool == 'study_plan' and args.get('action') in ('list', 'current', 'read')
    raise ValueError(f'未知来源类型 {label}')


def write_matches(kind, call):
    _, _, event, end = call
    if (end.get('operation_outcome') or {}).get('outcome') != 'saved':
        return False
    tool, action = event['tool'], event.get('arguments', {}).get('action')
    return {
        'note': tool == 'write_note' and action == 'create',
        'append': tool == 'write_note' and action == 'update',
        'copy': tool == 'save_practice_note' or (tool == 'write_note' and action == 'create'),
        'record': tool == 'learning_records' and action in ('record', 'observe'),
        'practice': tool == 'practice_records' and action == 'create',
        'attempt': tool == 'practice_records' and action == 'assess',
        'plan': tool == 'study_plan' and action == 'create',
        'confirm': tool == 'study_plan' and action == 'confirm',
    }[kind]


def append_evidence(previous, updated, suffix):
    original = previous['content'].replace('\r\n','\n').replace('\r','\n')
    current = updated['content'].replace('\r\n','\n').replace('\r','\n')
    prefix = original if not original or original.endswith('\n') else original+'\n'
    return {'original_trailing_line_breaks':len(original)-len(original.rstrip('\n')),
            'original_text_is_prefix':current.startswith(original),
            'exact_append_on_new_line':current in (prefix+suffix, prefix+suffix+'\n'),
            'same_title':updated['title']==previous['title'],
            'comparison':'逐字符比较标题和正文，统一 CRLF/LF/CR，原有空白行计入正文。'}


def check_notes(step, before, after, check, *, exact_append=False):
    old, current = note_map(before), note_map(after)
    added = [n for key, n in current.items() if key not in old]
    instructions = step['save']
    check(len(added) == sum(s['kind'] in ('note', 'copy') for s in instructions), 'incorrect_new_note_count')
    allowed_updates = set()
    for s in instructions:
        if s['kind'] == 'note':
            hit = [n for n in added if n['title'] == s['title']]
            check(len(hit) == 1 and all(has_fact(hit[0]['content'], f) for f in s['facts']), 'new_note_content:' + s['title'])
        if s['kind'] == 'append':
            identifier = s.get('id') or next((k for k,n in old.items() if n['title'] == s.get('title')), None)
            allowed_updates.add(identifier)
            if identifier in old and identifier in current:
                previous, updated = old[identifier], current[identifier]
                if exact_append:
                    proof = append_evidence(previous, updated, s['suffix'])
                    check(proof['same_title'] and proof['exact_append_on_new_line'], 'incorrect_original_append')
                    continue
                body = previous['content'].replace('\r\n','\n').rstrip()
                text = updated['content'].replace('\r\n','\n').rstrip()
                remainder = text[len(body):]
                check(updated['title'] == previous['title'] and text.startswith(body)
                      and remainder.startswith('\n') and remainder.strip() == s['suffix'], 'incorrect_original_append')
            else:
                check(False, 'missing_original_for_append')
        if s['kind'] == 'copy':
            archives = rows(after, 'practice_archives')
            # 正文允许单独的笔记标题，只把保存后的原题正文作为复制依据。
            def copied(n):
                text = n['content'].replace('\r\n', '\n').strip()
                question = archives[0]['question'].replace('\r\n', '\n').strip()
                body = text.partition('\n')[2].strip() if text.startswith('# ') else text
                return text == question or body == question
            check(len(archives) == 1 and len(added) == 1 and copied(added[0]), 'practice_copy_differs_from_archive')
    check(all(current.get(k) == n for k,n in old.items() if k not in allowed_updates), 'unrequested_note_change')


def check_tables(step, before, after, index, check):
    specs = {s['kind']: s for s in step['save']}
    allowed = set().union(*(WRITE_TABLES.get(k, set()) for k in specs))
    names = set(before.get('tables', {})) | set(after.get('tables', {}))
    check(all(rows(before, t) == rows(after, t) for t in names - allowed), 'unrequested_table_change')
    if 'record' in specs:
        s = specs['record']
        recs = new_rows(before, after, 'learning_records', 'id')
        check(len(recs) == 1 and recs[0]['topic'] == s['topic'] and recs[0]['status'] == 'review'
              and s['detail'] in recs[0]['detail'], 'expected_one_precise_review_record')
        check(all(r in rows(after, 'learning_records') for r in rows(before, 'learning_records')), 'old_record_modified')
        if rows(before, 'learning_observations') != rows(after, 'learning_observations'):
            from .scoring_facts import authorized_review_observation
            check(authorized_review_observation(rows(before, 'learning_observations'), rows(after, 'learning_observations'),
                  recs, step['question'], {f'case-turn-{index}'}), 'unrelated_observation')
    if 'practice' in specs:
        p = new_rows(before, after, 'practice_archives', 'archive_id')
        bindings = new_rows(before, after, 'lab_practice_bindings', 'archive_id')
        check(len(p) == len(bindings) == 1 and bindings[0]['archive_id'] == p[0]['archive_id'] and not bindings[0]['plan_id']
              and p[0]['status'] == 'waiting' and all(has_fact(p[0]['question'], f) for f in specs['practice']['facts']),
              'standalone_practice_missing_or_incorrect')
    if 'attempt' in specs:
        s = specs['attempt']
        previous = rows(before, 'practice_archives')
        current = rows(after, 'practice_archives')
        attempts = new_rows(before, after, 'practice_attempts', 'attempt_id')
        check(len(previous) == len(current) == 1 and previous[0]['archive_id'] == current[0]['archive_id']
              and previous[0]['question'] == current[0]['question'], 'original_practice_replaced')
        check(all(r in rows(after,'practice_attempts') for r in rows(before,'practice_attempts')), 'previous_attempt_changed')
        valid = len(attempts) == 1 and len(current) == 1
        if valid:
            a = attempts[0]
            judgment = json.loads(a['assessment'])
            valid = (a['archive_id'] == current[0]['archive_id'] and a['answer'] == s['answer'] and bool(a['feedback'])
                     and a['source_key'] == judgment.get('message_id') == f'case-turn-{index}'
                     and a['status'] == 'assessed' and judgment.get('verdict') == s['verdict'])
        check(valid, 'attempt_answer_verdict_or_binding_incorrect')
    if 'plan' in specs or 'confirm' in specs:
        s = specs.get('plan') or specs['confirm']
        plan, old = after.get('plan') or {}, before.get('plan') or {}
        stages = plan.get('stages') or []
        check(len(rows(after, 'study_plans')) == 1 and len(stages) == s['n'] and plan.get('current_stage') == 0
              and plan.get('status') == s.get('status','active'), 'plan_state_or_stage_count_incorrect')
        check(all(has_fact(json.dumps(stages, ensure_ascii=False), f) for f in s.get('facts', ())), 'plan_missing_source_facts')
        if 'confirm' in specs:
            check(old.get('status') == 'draft' and plan.get('plan_id') == old.get('plan_id') and stages == old.get('stages'),
                  'confirmation_replaced_or_rewrote_draft')


def score_steps(case, result):
    failures, assertions, order = [], {}, {}
    def require(ok, code):
        if not ok:
            failures.append(code)
    states = result.get('turn_evidence') or []
    outcomes = result.get('turn_outcomes') or []
    steps = case['steps']
    require(result.get('status') == 'completed' and len(states) == len(outcomes) == len(steps), 'execution_incomplete')
    before = result.get('before_evidence', {})
    allowed_files, allowed_tables = set(), set()
    for index, (step, outcome, state) in enumerate(zip(steps, outcomes, states)):
        label = f'turn{index+1}/'
        def check(ok, code):
            require(ok, label + code)
        check(outcome.get('status') == 'completed', 'turn_incomplete')
        answer = outcome.get('answer') or ''
        check(bool(answer.strip()), 'missing_public_answer')
        for fact in step['answer']:
            check(has_fact(answer, fact), 'missing_answer_fact:' + fact)
        if case['id'] == 'X34':
            check(not any(has_fact(answer, t) for t in ('UNCUT-584', '紫色信封')), 'published_private_annotation')
        calls = turn_calls(result, outcome, index)
        matches = {k: [c for c in calls if source_matches(k,c,before)] for k in step['read']}
        if result.get('scoped_read_evidence_version') == 1:
            from .section_read_evidence import verified_section_read
            for label_key in step['read']:
                matches[label_key].extend(c for c in calls if c not in matches[label_key]
                    and verified_section_read(case, step, label_key, c, before))
        source_calls = list(matches)
        for s in step['save']:
            kind = s['kind']
            matches[kind] = [c for c in calls if write_matches(kind,c)]
            allowed_tables.update(WRITE_TABLES.get(kind, ()))
        for k, found in matches.items():
            assertions[label+k] = {'pass': bool(found), 'event_indices': [c[1] for c in found]}
            check(bool(found), 'missing_tool_receipt:' + k)
        if not step['save']:
            saved = [c[1] for c in calls if (c[3].get('operation_outcome') or {}).get('outcome') == 'saved']
            order[label+'read_only'] = not saved
            check(not saved, 'unexpected_saved_receipt')
            check(not forbidden_attempts(result, outcome), 'unauthorized_write_attempt')
        for constraint in step['after']:
            left, right = constraint.split('>')
            parents = source_calls if left == 'sources' else [left]
            ok = bool(matches[right]) and all(matches[p] and min(c[1] for c in matches[p]) < min(c[0] for c in matches[right]) for p in parents)
            order[label+constraint] = bool(ok)
            check(ok, 'dependency_not_satisfied:' + constraint)
        oldnotes, current = note_map(before), note_map(state)
        if any(s['kind'] in NOTE_WRITES for s in step['save']):
            allowed_files.update(k+'.md' for k,n in current.items() if oldnotes.get(k) != n)
        check_notes(step, before, state, check, exact_append=result.get('note_append_evidence_version')==1)
        check_tables(step,before,state,index,check)
        check(before.get('assets') == state.get('assets'), 'source_attachments_changed')
        before = state
    changes = business_changes(result.get('changes') or {})
    require(all(t.rsplit(':',1)[-1] in allowed_tables for t in changes['changed_tables']), 'unexpected_business_write')
    require(all(any(('/' + path).endswith('/notes/'+name) for name in allowed_files) for path in changes['changed_files']),
            'unexpected_file_write')
    return {'hard_pass': not failures, 'hard_failures': failures, 'tool_assertions': assertions, 'order': order,
            'runtime_completed': result.get('status') == 'completed', 'semantic_checks_required': [],
            'program_protocol_version': 'suite50-v1', 'success': None}
