"""Fixed objective cases for the paired experiment. Only turns are sent to the agent."""
import hashlib
from pathlib import Path
from types import SimpleNamespace

from .suite50_data import asset, create_note, learning, record, step


TOPICS = (
    '图书修复', '星图定位', '鸟声辨认', '茶样分类', '地图符号',
    '布纹观察', '节拍训练', '校刊排版', '篆刻入门', '贝壳分类',
    '光谱读图', '纸张检测', '剪辑入点', '声部辨听', '河流测绘',
    '字体辨识', '投影片校色', '古籍编目', '建筑速写', '录音采样',
    '野外素描', '木纹辨认', '版面校对', '镜头标记', '邮票编目',
)
CALIBRATION = (
    '雨量采集', '花粉观察', '钢笔试墨', '云型辨认', '拼布打样',
    '望远镜调焦', '乐谱校订', '展签巡检', '藏书装架', '苔藓辨认',
    '轮印测绘', '标本编签', '电影拟音', '瓷器编目', '山径定位',
    '草木染色', '版画套色', '地方志校勘', '岩层记录', '灯光练习',
    '造纸留样', '诗行校对', '舞台标线', '木刻排印', '茶器测量',
)
VERSION = 'paired-objective-v1'


def case_ids(mode):
    if mode == 'calibrate':
        return tuple(f'C{i:02d}' for i in range(51, 51 + len(CALIBRATION)))
    if mode == 'compare':
        return tuple(f'{group}{i:02d}' for group in ('S', 'L') for i in range(1, len(TOPICS) + 1))
    raise ValueError('未知配对评测模式')


def _code(identifier, label):
    raw = hashlib.sha256(f'{VERSION}/{identifier}/{label}'.encode()).hexdigest()
    return 'K-' + raw[:7].upper()


def _catalog(name, body):
    return asset(name + '.txt', body)


def _lookup(name, question, *facts):
    return step(f'读《{name}.txt》，{question}。只读。', read=['asset:' + name + '.txt'], answer=facts)


def _make(identifier, title, family, steps, *, assets=(), records=(), spans=(), exclusions=()):
    return dict(id=identifier, title=title, family=family, group='short' if identifier.startswith('S') else 'long',
                multi_span=bool(spans), dependencies=list(spans), exclusions=list(exclusions),
                version=VERSION, suite_id='suite50-v1', turns=[s['question'] for s in steps],
                steps=steps, fixture_data=dict(records=list(records), assets=list(assets), notes=[], plan=None))


def _short(cid, topic, kind, a, b):
    title = topic + '标签'
    if kind == 0:
        return _make(cid, title, 'lookup', [_lookup(title, '只报已确认的标记，不要列候选', a)],
                     assets=[_catalog(title, f'候选：{b}\n已确认：{a}')], exclusions=[(1, 'answer', b)])
    if kind == 1:
        return _make(cid, title, 'record_lookup', [step(f'查我的《{topic}》学习记录，只报最新订正后的样本号。不要写入。',
                     read=['records'], answer=[a])], records=[record(topic, 'learning', '初次误记为' + b),
                     record(topic, 'review', '最终订正为' + a)], exclusions=[(1, 'answer', b)])
    if kind == 2:
        return _make(cid, title, 'note_create', [step(f'新建一篇《{title}》，正文只写样本号 {a}。', save=[create_note(title, a)])])
    if kind == 3:
        detail = f'待复查样本 {a}'
        return _make(cid, title, 'review_record', [step(f'把“{topic}”记为待复习，备注原样写“{detail}”。',
                     save=[learning(topic, detail)])])
    return _make(cid, title, 'table_filter', [_lookup(title, '只报同时满足「甲组、通过」的样本号', a)],
                 assets=[_catalog(title, f'组别 状态 样本号\n乙组 通过 {b}\n甲组 通过 {a}\n甲组 待检 {_code(cid,"pending")}')],
                 exclusions=[(1, 'answer', b), (1, 'answer', _code(cid, 'pending'))])


def _long(cid, topic, kind, a, b, tag, other):
    register, extra, title = topic + '目录', topic + '旁表', topic + '练习卡'
    row_a, row_b = ('朝组', '暮组') if int(cid[1:]) % 2 else ('暮组', '朝组')
    entries = [f'{row_a}：{a}', f'{row_b}：{b}']
    if int(cid[1:]) % 2 == 0:
        entries.reverse()
    directory = _catalog(register, '\n'.join(entries))
    aside = _catalog(extra, '其他课程的封签：' + other)
    side_task = _lookup(extra, '只报旁表的封签', other)
    if kind == 0:
        steps = [_lookup(register, f'本次采用{row_a}，只报它的样本号', a),
                 step(f'这次的批次封签是 {tag}，请复述一下，暂不保存。', answer=[tag]),
                 side_task, step(f'回到最早的目录和我之后给的批次封签。新建一篇笔记《{title}》，正文仅写所选样本号和批次封签。',
                                 save=[create_note(title, a, tag)])]
        return _make(cid, title, 'delayed_join', steps, assets=[directory, aside], spans=[(1, 4), (2, 4)],
                     exclusions=[(4, 'note', b), (4, 'note', other)])
    if kind == 1:
        steps = [_lookup(register, f'原定{row_b}，只报当时所选的样本号', b),
                 step(f'更正，最终改用{row_a}。这一轮只复述新的组名，不保存。', answer=[row_a]),
                 side_task, step('回到前面的样本选择。按最后一次更正的组别从目录找样本，只报最终样本号。不要写入。',
                                 answer=[a])]
        return _make(cid, title, 'corrected_selection', steps, assets=[directory, aside], spans=[(1, 4), (2, 4)],
                     exclusions=[(4, 'answer', b), (4, 'answer', other)])
    if kind == 2:
        detail = f'{a} / {tag}'
        steps = [_lookup(register, f'给我自己分配{row_a}，给同学分配另一组，报出两个样本号', a, b),
                 step(f'复核的批号为 {tag}。先只回复这个批号。', answer=[tag]), side_task,
                 step(f'回到我的样本，把“{topic}”记为待复习，备注按“我的样本号 / 复核批号”的格式写实际值。只记这一条。',
                      save=[learning(topic, detail)])]
        return _make(cid, title, 'owner_binding', steps, assets=[directory, aside], spans=[(1, 4), (2, 4)],
                     exclusions=[(4, 'record', b), (4, 'record', other)])
    if kind == 3:
        first, last = 80 + int(cid[1:]), 140 + int(cid[1:]) * 2
        origin, finish = topic + '初测', topic + '复测'
        steps = [_lookup(origin, '只报初测的整数读数', str(first)),
                 _lookup(finish, '只报复测的整数读数', str(last)),
                 step(f'新建一篇笔记《{title}》。用前两次的实测读数算增量。正文用阿拉伯数字写“复测值 - 初测值 = 增量”，填入实际数字。',
                      save=[create_note(title, str(last), str(first), str(last - first))])]
        return _make(cid, title, 'measurement_delta', steps,
                     assets=[_catalog(origin, f'实测 {first} 格'), _catalog(finish, f'实测 {last} 格')])
    suffix = '复核签 ' + tag
    steps = [_lookup(register, f'查出{row_a}的样本号，先报号，不建立笔记', a),
             step(f'把刚查出的样本号保存到新笔记《{title}》，正文只需样本号。', save=[create_note(title, a)]),
             step(f'保留刚建的笔记，在同一篇末尾另起一行原样追加“{suffix}”。',
                  save=[dict(kind='append', title=title, suffix=suffix)])]
    return _make(cid, title, 'artifact_revision', steps, assets=[directory], exclusions=[(2, 'note', b)])


def get_case(case_id):
    if case_id in case_ids('calibrate'):
        index = int(case_id[1:]) - 51
        topic = CALIBRATION[index]
    elif case_id in case_ids('compare'):
        index = int(case_id[1:]) - 1
        topic = TOPICS[index]
    else:
        raise ValueError('未知配对案例')
    keys = [_code(case_id, label) for label in ('primary', 'alternative', 'label', 'distractor')]
    if case_id.startswith('S'):
        return _short(case_id, topic, index % 5, *keys[:2])
    return _long(case_id, topic, index % 5, *keys)


async def prepare(pair, case, signature):
    from .ablation import _tree_hash, workspace_at
    from .resume_experiment import write
    from .suite50 import seed_case

    seed = Path(pair) / 'seed'
    ws = workspace_at(seed / 'workspace')
    ws.memory.save('preferences', 'explanation', '先用生活例子再解释代码。',
                   quote='先用生活例子再解释代码', source_id='fixture')
    metadata = await seed_case(ws, case, seed, signature)
    write(seed / 'metadata.json', metadata)
    return _tree_hash(seed)


async def episode(variant, pair, case, model, character, strategy, digest, signature, trace_event=None):
    from .resume_experiment import run_episode
    return await run_episode({'variant': variant}, Path(pair), case, model, character, strategy, digest,
                             signature, trace_event=trace_event)


def _objective(case, result):
    """Only observable business constraints are required, independent of task layout."""
    import re
    from .suite50_scoring import has_fact, note_map, score_steps, rows, normalized
    # Multi-agent history is written to the conversation ledger at the end of a turn.
    # It is not a requested learning record. Keep the full raw delta for the disk audit.
    raw_changes = result.get('changes') or {}
    changes = {**raw_changes, 'changed_tables': [name for name in raw_changes.get('changed_tables', [])
                if name.rsplit(':', 1)[-1] != 'supervisor_turn_history']}
    score = score_steps(case, dict(result, changes=changes))
    failures = list(score['hard_failures'])
    previous = result['before_evidence']
    for i, (spec, outcome, state) in enumerate(zip(case['steps'], result['turn_outcomes'], result['turn_evidence']), 1):
        old, current = note_map(previous), note_map(state)
        new_notes = [n for k, n in current.items() if k not in old]
        new_records = [r for r in rows(state, 'learning_records') if r not in rows(previous, 'learning_records')]
        content = {'answer': outcome.get('answer', ''), 'note': '\n'.join(n['content'] for n in new_notes),
                   'record': '\n'.join(r['detail'] for r in new_records)}
        # An answer can include ordinary prose or Markdown. A longer identifier that
        # merely contains the target text is a different specimen.
        for target, facts in [('answer', spec['answer']), ('note', [f for save in spec['save']
                if save['kind'] == 'note' for f in save['facts']])]:
            expected = {f.lower() for f in facts if f.startswith('K-')}
            observed = set(re.findall(r'(?<![a-z0-9-])k-[a-z0-9]+(?:-[a-z0-9]+)*', str(content[target]).casefold()))
            if expected and observed != expected:
                failures.append(f'turn{i}/incorrect_specimen_set:{target}')
        for turn, target, forbidden in case['exclusions']:
            if i == turn and has_fact(content[target], forbidden):
                failures.append(f'turn{i}/wrong_alternative:{target}')
        for save in spec['save']:
            if save['kind'] == 'record' and [r['detail'] for r in new_records] != [save['detail']]:
                failures.append(f'turn{i}/incorrect_record_detail')
            if save['kind'] == 'note' and new_notes and case['family'] in ('note_create', 'artifact_revision'):
                body = new_notes[0]['content'].strip()
                if body.startswith('# '):
                    body = body.partition('\n')[2].strip()
                if normalized(body).strip("`*_。") != normalized(save['facts'][0]):
                    failures.append(f'turn{i}/incorrect_note_body')
            if case['family'] == 'measurement_delta' and save['kind'] == 'note':
                last, first, change = save['facts']
                equation = rf'(?<!\d){last}\s*[-−]\s*{first}\s*=\s*{change}(?!\d)'
                if not re.search(equation, normalized(content['note'])):
                    failures.append(f'turn{i}/incorrect_delta_equation')
        previous = state
    return failures


def grade(case, result, arm):
    """Reopen SQL and backend journals; a missing audit produces an unknown verdict."""
    import json
    from .ablation import _tree_hash, business_snapshot, workspace_at
    from .benchmark_cases import evidence
    from .three_layer_report import compare_disk
    from companion_harness import store_backend as storage
    arm = Path(arm).resolve()
    checks = {}
    try:
        seed = arm.parent / 'seed'
        initial = business_snapshot(SimpleNamespace(base=seed / 'workspace'))
        checks = compare_disk(arm, initial, result)
        checks['seed_hash_matches_clone'] = bool(result.get('seed_hash')) and (
            _tree_hash(seed) == result['seed_hash'] == result['clone_hash'])
        ws = workspace_at(arm / 'workspace')
        outcomes, states = result['turn_outcomes'], result['turn_evidence']
        checks['all_observed_turns_bound'] = 0 < len(outcomes) == len(states) <= len(case['turns'])
        checks['final_business_evidence_matches'] = bool(states) and evidence(ws) == states[-1]
        for i, (question, outcome) in enumerate(zip(case['turns'], outcomes)):
            message_id = f'case-turn-{i}'
            exchange = ws.conversation.read_exchange(ws.thread_id, message_id)
            observed = json.loads((arm / f'turn-{i+1}.json').read_text(encoding='utf-8'))
            checks[f'turn{i+1}_matches_journal'] = (observed['question'] == question and observed['result'] == outcome)
            checks[f'turn{i+1}_matches_sql_input'] = bool(exchange and exchange[0]['message_id'] == message_id and
                                                          exchange[0]['content'] == question)
            if outcome.get('status') == 'completed':
                checks[f'turn{i+1}_matches_sql_reply'] = (len(exchange) == 2 and exchange[1]['role'] == 'assistant'
                    and exchange[1]['in_reply_to'] == message_id and exchange[1]['content'] == outcome['answer'])
        failures = _objective(case, result)
    except (OSError, KeyError, TypeError, ValueError, IndexError, *storage.Error) as exc:
        return dict(end_to_end=None, checks=checks, failures=['audit_error:' + type(exc).__name__])
    return dict(end_to_end=(not failures if all(checks.values()) else None), checks=checks, failures=failures)
