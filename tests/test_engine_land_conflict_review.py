"""Scenario tests for the land procedures' review of a conflict resolution and the wait on pending checks, each run as a
whole stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`). The module checks the coverage
of the `land-attempt` steps it judges (`JUDGED`) from its own runs, and its runs take their fixtures from its own
`FIXTURES`."""

from __future__ import annotations

import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_land_support import FINDINGS, PASS, Landing
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import RESOLVED, SYNCED, UPSTREAM_IMPLEMENTED, Scenario, committing
from tests.engine_stubbed_world import GREEN, REPO_ROOT, StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every run case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("renew", "prepare", "settled", "expect", "push", "pushed", "find-pull", "create", "opened", "probe", "gate",
          "lock", "fresh", "head", "recheck", "merge-pr", "merged", "resolve", "merge-of", "merge-review",
          "merge-fixes", "merge-fix", "merge-fixed", "merge-rereview", "pending")

STEPS = StepCoverage(PROCEDURES, ("land-attempt",), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


OTHER = [{"__typename": "CheckRun", "name": "Other", "status": "COMPLETED", "conclusion": "SUCCESS",
          "startedAt": "2026-11-06T10:00:00Z", "workflowName": "Other"}]


# A `gh` that answers as the fake forge's own (renamed beside it), then files the stop request of the delivery's root run once the
# forge has read the rollup of `{heads}` heads: the gate's poll on the head the landing's sync or its reviewed fix made.
REQUESTING_GH = """#!{python}
import json
import os
import subprocess
import sys

sys.path.insert(0, {source!r})
done = subprocess.run([{real!r}, *sys.argv[1:]])
state = json.load(open({state!r}, encoding="utf-8"))
if len(state["rollup_heads"]) >= {heads} and not os.path.exists({flag!r}):
    open({flag!r}, "w").close()
    from agent_tools.delivery import engine_ledger, engine_stop
    for directory in sorted(engine_ledger.runs_root().iterdir()):
        if (directory / "run.json").is_file() and "parent" not in json.loads((directory / "run.json").read_text("utf-8")):
            holder = engine_ledger.read_holder(directory)
            if holder is not None:
                engine_stop.write_request(directory, holder)
sys.exit(done.returncode)
"""


class ConflictTest(Landing):
    def request_at_head(self, run: StubbedRun, heads: int) -> None:
        """Make the run stop by request once the gate has read the rollup of `heads` distinct heads."""
        front = run.tmp / "pulls-bin" / "gh"  # the `gh` the host declaration names
        real = front.with_name("gh-forge")
        front.rename(real)
        front.write_text(REQUESTING_GH.format(
            python=sys.executable, source=str(REPO_ROOT / "python"), state=str(run.pulls_state),
            flag=str(run.tmp / "requested"), real=str(real), heads=heads), encoding="utf-8")
        front.chmod(0o755)

    def verified_runs(self, run: StubbedRun) -> int:
        """The visits of the verification's own `verified-tree run` steps over every run of the delivery."""
        return sum(1 for one in run.run_dirs() if (one / "events.jsonl").is_file() for e in run.events(one)
                   if e["event"] == "step_entered" and e["step"] in ("checks", "rerun"))

    def test_a_landing_sync_after_verification_clean_or_merge_fixed_merges_on_the_synced_heads_checks_with_no_stop(self):
        fixed = committing("fixture/fix.py", "FIX = 1\n", tests=["checks/check_greet.py"])
        for case, heads, run, until in (
                ("clean", 2, self.stubbed(advance_main=2, rollups=[GREEN], replies={"lock-sync": SYNCED}),
                 (("lock-sync", "done"), ("merge-of", "clean"), ("push", "ok"))),
                ("merge-fixed", 1, self.stubbed(advance_main=1, rollups=[GREEN], replies={
                    "implement": UPSTREAM_IMPLEMENTED, "resolve": RESOLVED, "merge-review": FINDINGS,
                    "merge-fix": fixed, "merge-rereview": PASS, "lock-sync": SYNCED}),
                 (("merge-of", "review"), ("merge-review", "findings"), ("merge-fixed", "committed"),
                  ("merge-rereview", "pass"), ("push", "ok")))):
            with self.subTest(case=case):
                self.request_at_head(run, heads)

                self.finish(run, "stopped-by-request", "retry")

                self.assert_in_order(self.walk(run), *until)
                verified = self.verified_runs(run)
                self.assertGreater(verified, 0)
                self.assertEqual(run.pulls()[0]["state"], "OPEN")

                self.finish(run, "done")

                walk = self.walk(run)
                self.assertEqual(walk[:2], [("renew", "renewed"), ("prepare", "synced")])
                self.assertEqual(sum(1 for step, _ in walk if step == "prepare"), 1)
                self.assert_in_order(walk, ("gate", "green"), ("lock", "held"), ("lock-sync", "done"),
                                     ("merge-of", "clean"), ("push", "ok"), ("gate", "green"), ("merged", "merged"))
                self.assertEqual(self.verified_runs(run), verified)
                self.assertEqual(run.pulls()[0]["state"], "MERGED")
                stops = [e for one in run.run_dirs() if (one / "events.jsonl").is_file()
                         for e in run.events(one) if e["event"] == "stop_reached"]
                self.assertEqual([e["stop"] for e in stops if e["need"] == "owner-decision"], [])

    def test_a_sync_fix_that_declines_every_finding_and_commits_nothing_is_re_reviewed(self):
        declined = {"reply": {"status": "done", "notes": "declined the one finding", "tests": [], "declines": [
            {"finding": "merge-review:1", "reason": "farewell('') is refused before it reaches line 2"}]},
            "same_head": {}}
        run = self.probe_conflict(**{"merge-review": FINDINGS, "merge-fix": declined, "merge-rereview": PASS})

        self.finish(run, "done")

        self.assert_in_order(self.walk(run), ("merge-fixed", "unchanged"), ("merge-rereview", "pass"))
        self.assertEqual(self.count(run, "merge-fix"), 1)

    def test_a_resolution_that_does_not_merge_the_base_stops_sync(self):
        run = self.probe_conflict(resolve={"reply": {"status": "done", "notes": "n", "tests": []}})

        self.finish(run, "sync", "owner-decision")

        self.assertEqual(self.walk(run)[-2:], [("resolve", "done"), ("merge-of", "none")])
        self.assertEqual(self.count(run, "resolve"), 1)


class PendingTest(Landing):
    def test_three_pending_waits_stop_checks_pending(self):
        run = self.stubbed(rollup=[])

        self.finish(run, "checks-pending", "retry")

        walk = self.walk(run)
        self.assertEqual(walk.count(("gate", "pending")), 3)
        self.assertNotIn("lock", {step for step, _ in walk})

    def test_a_pull_request_closed_between_two_attempts_stops_at_land_and_opens_no_other(self):
        run = self.stubbed(rollup=[])
        self.finish(run, "checks-pending", "retry")
        run.close_pull(run.pulls()[0]["number"])

        self.finish(run, "land", "owner-decision")

        self.assertIn(("find-pull", "closed"), self.walk(run))
        self.assertEqual(len(run.pulls()), 1)

    def test_a_passed_poll_naming_no_passing_check_counts_as_pending(self):
        run = self.stubbed(rollup=OTHER)

        self.finish(run, "checks-pending", "retry")

        self.assertIn(("gate", "pending"), self.walk(run))


if __name__ == "__main__":
    unittest.main()
