"""The desk page's failed check card: a fix leaves it open, and accept takes the owner's words."""

import unittest

from agent_tools.console import sprint

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_page import START, checks, count, field, frame, full, item, posted, render

TIER = "integration"  # the renderer is a Node harness

FIXED_DETAIL = "AC1 failed on mbp.\n\nFix filed as #500: Fix a failed check of #7: Faster boot."
NOTICE = "A fix will be filed and named here."


def failure_item(key: str, **over) -> dict:
    fields = {"reason": "verify-failure", "kind": "failed-check", "answers": ["fix", "rerun", "accept"],
              "detail": "AC1 failed on mbp.", "paid": False, "confirm": "", "version": "v1-" + key}
    fields.update(over)
    return item(key, **fields)


class PageFailedCheckTest(unittest.TestCase):
    def test_accept_sends_the_typed_words_and_never_blank(self) -> None:
        blank, typed = render([
            START, {"frame": frame([failure_item("A")])},
            {"click": "ans-accept"}, {"clock": 20000}, {"snapshot": True},
            {"type": {"class": "accept-text", "text": "Slow host.\nKnown since May."}},
            {"click": "ans-accept"}, {"clock": 25000}, {"snapshot": True},
        ])
        self.assertEqual(checks(blank), [])
        (post,) = checks(typed)
        self.assertEqual(posted(post), {"project_id": "owner/p00", "key": "A", "answer": "accept",
                                        "version": "v1-A", "note": "Slow host.\nKnown since May."})

    def test_the_card_shows_its_three_answers_in_plain_words(self) -> None:
        (snap,) = render([START, {"frame": frame([failure_item("A")])}, {"snapshot": True}])
        text = full(snap["inbox"])
        for words in ("File a fix", "Run it again", "Accept as it is"):
            self.assertIn(words, text)
        self.assertEqual(count(snap, "ans-fix"), 1)
        self.assertEqual(count(snap, "ans-rerun"), 1)
        self.assertEqual(field(snap, "accept-text")["tag"], "textarea")

    def test_file_a_fix_sends_no_note(self) -> None:
        (snap,) = render([
            START, {"frame": frame([failure_item("A")])},
            {"click": "ans-fix"}, {"clock": 20000}, {"snapshot": True},
        ])
        (post,) = checks(snap)
        self.assertEqual(posted(post), {"project_id": "owner/p00", "key": "A", "answer": "fix",
                                        "version": "v1-A"})

    def test_run_it_again_sends_no_note(self) -> None:
        (snap,) = render([
            START, {"frame": frame([failure_item("A")])},
            {"click": "ans-rerun"}, {"clock": 20000}, {"snapshot": True},
        ])
        (post,) = checks(snap)
        self.assertEqual(posted(post), {"project_id": "owner/p00", "key": "A", "answer": "rerun",
                                        "version": "v1-A"})

    def test_after_a_fix_the_card_stays_open_and_then_names_the_fix(self) -> None:
        sent, named = render([
            START, {"frame": frame([failure_item("A")])},
            {"click": "ans-fix"}, {"clock": 20000}, {"snapshot": True},
            {"frame": frame([failure_item("A", answers=["rerun", "accept"], detail=FIXED_DETAIL,
                                          version="v2-A")])},
            {"snapshot": True},
        ])
        self.assertIn(NOTICE, full(sent["inbox"]))
        self.assertEqual(count(sent, "ans-rerun"), 1)
        self.assertEqual(count(sent, "ans-accept"), 1)
        self.assertIn("Fix filed as #500", full(named["inbox"]))
        self.assertEqual(count(named, "ans-fix"), 0)
        self.assertEqual(count(named, "ans-rerun"), 1)
        self.assertEqual(count(named, "ans-accept"), 1)

    def test_the_new_words_are_plain(self) -> None:
        for text in ("File a fix", "Run it again", "Accept as it is", "Why it can stay as it is", NOTICE):
            with self.subTest(text=text):
                self.assertEqual(sprint.words_found(text), [])


if __name__ == "__main__":
    unittest.main()
