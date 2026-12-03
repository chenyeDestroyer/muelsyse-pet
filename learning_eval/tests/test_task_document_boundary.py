"""Offline formal-loop regressions: old PDF state must not execute a new intent."""
import json
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from companion_harness.document_errors import DocumentError
from companion_harness.document_request import bind_documents
from companion_harness.document_store import digest, save_json
from . import test_light_continuation as fixtures
from .test_light_continuation import InspectModel
from .test_resume_execution import successful_task_feedback


class DispositionModel(InspectModel):
    abandon: list[str] = []

    async def _agenerate(self, messages, **kwargs):
        if any(t['function']['name'] == 'resolve_followup' for t in kwargs.get('tools', [])):
            self.seen.append(messages)
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content='', tool_calls=[{
                'name': 'resolve_followup', 'id': 'resolve', 'type': 'tool_call',
                'args': {'action': self.action, 'job_id': self.target, 'abandon_job_ids': self.abandon}}],
                usage_metadata={'input_tokens': 4, 'output_tokens': 1, 'total_tokens': 5}))])
        return await super()._agenerate(messages, **kwargs)


class PrepareModel(DispositionModel):
    document_id: str = ''

    async def _agenerate(self, messages, **kwargs):
        names = {t['function']['name'] for t in kwargs.get('tools', [])}
        if 'resolve_followup' in names:
            return await super()._agenerate(messages, **kwargs)
        self.seen.append(messages)
        replies = [m for m in messages if isinstance(m, ToolMessage)]
        if 'start_task' in names:
            if not replies:
                name, args = 'start_task', {'expected_output': '按本次委派交付实际结果、依据和未完成部分', 'agent': 'research', 'task': '准备PDF ' + self.document_id,
                                          'key': 'prepare',
                                          'tool_scope':[{'name':'document_prepare','actions':[]}]}
            elif successful_task_feedback(messages, 'prepare'):
                name, args = '', {}
            else:
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content='等待资料准备结果。'))])
        elif not replies:
            name, args = 'document_prepare', {'document_id': self.document_id}
        elif 'submit_task_result' in names:
            failed = any(reply.status == 'error' for reply in replies)
            name, args = 'submit_task_result', {'summary':'资料准备失败。' if failed else '资料准备已完成。',
                'completion':'partial' if failed else 'completed',
                'gaps':[{'description':'资料准备失败','tool_name':'document_prepare'}] if failed else []}
        else:
            name, args = '', {}
        reply = AIMessage(content='' if name else '资料准备已完成。', tool_calls=[{
            'name': name, 'args': args, 'id': f'{name}-{len(messages)}', 'type': 'tool_call'}] if name else [],
            usage_metadata={'input_tokens': 4, 'output_tokens': 1, 'total_tokens': 5})
        return ChatResult(generations=[ChatGeneration(message=reply)])


class DocumentBoundaryTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.ContinuationTests.setUp
    original = fixtures.ContinuationTests.original
    followup = fixtures.ContinuationTests.followup

    async def test_fixture_accepts_matching_background_prepare_result(self):
        model = PrepareModel(document_id='fixture-pdf')
        dispatch = await model._agenerate([HumanMessage(content='准备资料')], tools=[{'function':{'name':'start_task'}}])
        self.assertEqual(dispatch.generations[0].message.tool_calls[0]['args']['tool_scope'],
                         [{'name':'document_prepare','actions':[]}])
        report = await model._agenerate([ToolMessage(content='{"status":"ready"}',tool_call_id='prepare')],
            tools=[{'function':{'name':'document_prepare'}},{'function':{'name':'submit_task_result'}}])
        self.assertEqual(report.generations[0].message.tool_calls[0]['name'], 'submit_task_result')
        self.assertEqual(report.generations[0].message.tool_calls[0]['args']['completion'], 'completed')
        messages = [AIMessage(content='', tool_calls=[{'name':'start_task', 'id':'prepare-call',
            'type':'tool_call', 'args':{'key':'prepare'}}]),
            ToolMessage(content=json.dumps({'task_id':'prepare-task','status':'queued'}),tool_call_id='prepare-call'),
            HumanMessage(content='继续处理后台结果：' + json.dumps({'events':[{'task_id':'prepare-task',
                'status':'success','result':{'status':'completed'}}], 'pending':[]}))]
        result = await model._agenerate(messages, tools=[{'function':{'name':'start_task'}}])
        self.assertFalse(result.generations[0].message.tool_calls)

    def old_pdf(self):
        doc = self.ws.documents.register('旧试卷.pdf', b'%PDF-1.4\nfixture never parsed')
        save_json(self.ws.documents.root / ('session-' + digest(self.ws.thread_id)[:24] + '.json'),
                  {'document_ids': [doc['document_id']]})
        return doc

    async def assert_no_pdf_retry(self, action, text):
        self.old_pdf()
        job = self.original()
        with patch.object(self.ws, 'prepare_document',
                side_effect=DocumentError('parse_failed', '页面区域漏转写或重复')) as prepare:
            _, _, result = await self.followup(job, text, action=action)
            self.assertEqual(result['status'], 'completed', result)
            prepare.assert_not_called()

    async def test_new_task_does_not_retry_failed_pdf(self):
        await self.assert_no_pdf_retry('new', '不进行这个任务了，咱们学习随机过程，我不懂概率论怎么学？')

    async def test_explanation_does_not_retry_failed_pdf(self):
        await self.assert_no_pdf_retry('respond', '旧试卷为什么解析失败？')

    def test_old_binding_is_not_a_new_document_requirement(self):
        self.old_pdf()
        self.assertEqual(bind_documents(self.ws, '现在解释随机变量'), {})

    async def test_new_attachment_can_be_kept_without_parsing(self):
        doc = self.old_pdf()
        self.ws.request_document_ids = [doc['document_id']]
        job = self.original()
        with patch.object(self.ws, 'prepare_document', side_effect=AssertionError('unexpected parse')) as prepare:
            _, _, result = await self.followup(job, '附件先放着，请解释期望', action='new')
            self.assertEqual(result['status'], 'completed', result.get('answer'))
            prepare.assert_not_called()

    async def test_continue_can_dispatch_child_to_prepare_pdf(self):
        doc, job = self.old_pdf(), self.original()
        model = PrepareModel(action='continue', target=job['job_id'], document_id=doc['document_id'])
        with patch.object(self.ws.documents, 'prepare', return_value={
                'status': 'ready', 'document_id': doc['document_id'], 'pages': 1, 'sections': [], 'version': 'v1'}) as prepare:
            durable, _, result = await self.followup(job, '继续，但先准备这份PDF', model=model)
        self.assertEqual(durable.job_id, job['job_id'])
        self.assertEqual(result['status'], 'completed', result)
        prepare.assert_called_once()
        self.assertIn('task_started', [e['event'] for e in result['events']])
        self.assertTrue(any(e['event'] == 'tool_started' and e.get('tool') == 'document_prepare'
                            for e in result['events']))
        self.assertIn('document_parse_finished', [e['event'] for e in result['events']])
        events = [e['event'] for e in result['events']]
        self.assertLess(events.index('task_started'), events.index('document_parse_started'))

    async def test_knowledge_import_still_prepares_pdf_inside_tool(self):
        from companion_harness.tools import build_extra_tools
        from agent_core.context import TurnContext, bind_turn
        from .test_long_pdf import make_pdf
        asset = self.ws.import_attachment('试卷.pdf', make_pdf(1), add_knowledge=False)
        tools = build_extra_tools(self.ws)
        tool = next(t for t in tools['learning'] if t.name == 'knowledge_manage')
        turn = TurnContext('u', 't', 'message', '保存到知识库')
        with bind_turn(turn), patch.object(self.ws, 'prepare_document') as prepare, patch.object(
                self.ws, 'index_document', return_value={'saved': True}) as index:
            result = await tool.ainvoke({'action': 'import', 'filename': asset['filename']})
        self.assertTrue(result['saved'])
        prepare.assert_called_once_with(asset['document_id'])
        index.assert_called_once_with(asset['document_id'])

    async def test_explicit_abandon_preserves_receipts_and_stops_resume(self):
        from companion_harness.jobs import JobConflict
        job = self.original()
        self.store.put(job['job_id'], 'tool:saved', {'status': 'done', 'receipt': 'N1'})
        model = DispositionModel(action='new', abandon=[job['job_id']])
        _, _, result = await self.followup(job, '旧任务不做了，解释概率', model=model)
        self.assertEqual(result['status'], 'completed')
        old = self.store.get(job['job_id'], 's')
        self.assertEqual(old['status'], 'abandoned')
        self.assertEqual(self.store.load(job['job_id'], 'tool:saved')['receipt'], 'N1')
        self.assertEqual(len(old['attempts']), 1)
        self.assertNotIn(job['job_id'], [x['job_id'] for x in self.store.followup_candidates('s')])
        self.assertEqual(self.store.load(job['job_id'], 'abandonment')['text'], '旧任务不做了，解释概率')
        with self.assertRaises(JobConflict):
            self.store.claim(old['job_id'], 's', old['revision'], 'must-not-resume')
        restarted = self.store.create('s', 'p', 't', '现在重新处理笔记', 'restart', parent_id=job['job_id'])
        self.assertNotEqual(restarted['job_id'], job['job_id'])
        self.assertEqual(self.store.load(job['job_id'], 'tool:saved')['receipt'], 'N1')

    async def test_new_task_without_abandon_keeps_old_pending(self):
        job = self.original()
        await self.followup(job, '插一句，什么是概率？', model=DispositionModel(action='new'))
        self.assertEqual(self.store.get(job['job_id'], 's')['status'], job['status'])

    def test_stale_or_foreign_abandon_rolls_back_all_targets(self):
        from companion_harness.jobs import JobConflict
        job = self.original()
        foreign = self.store.create('other-session', 'p', 'other-thread', '其他任务', 'foreign')
        current = self.store.create('s', 'p', 't', '本轮放弃', 'current')
        claim = self.store.claim(current['job_id'], 's', current['revision'], 'control')
        try:
            for bad in [{'job_id': job['job_id'], 'revision': job['revision'] + 1},
                        {'job_id': foreign['job_id'], 'revision': foreign['revision']}]:
                with self.assertRaises(JobConflict):
                    self.store.abandon(claim, [{'job_id': job['job_id'], 'revision': job['revision']}, bad],
                                       'current', '不做了')
                self.assertEqual(self.store.get(job['job_id'], 's')['status'], job['status'])
        finally:
            claim.close()

    async def test_invalid_abandon_has_no_partial_effect(self):
        job = self.original()
        model = DispositionModel(action='new', abandon=[job['job_id'], 'outside-candidates'])
        _, _, result = await self.followup(job, '取消旧任务', model=model)
        self.assertNotEqual(result['status'], 'completed')
        self.assertEqual(self.store.get(job['job_id'], 's')['status'], job['status'])

    async def test_continue_and_abandon_same_job_is_rejected(self):
        job = self.original()
        model = DispositionModel(action='continue', target=job['job_id'], abandon=[job['job_id']])
        _, _, result = await self.followup(job, '含糊请求', model=model)
        self.assertNotEqual(result['status'], 'completed')
        self.assertEqual(self.store.get(job['job_id'], 's')['status'], job['status'])
