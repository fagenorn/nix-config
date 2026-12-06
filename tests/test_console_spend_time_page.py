"""The Spend page's Time section renders the stream's `host_time` (#1796)."""
import unittest
from unittest import mock

from . import test_console_spend_page as spend_page
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_spend_page import find, render_spend, spend_view_fixture
from .test_console_view_host_time import IDS, view_of

TIER = "integration"

# The page's driver snapshots a fixed list of sections; this adds the Time section's.
TIME_DRIVER = spend_page.DRIVER.replace('"top-who"]', '"top-who", "time"]')


def time_section(frame: dict) -> dict:
    with mock.patch.object(spend_page, "DRIVER", TIME_DRIVER):
        done = render_spend([{"frame": frame}, {"snapshot": True}])
    (snap,) = done["snapshots"]
    # The page only reads the stream: its one request is the event stream's.
    assert done["requests"] == [["EventSource", "/api/stream"]], done["requests"]
    return snap["time"]


def cells(row: dict) -> list[str]:
    return [c["text"] for c in row["children"]]


class SpendTimeRenderTest(unittest.TestCase):
    def test_the_time_section_opens_on_the_largest_wait_and_shows_the_host_and_each_sprint_for_today_and_7_days(self):
        frame = {**spend_view_fixture(), "host_time": view_of()["host_time"]}
        section = time_section(frame)
        self.assertFalse(section["hidden"])
        lead = section["children"][1]
        self.assertEqual((lead["tag"], lead["cls"]), ("p", "time-lead"))
        self.assertEqual(lead["text"], "Most waiting today: checking, 6 h across 2 sprints")

        buckets = {cells(r)[0]: cells(r)[1:] for r in find(section, "li", "time-bucket")}
        self.assertEqual(buckets, {"building": ["5 h", "7 h"], "checking": ["6 h", "10 h"],
                                   "waiting on you": ["1 h", "1 h"]})
        self.assertEqual([c["text"] for c in find(section, "div", "time-head")[0]["children"]],
                         ["", "Today", "7 days"])

        sprints = {r["attrs"]["data-sprint"]: r["text"] for r in find(section, "li", "time-sprint")}
        self.assertEqual(sprints, {
            IDS["a"]: "Ship the importerToday: building 2 h · checking 4 h7 days: building 2 h · checking 4 h",
            IDS["b"]: "Ship the importerToday: building 3 h · checking 2 h · waiting on you 1 h"
                      "7 days: building 5 h · checking 6 h · waiting on you 1 h"})
        self.assertEqual([r["attrs"]["data-sprint"] for r in find(section, "li", "time-sprint")],
                         [IDS["b"], IDS["a"]], "most waiting over 7 days first")

    def test_a_null_host_time_shows_a_sentence_and_no_rows(self):
        for frame in ({**spend_view_fixture(), "host_time": None}, spend_view_fixture()):
            section = time_section(frame)
            self.assertEqual(find(section, "li", "time-bucket"), [])
            self.assertEqual(find(section, "li", "time-sprint"), [])
            self.assertEqual(find(section, "p", "time-lead")[0]["text"],
                             "Time shows once the console has read the engine's runs.")


if __name__ == "__main__":
    unittest.main()
