"""Branch tests of the land procedures' conflict resolution outside the lock and the review of what a resolution merged.
Each is replayed in this process.

`engine_core.replay` walks the shipped `land-attempt` procedure over prepared `entered` and `outcome` events
(`LandReplay` in `tests/engine_land_replay.py`): the action the core takes next, with the transitions it took, is what
each test reads. The module's coverage judges the `land-attempt` steps (`JUDGED`) from those transitions. A step it
names is walked here and run at step level where its verdict decides the branch: `landing free`, `landing sync-fixes`
and `landing fixed` run here through `landing.main` with the arguments the shipped step's own `in` list names, over a
`LedgerMaker` ledger of the steps before them and the fake forge (`landing`'s other commands in `tests/test_landing.py`:
`merge-of` over a conflicted merge in `MergeOfTest`, `probe` in `ProbeTest`). What a stubbed resolver wrote to the
integration branch is no behaviour of the procedure and is not asserted. The route the engine's shell takes between the
steps stays with the whole stubbed deliveries of `tests/test_engine_land_red_check_on_dotnet.py` and
`tests/test_engine_stubbed_landing_on_dotnet.py`."""

from __future__ import annotations

import sys
import unittest
from unittest import mock

from agent_tools.delivery import landing
from agent_tools.delivery.engine_core import StartSession, Stop
from tests.engine_land_replay import (BASE, CONFLICTED, FINDINGS, FIXING, H1, H2, H3, PASS, RESOLVED, LandReplay,
                                      document, fix_reply, lock_held, merged, published, read, republished)
from tests.engine_look_support import edges_of, step_argv
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.test_landing import CHECKS_VIEW

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs

JUDGED = ("renew", "prepare", "settled", "expect", "push", "pushed", "find-pull", "refresh", "opened", "probe", "gate",
          "lock", "fresh", "head", "recheck", "merge-pr", "merged", "lock-sync", "resolve-unlock", "resolve",
          "merge-of", "merge-review", "merge-fixes", "merge-fix", "merge-fixed", "merge-rereview")

STEPS = StepCoverage(PROCEDURES, ("land-attempt",), only=JUDGED)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)



class Replayed(LandReplay):
    steps = STEPS

    def merge_fixed(self, steps: list, **reply) -> dict:
        """`landing fixed` at step `merge-fixed` over the reply of the `merge-fix` session in `steps`."""
        values = {f"merge-fix.{name}": value for name, value in {**fix_reply(H2, H3), **reply}.items()}
        values = {**values, "merge-of.head": H2}
        argv = step_argv(document("land-attempt"), "merge-fixed", {**BASE, "run.holder": "host-a/unused", **values})
        self.assertIn("--worktree-path", argv)  # the shipped step gives the check the worktree
        # the fast tier has no repository: the one-commit rule is pinned by `tests/test_landing.py:2524-2550`
        # (`FixedOneCommitTest`) and the route test `LandAttemptRouteTest` in `tests/test_engine_main_merge.py`
        with (mock.patch.object(landing, "_one_commit", return_value=True),
              mock.patch.object(landing, "_tip_is", return_value=True)):
            return self.command("land-attempt", "merge-fixed", self.ledger(steps), **values)

    def conflicted(self, *after: tuple) -> list[tuple]:
        return [*published(), *CONFLICTED, *RESOLVED, *after]


class ConflictTest(Replayed):
    def test_a_conflict_the_probe_finds_is_resolved_before_the_lock_reviewed_relocked_and_merged(self):
        steps = self.conflicted(("merge-review", "pass", PASS), *republished(H2), *read(H2), *merged())

        result = self.attempt(*steps)

        edges = edges_of(result)
        self.assertIn(("probe", "conflicted"), edges)
        self.assertLess(edges.index(("probe", "conflicted")), min(i for i, (step, _) in enumerate(edges)
                                                                  if step == "lock"))
        self.assert_in_order(edges, ("resolve", "done"), ("merge-of", "review"), ("merge-review", "pass"),
                             ("lock", "held"), ("merge-pr", "ok"))
        self.assertNotIn("lock-sync", {step for step, _ in edges})
        self.assertEqual(self.sessions(*steps), [("resolve", 1), ("merge-review", 1)])
        self.assertEqual(edges[-1], ("merged", "merged"))

    def test_a_conflict_at_the_lock_is_aborted_released_resolved_outside_it_and_relocked(self):
        held = [*published(), *read(), ("lock", "held"), ("fresh", "conflicted"), ("sync-unlock", "released"),
                ("lock-sync", "conflicted"), ("resolve-unlock", "released")]
        steps = [*held, *RESOLVED, ("merge-review", "pass", PASS), *republished(H2), *read(H2), *merged()]
        forge = self.forge(H1)
        ran = [*published(), *read(), lock_held(H1)]

        freed = self.command("land-attempt", "resolve-unlock", self.ledger(ran))

        self.assertEqual(freed["verdict"], "released")
        self.assertEqual(forge.refs(), {})
        result = self.attempt(*steps)

        self.assert_in_order(edges_of(result), ("lock", "held"), ("sync-unlock", "released"),
                             ("lock-sync", "conflicted"), ("resolve-unlock", "released"), ("resolve", "done"), ("lock", "held"))
        self.assertEqual(self.sessions(*steps), [("lock-sync", 1), ("resolve", 1), ("merge-review", 1)])
        self.assertEqual(edges_of(result)[-1], ("merged", "merged"))

    def test_a_second_review_finding_stops_sync_review_after_the_one_fix(self):
        fix = fix_reply(H2, H3)
        ran = self.conflicted(("merge-review", "findings", FINDINGS))
        answer = self.merge_fixed([*ran, ("merge-fix", "done", fix)])
        committed = ("merge-fixed", answer["verdict"], answer)
        steps = self.conflicted(*FIXING, ("merge-fix", "done", fix), committed,
                                ("merge-rereview", "findings", FINDINGS))

        self.assertEqual(self.command("land-attempt", "merge-fixes", self.ledger(ran))["verdict"], "fix")
        self.assertEqual(answer, {"verdict": "committed"})
        self.assertEqual(self.command("land-attempt", "merge-fixes", self.ledger([*ran, ("merge-fix", "done", fix)])
                                      )["verdict"], "spent")
        result = self.attempt(*steps)

        self.assertEqual(result.action, Stop("sync-review", "owner-decision", "renew"))
        self.assertEqual(edges_of(result)[-2:], [("merge-fixed", "committed"), ("merge-rereview", "findings")])
        self.assertEqual(self.count(steps, "merge-fix"), 1)

    def test_a_sync_fix_that_records_no_test_stops_sync_fix_and_keeps_its_commit_unpushed(self):
        untested = fix_reply(H2, H3, tests=[])
        ran = self.conflicted(*FIXING[:1], ("merge-fix", "done", untested))
        answer = self.merge_fixed(ran, tests=[])
        steps = self.conflicted(*FIXING, ("merge-fix", "done", untested), ("merge-fixed", answer["verdict"], answer))

        self.assertEqual(answer, {"verdict": "untested"})
        result = self.attempt(*steps)

        self.assertEqual(result.action, Stop("sync-fix", "owner-decision", "renew"))
        edges = edges_of(result)
        self.assertEqual(edges[-1], ("merge-fixed", "untested"))
        self.assertEqual(self.count(steps, "merge-fix"), 1)
        self.assertNotIn("push", {step for step, _ in edges[edges.index(("merge-fix", "done")):]})

    def test_a_gate_reading_a_conflicting_pull_request_goes_to_presync_without_waiting(self):
        forge = self.forge(None)
        forge.respond_json("gh", CHECKS_VIEW, {"headRefOid": H1, "mergeable": "CONFLICTING", "statusCheckRollup": []})
        sleeping = self.enterContext(mock.patch.object(landing, "sleep", side_effect=AssertionError("slept")))

        answer = self.command("land-attempt", "gate", "host-a/unused")

        self.assertEqual(answer, {"verdict": "conflicted"})
        sleeping.assert_not_called()
        self.assertEqual(sum(argv == CHECKS_VIEW for argv in forge.argvs("gh")), 1)
        result = self.attempt(*published(), ("probe", "clean"), ("gate", answer["verdict"], answer))
        self.assertIsInstance(result.action, StartSession)
        self.assertEqual((result.action.step, result.action.visit), ("presync", 1))
        self.assertEqual(edges_of(result)[-1], ("gate", "conflicted"))

    def test_a_gate_reading_no_check_run_while_mergeability_is_unknown_goes_to_presync_after_the_grace(self):
        now = [1000.0]
        slept = []

        def sleep(seconds: float) -> None:
            slept.append(seconds)
            now[0] += seconds

        clock = (mock.patch.object(landing, "sleep", sleep), mock.patch.object(landing, "monotonic", lambda: now[0]))
        for mergeable, verdict in (("UNKNOWN", "conflicted"), ("MERGEABLE", "pending")):
            with self.subTest(mergeable):
                forge = self.forge(None)
                forge.respond_json("gh", CHECKS_VIEW, {"headRefOid": H1, "mergeable": mergeable,
                                                           "statusCheckRollup": []})
                slept.clear()
                now[0] = 1000.0
                with clock[0], clock[1]:
                    answer = self.command("land-attempt", "gate", "host-a/unused")
                reads = sum(argv == CHECKS_VIEW for argv in forge.argvs("gh"))
                self.assertEqual(answer, {"verdict": verdict})
                if verdict == "pending":
                    self.assertGreaterEqual(sum(slept), landing.CHECK_BOUND_SECONDS)
                    continue
                self.assertEqual(reads, landing.NO_RUN_GRACE_SECONDS // landing.CHECK_POLL_SECONDS + 1)
                self.assertEqual(slept, [landing.CHECK_POLL_SECONDS] * (reads - 1))
                self.assertLess(sum(slept), landing.CHECK_BOUND_SECONDS)
                result = self.attempt(*published(), ("probe", "clean"), ("gate", answer["verdict"], answer))
                self.assertIsInstance(result.action, StartSession)
                self.assertEqual((result.action.step, result.action.visit), ("presync", 1))


if __name__ == "__main__":
    unittest.main()
