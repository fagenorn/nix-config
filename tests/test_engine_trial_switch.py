"""Contract tests for the trial-switch record of an engine run (#2525).

Every run records which trial switches were on, on its first event (`run_started`) and in its history line
(`trials`); the host sets at most one switch through `ENGINE_TRIAL_SWITCH`, and with none set every switch reads off.
The ledger and the history line are measured here; the runs of the whole engine on the fixture project, which need the
.NET claim tool, are in `tests/test_engine_trial_switch_on_dotnet.py`.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine, engine_housekeeping, engine_ledger, engine_runs, engine_shell, engine_trials
from tests.engine_fixture import AdoptedFixtures
from tests.engine_stubbed_world import StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # one case runs the engine on the fixture project; the full runs are in the `_on_dotnet` sibling

FIXTURES = AdoptedFixtures()
ALL_OFF: dict[str, bool] = {}  # no trial declares a switch, so a new run records none


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


NOW = datetime(2026, 12, 9, 10, tzinfo=timezone.utc)
ON_NAME = "plan-review"  # an ended switch: a run made while it ran recorded it


class ReadTest(unittest.TestCase):
    def test_with_none_set_every_switch_reads_off(self):
        self.assertEqual(engine_trials.read({}), ALL_OFF)
        self.assertEqual(engine_trials.read({engine_trials.ENV: ""}), ALL_OFF)
        self.assertEqual(set(ALL_OFF), set(engine_trials.SWITCHES))

    def test_a_name_no_trial_declares_is_refused_not_read_as_off(self):
        with self.assertRaises(engine_trials.TrialError):
            engine_trials.read({engine_trials.ENV: "no-such-trial"})

    def test_the_ended_one_builder_trial_declares_no_switch_and_a_host_naming_it_is_refused(self):
        self.assertNotIn("one-builder", engine_trials.SWITCHES)
        with self.assertRaises(engine_trials.TrialError):
            engine_trials.read({engine_trials.ENV: "one-builder"})

    def test_the_ended_mechanical_fix_and_plan_review_trials_declare_no_switch_and_a_host_naming_either_is_refused(self):
        self.assertEqual(engine_trials.SWITCHES, ())
        for name in ("mechanical-fix", "plan-review"):
            with self.subTest(name):
                self.assertIn(name, engine_trials.ENDED)
                with self.assertRaises(engine_trials.TrialError) as refused:
                    engine_trials.read({engine_trials.ENV: name})
                self.assertIn(engine_trials.ENV, str(refused.exception))
        self.assertEqual(engine_trials.read({}), {})

    def test_a_list_of_names_is_refused_because_only_one_is_named_at_a_time(self):
        with self.assertRaises(engine_trials.TrialError):
            engine_trials.read({engine_trials.ENV: ",".join(engine_trials.ENDED)})


class RefusalTest(unittest.TestCase):
    def test_a_host_switch_no_trial_declares_refuses_the_run_before_it_creates_one(self):
        run = StubbedRun(self, fixtures=FIXTURES)
        run.env[engine_trials.ENV] = "no-such-trial"

        done = run.deliver()

        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn(engine_trials.ENV, done.stderr)
        self.assertEqual(run.run_dirs(), [])


def create(root: Path, **given):
    return engine_ledger.create_run(
        project="example/engine", issue=41, procedure="direct", procedures_dir=engine.PROCEDURES_DIR,
        platform_revision="rev", host="host", inputs={}, now=NOW, root=root, **given)


class CreateTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "runs"

    def test_a_run_created_with_the_trial_record_has_it_as_its_first_event_and_in_its_history_line(self):
        run = create(self.root, trials={**ALL_OFF, ON_NAME: True})

        events = engine_ledger.replay(run / "events.jsonl")
        self.assertEqual(events, [{"event": "run_started", "at": "2026-12-09T10:00:00Z",
                                   "trials": {**ALL_OFF, ON_NAME: True}}])
        engine_ledger.append_event(run, {"event": "run_done", "at": "2026-12-09T11:00:00Z"})
        state = engine_ledger.fold(engine_ledger.read_run(run), engine_ledger.replay(run / "events.jsonl"),
                                   lambda pid, started: False)
        line = engine_housekeeping.history_line(state, NOW)
        self.assertEqual(line["trials"], {**ALL_OFF, ON_NAME: True})
        self.assertTrue(set(engine_housekeeping.HISTORY_MEMBERS) <= set(line))

    def test_a_run_created_without_the_record_has_no_first_event_and_a_line_without_trials(self):
        run = create(self.root)

        self.assertEqual(engine_ledger.replay(run / "events.jsonl"), [])
        engine_ledger.append_event(run, {"event": "run_done", "at": "2026-12-09T11:00:00Z"})
        state = engine_ledger.fold(engine_ledger.read_run(run), engine_ledger.replay(run / "events.jsonl"),
                                   lambda pid, started: False)
        self.assertNotIn("trials", engine_housekeeping.history_line(state, NOW))

    def test_a_child_of_a_run_made_before_the_record_records_every_switch_off_whatever_the_host_has_now(self):
        run = create(self.root)

        for named in (ON_NAME, "no-such-switch"):
            with self.subTest(named), mock.patch.dict(os.environ, {engine_trials.ENV: named}):
                self.assertEqual(engine_shell._trials_of(run), ALL_OFF)

    def test_a_child_of_a_run_with_the_record_records_its_switches(self):
        run = create(self.root, trials={**ALL_OFF, ON_NAME: True})

        with mock.patch.dict(os.environ, {engine_trials.ENV: ""}):
            self.assertEqual(engine_shell._trials_of(run), {**ALL_OFF, ON_NAME: True})

    def test_a_run_whose_first_event_records_the_ended_one_builder_switch_still_loads_and_keeps_its_record(self):
        legacy = {**ALL_OFF, "one-builder": True}
        run = create(self.root, trials=legacy)
        engine_ledger.append_event(run, {"event": "run_done", "at": "2026-12-09T11:00:00Z"})

        events = engine_ledger.replay(run / "events.jsonl")
        state = engine_ledger.fold(engine_ledger.read_run(run), events, lambda pid, started: False)

        self.assertEqual(events[0]["trials"], legacy)
        self.assertEqual(engine_trials.recorded(events), legacy)
        self.assertEqual(dict(state.trials), legacy)
        self.assertEqual(engine_shell._trials_of(run), legacy)
        self.assertEqual(engine_housekeeping.history_line(state, NOW)["trials"], legacy)

    def test_review_calibration_is_no_trial_switch_and_a_run_that_recorded_it_still_loads_and_continues(self):
        self.assertNotIn("review-calibration", engine_trials.SWITCHES)
        with self.assertRaises(engine_trials.TrialError):
            engine_trials.read({engine_trials.ENV: "review-calibration"})
        old = {**ALL_OFF, "review-calibration": True}
        run = create(self.root, trials=old)

        events = engine_ledger.replay(run / "events.jsonl")
        self.assertEqual(engine_trials.recorded(events), old)
        state = engine_ledger.fold(engine_ledger.read_run(run), events, lambda pid, started: False)
        self.assertEqual(state.trials, old)
        with mock.patch.dict(os.environ, {engine_trials.ENV: ""}):
            self.assertEqual(engine_shell._trials_of(run), old)   # a child of the run records it, and runs
        engine_ledger.append_event(run, {"event": "run_done", "at": "2026-12-09T11:00:00Z"})
        self.assertEqual(engine_housekeeping.history_line(
            engine_ledger.fold(engine_ledger.read_run(run), engine_ledger.replay(run / "events.jsonl"),
                               lambda pid, started: False), NOW)["trials"], old)

    def test_the_issue_read_baseline_is_still_found_behind_the_trial_record(self):
        run = create(self.root, trials=ALL_OFF)
        engine_ledger.append_event(run, {"event": "issue_read", "at": "2026-12-09T10:00:00Z",
                                         "state": "open", "digest": "0123456789abcdef"})

        same = engine_housekeeping.IssueReading("open", "0123456789abcdef")
        edited = engine_housekeeping.IssueReading("open", "fedcba9876543210")
        self.assertFalse(engine_runs.moved(run, same))
        self.assertTrue(engine_runs.moved(run, edited))


class LedgerTest(unittest.TestCase):
    def test_run_started_is_a_valid_event_that_is_not_decisive_for_a_resume(self):
        event = {"event": "run_started", "at": "2026-12-09T10:00:00Z", "trials": ALL_OFF}

        self.assertEqual(engine_ledger.validate_event(event), event)
        self.assertIn("run_started", engine_ledger.NOT_DECISIVE)
        with self.assertRaises(engine_ledger.LedgerError):
            engine_ledger.validate_event({**event, "trials": {"one-builder": "yes"}})


if __name__ == "__main__":
    unittest.main()
