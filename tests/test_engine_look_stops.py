"""Scenario tests for the stops of the `look` procedure before and around the owner's first answer: a third sync, three
pending waits, a forge-required check that never reported, a head moved on the pull request, a wordless answer, a fix
that commits nothing and a fix whose review finds something. Each run is a whole stubbed `engine deliver` on the fixture project
(`tests/engine_stubbed_world.py`) over a copy of the shipped procedures that sends a marked issue down the direct
lane. The module checks the coverage of the `look` steps it judges (`JUDGED`) from its own runs, and its runs take
their fixtures from its own `FIXTURES`."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery import look_marker
from agent_tools.delivery.engine_core import Stop
from tests.engine_fixture import AdoptedFixtures
from tests.engine_look_support import FIRST_READ, FIXED, HEAD, PASSING, REREAD, LookRecovery, edges_of, replayed
from tests.engine_procedure_copies import PROCEDURES, marked_on_the_direct_lane
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import FINDING, LOOK_BODY, SYNCED, Scenario
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every run case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("renew", "looked", "prepare", "expect", "push", "pushed", "find-pull", "create", "opened", "gate",
          "required", "probe", "answer", "reread", "reasked", "owner-fix", "owner-fixed", "owner-review", "stalled",
          "pending", "presync")

STEPS = StepCoverage(PROCEDURES, ("look",), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class LookStopsTest(LookRecovery):
    def test_a_third_sync_in_the_look_stops_sync_contention(self):
        run, procedures = self.asked_run(advance_main=3, replies={"presync": SYNCED})

        self.stopped(run, run.deliver(procedures), "sync-contention", "retry")

        self.assertEqual(self.count(run, "presync"), 2)

    def test_three_pending_reads_spend_the_bound_and_stop_checks_pending_before_any_answer(self):
        """No delivery: `pending`'s `spent` is the verdict of the `landing pending` command that
        `test_a_forge_required_check_that_never_reported_keeps_the_look_pending` runs for its third read, and the three
        waits of a pending rollup are counted by `test_engine_look_sync`'s test of a pending read on a behind branch;
        the route from the verdict is the look procedure's."""
        read = [("gate", "pending"), ("stalled", "clean")]

        result = replayed(*FIRST_READ, *read, ("pending", "wait"), *read, ("pending", "wait"), *read,
                          ("pending", "spent"))

        self.assertEqual(result.action, Stop("checks-pending", "retry", "renew"))
        edges = edges_of(result)
        self.assertEqual(edges.count(("gate", "pending")), 3)
        self.assertEqual(edges.count(("stalled", "clean")), 3)
        self.assertEqual(edges.count(("pending", "spent")), 1)
        self.assertNotIn("answer", {step for step, _ in edges})

    def test_a_forge_required_check_that_never_reported_keeps_the_look_pending(self):
        run = self.stubbed(body=LOOK_BODY, forge_required=[{"context": "Nix Eval"}])
        procedures = marked_on_the_direct_lane(run.tmp)

        self.stopped(run, run.deliver(procedures), "checks-pending", "retry")

        look = self.child(run, "look")
        transitions = run.transitions(look)
        self.assertEqual(transitions.count(("gate", "green")), 3)
        self.assertEqual(transitions.count(("required", "pending")), 3)
        self.assertEqual(transitions.count(("stalled", "clean")), 3)
        self.assertEqual(transitions.count(("pending", "spent")), 1)
        self.assertNotIn("answer", self.entered(run, look))

    def test_a_head_moved_on_the_pull_request_stops_head_moved(self):
        run = self.stubbed(body=LOOK_BODY, rollup=[], forge_events=("move-head",))
        procedures = marked_on_the_direct_lane(run.tmp)

        self.stopped(run, run.deliver(procedures), "head-moved", "owner-decision")

        self.assertIn(("gate", "moved"), run.transitions(self.child(run, "look")))

    def test_a_changes_answer_with_no_words_stops_at_look_and_starts_no_fix(self):
        """No delivery: the comment is the one `changes` posts with no words, read by `look_marker` as `look_approval`
        reads it, and the route from that answer is the look procedure's through the `look-answer` grader."""
        comment = {"id": 1, "author_association": "OWNER", "updated_at": "2026-01-01T00:00:00Z",
                   "body": look_marker.approval_body(1, 7, HEAD, "changes", "m2", words=None)}
        marker = look_marker.look_answer([comment], 1, 7, HEAD)
        reread = {"verdict": "needed", "answer": marker.fields["answer"], "words": look_marker.answer_words(marker)}

        result = replayed(*REREAD, ("reread", "needed", reread))

        self.assertEqual((reread["answer"], reread["words"]), ("changes", None))
        self.assertEqual(result.action, Stop("look", "owner-decision", "renew"))
        self.assertEqual(edges_of(result)[-2:], [("reread", "needed"), ("reasked", "wordless")])
        self.assertNotIn("owner-fix", {step for step, _ in edges_of(result)})

    def test_a_fix_with_no_commit_stops_at_look_fix(self):
        nothing = {"reply": {"status": "done", "notes": "nothing to change", "tests": [], "declines": []},
                   "same_head": {}}
        run = self.stubbed(body=LOOK_BODY, replies={"owner-fix": nothing, "owner-review": PASSING})
        procedures, pr, h1 = self.asked(run)
        self.changes(run, pr, h1)

        self.stopped(run, run.deliver(procedures), "look-fix", "owner-decision")

        self.assertIn(("owner-fixed", "unchanged"), run.transitions(self.newest(run)))
        self.assertNotIn("owner-review", self.keys(run))

    def test_review_findings_on_the_owner_fix_stop_look_fix_review_and_a_continue_publishes_nothing(self):
        findings = {"verdict": "findings", "findings": [FINDING]}
        run = self.stubbed(body=LOOK_BODY, replies={"owner-fix": FIXED, "owner-review": findings})
        procedures, pr, h1 = self.asked(run)
        self.changes(run, pr, h1)
        self.stopped(run, run.deliver(procedures), "look-fix-review", "owner-decision")
        self.assertEqual(run.origin_tip(run.branch), h1)

        self.stopped(run, run.deliver(procedures), "head-moved", "owner-decision")

        look = self.newest(run)
        self.assertIn(("looked", "moved"), run.transitions(look))
        self.assertNotIn("push", self.entered(run, look))
        self.assertEqual(run.origin_tip(run.branch), h1)
        self.assertEqual(run.pulls()[0]["headRefOid"], h1)


if __name__ == "__main__":
    unittest.main()
