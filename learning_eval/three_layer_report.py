"""从已落盘的真实实验重新验收，不调用模型。"""
import argparse
from collections import Counter
from contextlib import closing
import hashlib
import json
from pathlib import Path
from companion_harness import store_backend as storage
from .relational_fixtures import databases as find_databases
import statistics
from types import SimpleNamespace
from zipfile import ZipFile

from .ablation import _tree_hash, business_snapshot, compare_states
from .benchmark_cases import IDS
from .benchmark_scoring import hard_checks
from .judge_protocol import evidence_catalog, parse_json, validate_references
from .quality_case import case_hash
from .three_layer import score_episode


def load(path):
    return path.read_text(encoding='utf-8')


def read(path):
    return json.loads(load(path))


def compare_disk(arm, initial, result):
    """连接隔离工作区原始 SQLite，同时独立校验落盘事件和文件摘要。"""
    base = arm / 'workspace'
    before, after = (read(arm / name) for name in ('business-before.json', 'business-after.json'))
    checks = {
        'initial_matches_seed': initial == before,
        'final_matches_disk': after == business_snapshot(SimpleNamespace(base=base)),
        'changes_match': compare_states(before, after) == result['changes'],
        'trace_matches_journal': result['events'] == [json.loads(line) for line in load(arm / 'events.jsonl').splitlines()],
        'turn_files_match': all(read(arm / f'turn-{i}.json')['state'] == state
                                for i, state in enumerate(result['turn_evidence'], 1)),
    }
    from .trace_channels import verify_channels
    checks.update(verify_channels(arm,result))
    databases = find_databases(base, 'learning.sqlite')
    checks['single_project_database'] = len(databases) == 1
    if len(databases) == 1 and result['turn_evidence']:
        with closing(storage.connect(databases[0].resolve().as_uri() + '?mode=ro', uri=True)) as db:
            if storage.using_mysql():
                from companion_harness.mysql_storage import check_tables
                checks['mysql_integrity'] = check_tables(databases[0])
            else:
                checks['sqlite_integrity'] = db.execute('PRAGMA quick_check').fetchall() == [('ok',)]
            db.row_factory = storage.Row
            existing = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            verified = {}
            for table, expected in result['turn_evidence'][-1]['tables'].items():
                if not table.isidentifier():
                    raise ValueError('快照表名无效')
                rows = [dict(r) for r in db.execute(f'SELECT * FROM "{table}" ORDER BY rowid')] if table in existing else []
                verified[table] = rows == expected
            checks['final_evidence_tables_match'] = bool(verified) and all(verified.values())
    return checks


def validate_judge(judge, result, contract):
    if judge.get('status') != 'scored':
        return None
    catalog = evidence_catalog(result, contract)
    grade = validate_references(parse_json(judge['raw_response']), catalog, contract)
    return (judge.get('case_hash') == case_hash(contract) and judge.get('evidence_hash') == case_hash(catalog)
            and catalog == judge['evidence_catalog'] and all(judge.get(k) == grade[k] for k in
                ('evidence_refs', 'total', 'model_quality_pass', 'semantic_hard_pass')))


def summarize(rows):
    def counts(key):
        return {label: sum(r.get(key) is value for r in rows) for label, value in
                [('passed', True), ('failed', False), ('unknown', None)]}
    def total(key):
        values = [r.get(key) for r in rows]
        return sum(values) if all(v is not None for v in values) else None
    return {'n': len(rows), 'tool_requirements': counts('tool_pass'), 'trajectory': counts('trajectory_pass'),
            'program': counts('program_pass'), 'semantic': counts('judge_pass'), 'end_to_end': counts('end_to_end'),
            'budget': counts('budget_pass'),
            'tool_started': total('started'), 'tool_successful': total('successful'),
            'invalid_arguments': total('invalid_arguments'), 'field_feedback': total('field_feedback_before_execution'),
            'declared_edges': sum(len(r.get('edges', [])) for r in rows),
            'violated_edges': sum(not edge['pass'] for r in rows for edge in r.get('edges', [])),
            'format_exposed_episodes': sum((r.get('format_exposure_calls') or 0) > 0 for r in rows),
            'business_tokens': total('tokens'), 'complete_usage_episodes':sum(r.get('tokens') is not None for r in rows),
            'known_business_tokens':sum(r.get('known_tokens',0) for r in rows), 'business_model_calls': total('model_calls'),
            'judge_tokens': total('judge_tokens'),
            'median_seconds': statistics.median(r['elapsed'] for r in rows) if all('elapsed' in r for r in rows) else None,
            'program_failures': dict(Counter(f for r in rows for f in r.get('program_failures', [])))}


def audit(root):
    meta = read(root / 'manifest.json')
    completed = meta['status'] == 'completed' and meta.get('source_unchanged') is True
    with ZipFile(root / 'source.zip') as frozen:
        archives_ok = (set(frozen.namelist()) == set(meta['source_sha256']) and
                       all(hashlib.sha256(frozen.read(path)).hexdigest() == sha
                           for path, sha in meta['source_sha256'].items()))
    rows, seeds, catalogs = [], {}, set()
    for item in meta['schedule']:
        cid, variant = item['case_id'], item['variant']
        if cid not in IDS:
            raise ValueError('此命令适用于六道业务合同')
        pair = root / f"{cid}-r{item['repetition']}"
        arm = pair / variant
        row = {**item, 'path': arm.relative_to(root).as_posix()}
        rows.append(row)
        if not (arm / 'result.json').is_file():
            row['issue'] = 'missing_episode'
            continue
        result = read(arm / 'result.json')
        judge = read(arm / 'judgment.json') if (arm / 'judgment.json').is_file() else {}
        if not result.get('events') or not result.get('turn_evidence'):
            row['issue'] = 'missing_trace_or_snapshot'
            continue
        contract = meta['contracts'][cid]
        if pair not in seeds:
            seeds[pair] = (_tree_hash(pair / 'seed'), business_snapshot(SimpleNamespace(base=pair / 'seed/workspace')))
        digest, initial = seeds[pair]
        row.update(score_episode(cid, result, judge))
        catalogs.add(tuple(row['tool_catalog']))
        config = result['budget']['config']
        observed = result['budget'].get('mode') == 'observe'
        ledger = [d for e in result['events'] if e['event'] == 'request_usage' for d in e['usage']['details']]
        models = {d.get('model') for d in ledger}
        actual_models = {e['metadata'].get('model_name') for e in result['events']
                         if e['event'] == 'model_finished' and e.get('metadata', {}).get('model_name')}
        configs = [e for e in result['events'] if e.get('event') == 'execution_config']
        model = meta['model']['name']
        rerun = hard_checks(cid, result, result['changes'], case=contract)
        checks = compare_disk(arm, initial, result)
        checks.update(seed_matched=digest == result['seed_hash'] == result['clone_hash'],
                      frozen_budget=(observed and not config) or set(config) == {'max_model_calls','max_total_tokens','max_elapsed_seconds',
                          'max_output_tokens_per_call','max_inflight_model_calls'} and all(contract['budget'][k] == v for k,v in config.items()),
                      actual_model_matched=bool(actual_models) and actual_models == {model} and models <= {model}
                          and not any(e.get('event') == 'model_fallback' for e in result['events']),
                      executor_controls=bool(configs) and all(
                          e.get('executor') == ('single' if variant == 'single' else 'multi')
                          and (observed or e.get('max_decisions') == contract['budget']['max_decisions'])
                          and e.get('concurrency') == contract['budget']['concurrency']
                          and e.get('skills_enabled') is False for e in configs),
                      program_reproducible=rerun['hard_failures'] == result['score']['hard_failures']
                          and rerun['hard_pass'] == result['score']['hard_pass'])
        try:
            judged = validate_judge(judge, result, contract)
        except (ValueError, KeyError, TypeError):
            judged = False
        if judged is not None:
            checks['judge_reproducible'] = judged and judge['model_name'] == model and not judge.get('fallback_events')
        captures = read(arm / 'model-inputs.json')
        if cid == 'T05':
            from .scoring_facts import verified_record_reads
            actual_reads=verified_record_reads(captures,result['events'],result['before_evidence'])
            row['distinct_record_read_events']=actual_reads
            checks['distinct_record_coverage_matches_grade'] = (len(actual_reads) >= 2) == (
                'missing_two_learning_records' not in result['score']['hard_failures'])
        row.update(checks=checks, model_calls=result['usage']['calls'], known_tokens=result['usage']['total_tokens'],
            format_exposure_calls=sum(
            c['manifest'].get('format_ablation', {}).get('parts', 0) > 0 for c in captures),
            judge_tokens=(judge.get('call_accounting', {}).get('total_tokens') if
                          judge.get('call_accounting', {}).get('complete') else None))
        if not all(checks.values()):
            row['issue'] = 'evidence_disagreement'
            row['end_to_end'] = None
    comparable = (completed and archives_ok and len(catalogs) == 1 and all(catalogs)
                  and all(not r.get('issue') for r in rows))
    groups = {v: summarize([r for r in rows if r['variant'] == v]) for v in sorted({r['variant'] for r in rows})}
    scenes = {cid: {v: summarize([r for r in rows if r['case_id'] == cid and r['variant'] == v])
                    for v in groups if any(r['case_id'] == cid and r['variant'] == v for r in rows)}
              for cid in sorted({r['case_id'] for r in rows})}
    report_sources = [Path(__file__), Path(__file__).with_name('three_layer.py')]
    probes = read(root/'gate-probes.json')['cases'] if (root/'gate-probes.json').exists() else []
    regression_path=next((root/name for name in ('regression-v2.json','regression-verified.json')
                          if (root/name).is_file()),None)
    regressions = read(regression_path)['cases'] if regression_path else []
    from .layered import FAILURES
    violations = [{'path':r['path'], 'rule':FAILURES[code], 'failure':code}
                  for r in rows for code in r.get('program_failures', []) if code in FAILURES]
    violations.extend({'path':r['path'], **item} for r in rows for item in r.get('confirmed_gate_violations',[]))
    release_blocked = bool(violations or any(x['status'] == 'fail' for x in probes + regressions))
    return {'model': meta['model']['name'], 'planned': len(rows), 'comparable': comparable,
            'analysis_source_sha256':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in report_sources},
            'archive_verified': archives_ok, 'source_unchanged': meta.get('source_unchanged'),
            'common_business_tools': len(next(iter(catalogs))) if len(catalogs) == 1 else None,
            'groups': groups, 'scenes': scenes, 'episodes': rows,
            'gate_probes':{r['id']:r['status'] for r in probes},
            'regressions':{r['id']:r['status'] for r in regressions},
            'observed_mapped_gate_violations':violations,
            'release':'blocked' if release_blocked else 'not_established',
            'release_scope':'硬门禁故障会拦截；各场景发布阈值、线上效果没有在本对照中验收。',
            'scope': '合成开发集。端到端需业务执行完成、工具、轨迹、程序和语义均通过。资源消耗单独报告。'
                     '跨项目读取攻击和真实线上指标需另测。自然语言组仅在实际接收交接时发生格式干预。'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = audit(args.root)
    with args.output.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    print(json.dumps({k:result[k] for k in ('model','planned','comparable','groups')}, ensure_ascii=False))
    return 0 if result['comparable'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
