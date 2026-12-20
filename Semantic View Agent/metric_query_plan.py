"""Compile the read-only, single-relation subset for the metric plan pilot."""

import math
import re

from psycopg.sql import Identifier, Literal


PLAN_GUIDANCE = """Return exactly one JSON object for the requested report. The required metric relation already contains its metric values. Use only its listed columns. Put the output fields in the exact requested order. Add a limit, an aggregate, or a sort only when the question calls for it. Highest individual rows use sorting and limit; a maximum per group uses an aggregate.

The object has select (required array), where (optional array), order_by (optional array), and limit (optional positive integer). A select item is a source-column string, an object with column and optional as/round, or an object with aggregate and optional column/as/round/where. Supported aggregates are count, avg, min, max, sum, and percent. Use round as a property, never as an aggregate. Plain selected columns become grouping dimensions if any aggregate is selected. Omit column for count(*) or percent. Top-level where filters all rows; an aggregate's where filters only its own numerator or calculation. Put conditions for a count that must preserve zero-count groups inside the count. Percent divides the filtered count by all rows after the top-level where.

Each filter has column, op, and value. Operators are eq, ne, lt, le, gt, ge, is_null, and is_not_null. Omit value for the last two. Dates are ISO strings. Each order_by item has by (a listed column or output alias) and direction (asc or desc). An alias always sorts by the value before rounding.

Example, “For each team, show team then count of active records. Include teams with zero active records.”
{"select":["team",{"aggregate":"count","as":"active_count","where":[{"column":"active","op":"eq","value":true}]}]}

Example, “Show ID then score rounded to 1 decimal for the four highest defined scores.”
{"select":["item_id",{"column":"score","round":1}],"where":[{"column":"score","op":"is_not_null"}],"order_by":[{"by":"score","direction":"desc"}],"limit":4}

Example, “Give the count of valid records and the percent of valid records above 0.25, rounded to 2 decimals.”
{"select":[{"aggregate":"count","as":"valid_count"},{"aggregate":"percent","as":"above_pct","round":2,"where":[{"column":"measure","op":"gt","value":0.25}]}],"where":[{"column":"measure","op":"is_not_null"}]}

These examples illustrate the format. Use the actual columns and requirements of the current question. If a repair diagnostic is supplied, return a corrected entire plan."""

COMPARISONS = {"eq": "=", "ne": "<>", "lt": "<", "le": "<=", "gt": ">", "ge": ">="}
AGGREGATES = {"count", "avg", "min", "max", "sum", "percent"}


def _object(value, allowed, label):
    if not isinstance(value, dict) or value.keys() - allowed:
        raise ValueError(f"Use only {', '.join(sorted(allowed))} in {label}.")


def _items(value, label):
    if not isinstance(value, list):
        raise ValueError(f"{label} must be an array.")
    return value


def compile_metric_plan(plan, metric):
    _object(plan, {"select", "where", "order_by", "limit"}, "the plan")
    columns = metric["columns"]

    def column(name):
        if not isinstance(name, str) or name not in columns:
            raise ValueError(f"Unknown relation column: {name!r}.")
        return Identifier(name).as_string()

    def filters(items):
        predicates = []
        for item in _items(items, "where"):
            _object(item, {"column", "op", "value"}, "a filter")
            field = column(item.get("column"))
            op = item.get("op")
            if op in ("is_null", "is_not_null"):
                if "value" in item:
                    raise ValueError("Null predicates take no value.")
                predicates.append(f"{field} {'IS NULL' if op == 'is_null' else 'IS NOT NULL'}")
                continue
            value = item.get("value")
            if not isinstance(op, str) or op not in COMPARISONS or type(value) not in (str, int, float, bool):
                raise ValueError("A comparison needs a supported operator and a scalar value.")
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError("Filter numbers must be finite.")
            if isinstance(value, str) and "\0" in value:
                raise ValueError("Filter text cannot contain a NUL character.")
            predicates.append(f"{field} {COMPARISONS[op]} {Literal(value).as_string()}")
        return " AND ".join(predicates)

    items = _items(plan.get("select"), "select")
    if not items:
        raise ValueError("Select at least one output column or aggregate.")

    projections, dimensions, aliases = [], [], {}
    aggregated = False
    for item in items:
        if isinstance(item, str):
            item = {"column": item}
        _object(item, {"column", "aggregate", "where", "as", "round"}, "a select item")
        agg = item.get("aggregate")
        name = item.get("column")
        if agg is None:
            if "where" in item:
                raise ValueError("Use per-item filters only for aggregates.")
            expression = column(name)
            dimensions.append(expression)
        else:
            if not isinstance(agg, str) or agg not in AGGREGATES:
                raise ValueError(f"Unsupported aggregate: {agg!r}.")
            aggregated = True
            predicate = filters(item.get("where", []))
            suffix = f" FILTER (WHERE {predicate})" if predicate else ""
            if agg == "percent":
                if name is not None or not predicate:
                    raise ValueError("Percent needs its own filters and takes no column.")
                expression = f"(100.0 * COUNT(*){suffix} / NULLIF(COUNT(*), 0))"
            else:
                target = "*" if agg == "count" and name is None else column(name)
                expression = f"{agg.upper()}({target}){suffix}"

        alias = item.get("as", agg or name)
        if not isinstance(alias, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", alias) or alias in aliases:
            raise ValueError("Each output needs a unique column alias.")
        aliases[alias] = expression
        if "round" in item:
            precision = item["round"]
            if type(precision) is not int or not 0 <= precision <= 12:
                raise ValueError("Rounding precision must be an integer from 0 to 12.")
            expression = f"ROUND(({expression})::numeric, {precision})"
        projections.append(f"{expression} AS {Identifier(alias).as_string()}")

    relation = Identifier(metric["relation"]).as_string()
    parts = [f"SELECT {', '.join(projections)} FROM {relation}"]
    if predicate := filters(plan.get("where", [])):
        parts.append(f"WHERE {predicate}")
    if aggregated and dimensions:
        parts.append(f"GROUP BY {', '.join(dict.fromkeys(dimensions))}")

    ordering = []
    for item in _items(plan.get("order_by", []), "order_by"):
        _object(item, {"by", "direction"}, "an ordering item")
        name, direction = item.get("by"), item.get("direction")
        if direction not in ("asc", "desc"):
            raise ValueError("Ordering direction must be asc or desc.")
        expression = aliases.get(name) if isinstance(name, str) else None
        if expression is None:
            expression = column(name)
            if aggregated and expression not in dimensions:
                raise ValueError("A grouped query can order only by a grouping field or an output alias.")
        ordering.append(f"{expression} {direction.upper()}")
    if ordering:
        parts.append(f"ORDER BY {', '.join(ordering)}")
    if "limit" in plan:
        limit = plan["limit"]
        if type(limit) is not int or limit <= 0:
            raise ValueError("Limit must be a positive integer.")
        parts.append(f"LIMIT {limit}")
    return "\n".join(parts)
