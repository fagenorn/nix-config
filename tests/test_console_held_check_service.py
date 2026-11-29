"""A held check without steps is withheld from the owner and its sprint's manager is asked once (issue 1791).

Run: just agent-workflow-tests
"""
import json
import unittest

from agent_tools.console import inbox, sprints
from agent_tools.console.event_log import EventLog

from . import console_test_support as support
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_held_check_steps import KEY, sprint_rows
from .test_console_inbox import HUMAN, ac_body, held_issue
from .test_console_tracker import Case, Scripted, open_keys

TIER = "integration"  # a live console service and its sqlite log


def card(*lines):
    return inbox.items_from_node("owner/p00", "octo/p00", held_issue(7, ac_body(HUMAN, *lines)))


def asked(store):
    return [json.loads(row[4]) for row in support.log_rows(store) if row[2] == "sprint.messaged"]


class HeldCheckServiceTest(Case):
    def write(self, *rows):
        EventLog(self.store).append([(e.kind, e.project, e.payload) for e in rows])

    def test_a_bare_held_check_asks_its_sprints_manager_once_and_shows_once_steps_are_given(self):
        (bare,) = card()
        self.assertTrue(bare["steps_missing"])
        (stepped,) = card("  - Steps: open the page")
        self.assertEqual(bare["key"], stepped["key"])
        self.write(*sprint_rows(1, "owner/p00", "s1", (7,)))
        svc = self.open(Scripted([bare], [bare], [stepped]))
        svc.poll_tracker()
        svc.poll_tracker()
        self.assertEqual(open_keys(svc), [])
        rows = [row for row in asked(self.store) if row.get("check") == KEY]
        self.assertEqual(len(rows), 1)
        self.assertIn("AC1", rows[0]["text"])
        self.assertIn("#7", rows[0]["text"])
        (message,) = [m for m in sprints.unread(svc._sprints["s1"]) if m.kind == "steps"]
        self.assertEqual(message.check, KEY)
        svc.poll_tracker()
        self.assertEqual(open_keys(svc), [KEY])
        self.assertEqual(len([row for row in asked(self.store) if row.get("check") == KEY]), 1)

    def test_with_no_open_sprint_naming_the_issue_the_bare_card_shows_and_nothing_is_sent(self):
        (bare,) = card()
        for label, rows in (("no sprint", ()), ("another issue", sprint_rows(1, "owner/p00", "s1", (9,)))):
            with self.subTest(label):
                self.setUp()
                self.write(*rows) if rows else None
                svc = self.open(Scripted([bare]))
                svc.poll_tracker()
                self.assertEqual(open_keys(svc), [KEY])
                self.assertEqual(asked(self.store), [])

    def test_a_reachable_manager_is_nudged_for_the_request(self):
        (bare,) = card()
        self.write(*sprint_rows(1, "owner/p00", "s1", (7,)))
        queued = support.Queued()
        sent = []
        svc = self.open(Scripted([bare]), dispatch=queued, nudger=sent.append)
        svc.poll_tracker()
        self.assertEqual(len(queued.jobs), 1)


if __name__ == "__main__":
    unittest.main()
