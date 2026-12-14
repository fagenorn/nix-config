"""Step tests of the continue of a run stopped at a verification stop (`verify`, `verify-unrelated`, `verify-fix`,
`verify-fix-review`) or at a refused merge review's stop (`sync-review`, `sync-fix`, issues 2389 and 2759): the stop re-enters
`continue-sync`, which runs `issue-setup integration-sync` over the worktree before the checks run again; an owner answer
standing at the merge review's stop makes the sync answer `answered`, which goes through the run's blocker sync (`stack-sync-answer`)
to the round of its own (`sync-answer-round`, whatever a granted round spent) and then to the verification, whatever the look marker. A branch behind the integration branch takes it in (`merged`) and goes to `verification`; a branch that
holds it (`current`) goes to `verification` with no commit; a stacked run goes to `stack-sync-verify`, its blocker's sync; a
merge that conflicts, or a sync that errors or is refused, stops `out-of-date`, which re-enters `continue-sync` and whose
card names the gap.

`engine_core.reentry` says where the continue re-enters; the continued run is replayed over the shipped `deliver`, `default`
and `outline` procedures; the command is built from the step's own `in` list and run in process over a git world with a local
origin (`SyncWorld`). The sync command's own answers are `tests/test_issue_setup_integration_sync.py`'s."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import engine_core, engine_ledger, engine_rounds, land_tally
from agent_tools.delivery.engine_core import RunCall, RunCommand, Stop
from tests.engine_look_support import edges_of, ended, events_of, step_argv
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.land_ledger_support import AT, LedgerMaker
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.integration_sync_world import SyncWorld
from tests.test_engine_verify_checks_continue import BODY, PLANNED, PREFLIGHT

TIER = "integration"  # the sync command runs git over a fixture repository with a local origin

setUpModule = install_platform_manifest_in_environ

NAMES = ("deliver", "default", "outline")
STEPS = StepCoverage(PROCEDURES, NAMES, only=tuple(f"{name}.{step}" for name in NAMES
                                                   for step in ("continue-sync", "stack-sync-answer", "sync-answer-round")))
STEP = {"id": "continue-sync", "stage": "verifying", "kind": "command", "command": "issue-setup",
        "subcommand": "integration-sync", "holds": "run", "max_visits": 4,
        "mutates": True, "check": {"command": "issue-setup", "subcommand": "integration-sync"},
        "in": ["run.holder", "run.issue", "start.branch", "start.worktree_path"],
        "on": {"stacked": "stack-sync-verify", "current": "verification", "merged": "verification", "answered": "stack-sync-answer",
               "behind": "out-of-date", "error": "out-of-date", "refused": "out-of-date",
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
    return {"holder": holder, "issue": "7", "repo": "o/r", "repo_root": "/r", "answers": [], "trials": {"plan-review": False}}


def opened(name: str, worktree: str, marked: bool = False) -> list[tuple]:
    start = ("start", "done", ended("done", merged_refs=[], branch="issue-7-the-change", worktree_path=worktree))
    issue = ("issue", "read", {"body": BODY, "marked": marked, "lane_paths": {}})
    return [start, issue] if name == "deliver" else [("criteria", "clear"), start, issue]


def stopped(name: str, worktree) -> list[dict]:
    """A delivery of `name` stopped at `verify` after its verification."""
    synced = [("stack-sync-plan", "free", {"verdict": "free"})] if name == "default" else []
    return events_of([*opened(name, str(worktree)), *synced, ("plan-preflight", "clear", PREFLIGHT), *PLANNED[name],
                      ("verification", "verify", ended("verify"))])


def landing_stop(name: str, worktree, stop: str, marked: bool) -> list[dict]:
    """A delivery of `name` whose landing (after its look round, when `marked`) stopped `stop` after its verification."""
    synced = [("stack-sync-plan", "free", {"verdict": "free"})] if name == "default" else []
    looked = [("looking", "done", ended("done"))] if marked else []
    return events_of([*opened(name, str(worktree), marked=marked), *synced, ("plan-preflight", "clear", PREFLIGHT),
                      *PLANNED[name], ("verification", "done", ended("done")), *looked,
                      ("land-gate", "free", {"verdict": "free"}), ("landing", stop, ended(stop))])


def spent_look_stop(name: str, worktree, stop: str) -> list[dict]:
    """A delivery of `name` on a look-marked issue whose landing merged main in twice, so its verification and look gate ran
    three times, the third look round (`looking`) stopping `stop`: every ordinary look visit is spent."""
    synced = [("stack-sync-plan", "free", {"verdict": "free"})] if name == "default" else []
    again = [("land-gate", "merged", {"verdict": "merged"}), ("verification", "done", ended("done"))]
    return events_of([*opened(name, str(worktree), marked=True), *synced, ("plan-preflight", "clear", PREFLIGHT),
                      *PLANNED[name], ("verification", "done", ended("done")), ("looking", "done", ended("done")),
                      *again, ("looking", "done", ended("done")), *again, ("looking", stop, ended(stop))])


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

    def answer_round_of(self, name: str, procedure: dict, inputs: dict, events: list[dict]) -> engine_core.Replay:
        """The walk after an `answered` sync: its blocker sync (`free`: the run is not stacked) and then the answer round, a
        call of `land-answer` of its own, whose visit a granted round before it has not spent."""
        replay = engine_core.replay(procedure, inputs, events)
        self.assertIsInstance(replay.action, RunCommand)
        self.assertEqual((replay.action.step, replay.action.command, replay.action.subcommand),
                         ("stack-sync-answer", "issue-setup", "stack-sync"))
        round_of = self.settle(name, procedure, inputs, events, ("stack-sync-answer", "free", {"verdict": "free"}))
        self.assertCalls(round_of, "sync-answer-round")
        self.assertEqual(round_of.action.procedure, "land-answer")
        return round_of

    def test_a_run_continued_at_its_verify_stop_merges_a_main_that_is_ahead_before_its_checks(self):
        world = SyncWorld(self)
        tip = world.advance_main("main.txt", "main", commits=2)

        for name, procedure, inputs, events, (code, answer) in self.each(world, world.unstacked):
            replay = self.answered(name, procedure, inputs, events, answer)

            self.assertEqual((code, answer["verdict"], answer["behind"]), (0, "merged", 2))
            self.assertEqual(world.worktree_git("merge-base", "--is-ancestor", tip, "HEAD", check=False).returncode, 0)
            self.assertCalls(replay, "verification")
            self.assertEqual(edges_of(replay)[-1], ("continue-sync", "merged"))

    def answer_given(self, world: SyncWorld, holder: str, stop: str) -> Path:
        """The run's ledger records the owner's answer to its stop `stop` (the stop, then the continue that carries the
        answer), as `engine deliver --answer` writes them before the continue walks; the root run's directory."""
        root = world.runs.root / holder.partition("/")[2]
        engine_ledger.append_event(root, {"event": "stop_reached", "at": AT, "step": "landing", "stop": stop,
                                          "need": "owner-decision"})
        engine_ledger.append_event(root, {"event": "run_continued", "at": AT, "step": "continue-sync", "answer": ANSWER})
        return root

    def settle(self, name: str, procedure: dict, inputs: dict, events: list[dict], *outcomes: tuple) -> engine_core.Replay:
        events += events_of(list(outcomes))
        replay = engine_core.replay(procedure, inputs, events)
        self.addCleanup(lambda: STEPS.record({(name, step) for step, _ in edges_of(replay)}))
        return replay

    def test_an_answer_at_a_refused_merge_stop_is_applied_after_the_sync_by_the_answer_round_marked_or_not(self):
        world = SyncWorld(self)
        merge = world.merged_main()
        holder = world.refused(merge)
        mending = world.commit("mend.txt", "mended\n", "mend the merge")
        tip = world.advance_main("later.txt", "later")  # main moves on, so the sync merges it over the mending commit
        root = self.answer_given(world, holder, "sync-review")
        result = None
        for name in NAMES:
            for marked in (True, False):
                with self.subTest(procedure=name, marked=marked):
                    procedure, inputs = procedure_of(name), inputs_of(holder)
                    events = landing_stop(name, world.worktree, "sync-review", marked)
                    self.assertEqual(engine_core.replay(procedure, inputs, events).action,
                                     Stop("sync-review", "owner-decision", "continue-sync"))
                    point, action = continue_at(procedure, inputs, events)
                    self.assertEqual((point.step, point.visit, point.stale), ("continue-sync", None, ()))
                    if result is None:
                        result = self.run_sync(world, procedure, action, holder)
                    code, answer = result
                    replay = self.answered(name, procedure, inputs, events, answer)

                    self.assertEqual((code, answer["verdict"], answer["synced"], answer["behind"], answer["answered"]),
                                     (0, "answered", "merged", 1, "sync-review"))
                    for kept in (merge, mending, tip):
                        self.assertEqual(world.worktree_git("merge-base", "--is-ancestor", kept, "HEAD", check=False).returncode, 0)
                    self.assertEqual(edges_of(replay)[-1], ("continue-sync", "answered"))
                    # the round ends in the verification of what it changed, and the look gate then goes on as before
                    self.answer_round_of(name, procedure, inputs, events)
                    verified = self.settle(name, procedure, inputs, events, ("sync-answer-round", "done", ended("done")))
                    self.assertCalls(verified, "verification")
                    onward = self.settle(name, procedure, inputs, events, ("verification", "done", ended("done")))
                    if marked:
                        self.assertCalls(onward, "looking")
                    else:
                        self.assertEqual(onward.action.step, "land-gate")
        # the answer round's session is launched with the owner's words: the brief the engine builds for a session of a
        # child run of the delivery carries them, as long as the answer stands
        (world.maker.procedures / "land-answer.json").write_text("{}", encoding="utf-8")
        child = world.maker.run_of("land-answer", parent=root)
        world.maker.call(root, child, 1)
        brief, standing = engine_rounds.with_standing(child, "fix {{run.issue}}", "fix 7")
        self.assertTrue(standing)
        self.assertIn(ANSWER.rstrip(), brief)
        self.assertEqual(land_tally.answer_stop(holder), "sync-review")

    def test_a_refused_merge_mended_by_a_commit_a_review_passed_goes_on_after_the_sync_when_no_answer_is_pending(self):
        world = SyncWorld(self)
        merge = world.merged_main()
        holder = world.refused(merge, passed=True)
        mending = world.commit("mend.txt", "mended\n", "mend the merge")
        tip = world.advance_main("later.txt", "later")

        for name, procedure, inputs, events, (code, answer) in self.each(world, holder):
            replay = self.answered(name, procedure, inputs, events, answer)

            self.assertEqual((code, answer["verdict"], answer["behind"]), (0, "merged", 1))
            for kept in (merge, mending, tip):
                self.assertEqual(world.worktree_git("merge-base", "--is-ancestor", kept, "HEAD", check=False).returncode, 0)
            self.assertCalls(replay, "verification")

    def test_an_answer_at_a_refused_merge_stop_still_reaches_the_answer_round_when_every_look_visit_is_spent(self):
        for name in NAMES:
            with self.subTest(procedure=name):
                procedure, inputs = procedure_of(name), inputs_of("host-a/7-unstacked")
                events = spent_look_stop(name, "/w", "sync-review")
                self.assertEqual(engine_core.replay(procedure, inputs, events).action,
                                 Stop("sync-review", "owner-decision", "continue-sync"))
                continue_at(procedure, inputs, events)
                answered = {**MERGED, "verdict": "answered", "synced": "merged", "answered": "sync-review"}
                replay = self.settle(name, procedure, inputs, events, ("continue-sync", "answered", answered))

                self.assertEqual(edges_of(replay)[-1], ("continue-sync", "answered"))
                self.answer_round_of(name, procedure, inputs, events)
                verified = self.settle(name, procedure, inputs, events, ("sync-answer-round", "done", ended("done")))
                self.assertCalls(verified, "verification")

    def test_an_answer_at_a_refused_merge_stop_after_a_granted_round_still_gets_a_round_of_its_own(self):
        for name in NAMES:
            with self.subTest(procedure=name):
                procedure, inputs = procedure_of(name), inputs_of("host-a/7-unstacked")
                events = landing_stop(name, "/w", "sync-review", False)
                events.append({"type": "continued", "step": "answer-round", "visit": None, "granted": True})
                events += events_of([("answer-round", "done", ended("done")), ("verification", "done", ended("done")),
                                     ("land-gate", "free", {"verdict": "free"}), ("landing", "sync-review", ended("sync-review"))])
                self.assertEqual(engine_core.replay(procedure, inputs, events).action,
                                 Stop("sync-review", "owner-decision", "continue-sync"))
                continue_at(procedure, inputs, events)
                answered = {**MERGED, "verdict": "answered", "synced": "merged", "answered": "sync-review"}
                self.settle(name, procedure, inputs, events, ("continue-sync", "answered", answered))

                self.answer_round_of(name, procedure, inputs, events)

    def test_an_answered_stacked_run_takes_its_blocker_sync_before_the_answer_round(self):
        world = SyncWorld(self)
        holder = world.stacked()
        world.advance_main("main.txt", "main")
        before = world.head()
        self.answer_given(world, holder, "sync-review")
        result = None
        for name in NAMES:
            with self.subTest(procedure=name):
                procedure, inputs = procedure_of(name), inputs_of(holder)
                events = landing_stop(name, world.worktree, "sync-review", False)
                _, action = continue_at(procedure, inputs, events)
                if result is None:
                    result = self.run_sync(world, procedure, action, holder)
                code, answer = result
                replay = self.answered(name, procedure, inputs, events, answer)

                self.assertEqual((code, answer["verdict"], answer["synced"], answer["answered"]),
                                 (0, "answered", "stacked", "sync-review"))
                self.assertEqual(world.head(), before)  # the blocker's sync, not this one, takes the integration branch in
                self.assertIsInstance(replay.action, RunCommand)
                self.assertEqual((replay.action.step, replay.action.subcommand), ("stack-sync-answer", "stack-sync"))
                self.assertCalls(self.settle(name, procedure, inputs, list(events), ("stack-sync-answer", "merged", {"verdict": "merged"})),
                                 "sync-answer-round")
                self.assertCalls(self.settle(name, procedure, inputs, list(events), ("stack-sync-answer", "conflict", {"verdict": "conflict"})),
                                 "resync-verify")
                dropped = self.settle(name, procedure, inputs, list(events), ("stack-sync-answer", "dropped", {"verdict": "dropped"}))
                self.assertIsInstance(dropped.action, Stop)
                self.assertEqual(dropped.action.name, "blocker-dropped")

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
