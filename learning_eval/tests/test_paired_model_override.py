import os
import unittest
from unittest.mock import patch

from learning_eval.harbor_benchmark import runtime_settings
from learning_eval.paired_trial import trial_model


class ModelOverrideTests(unittest.IsolatedAsyncioTestCase):
    async def test_host_selects_credentials_and_container_builds_matching_wire_model(self):
        config = {
            "OPENAI_MODEL":"deepseek-flash", "OPENAI_API_KEY":"primary-fixture", "OPENAI_BASE_URL":"https://primary.invalid/v1",
            "FALLBACK_MODEL":"MiniMax-one", "FALLBACK_API_KEY":"backup-fixture", "FALLBACK_BASE_URL":"https://backup.invalid/v1",
            "LANGSMITH_API_KEY":"local-fixture",
        }
        from langchain_core.messages import HumanMessage
        with patch("settings_store.load_settings_environment"):
            for requested, expected, profile in ((None,"MiniMax-one","FALLBACK"), ("MiniMax-two","MiniMax-two","FALLBACK"),
                        ("deepseek-flash","deepseek-flash","OPENAI"), ("another-id","another-id","OPENAI")):
                with self.subTest(requested=requested), patch.dict(os.environ, config, clear=True):
                    model, env = runtime_settings(requested)
                    self.assertEqual(model, expected)
                    self.assertEqual(env["FALLBACK_BASE_URL"], config[profile + "_BASE_URL"])
                    self.assertEqual(env["FALLBACK_API_KEY"], config[profile + "_API_KEY"])
                    with patch.dict(os.environ, {**env, "PAIRED_MODEL":model}, clear=True):
                        async with trial_model(False, "compare", "S01") as client:
                            payload = client._get_request_payload([HumanMessage("test")])
                            self.assertEqual(payload["model"], expected)
