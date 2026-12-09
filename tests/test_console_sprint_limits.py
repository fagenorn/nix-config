"""What the console publishes for `sprint limits`: the manager's profile and the running deliveries, owner-only (#2479).

Run: just agent-workflow-tests
"""
import dataclasses
import unittest

from agent_tools.console import guest
from agent_tools.console.sprints import Manager
from agent_tools.delivery.engine_ledger import RunState

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)
from .test_console_view import MIN, T0_MS, derive_view, iso, reported, started, state

TIER = "fast"  # the view is derived in memory

SID = "a" * 16
RUN = "4-20261112T100100Z-ab12"
RUN_STARTED = "2026-11-12T10:01:00Z"  # RUN's start stamp, 20261112T100100Z


class PublishedStateTest(unittest.TestCase):
    def sprint_node(self, view):
        (node,) = [s for e in view["entries"] for s in e["sprints"]]
        return node

    def view(self):
        at = iso(T0_MS + 5 * MIN)
        manager = Manager("started", iso(T0_MS), "work", "p00 sprint " + SID)
        sprint = dataclasses.replace(reported(started(SID), T0_MS), manager=manager)
        run = RunState(RUN, "p00", 4, "building", "step", None, None, False, at, None, True, engine_alive=True)
        return derive_view([state("p00", 1)], sprints={SID: sprint}, now_ms=T0_MS + 60 * MIN, engine_runs=[run],
                           engine_events={RUN: ({"event": "step_entered", "at": at, "step": "building", "visit": 1,
                                                 "stage": "building"},)})

    def test_the_owners_view_carries_the_managers_profile_and_running_deliveries_and_a_guests_view_carries_neither(self):
        owner = self.sprint_node(self.view())
        self.assertEqual(owner["manager_profile"], "work")
        self.assertEqual(owner["running"], [{"issue": 4, "run": RUN, "started_at": RUN_STARTED,
                                             "stage_text": "building", "build_wait_since": None}])
        shown = self.sprint_node(guest.scrub(self.view()))
        self.assertNotIn("manager_profile", shown)
        self.assertNotIn("running", shown)


if __name__ == "__main__":
    unittest.main()
