"""Scenario test of the one-builder trial switch on the outline route: `engine deliver --plan outline` on the fixture
project with a three-slice outline, once with `ENGINE_TRIAL_SWITCH=one-builder` and once with it unset, under the
stubbed launcher (`tests/engine_stubbed_world.py`). With the switch on one implementer session builds every slice
(`outline-together/build-all`) and the per-slice record holds all three; with it off three slice sessions build
(`outline-slice/build`), as before. Each arm is a whole delivery that ends done."""

from __future__ import annotations

import sys
import unittest
from unittest import mock

from agent_tools.delivery import engine_ledger, issue_setup, outline_record
from tests.engine_fixture import AdoptedFixtures
from tests.engine_outline_fixtures import OUTLINE, SLICE_ONE, SLICE_THREE, SLICE_TWO
from tests.engine_outline_scenario import OutlineScenario, building
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import SHA
from tests.engine_stubbed_world import IMPLEMENTED
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("outline-build.build-together", "outline-together.read", "outline-together.build-all")
STEPS = StepCoverage(PROCEDURES, ("outline-build", "outline-together"), only=JUDGED)

THREE_IN_ORDER = dict(OUTLINE, slices=[SLICE_ONE, dict(SLICE_TWO, depends=[1]), dict(SLICE_THREE, depends=[2])])


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], OutlineScenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], OutlineScenario)


def one_session_entry() -> dict:
    """The one implementer session's answer: one commit on the issue branch and one entry per slice."""
    acceptance = IMPLEMENTED["reply"]["acceptance"]
    entries = [{"n": n, "status": "done", "start_head": SHA, "commit": SHA, "notes": f"slice {n}",
                "acceptance": acceptance if n == 1 else [], "sensitive": False, "ineligible": False,
                "tests": ["checks/check_greet.py"], "holds": SHA} for n in (1, 2, 3)]
    return {"reply": {"status": "done", "notes": "Built the three slices.", "slices": entries},
            "commit": {"path": "fixture/together.txt", "text": "ALL THREE\n", "silent": True}}


class OneBuilderTest(OutlineScenario):
    def three_slice_run(self, switch: str | None):
        replies = {"outline": THREE_IN_ORDER, "build-all": one_session_entry(),
                   **{f"build#{k}": building(f"fixture/slice-{k}.txt", f"{k}\n") for k in (1, 2, 3)}}
        run = self.outlined(replies, reads=True)
        if switch:
            run.env["ENGINE_TRIAL_SWITCH"] = switch
        return run

    def test_three_slices_build_in_one_implementer_session_with_the_switch_on_and_three_with_it_off(self):
        on = self.three_slice_run("one-builder")

        self.finish(on, "done")

        self.assertEqual(len(self.launched(on, "build-all")), 1)
        self.assertEqual(self.launched(on, "build"), [])
        self.assertEqual((len(self.named(on, "outline-together")), self.named(on, "outline-slice")), (1, []))
        digest = issue_setup.plan_digest(outline_record.render(on.issue, THREE_IN_ORDER))
        root = on.runs()[0]
        with mock.patch.object(engine_ledger, "runs_root", return_value=root.parent):  # the run's own store
            self.assertEqual(sorted(outline_record.built(root, digest)), [1, 2, 3])

        off = self.three_slice_run(None)

        self.finish(off, "done")

        self.assertEqual(len(self.launched(off, "build")), 3)
        self.assertEqual(self.launched(off, "build-all"), [])
        self.assertEqual((len(self.named(off, "outline-slice")), self.named(off, "outline-together")), (3, []))


if __name__ == "__main__":
    unittest.main()
