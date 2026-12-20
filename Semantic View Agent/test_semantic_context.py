import json
import unittest
from unittest.mock import patch

from semantic_context import generate_table_context, jsonb_fields, validate_table_context


METADATA = {
    "name": "public.invoice",
    "columns": [
        {"name": "invoice_id", "type": "integer"},
        {"name": "total", "type": "numeric"},
        {"name": "invoice_date", "type": "date"},
    ],
    "primary_key": ["invoice_id"],
    "foreign_keys": [],
}


class SemanticContextTests(unittest.TestCase):
    def test_builds_sourced_jsonb_fields_with_postgres_expressions(self):
        metadata = {
            **METADATA,
            "columns": [
                *METADATA["columns"],
                {
                    "name": "risk_margin_profile",
                    "type": "jsonb",
                    "description": {
                        "column_meaning": "Risk details.",
                        "fields_meaning": {
                            "position": {
                                "possum": "A DECIMAL(12,3) notional value of position.",
                                "posedge": "An enum for position direction.",
                            },
                            "readings": ["NUMERIC(6,2) measured irradiance."],
                        },
                    },
                },
            ],
        }

        fields = jsonb_fields(metadata)

        self.assertEqual(fields[0]["path"], ["position", "possum"])
        self.assertEqual(
            fields[0]["sql_expression"],
            '("risk_margin_profile"->\'position\'->>\'possum\')::numeric',
        )
        self.assertEqual(
            fields[0]["source"],
            "public.invoice.risk_margin_profile.description.fields_meaning.position.possum",
        )
        self.assertEqual(fields[0]["confidence"], "high")
        self.assertEqual(fields[1]["value_type"], "text")
        self.assertEqual(
            fields[1]["sql_expression"],
            '"risk_margin_profile"->\'position\'->>\'posedge\'',
        )
        self.assertEqual(fields[2]["path"], ["readings", 0])
        self.assertEqual(fields[2]["sql_expression"], '("risk_margin_profile"->\'readings\'->>0)::numeric')

    def test_accepts_real_columns_and_rejects_invented_columns(self):
        context = {
            "description": "Invoices issued to customers.",
            "grain": "One row per invoice.",
            "dimensions": [{"column": "invoice_id", "meaning": "Invoice identifier."}],
            "measures": [{"column": "total", "meaning": "Invoice total.", "default_aggregation": "sum"}],
            "time_dimensions": [{"column": "invoice_date", "meaning": "Invoice date."}],
            "confidence": "medium",
        }
        self.assertEqual(validate_table_context(context, METADATA)["identifiers"], ["invoice_id"])

        context["measures"][0]["column"] = "revenue"
        with self.assertRaises(ValueError):
            validate_table_context(context, METADATA)

        context["measures"][0]["column"] = "invoice_id"
        with self.assertRaises(ValueError):
            validate_table_context(context, METADATA)

    @patch("semantic_context.call_model")
    def test_retries_once_after_invalid_model_output(self, call_model):
        invalid = {
            "description": "Invoices.",
            "grain": "One row per invoice.",
            "dimensions": [],
            "measures": [{"column": "invoice_id", "meaning": "Identifier.", "default_aggregation": "count"}],
            "time_dimensions": [],
            "confidence": "medium",
        }
        valid = {
            "description": "Invoices.",
            "grain": "One row per invoice.",
            "dimensions": [{"column": "invoice_id", "meaning": "Identifier."}],
            "measures": [{"column": "total", "meaning": "Invoice total.", "default_aggregation": "sum"}],
            "time_dimensions": [{"column": "invoice_date", "meaning": "Invoice date."}],
            "confidence": "medium",
        }
        call_model.side_effect = [json.dumps(invalid), json.dumps(valid)]

        self.assertEqual(generate_table_context(METADATA)["measures"][0]["column"], "total")
        self.assertEqual(call_model.call_count, 2)

    @patch("semantic_context.call_model")
    def test_discards_invalid_measure_after_retry(self, call_model):
        invalid = json.dumps({
            "description": "Invoices.",
            "grain": "One row per invoice.",
            "dimensions": [],
            "measures": [{"column": "invoice_id", "meaning": "Identifier.", "default_aggregation": "count"}],
            "time_dimensions": [],
            "confidence": "medium",
        })
        call_model.side_effect = [invalid, invalid]

        self.assertEqual(generate_table_context(METADATA)["measures"], [])
        self.assertEqual(call_model.call_count, 2)


if __name__ == "__main__":
    unittest.main()
