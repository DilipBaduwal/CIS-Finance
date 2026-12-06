"""Jev vs Ollama comparison on Max Healthcare (fully local data, no PostgreSQL/S3/Qdrant).

Part A: every Max Healthcare chunk is classified by Jev and by local Qwen:
        (1) does it show the company itself using/building/deploying AI,
        (2) maturity 0-5.
Part B: Jev re-scores the 450 saved question/passage pairs from the current
        method; saved Qwen and gpt-oss verdicts are compared, never rerun.

Results go to a resumable SQLite file; the report is an Excel workbook. Only
passage text, question and rubric are sent to Jev.
"""

import csv
import json
import math
import re
import sqlite3
import statistics
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from cis_fin.jev import JevClient, JevError, JevModelMismatchError, noul_question, score_question

MAX_COMPANY_ID = "8d77acd5-5b33-4159-b939-a36d5e30f4b8"
CUTOFFS = (0.3, 0.5, 0.7)
PRIMARY_CUTOFF = 0.5
PASSAGE_CHARS = 6000  # same truncation as scripts/score_healthcare_custom_chunks.py
AI_TERMS_CASED = re.compile(r"\bAI\b")
AI_TERMS_ANY_CASE = re.compile(r"artificial[\s-]+intelligence|machine[\s-]+learning", re.IGNORECASE)

# ---------------------------------------------------------------------------
# Part A rubric (shared wording for Jev and Qwen so the comparison is fair)
# ---------------------------------------------------------------------------

MATURITY_LEVELS = (
    "0 - None: the passage does not show the company itself using, building or deploying AI.",
    "1 - Plans only: the company states an intention, strategy or plan to use AI, with nothing yet built or running.",
    "2 - Early pilot: the company is piloting, testing, developing or has just launched an AI tool in a limited setting.",
    "3 - Established: an AI tool or system is in regular operational use by the company in at least one area.",
    "4 - Scaled: AI is deployed widely across multiple hospitals, departments, processes or large patient volumes.",
    "5 - Integrated with measured outcomes: AI is embedded in core workflows and the passage reports measured results "
    "(for example time saved, accuracy, cost or clinical outcomes).",
)


MAX_ALIASES = "Max Healthcare, MHIL or 'the Company'"
GENERIC_ALIASES = "'the Company'"


def initiative_definition(company_name: str, aliases: str = MAX_ALIASES) -> str:
    return (
        "The passage is from the annual report of {name} (also called " + aliases + "). "
        "Answer yes only if the passage shows {name} itself using, building, piloting or deploying artificial "
        "intelligence (AI, machine learning, deep learning, generative AI, NLP, computer vision or similar). "
        "General industry talk, market trends, a passing mention of AI, generic digital or IT work without AI, "
        "or AI used by a different organisation does not count."
    ).format(name=company_name)


def part_a_jev_questions(company_name: str, aliases: str = MAX_ALIASES) -> Dict[str, Dict[str, Any]]:
    definition = initiative_definition(company_name, aliases)
    return {
        "ai_initiative": noul_question(
            definition + " Does the passage show the company itself using, building or deploying AI?",
            true="The company itself uses, builds, pilots or deploys a specific AI capability described in the passage.",
            false="No company AI activity: only industry talk, a passing mention, non-AI technology, plans by others, or unrelated text.",
        ),
        "maturity": score_question(
            definition + " Rate the maturity of the company's own AI initiative shown in the passage. "
            "If the passage shows no such initiative, choose level 0.",
            MATURITY_LEVELS,
        ),
    }


def part_a_qwen_prompt(company_name: str, text: str) -> str:
    return (
        initiative_definition(company_name) + "\n\n"
        "Task 1: has_initiative = true only if the passage shows the company itself using, building or deploying AI.\n"
        "Task 2: if has_initiative is true, score its maturity using exactly one level:\n"
        + "\n".join(MATURITY_LEVELS) + "\n"
        "If has_initiative is false, score must be 0 and quote must be empty.\n"
        "quote must be a short sentence copied word for word from the passage that proves the initiative.\n"
        "rationale is one sentence. Never infer facts the passage does not state.\n\n"
        "PASSAGE:\n" + text[:PASSAGE_CHARS] + "\n\n"
        "Return exactly one JSON object and no other text, with keys: "
        "has_initiative (boolean), score (integer 0-5), quote (string), rationale (string)."
    )


# ---------------------------------------------------------------------------
# Part B rubric: mirrors SCORING_RULES in scripts/score_healthcare_custom_chunks.py
# ---------------------------------------------------------------------------

PART_B_LEVELS = (
    "0 - The passage gives no usable evidence of this capability.",
    "1 - Aspirational: intentions or plans only.",
    "2 - Early or isolated: an early, partial or isolated activity, or a related foundation only.",
    "3 - Established: the capability is clearly in place.",
    "4 - Strong or scaled: the capability is strong or scaled across the organisation.",
    "5 - Integrated or leading, with clear outcomes stated in the passage.",
)

PART_B_GUARDRAILS = (
    "Match the question's entity, capability and scope; do not infer clinical, AI, regulatory, enterprise-wide or "
    "health-tech claims that the passage does not state. The passage does not need to literally say "
    "'AI-enabled healthcare' when it clearly documents a relevant foundation, but the connection must be concrete. "
    "Generic or off-scope text is insufficient. Never infer missing facts."
)


def part_b_jev_questions(question: str) -> Dict[str, Dict[str, Any]]:
    header = "Healthcare AI-readiness question: {}\n{}".format(question.strip(), PART_B_GUARDRAILS)
    return {
        "relevant": noul_question(
            header + "\nIs the annual-report passage relevant evidence for this question?",
            true="Direct evidence that explicitly answers the question, or supporting evidence that clearly documents a concrete related foundation.",
            false="Insufficient: generic, off-scope, or would require inferring facts the passage does not state.",
        ),
        "direct": noul_question(
            header + "\nDoes the passage directly and explicitly answer the question, rather than only documenting a related foundation?",
        ),
        "score": score_question(
            header + "\nScore how strongly the passage evidences the capability asked about.",
            PART_B_LEVELS,
        ),
    }


def part_b_verdict(p_relevant: float, p_direct: float, level: int, cutoff: float = PRIMARY_CUTOFF) -> Dict[str, Any]:
    """Apply the current method's rules: insufficient -> no score; supporting -> score capped at 2."""
    if p_relevant < cutoff:
        return {"relevant": False, "evidence_type": "insufficient", "score": None}
    if p_direct >= cutoff:
        return {"relevant": True, "evidence_type": "direct", "score": int(level)}
    return {"relevant": True, "evidence_type": "supporting", "score": min(int(level), 2)}


# ---------------------------------------------------------------------------
# Local data
# ---------------------------------------------------------------------------


def read_csv_rows(path: Path) -> List[Dict[str, str]]:
    csv.field_size_limit(min(2 ** 31 - 1, 10 ** 9))
    with Path(path).open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _int_or_zero(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def load_company_chunks(chunks_csv: Path, company_id: str = MAX_COMPANY_ID) -> List[Dict[str, str]]:
    rows = [row for row in read_csv_rows(chunks_csv) if row.get("company_id") == company_id]
    rows.sort(key=lambda row: (_int_or_zero(row.get("page_start")), _int_or_zero(row.get("chunk_index")), row["chunk_id"]))
    return rows


def company_name_for(companies_csv: Path, company_id: str = MAX_COMPANY_ID) -> str:
    if Path(companies_csv).exists():
        for row in read_csv_rows(companies_csv):
            if row.get("company_id") == company_id and row.get("company_name"):
                return row["company_name"]
    return "Max Healthcare Institute Limited"


def _saved_verdict(candidate: Dict[str, Any]) -> Dict[str, Any]:
    raw = candidate.get("raw_score")
    score = raw if isinstance(raw, int) and not isinstance(raw, bool) else None
    evidence_type = candidate.get("evidence_type") or "insufficient"
    return {
        "relevant": score is not None and evidence_type != "insufficient",
        "evidence_type": evidence_type,
        "score": score,
        "confidence": candidate.get("confidence"),
        "rationale": candidate.get("rationale"),
    }


def load_saved_pairs(qwen_json: Path, gpt_oss_json: Path) -> List[Dict[str, Any]]:
    """Join the saved Qwen and gpt-oss results into the 450 question/passage pairs."""
    qwen_rows = json.loads(Path(qwen_json).read_text(encoding="utf-8"))
    gpt_rows = json.loads(Path(gpt_oss_json).read_text(encoding="utf-8"))
    gpt_index: Dict[str, Tuple[Dict[str, Any], Dict[str, Any]]] = {}
    for row in gpt_rows:
        for candidate in row.get("candidates", []):
            gpt_index[row["question_id"] + "|" + candidate["chunk_id"]] = (row, candidate)
    pairs: List[Dict[str, Any]] = []
    seen = set()
    for row in qwen_rows:
        candidates = row.get("candidates", [])
        for rank, candidate in enumerate(candidates, 1):
            key = row["question_id"] + "|" + candidate["chunk_id"]
            if key in seen:
                raise ValueError("Duplicate question/chunk pair in saved results: {}".format(key))
            seen.add(key)
            gpt_row, gpt_candidate = gpt_index.get(key, (None, None))
            pairs.append({
                "key": key,
                "question_id": row["question_id"],
                "question": row["question"],
                "chunk_id": candidate["chunk_id"],
                "rank": rank,
                "page_start": candidate.get("page_start"),
                "page_end": candidate.get("page_end"),
                "chunk_text": candidate.get("chunk_text") or "",
                "qwen": _saved_verdict(candidate),
                "qwen_model": row.get("model"),
                # The saved files only time whole questions (all candidates together).
                "qwen_seconds_est": _per_pair_seconds(row),
                "gpt_oss": _saved_verdict(gpt_candidate) if gpt_candidate else None,
                "gpt_oss_model": gpt_row.get("model") if gpt_row else None,
                "gpt_oss_seconds_est": _per_pair_seconds(gpt_row) if gpt_row else None,
            })
    return pairs


def _per_pair_seconds(row: Optional[Dict[str, Any]]) -> Optional[float]:
    if not row or not row.get("candidates") or not isinstance(row.get("question_elapsed_seconds"), (int, float)):
        return None
    return float(row["question_elapsed_seconds"]) / len(row["candidates"])


def saved_question_timings(path: Path) -> Dict[str, Any]:
    rows = json.loads(Path(path).read_text(encoding="utf-8"))
    seconds = [float(r["question_elapsed_seconds"]) for r in rows if isinstance(r.get("question_elapsed_seconds"), (int, float))]
    run_total = next((r.get("run_elapsed_seconds") for r in rows if r.get("run_elapsed_seconds")), None)
    return {"model": rows[0].get("model") if rows else None, "seconds": seconds, "run_elapsed_seconds": run_total}


def mentions_ai(text: str) -> bool:
    return bool(AI_TERMS_CASED.search(text or "") or AI_TERMS_ANY_CASE.search(text or ""))


# ---------------------------------------------------------------------------
# Quote verification
# ---------------------------------------------------------------------------

_QUOTE_TRANSLATION = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", " ": " "})


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").translate(_QUOTE_TRANSLATION)).strip().lower()


def quote_in_chunk(quote: str, chunk_text: str) -> bool:
    """True if every '...'-separated fragment of the quote appears in the chunk, in order."""
    haystack = _normalize(chunk_text)
    fragments = [_normalize(part).strip(" .\"'") for part in re.split(r"\.\.\.|…", quote or "")]
    fragments = [part for part in fragments if part]
    if not fragments:
        return False
    position = 0
    for fragment in fragments:
        found = haystack.find(fragment, position)
        if found < 0:
            return False
        position = found + len(fragment)
    return True


# ---------------------------------------------------------------------------
# Strict Ollama call for Part A (no model fallback; actual model is recorded)
# ---------------------------------------------------------------------------


class OllamaError(RuntimeError):
    pass


class OllamaModelMismatchError(OllamaError):
    pass


def _ollama_post(base_url: str, body: Dict[str, Any], timeout: float, opener: Callable = urlopen) -> Dict[str, Any]:
    request = Request(base_url.rstrip("/") + "/api/chat", data=json.dumps(body).encode("utf-8"),
                      headers={"Content-Type": "application/json"}, method="POST")
    try:
        with opener(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace")[:300]
        except Exception:
            detail = ""
        raise OllamaError("Ollama HTTP {} for model {!r}: {}".format(exc.code, body.get("model"), detail)) from None
    except (URLError, TimeoutError, ConnectionError) as exc:
        raise OllamaError("Ollama is not reachable: {}".format(getattr(exc, "reason", exc))) from None


def _check_ollama_model(requested: str, payload: Dict[str, Any]) -> str:
    actual = str(payload.get("model") or "")
    if actual != requested:
        raise OllamaModelMismatchError("Requested Ollama model {!r} but {!r} answered; stopping.".format(requested, actual))
    return actual


def ollama_warmup(base_url: str, model: str, timeout: float = 600, opener: Callable = urlopen) -> Dict[str, Any]:
    """Load the model into memory. Its time is reported separately and excluded from timing stats."""
    body = {"model": model, "stream": False, "think": False, "options": {"temperature": 0, "num_predict": 1},
            "messages": [{"role": "user", "content": "Reply with OK."}]}
    started = time.perf_counter()
    payload = _ollama_post(base_url, body, timeout, opener)
    actual = _check_ollama_model(model, payload)
    return {"model": actual, "elapsed_seconds": round(time.perf_counter() - started, 3),
            "load_duration_ns": payload.get("load_duration")}


def parse_json_object(content: str) -> Dict[str, Any]:
    content = (content or "").strip()
    decoder = json.JSONDecoder()
    for offset, character in enumerate(content):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(content[offset:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise OllamaError("Model reply contained no JSON object.")


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "yes", "y", "1"):
        return True
    if isinstance(value, str) and value.strip().lower() in ("false", "no", "n", "0", ""):
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    raise OllamaError("has_initiative is not a boolean: {!r}".format(value))


def validate_part_a_qwen(raw: Dict[str, Any], chunk_text: str) -> Dict[str, Any]:
    has_initiative = _as_bool(raw.get("has_initiative"))
    score = raw.get("score", 0)
    if isinstance(score, str) and score.strip().isdigit():
        score = int(score.strip())
    if isinstance(score, float) and score.is_integer():
        score = int(score)
    if score is None and not has_initiative:
        score = 0
    if not isinstance(score, int) or isinstance(score, bool) or not 0 <= score <= 5:
        raise OllamaError("score must be an integer 0-5, got {!r}".format(score))
    quote = raw.get("quote") or ""
    rationale = raw.get("rationale") or ""
    if not isinstance(quote, str) or not isinstance(rationale, str):
        raise OllamaError("quote and rationale must be strings.")
    if not has_initiative:
        score, quote = 0, ""
    verified = bool(has_initiative and quote_in_chunk(quote, chunk_text))
    return {
        "has_initiative": has_initiative,
        "score": score,
        "quote": quote,
        "rationale": rationale,
        "quote_in_chunk": verified if has_initiative else None,
        # Primary Qwen label: an initiative is only counted when its quote is verified.
        "verified_initiative": verified,
        "verified_score": score if verified else 0,
    }


def qwen_part_a_call(base_url: str, model: str, company_name: str, text: str, timeout: float = 600,
                     opener: Callable = urlopen) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    body = {"model": model, "stream": False, "think": False,
            "options": {"temperature": 0, "num_predict": 512},
            "messages": [{"role": "user", "content": part_a_qwen_prompt(company_name, text)}]}
    payload = _ollama_post(base_url, body, timeout, opener)
    actual = _check_ollama_model(model, payload)
    message = payload.get("message") or {}
    result = validate_part_a_qwen(parse_json_object(message.get("content") or ""), text)
    meta = {"actual_model": actual}
    for key in ("total_duration", "load_duration", "prompt_eval_count", "eval_count", "done_reason"):
        if key in payload:
            meta[key] = payload[key]
    return result, meta


# ---------------------------------------------------------------------------
# Resumable SQLite store
# ---------------------------------------------------------------------------


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ResultStore:
    def __init__(self, path: Path, read_only: bool = False):
        self.path = Path(path)
        if read_only:
            self.connection = sqlite3.connect("file:{}?mode=ro".format(self.path), uri=True)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.connection = sqlite3.connect(str(self.path))
            self.connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS results (
                    part TEXT NOT NULL, provider TEXT NOT NULL, item_key TEXT NOT NULL,
                    requested_model TEXT NOT NULL, actual_model TEXT, status TEXT NOT NULL,
                    attempts INTEGER, elapsed_seconds REAL, started_at_utc TEXT, ended_at_utc TEXT,
                    result_json TEXT, error TEXT,
                    PRIMARY KEY (part, provider, item_key)
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, at_utc TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT
                );
                """
            )
            self.connection.commit()

    def close(self):
        self.connection.close()

    def completed_keys(self, part: str, provider: str) -> set:
        rows = self.connection.execute(
            "SELECT item_key FROM results WHERE part=? AND provider=? AND status='ok'", (part, provider))
        return {row[0] for row in rows}

    def save(self, part: str, provider: str, item_key: str, requested_model: str, *, status: str,
             actual_model: Optional[str] = None, attempts: Optional[int] = None, elapsed_seconds: Optional[float] = None,
             started_at_utc: Optional[str] = None, result: Optional[Dict[str, Any]] = None, error: Optional[str] = None):
        self.connection.execute(
            """INSERT INTO results (part, provider, item_key, requested_model, actual_model, status, attempts,
                                    elapsed_seconds, started_at_utc, ended_at_utc, result_json, error)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(part, provider, item_key) DO UPDATE SET
                 requested_model=excluded.requested_model, actual_model=excluded.actual_model, status=excluded.status,
                 attempts=excluded.attempts, elapsed_seconds=excluded.elapsed_seconds,
                 started_at_utc=excluded.started_at_utc, ended_at_utc=excluded.ended_at_utc,
                 result_json=excluded.result_json, error=excluded.error""",
            (part, provider, item_key, requested_model, actual_model, status, attempts, elapsed_seconds,
             started_at_utc, utc_now(), json.dumps(result, ensure_ascii=False) if result is not None else None, error),
        )
        self.connection.commit()

    def rows(self, part: str, provider: str) -> Dict[str, Dict[str, Any]]:
        cursor = self.connection.execute(
            """SELECT item_key, requested_model, actual_model, status, attempts, elapsed_seconds,
                      started_at_utc, ended_at_utc, result_json, error
                 FROM results WHERE part=? AND provider=?""", (part, provider))
        out = {}
        for key, requested, actual, status, attempts, elapsed, started, ended, result_json, error in cursor:
            out[key] = {"requested_model": requested, "actual_model": actual, "status": status, "attempts": attempts,
                        "elapsed_seconds": elapsed, "started_at_utc": started, "ended_at_utc": ended,
                        "result": json.loads(result_json) if result_json else None, "error": error}
        return out

    def log_event(self, kind: str, detail: Dict[str, Any]):
        self.connection.execute("INSERT INTO events (at_utc, kind, detail) VALUES (?,?,?)",
                                (utc_now(), kind, json.dumps(detail, ensure_ascii=False)))
        self.connection.commit()

    def events(self, kind: Optional[str] = None) -> List[Dict[str, Any]]:
        sql = "SELECT at_utc, kind, detail FROM events" + (" WHERE kind=?" if kind else "") + " ORDER BY id"
        return [{"at_utc": a, "kind": k, "detail": json.loads(d) if d else None}
                for a, k, d in self.connection.execute(sql, (kind,) if kind else ())]


# ---------------------------------------------------------------------------
# Runners
# ---------------------------------------------------------------------------


class StopRun(RuntimeError):
    """Abort the run (model mismatch, bad credentials, or repeated failures)."""


MAX_CONSECUTIVE_FAILURES = 10


@dataclass
class RunCounters:
    done: int = 0
    skipped: int = 0
    failed: int = 0


def _run_items(store: ResultStore, part: str, provider: str, requested_model: str, items: Sequence[Tuple[str, Any]],
               call: Callable[[Any], Tuple[Dict[str, Any], str, int, float]], describe: Callable[[Dict[str, Any]], str],
               log: Callable[[str], None], fatal: Tuple[type, ...]) -> RunCounters:
    counters = RunCounters()
    completed = store.completed_keys(part, provider)
    consecutive_failures = 0
    announced_model = None
    total = len(items)
    for index, (key, item) in enumerate(items, 1):
        label = "[{} {} {}/{}]".format(part, provider, index, total)
        if key in completed:
            counters.skipped += 1
            continue
        started_at = utc_now()
        started = time.perf_counter()
        try:
            result, actual_model, attempts, elapsed = call(item)
        except fatal as exc:
            store.save(part, provider, key, requested_model, status="failed", started_at_utc=started_at,
                       elapsed_seconds=round(time.perf_counter() - started, 4), error="{}: {}".format(type(exc).__name__, exc))
            raise StopRun(str(exc)) from None
        except Exception as exc:  # recorded per item; the run continues
            counters.failed += 1
            consecutive_failures += 1
            attempts = getattr(exc, "attempts", None)
            store.save(part, provider, key, requested_model, status="failed", started_at_utc=started_at, attempts=attempts,
                       elapsed_seconds=round(time.perf_counter() - started, 4), error="{}: {}".format(type(exc).__name__, exc))
            log("{} FAILED {}: {}".format(label, key, type(exc).__name__))
            if isinstance(exc, JevError) and exc.status in (401, 403):
                raise StopRun("Jev rejected the API key (HTTP {}). Check TYPESAFE_API_KEY.".format(exc.status)) from None
            if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                raise StopRun("{} consecutive failures in part {} ({}); stopping. Rerun to resume.".format(
                    consecutive_failures, part, provider)) from None
            continue
        consecutive_failures = 0
        if actual_model != announced_model:
            log("{} model in use: {}".format(label, actual_model))
            store.log_event("model_used", {"part": part, "provider": provider, "requested": requested_model, "actual": actual_model})
            announced_model = actual_model
        store.save(part, provider, key, requested_model, status="ok", actual_model=actual_model, attempts=attempts,
                   elapsed_seconds=round(elapsed, 4), started_at_utc=started_at, result=result)
        counters.done += 1
        log("{} {} {:.2f}s".format(label, describe(result), elapsed))
    return counters


def run_part_a_jev(store: ResultStore, client: JevClient, chunks: Sequence[Dict[str, str]], company_name: str,
                   log: Callable[[str], None] = print) -> RunCounters:
    questions = part_a_jev_questions(company_name)

    def call(chunk):
        response = client.ask({"passage": chunk["chunk_text"][:PASSAGE_CHARS]}, questions)
        maturity = response.score("maturity")
        result = {"noul": response.noul("ai_initiative"), "maturity_level": maturity["level"],
                  "maturity_expected": maturity["expected"], "maturity_confidence": maturity["confidence"],
                  "maturity_probabilities": maturity["probabilities"], "usage": response.usage}
        return result, response.model, response.attempts, response.elapsed_seconds

    items = [(chunk["chunk_id"], chunk) for chunk in chunks]
    return _run_items(store, "A", "jev", client.model, items, call,
                      lambda r: "noul={:.3f} maturity={}".format(r["noul"], r["maturity_level"]), log,
                      (JevModelMismatchError,))


def aliases_for(company_id: str) -> str:
    """Max keeps the exact Part A wording; every other company is also called 'the Company'."""
    return MAX_ALIASES if company_id == MAX_COMPANY_ID else GENERIC_ALIASES


def load_candidates(path: Path) -> List[Dict[str, Any]]:
    """RAG candidate chunks for many companies (JSON list with company_id, company_name, chunk_id, chunk_text)."""
    rows = json.loads(Path(path).read_text(encoding="utf-8"))
    required = ("company_id", "company_name", "chunk_id", "chunk_text")
    seen = set()
    out = []
    for row in rows:
        missing = [k for k in required if not row.get(k)]
        if missing:
            raise ValueError("candidate row missing {}: {}".format(", ".join(missing), row.get("chunk_id")))
        key = candidate_key(row)
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def candidate_key(row: Dict[str, Any]) -> str:
    return "{}|{}".format(row["company_id"], row["chunk_id"])


def run_candidates_jev(store: ResultStore, client: JevClient, candidates: Sequence[Dict[str, Any]],
                       log: Callable[[str], None] = print) -> RunCounters:
    """Part A scoring (same questions as Max) for candidate chunks of many companies, one company name per chunk."""
    question_cache: Dict[Tuple[str, str], Dict[str, Dict[str, Any]]] = {}

    def call(row):
        cache_key = (row["company_id"], row["company_name"])
        if cache_key not in question_cache:
            question_cache[cache_key] = part_a_jev_questions(row["company_name"], aliases_for(row["company_id"]))
        response = client.ask({"passage": row["chunk_text"][:PASSAGE_CHARS]}, question_cache[cache_key])
        maturity = response.score("maturity")
        result = {"noul": response.noul("ai_initiative"), "maturity_level": maturity["level"],
                  "maturity_expected": maturity["expected"], "maturity_confidence": maturity["confidence"],
                  "maturity_probabilities": maturity["probabilities"], "usage": response.usage}
        return result, response.model, response.attempts, response.elapsed_seconds

    items = [(candidate_key(row), row) for row in candidates]
    return _run_items(store, "C", "jev", client.model, items, call,
                      lambda r: "noul={:.3f} maturity={}".format(r["noul"], r["maturity_level"]), log,
                      (JevModelMismatchError,))


def run_part_a_qwen(store: ResultStore, base_url: str, model: str, chunks: Sequence[Dict[str, str]], company_name: str,
                    log: Callable[[str], None] = print, opener: Callable = urlopen, timeout: float = 600) -> RunCounters:
    pending = [c for c in chunks if c["chunk_id"] not in store.completed_keys("A", "qwen")]
    if pending:
        warmup = ollama_warmup(base_url, model, opener=opener)
        store.log_event("ollama_warmup", warmup)
        log("Ollama warm-up ({}) took {:.1f}s; excluded from timing.".format(warmup["model"], warmup["elapsed_seconds"]))

    def call(chunk):
        started = time.perf_counter()
        result, meta = qwen_part_a_call(base_url, model, company_name, chunk["chunk_text"], timeout=timeout, opener=opener)
        result["ollama"] = meta
        return result, meta["actual_model"], 1, time.perf_counter() - started

    items = [(chunk["chunk_id"], chunk) for chunk in chunks]
    return _run_items(store, "A", "qwen", model, items, call,
                      lambda r: "initiative={} score={} quote_ok={}".format(r["has_initiative"], r["score"], r["quote_in_chunk"]),
                      log, (OllamaModelMismatchError,))


def run_part_b_jev(store: ResultStore, client: JevClient, pairs: Sequence[Dict[str, Any]],
                   log: Callable[[str], None] = print) -> RunCounters:
    def call(pair):
        response = client.ask({"passage": pair["chunk_text"][:PASSAGE_CHARS]}, part_b_jev_questions(pair["question"]))
        score = response.score("score")
        result = {"p_relevant": response.noul("relevant"), "p_direct": response.noul("direct"),
                  "score_level": score["level"], "score_expected": score["expected"],
                  "score_confidence": score["confidence"], "score_probabilities": score["probabilities"],
                  "usage": response.usage}
        return result, response.model, response.attempts, response.elapsed_seconds

    items = [(pair["key"], pair) for pair in pairs]
    return _run_items(store, "B", "jev", client.model, items, call,
                      lambda r: "relevant={:.3f} direct={:.3f} score={}".format(r["p_relevant"], r["p_direct"], r["score_level"]),
                      log, (JevModelMismatchError,))


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------


def percentile(values: Sequence[float], pct: float) -> Optional[float]:
    """Linear-interpolated percentile (same as numpy's default)."""
    data = sorted(values)
    if not data:
        return None
    if len(data) == 1:
        return data[0]
    rank = (len(data) - 1) * pct / 100.0
    low = math.floor(rank)
    high = math.ceil(rank)
    return data[low] + (data[high] - data[low]) * (rank - low)


def timing_stats(seconds: Sequence[float]) -> Dict[str, Optional[float]]:
    values = [float(s) for s in seconds if s is not None]
    return {
        "calls": len(values),
        "total_seconds": round(sum(values), 3) if values else 0.0,
        "mean_seconds": round(statistics.fmean(values), 3) if values else None,
        "median_seconds": round(statistics.median(values), 3) if values else None,
        "p95_seconds": round(percentile(values, 95), 3) if values else None,
        "min_seconds": round(min(values), 3) if values else None,
        "max_seconds": round(max(values), 3) if values else None,
    }


def cohen_kappa(a: Sequence[Any], b: Sequence[Any]) -> Optional[float]:
    if len(a) != len(b):
        raise ValueError("Sequences must have equal length.")
    n = len(a)
    if n == 0:
        return None
    observed = sum(1 for x, y in zip(a, b) if x == y) / n
    count_a, count_b = Counter(a), Counter(b)
    expected = sum(count_a[label] * count_b[label] for label in set(count_a) | set(count_b)) / (n * n)
    if expected == 1:
        return 1.0 if observed == 1 else None
    return (observed - expected) / (1 - expected)


def agreement(a: Sequence[Any], b: Sequence[Any]) -> Dict[str, Any]:
    n = len(a)
    kappa = cohen_kappa(a, b)
    return {"n": n, "agree_pct": round(100.0 * sum(x == y for x, y in zip(a, b)) / n, 1) if n else None,
            "kappa": round(kappa, 3) if kappa is not None else None}


def binary_confusion(pred: Sequence[bool], gold: Sequence[bool]) -> Dict[str, int]:
    return {
        "tp": sum(1 for p, g in zip(pred, gold) if p and g),
        "fp": sum(1 for p, g in zip(pred, gold) if p and not g),
        "fn": sum(1 for p, g in zip(pred, gold) if not p and g),
        "tn": sum(1 for p, g in zip(pred, gold) if not p and not g),
    }


def score_agreement(a: Sequence[Optional[int]], b: Sequence[Optional[int]]) -> Dict[str, Any]:
    both = [(x, y) for x, y in zip(a, b) if x is not None and y is not None]
    if not both:
        return {"n_both_scored": 0, "exact_pct": None, "within1_pct": None, "mae": None}
    n = len(both)
    return {
        "n_both_scored": n,
        "exact_pct": round(100.0 * sum(x == y for x, y in both) / n, 1),
        "within1_pct": round(100.0 * sum(abs(x - y) <= 1 for x, y in both) / n, 1),
        "mae": round(sum(abs(x - y) for x, y in both) / n, 3),
    }


def _r(value: Optional[float], digits: int = 3) -> Optional[float]:
    return round(value, digits) if value is not None else None


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def _ok(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    return row["result"] if row and row["status"] == "ok" and row.get("result") else None


def part_a_table(chunks: Sequence[Dict[str, str]], jev_rows: Dict[str, Dict[str, Any]], qwen_rows: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    table = []
    for chunk in chunks:
        cid = chunk["chunk_id"]
        jev_row, qwen_row = jev_rows.get(cid), qwen_rows.get(cid)
        jev, qwen = _ok(jev_row), _ok(qwen_row)
        row = {
            "chunk_id": cid, "page_start": chunk.get("page_start"), "page_end": chunk.get("page_end"),
            "chunk_index": chunk.get("chunk_index"), "mentions_ai": mentions_ai(chunk["chunk_text"]),
            "jev_status": jev_row["status"] if jev_row else "pending",
            "jev_noul": round(jev["noul"], 4) if jev else None,
            "jev_maturity_level": jev["maturity_level"] if jev else None,
            "jev_maturity_expected": round(jev["maturity_expected"], 3) if jev else None,
            "jev_seconds": jev_row["elapsed_seconds"] if jev else None,
            "qwen_status": qwen_row["status"] if qwen_row else "pending",
            "qwen_has_initiative": qwen["has_initiative"] if qwen else None,
            "qwen_quote_in_chunk": qwen["quote_in_chunk"] if qwen else None,
            "qwen_verified_initiative": qwen["verified_initiative"] if qwen else None,
            "qwen_score": qwen["score"] if qwen else None,
            "qwen_seconds": qwen_row["elapsed_seconds"] if qwen else None,
            "qwen_quote": qwen["quote"] if qwen else None,
            "qwen_rationale": qwen["rationale"] if qwen else None,
            "jev_error": jev_row["error"] if jev_row and jev_row["status"] != "ok" else None,
            "qwen_error": qwen_row["error"] if qwen_row and qwen_row["status"] != "ok" else None,
            "chunk_text": chunk["chunk_text"],
        }
        for cutoff in CUTOFFS:
            row["jev_yes_{}".format(cutoff)] = (jev["noul"] >= cutoff) if jev else None
        table.append(row)
    return table


def jev_maturity_at(row: Dict[str, Any], cutoff: float) -> Optional[int]:
    if row["jev_noul"] is None:
        return None
    return row["jev_maturity_level"] if row["jev_noul"] >= cutoff else 0


def part_b_table(pairs: Sequence[Dict[str, Any]], jev_rows: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    table = []
    for pair in pairs:
        jev_row = jev_rows.get(pair["key"])
        jev = _ok(jev_row)
        verdict = part_b_verdict(jev["p_relevant"], jev["p_direct"], jev["score_level"]) if jev else None
        qwen, gpt = pair["qwen"], pair["gpt_oss"] or {}
        table.append({
            "question_id": pair["question_id"], "rank": pair["rank"], "chunk_id": pair["chunk_id"],
            "page_start": pair["page_start"], "page_end": pair["page_end"],
            "jev_status": jev_row["status"] if jev_row else "pending",
            "jev_p_relevant": round(jev["p_relevant"], 4) if jev else None,
            "jev_p_direct": round(jev["p_direct"], 4) if jev else None,
            "jev_score_level": jev["score_level"] if jev else None,
            "jev_score_expected": round(jev["score_expected"], 3) if jev else None,
            "jev_relevant": verdict["relevant"] if verdict else None,
            "jev_evidence_type": verdict["evidence_type"] if verdict else None,
            "jev_score": verdict["score"] if verdict else None,
            "jev_seconds": jev_row["elapsed_seconds"] if jev else None,
            "qwen_relevant": qwen["relevant"], "qwen_evidence_type": qwen["evidence_type"], "qwen_score": qwen["score"],
            "gpt_oss_relevant": gpt.get("relevant"), "gpt_oss_evidence_type": gpt.get("evidence_type"),
            "gpt_oss_score": gpt.get("score"),
            "qwen_seconds_est": pair["qwen_seconds_est"], "gpt_oss_seconds_est": pair["gpt_oss_seconds_est"],
            "jev_error": jev_row["error"] if jev_row and jev_row["status"] != "ok" else None,
            "question": pair["question"], "chunk_text": pair["chunk_text"],
        })
    return table


def summarize(a_rows: List[Dict[str, Any]], b_rows: List[Dict[str, Any]], jev_a: Dict[str, Any], qwen_a: Dict[str, Any],
              jev_b: Dict[str, Any], saved_timings: Dict[str, Dict[str, Any]], warmups: List[Dict[str, Any]]) -> Dict[str, Any]:
    summary: Dict[str, Any] = {"part_a": {}, "part_b": {}, "timing": [], "filter_estimate": []}

    # --- timing (warm-up excluded: it is stored as an event, never as a result row) ---
    for part, provider, rows in (("A", "jev", jev_a), ("A", "qwen", qwen_a), ("B", "jev", jev_b)):
        ok_seconds = [r["elapsed_seconds"] for r in rows.values() if r["status"] == "ok"]
        stats = timing_stats(ok_seconds)
        models = sorted({r["actual_model"] for r in rows.values() if r["actual_model"]})
        tokens = sum(int((r["result"] or {}).get("usage", {}).get("input_tokens") or 0)
                     for r in rows.values() if r["status"] == "ok") if provider == "jev" else None
        summary["timing"].append(dict(stats, part=part, provider=provider, models=", ".join(models),
                                      ok=len(ok_seconds), failures=sum(r["status"] == "failed" for r in rows.values()),
                                      input_tokens=tokens, source="this run"))
    for name, saved in saved_timings.items():
        stats = timing_stats(saved["seconds"])
        summary["timing"].append(dict(stats, part="B", provider=name, models=saved["model"], ok=len(saved["seconds"]),
                                      failures=None, input_tokens=None,
                                      source="saved results; one call = one question (3 passages); run wall time {}s".format(
                                          saved["run_elapsed_seconds"])))
    summary["warmups"] = warmups

    # --- Part A agreement ---
    both = [r for r in a_rows if r["jev_noul"] is not None and r["qwen_verified_initiative"] is not None]
    summary["part_a"]["chunks"] = len(a_rows)
    summary["part_a"]["both_scored"] = len(both)
    summary["part_a"]["qwen_unverified_quotes"] = sum(1 for r in both if r["qwen_has_initiative"] and not r["qwen_quote_in_chunk"])
    for cutoff in CUTOFFS:
        jev_yes = [r["jev_noul"] >= cutoff for r in both]
        qwen_yes = [bool(r["qwen_verified_initiative"]) for r in both]
        stats = agreement(jev_yes, qwen_yes)
        stats.update(binary_confusion(jev_yes, qwen_yes))  # tp=both yes, fp=Jev only, fn=Qwen only
        stats["jev_yes"] = sum(jev_yes)
        stats["qwen_yes"] = sum(qwen_yes)
        stats.update(score_agreement(
            [r["jev_maturity_level"] if r["jev_noul"] >= cutoff and r["qwen_verified_initiative"] else None for r in both],
            [r["qwen_score"] if r["jev_noul"] >= cutoff and r["qwen_verified_initiative"] else None for r in both]))
        summary["part_a"]["cutoff_{}".format(cutoff)] = stats

    # --- Part B agreement ---
    scored = [r for r in b_rows if r["jev_relevant"] is not None]
    summary["part_b"]["pairs"] = len(b_rows)
    summary["part_b"]["jev_scored"] = len(scored)
    comparisons = (("jev", "qwen"), ("jev", "gpt_oss"), ("qwen", "gpt_oss"))
    for left, right in comparisons:
        rows = scored if "jev" in (left, right) else [r for r in b_rows if r["gpt_oss_relevant"] is not None]
        rows = [r for r in rows if r["{}_relevant".format(right)] is not None]
        relevance = agreement([r["{}_relevant".format(left)] for r in rows], [r["{}_relevant".format(right)] for r in rows])
        evidence = agreement([r["{}_evidence_type".format(left)] for r in rows], [r["{}_evidence_type".format(right)] for r in rows])
        scores = score_agreement([r["{}_score".format(left)] for r in rows], [r["{}_score".format(right)] for r in rows])
        summary["part_b"]["{}_vs_{}".format(left, right)] = {
            "n": relevance["n"], "relevance_agree_pct": relevance["agree_pct"], "relevance_kappa": relevance["kappa"],
            "evidence_type_agree_pct": evidence["agree_pct"], "evidence_type_kappa": evidence["kappa"], **scores,
            "left_relevant": sum(bool(r["{}_relevant".format(left)]) for r in rows),
            "right_relevant": sum(bool(r["{}_relevant".format(right)]) for r in rows),
        }

    # --- Jev filter then Qwen: estimated time at each cut-off ---
    a_complete = [r for r in a_rows if r["jev_seconds"] is not None and r["qwen_seconds"] is not None]
    jev_total_a = sum(r["jev_seconds"] for r in a_complete)
    qwen_total_a = sum(r["qwen_seconds"] for r in a_complete)
    qwen_pos_a = sum(bool(r["qwen_verified_initiative"]) for r in a_complete)
    b_complete = [r for r in scored if r["qwen_seconds_est"] is not None]
    jev_total_b = sum(r["jev_seconds"] for r in b_complete)
    for cutoff in CUTOFFS:
        kept = [r for r in a_complete if r["jev_noul"] >= cutoff]
        qwen_kept = sum(r["qwen_seconds"] for r in kept)
        summary["filter_estimate"].append({
            "part": "A", "cutoff": cutoff, "items": len(a_complete), "kept_for_qwen": len(kept),
            "jev_seconds": round(jev_total_a, 1), "qwen_seconds_on_kept": round(qwen_kept, 1),
            "estimated_total_seconds": round(jev_total_a + qwen_kept, 1), "qwen_only_seconds": round(qwen_total_a, 1),
            "time_saved_pct": round(100 * (1 - (jev_total_a + qwen_kept) / qwen_total_a), 1) if qwen_total_a else None,
            "qwen_positives_kept": "{}/{}".format(sum(bool(r["qwen_verified_initiative"]) for r in kept), qwen_pos_a),
        })
        kept_b = [r for r in b_complete if r["jev_p_relevant"] >= cutoff]
        qwen_b_all = sum(r["qwen_seconds_est"] for r in b_complete)
        qwen_b_kept = sum(r["qwen_seconds_est"] for r in kept_b)
        summary["filter_estimate"].append({
            "part": "B", "cutoff": cutoff, "items": len(b_complete), "kept_for_qwen": len(kept_b),
            "jev_seconds": round(jev_total_b, 1), "qwen_seconds_on_kept": round(qwen_b_kept, 1),
            "estimated_total_seconds": round(jev_total_b + qwen_b_kept, 1), "qwen_only_seconds": round(qwen_b_all, 1),
            "time_saved_pct": round(100 * (1 - (jev_total_b + qwen_b_kept) / qwen_b_all), 1) if qwen_b_all else None,
            "qwen_positives_kept": "{}/{}".format(sum(bool(r["qwen_relevant"]) for r in kept_b),
                                                  sum(bool(r["qwen_relevant"]) for r in b_complete)),
        })
    return summary


def disagreement_rows(a_rows: List[Dict[str, Any]], b_rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for r in a_rows:
        if r["jev_noul"] is None or r["qwen_verified_initiative"] is None:
            continue
        jev_yes = r["jev_noul"] >= PRIMARY_CUTOFF
        qwen_yes = bool(r["qwen_verified_initiative"])
        reason = None
        if jev_yes != qwen_yes:
            reason = "Jev only" if jev_yes else "Qwen only"
        elif jev_yes and abs(r["jev_maturity_level"] - r["qwen_score"]) >= 2:
            reason = "maturity differs by 2+"
        if reason:
            out.append({"part": "A", "reason": reason, "item": r["chunk_id"], "pages": _pages(r),
                        "jev": "noul={} maturity={}".format(r["jev_noul"], r["jev_maturity_level"]),
                        "qwen": "initiative={} quote_ok={} score={}".format(r["qwen_has_initiative"], r["qwen_quote_in_chunk"], r["qwen_score"]),
                        "gpt_oss": None, "question": None,
                        "qwen_rationale": r["qwen_rationale"], "chunk_text": r["chunk_text"]})
    for r in b_rows:
        if r["jev_relevant"] is None:
            continue
        reasons = []
        if r["jev_relevant"] != r["qwen_relevant"]:
            reasons.append("relevance vs Qwen")
        if r["gpt_oss_relevant"] is not None and r["jev_relevant"] != r["gpt_oss_relevant"]:
            reasons.append("relevance vs gpt-oss")
        for other in ("qwen", "gpt_oss"):
            if r["jev_score"] is not None and r["{}_score".format(other)] is not None and abs(r["jev_score"] - r["{}_score".format(other)]) >= 2:
                reasons.append("score vs {} differs by 2+".format(other))
        if reasons:
            out.append({"part": "B", "reason": "; ".join(reasons), "item": "{} #{} {}".format(r["question_id"], r["rank"], r["chunk_id"]),
                        "pages": _pages(r),
                        "jev": "{} score={} (p_rel={}, p_direct={})".format(r["jev_evidence_type"], r["jev_score"], r["jev_p_relevant"], r["jev_p_direct"]),
                        "qwen": "{} score={}".format(r["qwen_evidence_type"], r["qwen_score"]),
                        "gpt_oss": "{} score={}".format(r["gpt_oss_evidence_type"], r["gpt_oss_score"]),
                        "question": r["question"], "qwen_rationale": None, "chunk_text": r["chunk_text"]})
    return out


def _pages(row: Dict[str, Any]) -> str:
    start, end = row.get("page_start"), row.get("page_end")
    return str(start) if start == end else "{}-{}".format(start, end)


_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def clean_cell(value: Any) -> Any:
    if isinstance(value, str):
        return _ILLEGAL.sub(" ", value)[:32000]
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return value


def _write_table(workbook, title: str, rows: Sequence[Dict[str, Any]], columns: Optional[Sequence[str]] = None,
                 wide: Iterable[str] = ("chunk_text", "question", "qwen_rationale", "qwen_quote", "source", "note")):
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter

    sheet = workbook.create_sheet(title)
    if not rows:
        sheet.append(["(no rows yet)"])
        return sheet
    columns = list(columns or rows[0].keys())
    sheet.append(columns)
    for row in rows:
        sheet.append([clean_cell(row.get(column)) for column in columns])
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    wide = set(wide)
    for index, column in enumerate(columns, 1):
        letter = get_column_letter(index)
        sheet.column_dimensions[letter].width = 80 if column in wide else min(max(len(column) + 2, 10), 28)
        if column in wide:
            for cells in sheet.iter_rows(min_row=2, min_col=index, max_col=index):
                cells[0].alignment = Alignment(wrap_text=True, vertical="top")
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    return sheet


def summary_lines(summary: Dict[str, Any], jev_model: str, qwen_model: str) -> List[List[Any]]:
    lines: List[List[Any]] = [["Jev vs Ollama comparison - Max Healthcare"], ["Generated (UTC)", utc_now()],
                              ["Jev model requested", jev_model], ["Ollama model requested", qwen_model], []]
    lines.append(["Part A: every chunk"])
    a = summary["part_a"]
    lines += [["Chunks", a["chunks"]], ["Scored by both", a["both_scored"]],
              ["Qwen said yes but quote not found in chunk (counted as no)", a["qwen_unverified_quotes"]]]
    lines.append(["Cut-off", "Jev yes", "Qwen yes", "Both yes", "Jev only", "Qwen only", "Both no", "Agree %", "Kappa",
                  "Maturity n", "Exact %", "Within 1 %", "MAE"])
    for cutoff in CUTOFFS:
        s = a.get("cutoff_{}".format(cutoff))
        if s:
            lines.append([cutoff, s["jev_yes"], s["qwen_yes"], s["tp"], s["fp"], s["fn"], s["tn"], s["agree_pct"],
                          s["kappa"], s["n_both_scored"], s["exact_pct"], s["within1_pct"], s["mae"]])
    lines.append([])
    lines.append(["Part B: 450 saved question/passage pairs (Jev cut-off {})".format(PRIMARY_CUTOFF)])
    lines.append(["Comparison", "n", "Relevance agree %", "Relevance kappa", "Evidence type agree %", "Evidence type kappa",
                  "Score n", "Exact %", "Within 1 %", "MAE", "Left relevant", "Right relevant"])
    for name in ("jev_vs_qwen", "jev_vs_gpt_oss", "qwen_vs_gpt_oss"):
        s = summary["part_b"].get(name)
        if s:
            lines.append([name, s["n"], s["relevance_agree_pct"], s["relevance_kappa"], s["evidence_type_agree_pct"],
                          s["evidence_type_kappa"], s["n_both_scored"], s["exact_pct"], s["within1_pct"], s["mae"],
                          s["left_relevant"], s["right_relevant"]])
    lines.append([])
    lines.append(["Jev filter then Qwen: estimated time"])
    lines.append(["Part", "Cut-off", "Items", "Kept for Qwen", "Jev s", "Qwen s on kept", "Estimated total s",
                  "Qwen-only s", "Time saved %", "Qwen positives kept"])
    for e in summary["filter_estimate"]:
        lines.append([e["part"], e["cutoff"], e["items"], e["kept_for_qwen"], e["jev_seconds"], e["qwen_seconds_on_kept"],
                      e["estimated_total_seconds"], e["qwen_only_seconds"], e["time_saved_pct"], e["qwen_positives_kept"]])
    lines.append(["Assumes sequential calls. Part B Qwen times are per-question times from the saved run divided by 3."])
    return lines


def write_report(path: Path, summary: Dict[str, Any], a_rows, b_rows, disagreements, jev_model: str, qwen_model: str):
    from openpyxl import Workbook
    from openpyxl.styles import Font

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Summary"
    for line in summary_lines(summary, jev_model, qwen_model):
        sheet.append([clean_cell(v) for v in line])
        if len(line) == 1:
            sheet.cell(row=sheet.max_row, column=1).font = Font(bold=True)
    sheet.column_dimensions["A"].width = 48
    timing_columns = ["part", "provider", "models", "source", "calls", "ok", "failures", "total_seconds", "mean_seconds",
                      "median_seconds", "p95_seconds", "min_seconds", "max_seconds", "input_tokens"]
    timing = _write_table(workbook, "Timing", summary["timing"], timing_columns)
    timing.append([])
    for warmup in summary.get("warmups", []):
        timing.append(["Ollama warm-up (excluded)", warmup["detail"].get("model"), warmup["at_utc"],
                       "{}s".format(warmup["detail"].get("elapsed_seconds"))])
    _write_table(workbook, "Chunks", a_rows)
    _write_table(workbook, "Part B", b_rows)
    _write_table(workbook, "Disagreements", disagreements)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp.xlsx")
    workbook.save(temporary)
    temporary.replace(path)

