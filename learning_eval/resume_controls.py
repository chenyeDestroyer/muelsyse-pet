"""只在独立评测进程安装的消融；业务模块及默认配置不变。"""
from contextlib import contextmanager
from contextvars import ContextVar
from unittest.mock import patch
import asyncio
import time

from langchain_core.messages import messages_to_dict
from agent_core.context_assembly import RequestContext
from agent_core.budget import BudgetedChatOpenAI,BudgetExceeded,_usage
from langchain_openai import ChatOpenAI

CURRENT_VARIANT=ContextVar('resume_eval_variant',default=('multi',None))
ORIGINAL_SYNC_GENERATE=BudgetedChatOpenAI._generate


def budgeted_worker_generate(self,messages,stop=None,run_manager=None,**kwargs):
    """最新同步意图识别运行在工具工作线程；计入同一预算，保留SDK超时与实际usage。"""
    budget,admission,kwargs=self._budget_args(messages,kwargs)
    if budget is None:return ORIGINAL_SYNC_GENERATE(self,messages,stop,run_manager,**kwargs)
    try:asyncio.get_running_loop()
    except RuntimeError:pass
    else:raise BudgetExceeded('评测同步模型必须位于工作线程，不能阻塞事件循环')
    identifier=budget.reserve(*admission)
    while identifier is None:
        time.sleep(.01);identifier=budget.reserve(*admission)
    result=None;status='failed'
    try:
        kwargs['timeout']=min(float(kwargs.get('timeout') or 25),max(.001,budget.remaining_seconds()))
        result=ChatOpenAI._generate(self,messages,stop,run_manager,**kwargs)
        status='completed';return result
    finally:budget.settle(identifier,_usage(result),status)


@contextmanager
def variant_scope(variant,captures):
    if variant not in ('single','multi','no_background','no_handoff'):
        raise ValueError('未知实验组')
    token=CURRENT_VARIANT.set((variant,captures))
    try:yield
    finally:CURRENT_VARIANT.reset(token)


class ExperimentContext(RequestContext):
    def __init__(self,*args,**kwargs):
        self.variant,self.captures=CURRENT_VARIANT.get()
        self.handoff_enabled=self.variant!='no_handoff'
        super().__init__(*args,**kwargs)
        if not self.handoff_enabled:self.handoff=None

    def _load(self,references):
        if self.variant!='no_background':return super()._load(references)

    def add(self,kind,*args,**kwargs):
        if self.variant!='no_background':return super().add(kind,*args,**kwargs)

    def history(self,messages):
        if self.variant!='no_background':return super().history(messages)

    def assemble(self,messages,**kwargs):
        if self.variant=='no_background':
            messages=[m for m in messages if not m.additional_kwargs.get('context_history')]
        actual=super().assemble(messages,**kwargs)
        if self.captures is not None and not kwargs.get('_preview'):
            manifest=self.manifests[-1]
            self.captures.append({'variant':self.variant,'actor':kwargs['actor'],
                'task_id':kwargs.get('task_id'),'step':kwargs.get('step'),
                'manifest':manifest,'messages':messages_to_dict(actual)})
        return actual


@contextmanager
def install_controls():
    # 不跨进程影响桌宠；整个实验顺序执行，ContextVar传给本episode的异步子任务。
    with patch('agent_core.context_assembly.RequestContext',ExperimentContext),\
            patch.object(BudgetedChatOpenAI,'_generate',budgeted_worker_generate):yield
