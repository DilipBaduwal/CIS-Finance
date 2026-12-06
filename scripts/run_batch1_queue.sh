#!/usr/bin/env bash
# Shared work queue for batch 1: every port takes the next unclaimed company, so a faster port does more companies.
# Saves ONLY locally (local PostgreSQL 55432, per-company Excel in artifacts/healthcare_offline_results/).
# Usage:  bash scripts/run_batch1_queue.sh <ollama_port>      (start once per port)
set -u
PORT="${1:?ollama port}"
cd "$(dirname "$0")/.."
BATCH_FILE="artifacts/healthcare_rag_132/four_batches_excluding_max/batch_1_companies.json"
OUT_DIR="artifacts/healthcare_offline_results"
CLAIMS="$OUT_DIR/batch_1_claims"
LOG="$OUT_DIR/batch_1_port${PORT}_local_run.log"
export OLLAMA_BASE_URL="http://127.0.0.1:${PORT}" OLLAMA_MODEL="qwen3.5:9b"
export DATABASE_URL="postgresql://cisfin:cisfin_local@127.0.0.1:55432/cisfin_local"
export PYTHONUNBUFFERED=1 PYTHONPATH=src
curl -sf -m 5 "$OLLAMA_BASE_URL/api/tags" | grep -q '"qwen3.5:9b"' || { echo "Ollama on port $PORT not answering / lacks qwen3.5:9b"; exit 1; }
docker exec cisfin-local-pg pg_isready -q -U cisfin -d cisfin_local || { echo "Local PostgreSQL not running: docker start cisfin-local-pg"; exit 1; }
mkdir -p "$CLAIMS"
TOTAL=$(jq 'length' "$BATCH_FILE")
echo "Batch 1 queue: $TOTAL companies | worker on port $PORT | log $LOG"
jq -r 'sort_by(-.rag_chunks)[] | [.company_id, .company_name, .rag_chunks] | @tsv' "$BATCH_FILE" |
while IFS=$'\t' read -r COMPANY_ID COMPANY_NAME CHUNKS; do
  SAFE_NAME=$(echo "$COMPANY_NAME" | tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9]/_/g; s/__*/_/g; s/^_//; s/_$//')
  OUT="$OUT_DIR/${SAFE_NAME}_ai_initiatives.xlsx"
  [ -f "$OUT" ] && { echo "SKIP $COMPANY_NAME (Excel exists)"; continue; }
  mkdir "$CLAIMS/$COMPANY_ID" 2>/dev/null || continue   # another port already took it
  echo "START port $PORT $(date +%H:%M:%S): $COMPANY_NAME ($CHUNKS chunks)"
  if .venv/bin/python scripts/run_company_ai_initiatives_workflow.py --company-id "$COMPANY_ID" \
       --company-name "$COMPANY_NAME" --rag-filter --output "$OUT" < /dev/null; then
    echo "DONE  port $PORT $(date +%H:%M:%S): $COMPANY_NAME"
  else
    echo "FAILED port $PORT $(date +%H:%M:%S): $COMPANY_NAME (continuing)"
  fi
done 2>&1 | tee -a "$LOG"
echo "Queue empty: nothing left for port $PORT."
