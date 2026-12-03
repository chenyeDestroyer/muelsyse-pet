"""案例级共享预算：先预留、后结算。token 是保守估算准入，不是服务商账单硬上限。"""
import asyncio
import json
import math
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from threading import RLock
from functools import lru_cache

from langchain_openai import ChatOpenAI
from .usage import usage_complete

CURRENT_BUDGET = ContextVar('episode_budget', default=None)


class BudgetExceeded(RuntimeError):
    """预算准入停止，携带公开数值依据；不属于模型/工具执行故障。"""
    def __init__(self, reason, **details):
        super().__init__(reason)
        self.reason, self.details = reason, details


def budget_stop_result(error, manager, *, receipts=(), include_tasks=True, actor='supervisor', task_id=None):
    """输入预算停止与本轮实际回执；返回未完成结果，保留已提交交付，不冒充已全部完成。"""
    from .results import execution_result
    actual = list(receipts)
    for task in (manager.tasks.values() if include_tasks else ()):
        if task.get('request_id') == manager.request_id:
            actual.extend((task.get('result') or {}).get('receipts', []))
    actual = list({json.dumps(item, sort_keys=True, ensure_ascii=False, default=str): item for item in actual}.values())
    labels = []
    for item in actual:
        if item.get('saved'):
            identifier = item.get('note_id') or item.get('archive_id') or item.get('plan_id') or (item.get('record') or {}).get('record_id')
            labels.append(str(item.get('title') or (item.get('record') or {}).get('topic') or '业务记录') + ' [' + str(identifier or '见回执') + ']')
    text = '预算保护已停止后续模型调用，本轮未全部确认完成。'
    text += ('已确认保存并保留：' + '；'.join(labels) + '。') if labels else '请查看实际成果与回执，不能据此判定全部操作失败。'
    text += '尚未完成的汇总或操作不会自动重跑。'
    detail = {'reason': error.reason, **error.details}
    manager.log('budget_stopped', agent=actor, task_id=task_id, **detail)
    return {**execution_result(text, 'incomplete', 'budget_exhausted', errors=[{'code':'budget_exhausted', **detail}]), 'receipts': actual}


@dataclass(frozen=True)
class BudgetConfig:
    max_model_calls: int | None = None
    max_elapsed_seconds: float = 180
    max_total_tokens: int | None = None
    max_output_tokens_per_call: int | None = None
    max_inflight_model_calls: int = 3

    def __post_init__(self):
        for key, value in asdict(self).items():
            if value is None and key in ('max_model_calls', 'max_total_tokens', 'max_output_tokens_per_call'):
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValueError(f'{key} must be positive and finite')
            if key != 'max_elapsed_seconds' and (isinstance(value, bool) or int(value) != value):
                raise ValueError(f'{key} must be an integer')


class EpisodeBudget:
    """传入 BudgetConfig；供同一案例所有主子调用共享，其他案例创建独立实例。"""
    def __init__(self, config=None, on_change=None):
        self.config = config or BudgetConfig()
        self.started = time.monotonic()
        self.lock = RLock()
        self.calls = {}
        self.charged_tokens = 0
        self.inflight = 0
        self.external_calls = 0
        self.external_incomplete = False
        self.external_snapshots = {}
        self.stop_reasons = {}
        self._next_id = 1
        self.on_change = on_change

    def _changed(self):
        if self.on_change: self.on_change(self.snapshot())

    def _stop(self, reason):
        self.stop_reasons[reason]=self.stop_reasons.get(reason,0)+1
        self._changed()

    def remaining_seconds(self):
        return max(0., self.config.max_elapsed_seconds - (time.monotonic() - self.started))

    def reserve(self, input_estimate, output_cap=None):
        """传入估算输入和输出上限；返回预留编号，无并发槽时返回None，额度耗尽抛异常。"""
        caps = [value for value in (output_cap, self.config.max_output_tokens_per_call) if value is not None]
        cap = min(caps) if caps else None
        amount = max(0, int(input_estimate)) + (cap or 0)
        with self.lock:
            if not self.remaining_seconds():
                self._stop('elapsed_time')
                raise BudgetExceeded('elapsed_time')
            if self.config.max_model_calls is not None and len(self.calls) + self.external_calls >= self.config.max_model_calls:
                self._stop('model_calls')
                raise BudgetExceeded('model_calls')
            if self.config.max_total_tokens is not None and self.charged_tokens + amount > self.config.max_total_tokens:
                if self.inflight:
                    return None  # 等在途请求结算释放预留，再判断；临时预留不等于真实耗尽。
                self._stop('estimated_tokens')
                raise BudgetExceeded('estimated_tokens', charged_tokens=self.charged_tokens,
                    requested_tokens=amount, remaining_tokens=max(0, self.config.max_total_tokens-self.charged_tokens),
                    input_estimate=input_estimate, output_cap=cap, token_limit=self.config.max_total_tokens)
            if self.inflight >= self.config.max_inflight_model_calls:
                return None  # Wait for a slot, then recheck all budgets atomically.
            identifier = str(self._next_id)
            self._next_id += 1
            self.calls[identifier] = dict(input_estimate=input_estimate, output_cap=cap,
                reserved_tokens=amount, charged_tokens=amount, usage=None, status='running',
                started_seconds=time.monotonic() - self.started)
            self.charged_tokens += amount
            self.inflight += 1
            self._changed()
            return identifier

    async def admit(self, input_estimate, output_cap=None):
        """异步等待并发槽，但不等待预算恢复；准入检查和扣额度在同一把锁里完成。"""
        while True:
            identifier = self.reserve(input_estimate, output_cap)
            if identifier is not None:
                return identifier
            await asyncio.sleep(min(.01, self.remaining_seconds()))

    def settle(self, identifier, usage=None, status='completed'):
        """按真实usage结算一次预留；未知用量保留额度，避免失败请求被当作免费。"""
        with self.lock:
            row = self.calls[identifier]
            if row['status'] != 'running':
                return
            complete = usage_complete(usage)
            actual = usage['total_tokens'] if complete else row['reserved_tokens']
            self.charged_tokens += actual - row['charged_tokens']
            row.update(usage=dict(usage) if complete else None, charged_tokens=actual, status=status,
                       elapsed_seconds=time.monotonic() - self.started - row['started_seconds'])
            self.inflight -= 1
            self._changed()

    def cancel_reservation(self, identifier):
        """另一层预算拒绝准入时释放尚未发送的预留。"""
        with self.lock:
            row=self.calls.get(identifier)
            if row and row['status']=='running':
                self.charged_tokens-=row['charged_tokens']; self.inflight-=1
                del self.calls[identifier]
                self._changed()

    def charge_external(self, tokens, calls, usage_incomplete=False):
        """合并已停止的子进程预算；超额保留真实数并阻止后续调用。"""
        if type(tokens) is not int or type(calls) is not int or tokens<0 or calls<0:
            raise ValueError('外部预算记录无效')
        with self.lock:
            self.charged_tokens+=tokens; self.external_calls+=calls
            self.external_incomplete |= bool(usage_incomplete)
            self._changed()

    def snapshot(self):
        with self.lock:
            rows = [dict(id=k, **v) for k, v in self.calls.items()]
            totals = {key: sum((r['usage'] or {}).get(key, 0) for r in rows)
                      for key in ('input_tokens', 'output_tokens', 'total_tokens')}
            return dict(config=asdict(self.config), calls=len(rows)+self.external_calls, external_calls=self.external_calls, details=rows, **totals,
                stop_reasons=dict(self.stop_reasons),
                charged_tokens=self.charged_tokens, inflight=self.inflight,
                elapsed_seconds=time.monotonic() - self.started,
                external_usage={key:sum(s.get(key,0) for s in self.external_snapshots.values())
                                for key in ('input_tokens','output_tokens','total_tokens')},
                usage_incomplete=self.external_incomplete or any(s['usage_incomplete'] for s in self.external_snapshots.values()) or any(r['usage'] is None for r in rows),
                budget_overrun=self.config.max_total_tokens is not None and self.charged_tokens > self.config.max_total_tokens,
                token_limit_kind=('observed_only' if self.config.max_total_tokens is None else 'estimated reservation; actual usage may exceed cap'),
                token_estimator='cl100k_base approximate tokens x1.15 +128; UTF-8 bytes only as fallback; provider usage settles',
                estimated_cost=None)

    def sync_external(self, identifier, snapshot):
        """按子运行编号替换累计账目；重复读取幂等，结算时释放估算余量。"""
        keys=('charged_tokens','calls','input_tokens','output_tokens','total_tokens')
        if (not identifier or any(type(snapshot.get(k)) is not int or snapshot[k]<0 for k in keys)
                or type(snapshot.get('usage_incomplete')) is not bool):
            raise ValueError('外部预算快照无效')
        row={k:snapshot[k] for k in (*keys,'usage_incomplete')}
        with self.lock:
            previous=self.external_snapshots.get(identifier,{})
            if previous==row:return
            self.charged_tokens+=row['charged_tokens']-previous.get('charged_tokens',0)
            self.external_calls+=row['calls']-previous.get('calls',0)
            self.external_snapshots[identifier]=row
            self._changed()


class CombinedBudget:
    """同一次调用同时消耗案例预算与整轮预算。"""
    def __init__(self, case, total):
        self.case,self.total=case,total
        self.config=case.config

    def remaining_seconds(self):
        return min(self.case.remaining_seconds(),self.total.remaining_seconds())

    async def admit(self, input_estimate, output_cap=None):
        parent=await self.total.admit(input_estimate,output_cap)
        try:
            child=await self.case.admit(input_estimate,output_cap)
        except BaseException:
            self.total.cancel_reservation(parent)
            raise
        return child,parent

    def settle(self, ticket, usage=None, status='completed'):
        child,parent=ticket
        self.case.settle(child,usage,status)
        self.total.settle(parent,usage,status)


@contextmanager
def budget_scope(budget):
    """绑定本案例账本；子asyncio任务继承同一个对象，退出恢复之前的作用域。"""
    token = CURRENT_BUDGET.set(budget)
    try:
        yield budget
    finally:
        CURRENT_BUDGET.reset(token)


@lru_cache(maxsize=1)
def _local_encoding():
    try:
        import tiktoken
        return tiktoken.get_encoding('cl100k_base')
    except (ImportError, OSError, ValueError):
        return None


def local_token_count(text):
    """包含工具schema的本地近似分词；不是DeepSeek官方计数，真实usage仍优先结算。"""
    encoding = _local_encoding()
    return len(encoding.encode(text, disallowed_special=())) if encoding else len(text.encode('utf-8'))


def estimate_input_tokens(messages, kwargs):
    """输入消息与绑定工具参数；按近似分词+15%余量预留，避免将UTF-8字节当token。"""
    material = {'messages': [m.model_dump() if hasattr(m, 'model_dump') else str(m) for m in messages],
                'parameters': kwargs}
    return math.ceil(local_token_count(json.dumps(material, ensure_ascii=False, default=str)) * 1.15) + 128


def _usage(result):
    message = getattr(result, 'message', None)
    if message is not None:
        return getattr(message, 'usage_metadata', None)
    for generation in getattr(result, 'generations', []):
        found = _usage(generation)
        if found:
            return found
    return None


class BudgetedChatOpenAI(ChatOpenAI):
    """Same LangChain model (including bind_tools); no change outside budget_scope."""
    def _budget_args(self, messages, kwargs):
        budget = CURRENT_BUDGET.get()
        if budget is None:
            return None, None, kwargs
        kwargs = dict(kwargs)
        cap = budget.config.max_output_tokens_per_call
        if cap is None:
            estimate = estimate_input_tokens(messages, {**self.model_kwargs, **kwargs})
            return budget, (estimate, None), kwargs
        for key in ('max_tokens', 'max_completion_tokens', 'max_output_tokens'):
            value = kwargs.pop(key, None)
            if value is not None:
                cap = min(cap, int(value))
        if self.max_tokens is not None:
            cap = min(cap, self.max_tokens)
        if cap <= 0:
            raise BudgetExceeded('output_cap')
        kwargs['max_tokens'] = cap
        # Bound tool schemas reside in kwargs; model defaults may also contain them.
        estimate = estimate_input_tokens(messages, {**self.model_kwargs, **kwargs})
        return budget, (estimate, cap), kwargs

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        budget, admission, kwargs = self._budget_args(messages, kwargs)
        if budget is None:
            return await super()._agenerate(messages, stop, run_manager, **kwargs)
        identifier = await budget.admit(*admission)
        result = None
        status = 'failed'
        try:
            async with asyncio.timeout(budget.remaining_seconds()):
                result = await super()._agenerate(messages, stop, run_manager, **kwargs)
            status = 'completed'
            return result
        finally:
            budget.settle(identifier, _usage(result), status)

    async def _astream(self, messages, stop=None, run_manager=None, **kwargs):
        budget, admission, kwargs = self._budget_args(messages, kwargs)
        if budget is None:
            async for chunk in super()._astream(messages, stop=stop, run_manager=run_manager, **kwargs):
                yield chunk
            return
        identifier = await budget.admit(*admission)
        usage, status = None, 'failed'
        try:
            async with asyncio.timeout(budget.remaining_seconds()):
                async for chunk in super()._astream(messages, stop=stop, run_manager=run_manager, **kwargs):
                    usage = _usage(chunk) or usage
                    yield chunk
            status = 'completed'
        finally:
            budget.settle(identifier, usage, status)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if CURRENT_BUDGET.get() is not None:
            # Experiment runtime is async. Fail closed rather than allow a blocking
            # SDK call to evade the shared episode deadline.
            raise BudgetExceeded('synchronous model calls disabled in budget scope; use ainvoke')
        return super()._generate(messages, stop, run_manager, **kwargs)

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        if CURRENT_BUDGET.get() is not None:
            raise BudgetExceeded('synchronous streaming disabled in budget scope; use astream')
        yield from super()._stream(messages, stop=stop, run_manager=run_manager, **kwargs)
