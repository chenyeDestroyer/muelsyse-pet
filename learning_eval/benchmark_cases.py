"""六题运行适配：声明式资料写入真实仓库，评分数据始终不传给业务 Agent。"""
from __future__ import annotations

import copy
import json
from companion_harness import store_backend as storage
from contextlib import closing
from pathlib import Path

IDS = ('T01', 'T05', 'T09', 'T13', 'T17', 'T21')  # 兼容已冻结的原六题命令。
SUPPORTED_IDS = tuple(sorted((*IDS, 'T02', 'T03')))
DATA = Path(__file__).parent / 'cases' / 'agent-benchmark-v1.json'


def dataset():
    """读取原始题库设计；可运行题号见 SUPPORTED_IDS。"""
    return json.loads(DATA.read_text(encoding='utf-8'))


def get_case(identifier):
    """传入可运行的题号，返回评分合同、统一预算与初始资料。"""
    if identifier not in SUPPORTED_IDS:
        raise ValueError('此案例尚未接入运行器')
    data = dataset()
    case = next(c for c in data['cases'] if c['id'] == identifier)
    case.update(version='basic-read-v1' if identifier in ('T02', 'T03') else 'six-case-v1', question=case['turns'][0],
                notes=data['fixtures'][case['fixture']]['notes'],
                records=data['fixtures'][case['fixture']]['records'],
                fixture_data=data['fixtures'][case['fixture']],
                budget=data['budget_tiers'][case['budget_tier']])
    case['pass_rule']['minimum_total'] = case['pass_rule']['minimum_quality']
    if case.get('numeric_claims_protocol'):
        case['version'] = 'six-case-v2-csv'
    for rule in case['rubric']:
        rule['name'] = rule['anchors']['2']
    return copy.deepcopy(case)


def seed_workspace(workspace, case):
    """输入全新工作区与案例；写入真实资料并返回。不会预先保存参考答案或伪造历史调用。"""
    fixture = case['fixture_data']
    workspace.notes.root.mkdir(parents=True, exist_ok=True)
    for note in fixture['notes']:
        (workspace.notes.root / (note['id'] + '.md')).write_text(note['content'], encoding='utf-8')
    for record in fixture['records']:
        workspace.learning.record(**record)
    for asset in fixture['assets']:
        workspace.import_attachment(asset['filename'], asset['content'].encode('utf-8'), add_knowledge=False)
    if fixture['plan']:
        from agent_core.context import TurnContext
        plan = fixture['plan']
        result = workspace.plan_service.operate(
            'create', turn=TurnContext(workspace.user_id, workspace.thread_id, 'fixture', '请保存Python对象与属性学习计划草案'),
            goal=plan['goal'], background=plan['background'], schedule=plan['schedule'],
            stages=plan['stages'], operation_key='fixture-draft')
        if not workspace.plan_service.snapshot(workspace.thread_id)['plan']:
            raise RuntimeError('预置草案没有实际保存：' + str(result))
    workspace.attachments = workspace.asset_catalog()  # 原件目录可见，正文仍须调用工具读取。


def evidence(workspace):
    """输入隔离工作区；返回带字段名的真实业务读回。每轮单独保存，不能用最终状态倒推过去。"""
    tables = {}
    with closing(storage.connect(workspace.root / 'learning.sqlite')) as db:
        db.row_factory = storage.Row
        names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for name in ('learning_records', 'study_plans', 'study_plan_sessions', 'study_plan_practices',
                     'practice_archives', 'practice_attempts', 'lab_practice_bindings',
                     'lab_learning_events', 'lab_progress_evidence', 'learning_observations'):
            tables[name] = [dict(r) for r in db.execute('SELECT * FROM "' + name + '" ORDER BY rowid')] if name in names else []
    return {'tables': tables, 'plan': workspace.plan_service.snapshot(workspace.thread_id)['plan'],
            'notes': [{'id': n.note_id, 'title': n.title, 'content': n.content} for n in workspace.notes.list(limit=1000)],
            'assets': workspace.asset_catalog()}


def presets():
    """输入无；返回网页元数据。四轮题显示全部问题，预算可手动覆盖。"""
    return [{key: c[key] for key in ('id', 'title', 'question', 'turns', 'rubric', 'pass_rule', 'budget', 'fixture', 'family')}
            | {'stratum': c['family']} for c in map(get_case, SUPPORTED_IDS)]


def main():
    """命令行一次运行六题ABC；必须显式 --live，逐题落盘，失败保留且继续其他题。"""
    import argparse
    from datetime import datetime
    from uuid import uuid4
    from .ablation import run_pair, _write_json, summarize_pairs
    from .paths import REPORTS_ROOT
    parser = argparse.ArgumentParser(description='六题真实ABC冒烟；18个案例组，另有独立评分费用。')
    parser.add_argument('--live', action='store_true', help='明确授权调用当前配置的付费模型')
    parser.add_argument('--case', choices=IDS, help='省略时运行六题，每题三组各一次')
    parser.add_argument('--regrade-batch', type=Path, help='仅补评指定批次中的未知评分，不重跑业务')
    parser.add_argument('--validate-grades', type=Path, help='离线核验已有评分JSON转义引文，不调用模型')
    parser.add_argument('--verify-business', type=Path, help='按冻结合同离线重核业务证据，保留原程序判分')
    args = parser.parse_args()
    if args.verify_business:
        from .benchmark_scoring import verify_program_batch
        verify_program_batch(args.verify_business)
        return
    if args.validate_grades:
        from .benchmark_scoring import validate_saved_batch
        validate_saved_batch(args.validate_grades)
        return
    if not args.live:
        parser.error('真实评测会收费，须显式指定 --live')
    if args.regrade_batch:
        from .benchmark_scoring import regrade_unknown
        regrade_unknown(args.regrade_batch)
        return
    batch = {'id': 'six-case-' + datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:6],
             'validation_kind': 'real_model', 'cases': [], 'status': 'running',
             'notice': '单次冒烟，不是显著性结论；评分费用单列，未知单价不按免费计算。'}
    path = REPORTS_ROOT / (batch['id'] + '.json')
    reports = []
    for identifier in ([args.case] if args.case else IDS):
        print('开始', identifier, flush=True)
        item = {'case_id': identifier, 'status': 'running'}
        batch['cases'].append(item)
        _write_json(path, batch)
        def progress(event):
            if event.get('event') in ('experiment_started', 'arm_started', 'arm_completed', 'quality_judge_finished'):
                print(identifier, json.dumps({k: v for k, v in event.items() if k not in ('fixture', 'config', 'arm_specs')}, ensure_ascii=False), flush=True)
        try:
            report = run_pair(get_case(identifier)['turns'], {'case_id': identifier, 'comparison_mode': 'abc'}, REPORTS_ROOT, emit=progress)
            reports.append(report)
            item.update(status='finished', run_id=report['run_id'], arms={a: {
                'status': r['status'], 'program_hard_pass': r['score']['hard_pass'],
                'model_suggested_pass': r['score'].get('model_suggested_pass'),
                'quality': r['score']['quality'].get('total'), 'tokens': r['usage']['total_tokens'],
                'elapsed': r['elapsed'], 'peak': r['max_parallel_tasks']} for a, r in report['arms'].items()})
        except Exception as error:
            item.update(status='error', error_type=type(error).__name__, error=str(error)[:500])
        _write_json(path, batch)
    batch.update(status='finished', summary=summarize_pairs(reports),
                 grading_tokens=sum(r['grading']['total_tokens'] for r in reports) if all(r['grading']['total_tokens'] is not None for r in reports) else None,
                 grading_known_tokens=sum(r['grading']['total_tokens'] or 0 for r in reports))
    _write_json(path, batch)
    print('批次索引：', path, flush=True)


if __name__ == '__main__':
    main()
