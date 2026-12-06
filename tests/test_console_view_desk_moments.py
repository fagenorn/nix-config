"""A sprint row reads what is going on, with a wait or an open card beside it and never in its place (#2303)."""
import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .console_desk_moments import STATED_UNTIL, moment_1, moment_2, moment_3
from .test_console_view import entry, out

TIER = "fast"

BUILDING = "Building 3 issues: “Resume the import”, “Retry on a crash” and 1 more"


def row(view):
    got = entry(view)
    return got["turn_text"], got["now_text"], got["now_until"]


class DeskMomentsTest(unittest.TestCase):
    def test_a_sprint_with_deliveries_moving_reads_what_is_built_beside_a_wait_or_an_open_card(self):
        one = moment_1()
        self.assertEqual(row(one), ("moving on its own", BUILDING, None))
        self.assertEqual(one["next_expected"], STATED_UNTIL)
        self.assertEqual(row(moment_2()), ("waits on you", BUILDING, None))
        quota = moment_1(capacity=out())
        self.assertEqual(row(quota), ("paused until", BUILDING, None))

    def test_a_stalled_sprint_reads_nothing_is_running_with_or_without_an_open_card(self):
        self.assertEqual(row(moment_3()), ("waits on you", "nothing is running", None))
        self.assertEqual(row(moment_3(answered=True)), ("may be stuck", "nothing is running", None))
