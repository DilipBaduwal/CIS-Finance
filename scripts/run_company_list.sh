#!/usr/bin/env bash
# Run the AI-initiatives workflow for every company in a companies JSON file, on THIS machine.
# Uses this machine's .env (DATABASE_URL etc.) and its own Ollama (default http://127.0.0.1:11434, model qwen3.5:9b).
# One Excel per company is written to artifacts/healthcare_offline_results/. Finished companies are skipped on rerun.
# Usage:  bash scripts/run_company_list.sh <companies.json> [ollama_url]
set -u
LIST="${1:?companies json file}"
cd "$(dirname "$0")/.."
export OLLAMA_BASE_URL="${2:-http://127.0.0.1:11434}" OLLAMA_MODEL="qwen3.5:9b" PYTHONUNBUFFERED=1 PYTHONPATH=src
OUT_DIR="artifacts/healthcare_offline_results"; mkdir -p "$OUT_DIR"
LOG="$OUT_DIR/$(basename "$LIST" .json)_run.log"
curl -sf -m 5 "$OLLAMA_BASE_URL/api/tags" | grep -q '"qwen3.5:9b"' || { echo "Ollama at $OLLAMA_BASE_URL not answering / lacks qwen3.5:9b (ollama pull qwen3.5:9b)"; exit 1; }
TOTAL=$(jq 'length' "$LIST"); N=0
echo "$TOTAL companies from $LIST | Ollama $OLLAMA_BASE_URL | log $LOG"
jq -r '.[] | [.company_id, .company_name] | @tsv' "$LIST" |
while IFS=$'\t' read -r COMPANY_ID COMPANY_NAME; do
  N=$((N + 1))
  SAFE_NAME=$(echo "$COMPANY_NAME" | tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9]/_/g; s/__*/_/g; s/^_//; s/_$//')
  OUT="$OUT_DIR/${SAFE_NAME}_ai_initiatives.xlsx"
  [ -f "$OUT" ] && { echo "SKIP [$N/$TOTAL] $COMPANY_NAME"; continue; }
  echo "START [$N/$TOTAL] $(date +%H:%M:%S): $COMPANY_NAME"
  if .venv/bin/python scripts/run_company_ai_initiatives_workflow.py --company-id "$COMPANY_ID" \
       --company-name "$COMPANY_NAME" --rag-filter --output "$OUT" < /dev/null; then
    echo "DONE  [$N/$TOTAL] $(date +%H:%M:%S): $COMPANY_NAME"
  else
    echo "FAILED [$N/$TOTAL] $(date +%H:%M:%S): $COMPANY_NAME (continuing)"
  fi
done 2>&1 | tee -a "$LOG"
