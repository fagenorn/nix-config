"""The desk page draws a question card's what, why you, steps and after as lines after its headline (#1798)."""

import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_page import START, Q0, Q1, frame, full, has_class, nodes, render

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


if __name__ == "__main__":
    unittest.main()
