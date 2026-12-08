"""The page draws a colleague's card with "Waits on <login>" in place of its why-you line, and the guest counts by addressee (#2402)."""
import dataclasses
import unittest

from agent_tools.console import guest
from agent_tools.console.sprints import MESSAGE_TEXT, RETRY_LIMIT, Message
from agent_tools.console.view import derive_view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from . import console_screenshot_desk_moments as moments
from .console_desk_moments import moment_8
from .test_console_guest_page import GUEST, named, page_of
from .test_console_page import START, approvals, brief_cards, frame, full, has_class, nodes, render, sprint_lines
from .test_console_view import A, MIN, T0_MS, asked, briefed, iso, permission_item, reported, sprint, started, state, with_manager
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

    def test_the_folded_row_of_a_colleagues_brief_says_it_waits_on_them_without_being_opened(self) -> None:
        (snap,) = render([START, {"frame": moment_8()}, {"snapshot": True}])
        (row,) = [n for n in nodes(snap["inbox"]) if has_class(n, "brief-row")]
        (head,) = [n for n in row["children"] if n["tag"] == "summary"]
        self.assertIn(WAITS_ON, full(head))

    def test_the_picture_tool_expects_the_rows_the_page_draws_for_the_colleague_moment(self) -> None:
        (number, _, _, _, expected) = next(m for m in moments.MOMENTS if m[0] == 8)
        (snap,) = render([START, {"frame": moment_8()}, {"snapshot": True}])
        drawn = [(full(next(n for n in nodes(line) if has_class(n, "sprint-ball"))),
                  full(next(n for n in nodes(line) if has_class(n, "sp-now")))) for line in sprint_lines(snap)]
        self.assertEqual(sorted(drawn), sorted(map(tuple, expected)))

    def test_enter_answers_the_owners_card_never_the_colleagues_brief_drawn_before_it(self) -> None:
        shown = moment_8()
        self.assertEqual([i["reason"] for i in shown["inbox"]["open"]], ["held_sprint", "question", "brief"])
        steps = [START, {"frame": frame(shown["inbox"]["open"])}, {"key": "Enter"}, {"clock": 5000}, {"snapshot": True}]
        (snap,) = render(steps)
        (card,) = brief_cards(snap)
        self.assertEqual([n["text"] for n in nodes(card) if has_class(n, "approve")], ["Approve"])
        self.assertNotIn("Approving", full(snap["inbox"]))
        self.assertEqual(approvals(snap), [])

    def test_a_colleagues_brief_is_drawn_after_the_owners_cards_and_is_never_the_lead(self) -> None:
        shown = moment_8()
        (snap,) = render([START, {"frame": shown}, {"snapshot": True}])
        (card,) = brief_cards(snap)
        placed = [i for i, child in enumerate(snap["inbox"]["children"]) if card in nodes(child)]
        self.assertEqual(placed, [len(snap["inbox"]["children"]) - 1])
        self.assertFalse(has_class(card, "lead"))
        (alone,) = render([START, {"frame": view_at(NOW - DAY)}, {"key": "Enter"}, {"clock": 5000}, {"snapshot": True}])
        (only,) = brief_cards(alone)
        self.assertFalse(has_class(only, "lead"))
        self.assertEqual(approvals(alone), [])

    def test_a_colleagues_cannot_be_woken_card_waits_on_them_after_the_owners_card_without_your_message(self) -> None:
        lost = Message(2, MESSAGE_TEXT, iso(NOW - DAY - 40 * MIN), None, "keep the schema", lost_at=iso(NOW - DAY + 30 * MIN),
                       first_lost_at=iso(NOW - DAY), lost_turns=RETRY_LIMIT + 1, retries=RETRY_LIMIT,
                       retried_at=iso(NOW - DAY + 25 * MIN), retry_ok=True)
        stuck = dataclasses.replace(
            with_manager(reported(started(THEIRS), NOW - DAY - 30 * MIN, issues=())), started_by=LOGIN, messages=(lost,))
        first, _ = asked(started(ASKING)).questions
        own = dataclasses.replace(started(ASKING), questions=(first,))
        shown = derive_view([state("p00", 1)], None, sprints={THEIRS: stuck, ASKING: own}, now_ms=NOW)
        self.assertEqual([i["reason"] for i in shown["inbox"]["open"]], ["question", "unwakeable"])
        (snap,) = render([START, {"frame": shown}, {"snapshot": True}])
        (card,) = [n for n in nodes(snap["inbox"]) if has_class(n, "unwakeable")]
        self.assertEqual([full(n) for n in nodes(card) if has_class(n, "check-waits-on")], [WAITS_ON])
        self.assertNotIn("your message", full(card))
        self.assertIn("read the message", full(card))
        self.assertEqual(snap["inbox"]["children"][-1], card)
        self.assertFalse(has_class(card, "lead"))

    def test_the_row_of_a_sprint_waiting_on_a_colleague_says_whose_approval_it_waits_for(self) -> None:
        (snap,) = render([START, {"frame": view_at(NOW - DAY)}, {"snapshot": True}])
        (line,) = sprint_lines(snap)
        (label,) = [full(n) for n in nodes(line) if has_class(n, "sprint-ball")]
        (sentence,) = [full(n) for n in nodes(line) if has_class(n, "sp-now")]
        self.assertEqual((label, sentence), ("waits on " + LOGIN, "waiting for " + LOGIN + "'s approval of the brief"))


PERMITTING, ASKING = "d" * 16, "e" * 16


def desk(own_question: bool, **extra) -> dict:
    """A colleague's brief and permission card, sent a day ago, and with `own_question` an owner's question beside them."""
    first, _ = asked(started(ASKING)).questions
    sprints = {PERMITTING: dataclasses.replace(started(PERMITTING), started_by=LOGIN), THEIRS: colleague_brief(NOW - DAY)}
    if own_question:
        sprints[ASKING] = dataclasses.replace(started(ASKING), questions=(first,))
    card = {**permission_item(PERMITTING), "waiting_since": iso(NOW - DAY)}
    return derive_view([state("p00", 1)], None, sprints=sprints, now_ms=NOW, prompt_items=[card], **extra)


def seen_by(login: str, **extra) -> dict:
    """The page `login` reads of a colleague's brief beside the owner's own sprint `A`, whose brief waits on the owner."""
    mine = briefed(sprint(A), at=iso(NOW - DAY))
    shown = derive_view([state("p00", 1)], sprints={THEIRS: colleague_brief(NOW - DAY), A: mine}, now_ms=NOW,
                        owner_view=False, **extra)
    marked = guest.mark_steer(guest.scrub(shown), login, frozenset({THEIRS} if login == LOGIN else ()))
    return page_of(GUEST, [START, {"frame": marked}])


class ColleagueCardOrderTest(unittest.TestCase):
    def test_every_card_of_a_colleague_is_drawn_after_the_owners_and_the_first_is_the_owners(self) -> None:
        shown = desk(True)
        self.assertEqual([i["reason"] for i in shown["inbox"]["open"]], ["question", "brief", "permission"])
        (snap,) = render([START, {"frame": shown}, {"snapshot": True}])
        kinds = [("question" if has_class(c, "lead") else "brief" if has_class(c, "brief-row") else "permission")
                 for c in snap["inbox"]["children"]]
        self.assertEqual(kinds, ["question", "permission", "brief"])

    def test_a_colleague_reads_the_cards_that_wait_on_them_first_and_the_rest_after_with_none_leading_but_theirs(self) -> None:
        def page(login: str, steers: frozenset) -> list[tuple[str, bool]]:
            shown = guest.mark_steer(guest.scrub(desk(True, owner_view=False)), login, steers)
            return [("question" if has_class(c, "rest") else "brief" if has_class(c, "brief-row") or has_class(c, "brief")
                     else "permission", has_class(c, "lead"))
                    for c in page_of(GUEST, [START, {"frame": shown}])["inbox"]["children"]]
        # The colleague the brief and the permission card wait on reads them first, the brief as the lead; the owner's question follows.
        self.assertEqual(page(LOGIN, frozenset({THEIRS, PERMITTING})),
                         [("brief", True), ("permission", False), ("question", False)])
        # Another colleague has no card of their own: the owner's question sits among the rest, and no card leads.
        self.assertEqual(page(OTHER, frozenset()), [("permission", False), ("question", False), ("brief", False)])

    def test_a_colleagues_card_is_never_the_lead_and_with_no_card_of_the_owners_nothing_leads(self) -> None:
        shown = desk(False)
        self.assertEqual((shown["statement"]["inbox_items"], shown["statement"]["sentence"]),
                         (0, "2 cards wait on " + LOGIN))
        (snap,) = render([START, {"frame": shown}, {"snapshot": True}])
        self.assertEqual([n["cls"] for n in nodes(snap["inbox"]) if has_class(n, "lead")], [])
        first, _ = asked(started(ASKING)).questions
        theirs = dataclasses.replace(
            started(ASKING), started_by=LOGIN, questions=(dataclasses.replace(first, at=iso(NOW - DAY)),))
        asking = derive_view([state("p00", 1)], None, sprints={ASKING: theirs}, now_ms=NOW)
        self.assertEqual([(i["reason"], i["to"]) for i in asking["inbox"]["open"]], [("question", LOGIN)])
        (only,) = render([START, {"frame": asking}, {"snapshot": True}])
        self.assertEqual([n["cls"] for n in nodes(only["inbox"]) if has_class(n, "lead")], [])
        self.assertIn("Which store", full(only["inbox"]))


class ColleagueBriefTypingTest(unittest.TestCase):
    def test_words_typed_in_a_colleagues_brief_and_their_focus_survive_a_redraw(self) -> None:
        shown = moment_8()
        steps = [START, {"frame": shown}, {"type": {"class": "reply-text", "text": "split it"}}, {"frame": shown},
                 {"snapshot": True}]
        (snap,) = render(steps)
        (field,) = [n for n in nodes(snap["inbox"]) if has_class(n, "reply-text")]
        self.assertEqual((field["value"], field["focused"], field["selection"]), ("split it", True, [8, 8]))


def rows(login: str) -> list[tuple[str, str]]:
    """The tag and the sentence of each sprint row `login` reads, the owner's sprint first."""
    page = seen_by(login)
    return [(full(next(n for n in nodes(line) if has_class(n, "sprint-ball"))),
             full(next(n for n in nodes(line) if has_class(n, "sp-now")))) for line in sprint_lines(page)]


class ColleagueRowTest(unittest.TestCase):
    def test_a_row_waiting_on_a_colleague_names_them_in_its_sentence_for_every_reader(self) -> None:
        owners = ("waits on the owner", "waiting for the owner's approval of the brief")
        self.assertEqual(rows(LOGIN), [owners, ("waits on you", "waiting for your approval of the brief")])
        self.assertEqual(rows(OTHER), [owners, ("waits on " + LOGIN, "waiting for " + LOGIN + "'s approval of the brief")])

    def test_the_line_above_the_rows_counts_what_waits_on_the_reader_and_every_other_row_as_waiting_not_on_you(self) -> None:
        def count(login: str) -> list[str]:
            return [full(n) for n in nodes(seen_by(login)["projects"]) if has_class(n, "turn-count")]
        # The owner's row and another colleague's row are never dropped: each is counted in "waiting, not on you".
        self.assertEqual(count(LOGIN), ["1 waits on you, 1 waiting, not on you"])
        self.assertEqual(count(OTHER), ["2 waiting, not on you"])


if __name__ == "__main__":
    unittest.main()
