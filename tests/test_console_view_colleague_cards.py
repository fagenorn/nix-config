"""A sprint card of a colleague's sprint is the colleague's for three days: open, after the owner's, uncounted (#2402)."""
import dataclasses
import unittest

from agent_tools.console import inbox
from agent_tools.console.view import derive_view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_view import RELEASE_ITEM, T0_MS, briefed, iso, open_item, sprint, state

TIER = "fast"

DAY = 86_400_000
LOGIN = "c1@example.com"
THEIRS = "b" * 16
WAITS_ON = "Waits on " + LOGIN + "; you may answer too"


def colleague_brief(sent_ms):
    return dataclasses.replace(briefed(sprint(THEIRS), at=iso(sent_ms)), started_by=LOGIN)


def shown(sent_ms, now_ms, records=None, **extra):
    return derive_view([state("p00", 1)], records, sprints={THEIRS: colleague_brief(sent_ms)}, now_ms=now_ms, **extra)


class ColleagueCardTest(unittest.TestCase):
    now = T0_MS + 10 * DAY

    def test_a_colleague_card_stays_open_after_the_owners_uncounted_until_three_days_pass(self):
        owners = {("p00", "k1"): open_item("p00", "k1", 7)}
        view = shown(self.now - DAY, self.now, owners)
        self.assertEqual([i["key"] for i in view["inbox"]["open"]], ["k1", "brief/" + THEIRS])
        brief = view["inbox"]["open"][1]
        self.assertEqual((brief["to"], brief["waits_on"]), (LOGIN, WAITS_ON))
        self.assertTrue(brief["to_owner_at"])
        self.assertNotIn("why", [p["part"] for p in brief["card_parts"]])
        self.assertEqual(view["statement"]["inbox_items"], 1)
        self.assertEqual(view["statement"]["headline"], "1 card needs you")

        alone = shown(self.now - DAY, self.now)["statement"]
        self.assertEqual((alone["inbox_items"], alone["headline"], alone["sentence"]),
                         (0, inbox.DONE_HEADLINE, "1 card waits on " + LOGIN))

        late = shown(self.now - 3 * DAY, self.now)
        counted = late["inbox"]["open"][0]
        self.assertEqual((late["statement"]["inbox_items"], counted["to"], counted["to_owner_at"]), (1, None, None))
        self.assertNotIn("waits_on", counted)
        self.assertIn("why", [p["part"] for p in counted["card_parts"]])

        release = shown(self.now - DAY, self.now, release_items=[RELEASE_ITEM])
        self.assertEqual([i["reason"] for i in release["inbox"]["open"]], ["release", "brief"])
        self.assertEqual(release["statement"]["inbox_items"], 1)


if __name__ == "__main__":
    unittest.main()
