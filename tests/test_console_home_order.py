"""Home orders every decision the owner holds: blocked work first, then a stated deadline, then age; a card addressed to a
colleague is not counted (issue 2801, ADR-console-118, ADR-console-127)."""

import dataclasses
import unittest

from agent_tools.console import home, prompt_card
from agent_tools.console.view import ReadState, derive_view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_view import (
    A, ADOPTION_ITEM, MIN, R, RELEASE_ITEM, briefed, idle_session, iso, open_item, permission_item, reported, sprint,
    started, state, with_manager)

TIER = "fast"

DAY = 86_400_000
NOW = R + 20 * MIN
LOGIN = "c1@example.com"
THEIRS = "b" * 16
READ = ReadState(True, "2026-11-12T10:19:00.000000+00:00")
# Every kind of card the open inbox holds (`reason`), as many as the view draws one for.
KINDS = ("question", "look", "permission", "held_checks", "action", "activation", "start", "manager", "progress",
         "account_out", "unwakeable", "held", "adoption", "release", "brief", "register", "trust")


def asking(key, since_ms, **members):
    return {**open_item("p00", key, 4), "waiting_since": iso(since_ms), **members}


class DecisionOrderTest(unittest.TestCase):
    def test_every_kind_present_is_ordered_blocked_then_urgent_then_oldest_and_only_the_readers_are_counted(self):
        # The published order, from the view: the question on issue 4 is the only one that blocks (its sprint's turn is the
        # owner's), the permission prompt is the only one with a deadline (its hold runs out), and the adoption and the
        # release follow oldest first, whatever their place in inbox.open; the colleague's brief is not counted.
        theirs = dataclasses.replace(briefed(sprint(THEIRS), at=iso(NOW - DAY)), started_by=LOGIN)
        mine = reported(with_manager(started(A)), R)
        permission = {**permission_item("c" * 16), "waiting_since": iso(NOW - MIN)}
        shown = derive_view(
            [state("p00", 1)], {("p00", "k1"): open_item("p00", "k1", 4)}, sprints={A: mine, THEIRS: theirs}, now_ms=NOW,
            sessions=[idle_session], health={"p00": READ}, prompt_items=[permission],
            adoption_items=[{**ADOPTION_ITEM, "waiting_since": iso(NOW - 2 * DAY)}],
            release_items=[{**RELEASE_ITEM, "waiting_since": iso(NOW - 3 * DAY)}])
        keys = [i["key"] for i in shown["inbox"]["open"]]
        self.assertEqual(keys[-1], "brief/" + THEIRS)
        self.assertNotEqual(keys[0], "k1")  # inbox.open puts the question after the others
        self.assertEqual(shown["home"]["decisions"], {
            "order": ["k1", permission["key"], RELEASE_ITEM["key"], ADOPTION_ITEM["key"]], "count": 4})

        # One item of every kind, in an inbox order that is none of the three: blocked (a run that reads `needs you` for its
        # card), urgent (a permission prompt), then oldest first; the colleague's is left out.
        now = NOW
        items = [{"type": "inbox_item", "reason": kind, "key": f"{kind}/1", "project_id": "p00", "to": None,
                  "waiting_since": iso(now - (index * 7 % len(KINDS) + 1) * MIN)} for index, kind in enumerate(KINDS)]
        items[3] = {**items[3], "issue": 9}  # the held checks' card, the one a run needs the owner's look for
        blocking = {"type": "project", "project_id": "p00", "sprints": [], "engine_runs": [{"issue": 9, "who": "you"}]}
        elsewhere = {"type": "inbox_item", "reason": "brief", "key": "brief/x", "project_id": "p00", "to": LOGIN,
                     "waiting_since": iso(now - 9 * DAY), "to_owner_at": iso(now + DAY)}
        got = home.decision_order([elsewhere, *items], [blocking])
        age = sorted((i for i in items if i["reason"] not in ("held_checks", "permission")), key=lambda i: i["waiting_since"])
        self.assertEqual(got["order"], ["held_checks/1", "permission/1", *(i["key"] for i in age)])
        self.assertEqual(got["count"], len(KINDS))
        self.assertNotIn("brief/x", got["order"])
        self.assertEqual(prompt_card.HOLD_SECONDS, 600)  # the deadline the permission prompt states

    def test_a_look_card_whose_issue_a_run_needs_the_owner_for_is_blocked_work_though_its_sprint_is_paused(self):
        """Production names a look card's issue in `look.issue`, not on the item: it blocks work as a card with an `issue` does."""
        older = {"type": "inbox_item", "reason": "question", "key": "older", "project_id": "p00", "to": None,
                 "waiting_since": iso(NOW - 9 * DAY)}
        look = {"type": "inbox_item", "reason": "look", "key": "look/1", "project_id": "p00", "to": None,
                "waiting_since": iso(NOW - MIN), "look": {"issue": 9, "pr": 12, "head": "a" * 40, "repo": "owner/p00"}}
        running = {"type": "project", "project_id": "p00", "sprints": [], "engine_runs": [{"issue": 9, "who": "you"}]}
        self.assertEqual(home.decision_order([older, look], [running])["order"], ["look/1", "older"])


class ReviewedFixtureTest(unittest.TestCase):
    def test_the_reviewed_workloads_two_checks_are_two_cards_of_two_projects_as_the_console_groups_them(self):
        """The console draws one daily card for each project's checks (`held_checks.daily_cards`) and never a single check as a
        card of its own, so the reviewed workload's four decisions hold a check card in each of two projects."""
        from .console_home_fixtures import FIXTURES  # imported here: a tree with no Home fails the test that draws it
        view = FIXTURES["home-reviewed"]()
        cards = [item for item in view["inbox"]["open"] if item["reason"] == "held_checks"]
        self.assertEqual(sorted(card["project_id"] for card in cards), ["p00", "p01"])
        self.assertEqual([len(card["checks"]) for card in cards], [1, 1])
        self.assertEqual(view["home"]["decisions"]["count"], 4)
        for name, make in FIXTURES.items():
            with self.subTest(name):
                self.assertEqual([item["key"] for item in make()["inbox"]["open"] if item["reason"] == "verify-ask"], [])


if __name__ == "__main__":
    unittest.main()
