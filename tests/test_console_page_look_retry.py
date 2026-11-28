"""The desk page's look card after a wordless approval failed on the server and the owner then typed words."""

import unittest

from agent_tools.console import answer as console_answer

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_page import START, field, frame, full, has_class, look_of, nodes, question, render, round_posts

TIER = "fast"


class PageLookRetryTest(unittest.TestCase):
    def test_words_typed_after_a_failed_wordless_approval_withdraw_its_try_again(self) -> None:
        open_card = question(0, "May this merge?", ["approve", "ask for changes"], "approve",
                             look=look_of("open", "Choosing approve records it."))
        (failed, typed, after) = render([
            START, {"frame": frame([open_card])}, {"respond": {"status": 502, "text": "GitHub had a problem."}},
            {"click": "opt", "nth": 0}, {"click": "send"}, {"clock": 5000}, {"snapshot": True},
            {"type": {"class": "words-text", "text": "make the heading bold"}}, {"snapshot": True},
            {"click": "send"}, {"clock": 10000}, {"snapshot": True}])
        self.assertEqual(len([n for n in nodes(failed["inbox"]) if has_class(n, "try-again")]), 1)
        self.assertEqual([n for n in nodes(typed["inbox"]) if has_class(n, "try-again")], [])
        self.assertEqual(len(round_posts(after)), 1)
        self.assertIn(console_answer.LOOK_WORDS_REFUSED, full(after["inbox"]))
        self.assertEqual(field(after, "words-text")["value"], "make the heading bold")


if __name__ == "__main__":
    unittest.main()
