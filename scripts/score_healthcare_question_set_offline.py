"""Score sample1_test using the local Healthcare CSV export; Neon is not required."""
import argparse
import csv
import hashlib
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from collections import Counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
from cis_fin.settings import Settings
from score_healthcare_custom_chunks import score_passages_with_retry


def tokens(text):
    return {x for x in re.findall(r"[a-z0-9]{3,}", text.lower()) if x not in {"the", "and", "does", "report", "annual", "organization", "company"}}


def read_csv(path):
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def read_question_set(path):
    if path.suffix.lower() == ".txt":
        questions = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            number, separator, question = line.partition(".")
            if separator and number.isdigit() and question.strip():
                questions.append({"question_id": "q{:03d}".format(int(number)), "question": question.strip()})
        return {"question_set_id": path.stem, "questions": questions}
    return json.loads(path.read_text(encoding="utf-8"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--question-set", required=True)
    parser.add_argument("--company-id", action="append", required=True)
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    export = ROOT / "artifacts" / "healthcare_offline_export"
    question_set = read_question_set(Path(args.question_set))
    companies = {row["company_id"]: row for row in read_csv(export / "companies.csv")}
    chunks = read_csv(export / "chunks.csv")
    questions = question_set["questions"]
    selected = [companies[cid] for cid in args.company_id if cid in companies]
    if len(selected) != len(args.company_id):
        missing = sorted(set(args.company_id) - set(companies))
        raise ValueError("Company IDs are not present in the local export: {}. Re-export when Neon is available.".format(", ".join(missing)))
    output_dir = ROOT / "artifacts" / "healthcare_offline_results"
    output_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings.from_env()
    run_started_at = datetime.now(timezone.utc)
    run_started_at_utc = run_started_at.isoformat()
    model_slug = re.sub(r"[^A-Za-z0-9._-]+", "_", settings.ollama_model)
    output_path = output_dir / "{}_results_{}.json".format(question_set["question_set_id"], model_slug)
    existing = {}
    if args.resume and output_path.exists():
        existing = {
            row["company_id"] + "|" + row["question_id"] + "|" + row.get("question_hash", ""): row
            for row in json.loads(output_path.read_text(encoding="utf-8"))
            if row.get("question_hash")
        }
    results = dict(existing)
    for company_index, company in enumerate(selected, 1):
        company_chunks = [row for row in chunks if row["company_id"] == company["company_id"]]
        print("Company {}/{}: {} ({} local chunks)".format(company_index, len(selected), company["company_name"], len(company_chunks)), flush=True)
        for question_index, question in enumerate(questions, 1):
            question_started = time.perf_counter()
            question_started_at = datetime.now(timezone.utc).isoformat()
            question_hash = hashlib.sha256(question["question"].strip().encode("utf-8")).hexdigest()
            key = company["company_id"] + "|" + question["question_id"] + "|" + question_hash
            if args.resume and key in results:
                print("Question {}/{} {}: resumed".format(question_index, len(questions), question["question_id"]), flush=True)
                continue
            q_tokens = tokens(question["question"])
            ranked = []
            for chunk in company_chunks:
                overlap = len(q_tokens & tokens(chunk["chunk_text"]))
                if overlap:
                    ranked.append((overlap, chunk))
            ranked.sort(key=lambda item: (item[0], -int(item[1].get("chunk_index") or 0)), reverse=True)
            candidates = [chunk for _, chunk in ranked[:args.top_k]]
            scored = []
            if candidates:
                verdicts = score_passages_with_retry(settings, question["question"], [row["chunk_text"] for row in candidates])
                for chunk, verdict in zip(candidates, verdicts, strict=True):
                    relevant = bool(verdict.get("relevant"))
                    scored.append({
                        "chunk_id": chunk["chunk_id"], "page_start": chunk["page_start"], "page_end": chunk["page_end"],
                        "raw_score": int(verdict["score"]) if relevant else "-",
                        "score_100": int(verdict["score"]) * 20 if relevant else "-",
                        "evidence_type": verdict.get("evidence_type", "insufficient"),
                        "confidence": float(verdict.get("confidence", 0)),
                        "rationale": verdict.get("rationale", "") if relevant else "-",
                        "evidence_quote": verdict.get("evidence_quote", "") if relevant else "-",
                        "chunk_text": chunk["chunk_text"],
                    })
                print("  Evidence candidates for {}:".format(question["question_id"]), flush=True)
                for evidence_index, (chunk, verdict) in enumerate(zip(candidates, verdicts, strict=True), 1):
                    quote = (verdict.get("evidence_quote") or "").replace("\n", " ").strip()
                    rationale = (verdict.get("rationale") or "").replace("\n", " ").strip()
                    print(
                        "    {}. score={}/5 confidence={:.0%} pages={}-{} relevant={}".format(
                            evidence_index,
                            verdict.get("score", "-"),
                            float(verdict.get("confidence", 0)),
                            chunk.get("page_start", "-"),
                            chunk.get("page_end", "-"),
                            verdict.get("relevant", False),
                        ),
                        flush=True,
                    )
                    print("       evidence: {}".format(quote or "-"), flush=True)
                    print("       rationale: {}".format(rationale or "-"), flush=True)
            results[key] = {"question_set_id": question_set["question_set_id"], "company_id": company["company_id"], "company_name": company["company_name"], "question_id": question["question_id"], "question_hash": question_hash, "question": question["question"], "model": settings.ollama_model, "candidates": scored}
            results[key]["run_started_at_utc"] = run_started_at_utc
            results[key]["question_elapsed_seconds"] = round(time.perf_counter() - question_started, 2)
            results[key]["question_started_at_utc"] = question_started_at
            results[key]["question_ended_at_utc"] = datetime.now(timezone.utc).isoformat()
            output_path.write_text(json.dumps(list(results.values()), ensure_ascii=False, indent=2), encoding="utf-8")
            print("Question {}/{} {}: {} candidates".format(question_index, len(questions), question["question_id"], len(scored)), flush=True)
    run_ended_at = datetime.now(timezone.utc)
    run_elapsed_seconds = round((run_ended_at - run_started_at).total_seconds(), 2)
    for result in results.values():
        result["run_started_at_utc"] = run_started_at_utc
        result["run_ended_at_utc"] = run_ended_at.isoformat()
        result["run_elapsed_seconds"] = run_elapsed_seconds
    output_path.write_text(json.dumps(list(results.values()), ensure_ascii=False, indent=2), encoding="utf-8")
    print("Offline scoring complete: {} ({} seconds)".format(output_path, run_elapsed_seconds), flush=True)


if __name__ == "__main__":
    main()
