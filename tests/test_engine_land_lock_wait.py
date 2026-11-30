"""Scenario test of the land procedures' wait on the lock another pull request holds, run as a whole stubbed
`engine deliver` on the fixture project (`tests/engine_stubbed_world.py`). The branches of a lock lost at the re-check
and of the retake are in-process step tests in `tests/test_land_attempt_lock_steps.py`. The module checks the coverage
of the `land-attempt` steps it judges (`JUDGED`) from its own run, and its run takes its fixtures from its own
`FIXTURES`."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery import land_tally
from tests.engine_fixture import AdoptedFixtures
from tests.engine_land_support import Landing
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # the run builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("renew", "prepare", "settled", "expect", "push", "pushed", "find-pull", "create", "opened", "probe", "gate",
          "lock", "lock-wait")

STEPS = StepCoverage(PROCEDURES, ("land-attempt",), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class LockTest(Landing):
    def test_a_lock_another_pull_request_holds_is_waited_for_within_the_budget_and_stops_land_contended(self):
        run = self.stubbed(forge_events=("steal-lock",))

        self.finish(run, "land-contended", "retry")

        waits = [outcome for step, outcome in self.walk(run) if step == "lock-wait"]
        self.assertEqual(waits[-1], "spent")
        self.assertIn("again", waits)
        answers = land_tally.lock_answers(self.attempt(run))
        self.assertIs(land_tally.lock_budget(answers), False)
        self.assertIs(land_tally.lock_budget(answers[:-1] + [answers[-1][:-1]]), True)
        self.assertEqual(run.lock_refs(), {"refs/agent-locks/land/main": run.stolen_sha})


if __name__ == "__main__":
    unittest.main()
