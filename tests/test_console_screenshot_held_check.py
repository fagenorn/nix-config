"""The `owner-check-steps` console screenshot: the owner's check card from a held check that carries its steps.

The state seeds the same held issue and check as `owner-check`, with the four lines a held check's card reads
(why only the owner can, the steps, the pass condition, what it holds open). The plain `owner-check` card stays
bare, so the two shots set a bare card beside one that carries its context.
Run: just agent-workflow-tests
"""
import tempfile
import time
import unittest
from pathlib import Path

from . import console_screenshots as shots
from . import console_test_support as support
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "integration"  # a fixture console started over a seeded event log

PARTS = [
    {"part": "why", "text": "Only you can check this: taste, only you judge how the card reads"},
    {"part": "steps", "text": "Steps: open the console on eleven-m5 at http://127.0.0.1:27184"},
    {"part": "pass", "text": "A pass: every part reads at 1440 and 480 px"},
    {"part": "blocks", "text": 'It holds back "Importer resumes after a crash"; '
                               '"Checkpoint the import" and "Resume from the checkpoint" wait on it.'},
]


def open_cards(state: str) -> list[dict]:
    with tempfile.TemporaryDirectory() as tmp:
        now_s = time.time()
        svc = shots.start_service(shots.build_fixture(Path(tmp), state, now_s), now_s, [])
        try:
            return support.published_view(svc)["inbox"]["open"]
        finally:
            svc.close()


class OwnerCheckStepsShotTest(unittest.TestCase):
    def test_the_set_has_a_state_for_a_check_card_with_steps_beside_the_bare_one(self) -> None:
        index = shots.STATES.index("owner-check")
        self.assertEqual(shots.STATES[index + 1], "owner-check-steps")

    def test_the_steps_state_seeds_a_card_that_carries_the_four_lines(self) -> None:
        (group,) = open_cards("owner-check-steps")
        (card,) = group["checks"]
        self.assertEqual(card["reason"], "verify-ask")
        self.assertEqual(card["held_check"], PARTS)

    def test_the_plain_owner_check_card_stays_bare(self) -> None:
        (group,) = open_cards("owner-check")
        (card,) = group["checks"]
        self.assertEqual(card["reason"], "verify-ask")
        self.assertNotIn("held_check", card)


if __name__ == "__main__":
    unittest.main()
