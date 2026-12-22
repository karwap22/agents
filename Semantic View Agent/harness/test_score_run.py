import unittest

from harness.score_run import score


def row(db, category, phase1, phase2):
    return {"original_data": {"selected_database": db, "category": category},
            "phase1_completed": phase1, "phase2_completed": phase2, "last_reward": 0}


class ScoreTests(unittest.TestCase):
    def test_rewards_come_from_phase_flags_not_the_last_reward(self):
        result = score([row("crypto", "Query", True, False), row("crypto", "Query", True, True),
                        row("solar", "Management", False, False)])

        self.assertEqual(result["overall"], {"tasks": 3, "phase1_passed": 2, "phase2_passed": 1,
                                             "reward": 1.7, "normalized_reward": 56.67})

    def test_breaks_results_down_by_category_and_database(self):
        result = score([row("crypto", "Query", True, False), row("solar", "Management", True, True)])

        self.assertEqual(result["by_category"]["Query"]["reward"], 0.7)
        self.assertEqual(result["by_category"]["Management"]["reward"], 1.0)
        self.assertEqual(result["by_database"]["solar"]["phase2_passed"], 1)

    def test_phase_two_without_phase_one_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "phase 2 without phase 1"):
            score([row("crypto", "Query", False, True)])

    def test_an_empty_run_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "no tasks"):
            score([])


if __name__ == "__main__":
    unittest.main()
