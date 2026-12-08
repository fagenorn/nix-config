"""The row of a sprint whose manager waits on its account's reset (issue 2400); the fixtures are those of `test_console_view`."""
import dataclasses
import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from agent_tools.console.sprints import NOT_PICKED_UP_AFTER_MS, Message
from .test_console_view import A, T0, T0_MS, MIN, U, entry, iso, line, out, started, with_manager

TIER = "fast"

KNOWN = "its account has no allowance left until"
UNKNOWN = "its account has no allowance left, reset time unknown"


def out_until(until):
    """The `out` capacity with the profile's reset set to `until` (None: no reset known)."""
    capacity = out()
    capacity["profiles"][0]["out_until"] = until
    return capacity


class AccountOutRowTest(unittest.TestCase):
    sprint = with_manager(started(A))

    def row(self, capacity):
        return entry(line(self.sprint, T0_MS + 5 * MIN, capacity=capacity))

    def test_the_row_says_its_account_has_no_allowance_left_until_the_reset(self):
        shown = self.row(out_until(U))
        self.assertEqual((shown["now_text"], shown["state_text"], shown["manager_text"]), (KNOWN,) * 3)
        self.assertEqual((shown["now_until"], shown["state_until"], shown["manager_until"]), (U,) * 3)

    def test_with_no_known_reset_each_line_says_the_reset_time_is_unknown_and_none_ends_at_until(self):
        shown = self.row(out_until(None))
        self.assertEqual((shown["now_text"], shown["state_text"], shown["manager_text"]), (UNKNOWN,) * 3)
        self.assertEqual((shown["now_until"], shown["state_until"], shown["manager_until"]), (None,) * 3)
        for words in ("now_text", "state_text", "manager_text"):
            self.assertFalse(shown[words].endswith("until"), words)


class AccountOutOwnerTest(unittest.TestCase):
    marked = dataclasses.replace(with_manager(started(A)), no_progress_at=iso(T0_MS + MIN))

    def shown(self, capacity):
        return line(self.marked, T0_MS + 5 * MIN, capacity=capacity)

    def test_a_marked_sprint_waiting_on_its_reset_is_not_the_owners_and_has_no_no_progress_card(self):
        shown = self.shown(out())
        row = entry(shown)
        self.assertNotEqual(row["ball"], "owner")
        self.assertEqual((row["now_text"], row["now_until"]), (KNOWN, U))
        self.assertEqual((row["turn"], row["turn_until"]), ("paused", U))
        self.assertEqual([i for i in shown["inbox"]["open"] if i["reason"] == "progress"], [])
        self.assertEqual(shown["statement"]["inbox_items"], 0)
        self.assertEqual(shown["statement"]["headline"], "You're done for now")

    def test_the_same_marked_sprint_whose_account_has_room_is_the_owners_with_its_card(self):
        shown = self.shown(None)
        row = entry(shown)
        self.assertEqual((row["ball"], row["turn"]), ("owner", "owner"))
        self.assertEqual([i["reason"] for i in shown["inbox"]["open"]], ["progress"])
        self.assertEqual(shown["statement"]["inbox_items"], 1)


class AccountOutMessageTest(unittest.TestCase):
    WAITING = "waiting for the manager's return"

    def row(self, now_ms, capacity, kind="text", **fields):
        sprint = dataclasses.replace(with_manager(started(A)), messages=(Message(9, kind, T0, None, "hi", **fields),))
        return entry(line(sprint, now_ms, capacity=capacity))

    def message(self, now_ms, capacity, **fields):
        return self.row(now_ms, capacity, **fields)["messages"][0]

    def test_a_message_to_a_manager_out_until_the_reset_reads_waiting_with_the_time(self):
        for now in (T0_MS + MIN, T0_MS + NOT_PICKED_UP_AFTER_MS + MIN):
            with self.subTest(now=now):
                shown = self.message(now, out())
                self.assertEqual((shown["state"], shown["state_text"], shown["state_until"], shown["action_text"]),
                                 ("waiting", self.WAITING, U, None))
        self.assertIsNone(self.message(T0_MS + MIN, out_until(None))["state_until"])
        self.assertEqual(self.message(T0_MS + MIN, out_until(None))["state"], "waiting")

    def test_the_same_message_with_the_account_having_room_reads_sent_then_not_picked_up(self):
        self.assertEqual(self.message(T0_MS + MIN, None)["state"], "sent")
        late = self.message(T0_MS + NOT_PICKED_UP_AFTER_MS + MIN, None)
        self.assertEqual((late["state"], late["state_until"]), ("not_picked_up", None))

    def test_a_message_read_replied_to_or_held_is_not_waiting(self):
        for fields, state in (({"read_at": T0}, "picked_up"), ({"reply": "ok"}, "replied")):
            with self.subTest(fields=fields):
                self.assertEqual(self.message(T0_MS + MIN, out(), **fields)["state"], state)

    def test_the_approval_entry_waits_too_but_a_held_one_does_not(self):
        waiting = self.row(T0_MS + MIN, out(), "approved")["approval"]
        self.assertEqual((waiting["state"], waiting["state_until"]), ("waiting", U))
        held = self.row(T0_MS + MIN, out(), "approved", held=True)["approval"]
        self.assertEqual((held["state"], held["state_until"]), ("sent", None))
