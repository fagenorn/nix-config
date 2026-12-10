"""Stubbed deliveries of a stacked dependent (issue 2176, ADR-delivery-040): a later commit on its blocker's branch reaches
the dependent before its next stage, and a conflict there is resolved by the dependent's own `restack` run.

Each whole delivery is `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`) with a prepared blocker
branch and run: the run is stacked on the blocker's head through the batch directory's `stacks/<issue>.json`, and an
entry's `blocker` effect commits to the blocker's branch while a named step runs. The steps of the entries that no
delivery here visits (`deliver` and `outline`, whose one sync runs before the verification) are replayed in process
over the shipped procedures (`engine_core.replay`); the blocker's readings are `tests/test_stacked_branch.py`'s."""

from __future__ import annotations

import subprocess
import sys
import unittest

from agent_tools.delivery.engine_core import RunCall, Stop
from tests.engine_fixture import AdoptedFixtures
from tests.engine_outline_fixtures import DESIGN_PASS, OUTLINE, holding
from tests.engine_outline_scenario import STANDARD, OutlineScenario
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import ARM_OFF, CLOSE_OUT_INPUTS, Replayed, reported
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_stubbed_world import DEFAULT_BODY, IMPLEMENTED
from tests.guard_policy_world import REAL_GIT, install_platform_manifest_in_environ
from tests.test_engine_default_entry_on_dotnet import read_issue
from tests.test_engine_outline_route_steps import INPUTS, reviewed, to_the_design_review

TIER = "integration"  # the whole deliveries build a repository and run the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("default.stack-sync-plan", "default.resync-plan", "default.stack-sync-route", "default.resync-route",
          "default.stack-sync-verify", "default.resync-verify", "default.land-gate", "default.resync-land",
          "deliver.stack-sync-build", "deliver.resync-build", "deliver.stack-sync-verify", "deliver.resync-verify",
          "deliver.resync-land", "outline.stack-sync-build", "outline.resync-build", "outline.stack-sync-verify",
          "outline.resync-verify", "outline.resync-land",
          "restack.preflight", "restack.sync", "restack.restack-resolve", "restack.resynced")
STEPS = StepCoverage(PROCEDURES, ("default", "deliver", "outline", "restack"), only=JUDGED)

BLOCKER, DEPENDENT = 41, 43
LATER = {"path": "fixture/blocker_later.txt", "text": "a commit the blocker made while the dependent planned\n"}
CONFLICTING = {"path": "fixture/farewell.py", "text": "BLOCKER = 1\n"}
RESOLVED = IMPLEMENTED["commit"]["text"] + "BLOCKER = 1\n"
RESOLVER = {"reply": {"status": "done", "notes": "n"}}


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], (Scenario, Replayed))


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], (Scenario, Replayed))


class EngineStubbedStackTest(OutlineScenario):
    def stacked(self, replies: dict):
        return self.outlined(replies, reads=True, issue=DEPENDENT, blocker=BLOCKER)

    def delivered(self, run) -> None:
        """The default entry's whole delivery of the stacked issue runs to the landing gate and waits there: its blocker has
        not landed (a stop that needs a retry), so the delivery never reaches the landing."""
        done = run.deliver(plan=None)
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "blocker-unlanded")
        self.assertEqual(run.transitions(run.runs()[0])[-1], ("land-gate", "waiting"))

    def ancestor(self, run, commit: str, of: str) -> bool:
        done = subprocess.run([REAL_GIT, "-C", str(run.fixture.root), "merge-base", "--is-ancestor", commit, of])
        return done.returncode == 0

    def test_a_dropped_blocker_ends_the_dependent_at_blocker_dropped_and_its_result_line_names_the_blocker(self):
        run = self.stacked({})
        run.world.git(run.fixture.root, "update-ref", "-d", f"refs/heads/{run.blocker_branch}")  # gone locally, never on origin

        done = run.deliver(plan=None)

        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        line = run.line(done)
        self.assertEqual(line["end"], "blocker-dropped")
        self.assertIn(f"#{BLOCKER}", line["detail"], "the batch row's detail identifies the blocker")
        self.assertIn(run.blocker_branch, line["detail"])

    def test_a_stack_record_path_that_is_not_a_file_refuses_the_run_instead_of_starting_it_unstacked(self):
        run = self.stacked({})
        record = run.batch / "stacks" / f"{DEPENDENT}.json"
        record.unlink()
        record.mkdir()

        done = run.deliver(plan=None)

        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.runs(), [], "no run was published")

    def test_a_later_blocker_commit_reaches_the_dependent_before_its_next_stage_and_a_conflict_is_resolved_by_the_dependent_run(self):
        # a blocker commit made during the dependent's planning is in its history when `implement` starts
        run = self.stacked({"outline": {"reply": OUTLINE, "blocker": LATER}})
        self.delivered(run)
        root = run.runs()[0]
        later = run.blocker_tip()
        self.assertNotEqual(later, run.blocker_head)
        start = self.launch(run, "build")
        self.assertEqual(start["cwd"], str(run.worktree_path))
        self.assertTrue(self.ancestor(run, run.blocker_head, start["head"]))
        self.assertTrue(self.ancestor(run, later, start["head"]), "the blocker's commit is in HEAD when implement starts")
        self.assertIn(f"Merge #{BLOCKER} head into {run.branch}",
                      run.world.git(run.fixture.root, "log", "--format=%s", run.branch).splitlines())
        self.assertIn(("stack-sync-plan", "current"), run.transitions(root))
        self.assertIn(("stack-sync-route", "merged"), run.transitions(root))
        self.assertEqual(self.named(run, "restack"), [])

        # a blocker commit to a file the dependent changed is resolved by its own restack-resolve session
        run = self.stacked({"build": {**holding(IMPLEMENTED), "blocker": CONFLICTING}})
        run.answer("restack-resolve", {**RESOLVER, "merge": {"ref": run.blocker_branch, "resolve": {CONFLICTING["path"]: RESOLVED}}})
        self.delivered(run)
        root = run.runs()[0]
        tip = run.blocker_tip()
        self.assertEqual(run.world.git(run.fixture.root, "rev-list", "--count", f"{run.blocker_head}..{tip}").strip(), "1")
        self.assertEqual(run.world.git(run.fixture.root, "show", f"{tip}:{CONFLICTING['path']}"), CONFLICTING["text"])
        self.assertIn(("stack-sync-verify", "conflict"), run.transitions(root))
        entered = self.entered(run, root)
        self.assertLess(entered.index("resync-verify"), entered.index("verification"))
        (child,) = self.named(run, "restack")
        self.assertEqual(self.entered(run, child), ["preflight", "sync", "restack-resolve", "resynced"])
        self.assertEqual(len(self.launched(run, "restack-resolve")), 1)
        self.assertEqual(run.transitions(child)[-1], ("resynced", "current"))
        self.assertTrue(self.ancestor(run, tip, run.branch), "the resolution holds the blocker's tip")
        self.assertEqual(run.world.git(run.fixture.root, "show", f"{run.branch}:{CONFLICTING['path']}"), RESOLVED)


CONFLICT = {"verdict": "conflict", "blocker": BLOCKER, "branch": "b", "tip": "c" * 40, "files": ["fixture/farewell.py"]}
FREE = {"verdict": "free", "detail": "the run is not stacked"}


class StackSyncStepsTest(Replayed):
    """Every sync step of the three entries: a clean answer goes on, a conflict calls `restack`, and a `restack` that does
    not end `done` stops at its boundary, which a continue re-enters at the sync."""

    def boundaries(self):
        """(procedure, inputs, events up to the sync, sync step, restack call, step after, stop)."""
        standard, direct = read_issue(STANDARD), read_issue(DEFAULT_BODY)
        built = (reported("stack-sync-route", "free", FREE) + reported("review-arm", "off", ARM_OFF)
                 + reported("direct-lane", "done", self.ended("done")))
        outlined = to_the_design_review(OUTLINE) + reviewed(DESIGN_PASS) + reported("outline-note", "posted")
        return (
            ("default", INPUTS, standard, "stack-sync-plan", "resync-plan", "plan-preflight", "restack-plan"),
            ("default", INPUTS, direct, "stack-sync-route", "resync-route", "review-arm", "restack-route"),
            ("default", INPUTS, direct + built, "stack-sync-verify", "resync-verify", "verification", "restack-verify"),
            ("deliver", CLOSE_OUT_INPUTS, self.events_to_direct_lane(synced=False), "stack-sync-build", "resync-build",
             "review-arm", "restack-build"),
            ("deliver", CLOSE_OUT_INPUTS, self.events_to_direct_lane() + reported("direct-lane", "done", self.ended("done")),
             "stack-sync-verify", "resync-verify", "verification", "restack"),
            ("outline", INPUTS, outlined, "stack-sync-build", "resync-build", "build", "restack-build"),
            ("outline", INPUTS, outlined + reported("stack-sync-build", "free", FREE)
             + reported("build", "done", self.ended("done")), "stack-sync-verify", "resync-verify", "verification", "restack"))

    def test_a_sync_goes_on_when_clean_calls_restack_on_a_conflict_and_stops_when_restack_does_not_resolve_it(self):
        for procedure, inputs, events, sync, call, after, stop in self.boundaries():
            with self.subTest(procedure=procedure, sync=sync):
                self.assertEqual(self.replay(procedure, inputs, events).action.step, sync, "nothing starts before the sync")
                for verdict in ("free", "current", "merged"):
                    clean = self.replay(procedure, inputs, events, reported(sync, verdict, {"verdict": verdict}))
                    self.assertEqual(clean.action.step, after, verdict)
                conflict = self.replay(procedure, inputs, events, reported(sync, "conflict", CONFLICT))
                self.assertIsInstance(conflict.action, RunCall)
                self.assertEqual((conflict.action.step, conflict.action.procedure), (call, "restack"))
                resolved = self.replay(procedure, inputs, events, reported(sync, "conflict", CONFLICT),
                                       reported(call, "done", self.ended("done")))
                self.assertEqual(resolved.action.step, after)
                restacked = self.replay(procedure, inputs, events, reported(sync, "conflict", CONFLICT),
                                        reported(call, "restack", self.ended("restack")))
                self.assertEqual(restacked.action, Stop(stop, "owner-decision", sync))
                for end in ("setup", "claim-lost"):
                    ended = self.replay(procedure, inputs, events, reported(sync, "conflict", CONFLICT),
                                        reported(call, end, self.ended(end)))
                    self.assertEqual(ended.action.name, end)
                broken = self.replay(procedure, inputs, events, reported(sync, "error", {"verdict": "error"}))
                self.assertEqual(broken.action, Stop(stop, "owner-decision", sync))

    def test_a_conflict_at_the_landing_gate_calls_restack_and_goes_back_to_the_verification_when_it_is_resolved(self):
        for procedure, inputs, events, sync, *_ in self.boundaries():
            if sync != "stack-sync-verify":  # the entries whose verification the gate follows
                continue
            with self.subTest(procedure=procedure):
                gated = events + reported(sync, "free", FREE) + reported("verification", "done", self.ended("done"))
                conflict = self.replay(procedure, inputs, gated, reported("land-gate", "conflict", CONFLICT))
                self.assertIsInstance(conflict.action, RunCall)
                self.assertEqual((conflict.action.step, conflict.action.procedure), ("resync-land", "restack"))
                resolved = self.replay(procedure, inputs, gated, reported("land-gate", "conflict", CONFLICT),
                                       reported("resync-land", "done", self.ended("done")))
                self.assertEqual(resolved.action.step, "verification")
                restacked = self.replay(procedure, inputs, gated, reported("land-gate", "conflict", CONFLICT),
                                        reported("resync-land", "restack", self.ended("restack")))
                self.assertEqual(restacked.action, Stop("restack-land", "owner-decision", "land-gate"))
                for end in ("setup", "claim-lost", "blocker-dropped"):
                    ended = self.replay(procedure, inputs, gated, reported("land-gate", "conflict", CONFLICT),
                                        reported("resync-land", end, self.ended(end)))
                    self.assertEqual(ended.action.name, end)
                broken = self.replay(procedure, inputs, gated, reported("land-gate", "error", {"verdict": "error"}))
                self.assertEqual(broken.action, Stop("restack-land", "owner-decision", "land-gate"))


if __name__ == "__main__":
    unittest.main()
