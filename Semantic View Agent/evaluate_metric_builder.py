"""Measure whether metric drafts from public documentation match reviewed relations."""

import argparse
import json
import os
import sys
from pathlib import Path

from evaluate_crypto import PUBLIC_DATA_PATH, REPAIRABLE_SQLSTATES, collect_metadata, execute_sql, results_match, task_knowledge
from evaluate_metrics import CONVENTIONS, PILOT, metric_knowledge_ids
from semantic_context import jsonb_fields, parse_json


BUILDER_PROMPT = """Propose one read-only PostgreSQL SELECT or WITH query that implements the metric from its public definition, sourced schema, and aggregate source profiles. Follow the specified output grain, pilot conventions, and column interface. Use the exact column aliases. Do not use existing metric relation names. Return one JSON object with sql (a string), evidence (a list of referenced inputs), and assumptions (a list of remaining uncertainties)."""


def metric_builder_request(common, metric, knowledge):
    return {
        **common,
        "public_metric_definitions": knowledge,
        "interface": {field: metric[field] for field in ("name", "grain", "key", "columns")},
    }


def source_profiles(metadata):
    from psycopg.sql import Identifier

    profiles = {}
    for table in metadata:
        ref = Identifier(*table["name"].split(".", 1)).as_string()
        counts = "COUNT(*)"
        if len(table["primary_key"]) == 1:
            key = Identifier(table["primary_key"][0]).as_string()
            counts += f", COUNT(DISTINCT {key})"
        _, rows = execute_sql(f"SELECT {counts} FROM {ref}")
        profiles[table["name"]] = {
            "row_count": rows[0][0],
            "distinct_primary_keys": rows[0][1] if len(rows[0]) == 2 else None,
        }
    return profiles


def compare_draft(candidate, reference):
    columns, rows = candidate
    reference_columns, reference_rows = reference
    interface_matches = len(columns) == len(reference_columns) and set(columns) == set(reference_columns)
    matches = False
    if interface_matches:
        order = [columns.index(column) for column in reference_columns]
        aligned = (reference_columns, [tuple(row[index] for index in order) for row in rows])
        matches = results_match(aligned, reference, {"decimal": 8})
    return {"executed": True, "interface_matches": interface_matches, "matches_reviewed": matches,
            "rows": len(rows), "reviewed_rows": len(reference_rows)}


def validate_draft_rows(candidate, metric):
    columns, rows = candidate
    if len(columns) != len(metric["columns"]) or set(columns) != set(metric["columns"]):
        raise ValueError(f"Return exactly these named columns: {list(metric['columns'])}.")
    if not rows or len(rows) > 10000:
        raise ValueError("The draft must return between 1 and 10000 rows in this pilot.")
    keys = [row[columns.index(metric["key"])] for row in rows]
    if None in keys or len(set(keys)) != len(keys):
        raise ValueError(f"The declared grain requires a non-null unique {metric['key']}.")


def draft_metric(request, metric, generate):
    from postgres import validate_read_only_sql

    messages = [{"role": "system", "content": BUILDER_PROMPT},
                {"role": "user", "content": json.dumps(request)}]
    attempts = []
    for index in range(2):
        result = {"executed": False, "validated": False}
        response = None
        feedback = None
        candidate = None
        try:
            response = generate(messages, temperature=0,
                                extra_body={"chat_template_kwargs": {"enable_thinking": False}})
            draft = parse_json(response)
            result["draft"] = draft
            if not isinstance(draft.get("sql"), str):
                raise ValueError("Metric draft must supply a SQL string.")
            sql = validate_read_only_sql(draft["sql"])
            candidate = execute_sql(f"SELECT * FROM ({sql}) AS draft_metric LIMIT 10001")
            result["executed"] = True
            validate_draft_rows(candidate, metric)
            result["validated"] = True
        except ValueError as error:
            result["error"] = str(error)
            cause = error.__cause__
            state = getattr(cause, "sqlstate", None)
            if state in REPAIRABLE_SQLSTATES:
                feedback = cause.diag.message_primary
            elif cause is None or isinstance(error, json.JSONDecodeError):
                feedback = str(error)
        except Exception as error:
            result["error"] = str(error)
        attempts.append(result)
        if result["validated"]:
            return attempts, candidate
        if index == 0 and response and feedback:
            messages.extend([{"role": "assistant", "content": response},
                             {"role": "user", "content": f"Draft validation failed: {feedback}. Correct the JSON."}])
        else:
            break
    return attempts, None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", choices=CONVENTIONS, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not (url := os.environ.get("EVAL_DATABASE_URL")):
        parser.error("Set EVAL_DATABASE_URL to the selected benchmark database.")
    os.environ["DATABASE_URL"] = url

    from llm import MODEL, call_model

    database = args.database
    if execute_sql("SELECT current_database()")[1] != [(database,)]:
        parser.error(f"EVAL_DATABASE_URL must point to {database}.")
    folder = PUBLIC_DATA_PATH / database
    meanings = json.loads((folder / f"{database}_column_meaning_base.json").read_text())
    metadata = collect_metadata({key.lower(): value for key, value in meanings.items()}, database)
    with (folder / f"{database}_kb.jsonl").open() as source:
        kb = [json.loads(line) for line in source if line.strip()]

    common = {"raw_schema": metadata, "source_profiles": source_profiles(metadata),
              "pilot_conventions": CONVENTIONS[database],
              "jsonb_catalog": [{"table": table["name"], "fields": fields}
                                for table in metadata if (fields := jsonb_fields(table))]}
    metrics = json.loads((PILOT / "metric_catalog.json").read_text())[database]
    results = []
    for metric in metrics:
        reviewed = execute_sql(metric["sql"])
        knowledge = task_knowledge({"external_knowledge": metric_knowledge_ids([metric])}, kb)
        request = metric_builder_request(common, metric, knowledge)
        attempts, candidate = draft_metric(request, metric, call_model)
        result = {"metric": metric["name"], "relation": metric["relation"], "attempts": attempts,
                  "executed": attempts[-1]["executed"], "validated": candidate is not None,
                  "interface_matches": False, "matches_reviewed": False}
        if candidate is not None:
            result["draft"] = attempts[-1]["draft"]
            result.update(compare_draft(candidate, reviewed))
        results.append(result)
        print(f"Completed {metric['name']}", file=sys.stderr, flush=True)

    report = {"database": database, "model": MODEL, "count": len(results),
              "executed": sum(result["executed"] for result in results),
              "interface_matches": sum(result["interface_matches"] for result in results),
              "validated": sum(result["validated"] for result in results),
              "repairs": sum(len(result["attempts"]) > 1 for result in results),
              "matches_reviewed": sum(result["matches_reviewed"] for result in results), "results": results}
    with args.output.open("x") as file:
        json.dump(report, file, indent=2)
    print(json.dumps({key: value for key, value in report.items() if key != "results"}, indent=2))


if __name__ == "__main__":
    main()
