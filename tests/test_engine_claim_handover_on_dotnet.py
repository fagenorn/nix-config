"""A run stopped for the owner's decision parks its claim, and a fresh run of the same sprint takes it over (issue 2059).

Each case runs `engine deliver` as a child process against a built fixture project and a fake tracker
(`tests/engine_stubbed_world.py`); the direct `forge-claim` calls are made against the same fake tracker, by the .NET tool
`AGENT_TOOLS_DOTNET` names (the `forge-claim` row is `dotnet`), as the engine's own claim children are.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import unittest

from agent_tools.claims import forge_markers
from agent_tools.delivery import engine_ledger
from agent_tools.system import siblings
from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_stubbed_world import IMPLEMENTED, StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ())
SPRINT = "a" * 16
OTHER_SPRINT = "b" * 16
HOST = socket.gethostname().split(".")[0]
STOP = "unreleased-lock"


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


class ClaimHandoverTest(Scenario):
    def forge_claim(self, run: StubbedRun, verb: str, holder: str, sprint: str | None, *extra: str) -> tuple[int, dict]:
        """One `forge-claim` call on the fake tracker, as a session of `sprint` (none when None)."""
        env = dict(run.env)
        env.pop("CONSOLE_SPRINT_ID", None)
        if sprint is not None:
            env["CONSOLE_SPRINT_ID"] = sprint
        argv = siblings.platform_argv("forge-claim", "dotnet", env)
        self.assertEqual(argv, [env["AGENT_TOOLS_DOTNET"], "forge-claim"])  # never `-m agent_tools.claims.forge_claim`
        done = subprocess.run(
            [*argv, verb, "--repo", run.fixture.slug,
             "--issue", str(run.issue), "--holder", holder, *extra],
            cwd=run.fixture.root, env=env, capture_output=True, text=True, timeout=300)
        self.assertEqual(len(done.stdout.splitlines()), 1, done.stdout + done.stderr)
        return done.returncode, json.loads(done.stdout)

    def live_claim(self, run: StubbedRun) -> forge_markers.Marker:
        claims = run.claims()
        self.assertEqual(len(claims), 1, claims)
        return claims[0]

    def move_aside(self, run: StubbedRun, root) -> None:
        """End the stopped run as a superseded one, which releases no claim, so the next deliver makes a new run."""
        engine_ledger.append_event(root, {"event": "stop_reached", "at": "2026-11-30T00:00:00Z",
                                          "step": run.events(root)[-1]["step"], "stop": "superseded",
                                          "need": "nothing"})

    def test_a_run_stopped_for_a_decision_hands_its_claim_to_a_fresh_run_and_an_old_program_acquire_of_the_same_sprint(self):
        run = self.stubbed(lock_release_fails=True, forge_clock=True, forge_clock_at="2026-11-06T10:00:00Z")
        run.env["CONSOLE_SPRINT_ID"] = SPRINT
        self.stopped(run, run.deliver(), STOP, "owner-decision")
        stopped_root = run.runs()[0]
        self.assertEqual(self.live_claim(run).fields["stopped"], STOP)

        code, other = self.forge_claim(run, "acquire", f"{HOST}/session-other", OTHER_SPRINT)
        self.assertEqual((code, other["verdict"], other["takeover"]), (3, "held_by", None))

        code, taken = self.forge_claim(run, "acquire", f"{HOST}/session-same", SPRINT)
        self.assertEqual((code, taken["verdict"]), (0, "acquired"), taken)
        self.assertEqual(taken["takeover"]["reason"], "handover")
        claim = self.live_claim(run)
        self.assertEqual(claim.fields["holder"], f"{HOST}/session-same")
        self.assertEqual(claim.fields["took"], str(taken["takeover"]["claim"]))
        self.assertNotIn("stopped", claim.fields)
        released = [m for m in self.released_claims(run) if m.comment_id == taken["takeover"]["claim"]]
        self.assertEqual([m.fields["released"] for m in released], ["handover"])

        code, parked = self.forge_claim(run, "park", f"{HOST}/session-same", SPRINT, "--stop", "plan-refused")
        self.assertEqual((code, parked["verdict"]), (0, "parked"), parked)
        self.assertEqual(self.live_claim(run).fields["stopped"], "plan-refused")
        code, renewed = self.forge_claim(run, "renew", f"{HOST}/session-same", SPRINT)
        self.assertEqual((code, renewed["verdict"]), (0, "renewed"))
        self.assertNotIn("stopped", self.live_claim(run).fields)
        self.forge_claim(run, "park", f"{HOST}/session-same", SPRINT, "--stop", "plan-refused")

        self.move_aside(run, stopped_root)
        run.answer("implement#2", {"reply": {**IMPLEMENTED["reply"], "status": "blocked"}})  # the fresh run stops early
        fresh = run.deliver()

        self.assertEqual(fresh.returncode, 3, fresh.stdout + fresh.stderr)
        fresh_runs = [one for one in run.run_dirs() if not one.name.startswith(".") and one != stopped_root
                      and (one / "events.jsonl").is_file()]
        handed = [e for one in fresh_runs for e in run.events(one) if e["event"] == "claim_handover"]
        self.assertEqual(len(handed), 1, fresh.stdout + fresh.stderr)
        self.assertEqual(handed[0]["holder"], f"{HOST}/session-same")
        held = self.live_claim(run).fields
        self.assertNotEqual(held["holder"], f"{HOST}/session-same")
        self.assertEqual(held["stopped"], run.line(fresh)["end"])  # the fresh run's own stop parks its claim in turn


if __name__ == "__main__":
    unittest.main()
