"""Test whether formulas the agent builds as working SQL help it answer questions.

The agent drafts each formula a question names, simple ones first, and retries drafts that don't run. The model then
answers with the short brief plus those formulas, which it can query like tables. The brief alone is the comparison, and
its answers come from an earlier evaluate_knowledge.py run.

  ../venv/bin/python evaluate_formula_layer.py preview --half 1
  ../venv/bin/python evaluate_formula_layer.py run --half 1 --brief <sql-answers>.jsonl --output <new-file>.jsonl --max-calls 290
  ../venv/bin/python evaluate_formula_layer.py score --half 1 --brief <sql-answers>.jsonl <file>.jsonl      # local and free
"""

import argparse
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

from evaluate_crypto import extract_sql, results_match, task_knowledge
from evaluate_knowledge import MAX_TOKENS, build_prompt, collect, load_database, load_tasks, local_executor, model_answer, read_answers
from harness.compare_runs import _sign_test
from knowledge_brief import _mentions


USED_BEFORE = {"crypto", "museum", "solar"}  # experiment 14
TRIES = 3
SETUPS = ("brief", "formulas", "brief+retry", "formulas+retry")
COMPARISONS = (("brief", "formulas"), ("brief", "brief+retry"), ("formulas", "formulas+retry"), ("brief+retry", "formulas+retry"))
LEADING_WITH = re.compile(r"^(?:\s|--[^\n]*\n|/\*.*?\*/)*with\s+(recursive\s+)?", re.IGNORECASE | re.DOTALL)

DRAFT_INSTRUCTIONS = """Write one read-only PostgreSQL query that calculates the business metric named at the end, so that other \
queries can use it like a table. First decide what one row of the metric describes, at the most detailed level the definition allows. \
Start with a comment line in the form "-- rows: One row per ...". Return the unique key of that row first, then the IDs of the \
linked records you used, then the metric as "value", with every column name different. If the metric is a single figure, return one \
row with 1 as its key. Follow the definitions literally, including any factor of 100. If an input is missing or a denominator is \
zero, the value is NULL. Do not round, filter or sort. Use only the tables and columns below. Return SQL only, without Markdown."""

FORMULA_NOTE = """These formulas are already built and tested to run. Query them by name like tables, and join on their ID columns. \
Use their value instead of calculating the formula again. Do not define them yourself."""


def halves():
    names = sorted({task["selected_database"] for task in load_tasks().values()} - USED_BEFORE)
    return names[::2], names[1::2]


def relation_name(name):
    words = re.sub(r"\(.*?\)", "", name).lower()
    return "metric_" + re.sub(r"[^a-z0-9]+", "_", words).strip("_")[:50]


def _children(entry):
    children = entry["children_knowledge"]
    return children if isinstance(children, list) else []


def formulas_for(task, entries):
    """Return the ids of formulas the question names, and of those they build on."""
    by_id = {entry["id"]: entry for entry in entries}
    waiting, found = [entry["id"] for entry in entries if _mentions(task["query"], entry)], set()
    while waiting:
        id = waiting.pop()
        if id in by_id and id not in found:
            found.add(id)
            waiting += _children(by_id[id])
    return sorted(id for id in found if by_id[id]["type"] == "calculation_knowledge")


def without(ids, skipped):
    """Leave out formulas named as "database: id", which then count as not built."""
    unknown = set(skipped) - {f"{name}: {id}" for name in ids for id in ids[name]}
    if unknown:
        raise ValueError(f"No such formula to skip: {', '.join(sorted(unknown))}")
    return {name: [id for id in ids[name] if f"{name}: {id}" not in skipped] for name in ids}


def in_layers(ids, entries):
    """Group formulas so that each comes after the ones it builds on."""
    children = {entry["id"]: set(_children(entry)) & set(ids) - {entry["id"]} for entry in entries if entry["id"] in ids}
    layers, placed = [], set()
    while len(placed) < len(children):
        waiting = [id for id in sorted(children) if id not in placed]
        layer = [id for id in waiting if children[id] <= placed] or waiting  # a loop is built as one layer
        layers.append(layer)
        placed.update(layer)
    return layers


def attach(sql, formulas):
    """Add the formulas a query uses, and those they use, in front of it as WITH clauses. formulas are in build order."""
    needed, text = [], sql
    for formula in reversed(formulas):
        if re.search(rf"\b{formula['relation']}\b", text):
            needed.insert(0, formula)
            text += "\n" + formula["sql"]
    if not needed:
        return sql
    clauses = ",\n".join(f"{formula['relation']} AS (\n{formula['sql'].strip().rstrip(';')}\n)" for formula in needed)
    existing = LEADING_WITH.match(sql)
    if not existing:
        return f"WITH {clauses}\n{sql}"
    return f"WITH {'RECURSIVE ' if existing.group(1) else ''}{clauses},\n{sql[existing.end():]}"


def check_formula(sql, run):
    """Return (sql, columns) for a usable formula, or raise ValueError saying what is wrong with it."""
    columns, rows = run(sql)
    if len(columns) < 2 or columns[-1] != "value" or len(set(columns)) != len(columns):
        raise ValueError(f'Return a key first and "value" last, with different column names. Got: {", ".join(columns)}.')
    keys = [str(row[0]) for row in rows if row[0] is not None]
    if not rows:
        raise ValueError("The query returned no rows.")
    if len(set(keys)) != len(rows):
        raise ValueError(f"The first column, {columns[0]}, must be a unique key without missing values.")
    if all(row[-1] is None for row in rows):
        raise ValueError("Every value is missing.")
    if any(isinstance(row[-1], float) for row in rows):  # ROUND(value, 2) needs numeric
        names = ", ".join(f'"{column}"' for column in columns[:-1])
        sql = f"SELECT {names}, value::numeric AS value FROM (\n{sql.strip().rstrip(';')}\n) AS formula"
        run(sql)
    return sql, columns


def _describe(formulas):
    return "\n".join(f"- {item['relation']}: {item['name']}. {item['rows']} Columns: {', '.join(item['columns'])}" for item in formulas)


def _failures(failures):
    return [f"This earlier query failed:\n{sql}\nError: {error}\nCorrect it." for sql, error in failures[-1:]]


def draft_prompt(entry, database, formulas, failures):
    definitions = "\n".join(f"- {item['knowledge']}: {item['description']} Definition: {item['definition']}"
                            for item in task_knowledge({"external_knowledge": [entry["id"]]}, database["entries"]))
    parts = [DRAFT_INSTRUCTIONS, f"Database schema:\n{database['schema']}", f"Column meanings:\n{database['meanings']}",
             f"Business definitions:\n{definitions}"]
    if formulas:
        parts.append(f"{FORMULA_NOTE}\n{_describe(formulas)}")
    return "\n\n".join([*parts, f"Metric: {entry['knowledge']}", *_failures(failures)])


def question_prompt(task, database, formulas, failure):
    prompt = build_prompt("sql", "brief", task, database)
    if formulas:
        start = prompt.rindex("Question: ")
        prompt = f"{prompt[:start]}{FORMULA_NOTE}\n{_describe(formulas)}\n\n{prompt[start:]}"
    return "\n\n".join([prompt, *_failures([failure] if failure else [])])


def _ask(jobs, answer, path, setup, max_calls, workers):
    """Ask what is missing, unless that would go over the call limit. Return {(test, task, arm): answer}."""
    saved = read_answers(path) if Path(path).exists() else []
    done = {(row["test"], row["task"], row["arm"]) for row in saved}
    room = max(0, max_calls - len(saved))
    waiting = [job for job in jobs if (job["test"], job["task"], job["arm"]) not in done]
    if waiting[:room]:
        collect(waiting[:room], answer, path, setup, workers)
    if len(waiting) > room:
        raise RuntimeError(f"Reached the limit of {max_calls} calls with {len(waiting) - room} still to ask.")
    return {(row["test"], row["task"], row["arm"]): row["answer"] for row in read_answers(path)} if Path(path).exists() else {}


def _error(error):
    return "\n".join(str(error).splitlines()[:3])


def build_formulas(ids, databases, answer, execute, path, setup, max_calls, workers=4):
    """Draft every formula, simple ones first. ids maps a database to formula ids. Return the usable ones in build order."""
    layers = {name: in_layers(ids[name], databases[name]["entries"]) for name in ids}
    built = {name: [] for name in ids}
    for depth in range(max(map(len, layers.values()), default=0)):
        open_items = [(name, id) for name in sorted(ids) if depth < len(layers[name]) for id in layers[name][depth]]
        failures, ready = defaultdict(list), {}
        for number in range(1, TRIES + 1):
            jobs = []
            for name, id in open_items:
                entries = databases[name]["entries"]
                entry = next(item for item in entries if item["id"] == id)
                uses = {item["id"] for item in task_knowledge({"external_knowledge": [id]}, entries)}
                jobs.append({"test": "formula", "task": f"{name}: {id}", "arm": f"try {number}", "prompt": draft_prompt(
                    entry, databases[name], [item for item in built[name] if item["id"] in uses], failures[name, id])})
            answers = _ask(jobs, answer, path, setup, max_calls, workers)
            still_open = []
            for name, id in open_items:
                sql = extract_sql(answers["formula", f"{name}: {id}", f"try {number}"])
                try:
                    checked, columns = check_formula(sql, lambda query: execute(name, attach(query, built[name])))
                except ValueError as error:
                    failures[name, id].append((sql, _error(error)))
                    still_open.append((name, id))
                    continue
                label = next(item["knowledge"] for item in databases[name]["entries"] if item["id"] == id)
                rows = re.search(r"--\s*rows:\s*(.+)", sql, re.IGNORECASE)
                ready[name, id] = {"id": id, "name": label, "relation": relation_name(label), "sql": checked, "columns": columns,
                                   "rows": rows.group(1).strip() if rows else f"One row per {columns[0]}."}
            open_items = still_open
        for (name, _), formula in sorted(ready.items()):
            built[name].append(formula)
    return built


def answer_questions(tasks, databases, formulas, briefs, answer, execute, path, setup, max_calls, workers=4):
    """Return {task: {setup: SQL}}. briefs maps a task to its earlier answer with the brief alone."""
    def usable(task):
        ids = formulas_for(task, databases[task["selected_database"]]["entries"])
        return [item for item in formulas[task["selected_database"]] if item["id"] in ids]

    jobs = [{"test": "question", "task": task["instance_id"], "arm": "formulas",
             "prompt": question_prompt(task, databases[task["selected_database"]], usable(task), None)}
            for task in tasks if usable(task)]
    saved = _ask(jobs, answer, path, setup, max_calls, workers)
    answers = {}
    for task in tasks:
        name = task["instance_id"]
        answers[name] = {"brief": extract_sql(briefs[name])}
        # Without a usable formula the prompt would be the brief's, so its answer stands for both.
        answers[name]["formulas"] = extract_sql(saved.get(("question", name, "formulas"), briefs[name]))
    retries = []
    for task in sorted(tasks, key=lambda task: task["selected_database"]):
        name, database = task["instance_id"], task["selected_database"]
        for arm in ("brief", "formulas") if usable(task) else ("brief",):
            offered = usable(task) if arm == "formulas" else []
            try:
                execute(database, attach(answers[name][arm], offered))
            except ValueError as error:
                retries.append({"test": "question", "task": name, "arm": f"{arm}+retry", "prompt": question_prompt(
                    task, databases[database], offered, (answers[name][arm], _error(error)))})
    saved = _ask(retries, answer, path, setup, max_calls, workers)
    for task in tasks:
        name = task["instance_id"]
        for arm in ("brief", "formulas"):
            source = arm if usable(task) else "brief"
            retried = saved.get(("question", name, f"{source}+retry"))
            answers[name][f"{arm}+retry"] = extract_sql(retried) if retried is not None else answers[name][arm]
    return answers


def score_answers(answers, tasks, formulas, execute):
    """Run each setup's SQL and compare its result with the reference query's."""
    passed, errors, unscored = {arm: {} for arm in SETUPS}, dict.fromkeys(SETUPS, 0), {}
    used = {"tasks": 0, "correct": 0}
    for name in sorted(answers, key=lambda name: (tasks[name]["selected_database"], name)):
        task, database = tasks[name], tasks[name]["selected_database"]
        try:
            reference = execute(database, task["sol_sql"][0])
        except ValueError as error:
            unscored[name] = f"The reference query failed: {error}"
            continue
        for arm in SETUPS:
            offered = formulas[database] if arm.startswith("formulas") else []
            sql = attach(answers[name][arm], offered)
            try:
                passed[arm][name] = results_match(execute(database, sql), reference, task["conditions"])
            except ValueError:
                errors[arm] += 1
                passed[arm][name] = False
            if arm == "formulas" and sql != answers[name][arm]:
                used["tasks"] += 1
                used["correct"] += passed[arm][name]
    comparisons = {}
    for before, after in COMPARISONS:
        gained = [name for name, ok in passed[after].items() if ok and not passed[before][name]]
        lost = [name for name, ok in passed[before].items() if ok and not passed[after][name]]
        comparisons[f"{before} -> {after}"] = {"gained": gained, "lost": lost, "p_value": _sign_test(len(gained), len(lost))}
    return {"scored": len(passed["brief"]), "unscored": unscored, "used_a_formula": used, "comparisons": comparisons,
            "arms": {arm: {"correct": sum(passed[arm].values()), "sql_errors": errors[arm]} for arm in SETUPS}}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("preview", "Count formulas and questions."), ("run", "Ask the model. Uses the API key."),
                       ("score", "Score saved answers locally.")):
        command = commands.add_parser(name, help=text)
        command.add_argument("--half", type=int, choices=(1, 2), required=True)
        if name != "preview":
            command.add_argument("--brief", type=Path, required=True, help="Answers of evaluate_knowledge.py's sql test.")
            command.add_argument("--skip", action="append", default=[], metavar="'DATABASE: ID'",
                                 help="Count this formula as not built. Give the same ones to run and score.")
        if name == "run":
            command.add_argument("--output", type=Path, required=True, help="JSONL file to add answers to.")
            command.add_argument("--max-calls", type=int, required=True, help="Stop before the file holds more answers than this.")
            command.add_argument("--workers", type=int, default=4, help="Calls to have open at once.")
        if name == "score":
            command.add_argument("output", type=Path)
    args = parser.parse_args()

    everything = load_tasks()
    databases = {name: load_database(name) for name in halves()[args.half - 1]}
    tasks = [task for task in everything.values() if task["selected_database"] in databases and task["category"] == "Query"
             and formulas_for(task, databases[task["selected_database"]]["entries"])]
    ids = {name: sorted({id for task in tasks if task["selected_database"] == name
                         for id in formulas_for(task, databases[name]["entries"])}) for name in databases}
    if args.command == "preview":
        print(f"{len(databases)} databases, {sum(map(len, ids.values()))} formulas, {len(tasks)} questions. "
              f"At least {sum(map(len, ids.values())) + len(tasks)} calls, before retries.")
        return
    url = os.getenv("EVAL_DATABASE_URL")
    if not url:
        sys.exit("Set EVAL_DATABASE_URL to the local BIRD PostgreSQL URL.")
    from llm import MODEL

    execute = local_executor(url)
    briefs = {row["task"]: row for row in read_answers(args.brief) if row["arm"] == "brief"}
    setup = {"model": MODEL, "thinking": True, "max_tokens": MAX_TOKENS[True]}
    if any(briefs[task["instance_id"]].get(key) != value for task in tasks for key, value in setup.items()):
        sys.exit("The brief answers come from a different model or setting.")
    briefs = {name: row["answer"] for name, row in briefs.items()}
    # Scoring replays the saved answers, so it must never need a new one.
    limit = args.max_calls if args.command == "run" else len(read_answers(args.output))
    options = {"path": args.output, "setup": setup, "max_calls": limit, "workers": getattr(args, "workers", 1)}
    answer = model_answer(True) if args.command == "run" else None
    formulas = build_formulas(without(ids, args.skip), databases, answer, execute, **options)
    answers = answer_questions(tasks, databases, formulas, briefs, answer, execute, **options)
    rows = read_answers(args.output)
    report = {"half": args.half, "calls": len(rows), "tokens": sum(row["tokens"] for row in rows),
              "cut_off": sum(row["finish_reason"] == "length" for row in rows),
              "formulas": sum(map(len, ids.values())), "formulas_built": sum(map(len, formulas.values())),
              "formulas_skipped": args.skip}
    if args.command == "score":
        report |= score_answers(answers, everything, formulas, execute)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
