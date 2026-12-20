"""Conservative checks of question requirements against a single SELECT."""

from metric_query_plan import compile_metric_plan


REQUIREMENTS_PROMPT = """Extract only explicit report requirements from the question and listed relation columns. Return JSON with outputs, group_by, and where. Outputs is an ordered array with one entry per requested output: use the source column name for a directly selected column (even if rounded), or null for a calculation/aggregate. group_by is an array of requested grouping columns; use [] for a single total or individual rows. where is an array of mandatory filters that apply to every row, each with column, op, and value. Supported op values: eq, ne, lt, le, gt, ge, is_null, is_not_null. Omit value for null operators. A condition used only to count qualifying members of a group belongs inside the aggregate and must not be a mandatory where filter. Extract only unambiguous requirements. Do not write SQL."""


def validate_requirements(requirements, metric):
    if not isinstance(requirements, dict) or set(requirements) != {"outputs", "group_by", "where"}:
        raise ValueError("Requirements must contain outputs, group_by and where.")
    outputs, groups = requirements["outputs"], requirements["group_by"]
    if not isinstance(outputs, list) or not outputs:
        raise ValueError("Specify an ordered list of output columns or null for aggregates.")
    if any(value is not None and (not isinstance(value, str) or value not in metric["columns"]) for value in outputs):
        raise ValueError("Output requirements must reference listed columns.")
    if not isinstance(groups, list) or any(not isinstance(value, str) or value not in metric["columns"] for value in groups):
        raise ValueError("Grouping requirements must reference listed columns.")
    compile_metric_plan({"select": [next(iter(metric["columns"]))], "where": requirements["where"]}, metric)
    return requirements


def check_metric_sql(sql, requirements, metric):
    from sqlglot import exp, parse_one
    from sqlglot.errors import SqlglotError

    try:
        query = parse_one(sql, read="postgres")
    except SqlglotError:
        return {"status": "inconclusive", "issues": []}
    if (not isinstance(query, exp.Select) or query.args.get("with_") or any(query.find_all(exp.Subquery))
            or any(item.is_star for item in query.selects)):
        return {"status": "inconclusive", "issues": []}

    def plain_column(node):
        node = node.unalias()
        while isinstance(node, (exp.Cast, exp.Paren, exp.Round)):
            node = node.this
        return node.name if isinstance(node, exp.Column) else None

    def canonical(node):
        node = node.copy()
        for column in node.find_all(exp.Column):
            column.set("table", None)
            column.set("this", exp.to_identifier(column.name.lower()))
        for wrapper in list(node.find_all(exp.Cast, exp.Paren)):
            wrapper.replace(wrapper.this.copy())
        return node.sql(dialect="postgres", normalize=True)

    issues = []
    actual = query.selects
    expected = requirements["outputs"]
    if len(actual) != len(expected):
        issues.append(f"Return exactly {len(expected)} output columns in the requested order.")
    else:
        for index, (projection, column) in enumerate(zip(actual, expected, strict=True), start=1):
            if column is not None and plain_column(projection) != column:
                issues.append(f"Output {index} must be {column}, rounded only if requested.")
    group = query.args.get("group")
    actual_groups = set()
    for expression in group.expressions if group else ():
        if isinstance(expression, exp.Literal) and expression.is_int:
            position = int(expression.this) - 1
            expression = actual[position] if 0 <= position < len(actual) else expression
        alias = expression.name if isinstance(expression, exp.Column) else None
        matches = [item for item in actual if item.alias == alias] if alias else []
        if len(matches) == 1:
            expression = matches[0]
        actual_groups.add(plain_column(expression))
    if actual_groups != set(requirements["group_by"]):
        issues.append(f"The requested grouping columns are {requirements['group_by']}.")

    where = query.args.get("where")
    terms = list(where.this.flatten()) if where and isinstance(where.this, exp.And) else [where.this] if where else []
    predicates = {canonical(term) for term in terms}
    for condition in requirements["where"]:
        filter_sql = compile_metric_plan({"select": [next(iter(metric["columns"]))], "where": [condition]}, metric)
        predicate = parse_one(filter_sql, read="postgres").args["where"].this
        if canonical(predicate) not in predicates:
            issues.append(f"Apply this mandatory row filter: {condition}.")
    return {"status": "failed" if issues else "passed", "issues": issues}
