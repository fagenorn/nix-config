"""The desk page's owner check card draws the held-check lines a held issue carries."""

import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_page import (
    START, check_item, frame, full, has_class, nodes, render, review_item,
)

TIER = "integration"  # the renderer is a Node harness

PARTS = [
    {"part": "why", "text": "Only you can check this: taste, only you judge how the card reads"},
    {"part": "steps", "text": "Steps: open the console on eleven-m5 at http://127.0.0.1:27184"},
    {"part": "pass", "text": "A pass: every part reads at 1440 and 480 px"},
    {"part": "blocks", "text": 'It holds back "Importer resumes after a crash"; '
                               '"Checkpoint the import" and "Resume from the checkpoint" wait on it.'},
]


def lines_of(card: dict) -> list:
    return [n for n in nodes(card) if has_class(n, "check-part")]


class PageHeldCheckTest(unittest.TestCase):
    def test_a_held_check_card_shows_why_steps_pass_and_blocks(self) -> None:
        (snap,) = render([
            START,
            {"frame": frame([review_item("A", held_check=PARTS), review_item("B", held_check=PARTS)])},
            {"snapshot": True},
        ])
        (lead,) = [n for n in nodes(snap["inbox"]) if n["tag"] == "article" and has_class(n, "lead")]
        (row,) = [n for n in nodes(snap["inbox"]) if n["tag"] == "li" and has_class(n, "row")]
        for card in (lead, row):
            lines = lines_of(card)
            self.assertEqual([full(n) for n in lines], [p["text"] for p in PARTS])
            for node, part in zip(lines, PARTS):
                self.assertTrue(has_class(node, "check-" + part["part"]))

    def test_the_lines_sit_after_the_reading_and_before_the_pictures(self) -> None:
        pictures = review_item("P")["pictures"]
        (snap,) = render([
            START,
            {"frame": frame([check_item("Q", "manual-check", check_id="AC2", reading="count the rows",
                                        held_check=PARTS[1:], pictures=pictures,
                                        missing_pictures=[])])},
            {"snapshot": True},
        ])
        (lead,) = [n for n in nodes(snap["inbox"]) if n["tag"] == "article" and has_class(n, "lead")]
        flat = nodes(lead)
        reading = next(i for i, n in enumerate(flat) if n["tag"] == "p" and has_class(n, "reading"))
        first_line = next(i for i, n in enumerate(flat) if has_class(n, "check-part"))
        first_picture = next(i for i, n in enumerate(flat) if has_class(n, "pic-thumb"))
        self.assertLess(reading, first_line)
        self.assertLess(first_line, first_picture)

    def test_a_card_without_held_check_draws_no_line(self) -> None:
        (snap,) = render([
            START,
            {"frame": frame([review_item("A"), review_item("B", held_check="x")])},
            {"snapshot": True},
        ])
        self.assertEqual(lines_of(snap["inbox"]), [])


if __name__ == "__main__":
    unittest.main()
