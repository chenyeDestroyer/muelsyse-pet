"""正式执行限制；实验显式参数优先，避免设置页与真实调度脱节。"""
from dataclasses import dataclass
import os


@dataclass(frozen=True)
class ExecutionLimits:
    concurrency: int
    max_decisions: int | None
    max_tasks: int | None
    specialist_max_decisions: int | None


def execution_limits(*, concurrency=None, max_decisions=None, max_tasks=None, specialist_max_decisions=None):
    def read(value, key, default, maximum):
        if value is None:
            try:
                value = int(os.getenv(key, str(default)))
            except (ValueError, TypeError):
                raise ValueError(key + ' 必须为正整数') from None
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError(f'{key} 必须为1到{maximum}的整数')
        return value
    return ExecutionLimits(
        read(concurrency, 'PET_AGENT_CONCURRENCY', 3, 8),
        read(max_decisions, 'max_decisions', 24, 100) if max_decisions is not None else None,
        read(max_tasks, 'max_tasks', 24, 100) if max_tasks is not None else None,
        read(specialist_max_decisions, 'specialist_max_decisions', 24, 100) if specialist_max_decisions is not None else None)
