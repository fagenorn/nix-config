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
from datetime import datetime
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
        self.assertIn(("gate", "green"), walk[walk.index(("lock-sync", "done")):])
        self.assertLess(walk.index(("lock-sync", "done")), walk.index(("merge-pr", "ok")))
        self.assertEqual(len(self.rollup_heads(run)), 2)

    def stamped(self, run: StubbedRun, attempt: Path, step: str, outcome: str) -> list[str]:
        """The `at` of every `result_stored` event of `step` in the run whose graded outcome is `outcome`."""
        events = run.events(attempt)
        graded = {(e["step"], e["visit"]): e["outcome"] for e in events if e["event"] == "outcome_graded"}
        return [e["at"] for e in events if e["event"] == "result_stored" and e["step"] == step
                and graded.get((step, e["visit"])) == outcome]

    def test_with_strict_on_an_unrelated_move_syncs_waits_and_records_the_forced_wait_with_its_minutes(self):
        run = self.stubbed(before_pull_request=True, advance_main=1, main_change=UNRELATED, rollups=[GREEN],
                           replies={"implement": implementing("fixture/greet.py", GREET), "lock-sync": SYNCED})

        self.finish(run, "done")

        attempt = self.attempt(run)
        walk = run.transitions(attempt)
        self.assertIn(("fresh", "forced"), walk)
        self.assertLess(walk.index(("fresh", "forced")), walk.index(("lock-sync", "done")))
        self.assertIn(("gate", "green"), walk[walk.index(("lock-sync", "done")):])
        self.assertEqual(len(self.rollup_heads(run)), 2)
        since = self.stamped(run, attempt, "fresh", "forced")[0]
        until = [at for at in self.stamped(run, attempt, "gate", "green") if at > since][0]
        minutes = round((datetime.fromisoformat(until) - datetime.fromisoformat(since)).total_seconds() / 60, 1)
        waited = self.stored(self.child(run, "land"), "waited")
        self.assertEqual(waited["verdict"], "forced")
        self.assertEqual(waited["waits"], [{"rule": "required_status_checks.strict", "minutes": minutes,
                                            "since": since, "until": until}])
        self.assertIn("required_status_checks.strict", waited["report"])


    def test_the_run_report_names_the_forced_wait_and_the_merge_queue(self):
        forced = self.stubbed(before_pull_request=True, advance_main=1, main_change=UNRELATED, rollups=[GREEN],
                              replies={"implement": implementing("fixture/greet.py", GREET), "lock-sync": SYNCED})
        free = self.moved(UNRELATED)

        line = self.finish(forced, "done")
        report = self.stored(self.child(forced, "land"), "waited")["report"]
        plain = self.finish(free, "done")

        self.assertIn(report, line["detail"])
        for part in ("required_status_checks.strict", "minutes", "merge queue"):
            self.assertIn(part, line["detail"])
        self.assertNotIn("merge queue", plain["detail"])
        self.assertEqual(plain["detail"], "The deliver procedure reached done after 1 step visit.")


if __name__ == "__main__":
    unittest.main()
