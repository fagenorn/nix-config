"""Step tests of the continue of a run stopped at a verification stop (`verify`, `verify-unrelated`, `verify-fix`,
`verify-fix-review`): the stop re-enters `continue-sync`, which runs `issue-setup integration-sync` over the worktree before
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
                                                   for step in ("continue-sync", "main-merge", "main-merge-gap")))
STEP = {"id": "continue-sync", "stage": "verifying", "kind": "command", "command": "issue-setup",
        "subcommand": "integration-sync", "holds": "run", "max_visits": 4,
        "mutates": True, "check": {"command": "issue-setup", "subcommand": "integration-sync"},
        "in": ["run.holder", "run.issue", "start.branch", "start.worktree_path"],
        "on": {"stacked": "stack-sync-verify", "current": "verification", "merged": "verification", "behind": "out-of-date",
               "conflict": "main-merge", "error": "out-of-date", "refused": "out-of-date", "exhausted": "out-of-date"}}
MAIN_MERGE = {"id": "main-merge", "stage": "verifying", "kind": "call", "procedure": "main-merge", "holds": "run",
              "max_visits": 2,
              "on": {"done": "continue-sync", "setup": "setup", "claim-lost": "claim-lost", "out-of-date": "main-merge-unsettled",
                     "sync-review": "main-merge-review", "exhausted": "main-merge-gap"}}
MAIN_MERGE_GAP = {"id": "main-merge-gap", "stage": "verifying", "kind": "command", "command": "issue-setup",
                  "subcommand": "main-conflict", "holds": "run", "in": ["start.worktree_path", "start.branch", "continue-sync.tip"],
                  "on": {"conflict": "out-of-date", "clean": "out-of-date", "resolved": "out-of-date", "current": "out-of-date",
                         "error": "out-of-date", "refused": "out-of-date", "exhausted": "out-of-date"}}
CONFLICT = {"verdict": "conflict", "behind": 1, "files": ["shared.txt"], "tip": "1" * 40, "detail": "d", "named": []}
VERIFY_STOPS = ("verify", "verify-unrelated", "verify-fix", "verify-fix-review")
KEPT_STOPS = {"look": "owner-decision", "look-approve": "owner-decision", "look-fix": "owner-decision",
              "look-fix-review": "owner-decision", "land": "owner-decision", "head-moved": "owner-decision",
              "land-contended": "retry", "main-red": "retry", "sync-contention": "retry", "sync": "owner-decision",
              "sync-review": "owner-decision", "sync-fix": "owner-decision"}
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

    def test_each_verification_stop_and_only_those_reenter_the_sync(self):
        for name in NAMES:
            with self.subTest(procedure=name):
                document = procedure_of(name)
                stops, steps = document["stops"], [each["id"] for each in document["steps"]]
                for stop in VERIFY_STOPS:
                    self.assertEqual(stops[stop], {"need": "owner-decision", "reenter": "continue-sync"}, stop)
                self.assertEqual(stops["out-of-date"],
                                 {"need": "owner-decision", "reenter": "continue-sync", "answerable": False})
                for stop, need in KEPT_STOPS.items():
                    state = {"answerable": False} if stop in ("land", "head-moved") else {}
                    self.assertEqual(stops[stop], {"need": need, "reenter": "verification", **state}, stop)
                by_id = {each["id"]: each for each in document["steps"]}
                self.assertEqual(by_id["continue-sync"], STEP)
                # the engine renews the claim, enforced, before a pending mutating step of a procedure with a keep-alive
                self.assertTrue(by_id["continue-sync"]["mutates"] is True and "keep_alive" in document)
                self.assertEqual(by_id["main-merge"], MAIN_MERGE)
                self.assertEqual(by_id["main-merge-gap"], MAIN_MERGE_GAP)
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
                self.assertIsInstance(replay.action, RunCommand)  # the third conflict is read again, to name it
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
        self.assertEqual((action.step, action.subcommand), ("main-merge-gap", "main-conflict"))
        values = {"start.worktree_path": str(world.worktree), "start.branch": world.BRANCH, "continue-sync.tip": third["tip"]}
        gap = world.run(step_argv(procedure, "main-merge-gap", values))[1]
        events += events_of([("main-merge-gap", gap["verdict"], gap)])
        replay = engine_core.replay(procedure, inputs, events)
        self.addCleanup(lambda: STEPS.record({("deliver", step) for step, _ in edges_of(replay)}))

        self.assertEqual((third["verdict"], gap["verdict"], gap["files"], gap["tip"]), ("conflict", "conflict", ["shared.txt"], third["tip"]))
        self.assertEqual(replay.action, Stop("out-of-date", "owner-decision", "continue-sync"))
        self.assertEqual(edges_of(replay)[-2:], [("main-merge", "exhausted"), ("main-merge-gap", "conflict")])
        run = self.run_of("deliver")  # the stop's card is read from the ledger: the stored result and the stop transition
        self.visit(run, "main-merge-gap", replay.transitions[-1].visit, gap["verdict"], gap)
        named = engine_rounds.stop_names(run, engine_ledger.replay(run / "events.jsonl"), replay.transitions[-1])
        self.assertEqual(named, gap["named"])
        self.assertIn("shared.txt restates a file that conflicts with origin/main", engine_rounds.named_sentence(named))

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
