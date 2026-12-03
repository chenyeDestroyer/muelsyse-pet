"""Durable receipts, separate from prompts and business/tool output logs."""
import json
import os
from pathlib import Path
from threading import RLock
from uuid import uuid4


class UsagePersistenceError(RuntimeError):
    """Receipt persistence failed; never expose underlying exception text."""


class UsageJournal:
    def __init__(self, path):
        self.path, self.lock = Path(path).resolve(), RLock()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open('xb'):
                pass  # Existing evidence is never silently resumed or overwritten.
        except OSError as error:
            raise UsagePersistenceError('usage_journal_create_failed') from error

    def append(self, record):
        try:
            data = (json.dumps(record, ensure_ascii=False, allow_nan=False) + '\n').encode('utf-8')
            with self.lock, self.path.open('ab') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        except (OSError, TypeError, ValueError) as error:
            raise UsagePersistenceError('usage_journal_write_failed') from error


def read_journal(path):
    """Read without editing evidence; corruption cannot erase earlier receipts."""
    events, issues = [], []
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return [], ['journal_unavailable']
    if not raw:
        return [], ['journal_empty']
    for number, line in enumerate(raw.splitlines(keepends=True), 1):
        if not line.endswith(b'\n'):
            issues.append('journal_partial_line:' + str(number))
            continue
        try:
            event = json.loads(line)
            if (not isinstance(event, dict) or event.get('schema_version') != 1
                    or not isinstance(event.get('event_id'), str) or not event['event_id']):
                raise ValueError('invalid_event')
            events.append(event)
        except (ValueError, UnicodeDecodeError):
            issues.append('journal_invalid_line:' + str(number))
    return events, issues


def atomic_json(path, payload):
    """Flush a complete replacement before publishing the final result."""
    path = Path(path)
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    try:
        data = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8')
        with temporary.open('xb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
