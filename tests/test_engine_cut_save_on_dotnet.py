"""A session cut at its bound has its loose edits saved by the engine as an `unfinished:` commit (ADR-delivery-032).

The cases run `engine deliver --plan outline` over the stubbed world (`tests/engine_stubbed_world.py`) with a stand-in
implementer that leaves loose edits in the lane worktree of the slice and ends at its bound (`max-budget`), and read
the worktree's git state, the launcher's log and the stored results.
"""

from __future__ import annotations

import json
import shutil
import sys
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
CUT = {"reply": IMPLEMENTED["reply"], "result": "max-budget"}
EDITED = "# Fixture\n\nEdited by the cut session.\n"


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def cut(files: dict[str, str], **config: str) -> dict:
    """An implementer entry that leaves `files` loose in its worktree (after setting `config`) and ends at its bound."""
    return {**CUT, "loose": {"files": files, "config": config}}


class CutSaveTest(OutlineScenario):
    def git(self, run, tree: str, *args: str) -> str:
        return run.world.git(tree, *args).strip()

    def results(self, run) -> dict:
        slice_run = self.named(run, "outline-slice")[0]
        return {path.name: json.loads(path.read_text("utf-8")) for path in sorted((slice_run / "results").glob("build.*.json"))}

    def test_a_cut_builders_edits_are_committed_unfinished_and_the_next_session_starts_clean_on_them(self):
        run = self.outlined({"build#1": cut({"fixture/new.txt": "NEW\n", "README.md": EDITED}), "build#2": CUT},
                            reads=True)

        self.finish(run, "split-slice", "owner-decision")

        first, second = self.launched(run, "build")
        tree = first["cwd"]
        head = self.git(run, tree, "rev-parse", "HEAD")
        self.assertNotEqual(head, first["head"])
        self.assertEqual(second["head"], head)
        self.assertEqual(second["status"], "")
        self.assertEqual(self.git(run, tree, "rev-parse", "HEAD~1"), first["head"])
        subjects = self.git(run, tree, "log", "--format=%s").splitlines()
        self.assertEqual([s for s in subjects if s.startswith("unfinished:")], [subjects[0]])
        self.assertTrue(self.git(run, tree, "log", "-1", "--format=%s").startswith("unfinished: build visit 1 cut at "))
        self.assertEqual(self.git(run, tree, "show", "--name-only", "--format=", "HEAD").splitlines(),
                         ["README.md", "fixture/new.txt"])
        self.assertEqual(self.git(run, tree, "status", "--porcelain"), "")
        self.assertEqual(self.results(run)["build.1.json"], {"bound": "spend", "saved": head})
        self.assertEqual(self.results(run)["build.2.json"], {"bound": "spend"})
        self.assertEqual(self.git(run, tree, "rev-parse", f"refs/heads/{self.git(run, tree, 'branch', '--show-current')}"),
                         head)

    def test_a_cut_session_that_only_created_files_is_saved_when_git_hides_untracked_files_from_status(self):
        run = self.outlined({"build#1": cut({"fixture/new.txt": "NEW\n"}, **{"status.showUntrackedFiles": "no"}),
                             "build#2": CUT}, reads=True)

        self.finish(run, "split-slice", "owner-decision")

        first, second = self.launched(run, "build")
        tree = first["cwd"]
        head = self.git(run, tree, "rev-parse", "HEAD")
        self.assertNotEqual(head, first["head"])
        self.assertEqual(self.git(run, tree, "show", "--name-only", "--format=", "HEAD").splitlines(),
                         ["fixture/new.txt"])
        self.assertEqual(second["head"], head)
        self.assertEqual(self.git(run, tree, "status", "--porcelain", "--untracked-files=all"), "")
        self.assertEqual(self.results(run)["build.1.json"], {"bound": "spend", "saved": head})

    def test_a_cut_session_that_changed_only_ignored_paths_saves_nothing_and_stores_no_saved(self):
        run = self.outlined({"build#1": cut({"fixture/__pycache__/junk.pyc": "x"}), "build#2": CUT}, reads=True)

        self.finish(run, "split-slice", "owner-decision")

        first, second = self.launched(run, "build")
        tree = first["cwd"]
        self.assertEqual(self.git(run, tree, "rev-parse", "HEAD"), first["head"])
        self.assertEqual(second["head"], first["head"])
        self.assertNotIn("unfinished:", self.git(run, tree, "log", "--format=%s"))
        self.assertEqual(self.results(run)["build.1.json"], {"bound": "spend"})

    def test_a_failed_save_is_a_fault_naming_the_worktree_and_leaves_the_edits_in_place(self):
        failing = shutil.which("false")
        self.assertIsNotNone(failing)
        run = self.outlined({"build#1": cut({"README.md": EDITED}, **{"commit.gpgsign": "true",
                                                                       "gpg.program": failing}),
                             "build#2": CUT}, reads=True)

        done = run.deliver(plan="outline")

        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        launches = self.launched(run, "build")
        self.assertEqual(len(launches), 1)
        tree = launches[0]["cwd"]
        self.assertIn(tree, done.stderr)
        self.assertEqual(self.git(run, tree, "rev-parse", "HEAD"), launches[0]["head"])
        self.assertEqual(Path(tree, "README.md").read_text("utf-8"), EDITED)
        self.assertEqual(self.results(run), {})
        stored = [event for slice_run in self.named(run, "outline-slice") for event in run.events(slice_run)
                  if event["event"] == "result_stored" and event["step"] == "build"]
        self.assertEqual(stored, [])


if __name__ == "__main__":
    unittest.main()
