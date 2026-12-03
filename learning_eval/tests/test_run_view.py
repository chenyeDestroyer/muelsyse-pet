"""Run reader contracts: real scheduler, isolated files/HTTP/Chromium, fixed runner."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from companion_harness import run_view


def append(ws, name, records):
    path = ws.root / 'requests' / name / 'events.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf8') as stream:
        for row in records:
            stream.write(json.dumps({'request_id': name, **row}, ensure_ascii=False) + '\n')
    return path


def scope(ws):
    return {k: getattr(ws, k) for k in ('user_id', 'project_id', 'thread_id')}


async def scheduler_story(ws):
    from agent_core.coordination import TaskManager
    manager = TaskManager(ws.root / 'requests' / 'scheduler-story', concurrency=2)
    manager.request_id = 'scheduler-story'
    manager.log('request_entered', scope=scope(ws), question_preview='读取学习笔记，结合学习偏好出一道练习。')
    manager.log('execution_config', concurrency=2)
    gates = [asyncio.Event(), asyncio.Event()]
    async def runner(agent, text, task_id):
        manager.log('task_tool_scope', task_id=task_id, agent=agent, tools=[{'name': 'read_note'}] if agent == 'research' else [])
        manager.log('model_started', task_id=task_id, agent=agent, step=1)
        if agent == 'research':
            manager.log('tool_started', task_id=task_id, agent=agent, tool='read_note', arguments={'note_id': 'N-1'})
            await gates[0].wait()
            manager.log('tool_finished', task_id=task_id, agent=agent, tool='read_note', result={'content': '固定笔记正文'})
        elif agent == 'learning':
            await gates[1].wait()
        manager.log('model_finished', task_id=task_id, agent=agent, step=1,
                    usage={'total_tokens': 30, 'input_tokens': 20, 'output_tokens': 10})
        return {'status': 'completed', 'summary': '固定交付：' + text.split('\n')[0], 'receipts': []}
    manager.runner = runner
    a = manager.start('research', '查询笔记', 'notes')['task_id']
    b = manager.start('learning', '读取学习偏好', 'preferences')['task_id']
    c = manager.start('practice', '依据交接出题', 'exercise', depends_on=[a, b])['task_id']
    extra = manager.start('research', '独立核对资料目录', 'independent')['task_id']
    await asyncio.sleep(0)
    waiting = asyncio.create_task(manager.wait())
    await asyncio.sleep(0)
    gates[0].set()
    await waiting
    gates[1].set()
    await asyncio.gather(*manager.handles.values())
    await manager.wait()
    manager.log('reply_saved', answer_preview='资料和偏好已核对，练习已生成。', status='completed')
    manager.log('request_finished', status='completed', elapsed=.2)
    manager.log('request_usage', usage={'total_tokens': 120, 'calls': 4, 'complete': True})
    await manager.close()
    return a, b, c, extra


class ReaderTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.ws = SimpleNamespace(root=Path(temp.name), user_id='u', project_id='p', thread_id='t')

    def test_scope_and_invalid_paths(self):
        append(self.ws, 'mine', [{'event': 'request_context', 'scope': scope(self.ws)}])
        append(self.ws, 'other', [{'event': 'request_context', 'scope': {**scope(self.ws), 'thread_id': 'other'}}])
        append(self.ws, 'foreign', [{'event': 'request_context', 'scope': {**scope(self.ws), 'user_id': 'other'}}])
        append(self.ws, 'legacy', [{'event': 'model_started'}])
        self.assertEqual([r['request_id'] for r in run_view.requests(self.ws)['requests']], ['mine'])
        for name in ('../mine', 'other', 'foreign', 'legacy'):
            with self.assertRaises(ValueError): run_view.events(self.ws, name)
        with self.assertRaises(ValueError): run_view.events(self.ws, 'mine', 3)

    def test_pagination_partial_line_and_append(self):
        path = append(self.ws, 'long', [{'event': 'request_context', 'scope': scope(self.ws)}] +
                      [{'event': 'tick', 'at': 500-i, 'order': i} for i in range(450)])
        output = []; cursor = 0
        while True:
            page = run_view.events(self.ws, 'long', cursor); output += page['events']; cursor = page['cursor']
            if not page['has_more']: break
        self.assertEqual(len(output), 451)
        self.assertEqual([e['record']['order'] for e in output[1:]], list(range(450)))
        self.assertEqual(len({e['id'] for e in output}), 451)
        with path.open('ab') as f: f.write(b'{"request_id":"long","event":"tick"')
        page = run_view.events(self.ws, 'long', cursor)
        self.assertTrue(page['pending_line']); self.assertEqual(page['cursor'], cursor)
        with path.open('ab') as f: f.write(b'}\n')
        self.assertEqual(len(run_view.events(self.ws, 'long', cursor)['events']), 1)
        with path.open('ab') as f: f.write(b'invalid\n')
        self.assertEqual(run_view.events(self.ws, 'long', cursor)['skipped'], 1)

    def test_real_scheduler_exposes_wait_slot_handoff_and_receipt(self):
        a, b, c, extra = asyncio.run(scheduler_story(self.ws))
        events = [e['record'] for e in run_view.events(self.ws, 'scheduler-story')['events']]
        pos = lambda kind, task: next(i for i, e in enumerate(events) if e['event']==kind and e.get('task_id')==task)
        self.assertLess(pos('task_running', a), pos('task_completed', b))
        self.assertLess(pos('task_running', b), pos('task_completed', a))
        self.assertLess(pos('task_completed', a), pos('task_running', c))
        self.assertLess(pos('task_completed', b), pos('task_running', c))
        self.assertLess(pos('task_handoff_bound', c), pos('model_started', c))
        self.assertTrue(next(e for e in events if e['event']=='task_slot_requested' and e['task_id']==extra)['waiting'])
        self.assertTrue(any(e['event']=='supervisor_waiting' for e in events))
        self.assertTrue(any(c in e.get('task_ids', []) for e in events if e['event']=='task_results_received'))


class BrowserTests(unittest.TestCase):
    def test_live_page_filters_refresh_and_mobile(self):
        from playwright.sync_api import sync_playwright, expect
        from learning_eval.tests.test_fastapi_web import FastAPIWebTests
        fixture = FastAPIWebTests(); fixture.setUp(); self.addCleanup(fixture.doCleanups)
        fixture.service.assets_dir = Path(__file__).resolve().parents[2] / 'web'
        fixture.service.desktop_mode = True
        ws = fixture.runtime.harness.workspace(fixture.session)
        a, b, c, extra = asyncio.run(scheduler_story(ws))
        fixture.service.start(); fixture.started = True
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(extra_http_headers={'X-Pet-Desktop': fixture.service._cookie}, viewport={'width': 1440, 'height': 1000})
            errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
            page.goto(fixture.service.url + 'harness.html?embedded=1&session=' + fixture.session)
            expect(page.locator('.run-task')).to_have_count(4)
            expect(page.locator('.run-meta').first).to_contain_text('完成')
            expect(page.locator('.run-timeline')).to_contain_text('前置成果已装入子任务说明')
            before = page.locator('.run-event').count()
            first=page.locator('.run-event').first;first.locator('summary').first.click()
            expect(first).to_have_attribute('open','')
            page.evaluate('window.stableRow=document.querySelector(".run-event")')
            append(ws, 'scheduler-story', [{'event': 'test_append', 'at': 1900000000}])
            page.locator('#refresh').click()
            expect(page.locator('.run-event')).to_have_count(before+1)
            self.assertTrue(page.evaluate('stableRow.isConnected && stableRow.open'))
            page.get_by_role('button',name='上下文装配 · 未记录',exact=True).click()
            expect(page.locator('.run-event:visible')).to_have_count(0)
            page.get_by_role('button',name='全部阶段',exact=True).click()
            page.get_by_label('按任务筛选').select_option(c)
            self.assertTrue(page.locator('.run-event:visible').count()>0)
            page.get_by_label('按任务筛选').select_option('')
            page.screenshot(path=str(Path(__file__).resolve().parents[1]/'reports'/'run-view-desktop.png'),full_page=True)
            page.set_viewport_size({'width':430,'height':900})
            self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'))
            page.screenshot(path=str(Path(__file__).resolve().parents[1]/'reports'/'run-view-mobile.png'),full_page=True)
            append(ws,'older-request',[{'event':'request_context','scope':scope(ws),'at':1}] +
                   [{'event':'tool_started','tool':'read_note','at':i+2} for i in range(220)])
            page.locator('#refresh').click()
            expect(page.locator('.run-picker option')).to_have_count(2)
            page.get_by_label('选择本次会话的请求').select_option('older-request')
            expect(page.locator('.run-event')).to_have_count(200)
            page.get_by_role('button',name='加载后续事件',exact=True).click()
            expect(page.locator('.run-event')).to_have_count(221)
            page.get_by_label('选择本次会话的请求').select_option('scheduler-story')
            expect(page.locator('.run-task')).to_have_count(4)
            self.assertEqual(errors,[])
            browser.close()


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_formal_pipeline_records_original_assembly_reply_and_usage(self):
        from companion_harness.workspace import ProjectWorkspace
        from companion_harness.request_pipeline import run_turn
        from learning_eval.tests.test_core_ablation import ScriptModel
        from langchain_core.messages import AIMessage
        from agent_core.usage import UsageCallback
        with TemporaryDirectory() as folder:
            ws=ProjectWorkspace(folder,'u','p','t')
            model=ScriptModel(responses=[AIMessage(content='可以先观察现象，再用实验检验。',
                usage_metadata={'input_tokens':12,'output_tokens':8,'total_tokens':20})],callbacks=[UsageCallback()])
            result=await run_turn(ws,'解释实验观察的方法',model,{'name':'测试'}, {'id':'fixture'},
                learn_memory=False,web=False,vision=False)
            request_id=result['request_id']
            events=[e['record'] for e in run_view.events(ws,request_id)['events']]
            kinds=[e['event'] for e in events]
            for kind in ('request_entered','user_message_saved','history_loaded','context_assembled',
                         'model_input_captured','reply_saved','request_finished','request_usage'):
                self.assertIn(kind,kinds)
            self.assertLess(kinds.index('context_assembled'),kinds.index('model_input_captured'))
            self.assertLess(kinds.index('reply_saved'),kinds.index('request_finished'))
            self.assertEqual(events[-1]['usage']['total_tokens'],20)
            self.assertEqual(run_view.requests(ws)['requests'][0]['question'],'解释实验观察的方法')


class NativeTests(unittest.TestCase):
    def test_left_rail_opens_run_reader_in_same_qt_window(self):
        import time
        from PySide6.QtWidgets import QApplication
        from ui.application_window import ApplicationHost,configure_web_rendering
        from learning_eval.tests.test_fastapi_web import FastAPIWebTests
        configure_web_rendering()
        app=QApplication.instance() or QApplication([])
        fixture=FastAPIWebTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        fixture.service.assets_dir=Path(__file__).resolve().parents[2]/'web'
        fixture.service.desktop_mode=True
        asyncio.run(scheduler_story(fixture.runtime.harness.workspace(fixture.session)))
        fixture.service.start();fixture.started=True
        host=ApplicationHost(fixture.service.url,fixture.service._cookie,keep_alive=False)
        def close():
            host.close()
            for window in host.windows:window.view.setPage(None);window.deleteLater()
            app.processEvents()
        self.addCleanup(close);host.open();host.primary.show()
        def js(code):
            values=[];host.primary.view.page().runJavaScript('JSON.stringify('+code+')',values.append)
            deadline=time.monotonic()+5
            while not values and time.monotonic()<deadline:app.processEvents();time.sleep(.01)
            self.assertTrue(values,'Qt callback timeout')
            return json.loads(values[0]) if values[0] else None
        def until(code):
            deadline=time.monotonic()+15
            while time.monotonic()<deadline:
                if js(code):return
                app.processEvents();time.sleep(.1)
            self.fail('Qt reader did not become ready: '+code)
        until("!!document.querySelector('.app-rail [data-page=trace]')")
        js("(document.querySelector('.app-rail [data-page=trace]').click(),true)")
        until("document.querySelector('#workbench-page iframe')?.contentDocument?.querySelectorAll('.run-task').length===4")
        self.assertEqual(len(host.windows),1)
        js("(() => {const d=document.querySelector('#workbench-page iframe').contentDocument;d.querySelector('.run-event summary').click();return true;})()")
        until("document.querySelector('#workbench-page iframe').contentDocument.querySelector('.run-event-body')!==null")
        js("(document.querySelector('#workbench-page iframe').contentWindow.scrollTo(0,500),true)")
        until("document.querySelector('#workbench-page iframe').contentWindow.scrollY>100")
        self.assertTrue(js("document.querySelector('#workbench-page iframe').contentDocument.querySelector('.run-event').open"))
        host.primary.grab().save(str(Path(__file__).resolve().parents[1]/'reports'/'run-view-native.png'))


if __name__ == '__main__':
    unittest.main()
