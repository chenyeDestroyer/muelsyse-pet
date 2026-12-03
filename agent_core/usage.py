"""按请求采集所有真实模型调用；回调ID去重，不从日志再次相加。"""
import asyncio
from copy import deepcopy
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
import time
from threading import RLock
from uuid import uuid4
from langchain_core.callbacks import BaseCallbackHandler
from .usage_journal import UsageJournal, UsagePersistenceError, read_journal

CURRENT_USAGE = ContextVar('request_usage', default=None)
TERMINAL = frozenset({'completed', 'failed', 'cancelled', 'interrupted'})


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def count_fields(usage):
    """Keep token accounting fields only, never arbitrary provider text."""
    if not isinstance(usage, dict):
        return None
    result = {key: value for key, value in usage.items()
              if key in ('input_tokens', 'output_tokens', 'total_tokens') and type(value) in (int, float, bool)}
    for key in ('input_token_details', 'output_token_details'):
        if isinstance(usage.get(key), dict):
            result[key] = {k: v for k, v in usage[key].items()
                           if k in ('cache_read', 'cache_creation', 'reasoning', 'audio', 'text', 'image')
                           and type(v) is int and v >= 0}
    return result or None


def usage_complete(usage):
    """Missing, partial, boolean or inconsistent provider counts are unknown."""
    keys = ('input_tokens', 'output_tokens', 'total_tokens')
    return (isinstance(usage, dict)
            and all(type(usage.get(key)) is int and usage[key] >= 0 for key in keys)
            and usage['total_tokens'] == usage['input_tokens'] + usage['output_tokens'])


class UsageLedger:
    def __init__(self, emit=None, *, journal_path=None, trace_id=None, request_id=None):
        self.calls, self.lock = {}, RLock()
        self.emit = emit or (lambda *args: None)
        self.trace_id = trace_id or uuid4().hex
        self.request_id = request_id or self.trace_id
        self.span_id = uuid4().hex[:16]
        self.started_at, self._started = stamp(), time.monotonic()
        self._call_times, self.issues = {}, []
        self.request_status, self.elapsed_ms = 'running', None
        self.read_only, self.journal = False, None
        self.journal_path = str(journal_path) if journal_path else None
        if journal_path is not None:
            self.journal = UsageJournal(journal_path)
            self.journal_path = str(self.journal.path)
            self._record('request_started', started_at=self.started_at)

    def issue(self, code):
        with self.lock:
            if code not in self.issues:
                self.issues.append(code)

    def _record(self, event, **fields):
        if self.read_only:
            raise UsagePersistenceError('recovered_journal_is_read_only')
        if self.journal:
            try:
                self.journal.append(dict(schema_version=1, event_id=uuid4().hex, event=event,
                    at=stamp(), trace_id=self.trace_id, request_id=self.request_id,
                    root_span_id=self.span_id, **deepcopy(fields)))
            except UsagePersistenceError:
                self.issue('journal_write_failed')
                raise

    def publish(self):
        try:
            self.emit('usage', self.snapshot())
        except Exception:
            self.issue('usage_observer_failed')

    def start(self, identifier, tags, *, model=None, provider=None, parent_run_id=None, metadata=None):
        with self.lock:
            identifier = str(identifier)
            if identifier in self.calls:
                return
            if self.request_status != 'running':
                raise UsagePersistenceError('request_ledger_closed')
            explicit_metadata = metadata if isinstance(metadata, dict) else {}
            from .skill_metrics import CURRENT_MODEL_SKILL_METADATA
            inherited_metadata = CURRENT_MODEL_SKILL_METADATA.get()
            inherited_metadata = inherited_metadata if isinstance(inherited_metadata, dict) else {}
            # Tool-internal model calls may start their own ledger row.  They
            # inherit the bound task Skill, while explicit per-call fields win.
            metadata = {**inherited_metadata, **explicit_metadata}
            raw_skill_ids = metadata.get('skill_ids')
            if not isinstance(raw_skill_ids, (list, tuple, set)):
                raw_skill_ids = ()
            skill_ids = sorted({item for item in raw_skill_ids or ()
                                if isinstance(item, str) and item})
            raw_versions = metadata.get('skill_versions')
            raw_versions = raw_versions if isinstance(raw_versions, dict) else {}
            skill_versions = {skill_id: str(raw_versions.get(skill_id) or '')
                              for skill_id in skill_ids}
            label = next((t[6:] for t in tags or [] if isinstance(t, str) and t.startswith('usage:')), 'other')
            self.calls[identifier] = dict(call_id=identifier, span_id=uuid4().hex[:16],
                parent_span_id=self.span_id, framework_parent_run_id=str(parent_run_id) if parent_run_id else None,
                trace_id=self.trace_id,
                request_id=self.request_id, task_id=str(metadata.get('task_id') or ''),
                attempt=metadata.get('attempt') if type(metadata.get('attempt')) is int and metadata['attempt'] > 0 else 1,
                label=label, phase=str(metadata.get('phase') or label), model=model, provider=provider,
                skill_ids=skill_ids, skill_versions=skill_versions,
                response_id=None, started_at=stamp(), ended_at=None, duration_ms=None,
                usage=None, usage_source='not_provided', usage_complete=False, status='running')
            self._call_times[identifier] = time.monotonic()
            self._record('call_started', call=dict(id=identifier, **self.calls[identifier]))
        self.publish()

    def finish(self, identifier, usage, status='completed', *, usage_source=None, error_type=None,
               model=None, response_id=None):
        if status not in TERMINAL:
            raise ValueError('unknown_model_status')
        with self.lock:
            identifier = str(identifier)
            previous = self.calls.get(identifier)
            if previous is None:
                self.issue('call_end_without_start')
                self.start(identifier, [])
                previous = self.calls[identifier]
            if previous['status'] in TERMINAL:
                return  # A late duplicate/error must not erase a completed receipt.
            previous.update(usage=count_fields(usage), status=status, ended_at=stamp(),
                duration_ms=round((time.monotonic() - self._call_times[identifier]) * 1000, 3),
                usage_source=usage_source or ('usage_metadata' if usage is not None else 'not_provided'),
                error_type=error_type, error_code=('model_' + status if status != 'completed' else None))
            previous['usage_complete'] = usage_complete(previous['usage'])
            if model:
                previous['response_model'] = model
            if response_id:
                previous['response_id'] = response_id
            self._record('call_finished', call=dict(id=identifier, **previous))
        self.publish()

    def close(self, status):
        with self.lock:
            if self.read_only:
                raise UsagePersistenceError('recovered_journal_is_read_only')
            if self.request_status != 'running':
                return
            for identifier, row in list(self.calls.items()):
                if row['status'] == 'running':
                    self.finish(identifier, row.get('usage'), 'cancelled' if status == 'cancelled' else 'interrupted')
            self.request_status = status
            self.elapsed_ms = round((time.monotonic() - self._started) * 1000, 3)
            self._record('request_finished', status=status, elapsed_ms=self.elapsed_ms, issues=self.issues)

    def snapshot(self):
        with self.lock:
            rows = deepcopy([dict(id=k, **v) for k, v in self.calls.items()])
            totals = {k: sum(r['usage'][k] for r in rows if usage_complete(r.get('usage')))
                      for k in ('input_tokens', 'output_tokens', 'total_tokens')}
            missing = sum(not usage_complete(r.get('usage')) for r in rows)
            return {**totals, 'calls': len(rows), 'missing_calls': missing,
                'complete': missing == 0 and not self.issues, 'details': rows,
                'usage_complete': missing == 0, 'journal_complete': not self.issues,
                'collection_scope': 'recorded_request_callbacks', 'issues': list(self.issues),
                'trace_id': self.trace_id, 'request_id': self.request_id, 'journal_path': self.journal_path,
                'request_status': self.request_status, 'elapsed_ms': self.elapsed_ms,
                'recovered_read_only': self.read_only}

    def merge(self, snapshot):
        """Keep the per-turn merge API; never add parent totals again."""
        with self.lock:
            for row in snapshot.get('details', []):
                identifier = str(row['id'])
                incoming = deepcopy({k: v for k, v in row.items() if k != 'id'})
                previous = self.calls.get(identifier)
                if previous is None or previous.get('status') == 'running':
                    self.calls[identifier] = incoming
            for issue in snapshot.get('issues', []):
                self.issue(issue)

    @classmethod
    def recover(cls, path):
        ledger = cls()
        ledger.read_only, ledger.journal_path = True, str(path)
        events, issues = read_journal(path)
        ledger.issues.extend(issues)
        seen, started, ended = set(), False, False
        for event in events:
            if event['event_id'] in seen:
                continue
            seen.add(event['event_id'])
            if started and (event.get('request_id') != ledger.request_id or event.get('trace_id') != ledger.trace_id):
                ledger.issue('foreign_request_event')
                continue
            if event.get('event') == 'request_started':
                if not all(isinstance(event.get(key), str) and event[key]
                           for key in ('trace_id', 'request_id', 'root_span_id', 'started_at')):
                    ledger.issue('invalid_request_start')
                    continue
                if started:
                    ledger.issue('duplicate_request_start')
                    continue
                started = True
                ledger.trace_id, ledger.request_id = event.get('trace_id'), event.get('request_id')
                ledger.span_id, ledger.started_at = event.get('root_span_id'), event.get('started_at')
            elif event.get('event') in ('call_started', 'call_finished'):
                row = event.get('call')
                if (not isinstance(row, dict) or not isinstance(row.get('id'), str)
                        or not isinstance(row.get('status'), str) or row['status'] not in TERMINAL | {'running'}):
                    ledger.issue('invalid_call_event')
                    continue
                identifier = row['id']
                old = ledger.calls.get(identifier)
                if old is None and event['event'] == 'call_finished':
                    ledger.issue('call_end_without_start')
                if old is None or old.get('status') == 'running':
                    recovered = {k: v for k, v in row.items() if k != 'id'}
                    recovered.setdefault('skill_ids', [])
                    recovered.setdefault('skill_versions', {})
                    ledger.calls[identifier] = recovered
            elif event.get('event') == 'request_finished':
                if (event.get('status') not in ('completed', 'incomplete', 'failed', 'cancelled')
                        or not isinstance(event.get('issues'), list)
                        or any(not isinstance(code, str) for code in event['issues'])):
                    ledger.issue('invalid_request_finish')
                    continue
                ended = True
                ledger.request_status, ledger.elapsed_ms = event.get('status'), event.get('elapsed_ms')
                for issue in event.get('issues', []):
                    ledger.issue(issue)
            else:
                ledger.issue('unknown_journal_event')
        if not started:
            ledger.issue('request_start_missing')
        if not ended:
            ledger.request_status = 'interrupted'
            ledger.issue('request_interrupted')
        for row in ledger.calls.values():
            if row['status'] == 'running':
                row['status'] = 'interrupted'
        return ledger


def response_usage(response):
    usage, message = None, None
    for group in getattr(response, 'generations', []) or []:
        for generation in group:
            candidate = getattr(generation, 'message', None)
            reported = getattr(candidate, 'usage_metadata', None)
            if usage_complete(reported):
                return reported, 'usage_metadata', candidate
            if message is None and candidate is not None:
                message = candidate
            if usage is None and reported is not None:
                usage, message = reported, candidate
    # Some compatible models expose a partial message receipt and a complete
    # request receipt. Pick one authoritative receipt without combining copies.
    raw = (getattr(response, 'llm_output', None) or {}).get('token_usage')
    if isinstance(raw, dict):
        native = {'input_tokens': raw.get('prompt_tokens'), 'output_tokens': raw.get('completion_tokens'),
                  'total_tokens': raw.get('total_tokens')}
        if usage_complete(native) or usage is None:
            return native, 'token_usage', message
    return (usage, 'usage_metadata' if usage is not None else 'not_provided', message)


class UsageCallback(BaseCallbackHandler):
    # Start receipts finish before provider execution; persistence errors propagate.
    run_inline = True
    raise_error = True

    def __init__(self, model=None, provider=None):
        self.model, self.provider = model, provider

    def on_chat_model_start(self, serialized, messages, *, run_id, tags=None, parent_run_id=None,
                            metadata=None, invocation_params=None, **kwargs):
        ledger = CURRENT_USAGE.get()
        if ledger:
            metadata = metadata or {}
            from .skill_metrics import CURRENT_MODEL_SKILL_METADATA
            frozen = CURRENT_MODEL_SKILL_METADATA.get()
            if isinstance(frozen, dict):
                metadata = {**metadata, **frozen}
            ledger.start(run_id, tags, model=self.model or metadata.get('ls_model_name') or (invocation_params or {}).get('model'),
                         provider=self.provider or metadata.get('ls_provider'),
                         parent_run_id=parent_run_id, metadata=metadata)

    def on_llm_end(self, response, *, run_id, **kwargs):
        ledger = CURRENT_USAGE.get()
        if not ledger:
            return
        usage, source, message = response_usage(response)
        metadata = getattr(message, 'response_metadata', {}) or {}
        ledger.finish(run_id, usage, usage_source=source, model=metadata.get('model_name'),
                      response_id=metadata.get('id'))

    def on_llm_error(self, error, *, run_id, **kwargs):
        ledger = CURRENT_USAGE.get()
        if ledger:
            usage, source, _ = response_usage(kwargs.get('response'))
            ledger.finish(run_id, usage, 'cancelled' if isinstance(error, asyncio.CancelledError) else 'failed',
                          error_type=type(error).__name__, usage_source=source)


def usage_callbacks_for(model):
    """Use the client's existing provider-aware handler when it already records each invocation."""
    handlers = getattr(model, 'callbacks', None)
    if handlers is not None and not isinstance(handlers, (tuple, list)):
        handlers = getattr(handlers, 'handlers', ())
    return [] if any(isinstance(handler, UsageCallback) for handler in handlers or ()) else [UsageCallback()]


def track_usage(function):
    @wraps(function)
    async def wrapped(*args, **kwargs):
        ledger = UsageLedger(kwargs.get('emit'))
        token = CURRENT_USAGE.set(ledger)
        status = 'failed'
        try:
            result = await function(*args, **kwargs)
            status = 'completed'
            return result
        except asyncio.CancelledError:
            status = 'cancelled'
            raise
        finally:
            try:
                ledger.close(status)
            finally:
                CURRENT_USAGE.reset(token)
    return wrapped
