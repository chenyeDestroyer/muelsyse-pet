"""用脚本模型驱动正式工具循环。真实读写仅发生在隔离评测资料目录。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from learning_eval.context_probe import ProbeModel
from learning_eval.ablation import run_pair
from session_repository import SessionRepository


class LessonModel(ProbeModel):
    model_name: str = "offline-script-executor-smoke"
    async def _agenerate(self, messages, **kwargs):
        from learning_eval.tests.test_practice_review import fixture_review
        review = fixture_review(messages)
        if review:
            return review
        menu = {t["function"]["name"] for t in kwargs.get("tools", [])}
        calls = [call for m in messages if isinstance(m, AIMessage) for call in m.tool_calls]
        used = [c["name"] for c in calls]
        def call(name, **args):
            return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": name+str(len(calls))}])
        if "start_task" in menu:
            dispatched = [c for c in calls if c["name"] == "start_task"]
            if not dispatched:
                reply = call("start_task", agent="research", task="搜索并读取 Python self 笔记", key="source",
                    expected_output="实际笔记正文与编号", tool_scope=[{"name":n,"actions":[]} for n in ("search_notes","read_note")])
            elif len(dispatched) == 1:
                first = next(m for m in messages if isinstance(m, ToolMessage) and m.tool_call_id==dispatched[0]["id"])
                reply = call("start_task", agent="practice", task="根据读到的笔记创建普通练习", key="exercise",
                    expected_output="已保存的题目", depends_on=[json.loads(first.content)["task_id"]],
                    tool_scope=[{"name":"practice_records","actions":["create"]}])
            else:
                reply = AIMessage(content="请解释 self.name 访问哪个实例的属性。")
        elif "search_notes" in menu and "search_notes" not in used:
            reply = call("search_notes", query="Python self")
        elif "read_note" in menu and "read_note" not in used:
            reply = call("read_note", note_id="python-self")
        elif "activate_tools" in menu and "practice_records" not in menu:
            reply = call("activate_tools", group="练习")
        elif "practice_records" in menu and "practice_records" not in used:
            reply = call("practice_records", action="create", mode="standalone", topic="Python self",
                         question="请解释 self.name 访问哪个实例的属性。", reference_answer="当前实例。",
                         rubric="能说明 self 指向本次调用的实例。", operation_key="smoke-practice")
        elif "submit_task_result" in menu:
            reply = call("submit_task_result", summary="已读取 python-self 或完成委派的练习保存，详见工具结果。",
                         completion="completed", gaps=[])
        else:
            reply = AIMessage(content="请解释 self.name 访问哪个实例的属性。")
        return ChatResult(generations=[ChatGeneration(message=reply)])


def smoke(root):
    with patch("agent_core.agents.load_model", return_value=LessonModel()):
        return run_pair("根据笔记《Python self》出一道普通练习并保存。", {"comparison_mode":"abcd","case_id":"S3"},root)


class SwitchTests(unittest.TestCase):
    def test_preference_reopens_and_is_session_scoped(self):
        with TemporaryDirectory() as root:
            path = Path(root)/"sessions.db"
            store = SessionRepository(path, "u")
            first, second = store.create(), store.create()
            store.set_executor(first["session_id"], "single")
            reopened = SessionRepository(path, "u")
            self.assertEqual(reopened.get(first["session_id"])["executor"], "single")
            self.assertEqual(reopened.get(second["session_id"])["executor"], "multi")

    def test_four_actual_executors(self):
        with TemporaryDirectory() as root:
            report = smoke(root)
            self.assertEqual(len(set(report["fixture"]["initial_hashes"].values())), 1)
            for arm, row in report["arms"].items():
                self.assertEqual(row["status"],"completed",(arm,row["stop_reason"],row["answer"]))
                self.assertEqual(row["practice_evidence"]["created_count"],1,arm)
                self.assertTrue(any(e.get("tool")=="read_note" and e.get("status")=="success" for e in row["events"]))
            events = report["arms"]["single"]["events"]
            menus = [e["available_tools"] for e in events if e["event"]=="model_started" and e.get("agent")=="single"]
            self.assertNotIn("practice_records",menus[0])
            self.assertIn("practice_records",menus[-1])
            self.assertNotIn("start_task",menus[-1])

    def test_chat_switch_queue_reopen_and_retry(self):
        from playwright.sync_api import sync_playwright, expect
        from learning_eval.tests.test_fastapi_web import FastAPIWebTests
        fx = FastAPIWebTests()
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        fx.service.assets_dir = Path(__file__).resolve().parents[2] / "web"
        fx.service.desktop_mode = True
        fx.service.start()
        fx.started = True
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                page = browser.new_page(extra_http_headers={"X-Pet-Desktop":fx.service._cookie})
                page.goto(fx.service.url)
                single = page.get_by_role("button",name="单 Agent",exact=True)
                multi = page.get_by_role("button",name="多 Agent",exact=True)
                single.click()
                expect(single).to_have_attribute("aria-pressed","true")
                page.reload()
                expect(single).to_have_attribute("aria-pressed","true")
                fx.block = True
                page.locator("#message-input").fill("第一条")
                page.locator("#send-button").click()
                self.assertTrue(fx.ready.wait(4))
                self.assertEqual(fx.runtime._active_run["executor"],"single")
                multi.click()
                expect(multi).to_have_attribute("aria-pressed","true")
                page.locator("#message-input").fill("第二条")
                page.locator("#send-button").click()
                expect(page.locator("#message-input")).to_have_value("")
                queued = fx.runtime.inputs.list(fx.session,states=("queued",))[0]
                self.assertEqual(queued["body"]["executor"],"multi")
                self.assertEqual(fx.runtime._active_run["executor"],"single")
                fx.release.set()
                self.assertTrue(fx.runtime.wait_idle(10))
                self.assertEqual(fx.calls,["第一条","第二条"])
                job = fx.runtime.jobs.command(queued["command_id"])
                saved = fx.runtime.jobs.get(job["job_id"],fx.session)
                self.assertEqual(saved["extra"]["executor"],"multi")
                fx.runtime.submit(fx.session,"第二条",command_id=queued["command_id"],executor="multi",
                                  expected_run_id=queued["target_run_id"])
                self.assertEqual(fx.calls,["第一条","第二条"])
            finally:
                fx.release.set()
                browser.close()

    def test_same_batch_cannot_use_new_tool(self):
        import asyncio
        from learning_eval.tests.test_core_ablation import ScriptModel
        from agent_core.single import run_single_result, configure_single
        from agent_core.coordination import TaskManager
        from agent_core.workspace import Workspace
        with TemporaryDirectory() as root:
            ws = Workspace(Path(root)/"ws")
            events = []
            manager = TaskManager(Path(root)/"run",on_event=events.append)
            manager.tool_visibility = "adaptive"

            configure_single(ws,manager)
            model = ScriptModel(responses=[
                AIMessage(content="",tool_calls=[
                    {"name":"activate_tools","args":{"group":"练习"},"id":"expand"},
                    {"name":"practice_records","args":{"action":"list"},"id":"early"}]),
                AIMessage(content="",tool_calls=[
                    {"name":"practice_records","args":{"action":"list"},"id":"valid"}]),
                AIMessage(content="查阅完成")])
            asyncio.run(run_single_result(model,manager,"只查练习，不要写入"))
            self.assertTrue(any(e.get("tool_call_id")=="early" and e["event"]=="tool_blocked" for e in events))
            self.assertTrue(any(e.get("tool_call_id")=="valid" and e["event"]=="tool_finished" for e in events))
            self.assertNotIn("write_note",model.menus[-1])

    def test_menu_restores_issued_batch_and_expansion_separately(self):
        import asyncio
        from types import SimpleNamespace
        from agent_core.tool_menu import ToolMenu
        saved = {}
        durable = SimpleNamespace(fresh_continuation=False,load=saved.get,save=saved.__setitem__)
        manager = SimpleNamespace(log=lambda *args, **kwargs: None)
        tools = [SimpleNamespace(name=n) for n in ("read_note","practice_records")]
        menu = ToolMenu(tools,durable,manager)
        menu.select(tools)
        activate = menu.control_tool()
        first = asyncio.run(activate.ainvoke({"group":"练习"}))
        again = asyncio.run(activate.ainvoke({"group":"练习"}))
        self.assertEqual(first["added"],["practice_records"])
        self.assertEqual(again["added"],[])
        resumed = ToolMenu(tools,durable,manager)
        self.assertNotIn("practice_records",resumed.offered)
        self.assertIn("practice_records",[tool.name for tool in resumed.select(tools)])
        durable.fresh_continuation = True
        self.assertNotIn("practice_records",ToolMenu(tools,durable,manager).active)
