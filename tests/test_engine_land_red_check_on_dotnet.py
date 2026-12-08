"""Branch tests of the land procedures' one fix of a red check, and the one whole stubbed `engine deliver` that keeps
the route (reference row 5, `test_one_red_check_gets_one_fix_and_its_review_and_then_merges`, on the fixture project of
`tests/engine_stubbed_world.py`). The other branches are replayed in this process.

`engine_core.replay` walks the shipped `land-attempt` procedure over prepared `entered` and `outcome` events
(`LandReplay` in `tests/engine_land_replay.py`): the action the core takes next, with the transitions it took, is what
each test reads. `landing red` and `landing fixed` run here through `landing.main` with the arguments the shipped step's
own `in` list names, over a `LedgerMaker` ledger of the steps before them, so the verdict each branch turns on is the
command's own (`landing`'s other commands are run at step level in `tests/test_landing.py`). The module checks the
coverage of the `land-attempt` steps it judges (`JUDGED`) from the whole delivery's run and from those transitions, and
the whole delivery takes its fixtures from the module's own `FIXTURES`."""

from __future__ import annotations

import sys
import unittest
from unittest import mock

from agent_tools.delivery import landing
from agent_tools.delivery.engine_core import Stop
from tests.engine_fixture import AdoptedFixtures
from tests.engine_land_replay import H1, H3, PASS, RED, LandReplay, fix_reply, published, republished
from tests.engine_look_support import edges_of
from tests.engine_land_support import Landing
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import RED as RED_ROLLUP
from tests.engine_stubbed_world import GREEN as GREEN_ROLLUP
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # the whole delivery builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("renew", "prepare", "settled", "expect", "push", "pushed", "find-pull", "opened", "probe", "gate",
          "lock", "fresh", "head", "recheck", "merge-pr", "merged", "red", "stale", "fix-unlock", "ci-fix",
          "ci-fixed", "ci-review")

STEPS = StepCoverage(PROCEDURES, ("land-attempt",), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], unittest.TestCase)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], unittest.TestCase)


def red_read(verdict: str) -> tuple:
    return "red", verdict, {"verdict": verdict, "failing": ["Fixture Checks"], "behind": False}


def fixed_read(verdict: str, commit: str, notes: str = "n") -> tuple:
    return "ci-fixed", verdict, {"verdict": verdict, "start_head": H1, "commit": commit, "notes": notes}


UNLOCKED = [("unrelated", "related"), ("fix-unlock", "released")]
FIRST = [*published(), ("probe", "clean"), RED, red_read("fix"), *UNLOCKED]  # the first red read, its failure read as the change's, and the fix's unlock
RERAN_NOTES = "runner lost"


class Replayed(LandReplay):
    steps = STEPS

    def fixed(self, steps: list, **flags) -> str:
        """The verdict of `landing fixed` at step `ci-fixed` over a ledger of `steps`."""
        self.enterContext(mock.patch.object(landing, "_one_commit", return_value=True))
        self.enterContext(mock.patch.object(landing, "_tip_is", return_value=True))  # the fixture's worktree is no repository
        return self.command("land-attempt", "ci-fixed", self.ledger(steps), **flags)["verdict"]


class RedCheckTest(Landing):
    def test_one_red_check_gets_one_fix_and_its_review_and_then_merges(self):
        run = self.stubbed(rollups=[RED_ROLLUP, GREEN_ROLLUP], replies=self.fixing())

        self.finish(run, "done")

        self.assert_in_order(
            self.walk(run), ("gate", "red"), ("red", "fix"), ("fix-unlock", "released"), ("ci-fix", "done"),
            ("ci-fixed", "committed"), ("ci-review", "pass"), ("gate", "green"), ("lock", "held"),
            ("merge-pr", "ok"))
        self.assertEqual((self.count(run, "ci-fix"), self.count(run, "ci-review")), (1, 1))
        fix = self.stored(self.attempt(run), "ci-fix")["commit"]
        self.assertEqual(run.pulls()[0]["headRefOid"], fix)
        self.assertEqual(run.pulls()[0]["state"], "MERGED")
        self.assertEqual(run.lock_refs(), {})


class RedCheckStepsTest(Replayed):
    def test_a_second_red_poll_stops_checks_after_the_one_fix(self):
        fix = [("ci-fix", "done", fix_reply(H1, H3)), fixed_read("committed", H3), ("ci-review", "pass", PASS)]
        steps = [*FIRST, *fix, *republished(H3), ("probe", "clean"), RED, red_read("checks")]
        self.enterContext(mock.patch.object(landing, "_is_behind", return_value=False))
        before = [*FIRST[:-1], fix[0]]

        self.assertEqual(self.fixed(before), "committed")
        holder = self.ledger([*FIRST, *fix, *republished(H3), ("probe", "clean"), RED])
        self.assertEqual(self.command("land-attempt", "red", holder)["verdict"], "checks")
        result = self.attempt(*steps)

        self.assertEqual(result.action, Stop("checks", "owner-decision", "renew"))
        self.assertEqual(self.sessions(*steps), [("ci-fix", 1), ("ci-review", 1)])
        self.assertEqual(edges_of(result)[-1], ("red", "checks"))

    def test_a_rerun_answer_spends_the_one_fix_and_a_second_red_stops_checks(self):
        reran = fix_reply(H1, H1, tests=[], notes=RERAN_NOTES)
        unchanged = fixed_read("unchanged", H1, RERAN_NOTES)
        stale = ("stale", "real", {"verdict": "real", "reran": [], "notes": "n"})
        steps = [*FIRST, ("ci-fix", "done", reran), unchanged, RED, red_read("stale"), stale, red_read("checks")]
        self.enterContext(mock.patch.object(landing, "_is_behind", return_value=False))

        self.assertEqual(self.fixed([*FIRST[:-1], ("ci-fix", "done", reran)]), "unchanged")
        ran = [*FIRST, ("ci-fix", "done", reran), unchanged, RED]
        self.assertEqual(self.command("land-attempt", "red", self.ledger(ran))["verdict"], "stale")
        self.assertEqual(self.command("land-attempt", "red", self.ledger([*ran, stale]))["verdict"], "checks")
        result = self.attempt(*steps)

        self.assertEqual(result.action, Stop("checks", "owner-decision", "renew"))
        self.assert_in_order(edges_of(result), ("ci-fixed", "unchanged"), ("gate", "red"), ("red", "stale"),
                             ("stale", "real"), ("red", "checks"))
        self.assertEqual(self.sessions(*steps), [("ci-fix", 1), ("stale", 1)])

    def test_a_stale_answer_polls_once_more_without_counting_a_red_read(self):
        reran = fix_reply(H1, H1, tests=[], notes=RERAN_NOTES)
        ran = [*FIRST, ("ci-fix", "done", reran), fixed_read("unchanged", H1, RERAN_NOTES), RED]
        stale = ("stale", "stale", {"verdict": "stale", "reran": [7], "notes": "n"})
        steps = [*ran, red_read("stale"), stale, RED, red_read("checks")]
        self.enterContext(mock.patch.object(landing, "_is_behind", return_value=False))

        result = self.attempt(*steps)

        self.assertEqual(result.action, Stop("checks", "owner-decision", "renew"))
        edges = edges_of(result)
        self.assertEqual(edges[edges.index(("stale", "stale")) + 1][0], "gate")
        self.assertEqual(self.sessions(*steps), [("ci-fix", 1), ("stale", 1)])
        holder = self.ledger([*ran, red_read("stale"), stale, RED])
        self.assertEqual(self.command("land-attempt", "red", holder)["verdict"], "checks")

    def test_a_fix_with_no_test_recorded_stops_checks_fix_and_is_not_pushed(self):
        untested = fix_reply(H1, H3, tests=[])
        steps = [*FIRST, ("ci-fix", "done", untested), fixed_read("untested", H3)]

        self.assertEqual(self.fixed([*FIRST[:-1], ("ci-fix", "done", untested)]), "untested")
        result = self.attempt(*steps)

        self.assertEqual(result.action, Stop("checks-fix", "owner-decision", "renew"))
        edges = edges_of(result)
        self.assertEqual(edges[-1], ("ci-fixed", "untested"))
        self.assertNotIn("push", {step for step, _ in edges[edges.index(("ci-fixed", "untested")):]})
        self.assertEqual(self.sessions(*steps), [("ci-fix", 1)])


if __name__ == "__main__":
    unittest.main()
