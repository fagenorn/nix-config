"""Contract tests for the conflict reads of `landing` (`agent_tools.delivery.landing`): `checks` and `mergeable` over a
pull request the forge reports as conflicting, or one whose head has no check run while `mergeable` is `UNKNOWN`.

Each read runs through `main` against a fake `gh` (`ForgeWorld`) on a `FakeClock` that `sleep` moves, so a poll of
minutes takes no time and the reads made and the seconds waited are counted."""

from __future__ import annotations

import os
import unittest
from unittest import mock

from agent_tools.claims import forge_land_lock
from agent_tools.delivery import landing
from tests.test_landing import (CHECKS_VIEW, FIXTURES, OTHER, SHA, SLUG, FakeClock, LandingWorld, check_run,
                                lock_main)

TIER = "integration"


class ConflictReadTest(unittest.TestCase):
    """A read of one view under a clock that only `sleep` moves; the module bounds are restored after each case."""

    def setUp(self):
        for module, name in ((landing, "CHECK_BOUND_SECONDS"), (forge_land_lock, "BOUND")):
            patcher = mock.patch.object(module, name, getattr(module, name))
            patcher.start()
            self.addCleanup(patcher.stop)

    def read(self, command: str, mergeable: str | None, rollup: list, head: str = SHA,
             bound: int | None = None) -> tuple[dict, int, float]:
        """`command` (`checks` or `mergeable`) over a view with `mergeable` (none when absent), under a poll bound of
        `bound` seconds when given: the answer, the reads made and the patched seconds waited."""
        land = LandingWorld(self, fixtures=FIXTURES)
        view = {"headRefOid": head, "statusCheckRollup": rollup}
        land.forge.respond_json("gh", CHECKS_VIEW, view if mergeable is None else {**view, "mergeable": mergeable})
        clock = FakeClock()
        env = {**land.env, **({"LANDING_BOUND_SECONDS": str(bound)} if bound is not None else {})}
        where = ("--repo-root", str(land.fixture.root)) if command == "checks" else ()
        with mock.patch.dict(os.environ, env), mock.patch.object(landing, "sleep", clock.sleep), \
                mock.patch.object(landing, "monotonic", clock.monotonic):
            status, answer = lock_main(self, command, *where, "--repo", SLUG, "--pr", "7", "--head", SHA)
        self.assertEqual(status, 0, answer)
        return answer, sum(argv == CHECKS_VIEW for argv in land.forge.argvs("gh")), clock.now - clock.start


class ChecksConflictTest(ConflictReadTest):
    def test_checks_answers_conflicted_for_no_check_run_while_mergeability_is_unknown_once_the_grace_has_passed(self):
        answer, reads, waited = self.read("checks", "UNKNOWN", [])
        self.assertEqual((answer, reads, waited), ({"verdict": "conflicted"}, 11, landing.NO_RUN_GRACE_SECONDS))
        self.assertLess(waited, landing.CHECK_BOUND_SECONDS)

    def test_checks_leaves_no_check_run_to_pending_when_the_forge_computed_a_clean_merge(self):
        answer, _, waited = self.read("checks", "MERGEABLE", [])
        self.assertEqual(answer, {"verdict": "pending"})
        self.assertGreaterEqual(waited, landing.CHECK_BOUND_SECONDS)

    def test_checks_leaves_no_check_run_to_pending_when_the_view_has_no_mergeable_field(self):
        answer, _, waited = self.read("checks", None, [])
        self.assertEqual(answer, {"verdict": "pending"})
        self.assertGreaterEqual(waited, landing.CHECK_BOUND_SECONDS)

    def test_checks_leaves_a_pending_check_run_to_pending_while_mergeability_is_unknown(self):
        answer, _, waited = self.read("checks", "UNKNOWN",
                                      [check_run("Fixture Checks", status="IN_PROGRESS", conclusion=None)])
        self.assertEqual(answer, {"verdict": "pending"})
        self.assertGreaterEqual(waited, landing.CHECK_BOUND_SECONDS)


class MergeableTest(ConflictReadTest):
    """`mergeable`: the one-shot conflict read of a look that never runs `checks`, over `CHECKS_VIEW`'s fields."""

    def test_mergeable_answers_conflicted_at_once_for_a_conflicting_pull_request(self):
        answer, reads, waited = self.read("mergeable", "CONFLICTING", [check_run("Fixture Checks")])
        self.assertEqual((answer, reads, waited), ({"verdict": "conflicted"}, 1, 0))

    def test_mergeable_answers_conflicted_for_no_check_run_while_mergeability_is_unknown_once_the_grace_has_passed(self):
        answer, reads, waited = self.read("mergeable", "UNKNOWN", [])
        self.assertEqual((answer, reads, waited), ({"verdict": "conflicted"}, 11, landing.NO_RUN_GRACE_SECONDS))

    def test_mergeable_answers_clear_for_a_check_run_that_exists_after_re_reading_unknown_for_the_grace(self):
        answer, reads, waited = self.read(
            "mergeable", "UNKNOWN", [check_run("Fixture Checks", status="IN_PROGRESS", conclusion=None)])
        self.assertEqual((answer, reads, waited), ({"verdict": "clear"}, 11, landing.NO_RUN_GRACE_SECONDS))

    def test_mergeable_answers_clear_at_once_for_a_clean_merge_with_no_check_run(self):
        answer, reads, waited = self.read("mergeable", "MERGEABLE", [])
        self.assertEqual((answer, reads, waited), ({"verdict": "clear"}, 1, 0))

    def test_mergeable_answers_clear_at_once_for_a_view_with_no_mergeable_field(self):
        answer, reads, waited = self.read("mergeable", None, [])
        self.assertEqual((answer, reads, waited), ({"verdict": "clear"}, 1, 0))

    def test_mergeable_answers_moved_for_a_view_of_another_head(self):
        answer, reads, _ = self.read("mergeable", "CONFLICTING", [], head=OTHER)
        self.assertEqual((answer, reads), ({"verdict": "moved", "remote": OTHER}, 1))

    def test_mergeable_reports_a_forge_failure_as_an_error(self):
        land = LandingWorld(self, fixtures=FIXTURES)
        land.forge.not_found("gh", CHECKS_VIEW)
        with mock.patch.dict(os.environ, land.env):
            status, answer = lock_main(self, "mergeable", "--repo", SLUG, "--pr", "7", "--head", SHA)
        self.assertEqual((status, answer["verdict"]), (1, "error"), answer)


class BoundBelowGraceTest(ConflictReadTest):
    """A bound shorter than `NO_RUN_GRACE_SECONDS` ends a poll before the grace, so a head with no check run while
    `UNKNOWN` is never taken for a conflict: a sleep is cut at the bound, whatever the poll interval."""

    def test_a_bound_below_the_grace_ends_checks_at_pending_without_sleeping_past_it(self):
        for bound, reads in ((0, 1), (60, 3), (299, 11)):
            with self.subTest(bound=bound):
                answer, count, waited = self.read("checks", "UNKNOWN", [], bound=bound)
                self.assertEqual((answer, count, waited), ({"verdict": "pending"}, reads, bound))

    def test_a_bound_below_the_grace_ends_mergeable_at_clear_without_sleeping_past_it(self):
        for bound, reads in ((0, 1), (60, 3), (299, 11)):
            with self.subTest(bound=bound):
                answer, count, waited = self.read("mergeable", "UNKNOWN", [], bound=bound)
                self.assertEqual((answer, count, waited), ({"verdict": "clear"}, reads, bound))


if __name__ == "__main__":
    unittest.main()
