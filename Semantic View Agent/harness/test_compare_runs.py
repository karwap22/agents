import json
import tempfile
import unittest
from pathlib import Path

from harness.compare_runs import compare, load_run


def row(task, phase1, phase2=False, actions=(), used=5):
    return {"original_data": {"instance_id": task, "selected_database": "cafe", "category": "Query"},
            "phase1_completed": phase1, "phase2_completed": phase2, "total_budget": 20, "remaining_budget": 20 - used,
            "interaction_history": [{"action": action, "observation": seen} for action, seen in actions]}


class CompareTests(unittest.TestCase):
    def test_lists_tasks_gained_and_lost_not_just_totals(self):
        before = [row("t1", True), row("t2", False), row("t3", False), row("t4", True, True)]
        after = [row("t1", False), row("t2", True), row("t3", False), row("t4", True)]
        result = compare(before, after)

        self.assertEqual(result["phase1"]["gained"], ["t2"])
        self.assertEqual(result["phase1"]["lost"], ["t1"])
        self.assertEqual((result["phase1"]["passed_both"], result["phase1"]["failed_both"]), (1, 1))
        self.assertEqual(result["phase2"]["lost"], ["t4"])

    def test_p_value_is_the_exact_two_sided_sign_test(self):
        before = [row(f"t{n}", False) for n in range(6)]

        self.assertEqual(compare(before, [row(f"t{n}", True) for n in range(6)])["phase1"]["p_value"], 0.0312)
        self.assertEqual(compare(before, before)["phase1"]["p_value"], 1.0)

    def test_summarizes_how_each_run_behaved(self):
        actions = [("ask('Which one?')", "That one."), ("get_knowledge_definition('X')", "{}"),
                   ("submit('SELECT')", "Error executing SQL"), ("submit('SELECT 1')", "wrong")]
        result = compare([row("t1", False)], [row("t1", False, actions=actions, used=9)])

        self.assertEqual(result["after"]["per_task"], {"questions": 1.0, "definition_lookups": 1.0, "submissions": 2.0,
                                                       "submissions_with_sql_errors": 1.0, "budget_used": 9.0})
        self.assertEqual(result["before"]["per_task"]["questions"], 0.0)
        self.assertEqual(result["after"]["score"]["reward"], 0)

    def test_runs_must_cover_the_same_tasks(self):
        with self.assertRaisesRegex(ValueError, "same tasks"):
            compare([row("t1", True)], [row("t2", True)])

    def test_a_repeated_task_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "more than once"):
            compare([row("t1", True), row("t1", True)], [row("t1", True)])


class LoadRunTests(unittest.TestCase):
    def test_adds_up_the_agents_tokens_from_the_raw_turns(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "results.jsonl"
            path.write_text(json.dumps(row("t1", True)) + "\n")
            for turn, tokens in ((1, 100), (2, 250)):
                usage = {"id": 0, "token_usage": {"total_tokens": tokens}}
                Path(f"{path}.agent_raw_turn_{turn}.jsonl").write_text(json.dumps(usage) + "\n")
            rows, tokens = load_run(path)

        self.assertEqual((len(rows), tokens), (1, 350))


if __name__ == "__main__":
    unittest.main()
