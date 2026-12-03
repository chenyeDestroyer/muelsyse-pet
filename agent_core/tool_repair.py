"""请求内的计划结构错误预算；主子Agent共享，读操作和换编号不能重置。"""
from .results import execution_result


class ToolRepairLimit(RuntimeError):
    pass


class PlanRepairGuard:
    limit = 3

    def __init__(self):
        self.failures = 0
        self.fields = []
        self.receipts = []
        self.stopped = False

    def check(self):
        if self.stopped:
            raise ToolRepairLimit('tool_repair_exhausted')

    def observe(self, call, payload, failed):
        if isinstance(payload, dict) and payload.get('saved') and not failed:
            self.receipts.append(payload)
        if call['name'] != 'study_plan' or not isinstance(payload, dict):
            return
        error = payload.get('error', {})
        if failed and isinstance(error, dict) and error.get('code') == 'invalid_parameters':
            self.failures += 1
            self.fields = error.get('fields', [])
            self.stopped = self.failures >= self.limit
            error['repair_budget'] = {'failures': self.failures, 'limit': self.limit,
                'remaining': max(0, self.limit - self.failures), 'stopped': self.stopped}
        elif (payload.get('saved') and not failed and not self.stopped
              and call.get('args', {}).get('action') in ('create', 'revise', 'edit_stage', 'insert_stage')):
            self.failures = 0  # 只有阶段内容真正保存才是进展；begin/ask/current及其他工具不清零。

    def result(self):
        detail = {'code': 'tool_repair_exhausted', 'tool': 'study_plan',
                  'failures': self.failures, 'limit': self.limit, 'fields': self.fields}
        return {**execution_result('计划参数连续校验失败，已停止本轮自动尝试。已保存成果保留；计划尚未确认完成，请根据字段提示修正后继续。',
                    'incomplete', 'tool_repair_exhausted', errors=[detail]),
                'receipts': list(self.receipts)}


def repair_guard(manager):
    guard = getattr(manager, 'plan_repair_guard', None)
    request_id = getattr(manager, 'request_id', None)
    if guard is None or getattr(manager, 'plan_repair_request_id', None) != request_id:
        guard = manager.plan_repair_guard = PlanRepairGuard()
        manager.plan_repair_request_id = request_id
    return guard
