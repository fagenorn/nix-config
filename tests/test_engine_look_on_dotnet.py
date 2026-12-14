"""The one whole stubbed delivery of the `look` procedure, reference row 7 of the test pass (2061): a marked issue stops at
`awaiting-look`, a `fix` answer makes one fix and one review, and a second `awaiting-look` asks about the new head. The
run is a whole `engine deliver` on the fixture project (`tests/engine_stubbed_world.py`) over a copy of the shipped
procedures that sends a marked issue down the direct lane (`marked_on_the_direct_lane`). The module checks the coverage of
the `look` steps it judges (`JUDGED`) from its own run, and its run takes its fixtures from its own `FIXTURES`.

Every other branch of the look is a test of the step that decides it, in this process: the first stop, the look gate
and the bound of the look and land loop in `tests/test_engine_look_moves.py`, the stops of the owner's fix and of the
pull request in `tests/test_engine_look_closed.py`, the owner's first answers in `tests/test_engine_look_stops.py` and
`tests/test_engine_look_land_on_dotnet.py`, and the syncs and the walk to the look with no check wait in
`tests/test_engine_look_sync.py`. The initial look reads no check (ADR-delivery-056): the landing's gate does; a resumed look's mergeability reads request the rollup."""

from __future__ import annotations

import subprocess
import sys
import unittest

from tests.engine_fixture import AdoptedFixtures
from tests.engine_look_support import FIXING, LookRun
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import LOOK_BODY, Scenario
from tests.engine_stubbed_world import GREEN
from tests.guard_policy_world import REAL_GIT, install_platform_manifest_in_environ

TIER = "integration"  # every run case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("renew", "looked", "prepare", "expect", "push", "pushed", "find-pull", "refresh", "opened",
          "probe", "answer", "reread", "reasked", "owner-fix", "owner-fixed", "owner-review",
          "owner-graded", "reverify")

STEPS = StepCoverage(PROCEDURES, ("look",), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class LookTest(LookRun):
    def test_a_fix_answer_makes_one_fix_one_review_and_a_second_awaiting_look_at_the_new_head(self):
        """The one delivery of the owner-fix scenario: the helper's verdict decides the moved head. The answer
        `changes` takes the same route as a replay of the shipped `look` procedure in `test_engine_look_land_on_dotnet` (for the
        head land moved), and as a replay of the shipped `look` procedure in `test_engine_look_sync`."""
        run = self.stubbed(body=LOOK_BODY, replies=FIXING, rollups=[GREEN])
        procedures, pr, h1 = self.asked(run)
        # the first look read no check
        self.assertEqual(run.rollup_heads(), [])
        self.assertEqual(run.lock_refs(), {})  # a look takes no lock, so the first stop leaves none on the forge
        self.changes(run, pr, h1, answer="fix", words="make it bold")

        self.stopped(run, run.deliver(procedures), "awaiting-look", "owner-look")

        self.assertEqual(self.keys(run).count("owner-fix"), 1)
        self.assertEqual(self.keys(run).count("owner-review"), 1)
        self.assertIn("make it bold", self.launch(run, "owner-fix")["prompt"])
        h2 = run.origin_tip(run.branch)
        self.assertNotEqual(h2, h1)
        look = self.newest(run)
        seen = self.stored(look, "answer")
        self.assertEqual(seen["head"], h2)
        self.assertIsNone(seen["answer"])
        fix = self.stored(look, "owner-fix")
        listed = subprocess.run([REAL_GIT, "-C", run.bare, "log", "--format=%H", f"{h1}..{h2}"],
                                capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual(listed, [fix["commit"]])
        self.assertEqual(len(run.pulls()), 1)
        pull = run.pulls()[0]
        self.assertEqual((pull["number"], pull["state"]), (pr, "OPEN"))
        self.assertFalse(self.merged(run, h2))
        transitions = run.transitions(look)
        walk = [("reread", "needed"), ("reasked", "fix"), ("owner-fixed", "committed"), ("owner-review", "pass"),
                ("owner-graded", "clear"), ("prepare", "unverified"), ("reverify", "done"), ("push", "ok"),
                ("answer", "needed")]
        cursor = 0
        for edge in transitions:
            if cursor < len(walk) and edge == walk[cursor]:
                cursor += 1
        self.assertEqual(cursor, len(walk), transitions)


if __name__ == "__main__":
    unittest.main()
