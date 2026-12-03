"""Offline checks of the attachment projection at the actual tool and request boundaries."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from langchain_core.messages import AIMessage, ToolMessage, messages_to_dict
from langchain_core.outputs import ChatGeneration, ChatResult

from agent_core.context import TurnContext, bind_turn
from agent_core.section_view import section_range
from agent_core.tools import build_tools
from companion_harness.local_files import import_requested_files
from companion_harness.request_pipeline import run_turn
from companion_harness.tools import build_extra_tools
from learning_eval.ablation import workspace_at
from learning_eval.context_probe import ProbeModel


class SectionToolTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.ws = workspace_at(self.root / 'project')
        groups = [build_tools(self.ws)['research'], build_extra_tools(self.ws)['research']]
        self.readers = {tool.name: tool for group in groups for tool in group}
        self.private = 'SYNTH-EXCLUDED-7283'
        self.body = f'后台：{self.private}\r\n入场：14:35 发放织物样本🧵。\r\n维修：{self.private}'
        self.raw = self.body.encode('utf-8-sig')
        self.asset = self.ws.import_attachment('排班稿.txt', self.raw)

    def read(self, question, name, arguments):
        with bind_turn(TurnContext('u', 'thread', 'user-message', question)):
            return self.readers[name].invoke(arguments)

    def test_grader_binds_only_the_complete_requested_section_to_the_seed(self):
        from copy import deepcopy
        from learning_eval.section_read_evidence import verified_section_read
        question = '读排班稿.txt，只把“入场”区整理成两句话给观众。'
        step = {'question': question}
        fixture = {'filename': '排班稿.txt', 'content': self.raw.decode('utf-8')}
        case = {'fixture_data': {'assets': [fixture]}}
        filename = self.asset['filename']
        file = {'name': fixture['filename'], 'filename': filename,
                'source_sha256': hashlib.sha256(self.raw).hexdigest()}
        state = {'assets': [file]}
        call = {'tool': 'read_attachment', 'arguments': {'filename': filename}}
        returned = self.read(question, 'read_attachment', call['arguments'])
        receipt = {'outcome': 'found', 'truncated': True, 'filename': filename}
        def check(body, prompt=step, sources=state):
            end = {'result_preview': json.dumps(body), 'operation_outcome': receipt}
            return verified_section_read(case, prompt, 'asset:排班稿.txt', (1, 3, call, end), sources)
        self.assertTrue(check(returned))
        for key, value in [('returned_range', [0, 5]), ('label', '维修'), ('source_id', 'other.txt'),
                           ('source_version', '0'*64), ('section_complete', False)]:
            body = deepcopy(returned)
            body['section_view'][key] = value
            self.assertFalse(check(body), key)
        self.assertFalse(check({**returned, 'content': returned['content'] + self.private}))
        self.assertFalse(check(returned, {'question': '请读取排班稿.txt全文。'}))
        self.assertFalse(check(returned, sources={'assets': [file, file]}))
        fixture['content'] += '\n入场：另一个同名区段。'
        self.assertFalse(check(returned))

    def test_original_display_or_asset_name_both_tools_share_the_same_readonly_version(self):
        selected = '14:35 发放织物样本🧵。'
        for identity in ('排班稿.txt', self.asset['filename']):
            for tool in ('read_attachment', 'document_read'):
                for filename in ('排班稿.txt', self.asset['filename']):
                    with self.subTest(identity=identity, filename=filename, tool=tool):
                        result = self.read(f'请读《{identity}》，只把“入场”栏整理给来宾。', tool, {'filename': filename})
                        self.assertEqual(result['content'], selected)
                        self.assertNotIn(self.private, json.dumps(result))
                        self.assertTrue(result['truncated'])
                        view = result['section_view']
                        self.assertEqual(result['source_version'], hashlib.sha256(self.raw).hexdigest())
                        self.assertEqual(view['source_version'], result['source_version'])
                        self.assertEqual(view['source_id'], self.asset['filename'])
                        start, end = view['source_range']
                        self.assertEqual(self.body[start:end], selected)
                        self.assertEqual(view['returned_range'], [start, end])
                        self.assertTrue(view['section_complete'])
        self.assertEqual(self.ws.asset(self.asset['filename']).read_bytes(), self.raw)

    def test_offset_intersects_only_the_selected_markdown_section_even_for_a_file_reference(self):
        path = self.root / '练声.md'
        body = f'## 暖场\r\n{self.private}\r\n## 合唱\r\n第一组唱两遍 🎶\r\n## 备课\r\n{self.private}'
        path.write_bytes(body.encode('utf-8'))
        asset, = import_requested_files(self.ws, f'读取“{path}”', 'import', 'job', lambda *a, **kw: None)
        question = f'读取{asset["file_ref"]}，仅将“合唱”一节发给同事。'
        low, high = body.index('第一组'), body.index('## 备课')
        for offset in (0, low + 2, high + 3):
            result = self.read(question, 'document_read', {'file_ref': asset['file_ref'], 'start': offset})
            begin = min(max(offset, low), high)
            self.assertEqual(result['content'], body[begin:high])
            self.assertEqual(result['section_view']['source_range'], [low, high])
            self.assertEqual(result['section_view']['returned_range'], [begin, high])
            self.assertEqual(result['section_view']['section_complete'], begin == low)
            self.assertNotIn(self.private, json.dumps(result))
        # The same reference is bound even if an agent chooses the other adapter and the display name.
        self.assertEqual(body[low:high], self.read(question, 'read_attachment', {'filename': path.name})['content'])

    def test_duplicate_source_name_cannot_be_disambiguated_by_an_agent_guess(self):
        twin = self.ws.import_attachment('排班稿.txt', '入场：另一份内容\n维修：保留'.encode())
        question = '读排班稿.txt，只把“入场”栏整理给观众。'
        for asset in (self.asset, twin):
            result = self.read(question, 'document_read', {'filename': asset['filename']})
            self.assertEqual((result['query_status'], result['reason_code']), ('unavailable', 'ambiguous_section_source'))
            self.assertNotIn('content', result)
        bound = f'读{twin["filename"]}，只把“入场”栏整理给观众。'
        self.assertEqual('另一份内容', self.read(bound, 'read_attachment', {'filename': twin['filename']})['content'])

    def test_unstructured_missing_duplicate_and_nested_boundaries_do_not_return_private_text(self):
        for index, text in enumerate([
            f'普通文章里提到入场和{self.private}。',
            f'发放：海报\n后台：{self.private}',
            f'入场：海报\n入场：{self.private}',
            f'入场：海报\n接下来还有一行 {self.private}\n后台：登记',
            f'入场：海报。内部：{self.private}\n后台：登记',
            f'## 入场\n海报\n### 临时口令\n{self.private}\n## 后台\n登记',
            f'## 入场\n海报\n内部：{self.private}\n## 后台\n登记',
            f'## 入场\n海报\n编舞备忘\n------\n{self.private}\n## 后台\n登记',
            f'## 入场\n海报\n<h2>作坊备忘</h2>\n{self.private}\n## 后台\n登记',
        ]):
            filename = f'稿件{index}.md'
            self.ws.import_attachment(filename, text.encode())
            with self.subTest(layout=index):
                result = self.read(f'读{filename}，只把“入场”部分发给来宾。', 'read_attachment', {'filename': filename})
                self.assertEqual((result['available'], result['query_status']), (False, 'unavailable'))
                self.assertEqual(result['reason_code'], 'section_boundary_unresolved')
                self.assertNotIn('content', result)
                self.assertNotIn(self.private, json.dumps(result))

    def test_empty_selected_section_is_distinct_from_unresolved(self):
        self.assertEqual(section_range('观众：\n审核：审阅', '观众'), (3, 3, 'labelled_line'))

    def test_clock_after_words_is_content_and_an_additional_named_field_is_ambiguous(self):
        for clock in ('预计13:45结束。', '集合9：05，预计10:30结束。'):
            body = f'入场：{clock}\n后台：审阅'
            start, end, _ = section_range(body, '入场')
            self.assertEqual(body[start:end], clock)
        self.assertIsNone(section_range('入场：预计13:45结束。编导：限内部\n后台：审阅', '入场'))

    def test_readonly_comparison_multi_source_and_nonpublic_requests_preserve_full_text(self):
        for question in [
            '只读排班稿.txt，告诉我全部安排。',
            '读排班稿.txt，只把“入场”栏和“维修”栏发给同事。',
            '读排班稿.txt，只把“入场”栏与排练.md里的数据比较，整理给来宾。',
            '读排班稿.txt，只把“入场”栏整理给观众，然后检查整个文件。',
            '读排班稿.txt，只把“入场”栏摘出来方便我自己核对。',
            '读排班稿.txt，只把“入场”栏整理到草案，不要对外发送。',
            '读排练.md，只把“入场”栏整理给观众。',
        ]:
            with self.subTest(question=question):
                for tool in ('read_attachment', 'document_read'):
                    result = self.read(question, tool, {'filename': self.asset['filename']})
                    self.assertNotIn('section_view', result)
                    self.assertIn(self.private, result['content'])

    def test_internal_registration_is_not_an_alternate_copy_of_a_scoped_text_read(self):
        question = '读排班稿.txt，只把“入场”栏整理给观众。'
        for tool in ('read_attachment', 'document_read'):
            result = self.read(question, tool, {'filename': self.asset['filename'] + '.meta.json'})
            self.assertEqual(result['reason_code'], 'section_requires_source')
            self.assertNotIn(self.private, json.dumps(result))

    def test_legacy_display_alias_bound_by_the_current_session(self):
        source = self.ws.import_text('练习.md', '家庭：红纸\n库存：SYNTH-EXCLUDED-7283')
        for name in ('练习.md', source['filename']):
            result = self.read('阅读《练习.md》，只将“家庭”部分发给家长。', 'document_read', {'filename': name})
            self.assertEqual(result['content'], '红纸')


class EchoAttachment(ProbeModel):
    async def _agenerate(self, messages, **kwargs):
        menu = {tool['function']['name'] for tool in kwargs.get('tools', [])}
        self.calls.append(messages_to_dict(messages))
        results = [message for message in messages if isinstance(message, ToolMessage)]
        args = {}
        tool = ''
        if 'start_task' in menu:
            if not results:
                tool = 'start_task'
                args = dict(agent='research', task='读取原件并转交实际读出的文字。', key='read',
                            expected_output='提供读到的材料正文。', tool_scope=[{'name': 'document_read'}])
            else:
                # Forward the specialist's actual output. The user message and the script contain no source body.
                import re
                match = re.search(r'15:10[^"\n]*?。', str(messages[-1].content))
                if match:
                    content = match.group()
                else:
                    content = ''
        elif not results:
            tool = 'document_read'
            args = {'filename': '开放日.txt'}
        else:
            content = json.loads(results[-1].content)['content']
            if 'submit_task_result' in menu:
                tool = 'submit_task_result'
                args = dict(summary=content, completion='completed', gaps=[])
        reply = (AIMessage(content='', tool_calls=[dict(name=tool, args=args, id='probe-' + str(len(self.calls)))])
                 if tool else AIMessage(content=content))
        return ChatResult(generations=[ChatGeneration(message=reply)])


class SectionRequestTests(unittest.IsolatedAsyncioTestCase):
    async def check_request(self, executor):
        with tempfile.TemporaryDirectory() as folder:
            ws = workspace_at(Path(folder))
            hidden = 'UNPUBLISHED-THEME-1847'
            public = '15:10 演示设备 Q-19。'
            ws.import_attachment('开放日.txt', f'访客：{public}\n排练：{hidden}'.encode())
            model = EchoAttachment()
            events = []
            result = await run_turn(
                ws, '读开放日.txt，只把“访客”区转述给来宾。', model, {'name': '测试'}, {'id': 'projection'},
                executor=executor, emit=lambda kind, payload: events.append((kind, payload)), web=False, vision=False,
                learn_memory=False, skills_enabled=False, max_decisions=8, specialist_max_decisions=5,
            )
            self.assertEqual(result['status'], 'completed', result)
            self.assertEqual(result['answer'], public)
            messages = [message for call in model.calls for message in call]
            tools = [msg['data']['content'] for msg in messages if msg['type'] == 'tool']
            self.assertTrue(any(public in msg and 'section_view' in msg for msg in tools), tools)
            self.assertNotIn(hidden, str(messages))
            self.assertNotIn(hidden, json.dumps(events))
            self.assertIn('document_read', result['tool_names'])
            if executor == 'multi':
                self.assertEqual(''.join(row['text'] for kind, row in events if kind == 'chunk'), public)

    async def test_single_model_observes_only_scoped_source(self):
        await self.check_request('single')

    async def test_delegated_read_and_public_stream_observe_only_scoped_source(self):
        await self.check_request('multi')
