"""The desk page draws a question card's what, why you, steps and after as lines after its headline (#1798)."""

import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_page import (BRIEF, BRIEF_B, FAILED_LINE, PAGE, PERMISSION_ITEM, START, Q0, Q1, brief_cards, frame,
                                full, has_class, look_answered, look_cards, look_of, nodes, permission_cards, question,
                                render)

TIER = "integration"  # the renderer is a Node harness

NO_STEPS = "Your steps: No steps given: ask the manager"
GIVEN = [
    {"part": "what", "text": "What this is: The store for the resume slice"},
    {"part": "why", "text": "Why you: Only you pick the disk"},
    {"part": "steps", "text": "Your steps: 1. Read both options 2. Pick one"},
    {"part": "after", "text": "After you answer: The slice starts"},
]
BARE = [
    {"part": "steps", "text": NO_STEPS},
    {"part": "after", "text": "After you answer: Your answer goes to the manager of the sprint"},
]
LOOK_PARTS = [
    {"part": "what", "text": "What this is: A change that has to be looked at before it merges"},
    {"part": "why", "text": "Why you: Only you can judge how it looks"},
    {"part": "steps", "text": "Your steps: Compare the before and after, then approve this version, approve with one fix, or ask for changes"},
    {"part": "after", "text": "After you answer: The change merges once you approve this version"},
]
BRIEF_PARTS = [
    {"part": "what", "text": "What this is: The plan for the importer"},
    {"part": "why", "text": "Why you: You approve a plan before the manager starts any work"},
    {"part": "steps", "text": "Your steps: Read the brief, then approve it or ask for changes"},
    {"part": "after", "text": "After you answer: Approve and the manager cuts the work into issues and starts it; ask for changes and it revises the brief first"},
]
PERMISSION_PARTS = [
    {"part": "what", "text": "What this is: The command the manager of Sprint one wants to run"},
    {"part": "why", "text": "Why you: The session runs it only with your yes"},
    {"part": "steps", "text": "Your steps: Read the command and what it is for, then allow it once or refuse it"},
    {"part": "after", "text": "After you answer: Allow runs the command once; refuse tells the manager no, and so does no answer within 10 minutes"},
]


def lines_of(card: dict) -> list:
    return [n for n in nodes(card) if has_class(n, "check-part")]


class PageCardPartsTest(unittest.TestCase):
    def test_a_question_with_four_parts_and_one_with_none_show_both_cards(self) -> None:
        given = {**Q0, "context": "Both fit the slice", "card_parts": GIVEN, "steps_missing": False}
        bare = {**Q1, "card_parts": BARE, "steps_missing": True}
        (snap,) = render([START, {"frame": frame([given, bare])}, {"snapshot": True}])
        (lead,) = [n for n in nodes(snap["inbox"]) if n["tag"] == "article" and has_class(n, "lead")]
        (row,) = [n for n in nodes(snap["inbox"]) if n["tag"] == "li" and has_class(n, "row")]

        lines = lines_of(lead)
        self.assertEqual([full(n) for n in lines], [p["text"] for p in GIVEN])
        for node, part in zip(lines, GIVEN):
            self.assertTrue(has_class(node, "check-" + part["part"]))
        flat = nodes(lead)
        context = next(i for i, n in enumerate(flat) if has_class(n, "context"))
        self.assertLess(max(flat.index(n) for n in lines), context)
        self.assertFalse(any(has_class(n, "check-missing") for n in lines))

        lines = lines_of(row)
        self.assertEqual([full(n) for n in lines], [p["text"] for p in BARE])
        self.assertEqual([has_class(n, "check-missing") for n in lines], [True, False])

    def test_a_question_without_card_parts_draws_no_line(self) -> None:
        (snap,) = render([START, {"frame": frame([Q0, {**Q1, "card_parts": "x"}])}, {"snapshot": True}])
        self.assertEqual(lines_of(snap["inbox"]), [])

    def test_brief_look_and_permission_cards_show_what_why_steps_and_after(self) -> None:
        options = ["approve", "approve with one fix", "ask for changes"]
        looked = question(0, "May this merge?", options, "approve", look=look_of("open", "Choosing approve records it."),
                          card_parts=LOOK_PARTS, steps_missing=False)
        bare = {**Q1, "card_parts": BARE, "steps_missing": True}
        lead = {**BRIEF, "card_parts": BRIEF_PARTS, "steps_missing": False}
        listed = {**BRIEF_B, "card_parts": BRIEF_PARTS, "steps_missing": False}
        permission = {**PERMISSION_ITEM, "card_parts": PERMISSION_PARTS, "steps_missing": False}
        (snap,) = render([START, {"frame": frame([lead, listed, looked, bare, permission])}, {"snapshot": True}])

        for card in brief_cards(snap):
            lines = lines_of(card)
            self.assertEqual([full(n) for n in lines], [p["text"] for p in BRIEF_PARTS])
            flat = nodes(card)
            parts = next(i for i, n in enumerate(flat) if has_class(n, "parts"))
            self.assertLess(max(flat.index(n) for n in lines), parts)
            self.assertLess(next(i for i, n in enumerate(flat) if has_class(n, "title-line")),
                            min(flat.index(n) for n in lines))
        self.assertEqual(len(brief_cards(snap)), 2)

        (card,) = permission_cards(snap)
        lines = lines_of(card)
        self.assertEqual([full(n) for n in lines], [p["text"] for p in PERMISSION_PARTS])
        flat = nodes(card)
        self.assertLess(flat.index(next(n for n in flat if has_class(n, "q"))), min(flat.index(n) for n in lines))
        self.assertLess(max(flat.index(n) for n in lines), flat.index(next(n for n in flat if has_class(n, "words"))))

        rows = [n for n in nodes(snap["inbox"]) if n["tag"] == "li" and has_class(n, "row") and not has_class(n, "brief-row")]
        (look,) = [n for n in rows if any(has_class(c, "look-line") for c in nodes(n))]
        lines = lines_of(look)
        self.assertEqual([full(n) for n in lines], [p["text"] for p in LOOK_PARTS])
        for node, part in zip(lines, LOOK_PARTS):
            self.assertTrue(has_class(node, "check-" + part["part"]))
        (row,) = [n for n in rows if n is not look]
        self.assertEqual([full(n) for n in lines_of(row)], [p["text"] for p in BARE])
        self.assertEqual([has_class(n, "check-missing") for n in lines_of(row)], [True, False])

    def test_steps_keep_their_line_breaks_on_screen(self) -> None:
        steps = "Your steps: 1. Read both options\n2. Pick one"
        given = {**Q0, "card_parts": [{"part": "steps", "text": steps}], "steps_missing": False}
        (snap,) = render([START, {"frame": frame([given])}, {"snapshot": True}])
        (line,) = lines_of(snap["inbox"])
        self.assertEqual(full(line), steps)
        self.assertRegex(PAGE.read_text(encoding="utf-8"), r"(?m)^p\.check-steps \{[^}\n]*white-space: pre-line")

    def test_the_missing_steps_mark_follows_steps_missing_not_the_words(self) -> None:
        other = {"part": "steps", "text": "Your steps: Keine Schritte angegeben"}
        said = {"part": "steps", "text": NO_STEPS}
        missing = {**Q1, "card_parts": [other], "steps_missing": True}
        written = {**Q0, "card_parts": [said], "steps_missing": False}
        (snap,) = render([START, {"frame": frame([written, missing])}, {"snapshot": True}])
        (lead,) = [n for n in nodes(snap["inbox"]) if n["tag"] == "article" and has_class(n, "lead")]
        (row,) = [n for n in nodes(snap["inbox"]) if n["tag"] == "li" and has_class(n, "row")]
        self.assertEqual([has_class(n, "check-missing") for n in lines_of(lead)], [False])
        self.assertEqual([has_class(n, "check-missing") for n in lines_of(row)], [True])

    def test_a_look_card_awaiting_its_retry_still_shows_its_four_parts(self) -> None:
        failed = {**look_answered("failed", FAILED_LINE), "card_parts": LOOK_PARTS, "steps_missing": False}
        (snap,) = render([START, {"frame": frame([failed])}, {"snapshot": True}])
        (card,) = look_cards(snap)
        flat = nodes(card)
        lines = lines_of(card)
        self.assertEqual([full(n) for n in lines], [p["text"] for p in LOOK_PARTS])
        self.assertLess(flat.index(next(n for n in flat if n["tag"] == "h2")), min(flat.index(n) for n in lines))
        self.assertEqual(len([n for n in flat if has_class(n, "look-retry")]), 1)


if __name__ == "__main__":
    unittest.main()
