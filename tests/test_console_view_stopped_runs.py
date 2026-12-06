"""A run stopped for the owner's decision shows on its project's run line and raises no card (#2303, ADR-console-111)."""

import unittest

from agent_tools.console import view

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
        self.assertEqual(run_line["text"], "stopped at claim lost, needs your decision")


if __name__ == "__main__":
    unittest.main()
