"""整道案例共用的模型预算：主模型和子模型没有各自重置的额度。"""
from threading import RLock
from langchain_core.callbacks import BaseCallbackHandler


class BudgetExceeded(RuntimeError):
    """额度用尽，阻止下一次实际模型请求。"""


class Budget(BaseCallbackHandler):
    """输入调用上限、已观测 Token 阈值和可选价格；输出可序列化用量快照。

    raise_error 防止框架把额度异常当普通日志吞掉。锁保护并发子 Agent。
    Token 是返回后才统计的停止阈值；在途请求可使其超过阈值，不是硬账单上限。
    """
    raise_error = True
    run_inline = True

    def __init__(self, max_calls=None, token_limit=None, prices=None):
        self.max_calls, self.token_limit = max_calls, token_limit
        self.prices = prices  # 每百万 Token 单价；未配置不能把费用写成零。
        self.lock, self.rows, self.reason = RLock(), {}, ''

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        with self.lock:
            if str(run_id) in self.rows:
                return
            used = sum((r['usage'] or {}).get('total_tokens', 0) for r in self.rows.values())
            over_calls = self.max_calls is not None and len(self.rows) >= self.max_calls
            if over_calls or (self.token_limit is not None and used >= self.token_limit):
                self.reason = 'model_call_limit' if over_calls else 'observed_token_limit'
                raise BudgetExceeded(self.reason)
            self.rows[str(run_id)] = {'status': 'running', 'usage': None}

    def on_llm_end(self, response, *, run_id, **kwargs):
        usage = None
        for group in response.generations:
            for generation in group:
                usage = getattr(getattr(generation, 'message', None), 'usage_metadata', None) or usage
        with self.lock:
            if str(run_id) in self.rows:
                self.rows[str(run_id)].update(status='completed', usage=dict(usage) if usage else None)

    def on_llm_error(self, error, *, run_id, **kwargs):
        with self.lock:
            if str(run_id) in self.rows:
                self.rows[str(run_id)]['status'] = 'failed'

    def snapshot(self):
        """返回已知用量及完整性；失败请求可能收费但未报用量，所以费用为未知。"""
        with self.lock:
            rows = list(self.rows.values())
            totals = {key: sum((r['usage'] or {}).get(key, 0) for r in rows)
                      for key in ('input_tokens', 'output_tokens', 'total_tokens')}
            cache = sum(((r['usage'] or {}).get('input_token_details') or {}).get('cache_read', 0) for r in rows)
            complete = all(r['usage'] is not None for r in rows)
            cost = None
            if complete and self.prices:
                cost = ((totals['input_tokens'] - cache) * self.prices['input'] +
                        cache * self.prices['cached_input'] + totals['output_tokens'] * self.prices['output']) / 1e6
            return {**totals, 'cache_read': cache, 'calls': len(rows), 'usage_complete': complete,
                    'missing_calls': sum(r['usage'] is None for r in rows), 'estimated_cost': cost,
                    'stop_reason': self.reason, 'details': [dict(id=k, **v) for k, v in self.rows.items()]}
