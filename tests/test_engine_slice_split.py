"""A slice cut at its bound gets one more session; a slice cut twice ends the run at the named stop `split-slice`.

The case runs `engine deliver --plan outline` over the stubbed world (`tests/engine_stubbed_world.py`) with a stand-in
implementer that ends at its bound (`max-budget`) every time, and reads the run directories and the launcher's log.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from tests.engine_fixture import AdoptedFixtures
from tests.engine_outline_scenario import OutlineScenario
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_stubbed_world import IMPLEMENTED
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # the case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
ANSWER = "Split the oversized slice into two slices that each fit one session."
JUDGED = ("outline.build", "outline-build.preflight", "outline-build.lanes", "outline-build.build-slices",
          "outline-slice.slice", "outline-slice.build")
STEPS = StepCoverage(PROCEDURES, ("outline", "outline-build", "outline-slice"), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class SliceSplitTest(OutlineScenario):
    def test_a_slice_cut_twice_stops_at_split_slice_with_no_third_session(self):
        run = self.outlined({"build": {"reply": IMPLEMENTED["reply"], "result": "max-budget"}}, reads=True)

        self.finish(run, "split-slice", "owner-decision")

        slice_run = self.named(run, "outline-slice")[0]
        self.assertEqual(len(self.launched(run, "build")), 2)
        self.assertEqual(self.sessions(run, slice_run, "build"), 2)
        self.assertEqual([step for step, outcome in run.transitions(slice_run) if outcome == "out-of-bounds"],
                         ["build", "build"])

    def test_a_split_slice_stop_continued_with_an_answer_replans_and_approves_the_outline_before_it_builds_again(self):
        run = self.outlined({"build": {"reply": IMPLEMENTED["reply"], "result": "max-budget"}}, reads=True)
        self.finish(run, "split-slice", "owner-decision")
        file = Path(run.tmp) / "answer.txt"
        file.write_text(ANSWER, encoding="utf-8")

        done = run.deliver(plan="outline", answer=file)

        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        events = run.events(run.runs()[0])
        continued = next(i for i, e in enumerate(events) if e["event"] == "run_continued")
        entered = [e["step"] for e in events[continued + 1:] if e["event"] == "step_entered"]
        self.assertEqual(entered[:2], ["plan-preflight", "outline"], entered)
        self.assertLess(entered.index("outline-note"), entered.index("build"), entered)
        prompts = [launch["prompt"] for launch in run.launches() if launch["key"] == "outline"]
        self.assertEqual(len(prompts), 2)
        self.assertNotIn(ANSWER, prompts[0])
        self.assertIn(ANSWER, prompts[1])

if __name__ == "__main__":
    unittest.main()
