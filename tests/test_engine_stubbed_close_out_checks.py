"""Scenario tests for the drafted checks of the close-out of the shipped `deliver` procedure: a check the hold refuses
posts nothing, each run as a whole stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`).
The module checks the coverage of the `close-out` steps it judges (`JUDGED`)."""

from __future__ import annotations

import json
import sys
import unittest

from tests.engine_close_out_support import CloseOut
from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_stubbed_world import EVIDENCE_BODY, EVIDENCE_CHECK, NOT_BEFORE, drafted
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


JUDGED = ("read", "hold-facts", "hold-look", "hold-draft", "hold-gate", "regrade", "graded", "hold-lint")
STEPS = StepCoverage(PROCEDURES, ("close-out",), only=JUDGED)


class CloseOutTest(CloseOut):
    def refused(self, replies: dict, verdict: str) -> tuple:
        run = self.stubbed(body=EVIDENCE_BODY, replies=replies)

        self.finish(run, "hold", "owner-decision")

        self.posted_nothing(run)
        child = self.child(run, "close-out")
        gate = self.stored(child, "hold-gate")
        self.assertEqual((gate["verdict"], gate["acs"]), (verdict, ["AC2"]))
        return run, child

    def test_a_drafted_owner_check_for_an_evidence_criterion_stops_hold_posting_nothing(self):
        ask = {"ac": "AC2", "kind": "human", "host": "any", "when": NOT_BEFORE,
               "run": {"ask": "Have you seen the greeting?"}, "reason": "senses"}

        run, child = self.refused({"hold-draft": drafted(ask)}, "human-checks")

        self.assertNotIn("regrade", [step for step, _ in run.transitions(child)])

    def test_a_drafted_command_outside_the_verification_ids_stops_hold_posting_nothing(self):
        self.refused({"hold-draft": drafted(dict(EVIDENCE_CHECK, run={"command": "deploy"}))},
                     "unattended")

    def test_a_criterion_left_without_a_drafted_check_stops_hold_posting_nothing(self):
        self.refused({"hold-draft": drafted()}, "missing-checks")

    def test_a_verify_block_failing_the_lint_stops_hold_posting_nothing(self):
        bad = dict(EVIDENCE_CHECK, when={"not_before": "not-a-time"})
        run = self.stubbed(body=EVIDENCE_BODY, replies={"hold-draft": drafted(bad)})

        self.finish(run, "hold", "owner-decision")

        self.posted_nothing(run)
        child = self.child(run, "close-out")
        walk = run.transitions(child)
        order = [walk.index(t) for t in (("hold-gate", "ready"), ("regrade", "met"), ("graded", "met"),
                                         ("hold-lint", "invalid"))]
        self.assertEqual(order, sorted(order))
        lint = self.stored(child, "hold-lint")
        self.assertEqual(lint["verdict"], "invalid")
        self.assertTrue([e for entry in lint["lints"] for e in entry["errors"]
                         if "checks[0].when.not_before" in json.dumps(e)], lint)
        self.assertFalse([t for t in walk if t[0] in ("split", "hold-post")])


if __name__ == "__main__":
    unittest.main()
