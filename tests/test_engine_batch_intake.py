"""Contract tests for the pure batch intake (`agent_tools.delivery.engine_batch_intake`, #2063)."""

from __future__ import annotations

import unittest

from agent_tools.delivery.engine_batch_intake import Blocker, IssueFacts, intake

TIER = "fast"  # the pure intake rules: no process, no repository


def facts(issue: int, *blockers: Blocker, state: str = "open", lane: bool = True) -> IssueFacts:
    return IssueFacts(issue=issue, state=state, blockers=blockers, lane_read=lane)


def outside(number: int, state: str = "open") -> Blocker:
    return Blocker(ref=f"other/repo#{number}", number=None, state=state)


def inside(number: int, state: str = "open") -> Blocker:
    return Blocker(ref=f"owner/repo#{number}", number=number, state=state)


class BatchIntakeTest(unittest.TestCase):
    def test_a_blocker_cycle_reads_blocked_with_the_cycle_as_its_reason(self) -> None:
        result = intake([1, 2, 3, 4], {
            1: facts(1, inside(2)),
            2: facts(2, inside(1)),
            3: facts(3),
            4: facts(4, outside(77), outside(78), outside(79, "closed")),
        })
        rows = {row.issue: row for row in result.rows}
        for member in (1, 2):
            self.assertEqual(rows[member].end, "blocked")
            self.assertIn("#1", rows[member].detail)
            self.assertIn("#2", rows[member].detail)
            self.assertIn("cycle", rows[member].detail)
        self.assertEqual(rows[4].end, "blocked")
        self.assertIn("other/repo#77", rows[4].detail)
        self.assertIn("other/repo#78", rows[4].detail)
        self.assertNotIn("other/repo#79", rows[4].detail)
        self.assertEqual(set(rows), {1, 2, 4})
        self.assertEqual(result.eligible, [3])
        self.assertEqual(result.blockers, {3: []})

    def test_closed_and_laneless_issues_are_final_and_the_rest_are_ordered_blockers_first(self) -> None:
        result = intake([5, 4, 3, 2, 1], {
            5: facts(5, inside(4)),
            4: facts(4, inside(3), inside(1, "closed")),
            3: facts(3),
            2: facts(2, state="closed"),
            1: facts(1, lane=False),
        })
        rows = {row.issue: row.end for row in result.rows}
        self.assertEqual(rows, {2: "closed", 1: "no-lane"})
        self.assertEqual(result.eligible, [3, 4, 5])
        self.assertEqual(result.blockers, {3: [], 4: [3], 5: [4]})
