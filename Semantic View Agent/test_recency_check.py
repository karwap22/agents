import importlib.util
import unittest


@unittest.skipUnless(importlib.util.find_spec("sqlglot"), "install optional sqlglot for recency checks")
class GlobalLatestTests(unittest.TestCase):
    def setUp(self):
        from recency_check import global_latest_issue

        self.check = global_latest_issue
        self.schema = {
            "marketstats": {"id": "int", "volmeter": "numeric", "mdlink": "int"},
            "risk": {"id": "int"},
            "snapshot": {"payload": "jsonb"},
        }
        self.contract = {"table": "marketstats", "value": "volmeter", "order_by": ["id"]}

    def test_accepts_used_global_selection_with_ordering(self):
        sql = "WITH v AS (SELECT volmeter FROM marketstats ORDER BY id DESC LIMIT 1) SELECT * FROM risk CROSS JOIN v"
        self.assertIsNone(self.check(sql, self.schema, self.contract))
        scalar = "SELECT (SELECT volmeter FROM marketstats ORDER BY id DESC LIMIT 1) FROM risk"
        self.assertIsNone(self.check(scalar, self.schema, self.contract))

    def test_rejects_final_limit_correlated_limit_wrong_clock_and_unused_cte(self):
        for query in (
            "SELECT volmeter FROM marketstats CROSS JOIN risk ORDER BY marketstats.id DESC LIMIT 1",
            "SELECT (SELECT volmeter FROM marketstats WHERE id=risk.id ORDER BY id DESC LIMIT 1) FROM risk",
            "SELECT volmeter FROM marketstats ORDER BY volmeter DESC LIMIT 1",
            "WITH v AS (SELECT volmeter FROM marketstats ORDER BY id DESC LIMIT 1) SELECT * FROM risk",
            "SELECT volmeter FROM marketstats ORDER BY id DESC LIMIT 1 OFFSET 1",
        ):
            with self.subTest(query=query):
                self.assertIsNotNone(self.check(query, self.schema, self.contract))

    def test_accepts_documented_json_path_through_ordering_alias(self):
        contract = {"table": "snapshot", "value": "payload", "order_by": ["payload", "metadata", "timetrack"]}
        sql = "SELECT (payload->'metadata'->>'timetrack')::timestamp AS recorded FROM snapshot ORDER BY recorded DESC LIMIT 1"
        self.assertIsNone(self.check(sql, self.schema, contract))

    def test_max_requires_unique_order_key_and_a_global_filter(self):
        contract = {**self.contract, "unique_order": True}
        sql = "SELECT volmeter FROM marketstats WHERE id = (SELECT MAX(id) FROM marketstats)"
        self.assertIsNone(self.check(sql, self.schema, contract))
        self.assertIsNotNone(self.check(sql, self.schema, self.contract))
        self.assertIsNotNone(self.check(sql + " OR volmeter > 100", self.schema, contract))


if __name__ == "__main__":
    unittest.main()
