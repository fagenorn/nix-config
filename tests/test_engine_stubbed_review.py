"""Branch tests of the review route of the shipped `deliver` procedure: the rule a finding cites, the declined finding and
the escalation to the full reviewer. Each is replayed or run in this process.

`engine_core.replay` walks the shipped `direct` procedure over prepared `entered` and `outcome` events (`tests/
engine_route_walk.py`): the core grades each decide step with the real `GRADERS` itself, and the action it takes next,
with the transitions it took, is what each test reads. The module's coverage judges the `direct` steps it names
(`JUDGED`) from those transitions and the outcomes the events carry; a step it names is walked here and decided at step
level in `tests/test_engine_graders.py` and `tests/test_engine_direct_procedures.py`.

The rule a finding cites is blanked by the shell when it stores a session's reply, so those two tests run the shell's
own `engine_shell.deliver` in this process over a one-step procedure built on the shipped lite review schema, with the
launcher stand-in answering the one session. No repository is built for the replayed tests; the whole stubbed
deliveries of `tests/test_engine_stubbed_run_on_dotnet.py` and `tests/test_engine_stubbed_review_fixes_on_dotnet.py` keep the route the
engine's shell takes between the steps."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import engine_core, engine_session, engine_shell
from agent_tools.delivery.review_findings import Round, dispositions
from tests.engine_procedure_copies import PROCEDURES, unstructured_procedures
from tests.engine_route_walk import (FINDING, FULL_CLEAN, LITE_CLEAN, REREVIEW_CLEAN, DirectWalk, edges_of, fixed,
                                     reported)
from tests.engine_step_coverage import StepCoverage
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_deliver_on_dotnet import EngineProject
from tests.test_engine_session import agent_step, canned_result, copy_roles, install_stub, write_procedures

TIER = "integration"  # two cases run the engine's shell over a one-step procedure on a built project


def setUpModule() -> None:
    install_platform_manifest_in_environ()


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], unittest.TestCase)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], unittest.TestCase)


JUDGED = ("preflight", "implement", "implemented", "lite-group", "lite-review", "lite-independent", "full-group",
          "full-review", "full-independent", "lite-tally", "escalated", "escalated-tally", "full-tally", "lite-fix",
          "lite-fixed", "lite-rereview", "lite-settled")
STEPS = StepCoverage(PROCEDURES, ("direct",), only=JUDGED)

MINOR = {"severity": "minor", "file": "fixture/farewell.py:2", "failing_input": "farewell('')", "summary": "s",
         "kind": "other"}
BAR = "# The bar\n\n### B1. Defense in depth\n\nBody.\n"


class RuleBlankingTest(DirectWalk):
    """The shell stores a lite review's reply with each rule no standards layer defines blanked."""

    def reviewed(self, reply: dict, schema: dict | None = None, bar: bool = True) -> dict:
        """The result the shell stored for a one-step `lite-review` the launcher stand-in answered with `reply`, the
        platform standards holding the bar (rule B1) unless `bar` is false."""
        project = EngineProject(self)
        project.env.pop("CLAUDE_ACCOUNT", None)
        copy_roles(project, "reviewer-lite")
        if bar:
            path = project.world.home / ".agents/standards/the-bar.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(BAR, encoding="utf-8")
        schema = schema or json.loads((PROCEDURES / "direct-review-lite.reply.json").read_text("utf-8"))
        install_stub(project, canned_result(structured_output=reply))
        step = agent_step("lite-review", "reviewer-lite", {"pass": "done", "findings": "done"},
                          outcome_from="verdict")
        procedures = write_procedures(project, [step], files={"draft.md": "Review issue {{run.issue}}.\n",
                                                              "draft.reply.json": json.dumps(schema)})
        with project.inside():
            code, line = engine_shell.deliver(1514, procedures)
        self.assertEqual((code, line["end"]), (0, "done"), line)
        (run,) = project.runs()
        self.graded = [e["outcome"] for e in project.events(run) if e["event"] == "outcome_graded"]
        return json.loads((run / "results/lite-review.1.json").read_text("utf-8"))

    def test_a_finding_citing_a_made_up_rule_is_stored_blanked_and_graded_the_same(self):
        stored = self.reviewed(dict(LITE_CLEAN, findings=[dict(MINOR, rule="ZZ999"), dict(MINOR, rule="B1"), MINOR]))

        self.assertEqual([f.get("rule") for f in stored["findings"]], ["", "B1", None])
        self.assertEqual(self.graded, ["pass"])
        replay = self.direct(self.built(), self.lite_group(stored))
        self.assertIn(("lite-tally", "clean"), edges_of(replay))
        self.assertEqual(replay.action, engine_core.Done())

    def test_a_schema_that_admits_only_one_rule_value_keeps_the_reply_unblanked(self):
        schema = json.loads((PROCEDURES / "direct-review-lite.reply.json").read_text("utf-8"))
        schema["properties"]["findings"]["items"]["properties"]["rule"] = {"enum": ["local"]}

        stored = self.reviewed(dict(LITE_CLEAN, findings=[dict(MINOR, rule="local")]), schema, bar=False)

        self.assertEqual([f.get("rule") for f in stored["findings"]], ["local"])


class ReviewRouteTest(DirectWalk):
    def test_a_declined_finding_takes_the_same_rounds_and_end_as_an_unstructured_one(self):
        reason = "farewell(None) is refused by the type checker at fixture/farewell.py:1"
        plain_first = {k: v for k, v in FINDING.items() if k != "kind"}
        plain_second = dict(plain_first, file="fixture/farewell.py:1", failing_input="farewell(None)")
        plain_review = dict(LITE_CLEAN, verdict="findings", findings=[plain_first, plain_second])
        plain_fix = fixed(notes="the second finding is wrong: None never reaches it")
        del plain_fix["declines"]
        structured_review = dict(LITE_CLEAN, verdict="findings", findings=[
            dict(FINDING, kind="missing-test", rule="B1"),
            dict(FINDING, file="fixture/farewell.py:1", failing_input="farewell(None)", kind="weak-test")])
        structured_fix = fixed(declines=[{"finding": "lite-review:2", "reason": reason}])
        untouched = unstructured_procedures(Path(self.enterContext(tempfile.TemporaryDirectory())))

        def route(review: dict, fix: dict, procedures: Path) -> tuple:
            to_the_fix = [self.built(), self.lite_group(review), self.marked("lite"),
                          reported("lite-fix", "done", fix),
                         self.repushed("lite")]
            at_the_rereview = self.direct(*to_the_fix, procedures=procedures)
            landed = self.direct(*to_the_fix, reported("lite-rereview", "pass", REREVIEW_CLEAN),
                                 procedures=procedures)
            return at_the_rereview.action, landed

        plain_action, plain = route(plain_review, plain_fix, untouched)
        structured_action, structured = route(structured_review, structured_fix, PROCEDURES)

        self.assertEqual((plain.action, structured.action), (engine_core.Done(), engine_core.Done()))
        self.assertEqual(edges_of(plain), edges_of(structured))
        self.assertEqual(edges_of(structured)[-2:], [("lite-rereview", "pass"), ("lite-settled", "clean")])
        for action, procedures in ((plain_action, untouched), (structured_action, PROCEDURES)):
            self.assertEqual((type(action), action.step), (engine_core.StartSession, "lite-rereview"))
        rendered, control = (engine_session.render_prompt((procedures / action.prompt).read_text("utf-8"),
                                                          action.args)
                             for action, procedures in ((structured_action, PROCEDURES), (plain_action, untouched)))
        self.assertIn(reason, rendered)
        self.assertNotIn(reason, control)
        self.assertEqual(rendered.count("lite-review:2"), control.count("lite-review:2") + 1)
        round_ = Round(reviews=(("lite-review", structured_review),
                                ("lite-independent", {"verdict": "pass", "findings": []})),
                       fix=structured_fix, rereview=("lite-rereview", REREVIEW_CLEAN))
        self.assertEqual([(d.name, d.disposition) for d in dispositions([round_])],
                         [("lite-review:1", "fixed"), ("lite-review:2", "declined")])
        self.assertEqual([f.get("rule") for f in structured_review["findings"]], ["B1", None])

    def test_a_change_marked_sensitive_is_reviewed_under_the_full_reviewer(self):
        built = self.built(sensitive=True)

        at_the_group = self.direct(built, self.published("full"))
        replay = self.direct(built, self.full_group(FULL_CLEAN))

        self.assertEqual(self.sessions(at_the_group), ["full-review"])
        (member,) = [m for m in at_the_group.action.members if isinstance(m, engine_core.StartSession)]
        self.assertEqual(member.role, "reviewer")
        edges = edges_of(replay)
        for edge in (("implemented", "full"), ("full-group", "pass"), ("full-tally", "clean")):
            self.assertIn(edge, edges)
        self.assertEqual(replay.action, engine_core.Done())
        self.assertNotIn("lite-group", {step for step, _ in edges})

    def test_an_escalate_reply_is_followed_by_the_full_reviewer(self):
        escalating = dict(LITE_CLEAN, escalate=True)

        replay = self.direct(self.built(), self.lite_group(escalating))
        landed = self.direct(self.built(), self.lite_group(escalating), reported("escalated", "pass", FULL_CLEAN))

        self.assertEqual((type(replay.action), replay.action.step, replay.action.role),
                         (engine_core.StartSession, "escalated", "reviewer"))
        edges = edges_of(landed)
        for edge in (("lite-tally", "escalate"), ("escalated", "pass"), ("escalated-tally", "clean")):
            self.assertIn(edge, edges)
        self.assertLess(edges.index(("lite-tally", "escalate")), edges.index(("escalated-tally", "clean")))
        self.assertEqual(landed.action, engine_core.Done())


if __name__ == "__main__":
    unittest.main()
