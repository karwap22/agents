"""Test whether drafts of a business formula that agree with each other are correct.

The model drafts each formula several times. A formula is kept when two drafts return the same results, and then
compared with an answer key that the model never sees.

  ../venv/bin/python evaluate_metric_agreement.py preview
  ../venv/bin/python evaluate_metric_agreement.py run --limit 6 --output <new-file>.jsonl   # calls the model; reviewed formulas first
  ../venv/bin/python evaluate_metric_agreement.py score <file>.jsonl                        # local and free
"""

import argparse
import json
import math
import os
import sys
from collections import defaultdict
from decimal import Decimal
from itertools import combinations
from pathlib import Path

from evaluate_crypto import extract_sql, task_knowledge
from evaluate_knowledge import CHARS_PER_TOKEN, MAX_TOKENS, collect, load_database, local_executor, model_answer, read_answers


FOLDER = Path(__file__).resolve().parent
DRAFTS = 3
TEMPERATURE = 0.7  # at 0, drafts would agree because they are copies
TOLERANCE = 1e-6  # so that real, double precision and numeric arithmetic count as the same

INSTRUCTIONS = """Write one read-only PostgreSQL query that calculates a business metric for every row described below. \
Return exactly two columns: the key, then the metric as "value". Follow the definitions literally, including any factor of 100. \
Keep every row that has the linked records described. If an input is missing or a denominator is zero, the value is NULL. \
Do not round. Use only the tables and columns below. You have one reply and can't look anything up. \
Return SQL only, without Markdown or commentary."""


def load_cases():
    """Return the formulas with their answer keys, those already reviewed first."""
    cases = json.loads((FOLDER / "metric_agreement_cases.json").read_text())
    catalog = json.loads((FOLDER / "metric_catalog.json").read_text())
    for case in cases:
        if "reviewed_relation" in case:
            metric = next(item for item in catalog[case["database"]] if item["relation"] == case["reviewed_relation"])
            case["sql"] = f"SELECT {case['key']}, {case['reviewed_value']} AS value FROM ({metric['sql']}) AS reviewed"
    return sorted(cases, key=lambda case: "reviewed_relation" not in case)


def case_name(case):
    return f"{case['database']}: {case['name']}"


def build_prompt(case, database):
    definitions = "\n".join(f"- {entry['knowledge']}: {entry['description']} Definition: {entry['definition']}"
                            for entry in task_knowledge({"external_knowledge": [case["id"]]}, database["entries"]))
    metric = [f"Metric: {case['name']}", f"Rows: {case['rows']}", f"Key column: {case['key']}"]
    if "note" in case:
        metric.append(f"Note: {case['note']}")
    return "\n\n".join([INSTRUCTIONS, f"Database schema:\n{database['schema']}", f"Column meanings:\n{database['meanings']}",
                        f"Business definitions:\n{definitions}", "\n".join(metric)])


def build_jobs(cases, limit, databases):
    return [{"test": "metric", "task": case_name(case), "arm": f"draft {number}",
             "prompt": build_prompt(case, databases[case["database"]])}
            for case in cases[:limit] for number in range(1, DRAFTS + 1)]


def read_draft(result):
    """Return {key: value}, or raise ValueError if the result isn't one value per row."""
    columns, rows = result
    if len(columns) != 2:
        raise ValueError(f"Expected 2 columns, got {len(columns)}.")
    values = {str(key).strip(): value for key, value in rows if key is not None}
    if not rows or len(values) != len(rows):
        raise ValueError("Every row needs its own key.")
    if all(value is None for value in values.values()):
        raise ValueError("Every value is missing.")
    return values


def _same_value(left, right):
    numbers = [isinstance(value, (int, float, Decimal)) and not isinstance(value, bool) for value in (left, right)]
    if all(numbers):
        return math.isclose(left, right, rel_tol=TOLERANCE, abs_tol=TOLERANCE)
    return type(left) is type(right) and left == right


def same_results(left, right):
    return left.keys() == right.keys() and all(_same_value(value, right[key]) for key, value in left.items())


def score_drafts(rows, cases, execute):
    """Run each draft with execute(database, sql), keep formulas whose drafts agree, and check those against the key."""
    answers = defaultdict(list)
    for row in sorted(rows, key=lambda row: row["arm"]):
        answers[row["task"]].append(row)
    report = {"formulas": 0, "kept": 0, "kept_correct": 0, "dropped": 0, "dropped_with_a_correct_draft": 0,
              "drafts": 0, "drafts_correct": 0, "drafts_invalid": 0,
              "cut_off": sum(row["finish_reason"] == "length" for row in rows), "tokens": sum(row["tokens"] for row in rows),
              "kept_wrong_names": [], "dropped_names": [], "incomplete": [], "results": {}}
    for case in cases:
        name = case_name(case)
        if name not in answers:
            continue
        if len(answers[name]) != DRAFTS:
            report["incomplete"].append(name)
            continue
        key = read_draft(execute(case["database"], case["sql"]))
        drafts, outcomes = [], []
        for row in answers[name]:
            try:
                draft = read_draft(execute(case["database"], extract_sql(row["answer"])))
            except ValueError as error:
                outcomes.append(f"invalid: {str(error).splitlines()[0]}")
            else:
                drafts.append(draft)
                outcomes.append("correct" if same_results(draft, key) else "wrong")
        agreed = next((left for left, right in combinations(drafts, 2) if same_results(left, right)), None)
        correct = outcomes.count("correct")
        report["formulas"] += 1
        report["drafts"] += len(outcomes)
        report["drafts_correct"] += correct
        report["drafts_invalid"] += len(outcomes) - len(drafts)
        report["results"][name] = {"kept": agreed is not None, "drafts": outcomes}
        if agreed is None:
            report["dropped"] += 1
            report["dropped_with_a_correct_draft"] += correct > 0
            report["dropped_names"].append(name)
        elif same_results(agreed, key):
            report["kept"] += 1
            report["kept_correct"] += 1
        else:
            report["kept"] += 1
            report["kept_wrong_names"].append(name)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("preview", "Count the calls and tokens a run would use."), ("run", "Ask the model. Uses the API key.")):
        command = commands.add_parser(name, help=text)
        command.add_argument("--limit", type=int, help="Number of formulas. All by default.")
        if name == "run":
            command.add_argument("--workers", type=int, default=4, help="Calls to have open at once.")
            command.add_argument("--output", type=Path, required=True, help="JSONL file to add drafts to.")
    command = commands.add_parser("score", help="Score saved drafts locally.")
    command.add_argument("answers", type=Path)
    args = parser.parse_args()

    cases = load_cases()
    if args.command == "score":
        url = os.getenv("EVAL_DATABASE_URL")
        if not url:
            sys.exit("Set EVAL_DATABASE_URL to the local BIRD PostgreSQL URL.")
        rows = read_answers(args.answers)
        print(json.dumps({"model": rows[0]["model"], **score_drafts(rows, cases, local_executor(url))}, indent=2))
        return
    jobs = build_jobs(cases, args.limit, {name: load_database(name) for name in {case["database"] for case in cases}})
    if args.command == "preview":
        tokens = sum(len(job["prompt"]) for job in jobs) / CHARS_PER_TOKEN
        print(f"{len(jobs) // DRAFTS} formulas, {len(jobs)} calls, about {tokens:,.0f} prompt tokens")
        return
    from llm import MODEL

    setup = {"model": MODEL, "thinking": True, "max_tokens": MAX_TOKENS[True], "temperature": TEMPERATURE}
    asked = collect(jobs, model_answer(True, TEMPERATURE), args.output, setup, args.workers)
    print(f"Saved {asked} new drafts to {args.output}")


if __name__ == "__main__":
    main()
