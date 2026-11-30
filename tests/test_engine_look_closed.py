"""Scenario tests for the stops of the `look` procedure the owner's fix, the marker and the pull request cause: a pass
verdict that carries an important finding, a marker removed while waiting, a fix of two commits and a pull request
closed after a green read or while waiting. Each run is a whole stubbed `engine deliver` on the fixture project
(`tests/engine_stubbed_world.py`) over a copy of the shipped procedures that sends a marked issue down the direct
lane. The module checks the coverage of the `look` steps it judges (`JUDGED`) from its own runs, and its runs take
their fixtures from its own `FIXTURES`."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery import look_marker
from agent_tools.delivery.engine_core import Stop
from tests.engine_fixture import AdoptedFixtures
from tests.engine_look_support import FIXED, PASSING, REREAD, LookRun, edges_of, replayed
from tests.engine_procedure_copies import PROCEDURES, marked_on_the_direct_lane
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import FINDING, LOOK_BODY, Scenario, committing
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every run case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("renew", "looked", "prepare", "expect", "push", "pushed", "find-pull", "create", "opened", "gate",
          "required", "probe", "answer", "reread", "reasked", "owner-fix", "owner-fixed", "owner-review",
          "owner-graded")

STEPS = StepCoverage(PROCEDURES, ("look",), only=JUDGED)

UNMARKED = LOOK_BODY.replace(LOOK_BODY.splitlines(keepends=True)[-1], "- [ ] [code] greet() exists — measured: a test\n")


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class LookClosedTest(LookRun):
    def test_a_pass_verdict_with_an_important_finding_stops_look_fix_review(self):
        run = self.stubbed(body=LOOK_BODY, replies={"owner-fix": FIXED,
                                                    "owner-review": {"verdict": "pass", "findings": [FINDING]}})
        procedures, pr, h1 = self.asked(run)
        self.changes(run, pr, h1)

        self.stopped(run, run.deliver(procedures), "look-fix-review", "owner-decision")

        transitions = run.transitions(self.newest(run))
        self.assertIn(("owner-review", "pass"), transitions)
        self.assertIn(("owner-graded", "findings"), transitions)
        self.assertEqual(run.origin_tip(run.branch), h1)

    def test_a_reread_that_finds_the_marker_removed_stops_at_look_before_any_landing(self):
        """No delivery: the decide step is the look procedure's route from `reread`'s `unmarked` verdict, which
        `look_approval.read_status` gives for a body `read_look` reads as unmarked; the stop `look` is mapped to its
        deliver stop by `test_engine_look_shape`, so a delivery that takes it merges nothing."""
        self.assertIs(look_marker.read_look(UNMARKED).marked, False)

        result = replayed(*REREAD, ("reread", "unmarked", {"verdict": "unmarked", "answer": None, "words": None}))

        self.assertEqual(result.action, Stop("look", "owner-decision", "renew"))
        self.assertEqual(edges_of(result), [("renew", "renewed"), ("looked", "open"), ("reread", "unmarked")])

    def test_an_owner_fix_of_two_commits_stops_at_look_fix_and_publishes_nothing(self):
        twice = {**FIXED, "commit_again": {"path": "fixture/greet_de.py", "text": "GREETING = 'Hallo'\n"}}
        run = self.stubbed(body=LOOK_BODY, replies={"owner-fix": twice, "owner-review": PASSING})
        procedures, pr, h1 = self.asked(run)
        self.changes(run, pr, h1)

        self.stopped(run, run.deliver(procedures), "look-fix", "owner-decision")

        self.assertIn(("owner-fixed", "not-done"), run.transitions(self.newest(run)))
        self.assertNotIn("owner-review", self.keys(run))
        self.assertEqual(run.origin_tip(run.branch), h1)

    def test_a_pull_request_closed_after_a_green_rollup_stops_at_look_approve_and_asks_no_one(self):
        run = self.stubbed(body=LOOK_BODY, forge_events=("close-pull",))
        procedures = marked_on_the_direct_lane(run.tmp)

        self.stopped(run, run.deliver(procedures), "look-approve", "owner-decision")

        look = self.child(run, "look")
        transitions = run.transitions(look)
        self.assertIn(("gate", "green"), transitions)
        self.assertIn(("required", "closed"), transitions)
        self.assertNotIn("answer", self.entered(run, look))
        self.assertEqual(len(run.pulls()), 1)

    def test_a_pull_request_closed_while_waiting_stops_at_look_approve_and_opens_no_other(self):
        run = self.stubbed(body=LOOK_BODY)
        procedures, pr, _ = self.asked(run)
        run.close_pull(pr)

        self.stopped(run, run.deliver(procedures), "look-approve", "owner-decision")

        look = self.newest(run)
        self.assertIn(("looked", "closed"), run.transitions(look))
        self.assertEqual(len(run.pulls()), 1)
        self.assertNotIn("create", self.entered(run, look))


if __name__ == "__main__":
    unittest.main()
