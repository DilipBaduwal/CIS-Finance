"""Compare TypeSafe Jev with the current local Ollama scoring on Max Healthcare.

All inputs are local files (no PostgreSQL, S3 or Qdrant). Results are saved to a
resumable SQLite file and an Excel report in artifacts/jev_comparison/.

    --check      verify setup, files, Ollama model and that TYPESAFE_API_KEY is present (no scoring)
    --dry-run    show what would be sent and how much is left to do (no network, no writes)
    --limit N    process at most N items per part (first N in a fixed order)
    (no flag)    full run: Part A Jev, Part A Qwen, Part B Jev, then the report; rerun to resume
    --report     rebuild the Excel report from the saved SQLite results (no network)

The API key is read from .env and is never printed or logged.
"""
import argparse
import json
import os
import sys
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cis_fin import jev_comparison as jc  # noqa: E402
from cis_fin.jev import JevClient  # noqa: E402
from cis_fin.settings import Settings  # noqa: E402

EXPORT = ROOT / "artifacts" / "healthcare_offline_export"
SAVED = ROOT / "artifacts" / "healthcare_offline_results"
OUT = ROOT / "artifacts" / "jev_comparison"
DEFAULTS = {
    "chunks": EXPORT / "chunks.csv",
    "companies": EXPORT / "companies.csv",
    "qwen_json": SAVED / "sample1_test_150_results_qwen3.5_9b.json",
    "gpt_json": SAVED / "sample1_test_150_results_gpt-oss_20b.json",
    "db": OUT / "jev_comparison.sqlite",
    "report_path": OUT / "jev_comparison_report.xlsx",
}
PARTS = ("A-jev", "A-qwen", "B-jev")
EXPECTED_PAIRS = 450


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Check setup only.")
    mode.add_argument("--dry-run", action="store_true", help="Show the plan; no network calls and no writes.")
    mode.add_argument("--report", action="store_true", help="Build the report from saved results.")
    parser.add_argument("--limit", type=int, default=None, help="At most N items per part.")
    parser.add_argument("--parts", default=",".join(PARTS),
                        help="Comma-separated subset of {} (default: all).".format(", ".join(PARTS)))
    parser.add_argument("--company-id", default=jc.MAX_COMPANY_ID)
    parser.add_argument("--qwen-model", default=None, help="Ollama model for Part A (default: OLLAMA_MODEL, i.e. qwen3.5:9b).")
    for name, path in DEFAULTS.items():
        parser.add_argument("--" + name.replace("_", "-"), type=Path, default=path)
    args = parser.parse_args(argv)
    args.parts = [p.strip() for p in args.parts.split(",") if p.strip()]
    unknown = sorted(set(args.parts) - set(PARTS))
    if unknown:
        parser.error("Unknown --parts value(s): {}".format(", ".join(unknown)))
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be at least 1")
    return args


def load_inputs(args):
    chunks = jc.load_company_chunks(args.chunks, args.company_id)
    if not chunks:
        raise SystemExit("No chunks for company {} in {}".format(args.company_id, args.chunks))
    company_name = jc.company_name_for(args.companies, args.company_id)
    pairs = jc.load_saved_pairs(args.qwen_json, args.gpt_json)
    return chunks, company_name, pairs


def limited(items, limit):
    return list(items)[:limit] if limit else list(items)


def ollama_model_installed(base_url, model):
    with urlopen(base_url.rstrip("/") + "/api/tags", timeout=10) as response:
        tags = json.loads(response.read().decode("utf-8"))
    names = {m.get("name") for m in tags.get("models", [])} | {m.get("model") for m in tags.get("models", [])}
    return model in names


# ---------------------------------------------------------------------------


def cmd_check(args, settings):
    problems = 0

    def report(ok, label, detail=""):
        nonlocal problems
        problems += 0 if ok else 1
        print("[{}] {}{}".format("OK" if ok else "!!", label, (": " + detail) if detail else ""))

    report(sys.version_info >= (3, 9), "Python {}.{}".format(*sys.version_info[:2]))
    try:
        import openpyxl  # noqa: F401
        report(True, "openpyxl installed")
    except ImportError:
        report(False, "openpyxl installed", "pip install -r requirements.txt")
    for name in ("chunks", "companies", "qwen_json", "gpt_json"):
        path = getattr(args, name)
        report(path.exists(), "file {}".format(path.relative_to(ROOT) if path.is_relative_to(ROOT) else path))
    if args.chunks.exists() and args.qwen_json.exists() and args.gpt_json.exists():
        chunks, company_name, pairs = load_inputs(args)
        report(True, "{} chunks".format(company_name), str(len(chunks)))
        report(len(pairs) == EXPECTED_PAIRS, "saved question/passage pairs", "{} (expected {})".format(len(pairs), EXPECTED_PAIRS))
        missing_gpt = sum(1 for p in pairs if p["gpt_oss"] is None)
        report(missing_gpt == 0, "gpt-oss results cover every Qwen pair", "{} missing".format(missing_gpt))
    writable = args.db.parent if args.db.parent.exists() else args.db.parent.parent
    report(os.access(writable, os.W_OK), "output folder writable", str(args.db.parent))

    qwen_model = args.qwen_model or settings.ollama_model
    if "A-qwen" in args.parts:
        try:
            installed = ollama_model_installed(settings.ollama_base_url, qwen_model)
            report(installed, "Ollama model {} installed at {}".format(qwen_model, settings.ollama_base_url),
                   "" if installed else "run: ollama pull {}".format(qwen_model))
        except Exception as exc:
            report(False, "Ollama reachable at {}".format(settings.ollama_base_url), type(exc).__name__)
    if {"A-jev", "B-jev"} & set(args.parts):
        report(bool(settings.typesafe_api_key), "TYPESAFE_API_KEY present", "" if settings.typesafe_api_key else "add it to .env")
        report(True, "Jev model / endpoint", "{} at {}/v1/systemone".format(settings.jev_model, settings.typesafe_base_url))
    report(True, "Qdrant", "not used by this experiment")
    print("\n{} problem(s).".format(problems) if problems else "\nReady.")
    return 1 if problems else 0


def _preview(body, passage_chars=160):
    body = json.loads(json.dumps(body))
    state = body.get("state")
    if isinstance(state, dict) and isinstance(state.get("passage"), str) and len(state["passage"]) > passage_chars:
        state["passage"] = state["passage"][:passage_chars] + "... [{} chars]".format(len(state["passage"]))
    return json.dumps(body, indent=2, ensure_ascii=False)


def cmd_dry_run(args, settings):
    chunks, company_name, pairs = load_inputs(args)
    chunks_l, pairs_l = limited(chunks, args.limit), limited(pairs, args.limit)
    done = {}
    if args.db.exists():
        store = jc.ResultStore(args.db, read_only=True)
        done = {("A", "jev"): store.completed_keys("A", "jev"), ("A", "qwen"): store.completed_keys("A", "qwen"),
                ("B", "jev"): store.completed_keys("B", "jev")}
        store.close()
    qwen_model = args.qwen_model or settings.ollama_model
    print("DRY RUN: nothing is sent and nothing is written.\n")
    print("Company: {} ({} chunks; {} mention AI/ML)".format(company_name, len(chunks), sum(jc.mentions_ai(c["chunk_text"]) for c in chunks)))
    print("Saved pairs: {}".format(len(pairs)))
    plan = (("A-jev", "A", "jev", chunks_l, "chunk_id"), ("A-qwen", "A", "qwen", chunks_l, "chunk_id"), ("B-jev", "B", "jev", pairs_l, "key"))
    for name, part, provider, items, key in plan:
        if name not in args.parts:
            continue
        remaining = sum(1 for item in items if item[key] not in done.get((part, provider), set()))
        model = settings.jev_model if provider == "jev" else qwen_model
        print("  {:7s} model={:14s} items={:4d} already done={:4d} to do={:4d}".format(
            name, model, len(items), len(items) - remaining, remaining))
    print("TYPESAFE_API_KEY present: {}".format("yes" if settings.typesafe_api_key else "no"))

    client = JevClient(api_key="dry-run-placeholder", model=settings.jev_model, base_url=settings.typesafe_base_url)
    print("\nExample Part A Jev request (POST {}):".format(client.endpoint))
    print(_preview(client.build_body({"passage": chunks[0]["chunk_text"]}, jc.part_a_jev_questions(company_name))))
    print("\nExample Part B Jev request:")
    print(_preview(client.build_body({"passage": pairs[0]["chunk_text"]}, jc.part_b_jev_questions(pairs[0]["question"]))))
    prompt = jc.part_a_qwen_prompt(company_name, chunks[0]["chunk_text"][:160] + "...")
    print("\nExample Part A Qwen prompt (model {}, temperature 0, think off):\n{}".format(qwen_model, prompt))
    return 0


def cmd_run(args, settings):
    chunks, company_name, pairs = load_inputs(args)
    qwen_model = args.qwen_model or settings.ollama_model
    needs_jev = bool({"A-jev", "B-jev"} & set(args.parts))
    if needs_jev and not settings.typesafe_api_key:
        print("TYPESAFE_API_KEY is not set. Add it to .env (never commit it), or run with --parts A-qwen.")
        return 2
    store = jc.ResultStore(args.db)
    store.log_event("run_started", {"parts": args.parts, "limit": args.limit, "jev_model": settings.jev_model,
                                    "qwen_model": qwen_model})
    status = 0
    try:
        if "A-jev" in args.parts:
            client = JevClient.from_settings(settings)
            print("\nPart A Jev: {} chunks, model {}".format(len(limited(chunks, args.limit)), client.model))
            print(jc.run_part_a_jev(store, client, limited(chunks, args.limit), company_name))
        if "A-qwen" in args.parts:
            print("\nPart A Qwen: {} chunks, model {}".format(len(limited(chunks, args.limit)), qwen_model))
            print(jc.run_part_a_qwen(store, settings.ollama_base_url, qwen_model, limited(chunks, args.limit), company_name))
        if "B-jev" in args.parts:
            client = JevClient.from_settings(settings)
            print("\nPart B Jev: {} pairs, model {}".format(len(limited(pairs, args.limit)), client.model))
            print(jc.run_part_b_jev(store, client, limited(pairs, args.limit)))
    except (jc.StopRun, jc.OllamaError) as exc:
        print("\nSTOPPED: {}".format(exc))
        store.log_event("run_stopped", {"reason": str(exc)})
        status = 1
    except KeyboardInterrupt:
        print("\nInterrupted; completed items are saved. Rerun the same command to resume.")
        status = 130
    finally:
        store.log_event("run_ended", {"status": status})
        store.close()
    build_report(args, settings, chunks, company_name, pairs)
    return status


def build_report(args, settings, chunks=None, company_name=None, pairs=None):
    if chunks is None:
        chunks, company_name, pairs = load_inputs(args)
    if not args.db.exists():
        print("No results yet ({} not found). Run the experiment first.".format(args.db))
        return 1
    store = jc.ResultStore(args.db, read_only=True)
    jev_a, qwen_a, jev_b = store.rows("A", "jev"), store.rows("A", "qwen"), store.rows("B", "jev")
    warmups = store.events("ollama_warmup")
    store.close()
    a_rows = jc.part_a_table(chunks, jev_a, qwen_a)
    b_rows = jc.part_b_table(pairs, jev_b)
    saved = {"qwen (saved)": jc.saved_question_timings(args.qwen_json), "gpt-oss (saved)": jc.saved_question_timings(args.gpt_json)}
    summary = jc.summarize(a_rows, b_rows, jev_a, qwen_a, jev_b, saved, warmups)
    disagreements = jc.disagreement_rows(a_rows, b_rows)
    qwen_model = args.qwen_model or settings.ollama_model
    jc.write_report(args.report_path, summary, a_rows, b_rows, disagreements, settings.jev_model, qwen_model)
    print("\n" + "\n".join("  ".join("" if v is None else str(v) for v in line)
                           for line in jc.summary_lines(summary, settings.jev_model, qwen_model)))
    print("\nReport written: {}".format(args.report_path))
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
