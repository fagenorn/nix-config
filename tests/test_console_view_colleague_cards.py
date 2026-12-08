"""A sprint card of a colleague's sprint is the colleague's for three days: open, after the owner's, uncounted (#2402)."""
import dataclasses
import unittest

from agent_tools.console import inbox, view
from agent_tools.console.movement import SessionMovement
from agent_tools.console.view import derive_view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_view import (
    A, MIN, NAME, R, RELEASE_ITEM, T0_MS, briefed, iso, moving, open_item, permission_item, reported, session, sprint,
    started, state, with_manager)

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

    def test_a_colleagues_permission_card_does_not_hide_a_manager_that_cannot_hear_the_console(self):
        now = R + 2 * MIN
        held = moving(sessions=(SessionMovement("s1", A, None, None, None, R + MIN, True),))
        deaf = dataclasses.replace(reported(with_manager(started(A)), R), started_by=LOGIN)
        card = {**permission_item(), "waiting_since": iso(now - DAY // 2)}
        got = derive_view([state("p00", 1)], sprints={A: deaf}, now_ms=now, managers=True,
                          sessions=[session("s1", "idle", name=NAME)], movement=held, prompt_items=[card])
        self.assertEqual([i["to"] for i in got["inbox"]["open"]], [LOGIN])
        self.assertEqual((got["statement"]["inbox_items"], got["statement"]["headline"]), (0, view.DEAF_HEADLINE))
        self.assertEqual(got["statement"]["sentence"], "Bring Ship the importer's manager back, or drop it.")

    def test_the_count_line_counts_the_sprints_that_wait_on_the_owner_and_a_colleagues_as_waiting_not_on_you(self):
        mine = briefed(sprint(A), at=iso(self.now - DAY))
        both = derive_view([state("p00", 1)], sprints={THEIRS: colleague_brief(self.now - DAY), A: mine}, now_ms=self.now)
        self.assertEqual(both["turns"]["text"], "1 waits on you, 1 waiting, not on you")
        alone = shown(self.now - DAY, self.now)
        self.assertEqual(alone["turns"]["text"], "1 waiting, not on you")
        theirs = shown(self.now - DAY, self.now, owner_view=False)
        self.assertEqual(theirs["turns"]["text"], "1 waits on you")


if __name__ == "__main__":
    unittest.main()
