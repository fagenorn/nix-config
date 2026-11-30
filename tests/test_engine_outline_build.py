"""Scenario tests for the build of the shipped outline route: each slice is a fresh implementer session, a blocked slice
stops the build and a stopped or cut run builds again from the slice that stopped. Each case runs the engine as a child
process against a built fixture project, a fake tracker and a stubbed launcher (`tests/engine_stubbed_world.py`). The
module's coverage judges the steps of the outline procedures it judges (`JUDGED`)."""

from __future__ import annotations

import json
import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_outline_fixtures import READS, SLICE_ONE, SLICE_TWO, TWO_SLICES, holding
from tests.engine_outline_scenario import BLOCKED_BUILD, OutlineScenario, building, procedure_of, session_of
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import LOOK_BODY, SHA, Scenario
from tests.engine_stubbed_world import APPLIES, IMPLEMENTED, StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("outline.start", "outline.issue", "outline.look-gate", "outline.looking","outline.plan-preflight", "outline.outline", "outline.outline-mapped",
          "outline.outline-proven", "outline.outline-read", "outline.design-review", "outline.design-graded",
          "outline.outline-note", "outline.build", "outline.verification", "outline.landing", "outline.closing",
          "outline-build.preflight", "outline-build.build-slices", "outline-build.implement",
          "outline-build.implemented", "outline-build.lite-group", "outline-build.lite-review",
          "outline-build.lite-independent", "outline-build.lite-tally", "outline-slice.slice", "outline-slice.build",
          "outline-slice.slice-built")
STEPS = StepCoverage(PROCEDURES, ("outline", "outline-build", "outline-slice"), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class OutlineBuildTest(OutlineScenario):
    def test_a_marked_issue_on_the_outline_route_stops_at_awaiting_look_with_the_pull_request_open(self):
        run = self.outlined(body=LOOK_BODY)

        self.finish(run, "awaiting-look", "owner-look")

        root = run.runs()[0]
        self.assertIn(("look-gate", "marked"), run.transitions(root))
        self.assertEqual(self.entered(run, root)[-1], "looking")
        self.assertNotIn("landing", self.entered(run, root))
        self.assertEqual([pull["state"] for pull in run.pulls()], ["OPEN"])

    def test_each_slice_is_a_fresh_implementer_session_given_the_outline_facts_and_planner_reads(self):
        pulls = [{"number": 5, "state": "MERGED", "headRefName": "docs-5", "closingIssuesReferences": []}]
        fact = "SETUP FACT: greet() is missing"
        run = self.outlined({"outline": TWO_SLICES, "build#1": building("fixture/one.txt", "ONE\n"),
                             "build#2": building("fixture/two.txt", "TWO\n"),
                             "applies": dict(APPLIES, details=fact)}, reads=True, pulls=pulls)

        self.finish(run, "done")

        builds = self.launched(run, "build")
        self.assertEqual(len(builds), 2)
        for prompt in (launch["prompt"] for launch in builds):
            self.assertIn(f"# Outline of issue #{run.issue}", prompt)
            self.assertIn(fact, prompt)
            self.assertIn('[{"closes":false,"number":5}]', prompt)
            for path in READS:
                self.assertIn(path.replace("<worktree>", str(run.worktree_path)), prompt)
        selected = [next(line for line in launch["prompt"].splitlines() if "Build only this slice" in line)
                    for launch in builds]
        self.assertIn(SLICE_ONE["change"], selected[0])
        self.assertNotIn(SLICE_TWO["change"], selected[0])
        self.assertIn(SLICE_TWO["change"], selected[1])
        self.assertNotIn(SLICE_ONE["change"], selected[1])
        self.assertNotIn("diff --git a/fixture/one.txt", builds[0]["prompt"])
        self.assertIn("diff --git a/fixture/one.txt", builds[1]["prompt"])
        sessions = [session_of(launch) for launch in builds]
        self.assertEqual(len(set(sessions)), 2)
        for launch in run.launches():
            self.assertNotIn("--resume", launch["argv"])
        slices = self.named(run, "outline-slice")
        self.assertEqual([self.sessions(run, child, "build") for child in slices], [1, 1])

    def test_a_blocked_first_slice_stops_the_build_before_the_second_implementer_launches(self):
        run = self.two_slices(**{"build#1": BLOCKED_BUILD})

        self.finish(run, "task", "owner-decision")

        self.assertEqual(len(self.launched(run, "build")), 1)
        self.assertEqual(len(self.named(run, "outline-slice")), 1)

    def test_a_stopped_run_continued_builds_again_from_the_slice_that_stopped(self):
        run = self.two_slices(**{"build#2": BLOCKED_BUILD, "build#3": building("fixture/two.txt", "TWO\n")})
        self.finish(run, "task", "owner-decision")

        self.finish(run, "done")

        self.assertEqual(len(self.launched(run, "build")), 3)
        self.assertEqual(len(self.committed(run, "fixture/one.txt")), 1)
        second = self.named(run, "outline-build")[-1]
        first_slice = next(child for child in run.children(second)
                           if json.loads((child / "run.json").read_text("utf-8"))["inputs"]["item"] == 1)
        self.assertEqual(procedure_of(first_slice), "outline-slice")
        self.assertIn("slice", self.entered(run, first_slice))
        self.assertNotIn("build", self.entered(run, first_slice))
        self.assertIn(("slice", "built"), run.transitions(first_slice))

    def test_a_cut_during_the_second_slice_continues_it_and_keeps_the_first(self):
        slept = dict(building("fixture/two.txt", "TWO\n"), sleep=30)
        run = self.two_slices(**{"build#2": slept})

        run.deliver_until(lambda: run.asleep("build#2"), plan="outline")
        self.assertTrue(run.asleep("build#2"))
        before = self.first_slice_children(run)
        done = run.deliver(plan="outline")

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        self.assertEqual(len(before), 1)
        self.assertEqual(self.first_slice_children(run), before)
        builds = self.launched(run, "build")
        first = session_of(builds[0])
        self.assertEqual([session_of(launch) for launch in builds].count(first), 1)
        self.assertEqual(len(self.committed(run, "fixture/one.txt")), 1)
        second = builds[1]["argv"]
        self.assertIn("--session-id", second)
        resumed = builds[2]["argv"]
        self.assertIn("--resume", resumed)
        self.assertEqual(resumed[resumed.index("--resume") + 1], second[second.index("--session-id") + 1])

    def test_a_slice_reply_with_no_commit_is_not_kept_as_built_and_is_built_again_when_continued(self):
        blank = holding({"reply": dict(IMPLEMENTED["reply"], start_head=SHA, commit="")})
        run = self.outlined({"build#1": blank, "build#2": building("fixture/one.txt", "ONE\n")})
        self.finish(run, "task", "owner-decision")

        (child,) = self.named(run, "outline-slice")
        self.assertIn(("slice-built", "not-done"), run.transitions(child))
        self.assertEqual(len(self.launched(run, "build")), 1)

        self.finish(run, "done")

        self.assertEqual(len(self.launched(run, "build")), 2)
        self.assertEqual(len(self.committed(run, "fixture/one.txt")), 1)

    def test_a_fresh_run_on_a_branch_holding_every_slice_answers_each_built_with_its_existing_commit_and_reaches_verification_unchanged(self):
        run = self.two_slices()
        git = run.world.git
        git(run.fixture.root, "worktree", "add", "--no-track", "-b", run.branch, str(run.worktree_path), "origin/main")
        base = git(run.fixture.root, "rev-parse", "origin/main").strip()
        held = []
        for name, text in (("one", "ONE\n"), ("two", "TWO\n")):
            (run.worktree_path / "fixture").mkdir(exist_ok=True)
            (run.worktree_path / "fixture" / f"{name}.txt").write_text(text, encoding="utf-8")
            git(run.worktree_path, "add", f"fixture/{name}.txt")
            git(run.worktree_path, "-c", "commit.gpgsign=false", "commit", "-qm", f"add {name}")
            held.append(git(run.worktree_path, "rev-parse", "HEAD").strip())
        adopted = held[-1]
        for key, commit in (("build#1", held[0]), ("build#2", held[1])):
            run.answer(key, holding({"reply": dict(IMPLEMENTED["reply"], start_head=adopted, commit=adopted)}, commit))

        self.finish(run, "done")

        slices = sorted(self.named(run, "outline-slice"), key=lambda child: json.loads(
            (child / "run.json").read_text("utf-8"))["inputs"]["item"])
        self.assertEqual(len(slices), 2)
        for child, commit in zip(slices, held):
            self.assertIn(("slice-built", "done"), run.transitions(child))
            built = self.stored(child, "build")
            self.assertEqual((built["start_head"], built["commit"], built["holds"]), (adopted, adopted, commit))
        implement = self.stored(self.named(run, "outline-build")[0], "implement")
        for commit in held:
            self.assertIn(commit, implement["notes"])
        self.assertIn("verification", self.entered(run, run.runs()[0]))
        self.assertEqual(self.committed(run, "fixture/one.txt"), [held[0]])
        self.assertEqual(self.committed(run, "fixture/two.txt"), [held[1]])
        self.assertEqual(git(run.fixture.root, "--git-dir", run.bare, "rev-list", "--no-merges", "--count",
                             f"{base}..main").strip(), "2")

    def first_slice_children(self, run: StubbedRun) -> set[str]:
        """The children the `outline-build` run's `call` events of `build-slices` name at index 0."""
        calls = [e for build in self.named(run, "outline-build") for e in run.events(build)
                 if e["event"] == "call" and e["step"] == "build-slices"]
        return {e["child"] for e in calls if e["index"] == 0}


if __name__ == "__main__":
    unittest.main()
