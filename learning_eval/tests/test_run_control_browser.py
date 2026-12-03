"""Real local HTTP/SSE and Chromium, with scripted formal agent models."""
import asyncio
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
import unittest
from .rpc_browser_support import expect_rpc_response

from app_runtime import AppRuntime
from session_repository import SessionRepository
from settings_store import SettingsStore
from web_server import WebService
from companion_harness import request_pipeline as engine
from .test_resume_execution import PausingModel


class BrowserTests(unittest.TestCase):
    def test_stop_reload_resume_and_modify_branch(self):
        from playwright.sync_api import sync_playwright, expect
        reports = Path(__file__).resolve().parents[1] / 'reports'
        reports.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=reports) as folder, ExitStack() as stack:
            root, ready = Path(folder), Event()
            models = []

            async def run_model(workspace, question, character, strategy, **kwargs):
                model = PausingModel(pause=not models, ready=ready)
                models.append(model)
                return await engine.run_turn(workspace, question, model, character, strategy,
                    **kwargs, web=False, vision=False, learn_memory=False)

            stack.enter_context(patch.object(engine, 'harness_root', return_value=root/'harness'))
            stack.enter_context(patch.object(engine, 'strategy_snapshot', return_value={'id':'fixture', 'sha256':'fixture'}))
            stack.enter_context(patch.object(engine, 'selected_character', return_value=('fixture', {'name':'测试', 'persona':'清晰'})))
            stack.enter_context(patch.object(engine, 'run_model_turn', side_effect=run_model))
            repo = SessionRepository(root/'sessions.sqlite', 'fixture')
            runtime = AppRuntime(repo, runner=engine.execute_request, settings=SettingsStore(root))
            runtime.harness.root = root/'harness'  # Service imports its own root binding; keep both entry points isolated.
            service = WebService(runtime)
            service.start()
            stack.callback(service.stop)
            def stop_fixture():
                if runtime.busy:
                    active = runtime.snapshot()['active_run']
                    runtime.stop_run(active['session_id'], active['run_id'])
                    runtime.wait_idle(20)
            stack.callback(stop_fixture)
            p = stack.enter_context(sync_playwright())
            browser = p.chromium.launch(headless=True)
            stack.callback(browser.close)
            page = browser.new_page(viewport={'width':1280, 'height':900})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(service.url)
            expect(page.locator('#stop-button')).to_be_hidden()
            page.locator('#message-input').fill('保存一篇总结笔记')
            page.locator('#send-button').click()
            self.assertTrue(ready.wait(15))
            expect(page.locator('#stop-button')).to_be_visible()
            page.screenshot(path=str(reports/'run_control_stopping_button.png'))
            page.locator('#stop-button').click()
            self.assertTrue(runtime.wait_idle(15))
            expect(page.locator('#stop-button')).to_be_hidden()
            page.locator('#task-recovery-toggle').hover()
            expect(page.get_by_role('button', name='继续原任务', exact=True)).to_be_visible()
            job = runtime.jobs.list(runtime.active_session_id)[0]
            self.assertEqual(job['status'], 'cancelled')
            ws = runtime.harness.workspace()
            self.assertEqual(len(ws.notes.list()), 1)
            original = ws.notes.list()[0].note_id
            page.reload()
            text = '沿原记录推进，交付时把限制说明加在回答里。'
            page.locator('#message-input').fill(text)
            with expect_rpc_response(page):
                page.locator('#send-button').click()
            self.assertTrue(runtime.wait_idle(15))
            page.locator('#task-recovery-toggle').hover()
            expect(page.get_by_role('button', name='修改后重跑', exact=True)).to_be_visible()
            self.assertEqual(ws.notes.list()[0].note_id, original)
            self.assertEqual(runtime.jobs.get(job['job_id'], runtime.active_session_id)['status'], 'completed')
            self.assertTrue(any(text in str(m.content) for batch in models[-1].seen for m in batch))
            page.screenshot(path=str(reports/'light_continuation_browser.png'))
            page.get_by_role('button', name='修改后重跑', exact=True).click()
            expect(page.locator('#message-input')).to_have_value('保存一篇总结笔记')
            page.locator('#message-input').fill('修改任务：只解释新要求，不再保存')
            # A completed script will create only if the new prompt asks it to; use a pure answer for this branch.
            async def explain(workspace, question, character, strategy, **kwargs):
                from agent_core.results import execution_result
                return execution_result('已按新要求解释。')
            with patch.object(engine, 'run_model_turn', side_effect=explain):
                with expect_rpc_response(page):
                    page.locator('#send-button').click()
                self.assertTrue(runtime.wait_idle(15))
                expect(page.locator('.assistant-message').last).to_contain_text('已按新要求解释')
            jobs = runtime.jobs.list(runtime.active_session_id)
            child = next(item for item in jobs if item['parent_id'])
            self.assertEqual(child['parent_id'], job['job_id'])
            self.assertNotEqual(child['job_id'], job['job_id'])
            self.assertEqual(child['original_text'], '修改任务：只解释新要求，不再保存')
            self.assertEqual(len(ws.notes.list()), 1)
            page.screenshot(path=str(reports/'run_control_browser.png'))
            self.assertEqual(errors, [])


if __name__ == '__main__':
    unittest.main()
