"""真实 Chromium + WebSocket + 临时数据库；模型使用固定回包，完全离线。"""
from pathlib import Path
from contextlib import ExitStack
import unittest
from learning_eval.tests import test_fastapi_web as fixtures


class RpcBrowserTests(unittest.TestCase):
    def test_chat_navigation_and_no_http_business(self):
        from playwright.sync_api import sync_playwright, expect
        fixture=fixtures.FastAPIWebTests();fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.service.assets_dir=Path(__file__).resolve().parents[2]/'web'
        fixture.service.desktop_mode=True
        fixture.service.start();fixture.started=True
        errors, business, packets=[],[],[]
        with sync_playwright() as p, ExitStack() as resources:
            browser=p.chromium.launch(headless=True)
            resources.callback(browser.close)
            context=browser.new_context(extra_http_headers={'X-Pet-Desktop':fixture.service._cookie})
            page=context.new_page()
            page.on('pageerror',lambda e:errors.append(str(e)))
            page.on('request',lambda r:business.append(r.url) if '/api/' in r.url else None)
            page.on('websocket',lambda ws:ws.on('framesent',lambda frame:packets.append(frame)))
            page.goto(fixture.service.url)
            expect(page.locator('#message-input')).to_be_visible()
            page.locator('#message-input').fill('离线桌面通信测试')
            expect(page.locator('#send-button')).to_be_enabled()
            page.locator('#send-button').click()
            expect(page.locator('.assistant-message').last).to_contain_text('处理完成',timeout=15000)
            self.assertEqual(fixture.calls,['离线桌面通信测试'])
            page.reload()
            expect(page.locator('.assistant-message').last).to_contain_text('处理完成')
            for name in ['study.html','harness.html']:
                page.goto(fixture.service.url+name)
                page.wait_for_function('window.PetRPC !== undefined')
                data=page.evaluate("async () => (await PetRPC.fetch('/api/state')).json()")
                self.assertEqual(data['active_session_id'],fixture.session)
            page.screenshot(path=str(Path(__file__).resolve().parents[1]/'reports'/'desktop_rpc_browser.png'))
            self.assertFalse(errors,errors)
            self.assertFalse(business,business)
            self.assertTrue(any('events.subscribe' in frame for frame in packets))



if __name__=='__main__':unittest.main()
