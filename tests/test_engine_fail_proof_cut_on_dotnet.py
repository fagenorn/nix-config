"""A cut fail proof is safe to continue (issue 2139, AC5): the issue worktree is what it was before the proof, and no
throwaway checkout or worktree registration the proof made is left.

One whole stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`) whose contract declares
`workflow.tests` with an adapter of this module: it passes a test only while the change's non-test file exists, so the
run without the change is its second call. That call blocks, once, until the engine is killed; the adapter and the
test meet through marker files in a directory outside the project. The engine is cut there, between the removal of the
change from the throwaway checkout and the second run, and continued. The issue worktree is compared by its tracked
file bytes, those of its untracked and ignored files, `git status --porcelain --ignored=no`, its index tree and its HEAD,
read once the build's commit is in and before the first run is let begin (the adapter waits for the test at its start),
after the cut and after the continue; each reading is also clean (an empty status, an index equal to HEAD's tree). The module judges no step (`only=()`): the steps are `tests/test_engine_fail_proof_on_dotnet.py`'s."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import engine_fixture
from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_stubbed_world import IMPLEMENTED, StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # the stubbed delivery builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ("direct",), only=())

NEW_TEST = "checks/check_farewell.py"
BUILT = {**IMPLEMENTED, "reply": {**IMPLEMENTED["reply"], "tests": [NEW_TEST]},
         "commit_again": {"path": NEW_TEST, "text": "def check_farewell():\n    return True\n"}}
# Run one waits for `begin` at its start, once, so that the test reads the issue worktree before any run.
# Run one (the change present) says `first` and waits for `go`, once; run two (the change removed) says `second` and,
# the first time only, waits for the engine to be killed. A test passes while the change's file exists, and in every run two
# after the first: the continued proof then ends at the stop `test-passes`, which leaves the issue worktree to be read
# (a delivery that finished would remove it).
ADAPTER = """\
import json, pathlib, sys, time
marks = pathlib.Path(MARKS)
def wait(until):
    deadline = time.time() + 600
    while not (marks / until).exists() and time.time() < deadline:
        time.sleep(0.02)
if not (marks / 'begin').exists():
    wait('begin')
alive = pathlib.Path('fixture/farewell.py').exists()
passed = alive or (marks / 'second').exists()
pathlib.Path('out').mkdir(exist_ok=True)
pathlib.Path('out/results.json').write_text(json.dumps({'tests': [
    {'name': name, 'passed': passed, 'seconds': 0.1} for name in sys.argv[2:]]}))
if alive:
    held = (marks / 'go').exists()
    (marks / 'first').touch()
    if not held:
        wait('go')
else:
    held = (marks / 'second').exists()
    (marks / 'second').touch()
    if not held:
        wait('never')
"""


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], (Scenario,))


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], (Scenario,))


class FailProofCutTests(Scenario):
    def setUp(self) -> None:
        marks = tempfile.TemporaryDirectory()
        self.addCleanup(marks.cleanup)
        self.marks = Path(marks.name)
        patch = mock.patch.dict(engine_fixture.TESTS, {"cut": ADAPTER.replace("MARKS", repr(str(self.marks)))})
        patch.start()
        self.addCleanup(patch.stop)

    def worktree_state(self, run: StubbedRun) -> dict:
        """What the proof must leave alone: the tracked file bytes, the status, the index tree and HEAD."""
        tree = run.worktree_path
        git = run.world.git
        tracked = git(tree, "ls-files", "-z").split("\0")[:-1]
        extra = {path for flags in (("--others",), ("--others", "--ignored", "--exclude-standard"))
                 for path in git(tree, "ls-files", "-z", *flags).split("\0")[:-1]}
        return {"files": {path: (tree / path).read_bytes() for path in tracked},
                "others": {path: (tree / path).read_bytes() for path in sorted(extra) if (tree / path).is_file()},
                "status": git(tree, "status", "--porcelain", "--ignored=no"),
                "index": git(tree, "write-tree"), "head": git(tree, "rev-parse", "HEAD"),
                "tree": git(tree, "rev-parse", "HEAD^{tree}")}

    def assert_untouched(self, run: StubbedRun, state: dict) -> None:
        now = self.worktree_state(run)
        self.assertEqual(now, state)
        self.assertEqual((now["status"], now["index"]), ("", now["tree"]))  # what the build committed, nothing else

    def leftovers(self, run: StubbedRun) -> dict:
        """The throwaway checkouts of every run directory and the worktrees the project's repository registers."""
        checkouts = [str(path) for root in run.run_dirs() for path in root.rglob("checkout-*")]
        registered = [line for line in run.world.git(run.fixture.root, "worktree", "list", "--porcelain").splitlines()
                      if line.startswith("worktree ") and "checkout-" in line]
        return {"checkouts": checkouts, "registered": registered}

    def test_cut_proof_continues_with_the_worktree_byte_for_byte(self):
        run = self.stubbed(tests="cut", replies={"implement": BUILT})
        before: list[dict] = []

        def cut() -> bool:
            built = run.worktree_path.is_dir() and NEW_TEST in run.world.git(
                run.worktree_path, "ls-tree", "-r", "--name-only", "HEAD").split()
            if built and not before:
                before.append(self.worktree_state(run))  # the build's commit is in; no run has begun
                self.assertFalse((self.marks / "first").exists())
                (self.marks / "begin").touch()
            if (self.marks / "first").exists():
                (self.marks / "go").touch()
            return (self.marks / "second").exists()

        run.deliver_until(cut)

        self.assertTrue((self.marks / "second").exists())
        (state,) = before
        self.assert_untouched(run, state)
        left = self.leftovers(run)
        self.assertEqual(len(left["checkouts"]), 1, left)  # the cut left the checkout and its registration
        self.assertEqual(len(left["registered"]), 1, left)

        line = self.finish(run, "test-passes", "owner-decision")

        self.assertEqual(self.leftovers(run), {"checkouts": [], "registered": []})
        self.assertIn(NEW_TEST, line["detail"])
        self.assertEqual(self.stored(self.child(run, "direct"), "prove", 2)["verdict"], "passing")  # the re-entered visit ran in full
        self.assert_untouched(run, state)


if __name__ == "__main__":
    unittest.main()
