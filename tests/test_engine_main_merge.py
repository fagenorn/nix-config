"""The `main-merge` child (issue 2368): a continue whose merge of main conflicts hands the merge to a builder, whose
resolution is reviewed, and the run goes on to land.

The child is replayed in this process over the shipped procedure (`tests/engine_route_walk.py`); the commands it runs
(`issue-setup main-conflict`, `merge-sides`, `merge-unsettled`, `landing merge-of`) run for real, with the arguments the
step's own `in` list names, over a git world with a local origin (`SyncWorld`) whose branch and main change adjacent
lines of one file. The test plays the builder in the world, and the reviewer and the fixer through reported replies."""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import re
import sys
import unittest
from unittest import mock

from agent_tools.delivery import engine_core, engine_session, landing, main_merge
from agent_tools.delivery.engine_core import Done, RunCall, RunCommand, StartSession, Stop
from tests.engine_look_support import edges_of, ended, events_of, step_argv
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import Replayed, reported
from tests.engine_step_coverage import StepCoverage
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.integration_sync_world import SyncWorld
from tests.test_engine_continue_sync import continue_at, inputs_of, procedure_of, stopped

TIER = "integration"  # the commands run over a git project with a local bare origin

setUpModule = install_platform_manifest_in_environ

STEPS = StepCoverage(PROCEDURES, ("main-merge",))
CHILD = procedure_of("main-merge")
SPECS = {each["id"]: each for each in CHILD["steps"]}
MERGE_MESSAGE = "Merge pull request #41 from o/teach-b\n\nTeach b"
FINDING = {"severity": "important", "file": "shared.txt:2", "failing_input": "line 2 of main", "summary": "s",
           "kind": "contract-mismatch"}
FIX = {"status": "done", "start_head": "a" * 40, "commit": "b" * 40, "notes": "n", "tests": [], "declines": []}


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


class Route:
    """The child's events so far: what was reported or run, and the answers `in` paths read."""

    def __init__(self, case: Replayed, world: SyncWorld) -> None:
        self.case, self.world = case, world
        self.inputs = {"holder": world.holder, "issue": "7", "repo": "o/r", "repo_root": str(world.root)}
        self.events: list[dict] = []
        self.results: dict[str, dict] = {}

    def fork(self) -> Route:
        other = copy.copy(self)
        other.events, other.results = list(self.events), dict(self.results)
        return other

    def replay(self) -> engine_core.Replay:
        return self.case.replay("main-merge", self.inputs, self.events)

    def report(self, step: str, outcome: str, result: dict | None = None) -> engine_core.Replay:
        self.events += reported(step, outcome, result)
        if result is not None:
            self.results[step] = result
        return self.replay()

    def value(self, path: str) -> object:
        scope, _, member = path.partition(".")
        return self.inputs[member] if scope == "run" else self.results[scope][member]

    def real(self, step: str) -> dict:
        """Run the command step the replay asks for, with its own arguments, and report its answer."""
        spec = SPECS[step]
        action = self.replay().action
        self.case.assertEqual((action.step, action.command, action.subcommand), (step, spec["command"], spec["subcommand"]))
        argv = step_argv(CHILD, step, {path: self.value(path) for path in spec["in"]})
        if spec["command"] == "landing":
            out = io.StringIO()
            with mock.patch.dict(os.environ, self.world.env, clear=True), contextlib.redirect_stdout(out):
                landing.main(argv)
            answer = json.loads(out.getvalue())
        else:
            answer = self.world.run(argv)[1]
        self.report(step, answer["verdict"], answer)
        return answer

    def cleared(self) -> None:
        self.report("preflight", "clear", {"verdict": "clear", "worktree_path": str(self.world.worktree),
                                           "branch": self.world.BRANCH, "integration_branch": "main"})

    def edges(self) -> list[tuple[str, str]]:
        return edges_of(self.replay())


class MainMergeTest(Replayed):
    def conflicted(self) -> SyncWorld:
        """The base file, the branch's change to line 1 and main's change to line 2 (adjacent lines conflict). The world's
        `holder` is the one delivery that syncs, runs the child and judges, so the merge its sync made is its own."""
        world = SyncWorld(self)
        world.holder = world.delivery()
        world.advance_main("shared.txt", "a\nb\n")
        world.sync(world.holder)
        world.commit("shared.txt", "A\nb\n", "own change")
        world.advance_main("shared.txt", "a\nB\n", message=MERGE_MESSAGE)
        return world

    def to_the_builder(self) -> tuple[SyncWorld, Route, dict]:
        world = self.conflicted()
        route = Route(self, world)
        route.cleared()
        prepared = route.real("prepare")
        self.assertEqual(prepared["verdict"], "conflict")
        return world, route, prepared

    @staticmethod
    def merge_by_hand(world: SyncWorld, tip: str, settle: str | None = "A\nB\n") -> None:
        """The builder's merge of the tip: settled to `settle` (a file text), to `--ours` (None), or left to be aborted."""
        world.worktree_git("merge", "--no-ff", tip, check=False)
        if settle is None:
            world.worktree_git("checkout", "--ours", "shared.txt")
        else:
            (world.worktree / "shared.txt").write_text(settle, encoding="utf-8")
        world.worktree_git("add", "shared.txt")
        world.worktree_git("commit", "--no-edit")

    def to_the_review(self, settle: str | None = "A\nB\n") -> tuple[SyncWorld, Route, dict]:
        world, route, prepared = self.to_the_builder()
        self.merge_by_hand(world, prepared["tip"], settle)
        route.report("resolve", "done", {"status": "done", "notes": "resolved shared.txt"})
        self.assertEqual(route.real("merge-of")["verdict"], "review")
        sides = route.real("sides")
        return world, route, sides

    def to_the_fix(self) -> Route:
        _, route, _ = self.to_the_review()
        action = route.report("merge-review", "findings", {"verdict": "findings", "findings": [FINDING]}).action
        self.assertEqual((type(action), action.step), (StartSession, "merge-fix"))
        return route

    def parent(self, world: SyncWorld, *steps: tuple) -> engine_core.Replay:
        """The shipped `deliver` continued at its verify stop, then over `steps`."""
        procedure, inputs = procedure_of("deliver"), inputs_of(world.holder)
        events = stopped("deliver", world.worktree)
        continue_at(procedure, inputs, events)
        return engine_core.replay(procedure, inputs, events + events_of(steps))

    def run_sync(self, world: SyncWorld, holder: str | None = None) -> dict:
        values = {"run.holder": holder or world.holder, "run.issue": "7", "start.branch": world.BRANCH,
                  "start.worktree_path": str(world.worktree)}
        return world.run(step_argv(procedure_of("deliver"), "continue-sync", values))[1]

    def test_a_continue_whose_merge_conflicts_resolves_main_through_the_builder_and_goes_on_to_land(self):
        world = self.conflicted()
        procedure, inputs = procedure_of("deliver"), inputs_of(world.holder)
        events = stopped("deliver", world.worktree)
        continue_at(procedure, inputs, events)
        first = self.run_sync(world)
        events += events_of([("continue-sync", first["verdict"], first)])
        after = engine_core.replay(procedure, inputs, events).action
        self.assertEqual((first["verdict"], first["files"]), ("conflict", ["shared.txt"]))
        self.assertRegex(first["tip"], r"^[0-9a-f]{40}$")
        self.assertEqual((type(after), after.step, after.procedure), (RunCall, "main-merge", "main-merge"))

        route = Route(self, world)
        route.cleared()
        prepared = route.real("prepare")
        resolve = route.replay().action
        self.merge_by_hand(world, prepared["tip"])
        route.report("resolve", "done", {"status": "done", "notes": "resolved shared.txt"})
        route.real("merge-of")
        route.real("sides")
        route.report("merge-review", "pass", {"verdict": "pass", "findings": []})
        route.real("held")

        self.assertEqual(route.edges(), [("preflight", "clear"), ("prepare", "conflict"), ("resolve", "done"),
                                         ("merge-of", "review"), ("sides", "kept"), ("merge-review", "pass"),
                                         ("held", "kept")])
        self.assertIsInstance(route.replay().action, Done)
        prompt = engine_session.render_prompt((PROCEDURES / resolve.prompt).read_text(encoding="utf-8"), resolve.args)
        for needle in ("shared.txt", first["tip"], "Teach b"):
            self.assertIn(needle, prompt)

        events += events_of([("main-merge", "done", ended("done"))])
        self.assertEqual(engine_core.replay(procedure, inputs, events).action.step, "continue-sync")
        world.recorded(world.holder, ("merge-of", 1, "review", route.results["merge-of"]),
                       ("held", 1, "kept", route.results["held"]))  # the child's reads, recorded on the one holder as the run reads them
        second = self.run_sync(world)
        events +=events_of([("continue-sync", second["verdict"], second), ("verification", "done", ended("done")),
                             ("land-gate", "free", {"verdict": "free"})])
        landing_call = engine_core.replay(procedure, inputs, events).action

        self.assertEqual(second["verdict"], "current")
        self.assertEqual((type(landing_call), landing_call.step), (RunCall, "landing"))
        self.assertEqual((world.worktree / "shared.txt").read_text(encoding="utf-8"), "A\nB\n")
        self.assertEqual(world.worktree_git("merge-base", "--is-ancestor", first["tip"], "HEAD", check=False).returncode, 0)

    def test_a_plain_merge_of_main_made_outside_the_run_is_reviewed_by_the_child_and_its_acceptance_recorded(self):
        world = SyncWorld(self)
        world.advance_main("other.txt", "x\n")  # main moves without conflict
        world.worktree_git("fetch", "origin")
        world.worktree_git("merge", "--no-ff", "--no-edit", "origin/main")  # a merge made outside the run
        merge = world.head()
        world.holder = world.delivery()
        procedure, inputs = procedure_of("deliver"), inputs_of(world.holder)
        events = stopped("deliver", world.worktree)
        continue_at(procedure, inputs, events)

        first = self.run_sync(world)
        events += events_of([("continue-sync", first["verdict"], first)])
        after = engine_core.replay(procedure, inputs, events).action

        self.assertEqual((first["verdict"], first["merge_commit"]), ("held", merge))
        self.assertEqual((type(after), after.step, after.procedure), (RunCall, "main-merge", "main-merge"))

        route = Route(self, world)
        route.cleared()
        prepared = route.real("prepare")
        self.assertEqual((prepared["verdict"], prepared["since"]), ("current", world.git("rev-parse", f"{merge}^1")))
        read = route.real("merge-of")
        self.assertEqual((read["verdict"], read["merge_commit"], read["head"]), ("clean", merge, merge))
        action = route.replay().action
        self.assertEqual((type(action), action.step), (RunCommand, "sides"))  # the read is reviewed, never done
        self.assertEqual(route.real("sides")["verdict"], "kept")
        route.report("merge-review", "pass", {"verdict": "pass", "findings": []})
        self.assertEqual(route.real("held")["verdict"], "kept")
        self.assertIsInstance(route.replay().action, Done)

        world.recorded(world.holder, ("merge-of", 1, "clean", route.results["merge-of"]),
                       ("sides", 1, "kept", route.results["sides"]),
                       ("merge-review", 1, "pass", {"verdict": "pass", "findings": []}),
                       ("held", 1, "kept", route.results["held"]))
        self.assertIsNone(main_merge.judge(world.worktree, world.holder, "HEAD", "main", fetch=False))
        events += events_of([("main-merge", "done", ended("done"))])
        second = self.run_sync(world)

        self.assertEqual(second["verdict"], "current")
        self.assertEqual(engine_core.replay(procedure, inputs, events).action.step, "continue-sync")

    def test_a_builder_that_cannot_settle_the_merge_stops_out_of_date_naming_the_files_and_its_reason_with_the_branch_unchanged(self):
        world, route, prepared = self.to_the_builder()
        before = world.head()
        world.worktree_git("merge", "--no-ff", prepared["tip"], check=False)
        world.worktree_git("merge", "--abort")
        route.report("resolve", "blocked", {"status": "blocked", "notes": "line 2 means two things"})

        answer = route.real("unsettled")

        self.assertEqual(answer["verdict"], "aborted")
        self.assertEqual(answer["named"], [{"finding": "shared.txt", "restates": "line 2 means two things"}])
        self.assertEqual(route.replay().action, Stop("out-of-date", "owner-decision", "preflight"))
        self.assertEqual(world.head(), before)
        self.assertEqual(world.worktree_git("rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode, 1)
        self.assertEqual(world.worktree_git("status", "--porcelain").stdout.strip(), "")
        stop = self.parent(world, ("continue-sync", "conflict", {"verdict": "conflict", "behind": 1, "files": ["shared.txt"]}),
                           ("main-merge", "out-of-date", ended("out-of-date")))
        self.assertEqual(stop.action, Stop("main-merge-unsettled", "owner-decision", "main-merge"))

    def test_a_review_that_finds_a_side_lost_sends_the_resolution_back_to_the_builder_once_then_stops(self):
        route = self.to_the_fix()
        route.report("merge-fix", "done", FIX)
        route.report("merge-fixed", "committed")
        action = route.report("merge-rereview", "findings", {"verdict": "findings", "findings": [FINDING]}).action

        self.assertEqual(action, Stop("sync-review", "owner-decision", "merge-review"))
        self.assertEqual([step for step, _ in route.edges()].count("merge-fix"), 1)
        stop = self.parent(route.world, ("continue-sync", "conflict", {"verdict": "conflict"}),
                           ("main-merge", "sync-review", ended("sync-review")))
        self.assertEqual(stop.action, Stop("main-merge-review", "owner-decision", "main-merge"))

    def test_a_fix_that_the_rereview_passes_is_held_and_done(self):
        route = self.to_the_fix()
        route.report("merge-fix", "done", FIX)
        route.report("merge-fixed", "committed")
        route.report("merge-rereview", "pass", {"verdict": "pass", "findings": []})

        self.assertEqual(route.replay().action.step, "held")
        route.report("held", "kept", {"verdict": "kept", "files": [], "named": []})

        self.assertEqual(route.replay().action, Done())

    def test_a_resolution_that_takes_one_sides_whole_file_is_refused_by_the_review(self):
        world, route, sides = self.to_the_review(settle=None)

        self.assertEqual((sides["verdict"], sides["files"]), ("one-sided", ["shared.txt"]))
        review = route.replay().action
        self.assertEqual((type(review), review.step), (StartSession, "merge-review"))
        self.assertIn(sides["named"][0], dict(review.args)["sides.named"])
        prompt = engine_session.render_prompt((PROCEDURES / review.prompt).read_text(encoding="utf-8"), review.args)
        self.assertIn("shared.txt", prompt)

        passed = route.fork()
        passed.report("merge-review", "pass", {"verdict": "pass", "findings": []})
        held = passed.real("held")
        self.assertEqual((held["verdict"], held["files"]), ("one-sided", ["shared.txt"]))
        self.assertEqual(passed.replay().action, Stop("sync-review", "owner-decision", "merge-review"))

        found = route.fork().report("merge-review", "findings", {"verdict": "findings", "findings": [FINDING]}).action
        self.assertEqual((type(found), found.step), (StartSession, "merge-fix"))

    def test_a_resolver_that_times_out_with_its_merge_open_has_the_merge_aborted_and_the_files_named(self):
        for outcome in ("no-reply", "out-of-bounds"):
            with self.subTest(outcome=outcome):
                world, route, prepared = self.to_the_builder()
                before = world.head()
                world.worktree_git("merge", "--no-ff", prepared["tip"], check=False)  # the builder's merge, left conflicted
                self.assertEqual(world.worktree_git("rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode, 0)

                self.assertEqual(route.report("resolve", outcome).action.step, "unanswered")
                answer = route.real("unanswered")

                self.assertEqual(answer["verdict"], "aborted")
                self.assertEqual(answer["named"], [{"finding": "shared.txt", "restates": "the builder gave no reply or made no merge"}])
                self.assertEqual(route.replay().action, Stop("out-of-date", "owner-decision", "preflight"))
                self.assertEqual(world.head(), before)
                self.assertEqual(world.worktree_git("rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode, 1)
                self.assertEqual(world.worktree_git("status", "--porcelain").stdout.strip(), "")

    def test_a_builder_that_blocks_with_its_merge_open_has_the_merge_aborted(self):
        world, route, prepared = self.to_the_builder()
        before = world.head()
        world.worktree_git("merge", "--no-ff", prepared["tip"], check=False)
        route.report("resolve", "blocked", {"status": "blocked", "notes": "line 2 means two things"})

        answer = route.real("unsettled")

        self.assertEqual((answer["verdict"], answer["named"]), (
            "aborted", [{"finding": "shared.txt", "restates": "line 2 means two things"}]))
        self.assertEqual(route.replay().action, Stop("out-of-date", "owner-decision", "preflight"))
        self.assertEqual(world.head(), before)
        self.assertEqual(world.worktree_git("rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode, 1)

    def test_a_rejected_merge_stays_rejected_when_the_run_is_continued_on_the_unchanged_branch(self):
        world, route, _ = self.to_the_review(settle=None)
        route.report("merge-review", "pass", {"verdict": "pass", "findings": []})
        first = route.real("held")
        self.assertEqual(first["verdict"], "one-sided")
        self.assertEqual(route.replay().action, Stop("sync-review", "owner-decision", "merge-review"))
        before = world.head()

        point = engine_core.reentry(CHILD, route.inputs, route.events, None)
        route.events.append({"type": "continued", "step": point.step, "visit": point.visit})
        route.cleared()
        self.assertEqual(route.replay().action.step, "prepare")
        self.assertEqual(route.real("prepare")["verdict"], "current")  # main is in the branch now
        self.assertEqual(route.real("merge-of")["verdict"], "review")  # so the merge is read again, not skipped
        route.real("sides")
        self.assertEqual(route.replay().action.step, "merge-review")  # reviewed afresh, and a pass is still held
        route.report("merge-review", "pass", {"verdict": "pass", "findings": []})
        again = route.real("held")

        self.assertEqual(again["verdict"], "one-sided")
        self.assertEqual(route.replay().action, Stop("sync-review", "owner-decision", "merge-review"))
        self.assertEqual(world.head(), before)

    def reentered(self, route: Route) -> None:
        """The child continued at its re-entry point: the preflight runs again."""
        point = engine_core.reentry(CHILD, route.inputs, route.events, None)
        route.events.append({"type": "continued", "step": point.step, "visit": point.visit})
        route.cleared()

    def test_a_rejected_merge_is_reviewed_again_when_main_moved_cleanly_before_the_continue(self):
        world, route, _ = self.to_the_review(settle=None)
        route.report("merge-review", "pass", {"verdict": "pass", "findings": []})
        route.real("held")
        self.assertEqual(route.replay().action, Stop("sync-review", "owner-decision", "merge-review"))
        before = world.head()
        world.advance_main("other.txt", "x\n")  # main moves on in a file the branch never touched: it merges cleanly

        self.reentered(route)
        prepared = route.real("prepare")

        self.assertEqual(prepared["verdict"], "resolved")  # the rejected resolution is in HEAD, so no `clean`, no `done`
        self.assertEqual(route.replay().action.step, "merge-of")
        self.assertIn(route.real("merge-of")["verdict"], ("review", "moved"))
        self.assertEqual(route.real("sides")["verdict"], "one-sided")
        self.assertEqual(route.replay().action.step, "merge-review")  # reviewed afresh, never done
        route.report("merge-review", "pass", {"verdict": "pass", "findings": []})
        self.assertEqual(route.real("held")["verdict"], "one-sided")
        self.assertEqual(route.replay().action, Stop("sync-review", "owner-decision", "merge-review"))
        self.assertEqual(world.head(), before)

    def test_a_rejected_resolution_stays_under_review_when_main_conflicts_again_and_then_moves_cleanly_before_merge_of(self):
        world, route, _ = self.to_the_review(settle=None)  # M1 keeps the branch's whole shared.txt: main's line B is dropped
        first = world.head()
        route.report("merge-review", "findings", {"verdict": "findings", "findings": [FINDING]})
        world.commit("second.txt", "BR\n", "branch adds second")
        world.advance_main("second.txt", "MAIN\n")  # main moves with a conflict again

        self.reentered(route)
        prepared = route.real("prepare")
        self.assertEqual(prepared["verdict"], "conflict")
        world.worktree_git("merge", "--no-ff", prepared["tip"], check=False)
        (world.worktree / "second.txt").write_text("BR\nMAIN\n", encoding="utf-8")
        world.worktree_git("add", "second.txt")
        world.worktree_git("commit", "--no-edit")
        second = world.head()
        world.advance_main("other.txt", "x\n")  # main moves on cleanly while the builder worked
        route.report("resolve", "done", {"status": "done", "notes": "resolved second.txt"})

        merged = route.real("merge-of")
        self.assertEqual((merged["verdict"], merged["merge_commit"]), ("moved", first))  # the held merge, not the builder's
        self.assertNotEqual(merged["merge_commit"], second)
        self.assertEqual(route.real("sides")["verdict"], "one-sided")
        self.assertEqual(route.replay().action.step, "merge-review")
        self.assertEqual(world.worktree_git("show", "HEAD:shared.txt").stdout, "A\nb\n")

    def test_a_held_one_sided_merge_under_a_builders_merge_stays_under_review_across_every_continue(self):
        for moved_before, moved_after in ((True, True), (True, False), (False, True), (False, False)):
            with self.subTest(moved_cleanly_before_the_review=moved_before, moved_cleanly_before_the_continue=moved_after):
                world, route, _ = self.to_the_review(settle=None)  # M1 keeps the branch's whole shared.txt
                first = world.head()
                route.report("merge-review", "pass", {"verdict": "pass", "findings": []})
                self.assertEqual(route.real("held")["verdict"], "one-sided")
                self.assertEqual(route.replay().action, Stop("sync-review", "owner-decision", "merge-review"))

                world.commit("second.txt", "BR\n", "branch adds second")
                world.advance_main("second.txt", "MAIN\n")  # main conflicts again, in another file
                self.reentered(route)
                prepared = route.real("prepare")
                self.assertEqual(prepared["verdict"], "conflict")
                self.assertEqual(prepared["since"], world.git("rev-parse", f"{first}^1"))  # the held M1 is under review too
                world.worktree_git("merge", "--no-ff", prepared["tip"], check=False)
                (world.worktree / "second.txt").write_text("BR\nMAIN\n", encoding="utf-8")  # the builder's M2 settles it
                world.worktree_git("add", "second.txt")
                world.worktree_git("commit", "--no-edit")
                second = world.head()
                if moved_before:
                    world.advance_main("other.txt", "x\n")
                route.report("resolve", "done", {"status": "done", "notes": "resolved shared.txt"})
                merged = route.real("merge-of")
                self.assertEqual((merged["verdict"], merged["merge_commit"]), ("moved" if moved_before else "review", first))
                self.assertEqual(route.real("sides")["verdict"], "one-sided")
                route.report("merge-review", "pass", {"verdict": "pass", "findings": []})  # a review that passes M1 and M2
                self.assertEqual(route.real("held")["verdict"], "one-sided")
                self.assertEqual(route.replay().action, Stop("sync-review", "owner-decision", "merge-review"))

                if moved_after:
                    world.advance_main("more.txt", "y\n")  # a further clean move of main before the continue
                self.reentered(route)
                again = route.real("prepare")
                self.assertEqual(again["verdict"], "resolved" if moved_before or moved_after else "current")
                merged = route.real("merge-of")
                self.assertIn(merged["verdict"], ("review", "moved"))
                self.assertEqual(merged["merge_commit"], first)  # M1 is read again, not only the builder's M2
                self.assertEqual(route.real("sides")["verdict"], "one-sided")
                self.assertEqual(route.replay().action.step, "merge-review")
                route.report("merge-review", "pass", {"verdict": "pass", "findings": []})
                self.assertEqual(route.real("held")["verdict"], "one-sided")
                self.assertEqual(route.replay().action, Stop("sync-review", "owner-decision", "merge-review"))  # never Done
                self.assertEqual(world.head(), second)

    def test_a_merge_the_builder_committed_before_the_child_stopped_out_of_date_is_reviewed_on_the_continue(self):
        for failure in ("no-reply", "out-of-bounds"):
            with self.subTest(resolver=failure):
                world, route, prepared = self.to_the_builder()
                self.merge_by_hand(world, prepared["tip"], settle=None)  # one-sided: main's line B is dropped
                merged = world.head()
                route.report("resolve", failure)
                answer = route.real("unanswered")
                self.assertEqual((answer["verdict"], route.replay().action),
                                 ("left", Stop("out-of-date", "owner-decision", "preflight")))
                procedure, inputs = procedure_of("deliver"), inputs_of(world.holder)
                events = stopped("deliver", world.worktree)
                continue_at(procedure, inputs, events)
                events += events_of([("continue-sync", "conflict", {"verdict": "conflict", "tip": prepared["tip"]}),
                                     ("main-merge", "out-of-date", ended("out-of-date"))])
                self.assertEqual(engine_core.replay(procedure, inputs, events).action,
                                 Stop("main-merge-unsettled", "owner-decision", "main-merge"))
                self.assertEqual(engine_core.reentry(procedure, inputs, events, None).step, "main-merge")  # never the sync

                self.reentered(route)
                again = route.real("prepare")
                self.assertEqual(again["verdict"], "current")  # the merge is in the branch: it is read, not taken as main
                self.assertIn(route.real("merge-of")["verdict"], ("review", "moved"))
                self.assertEqual(route.real("sides")["verdict"], "one-sided")
                self.assertEqual(route.replay().action.step, "merge-review")
                self.assertEqual(world.head(), merged)
                self.assertEqual(world.worktree_git("show", "HEAD:shared.txt").stdout, "A\nb\n")

    def test_a_fix_the_fixer_made_on_another_branch_is_not_the_fix_of_the_delivery_head(self):
        world, route, _ = self.to_the_review()
        merged = world.head()
        route.report("merge-review", "findings", {"verdict": "findings", "findings": [FINDING]})
        world.worktree_git("switch", "-c", "elsewhere")
        elsewhere = world.commit("elsewhere.txt", "x\n", "a fix on another branch")
        world.worktree_git("switch", world.BRANCH)
        route.report("merge-fix", "done", {**FIX, "start_head": merged, "commit": elsewhere, "tests": ["t"]})

        answer = route.real("merge-fixed")

        self.assertEqual(answer["verdict"], "not-done")
        self.assertEqual(route.replay().action, Stop("sync-review", "owner-decision", "merge-review"))
        self.assertEqual(world.head(), merged)

    def test_a_closed_issue_stops_setup(self):
        route = Route(self, self.conflicted())

        self.assertEqual(route.report("preflight", "closed").action, Stop("setup", "owner-decision", "preflight"))

    def test_a_prepare_that_finds_main_clean_is_done_with_no_session(self):
        route = Route(self, self.conflicted())
        route.cleared()

        self.assertEqual(route.report("prepare", "clean", {"verdict": "clean"}).action, Done())

    def test_a_prepare_that_finds_main_already_in_the_branch_reads_the_merge_again(self):
        route = Route(self, self.conflicted())
        route.cleared()

        action = route.report("prepare", "current", {"verdict": "current", "head": "c" * 40, "since": "c" * 40}).action

        self.assertEqual((type(action), action.step), (RunCommand, "merge-of"))

    def test_a_done_resolver_that_made_no_merge_is_unsettled(self):
        _, route, _ = self.to_the_builder()
        route.report("resolve", "done", {"status": "done", "notes": "n"})

        self.assertEqual(route.real("merge-of")["verdict"], "none")
        self.assertEqual(route.replay().action.step, "unanswered")
        self.assertEqual(route.real("unanswered")["verdict"], "aborted")

    def test_the_child_is_shaped_as_the_route_needs(self):
        routes = {"preflight": {"clear": "prepare", "closed": "setup", "parked": "setup", "duplicate": "setup",
                                "open-pr": "setup", "error": "setup", "refused": "setup"},
                  "prepare": {"conflict": "resolve", "clean": "done", "resolved": "merge-of", "current": "merge-of",
                              "unreviewed": "out-of-date", "error": "out-of-date", "refused": "out-of-date"},
                  "resolve": {"done": "merge-of", "blocked": "unsettled", "no-reply": "unanswered",
                              "out-of-bounds": "unanswered", "exhausted": "unanswered"},
                  "unsettled": {"aborted": "out-of-date", "left": "out-of-date", "error": "out-of-date",
                                "refused": "out-of-date"},
                  "unanswered": {"aborted": "out-of-date", "left": "out-of-date", "error": "out-of-date",
                                 "refused": "out-of-date"},
                  "merge-of": {"clean": "sides", "review": "sides", "moved": "sides", "none": "unanswered",
                               "error": "out-of-date", "refused": "out-of-date"},
                  "sides": {"kept": "merge-review", "one-sided": "merge-review", "error": "out-of-date",
                            "refused": "out-of-date"},
                  "merge-review": {"pass": "held", "findings": "merge-fix", "no-reply": "sync-review",
                                   "out-of-bounds": "sync-review", "exhausted": "sync-review"},
                  "merge-fix": {"done": "merge-fixed", "blocked": "merge-fixed", "no-reply": "sync-review",
                                "out-of-bounds": "sync-review", "exhausted": "sync-review"},
                  "merge-fixed": {"committed": "merge-rereview", "unchanged": "merge-rereview", "untested": "sync-review",
                                  "silent": "sync-review", "not-done": "sync-review", "exhausted": "sync-review",
                                  "refused": "sync-review", "error": "sync-review"},
                  "merge-rereview": {"pass": "held", "findings": "sync-review", "no-reply": "sync-review",
                                     "out-of-bounds": "sync-review", "exhausted": "sync-review"},
                  "held": {"kept": "done", "one-sided": "sync-review", "error": "sync-review", "refused": "sync-review",
                           "exhausted": "sync-review"}}
        self.assertEqual({each["id"]: each["on"] for each in CHILD["steps"]}, routes)
        self.assertEqual(CHILD["stops"], {
            "setup": {"need": "owner-decision", "reenter": "preflight", "answerable": False},
            "claim-lost": {"need": "owner-decision", "reenter": "preflight", "answerable": False},
            "out-of-date": {"need": "owner-decision", "reenter": "preflight", "answerable": False},
            "sync-review": {"need": "owner-decision", "reenter": "merge-review"}})
        self.assertEqual({id_: (SPECS[id_]["prompt"], SPECS[id_]["reply"]) for id_ in
                          ("resolve", "merge-review", "merge-fix", "merge-rereview")},
                         {"resolve": ("prove-resolve.md", "restack-resolve.reply.json"),
                          "merge-review": ("main-merge-review.md", "direct-rereview.reply.json"),
                          "merge-fix": ("land-sync-fix.md", "direct-fix.reply.json"),
                          "merge-rereview": ("land-sync-rereview.md", "direct-rereview.reply.json")})
        self.assertEqual({id_: SPECS[id_]["max_visits"] for id_ in ("resolve", "merge-fix", "merge-fixed", "held")},
                         {"resolve": 1, "merge-fix": 1, "merge-fixed": 1, "held": 2})
        self.assertIn("preflight.worktree_path", SPECS["merge-fixed"]["in"])  # the fix must be the worktree's own HEAD
        text = (PROCEDURES / "main-merge-review.md").read_text(encoding="utf-8")
        for needle in ("git -C <worktree> show --cc {{merge-of.merge_commit}}", "{{sides.named}}", "{{prepare.intent}}",
                       "gh issue view {{run.issue}} --repo {{run.repo}} --comments", "one side's whole version",
                       "Edit nothing."):
            self.assertIn(needle, text)
        self.assertLess(len(text.encode("utf-8")), 8192)
        self.assertEqual(sorted(set(re.findall(r"\{\{([^}]+)\}\}", text))), sorted(SPECS["merge-review"]["in"]))


if __name__ == "__main__":
    unittest.main()
