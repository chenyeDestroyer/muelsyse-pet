"""One request's receipts and final result, including early exits and cancellation."""
import asyncio
from functools import wraps
import inspect
import time
from uuid import uuid4
from conversation_service import AgentConversation
from .project_storage import request_directory

from agent_core.results import execution_result, public_error
from agent_core.usage import UsageLedger, CURRENT_USAGE
from agent_core.usage_journal import UsagePersistenceError, atomic_json
from companion_harness.jobs import JobConflict
from agent_core.context_assembly import ContextCapacityError, capacity_result
from agent_core.skill_metrics import CURRENT_SKILL_SESSION, session_accounting


def attach_skill_accounting(result, current_usage):
    """Attach current attribution while preserving historical replay receipts."""
    accounting = session_accounting(current_usage, result['status'], result['stop_reason'])
    if result.get('replayed'):
        result['current_skill_accounting'] = accounting
    else:
        result['skill_runs'] = accounting['skill_runs']
        result['skill_usage'] = {key: accounting[key] for key in (
            'routing_usage', 'non_skill_usage', 'shared_usage', 'attributed_usage')}
    return result


def account_request(function):
    signature = inspect.signature(function)

    @wraps(function)
    async def wrapped(*args, **kwargs):
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        workspace = bound.arguments['workspace']
        request_id, started = uuid4().hex, time.monotonic()
        message_id = bound.arguments['message_id'] or uuid4().hex
        bound.arguments['message_id'] = message_id
        folder = request_directory(workspace.root, request_id)
        original_emit = bound.arguments['emit'] or (lambda *args: None)
        parts, stages, events = [], {}, []

        def emit(kind, data):
            if kind == 'chunk':
                parts.append(data.get('text', ''))
            elif kind == 'stage':
                stages[data['stage_id']] = data
            elif kind == 'trace':
                events.append(data)
            original_emit(kind, data)

        bound.arguments['emit'] = emit
        ledger = UsageLedger(emit, trace_id=request_id, request_id=request_id)
        setup_error = None
        try:
            folder.mkdir(parents=True, exist_ok=False)
            ledger = UsageLedger(emit, journal_path=folder / 'usage.jsonl',
                                 trace_id=request_id, request_id=request_id)
            from agent_core.durable import CURRENT_JOB
            durable = CURRENT_JOB.get()
            if durable:
                durable.save('usage:' + durable.claim.attempt_id, str(folder / 'usage.jsonl'))
        except (OSError, UsagePersistenceError) as error:
            ledger.issue('journal_create_failed')
            setup_error = error
        skill_token = CURRENT_SKILL_SESSION.set({})
        token = CURRENT_USAGE.set(ledger)
        try:
            try:
                if setup_error:
                    raise UsagePersistenceError('usage_journal_create_failed')
                result = await function(*bound.args, **bound.kwargs)
            except asyncio.CancelledError:
                result = execution_result(''.join(parts) or '本轮已取消，已提交的操作保留。',
                                          'cancelled', 'cancelled', request_id=request_id)
            except TimeoutError:
                result = execution_result(''.join(parts) or '本轮执行超时，已提交的操作保留，请查看运行记录。',
                    'incomplete', 'request_timeout', errors=[public_error('request_timeout')], request_id=request_id)
            except ContextCapacityError as error:
                result = {**capacity_result(error), 'request_id': request_id}
            except JobConflict as error:
                result = execution_result(str(error), 'incomplete', 'recovery_conflict',
                    errors=[public_error('recovery_conflict', message=str(error))], request_id=request_id)
            except Exception as error:
                code = 'usage_storage_failed' if isinstance(error, UsagePersistenceError) else 'request_execution_failed'
                result = execution_result(''.join(parts) or '本轮执行失败，请查看运行记录；不要盲目重复写入。',
                    'failed', code, errors=[public_error(code, error_type=type(error).__name__)], request_id=request_id)
            result = dict(result)
            result.update(request_id=request_id, elapsed=round(time.monotonic() - started, 3))
            result.setdefault('stages', list(stages.values()))
            result.setdefault('events', events)
            result.setdefault('tool_names', [])
            result.setdefault('source_ids', [])
            if not result.get('replayed'):
                # 正常返回、路由失败、取消等出口共用同一实际调用清单；重放保留历史回执。
                result['context_manifest_ids'] = list(dict.fromkeys(
                    e['manifest_id'] for e in events if e.get('event') == 'context_assembled'))
            try:
                ledger.close(result['status'])
            except UsagePersistenceError:
                ledger.issue('journal_finalize_failed')

            def storage_failed(code, error_type=None):
                ledger.issue(code)
                ledger.request_status = 'failed'
                result.update(status='failed', stop_reason=code)
                result.setdefault('errors', []).append(public_error(code, error_type=error_type))
                try:
                    ledger._record('request_finished', status='failed', elapsed_ms=ledger.elapsed_ms, issues=ledger.issues)
                except UsagePersistenceError:
                    pass  # In-memory failure remains visible even if all storage is unavailable.

            if ledger.issues:
                storage_failed('usage_storage_failed')
            current_usage = ledger.snapshot()
            # Replays show their historical receipt; it is not new consumption.
            if result.get('replayed'):
                result['current_usage'] = current_usage
            else:
                result['usage'] = current_usage
            try:
                if not result.get('replayed'):
                    AgentConversation(workspace.conversation).delivery(workspace.thread_id, message_id,
                        result['usage'], result['stages'], context_manifest_ids=result.get('context_manifest_ids'))
            except Exception as error:
                storage_failed('usage_delivery_storage_failed', type(error).__name__)
            result['current_usage' if result.get('replayed') else 'usage'] = ledger.snapshot()

            def apply_skill_accounting():
                attach_skill_accounting(result, ledger.snapshot())

            apply_skill_accounting()
            try:
                atomic_json(folder / 'result.json', result)
            except (OSError, ValueError, TypeError) as error:
                storage_failed('request_result_storage_failed', type(error).__name__)
                result['current_usage' if result.get('replayed') else 'usage'] = ledger.snapshot()
                apply_skill_accounting()
            ledger.publish()
            if result.get('replayed') and result.get('usage'):
                original_emit('usage', result['usage'])
            return result
        finally:
            try:
                CURRENT_USAGE.reset(token)
            finally:
                CURRENT_SKILL_SESSION.reset(skill_token)

    return wrapped
