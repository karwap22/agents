import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from evaluate_formula_layer import (
    TRIES, answer_questions, attach, build_formulas, check_formula, draft_prompt, formulas_for, halves, in_layers, question_prompt,
    relation_name, score_answers, without,
)


def entry(id, name, definition, children=-1, type="calculation_knowledge"):
    return {"id": id, "knowledge": name, "description": "", "definition": definition, "children_knowledge": children, "type": type}


ENTRIES = [
    entry(0, "Freshness Score (FS)", "10 - RAI", [1]),
    entry(1, "Roast Age Index (RAI)", "Days since roast times Decay Weight", [2]),
    entry(2, "Decay Weight", "Dark=2, Light=1", type="value_illustration"),
    entry(3, "Milk Waste Rate", "Litres thrown away over litres bought."),
]
CAFE = {"schema": "CREATE TABLE beans (id int, roasted date)", "meanings": "{}", "entries": ENTRIES}


def task(name, query="List beans by FS."):
    return {"instance_id": name, "selected_database": "cafe", "category": "Query", "query": query,
            "conditions": {}, "sol_sql": ["GOLD"]}


def built(id, name, sql, columns=("id", "value"), rows="One row per bag."):
    return {"id": id, "name": name, "relation": relation_name(name), "sql": sql, "columns": list(columns), "rows": rows}


RAI = built(1, "Roast Age Index (RAI)", "SELECT id, 1 AS value FROM beans")
FS = built(0, "Freshness Score (FS)", "SELECT id, 10 - value AS value FROM metric_roast_age_index -- done")


class SelectionTests(unittest.TestCase):
    def test_uses_formulas_the_question_names_and_those_they_build_on(self):
        self.assertEqual(formulas_for(task("t"), ENTRIES), [0, 1])
        self.assertEqual(formulas_for(task("t", "How old are the beans?"), ENTRIES), [])

    def test_simple_formulas_come_before_those_that_use_them(self):
        self.assertEqual(in_layers([0, 1, 3], ENTRIES), [[1, 3], [0]])

    def test_a_loop_between_formulas_does_not_hang(self):
        loop = [entry(0, "A", "B", [1]), entry(1, "B", "A", [0])]

        self.assertEqual(sorted(sum(in_layers([0, 1], loop), [])), [0, 1])

    def test_a_skipped_formula_is_left_out_and_must_exist(self):
        self.assertEqual(without({"cafe": [0, 1], "bar": [1]}, ["cafe: 1"]), {"cafe": [0], "bar": [1]})
        with self.assertRaisesRegex(ValueError, "cafe: 7"):
            without({"cafe": [0, 1]}, ["cafe: 7"])

    def test_halves_cover_every_database_not_used_before(self):
        first, second = halves()

        self.assertEqual((len(first), len(second)), (8, 7))
        self.assertFalse({"crypto", "solar", "museum"} & {*first, *second})
        self.assertFalse(set(first) & set(second))


class AttachTests(unittest.TestCase):
    def test_leaves_a_query_without_formulas_alone(self):
        self.assertEqual(attach("SELECT 1", [RAI, FS]), "SELECT 1")

    def test_adds_a_formula_and_what_it_uses_in_order(self):
        sql = attach("SELECT * FROM metric_freshness_score", [RAI, FS])

        self.assertLess(sql.index("metric_roast_age_index AS ("), sql.index("metric_freshness_score AS ("))
        self.assertIn("-- done\n)", sql)
        self.assertTrue(sql.endswith("SELECT * FROM metric_freshness_score"))

    def test_joins_an_existing_with_clause(self):
        sql = attach("-- why\nWITH RECURSIVE x AS (SELECT * FROM metric_roast_age_index) SELECT * FROM x;", [RAI, FS])

        self.assertEqual(sql.upper().count("WITH "), 1)
        self.assertTrue(sql.startswith("WITH RECURSIVE metric_roast_age_index AS ("))
        self.assertNotIn("metric_freshness_score", sql)


class CheckTests(unittest.TestCase):
    def check(self, columns, rows, sql="SELECT"):
        return check_formula(sql, lambda sql: (columns, rows))

    def test_accepts_one_value_per_key(self):
        self.assertEqual(self.check(["id", "plant", "value"], [(1, 7, Decimal(2)), (2, 7, None)])[1], ["id", "plant", "value"])

    def test_rejects_results_that_are_not(self):
        for columns, rows in ((["value"], [(1,)]), (["id", "score"], [(1, 2)]), (["id", "value"], []),
                              (["id", "value"], [(1, 2), (1, 3)]), (["id", "value"], [(1, None)]),
                              (["id", "id", "value"], [(1, 1, 2)])):
            with self.assertRaises(ValueError):
                self.check(columns, rows)

    def test_floating_point_values_become_numeric_so_that_round_works(self):
        sql, _ = self.check(["id", "value"], [(1, 0.5)], "SELECT id, value FROM x")

        self.assertIn("value::numeric AS value", sql)


class PromptTests(unittest.TestCase):
    def test_a_draft_sees_definitions_and_the_formulas_already_built(self):
        prompt = draft_prompt(ENTRIES[0], CAFE, [RAI], [])

        for text in ("10 - RAI", "Dark=2", "metric_roast_age_index", "One row per bag.", "CREATE TABLE beans"):
            self.assertIn(text, prompt)
        self.assertNotIn("Milk Waste", prompt)

    def test_a_retry_shows_the_failed_query_and_its_error(self):
        prompt = draft_prompt(ENTRIES[1], CAFE, [], [("SELECT nope", "no such column")])

        self.assertIn("SELECT nope", prompt)
        self.assertIn("no such column", prompt)

    def test_a_question_adds_formulas_to_the_brief_and_nothing_secret(self):
        prompt = question_prompt(task("t"), CAFE, [RAI], None)

        self.assertIn("metric_roast_age_index", prompt)
        self.assertIn("10 - RAI", prompt)
        self.assertNotIn("GOLD", prompt)
        self.assertNotIn("SELECT id, 1 AS value", prompt)

    def test_without_formulas_it_is_the_brief_prompt(self):
        from evaluate_knowledge import build_prompt

        self.assertEqual(question_prompt(task("t"), CAFE, [], None), build_prompt("sql", "brief", task("t"), CAFE))


class RunTests(unittest.TestCase):
    SETUP = {"model": "m"}

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "answers.jsonl"
        self.prompts = []

    def model(self, *replies):
        replies = iter(replies)

        def answer(prompt):
            self.prompts.append(prompt)
            return {"answer": next(replies), "finish_reason": "stop", "tokens": 1}
        return answer

    def execute(self, database, sql):
        if "BROKEN" in sql:
            raise ValueError("syntax error\nLINE 1")
        return ["id", "value"], [(1, 2)]

    def build(self, answer, max_calls=99):
        return build_formulas({"cafe": [0, 1]}, {"cafe": CAFE}, answer, self.execute, self.path, self.SETUP, max_calls, workers=1)

    def test_retries_a_failed_draft_then_builds_on_it(self):
        report = self.build(self.model("-- rows: bags\nBROKEN", "-- rows: One row per bag.\nSELECT 1", "SELECT 2"))

        self.assertEqual([item["id"] for item in report["cafe"]], [1, 0])
        self.assertEqual(report["cafe"][0]["rows"], "One row per bag.")
        self.assertIn("syntax error", self.prompts[1])
        self.assertIn("metric_roast_age_index", self.prompts[2])

    def test_gives_up_after_the_last_try_and_carries_on(self):
        report = self.build(self.model(*["BROKEN"] * TRIES, "SELECT 2"))

        self.assertEqual([item["id"] for item in report["cafe"]], [0])

    def test_a_second_run_asks_nothing_again(self):
        first = self.build(self.model("SELECT 1", "SELECT 2"))

        self.assertEqual(self.build(self.model()), first)

    def test_stops_before_going_over_the_call_limit(self):
        with self.assertRaisesRegex(RuntimeError, "limit"):
            self.build(self.model("SELECT 1", "SELECT 2"), max_calls=1)
        self.assertEqual(len(self.path.read_text().splitlines()), 1)

    def test_a_lower_limit_on_a_later_run_asks_nothing(self):
        self.path.write_text("".join(json.dumps({"test": "formula", "task": f"cafe: {n}", "arm": "old", "model": "m"}) + "\n" for n in range(3)))
        with self.assertRaisesRegex(RuntimeError, "limit"):
            build_formulas({"cafe": [1, 3]}, {"cafe": CAFE}, self.model("SELECT 1", "SELECT 2"), self.execute, self.path, self.SETUP, 2)
        self.assertEqual(self.prompts, [])

    def test_questions_get_one_retry_in_both_setups_and_skip_unchanged_prompts(self):
        tasks = [task("t1"), task("t2", "Rank by Milk Waste Rate.")]
        briefs = {"t1": "BROKEN", "t2": "SELECT 1"}
        answers = answer_questions(tasks, {"cafe": CAFE}, {"cafe": [RAI]}, briefs, self.model("BROKEN", "SELECT 3", "SELECT 4"),
                                   self.execute, self.path, self.SETUP, 99, workers=1)

        self.assertEqual(answers["t2"], dict.fromkeys(("brief", "formulas", "brief+retry", "formulas+retry"), "SELECT 1"))
        self.assertEqual(answers["t1"]["formulas"], "BROKEN")
        self.assertEqual({answers["t1"]["brief+retry"], answers["t1"]["formulas+retry"]}, {"SELECT 3", "SELECT 4"})


class ScoreTests(unittest.TestCase):
    def execute(self, database, sql):
        if "BROKEN" in sql:
            raise ValueError("no")
        return ["x"], [("right" if "GOLD" in sql or "RIGHT" in sql or "metric_roast" in sql else "wrong",)]

    def test_compares_setups_on_the_same_tasks(self):
        answers = {"t1": {"brief": "WRONG", "formulas": "SELECT * FROM metric_roast_age_index", "brief+retry": "WRONG",
                          "formulas+retry": "SELECT * FROM metric_roast_age_index"},
                   "t2": {"brief": "RIGHT", "formulas": "BROKEN", "brief+retry": "RIGHT", "formulas+retry": "RIGHT"}}
        report = score_answers(answers, {"t1": task("t1"), "t2": task("t2")}, {"cafe": [RAI]}, self.execute)

        self.assertEqual({arm: item["correct"] for arm, item in report["arms"].items()},
                         {"brief": 1, "formulas": 1, "brief+retry": 1, "formulas+retry": 2})
        self.assertEqual(report["comparisons"]["brief -> formulas"]["gained"], ["t1"])
        self.assertEqual(report["comparisons"]["brief -> formulas"]["lost"], ["t2"])
        self.assertEqual(report["arms"]["formulas"]["sql_errors"], 1)
        self.assertEqual(report["used_a_formula"], {"tasks": 1, "correct": 1})


if __name__ == "__main__":
    unittest.main()
