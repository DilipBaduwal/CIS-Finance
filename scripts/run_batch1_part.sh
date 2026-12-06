#!/usr/bin/env bash
# Run the AI-initiatives workflow for one batch, saving ONLY locally:
#   - Ollama on the given port (qwen3.5:9b)
#   - local PostgreSQL on 127.0.0.1:55432 (not the shared cloud database)
#   - one Excel per company in artifacts/healthcare_offline_results/
# Usage:  bash scripts/run_batch_local_port.sh <batch> <ollama_port>   e.g. 3 11475
set -u
BATCH="${1:?batch name, e.g. 1_part1}"
PORT="${2:?ollama port}"
cd "$(dirname "$0")/.."

BATCH_FILE="artifacts/healthcare_rag_132/four_batches_excluding_max/batch_${BATCH}_companies.json"
OUT_DIR="artifacts/healthcare_offline_results"
LOG="$OUT_DIR/batch_${BATCH}_local_run.log"
export OLLAMA_BASE_URL="http://127.0.0.1:${PORT}"
export OLLAMA_MODEL="qwen3.5:9b"
export DATABASE_URL="postgresql://cisfin:cisfin_local@127.0.0.1:55432/cisfin_local"
export PYTHONUNBUFFERED=1 PYTHONPATH=src

[ -f "$BATCH_FILE" ] || { echo "Missing $BATCH_FILE"; exit 1; }
curl -sf -m 5 "$OLLAMA_BASE_URL/api/tags" | grep -q '"qwen3.5:9b"' \
  || { echo "Ollama on port $PORT is not answering or lacks qwen3.5:9b"; exit 1; }
docker exec cisfin-local-pg pg_isready -q -U cisfin -d cisfin_local \
  || { echo "Local PostgreSQL (container cisfin-local-pg) is not running: docker start cisfin-local-pg"; exit 1; }

TOTAL=$(jq 'length' "$BATCH_FILE")
echo "Batch $BATCH: $TOTAL companies | Ollama $OLLAMA_BASE_URL | local DB 127.0.0.1:55432 | log $LOG"
N=0
jq -r '.[] | [.company_id, .company_name] | @tsv' "$BATCH_FILE" |
while IFS=$'\t' read -r COMPANY_ID COMPANY_NAME; do
  N=$((N + 1))
  SAFE_NAME=$(echo "$COMPANY_NAME" | tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9]/_/g; s/__*/_/g; s/^_//; s/_$//')
  OUT="$OUT_DIR/${SAFE_NAME}_ai_initiatives.xlsx"
  if [ -f "$OUT" ]; then
    echo "SKIP [$N/$TOTAL] $COMPANY_NAME (already have $OUT)"
    continue
  fi
  echo "START BATCH $BATCH [$N/$TOTAL] $(date +%H:%M:%S): $COMPANY_NAME"
  if .venv/bin/python scripts/run_company_ai_initiatives_workflow.py \
       --company-id "$COMPANY_ID" --company-name "$COMPANY_NAME" \
       --rag-filter --output "$OUT" < /dev/null; then
    echo "DONE  BATCH $BATCH [$N/$TOTAL] $(date +%H:%M:%S): $COMPANY_NAME"
  else
    echo "FAILED BATCH $BATCH [$N/$TOTAL] $(date +%H:%M:%S): $COMPANY_NAME (continuing)"
  fi
done 2>&1 | tee -a "$LOG"
