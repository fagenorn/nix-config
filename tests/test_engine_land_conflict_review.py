"""Scenario tests for the land procedures' review of a conflict resolution and the wait on pending checks, each run as a
whole stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`). The module checks the coverage
of the `land-attempt` steps it judges (`JUDGED`) from its own runs, and its runs take their fixtures from its own
`FIXTURES`."""

from __future__ import annotations

import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_land_support import FINDINGS, PASS, Landing
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every run case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("renew", "prepare", "settled", "expect", "push", "pushed", "find-pull", "create", "opened", "probe", "gate",
          "lock", "fresh", "head", "recheck", "merge-pr", "merged", "resolve", "merge-of", "merge-review",
          "merge-fixes", "merge-fix", "merge-fixed", "merge-rereview", "pending")

STEPS = StepCoverage(PROCEDURES, ("land-attempt",), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


OTHER = [{"__typename": "CheckRun", "name": "Other", "status": "COMPLETED", "conclusion": "SUCCESS",
          "startedAt": "2026-11-06T10:00:00Z", "workflowName": "Other"}]


class ConflictTest(Landing):
    def test_a_sync_fix_that_declines_every_finding_and_commits_nothing_is_re_reviewed(self):
        declined = {"reply": {"status": "done", "notes": "declined the one finding", "tests": [], "declines": [
            {"finding": "merge-review:1", "reason": "farewell('') is refused before it reaches line 2"}]},
            "same_head": {}}
        run = self.probe_conflict(**{"merge-review": FINDINGS, "merge-fix": declined, "merge-rereview": PASS})

        self.finish(run, "done")

        self.assert_in_order(self.walk(run), ("merge-fixed", "unchanged"), ("merge-rereview", "pass"))
        self.assertEqual(self.count(run, "merge-fix"), 1)

    def test_a_resolution_that_does_not_merge_the_base_stops_sync(self):
        run = self.probe_conflict(resolve={"reply": {"status": "done", "notes": "n", "tests": []}})

        self.finish(run, "sync", "owner-decision")

        self.assertEqual(self.walk(run)[-2:], [("resolve", "done"), ("merge-of", "none")])
        self.assertEqual(self.count(run, "resolve"), 1)


class PendingTest(Landing):
    def test_three_pending_waits_stop_checks_pending(self):
        run = self.stubbed(rollup=[])

        self.finish(run, "checks-pending", "retry")

        walk = self.walk(run)
        self.assertEqual(walk.count(("gate", "pending")), 3)
        self.assertNotIn("lock", {step for step, _ in walk})

    def test_a_pull_request_closed_between_two_attempts_stops_at_land_and_opens_no_other(self):
        run = self.stubbed(rollup=[])
        self.finish(run, "checks-pending", "retry")
        run.close_pull(run.pulls()[0]["number"])

        self.finish(run, "land", "owner-decision")

        self.assertIn(("find-pull", "closed"), self.walk(run))
        self.assertEqual(len(run.pulls()), 1)

    def test_a_passed_poll_naming_no_passing_check_counts_as_pending(self):
        run = self.stubbed(rollup=OTHER)

        self.finish(run, "checks-pending", "retry")

        self.assertIn(("gate", "pending"), self.walk(run))


if __name__ == "__main__":
    unittest.main()
