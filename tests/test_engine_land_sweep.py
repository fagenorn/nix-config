"""Scenario tests for the land procedures' release sweep: every stop after the lock was taken leaves no land lock of the
delivery, each run as a whole stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`). The
module checks the coverage of the `land-attempt` steps it judges (`JUDGED`) from its own runs, and its runs take their
fixtures from its own `FIXTURES`."""

from __future__ import annotations

import json
import sys
import unittest

from agent_tools.delivery import land_tally
from tests.engine_fixture import AdoptedFixtures
from tests.engine_land_support import Landing
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import CONFLICTED, CONFLICTING_MAIN, FINDING, RESOLVED, SYNCED, Scenario, committing
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every run case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("renew", "prepare", "settled", "expect", "push", "pushed", "find-pull", "refresh", "create", "opened",
          "probe", "gate", "lock", "fresh", "head", "recheck", "merge-pr", "merged", "lock-wait", "relock", "retake",
          "merge-state", "policy", "resync", "lock-sync", "resolve-unlock", "resolve", "merge-of", "merge-review",
          "merge-fixes", "merge-fix", "merge-fixed")

STEPS = StepCoverage(PROCEDURES, ("land-attempt",), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class ReleaseSweepTest(Landing):
    def scenarios(self):
        findings = {"verdict": "findings", "findings": [FINDING]}
        untested = committing("fixture/fix.py", "FIX = 1\n", tests=[])
        return (
            ("sync-contention", {"advance_main": 3, "replies": {"lock-sync": SYNCED}}),
            ("merge", {"merge_behind": 3, "replies": {"resync": SYNCED}}),
            ("merge", {"merge_policy": 2}),
            ("land-contended", {"forge_events": ("drop-lock-at-head", "drop-lock-at-head")}),
            ("land-contended", {"forge_events": ("steal-lock-at-head",)}),
            ("sync-fix", {"advance_main": 1, "main_change": CONFLICTING_MAIN, "replies": {
                "lock-sync": CONFLICTED, "resolve": RESOLVED, "merge-review": findings,
                "merge-fix": untested}}))

    def test_every_stop_after_the_lock_was_taken_leaves_no_land_lock_of_this_delivery(self):
        for stop, scenario in self.scenarios():
            with self.subTest(stop=stop, scenario=sorted(scenario)):
                run = self.stubbed(**scenario)

                done = run.deliver()

                self.assertEqual(run.line(done)["end"], stop, done.stdout + done.stderr)
                self.assertEqual(run.transitions(self.land_run(run))[-1], ("release", stop))
                root = run.runs()[0]
                holder = json.loads((root / "run.json").read_text("utf-8"))["inputs"]["holder"]
                held = land_tally.held_shas(holder, run.world.home / ".agents/state/engine/runs")
                self.assertTrue(held)
                self.assertFalse(held & set(run.lock_refs().values()), run.lock_refs())


if __name__ == "__main__":
    unittest.main()
