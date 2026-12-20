import unittest
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from evaluate_crypto import (
    add_column_meanings, build_semantic_context, extract_sql, keyword_requests, recency_requests, results_match,
    run_variant, select_tasks, task_knowledge,
)


class CryptoEvaluatorTests(unittest.TestCase):
    @patch("evaluate_crypto.execute_sql", return_value=(["value"], [(1,)]))
    @patch("evaluate_crypto.generate_sql", return_value="SELECT 1")
    def test_recency_rejection_repairs_shared_candidate_before_execution(self, generate, execute):
        request = {"question": "Select the latest reading."}
        attempts = run_variant(
            request, (["value"], [(1,)]), {}, strengthened=True,
            recency_checker=lambda sql: "Select one global reading first." if sql == "SELECT 2" else None,
            replay=["SELECT 2"],
        )
        generate.assert_called_once_with(request, True, {
            "previous_sql": "SELECT 2", "source": "recency_check", "message": "Select one global reading first.",
        })
        execute.assert_called_once_with("SELECT 1")
        self.assertEqual([attempt["recency_check"] for attempt in attempts], ["failed", "passed"])
        self.assertTrue(attempts[-1]["correct"])

    def test_recency_arm_changes_only_the_note(self):
        baseline = {"question": "Find the latest reading.", "raw_schema": [], "field_highlights": []}
        note = {"scope": "One row globally", "ordering": "Recorded time"}
        arms = recency_requests(baseline, note)
        self.assertEqual(arms["without_note"], {**baseline, "recency_note": None})
        self.assertEqual(arms["with_note"], {**arms["without_note"], "recency_note": note})
        controls = recency_requests(baseline, None)
        self.assertEqual(controls["without_note"], controls["with_note"])

    def test_join_variant_only_adds_declared_paths_between_matched_tables(self):
        def table(name, columns, *foreign_keys):
            return {
                "name": f"public.{name}",
                "columns": [{"name": column} for column in columns],
                "foreign_keys": [{"column_name": column, "references": target} for column, target in foreign_keys],
            }

        schema = [
            table("plants", ["id"]),
            table("panels", ["id", "plant_id"], ("plant_id", "public.plants.id")),
            table("readings", ["payload", "panel_id"], ("panel_id", "public.panels.id")),
            table("notes", ["plant_id"], ("plant_id", "public.plants.id")),
        ]
        catalog = {
            ("public.plants", "id"): "plant identifier",
            ("public.readings", "payload", "irradiance", 0): "solar irradiance measurement",
            ("public.notes", "plant_id"): "comment author reference",
        }
        request = {"question": "solar irradiance by plant", "raw_schema": schema}
        keyword, joined = keyword_requests(request, schema, catalog)

        self.assertEqual(keyword, {**joined, "join_highlights": []})
        self.assertEqual(joined["join_highlights"], [
            {"from": "public.panels.plant_id", "to": "public.plants.id"},
            {"from": "public.readings.panel_id", "to": "public.panels.id"},
        ])
        self.assertIn({"table": "public.readings", "column": "payload", "path": ["irradiance", 0]},
                      joined["field_highlights"])

    def test_selects_one_easy_and_one_challenging_crypto_query(self):
        rows = [
            {"instance_id": "other", "selected_database": "news", "category": "Query", "difficulty_tier": "Easy"},
            {"instance_id": "hard", "selected_database": "crypto", "category": "Query", "difficulty_tier": "Challenging"},
            {"instance_id": "easy", "selected_database": "crypto", "category": "Query", "difficulty_tier": "Easy"},
        ]
        self.assertEqual([row["instance_id"] for row in select_tasks(rows)], ["easy", "hard"])
        self.assertEqual([row["instance_id"] for row in select_tasks(rows, all_queries=True)], ["hard", "easy"])

    def test_extracts_fenced_sql(self):
        self.assertEqual(extract_sql("```sql\nSELECT 1;\n```"), "SELECT 1;")

    def test_compares_normalized_results_with_optional_order(self):
        left = (["value"], [(Decimal("1.001"),), (Decimal("2.004"),)])
        right = (["answer"], [(2.0,), (1.0,)])
        self.assertFalse(results_match(left, right, {"decimal": -1}))
        self.assertTrue(results_match(left, right, {"decimal": 2}))
        self.assertFalse(results_match(left, right, {"decimal": 2, "order": True}))

    def test_result_comparison_counts_duplicates_and_checks_empty_width(self):
        one = (["value"], [(1,)])
        two = (["value"], [(1,), (1,)])
        self.assertFalse(results_match(one, two, {}))
        self.assertTrue(results_match(one, two, {"distinct": True}))
        self.assertTrue(results_match((["a"], []), (["b"], []), {}))
        self.assertFalse(results_match((["a"], []), (["b", "b"], []), {}))
        self.assertFalse(results_match(
            (["a"], [(datetime(2026, 1, 1, 1),)]),
            (["a"], [(datetime(2026, 1, 1, 2),)]),
            {},
        ))

    @patch("evaluate_crypto.execute_sql")
    @patch("evaluate_crypto.generate_sql", side_effect=["SELECT missing", "SELECT 1"])
    def test_strengthened_repairs_binding_error_once_and_keeps_both_attempts(self, generate, execute):
        cause = Exception()
        cause.sqlstate = "42703"
        cause.diag = SimpleNamespace(message_primary='column "missing" does not exist', statement_position="8")
        error = ValueError("Private execution details")
        error.__cause__ = cause
        gold = (["value"], [(1,)])
        execute.side_effect = [error, gold]
        request = {"question": "Return one.", "semantic_context": {"tables": []}}

        attempts = run_variant(request, gold, {}, strengthened=True)

        self.assertEqual([attempt["sql"] for attempt in attempts], ["SELECT missing", "SELECT 1"])
        self.assertEqual([attempt["correct"] for attempt in attempts], [False, True])
        self.assertEqual(generate.call_args.args, (request, True, {
            "previous_sql": "SELECT missing",
            "sqlstate": "42703",
            "message": 'column "missing" does not exist',
            "position": "8",
        }))

    @patch("evaluate_crypto.execute_sql", return_value=(["value"], [(2,)]))
    @patch("evaluate_crypto.generate_sql", return_value="SELECT 2")
    def test_successful_but_incorrect_result_has_no_gold_driven_retry(self, generate, execute):
        attempts = run_variant({"question": "Return one."}, (["value"], [(1,)]), {}, strengthened=True)
        self.assertTrue(attempts[0]["executed"])
        self.assertFalse(attempts[0]["correct"])
        generate.assert_called_once()

    @patch("semantic_context.generate_table_context")
    def test_invalid_table_context_is_reported_without_losing_other_tables(self, generate):
        valid = {
            "table": "public.valid", "description": "Example table", "grain": "One row per reading",
            "dimensions": [], "measures": [], "time_dimensions": [], "confidence": "medium",
        }
        generate.side_effect = [ValueError("Unknown column"), {**valid, "jsonb_fields": [{"path": ["text"]}]}]
        context, omissions = build_semantic_context([{"name": "public.invalid"}, {"name": "public.valid"}])
        self.assertEqual(context, {"tables": [valid]})
        self.assertEqual(omissions, {"public.invalid": "Unknown column"})

    def test_adds_column_meanings_without_mutating_raw_metadata(self):
        raw = [{"name": "public.orders", "columns": [{"name": "amount", "description": ""}]}]
        enriched = add_column_meanings(raw, {"crypto|orders|amount": "Order amount."})
        self.assertEqual(enriched[0]["columns"][0]["description"], "Order amount.")
        self.assertEqual(raw[0]["columns"][0]["description"], "")

    def test_selects_required_knowledge_and_children(self):
        task = {"external_knowledge": [2]}
        knowledge = [
            {"id": 1, "knowledge": "Unneeded", "description": "u", "definition": "u", "children_knowledge": -1},
            {"id": 2, "knowledge": "Required", "description": "r", "definition": "r", "children_knowledge": [3]},
            {"id": 3, "knowledge": "Dependency", "description": "d", "definition": "d", "children_knowledge": -1},
        ]
        self.assertEqual([item["id"] for item in task_knowledge(task, knowledge)], [2, 3])


if __name__ == "__main__":
    unittest.main()
