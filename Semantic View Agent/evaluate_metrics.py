"""Compare generic, reviewed, and executable metric context on new analytics questions."""

import argparse
import json
import os
import re
import sys
from pathlib import Path

from evaluate_crypto import (
    PUBLIC_DATA_PATH, MetricQueryError, build_semantic_context, collect_metadata, execute_sql, run_variant, task_knowledge,
)


PILOT = Path(__file__).resolve().parent
ARMS = ("current", "reviewed", "executable")
CASE_RELATIONS = {"whale": "metric_whale_orders", "profit": "metric_profit_factor_by_scope",
                  "ppr": "metric_panel_performance", "edi": "metric_electrical_degradation",
                  "cpi": "metric_conservation_priority", "sesr": "metric_showcase_stability"}
CONVENTIONS = {
    "museum": "Retain all matched rating or environmental readings. Undefined metric components yield NULL. Use numeric arithmetic and apply any requested rounding only at final output.",
    "crypto": "For Whale Orders, the shared latest snapshot is linked from the greatest market stats ID. For every order, use that same snapshot. Buys compare to best ask quantity; sells compare to best bid quantity. A missing required input yields an unknown classification. For Profit Factor, sum positive and signed negative realized PnL using zero for a missing sum. A zero negative sum makes the factor undefined.",
    "solar": "For PPR or EDI, use only measurements linked to a panel. An undefined component from a missing input or zero denominator makes that metric undefined.",
}

ORACLES = {
    "cpi": """WITH status_values(label, weight) AS (VALUES ('Excellent',1),('Good',3),('Fair',5),('Poor',7),('Critical',10)), evidence AS (
        SELECT r.ratingrecordregistry AS rating_id, a.artregistry AS artifact_id, a.artdynasty AS dynasty,
               ((r.histsignrating::numeric + r.researchvalrating + r.cultscore) / 30) * (10 - v.weight) AS cpi
        FROM public.artifactscore a JOIN public.artifactratings r ON r.artref = a.artregistry
        LEFT JOIN status_values v ON v.label = a.conservestatus::text
    )""",
    "sesr": """WITH evidence AS (
        SELECT e.envreadregistry AS reading_id, s.showcasereg AS showcase_id, s.showcasematerial AS material,
               e.readtimestamp AS recorded_at,
               10 - ((e.tempvar24h::numeric + s.leakrate::numeric) + (e.humvar24h::numeric / 5)) / 3 AS sesr
        FROM public.showcases s JOIN public.environmentalreadingscore e ON e.showcaseref = s.showcasereg
    )""",
    "raw": "",
    "whale": """WITH quotes AS (
        SELECT (m.quote_depth_snapshot#>>'{depth,askunits}')::numeric AS ask,
               (m.quote_depth_snapshot#>>'{depth,bidunits}')::numeric AS bid
        FROM public.marketdata m JOIN public.marketstats s ON s.mdlink = m.marketdatanode
        WHERE s.marketstatsmark = (SELECT MAX(marketstatsmark) FROM public.marketstats)
    ), evidence AS (
        SELECT o.orderspivot AS order_id, o.dealedge::text AS side, o.dealcount AS qty,
               CASE WHEN o.dealedge::text = 'Sell' THEN quotes.bid
                    WHEN o.dealedge::text = 'Buy' THEN quotes.ask END AS quote_qty,
               CASE WHEN o.dealedge::text = 'Sell' THEN o.dealcount * 10 > quotes.bid
                    WHEN o.dealedge::text = 'Buy' THEN o.dealcount * 10 > quotes.ask END AS is_whale
        FROM public.orders o CROSS JOIN quotes
    )""",
    "profit": """WITH evidence AS (
        SELECT u.acctscope::text AS scope,
               SUM(GREATEST(b.realline::numeric, 0)) AS positive_pnl,
               SUM(LEAST(b.realline::numeric, 0)) AS negative_pnl,
               SUM(GREATEST(b.realline::numeric, 0)) / NULLIF(-SUM(LEAST(b.realline::numeric, 0)), 0) AS pf
        FROM public.users u JOIN public.accountbalances b ON u.userstamp = b.usertag
        WHERE u.acctscope IS NOT NULL GROUP BY u.acctscope
    )""",
    "ppr": """WITH evidence AS (
        SELECT r.perfregistry AS reading_id, p.panemark AS panel_id, p.panemfr AS manufacturer, p.panetype AS panel_type,
               p.powratew AS rated_w, r.perfmoment AS recorded_at,
               CASE WHEN p.powratew <> 0 THEN (r.measpoww / p.powratew) * 100 END AS ppr
        FROM public.panel p JOIN public.performance r ON r.solmodref = p.panemark
    )""",
    "edi": """WITH evidence AS (
        SELECT e.elecregistry AS reading_id, p.panemark AS panel_id, p.panetype AS panel_type, p.panemfr AS manufacturer,
               components.edi
        FROM public.electrical e JOIN public.panel p ON p.panemark = e.engyunitref
        CROSS JOIN LATERAL (
            SELECT CASE WHEN COUNT(part) = 3 THEN SUM(part) END AS edi
            FROM (VALUES (1 - e.ffactorcurr / NULLIF(e.ffactorinit, 0)),
                         (1 - e.voccurrv / NULLIF(e.vocinitv, 0)),
                         (1 - e.isccurra / NULLIF(e.iscinita, 0))) terms(part)
        ) components
    )""",
}


def metric_knowledge_ids(metrics):
    return [int(source.rsplit("#", 1)[1]) for metric in metrics for source in metric["evidence"]
            if re.fullmatch(r"(?:Crypto|Solar|Museum) KB #\d+", source)]


def metric_requests(common, metrics):
    definitions = [{key: value for key, value in metric.items() if key not in ("relation", "sql", "columns", "key")}
                   for metric in metrics]
    relations = [{"relation": metric["relation"], "metric": metric["name"], "grain": metric["grain"],
                  "columns": metric["columns"]} for metric in metrics]
    routed = []
    for metric, relation in zip(metrics, relations, strict=True):
        name, _, acronym = metric["name"].partition(" (")
        aliases = (name, acronym.removesuffix(")")) if acronym else (name,)
        if any(re.search(rf"\b{re.escape(alias)}(?:s)?\b", common["question"], flags=re.I) for alias in aliases):
            routed.append(relation)
    current = {**common, "metric_definitions": [], "metric_relations": []}
    reviewed = {**current, "metric_definitions": definitions}
    executable = reviewed
    if len(routed) == 1:
        executable = {**reviewed, "metric_relations": routed, "required_metric_relation": routed[0]["relation"]}
    return {"current": current, "reviewed": reviewed, "executable": executable}


def sources_read(tree):
    from sqlglot import exp
    from sqlglot.optimizer.scope import Scope, build_scope

    root = build_scope(tree)
    seen = set()
    tables = set()
    pending = [root] if root else []
    while pending:
        scope = pending.pop()
        if scope in seen:
            continue
        seen.add(scope)
        for _, source in scope.selected_sources.values():
            if isinstance(source, Scope):
                pending.append(source)
            elif isinstance(source, exp.Table):
                tables.add((source.catalog, source.db, source.name))
        pending.extend(scope.subquery_scopes + scope.union_scopes)
    return tables


def attach_relations(sql, metrics, required=None):
    from sqlglot import exp, parse_one
    from sqlglot.errors import SqlglotError
    from postgres import validate_read_only_sql

    original = validate_read_only_sql(sql)
    names = {metric["relation"] for metric in metrics}
    try:
        tree = parse_one(original, read="postgres")
        sources = sources_read(tree)
    except SqlglotError:
        if required:
            raise MetricQueryError(f"Generate a single valid SELECT using {required}.") from None
        return original, []
    if names & {cte.alias_or_name for cte in tree.find_all(exp.CTE)}:
        raise MetricQueryError("Use supplied metric relations directly without defining them as CTEs.")
    if required and sources != {("", "", required)}:
        raise MetricQueryError(f"Read only the supplied {required} relation using its unqualified name.")
    used = {name for catalog, schema, name in sources if not catalog and not schema and name in names}
    if not used:
        return original, []
    added = [exp.CTE(this=parse_one(metric["sql"], read="postgres"), alias=exp.TableAlias(this=exp.to_identifier(metric["relation"])))
             for metric in metrics if metric["relation"] in used]
    existing = tree.args.get("with_")
    if existing:
        existing.set("expressions", added + existing.expressions)
    else:
        tree.set("with_", exp.With(expressions=added))
    return tree.sql(dialect="postgres"), sorted(used)


def profile_metrics(metrics):
    result = {}
    for metric in metrics:
        key = metric["key"]
        _, rows = execute_sql(f'SELECT COUNT(*), COUNT(DISTINCT "{key}") FROM ({metric["sql"]}) AS metric_profile')
        count, unique = rows[0]
        if not count or count != unique:
            raise ValueError(f"{metric['relation']} has no data or violates its documented grain.")
        result[metric["relation"]] = {"rows": count, "unique_keys": unique}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", choices=json.loads((PILOT / "metric_cases.json").read_text()), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--preflight", action="store_true", help="Check metrics and references locally without model calls.")
    args = parser.parse_args()
    if not (url := os.environ.get("EVAL_DATABASE_URL")):
        parser.error("Set EVAL_DATABASE_URL to the selected benchmark database.")
    os.environ["DATABASE_URL"] = url

    from llm import MODEL
    from semantic_context import jsonb_fields

    database = args.database
    if execute_sql("SELECT current_database()")[1] != [(database,)]:
        parser.error(f"EVAL_DATABASE_URL must point to {database}.")
    metrics = json.loads((PILOT / "metric_catalog.json").read_text())[database]
    cases = json.loads((PILOT / "metric_cases.json").read_text())[database]
    references = {case["id"]: execute_sql(f"{ORACLES[case['oracle']]} {case['expected']}") for case in cases}
    profile = profile_metrics(metrics)
    if database == "crypto":
        _, types = execute_sql("""
            SELECT jsonb_typeof(m.quote_depth_snapshot#>'{depth,bidunits}'),
                   jsonb_typeof(m.quote_depth_snapshot#>'{depth,askunits}')
            FROM public.marketdata m JOIN public.marketstats s ON s.mdlink = m.marketdatanode
            WHERE s.marketstatsmark = (SELECT MAX(marketstatsmark) FROM public.marketstats)
        """)
        if len(types) != 1 or not set(types[0]) <= {"number", "string"}:
            sys.exit("Expected one latest Crypto snapshot with number or string quote quantities.")
        profile["metric_whale_orders"]["quote_json_types"] = types[0]
    summary = {"database": database, "model": MODEL, "cases": len(cases), "profile": profile,
               "reference_row_counts": {key: len(rows) for key, (_, rows) in references.items()}}
    if not args.preflight:
        try:
            import sqlglot  # noqa: F401
        except ImportError:
            parser.error("Install the optional SQL parser (sqlglot==28.10.1).")

        folder = PUBLIC_DATA_PATH / database
        with (folder / f"{database}_column_meaning_base.json").open() as source:
            metadata = collect_metadata({key.lower(): value for key, value in json.load(source).items()}, database)
        with (folder / f"{database}_kb.jsonl").open() as source:
            kb = [json.loads(line) for line in source if line.strip()]
        knowledge_ids = metric_knowledge_ids(metrics)
        semantics, omissions = build_semantic_context(metadata)
        common = {
            "raw_schema": metadata,
            "semantic_context": semantics,
            "jsonb_catalog": [{"table": table["name"], "fields": fields} for table in metadata if (fields := jsonb_fields(table))],
            "available_knowledge": task_knowledge({"external_knowledge": knowledge_ids}, kb),
            "pilot_conventions": CONVENTIONS[database],
        }
        results = []
        for case in cases:
            result = {"id": case["id"], "covered": case["oracle"] != "raw",
                      "expected_relation": CASE_RELATIONS.get(case["oracle"])}
            attached = {}
            requests = metric_requests({**common, "question": case["question"]}, metrics)
            required = requests["executable"].get("required_metric_relation")
            result["routed_relation"] = required

            def execute_with_metrics(sql):
                compiled, used = attach_relations(sql, metrics, required=required)
                attached[sql] = used
                return execute_sql(compiled)

            conditions = {"decimal": case.get("decimal", -1), "order": case.get("ordered", False)}
            for arm, request in requests.items():
                if arm == "executable" and required is None:
                    result[arm] = [dict(attempt) for attempt in result["reviewed"]]
                else:
                    result[arm] = run_variant(request, references[case["id"]], conditions, strengthened=True,
                                              executor=execute_with_metrics if arm == "executable" else None)
            for attempt in result["executable"]:
                attempt["used_metric_relations"] = attached.get(attempt["sql"], [])
            results.append(result)
            print(f"Completed {case['id']}", file=sys.stderr, flush=True)
        summary.update(context_omissions=omissions, covered=sum(row["covered"] for row in results), arms={
            arm: {"correct": sum(row[arm][-1]["correct"] for row in results),
                  "covered_correct": sum(row["covered"] and row[arm][-1]["correct"] for row in results),
                  "executed": sum(row[arm][-1]["executed"] for row in results),
                  "repairs": sum(len(row[arm]) > 1 for row in results)} for arm in ARMS
        })
        summary["executable_used_relations"] = sum(bool(row["executable"][-1]["used_metric_relations"]) for row in results)
        summary["executable_used_matching_relation"] = sum(
            row["expected_relation"] in row["executable"][-1]["used_metric_relations"] for row in results
        )
        summary["routed_matches"] = sum(row["expected_relation"] is not None and row["routed_relation"] == row["expected_relation"]
                                        for row in results)
        summary["results"] = results
    with args.output.open("x") as file:
        json.dump(summary, file, indent=2)
    print(json.dumps({key: value for key, value in summary.items() if key != "results"}, indent=2))


if __name__ == "__main__":
    main()
