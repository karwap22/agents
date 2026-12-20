"""Generate validated semantic context for every accessible PostgreSQL table."""

import json
import re

from llm import call_model
from postgres import describe_table, list_schemas, list_tables
from prompts import CONTEXT_PROMPT


AGGREGATIONS = {"sum", "avg", "min", "max", "count", "count_distinct", "none"}
NUMERIC_TYPES = {"smallint", "integer", "bigint", "decimal", "numeric", "real", "double precision", "money"}


def _jsonb_value_type(meaning):
    match = re.match(
        r"(?:An? )?(DECIMAL|NUMERIC|DOUBLE PRECISION|REAL|SMALLINT|INTEGER|BIGINT|BOOLEAN|DATE|TIMESTAMP|VARCHAR|CHAR|TEXT|enum)\b",
        meaning.strip(),
        re.IGNORECASE,
    )
    if not match:
        return "text"
    value_type = match.group(1).lower()
    if value_type in {"decimal", "numeric"}:
        return "numeric"
    if value_type in {"varchar", "char", "text", "enum"}:
        return "text"
    return value_type


def _jsonb_expression(column, path, value_type):
    expression = '"' + column.replace('"', '""') + '"'
    for index, key in enumerate(path):
        operator = "->>" if index == len(path) - 1 else "->"
        operand = str(key) if isinstance(key, int) else "'" + key.replace("'", "''") + "'"
        expression += operator + operand
    return expression if value_type == "text" else f"({expression})::{value_type}"


def jsonb_fields(metadata):
    fields = []

    def add_leaves(column, values, path=()):
        for key, value in (values.items() if isinstance(values, dict) else enumerate(values)):
            current_path = (*path, key)
            if isinstance(value, (dict, list)):
                add_leaves(column, value, current_path)
            elif isinstance(value, str) and value.strip():
                value_type = _jsonb_value_type(value)
                fields.append(
                    {
                        "column": column["name"],
                        "path": list(current_path),
                        "meaning": value,
                        "value_type": value_type,
                        "sql_expression": _jsonb_expression(column["name"], current_path, value_type),
                        "source": (
                            f"{metadata['name']}.{column['name']}"
                            f".description.fields_meaning.{'.'.join(map(str, current_path))}"
                        ),
                        "confidence": "high",
                    }
                )

    for column in metadata["columns"]:
        description = column.get("description")
        nested_meanings = description.get("fields_meaning") if isinstance(description, dict) else None
        if column["type"] == "jsonb" and isinstance(nested_meanings, (dict, list)):
            add_leaves(column, nested_meanings)
    return fields


def parse_json(content):
    cleaned = content.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    result = json.loads(cleaned)
    if not isinstance(result, dict):
        raise ValueError("Semantic context must be a JSON object.")
    return result


def validate_table_context(context, metadata):
    columns = {column["name"]: column["type"] for column in metadata["columns"]}
    for field in ("dimensions", "measures", "time_dimensions"):
        values = context.get(field, [])
        if not isinstance(values, list):
            raise ValueError(f"{metadata['name']}: {field} must be a list.")
        for value in values:
            if not isinstance(value, dict) or value.get("column") not in columns:
                raise ValueError(f"{metadata['name']}: {field} references an unknown column.")
            if not isinstance(value.get("meaning"), str) or not value["meaning"].strip():
                raise ValueError(f"{metadata['name']}: {field} requires a meaning.")

    for measure in context.get("measures", []):
        if measure["column"] in metadata["primary_key"] or columns[measure["column"]] not in NUMERIC_TYPES:
            raise ValueError(f"{metadata['name']}: measures must be numeric non-identifier columns.")
        if measure.get("default_aggregation") not in AGGREGATIONS:
            raise ValueError(f"{metadata['name']}: invalid measure aggregation.")

    confidence = context.get("confidence")
    if confidence not in {"low", "medium", "high"}:
        raise ValueError(f"{metadata['name']}: confidence must be low, medium, or high.")
    if not isinstance(context.get("description"), str) or not isinstance(context.get("grain"), str):
        raise ValueError(f"{metadata['name']}: description and grain must be strings.")

    return {
        "table": metadata["name"],
        "description": context["description"],
        "grain": context["grain"],
        "identifiers": metadata["primary_key"],
        "dimensions": context.get("dimensions", []),
        "measures": context.get("measures", []),
        "time_dimensions": context.get("time_dimensions", []),
        "jsonb_fields": jsonb_fields(metadata),
        "relationships": [
            {
                "from": f"{metadata['name']}.{foreign_key['column_name']}",
                "to": foreign_key["references"],
            }
            for foreign_key in metadata["foreign_keys"]
        ],
        "confidence": confidence,
    }


def discard_invalid_measures(context, metadata):
    measures = context.get("measures")
    if not isinstance(measures, list):
        return context
    columns = {column["name"]: column["type"] for column in metadata["columns"]}
    context = dict(context)
    context["measures"] = [
        measure
        for measure in measures
        if isinstance(measure, dict)
        and measure.get("column") in columns
        and measure["column"] not in metadata["primary_key"]
        and columns[measure["column"]] in NUMERIC_TYPES
        and measure.get("default_aggregation") in AGGREGATIONS
    ]
    return context


def generate_table_context(metadata):
    messages = [
        {"role": "system", "content": CONTEXT_PROMPT},
        {"role": "user", "content": json.dumps(metadata, default=str)},
    ]
    for attempt in range(2):
        response = call_model(
            messages,
            temperature=0,
            extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        )
        context = parse_json(response)
        try:
            return validate_table_context(context, metadata)
        except ValueError as error:
            if attempt == 1:
                return validate_table_context(discard_invalid_measures(context, metadata), metadata)
            messages.extend(
                [
                    {"role": "assistant", "content": response},
                    {"role": "user", "content": f"Validation failed: {error}. Return corrected JSON only."},
                ]
            )


def generate_database_context():
    contexts = []
    for schema_row in list_schemas():
        schema = schema_row["schema_name"]
        for table_row in list_tables(schema):
            metadata = describe_table(schema, table_row["table_name"])
            contexts.append(generate_table_context(metadata))
    return {"tables": contexts}


if __name__ == "__main__":
    print(json.dumps(generate_database_context(), indent=2, default=str))
