"""Minimal client for the TypeSafe System One API (Jev models).

API reference: https://docs.typesafe.ai/api/system-one.md

    POST {base_url}/v1/systemone
    Authorization: Bearer <TYPESAFE_API_KEY>
    {"model": "jev-1.14.0",
     "state": {...},                       # the content every question refers to
     "questions": {"name": {"type": "noul", "instructions": "...",
                            "criteria": {"true": "...", "false": "..."}},
                   "name2": {"type": "score", "instructions": "...",
                             "criteria": ["level 0", "level 1", ...]}}}

    -> {"model": "jev-1.14.0",
        "answers": {"name": {"type": "noul", "noul": 0.93},
                    "name2": {"type": "score", "score": 2.4, "confidence": 0.7,
                              "legend": {"0": "..."}, "probabilities": {"0": 0.1, ...}}},
        "usage": {"input_tokens": 512, "output_tokens": 4}}

Safety rules for this module:
- The API key is held privately and never appears in reprs, logs or error text.
- Only the caller-supplied state and questions are sent.
- No silent model fallback: if the API answers with a different model than the
  pinned one that was requested, JevModelMismatchError is raised.
"""

import json
import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Mapping, Optional, Sequence
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DEFAULT_BASE_URL = "https://api.typesafe.ai"
DEFAULT_MODEL = "jev-1.14.0"
# 429 rate limit and 529 overload are documented as retryable; transient 5xx
# gateway errors are treated the same way.
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504, 529})
MAX_SCORE_LEVELS = 10


class JevError(RuntimeError):
    """A Jev request failed. Messages never contain the API key."""

    def __init__(self, message: str, status: Optional[int] = None, attempts: int = 1):
        super().__init__(message)
        self.status = status
        self.attempts = attempts


class JevModelMismatchError(JevError):
    """The API answered with a different model than the pinned one requested."""


@dataclass(frozen=True)
class JevResponse:
    model: str
    answers: Dict[str, Dict[str, Any]]
    usage: Dict[str, Any]
    elapsed_seconds: float
    attempts: int

    def noul(self, name: str) -> float:
        answer = self._answer(name, "noul")
        value = answer.get("noul")
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= value <= 1:
            raise JevError("Jev returned an invalid noul value for {!r}.".format(name))
        return float(value)

    def score(self, name: str) -> Dict[str, Any]:
        """Return expected score, confidence, probabilities by level and the most likely level."""
        answer = self._answer(name, "score")
        expected = answer.get("score")
        if not isinstance(expected, (int, float)) or isinstance(expected, bool):
            raise JevError("Jev returned an invalid score value for {!r}.".format(name))
        raw_probabilities = answer.get("probabilities") or {}
        if not isinstance(raw_probabilities, Mapping):
            raise JevError("Jev returned invalid score probabilities for {!r}.".format(name))
        probabilities = {int(level): float(p) for level, p in raw_probabilities.items()}
        if probabilities:
            top_level = max(sorted(probabilities), key=lambda level: probabilities[level])
        else:
            top_level = int(round(float(expected)))
        confidence = answer.get("confidence")
        return {
            "expected": float(expected),
            "level": top_level,
            "confidence": float(confidence) if isinstance(confidence, (int, float)) else None,
            "probabilities": probabilities,
        }

    def _answer(self, name: str, expected_type: str) -> Dict[str, Any]:
        answer = self.answers.get(name)
        if not isinstance(answer, dict):
            raise JevError("Jev response has no answer for question {!r}.".format(name))
        if answer.get("type") != expected_type:
            raise JevError("Jev answer {!r} has type {!r}, expected {!r}.".format(name, answer.get("type"), expected_type))
        return answer


def noul_question(instructions: Any, true: Any = None, false: Any = None) -> Dict[str, Any]:
    question: Dict[str, Any] = {"type": "noul", "instructions": instructions}
    if true is not None or false is not None:
        question["criteria"] = {"true": true, "false": false}
    return question


def score_question(instructions: Any, levels: Sequence[Any]) -> Dict[str, Any]:
    """Score question; the index of each criteria entry is its level (0, 1, 2, ...)."""
    levels = list(levels)
    if not 2 <= len(levels) <= MAX_SCORE_LEVELS:
        raise ValueError("A Jev score question needs 2 to {} levels.".format(MAX_SCORE_LEVELS))
    return {"type": "score", "instructions": instructions, "criteria": levels}


@dataclass
class JevClient:
    api_key: str = field(repr=False)
    model: str = DEFAULT_MODEL
    base_url: str = DEFAULT_BASE_URL
    timeout_seconds: float = 120.0
    max_attempts: int = 4
    backoff_seconds: float = 2.0
    require_exact_model: bool = True
    # Injection points for tests.
    opener: Callable[..., Any] = field(default=urlopen, repr=False)
    sleep: Callable[[float], None] = field(default=time.sleep, repr=False)

    def __post_init__(self):
        if not self.api_key or not self.api_key.strip():
            raise JevError("TYPESAFE_API_KEY is not set; add it to your private .env file.")
        if not self.base_url.startswith("https://"):
            raise JevError("The TypeSafe base URL must use HTTPS.")
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1.")

    @classmethod
    def from_settings(cls, settings, **overrides) -> "JevClient":
        values = dict(
            api_key=settings.typesafe_api_key or "",
            model=settings.jev_model,
            base_url=settings.typesafe_base_url,
            timeout_seconds=settings.jev_timeout_seconds,
        )
        values.update(overrides)
        return cls(**values)

    @property
    def endpoint(self) -> str:
        return self.base_url.rstrip("/") + "/v1/systemone"

    def build_body(self, state: Any, questions: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
        if not questions:
            raise ValueError("At least one question is required.")
        return {"model": self.model, "state": state, "questions": dict(questions)}

    def ask(self, state: Any, questions: Mapping[str, Mapping[str, Any]]) -> JevResponse:
        """Send one System One request and return the parsed answers.

        elapsed_seconds covers every attempt including back-off waits, i.e. the
        real time a caller would spend on this call.
        """
        body = json.dumps(self.build_body(state, questions), ensure_ascii=False).encode("utf-8")
        started = time.perf_counter()
        last_error: Optional[JevError] = None
        for attempt in range(1, self.max_attempts + 1):
            request = Request(
                self.endpoint,
                data=body,
                headers={
                    "Authorization": "Bearer " + self.api_key,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                method="POST",
            )
            retry_after = None
            try:
                with self.opener(request, timeout=self.timeout_seconds) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                return self._parse(payload, questions, time.perf_counter() - started, attempt)
            except HTTPError as exc:
                detail = self._safe_detail(exc)
                last_error = JevError("Jev HTTP {}: {}".format(exc.code, detail), status=exc.code, attempts=attempt)
                if exc.code not in RETRYABLE_STATUS:
                    raise last_error from None
                retry_after = self._retry_after(exc)
            except (URLError, TimeoutError, ConnectionError) as exc:
                reason = getattr(exc, "reason", exc)
                last_error = JevError("Jev network error: {}".format(self._redact(str(reason))), attempts=attempt)
            except json.JSONDecodeError:
                last_error = JevError("Jev returned a response that is not JSON.", attempts=attempt)
            if attempt < self.max_attempts:
                wait = retry_after if retry_after is not None else self.backoff_seconds * (2 ** (attempt - 1))
                self.sleep(min(wait, 60.0) + random.uniform(0, 0.25))
        assert last_error is not None
        last_error.attempts = self.max_attempts
        raise last_error

    def _parse(self, payload: Any, questions: Mapping[str, Any], elapsed: float, attempt: int) -> JevResponse:
        if not isinstance(payload, dict) or not isinstance(payload.get("answers"), dict):
            raise JevError("Jev response is missing 'answers'.", attempts=attempt)
        actual_model = str(payload.get("model") or "")
        if self.require_exact_model and actual_model != self.model:
            raise JevModelMismatchError(
                "Requested model {!r} but Jev answered with {!r}; stopping instead of falling back.".format(self.model, actual_model),
                attempts=attempt,
            )
        missing = [name for name in questions if name not in payload["answers"]]
        if missing:
            raise JevError("Jev response has no answers for: {}".format(", ".join(missing)), attempts=attempt)
        return JevResponse(
            model=actual_model,
            answers=payload["answers"],
            usage=payload.get("usage") or {},
            elapsed_seconds=round(elapsed, 4),
            attempts=attempt,
        )

    def _redact(self, text: str) -> str:
        return text.replace(self.api_key, "[REDACTED]") if self.api_key else text

    def _safe_detail(self, exc: HTTPError) -> str:
        try:
            raw = exc.read().decode("utf-8", "replace")
        except Exception:
            raw = ""
        try:
            detail = json.loads(raw).get("detail", raw)
        except (ValueError, AttributeError):
            detail = raw
        text = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)
        return self._redact(text)[:500] or (exc.reason or "error")

    @staticmethod
    def _retry_after(exc: HTTPError) -> Optional[float]:
        headers = getattr(exc, "headers", None)
        value = headers.get("retry-after") if headers is not None else None
        try:
            return max(0.0, float(value)) if value is not None else None
        except ValueError:
            return None

