"""Stubbed engine runs of a landing whose `main` moved under the pull request, on the fixture project.

The branch changes `fixture/greet.py` before the pull request, so the verification records the
touched-tests selection with its rules. `main` then moves once, after the first check read. With
branch protection's up-to-date rule off (`strict=False`) and only an unrelated file moved, the landing's `main`
reading finds `main`'s latest required run red and holds it, with no lock taken, until a newer run is green (issue 1999);
the lock-time `fresh` reading then finds nothing shared and the landing merges on its first green checks; when `main` moves
`checks/check_greet.py`, the test the branch's change selects, it frees the lock to sync, and reads checks at a
second head with the lock free (issue 1999). The runs are counted by the fake forge's `rollup_heads` (kept when
`rollups` is given). The cases with the rule on are in tests/test_engine_land_forced_wait_on_dotnet.py and
tests/test_engine_land_forced_wait_report_on_dotnet.py, split off so that each module records at most 180 s (issue 2124).
The module runs no coverage scope of its own and takes its fixtures from its own `FIXTURES`.
"""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery import land_tally
from tests.engine_fixture import AdoptedFixtures
from tests.engine_land_moved_support import MAIN_GREEN, MAIN_RED, SELECTED_TEST, UNRELATED, MovedMain
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine and the fake forge as child processes

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ())


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


class MovedMainTest(MovedMain):
    def test_with_strict_off_a_green_landing_takes_no_lock_while_mains_latest_required_run_is_red_and_then_merges_without_a_sync_when_only_an_unrelated_file_moved(self):
        run = self.moved(UNRELATED, main_runs=[MAIN_RED, MAIN_GREEN])

        self.finish(run, "done")

        walk = run.transitions(self.attempt(run))
        red, green = walk.index(("main", "red")), walk.index(("main", "green"))  # red main, then a newer green run
        self.assertLess(red, green)
        self.assertNotIn("lock", [step for step, _ in walk[:green]])
        self.assertNotIn("merge-pr", [step for step, _ in walk[:green]])
        self.assertIn(("main-wait", "again"), walk[red:green])
        self.assertIn(("lock", "held"), walk[green:])
        self.assertIn(("fresh", "disjoint"), walk[green:])
        self.assertNotIn("lock-sync", [step for step, _ in walk])
        heads = self.rollup_heads(run)
        self.assertEqual(len(heads), 1)
        merged = [pull for pull in run.pulls() if pull["state"] == "MERGED"]
        self.assertEqual([pull["headRefOid"] for pull in merged], heads)

    def test_with_strict_off_main_moving_a_test_the_change_selects_syncs_and_reads_checks_at_a_second_head(self):
        run = self.moved(SELECTED_TEST)

        self.finish(run, "done")

        walk = run.transitions(self.attempt(run))
        self.assertIn(("fresh", "behind"), walk)
        self.assertIn(("lock-sync", "done"), walk)
        self.assertIn(("gate", "green"), walk[walk.index(("lock-sync", "done")):])
        self.assertLess(walk.index(("lock-sync", "done")), walk.index(("merge-pr", "ok")))
        freed = walk.index(("sync-unlock", "released"))
        second_gate = walk.index(("gate", "green"), walk.index(("lock-sync", "done")))
        self.assertLess(freed, walk.index(("lock-sync", "done")))
        self.assertFalse(land_tally.held(walk[freed:second_gate + 1]))  # the lock was free through the second gate
        self.assertEqual(len(self.rollup_heads(run)), 2)


if __name__ == "__main__":
    unittest.main()
