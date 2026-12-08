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
import subprocess
import sys
import unittest
from collections.abc import Mapping
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_core, engine_session, land_tally, landing, main_merge
from agent_tools.delivery.engine_core import Done, RunCall, RunCommand, StartSession, Stop
from agent_tools.verification import verified_tree
from tests.engine_fixture import AdoptedFixtures
from tests.engine_land_replay import document
from tests.engine_look_support import HOLDER, edges_of, ended, events_of, step_argv
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import Replayed, reported
from tests.engine_step_coverage import StepCoverage
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.integration_sync_world import SyncWorld
from tests.land_ledger_support import LedgerMaker
from tests.test_engine_continue_sync import CONFLICT, continue_at, inputs_of, opened, procedure_of, stopped
from tests.test_engine_verify_checks_continue import PLANNED, PREFLIGHT
from tests.test_landing import ISSUE as LAND_ISSUE, SLUG as LAND_SLUG, LandingWorld, publish

TIER = "integration"  # the commands run over a git project with a local bare origin

FIXTURES = AdoptedFixtures()  # the landing world of the land attempt's cases, adopted once


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


CHILD = procedure_of("main-merge")
HELD_GATE = ("deliver.land-held", "default.land-held", "outline.land-held")
STEPS = StepCoverage(PROCEDURES, ("main-merge", "deliver", "default", "outline"),
                     only=(*(f"main-merge.{each['id']}" for each in CHILD["steps"]), *HELD_GATE))
SPECS = {each["id"]: each for each in CHILD["steps"]}
MERGE_MESSAGE = "Merge pull request #41 from o/teach-b\n\nTeach b"
FINDING = {"severity": "important", "file": "shared.txt:2", "failing_input": "line 2 of main", "summary": "s",
           "kind": "contract-mismatch"}
FIX = {"status": "done", "start_head": "a" * 40, "commit": "b" * 40, "notes": "n", "tests": [], "declines": []}


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


ENTRIES = ("deliver", "default", "outline")


def _graph(name: str, document: dict) -> dict[str, list[tuple[str, str]]]:
    """A node per step, per stop and `done`; a node's edges are (label, target): a step's `on`, a stop's `reenter`
    and `again`. `land`'s `release` is split into one node per outcome of `attempt` (and one from `waited`)."""
    graph: dict[str, list[tuple[str, str]]] = {"done": []}
    steps = {each["id"]: each for each in document["steps"]}
    split = name == "land" and {"attempt", "waited", "release"} <= set(steps)
    for step, each in steps.items():
        if split and step == "release":
            continue
        graph[step] = [(label, f"release@{label if step == 'attempt' else 'done'}" if split and target == "release"
                        else target) for label, target in each.get("on", {}).items()]
    if split:
        on = steps["release"]["on"]
        failures = [(label, target) for label, target in on.items() if label not in landing.RELEASE_ENDS]
        for outcome in {label for label, target in graph["attempt"] if target.startswith("release@")} | {"done"}:
            end = outcome if outcome in landing.RELEASE_ENDS else "land"
            graph[f"release@{outcome}"] = [(end, on[end]), *failures]
    for stop, each in document["stops"].items():
        graph[stop] = [("reenter", each["reenter"]), *(("again", step) for step in each.get("again", ()))]
    return graph


def _reach(graph: dict[str, list[tuple[str, str]]], start: str, drop=lambda source, label: False,
           blocked: frozenset[str] = frozenset()) -> set[str]:
    """The nodes reachable from `start` over the edges `drop` keeps, never entering a `blocked` node."""
    seen, todo = {start}, [start]
    while todo:
        source = todo.pop()
        for label, target in graph.get(source, ()):
            if not drop(source, label) and target not in seen and target not in blocked:
                seen.add(target)
                todo.append(target)
    return seen


def _starts(name: str, document: dict, graph: dict[str, list[tuple[str, str]]]) -> set[str]:
    """Every step (a pending re-entry can be any step the run reached; `release` as its split nodes) and every stop's
    `reenter` and `again` steps."""
    starts = {each["id"] for each in document["steps"]}
    if name == "land":
        starts = starts - {"release"} | {node for node in graph if node.startswith("release@")}
    for stop in document["stops"].values():
        starts |= {stop["reenter"], *stop.get("again", ())}
    return starts


def guard_breaches(documents: Mapping[str, dict]) -> list[str]:
    """Every way a re-entry passes a guarding step, one sentence each naming the procedure and the start.

    A graph per procedure (`_graph`): a node per step, per stop and the terminal `done`; a step's edges are its `on`
    values, a stop's are its `reenter` and each `again` step (a continue, an answer continue or a carried child re-enters
    there: `engine_core.reentry`, `engine_core.again`, and `engine_shell`'s continue with `pending_reentry`, `again`,
    `carry` and `answer`). `landing.release` answers `unreleased` or its lock's failure before it reads the attempt's
    end, else the attempt item's `end` when it is in `RELEASE_ENDS`, else `land`: `release` is one node per outcome of
    `attempt`, with the edge of that outcome and every edge of its own failures. A start is every step and every stop's
    `reenter` and `again` step. Rules: (1) an entry's Done only through its landing's done; (2) `land`'s Done only through
    the attempt's done; (3) `land-attempt`'s Done only through `prepare` and `merge-pr` only through `expect`, for
    every start before the guard and every unconditional start of a stop reached from its first step (the step the engine
    enters); (4) both guards hold `live` and `merge-pr` holds `expect.head`; (5) every re-entry names a step and every
    called procedure is present; (6) an entry's `landing` only through `land-held` `none`; (7) `land-held` `held` runs
    the real sync; (8) a re-entry at an entry's `landing` skips `land-held`, so `landing` calls `land`, whose `attempt`
    calls `land-attempt`, whose `prepare` is `landing prepare` and `expect` is `landing head`."""
    found: list[str] = []
    graphs = {name: _graph(name, document) for name, document in documents.items()}
    for name, document in documents.items():
        for stop, each in document["stops"].items():
            for step in (each["reenter"], *each.get("again", ())):
                if step not in {each["id"] for each in document["steps"]}:
                    found.append(f"{name}: the stop {stop} re-enters at {step}, which is no step")
    for entry in ENTRIES:
        called, todo = set(), [entry]
        while todo:
            name = todo.pop()
            if name in called:
                continue
            called.add(name)
            if name not in documents:
                found.append(f"{entry}: the procedure {name} is not in the documents")
                continue
            todo += [each["procedure"] for each in documents[name]["steps"] if each.get("kind") == "call"]
    for name in ENTRIES:
        if name not in documents:
            continue
        graph, first = graphs[name], documents[name]["steps"][0]["id"]
        starts = _starts(name, documents[name], graph)
        cut = lambda source, label: (source, label) == ("landing", "done")
        before = _reach(graph, first, cut)
        found += [f"{name}: a re-entry at {start} reaches done without a landing" for start in starts
                  if start in before and "done" in _reach(graph, start, cut)]
        cut6 = lambda source, label: source == "landing" or (source, label) == ("land-held", "none")
        before6 = _reach(graph, first, cut6)
        stops = {each for stop, spec in documents[name]["stops"].items() if stop in before6
                 for each in (spec["reenter"], *spec.get("again", ()))}
        found += [f"{name}: a re-entry at {start} reaches landing without land-held none" for start in
                  sorted((before6 | stops) & starts - {"landing"}) if "landing" in _reach(graph, start, cut6)]
        by_id = {each["id"]: each for each in documents[name]["steps"]}
        if by_id.get("land-held", {}).get("on", {}).get("held") != "continue-sync":
            found.append(f"{name}: land-held held does not go to continue-sync")
        if by_id.get("continue-sync", {}).get("on", {}).get("held") != "main-merge":
            found.append(f"{name}: continue-sync held does not go to main-merge")
        landing_step = by_id.get("landing", {})
        if landing_step.get("kind") != "call" or landing_step.get("procedure") != "land":
            found.append(f"{name}: a re-entry at landing does not run land, so no landing prepare or landing head "
                         "guards it")
    if "land" in documents:
        by_id = {each["id"]: each for each in documents["land"]["steps"]}
        graph, none = graphs["land"], lambda source, label: (source, label) == ("attempt", "done")
        reached = _reach(graph, documents["land"]["steps"][0]["id"], none)
        found += [f"land: a re-entry at {start} reaches done without the attempt's done"
                  for start in _starts("land", documents["land"], graph)
                  if start in reached and "done" in _reach(graph, start, none)]
        attempt = by_id.get("attempt", {})
        if attempt.get("kind") != "call" or attempt.get("procedure") != "land-attempt":
            found.append("land: a re-entry at landing runs no land-attempt at attempt")
    if "land-attempt" in documents:
        document, graph = documents["land-attempt"], graphs["land-attempt"]
        starts, by_id = _starts("land-attempt", document, graph), {each["id"]: each for each in document["steps"]}
        first = document["steps"][0]["id"]
        reached = _reach(graph, first)
        for guard, subcommand in (("prepare", "prepare"), ("expect", "head")):
            each = by_id.get(guard, {})
            if (each.get("command"), each.get("subcommand")) != ("landing", subcommand):
                found.append(f"land-attempt: a re-entry at landing meets no landing {subcommand} at {guard}")
        unconditional = {step for stop in document["stops"] if stop in reached for step in
                         (*document["stops"][stop].get("again", ()),
                          *((document["stops"][stop]["reenter"],) if document["stops"][stop].get("pinned") else ()))}
        for guard, goal, passes in (("prepare", "done", ("ready", "synced")), ("expect", "merge-pr", ("clean",))):
            # only the guard's passing outcomes are cut: a refusal edge of the guard that routes on to the goal is a breach
            passed = lambda source, label, guard=guard, passes=passes: source == guard and label in passes
            before = _reach(graph, first, passed)
            found += [f"land-attempt: a re-entry at {start} reaches {goal} without {guard}" for start in starts
                      if (start in before or start in unconditional) and goal in _reach(graph, start, passed)]
            if by_id.get(guard, {}).get("holds") != "live":
                found.append(f"land-attempt: {guard} does not hold live, so a re-entry after it does not run it again")
        if "expect.head" not in by_id["merge-pr"]["in"]:
            found.append("land-attempt: merge-pr does not hold expect.head")
    return found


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


class ChildCases:
    """The cases of the `main-merge` child; `MainMergeTest` runs them with `LandHeldCases`."""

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
    def builders_merge(world: SyncWorld, tip: str) -> None:
        """The merge `prove-resolve.md` has the builder start, left open and conflicted."""
        world.worktree_git("merge", "--no-ff", "--no-commit", "-m", main_merge.RESOLVE_MESSAGE.format(tip=tip), tip,
                           check=False)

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
        holder = world.holder  # the one delivery: its first sync's merge is recorded as its own
        procedure, inputs = procedure_of("deliver"), inputs_of(holder)
        events = stopped("deliver", world.worktree)
        continue_at(procedure, inputs, events)
        events += events_of([("continue-sync", "behind", {"verdict": "behind", "behind": 1, "files": [], "named": []})])
        self.assertEqual(engine_core.replay(procedure, inputs, events).action,
                         Stop("out-of-date", "owner-decision", "continue-sync"))  # a sync that could not merge
        point, _ = continue_at(procedure, inputs, events)
        self.assertEqual(point.step, "continue-sync")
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
        world.recorded(holder, ("merge-of", 1, "review", route.results["merge-of"]),
                       ("held", 1, "kept", route.results["held"]))  # the child's reads, recorded on the one holder as the run reads them
        second = self.run_sync(world, holder)
        events += events_of([("continue-sync", second["verdict"], second), ("verification", "done", ended("done")),
                             ("land-gate", "free", {"verdict": "free"})])
        gate = engine_core.replay(procedure, inputs, events).action
        self.assertEqual((type(gate), gate.step, gate.subcommand), (RunCommand, "land-held", "main-held"))
        values = {"start.worktree_path": str(world.worktree), "start.branch": world.BRANCH, "run.holder": holder}
        held = world.run(step_argv(procedure, "land-held", values))[1]
        events += events_of([("land-held", held["verdict"], held)])
        landing_call = engine_core.replay(procedure, inputs, events).action

        self.assertEqual((second["verdict"], held["verdict"], held["head"]), ("current", "none", route.results["merge-of"]["head"]))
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
        self.assertEqual(stop.action, Stop("out-of-date", "owner-decision", "continue-sync"))

    def test_a_review_that_finds_a_side_lost_sends_the_resolution_back_to_the_builder_once_then_stops(self):
        route = self.to_the_fix()
        route.report("merge-fix", "done", FIX)
        route.report("merge-fixed", "committed")
        action = route.report("merge-rereview", "findings", {"verdict": "findings", "findings": [FINDING]}).action

        self.assertEqual(action, Stop("sync-review", "owner-decision", "merge-review"))
        self.assertEqual([step for step, _ in route.edges()].count("merge-fix"), 1)
        world = route.world
        stop = self.parent(world, ("continue-sync", "conflict", {"verdict": "conflict"}),
                           ("main-merge", "sync-review", ended("sync-review")))
        self.assertEqual(stop.action, Stop("sync-review", "owner-decision", "continue-sync"))
        world.recorded(world.holder, ("merge-of", 1, "review", route.results["merge-of"]),
                       ("merge-review", 1, "findings", {"verdict": "findings", "findings": [FINDING]}))  # refused: no pass followed
        procedure, inputs = procedure_of("deliver"), inputs_of(world.holder)
        events = stopped("deliver", world.worktree)
        continue_at(procedure, inputs, events)
        events += events_of([("continue-sync", "conflict", {"verdict": "conflict"}),
                             ("main-merge", "sync-review", ended("sync-review"))])
        point, _ = continue_at(procedure, inputs, events)  # the owner continues the parent's stop
        self.assertEqual(point.step, "continue-sync")
        answer = self.run_sync(world)  # for real, over the child's refused record
        events += events_of([("continue-sync", answer["verdict"], answer)])

        self.assertEqual((answer["verdict"], answer["merge_commit"]), ("unreviewed", route.results["merge-of"]["merge_commit"]))
        self.assertEqual(engine_core.replay(procedure, inputs, events).action, Stop("out-of-date", "owner-decision", "continue-sync"))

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
                self.builders_merge(world, prepared["tip"])  # the builder's merge, left conflicted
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
        self.builders_merge(world, prepared["tip"])
        route.report("resolve", "blocked", {"status": "blocked", "notes": "line 2 means two things"})

        answer = route.real("unsettled")

        self.assertEqual((answer["verdict"], answer["named"]), (
            "aborted", [{"finding": "shared.txt", "restates": "line 2 means two things"}]))
        self.assertEqual(route.replay().action, Stop("out-of-date", "owner-decision", "preflight"))
        self.assertEqual(world.head(), before)
        self.assertEqual(world.worktree_git("rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode, 1)

    def test_a_builder_that_finds_the_owners_merge_blocks_and_the_owners_merge_and_resolution_are_left_alone(self):
        world, route, prepared = self.to_the_builder()
        before = world.head()
        world.worktree_git("merge", "--no-ff", prepared["tip"], check=False)  # the owner began it after the prepare
        (world.worktree / "shared.txt").write_text("half resolved\n", encoding="utf-8")
        route.report("resolve", "blocked", {"status": "blocked", "notes": "a merge is in progress: the owner is resolving it"})

        answer = route.real("unsettled")

        self.assertEqual(answer["verdict"], "left")
        self.assertEqual(route.replay().action, Stop("out-of-date", "owner-decision", "preflight"))
        self.assertEqual(world.head(), before)
        self.assertEqual(world.worktree_git("rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode, 0)
        self.assertEqual((world.worktree / "shared.txt").read_text(encoding="utf-8"), "half resolved\n")

    def test_the_resolvers_prompt_carries_the_message_the_unsettled_step_recognises_and_a_no_commit_merge(self):
        world, route, prepared = self.to_the_builder()
        action = route.replay().action
        prompt = engine_session.render_prompt((PROCEDURES / action.prompt).read_text(encoding="utf-8"), action.args)

        self.assertIn(f'merge --no-ff --no-commit -m "{main_merge.RESOLVE_MESSAGE.format(tip=prepared["tip"])}" <tip>', prompt)
        self.assertIn("ls-files --others --ignored --exclude-standard", prompt)  # the check is made again right before the merge
        self.assertLess(len(prompt.encode("utf-8")), 8192)
        self.assertIn("prepare.tip", SPECS["unsettled"]["in"])
        self.assertIn("prepare.tip", SPECS["unanswered"]["in"])

    def test_commits_the_run_did_not_record_reach_the_review_by_name_to_be_read_as_changes_to_accept(self):
        for shape in ("a person's commit", "a hand squash of main"):
            with self.subTest(shape):
                world = SyncWorld(self)
                holder = world.holder = world.delivery()
                world.based(holder, world.base)
                world.built(holder, world.own)
                if shape == "a person's commit":
                    unrecorded = world.commit("person.txt", "by hand\n", "a person's commit")
                else:
                    world.advance_main("other.txt", "x\n")
                    world.worktree_git("fetch", "origin")
                    world.worktree_git("merge", "--squash", "origin/main")
                    world.worktree_git("commit", "-m", "a hand squash of main")
                    unrecorded = world.head()
                route = Route(self, world)
                route.cleared()

                prepared = route.real("prepare")
                self.assertEqual(prepared["unrecorded"], [unrecorded])
                self.assertEqual(route.real("merge-of")["merge_commit"], unrecorded)
                route.real("sides")
                action = route.replay().action
                prompt = engine_session.render_prompt((PROCEDURES / action.prompt).read_text(encoding="utf-8"), action.args)

                self.assertEqual((type(action), action.step), (StartSession, "merge-review"))
                self.assertIn(f"are [\"{unrecorded}\"]", prompt)
                self.assertIn("git -C <worktree> show <commit>", prompt)  # each one read as a change, not as a merge
                route.report("merge-review", "pass", {"verdict": "pass", "findings": []})
                self.assertEqual(route.real("held")["verdict"], "kept")
                world.recorded(holder, ("merge-of", 1, "review", route.results["merge-of"]),
                               ("merge-review", 1, "pass", {"verdict": "pass", "findings": []}),
                               ("held", 1, "kept", route.results["held"]))
                self.assertIsNone(main_merge.judge(world.worktree, holder, "HEAD", "main", fetch=False))
                self.assertEqual(main_merge.unrecorded(world.worktree, holder, "HEAD", "main", fetch=False), [])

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
                                 Stop("out-of-date", "owner-decision", "continue-sync"))
                self.assertEqual(engine_core.reentry(procedure, inputs, events, None).step, "continue-sync")
                synced = self.run_sync(world)  # the sync reads the merge the builder left as one no review accepted
                self.assertEqual((synced["verdict"], synced["merge_commit"]), ("held", merged))
                continue_at(procedure, inputs, events)
                events += events_of([("continue-sync", "held", synced)])
                self.assertEqual(engine_core.replay(procedure, inputs, events).action.step, "main-merge")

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
                       "{{prepare.unrecorded}}", "git -C <worktree> show <commit>",
                       "gh issue view {{run.issue}} --repo {{run.repo}} --comments", "one side's whole version",
                       "diff {{merge-of.merge_commit}}^1 {{merge-of.merge_commit}} -- <file>",  # a hunk --cc omits
                       "diff {{merge-of.merge_commit}}^2 {{merge-of.merge_commit}} -- <file>", "Edit nothing."):
            self.assertIn(needle, text)
        self.assertLess(len(text.encode("utf-8")), 8192)
        self.assertEqual(sorted(set(re.findall(r"\{\{([^}]+)\}\}", text))), sorted(SPECS["merge-review"]["in"]))

    def test_every_reentry_point_reaches_merge_pr_and_done_only_through_the_guarding_steps(self):
        documents = {path.stem: procedure_of(path.stem) for path in sorted(PROCEDURES.glob("*.json"))
                     if "steps" in json.loads(path.read_text("utf-8"))}
        self.assertEqual(guard_breaches(documents), [])

        def mutated(name: str, change) -> dict[str, dict]:
            copy_of = copy.deepcopy(documents)
            change(copy_of[name])
            return copy_of

        def step_of(document: dict, step: str) -> dict:
            return next(each for each in document["steps"] if each["id"] == step)

        def route(name: str, step: str, outcome: str, target: str, stop: dict | None = None):
            def change(document: dict) -> None:
                if stop is not None:
                    document["stops"][target] = stop
                step_of(document, step)["on"][outcome] = target
            return mutated(name, change)

        def unguarded(document: dict) -> None:
            step_of(document, "expect")["holds"] = "run"

        def unknown(document: dict) -> None:
            document["stops"]["w"] = {"need": "retry", "reenter": "nowhere"}

        def retargeted(name: str, step: str, member: str, value: str) -> dict[str, dict]:
            return mutated(name, lambda document: step_of(document, step).update({member: value}))

        def entered_at(name: str, step: str) -> dict[str, dict]:
            """The engine enters a procedure at its first step: move `step` to the front, every name and edge unchanged."""
            def change(document: dict) -> None:
                first = step_of(document, step)
                document["steps"] = [first, *(each for each in document["steps"] if each is not first)]
            return mutated(name, change)

        cases = {
            "landing runs another procedure": (retargeted("deliver", "landing", "procedure", "verify"), "deliver",
                                               "landing"),
            "the attempt runs another procedure": (retargeted("land", "attempt", "procedure", "verify"), "land",
                                                   "attempt"),
            "expect is not landing head": (retargeted("land-attempt", "expect", "subcommand", "pr-head"),
                                           "land-attempt", "landing head"),
            "prepare is not landing prepare": (retargeted("land-attempt", "prepare", "subcommand", "probe"),
                                               "land-attempt", "landing prepare"),
            "the attempt enters at settled": (entered_at("land-attempt", "settled"), "land-attempt",
                                              "at settled reaches done without prepare"),
            "land enters at waited": (entered_at("land", "waited"), "land",
                                      "at waited reaches done without the attempt's done"),
            "closing before landing": (route("deliver", "land-gate", "waiting", "x",
                                             {"need": "retry", "reenter": "closing"}), "deliver", "closing"),
            "release done": (route("land", "release", "land", "done"), "land", "release@land"),
            "release failure done": (route("land", "release", "unreleased", "done"), "land", "release@land"),
            "re-entry past prepare": (route("land-attempt", "renew", "error", "y",
                                            {"need": "retry", "reenter": "settled"}), "land-attempt", "settled"),
            "re-entry past expect": (route("land-attempt", "prepare", "error", "z",
                                           {"need": "retry", "reenter": "push"}), "land-attempt", "push"),
            "pinned past expect": (route("land-attempt", "pushed", "absent", "p",
                                         {"need": "retry", "reenter": "push", "pinned": True}), "land-attempt", "push"),
            "again past expect": (route("land-attempt", "pushed", "absent", "q",
                                        {"need": "retry", "reenter": "renew", "again": ["push"]}), "land-attempt", "push"),
            "expect refusal straight to merge-pr": (route("land-attempt", "expect", "unreviewed", "merge-pr"),
                                                    "land-attempt", "reaches merge-pr without expect"),
            "prepare refusal straight to done": (route("land-attempt", "prepare", "unreviewed", "done"),
                                                 "land-attempt", "reaches done without prepare"),
            "guard not live": (mutated("land-attempt", unguarded), "land-attempt", "expect"),
            "unknown re-entry": (mutated("deliver", unknown), "deliver", "nowhere"),
            "held past land-held": (route("deliver", "land-held", "held", "landing"), "deliver",
                                    "at land-held reaches landing"),
            "gate past land-held": (route("deliver", "land-gate", "free", "landing"), "deliver",
                                    "at land-gate reaches landing"),
            "held re-entry past land-held": (route("deliver", "land-held", "held", "h",
                                                   {"need": "retry", "reenter": "landing"}), "deliver",
                                             "at land-held reaches landing"),
            "held straight to the child": (route("deliver", "land-held", "held", "main-merge"), "deliver",
                                           "land-held held does not go to continue-sync"),
        }
        for label, (broken, name, start) in cases.items():
            with self.subTest(label):
                found = guard_breaches(broken)
                self.assertTrue([each for each in found if name in each and start in each], found)


class Parent:
    """The shipped `deliver` replayed over the events a route reports; the commands that read the record run for real, with
    the arguments the step's own `in` list names, over the git world and the delivery `holder`."""

    def __init__(self, case: Replayed, world: SyncWorld, holder: str, name: str = "deliver") -> None:
        self.case, self.world, self.holder, self.name = case, world, holder, name
        self.procedure, self.inputs = procedure_of(name), inputs_of(holder)
        self.events: list[dict] = []
        self.actions: list = []

    def replay(self) -> engine_core.Replay:
        replay = self.case.replay(self.name, self.inputs, self.events)
        self.actions.append(replay.action)
        return replay

    def report(self, *steps: tuple) -> engine_core.Replay:
        self.events += events_of(steps)
        return self.replay()

    def forward(self, verdict: str = "free") -> engine_core.Replay:
        """The walk from the start through the plan, the build and the verification and the look gate to `land-gate`."""
        synced = [("stack-sync-plan", "free", {"verdict": "free"})] if self.name == "default" else []
        return self.report(*opened(self.name, str(self.world.worktree)), *synced, ("plan-preflight", "clear", PREFLIGHT),
                           *PLANNED[self.name], ("verification", "done", ended("done")),  # `look-gate` is graded `unmarked` by the core
                           ("land-gate", verdict, {"verdict": verdict}))

    def verify_stop(self) -> None:
        """The run stopped `verify` after its verification, and the owner's continue of it."""
        self.events = stopped("deliver", self.world.worktree)
        self.continued()

    def continued(self) -> str:
        """The owner continues the stop; the step the run re-enters at."""
        point, _ = continue_at(self.procedure, self.inputs, self.events)
        return point.step

    def real(self, step: str) -> dict:
        action = self.replay().action
        self.case.assertEqual((type(action), action.step), (RunCommand, step))
        values = {"run.holder": self.holder, "run.issue": "7", "start.branch": self.world.BRANCH,
                  "start.worktree_path": str(self.world.worktree)}
        answer = self.world.run(step_argv(self.procedure, step, values))[1]
        self.report((step, answer["verdict"], answer))
        return answer

    def called(self, step: str) -> bool:
        action = self.replay().action
        return isinstance(action, RunCall) and action.step == step

    def never_landed(self) -> None:
        """No action of the replay reached the `landing` call or Done."""
        for action in self.actions:
            self.case.assertNotIsInstance(action, Done)
            self.case.assertFalse(isinstance(action, RunCall) and action.step == "landing", action)


class LandHeldCases:
    """The cases of the `land-held` gate and the land attempt's two guards; `MainMergeTest` runs them."""

    def settled(self) -> tuple[SyncWorld, str]:
        """A branch holding a hand-settled merge M of main (the base file, the branch's change to line 1 and main's to
        line 2, settled to both), and M."""
        world = SyncWorld(self)
        world.advance_main("shared.txt", "a\nb\n")
        world.worktree_git("fetch", "origin")
        world.worktree_git("rebase", "origin/main")
        world.commit("shared.txt", "A\nb\n", "own change")
        world.advance_main("shared.txt", "a\nB\n", message=MERGE_MESSAGE)
        world.worktree_git("fetch", "origin")
        MainMergeTest.merge_by_hand(world, "origin/main")
        return world, world.head()

    def plain(self) -> tuple[SyncWorld, str]:
        """A branch holding a plain `git merge --no-ff origin/main` made by hand, which no record names: P."""
        world = SyncWorld(self)
        world.advance_main("other.txt", "x\n")
        world.worktree_git("fetch", "origin")
        world.worktree_git("merge", "--no-ff", "--no-edit", "origin/main")
        return world, world.head()

    def landing_held(self, parent: Parent, merge: str, merged_first: bool = False) -> None:
        """The walk to `land-gate` `free`: the next action is `land-held`, which for real answers `held`; the next action is
        the real `continue-sync` (D29), which answers `held` too, and only then the `main-merge` call. With `merged_first`
        the stacked run's `land-gate` answered `merged` once before, and the walk was verified again to `free`."""
        parent.forward("merged" if merged_first else "free")
        if merged_first:
            parent.report(("verification", "done", ended("done")), ("land-gate", "free", {"verdict": "free"}))
        action = parent.replay().action
        self.assertEqual((type(action), action.step, action.subcommand), (RunCommand, "land-held", "main-held"))
        held = parent.real("land-held")
        self.assertEqual((held["verdict"], held["merge_commit"]), ("held", merge))
        action = parent.replay().action
        self.assertEqual((type(action), action.step), (RunCommand, "continue-sync"))  # never the `main-merge` call
        synced = parent.real("continue-sync")
        self.assertEqual((synced["verdict"], synced["merge_commit"]), ("held", merge))
        self.assertTrue(parent.called("main-merge"))

    def reviewed(self, world: SyncWorld, merge: str, name: str = "deliver", merged_first: bool = False) -> tuple[Parent, Route]:
        """A plain merge `merge` made outside the run: held at `land-held`, read, reviewed and accepted by the child
        (recorded as the run records it), the parent's sync `current`, and the walk back at `land-gate` `free`."""
        world.holder = holder = world.delivery()
        parent = Parent(self, world, holder, name)
        self.landing_held(parent, merge, merged_first)
        route = Route(self, world)
        route.cleared()
        prepared = route.real("prepare")
        self.assertEqual((prepared["verdict"], prepared["since"]), ("current", world.git("rev-parse", f"{merge}^1")))
        read = route.real("merge-of")
        self.assertEqual((read["verdict"], read["merge_commit"]), ("clean", merge))
        self.assertEqual(route.real("sides")["verdict"], "kept")
        route.report("merge-review", "pass", {"verdict": "pass", "findings": []})
        self.assertEqual(route.real("held")["verdict"], "kept")
        self.assertIsInstance(route.replay().action, Done)
        world.recorded(holder, ("merge-of", 1, "clean", route.results["merge-of"]),
                       ("sides", 1, "kept", route.results["sides"]),
                       ("merge-review", 1, "pass", {"verdict": "pass", "findings": []}),
                       ("held", 1, "kept", route.results["held"]))
        self.assertIsNone(main_merge.judge(world.worktree, holder, "HEAD", "main", fetch=False))
        parent.report(("main-merge", "done", ended("done")))
        self.assertEqual(parent.real("continue-sync")["verdict"], "current")
        parent.report(("verification", "done", ended("done")), ("land-gate", "free", {"verdict": "free"}))
        return parent, route

    def test_no_route_lands_a_merge_of_main_that_no_review_accepted(self):
        with self.subTest("main-merge exhausted"):
            world, merge = self.settled()
            parent = Parent(self, world, world.delivery())
            parent.verify_stop()
            for _ in range(2):
                parent.report(("continue-sync", "conflict", CONFLICT), ("main-merge", "done", ended("done")))
            action = parent.report(("continue-sync", "conflict", CONFLICT)).action
            self.assertEqual((type(action), action.step, action.subcommand), (RunCommand, "main-merge-gap", "main-conflict"))

            gap = parent.real("main-merge-gap")

            replay = parent.replay()
            self.assertEqual(replay.action, Stop("out-of-date", "owner-decision", "continue-sync"))
            self.assertEqual(replay.transitions[-1].step, "main-merge-gap")  # the stop names what that step stored
            for named in main_merge.standing_named(main_merge.Standing("unreviewed", merge, "unreviewed"), "main"):
                self.assertIn(named, gap["named"])
            parent.never_landed()
        for origin in ("setup", "claim-lost"):
            with self.subTest(f"{origin} re-entry"):
                world, merge = self.settled()
                parent = Parent(self, world, world.delivery())
                parent.verify_stop()
                parent.report(("continue-sync", "conflict", CONFLICT), ("main-merge", origin, ended(origin)))
                self.assertEqual(parent.replay().action, Stop(origin, "owner-decision", "start"))
                self.assertEqual(parent.continued(), "start")

                parent.forward()
                action = parent.replay().action
                self.assertEqual((type(action), action.step, action.subcommand), (RunCommand, "land-held", "main-held"))
                held = parent.real("land-held")

                self.assertEqual((held["verdict"], held["merge_commit"]), ("held", merge))
                action = parent.replay().action
                self.assertEqual((type(action), action.step), (RunCommand, "continue-sync"))  # D29, never the `main-merge` call
                synced = parent.real("continue-sync")
                self.assertEqual((synced["verdict"], synced["merge_commit"]), ("held", merge))
                self.assertTrue(parent.called("main-merge"))  # never the `landing` call
                parent.never_landed()
        with self.subTest("sync-review continue"):
            world, merge = self.settled()
            parent = Parent(self, world, world.delivery((merge, merge, "one-sided")))
            parent.verify_stop()
            parent.report(("continue-sync", "conflict", CONFLICT), ("main-merge", "sync-review", ended("sync-review")))
            self.assertEqual(parent.replay().action, Stop("sync-review", "owner-decision", "continue-sync"))
            self.assertEqual(parent.continued(), "continue-sync")

            answer = parent.real("continue-sync")

            self.assertEqual((answer["verdict"], answer["merge_commit"]), ("unreviewed", merge))
            self.assertEqual(parent.replay().action, Stop("out-of-date", "owner-decision", "continue-sync"))
            parent.never_landed()
        with self.subTest("main-merge child"):
            world, merge = self.settled()
            world.holder = holder = world.delivery((merge, merge, "one-sided"))
            route = Route(self, world)
            route.cleared()

            prepared = route.real("prepare")

            self.assertEqual((prepared["verdict"], prepared["named"]), ("unreviewed", land_tally.refusal_named(merge)))
            self.assertEqual(route.replay().action, Stop("out-of-date", "owner-decision", "preflight"))  # never `Done`
            parent = Parent(self, world, holder)
            parent.verify_stop()
            parent.report(("continue-sync", "conflict", CONFLICT), ("main-merge", "out-of-date", ended("out-of-date")))
            self.assertEqual(parent.replay().action, Stop("out-of-date", "owner-decision", "continue-sync"))
            parent.never_landed()
        with self.subTest("i, an imported merge"):
            world = SyncWorld(self)
            world.worktree_git("switch", "-c", "lane")
            world.advance_main("other.txt", "x\n")
            world.worktree_git("fetch", "origin")
            world.worktree_git("merge", "--no-ff", "--no-edit", "origin/main")
            lane = world.head()
            world.commit("slice.txt", "slice\n", "the slice")
            world.worktree_git("switch", world.BRANCH)
            world.worktree_git("merge", "--no-ff", "-m", "Merge slice 1 of issue 7", "lane")
            parent = Parent(self, world, world.delivery())
            parent.forward()

            answer = parent.real("land-held")

            self.assertEqual((answer["verdict"], answer["merge_commit"]), ("unreviewed", lane))
            self.assertEqual(answer["named"],
                             main_merge.standing_named(main_merge.Standing("unreviewed", lane, "imported"), "main"))
            self.assertEqual(parent.replay().action, Stop("sync-review", "owner-decision", "continue-sync"))
            parent.never_landed()
        with self.subTest("stacked, blocker landed"):
            world = SyncWorld(self)
            world.advance_main("shared.txt", "a\nb\n")
            world.worktree_git("fetch", "origin")
            world.worktree_git("rebase", "origin/main")
            world.commit("shared.txt", "A\nb\n", "own change")
            world.worktree_git("switch", "-c", "blocker", "origin/main")
            world.commit("shared.txt", "a\nB\n", "the blocker's change")
            world.worktree_git("switch", world.BRANCH)
            MainMergeTest.merge_by_hand(world, "blocker")  # the restack merge R, settled by hand
            clone = Path(world.world.home) / "main-clone"
            world.world.git(clone, "merge", "--no-ff", "-m", "Merge blocker", "blocker")
            world.world.git(clone, "push", "origin", "HEAD:refs/heads/main")  # the blocker lands
            world.worktree_git("fetch", "origin")
            holder = world.stacked(world.worktree_git("rev-parse", "blocker").stdout.strip())  # the head it stacked on
            parent = Parent(self, world, holder)
            parent.forward("landed")

            none = parent.real("land-held")

            self.assertEqual((none["verdict"], none["named"]), ("none", []))
            self.assertTrue(parent.called("landing"))
            world.advance_main("other.txt", "x\n")
            world.worktree_git("fetch", "origin")
            world.worktree_git("merge", "--no-ff", "--no-edit", "origin/main")  # a merge of main on top, made by hand
            top = world.head()
            second = Parent(self, world, holder)
            self.landing_held(second, top)
            second.never_landed()
        with self.subTest("plain merge made outside the run"):
            world, merge = self.plain()
            parent, route = self.reviewed(world, merge)
            self.assertEqual(parent.replay().action.step, "land-held")

            none = parent.real("land-held")

            self.assertEqual((none["verdict"], none["named"]), ("none", []))
            self.assertTrue(parent.called("landing"))

    def test_every_entry_holds_the_landing_at_land_held_for_a_merge_no_review_accepted(self):
        for name in ("deliver", "default", "outline"):
            with self.subTest(procedure=name):
                world, merge = self.plain()
                parent = Parent(self, world, world.delivery(), name)

                self.landing_held(parent, merge)

                parent.never_landed()

    def test_a_merge_held_at_land_held_is_reviewed_and_returns_through_land_held_to_landing(self):
        world, merge = self.plain()
        parent, _ = self.reviewed(world, merge)

        replay = parent.replay()

        self.assertEqual(replay.action.step, "land-held")  # the second visit is not `exhausted`
        self.assertEqual(edges_of(replay)[-2:], [("look-gate", "unmarked"), ("land-gate", "free")])  # graded by the core
        edges = edges_of(replay)
        self.assertEqual(edges.count(("land-held", "held")), 1)
        at = edges.index(("land-held", "held"))
        self.assertEqual(edges[at:at + 3], [("land-held", "held"), ("continue-sync", "held"), ("main-merge", "done")])
        for step in ("land-held", "continue-sync", "look-gate"):
            self.assertNotIn((step, "exhausted"), edges)
        self.assertEqual(parent.real("land-held")["verdict"], "none")
        self.assertTrue(parent.called("landing"))

    def test_a_held_merge_approved_after_a_land_gate_merge_is_verified_again_and_reaches_land_held_in_every_entry(self):
        for name in ("deliver", "default", "outline"):
            with self.subTest(procedure=name):
                world, merge = self.plain()
                parent, _ = self.reviewed(world, merge, name, merged_first=True)

                replay = parent.replay()

                self.assertEqual(replay.action.step, "land-held")  # not `awaiting-look`: the gate has the budget of its own loop
                edges = edges_of(replay)
                self.assertEqual(edges.count(("look-gate", "unmarked")), 3)
                self.assertNotIn(("look-gate", "exhausted"), edges)
                self.assertEqual(edges.count(("verification", "done")), 3)
                self.assertEqual(parent.real("land-held")["verdict"], "none")
                self.assertTrue(parent.called("landing"))
                spec = {each["id"]: each for each in procedure_of(name)["steps"]}
                self.assertGreaterEqual(spec["look-gate"]["max_visits"], spec["verification"]["max_visits"])

    def test_the_land_attempt_reaches_merge_pr_and_done_only_through_prepare_and_expect(self):
        def reach(document: dict, start: str, removed: str = "") -> set[str]:
            graph = {each["id"]: set(each["on"].values()) for each in document["steps"] if each["id"] != removed}
            seen, todo = {start}, [start]
            while todo:
                for target in graph.get(todo.pop(), ()):
                    if target not in seen and target != removed:
                        seen.add(target)
                        todo.append(target)
            return seen

        def problems(document: dict) -> list[str]:
            by_id = {each["id"]: each for each in document["steps"]}
            found = [f"{step} is reachable without {guard}" for step, guard in
                     (("merge-pr", "expect"), ("merge-pr", "head"), ("done", "prepare")) if step in reach(document, "renew", guard)]
            found += [f"{step} does not hold expect.head" for step in ("merge-pr", "head")
                      if "expect.head" not in by_id[step]["in"]]
            return found

        attempt = procedure_of("land-attempt")
        self.assertIn("merge-pr", reach(attempt, "renew"))
        self.assertIn("done", reach(attempt, "renew"))
        self.assertEqual(problems(attempt), [])
        copy_of = copy.deepcopy(attempt)
        merge_pr = next(each for each in copy_of["steps"] if each["id"] == "merge-pr")
        merge_pr["in"] = ["prepare.head" if path == "expect.head" else path for path in merge_pr["in"]]
        self.assertEqual(problems(copy_of), ["merge-pr does not hold expect.head"])

    def test_every_stop_of_the_main_merge_route_reenters_the_sync_or_setup(self):
        for name in ("deliver", "default", "outline"):
            with self.subTest(procedure=name):
                document = procedure_of(name)
                by_id = {each["id"]: each for each in document["steps"]}
                for step in ("main-merge", "main-merge-gap", "land-held", "continue-sync"):
                    for outcome, target in by_id[step]["on"].items():
                        if target in document["stops"]:
                            self.assertIn(document["stops"][target]["reenter"],
                                          ("continue-sync", "criteria", "start", "verification"), (step, outcome, target))


class MainMergeTest(ChildCases, LandHeldCases, Replayed):
    """Every case of the merge-of-main route: the child's, the `land-held` gate's and the land attempt's guards."""


class LandAttemptRouteTest(LedgerMaker, unittest.TestCase):
    """The land attempt stops `sync-review` on a merge of main no review accepted, at `prepare` and at `expect`."""

    def landing_world(self, shape: str = "tip", based: bool = False) -> tuple[LandingWorld, Path, str, str]:
        """The branch and main change one file; the branch's HEAD then settles a conflict with main by hand: `tip` a merge
        of main's tip, `side` a merge of a branch made from main's tip, `squash` a squash of main (its line kept), `person`
        no merge at all but a commit the run did not make. With `based` the delivery's setup recorded its base and a
        session of the run recorded the branch's own commit, so the judge proves every commit from the ledger."""
        land = LandingWorld(self, fixtures=FIXTURES)
        worktree = land.worktree()
        git = land.world.git
        start = git(worktree, "rev-parse", "HEAD").strip()
        land.commit_files(worktree, {"shared.txt": "branch\n"}, "the branch's side")
        own = git(worktree, "rev-parse", "HEAD").strip()
        if shape == "person":
            land.commit_files(worktree, {"person.txt": "by hand\n"}, "a person's commit")
        else:
            publish(land, "shared.txt", "main\n")
            git(worktree, "fetch", "--quiet", "origin")
            if shape == "side":
                git(worktree, "switch", "--quiet", "-c", "side", "origin/main")
                land.commit_files(worktree, {"side.txt": "side\n"}, "a side commit")
                git(worktree, "switch", "--quiet", land.issue_branch)
            with self.assertRaises(subprocess.CalledProcessError):
                git(worktree, *(("merge", "--squash", "origin/main") if shape == "squash" else
                                ("merge", "--no-edit", "side" if shape == "side" else "origin/main")))
            (worktree / "shared.txt").write_text("branch\nmain\n" if shape == "squash" else "both\n", encoding="utf-8")
            git(worktree, "add", "shared.txt")
            if shape == "squash":
                land.commit_files(worktree, {}, "squash")
            else:
                git(worktree, "commit", "--quiet", "--no-edit")
        merge = git(worktree, "rev-parse", "HEAD").strip()
        with mock.patch.dict(os.environ, land.env):  # the verified tree of HEAD, so `prepare` is `ready` but for the merge
            status, verified = verified_tree.run(worktree)
        self.assertEqual((status, verified["verdict"]), (0, "passed"), verified)
        self.use_home(Path(land.env["HOME"]))
        self.runs = self.delivery()  # a case records into the first attempt, `self.runs[2]`
        if based:
            root = self.runs[0]
            setup = self.run_of("setup", parent=root)
            self.call(root, setup, 3)
            self.visit(setup, "worktree", 1, "made", {"verdict": "made", "worktree": str(worktree), "base_sha": start,
                                                      "head": start, "branch": land.issue_branch, "status": "", "detail": ""})
            built = self.run_of("direct", parent=root)
            self.call(root, built, 4)
            self.visit(built, "implement", 1, "done", {"status": "done", "start_head": start, "commit": own, "notes": "",
                                                       "tests": []})
        return land, worktree, merge, f"host-a/{self.runs[0].name}"

    @staticmethod
    def values(land: LandingWorld, holder: str, worktree: Path) -> dict:
        return {"run.repo_root": str(land.fixture.root), "run.issue": LAND_ISSUE, "run.repo": LAND_SLUG,
                "run.holder": holder, "prepare.worktree_path": str(worktree)}

    def walked(self, *steps: tuple) -> engine_core.Replay:
        replay = engine_core.replay(document("land-attempt"), HOLDER, events_of(steps))
        self.assertNotIn("merge-pr", [step for step, _ in edges_of(replay)])
        self.assertFalse(isinstance(replay.action, (Done, RunCommand)) and
                         getattr(replay.action, "step", "") == "merge-pr")
        return replay

    def fix_over(self, land: LandingWorld, worktree: Path, merge: str, shape: str) -> str:
        """The fix commit a merge fix reports over the reviewed `merge`: `hand` a hand merge of main's new commit and then
        one commit, `two` two commits."""
        git = land.world.git
        if shape == "hand":
            publish(land, "other.txt", "later\n")
            git(worktree, "fetch", "--quiet", "origin")
            git(worktree, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "merge", "--quiet", "--no-ff",
                "--no-edit", "origin/main")
            self.hand = git(worktree, "rev-parse", "HEAD").strip()
        else:
            land.commit_files(worktree, {"first.txt": "first\n"}, "the first commit")
        land.commit_files(worktree, {"fix.txt": "fix\n"}, "the fix")
        return git(worktree, "rev-parse", "HEAD").strip()

    @staticmethod
    def judged(land: LandingWorld, worktree: Path, holder: str, runs_root: Path):
        """The merge judge's standing of the worktree's HEAD, under the world's environment (its git, not the caller's)."""
        with mock.patch.dict(os.environ, land.env):
            return main_merge.judge(worktree, holder, "HEAD", "main", fetch=False, root=runs_root)

    def record_fix(self, merge: str, fix: str, verdict: str, document_name: str = "land-attempt") -> str:
        """The first attempt's record of a review of `merge`, its one finding, its fix `fix` and the answered `verdict`;
        for the shipped land attempt the step the verdict routes to, with the re-review recorded when it is reached."""
        attempt = self.runs[2]
        finding = {"severity": "important", "file": "a.py:1", "failing_input": "f('')", "summary": "s", "kind": "other"}
        self.visit(attempt, "merge-of", 1, "review", {"verdict": "review", "merge_commit": merge, "head": merge})
        self.visit(attempt, "merge-review", 1, "findings", {"verdict": "findings", "findings": [finding]})
        self.visit(attempt, "merge-fixes", 1, "fix", {"verdict": "fix"})
        self.visit(attempt, "merge-fix", 1, "done", {"status": "done", "start_head": merge, "commit": fix,
                                                     "tests": ["t"], "notes": "n", "declines": []})
        self.visit(attempt, "merge-fixed", 1, verdict, {"verdict": verdict})
        by_id = {each["id"]: each for each in document(document_name)["steps"]}
        target = by_id["merge-fixed"]["on"][verdict]
        if target == "merge-rereview":
            self.visit(attempt, "merge-rereview", 1, "pass", {"verdict": "pass", "findings": []})
        return target

    def test_a_merge_fix_over_a_hand_merge_of_main_is_refused_at_merge_fixed_and_accepts_no_range(self):
        runs_root = Path()
        for name in ("land-attempt", "look"):
            for listing in ("shipped", "retained"):
                for shape in ("hand", "two"):
                    with self.subTest(name, listing=listing, shape=shape):
                        land, worktree, merge, holder = self.landing_world()
                        runs_root = Path(land.env["HOME"]) / ".agents" / "state" / "engine" / "runs"
                        fix = self.fix_over(land, worktree, merge, shape)
                        procedure = copy.deepcopy(document(name))
                        if listing == "retained":  # the copy a continued run keeps, whose list names no worktree
                            step = next(each for each in procedure["steps"] if each["id"] == "merge-fixed")
                            step["in"] = [path for path in step["in"] if path != "prepare.worktree_path"]
                        values = {**self.values(land, holder, worktree), "merge-fix.status": "done",
                                  "merge-fix.start_head": merge, "merge-fix.commit": fix,
                                  "merge-fix.tests": ["python3 -m unittest"], "merge-fix.notes": "n",
                                  "merge-of.head": merge}

                        code, answer = land.call(*step_argv(procedure, "merge-fixed", values))

                        self.assertEqual((code, answer["verdict"]), (0, "not-done"))
                        if (name, listing, shape) != ("land-attempt", "shipped", "hand"):
                            continue
                        target = self.record_fix(merge, fix, answer["verdict"])
                        self.assertEqual(target, "sync-fix")
                        self.assertIn("sync-fix", document("land-attempt")["stops"])
                        self.assertEqual(land_tally.merge_reviews(holder, runs_root).accepted, [])
                        self.assertEqual(self.judged(land, worktree, holder, runs_root),
                                         main_merge.Standing("refused", merge, "refused"))
        with self.subTest("already settled"):
            land, worktree, merge, holder = self.landing_world()
            runs_root = Path(land.env["HOME"]) / ".agents" / "state" / "engine" / "runs"
            fix = self.fix_over(land, worktree, merge, "hand")
            self.assertEqual(self.record_fix(merge, fix, "committed"), "merge-rereview")  # as an old run recorded it

            self.assertEqual(land_tally.merge_reviews(holder, runs_root).accepted, [(merge, fix)])
            self.assertEqual(self.judged(land, worktree, holder, runs_root),
                             main_merge.Standing("unreviewed", self.hand, "unreviewed"))

    def test_the_land_attempt_stops_sync_review_at_prepare_for_a_merge_of_main_in_a_hidden_shape(self):
        for shape, reason in (("side", "unrecorded"), ("squash", "unrecorded"), ("person", "unrecorded")):
            with self.subTest(shape):
                land, worktree, head, holder = self.landing_world(shape, based=True)
                code, prepared = land.call(*step_argv(document("land-attempt"), "prepare",
                                                      self.values(land, holder, worktree)))

                self.assertEqual((code, prepared["verdict"], prepared.get("merge_commit"), prepared.get("reason")),
                                 (0, "unreviewed", head, reason))
                self.assertEqual(self.walked(("renew", "renewed"), ("prepare", "unreviewed", prepared)).action,
                                 Stop("sync-review", "owner-decision", "renew"))

    def test_a_commit_the_run_did_not_record_lands_only_after_a_main_merge_review_accepted_it(self):
        for shape in ("person", "squash"):  # a person's commit, a hand squash of main
            with self.subTest(shape):
                land, worktree, head, holder = self.landing_world(shape, based=True)
                values = self.values(land, holder, worktree)
                for step in ("prepare", "expect"):
                    code, answer = land.call(*step_argv(document("land-attempt"), step, values))
                    self.assertEqual((code, answer["verdict"], answer["merge_commit"], answer["reason"]),
                                     (0, "unreviewed", head, "unrecorded"), step)

                review = self.run_of("main-merge", parent=self.runs[0])  # the child `integration-sync`'s `held` calls
                self.call(self.runs[0], review, 5)
                self.visit(review, "merge-of", 1, "review", {"verdict": "review", "merge_commit": head, "head": head})
                self.visit(review, "held", 1, "kept", {"verdict": "kept", "files": [], "named": []})

                for step, verdict in (("prepare", "ready"), ("expect", "clean")):
                    code, answer = land.call(*step_argv(document("land-attempt"), step, values))
                    self.assertEqual((code, answer["verdict"]), (0, verdict), step)

    def test_the_land_attempt_stops_sync_review_at_prepare_and_at_expect_for_a_merge_no_review_accepted(self):
        stop = Stop("sync-review", "owner-decision", "renew")
        with self.subTest("prepare"):
            land, worktree, merge, holder = self.landing_world()
            code, prepared = land.call(*step_argv(document("land-attempt"), "prepare", self.values(land, holder, worktree)))

            self.assertEqual((code, prepared["verdict"], prepared["merge_commit"]), (0, "unreviewed", merge))
            self.assertEqual(self.walked(("renew", "renewed"), ("prepare", "unreviewed", prepared)).action, stop)
        with self.subTest("expect"):
            land, worktree, merge, holder = self.landing_world()
            ready = {"worktree_path": str(worktree), "branch": land.issue_branch, "integration_branch": "main",
                     "head": merge}
            code, headed = land.call(*step_argv(document("land-attempt"), "expect", self.values(land, holder, worktree)))

            self.assertEqual((code, headed["verdict"], headed["merge_commit"]), (0, "unreviewed", merge))
            self.assertEqual(self.walked(("renew", "renewed"), ("prepare", "ready", ready), ("settled", "unmerged"),
                                         ("expect", "unreviewed", headed)).action, stop)
        with self.subTest("main took the branch head with --no-ff"):
            land, worktree, merge, holder = self.landing_world()
            git = land.world.git
            git(worktree, "push", "--quiet", "origin", f"{merge}:refs/heads/side")
            clone = land.world.tmp / "taker"
            git(land.world.tmp, "clone", "--quiet", "--branch", "main",
                git(land.fixture.root, "remote", "get-url", "origin").strip(), str(clone))
            git(clone, "merge", "--quiet", "--no-ff", "-m", "take the branch", "origin/side")
            git(clone, "push", "--quiet", "origin", "HEAD:refs/heads/main")
            git(worktree, "push", "--quiet", "origin", ":refs/heads/side")
            code, prepared = land.call(*step_argv(document("land-attempt"), "prepare", self.values(land, holder, worktree)))

            self.assertEqual((code, prepared["verdict"], prepared["merge_commit"]), (0, "unreviewed", merge))
            self.assertNotEqual(prepared["verdict"], "synced")
            self.assertEqual(self.walked(("renew", "renewed"), ("prepare", "unreviewed", prepared)).action, stop)


if __name__ == "__main__":
    unittest.main()
