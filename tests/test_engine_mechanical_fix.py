"""Contract tests for the mechanical-fix trial switch (#2486): a fix's own review is replaced by the skipped-test lint.

`mechanical-fix lint` judges the branch against its merge base with the skipped-test enforcer alone (B23): a rise is
`rose` with one finding per added skip, no rise is `held`.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import engine_ledger, engine_trials, mechanical_fix, verify_rounds

from .engine_procedure_copies import PROCEDURES
from .engine_step_coverage import StepCoverage
from .engine_verify_replay import (FIRST, PASSED_REVIEW, START, VERIFY_ROUND, Verification, fix_reply,
                                   replayed_case)
from .land_ledger_support import AT
from .never_rise_world import commit_all, git, mark_base, repo, write
from .test_verify_rounds import document

TIER = "integration"  # the lint compares two committed revisions, so the case builds a small git world

STEPS = StepCoverage(PROCEDURES, ("verify",), only=("fix-lint", "lint-narrowing"))
Replayed = replayed_case(STEPS)
ON = {**engine_trials.read({}), "mechanical-fix": True}
OFF = engine_trials.read({})
HELD = {"verdict": "held", "findings": []}


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


RUNNING = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_one(self):\n        self.assertEqual(1, 1)\n"
SKIPPED = RUNNING + "\n    @unittest.skip('later')\n    def test_two(self):\n        self.assertEqual(1, 1)\n"
ADDED = RUNNING + "\n    def test_two(self):\n        self.assertEqual(1, 1)\n"


def lint(root) -> dict:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mechanical_fix.main(["lint", "--worktree-path", str(root), "--integration-branch", "main"])
    return json.loads(out.getvalue())


def world(tmp, name, fixed_text):
    """A repository whose `origin/main` holds one running test and whose branch commits `fixed_text` over it."""
    (Path(tmp) / name).mkdir()
    root = repo(Path(tmp) / name)
    write(root, "tests/test_a.py", RUNNING)
    commit_all(root, "base")
    mark_base(root)
    git(root, "checkout", "-q", "-b", "fix")
    write(root, "tests/test_a.py", fixed_text)
    commit_all(root, "fix")
    return root


class LintCommandTest(unittest.TestCase):
    def test_a_fix_adding_a_skip_marker_rises_against_the_merge_base_and_one_without_holds(self):
        with tempfile.TemporaryDirectory() as tmp:
            rose = lint(world(tmp, "rose", SKIPPED))
            held = lint(world(tmp, "held", ADDED))

        self.assertEqual(rose["verdict"], "rose")
        self.assertEqual([(f["file"], f["failing_input"], f["severity"]) for f in rose["findings"]],
                         [("tests/test_a.py", "B23", "important")])
        self.assertIn("skip", rose["findings"][0]["summary"])
        self.assertEqual(held["verdict"], "held")
        self.assertEqual(held["findings"], [])


class Switched:
    """A delivery whose every run recorded `trials` on its first event, as the engine writes it."""

    trials = ON

    def run_of(self, procedure, **members):
        run = super().run_of(procedure, **members)
        engine_ledger.append_event(run, {"event": "run_started", "at": AT, "trials": self.trials})
        return run


class VerifyWalk(Switched, Verification, Replayed):
    def failed_fix(self, commit: str = FIRST) -> dict:
        """A verify run's failed read, the round that sends it to a fix, and a fix that records no test, whose
        range the real `verify-rounds fix-range` reads: the answer of `ws-check`."""
        self.failed_verification()
        self.read_round()
        self.report("fix", "done", fix_reply(START, commit, tests=[]))
        self.report("fixed", "done")
        check = verify_rounds.fix_range(str(self.repo), START, self.holder)
        return self.report("ws-check", check["verdict"], check)

    def rerun_passed(self, commit: str = FIRST) -> None:
        self.report("rerun", "passed", document("passed", head=commit))
        self.continued("round")


class VerifyRoundTest(VerifyWalk):
    def test_with_the_switch_on_a_failed_check_fix_goes_to_the_rerun_and_the_lint_with_no_fix_review_or_retest_session(self):
        check = self.failed_fix()
        self.report("fix-lint", "held", HELD)
        self.report("lint-narrowing", "rerun-failed-only")
        self.rerun_passed()

        landed = self.read_round()

        self.assertEqual(check["verdict"], "mechanical")
        self.assertEqual(landed["verdict"], "passed")
        history = self.history()
        self.assertEqual(history[history.index(("ws-check", "mechanical")):],
                         [("ws-check", "mechanical"), ("fix-lint", "held"), ("lint-narrowing", "rerun-failed-only"),
                          ("rerun", "passed"), ("round", "passed")])
        self.assertEqual(self.sessions(*self.walked), [("fix", 1)])
        self.assertEqual(self.halts(), [VERIFY_ROUND])


class VerifyRoundOffTest(VerifyWalk):
    trials = OFF

    def test_with_the_switch_off_the_same_fix_is_reviewed_and_then_retested(self):
        check = self.failed_fix()
        self.report("fix-review", "pass", PASSED_REVIEW)
        self.report("narrowing", "rerun-failed-only")
        self.rerun_passed()

        retest = self.read_round()

        self.assertEqual((check["verdict"], retest["verdict"]), ("unread", "retest"))
        history = self.history()
        self.assertEqual(history[history.index(("ws-check", "unread")):][:4],
                         [("ws-check", "unread"), ("fix-review", "pass"), ("narrowing", "rerun-failed-only"),
                          ("rerun", "passed")])
        self.assertEqual(history[-1], ("round", "retest"))
        self.assertEqual(self.sessions(*self.walked)[:2], [("fix", 1), ("fix-review", 1)])
        self.assertEqual(self.replay(*self.walked).action.step, "retest")
        self.assertNotIn(("fix-lint", "held"), history)


if __name__ == "__main__":
    unittest.main()
