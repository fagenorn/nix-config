"""The desk page's card for an engine run stopped on a decision only the owner can give."""

import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_page import START, frame, full, has_class, nodes, render
from .test_console_page_held_sprint import HELD_SPRINT

TIER = "integration"  # the renderer is a Node harness

STOPPED_RUN = {
    "type": "inbox_item", "reason": "stopped_run",
    "key": "stopped-run/41-20261121T160000Z-ab12", "project_id": "owner/p00", "issue": 41,
    "issue_text": "#41", "url": "https://github.com/owner/p00/issues/41",
    "run_id": "41-20261121T160000Z-ab12", "title": "make the importer resumable",
    "headline": "make the importer resumable stopped and waits on your decision",
    "stop_text": "It stopped at claim lost.",
    "release_text": "It goes on once you give its manager your decision.",
    "answered": False, "waiting_since": "2026-11-21T16:00:01Z",
}


class PageStopCardTest(unittest.TestCase):
    def test_a_stopped_run_card_shows_its_headline_where_it_stopped_and_what_releases_it(
            self) -> None:
        (snap,) = render([START, {"frame": frame([STOPPED_RUN])}, {"snapshot": True}])
        (card,) = [n for n in nodes(snap["inbox"]) if has_class(n, "stopped-run")]
        self.assertEqual(card["tag"], "article")
        self.assertTrue(has_class(card, "card"))
        self.assertIn(STOPPED_RUN["headline"], full(card))
        self.assertEqual([full(n) for n in nodes(card) if has_class(n, "reason")],
                         ["It stopped at claim lost."])
        self.assertIn(STOPPED_RUN["release_text"], full(card))
        (link,) = [n for n in nodes(card) if has_class(n, "issue")]
        self.assertEqual(link["tag"], "a")
        self.assertEqual(full(link), "#41")
        self.assertEqual(link["href"], STOPPED_RUN["url"])
        self.assertEqual([n for n in nodes(card) if n["tag"] == "button"], [])
        self.assertEqual(
            [n for n in nodes(snap["inbox"])
             if n["tag"] == "li" and STOPPED_RUN["headline"] in full(n)], [])

    def test_a_stopped_run_card_sits_after_the_held_sprint_cards(self) -> None:
        (snap,) = render([
            START, {"frame": frame([STOPPED_RUN, HELD_SPRINT])}, {"snapshot": True},
        ])
        cards = [n for n in nodes(snap["inbox"]) if n["tag"] == "article"]
        order = [next(c for c in ("held-sprint", "stopped-run") if has_class(n, c))
                 for n in cards]
        self.assertEqual(order, ["held-sprint", "stopped-run"])

    def test_a_stopped_run_card_without_a_link_still_names_its_issue(self) -> None:
        item = {**STOPPED_RUN, "url": None, "title": None,
                "headline": "A task stopped and waits on your decision"}
        (snap,) = render([START, {"frame": frame([item])}, {"snapshot": True}])
        (card,) = [n for n in nodes(snap["inbox"]) if has_class(n, "stopped-run")]
        (issue,) = [n for n in nodes(card) if has_class(n, "issue")]
        self.assertEqual(issue["tag"], "span")
        self.assertEqual(full(issue), "#41")
        self.assertEqual([n for n in nodes(card) if n["tag"] == "a"], [])


if __name__ == "__main__":
    unittest.main()
