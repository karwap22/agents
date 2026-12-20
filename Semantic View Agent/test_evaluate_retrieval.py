import importlib.util
import unittest

from evaluate_retrieval import hybrid_ranking, keyword_ranking, measure_retrieval, required_fields


class RetrievalTests(unittest.TestCase):
    def test_keyword_keeps_exact_field_name(self):
        documents = ["notionsum order notional quantity", "possum position notional value"]
        self.assertEqual(keyword_ranking("show possum", documents), [1])

    def test_hybrid_rewards_agreement_and_keeps_evidence_from_either_ranker(self):
        self.assertEqual(hybrid_ranking([0, 1], [2, 1]), [1, 0, 2])
        scores = measure_retrieval([("market", "price")] * 10, {("market", "price"), ("market", "time")})
        self.assertEqual(scores[10], {"found": 1, "all_found": False})

    @unittest.skipUnless(importlib.util.find_spec("sqlglot"), "install optional sqlglot for reference checks")
    def test_reference_resolves_nested_field_through_cte_with_join_keys(self):
        sql = """
            WITH exposures AS (
                SELECT order_id, payload->'position' AS position FROM risks
            )
            SELECT (e.position->>'size')::numeric
            FROM exposures e JOIN orders o ON e.order_id = o.id
        """
        schema = {"risks": {"payload": "jsonb", "order_id": "int"}, "orders": {"id": "int"}}
        self.assertEqual(required_fields(sql, schema), {
            ("risks", "payload", "position", "size"), ("risks", "order_id"), ("orders", "id"),
        })

    @unittest.skipUnless(importlib.util.find_spec("sqlglot"), "install optional sqlglot for reference checks")
    def test_reference_keeps_json_array_indexes(self):
        self.assertEqual(
            required_fields("SELECT payload->'readings'->>1 FROM sensors", {"sensors": {"payload": "jsonb"}}),
            {("sensors", "payload", "readings", 1)},
        )


if __name__ == "__main__":
    unittest.main()
