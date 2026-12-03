"""Chromium actually executes GET and POST from the local Swagger UI."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from web_server import WebService


class DocsBrowserTests(unittest.TestCase):
    def test_local_docs_render_and_execute_authenticated_requests(self):
        from playwright.sync_api import expect, sync_playwright
        reports = Path(__file__).resolve().parents[1] / 'reports'
        reports.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=reports) as folder:
            root, calls = Path(folder), []
            def submit(*args, **kwargs):
                calls.append((args, kwargs))
                return 'offline-docs-run'
            runtime = SimpleNamespace(_settings=lambda: SimpleNamespace(project_dir=root), submit=submit,
                snapshot=lambda: {'active_session_id':'offline-docs', 'busy':False})
            service = WebService(runtime)
            service.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    try:
                        context = browser.new_context(viewport={'width':1440,'height':1000})
                        self.assertEqual(context.request.get(service.url).status, 200)
                        page = context.new_page()
                        errors, external = [], []
                        page.on('pageerror', lambda error: errors.append(str(error)))
                        page.on('request', lambda request: external.append(request.url)
                            if not request.url.startswith(service.url) else None)
                        page.goto(service.url+'docs', wait_until='networkidle')
                        expect(page.locator('.opblock-summary-path').first).to_be_visible()
                        state = page.locator('.opblock:has([data-path="/api/state"])')
                        state.locator('.opblock-summary').click()
                        state.get_by_role('button',name='Try it out',exact=True).click()
                        with page.expect_response(lambda response: response.url==service.url+'api/state') as received:
                            state.get_by_role('button',name='Execute',exact=True).click()
                        self.assertEqual(received.value.status, 200)
                        self.assertEqual(received.value.json()['active_session_id'], 'offline-docs')
                        page.screenshot(path=str(reports/'fastapi_docs.png'))
                        chat = page.locator('.opblock:has([data-path="/api/chat"])')
                        chat.locator('.opblock-summary').click()
                        chat.get_by_role('button',name='Try it out',exact=True).click()
                        chat.locator('textarea').fill(json.dumps({'session_id':'offline-docs','message':'文档里的离线练习'}, ensure_ascii=False))
                        with page.expect_response(lambda response: response.url==service.url+'api/chat') as accepted:
                            chat.get_by_role('button',name='Execute',exact=True).click()
                        self.assertEqual(accepted.value.status, 202)
                        self.assertEqual(accepted.value.json(), {'run_id':'offline-docs-run'})
                        self.assertEqual(len(calls), 1)
                        self.assertEqual(errors, [])
                        self.assertEqual(external, [])
                        (reports/'fastapi_docs_browser.json').write_text(json.dumps({
                            'mode':'real Chromium + real local FastAPI + offline runtime fixture',
                            'get_state':200,'post_chat':202,'external_requests':external,'page_errors':errors,
                            'screenshot':'fastapi_docs.png'},ensure_ascii=False,indent=2),encoding='utf-8')
                    finally:
                        browser.close()
            finally:
                service.stop()


if __name__ == '__main__':
    unittest.main()
