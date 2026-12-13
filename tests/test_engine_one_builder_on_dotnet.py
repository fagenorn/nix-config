"""Scenario test of the one-builder trial switch on the outline route: `engine deliver --plan outline` on the fixture
project with a three-slice outline, once with `ENGINE_TRIAL_SWITCH=one-builder` and once with it unset, under the
stubbed launcher (`tests/engine_stubbed_world.py`). With the switch on one implementer session builds every slice
(`outline-together/build-all`) and the per-slice record holds all three; with it off three slice sessions build
(`outline-slice/build`), as before. Each arm is a whole delivery that ends done."""

from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

from agent_tools.delivery import engine_ledger, engine_trials, issue_setup, outline_record
from tests.engine_fixture import AdoptedFixtures
from tests.engine_outline_fixtures import OUTLINE, SLICE_ONE, SLICE_THREE, SLICE_TWO
from tests.engine_outline_scenario import OutlineScenario, building
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_world import IMPLEMENTED
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("outline-build.build-together", "outline-together.read", "outline-together.build-all")
STEPS = StepCoverage(PROCEDURES, ("outline-build", "outline-together"), only=JUDGED)

SLICE_FILES = {1: "fixture/farewell.py", 2: "checks/check_farewell.py", 3: "fixture/slice-3.txt"}  # what the session commits

THREE_IN_ORDER = dict(OUTLINE, slices=[dict(SLICE_ONE, files=[SLICE_FILES[1]]),
                                       dict(SLICE_TWO, files=[SLICE_FILES[2]], depends=[1]),
                                       dict(SLICE_THREE, files=[SLICE_FILES[3]], depends=[2])])


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], OutlineScenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], OutlineScenario)


def one_session_entry() -> dict:
    """The one implementer session's answer: one commit of its own on the issue branch for each slice, and one entry
    per slice naming it; the second slice's commit adds the test the proof runs without the change."""
    acceptance = IMPLEMENTED["reply"]["acceptance"]
    entries = [{"n": n, "status": "done", "start_head": f"@start:{n}", "commit": f"@commit:{n}", "notes": f"slice {n}",
                "acceptance": acceptance if n == 1 else [], "sensitive": False, "ineligible": False,
                "tests": [SLICE_FILES[2]] if n == 2 else [], "holds": f"@commit:{n}"} for n in (1, 2, 3)]
    commits = [{"worktree": "cwd", "path": SLICE_FILES[n], "text": f"# SLICE {n}\n"} for n in (1, 2, 3)]
    return {"reply": {"status": "done", "notes": "Built the three slices.", "slices": entries}, "commits": commits}


class OneBuilderTest(OutlineScenario):
    def three_slice_run(self, switch: str | None, build_all: dict | None = None):
        replies = {"outline": THREE_IN_ORDER, **(build_all or {"build-all": one_session_entry()}),
                   **{f"build#{k}": building(f"fixture/slice-{k}.txt", f"{k}\n") for k in (1, 2, 3)}}
        run = self.outlined(replies, reads=True, **({"tests": "dependent"} if switch else {}))
        if switch:
            run.env[engine_trials.ENV] = switch
        return run

    def test_three_slices_build_in_one_implementer_session_with_the_switch_on_and_three_with_it_off(self):
        on = self.three_slice_run("one-builder")

        self.finish(on, "done")

        self.assertEqual(len(self.launched(on, "build-all")), 1)
        self.assertEqual(self.launched(on, "build"), [])
        (session,) = self.launched(on, "build-all")
        prompt = session["prompt"]
        for kind, texts in (("change", [x["change"] for x in THREE_IN_ORDER["slices"]]),
                            ("files", [SLICE_FILES[n] for n in (1, 2, 3)])):
            positions = [prompt.index(text) for text in texts]  # the first mention is in the slices assigned to the session
            self.assertEqual(positions, sorted(positions), f"the {kind} of the three slices are not assigned in outline order")
        (together,) = self.named(on, "outline-together")
        self.assertEqual(self.named(on, "outline-slice"), [])
        digest = issue_setup.plan_digest(outline_record.render(on.issue, THREE_IN_ORDER))
        root = on.runs()[0]
        with mock.patch.object(engine_ledger, "runs_root", return_value=root.parent):  # the run's own store
            stored = outline_record.built(root, digest)
        commits = [stored[n]["commit"] for n in (1, 2, 3)]
        self.assertEqual(len(set(commits)), 3)
        self.assertEqual([stored[n]["start_head"] for n in (2, 3)], commits[:2])
        for n in (1, 2, 3):  # each slice's own commit is the one that landed its file
            self.assertEqual(self.committed(on, SLICE_FILES[n]), [stored[n]["commit"]])
        proof = self.stored(self.child(on, "outline-build"), "prove")
        self.assertEqual((proof["verdict"], proof["measured"]), ("proved", True))
        self.assertEqual([row["name"] for row in proof["tests"]], [SLICE_FILES[2]])
        self.assertEqual(self.stored(together, "build-all")["status"], "done")

        off = self.three_slice_run(None)

        self.finish(off, "done")

        self.assertEqual(len(self.launched(off, "build")), 3)
        self.assertEqual(self.launched(off, "build-all"), [])
        self.assertEqual((len(self.named(off, "outline-slice")), self.named(off, "outline-together")), (3, []))

    def test_a_done_reply_that_names_no_slice_is_read_again_and_the_session_builds_them_on_its_second_visit(self):
        empty = {"reply": {"status": "done", "notes": "Nothing to build.", "slices": []}}
        run = self.three_slice_run("one-builder", {"build-all#1": empty, "build-all#2": one_session_entry()})

        self.finish(run, "done")

        self.assertEqual(len(self.launched(run, "build-all")), 2)
        digest = issue_setup.plan_digest(outline_record.render(run.issue, THREE_IN_ORDER))
        root = run.runs()[0]
        with mock.patch.object(engine_ledger, "runs_root", return_value=root.parent):
            self.assertEqual(sorted(outline_record.built(root, digest)), [1, 2, 3])


class HostSwitchTest(OutlineScenario):
    def setUp(self):
        patch = mock.patch.dict(os.environ, {engine_trials.ENV: "one-builder"})  # a host that has the trial on
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()

    def test_a_stubbed_run_takes_no_trial_switch_from_the_host_it_runs_on(self):
        self.assertNotIn(engine_trials.ENV, self.outlined().env)


if __name__ == "__main__":
    unittest.main()
