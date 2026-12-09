"""The service gives a manager its message back after a turn that ended early (#2398, ADR-console-116).

Run: just agent-workflow-tests
"""
import json
import unittest
from datetime import datetime, timezone

from agent_tools.console import manager, nudge, permission, sessions, sprints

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
        self.failing = False
        self.listed = {}
        self.now = [T0]

    def send(self, sent):
        """The nudger stand-in: records the nudge, or fails it while `failing`."""
        if self.failing:
            raise nudge.NudgeFailed("no route to the manager")
        self.nudges.append(sent)

    def log_clock(self):
        return datetime.fromtimestamp(self.now[0], timezone.utc).isoformat(timespec="microseconds")

    def begin(self, **more):
        support.sign_in(self.store, "work")
        return self.start(**more,
            launcher=support.Launches(), profile_dirs=[support.profile_dir(self.store, "work")],
            dispatch=self.queued, nudger=self.send, listing=lambda: dict(self.listed),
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
        sid = self.sid = svc.state_goal("owner/p01", GOAL_TEXT)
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
        (first,) = support.read_whole(svc, sid, self.secret(sid))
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
            (again,) = support.read_whole(svc, sid, self.secret(sid))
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

    def lose_a_read_message(self, svc, sid):
        """The owner's message is sent, read by the manager and lost with its turn; the message's id."""
        self.now[0] += 9
        svc.send_message("owner/p01", sid, TEXT)
        self.queued.run_next()
        self.now[0] += 10
        (first,) = support.read_whole(svc, sid, self.secret(sid))
        self.now[0] += 10
        self.hook(svc, "StopFailure", error="server_error")
        return first["id"]

    def test_three_tries_that_fail_to_send_leave_one_card_and_no_more_tries(self):
        svc = self.begin()
        sid = self.running(svc)
        self.lose_a_read_message(svc, sid)
        for tried in range(sprints.RETRY_LIMIT):
            self.assertIsNone(sprints.unwakeable_since(svc._sprints[sid]))
            self.failing = True
            self.now[0] += sprints.RETRY_AFTER_MS / 1000
            svc.retry_lost()
            self.queued.run_next()
            self.assertEqual(len(self.rows("sprint.retried")), tried + 1)
            self.assertFalse(self.rows("sprint.retried")[-1]["ok"])
        self.assertEqual(self.retries(), [])
        self.assertIsNotNone(sprints.unwakeable_since(svc._sprints[sid]))
        (card,) = [item for item in json.loads(svc.view_bytes)["inbox"]["open"] if item["reason"] == "unwakeable"]
        self.assertEqual(card["sprint_id"], sid)
        self.now[0] += 10 ** 6
        svc.retry_lost()
        self.assertEqual(self.queued.jobs, [])
        self.assertEqual(len(self.rows("sprint.retried")), sprints.RETRY_LIMIT)

    def test_a_message_whose_first_relay_failed_is_left_to_the_retry_once_its_turn_was_lost(self):
        svc = self.begin()
        sid = self.running(svc)
        self.failing = True
        self.lose_a_read_message(svc, sid)
        self.failing = False
        self.nudges.clear()
        self.now[0] += sprints.RENUDGE_AFTER_MS / 1000 + 10
        svc.renudge()
        self.assertEqual(self.queued.jobs, [])
        self.assertEqual(self.nudges, [])

    def test_the_hook_row_and_the_rows_of_its_lost_turn_are_one_append(self):
        svc = self.begin()
        sid = self.running(svc)
        self.now[0] += 9
        svc.send_message("owner/p01", sid, TEXT)
        self.queued.run_next()
        self.now[0] += 10
        support.read_whole(svc, sid, self.secret(sid))
        self.now[0] += 10
        appends, append = [], svc.log.append
        svc.log.append = lambda rows: (appends.append([row[0] for row in rows]), append(rows))[1]
        self.hook(svc, "StopFailure", error="server_error")
        self.assertEqual(appends, [["session.hook", "sprint.turn_lost"]])

    def test_a_manager_that_started_working_since_the_listing_is_sent_no_retry(self):
        svc = self.begin(full_listing=lambda profile, cwd: self.work())
        sid = self.running(svc)
        self.lose_a_read_message(svc, sid)
        self.listed.clear()
        self.now[0] += sprints.RETRY_AFTER_MS / 1000
        svc.retry_lost()
        self.queued.run_next()
        self.assertEqual(self.retries(), [])
        self.assertEqual(self.rows("sprint.retried"), [])
        self.assertNotIn(sid, svc._nudging)

    def work(self):
        """The full listing's stand-in: the manager shows as listed and working when it is read, as one that started meanwhile."""
        sid = self.sid
        self.listed["s-1"] = sessions.Observation(
            "s-1", "/srv/p01", 1, "busy", None, self.name(sid), int(self.now[0] * 1000) + 1000)
        return {"s-1": None}

    def test_a_retry_wake_keeps_the_mode_its_settings_refresh_wrote(self):
        modes = [permission.Permission(permission.AUTO, "rules in place")]
        svc = self.begin(permission_reader=lambda project_id, root: modes[-1], full_listing=lambda profile, cwd: frozenset())
        sid = self.running(svc)
        self.lose_a_read_message(svc, sid)
        self.listed.clear()
        modes.append(permission.Permission(permission.BYPASS, "the project changed its mode"))
        self.now[0] += sprints.RETRY_AFTER_MS / 1000
        svc.retry_lost()
        self.queued.run_next()
        self.assertEqual([sent.route for sent in self.nudges][-1:], [nudge.RETRY_WAKE])
        self.assertEqual(self.rows("sprint.retried")[-1]["permission"], modes[-1].payload())
        self.assertEqual(svc._sprints[sid].permission, modes[-1])

    def approved(self, svc):
        """`running`, with the brief approved so the manager may report and ask: only later sends count."""
        sid = self.running(svc)
        svc.send_brief(sid, self.secret(sid), PARTS)
        svc.approve_brief("owner/p01", sid, 1)
        while self.queued.jobs:
            self.queued.run_next()
        self.now[0] += 10
        support.read_whole(svc, sid, self.secret(sid))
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
        (entry,) = support.read_whole(svc, sid, self.secret(sid))
        return entry["id"]

    def test_a_report_a_question_round_or_a_notice_sent_earlier_in_the_turn_ends_the_claim_too(self):
        svc = self.begin()
        sid = self.approved(svc)
        secret = self.secret(sid)
        sends = {"a report": lambda: svc.send_report(sid, secret, REPORT),
                 "a question round": lambda: svc.ask_questions(sid, secret, ROUND),
                 "a notice": lambda: svc.post_notice(sid, secret, CLAIM)}
        for name, send in sends.items():
            with self.subTest(name):
                self.now[0] += 10
                send()
                self.read_message(svc, sid)
                self.now[0] += 10
                self.hook(svc, "StopFailure", error="server_error")
                self.assertEqual(self.rows("sprint.turn_lost"), [])
        self.now[0] += 10 ** 6
        svc.retry_lost()
        self.assertEqual(self.queued.jobs, [])
        message_id = self.read_message(svc, sid)
        self.now[0] += 10
        self.hook(svc, "StopFailure", error="server_error")
        self.assertEqual(self.rows("sprint.turn_lost"), [
            {"sprint_id": sid, "covers": [message_id], "error": "server_error"}])

    def test_an_owner_project_question_after_the_read_is_no_send_of_the_manager(self):
        svc = self.begin(project_asker=lambda ask, stop=None: None)
        sid = self.approved(svc)
        message_id = self.read_message(svc, sid)
        self.now[0] += 5
        svc.ask_project_question("owner/p01", "what does the importer do?")
        self.now[0] += 5
        self.hook(svc, "StopFailure", error="server_error")
        self.assertEqual(self.rows("sprint.turn_lost"), [
            {"sprint_id": sid, "covers": [message_id], "error": "server_error"}])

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
