"""Merge company-wise Stage 1 / Stage 2 AI-initiative results of several batches into one Excel file.

For every company in the batch files:
  1. use its saved company workbook (artifacts/healthcare_offline_results/<name>_ai_initiatives.xlsx) if present;
  2. otherwise rebuild it from the local PostgreSQL (127.0.0.1:55432), which holds the scored rows even when the
     per-company Excel save crashed (illegal characters);
  3. otherwise list the company under "Not completed".

Illegal Excel characters are replaced with spaces. Nothing is written except the merged workbook; no scoring is run.

Usage:  .venv/bin/python scripts/merge_batches_excel.py 2 3 4
"""
import json
import re
import sys
from collections import Counter
from pathlib import Path

import psycopg
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
from run_company_ai_initiatives_workflow import similar  # noqa: E402

LOCAL = "postgresql://cisfin:cisfin_local@127.0.0.1:55432/cisfin_local"
MODEL = "qwen3.5:9b"
BATCHES = ROOT / "artifacts/healthcare_rag_132/four_batches_excluding_max"
RESULTS = ROOT / "artifacts/healthcare_offline_results"
OUT = RESULTS / "merged_batches_{}_ai_initiatives.xlsx"
ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿\ud800-\udfff]")
STAGE1_HEADER = ["Company", "Model", "Review mode", "Chunk ID", "Pages", "Chunk index", "Topic", "Initiative", "Activity",
                 "Stage", "Score", "Confidence", "Evidence", "Rationale", "Elapsed seconds", "Source chunk"]
STAGE2_HEADER = ["Topic ID", "Topic", "Final status", "Final score", "Final confidence", "Final topic rationale",
                 "Implementation pages", "Initiatives", "Activities", "Stages", "Individual model results", "Evidence",
                 "AI rationale", "Chunk IDs", "Page ranges", "Chunk indexes", "Source chunks"]


def clean(value):
    if isinstance(value, str):
        return ILLEGAL.sub(" ", value)[:32000]
    if isinstance(value, (list, tuple)):
        return "\n".join(str(v) for v in value)
    return float(value) if value.__class__.__name__ == "Decimal" else value


def safe_name(name):
    return re.sub(r"^_|_$", "", re.sub(r"__+", "_", re.sub(r"[^a-z0-9]", "_", name.lower())))


def read_company_workbook(path):
    wb = load_workbook(path, read_only=True, data_only=True)
    stage1 = [list(r) for r in wb["Stage 1 - chunk scores"].iter_rows(min_row=2, values_only=True)]
    stage2 = [list(r) for r in wb["Stage 2 - topic scores"].iter_rows(min_row=2, values_only=True)]
    wb.close()
    return stage1, stage2


def rebuild_from_db(cur, company_id, company_name):
    cur.execute("""SELECT review_mode, chunk_id::text, page_start, page_end, chunk_index, topic, initiative, activity,
                          stage, score, confidence, evidence_quote, rationale, elapsed_seconds, chunk_text
                   FROM company_ai_initiative_stage1 WHERE company_id=%s AND model=%s
                   ORDER BY started_at_utc, chunk_index""", (company_id, MODEL))
    rows = cur.fetchall()
    if not rows:
        return None
    records = []
    for mode, cid, ps, pe, ci, topic, initiative, activity, stage, score, conf, quote, rationale, elapsed, text in rows:
        if topic is None and initiative is None:
            continue  # chunks with no initiative are not listed in the company workbook either
        records.append({"mode": mode, "chunk_id": cid, "page_start": ps, "page_end": pe, "chunk_index": ci,
                        "topic": topic or "", "initiative": initiative, "activity": activity, "stage": stage,
                        "score": score, "confidence": conf, "evidence_quote": quote, "rationale": rationale,
                        "elapsed_seconds": elapsed, "chunk_text": text})
    stage1 = [[company_name, MODEL, x["mode"], x["chunk_id"], "{}-{}".format(x["page_start"], x["page_end"]),
               x["chunk_index"], x["topic"], x["initiative"], x["activity"], x["stage"], x["score"], x["confidence"],
               x["evidence_quote"], x["rationale"], x["elapsed_seconds"], " " + (x["chunk_text"] or "")] for x in records]
    cur.execute("""SELECT topic_id::text, topic, final_status, final_score, confidence, final_rationale, implementation_pages
                   FROM company_ai_initiative_stage2 WHERE company_id=%s AND model=%s ORDER BY created_at""",
                (company_id, MODEL))
    stage2 = []
    for topic_id, topic, status, score, conf, rationale, pages in cur.fetchall():
        group = [x for x in records if similar(x["topic"], topic or "")]

        def unique(field):
            out = []
            for x in group:
                value = str(x.get(field, "") or "")
                if value and value not in out:
                    out.append(value)
            return "\n".join(out)

        stage2.append([topic_id, topic, status, score, conf, rationale, "\n".join(pages or []),
                       unique("initiative"), unique("activity"), unique("stage"),
                       "\n".join("{}: score={} confidence={}".format(x["mode"], x.get("score"), x.get("confidence")) for x in group),
                       "\n".join("[{}] {}".format(x["mode"], x["evidence_quote"]) for x in group if x.get("evidence_quote")),
                       "\n".join("[{}] {}".format(x["mode"], x["rationale"]) for x in group if x.get("rationale")),
                       "\n".join(dict.fromkeys(x["chunk_id"] for x in group)),
                       "\n".join("{}-{}".format(x["page_start"], x["page_end"]) for x in group),
                       "\n".join(str(x["chunk_index"]) for x in group),
                       "\n\n--- SOURCE CHUNK ---\n\n".join(dict.fromkeys(x["chunk_text"] for x in group))])
    return stage1, stage2


def style(sheet, widths):
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E78")
        cell.alignment = Alignment(wrap_text=True, vertical="top")
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for i, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(i)].width = width


def main():
    batches = sys.argv[1:] or sys.exit("usage: merge_batches_excel.py <batch> [<batch> ...]")
    out_path = Path(str(OUT).format("_".join(batches)))
    if out_path.exists():
        sys.exit("{} already exists; move it first (nothing is overwritten).".format(out_path))
    companies = []
    for b in batches:
        for c in json.loads((BATCHES / "batch_{}_companies.json".format(b)).read_text()):
            companies.append((b, c["company_id"], c["company_name"]))

    wb = Workbook()
    summary = wb.active
    summary.title = "Companies"
    summary.append(["Batch", "Company", "Source", "Stage 1 rows", "Strict rows", "Lenient rows", "Stage 2 topics",
                    "Topics by final status", "Highest final score", "Note"])
    s1 = wb.create_sheet("Stage 1 - chunk scores")
    s1.append(["Batch"] + STAGE1_HEADER)
    s2 = wb.create_sheet("Stage 2 - topic scores")
    s2.append(["Batch", "Company"] + STAGE2_HEADER)
    missing = []
    with psycopg.connect(LOCAL) as con, con.cursor() as cur:
        for batch, company_id, name in companies:
            path = RESULTS / "{}_ai_initiatives.xlsx".format(safe_name(name))
            if path.exists():
                stage1, stage2 = read_company_workbook(path)
                source = "saved company Excel"
            else:
                rebuilt = rebuild_from_db(cur, company_id, name)
                if rebuilt is None:
                    missing.append((batch, name))
                    continue
                (stage1, stage2), source = rebuilt, "rebuilt from local database (company Excel save had failed)"
            for row in stage1:
                s1.append([batch] + [clean(v) for v in row])
            for row in stage2:
                s2.append([batch, name] + [clean(v) for v in row])
            status = Counter(r[2] for r in stage2)
            scores = [r[3] for r in stage2 if isinstance(r[3], (int, float))]
            summary.append([batch, name, source, len(stage1), sum(r[2] == "strict" for r in stage1),
                            sum(r[2] == "lenient" for r in stage1), len(stage2),
                            ", ".join("{}: {}".format(k, v) for k, v in sorted(status.items(), key=lambda kv: str(kv[0]))),
                            max(scores) if scores else None,
                            "" if stage2 else "No AI initiative topics found"])
    nc = wb.create_sheet("Not completed")
    nc.append(["Batch", "Company", "Reason"])
    for batch, name in missing:
        nc.append([batch, name, "No company Excel and no rows in the local database: run it again"])
    style(summary, [8, 44, 46, 13, 12, 12, 14, 48, 14, 32])
    style(s1, [8, 36, 18, 14, 42, 18, 14, 48, 60, 55, 18, 12, 18, 85, 85, 18, 110])
    style(s2, [8, 36, 38, 48, 18, 12, 18, 85, 22, 60, 55, 18, 35, 85, 85, 42, 24, 18, 110])
    style(nc, [8, 44, 70])
    wb.save(out_path)
    print("Companies in batches {}: {} | merged: {} | not completed: {}".format(
        ", ".join(batches), len(companies), len(companies) - len(missing), len(missing)))
    print("Stage 1 rows: {} | Stage 2 topics: {}".format(s1.max_row - 1, s2.max_row - 1))
    for batch, name in missing:
        print("  NOT COMPLETED (batch {}): {}".format(batch, name))
    print("Saved", out_path)


if __name__ == "__main__":
    main()
