"""Verify the simple ordered top-one shape used in the recency pilot."""

from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, build_scope, walk_in_scope


def _field(expression, alias):
    if isinstance(expression, (exp.Cast, exp.Paren)):
        return _field(expression.this, alias)
    if isinstance(expression, (exp.JSONExtract, exp.JSONExtractScalar)) and isinstance(expression.expression, exp.JSONPath):
        root = _field(expression.this, alias)
        parts = expression.expression.expressions[1:]
        if root and all(isinstance(part, exp.JSONPathKey) for part in parts):
            return (*root, *(part.name for part in parts))
    if isinstance(expression, exp.Column) and expression.table == alias:
        return (expression.name,)
    return ()


def _uses_value(nodes, alias, value):
    return any(isinstance(node, exp.Column) and node.table == alias and node.name == value
               for expression in nodes for node in walk_in_scope(expression))


def _bounded_by_max(readings, expected, value):
    for max_scope, max_alias, sources in readings:
        query = max_scope.expression
        if (not isinstance(query, exp.Select) or len(sources) != 1 or max_scope.external_columns
                or any(query.args.get(key) for key in ("where", "distinct", "group", "having", "limit", "offset"))):
            continue
        projections = query.selects
        aggregate = projections[0].unalias() if len(projections) == 1 else None
        if not isinstance(aggregate, exp.Max) or _field(aggregate.this, max_alias) != expected:
            continue

        other, reading_alias, _ = next(item for item in readings if item[0] is not max_scope)
        selection = other.expression.args.get("where")
        if not selection or other.external_columns or not _uses_value(other.expression.selects, reading_alias, value):
            continue
        filters = selection.this.flatten() if isinstance(selection.this, exp.And) else (selection.this,)
        for condition in filters:
            if isinstance(condition, exp.EQ):
                for field, scalar in ((condition.this, condition.expression), (condition.expression, condition.this)):
                    if _field(field, reading_alias) == expected and isinstance(scalar, exp.Subquery) and scalar.this is query:
                        return True
    return False


def global_latest_issue(sql, schema, contract):
    table = contract["table"]
    value = contract["value"]
    expected = contract.get("order_by")
    clock_tables = set(contract.get("clock_tables", []))
    order_hint = f" Order descending by {' → '.join(expected)}." if expected else " State your choice of recency clock or proxy."
    hint = (f"Select one global {table} row supplying {value} before joining it to the rest of the query."
            f" Use an uncorrelated SELECT with descending ORDER BY and LIMIT 1.{order_hint}")
    try:
        tree = qualify(parse_one(sql, read="postgres"), schema=schema, dialect="postgres",
                       identify=False, validate_qualify_columns=False)
        root = build_scope(tree)
        if root is None:
            return hint

        # shortcut: verify explicit top-one SELECTs and unique-key MAX; extend before accepting window filters.
        readings = []
        seen = set()
        pending = [root]
        while pending:
            scope = pending.pop()
            if scope in seen:
                continue
            seen.add(scope)
            sources = {alias: pair[1] for alias, pair in scope.selected_sources.items()}
            pending.extend(source for source in sources.values() if isinstance(source, Scope))
            pending.extend(scope.subquery_scopes + scope.union_scopes)
            for alias, source in sources.items():
                if isinstance(source, exp.Table) and source.name == table:
                    readings.append((scope, alias, sources))

        if (len(readings) == 2 and readings[0][0] is not readings[1][0] and expected
                and contract.get("unique_order") and _bounded_by_max(readings, tuple(expected), value)):
            return None
        if len(readings) != 1:
            return hint
        scope, alias, sources = readings[0]
        query = scope.expression
        if not isinstance(query, exp.Select) or scope.external_columns:
            return hint
        if any(not isinstance(source, exp.Table) or source.name not in clock_tables
               for name, source in sources.items() if name != alias):
            return hint
        if any(query.args.get(clause) for clause in ("distinct", "group", "having", "offset")):
            return hint
        if any(isinstance(node, exp.AggFunc) for node in walk_in_scope(query)):
            return hint
        limit = query.args.get("limit")
        order = query.args.get("order")
        if not isinstance(limit, exp.Limit) or limit.expression != exp.Literal.number(1) or not order:
            return hint
        first = order.expressions[0]
        clock = first.this
        if isinstance(clock, exp.Column) and not clock.table:
            projections = [item.unalias() for item in query.selects if item.alias_or_name == clock.name]
            if len(projections) == 1:
                clock = projections[0]
        if not first.args.get("desc") or (expected and _field(clock, alias) != tuple(expected)):
            return hint
        if not _uses_value(query.selects, alias, value):
            return hint
    except SqlglotError:
        return hint
    return None
