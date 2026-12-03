"""本机 HTTP/SSE 与真实 Chromium；临时数据，不调用模型。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from app_runtime import AppRuntime
from session_repository import SessionRepository
from settings_store import SettingsStore
from web_server import WebService


class BrowserDeliveryTests(unittest.TestCase):
    def test_stream_refresh_finished_history_usage_and_no_duplicate(self):
        from playwright.sync_api import sync_playwright, expect
        with TemporaryDirectory() as folder:
            root = Path(folder); finish = Event()
            usage = {'input_tokens':20, 'output_tokens':7, 'total_tokens':27, 'calls':2,
                     'missing_calls':0, 'complete':True, 'details':[{'id':'a','label':'supervisor','status':'completed','usage':{'input_tokens':10,'output_tokens':5,'total_tokens':15}},
                     {'id':'b','label':'memory','status':'completed','usage':{'input_tokens':10,'output_tokens':2,'total_tokens':12}}]}
            stage = {'stage_id':'explanation','title':'实例属性讲解','status':'delivered','kind':'explanation'}
            def runner(message, emit, **kwargs):
                emit('chunk', {'text':'第一段讲解已经到达。'})
                emit('stage',stage)
                emit('usage',usage)
                finish.wait(20)
                emit('chunk',{'text':'\n\n笔记已保存。'})
                return {'answer':'第一段讲解已经到达。\n\n笔记已保存。','status':'completed','usage':usage,'stages':[stage]}
            repo = SessionRepository(root/'sessions.sqlite','fixture'); settings = SettingsStore(root)
            runtime = AppRuntime(repo,runner=runner,settings=settings)
            service = WebService(runtime); service.start()
            try:
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    try:
                        page = browser.new_page(viewport={'width':1280,'height':850}); errors=[]
                        page.on('pageerror',lambda error:errors.append(str(error)))
                        page.goto(service.url)
                        page.locator('#message-input').fill('讲解并保存')
                        page.locator('#send-button').click()
                        expect(page.locator('#messages')).to_contain_text('第一段讲解已经到达。')
                        self.assertTrue(runtime.busy)
                        expect(page.locator('.delivery-footer')).to_contain_text('27 tokens')
                        page.reload()
                        expect(page.locator('#messages')).to_contain_text('第一段讲解已经到达。')
                        expect(page.locator('.delivery-stages')).to_contain_text('已交付')
                        finish.set(); self.assertTrue(runtime.wait_idle())
                        expect(page.locator('.delivery-footer')).to_contain_text('本轮用量')
                        page.reload()
                        expect(page.locator('.assistant-message')).to_have_count(1)
                        expect(page.locator('.delivery-footer')).to_contain_text('27 tokens')
                        page.locator('.delivery-footer summary').click()
                        expect(page.locator('.delivery-footer')).to_contain_text('记忆提取')
                        out=Path(__file__).resolve().parents[1]/'reports'/'ui_preview';out.mkdir(parents=True,exist_ok=True)
                        page.screenshot(path=str(out/'delivery_usage.png'))
                        self.assertEqual(errors,[])
                        restored = SessionRepository(repo.path,'fixture').messages(runtime.active_session_id)
                        self.assertEqual(restored[-1]['usage'],usage)
                        self.assertEqual(restored[-1]['stages'],[stage])
                    finally: browser.close()
            finally:
                finish.set();runtime.wait_idle();service.stop()


if __name__ == '__main__': unittest.main()

