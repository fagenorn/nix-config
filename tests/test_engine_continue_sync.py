"""Step tests of the continue of a run stopped at a verification stop (`verify`, `verify-unrelated`, `verify-fix`,
`verify-fix-review`) or at a refused merge review's stop (`sync-review`, `sync-fix`, issue 2389): the stop re-enters `continue-sync`, which runs `issue-setup integration-sync` over the worktree before
the checks run again. A branch behind the integration branch takes it in (`merged`) and goes to `verification`; a branch that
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

from agent_tools.delivery import engine_core, engine_ledger, engine_rounds, engine_runs
from agent_tools.delivery.engine_core import RunCall, RunCommand, Stop
from agent_tools.delivery.context_map_lint import ADR_HEADER_RE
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
STEPS = StepCoverage(PROCEDURES, NAMES, only=tuple(f"{name}.continue-sync" for name in NAMES))
STEP = {"id": "continue-sync", "stage": "verifying", "kind": "command", "command": "issue-setup",
        "subcommand": "integration-sync", "holds": "run", "max_visits": 4,
        "mutates": True, "check": {"command": "issue-setup", "subcommand": "integration-sync"},
        "in": ["run.holder", "run.issue", "start.branch", "start.worktree_path"],
        "on": {"stacked": "stack-sync-verify", "current": "verification", "merged": "verification", "behind": "out-of-date",
               "unreviewed": "out-of-date", "error": "out-of-date", "refused": "out-of-date",
               "exhausted": "out-of-date"}}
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
    start = ("start", "done", ended("done", merged_refs=[], branch="issue-7-the-change", worktree_path=worktree))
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

    def test_a_continue_whose_main_also_numbers_the_branch_record_renumbers_it_in_one_commit_and_the_done_line_names_the_move(self):
        self.use_home(Path(self.enterContext(tempfile.TemporaryDirectory())))
        world = SyncWorld(self)
        world.main_adds_record(134, "a")
        world.branch_adds_record(134, "b")
        record = "docs/areas/console/adr"

        for name, procedure, inputs, events, (code, answer) in self.each(world, world.unstacked):
            replay = self.answered(name, procedure, inputs, events, answer)

            self.assertEqual((code, answer["verdict"]), (0, "merged"))
            self.assertEqual(world.worktree_git("log", "-1", "--format=%s").stdout.strip(),
                             "Renumber ADR-console-134 to ADR-console-135 after taking in main")
            self.assertEqual(sorted(world.worktree_git("show", "--name-only", "--no-renames", "--format=").stdout.split()),
                             [f"{record}/134-b.md", f"{record}/135-b.md", "docs/guides/cite.md"])
            header = ADR_HEADER_RE.match(world.worktree_git("show", f"HEAD:{record}/135-b.md").stdout)  # the committed header names the new number
            self.assertEqual(header and header.groups(), ("console", "135"))
            self.assertEqual((world.worktree / "docs/guides/cite.md").read_text(encoding="utf-8"), "See ADR-console-135.\n")
            self.assertCalls(replay, "verification")
            self.assertEqual(edges_of(replay)[-1], ("continue-sync", "merged"))
            run = self.run_of("deliver")  # the done line joins the `report` of each result stored in the run's ledger
            self.visit(run, "continue-sync", 1, answer["verdict"], answer)
            self.assertEqual(engine_ledger.reports(run, engine_runs.load),
                             ["Renumbered ADR-console-134 to ADR-console-135 after taking in main."])

    def test_a_continue_whose_renumber_is_refused_stops_out_of_date_naming_the_tool_s_reason(self):
        self.use_home(Path(self.enterContext(tempfile.TemporaryDirectory())))
        world = SyncWorld(self)
        world.main_adds_record(134, "a")
        world.branch_adds_record(134, "b", header="# ADR-console-999 — b\n\nThe b decision.\n")

        for name, procedure, inputs, events, (code, answer) in self.each(world, world.unstacked):
            replay = self.answered(name, procedure, inputs, events, answer)

            self.assertEqual((code, answer["verdict"], answer["error"]), (1, "error", "renumber_refused"))
            self.assertEqual(replay.action, Stop("out-of-date", "owner-decision", "continue-sync"))
            run = self.run_of("deliver")  # the stop's card is read from the ledger: the stored result and the stop transition
            self.visit(run, "continue-sync", replay.transitions[-1].visit, answer["verdict"], answer)
            named = engine_rounds.stop_names(run, engine_ledger.replay(run / "events.jsonl"), replay.transitions[-1])
            self.assertEqual(named, answer["named"])
            self.assertIn("adr-number refused: header_mismatch", engine_rounds.named_sentence(named))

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
