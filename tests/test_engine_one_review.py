"""Contract tests for the one-review trial (#2485): the arm of a run, recorded once when the root run is created."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.delivery import (engine, engine_graders, engine_housekeeping, engine_ledger, engine_shell, engine_trials,
                                  fail_proof)

TIER = "fast"  # ledgers are written to a temporary directory; no repository is built and no child runs

NOW = datetime(2026, 12, 10, 10, tzinfo=timezone.utc)
PROJECT = "example/engine"
# sha256("example/engine#1") is even and sha256("example/engine#2") is odd (read with `shasum -a 256`, not the code).
TRIAL_ISSUE, CONTROL_ISSUE = 1, 2
OFF = {name: False for name in engine_trials.SWITCHES}
ON = {**OFF, "one-review": True}


def create(root: Path, issue: int, **given):
    return engine_ledger.create_run(
        project=PROJECT, issue=issue, procedure="direct", procedures_dir=engine.PROCEDURES_DIR,
        platform_revision="rev", host="host", inputs={}, now=NOW, root=root, **given)


def line_of(run: Path) -> dict:
    engine_ledger.append_event(run, {"event": "run_done", "at": "2026-12-10T11:00:00Z"})
    state = engine_ledger.fold(engine_ledger.read_run(run), engine_ledger.replay(run / "events.jsonl"),
                               lambda pid, started: False)
    return engine_housekeeping.history_line(state, NOW)


class ArmTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "runs"

    def test_each_issue_lands_in_one_arm_by_its_hash_every_time_and_its_runs_record_it(self):
        self.assertEqual(engine_trials.CONTROLLED, ("one-review",))
        self.assertIn("one-review", engine_trials.SWITCHES)
        for issue, arm in ((TRIAL_ISSUE, "trial"), (CONTROL_ISSUE, "control")):
            for _ in range(2):
                self.assertEqual(engine_trials.key(PROJECT, issue), f"{PROJECT}#{issue}")
                self.assertEqual(engine_trials.arm(PROJECT, issue), arm)

        for issue, arm in ((TRIAL_ISSUE, "trial"), (CONTROL_ISSUE, "control")):
            key = f"{PROJECT}#{issue}"
            record = engine_trials.record(ON, PROJECT, issue)
            self.assertEqual(record, {"arm": arm, "arm_key": key})
            root = create(self.root, issue, trials=ON, **record)
            self.assertEqual(engine_ledger.replay(root / "events.jsonl")[0],
                             {"event": "run_started", "at": "2026-12-10T10:00:00Z", "trials": ON,
                              "arm": arm, "arm_key": key})
            # the child copies the root's record, whatever the host has set now
            child = create(self.root, issue, **engine_shell._trials_of(root))
            self.assertEqual(engine_ledger.replay(child / "events.jsonl")[0]["arm"], arm)
            self.assertEqual(engine_ledger.replay(child / "events.jsonl")[0]["arm_key"], key)
            for run in (root, child):
                line = line_of(run)
                self.assertEqual((line["arm"], line["arm_key"]), (arm, key))

    def test_with_the_switch_off_no_arm_is_recorded(self):
        self.assertEqual(engine_trials.record(OFF, PROJECT, TRIAL_ISSUE), {})
        root = create(self.root, TRIAL_ISSUE, trials=OFF, **engine_trials.record(OFF, PROJECT, TRIAL_ISSUE))

        self.assertEqual(engine_ledger.replay(root / "events.jsonl"),
                         [{"event": "run_started", "at": "2026-12-10T10:00:00Z", "trials": OFF}])
        line = line_of(root)
        self.assertNotIn("arm", line)
        self.assertNotIn("arm_key", line)
        self.assertEqual(engine_shell._trials_of(root), {"trials": OFF})

    def test_a_run_made_before_the_record_has_no_arm_and_a_malformed_arm_is_refused(self):
        old = create(self.root, TRIAL_ISSUE)

        self.assertEqual(engine_shell._trials_of(old), {"trials": OFF})
        for bad in ({"arm": "both", "arm_key": "a#1"}, {"arm": "trial", "arm_key": ""}):
            with self.assertRaises(engine_ledger.LedgerError):
                engine_ledger.validate_event({"event": "run_started", "at": "2026-12-10T10:00:00Z",
                                              "trials": ON, **bad})


TESTS = [  # the proof's rows, as `fail-proof prove` prints them
    {"name": "tests/test_a.py::ATest::test_fails_without", "passes_with_change": True, "fails_without_change": True, "seconds": 0.1},
    {"name": "tests/test_a.py::ATest::test_passes_without", "passes_with_change": True, "fails_without_change": False, "seconds": 0.1},
]


def acceptance(first: str, second: str) -> list[dict]:
    return [{"id": "AC1", "text": "one", "kind": "code", "result": first},
            {"id": "AC2", "text": "two", "kind": "code", "result": second},
            {"id": "AC3", "text": "three", "kind": "evidence", "result": "posted later"}]


def grade(criteria: list, tests: list, *extra: str) -> tuple[int, dict]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = fail_proof.main(["grade", "--acceptance", json.dumps(criteria), "--tests", json.dumps(tests), *extra])
    return code, json.loads(out.getvalue())


def tally(criteria: list, graded: dict) -> str:
    return engine_graders.GRADERS["direct-lite-tally"].grade({
        "lite-review.verdict": graded["verdict"], "lite-review.findings": graded["findings"],
        "lite-review.escalate": graded["escalate"], "lite-review.acceptance": graded["acceptance"],
        "lite-independent.verdict": "pass", "lite-independent.findings": [], "implement.acceptance": criteria})


class GradeTest(unittest.TestCase):
    def test_a_round_with_one_code_criterion_the_proof_leaves_ungraded_does_not_pass(self):
        criteria = acceptance("ATest.test_fails_without fails without the change", "test_passes_without passes")
        code, graded = grade(criteria, TESTS)

        self.assertEqual(code, 0)
        self.assertEqual((graded["verdict"], graded["findings"], graded["escalate"]), ("pass", [], False))
        self.assertEqual([(g["id"], g["met"]) for g in graded["acceptance"]], [("AC1", True), ("AC2", False)])
        self.assertIn("fails without the change", graded["acceptance"][0]["evidence"])
        self.assertIn("passes without the change", graded["acceptance"][1]["evidence"])
        self.assertEqual(tally(criteria, graded), "findings")

        both = acceptance("tests/test_a.py::ATest::test_fails_without", "test_fails_without")
        _, graded = grade(both, TESTS)
        self.assertEqual([g["met"] for g in graded["acceptance"]], [True, True])
        self.assertEqual(tally(both, graded), "clean")

    def test_a_criterion_naming_no_row_or_only_part_of_a_name_or_under_an_unmeasured_proof_is_unmet(self):
        for result in ("no test named", "test_fails_without_more", "the fails_without test", ""):
            with self.subTest(result):
                _, graded = grade(acceptance(result, result), TESTS)
                self.assertEqual([g["met"] for g in graded["acceptance"]], [False, False])
                self.assertTrue(all(g["evidence"].strip() for g in graded["acceptance"]))
        named = acceptance("test_fails_without", "test_fails_without")
        code, graded = grade(named, [], "--measured", "false", "--reason", "no tests declaration")
        self.assertEqual((code, [g["met"] for g in graded["acceptance"]]), (0, [False, False]))
        self.assertIn("no tests declaration", graded["acceptance"][0]["evidence"])
        self.assertEqual(tally(named, graded), "findings")

    def test_a_malformed_acceptance_or_tests_is_an_error(self):
        for criteria, tests in (({"id": "AC1"}, TESTS), ([{"id": "AC1", "kind": "code"}], TESTS), (acceptance("a", "b"), {"name": "x"})):
            code, graded = grade(criteria, tests)
            self.assertEqual((code, graded["verdict"]), (1, "error"))
            self.assertTrue(graded["reason"])


if __name__ == "__main__":
    unittest.main()
