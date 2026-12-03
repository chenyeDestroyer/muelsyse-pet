"""Real repositories and assembled messages; no paid model calls."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from agent_core.context_assembly import RequestContext
from agent_core.evidence import query_result
from companion_harness.workspace import ProjectWorkspace


class ToolBodyHandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.ws = ProjectWorkspace(Path(self.tmp.name), 'u', 'p', 't')
        self.manager = SimpleNamespace(request_id='R', log=lambda *a, **k: None, tasks={})
        self.task('A', 'research')
        self.task('B', 'practice', depends_on=['A'])
        self.task('C', 'learning')
        self.ctx = RequestContext(self.ws, '完成任务', {}, self.manager)
        self.note = self.ws.notes.save('电路', 'BODY-V1 电流与电压')
        self.call = {'name':'read_note','id':'read-A','args':{'note_id':self.note.note_id}}
        self.payload = query_result('notes', '指定笔记', 1, **self.ws.read_note(self.note.note_id))

    def task(self, identifier, agent, **changes):
        self.manager.tasks[identifier] = dict(task_id=identifier, agent=agent, request_id='R',
            status='success', result={}, **changes)

    def add(self, call=None, payload=None, producer='A'):
        self.ctx.tool_result(call or self.call, payload or self.payload, 'success', producer)

    def assembled(self, actor='practice', task='B', messages=None):
        return str(self.ctx.assemble(messages or [HumanMessage('请根据交接继续')], actor=actor,
                                     task_id=task, step=1))

    def reasons(self):
        return {s['reason'] for s in self.ctx.manifests[-1]['omitted']}

    def test_dependency_body_does_not_need_keyword_overlap(self):
        self.add()
        self.assertIn('BODY-V1', self.assembled())
        selected = self.ctx.manifests[-1]['selected'][0]
        self.assertEqual(selected['origin']['resource_id'], self.note.note_id)
        self.assertEqual(selected['origin']['selection_reason'], 'dependency_body')
        receipts = self.ctx.reused_tool_bodies('B')
        self.assertEqual(receipts[0]['resource_id'], self.note.note_id)
        self.assertEqual(self.ctx.reused_tool_bodies('C'), [])
        self.assertIn('BODY-V1', self.assembled('supervisor', None))

    def test_unrelated_role_wrong_actor_and_unfinished_dependency_excluded(self):
        self.add()
        self.assertNotIn('BODY-V1', self.assembled('learning', 'C'))
        self.assertIn('no_task_dependency', self.reasons())
        self.assertNotIn('BODY-V1', self.assembled('learning', 'B'))
        self.assertIn('recipient_role_mismatch', self.reasons())
        self.manager.tasks['A']['status'] = 'running'
        self.assertNotIn('BODY-V1', self.assembled())
        self.assertIn('dependency_not_ready', self.reasons())

    def test_legacy_dependency_and_request_boundary(self):
        self.manager.tasks['B'].pop('depends_on')
        self.manager.tasks['B']['after_task_id'] = 'A'
        self.add(); self.assertIn('BODY-V1', self.assembled())
        self.manager.tasks['A']['request_id'] = 'OLD-R'
        self.assertNotIn('BODY-V1', self.assembled())
        self.assertNotIn('BODY-V1', self.assembled('supervisor', None))

    def test_supervisor_catalog_shows_only_current_authorized_read_references(self):
        from dataclasses import replace
        self.add()
        source = self.ctx.assembler.sources[-1]
        catalog = self.ctx.available_dependencies()
        self.assertEqual(catalog, [{'task_id': 'A', 'agent': 'research', 'sources': [
            {'tool': 'read_note', 'tool_call_id': 'read-A', 'resource_type': 'note',
             'resource_id': self.note.note_id, 'version': self.payload['version'], 'truncated': False}]}])
        self.assertNotIn('BODY-V1', str(catalog))
        for changes in ({'request_id': 'other'}, {'status': 'failed'}, {'status': 'running'}, {'explicit_cancel': True}):
            before = self.manager.tasks['A'].copy()
            self.manager.tasks['A'].update(changes)
            self.assertEqual(self.ctx.available_dependencies(), [])
            self.manager.tasks['A'] = before
        self.ctx.assembler.sources[-1] = replace(source, scope={**source.scope, 'project_id': 'foreign'})
        self.assertEqual(self.ctx.available_dependencies(), [])
        self.ctx.assembler.sources[-1] = source
        self.note.path.write_text('新版', encoding='utf-8')
        self.assertEqual(self.ctx.available_dependencies(), [])

    def test_tool_message_and_repeated_candidate_dedup(self):
        self.add(); self.add()
        self.assertEqual(self.assembled().count('BODY-V1'), 1)
        messages = [HumanMessage('继续'), AIMessage('', tool_calls=[self.call]),
                    ToolMessage(json.dumps(self.payload, ensure_ascii=False), tool_call_id='read-A')]
        self.assertEqual(self.assembled('research', 'A', messages).count('BODY-V1'), 1)
        self.assertFalse(any(s['kind']=='tool_evidence' for s in self.ctx.manifests[-1]['selected']))
        self.assertTrue(self.ctx.manifests[-1]['tool_sources'])

    def test_changed_deleted_note_and_latest_body(self):
        self.add()
        self.note.path.write_text('# 电路\nBODY-V2 新正文', encoding='utf-8')
        self.assertNotIn('BODY-V1', self.assembled())
        self.assertIn('source_version_changed', self.reasons())
        self.assertEqual(self.ctx.reused_tool_bodies('B'), [])
        new = query_result('notes', '指定笔记', 1, **self.ws.read_note(self.note.note_id))
        self.add(payload=new)
        text = self.assembled()
        self.assertIn('BODY-V2', text); self.assertNotIn('BODY-V1', text)
        self.note.path.unlink()
        self.assertNotIn('BODY-V2', self.assembled())
        self.assertIn('source_unavailable', self.reasons())

    def test_searches_empty_failure_and_writes_do_not_enter_body_pool(self):
        for name, args, payload, status in [
            ('record_search', {}, {'query_status':'found','candidates':[{'id':'Q1'}]}, 'success'),
            ('search_notes', {}, {'query_status':'found','notes':[{'id':'N1'}]}, 'success'),
            ('read_note', {'note_id':'missing'}, {'query_status':'empty'}, 'success'),
            ('read_note', {'note_id':'bad'}, {'error':{'message':'failed'}}, 'error'),
            ('write_note', {'action':'create'}, {'saved':True}, 'success'),
            ('knowledge_search', {}, {'query_status':'failed'}, 'error')]:
            self.ctx.tool_result({'name':name,'args':args,'id':name}, payload, status, 'A')
        self.assertFalse(any(s.kind=='tool_evidence' for s in self.ctx.assembler.sources))

    def test_web_body_keeps_query_and_request_time_without_fetching_again(self):
        call = {'name':'web_search','id':'web-A','args':{'query':'电流方向'}}
        payload = query_result('web', '本次搜索', 1, query='电流方向',
                               sources=[{'url':'https://example.org/lesson','text':'WEB-BODY'}])
        self.add(call, payload)
        self.assertIn('WEB-BODY', self.assembled())
        source = self.ctx.manifests[-1]['selected'][0]
        self.assertTrue(source['loaded_at'])
        self.assertEqual(source['origin']['freshness'], 'request_snapshot')
        self.assertNotIn('WEB-BODY', self.assembled('learning', 'C'))
        newer = {**payload, 'sources':[{'url':'https://example.org/lesson','text':'WEB-NEW'}]}
        self.add(call, newer)
        text = self.assembled()
        self.assertIn('WEB-NEW', text); self.assertNotIn('WEB-BODY', text)

    def test_practice_details_include_attempts_in_version_check(self):
        from agent_core.context import TurnContext
        turn = TurnContext('u', 't', 'origin', '请出题')
        self.ws.conversation.add_user('t', '请出题', message_id='origin')
        created = self.ws.workflow.create(turn, '电路', 'QUESTION-BODY', '答案', '依据', 'create', mode='standalone')
        archive_id = created['archive_id']
        call = {'name':'practice_records', 'id':'read-practice', 'args':{'action':'read','archive_id':archive_id}}
        payload = query_result('practice_records', '原题详情', 1, **self.ws.workflow.read(archive_id))
        self.add(call,payload)
        self.assertIn('QUESTION-BODY', self.assembled())
        self.ws.conversation.add_user('t', '我的答案', message_id='answer')
        answer = TurnContext('u','t','answer','我的答案')
        self.ws.workflow.assess(answer, archive_id, 'FEEDBACK-NEW', 'partial', 1, 'assess')
        self.assertNotIn('QUESTION-BODY', self.assembled())
        self.assertIn('source_version_changed', self.reasons())
        payload = query_result('practice_records', '原题详情', 1, **self.ws.workflow.read(archive_id))
        self.add(call,payload)
        self.assertIn('FEEDBACK-NEW', self.assembled())

    def test_pdf_ranges_preserved_and_reparse_invalidates_old_sections(self):
        doc = self.ws.documents.register('fixture.pdf', b'%PDF-fixture')
        identifier = doc['document_id']
        path = self.ws.documents._folder(identifier) / 'document.json'
        path.write_text(json.dumps({'version':'v1', 'sections':[
            {'section_id':'s1','markdown':'SECTION-ONE'}, {'section_id':'s2','markdown':'SECTION-TWO'}]}), encoding='utf-8')
        for start, text in enumerate(('SECTION-ONE','SECTION-TWO')):
            call = {'name':'document_read_sections','id':str(start),'args':{'document_id':identifier,'start':start}}
            payload = query_result('attachments','本批正文',1,document_id=identifier,version='v1',
                sections=[{'section_id':'s'+str(start+1),'markdown':text}],next_start=1 if start==0 else None)
            self.add(call,payload)
        text = self.assembled()
        self.assertIn('SECTION-ONE', text); self.assertIn('SECTION-TWO', text)
        self.assertTrue(self.ctx.manifests[-1]['selected'][0]['truncated'])
        path.write_text(json.dumps({'version':'v2','sections':[]}), encoding='utf-8')
        self.assertNotIn('SECTION-ONE', self.assembled())
        self.assertIn('source_version_changed', self.reasons())

    def test_image_and_attachment_file_replacement_invalidates_body(self):
        from hashlib import sha256
        for name in ('inspect_image', 'read_attachment', 'document_read'):
            with self.subTest(tool=name):
                filename = name + '.txt'
                path = self.ws.assets / filename; path.write_bytes(b'original')
                call = {'name':name,'id':name,'args':{'filename':filename,'question':'解释图片'}}
                payload = query_result('images' if name=='inspect_image' else 'attachments', '本地文件', 1,
                    filename=filename, source_version=sha256(b'original').hexdigest(),
                    **({'answer':'IMAGE-BODY'} if name=='inspect_image' else {'content':'FILE-BODY'}))
                self.add(call,payload)
                self.assertIn('IMAGE-BODY' if name=='inspect_image' else 'FILE-BODY', self.assembled())
                path.write_bytes(b'updated')
                text = self.assembled()
                self.assertNotIn('IMAGE-BODY', text); self.assertNotIn('FILE-BODY', text)
                self.assertIn('source_version_changed', self.reasons())

    def test_same_file_body_from_two_tools_is_shared_once(self):
        from hashlib import sha256
        path = self.ws.assets/'same.txt'; path.write_bytes(b'hello')
        for name in ('read_attachment','document_read'):
            self.add({'name':name,'id':name,'args':{'filename':'same.txt'}},
                query_result('attachments', name, 1, filename='same.txt', content='SAME-FILE-BODY',
                             source_version=sha256(b'hello').hexdigest()))
        self.assertEqual(self.assembled().count('SAME-FILE-BODY'),1)
        self.assertIn('duplicate_body',self.reasons())


class ModelBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_worker_middleware_delivers_only_to_dependent_worker(self):
        import asyncio
        from langchain_core.outputs import ChatResult, ChatGeneration
        from learning_eval.context_probe import ProbeModel
        from agent_core.coordination import TaskManager
        from agent_core.agents import make_runner

        class Model(ProbeModel):
            note_id: str = ''
            async def _agenerate(self, messages, **kwargs):
                tools = {t['function']['name'] for t in kwargs.get('tools', [])}
                self.calls.append({'tools':sorted(tools),'text':str(messages)})
                if 'read_note' in tools and not any(isinstance(m, ToolMessage) for m in messages):
                    reply = AIMessage('', tool_calls=[{'name':'read_note','id':'read-body','args':{'note_id':self.note_id}}])
                else:
                    reply = AIMessage('', tool_calls=[{'name':'submit_task_result','id':'submit',
                        'args':{'summary':'本项工作已完成。','completion':'completed','gaps':[]}}])
                reply.usage_metadata = {'input_tokens':10,'output_tokens':2,'total_tokens':12}
                return ChatResult(generations=[ChatGeneration(message=reply)])

        with TemporaryDirectory() as folder:
            ws = ProjectWorkspace(Path(folder),'u','p','t')
            note = ws.notes.save('光学', 'BOUNDARY-BODY 光学资料')
            model = Model(note_id=note.note_id)
            manager = TaskManager(Path(folder)/'request')
            manager.context = RequestContext(ws,'处理学习需求',{},manager)
            manager.runner = make_runner(model,ws,manager)
            try:
                parent = manager.start('research','读取指定笔记','read',tool_scope=[{'name':'read_note'}])['task_id']
                child = manager.start('practice','按前置资料构思一道题，口头交付','consume',depends_on=[parent],tool_scope=[])['task_id']
                other = manager.start('learning','独立说明学习计划','independent',tool_scope=[])['task_id']
                await asyncio.wait_for(asyncio.gather(*manager.handles.values()),40)
                self.assertEqual(manager.tasks[child]['status'],'success',manager.tasks[child])
                self.assertEqual(manager.tasks[other]['status'],'success',manager.tasks[other])
                check = manager.tasks[child]['result']['source_checks']['notes']
                self.assertEqual(check['status'],'reused')
                self.assertEqual(check['reused_sources'][0]['resource_id'],note.note_id)
                self.assertEqual(manager.tasks[other]['result']['source_checks']['notes']['status'],'not_queried')
                child_calls = [c for c in model.calls if '按前置资料构思一道题' in c['text']]
                other_calls = [c for c in model.calls if '独立说明学习计划' in c['text']]
                self.assertTrue(child_calls); self.assertTrue(other_calls)
                self.assertTrue(all('BOUNDARY-BODY' in c['text'] for c in child_calls))
                self.assertTrue(all('BOUNDARY-BODY' not in c['text'] for c in other_calls))
            finally:
                await manager.close()

    async def test_completed_reads_link_from_wait_catalog_to_next_dispatch(self):
        from agent_core.agents import make_runner
        from agent_core.coordination import manager_tools, TaskManager
        from langchain_core.outputs import ChatResult, ChatGeneration
        from learning_eval.context_probe import ProbeModel

        class Model(ProbeModel):
            read_tool: str
            read_args: dict

            async def _agenerate(self, messages, **kwargs):
                tools = {t['function']['name'] for t in kwargs.get('tools', [])}
                self.calls.append({'text': str(messages)})
                if self.read_tool in tools and not any(isinstance(m, ToolMessage) for m in messages):
                    call = {'name': self.read_tool, 'args': self.read_args, 'id': 'source-read'}
                else:
                    call = {'name': 'submit_task_result', 'id': 'submit',
                            'args': {'summary': '本项工作已完成。', 'completion': 'completed', 'gaps': []}}
                response = AIMessage('', tool_calls=[call], usage_metadata={
                    'input_tokens': 10, 'output_tokens': 2, 'total_tokens': 12})
                return ChatResult(generations=[ChatGeneration(message=response)])

        for source_kind, consumer, title, marker in [
                ('asset', 'learning', '合奏排练.csv', 'FLUTE-BAR-72'),
                ('note', 'practice', '珊瑚调查', 'CORAL-SITE-39')]:
            with self.subTest(kind=source_kind), TemporaryDirectory() as folder:
                ws = ProjectWorkspace(Path(folder), 'u', 'p', 't')
                if source_kind == 'asset':
                    (ws.assets / title).write_text(marker, encoding='utf-8')
                    tool, source_id, args = 'read_attachment', title, {'filename': title}
                else:
                    note = ws.notes.save(title, marker)
                    tool, source_id, args = 'read_note', note.note_id, {'note_id': note.note_id}
                model = Model(read_tool=tool, read_args=args)
                manager = TaskManager(Path(folder) / 'request')
                manager.context = RequestContext(ws, title, {}, manager)
                manager.runner = make_runner(model, ws, manager)
                tools = {item.name: item for item in manager_tools(manager)}
                start = tools['start_task']
                self.assertIn('available_dependencies', start.tool_call_schema['properties']['depends_on']['description'])
                try:
                    submitted = await start.ainvoke({'agent': 'research', 'key': 'read', 'task': '读取指定资料',
                        'expected_output': '返回指定资料的原文和来源', 'tool_scope': [{'name': tool, 'actions': []}]})
                    completed = await manager.wait()
                    available, = completed['available_dependencies']
                    self.assertEqual(available['task_id'], submitted['task_id'])
                    self.assertEqual(available['sources'][0]['resource_id'], source_id)
                    self.assertNotIn(marker, str(available))
                    args = {'agent': consumer, 'expected_output': '给出口头说明', 'tool_scope': []}
                    child = await start.ainvoke({**args, 'key': 'use', 'task': '据已查原文准备介绍',
                                                'depends_on': [available['task_id']]})
                    separate = await start.ainvoke({**args, 'key': 'separate', 'task': '独立说明名称 ' + source_id})
                    await manager.handles[child['task_id']]
                    await manager.handles[separate['task_id']]
                    linked = [c['text'] for c in model.calls if '据已查原文准备介绍' in c['text']]
                    independent = [c['text'] for c in model.calls if '独立说明名称' in c['text']]
                    self.assertTrue(linked and independent)
                    self.assertTrue(all(marker in messages for messages in linked))
                    self.assertTrue(all(marker not in messages for messages in independent))
                    self.assertEqual(manager.tasks[separate['task_id']]['depends_on'], [])
                    receipts = manager.context.reused_tool_bodies(child['task_id'])
                    self.assertEqual([r['resource_id'] for r in receipts], [source_id])
                    self.assertEqual(manager.context.reused_tool_bodies(separate['task_id']), [])
                finally:
                    await manager.close()

    async def test_attachment_missing_result_is_scoped_and_names_the_checked_file(self):
        from agent_core.tools import build_tools
        from agent_core.evidence import query_observation
        from companion_harness.document_errors import DocumentError
        with TemporaryDirectory() as folder:
            ws = ProjectWorkspace(Path(folder), 'u', 'p', 't')
            imported = ws.import_attachment('音乐会清单.txt', b'FIRST-BAR')
            other = ProjectWorkspace(Path(folder), 'u', 'other-project', 'other-thread')
            other.import_attachment('缺席证明.txt', b'PRIVATE')
            tools = {t.name: t for group in build_tools(ws).values() for t in group}
            read = tools['read_attachment']
            args = {'filename': '缺席证明.txt'}
            missing = await read.ainvoke(args)
            self.assertEqual((missing['query_status'], missing['count'], missing['filename']),
                             ('empty', 0, args['filename']))
            observed = query_observation('read_attachment', args, missing)
            self.assertEqual((observed['scope'], observed['filename']), (missing['scope'], args['filename']))
            self.assertNotIn('content', missing)
            present = await read.ainvoke({'filename': '音乐会清单.txt'})
            self.assertEqual((present['filename'], present['content']), (imported['filename'], 'FIRST-BAR'))
            repeated = ws.import_attachment('音乐会清单.txt', b'SECOND-BAR')
            with self.assertRaises(DocumentError) as ambiguous:
                await read.ainvoke({'filename': '音乐会清单.txt'})
            self.assertEqual(set(ambiguous.exception.details['candidates']), {imported['filename'], repeated['filename']})
            (ws.assets / imported['filename']).unlink()
            with self.assertRaises(DocumentError) as damaged:
                await read.ainvoke({'filename': imported['filename']})
            self.assertEqual(damaged.exception.code, 'source_unavailable')
            with self.assertRaises(DocumentError) as invalid:
                await read.ainvoke({'filename': str(Path(folder).resolve() / 'test.txt')})
            self.assertEqual(invalid.exception.code, 'invalid_reference')
            (ws.assets / 'broken.meta.json').write_text('{', encoding='utf-8')
            with self.assertRaises(DocumentError) as broken_catalog:
                await read.ainvoke(args)
            self.assertEqual(broken_catalog.exception.code, 'source_unavailable')

    async def test_actual_asset_and_vision_tools_stamp_bytes_used(self):
        from hashlib import sha256
        from agent_core.tools import build_tools
        from companion_harness.tools import build_extra_tools
        with TemporaryDirectory() as folder:
            ws = ProjectWorkspace(Path(folder),'u','p','t')
            path = ws.assets/'sample.txt'; path.write_bytes(b'hello')
            picture = ws.assets/'image.png'; picture.write_bytes(b'original-image')
            class Vision:
                async def ainvoke(self, messages):
                    picture.write_bytes(b'changed-during-model-call')
                    return AIMessage('图中解释')
            tools = {t.name:t for group in build_tools(ws,vision_model=Vision()).values() for t in group}
            tools.update({t.name:t for group in build_extra_tools(ws).values() for t in group})
            for name in ('read_attachment','document_read'):
                result = await tools[name].ainvoke({'filename':'sample.txt'})
                self.assertEqual(result['source_version'],sha256(b'hello').hexdigest())
            result = await tools['inspect_image'].ainvoke({'filename':'image.png','question':'解释'})
            self.assertEqual(result['source_version'],sha256(b'original-image').hexdigest())
            from agent_core.evidence import body_reference, current_body_version
            ref = body_reference({'name':'inspect_image','args':{'filename':'image.png'}},result)
            self.assertNotEqual(current_body_version(ws,ref),ref['source_version'])


if __name__ == '__main__': unittest.main()
