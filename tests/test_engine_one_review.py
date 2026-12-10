"""Contract tests for the one-review trial (#2485): the arm of a run, recorded once when the root run is created."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.delivery import engine, engine_housekeeping, engine_ledger, engine_shell, engine_trials

TIER = "fast"  # ledgers are written to a temporary directory; no repository is built and no child runs

NOW = datetime(2026, 12, 10, 10, tzinfo=timezone.utc)
PROJECT = "example/engine"
# sha256("example/engine#1") is even and sha256("example/engine#2") is odd (read with `shasum -a 256`, not the code).
TRIAL_ISSUE, CONTROL_ISSUE = 1, 2
OFF = {name: False for name in engine_trials.SWITCHES}
ON = {**OFF, "one-review": True}


def create(root: Path, issue: int, **given):
    return engine_ledger.create_run(
        project=PROJECT, issue=issue, procedure="direct", procedures_dir=engine.PROCEDURES_DIR,
        platform_revision="rev", host="host", inputs={}, now=NOW, root=root, **given)


def line_of(run: Path) -> dict:
    engine_ledger.append_event(run, {"event": "run_done", "at": "2026-12-10T11:00:00Z"})
    state = engine_ledger.fold(engine_ledger.read_run(run), engine_ledger.replay(run / "events.jsonl"),
                               lambda pid, started: False)
    return engine_housekeeping.history_line(state, NOW)


class ArmTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "runs"

    def test_each_issue_lands_in_one_arm_by_its_hash_every_time_and_its_runs_record_it(self):
        self.assertEqual(engine_trials.CONTROLLED, ("one-review",))
        self.assertIn("one-review", engine_trials.SWITCHES)
        for issue, arm in ((TRIAL_ISSUE, "trial"), (CONTROL_ISSUE, "control")):
            for _ in range(2):
                self.assertEqual(engine_trials.key(PROJECT, issue), f"{PROJECT}#{issue}")
                self.assertEqual(engine_trials.arm(PROJECT, issue), arm)

        for issue, arm in ((TRIAL_ISSUE, "trial"), (CONTROL_ISSUE, "control")):
            key = f"{PROJECT}#{issue}"
            record = engine_trials.record(ON, PROJECT, issue)
            self.assertEqual(record, {"arm": arm, "arm_key": key})
            root = create(self.root, issue, trials=ON, **record)
            self.assertEqual(engine_ledger.replay(root / "events.jsonl")[0],
                             {"event": "run_started", "at": "2026-12-10T10:00:00Z", "trials": ON,
                              "arm": arm, "arm_key": key})
            # the child copies the root's record, whatever the host has set now
            child = create(self.root, issue, **engine_shell._trials_of(root))
            self.assertEqual(engine_ledger.replay(child / "events.jsonl")[0]["arm"], arm)
            self.assertEqual(engine_ledger.replay(child / "events.jsonl")[0]["arm_key"], key)
            for run in (root, child):
                line = line_of(run)
                self.assertEqual((line["arm"], line["arm_key"]), (arm, key))

    def test_with_the_switch_off_no_arm_is_recorded(self):
        self.assertEqual(engine_trials.record(OFF, PROJECT, TRIAL_ISSUE), {})
        root = create(self.root, TRIAL_ISSUE, trials=OFF, **engine_trials.record(OFF, PROJECT, TRIAL_ISSUE))

        self.assertEqual(engine_ledger.replay(root / "events.jsonl"),
                         [{"event": "run_started", "at": "2026-12-10T10:00:00Z", "trials": OFF}])
        line = line_of(root)
        self.assertNotIn("arm", line)
        self.assertNotIn("arm_key", line)
        self.assertEqual(engine_shell._trials_of(root), {"trials": OFF})

    def test_a_run_made_before_the_record_has_no_arm_and_a_malformed_arm_is_refused(self):
        old = create(self.root, TRIAL_ISSUE)

        self.assertEqual(engine_shell._trials_of(old), {"trials": OFF})
        for bad in ({"arm": "both", "arm_key": "a#1"}, {"arm": "trial", "arm_key": ""}):
            with self.assertRaises(engine_ledger.LedgerError):
                engine_ledger.validate_event({"event": "run_started", "at": "2026-12-10T10:00:00Z",
                                              "trials": ON, **bad})


if __name__ == "__main__":
    unittest.main()
