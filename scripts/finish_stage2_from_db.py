"""Finish Stage 2 (topic synthesis) for companies whose Stage 1 was scored but whose Stage 2 never ran.

This happens when the company Excel save crashed (illegal characters) after Stage 1 scoring but before the
Stage 2 step. No chunk is rescored: the saved Stage 1 rows in the LOCAL PostgreSQL are grouped into topics
exactly as run_company_ai_initiatives_workflow.py does, and each topic is synthesised with the same prompt.

Only the local database (127.0.0.1:55432) is used; companies that already have Stage 2 rows are skipped.

Usage:  OLLAMA_BASE_URL=http://127.0.0.1:11474 OLLAMA_MODEL=qwen3.5:9b \
        .venv/bin/python scripts/finish_stage2_from_db.py
"""
import sys
import time
import uuid
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
from cis_fin.settings import Settings  # noqa: E402
from run_company_ai_initiatives_workflow import similar, synthesize  # noqa: E402

LOCAL = "postgresql://cisfin:cisfin_local@127.0.0.1:55432/cisfin_local"


def main():
    settings = Settings.from_env()
    print("Ollama {} | model {} | local database only".format(settings.ollama_base_url, settings.ollama_model), flush=True)
    with psycopg.connect(LOCAL) as con, con.cursor() as cur:
        cur.execute("""SELECT DISTINCT s1.company_id::text, s1.company_name FROM company_ai_initiative_stage1 s1
                       WHERE s1.model=%s AND s1.topic IS NOT NULL AND NOT EXISTS (
                         SELECT 1 FROM company_ai_initiative_stage2 s2
                         WHERE s2.company_id=s1.company_id AND s2.model=s1.model)
                       ORDER BY 2""", (settings.ollama_model,))
        companies = cur.fetchall()
    print("{} companies need Stage 2".format(len(companies)), flush=True)
    for number, (company_id, company_name) in enumerate(companies, 1):
        with psycopg.connect(LOCAL) as con, con.cursor() as cur:
            cur.execute("""SELECT review_mode, chunk_id::text, page_start, page_end, chunk_index, topic, initiative, activity,
                                  stage, score, confidence, evidence_quote, rationale
                           FROM company_ai_initiative_stage1 WHERE company_id=%s AND model=%s AND topic IS NOT NULL
                           ORDER BY started_at_utc, chunk_index""", (company_id, settings.ollama_model))
            records = [dict(zip(("mode", "chunk_id", "page_start", "page_end", "chunk_index", "topic", "initiative", "activity",
                                 "stage", "score", "confidence", "evidence_quote", "rationale"), row)) for row in cur.fetchall()]
        groups = []
        for item in records:
            group = next((g for g in groups if similar(item.get("topic", "") or "", g[0].get("topic", "") or "")), None)
            if group is None:
                groups.append([item])
            else:
                group.append(item)
        print("[{}/{}] {}: {} Stage 1 rows -> {} topics".format(number, len(companies), company_name, len(records), len(groups)), flush=True)
        for n, group in enumerate(groups, 1):
            started = time.perf_counter()
            scores = [x["score"] for x in group if isinstance(x.get("score"), int)]
            topic = group[0].get("topic", "")
            try:
                summary = synthesize(settings, topic, group)
            except Exception as exc:  # same fallback as the original workflow
                summary = {"final_status": "unclear", "final_score": max(scores) if scores else 0, "confidence": 0,
                           "rationale": "Synthesis failed: {}: {}".format(type(exc).__name__, exc), "implementation_pages": []}
            with psycopg.connect(LOCAL) as con, con.cursor() as cur:
                cur.execute("""INSERT INTO company_ai_initiative_stage2
                    (topic_id,company_id,company_name,model,topic,final_status,final_score,confidence,final_rationale,implementation_pages)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                            (str(uuid.uuid4()), company_id, company_name, settings.ollama_model, topic, summary.get("final_status"),
                             summary.get("final_score"), summary.get("confidence"), summary.get("rationale"),
                             summary.get("implementation_pages", [])))
                con.commit()
            print("   topic {}/{} {:.1f}s status={} score={}".format(n, len(groups), time.perf_counter() - started,
                                                                  summary.get("final_status"), summary.get("final_score")), flush=True)
    print("Stage 2 finished.", flush=True)


if __name__ == "__main__":
    main()
