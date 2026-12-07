"""A stopped engine run reaches its sprint's manager: one inbox message per stop and a wake.

Run: just test-files tests/test_console_stop_messages.py
"""

import unittest
from datetime import datetime

from agent_tools.console import event_log, sprints
from agent_tools.console.view import derive_view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_held_check_steps import sprint_rows
from .test_console_view import MESSAGE_SID, message_at, message_row, message_rows, messaged_row, nudged_row, state

TIER = "integration"

AT = int(datetime.fromisoformat(message_at(8)).timestamp() * 1000)
KEY = "41-20261121T160000Z-ab12 claim-lost 2026-11-21T16:00:01Z"


def stop_row(seq, key=KEY, text="the run stopped"):
    return message_row(seq, event_log.SPRINT_MESSAGED, {"goal": "g", "text": text, "engine_stop": key})


def page_sprint(rows):
    view = derive_view([state("p00", 1)], sprints=sprints.sprint_states(rows), now_ms=AT + 60_000)
    return view["entries"][0]["sprints"][0]


class RunStoppedMessageTest(unittest.TestCase):
    def test_a_messaged_row_with_an_engine_stop_folds_to_an_unread_run_stopped_inbox_message(self):
        rows = message_rows(stop_row(3))
        folded = sprints.sprint_states(rows)[MESSAGE_SID]

        (message,) = folded.messages
        entry = sprints.inbox_entry(message)

        self.assertEqual((message.kind, message.engine_stop), ("run-stopped", KEY))
        self.assertEqual(sprints.unread(folded), (message,))
        self.assertEqual((entry["kind"], entry["text"]), ("run-stopped", "the run stopped"))

    def test_a_run_stopped_message_is_not_shown_on_the_owners_page_as_a_message(self):
        rows = message_rows(stop_row(3), messaged_row(4, "keep the schema"))

        sprint = page_sprint(rows)

        self.assertEqual([m["id"] for m in sprint["messages"]], [4])

    def test_a_delivered_unread_run_stopped_message_does_not_read_as_the_owners_unread_message(self):
        read = message_row(6, event_log.SPRINT_READ, {"through": 5})
        base = [*sprint_rows(1, "p00", MESSAGE_SID, (41,)), read]
        plain = page_sprint(base)["now_text"]
        control = page_sprint([*base, messaged_row(7, "keep the schema"), nudged_row(8, 7, True)])["now_text"]
        stopped = page_sprint([*base, stop_row(7), nudged_row(8, 7, True)])["now_text"]

        self.assertEqual(control, sprints.NOW_UNREAD_TEXT)
        self.assertEqual(stopped, plain)
