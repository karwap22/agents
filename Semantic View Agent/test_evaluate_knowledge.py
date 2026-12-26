import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from evaluate_knowledge import (
    MAX_TOKENS, build_prompt, collect, model_answer, pick_tasks, read_questions, score_questions, score_sql,
)


def entry(id, name, definition):
    return {"id": id, "knowledge": name, "description": "", "definition": definition}


def task(name, database="cafe", category="Query", hidden=()):
    return {"instance_id": name, "selected_database": database, "category": category,
            "query": "List beans with a Freshness Score above 8, newest first.", "amb_user_query": "Which beans have good freshness?",
            "conditions": {"order": True}, "sol_sql": ["GOLD"], "user_query_ambiguity": {"critical_ambiguity": ["SECRET"]},
            "knowledge_ambiguity": [{"term": "SECRET", "deleted_knowledge": id} for id in hidden]}


CAFE = {
    "schema": "CREATE TABLE beans (roasted date)",
    "meanings": '{"cafe|beans|roasted": "Roast date"}',
    "entries": [
        entry(0, "Freshness Score (FS)", "FS = 10 - RAI"),
        entry(1, "Roast Age Index (RAI)", "Days since the roast date."),
        entry(2, "Milk Waste Rate", "Litres thrown away over litres bought."),
    ],
}


class PickTasksTests(unittest.TestCase):
    TASKS = [task(f"{db}_{n}", db) for db in ("cafe", "gym", "zoo") for n in range(4)]

    def test_a_small_run_covers_every_database_evenly(self):
        picked = pick_tasks(self.TASKS, 6)

        self.assertEqual(sorted(item["selected_database"] for item in picked), ["cafe", "cafe", "gym", "gym", "zoo", "zoo"])

    def test_a_larger_run_starts_with_the_smaller_runs_tasks(self):
        self.assertEqual(pick_tasks(self.TASKS, 9)[:4], pick_tasks(self.TASKS, 4))

    def test_without_a_limit_every_task_is_used_once(self):
        self.assertCountEqual([item["instance_id"] for item in pick_tasks(self.TASKS, None)],
                              [item["instance_id"] for item in self.TASKS])


class BuildPromptTests(unittest.TestCase):
    def test_sql_arms_differ_only_in_the_definitions_shown(self):
        none, everything, brief = (build_prompt("sql", arm, task("t"), CAFE) for arm in ("none", "all", "brief"))

        self.assertNotIn("10 - RAI", none)
        self.assertIn("Litres thrown away", everything)
        self.assertIn("10 - RAI", brief)
        self.assertNotIn("Litres thrown away", brief)
        for prompt in (none, everything, brief):
            self.assertIn("newest first", prompt)
            self.assertIn("CREATE TABLE beans", prompt)
            self.assertIn("Roast date", prompt)

    def test_the_brief_does_not_offer_a_lookup_the_model_cannot_make(self):
        self.assertNotIn("Look one up", build_prompt("sql", "brief", task("t"), CAFE))

    def test_question_arms_use_the_vague_question_and_leave_hidden_definitions_out(self):
        brief, gaps = (build_prompt("ask", arm, task("t", hidden=[1]), CAFE) for arm in ("brief", "gaps"))

        for prompt in (brief, gaps):
            self.assertIn("good freshness", prompt)
            self.assertNotIn("newest first", prompt)
            self.assertNotIn("Days since the roast date", prompt)
        self.assertNotIn("defined nowhere you can see", brief)
        self.assertIn("defined nowhere you can see: RAI", gaps)

    def test_no_prompt_holds_answers_labels_or_ids(self):
        for test, arm in (("sql", "none"), ("sql", "all"), ("sql", "brief"), ("ask", "brief"), ("ask", "gaps")):
            prompt = build_prompt(test, arm, task("t", hidden=[1]), CAFE)
            self.assertNotIn("GOLD", prompt)
            self.assertNotIn("SECRET", prompt)
            self.assertNotIn('"id"', prompt)

    def test_an_unknown_arm_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "gaps"):
            build_prompt("sql", "gaps", task("t"), CAFE)


class CollectTests(unittest.TestCase):
    SETUP = {"model": "m", "thinking": False}

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "answers.jsonl"

    def job(self, name, arm="none"):
        return {"test": "sql", "task": name, "arm": arm, "prompt": f"{name} {arm}"}

    def rows(self):
        return [json.loads(line) for line in self.path.read_text().splitlines()]

    def test_saves_each_answer_without_its_prompt(self):
        collect([self.job("t1"), self.job("t2")], lambda prompt: {"answer": prompt.upper()}, self.path, self.SETUP)

        self.assertCountEqual([row["answer"] for row in self.rows()], ["T1 NONE", "T2 NONE"])
        self.assertNotIn("prompt", self.rows()[0])
        self.assertEqual(self.rows()[0]["model"], "m")

    def test_a_second_run_only_asks_what_is_missing(self):
        collect([self.job("t1")], lambda prompt: {"answer": "first"}, self.path, self.SETUP)
        asked = []
        collect([self.job("t1"), self.job("t1", "all")], lambda prompt: asked.append(prompt) or {"answer": "second"},
                self.path, self.SETUP)

        self.assertEqual(asked, ["t1 all"])
        self.assertEqual(len(self.rows()), 2)

    def test_a_failed_call_stops_the_run_and_keeps_earlier_answers(self):
        def answer(prompt):
            if prompt.startswith("t2"):
                raise RuntimeError("rate limit")
            return {"answer": "ok"}

        with self.assertRaisesRegex(RuntimeError, "rate limit"):
            collect([self.job("t1"), self.job("t2")], answer, self.path, self.SETUP, workers=1)
        self.assertEqual([row["task"] for row in self.rows()], ["t1"])

    def test_a_file_never_mixes_two_models(self):
        collect([self.job("t1")], lambda prompt: {"answer": "a"}, self.path, self.SETUP)

        with self.assertRaisesRegex(ValueError, "different model"):
            collect([self.job("t2")], lambda prompt: {"answer": "b"}, self.path, {"model": "other", "thinking": False})

    def test_a_file_never_mixes_two_length_limits(self):
        collect([self.job("t1")], lambda prompt: {"answer": "a"}, self.path, self.SETUP)  # saved before limits were recorded

        with self.assertRaisesRegex(ValueError, "different model or setting"):
            collect([self.job("t2")], lambda prompt: {"answer": "b"}, self.path, {**self.SETUP, "max_tokens": 5})


class ModelAnswerTests(unittest.TestCase):
    def test_thinking_gets_room_to_finish_and_the_answer_is_kept(self):
        reply = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=None), finish_reason="length")],
                                usage=SimpleNamespace(total_tokens=7))
        with patch("llm.chat_completion", return_value=reply) as call, patch("evaluate_knowledge.SECONDS_BETWEEN_CALLS", 0):
            row = model_answer(True)("Why?")

        self.assertEqual(call.call_args.kwargs["max_tokens"], MAX_TOKENS[True])
        self.assertGreaterEqual(MAX_TOKENS[True], 20_000)
        self.assertEqual(call.call_args.kwargs["extra_body"], {"chat_template_kwargs": {"enable_thinking": True}})
        self.assertEqual((row["answer"], row["finish_reason"], row["tokens"]), ("", "length", 7))


def answer_row(name, arm, answer, test="sql"):
    return {"test": test, "task": name, "arm": arm, "answer": answer, "finish_reason": "stop", "tokens": 100}


class ScoreSqlTests(unittest.TestCase):
    def execute(self, database, sql):
        if sql == "BROKEN":
            raise ValueError("no such column")
        return ["bean"], [("wrong",)] if sql == "WRONG" else [("right",)]

    def test_counts_correct_answers_and_lists_tasks_gained_and_lost(self):
        rows = [answer_row("t1", "none", "WRONG"), answer_row("t1", "all", "```sql\nRIGHT\n```"), answer_row("t1", "brief", "BROKEN"),
                answer_row("t2", "none", "RIGHT"), answer_row("t2", "all", "RIGHT"), answer_row("t2", "brief", "WRONG")]
        report = score_sql(rows, {"t1": task("t1"), "t2": task("t2")}, self.execute)

        self.assertEqual({arm: item["correct"] for arm, item in report["arms"].items()}, {"none": 1, "all": 2, "brief": 0})
        self.assertEqual(report["arms"]["brief"]["sql_errors"], 1)
        self.assertEqual(report["comparisons"]["none -> all"]["gained"], ["t1"])
        self.assertEqual(report["comparisons"]["all -> brief"]["lost"], ["t1", "t2"])
        self.assertEqual(report["comparisons"]["all -> brief"]["p_value"], 0.5)

    def test_leaves_out_tasks_whose_reference_query_fails(self):
        broken = {**task("t1"), "sol_sql": ["BROKEN"]}
        report = score_sql([answer_row("t1", arm, "RIGHT") for arm in ("none", "all", "brief")], {"t1": broken}, self.execute)

        self.assertEqual(report["scored"], 0)
        self.assertEqual(list(report["unscored"]), ["t1"])

    def test_leaves_out_tasks_that_some_arm_has_not_answered(self):
        report = score_sql([answer_row("t1", "none", "RIGHT")], {"t1": task("t1")}, self.execute)

        self.assertEqual(report["scored"], 0)
        self.assertIn("answered", report["unscored"]["t1"])


class QuestionTests(unittest.TestCase):
    def test_reads_a_json_list_with_or_without_a_code_fence(self):
        self.assertEqual(read_questions('```json\n["What is RAI?"]\n```'), ["What is RAI?"])
        self.assertEqual(read_questions("[]"), [])

    def test_an_answer_that_is_not_a_list_of_questions_is_unreadable(self):
        self.assertIsNone(read_questions("I would ask about RAI."))
        self.assertIsNone(read_questions('{"question": "RAI?"}'))

    def test_counts_hidden_definitions_asked_about_and_false_alarms(self):
        rows = [answer_row("t1", "brief", '["Which beans?"]', "ask"),
                answer_row("t1", "gaps", '["What does RAI mean?", "Is it the roast age index?"]', "ask"),
                answer_row("t2", "brief", "[]", "ask"), answer_row("t2", "gaps", '["What does QZX mean?"]', "ask")]
        tasks = {"t1": task("t1", hidden=[1]), "t2": {**task("t2"), "amb_user_query": "Rank beans by QZX"}}
        report = score_questions(rows, tasks, {"cafe": CAFE})

        self.assertEqual(report["arms"]["brief"], {"questions": 1, "hidden_definitions": 1, "hidden_asked_about": 0,
                                                   "false_alarm_questions": 0, "unreadable": 0, "cut_off": 0, "tokens": 200})
        self.assertEqual(report["arms"]["gaps"]["hidden_asked_about"], 1)
        self.assertEqual(report["arms"]["gaps"]["questions"], 3)
        self.assertEqual(report["arms"]["gaps"]["false_alarm_questions"], 1)
        self.assertEqual(report["comparisons"]["brief -> gaps"]["gained"], ["t1"])


if __name__ == "__main__":
    unittest.main()
