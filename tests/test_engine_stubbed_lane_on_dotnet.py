"""Lane-route cases of a stubbed `deliver` run: a lane path is planned, an unmarked issue never enters the look,
and a continue reattaches a detached worktree.

The cases live here to keep tests/test_engine_stubbed_run_on_dotnet.py under the size budget (rule B17). They judge no step
coverage of their own, so the module's coverage scope is empty and its runs take their fixtures from its own
`FIXTURES`.
"""

from __future__ import annotations

import json
import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_plan_fixtures import REFUSED_REPLIES
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import LOOK_BODY, Scenario
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ())


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


class LaneRouteTest(Scenario):
    def test_a_body_naming_a_lane_path_is_planned(self):
        run = self.stubbed(body="Fix `secrets/x.yaml`.\n\n## Acceptance criteria\n\n- [ ] c\n",
                           replies=REFUSED_REPLIES)

        self.stopped(run, run.deliver(), "plan-refused", "owner-decision")

        self.assertEqual(self.keys(run)[:2], ["applies", "plan"])

    def test_an_unmarked_issue_never_enters_look(self):
        run = self.stubbed()

        done = run.deliver()

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(("look-gate", "unmarked"), run.transitions(run.runs()[0]))
        self.assertEqual([c for c in run.children(run.runs()[0])
                          if json.loads((c / "run.json").read_text("utf-8"))["procedure"] == "look"], [])

    def test_three_dirty_stops_during_setup_are_never_a_repeated_stop_and_a_continue_needs_no_answer(self):
        run = self.stubbed(body=LOOK_BODY, replies=REFUSED_REPLIES)
        run.world.git(run.fixture.root, "worktree", "add", "--no-track", "-b", run.branch,
                      str(run.worktree_path), "origin/main")
        (run.worktree_path / "scratch.txt").write_text("keep\n", encoding="utf-8")

        lines = [self.stopped(run, run.deliver(), "dirty", "owner-decision") for _ in range(4)]

        self.assertEqual(["repeated" in line for line in lines], [False] * 4)
        self.assertNotIn("repeated", [key for e in run.events(run.runs()[0]) if e["event"] == "stop_reached" for key in e])

    def test_a_continued_run_reattaches_a_worktree_left_on_a_clean_detached_head_at_the_tip(self):
        run = self.stubbed(body=LOOK_BODY, replies=REFUSED_REPLIES)
        run.world.git(run.fixture.root, "worktree", "add", "--no-track", "-b", run.branch,
                      str(run.worktree_path), "origin/main")
        (run.worktree_path / "scratch.txt").write_text("keep\n", encoding="utf-8")
        self.stopped(run, run.deliver(), "dirty", "owner-decision")
        (run.worktree_path / "scratch.txt").unlink()
        run.world.git(run.worktree_path, "checkout", "--detach")
        self.assertEqual(self.branch_here(run, run.worktree_path), "")

        self.stopped(run, run.deliver(), "plan-refused", "owner-decision")

        self.assertEqual(self.branch_here(run, run.worktree_path), run.branch)
