"""The word a round's loose edits are saved under, per ending (issue 2687, ADR-delivery-032)."""

from __future__ import annotations

import unittest

from agent_tools.delivery import cut_save

TIER = "fast"  # a pure function of four values


class CutSaveEndingTest(unittest.TestCase):
    def test_every_ending_but_done_names_its_own_word_and_done_names_none(self):
        cases = [
            (("quota-wait", None, False, False), "quota-wait"),
            (("tool-denied", None, False, False), "tool-denied"),
            ((None, "spend", True, False), "spend"),  # the bound wins over no reply
            ((None, "wall-time", False, True), "wall-time"),
            ((None, None, True, False), "no-reply"),
            ((None, None, False, False), "error-exit"),
            ((None, None, False, True), None),
        ]
        for given, word in cases:
            with self.subTest(given=given):
                self.assertEqual(cut_save.ending(*given), word)


if __name__ == "__main__":
    unittest.main()
