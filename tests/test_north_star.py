"""Unit tests for north_star.py: the refusal rules, the judge contract and the evidence file.

The smoke test (scripts/smoke_test.py) asserts the README end to end. These tests pin down the
rules it does not reach. Run: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import copy
import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from _helpers import IsolatedHome

import north_star as ns

TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "star.example.json"


def good_star() -> dict:
    return copy.deepcopy(json.loads(TEMPLATE.read_text(encoding="utf-8")))


def write_judge(folder: Path, name: str, body: str) -> str:
    """A judge is any shell command. Write it as a script so no quoting can go wrong."""
    path = folder / f"{name}.py"
    path.write_text(body, encoding="utf-8")
    return f'"{sys.executable}" "{path}"'


# ── 1. refusal rules the smoke test does not reach ─────────────────────────

class ValidateStarRefusals(unittest.TestCase):

    def assertRefusedFor(self, star: dict, fragment: str) -> None:
        problems = ns.validate_star(star)
        self.assertTrue(any(fragment in p for p in problems),
                        f"expected a problem containing {fragment!r}, got {problems}")

    def test_the_template_is_drivable(self):
        self.assertEqual(ns.validate_star(good_star()), [])

    def test_goal_over_300_characters_is_refused(self):
        star = good_star()
        star["goal"] = "the report lands in the inbox " * 11
        self.assertRefusedFor(star, "goal: over 300 characters")

    def test_more_than_twelve_requirements_is_a_plan(self):
        star = good_star()
        star["requirements"] = [f"requirement number {i} holds" for i in range(13)]
        star["checks"] = {r: f"read the log line for {r}" for r in star["requirements"]}
        self.assertRefusedFor(star, "requirements: 13. Past 12 this is a plan")

    def test_requirement_over_200_characters_is_refused(self):
        star = good_star()
        long_req = "the job writes one row per order " * 7
        star["requirements"] = [long_req.strip()]
        star["checks"] = {long_req.strip(): "read the orders table after a run"}
        self.assertRefusedFor(star, "requirement too long")

    def test_a_check_under_three_words_verifies_nothing(self):
        star = good_star()
        first = star["requirements"][0]
        star["checks"][first] = "looks right"
        self.assertRefusedFor(star, "'looks right' is too short to verify anything")

    def test_a_check_keyed_to_no_requirement_is_refused(self):
        star = good_star()
        first = star["requirements"][0]
        star["checks"][first + " (typo)"] = star["checks"][first]
        self.assertRefusedFor(star, "matches no requirement exactly")

    def test_checks_must_be_an_object(self):
        star = good_star()
        star["checks"] = [star["checks"][r] for r in star["requirements"]]
        self.assertRefusedFor(star, "checks: must be an object")

    def test_unknown_fields_are_refused(self):
        star = good_star()
        star["notes"] = "remember to tidy up"
        self.assertRefusedFor(star, "unknown fields: notes")

    def test_gates_must_be_a_list(self):
        star = good_star()
        star["gates"] = "exit 0"
        self.assertRefusedFor(star, "gates: must be a list")


# ── 2. the judge and shell-gate contract ───────────────────────────────────

class JudgeContract(IsolatedHome):

    def judge(self, body: str):
        command = write_judge(self.home, "judge", body)
        return ns.run_judge(command, "demo", good_star(), "- ran it: exit 0", timeout_s=30)

    def test_a_silent_exit_0_means_met(self):
        met, weakest, extra, error = self.judge("raise SystemExit(0)\n")
        self.assertEqual((met, error), (True, ""))

    def test_a_silent_exit_1_means_not_met(self):
        met, weakest, extra, error = self.judge("raise SystemExit(1)\n")
        self.assertEqual((met, error), (False, ""))

    def test_a_verdict_wrapped_in_log_lines_is_still_read(self):
        met, weakest, extra, error = self.judge(
            'print("thinking about it")\n'
            'print(\'{"met": false, "weakest": "the release page", "model": "m1"}\')\n'
            'print("bye")\n')
        self.assertEqual(error, "")
        self.assertIs(met, False)
        self.assertEqual(weakest, "the release page")
        self.assertEqual(extra, {"model": "m1"})

    def test_a_verdict_that_is_not_json_fails_closed(self):
        met, weakest, extra, error = self.judge('print("met: yes")\n')
        self.assertIsNone(met)
        self.assertIn("not a readable verdict", error)

    def test_json_without_met_fails_closed(self):
        met, weakest, extra, error = self.judge('print(\'{"done": 0.9}\')\n')
        self.assertIsNone(met)
        self.assertIn("not a readable verdict", error)

    def test_the_judge_receives_the_star_and_the_state(self):
        capture = self.home / "payload.json"
        self.judge("import sys\n"
                   f"open(r'{capture}', 'w', encoding='utf-8').write(sys.stdin.read())\n"
                   "raise SystemExit(1)\n")
        payload = json.loads(capture.read_text(encoding="utf-8"))
        self.assertEqual(payload["name"], "demo")
        self.assertEqual(payload["requirements"], good_star()["requirements"])
        self.assertEqual(payload["state"], "- ran it: exit 0")

    @unittest.skip("BUG: a judge answering {\"met\": \"false\"} is read as met, because "
                   "parse_judge_output uses bool() on the value and any non-empty string is "
                   "true. A malformed verdict must never read as agreement (CONTRIBUTING.md). "
                   "Listed in the PR; app code left unchanged as asked.")
    def test_a_string_false_is_not_agreement(self):
        met, weakest, extra, error = self.judge('print(\'{"met": "false"}\')\n')
        self.assertIsNot(met, True)

    def test_a_gate_that_hangs_times_out_and_fails(self):
        passed, detail = ns.run_shell_gates(
            [f'"{sys.executable}" -c "import time; time.sleep(10)"'], timeout_s=1)
        self.assertFalse(passed)
        self.assertIn("gate timed out after 1s", detail)

    def test_the_first_failing_gate_stops_the_rest(self):
        marker = self.home / "second-ran"
        second = write_judge(self.home, "second",
                             f"open(r'{marker}', 'w').write('ran')\n")
        passed, detail = ns.run_shell_gates(["exit 4", second], timeout_s=30)
        self.assertFalse(passed)
        self.assertIn("gate failed (exit 4)", detail)
        self.assertFalse(marker.exists(), "a later gate ran after an earlier one failed")

    def test_gates_that_all_pass_let_the_gate_go_on(self):
        self.assertEqual(ns.run_shell_gates(["exit 0", "exit 0"], timeout_s=30), (True, ""))


# ── 5. the evidence file and star names ────────────────────────────────────

class EvidenceAndNames(IsolatedHome):

    def run_cli(self, *argv: str):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = ns.main(list(argv))
        return code, out.getvalue() + err.getvalue()

    def test_a_name_cannot_climb_out_of_the_stars_folder(self):
        path = ns.star_path("../../outside/Evil Name")
        self.assertEqual(path.parent, self.home / "stars")
        self.assertNotIn("/", ns.slug("../../outside/Evil Name"))

    def test_a_blank_name_is_refused(self):
        with self.assertRaises(SystemExit):
            ns.slug("  !!  ")

    def test_evidence_starts_with_a_header_and_appends_lines(self):
        ns.save_star("demo", good_star())
        code, _ = self.run_cli("evidence", "demo", "--add", "first", "--add", "  ")
        self.assertEqual(code, 0)
        code, _ = self.run_cli("evidence", "demo", "--add", "second")
        self.assertEqual(ns.state_path("demo").read_text(encoding="utf-8"),
                         "# evidence for north star demo\n- first\n- second\n")

    def test_evidence_added_after_a_hand_edit_starts_on_its_own_line(self):
        ns.save_star("demo", good_star())
        ns.state_path("demo").write_text("# notes\n- typed by hand", encoding="utf-8")
        self.run_cli("evidence", "demo", "--add", "from the tool")
        self.assertEqual(ns.state_path("demo").read_text(encoding="utf-8"),
                         "# notes\n- typed by hand\n- from the tool\n")

    def test_evidence_for_a_missing_star_is_refused(self):
        code, out = self.run_cli("evidence", "ghost", "--add", "x")
        self.assertEqual(code, 2)
        self.assertFalse(ns.state_path("ghost").exists())

    def test_gate_reads_only_the_tail_of_a_huge_evidence_file(self):
        ns.save_star("demo", good_star())
        ns.state_path("demo").write_text("old line\n" * 5000 + "- newest result\n",
                                         encoding="utf-8")
        command = write_judge(self.home, "echo_state",
                              "import json, sys\n"
                              "state = json.load(sys.stdin)['state']\n"
                              "print(json.dumps({'met': False, 'length': len(state)}))\n")
        result = ns.run_gate("demo", "", judge=command, timeout_s=30)
        self.assertEqual(result["judge"]["length"], 20000)


if __name__ == "__main__":
    unittest.main()
