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
    def test_at_most_five_held_outcomes_newest_first_and_no_purchase_without_a_record(self):
        # Seven outcomes of p00, one per day (day 1 oldest): three landed issues, the activation and three finished sprints.
        finished = [{"title": f"Sprint {n}", "ended_at": iso(R + n * DAY)} for n in (2, 5, 7)]
        entries = [entry("p00", "/srv/p00", finished), entry("p01", "/srv/p01"), entry("p02", "/srv/p02")]
        deliveries = {("s1", "run"): landed("s1", R + 1 * DAY, (11, "landed"), (12, "held")),
                      ("s2", "run"): landed("s2", R + 3 * DAY, (13, "landed")),
                      ("s3", "run"): landed("s3", R + 4 * DAY, (14, "landed"), (15, "queued")),
                      ("s4", "run"): landed("s4", R + 9 * DAY, (16, "landed"), project="p01")}
        # p01's one landed issue is another project's; an activation of another root is p00's no more than p01's.
        titles = {"p00": {11: "Resume the import", 13: "Fix the empty list"}, "p01": {16: "Elsewhere"}}
        ran = LastRun("c" * 40, "/srv/p00", "activated", None, None, R + 6 * DAY)
        got = outcomes.recent(entries, deliveries, titles, ran)
        self.assertEqual(set(got), {"p00", "p01", "p02"})
        self.assertEqual([(o["kind"], o["text"], o["at"][:10]) for o in got["p00"]], [
            ("sprint", "Finished the sprint Sprint 7", iso(R + 7 * DAY)[:10]),
            ("activation", "Switched on the merged change cccccccccccc on this host", iso(R + 6 * DAY)[:10]),
            ("sprint", "Finished the sprint Sprint 5", iso(R + 5 * DAY)[:10]),
            ("issue", "Landed issue 14", iso(R + 4 * DAY)[:10]),  # no title is read for it: the number alone
            ("issue", "Landed Fix the empty list", iso(R + 3 * DAY)[:10])])
        self.assertTrue(all(set(o) == {"kind", "text", "at"} for o in got["p00"]))
        self.assertEqual([o["text"] for o in got["p01"]], ["Landed Elsewhere"])
        self.assertEqual(got["p02"], [])
        self.assertNotIn("purchase", {o["kind"] for found in got.values() for o in found})

    def test_the_owners_view_publishes_them_and_a_guests_view_has_no_home(self):
        deliveries = {("s1", "run"): landed("s1", R, (11, "landed"))}
        held = dict(deliveries=deliveries, issue_titles={"p00": {11: "Resume the import"}}, now_ms=R + MIN)
        view = derive_view([state("p00", 1), state("p01", 2)], **held)
        self.assertEqual({pid: [o["text"] for o in found] for pid, found in view["home"]["outcomes"].items()},
                         {"p00": ["Landed Resume the import"], "p01": []})
        self.assertNotIn("home", derive_view([state("p00", 1)], owner_view=False, **held))


if __name__ == "__main__":
    unittest.main()
