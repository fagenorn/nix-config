"""Scenario tests for the review route of the shipped `deliver` procedure: the rule a finding cites, the declined
finding and the escalation to the full reviewer, each run as a whole stubbed `engine deliver` on the fixture project
(`tests/engine_stubbed_world.py`). The module checks the coverage of the `direct` steps it judges (`JUDGED`)."""

from __future__ import annotations

import json
import shutil
import sys
import unittest

from agent_tools.delivery import engine_session
from agent_tools.delivery.review_findings import Round, dispositions
from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES, unstructured_procedures
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import CLEAN_FULL, CLEAN_REREVIEW, FINDING, Scenario, committing, model_of
from tests.engine_stubbed_world import CLEAN_LITE, IMPLEMENTED, ROLES, StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


JUDGED = ("preflight", "implement", "implemented", "lite-group", "lite-review", "lite-independent", "full-group",
          "full-review", "full-independent", "lite-tally", "escalated", "escalated-tally", "full-tally", "lite-fix",
          "lite-fixed", "lite-rereview", "lite-settled")
STEPS = StepCoverage(PROCEDURES, ("direct",), only=JUDGED)


class ReviewRouteTest(Scenario):
    def reviewer_model(self, run: StubbedRun, name: str = "reviewer") -> str:
        return engine_session.read_role(ROLES, name).model

    def seed_bar(self, run: StubbedRun) -> None:
        bar = run.world.home / ".agents/standards/the-bar.md"
        bar.parent.mkdir(parents=True, exist_ok=True)
        bar.write_text("# The bar\n\n### B1. Defense in depth\n\nBody.\n", encoding="utf-8")

    def test_a_finding_citing_a_made_up_rule_is_stored_blanked_and_graded_the_same(self):
        minor = {"severity": "minor", "file": "fixture/farewell.py:2", "failing_input": "farewell('')",
                 "summary": "s", "kind": "other"}
        run = self.stubbed(replies={"lite-review": dict(
            CLEAN_LITE, findings=[dict(minor, rule="ZZ999"), dict(minor, rule="B1"), minor])})
        self.seed_bar(run)

        self.finish(run, "done")

        direct = self.child(run, "direct")
        self.assertEqual([f.get("rule") for f in self.stored(direct, "lite-review")["findings"]], ["", "B1", None])
        self.assertIn(("lite-review", "pass"), [(e["step"], e["outcome"]) for e in StubbedRun.events(direct)
                                                 if e["event"] == "outcome_graded"])
        self.assertIn(("lite-tally", "clean"), run.transitions(direct))

    def test_a_schema_that_admits_only_one_rule_value_keeps_the_reply_unblanked(self):
        minor = {"severity": "minor", "file": "fixture/farewell.py:2", "failing_input": "farewell('')",
                 "summary": "s", "kind": "other", "rule": "local"}
        run = self.stubbed(replies={"lite-review": dict(CLEAN_LITE, findings=[minor])})
        copy = run.tmp / "local-rule-procedures"
        shutil.copytree(PROCEDURES, copy)
        path = copy / "direct-review-lite.reply.json"
        schema = json.loads(path.read_text("utf-8"))
        schema["properties"]["findings"]["items"]["properties"]["rule"] = {"enum": ["local"]}
        path.write_text(json.dumps(schema) + "\n", encoding="utf-8")

        done = run.deliver(copy)

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        stored = self.stored(self.child(run, "direct"), "lite-review")["findings"]
        self.assertEqual([f.get("rule") for f in stored], ["local"])

    def test_a_declined_finding_takes_the_same_rounds_and_end_as_an_unstructured_one(self):
        reason = "farewell(None) is refused by the type checker at fixture/farewell.py:1"
        plain_finding = {k: v for k, v in FINDING.items() if k != "kind"}
        plain_second = dict(plain_finding, file="fixture/farewell.py:1", failing_input="farewell(None)")
        plain = self.stubbed(replies={
            "lite-review": dict(CLEAN_LITE, verdict="findings", findings=[plain_finding, plain_second]),
            "lite-fix": {"reply": {"status": "done", "notes": "the second finding is wrong: None never reaches it",
                                   "tests": []},
                         "commit": {"path": "fixture/second.py", "text": "SECOND = 2\n"}},
            "lite-rereview": CLEAN_REREVIEW})
        structured = self.stubbed(replies={
            "lite-review": dict(CLEAN_LITE, verdict="findings", findings=[
                dict(FINDING, kind="missing-test", rule="B1"),
                dict(FINDING, file="fixture/farewell.py:1", failing_input="farewell(None)", kind="weak-test")]),
            "lite-fix": committing("fixture/second.py", "SECOND = 2\n",
                                   declines=[{"finding": "lite-review:2", "reason": reason}]),
            "lite-rereview": CLEAN_REREVIEW})
        self.seed_bar(structured)

        done = plain.deliver(unstructured_procedures(plain.tmp))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(plain.line(done)["end"], "done")
        self.finish(structured, "done")

        stored = self.stored(self.child(structured, "direct"), "lite-review")["findings"]
        self.assertEqual([f.get("rule") for f in stored], ["B1", None])
        self.assertEqual(self.keys(plain), self.keys(structured))
        self.assertEqual(plain.transitions(self.child(plain, "direct")),
                         structured.transitions(self.child(structured, "direct")))
        rendered = self.launch(structured, "lite-rereview")["prompt"]
        control = self.launch(plain, "lite-rereview")["prompt"]
        self.assertIn(reason, rendered)
        self.assertNotIn(reason, control)
        self.assertEqual(rendered.count("lite-review:2"), control.count("lite-review:2") + 1)
        direct = self.child(structured, "direct")
        round_ = Round(reviews=(("lite-review", self.stored(direct, "lite-review")),
                                ("lite-independent", self.stored(direct, "lite-independent"))),
                       fix=self.stored(direct, "lite-fix"),
                       rereview=("lite-rereview", self.stored(direct, "lite-rereview")))
        self.assertEqual([(d.name, d.disposition) for d in dispositions([round_])],
                         [("lite-review:1", "fixed"), ("lite-review:2", "declined")])

    def test_a_change_marked_sensitive_is_reviewed_under_the_full_reviewer(self):
        implemented = dict(IMPLEMENTED, reply=dict(IMPLEMENTED["reply"], sensitive=True))
        run = self.stubbed(replies={"implement": implemented, "full-review": CLEAN_FULL})

        self.finish(run, "done")

        transitions = run.transitions(self.child(run, "direct"))
        for edge in (("implemented", "full"), ("full-group", "pass"), ("full-tally", "clean")):
            self.assertIn(edge, transitions)
        self.assertIn("full-review", self.keys(run))
        self.assertNotIn("lite-review", self.keys(run))
        self.assertEqual(model_of(self.launch(run, "full-review")), self.reviewer_model(run))

    def test_an_escalate_reply_is_followed_by_the_full_reviewer(self):
        run = self.stubbed(replies={"lite-review": dict(CLEAN_LITE, escalate=True),
                                     "escalated": CLEAN_FULL})

        self.finish(run, "done")

        transitions = run.transitions(self.child(run, "direct"))
        for edge in (("lite-tally", "escalate"), ("escalated", "pass"), ("escalated-tally", "clean")):
            self.assertIn(edge, transitions)
        keys = self.keys(run)
        self.assertLess(keys.index("lite-review"), keys.index("escalated"))
        self.assertEqual(model_of(self.launch(run, "escalated")), self.reviewer_model(run))


if __name__ == "__main__":
    unittest.main()
