"""Skill usage attribution must conserve every physical model call."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest

from agent_core.agents import ScopedTools
from agent_core.skill_metrics import (
    CURRENT_MODEL_SKILL_METADATA,
    CURRENT_SKILL_SESSION,
    build_skill_accounting,
    capture_skill_manager,
    model_skill_metadata,
)
from agent_core.usage import UsageLedger
from agent_core.tool_contracts import tool


@tool
def nested_model_tool(query: str) -> dict:
    """Fixture business tool whose handler starts a nested model call."""
    return {"ok": True, "query": query}


def call(request_id, call_id, tokens, *, skills=(), phase="work", status="completed",
         complete=True, duration=10, cost=None):
    usage = ({"input_tokens": tokens - 1, "output_tokens": 1, "total_tokens": tokens}
             if complete else None)
    row = {
        "id": call_id,
        "call_id": call_id,
        "request_id": request_id,
        "phase": phase,
        "skill_ids": list(skills),
        "skill_versions": {skill: "hash-" + skill for skill in skills},
        "usage": usage,
        "usage_complete": complete,
        "status": status,
        "duration_ms": duration,
    }
    if cost is not None:
        row["cost"] = cost
    return row


def finish_immediate(coroutine):
    try:
        coroutine.send(None)
    except StopIteration as stopped:
        return stopped.value
    raise AssertionError("fixture coroutine unexpectedly suspended")


class SkillUsageLedgerTests(unittest.TestCase):
    def test_start_freezes_normalized_skill_metadata(self):
        ledger = UsageLedger(request_id="request-one")
        metadata = {
            "task_id": "task-one",
            "phase": "learning",
            "skill_ids": ["learning-plan", "learning-plan", "practice-feedback-loop", "third"],
            "skill_versions": {
                "learning-plan": "hash-plan",
                "practice-feedback-loop": "hash-practice",
                "third": "hash-third",
            },
        }
        ledger.start("call-one", ["usage:learning"], metadata=metadata)
        metadata["skill_ids"].clear()
        row = ledger.calls["call-one"]
        self.assertEqual(row["skill_ids"], ["learning-plan", "practice-feedback-loop", "third"])
        self.assertEqual(row["skill_versions"], {
            "learning-plan": "hash-plan",
            "practice-feedback-loop": "hash-practice",
            "third": "hash-third",
        })

    def test_malformed_string_skill_ids_are_not_split_into_characters(self):
        ledger = UsageLedger(request_id="request-malformed")
        ledger.start("bad", [], metadata={
            "skill_ids": "learning-plan",
            "skill_versions": {"learning-plan": "hash"},
        })
        self.assertEqual(ledger.calls["bad"]["skill_ids"], [])
        self.assertEqual(ledger.calls["bad"]["skill_versions"], {})

    def test_manual_nested_start_inherits_context_but_explicit_fields_win(self):
        ledger = UsageLedger(request_id="request-nested")
        token = CURRENT_MODEL_SKILL_METADATA.set({
            "phase": "learning", "task_id": "task-one",
            "skill_ids": ["learning-plan"],
            "skill_versions": {"learning-plan": "hash-plan"},
        })
        try:
            ledger.start("nested", ["usage:tool-model"], metadata={"phase": "rerank"})
            ledger.start("explicit", ["usage:tool-model"], metadata={
                "phase": "judge", "skill_ids": ["practice-feedback-loop"],
                "skill_versions": {"practice-feedback-loop": "hash-practice"},
            })
        finally:
            CURRENT_MODEL_SKILL_METADATA.reset(token)
        self.assertEqual(ledger.calls["nested"]["skill_ids"], ["learning-plan"])
        self.assertEqual(ledger.calls["nested"]["phase"], "rerank")
        self.assertEqual(ledger.calls["explicit"]["skill_ids"], ["practice-feedback-loop"])

    def test_business_tool_handler_inherits_bound_skill_and_resets_after_exit(self):
        ledger = UsageLedger(request_id="request-tool")
        runtime = SimpleNamespace(
            active_ids=lambda: ["learning-plan"],
            versions=lambda: {"learning-plan": "hash-plan"},
        )
        manager = SimpleNamespace(
            skill_runtime=runtime,
            tasks={"task-one": {"agent": "learning", "skill_id": "learning-plan",
                                "skill_content_sha256": "hash-plan"}},
            log=lambda *args, **kwargs: None,
            read_flights=None, workspace=None, request_id="request-tool",
            read_generation=0, context=None,
        )
        scope = ScopedTools([nested_model_tool], manager, "task-one")
        request = ToolCallRequest(
            tool_call={"name": "nested_model_tool", "args": {"query": "x"}, "id": "tool-call"},
            tool=nested_model_tool, state={}, runtime=None,
        )

        async def handler(_request):
            ledger.start("nested-callback", ["usage:tool-model"], metadata={"phase": "rerank"})
            return ToolMessage(content=json.dumps({"ok": True}), tool_call_id="tool-call")

        finish_immediate(scope.awrap_tool_call(request, handler))
        row = ledger.calls["nested-callback"]
        self.assertEqual(row["skill_ids"], ["learning-plan"])
        self.assertEqual(row["skill_versions"], {"learning-plan": "hash-plan"})
        self.assertIsNone(CURRENT_MODEL_SKILL_METADATA.get())

    def test_call_context_overrides_stale_graph_metadata(self):
        from agent_core.usage import UsageCallback, CURRENT_USAGE

        ledger = UsageLedger(request_id="request-context")
        usage_token = CURRENT_USAGE.set(ledger)
        skill_token = CURRENT_MODEL_SKILL_METADATA.set({
            "phase": "single", "skill_ids": ["learning-plan"],
            "skill_versions": {"learning-plan": "fresh-hash"},
        })
        try:
            UsageCallback(model="fixture").on_chat_model_start(
                {}, [], run_id="physical-call", tags=["usage:single"],
                metadata={"phase": "skill_routing", "skill_ids": []},
            )
        finally:
            CURRENT_MODEL_SKILL_METADATA.reset(skill_token)
            CURRENT_USAGE.reset(usage_token)
        row = ledger.calls["physical-call"]
        self.assertEqual(row["phase"], "single")
        self.assertEqual(row["skill_ids"], ["learning-plan"])
        self.assertEqual(row["skill_versions"], {"learning-plan": "fresh-hash"})

    def test_old_journal_without_skill_fields_recovers_compatibly(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "usage.jsonl"
            ledger = UsageLedger(journal_path=path, request_id="old-request")
            ledger.start("old-call", ["usage:supervisor"], metadata={"phase": "supervisor"})
            ledger.finish("old-call", {"input_tokens": 2, "output_tokens": 1, "total_tokens": 3})
            ledger.close("completed")
            lines = []
            for line in path.read_text(encoding="utf-8").splitlines():
                event = json.loads(line)
                if isinstance(event.get("call"), dict):
                    event["call"].pop("skill_ids", None)
                    event["call"].pop("skill_versions", None)
                lines.append(json.dumps(event, ensure_ascii=False))
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            recovered = UsageLedger.recover(path).snapshot()["details"][0]
            self.assertEqual(recovered.get("skill_ids", []), [])
            self.assertEqual(recovered.get("skill_versions", {}), {})


class SkillAccountingTests(unittest.TestCase):
    def test_routing_exclusive_shared_and_non_skill_conserve_unique_calls(self):
        details = [
            call("r1", "route", 10, phase="skill_routing"),
            call("r1", "plan", 20, skills=["learning-plan"]),
            call("r1", "shared", 30, skills=["learning-plan", "practice-feedback-loop"]),
            call("r1", "memory", 40, phase="memory"),
            call("r1", "shared", 30, skills=["learning-plan", "practice-feedback-loop"]),
        ]
        usage = {"details": details, "request_id": "r1"}
        report = build_skill_accounting(
            usage,
            {"active_skills": {
                "learning-plan": {"version": "1", "content_sha256": "hash-learning-plan"},
                "practice-feedback-loop": {"version": "1", "content_sha256": "hash-practice-feedback-loop"},
            }},
            [{"task_id": "t1", "skill_id": "learning-plan", "status": "success"}],
            "completed", "completed",
        )
        self.assertEqual(report["routing_usage"]["total_tokens"], 10)
        self.assertEqual(report["non_skill_usage"]["total_tokens"], 40)
        self.assertEqual(report["shared_usage"]["total_tokens"], 30)
        plan = next(item for item in report["skill_runs"] if item["skill_id"] == "learning-plan")
        self.assertEqual(plan["exclusive_usage"]["total_tokens"], 20)
        self.assertFalse(plan["all_attempt_usage"]["additive"])
        additive = (report["routing_usage"]["total_tokens"]
                    + report["non_skill_usage"]["total_tokens"]
                    + report["shared_usage"]["total_tokens"]
                    + sum(item["exclusive_usage"]["total_tokens"] for item in report["skill_runs"]))
        self.assertEqual(additive, report["attributed_usage"]["total_tokens"])
        self.assertEqual(additive, 100)
        self.assertEqual(report["attributed_usage"]["calls"], 4)

    def test_failed_cancelled_interrupted_and_missing_usage_remain_visible(self):
        details = [
            call("r", "ok", 4, skills=["learning-plan"]),
            call("r", "failed", 6, skills=["learning-plan"], status="failed"),
            call("r", "cancelled", 0, skills=["learning-plan"], status="cancelled", complete=False),
            call("r", "interrupted", 0, skills=["learning-plan"], status="interrupted", complete=False),
        ]
        report = build_skill_accounting(
            {"details": details, "request_id": "r"},
            {"active_skills": {"learning-plan": {"version": "1", "content_sha256": "hash-learning-plan"}}},
            [{"task_id": "t", "skill_id": "learning-plan", "status": "failed"}],
            "failed", "execution_error",
        )
        item = report["skill_runs"][0]
        self.assertEqual(item["status"], "failed")
        self.assertEqual(item["all_attempt_usage"]["status_counts"], {
            "completed": 1, "failed": 1, "cancelled": 1, "interrupted": 1,
        })
        self.assertEqual(item["all_attempt_usage"]["missing_calls"], 2)
        self.assertFalse(item["all_attempt_usage"]["complete"])
        self.assertIsNone(item["all_attempt_usage"]["cost"])

    def test_program_awaiting_user_completion_is_not_reported_as_completed(self):
        report = build_skill_accounting(
            {"details": [], "request_id": "r"},
            {"active_skills": {"learning-plan": {
                "version": "1", "content_sha256": "hash-learning-plan"}}},
            [{"task_id": "plan", "skill_id": "learning-plan", "status": "success",
              "completion": "awaiting_user"}],
            "completed", "completed",
        )
        self.assertEqual(report["skill_runs"][0]["status"], "awaiting_input")

    def test_request_and_call_id_form_the_dedupe_key(self):
        details = [call("a", "same", 3), call("a", "same", 3), call("b", "same", 7)]
        report = build_skill_accounting(
            {"details": details}, {}, [], "completed", "completed"
        )
        self.assertEqual(report["attributed_usage"]["calls"], 2)
        self.assertEqual(report["attributed_usage"]["total_tokens"], 10)

    def test_malformed_legacy_skill_ids_do_not_create_character_skills(self):
        bad = call("r", "bad", 3)
        bad["skill_ids"] = "learning-plan"
        report = build_skill_accounting(
            {"details": [bad], "journal_complete": True}, {}, [], "completed", "completed"
        )
        self.assertEqual(report["skill_runs"], [])
        self.assertEqual(report["non_skill_usage"]["calls"], 1)

    def test_journal_failure_makes_accounting_incomplete_even_with_all_tokens(self):
        report = build_skill_accounting(
            {"details": [call("r", "ok", 3, skills=["learning-plan"])],
             "journal_complete": False, "issues": ["journal_write_failed"]},
            {"active_skills": {"learning-plan": {
                "version": "1", "content_sha256": "hash-learning-plan"}}},
            [], "failed", "usage_storage_failed",
        )
        usage = report["skill_runs"][0]["all_attempt_usage"]
        self.assertTrue(usage["token_complete"])
        self.assertFalse(usage["accounting_complete"])
        self.assertFalse(usage["complete"])
        self.assertFalse(report["attributed_usage"]["accounting_complete"])

    def test_metadata_is_frozen_from_manager_or_bound_task(self):
        runtime = SimpleNamespace(
            active_ids=lambda: ["learning-plan"],
            versions=lambda: {"learning-plan": "hash-plan"},
            snapshot=lambda: {"active_skills": {"learning-plan": {
                "version": "1", "content_sha256": "hash-plan"}}},
        )
        manager = SimpleNamespace(skill_runtime=runtime, tasks={"t": {
            "skill_id": "practice-feedback-loop",
            "skill_content_sha256": "hash-practice",
        }})
        self.assertEqual(model_skill_metadata(manager, phase="supervisor")["skill_ids"], ["learning-plan"])
        child = model_skill_metadata(manager, phase="practice", task_id="t")
        self.assertEqual(child["skill_ids"], ["practice-feedback-loop"])
        empty = SimpleNamespace(skill_runtime=SimpleNamespace(active_ids=lambda: [], versions=lambda: {}), tasks={})
        self.assertEqual(model_skill_metadata(empty, phase="supervisor")["phase"], "skill_routing")

    def test_session_context_keeps_manager_for_exception_exit(self):
        slot = {}
        token = CURRENT_SKILL_SESSION.set(slot)
        try:
            manager = SimpleNamespace(skill_runtime=SimpleNamespace(snapshot=lambda: {"active_skills": {}}), tasks={})
            capture_skill_manager(manager)
            self.assertIs(slot["manager"], manager)
        finally:
            CURRENT_SKILL_SESSION.reset(token)

    def test_exit_attachment_preserves_replayed_history(self):
        from companion_harness.request_accounting import attach_skill_accounting

        current = {"request_id": "now", "details": [
            call("now", "route", 3, phase="skill_routing")
        ]}
        slot = {}
        token = CURRENT_SKILL_SESSION.set(slot)
        try:
            historical = [{"skill_id": "learning-plan", "status": "completed"}]
            replayed = {"status": "completed", "stop_reason": "replayed",
                        "replayed": True, "skill_runs": historical}
            attach_skill_accounting(replayed, current)
            self.assertEqual(replayed["skill_runs"], historical)
            self.assertEqual(replayed["current_skill_accounting"]["routing_usage"]["calls"], 1)

            normal = {"status": "failed", "stop_reason": "request_execution_failed"}
            attach_skill_accounting(normal, current)
            self.assertIn("skill_usage", normal)
            self.assertEqual(normal["skill_usage"]["attributed_usage"]["calls"], 1)
        finally:
            CURRENT_SKILL_SESSION.reset(token)


if __name__ == "__main__":
    unittest.main()
