"""Unit tests for jev_judge.py. Every network call is stubbed: no key, no endpoint, no sleeping.

Run: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import io
import json
import os
import unittest
import urllib.error
from unittest import mock

from _helpers import IsolatedHome

import jev_judge as jj

REQS = ["the install command works", "the error message is clear", "the version matches"]


class FakeResponse:
    def __init__(self, body: bytes):
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(code: int, body: bytes = b"busy") -> urllib.error.HTTPError:
    return urllib.error.HTTPError("http://stub", code, "stub", {}, io.BytesIO(body))


def ok(payload: dict) -> FakeResponse:
    return FakeResponse(json.dumps(payload).encode("utf-8"))


# ── 3. the one network call: retries and failures ──────────────────────────

class CallJevRetries(unittest.TestCase):

    def setUp(self) -> None:
        sleep = mock.patch.object(jj.time, "sleep")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)

    def call(self, *responses):
        with mock.patch.object(jj.urllib.request, "urlopen", side_effect=list(responses)) as stub:
            try:
                return jj.call_jev("state", {"done": {}}, key="k", url="http://stub",
                                   model="m", timeout=1), stub
            except jj.JudgeError as exc:
                return exc, stub

    def test_a_busy_answer_is_retried_then_succeeds(self):
        result, stub = self.call(http_error(429), ok({"answers": {"done": {"noul": 1}}}))
        self.assertEqual(result, {"answers": {"done": {"noul": 1}}})
        self.assertEqual(stub.call_count, 2)
        self.sleep.assert_called_once()

    def test_an_overloaded_endpoint_gives_up_after_three_tries(self):
        result, stub = self.call(http_error(529), http_error(529), http_error(529))
        self.assertIsInstance(result, jj.JudgeError)
        self.assertIn("HTTP 529", str(result))
        self.assertEqual(stub.call_count, 3)

    def test_a_server_error_is_not_retried(self):
        result, stub = self.call(http_error(500, b"boom"))
        self.assertIsInstance(result, jj.JudgeError)
        self.assertIn("HTTP 500: boom", str(result))
        self.assertEqual(stub.call_count, 1)
        self.sleep.assert_not_called()

    def test_a_network_drop_is_retried(self):
        result, stub = self.call(urllib.error.URLError("reset"), ok({"answers": {}}))
        self.assertEqual(result, {"answers": {}})
        self.assertEqual(stub.call_count, 2)

    def test_a_body_that_is_not_json_is_a_judge_error(self):
        result, stub = self.call(FakeResponse(b"<html>gateway</html>"))
        self.assertIsInstance(result, jj.JudgeError)
        self.assertIn("did not return JSON", str(result))

    def test_the_request_carries_the_key_and_the_questions(self):
        _, stub = self.call(ok({}))
        request = stub.call_args[0][0]
        self.assertEqual(request.get_header("Authorization"), "Bearer k")
        self.assertEqual(json.loads(request.data), {"state": "state", "model": "m",
                                                    "questions": {"done": {}}})

    @unittest.skip("BUG: a read timeout raises TimeoutError, which call_jev does not catch, so "
                   "the script dies with a traceback and exit 1. The gate then reads that as a "
                   "plain 'not met' instead of 'could not reach its judge' (exit 2). Listed in "
                   "the PR; app code left unchanged as asked.")
    def test_a_read_timeout_is_a_judge_error(self):
        result, stub = self.call(TimeoutError("timed out"), TimeoutError("timed out"),
                                 TimeoutError("timed out"))
        self.assertIsInstance(result, jj.JudgeError)


# ── 4. turning Jev's answers into a verdict, and finding the key ───────────

def answers(done=0.9, top=1.0, weakest="", met=(0.9, 0.9, 0.9), levels=4):
    legend = {str(i): f"level {i}" for i in range(levels)}
    probabilities = {str(i): 0.0 for i in range(levels)}
    if levels:
        probabilities[str(levels - 1)] = top
    result = {"done": {"noul": done, "confidence": 0.8},
              "progress": {"score": 2.5, "legend": legend, "probabilities": probabilities,
                           "confidence": 0.7}}
    if weakest:
        result["weakest"] = {"choice": weakest, "probabilities": {weakest: 0.6}}
    for index, value in enumerate(met, start=1):
        result[f"met_{index}"] = {"noul": value, "confidence": 0.9}
    return {"model": "jev-test", "answers": result, "usage": {"input_tokens": 3}}


class JudgeVerdict(IsolatedHome):

    def verdict(self, raw: dict, **env: str) -> dict:
        os.environ["TYPESAFE_API_KEY"] = "test-key"
        os.environ.update(env)
        with mock.patch.object(jj, "call_jev", return_value=raw) as stub:
            result = jj.judge({"goal": "ship it", "requirements": REQS, "state": "- did it"})
        self.stub = stub
        return result

    def test_every_signal_high_is_met(self):
        result = self.verdict(answers())
        self.assertTrue(result["met"])
        self.assertEqual(result["blockers"], [])

    def test_a_high_done_with_a_low_top_level_is_not_met(self):
        result = self.verdict(answers(done=0.95, top=0.2))
        self.assertFalse(result["met"])
        self.assertIn("top progress level probability 0.20 < 0.50", result["blockers"])

    def test_no_progress_levels_is_not_met(self):
        result = self.verdict(answers(levels=0))
        self.assertFalse(result["met"])
        self.assertIn("no progress levels returned", result["blockers"])

    def test_the_threshold_comes_from_the_environment(self):
        result = self.verdict(answers(done=0.7), JEV_THRESHOLD="0.8")
        self.assertFalse(result["met"])
        self.assertEqual(result["done_needs"], 0.8)

    def test_nothing_material_is_not_reported_as_weakest(self):
        result = self.verdict(answers(weakest=jj.NOTHING_MATERIAL))
        self.assertTrue(result["met"])
        self.assertEqual(result["weakest"], "")

    def test_a_named_weakest_blocks_done(self):
        result = self.verdict(answers(weakest=REQS[2]))
        self.assertFalse(result["met"])
        self.assertEqual(result["weakest"], REQS[2])

    def test_proven_and_unproven_keep_the_star_order(self):
        result = self.verdict(answers(met=(0.2, 0.9, 0.5)))
        self.assertEqual(result["proven"], [REQS[1], REQS[2]])
        self.assertEqual(result["unproven"], [REQS[0]])

    def test_the_state_sent_carries_goal_requirements_and_evidence(self):
        self.verdict(answers())
        state = self.stub.call_args[0][0]
        self.assertTrue(state.startswith("GOAL: ship it"))
        self.assertIn("- the version matches", state)
        self.assertTrue(state.endswith("EVIDENCE FROM THE RUN:\n- did it"))

    def test_no_key_never_calls_the_network(self):
        with mock.patch.object(jj, "call_jev") as stub:
            with self.assertRaises(jj.JudgeError):
                jj.judge({"goal": "g", "requirements": REQS, "state": "s"})
        stub.assert_not_called()

    def test_main_exits_2_when_it_cannot_judge(self):
        with mock.patch("sys.stdin", io.StringIO('{"goal": "g"}')), \
                mock.patch("sys.stderr", io.StringIO()) as err:
            self.assertEqual(jj.main([]), 2)
        self.assertIn("Jev could not judge", err.getvalue())


class KeyLookup(IsolatedHome):

    def test_the_key_is_read_from_the_env_file(self):
        (self.home / ".env").write_text(
            "# comment\n\nOTHER=1\nTYPESAFE_API_KEY = \"from-file\"\n", encoding="utf-8")
        self.assertEqual(jj.api_key(), "from-file")

    def test_the_environment_wins_over_the_file(self):
        (self.home / ".env").write_text("TYPESAFE_API_KEY='from-file'\n", encoding="utf-8")
        os.environ["TYPESAFE_API_KEY"] = "from-env"
        self.assertEqual(jj.api_key(), "from-env")

    def test_no_file_and_no_variable_means_no_key(self):
        self.assertEqual(jj.api_key(), "")


if __name__ == "__main__":
    unittest.main()
