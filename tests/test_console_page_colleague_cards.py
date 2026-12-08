"""The page draws a colleague's card with "Waits on <login>" in place of its why-you line, and the guest counts by addressee (#2402)."""
import unittest

from agent_tools.console import guest
from agent_tools.console.view import derive_view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .console_desk_moments import moment_5
from .test_console_guest_page import GUEST, named, page_of
from .test_console_page import START, approvals, brief_cards, frame, full, has_class, nodes, render, sprint_lines
from .test_console_view import T0_MS, state
from .test_console_view_colleague_cards import DAY, LOGIN, THEIRS, WAITS_ON, colleague_brief

TIER = "integration"  # the renderer is a Node harness

NOW = T0_MS + 10 * DAY
OTHER = "c2@example.com"


def view_at(sent_ms: int, **extra) -> dict:
    return derive_view([state("p00", 1)], None, sprints={THEIRS: colleague_brief(sent_ms)}, now_ms=NOW, **extra)


def guest_page(sent_ms: int, login: str) -> dict:
    """The page the colleague `login` reads for the brief of `THEIRS` sent at `sent_ms`."""
    shown = view_at(sent_ms, owner_view=False)
    marked = guest.mark_steer(shown, login, frozenset({THEIRS} if login == LOGIN else ()))
    return page_of(GUEST, [START, {"frame": {**frame(marked["inbox"]["open"]), "statement": shown["statement"]}}])


def guest_statement(sent_ms: int, login: str) -> list[str]:
    """The `#statement` lines the colleague `login` reads for the brief of `THEIRS` sent at `sent_ms`."""
    return [full(n) for n in guest_page(sent_ms, login)["statement"]["children"]]


def guest_wait(sent_ms: int, login: str) -> list[str]:
    """The wait lines of the cards the colleague `login` may only read."""
    return [full(n) for n in named(guest_page(sent_ms, login)["inbox"], "guest-wait")]


class ColleagueCardPageTest(unittest.TestCase):
    def test_a_colleague_card_draws_waits_on_in_place_of_why_you_and_the_guest_counts_only_its_own(self) -> None:
        shown = view_at(NOW - DAY)
        (snap,) = render([START, {"frame": frame(shown["inbox"]["open"])}, {"snapshot": True}])
        (card,) = brief_cards(snap)
        lines = [full(n) for n in nodes(card) if has_class(n, "check-part")]
        self.assertIn(WAITS_ON, lines)
        self.assertEqual([line for line in lines if line.startswith("Why you")], [])
        self.assertEqual([n["text"] for n in nodes(card) if has_class(n, "approve")], ["Approve"])

        self.assertEqual(guest_statement(NOW - DAY, LOGIN), ["Nothing waits on the owner", "1 thing waits on you"])
        self.assertEqual(guest_statement(NOW - DAY, OTHER), ["Nothing waits on the owner"])
        self.assertEqual(guest_statement(NOW - 3 * DAY, LOGIN), ["1 thing waits on the owner"])
        # Another guest reads the brief as the starter's, not the owner's: the wait line names who it waits on.
        (other,) = guest_wait(NOW - DAY, OTHER)
        self.assertTrue(other.startswith("Waiting on " + LOGIN), other)
        (owners,) = guest_wait(NOW - 3 * DAY, OTHER)
        self.assertTrue(owners.startswith("Waiting on the owner"), owners)

    def test_enter_answers_the_owners_card_never_the_colleagues_brief_drawn_before_it(self) -> None:
        shown = moment_5()
        self.assertEqual([i["reason"] for i in shown["inbox"]["open"]], ["held_sprint", "question", "brief"])
        steps = [START, {"frame": frame(shown["inbox"]["open"])}, {"key": "Enter"}, {"clock": 5000}, {"snapshot": True}]
        (snap,) = render(steps)
        (card,) = brief_cards(snap)
        self.assertEqual([n["text"] for n in nodes(card) if has_class(n, "approve")], ["Approve"])
        self.assertNotIn("Approving", full(snap["inbox"]))
        self.assertEqual(approvals(snap), [])

    def test_a_colleagues_brief_is_drawn_after_the_owners_cards_and_is_never_the_lead(self) -> None:
        shown = moment_5()
        (snap,) = render([START, {"frame": shown}, {"snapshot": True}])
        (card,) = brief_cards(snap)
        placed = [i for i, child in enumerate(snap["inbox"]["children"]) if card in nodes(child)]
        self.assertEqual(placed, [len(snap["inbox"]["children"]) - 1])
        self.assertFalse(has_class(card, "lead"))
        (alone,) = render([START, {"frame": view_at(NOW - DAY)}, {"key": "Enter"}, {"clock": 5000}, {"snapshot": True}])
        (only,) = brief_cards(alone)
        self.assertFalse(has_class(only, "lead"))
        self.assertEqual(approvals(alone), [])

    def test_the_row_of_a_sprint_waiting_on_a_colleague_says_whose_approval_it_waits_for(self) -> None:
        (snap,) = render([START, {"frame": view_at(NOW - DAY)}, {"snapshot": True}])
        (line,) = sprint_lines(snap)
        (label,) = [full(n) for n in nodes(line) if has_class(n, "sprint-ball")]
        (sentence,) = [full(n) for n in nodes(line) if has_class(n, "sp-now")]
        self.assertEqual((label, sentence), ("waits on " + LOGIN, "waiting for " + LOGIN + "'s approval of the brief"))


if __name__ == "__main__":
    unittest.main()
