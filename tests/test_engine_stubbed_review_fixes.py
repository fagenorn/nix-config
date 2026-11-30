"""Tests of the fixes of the review route of the shipped `deliver` procedure: the one fix of the findings of an
escalated, a full or a lite review.

The escalated review's fix is reference row 6 of the test pass (issue 2061): the one whole stubbed `engine deliver` on the
fixture project (`tests/engine_stubbed_world.py`) this module keeps, from the escalation to the landed fix. The full
review's fix, a re-review restating a fixed finding and an ineligible reply are replayed in this process:
`engine_core.replay` walks the shipped `direct` procedure over prepared `entered` and `outcome` events
(`tests/engine_route_walk.py`), the core grades each decide step with the real `GRADERS` itself, and the action it takes
next, with the transitions it took, is what each test reads; those steps are decided at step level in
`tests/test_engine_graders.py` and `tests/test_engine_direct_procedures.py`. The module checks the coverage of the `direct`
steps it judges (`JUDGED`) from the kept delivery's runs and those replays together."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from agent_tools.delivery import engine_core, engine_rounds
from agent_tools.delivery.engine_core import Stop
from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import (FINDING, FULL_CLEAN, LITE_CLEAN, PREFLIGHT, REREVIEW_CLEAN, SHA, DirectWalk,
                                     edges_of, fixed, reported)
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import CLEAN_REREVIEW, Scenario, committing, full_findings
from tests.engine_stubbed_world import CLEAN_LITE
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # the kept delivery builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], unittest.TestCase)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], unittest.TestCase)


JUDGED = ("preflight", "implement", "implemented", "lite-group", "lite-review", "lite-independent", "full-group",
          "full-review", "full-independent", "lite-tally", "escalated", "escalated-tally", "full-tally", "lite-fix",
          "escalated-fix", "full-fix", "lite-fixed", "escalated-fixed", "full-fixed", "lite-rereview",
          "escalated-rereview", "full-rereview", "lite-settled", "escalated-settled", "full-settled")
STEPS = StepCoverage(PROCEDURES, ("direct",), only=JUDGED)


class ReviewRouteTest(Scenario):
    def test_findings_of_the_escalated_review_are_fixed_once_and_land_after_a_clean_rereview(self):
        fix = committing("fixture/second.py", "SECOND = 2\n")
        run = self.stubbed(replies={"lite-review": dict(CLEAN_LITE, escalate=True), "escalated": full_findings(),
                                     "escalated-fix": fix, "escalated-rereview": CLEAN_REREVIEW})

        self.finish(run, "done")

        transitions = run.transitions(self.child(run, "direct"))
        for edge in (("escalated-tally", "findings"), ("escalated-fixed", "done"), ("escalated-settled", "clean")):
            self.assertIn(edge, transitions)
        keys = self.keys(run)
        self.assertEqual(keys.count("escalated-fix"), 1)
        self.assertLess(keys.index("escalated"), keys.index("escalated-fix"))
        self.assertLess(keys.index("escalated-fix"), keys.index("escalated-rereview"))
        landed = run.world.git(run.fixture.root, "--git-dir", run.bare, "show", "main:fixture/second.py")
        self.assertEqual(landed, "SECOND = 2\n")


class ReviewFixesTest(DirectWalk):
    def test_findings_of_the_full_review_of_a_sensitive_change_are_fixed_once_and_land_after_a_clean_rereview(self):
        built = self.built(sensitive=True)
        findings = dict(FULL_CLEAN, verdict="findings", findings=[FINDING])

        at_the_fix = self.direct(built, self.full_group(findings))
        at_the_rereview = self.direct(built, self.full_group(findings), reported("full-fix", "done", fixed()))
        replay = self.direct(built, self.full_group(findings), reported("full-fix", "done", fixed()),
                             reported("full-rereview", "pass", REREVIEW_CLEAN))

        self.assertEqual((type(at_the_fix.action), at_the_fix.action.step, at_the_fix.action.role),
                         (engine_core.StartSession, "full-fix", "implementer"))
        self.assertEqual((at_the_rereview.action.step, at_the_rereview.action.role), ("full-rereview", "reviewer-lite"))
        edges = edges_of(replay)
        for edge in (("implemented", "full"), ("full-tally", "findings"), ("full-fixed", "done"),
                     ("full-settled", "clean")):
            self.assertIn(edge, edges)
        self.assertNotIn("lite-group", {step for step, _ in edges})
        self.assertEqual([step for step, _ in edges].count("full-fix"), 1)
        self.assertEqual(replay.action, engine_core.Done())

    def test_a_re_review_restating_the_fixed_finding_stops_direct_review(self):
        findings = dict(LITE_CLEAN, verdict="findings", findings=[FINDING])
        restating = {"verdict": "findings", "findings": [dict(FINDING, restates="lite-review:1")]}

        replay = self.direct(self.built(), self.lite_group(findings), reported("lite-fix", "done", fixed()),
                             reported("lite-rereview", "findings", restating))

        self.assertEqual(replay.action, Stop("direct-review", "owner-decision", "implemented"))
        edges = edges_of(replay)
        self.assertEqual([step for step, _ in edges].count("lite-fix"), 1)
        self.assertEqual(edges[-1], ("lite-settled", "restated"))
        named = engine_rounds.stop_names(Path("."), [], replay.transitions[-1])
        self.assertEqual([(entry["finding"], entry["restates"]) for entry in named],
                         [("lite-rereview:1", "lite-review:1")])
        self.assertEqual(engine_rounds.named_sentence(named), " lite-rereview:1 restates lite-review:1.")

    def test_an_ineligible_reply_stops_with_no_review_started(self):
        refused = {"status": "blocked", "start_head": SHA, "commit": SHA, "notes": "n", "acceptance": [],
                   "sensitive": False, "ineligible": True, "tests": []}

        replay = self.direct(reported("preflight", "clear", PREFLIGHT), reported("implement", "blocked", refused))

        self.assertEqual(replay.action, Stop("ineligible", "owner-decision", "preflight"))
        steps = {step for step, _ in edges_of(replay)}
        self.assertEqual(steps, {"preflight", "implement", "implemented"})
        self.assertIn(("implemented", "ineligible"), edges_of(replay))


if __name__ == "__main__":
    unittest.main()
