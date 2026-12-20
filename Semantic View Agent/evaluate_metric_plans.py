"""Paired evaluation of free-form SQL and compiled plans on the same metric relation."""

import argparse
import json
import os
import sys
from pathlib import Path

from evaluate_crypto import MetricQueryError, execute_sql, run_variant
from evaluate_metrics import CASE_RELATIONS, CONVENTIONS, ORACLES, PILOT, attach_relations, metric_requests
from metric_query_plan import PLAN_GUIDANCE, compile_metric_plan
from semantic_context import parse_json


def plan_generator(metric, attempts):
    from llm import call_model

    def generate(request, strengthened, repair):
        if repair:
            request = {**request, "repair": {**repair, "previous_plan": attempts[-1]}}
        attempts.append(None)
        response = call_model(
            [{"role": "system", "content": PLAN_GUIDANCE},
             {"role": "user", "content": json.dumps(request)}],
            temperature=0, extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        )
        try:
            plan = parse_json(response)
            attempts[-1] = plan
            return compile_metric_plan(plan, metric)
        except ValueError as error:
            raise MetricQueryError(f"Invalid metric plan: {error}") from error

    return generate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", choices=CONVENTIONS, required=True)
    parser.add_argument("--suite", choices=("existing", "fresh"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--checks", action="store_true", help="Compare shared free-form candidates with requirement checks.")
    parser.add_argument("--draft-report", type=Path, help="Compare reviewed and locally validated drafted relations.")
    args = parser.parse_args()
    if args.checks and args.draft_report:
        parser.error("Choose either requirement checks or drafted relations.")
    if args.database == "museum" and args.suite != "fresh":
        parser.error("Museum uses the fresh suite.")
    if not (url := os.environ.get("EVAL_DATABASE_URL")):
        parser.error("Set EVAL_DATABASE_URL to the selected benchmark database.")
    os.environ["DATABASE_URL"] = url

    try:
        import sqlglot  # noqa: F401
    except ImportError:
        parser.error("Install the optional SQL parser (sqlglot==28.10.1).")
    from llm import MODEL

    database = args.database
    if execute_sql("SELECT current_database()")[1] != [(database,)]:
        parser.error(f"EVAL_DATABASE_URL must point to {database}.")
    metrics = json.loads((PILOT / "metric_catalog.json").read_text())[database]
    by_relation = {metric["relation"]: metric for metric in metrics}
    drafts_by_relation = {}
    if args.draft_report:
        report = json.loads(args.draft_report.read_text())
        if report["database"] != database:
            parser.error("Draft report must match the selected database.")
        drafts_by_relation = {row["relation"]: row["draft"]["sql"] for row in report["results"] if row["validated"]}
    cases_file = "metric_cases.json" if args.suite == "existing" else "metric_plan_cases.json"
    cases = [case for case in json.loads((PILOT / cases_file).read_text())[database] if case["oracle"] != "raw"]
    references = {case["id"]: execute_sql(f"{ORACLES[case['oracle']]} {case['expected']}") for case in cases}

    results = []
    for case in cases:
        routed = metric_requests({"question": case["question"]}, metrics)["executable"]
        required = routed.get("required_metric_relation")
        if required != CASE_RELATIONS[case["oracle"]]:
            sys.exit(f"Unexpected metric routing for {case['id']}.")
        request = {key: routed[key] for key in ("question", "required_metric_relation", "metric_relations")}
        metric = by_relation[required]
        conditions = {"decimal": case.get("decimal", -1), "order": case.get("ordered", False)}
        reference = references[case["id"]]

        def execute_on_relation(sql):
            return execute_sql(attach_relations(sql, [metric], required=required)[0])

        drafts = []
        if args.draft_report:
            baseline = run_variant(request, reference, conditions, strengthened=True, executor=execute_on_relation)
            if required in drafts_by_relation:
                draft_metric = {**metric, "sql": drafts_by_relation[required]}

                def execute_on_draft(sql):
                    return execute_sql(attach_relations(sql, [draft_metric], required=required)[0])

                automatic = run_variant(request, reference, conditions, strengthened=True, executor=execute_on_draft,
                                        replay=[attempt["sql"] for attempt in baseline])
            else:
                automatic = [{"sql": None, "executed": False, "correct": False, "duration_ms": 0,
                              "error": "No locally validated metric draft is available."}]
            results.append({"id": case["id"], "metric": metric["name"], "draft_available": required in drafts_by_relation,
                            "freeform": baseline, "automatic": automatic})
            print(f"Completed {case['id']}", file=sys.stderr, flush=True)
            continue
        if args.checks:
            from llm import call_model
            from metric_sql_checks import REQUIREMENTS_PROMPT, check_metric_sql, validate_requirements

            requirements = None
            requirement_error = None
            try:
                response = call_model(
                    [{"role": "system", "content": REQUIREMENTS_PROMPT},
                     {"role": "user", "content": json.dumps(request)}],
                    temperature=0, extra_body={"chat_template_kwargs": {"enable_thinking": False}},
                )
                requirements = validate_requirements(parse_json(response), metric)
            except (ValueError, TypeError) as error:
                requirement_error = str(error)
            baseline = run_variant(request, reference, conditions, strengthened=True, executor=execute_on_relation)
            reports = []

            def execute_with_checks(sql):
                check = check_metric_sql(sql, requirements, metric)
                reports.append(check)
                if check["issues"]:
                    raise MetricQueryError("Question requirements failed. " + " ".join(check["issues"]))
                return execute_on_relation(sql)

            checked = baseline if requirements is None else run_variant(
                request, reference, conditions, strengthened=True, executor=execute_with_checks,
                replay=[attempt["sql"] for attempt in baseline],
            )
            results.append({"id": case["id"], "metric": metric["name"], "requirements": requirements,
                            "requirement_error": requirement_error, "checks": reports,
                            "freeform": baseline, "checked": checked})
            print(f"Completed {case['id']}", file=sys.stderr, flush=True)
            continue
        result = {
            "id": case["id"],
            "metric": metric["name"],
            "reference_rows": len(reference[1]),
            "freeform": run_variant(request, reference, conditions, strengthened=True, executor=execute_on_relation),
            "structured": run_variant(request, reference, conditions, strengthened=True, executor=execute_on_relation,
                                      generator=plan_generator(metric, drafts)),
        }
        for attempt, draft in zip(result["structured"], drafts, strict=True):
            attempt["plan"] = draft
        results.append(result)
        print(f"Completed {case['id']}", file=sys.stderr, flush=True)

    arms = ("freeform", "automatic") if args.draft_report else ("freeform", "checked") if args.checks else ("freeform", "structured")
    summary = {
        "database": database, "suite": args.suite, "model": MODEL, "cases": len(results),
        "arms": {arm: {"correct": sum(row[arm][-1]["correct"] for row in results),
                       "first_pass_correct": sum(row[arm][0]["correct"] for row in results),
                       "executed": sum(row[arm][-1]["executed"] for row in results),
                       "repairs": sum(len(row[arm]) > 1 for row in results)} for arm in arms},
    }
    if args.checks:
        summary.update(requirements_available=sum(row["requirements"] is not None for row in results),
                       check_rejections=sum(check["status"] == "failed" for row in results for check in row["checks"]),
                       inconclusive=sum(check["status"] == "inconclusive" for row in results for check in row["checks"]))
    with args.output.open("x") as report:
        json.dump({**summary, "results": results}, report, indent=2)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
