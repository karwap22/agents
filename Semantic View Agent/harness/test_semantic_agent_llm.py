import json
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from harness.semantic_agent_llm import app, with_brief


ENTRIES = [
    {"id": 0, "knowledge": "Milk Waste Rate", "description": "", "definition": "Litres thrown away over litres bought."},
    {"id": 2, "knowledge": "Loyal Customer", "description": "", "definition": "Ten or more visits."},
]
DEMO = ("### A TOY Example ###\nUser's Question: Find loyal customers\n<action>\nget_schema()\n</action>\n\n"
        "Observation: demo\n\n### END ###\n")
BUDGET = "\n\n[SYSTEM NOTE: Remaining budget: 9.0/12.0]"


def agent_prompt(*turns, question="How much milk is wasted?"):
    text = (f"{DEMO}# -----TASK START-----\nNow, let's start.\n\nUser's Question: {question}\n:\n"
            "\n\n[SYSTEM NOTE: You have a total action budget of 12.0 units.]")
    for action, observation in turns:
        text += (f"<thought>t</thought>\n<interaction_object>Environment</interaction_object>\n"
                 f"<action>{action}</action>\n\nObservation: {observation}{BUDGET}\n\n")
    return text


SCHEMA = ("get_schema()", "CREATE TABLE milk")
KNOWLEDGE = ("get_all_knowledge_definitions()", json.dumps(ENTRIES, indent=2))
FOLLOW_UP = ("submit('SELECT 1')", "Correct!\n\nNow, here's a follow-up question: Who is a loyal customer?")


class WithBriefTests(unittest.TestCase):
    def test_replaces_the_full_list_with_the_brief(self):
        prompt = with_brief(agent_prompt(SCHEMA, KNOWLEDGE))

        self.assertIn("Litres thrown away", prompt)
        self.assertNotIn("Ten or more visits", prompt)
        self.assertNotIn('"id"', prompt)

    def test_keeps_everything_else(self):
        before, after = agent_prompt(SCHEMA, KNOWLEDGE), with_brief(agent_prompt(SCHEMA, KNOWLEDGE))
        cut = before.index("Observation: [")

        self.assertEqual(after[:cut], before[:cut])
        self.assertTrue(after.endswith(f"{BUDGET}\n\n"))

    def test_a_follow_up_question_adds_its_own_definitions(self):
        prompt = with_brief(agent_prompt(SCHEMA, KNOWLEDGE, FOLLOW_UP))

        self.assertIn("Litres thrown away", prompt)
        self.assertIn("Ten or more visits", prompt)

    def test_repeated_lists_are_all_replaced(self):
        self.assertNotIn('"id"', with_brief(agent_prompt(SCHEMA, KNOWLEDGE, KNOWLEDGE)))

    def test_ids_from_single_lookups_are_removed_too(self):
        lookup = ("get_knowledge_definition('Loyal Customer')", json.dumps(ENTRIES[1], indent=2))
        prompt = with_brief(agent_prompt(SCHEMA, KNOWLEDGE, lookup))

        self.assertIn("Ten or more visits", prompt)
        self.assertNotIn('"id"', prompt)

    def test_an_unreadable_list_fails_with_a_clear_message(self):
        with self.assertRaisesRegex(ValueError, "knowledge definitions"):
            with_brief(agent_prompt(SCHEMA, ("get_all_knowledge_definitions()", "Error (DB): gone")))


GAP_ENTRIES = [{"id": 0, "knowledge": "Milk Waste Rate", "description": "", "definition": "Litres wasted over MTT."}]
GAP_KNOWLEDGE = ("get_all_knowledge_definitions()", json.dumps(GAP_ENTRIES, indent=2))


class VariantTests(unittest.TestCase):
    def test_full_gives_every_definition_without_ids(self):
        prompt = with_brief(agent_prompt(SCHEMA, KNOWLEDGE), "semantic-full")

        self.assertIn("Litres thrown away", prompt)
        self.assertIn("Ten or more visits", prompt)
        self.assertNotIn('"id"', prompt)

    def test_only_the_gaps_variant_names_undefined_terms(self):
        prompt = agent_prompt(SCHEMA, GAP_KNOWLEDGE)

        self.assertIn("defined nowhere", with_brief(prompt, "semantic-gaps"))
        self.assertNotIn("defined nowhere", with_brief(prompt, "semantic"))
        self.assertNotIn("defined nowhere", with_brief(prompt, "semantic-full"))

    def test_a_term_the_agent_has_asked_about_is_dropped(self):
        asked = ("ask('What is MTT?')", "Mean time to throw away.")

        self.assertNotIn("defined nowhere", with_brief(agent_prompt(SCHEMA, GAP_KNOWLEDGE, asked), "semantic-gaps"))

    def test_no_note_when_asking_would_leave_too_little_to_submit(self):
        prompt = agent_prompt(SCHEMA, GAP_KNOWLEDGE).replace("Remaining budget: 9.0", "Remaining budget: 4.5")

        self.assertNotIn("defined nowhere", with_brief(prompt, "semantic-gaps"))

    def test_an_unknown_variant_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "semantic-typo"):
            with_brief(agent_prompt(SCHEMA, KNOWLEDGE), "semantic-typo")


class ServiceTests(unittest.TestCase):
    def post(self, prompt, model="semantic/fake-naive", **extra):
        body = {"model": model, "messages": [{"role": "user", "content": prompt}], **extra}
        with patch("harness.semantic_agent_llm.httpx.post") as upstream:
            upstream.return_value = httpx.Response(200, json={"id": "from-upstream"})
            reply = TestClient(app).post("/v1/chat/completions", json=body, headers={"Authorization": "Bearer key-1"})
        return reply, upstream

    def test_loads_the_schema_then_the_knowledge_without_calling_the_model(self):
        for prompt, action in ((agent_prompt(), "get_schema()"),
                               (agent_prompt(SCHEMA), "get_all_knowledge_definitions()")):
            with self.subTest(action=action):
                reply, upstream = self.post(prompt)
                content = reply.json()["choices"][0]["message"]["content"]

                self.assertIn(f"<action>{action}</action>", content)
                self.assertIn("<interaction_object>Environment</interaction_object>", content)
                upstream.assert_not_called()

    def test_then_forwards_to_the_named_model_with_the_brief(self):
        reply, upstream = self.post(agent_prompt(SCHEMA, KNOWLEDGE), temperature=0, stop=["Observation:"])
        sent = upstream.call_args.kwargs

        self.assertEqual(reply.json(), {"id": "from-upstream"})
        self.assertEqual(sent["json"]["model"], "fake-naive")
        self.assertEqual(sent["json"]["stop"], ["Observation:"])
        self.assertEqual(sent["headers"], {"Authorization": "Bearer key-1"})
        self.assertNotIn('"id"', sent["json"]["messages"][0]["content"])
        self.assertIn("9100", upstream.call_args.args[0])

    def test_real_models_go_to_nvidia(self):
        _, upstream = self.post(agent_prompt(SCHEMA, KNOWLEDGE), model="semantic/nvidia/nemotron")

        self.assertEqual(upstream.call_args.args[0], "https://integrate.api.nvidia.com/v1/chat/completions")
        self.assertEqual(upstream.call_args.kwargs["json"]["model"], "nvidia/nemotron")

    def test_the_model_name_chooses_the_variant(self):
        _, upstream = self.post(agent_prompt(SCHEMA, GAP_KNOWLEDGE), model="semantic-gaps/nvidia/nemotron")
        sent = upstream.call_args.kwargs["json"]

        self.assertEqual(sent["model"], "nvidia/nemotron")
        self.assertIn("defined nowhere", sent["messages"][0]["content"])

    def test_upstream_errors_reach_the_harness(self):
        with patch("harness.semantic_agent_llm.httpx.post", return_value=httpx.Response(429, json={"error": "slow"})):
            reply = TestClient(app).post("/v1/chat/completions", json={
                "model": "semantic/fake-naive",
                "messages": [{"role": "user", "content": agent_prompt(SCHEMA, KNOWLEDGE)}]})

        self.assertEqual(reply.status_code, 429)


if __name__ == "__main__":
    unittest.main()
