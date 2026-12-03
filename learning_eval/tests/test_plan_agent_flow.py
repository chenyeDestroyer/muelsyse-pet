"""真实主子 Agent/工具/消息/SQLite 链路，模型响应按脚本控制。"""
import json
import tempfile
from pathlib import Path
from typing import Any
import unittest
from pydantic import Field
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from .test_resume_execution import PausingModel
from companion_harness.request_pipeline import run_turn
from companion_harness.workspace import ProjectWorkspace


class PlanFlowModel(PausingModel):
    ws: Any = None
    actions: list = Field(default_factory=list)
    supervisor_steps: int = 0
    specialist_steps: int = 0
    prefix: str = ''

    def _generate(self,messages,**kwargs):
        payload=json.loads(messages[-1].content)
        assert 'proposed_action' in payload
        self.seen.append(messages)
        return self.reply(json.dumps({'allowed':True,'reason':'模拟语义判断','target_stage_id':'',
            'intake':{'goal':'Python脚本','background':'零基础','schedule':'每天半小时'}},ensure_ascii=False))

    def reply(self,content='',call=None):
        message=AIMessage(content=content,tool_calls=[call] if call else [],
            usage_metadata={'input_tokens':8,'output_tokens':2,'total_tokens':10})
        return ChatResult(generations=[ChatGeneration(message=message)])

    async def _agenerate(self,messages,**kwargs):
        if not kwargs.get('tools') and 'proposed_action' in str(messages[-1].content):
            return self._generate(messages, **kwargs)
        self.seen.append(messages)
        names={t['function']['name'] for t in kwargs.get('tools',[])}
        if 'start_task' in names:
            self.supervisor_steps+=1
            if self.supervisor_steps==1:
                return self.reply(call={'name':'start_task','id':'dispatch','type':'tool_call',
                    'args':{'expected_output': '按本次委派交付实际结果、依据和未完成部分', 'agent':'learning','task':'按用户要求更新学习计划，信息不足问一个选项题并等待。','key':'plan',
                        'tool_scope':[{'name':'study_plan','actions':sorted({a['action'] for a in self.actions})}]}})
            if any('"status": "success"' in str(m.content) for m in messages):
                return self.reply('学习计划操作已完成；请回答显示的问题或核对右侧草案。')
            return self.reply()
        if self.specialist_steps<len(self.actions):
            args=dict(self.actions[self.specialist_steps]);self.specialist_steps+=1
            current=self.ws.plan_service.snapshot(self.ws.thread_id)['plan']
            if current and args['action']!='begin':
                args.update(plan_id=current['plan_id'],expected_revision=current['revision'])
                if args['action']=='answer':args['question_id']=current['question']['id']
            return self.reply(call={'name':'study_plan','id':'plan-'+str(self.specialist_steps),'type':'tool_call',
                'args':{**args,'operation_key':self.prefix+'-op-'+str(self.specialist_steps)}})
        if 'submit_task_result' in names:
            return self.reply(call={'name': 'submit_task_result', 'id': 'plan-report', 'type': 'tool_call',
                'args': {'summary': '已经取得保存回执。', 'completion': 'completed', 'gaps': []}})
        return self.reply('已经取得保存回执。')


class FlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_question_suspends_specialist_without_another_model_decision(self):
        with tempfile.TemporaryDirectory(dir=Path('learning_eval/reports').resolve()) as root:
            ws=ProjectWorkspace(Path(root),'u','p','t')
            model=PlanFlowModel(ws=ws,prefix='wait',actions=[{'action':'begin','goal':'Python'},
                {'action':'ask','field':'goal','question':'学习目标？','options':['写脚本','做网站']},
                {'action':'ask','field':'background','question':'基础？','options':['没有','有']}])
            result=await run_turn(ws,'制定计划',model,{'name':'测试','persona':'清晰'},{'id':'fixture'},
                message_id='wait',learn_memory=False,web=False,vision=False,max_decisions=5)
            calls = [event for event in result['events'] if event['event'] == 'model_finished']
            self.assertEqual(sum(event.get('agent') == 'learning' for event in calls), 2)
            self.assertLessEqual(sum(event.get('agent') == 'supervisor' for event in calls), 2)
            self.assertEqual(result['status'],'completed')

    async def test_question_answer_draft_confirm_advance_through_agents(self):
        reports=Path('learning_eval/reports');reports.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=reports) as root:
            ws=ProjectWorkspace(Path(root),'u','p','t')
            async def run(text,actions,mid):
                model=PlanFlowModel(ws=ws,actions=actions,prefix=mid)
                result=await run_turn(ws,text,model,{'name':'测试','persona':'清晰'},{'id':'fixture','sha256':'fixture'},
                    message_id=mid,learn_memory=False,web=False,vision=False)
                self.assertEqual(result['status'],'completed',[e for e in result['events'] if e.get('event')=='tool_error_feedback'])
                self.assertTrue(any(e.get('event')=='tool_finished' and e.get('tool')=='study_plan' for e in result['events']))
                return result,model
            first,_=await run('制定Python学习计划',[
                {'action':'begin','goal':'Python脚本'},
                {'action':'ask','field':'background','question':'你有哪些基础？','options':['零基础','有其他语言基础']}],'m1')
            self.assertEqual(ws.plan_service.context('t')['status'],'collecting')
            second,model=await run('零基础，每天半小时，想写Python脚本',[
                {'action':'answer'},
                {'action':'create','goal':'Python脚本','stages':['基础','循环','函数']}],'m2')
            self.assertEqual(ws.plan_service.context('t')['status'],'draft')
            self.assertTrue(any(isinstance(m,ToolMessage) and 'saved' in str(m.content) for seq in model.seen for m in seq))
            await run('确认计划',[{'action':'confirm'}],'m3')
            final,_=await run('/plan-next',[{'action':'advance'}],'m4')
            self.assertEqual(ws.plan_service.context('t')['stage_index'],1)
            self.assertFalse(any(d.get('label')=='plan_intent' for d in final['usage']['details']))

if __name__=='__main__':unittest.main()
