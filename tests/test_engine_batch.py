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
import time
import unittest
from pathlib import Path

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
