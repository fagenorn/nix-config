"""The service gives a manager its message back after a turn that ended early (#2398, ADR-console-115).

Run: just agent-workflow-tests
"""
import json
import unittest
from datetime import datetime, timezone

from agent_tools.console import manager, nudge, sessions, sprints

from . import console_test_support as support
from .test_console_briefs import PARTS
from .test_console_notices import CLAIM
from .test_console_questions import ROUND
from .test_console_reports import REPORT
from .test_console_writes import Case
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "fast"

T0 = 1_800_000_000.0
GOAL_TEXT = "make the importer resumable"
TEXT = "leave the importer's schema alone"


class LostTurnServiceTest(Case):
    def setUp(self):
        super().setUp()
        support.write_registry(self.registry, support.entries(2))
        self.queued = support.Queued()
        self.nudges = []
        self.listed = {}
        self.now = [T0]

    def log_clock(self):
        return datetime.fromtimestamp(self.now[0], timezone.utc).isoformat(timespec="microseconds")

    def begin(self):
        support.sign_in(self.store, "work")
        return self.start(
            launcher=support.Launches(), profile_dirs=[support.profile_dir(self.store, "work")],
            dispatch=self.queued, nudger=self.nudges.append, listing=lambda: dict(self.listed),
            clock=lambda: self.now[0], log_clock=self.log_clock, session_poll_seconds=3600)

    def name(self, sid):
        return manager.session_name("owner/p01", sid)

    def secret(self, sid):
        return (self.store.parent / "sprint-secrets" / sid).read_text().removesuffix("\n")

    def hook(self, svc, event, **more):
        document = {"hook_event_name": event, "session_id": "s-1", "cwd": "/srv/p01", **more}
        svc.ingest_hook(json.dumps(document).encode("utf-8"))

    def running(self, svc):
        """A sprint whose manager `s-1` is folded under its name, listed idle, and has ended a turn."""
        sid = svc.state_goal("owner/p01", GOAL_TEXT)
        self.queued.run_next()
        self.listed["s-1"] = sessions.Observation(
            "s-1", "/srv/p01", 1, "idle", None, self.name(sid), None)
        with svc._ingest:
            svc._apply(svc.log.append([("session.seen", "owner/p01", {
                "session_id": "s-1", "cwd": "/srv/p01", "repo": "/srv/p01", "state": "idle",
                "name": self.name(sid)})]))
        self.now[0] += 1
        self.hook(svc, "Stop")
        return sid

    def rows(self, kind):
        return [json.loads(row[4]) for row in support.log_rows(self.store) if row[2] == kind]

    def retries(self):
        return [sent for sent in self.nudges if sent.route == nudge.RETRY]

    def test_a_manager_whose_turn_died_after_reading_is_woken_again_with_the_message_at_most_three_times(self):
        svc = self.begin()
        sid = self.running(svc)
        self.now[0] += 9
        svc.send_message("owner/p01", sid, TEXT)
        self.queued.run_next()
        self.nudges.clear()
        self.now[0] += 10
        (first,) = svc.read_inbox(sid, self.secret(sid))
        self.assertNotIn("earlier_turn_ended", first)
        message_id = first["id"]

        for tried in range(sprints.RETRY_LIMIT):
            self.now[0] += 10
            self.hook(svc, "StopFailure", error="server_error")
            lost_at = self.now[0]
            self.assertEqual(len(self.rows("sprint.turn_lost")), tried + 1)
            self.assertEqual(self.rows("sprint.turn_lost")[-1],
                             {"sprint_id": sid, "covers": [message_id], "error": "server_error"})
            self.now[0] = lost_at + sprints.RETRY_AFTER_MS / 1000 - 1
            svc.retry_lost()
            self.assertEqual(self.queued.jobs, [])
            self.now[0] = lost_at + sprints.RETRY_AFTER_MS / 1000
            svc.retry_lost()
            svc.retry_lost()
            self.queued.run_next()
            self.assertEqual(self.queued.jobs, [])
            self.assertEqual(self.retries(), [nudge.Nudge(
                sid, nudge.RETRY, self.name(sid), "s-1", "work", "/srv/p01")] * (tried + 1))
            self.assertEqual(self.rows("sprint.retried")[-1],
                             {"sprint_id": sid, "covers": [message_id], "route": nudge.RETRY,
                              "ok": True})
            self.assertNotIn(sid, svc._nudging)
            self.now[0] += 1
            (again,) = svc.read_inbox(sid, self.secret(sid))
            self.assertEqual((again["id"], again["text"], again["earlier_turn_ended"]),
                             (message_id, TEXT, True))
        self.assertEqual(len(self.retries()), sprints.RETRY_LIMIT)

        self.now[0] += 10
        self.hook(svc, "StopFailure", error="server_error")
        self.now[0] += 10 ** 6
        svc.retry_lost()
        self.assertEqual(self.queued.jobs, [])
        self.assertEqual(len(self.retries()), sprints.RETRY_LIMIT)
        self.assertEqual(len(self.rows("sprint.retried")), sprints.RETRY_LIMIT)

    def approved(self, svc):
        """`running`, with the brief approved so the manager may report and ask: only later sends count."""
        sid = self.running(svc)
        svc.send_brief(sid, self.secret(sid), PARTS)
        svc.approve_brief("owner/p01", sid, 1)
        while self.queued.jobs:
            self.queued.run_next()
        self.now[0] += 10
        svc.read_inbox(sid, self.secret(sid))
        self.now[0] += 10
        self.hook(svc, "Stop")
        self.nudges.clear()
        return sid

    def read_message(self, svc, sid):
        """The owner sends a message and the manager reads it; the message's id."""
        self.now[0] += 10
        svc.send_message("owner/p01", sid, TEXT)
        while self.queued.jobs:
            self.queued.run_next()
        self.now[0] += 10
        (entry,) = svc.read_inbox(sid, self.secret(sid))
        return entry["id"]

    def test_a_turn_that_replied_reported_asked_or_posted_a_notice_or_ended_normally_is_not_woken_again(self):
        svc = self.begin()
        sid = self.approved(svc)
        secret = self.secret(sid)
        sends = {
            "a reply": lambda message_id: svc.answer_message(sid, secret, message_id, "done"),
            "a report": lambda message_id: svc.send_report(sid, secret, REPORT),
            "a question round": lambda message_id: svc.ask_questions(sid, secret, ROUND),
            "a notice": lambda message_id: svc.post_notice(sid, secret, CLAIM)}
        for name, send in sends.items():
            with self.subTest(name):
                message_id = self.read_message(svc, sid)
                self.now[0] += 10
                send(message_id)
                self.now[0] += 10
                self.hook(svc, "StopFailure", error="server_error")
                self.assertEqual(self.rows("sprint.turn_lost"), [])
        for name, end in {"a normal stop": ("Stop", {}),
                          "a rate limit": ("StopFailure", {"error": "rate_limit"})}.items():
            with self.subTest(name):
                self.read_message(svc, sid)
                self.now[0] += 10
                self.hook(svc, end[0], **end[1])
                self.assertEqual(self.rows("sprint.turn_lost"), [])
        self.now[0] += 10 ** 6
        svc.retry_lost()
        self.assertEqual(self.queued.jobs, [])
        self.assertEqual(self.retries(), [])
        self.assertEqual(self.rows("sprint.retried"), [])

        message_id = self.read_message(svc, sid)
        self.now[0] += 10
        self.hook(svc, "StopFailure", error="server_error")
        self.assertEqual(self.rows("sprint.turn_lost"), [
            {"sprint_id": sid, "covers": [message_id], "error": "server_error"}])


if __name__ == "__main__":
    unittest.main()
