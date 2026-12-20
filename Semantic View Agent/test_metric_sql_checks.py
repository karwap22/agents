import importlib.util
import unittest

from metric_sql_checks import check_metric_sql, validate_requirements


@unittest.skipUnless(importlib.util.find_spec("sqlglot"), "install optional sqlglot for SQL checks")
class MetricSQLChecksTests(unittest.TestCase):
    def setUp(self):
        self.metric = {"relation": "scores", "columns": {"team": "Team", "score": "Score"}}
        self.requirements = validate_requirements({"outputs": ["team", None], "group_by": ["team"],
                                                  "where": [{"column": "score", "op": "gt", "value": 0}]}, self.metric)

    def test_accepts_aliases_count_star_and_positional_grouping(self):
        sql = 'SELECT s.team AS t, COUNT(*) FROM scores s WHERE s.score > 0 GROUP BY 1'
        self.assertEqual(check_metric_sql(sql, self.requirements, self.metric)["status"], "passed")

    def test_catches_output_order_wrong_group_and_or_filter(self):
        sql = 'SELECT COUNT(*), score FROM scores WHERE score > 0 OR team IS NULL GROUP BY score'
        result = check_metric_sql(sql, self.requirements, self.metric)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(len(result["issues"]), 3)

    def test_cte_is_reported_inconclusive(self):
        result = check_metric_sql('WITH x AS (SELECT * FROM scores) SELECT team, COUNT(*) FROM x GROUP BY team',
                                  self.requirements, self.metric)
        self.assertEqual(result, {"status": "inconclusive", "issues": []})


if __name__ == "__main__":
    unittest.main()
