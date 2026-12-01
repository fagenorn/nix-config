"""Contract tests for `engine batch` (#2063): a batch runs its issues as child `engine deliver` runs on the stubbed world.

Each case runs `engine batch` as a child process against the fixture project, the fake tracker and pull-request forge
and the real lifecycle guard (`tests/engine_stubbed_batch.py`), which counts the sessions the launcher stand-in has
open at once.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_batch, engine_batch_intake, engine_shell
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

    def three_on_one_slot(self, asleep: int | None = 41) -> StubbedBatch:
        """Three free issues on one declared slot; the `implement` session of issue `asleep` (the first by default,
        none when None) sleeps until it is stopped."""
        batch = StubbedBatch(self, [BatchIssue(41, "Add a greeting"), BatchIssue(42, "Add a farewell"),
                                    BatchIssue(43, "Add a salutation")], slots=1, fixtures=FIXTURES)
        if asleep is not None:
            scenario = batch.tmp / f"scenario-{asleep}.json"
            replies = json.loads(scenario.read_text("utf-8"))
            replies["implement"]["sleep"] = 600
            scenario.write_text(json.dumps(replies), encoding="utf-8")
        return batch

    def started(self, batch: StubbedBatch, asleep: int = 41) -> subprocess.Popen:
        """`engine batch 41 42 43` started beside the test, once the session of issue `asleep` is asleep."""
        process = subprocess.Popen([sys.executable, "-m", "agent_tools.delivery.engine", "batch", "41", "42", "43"],
                                   cwd=batch.fixture.root, env=batch._engine_env(None), stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        self.addCleanup(process.communicate)
        self.addCleanup(process.kill)
        self.addCleanup(batch.end_started)
        deadline = time.monotonic() + 300
        while not (batch.tmp / f"launches-{asleep}.log.slept" / "implement").exists():
            self.assertIsNone(process.poll(), "the batch ended before the first child's session started")
            self.assertLess(time.monotonic(), deadline, "the sleeping child's session never started")
            time.sleep(0.05)
        return process

    def test_after_a_child_dies_no_further_issue_starts(self) -> None:
        killed = self.three_on_one_slot()
        process = self.started(killed)
        (first,) = killed.runs()
        os.kill(json.loads((first / "lock").read_text("utf-8"))["pid"], signal.SIGKILL)
        stdout, stderr = process.communicate(timeout=300)

        self.assertEqual(process.returncode, 3, stdout + stderr)
        rows = {row["issue"]: row for row in json.loads(stdout)["rows"]}
        self.assertEqual({n: row["end"] for n, row in rows.items()},
                         {41: "failed", 42: "not-admitted", 43: "not-admitted"})
        for number in (42, 43):
            self.assertIn("#41", rows[number]["detail"])
            self.assertIsNone(rows[number]["run"])
            self.assertEqual(killed.issue_launches(number), [])
        self.assertEqual([run.name.split("-")[0] for run in killed.runs()], ["41"])
        (directory,) = killed.batch_dirs()
        events = killed.batch_events(directory)
        self.assertEqual([(e["event"], e.get("issue")) for e in events if e["event"] != "intake"],
                         [("admitted", 41), ("ended", 41), ("ended", 42), ("ended", 43)])
        ended = {e["issue"]: e for e in events if e["event"] == "ended"}
        self.assertEqual(ended[41]["exit"], -signal.SIGKILL)
        self.assertEqual({n: ended[n]["end"] for n in (42, 43)}, {42: "not-admitted", 43: "not-admitted"})

        stopped = self.three_on_one_slot()
        process = self.started(stopped)
        asked = subprocess.run([sys.executable, "-m", "agent_tools.delivery.engine", "stop", "41"],
                               cwd=stopped.fixture.root, env=stopped._engine_env(None), capture_output=True,
                               text=True, timeout=60)
        self.assertEqual(asked.returncode, 0, asked.stdout + asked.stderr)
        stdout, stderr = process.communicate(timeout=600)

        self.assertEqual(process.returncode, 3, stdout + stderr)
        rows = {row["issue"]: row for row in json.loads(stdout)["rows"]}
        self.assertEqual({n: row["end"] for n, row in rows.items()},
                         {41: "stopped-by-request", 42: "done", 43: "done"})
        self.assertEqual(sorted(run.name.split("-")[0] for run in stopped.runs()), ["41", "42", "43"])
        (directory,) = stopped.batch_dirs()
        self.assertEqual([(e["event"], e.get("issue")) for e in stopped.batch_events(directory)
                          if e["event"] != "intake"],
                         [("admitted", 41), ("ended", 41), ("admitted", 42), ("ended", 42),
                          ("admitted", 43), ("ended", 43)])

    def test_a_batch_cut_while_children_run_and_continued_starts_no_finished_child_again_and_returns_the_same_table(
            self) -> None:
        cut = self.three_on_one_slot(asleep=42)
        process = self.started(cut, asleep=42)
        process.kill()
        process.communicate()
        (directory,) = cut.batch_dirs()
        before = {run.name.split("-")[0]: run.name for run in cut.runs()}
        self.assertEqual(sorted(before), ["41", "42"])
        pid = json.loads((cut.runs()[1] / "lock").read_text("utf-8"))["pid"]
        os.kill(pid, signal.SIGKILL)  # the interrupted child, which the cut batch left running
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        launches_of_41 = cut.issue_launches(41)
        sessions_of_41 = len([line for line in (cut.tmp / "sessions.log").read_text("utf-8").splitlines()
                              if line == "start 41"])
        events_of_41 = len(cut.events(cut.runs()[0]))
        self.assertEqual([(e["event"], e.get("issue")) for e in cut.batch_events(directory) if e["event"] != "intake"],
                         [("admitted", 41), ("ended", 41), ("admitted", 42)])

        continued = cut.run_batch("41", "42", "43")

        self.assertEqual(continued.returncode, 0, continued.stdout + continued.stderr)
        table = cut.line(continued)
        self.assertEqual(cut.batch_dirs(), [directory])
        self.assertEqual(table["batch"], directory.name)
        self.assertEqual(len(cut.runs()), 3)
        self.assertEqual({n: name for n, name in {run.name.split("-")[0]: run.name for run in cut.runs()}.items()
                          if n in before}, before)
        self.assertEqual(cut.issue_launches(41), launches_of_41)
        self.assertEqual(len([line for line in (cut.tmp / "sessions.log").read_text("utf-8").splitlines()
                              if line == "start 41"]), sessions_of_41)
        self.assertEqual(len(cut.events(cut.runs()[0])), events_of_41)
        self.assertEqual([(e["event"], e.get("issue")) for e in cut.batch_events(directory) if e["event"] != "intake"],
                         [("admitted", 41), ("ended", 41), ("admitted", 42), ("admitted", 42), ("ended", 42),
                          ("admitted", 43), ("ended", 43)])
        self.assertEqual(sorted(pull["state"] for pull in cut.pulls()), ["MERGED"] * 3)

        uncut = self.three_on_one_slot(asleep=None)
        whole = uncut.run_batch("41", "42", "43")
        self.assertEqual(whole.returncode, 0, whole.stdout + whole.stderr)

        def shown(batch: dict) -> list[dict]:
            """The table's rows, each run named by its issue only: a run id carries the instant and a token."""
            return [{**row, "run": row["run"].split("-")[0]} for row in batch["rows"]]

        self.assertEqual(shown(table), shown(uncut.line(whole)))

    def conflicted(self) -> StubbedBatch:
        """A batch of issue 41 alone whose landing is behind `main` and whose sync session is blocked: the child ends
        at the `sync` stop."""
        batch = StubbedBatch(self, [BatchIssue(41, "Add a greeting")], slots=1, fixtures=FIXTURES, advance_main=1)
        scenario = batch.tmp / "scenario-41.json"
        replies = json.loads(scenario.read_text("utf-8"))
        replies["lock-sync"] = {"reply": {"status": "blocked", "notes": "n", "tests": []}}
        scenario.write_text(json.dumps(replies), encoding="utf-8")
        return batch

    def test_an_unattended_batch_posts_one_conflict_prompt_and_an_attended_one_returns_it_on_the_row(self) -> None:
        unattended = self.conflicted()

        first = unattended.run_batch("--unattended", "41")

        self.assertEqual(first.returncode, 3, first.stdout + first.stderr)
        (row,) = unattended.line(first)["rows"]
        self.assertEqual((row["end"], row["need"]), ("sync", "owner-decision"), row)
        self.assertNotIn("owner_ask", row)
        (marker,) = unattended.owner_actions(41)
        self.assertEqual((marker.fields["reason"], marker.fields["issue"]), ("conflict", "41"))
        (directory,) = unattended.batch_dirs()
        self.assertEqual(marker.fields["holder"].split("/", 1)[1], directory.name)
        self.assertIn("#41", marker.body)

        again = unattended.run_batch("--unattended", "41")

        self.assertEqual(again.returncode, 3, again.stdout + again.stderr)
        self.assertEqual(unattended.line(again)["rows"][0]["end"], "sync")
        self.assertEqual(len(unattended.owner_actions(41)), 1)

        attended = self.conflicted()

        asked = attended.run_batch("41")

        self.assertEqual(asked.returncode, 3, asked.stdout + asked.stderr)
        (row,) = attended.line(asked)["rows"]
        self.assertEqual(row["end"], "sync")
        self.assertEqual(row["owner_ask"]["reason"], "conflict")
        self.assertTrue(row["owner_ask"]["items"] and all("#41" in item for item in row["owner_ask"]["items"]), row)
        self.assertEqual(attended.owner_actions(41), [])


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
    except those of `conflicts`, which end at the `sync` stop asking the owner; `cut_at` is the issue whose start
    raises `Cut`."""

    def __init__(self, cut_at: int | None = None, conflicts: tuple[int, ...] = (),
                 held: tuple[int, ...] = ()) -> None:
        self.started: list[int] = []
        self.cut_at = cut_at
        self.conflicts = conflicts
        self.held = held

    def __call__(self, issue: int, directory: Path) -> engine_batch.Child:
        self.started.append(issue)
        if issue == self.cut_at:
            raise Cut(issue)
        if issue in self.held:
            child = FakeChild(engine_batch.EXIT_RUNNING, {"detail": f"Issue #{issue} is held by another process."})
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

    def batch(self, name: str, waits: dict[int, int] | None = None
              ) -> tuple[Path, engine_batch.Ledger, engine_batch_intake.Intake]:
        """A new batch of the three issues (`waits` maps an issue to the open blocker it waits on), its identity and
        intake written as `run` writes them."""
        directory = engine_batch.batches_root() / name
        directory.mkdir(parents=True)
        (directory / "batch.json").write_text(
            json.dumps({"attended": True, "issues": self.ISSUES, "project": "example/fixture"}), encoding="utf-8")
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
