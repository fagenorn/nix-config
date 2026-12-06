"""The checks that need a person, their addressee and the daily card (#2276): pure, no clock, no log."""
import dataclasses
import unittest
from datetime import datetime, timezone

from agent_tools.console import held_checks
from agent_tools.console.event_log import Event
from agent_tools.console.view import InboxRecord, inbox_records

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_view import A, MIN, R, T0, T0_MS, iso, reported, started

TIER = "fast"

DAY = 86_400_000
ANSWERS = ["passed", "failed", "note"]
ONE = "c1@example.com"
TWO = "c2@example.com"
SPRINT_ONE = dataclasses.replace(
    reported(started(A), R, issues=((7, "building"), (9, "building"))), started_by=ONE)
SPRINT_TWO = dataclasses.replace(
    reported(started("b" * 16), R, issues=((8, "building"),)), started_by=TWO)
BY_ISSUE = {7: SPRINT_ONE, 9: SPRINT_ONE, 8: SPRINT_TWO}


def sprint_of(project_id, issue):
    return BY_ISSUE.get(issue) if project_id == "p00" else None


def person(pid, issue, ready, kind="manual-check", answers=None, **extra):
    """An open person check as the view folds it: ready, answerable, its own version."""
    item = {"key": f"{pid}/{kind}/{issue}", "project_id": pid, "repo": f"owner/{pid}", "issue": issue,
            "version": f"v{issue}", "reason": "verify-ask", "kind": kind, "question": "Does it read well?",
            "answers": ANSWERS if answers is None else answers, "answered": False, **extra}
    return InboxRecord(item, ready, ready, None, ready)


def key_of(card):
    return [(c.key, [(m.record.item["issue"], m.to) for m in c.members]) for c in card]


class DailyCardsTest(unittest.TestCase):
    now = T0_MS + MIN

    def records(self):
        return [
            person("p00", 7, T0),
            person("p00", 8, T0),
            person("p00", 9, iso(T0_MS - 4 * DAY)),
            person("p01", 12, T0, kind="owner-review", answers=["passed", "note"]),
            person("p00", 10, T0, kind="approval", answers=["approve", "note"]),
        ]

    def test_two_starters_and_a_staggered_handoff_make_one_card(self):
        cards = held_checks.daily_cards(self.records(), sprint_of, self.now)
        self.assertEqual(key_of(cards), [
            ("held-checks/p00/2026-11-12", [(9, None), (7, ONE), (8, TWO)]),
            ("held-checks/p01/2026-11-12", [(12, None)])])

    def test_a_check_blocked_for_four_days_starts_its_three_days_when_it_becomes_ready(self):
        first = {"key": "k", "project_id": "p00", "repo": "owner/p00", "issue": 7, "version": "v1",
                 "reason": "verify-ask", "kind": "manual-check", "answers": ANSWERS, "answered": False,
                 "blocked_by": [40]}
        ready = iso(T0_MS + 4 * DAY)
        events = [Event(1, T0, "inbox.seen", "p00", first),
                  Event(2, ready, "inbox.changed", "p00", {**first, "blocked_by": []})]
        record = inbox_records(events)[("p00", "k")]
        self.assertEqual((record.waiting_since, record.ready_since), (T0, ready))
        ready_ms = T0_MS + 4 * DAY
        self.assertEqual(held_checks.addressee(record, sprint_of, ready_ms + 3 * DAY - 1), ONE)
        self.assertIsNone(held_checks.addressee(record, sprint_of, ready_ms + 3 * DAY))

    def test_a_colleagues_check_is_theirs_for_three_days(self):
        records = [person("p00", 7, T0)]
        before = held_checks.daily_cards(records, sprint_of, T0_MS + held_checks.TO_OWNER_AFTER_MS - 1)
        member = before[0].members[0]
        self.assertEqual((member.to, member.to_owner_at), (ONE, "2026-11-15T10:00:00+00:00"))
        after = held_checks.daily_cards(records, sprint_of, T0_MS + held_checks.TO_OWNER_AFTER_MS)
        member = after[0].members[0]
        self.assertEqual((member.to, member.to_owner_at), (None, None))

    def test_a_sprint_the_owner_started_or_no_sprint_is_the_owners(self):
        owners = dataclasses.replace(SPRINT_ONE, started_by=None)
        for named in (owners, None):
            cards = held_checks.daily_cards(
                [person("p00", 7, T0)], lambda project_id, issue: named, self.now)
            member = cards[0].members[0]
            self.assertEqual((member.to, member.to_owner_at), (None, None))

    def test_the_next_day_is_a_new_card_with_the_same_checks(self):
        today = held_checks.daily_cards(self.records(), sprint_of, self.now)
        tomorrow = held_checks.daily_cards(self.records(), sprint_of, self.now + DAY)
        self.assertEqual([c.key for c in tomorrow],
                         ["held-checks/p00/2026-11-13", "held-checks/p01/2026-11-13"])
        self.assertEqual([[m.record.item["key"] for m in c.members] for c in tomorrow],
                         [[m.record.item["key"] for m in c.members] for c in today])

    def test_without_a_clock_the_day_is_the_earliest_ready_and_nobody_moves(self):
        cards = held_checks.daily_cards(self.records(), sprint_of, None)
        self.assertEqual(key_of(cards), [
            ("held-checks/p00/2026-11-08", [(9, ONE), (7, ONE), (8, TWO)]),
            ("held-checks/p01/2026-11-12", [(12, None)])])

    def test_answered_blocked_waiting_or_other_kinds_are_on_no_card(self):
        answered = person("p00", 20, T0, answered=True)
        blocked = person("p00", 21, T0, blocked_by=[40])
        elsewhere = person("p00", 22, T0, blocked_elsewhere=["other/repo#3"])
        waiting = person("p00", 23, T0, wait={"reason": "not_before", "until": T0, "what": "later"})
        act = person("p00", 24, T0, kind="act", answers=["passed", "note"])
        failed = person("p00", 25, T0, kind="failed-check", answers=["passed", "note"])
        stale = person("p00", 26, T0, kind="stale-check", answers=["keep", "drop"])
        no_accept = person("p00", 27, T0, answers=["failed", "note"])
        records = [answered, blocked, elsewhere, waiting, act, failed, stale, no_accept]
        self.assertEqual(held_checks.daily_cards(records, sprint_of, self.now), [])
        self.assertEqual([held_checks.eligible(r.item) for r in records], [False] * len(records))
        self.assertTrue(held_checks.eligible(person("p00", 28, T0).item))

    def test_a_record_with_no_ready_time_is_just_ready_and_sets_no_day(self):
        loose = InboxRecord(person("p00", 7, T0).item, T0, T0)
        undated = person("p00", 8, "not a time")
        cards = held_checks.daily_cards([loose, undated], sprint_of, None)
        self.assertEqual([(m.record.item["issue"], m.to) for m in cards[0].members], [(7, ONE), (8, TWO)])
        for record in (loose, undated):
            self.assertEqual(held_checks.addressee(record, sprint_of, T0_MS + 9 * DAY),
                             sprint_of("p00", record.item["issue"]).started_by)

    def test_viewer_members_and_membership(self):
        card = held_checks.daily_cards(self.records(), sprint_of, self.now)[0]
        self.assertEqual([m.record.item["issue"] for m in held_checks.viewer_members(card, None)], [9])
        mine = held_checks.viewer_members(card, ONE)
        self.assertEqual([m.record.item["issue"] for m in mine], [7])
        as_dicts = [dict(m.record.item) for m in card.members]
        digest = held_checks.membership(held_checks.pairs(card.members))
        self.assertEqual(digest, held_checks.membership([(d["key"], d.get("version")) for d in as_dicts]))
        self.assertTrue(digest.startswith("sha256:"))
        self.assertEqual(digest, held_checks.membership(held_checks.pairs(card.members)))
        changed = [dataclasses.replace(
            m, record=dataclasses.replace(m.record, item={**m.record.item, "version": "v-new"}))
            if i == 0 else m for i, m in enumerate(card.members)]
        self.assertNotEqual(digest, held_checks.membership(held_checks.pairs(changed)))
        self.assertNotEqual(digest, held_checks.membership(held_checks.pairs(card.members[:2])))
        self.assertNotEqual(digest, held_checks.membership(held_checks.pairs(reversed(card.members))))

    def test_the_constants_are_the_plan_words(self):
        self.assertEqual(held_checks.PERSON_KINDS, ("manual-check", "verdict", "owner-review"))
        self.assertEqual((held_checks.ACCEPT, held_checks.TO_OWNER_AFTER_MS), ("passed", 3 * DAY))
        self.assertEqual((held_checks.REASON, held_checks.KIND), ("held_checks", "held-checks"))
        self.assertEqual(datetime.fromtimestamp(self.now / 1000, timezone.utc).date().isoformat(), "2026-11-12")


class ReadySinceTest(unittest.TestCase):
    def test_a_ready_since_is_kept_once_set(self):
        item = {"key": "k", "project_id": "p00", "issue": 7, "kind": "manual-check", "answers": ANSWERS,
                "answered": False}
        events = [Event(1, T0, "inbox.seen", "p00", item),
                  Event(2, iso(T0_MS + DAY), "inbox.changed", "p00", {**item, "blocked_by": [40]}),
                  Event(3, iso(T0_MS + 2 * DAY), "inbox.changed", "p00", item)]
        self.assertEqual(inbox_records(events)[("p00", "k")].ready_since, T0)

    def test_a_check_seen_blocked_has_no_ready_since_until_it_is_ready(self):
        item = {"key": "k", "project_id": "p00", "issue": 7, "kind": "manual-check", "answers": ANSWERS,
                "answered": False, "blocked_by": [40]}
        waiting = {**item, "blocked_by": [], "wait": {"reason": "not_before", "until": T0, "what": "x"}}
        events = [Event(1, T0, "inbox.seen", "p00", item),
                  Event(2, iso(T0_MS + DAY), "inbox.changed", "p00", waiting)]
        self.assertIsNone(inbox_records(events)[("p00", "k")].ready_since)
        events.append(Event(3, iso(T0_MS + 2 * DAY), "inbox.changed", "p00", {**item, "blocked_by": []}))
        self.assertEqual(inbox_records(events)[("p00", "k")].ready_since, iso(T0_MS + 2 * DAY))


if __name__ == "__main__":
    unittest.main()
