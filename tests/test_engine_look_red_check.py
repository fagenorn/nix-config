"""Branch tests of the shipped `look` procedure's recovery from a red check: the one fix and its review, a reviewed fix a
verify stop kept from the push, a fix cut by its wall bound, a second red read, a stale red and a pull request closed
between two pushes. Each is replayed in this process.

`engine_core.replay` walks the shipped `look` procedure over prepared `entered` and `outcome` events (`Replayed` in
`tests/engine_look_support.py`): the action the core takes next, with the transitions it took, is what each test
reads. The module's coverage judges the steps (`JUDGED`) from those transitions: a step it names is walked here and
run at step level elsewhere. The verdicts the replays are given are the ones those step-level tests show each command
answers over a ledger or a repository: `landing red` answers `fix` for the first red read of a look run, `stale` for
a red read after a fix that changed nothing and `checks` for a second one (`TallyCommandTest`), `landing fixed` reads
a fix, a fix cut by its wall bound included (`FixedHolderTest`), `landing looked` answers `first` for a reviewed
commit a later stop kept from the push, and for a repair commit made after the look's own nested verify run fixed
and retested (`LookedTest`), and `landing pull` answers `closed` for a pull request that closed (`LookedTest`). The agent steps are walked and the step that reads their result (`ci-fixed`) is run; the review
and the stale check have no reader, so the core's routing of their outcomes is what the replays judge."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery.engine_core import Stop
from agent_tools.delivery.landing import CUT_FIX_NOTES
from tests.engine_look_support import (FIRST_READ, HEAD, PICTURELESS, PLACED, WORKTREE, Replayed, edges_of, ended)
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs

JUDGED = ("renew", "looked", "prepare", "expect", "pushed", "find-pull", "opened", "gate", "required", "red", "stale",
          "ci-fix", "ci-fixed", "ci-review")

STEPS = StepCoverage(PROCEDURES, ("look",), only=JUDGED)

PR = 7
FIXED_HEAD = "b" * 40
REPAIRED_HEAD = "c" * 40
FAILING = ["Fixture Checks"]
RED = [("gate", "red", {"verdict": "red", "failing": FAILING}), ("red", "fix", {"verdict": "fix", "failing": FAILING})]
CI_FIX = ("ci-fix", "done", {"status": "done", "start_head": HEAD, "commit": FIXED_HEAD,
                             "tests": ["checks/check_greet.py"], "notes": "n"})
COMMITTED = ("ci-fixed", "committed", {"verdict": "committed", "start_head": HEAD, "commit": FIXED_HEAD, "notes": "n"})
PASSED = ("ci-review", "pass", {"verdict": "pass", "findings": []})
REVIEWED = [CI_FIX, COMMITTED, PASSED]
PUBLISHED = [("push", "ok"), ("pushed", "pushed"), ("find-pull", "open", {"pr": PR}), ("refresh", "unchanged"),
             ("opened", "open", {"pr": PR})]
# the steps of a look run from the reverify of a fix to its re-published head
REPUBLISHED = [("prepare", "unverified"), ("reverify", "done", ended("done")), ("prepare", "ready", WORKTREE),
               ("expect", "clean", {"head": FIXED_HEAD}), *PUBLISHED]
GREEN = [("gate", "green"), ("required", "green"), ("probe", "clean")]
SHOT = ("shoot-ready", "none")
KEEP = ("keep", "needed", PICTURELESS)
ASKED_AT_FIX = ("answer", "needed", {"verdict": "needed", "pr": PR, "head": FIXED_HEAD})
# the first publication of a look run that opens its pull request
OPENING = [("renew", "renewed"), ("looked", "first", PLACED), ("prepare", "ready", WORKTREE),
           ("expect", "clean", {"head": HEAD}), ("push", "ok"), ("pushed", "pushed"), ("find-pull", "absent"),
           ("create", "ok"), ("opened", "open", {"pr": PR})]


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


class LookRedCheckTest(Replayed):
    steps = STEPS

    def test_one_red_check_in_the_look_gets_one_fix_its_review_and_a_reverified_head(self):
        fixed = [*FIRST_READ, *RED, *REVIEWED, *REPUBLISHED, *GREEN]

        result = self.walk("look", *fixed)

        self.assertEqual((result.action.step, dict(result.action.args)["expect.head"]), ("answer", FIXED_HEAD))
        asked = self.walk("look", *fixed, ASKED_AT_FIX, KEEP, SHOT)
        self.assertEqual(asked.action, Stop("awaiting-look", "owner-look", "look-answered"))
        self.in_order(edges_of(asked), ("gate", "red"), ("red", "fix"), ("ci-fixed", "committed"), ("ci-review", "pass"),
                      ("prepare", "unverified"), ("reverify", "done"), ("gate", "green"), ("required", "green"),
                      ("answer", "needed"), ("keep", "needed"), ("shoot-ready", "none"))
        self.assertEqual(self.sessions("look", *fixed, ASKED_AT_FIX, KEEP, SHOT), [("ci-fix", 1), ("ci-review", 1)])

    def test_a_reviewed_ci_fix_kept_from_the_push_by_a_verify_stop_is_published_at_the_continue(self):
        stopped = [*FIRST_READ, *RED, *REVIEWED, ("prepare", "unverified"),
                   ("reverify", "verify-fix", ended("verify-fix"))]

        result = self.walk("look", *stopped)

        self.assertEqual(result.action, Stop("verify-fix", "owner-decision", "look-answered"))
        edges = edges_of(result)
        self.in_order(edges, ("ci-fixed", "committed"), ("ci-review", "pass"), ("prepare", "unverified"),
                      ("reverify", "verify-fix"))
        self.assertNotIn("push", {step for step, _ in edges[edges.index(("ci-review", "pass")):]})
        # the continue: the owner settled the stop with a repair commit of the worktree, a head that is neither the
        # published one (`HEAD`) nor the reviewed fix that failed verification (`FIXED_HEAD`); `landing looked`
        # answers `first` for it (`LookedTest`, over the look's nested verify run), so the new look run publishes the
        # repaired head
        republished = [("renew", "renewed"), ("looked", "first", PLACED), ("prepare", "ready", WORKTREE),
                       ("expect", "clean", {"head": REPAIRED_HEAD}), *PUBLISHED, *GREEN]

        pushing = self.walk("look", *republished[:republished.index(("push", "ok")) + 1])
        self.assertEqual(dict(pushing.action.args)["expect.head"], REPAIRED_HEAD)
        self.assertEqual(pushing.action.step, "pushed")

        again = self.walk("look", *republished)

        self.assertEqual((again.action.step, dict(again.action.args)["expect.head"]), ("answer", REPAIRED_HEAD))
        self.in_order(edges_of(again), ("looked", "first"), ("push", "ok"), ("pushed", "pushed"), ("gate", "green"))
        asked = ("answer", "needed", {"verdict": "needed", "pr": PR, "head": REPAIRED_HEAD})
        self.assertEqual(self.walk("look", *republished, asked, KEEP, SHOT).action, Stop("awaiting-look", "owner-look", "look-answered"))

    def test_a_ci_fix_that_commits_and_is_cut_by_its_wall_bound_goes_on_to_review_and_the_checks(self):
        cut = [("ci-fix", "out-of-bounds", {"bound": "wall-time"}),
               ("ci-fixed", "committed", {"verdict": "committed", "start_head": HEAD, "commit": FIXED_HEAD,
                                          "notes": CUT_FIX_NOTES}),
               PASSED]
        read = [*FIRST_READ, *RED, *cut, *REPUBLISHED, ("gate", "green")]

        result = self.walk("look", *read)

        self.assertEqual(result.action.step, "required")
        edges = edges_of(result)
        self.in_order(edges, ("ci-fix", "out-of-bounds"), ("ci-fixed", "committed"), ("ci-review", "pass"),
                      ("gate", "green"))
        self.assertNotIn(("ci-fix", "checks-fix"), edges)
        self.assertEqual(self.sessions("look", *read), [("ci-fix", 1), ("ci-review", 1)])

    def test_a_second_red_read_in_the_look_stops_checks_after_the_one_fix(self):
        again = [*FIRST_READ, *RED, *REVIEWED, *REPUBLISHED, ("gate", "red", {"verdict": "red", "failing": FAILING}),
                 ("red", "checks", {"verdict": "checks", "failing": FAILING})]

        result = self.walk("look", *again)

        self.assertEqual(result.action, Stop("checks", "owner-decision", "look-answered"))
        self.assertIn(("red", "checks"), edges_of(result))
        self.assertEqual(self.sessions("look", *again), [("ci-fix", 1), ("ci-review", 1)])

    def test_a_stale_red_after_a_rerun_in_the_look_polls_once_more(self):
        reran = ("ci-fix", "done", {"status": "done", "start_head": HEAD, "commit": HEAD, "tests": [],
                                    "notes": "runner lost"})
        unchanged = ("ci-fixed", "unchanged", {"verdict": "unchanged", "start_head": HEAD, "commit": HEAD,
                                               "notes": "runner lost"})
        red = ("gate", "red", {"verdict": "red", "failing": FAILING})
        stale = [*FIRST_READ, *RED, reran, unchanged, red, ("red", "stale", {"verdict": "stale", "failing": FAILING}),
                 ("stale", "stale", {"verdict": "stale", "reran": [1], "notes": "n"}), red,
                 ("red", "checks", {"verdict": "checks", "failing": FAILING})]

        result = self.walk("look", *stale)

        self.assertEqual(result.action, Stop("checks", "owner-decision", "look-answered"))
        self.in_order(edges_of(result), ("ci-fixed", "unchanged"), ("red", "stale"), ("stale", "stale"),
                      ("gate", "red"), ("red", "checks"))
        self.assertEqual(self.sessions("look", *stale), [("ci-fix", 1), ("stale", 1)])

    def test_a_pull_request_closed_between_two_pushes_stops_at_look_approve(self):
        closed = [*OPENING, *RED, *REVIEWED, ("prepare", "unverified"), ("reverify", "done", ended("done")),
                  ("prepare", "ready", WORKTREE), ("expect", "clean", {"head": FIXED_HEAD}), ("push", "ok"),
                  ("pushed", "pushed"), ("find-pull", "closed")]

        result = self.walk("look", *closed)

        self.assertEqual(result.action, Stop("look-approve", "owner-decision", "look-answered"))
        edges = edges_of(result)
        self.assertEqual(edges[-1], ("find-pull", "closed"))
        self.assertEqual(edges.count(("create", "ok")), 1)  # the first look opened the pull request, the second finds it closed
        self.assertNotIn("refresh", {step for step, _ in edges})
        self.assertEqual(edges.count(("opened", "open")), 1)


if __name__ == "__main__":
    unittest.main()
