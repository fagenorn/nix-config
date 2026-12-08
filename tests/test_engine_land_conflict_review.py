"""Branch tests of the land procedures' review of a conflict resolution and the wait on pending checks. Each is replayed
in this process.

`engine_core.replay` walks the shipped `land-attempt` procedure over prepared `entered` and `outcome` events
(`LandReplay` in `tests/engine_land_replay.py`): the action the core takes next, with the transitions it took, is what
each test reads. The module's coverage judges the `land-attempt` steps (`JUDGED`) from those transitions. A step it
names is walked here and run at step level where its verdict decides the branch: `landing fixed`, `landing pending`,
`landing pull` and `landing checks` run here through `landing.main` with the arguments the shipped step's own `in` list
names, over a `LedgerMaker` ledger of the steps before them and the fake forge (`landing`'s other commands in
`tests/test_landing.py`: `merge-of` over a merge that is no merge of the base in `MergeOfTest`). The route the engine's
shell takes between the steps stays with the whole stubbed deliveries of `tests/test_engine_land_red_check_on_dotnet.py` and
`tests/test_engine_stubbed_landing_on_dotnet.py`."""

from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

from agent_tools.delivery import landing
from agent_tools.delivery.engine_core import RunCommand, Stop
from tests.engine_land_replay import (BASE, CONFLICTED, FIXING, H1, H2, PASS, RESOLVED, LandReplay, document, fix_reply,
                                      merged, published, pushed, read, republished)
from tests.engine_look_support import edges_of, step_argv
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.test_landing import CHECKS_VIEW, PULL_LIST

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs

JUDGED = ("renew", "prepare", "settled", "expect", "push", "pushed", "find-pull", "refresh", "opened", "probe", "gate",
          "lock", "fresh", "head", "recheck", "merge-pr", "merged", "resolve", "merge-of", "merge-review",
          "merge-fixes", "merge-fix", "merge-fixed", "merge-rereview", "pending", "create")

STEPS = StepCoverage(PROCEDURES, ("land-attempt",), only=JUDGED)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


OTHER = [{"__typename": "CheckRun", "name": "Other", "status": "COMPLETED", "conclusion": "SUCCESS",
          "startedAt": "2026-11-06T10:00:00Z", "workflowName": "Other"}]
PENDING = ("gate", "pending", {"verdict": "pending"})
DECLINES = [{"finding": "merge-review:1", "reason": "farewell('') is refused before it reaches line 2"}]
BRANCH = "issue-41-x"


class Replayed(LandReplay):
    steps = STEPS


class ConflictReviewTest(Replayed):
    def test_a_sync_fix_that_declines_every_finding_and_commits_nothing_is_re_reviewed(self):
        declined = fix_reply(H2, H2, tests=[], notes="declined the one finding", declines=DECLINES)
        fixing = [*published(), *CONFLICTED, *RESOLVED, *FIXING, ("merge-fix", "done", declined)]
        values = {f"merge-fix.{name}": value for name, value in declined.items()}

        values = {**values, "merge-of.head": H2}
        argv = step_argv(document("land-attempt"), "merge-fixed", {**BASE, "run.holder": "host-a/unused", **values})
        self.assertIn("--worktree-path", argv)  # the shipped step gives the check the worktree
        # the fast tier has no repository: the one-commit rule is pinned by `tests/test_landing.py`
        # (`FixedOneCommitTest`) and the route test `LandAttemptRouteTest` in `tests/test_engine_main_merge.py`
        with (mock.patch.object(landing, "_one_commit", return_value=True),
              mock.patch.object(landing, "_tip_is", return_value=True)):
            answer = self.command("land-attempt", "merge-fixed", self.ledger(fixing), **values)
        steps = [*fixing, ("merge-fixed", answer["verdict"], answer), ("merge-rereview", "pass", PASS),
                 *republished(H2), *read(H2), *merged()]

        self.assertEqual(answer, {"verdict": "unchanged"})
        result = self.attempt(*steps)

        edges = edges_of(result)
        self.assert_in_order(edges, ("merge-fixed", "unchanged"), ("merge-rereview", "pass"), ("lock", "held"),
                             ("merged", "merged"))
        self.assertEqual(self.count(steps, "merge-fix"), 1)
        self.assertEqual(self.sessions(*steps), [("resolve", 1), ("merge-review", 1), ("merge-fix", 1),
                                                 ("merge-rereview", 1)])
        self.assertEqual(dict(self.attempt(*steps[:steps.index(("merge-rereview", "pass", PASS))]).action.args)[
            "merge-fix.declines"], DECLINES)

    def test_a_resolution_that_does_not_merge_the_base_stops_sync(self):
        steps = [*published(), *CONFLICTED, ("resolve", "done"), ("merge-of", "none", {"verdict": "none"})]

        result = self.attempt(*steps)

        self.assertEqual(result.action, Stop("sync", "owner-decision", "renew"))
        self.assertEqual(edges_of(result)[-2:], [("resolve", "done"), ("merge-of", "none")])
        self.assertEqual(self.sessions(*steps), [("resolve", 1)])


class PendingTest(Replayed):
    def test_three_pending_waits_stop_checks_pending(self):
        steps, verdicts = [*published(), ("probe", "clean")], []
        for _ in range(5):  # the command runs on each prefix of the replay, and its verdict is the next transition
            steps.append(PENDING)
            answer = self.command("land-attempt", "pending", self.ledger(steps))
            verdicts.append(answer["verdict"])
            steps.append(("pending", answer["verdict"], answer))
            if answer["verdict"] == "spent":
                break

        result = self.attempt(*steps)

        self.assertEqual(verdicts, ["wait", "wait", "spent"])
        self.assertEqual(result.action, Stop("checks-pending", "retry", "renew"))
        edges = edges_of(result)
        self.assertEqual(edges.count(("gate", "pending")), 3)
        self.assertNotIn("lock", {step for step, _ in edges})

    def test_a_pull_request_closed_between_two_attempts_stops_at_land_and_opens_no_other(self):
        first = [*published(created=True), ("probe", "clean"), PENDING, ("pending", "wait"), PENDING, ("pending", "wait"), PENDING,
                 ("pending", "spent")]
        again = [("renew", "renewed"), ("prepare", "ready", published()[1][2]), ("settled", "unmerged"),
                 *pushed(H1)]
        forge = self.forge(None)
        forge.respond_json("gh", PULL_LIST, [])
        holder = self.ledger(again, earlier=first)  # the second attempt has opened nothing: only the first did

        answer = self.command("land-attempt", "find-pull", holder, **{"prepare.branch": BRANCH})
        second = [*again, ("find-pull", answer["verdict"], answer)]

        self.assertEqual(self.attempt(*first).action, Stop("checks-pending", "retry", "renew"))
        self.assertEqual(answer, {"verdict": "closed", "pr": 7})
        result = self.attempt(*second)
        self.assertEqual(result.action, Stop("land", "owner-decision", "renew"))
        self.assertEqual(edges_of(result)[-1], ("find-pull", "closed"))
        self.assertNotIn("create", {step for step, _ in edges_of(result)})
        self.assertEqual(self.sessions(*second), [])

    def test_a_passed_poll_naming_no_passing_check_counts_as_pending(self):
        forge = self.forge(None)
        forge.respond_json("gh", CHECKS_VIEW, {"headRefOid": H1, "statusCheckRollup": OTHER})
        declared = {"bindings": {"vcs": {"merge": {"required_checks": ["Fixture Checks"]}}}}
        self.enterContext(mock.patch.object(landing, "_resolve", return_value=declared))
        self.enterContext(mock.patch.object(landing, "CHECK_BOUND_SECONDS", 0))
        self.enterContext(mock.patch.object(landing, "LOCK_BOUND", 0))  # `landing.main` sets both from the variable
        self.enterContext(mock.patch.dict(os.environ, {"LANDING_BOUND_SECONDS": "0"}))

        answer = self.command("land-attempt", "gate", "host-a/unused")

        self.assertEqual(answer["verdict"], "pending")
        result = self.attempt(*published(), ("probe", "clean"), ("gate", answer["verdict"], answer))
        self.assertIsInstance(result.action, RunCommand)
        self.assertEqual(result.action.step, "pending")
        self.assertEqual(edges_of(result)[-1], ("gate", "pending"))


if __name__ == "__main__":
    unittest.main()
