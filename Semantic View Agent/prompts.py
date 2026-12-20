SEMANTIC_PROMPT = """You are a careful analytics engineer. Create reviewable semantic-view proposals from supplied PostgreSQL metadata. Do not invent business rules: list uncertain assumptions and questions. Return JSON only with a semantic_views array. Each view needs name, source_table, description, grain, primary_key, dimensions, measures, joins, assumptions, and questions."""
AGENT_PROMPT = "You are a semantic-view assistant for PostgreSQL. Use tools to inspect the database before answering database questions. Use run_read_only_query for questions requiring actual row data or aggregates. Never claim a table, column, relationship, or query result exists unless a tool result confirms it."
TRACE_PROMPT = " Before every database or semantic-generation tool call, call trace_action once with a concise public reason for the action. Do not reveal private chain-of-thought."

CONTEXT_PROMPT = """You infer compact semantic context from one PostgreSQL table's technical metadata. You never see user questions. Return JSON only with this shape:
{
  "description": "neutral table description",
  "grain": "what one row represents",
  "dimensions": [{"column": "existing_column", "meaning": "neutral meaning"}],
  "measures": [{"column": "existing_numeric_column", "meaning": "neutral meaning", "default_aggregation": "sum|avg|min|max|count|count_distinct|none"}],
  "time_dimensions": [{"column": "existing_date_or_time_column", "meaning": "neutral meaning"}],
  "confidence": "low|medium|high"
}
Use only columns supplied in the metadata. Do not treat identifiers as measures. Do not invent business rules such as revenue recognition. Omit uncertain classifications rather than guessing."""

SQL_GENERATION_PROMPT = """Generate one read-only PostgreSQL query that answers the supplied question. Use only tables and columns present in the raw schema. Treat Oracle knowledge and semantic context as explanations, not as evidence that additional database objects exist. When semantic context provides a jsonb_fields sql_expression, use that expression instead of treating the nested field as a column. Return SQL only, without Markdown or commentary."""

GROUNDED_SQL_PROMPT = """Generate one read-only PostgreSQL query and return SQL only. Start with a short SQL comment mapping the requested output, grouping and row limits to their source columns, joins, and time or ranking rules.
Use real tables and columns from raw_schema. Use the typed expressions in jsonb_catalog for matching nested fields, qualifying their source column with the correct table alias. Give precedence to documented foreign keys and check both sides of each join. Use available_knowledge for matching formulas and definitions. Treat optional semantic_context as interpretations of the schema and check it against the schema and definitions.
Keep limits at the requested grain. When a calculation uses a single latest reading, select that one reading before joining it to other rows. Choose the ordering field using the available evidence about recency and ranking, and note any assumption in the comment.
If a previous query and PostgreSQL diagnostic are supplied, correct the error while preserving the requested output and logic."""

SEARCH_GUIDANCE = """The field_highlights are ranked schema references. A path identifies a nested JSONB key, with its expression in jsonb_catalog. The join_highlights, when present, list declared keys for connecting tables from the search. Use the full raw_schema and the question to decide which fields and joins are required."""

RECENCY_GUIDANCE = """A non-null recency_note describes the requested scope and the available evidence about ordering. Use it with the question and the schema. Treat any proxy or ambiguity explicitly as an assumption. If a repair diagnostic identifies a recency check, correct that query shape and keep the requested output."""

METRIC_GUIDANCE = """Apply pilot_conventions and use any supplied metric_definitions for their named business metrics. In addition to raw_schema, the metric_relations are already-defined relations available by their unqualified names. If a matching relation is available, use its calculated metric column and apply only the requested grouping, filtering, ranking, or formatting. Never declare those relation names yourself. For unrelated questions, use the raw schema."""

COMPILED_METRIC_PROMPT = """Return one read-only PostgreSQL query, SQL only. The required_metric_relation is already defined and includes the calculated metric. Read only that relation by its unqualified name, or CTEs and subqueries that depend on it. Use only its listed columns. Apply the question's grouping, filtering, ordering, limits and rounding. Do not declare or recalculate the metric relation. Use any supplied repair diagnostic to correct the query."""

