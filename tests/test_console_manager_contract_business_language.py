"""The manager contract asks for impact first in business language, with the reviewer's examples (#2866)."""

import re
import unittest
from pathlib import Path

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "fast"
REPO_ROOT = Path(__file__).resolve().parents[1]
CONTRACT = REPO_ROOT / "python/agent_tools/console/manager-contract.md"


class BusinessLanguageContractTest(unittest.TestCase):
    def setUp(self) -> None:
        self.text = " ".join(CONTRACT.read_text(encoding="utf-8").split())

    def test_a_line_is_impact_first_in_business_language_one_sentence_of_at_most_100_characters_else_not_shown(
            self) -> None:
        self.assertRegex(self.text, r"impact first, in business language")
        self.assertRegex(self.text, r"One complete sentence of at most 100 characters")
        self.assertRegex(self.text, r"a longer line, or one of several sentences, is not shown to the owner at all")
        self.assertRegex(self.text, r"No commit ids, no alert names, no names of inner steps")

    def test_the_reviewers_example_sentences_are_word_for_word(self) -> None:
        for sentence in (
                "The small change to Home's rows is green and waits for the lead's merge.",
                "The Home page changes passed testing and are awaiting approval.",
                "Orbio reported two top-ups that never happened. No money was spent.",
                "We're correcting how temporary balance changes are counted.",
                "New customers can claim up to $20 in free credit."):
            with self.subTest(sentence=sentence):
                self.assertEqual(self.text.count(sentence), 1)

    def test_the_reviewers_example_questions_are_word_for_word(self) -> None:
        for question in ("Should Jarbird email new contacts from its own address for about €7 a month?",
                         "Should we permanently stop using the Swift relay?"):
            with self.subTest(question=question):
                self.assertEqual(self.text.count(question), 1)

    def test_a_question_holds_the_whole_decision_and_its_cost_and_a_title_names_the_result(self) -> None:
        self.assertIn("The question holds the whole decision and its cost:", self.text)
        title = self.text.partition("- `title`:")[2].partition("- `done`:")[0]
        self.assertIn('Name the result: "New customers can claim up to $20 in free credit."', title)


if __name__ == "__main__":
    unittest.main()
