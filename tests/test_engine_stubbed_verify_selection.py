"""Scenario tests for the checks verify selects and the verification a continue skips, each run as a whole stubbed
`engine deliver` on the fixture project (`tests/engine_stubbed_world.py`). The module checks the coverage of the
`verify` steps it judges (`JUDGED`)."""

from __future__ import annotations

import json
import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES, keeping_the_run, stopping_after_verify
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import RED, Scenario
from tests.engine_stubbed_world import GREEN
from tests.engine_verify_fixtures import implementing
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


JUDGED = ("preflight", "checks", "round")
STEPS = StepCoverage(PROCEDURES, ("verify",), only=JUDGED)


class VerifyTest(Scenario):
    def test_before_a_pull_request_verify_runs_lint_and_the_touched_checks_and_records_the_selection_and_slot_seconds(self):
        greet = 'def greet(name: str) -> str:\n    return "Hello, " + name + "."\n'
        run = self.stubbed(before_pull_request=True,
                           replies={"implement": implementing("fixture/greet.py", greet)})

        self.finish(run, "done")

        verify = self.child(run, "verify")
        event = next(e for e in run.events(verify) if e["event"] == "result_stored" and e["step"] == "checks")
        checks = json.loads((verify / event["result"]).read_text("utf-8"))
        self.assertEqual(checks["verdict"], "passed")
        self.assertEqual([(r["id"], r["status"]) for r in checks["results"]],
                         [("lint", "pass"), ("test-touched", "pass")])
        self.assertEqual(checks["results"][1]["selection"],
                         {"base": "origin/main", "changed": ["fixture/greet.py"], "full": False,
                          "full_because": [], "selected": ["checks/check_greet.py"]})
        for result in checks["results"]:
            for member in ("waited_seconds", "held_seconds"):
                self.assertNotIsInstance(result[member], bool)
                self.assertIsInstance(result[member], (int, float))
                self.assertGreaterEqual(result[member], 0)
        self.assertEqual(len(run.slot_history()), 2)

    def test_a_continued_run_after_a_clean_sync_that_changes_none_of_the_pull_requests_files_runs_no_verification(self):
        run = self.stubbed(before_pull_request=True)
        procedures = stopping_after_verify(run.tmp)
        self.stopped(run, run.deliver(procedures), "verified", "owner-decision")
        first = self.stored(self.child(run, "verify"), "checks")
        self.assertEqual(first["verdict"], "passed")
        held = len(run.slot_history())
        root = run.fixture.root
        (root / "README.md").write_text((root / "README.md").read_text("utf-8") + "more\n", "utf-8")
        run.world.git(root, "commit", "-qam", "unrelated")
        run.world.git(root, "push", "-q", "origin", "main")
        run.world.git(run.worktree_path, "fetch", "-q", "origin")
        run.world.git(run.worktree_path, "merge", "-q", "--no-edit", "origin/main")

        done = run.deliver(procedures)

        self.stopped(run, done, "verified", "owner-decision")
        self.assertEqual(len(run.runs()), 1)
        self.assertEqual([e["event"] for e in run.events(run.runs()[0])].count("run_continued"), 1)
        second = self.stored(self.child(run, "verify", last=True), "checks")
        self.assertEqual(second["verdict"], "passed")
        self.assertEqual(second["synced_since"], first["head"])
        self.assertEqual([r["status"] for r in second["results"]], ["skipped", "skipped"])
        self.assertEqual(len(run.slot_history()), held)

    def test_a_continued_run_that_skips_verification_after_a_clean_sync_still_lands(self):
        run = self.stubbed(before_pull_request=True, rollup=RED)
        procedures = keeping_the_run(run.tmp)
        self.stopped(run, run.deliver(procedures), "checks-fix", "owner-decision")
        held = len(run.slot_history())
        state = json.loads(run.pulls_state.read_text("utf-8"))
        state["rollup"] = GREEN
        run.pulls_state.write_text(json.dumps(state), encoding="utf-8")
        root = run.fixture.root
        (root / "README.md").write_text((root / "README.md").read_text("utf-8") + "more\n", "utf-8")
        run.world.git(root, "commit", "-qam", "unrelated")
        run.world.git(root, "push", "-q", "origin", "main")
        run.world.git(run.worktree_path, "fetch", "-q", "origin")
        run.world.git(run.worktree_path, "merge", "-q", "--no-edit", "origin/main")

        done = run.deliver(procedures)

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        skipped = self.stored(self.child(run, "verify", last=True), "checks")
        self.assertEqual([r["status"] for r in skipped["results"]], ["skipped", "skipped"])
        self.assertEqual(len(run.slot_history()), held)
        self.assertEqual([p["state"] for p in run.pulls()], ["MERGED"])


if __name__ == "__main__":
    unittest.main()
