"""A manager that cannot be woken is one derived card; the fixtures are those of `test_console_view` (#2398, ADR-console-115).

Run: just agent-workflow-tests
"""
import dataclasses
import unittest

from agent_tools.console import sprints, view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_view import A, MIN, R, entry, iso, line, reported, started, with_manager

TIER = "fast"

FIRST_LOST = R + 5 * MIN
LAST_TRY = R + 25 * MIN
LAST_LOST = R + 30 * MIN
NOW = R + 40 * MIN


def lost_message(**more):
    """The owner's message after RETRY_LIMIT tries and one more lost turn: unread again, never answered."""
    return sprints.Message(
        2, sprints.MESSAGE_TEXT, iso(R), None, "keep the importer's schema", lost_at=iso(LAST_LOST),
        first_lost_at=iso(FIRST_LOST), lost_turns=sprints.RETRY_LIMIT + 1, retries=sprints.RETRY_LIMIT,
        retried_at=iso(LAST_TRY), retry_ok=True, **more)


def unwakeable():
    return dataclasses.replace(with_manager(reported(started(A), R, issues=())), messages=(lost_message(),))


class UnwakeableCardTest(unittest.TestCase):
    def test_one_card_names_the_sprint_the_time_and_the_step_and_the_message_reads_unanswered(self):
        shown = line(unwakeable(), NOW)
        cards = [i for i in shown["inbox"]["open"] if i["reason"] == "unwakeable"]
        self.assertEqual(len(cards), 1)
        (card,) = cards
        self.assertEqual({k: card[k] for k in (
            "type", "key", "project_id", "sprint_id", "title", "headline", "answered", "waiting_since")}, {
            "type": "inbox_item", "key": "unwakeable/" + A, "project_id": "p00", "sprint_id": A,
            "title": "Ship the importer", "headline": "The manager of Ship the importer cannot be woken",
            "answered": False, "waiting_since": iso(FIRST_LOST)})
        self.assertEqual(card["steps"], "Send the message again to try once more, or drop the sprint.")
        for part in ("what", "why_you", "after"):
            self.assertTrue(card[part], part)
        self.assertEqual(shown["statement"]["inbox_items"], 1)
        self.assertEqual(shown["statement"]["headline"], "1 card needs you")
        self.assertEqual(shown["statement"]["sentence"], view.UNWAKEABLE_SENTENCE)

        sprint = entry(shown)
        self.assertEqual(sprint["ball"], "owner")
        self.assertEqual(sprint["turn"], "owner")
        self.assertEqual(sprint["now_text"], sprints.NOW_UNWAKEABLE_TEXT)
        (message,) = sprint["messages"]
        self.assertEqual((message["state"], message["state_text"]),
                         (sprints.NOT_ANSWERED, sprints.NOT_ANSWERED_TEXT))
        self.assertEqual(sprints.NOT_ANSWERED_TEXT, "not answered: the manager's turn ended early")

    def test_the_card_appears_when_the_last_try_failed_to_send_though_the_turn_was_lost_once(self):
        def card(**more):
            sprint = dataclasses.replace(unwakeable(), messages=(dataclasses.replace(lost_message(), **more),))
            return [i for i in line(sprint, NOW)["inbox"]["open"] if i["reason"] == "unwakeable"]

        (shown,) = card(lost_turns=1, retry_ok=False)
        self.assertEqual(shown["waiting_since"], iso(FIRST_LOST))
        self.assertEqual(card(lost_turns=1, retry_ok=True), [])
        self.assertEqual(card(lost_turns=1, retry_ok=False, retries=sprints.RETRY_LIMIT - 1), [])

    def test_a_later_owner_message_removes_the_card(self):
        again = sprints.Message(3, sprints.MESSAGE_TEXT, iso(NOW), None, "try again")
        later = dataclasses.replace(unwakeable(), messages=(
            dataclasses.replace(lost_message(), lost_at=None, first_lost_at=None, lost_turns=0, retries=0, retried_at=None,
            retry_ok=None), again))
        shown = line(later, NOW + MIN)
        self.assertEqual([i for i in shown["inbox"]["open"] if i["reason"] == "unwakeable"], [])
        self.assertEqual(shown["statement"]["inbox_items"], 0)


if __name__ == "__main__":
    unittest.main()
