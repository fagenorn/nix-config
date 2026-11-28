"""Stubbed engine runs of a landing whose `main` moved under the pull request, on the fixture project.

The branch changes `fixture/greet.py` before the pull request, so the verification records the
touched-tests selection with its rules. `main` then moves once, after the first check read. With
branch protection's up-to-date rule off (`strict=False`) and only an unrelated file moved, the lock-time
`fresh` reading finds nothing shared and the landing merges on the first green checks; when `main` moves
`checks/check_greet.py`, the test the branch's change selects, it syncs and reads checks at a second
head. The runs are counted by the fake forge's `rollup_heads` (kept when `rollups` is given). The module
runs no coverage scope of its own and takes its fixtures from its own `FIXTURES`.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_world import GREEN, StubbedRun
from tests.engine_verify_fixtures import implementing
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_stubbed_run import SYNCED, Scenario

TIER = "integration"  # every case builds a repository and runs the engine and the fake forge as child processes

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ())

GREET = 'def greet(name: str) -> str:\n    return "Hello, " + name + "."\n'
UNRELATED = {"path": "notes.txt", "text": "main moved\n"}
SELECTED_TEST = {"path": "checks/check_greet.py", "text": "import unittest\n\n\nclass Moved(unittest.TestCase):\n    pass\n"}


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


class MovedMainTest(Scenario):
    def moved(self, main_change: dict, **members) -> StubbedRun:
        return self.stubbed(before_pull_request=True, advance_main=1, main_change=main_change, strict=False,
                            rollups=[GREEN],
                            replies={"implement": implementing("fixture/greet.py", GREET),
                                     "lock-sync": SYNCED}, **members)

    def attempt(self, run: StubbedRun) -> Path:
        land = self.child(run, "land")
        return [child for child in run.children(land)
                if json.loads((child / "run.json").read_text("utf-8"))["procedure"] == "land-attempt"][-1]

    def rollup_heads(self, run: StubbedRun) -> list[str]:
        return json.loads(run.pulls_state.read_text("utf-8"))["rollup_heads"]

    def test_with_strict_off_main_moving_only_an_unrelated_file_merges_on_the_first_green_checks(self):
        run = self.moved(UNRELATED)

        self.finish(run, "done")

        walk = run.transitions(self.attempt(run))
        self.assertIn(("fresh", "disjoint"), walk)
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
        self.assertEqual(len(self.rollup_heads(run)), 2)


if __name__ == "__main__":
    unittest.main()
