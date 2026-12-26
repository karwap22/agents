import json
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from evaluate_knowledge import model_answer
from evaluate_metric_agreement import DRAFTS, build_jobs, build_prompt, load_cases, read_draft, same_results, score_drafts


def entry(id, name, definition, children=-1):
    return {"id": id, "knowledge": name, "description": "", "definition": definition, "children_knowledge": children}


CAFE = {
    "schema": "CREATE TABLE beans (roasted date)",
    "meanings": '{"cafe|beans|roasted": "Roast date"}',
    "entries": [
        entry(0, "Freshness Score", "10 - Roast Age Index", [1]),
        entry(1, "Roast Age Index", "Days since roast times Decay Weight", [2]),
        entry(2, "Decay Weight", "Dark=2, Light=1"),
        entry(3, "Milk Waste Rate", "Litres thrown away over litres bought."),
    ],
}


def case(name="Freshness Score", **extra):
    return {"database": "cafe", "id": 0, "name": name, "rows": "One row per bag of beans.", "key": "bag_id", "sql": "REFERENCE", **extra}


def drafts(name, *answers):
    return [{"test": "metric", "task": f"cafe: {name}", "arm": f"draft {number}", "answer": answer, "finish_reason": "stop", "tokens": 10}
            for number, answer in enumerate(answers, 1)]


class CasesTests(unittest.TestCase):
    def test_reviewed_formulas_come_first_and_every_case_has_a_query(self):
        cases = load_cases()

        self.assertEqual(len(cases), 30)
        self.assertEqual([("reviewed_relation" in item) for item in cases], [True] * 6 + [False] * 24)
        self.assertEqual(len({(item["database"], item["name"]) for item in cases}), 30)
        self.assertTrue(all(item["sql"].startswith("SELECT ") for item in cases))


class PromptTests(unittest.TestCase):
    def test_holds_the_formula_and_everything_it_builds_on(self):
        prompt = build_prompt(case(note="Count whole days."), CAFE)

        for text in ("Freshness Score", "Days since roast", "Dark=2", "One row per bag of beans.", "Count whole days.",
                     "CREATE TABLE beans", "Roast date", "bag_id"):
            self.assertIn(text, prompt)
        self.assertNotIn("Milk Waste", prompt)

    def test_never_holds_the_answer_key(self):
        self.assertNotIn("REFERENCE", build_prompt(case(), CAFE))

    def test_each_formula_is_drafted_from_one_prompt_several_times(self):
        jobs = build_jobs([case(), case("Other")], 1, {"cafe": CAFE})

        self.assertEqual([job["arm"] for job in jobs], [f"draft {number}" for number in range(1, DRAFTS + 1)])
        self.assertEqual(len({job["prompt"] for job in jobs}), 1)


class DraftTests(unittest.TestCase):
    def test_reads_keys_and_values(self):
        self.assertEqual(read_draft((["bag_id", "value"], [("A1  ", 2), ("B2", None)])), {"A1": 2, "B2": None})

    def test_rejects_results_that_cannot_be_one_value_per_row(self):
        for result in ((["a"], [(1,)]), (["a", "b"], []), (["a", "b"], [(1, 2), (1, 3)]), (["a", "b"], [(None, 2)]),
                       (["a", "b"], [(1, None)])):
            with self.assertRaises(ValueError):
                read_draft(result)

    def test_number_types_do_not_matter_but_values_do(self):
        self.assertTrue(same_results({"A": Decimal("0.85")}, {"A": 0.8500000238}))
        self.assertTrue(same_results({"A": True, "B": None}, {"A": True, "B": None}))
        for other in ({"A": 0.86}, {"A": None}, {"B": 0.85}, {"A": 0.85, "B": 1}, {"A": "0.85"}):
            self.assertFalse(same_results({"A": 0.85}, other))

    def test_a_flag_is_not_a_number(self):
        self.assertFalse(same_results({"A": True}, {"A": 1}))


class ScoreTests(unittest.TestCase):
    def execute(self, database, sql):
        if sql == "BROKEN":
            raise ValueError("no such column")
        return ["bag_id", "value"], [("A", {"REFERENCE": 1, "RIGHT": 1.0, "WRONG": 2, "ODD": 3}[sql])]

    def score(self, *answers):
        return score_drafts(drafts("Freshness Score", *answers), [case()], self.execute)

    def test_keeps_a_formula_when_two_drafts_agree(self):
        report = self.score("BROKEN", "```sql\nRIGHT\n```", "RIGHT")

        self.assertEqual((report["kept"], report["kept_correct"], report["dropped"]), (1, 1, 0))
        self.assertEqual((report["drafts"], report["drafts_correct"], report["drafts_invalid"]), (3, 2, 1))

    def test_agreeing_on_a_wrong_result_counts_against_the_check(self):
        report = self.score("WRONG", "RIGHT", "WRONG")

        self.assertEqual((report["kept"], report["kept_correct"]), (1, 0))
        self.assertEqual(report["kept_wrong_names"], ["cafe: Freshness Score"])

    def test_drops_a_formula_without_agreement_and_says_if_a_draft_was_right(self):
        report = self.score("WRONG", "RIGHT", "ODD")

        self.assertEqual((report["kept"], report["dropped"], report["dropped_with_a_correct_draft"]), (0, 1, 1))

    def test_an_answer_key_that_fails_is_an_error(self):
        with self.assertRaises(ValueError):
            score_drafts(drafts("Freshness Score", "RIGHT", "RIGHT", "RIGHT"), [case(sql="BROKEN")], self.execute)

    def test_leaves_out_formulas_without_every_draft(self):
        report = self.score("RIGHT", "RIGHT")

        self.assertEqual((report["formulas"], report["incomplete"]), (0, ["cafe: Freshness Score"]))


class TemperatureTests(unittest.TestCase):
    def test_drafts_can_be_sampled(self):
        reply = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="x"), finish_reason="stop")],
                                usage=SimpleNamespace(total_tokens=1))
        with patch("llm.chat_completion", return_value=reply) as call, patch("evaluate_knowledge.SECONDS_BETWEEN_CALLS", 0):
            model_answer(True)("a")
            model_answer(True, temperature=0.7)("a")

        self.assertEqual([item.kwargs["temperature"] for item in call.call_args_list], [0, 0.7])


if __name__ == "__main__":
    unittest.main()
