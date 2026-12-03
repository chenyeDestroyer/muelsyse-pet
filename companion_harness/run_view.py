"""Read-only, session-scoped execution log paging for the workbench.

The cursor is a byte position in the append-only JSONL file. Incomplete trailing
records remain unread until the next refresh. No scheduler state is inferred here.
"""
import json
import re
from pathlib import Path
from functools import lru_cache


@lru_cache(maxsize=256)
def _header(filename, modified, size):
    scope, question, at = {}, '', None
    with Path(filename).open('rb') as stream:
        for _ in range(256):
            if stream.tell() > 2_000_000:
                break
            line = stream.readline()
            if not line.endswith(b'\n'):
                break
            try:
                row = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if not isinstance(row, dict) or row.get('request_id') != Path(filename).parent.name:
                continue
            at = at or row.get('at')
            scope = row.get('scope') or scope
            question = question or row.get('question_preview', '')
            if scope and question:
                break
    return {'scope': scope, 'question': question, 'at': at}


def _allowed(ws, path):
    base = (ws.root / 'requests').resolve()
    if not path.resolve().is_relative_to(base):
        return None
    stat = path.stat()
    header = _header(str(path), stat.st_mtime_ns, stat.st_size)
    scope = header['scope']
    if not isinstance(scope, dict) or any(scope.get(k) != getattr(ws, k) for k in ('user_id', 'project_id', 'thread_id')):
        return None
    return header


def requests(ws, offset=0):
    if type(offset) is not int or offset < 0:
        raise ValueError('请求列表位置无效')
    rows = []
    paths = sorted((ws.root / 'requests').glob('*/events.jsonl'), key=lambda p: p.stat().st_mtime_ns, reverse=True)
    for path in paths:
        try:
            header = _allowed(ws, path)
        except (OSError, ValueError):
            continue
        if header:
            rows.append({'request_id': path.parent.name, **header})
    # Stable creation order: appending to an older request does not reorder choices.
    rows.sort(key=lambda r: (r.get('at') or 0, r['request_id']), reverse=True)
    return {'requests': rows[offset:offset + 60], 'has_more': len(rows) > offset + 60,
            'total': len(rows)}


def events(ws, request_id, cursor=0):
    from agent_core.practice_delivery import DISCLOSURE_MARKER, public_progress
    if not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', request_id):
        raise ValueError('请求编号无效')
    if type(cursor) is not int or cursor < 0:
        raise ValueError('事件位置无效')
    path = ws.root / 'requests' / request_id / 'events.jsonl'
    if not path.is_file() or not _allowed(ws, path):
        raise ValueError('当前会话中未找到这条请求')
    protected = (path.parent / DISCLOSURE_MARKER).is_file()
    rows, skipped, pending = [], 0, False
    with path.open('rb') as stream:
        size = path.stat().st_size
        if cursor > size:
            return {'reset': True, 'events': [], 'cursor': 0}
        if cursor:
            stream.seek(cursor - 1)
            if stream.read(1) != b'\n':
                raise ValueError('事件位置必须位于记录边界')
        stream.seek(cursor)
        for _ in range(200):
            start = stream.tell()
            line = stream.readline()
            if not line:
                break
            if not line.endswith(b'\n'):
                stream.seek(start)
                pending = True
                break
            try:
                row = json.loads(line)
            except (ValueError, UnicodeError):
                skipped += 1
                continue
            if not isinstance(row, dict) or row.get('request_id') != request_id:
                skipped += 1
                continue
            rows.append({'id': str(start), 'record': public_progress(row) if protected else row})
            if stream.tell() - cursor >= 2_000_000:
                break
        end = stream.tell()
    return {'events': rows, 'cursor': end, 'has_more': end < size and not pending,
            'pending_line': pending, 'skipped': skipped, 'source': '本轮已公开的练习进度' if protected else str(path)}
