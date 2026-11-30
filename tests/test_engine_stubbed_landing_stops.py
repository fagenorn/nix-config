"""Scenario tests for the stops of the landing of the shipped `deliver` procedure, each run as a whole stubbed `engine
deliver` on the fixture project (`tests/engine_stubbed_world.py`). The module checks the coverage of the `land` steps it
judges (`JUDGED`)."""

from __future__ import annotations

import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_land_support import Landing as WalkedLanding
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import RED, SYNCED, Landing, Scenario
from tests.engine_stubbed_world import GREEN, REPO_ROOT, StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


JUDGED = ("attempt", "release")
STEPS = StepCoverage(PROCEDURES, ("land",), only=JUDGED)

UNNAMED = [{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS"}]


class LandStopTest(Landing):
    def test_a_head_that_moves_after_the_check_poll_stops_head_moved_and_merges_nothing(self):
        run = self.stubbed( forge_events=("move-head",))

        self.finish(run, "head-moved", "owner-decision")

        transitions = self.land_transitions(run)
        for edge in (("gate", "green"), ("lock", "no-pull"), ("head", "head-moved")):
            self.assertIn(edge, transitions)
        self.assertIn(("release", "head-moved"), self.release_transitions(run))
        self.assertEqual(run.lock_refs(), {})
        self.assertEqual([p["state"] for p in run.pulls()], ["OPEN"])
        self.assertFalse({"recheck", "merge-pr"} & self.entered(run))

    def test_a_red_required_check_with_no_fix_answer_stops_checks_fix_with_the_lock_free(self):
        run = self.stubbed( rollup=RED)

        self.finish(run, "checks-fix", "owner-decision")

        self.assertIn(("gate", "red"), self.land_transitions(run))
        self.assertIn(("red", "fix"), self.land_transitions(run))
        self.assertIn(("release", "checks-fix"), self.release_transitions(run))
        self.assertEqual(run.lock_refs(), {})
        self.assertEqual([p["state"] for p in run.pulls()], ["OPEN"])

    def test_a_lock_taken_by_another_pull_request_stops_land_contended(self):
        run = self.stubbed(forge_events=("steal-lock",))

        self.finish(run, "land-contended", "retry")

        transitions = self.land_transitions(run)
        self.assertIn(("lock", "contended"), transitions)
        self.assertIn(("lock-wait", "again"), transitions)
        self.assertEqual([o for s, o in transitions if s == "lock-wait"][-1], "spent")
        self.assertIn(("release", "land-contended"), self.release_transitions(run))
        self.assertEqual(run.pulls()[0]["state"], "OPEN")
        self.assertNotIn("merge-pr", self.entered(run))
        self.assertEqual(run.lock_refs(), {"refs/agent-locks/land/main": run.stolen_sha})

    def test_a_failed_release_stops_unreleased_lock(self):
        run = self.stubbed(lock_release_fails=True)

        self.finish(run, "unreleased-lock", "owner-decision")

        self.assertIn(("release", "unreleased"), self.release_transitions(run))
        self.assertEqual(run.pulls()[0]["state"], "MERGED")
        self.assertEqual(run.lock_refs(), {"refs/agent-locks/land/main": self.prepared_head(run)})

    def test_an_unreadable_rollup_stops_land_with_the_lock_released(self):
        run = self.stubbed(rollup=UNNAMED)

        self.finish(run, "land", "owner-decision")

        self.assertIn(("gate", "error"), self.land_transitions(run))
        self.assertIn(("release", "land"), self.release_transitions(run))
        self.assertEqual(run.lock_refs(), {})


# A `gh` that answers as the fake forge's own (renamed beside it), then files the stop request of the delivery's root run once the forge has
# read the rollup of a second head: the poll of the gate on the head the landing's own sync pushed.
REQUESTING_GH = """#!{python}
import json
import os
import subprocess
import sys

sys.path.insert(0, {source!r})
done = subprocess.run([{real!r}, *sys.argv[1:]])
state = json.load(open({state!r}, encoding="utf-8"))
if len(state["rollup_heads"]) >= 2 and not os.path.exists({flag!r}):
    open({flag!r}, "w").close()
    from agent_tools.delivery import engine_ledger, engine_stop
    for directory in sorted(engine_ledger.runs_root().iterdir()):
        if (directory / "run.json").is_file() and "parent" not in json.loads((directory / "run.json").read_text("utf-8")):
            holder = engine_ledger.read_holder(directory)
            if holder is not None:
                engine_stop.write_request(directory, holder)
sys.exit(done.returncode)
"""


class LandingStopsTest(WalkedLanding):
    def request_at_the_synced_head(self, run: StubbedRun) -> None:
        """Make the run stop by request at the gate's read of the head its landing sync pushed."""
        front = run.tmp / "pulls-bin" / "gh"  # the `gh` the host declaration names
        real = front.with_name("gh-forge")
        front.rename(real)
        front.write_text(REQUESTING_GH.format(
            python=sys.executable, source=str(REPO_ROOT / "python"), state=str(run.pulls_state),
            flag=str(run.tmp / "requested"), real=str(real)), encoding="utf-8")
        front.chmod(0o755)

    def verified_runs(self, run: StubbedRun) -> int:
        """The visits of the verification's own `verified-tree run` steps over every run of the delivery."""
        return sum(1 for one in run.run_dirs() if (one / "events.jsonl").is_file() for e in run.events(one)
                   if e["event"] == "step_entered" and e["step"] in ("checks", "rerun"))

    def test_a_run_stopped_at_the_gate_after_its_own_sync_continues_and_merges_on_the_synced_heads_checks(self):
        run = self.stubbed(advance_main=1, rollups=[GREEN], replies={"lock-sync": SYNCED})
        self.request_at_the_synced_head(run)

        self.finish(run, "stopped-by-request", "retry")

        self.assert_in_order(self.walk(run), ("gate", "green"), ("lock", "held"), ("fresh", "forced"),
                             ("lock-sync", "done"), ("merge-of", "clean"), ("push", "ok"))
        verified = self.verified_runs(run)
        self.assertGreater(verified, 0)
        self.assertEqual(run.pulls()[0]["state"], "OPEN")

        self.finish(run, "done")

        self.assertEqual(run.transitions(self.attempt(run))[:2], [("renew", "renewed"), ("prepare", "synced")])
        self.assertIn(("gate", "green"), self.walk(run))
        self.assertEqual(self.verified_runs(run), verified)
        self.assertEqual(run.pulls()[0]["state"], "MERGED")
        stops = [e["stop"] for one in run.run_dirs() if (one / "events.jsonl").is_file()
                 for e in run.events(one) if e["event"] == "stop_reached"]
        self.assertNotIn("land", stops)


if __name__ == "__main__":
    unittest.main()
