"""Score persisted healthcare question/chunk matches using five disjoint workers."""
import argparse
import json
import os
import time
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import psycopg

from cis_fin.postgres import secure_postgres_dsn
from cis_fin.settings import Settings


SCHEMA = {
    "type": "object",
    "properties": {
        "relevant": {"type": "boolean"},
        "evidence_type": {"type": "string", "enum": ["direct", "supporting", "insufficient"]},
        "score": {"type": ["integer", "null"], "minimum": 0, "maximum": 5},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "rationale": {"type": "string"},
        "evidence_quote": {"type": "string"},
    },
    "required": ["relevant", "evidence_type", "score", "confidence", "rationale", "evidence_quote"],
}


SCORING_RULES = (
    "Classify evidence_type as direct, supporting, or insufficient. Direct evidence explicitly answers the question. "
    "Supporting evidence clearly documents a related foundation but does not prove the full claim. Insufficient evidence is generic or off-scope. "
    "Match the question's entity, capability, and scope; do not infer clinical, AI, regulatory, enterprise-wide, or health-tech claims that the passage does not state. "
    "The passage does not need to literally say 'AI-enabled healthcare' when it clearly documents a relevant foundation, but the connection must be concrete. "
    "If evidence_type=insufficient, relevant=false, score=null, and evidence_quote must be empty. Never infer missing facts. "
    "If evidence_type=direct, score from 0 to 5: 1=aspirational, 2=early or isolated, 3=established, "
    "4=strong/scaled, 5=integrated/leading with clear outcomes. "
    "If evidence_type=supporting, relevant=true and score must be 1 or 2 maximum. State exactly what the passage proves and do not claim an unmentioned outcome. "
    "Use a short verbatim quote and a one-sentence rationale for relevant evidence."
)


def score_one(settings, question, text):
    prompt = (
        f"Evaluate this annual-report passage for the healthcare AI-readiness question. {SCORING_RULES}\n"
        f"Question: {question}\nEvidence: {text[:6000]}\n"
        "Return exactly one JSON object and no other text, using these keys: "
        "relevant (boolean), score (integer 0-5 or null), confidence (number 0-1), "
        "evidence_type (direct, supporting, or insufficient), rationale (string), evidence_quote (string)."
    )
    # GPT-OSS may use a substantial portion of its output budget for internal
    # reasoning before emitting the JSON verdict. Keep one passage per request
    # and allow enough room for the final structured response.
    return request_scores(settings, prompt, SCHEMA, 2048)


def request_scores(settings, prompt, schema, max_output_tokens):
    body = {
        "model": settings.ollama_model,
        "stream": False,
        "think": False,
        "options": {"temperature": 0, "num_predict": max_output_tokens},
        "messages": [{"role": "user", "content": prompt}],
    }
    endpoint = settings.ollama_base_url.rstrip("/") + "/api/chat"
    request = Request(endpoint, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urlopen(request, timeout=300) as response:
            payload = json.loads(response.read())
    except HTTPError as exc:
        # Some local MLX Ollama models support JSON responses but not Ollama's
        # structured-output `format` parameter. Retry once without the schema;
        # the response is still parsed and validated below.
        if exc.code != 501:
            raise
        fallback = dict(body)
        # qwen3.5:9b on the installed MLX backend does not implement
        # structured output; qwen2.5:7b is installed locally and does.
        fallback["model"] = os.environ.get("OLLAMA_STRUCTURED_MODEL", "qwen2.5:7b")
        fallback_request = Request(endpoint, data=json.dumps(fallback).encode(), headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(fallback_request, timeout=300) as response:
            payload = json.loads(response.read())
    message = payload.get("message", {})
    content = (message.get("content") or "").strip().strip("`")
    # gpt-oss may place the structured answer in its reasoning field when
    # Ollama returns an empty visible content field.
    if not content:
        content = (message.get("thinking") or "").strip().strip("`")
    if not content:
        # Some local gpt-oss Ollama builds return an empty message when the
        # structured-output schema is too large. Retry the same request with
        # JSON instructions but without the format parameter.
        fallback = dict(body)
        fallback.pop("format", None)
        fallback["options"] = dict(body.get("options", {}), num_predict=max_output_tokens)
        fallback["messages"] = list(body["messages"]) + [
            {"role": "user", "content": "Return only valid JSON. Do not include reasoning, Markdown, or extra text."}
        ]
        fallback_request = Request(endpoint, data=json.dumps(fallback).encode(), headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(fallback_request, timeout=300) as response:
            fallback_payload = json.loads(response.read())
        fallback_message = fallback_payload.get("message", {})
        content = (fallback_message.get("content") or fallback_message.get("thinking") or "").strip().strip("`")
        message = fallback_message
    decoder = json.JSONDecoder()
    for offset, character in enumerate(content):
        if character not in "[{":
            continue
        try:
            value, _end = decoder.raw_decode(content[offset:])
            if isinstance(value, (dict, list)):
                return value
        except json.JSONDecodeError:
            continue
    # A reasoning-heavy GPT-OSS response may still omit the final JSON after
    # retries. Record an explicit abstention so one bad response cannot abort
    # the entire 30-question run; no score or evidence is invented.
    if schema.get("required") == SCHEMA["required"]:
        return {
            "relevant": False,
            "evidence_type": "insufficient",
            "score": None,
            "confidence": 0.0,
            "rationale": "Model did not return a parseable verdict; no score assigned.",
            "evidence_quote": "",
        }
    return {
        key: {
            "relevant": False,
            "evidence_type": "insufficient",
            "score": None,
            "confidence": 0.0,
            "rationale": "Model did not return a parseable verdict; no score assigned.",
            "evidence_quote": "",
        }
        for key in schema.get("required", [])
    }


def normalize_verdict(result):
    result = dict(result) if isinstance(result, dict) else {}
    result.setdefault("relevant", False)
    result.setdefault("evidence_type", "insufficient")
    result.setdefault("score", None)
    result.setdefault("confidence", 0.0)
    result.setdefault("rationale", "No complete evidence verdict was returned.")
    result.setdefault("evidence_quote", "")
    if result["evidence_type"] not in ("direct", "supporting", "insufficient"):
        result["evidence_type"] = "insufficient"
    if result["evidence_type"] == "insufficient":
        result["relevant"] = False
        result["score"] = None
        result["evidence_quote"] = ""
    elif result["evidence_type"] == "supporting" and isinstance(result["score"], int):
        result["score"] = min(result["score"], 2)
    return result


def score_passages(settings, question, texts):
    # Score one passage per request for every model. This keeps Qwen and
    # GPT-OSS on the same evidence unit, prompt, temperature, and validation
    # path so their results are comparable.
    results = []
    for text in texts:
        started = time.perf_counter()
        started_at = datetime.now(timezone.utc).isoformat()
        verdict = normalize_verdict(score_one(settings, question, text))
        verdict["elapsed_seconds"] = round(time.perf_counter() - started, 2)
        verdict["started_at_utc"] = started_at
        verdict["ended_at_utc"] = datetime.now(timezone.utc).isoformat()
        results.append(verdict)
    return results
    passages = {str(number): text[:6000] for number, text in enumerate(texts, 1)}
    schema = {
        "type": "object",
        "properties": dict.fromkeys(passages, SCHEMA),
        "required": list(passages),
        "additionalProperties": False,
    }
    prompt = (
        "Evaluate each numbered annual-report passage independently for the same healthcare AI-readiness question. "
        "Use only the text of that passage for its verdict. Return one result per passage using its number as the JSON key. "
        f"{SCORING_RULES}\nQuestion: {question}\nPassages: {json.dumps(passages, ensure_ascii=False)}"
    )
    results = request_scores(settings, prompt, schema, 384 * len(passages))
    if not isinstance(results, dict) or results.keys() != passages.keys():
        raise ValueError("Ollama must return exactly one verdict per passage.")
    for number, result in list(results.items()):
        if not isinstance(result, dict):
            result = {}
            results[number] = result
        # Treat an incomplete model response as an explicit abstention rather
        # than stopping the whole company/question run or inventing evidence.
        result.setdefault("relevant", False)
        result.setdefault("score", None)
        result.setdefault("confidence", 0.0)
        result.setdefault("rationale", "Model returned an incomplete verdict; no score assigned.")
        result.setdefault("evidence_quote", "")
        if isinstance(result["relevant"], str):
            result["relevant"] = result["relevant"].strip().lower() == "true"
        if type(result["relevant"]) is not bool:
            raise ValueError("Ollama returned an invalid relevance verdict.")
        score = result["score"]
        if isinstance(score, str) and score.strip().isdigit():
            result["score"] = int(score.strip())
            score = result["score"]
        if result["relevant"] and (type(score) is not int or not 0 <= score <= 5):
            raise ValueError("Ollama returned an invalid evidence score.")
        confidence = result["confidence"]
        if confidence is None:
            confidence = 0.5
        elif isinstance(confidence, str):
            confidence = float(confidence.strip().rstrip("%"))
            if confidence > 1:
                confidence /= 100
        elif isinstance(confidence, (int, float)) and confidence > 1:
            confidence /= 100
        result["confidence"] = confidence
        if type(confidence) not in (int, float) or not 0 <= confidence <= 1:
            raise ValueError("Ollama returned an invalid confidence.")
        if not isinstance(result["rationale"], str) or not isinstance(result["evidence_quote"], str):
            raise ValueError("Ollama returned invalid evidence text.")
    return [results[number] for number in passages]


def score_passages_with_retry(settings, question, texts, attempts=3):
    return retry_scoring(lambda: score_passages(settings, question, texts), attempts)


def score_with_retry(settings, question, text, attempts=3):
    return retry_scoring(lambda: score_one(settings, question, text), attempts)


def retry_scoring(score, attempts):
    last_error = None
    for attempt in range(attempts):
        try:
            return score()
        except Exception as exc:
            last_error = exc
            if attempt < attempts - 1:
                time.sleep(attempt + 1)
    raise last_error


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--system", type=int, required=True, help="Worker number, 1 through 5")
    parser.add_argument("--systems", type=int, default=5)
    parser.add_argument("--batch-size", type=int, default=5)
    parser.add_argument("--rescore", action="store_true")
    args = parser.parse_args()
    if args.systems != 5 or not 1 <= args.system <= args.systems:
        raise ValueError("Use exactly five systems and --system from 1 to 5")
    settings = Settings.from_env()
    with psycopg.connect(secure_postgres_dsn(settings.database_url), connect_timeout=15, autocommit=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT e.question_id, e.chunk_id, q.question_text, c.chunk_text
                               FROM healthcare_custom_question_evidence e
                               JOIN healthcare_custom_questions q ON q.question_id=e.question_id
                               JOIN chunks c ON c.chunk_id=e.chunk_id
                              WHERE (e.ai_score IS NULL AND e.ai_confidence IS NULL) OR %s
                              ORDER BY e.question_id, e.chunk_id""", (args.rescore,))
            all_rows = cursor.fetchall()
            assignments = [row for index, row in enumerate(all_rows) if index % args.systems == args.system - 1]
            total = len(assignments)
            print("System {}/{} assigned {} unscored question-chunk pairs.".format(args.system, args.systems, total), flush=True)
            completed = 0
            for start in range(0, total, args.batch_size):
                batch = assignments[start:start + args.batch_size]
                for question_id, chunk_id, question, text in batch:
                    try:
                        result = score_with_retry(settings, question, text)
                        relevant = bool(result.get("relevant", False))
                        score = int(result["score"]) if relevant else None
                        confidence = float(result["confidence"])
                        evidence_quote = result.get("evidence_quote", "") if relevant else ""
                        if (score is not None and not 0 <= score <= 5) or not 0 <= confidence <= 1:
                            raise ValueError("score/confidence outside allowed range")
                        cursor.execute("""UPDATE healthcare_custom_question_evidence
                           SET ai_score=%s, ai_confidence=%s, ai_rationale=%s, evidence_quote=%s
                           WHERE question_id=%s AND chunk_id=%s""", (score, confidence, result.get("rationale", ""), evidence_quote, question_id, chunk_id))
                        completed += 1
                    except Exception as exc:
                        print("System {} failed chunk {}: {} {}".format(args.system, chunk_id, type(exc).__name__, exc), flush=True)
                connection.commit()
                print("System {}/{} progress: {}/{}".format(args.system, args.systems, min(start + len(batch), total), total), flush=True)
    print("System {} complete: {}/{} reviewed.".format(args.system, completed, total), flush=True)


if __name__ == "__main__":
    main()
