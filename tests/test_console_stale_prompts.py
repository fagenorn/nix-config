"""A stale-check prompt reaches no console view and no digest line, restored or past ones included (#2276).

Run: just agent-workflow-tests
"""
import dataclasses
import json
import unittest

from agent_tools.console import inbox
from agent_tools.console.digest import moments
from agent_tools.console.event_log import (
    BRIEF_APPROVED, BRIEF_SENT, GOAL_STATED, INBOX_GONE, INBOX_SEEN, SPRINT_REPORTED, Event)
from agent_tools.console.view import InboxRecord, derive_view
from agent_tools.verification import verify_owner

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_digest import at
from .test_console_held_check_steps import KEY, bare, sprint_rows, states_of
from .test_console_inbox import comment_node, issue_node, stale
from .test_console_view import A, MIN, R, check_item, entry, item, reported, started, state
from .test_console_view_lanes import EVENTS, NOW, RECORDS, RUNS, SPRINTS, record

TIER = "fast"

STALE_FIELDS = {"reason": "verify-stale-check", "kind": "stale-check", "answers": ["keep", "drop"], "blocking": []}
GOAL = "make the importer resumable"
SID = "a" * 16


def stale_record(key="k-stale", issue=7):
    return InboxRecord({**item("p00", key), "issue": issue, **STALE_FIELDS}, "t1", "u1")


def stale_items(answered=False):
    (found,) = inbox.items_from_node("owner/p00", "octo/widgets", issue_node(55, [comment_node(50, stale())]))
    return {**found, "answered": answered}


def keys_of(view):
    section = view["inbox"]
    return [c["key"] for name in ("open", "answered", "coming_up") for i in section[name]
            for c in i.get("checks", [i])]


class StalePromptsTest(unittest.TestCase):
    def test_a_restored_stale_check_reaches_no_view(self):
        sprint = reported(started(A), R, issues=((7, "building"),))
        v = derive_view([state("p00", 1)], {("p00", "k-stale"): stale_record()}, sprints={A: sprint}, now_ms=R + MIN)
        self.assertEqual(v["statement"]["inbox_items"], 0)
        self.assertNotIn("k-stale", keys_of(v))
        self.assertNotIn("k-stale", json.dumps(v))
        self.assertEqual(entry(v)["waiting"], 0)
        self.assertEqual(entry(v)["checks"], [])

    def test_withhold_drops_a_stale_check_answered_or_not(self):
        for answered in (False, True):
            for rows in ((), sprint_rows(1, "owner/p00", "s1", (55,))):
                with self.subTest(answered=answered, sprint=bool(rows)):
                    got = stale_items(answered)
                    self.assertEqual(got["reason"], verify_owner.STALE)
                    self.assertEqual(inbox.withhold("owner/p00", [got], states_of(rows)), ([], []))

    def test_the_digest_says_nothing_of_a_stale_check(self):
        row = Event(1, at(5), "inbox.seen", "owner/p00", stale_items())
        self.assertEqual(moments([row], {}, {}), [])

    def test_other_items_are_unchanged(self):
        states = states_of(sprint_rows(1, "owner/p00", "s1", (7,)))
        ask = {**item("p00", "k-ask"), "reason": "verify-ask", "kind": "manual-check"}
        decision = {**item("p00", "k-decision"), "reason": "decision"}
        self.assertEqual(inbox.withhold("owner/p00", [ask, decision], states), ([ask, decision], []))
        (row,) = inbox.withhold("owner/p00", [bare()], states)[1]
        self.assertEqual(row["check"], KEY)
        sprint = reported(started(A), R, issues=((7, "building"),))
        v = derive_view([state("p00", 1)], {("p00", "k-ask"): check_item("p00", "k-ask", 7)}, sprints={A: sprint},
                        now_ms=R + MIN)
        self.assertEqual(v["statement"]["inbox_items"], 1)
        self.assertEqual(keys_of(v), ["k-ask"])

    def replay(self, payload):
        row = {"sprint_id": SID, "goal": GOAL}

        def report(seq, issue):
            return Event(seq, at(seq), SPRINT_REPORTED, "owner/p00", {**row, "report": {
                "status": "one slice is building", "phase": "running", "milestone": "Importer resumes",
                "tracker_url": "https://github.com/owner/p00/milestone/3",
                "issues": [{"issue": issue, "stage": "building"}], "inbox": [], "next": "start the resume slice"}})

        head = [Event(1, at(1), GOAL_STATED, "owner/p00", row),
                Event(2, at(2), BRIEF_SENT, "owner/p00", {
                    **row, "version": 1, "brief": {"done": "d", "excluded": ["x"], "slices": ["a"], "risks": ["r"],
                                                   "asks": ["q"]}}),
                Event(3, at(3), BRIEF_APPROVED, "owner/p00", {**row, "version": 1}),
                report(4, 7)]
        seen = Event(5, at(5), INBOX_SEEN, "owner/p00", payload)
        gone = Event(7, at(7), INBOX_GONE, "owner/p00", {"key": payload["key"]})
        second = report(6, 8)
        return [*head, seen, second, gone], [*head, second]

    def test_a_replay_through_a_sprint_report_and_a_gone_row_says_what_it_says_without_the_stale_rows(self):
        payload = {**item("owner/p00", "k-stale"), "project_id": "owner/p00", "issue": 7, **STALE_FIELDS}
        everything, without = self.replay(payload)

        def said(events):
            return [(m.kind, m.sentence) for m in moments(events, {}, {})]
        self.assertEqual(said(everything), said(without))
        control = {**payload, "reason": "verify-ask", "kind": "manual-check", "answers": ["passed", "failed", "note"]}
        self.assertNotEqual(said(self.replay(control)[0]), said(without))

    def test_a_gone_stale_check_draws_no_owner_time(self):
        gone = record(12, "k-gone", 8, answered_hours=6)

        def time_with(past):
            return derive_view([state("p00", 1)], RECORDS, sprints=SPRINTS, now_ms=NOW, engine_runs=RUNS,
                               engine_events=EVENTS, past_records={("p00", "k-gone", "t9"): past})["time"]
        without = derive_view([state("p00", 1)], RECORDS, sprints=SPRINTS, now_ms=NOW, engine_runs=RUNS,
                              engine_events=EVENTS, past_records={})["time"]
        as_stale = dataclasses.replace(gone, item={**gone.item, **STALE_FIELDS})
        as_ask = dataclasses.replace(gone, item={**gone.item, "reason": "verify-ask", "kind": "manual-check"})
        self.assertEqual(time_with(as_stale), without)
        self.assertNotEqual(time_with(as_ask), without)


class AddressesNobodyTest(unittest.TestCase):
    def test_only_a_stale_check_addresses_nobody(self):
        self.assertEqual(inbox.STALE_REASONS, (verify_owner.STALE,))
        self.assertTrue(inbox.addresses_nobody({"reason": verify_owner.STALE}))
        for reason in ("verify-ask", "decision", "held-review", None):
            self.assertFalse(inbox.addresses_nobody({"reason": reason}))
        self.assertFalse(inbox.addresses_nobody({}))


if __name__ == "__main__":
    unittest.main()
