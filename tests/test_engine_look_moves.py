"""Scenario test for the bound of the `look` and `land` loop: four base moves after approvals each stop at `awaiting-look`
and the last head still merges. The run is a whole stubbed `engine deliver` on the fixture project
(`tests/engine_stubbed_world.py`) over a copy of the shipped procedures that sends a marked issue down the direct
lane. The module checks the coverage of the `look` steps it judges (`JUDGED`) from its own runs, and its runs take
their fixtures from its own `FIXTURES`."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery import look_marker
from tests.engine_fixture import AdoptedFixtures
from tests.engine_look_support import LookRun
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import LOOK_BODY, SYNCED, Scenario
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every run case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("renew", "looked", "prepare", "expect", "push", "pushed", "find-pull", "create", "opened", "gate",
          "required", "probe", "answer", "reread", "reverify", "presync", "merge-of")

STEPS = StepCoverage(PROCEDURES, ("look",), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class LookMovesTest(LookRun):
    def test_four_base_moves_after_approvals_each_stop_at_awaiting_look_and_the_last_head_still_merges(self):
        """The bound on the look and land loop is spent at the third move: its stop asks the owner at awaiting-look
        and a continue starts the look again, so a busy base never leaves the delivery at a stop that cannot merge."""
        run = self.stubbed(body=LOOK_BODY, replies={"lock-sync": SYNCED, "presync": SYNCED})
        procedures, pr, head = self.asked(run)
        for move in range(4):
            run.post_comment(look_marker.approval_body(run.issue, pr, head, "approved", f"m{10 + move}"))
            run.commit_to_main(f"fixture/elsewhere{move}.txt", f"{move}\n")
            self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")
            head = run.origin_tip(run.branch)
            self.assertEqual(run.pulls()[0]["state"], "OPEN")
        run.post_comment(look_marker.approval_body(run.issue, pr, head, "approved", "m20"))

        done = run.deliver(procedures)

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.pulls()[0]["state"], "MERGED")
        self.assertTrue(self.merged(run, head))


if __name__ == "__main__":
    unittest.main()
