"""Branch test of the land procedures' release sweep: every stop after the lock was taken leaves no land lock of the
delivery. Each stop is replayed in this process.

`engine_core.replay` walks the shipped `land-attempt` and `land` procedures over prepared `entered` and `outcome` events
(`LandReplay` in `tests/engine_land_replay.py`) up to each stop: the action the core takes next, with the transitions it
took, is what the test reads. The module's coverage judges the `land-attempt` steps (`JUDGED`) from those transitions.
`landing release` (and `landing free` where the attempt freed the lock before its stop) runs here through `landing.main`
with the arguments the shipped step's own `in` list names, over a `LedgerMaker` ledger of the lock steps the attempt ran
and the fake forge (`ForgeWorld.answer_in_process`) with the land lock where the stop left it, so the lock of the
delivery is freed by the command itself and a lock another pull request took is left. The merge, policy, retake and
stolen-lock branches are also run with the real lock, merge-state and tally commands in
`tests/test_land_attempt_lock_steps_on_dotnet.py`; the route the engine's shell takes between the steps stays with the whole
stubbed deliveries of `tests/test_engine_land_lock_on_dotnet.py`, `tests/test_engine_land_lock_wait_on_dotnet.py` and
`tests/test_engine_stubbed_landing_on_dotnet.py`."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery import land_tally
from agent_tools.delivery.engine_core import Done, Stop
from tests.engine_land_replay import (FINDINGS, H1, H2, H3, REVIEW, SYNCED, LandReplay, fix_reply, lock_held, published,
                                      read, republished)
from tests.engine_look_support import edges_of
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.test_landing_on_dotnet import LOCK_REF

TIER = "fast"  # the shipped procedures are replayed in this process; no repository is built and no child runs

JUDGED = ("renew", "prepare", "settled", "expect", "push", "pushed", "find-pull", "refresh", "opened", "undraft", "probe",
          "gate", "main", "main-wait", "lock", "fresh", "head", "recheck", "merge-pr", "merged", "lock-wait", "relock", "retake", "merge-state",
          "policy", "sync-unlock", "resync-unlock", "resync", "lock-sync", "resolve-unlock", "resolve", "merge-of", "move-budget", "remerge", "merge-review",
          "merge-fixes", "merge-fix", "merge-fixed", "retake-unlock", "policy-unlock", "main-unlock")

STEPS = StepCoverage(PROCEDURES, ("land-attempt",), only=JUDGED)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


STOLEN = H2  # the head of pull request 8, which the forge has open and which holds the lock
GREEN = {"verdict": "green"}
HELD = [*published(), *read(), lock_held(H1)]  # the lock taken at the head the attempt published


class Replayed(LandReplay):
    steps = STEPS


def refused(state: str) -> list[tuple]:
    """A merge `merge-pr` could not make, the pull request read still open, and the merge state read."""
    return [("merge-pr", "failed"), ("merged", "open"), ("merge-state", state)]


def behind_again() -> list[tuple]:
    """A merge refused for being behind, the resync, and the attempt back at the merge at the resynced head h2."""
    return [*refused("behind"), ("resync-unlock", "released"), ("resync", "done"), SYNCED, *republished(H2), *read(H2), lock_held(H2),
            ("fresh", "clean"), ("head", "pushed"), ("recheck", "held")]


def scenarios() -> tuple:
    """Each stop and its need: the steps that reach it, and where the lock was. The lock steps carry the head the
    attempt held the lock at: the head it had published when it took the lock."""
    def cycle(head: str) -> list[tuple]:
        return [lock_held(head), ("fresh", "forced"), ("sync-unlock", "released"),
                ("lock-sync", "done"), SYNCED, *republished(H2), *read(H2)]

    quiet = [("fresh", "clean"), ("head", "pushed"), ("recheck", "held")]
    retaken = [("recheck", "retaken"), ("retake-unlock", "released"), ("retake", "green", GREEN), ("main", "green"),
               lock_held(H1), ("fresh", "clean"), ("head", "pushed")]
    conflicted = [lock_held(H1), ("fresh", "conflicted"), ("sync-unlock", "released"),
                  ("lock-sync", "conflicted"), ("resolve-unlock", "released"),
                  ("resolve", "done"), REVIEW, *FIXING_UNTESTED]
    third_sync = [*published(), *read(), *cycle(H1), *cycle(H2), lock_held(H2), ("fresh", "forced"),
                  ("sync-unlock", "released")]
    third_behind = [*HELD, *quiet, *behind_again(), *behind_again(), *refused("behind"),
                    ("resync-unlock", "released")]
    second_policy = [*HELD, *quiet, *refused("blocked"), ("policy-unlock", "released"), ("policy", "green", GREEN),
                     ("main", "green"), lock_held(H1), ("fresh", "clean"), ("head", "pushed"),
                     ("recheck", "held"), *refused("blocked")]
    second_retake = [*HELD, *quiet[:2], *retaken, ("recheck", "retaken")]
    lost_lock = [*HELD, *quiet[:2], ("recheck", "contended"), ("relock", "contended"), ("lock-wait", "spent")]
    moved = ("merge-of", "moved", {"verdict": "moved", "merge_commit": H2, "head": H2})
    again = [("move-budget", "again"), ("remerge", "done"), moved]
    third_move = [*published(), *read(), lock_held(H1), ("fresh", "forced"), ("sync-unlock", "released"),
                  ("lock-sync", "done"), moved, *again, *again, ("move-budget", "spent")]
    return (
        ("sync-contention", "retry", third_sync, H2),
        ("sync-contention", "retry", third_move, H1),
        ("merge", "owner-decision", third_behind, H2),
        ("merge", "owner-decision", second_policy, H1),
        ("land-contended", "retry", second_retake, H1),
        ("land-contended", "retry", lost_lock, STOLEN),
        ("sync-fix", "owner-decision", [*published(), *read(), *conflicted], None))


FIXING_UNTESTED = [("merge-review", "findings", FINDINGS), ("merge-fixes", "fix"),
                   ("merge-fix", "done", fix_reply(H2, H3, tests=[])),
                   ("merge-fixed", "untested", {"verdict": "untested", "commit": H3})]


class ReleaseSweepTest(Replayed):
    def test_every_stop_after_the_lock_was_taken_leaves_no_land_lock_of_this_delivery(self):
        for stop, need, steps, ref in scenarios():
            with self.subTest(stop=stop, steps=len(steps)):
                result = self.attempt(*steps)

                self.assertEqual(result.action, Stop(stop, need, "renew"))
                landed = self.landed(("attempt", stop, {"items": [{"end": stop}]}), ("release", stop))
                self.assertEqual(edges_of(landed)[-1], ("release", stop))
                held = {step[2]["lock"]["lock_sha"] for step in steps if step[0] == "lock" and step[1] == "held"}
                holder = self.ledger(steps)
                forge = self.forge(ref)
                answer = self.released(holder, stop)
                self.assertEqual(answer["verdict"], stop)
                self.assertTrue(land_tally.held_shas(holder))
                self.assertFalse(land_tally.held_shas(holder) & set(forge.refs().values()), forge.refs())
                self.assertEqual(held, land_tally.held_shas(holder))
                self.assertEqual(forge.refs().get(LOCK_REF), None if ref in held else ref)


class RedMainTest(Replayed):
    def test_a_red_main_holds_the_landing_before_the_lock_and_stops_main_red_with_nothing_to_free(self):
        red = ("main", "red", {"verdict": "red", "failing": ["Fixture Checks"], "commit": H3})
        steps = [*published(), ("probe", "clean"), ("gate", "green", {"verdict": "green", "head": H1}),
                 red, ("main-wait", "again"), red, ("main-wait", "again"), red, ("main-wait", "spent")]

        result = self.attempt(*steps)

        self.assertEqual(result.action, Stop("main-red", "retry", "renew"))
        self.assertEqual(edges_of(result)[-2:], [("main", "red"), ("main-wait", "spent")])
        self.assertNotIn("lock", {step for step, _ in edges_of(result)})
        landed = self.landed(("attempt", "main-red", {"items": [{"end": "main-red"}]}), ("release", "main-red"))
        self.assertEqual(edges_of(landed)[-1], ("release", "main-red"))
        holder = self.ledger(steps)
        forge = self.forge(None)
        self.assertEqual(self.released(holder, "main-red")["verdict"], "main-red")
        self.assertEqual(forge.refs(), {})

    def test_a_head_that_is_the_fix_of_a_red_main_goes_to_the_lock(self):
        fixing = ("main", "fixing", {"verdict": "fixing", "failing": ["Fixture Checks"], "commit": H3})
        result = self.attempt(*published(), ("probe", "clean"), ("gate", "green", {"verdict": "green", "head": H1}),
                              fixing, lock_held(H1))

        self.assertEqual(edges_of(result)[-2:], [("main", "fixing"), ("lock", "held")])

    def test_a_main_that_went_red_while_the_landing_waited_for_the_lock_frees_it_and_reads_main_again_before_the_lock(self):
        red = ("fresh", "red", {"verdict": "red", "failing": ["Fixture Checks"], "commit": H3})
        steps = [*published(), *read(), lock_held(H1), red, ("main-unlock", "released"), ("main-wait", "again"),
                 ("main", "green"), lock_held(H1), ("fresh", "clean"), ("head", "pushed"), ("recheck", "held"),
                 ("merge-pr", "ok"), ("merged", "merged")]

        result = self.attempt(*steps)

        self.assertEqual(result.action, Done())
        walk = edges_of(result)
        self.assert_in_order(walk, ("lock", "held"), ("fresh", "red"), ("main-unlock", "released"), ("main-wait", "again"),
                             ("main", "green"), ("lock", "held"), ("fresh", "clean"), ("merged", "merged"))

    def test_a_main_that_stays_red_under_the_lock_spends_the_waits_and_stops_main_red_with_the_lock_free(self):
        red = ("fresh", "red", {"verdict": "red", "failing": ["Fixture Checks"], "commit": H3})
        steps = [*published(), *read(), lock_held(H1), red, ("main-unlock", "released"), ("main-wait", "spent")]

        result = self.attempt(*steps)

        self.assertEqual(result.action, Stop("main-red", "retry", "renew"))
        holder = self.ledger(steps)
        forge = self.forge(None)
        self.assertEqual(self.released(holder, "main-red")["verdict"], "main-red")
        self.assertEqual(forge.refs(), {})


if __name__ == "__main__":
    unittest.main()
