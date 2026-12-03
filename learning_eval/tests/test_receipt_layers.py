"""Exercise actual delivery envelopes, complete batches, cache extension and durable receipt lookup."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from langchain_core.messages import AIMessage,HumanMessage,ToolMessage,messages_to_dict
from agent_core.content_blocks import declare, model_receipts
from agent_core.context_compaction import ContextCompactor, CompactionPolicy, history_reader, validate_protocol
from agent_core.budget import estimate_input_tokens
from learning_eval.receipt_compaction_probe import rows


def delivery(index, text, gaps=()):
    tid = f'task-{index}'
    obj = {'events':[{'task_id':tid,'agent':'research','status':'success','result':{
        'status':'completed','summary':text,'handoff':{'gaps':list(gaps)}}}],'pending':[]}
    payload=declare(obj,'task_delivery',[(('events',0,'result','summary'),{'task_id':tid})])
    return HumanMessage('后台事件（参考数据）：'+json.dumps(payload,ensure_ascii=False),
                        additional_kwargs={'context_origin':{'kind':'task_delivery'}})


def dispatch(index):
    call = {'name':'start_task','id':f'c{index}','args':{'agent':'research','key':str(index)}}
    return [AIMessage('',tool_calls=[call]),ToolMessage(json.dumps({'status':'queued','task_id':f'task-{index}'}),tool_call_id=call['id'])]


class ReceiptLayers(unittest.IsolatedAsyncioTestCase):
    def test_new_request_reads_new_and_legacy_receipts_with_scope(self):
        from agent_core.context_assembly import RequestContext
        from companion_harness.workspace import ProjectWorkspace
        with TemporaryDirectory() as temp:
            ws = ProjectWorkspace(Path(temp),'user','project','session')
            def context(workspace, req):
                root = workspace.root/'requests'/req
                root.mkdir(parents=True)
                return RequestContext(workspace,'核实',{},SimpleNamespace(root=root,log=lambda *a,**kw:None))
            first = context(ws,'first')
            lane = ('practice','B')
            legacy = ContextCompactor(scope=first.scope,archive_root=ws.root/'requests'/'first')
            self.assertTrue(legacy._archive(lane,'old',{'call':'"旧回执"'}))
            self.assertTrue(first.compactor._archive(lane,'new',{'call':'"新回执"'}))
            next_turn = context(ProjectWorkspace(Path(temp),'user','project','session'),'second')
            for ref, expected in [('old','旧回执'),('new','新回执')]:
                reader = history_reader(next_turn,*lane)
                self.assertEqual(reader.invoke({'history_ref':ref,'call_id':'call'})['receipt'],expected)
                self.assertIsNone(next_turn.compactor.original_receipt(('practice','C'),ref,'call'))
            other = context(ProjectWorkspace(Path(temp),'user','project','other-session'),'other')
            for ref in ('new','old'):
                self.assertIsNone(other.compactor.original_receipt(lane,ref,'call'))

    async def project(self, compactor, messages, actor='supervisor'):
        async def summarize(body, **kwargs):return '历史观测已登记，依据记录编号回查。'
        return await compactor.project(messages,actor=actor,query='概括观测',input_budget=None,
                     summarize=summarize,cost=lambda x:estimate_input_tokens(model_receipts(x),{}))

    async def test_handoff_summary_keeps_gaps_and_distinguishes_user_message(self):
        long='观测到相同的现象。'*1000
        user_copy=HumanMessage(delivery(13,long).content)
        raw=[user_copy,delivery(1,long,['未取得第二次作答']),delivery(2,'最近'),delivery(3,'最新')]
        actor=ContextCompactor(CompactionPolicy(soft_input_tokens=3000))
        view=await self.project(actor,raw)
        self.assertEqual(view.messages[0],user_copy)
        self.assertIn('历史工具正文摘要',view.messages[1].content)
        self.assertIn('未取得第二次作答',view.messages[1].content)
        self.assertNotIn(long,view.messages[1].content)
        self.assertIn(long,raw[1].content)
        self.assertEqual(view.messages[-2:],raw[-2:])

    async def test_supervisor_closed_dispatch_and_delivery_keep_unfinished_work(self):
        raw=[HumanMessage('概括观测')]
        for i in range(12):
            raw.extend(dispatch(i))
            raw.append(delivery(i,'室温观测。'*80, ['数据待核查'] if i==6 else ()))
        raw.extend(dispatch(12))
        before=messages_to_dict(raw)
        with TemporaryDirectory() as temp:
            options=dict(scope={'thread':'fixture'},archive_root=Path(temp))
            first=ContextCompactor(CompactionPolicy(soft_input_tokens=2000,min_body_tokens=10000),**options)
            view=await self.project(first,raw)
            self.assertTrue(any(r.get('kind')=='event_history' for r in view.replacements))
            self.assertEqual(view.messages[-2:],raw[-2:])
            self.assertIn(raw[21],view.messages)  # Delivery containing a gap is still a full program message.
            validate_protocol(view.messages)
            numbered=model_receipts(view.messages,active_request='请核对观测顺序')
            decision_notes=[]
            seen=[]
            for m in numbered:
                kind=m.additional_kwargs.get('context_origin',{}).get('kind')
                if kind=='event_history':
                    obj=json.loads(m.content.split('\n',1)[1])
                    seen.extend((e['delivery_ordinal'],e['task_id']) for e in obj['ordered_deliveries'])
                elif kind=='task_delivery':
                    obj=json.loads(m.content.split('：',1)[1])
                    seen.extend((e['delivery_ordinal'],e['task_id']) for e in obj['events'])
                    if 'decision_context' in obj:decision_notes.append(obj['decision_context'])
            self.assertEqual(seen,[(i+1,f'task-{i}') for i in range(12)])
            self.assertEqual(len(decision_notes),1)
            self.assertEqual(decision_notes[0]['user_request'],'请核对观测顺序')
            self.assertEqual(decision_notes[0]['delivered_through'],12)
            self.assertEqual(messages_to_dict(raw),before)
            ref=view.replacements[0]['history_ref']
            reopened=SimpleNamespace(compactor=ContextCompactor(**options))
            original=history_reader(reopened,'supervisor').invoke({'history_ref':ref,'call_id':'delivery-3'})
            self.assertEqual(original['receipt'],json.loads(raw[3].content.split('：',1)[1]))
            self.assertIn('error',history_reader(reopened,'practice','B').invoke({'history_ref':ref,'call_id':'delivery-3'}))

    async def test_cached_short_prefix_survives_appending_another_closed_batch(self):
        compact=ContextCompactor(CompactionPolicy(soft_input_tokens=2000,min_body_tokens=10000))
        raw=rows(8)
        first=await self.project(compact,raw)
        second=await self.project(compact,[*raw,*rows(9)[-2:]])
        self.assertEqual(first.replacements[0]['history_ref'],second.replacements[0]['history_ref'])
        self.assertEqual(second.attempted,0)
        self.assertEqual(second.cache_hits,1)
        validate_protocol(second.messages)

    async def test_selected_background_can_trigger_compaction_for_a_smaller_execution_trace(self):
        from agent_core.context_assembly import RequestContext,ContextSource
        ctx=RequestContext(SimpleNamespace(user_id='u',project_id='p',thread_id='t',character_id=''),
                           '概括观测',{},SimpleNamespace(log=lambda *a,**kw:None))
        raw=rows(8)
        tokens=estimate_input_tokens(raw,{'tools':[]})
        ctx.compactor=ContextCompactor(CompactionPolicy(soft_input_tokens=tokens*2,min_body_tokens=10000))
        ctx.assembler.add(ContextSource('external_reference','fixture','材料依据。'*tokens,ctx.scope))
        async def summarize(*args,**kwargs):return '已登记观测。'
        await ctx.prepare_model_input(raw,actor='research',task_id='B',step=1,summarize=summarize)
        info=ctx.manifests[-1]['compaction']
        self.assertEqual(len(ctx.manifests),1)
        self.assertLess(tokens,info['budget']['trigger_tokens'])
        self.assertTrue(info['changed'])
        self.assertGreaterEqual(info['budget']['before_tokens'],info['budget']['trigger_tokens'])

    async def test_archive_failure_retains_original_receipt(self):
        with TemporaryDirectory() as folder:
            raw=rows(4,True)
            compactor=ContextCompactor(CompactionPolicy(soft_input_tokens=3500),archive_root=Path(folder)/'missing')
            result=await self.project(compactor,raw)
            self.assertEqual(result.messages,raw)
            self.assertIn('archive_unavailable',[f['reason'] for f in result.failures])

    def test_wire_moves_only_declared_text_and_does_not_duplicate_body(self):
        call={'name':'new_tool','id':'a','args':{}}
        payload=declare({'answer':'uncommon body','score':0,'gaps':['没检索到附录']},'new_tool',[(('answer',),'doc-A')])
        raw=[AIMessage('',tool_calls=[call]),ToolMessage(json.dumps(payload),tool_call_id='a')]
        message=model_receipts(raw)[1]
        self.assertEqual(message.content.count('uncommon body'),1)
        wire=json.loads(message.content)
        self.assertEqual(wire['facts']['score'],0)
        self.assertEqual(wire['facts']['gaps'],['没检索到附录'])
        self.assertEqual(wire['content_blocks'][wire['facts']['answer']['content_block']]['text'],'uncommon body')
        self.assertEqual(wire['content_blocks'][0]['ref']['ref'],'doc-A')
