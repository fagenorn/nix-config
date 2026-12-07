"""Scenario tests of the parallel build of the outline route: slices that share no file and name no dependency build in
lanes, one child run per lane, side by side, each lane in a worktree of its own; the lanes merge back into the issue
branch one slice at a time, in slice order, before the review. Each case is a whole stubbed `engine deliver --plan
outline` child process against a built fixture project, a fake tracker and a stubbed launcher
(`tests/engine_stubbed_world.py`); a stubbed implementer commits in the worktree its own session runs in."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

from agent_tools.delivery import engine_resume, issue_setup, outline_record
from tests.engine_fixture import AdoptedFixtures
from tests.engine_outline_fixtures import (NAMING_A_DEPENDENCY, SHARING_A_FILE, TWO_LANES, TWO_SLICES, lane_building)
from tests.engine_stubbed_world import IMPLEMENTED
from tests.engine_outline_scenario import OutlineScenario
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import CLEAN_REREVIEW, committing, lite_findings
from tests.engine_stubbed_world import StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("outline-build.lanes", "outline-build.build-lanes", "outline-build.merge", "outline-lane.outline-lane",
          "outline-lane.build-slices")
STEPS = StepCoverage(PROCEDURES, ("outline-build", "outline-lane"), only=JUDGED)

FOREVER = 600  # a slice session the cut leaves open: nothing waits for it to end
SESSION_SECONDS = 3  # long enough that two sessions started side by side are both open at the one second the events record


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], OutlineScenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], OutlineScenario)


class OutlineParallelTest(OutlineScenario):
    def lane_path(self, run: StubbedRun, outline: dict, k: int) -> str:
        """Where lane `k` of `outline` is built: a sibling of the issue worktree, named by the approved digest."""
        return os.path.realpath(f"{run.worktree_path}{self.lane_suffix(run, outline, k)}")

    def lane_suffix(self, run: StubbedRun, outline: dict, k: int) -> str:
        digest = issue_setup.plan_digest(outline_record.render(run.issue, outline))
        return f"-lane-{digest[:8]}-{k}"

    def built(self, run: StubbedRun) -> dict:
        """The `implement` result of the one outline build: the head the review is given."""
        return self.stored(self.named(run, "outline-build")[0], "implement")

    def repo_git(self, run: StubbedRun, *words: str) -> str:
        return run.world.git(run.fixture.root, *words).strip()

    def test_two_independent_slices_build_in_parallel_child_runs_and_the_review_sees_both(self):
        run = self.in_lanes(TWO_SLICES, "fixture/one.txt", "fixture/two.txt", sleep=SESSION_SECONDS)

        self.finish(run, "done")

        build = self.named(run, "outline-build")[0]
        lanes, slices = self.named(run, "outline-lane"), self.named(run, "outline-slice")
        self.assertEqual((len(lanes), len(slices)), (2, 2))
        self.assertEqual({run._parent(lane) for lane in lanes}, {build.name})
        self.assertEqual(sorted(run._parent(item) for item in slices), sorted(lane.name for lane in lanes))
        launches = self.launched(run, "build")
        self.assertEqual(sorted(os.path.realpath(launch["cwd"]) for launch in launches),
                         [self.lane_path(run, TWO_SLICES, 1), self.lane_path(run, TWO_SLICES, 2)])
        starts = [next(e["at"] for e in run.events(item) if e["event"] == "session_starting") for item in slices]
        answers = [next(e["at"] for e in run.events(item) if e["event"] == "session_answered") for item in slices]
        self.assertLess(max(starts), min(answers))  # both sessions were open at once
        built = self.built(run)
        self.assertEqual(set(self.repo_git(run, "diff", "--name-only", built["start_head"], built["commit"]).split()),
                         {"fixture/one.txt", "fixture/two.txt"})
        for item in slices:
            held = self.stored(item, "build")["holds"]
            self.repo_git(run, "merge-base", "--is-ancestor", held, built["commit"])
        self.assertNotIn("-lane-", self.repo_git(run, "worktree", "list", "--porcelain"))
        self.assertEqual(self.repo_git(run, "branch", "--list", "*-lane-*"), "")

    def test_slices_sharing_a_file_or_declaring_a_dependency_build_in_order_in_one_lane(self):
        for name, outline in (("shared file", SHARING_A_FILE), ("depends", NAMING_A_DEPENDENCY)):
            with self.subTest(name):
                run = self.in_lanes(outline, "fixture/one.txt", "fixture/two.txt")

                self.finish(run, "done")

                build = self.named(run, "outline-build")[0]
                self.assertEqual(self.named(run, "outline-lane"), [])
                self.assertEqual(len(self.named(run, "outline-slice")), 2)
                self.assertIn(("lanes", "one"), run.transitions(build))
                first, second = self.launched(run, "build")
                self.assertEqual({os.path.realpath(launch["cwd"]) for launch in (first, second)},
                                 {os.path.realpath(run.worktree_path)})
                self.assertNotIn("diff --git a/fixture/one.txt", first["prompt"])
                self.assertIn("diff --git a/fixture/one.txt", second["prompt"])

    def test_lanes_merge_back_one_slice_at_a_time_in_slice_order(self):
        run = self.in_lanes(TWO_LANES, "fixture/one.txt", "fixture/two.txt", "fixture/three.txt")

        self.finish(run, "done")

        self.assertEqual(len(self.named(run, "outline-lane")), 2)
        built = self.built(run)
        merges = self.repo_git(run, "log", "--first-parent", "--merges", "--reverse", "--format=%s", built["commit"])
        self.assertEqual(merges.splitlines(), [f"Merge slice {k} of issue {run.issue}" for k in (1, 2, 3)])
        identities = self.repo_git(run, "log", "--first-parent", "--merges", "--reverse", "--format=%an|%cn", built["commit"])
        self.assertEqual(identities.splitlines(), ["engine|engine"] * 3)

    def test_a_merge_conflict_between_slices_stops_at_slice_conflict_with_the_slices_kept(self):
        undeclared = "fixture/greet.py"  # neither slice names it, so the lanes split and meet only at the merge
        entries = {f"build#{k}": lane_building(IMPLEMENTED["reply"], undeclared, f"SLICE {k} EDITS THE SAME LINE\n")
                   for k in (1, 2)}
        run = self.outlined({"outline": TWO_SLICES, **entries}, reads=True)

        line = self.finish(run, "slice-conflict", "owner-decision")

        self.assertEqual(line["need"], "owner-decision")
        worktree = str(run.worktree_path)
        self.assertEqual(run.world.git(worktree, "status", "--porcelain").strip(), "")
        merge_head = run.world.git(worktree, "rev-parse", "--git-path", "MERGE_HEAD").strip()
        self.assertFalse(os.path.exists(os.path.join(worktree, merge_head)), "a merge is left half-done")
        self.assertEqual(run.world.git(worktree, "log", "-1", "--format=%s").strip(), f"Merge slice 1 of issue {run.issue}")
        build = self.named(run, "outline-build")[0]
        self.assertIn(("merge", "conflict"), run.transitions(build))
        self.assertNotIn(("outline-build", "implement"), {(name, step) for name, step in run.visited_steps()})
        slices = {int(self.stored(item, "slice")["slice"]["n"]): item for item in self.named(run, "outline-slice")}
        for k in (1, 2):
            lane_branch = run.branch + self.lane_suffix(run, TWO_SLICES, k)
            self.assertTrue(os.path.isdir(self.lane_path(run, TWO_SLICES, k)))
            held = self.stored(slices[k], "build")["holds"]
            self.assertEqual(self.repo_git(run, "rev-parse", lane_branch), held)

    def test_a_merge_that_fails_without_a_conflict_ends_at_task_with_the_lanes_kept(self):
        run = self.in_lanes(TWO_SLICES, "fixture/one.txt", "fixture/two.txt")
        root = run.fixture.root
        for key, value in (("commit.gpgsign", "true"), ("gpg.format", "ssh"),
                           ("user.signingkey", os.path.join(root, "missing-signing-key"))):
            run.world.git(root, "config", key, value)

        self.finish(run, "task", "owner-decision")

        worktree = str(run.worktree_path)
        build = self.named(run, "outline-build")[0]
        self.assertIn(("merge", "error"), run.transitions(build))
        self.assertNotIn(("merge", "conflict"), run.transitions(build))
        self.assertEqual(run.world.git(worktree, "status", "--porcelain").strip(), "")
        merge_head = run.world.git(worktree, "rev-parse", "--git-path", "MERGE_HEAD").strip()
        self.assertFalse(os.path.exists(os.path.join(worktree, merge_head)), "a merge is left half-done")
        self.assertNotIn(("outline-build", "implement"), {(name, step) for name, step in run.visited_steps()})
        head = run.world.git(worktree, "rev-parse", "HEAD").strip()
        slices = {int(self.stored(item, "slice")["slice"]["n"]): item for item in self.named(run, "outline-slice")}
        for k in (1, 2):
            lane_branch = run.branch + self.lane_suffix(run, TWO_SLICES, k)
            self.assertTrue(os.path.isdir(self.lane_path(run, TWO_SLICES, k)))
            held = self.stored(slices[k], "build")["holds"]
            self.assertEqual(self.repo_git(run, "rev-parse", lane_branch), held)
            self.assertEqual(self.repo_git(run, "rev-parse", f"{held}~1"), head)  # the issue branch is at its pre-merge head
        sessions = len(self.launched(run, "build"))

        for key in ("commit.gpgsign", "gpg.format", "user.signingkey"):
            run.world.git(root, "config", "--unset", key)
        self.finish(run, "done")

        self.assertEqual(len(self.launched(run, "build")), sessions)
        built = self.stored(self.named(run, "outline-build")[-1], "implement")  # the continue's build run
        self.assertEqual(set(self.repo_git(run, "diff", "--name-only", built["start_head"], built["commit"]).split()),
                         {"fixture/one.txt", "fixture/two.txt"})
        self.assertEqual(self.repo_git(run, "branch", "--list", "*-lane-*"), "")

    def slice_runs(self, run: StubbedRun) -> list[Path]:
        try:
            return self.named(run, "outline-slice")
        except (FileNotFoundError, ValueError, IndexError):
            return []  # a run directory was being published or an event line was being written

    def one_slice_done_one_open(self, run: StubbedRun) -> bool:
        """Whether the second slice session has reached its wait while the first slice's run has ended `done`."""
        if not run.asleep("build#2"):
            return False
        try:
            return any(engine_resume.ended(item) == engine_resume.DONE for item in self.slice_runs(run))
        except (FileNotFoundError, ValueError, IndexError):
            return False

    def test_a_cut_during_a_parallel_build_continues_each_unfinished_slice_once(self):
        entries = {"build#1": lane_building(IMPLEMENTED["reply"], "fixture/one.txt", "fixture/one.txt\n"),
                   "build#2": lane_building(IMPLEMENTED["reply"], "fixture/two.txt", "fixture/two.txt\n", FOREVER)}
        run = self.outlined({"outline": TWO_SLICES, **entries}, reads=True)
        run.deliver_until(lambda: self.one_slice_done_one_open(run), plan="outline")
        self.assertTrue(self.one_slice_done_one_open(run))
        first = {launch["cwd"]: launch for launch in self.launched(run, "build")}
        self.assertEqual(len(first), 2)
        done = next(item for item in self.slice_runs(run) if engine_resume.ended(item) == engine_resume.DONE)
        open_ = next(item for item in self.slice_runs(run) if item != done)
        session = next(e["session"] for e in run.events(open_) if e["event"] == "session_starting" and e["step"] == "build")

        self.finish(run, "done")

        launches = self.launched(run, "build")
        fresh = [launch for launch in launches if "--session-id" in launch["argv"]]
        self.assertEqual(len(fresh), 2)  # the finished slice is not asked again, nor the open one afresh
        self.assertEqual(len(launches), 3)
        resumed = [launch for launch in launches if "--resume" in launch["argv"]]
        self.assertEqual([launch["argv"][launch["argv"].index("--resume") + 1] for launch in resumed], [session])
        self.assertEqual(len(self.named(run, "outline-slice")), 2)
        built = self.built(run)
        self.assertEqual(set(self.repo_git(run, "diff", "--name-only", built["start_head"], built["commit"]).split()),
                         {"fixture/one.txt", "fixture/two.txt"})
        merges = self.repo_git(run, "log", "--first-parent", "--merges", "--reverse", "--format=%s", built["commit"])
        self.assertEqual(merges.splitlines(), [f"Merge slice {k} of issue {run.issue}" for k in (1, 2)])
        self.assertEqual(self.repo_git(run, "branch", "--list", "*-lane-*"), "")

    def test_a_cut_during_the_fix_session_of_a_several_lane_build_resumes_that_session_in_place(self):
        run = self.in_lanes(TWO_SLICES, "fixture/one.txt", "fixture/two.txt")
        run.answer("lite-review", {"reply": lite_findings()})
        run.answer("lite-fix", {**committing("fixture/second.py", "SECOND = 2\n"), "sleep": FOREVER})
        run.answer("lite-rereview", {"reply": CLEAN_REREVIEW})
        run.deliver_until(lambda: run.asleep("lite-fix"), plan="outline")
        self.assertTrue(run.asleep("lite-fix"))

        self.finish(run, "done")

        fixes = self.launched(run, "lite-fix")
        self.assertEqual([("--session-id" in launch["argv"], "--resume" in launch["argv"]) for launch in fixes],
                         [(True, False), (False, True)])  # the open session is resumed, never asked afresh
        self.assertEqual(len(self.launched(run, "lite-review")), 1)  # and the review is not walked again
        self.assertEqual(len(self.named(run, "outline-lane")), 2)  # nor the lanes built again


if __name__ == "__main__":
    unittest.main()
