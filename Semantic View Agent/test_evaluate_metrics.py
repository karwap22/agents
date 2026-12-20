import importlib.util
import unittest
from unittest.mock import patch
import json

from evaluate_metrics import attach_relations, metric_requests
from evaluate_metric_builder import compare_draft, draft_metric, metric_builder_request, validate_draft_rows


METRIC = {"name": "Test metric", "key": "id", "relation": "metric_sample", "grain": "One row per ID",
          "formula": "Constant test score", "sql": "SELECT 1 AS id, 2 AS score", "columns": {"id": "ID", "score": "Score"}}


class EvaluateMetricsTests(unittest.TestCase):
    def test_metric_rows_reject_duplicate_keys_and_null_keys(self):
        for rows in ([(1, 2), (1, 3)], [(None, 2)], []):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                validate_draft_rows((["id", "score"], rows), METRIC)

    @patch("evaluate_metric_builder.execute_sql")
    def test_draft_repairs_interface_without_reference_result_feedback(self, execute):
        from unittest.mock import Mock

        execute.side_effect = [(["id", "wrong"], [(1, 2)]), (["id", "score"], [(1, 2)])]
        generate = Mock(return_value=json.dumps({"sql": "SELECT 1 AS id, 2 AS score"}))
        attempts, candidate = draft_metric({"interface": {"columns": METRIC["columns"]}}, METRIC, generate)
        self.assertEqual(len(attempts), 2)
        self.assertTrue(attempts[-1]["validated"])
        self.assertEqual(candidate, (["id", "score"], [(1, 2)]))
        self.assertIn("named columns", generate.call_args.args[0][-1]["content"])

    def test_metric_builder_sees_interface_without_reviewed_sql(self):
        request = metric_builder_request({"raw_schema": []}, METRIC, [{"definition": "Test definition"}])
        self.assertEqual(set(request["interface"]), {"name", "grain", "key", "columns"})
        self.assertEqual(request["public_metric_definitions"], [{"definition": "Test definition"}])

    def test_compare_draft_aligns_named_columns_and_rejects_changed_results(self):
        reviewed = (["id", "score"], [(1, 2)])
        self.assertTrue(compare_draft((["score", "id"], [(2, 1)]), reviewed)["matches_reviewed"])
        self.assertFalse(compare_draft((["id", "score"], [(1, 3)]), reviewed)["matches_reviewed"])
        self.assertFalse(compare_draft((["id", "id"], [(1, 2)]), reviewed)["interface_matches"])

    def test_arms_hold_the_baseline_and_reviewed_definitions_constant(self):
        common = {"question": "Show the Test metric scores.", "raw_schema": [], "available_knowledge": []}
        arms = metric_requests(common, [METRIC])
        self.assertEqual(arms["current"], {**common, "metric_definitions": [], "metric_relations": []})
        self.assertEqual(arms["executable"]["required_metric_relation"], "metric_sample")
        self.assertEqual(arms["reviewed"]["metric_definitions"], arms["executable"]["metric_definitions"])
        self.assertNotIn("sql", arms["reviewed"]["metric_definitions"][0])
        unrelated = metric_requests({**common, "question": "Count rows."}, [METRIC])
        self.assertEqual(unrelated["reviewed"], unrelated["executable"])

    @unittest.skipUnless(importlib.util.find_spec("sqlglot"), "install optional sqlglot for metric attachment")
    def test_prepends_metric_to_used_cte_and_skips_unused_cte(self):
        sql = "WITH scores AS (SELECT score FROM metric_sample) SELECT score FROM scores ORDER BY score"
        compiled, used = attach_relations(sql, [METRIC])
        self.assertEqual(used, ["metric_sample"])
        self.assertTrue(compiled.startswith("WITH metric_sample AS"))
        self.assertTrue(compiled.endswith("ORDER BY score"))
        raw = "WITH unused AS (SELECT score FROM metric_sample) SELECT 1"
        self.assertEqual(attach_relations(raw, [METRIC]), (raw, []))

    @unittest.skipUnless(importlib.util.find_spec("sqlglot"), "install optional sqlglot for metric attachment")
    def test_required_relation_cannot_be_bypassed_or_joined_to_raw_tables(self):
        for sql in ("SELECT 1", "SELECT * FROM metric_sample CROSS JOIN public.raw_input",
                    "WITH unused AS (SELECT score FROM metric_sample) SELECT 1"):
            with self.subTest(sql=sql), self.assertRaises(ValueError):
                attach_relations(sql, [METRIC], required="metric_sample")
        self.assertEqual(attach_relations("SELECT score FROM metric_sample", [METRIC], required="metric_sample")[1],
                         ["metric_sample"])

    @unittest.skipUnless(importlib.util.find_spec("sqlglot"), "install optional sqlglot for metric attachment")
    def test_cannot_replace_reviewed_metric_by_shadowing_its_name(self):
        with self.assertRaises(ValueError):
            attach_relations("WITH metric_sample AS (SELECT 0 AS score) SELECT score FROM metric_sample", [METRIC])


if __name__ == "__main__":
    unittest.main()
