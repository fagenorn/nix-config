"""Scenario tests for the `look` procedure's recovery from a branch behind its base: the sync outside any lock, the wait on
a pending read of a behind branch, a conflict and a changes answer after the base moved. Each run is a
whole stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`) over a copy of the shipped
procedures that sends a marked issue down the direct lane. The module checks the coverage of the `look` steps it
judges (`JUDGED`) from its own runs, and its runs take their fixtures from its own `FIXTURES`."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery.engine_core import Stop
from tests.engine_fixture import AdoptedFixtures
from tests.engine_look_support import FIRST_READ, FIXING, PASSING, PUSHED_AGAIN, LookRecovery, edges_of, replayed
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import (CONFLICTED, FINDING, RESOLVED, SYNCED, UPSTREAM_IMPLEMENTED, Scenario,
                                           committing)
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every run case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("renew", "looked", "prepare", "expect", "push", "pushed", "find-pull", "create", "opened", "gate",
          "required", "probe", "answer", "presync", "merge-of", "resolve", "merge-review", "merge-fixes", "merge-fix",
          "merge-fixed", "merge-rereview", "unsettled", "stalled", "pending", "reverify")

STEPS = StepCoverage(PROCEDURES, ("look",), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class LookSyncTest(LookRecovery):
    def test_a_branch_behind_in_the_look_is_synced_outside_any_lock_and_reverified(self):
        run, procedures = self.asked_run(advance_main=1, replies={"presync": SYNCED})

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        self.in_order(self.walk(run), ("probe", "behind"), ("presync", "done"), ("merge-of", "clean"),
                      ("prepare", "unverified"), ("reverify", "done"), ("probe", "clean"))
        self.assertNotIn("lock", {step for _, step in run.visited_steps()})
        self.assertEqual(run.lock_refs(), {})

    def test_a_pending_read_on_a_behind_branch_spends_a_wait_before_the_sync(self):
        run, procedures = self.asked_run(rollup=[], advance_main=1, replies={"presync": SYNCED})

        self.stopped(run, run.deliver(procedures), "checks-pending", "retry")

        look = self.newest(run)
        walk = self.walk(run)
        self.in_order(walk, ("gate", "pending"), ("stalled", "behind"), ("unsettled", "wait"), ("presync", "done"),
                      ("pending", "wait"))
        self.assertEqual((walk.count(("stalled", "clean")), walk.count(("gate", "pending"))), (2, 3))
        self.assertIn(("pending", "spent"), walk)
        self.assertEqual(len([e for e in run.events(look) if e["event"] == "wait_started"]), 3)
        self.assertEqual(self.count(run, "presync"), 1)

    def test_a_third_pending_read_of_a_behind_branch_spends_the_bound_and_stops_with_no_third_sync(self):
        """No delivery: `unsettled`'s `spent` is the verdict of the one `landing pending` command that
        `test_a_pending_read_on_a_behind_branch_spends_a_wait_before_the_sync` runs for its third wait, and the three
        waits it counts are that test's; the route from it, after two syncs, is the look procedure's."""
        behind = [("gate", "pending"), ("stalled", "behind")]
        synced = [("unsettled", "wait"), ("presync", "done"), ("merge-of", "clean")] + PUSHED_AGAIN

        result = replayed(*FIRST_READ, *behind, *synced, *behind, *synced, *behind, ("unsettled", "spent"))

        self.assertEqual(result.action, Stop("checks-pending", "retry", "renew"))
        edges = edges_of(result)
        self.assertEqual(edges.count(("gate", "pending")), 3)
        self.assertEqual(edges.count(("presync", "done")), 2)
        self.assertEqual(edges[-3:], [("gate", "pending"), ("stalled", "behind"), ("unsettled", "spent")])

    def test_a_conflict_in_the_look_is_resolved_reviewed_fixed_and_rereviewed(self):
        run, procedures = self.asked_run(replies={
            "implement": UPSTREAM_IMPLEMENTED, "presync": CONFLICTED, "resolve": RESOLVED,
            "merge-review": {"verdict": "findings", "findings": [FINDING]},
            "merge-fix": committing("fixture/fix.py", "FIXED = 1\n", tests=["checks/check_greet.py"]),
            "merge-rereview": PASSING})

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        self.in_order(self.walk(run), ("probe", "conflicted"), ("presync", "conflicted"), ("resolve", "done"),
                      ("merge-of", "review"), ("merge-review", "findings"), ("merge-fixes", "fix"),
                      ("merge-fixed", "committed"), ("merge-rereview", "pass"), ("reverify", "done"))

    def test_a_changes_answer_after_the_base_moved_is_fixed_before_any_sync(self):
        run, procedures = self.asked_run(replies={**FIXING, "presync": SYNCED})
        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")
        pr, h1 = run.pulls()[0]["number"], run.origin_tip(run.branch)
        run.commit_to_main("fixture/elsewhere.txt", "x\n")
        self.changes(run, pr, h1, words="greet in French too")
        launched = len(run.launches())

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        after = run.launches()[launched:]
        self.assertEqual(after[0]["key"], "owner-fix")
        self.assertIn("greet in French too", after[0]["prompt"])
        self.in_order(self.walk(run), ("reread", "needed"), ("owner-fix", "done"), ("probe", "behind"),
                      ("presync", "done"))
        self.assertEqual([launch["key"] for launch in after].count("presync"), 1)
        self.assertLess([launch["key"] for launch in after].index("owner-fix"),
                        [launch["key"] for launch in after].index("presync"))
        self.assertNotEqual(run.origin_tip(run.branch), h1)
        self.assertEqual(self.stored(self.newest(run), "answer")["head"], run.origin_tip(run.branch))
        self.assertEqual(len(run.pulls()), 1)


if __name__ == "__main__":
    unittest.main()
