"""Score a BIRD-Interact a-Interact run from its phase flags.

The harness's own "Average Reward" keeps each task's last reward, so a task that passed
phase 1 and then failed phase 2 counts as 0. Here a task earns 0.7 for phase 1 and 0.3 more
for phase 2, as the BIRD-Interact paper defines it.

    ../venv/bin/python -m harness.score_run <run folder>/results.jsonl
"""

import json
import sys
from collections import defaultdict
from pathlib import Path


PHASE_REWARDS = (0.7, 0.3)


def _summary(rows):
    phase1 = sum(row["phase1_completed"] for row in rows)
    phase2 = sum(row["phase2_completed"] for row in rows)
    reward = round(phase1 * PHASE_REWARDS[0] + phase2 * PHASE_REWARDS[1], 2)
    return {"tasks": len(rows), "phase1_passed": phase1, "phase2_passed": phase2,
            "reward": reward, "normalized_reward": round(100 * reward / len(rows), 2)}


def score(rows):
    if not rows:
        raise ValueError("The run has no tasks to score.")
    if any(row["phase2_completed"] and not row["phase1_completed"] for row in rows):
        raise ValueError("A task passed phase 2 without phase 1; check the run's results.")
    by_category, by_database = defaultdict(list), defaultdict(list)
    for row in rows:
        by_category[row["original_data"]["category"]].append(row)
        by_database[row["original_data"]["selected_database"]].append(row)
    return {
        "overall": _summary(rows),
        "by_category": {name: _summary(items) for name, items in sorted(by_category.items())},
        "by_database": {name: _summary(items) for name, items in sorted(by_database.items())},
    }


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Pass the run's results.jsonl.")
    with Path(sys.argv[1]).open() as source:
        print(json.dumps(score([json.loads(line) for line in source if line.strip()]), indent=2))
