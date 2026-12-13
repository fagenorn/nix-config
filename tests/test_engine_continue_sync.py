"""Step tests of the continue of a run stopped at a verification stop (`verify`, `verify-unrelated`, `verify-fix`,
`verify-fix-review`) or at a refused merge review's stop (`sync-review`, `sync-fix`, issues 2389 and 2759): the stop re-enters `continue-sync`, which runs `issue-setup integration-sync` over the worktree before
the checks run again. A branch behind the integration branch takes it in (`merged`) and goes to `verification`; a branch that
holds it (`current`) goes to `verification` with no commit; a stacked run goes to `stack-sync-verify`, its blocker's sync; a
merge that conflicts, or a sync that errors or is refused, stops `out-of-date`, which re-enters `continue-sync` and whose
card names the gap.

`engine_core.reentry` says where the continue re-enters; the continued run is replayed over the shipped `deliver`, `default`
and `outline` procedures; the command is built from the step's own `in` list and run in process over a git world with a local
origin (`SyncWorld`). The sync command's own answers are `tests/test_issue_setup_integration_sync.py`'s."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_core, engine_ledger, engine_rounds, landing
from agent_tools.delivery.engine_core import RunCall, RunCommand, Stop
from tests.engine_look_support import HOLDER, LOOK, edges_of, ended, events_of, step_argv
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.land_ledger_support import AT, LedgerMaker
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.integration_sync_world import SyncWorld
from tests.test_engine_verify_checks_continue import BODY, PLANNED, PREFLIGHT

TIER = "integration"  # the sync command runs git over a fixture repository with a local origin

setUpModule = install_platform_manifest_in_environ

NAMES = ("deliver", "default", "outline")
STEPS = StepCoverage(PROCEDURES, NAMES, only=tuple(f"{name}.continue-sync" for name in NAMES))
STEP = {"id": "continue-sync", "stage": "verifying", "kind": "command", "command": "issue-setup",
        "subcommand": "integration-sync", "holds": "run", "max_visits": 4,
        "mutates": True, "check": {"command": "issue-setup", "subcommand": "integration-sync"},
        "in": ["run.holder", "run.issue", "start.branch", "start.worktree_path"],
        "on": {"stacked": "stack-sync-verify", "current": "verification", "merged": "verification", "behind": "out-of-date",
               "error": "out-of-date", "refused": "out-of-date",
               "exhausted": "out-of-date"}}
VERIFY_STOPS = ("verify", "verify-unrelated", "verify-fix", "verify-fix-review")
MERGE_STOPS = ("sync-review", "sync-fix")
LOOK_STOPS = ("look", "look-approve", "look-fix", "look-fix-review")
KEPT_STOPS = {"land": "owner-decision", "head-moved": "owner-decision",
              "land-contended": "retry", "main-red": "retry", "sync-contention": "retry", "sync": "owner-decision"}
ANSWER = "keep main's record 137 and move this change's record to 138\n"
MERGED = {"verdict": "merged", "head": "0" * 40, "behind": 2, "detail": "merged origin/main"}


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], ContinueSyncTest)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], ContinueSyncTest)


def procedure_of(name: str) -> dict:
    return json.loads((PROCEDURES / f"{name}.json").read_text("utf-8"))


def inputs_of(holder: str) -> dict:
    return {"holder": holder, "issue": "7", "repo": "o/r", "repo_root": "/r", "answers": []}


def opened(name: str, worktree: str, marked: bool = False) -> list[tuple]:
    start = ("start", "done", ended("done", merged_refs=[], branch="issue-7-the-change", worktree_path=worktree))
    issue = ("issue", "read", {"body": BODY, "marked": marked, "lane_paths": {}})
    return [start, issue] if name == "deliver" else [("criteria", "clear"), start, issue]


def stopped(name: str, worktree) -> list[dict]:
    """A delivery of `name` stopped at `verify` after its verification."""
    synced = [("stack-sync-plan", "free", {"verdict": "free"})] if name == "default" else []
    return events_of([*opened(name, str(worktree)), *synced, ("plan-preflight", "clear", PREFLIGHT), *PLANNED[name],
                      ("verification", "verify", ended("verify"))])


def looked_stop(name: str, worktree, stop: str) -> list[dict]:
    """A delivery of `name` on a look-marked issue whose look round (`looking`) stopped `stop` after its verification."""
    synced = [("stack-sync-plan", "free", {"verdict": "free"})] if name == "default" else []
    return events_of([*opened(name, str(worktree), marked=True), *synced, ("plan-preflight", "clear", PREFLIGHT),
                      *PLANNED[name], ("verification", "done", ended("done")), ("looking", stop, ended(stop))])


def relooked_stop(name: str, worktree, stop: str) -> list[dict]:
    """A delivery of `name` on a look-marked issue whose first look was done and whose landing merged main in, so the
    verification and the look gate ran a second time and the second look round (`looking`) stopped `stop`."""
    synced = [("stack-sync-plan", "free", {"verdict": "free"})] if name == "default" else []
    return events_of([*opened(name, str(worktree), marked=True), *synced, ("plan-preflight", "clear", PREFLIGHT),
                      *PLANNED[name], ("verification", "done", ended("done")), ("looking", "done", ended("done")),
                      ("land-gate", "merged", {"verdict": "merged"}), ("verification", "done", ended("done")),
                      ("looking", stop, ended(stop))])


def continue_at(procedure: dict, inputs: dict, events: list[dict]) -> tuple[engine_core.Reentry, object]:
    """Continue the run: where it re-enters, and the action after the `continued` event is appended to `events`."""
    point = engine_core.reentry(procedure, inputs, events)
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

    def answer_stands(self, world: SyncWorld, holder: str, stop: str) -> tuple[dict, dict]:
        """The run's ledger records an answer to its stop `stop`, then a `look` child run starts: that child's inputs as the
        engine derives them from the ledger, and the placement `landing answer-place` reports over the world's worktree."""
        root = world.runs.root / holder.partition("/")[2]
        engine_ledger.append_event(root, {"event": "stop_reached", "at": AT, "step": "looking", "stop": stop,
                                          "need": "owner-decision"})
        engine_ledger.append_event(root, {"event": "run_continued", "at": AT, "step": "continue-sync", "answer": ANSWER})
        look = world.maker.run_of("look", parent=root)
        world.maker.call(root, look, 2)
        bound = {"holder": holder, "issue": "7", "repo": "o/r", "repo_root": str(world.root)}
        placing = ["answer-place", "--repo-root", str(world.root), "--issue", "7", "--holder", holder,
                   "--worktree-path", str(world.worktree), "--branch", world.BRANCH, "--integration-branch", "main"]
        out = io.StringIO()
        with mock.patch.dict(os.environ, world.env, clear=True), contextlib.redirect_stdout(out):
            inputs = engine_rounds.run_inputs(look, LOOK, bound)
            self.assertEqual(landing.main(placing), 0)
        return inputs, json.loads(out.getvalue())

    def test_an_answer_at_the_look_rounds_refused_merge_stop_is_applied_after_the_sync_and_a_mended_head_goes_on(self):
        world = SyncWorld(self)
        merge = world.merged_main()
        holder = world.refused(merge)
        mending = world.commit("mend.txt", "mended\n", "mend the merge")
        tip = world.advance_main("later.txt", "later")  # main moves on, so the sync merges it over the mending commit
        result = look = None
        for name in NAMES:
            with self.subTest(procedure=name):
                procedure, inputs = procedure_of(name), inputs_of(holder)
                events = looked_stop(name, world.worktree, "sync-review")
                self.assertEqual(engine_core.replay(procedure, inputs, events).action,
                                 Stop("sync-review", "owner-decision", "continue-sync"))
                point, action = continue_at(procedure, inputs, events)
                self.assertEqual((point.step, point.visit, point.stale), ("continue-sync", None, ()))
                if result is None:
                    result = self.run_sync(world, procedure, action, holder)
                    look = self.answer_stands(world, holder, "sync-review")  # the answer was given at the stop, before the continue
                code, answer = result
                replay = self.answered(name, procedure, inputs, events, answer)

                self.assertEqual((code, answer["verdict"], answer["behind"]), (0, "merged", 1))
                for kept in (merge, mending, tip):
                    self.assertEqual(world.worktree_git("merge-base", "--is-ancestor", kept, "HEAD", check=False).returncode, 0)
                self.assertCalls(replay, "verification")
                events += events_of([("verification", "done", ended("done"))])
                gated = engine_core.replay(procedure, inputs, events)
                self.addCleanup(lambda gated=gated, name=name: STEPS.record({(name, step) for step, _ in edges_of(gated)}))
                self.assertIn(("look-gate", "marked"), edges_of(gated))
                self.assertCalls(gated, "looking")
                looking, placed = look
                self.assertEqual((looking["answered"], placed["verdict"], placed["read"], placed["head"]),
                                 ("sync-review", "placed", False, world.head()))
                answering = engine_core.replay(LOOK, looking, [])
                self.assertEqual((answering.action.step, edges_of(answering)), ("answer-placed", [("look-answered", "answer")]))
                after = engine_core.replay(LOOK, looking, events_of([("answer-placed", "placed", placed)]))
                self.assertEqual(after.action.step, "answer-fix")

    def test_a_refused_merge_stop_of_the_second_look_round_still_reaches_the_look_round_after_the_sync(self):
        for name in NAMES:
            with self.subTest(procedure=name):
                procedure, inputs = procedure_of(name), inputs_of("host-a/7-unstacked")
                events = relooked_stop(name, "/w", "sync-review")
                self.assertEqual(engine_core.replay(procedure, inputs, events).action,
                                 Stop("sync-review", "owner-decision", "continue-sync"))
                point, _ = continue_at(procedure, inputs, events)
                self.assertEqual((point.step, point.visit, point.stale), ("continue-sync", None, ()))
                events += events_of([("continue-sync", "merged", MERGED), ("verification", "done", ended("done"))])
                replay = engine_core.replay(procedure, inputs, events)
                self.addCleanup(lambda replay=replay, name=name: STEPS.record({(name, step) for step, _ in edges_of(replay)}))

                self.assertEqual(edges_of(replay)[-1], ("look-gate", "marked"))
                self.assertCalls(replay, "looking")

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
                self.assertEqual(steps.index("continue-sync") + 1, steps.index("stack-sync-verify"))
                self.assertEqual(by_id["verification"]["max_visits"], 4)

    def test_a_continue_whose_merge_conflicts_stops_out_of_date_naming_the_gap(self):
        self.use_home(Path(self.enterContext(tempfile.TemporaryDirectory())))
        world = SyncWorld(self)
        before = world.commit("shared.txt", "own\n", "own change")
        world.advance_main("shared.txt", "main")

        for name, procedure, inputs, events, (code, answer) in self.each(world, world.unstacked):
            replay = self.answered(name, procedure, inputs, events, answer)

            self.assertEqual((answer["verdict"], answer["behind"], answer["files"]), ("behind", 1, ["shared.txt"]))
            self.assertEqual(world.head(), before)
            self.assertEqual(replay.action, Stop("out-of-date", "owner-decision", "continue-sync"))
            run = self.run_of("deliver")  # the stop's card is read from the ledger: the stored result and the stop transition
            self.visit(run, "continue-sync", replay.transitions[-1].visit, answer["verdict"], answer)
            named = engine_rounds.stop_names(run, engine_ledger.replay(run / "events.jsonl"), replay.transitions[-1])
            self.assertEqual(named, answer["named"])
            self.assertIn("the branch is 1 commit behind origin/main", engine_rounds.named_sentence(named))
            self.assertIn("conflicts in shared.txt", engine_rounds.named_sentence(named))
            again = engine_core.reentry(procedure, inputs, events)
            self.assertEqual((again.step, again.visit, again.stale), ("continue-sync", 1, ()))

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
