"""Branch tests of a landing whose integration branch moved again during its conflict resolution (issue 2219). Each is
replayed in this process.

`engine_core.replay` walks the shipped `land-attempt` procedure over prepared `entered` and `outcome` events
(`LandReplay` in `tests/engine_land_replay.py`): the action the core takes next, with the transitions it took, is what
each test reads. The module's coverage judges the steps of the re-sync (`JUDGED`) from those transitions. `landing
move-budget` runs here through `landing.main` with the arguments the shipped step's own `in` list names, over a
`LedgerMaker` ledger of the steps before it. The `merge-of` answers are the verdicts `MergeOfTest` in
`tests/test_landing_on_dotnet.py` proves (`moved` for a merge of the integration branch that it has since moved past, `clean` and
`review` for a merge a fresh merge of its parents reproduces or not); here they stand in for an integration branch that
advances during the resolve."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery import land_tally
from agent_tools.delivery.engine_core import Stop
from tests.engine_land_replay import CONFLICTED, H2, H3, LandReplay, merged, published, read, republished
from tests.engine_look_support import edges_of
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs

JUDGED = ("resolve-unlock", "resolve", "merge-of", "move-budget", "remerge", "expect", "push", "gate", "lock")

STEPS = StepCoverage(PROCEDURES, ("land-attempt",), only=JUDGED)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


H4 = "4" * 40
MOVED = ("merge-of", "moved", {"verdict": "moved", "merge_commit": H2, "head": H2})
CLEAN = ("merge-of", "clean", {"verdict": "clean", "head": H3})
REVIEW = ("merge-of", "review", {"verdict": "review", "merge_commit": H3, "head": H4})
RESOLVED = [*CONFLICTED, ("resolve", "done")]  # a conflict the probe found, resolved before the lock


class Replayed(LandReplay):
    steps = STEPS

    def budget(self, steps: list) -> tuple:
        """`landing move-budget` over the ledger of `steps`, as the step's own graded result."""
        answer = self.command("land-attempt", "move-budget", self.ledger(steps))
        return "move-budget", answer["verdict"], answer

    def moved_again(self) -> list[tuple]:
        """The steps of an attempt whose resolve was overtaken by main: `merge-of` moved, then the budget's answer."""
        ran = [*published(), *RESOLVED, MOVED]
        return [*ran, self.budget(ran)]


class MainMovedTest(Replayed):
    def test_main_moving_during_the_resolve_syncs_again_and_reaches_the_gate(self):
        steps = [*self.moved_again(), ("remerge", "done"), CLEAN, *republished(H3), *read(H3), *merged()]

        result = self.attempt(*steps)

        edges = edges_of(result)
        self.assert_in_order(edges, ("resolve", "done"), ("merge-of", "moved"), ("move-budget", "again"),
                             ("remerge", "done"), ("merge-of", "clean"), ("expect", "clean"), ("push", "ok"),
                             ("gate", "green"), ("lock", "held"), ("merge-pr", "ok"))
        self.assertNotIn("sync", {step for step, _ in edges})
        self.assertEqual(edges[-1], ("merged", "merged"))
        self.assertEqual(self.sessions(*steps), [("resolve", 1), ("remerge", 1)])

    def test_a_clean_second_sync_skips_the_resolve_and_a_conflicting_one_resolves(self):
        clean = [*self.moved_again(), ("remerge", "done"), CLEAN, *republished(H3)]
        conflicting = [*self.moved_again(), ("remerge", "conflicted"), ("resolve-unlock", "released"),
                       ("resolve", "done"), REVIEW]

        self.assertEqual(self.sessions(*clean), [("resolve", 1), ("remerge", 1)])
        self.assertEqual(self.sessions(*conflicting), [("resolve", 1), ("remerge", 1), ("resolve", 2), ("merge-review", 1)])
        edges = edges_of(self.attempt(*conflicting))
        self.assert_in_order(edges, ("remerge", "conflicted"), ("resolve-unlock", "released"), ("resolve", "done"),
                             ("merge-of", "review"))
        self.assertEqual(edges_of(self.attempt(*clean)).count(("resolve-unlock", "released")), 0)

    def test_main_moving_on_every_visit_stops_sync_contention_naming_the_count(self):
        steps = list(self.moved_again())
        for _ in range(land_tally.MAIN_MOVES - 1):
            ran = [*steps, ("remerge", "done"), MOVED]
            steps = [*ran, self.budget(ran)]
        spent = steps[-1][2]

        result = self.attempt(*steps)

        self.assertEqual(spent["verdict"], "spent")
        self.assertEqual(spent["moves"], land_tally.MAIN_MOVES)
        self.assertIn(str(land_tally.MAIN_MOVES), spent["report"])
        self.assertEqual(result.action, Stop("sync-contention", "retry", "renew"))
        self.assertEqual(edges_of(result)[-1], ("move-budget", "spent"))
        self.assertEqual(self.count(steps, "remerge"), land_tally.MAIN_MOVES - 1)


if __name__ == "__main__":
    unittest.main()
