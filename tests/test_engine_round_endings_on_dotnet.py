"""A builder round that ends other than at a bound has its loose edits saved as an `unfinished:` commit (ADR-delivery-032).

The case runs `engine deliver --plan outline` over the stubbed world (`tests/engine_stubbed_world.py`) with a stand-in
implementer that leaves loose edits in the lane worktree of the slice and exits with an error (`error-exit`: no
structured reply, no bound), then continues the run, and reads the worktree's git state and the launcher's log.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

from tests.engine_fixture import AdoptedFixtures
from tests.engine_outline_scenario import OutlineScenario
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_stubbed_world import IMPLEMENTED
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # the case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ())
ERRORED = {"reply": IMPLEMENTED["reply"], "result": "error"}
EDITED = "# Fixture\n\nEdited by the errored session.\n"
DENIED = {"reply": IMPLEMENTED["reply"], "result": "denied-bare"}
PAUSED = "# Fixture\n\nEdited by the paused session.\n"


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


class RoundEndingsTest(OutlineScenario):
    def git(self, run, tree: str, *args: str) -> str:
        return run.world.git(tree, *args).strip()

    def paused(self, run, files: dict[str, str]) -> subprocess.CompletedProcess:
        """Start `engine deliver --plan outline`; once the build#1 stub is asleep, write `files` into that launch's
        worktree, run the real `engine stop` CLI and wait for the engine to end. Returns the engine's own result."""
        engine = subprocess.Popen(run._engine_argv(None, plan="outline"), cwd=run.fixture.root, env=run.env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(run.end_started)
        self.addCleanup(engine.kill)
        deadline = time.monotonic() + 240
        while not run.asleep("build#1"):
            self.assertIsNone(engine.poll(), "the engine ended before the build session slept")
            self.assertLess(time.monotonic(), deadline, "the build session did not fall asleep")
            time.sleep(0.05)
        tree = Path(self.launched(run, "build")[0]["cwd"])
        for path, text in files.items():
            (tree / path).parent.mkdir(parents=True, exist_ok=True)
            (tree / path).write_text(text, encoding="utf-8")
        request = subprocess.run([sys.executable, "-m", "agent_tools.delivery.engine", "stop", str(run.issue)],
                                 cwd=run.fixture.root, env=run.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(request.returncode, 0, request.stdout + request.stderr)
        out, err = engine.communicate(timeout=240)
        return subprocess.CompletedProcess(engine.args, engine.returncode, out, err)

    def test_a_builder_session_that_exits_with_an_error_has_its_edits_saved_and_the_continued_round_starts_clean_on_them(self):
        loose = {"files": {"fixture/new.txt": "NEW\n", "README.md": EDITED}, "config": {}}
        run = self.outlined({"build#1": {**ERRORED, "loose": loose}, "build#2": ERRORED}, reads=True)

        first = run.deliver(plan="outline")
        self.assertEqual(first.returncode, 1, first.stdout + first.stderr)
        launches = self.launched(run, "build")
        self.assertEqual(len(launches), 1)
        tree = launches[0]["cwd"]
        head = self.git(run, tree, "rev-parse", "HEAD")
        self.assertNotEqual(head, launches[0]["head"])
        self.assertEqual(self.git(run, tree, "rev-parse", "HEAD~1"), launches[0]["head"])
        self.assertTrue(self.git(run, tree, "log", "-1", "--format=%s").startswith("unfinished: build visit 1 cut at error-exit "))
        self.assertEqual(self.git(run, tree, "show", "--name-only", "--format=", "HEAD").splitlines(),
                         ["README.md", "fixture/new.txt"])
        self.assertEqual(self.git(run, tree, "status", "--porcelain", "--untracked-files=all"), "")

        run.deliver(plan="outline")

        launches = self.launched(run, "build")
        self.assertEqual(launches[1]["head"], head)
        self.assertEqual(launches[1]["status"], "")
        self.assertEqual(self.git(run, tree, "log", "--format=%s").count("unfinished:"), 1)

    def test_a_returned_stop_is_not_recorded_when_the_save_before_it_fails_and_the_edits_stay(self):
        failing = shutil.which("false")
        self.assertIsNotNone(failing)
        loose = {"files": {"README.md": EDITED}, "config": {"commit.gpgsign": "true", "gpg.program": failing}}
        run = self.stubbed(replies={"implement#1": {**DENIED, "loose": loose}, "implement#2": DENIED})

        done = run.deliver()

        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        tree = self.launched(run, "implement")[0]["cwd"]
        self.assertEqual(Path(tree, "README.md").read_text("utf-8"), EDITED)
        stops = [event["stop"] for each in run.run_dirs() for event in run.events(each) if event["event"] == "stop_reached"]
        self.assertEqual(set(stops), {"engine-fault"})

    def test_a_paused_round_has_its_edits_saved_and_the_continued_round_starts_clean_on_them(self):
        run = self.outlined({"build#1": {"reply": IMPLEMENTED["reply"], "sleep": 120}, "build#2": ERRORED}, reads=True)

        first = self.paused(run, {"fixture/new.txt": "NEW\n", "README.md": PAUSED})

        self.assertEqual((first.returncode, json.loads(first.stdout)["end"]), (3, "stopped-by-request"),
                         first.stdout + first.stderr)
        launches = self.launched(run, "build")
        self.assertEqual(len(launches), 1)
        tree = launches[0]["cwd"]
        head = self.git(run, tree, "rev-parse", "HEAD")
        self.assertEqual(self.git(run, tree, "rev-parse", "HEAD~1"), launches[0]["head"])
        self.assertTrue(self.git(run, tree, "log", "-1", "--format=%s").startswith(
            "unfinished: build visit 1 cut at stopped-by-request "))
        self.assertEqual(self.git(run, tree, "show", "--name-only", "--format=", "HEAD").splitlines(),
                         ["README.md", "fixture/new.txt"])
        self.assertEqual(self.git(run, tree, "status", "--porcelain", "--untracked-files=all"), "")

        run.deliver(plan="outline")

        launches = self.launched(run, "build")
        self.assertEqual(launches[1]["head"], head)
        self.assertEqual(launches[1]["status"], "")
        self.assertEqual(self.git(run, tree, "log", "--format=%s").count("unfinished:"), 1)


if __name__ == "__main__":
    unittest.main()
