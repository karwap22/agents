import unittest

from metric_query_plan import compile_metric_plan
from postgres import validate_read_only_sql


METRIC = {"relation": "metric_sample", "columns": {"group_name": "Group", "score": "Numeric score", "flag": "Boolean flag"}}


class MetricQueryPlanTests(unittest.TestCase):
    def test_conditional_counts_keep_zero_groups_and_percent_uses_global_filter(self):
        flag = {"column": "flag", "op": "eq", "value": True}
        sql = compile_metric_plan({
            "select": [{"column": "group_name"}, {"aggregate": "count", "as": "hits", "where": [flag]},
                       {"aggregate": "percent", "as": "share", "round": 2, "where": [flag]}],
            "where": [{"column": "flag", "op": "is_not_null"}],
        }, METRIC)
        self.assertIn('COUNT(*) FILTER (WHERE "flag" = true)', sql)
        self.assertIn('NULLIF(COUNT(*), 0)', sql)
        self.assertIn('WHERE "flag" IS NOT NULL\nGROUP BY "group_name"', sql)
        self.assertEqual(validate_read_only_sql(sql), sql)

    def test_orders_by_unrounded_aggregate(self):
        sql = compile_metric_plan({
            "select": ["group_name", {"aggregate": "max", "column": "score", "as": "best", "round": 2}],
            "order_by": [{"by": "best", "direction": "desc"}], "limit": 5,
        }, METRIC)
        self.assertIn('ROUND((MAX("score"))::numeric, 2)', sql)
        self.assertIn('ORDER BY MAX("score") DESC\nLIMIT 5', sql)

    def test_rejects_unknown_columns_and_arbitrary_sql_fragments(self):
        for plan in (
            {"select": [{"column": "unavailable"}]},
            {"select": [{"aggregate": "COUNT(*)", "as": "hits"}]},
            {"select": [{"column": "score"}], "where": [{"column": "score", "op": "raw", "value": "2"}]},
        ):
            with self.subTest(plan=plan), self.assertRaises(ValueError):
                compile_metric_plan(plan, METRIC)

    def test_filter_text_is_quoted_as_data(self):
        sql = compile_metric_plan({"select": [{"column": "group_name"}],
                                   "where": [{"column": "group_name", "op": "eq", "value": "O'Riley"}]}, METRIC)
        self.assertIn("'O''Riley'", sql)
        self.assertEqual(validate_read_only_sql(sql), sql)


if __name__ == "__main__":
    unittest.main()
