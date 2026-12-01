"""Contract tests for `engine batch` (#2063): a batch runs its issues as child `engine deliver` runs on the stubbed world.

Each case runs `engine batch` as a child process against the fixture project, the fake tracker and pull-request forge
and the real lifecycle guard (`tests/engine_stubbed_batch.py`), which counts the sessions the launcher stand-in has
open at once.
"""

from __future__ import annotations

import json
import unittest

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
