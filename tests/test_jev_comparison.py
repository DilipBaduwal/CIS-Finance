import csv
import importlib.util
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from cis_fin import jev_comparison as jc
from cis_fin.jev import JevClient

ROOT = Path(__file__).resolve().parents[1]
COMPANY = jc.MAX_COMPANY_ID
SECRET = "ts-secret-never-print"

CHUNK_TEXTS = [
    "MHIL developed an in-house AI-driven medical coding engine. It now runs in real time across all hospitals.",
    "The healthcare industry is increasingly adopting artificial intelligence.",
    "Revenue grew 18% on higher bed occupancy.",
    "We plan to explore machine learning for patient triage next year.",
    "Board meeting attendance was recorded for all directors.",
]


def write_fixture(folder: Path):
    export = folder / "export"
    export.mkdir()
    with (export / "chunks.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["chunk_id", "document_id", "company_id", "chunk_index", "page_start", "page_end", "chunk_text"])
        for index, text in enumerate(CHUNK_TEXTS):
            writer.writerow(["c{}".format(index), "d1", COMPANY, index, index + 1, index + 1, text])
        writer.writerow(["other", "d2", "another-company", 0, 1, 1, "AI elsewhere"])
    with (export / "companies.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["company_id", "company_name"])
        writer.writerow([COMPANY, "Max Healthcare Institute Limited"])

    def saved(model, verdicts):
        rows = []
        for qid, question in (("q001", "Does the company use AI for coding?"), ("q002", "Does it report revenue?")):
            candidates = []
            for cid in ("c0", "c2"):
                raw, etype = verdicts[(qid, cid)]
                candidates.append({"chunk_id": cid, "page_start": "1", "page_end": "1", "raw_score": raw,
                                   "score_100": raw * 20 if isinstance(raw, int) else "-", "evidence_type": etype,
                                   "confidence": 0.9, "rationale": "r", "evidence_quote": "q",
                                   "chunk_text": CHUNK_TEXTS[int(cid[1:])]})
            rows.append({"question_id": qid, "question": question, "model": model, "candidates": candidates,
                         "question_elapsed_seconds": 60.0, "run_elapsed_seconds": 130.0})
        return rows

    qwen = saved("qwen3.5:9b", {("q001", "c0"): (4, "direct"), ("q001", "c2"): ("-", "insufficient"),
                                ("q002", "c0"): ("-", "insufficient"), ("q002", "c2"): (2, "supporting")})
    gpt = saved("gpt-oss:20b", {("q001", "c0"): (3, "direct"), ("q001", "c2"): ("-", "insufficient"),
                                ("q002", "c0"): ("-", "insufficient"), ("q002", "c2"): ("-", "insufficient")})
    results = folder / "results"
    results.mkdir()
    (results / "qwen.json").write_text(json.dumps(qwen))
    (results / "gpt.json").write_text(json.dumps(gpt))
    return export, results


class FakeHTTP:
    """Answers Jev and Ollama requests offline and records every request body."""

    def __init__(self, jev_model="jev-1.14.0", ollama_model="qwen3.5:9b"):
        self.jev_model = jev_model
        self.ollama_model = ollama_model
        self.requests = []

    def __call__(self, request, timeout):
        body = json.loads(request.data.decode())
        self.requests.append({"url": request.full_url, "headers": dict(request.header_items()), "body": body})
        if request.full_url.endswith("/v1/systemone"):
            passage = body["state"]["passage"]
            ai = "AI-driven" in passage
            answers = {}
            for name, question in body["questions"].items():
                if question["type"] == "noul":
                    answers[name] = {"type": "noul", "noul": 0.95 if ai else 0.1}
                else:
                    answers[name] = {"type": "score", "score": 3.8 if ai else 0.2, "confidence": 0.8,
                                     "probabilities": {"0": 0.0, "1": 0.0, "2": 0.1, "3": 0.1, "4": 0.8, "5": 0.0}
                                     if ai else {"0": 0.9, "1": 0.1, "2": 0, "3": 0, "4": 0, "5": 0}}
            return _Resp({"model": self.jev_model, "answers": answers, "usage": {"input_tokens": 100, "output_tokens": 2}})
        if request.full_url.endswith("/api/chat"):
            content = body["messages"][-1]["content"]
            if content == "Reply with OK.":
                return _Resp({"model": self.ollama_model, "message": {"content": "OK"}, "load_duration": 5})
            passage = content.split("PASSAGE:\n", 1)[1]
            if "AI-driven" in passage:
                reply = {"has_initiative": True, "score": 4, "quote": "developed an in-house AI-driven medical coding engine",
                         "rationale": "Built and runs an AI engine."}
            elif "machine learning" in passage:
                reply = {"has_initiative": True, "score": 1, "quote": "invented quote not in passage", "rationale": "Plans."}
            else:
                reply = {"has_initiative": False, "score": 0, "quote": "", "rationale": "No AI."}
            return _Resp({"model": self.ollama_model, "message": {"content": "```json\n" + json.dumps(reply) + "\n```"},
                          "total_duration": 1000})
        raise AssertionError("Unexpected URL " + request.full_url)


class _Resp:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return json.dumps(self.payload).encode()


def quiet(*_args):
    return None


class HelperTests(unittest.TestCase):
    def test_quote_check_handles_whitespace_case_and_ellipsis(self):
        chunk = "MHIL developed an in-house  AI-driven\nmedical coding engine. It runs in real time."
        self.assertTrue(jc.quote_in_chunk("developed an in-house AI-driven medical coding engine", chunk))
        self.assertTrue(jc.quote_in_chunk("MHIL developed ... runs in real time.", chunk))
        self.assertFalse(jc.quote_in_chunk("runs in real time ... MHIL developed", chunk))
        self.assertFalse(jc.quote_in_chunk("an invented sentence", chunk))
        self.assertFalse(jc.quote_in_chunk("", chunk))

    def test_mentions_ai_terms(self):
        self.assertTrue(jc.mentions_ai("Our AI-driven engine"))
        self.assertTrue(jc.mentions_ai("uses Machine Learning"))
        self.assertTrue(jc.mentions_ai("artificial  intelligence"))
        self.assertFalse(jc.mentions_ai("We maintain a fair and safe environment"))
        self.assertFalse(jc.mentions_ai("The aim is growth"))

    def test_part_b_verdict_follows_current_rules(self):
        self.assertEqual(jc.part_b_verdict(0.2, 0.9, 5), {"relevant": False, "evidence_type": "insufficient", "score": None})
        self.assertEqual(jc.part_b_verdict(0.8, 0.9, 4)["score"], 4)
        self.assertEqual(jc.part_b_verdict(0.8, 0.1, 4), {"relevant": True, "evidence_type": "supporting", "score": 2})

    def test_validate_qwen_output(self):
        chunk = "Max deployed an AI triage tool."
        good = jc.validate_part_a_qwen({"has_initiative": "true", "score": "3", "quote": "deployed an AI triage tool",
                                        "rationale": "r"}, chunk)
        self.assertTrue(good["verified_initiative"])
        self.assertEqual(good["score"], 3)
        unverified = jc.validate_part_a_qwen({"has_initiative": True, "score": 3, "quote": "made up", "rationale": "r"}, chunk)
        self.assertFalse(unverified["verified_initiative"])
        self.assertEqual(unverified["verified_score"], 0)
        none = jc.validate_part_a_qwen({"has_initiative": False, "score": 4, "quote": "x", "rationale": "r"}, chunk)
        self.assertEqual((none["score"], none["quote"]), (0, ""))
        with self.assertRaises(jc.OllamaError):
            jc.validate_part_a_qwen({"has_initiative": True, "score": 7, "quote": "", "rationale": ""}, chunk)

    def test_statistics(self):
        self.assertEqual(jc.percentile([1, 2, 3, 4, 5], 50), 3)
        self.assertAlmostEqual(jc.percentile(list(range(1, 101)), 95), 95.05)
        stats = jc.timing_stats([1.0, 2.0, 3.0, 10.0])
        self.assertEqual(stats["calls"], 4)
        self.assertEqual(stats["total_seconds"], 16.0)
        self.assertEqual(stats["median_seconds"], 2.5)
        self.assertAlmostEqual(jc.cohen_kappa([1, 1, 0, 0], [1, 1, 0, 0]), 1.0)
        self.assertAlmostEqual(jc.cohen_kappa([1, 0, 1, 0], [1, 1, 0, 0]), 0.0)
        self.assertEqual(jc.binary_confusion([True, True, False, False], [True, False, True, False]),
                         {"tp": 1, "fp": 1, "fn": 1, "tn": 1})
        self.assertEqual(jc.score_agreement([1, 3, None], [1, 5, 2])["within1_pct"], 50.0)



class EndToEndOfflineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.export, self.results = write_fixture(self.folder)
        self.chunks = jc.load_company_chunks(self.export / "chunks.csv", COMPANY)
        self.pairs = jc.load_saved_pairs(self.results / "qwen.json", self.results / "gpt.json")
        self.store = jc.ResultStore(self.folder / "out" / "results.sqlite")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_loads_only_company_chunks_and_joins_saved_pairs(self):
        self.assertEqual(len(self.chunks), 5)
        self.assertEqual(len(self.pairs), 4)
        first = self.pairs[0]
        self.assertEqual(first["qwen"], {"relevant": True, "evidence_type": "direct", "score": 4, "confidence": 0.9, "rationale": "r"})
        self.assertEqual(first["gpt_oss"]["score"], 3)
        self.assertAlmostEqual(first["qwen_seconds_est"], 30.0)

    def test_full_offline_run_resume_and_report(self):
        http = FakeHTTP()
        client = JevClient(api_key=SECRET, opener=http, sleep=lambda _s: None)
        name = "Max Healthcare Institute Limited"
        jc.run_part_a_jev(self.store, client, self.chunks, name, log=quiet)
        jc.run_part_a_qwen(self.store, "http://ollama.test", "qwen3.5:9b", self.chunks, name, log=quiet, opener=http)
        jc.run_part_b_jev(self.store, client, self.pairs, log=quiet)
        calls_after_first_run = len(http.requests)
        self.assertEqual(calls_after_first_run, 5 + 1 + 5 + 4)  # Jev A + warm-up + Qwen A + Jev B

        # Only passage text, question and rubric are sent to Jev; the key only in the auth header.
        jev_bodies = [r for r in http.requests if r["url"].endswith("/v1/systemone")]
        for request in jev_bodies:
            self.assertEqual(set(request["body"]["state"]), {"passage"})
            self.assertNotIn(SECRET, json.dumps(request["body"]))
        part_b = jev_bodies[-1]["body"]["questions"]
        self.assertEqual(part_b["relevant"]["type"], "noul")
        self.assertEqual(len(part_b["score"]["criteria"]), 6)
        part_a = jev_bodies[0]["body"]["questions"]
        self.assertEqual(len(part_a["maturity"]["criteria"]), 6)

        # Qwen requests: temperature 0, think off, no structured-output fallback model.
        chat = [r["body"] for r in http.requests if r["url"].endswith("/api/chat")]
        self.assertTrue(all(b["model"] == "qwen3.5:9b" and b["think"] is False and b["options"]["temperature"] == 0 for b in chat))

        # Resume: a second run sends nothing (no warm-up either).
        jc.run_part_a_jev(self.store, client, self.chunks, name, log=quiet)
        jc.run_part_a_qwen(self.store, "http://ollama.test", "qwen3.5:9b", self.chunks, name, log=quiet, opener=http)
        jc.run_part_b_jev(self.store, client, self.pairs, log=quiet)
        self.assertEqual(len(http.requests), calls_after_first_run)

        qwen_rows = self.store.rows("A", "qwen")
        self.assertTrue(all(r["actual_model"] == "qwen3.5:9b" for r in qwen_rows.values()))
        ml_chunk = qwen_rows["c3"]["result"]
        self.assertTrue(ml_chunk["has_initiative"])
        self.assertFalse(ml_chunk["quote_in_chunk"])
        self.assertEqual(len(self.store.events("ollama_warmup")), 1)

        a_rows = jc.part_a_table(self.chunks, self.store.rows("A", "jev"), qwen_rows)
        b_rows = jc.part_b_table(self.pairs, self.store.rows("B", "jev"))
        saved = {"qwen (saved)": jc.saved_question_timings(self.results / "qwen.json")}
        summary = jc.summarize(a_rows, b_rows, self.store.rows("A", "jev"), qwen_rows, self.store.rows("B", "jev"),
                               saved, self.store.events("ollama_warmup"))

        cut = summary["part_a"]["cutoff_0.5"]
        self.assertEqual((cut["jev_yes"], cut["qwen_yes"], cut["agree_pct"]), (1, 1, 100.0))
        self.assertEqual(summary["part_a"]["qwen_unverified_quotes"], 1)
        self.assertNotIn("human", summary)
        self.assertEqual(summary["part_b"]["jev_vs_qwen"]["n"], 4)
        jev_b = {(r["question_id"], r["chunk_id"]): r for r in b_rows}
        self.assertEqual(jev_b[("q001", "c0")]["jev_score"], 4)
        self.assertEqual(jev_b[("q002", "c2")]["jev_evidence_type"], "insufficient")
        timing = {(t["part"], t["provider"]): t for t in summary["timing"]}
        self.assertEqual(timing[("A", "qwen")]["calls"], 5)  # warm-up excluded
        self.assertEqual(timing[("A", "jev")]["input_tokens"], 500)
        estimate = [e for e in summary["filter_estimate"] if e["part"] == "A" and e["cutoff"] == 0.5][0]
        self.assertEqual(estimate["kept_for_qwen"], 1)

        report_path = self.folder / "out" / "report.xlsx"
        disagreements = jc.disagreement_rows(a_rows, b_rows)
        jc.write_report(report_path, summary, a_rows, b_rows, disagreements, "jev-1.14.0", "qwen3.5:9b")
        from openpyxl import load_workbook
        self.assertEqual(load_workbook(report_path, read_only=True).sheetnames,
                         ["Summary", "Timing", "Chunks", "Part B", "Disagreements"])
        self.assertFalse(any(p.name.endswith(".xlsx") and p != report_path for p in (self.folder / "out").iterdir()))

    def test_model_mismatch_stops_run(self):
        client = JevClient(api_key=SECRET, opener=FakeHTTP(jev_model="jev-1.13.0"), sleep=lambda _s: None)
        with self.assertRaises(jc.StopRun):
            jc.run_part_a_jev(self.store, client, self.chunks, "Max", log=quiet)
        rows = self.store.rows("A", "jev")
        self.assertEqual([r["status"] for r in rows.values()], ["failed"])

        http = FakeHTTP(ollama_model="qwen2.5:7b")
        with self.assertRaises(jc.OllamaModelMismatchError):
            jc.run_part_a_qwen(self.store, "http://ollama.test", "qwen3.5:9b", self.chunks, "Max", log=quiet, opener=http)

    def test_failed_items_are_retried_on_next_run(self):
        http = FakeHTTP()
        calls = {"n": 0}

        def flaky(request, timeout):
            calls["n"] += 1
            if calls["n"] == 2:
                raise jc.HTTPError(request.full_url, 400, "bad", None, None)
            return http(request, timeout)

        client = JevClient(api_key=SECRET, opener=flaky, sleep=lambda _s: None)
        counters = jc.run_part_a_jev(self.store, client, self.chunks, "Max", log=quiet)
        self.assertEqual((counters.done, counters.failed), (4, 1))
        counters = jc.run_part_a_jev(self.store, client, self.chunks, "Max", log=quiet)
        self.assertEqual((counters.done, counters.skipped, counters.failed), (1, 4, 0))


def load_script():
    spec = importlib.util.spec_from_file_location("run_jev_comparison", ROOT / "scripts" / "run_jev_comparison.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ScriptTests(unittest.TestCase):
    def test_dry_run_makes_no_network_calls_and_writes_nothing(self):
        script = load_script()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            export, results = write_fixture(folder)
            out = folder / "out"
            argv = ["--dry-run", "--chunks", str(export / "chunks.csv"), "--companies", str(export / "companies.csv"),
                    "--qwen-json", str(results / "qwen.json"), "--gpt-json", str(results / "gpt.json"),
                    "--db", str(out / "x.sqlite"),
                    "--report-path", str(out / "r.xlsx")]
            with patch.dict("os.environ", {"TYPESAFE_API_KEY": SECRET, "CIS_FIN_ENV_FILE": str(folder / "none.env")}), \
                    patch("urllib.request.urlopen", side_effect=AssertionError("network call in dry run")), \
                    patch.object(script, "urlopen", side_effect=AssertionError("network call in dry run")):
                buffer = StringIO()
                with redirect_stdout(buffer):
                    status = script.main(argv)
            output = buffer.getvalue()
            self.assertEqual(status, 0)
            self.assertFalse(out.exists())
            self.assertNotIn(SECRET, output)
            self.assertIn("TYPESAFE_API_KEY present: yes", output)
            self.assertIn('"model": "jev-1.14.0"', output)

    def test_limit_and_parts_validation(self):
        script = load_script()
        args = script.parse_args(["--limit", "3", "--parts", "A-jev,B-jev"])
        self.assertEqual((args.limit, args.parts), (3, ["A-jev", "B-jev"]))
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            script.parse_args(["--parts", "C-jev"])


if __name__ == "__main__":
    unittest.main()
