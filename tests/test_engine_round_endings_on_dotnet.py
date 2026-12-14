"""A builder round that ends other than at a bound has its loose edits saved as an `unfinished:` commit (ADR-delivery-032).

The case runs `engine deliver --plan outline` over the stubbed world (`tests/engine_stubbed_world.py`) with a stand-in
implementer that leaves loose edits in the lane worktree of the slice and exits with an error (`error-exit`: no
structured reply, no bound), then continues the run, and reads the worktree's git state and the launcher's log.
"""

from __future__ import annotations

import sys
import unittest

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


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


class RoundEndingsTest(OutlineScenario):
    def git(self, run, tree: str, *args: str) -> str:
        return run.world.git(tree, *args).strip()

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


if __name__ == "__main__":
    unittest.main()
