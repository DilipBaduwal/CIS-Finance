import io
import json
import unittest
from email.message import Message
from urllib.error import HTTPError

from cis_fin.jev import (
    JevClient,
    JevError,
    JevModelMismatchError,
    noul_question,
    score_question,
)
from cis_fin.settings import Settings

SECRET = "ts-test-secret-key-123"


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return json.dumps(self.payload).encode()


def http_error(code, detail="boom", retry_after=None):
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    body = io.BytesIO(json.dumps({"detail": detail}).encode())
    return HTTPError("https://api.typesafe.ai/v1/systemone", code, "error", headers, body)


def answer_payload(model="jev-1.14.0"):
    return {
        "model": model,
        "answers": {
            "ai": {"type": "noul", "noul": 0.91},
            "level": {"type": "score", "score": 2.6, "confidence": 0.7,
                      "legend": {"0": "a", "1": "b", "2": "c", "3": "d"},
                      "probabilities": {"0": 0.05, "1": 0.05, "2": 0.2, "3": 0.7}},
        },
        "usage": {"input_tokens": 321, "output_tokens": 3},
    }


QUESTIONS = {"ai": noul_question("Is it AI?"), "level": score_question("How mature?", ["a", "b", "c", "d"])}


class JevClientTests(unittest.TestCase):
    def make_client(self, responses, **kwargs):
        calls = []
        responses = list(responses)

        def opener(request, timeout):
            calls.append({"url": request.full_url, "headers": dict(request.header_items()),
                          "body": json.loads(request.data.decode()), "timeout": timeout})
            item = responses.pop(0)
            if isinstance(item, Exception):
                raise item
            return FakeResponse(item)

        client = JevClient(api_key=SECRET, opener=opener, sleep=lambda _s: None, **kwargs)
        return client, calls

    def test_request_format_matches_documented_api(self):
        client, calls = self.make_client([answer_payload()])
        response = client.ask({"passage": "Max built an AI coding engine."}, QUESTIONS)
        call = calls[0]
        self.assertEqual(call["url"], "https://api.typesafe.ai/v1/systemone")
        self.assertEqual(call["headers"]["Authorization"], "Bearer " + SECRET)
        self.assertEqual(call["body"]["model"], "jev-1.14.0")
        self.assertEqual(call["body"]["state"], {"passage": "Max built an AI coding engine."})
        self.assertEqual(call["body"]["questions"]["ai"]["type"], "noul")
        self.assertEqual(call["body"]["questions"]["level"]["criteria"], ["a", "b", "c", "d"])
        self.assertEqual(set(call["body"]), {"model", "state", "questions"})
        self.assertAlmostEqual(response.noul("ai"), 0.91)
        score = response.score("level")
        self.assertEqual(score["level"], 3)
        self.assertAlmostEqual(score["expected"], 2.6)
        self.assertEqual(response.model, "jev-1.14.0")
        self.assertEqual(response.usage["input_tokens"], 321)

    def test_model_mismatch_is_an_error_not_a_fallback(self):
        client, _ = self.make_client([answer_payload(model="jev-1.13.0")])
        with self.assertRaises(JevModelMismatchError):
            client.ask({"passage": "x"}, QUESTIONS)

    def test_retries_rate_limit_then_succeeds(self):
        waits = []
        client, calls = self.make_client([http_error(429, retry_after=3), http_error(529), answer_payload()])
        client.sleep = waits.append
        response = client.ask({"passage": "x"}, QUESTIONS)
        self.assertEqual(len(calls), 3)
        self.assertEqual(response.attempts, 3)
        self.assertGreaterEqual(waits[0], 3)

    def test_client_error_is_not_retried_and_key_is_redacted(self):
        client, calls = self.make_client([http_error(422, detail="bad key " + SECRET)])
        with self.assertRaises(JevError) as caught:
            client.ask({"passage": "x"}, QUESTIONS)
        self.assertEqual(len(calls), 1)
        self.assertEqual(caught.exception.status, 422)
        self.assertNotIn(SECRET, str(caught.exception))

    def test_gives_up_after_max_attempts(self):
        client, calls = self.make_client([http_error(503)] * 2, max_attempts=2)
        with self.assertRaises(JevError) as caught:
            client.ask({"passage": "x"}, QUESTIONS)
        self.assertEqual(len(calls), 2)
        self.assertEqual(caught.exception.attempts, 2)

    def test_missing_answer_and_wrong_type_raise(self):
        payload = answer_payload()
        del payload["answers"]["level"]
        client, _ = self.make_client([payload])
        with self.assertRaises(JevError):
            client.ask({"passage": "x"}, QUESTIONS)
        client, _ = self.make_client([answer_payload()])
        with self.assertRaises(JevError):
            client.ask({"passage": "x"}, QUESTIONS).noul("level")

    def test_key_never_in_repr_and_required(self):
        client, _ = self.make_client([])
        self.assertNotIn(SECRET, repr(client))
        with self.assertRaises(JevError):
            JevClient(api_key="")
        with self.assertRaises(JevError):
            JevClient(api_key=SECRET, base_url="http://insecure.example")

    def test_score_question_level_bounds(self):
        with self.assertRaises(ValueError):
            score_question("x", ["only one"])
        with self.assertRaises(ValueError):
            score_question("x", [str(i) for i in range(11)])
        self.assertEqual(len(score_question("x", [str(i) for i in range(6)])["criteria"]), 6)


class JevSettingsTests(unittest.TestCase):
    def test_defaults_and_key_hidden_from_repr(self):
        settings = Settings.from_env({"TYPESAFE_API_KEY": SECRET})
        self.assertEqual(settings.jev_model, "jev-1.14.0")
        self.assertEqual(settings.typesafe_base_url, "https://api.typesafe.ai")
        self.assertEqual(settings.typesafe_api_key, SECRET)
        self.assertNotIn(SECRET, repr(settings))
        self.assertEqual(Settings.from_env({}).missing_for("jev"), ("TYPESAFE_API_KEY",))

    def test_rejects_insecure_base_url_and_bad_timeout(self):
        with self.assertRaises(ValueError):
            Settings.from_env({"TYPESAFE_BASE_URL": "http://api.typesafe.ai"})
        with self.assertRaises(ValueError):
            Settings.from_env({"JEV_TIMEOUT_SECONDS": "abc"})

    def test_client_from_settings(self):
        settings = Settings.from_env({"TYPESAFE_API_KEY": SECRET, "JEV_MODEL": "jev-1.14.0"})
        client = JevClient.from_settings(settings)
        self.assertEqual(client.model, "jev-1.14.0")
        self.assertEqual(client.timeout_seconds, 120.0)


if __name__ == "__main__":
    unittest.main()
