# Semantic View Agent

An experimental PostgreSQL semantic-context generator for a separate text-to-SQL engine. The goal is to inspect a database, explain its structure and business concepts, and give the SQL engine enough grounded context to answer questions accurately without asking users to annotate each table or question.

**The strongest result so far came from executable metric definitions.** On 12 newly written Crypto and Solar questions about four known metrics, the current catalog scored **3/12**, the same catalog plus reviewed metric descriptions scored **3/12**, and routing to executable relations built from those definitions scored **7/12**. The agent independently recreated two of the four reviewed relations on the benchmark data. The pilot covered explicitly named metrics on two databases. Automated, general-purpose semantic modeling remains open.

**The broadest result came from supplying business definitions at all.** On 194 questions across 18 databases, one model answered **2** correctly without definitions, **64** with all of them and **64** with a short selected brief. See experiment 13.

## Project evolution

1. **Database assistant.** The original CLI used numbered choices. It evolved toward natural-language requests with tools for listing PostgreSQL schemas and tables, describing tables, and running guarded read-only SQL. Traces made model activity, tool calls, and database queries easier to investigate. An early connection mismatch came from the terminal and agent using different PostgreSQL users.
2. **Service and scaling work.** The project gained a network API, Redis-backed conversations, a PostgreSQL connection pool, timeouts, retries, and queue/worker support. API replicas and worker replicas were discussed separately. Load tests used a fake LLM to avoid large numbers of paid calls and exposed concurrency and error behavior. Those tests did not establish 10,000 requests per second capacity.
3. **Focus on semantic context.** The broader chat, API, and worker code remained in the project. Evaluation narrowed to a specific product question: does semantic context generated independently of the user question improve SQL results?
4. **First catalog.** The generator scanned accessible tables and emitted descriptions, row grain, identifiers, dimensions, measures and default aggregations, time dimensions, foreign-key relationships, and confidence. PostgreSQL metadata supplied identifiers and relationships. Validation checked that referenced columns existed and that measures used allowed aggregations on numeric non-identifier columns. The model generated each table's interpretation separately.

## Benchmark setup and evaluation rules

- BIRD-Interact Lite runs locally in Docker. The Lite PostgreSQL service exposes port **5434** so it can coexist with an existing PostgreSQL server on **5432**. Crypto was the first database, with **10 tables** and **11 Query tasks**. Solar became the second database for the larger A/B runs. Robot provided a second domain for the recency-note pilot.
- The public Lite dataset has **300 tasks**. After the BIRD team supplied protected solution SQL, Oracle knowledge, and test-case material, the material was merged into a separate local JSONL file. The public file was preserved. All 11 Crypto Query tasks had reference SQL. Empty `test_cases` arrays for those Query tasks were expected, since their evaluation compares query results. Management tasks have a different test-case workflow.
- The main experiments compare local PostgreSQL result matches. Both arms receive the same public questions, schema, and selected domain definitions unless the experiment explicitly changes one input. The evaluator used task-selected definitions to control for missing knowledge in the interactive benchmark. These are **adapted diagnostics**, not official BIRD-Interact scores. Public definitions supplied by task ID are also different from a product retrieving those definitions on its own.
- Reference SQL, result rows, and scoring stay local. Model inputs consist of the approved benchmark questions, schema or semantic metadata, public definitions, and limited parser or binding diagnostics where repair is enabled. The automatic metric-drafting test also received aggregate row and key counts. Keep the protected attachment, combined dataset, raw results, credentials, and private traces out of public commits and artifacts.
- “Executed” means that PostgreSQL returned a result. “Correct” means the result matched the local reference under the evaluator's settings. The strengthened scorer uses task precision where specified, preserves duplicate rows unless a task requests distinct results, and checks order where requested. Tuple-based execution preserves duplicate aliases. Timestamps retain their time component, and two empty results must agree on output width. An exact numeric setting can distinguish results after a type cast even when rounded values agree.

## Experiment history

### 1. Two-question Crypto pilot

The initial A/B evaluator tested `crypto_11` (Easy, Position Value at Risk) and `crypto_7` (Challenging, Smart Money Flow). The baseline received the question, raw schema, and domain knowledge. The enhanced arm received the same inputs plus generated semantic context. Offline tests passed. The live result was **0/2 in both arms**.

- On `crypto_11`, the enhanced query ran and used the PVaR formula. It selected the wrong source for position notional and the wrong rule for the latest volatility reading.
- On `crypto_7`, both variants tried to use nested JSONB concepts as physical columns.
- The pilot established failure modes for debugging. Its two questions could not establish an accuracy trend.

### 2. JSONB-aware catalog and live rerun

The catalog began turning documented `fields_meaning` entries into structured JSONB fields. Each entry has a source column, path, meaning, inferred value type, PostgreSQL extraction expression, provenance, and confidence. This was deterministic. The model did not have to rediscover documented paths. For example, position notional became `("risk_margin_profile"->'position'->>'possum')::numeric`.

Local checks found **63 documented nested fields in three Crypto JSONB columns**, including each path used by the two pilot questions. The live rerun still scored **0/2 in both arms**.

| Task | Baseline | With JSONB-aware context |
|---|---|---|
| `crypto_11` | Referenced a nonexistent order column | Executed and extracted the correct notional value. It still ranked positions differently from the reference and used more than one volatility reading. |
| `crypto_7` | Compared incompatible character and numeric join keys | Still treated `flowimbal`, a documented nested JSONB key, as a physical column. |

The change improved the binding of a known JSONB field in the Easy case. It did not solve the complete question. Later Solar work extended the catalog to handle documented JSONB arrays and infer types from descriptions such as `NUMERIC(6,2) ...` that omit an opening article. Those fields are grounded in supplied documentation. The catalog does not yet discover arbitrary undocumented JSONB structures from the database.

### 3. Stronger baseline, semantic ablation, and SQL repair

The evaluator was expanded to compare the following arms on the same questions:

| Arm | Inputs and behavior |
|---|---|
| Original | Existing schema-and-knowledge prompt with one generation attempt |
| Grounded | Common inputs, deterministic typed JSONB expressions, question-to-SQL mapping instructions, and one repair after eligible PostgreSQL errors |
| Semantic | The grounded arm plus model-generated table descriptions, grain, dimensions, measures, and time dimensions |

The grounded and semantic arms share the JSONB catalog and the same repair budget. The evaluator preserves the original and repaired SQL separately. Repair uses a limited syntax or binding diagnostic and does not receive the reference result. An executable but incorrect answer does not trigger a repair based on the gold answer.

The initial check of the new protocol found **0/2, 1/2, and 2/2 executable** in the original, grounded, and semantic arms respectively. All three scored **0/2 correct**. The full Crypto and Solar runs then produced:

| Arm | Crypto correct | Solar correct | Total correct | Total executed |
|---|---:|---:|---:|---:|
| Original | 1/11 | 3/11 | 4/22 | 10/22 |
| Grounded | 1/11 | 3/11 | 4/22 | 12/22 |
| Semantic | 1/11 | 3/11 | 4/22 | 13/22 |

Across the two stronger arms, 20 repairs recovered two executable queries and zero additional correct answers. The semantic arm got the same four questions right as the original. Grounding exchanged one Solar win for another. The first Solar attempt stopped because an invalid `maintenance` annotation referenced an unknown column. The evaluator was changed to report and omit an invalid summary after the existing validation retry. The completed Solar run had full summary coverage. A later metric run omitted an invalid Crypto `marketdata` summary, while physical schema and documented JSONB paths remained available.

### 4. Offline field retrieval

Research suggested measuring question-time retrieval separately from adding a whole catalog to the prompt. The offline experiment compared BM25 keyword search, local embeddings, and hybrid rank fusion on the same field catalog and the same 22 Crypto and Solar questions. It included physical columns, typed JSONB leaves, and fields used for joins. Reference SQL was parsed locally to derive field labels. The catalog contained **152 Crypto fields** and **97 Solar fields**, and included all **148 field occurrences** extracted from the references.

| Search | Recall at 5 | Recall at 10 | Recall at 20 | All required fields found at 20 |
|---|---:|---:|---:|---:|
| Keyword | 32.4% | 45.9% | 62.8% | 4/22 |
| Embeddings | 28.4% | 38.5% | 50.0% | 5/22 |
| Hybrid | 31.1% | 45.3% | 60.8% | 5/22 |

At 20 fields, hybrid search improved Crypto recall from **53.0% to 62.1%** and reduced Solar recall from **70.7% to 59.8%**. Keyword search had the highest aggregate field recall. No shortlist covered most questions completely. The resulting design kept the full schema and used search to highlight relevant fields. This run measured field retrieval. It did not measure a change in SQL result accuracy.

The benchmark used SQLGlot and a locally cached FastEmbed `BAAI/bge-small-en-v1.5` model. Downloading the public model and dependencies required network access. Benchmark texts and references were processed offline. The shared keyword ranker later reproduced the same offline report exactly.

### 5. Declared join hints

Both live arms received the full schema, the same keyword-ranked fields, public domain definitions, and the same repair budget. The treatment additionally highlighted declared foreign-key paths between the matched tables, including bridge tables where needed. These schemas used single-column foreign keys. The treatment exposed 3–8 links per Crypto task and 6–12 per Solar task.

| Arm | Crypto correct | Solar correct | Total correct | Total executed |
|---|---:|---:|---:|---:|
| Keyword highlights | 2/11 | 1/11 | 3/22 | 9/22 |
| Keyword highlights + join paths | 0/11 | 0/11 | 0/22 | 9/22 |

More queries executed on Crypto and fewer executed on Solar. The three lost matches had different causes. One Crypto query changed the timestamp used for latest. Another changed numeric precision and introduced an extra join. Local checks showed that restoring the native numeric type recovered the match even with that join in place. The Solar failure included escaped line breaks that the SQL guard rejected. This run did not support broad join hints as a default.

### 6. Sourced recency notes

The next pilot tested whether a short note about the event, ordering, and scope could resolve “latest.” Notes came from public questions and column documentation. They distinguished a single global reading from one row per entity. Expiry was documented as a deadline, and sequence IDs and linked timestamps were identified as proxies when the underlying event clock was unclear. The comparison used four Crypto and two Robot recency questions, plus one non-recency control per database.

| Cohort | Without note | With note |
|---|---:|---:|
| Six recency questions | 1/6 | 0/6 |
| Two non-recency controls | 1/2 | 1/2 |

The model used the expiry deadline for `crypto_2` even though the note described its meaning. On a Robot control, identical inputs produced different SQL and execution outcomes. That variation matters when interpreting a small one-run comparison.

### 7. Executable check for one latest reading

The pilot added a SQL shape check for three Crypto tasks that call for one latest reading or snapshot globally. The arms shared the first candidate and each allowed one repair. The checker recognizes an uncorrelated ordered `LIMIT 1` selection and a supported scalar `MAX` on a unique key. It checks a specific ordering key where the question explicitly supplies one. It leaves the ordering clock open on ambiguous tasks.

All three reference queries passed the check. Both arms scored **0/3** on the latest-reading questions and matched the unchanged control. The checker rejected **four candidates across two tasks**, and neither repair yielded a valid shape. The remaining candidate passed the structural check and executed but returned the wrong answer. In that case the business rule still selected the wrong measure of available order-book liquidity. A structural guarantee about one reading cannot guarantee a complete metric calculation.

### 8. Reviewed and executable business metrics

The project then compared a larger change to the semantic model: encoding business calculations as reusable, source-backed definitions. Four metrics were chosen from public documentation:

| Metric | Database | Executable grain and behavior |
|---|---|---|
| Whale Order | Crypto | One row per order against one shared snapshot. The pilot explicitly selects the greatest market stats ID and compares a buy to best ask quantity and a sell to best bid quantity. Compare against one side's quantity, with a strict 10% threshold. |
| Profit Factor | Crypto | One row per account scope. Join balances to their owner, sum positive and signed negative realized PnL by scope, then divide by the absolute negative sum. A zero denominator yields an undefined factor. |
| Panel Performance Ratio | Solar | One row per performance reading with a matching panel. Divide measured watts by rated watts and express the result as a percentage before any requested aggregation. |
| Electrical Degradation Index | Solar | One row per electrical reading with a matching panel. Sum fractional declines in fill factor, open-circuit voltage, and short-circuit current. An undefined component makes the index undefined. |

The local preflight checked nonempty output, key uniqueness at each declared grain, numeric JSON quote types, and agreement with independently written calculations. Profit Factor was first considered at owner grain. The data had 1,000 balance rows and 1,000 distinct owners, so this would not exercise a meaningful multi-row aggregation. The pilot switched to four account scopes before live model calls. The Whale Order clock and side-selection convention were explicit pilot inputs because the public metric definition leaves those decisions open.

The pilot used 12 newly written metric questions and two out-of-catalog controls. Every arm received the same public knowledge and conventions. The reference queries and scores stayed local. In the first run, the model used **none** of the available prebuilt relations. That run measured availability only. The corrected experiment routed questions by the explicitly named metric and required the matching relation in the executable arm. The evaluator injected trusted read-only CTEs during execution, without creating permanent database views or tables.

| Arm | Crypto metric questions | Solar metric questions | Total correct | Correct including controls |
|---|---:|---:|---:|---:|
| Current catalog | 0/6 | 3/6 | 3/12 | 5/14 |
| Catalog + reviewed metric descriptions | 0/6 | 3/6 | 3/12 | 4/14 |
| Catalog + required prebuilt metric relations | 3/6 | 4/6 | 7/12 | 8/14 |

All 12 metric questions routed to and referenced the intended relation, and 11 executed. Against the current catalog, the executable arm gained five correct answers and regressed on one. All three Crypto gains came from Whale Order. The remaining failures included requesting a raw field absent from a compiled relation, adding an unwanted grouping, omitting a requested date filter or output projection, and removing groups that should have shown zero qualifying rows. The metric computation and the shape of the final result are separate sources of error.

### 9. Automatic metric drafting

The agent then attempted to recreate the four metric relations using only public definitions, schema documentation, the pilot conventions, aggregate row and key counts, and the expected column interface. It did not see reviewed SQL or reference answers. Candidate relations were run locally as guarded read-only queries, matched by column name, and compared against the reviewed results.

| Draft | Outcome |
|---|---|
| Crypto Whale Order | Failed execution by referencing `askunits` as a physical column |
| Crypto Profit Factor | Failed execution by referencing `realline` through an alias that did not expose it |
| Solar Panel Performance Ratio | Executed and matched the reviewed relation |
| Solar Electrical Degradation Index | Executed and matched the reviewed relation |

The result was **2/4 reviewed relations reproduced on this data**. The two failures are direct evidence for validating drafts before using them. The two matches establish usefulness on the observed data, with generalization to other data still unmeasured. Drafts were kept separate from the reviewed registry.

### 10. Structured query plans over verified metrics

The new evaluator compared free-form SQL with a validated JSON plan on the same metric relation. Both arms received the question and only the selected relation's interface, with the same model and one repair budget. Local SQL references stayed the same for the 12 existing metric questions. The fresh set added eight newly authored questions, two per metric, with separately written reference queries. Questions outside the four supported metrics were outside this comparison.

The compiler accepts allowlisted columns, scalar filters, sorting, limits, rounding, and simple aggregates. It derives grouping from the selected dimensions, preserves conditional counts inside an aggregate, and sorts on unrounded values when requested. The parser rejects unknown columns and arbitrary SQL fragments. The local preflight verified all 20 references and routes and checked the conditional-count example against PostgreSQL.

| Suite | Free-form SQL correct | Structured plan correct | Free-form executed | Structured executed |
|---|---:|---:|---:|---:|
| Initial existing-set run | 11/12 | 3/12 | 12/12 | 7/12 |
| Existing set after clarifying plan format | 11/12 | 10/12 | 12/12 | 10/12 |
| Fresh set, frozen format | 7/8 | 4/8 | 8/8 | 7/8 |

The initial format was clarified with generic examples and support for plain column names in the select list. This was development work on the existing set. The format was frozen before opening the fresh results. On those questions the plan compiler added useful constraints, but the model still chose the wrong output order and count scope, omitted a required predicate, or tried to use an already-computed metric as an aggregate. The controlled comparison favors free-form SQL over a narrow, verified relation with this model. Passing results on the benchmark data still leave edge-case behavior to test on data with missing values or empty groups.

### 11. Targeted checks of free-form metric SQL

The next comparison retained free-form SQL over the verified relations. An independent model call extracted the requested output slots, grouping columns, and mandatory row filters before SQL generation. The checker compared that contract with the candidate's SQL syntax tree. It deliberately reported complex CTE/subquery shapes as inconclusive. Invalid extracted requirements fell back to the baseline. Reference SQL and scores stayed local. Both arms shared their initial candidate, each with at most one repair. Requirement extraction added one model call per question.

| Suite | Free-form correct | With checks correct | Valid extracted contracts |
|---|---:|---:|---:|
| Existing 12 questions | 11/12 | 9/12 | 5/12 |
| Fresh eight questions | 7/8 | 7/8 | 1/8 |

The existing-set checker rejected five attempts across three questions. One correct candidate remained correct after a redundant repair; two correct queries regressed because the extracted contract imposed incorrect grouping or output requirements. A boolean predicate written as a bare column was also flagged even though it was equivalent to equality with true. The fresh-set tie primarily reflects fallback, since seven contracts were invalid and the remaining one triggered no repair. These checks produced no additional correct answers. Passing schema validation alone does not establish that a requirement contract faithfully expresses the question. Automatic enforcement remains opt-in in the evaluator.

NVIDIA returned a transient HTTP 429 before the first fresh Solar case completed. Retrying after a short pause completed that suite. Run reports are in `/private/tmp/semantic-checks.Yy2LRoxY`. The model, verified relations, and fresh questions were held fixed during the experiment.

### 12. Automatic metric validation and Museum expansion

The drafting loop now receives the documented typed JSONB paths and can repair one draft after a syntax, column-binding, output-interface, or grain validation error. Each candidate must execute, return the exact named interface, and have a non-null unique key at its declared grain. The pilot evaluates at most 10,000 rows. A mismatch with reviewed calculations is scored locally and never used as repair feedback. These are structural validation checks; they do not establish mathematical correctness.

Two new public Museum metrics were added to the reviewed registry before live drafting: Conservation Priority Index (CPI) per artifact rating and Showcase Environmental Stability Rating (SESR) per environmental reading. Each reviewed relation returned 951 unique keys and matched an independently written reference. Four new Museum questions covered grouped averages and rankings. The builder saw the public formulas and schema, the expected output interface, explicit pilot conventions, and aggregate table/key counts. It did not receive the reviewed SQL or question references.

| Database | Metric drafts | Passed structural checks | Matched reviewed results | Repairs |
|---|---:|---:|---:|---:|
| Crypto | 2 | 0 | 0 | 2 |
| Solar | 2 | 0 | 0 | 2 |
| Museum | 2 | 2 | 0 | 0 |

The four rejected drafts still referenced nonexistent columns or joins or returned the wrong interface after repair. Museum CPI executed with integer division, truncating fractional scores. Museum SESR dropped three readings with missing components and changed the missing-leak-rate policy. It returned 948 rows against the reviewed relation's 951. Both therefore passed interface and key-uniqueness checks while computing different relations.

The downstream comparison reused the same initial question SQL over reviewed and generated relations. Only structurally validated drafts were eligible for the generated arm. An unavailable draft counted as unanswered, rather than falling back to the reviewed metric.

| Database | Fresh questions | Reviewed relation correct | Generated relation correct | Questions with a generated relation |
|---|---:|---:|---:|---:|
| Crypto | 4 | 3/4 | 0/4 | 0/4 |
| Solar | 4 | 4/4 | 0/4 | 0/4 |
| Museum | 4 | 4/4 | 1/4 | 4/4 |
| Total | 12 | 11/12 | 1/12 | 4/12 |

This run did not improve automatic metric quality. The earlier Solar drafting run matched both reviewed metrics, whereas this run admitted neither, showing variation across calls and input changes. The two new Museum metrics established a third-domain test and exposed integer division and incomplete row retention as concrete semantic validation requirements. The drafts remain in their separate reports; the reviewed registry continues to hold reviewed definitions. Current-data result matching also leaves zero-denominator, missing-value, and schema-change behavior on other data to be tested. Reports are under `/private/tmp/semantic-drafts.GS8BSaKF`.

### 13. Business definitions in one call, on all 18 databases

The earlier experiments mostly gave both arms the definitions the benchmark selected for each task. This one tested the definitions themselves. The model got the clear public question, schema and column meanings, with no business definitions, all of the database's definitions, or the short brief from `knowledge_brief.py`. The brief picks definitions by keyword match, adds the ones they rely on, and lists the rest by name. The model was `nvidia/nemotron-3.5-lightning-30b-a3b` with thinking on and a 20,000-token limit. Each task had one call per arm and no repair. One task was left out because its reference query fails to run, which leaves 194.

| Arm | Correct | Ran, wrong result | Didn't run | Tokens |
|---|---:|---:|---:|---:|
| No definitions | 2 (1%) | 154 | 38 | 3.43M |
| All definitions | 64 (33%) | 80 | 50 | 4.31M |
| Short brief | 64 (33%) | 78 | 52 | 3.73M |

| Comparison | Tasks gained | Tasks lost | Sign test |
|---|---:|---:|---:|
| None to all | 62 | 0 | p < 0.001 |
| None to brief | 62 | 0 | p < 0.001 |
| All to brief | 15 | 15 | p = 1.0 |

- **Definitions made the difference.** BIRD-Interact writes its questions around these definitions, so the size of the gain applies to questions that depend on business terms, not to SQL questions in general. With only 2 tasks correct at the start, this test also had almost no room to show definitions causing harm.
- **The brief matched the full list and didn't beat it.** It showed about 18 of 60 definitions per task and used 13% fewer tokens in total. The 17-task trial had suggested a lead for the brief, 7 to 5, which disappeared in the full run. The 95% interval for the difference is roughly 6 points either way, so a small effect remains possible.
- **The 15 gains and 15 losses look like run-to-run variation.** The brief contained every definition the benchmark labels as needed in all 30 of those tasks. Among 25 repeated prompts whose trial answer wasn't cut off, 7 changed between correct and incorrect.
- **Selection is not the main limit now.** The brief missed a labelled definition in 8 of 194 tasks, and neither arm solved any of those 8. Another 107 tasks failed in both arms with every labelled definition present. Most wrong answers ran and returned the wrong values. Common errors were unknown columns, syntax errors and rounding a floating-point value without a cast.

The nine databases not used to choose the undefined-terms rule gave a similar result: 1, 29 and 31 correct of 96. None of the Mental database's 11 tasks was solved in any arm. This is one model with one attempt per prompt, and the coverage and variation checks were made after seeing the scores.

### 14. Does agreement between drafts show that a formula is correct?

Earlier drafting runs had thinking turned off and matched few of the reviewed relations. This test asked whether the agent can check its own work: draft a formula several times and keep it only if two drafts return the same results.

It used 30 public formulas, ten each from Crypto, Solar and Museum. Six had reviewed SQL. The other 24 answer keys were written from the public definitions before any drafts existed, and each matched a separate calculation in Python. Formulas were included only if all their inputs exist and their tables link by declared keys, so harder cases were left out. `nvidia/nemotron-3.5-lightning-30b-a3b` drafted each one three times with thinking on and temperature 0.7, from the schema, column meanings and the definitions the formula builds on. The prompt said what each row represents and asked only for a key and a value. That makes it easier than the drafting in experiments 9 and 12, so the results are not directly comparable.

The pass mark, set before the run, was at least 15 formulas kept and at least 80% of those correct.

| Formulas | Tested | Kept | Kept and correct | Correct drafts |
|---|---:|---:|---:|---:|
| Stand alone | 17 | 14 | 14 | 42 of 51 |
| Build on other formulas | 13 | 8 | 7 | 21 of 39 |
| Total | 30 | 22 | 21 (95%) | 63 of 90 |

- **The check passed, but agreement added little.** Of the 68 drafts that returned a usable result, 63 were correct (93%). Taking the first usable draft would have given 27 correct formulas and 2 wrong ones. Requiring agreement gave 21 correct and 1 wrong, and dropped 6 formulas that had a correct draft.
- **Most failures were SQL that didn't run.** 22 of 90 drafts gave no usable result, including 5 cut off at the 20,000-token limit. These failures are visible, so they can be retried.
- **Agreement can miss a shared mistake.** Both usable drafts of Artifact Exhibition Compatibility dropped the same "10 −" from the showcase stability formula inside it, and agreed on the wrong result. All three drafts of the stability formula on its own were correct.
- **Wrong results came mostly from nesting.** Four of the five wrong drafts lost a constant or factor while combining formulas. This supports building complex formulas from simpler ones that have already been checked.

With 22 kept formulas, the plausible range for the share correct is wide, roughly 78% to 99%. This doesn't test whether the agent can choose the right row level itself, or whether the formulas improve answers to questions. The comparison with taking the first usable draft was made after seeing the scores.

### 15. Do working formulas beat written definitions?

Experiment 13 gave the model definitions as text. This one gave it the same short brief plus formulas the agent had already built as SQL, which it could query by name like tables. The agent drafted each formula a question names and the ones those build on, simple ones first. It chose the row level itself, and had up to three tries to return one value per unique key. The test used eight databases that experiment 14 did not, with 77 questions and 107 formulas. The brief-only answers came from experiment 13. In both setups, SQL that failed got one retry, counted separately.

The rule set before the run was to test the other seven databases only if the formulas gained at least three more questions than they lost.

| 77 questions | Brief only | Brief and formulas |
|---|---:|---:|
| Correct | 23 | 18 |
| SQL failed to run | 21 | 11 |
| Correct after one retry | 26 | 19 |

- **The formulas failed the rule.** They gained 7 questions and lost 12 (p = 0.36), so the second half was not run. The difference could be chance, but there is no sign of an improvement.
- **Questions that used a formula did worse.** The model used one in 49 questions. It got 8 of those right, against 14 with the brief alone: 2 gained and 8 lost. The other 5 gains and 4 losses came from answers that used no formula, which shows how much answers vary when only the prompt changes.
- **Most formulas were right, but wrong ones failed silently.** 98 of 107 passed the checks. In a random sample of 20 checked by hand, 19 looked right. Two wrong ones each cost a question: Vendor Relationship Strength divided whole numbers, and Risk-Adjusted Win Rate read a JSON field from the wrong place and ignored the leverage. Both returned one plausible value per key. Whole-number division changed the values of 6 of the 98.
- **A correct formula can distract from the rest of the question.** In two losses the model used a formula but dropped a filter or a grouping that it had applied with the brief alone.
- **Two losses came from the test itself.** It converts formula values to `numeric` so that they can be rounded, and that changed the last digits. Without the conversion the formulas gained 8 and lost 10. Comparing to nine digits gave 7 and 10. Neither passes the rule. In two more losses, the results differed only in the order of ties, or in showing 0 instead of an empty value in two rows.

One formula, Behavioral Anomaly Score, was skipped partway through because its request kept timing out and blocked the rest. That was decided before any question was asked, and it counts as not built. One question uses it. Three questions had no working formula, so their brief-only answer counts for both setups. The run saved 265 answers and used 5.2 million tokens, 3.2 million of them on drafting formulas. The reasons for losses and the other ways of comparing were worked out after seeing the scores.

## Blockers and resolutions

| Blocker or risk | Resolution and what it taught us |
|---|---|
| Original desktop project path stopped resolving | `Desktop/projects` appeared as a macOS alias instead of a normal directory. It was left alone. Work resumed from the active `projects/agents` checkout. |
| Agent and terminal used different database users | Resolved the connection mismatch. The BIRD evaluator verifies the selected database before scoring. |
| Local PostgreSQL already used port 5432 | Ran BIRD Lite PostgreSQL on 5434. A non-benchmark database on 5432 is outside the benchmark scope. |
| `python` was missing and the system `python3` lacked `psycopg` | Used the existing project `venv/bin/python` instead of adding another environment file or altering system Python. |
| Local connections were blocked by sandboxing or refused by a stopped Docker daemon | Used the approval mechanism for local access, started Docker Desktop and the existing BIRD PostgreSQL service, reused its volume, and restored the container to its prior stopped state when runs finished. |
| First live rerun was blocked by automatic approval review | The tool identified external disclosure of database-derived context as the issue. The rerun waited for explicit approval covering the NVIDIA transfer. The rejected call made no model requests. |
| NVIDIA model returned 404 or produced truncated JSON | Updated the configurable model and disabled thinking for structured responses. Added a retry for validation errors and a limited fallback for invalid measure classifications. Invalid table summaries can still occur and are reported by the evaluator. |
| Initial scorer dropped duplicate rows and always rounded to two decimals | Switched to task-driven precision and ordering, preserving row multiplicity and unchanged reference SQL. Documented strict numeric behavior after it affected a Crypto result. |
| First Solar catalog build aborted on a hallucinated column | The evaluator records and omits an invalid table summary after the existing retry. It can still score the task using the underlying schema and report the coverage gap. |
| Local retrieval required packages and a public model | Installed optional dependencies in a temporary runtime, used a FastEmbed release with the archive-extraction fix, and prefetched the model separately. Actual retrieval operated offline. |
| Early JSONB handling missed Solar array items and some numeric type descriptions | Added array index paths and support for type names without an opening article. Added regression tests for both. |
| Extra context was mistaken for actual model usage | Recorded which relations were used, identified the zero-use first run, and enforced relation routing in a fresh three-arm comparison. |
| Some SQL ran and looked plausible while answering a different question | Tracked execution and correctness separately. Logged field-binding, recency, precision, aggregation-grain, output-shape, and routing failures. |
| The first plan format often produced invalid objects or the wrong result shape | Added generic format examples and plain-column shorthand, reran the existing questions, and froze the format before testing fresh questions. |
| Automatic approval review reached a usage limit during the plan rerun | The command did not execute. Work resumed through the approval mechanism after the limit reset. |
| Model-extracted requirement contracts were often invalid or semantically wrong | Invalid contracts fall back to the baseline. Logged extraction coverage and regressions separately. The checks remain an explicit evaluator option. |
| NVIDIA rate limited a fresh-question check run | Retried the failed Solar run after a short pause and completed all cases. |
| A draft passed output and unique-key checks but computed the wrong metric | Scored complete draft relations against reviewed calculations locally and tested fresh questions using the draft. Recorded structural validation separately from semantic matches. |

## Research findings that informed the experiments

These studies use different models, tasks, and accuracy definitions. Their reported numbers explain why an experiment was worth trying. The local scores above are the evidence for this project.

- **Question-aware schema retrieval can help.** The bidirectional retrieval study reported **52.09% to 57.86%** execution accuracy on BIRD-Dev for Gemini 2.0 Flash without query repair. CHESS's BIRD subset ablation reported **59.86% to 64.62%** with entity and context retrieval restored. [Bidirectional schema retrieval](https://aclanthology.org/2026.findings-eacl.236.pdf#page=7) · [CHESS ablation](https://arxiv.org/html/2405.16755#S4.SS3)
- **Join coherence matters, and pruning can lose required fields.** CORE-T improved pooled BIRD execution accuracy from **40.0% to 43.0%** over dense top-five retrieval with GPT-4o-mini. Other work found that filtering hurt some strong models when required fields disappeared. This supported testing highlight-only retrieval with the full schema retained. [CORE-T](https://ukplab.github.io/emnlp2026-core-t/) · [Schema filtering ablation](https://arxiv.org/html/2408.07702#S4.SS3)
- **Profiles can add evidence beyond static metadata.** In an AT&T experiment on 500 BIRD MiniDev questions without task hints, combining documentation and profiling raised accuracy from **59.6% to 63.2%**. This supports adding small, independently measured profiles to automatic modeling. [Automatic Metadata Extraction for Text-to-SQL](https://arxiv.org/pdf/2505.19988#page=6)
- **Business definitions can be more valuable than a broader schema description.** LinkedIn reported that much of its quality improvement came from example queries, table context, and attributes. Query fixing materially improved compilation, with comparatively little change in query quality. Snowflake's semantic view design models typed facts, dimensions, metrics, and relationships, and supports verified query examples. [LinkedIn ablation](https://arxiv.org/html/2507.14372#S3.SS3) · [Snowflake semantic view specification](https://docs.snowflake.com/en/user-guide/views-semantic/semantic-view-yaml-spec) · [Verified query repository](https://docs.snowflake.com/en/user-guide/views-semantic/verified-query-repository)
- **Executable definitions deserve a separate test.** On dbt's small insurance benchmark, Sonnet scored **90.0%** writing SQL over improved data models and **98.2%** through a semantic layer over those models. Improved base models helped both paths. Another study used structured metric queries compiled into SQL and warned that hand-curating definitions against evaluation questions can overfit. These findings informed the three-arm design and the use of newly written test questions. [dbt benchmark](https://docs.getdbt.com/blog/semantic-layer-vs-text-to-sql-2026#what-happens-when-you-add-even-minimal-modeling) · [Semantic-layer-mediated agent](https://arxiv.org/abs/2606.31041)
- **Benchmarks can contain ambiguity.** Research on BIRD and Spider 2.0 found annotation errors and underspecified output requirements. The project saw a related ambiguity when a public question asked for the latest snapshot and the reference used a key-based proxy. This makes source-backed time roles and documented unresolved assumptions important. [Benchmark annotation audit](https://www.vldb.org/pvldb/vol19/p931-jin.pdf)

## Code map and reproduction

| Area | Files |
|---|---|
| General assistant, API, workers, and tracing | [main.py](main.py), [api.py](api.py), [worker.py](worker.py), [redis_store.py](redis_store.py), [tracing.py](tracing.py) |
| Database metadata and execution, model configuration, and prompts | [postgres.py](postgres.py), [llm.py](llm.py), [prompts.py](prompts.py) |
| Semantic generator and field retrieval | [semantic_context.py](semantic_context.py), [field_search.py](field_search.py), [evaluate_retrieval.py](evaluate_retrieval.py) |
| Three-arm SQL evaluation, join hints, and recency pilots | [evaluate_crypto.py](evaluate_crypto.py), [recency_cases.json](recency_cases.json), [recency_check.py](recency_check.py) |
| Reviewed metrics, held-out cases, and automatic drafting | [metric_catalog.json](metric_catalog.json), [metric_cases.json](metric_cases.json), [evaluate_metrics.py](evaluate_metrics.py), [evaluate_metric_builder.py](evaluate_metric_builder.py) |
| Structured plan compiler and paired evaluation | [metric_query_plan.py](metric_query_plan.py), [evaluate_metric_plans.py](evaluate_metric_plans.py), [metric_plan_cases.json](metric_plan_cases.json) |
| One-call test of definitions and gap detection | [evaluate_knowledge.py](evaluate_knowledge.py), [knowledge_brief.py](knowledge_brief.py), [knowledge_gaps.py](knowledge_gaps.py) |
| Agreement between formula drafts | [evaluate_metric_agreement.py](evaluate_metric_agreement.py), [metric_agreement_cases.json](metric_agreement_cases.json) |
| Formulas the agent builds, used like tables | [evaluate_formula_layer.py](evaluate_formula_layer.py) |
| Targeted SQL requirements and checks | [metric_sql_checks.py](metric_sql_checks.py), [test_metric_sql_checks.py](test_metric_sql_checks.py) |

From `Semantic View Agent`, use the existing project virtual environment. Keep connection strings and model keys in the existing local configuration or shell. The evaluator reads `EVAL_DATABASE_URL`; the metadata generator reads `DATABASE_URL`. Live model calls use `LLM_API_KEY` or `API`, and support `LLM_BASE_URL` and `LLM_MODEL`. The reported live benchmark runs used `nvidia/nemotron-3.5-lightning-30b-a3b`. No extra `.env` is required.

```bash
../venv/bin/python -m unittest discover -p 'test_*.py'

# After starting only the existing BIRD Lite PostgreSQL service,
# set EVAL_DATABASE_URL to the intended local database in your shell.
../venv/bin/python evaluate_crypto.py --database crypto --all --output /tmp/crypto-semantic-new.json
../venv/bin/python evaluate_crypto.py --database crypto --all --compare-joins --output /tmp/crypto-joins-new.json
../venv/bin/python evaluate_crypto.py --database crypto --recency-cases recency_cases.json --output /tmp/crypto-notes-new.json
../venv/bin/python evaluate_crypto.py --database crypto --recency-cases recency_cases.json --check-global-latest --output /tmp/crypto-checked-new.json

# This preflight runs local SQL only.
../venv/bin/python evaluate_metrics.py --database crypto --preflight --output /tmp/crypto-metric-preflight-new.json
../venv/bin/python evaluate_metrics.py --database crypto --output /tmp/crypto-metrics-new.json
../venv/bin/python evaluate_metric_builder.py --database crypto --output /tmp/crypto-builder-new.json
../venv/bin/python evaluate_metric_plans.py --database crypto --suite existing --output /tmp/crypto-plan-existing-new.json
../venv/bin/python evaluate_metric_plans.py --database crypto --suite fresh --output /tmp/crypto-plan-fresh-new.json
../venv/bin/python evaluate_metric_plans.py --database crypto --suite fresh --checks --output /tmp/crypto-checks-new.json

# Museum drafting and downstream comparison use the new metric definitions.
../venv/bin/python evaluate_metric_builder.py --database museum --output /tmp/museum-drafts-new.json
../venv/bin/python evaluate_metric_plans.py --database museum --suite fresh --draft-report /tmp/museum-drafts-new.json --output /tmp/museum-questions-new.json
```

Use a fresh output path for each run. Switch `EVAL_DATABASE_URL` and `--database` together for Solar or Robot where supported. `evaluate_crypto.py` now defaults to the three-arm comparison with the original two Crypto pilot questions when `--all` is absent. The earlier two-arm outputs are historical runs. To bring up and stop the local benchmark service, run `docker compose up -d --no-recreate postgresql` and `docker compose stop postgresql` from the BIRD-Interact `env` directory. These commands reuse the installed container and volume.

The BIRD question evaluators expect the checkout at `../evaluation-data/BIRD-Interact` relative to this README. The public questions live under `bird-interact-lite/`, and the separately prepared `bird_interact_data_with_gt.jsonl` is a private local input. The new metric pilot uses its own locally authored cases and reference queries.

The recency checker and metric relation attachment use optional `sqlglot==28.10.1`. Offline retrieval also uses `fastembed==0.9.1` and a cached `BAAI/bge-small-en-v1.5` model. With those dependencies available and the model cached, run `evaluate_retrieval.py --cache-dir <cache-directory> --output <new-report-path>` with `HF_HUB_OFFLINE=1`. The retrieval evaluator derives labels from the local reference file and requires no hosted model call. The last suite ran **42 tests with 41 passing and one skipped**.

The run reports were written to temporary local directories under `/private/tmp`: `semantic-sql-eval.oR2525hR`, `semantic-retrieval.aVlmP3Sy`, `semantic-join-eval.Gd9dgDV8`, `semantic-recency-eval.0sptdGYZ`, `semantic-latest-check.6p9bfSeV`, `semantic-metrics-eval.5i0b9qmA`, and `semantic-plan-eval.rGMxevgB`. These directories may expire. They contain generated SQL and diagnostics. They are not distributed with this README.

### One-call knowledge test

`evaluate_knowledge.py` asks what business definitions do to the model's answer, with one model call per question instead of a full agent conversation. It covers all 18 databases. Experiment 13 has the `sql` results. The `ask` test has not been run.

| Test | Question given | Arms | Scored by |
|---|---|---|---|
| `sql` | The clear public question, 195 Query tasks | No definitions, all definitions, the short brief | Running the SQL and comparing results, as in the earlier experiments |
| `ask` | The vague question, with the benchmark's hidden definitions removed, 187 tasks with a flagged term | The brief, the brief plus undefined terms | Whether it asks about a hidden definition by name, and how many questions are about wrongly flagged terms |

```bash
../venv/bin/python evaluate_knowledge.py preview --test sql --limit 20    # counts calls and tokens; no model call
../venv/bin/python evaluate_knowledge.py run --test sql --limit 20 --output ../evaluation-data/runs/sql-lightning.jsonl
../venv/bin/python evaluate_knowledge.py score ../evaluation-data/runs/sql-lightning.jsonl    # local; sql needs EVAL_DATABASE_URL
../venv/bin/python evaluate_knowledge.py score --held-out <ask-answers>.jsonl    # only databases not used to choose the gap rule
```

- `run` calls the model set by `LLM_MODEL`, at most 30 times a minute. Add `--thinking` to let it reason first, `--workers` to keep more calls open at once, and raise `LLM_TIMEOUT_SECONDS` (30 by default) for slow models. Create the output folder first.
- Each answer is saved as it arrives. The same command continues an interrupted run, and a larger `--limit` adds to a smaller run. Use one file per model and setting.
- Prompts hold the question, schema with its sample rows, column meanings and definitions. Reference SQL, ambiguity labels and definition ids stay local. Never commit the answers.
- `score` takes the answers' databases from `EVAL_DATABASE_URL`'s server, so any database name in that URL works.

Checked locally on 2026-12-25: 194 of the 195 reference queries score as correct when used as answers, and the other one fails to run in PostgreSQL, so its task is left out. This is not an official BIRD-Interact score, and it doesn't measure exploring, budget or follow-ups. The `ask` test matches definitions by name or acronym, so it misses questions that only paraphrase them.

### Formula agreement test

```bash
../venv/bin/python evaluate_metric_agreement.py preview    # counts calls and tokens; no model call
../venv/bin/python evaluate_metric_agreement.py run --limit 6 --output <new-file>.jsonl    # calls the model; the six reviewed formulas come first
../venv/bin/python evaluate_metric_agreement.py score <file>.jsonl    # local; needs EVAL_DATABASE_URL
```

`run` resumes and paces calls like the one-call test. Answer keys stay local and are never part of a prompt. Never commit the drafts.

### Formula layer test

```bash
../venv/bin/python evaluate_formula_layer.py preview --half 1    # counts formulas and questions; no model call
../venv/bin/python evaluate_formula_layer.py run --half 1 --brief <sql-answers>.jsonl --output <new-file>.jsonl --max-calls 290    # calls the model
../venv/bin/python evaluate_formula_layer.py score --half 1 --brief <sql-answers>.jsonl <file>.jsonl    # local
```

All but `preview` need `EVAL_DATABASE_URL`, and `--brief` takes the answers of the one-call `sql` test. `--max-calls` limits saved answers; requests that time out are not counted. Experiment 15 used `--skip "fake: 39"` for both `run` and `score`. Never commit the answers.

## What to keep and what to test next

- **Keep the documented catalog and typed JSONB paths.** They improve grounding and are useful on their own. Distinguish a documented field, a property observed in profiling, and an inferred business convention.
- **Keep the four reviewed executable definitions as a pilot registry.** The agent can draft more definitions from public documentation and aggregate profiles. Validate interface, grain, join cardinality, missing or zero denominators, and calculations locally before admitting any draft to the registry. Two out of four drafts matched in this pilot. In experiment 14, 63 of 68 usable drafts were correct when the prompt gave the row level. In experiment 15, drafts checked only for shape did not improve answers, so check the values too.
- **Keep free-form SQL over a verified relation as the current benchmark baseline.** The structured plan experiment scored 4/8 on fresh questions against 7/8 for free-form SQL. Targeted model-extracted requirement checks produced no fresh-set gains and regressed on the development set. The executable metric definitions remain the strongest demonstrated improvement; validating automatic metric drafts and testing broader coverage are the next priorities.
- **Measure coverage and correctness separately.** The final metric test used questions that named the four supported metrics, with two unrelated controls. Test paraphrases, metric combinations, unknown metrics, and a fresh database before drawing broader conclusions. Track result correctness, routing, compilation failures, and cases where an ambiguity should be surfaced. Hold the model and retry budget fixed when comparing changes.
- **Use the short brief for definitions, and work on how they are applied.** Keyword selection matched the full list with fewer tokens in experiment 13. Most remaining failures had every labelled definition available, so better selection has little left to add on these questions. Replacing the text with formulas the agent built itself did not help in experiment 15. Vague questions with hidden definitions are still untested. A knowledge graph was considered. The current evidence supports improving the actual metric definitions and how they are applied before investing in a graph.
