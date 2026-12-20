"""Compare the original, grounded, and semantic SQL generators on BIRD queries."""

import argparse
import json
import os
import sys
import time
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path


DATASET_PATH = (
    Path(__file__).resolve().parent.parent
    / "evaluation-data/BIRD-Interact/bird_interact_data_with_gt.jsonl"
)
PUBLIC_DATA_PATH = DATASET_PATH.parent / "bird-interact-lite"
REPAIRABLE_SQLSTATES = {"42601", "42702", "42703", "42803", "42804", "42883", "42P01", "42P10"}


class RecencyCheckError(ValueError):
    pass


class MetricQueryError(ValueError):
    pass


def select_tasks(rows, database="crypto", all_queries=False):
    queries = [
        row
        for row in rows
        if row.get("selected_database") == database and row.get("category") == "Query"
    ]
    if not queries:
        raise ValueError(f"{database} has no Query tasks.")
    if all_queries:
        return queries
    selected = []
    for difficulty in ("Easy", "Challenging"):
        task = next((row for row in queries if row.get("difficulty_tier") == difficulty), None)
        if task is None:
            raise ValueError(f"{database} has no {difficulty} Query task.")
        selected.append(task)
    return selected


def extract_sql(content):
    cleaned = content.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        cleaned = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])
    return cleaned.strip()


def normalize_value(value, decimal_places):
    if isinstance(value, bool):
        return ("boolean", value)
    if isinstance(value, float):
        value = Decimal(str(value))
    if isinstance(value, Decimal):
        if value.is_nan():
            return ("numeric", "NaN")
        if decimal_places >= 0 and value.is_finite():
            return value.quantize(Decimal(1).scaleb(-decimal_places), rounding=ROUND_HALF_UP)
    if isinstance(value, (dict, list)):
        return ("json", json.dumps(value, sort_keys=True, default=str))
    return value


def results_match(predicted, gold, conditions):
    decimal_places = conditions.get("decimal", -1)
    distinct = conditions.get("distinct", False)

    def normalize(result):
        columns, rows = result
        values = [tuple(normalize_value(value, decimal_places) for value in row) for row in rows]
        if distinct:
            values = list(dict.fromkeys(values))
        return len(columns), values if conditions.get("order", False) else Counter(values)

    return normalize(predicted) == normalize(gold)


def add_column_meanings(metadata, meanings, database="crypto"):
    enriched = []
    for table in metadata:
        table_name = table["name"].split(".")[-1]
        enriched.append(
            {
                **table,
                "columns": [
                    {
                        **column,
                        "description": meanings.get(
                            f"{database}|{table_name}|{column['name']}".lower(),
                            column.get("description", ""),
                        ),
                    }
                    for column in table["columns"]
                ],
            }
        )
    return enriched


def task_knowledge(task, knowledge_base):
    by_id = {item["id"]: item for item in knowledge_base}
    fields = ("id", "knowledge", "description", "definition")
    selected = []
    seen = set()

    def add(knowledge_id):
        if knowledge_id in seen or knowledge_id not in by_id:
            return
        seen.add(knowledge_id)
        item = by_id[knowledge_id]
        selected.append({field: item[field] for field in fields})
        children = item.get("children_knowledge")
        if isinstance(children, list):
            for child_id in children:
                add(child_id)

    for knowledge_id in task.get("external_knowledge", []):
        add(knowledge_id)
    return selected


def collect_metadata(column_meanings, database):
    from postgres import describe_table, list_schemas, list_tables

    metadata = [
        describe_table(schema["schema_name"], table["table_name"])
        for schema in list_schemas()
        for table in list_tables(schema["schema_name"])
    ]
    return add_column_meanings(metadata, column_meanings, database)


def generate_sql(request, strengthened, repair):
    from llm import call_model
    from prompts import (
        COMPILED_METRIC_PROMPT, GROUNDED_SQL_PROMPT, METRIC_GUIDANCE, RECENCY_GUIDANCE, SEARCH_GUIDANCE,
        SQL_GENERATION_PROMPT,
    )

    if repair:
        request = {**request, "repair": repair}
    prompt = GROUNDED_SQL_PROMPT if strengthened else SQL_GENERATION_PROMPT
    if "field_highlights" in request:
        prompt += "\n" + SEARCH_GUIDANCE
    if "recency_note" in request:
        prompt += "\n" + RECENCY_GUIDANCE
    if request.get("required_metric_relation"):
        prompt = COMPILED_METRIC_PROMPT
    elif "metric_definitions" in request:
        prompt += "\n" + METRIC_GUIDANCE

    response = call_model(
        [
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(request, default=str)},
        ],
        temperature=0,
        extra_body={"chat_template_kwargs": {"enable_thinking": False}},
    )
    return extract_sql(response)


def execute_sql(sql):
    from psycopg.rows import tuple_row
    from postgres import QUERY_TIMEOUT_SECONDS, database_query, validate_read_only_sql

    return database_query(validate_read_only_sql(sql), QUERY_TIMEOUT_SECONDS, row_factory=tuple_row)


def run_variant(request, gold_result, conditions, *, strengthened=False, recency_checker=None, replay=(), executor=None,
                generator=None):
    attempts = []
    repair = None
    for index in range(2 if strengthened else 1):
        started = time.perf_counter()
        attempt = {"sql": None, "executed": False, "correct": False}
        try:
            cached_sql = replay[index] if index < len(replay) else None
            if cached_sql is not None and (not repair or repair.get("source") not in ("recency_check", "metric_check")):
                attempt["sql"] = cached_sql
            else:
                attempt["sql"] = (generator or generate_sql)(request, strengthened, repair)
            if recency_checker:
                issue = recency_checker(attempt["sql"])
                attempt["recency_check"] = "failed" if issue else "passed"
                if issue:
                    raise RecencyCheckError(issue)
            columns, rows = (executor or execute_sql)(attempt["sql"])
        except RecencyCheckError as error:
            attempt["error"] = str(error)
            repair = {"previous_sql": attempt["sql"], "source": "recency_check", "message": str(error)}
        except MetricQueryError as error:
            attempt["error"] = str(error)
            repair = {"previous_sql": attempt["sql"], "source": "metric_check", "message": str(error)}
        except Exception as error:
            cause = error.__cause__
            state = getattr(cause, "sqlstate", None)
            attempt["error"] = str(error)
            attempt["sqlstate"] = state
            if state in REPAIRABLE_SQLSTATES and attempt["sql"]:
                # Parser and binding diagnostics exclude execution-time row values.
                repair = {
                    "previous_sql": attempt["sql"],
                    "sqlstate": state,
                    "message": cause.diag.message_primary,
                    "position": cause.diag.statement_position,
                }
            else:
                repair = None
        else:
            attempt.update(executed=True, correct=results_match((columns, rows), gold_result, conditions),
                           row_count=len(rows))
            repair = None
        attempt["duration_ms"] = round((time.perf_counter() - started) * 1000)
        attempts.append(attempt)
        if repair is None:
            break
    return attempts


def build_semantic_context(metadata):
    from semantic_context import generate_table_context

    generated_fields = ("table", "description", "grain", "dimensions", "measures", "time_dimensions", "confidence")
    tables = []
    omissions = {}
    for table in metadata:
        try:
            context = generate_table_context(table)
        except ValueError as error:
            omissions[table["name"]] = str(error)
            continue
        tables.append({field: context[field] for field in generated_fields})
    return {"tables": tables}, omissions


def keyword_requests(grounded, metadata, catalog):
    from field_search import declared_join_paths, keyword_ranking

    keys = list(catalog)
    ranking = keyword_ranking(grounded["question"], list(catalog.values()))[:20]
    fields = [
        {"table": table, "column": column, **({"path": path} if path else {})}
        for table, column, *path in (keys[index] for index in ranking)
    ]
    joins = declared_join_paths(metadata, (field["table"] for field in fields))
    keyword = {**grounded, "field_highlights": fields, "join_highlights": []}
    return keyword, {**keyword, "join_highlights": joins}


def recency_requests(baseline, note):
    return {
        "without_note": {**baseline, "recency_note": None},
        "with_note": {**baseline, "recency_note": note},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="crypto")
    parser.add_argument("--all", action="store_true", help="Run all Query tasks for the selected database.")
    comparison = parser.add_mutually_exclusive_group()
    comparison.add_argument("--compare-joins", action="store_true", help="Compare field highlighting with and without join hints.")
    comparison.add_argument("--recency-cases", type=Path, help="Compare matched requests on sourced recency cases and controls.")
    parser.add_argument("--check-global-latest", action="store_true", help="Compare recency notes alone with a SQL shape check.")
    parser.add_argument("--output", type=Path, help="Save the full report, including generated SQL, to a new file.")
    args = parser.parse_args()
    if args.check_global_latest and not args.recency_cases:
        parser.error("--check-global-latest requires --recency-cases.")
    if args.check_global_latest:
        try:
            from recency_check import global_latest_issue
        except ImportError:
            parser.error("Install the optional SQL parser (sqlglot==28.10.1) to check recency.")

    evaluation_url = os.getenv("EVAL_DATABASE_URL")
    if not evaluation_url:
        sys.exit("Set EVAL_DATABASE_URL to the selected BIRD PostgreSQL database URL.")
    os.environ["DATABASE_URL"] = evaluation_url

    from postgres import database_query
    from llm import MODEL
    from semantic_context import jsonb_fields

    _, database = database_query("SELECT current_database() AS name")
    if database[0]["name"] != args.database:
        sys.exit(f"EVAL_DATABASE_URL must point to {args.database}, not {database[0]['name']}.")

    recency_cases = None
    if args.recency_cases:
        with args.recency_cases.open() as source:
            recency_cases = json.load(source).get(args.database)
        if not recency_cases:
            parser.error(f"The recency cases file has no cases for {args.database}.")
        if args.check_global_latest:
            recency_cases = {key: case for key, case in recency_cases.items()
                             if case.get("global_latest") or case["cohort"] == "control"}
            if not any(case.get("global_latest") for case in recency_cases.values()):
                parser.error(f"The recency cases file has no global-latest contracts for {args.database}.")

    with DATASET_PATH.open() as source:
        tasks = select_tasks([json.loads(line) for line in source if line.strip()], args.database,
                             all_queries=args.all or recency_cases is not None)
    if recency_cases is not None:
        selected = {task["instance_id"]: task for task in tasks}
        if missing := recency_cases.keys() - selected.keys():
            parser.error(f"Unknown Query cases for {args.database}: {', '.join(sorted(missing))}.")
        tasks = [selected[instance_id] for instance_id in recency_cases]
    with (PUBLIC_DATA_PATH / "bird_interact_data.jsonl").open() as source:
        public_questions = {task["instance_id"]: task["query"] for task in map(json.loads, source) if "query" in task}

    database_path = PUBLIC_DATA_PATH / args.database
    with (database_path / f"{args.database}_column_meaning_base.json").open() as source:
        column_meanings = {key.lower(): value for key, value in json.load(source).items()}
    with (database_path / f"{args.database}_kb.jsonl").open() as source:
        knowledge_base = [json.loads(line) for line in source if line.strip()]

    gold_results = {}
    unscored = {}
    for task in tasks:
        instance_id = task["instance_id"]
        solutions = task.get("sol_sql", [])
        if len(solutions) != 1 or task.get("preprocess_sql"):
            unscored[instance_id] = "Requires a separate setup or more than one reference query."
            continue
        try:
            gold_results[instance_id] = execute_sql(solutions[0])
        except ValueError as error:
            unscored[instance_id] = type(error.__cause__ or error).__name__
    if not gold_results:
        sys.exit(f"No reference queries could be scored: {unscored}")

    metadata = collect_metadata(column_meanings, args.database)
    if args.check_global_latest:
        checker_schema = {table["name"].rsplit(".", 1)[-1]: {col["name"]: col["type"] for col in table["columns"]}
                          for table in metadata}
    jsonb_catalog = [
        {"table": table["name"], "fields": fields}
        for table in metadata
        if (fields := jsonb_fields(table))
    ]
    if args.compare_joins or recency_cases is not None:
        from field_search import field_catalog

        catalog = field_catalog(metadata)
        variants = ("keyword", "keyword_with_joins") if args.compare_joins else ("without_note", "with_note")
        if args.check_global_latest:
            variants = ("notes_only", "notes_with_check")
        context_stats = {}
    else:
        context_started = time.perf_counter()
        semantic_context, context_omissions = build_semantic_context(metadata)
        context_stats = {
            "context_generation_ms": round((time.perf_counter() - context_started) * 1000),
            "context_omissions": context_omissions,
        }
        variants = ("original", "grounded", "semantic")

    results = []
    for task in tasks:
        instance_id = task["instance_id"]
        if instance_id not in gold_results:
            continue
        common = {
            "question": public_questions[instance_id],
            "raw_schema": metadata,
            "available_knowledge": task_knowledge(task, knowledge_base),
        }
        grounded = {**common, "jsonb_catalog": jsonb_catalog}
        conditions = task.get("conditions") or {}
        gold_result = gold_results[instance_id]
        result = {"instance_id": instance_id, "difficulty": task["difficulty_tier"]}
        if recency_cases is not None:
            baseline, _ = keyword_requests(grounded, metadata, catalog)
            case = recency_cases[instance_id]
            requests = recency_requests(baseline, case["note"])
            result.update(cohort=case["cohort"], recency_note=case["note"])
            if args.check_global_latest:
                request = requests["with_note"]
                result["global_latest"] = contract = case.get("global_latest")
                notes_only = run_variant(request, gold_result, conditions, strengthened=True)
                result["notes_only"] = notes_only
                if contract and notes_only[0]["sql"] is not None:
                    result["notes_with_check"] = run_variant(
                        request, gold_result, conditions, strengthened=True,
                        recency_checker=lambda sql: global_latest_issue(sql, checker_schema, contract),
                        replay=[attempt["sql"] for attempt in notes_only],
                    )
                else:
                    result["notes_with_check"] = notes_only
                requests = {}
        elif args.compare_joins:
            keyword, with_joins = keyword_requests(grounded, metadata, catalog)
            requests = {"keyword": keyword, "keyword_with_joins": with_joins}
            result.update(field_highlights=with_joins["field_highlights"], join_highlights=with_joins["join_highlights"])
        else:
            requests = {"original": common, "grounded": grounded, "semantic": {**grounded, "semantic_context": semantic_context}}
        for variant, request in requests.items():
            result[variant] = run_variant(request, gold_result, conditions, strengthened=variant != "original")
        results.append(result)
        print(f"Completed {instance_id}", file=sys.stderr, flush=True)

    summary = {
        "database": args.database,
        "model": MODEL,
        "scored": len(results),
        "unscored": unscored,
        **context_stats,
        "variants": {},
    }
    for variant in variants:
        attempts = [result[variant] for result in results]
        summary["variants"][variant] = {
            "first_pass_executed": sum(items[0]["executed"] for items in attempts),
            "first_pass_correct": sum(items[0]["correct"] for items in attempts),
            "final_executed": sum(items[-1]["executed"] for items in attempts),
            "final_correct": sum(items[-1]["correct"] for items in attempts),
            "repairs": sum(len(items) == 2 for items in attempts),
            "mean_duration_ms": round(sum(item["duration_ms"] for items in attempts for item in items) / len(attempts)),
        }
        if args.check_global_latest:
            summary["variants"][variant]["recency_rejections"] = sum(
                attempt.get("recency_check") == "failed" for items in attempts for attempt in items
            )
    if args.output:
        with args.output.open("x") as report:
            json.dump({**summary, "tasks": results}, report, indent=2)
    print(json.dumps(summary if args.output else {**summary, "tasks": results}, indent=2))


if __name__ == "__main__":
    main()
