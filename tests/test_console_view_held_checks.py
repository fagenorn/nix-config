"""The view places the checks that need a person on one daily card per project and names the right person (#2276).

The fixtures are those of `test_console_view`.
"""
import dataclasses
import unittest

from agent_tools.console import guest, held_checks, home, sprint_time, view
from agent_tools.console.view import InboxRecord, ReadState

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_view import (
    A, MIN, R, T0, T0_MS, check_item, derive_view, entry, iso, line, reported, started, state)
from . import test_console_view_held_sprint as held_sprint
from . import test_console_view_lanes as lanes

TIER = "fast"

DAY = 86_400_000
ONE = "c1@example.com"
TWO = "c2@example.com"
THREE = "c3@example.com"
B = "b" * 16
HELD_TEXT = "With c1@example.com until 2026-11-15; it comes to you if it is still open then."


def check(pid, key, issue, ready, kind="manual-check", answers=None, **extra):
    """An open, ready person check as the view folds it, each with its own version and evidence."""
    base = check_item(pid, key, issue, []).item
    item = {**base, "kind": kind, "version": f"v-{key}", **({} if answers is None else {"answers": answers}),
            **extra}
    return InboxRecord(item, ready, ready, None, ready)


def by_key(*records):
    return {(r.item["project_id"], r.item["key"]): r for r in records}


def sprint_by(sprint_id, login, *issues):
    return dataclasses.replace(
        reported(started(sprint_id), R, issues=tuple((i, "landed") for i in issues) + ((99, "building"),)),
        started_by=login)


def cards(shown, part="open"):
    return [i for i in shown["inbox"][part] if i.get("reason") == held_checks.REASON]


def members(card):
    return [(m["issue"], m["to"]) for m in card["checks"]]


class HeldChecksViewTest(unittest.TestCase):
    now = R + MIN

    def test_one_card_per_project_holds_every_check_with_its_evidence(self):
        first = check("p00", "p00/ac1", 7, T0, check_id="AC1", reading="41 rows", detail="the hourly rows",
                      held_check=[{"part": "why", "text": "Only a person can read it."}],
                      pictures=[{"id": "pic-1", "line": "a.png", "pair": None}])
        second = check("p00", "p00/ac2", 8, T0, check_id="AC2", reading="40 rows", detail="the daily rows",
                       held_check=[{"part": "why", "text": "Only a person can read it."}],
                       pictures=[{"id": "pic-2", "line": "b.png", "pair": None}])
        review = check("p01", "p01/review", 3, T0, kind="owner-review", answers=["passed", "note"])
        approval = check("p00", "p00/approval", 9, T0, kind="approval", answers=["approve", "note"])
        records = by_key(first, second, review, approval)
        shown = derive_view([state("p00", 1), state("p01", 2)], records, sprints={}, now_ms=self.now)
        opened = shown["inbox"]["open"]
        self.assertEqual(shown["statement"]["inbox_items"], 3)
        self.assertEqual([i["key"] for i in opened if i["reason"] == "held_checks"],
                         ["held-checks/p00/2026-11-12", "held-checks/p01/2026-11-12"])
        card = opened[0]
        self.assertEqual(card["headline"], "2 checks need a person")
        self.assertEqual(card["answers"], [])
        self.assertEqual(card["accept_all"], {
            "members": held_checks.membership([("p00/ac1", "v-p00/ac1"), ("p00/ac2", "v-p00/ac2")]), "count": 2})
        self.assertEqual(card["checks"], [
            {**view._inbox_entry(first, {}), "to": None, "to_owner_at": None},
            {**view._inbox_entry(second, {}), "to": None, "to_owner_at": None}])
        self.assertEqual([(c["reading"], c["detail"], c["version"], c["pictures"][0]["id"])
                          for c in card["checks"]],
                         [("41 rows", "the hourly rows", "v-p00/ac1", "pic-1"),
                          ("40 rows", "the daily rows", "v-p00/ac2", "pic-2")])
        self.assertEqual([i["key"] for i in opened if i["reason"] == "verify-ask"], ["p00/approval"])
        top = {i["key"] for i in opened}
        self.assertFalse(top & {"p00/ac1", "p00/ac2", "p01/review"})

    def test_answered_and_not_ready_checks_stay_as_before(self):
        answered = check("p00", "p00/done", 7, T0, answered=True)
        blocked = check("p00", "p00/blocked", 8, T0, blocked_by=[40])
        shown = derive_view([state("p00", 1)], by_key(answered, blocked), sprints={}, now_ms=self.now)
        self.assertEqual([i["key"] for i in shown["inbox"]["answered"]], ["p00/done"])
        self.assertEqual([i["key"] for i in shown["inbox"]["coming_up"]], ["p00/blocked"])
        self.assertIn("not_ready", shown["inbox"]["coming_up"][0])
        self.assertEqual(cards(shown) + cards(shown, "coming_up") + cards(shown, "answered"), [])
        self.assertEqual(shown["statement"]["inbox_items"], 0)

    def staggered(self, now, owner_view=True):
        records = by_key(check("p00", "p00/k7", 7, T0), check("p00", "p00/k8", 8, T0),
                         check("p00", "p00/k9", 9, iso(T0_MS - 4 * DAY)))
        sprints = {A: sprint_by(A, ONE, 7, 9), B: sprint_by(B, TWO, 8)}
        return derive_view([state("p00", 1)], records, sprints=sprints, now_ms=now, owner_view=owner_view)

    def test_two_starters_and_a_staggered_handoff_show_one_card(self):
        owner = self.staggered(self.now)
        (card,) = cards(owner)
        self.assertEqual(members(card), [(9, None), (7, ONE), (8, TWO)])
        self.assertEqual(card["accept_all"]["count"], 1)
        self.assertEqual(owner["statement"]["inbox_items"], 1)
        keys = frozenset({("p00", "p00/k7"), ("p00", "p00/k9")})
        marked = guest.mark_steer(self.staggered(self.now, owner_view=False), ONE, frozenset({A}), keys)
        (mine,) = cards(marked)
        self.assertEqual(len(cards(marked)), 1)
        self.assertEqual((mine["waits_on_you"], mine["waits_on_owner"]), (True, True))
        self.assertEqual(mine["accept_all"]["count"], 1)
        self.assertEqual([m["steer"] for m in mine["checks"]], [True, True, False])
        self.assertEqual(mine["accept_all"]["members"], held_checks.membership([("p00/k7", "v-p00/k7")]))

    def handed(self, now, sprint_id=A):
        records = by_key(check("p00", "p00/k7", 7, T0))
        sprint = dataclasses.replace(sprint_by(sprint_id, ONE, 7), stated_seq=5)
        return dict(states=[state("p00", 1)], records=records, sprints={sprint_id: sprint}, now_ms=now)

    def test_a_colleagues_check_is_theirs_for_three_days_then_the_owners(self):
        inputs = self.handed(T0_MS + 3 * DAY - 1)
        before = derive_view(**inputs)
        self.assertEqual(before["statement"]["inbox_items"], 0)
        self.assertEqual(cards(before), [])
        (card,) = cards(before, "coming_up")
        self.assertEqual(card["not_ready"], {"text": HELD_TEXT, "issues": [], "elsewhere": []})
        self.assertIsNone(card["accept_all"])
        shown = entry(before)
        self.assertEqual((shown["waiting"], shown["checks"]), (0, []))
        self.assertNotEqual(shown["turn"], "owner")
        after = derive_view(**{**inputs, "now_ms": T0_MS + 3 * DAY})
        (card,) = cards(after)
        self.assertEqual(members(card), [(7, None)])
        self.assertEqual(after["statement"]["inbox_items"], 1)
        self.assertEqual(cards(after, "coming_up"), [])
        shown = entry(after)
        self.assertEqual([c["key"] for c in shown["checks"]], ["p00/k7"])
        self.assertEqual(shown["waiting"], 0)

    def test_a_colleagues_check_on_an_open_issue_is_the_owners_turn_only_from_the_handoff(self):
        records = by_key(check("p00", "p00/k8", 8, T0))
        sprint = dataclasses.replace(
            reported(started(A), R, issues=((8, "building"),)), started_by=ONE)
        inputs = dict(states=[state("p00", 1)], records=records, sprints={A: sprint})
        before = entry(derive_view(**inputs, now_ms=T0_MS + 3 * DAY - 1))
        self.assertEqual(before["waiting"], 0)
        self.assertNotEqual(before["ball"], "owner")
        self.assertNotEqual(before["turn"], "owner")
        after = entry(derive_view(**inputs, now_ms=T0_MS + 3 * DAY))
        self.assertEqual((after["waiting"], after["ball"], after["turn"]), (1, "owner", "owner"))

    def test_a_quiet_sprint_with_a_colleagues_check_raises_no_held_sprint_card_before_or_at_the_handoff(self):
        held = dataclasses.replace(held_sprint.HeldSprintViewTest.held, started_by=ONE)
        record = dataclasses.replace(check_item("p00", "k1", 13, []), ready_since=iso(R))
        record = InboxRecord({**record.item, "version": "v1"}, record.waiting_since, record.updated_at, None,
                             record.ready_since)
        before, at = R + 3 * DAY - 1, R + 3 * DAY
        for now in (before, at):
            with self.subTest(now=now):
                shown = line(held, now, {("p00", "k1"): record})
                self.assertEqual(held_sprint.HeldSprintViewTest.cards(shown), [])
                self.assertIsNone(entry(shown)["held_since"])
        early = line(held, before, {("p00", "k1"): record})
        self.assertEqual(entry(early)["checks"], [])
        self.assertEqual(len(cards(early, "coming_up")), 1)
        self.assertEqual(cards(early), [])
        late = line(held, at, {("p00", "k1"): record})
        self.assertEqual([c["key"] for c in entry(late)["checks"]], ["k1"])
        self.assertEqual(len(cards(late)), 1)
        for now in (before, at):
            with self.subTest(control=now):
                self.assertEqual(len(held_sprint.HeldSprintViewTest.cards(line(held, now))), 1)

    def test_a_quiet_sprint_whose_only_check_is_a_colleagues_on_a_building_issue_has_asked_someone(self):
        held = dataclasses.replace(held_sprint.HeldSprintViewTest.held, started_by=ONE)
        on_building = check("p00", "k1", 12, iso(R))  # issue 12 is still landing: the check blocks it
        for now in (R + 61 * MIN, R + 3 * DAY - 1):
            with self.subTest(now=now):
                shown = line(held, now, {("p00", "k1"): on_building})
                self.assertEqual(held_sprint.HeldSprintViewTest.cards(shown), [])
                self.assertIsNone(entry(shown)["held_since"])
                self.assertEqual((entry(shown)["waiting"], entry(shown)["checks"]), (0, []))
        control = line(held, R + 61 * MIN)
        self.assertEqual(len(held_sprint.HeldSprintViewTest.cards(control)), 1)

    def test_a_colleagues_sole_check_with_no_ready_time_is_a_card_with_the_colleague_and_no_date(self):
        for label, ready in (("missing", None), ("unparseable", "not a time")):
            with self.subTest(label):
                record = dataclasses.replace(check("p00", "p00/k7", 7, T0), ready_since=ready)
                shown = derive_view([state("p00", 1)], by_key(record), sprints={A: sprint_by(A, ONE, 7)},
                                    now_ms=self.now)
                (card,) = cards(shown, "coming_up")
                self.assertEqual(card["not_ready"], {"text": f"With {ONE}.", "issues": [], "elsewhere": []})
                self.assertEqual(members(card), [(7, ONE)])
                self.assertEqual(cards(shown), [])

    def test_a_check_that_comes_to_the_owner_adds_only_the_time_since_the_handoff_to_the_lane(self):
        sprints = {**lanes.SPRINTS, lanes.IDS["a"]: dataclasses.replace(lanes.SPRINTS[lanes.IDS["a"]], started_by=ONE)}
        ready, handoff_hours = lanes.shown(73), 1  # three days after it was ready, one hour ago
        base = check("p00", "k1", 10, ready)
        waiting = dataclasses.replace(base, waiting_since=lanes.shown(96))

        def owner_stretches(records):
            view = derive_view([state("p00", 1)], records, sprints=sprints, now_ms=lanes.NOW,
                               engine_runs=lanes.RUNS, engine_events=lanes.EVENTS)
            return [(s[1], s[2]) for s in lanes.lane_of(lanes.sprints_of(view)[lanes.IDS["a"]]) if s[0] == "owner"]

        (start, end) = owner_stretches(by_key(waiting))[0]
        self.assertEqual((start, end), (lanes.shown(handoff_hours), None), "the stretch runs to now: open, with no end of its own")
        view = derive_view([state("p00", 1)], by_key(waiting), sprints=sprints, now_ms=lanes.NOW,
                           engine_runs=lanes.RUNS, engine_events=lanes.EVENTS)
        (owner,) = [s for s in lanes.sprints_of(view)[lanes.IDS["a"]]["lane"]["stretches"] if s["bucket"] == "owner"]
        self.assertIs(owner["open"], True)

    def test_a_colleagues_check_answered_or_gone_draws_owner_time_only_after_the_handoff(self):
        sprints = {**lanes.SPRINTS, lanes.IDS["a"]: dataclasses.replace(lanes.SPRINTS[lanes.IDS["a"]], started_by=ONE)}
        ready = lanes.shown(10)  # ready 10 h ago: its handoff is three days on, so the colleague holds it all along
        base = check("p00", "k1", 10, ready)
        answered = dataclasses.replace(base, item={**base.item, "answered": True}, answered_at=lanes.shown(1))
        handoff_ready = lanes.shown(73)  # ready 73 h ago: handed over 1 h ago
        late_base = check("p00", "k2", 10, handoff_ready)
        late = dataclasses.replace(late_base, item={**late_base.item, "answered": True}, waiting_since=lanes.shown(96),
                                   answered_at=lanes.shown(0.5))

        def owner_stretches(records, past=None):
            view = derive_view([state("p00", 1)], records, sprints=sprints, now_ms=lanes.NOW,
                               engine_runs=lanes.RUNS, engine_events=lanes.EVENTS, past_records=past)
            return [(s[1], s[2]) for s in lanes.lane_of(lanes.sprints_of(view)[lanes.IDS["a"]]) if s[0] == "owner"]

        self.assertEqual(owner_stretches(by_key(answered)), owner_stretches({}), "answered inside its three days")
        self.assertEqual(owner_stretches({}, {("p00", "k1", lanes.shown(1)): answered}), owner_stretches({}),
                         "gone inside its three days")
        self.assertEqual(owner_stretches(by_key(late)), [(lanes.shown(1), lanes.shown(0.5))],
                         "answered after the handoff, it is the owner's from the handoff to the answer")
        self.assertEqual(owner_stretches({}, {("p00", "k2", lanes.shown(0.5)): late}),
                         [(lanes.shown(1), lanes.shown(0.5))], "gone after the handoff")

    def test_a_colleagues_gone_check_inside_its_three_days_draws_no_owner_host_time(self):
        sprints = {**lanes.SPRINTS, lanes.IDS["a"]: dataclasses.replace(lanes.SPRINTS[lanes.IDS["a"]], started_by=ONE)}
        base = check("p00", "k1", 10, lanes.shown(10))  # ready 10 h ago: the colleague holds it for three days
        answered = dataclasses.replace(base, item={**base.item, "answered": True}, answered_at=lanes.shown(1))

        def owner_minutes(past):
            view = derive_view([state("p00", 1)], {}, sprints=sprints, now_ms=lanes.NOW,
                               engine_runs=lanes.RUNS, engine_events=lanes.EVENTS, past_records=past)
            host = view["host_time"]
            return {span: host[span]["buckets"][sprint_time.OWNER] for span in ("today", "week")}

        self.assertEqual(owner_minutes({("p00", "k1", lanes.shown(1)): answered}), owner_minutes({}))

    def test_owner_starter_and_second_colleague_before_and_after_handoff(self):
        keys = frozenset({("p00", "p00/k7")})

        def marked(now):
            derived = derive_view(**self.handed(now), owner_view=False)
            return (guest.mark_steer(derived, ONE, frozenset({A}), keys),
                    guest.mark_steer(derived, TWO, frozenset(), frozenset()))

        def flags(shown):
            (card,) = cards(shown)
            return (card["steer"], card["waits_on_you"], card["waits_on_owner"],
                    None if card["accept_all"] is None else card["accept_all"]["count"])

        one, two = marked(T0_MS + 3 * DAY - 1)
        self.assertEqual(flags(one), (True, True, False, 1))
        self.assertEqual(flags(two), (False, False, False, None))
        one, two = marked(T0_MS + 3 * DAY)
        self.assertEqual(flags(one), (True, False, True, None))
        self.assertEqual(flags(two), (False, False, True, None))
        owner = derive_view(**self.handed(T0_MS + 3 * DAY))
        self.assertEqual(cards(owner)[0]["accept_all"]["count"], 1)

    def test_a_card_waits_on_the_owner_only_when_a_member_is_the_owners(self):
        derived = derive_view(
            [state("p00", 1)], by_key(check("p00", "p00/k7", 7, T0), check("p00", "p00/k8", 8, T0)),
            sprints={A: sprint_by(A, ONE, 7), B: sprint_by(B, TWO, 8)}, now_ms=T0_MS + MIN, owner_view=False)
        (second,) = cards(guest.mark_steer(derived, TWO, frozenset({B}), frozenset({("p00", "p00/k8")})))
        self.assertEqual((second["waits_on_you"], second["waits_on_owner"]), (True, False))
        (other,) = cards(guest.mark_steer(derived, THREE, frozenset(), frozenset()))
        self.assertEqual((other["waits_on_you"], other["waits_on_owner"]), (False, False))

    def test_a_colleague_view_is_derived_without_the_owner_view(self):
        inputs = {**guest.OWNER_ONLY_INPUTS, "owner_view": True, "states": [], "records": {}}
        self.assertIs(guest.scoped(inputs, frozenset({"p00"}), frozenset())["owner_view"], False)
        self.assertIs(guest.OWNER_ONLY_INPUTS["owner_view"], False)


MEMORY_FLOOR = ("On eleven-m5, does home/common/verify-pending/checks/memory-floor week --activated d1a0559... exit 0 with panics [] "
                "and jetsam_exits 0, the 7 days after the activation on eleven-m5?")


class CommandCheckOffHomeTest(unittest.TestCase):
    """A held check that is a command is the manager's, not a Home decision (issue 2837, ADR-console-146); the desk and today's page keep it."""

    now = T0_MS + MIN
    running = reported(started(A), R, issues=((7, "building"), (8, "building")))
    card_key = "held-checks/p00/2026-11-12"

    def shown(self, *records):
        read = {"p00": ReadState(True, iso(T0_MS))}  # a successful tracker read: with none, a project's row is unable to confirm and counts nothing
        return derive_view([state("p00", 1)], by_key(*records), sprints={A: self.running}, now_ms=self.now, health=read)

    def test_a_memory_floor_check_is_off_home_and_for_you_and_its_project_row_but_stays_on_the_daily_card_and_the_desk(self):
        command = check("p00", "p00/k7", 7, T0, question=MEMORY_FLOOR)
        shown = self.shown(command)
        decisions = shown["home"]["decisions"]
        self.assertEqual((decisions["order"], decisions["count"], decisions["waiting"], decisions["shown"]), ([], 0, [], {}))
        (project,) = shown["home"]["projects"]["active"]
        self.assertEqual(project["counts"], {"on_track": 1})  # the row counts its sprint, and not as waiting for you
        sprint = entry(shown)
        self.assertEqual(sprint["turn"], "owner")  # the desk's sprint line is unchanged
        self.assertNotEqual(sprint["home_turn"]["turn"], "owner")
        (card,) = cards(shown)  # today's page still lists the card with that check
        self.assertEqual((card["key"], [c["key"] for c in card["checks"]]), (self.card_key, ["p00/k7"]))
        # An answerable check beside it: the card stays, and Home shows that check alone with its digest.
        both = self.shown(command, check("p00", "p00/k8", 8, T0))
        decisions = both["home"]["decisions"]
        self.assertEqual((decisions["order"], decisions["count"]), ([self.card_key], 1))
        self.assertEqual(decisions["shown"], {self.card_key: {"checks": ["p00/k8"], "accept_all": {
            "members": "home:" + held_checks.membership([("p00/k8", "v-p00/k8")]), "count": 1}}})
        self.assertEqual(entry(both)["turn"], "owner")
        self.assertNotIn("home_turn", entry(both))  # the answerable check keeps the sprint on the owner's turn
        self.assertEqual([c["key"] for c in cards(both)[0]["checks"]], ["p00/k7", "p00/k8"])

    def test_a_command_whose_heading_lost_its_relative_path_is_judged_by_its_whole_criterion_text(self):
        """`inbox.heading_text` cuts `./scripts/check` out of an owner-review heading; the command is judged by the text the criterion holds."""
        criterion = "Does ./scripts/check --strict exit 0?"
        command = check("p00", "p00/k7", 7, T0, question="Does --strict exit 0?", criterion_text=criterion)
        self.assertFalse(home.is_command_check(command.item["question"]))  # the heading alone reads as a plain question
        decisions = self.shown(command)["home"]["decisions"]
        self.assertEqual((decisions["order"], decisions["count"], decisions["waiting"]), ([], 0, []))
        both = self.shown(command, check("p00", "p00/k8", 8, T0))["home"]["decisions"]
        self.assertEqual(both["shown"][self.card_key]["checks"], ["p00/k8"])

    def test_a_colleagues_command_check_is_left_off_the_card_home_draws_beside_the_owners_answerable_one(self):
        records = by_key(check("p00", "p00/k7", 7, T0, question=MEMORY_FLOOR), check("p00", "p00/k9", 9, iso(T0_MS - 4 * DAY)))
        shown = derive_view([state("p00", 1)], records, sprints={A: sprint_by(A, ONE, 7)}, now_ms=self.now)
        (card,) = cards(shown)
        self.assertEqual(members(card), [(9, None), (7, ONE)])  # the colleague's command is on the card, as the desk draws it
        self.assertEqual(shown["home"]["decisions"]["shown"], {card["key"]: {"checks": ["p00/k9"], "accept_all": {
            "members": "home:" + held_checks.membership([("p00/k9", "v-p00/k9")]), "count": 1}}})


if __name__ == "__main__":
    unittest.main()
