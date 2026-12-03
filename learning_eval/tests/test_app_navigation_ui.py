"""Real browser + local service; writes only to isolated fixture storage."""
import json
from contextlib import ExitStack
import unittest
from playwright.sync_api import sync_playwright, expect
from learning_eval.tests.test_context_inspector_ui import setup, REPORTS


class AppNavigationTests(unittest.TestCase):
    def test_embedded_pages_actions_and_quiet_refresh(self):
        fixture = setup(self)
        errors = []
        with sync_playwright() as p, ExitStack() as resources:
            browser = p.chromium.launch(); resources.callback(browser.close)
            page = browser.new_page(extra_http_headers={'X-Pet-Desktop': fixture.service._cookie},
                                    viewport={'width': 1440, 'height': 1000})
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.goto(fixture.service.url)
            for path, expected in [('/', "frame-ancestors 'none'"),('/harness.html', "frame-ancestors 'self'")]:
                response=page.request.get(fixture.service.url.rstrip('/')+path)
                self.assertIn(expected,response.headers['content-security-policy'])
            page.locator('#message-input').fill('切换页面后保留这份聊天草稿')
            page.evaluate('window.originalChat=document.querySelector(".workspace")')
            page.locator('.app-rail [data-page="knowledge"]').click()
            frame = page.frame_locator('#workbench-page iframe')
            expect(frame.locator('#scope')).not_to_contain_text('正在连接')
            expect(frame.locator('#knowledge')).to_be_visible()
            expect(frame.locator('body > nav')).to_be_hidden()
            self.assertEqual(frame.locator('main').evaluate('(e)=>e.getBoundingClientRect().left'),0)
            frame.locator('#new-note').click()
            frame.locator('#note-title').fill('导航回归笔记')
            frame.locator('#editor-content').fill('从主界面工作台保存的真实沙箱笔记。')
            frame.locator('#save-note').click()
            expect(frame.locator('#notes')).to_contain_text('导航回归笔记')
            expect(frame.locator('#editor')).not_to_be_visible()
            frame.locator('#notes button').filter(has_text='查看 / 编辑').first.click()
            expect(frame.locator('#editor-content')).to_have_value('从主界面工作台保存的真实沙箱笔记。')
            frame.locator('#editor .close').click()
            iframe = page.frames[1]
            iframe.evaluate('''() => {
              window.originalNote=document.querySelector('#notes .card');
              window.hiddenTrace=document.querySelector('#run-view').innerHTML;
              window.polls=0;const original=PetRPC.fetch;
              PetRPC.fetch=(path,...args)=>{if(path.startsWith('/api/harness/state'))polls++;return original(path,...args)};
            }''')
            frame.locator('#refresh').click()
            page.wait_for_function('() => document.querySelector("iframe").contentWindow.polls>=1')
            page.wait_for_timeout(500)
            self.assertTrue(iframe.evaluate('originalNote===document.querySelector("#notes .card")'))
            self.assertTrue(iframe.evaluate('hiddenTrace===document.querySelector("#run-view").innerHTML'))
            page.screenshot(path=str(REPORTS/'navigation-materials.png'))
            for tab in ('memory', 'learning', 'trace'):
                page.locator(f'.app-rail [data-page="{tab}"]').click()
                expect(frame.locator('#'+tab)).to_be_visible()
            page.screenshot(path=str(REPORTS/'navigation-workbench-single-rail.png'))
            page.locator('.app-rail [data-page="shared"]').click()
            expect(frame.locator('#shared')).to_be_visible()
            expect(page.locator('.app-rail [data-page="shared"]')).to_have_attribute('aria-pressed','true')
            page.locator('.app-rail [data-page="memory"]').click()
            frame.locator('#memory-key').fill('讲解偏好')
            frame.locator('#memory-content').fill('先给生活例子')
            frame.locator('#memory-form button').click()
            expect(frame.locator('#memories')).to_contain_text('先给生活例子')
            page.screenshot(path=str(REPORTS/'navigation-memory.png'))
            page.locator('.app-rail [data-page="chat"]').click()
            expect(page.locator('#message-input')).to_have_value('切换页面后保留这份聊天草稿')
            self.assertTrue(page.evaluate('originalChat===document.querySelector(".workspace")'))
            self.assertTrue(iframe.evaluate('originalNote===document.querySelector("#notes .card")'))
            page.wait_for_timeout(500)  # Settle an already issued refresh.
            polls = iframe.evaluate('polls')
            page.wait_for_timeout(5500)
            self.assertEqual(iframe.evaluate('polls'),polls)
            page.locator('.app-rail [data-page="settings"]').click()
            expect(page.locator('#settings-dialog')).to_be_visible()
            page.keyboard.press('Escape')
            fixture.block=True
            page.locator('#message-input').fill('在切换工作台时继续这次沙箱回答')
            page.locator('#send-button').click()
            expect(page.locator('#messages')).to_contain_text('第一段已经到达。')
            page.locator('.app-rail [data-page="memory"]').click()
            fixture.release.set()
            expect(page.locator('#messages')).to_contain_text('处理完成。')
            page.locator('.app-rail [data-page="chat"]').click()
            expect(page.locator('#messages')).to_be_visible()
            second = fixture.runtime.repository.create('另一个测试会话')
            second_id = second['session_id'] if isinstance(second,dict) else second
            # Changing host session invalidates old responses and resets local edit forms.
            page.evaluate('(id)=>window.dispatchEvent(new CustomEvent("pet-session-selected",{detail:{sessionId:id}}))',second_id)
            page.locator('.app-rail [data-page="knowledge"]').click()
            expect(frame.locator('#scope')).to_contain_text('另一个测试会话')
            page.set_viewport_size({'width':390,'height':844})
            expect(frame.locator('body > nav')).to_be_hidden()
            page.screenshot(path=str(REPORTS/'navigation-mobile.png'))
            self.assertTrue(page.evaluate('document.documentElement.scrollWidth<=innerWidth'))
            self.assertTrue(iframe.evaluate('document.documentElement.scrollWidth<=innerWidth'))
            self.assertEqual(len(browser.contexts[0].pages),1)
            self.assertFalse(errors)
            (REPORTS/'navigation-result.json').write_text(json.dumps({
                'mode':'isolated browser with real business writes',
                'checks':['same-window tabs','note save/read','memory save','draft preserved',
                          'DOM retained','unchanged state skips render','hidden polling stopped',
                          'session change','stream survives switching','settings','mobile width'], 'errors':errors,
            },ensure_ascii=False,indent=2),encoding='utf8')
