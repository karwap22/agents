"""Checks the routing that bird_interact_agent.patch adds, against the patched BIRD-Interact checkout."""

import importlib
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


AGENT_DIR = Path(__file__).resolve().parents[2] / "evaluation-data/BIRD-Interact/bird_interact_agent"
PROVIDER_SDKS = ("anthropic", "google", "google.generativeai", "google.generativeai.types",
                 "vertexai", "vertexai.generative_models", "google.api_core", "google.api_core.exceptions")
NEMOTRON = "nvidia/nemotron-3.5-lightning-30b-a3b"


def patched_checkout():
    config = AGENT_DIR / "src/llm_utils/config.py"
    return config.exists() and "custom_models" in config.read_text()


@unittest.skipUnless(patched_checkout(), "needs the BIRD-Interact checkout with the routing patch applied")
class ModelRoutingTests(unittest.TestCase):
    def request_for(self, model):
        """Return the arguments of the one API request the harness would send for this model."""
        stubs = {name: MagicMock() for name in PROVIDER_SDKS}
        with patch.dict(sys.modules, stubs), patch.object(sys, "path", [str(AGENT_DIR), *sys.path]), \
                patch.dict(os.environ, {"LLM_API_KEY": "test-key"}):
            module = importlib.import_module("src.llm_utils.call_api_batch")
            with patch.object(module, "OpenAI") as client:
                module.call_api_model([{"role": "user", "content": "hi"}], model)
        self.client_options = client.call_args.kwargs
        client.return_value.chat.completions.create.assert_called_once()
        return client.return_value.chat.completions.create.call_args.kwargs

    def test_plain_nemotron_keeps_its_default_thinking(self):
        request = self.request_for(NEMOTRON)

        self.assertEqual(request["model"], NEMOTRON)
        self.assertIsNone(request.get("extra_body"))

    def test_no_thinking_variant_calls_the_same_model_with_thinking_off(self):
        request = self.request_for(f"{NEMOTRON}#no-thinking")

        self.assertEqual(request["model"], NEMOTRON)
        self.assertEqual(request["extra_body"], {"chat_template_kwargs": {"enable_thinking": False}})

    def test_semantic_models_go_to_the_local_service_with_the_key(self):
        for variant in ("semantic", "semantic-full", "semantic-gaps"):
            with self.subTest(variant=variant):
                request = self.request_for(f"{variant}/{NEMOTRON}")

                self.assertEqual(request["model"], f"{variant}/{NEMOTRON}")
                self.assertIn(":9101/", self.client_options["base_url"])
                self.assertEqual(self.client_options["api_key"], "test-key")


if __name__ == "__main__":
    unittest.main()
