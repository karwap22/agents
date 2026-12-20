"""Rank schema fields and find declared join paths between the matched tables."""

import math
import re
from collections import Counter, defaultdict, deque

from semantic_context import jsonb_fields


STOP_WORDS = set("a an and are as at be by can could for from give how i in is it me of on or please show that the to was what when which with would you".split())


def tokens(text):
    return [word for word in re.findall(r"[a-z]+|\d+", text.lower()) if word not in STOP_WORDS]


def keyword_ranking(query, documents):
    if not documents:
        return []
    term_counts = [Counter(tokens(document)) for document in documents]
    lengths = [sum(counts.values()) for counts in term_counts]
    average = sum(lengths) / len(lengths)
    terms = set(tokens(query))
    weights = {}
    for term in terms:
        frequency = sum(term in counts for counts in term_counts)
        weights[term] = math.log1p((len(documents) - frequency + 0.5) / (frequency + 0.5))
    scores = []
    for index, counts in enumerate(term_counts):
        length_penalty = 1.2 * (0.25 + 0.75 * lengths[index] / average) if average else 1.2
        scores.append(sum(weights[term] * counts[term] * 2.2 / (counts[term] + length_penalty)
                          for term in sorted(terms) if counts[term]))
    return sorted((i for i, score in enumerate(scores) if score > 0), key=lambda i: (-scores[i], i))


def field_catalog(metadata):
    catalog = {}
    for table in metadata:
        name = table["name"]
        label = name.rsplit(".", 1)[-1]
        for column in table["columns"]:
            meaning = column.get("description", "")
            if isinstance(meaning, dict):
                meaning = meaning.get("column_meaning", "")
            catalog[name, column["name"]] = f"{label} {column['name']} {column['type']} {meaning}"
        for field in jsonb_fields(table):
            path = " ".join(map(str, field["path"]))
            key = (name, field["column"], *field["path"])
            catalog[key] = f"{label} {field['column']} {path} {field['value_type']} {field['meaning']}"
    return catalog


def declared_join_paths(metadata, tables):
    known = {table["name"]: {column["name"] for column in table["columns"]} for table in metadata}
    graph = defaultdict(list)
    for table in metadata:
        origin = table["name"]
        for key in table["foreign_keys"]:
            target, _, column = key["references"].rpartition(".")
            if key["column_name"] not in known[origin] or column not in known.get(target, ()):
                continue
            edge = (f"{origin}.{key['column_name']}", key["references"])
            graph[origin].append((target, edge))
            graph[target].append((origin, edge))

    selected = sorted(set(tables))
    joins = set()
    for index, start in enumerate(selected[:-1]):
        paths = {start: ()}
        pending = deque([start])
        while pending:
            current = pending.popleft()
            for neighbor, edge in sorted(graph[current]):
                if neighbor not in paths:
                    paths[neighbor] = (*paths[current], edge)
                    pending.append(neighbor)
        for target in selected[index + 1:]:
            joins.update(paths.get(target, ()))
    return [{"from": source, "to": target} for source, target in sorted(joins)]
