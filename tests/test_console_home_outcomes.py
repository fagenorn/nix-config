"""A project's recent outcomes are read only from records the console already holds (issue 2844, ADR-console-148)."""

import unittest

from agent_tools.console import outcomes
from agent_tools.console.activation_run import LastRun
from agent_tools.console.deliveries import DeliveryState, IssueStage
from agent_tools.console.view import derive_view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_view import MIN, R, iso, state

TIER = "fast"

DAY = 24 * 60 * MIN


def entry(project_id, root, finished=()):
    return {"project_id": project_id, "root": root, "sprints": [],
            "finished_sprints": None if not finished else {"count": len(finished), "sprints": list(finished)}}


def landed(session_id, ms, *issues, project="p00"):
    return DeliveryState(session_id, "run", ms, tuple(IssueStage(n, stage) for n, stage in issues), project)


class RecentOutcomesTest(unittest.TestCase):
    def test_only_finished_sprints_are_outcomes_each_by_its_title_and_day(self):
        # p00 holds a landed delivery issue, an activated host run at its root and two finished sprints: only the sprints are outcomes.
        finished = [{"title": f"Sprint {n}", "ended_at": iso(R + n * DAY)} for n in (2, 5)]
        entries = [entry("p00", "/srv/p00", finished), entry("p01", "/srv/p01")]
        held = dict(deliveries={("s1", "run"): landed("s1", R + 3 * DAY, (11, "landed"))}, issue_titles={"p00": {11: "Resume the import"}},
                    activation_run=LastRun("c" * 40, "/srv/p00", "activated", None, None, R + 6 * DAY))
        view = derive_view([state("p00", 1)], now_ms=R + 9 * DAY, **held)
        self.assertEqual(view["home"]["outcomes"], {"p00": []})  # the delivery and the activation alone give none
        got = outcomes.recent(entries)
        self.assertEqual(set(got), {"p00", "p01"})
        self.assertEqual([(o["kind"], o["text"], o["at"][:10]) for o in got["p00"]], [
            ("sprint", "Sprint 5", iso(R + 5 * DAY)[:10]), ("sprint", "Sprint 2", iso(R + 2 * DAY)[:10])])
        self.assertTrue(all(set(o) == {"kind", "text", "at"} and not o["text"].startswith("Finished the sprint") for o in got["p00"]))
        self.assertEqual(got["p01"], [])

    def test_at_most_five_finished_sprints_newest_first(self):
        finished = [{"title": f"Sprint {n}", "ended_at": iso(R + n * DAY)} for n in range(1, 8)]
        got = outcomes.recent([entry("p00", "/srv/p00", finished)])
        self.assertEqual([o["text"] for o in got["p00"]], [f"Sprint {n}" for n in range(7, 2, -1)])

    def test_the_owners_view_publishes_them_and_a_guests_view_has_no_home(self):
        deliveries = {("s1", "run"): landed("s1", R, (11, "landed"))}
        held = dict(deliveries=deliveries, issue_titles={"p00": {11: "Resume the import"}}, now_ms=R + MIN)
        view = derive_view([state("p00", 1), state("p01", 2)], **held)
        self.assertEqual(view["home"]["outcomes"], {"p00": [], "p01": []})
        self.assertNotIn("home", derive_view([state("p00", 1)], owner_view=False, **held))


if __name__ == "__main__":
    unittest.main()
