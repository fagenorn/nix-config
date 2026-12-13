"""What the console publishes for `sprint limits`: the manager's profile and the running deliveries, owner-only (#2479).

Run: just agent-workflow-tests
"""
import builtins
import dataclasses
import json
import os
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from agent_tools.console import engine_runs, guest, limits, sprint
from agent_tools.console.sprints import Manager
from agent_tools.delivery.engine_ledger import RunState
from agent_tools.hosts import build_slot

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)
from .test_console_revive_service import T0, ReviveCase
from .test_console_view import MIN, T0_MS, derive_view, iso, reported, started, state

TIER = "fast"  # the view is derived in memory; the command runs against a local service in a temporary directory

SPRINT_AGE = 2 * 3600  # seconds from the sprint's start to the call
RUN_STARTED = "2027-01-15T09:00:00Z"  # T0 + 3600 seconds in the fixture's clock (T0 is 2027-01-15T08:00:00Z)
QUEUED_STARTED = "2027-01-15T09:30:00Z"  # the second delivery's start, and the `at` of its build-slot wait
RETAKEN = "2027-01-15T09:45:00Z"  # when a continue took the first delivery's lock again: never its age
HOLDER_RUN = "12-20270115T090000Z-ab12"
WAITER_RUN = "13-20270115T093000Z-cd34"

SID = "a" * 16
RUN = "4-20261112T100100Z-ab12"
RUN_STARTED = "2026-11-12T10:01:00Z"  # RUN's start stamp, 20261112T100100Z


class PublishedStateTest(unittest.TestCase):
    def sprint_node(self, view):
        (node,) = [s for e in view["entries"] for s in e["sprints"]]
        return node

    def view(self):
        at = iso(T0_MS + 5 * MIN)
        manager = Manager("started", iso(T0_MS), "work", "p00 sprint " + SID)
        sprint = dataclasses.replace(reported(started(SID), T0_MS), manager=manager)
        run = RunState(RUN, "p00", 4, "building", "step", None, None, False, at, None, True, engine_alive=True)
        return derive_view([state("p00", 1)], sprints={SID: sprint}, now_ms=T0_MS + 60 * MIN, engine_runs=[run],
                           engine_events={RUN: ({"event": "step_entered", "at": at, "step": "building", "visit": 1,
                                                 "stage": "building"},)})

    def test_the_owners_view_carries_the_managers_profile_and_running_deliveries_and_a_guests_view_carries_neither(self):
        owner = self.sprint_node(self.view())
        self.assertEqual(owner["manager_profile"], "work")
        self.assertEqual(owner["running"], [{"issue": 4, "run": RUN, "started_at": RUN_STARTED,
                                             "stage_text": "building", "build_wait_since": None}])
        shown = self.sprint_node(guest.scrub(self.view()))
        self.assertNotIn("manager_profile", shown)
        self.assertNotIn("running", shown)


class SprintLimitsTest(ReviveCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def world(self):
        """A console whose sprint's manager runs on `work` (60 left of the week) beside `home` (90 left), with one running
        delivery of issue 12 (continued, so its lock is newer than the run), one of issue 13 queued for a build slot
        before its first step."""
        runs = self.tmp / "runs"
        runs.mkdir()
        for issue, name, started, event in (
                (12, HOLDER_RUN, RUN_STARTED,
                 {"at": RUN_STARTED, "event": "step_entered", "stage": "building", "step": "build", "visit": 1}),
                (13, WAITER_RUN, QUEUED_STARTED,
                 {"at": QUEUED_STARTED, "event": "wait_started", "until": None, "wait": "host-build"})):
            run = runs / name
            run.mkdir()
            document = {member: "x" for member in ("host", "platform_revision", "procedure")}
            document.update(inputs={}, issue=issue, project="owner/p01", run=name, sequence=1, started=started)
            (run / "run.json").write_text(json.dumps(document))
            (run / "events.jsonl").write_text(json.dumps(event) + "\n")
            (run / "lock").write_text(json.dumps({"pid": 4242, "started": RETAKEN}))
        dirs = self.profiles(work=None, home=None)
        svc = self.begin(profile_dirs=list(dirs.values()), engine_runs_root=runs)
        svc._engine = engine_runs.EngineRuns(runs, alive=lambda pid, started: True)
        sid = self.on_track(svc)
        self.assertEqual(self.launches.calls[0].profile, "work")
        self.readings(svc, lambda profile: self.weekly(0.4 if profile == "work" else 0.1))
        self.now[0] = T0 + SPRINT_AGE
        svc.poll_engine_runs()
        return svc, sid

    def limits(self, svc, sid):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err), \
                mock.patch.object(sprint, "now", return_value=T0 + SPRINT_AGE):
            code = sprint.main(["limits", "--sprint", sid, "--port", str(svc.address[1])])
        self.assertEqual((code, err.getvalue()), (0, ""))
        return out.getvalue().splitlines()

    def test_limits_prints_the_account_rooms_ages_and_build_waits_while_another_writer_holds_the_ingest_lock(self):
        svc, sid = self.world()
        held, release = threading.Event(), threading.Event()

        def writer():
            with svc._ingest:
                held.set()
                release.wait(30)

        thread = threading.Thread(target=writer)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(release.set)
        self.assertTrue(held.wait(10))
        started = time.monotonic()
        *lines, answered = self.limits(svc, sid)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(lines, [
            "account: work, 60% of its weekly allowance left",
            "other accounts with room: home (90% left)",
            "sprint age: 2 h 0 min",
            "running deliveries: 2",
            "  issue 12: building, running for 1 h 0 min",
            "  issue 13: waiting for a free build slot on this host, running for 30 min",
            "build slots: 1 of this sprint's deliveries wait for one",
            "  issue 12 is not waiting for a build slot",
            "  issue 13 waits for a build slot, for 30 min",
        ])
        self.assertRegex(answered, r"^console answered in \d+ ms$")

    def slot_tail(self, svc, sid, reading):
        """The lines `sprint limits` prints after the sprint's own build lines, with `reading` as the slot reader's answer."""
        with mock.patch.object(build_slot, "read_slots", return_value=reading) as reader:
            *lines, _answered = self.limits(svc, sid)
        reader.assert_called_once_with()
        return lines[lines.index("  issue 13 waits for a build slot, for 30 min") + 1:]

    def test_each_declared_build_slot_is_listed_as_taken_by_its_recorded_holder_or_as_free(self):
        svc, sid = self.world()
        held = T0 + SPRINT_AGE - 90 * 60
        reading = build_slot.SlotReading((build_slot.SlotState(0, True, "owner/p02 session", held),
                                          build_slot.SlotState(1, False)), ())
        self.assertEqual(self.slot_tail(svc, sid, reading), [
            "host build slots: 2 declared",
            "  slot 0: taken by owner/p02 session, for 1 h 30 min",
            "  slot 1: free",
            "waiting for a build slot on this host: nobody"])
        unrecorded = build_slot.SlotReading((build_slot.SlotState(0, True),), ())
        self.assertEqual(self.slot_tail(svc, sid, unrecorded)[:2],
                         ["host build slots: 1 declared", "  slot 0: taken, holder not recorded"])

    def test_the_whole_waiting_line_is_listed_in_arrival_order_with_each_waiters_project_and_age(self):
        svc, sid = self.world()
        reading = build_slot.SlotReading((build_slot.SlotState(0, False),), (
            build_slot.LineState("11-20270115T080000Z-aa11", "owner/p02", 5400.0),
            build_slot.LineState(WAITER_RUN, "owner/p01", 1800.0),
            build_slot.LineState("14-20270115T094500Z-ee55", None, 120.0)))
        self.assertEqual(self.slot_tail(svc, sid, reading)[2:], [
            "waiting for a build slot on this host: 3",
            "  1. 11-20270115T080000Z-aa11 (owner/p02), waiting 1 h 30 min",
            f"  2. {WAITER_RUN} (owner/p01), waiting 30 min",
            "  3. 14-20270115T094500Z-ee55, waiting 2 min"])

    def test_the_command_reads_slot_state_only_through_the_reader_and_never_opens_a_file_under_the_slot_directory(self):
        svc, sid = self.world()
        slots = self.tmp / "slots"
        slots.mkdir()
        (slots / "slot-0.lock").write_text("{}")
        opened = []
        real_open, real_os_open = builtins.open, os.open

        def watch(real):
            def guarded(path, *args, **kwargs):
                if isinstance(path, (str, bytes, os.PathLike)) and slots in Path(os.fsdecode(path)).parents:
                    opened.append(path)
                return real(path, *args, **kwargs)
            return guarded

        reading = build_slot.SlotReading((build_slot.SlotState(0, False),), ())
        with mock.patch.dict(os.environ, {build_slot.DIR_ENV: str(slots)}), \
                mock.patch.object(builtins, "open", watch(real_open)), mock.patch.object(os, "open", watch(real_os_open)):
            tail = self.slot_tail(svc, sid, reading)
        self.assertEqual(opened, [])
        self.assertEqual(tail[:2], ["host build slots: 1 declared", "  slot 0: free"])


class LinesTest(unittest.TestCase):
    def test_a_held_slot_whose_admission_time_is_not_a_finite_number_is_listed_as_taken_with_no_age(self):
        for stamp in (float("inf"), float("-inf"), float("nan")):
            with self.subTest(stamp=stamp):
                reading = build_slot.SlotReading((build_slot.SlotState(0, True, "owner/p02 session", stamp),), ())
                self.assertEqual(limits.slot_lines(reading, 1000.0), [
                    "host build slots: 1 declared", "  slot 0: taken by owner/p02 session",
                    "waiting for a build slot on this host: nobody"])

    def test_a_delivery_with_no_known_start_is_running_for_an_unknown_time_and_waiters_are_listed_longest_first(self):
        sprint_entry = {"stated_at": "2027-01-15T08:00:00Z", "running": [
            {"issue": 7, "run": "r-7", "started_at": None, "stage_text": "building", "build_wait_since": None},
            {"issue": 8, "run": "8-20270115T093000Z-aa11", "started_at": "2027-01-15T09:30:00Z",
             "stage_text": "waiting", "build_wait_since": "2027-01-15T09:50:00Z"},
            {"issue": 9, "run": "9-20270115T093000Z-bb22", "started_at": "2027-01-15T09:30:00Z",
             "stage_text": "waiting", "build_wait_since": "2027-01-15T09:30:00Z"}]}
        now = 1800008400  # 2027-01-15T10:20:00Z
        self.assertEqual(limits.delivery_lines(sprint_entry, now)[2:5], [
            "  issue 7: building, running for an unknown time",
            "  issue 8: waiting, running for 50 min", "  issue 9: waiting, running for 50 min"])
        self.assertEqual(limits.build_lines(sprint_entry, now), [
            "build slots: 2 of this sprint's deliveries wait for one",
            "  issue 7 is not waiting for a build slot",
            "  issue 9 waits for a build slot, for 50 min",
            "  issue 8 waits for a build slot, for 30 min"])

    def test_a_running_activation_is_listed_as_taking_the_next_build_slot_ahead_of_every_delivery(self):
        commit = "0123456789abcdef0123456789abcdef01234567"
        sprint_entry = {"sprint_id": "s-1", "stated_at": "2027-01-15T08:00:00Z", "running": []}
        now = 1800008400  # 2027-01-15T10:20:00Z

        def lines(activation):
            view = {"entries": [{"projects": [{"sprints": [sprint_entry]}]}], "activation": activation}
            return limits.limits_lines(view, "s-1", now)

        running = {"text": "Activating", "state": "running", "commit": commit, "root": "/r", "activate": False}
        shown = lines(running)
        slots = shown.index("build slots: none of this sprint's deliveries waits for one")
        self.assertEqual(shown[slots + 1:], [
            "  activation of 0123456789ab is running: while it waits for a build slot it is served ahead of every delivery"])
        for other in ({**running, "state": state_} for state_ in ("pending", "failed", "activated")):
            self.assertEqual(lines(other)[-1], shown[slots])
        self.assertEqual(lines(None)[-1], shown[slots])


class ContractTest(unittest.TestCase):
    def test_the_printed_rule_book_names_sprint_limits_and_what_it_shows(self):
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(sprint.main(["contract"]), 0)
        (line,) = [each for each in out.getvalue().splitlines() if "`sprint limits`" in each]
        for shown in ("weekly allowance", "accounts with room", "ages", "build slot", "answer time"):
            self.assertIn(shown, line)


if __name__ == "__main__":
    unittest.main()
