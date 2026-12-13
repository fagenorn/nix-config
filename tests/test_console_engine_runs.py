"""The console's engine run reader: one reading per run from the engine's own fold, read incrementally."""

import contextlib
import dataclasses
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.console import console, deliveries, engine_runs, guest, inbox, service, sprint, sprints, view
from agent_tools.console.engine_runs import NO_ENGINE, EngineRuns, SprintEngine
from agent_tools.console.event_log import Event
from agent_tools.delivery import engine, engine_ledger, engine_stop, procedure_check, procedure_terms
from agent_tools.delivery.engine_ledger import RunState
from agent_tools.hosts import build_slot

from . import console_test_support as support
from . import test_console_page as page
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_view import open_item

TIER = "fast"

FIXTURES = Path(__file__).parent / "fixtures/console/engine-runs"
PROCEDURES = Path(__file__).resolve().parents[1] / "python/agent_tools/delivery/procedures"
WHO_STATEMENTS = {"needs you", "held on request", "waiting for its turn", "its manager is working on it", "done"}
HOLDER = {"pid": 4242, "started": "2026-11-21T16:00:00Z"}
RUN_ID = "41-20261121T160000Z-ab12"
START_MS = int(datetime(2026, 11, 21, 16, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
RUN_STARTED_AT = "2026-11-21T16:00:00Z"  # RUN_ID's start stamp, 20261121T160000Z
QUEUED_SINCE = "2026-11-12T10:01:00Z"  # the `at` of the wait in sprint-host-build-queued.jsonl
LAST_AT = "2026-11-21T16:00:01Z"
LAST_MS = START_MS + 1000
DAY_MS = 24 * 60 * 60 * 1000


def LIVE(pid, started):
    return True


def DEAD(pid, started):
    return False


def make_run(root, name, events_fixture, *, issue=41, project="acme/app", sequence=1, parent=None,
             holder=HOLDER):
    run_dir = Path(root) / name
    run_dir.mkdir(parents=True)
    document = {member: "x" for member in engine_ledger.RUN_MEMBERS}
    document.update(inputs={}, issue=issue, project=project, run=name, sequence=sequence,
                    started="2026-11-21T16:00:00Z")
    if parent is not None:
        document[engine_ledger.PARENT_MEMBER] = parent
    (run_dir / "run.json").write_text(json.dumps(document, separators=(",", ":")))
    if events_fixture is not None:
        shutil.copyfile(FIXTURES / events_fixture, run_dir / "events.jsonl")
    if holder is not None:
        (run_dir / "lock").write_text(json.dumps(holder, separators=(",", ":")))
    return run_dir


def poll_state(events_fixture, alive, **kwargs):
    with tempfile.TemporaryDirectory() as tmp:
        make_run(tmp, RUN_ID, events_fixture, **kwargs)
        return EngineRuns(Path(tmp), alive=alive).poll().states[0]


def bare_state(**members):
    values = dict(run=RUN_ID, project="acme/app", issue=41, stage=None, step=None, wait=None,
                  stop=None, done=False, last_event=None, process=None, alive=False)
    values.update(members)
    return RunState(**values)


def line(**event):
    return json.dumps(event, sort_keys=True, separators=(",", ":")).encode() + "\n".encode()


def step_line(at="2026-11-21T16:00:02Z"):
    return line(at=at, event="step_entered", stage="verifying", step="verify", visit=1)


class ModuleRulesTest(unittest.TestCase):
    def test_each_rule_id_of_the_module_docstring_names_one_rule(self):
        ids = re.findall(r"^- (P\d+)\. ", engine_runs.__doc__, re.M)
        self.assertTrue(ids)
        self.assertEqual(sorted({i for i in ids if ids.count(i) > 1}), [])


class ReadingTest(unittest.TestCase):
    def test_each_recorded_file_reads_its_one_reading(self):
        cases = {
            "moving.jsonl": (LIVE, "moving", "its manager is working on it, planning"),
            "waiting.jsonl": (LIVE, "waiting", "waiting for its turn, building"),
            "stopped.jsonl": (LIVE, "stopped", "its manager is working on it"),
            "not-running.jsonl": (DEAD, "stopped", "its manager is working on it"),
            "done.jsonl": (LIVE, "done", "done"),
        }
        for fixture, (probe, reading, text) in cases.items():
            with self.subTest(fixture=fixture):
                entry = engine_runs.engine_entry(poll_state(fixture, probe), None)
                self.assertEqual((entry["reading"], entry["text"]), (reading, text))
                self.assertEqual(reading in engine_runs.READINGS, True)
                lowered = json.dumps(entry).lower()
                self.assertNotIn("quiet", lowered)
                self.assertNotIn("stuck", lowered)

    def _stopped_at_dirty(self, **members):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = make_run(tmp, RUN_ID, None)
            (run_dir / "events.jsonl").write_bytes(step_line() + line(
                at="2026-11-21T16:00:03Z", event="stop_reached", step="start", stop="dirty",
                need="owner-decision", **members))
            state = EngineRuns(Path(tmp), alive=LIVE).poll().states[0]
            return engine_runs.engine_entry(state, None)

    def test_a_stop_reads_one_statement_naming_who_acts_whether_or_not_it_is_answerable(self):
        for answerable in (False, True):
            members = {} if answerable else {"answerable": False}
            with self.subTest(answerable=answerable):
                entry = self._stopped_at_dirty(**members)
                self.assertEqual((entry["text"], entry["reading"], entry["who"]),
                                 ("its manager is working on it", "stopped", "manager"))

    def test_every_stop_kind_reads_one_statement_naming_who_acts(self):
        declared = {(name, json.dumps(spec, sort_keys=True)): (name, spec)
                    for path in PROCEDURES.glob("*.json")
                    for name, spec in json.loads(path.read_text(encoding="utf-8")).get("stops", {}).items()}
        self.assertGreaterEqual(len(declared), 60)
        cases = list(declared.values())
        for name in (*procedure_terms.ENGINE_STOPS, engine_stop.STOPPED_BY_REQUEST, procedure_terms.NO_RECORD):
            cases += [(name, {"need": need}) for need in procedure_check.NEEDS]
        needs, answerables = set(), set()
        for name, spec in cases:
            stop = {"name": name, "need": spec["need"]}
            if "answerable" in spec:
                stop["answerable"] = spec["answerable"]
            needs.add(spec["need"])
            answerables.add(spec.get("answerable", True))
            with self.subTest(stop=name, spec=spec):
                text = engine_runs.line_text(bare_state(stage="landing", stop=stop, last_event=LAST_AT))
                self.assertIn(text, WHO_STATEMENTS)
                self.assertNotIn(name, text)
                self.assertNotIn(name.replace("-", " "), text)
                self.assertNotRegex(text.lower(), "continue|retry")
        self.assertEqual((needs, answerables), (set(procedure_check.NEEDS), {True, False}))
        self.assertEqual(engine_runs.WHO_TEXT, {"request": "held on request", "turn": "waiting for its turn",
                                                "you": "needs you", "manager": "its manager is working on it",
                                                "done": "done"})

    def test_the_console_names_the_request_stop_as_the_engine_does(self):
        self.assertEqual(engine_runs.STOPPED_BY_REQUEST, engine_stop.STOPPED_BY_REQUEST)

    def test_the_pinned_stops_read_their_statement(self):
        expected = {("awaiting-look", "owner-look"): "needs you",
                    ("stopped-by-request", "retry"): "held on request",
                    ("land-contended", "retry"): "waiting for its turn",
                    ("hold", "owner-decision"): "its manager is working on it",
                    ("close-out", "owner-decision"): "its manager is working on it",
                    ("plan-refused", "owner-decision"): "its manager is working on it",
                    ("ineligible", "owner-decision"): "its manager is working on it",
                    ("claim-lost", "nothing"): "done",
                    ("no-record", "retry"): "its manager is working on it",
                    ("engine-fault", "retry"): "its manager is working on it"}
        for (name, need), text in expected.items():
            with self.subTest(stop=name):
                state = bare_state(stage="landing", stop={"name": name, "need": need}, last_event=LAST_AT)
                self.assertEqual(engine_runs.line_text(state), text)
        self.assertEqual(engine_runs.line_text(bare_state(stage="done", done=True, last_event=LAST_AT)), "done")

    def test_a_moving_or_waiting_run_reads_its_statement_then_its_stage_words(self):
        moving = bare_state(stage="building", engine_alive=True, last_event=LAST_AT)
        self.assertEqual(engine_runs.line_text(moving), "its manager is working on it, building")
        self.assertEqual(engine_runs.engine_entry(moving, None)["who"], "manager")
        waiting = bare_state(stage="landing", engine_alive=True, last_event=LAST_AT,
                             wait={"wait": "lock", "since": LAST_AT, "until": None})
        self.assertEqual(engine_runs.line_text(waiting), "waiting for its turn, going in")
        self.assertEqual(engine_runs.engine_entry(waiting, None)["who"], "turn")

    def test_a_stopped_line_keeps_the_unread_suffix(self):
        state = bare_state(stage="setup", engine_alive=True, last_event=LAST_AT,
                           stop={"name": "dirty", "need": "owner-decision", "answerable": False},
                           answer_unread="verify-fix")
        self.assertEqual(engine_runs.line_text(state), "its manager is working on it")
        self.assertEqual(engine_runs.engine_entry(state, None)["unread"], "an answer given to it was not taken up")
        self.assertIsNone(engine_runs.engine_entry(bare_state(stage="setup", engine_alive=True, last_event=LAST_AT), None)["unread"])

    def test_a_faulted_or_crashed_run_reads_stopped_waiting_on_a_retry(self):
        for fixture, probe, text in (("faulted.jsonl", DEAD, "its manager is working on it"),
                                     ("crashed.jsonl", DEAD, "its manager is working on it")):
            with self.subTest(fixture=fixture):
                entry = engine_runs.engine_entry(poll_state(fixture, probe), None)
                self.assertEqual((entry["reading"], entry["text"], entry["need"]), ("stopped", text, "retry"))
                self.assertEqual(sprint.words_found(entry["text"]), [])

    def test_a_live_engine_walking_on_past_a_fault_reads_moving(self):
        state = poll_state("faulted.jsonl", LIVE, holder={"pid": 4242, "started": "2026-11-21T16:00:03Z"})
        self.assertEqual(engine_runs.reading(state), "moving")

    def test_a_live_pid_in_the_faulting_process_own_lock_still_reads_the_fault(self):
        self.assertEqual(engine_runs.reading(poll_state("faulted.jsonl", LIVE)), "stopped")

    def test_the_entry_has_exactly_its_members(self):
        entry = engine_runs.engine_entry(poll_state("moving.jsonl", LIVE), None)
        self.assertEqual(entry, {
            "run_id": RUN_ID, "issue": 41, "stage": "planning", "stage_text": "planning",
            "reading": "moving", "text": "its manager is working on it, planning", "since": None, "unread": None,
            "who": "manager", "wait_until": None,
            "need": None, "last_event_at": LAST_AT, "spend": None,
            "tests_measured": None, "tests_reason": None})

    def test_a_live_engine_forty_minutes_into_a_step_reads_moving_and_no_line_says_quiet_or_stuck(self):
        state = poll_state("moving.jsonl", LIVE)
        entry = engine_runs.engine_entry(state, START_MS + 40 * 60 * 1000)
        self.assertEqual((entry["reading"], entry["text"]), ("moving", "its manager is working on it, planning"))
        lowered = json.dumps(entry).lower()
        self.assertNotIn("quiet", lowered)
        self.assertNotIn("stuck", lowered)

    def test_each_stage_reads_in_its_own_words_and_a_fan_out_reads_its_task(self):
        self.assertEqual(procedure_check.STAGES, (
            "setup", "planning", "plan review", "building", "final review", "verifying",
            "awaiting look", "landing", "closing out", "done"))
        self.assertEqual(set(engine_runs.STAGE_LINE_WORDS), set(procedure_terms.STAGES))
        for stage in procedure_check.STAGES:
            with self.subTest(stage=stage):
                state = bare_state(stage=stage, engine_alive=True)
                self.assertEqual(engine_runs.stage_text(state), deliveries.stage_words(stage))
                words = engine_runs.STAGE_LINE_WORDS[stage]
                self.assertEqual(engine_runs.line_text(state),
                                 "its manager is working on it" + ("" if words is None else f", {words}"))
        self.assertIsNone(engine_runs.stage_text(bare_state()))
        fanned = poll_state("fanout.jsonl", LIVE)
        self.assertEqual(engine_runs.line_text(fanned), "its manager is working on it, building task 2 of 3")
        self.assertEqual(engine_runs.stage_text(fanned), "building task 2 of 3")

    def test_wait_words_cover_every_ledger_value(self):
        self.assertEqual(set(engine_runs.WAIT_TEXT), set(engine_ledger.WAITS))
        self.assertEqual(engine_runs.WAIT_TEXT["lock"], sprints.NOW_LOCK_TEXT)
        self.assertEqual(engine_runs.WAIT_TEXT["checks"], sprints.NOW_CI_TEXT)
        state = bare_state(stage="building", engine_alive=True, last_event=LAST_AT,
                           wait={"wait": "usage-limit", "since": LAST_AT, "until": "2026-11-21T18:00:00Z"})
        entry = engine_runs.engine_entry(state, None)
        self.assertEqual(entry["wait_until"], "2026-11-21T18:00:00Z")
        self.assertEqual(entry["text"], "waiting for its turn, building")

    def test_an_open_ci_wait_reads_waiting_for_ci_on_its_pull_request(self):
        state = poll_state("sprint-checks.jsonl", LIVE)
        entry = engine_runs.engine_entry(state, None)
        self.assertEqual((entry["reading"], entry["text"]),
                         ("waiting", "waiting for its turn, building"))
        self.assertEqual(engine_runs.wait_text(state), sprints.NOW_CI_TEXT)

    def test_wait_text_names_the_open_wait_only_while_the_run_reads_waiting(self):
        self.assertEqual(engine_runs.wait_text(poll_state("sprint-host-slot.jsonl", LIVE)),
                         "waiting for a free session slot on this host")
        for fixture, probe in (("sprint-host-slot.jsonl", DEAD), ("sprint-moving.jsonl", LIVE),
                               ("stopped.jsonl", LIVE)):
            with self.subTest(fixture=fixture, live=probe is LIVE):
                self.assertIsNone(engine_runs.wait_text(poll_state(fixture, probe)))

    def test_a_waiting_line_reads_its_turn_then_its_stage_while_the_wait_text_stays_its_own(self):
        for wait in ("checks", "lock", "usage-limit", "host-slot"):
            with self.subTest(wait=wait):
                state = poll_state(f"sprint-{wait}.jsonl", LIVE)
                self.assertEqual(engine_runs.line_text(state), "waiting for its turn, building")

    def test_precedence_is_done_stop_not_running_wait_moving(self):
        for fixture, probe, reading in (("stopped.jsonl", DEAD, "stopped"), ("done.jsonl", DEAD, "done"),
                                        ("waiting.jsonl", DEAD, "stopped"),
                                        ("waiting.jsonl", LIVE, "waiting")):
            with self.subTest(fixture=fixture, live=probe is LIVE):
                self.assertEqual(engine_runs.reading(poll_state(fixture, probe)), reading)

    def test_a_run_with_no_step_or_ended_a_day_ago_is_not_shown(self):
        self.assertIsNone(engine_runs.engine_entry(poll_state(None, LIVE), None))
        with tempfile.TemporaryDirectory() as tmp:
            make_run(tmp, RUN_ID, None).joinpath("events.jsonl").write_bytes(b"")
            state = EngineRuns(Path(tmp), alive=LIVE).poll().states[0]
        self.assertIsNone(engine_runs.engine_entry(state, None))
        nothing = bare_state(stage="setup", last_event=LAST_AT,
                             stop={"name": "claim-lost", "need": "nothing"})
        for state in (poll_state("done.jsonl", LIVE), nothing):
            with self.subTest(reading=engine_runs.reading(state)):
                self.assertIsNone(engine_runs.engine_entry(state, LAST_MS + DAY_MS))
                self.assertIsNotNone(engine_runs.engine_entry(state, LAST_MS + DAY_MS - 1))
                self.assertIsNotNone(engine_runs.engine_entry(state, None))
        decision = poll_state("stopped.jsonl", LIVE)
        self.assertIsNotNone(engine_runs.engine_entry(decision, LAST_MS + 2 * DAY_MS))

    def test_project_lines_group_by_project_in_issue_order(self):
        def state(project, issue, stage="planning"):
            return bare_state(project=project, issue=issue, run=f"{issue}-20261121T160000Z-ab12",
                              stage=stage, last_event=LAST_AT, engine_alive=True)
        states = [state("acme/app", 7), state("acme/app", 3), state("other/app", 5),
                  state("acme/app", 9, stage=None), state("empty/app", 1, stage=None)]
        lines = engine_runs.project_lines(states, None)
        self.assertEqual(lines, {
            "acme/app": [engine_runs.engine_entry(states[1], None), engine_runs.engine_entry(states[0], None)],
            "other/app": [engine_runs.engine_entry(states[2], None)]})

    def test_a_run_stopped_before_its_first_step_shows_but_records_no_ending(self):
        state = bare_state(stage=None, last_event=LAST_AT, stop={"name": "claim-lost", "need": "nothing"})
        self.assertEqual(engine_runs.engine_entry(state, LAST_MS)["text"], "done")
        self.assertEqual(engine_runs.ended_changes([state], frozenset(), LAST_MS), [])


class EngineRunsTest(unittest.TestCase):
    def test_the_poll_date_of_a_run_with_no_recorded_end_is_logged_per_date_and_read_back_by_a_restarted_poll(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_run(tmp, RUN_ID, "moving.jsonl", holder=None)
            first = EngineRuns(Path(tmp), alive=DEAD, clock=lambda: 1000.0).poll().states
            (state,) = first
            self.assertEqual(state.gone_ms, 1_000_000)
            (row,) = engine_runs.gone_changes(first, {})
            self.assertEqual(row, (engine_runs.ENGINE_RUN_GONE, "acme/app", {"run_id": RUN_ID, "gone_ms": 1_000_000}))
            self.assertEqual(engine_runs.gone_changes(first, {RUN_ID: 1_000_000}), [])
            events = [Event(1, "t", row[0], row[1], row[2]),
                      Event(2, "t", engine_runs.ENGINE_RUN_GONE, "acme/app", {"run_id": RUN_ID, "gone_ms": 3_000_000}),
                      Event(3, "t", engine_runs.ENGINE_RUN_GONE, "acme/app", {"run_id": "x", "gone_ms": "no"})]
            dates = engine_runs.gone_dates(events[:1])
            self.assertEqual(dates, {RUN_ID: 1_000_000})
            self.assertEqual(engine_runs.gone_dates(events[1:], dates), {RUN_ID: 3_000_000})
            restarted = EngineRuns(Path(tmp), alive=DEAD, clock=lambda: 9000.0)
            restarted.date_gone(dates)
            self.assertEqual(restarted.poll().states[0].gone_ms, 1_000_000)

    def test_a_poll_carries_each_shown_runs_events_with_its_child_runs_in_time_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            older, shown, child = "41-20261121T150000Z-aa11", RUN_ID, "41-20261121T160100Z-cd34"
            make_run(root, older, "moving.jsonl", sequence=1)
            make_run(root, shown, None, sequence=2)
            make_run(root, child, None, sequence=3, parent=shown, holder=None)
            root_events = [dict(at="2026-11-21T16:00:00Z", event="step_entered", stage="landing", step="land", visit=1),
                           dict(at="2026-11-21T16:03:00Z", event="step_entered", stage="landing", step="land", visit=2)]
            child_events = [dict(at="2026-11-21T16:01:00Z", event="step_entered", stage="landing", step="lock", visit=1),
                            dict(at="2026-11-21T16:02:00Z", event="wait_started", wait="lock", until=None)]
            (root / shown / "events.jsonl").write_bytes(b"".join(line(**e) for e in root_events))
            (root / child / "events.jsonl").write_bytes(b"".join(line(**e) for e in child_events))
            reader = EngineRuns(root, alive=LIVE)
            polled = reader.poll()
            self.assertEqual([state.run for state in polled.states], [shown])
            self.assertEqual(sorted(polled.events), [older, shown], "the issue's older root run has its events apart (P15)")
            self.assertEqual([state.run for state in polled.earlier], [older])
            self.assertEqual(list(polled.roots[older]), list(polled.events[older]))
            self.assertEqual([event["at"] for event in polled.events[shown]],
                             ["2026-11-21T16:00:00Z", "2026-11-21T16:01:00Z", "2026-11-21T16:02:00Z", "2026-11-21T16:03:00Z"])
            self.assertEqual(list(polled.events[shown]), sorted(root_events + child_events, key=lambda e: e["at"]))
            self.assertEqual(list(polled.roots[shown]), root_events, "the root's own events apart from its children's")
            with (root / child / "events.jsonl").open("ab") as handle:
                handle.write(line(at="2026-11-21T16:02:30Z", event="wait_ended", wait="lock"))
            self.assertEqual([event["at"] for event in reader.poll().events[shown]][3], "2026-11-21T16:02:30Z")

    def test_a_slice_conflict_stop_reads_as_work_overlapping_other_work_or_main(self):
        state = bare_state(stage="building", stop={"name": "slice-conflict", "need": "owner-decision"},
                           last_event=LAST_AT)
        self.assertEqual(engine_runs.line_text(state),
                         "its manager is working on it")


class RunTrackerTest(unittest.TestCase):
    RUN = {"run": "1511-20261121T160231Z-a1b2", "project": "example/project", "issue": 1511}

    def test_the_poll_keeps_the_recorded_tracker_else_a_legacy_runs_repository_as_a_github_identity(self):
        recorded = {**self.RUN, "tracker": "github:upstream/app", "inputs": {"repo": "fork/app"}}
        self.assertEqual(engine_runs.run_tracker(recorded), "github:upstream/app")
        legacy = {**self.RUN, "inputs": {"repo": "upstream/app"}}
        self.assertEqual(engine_runs.run_tracker(legacy), "github:upstream/app")
        for bare in ({**self.RUN}, {**self.RUN, "inputs": {}}, {**self.RUN, "inputs": {"repo": 7}},
                     {**self.RUN, "inputs": {"repo": ""}}):
            with self.subTest(run=bare):
                self.assertIsNone(engine_runs.run_tracker(bare))
        self.assertNotIn("tracker", engine_ledger.fold(legacy, [], lambda pid, started: False).as_json())


class SprintEngineTest(unittest.TestCase):
    def read(self, fixture, probe, project="acme/app", issues=(41, 42), now_ms=None):
        return engine_runs.sprint_engine([poll_state(fixture, probe)], project, set(issues), now_ms)

    def test_a_moving_run_of_the_sprints_issue_moves_it_and_names_its_sessions(self):
        self.assertEqual(self.read("sprint-moving.jsonl", LIVE), SprintEngine(
            moving=True, waits=frozenset(), sessions=frozenset({"eng-s1"}), issues=frozenset({41}),
            stages=((41, "building", "building"),), moving_issues=(41,),
            running=((41, RUN_ID, RUN_STARTED_AT, "building", None),)))

    def test_a_waiting_run_gives_its_wait_kind_and_does_not_read_moving(self):
        self.assertEqual(self.read("sprint-checks.jsonl", LIVE), SprintEngine(
            moving=False, waits=frozenset({"checks"}), sessions=frozenset({"eng-s1"}),
            issues=frozenset({41}), stages=((41, "building", "building"),),
            running=((41, RUN_ID, RUN_STARTED_AT, "building", None),)))

    def test_a_delivery_queued_for_a_build_slot_before_its_first_step_is_a_waiting_sprint_engine(self):
        state = poll_state("sprint-host-build-queued.jsonl", LIVE)
        self.assertEqual(engine_runs.line_text(state), "waiting for its turn")
        self.assertEqual(self.read("sprint-host-build-queued.jsonl", LIVE), SprintEngine(
            moving=False, waits=frozenset({"host-build"}), issues=frozenset({41}),
            running=((41, RUN_ID, RUN_STARTED_AT, "waiting for a free build slot on this host", QUEUED_SINCE),)))
        self.assertIsNone(self.read("sprint-host-build-queued.jsonl", DEAD).later)

    def test_a_continued_run_queued_for_a_build_slot_is_running_with_its_run_ids_start_and_its_wait_since(self):
        retaken = {"pid": 4242, "started": "2026-11-21T19:30:00Z"}
        state = poll_state("sprint-host-build-queued.jsonl", LIVE, holder=retaken)
        found = engine_runs.sprint_engine([state], "acme/app", {41}, None)
        self.assertEqual(found.running, ((41, RUN_ID, RUN_STARTED_AT,
                                          "waiting for a free build slot on this host", QUEUED_SINCE),))
        self.assertEqual(found.running_view(), [{
            "issue": 41, "run": RUN_ID, "started_at": RUN_STARTED_AT,
            "stage_text": "waiting for a free build slot on this host", "build_wait_since": QUEUED_SINCE}])

    def test_a_run_named_otherwise_than_a_run_id_has_an_unknown_start_and_is_still_running(self):
        for name in ("run-12", "41-20261121T160000Z", "41-20261121T160000Z-ab12-extra", ""):
            with self.subTest(name=name):
                state = dataclasses.replace(poll_state("sprint-moving.jsonl", LIVE), run=name)
                found = engine_runs.sprint_engine([state], "acme/app", {41}, None)
                self.assertEqual(found.running, ((41, name, None, "building", None),))
                self.assertEqual(found.running_view()[0]["started_at"], None)

    def test_a_gone_engine_moves_nothing_but_keeps_its_sessions_and_issue(self):
        self.assertEqual(self.read("sprint-moving.jsonl", DEAD), SprintEngine(
            sessions=frozenset({"eng-s1"}), issues=frozenset({41}), stopped=True))

    def test_a_faulted_or_crashed_run_marks_its_sprint_stopped(self):
        self.assertIs(self.read("faulted.jsonl", DEAD).stopped, True)
        self.assertIs(self.read("crashed.jsonl", DEAD).stopped, True)
        live = self.read("crashed.jsonl", LIVE)
        self.assertEqual((live.moving, live.stopped), (True, False))

    def test_a_run_of_another_project_or_issue_is_not_read(self):
        self.assertEqual(self.read("sprint-moving.jsonl", LIVE, project="other/app", issues=(41,)), NO_ENGINE)
        self.assertEqual(self.read("sprint-moving.jsonl", LIVE, issues=(7,)), NO_ENGINE)

    def test_a_run_hidden_a_day_after_it_ended_carries_no_issue(self):
        state = bare_state(stage="landing", done=True, last_event=LAST_AT, sessions=("eng-s9",))
        self.assertEqual(engine_runs.sprint_engine([state], "acme/app", {41}, LAST_MS + DAY_MS),
                         SprintEngine(sessions=frozenset({"eng-s9"})))

    def test_a_sprint_engine_reads_whether_it_moves_its_wait_sentences_and_its_json(self):
        self.assertIs(NO_ENGINE.moves, False)
        self.assertIs(SprintEngine(moving=True).moves, True)
        self.assertIs(SprintEngine(waits=frozenset({"checks"})).moves, True)
        both = SprintEngine(waits=frozenset({"checks", "lock"}))
        self.assertEqual(both.texts, {sprints.NOW_CI_TEXT, sprints.NOW_LOCK_TEXT})
        self.assertIsNone(both.later)
        self.assertEqual(SprintEngine(waits=frozenset({"host-slot", "usage-limit"})).later,
                         "waiting out a usage limit")
        self.assertEqual(SprintEngine(waits=frozenset({"host-slot"})).later,
                         "waiting for a free session slot on this host")
        self.assertEqual(SprintEngine(waits=frozenset({"lock", "checks"})).as_json(),
                         {"moving": False, "waits": ["checks", "lock"]})
        every = SprintEngine(waits=frozenset(engine_ledger.WAITS)).as_json()["waits"]
        self.assertEqual(every, ["checks", "host-build", "host-slot", "lock", "usage-limit"])


class StopKeyTest(unittest.TestCase):
    def test_a_host_build_wait_after_a_stop_leaves_its_stop_key(self):
        stop = {"name": "needs-owner", "need": "owner-decision"}
        state = bare_state(stage="building", stop=stop, last_event=LAST_AT)
        events = [{"at": "2026-11-21T16:00:00Z", "event": "step_entered", "stage": "building", "step": "draft",
                   "visit": 1},
                  {"at": LAST_AT, "event": "stop_reached", "step": "draft", "stop": "needs-owner",
                   "need": "owner-decision"}]
        waits = [*events, {"at": "2026-11-21T16:00:02Z", "event": "wait_started", "wait": "host-build", "until": None},
                 {"at": "2026-11-21T16:00:03Z", "event": "wait_ended", "wait": "host-build"}]
        self.assertEqual(engine_runs.stop_key(state, waits), engine_runs.stop_key(state, events))


class IncrementalTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.run_dir = make_run(self.root, RUN_ID, "moving.jsonl")
        self.events = self.run_dir / "events.jsonl"
        self.counter = CountingOpener()
        self.reader = EngineRuns(self.root, alive=LIVE, opener=self.counter)

    def append(self, data):
        with open(self.events, "ab") as handle:
            handle.write(data)

    def test_a_second_poll_reads_only_the_appended_bytes(self):
        self.assertEqual(self.reader.poll().states[0].stage, "planning")
        first = self.counter.bytes
        self.assertEqual(first, len((FIXTURES / "moving.jsonl").read_bytes()))
        added = step_line()
        self.append(added)
        self.assertEqual(self.reader.poll().states[0].stage, "verifying")
        self.assertEqual(self.counter.bytes - first, len(added))
        calls = self.counter.calls
        self.reader.poll()
        self.assertEqual(self.counter.calls, calls)

    def test_a_torn_tail_is_read_once_it_is_complete_or_rewritten(self):
        before = self.reader.poll().states[0]
        full = step_line()
        self.append(full[:30])
        self.assertEqual(self.reader.poll().states[0], before)
        self.append(full[30:])
        self.assertEqual(self.reader.poll().states[0].stage, "verifying")
        other = line(at="2026-11-21T16:00:03Z", event="step_entered", stage="landing", step="land", visit=1)
        self.append(other[:20])
        self.assertEqual(self.reader.poll().states[0].stage, "verifying")
        os.truncate(self.events, len((FIXTURES / "moving.jsonl").read_bytes()) + len(full))
        self.append(other)
        state = self.reader.poll().states[0]
        self.assertEqual((state.stage, state.step, state.last_event), ("landing", "land", "2026-11-21T16:00:03Z"))

    def test_a_replaced_file_is_read_from_its_start(self):
        self.reader.poll()
        replacement = self.root / "replacement"
        replacement.write_bytes((FIXTURES / "waiting.jsonl").read_bytes() + step_line() + step_line())
        os.replace(replacement, self.events)
        expected = engine_ledger.fold(engine_ledger.read_run(self.run_dir),
                                      engine_ledger.replay(self.events), LIVE, engine_ledger.read_holder(self.run_dir))
        self.assertEqual(self.reader.poll().states[0], expected)
        self.assertEqual(expected.stage, "verifying")

    def test_a_shorter_file_is_read_from_its_start(self):
        self.append(step_line())
        self.reader.poll()
        self.events.write_bytes((FIXTURES / "done.jsonl").read_bytes()[:-1])
        self.assertEqual(self.reader.poll().states[0].stage, "closing out")

    def test_a_refused_line_keeps_the_last_state_and_names_the_run(self):
        before = self.reader.poll()
        self.assertEqual(before.unreadable, ())
        self.append(b'{"event":"nope"}\n')
        after = self.reader.poll()
        self.assertEqual([name for name, _ in after.unreadable], [RUN_ID])
        self.assertTrue(after.unreadable[0][1])
        self.assertEqual(after.states, before.states)

    def test_a_run_json_that_read_run_refuses_is_named_and_the_rest_are_read(self):
        bad = make_run(self.root, "42-20261121T160000Z-ab12", "moving.jsonl", issue=42)
        (bad / "run.json").write_text("{}")
        polled = self.reader.poll()
        self.assertEqual([name for name, _ in polled.unreadable], ["42-20261121T160000Z-ab12"])
        self.assertEqual([state.run for state in polled.states], [RUN_ID])

    def test_an_absent_event_file_is_no_events_and_not_unreadable(self):
        self.events.unlink()
        polled = self.reader.poll()
        self.assertEqual((polled.unreadable, polled.states[0].stage), ((), None))


def prove_events(*visits):
    """A child run's ledger holding one stored `prove` result per visit."""
    lines = []
    for visit in visits:
        lines.append(line(at="2026-11-21T16:01:00Z", event="step_entered", stage="building", step="prove", visit=visit))
        lines.append(line(at="2026-11-21T16:01:01Z", event="result_stored", step="prove", visit=visit,
                          result=f"results/prove.{visit}.json", wall_seconds=1, turns=0, spend_usd=0,
                          tokens={"input": 0, "cache_write": 0, "cache_read": 0, "output": 0}))
    return b"".join(lines)


class TestsMeasuredTest(unittest.TestCase):
    CHILD = "41-20261121T160100Z-cd34"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        make_run(self.root, RUN_ID, "moving.jsonl")

    def child(self, name, results, visits):
        run_dir = make_run(self.root, name, None, parent=RUN_ID, holder=None)
        (run_dir / "events.jsonl").write_bytes(prove_events(*visits))
        (run_dir / "results").mkdir()
        for visit, result in zip(visits, results):
            (run_dir / "results" / f"prove.{visit}.json").write_text(json.dumps(result))

    def entry(self):
        polled = EngineRuns(self.root, alive=LIVE).poll()
        self.assertEqual(polled.unreadable, ())
        return engine_runs.engine_entry(polled.states[0], None)

    def test_run_reads_tests_not_measured_and_why(self):
        unmeasured = {"verdict": "unmeasured", "measured": False, "reason": "no tests declaration", "tests": []}
        proved = {"verdict": "proved", "measured": True, "reason": "", "tests": []}
        self.assertEqual(self.entry()["tests_measured"], None)  # no proof ran yet: nothing is claimed

        self.child(self.CHILD, [unmeasured], [1])
        entry = self.entry()
        self.assertEqual((entry["tests_measured"], entry["tests_reason"]), (False, "no tests declaration"))
        self.assertIn('"tests_measured": false', json.dumps(entry))

        self.child("41-20261121T160200Z-ef56", [unmeasured, proved], [1, 2])  # the latest visit counts
        entry = self.entry()
        self.assertEqual((entry["tests_measured"], entry["tests_reason"]), (True, None))


class SelectionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_only_the_newest_root_run_of_an_issue_is_read(self):
        make_run(self.root, "41-20261121T160000Z-ab12", "moving.jsonl", sequence=1)
        make_run(self.root, "41-20261121T160100Z-ab12", "waiting.jsonl", sequence=2)
        make_run(self.root, "41-20261121T160200Z-ab12", "done.jsonl", sequence=3,
                 parent="41-20261121T160100Z-ab12")
        make_run(self.root, "41-20261121T160300Z-ab12", "stopped.jsonl", project="other/app", sequence=1)
        (self.root / ".41.deliver.lock").write_text("")
        (self.root / "not-a-run").mkdir()
        (self.root / "41-20261121T160400Z-ab12").write_text("a file, not a run")
        polled = EngineRuns(self.root, alive=LIVE).poll()
        self.assertEqual([(state.project, state.run) for state in polled.states],
                         [("acme/app", "41-20261121T160100Z-ab12"), ("other/app", "41-20261121T160300Z-ab12")])
        self.assertEqual(polled.unreadable, ())

    def test_the_name_breaks_a_tie_of_sequence(self):
        make_run(self.root, "41-20261121T160000Z-ab12", "moving.jsonl")
        make_run(self.root, "41-20261121T160000Z-ab13", "waiting.jsonl")
        self.assertEqual(EngineRuns(self.root, alive=LIVE).poll().states[0].run, "41-20261121T160000Z-ab13")

    def test_an_absent_root_gives_no_states(self):
        polled = EngineRuns(self.root / "absent", alive=LIVE).poll()
        self.assertEqual((polled.states, polled.unreadable), ((), ()))

    def test_a_vanished_run_leaves(self):
        run_dir = make_run(self.root, RUN_ID, "moving.jsonl")
        reader = EngineRuns(self.root, alive=LIVE)
        self.assertEqual(len(reader.poll().states), 1)
        shutil.rmtree(run_dir)
        self.assertEqual(reader.poll().states, ())

    def test_the_reader_takes_no_lock(self):
        make_run(self.root, RUN_ID, "moving.jsonl")
        with mock.patch("fcntl.flock", side_effect=AssertionError("locked")):
            self.assertEqual(len(EngineRuns(self.root, alive=LIVE).poll().states), 1)

    def test_a_run_json_is_read_once_per_name(self):
        make_run(self.root, RUN_ID, "moving.jsonl")
        reader = EngineRuns(self.root, alive=LIVE)
        with mock.patch.object(engine_ledger, "read_run", wraps=engine_ledger.read_run) as read:
            reader.poll()
            reader.poll()
        self.assertEqual(read.call_count, 1)

    def test_states_are_sorted_by_project_then_issue(self):
        for issue, project in ((9, "b/app"), (3, "b/app"), (5, "a/app")):
            make_run(self.root, f"{issue}-20261121T160000Z-ab12", "moving.jsonl", issue=issue, project=project)
        states = EngineRuns(self.root, alive=LIVE).poll().states
        self.assertEqual([(state.project, state.issue) for state in states],
                         [("a/app", 5), ("b/app", 3), ("b/app", 9)])


class StatusParityTest(unittest.TestCase):
    def test_the_console_state_equals_engine_status_for_the_same_directory(self):
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait()
        for fixture in sorted(path.name for path in FIXTURES.glob("*.jsonl")):
            for label, pid, held in (("alive", os.getpid(), True), ("dead", child.pid, False),
                                     ("stale", os.getpid(), False)):  # a lock file nobody holds, naming a live pid
                with self.subTest(fixture=fixture, engine=label), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp) / ".agents" / "state" / "engine" / "runs"
                    root.mkdir(parents=True)
                    run_dir = make_run(root, RUN_ID, fixture, holder={"pid": pid, "started": "2026-11-21T16:00:00Z"})
                    if held:
                        self.addCleanup(os.close, engine_ledger.take_run_lock(run_dir, "2026-11-21T16:00:00Z"))
                    out = io.StringIO()
                    slots = Path(tmp) / "build-slots"
                    environ = {"HOME": tmp, build_slot.DIR_ENV: str(slots)}
                    with mock.patch.dict(os.environ, environ), contextlib.redirect_stdout(out):
                        self.assertEqual(engine.main(["status", "41"]), 0)
                    state = EngineRuns(root).poll().states[0]
                    printed = json.loads(out.getvalue())
                    self.assertEqual(printed.pop("strays"), [])
                    wait = printed["wait"]
                    if wait is not None and wait["wait"] == "host-build":
                        self.assertIsNone(wait.pop("place"))  # the slot directory does not exist
                        self.assertIs(wait.pop("activation_ahead"), False)
                        seconds = wait.pop("seconds")
                        self.assertIsInstance(seconds, (int, float))
                        self.assertGreaterEqual(seconds, 0)
                    elif wait is not None:
                        self.assertNotIn("place", wait)
                        self.assertNotIn("seconds", wait)
                    self.assertEqual(state.as_json(), printed)
                    self.assertFalse(slots.exists())
                    self.assertIs(state.engine_alive, label == "alive")


def live_state(project="acme/app"):
    return RunState(run=RUN_ID, project=project, issue=41, stage="planning", step="plan", wait=None,
                    stop=None, done=False, last_event="2026-11-21T16:00:00Z", process=None, alive=False,
                    engine={"pid": 1, "started": "2026-11-21T16:00:00Z"}, engine_alive=True)


def project_entries(derived):
    return [project for entry in derived["entries"] for project in entry.get("projects", [entry])]


class ViewLineTest(unittest.TestCase):
    def derive(self, states, **kwargs):
        return view.derive_view(states=states, now_ms=START_MS + 40 * 60 * 1000, **kwargs)

    def test_an_engine_run_shows_under_its_project_and_makes_it_active(self):
        now_ms = START_MS + 40 * 60 * 1000
        state = live_state()
        derived = self.derive([view.ProjectState("acme/app", "/srv/app", 1, "2026-11-21T10:00:00Z", 0)],
                              engine_runs=[state])
        self.assertEqual([entry["type"] for entry in derived["entries"]], ["project"])
        entry = derived["entries"][0]
        self.assertEqual(entry["engine_runs"], [engine_runs.engine_entry(state, now_ms)])
        self.assertIs(entry["quiet"], False)

    def test_an_engine_runs_entry_carries_its_spend_figure(self):
        spend_view = {"approximate": False, "days": [
            {"day": "2026-11-20", "run": {RUN_ID: {"input": 100, "cache_write": 10, "cache_read": 1000,
                                                    "output": 5, "dollars": 0.25, "approximate": False}}},
            {"day": "2026-11-21", "run": {
                RUN_ID: {"input": 50, "cache_write": 0, "cache_read": 0, "output": 5,
                         "dollars": 0.5, "approximate": True},
                "wf_9": {"input": 7, "cache_write": 0, "cache_read": 0, "output": 0,
                         "dollars": 0.01, "approximate": False}}}]}
        derived = self.derive([view.ProjectState("acme/app", "/srv/app", 1, "2026-11-21T10:00:00Z", 0)],
                              engine_runs=[live_state()], spend=spend_view)
        self.assertEqual(derived["entries"][0]["engine_runs"][0]["spend"],
                         {"tokens": 1170, "dollars": 0.75, "approximate": True})

    def test_a_run_of_an_unregistered_project_shows_nowhere(self):
        derived = self.derive([view.ProjectState("acme/app", "/srv/app", 1, "2026-11-21T10:00:00Z", 0)],
                              engine_runs=[live_state("other/app")])
        self.assertNotIn(RUN_ID, json.dumps(derived))

    def test_no_engine_runs_gives_every_project_an_empty_list(self):
        states = [view.ProjectState(f"acme/{name}", f"/srv/{name}", n, "2026-11-21T10:00:00Z", work)
                  for n, (name, work) in enumerate([("app", 3)] + [(f"quiet{i}", 0) for i in range(view.FOLD_AFTER + 1)])]
        derived = self.derive(states)
        self.assertEqual([entry["type"] for entry in derived["entries"]], ["project", "quiet_group"])
        projects = project_entries(derived)
        self.assertEqual(len(projects), view.FOLD_AFTER + 2)
        for entry in projects:
            self.assertEqual(entry.pop("engine_runs"), [])

    def test_no_run_line_names_an_engine_stage_after_its_statement(self):
        statements = set(engine_runs.WHO_TEXT.values())
        stage_words_allowed = {"planning", "building", "testing", "going in"}
        wait = {"wait": "usage-limit", "since": LAST_AT, "until": "2026-11-21T18:00:00Z"}
        for stage in procedure_terms.STAGES:
            for kind, members in (("moving", {}), ("waiting", {"wait": wait})):
                with self.subTest(stage=stage, kind=kind):
                    state = bare_state(stage=stage, engine_alive=True, last_event=LAST_AT, **members)
                    derived = self.derive([view.ProjectState("acme/app", "/srv/app", 1, "2026-11-21T10:00:00Z", 0)],
                                          engine_runs=[state])
                    text = derived["entries"][0]["engine_runs"][0]["text"]
                    statement, _, rest = text.partition(", ")
                    self.assertIn(statement, statements)
                    self.assertIn(rest, stage_words_allowed | {""})
                    self.assertNotIn("awaiting look", text)

    def test_no_run_line_says_your_without_an_open_card(self):
        wait = {"wait": "lock", "since": LAST_AT, "until": None}
        runs = {f"stopped {need}": dict(stage="landing", stop={"name": "claim-lost", "need": need}, last_event=LAST_AT)
                for need in procedure_terms.NEEDS}
        runs["moving"] = dict(stage="building", engine_alive=True, last_event=LAST_AT)
        runs["waiting"] = dict(stage="landing", engine_alive=True, last_event=LAST_AT, wait=wait)
        for name, members in runs.items():
            with self.subTest(run=name):
                state = bare_state(answer_unread="verify-fix", **members)
                derived = self.derive([view.ProjectState("acme/app", "/srv/app", 1, "2026-11-21T10:00:00Z", 0)],
                                      engine_runs=[state])
                (drawn,) = derived["entries"][0]["engine_runs"]
                self.assertNotRegex(drawn["text"], r"(?i)\byour\b")
                self.assertEqual(drawn["unread"], "an answer given to it was not taken up")
                self.assertNotIn("answer", drawn["text"])


def stopped_state(need):
    return bare_state(stage="landing", stop={"name": "claim-lost", "need": need}, last_event=LAST_AT)


class NeedsYouTest(unittest.TestCase):
    """A stopped run shows on its project's run line only and counts nothing in the heading (#2303, ADR-console-111)."""

    def derive(self, *states):
        projects = [view.ProjectState("acme/app", "/srv/app", 1, "2026-11-21T10:00:00Z", 0)]
        return view.derive_view(states=projects, now_ms=LAST_MS, engine_runs=list(states))

    def test_a_stop_that_asks_for_the_owner_counts_nothing_and_stays_on_its_run_line(self):
        for need in ("owner-decision", "owner-look", "retry"):
            with self.subTest(need=need):
                derived = self.derive(stopped_state(need), bare_state(run="42-20261121T160000Z-ab12", issue=42,
                                                                      stage="landing", last_event=LAST_AT,
                                                                      stop={"name": "claim-lost", "need": need}))
                statement = derived["statement"]
                self.assertEqual((statement["inbox_items"], statement["headline"]), (0, inbox.DONE_HEADLINE))
                self.assertCountEqual([(r["issue"], r["need"]) for r in derived["entries"][0]["engine_runs"]],
                                      [(41, need), (42, need)])

    def test_a_run_that_asks_nothing_of_the_owner_counts_none(self):
        states = (stopped_state("nothing"), live_state(), bare_state(stage="landing", done=True, last_event=LAST_AT),
                  bare_state(stage="landing", last_event=LAST_AT))
        for state in states:
            with self.subTest(reading=engine_runs.reading(state)):
                statement = self.derive(state)["statement"]
                self.assertEqual((statement["inbox_items"], statement["headline"]), (0, inbox.DONE_HEADLINE))

    def test_a_look_run_reads_needs_you_only_while_a_card_for_its_issue_is_open(self):
        look = bare_state(stage="landing", stop={"name": "awaiting-look", "need": "owner-look"}, last_event=LAST_AT)
        card, other = open_item("acme/app", "k1", 41), open_item("acme/app", "k2", 99)
        projects = [view.ProjectState("acme/app", "/srv/app", 1, "2026-11-21T10:00:00Z", 0)]
        for name, records, who, text in (
                ("its card is open", [card], "you", "needs you"),
                ("no card is open", [], "manager", "its manager is working on it"),
                ("only another issue's card is open", [other], "manager", "its manager is working on it"),
                ("its card is answered", [open_item("acme/app", "k1", 41, answered=True)],
                 "manager", "its manager is working on it")):
            with self.subTest(name):
                derived = view.derive_view(states=projects, now_ms=LAST_MS, engine_runs=[look],
                                           records={(r.item["project_id"], r.item["key"]): r for r in records})
                (run,) = derived["entries"][0]["engine_runs"]
                self.assertEqual((run["who"], run["text"]), (who, text))

    def test_a_run_of_an_unregistered_project_counts_none(self):
        stopped = bare_state(project="other/app", stage="landing", last_event=LAST_AT,
                             stop={"name": "claim-lost", "need": "owner-decision"})
        self.assertEqual(self.derive(stopped)["statement"]["inbox_items"], 0)


class EnginePageTest(unittest.TestCase):
    def drawn(self, run):
        entry = {**page.project(0, []), "engine_runs": [run]}
        (snap,) = page.render([{"start": {"focused": False, "clock": page.NOW_MS}},
                               {"frame": page.view([entry])}, {"open": "line:owner/p00"},
                               {"snapshot": True}])
        (item,) = [n for n in page.nodes(snap["projects"]) if page.has_class(n, "run") and n["tag"] == "li"]
        return item

    def test_the_stage_of_an_open_run_is_one_member_beside_its_number(self):
        item = self.drawn({"issue": 42, "text": "stopped at claim lost, with its manager", "wait_until": None})
        self.assertEqual([(c["cls"], page.full(c)) for c in item["children"]],
                         [("issue", "#42"), ("stage", "stopped at claim lost, with its manager")])

    def test_a_stopped_runs_day_and_its_unread_words_follow_its_statement(self):
        since = "2026-11-18T09:30:00Z"
        until = "2026-11-24T22:04:00Z"
        unread = "an answer given to it was not taken up"
        run = {"issue": 42, "text": "stopped, with its manager, since", "wait_until": None, "who": "manager",
               "since": since, "unread": unread}

        def stage_of(drawn):
            (stage,) = [c for c in drawn["children"] if page.has_class(c, "stage")]
            return stage, [n for n in page.nodes(stage) if n["tag"] == "time"]

        stage, times = stage_of(self.drawn(run))
        (day,) = times
        self.assertRegex(day["text"], r"^[A-Z][a-z]{2} \d{1,2} [A-Z][a-z]{2}$")
        self.assertRegex(day["title"], r"^2026-11-1[89] \d\d:\d\d$")
        self.assertEqual(page.full(stage), f"stopped, with its manager, since {day['text']}; {unread}")
        stage, times = stage_of(self.drawn({**run, "wait_until": until}))
        self.assertEqual(len(times), 2)
        self.assertTrue(page.full(stage).startswith(f"stopped, with its manager, since {times[0]['text']} until {times[1]['text']}"))
        self.assertTrue(page.full(stage).endswith(f"; {unread}"))
        stage, times = stage_of(self.drawn({k: v for k, v in run.items() if k not in ("since", "unread")}))
        self.assertEqual((page.full(stage), times), ("stopped, with its manager, since", []))

    def test_an_engine_runs_spend_figure_links_to_its_spend_item(self):
        run = {"issue": 42, "run_id": RUN_ID, "text": "building, moving", "wait_until": None,
               "spend": {"tokens": 12345, "dollars": 1.5, "approximate": False}}
        item = self.drawn(run)
        self.assertEqual([c["cls"] for c in item["children"]], ["issue", "stage", "spend"])
        link = item["children"][2]
        self.assertEqual(page.full(link), "about $1.50")
        self.assertEqual(link["href"], "/spend#run=" + RUN_ID)
        for spend in ({**run["spend"], "tokens": 0}, None):
            with self.subTest(spend=spend):
                item = self.drawn({**run, "spend": spend})
                self.assertEqual([c["cls"] for c in item["children"]], ["issue", "stage"])

    def test_a_waiting_runs_until_is_part_of_its_one_sentence(self):
        until = "2026-11-24T22:04:00Z"
        item = self.drawn({"issue": 47, "text": "building, waiting out a usage limit", "wait_until": until})
        self.assertEqual([c["cls"] for c in item["children"]], ["issue", "stage"])
        stage = item["children"][1]
        self.assertEqual(len([n for n in page.nodes(stage) if n["tag"] == "time"]), 1)
        self.assertTrue(page.full(stage).startswith("building, waiting out a usage limit until "))

    def test_only_a_needs_you_line_is_drawn_in_the_waiting_on_you_colour(self):
        runs = [{"issue": 40 + n, "text": engine_runs.WHO_TEXT[who], "wait_until": None, "who": who}
                for n, who in enumerate(engine_runs.WHO)]
        entry = {**page.project(0, []), "engine_runs": runs}
        (snap,) = page.render([{"start": {"focused": False, "clock": page.NOW_MS}},
                               {"frame": page.view([entry])}, {"open": "line:owner/p00"},
                               {"snapshot": True}])
        nodes = page.nodes(snap["projects"])
        sums = [n for n in nodes if page.has_class(n, "run-sum")]
        items = [n for n in nodes if page.has_class(n, "run") and n["tag"] == "li"]
        self.assertEqual((len(sums), len(items)), (5, 5))
        for who, summary, item in zip(engine_runs.WHO, sums, items):
            with self.subTest(who=who):
                (stage,) = [c for c in item["children"] if page.has_class(c, "stage")]
                for node in (summary, stage):
                    self.assertEqual([c for c in node["cls"].split() if c.startswith("who-")], ["who-" + who])
        html = page.PAGE.read_text(encoding="utf-8")
        style = html[html.index("<style"):html.index("</style>")]
        peach = {cls for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", style) if "var(--peach)" in body
                 for selector in selectors.split(",") for cls in re.findall(r"\.(who-[\w-]+)", selector)}
        self.assertEqual(peach, {"who-you"})

    def test_done_runs_fold_behind_one_count_line(self):
        done = [{"issue": 100 + n, "text": "done", "wait_until": None, "who": "done"} for n in range(14)]
        others = [{"issue": 41, "text": "needs you", "wait_until": None, "who": "you"},
                  {"issue": 42, "text": "its manager is working on it, building", "wait_until": None,
                   "who": "manager"}]
        entry = {**page.project(0, []), "engine_runs": [*done[:7], others[0], *done[7:], others[1]]}
        (snap,) = page.render([{"start": {"focused": False, "clock": page.NOW_MS}},
                               {"frame": page.view([entry])}, {"open": "line:owner/p00"},
                               {"snapshot": True}])
        tree = snap["projects"]
        sums = [page.full(n) for n in page.nodes(tree) if page.has_class(n, "run-sum")]
        self.assertEqual(sorted(sums), ["#41 needs you", "#42 its manager is working on it, building", "14 done"])
        self.assertFalse([s for s in sums if re.search(r"#1\d\d", s)])
        (fold,) = [n for n in page.nodes(tree) if n["tag"] == "details" and n["key"] == "line:owner/p00:done"]
        self.assertFalse(fold["open"])
        (head,) = [c for c in fold["children"] if c["tag"] == "summary"]
        self.assertEqual(page.full(head), "14 done")
        inside = [n for n in page.nodes(fold) if page.has_class(n, "run") and n["tag"] == "li"]
        self.assertEqual([page.full(n.get("children")[0]) for n in inside], [f"#{100 + n}" for n in range(14)])
        listed = [n for n in page.nodes(tree) if page.has_class(n, "run") and n["tag"] == "li"]
        self.assertEqual(len(listed), 16)
        outer = [n for n in listed if n not in inside]
        self.assertEqual([page.full(n["children"][0]) for n in outer], ["#41", "#42"])

    def test_a_project_without_done_runs_draws_no_done_fold(self):
        entry = {**page.project(0, []), "engine_runs": [
            {"issue": 41, "text": "needs you", "wait_until": None, "who": "you"}]}
        (snap,) = page.render([{"start": {"focused": False, "clock": page.NOW_MS}},
                               {"frame": page.view([entry])}, {"open": "line:owner/p00"},
                               {"snapshot": True}])
        self.assertEqual([n for n in page.nodes(snap["projects"]) if n["key"] == "line:owner/p00:done"], [])

    def test_the_done_fold_stays_open_across_a_redraw_and_is_dropped_with_the_done_runs(self):
        done = {"issue": 100, "text": "done", "wait_until": None, "who": "done"}
        waiting = {"issue": 41, "text": "needs you", "wait_until": None, "who": "you"}
        entry = {**page.project(0, []), "engine_runs": [done, waiting]}
        (snap,) = page.render([{"start": {"focused": False, "clock": page.NOW_MS}},
                               {"frame": page.view([entry])}, {"open": "line:owner/p00"},
                               {"open": "line:owner/p00:done"}, {"frame": page.view([entry])},
                               {"snapshot": True}])
        (fold,) = [n for n in page.nodes(snap["projects"]) if n["key"] == "line:owner/p00:done"]
        self.assertTrue(fold["open"])

    def test_the_stage_wraps_inside_itself_rather_than_dropping_under_its_number(self):
        html = page.PAGE.read_text(encoding="utf-8")
        rule = re.search(r"\.outside li\.engine \.stage \{([^}]*)\}", html)
        self.assertIsNotNone(rule)
        self.assertIn("min-width: 0", rule.group(1))
        self.assertRegex(rule.group(1), r"flex: 1 1 0(px|%)?;")


class ServiceLineTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = self.root / "state/console/events.sqlite3"
        self.registry = self.root / "state/fleet/registry.json"
        items = support.entries(1)
        self.project = items[0]["project_id"]
        support.write_registry(self.registry, items)

    def holder(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        return child

    def make_run(self, runs, child):
        run_dir = make_run(runs, RUN_ID, None, project=self.project,
                           holder={"pid": child.pid, "started": "2026-11-21T16:00:00Z"})
        (run_dir / "events.jsonl").write_bytes(line(
            at="2026-11-21T16:00:00Z", event="step_entered", stage="planning", step="plan", visit=1))
        self.lock = engine_ledger.take_run_lock(run_dir, "2026-11-21T16:00:00Z")  # the engine lives while its lock is held
        self.addCleanup(lambda: os.close(self.lock) if self.lock is not None else None)
        return run_dir

    def entry(self, svc):
        derived = json.loads(svc.view_bytes)
        return next(entry for entry in project_entries(derived) if entry["project_id"] == self.project)

    def test_ending_the_engine_process_turns_its_line_to_the_engine_is_not_running(self):
        runs = self.root / "runs"
        child = self.holder()
        self.make_run(runs, child)
        svc = support.service(self, self.store, self.registry, engine_runs_root=runs,
                              clock=lambda: (LAST_MS + 60 * 1000) / 1000)
        svc.poll_engine_runs()
        self.assertEqual(self.entry(svc)["engine_runs"][0]["text"], "its manager is working on it, planning")
        os.close(self.lock)  # the engine process ends: its lock is released
        self.lock = None
        svc.poll_engine_runs()
        self.assertEqual(self.entry(svc)["engine_runs"][0]["text"],
                         "its manager is working on it")
        rows = len(support.log_rows(self.store))
        svc.poll_engine_runs()
        self.assertEqual(len(support.log_rows(self.store)), rows)

    def test_the_hosts_time_counts_an_earlier_run_of_the_issue_the_poll_no_longer_shows(self):
        runs = self.root / "runs"
        for name, sequence, events in (
                ("41-20261121T130000Z-aa11", 1, (("2026-11-21T13:00:00Z", "step_entered", dict(stage="building", step="build", visit=1)),
                                                 ("2026-11-21T13:30:00Z", "wait_started", dict(wait="checks", until=None)),
                                                 ("2026-11-21T14:30:00Z", "wait_ended", dict(wait="checks")),
                                                 ("2026-11-21T14:40:00Z", "run_done", {}))),
                (RUN_ID, 2, (("2026-11-21T16:00:00Z", "step_entered", dict(stage="planning", step="plan", visit=1)),))):
            run_dir = make_run(runs, name, None, project=self.project, sequence=sequence, holder=None)
            (run_dir / "events.jsonl").write_bytes(b"".join(line(at=at, event=kind, **rest) for at, kind, rest in events))
        svc = support.service(self, self.store, self.registry, engine_runs_root=runs,
                              clock=lambda: datetime(2026, 11, 21, 17, 0, tzinfo=timezone.utc).timestamp())
        svc.poll_engine_runs()
        week = json.loads(svc.view_bytes)["host_time"]["week"]
        self.assertEqual(week["buckets"]["working-checks"], 60.0, "the first run's hour of checks, though the second run is the one shown")

    def test_an_unreadable_run_warns_once_and_keeps_its_line(self):
        runs = self.root / "runs"
        run_dir = self.make_run(runs, self.holder())
        svc = support.service(self, self.store, self.registry, engine_runs_root=runs)
        svc.poll_engine_runs()
        with run_dir.joinpath("events.jsonl").open("ab") as handle:
            handle.write(b'{"refused":1}\n')
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            svc.poll_engine_runs()
            svc.poll_engine_runs()
        self.assertEqual(err.getvalue().count(f"console: engine_run_unreadable {RUN_ID} "), 1)
        self.assertEqual(self.entry(svc)["engine_runs"][0]["text"], "its manager is working on it, planning")

    def test_an_unreadable_run_that_reads_again_warns_again(self):
        runs = self.root / "runs"
        run_dir = self.make_run(runs, self.holder())
        svc = support.service(self, self.store, self.registry, engine_runs_root=runs)
        events = run_dir / "events.jsonl"
        good = events.read_bytes()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            for refused in (True, False, True):
                events.write_bytes(good + b'{"refused":1}\n' if refused else good)
                svc.poll_engine_runs()
        self.assertEqual(err.getvalue().count("console: engine_run_unreadable"), 2)

    def test_the_poll_thread_reads_the_engine_runs_and_names_a_failure(self):
        svc = support.service(self, self.store, self.registry, engine_runs_root=self.root / "runs",
                              session_poll_seconds=3600)
        svc._session_poll_seconds = 0

        def fail():
            raise ValueError("boom")

        err = io.StringIO()
        with contextlib.ExitStack() as stack:
            for name in ("poll_sessions", "poll_deliveries", "renudge", "finish_stops", "revive"):
                stack.enter_context(mock.patch.object(svc, name))
            stack.enter_context(mock.patch.object(svc, "nudge_idle", side_effect=svc._stop.set))
            stack.enter_context(mock.patch.object(svc, "poll_engine_runs", side_effect=fail))
            stack.enter_context(contextlib.redirect_stderr(err))
            svc._poll_loop()
        self.assertIn("console: engine_poll_failed ValueError: boom", err.getvalue())

    def test_the_service_reads_the_engine_runs_at_startup(self):
        runs = self.root / "runs"
        self.make_run(runs, self.holder())
        svc = support.service(self, self.store, self.registry, engine_runs_root=runs)
        self.assertEqual(self.entry(svc)["engine_runs"][0]["text"], "its manager is working on it, planning")

    def test_a_guest_scope_keeps_only_its_projects_engine_runs_and_no_line(self):
        scoped = guest.scoped({"engine_runs": [live_state(), live_state("other/app")], "states": []},
                              frozenset({"acme/app"}))
        self.assertEqual(scoped["engine_runs"], (live_state(),))
        self.assertIs(scoped["engine_lines"], False)
        self.assertIs(guest.scoped({"states": []}, frozenset({"acme/app"}))["engine_lines"], False)

    def test_a_guest_scope_takes_the_owners_past_records_and_drops_them(self):
        scoped = guest.scoped({"states": [], "past_records": {("acme/app", "k", "t"): object()}}, frozenset({"acme/app"}))
        self.assertIsNone(scoped["past_records"])

    def test_without_a_runs_root_no_engine_run_is_read(self):
        home = self.root / "home"
        self.make_run(home / ".agents/state/engine/runs", self.holder())
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            svc = support.service(self, self.store, self.registry, engine_runs_root=None)
            svc.poll_engine_runs()
        self.assertEqual(self.entry(svc)["engine_runs"], [])

    def test_the_support_service_reads_a_fresh_empty_runs_root(self):
        home = self.root / "home"
        self.make_run(home / ".agents/state/engine/runs", self.holder())
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            svc = support.service(self, self.store, self.registry)
            svc.poll_engine_runs()
        self.assertIsNotNone(svc._engine)
        self.assertNotIn(home, Path(svc._engine._root).parents)
        self.assertEqual(self.entry(svc)["engine_runs"], [])


class ConsoleMainTest(unittest.TestCase):
    def test_the_console_passes_the_engines_runs_root(self):
        recorded = {}

        def stop(*args, **kwargs):
            recorded.update(kwargs)
            raise RuntimeError("stop")

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"HOME": tmp}), \
                mock.patch.object(service, "ConsoleService", side_effect=stop):
            self.assertRaises(RuntimeError, console.main, ["--port", "0"])
            self.assertEqual(recorded["engine_runs_root"], engine_ledger.runs_root())


class CountingFile:
    def __init__(self, owner, handle):
        self._owner, self._handle = owner, handle

    def read(self, n=-1):
        data = self._handle.read(n)
        self._owner.bytes += len(data)
        return data

    def seek(self, *args):
        return self._handle.seek(*args)

    def __enter__(self):
        self._handle.__enter__()
        return self

    def __exit__(self, *exc):
        return self._handle.__exit__(*exc)


class CountingOpener:
    def __init__(self):
        self.calls = self.bytes = 0

    def __call__(self, path):
        self.calls += 1
        return CountingFile(self, open(path, "rb"))


if __name__ == "__main__":
    unittest.main()
