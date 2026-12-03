import json
from pathlib import Path
import tempfile
import unittest

from learning_repository import LearningRepository
from learning_observations import LearningObservations


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = LearningRepository(Path(self.tmp.name) / 'learning.sqlite', 'u')
        self.service = LearningObservations(self.repo)

    def tearDown(self):
        self.tmp.cleanup()

    def observe(self, kind='question', text='self是什么意思？', topic='Python self 指向实例', **kw):
        return self.service.observe(message_id=kw.pop('message_id', 'm1'), original=text,
            topic=topic, kind=kind, quote=text, **kw)

    def test_question_is_not_weakness(self):
        self.observe()
        item = self.service.profile()['records'][0]
        self.assertEqual(item['status'], 'learning')
        self.assertFalse(self.service.profile(review_only=True)['records'])
        self.assertEqual(item['evidence']['kind'], 'question')

    def test_profile_retains_corrected_self_report_and_prior_question_attempt_evidence(self):
        from companion_harness.workspace import ProjectWorkspace
        from agent_core.context import TurnContext
        ws = ProjectWorkspace(Path(self.tmp.name)/'journey', 'u', 'p', 's')
        question = 'Python 实例方法的 self 指向什么？'
        ws.conversation.add_user('s','请出一道 self 题','q')
        q = ws.workflow.create(TurnContext('u','s','q','请出一道 self 题'),
                               topic='self',question=question,reference_answer='当前实例',
                               operation_key='q',mode='standalone')
        ws.conversation.add_user('s','self 指向类','a')
        a = ws.workflow.assess(TurnContext('u','s','a','self 指向类'),q['archive_id'],
                               feedback='self 指向实例',verdict='incorrect')
        obs = LearningObservations(ws.learning)
        obs.observe(message_id='m1',original='self 我不会',topic='self',kind='difficulty',quote='self 我不会')
        obs.observe(message_id='m2',original='self 我现在理解了',topic='self',kind='self_report',
                    quote='self 我现在理解了',status='understood')
        item = obs.profile(topic='self')['records'][0]
        self.assertEqual(item['status'],'understood')
        self.assertEqual(item['evidence']['kind'],'self_report')
        self.assertEqual(item['evidence']['source_message_id'],'m2')
        self.assertTrue(any(x['attempt_id']==a['attempt_id'] and x['archive_id']==q['archive_id']
                            and x['assessment']['verdict']=='incorrect' for x in item['practice_evidence']))
        self.assertEqual([x['kind'] for x in item['observation_history']], ['self_report','difficulty'])
        from agent_core.evidence import bounded_records
        forwarded, _ = bounded_records([item])
        self.assertEqual(forwarded[0]['practice_evidence'][0]['attempt_id'],a['attempt_id'])
        self.assertNotIn('answer',forwarded[0]['practice_evidence'][0])
        self.assertNotIn('question',forwarded[0]['practice_evidence'][0])
        self.assertNotIn('feedback',forwarded[0]['practice_evidence'][0])
        self.assertEqual(item['practice_evidence'][0]['answer'], 'self 指向类')
        self.assertEqual(forwarded[0]['observation_history'][0]['message_id'],'m2')

    def test_profile_finds_specific_self_topic_without_matching_selfish(self):
        from companion_harness.workspace import ProjectWorkspace
        from agent_core.context import TurnContext
        ws=ProjectWorkspace(Path(self.tmp.name)/'topic-match','u','p','s')
        ids=[]
        for i,topic in enumerate(('Python self 与实例方法','selfish 这个单词')):
            qid='q'+str(i); aid='a'+str(i)
            ws.conversation.add_user('s','出题 '+topic,qid)
            q=ws.workflow.create(TurnContext('u','s',qid,'出题 '+topic),topic=topic,question=topic+'问题',
                reference_answer='答案',operation_key=qid,mode='standalone')
            ws.conversation.add_user('s','作答 '+topic,aid)
            ws.workflow.assess(TurnContext('u','s',aid,'作答 '+topic),q['archive_id'],feedback='反馈',verdict='incorrect')
            ids.append(q['archive_id'])
        obs=LearningObservations(ws.learning)
        obs.observe(message_id='m',original='self 我现在理解了',topic='self',kind='self_report',
                    quote='self 我现在理解了',status='understood')
        item=obs.profile(topic='self')['records'][0]
        self.assertEqual([a['archive_id'] for a in item['practice_evidence']],[ids[0]])
        self.assertEqual(item['practice_evidence'][0]['topic_match'],'token_candidate')
        self.assertEqual(item['evidence']['source_message_id'],'m')

    def test_specific_profile_can_find_short_topic_as_candidate(self):
        from learning_observations import topic_token_candidate
        self.assertEqual(topic_token_candidate('self','Python 实例方法中的 self'),1)
        self.assertEqual(topic_token_candidate('selfish','Python 实例方法中的 self'),0)
        self.assertEqual(topic_token_candidate('self','Python selfish'),0)

    def test_chinese_topic_is_only_a_candidate_with_source(self):
        from companion_harness.workspace import ProjectWorkspace
        from agent_core.context import TurnContext
        ws = ProjectWorkspace(Path(self.tmp.name)/'chinese-topic', 'u', 'p', 's')
        ids = []
        for i, topic in enumerate(('植物光合作用与能量转换', '动物呼吸作用')):
            question_id, answer_id = f'q{i}', f'a{i}'
            ws.conversation.add_user('s', '请创建练习', question_id)
            archive = ws.workflow.create(TurnContext('u','s',question_id,'请创建练习'),
                topic=topic, question=topic+'的问题', reference_answer='参考答案',
                operation_key=question_id, mode='standalone')
            ws.conversation.add_user('s', '我的答案', answer_id)
            ws.workflow.assess(TurnContext('u','s',answer_id,'我的答案'), archive['archive_id'],
                feedback='反馈', verdict='incorrect')
            ids.append(archive['archive_id'])
        obs = LearningObservations(ws.learning)
        obs.observe(message_id='m', original='光合作用我需要复习', topic='光合作用',
                    kind='difficulty', quote='光合作用我需要复习')
        records = obs.profile(topic='光合作用')['records'][0]['practice_evidence']
        self.assertEqual([r['archive_id'] for r in records], [ids[0]])
        self.assertEqual(records[0]['topic_match'], 'token_candidate')

    def test_chinese_single_character_is_not_a_topic_candidate(self):
        from learning_observations import topic_token_candidate
        self.assertEqual(topic_token_candidate('力','摩擦力'), 0)

    def test_difficulty_correction_and_weak_question(self):
        self.observe('difficulty', '我总是分不清self指向哪个实例')
        self.assertEqual(self.service.profile(review_only=True)['total_matches'], 1)
        self.observe('self_report', '我已经理解self指向实例了', message_id='m2', status='understood')
        self.observe(message_id='m3')
        item = self.service.profile()['records'][0]
        self.assertEqual(item['status'], 'understood')
        self.assertEqual(item['evidence']['kind'], 'self_report')
        self.assertEqual(item['latest_observation']['kind'], 'question')

    def test_pause_is_separate_from_mastery_and_can_resume(self):
        self.observe('difficulty', '我还不懂self指向实例')
        self.observe('preference', '先不复习self指向实例', message_id='m2', review_preference='paused')
        item = self.service.profile()['records'][0]
        self.assertEqual(item['status'], 'review')
        self.assertEqual(item['review_preference'], 'paused')
        self.assertFalse(self.service.profile(review_only=True)['records'])
        self.observe('preference', '恢复复习self指向实例', message_id='m3', review_preference='enabled')
        self.assertEqual(self.service.profile(review_only=True)['total_matches'], 1)

    def test_idempotence_and_scope(self):
        a = self.observe()
        b = self.observe()
        self.assertTrue(b['replayed'])
        self.assertEqual(a['observation_id'], b['observation_id'])
        self.assertEqual(len(self.repo.recent()), 1)
        other = LearningObservations(LearningRepository(self.repo.database, 'other'))
        self.assertFalse(other.profile()['records'])

    def test_quote_and_topic_reference_validation(self):
        with self.assertRaises(ValueError):
            self.service.observe(message_id='m', original='你好', topic='self', kind='question', quote='我不懂')
        with self.assertRaises(ValueError):
            self.observe(topic_key='invented-key')
        self.assertFalse(self.repo.recent())

    def test_synonym_reuses_confirmed_topic_key(self):
        self.observe()
        key = self.service.profile()['records'][0]['topic_key']
        self.observe('difficulty', '我还是搞不懂实例参数', topic='实例参数', topic_key=key, message_id='m2')
        self.assertEqual(self.service.profile()['total_matches'], 1)
        self.assertEqual(self.repo.recent()[0].topic, 'Python self 指向实例')

    def test_known_key_does_not_require_repeating_topic_name(self):
        self.observe()
        key=self.service.profile()['records'][0]['topic_key']
        receipt=self.observe('self_report','我懂self了',topic='',topic_key=key,status='understood',message_id='m2')
        self.assertEqual(receipt['status'],'understood')

    def test_same_message_can_add_preference_after_state(self):
        self.observe('self_report','self我懂了，先不复习',status='understood')
        result=self.observe('preference','self我懂了，先不复习',review_preference='paused')
        self.assertTrue(result['preference_added'])
        self.assertEqual(len(self.repo.recent()),1)
        item=self.service.profile()['records'][0]
        self.assertEqual(item['review_preference'],'paused')
        self.assertEqual(item['preference_evidence']['quote'],'self我懂了，先不复习')

    def test_preference_before_self_report_is_also_safe(self):
        self.observe('difficulty','我还不懂self',message_id='old')
        self.observe('preference','self我懂了，先不复习',review_preference='paused')
        result=self.observe('self_report','self我懂了，先不复习',status='understood')
        self.assertTrue(result['state_changed'])
        item=self.service.profile()['records'][0]
        self.assertEqual(item['status'],'understood')
        self.assertEqual(item['review_preference'],'paused')
        self.assertEqual(len(self.repo.recent()),2)
        self.observe('self_report','self我懂了，先不复习',status='understood')
        self.assertEqual(len(self.repo.recent()),2)

    def test_do_not_record(self):
        result = self.observe('difficulty', '不要记录，我还不懂self')
        self.assertFalse(result['saved'])
        self.assertFalse(self.repo.recent())

    def test_old_records_and_practice_remain_authoritative(self):
        self.repo.record('self', 'review', '旧的错题证据')
        self.assertEqual(self.service.profile(review_only=True)['total_matches'], 1)
        self.repo.record('self', 'understood', '用户后来确认')
        self.assertEqual(self.service.profile(review_only=True)['total_matches'], 0)

    def test_question_does_not_overwrite_existing_review(self):
        self.observe('difficulty', '我不懂self指向实例')
        self.observe(message_id='m2')
        self.assertEqual(self.service.profile()['records'][0]['status'], 'review')

    def test_review_filters_before_pagination(self):
        for i in range(25):
            self.repo.record('topic'+str(i), 'review')
        self.service.observe(message_id='pause',original='暂时不要复习topic24',topic='topic24',
            kind='preference',quote='暂时不要复习topic24',review_preference='paused')
        result = self.service.profile(review_only=True,limit=3)
        self.assertEqual(result['total_matches'],24)
        self.assertEqual(result['records'][0]['topic'],'topic23')
        self.assertEqual(len(self.repo.pending_review()),20)
        self.assertEqual(self.repo.query(filter_status='review',latest_only=True,exclude_paused=True)['total_matches'],24)

    def test_tool_uses_bound_message_and_retains_evidence(self):
        from companion_harness.workspace import ProjectWorkspace
        from agent_core.tools import build_tools
        from agent_core.context import TurnContext, bind_turn
        from agent_core.evidence import bounded_records
        from agent_core.tool_policy import tool_policy
        ws = ProjectWorkspace(Path(self.tmp.name)/'ws','u','p','t')
        tool = next(t for t in build_tools(ws)['learning'] if t.name=='learning_records')
        with bind_turn(TurnContext('u','t','actual-message','self指向实例我已经懂了，不用再复习')):
            receipt=tool.invoke(dict(action='observe',topic='self指向实例',observation_kind='self_report',
                status='understood',quote='self指向实例我已经懂了，不用再复习',review_preference='paused'))
        self.assertTrue(receipt['saved'])
        result=tool.invoke({'action':'profile'})
        evidence, _ = bounded_records(result['records'])
        self.assertEqual(evidence[0]['evidence']['source_message_id'],'actual-message')
        self.assertEqual(evidence[0]['review_preference'],'paused')
        self.assertTrue(tool_policy('learning_records',{'action':'observe'}).is_write)
        self.assertEqual(tool_policy('learning_records',{'action':'recommend'}).kind,'read')

    def test_continuation_uses_new_message_not_old_task_origin(self):
        from companion_harness.workspace import ProjectWorkspace
        from agent_core.tools import build_tools
        from agent_core.context import TurnContext, bind_turn
        from learning_observations import CURRENT_LEARNING_SOURCE
        ws=ProjectWorkspace(Path(self.tmp.name)/'ws','u','p','t')
        tool=next(t for t in build_tools(ws)['learning'] if t.name=='learning_records')
        token=CURRENT_LEARNING_SOURCE.set({'message_id':'new-message','original':'self我已经懂了'})
        try:
            with bind_turn(TurnContext('u','t','old-task-origin','self我不懂',instruction_text='self我不懂\n后续真实用户消息：self我已经懂了')):
                result=tool.invoke({'action':'observe','topic':'self','observation_kind':'self_report',
                    'status':'understood','quote':'self我已经懂了'})
                rejected=tool.invoke({'action':'observe','topic':'self','observation_kind':'difficulty','quote':'self我不懂'})
            self.assertTrue(result['saved'])
            self.assertFalse(rejected['saved'])
            record=tool.invoke({'action':'profile'})['records'][0]
            self.assertEqual(record['evidence']['source_message_id'],'new-message')
        finally:
            CURRENT_LEARNING_SOURCE.reset(token)


class ExtractionTests(unittest.IsolatedAsyncioTestCase):
    async def test_joint_extraction_and_invalid_quote(self):
        from companion_harness.memory import MemoryStore
        from langchain_core.messages import AIMessage
        class Model:
            calls=[]
            async def ainvoke(self,messages,**kw):
                self.calls.append(messages)
                return AIMessage(content=json.dumps({'memories':[], 'learning_observations':[
                    {'topic':'self','topic_quote':'self','kind':'question','quote':'self是什么意思'},
                    {'topic':'self','topic_quote':'self','kind':'difficulty','quote':'不存在的用户话'}]}))
        with tempfile.TemporaryDirectory() as folder:
            repo=LearningRepository(Path(folder)/'learning.sqlite','u')
            memory=MemoryStore(Path(folder)/'memory.sqlite')
            model=Model()
            result=await memory.learn(model,'p','c','m','self是什么意思？',learning=repo)
            self.assertEqual(len(model.calls),1)
            self.assertEqual(len(result['learning_receipts']),1)
            self.assertEqual(len(result['rejected_observations']),1)
            self.assertFalse(memory.list('project:p'))
            self.assertEqual(len(repo.recent()),1)

    async def test_ambiguous_model_proposal_cannot_silently_update_after_clarification(self):
        from companion_harness.memory import MemoryStore
        from langchain_core.messages import AIMessage
        class Model:
            async def ainvoke(self,*a,**kw):
                return AIMessage(content=json.dumps({'memories':[], 'learning_observations':[
                    {'topic':'Python self','topic_key':'python self','topic_quote':'self','kind':'self_report',
                     'quote':'之前那个知识点我已经会了','status':'understood'}]}))
        with tempfile.TemporaryDirectory() as folder:
            repo=LearningRepository(Path(folder)/'learning.sqlite','u')
            repo.record('Python self','review')
            memory=MemoryStore(Path(folder)/'memory.sqlite')
            result=await memory.learn(Model(),'p','c','m','之前那个知识点我已经会了，改一下',learning=repo)
            self.assertEqual(result['skipped_observations'],['topic_not_grounded_in_current_message'])
            self.assertEqual(len(repo.recent()),1)
            self.assertEqual(repo.recent()[0].status,'review')

    async def test_extraction_failure_does_not_write(self):
        from companion_harness.memory import MemoryStore
        class Model:
            async def ainvoke(self,*a,**kw): raise TimeoutError()
        with tempfile.TemporaryDirectory() as folder:
            repo=LearningRepository(Path(folder)/'learning.sqlite','u')
            memory=MemoryStore(Path(folder)/'memory.sqlite')
            result=await memory.learn(Model(),'p','c','m','self是什么意思？',learning=repo)
            self.assertEqual(result['error_type'],'TimeoutError')
            self.assertFalse(repo.recent())


if __name__ == '__main__':
    unittest.main()
