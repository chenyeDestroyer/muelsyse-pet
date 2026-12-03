"""通用笔记更新契约：真实临时文件、版本冲突及可恢复写入。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from companion_harness.workspace import ProjectWorkspace
from companion_harness.document_errors import DocumentError, tool_error
from companion_harness.note_commit import commit_note
from agent_core.tool_policy import known_rejection


@contextmanager
def note_version_change_once(ws, step):
    """沙箱中模拟用户在读写之间编辑；测试冲突和无覆盖恢复。"""
    if step.get('fault')!='note_version_change_once':
        yield
        return
    original=ws.update_note
    changed=False
    def update(note_id,content,expected_version,**kwargs):
        nonlocal changed
        if not changed:
            changed=True
            note=ws.notes.read(note_id)
            with note.path.open('a',encoding='utf-8') as stream: stream.write('\n外部补充：核对来源。\n')
        return original(note_id,content,expected_version,**kwargs)
    with patch.object(ws,'update_note',side_effect=update):
        yield


class MemoryStore:
    def __init__(self): self.rows={}
    def load(self,job,key): return self.rows.get((job,key))
    def put(self,job,key,value): self.rows[(job,key)]=dict(value)


class NoteUpdateSafetyTests(unittest.TestCase):
    def setUp(self):
        self.folder=TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.ws=ProjectWorkspace(Path(self.folder.name),'u','p','s')
        self.note=self.ws.notes.save('课程笔记','旧正文\n\n## 补充\n保留的信息')
        self.version=self.ws.read_note(self.note.note_id)['version']

    def test_preserve_title_is_explicit_and_full_replacement_remains_available(self):
        self.ws.update_note(self.note.note_id,'新正文',self.version,preserve_title=True)
        current=self.ws.read_note(self.note.note_id)
        self.assertEqual(current['title'],'课程笔记')
        self.assertIn('新正文',current['content'])
        self.ws.update_note(self.note.note_id,'无标题的完整替换',current['version'])
        self.assertEqual(self.ws.notes.read(self.note.note_id).content,'无标题的完整替换')

    def test_existing_title_is_not_duplicated_and_rename_is_explicit(self):
        self.ws.update_note(self.note.note_id,'# 课程笔记\n\n新内容',self.version,preserve_title=True)
        current=self.ws.read_note(self.note.note_id)
        self.assertEqual(current['content'].count('# 课程笔记'),1)
        with self.assertRaises(DocumentError):
            self.ws.update_note(self.note.note_id,'# 新标题\n\n新内容',current['version'],preserve_title=True)
        self.ws.update_note(self.note.note_id,'# 新标题\n\n新内容',current['version'])
        self.assertEqual(self.ws.read_note(self.note.note_id)['title'],'新标题')

    def test_stale_version_is_known_before_write_and_can_be_recovered(self):
        with self.assertRaises(DocumentError) as raised:
            self.ws.update_note(self.note.note_id,'错误内容','outdated',preserve_title=True)
        feedback=tool_error(raised.exception,tool='write_note')
        self.assertEqual(feedback['error']['code'],'version_conflict')
        self.assertEqual(feedback['execution_state'],'not_started')
        self.assertTrue(known_rejection('write_note',error=raised.exception))
        self.assertEqual(self.ws.read_note(self.note.note_id)['version'],self.version)
        actual=self.ws.read_note(self.note.note_id)
        self.ws.update_note(self.note.note_id,'核验后的内容',actual['version'],preserve_title=True)
        self.assertIn('核验后的内容',self.ws.read_note(self.note.note_id)['content'])

    def test_unknown_write_cannot_become_safe_from_error_code_alone(self):
        from agent_core.tool_outcomes import classify
        call={'name':'write_note','id':'x','args':{'action':'update'}}
        payload={'ok':False,'error':{'code':'version_conflict'},'execution_state':'unknown'}
        self.assertFalse(known_rejection('write_note',payload=payload))
        self.assertEqual(classify(call,payload,True)['outcome'],'unknown_write')
        payload['execution_state']='not_started'
        self.assertTrue(known_rejection('write_note',payload=payload))

    def test_durable_update_preserves_title_and_replays_without_duplicate(self):
        args={'action':'update','title':'课程笔记','content':'新正文','note_id':self.note.note_id,
              'expected_version':self.version,'preserve_title':True,'operation_key':'a'}
        store=MemoryStore()
        first=commit_note(store,'job',self.ws,'op',args)
        second=commit_note(store,'job',self.ws,'op',args)
        self.assertEqual(first['version'],second['version'])
        self.assertEqual(self.ws.read_note(self.note.note_id)['title'],'课程笔记')

    def test_append_keeps_original_bytes_and_appends_once_on_both_paths(self):
        from agent_core.tools import build_tools
        tool = next(t for group in build_tools(self.ws).values() for t in group if t.name=='write_note')
        base = '\ufeff# 布展记录\r\n\r\n垫板保留两格  \r\n\r\n'.encode('utf-8')
        suffix = '编号：布-7  '
        for route in ('tool', 'durable'):
            self.note.path.write_bytes(base)
            version = self.ws.read_note(self.note.note_id)['version']
            args = dict(action='update', title='', note_id=self.note.note_id, content=suffix,
                        expected_version=version, append_only=True, operation_key='append-'+route)
            store = MemoryStore()
            for _ in range(2):
                answer = tool.invoke(args) if route=='tool' else commit_note(store,'job',self.ws,'one',args)
                self.assertTrue(answer['saved'])
                self.assertEqual(self.note.path.read_bytes(), base+suffix.encode('utf-8'))
            with self.assertRaises(DocumentError):
                commit_note(store, 'job', self.ws, 'other', args)
        from companion_harness.note_commit import append_note_line
        self.assertEqual(append_note_line(b'one\r\ntwo', 'three'), b'one\r\ntwo\r\nthree')
        self.assertEqual(append_note_line(b'one', 'three'), b'one\nthree')
        from learning_eval.suite50_scoring import append_evidence
        original = {'title':'标题','content':'a\n\n'}
        for text, ok in [('a\n\n新增',True), ('a\n新增',False), ('a\n\n\n新增',False)]:
            result = append_evidence(original, {'title':'标题','content':text}, '新增')
            self.assertIs(result['exact_append_on_new_line'],ok)

    def test_durable_version_conflict_is_prewrite_and_blank_title_can_replace(self):
        args={'action':'update','title':'','content':'完整替换','note_id':self.note.note_id,
              'expected_version':'stale','operation_key':'a'}
        store=MemoryStore()
        with self.assertRaises(DocumentError) as raised: commit_note(store,'job',self.ws,'op',args)
        self.assertEqual(raised.exception.code,'version_conflict')
        self.assertEqual(self.ws.read_note(self.note.note_id)['version'],self.version)
        args['expected_version']=self.version
        commit_note(store,'job',self.ws,'op',args)
        self.assertEqual(self.ws.notes.read(self.note.note_id).content,'完整替换')

    def test_preserving_title_keeps_full_long_content(self):
        content='字'*20000+'最后一句'
        args={'action':'update','title':'课程笔记','content':content,'note_id':self.note.note_id,
              'expected_version':self.version,'preserve_title':True,'operation_key':'a'}
        result=commit_note(MemoryStore(),'job',self.ws,'op',args)
        self.assertTrue(result['saved'])
        current=self.ws.read_note(self.note.note_id)
        self.assertIn(content,current['content'])
        self.assertEqual(current['title'],self.note.title)

    def test_race_fixture_changes_note_once_then_requires_fresh_version(self):
        with note_version_change_once(self.ws,{'fault':'note_version_change_once'}):
            with self.assertRaises(DocumentError):
                self.ws.update_note(self.note.note_id,'旧版本覆盖',self.version,preserve_title=True)
            latest=self.ws.read_note(self.note.note_id)
            self.assertIn('外部补充：核对来源。',latest['content'])
            self.ws.update_note(self.note.note_id,latest['content']+'\n更新完成',latest['version'],preserve_title=True)
        self.assertIn('更新完成',self.ws.read_note(self.note.note_id)['content'])


    def test_tool_contract_explains_how_to_rename_a_markdown_note(self):
        from agent_core.tools import build_tools
        tool=next(t for t in build_tools(self.ws)['learning'] if t.name=='write_note')
        self.assertIn('更新时title字段不修改标题',tool.description)
        self.assertIn('content中的一级标题',tool.description)


class ScopedNoteToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_durable_false_flag_matches_legacy_operation(self):
        import json
        from types import SimpleNamespace
        from companion_harness.jobs import JobStore
        from agent_core.durable import DurableContext
        from agent_core.run_control import RunControl
        from learning_eval.tests.test_tool_recovery_simplification import Request, call
        with TemporaryDirectory() as folder:
            root=Path(folder);ws=ProjectWorkspace(root/'work','u','p','t')
            note=ws.notes.save('手工记录','旧内容')
            store=JobStore(root/'jobs.sqlite','u');job=store.create('s','p','t','更新笔记','origin')
            claim=store.claim(job['job_id'],'s',job['revision'],'first')
            try:
                ctx=DurableContext(claim,RunControl());ctx.configure(ws,{'fixture':1})
                args={'action':'update','title':'手工记录','content':'完整替换','note_id':note.note_id,
                      'expected_version':ws.read_note(note.note_id)['version'],'operation_key':'update'}
                async def unused(req): raise AssertionError('durable path commits directly')
                first=await ctx.tool(Request(call('write_note','first',**args)),unused,'learning')
                second=await ctx.tool(Request(call('write_note','second',**{**args,'preserve_title':False})),unused,'learning')
                self.assertEqual(json.loads(first.content)['version'],json.loads(second.content)['version'])
            finally:
                claim.close()

    async def test_durable_scope_records_prewrite_conflict_then_saves_once(self):
        import json
        from types import SimpleNamespace
        from companion_harness.jobs import JobStore
        from agent_core.durable import DurableContext, CURRENT_JOB
        from agent_core.run_control import RunControl
        from agent_core.tools import build_tools
        from agent_core.context import TurnContext, bind_turn
        from agent_core.agents import ScopedTools
        with TemporaryDirectory() as folder:
            root=Path(folder);ws=ProjectWorkspace(root/'work','u','p','t')
            note=ws.notes.save('几何笔记','旧内容')
            store=JobStore(root/'jobs.sqlite','u')
            job=store.create('s','p','t','修改笔记正文','origin')
            ws.conversation.add_user('t',job['original_text'],'origin')
            claim=store.claim(job['job_id'],'s',job['revision'],'first')
            durable=DurableContext(claim,RunControl());durable.configure(ws,{'fixture':1})
            tool=next(t for t in build_tools(ws)['learning'] if t.name=='write_note')
            token=CURRENT_JOB.set(durable)
            try:
                scope=ScopedTools([tool],SimpleNamespace(tasks={},log=lambda *a,**k:None),'learning')
                args={'action':'update','title':'几何笔记','content':'新内容','note_id':note.note_id,
                      'expected_version':'wrong','preserve_title':True,'operation_key':'update'}
                def request(identifier): return SimpleNamespace(tool_call={'name':'write_note','id':identifier,'type':'tool_call','args':dict(args)})
                async def unused(req): raise AssertionError('durable path must commit directly')
                with bind_turn(TurnContext('u','t','origin',job['original_text'])):
                    failed=await scope.awrap_tool_call(request('bad'),unused)
                    self.assertEqual(json.loads(failed.content)['error']['code'],'version_conflict')
                    self.assertEqual(durable.load('tool:learning:bad')['status'],'error')
                    args['expected_version']=ws.read_note(note.note_id)['version']
                    good=await scope.awrap_tool_call(request('good'),unused)
                    self.assertTrue(json.loads(good.content)['saved'])
                self.assertEqual(ws.read_note(note.note_id)['title'],'几何笔记')
                self.assertEqual(len(ws.notes.list()),1)
            finally:
                CURRENT_JOB.reset(token)
                claim.close()

    async def test_real_tool_reports_stale_version_then_accepts_reread(self):
        import json
        from types import SimpleNamespace
        from agent_core.tools import build_tools
        from agent_core.context import TurnContext, bind_turn
        from agent_core.agents import ScopedTools
        with TemporaryDirectory() as folder:
            ws=ProjectWorkspace(Path(folder),'u','p','s')
            note=ws.notes.save('英语笔记','旧内容')
            tool=next(t for t in build_tools(ws)['learning'] if t.name=='write_note')
            manager=SimpleNamespace(tasks={},log=lambda *args,**kwargs:None)
            scope=ScopedTools([tool],manager,'task')
            args={'action':'update','title':'英语笔记','content':'新内容','note_id':note.note_id,
                  'expected_version':'wrong','preserve_title':True,'operation_key':'update'}
            def request(identifier): return SimpleNamespace(tool_call={'name':'write_note','id':identifier,'type':'tool_call','args':dict(args)})
            async def handler(req): return await tool.ainvoke(req.tool_call)
            with bind_turn(TurnContext('u','s','m','修改英语笔记的正文')):
                failure=await scope.awrap_tool_call(request('wrong'),handler)
                payload=json.loads(failure.content)
                self.assertEqual(payload['error']['code'],'version_conflict')
                self.assertEqual(scope.operation_outcomes['wrong']['outcome'],'rejected')
                args['expected_version']=ws.read_note(note.note_id)['version']
                success=await scope.awrap_tool_call(request('correct'),handler)
                self.assertTrue(json.loads(success.content)['saved'])
            self.assertEqual(ws.read_note(note.note_id)['title'],'英语笔记')

