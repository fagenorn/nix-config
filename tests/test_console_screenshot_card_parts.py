"""The `card-parts` console screenshot: a question with its four parts, one with none and a look card (#1798).

The state seeds one approved sprint with a round holding a question that carries `what`, `why_you`, `steps` and
`after`, a second round holding a question that carries none, and a look question with its before and after pair.
Run: just agent-workflow-tests
"""
import tempfile
import time
import unittest
from pathlib import Path

from . import console_screenshot_card_parts as card_shot, console_screenshots as shots
from . import console_test_support as support
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "integration"  # a fixture console started over a seeded event log

NO_STEPS = {"part": "steps", "text": "Your steps: No steps given: ask the manager"}


def open_cards(state: str) -> dict[str, dict]:
    with tempfile.TemporaryDirectory() as tmp:
        now_s = time.time()
        svc = shots.start_service(shots.build_fixture(Path(tmp), state, now_s), now_s, [])
        try:
            cards = support.published_view(svc)["inbox"]["open"]
        finally:
            svc.close()
    return {c["headline"]: c for c in cards}


class CardPartsShotTest(unittest.TestCase):
    def test_the_card_parts_shot_shows_a_question_with_parts_one_without_and_a_look_card(self) -> None:
        self.assertIn("card-parts", shots.STATES)
        cards = open_cards("card-parts")
        self.assertEqual(len(cards), 3)
        self.assertEqual({c["reason"] for c in cards.values()}, {"question"})

        given = cards[card_shot.GIVEN_ASK]
        self.assertEqual(given["card_parts"], [
            {"part": "what", "text": "What this is: " + card_shot.PARTS["what"]},
            {"part": "why", "text": "Why you: " + card_shot.PARTS["why_you"]},
            {"part": "steps", "text": "Your steps: " + card_shot.PARTS["steps"]},
            {"part": "after", "text": "After you answer: " + card_shot.PARTS["after"]}])
        self.assertIs(given["steps_missing"], False)

        bare = cards[card_shot.BARE_ASK]
        self.assertIn(NO_STEPS, bare["card_parts"])
        self.assertIs(bare["steps_missing"], True)

        (look,) = [c for c in cards.values() if c["look"] is not None]
        self.assertEqual(look["card_parts"][-1],
                         {"part": "after", "text": "After you answer: The change merges once you approve this version"})
        self.assertEqual([p["pair"] for p in look["pictures"]], ["before", "after"])


if __name__ == "__main__":
    unittest.main()
