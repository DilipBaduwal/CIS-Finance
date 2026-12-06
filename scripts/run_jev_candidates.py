"""Score the 132-company healthcare RAG candidates with TypeSafe Jev (Part A method).

Each chunk gets the same two Jev questions used for Max Healthcare in Part A,
with the chunk's own company name:
    ai_initiative  (noul)  does the passage show the company itself using/building/deploying AI?
    maturity       (score) 0-5 maturity of that initiative

Results go to a resumable SQLite file and an Excel workbook in artifacts/jev_comparison/.

    --check      verify the input file and that TYPESAFE_API_KEY is present (no scoring)
    --dry-run    show one request and how much is left to do (no network, no writes)
    --limit N    score at most N chunks (first N in file order)
    (no flag)    full run, then the report; rerun to resume
    --report     rebuild the Excel report from saved results (no network)

The API key is read from .env and is never printed or logged.
"""
import argparse
import json
import os
import sqlite3
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cis_fin import jev_comparison as jc  # noqa: E402
from cis_fin.jev import JevClient  # noqa: E402
from cis_fin.settings import Settings  # noqa: E402

OUT = ROOT / "artifacts" / "jev_comparison"
DEFAULTS = {
    "candidates": ROOT / "artifacts" / "healthcare_132_rag_candidates.json",
    "db": OUT / "healthcare_132_jev.sqlite",
    "report_path": OUT / "healthcare_132_jev_scores.xlsx",
    "max_db": OUT / "jev_comparison.sqlite",
}
PRICE_PER_M_INPUT = 0.042


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Check setup only.")
    mode.add_argument("--dry-run", action="store_true", help="Show the plan; no network calls and no writes.")
    mode.add_argument("--report", action="store_true", help="Build the report from saved results.")
    parser.add_argument("--limit", type=int, default=None, help="At most N chunks.")
    for name, path in DEFAULTS.items():
        parser.add_argument("--" + name.replace("_", "-"), type=Path, default=path)
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be at least 1")
    return args


def cmd_check(args, settings):
    problems = 0

    def report(ok, label, detail=""):
        nonlocal problems
        problems += 0 if ok else 1
        print("[{}] {}{}".format("OK" if ok else "!!", label, (": " + detail) if detail else ""))

    report(args.candidates.exists(), "file {}".format(args.candidates))
    if args.candidates.exists():
        rows = jc.load_candidates(args.candidates)
        report(bool(rows), "candidate chunks", "{} across {} companies".format(
            len(rows), len({r["company_id"] for r in rows})))
    writable = args.db.parent if args.db.parent.exists() else args.db.parent.parent
    report(os.access(writable, os.W_OK), "output folder writable", str(args.db.parent))
    report(bool(settings.typesafe_api_key), "TYPESAFE_API_KEY present", "" if settings.typesafe_api_key else "add it to .env")
    report(True, "Jev model / endpoint", "{} at {}/v1/systemone".format(settings.jev_model, settings.typesafe_base_url))
    print("\n{} problem(s).".format(problems) if problems else "\nReady.")
    return 1 if problems else 0


def cmd_dry_run(args, settings):
    rows = jc.load_candidates(args.candidates)
    done = set()
    if args.db.exists():
        store = jc.ResultStore(args.db, read_only=True)
        done = store.completed_keys("C", "jev")
        store.close()
    todo = [r for r in rows if jc.candidate_key(r) not in done]
    if args.limit:
        todo = todo[:args.limit]
    chars = sum(min(len(r["chunk_text"]), jc.PASSAGE_CHARS) for r in todo)
    print("Chunks: {} ({} companies); already scored: {}; to score now: {}".format(
        len(rows), len({r["company_id"] for r in rows}), len(done), len(todo)))
    print("Rough cost: ~{:,} input tokens, ~${:.2f}".format(int(chars / 4 + 750 * len(todo)),
                                                          (chars / 4 + 750 * len(todo)) / 1e6 * PRICE_PER_M_INPUT))
    if todo:
        sample = todo[0]
        client = JevClient(api_key="dry-run", model=settings.jev_model, base_url=settings.typesafe_base_url)
        body = client.build_body({"passage": sample["chunk_text"][:160] + "..."},
                                 jc.part_a_jev_questions(sample["company_name"], jc.aliases_for(sample["company_id"])))
        print(json.dumps(body, indent=2, ensure_ascii=False))
    return 0


def cmd_run(args, settings):
    missing = settings.missing_for("jev")
    if missing:
        raise SystemExit("Missing settings: {}".format(", ".join(missing)))
    rows = jc.load_candidates(args.candidates)
    if args.limit:
        rows = rows[:args.limit]
    args.db.parent.mkdir(parents=True, exist_ok=True)
    store = jc.ResultStore(args.db)
    client = JevClient.from_settings(settings)
    print("Jev candidates: {} chunks, {} companies, model {}".format(
        len(rows), len({r["company_id"] for r in rows}), client.model), flush=True)
    try:
        counters = jc.run_candidates_jev(store, client, rows, log=lambda m: print(m, flush=True))
        print(counters, flush=True)
    except jc.StopRun as exc:
        print("STOPPED: {}".format(exc), flush=True)
        store.close()
        return 2
    store.close()
    return build_report(args, settings)


def _earlier_max_scores(path):
    """Part A Jev results for Max from the earlier comparison run (read-only), keyed by chunk_id."""
    if not path.exists():
        return {}
    db = sqlite3.connect("file:{}?mode=ro".format(path), uri=True)
    try:
        return {k: json.loads(v) for k, v in db.execute(
            "select item_key, result_json from results where part='A' and provider='jev' and status='ok'")}
    finally:
        db.close()


def build_rows(candidates, results, earlier):
    rows = []
    for c in candidates:
        res = results.get(jc.candidate_key(c))
        r = res if res and res["status"] == "ok" and res.get("result") else None
        row = {"company_name": c["company_name"], "company_id": c["company_id"], "chunk_id": c["chunk_id"],
               "page_start": c.get("page_start"), "page_end": c.get("page_end"), "chunk_index": c.get("chunk_index"),
               "status": res["status"] if res else "not scored"}
        if r:
            data = r["result"]
            p = data["noul"]
            row.update({"jev_ai_probability": round(p, 4)})
            for cut in jc.CUTOFFS:
                row["ai_at_{}".format(cut)] = "yes" if p >= cut else "no"
            row.update({"maturity_level": data["maturity_level"], "maturity_at_0.5": data["maturity_level"] if p >= 0.5 else 0,
                        "maturity_expected": round(data["maturity_expected"], 3),
                        "maturity_confidence": round(data["maturity_confidence"], 3)})
            for i in range(6):
                row["p_level_{}".format(i)] = round(data["maturity_probabilities"].get(str(i), 0.0), 4)
            row.update({"model": r["actual_model"], "seconds": r["elapsed_seconds"],
                        "input_tokens": (data.get("usage") or {}).get("input_tokens")})
            if c["company_id"] == jc.MAX_COMPANY_ID and c["chunk_id"] in earlier:
                row["earlier_max_run_probability"] = round(earlier[c["chunk_id"]]["noul"], 4)
                row["earlier_max_run_level"] = earlier[c["chunk_id"]]["maturity_level"]
        elif res:
            row["error"] = res.get("error")
        row["text_mentions_ai"] = "yes" if jc.mentions_ai(c["chunk_text"]) else "no"
        row["chunk_text"] = c["chunk_text"]
        rows.append(row)
    return rows


def company_rows(rows):
    by = defaultdict(list)
    for r in rows:
        by[(r["company_name"], r["company_id"])].append(r)
    out = []
    for (name, cid), items in by.items():
        scored = [r for r in items if "jev_ai_probability" in r]
        yes = [r for r in scored if r["jev_ai_probability"] >= jc.PRIMARY_CUTOFF]
        levels = [r["maturity_level"] for r in yes]
        best = max(scored, key=lambda r: r["jev_ai_probability"], default=None)
        out.append({
            "company_name": name, "company_id": cid, "chunks": len(items), "scored": len(scored),
            "ai_chunks_at_0.3": sum(r["jev_ai_probability"] >= 0.3 for r in scored),
            "ai_chunks_at_0.5": len(yes),
            "ai_chunks_at_0.7": sum(r["jev_ai_probability"] >= 0.7 for r in scored),
            "share_ai_at_0.5_%": round(100 * len(yes) / len(scored), 1) if scored else None,
            "max_ai_probability": best["jev_ai_probability"] if best else None,
            "highest_maturity_at_0.5": max(levels) if levels else 0,
            "mean_maturity_at_0.5": round(statistics.mean(levels), 2) if levels else None,
            "levels_at_0.5": ", ".join("L{}:{}".format(k, v) for k, v in sorted(Counter(levels).items())),
            "top_chunk_pages": "{}-{}".format(best["page_start"], best["page_end"]) if best else None,
            "top_chunk_excerpt": " ".join(best["chunk_text"].split())[:300] if best else None,
        })
    out.sort(key=lambda r: (-r["highest_maturity_at_0.5"], -r["ai_chunks_at_0.5"], r["company_name"]))
    return out


def summary_lines(rows, companies, store_events, jev_model):
    scored = [r for r in rows if "jev_ai_probability" in r]
    failed = [r for r in rows if r["status"] == "failed"]
    secs = [r["seconds"] for r in scored if r["seconds"] is not None]
    tokens = sum(r["input_tokens"] or 0 for r in scored)
    stats = jc.timing_stats(secs)
    lines = [["Jev scoring - 132 healthcare companies, RAG candidate chunks"], [],
             ["Generated (UTC)", jc.utc_now()], ["Jev model requested", jev_model],
             ["Models actually used", ", ".join(sorted({r["model"] for r in scored}))],
             ["Method", "Same as Part A for Max: noul 'ai_initiative' + 0-5 'maturity' score, company name per chunk"],
             [], ["Companies", len(companies)], ["Chunks", len(rows)], ["Scored", len(scored)], ["Failed", len(failed)],
             ["Not scored yet", len(rows) - len(scored) - len(failed)], []]
    lines.append(["Cut-off", "AI chunks", "Companies with >=1 AI chunk"])
    for cut in jc.CUTOFFS:
        n = sum(r["jev_ai_probability"] >= cut for r in scored)
        comps = len({r["company_id"] for r in scored if r["jev_ai_probability"] >= cut})
        lines.append([cut, n, comps])
    lines.append([])
    lines.append(["Highest maturity per company (cut-off 0.5)", "Companies"])
    for level, n in sorted(Counter(c["highest_maturity_at_0.5"] for c in companies).items()):
        lines.append(["Level {}".format(level), n])
    lines.append([])
    lines.append(["Timing (seconds)", "value"])
    for key in ("calls", "total_seconds", "mean_seconds", "median_seconds", "p95_seconds", "min_seconds", "max_seconds"):
        lines.append([key, stats.get(key)])
    lines.append(["Input tokens", tokens])
    lines.append(["Estimated cost (input tokens, $0.042/M)", round(tokens / 1e6 * PRICE_PER_M_INPUT, 4)])
    max_rows = [r for r in scored if "earlier_max_run_probability" in r]
    if max_rows:
        same = sum((r["jev_ai_probability"] >= 0.5) == (r["earlier_max_run_probability"] >= 0.5) for r in max_rows)
        same_level = sum(r["maturity_level"] == r["earlier_max_run_level"] for r in max_rows)
        diff = max(abs(r["jev_ai_probability"] - r["earlier_max_run_probability"]) for r in max_rows)
        lines += [[], ["Consistency check: Max chunks also scored in the earlier Max run", len(max_rows)],
                  ["Same yes/no at 0.5", "{} ({:.1f}%)".format(same, 100 * same / len(max_rows))],
                  ["Same maturity level", "{} ({:.1f}%)".format(same_level, 100 * same_level / len(max_rows))],
                  ["Largest probability difference", round(diff, 4)]]
    return lines


def _columns(rows):
    columns = []
    for row in rows:
        for key in row:
            if key not in columns:
                columns.append(key)
    if "chunk_text" in columns:
        columns.remove("chunk_text")
        columns.append("chunk_text")
    return columns


def build_report(args, settings):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    candidates = jc.load_candidates(args.candidates)
    if not args.db.exists():
        raise SystemExit("No results yet: {}".format(args.db))
    store = jc.ResultStore(args.db, read_only=True)
    results = store.rows("C", "jev")
    events = store.events()
    store.close()
    rows = build_rows(candidates, results, _earlier_max_scores(args.max_db))
    companies = company_rows(rows)
    lines = summary_lines(rows, companies, events, settings.jev_model)

    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    for line in lines:
        ws.append([jc.clean_cell(v) for v in line])
    ws["A1"].font = Font(bold=True, size=13)
    ws.column_dimensions["A"].width = 58
    ws.column_dimensions["B"].width = 30
    ws.column_dimensions["C"].width = 28
    jc._write_table(wb, "Companies", companies)
    ordered = sorted(rows, key=lambda r: (r["company_name"], -(r.get("jev_ai_probability") or 0)))
    columns = _columns(ordered)
    jc._write_table(wb, "Chunks", ordered, columns)
    jc._write_table(wb, "AI chunks (0.5)", [r for r in ordered if (r.get("jev_ai_probability") or 0) >= 0.5], columns)
    green = PatternFill("solid", fgColor="C6EFCE")
    for title in ("Chunks",):
        sheet = wb[title]
        header = [c.value for c in sheet[1]]
        if "ai_at_0.5" in header:
            col = header.index("ai_at_0.5")
            for row in sheet.iter_rows(min_row=2):
                if row[col].value == "yes":
                    for cell in row[:col + 1]:
                        cell.fill = green
    args.report_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(args.report_path)
    for line in lines:
        print("  ".join("" if v is None else str(v) for v in line))
    print("\nReport written: {}".format(args.report_path), flush=True)
    return 0


def main(argv=None):
    args = parse_args(argv)
    settings = Settings.from_env()
    if args.check:
        return cmd_check(args, settings)
    if args.dry_run:
        return cmd_dry_run(args, settings)
    if args.report:
        return build_report(args, settings)
    return cmd_run(args, settings)


if __name__ == "__main__":
    sys.exit(main())
