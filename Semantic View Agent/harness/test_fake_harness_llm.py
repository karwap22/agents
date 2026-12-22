import unittest

from harness.fake_harness_llm import BUDGET_NOTE, FOLLOW_UP_NOTE, agent_reply, completion, user_reply


TASKS = [
    {"instance_id": "t1", "amb_user_query": "How many widgets are there?",
     "sol_sql": ["SELECT COUNT(*) FROM widgets"], "follow_up": {"sol_sql": ["SELECT 2"]}},
    {"instance_id": "t2", "amb_user_query": "Remove the stale rows.",
     "sol_sql": ["DELETE FROM a", "DELETE FROM b;"], "follow_up": {"sol_sql": ["SELECT 3"]}},
]
DEMOS = "Example:\n<action>get_schema()</action>\n\nObservation: demo schema\n\n"


def agent_prompt(question, *observations, follow_up=False):
    prompt = f"{DEMOS}Question: {question}{BUDGET_NOTE} 12.0 units.]"
    for index, observation in enumerate(observations):
        prompt += f"<action>step {index}</action>\n\nObservation: {observation}\n\n"
    if follow_up:
        prompt += f"Observation: passed{FOLLOW_UP_NOTE} Now show the top five.\n\n"
    return prompt


class NaiveAgentTests(unittest.TestCase):
    def test_reads_schema_then_asks_then_submits_a_wrong_query(self):
        first = agent_reply("fake-naive", agent_prompt("Anything"), TASKS)
        second = agent_reply("fake-naive", agent_prompt("Anything", "schema"), TASKS)
        third = agent_reply("fake-naive", agent_prompt("Anything", "schema", "answer"), TASKS)

        self.assertIn("<interaction_object>Environment</interaction_object>", first)
        self.assertIn("<action>get_schema()</action>", first)
        self.assertIn("<interaction_object>User</interaction_object>", second)
        self.assertIn("<action>ask(", second)
        self.assertIn('<action>submit("""SELECT 1""")</action>', third)

    def test_demo_observations_do_not_count_as_turns(self):
        reply = agent_reply("fake-naive", agent_prompt("Anything"), TASKS)

        self.assertIn("get_schema()", reply)


class OracleAgentTests(unittest.TestCase):
    def test_submits_the_reference_query_for_phase_one(self):
        reply = agent_reply("fake-oracle", agent_prompt("How many widgets are there?"), TASKS)

        self.assertIn('<action>submit("""SELECT COUNT(*) FROM widgets;""")</action>', reply)

    def test_submits_the_follow_up_reference_in_phase_two(self):
        reply = agent_reply("fake-oracle", agent_prompt("How many widgets are there?", follow_up=True), TASKS)

        self.assertIn('submit("""SELECT 2;""")', reply)

    def test_accepts_a_follow_up_reference_stored_as_one_string(self):
        tasks = [{**TASKS[0], "follow_up": {"sol_sql": "/* top five */\nSELECT 5"}}]
        reply = agent_reply("fake-oracle", agent_prompt("How many widgets are there?", follow_up=True), tasks)

        self.assertIn('submit("""/* top five */\nSELECT 5;""")', reply)

    def test_joins_several_statements_with_one_semicolon_each(self):
        reply = agent_reply("fake-oracle", agent_prompt("Remove the stale rows."), TASKS)

        self.assertIn('submit("""DELETE FROM a;\nDELETE FROM b;""")', reply)

    def test_unknown_question_fails_with_a_clear_message(self):
        with self.assertRaisesRegex(ValueError, "No benchmark task matches"):
            agent_reply("fake-oracle", agent_prompt("A question from nowhere"), TASKS)


class UserSimulatorTests(unittest.TestCase):
    def test_encoder_marks_every_question_unanswerable(self):
        self.assertEqual(user_reply("Choose one action. <s>"), "<s>unanswerable()</s>")

    def test_decoder_refuses_politely(self):
        reply = user_reply('Respond in the format "<s>[Fill-in-Your-Response]</s>". <s>')

        self.assertTrue(reply.startswith("<s>Sorry"))
        self.assertTrue(reply.endswith("</s>"))


class CompletionTests(unittest.TestCase):
    def test_wraps_content_as_an_openai_chat_completion(self):
        body = completion("fake-user", "hello")

        self.assertEqual(body["choices"][0]["message"], {"role": "assistant", "content": "hello"})
        self.assertEqual(body["usage"]["total_tokens"], 0)
        self.assertEqual(body["model"], "fake-user")


if __name__ == "__main__":
    unittest.main()
