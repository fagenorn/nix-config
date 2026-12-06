"""A run stopped for the owner's decision raises one card on the console's first read."""

import tempfile
import unittest
from pathlib import Path

from agent_tools.console import card_entries, engine_runs, sprint, view
from agent_tools.console.engine_runs import EngineRuns

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_engine_runs import DAY_MS, LIVE, LAST_AT, LAST_MS, RUN_ID, bare_state, make_run
from .test_console_sprint_engine import engine_state
from .test_console_view import MIN, R, line, open_item
from .test_console_view_held_sprint import HeldSprintViewTest

TIER = "fast"

PROJECTS = [view.ProjectState("acme/app", "/srv/app", 1, "2026-11-21T10:00:00Z", 0)]
TITLES = {"acme/app": {41: "make the importer resumable"}}
REPOS = {"acme/app": "acme/app"}
STOPPED = dict(stage="landing", last_event=LAST_AT, stop={"name": "claim-lost", "need": "owner-decision"})


def derive(*states, **extra):
    return view.derive_view(states=PROJECTS, now_ms=LAST_MS, engine_runs=list(states), **extra)


def stopped_state(**members):
    return bare_state(**{"project": "acme/app", "issue": 41, **STOPPED, **members})


class StopCardTest(unittest.TestCase):
    def first_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_run(tmp, RUN_ID, "stopped.jsonl", project="acme/app")
            return EngineRuns(Path(tmp), alive=LIVE).poll()

    def test_a_run_stopped_for_the_owners_decision_raises_its_card_on_the_first_read(self):
        poll = self.first_read()
        derived = view.derive_view(states=PROJECTS, now_ms=LAST_MS, engine_runs=list(poll.states),
                                   issue_titles=TITLES, issue_repos=REPOS)
        self.assertEqual(derived["inbox"]["open"], [{
            "type": "inbox_item", "reason": "stopped_run", "key": "stopped-run/" + RUN_ID,
            "project_id": "acme/app", "issue": 41, "issue_text": "#41",
            "url": "https://github.com/acme/app/issues/41", "run_id": RUN_ID,
            "title": "make the importer resumable",
            "headline": "make the importer resumable stopped and waits on your decision",
            "stop_text": "It stopped at claim lost.",
            "release_text": "It goes on once you give its manager your decision.",
            "answered": False, "waiting_since": LAST_AT}])
        statement = derived["statement"]
        self.assertEqual(statement["inbox_items"], 1)
        self.assertEqual(statement["headline"], "1 card needs you")
        self.assertEqual(statement["sentence"], card_entries.STOP_SENTENCE)

    def test_a_stop_that_waits_on_no_decision_raises_no_card(self):
        for need in ("owner-look", "retry", "nothing"):
            with self.subTest(need=need):
                state = stopped_state(stop={"name": "claim-lost", "need": need})
                self.assertEqual(derive(state)["inbox"]["open"], [])

    def test_a_run_that_lost_its_claim_before_its_first_step_still_raises_its_card_on_every_read(self):
        state = stopped_state(stage=None)
        self.assertIsNone(engine_runs.engine_entry(state, LAST_MS))
        for read in (LAST_MS, LAST_MS + 1000):
            with self.subTest(read=read):
                derived = view.derive_view(states=PROJECTS, now_ms=read, engine_runs=[state])
                self.assertEqual([item["key"] for item in derived["inbox"]["open"]], ["stopped-run/" + RUN_ID])
                self.assertEqual(derived["statement"]["inbox_items"], 1)

    def test_a_guest_view_raises_no_stop_card(self):
        derived = derive(stopped_state(), engine_lines=False)
        self.assertEqual(derived["inbox"]["open"], [])
        self.assertEqual(derived["statement"]["inbox_items"], 0)

    def test_a_continued_run_raises_no_card(self):
        self.assertEqual(derive(stopped_state(stop=None))["inbox"]["open"], [])

    def test_a_later_run_of_the_issue_supersedes_the_card(self):
        stopped = stopped_state()
        for last, cards in (("2026-11-21T17:00:00Z", 0), ("2026-11-21T15:00:00Z", 1)):
            with self.subTest(moving_last_event=last):
                moving = bare_state(run="41-20261121T170000Z-cd34", project="acme/app", issue=41,
                                    stage="planning", last_event=last)
                self.assertEqual(len(derive(stopped, moving)["inbox"]["open"]), cards)

    def test_the_card_goes_a_day_after_the_stop_and_the_run_line_stays(self):
        state = stopped_state()

        def cards(now):
            return card_entries.stop_cards([state], {"acme/app"}, {}, lambda project, issue: None, now)

        self.assertEqual(len(cards(LAST_MS + DAY_MS - 1)), 1)
        self.assertEqual(cards(LAST_MS + DAY_MS), [])
        self.assertIsNotNone(engine_runs.engine_entry(state, LAST_MS + DAY_MS))
        self.assertEqual(len(cards(None)), 1)

    def test_without_a_title_the_card_names_its_issue_number(self):
        (card,) = derive(stopped_state())["inbox"]["open"]
        self.assertIsNone(card["title"])
        self.assertEqual(card["headline"], "A task stopped and waits on your decision")
        self.assertEqual(card["issue_text"], "#41")
        self.assertIsNone(card["url"])

    def test_stopped_runs_are_ordered_by_instant_then_run_id(self):
        states = [
            stopped_state(issue=50, run="50-20261121T150000Z-ab12", last_event="2026-11-21T15:00:00-01:00"),
            stopped_state(issue=44, run="44-20261121T160000Z-ab12", last_event="2026-11-21T16:00:00Z"),
            stopped_state(issue=43, run="43-20261121T150000Z-ab12", last_event="2026-11-21T15:59:59.500Z"),
        ]
        derived = derive(*states)
        self.assertEqual([card["issue"] for card in derived["inbox"]["open"]], [43, 44, 50])
        self.assertEqual(derived["statement"]["inbox_items"], 3)
        self.assertEqual(derived["statement"]["headline"], "3 cards need you")

    def test_a_stop_card_beside_a_tracker_card_names_both_routes(self):
        stop = engine_state("stopped.jsonl", LIVE, issue=4)
        tracker = {("p00", "k1"): open_item("p00", "k1", 7)}
        shown = line(HeldSprintViewTest.held, R + 30 * MIN, tracker, engine_runs=[stop])
        self.assertIn("stopped_run", [i["reason"] for i in shown["inbox"]["open"]])
        self.assertEqual(shown["statement"]["inbox_items"], 2)
        self.assertEqual(shown["statement"]["sentence"], card_entries.STOP_MIXED_SENTENCE)

    def test_a_stop_card_beside_a_held_sprint_names_both_routes(self):
        stop = engine_state("stopped.jsonl", LIVE, issue=4)
        shown = line(HeldSprintViewTest.held, R + 61 * MIN, engine_runs=[stop])
        self.assertEqual([i["reason"] for i in shown["inbox"]["open"]], ["held_sprint", "stopped_run"])
        self.assertEqual(shown["statement"]["inbox_items"], 2)
        self.assertEqual(shown["statement"]["sentence"], card_entries.STOP_HELD_SENTENCE)

    def test_a_stop_card_beside_both_names_all_three_routes(self):
        stop = engine_state("stopped.jsonl", LIVE, issue=4)
        tracker = {("p00", "k1"): open_item("p00", "k1", 7)}
        shown = line(HeldSprintViewTest.held, R + 61 * MIN, tracker, engine_runs=[stop], )
        self.assertEqual(shown["statement"]["inbox_items"], 3)
        self.assertEqual(shown["statement"]["sentence"], card_entries.STOP_ALL_SENTENCE)

    def test_the_card_words_are_plain(self):
        texts = [card_entries.STOP_HEADLINE_TEXT.format(title="make the importer resumable"),
                 card_entries.STOP_UNTITLED_TEXT, card_entries.STOP_ISSUE_TEXT.format(issue=41),
                 card_entries.STOP_AT_TEXT.format(stop="claim lost"), card_entries.STOP_RELEASE_TEXT,
                 card_entries.STOP_SENTENCE, card_entries.STOP_MIXED_SENTENCE, card_entries.STOP_HELD_SENTENCE,
                 card_entries.STOP_ALL_SENTENCE]
        for text in texts:
            with self.subTest(text=text):
                self.assertEqual(sprint.words_found(text), [])


if __name__ == "__main__":
    unittest.main()
