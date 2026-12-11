"""The `repeat-look-*` console screenshots: a repeat look card with a hidden, an unmatched and both kinds of picture (#2674).

Each state's card is read from the console's published view: the pictures it lists and the line counting the hidden ones.
Run: just agent-workflow-tests
"""
import tempfile
import time
import unittest
from pathlib import Path

from . import console_screenshot_repeat_look as repeat_shot, console_screenshots as shots
from . import console_test_support as support
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "integration"  # a fixture console started over a seeded event log


def repeat_card(state: str) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        now_s = time.time()
        svc = shots.start_service(shots.build_fixture(Path(tmp), state, now_s), now_s, [])
        try:
            cards = support.published_view(svc)["inbox"]["open"]
        finally:
            svc.close()
    (card,) = cards  # the earlier, approved card is answered and not open
    return card


class RepeatLookShotTest(unittest.TestCase):
    def test_each_state_is_listed_and_shot_at_1440_and_390_px(self) -> None:
        self.assertEqual(repeat_shot.STATES, ("repeat-look-hidden", "repeat-look-unmatched", "repeat-look-both"))
        for state in repeat_shot.STATES:
            with self.subTest(state):
                self.assertIn(state, shots.STATES)
                self.assertEqual(shots.state_widths(state), (1440, 390))

    def test_the_hidden_state_shows_only_the_changed_picture_and_counts_two_unchanged(self) -> None:
        card = repeat_card("repeat-look-hidden")
        self.assertEqual([p["line"] for p in card["pictures"]], ["After, 1440 px"])
        self.assertTrue(card["context"].endswith("2 more pictures are the same as the ones you approved"))

    def test_the_unmatched_state_shows_both_pictures_and_counts_none(self) -> None:
        card = repeat_card("repeat-look-unmatched")
        self.assertEqual([p["line"] for p in card["pictures"]], ["Before, 1440 px", "After, 1440 px"])
        self.assertNotIn("the same as", card["context"])

    def test_the_both_state_hides_the_matched_picture_and_shows_the_unmatched_one(self) -> None:
        card = repeat_card("repeat-look-both")
        self.assertEqual([p["line"] for p in card["pictures"]], ["After, 1440 px", "Print layout, 1440 px"])
        self.assertTrue(card["context"].endswith("1 more picture is the same as the one you approved"))


if __name__ == "__main__":
    unittest.main()
