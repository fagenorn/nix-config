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

import json
import os
import signal
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_batch, engine_batch_intake, engine_needs, engine_shell
from tests.engine_fixture import AdoptedFixtures
from tests.engine_guards import payloads
from tests.engine_stubbed_batch import BatchIssue, StubbedBatch
from tests.guard_policy_world import install_platform_manifest_in_environ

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
        self.assertEqual([(e["event"], e.get("issue")) for e in events if e["event"] != "intake"],
                         [("admitted", 41), ("ended", 41), ("admitted", 43), ("ended", 43)])
        self.assertEqual([run for run in batch.run_dirs() if (run / "slots").exists()], [])
        self.assertTrue((directory / "lock").exists())
        self.assertTrue(any((directory / "slots").glob("slot-*.lock")))
        self.assertGreaterEqual(batch.session_count(), 4)
        self.assertLessEqual(batch.live_peak(), SLOTS)


class Cut(Exception):
    """Raised by a fake spawner where a killed batch would have stopped."""


class FakeChild:
    """What `_ended` reads of a child: a finished process with its exit code, and out/err files holding the result line."""

    def __init__(self, code: int, line: dict) -> None:
        self.returncode = code
        self.out, self.err = tempfile.TemporaryFile(), tempfile.TemporaryFile()
        self.out.write((json.dumps(line) + "\n").encode("utf-8"))

    def poll(self) -> int:
        return self.returncode


class FakeSpawner:
    """Stands in for `engine_batch._spawn`: records the issues it starts, each ending done with a line of its own,
    except those of `conflicts`, which end at the `sync` stop asking the owner, those of `held`, whose run another
    process holds (exit 4), those of `killed`, which die of SIGKILL, and those of `stopped`, which end at
    `stopped-by-request`; `cut_at` is the issue whose start raises `Cut`."""

    def __init__(self, cut_at: int | None = None, conflicts: tuple[int, ...] = (),
                 held: tuple[int, ...] = (), killed: tuple[int, ...] = (), stopped: tuple[int, ...] = ()) -> None:
        self.started: list[int] = []
        self.cut_at = cut_at
        self.conflicts = conflicts
        self.held = held
        self.killed = killed
        self.stopped = stopped

    def __call__(self, issue: int, directory: Path) -> engine_batch.Child:
        self.started.append(issue)
        if issue == self.cut_at:
            raise Cut(issue)
        if issue in self.held:
            child = FakeChild(engine_batch.EXIT_RUNNING, {"detail": f"Issue #{issue} is held by another process."})
        elif issue in self.killed:
            child = FakeChild(-signal.SIGKILL, {})
        elif issue in self.stopped:
            child = FakeChild(engine_batch.EXIT_STOP, {"end": "stopped-by-request", "need": None, "run": None,
                                                       "detail": f"Issue #{issue} was stopped."})
        elif issue in self.conflicts:
            child = FakeChild(engine_batch.EXIT_STOP, {"end": "sync", "need": "owner-decision", "run": None,
                                                       "detail": f"Issue #{issue} met a conflict in a.txt."})
        else:
            child = FakeChild(0, {"end": "done", "need": None, "detail": f"Issue #{issue} landed.", "run": None})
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


class EngineBatchStepTest(unittest.TestCase):
    """The decisions of `engine batch` called in process: the ledger on a temporary HOME, the children faked."""

    ISSUES = [41, 42, 43]

    def setUp(self) -> None:
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        patches = [mock.patch.dict(os.environ, {"HOME": home.name}), mock.patch.object(engine_batch, "_sleep"),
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

    def test_the_start_needs_of_three_issues_are_asked_as_one_round_before_any_child_and_an_issue_without_one_starts_at_once(
            self) -> None:
        body = engine_needs.Entry(41, "Decide the greeting wording", False)
        manager = engine_needs.Entry(43, "the DNS token", True)
        facts = {n: engine_batch_intake.IssueFacts(n, "open", [], True, (body,) if n == 41 else ())
                 for n in self.ISSUES}

        def new_batch(spawner: FakeSpawner, ask: FakeAsk) -> tuple[int, dict]:
            return engine_batch._batch("example/fixture", "example/fixture", self.ISSUES, 3, False, facts, spawner,
                                       FakePost(), ask=ask, needs=[manager])

        spawner = FakeSpawner()
        ask = FakeAsk(spawner)
        code, table = new_batch(spawner, ask)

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
            new_batch(again, cut_ask)
        self.assertEqual(len(cut_ask.calls), 1)  # a new batch, its rows all final before, asks again
        continued = FakeSpawner()
        engine_batch._batch("example/fixture", "example/fixture", self.ISSUES, 3, False, None, continued,
                            FakePost(), ask=cut_ask)
        self.assertEqual((len(cut_ask.calls), continued.started), (1, [41, 42, 43]))

        # The console refuses the round: nothing waits, and both entries come back with the reason.
        refused = FakeSpawner()
        refusing = FakeAsk(refused, error="a round of questions is already open")
        code, table = new_batch(refused, refusing)
        self.assertEqual(refused.started, [41, 42, 43])
        self.assertEqual(table["start_needs"], [
            {"issue": 41, "text": "Decide the greeting wording", "credential": False, "source": "issue",
             "reason": "a round of questions is already open"},
            {"issue": 43, "text": "the DNS token", "credential": True, "source": "manager",
             "reason": "a round of questions is already open"}])
