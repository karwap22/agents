"""Measure field retrieval locally on BIRD Crypto and Solar without generating SQL."""

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from evaluate_crypto import DATASET_PATH, PUBLIC_DATA_PATH, add_column_meanings, select_tasks
from field_search import field_catalog, keyword_ranking


EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
TOP_K = (5, 10, 20)
METHODS = ("keyword", "embeddings", "hybrid")


def hybrid_ranking(*rankings):
    scores = Counter()
    for ranking in rankings:
        for rank, index in enumerate(ranking, start=1):
            scores[index] += 1 / (60 + rank)
    return sorted(scores, key=lambda i: (-scores[i], i))


def public_catalog(database):
    from sqlglot import exp, parse_one

    folder = PUBLIC_DATA_PATH / database
    source = (folder / f"{database}_schema.txt").read_text()
    # shortcut: these BIRD schema exports place the closing table delimiter on its own line.
    ddls = re.findall(r"^CREATE TABLE .*?^\s*\);", source, re.MULTILINE | re.DOTALL)
    if not ddls:
        raise ValueError(f"No CREATE TABLE definitions found for {database}.")
    schema = {}
    for ddl in ddls:
        table = parse_one(ddl, read="postgres").this
        schema[table.this.name] = {
            column.name: column.kind.sql(dialect="postgres").lower()
            for column in table.expressions if isinstance(column, exp.ColumnDef)
        }

    definitions = json.loads((folder / f"{database}_column_meaning_base.json").read_text())
    metadata = add_column_meanings([
        {"name": table, "columns": [{"name": name, "type": kind} for name, kind in columns.items()]}
        for table, columns in schema.items()
    ], {key.lower(): value for key, value in definitions.items()}, database)

    return schema, field_catalog(metadata)


def required_fields(sql, schema):
    from sqlglot import exp, parse_one
    from sqlglot.optimizer.qualify import qualify
    from sqlglot.optimizer.scope import Scope, traverse_scope, walk_in_scope

    tree = qualify(parse_one(sql, read="postgres"), schema=schema, dialect="postgres",
                   identify=False, validate_qualify_columns=False)
    json_nodes = (exp.JSONExtract, exp.JSONExtractScalar, exp.JSONBExtract, exp.JSONBExtractScalar)
    casts = (exp.Cast, exp.TryCast, exp.Paren)

    def resolve(node, scope):
        if isinstance(node, casts):
            return resolve(node.this, scope)
        if isinstance(node, json_nodes):
            parent = resolve(node.this, scope)
            if not parent:
                return None
            path = node.expression
            if isinstance(path, exp.JSONPath):
                keys = []
                for part in path.expressions:
                    if isinstance(part, exp.JSONPathKey):
                        keys.append(part.name)
                    elif isinstance(part, exp.JSONPathSubscript) and isinstance(part.this, int):
                        keys.append(part.this)
                    elif not isinstance(part, exp.JSONPathRoot):
                        return None
                return (*parent, *keys)
            if isinstance(path, exp.Literal) and path.is_string and re.fullmatch(r"\{[\w,-]+\}", path.this):
                return (*parent, *path.this[1:-1].split(","))
            return None
        if isinstance(node, exp.Column):
            while scope and node.table not in scope.sources:
                scope = scope.parent
            if not scope:
                return None
            source = scope.sources[node.table]
            if isinstance(source, exp.Table) and node.name in schema.get(source.name, {}):
                return source.name, node.name
            if isinstance(source, Scope):
                outputs = [item for item in source.expression.selects if item.alias_or_name == node.name]
                if len(outputs) == 1:
                    return resolve(outputs[0].unalias(), source)
        return None

    fields = set()
    for scope in traverse_scope(tree):
        for node in walk_in_scope(scope.expression):
            if isinstance(node, (exp.Column, *json_nodes)):
                field = resolve(node, scope)
                if field:
                    fields.add(field)
    # A leaf record already names its physical column and parent path.
    prefixes = {field[:length] for field in fields for length in range(2, len(field))}
    return fields - prefixes


def measure_retrieval(ranked, required):
    return {
        k: {"found": len(set(ranked[:k]) & required), "all_found": required <= set(ranked[:k])}
        for k in TOP_K
    }


def summarize(tasks):
    total_required = sum(task["required"] for task in tasks)
    return {
        "tasks": len(tasks),
        "required": total_required,
        "in_catalog": sum(task["in_catalog"] for task in tasks),
        "results": {name: {
            k: {
                "recall": round(sum(task["scores"][name][k]["found"] for task in tasks) / total_required, 4),
                "all_found": sum(task["scores"][name][k]["all_found"] for task in tasks),
            }
            for k in TOP_K
        } for name in METHODS},
    }


def evaluate(database, rows, public_questions, embedder):
    import numpy as np

    schema, catalog = public_catalog(database)
    keys, documents = list(catalog), list(catalog.values())
    tasks = select_tasks(rows, database, all_queries=True)
    results = []
    vectors = np.stack(list(embedder.passage_embed(documents)))
    questions = [public_questions[task["instance_id"]] for task in tasks]
    for task, question, query_vector in zip(tasks, questions, embedder.query_embed(questions), strict=True):
        if len(task.get("sol_sql", [])) != 1:
            raise ValueError(f"A single reference query is required for {task['instance_id']}.")
        required = required_fields(task["sol_sql"][0], schema)
        if not required:
            raise ValueError(f"No reference fields resolved for {task['instance_id']}.")
        keyword = keyword_ranking(question, documents)
        dense = np.argsort(-(vectors @ query_vector), kind="stable").tolist()
        rankings = {"keyword": keyword, "embeddings": dense, "hybrid": hybrid_ranking(keyword, dense)}
        results.append({
            "instance_id": task["instance_id"],
            "required": len(required),
            "in_catalog": len(required & catalog.keys()),
            "scores": {name: measure_retrieval([keys[i] for i in ranking], required)
                       for name, ranking in rankings.items()},
        })
    return {
        "database": database,
        "catalog_fields": len(catalog),
        **summarize(results),
        "per_task": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", help="A local FastEmbed cache containing the downloaded embedding model.")
    parser.add_argument("--output", type=Path, help="Save the report to a new local file.")
    args = parser.parse_args()

    try:
        from fastembed import TextEmbedding
        import sqlglot  # noqa: F401
    except ImportError as error:
        parser.exit(1, f"Install the optional retrieval dependencies (fastembed==0.9.1, sqlglot==28.10.1): {error}\n")

    model = TextEmbedding(model_name=EMBEDDING_MODEL, cache_dir=args.cache_dir, threads=2, local_files_only=True)
    with DATASET_PATH.open() as source:
        rows = [json.loads(line) for line in source if line.strip()]
    with (PUBLIC_DATA_PATH / "bird_interact_data.jsonl").open() as source:
        public_questions = {task["instance_id"]: task["query"] for task in map(json.loads, source) if "query" in task}
    databases = [evaluate(database, rows, public_questions, model) for database in ("crypto", "solar")]
    report = {
        "embedding_model": EMBEDDING_MODEL,
        "overall": summarize([task for db in databases for task in db["per_task"]]),
        "databases": databases,
    }
    if args.output:
        with args.output.open("x") as target:
            json.dump(report, target, indent=2)
    print(json.dumps({**report, "databases": [{k: v for k, v in db.items() if k != "per_task"}
                                              for db in report["databases"]]}, indent=2))


if __name__ == "__main__":
    main()
