"""Compare two harness runs over the same tasks: which tasks were gained, which were lost, and how each run behaved.

  ../venv/bin/python -m harness.compare_runs <before>/results.jsonl <after>/results.jsonl
"""

import argparse
import json
from math import comb
from pathlib import Path

from harness.score_run import score


def load_run(path):
    """Return a run's rows and the agent's total tokens."""
    path = Path(path)
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    tokens = 0
    for turn in path.parent.glob(f"{path.name}.agent_raw_turn_*.jsonl"):
        for line in turn.read_text().splitlines():
            tokens += (json.loads(line).get("token_usage") or {}).get("total_tokens") or 0
    return rows, tokens


def _by_task(rows):
    tasks = {row["original_data"]["instance_id"]: row for row in rows}
    if len(tasks) != len(rows):
        raise ValueError("A run lists a task more than once.")
    return tasks


def _sign_test(gained, lost):
    """Exact two-sided p-value for this split of changed tasks, if gains and losses were equally likely."""
    changed = gained + lost
    tail = sum(comb(changed, k) for k in range(min(gained, lost) + 1))
    return round(min(1.0, 2 * tail / 2 ** changed), 4)


def _phase(before, after, flag):
    gained = [task for task in before if after[task][flag] and not before[task][flag]]
    lost = [task for task in before if before[task][flag] and not after[task][flag]]
    both = sum(before[task][flag] and after[task][flag] for task in before)
    return {"gained": gained, "lost": lost, "passed_both": both,
            "failed_both": len(before) - both - len(gained) - len(lost), "p_value": _sign_test(len(gained), len(lost))}


def _behavior(rows):
    turns = [(turn["action"] or "", turn["observation"] or "") for row in rows for turn in row["interaction_history"]]
    submissions = [seen for action, seen in turns if action.startswith("submit(")]
    totals = {
        "questions": sum(action.startswith("ask(") for action, _ in turns),
        "definition_lookups": sum(action.startswith("get_knowledge_definition(") for action, _ in turns),
        "submissions": len(submissions),
        "submissions_with_sql_errors": sum("Error executing" in seen for seen in submissions),
        "budget_used": sum(row["total_budget"] - row["remaining_budget"] for row in rows),
    }
    return {"score": score(rows)["overall"], "per_task": {name: round(total / len(rows), 2) for name, total in totals.items()}}


def compare(before_rows, after_rows):
    before, after = _by_task(before_rows), _by_task(after_rows)
    if before.keys() != after.keys():
        raise ValueError("Both runs must cover the same tasks.")
    return {"phase1": _phase(before, after, "phase1_completed"), "phase2": _phase(before, after, "phase2_completed"),
            "before": _behavior(before_rows), "after": _behavior(after_rows)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("before", help="results.jsonl of the first run")
    parser.add_argument("after", help="results.jsonl of the second run")
    args = parser.parse_args()
    before_rows, before_tokens = load_run(args.before)
    after_rows, after_tokens = load_run(args.after)
    result = compare(before_rows, after_rows)
    result["before"]["agent_tokens"], result["after"]["agent_tokens"] = before_tokens, after_tokens
    print(json.dumps(result, indent=2))
