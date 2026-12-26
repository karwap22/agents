"""Test with one model call per question whether business knowledge helps.

  sql   a clear question, with no definitions, all of them, or the short brief. The SQL is run and scored locally.
  ask   a vague question with hidden definitions, with or without the list of undefined terms. Scores what it asks.

  ../venv/bin/python evaluate_knowledge.py preview --test sql --limit 20
  ../venv/bin/python evaluate_knowledge.py run --test sql --limit 20 --output <new-file>.jsonl   # calls the model
  ../venv/bin/python evaluate_knowledge.py score <file>.jsonl                                    # local and free
"""

import argparse
import json
import os
import random
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from evaluate_crypto import DATASET_PATH, PUBLIC_DATA_PATH, execute_sql, extract_sql, results_match
from harness.compare_runs import _sign_test
from knowledge_brief import _mentions, knowledge_brief
from knowledge_gaps import gap_note, undefined_terms


ARMS = {"sql": ("none", "all", "brief"), "ask": ("brief", "gaps")}
COMPARISONS = {"sql": (("none", "all"), ("all", "brief"), ("none", "brief")), "ask": (("brief", "gaps"),)}
HELD_OUT = {"insider", "mental", "museum", "news", "polar", "robot", "solar", "vaccine", "virtual"}
SECONDS_BETWEEN_CALLS = 2  # 30 calls a minute, under NVIDIA's 40
MAX_TOKENS = {False: 2_048, True: 20_000}  # by thinking; at 10,000 a quarter of the trial's answers were cut off
CHARS_PER_TOKEN = 3.45  # measured on the harness pilot

SQL_INSTRUCTIONS = """Write one read-only PostgreSQL query that answers the question. Use only the tables and columns below. \
You have one reply and can't look anything up. Return SQL only, without Markdown or commentary."""

ASK_INSTRUCTIONS = """You will write a PostgreSQL query that answers the question. First, you may ask the user questions. \
Each one costs part of a small budget, so ask only what would change the query. Return only a JSON list of your questions, \
such as ["..."], or [] if you need none."""


def load_tasks():
    with DATASET_PATH.open() as source:
        return {task["instance_id"]: task for task in map(json.loads, source)}


def load_database(name):
    folder = PUBLIC_DATA_PATH / name
    with (folder / f"{name}_kb.jsonl").open() as source:
        entries = [json.loads(line) for line in source if line.strip()]
    return {"schema": (folder / f"{name}_schema.txt").read_text(),
            "meanings": (folder / f"{name}_column_meaning_base.json").read_text(), "entries": entries}


def split_entries(task, entries):
    """Return the definitions the benchmark shows for this task, and the ones it hides."""
    hidden = {item["deleted_knowledge"] for item in task["knowledge_ambiguity"]}
    return [entry for entry in entries if entry["id"] not in hidden], [entry for entry in entries if entry["id"] in hidden]


def flagged_terms(task, database):
    visible, _ = split_entries(task, database["entries"])
    return undefined_terms([task["amb_user_query"]], visible, database["schema"])


def eligible_tasks(test, tasks, databases):
    if test == "sql":
        return [task for task in tasks if task["category"] == "Query"]
    # Without a flagged term, both arms would get the same prompt.
    return [task for task in tasks if flagged_terms(task, databases[task["selected_database"]])]


def pick_tasks(tasks, limit):
    """Take turns between databases in a fixed random order, so a small run is the start of a larger one."""
    by_database = defaultdict(list)
    for task in tasks:
        by_database[task["selected_database"]].append(task)
    shuffled = random.Random(0)
    for group in by_database.values():
        shuffled.shuffle(group)
    turns = [(turn, name) for name, group in by_database.items() for turn in range(len(group))]
    return [by_database[name][turn] for turn, name in sorted(turns)][:limit]


def build_prompt(test, arm, task, database):
    if arm not in ARMS[test]:
        raise ValueError(f"The {test} test has no arm {arm}. Use one of: {', '.join(ARMS[test])}.")
    instructions, question, entries = SQL_INSTRUCTIONS, task["query"], database["entries"]
    if test == "ask":
        instructions, question = ASK_INSTRUCTIONS, task["amb_user_query"]
        entries, _ = split_entries(task, entries)
    parts = [instructions, f"Database schema:\n{database['schema']}", f"Column meanings:\n{database['meanings']}"]
    if arm == "all":
        parts.append("Business definitions:\n" + "\n".join(
            f"- {entry['knowledge']}: {entry['description']} Definition: {entry['definition']}" for entry in entries))
    elif arm != "none":
        parts.append("Business definitions:\n" + knowledge_brief([question], entries, can_look_up=False))
    if arm == "gaps":
        parts.append(gap_note(flagged_terms(task, database)))
    return "\n\n".join([*parts, f"Question: {question}"])


def build_jobs(test, limit, tasks, databases):
    picked = pick_tasks(eligible_tasks(test, tasks.values(), databases), limit)
    return [{"test": test, "task": task["instance_id"], "arm": arm,
             "prompt": build_prompt(test, arm, task, databases[task["selected_database"]])}
            for task in picked for arm in ARMS[test]]


def read_answers(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines()]


def collect(jobs, answer, path, setup, workers=4):
    """Save each answer as it arrives. Running it again asks only what is missing."""
    path = Path(path)
    saved = read_answers(path) if path.exists() else []
    if any(row.get(key) != value for row in saved for key, value in setup.items()):
        raise ValueError(f"{path} holds answers from a different model or setting. Use a new file.")
    done = {(row["test"], row["task"], row["arm"]) for row in saved}
    waiting = [job for job in jobs if (job["test"], job["task"], job["arm"]) not in done]
    lock = threading.Lock()

    def work(job):
        row = {key: job[key] for key in ("test", "task", "arm")} | setup | answer(job["prompt"])
        with lock, path.open("a") as output:
            output.write(json.dumps(row) + "\n")

    with ThreadPoolExecutor(workers) as pool:
        futures = [pool.submit(work, job) for job in waiting]
        try:
            for future in futures:
                future.result()
        except BaseException:
            pool.shutdown(cancel_futures=True)
            raise
    return len(waiting)


def model_answer(thinking, temperature=0):
    """Return a function that asks the model one prompt, at a pace the API allows."""
    from llm import chat_completion

    lock = threading.Lock()

    def answer(prompt):
        with lock:
            time.sleep(SECONDS_BETWEEN_CALLS)
        started = time.perf_counter()
        completion = chat_completion([{"role": "user", "content": prompt}], temperature=temperature,
                                     max_tokens=MAX_TOKENS[thinking],
                                     extra_body={"chat_template_kwargs": {"enable_thinking": thinking}})
        choice = completion.choices[0]
        return {"answer": choice.message.content or "", "finish_reason": choice.finish_reason,
                "tokens": completion.usage.total_tokens, "seconds": round(time.perf_counter() - started, 1)}

    return answer


def _totals(rows):
    return {"cut_off": sum(row["finish_reason"] == "length" for row in rows), "tokens": sum(row["tokens"] for row in rows)}


def _compare(test, passed):
    """List the tasks gained and lost between arms. passed maps an arm to {task: whether it passed}."""
    comparisons = {}
    for before, after in COMPARISONS[test]:
        gained = [name for name, ok in passed[after].items() if ok and not passed[before][name]]
        lost = [name for name, ok in passed[before].items() if ok and not passed[after][name]]
        comparisons[f"{before} -> {after}"] = {"gained": gained, "lost": lost, "p_value": _sign_test(len(gained), len(lost))}
    return comparisons


def _by_task(test, rows):
    """Return {task: {arm: row}} for tasks every arm answered, and why the others are left out."""
    grouped = defaultdict(dict)
    for row in rows:
        grouped[row["task"]][row["arm"]] = row
    complete = {name: arms for name, arms in grouped.items() if len(arms) == len(ARMS[test])}
    return complete, {name: "Not answered by every arm." for name in grouped if name not in complete}


def score_sql(rows, tasks, execute):
    """Run each saved query with execute(database, sql) and compare its result with the reference query's."""
    answers, unscored = _by_task("sql", rows)
    passed = {arm: {} for arm in ARMS["sql"]}
    errors = dict.fromkeys(ARMS["sql"], 0)
    for name in sorted(answers, key=lambda name: (tasks[name]["selected_database"], name)):
        task = tasks[name]
        try:
            reference = execute(task["selected_database"], task["sol_sql"][0])
        except ValueError as error:
            unscored[name] = f"The reference query failed: {error}"
            continue
        for arm, row in answers[name].items():
            try:
                result = execute(task["selected_database"], extract_sql(row["answer"]))
            except ValueError:
                errors[arm] += 1
                passed[arm][name] = False
            else:
                passed[arm][name] = results_match(result, reference, task["conditions"])
    scored = passed["none"]
    arms = {arm: {"correct": sum(passed[arm].values()), "sql_errors": errors[arm],
                  **_totals([answers[name][arm] for name in scored])} for arm in ARMS["sql"]}
    return {"scored": len(scored), "unscored": unscored, "arms": arms, "comparisons": _compare("sql", passed)}


def read_questions(answer):
    """Return the list of questions in an answer, or None if it isn't one."""
    try:
        questions = json.loads(extract_sql(answer))
    except json.JSONDecodeError:
        return None
    if not isinstance(questions, list) or not all(isinstance(question, str) for question in questions):
        return None
    return questions


def score_questions(rows, tasks, databases):
    """Count the hidden definitions each arm asked about by name, and its questions about wrongly flagged terms."""
    answers, unscored = _by_task("ask", rows)
    passed = {arm: {} for arm in ARMS["ask"]}
    counts = {arm: dict.fromkeys(("questions", "hidden_definitions", "hidden_asked_about", "false_alarm_questions",
                                  "unreadable"), 0) for arm in ARMS["ask"]}
    for name, arms in answers.items():
        database = databases[tasks[name]["selected_database"]]
        _, hidden = split_entries(tasks[name], database["entries"])
        false_alarms = [term for term in flagged_terms(tasks[name], database)
                        if not any(_mentions(term, entry) for entry in hidden)]
        for arm, row in arms.items():
            questions = read_questions(row["answer"])
            count = counts[arm]
            count["unreadable"] += questions is None
            questions = questions or []
            asked = sum(any(_mentions(question, entry) for question in questions) for entry in hidden)
            count["questions"] += len(questions)
            count["hidden_definitions"] += len(hidden)
            count["hidden_asked_about"] += asked
            count["false_alarm_questions"] += sum(any(term in question for term in false_alarms) for question in questions)
            passed[arm][name] = asked > 0
    for arm in ARMS["ask"]:
        counts[arm] |= _totals([arms[arm] for arms in answers.values()])
    return {"scored": len(answers), "unscored": unscored, "arms": counts, "comparisons": _compare("ask", passed)}


def local_executor(url):
    """Return execute(database, sql), which moves the connection pool to each database in turn."""
    from psycopg.conninfo import make_conninfo
    from postgres import get_pool

    current = None

    def execute(database, sql):
        nonlocal current
        if database != current:
            if current is not None:
                get_pool().close()
                get_pool.cache_clear()
            os.environ["DATABASE_URL"] = make_conninfo(url, dbname=database)
            current = database
        return execute_sql(sql)

    return execute


def score(path, held_out):
    tasks = load_tasks()
    rows = [row for row in read_answers(path) if not held_out or tasks[row["task"]]["selected_database"] in HELD_OUT]
    tests = {row["test"] for row in rows}
    if len(tests) != 1:
        raise ValueError(f"{path} must hold answers to exactly one test, not {sorted(tests)}.")
    if tests == {"ask"}:
        report = score_questions(rows, tasks, {name: load_database(name) for name in
                                               {tasks[row["task"]]["selected_database"] for row in rows}})
    else:
        url = os.getenv("EVAL_DATABASE_URL")
        if not url:
            sys.exit("Set EVAL_DATABASE_URL to the local BIRD PostgreSQL URL.")
        report = score_sql(rows, tasks, local_executor(url))
    return {"model": rows[0]["model"], "thinking": rows[0]["thinking"], **report}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("preview", "Count the calls and tokens a run would use."), ("run", "Ask the model. Uses the API key.")):
        command = commands.add_parser(name, help=text)
        command.add_argument("--test", choices=ARMS, required=True)
        command.add_argument("--limit", type=int, help="Number of tasks. All eligible tasks by default.")
        if name == "run":
            command.add_argument("--thinking", action="store_true", help="Let the model reason before it answers.")
            command.add_argument("--workers", type=int, default=4, help="Calls to have open at once.")
            command.add_argument("--output", type=Path, required=True, help="JSONL file to add answers to.")
    command = commands.add_parser("score", help="Score saved answers locally.")
    command.add_argument("answers", type=Path)
    command.add_argument("--held-out", action="store_true", help="Only the databases not used to choose the gap rule.")
    args = parser.parse_args()

    if args.command == "score":
        print(json.dumps(score(args.answers, args.held_out), indent=2))
        return
    tasks = load_tasks()
    databases = {name: load_database(name) for name in sorted({task["selected_database"] for task in tasks.values()})}
    jobs = build_jobs(args.test, args.limit, tasks, databases)
    if args.command == "preview":
        prompts = sum(len(job["prompt"]) for job in jobs)
        print(f"{len(jobs) // len(ARMS[args.test])} tasks, {len(jobs)} calls, about {prompts / CHARS_PER_TOKEN:,.0f} prompt tokens")
        return
    from llm import MODEL

    setup = {"model": MODEL, "thinking": args.thinking, "max_tokens": MAX_TOKENS[args.thinking]}
    asked = collect(jobs, model_answer(args.thinking), args.output, setup, args.workers)
    print(f"Saved {asked} new answers to {args.output}")


if __name__ == "__main__":
    main()
