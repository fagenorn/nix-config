"""Scenario tests for the hand-back between the `land` and `look` procedures: a head land moved is looked at again, a
base move after an approval stops at `awaiting-look` with no lock held, four such moves still merge the last head and
a changes answer for the head land moved is fixed. Each run is a whole stubbed `engine deliver` on the fixture project
(`tests/engine_stubbed_world.py`) over a copy of the shipped procedures that sends a marked issue down the direct
lane. The module checks the coverage of the `look` steps it judges (`JUDGED`) from its own runs, and its runs take
their fixtures from its own `FIXTURES`."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from agent_tools.delivery import look_marker
from tests.engine_fixture import AdoptedFixtures
from tests.engine_look_support import ASKED, FIXING, LookRun
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import LOOK_BODY, SYNCED, Scenario
from tests.engine_stubbed_world import StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every run case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("renew", "looked", "prepare", "expect", "push", "pushed", "find-pull", "create", "opened", "gate",
          "required", "probe", "answer", "reread", "reasked", "reverify", "owner-fix", "owner-fixed", "owner-review")

STEPS = StepCoverage(PROCEDURES, ("look",), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class LookLandTest(LookRun):
    def moved_in_land(self, run: StubbedRun) -> tuple[Path, int, str, str]:
        """Approve h1, move the base, and run to the `awaiting-look` stop land hands back: the copy, the pull
        request, h1 and the new head h2."""
        procedures, pr, h1 = self.asked(run)
        run.post_comment(look_marker.approval_body(run.issue, pr, h1, "approved", "m4"))
        run.commit_to_main("fixture/elsewhere.txt", "x\n")
        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")
        return procedures, pr, h1, run.origin_tip(run.branch)

    def test_approving_the_head_that_moved_in_land_merges_it_at_the_first_continue(self):
        run = self.stubbed(body=LOOK_BODY, replies={"lock-sync": SYNCED})
        procedures, pr, h1, h2 = self.moved_in_land(run)
        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")
        run.post_comment(look_marker.approval_body(run.issue, pr, h2, "approved", "m5"))

        done = run.deliver(procedures)

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.pulls()[0]["state"], "MERGED")
        self.assertTrue(self.merged(run, h2))
        self.assertEqual(run.lock_refs(), {})

    def test_a_base_move_after_the_approval_hands_the_new_head_back_to_awaiting_look_with_no_lock_held(self):
        run = self.stubbed(body=LOOK_BODY, replies={"lock-sync": SYNCED})
        procedures, pr, h1 = self.asked(run)
        run.post_comment(look_marker.approval_body(run.issue, pr, h1, "approved", "m4"))
        run.commit_to_main("fixture/elsewhere.txt", "x\n")

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        land = self.child(run, "land", last=True)
        attempt = run.children(land)[-1]
        walk = run.transitions(attempt)
        for edge in (("fresh", "forced"), ("lock-sync", "done"), ("recheck", "look")):
            self.assertIn(edge, walk)
        self.assertIn(("release", "awaiting-look"), run.transitions(land))
        h2 = run.origin_tip(run.branch)
        self.assertNotEqual(h2, h1)
        self.assertEqual(run.pulls()[0]["state"], "OPEN")  # the fake forge's head of a pull is its branch's tip, h2
        self.assertFalse(self.merged(run, h2))
        self.assertEqual(run.lock_refs(), {})
        # the stop is the look run's, after it verified h2 and read its checks: land asked no one about h2
        root = run.transitions(run.runs()[0])
        self.assertEqual(root[-2:], [("landing", "awaiting-look"), ("looking", "awaiting-look")])
        newest = self.newest(run)
        walk = run.transitions(newest)
        at = 0
        for edge in (("looked", "first"), ("prepare", "unverified"), ("reverify", "done"), ("prepare", "ready"),
                     ("gate", "green"), ("required", "green"), ("answer", "needed")):
            self.assertIn(edge, walk[at:], f"{edge} not after position {at} of {walk}")
            at = walk.index(edge, at) + 1
        self.assertEqual(self.stored(newest, "answer")["head"], h2)
        launched = len(run.launches())

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        self.assertEqual(len(run.launches()), launched)
        self.assertEqual(run.transitions(self.newest(run)), ASKED)

    def test_a_changes_answer_for_the_head_that_moved_in_land_is_fixed_at_the_first_continue(self):
        run = self.stubbed(body=LOOK_BODY, replies={"lock-sync": SYNCED, **FIXING})
        procedures, pr, _, h2 = self.moved_in_land(run)
        self.changes(run, pr, h2)
        launched = len(run.launches())

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        after = [launch["key"] for launch in run.launches()[launched:]]
        self.assertEqual((after.count("owner-fix"), after.count("owner-review")), (1, 1))
        h3 = run.origin_tip(run.branch)
        self.assertNotEqual(h3, h2)
        newest = self.newest(run)
        self.assertEqual(run.transitions(newest)[:3], [("renew", "renewed"), ("looked", "open"), ("reread", "needed")])
        self.assertIn(("reasked", "changes"), run.transitions(newest))
        self.assertEqual(self.stored(newest, "answer")["head"], h3)
        self.assertEqual(run.pulls()[0]["state"], "OPEN")
        self.assertFalse(self.merged(run, h3))


if __name__ == "__main__":
    unittest.main()
