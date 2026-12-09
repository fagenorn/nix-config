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

from agent_tools.console import engine_runs, sprint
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


class SprintLimitsTest(ReviveCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        (home := self.tmp / "home" / ".agents/share").mkdir(parents=True)
        (home / "host-declaration.json").write_text(
            json.dumps({**json.loads(DECLARATION.read_text()), "build_slots": 2, "verify_slots": 2}), encoding="utf-8")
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
        delivery of issue 12, a taken build slot, a taken check slot that names its holder and two waiters."""
        runs = self.tmp / "runs"
        runs.mkdir()
        run = runs / "12-20270115T090000Z-ab12"
        run.mkdir()
        document = {member: "x" for member in ("host", "platform_revision", "procedure")}
        document.update(inputs={}, issue=12, project="owner/p01", run=run.name, sequence=1,
                        started=RUN_STARTED)
        (run / "run.json").write_text(json.dumps(document))
        (run / "events.jsonl").write_text(json.dumps(
            {"at": RUN_STARTED, "event": "step_entered", "stage": "building", "step": "build", "visit": 1}) + "\n")
        (run / "lock").write_text(json.dumps({"pid": 4242, "started": RUN_STARTED}))
        dirs = self.profiles(work=None, home=None)
        svc = self.begin(profile_dirs=list(dirs.values()), engine_runs_root=runs)
        svc._engine = engine_runs.EngineRuns(runs, alive=lambda pid, started: True)
        sid = self.on_track(svc)
        self.assertEqual(self.launches.calls[0].profile, "work")
        self.readings(svc, lambda profile: self.weekly(0.4 if profile == "work" else 0.1))
        self.now[0] = T0 + SPRINT_AGE
        svc.poll_engine_runs()
        self.hold(self.build_dir / "slot-0.lock")
        verify_queue.record_holder(self.hold(self.check_dir / "slot-0.lock"), "owner/p01", "just test")
        for key, live, repository in (("first", False, "owner/p02"), ("second", True, "owner/p03")):
            ticket = verify_queue.join(self.check_dir, key, live, repository, T0)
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
            "running deliveries: 1",
            "  issue 12: building, running for 1 h 0 min",
            "build slot 0: taken, holder not named",
            "build slot 1: free",
            "check slot 0: taken by just test in owner/p01",
            "check slot 1: free",
            "check queue: 2 waiting",
            "  1. owner/p03, live",
            "  2. owner/p02",
        ])
        self.assertRegex(answered, r"^console answered in \d+ ms$")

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
        for words in ("weekly allowance", "other accounts with room", "age", "running delivery", "build slot",
                      "check slot", "queue", "how long the console took"):
            self.assertIn(words, line)


if __name__ == "__main__":
    unittest.main()
