"""Branch tests of the stops of the review route of the shipped `deliver` procedure: the review that is ineligible,
unavailable or unusable and the fix that reports no commit. Each is replayed in this process.

`engine_core.replay` walks the shipped `direct` procedure over prepared `entered` and `outcome` events (`tests/
engine_route_walk.py`): the core grades each decide step with the real `GRADERS` itself, and the action it takes next,
with the transitions it took, is what each test reads. The module's coverage judges the `direct` steps it names
(`JUDGED`) from those transitions and the outcomes the events carry; a step it names is walked here and run at step level
elsewhere (the independent review's own answers, a usage limit twice and an unsupported review, in
`tests/test_independent_review.py`; the tallies in `tests/test_engine_graders.py`). The independent review's replies
are the ones `independent_review.reply` builds. No repository is built and no child runs, so the module is `fast`."""

from __future__ import annotations

import json
import sys
import unittest

from agent_tools.delivery import engine_core, engine_reply, independent_review
from agent_tools.delivery.engine_core import Stop
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import LITE_CLEAN, SHA, DirectWalk, edges_of, fixed, reported
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import FINDING

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], unittest.TestCase)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], unittest.TestCase)


JUDGED = ("preflight", "implement", "implemented", "lite-group", "lite-review", "lite-independent", "lite-tally",
          "lite-fix", "lite-fixed")
STEPS = StepCoverage(PROCEDURES, ("direct",), only=JUDGED)

UNNAMED_LITE = dict(LITE_CLEAN, verdict="findings",
                    findings=[{"severity": "important", "file": "", "failing_input": "", "summary": "s",
                               "kind": "other"}])
LIMIT = independent_review.reply("unavailable", "runtime: You've hit your usage limit.")
UNSUPPORTED = independent_review.reply("none", "review.code is unsupported; no review was started")


class ReviewStopsTest(DirectWalk):
    def test_a_configured_independent_review_that_is_unavailable_stops_codex_unavailable(self):
        replay = self.direct(self.built(), self.lite_group(LITE_CLEAN, LIMIT))

        self.assertEqual(replay.action, Stop("codex-unavailable", "retry", "implemented"))
        self.assertIn(("lite-tally", "codex-unavailable"), edges_of(replay))
        delivered = self.deliver_through_direct_lane(replay)
        self.assertEqual(delivered.action, Stop("codex-unavailable", "retry", "direct-lane"))
        self.assertIn(("direct-lane", "codex-unavailable"), edges_of(delivered))

    def test_a_project_that_configures_no_independent_review_runs_the_review_alone(self):
        at_the_group = self.direct(self.built(), self.published("lite"))
        replay = self.direct(self.built(), self.lite_group(LITE_CLEAN, UNSUPPORTED))

        self.assertEqual(self.sessions(at_the_group), ["lite-review"])
        self.assertEqual(UNSUPPORTED["verdict"], "none")
        self.assertEqual(replay.action, engine_core.Done())
        self.assertIn(("lite-tally", "clean"), edges_of(replay))

    def test_an_unusable_review_is_asked_once_more_and_its_second_reply_is_used(self):
        once = self.direct(self.built(), self.lite_group(UNNAMED_LITE))

        self.assertEqual((type(once.action), once.action.step, once.action.visit),
                         (engine_core.RunGroup, "lite-group", 2))
        self.assertEqual(self.sessions(once), ["lite-review"])
        replay = self.direct(self.built(), self.lite_group(UNNAMED_LITE), self.lite_group(LITE_CLEAN, None))

        tallies = [edge for edge in edges_of(replay) if edge[0] == "lite-tally"]
        self.assertEqual(tallies, [("lite-tally", "unusable"), ("lite-tally", "clean")])
        self.assertEqual(replay.action, engine_core.Done())

    def test_a_second_unusable_review_stops_direct_review(self):
        replay = self.direct(self.built(), self.lite_group(UNNAMED_LITE), self.lite_group(UNNAMED_LITE, None))

        self.assertEqual(replay.action, Stop("direct-review", "owner-decision", "preflight"))
        self.assertEqual([edge for edge in edges_of(replay) if edge[0] == "lite-tally"],
                         [("lite-tally", "unusable"), ("lite-tally", "unusable")])
        self.assertNotIn("lite-fix", {step for step, _ in edges_of(replay)})

    def test_a_blocked_fix_stops_direct_fix_and_a_completed_one_with_no_commit_goes_on_to_the_brief_check(self):
        blocked = fixed(commit="", start_head=SHA, status="blocked")
        findings = dict(LITE_CLEAN, verdict="findings", findings=[FINDING])

        replay = self.direct(self.built(), self.lite_group(findings), self.marked("lite"),
                             reported("lite-fix", "blocked", blocked))

        self.assertEqual(replay.action, Stop("direct-fix", "owner-decision", "preflight"))
        self.assertIn(("lite-fixed", "not-done"), edges_of(replay))
        self.assertNotIn("lite-rereview", {step for step, _ in edges_of(replay)})
        unfixed = self.direct(self.built(), self.lite_group(findings), self.marked("lite"),
                              reported("lite-fix", "done", fixed(commit="", start_head=SHA)))
        self.assertIn(("lite-fixed", "done"), edges_of(unfixed))
        self.assertEqual((type(unfixed.action), unfixed.action.step), (engine_core.RunCall, "lite-repush"))

    def test_a_fix_that_reports_the_rule_it_could_not_pass_without_changing_stops_direct_fix_naming_it(self):
        """A guard of existing behaviour, not proof of this change: the engine already stops for
        the owner on any blocked fix reply, and this pins that for the rule-naming reply. The rule
        is named in the blocked reply's `notes`, which the reply schema accepts and the run stores;
        the stop's own detail names the step and the need, not the notes, and this test does not
        claim otherwise."""
        reason = "the delivery code's size cap: passing needs it raised, which a fixer never does"
        blocked = fixed(commit="", start_head=SHA, status="blocked", notes=reason)
        findings = dict(LITE_CLEAN, verdict="findings", findings=[FINDING])
        schema = json.loads((PROCEDURES / "direct-fix.reply.json").read_text(encoding="utf-8"))

        replay = self.direct(self.built(), self.lite_group(findings), self.marked("lite"),
                             reported("lite-fix", "blocked", blocked))

        self.assertIsNone(engine_reply.reply_problem(schema, blocked))
        self.assertEqual(replay.action, Stop("direct-fix", "owner-decision", "preflight"))
        self.assertIn(("lite-fixed", "not-done"), edges_of(replay))
        self.assertNotIn("lite-rereview", {step for step, _ in edges_of(replay)})


if __name__ == "__main__":
    unittest.main()
