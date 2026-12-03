"""正式主循环/ScopedTools入口与用量标签验证；仅本地脚本ChatModel。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from pydantic import Field
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage,messages_to_dict
from langchain_core.outputs import ChatGeneration,ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from agent_core.usage import UsageCallback,UsageLedger,CURRENT_USAGE
from learning_eval.tests import test_context_compaction as fixtures
from learning_eval.context_compaction_stress import offline_network_guard


class FixedModel(BaseChatModel):
    calls:list=Field(default_factory=list)
    hostile:bool=False
    @property
    def _llm_type(self):return 'offline-compaction-fixture'
    def bind_tools(self,tools,**kwargs):return self.bind(tools=[convert_to_openai_tool(t) for t in tools])
    def _generate(self,*args,**kwargs):raise AssertionError('async only')
    async def _agenerate(self,messages,**kwargs):
        self.calls.append({'messages':messages_to_dict(messages),'kwargs':kwargs})
        is_summary=str(messages[0].content).startswith('请仅生成历史工具正文摘要')
        reply=AIMessage(content='self归当前实例。' if is_summary else '已完成概念比较。',
            tool_calls=[{'name':'write_note','id':'fake','args':{}}] if self.hostile and is_summary else [])
        reply.usage_metadata={'input_tokens':4,'output_tokens':1,'total_tokens':5}
        return ChatResult(generations=[ChatGeneration(message=reply)])


def make_context():
    from agent_core.context_assembly import ContextAssembler
    context=fixtures.PreparationIntegration().context()
    context.assembler=ContextAssembler(context.scope,'self知识总结',window_tokens=24000,output_reserve=1024)
    return context


class BoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_inspector_preserves_original_long_tool_body(self):
        from agent_core.context_inspector import ContextInputCapture,list_inputs,read_input
        with TemporaryDirectory() as folder,offline_network_guard():
            context=make_context(); rows=fixtures.CompactionContracts().messages()
            workspace=SimpleNamespace(root=Path(folder),user_id='u',project_id='p',thread_id='t')
            manager=SimpleNamespace(root=Path(folder)/'requests'/'r1',request_id='r1',
                                    context=context,log=lambda *a,**kw:None)
            context.manager=manager
            capture=ContextInputCapture(manager,workspace);model=FixedModel(callbacks=[capture])
            original=deepcopy(messages_to_dict(rows))
            projected=await context.prepare_model_input(rows,actor='research',task_id='A',step=1,model=model)
            await model.ainvoke(projected,config={'metadata':{'phase':'research','task_id':'A'}})
            call=next(c for c in list_inputs(workspace)['calls'] if c['actor']=='research')
            data=read_input(workspace,'r1',call['call_id'])
            changed=[r for r in data['comparison']['rows'] if r['status']=='modified']
            self.assertTrue(changed)
            row=next(r for r in changed if data['blocks'][r['after']]['role']=='tool')
            left=data['original_blocks'][row['before']];right=data['blocks'][row['after']]
            self.assertGreater(len(left['content']),len(right['content']))
            self.assertIn('历史工具正文摘要',right['content'])
            budget=data['manifest']['compaction']['budget']
            self.assertGreaterEqual(budget['before_tokens'],budget['trigger_tokens'])
            self.assertLess(budget['after_tokens'],budget['before_tokens'])
            self.assertEqual(budget['reason'],'summarized')
            self.assertEqual(messages_to_dict(rows),original)

    async def test_summary_adapter_without_tools_is_metered_and_cached(self):
        context=make_context();rows=fixtures.CompactionContracts().messages()
        model=FixedModel(callbacks=[UsageCallback('fixture','offline')]);ledger=UsageLedger();token=CURRENT_USAGE.set(ledger)
        try:
            with offline_network_guard() as attempts:
                first=await context.prepare_model_input(rows,actor='research',step=1,task_id='A',model=model)
                second=await context.prepare_model_input(rows,actor='research',step=2,task_id='A',model=model)
            self.assertEqual(attempts,[])
            self.assertEqual(len(model.calls),1)
            self.assertNotIn('tools',model.calls[0]['kwargs'])
            self.assertEqual(model.calls[0]['kwargs']['max_tokens'],1024)
            self.assertEqual(first,second)
            snapshot=ledger.snapshot();self.assertEqual(snapshot['calls'],1)
            self.assertEqual(snapshot['total_tokens'],5)
            self.assertEqual(next(iter(ledger.calls.values()))['label'],'context_compaction')
        finally:CURRENT_USAGE.reset(token)

    async def test_summary_returning_tool_call_is_rejected(self):
        context=make_context()
        with offline_network_guard():
            result=await context.prepare_model_input(fixtures.CompactionContracts().messages(),actor='research',step=1,
                model=FixedModel(hostile=True))
        self.assertNotIn('历史工具正文摘要',str(result))
        self.assertTrue(context.manifests[-1]['compaction']['failures'])
        self.assertEqual(context.compactor.cache,{})

    async def test_scoped_middleware_for_child_and_single_uses_projected_override_only(self):
        from agent_core.agents import ScopedTools
        from agent_core.context_assembly import ContextSource
        from langchain.agents.middleware.types import ModelRequest,ModelResponse
        for actor in ('research','practice','learning','single'):
            with self.subTest(actor=actor),offline_network_guard():
                context=make_context();rows=fixtures.CompactionContracts().messages()
                for kind in ('history_pair', 'history_summary'):
                    context.assembler.add(ContextSource(kind,kind,'OLD-CHAT-'+kind,context.scope))
                before=deepcopy(messages_to_dict(rows));model=FixedModel()
                manager=SimpleNamespace(context=context,tasks={'A':{'agent':actor,'task':'self知识总结'}},
                                        log=lambda *args,**kwargs:None)
                middleware=ScopedTools([],manager,'A',actor=actor)
                request=ModelRequest(model=model,messages=rows[1:],system_message=rows[0])
                seen=[]
                async def handler(projected):
                    seen.append(projected)
                    return ModelResponse(result=[await model.ainvoke([projected.system_message,*projected.messages])])
                await middleware.awrap_model_call(request,handler)
                self.assertEqual(messages_to_dict(rows),before)
                self.assertEqual(request.messages,rows[1:])
                self.assertIn('历史工具正文摘要',str(seen[0].messages))
                self.assertEqual('OLD-CHAT-' in str(model.calls[-1]['messages']), actor=='single')
                self.assertEqual(len(model.calls),2)

    async def test_supervisor_prepares_input_before_real_stream_boundary(self):
        from agent_core.coordination import TaskManager,_run_supervisor
        from agent_core.context_assembly import input_digest
        from langchain_core.messages import messages_from_dict
        with TemporaryDirectory() as folder,offline_network_guard():
            context=make_context();manager=TaskManager(Path(folder)/'request')
            context.manager=manager;manager.context=context
            # 不提供业务turn，避免额外业务状态；历史完整送入正式主循环。
            manager.workspace=SimpleNamespace();model=FixedModel();rows=fixtures.CompactionContracts().messages()
            before=deepcopy(messages_to_dict(rows))
            try:
                result=await _run_supervisor(model,manager,'self知识总结',history=rows[1:])
                self.assertEqual(result['status'],'completed',result)
                self.assertEqual(messages_to_dict(rows),before)
                actual=model.calls[-1]['messages']
                self.assertIn('历史工具正文摘要',str(actual))
                self.assertEqual(context.manifests[-1]['input_digest'],input_digest(messages_from_dict(actual)))
            finally:await manager.close()


if __name__=='__main__':unittest.main()
