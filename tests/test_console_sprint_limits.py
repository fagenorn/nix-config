"""`sprint limits`: a manager reads its account, the other accounts with room, its sprint's and deliveries' ages and the
host's build and check slots from the console's published state and the slot files, never under the ingest lock (#2479).

Run: just agent-workflow-tests
"""
import fcntl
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

from agent_tools.console import engine_runs, limits, sprint
from agent_tools.delivery import verify_queue

from . import console_test_support as support
from .test_console_revive_service import T0, ReviveCase
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "fast"  # a local service on a free port, its sqlite log and slot files in a temporary directory

REPO_ROOT = Path(__file__).resolve().parents[1]
DECLARATION = REPO_ROOT / "home/common/agent-skills/host-declaration.json"
SPRINT_AGE = 2 * 3600  # seconds from the sprint's start to the call
RUN_AGE = 3600  # seconds from the delivery's start to the call
RUN_STARTED = "2027-01-15T09:00:00Z"  # T0 + 3600 seconds in the fixture's clock (T0 is 2027-01-15T08:00:00Z)
QUEUED_STARTED = "2027-01-15T09:30:00Z"  # the second delivery's start
RETAKEN = "2027-01-15T09:45:00Z"  # when a continue took the first delivery's lock again: never its age


class SprintLimitsTest(ReviveCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        (home := self.tmp / "home" / ".agents/share").mkdir(parents=True)
        (home / "host-declaration.json").write_text(
            json.dumps({**json.loads(DECLARATION.read_text()), "build_slots": 2, "verify_slots": 2,
                        "verify_short_lane": {"slots": 1, "bound_seconds": 30,
                                              "commands": {"owner/p01": [["just", "lint"]]}}}), encoding="utf-8")
        self.build_dir, self.check_dir = self.tmp / "build-slots", self.tmp / "verify-slots"
        for directory in (self.build_dir, self.check_dir):
            directory.mkdir()
        environment = mock.patch.dict(os.environ, {
            "HOME": str(self.tmp / "home"), "BUILD_SLOT_DIR": str(self.build_dir),
            "VERIFY_SLOT_DIR": str(self.check_dir)})
        environment.start()
        self.addCleanup(environment.stop)
        self.descriptors = []

    def hold(self, path):
        descriptor = verify_queue.open_shared(path)
        self.descriptors.append(descriptor)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return descriptor

    def world(self):
        """A console whose sprint's manager runs on `work` (60 left of the week) beside `home` (90 left), with one running
        delivery of issue 12 (continued, so its lock is newer than the run), one of issue 13 still queued for a build
        slot before its first step, a taken build slot and a taken check slot and a taken short slot that name their
        holders and three waiters."""
        runs = self.tmp / "runs"
        runs.mkdir()
        for issue, name, started, event in (
                (12, "12-20270115T090000Z-ab12", RUN_STARTED,
                 {"at": RUN_STARTED, "event": "step_entered", "stage": "building", "step": "build", "visit": 1}),
                (13, "13-20270115T093000Z-cd34", QUEUED_STARTED,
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
        verify_queue.record_holder(self.hold(self.build_dir / "slot-0.lock"), "owner/p01", "engine deliver issue 12")
        verify_queue.record_holder(self.hold(self.check_dir / "slot-0.lock"), "owner/p01", "just test")
        short = verify_queue.SHORT_LANE
        verify_queue.record_holder(self.hold(self.check_dir / verify_queue.slot_name(short, 0)), "owner/p01", "just lint")
        for key, live, repository, lane in (("first", False, "owner/p02", verify_queue.LONG_LANE),
                                            ("second", True, "owner/p03", verify_queue.LONG_LANE),
                                            ("third", False, "owner/p04", short)):
            ticket = verify_queue.join(self.check_dir, key, live, repository, T0, lane=lane)
            self.descriptors.append(ticket.descriptor)
            self.addCleanup(os.close, ticket.descriptor)
        return svc, sid

    def limits(self, svc, sid):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err), \
                mock.patch.object(sprint, "now", return_value=T0 + SPRINT_AGE):
            code = sprint.main(["limits", "--sprint", sid, "--port", str(svc.address[1])])
        self.assertEqual((code, err.getvalue()), (0, ""))
        return out.getvalue().splitlines()

    def test_limits_prints_the_account_the_accounts_with_room_the_ages_the_slots_and_the_answer_time(self):
        svc, sid = self.world()
        *lines, answered = self.limits(svc, sid)
        self.assertEqual(lines, [
            "account: work, 60% of its weekly allowance left",
            "other accounts with room: home (90% left)",
            "sprint age: 2 h 0 min",
            "running deliveries: 2",
            "  issue 12: building, running for 1 h 0 min",
            "  issue 13: waiting for a free build slot on this host, running for 30 min",
            "build slot 0: taken by engine deliver issue 12 in owner/p01",
            "build slot 1: free",
            "check slot 0: taken by just test in owner/p01",
            "check slot 1: free",
            "check queue: 2 waiting",
            "  1. owner/p03, live",
            "  2. owner/p02",
            "short check slot 0: taken by just lint in owner/p01",
            "short check queue: 1 waiting",
            "  1. owner/p04",
        ])
        self.assertRegex(answered, r"^console answered in \d+ ms$")

    def test_a_slot_file_past_the_count_is_listed_only_while_held_and_one_that_cannot_be_read_is_not_free(self):
        svc, sid = self.world()
        (self.check_dir / "slot-9.lock").write_text("")  # left behind by a larger count: no slot
        self.hold(self.check_dir / "slot-3.lock")  # still held under a lowered count: a slot
        unreadable = self.build_dir / "slot-1.lock"
        unreadable.write_text("")
        os.chmod(unreadable, 0)
        self.addCleanup(os.chmod, unreadable, 0o600)
        lines = self.limits(svc, sid)
        self.assertIn("check slot 3: taken, holder not named", lines)
        self.assertNotIn("check slot 9: free", lines)
        self.assertEqual([line for line in lines if line.startswith("check slot")],
                         ["check slot 0: taken by just test in owner/p01", "check slot 1: free", "check slot 3: taken, holder not named"])
        self.assertIn("build slot 1: unreadable, not known whether taken", lines)

    def test_the_answer_time_is_what_the_console_took_to_answer(self):
        svc, sid = self.world()
        asked = sprint.ask

        def slow(*arguments):
            time.sleep(0.3)
            return asked(*arguments)

        with mock.patch.object(sprint, "ask", slow):
            *_, answered = self.limits(svc, sid)
        self.assertGreaterEqual(int(answered.split()[3]), 300)

    def test_limits_answers_within_two_seconds_while_another_writer_holds_the_ingest_lock(self):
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
        self.assertIn("account: work, 60% of its weekly allowance left", lines)
        self.assertRegex(answered, r"^console answered in \d+ ms$")

    def test_the_rule_book_names_sprint_limits_and_what_it_shows(self):
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(sprint.main(["contract"]), 0)
        (line,) = [line for line in out.getvalue().splitlines() if "`sprint limits`" in line]
        for words in ("weekly allowance", "other accounts with room", "sprint's age", "running delivery and its age",
                      "build slot and check slot", "command and repository holding it", "check queue",
                      "how long the console took"):
            self.assertIn(words, line)


class AccountLinesTest(unittest.TestCase):
    @staticmethod
    def entry(profile, account, others, duplicate_of=None):
        return {"profile": profile, "state": "ok", "week_left": 70, "excluded": False, "signin": {"state": "signed_in"},
                "account": account, "same_account_as": others, "duplicate_of": duplicate_of}

    def test_every_profile_of_the_managers_account_stays_out_of_the_other_accounts_with_room(self):
        profiles = [self.entry("alpha", "one@x", ["beta"], duplicate_of="beta"), self.entry("beta", "one@x", ["alpha"]),
                    self.entry("gamma", "two@x", [])]
        lines = limits.account_lines({"capacity": {"profiles": profiles}}, {"manager_profile": "alpha"})
        self.assertEqual(lines, ["account: alpha, 70% of its weekly allowance left",
                                 "other accounts with room: gamma (70% left)"])


if __name__ == "__main__":
    unittest.main()
