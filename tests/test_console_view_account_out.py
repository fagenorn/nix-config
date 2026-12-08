"""The row of a sprint whose manager waits on its account's reset (issue 2400); the fixtures are those of `test_console_view`."""
import dataclasses
import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_view import A, T0_MS, MIN, U, entry, iso, line, out, started, with_manager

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
