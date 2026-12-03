"""Offline reconciliation. Run as a module with --batch and optionally --output."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from agent_core.usage import UsageLedger, response_usage, usage_complete

TOKEN_KEYS = ('input_tokens', 'output_tokens', 'total_tokens')


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def aggregate(rows):
    known = [row['usage'] for row in rows if usage_complete(row.get('usage'))]
    return {
        'calls': len(rows), 'missing_usage': len(rows) - len(known),
        'status': dict(Counter(row['status'] for row in rows)),
        **{key: sum(u[key] for u in known) for key in TOKEN_KEYS},
    }


def check_snapshot(snapshot, rows):
    summary = aggregate(rows)
    def details_by_id(details):
        accounting = ('status', 'usage', 'usage_complete', 'usage_source', 'provider', 'model', 'task_id',
                      'label', 'phase', 'skill_ids', 'skill_versions', 'attempt')
        return {(row['request_id'], row['call_id']): {k: row.get(k) for k in accounting} for row in details}

    recorded, reported = details_by_id(rows), details_by_id(snapshot['details'])
    return (len(reported) == len(snapshot['details']) and reported == recorded
            and all(snapshot[key] == summary[key] for key in (*TOKEN_KEYS, 'calls'))
            and (not snapshot.get('complete') or summary['missing_usage'] == 0))


def reconcile(root):
    manifest = read(root / 'manifest.json')
    transport = [json.loads(s) for s in (root / 'transport.jsonl').read_text(encoding='utf-8').splitlines() if s]
    sent = Counter(e['request_id'] for e in transport if e['event'] == 'sent')
    first = Counter(e['request_id'] for e in transport if e['event'] == 'sent' and e['attempt'] == 1)
    physical = Counter(e['event'] for e in transport)
    issues, pending, rows_by_arm = [], [], defaultdict(lambda: defaultdict(list))
    request_ids, receipts = set(), set()
    phases = defaultdict(list)
    skill_calls = 0
    journal_count = Counter()
    manifest_finished = manifest['status'] == 'completed'
    variants = {'compare': ('single', 'multi', 'prose'), 'alternatives': ('single', 'prose')}.get(
        manifest['variant'], (manifest['variant'],))
    expected_arms = {root / (cid + '-r1') / variant for cid in manifest['selected_cases'] for variant in variants}
    completed_arms = 0
    for path in sorted(root.glob('*-r*/*/**/usage.jsonl')) + sorted(root.glob('*-r*/*/judge-usage.jsonl')):
        arm = root.joinpath(*path.relative_to(root).parts[:2])
        kind = 'judge' if path.name == 'judge-usage.jsonl' else 'product'
        ledger = UsageLedger.recover(path).snapshot()
        rid = ledger['request_id']
        journal_count[kind] += 1
        if rid in request_ids:
            issues.append([str(arm.relative_to(root)), 'duplicate_request_id'])
        request_ids.add(rid)
        rows = ledger['details']
        if ledger['request_status'] == 'interrupted' and not manifest_finished:
            # Recover() is for closed journals and labels unfinished calls interrupted.
            # During a live audit they must remain pending until a terminal record arrives.
            for row in rows:
                if row['status'] == 'interrupted' and row.get('ended_at') is None:
                    row['status'] = 'pending'
        # The transport log includes MiniMax only. Other providers may have separate receipts.
        chat = [r for r in rows if r['provider'] == 'minimax']
        incomplete = ledger['request_status'] == 'interrupted'
        if incomplete and not manifest_finished:
            pending.append(str(arm.relative_to(root)))
        elif not ledger['journal_complete'] or len(chat) != first[rid]:
            issues.append([str(arm.relative_to(root)), kind, 'incomplete_journal_or_first_send_count', len(chat), first[rid]])
        for row in rows:
            key = (rid, row['call_id'])
            if key in receipts:
                issues.append([str(arm.relative_to(root)), 'duplicate_receipt'])
                continue
            receipts.add(key)
            rows_by_arm[arm][kind].append(row)
            phases[f"{kind}/{row['label']}/{row['phase']}"].append(row)
            skill_calls += bool(row.get('skill_ids'))
    unknown = set(sent) - request_ids
    if unknown:
        issues.append(['transport_without_journal', len(unknown)])
    if manifest_finished:
        for absent in sorted(expected_arms - set(rows_by_arm)):
            issues.append([str(absent.relative_to(root)), 'no_journals_for_planned_arm'])
    for unexpected in sorted(set(rows_by_arm) - expected_arms):
        issues.append([str(unexpected.relative_to(root)), 'unplanned_arm'])
    product, judges, extra_judge_calls = [], [], 0
    for arm, groups in rows_by_arm.items():
        if (arm/'result.json').is_file() and (arm/'judgment.json').is_file():
            completed_arms += 1
        product.extend(groups['product'])
        judges.extend(groups['judge'])
        for kind, filename, key in [('product', 'result.json', 'usage'), ('judge', 'judgment.json', 'call_accounting')]:
            path = arm / filename
            if not path.exists():
                if manifest_finished:
                    issues.append([str(arm.relative_to(root)), 'missing_' + filename])
                continue
            value = read(path)
            if not check_snapshot(value[key], groups[kind]):
                issues.append([str(arm.relative_to(root)), 'aggregate_mismatch_' + kind])
            if kind == 'judge':
                attempts = value.get('attempts', [])
                extra_judge_calls += max(0, len(attempts)-1)
                attempt_usage = aggregate([{'usage': a.get('usage'), 'status': a['status']} for a in attempts])
                if all(a.get('usage_complete') for a in groups[kind]) and (
                        any(attempt_usage[k] != value[key][k] for k in TOKEN_KEYS)
                        or any((value.get('usage') or {}).get(k) != value[key][k] for k in TOKEN_KEYS)):
                    issues.append([str(arm.relative_to(root)), 'judge_attempt_token_mismatch'])
                if len(attempts) != len(groups[kind]):
                    issues.append([str(arm.relative_to(root)), 'judge_attempt_count_mismatch'])
    retried = sum(sent.values()) - sum(first.values())
    limited = Counter((e['request_id'], e['attempt']) for e in transport if e['event'] == 'rate_limited')
    attempts = Counter((e['request_id'], e['attempt']) for e in transport if e['event'] == 'sent')
    if any(count > limited[rid, attempt - 1] for (rid, attempt), count in attempts.items() if attempt > 1):
        issues.append(['retry_without_corresponding_rate_limit'])
    if not transport:
        issues.append(['missing_transport_evidence'])
    if not expected_arms:
        issues.append(['empty_plan'])
    return {
        'batch_status': manifest['status'], 'model': manifest['model'], 'journals': dict(journal_count),
        'planned_arms': len(expected_arms), 'arms_with_both_results': completed_arms,
        'physical_sent': sum(sent.values()), 'first_sends': sum(first.values()),
        'physical_retries': retried, 'transport_events': dict(physical),
        'product': aggregate(product), 'judge': aggregate(judges), 'combined': aggregate(product + judges),
        'extra_judge_protocol_calls': extra_judge_calls,
        'breakdown_by_scope_label_phase': {key: aggregate(rows) for key, rows in sorted(phases.items())},
        'skill_tagged_calls_already_in_totals': skill_calls,
        'open_requests': pending, 'discrepancies': issues,
        'reconciled': manifest_finished and not issues,
        'all_dispatches_have_reported_usage': manifest_finished and not issues and not retried
            and not any(not usage_complete(row.get('usage')) for row in product + judges),
        'limits': [
            'Transport events are SDK dispatches and rate-limit notifications. There is no independent successful HTTP status or invoice.',
            'Concurrent calls share a request_id in transport.jsonl. Physical sends reconcile at request level, not per call_id.',
            'A retry is another physical dispatch, not another logical callback. Rejected attempts without usage have unknown cost.',
            'Skill-routing is the supervisor/single phase before activation. Skill-tagged and per-phase rows describe the same receipts.',
            'Judge is identified by its dedicated journal. A protocol repair after a model reply is another logical and physical request.',
        ],
    }


class UsageReconciliationTests(unittest.TestCase):
    def test_complete_provider_total_supersedes_partial_message_and_is_charged_once(self):
        msg = SimpleNamespace(usage_metadata={'input_tokens': 8}, response_metadata={})
        response = SimpleNamespace(generations=[[SimpleNamespace(message=msg)]],
            llm_output={'token_usage': {'prompt_tokens': 8, 'completion_tokens': 2, 'total_tokens': 10}})
        usage, source, _ = response_usage(response)
        self.assertEqual(source, 'token_usage')
        ledger = UsageLedger()
        ledger.start('r', ['usage:research'])
        ledger.finish('r', usage)
        ledger.finish('r', usage)
        snapshot = ledger.snapshot()
        self.assertEqual((snapshot['calls'], snapshot['total_tokens'], snapshot['missing_calls']), (1, 10, 0))

    def test_failed_model_call_keeps_cost_unknown(self):
        ledger = UsageLedger()
        ledger.start('failed', [])
        ledger.finish('failed', None, 'failed')
        self.assertFalse(ledger.snapshot()['complete'])
        self.assertEqual(aggregate(ledger.snapshot()['details'])['missing_usage'], 1)

    def test_physical_retry_does_not_create_another_billed_logical_call(self):
        def save(file, data):
            file.write_text(json.dumps(data), encoding='utf-8')

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            arm = root / 'T01-r1' / 'multi'
            request = arm / 'workspace' / 'requests' / 'product'
            request.mkdir(parents=True)
            save(root/'manifest.json', {'status':'completed', 'model':'test', 'variant':'multi', 'selected_cases':['T01']})
            counts = {'input_tokens':4, 'output_tokens':2, 'total_tokens':6}
            for label, path in [('product', request/'usage.jsonl'), ('judge', arm/'judge-usage.jsonl')]:
                ledger = UsageLedger(journal_path=path, request_id=label)
                ledger.start('call-'+label, [], provider='minimax')
                ledger.finish('call-'+label, counts)
                ledger.close('completed')
                if label == 'product':
                    save(arm/'result.json', {'usage':ledger.snapshot()})
                else:
                    save(arm/'judgment.json', {'call_accounting':ledger.snapshot(), 'usage':counts,
                          'attempts':[{'status':'scored','usage':counts}]})
            events = [('product','sent',1),('product','rate_limited',1),('product','sent',2),('judge','sent',1)]
            (root/'transport.jsonl').write_text('\n'.join(json.dumps(
                {'request_id':rid,'event':kind,'attempt':n}) for rid,kind,n in events), encoding='utf-8')
            report = reconcile(root)
            self.assertTrue(report['reconciled'], report['discrepancies'])
            self.assertFalse(report['all_dispatches_have_reported_usage'])
            self.assertEqual(report['physical_sent'], 3)
            self.assertEqual(report['combined']['calls'], 2)
            self.assertEqual(report['combined']['total_tokens'], 12)

    def test_base_and_skill_copy_cannot_pass_as_two_distinct_charges(self):
        ledger = UsageLedger()
        ledger.start('r', ['usage:supervisor'], metadata={'phase':'skill_routing'})
        ledger.finish('r', {'input_tokens':4, 'output_tokens':1, 'total_tokens':5})
        snapshot = ledger.snapshot()
        self.assertTrue(check_snapshot(snapshot, snapshot['details']))
        copied = {**snapshot, 'details': 2 * snapshot['details']}
        self.assertFalse(check_snapshot(copied, snapshot['details']))
        altered = {**snapshot, 'details': [{**snapshot['details'][0], 'phase': 'research'}]}
        self.assertFalse(check_snapshot(altered, snapshot['details']))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    report = reconcile(args.batch)
    result = json.dumps(report, ensure_ascii=False, indent=2)
    print(result)
    if args.output:
        args.output.write_text(result + '\n', encoding='utf-8')
    if not report['reconciled']:
        raise SystemExit(1)
