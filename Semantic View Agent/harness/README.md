# BIRD-Interact official harness

Runs BIRD-Interact's own a-Interact batch harness (`bird_interact_agent/batch_run_bird_interact/main.py`)
on the 300 Lite tasks, in its Docker image, against the local Lite database. The harness scores both
phases: 0.7 for the first question and 0.3 for the follow-up.

## What is here

- `run_bird_interact.sh`: applies the patch, links the data, starts the containers, serves the fake
  models if a run uses them, and runs the harness.
- `bird_interact_agent.patch`: lets the harness call OpenAI-compatible models listed in
  `custom_models`, and calls `action_quotes.py`. Keys come from environment variables, never files.
- `action_quotes.py`: reads SQL that an agent wrapped in single quotes with the inner quotes doubled
  (`submit('... ''Low'' ...')`). The unpatched harness drops those inner quotes, so the SQL fails. It
  applies only to `execute` and `submit`; scoring is unchanged. Say so when comparing with published scores.
- `fake_harness_llm.py`: free fake models for dry runs.
  - `fake-naive` reads the schema, asks once and submits a wrong query.
  - `fake-oracle` submits the reference SQL.
  - `fake-user` declines every question.
- `semantic_agent_llm.py`: puts the semantic agent between the harness and a model. Use it by adding
  `semantic/` to the agent's name.
  - It loads the schema and every visible definition first, with official actions at their normal cost
    (2 units).
  - It then gives the model a brief from `../knowledge_brief.py` instead of the full list: the
    definitions that match the question, the ones they rely on, and the names of the rest.
  - It removes the definitions' ids, because gaps in them show which ones the benchmark hides.
  - It passes on the harness's API key and stores none.
- `test_semantic_agent_llm.py`: tests that service without calling a model.
- `test_action_quotes.py`: tests the quote fix, and the patched parser when the checkout is there.
- `test_model_routing.py`: checks the patched routing; it skips without the patched checkout.
- `score_run.py`: scores a run from its phase flags. The harness's own "Average Reward" keeps only
  each task's last reward, so a task that passed phase 1 and then failed phase 2 shows 0 there.

## Needs

- Docker Desktop, the `bird_interact_postgresql` container and the `shawnxxh/bird-interact-eval` image.
- `evaluation-data/BIRD-Interact/bird_interact_data_with_gt.jsonl`, the Lite tasks with reference SQL.
- `evaluation-data/BIRD-Interact/bird-interact-lite/`, the database documents.

## Run

From `Semantic View Agent/`:

```bash
harness/run_bird_interact.sh --agent fake-oracle --user fake-user --threads 8   # free, all 300 tasks, about 4 minutes
../venv/bin/python -m harness.score_run <run folder>/results.jsonl
```

To dry-run the semantic agent, use `--agent semantic/fake-oracle`. If the patch has changed since you last
applied it, undo the old one in the BIRD checkout first (`git checkout -- bird_interact_agent`).

A real model needs an entry in `custom_models` in the patch and its key in the environment, for example
`LLM_API_KEY=... harness/run_bird_interact.sh --agent nvidia/nemotron-3.5-lightning-30b-a3b --user <model> --limit 10`.
Add `#no-thinking` to the Nemotron name to turn its thinking off. Use that for the user simulator: with
thinking on, its first step can return an empty reply and the simulated user then answers with a label.
Run one harness process at a time: every submission resets the task's database.
Ask before any paid run: the user simulator receives each task's ambiguity labels and reference SQL.

Results go to `evaluation-data/BIRD-Interact/bird_interact_agent/outputs/batch_runs/`. Never commit them.

## Ceiling

With the reference SQL submitted for every task (`fake-oracle`, 2026-12-22), the harness scores
**279.1 of 300 (93.03%)**: 286 tasks pass phase 1 and 263 pass phase 2. The harness received the
reference SQL unchanged, so the gap is in the benchmark. Some reference queries fail on this database,
and some don't match their own results when run again. No agent can score above 93% here.

| Category   | Tasks | Phase 1 | Phase 2 | Normalized reward |
|------------|------:|--------:|--------:|------------------:|
| Query      |   195 |     183 |     168 |             91.54 |
| Management |   105 |     103 |      95 |             95.81 |

## Knowledge brief coverage

Checked offline on all 300 tasks (2026-12-22), using the benchmark's knowledge labels only to score:

| Question  | Tasks needing a visible definition | All of them shown in the brief |
|-----------|-----------------------------------:|-------------------------------:|
| First     |                                238 |                      211 (89%) |
| Follow-up |                                 91 |                       88 (97%) |

The brief shows about 18 definitions and is a third of the full list's length. The agent can still look
up the others by name. This measures what the agent is shown, not whether its SQL improves.
