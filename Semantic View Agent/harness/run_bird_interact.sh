#!/usr/bin/env bash
# Run BIRD-Interact's official a-Interact batch harness on the Lite set, in its Docker image.
#
#   harness/run_bird_interact.sh --agent fake-naive --user fake-user --limit 3   # free dry run
#   LLM_API_KEY=... harness/run_bird_interact.sh --agent nvidia/nemotron-3.5-lightning-30b-a3b --user <model> --limit 10
#
# Fake models (fake-naive, fake-oracle, fake-user) are served locally on port 9100 for the run.
# --agent semantic/<model>, semantic-full/<model> or semantic-gaps/<model> adds the semantic agent, served on port 9101.
# Results go under evaluation-data/BIRD-Interact/bird_interact_agent/outputs/batch_runs/, which is never committed.
set -euo pipefail

AGENT="" USER_MODEL="" LIMIT="" START=0 PATIENCE=6 THREADS=4 MAX_TURNS=60
while (( "$#" )); do
  case "$1" in
    --agent) AGENT="$2"; shift 2 ;;
    --user) USER_MODEL="$2"; shift 2 ;;
    --limit) LIMIT="$2"; shift 2 ;;
    --start) START="$2"; shift 2 ;;
    --patience) PATIENCE="$2"; shift 2 ;;
    --threads) THREADS="$2"; shift 2 ;;
    --max-turns) MAX_TURNS="$2"; shift 2 ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done
[[ -n "$AGENT" && -n "$USER_MODEL" ]] || { echo "Pass --agent and --user." >&2; exit 2; }

HARNESS_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HARNESS_DIR/../.." && pwd)"
BIRD="$REPO/evaluation-data/BIRD-Interact"
PATCH="$HARNESS_DIR/bird_interact_agent.patch"
GT_FILE="$BIRD/bird_interact_data_with_gt.jsonl"
[[ -f "$GT_FILE" ]] || { echo "Missing $GT_FILE (the Lite data combined with reference SQL)." >&2; exit 1; }

# 1. Let the harness call our models and read their quoting: copy the quote fix and apply the patch once.
cp "$HARNESS_DIR/action_quotes.py" "$BIRD/bird_interact_agent/batch_run_bird_interact/action_quotes.py"
if git -C "$BIRD" apply --reverse --check "$PATCH" 2>/dev/null; then
  echo "Harness patch already applied."
else
  git -C "$BIRD" apply "$PATCH"
  echo "Applied the harness patch."
fi

# 2. Point the harness at the Lite databases' documents and the data with reference SQL.
DATA_DIR="$BIRD/bird_interact_agent/data/bird-interact-lite"
mkdir -p "$DATA_DIR"
for db in "$BIRD"/bird-interact-lite/*/; do
  name="$(basename "$db")"
  ln -sfn "../../../bird-interact-lite/$name" "$DATA_DIR/$name"
done
ln -sfn "../../../bird_interact_data_with_gt.jsonl" "$DATA_DIR/bird_interact_data.jsonl"

# 3. Start the Lite database and the evaluation container, without the Full database.
docker start bird_interact_postgresql >/dev/null
docker compose -f "$BIRD/env/docker-compose.yml" up -d --no-deps bird_interact_eval >/dev/null

# 4. Serve what this run needs: the fake models, the semantic agent, or both.
PIDS=()
trap 'for pid in "${PIDS[@]:-}"; do [[ -z "$pid" ]] || kill "$pid" 2>/dev/null || true; done' EXIT
serve() {  # serve <module> <port>; Docker Desktop lets the containers reach this machine's own address
  # python -m: the venv's own uvicorn script points at the folder the venv was first created in.
  (cd "$REPO/Semantic View Agent" && GT_DATA_PATH="$GT_FILE" exec "$REPO/venv/bin/python" -m uvicorn \
     "harness.$1:app" --host 127.0.0.1 --port "$2" --log-level warning) &
  PIDS+=("$!")
  for _ in {1..50}; do curl -s -o /dev/null "http://127.0.0.1:$2/docs" && return; sleep 0.2; done
  echo "harness.$1 did not start on port $2." >&2
  exit 1
}
if [[ "$AGENT" == *fake-* || "$USER_MODEL" == *fake-* ]]; then serve fake_harness_llm 9100; fi
if [[ "$AGENT" == semantic*/* ]]; then serve semantic_agent_llm 9101; fi

# 5. Run the official batch harness.
RUN="$(date +%Y%m%d_%H%M%S)_$(echo "$AGENT" | sed 's/[^a-zA-Z0-9_-]/-/g')_patience_${PATIENCE}"
OUT="outputs/batch_runs/$RUN"
ARGS=(--data_path data/bird-interact-lite/bird_interact_data.jsonl --output_path "$OUT/results.jsonl"
      --agent_model "$AGENT" --user_model "$USER_MODEL" --user_sim_mode encoder_decoder --user_sim_prompt_version v2
      --user_patience_budget "$PATIENCE" --max_turns "$MAX_TURNS" --num_threads "$THREADS" --start_index "$START"
      --db_host bird_interact_postgresql --db_port 5432 --log_file "$OUT/experiment.log" --log_level WARNING)
[[ -n "$LIMIT" ]] && ARGS+=(--limit "$LIMIT")

docker compose -f "$BIRD/env/docker-compose.yml" exec -T -e LLM_API_KEY bird_interact_eval \
  bash -c 'cd /app/bird_interact_agent && mkdir -p "$1" && shift && PYTHONPATH=. python batch_run_bird_interact/main.py "$@"' \
  _ "$OUT" "${ARGS[@]}"

echo "Results: $BIRD/bird_interact_agent/$OUT"
