"""A manager's repeated send is answered as a repeat and stored once (#2473, ADR-console-122).

Run: just agent-workflow-tests
"""
import json
import time
import unittest
from datetime import datetime, timezone

from agent_tools.console import service, sprints

from . import console_test_support as support
from .test_console_briefs import GOAL_TEXT, JSON, PARTS
from .test_console_notices import HEADS_UP
from .test_console_questions import Q0, Q1, ROUND
from .test_console_reports import REPORT
from .test_console_writes import Case
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "fast"  # a local service on a free port and its sqlite log
MINUTE = 60
REPLY = "yes, go ahead with the resume step"


def stored(store, kind):
    return [row for row in support.log_rows(store) if row[2] == kind]


class RepeatTest(Case):
    def open(self):
        support.write_registry(self.registry, support.entries(2))
        self.now = [time.time()]
        svc = self.start(
            clock=lambda: self.now[0],
            log_clock=lambda: datetime.fromtimestamp(self.now[0], timezone.utc).isoformat(
                timespec="microseconds"))
        sid = svc.state_goal("owner/p01", GOAL_TEXT)
        self.sid = sid
        self.secret = (self.store.parent / "sprint-secrets" / sid).read_text().removesuffix("\n")
        svc.send_brief(sid, self.secret, PARTS)
        svc.approve_brief("owner/p01", sid, 1)
        return svc

    def post(self, svc, path, **members):
        body = json.dumps({"sprint_id": self.sid, "secret": self.secret, **members}).encode()
        status, _, answer = support.post_page(svc.address, path, JSON, body)
        self.assertEqual(status, 200, answer)
        return json.loads(answer)

    def test_a_resent_report_or_reply_is_answered_as_a_repeat_and_stored_once(self):
        svc = self.open()
        message = svc._sprints[self.sid].messages[0].message_id
        first = self.post(svc, service.MESSAGE_REPLY_PATH, message=message, reply=REPLY)
        self.assertEqual(set(first), {"at"})
        later = []
        for _ in range(3):
            self.now[0] += 1  # a later send could not be mistaken for the first
            later.append(self.post(svc, service.MESSAGE_REPLY_PATH, message=message, reply=REPLY))
        self.assertEqual(later, [{"at": first["at"], "repeat": True}] * 3)
        self.assertEqual(len(stored(self.store, "sprint.answered")), 1)
        self.now[0] += 1
        other = self.post(svc, service.MESSAGE_REPLY_PATH, message=message, reply="no, wait")
        self.assertNotIn("repeat", other)
        again = self.post(svc, service.MESSAGE_REPLY_PATH, message=message, reply=REPLY)
        self.assertEqual(again, {"at": first["at"], "repeat": True})  # any stored reply, not the latest
        self.assertEqual(len(stored(self.store, "sprint.answered")), 2)

        report = self.post(svc, service.REPORT_PATH, report=REPORT)
        self.assertEqual(set(report), {"at"})
        self.now[0] += 4 * MINUTE
        self.assertEqual(self.post(svc, service.REPORT_PATH, report=REPORT),
                         {"at": report["at"], "repeat": True})
        self.assertEqual(len(stored(self.store, "sprint.reported")), 1)
        self.now[0] += 2 * MINUTE
        resent = self.post(svc, service.REPORT_PATH, report=REPORT)
        self.assertNotIn("repeat", resent)
        self.assertEqual(len(stored(self.store, "sprint.reported")), 2)

    def test_a_resent_round_or_notice_is_answered_as_a_repeat_and_stored_once(self):
        svc = self.open()
        first = self.post(svc, service.ASK_PATH, round=ROUND)
        self.assertEqual(first["questions"], len(ROUND["questions"]))
        self.assertNotIn("repeat", first)
        again = self.post(svc, service.ASK_PATH, round=ROUND)
        self.assertEqual(again, {**first, "repeat": True})
        self.assertEqual(len(stored(self.store, "questions.asked")), 1)
        resent = {"questions": [Q0, {**Q1, "question": "May the writer change?"}]}
        status, _, answer = support.post_page(svc.address, service.ASK_PATH, JSON, json.dumps(
            {"sprint_id": self.sid, "secret": self.secret, "round": resent}).encode())
        self.assertEqual(status, 409, answer)  # one open question repeated beside a new one
        self.assertIn(sprints.REPEATS_OPEN.format(n=1, round=first["round"], index=0).encode(), answer)
        self.assertEqual(len(stored(self.store, "questions.asked")), 1)
        other = self.post(svc, service.ASK_PATH, round={"questions": [
            {**Q0, "question": "Which store keeps the logs?"}], "blocker": True})
        self.assertNotIn("repeat", other)

        notice = self.post(svc, service.NOTICE_PATH, notice=HEADS_UP)
        self.assertEqual(set(notice), {"notice"})
        self.assertEqual(self.post(svc, service.NOTICE_PATH, notice=HEADS_UP),
                         {"notice": notice["notice"], "repeat": True})
        self.assertEqual(len(stored(self.store, "notice.posted")), 1)
        different = self.post(svc, service.NOTICE_PATH, notice={**HEADS_UP, "text": "another thing"})
        self.assertEqual(set(different), {"notice"})
        self.assertEqual(len(stored(self.store, "notice.posted")), 2)


if __name__ == "__main__":
    unittest.main()
