"""What the console publishes for `sprint limits`: the manager's profile and the running deliveries, owner-only (#2479).

Run: just agent-workflow-tests
"""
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

from agent_tools.console import engine_runs, guest, sprint
from agent_tools.console.sprints import Manager
from agent_tools.delivery.engine_ledger import RunState
from agent_tools.hosts import build_slot

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)
from .test_console_revive_service import T0, ReviveCase
from .test_console_view import MIN, T0_MS, derive_view, iso, reported, started, state

TIER = "fast"  # the view is derived in memory; the command runs against a local service in a temporary directory

REPO_ROOT = Path(__file__).resolve().parents[1]
DECLARATION = REPO_ROOT / "home/common/agent-skills/host-declaration.json"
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
        (home := self.tmp / "home" / ".agents/share").mkdir(parents=True)
        (home / "host-declaration.json").write_text(
            json.dumps({**json.loads(DECLARATION.read_text()), "build_slots": 2}), encoding="utf-8")
        self.build_dir = self.tmp / "build-slots"
        self.build_dir.mkdir()
        environment = mock.patch.dict(os.environ, {"HOME": str(self.tmp / "home"), build_slot.DIR_ENV: str(self.build_dir)})
        environment.start()
        self.addCleanup(environment.stop)

    def world(self):
        """A console whose sprint's manager runs on `work` (60 left of the week) beside `home` (90 left), with one running
        delivery of issue 12 (continued, so its lock is newer than the run), one of issue 13 queued for a build slot
        before its first step, and a ticket for that queued run in the host's build slot directory."""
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
        waiting = build_slot.join(self.build_dir, WAITER_RUN, False)
        self.addCleanup(build_slot.leave, waiting)
        return svc, sid

    def limits(self, svc, sid):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err), \
                mock.patch.object(sprint, "now", return_value=T0 + SPRINT_AGE):
            code = sprint.main(["limits", "--sprint", sid, "--port", str(svc.address[1])])
        self.assertEqual((code, err.getvalue()), (0, ""))
        return out.getvalue().splitlines()

    def test_limits_prints_the_account_rooms_ages_and_build_slots_while_another_writer_holds_the_ingest_lock(self):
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
            "build slots declared: 2",
            "  issue 12 holds a build slot",
            "  issue 13 waits at place 1, for 30 min",
            "a place missing from the sprint's own waiters is another waiter on this host",
        ])
        self.assertRegex(answered, r"^console answered in \d+ ms$")

    def test_an_invalid_host_declaration_costs_the_build_lines_only_and_never_a_traceback(self):
        svc, sid = self.world()
        declaration = self.tmp / "home" / ".agents/share/host-declaration.json"
        declaration.write_text(json.dumps({**json.loads(DECLARATION.read_text()), "build_slots": "two"}), encoding="utf-8")
        *lines, answered = self.limits(svc, sid)
        self.assertEqual(lines[:6], [
            "account: work, 60% of its weekly allowance left",
            "other accounts with room: home (90% left)",
            "sprint age: 2 h 0 min",
            "running deliveries: 2",
            "  issue 12: building, running for 1 h 0 min",
            "  issue 13: waiting for a free build slot on this host, running for 30 min",
        ])
        self.assertRegex(lines[6], r"^build slots: the host declaration is unusable \(.+\)$")
        self.assertEqual(lines[7:], [
            "  issue 13 waits at place 1, for 30 min",
            "a place missing from the sprint's own waiters is another waiter on this host",
        ])
        self.assertRegex(answered, r"^console answered in \d+ ms$")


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
