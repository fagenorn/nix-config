"""The view names the earliest instant a clock comparison of its derive next flips (#2590, ADR-console-131).

The fixtures are those of `test_console_view`.
"""
import dataclasses
import itertools
import unittest
from datetime import datetime, timedelta, timezone

from agent_tools.console import capacity, clock_due, event_log, project_question, prompt_card, release_card, spend
from agent_tools.console.held_checks import TO_OWNER_AFTER_MS
from agent_tools.console.sprints import FINISHED_AFTER_MS, STUCK_AFTER_MS, WAITING, Manager, Message
from agent_tools.console.view import encode_view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_view import (
    A, MIN, R, T0, T0_MS, InboxRecord, check_item, closed, entry, idle_session, iso, line, moving, reported, sprint,
    started, with_manager)
from .test_console_view_held_checks import ONE, cards
from . import console_test_support as support
from . import test_console_view_held_sprint as held_sprint
from .test_console_prompt_card import PROJECT, SPRINT, sprint as prompt_sprint
from .test_console_writes import Case

TIER = "fast"

OFFSET = 17_000  # a threshold off every minute, so no minute boundary of an age text can stand in for it
STEPS = 40


def derive(build, now_ms):
    """`(view, bytes, due)` of the fixture at `now_ms`: the earliest instant its derive named, None when it named none."""
    with clock_due.collecting() as found:
        shown = build(now_ms)
    return shown, encode_view(shown), found.at_ms


def quiet(now_ms):
    return line(reported(with_manager(started(A)), R + OFFSET), now_ms)


def drafting(now_ms):
    """A brief being drafted: the line has no quiet of its own, so only the turn reads may be stuck, from the hour of its last
    movement (the goal was stated earlier, off that minute, so no age text of it flips there)."""
    return line(dataclasses.replace(with_manager(sprint(A)), stated_at=iso(R), moved_ms=R + OFFSET), now_ms, sessions=[idle_session])


def finished(now_ms):
    ended = R + 5 * MIN + OFFSET
    return line(closed(reported(started(A), R), ended, ((12, "landed"),)), now_ms)


def handed_over(now_ms):
    held = dataclasses.replace(held_sprint.HeldSprintViewTest.held, started_by=ONE)
    record = dataclasses.replace(check_item("p00", "k1", 13, []), ready_since=iso(R + OFFSET))
    record = InboxRecord({**record.item, "version": "v1"}, record.waiting_since, record.updated_at, None, record.ready_since)
    return line(held, now_ms, {("p00", "k1"): record})


def waiting(now_ms):
    release = R + 20 * MIN + OFFSET
    return line(reported(with_manager(started(A)), R), now_ms, sessions=[idle_session],
                movement=moving(release_ms=release))


RESET = T0_MS + 10 * MIN + OFFSET


def reset(now_ms):
    held = dataclasses.replace(sprint(A), manager=Manager(WAITING, T0, until=iso(RESET)),
                               messages=(Message(9, "text", T0, None, "hi"),))
    return line(held, now_ms)


# name: (build, the instant its threshold flips, whether the reading has flipped in the view)
FIXTURES = {
    "quiet": (quiet, R + OFFSET + STUCK_AFTER_MS, lambda shown: entry(shown)["state"] == "quiet"),
    "drafting": (drafting, R + OFFSET + STUCK_AFTER_MS, lambda shown: entry(shown)["turn_text"] == "may be stuck"),
    "finished": (finished, R + 5 * MIN + OFFSET + FINISHED_AFTER_MS,
                 lambda shown: shown["entries"][0]["finished_sprints"] is not None),
    "handed over": (handed_over, R + OFFSET + TO_OWNER_AFTER_MS, lambda shown: len(cards(shown)) == 1),
    "waiting": (waiting, R + 20 * MIN + OFFSET + STUCK_AFTER_MS, lambda shown: entry(shown)["state"] == "quiet"),
    "reset": (reset, RESET, lambda shown: entry(shown)["messages"][0]["state"] == "not_picked_up"),
}


class ViewDueTest(unittest.TestCase):
    def test_the_view_is_the_same_at_every_instant_before_its_due_and_changes_only_from_it(self):
        for name, (build, flip, flipped) in FIXTURES.items():
            with self.subTest(name):
                now = flip - 4 * MIN - 3_000
                self.assertFalse(flipped(build(now)), "the reading starts unflipped")
                for _ in range(STEPS):
                    _, before, due = derive(build, now)
                    self.assertIsNotNone(due, f"no instant noted at {now}")
                    self.assertGreater(due, now)
                    for sampled in (now + 1, (now + due) // 2, due - 1):
                        self.assertEqual(derive(build, sampled)[1], before, f"changed at {sampled}, before its due {due}")
                    shown, after, _ = derive(build, due)
                    self.assertNotEqual(after, before, f"unchanged at its due {due}")
                    now = due
                    if flipped(shown):
                        break
                self.assertEqual(now, flip, "the reading flips at the threshold's instant, no sooner and no later")


NOW = 1_800_000_000  # whole seconds, so each instant below is a whole millisecond of the held clock
OFFSETS = (500, 700, 900)  # seconds after NOW at which the account's reset, the card's expiry and the prompt's hold end


def iso_seconds(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="microseconds")


class PlanDueTest(Case):
    def plan(self, svc, at):
        with svc._ingest:
            return svc._plan(False, at)

    def test_a_plan_names_the_earliest_instant_its_clock_inputs_change(self):
        support.write_registry(self.registry, support.entries(2))
        now = [float(NOW)]
        svc = self.start(clock=lambda: now[0], session_poll_seconds=3600)
        for reset_in, card_in, prompt_in in itertools.permutations(OFFSETS):
            with self.subTest(reset=reset_in, card=card_in, prompt=prompt_in):
                reset = NOW + reset_in
                window = {"status": "rejected", "utilization": 1.0, "reset": reset}
                reading = capacity.Reading("work", None, "ses-1", 429, "rejected", reset, "7d", "seven_day",
                                           {"7d": window}, 1, iso_seconds(NOW))
                with svc._ingest:  # an account out until its reset, a card posted so it leaves retention, a prompt answered
                    svc._listed_profiles = frozenset({"work"})
                    svc._capacity = capacity.CapacityState({"work": reading}, {})
                    svc._release_cards = {1: release_card.Card(
                        1, "a" * 40, "v1.2.0", iso_seconds(NOW + card_in - event_log.RETENTION.total_seconds()), release_card.OPEN)}
                    svc._sprints = {SPRINT: prompt_sprint()}  # a sprint that takes notices, so the answered prompt shows a card
                    svc._prompts = {1: prompt_card.Prompt(
                        1, PROJECT, SPRINT, "s-1", "git status", "why", iso_seconds(NOW + prompt_in - prompt_card.HOLD_SECONDS),
                        prompt_card.ALLOWED)}
                first = self.plan(svc, NOW)
                self.assertEqual(first.due_ms, (NOW + min(reset_in, card_in, prompt_in)) * 1000
                                 + (1 if card_in < min(reset_in, prompt_in) else 0))  # a card is live up to its last millisecond
                self.assertEqual(self.plan(svc, (first.due_ms - 1) / 1000).key, first.key)
                self.assertNotEqual(self.plan(svc, first.due_ms / 1000).key, first.key)

    def test_a_plan_names_the_local_midnight_when_a_days_question_dollars_would_stop_showing(self):
        """#2625, ADR-console-136: the Spend page's question budget counts the local date, so it flips at the zone's midnight."""
        support.write_registry(self.registry, support.entries(2))
        zone = timezone(timedelta(hours=5))  # NOW is 13:00 on 15 January there: its midnight is 11 hours on
        svc = self.start(clock=lambda: float(NOW), session_poll_seconds=3600, question_zone=zone)
        tokens = spend.Tokens(input=1).wire() | {"dollars": 1.5}
        asked = project_question.AskedQuestion("q-1", "why?", iso_seconds(NOW - 3600), 1, session_id="s-1")
        with svc._ingest:
            svc._spend_view = {"approximate": False, "days": [
                {"day": "2027-01-15", "session": {"s-1": tokens}, "project": {}, "project_items": {}}]}
            svc._project_questions = {"owner/p00": (asked,)}
        first = self.plan(svc, NOW)
        midnight = (NOW + 11 * 3600) * 1000
        self.assertEqual(first.due_ms, midnight)
        self.assertEqual(self.plan(svc, (midnight - 1) / 1000).key, first.key)
        self.assertNotEqual(self.plan(svc, midnight / 1000).key, first.key)
        yesterday = project_question.AskedQuestion("q-0", "why not?", iso_seconds(NOW - 86400), 1, session_id="s-0")
        with svc._ingest:  # a question kept from yesterday that cost money then, none today: nothing shown changes at midnight
            svc._spend_view = {"approximate": False, "days": [
                {"day": "2027-01-14", "session": {"s-0": tokens}, "project": {}, "project_items": {}}]}
            svc._project_questions = {"owner/p00": (yesterday,)}
        self.assertIsNone(self.plan(svc, NOW).due_ms)
        with svc._ingest:  # no question at all
            svc._project_questions = {}
        self.assertIsNone(self.plan(svc, NOW).due_ms)


if __name__ == "__main__":
    unittest.main()
