"""单个执行作用域内的精确读取请求上限；不做语义判断或结果停滞检测。"""
import hashlib
import json
import asyncio
from pathlib import Path


def note_stamp(workspace, note_id):
    """读取安全路径的文件元数据，用于检测重叠读取期间的常见外部修改。"""
    try:
        root = Path(workspace.notes.root).resolve()
        if not isinstance(note_id, str) or note_id in ('', '.', '..') or '\x00' in note_id or ':' in note_id:
            return None
        relative = Path(note_id)
        if relative.is_absolute() or '..' in relative.parts or relative.drive or relative.is_reserved():
            return None
        path = (root / (note_id + '.md')).resolve()
        if not path.is_relative_to(root):
            return None
        stat = path.stat()
        return (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    except (AttributeError, OSError, ValueError):
        return None


class ReadSingleFlight:
    """只共享尚在运行的同一个只读请求；完成后立即移除。"""
    def __init__(self):
        self.pending = {}

    async def run(self, key, read):
        task = self.pending.get(key)
        if task is not None and task.done():
            self.pending.pop(key, None)
            task = None
        shared = task is not None
        if task is None:
            task = asyncio.create_task(read())
            self.pending[key] = task
            def finished(done):
                if self.pending.get(key) is done:
                    self.pending.pop(key, None)
                if not done.cancelled():
                    done.exception()  # 调用者取消时仍消费后台异常；其他等待者照常收到异常。
            task.add_done_callback(finished)
        return await asyncio.shield(task), shared

from companion_harness.document_errors import error_feedback


# 显式纳入普通读取；新工具默认不限制，轮询、派生操作和写入不自动套用。
READS = frozenset({
    'read_note', 'list_notes', 'search_notes', 'web_search', 'read_attachment',
    'knowledge_search', 'knowledge_read', 'document_read', 'document_catalog',
    'document_outline', 'document_read_sections', 'document_page_source',
    'document_analysis_read', 'record_search',
})
READ_ACTIONS = {
    'practice_records': frozenset({'list', 'read'}),
    'learning_records': frozenset({'list', 'read', 'review', 'profile', 'recommend'}),
    'study_plan': frozenset({'list', 'read'}),
    'learning_progress': frozenset({'read', 'evidence'}),
}


class ExactReadRepeatGuard:
    def __init__(self, limit=3):
        self.limit = limit
        self.counts = {}

    def admit(self, name, arguments):
        """校验通过后、执行前调用；放行计数同步完成，协程并发不会越过上限。"""
        if not name.startswith('mcp_r_') and name not in READS and arguments.get('action') not in READ_ACTIONS.get(name, ()):
            return None
        # 只排序字典键；列表顺序、空值、业务编号及显式默认参数均保留。
        try:
            encoded = json.dumps([name, arguments], sort_keys=True, ensure_ascii=False,
                                 separators=(',', ':'), allow_nan=False)
        except (TypeError, ValueError):
            return None  # 非JSON输入由工具契约处理，不以字符串转换猜测其等价性。
        key = hashlib.sha256(encoded.encode('utf-8')).hexdigest()
        count = self.counts.get(key, 0)
        if count >= self.limit:
            return error_feedback({
                'code': 'exact_tool_repeat_limit', 'field': '',
                'message': '本子任务中该工具的相同参数请求已达到上限，本次未执行。'
                           '请利用已有结果，继续其他独立步骤或报告缺口；不要只改参数写法绕过限制。',
                'limit': self.limit, 'admitted_calls': count,
                'request_fingerprint': key,
            }, tool=name, execution_state='not_started')
        self.counts[key] = count + 1
        return None


class ToolStall(RuntimeError):
    """Consecutive complete tool batches produced no new successful result."""


class ToolProgress:
    def __init__(self):
        self.seen = set()
        self.stalled_rounds = 0

    def observe(self, outcomes):
        """Each outcome has the tool, its arguments, public result and failure flag."""
        progressed = False
        for name, arguments, result, failed in outcomes:
            if failed:
                continue
            # Per-call annotations can change even when the underlying result is identical.
            if isinstance(result, dict) and 'search_progress' in result:
                result = {field: value for field, value in result.items() if field != 'search_progress'}
            key = hashlib.sha256(json.dumps([name, arguments, result], sort_keys=True,
                ensure_ascii=False, default=str).encode()).digest()
            if key not in self.seen:
                progressed = True
                self.seen.add(key)
        self.stalled_rounds = 0 if progressed else self.stalled_rounds + 1
        if self.stalled_rounds >= 3:
            raise ToolStall('tool_no_progress')

    def observe_messages(self, messages):
        from langchain_core.messages import AIMessage, ToolMessage
        from .tool_policy import result_failure
        replies = {}
        for message in reversed(messages):
            if isinstance(message, ToolMessage):
                replies[message.tool_call_id] = message
                continue
            if isinstance(message, AIMessage) and replies and message.tool_calls:
                calls = message.tool_calls
                if all(c.get('id') in replies for c in calls):
                    outcomes = []
                    for call in calls:
                        reply = replies[call['id']]
                        failed, payload = result_failure(reply)
                        outcomes.append((call['name'], call.get('args', {}), payload or reply.content, failed))
                    self.observe(outcomes)
            break


def stalled_result(scope):
    message = '连续三轮工具调用均失败或只返回已有结果，已停止自动重试。'
    return incomplete_tool_result(scope, message, 'tool_no_progress', stalled_rounds=scope.progress.stalled_rounds)


def incomplete_tool_result(scope, message, code, **details):
    from .results import execution_result, public_error
    return {**execution_result(message, 'incomplete', code, errors=[public_error(code, **details)]),
            'summary': message, 'receipts': list(scope.receipts), 'write_errors': list(scope.write_errors),
            'source_checks': scope.source_checks(), 'operation_outcomes': list(scope.operation_outcomes.values()),
            'successful_operations': list(scope.successful_operations.values()), 'recovered_errors': list(scope.recovered_errors)}
