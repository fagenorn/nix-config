"""Home orders every decision the owner holds: blocked work first, then a stated deadline, then age; a card addressed to a
colleague is not counted (issue 2801, ADR-console-118, ADR-console-127)."""

import dataclasses
import unittest

from agent_tools.console import home, prompt_card
from agent_tools.console.view import ReadState, derive_view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_view import (
    A, ADOPTION_ITEM, MIN, NAME, R, RELEASE_ITEM, SessionMovement, briefed, idle_session, iso, moving, open_item,
    permission_item, reported, session, sprint, started, state, with_manager)
from .test_console_view_held_checks import by_key, check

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
        decisions = shown["home"]["decisions"]
        self.assertEqual(decisions["order"], ["k1", permission["key"], RELEASE_ITEM["key"], ADOPTION_ITEM["key"]])
        self.assertEqual((decisions["waiting"], decisions["count"]), ([], 4))  # the one sprint that waits has the question k1

        # One item of every kind, in an inbox order that is none of the three: blocked (a run that reads `needs you` for its
        # card), urgent (a permission prompt), then oldest first; the colleague's is left out.
        now = NOW
        items = [{"type": "inbox_item", "reason": kind, "key": f"{kind}/1", "project_id": "p00", "to": None,
                  "waiting_since": iso(now - (index * 7 % len(KINDS) + 1) * MIN)} for index, kind in enumerate(KINDS)]
        items[1] = {**items[1], "issue": 9}  # the look card, the one a run needs the owner's look for
        blocking = {"type": "project", "project_id": "p00", "sprints": [], "engine_runs": [{"issue": 9, "who": "you"}]}
        elsewhere = {"type": "inbox_item", "reason": "brief", "key": "brief/x", "project_id": "p00", "to": LOGIN,
                     "waiting_since": iso(now - 9 * DAY), "to_owner_at": iso(now + DAY)}
        got = home.decision_order([elsewhere, *items], [blocking])
        age = sorted((i for i in items if i["reason"] not in ("look", "permission", "held_checks")), key=lambda i: i["waiting_since"])
        self.assertEqual(got["order"], ["look/1", "permission/1", *(i["key"] for i in age)])
        self.assertEqual(got["count"], len(KINDS) - 1)  # a daily card of held checks is no decision on Home
        self.assertNotIn("held_checks/1", got["order"])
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


class GuestDecisionsTest(unittest.TestCase):
    def test_a_guests_decisions_are_his_own_cards_and_the_owners_of_his_projects_and_no_other_colleagues(self):
        """Issue 2894: the owner's own cards of the projects the guest is given are in his For you with the sprints they ask, beside the cards
        addressed to him; another colleague's card is not, and a sprint on the owner's turn with no card is no wait of his."""
        def owner_sprint(sid, issue, to=None):
            return {"sprint_id": sid, "turn": "owner", "turn_text": "waits", "turn_to": to, "issues": [{"issue": issue}]}

        def card(key, minutes, to, sprint):
            return {"type": "inbox_item", "reason": "question", "key": key, "project_id": "p00", "to": to, "sprint_id": sprint,
                    "waiting_since": iso(NOW - minutes * MIN)}

        entry = {"type": "project", "project_id": "p00", "engine_runs": [],
                 "sprints": [owner_sprint("by-owner", 4), owner_sprint("by-guest", 5, LOGIN), owner_sprint("by-other", 6, THEIRS),
                             owner_sprint("silent", 7)]}
        items = [card("k-guest", 1, LOGIN, "by-guest"), card("k-owner", 5, None, "by-owner"), card("k-other", 9, THEIRS, "by-other")]
        got = home.decision_order(items, [entry], NOW, LOGIN)
        self.assertEqual(got["order"], ["k-owner", "k-guest"])
        self.assertEqual(got["asked"], {"by-owner": "k-owner", "by-guest": "k-guest"})
        self.assertEqual((got["count"], got["projects"], got["waiting"]), (2, {"p00": 2}, []))
        owner = home.decision_order(items, [entry], NOW)  # the owner's own are unchanged: his cards alone
        self.assertEqual((owner["order"], owner["waiting"]), (["k-owner"], [{"project_id": "p00", "sprint_id": "silent"}]))


class HeldChecksOffHomeTest(unittest.TestCase):
    """No daily card of held checks is a decision on Home (issue 2845): not featured, not queued, not counted; the card still asks."""

    def test_one_question_and_two_daily_cards_of_held_checks_count_one_feature_the_question_and_queue_nothing(self):
        first = reported(with_manager(started(A)), R, issues=((7, "building"), (8, "building")))
        second = dataclasses.replace(reported(with_manager(started(THEIRS)), R, issues=((9, "building"),)), project_id="p01")
        records = {**by_key(check("p00", "p00/k8", 8, iso(NOW - MIN)), check("p01", "p01/k9", 9, iso(NOW - MIN))),
                   **{("p00", "k1"): open_item("p00", "k1", 7)}}
        shown = derive_view([state("p00", 1, work=1), state("p01", 2, work=1)], records, sprints={A: first, THEIRS: second},
                            now_ms=NOW, managers=True, health={"p00": READ, "p01": READ},
                            sessions=[session("s1", "idle", name=NAME), session("s2", "idle", name=NAME)])
        cards = [item for item in shown["inbox"]["open"] if item["reason"] == "held_checks"]
        self.assertEqual(sorted(card["project_id"] for card in cards), ["p00", "p01"])  # the desk's list keeps both cards
        sprints = [s for e in shown["entries"] for p in e.get("projects", (e,)) for s in p["sprints"]]
        self.assertEqual({s["turn"] for s in sprints}, {"owner"})  # both sprints read the owner's turn
        decisions = shown["home"]["decisions"]
        self.assertEqual((decisions["order"], decisions["count"], decisions["waiting"], decisions["projects"]),
                         (["k1"], 1, [], {"p00": 1}))  # the p01 sprint is asked by its card, so it is no wait either

    def test_a_held_check_on_an_issue_only_the_reports_inbox_names_is_a_question_asked_of_its_sprint_so_no_wait_is_queued(self):
        # Issue 12 is in the sprint's `inbox`, not in its displayed `issues`; the wait count reads it as the sprint's (`sprint_issue_numbers`).
        sprint = reported(with_manager(started(A)), R, issues=((7, "building"),), inbox=(12,))
        records = by_key(check("p00", "p00/k12", 12, iso(NOW - MIN), blocking=[7]))  # held check on 12 blocks the building 7
        shown = derive_view([state("p00", 1, work=1)], records, sprints={A: sprint}, now_ms=NOW, managers=True,
                            health={"p00": READ}, sessions=[session("s1", "idle", name=NAME)])
        self.assertEqual([item["reason"] for item in shown["inbox"]["open"]], ["held_checks"])
        entry = next(s for e in shown["entries"] for p in e.get("projects", (e,)) for s in p["sprints"])
        self.assertEqual(entry["turn"], "owner")  # the check on 12 blocks the open issue 7, so it counts as a wait on the owner
        self.assertEqual([issue["issue"] for issue in entry["issues"]], [7])
        decisions = shown["home"]["decisions"]
        self.assertEqual((decisions["order"], decisions["count"], decisions["waiting"], decisions["projects"]), ([], 0, [], {}))


class FailedCheckOffHomeTest(unittest.TestCase):
    """A failed check is no decision on Home either (issue 2892), though it still asks its sprint and the desk keeps its card."""

    def test_one_question_and_one_failed_check_count_one_decision_and_order_only_the_question(self):
        sprint_ = reported(with_manager(started(A)), R, issues=((7, "building"), (8, "building")))
        failed = check("p00", "p00/k8", 8, iso(NOW - MIN), kind="failed-check", reason="verify-failure",
                       answers=["fix", "rerun", "accept"])
        records = {**by_key(failed), ("p00", "k1"): open_item("p00", "k1", 7)}
        shown = derive_view([state("p00", 1, work=1)], records, sprints={A: sprint_}, now_ms=NOW, managers=True,
                            health={"p00": READ}, sessions=[session("s1", "idle", name=NAME)])
        decisions = shown["home"]["decisions"]
        self.assertEqual((decisions["order"], decisions["count"], decisions["projects"], decisions["waiting"]),
                         (["k1"], 1, {"p00": 1}, []))

    def test_the_failed_check_stays_in_the_owners_open_list_with_its_three_answers(self):
        sprint_ = reported(with_manager(started(A)), R, issues=((7, "building"), (8, "building")))
        failed = check("p00", "p00/k8", 8, iso(NOW - MIN), kind="failed-check", reason="verify-failure",
                       answers=["fix", "rerun", "accept"])
        records = {**by_key(failed), ("p00", "k1"): open_item("p00", "k1", 7)}
        shown = derive_view([state("p00", 1, work=1)], records, sprints={A: sprint_}, now_ms=NOW, managers=True,
                            health={"p00": READ}, sessions=[session("s1", "idle", name=NAME)])
        cards = {item["key"]: item for item in shown["inbox"]["open"]}
        self.assertIn("k1", cards)
        card = cards["p00/k8"]
        self.assertEqual((card["kind"], card["reason"], card["answers"]), ("failed-check", "verify-failure", ["fix", "rerun", "accept"]))

    def test_a_failed_check_line_under_its_sprint_is_published_as_no_owner_decision(self):
        # Both checks sit on issues the sprint holds (not open) and block none of its open issue 7, so each is a "Your check" line.
        sprint_ = reported(with_manager(started(A)), R, issues=((7, "building"),), inbox=(12, 13))
        failed = check("p00", "p00/k12", 12, iso(NOW - 2 * MIN), blocking=[], kind="failed-check", reason="verify-failure",
                       answers=["fix", "rerun", "accept"])
        manual = check("p00", "p00/k13", 13, iso(NOW - MIN), blocking=[])
        shown = derive_view([state("p00", 1, work=1)], by_key(failed, manual), sprints={A: sprint_}, now_ms=NOW, managers=True,
                            health={"p00": READ}, sessions=[session("s1", "idle", name=NAME)])
        (entry,) = [s for e in shown["entries"] for p in e.get("projects", (e,)) for s in p["sprints"]]
        lines = {line["key"]: line for line in entry["checks"]}
        self.assertEqual(sorted(lines), ["p00/k12", "p00/k13"])
        self.assertIs(lines["p00/k12"]["decision"], False)
        self.assertNotIn("decision", lines["p00/k13"])


class OneSetTest(unittest.TestCase):
    """The inbox total counts questions and a project's row counts its sprints, so the two differ by design (issues 2801 and 2837, ADR-console-144)."""

    def test_a_wait_with_no_card_is_a_waiting_for_you_sprint_in_its_row_and_in_neither_the_total_and_an_answer_changes_only_the_total(self):
        # Sprint A (p00) has a manager that cannot hear the console: its turn reads the owner's and no card is for it.
        # Sprint B (p01) holds the one card, on its issue 9. The frame is ten minutes after the reports: a sprint quiet past fifteen reads may be stuck on its line, not waiting for you (issue 2845).
        deaf, asking = reported(with_manager(started(A)), R), reported(with_manager(started(THEIRS)), R, issues=((9, "building"),))
        held = moving(sessions=(SessionMovement("s1", A, None, None, None, R + MIN, True),))

        def shown(records):
            return derive_view(
                [state("p00", 1, work=1), state("p01", 2, work=1)], records,
                sprints={A: deaf, THEIRS: dataclasses.replace(asking, project_id="p01")}, now_ms=R + 10 * MIN, managers=True,
                sessions=[session("s1", "idle", name=NAME), session("s2", "idle", name=NAME)], movement=held,
                health={"p00": READ, "p01": READ})

        def rows(frame):
            return {p["project_id"]: p["counts"].get("waiting_for_you") for p in frame["home"]["projects"]["active"]}

        before = shown({("p01", "k1"): open_item("p01", "k1", 9)})
        self.assertEqual(before["home"]["decisions"]["count"], 1)  # the one card; the wait counts in no total
        self.assertEqual(before["home"]["decisions"]["order"], ["k1"])
        self.assertEqual(before["home"]["decisions"]["waiting"], [{"project_id": "p00", "sprint_id": A}])  # still listed
        self.assertEqual(rows(before), {"p00": 1, "p01": 1})  # each sprint on the owner's turn is one, card or no card
        after = shown({})  # the card is answered: the next frame has none
        self.assertEqual(after["home"]["decisions"]["count"], 0)
        self.assertEqual(after["home"]["decisions"]["order"], [])
        self.assertEqual(after["home"]["decisions"]["waiting"], [{"project_id": "p00", "sprint_id": A}])
        self.assertEqual(rows(after)["p00"], 1)  # the sprint with no card is still on the owner's turn


    def test_each_owner_sprint_with_a_card_names_its_first_ordered_card_and_a_wait_names_none(self):
        """The project view links a sprint to the card Home shows for it (issue 2844): the first of `order` that is for the sprint.
        A held check is no decision on Home (ADR-console-146), so it is never the card a sprint names, though it still asks its sprint."""
        def owner_sprint(sid, issue):
            return {"sprint_id": sid, "turn": "owner", "turn_text": "waits", "turn_to": None, "issues": [{"issue": issue}]}

        def card(key, minutes, **members):
            return {"type": "inbox_item", "reason": "question", "key": key, "project_id": "p00", "to": None,
                    "waiting_since": iso(NOW - minutes * MIN), **members}

        entry = {"type": "project", "project_id": "p00", "engine_runs": [],
                 "sprints": [owner_sprint("busy", 4), owner_sprint("silent", 7), owner_sprint("checked", 9)]}
        # "later" is matched by the sprint's issue 4, "earlier" by its sprint_id; the older one is the earlier of `order`.
        held = {**card("p00/k9", 3, sprint_id="checked"), "reason": "held_checks"}
        items = [card("later", 1, issue=4), card("earlier", 9, sprint_id="busy"), held]
        got = home.decision_order(items, [entry])
        self.assertEqual(got["asked"], {"busy": "earlier"})
        self.assertEqual(got["order"], ["earlier", "later"])
        self.assertEqual(got["waiting"], [{"project_id": "p00", "sprint_id": "silent"}])
        self.assertEqual((got["count"], got["projects"]), (2, {"p00": 2}))


class ReviewedFixtureTest(unittest.TestCase):
    def test_the_reviewed_workloads_three_checks_are_two_cards_of_two_projects_as_the_console_groups_them(self):
        """The console draws one daily card for each project's checks (`held_checks.daily_cards`) and never a single check as a
        card of its own, so the reviewed workload holds a card of two checks and a card of one, and neither is a decision on Home (issue 2845)."""
        from .console_home_fixtures import FIXTURES  # imported here: a tree with no Home fails the test that draws it
        view = FIXTURES["home-reviewed"]()
        cards = [item for item in view["inbox"]["open"] if item["reason"] == "held_checks"]
        self.assertEqual(sorted(card["project_id"] for card in cards), ["p00", "p01"])
        self.assertEqual([len(card["checks"]) for card in sorted(cards, key=lambda c: c["project_id"])], [2, 1])
        self.assertEqual(view["home"]["decisions"]["count"], 2)
        for name, make in FIXTURES.items():
            with self.subTest(name):
                self.assertEqual([item["key"] for item in make()["inbox"]["open"] if item["reason"] == "verify-ask"], [])


if __name__ == "__main__":
    unittest.main()
