"""Step tests of the continue of a run stopped at a verification stop (`verify`, `verify-unrelated`, `verify-fix`,
`verify-fix-review`) or at a refused merge review's stop (`sync-review`, `sync-fix`, issue 2389): the stop re-enters `continue-sync`, which runs `issue-setup integration-sync` over the worktree before
the checks run again. A branch behind the integration branch takes it in (`merged`) and goes to `verification`; a branch that
holds it (`current`) goes to `verification` with no commit; a stacked run goes to `stack-sync-verify`, its blocker's sync; a
merge that conflicts (`conflict`) is handed to the `main-merge` child, which returns to the sync, and a third conflict stops
`out-of-date`; a sync that errors or is refused stops `out-of-date`, which re-enters `continue-sync` and whose card names the
gap.

`engine_core.reentry` says where the continue re-enters; the continued run is replayed over the shipped `deliver`, `default`
and `outline` procedures; the command is built from the step's own `in` list and run in process over a git world with a local
origin (`SyncWorld`). The sync command's own answers are `tests/test_issue_setup_integration_sync.py`'s."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import engine_core, engine_ledger, engine_rounds
from agent_tools.delivery.engine_core import RunCall, RunCommand, Stop
from tests.engine_look_support import edges_of, ended, events_of, step_argv
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.land_ledger_support import LedgerMaker
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.integration_sync_world import SyncWorld
from tests.test_engine_verify_checks_continue import BODY, PLANNED, PREFLIGHT

TIER = "integration"  # the sync command runs git over a fixture repository with a local origin

setUpModule = install_platform_manifest_in_environ

NAMES = ("deliver", "default", "outline")
STEPS = StepCoverage(PROCEDURES, NAMES, only=tuple(f"{name}.{step}" for name in NAMES
                                                   for step in ("continue-sync", "main-merge", "main-merge-held",
                                                                "main-merge-gap")))
STEP = {"id": "continue-sync", "stage": "verifying", "kind": "command", "command": "issue-setup",
        "subcommand": "integration-sync", "holds": "run", "max_visits": 4,
        "mutates": True, "check": {"command": "issue-setup", "subcommand": "integration-sync"},
        "in": ["run.holder", "run.issue", "start.branch", "start.worktree_path"],
        "on": {"stacked": "stack-sync-verify", "current": "verification", "merged": "verification", "behind": "out-of-date",
               "unreviewed": "out-of-date", "held": "main-merge", "conflict": "main-merge", "error": "out-of-date",
               "refused": "out-of-date", "exhausted": "out-of-date"}}
MAIN_MERGE = {"id": "main-merge", "stage": "verifying", "kind": "call", "procedure": "main-merge", "holds": "run",
              "max_visits": 2,
              "on": {"done": "continue-sync", "setup": "setup", "claim-lost": "claim-lost", "out-of-date": "main-merge-unsettled",
                     "sync-review": "main-merge-review", "exhausted": "main-merge-held"}}
MAIN_MERGE_HELD = {"id": "main-merge-held", "stage": "verifying", "kind": "command", "command": "issue-setup",
                   "subcommand": "main-held", "holds": "run",
                   "in": ["start.worktree_path", "start.branch", "continue-sync.tip", "run.holder"],
                   "on": {"held": "main-merge-refused", "none": "main-merge-gap", "error": "main-merge-gap",
                          "refused": "main-merge-gap", "exhausted": "main-merge-gap"}}
MAIN_MERGE_GAP = {"id": "main-merge-gap", "stage": "verifying", "kind": "command", "command": "issue-setup",
                  "subcommand": "main-conflict", "holds": "run",
                  "in": ["start.worktree_path", "start.branch", "continue-sync.tip", "run.holder"],
                  "on": {"conflict": "out-of-date", "clean": "out-of-date", "resolved": "out-of-date", "current": "out-of-date",
                         "unreviewed": "out-of-date", "error": "out-of-date", "refused": "out-of-date",
                         "exhausted": "out-of-date"}}
CONFLICT = {"verdict": "conflict", "behind": 1, "files": ["shared.txt"], "tip": "1" * 40, "detail": "d", "named": []}
VERIFY_STOPS = ("verify", "verify-unrelated", "verify-fix", "verify-fix-review")
MERGE_STOPS = ("sync-review", "sync-fix")
LOOK_STOPS = ("look", "look-approve", "look-fix", "look-fix-review")
KEPT_STOPS = {"land": "owner-decision", "head-moved": "owner-decision",
              "land-contended": "retry", "main-red": "retry", "sync-contention": "retry", "sync": "owner-decision"}
MERGED = {"verdict": "merged", "head": "0" * 40, "behind": 2, "detail": "merged origin/main"}


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], ContinueSyncTest)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], ContinueSyncTest)


def procedure_of(name: str) -> dict:
    return json.loads((PROCEDURES / f"{name}.json").read_text("utf-8"))


def inputs_of(holder: str) -> dict:
    return {"holder": holder, "issue": "7", "repo": "o/r", "repo_root": "/r", "answers": []}


def opened(name: str, worktree: str) -> list[tuple]:
    start = ("start", "done", ended("done", details="d", merged_refs=[], branch="issue-7-the-change", worktree_path=worktree))
    issue = ("issue", "read", {"body": BODY, "marked": False, "lane_paths": {}})
    return [start, issue] if name == "deliver" else [("criteria", "clear"), start, issue]


def stopped(name: str, worktree) -> list[dict]:
    """A delivery of `name` stopped at `verify` after its verification."""
    synced = [("stack-sync-plan", "free", {"verdict": "free"})] if name == "default" else []
    return events_of([*opened(name, str(worktree)), *synced, ("plan-preflight", "clear", PREFLIGHT), *PLANNED[name],
                      ("verification", "verify", ended("verify"))])


def landed_stop(name: str, worktree, stop: str) -> list[dict]:
    """A delivery of `name` whose landing stopped `stop` after its verification and its landing gate."""
    synced = [("stack-sync-plan", "free", {"verdict": "free"})] if name == "default" else []
    return events_of([*opened(name, str(worktree)), *synced, ("plan-preflight", "clear", PREFLIGHT), *PLANNED[name],
                      ("verification", "done", ended("done")), ("land-gate", "free", {"verdict": "free"}),
                      ("landing", stop, ended(stop))])


def continue_at(procedure: dict, inputs: dict, events: list[dict]) -> tuple[engine_core.Reentry, object]:
    """Continue the run: where it re-enters, and the action after the `continued` event is appended to `events`."""
    point = engine_core.reentry(procedure, inputs, events, None)
    events.append({"type": "continued", "step": point.step, "visit": point.visit})
    return point, engine_core.replay(procedure, inputs, events).action


class ContinueSyncTest(LedgerMaker, unittest.TestCase):
    def run(self, result=None):
        STEPS.select(self.id())  # the runner runs only the tests it selected: select on the coverage of this module
        return super().run(result)

    def continued(self, name: str, world: SyncWorld, holder: str):
        """(procedure, inputs, events, the action) after a continue of the `verify` stop of `name`."""
        procedure, inputs, events = procedure_of(name), inputs_of(holder), stopped(name, world.worktree)
        self.assertEqual(engine_core.replay(procedure, inputs, events).action, Stop("verify", "owner-decision", "continue-sync"))
        point, action = continue_at(procedure, inputs, events)
        self.assertEqual((point.step, point.visit, point.stale), ("continue-sync", None, ()))
        return procedure, inputs, events, action

    def answered(self, name: str, procedure: dict, inputs: dict, events: list[dict], answer: dict) -> engine_core.Replay:
        events += events_of([("continue-sync", answer["verdict"], answer)])
        replay = engine_core.replay(procedure, inputs, events)
        self.addCleanup(lambda: STEPS.record({(name, step) for step, _ in edges_of(replay)}))
        return replay

    def run_sync(self, world: SyncWorld, procedure: dict, action, holder: str) -> tuple[int, dict]:
        self.assertIsInstance(action, RunCommand)
        self.assertEqual((action.step, action.command, action.subcommand), ("continue-sync", "issue-setup", "integration-sync"))
        values = {"run.holder": holder, "run.issue": "7", "start.branch": world.BRANCH,
                  "start.worktree_path": str(world.worktree)}
        return world.run(step_argv(procedure, "continue-sync", values))

    def each(self, world: SyncWorld, holder: str):
        """Per name of the entries: its continue, with the command run once (on the first name) and its answer reused."""
        answer = None
        for name in NAMES:
            with self.subTest(procedure=name):
                procedure, inputs, events, action = self.continued(name, world, holder)
                if answer is None:
                    answer = self.run_sync(world, procedure, action, holder)
                else:
                    self.assertEqual(action.step, "continue-sync")
                yield name, procedure, inputs, events, answer

    def assertCalls(self, replay: engine_core.Replay, step: str) -> None:
        self.assertIsInstance(replay.action, RunCall)
        self.assertEqual(replay.action.step, step)

    def test_a_run_continued_at_its_verify_stop_merges_a_main_that_is_ahead_before_its_checks(self):
        world = SyncWorld(self)
        tip = world.advance_main("main.txt", "main", commits=2)

        for name, procedure, inputs, events, (code, answer) in self.each(world, world.unstacked):
            replay = self.answered(name, procedure, inputs, events, answer)

            self.assertEqual((code, answer["verdict"], answer["behind"]), (0, "merged", 2))
            self.assertEqual(world.worktree_git("merge-base", "--is-ancestor", tip, "HEAD", check=False).returncode, 0)
            self.assertCalls(replay, "verification")
            self.assertEqual(edges_of(replay)[-1], ("continue-sync", "merged"))

    def test_a_continue_after_a_refused_merge_review_stops_out_of_date_naming_the_merge_and_never_lands(self):
        world = SyncWorld(self)
        merge = world.merged_main()
        world.advance_main("later.txt", "later")  # main moves on, so a sync that ran would merge it
        holder = world.refused(merge)
        result = None
        for stop in MERGE_STOPS:
            for name in NAMES:
                with self.subTest(stop=stop, procedure=name):
                    procedure, inputs = procedure_of(name), inputs_of(holder)
                    events = landed_stop(name, world.worktree, stop)
                    self.assertEqual(engine_core.replay(procedure, inputs, events).action,
                                     Stop(stop, "owner-decision", "continue-sync"))
                    point, action = continue_at(procedure, inputs, events)
                    self.assertEqual((point.step, point.visit, point.stale), ("continue-sync", None, ()))
                    if result is None:
                        result = self.run_sync(world, procedure, action, holder)
                    code, answer = result
                    replay = self.answered(name, procedure, inputs, events, answer)

                    self.assertEqual((code, answer["verdict"], answer["merge_commit"]), (0, "unreviewed", merge))
                    self.assertEqual(world.head(), merge)
                    self.assertEqual(replay.action, Stop("out-of-date", "owner-decision", "continue-sync"))
                    self.assertEqual(edges_of(replay)[-1], ("continue-sync", "unreviewed"))
                    self.assertIn(merge, engine_rounds.named_sentence(answer["named"]))

    def test_each_verification_and_refused_merge_stop_and_only_those_reenter_the_sync(self):
        for name in NAMES:
            with self.subTest(procedure=name):
                document = procedure_of(name)
                stops, steps = document["stops"], [each["id"] for each in document["steps"]]
                for stop in (*VERIFY_STOPS, *MERGE_STOPS):
                    self.assertEqual(stops[stop], {"need": "owner-decision", "reenter": "continue-sync"}, stop)
                self.assertEqual(stops["out-of-date"],
                                 {"need": "owner-decision", "reenter": "continue-sync", "answerable": False})
                for stop, need in KEPT_STOPS.items():
                    state = {"answerable": False} if stop in ("land", "head-moved") else {}
                    self.assertEqual(stops[stop], {"need": need, "reenter": "verification", **state}, stop)
                for stop in LOOK_STOPS:
                    self.assertEqual(stops[stop], {"need": "owner-decision", "reenter": "looking"}, stop)
                by_id = {each["id"]: each for each in document["steps"]}
                self.assertEqual(by_id["continue-sync"], STEP)
                # the engine renews the claim, enforced, before a pending mutating step of a procedure with a keep-alive
                self.assertTrue(by_id["continue-sync"]["mutates"] is True and "keep_alive" in document)
                self.assertEqual(by_id["main-merge"], MAIN_MERGE)
                self.assertEqual(by_id["main-merge-held"], MAIN_MERGE_HELD)
                self.assertEqual(by_id["main-merge-gap"], MAIN_MERGE_GAP)
                self.assertEqual(stops["main-merge-refused"],
                                 {"need": "owner-decision", "reenter": "main-merge", "answerable": False})
                self.assertEqual(stops["main-merge-review"],
                                 {"need": "owner-decision", "reenter": "main-merge", "answerable": False})
                self.assertEqual(stops["main-merge-unsettled"],
                                 {"need": "owner-decision", "reenter": "main-merge", "answerable": False})
                self.assertEqual(steps.index("resync-verify") + 1, steps.index("main-merge"))
                self.assertEqual(steps.index("continue-sync") + 1, steps.index("stack-sync-verify"))
                self.assertEqual(by_id["verification"]["max_visits"], 4)

    def test_a_continue_whose_merge_conflicts_hands_the_merge_to_main_merge(self):
        world = SyncWorld(self)
        before = world.commit("shared.txt", "own\n", "own change")
        world.advance_main("shared.txt", "main")

        for name, procedure, inputs, events, (code, answer) in self.each(world, world.unstacked):
            replay = self.answered(name, procedure, inputs, events, answer)

            self.assertEqual((answer["verdict"], answer["behind"], answer["files"]), ("conflict", 1, ["shared.txt"]))
            self.assertRegex(answer["tip"], r"^[0-9a-f]{40}$")
            self.assertEqual(world.head(), before)
            self.assertCalls(replay, "main-merge")
            self.assertEqual(replay.action.procedure, "main-merge")

    def test_a_resolved_conflict_returns_to_the_sync_and_a_third_conflict_stops_out_of_date(self):
        for name in NAMES:
            with self.subTest(procedure=name):
                procedure, inputs = procedure_of(name), inputs_of("host-a/7-unstacked")
                events = stopped(name, "/w")
                continue_at(procedure, inputs, events)
                for _ in range(2):
                    events += events_of([("continue-sync", "conflict", CONFLICT), ("main-merge", "done", ended("done"))])
                    self.assertEqual(engine_core.replay(procedure, inputs, events).action.step, "continue-sync")
                events += events_of([("continue-sync", "conflict", CONFLICT)])
                replay = engine_core.replay(procedure, inputs, events)
                self.addCleanup(lambda replay=replay, name=name: STEPS.record({(name, step) for step, _ in edges_of(replay)}))

                self.assertEqual(edges_of(replay)[-1], ("main-merge", "exhausted"))
                self.assertEqual(edges_of(replay).count(("main-merge", "done")), 2)
                self.assertIsInstance(replay.action, RunCommand)  # a merge no review passed is looked for, then the conflict read
                self.assertEqual((replay.action.step, replay.action.subcommand), ("main-merge-held", "main-held"))
                events += events_of([("main-merge-held", "none", {"verdict": "none", "named": []})])
                replay = engine_core.replay(procedure, inputs, events)
                self.assertEqual((replay.action.step, replay.action.subcommand), ("main-merge-gap", "main-conflict"))
                events += events_of([("main-merge-gap", "conflict", {**CONFLICT, "named": []})])
                stopped_at = engine_core.replay(procedure, inputs, events)
                self.addCleanup(lambda replay=stopped_at, name=name: STEPS.record({(name, step) for step, _ in edges_of(replay)}))
                self.assertEqual(stopped_at.action, Stop("out-of-date", "owner-decision", "continue-sync"))

    def test_a_third_conflict_stops_out_of_date_naming_the_files_that_conflict(self):
        self.use_home(Path(self.enterContext(tempfile.TemporaryDirectory())))
        world = SyncWorld(self)
        world.commit("shared.txt", "own\n", "own change")
        world.advance_main("shared.txt", "main")
        procedure, inputs = procedure_of("deliver"), inputs_of(world.unstacked)
        events = stopped("deliver", world.worktree)
        continue_at(procedure, inputs, events)
        for _ in range(2):
            events += events_of([("continue-sync", "conflict", CONFLICT), ("main-merge", "done", ended("done"))])
        third = self.run_sync(world, procedure, engine_core.replay(procedure, inputs, events).action, world.unstacked)[1]
        events += events_of([("continue-sync", "conflict", third)])
        action = engine_core.replay(procedure, inputs, events).action
        self.assertEqual((action.step, action.subcommand), ("main-merge-held", "main-held"))
        values = {"start.worktree_path": str(world.worktree), "start.branch": world.BRANCH, "continue-sync.tip": third["tip"],
                  "run.holder": world.unstacked}
        looked = world.run(step_argv(procedure, "main-merge-held", values))[1]
        self.assertEqual((looked["verdict"], looked["named"]), ("none", []))  # no merge of main is on the branch
        events += events_of([("main-merge-held", looked["verdict"], looked)])
        action = engine_core.replay(procedure, inputs, events).action
        self.assertEqual((action.step, action.subcommand), ("main-merge-gap", "main-conflict"))
        gap = world.run(step_argv(procedure, "main-merge-gap", values))[1]
        events += events_of([("main-merge-gap", gap["verdict"], gap)])
        replay = engine_core.replay(procedure, inputs, events)
        self.addCleanup(lambda: STEPS.record({("deliver", step) for step, _ in edges_of(replay)}))

        self.assertEqual((third["verdict"], gap["verdict"], gap["files"], gap["tip"]), ("conflict", "conflict", ["shared.txt"], third["tip"]))
        self.assertEqual(replay.action, Stop("out-of-date", "owner-decision", "continue-sync"))
        self.assertEqual(edges_of(replay)[-3:],
                         [("main-merge", "exhausted"), ("main-merge-held", "none"), ("main-merge-gap", "conflict")])
        run = self.run_of("deliver")  # the stop's card is read from the ledger: the stored result and the stop transition
        self.visit(run, "main-merge-gap", replay.transitions[-1].visit, gap["verdict"], gap)
        named = engine_rounds.stop_names(run, engine_ledger.replay(run / "events.jsonl"), replay.transitions[-1])
        self.assertEqual(named, gap["named"])
        self.assertIn("shared.txt restates a file that conflicts with origin/main", engine_rounds.named_sentence(named))

    def refused_resolution(self, main_moves_to: str | None) -> tuple[SyncWorld, str, str]:
        """A branch whose HEAD holds a merge M1 of main that kept the branch's whole file and that a review refused: the
        world, M1 and the holder of the run that recorded the refusal; main then moves to `main_moves_to` when given."""
        world = SyncWorld(self)
        world.commit("shared.txt", "a\nb\n", "base")
        world.advance_main("shared.txt", "a\nB\n", message="Merge pull request #41 from o/teach-b\n\nTeach b")
        world.commit("shared.txt", "A\nb\n", "own change")
        world.worktree_git("fetch", "origin")
        world.worktree_git("merge", "--no-ff", "origin/main", check=False)
        world.worktree_git("checkout", "--ours", "shared.txt")  # M1 keeps the branch's whole file: a review refused it
        world.worktree_git("add", "shared.txt")
        world.worktree_git("commit", "--no-edit")
        refused = world.head()
        if main_moves_to:
            world.advance_main("shared.txt", main_moves_to, message="Merge pull request #42 from o/more\n\nMore")
        return world, refused, world.delivery()  # a record of no review that accepted M1

    def third_continue_after_two_refused_merges(self, main_moves_to: str | None) -> None:
        self.use_home(Path(self.enterContext(tempfile.TemporaryDirectory())))
        world, refused, holder = self.refused_resolution(main_moves_to)
        procedure, inputs = procedure_of("deliver"), inputs_of(holder)
        events = stopped("deliver", world.worktree)
        continue_at(procedure, inputs, events)
        for _ in range(2):
            events += events_of([("continue-sync", "conflict", CONFLICT), ("main-merge", "done", ended("done"))])
        third = self.run_sync(world, procedure, engine_core.replay(procedure, inputs, events).action, holder)[1]
        events += events_of([("continue-sync", third["verdict"], third)])
        action = engine_core.replay(procedure, inputs, events).action
        self.assertEqual(third["verdict"], "held")  # never `current` or `merged`, whether or not main moved
        self.assertEqual((action.step, action.subcommand), ("main-merge-held", "main-held"))
        values = {"start.worktree_path": str(world.worktree), "start.branch": world.BRANCH, "continue-sync.tip": third["tip"],
                  "run.holder": holder}
        held = world.run(step_argv(procedure, "main-merge-held", values))[1]
        events += events_of([("main-merge-held", held["verdict"], held)])
        replay = engine_core.replay(procedure, inputs, events)
        self.addCleanup(lambda: STEPS.record({("deliver", step) for step, _ in edges_of(replay)}))

        self.assertEqual(held["verdict"], "held")
        self.assertEqual([each["restates"] for each in held["named"]],
                         ["a merge of the integration branch no review accepted: no head that holds it lands"])
        self.assertEqual(replay.action, Stop("main-merge-refused", "owner-decision", "main-merge"))  # never `out-of-date`
        self.assertNotIn(("main-merge-gap", "conflict"), edges_of(replay))
        run = self.run_of("deliver")  # the stop's card is read from the ledger: it names the refused merge
        self.visit(run, "main-merge-held", replay.transitions[-1].visit, held["verdict"], held)
        named = engine_rounds.stop_names(run, engine_ledger.replay(run / "events.jsonl"), replay.transitions[-1])
        self.assertEqual(named, held["named"])

        point, _ = continue_at(procedure, inputs, events)  # the owner continues at that stop
        later = engine_core.replay(procedure, inputs, events)
        self.assertEqual(point.step, "main-merge")  # the merge is reviewed again: never the sync, never the checks
        self.assertNotEqual(getattr(later.action, "step", None), "verification")
        self.assertEqual(edges_of(later).count(("verification", "verify")), 1)  # the checks of the first pass only
        if not main_moves_to:
            self.assertEqual(world.head(), refused)

    def test_a_third_continue_after_two_refused_merges_stops_naming_the_refused_merge_with_main_in_head(self):
        self.third_continue_after_two_refused_merges(None)

    def test_a_third_continue_after_two_refused_merges_stops_naming_the_refused_merge_when_main_moved_cleanly(self):
        self.third_continue_after_two_refused_merges("a\nB\nc\n")

    def test_a_third_continue_after_two_refused_merges_stops_naming_the_refused_merge_when_main_moved_in_conflict(self):
        self.third_continue_after_two_refused_merges("X\nB\n")

    def test_a_child_stop_maps_to_the_entrys_stop(self):
        # the entry's own sync-review is the landing's: it re-enters the checks; its own out-of-date re-enters the sync, which
        # reads a merge the builder committed as main already taken in, so each re-enters the child, which reads the merge again
        mapped = {"sync-review": "main-merge-review", "out-of-date": "main-merge-unsettled"}
        for name in NAMES:
            stops = procedure_of(name)["stops"]
            for end in ("setup", "claim-lost", "out-of-date", "sync-review"):
                with self.subTest(procedure=name, end=end):
                    procedure, inputs = procedure_of(name), inputs_of("host-a/7-unstacked")
                    events = stopped(name, "/w")
                    continue_at(procedure, inputs, events)
                    events += events_of([("continue-sync", "conflict", CONFLICT), ("main-merge", end, ended(end))])
                    replay = engine_core.replay(procedure, inputs, events)
                    self.addCleanup(lambda replay=replay, name=name: STEPS.record({(name, step) for step, _ in edges_of(replay)}))

                    target = mapped.get(end, end)
                    self.assertEqual(replay.action, Stop(target, stops[target]["need"], stops[target]["reenter"]))

    def test_a_rejected_merge_is_reviewed_again_by_a_plain_continue_not_landed_through_the_checks(self):
        for name in NAMES:
            with self.subTest(procedure=name):
                procedure, inputs = procedure_of(name), inputs_of("host-a/7-unstacked")
                events = stopped(name, "/w")
                continue_at(procedure, inputs, events)
                events += events_of([("continue-sync", "conflict", CONFLICT), ("main-merge", "sync-review", ended("sync-review"))])
                replay = engine_core.replay(procedure, inputs, events)
                self.addCleanup(lambda replay=replay, name=name: STEPS.record({(name, step) for step, _ in edges_of(replay)}))
                self.assertEqual(replay.action, Stop("main-merge-review", "owner-decision", "main-merge"))

                point = engine_core.reentry(procedure, inputs, events, None)

                self.assertEqual(point.step, "main-merge")  # the child continues at its merge review: never `verification`

    def test_a_continue_on_a_branch_that_holds_main_goes_to_its_checks_with_no_new_commit(self):
        world = SyncWorld(self)
        before = world.head()

        for name, procedure, inputs, events, (code, answer) in self.each(world, world.unstacked):
            replay = self.answered(name, procedure, inputs, events, answer)

            self.assertEqual(answer["verdict"], "current")
            self.assertEqual(world.head(), before)
            self.assertCalls(replay, "verification")

    def test_a_stacked_run_continued_at_its_verify_stop_takes_its_blocker_sync(self):
        world = SyncWorld(self)
        holder = world.stacked()
        world.advance_main("main.txt", "main")
        before = world.head()

        for name, procedure, inputs, events, (code, answer) in self.each(world, holder):
            replay = self.answered(name, procedure, inputs, events, answer)

            self.assertEqual(answer["verdict"], "stacked")
            self.assertEqual(world.head(), before)
            self.assertIsInstance(replay.action, RunCommand)
            self.assertEqual(replay.action.step, "stack-sync-verify")

    def test_an_error_or_a_refused_sync_stops_out_of_date(self):
        for name in NAMES:
            for outcome in ("error", "refused"):
                with self.subTest(procedure=name, outcome=outcome):
                    procedure, inputs = procedure_of(name), inputs_of("host-a/7-unstacked")
                    events = stopped(name, "/w")
                    continue_at(procedure, inputs, events)
                    events += events_of([("continue-sync", outcome)])
                    replay = engine_core.replay(procedure, inputs, events)
                    self.addCleanup(lambda replay=replay, name=name: STEPS.record({(name, step) for step, _ in edges_of(replay)}))

                    self.assertEqual(replay.action, Stop("out-of-date", "owner-decision", "continue-sync"))

    def test_a_verify_stop_on_the_last_verification_the_base_allowed_still_reaches_its_checks(self):
        procedure, inputs = procedure_of("deliver"), inputs_of("host-a/7-unstacked")
        events = events_of([*opened("deliver", "/w"), ("plan-preflight", "clear", PREFLIGHT), *PLANNED["deliver"],
                            ("verification", "done", ended("done")), ("land-gate", "merged", {"verdict": "merged"}),
                            ("verification", "done", ended("done")), ("land-gate", "free", {"verdict": "free"}),
                            ("landing", "checks-fix", ended("checks-fix"))])
        continue_at(procedure, inputs, events)
        events += events_of([("reverified", "moved", {"verdict": "moved"}), ("verification", "verify", ended("verify"))])
        self.assertEqual(engine_core.replay(procedure, inputs, events).action, Stop("verify", "owner-decision", "continue-sync"))

        point, _ = continue_at(procedure, inputs, events)
        self.assertEqual((point.step, point.visit, point.stale), ("continue-sync", None, ()))
        events += events_of([("continue-sync", "merged", MERGED)])
        replay = engine_core.replay(procedure, inputs, events)
        self.addCleanup(lambda: STEPS.record({("deliver", step) for step, _ in edges_of(replay)}))

        self.assertCalls(replay, "verification")
        self.assertEqual(edges_of(replay)[-1], ("continue-sync", "merged"))
        self.assertNotIn(("verification", "exhausted"), edges_of(replay))

        events += events_of([("verification", "verify", ended("verify"))])
        again, _ = continue_at(procedure, inputs, events)
        self.assertEqual((again.step, again.visit, again.stale), ("continue-sync", 1, ()))
        events += events_of([("continue-sync", "merged", MERGED)])
        self.assertCalls(engine_core.replay(procedure, inputs, events), "verification")


if __name__ == "__main__":
    unittest.main()
