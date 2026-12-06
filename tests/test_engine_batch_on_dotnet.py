"""Contract tests for `engine batch` (#2063).

`EngineBatchTest` is the one whole run: `engine batch` as a child process runs three issues as child `engine deliver`
runs against the fixture project, the fake tracker and pull-request forge and the real lifecycle guard
(`tests/engine_stubbed_batch.py`), which counts the sessions the launcher stand-in has open at once. It guards the
contract between the batch and the real `engine deliver` that the fake children below only imitate.

`EngineBatchStepTest` calls the batch decisions in process (`_drive`, `_replay`, `_open_batch`, `_table`): the ledger
sits in a temporary HOME, the children are a fake spawner answering scripted exit codes and result lines, the owner-action
post is a fake, the poll sleep is patched, and a cut is a spawner that raises where a killed batch would have stopped.
They cover a child's death and a stop, a cut batch continued, the conflict prompt and an issue waiting on a blocker that
ended open.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import signal
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_batch, engine_batch_intake, engine_needs, engine_shell, stacked_branch
from agent_tools.system.siblings import sibling_argv
from tests.engine_fixture import AdoptedFixtures
from tests.engine_guards import payloads
from tests.engine_stubbed_batch import BatchIssue, StubbedBatch
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.outline_runs import RunTree

TIER = "integration"  # every case builds a repository and runs the engine as child processes

FIXTURES = AdoptedFixtures()
SLOTS = 2


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


class EngineBatchTest(unittest.TestCase):
    def three(self) -> StubbedBatch:
        """Issue 41 is free, 42 has an open blocker outside the batch and 43 waits on 41."""
        return StubbedBatch(self, [BatchIssue(41, "Add a greeting"),
                                   BatchIssue(42, "Add a farewell", blocked_by=[(900, "open")]),
                                   BatchIssue(43, "Add a salutation", blocked_by=[(41, "open")])],
                            slots=SLOTS, fixtures=FIXTURES)

    def test_a_batch_of_three_merges_two_through_child_runs_and_reports_one_blocked_within_the_slots(self) -> None:
        batch = self.three()

        batch.env.pop("CONSOLE_SPRINT_ID", None)  # a batch outside a sprint records none in its identity
        done = batch.run_batch("41", "42", "43")

        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        table = batch.line(done)
        rows = {row["issue"]: row for row in table["rows"]}
        self.assertEqual([row["issue"] for row in table["rows"]], [41, 42, 43])
        self.assertEqual({n: row["end"] for n, row in rows.items()}, {41: "done", 42: "blocked", 43: "done"})
        self.assertIn("#900", rows[42]["detail"])
        self.assertIsNone(rows[42]["run"])
        pulls = {pull["number"]: pull for pull in batch.pulls()}
        self.assertEqual(sorted(pull["state"] for pull in pulls.values()), ["MERGED", "MERGED"])
        for number in (41, 43):
            pull = pulls[rows[number]["pr"]]
            self.assertTrue(pull["body"].startswith(f"Closes #{number}."), pull["body"])
            self.assertEqual(batch.issue_state(number), "closed")
        self.assertEqual(batch.issue_state(42), "open")
        self.assertEqual(batch.issue_launches(42), [])
        self.assertEqual(sorted(run.name.split("-")[0] for run in batch.runs()), ["41", "43"])
        merges = [line["payload"]["tool_input"]["command"] for line in payloads(batch.guard_log)
                  if " pr merge " in line["payload"]["tool_input"]["command"]]
        self.assertEqual(len(merges), 2, merges)
        (directory,) = batch.batch_dirs()
        self.assertEqual(table["batch"], directory.name)
        self.assertEqual(json.loads((directory / "batch.json").read_text("utf-8")),
                         {"attended": True, "issues": [41, 42, 43], "project": "example/fixture"})
        events = batch.batch_events(directory)
        # 43 is stacked on 41 (#2176): it starts while 41 runs, and is parked at the landing gate and run again when 41
        # has not landed by then, so only the first start of 41 and the final `ended` of each issue are fixed
        steps = [(e["event"], e.get("issue"), e.get("end")) for e in events if e["event"] != "intake"]
        self.assertEqual(steps[0], ("admitted", 41, None))
        self.assertIn(("admitted", 43, None), steps)
        self.assertEqual([step for step in steps if step[0] == "ended" and step[2] != "blocker-unlanded"],
                         [("ended", 41, "done"), ("ended", 43, "done")])
        self.assertEqual([run for run in batch.run_dirs() if (run / "slots").exists()], [])
        self.assertTrue((directory / "lock").exists())
        self.assertTrue(any((directory / "slots").glob("slot-*.lock")))
        self.assertGreaterEqual(batch.session_count(), 4)
        self.assertLessEqual(batch.live_peak(), SLOTS)

    def test_a_dependent_starts_from_its_blockers_verified_head_records_it_and_lands_after_it(self) -> None:
        issues = [BatchIssue(41, "Add a greeting"), BatchIssue(43, "Add a salutation", blocked_by=[(41, "open")])]
        batch = StubbedBatch(self, issues, slots=SLOTS, fixtures=FIXTURES)

        done = batch.run_batch("41", "43")

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        table = batch.line(done)
        rows = {row["issue"]: row for row in table["rows"]}
        self.assertEqual({n: row["end"] for n, row in rows.items()}, {41: "done", 43: "done"})
        (directory,) = batch.batch_dirs()
        events = batch.batch_events(directory)
        admitted = next(i for i, e in enumerate(events) if e["event"] == "admitted" and e["issue"] == 43)
        blocker_ended = next(i for i, e in enumerate(events) if e["event"] == "ended" and e["issue"] == 41)
        self.assertLess(admitted, blocker_ended, "the dependent starts before its blocker is done")
        stacked = events[admitted]["stacked"]
        run = next(run for run in batch.runs() if run.name.startswith("43-"))
        record = json.loads((run / "stack.json").read_text("utf-8"))
        self.assertEqual(stacked["issue"], 41)
        self.assertEqual((stacked["run"], stacked["branch"], stacked["head"]),
                         (record["run"], record["branch"], record["head"]))
        self.assertEqual((record["blocker"], record["branch"]), (41, batch.branch_of(issues[0])))
        started = [json.loads(path.read_text("utf-8")) for child in batch.children(run)
                   for path in (child / "results").glob("worktree.1.json")]
        self.assertEqual(len(started), 1, started)
        self.assertEqual(started[0]["head"], stacked["head"], "the dependent's worktree starts on the blocker's verified head")
        self.assertEqual(started[0]["base_sha"], stacked["head"])
        self.assertEqual(json.loads((directory / "stacks" / "43.json").read_text("utf-8")), record)
        merges = [line["payload"]["tool_input"]["command"] for line in payloads(batch.guard_log)
                  if " pr merge " in line["payload"]["tool_input"]["command"]]
        merged = [int(re.search(r" pr merge (\d+) ", command).group(1)) for command in merges]
        # the branch is deleted by its merge: its head at the merge is the one the merge command pins
        tip = re.search(r"--match-head-commit (\w{40})", merges[merged.index(rows[43]["pr"])]).group(1)
        self.assertTrue(batch.is_ancestor(stacked["head"], tip), "the recorded head lies on the dependent's branch")
        self.assertNotIn("stacked", [e for e in events if e["event"] == "admitted" and e["issue"] == 41][0])
        self.assertLess(merged.index(rows[41]["pr"]), merged.index(rows[43]["pr"]), "the blocker's pull request merges first")
        self.assertEqual(sorted(pull["state"] for pull in batch.pulls()), ["MERGED", "MERGED"])
        self.assertLessEqual(batch.live_peak(), SLOTS)


class StackableTest(unittest.TestCase):
    """`engine_batch.stackable`: an issue starts stacked only when no open run of it would be continued without a record."""

    def setUp(self) -> None:
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.tree = RunTree(self, Path(root.name))
        self.stack = stacked_branch.Stack(41, "41-20261127T120000Z-0001", "issue-41-blocker", "a" * 40)

    def stackable(self) -> stacked_branch.Stack | None:
        return engine_batch.stackable(self.tree.root, "example/project", 43, self.stack)

    def new_run(self) -> Path:
        return self.tree.run("default", [{"id": "start", "kind": "command"}], issue=43, inputs={})

    def test_an_open_run_of_the_issue_without_a_record_of_this_blocker_is_never_admitted_stacked(self) -> None:
        self.assertEqual(self.stackable(), self.stack, "no run of the issue yet")
        self.assertIsNone(engine_batch.stackable(self.tree.root, "example/project", 43, None))

        unstacked = self.new_run()  # the child would continue it and copy no record: its landing gate would read it free
        self.assertIsNone(self.stackable())

        self.tree.done(unstacked)
        self.assertEqual(self.stackable(), self.stack, "a finished run is not continued")

        other = self.new_run()
        stacked_branch.write(other, stacked_branch.Stack(7, "7-run", "issue-7-b", "b" * 40))
        self.assertIsNone(self.stackable(), "an open run stacked on another blocker")
        self.tree.done(other)

        matching = self.new_run()
        stacked_branch.write(matching, self.stack)
        self.assertEqual(self.stackable(), self.stack, "an open run that already carries this blocker's record")
        self.tree.done(matching)

        broken = self.new_run()
        (broken / stacked_branch.STACK_FILE).mkdir()
        self.assertIsNone(self.stackable(), "a record that cannot be read refuses")


class Cut(Exception):
    """Raised by a fake spawner where a killed batch would have stopped."""


class FakeChild:
    """What `_ended` reads of a child: a finished process with its exit code, and out/err files holding the result line."""

    def __init__(self, code: int, line: dict, polls: int = 0) -> None:
        self.returncode = code
        self.polls = polls
        self.out, self.err = tempfile.TemporaryFile(), tempfile.TemporaryFile()
        self.out.write((json.dumps(line) + "\n").encode("utf-8"))

    def poll(self) -> int | None:
        """None for the first `polls` calls (the child still runs), then its exit code."""
        if self.polls > 0:
            self.polls -= 1
            return None
        return self.returncode


class FakeSpawner:
    """Stands in for `engine_batch._spawn`: records the issues it starts, each ending done with a line of its own,
    except those of `conflicts`, which end at the `sync` stop asking the owner, those of `held`, whose run another
    process holds (exit 4), those of `killed`, which die of SIGKILL, and those of `stopped`, which end at
    `stopped-by-request`; `cut_at` is the issue whose start raises `Cut`. Those of `unlanded` end, the first time they
    start, at the `blocker-unlanded` stop with the run id `<issue>-first-run` and end done with that run id after; those of
    `failed` exit 2; `slow` maps an issue to the polls its child stays running; those of `repeated` end at
    `prove-unresolved` with a result line carrying `repeated: 3`, those of `plain_stops` at the same stop without it."""

    def __init__(self, cut_at: int | None = None, conflicts: tuple[int, ...] = (),
                 held: tuple[int, ...] = (), killed: tuple[int, ...] = (), stopped: tuple[int, ...] = (),
                 unlanded: tuple[int, ...] = (), failed: tuple[int, ...] = (),
                 slow: dict[int, int] | None = None, repeated: tuple[int, ...] = (),
                 plain_stops: tuple[int, ...] = (), repeated_syncs: tuple[int, ...] = ()) -> None:
        self.started: list[int] = []
        self.repeated_syncs = repeated_syncs
        self.repeated = repeated
        self.plain_stops = plain_stops
        self.unlanded = unlanded
        self.failed = failed
        self.slow = slow or {}
        self.cut_at = cut_at
        self.conflicts = conflicts
        self.held = held
        self.killed = killed
        self.stopped = stopped

    def __call__(self, issue: int, directory: Path) -> engine_batch.Child:
        self.started.append(issue)
        if issue == self.cut_at:
            raise Cut(issue)
        if issue in self.unlanded and self.started.count(issue) == 1:
            child = FakeChild(engine_batch.EXIT_STOP, {"end": "blocker-unlanded", "need": "retry", "run": f"{issue}-first-run",
                                                       "detail": "#41 has not landed."})
        elif issue in self.unlanded:
            child = FakeChild(0, {"end": "done", "need": None, "detail": f"Issue #{issue} landed.",
                                  "run": f"{issue}-first-run"})
        elif issue in self.failed:
            child = FakeChild(2, {})
        elif issue in self.held:
            child = FakeChild(engine_batch.EXIT_RUNNING, {"detail": f"Issue #{issue} is held by another process."})
        elif issue in self.killed:
            child = FakeChild(-signal.SIGKILL, {})
        elif issue in self.stopped:
            child = FakeChild(engine_batch.EXIT_STOP, {"end": "stopped-by-request", "need": None, "run": None,
                                                       "detail": f"Issue #{issue} was stopped."})
        elif issue in self.repeated or issue in self.plain_stops:
            child = FakeChild(engine_batch.EXIT_STOP, {"end": "prove-unresolved", "need": "owner-decision", "run": None,
                                                       "detail": "D", **({"repeated": 3} if issue in self.repeated else {})})
        elif issue in self.repeated_syncs:
            child = FakeChild(engine_batch.EXIT_STOP, {"end": "sync", "need": "owner-decision", "run": None,
                                                       "detail": "D", "repeated": 3})
        elif issue in self.conflicts:
            child = FakeChild(engine_batch.EXIT_STOP, {"end": "sync", "need": "owner-decision", "run": None,
                                                       "detail": f"Issue #{issue} met a conflict in a.txt."})
        else:
            child = FakeChild(0, {"end": "done", "need": None, "detail": f"Issue #{issue} landed.", "run": None})
        child.polls = self.slow.get(issue, 0)
        return engine_batch.Child(child, child.out, child.err)  # type: ignore[arg-type]


class FakePost:
    """Stands in for the owner-action post: records its calls and answers that it posted."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def __call__(self, slug: str, issue: int, reason: str, holder: str, items: list[str]) -> str | None:
        self.calls.append((slug, issue, reason, holder, items))
        return None


class FakeAsk:
    """Stands in for the `sprint ask` seam: records each round with the number of children started by then, and
    answers `round_id` or, with `error`, that no round was sent."""

    def __init__(self, spawner: FakeSpawner, round_id: int | None = 7, error: str | None = None) -> None:
        self.spawner = spawner
        self.round_id = round_id
        self.error = error
        self.calls: list[tuple[dict, int]] = []

    def __call__(self, round_: dict) -> tuple[int | None, str | None]:
        self.calls.append((round_, len(self.spawner.started)))
        return (None, self.error) if self.error is not None else (self.round_id, None)


class Ticking:
    """Stands in for `engine_batch.datetime`: each `now()` is a second later, so batches made in one test have ids
    that sort in the order they were made."""

    def __init__(self) -> None:
        self.at = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def now(self, tz: object = None) -> datetime:
        self.at += timedelta(seconds=1)
        return self.at


class EngineBatchStepTest(unittest.TestCase):
    """The decisions of `engine batch` called in process: the ledger on a temporary HOME, the children faked."""

    ISSUES = [41, 42, 43]

    def setUp(self) -> None:
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        patches = [mock.patch.dict(os.environ, {"HOME": home.name, "CONSOLE_SPRINT_ID": "sprint-a"}),
                   mock.patch.object(engine_batch, "_sleep"),
                   mock.patch.object(engine_batch, "datetime", Ticking()),
                   mock.patch.object(engine_shell, "_host", return_value="testhost")]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def batch(self, name: str, waits: dict[int, int] | None = None, label: str | None = None
              ) -> tuple[Path, engine_batch.Ledger, engine_batch_intake.Intake]:
        """A new batch of the three issues (`waits` maps an issue to the open blocker it waits on), its identity and
        intake written as `run` writes them."""
        directory = engine_batch.batches_root() / name
        directory.mkdir(parents=True)
        identity = {"attended": True, "issues": self.ISSUES, "project": "example/fixture"}
        if label is not None:
            identity["label"] = label
        (directory / "batch.json").write_text(json.dumps(identity), encoding="utf-8")
        intake = engine_batch_intake.intake(
            self.ISSUES, {n: engine_batch_intake.IssueFacts(
                n, "open", [engine_batch_intake.Blocker(f"example/fixture#{waits[n]}", waits[n], "open")]
                if waits and n in waits else [], True) for n in self.ISSUES})
        ledger = engine_batch.Ledger(directory)
        ledger.append("intake", rows=[], eligible=intake.eligible,
                      blockers={str(n): blockers for n, blockers in intake.blockers.items()})
        return directory, ledger, intake

    def drive(self, directory: Path, ledger: engine_batch.Ledger, spawner: FakeSpawner, pending: list[int],
              rows: dict[int, dict], resume: list[int], post: FakePost | None = None,
              unattended: bool = False, blockers: dict[int, list[int]] | None = None) -> None:
        engine_batch._drive(directory, ledger, pending, blockers or {n: [] for n in self.ISSUES}, rows, 1, resume,
                            None, "example/fixture", unattended, post or FakePost(), spawner)

    def test_after_a_child_dies_no_further_issue_starts(self) -> None:
        directory, ledger, intake = self.batch("20260101T000000Z-dead")
        killed = FakeSpawner(killed=(41,))
        rows: dict[int, dict] = {}
        self.drive(directory, ledger, killed, list(intake.eligible), rows, [])

        self.assertEqual(killed.started, [41])
        self.assertEqual({n: row["end"] for n, row in rows.items()},
                         {41: "failed", 42: "not-admitted", 43: "not-admitted"})
        for number in (42, 43):
            self.assertIn("#41", rows[number]["detail"])
            self.assertIsNone(rows[number]["run"])
        events = engine_batch._events(directory)
        self.assertEqual([(e["event"], e.get("issue")) for e in events if e["event"] != "intake"],
                         [("admitted", 41), ("ended", 41), ("ended", 42), ("ended", 43)])
        ended = {e["issue"]: e for e in events if e["event"] == "ended"}
        self.assertEqual(ended[41]["exit"], -signal.SIGKILL)
        self.assertEqual({n: ended[n]["end"] for n in (42, 43)}, {42: "not-admitted", 43: "not-admitted"})
        self.assertEqual(engine_batch._table(directory.name, self.ISSUES, rows)[0], engine_batch.EXIT_STOP)

        directory, ledger, intake = self.batch("20260101T000001Z-stop")
        stopped = FakeSpawner(stopped=(41,))
        rows = {}
        self.drive(directory, ledger, stopped, list(intake.eligible), rows, [])

        self.assertEqual(stopped.started, [41, 42, 43])
        self.assertEqual({n: row["end"] for n, row in rows.items()},
                         {41: "stopped-by-request", 42: "done", 43: "done"})
        self.assertEqual([(e["event"], e.get("issue")) for e in engine_batch._events(directory)
                          if e["event"] != "intake"],
                         [("admitted", 41), ("ended", 41), ("admitted", 42), ("ended", 42),
                          ("admitted", 43), ("ended", 43)])

    def test_a_batch_cut_while_children_run_and_continued_starts_no_finished_child_again_and_returns_the_same_table(
            self) -> None:
        directory, ledger, intake = self.batch("20260101T000000Z-cut1")
        with self.assertRaises(Cut):
            self.drive(directory, ledger, FakeSpawner(cut_at=42), list(intake.eligible), {}, [])
        self.assertEqual([(e["event"], e.get("issue")) for e in engine_batch._events(directory)
                          if e["event"] != "intake"], [("admitted", 41), ("ended", 41), ("admitted", 42)])

        self.assertEqual(engine_batch._open_batch("example/fixture", [43, 41, 42]), directory)
        rows, pending, _, resume, died = engine_batch._replay(directory)
        self.assertEqual((sorted(rows), pending, resume, died), ([41], [43], [42], None))
        continued = FakeSpawner()
        self.drive(directory, ledger, continued, pending, rows, resume)

        self.assertEqual(continued.started, [42, 43])
        self.assertIsNone(engine_batch._open_batch("example/fixture", self.ISSUES))
        cut_table = engine_batch._table(directory.name, self.ISSUES, rows)

        whole, whole_ledger, whole_intake = self.batch("20260101T000001Z-whole")
        whole_rows: dict[int, dict] = {}
        uncut = FakeSpawner()
        self.drive(whole, whole_ledger, uncut, list(whole_intake.eligible), whole_rows, [])

        self.assertEqual(uncut.started, [41, 42, 43])
        self.assertEqual(cut_table[0], engine_batch.EXIT_DONE)
        self.assertEqual(cut_table[1]["rows"], engine_batch._table(whole.name, self.ISSUES, whole_rows)[1]["rows"])

    def test_an_unattended_batch_posts_one_conflict_prompt_and_an_attended_one_returns_it_on_the_row(self) -> None:
        directory, ledger, intake = self.batch("20260101T000000Z-conf")
        post = FakePost()
        rows: dict[int, dict] = {}
        with self.assertRaises(Cut):
            self.drive(directory, ledger, FakeSpawner(cut_at=42, conflicts=(41,)), list(intake.eligible), rows, [],
                       post, unattended=True)
        holder = "testhost/20260101T000000Z-conf"
        items = ["#41: Issue #41 met a conflict in a.txt."]
        self.assertEqual(post.calls, [("example/fixture", 41, "conflict", holder, items)])
        self.assertNotIn("owner_ask", rows[41])

        rows, pending, _, resume, _ = engine_batch._replay(directory)
        continued = FakeSpawner(conflicts=(41,))
        self.drive(directory, ledger, continued, pending, rows, resume, post, unattended=True)

        self.assertEqual(continued.started, [42, 43])
        self.assertEqual(post.calls, [("example/fixture", 41, "conflict", holder, items)])
        self.assertEqual((rows[41]["end"], rows[41]["need"]), ("sync", "owner-decision"))

        directory, ledger, intake = self.batch("20260101T000001Z-ask")
        silent = FakePost()
        rows = {}
        self.drive(directory, ledger, FakeSpawner(conflicts=(41,)), list(intake.eligible), rows, [], silent)

        self.assertEqual(silent.calls, [])
        self.assertEqual(rows[41]["owner_ask"]["reason"], "conflict")
        self.assertTrue(rows[41]["owner_ask"]["items"]
                        and all("#41" in item for item in rows[41]["owner_ask"]["items"]), rows[41])

    def test_a_child_at_a_repeated_stop_returns_one_owner_ask_and_an_unattended_batch_posts_one_decision_card(
            self) -> None:
        for unattended in (False, True):
            with self.subTest(unattended=unattended):
                directory, ledger, intake = self.batch(f"20260101T00000{int(unattended)}Z-repeated")
                post = FakePost()
                rows: dict[int, dict] = {}
                self.drive(directory, ledger, FakeSpawner(repeated=(41,), plain_stops=(42,)),
                           list(intake.eligible), rows, [], post, unattended=unattended)

                self.assertEqual(post.calls, [("example/fixture", 41, "decision", f"testhost/{directory.name}",
                                               ["#41: D"])] if unattended else [])
                self.assertEqual(rows[41]["owner_ask"], {"reason": "repeated", "items": ["#41: D"]})
                self.assertEqual((rows[41]["end"], rows[41]["need"]), ("prove-unresolved", "owner-decision"))
                self.assertNotIn("owner_ask", rows[42])
                continued, *_ = engine_batch._replay(directory)
                self.assertEqual(continued[41]["owner_ask"], rows[41]["owner_ask"])

    def test_the_decision_card_of_a_repeated_stop_is_posted_as_one_question_with_its_options(self) -> None:
        captured: dict = {}

        def run(argv, **_kwargs):
            captured["argv"] = argv
            captured["file"] = json.loads(Path(argv[argv.index("--questions-file") + 1]).read_text(encoding="utf-8"))
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.object(engine_batch.subprocess, "run", side_effect=run), \
                mock.patch.object(engine_batch, "platform_argv", return_value=["forge-claim"]):
            why = engine_batch._post_owner_action("example/fixture", 41, "decision", "h/b", ["#41: D"])

        self.assertIsNone(why)
        self.assertEqual(captured["file"], [{"question": "#41: D", "options": engine_batch.REPEATED_OPTIONS}])
        self.assertEqual(captured["argv"][captured["argv"].index("--reason") + 1], "decision")
        self.assertNotIn("--items-file", captured["argv"])

    def test_a_child_at_a_repeated_sync_stop_returns_the_repeated_ask_and_one_decision_card_not_a_conflict_one(
            self) -> None:
        for unattended in (False, True):
            with self.subTest(unattended=unattended):
                directory, ledger, intake = self.batch(f"20260101T00000{int(unattended)}Z-repeated-sync")
                post = FakePost()
                rows: dict[int, dict] = {}
                self.drive(directory, ledger, FakeSpawner(repeated_syncs=(41,)),
                           list(intake.eligible), rows, [], post, unattended=unattended)

                self.assertEqual([call[2] for call in post.calls], ["decision"] if unattended else [])
                self.assertEqual(rows[41]["owner_ask"], {"reason": "repeated", "items": ["#41: D"]})
                self.assertEqual((rows[41]["end"], rows[41]["need"]), ("sync", "owner-decision"))

    def test_an_issue_waiting_on_a_blocker_that_ends_open_stays_open_and_is_admitted_once_the_batch_continues(
            self) -> None:
        directory, ledger, intake = self.batch("20260101T000000Z-open", waits={43: 41})
        self.assertEqual(intake.eligible[:1], [41])
        blockers = intake.blockers
        held = FakeSpawner(held=(41,))
        rows: dict[int, dict] = {}
        self.drive(directory, ledger, held, list(intake.eligible), rows, [], blockers=blockers)

        self.assertNotIn(43, held.started)
        self.assertEqual((rows[43]["end"], rows[43]["detail"]),
                         (None, "waiting on #41, whose run another process holds"))
        self.assertEqual([e["issue"] for e in engine_batch._events(directory) if e["event"] == "ended"
                          and e["issue"] == 43], [])
        self.assertEqual(engine_batch._open_batch("example/fixture", self.ISSUES), directory)

        rows, pending, blockers, resume, _ = engine_batch._replay(directory)
        self.assertIn(43, pending)
        continued = FakeSpawner()
        self.drive(directory, ledger, continued, pending, rows, resume, blockers=blockers)

        self.assertEqual(continued.started[0], 41)
        self.assertIn(43, continued.started)
        self.assertEqual((rows[41]["end"], rows[43]["end"]), ("done", "done"))
        self.assertIsNone(engine_batch._open_batch("example/fixture", self.ISSUES))

    def test_a_child_stopped_at_blocker_unlanded_is_spawned_again_only_after_its_blocker_is_done(self) -> None:
        directory, ledger, intake = self.batch("20260101T000000Z-unlanded", waits={43: 41})
        spawner = FakeSpawner(unlanded=(43,), slow={41: 3})
        rows: dict[int, dict] = {}
        engine_batch._drive(directory, ledger, [], intake.blockers, rows, 3, [41, 43], None, "example/fixture", False,
                            FakePost(), spawner)

        self.assertEqual(spawner.started, [41, 43, 43])
        events = [(e["event"], e["issue"], e.get("end")) for e in engine_batch._events(directory) if e["event"] != "intake"]
        self.assertEqual(events, [("admitted", 41, None), ("admitted", 43, None), ("ended", 43, "blocker-unlanded"),
                                  ("ended", 41, "done"), ("admitted", 43, None), ("ended", 43, "done")])
        self.assertEqual((rows[41]["end"], rows[43]["end"], rows[43]["run"]), ("done", "done", "43-first-run"))

        # a batch cut while 43 waited reads it as waiting, not final and not to be run again at once
        cut, cut_ledger, cut_intake = self.batch("20260101T000001Z-parked", waits={43: 41})
        cut_ledger.append("admitted", issue=41)
        cut_ledger.append("admitted", issue=43)
        cut_ledger.append("ended", exit=3, issue=43, end="blocker-unlanded", need="retry", detail="#41 has not landed.",
                          run="43-first-run", pr=None)
        rows, pending, blockers, resume, died = engine_batch._replay(cut)
        self.assertEqual((sorted(rows), pending, resume, died), ([], [42, 43], [41], None))
        self.assertEqual(blockers[43], [41])
        self.assertEqual(engine_batch._open_batch("example/fixture", self.ISSUES), cut)

        # the blocker ends failed: the waiting dependent reads blocked by it and is never spawned again
        directory, ledger, intake = self.batch("20260101T000002Z-failed", waits={43: 41})
        spawner = FakeSpawner(unlanded=(43,), failed=(41,), slow={41: 3})
        rows = {}
        engine_batch._drive(directory, ledger, [], intake.blockers, rows, 3, [41, 43], None, "example/fixture", False,
                            FakePost(), spawner)

        self.assertEqual(spawner.started, [41, 43])
        self.assertEqual((rows[41]["end"], rows[43]["end"]), ("failed", "blocked"))
        self.assertEqual(rows[43]["detail"], "blocked by #41, which ended failed")

    def test_a_stacked_admission_asks_for_the_blocker_and_the_issue_and_records_the_stack_before_the_spawn(self) -> None:
        directory, ledger, intake = self.batch("20260101T000003Z-stacked", waits={43: 41})
        spawner = FakeSpawner(slow={41: 3})
        stack = stacked_branch.Stack(41, "41-first-run", "issue-41-b", "a" * 40)
        asked: list[tuple[int, int]] = []

        def built(blocker: int, issue: int) -> stacked_branch.Stack | None:
            asked.append((blocker, issue))
            return stack

        rows: dict[int, dict] = {}
        engine_batch._drive(directory, ledger, [43], {43: [41]}, rows, 3, [41], None, "example/fixture", False,
                            FakePost(), spawner, built)

        self.assertEqual((asked[0], spawner.started), ((41, 43), [41, 43]))
        admitted = [e for e in engine_batch._events(directory) if e["event"] == "admitted" and e["issue"] == 43]
        self.assertEqual(admitted[0]["stacked"], {"issue": 41, "run": "41-first-run", "branch": "issue-41-b", "head": "a" * 40})
        self.assertEqual(json.loads((directory / "stacks" / "43.json").read_text("utf-8"))["head"], "a" * 40)

        # a seam that answers none (the issue has an open run that carries no record) leaves it waiting for its blocker
        directory, ledger, intake = self.batch("20260101T000004Z-unstacked", waits={43: 41})
        spawner = FakeSpawner(slow={41: 3})
        engine_batch._drive(directory, ledger, [43], {43: [41]}, {}, 3, [41], None, "example/fixture", False,
                            FakePost(), spawner, lambda blocker, issue: None)
        events = [(e["event"], e["issue"], e.get("stacked") is not None) for e in engine_batch._events(directory)
                  if e["event"] != "intake"]
        self.assertEqual(events, [("admitted", 41, False), ("ended", 41, False), ("admitted", 43, False), ("ended", 43, False)])

    def test_a_label_run_after_a_cut_continues_the_batch_though_its_finished_issues_left_the_open_label_list(
            self) -> None:
        directory, ledger, intake = self.batch("20260101T000000Z-label", label="ready")
        with self.assertRaises(Cut):
            self.drive(directory, ledger, FakeSpawner(cut_at=42), list(intake.eligible), {}, [])
        # 41 ended done and its pull request closed it, so the open label list now holds only 42 and 43.
        with mock.patch.object(engine_batch, "_list_label", return_value=[42, 43]) as listed:
            issues = engine_batch._label_issues("example/fixture", "example/fixture", "ready")
        listed.assert_not_called()
        self.assertEqual(issues, self.ISSUES)
        self.assertEqual(engine_batch._open_batch("example/fixture", issues), directory)

        with mock.patch.object(engine_batch, "_list_label", return_value=[7]) as listed:
            self.assertEqual(engine_batch._label_issues("example/fixture", "example/fixture", "other"), [7])
        listed.assert_called_once()

    def read(self, bodies: dict[int, str], states: dict[int, str] | None = None) -> dict:
        """`read_facts` over a fake forge: each issue has the body in `bodies`, the state in `states` (open by
        default), no blocker and a readable lane, so the body parse is the one the batch runs."""
        def issue(path: str) -> dict:
            number = int(path.rsplit("/", 1)[1])
            return {"state": (states or {}).get(number, "open"), "body": bodies.get(number)}

        with (mock.patch.object(engine_batch.forge_api, "api_get", side_effect=issue),
              mock.patch.object(engine_batch.forge_api, "api_pages", return_value=[[]]),
              mock.patch.object(engine_batch.issue_reads, "comments", return_value=[])):
            return engine_batch.read_facts("example/fixture", self.ISSUES)

    def new_batch(self, spawner: FakeSpawner, ask: FakeAsk, facts: dict, needs: list | None = None
                  ) -> tuple[int, dict]:
        return engine_batch._batch("example/fixture", "example/fixture", self.ISSUES, 3, False, facts, spawner,
                                   FakePost(), ask=ask, needs=needs or [])

    def test_the_start_needs_of_three_issues_are_asked_as_one_round_before_any_child_and_an_issue_without_one_starts_at_once(
            self) -> None:
        manager = engine_needs.Entry(43, "the DNS token", True)
        facts = self.read({41: "Add it.\n\n## Needs from a person\n\n- Decide the greeting wording\n", 42: "Add it.",
                           43: None})

        spawner = FakeSpawner()
        ask = FakeAsk(spawner)
        code, table = self.new_batch(spawner, ask, facts, [manager])

        self.assertEqual(code, engine_batch.EXIT_DONE)
        self.assertNotIn("start_needs", table)
        ((round_, started),) = ask.calls
        self.assertEqual(started, 0)
        self.assertEqual([(q["need"], "#%d" % q["need"]["issue"] in q["question"]) for q in round_["questions"]],
                         [({"issue": 41, "start": True}, True),
                          ({"issue": 43, "credential": True, "start": True}, True)])
        self.assertEqual(spawner.started, [41, 42, 43])
        (directory,) = engine_batch.batches_root().iterdir()
        events = engine_batch._events(directory)
        names = [e["event"] for e in events]
        self.assertEqual(names.count("needs"), 1)
        self.assertLess(names.index("needs"), names.index("admitted"))
        needs = next(e for e in events if e["event"] == "needs")
        self.assertEqual((needs["entries"], needs["round"], needs["error"]), (
            [{"issue": 41, "text": "Decide the greeting wording", "credential": False, "source": "issue"},
             {"issue": 43, "text": "the DNS token", "credential": True, "source": "manager"}], 7, None))

        # A continued batch reads the ledger and asks nothing again.
        again = FakeSpawner(cut_at=42)
        cut_ask = FakeAsk(again)
        with self.assertRaises(Cut):
            self.new_batch(again, cut_ask, facts, [manager])
        self.assertEqual(len(cut_ask.calls), 0)  # a new batch repeats no need an earlier batch asked
        continued = FakeSpawner()
        engine_batch._batch("example/fixture", "example/fixture", self.ISSUES, 3, False, None, continued,
                            FakePost(), ask=cut_ask)
        self.assertEqual((len(cut_ask.calls), continued.started), (0, [41, 42, 43]))

    def test_a_refused_round_leaves_every_issue_starting_and_names_each_entry_at_intake_and_in_the_table(
            self) -> None:
        manager = engine_needs.Entry(43, "the DNS token", True)
        facts = self.read({41: "## Needs from a person\n- Decide the greeting wording\n"})
        stderr = io.StringIO()

        class Watching(FakeSpawner):
            seen: list[str] = []

            def __call__(self, issue: int, directory: Path) -> engine_batch.Child:
                self.seen.append(stderr.getvalue())
                return super().__call__(issue, directory)

        refused = Watching()
        with contextlib.redirect_stderr(stderr):
            self.new_batch(refused, FakeAsk(refused, error="a round of questions is already open"), facts,
                           [manager])
            code, table = engine_batch._table("x", self.ISSUES, {n: {"end": "done"} for n in self.ISSUES}, [])
        self.assertEqual(refused.started, [41, 42, 43])
        reasons = [{"issue": 41, "text": "Decide the greeting wording", "credential": False, "source": "issue",
                    "reason": "a round of questions is already open"},
                   {"issue": 43, "text": "the DNS token", "credential": True, "source": "manager",
                    "reason": "a round of questions is already open"}]
        # The manager is told before the first child starts, not when the table prints.
        self.assertTrue(refused.seen[0].startswith(engine_batch.START_NEEDS), refused.seen[0])
        self.assertEqual(json.loads(refused.seen[0][len(engine_batch.START_NEEDS):]), reasons)
        (directory,) = engine_batch.batches_root().iterdir()
        self.assertEqual(engine_batch._start_needs(engine_batch._events(directory)), reasons)

        # Past the ten questions of a round the rest is named at intake too, while the first ten are asked.
        stderr.seek(0)
        stderr.truncate()
        many = [engine_needs.Entry(41, f"the item {n}", False) for n in range(11)]
        capped = Watching()
        capped.seen = []
        with contextlib.redirect_stderr(stderr):
            code, table = self.new_batch(capped, FakeAsk(capped), self.read({}), many)
        (late,) = json.loads(capped.seen[0][len(engine_batch.START_NEEDS):])
        self.assertEqual((late["text"], late["reason"]), ("the item 10", engine_batch.OVERFLOW))
        self.assertEqual([e["text"] for e in table["start_needs"]], ["the item 10"])

    def test_an_issue_the_intake_ends_closed_is_never_asked_and_a_rerun_asks_no_need_an_earlier_batch_asked(
            self) -> None:
        body = "## Needs from a person\n- Decide the wording of the note\n"
        bodies = {41: body, 42: body, 43: body}
        spawner = FakeSpawner(stopped=(42,))
        ask = FakeAsk(spawner)
        code, table = self.new_batch(spawner, ask, self.read(bodies, {41: "closed"}))
        ((round_, _),) = ask.calls
        self.assertEqual([q["need"]["issue"] for q in round_["questions"]], [42, 43])
        self.assertEqual(code, engine_batch.EXIT_STOP)

        # 41 and 43 landed and closed, 42 stopped: every row is final, so the manager runs the batch again.
        again = FakeSpawner()
        ask_again = FakeAsk(again)
        self.new_batch(again, ask_again, self.read(bodies, {41: "closed", 43: "closed"}),
                       [engine_needs.Entry(42, "the DNS token", True)])
        ((round_, _),) = ask_again.calls
        self.assertEqual([q["need"]["issue"] for q in round_["questions"]], [42])
        self.assertTrue(round_["questions"][0]["need"]["credential"])
        self.assertEqual(again.started, [42])

    def test_a_batch_cut_between_its_intake_and_its_ask_asks_its_needs_before_its_first_admission_on_continue(
            self) -> None:
        facts = self.read({41: "## Needs from a person\n- Decide the wording of the note\n"})
        cut = FakeSpawner()

        with (mock.patch.object(engine_batch, "_ask_needs", side_effect=Cut("between the intake and the ask")),
              self.assertRaises(Cut)):
            engine_batch._batch("example/fixture", "example/fixture", self.ISSUES, 3, False, facts, cut,
                                FakePost(), ask=FakeAsk(cut))
        (directory,) = engine_batch.batches_root().iterdir()
        self.assertEqual([e["event"] for e in engine_batch._events(directory)], ["intake"])
        self.assertEqual(cut.started, [])

        continued = FakeSpawner()
        ask = FakeAsk(continued)
        engine_batch._batch("example/fixture", "example/fixture", self.ISSUES, 3, False, None, continued,
                            FakePost(), ask=ask)
        ((round_, started),) = ask.calls
        self.assertEqual((started, [q["need"]["issue"] for q in round_["questions"]]), (0, [41]))
        self.assertEqual(continued.started, [41, 42, 43])
        names = [e["event"] for e in engine_batch._events(directory)]
        self.assertLess(names.index("needs"), names.index("admitted"))

        self.assertEqual(names.count("needs"), 1)

    def test_a_batch_cut_while_the_round_is_sent_sends_none_again_and_names_every_entry_on_continue(self) -> None:
        facts = self.read({41: "## Needs from a person\n- Decide the wording of the note\n"})
        cut = FakeSpawner()

        def dies(round_: dict) -> tuple[int | None, str | None]:
            raise Cut("the console took the round, the batch died before it wrote the answer")

        with self.assertRaises(Cut):
            engine_batch._batch("example/fixture", "example/fixture", self.ISSUES, 3, False, facts, cut,
                                FakePost(), ask=dies)
        (directory,) = engine_batch.batches_root().iterdir()
        self.assertEqual([e["event"] for e in engine_batch._events(directory)], ["intake", "asking"])

        continued = FakeSpawner()
        ask = FakeAsk(continued)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            _, table = engine_batch._batch("example/fixture", "example/fixture", self.ISSUES, 3, False, None,
                                           continued, FakePost(), ask=ask)
        self.assertEqual(ask.calls, [])
        self.assertEqual(continued.started, [41, 42, 43])
        (named,) = json.loads(stderr.getvalue()[len(engine_batch.START_NEEDS):])
        self.assertEqual((named["issue"], named["reason"]), (41, engine_batch.CUT_OFF))
        self.assertEqual(table["start_needs"], [named])
        names = [e["event"] for e in engine_batch._events(directory)]
        self.assertEqual((names.count("needs"), names[:3]), (1, ["intake", "asking", "needs"]))

    def test_an_entry_handed_to_the_manager_after_a_refused_round_is_not_asked_again_by_a_rerun(self) -> None:
        body = "## Needs from a person\n- Decide the greeting wording\n"
        facts = self.read({41: body})
        stopped = FakeSpawner(stopped=(41,))
        refused = FakeAsk(stopped, error="a round of questions is already open")
        code, table = self.new_batch(stopped, refused, facts)
        self.assertEqual((code, [e["issue"] for e in table["start_needs"]]), (engine_batch.EXIT_STOP, [41]))

        again = FakeSpawner()
        ask_again = FakeAsk(again)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code, table = self.new_batch(again, ask_again, self.read({41: body}))
        self.assertEqual((ask_again.calls, stderr.getvalue(), again.started), ([], "", [41, 42, 43]))
        self.assertNotIn("start_needs", table)

    def test_a_need_an_earlier_sprint_left_unanswered_is_asked_again_in_a_later_sprint(self) -> None:
        body = "## Needs from a person\n- Decide the greeting wording\n"
        first = FakeSpawner(stopped=(41,))
        self.new_batch(first, FakeAsk(first), self.read({41: body}))

        with mock.patch.dict(os.environ, {"CONSOLE_SPRINT_ID": "sprint-b"}):
            second = FakeSpawner()
            ask = FakeAsk(second)
            self.new_batch(second, ask, self.read({41: body}))
        ((round_, _),) = ask.calls
        self.assertEqual([q["need"] for q in round_["questions"]], [{"issue": 41, "start": True}])

        with mock.patch.dict(os.environ):
            os.environ.pop("CONSOLE_SPRINT_ID")
            third = FakeSpawner()
            ask = FakeAsk(third)
            self.new_batch(third, ask, self.read({41: body}))
        self.assertEqual(len(ask.calls), 1)  # outside a sprint nothing is known to be asked

    def test_an_entry_of_an_issue_an_earlier_batch_ran_is_asked_without_the_start_mark(self) -> None:
        first = FakeSpawner(stopped=(41,))
        self.new_batch(first, FakeAsk(first), self.read({}, {42: "closed"}))

        again = FakeSpawner()
        ask = FakeAsk(again)
        self.new_batch(again, ask, self.read({}), [engine_needs.Entry(41, "the DNS token", True),
                                                   engine_needs.Entry(42, "the greeting wording", False)])
        ((round_, _),) = ask.calls
        self.assertEqual([q["need"] for q in round_["questions"]],
                         [{"issue": 41, "credential": True}, {"issue": 42, "start": True}])
        (directory,) = [d for d in sorted(engine_batch.batches_root().iterdir())][-1:]
        needs = next(e for e in engine_batch._events(directory) if e["event"] == "needs")
        self.assertEqual([e.get("late") for e in needs["entries"]], [True, None])


class OwnerActionPostTest(unittest.TestCase):
    def post(self, rows, environ) -> list[str]:
        calls: list[list[str]] = []
        items_seen: list[object] = []

        def run(argv, **_kwargs):
            calls.append(list(argv))
            items_seen.append(json.loads(Path(argv[argv.index("--items-file") + 1]).read_text(encoding="utf-8")))
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.dict(os.environ, environ, clear=True), \
                mock.patch.object(engine_batch.engine_commands, "PLATFORM_MODULES", rows), \
                mock.patch.object(engine_batch.subprocess, "run", run):
            self.assertIsNone(engine_batch._post_owner_action("o/r", 7, "conflict", "host/run", ["#7: x"]))
        self.assertEqual(len(calls), 1)
        self.assertEqual(items_seen, [["#7: x"]])
        return calls[0]

    def test_the_owner_action_post_runs_forge_claim_through_its_command_row(self) -> None:
        rows = engine_batch.engine_commands.PLATFORM_MODULES
        tail = ["owner-action", "post", "--repo", "o/r", "--issue", "7", "--reason", "conflict",
                "--holder", "host/run", "--items-file"]
        argv = self.post(rows, {"AGENT_TOOLS_DOTNET": "/x/agent-tools"})  # the shipped row is "dotnet"
        self.assertEqual(argv[:2], ["/x/agent-tools", "forge-claim"])
        self.assertEqual(argv[2:-1], tail)
        argv = self.post({**rows, "forge-claim": "delivery.diff_scope"}, {})  # a Python row runs its module
        head = sibling_argv("delivery.diff_scope")
        self.assertEqual(argv[:len(head)], head)
        self.assertEqual(argv[len(head):-1], tail)

    def test_a_missing_dotnet_tool_or_a_failed_launch_is_the_posts_failure_reason(self) -> None:
        rows = {**engine_batch.engine_commands.PLATFORM_MODULES, "forge-claim": "dotnet"}
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(engine_batch.engine_commands, "PLATFORM_MODULES", rows):
            why = engine_batch._post_owner_action("o/r", 7, "conflict", "host/run", ["#7: x"])
        self.assertIn("AGENT_TOOLS_DOTNET", why)
        with mock.patch.dict(os.environ, {"AGENT_TOOLS_DOTNET": "/x/agent-tools"}, clear=True), \
                mock.patch.object(engine_batch.engine_commands, "PLATFORM_MODULES", rows), \
                mock.patch.object(engine_batch.subprocess, "run", side_effect=FileNotFoundError("no such tool")):
            why = engine_batch._post_owner_action("o/r", 7, "conflict", "host/run", ["#7: x"])
        self.assertIn("no such tool", why)


class EngineOwnerTokenTest(unittest.TestCase):
    PRINT_OWNER = "from agent_tools.delivery import engine_stop; print(engine_stop.OWNER)"

    def test_each_engine_a_batch_spawns_mints_a_token_of_its_own_that_is_not_the_batchs(self) -> None:
        from agent_tools.delivery import engine_stop
        source = str(Path(engine_stop.__file__).resolve().parents[2])
        env = {"PYTHONPATH": os.pathsep.join([source, *filter(None, [os.environ.get("PYTHONPATH")])]),
               engine_stop.OWNER_ENV: engine_stop.OWNER}  # the batch's own environment, as importing engine_stop leaves it
        tokens = []
        with tempfile.TemporaryDirectory() as name, mock.patch.dict(os.environ, env), \
                mock.patch.object(engine_batch, "sibling_argv", lambda module: ["python3", "-c", self.PRINT_OWNER]):
            for issue in (1, 2):
                child = engine_batch._spawn(issue, Path(name))
                self.addCleanup(child.out.close)
                self.addCleanup(child.err.close)
                self.assertEqual(child.process.wait(timeout=60), 0, engine_batch._read_all(child.err))
                tokens.append(engine_batch._read_all(child.out).strip())
        self.assertEqual(len(set(tokens)), 2, tokens)  # one engine's orphan check never takes another engine's fork
        self.assertNotIn(engine_stop.OWNER, tokens)
