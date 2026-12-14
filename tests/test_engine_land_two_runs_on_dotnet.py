"""Stubbed engine runs of two deliveries of two fixture issues against one fake forge, one `main` and one land lock
(`tests/engine_two_runs.py`), with branch protection's up-to-date rule off (issue 1999), except the first case, whose forge has it on for both runs.

The first case: run 1 is refused the lock held by another pull request and stops `land-contended`; the lock is freed and
a second `deliver` takes it, finds `main` moved, which the up-to-date rule makes it sync for (`fresh` answers `forced`; an
overlap with no conflict does not, ADR-delivery-056), frees the lock with its place kept to sync, and
waits for its second checks unlocked (its second push is held in the bare origin's hook). Run 2 reaches the gate green
in that time, is refused the free lock, which run 1's return registration holds for it, and stops `land-contended`. Run 1
then takes the lock first and merges, and run 2 merges after it. The second case: two runs whose files share nothing, both green,
merge one after the other and neither visits the gate with the lock held. The module runs no coverage scope of its own
and takes its fixtures from its own `FIXTURES`.
"""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery import land_tally
from tests.engine_fixture import AdoptedFixtures
from tests.engine_land_moved_support import UNRELATED
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_stubbed_world import LOCKS
from tests.engine_two_runs import TwoRuns
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds two repositories and runs the engine and the fake forge as child processes

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ())
LOCK = LOCKS + "main"


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


class TwoRunsTest(TwoRuns):
    def test_a_landing_that_syncs_after_waiting_merges_before_a_second_run_that_reached_the_gate_while_it_synced(self):
        one, two = self.pair({"holds": (0,)}, forge_events=("steal-lock",), advance_main=1, main_change=UNRELATED,
                             strict=True, holds=(1,))

        arriving = self.delivering(two)  # run 2 waits at its push, before its gate, until run 1 has freed the lock to sync
        done = one.deliver()
        self.assertEqual((done.returncode, one.line(done)["end"]), (3, "land-contended"), done.stdout + done.stderr)
        one.forge.set_ref(LOCK, None)  # the pull request that held the lock has landed
        waiting = self.in_thread(self.delivered, one)
        self.wait_until(lambda: self.entered(one, "lock-sync"))  # run 1 frees the lock to sync, and holds its second push
        two.release_hold(0)  # run 2 reaches the gate green meanwhile, and asks for the lock
        self.stopped_at(two, arriving, "land-contended")
        self.assertEqual(one.lock_refs(), {})  # run 1 frees the lock around its sync and its second gate, and run 2 left it
        one.release_hold(1)
        self.joined(waiting)
        self.delivered(two, stops=("land-contended",))

        first, second = self.ledger(one), self.ledger(two)
        freed = next(at for step, outcome, at in first if (step, outcome) == ("sync-unlock", "released"))
        second_gate = next(at for step, outcome, at in first if (step, outcome) == ("gate", "green") and at > freed)
        taken = next(at for step, outcome, at in first if (step, outcome) == ("lock", "held") and at > second_gate)
        turned_away = next(at for step, outcome, at in second if (step, outcome) == ("lock", "contended"))
        gated = next(at for step, outcome, at in second if (step, outcome) == ("gate", "green"))
        # The ledger's times are whole seconds; the order of the events is the test's own (holds, releases and joins).
        self.assertLessEqual(gated, turned_away)
        self.assertLessEqual(freed, turned_away)
        self.assertLessEqual(turned_away, second_gate)  # run 2 asked for the lock while run 1's second checks were awaited
        self.assertFalse(land_tally.held([(step, outcome) for step, outcome, at in first if freed <= at <= second_gate]))
        self.assertLessEqual(second_gate, taken)
        self.assertNotIn(("lock", "held"), [(step, outcome) for step, outcome, at in second if at < taken])
        self.assertTrue(self.merged_before(one, two))
        place = self.stored(self.attempts(one)[-1], "sync-unlock")["lock"]["place"]
        self.assertEqual(place["since"], self.stored(self.attempts(one)[-1], "lock")["lock"]["since"])

    def test_two_disjoint_green_runs_merge_one_after_the_other_with_no_gate_visit_inside_either_lock_span(self):
        one, two = self.pair({"holds": (0,)}, holds=(0,))

        landing = self.in_thread(self.delivered, one, ("land-contended",))
        delivering = self.in_thread(self.delivered, two, ("land-contended",))
        self.wait_until(lambda: one.holding(0) and two.holding(0))  # both at their first push, before the gate
        one.release_hold(0)
        two.release_hold(0)
        self.joined(landing)
        self.joined(delivering)

        for run in (one, two):
            span = [step for step, _, _ in self.span(self.ledger(run))]
            self.assertFalse({"gate", "retake", "policy"} & set(span), span)
            self.assertNotIn("lock-sync", [step for step, _, _ in self.ledger(run)])
        spans = sorted((self.span(self.ledger(run)) for run in (one, two)), key=lambda span: span[0][2])
        self.assertLessEqual(spans[0][-1][2], spans[1][0][2])  # the second lock is taken after the first merge
        self.assertTrue(self.merged_before(one, two) or self.merged_before(two, one))


if __name__ == "__main__":
    unittest.main()
