"""中文日志翻译与真实网页恢复；使用事件夹具，不调用模型。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

ROOT = Path(__file__).resolve().parents[2]


class TraceTranslationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def translate(self, records):
        page = self.browser.new_page()
        try:
            page.add_script_tag(path=str(ROOT/'web'/'trace-view.js'))
            return page.evaluate('(records) => TraceView.translate(records)', records)
        finally:
            page.close()

    def test_observed_order_and_plain_chinese_without_nested_fields(self):
        records = [
            {'event':'request_context','scope':{'user_id':'private-id'}},
            {'event':'model_started','agent':'supervisor','step':1,'at':9},
            {'event':'task_started','agent':'research','task_id':'a','task':'查笔记','at':2},
            {'event':'tool_started','agent':'research','tool':'search_notes','arguments':{'query':'self'},'at':1},
            {'event':'tool_finished','agent':'research','tool':'search_notes','status':'success',
             'result_preview':'{"matches":[{"id":"note-a"}]}','at':3},
            {'event':'task_completed','agent':'research','status':'success','result':{'status':'completed'}},
            {'event':'request_finished','status':'completed'},
        ]
        rows = self.translate(records)
        self.assertEqual([row['index'] for row in rows], list(range(1, 7)))
        text = '\n'.join(row['text'] for row in rows)
        for word in ('主助手', '资料助手', 'self', '找到 1 篇笔记', '返回结果', '本轮处理完成'):
            self.assertIn(word, text)
        for field in ('task_id', 'private-id', 'matches', 'result_preview'):
            self.assertNotIn(field, text)

    def test_tool_return_is_not_assumed_business_success(self):
        rows = self.translate([
            {'event':'tool_finished','agent':'learning','tool':'write_note','status':'success',
             'result_preview':'{"saved":false,"error":"disk"}'},
            {'event':'dispatch_failed','tool':'deliver_stage','code':'stage_receipt_missing'},
            {'event':'request_finished','status':'incomplete','stop_reason':'dispatch_error'},
        ])
        self.assertTrue(all(row['tone'] in ('error', 'warning') for row in rows))
        self.assertNotIn('笔记已保存', '\n'.join(row['text'] for row in rows))
        self.assertIn('写入回执', rows[1]['text'])
        self.assertIn('未全部完成', rows[2]['text'])

    def test_tool_format_repair_is_readable_and_not_reported_as_saved(self):
        rows = self.translate([
            {'event': 'tool_call_repair_requested', 'reason': 'unparseable_arguments', 'attempt': 1},
            {'event': 'tool_call_repaired', 'attempt': 1},
            {'event': 'tool_call_repair_exhausted', 'reason': 'no_corrected_call'},
            {'event': 'request_finished', 'status': 'incomplete', 'stop_reason': 'tool_call_format_error'},
        ])
        self.assertIn('本批操作尚未执行', rows[0]['text'])
        self.assertIn('格式已修正', rows[1]['text'])
        self.assertIn('未能修正', rows[2]['text'])
        self.assertIn('工具调用格式', rows[3]['text'])
        self.assertEqual([r['tone'] for r in rows[:3]], ['warning', 'normal', 'error'])

    def test_context_manifest_is_readable_without_source_body(self):
        rows = self.translate([
            {'event': 'context_assembled', 'agent': 'practice', 'selected': [{'source_id': 'private-source'}]},
            {'event': 'context_capacity_exceeded', 'agent': 'supervisor'},
        ])
        self.assertIn('练习助手', rows[0]['text'])
        self.assertIn('1项', rows[0]['text'])
        self.assertNotIn('private-source', str(rows))
        self.assertEqual(rows[1]['tone'], 'error')

    def test_interleaved_tasks_and_unknown_events_are_kept(self):
        records = [
            {'event':'task_started','agent':'research','task_id':'a'},
            {'event':'task_started','agent':'practice','task_id':'b'},
            {'event':'task_completed','agent':'practice','task_id':'b','status':'failed'},
            {'event':'task_completed','agent':'research','task_id':'a','status':'success'},
            {'event':'future_event','output_preview':'{"very_long":"data"}'},
        ]
        rows = self.translate(records)
        self.assertEqual([row['index'] for row in rows], list(range(5)))
        self.assertIn('练习助手', rows[2]['text'])
        self.assertIn('资料助手', rows[3]['text'])
        self.assertNotIn('very_long', rows[4]['text'])

    def test_pdf_batch_progress_is_visible_and_cache_is_named(self):
        rows=self.translate([{'event':'document_parse_progress','completed_pages':20,'total_pages':412},
            {'event':'document_parse_progress','completed_pages':40,'total_pages':412,'cache_reused':True}])
        self.assertIn('20/412',rows[0]['text'])
        self.assertIn('40/412',rows[1]['text']);self.assertIn('复用缓存',rows[1]['text'])

    def test_visual_transcription_progress_is_distinguished_from_local_parse(self):
        rows=self.translate([{'event':'document_parse_progress','phase':'page_transcription',
            'completed_pages':2,'total_pages':14,'cache_reused':True}])
        self.assertIn('视觉转写',rows[0]['text'])
        self.assertIn('2/14',rows[0]['text'])
        self.assertIn('复用缓存',rows[0]['text'])

    def test_browser_live_raw_details_and_history_restore(self):
        from playwright.sync_api import expect
        from app_runtime import AppRuntime
        from session_repository import SessionRepository
        from settings_store import SettingsStore
        from web_server import WebService
        with TemporaryDirectory() as directory:
            root = Path(directory); finish = Event()
            records = [
                {'event':'model_started','agent':'supervisor','step':1},
                {'event':'task_started','agent':'research','task_id':'fixture-id'},
                {'event':'tool_started','agent':'research','tool':'search_notes','arguments':{'query':'<img src=x onerror=alert(1)>'}},
                {'event':'tool_finished','agent':'research','tool':'search_notes','status':'success','result_preview':'{"matches":[{}]}'},
                {'event':'task_completed','agent':'research','status':'success'},
            ]
            def runner(message, emit, **kwargs):
                for record in records: emit('trace', record)
                emit('chunk', {'text':'笔记已经找到，正在讲解。'})
                finish.wait(20)
                emit('trace', {'event':'request_finished','status':'completed'})
                return {'answer':'笔记已经找到，正在讲解。','status':'completed'}
            runtime = AppRuntime(SessionRepository(root/'sessions.sqlite','fixture'),
                                 runner=runner, settings=SettingsStore(root))
            service = WebService(runtime); service.start()
            page = self.browser.new_page(viewport={'width':1180,'height':850}); errors=[]
            page.on('pageerror', lambda error: errors.append(str(error)))
            try:
                page.goto(service.url)
                page.locator('#message-input').fill('查询笔记')
                page.locator('#send-button').click()
                details = page.locator('.answer-trace')
                expect(details.locator('summary').first).to_contain_text('中文')
                details.locator('summary').first.click()
                expect(details.locator('.trace-timeline')).to_contain_text('找到 1 篇笔记')
                self.assertEqual(details.locator('.trace-timeline img').count(), 0)
                expect(details.locator('.trace-raw')).not_to_have_attribute('open', '')
                details.locator('.trace-raw > summary').click()
                expect(details.locator('.trace-raw pre')).to_contain_text('fixture-id')
                finish.set(); self.assertTrue(runtime.wait_idle())
                expect(details.locator('.trace-timeline')).to_contain_text('本轮处理完成')
                expect(details.locator('.trace-raw')).to_have_attribute('open', '')
                page.reload()
                page.locator('.answer-trace > summary').click()
                expect(page.locator('.answer-trace .trace-timeline')).to_contain_text('找到 1 篇笔记')
                expect(page.locator('.answer-trace .trace-timeline')).to_contain_text('本轮处理完成')
                screenshot = ROOT/'learning_eval'/'reports'/'trace-translation-preview.png'
                screenshot.parent.mkdir(parents=True,exist_ok=True)
                page.screenshot(path=str(screenshot),full_page=True)
                self.assertEqual(errors, [])
            finally:
                finish.set(); runtime.wait_idle(); page.close(); service.stop()


if __name__ == '__main__': unittest.main()
