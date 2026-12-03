"""Deterministic frontend performance contracts without model or network calls."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from starlette.requests import Request

from companion_harness.service import HarnessService
from web_api.chat import harness_state


ROOT = Path(__file__).resolve().parents[2]


def source_between(source: str, start_marker: str, end_marker: str) -> str:
    start = source.index(start_marker)
    end = source.index(end_marker, start)
    return source[start:end]


class WorkbenchStateScopeTests(unittest.TestCase):
    def test_trace_state_does_not_read_unrelated_project_collections(self):
        expensive = Mock(side_effect=AssertionError("trace tab read an unrelated collection"))
        workspace = SimpleNamespace(
            project_id="project-one",
            thread_id="thread-one",
            character_id="character-one",
            notes=SimpleNamespace(list=expensive),
            knowledge=SimpleNamespace(list=expensive, graph=expensive),
            character_knowledge=SimpleNamespace(list=expensive),
            library=SimpleNamespace(catalog=expensive),
            memory=SimpleNamespace(context=expensive),
            report=expensive,
            outputs=SimpleNamespace(iterdir=expensive),
            asset_catalog=expensive,
            documents=SimpleNamespace(catalog=expensive),
        )
        repository = SimpleNamespace(
            get=lambda _session: {"project_id": "project-one", "title": "会话"},
            get_project=lambda _project: {"name": "项目"},
        )
        runtime = SimpleNamespace(repository=repository, active_session_id="session-one", busy=False)
        with TemporaryDirectory() as folder:
            service = HarnessService(runtime, root=Path(folder))
            service.workspace = Mock(return_value=workspace)
            with patch(
                "companion_harness.service.selected_character",
                return_value=("character-one", {"name": "角色"}),
            ):
                try:
                    state = service.state(tab="trace")
                except TypeError:
                    state = None

        self.assertIsNotNone(state, "HarnessService.state still lacks a tab-scoped fast path")
        self.assertEqual(state["session_title"], "会话")
        for field in (
            "notes",
            "knowledge",
            "shared_library",
            "memory",
            "report",
            "graph",
            "outputs",
            "assets",
            "pdf_documents",
        ):
            self.assertNotIn(field, state)
        expensive.assert_not_called()

    def test_http_state_endpoint_forwards_the_requested_tab(self):
        state = Mock(return_value={"session_title": "会话"})
        service = SimpleNamespace(runtime=SimpleNamespace(harness=SimpleNamespace(state=state)))
        request = Request({
            "type": "http",
            "method": "GET",
            "path": "/api/harness/state",
            "query_string": b"session=session-one&tab=memory",
            "headers": [],
            "scheme": "http",
            "server": ("testserver", 80),
            "client": ("127.0.0.1", 50000),
        })

        self.assertEqual(harness_state(request, service), {"session_title": "会话"})
        state.assert_called_once_with("session-one", "memory")


class FrontendSourcePerformanceContracts(unittest.TestCase):
    def test_workbench_refresh_uses_catalog_parallel_tab_state(self):
        source = (ROOT / "web" / "harness.js").read_text(encoding="utf-8")
        refresh = source_between(source, "async function refresh()", "function render()")

        self.assertIn("Promise.all", refresh)
        self.assertIn("/api/catalog", refresh)
        self.assertIn("tab=", refresh)
        self.assertIn("requestedTab", refresh)
        self.assertIn("!hostActive", refresh)
        failure = source_between(refresh, "}catch(e){", "}finally{")
        self.assertIn("requestedTab===activeTab", failure)
        self.assertIn("target===session", failure)

    def test_workbench_auto_refresh_waits_after_the_previous_cycle(self):
        source = (ROOT / "web" / "harness.js").read_text(encoding="utf-8")

        self.assertNotIn("setInterval", source)
        self.assertIn("setTimeout(autoRefresh,5000)", source)

    def test_navigation_prewarms_inactive_frame_and_deduplicates_selection(self):
        source = (ROOT / "web" / "app-navigation.js").read_text(encoding="utf-8")
        select = source_between(source, "function select(page)", "for(const [id,label] of entries)")

        self.assertIn("requestIdleCallback", source)
        self.assertIn("active: '0'", source)
        self.assertIn("page === current", select)
        self.assertIn("return", select)

    def test_run_view_batches_event_page_with_document_fragment(self):
        source = (ROOT / "web" / "run-view.js").read_text(encoding="utf-8")
        fetch_rows = source_between(source, "async function fetchRows", "function eventNode")

        self.assertIn("document.createDocumentFragment", fetch_rows)
        self.assertIn("timeline.append(fragment)", fetch_rows)
        self.assertNotIn("timeline.append(nodes.get(entry.id))", fetch_rows)

    def test_hidden_chat_polling_has_an_explicit_workbench_pause_contract(self):
        source = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        polling = source_between(
            source,
            "async function syncStoredHistory()",
            "setInterval(syncStoredHistory",
        )

        self.assertIn("workbench-active", polling)
        self.assertGreaterEqual(polling.count("workbench-active"), 2)
        self.assertIn("pet-app-page-changed", source)

    def test_session_switch_starts_write_and_read_in_parallel(self):
        source = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        switch = source_between(
            source,
            "async function switchSession(id)",
            "async function createSession",
        )

        self.assertIn("Promise.allSettled", switch)
        self.assertIn('/api/state', switch)


if __name__ == "__main__":
    unittest.main()
