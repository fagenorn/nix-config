"""Branch tests of the reviews of the fix rounds of the shipped `verify` procedure: the fix review, its findings, its second
fix and each stop. Each is replayed in this process.

`engine_core.replay` walks the shipped `verify` procedure over prepared `entered` and `outcome` events (`replayed` in
`tests/engine_verify_replay.py`): the core grades each decide step with the real `GRADERS` itself, and the action it takes
next, with the transitions it took, is what each test reads. The round the first three tests walk is the answer of the
real `verify-rounds round-reviewed` command over an engine ledger of the steps before it (`Verification`), so a restated
finding is `review-spent` and a new one is briefed to the second fix as the command's own problem. The module's coverage
judges the steps (`JUDGED`) from those transitions: a step it names is walked here and run at step level elsewhere
(`verified-tree` in `tests/test_verified_tree.py` and `tests/test_verified_tree_narrowed.py`, `verify-rounds` in
`tests/test_verify_rounds.py`, the graders in `tests/test_engine_graders.py`); the whole stubbed delivery of
`tests/test_engine_verify_retest_on_dotnet.py` keeps the one walk of the route through the real shell."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery.engine_core import Done, StartSession, Stop
from tests.engine_look_support import edges_of
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_verify_replay import (FINDING, FIRST, FOUND, MINOR, PASSED_REVIEW, PREFLIGHT, SECOND, START,
                                        UNUSABLE, VERIFY_ROUND, Verification, fix_range, fix_reply, prompt_of, replayed_case, round_of)
from tests.test_verify_rounds import document

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs

JUDGED = ("preflight", "checks", "round", "fix", "fixed", "ws-check", "fix-review", "narrowing", "fix-review-again",
          "narrowing-again", "rerun")
STEPS = StepCoverage(PROCEDURES, ("verify",), only=JUDGED)
Replayed = replayed_case(STEPS)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


# a verify run up to its first fix review: a failed read, the round that sends it to a fix, and the fix and its range
FIXED = [("preflight", "clear", PREFLIGHT), ("checks", "failed", {}), ("round", "fix", round_of("fix")),
         ("fix", "done", fix_reply(START, FIRST)), ("ws-check", "read", fix_range(START, FIRST))]
RERUN_PASSED = ("rerun", "passed", {"verdict": "passed", "head": FIRST, "clean": True})


class FixReviewTest(Verification, Replayed):
    def two_fixes_found(self, review: dict) -> None:
        """A verify run whose first two fixes each had `review` for their review, and the round after the second."""
        self.failed_verification()
        self.read_round()
        self.fixed(FIRST, review)
        self.continued("round")
        self.read_round()
        self.fixed(SECOND, review)
        self.continued("round")

    def test_findings_on_both_fix_reviews_stop_verify_fix_review_after_exactly_two_fix_sessions(self):
        self.two_fixes_found(FOUND)

        third = self.read_round()

        self.assertEqual((third["verdict"], third["named"]),
                         ("review-spent", [{"finding": f"review: {FINDING['file']}", "restates": "round 2"}]))
        result = self.replay(*self.walked)
        self.assertEqual(result.action, Stop("verify-fix-review", "owner-decision", "checks"))
        self.assertEqual(self.history()[-2:], [("narrowing", "findings"), ("round", "review-spent")])
        self.assertEqual(self.halts(), [VERIFY_ROUND, VERIFY_ROUND])
        sessions = self.sessions(*self.walked)
        self.assertEqual([step for step, _ in sessions].count("fix"), 2)
        self.assertEqual([step for step, _ in sessions].count("fix-review"), 2)
        history = self.history()
        self.assertEqual(history.count(("checks", "failed")), 1)
        self.assertNotIn("rerun", {step for step, _ in history})

    def test_a_first_fix_review_finding_gets_a_second_fix_that_is_briefed_with_it_and_lands_when_the_next_review_passes(self):
        found = dict(FOUND, findings=[dict(FINDING, summary="the moved test dropped an assertion")])
        self.failed_verification()
        self.read_round()
        first = self.replay(*self.walked).action
        self.fixed(FIRST, found)
        self.continued("round")

        second_round = self.read_round()

        self.assertEqual(second_round["verdict"], "fix")
        self.assertEqual(self.halts(), [VERIFY_ROUND])
        second = self.replay(*self.walked).action
        self.assertEqual([(a.step, a.visit) for a in (first, second)], [("fix", 1), ("fix", 2)])
        self.assertIsInstance(second, StartSession)
        self.assertNotIn("the moved test dropped an assertion", prompt_of(first))
        self.assertIn("the moved test dropped an assertion", prompt_of(second))
        self.fixed(SECOND, PASSED_REVIEW, narrowing="rerun-failed-only", start=FIRST)
        self.report("rerun", "passed", document("passed", head=SECOND, results=[{"id": "lint", "status": "pass"}]))
        self.continued("round")

        landed = self.read_round()

        self.assertEqual(landed["verdict"], "passed")
        result = self.replay(*self.walked)
        self.assertEqual(result.action, Done())
        self.assertEqual(self.halts(), [VERIFY_ROUND, VERIFY_ROUND])
        history = self.history()
        self.assertIn(("narrowing", "rerun-failed-only"), history)
        self.assertEqual(history[history.index(("narrowing", "findings")):][:2], [("narrowing", "findings"), ("round", "fix")])
        self.assertEqual(history[-1], ("round", "passed"))

    def test_a_passing_verdict_with_an_important_finding_gets_a_second_fix_and_then_stops_verify_fix_review(self):
        self.two_fixes_found(dict(FOUND, verdict="pass"))

        third = self.read_round()

        self.assertEqual(third["verdict"], "review-spent")
        self.assertEqual(self.halts(), [VERIFY_ROUND, VERIFY_ROUND])
        result = self.replay(*self.walked)
        self.assertEqual(result.action, Stop("verify-fix-review", "owner-decision", "checks"))
        sessions = self.sessions(*self.walked)
        self.assertEqual([step for step, _ in sessions].count("fix"), 2)
        self.assertNotIn("rerun", {step for step, _ in self.history()})

    def test_a_finding_naming_no_file_and_no_input_is_discarded_and_the_review_runs_once_more(self):
        steps = [*FIXED, ("fix-review", "findings", UNUSABLE), ("fix-review-again", "pass", PASSED_REVIEW)]

        result = self.replay(*steps)

        self.assertEqual(edges_of(result)[-4:], [("fix-review", "findings"), ("narrowing", "unusable"),
                                                 ("fix-review-again", "pass"), ("narrowing-again", "rerun-failed-only")])
        self.assertEqual([step for step, _ in self.sessions(*steps)], ["fix", "fix-review", "fix-review-again"])
        self.assertEqual(result.action.step, "rerun")

    def test_a_second_unusable_review_stops_verify_fix_review(self):
        steps = [*FIXED, ("fix-review", "findings", UNUSABLE), ("fix-review-again", "findings", UNUSABLE)]

        result = self.replay(*steps)

        self.assertEqual(result.action, Stop("verify-fix-review", "owner-decision", "checks"))
        self.assertEqual(edges_of(result)[-2:], [("fix-review-again", "findings"), ("narrowing-again", "unusable")])
        sessions = [step for step, _ in self.sessions(*steps)]
        self.assertEqual((sessions.count("fix-review"), sessions.count("fix-review-again")), (1, 1))
        self.assertNotIn("rerun", {step for step, _ in edges_of(result)} | {result.action.name})

    def test_a_lost_second_review_stops_verify_fix_review_without_asking_again(self):
        steps = [*FIXED, ("fix-review", "findings", UNUSABLE), ("fix-review-again", "no-reply")]

        result = self.replay(*steps)

        self.assertEqual(result.action, Stop("verify-fix-review", "owner-decision", "checks"))
        self.assertEqual(edges_of(result)[-1], ("fix-review-again", "no-reply"))
        self.assertEqual([step for step, _ in self.sessions(*steps)].count("fix-review-again"), 1)

    def test_a_fix_review_with_only_minor_findings_goes_on(self):
        steps = [*FIXED, ("fix-review", "findings", dict(FOUND, findings=[MINOR]))]

        result = self.replay(*steps)

        self.assertEqual(edges_of(result)[-2:], [("fix-review", "findings"), ("narrowing", "rerun-failed-only")])
        self.assertEqual(result.action.step, "rerun")


if __name__ == "__main__":
    unittest.main()
