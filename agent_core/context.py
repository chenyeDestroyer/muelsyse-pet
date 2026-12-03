"""程序绑定的本轮事实；模型生成的 task 不能替换原始消息和计划编号。"""
from contextlib import contextmanager  # 给同步测试和异步执行器复用同一作用域接口。
from contextvars import ContextVar  # 各个并发子任务拥有自己的上下文，避免共享全局变量串任务。
from dataclasses import dataclass, field
import re
from .permissions import writes_forbidden  # 保留旧导入路径；局部禁令与全局只读由同一解析器判断。


@dataclass(frozen=True)
class TurnContext:
    """输入：用户、会话、原消息和计划快照。返回：不可重新赋值的本轮事实对象。

    作用：将事实随任务传递；不会把主模型改写的任务描述当成用户原文。
    """
    user_id: str
    thread_id: str
    message_id: str
    original_text: str
    plan_context: dict = field(default_factory=dict)
    document_requirement: dict = field(default_factory=dict)  # 程序冻结的资料编号、天数和依据要求。
    instruction_text: str = ''  # 后续要求与原作答身份分开。
    request_message_id: str = ''  # 本次触发消息；恢复任务时与最初任务原文编号分开。
    # 委派可以刷新工作快照，但不能改变用户发出“确认”时看到的计划版本。
    user_plan_version: dict | None = None

    def __post_init__(self):
        if self.user_plan_version is None:
            fields = ('plan_id', 'revision', 'stage_index', 'status')
            object.__setattr__(self, 'user_plan_version',
                               {key: self.plan_context[key] for key in fields if key in self.plan_context})


CURRENT_TURN = ContextVar('agent_lab_current_turn', default=None)  # 默认没有受信任的用户消息。


def policy_text(turn):
    return (turn.instruction_text or turn.original_text) if turn else ''


@contextmanager
def bind_turn(turn):
    """传入：TurnContext 或 None。返回：上下文管理器。作用：绑定后执行，退出时恢复原值。"""
    token = CURRENT_TURN.set(turn)  # ContextVar 能随 asyncio 任务和 LangChain 线程池上下文传播。
    try:
        yield turn
    finally:
        CURRENT_TURN.reset(token)  # 失败、取消和正常返回都不能污染下一个任务。


def retrieval_policy(text):
    """输入真实用户原文；返回本轮联网检索规则，不根据子模型改写的任务扩大范围。

    这是常见中英文请求的保守规则，不是完整自然语言授权解析器或操作系统沙箱。
    本地查笔记默认不联网；用户明确要求联网补查时允许，显式禁止优先。
    """
    text = text.casefold()
    network = r'(?:联网|上网|网上|网络搜索|web\s+search|search\s+the\s+web)'
    denied = (bool(re.search(r'(?:不要|禁止|不用|无需|不必|别|不许).{0,5}' + network, text))
              or any(word in text for word in ('只查本地', '仅查本地', '仅查询本地', '不要联网',
                                               'do not search the web', 'no web search', 'offline only')))
    explicit = bool(re.search(network, text))
    notes = '笔记' in text or bool(re.search(r'\bnotes?\b', text))
    allowed = not denied and (explicit or not notes)
    return {'web_search_allowed': allowed,
            'reason': 'explicitly_offline' if denied else 'local_notes_default' if not allowed
                      else 'explicit_web_request' if explicit else 'normal_tool_policy'}
