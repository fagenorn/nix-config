"""Branch tests of the land procedures' stops after a red check and the sync before the lock. Each is replayed in this
process.

`engine_core.replay` walks the shipped `land-attempt` procedure over prepared `entered` and `outcome` events
(`LandReplay` in `tests/engine_land_replay.py`): the action the core takes next, with the transitions it took, is what
each test reads. The module's coverage judges the `land-attempt` steps (`JUDGED`) from those transitions. A step it
names is walked here and run at step level where its verdict decides the branch: `landing red`, `landing fixed` and
`landing free` run here through `landing.main` with the arguments the shipped step's own `in` list names, over a
`LedgerMaker` ledger of the steps before them (`landing`'s other commands in `tests/test_landing_on_dotnet.py`, the lock steps in
`tests/test_land_attempt_lock_steps_on_dotnet.py`). The route the engine's shell takes between the steps stays with the whole
stubbed deliveries of `tests/test_engine_land_red_check_on_dotnet.py` and `tests/test_engine_stubbed_landing_on_dotnet.py`."""

from __future__ import annotations

import sys
import unittest
from unittest import mock

from agent_tools.delivery import engine_core, landing
from agent_tools.delivery.engine_core import Stop
from tests.engine_land_replay import (FINDINGS, H1, H2, H3, PASS, RED, SYNCED, LandReplay, document, fix_reply, merged,
                                      published, read, republished)
from tests.engine_look_support import HOLDER, edges_of, events_of
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs

JUDGED = ("renew", "prepare", "settled", "expect", "push", "pushed", "find-pull", "refresh", "opened", "probe", "gate",
          "lock", "fresh", "head", "recheck", "merge-pr", "merged", "merge-of", "red", "presync", "fix-unlock",
          "ci-fix", "ci-fixed", "ci-review")

STEPS = StepCoverage(PROCEDURES, ("land-attempt",), only=JUDGED)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


def red_read(verdict: str) -> tuple:
    return "red", verdict, {"verdict": verdict, "failing": ["Fixture Checks"], "behind": False}


FIXED = ("ci-fixed", "committed", {"verdict": "committed", "start_head": H1, "commit": H3, "notes": "n"})
FIX = [("probe", "clean"), RED, red_read("fix"), ("unrelated", "related"), ("fix-unlock", "released"),
       ("ci-fix", "done", fix_reply(H1, H3)),
       FIXED]
PRESYNC = [("probe", "behind"), RED, red_read("presync"), ("presync", "done"), SYNCED]


class Replayed(LandReplay):
    steps = STEPS


class RedCheckTest(Replayed):
    def test_review_findings_on_the_fix_stop_checks_fix_review(self):
        steps = [*published(), *FIX, ("ci-review", "findings", FINDINGS)]

        result = self.attempt(*steps)

        self.assertEqual(result.action, Stop("checks-fix-review", "owner-decision", "renew"))
        self.assertEqual(result.transitions[-1].outcome, "findings")
        self.assertEqual(self.sessions(*steps), [("ci-fix", 1), ("ci-review", 1)])
        holder = self.ledger([*published(), *FIX[:3]])
        forge = self.forge(None)
        self.assertEqual(self.command("land-attempt", "fix-unlock", holder)["verdict"], "released")
        self.assertEqual(forge.refs(), {})
        released = self.landed(("attempt", "checks-fix-review", {"items": [{"end": "checks-fix-review"}]}),
                               ("release", "checks-fix-review"))
        self.assertEqual(released.action, Stop("checks-fix-review", "owner-decision", "attempt"))

    def test_the_one_fix_per_delivery_holds_across_a_continue(self):
        first = [*published(), *FIX, ("ci-review", "pass", PASS), *republished(H3), ("probe", "clean"), RED,
                 red_read("checks")]
        again = [*published(), ("probe", "clean"), RED, red_read("checks")]
        self.enterContext(mock.patch.object(landing, "_is_behind", return_value=False))

        stopped = self.attempt(*first)

        self.assertEqual(stopped.action, Stop("checks", "owner-decision", "renew"))
        self.assertEqual(self.sessions(*first), [("ci-fix", 1), ("ci-review", 1)])
        reentered = engine_core.reentry(document("land-attempt"), HOLDER, events_of(first), None)
        self.assertEqual(reentered.step, "renew")  # a continue starts the attempt again at the stop's re-entry step
        holder = self.ledger([*published(), ("probe", "clean"), RED], earlier=first[:-1])
        self.assertNotEqual(self.current, self.earlier)  # the child it starts is another attempt than the stopped one
        self.assertEqual(self.command("land-attempt", "red", holder)["verdict"], "checks")

        continued = self.attempt(*again)

        self.assertEqual(edges_of(continued)[0], ("renew", "renewed"))
        self.assertEqual(continued.action, Stop("checks", "owner-decision", "renew"))
        self.assertEqual(self.sessions(*again), [])
        self.assertEqual(continued.transitions[-1].outcome, "checks")

    def test_a_red_check_at_a_head_behind_its_base_is_synced_before_the_lock(self):
        steps = [*published(), *PRESYNC, *republished(H2), *read(H2), *merged()]
        self.enterContext(mock.patch.object(landing, "_is_behind", return_value=True))
        holder = self.ledger([*published(), ("probe", "behind"), RED])

        self.assertEqual(self.command("land-attempt", "red", holder)["verdict"], "presync")
        result = self.attempt(*steps)

        edges = edges_of(result)
        self.assertIn(("red", "presync"), edges)
        self.assertLess(edges.index(("red", "presync")), min(i for i, (step, _) in enumerate(edges) if step == "lock"))
        self.assertEqual(self.sessions(*steps), [("presync", 1)])
        self.assertEqual(edges[-1], ("merged", "merged"))

    def test_a_third_presync_stops_sync_contention(self):
        again = [*PRESYNC, *republished(H2)]
        steps = [*published(), *again, *again, ("probe", "behind"), RED, red_read("presync")]
        self.enterContext(mock.patch.object(landing, "_is_behind", return_value=True))
        holder = self.ledger([*published(), ("probe", "behind"), RED])

        self.assertEqual(self.command("land-attempt", "red", holder)["verdict"], "presync")
        result = self.attempt(*steps)

        self.assertEqual(result.action, Stop("sync-contention", "retry", "renew"))
        self.assertEqual(edges_of(result)[-2:],
                         [("red", "presync"), ("presync", "exhausted")])
        self.assertEqual(self.sessions(*steps), [("presync", 1), ("presync", 2)])


if __name__ == "__main__":
    unittest.main()
