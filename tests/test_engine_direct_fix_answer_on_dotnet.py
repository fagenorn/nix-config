"""An answer given at a direct-fix stop reaches the next fix step without the build and proof running again (issue 2248).

The cases run the default entry over the stubbed world (`tests/engine_stubbed_world.py`) on a standard-lane body: the
outline route builds the issue in an `outline-build` child run, a cut `lite-fix` leaves the child at `direct-fix`, and the
owner's continue then carries that child (`engine_carry`) instead of building a new one."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

from tests.engine_fixture import AdoptedFixtures
from tests.engine_outline_scenario import OutlineScenario
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario, committing, lite_findings
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_cut_save_on_dotnet import cut

TIER = "integration"  # the case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ())
ANSWER = "Fix finding 2 first, then 1.\n"
BUILD_STEPS = ("prove", "preflight", "lanes", "build-slices", "implement")
# the session that applies the answer in a build the continue starts anew: it changes nothing and says so
APPLIED = {"reply": {"status": "done", "start_head": "a" * 40, "commit": "a" * 40, "tests": [], "declines": [],
                     "notes": "the answer asks for no change of its own"}}


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


class DirectFixAnswerTest(OutlineScenario):
    def stopped_at_direct_fix(self):
        """A run whose outline route left its `outline-build` child at `direct-fix`: (run, builds, root event count)."""
        run = self.outlined({"lite-review": lite_findings(),
                             "lite-fix#1": cut({"tests/test_guard.py": "def test_guard():\n    assert True\n"}),
                             "lite-fix#2": committing("fixture/guard.py", "GUARD = 2\n"), "answer-apply": APPLIED},
                            reads=True)
        self.stopped(run, run.deliver(plan=None), "direct-fix", "owner-decision")
        root = run.runs()[0]
        return run, self.named(run, "outline-build"), len(run.events(root))

    def answer_file(self, run) -> Path:
        path = Path(run.tmp) / "answer.txt"
        path.write_text(ANSWER, encoding="utf-8")
        return path

    @staticmethod
    def continued_after(events: list[dict], count: int) -> list[dict]:
        return [e for e in events[count:] if e["event"] == "run_continued"]

    def test_an_answer_at_a_direct_fix_stop_after_a_cut_lite_fix_reaches_the_next_fix_with_no_prove_before_it(self):
        run, builds, count = self.stopped_at_direct_fix()
        self.assertEqual(len(builds), 1)
        root = run.runs()[0]
        child_count = len(run.events(builds[0]))

        run.deliver(plan=None, answer=self.answer_file(run))

        continued = self.continued_after(run.events(root), count)
        self.assertEqual(continued[0]["answer"], ANSWER)
        self.assertEqual(continued[0]["carry"], {"step": "build", "child": builds[0].name, "seen": child_count})
        self.assertEqual(self.named(run, "outline-build"), builds)
        after = run.events(builds[0])[child_count:]
        first = next(e for e in after if e["event"] == "step_entered")
        self.assertEqual((first["step"], first["visit"]), ("lite-fix", 2))
        self.assertIn(ANSWER.strip(), (builds[0] / "sessions/lite-fix.2.prompt.md").read_text(encoding="utf-8"))
        later = [e["step"] for e in run.events(root)[count:] if e["event"] == "step_entered"]
        until = [e["step"] for e in after[:after.index(first)] if e["event"] == "step_entered"]
        self.assertEqual([step for step in later + until if step in BUILD_STEPS], [])
        self.assertEqual([e for e in run.events(root)[count:] if e["event"] == "answer_unread"], [])

    def test_a_branch_moved_since_the_direct_fix_stop_is_built_and_proved_again(self):
        run, builds, count = self.stopped_at_direct_fix()
        run.world.git(run.worktree_path, "commit", "--quiet", "--allow-empty", "-m", "moved")

        run.deliver(plan=None, answer=self.answer_file(run))

        continued = self.continued_after(run.events(run.runs()[0]), count)
        self.assertNotIn("carry", continued[0])
        made = self.named(run, "outline-build")
        self.assertEqual(len(made), 2)
        self.assertIn("prove", self.entered(run, made[1]))

    def test_a_branch_moved_after_the_carrying_continue_is_not_adopted_by_the_retry(self):
        run, builds, count = self.stopped_at_direct_fix()
        root = run.runs()[0]
        child_count = len(run.events(builds[0]))
        stopped_head = run.world.git(run.worktree_path, "rev-parse", "HEAD").strip()
        run.deliver(plan=None, answer=self.answer_file(run))
        self.truncate(root, count, lambda e: e["event"] == "step_entered" and e["step"] == "build")
        self.truncate(builds[0], child_count, lambda e: e["event"] == "run_continued")
        run.world.git(run.worktree_path, "reset", "--quiet", "--hard", stopped_head)
        run.world.git(run.worktree_path, "commit", "--quiet", "--allow-empty", "-m", "moved")  # then the branch moves
        cut_at = len(run.events(root))

        run.deliver(plan=None)

        calls = [e for e in run.events(root)[cut_at:] if e["event"] == "call" and e["step"] == "build"]
        made = self.named(run, "outline-build")
        self.assertEqual(len(made), 2)
        self.assertEqual(calls[0]["child"], made[1].name)
        self.assertIn("prove", self.entered(run, made[1]))

    def test_a_plain_continue_from_direct_fix_at_the_same_head_reenters_the_fix(self):
        run, builds, count = self.stopped_at_direct_fix()
        child_count = len(run.events(builds[0]))

        run.deliver(plan=None)

        continued = self.continued_after(run.events(run.runs()[0]), count)
        self.assertEqual(continued[0]["carry"], {"step": "build", "child": builds[0].name, "seen": child_count})
        self.assertEqual(self.named(run, "outline-build"), builds)
        after = [e for e in run.events(builds[0])[child_count:] if e["event"] == "step_entered"]
        self.assertEqual((after[0]["step"], after[0]["visit"]), ("lite-fix", 2))

    def test_a_continue_killed_before_the_carried_call_is_named_adopts_the_same_child_again(self):
        run, builds, count = self.stopped_at_direct_fix()
        root = run.runs()[0]
        child_count = len(run.events(builds[0]))
        stopped_head = run.world.git(run.worktree_path, "rev-parse", "HEAD").strip()
        run.deliver(plan=None, answer=self.answer_file(run))
        self.truncate(root, count, lambda e: e["event"] == "step_entered" and e["step"] == "build")
        self.truncate(builds[0], child_count, lambda e: e["event"] == "run_continued")
        run.world.git(run.worktree_path, "reset", "--quiet", "--hard", stopped_head)  # the kill left the branch as it was
        cut_at = len(run.events(root))

        run.deliver(plan=None)

        events = run.events(root)[cut_at:]
        continued = [e for e in events if e["event"] == "run_continued"]
        self.assertEqual(len(continued), 1)
        self.assertNotIn("carry", continued[0])
        call = next(e for e in events if e["event"] == "call" and e["step"] == "build")
        self.assertEqual(call["child"], builds[0].name)
        self.assertEqual(self.named(run, "outline-build"), builds)
        for directory in (root, builds[0]):
            entered = [e["step"] for e in run.events(directory)[cut_at if directory == root else child_count + 1:]
                       if e["event"] == "step_entered"]
            self.assertEqual([step for step in entered if step in BUILD_STEPS], [], directory.name)
        self.assertTrue(any(e["event"] == "result_stored" and (e["step"], e["visit"]) == ("lite-fix", 2)
                            for e in run.events(builds[0])))

    def test_a_kill_after_the_carried_fix_committed_adopts_the_child_the_call_event_names(self):
        run, builds, count = self.stopped_at_direct_fix()
        root = run.runs()[0]
        child_count = len(run.events(builds[0]))
        run.deliver(plan=None, answer=self.answer_file(run))
        self.truncate(root, count, lambda e: e["event"] == "call" and e["step"] == "build",
                      results=True)  # the call precedes the walk
        self.truncate(builds[0], child_count,
                      lambda e: e["event"] == "result_stored" and (e["step"], e["visit"]) == ("lite-fix", 2),
                      results=True)
        cut_at, child_cut = len(run.events(root)), len(run.events(builds[0]))
        self.assertFalse((root / "results" / "build.2.json").exists())  # no published call result to adopt

        retry = run.deliver(plan=None)

        self.assertIn(retry.returncode, (0, 3), retry.stdout + retry.stderr)  # an end or a stop, not a fault
        advanced = [e["step"] for e in run.events(builds[0])[child_cut:] if e["event"] == "step_entered"]
        self.assertEqual(advanced[:1], ["lite-repush"])  # the child went on from the stored fix, as it was left
        self.assertEqual(self.named(run, "outline-build"), builds)
        for directory, cut_from in ((root, cut_at), (builds[0], child_cut)):
            entered = [e["step"] for e in run.events(directory)[cut_from:] if e["event"] == "step_entered"]
            self.assertEqual([step for step in entered if step in BUILD_STEPS], [], directory.name)

    @staticmethod
    def truncate(run_dir: Path, after: int, last, results: bool = False) -> None:
        """Cut the run's `events.jsonl` just after the first event past `after` events that `last` accepts. With
        `results`, the run keeps only the files a killed engine would have had then: the `results/` files of the
        `result_stored` events that remain (a published result nothing recorded would otherwise be adopted) and the
        `sessions/` files of the visits entered by then (a session file left would otherwise be stored twice)."""
        lines = (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines(keepends=True)
        end = next(i for i, line in enumerate(lines) if i >= after and last(json.loads(line))) + 1
        (run_dir / "events.jsonl").write_text("".join(lines[:end]), encoding="utf-8")
        if not results:
            return
        kept = [json.loads(line) for line in lines[:end]]
        held = {"results": {(e["step"], e["visit"]) for e in kept if e["event"] == "result_stored"},
                "sessions": {(e["step"], e["visit"]) for e in kept if e["event"] == "step_entered"}}
        for directory, visits in held.items():
            for path in (run_dir / directory).glob("*"):
                step, visit = path.name.split(".")[:2]
                if (step, int(visit)) not in visits:
                    path.unlink()


if __name__ == "__main__":
    unittest.main()
