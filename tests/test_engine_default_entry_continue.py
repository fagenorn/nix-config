"""Scenario tests for the default entry of `engine deliver` that continue a stopped run with an owner answer and that send a
planned issue through the outline fix and the design revise and rereview. Each case runs the engine as a child process
against a built fixture project, a fake tracker and a stubbed launcher (`tests/engine_stubbed_world.py`) and reads the
transitions the run's ledger recorded. The cases of the entry's own routes are `tests/test_engine_default_entry.py`."""

from __future__ import annotations

import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_outline_fixtures import CARRIES_FINDINGS, DESIGN_PASS, OUTLINE, STATED, UNMAPPED, UNSTATED
from tests.engine_outline_scenario import OutlineScenario
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import CLEAN_REREVIEW, FINDING, Scenario, committing, lite_findings
from tests.engine_stubbed_world import IMPLEMENTED, StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("default.open-findings", "default.outline-fix", "default.fix-mapped", "default.fix-proven", "default.outline-revise",
          "default.revise-mapped", "default.revise-proven", "default.outline-reread", "default.design-rereview",
          "default.design-regraded", "default.outline-revised-note")
STEPS = StepCoverage(PROCEDURES, ("default",), only=JUDGED)

NEW = dict(FINDING, file="fixture/second.py:1", summary="new defect")
ROUNDS = {"lite-review": lite_findings(),
          "lite-fix": committing("fixture/second.py", "SECOND = 2\n"),
          "lite-fix.2": committing("fixture/third.py", "THIRD = 3\n"),
          "lite-rereview.1": {"verdict": "findings", "findings": [NEW]},
          "lite-rereview.2": {"verdict": "findings", "findings": [dict(NEW, restates="round-1:1")]}}


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class DefaultEntryTest(OutlineScenario):
    def answered(self, run: StubbedRun) -> None:
        """Stop `run` at `direct-review` on a restating re-review, continue it with an answer and read its end."""
        self.stopped(run, run.deliver(plan=None), "direct-review", "owner-decision")
        text = "Decline round-1:1: the contract requires the shell call."
        answer = run.tmp / "answer.txt"
        answer.write_text(text, encoding="utf-8")
        before = len(run.launches())
        # the continue starts a new child run, which runs its steps again: its sessions answer from these entries
        run.answer("implement#2", {"reply": IMPLEMENTED["reply"], "same_head": {}})
        run.answer("lite-fix#3", {"reply": {"status": "done", "notes": "n", "tests": [], "declines": []},
                                  "same_head": {}})
        run.answer("lite-rereview#3", CLEAN_REREVIEW)

        done = run.deliver(plan=None, answer=answer)

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        continued = [e for e in run.events(run.runs()[0]) if e["event"] == "run_continued"]
        self.assertEqual([e.get("answer") for e in continued], [text])
        fix = next(launch for launch in run.launches()[before:] if launch["key"] == "lite-fix")
        for word in (text, "round-1:1", NEW["summary"]):
            self.assertIn(word, fix["prompt"])

    def test_an_owner_answer_continues_a_small_issue_stopped_at_direct_review(self):
        self.answered(self.stubbed(replies=ROUNDS))

    def test_an_owner_answer_continues_a_planned_issue_stopped_at_direct_review(self):
        self.answered(self.outlined(ROUNDS, reads=True))

    def test_an_outline_the_engine_refuses_is_fixed_once_and_the_planned_issue_goes_on(self):
        run = self.outlined({"outline": UNMAPPED, "outline-fix": OUTLINE}, reads=True)

        done = run.deliver(plan=None)

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        edges = run.transitions(run.runs()[0])
        self.assertIn(("outline-mapped", "unmapped"), edges)
        self.assertIn(("fix-proven", "proven"), edges)

    def test_a_design_review_with_findings_sends_the_outline_to_its_revise_and_rereview(self):
        run = self.outlined({"outline": UNSTATED, "design-review": CARRIES_FINDINGS, "outline-revise": STATED,
                             "design-rereview": DESIGN_PASS})

        done = run.deliver(plan=None)

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        edges = run.transitions(run.runs()[0])
        self.assertIn(("design-review", "findings"), edges)
        self.assertIn(("outline-revised-note", "posted"), edges)


if __name__ == "__main__":
    unittest.main()
