"""A run stopped for the owner's decision shows on its project's run line and raises no card (#2303, ADR-console-111)."""

import unittest

from agent_tools.console import clock_due, engine_runs, view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_engine_runs import LAST_AT, LAST_MS, bare_state

TIER = "fast"

PROJECTS = [view.ProjectState("acme/app", "/srv/app", 1, "2026-11-21T10:00:00Z", 0)]


class StoppedRunViewTest(unittest.TestCase):
    def test_a_run_stopped_for_the_owners_decision_raises_no_card_and_counts_nothing(self):
        state = bare_state(project="acme/app", issue=41, stage="landing", last_event=LAST_AT,
                           stop={"name": "claim-lost", "need": "owner-decision"})
        derived = view.derive_view(states=PROJECTS, now_ms=LAST_MS, engine_runs=[state])
        self.assertEqual([item for item in derived["inbox"]["open"] if item["reason"] == "stopped_run"], [])
        statement = derived["statement"]
        self.assertEqual((statement["inbox_items"], statement["headline"]), (0, "You're done for now"))
        (run_line,) = derived["entries"][0]["engine_runs"]
        self.assertEqual(run_line["text"], "its manager is working on it")

    def test_a_stopped_run_shows_on_its_projects_line_unless_its_issue_is_closed(self):
        state = bare_state(project="acme/app", issue=41, stage="landing", last_event=LAST_AT,
                           stop={"name": "claim-lost", "need": "owner-decision"})
        for name, closed, shown in (("closed", {"acme/app": {41}}, False), ("open", {"acme/app": set()}, True),
                                    ("unknown", {}, True)):
            with self.subTest(name):
                derived = view.derive_view(states=PROJECTS, now_ms=LAST_MS, engine_runs=[state],
                                           closed_issues=closed)
                entry = derived["entries"][0]
                self.assertEqual(len(entry["engine_runs"]), 1 if shown else 0)
                self.assertEqual(entry["quiet"], not shown)
                self.assertEqual(derived["statement"]["inbox_items"], 0)

    def test_a_run_that_stopped_before_its_first_step_shows_on_its_projects_line_unless_its_issue_is_closed(self):
        state = bare_state(project="acme/app", issue=41, stage=None, last_event=LAST_AT,
                           stop={"name": "claim-lost", "need": "owner-decision"})
        for name, closed, shown in (("closed", {"acme/app": {41}}, False), ("open", {"acme/app": set()}, True),
                                    ("unknown", {}, True)):
            with self.subTest(name):
                entry = view.derive_view(states=PROJECTS, now_ms=LAST_MS, engine_runs=[state],
                                         closed_issues=closed)["entries"][0]
                self.assertEqual([run["text"] for run in entry["engine_runs"]],
                                 ["its manager is working on it"] if shown else [])

    def test_a_run_stopped_with_its_manager_past_a_day_says_since_when(self):
        state = bare_state(project="acme/app", issue=41, stage="landing", last_event=LAST_AT,
                           stop={"name": "claim-lost", "need": "owner-decision"})
        for name, age, text, since in (
                ("past", engine_runs.STOPPED_SINCE_MS + 1, "stopped, with its manager, since", LAST_AT),
                ("under", engine_runs.STOPPED_SINCE_MS - 1, "its manager is working on it", None)):
            with self.subTest(name):
                derived = view.derive_view(states=PROJECTS, now_ms=LAST_MS + age, engine_runs=[state])
                (run_line,) = derived["entries"][0]["engine_runs"]
                self.assertEqual((run_line["text"], run_line["since"], run_line["who"]), (text, since, "manager"))
                self.assertEqual(derived["statement"]["inbox_items"], 0)

    def test_the_view_names_the_instant_a_run_stopped_with_its_manager_starts_saying_since_when(self):
        state = bare_state(project="acme/app", issue=41, stage="landing", last_event=LAST_AT,
                           stop={"name": "claim-lost", "need": "owner-decision"})
        flip = LAST_MS + engine_runs.STOPPED_SINCE_MS + 1  # the comparison is `>`: the first millisecond past the day
        for now_ms in (LAST_MS + 1, LAST_MS + engine_runs.STOPPED_SINCE_MS):
            with self.subTest(now_ms), clock_due.collecting() as found:
                (run_line,) = view.derive_view(states=PROJECTS, now_ms=now_ms, engine_runs=[state])["entries"][0]["engine_runs"]
                self.assertEqual((run_line["since"], found.at_ms), (None, flip))
        with clock_due.collecting() as found:
            (run_line,) = view.derive_view(states=PROJECTS, now_ms=flip, engine_runs=[state])["entries"][0]["engine_runs"]
        self.assertEqual((run_line["since"], found.at_ms), (LAST_AT, None))


if __name__ == "__main__":
    unittest.main()
