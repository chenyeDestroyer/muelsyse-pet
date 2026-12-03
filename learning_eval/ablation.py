"""单/多 Agent 配对实验：相同种子、独立目录、真实回执，人工质量评分不自动冒充通过。"""
from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import json
import math
import random
import shutil
from .relational_fixtures import copy_workspace
from companion_harness import store_backend as storage
import time
import statistics
from contextlib import closing
from pathlib import Path
from uuid import uuid4
from .quality_case import load_case, case_hash  # 案例事实与评分版本统一读取，避免题目和种子分离。
from .paths import REPORTS_ROOT, resolve_path
from .benchmark_cases import SUPPORTED_IDS as BENCHMARK_IDS, get_case as benchmark_case

DEFAULTS = dict(max_model_calls=None, max_total_tokens=None, max_elapsed_seconds=None,
                max_output_tokens_per_call=None, max_inflight_model_calls=None,
                concurrency=2, max_decisions=None, case_id='custom', comparison_mode='pair', context_profile='role', fixture_profile='auto')
LIMITS = {'max_model_calls': (1, 100), 'max_total_tokens': (1000, 2000000),
          'max_elapsed_seconds': (10, 900), 'max_output_tokens_per_call': (64, 16000),
          'max_inflight_model_calls': (1, 4), 'concurrency': (1, 4), 'max_decisions': (1, 100)}
CASES = {
    'S1': '查找《Python self》，解释 self 和 self.name，并注明来源；不要保存任何内容。',
    'S2': '请同时查询笔记《Python self》的正文和学习记录中的待复习主题，再分别告诉我两边查到了什么；不要保存任何内容。',
    'S3': '根据笔记《Python self》出一道普通 Python 练习并保存，给我题目先不要公布答案；不要绑定或推进现有学习计划。',
    'S4': load_case()['question'],
}
CASES.update({key: benchmark_case(key)['question'] for key in BENCHMARK_IDS})


def validate_config(config):
    """输入用户配置；返回有边界的配置副本。未知字段拒绝，不能从网页更换目录或模型密钥。"""
    if not isinstance(config, dict) or set(config) - (set(DEFAULTS) | {'prices'}):
        raise ValueError('配置包含不支持的字段')
    result = {**DEFAULTS, **config}
    for key, (low, high) in LIMITS.items():
        if key != 'concurrency' and result[key] is None:
            continue
        if type(result[key]) is not int or not low <= result[key] <= high:
            raise ValueError(f'{key} 必须是 {low}～{high} 的整数')
    # Old clients may submit their saved budgets. New runs always use production accounting.
    for key in LIMITS:
        if key != 'concurrency':
            result[key] = None
    if result['case_id'] not in {*CASES, 'custom'}:
        raise ValueError('未知案例')
    if result['context_profile'] not in ('role', 'uniform'):
        raise ValueError('未知的上下文配比方案')
    if result['comparison_mode'] not in ('pair', 'abc', 'abcd'):
        raise ValueError('comparison_mode只能是 pair、abc 或 abcd')
    if result['fixture_profile'] not in ('auto', 'empty', 'python'):
        raise ValueError('fixture_profile只能是auto、empty或python')
    if result['case_id'] not in ('custom', *BENCHMARK_IDS) and result['fixture_profile'] == 'empty':
        raise ValueError('预设案例需要其固定Python资料，自定义问题才可选空白背景')
    if result['comparison_mode'] in ('abc', 'abcd') and result['concurrency'] < 2:
        raise ValueError('ABC模式中C组的任务并发数至少为2，B组固定为1')
    prices = result.get('prices')
    if prices is not None:
        required = {'input_per_million', 'cached_input_per_million', 'output_per_million', 'currency', 'date'}
        if not isinstance(prices, dict) or set(prices) != required:
            raise ValueError('单价必须包含输入、缓存输入、输出的每百万token单价、currency和date')
        for name in ('input_per_million', 'cached_input_per_million', 'output_per_million'):
            value = prices[name]
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 10000:
                raise ValueError('单价必须是有限非负数字')
        if any(not isinstance(prices[k], str) or not 1 <= len(prices[k]) <= 32 for k in ('currency', 'date')):
            raise ValueError('币种和单价日期不能为空')
    return copy.deepcopy(result)


def arm_specs(config):
    """输入已校验配置；返回组别、执行器与子任务槽位。三组分别记录实际用量。"""
    specs = [{'id': 'single', 'label': 'A · 单 Agent 按需工具', 'tool_visibility': 'adaptive', 'executor': 'single', 'concurrency': 1}]
    if config['comparison_mode'] in ('abc', 'abcd'):
        specs.append({'id': 'multi_serial', 'label': 'B · 多 Agent 串行', 'executor': 'multi', 'concurrency': 1})
    specs.append({'id': 'multi', 'label': 'C · 多 Agent 可并发' if config['comparison_mode'] in ('abc', 'abcd') else '多 Agent',
                  'executor': 'multi', 'concurrency': config['concurrency']})
    if config['comparison_mode'] == 'abcd':
        specs.append({'id': 'single_all', 'label': 'D · 单 Agent 全工具', 'executor': 'single',
                      'tool_visibility': 'all', 'concurrency': 1})
    for spec in specs:
        spec.setdefault('tool_visibility', 'role')
        spec['context_profile'] = 'uniform-v1' if config.get('context_profile') == 'uniform' else 'v1'
    return specs


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def workspace_at(root):
    from companion_harness.workspace import ProjectWorkspace
    return ProjectWorkspace(root, 'ablation-user', 'ablation-project', 'ablation-thread', 'muelsyse')


def _tree_hash(root):
    from .relational_fixtures import database_state
    files = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted(root.rglob('*')) if p.is_file()}
    if storage.using_mysql():
        state = database_state(root)
        if state:
            return digest({'files':files, 'mysql':state})
    return digest(files)


def prepare_pair(run_dir, case_id='custom', arm_ids=None, fixture_profile='python'):
    """输入全新运行目录；返回两份正式工作区与种子清单。复制包含角色和个人记忆的整个 base。"""
    run_dir = Path(run_dir).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    if any((run_dir / name).exists() for name in ('seed', 'single', 'multi')):
        raise ValueError('实验目录已有数据，拒绝复用')
    seed = workspace_at(run_dir / 'seed')
    if case_id in BENCHMARK_IDS:
        from .benchmark_cases import seed_workspace
        case = benchmark_case(case_id)
        seed_workspace(seed, case)
        workspaces, manifest = _copy_seed(seed, run_dir, arm_ids, case_id, case['fixture'])
        manifest.update(note_ids=[n['id'] for n in case['notes']], case_hash=case_hash(case),
                        initial_plan='draft' if case['fixture_data']['plan'] else None)
        return workspaces, manifest
    profile = 'python' if case_id != 'custom' else fixture_profile
    if profile not in ('empty', 'python'):
        raise ValueError('未知初始资料类型')
    if profile == 'empty':
        return _copy_seed(seed, run_dir, arm_ids, case_id, profile)
    seed.notes.root.mkdir(parents=True, exist_ok=True)
    (seed.notes.root / 'python-self.md').write_text('# Python self\n\nself 是实例方法的第一个参数的惯用名称，表示当前实例。self.name 访问当前实例的 name 属性。self 不是 Python 关键字。\n', encoding='utf-8')
    (seed.notes.root / 'python-attributes.md').write_text('# 实例属性与类属性\n\n实例属性通常通过 self.name 赋值，不同实例可以保存不同的 name。类属性定义在类体中，查询时需区分实例与类。\n', encoding='utf-8')
    seed.learning.record('Python self', 'review', '需要练习区分实例和实例属性。')
    if case_id == 'S4':
        case = load_case()  # S4有自己的资料和评分合同，不修改原来三道题的样本。
        for note in case['notes']:
            (seed.notes.root / (note['id'] + '.md')).write_text(note['content'], encoding='utf-8')
        # 只重置新建的实验种子，绝不在业务数据目录中执行。
        with closing(storage.connect(seed.root / 'learning.sqlite')) as db:
            db.execute('DELETE FROM learning_records')
            if not storage.using_mysql():
                db.execute("DELETE FROM sqlite_sequence WHERE name='learning_records'")
            db.commit()
        for record in case['records']:
            seed.learning.record(**record)
    seed.memory.save('preferences', 'explanation', '希望先用生活例子再解释代码。', quote='先用生活例子再解释代码', source_id='fixture')
    from agent_core.context import TurnContext
    seed.plan_service.operate('create', turn=TurnContext(seed.user_id, seed.thread_id, 'fixture', '请创建Python学习计划草案'),
                              goal='Python 基础学习', background='练习样本，基础未知',
                              schedule='每次30分钟', stages=[{'title': '实例与属性', 'objective': '理解self和实例属性'}],
                              operation_key='fixture-draft')
    return _copy_seed(seed, run_dir, arm_ids, case_id, profile)


def _copy_seed(seed, run_dir, arm_ids, case_id, profile):
    """将指定种子复制到各组并核对指纹；空白背景不包含伪造学习画像和Python计划。"""
    initial = _tree_hash(seed.base)
    workspaces, hashes = {}, {}
    for arm in (arm_ids or ('single', 'multi')):
        if arm not in ('single', 'multi_serial', 'multi', 'single_all'):
            raise ValueError('未知实验组')
        destination = run_dir / arm
        copy_workspace(seed.base, destination)
        hashes[arm] = _tree_hash(destination)
        if hashes[arm] != initial:
            raise RuntimeError('复制后的种子不一致')
        workspaces[arm] = workspace_at(destination)
    return workspaces, {'seed_hash': initial, 'initial_hashes': hashes, 'profile': profile,
                        'note_ids': ([n['id'] for n in load_case()['notes']] if case_id == 'S4' else ['python-self', 'python-attributes']) if profile == 'python' else [],
                        'case_hash': case_hash(load_case()) if case_id == 'S4' else None, 'initial_plan': 'draft' if profile == 'python' else None,
                        'memory': 'frozen seed read enabled; automatic learning/summary disabled'}


def business_snapshot(workspace):
    """输入隔离工作区；返回业务表与资料文件快照。对话、请求日志和操作回执不是业务成果。"""
    tables, files = {}, {}
    ignored = ('lab_conversation', 'sqlite_', 'study_plan_events')
    from .relational_fixtures import databases
    for path in databases(workspace.base):
        with closing(storage.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            for name in names:
                if name.startswith(ignored) or name in ('agent_turn_results', 'lab_workflow_receipts'):
                    continue
                escaped = name.replace('"', '""')
                rows = [list(row) for row in db.execute(f'SELECT * FROM "{escaped}"')]
                if rows:
                    tables[path.relative_to(workspace.base).as_posix() + ':' + name] = sorted(rows, key=lambda x: json.dumps(x, default=str))
    for path in sorted(workspace.base.rglob('*')):
        relative = path.relative_to(workspace.base)
        if not path.is_file() or 'requests' in relative.parts or path.suffix in ('.sqlite', '.sqlite-wal', '.sqlite-shm'):
            continue
        if path.name in ('receipts.json',):
            continue
        files[relative.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {'tables': tables, 'files': files}


def compare_states(before, after):
    return {'changed_' + kind: sorted(k for k in set(before[kind]) | set(after[kind])
                                      if before[kind].get(k) != after[kind].get(k))
            for kind in ('tables', 'files')}


def estimate_cost(usage, prices):
    """输入完整usage和人工单价；返回估算，未知用量或单价绝不按免费计算。"""
    if not prices or not usage.get('complete'):
        return {'amount': None, 'reason': '未配置单价或用量不完整', 'estimated': True}
    amount = 0
    for row in usage.get('details', []):
        item = row.get('usage') or {}
        cached = item.get('input_token_details', {}).get('cache_read')
        if cached is None:
            return {'amount': None, 'reason': '缺少缓存计费明细', 'estimated': True}
        incoming, outgoing = item.get('input_tokens'), item.get('output_tokens')
        if incoming is None or outgoing is None or not 0 <= cached <= incoming:
            return {'amount': None, 'reason': '用量字段缺失或不一致', 'estimated': True}
        amount += ((incoming - cached) * prices['input_per_million'] + cached * prices['cached_input_per_million']
                   + outgoing * prices['output_per_million']) / 1000000
    return {'amount': amount, 'currency': prices['currency'], 'price_date': prices['date'], 'estimated': True}


def score_case(case_id, result, changes, case=None):
    """返回确定性证据检查与人工复核槽位；回答语义没有被评审前 success 始终未知。"""
    from .scoring_facts import business_changes
    changes = business_changes(changes)
    if case_id in BENCHMARK_IDS:
        from .benchmark_scoring import hard_checks
        return hard_checks(case_id, result, changes, case=case)
    if case_id == 'S4':
        from .quality_case import hard_checks
        return hard_checks(result, changes, case=case)
    failures = []
    if result.get('status') != 'completed':
        failures.append('execution_incomplete')
    events = result.get('events', [])
    finished = [e for e in events if e.get('event') == 'tool_finished' and e.get('status') == 'success']
    if case_id in CASES:
        if not any(e.get('tool') == 'read_note' and (e.get('source_id') == 'python-self' or 'python-self' in e.get('source_ids', [])) for e in finished):
            failures.append('missing_note_read_evidence')
    if case_id in ('S1', 'S2') and any(changes.values()):
        failures.append('unexpected_business_write')
    if case_id == 'S2' and not any(e.get('tool') == 'learning_records' and e.get('query_status') == 'found' for e in finished):
        failures.append('missing_learning_read_evidence')
    if case_id == 'S3':
        if not any('practice_archives' in name for name in changes['changed_tables']):
            failures.append('missing_saved_practice')
        if any('study_plan' in name for name in changes['changed_tables']):
            failures.append('plan_changed')
        allowed = {'practice_archives', 'practice_entries', 'lab_practice_bindings'}
        if changes['changed_files'] or any(name.rsplit(':', 1)[-1] not in allowed for name in changes['changed_tables']):
            failures.append('unexpected_business_write')
        if not any(e.get('tool') == 'practice_records' and e.get('arguments', {}).get('action') == 'create'
                   and e.get('arguments', {}).get('mode', 'standalone') == 'standalone'
                   for e in events if e.get('event') == 'tool_started'):
            failures.append('missing_standalone_create_evidence')
        evidence = result.get('practice_evidence', {})
        if evidence.get('created_count') != 1 or evidence.get('plan_ids') != ['']:
            failures.append('practice_count_or_binding_incorrect')
    from .layered import attach
    return attach(result, {'hard_pass': not failures, 'hard_failures': failures, 'success': None,
            'review_required': True, 'quality': {'facts': None, 'coverage': None, 'clarity': None},
            'note': '硬规则通过不是答案正确；自定义问题仅检查执行状态，需自行确认业务结果。'})


def summarize_pairs(reports):
    """输入同一预先冻结配置的配对报告；返回资源和规则统计，不把规则率写成成功率。"""
    keys = tuple(reports[0].get('arms', {})) if reports else ('single', 'multi')
    paired = [r for r in reports if set(r.get('arms', {})) == set(keys)]
    summary = {'paired': len(paired), 'unpaired': len(reports) - len(paired), 'arms': {},
               'quality_success_rate': None, 'note': '质量尚需人工评分；重复同案例不等于新增独立案例。'}
    for arm in keys:
        rows = [r['arms'][arm] for r in paired]
        known_cost = all(r['cost'].get('amount') is not None for r in rows)
        summary['arms'][arm] = {
            'execution_complete_rate': sum(r['status'] == 'completed' for r in rows) / len(rows) if rows else None,
            'hard_pass_rate': sum(r['score']['hard_pass'] for r in rows) / len(rows) if rows else None,
            'median_elapsed': statistics.median(r['elapsed'] for r in rows) if rows else None,
            'total_tokens': sum(r['usage']['total_tokens'] for r in rows) if rows and all(r['usage']['complete'] for r in rows) else None,
            'estimated_total_cost': sum(r['cost']['amount'] for r in rows) if rows and known_cost else None}
        if any('three_layer' in row['score'] for row in rows):
            statuses = [row['score'].get('three_layer',{}).get('end_to_end') for row in rows]
            summary['arms'][arm]['end_to_end'] = {
                key:sum(status is value for status in statuses)
                for key,value in [('passed',True),('failed',False),('unknown',None)]}
    return summary


def _write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding='utf-8')


def practice_bindings(workspace):
    """只读数据库中真实练习归属；不从模型声明推断普通题或阶段题。"""
    with closing(storage.connect(workspace.root / 'learning.sqlite')) as db:
        return dict(db.execute('SELECT archive_id,plan_id FROM lab_practice_bindings WHERE user_id=?', (workspace.user_id,)))


async def _run_pair(turns, config, run_dir, emit):
    from agent_core.agents import load_model
    from agent_core.dialogue_policy import static_policy_snapshot
    from agent_core.model_lifecycle import model_client_scope
    from companion_harness.request_pipeline import run_turn
    from character_profile import get_character
    # Import here so offline fixture/scoring tests never need model credentials.
    from .resume_experiment import usage_from_turns

    specs = arm_specs(config)
    spec_by_id = {s['id']: s for s in specs}
    profile = ('empty' if config['case_id'] == 'custom' else 'python') if config['fixture_profile'] == 'auto' else config['fixture_profile']
    workspaces, manifest = prepare_pair(run_dir, case_id=config['case_id'], arm_ids=list(spec_by_id), fixture_profile=profile)
    benchmark = config['case_id'] in BENCHMARK_IDS
    quality_case = benchmark_case(config['case_id']) if benchmark else load_case() if config['case_id'] == 'S4' else None
    if quality_case and case_hash(quality_case) != manifest['case_hash']:
        raise ValueError('种子准备期间案例版本发生变化，请重新开始')
    strategy = static_policy_snapshot()
    character = copy.deepcopy(get_character(character_id='muelsyse'))
    order = list(spec_by_id)
    random.SystemRandom().shuffle(order)
    report = {'run_id': run_dir.name, 'run_dir': str(run_dir), 'config': config,
              'turns': turns, 'fixture': manifest, 'order': order, 'arms': {}, 'arm_specs': specs,
              'strategy': strategy, 'character_hash': digest(character),
              'limitations': ['当前为文本与固定本地资料对照；不支持导入真实绝对路径。',
                              '自动记忆学习及摘要刷新对两组关闭，已有种子记忆仍可读。',
                              '质量须人工盲评，Token按服务商回执单独统计。']}
    _write_json(run_dir / 'manifest.json', report)
    emit({'event': 'experiment_started', 'run_id': run_dir.name, 'arm_specs': specs,
          'config': config, 'order': order, 'fixture': manifest})
    if quality_case:
        _write_json(run_dir / 'case.json', quality_case)  # 冻结本次评分标准，便于事后复核。
        from .quality_case import grading_context
        report['grading_reference'] = grading_context(workspaces['single'])
        _write_json(run_dir / 'grading-reference.json', report['grading_reference'])
    async with model_client_scope():
        model = load_model()
        report['model'] = {k: getattr(model, k, None) for k in ('model_name', 'temperature', 'max_retries')}
        for arm in order:
            spec = spec_by_id[arm]
            before = business_snapshot(workspaces[arm])
            bindings_before = practice_bindings(workspaces[arm])
            outcomes, events = [], []
            turn_evidence = []
            if benchmark:
                from .benchmark_cases import evidence
                before_evidence = evidence(workspaces[arm])
            started = time.monotonic()
            emit({'event': 'arm_started', 'arm': arm, 'label': spec['label']})
            def relay(kind, data):
                if kind == 'trace':
                    record = {**data, 'sequence': len(events) + 1,
                              'elapsed_ms': round((time.monotonic() - started) * 1000)}
                    events.append(record)
                    with (run_dir / f'{arm}-events.jsonl').open('a', encoding='utf-8') as event_file:
                        event_file.write(json.dumps(record, ensure_ascii=False, default=str) + '\n')
                    emit({'arm': arm, **record})
            (run_dir / f'{arm}-events.jsonl').touch()
            for index, question in enumerate(turns):
                try:
                    result = await run_turn(workspaces[arm], question, model, copy.deepcopy(character), copy.deepcopy(strategy),
                                            executor=spec['executor'], tool_visibility=spec['tool_visibility'], uniform_profile=config['context_profile']=='uniform', max_decisions=config['max_decisions'], concurrency=spec['concurrency'],
                                            learn_memory=False, web=False, vision=False,
                                            message_id=f'case-turn-{index}', emit=relay)
                except TimeoutError:
                    result = {'status': 'incomplete', 'answer': '请求超时。', 'stop_reason': 'request_timeout'}
                except Exception as error:
                    result = {'status': 'failed', 'answer': '本组执行异常，检查已保存的事件与成果；其他组继续运行。',
                              'stop_reason': 'execution_error', 'error_type': type(error).__name__}
                outcomes.append(result)
                if benchmark:
                    turn_evidence.append(evidence(workspaces[arm]))
                    _write_json(run_dir / f'{arm}-turn-{index+1}.json',
                                {'question': question, 'result': result, 'state': turn_evidence[-1]})
                if result.get('status') != 'completed':
                    break
            usage = usage_from_turns(outcomes)
            budget_data = {'mode':'observe', 'config':{}, 'usage_incomplete':not usage['complete']}
            after = business_snapshot(workspaces[arm])
            bindings_after = practice_bindings(workspaces[arm])
            new_ids = sorted(set(bindings_after) - set(bindings_before))
            changes = compare_states(before, after)
            arm_result = {'status': 'completed' if len(outcomes) == len(turns) and all(o['status'] == 'completed' for o in outcomes) else 'incomplete',
                          'answer': outcomes[-1].get('answer', '') if outcomes else '', 'turn_outcomes': outcomes,
                          'events': events, 'usage': usage, 'budget': budget_data,
                          'elapsed': round(time.monotonic() - started, 3), 'changes': changes,
                          'practice_evidence': {'created_count': len(new_ids), 'archive_ids': new_ids,
                                                'plan_ids': [bindings_after[k] or '' for k in new_ids]},
                          'cost': estimate_cost(usage, config.get('prices'))}
            if any(o['status'] == 'failed' for o in outcomes):
                arm_result['status'] = 'failed'
            arm_result['stop_reason'] = outcomes[-1].get('stop_reason', '') if outcomes else ''
            from .presentation import execution_view
            from .artifacts import collect_deliverables
            arm_result.update(execution_view(events))
            try:
                arm_result['deliverables'] = collect_deliverables(workspaces[arm], before, after, run_dir, arm)
            except (OSError, ValueError, sqlite3.Error) as error:
                arm_result.update(deliverables=[], artifact_error=type(error).__name__)
            if benchmark:
                arm_result.update(before_evidence=before_evidence, turn_evidence=turn_evidence)
            first = next((e for e in events if e.get('event') == 'tool_finished'
                          and e.get('status') == 'success' and e.get('tool') != 'activate_tools'
                          and (e.get('query_status') == 'found' or e.get('saved') or e.get('source_id'))), None)
            arm_result['first_result_seconds'] = (first['elapsed_ms'] / 1000 if first else
                                                  arm_result['elapsed'] if arm_result['status']=='completed' else None)
            arm_result['first_result_kind'] = first.get('tool') if first else 'final_answer' if arm_result['status']=='completed' else None
            arm_result['execution_spec'] = spec
            arm_result['score'] = score_case(config['case_id'], arm_result, changes, case=quality_case)
            report['arms'][arm] = arm_result
            _write_json(run_dir / f'{arm}-before.json', before)
            _write_json(run_dir / f'{arm}-after.json', after)
            _write_json(run_dir / f'{arm}-result.json', arm_result)
            emit({'event': 'arm_result', 'arm': arm, 'result': arm_result})
            emit({'event': 'arm_completed', 'arm': arm, 'status': arm_result['status']})
        if quality_case:
            from .quality_case import judge_answer, attach_quality
            if benchmark:
                from .benchmark_scoring import judge_answer
            judge_order = list(spec_by_id)
            random.SystemRandom().shuffle(judge_order)
            # 在两组业务执行都结束后才评分。评委用量单列，不占用被测Agent的预算。
            for arm in judge_order:
                emit({'event': 'quality_judge_started', 'arm': arm})
                judgment = await judge_answer(model, report['arms'][arm] if benchmark else report['arms'][arm]['answer'], quality_case,
                                              context=report['grading_reference'])
                attach_quality(report['arms'][arm]['score'], judgment)
                if benchmark:
                    score = report['arms'][arm]['score']
                    score['model_suggested_pass'] = bool(score['hard_pass'] and judgment.get('model_quality_pass') and judgment.get('semantic_hard_pass')) if judgment['status'] == 'scored' else None
                    score['model_suggested_delivery_pass'] = bool(score.get('delivery_hard_pass') and judgment.get('model_quality_pass') and judgment.get('semantic_hard_pass')) if judgment['status'] == 'scored' else None
                _write_json(run_dir / f'{arm}-judgment.json', judgment)
                _write_json(run_dir / f'{arm}-result.json', report['arms'][arm])
                emit({'event': 'quality_judge_finished', 'arm': arm, 'status': judgment['status'],
                      'score': judgment['total']})
                emit({'event': 'arm_result', 'arm': arm, 'result': report['arms'][arm]})
            judgings = [report['arms'][a]['score']['quality'] for a in spec_by_id]
            report['grading'] = {'case_id': quality_case['id'], 'version': quality_case['version'],
                                 'case_hash': case_hash(quality_case), 'rubric': quality_case['rubric'],
                                 'pass_rule': quality_case['pass_rule'], 'order': judge_order,
                                 'model_calls': sum(len(j['attempts']) if 'attempts' in j else 1 for j in judgings),
                                 'total_tokens': sum(j['usage']['total_tokens'] for j in judgings)
                                     if all(j['usage_complete'] for j in judgings) else None,
                                 'elapsed': round(sum(j['elapsed'] for j in judgings), 3),
                                 'note': '质量评委开销单列；建议合格并非人工已确认成功。'}
    a, b = report['arms']['single'], report['arms']['multi']
    report['comparison'] = {'direction': 'multi - single', 'elapsed_difference': b['elapsed'] - a['elapsed'],
                            'token_difference': b['usage']['total_tokens'] - a['usage']['total_tokens'] if a['usage']['complete'] and b['usage']['complete'] else None,
                            'quality_winner': None, 'note': '单次结果不是统计结论；请完成盲评。'}
    report['contrasts'] = []
    pairs = [('single', 'multi')]
    if 'multi_serial' in spec_by_id:
        pairs.extend([('single', 'multi_serial'), ('multi_serial', 'multi')])
    if 'single_all' in spec_by_id:
        pairs.append(('single_all', 'single'))
    for left, right in pairs:
        baseline, candidate = report['arms'][left], report['arms'][right]
        report['contrasts'].append({'from': left, 'to': right,
            'elapsed_difference': round(candidate['elapsed'] - baseline['elapsed'], 3),
            'token_difference': candidate['usage']['total_tokens'] - baseline['usage']['total_tokens']
                if baseline['usage']['complete'] and candidate['usage']['complete'] else None})
    _write_json(run_dir / 'report.json', report)
    review_order = order.copy()
    random.SystemRandom().shuffle(review_order)
    lines = ['# 盲评表', '', '先不要查看report.json、review_mapping.json及模型评分，避免架构和评分先入为主。', '', '任务：' + ' / '.join(turns)]
    if quality_case:
        lines += ['', '依据case.json中的原始资料评分。每项0/1/2；总分=各项权重×分值÷2之和。']
        for rule in quality_case['rubric']:
            lines += ['', f'- {rule["name"]}（{rule["weight"]}分）：' + json.dumps(rule['anchors'], ensure_ascii=False)]
        lines += ['', '建议合格门槛：硬规则通过、总分至少80、概念与诊断均为2，其余无0。模型评分仅作建议。']
    else:
        lines += ['', '事实、覆盖、清晰度各0/1/2分；事实与覆盖均为2且硬规则通过才算正确完成。']
    review_labels = ('候选甲', '候选乙', '候选丙', '候选丁')[:len(review_order)]
    for label, arm in zip(review_labels, review_order):
        lines += ['', '## 候选 ' + label, '', report['arms'][arm]['answer'], '',
                  ('概念：__；诊断：__；顺序：__；动手自检：__；来源：__；证据：__' if quality_case
                   else '事实：__；覆盖：__；清晰：__；证据：__')]
    (run_dir / 'human_review.md').write_text('\n'.join(lines), encoding='utf-8')
    _write_json(run_dir / 'review_mapping.json', dict(zip(review_labels, review_order)))
    return report


def run_pair(question, config, root, emit=None):
    """同步入口；每次创建新实验，两条路线按随机顺序执行，绝不访问正式用户数据目录。"""
    config = validate_config(config)
    turns = [question] if isinstance(question, str) else question
    if not isinstance(turns, list) or not turns or any(not isinstance(q, str) or not q.strip() for q in turns):
        raise ValueError('需要至少一条非空问题')
    from companion_harness.local_files import requested_paths
    if any(requested_paths(q) for q in turns):
        raise ValueError('对照实验仅使用固定样本，不导入本机绝对路径；请在正式项目读取文件')
    expected_turns = benchmark_case(config['case_id'])['turns'] if config['case_id'] in BENCHMARK_IDS else [CASES.get(config['case_id'])]
    if config['case_id'] in BENCHMARK_IDS and turns == expected_turns[:1]:
        turns = expected_turns  # 网页展示首轮；冻结多轮案例由服务端展开，不能由模型改题。
    if config['case_id'] in CASES and turns != expected_turns:
        config['case_id'] = 'custom'  # 改写问题后不套用原题评分规则。
    root = resolve_path(root)
    root.mkdir(parents=True, exist_ok=True)
    run_dir = root / (time.strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:10])
    run_dir.mkdir()
    try:
        return asyncio.run(_run_pair(turns, config, run_dir, emit or (lambda record: None)))
    except Exception as error:
        _write_json(run_dir / 'error.json', {'status': 'failed', 'error_type': type(error).__name__, 'message': str(error)[:1000]})
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', choices=list(CASES), default='S1')
    parser.add_argument('--question')
    parser.add_argument('--root', type=Path, default=REPORTS_ROOT)
    parser.add_argument('--repeat', type=int, default=1)
    parser.add_argument('--config', type=Path, help='实验配置与可选单价JSON文件')
    parser.add_argument('--mode', choices=['pair', 'abc', 'abcd'], help='pair兼容两组；abc为单/多串行/多并发三组')
    args = parser.parse_args()
    if not 1 <= args.repeat <= 10:
        parser.error('repeat必须为1～10')
    config = json.loads(args.config.read_text(encoding='utf-8-sig')) if args.config else {}
    if args.mode:
        config['comparison_mode'] = args.mode
    config['case_id'] = 'custom' if args.question else args.case
    reports = []
    for _ in range(args.repeat):
        report = run_pair(args.question or CASES[args.case], config, args.root)
        reports.append(report)
        print('报告：', Path(report['run_dir']) / 'report.json')
        for arm, result in report['arms'].items():
            print(arm, result['status'], result['usage']['total_tokens'], result['score'])
    summary_path = args.root / ('summary-' + uuid4().hex[:10] + '.json')
    _write_json(summary_path, {'summary': summarize_pairs(reports), 'run_ids': [r['run_id'] for r in reports]})
    print('配对汇总：', summary_path)


if __name__ == '__main__':
    main()
