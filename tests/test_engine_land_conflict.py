"""Scenario tests for the land procedures' conflict resolution outside the lock and the wait on pending checks, each run
as a whole stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`). The module checks the
coverage of the `land-attempt` steps it judges (`JUDGED`) from its own runs, and its runs take their fixtures from its
own `FIXTURES`."""

from __future__ import annotations

import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_land_support import FINDINGS, PASS, Landing
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import CONFLICTED, CONFLICTING_MAIN, RESOLVED, RESOLVED_TEXT, Scenario, committing
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every run case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("renew", "prepare", "settled", "expect", "push", "pushed", "find-pull", "create", "opened", "probe", "gate",
          "lock", "fresh", "head", "recheck", "merge-pr", "merged", "lock-sync", "resolve-unlock", "resolve",
          "merge-of", "merge-review", "merge-fixes", "merge-fix", "merge-fixed", "merge-rereview")

STEPS = StepCoverage(PROCEDURES, ("land-attempt",), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class ConflictTest(Landing):
    def test_a_conflict_the_probe_finds_is_resolved_before_the_lock_reviewed_relocked_and_merged(self):
        run = self.probe_conflict()

        self.finish(run, "done")

        walk = self.walk(run)
        self.assertIn(("probe", "conflicted"), walk)
        self.assertLess(walk.index(("probe", "conflicted")), min(
            i for i, (step, _) in enumerate(walk) if step == "lock"))
        for edge in (("resolve", "done"), ("merge-of", "review"), ("merge-review", "pass")):
            self.assertIn(edge, walk)
        self.assertEqual(self.count(run, "lock-sync"), 0)
        self.assertEqual(self.main_file(run, "fixture/farewell.py"), RESOLVED_TEXT)

    def test_a_conflict_at_the_lock_is_aborted_released_resolved_outside_it_and_relocked(self):
        run = self.stubbed(advance_main=1, main_change=CONFLICTING_MAIN, replies={
            "lock-sync": CONFLICTED, "resolve": RESOLVED, "merge-review": PASS})

        self.finish(run, "done")

        self.assert_in_order(self.walk(run), ("lock", "held"), ("lock-sync", "conflicted"),
                             ("resolve-unlock", "released"), ("resolve", "done"), ("lock", "held"))
        self.assertEqual(run.lock_refs(), {})

    def test_a_second_review_finding_stops_sync_review_after_the_one_fix(self):
        run = self.probe_conflict(**{
            "merge-review": FINDINGS, "merge-rereview": FINDINGS,
            "merge-fix": committing("fixture/fix.py", "FIX = 1\n", tests=["checks/check_greet.py"])})

        self.finish(run, "sync-review", "owner-decision")

        self.assertEqual(self.count(run, "merge-fix"), 1)
        self.assertEqual(run.lock_refs(), {})

    def test_a_sync_fix_that_records_no_test_stops_sync_fix_and_keeps_its_commit_unpushed(self):
        run = self.probe_conflict(**{
            "merge-review": FINDINGS, "merge-fix": committing("fixture/fix.py", "FIX = 1\n", tests=[])})

        self.finish(run, "sync-fix", "owner-decision")

        self.assertIn(("merge-fixed", "untested"), self.walk(run))
        self.assertEqual(self.count(run, "merge-fix"), 1)
        head = run.world.git(run.worktree_path, "rev-parse", "HEAD").strip()
        self.assertNotEqual(run.origin_tip(run.branch), head)
        self.assertEqual(run.world.git(run.worktree_path, "show", "--name-only", "--format=", head).strip(),
                         "fixture/fix.py")


if __name__ == "__main__":
    unittest.main()
