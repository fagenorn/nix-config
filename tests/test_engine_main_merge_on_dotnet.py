"""A continue whose merge of main conflicts is resolved by a builder and the delivery lands (issue 2368), run as a whole
stubbed `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`).

The run stops at `verify-unrelated` over a check that fails on `main` too. Between the stop and the continue `main` gains the
fix of that check and a change to the file the branch adds, so the continue's merge conflicts, the `main-merge` child merges
`main` in (the stub builder resolves the file with both sides' lines), the merge review passes, and the checks run again on the
resolved head, which now holds main's fix, so they pass and the pull request merges with both sides on `main`. The module
checks the coverage of the `main-merge` steps it judges (`JUDGED`) from its own run, and its runs take their fixtures from
its own `FIXTURES`."""

from __future__ import annotations

import subprocess
import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import CLEAN_REREVIEW, CONFLICTING_MAIN, RESOLVED_TEXT, Scenario
from tests.guard_policy_world import REAL_GIT, install_platform_manifest_in_environ
from tests.test_engine_verify_rounds_stops_on_dotnet import BROKEN, UNRELATED

TIER = "integration"  # the whole delivery builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("preflight", "prepare", "resolve", "merge-of", "sides", "merge-review", "held")

STEPS = StepCoverage(PROCEDURES, ("main-merge",), only=JUDGED)

FIXED = ("import unittest\n\n\nclass BrokenTest(unittest.TestCase):\n    def test_broken(self):\n"
         "        self.assertTrue(True)\n")
BROKEN_PATH = "checks/check_broken.py"
SHARED = "fixture/farewell.py"


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class MainMergeRunTest(Scenario):
    def test_a_continue_whose_merge_conflicts_resolves_main_in_checks_the_resolved_head_and_lands_both_sides(self):
        resolve = {"reply": {"status": "done", "notes": f"resolved {SHARED}"}, "merge": {"resolve": {SHARED: RESOLVED_TEXT}}}
        retest = {"reply": {"status": "done", "notes": "n", "tests": [BROKEN_PATH], "clean": True}, "same_head": {}}
        run = self.stubbed(extra_files={BROKEN_PATH: BROKEN}, replies={
            "fix": UNRELATED, "resolve": resolve, "merge-review": CLEAN_REREVIEW, "retest": retest})
        self.finish(run, "verify-unrelated", "owner-decision")
        run.commit_to_main(BROKEN_PATH, FIXED)  # main fixes the check the branch could not
        run.commit_to_main(CONFLICTING_MAIN["path"], CONFLICTING_MAIN["text"])  # and changes the file the branch added

        self.finish(run, "done")

        root = run.runs()[0]
        walked = run.transitions(root)
        wanted = [("continue-sync", "conflict"), ("main-merge", "done"), ("continue-sync", "current"),
                  ("verification", "done")]
        self.assertIn(wanted, [walked[i:i + 4] for i in range(len(walked))])
        merge = self.child(run, "main-merge")
        self.assertEqual(run.transitions(merge)[:5], [("preflight", "clear"), ("prepare", "conflict"), ("resolve", "done"),
                                                       ("merge-of", "review"), ("sides", "kept")])
        self.assertEqual(run.transitions(merge)[-2:], [("merge-review", "pass"), ("held", "kept")])
        # the checks ran again on the resolved head, which holds main's fix: they pass only because main's change is in it
        resolved = self.stored(merge, "merge-of")["head"]
        self.assertEqual(self.stored(merge, "merge-of")["merge_commit"], resolved)
        # the landing gate read the child's review in the run's record, found no merge of main left unreviewed on the
        # resolved head, and only then did the landing start
        self.assertLess(walked.index(("land-held", "none")), walked.index(("landing", "done")))
        self.assertEqual(self.stored(root, "land-held")["head"], resolved)
        verify = self.child(run, "verify", last=True)
        self.assertNotEqual(self.child(run, "verify"), verify)
        checks = self.stored(verify, "checks")
        self.assertEqual((checks["verdict"], checks["head"]), ("passed", resolved))
        self.assertEqual({each["id"]: each["status"] for each in checks["results"]}, {"lint": "pass", "test": "pass"})
        # landed: the pull request merged and main holds both sides of the shared file and main's fix of the check
        self.assertEqual([pull["state"] for pull in run.pulls()], ["MERGED"])
        landed = subprocess.run([REAL_GIT, "--git-dir", str(run.bare), "show", f"main:{SHARED}"],
                                capture_output=True, text=True)
        self.assertEqual((landed.returncode, landed.stdout), (0, RESOLVED_TEXT), landed.stderr)
        fixed = subprocess.run([REAL_GIT, "--git-dir", str(run.bare), "show", f"main:{BROKEN_PATH}"],
                               capture_output=True, text=True)
        self.assertEqual((fixed.returncode, fixed.stdout), (0, FIXED), fixed.stderr)


if __name__ == "__main__":
    unittest.main()
