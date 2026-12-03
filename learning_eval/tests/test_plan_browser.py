"""本机 HTTP/SSE + Chromium + 主子 Agent + SQLite；模型为脚本替身。"""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest
from app_runtime import AppRuntime
from session_repository import SessionRepository
from settings_store import SettingsStore
from web_server import WebService
from companion_harness import request_pipeline as engine
from .test_plan_agent_flow import PlanFlowModel


class PlanBrowserTests(unittest.TestCase):
    def test_free_answer_draft_button_confirm_and_natural_advance(self):
        from playwright.sync_api import sync_playwright,expect
        reports=Path('learning_eval/reports').resolve();reports.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=reports) as folder, ExitStack() as stack:
            root=Path(folder); calls=[]
            async def run_model(workspace,question,character,strategy,**kwargs):
                current=workspace.plan_service.snapshot(workspace.thread_id)['plan']
                if current is None:
                    actions=[{'action':'begin','goal':'Python'}, {'action':'ask','field':'background',
                        'question':'你有哪些编程基础？','options':['零基础','有其他语言基础']}]
                elif current['status']=='collecting':
                    self.assertIsNone(current.get('question'))
                    actions=[{'action':'create','goal':'Python脚本','stages':['基础','循环','函数']}]
                else:actions=[{'action':'advance'}]
                model=PlanFlowModel(ws=workspace,actions=actions,prefix='browser'+str(len(calls)))
                calls.append(model)
                return await engine.run_turn(workspace,question,model,character,strategy,**kwargs,
                    web=False,vision=False,learn_memory=False)
            stack.enter_context(patch.object(engine,'harness_root',return_value=root/'harness'))
            stack.enter_context(patch.object(engine,'strategy_snapshot',return_value={'id':'fixture','sha256':'fixture'}))
            stack.enter_context(patch.object(engine,'selected_character',return_value=('fixture',{'name':'测试','persona':'清晰'})))
            stack.enter_context(patch.object(engine,'run_model_turn',side_effect=run_model))
            def debug_request(*args,**kwargs):
                try:return engine.execute_request(*args,**kwargs)
                except Exception:
                    import traceback
                    traceback.print_exc()
                    raise
            debug_request.__module__='companion_harness.request_pipeline'
            runtime=AppRuntime(SessionRepository(root/'sessions.sqlite','fixture'),runner=debug_request,settings=SettingsStore(root))
            runtime.harness.root=root/'harness'
            service=WebService(runtime);service.start();stack.callback(service.stop)
            stack.callback(lambda: self.assertTrue(runtime.wait_idle(30), '后台任务未结束，测试工作区仍被占用'))
            p=stack.enter_context(sync_playwright());browser=p.chromium.launch(headless=True);stack.callback(browser.close)
            page=browser.new_page(viewport={'width':1400,'height':980});errors=[]
            page.on('pageerror',lambda error:errors.append(str(error)))
            page.goto(service.url)
            page.locator('#message-input').fill('请制定Python学习计划')
            page.locator('#send-button').click()
            expect(page.locator('#study-choice-bar')).to_be_visible(timeout=30000)
            expect(page.get_by_role('button',name='提交自己的回答')).to_be_enabled(timeout=30000)
            page.get_by_role('textbox',name='学习规划自定义回答').fill('零基础，每天半小时，想写整理文件的脚本')
            page.screenshot(path=str(reports/'plan-question-options.png'))
            page.get_by_role('button',name='提交自己的回答').click()
            expect(page.locator('[data-lr-action="confirm"]')).to_be_visible(timeout=30000)
            expect(page.locator('[data-lr-action="confirm"]')).to_be_enabled(timeout=30000)
            self.assertEqual(len(calls),2)
            ws=runtime.harness.workspace()
            self.assertEqual(ws.plan_service.snapshot(ws.thread_id)['plan']['dialogue'][-1]['answer'],'零基础，每天半小时，想写整理文件的脚本')
            page.locator('[data-lr-action="confirm"]').click()
            expect(page.locator('[data-lr-action="next"]')).to_be_enabled(timeout=30000)
            self.assertEqual(len(calls),2)  # 确认按钮不额外请求模型。
            page.locator('#message-input').fill('这一节学完了，继续下一节')
            page.locator('#send-button').click()
            expect(page.locator('.lr-station.is-current .lr-station-title')).to_have_text('循环',timeout=30000)
            page.screenshot(path=str(reports/'plan-stage-advanced.png'))
            page.reload()
            expect(page.locator('.lr-station.is-current .lr-station-title')).to_have_text('循环',timeout=15000)
            self.assertEqual(errors,[])

if __name__=='__main__':unittest.main()
