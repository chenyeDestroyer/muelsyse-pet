"""Keep backend audit evidence and learner-visible delivery separate in synthetic runs."""
import json
from pathlib import Path

from companion_harness.project_storage import request_directory


def journal_for_turn(root, visible_events, outcome):
    ids = list(dict.fromkeys(e['request_id'] for e in visible_events if e.get('request_id')))
    if not ids and outcome.get('request_id'):
        ids = [outcome['request_id']]
    raw, missing = [], []
    for rid in ids:
        file = request_directory(root, rid) / 'events.jsonl'
        if not file.is_file():
            missing.append(rid)
            continue
        rows = [json.loads(line) for line in file.read_text(encoding='utf-8').splitlines() if line.strip()]
        if any(row.get('request_id') != rid for row in rows):
            raise ValueError('后端运行日志含有与本次请求不一致的编号')
        raw.extend(row for row in rows if row['event'] != 'response_delta')
    return raw, {'request_ids':ids, 'complete':bool(ids) and not missing and bool(raw),
                 'missing_request_journals':missing}


def verify_channels(arm, result):
    if result.get('trace_channels_version') != 1:
        return {}
    from .ablation import workspace_at
    project = workspace_at(Path(arm)/'workspace')
    public_file = Path(arm)/'public-events.jsonl'
    public_rows = [json.loads(line) for line in public_file.read_text(encoding='utf-8').splitlines()] if public_file.is_file() else []
    turns = result['turn_outcomes']
    actual = []
    bound = bool(turns)
    for i, turn in enumerate(turns, 1):
        seen = [row['record'] for row in public_rows if row.get('turn') == i and row.get('channel')=='trace']
        chunks = [row['record'].get('text') for row in public_rows if row.get('turn') == i and row.get('channel')=='chunk']
        raw, receipt = journal_for_turn(project.root, seen, turn)
        bound = bound and receipt['complete'] and receipt == turn.get('private_trace_receipt') and chunks == turn.get('public_chunks')
        actual.extend(raw)
    return {'private_traces_match_scoped_backend':bound and actual == result['events'],
            'visible_channels_belong_to_observed_turns':bool(public_rows) and all(
                1 <= row.get('turn', 0) <= len(turns) and row.get('channel') in ('trace','chunk') for row in public_rows)}
