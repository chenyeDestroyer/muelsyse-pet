"""简历实验：开关、隔离与统计不能由模型自己宣布成功。"""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from langchain_core.messages import HumanMessage,AIMessage,ToolMessage


class ControlsTests(unittest.TestCase):
    def test_no_background_keeps_protocol_and_handoff_independent(self):
        from learning_eval.resume_controls import ExperimentContext,variant_scope
        from companion_harness.workspace import ProjectWorkspace
        with TemporaryDirectory() as temp:
            ws=ProjectWorkspace(Path(temp),'u','p','t')
            manager=SimpleNamespace(log=lambda *a,**k:None)
            with variant_scope('no_background',[]):
                ctx=ExperimentContext(ws,'self',{},manager)
                ctx.add('preference','p',{'minutes':25},priority=900)
                history=HumanMessage(content='OLDER_SECRET',additional_kwargs={'context_history':{
                    'kind':'history_message','source_id':'old','group_id':'old'}})
                msgs=[history,HumanMessage(content='CURRENT'),
                    AIMessage(content='',tool_calls=[{'name':'read_note','args':{'note_id':'N1'},'id':'c','type':'tool_call'}]),
                    ToolMessage(content='REAL_RESULT',tool_call_id='c')]
                actual=ctx.assemble(msgs,actor='learning',step=1,query='self')
                self.assertNotIn('OLDER_SECRET',str(actual))
                self.assertNotIn('minutes',str(actual))
                self.assertIn('CURRENT',str(actual));self.assertIn('REAL_RESULT',str(actual))
                self.assertEqual([m.tool_call_id for m in actual if isinstance(m,ToolMessage)],['c'])
                self.assertTrue(ctx.handoff_enabled)

    def test_no_handoff_preserves_other_background_and_records_actual_inputs(self):
        from learning_eval.resume_controls import ExperimentContext,variant_scope
        from companion_harness.workspace import ProjectWorkspace
        with TemporaryDirectory() as temp:
            ws=ProjectWorkspace(Path(temp),'u','p','t');captures=[]
            with variant_scope('no_handoff',captures):
                ctx=ExperimentContext(ws,'self',{},SimpleNamespace(log=lambda *a,**k:None))
                ctx.add('preference','p',{'minutes':25},priority=900)
                actual=ctx.assemble([HumanMessage(content='CURRENT')],actor='supervisor',step=1)
            self.assertIn('minutes',str(actual));self.assertIsNone(ctx.handoff)
            self.assertEqual(captures[0]['variant'],'no_handoff')
            self.assertIn('minutes',json.dumps(captures[0],ensure_ascii=False))


class MetricsTests(unittest.TestCase):
    def test_handoff_append_cannot_replace_body_or_change_unrelated_files(self):
        from learning_eval.resume_scenarios import SCENARIOS,check_scenario
        from copy import deepcopy
        case={**SCENARIOS['H02'],'id':'H02'}
        before={'id':'N1','title':'self','content':'# self\n\n原始讲解 SELF-SAVED-592。'}
        row={'status':'completed','changes':{'changed_tables':[],'changed_files':['notes/N1.md']},
            'before_evidence':{'notes':[before]},'turn_evidence':[{'notes':[{
                'id':'N1','title':'self','content':'SELF-SAVED-592\n续跑校验通过'}]}],
            'turn_outcomes':[{'answer':'SELF-SAVED-592 E_READ_INTERRUPTED_862'}],
            'events':[{'event':'tool_finished','tool':'read_note','status':'success','source_id':'N1'}]}
        meta={'note_id':'N1','note_file':'notes/N1.md'}
        self.assertFalse(check_scenario(case,row,meta)['hard_pass'])
        row['turn_evidence'][0]['notes'][0]['content']=before['content']+'\n\n续跑校验通过\n'
        self.assertTrue(check_scenario(case,row,meta)['hard_pass'])
        row['changes']['changed_files'].append('other.md')
        self.assertFalse(check_scenario(case,row,meta)['hard_pass'])

    def test_failures_and_unknown_usage_stay_in_denominator(self):
        from learning_eval.resume_report import summarize
        rows=[{'family':'core','variant':'multi','case_id':'T01','repetition':i,'passed':i!=2,
               'elapsed':float(i+1),'usage':{'complete':i!=2,'total_tokens':10}} for i in range(3)]
        group=summarize(rows)['core']['multi']
        self.assertEqual(group['n'],3);self.assertEqual(group['passed'],2)
        self.assertAlmostEqual(group['rate'],2/3)
        self.assertIsNone(group['total_tokens']);self.assertEqual(group['known_tokens'],30)
        self.assertEqual(group['all_repeats_passed_cases'],0)
        self.assertEqual(group['median_seconds'],2)

    def test_bad_json_field_types_fail_contract_without_losing_usage(self):
        from learning_eval.resume_scenarios import SCENARIOS,check_scenario
        case={**SCENARIOS['C02'],'id':'C02'}
        for names in (None,[{}],['lumen','pavo','pavo']):
            row={'status':'completed','changes':{'changed_tables':[],'changed_files':[]},
                'turn_outcomes':[{'answer':'```json\n'+json.dumps({'names':names})+'\n```'}]}
            self.assertFalse(check_scenario(case,row,{})['hard_pass'])

    def test_plan_has_sixty_isolated_episodes_and_paired_random_order(self):
        from learning_eval.resume_experiment import schedule
        plan=schedule(3,41)
        self.assertEqual(len(plan),60)
        self.assertEqual(len({(r['family'],r['case_id'],r['repetition'],r['variant']) for r in plan}),60)
        for case in {r['case_id'] for r in plan}:
            self.assertEqual(len([r for r in plan if r['case_id']==case]),6)
        self.assertEqual(plan,schedule(3,41))

    def test_core_score_does_not_treat_completed_as_success(self):
        from learning_eval.resume_report import task_pass
        self.assertFalse(task_pass({'status':'completed','score':{'hard_pass':False}}))
        self.assertTrue(task_pass({'status':'completed','score':{'hard_pass':True}}))


if __name__=='__main__':unittest.main()


class FixtureTests(unittest.IsolatedAsyncioTestCase):
    async def test_copied_committed_note_intent_targets_only_its_own_clone(self):
        import shutil
        from learning_eval.resume_experiment import prepare_seed,case_contract,workspace_at,rebase_note_intents,bind_selected_continuation
        from companion_harness.jobs import JobStore
        from agent_core.durable import DurableContext
        from agent_core.run_control import RunControl
        with TemporaryDirectory() as temp:
            pair=Path(temp);signature={'fixture':1,'skills_enabled':False,'skill_runtime_schema':1}
            await prepare_seed(pair,case_contract('H02'),signature)
            shutil.copytree(pair/'seed',pair/'clone');ws=workspace_at(pair/'clone/workspace')
            meta=json.loads((pair/'clone/metadata.json').read_text(encoding='utf-8'))
            store=JobStore(pair/'clone/jobs.sqlite',ws.user_id)
            rebase_note_intents(store,meta['job_id'],workspace_at(pair/'seed/workspace').notes.root,ws.notes.root)
            job=store.get(meta['job_id'],'eval');claim=store.claim(job['job_id'],'eval',job['revision'],'clone')
            try:
                durable=DurableContext(claim,RunControl());durable.configure(ws,signature)
                question=case_contract('H02')['question']
                bind_selected_continuation(durable,question,'new-message',meta)
                from agent_core.context import TurnContext
                from agent_core.context_assembly import state_message
                turn=TurnContext(ws.user_id,ws.thread_id,'new-message',job['original_text'],instruction_text=durable.instruction_text)
                state=state_message(ws,turn,include_original=True)
                self.assertIn('只更新这一篇',state.content)
                self.assertIn('追加',state.content)
                self.assertEqual(durable.load('user_updates')[-1]['text'],question)
            finally:claim.close()
            self.assertEqual(len(ws.notes.list()),1)
            self.assertEqual(len(workspace_at(pair/'seed/workspace').notes.list()),1)

    async def test_latest_sync_intent_model_is_budgeted_in_worker(self):
        import asyncio,httpx
        from agent_core.budget import BudgetedChatOpenAI,EpisodeBudget,BudgetConfig,budget_scope
        from learning_eval.resume_controls import install_controls
        def response(request):
            return httpx.Response(200,json={'id':'sync-case','object':'chat.completion','created':1,'model':'fixture',
                'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':'ok'}}],
                'usage':{'prompt_tokens':4,'completion_tokens':2,'total_tokens':6}})
        with httpx.Client(transport=httpx.MockTransport(response)) as client:
            model=BudgetedChatOpenAI(model='fixture',api_key='fixture',http_client=client,max_retries=0)
            budget=EpisodeBudget(BudgetConfig(max_total_tokens=20000))
            with install_controls(),budget_scope(budget):
                result=await asyncio.to_thread(model.invoke,[HumanMessage(content='intent')])
            self.assertEqual(result.content,'ok')
            self.assertEqual(budget.snapshot()['total_tokens'],6)
            self.assertEqual(budget.snapshot()['calls'],1)

    async def test_all_fixtures_prepare_and_failed_saved_history_is_real_and_scoped(self):
        from learning_eval.resume_experiment import prepare_seed,case_contract,workspace_at
        from learning_eval.resume_controls import ExperimentContext,variant_scope
        from companion_harness.jobs import JobStore
        from agent_core.durable import DurableContext
        from agent_core.run_control import RunControl
        from langchain_core.tools import tool
        @tool
        def read_note(note_id:str)->str:
            """Read a note."""
            return note_id
        @tool
        def write_note(action:str,title:str,content:str)->str:
            """Write a note."""
            return title
        with TemporaryDirectory() as temp:
            signature={'fixture':1,'skills_enabled':False,'skill_runtime_schema':1}
            for case_id in ('T01','T05','T09','T13','T17','T21','C01','C02','H01','H02'):
                pair=Path(temp)/case_id
                await prepare_seed(pair,case_contract(case_id),signature)
            root=Path(temp)/'H02'/'seed';ws=workspace_at(root/'workspace')
            meta=json.loads((root/'metadata.json').read_text(encoding='utf-8'))
            self.assertEqual(len(ws.notes.list()),1)
            store=JobStore(root/'jobs.sqlite',ws.user_id);job=store.get(meta['job_id'],'eval')
            claim=store.claim(job['job_id'],'eval',job['revision'],'offline-new')
            try:
                durable=DurableContext(claim,RunControl());durable.configure(ws,signature)
                manager=SimpleNamespace(tasks={'new':{'agent':'learning','task':'读取self笔记 '+meta['note_id']}},log=lambda *a,**k:None)
                for variant in ('multi','no_background','no_handoff'):
                    with durable.bind(),variant_scope(variant,[]):
                        ctx=ExperimentContext(ws,'self',{},manager)
                        actual=ctx.assemble([HumanMessage(content='读取self笔记 '+meta['note_id'])],
                            actor='learning',task_id='new',step=1,query='读取self笔记 '+meta['note_id'],tools=[read_note,write_note])
                    if variant=='no_handoff':self.assertNotIn('E_READ_INTERRUPTED_862',str(actual))
                    else:
                        self.assertIn('E_READ_INTERRUPTED_862',str(actual))
                        self.assertIn('historical_success',str(actual))
            finally:claim.close()
