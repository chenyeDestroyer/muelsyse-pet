"""No-provider paired tests: real LangChain/DeepAgents graph, SDK serialization and local business storage."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx
from agent_core.model_fallback import MiniMaxChatOpenAI
from learning_eval import paired_ablations as exp


class PairedAblations(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        env = patch.dict(os.environ, {"PET_STORAGE_BACKEND": "sqlite", "LANGSMITH_TRACING": "false"})
        env.start()
        self.addCleanup(env.stop)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cid = "T01"
        self.wrong_first = False
        self.multigrants = False
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.fake))
        self.addAsyncCleanup(self.client.aclose)
        self.model = MiniMaxChatOpenAI(model="minimax-offline", api_key="fixture", base_url="http://fixture/v1",
                                       http_async_client=self.client, max_retries=0)

    def fake(self, request):
        from learning_eval.paired_probe import scripted_probe_reply
        return scripted_probe_reply(self.cid, request, wrong_first=self.wrong_first, multigrants=self.multigrants)

    async def trial(self, mode, arm):
        folder = self.root / arm
        row = await exp.run_ablation_arm(mode, self.cid, arm, self.model, folder)
        exp.verify_ablation_arm(mode, self.cid, arm, folder, row)
        with self.assertRaises(ValueError):
            exp.verify_ablation_arm(mode, self.cid, arm, folder, {**row, "prompt_tokens": -1})
        return row

    async def test_one_and_25_actual_http_schemas_with_same_execution_authority(self):
        self.wrong_first = True
        a, b = await self.trial("tools", "one"), await self.trial("tools", "all25")
        self.assertEqual(a["shared_route_hash"], b["shared_route_hash"])
        self.assertEqual(a["authority"], b["authority"])
        self.assertTrue(a["router_charged_here"])
        self.assertFalse(b["router_charged_here"])
        for row, width in [(a, 1), (b, 25)]:
            self.assertTrue(row["measurement_valid"], row)
            self.assertTrue(row["end_to_end"], row)
            self.assertTrue(all(len(v) == width for v in row["wire_schema_names"]))
        self.assertEqual((b["wrong_tools"], b["tool_selections"]), (1, 2))

    async def test_scoped_action_tool(self):
        self.cid = "T02"
        row = await self.trial("tools", "one")
        self.assertTrue(row["end_to_end"], row)

    async def test_non_eligible_route(self):
        self.multigrants = True
        row = await self.trial("tools", "one")
        self.assertFalse(row["measurement_valid"])
        self.assertIsNone(row["end_to_end"])
        self.assertEqual(row["model_calls"], 0)

    async def test_memory_trigger_archive_and_summary_inclusive_costs(self):
        self.cid = "M01"
        a, b = await self.trial("memory", "two_stage"), await self.trial("memory", "event_only")
        self.assertEqual(a["seed_hash"], b["seed_hash"])
        for row in (a, b):
            self.assertTrue(row["measurement_valid"], row)
            self.assertTrue(row["archive_verified"])
            self.assertTrue(row["end_to_end"])
            self.assertEqual(row["facts_recovered"], 2)
            self.assertEqual(row["model_calls"], row["summary_calls"] + 1)
        self.assertGreater(a["body_replacements"], 0)
        self.assertEqual(b["body_replacements"], 0)
        self.assertEqual(a["pressure"]["trigger_tokens"], b["pressure"]["trigger_tokens"])
