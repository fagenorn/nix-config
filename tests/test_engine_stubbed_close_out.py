"""Scenario tests for the close-out of the shipped `deliver` procedure: the hold comment and the code criteria, each run
as a whole stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`). The module checks the
coverage of the `close-out` steps it judges (`JUDGED`); the continues are `tests/test_engine_stubbed_close_out_continue.py`."""

from __future__ import annotations

import sys
import unittest

from agent_tools.verification import verify_block
from tests.engine_close_out_support import CloseOut
from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario, held_label, hold_comments
from tests.engine_stubbed_world import EVIDENCE_BODY, EVIDENCE_CHECK
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


JUDGED = ("read", "measures", "measure-read", "measured", "hold-facts", "hold-look", "hold-draft", "hold-gate", "regrade", "graded", "hold-lint", "split",
          "hold-post", "hold-label", "once-run", "remove", "forward", "delete", "gone", "release", "close")
STEPS = StepCoverage(PROCEDURES, ("close-out",), only=JUDGED)

MEASURED_BODY = ("Add a greet() function.\n\n## Acceptance criteria\n\n"
                 "- [ ] [code] greet() returns the greeting\n"
                 "- [ ] [code] the greeting is faster, measured: post the before and after numbers\n")
NO_RESULT = {"verdict": "cited", "citations": [{"id": "AC2", "url": ""}]}

HOLD_STEPS = {"hold-facts", "hold-look", "hold-draft", "hold-gate", "regrade", "graded", "hold-lint",
              "split", "hold-post", "hold-label", "once-run", "close"}


class CloseOutTest(CloseOut):
    def test_an_issue_with_one_evidence_criterion_ends_done_open_labelled_with_one_hold_comment(self):
        run = self.stubbed(body=EVIDENCE_BODY)

        self.finish(run, "done")

        pulls = run.pulls()
        self.assertEqual(pulls[0]["state"], "MERGED")
        self.assertTrue(pulls[0]["body"].startswith("Refs #41."), pulls[0]["body"])
        merge = pulls[0]["mergeCommit"]["oid"]
        self.assertEqual(run.forge.issue()["state"], "open")
        self.assertTrue(held_label(run))
        comments = hold_comments(run)
        self.assertEqual(len(comments), 1)
        block = {"v": 1, "merge": merge, "checks": [EVIDENCE_CHECK]}
        self.assertEqual(verify_block.parse_block(comments[0]["body"]), (block, []))
        self.assertEqual(run.forge.issue()["created"], [])
        child = self.child(run, "close-out")
        self.assertEqual([t for t in run.transitions(child) if t[0] in HOLD_STEPS],
                         [("hold-facts", "open"), ("hold-look", "clear"), ("hold-draft", "drafted"),
                          ("hold-gate", "ready"), ("regrade", "met"), ("graded", "met"), ("hold-lint", "valid"),
                          ("split", "none"), ("hold-post", "posted"), ("hold-label", "labelled"),
                          ("once-run", "ran"), ("close", "open-criteria")])
        self.assertEqual(self.stored(child, "hold-post")["block"], block)
        self.assertEqual(self.stored(child, "once-run")["runs"], [{"issue": 41, "exit": 0}])
        self.assertEqual(run.transitions(run.runs()[0])[-1], ("closing", "done"))
        self.assertEqual(run.claims(), [])
        self.assertFalse(run.worktree_path.exists())

    def test_an_unmet_code_criterion_stops_code_unmet_and_posts_nothing(self):
        unmet = {"verdict": "unmet", "code_unmet": ["AC1"],
                 "acceptance": [{"id": "AC1", "met": False, "evidence": "no test shows it"}]}
        run = self.stubbed(body=EVIDENCE_BODY, replies={"regrade": unmet})

        self.finish(run, "code-unmet", "owner-decision")

        self.posted_nothing(run)
        child = self.child(run, "close-out")
        walk = run.transitions(child)
        self.assertLess(walk.index(("hold-gate", "ready")), walk.index(("regrade", "unmet")))
        self.assertFalse([t for t in walk if t[0] in ("hold-lint", "split", "hold-post")])
        self.assertEqual(run.transitions(run.runs()[0])[-1], ("closing", "code-unmet"))

    def test_a_met_verdict_naming_an_unmet_code_criterion_stops_code_unmet_and_posts_nothing(self):
        contradictory = {"verdict": "met", "code_unmet": ["AC1"],
                         "acceptance": [{"id": "AC1", "met": False, "evidence": "no test shows it"}]}
        run = self.stubbed(body=EVIDENCE_BODY, replies={"regrade": contradictory})

        self.finish(run, "code-unmet", "owner-decision")

        self.posted_nothing(run)
        walk = run.transitions(self.child(run, "close-out"))
        self.assertIn(("regrade", "met"), walk)
        self.assertIn(("graded", "unmet"), walk)
        self.assertFalse([t for t in walk if t[0] in ("hold-lint", "split", "hold-post")])
        self.assertEqual(run.transitions(run.runs()[0])[-1], ("closing", "code-unmet"))

    def test_a_criterion_measured_by_a_posted_result_with_none_posted_stops_before_closing_and_names_it(self):
        run = self.stubbed(body=MEASURED_BODY, replies={"measure-read": NO_RESULT})

        line = self.finish(run, "close-out", "owner-decision")

        self.posted_nothing(run)
        self.assertTrue(run.pulls()[0]["body"].startswith("Refs #41."), run.pulls()[0]["body"])
        child = self.child(run, "close-out")
        walk = run.transitions(child)
        self.assertEqual(walk[-3:], [("measures", "some"), ("measure-read", "cited"), ("measured", "missing")])
        self.assertFalse([t for t in walk if t[0] in ("remove", "close", "hold-facts")])
        self.assertIn("AC2", line["detail"])
        self.assertIn("post the before and after numbers", line["detail"])
        self.assertEqual(self.stored(child, "measured")["named"], [
            {"finding": "AC2", "restates": "no posted result: post the before and after numbers"}])
        self.assertEqual(run.forge.issue()["state"], "open")


if __name__ == "__main__":
    unittest.main()
