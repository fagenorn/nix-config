"""Scenario tests for the refusals of the shipped outline route: an outline the engine refuses before or after its
design review and the shape of the outline procedures. Each case runs the engine as a child process against a built
fixture project, a fake tracker and a stubbed launcher (`tests/engine_stubbed_world.py`). The module's coverage judges
the steps of the outline procedures it judges (`JUDGED`)."""

from __future__ import annotations

import json
import sys
import unittest

from agent_tools.delivery import engine_session, issue_setup
from tests.engine_fixture import AdoptedFixtures
from tests.engine_outline_fixtures import NO_CARRIES, OUTLINE, TWO_CRITERIA_BODY, UNMAPPED, UNPROVEN, UNTESTED
from tests.engine_outline_scenario import STANDARD, OutlineScenario, procedure_document
from tests.engine_plan_fixtures import REFUSED_REPLIES, UNTESTED_PLAN_ENTRY
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_stubbed_world import StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_plan_facts_on_dotnet import PLAN_MEMBERS

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

PLAIN_BODY = ("Add a greet() function to the fixture module, next to `secrets/x.yaml`.\n\n"
              "## Acceptance criteria\n\n- AC1: greet() returns the greeting\n- AC2: greet() takes a name\n"
              "- AC3: greet() is documented\n")

NO_CRITERIA_BODY = "Add a greet() function to the fixture module, next to `secrets/x.yaml`.\n"

JUDGED = ("outline.criteria", "default.criteria", "outline.start", "outline.plan-preflight", "outline.outline", "outline.outline-mapped",
          "outline.outline-proven", "outline.outline-tested", "outline.outline-fix", "outline.fix-mapped", "outline.fix-proven",
          "outline.fix-tested",
          "outline.outline-read", "outline.design-review", "outline.design-graded", "outline.outline-note")
STEPS = StepCoverage(PROCEDURES, ("outline", "outline-build", "outline-slice", "default"), only=JUDGED)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class OutlineRefusalTest(OutlineScenario):
    def refused(self, replies: dict, **members) -> StubbedRun:
        run = self.outlined(replies, **members)
        self.finish(run, "plan-refused", "owner-decision")
        self.assertEqual(self.launched(run, "design-review"), [])
        return run

    def test_an_outline_over_the_comment_limit_is_reviewed_and_refused_only_at_publication(self):
        text = "x" * (issue_setup.PLAN_LIMIT + 1)
        run = self.outlined({"outline": dict(OUTLINE, approach=text)})

        self.finish(run, "plan-not-posted", "retry")

        reviews = self.launched(run, "design-review")
        self.assertEqual(len(reviews), 1)
        self.assertIn(text, reviews[0]["prompt"])
        self.assertEqual(self.launched(run, "build"), [])

    def test_a_criterion_with_no_slice_is_refused_before_the_design_review(self):
        self.refused({"outline": UNMAPPED, "outline-fix": UNMAPPED})

    def test_an_issue_criterion_missing_from_the_outline_is_refused_before_the_design_review(self):
        run = self.refused({"outline": OUTLINE, "outline-fix": OUTLINE}, body=TWO_CRITERIA_BODY)

        self.assertIn(("outline-mapped", "unmapped"), run.transitions(run.runs()[0]))

    def test_a_slice_with_no_proving_test_is_refused_before_the_design_review(self):
        run = self.refused({"outline": UNPROVEN, "outline-fix": UNPROVEN})

        self.assertIn(("outline-proven", "unproven"), run.transitions(run.runs()[0]))

    def test_a_slice_missing_a_plan_field_is_refused_before_design_review_on_the_outline_route(self):
        run = self.refused({"outline": UNTESTED, "outline-fix": UNTESTED})

        transitions = run.transitions(run.runs()[0])
        self.assertLess(transitions.index(("outline-tested", "untested")), transitions.index(("fix-tested", "untested")))
        fixes = self.launched(run, "outline-fix")
        self.assertEqual(len(fixes), 1)
        for field in ("decided_in", "extends", "expensive_reason"):
            self.assertIn(field, fixes[0]["prompt"])
        mended = self.outlined({"outline": UNTESTED, "outline-fix": OUTLINE})

        self.finish(mended, "done")

        self.assertIn(("fix-tested", "tested"), mended.transitions(mended.runs()[0]))
        self.assertEqual(len(self.launched(mended, "design-review")), 1)

    def test_a_slice_missing_a_plan_field_is_refused_before_design_review_on_the_default_route(self):
        run = self.outlined({"outline": UNTESTED, "outline-fix": UNTESTED})

        self.stopped(run, run.deliver(plan=None), "plan-refused", "owner-decision")

        transitions = run.transitions(run.runs()[0])
        self.assertLess(transitions.index(("outline-tested", "untested")), transitions.index(("fix-tested", "untested")))
        self.assertEqual(self.launched(run, "design-review"), [])
        self.assertEqual(len(self.launched(run, "outline-fix")), 1)
        mended = self.outlined({"outline": UNTESTED, "outline-fix": OUTLINE})

        done = mended.deliver(plan=None)

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(("fix-tested", "tested"), mended.transitions(mended.runs()[0]))
        self.assertEqual(len(self.launched(mended, "design-review")), 1)

    def test_a_blueprint_task_missing_a_plan_field_is_refused_before_plan_review(self):
        run = self.stubbed(body=STANDARD, replies={**REFUSED_REPLIES, "plan": UNTESTED_PLAN_ENTRY})

        self.stopped(run, run.deliver(plan="blueprint"), "plan-refused", "owner-decision")

        self.assertIn(("plan-tested", "untested"), run.transitions(run.runs()[0]))
        self.assertEqual(self.launched(run, "plan-review"), [])

    def test_an_issue_with_plain_ac_lines_stops_at_setup_on_the_outline_routes_before_any_session_and_passes_on_the_blueprint_route(self):
        for route, plan in (("outline", "outline"), ("default", None)):
            with self.subTest(route=route):
                run = self.outlined(body=PLAIN_BODY)

                line = self.stopped(run, run.deliver(plan=plan), "setup", "owner-decision")

                root = run.runs()[0]
                self.assertTrue(line["detail"].startswith(f"The {route} procedure stopped at step criteria with setup"))
                found = self.stored(root, "criteria")
                self.assertEqual(found["verdict"], "plain")
                self.assertIn("- [ ] [code|evidence|human|note] ... \u2014 measured: ...", found["detail"])
                self.assertEqual([e["step"] for e in run.events(root) if e["event"] == "step_entered"], ["criteria"])
                for directory in run.run_dirs():
                    if (directory / "events.jsonl").is_file():
                        kinds = {e["event"] for e in run.events(directory)}
                        self.assertNotIn("session_starting", kinds)
        blueprint = self.stubbed(body=PLAIN_BODY, replies=REFUSED_REPLIES)

        self.stopped(blueprint, blueprint.deliver(plan="blueprint"), "plan-refused", "owner-decision")

        entered = [e["step"] for e in blueprint.events(blueprint.runs()[0]) if e["event"] == "step_entered"]
        self.assertIn("start", entered)
        self.assertIn("plan", entered)
        self.assertNotIn("criteria", entered)

    def test_an_issue_with_no_checkbox_criteria_stops_at_setup_on_the_outline_routes_before_any_claim_or_session(self):
        named = [{"finding": "no acceptance criteria",
                  "restates": "the close-out criteria check, which finds no checkbox line under an Acceptance "
                              "criteria heading outside a fence"}]
        for route, plan in (("outline", "outline"), ("default", None)):
            with self.subTest(route=route):
                run = self.outlined(body=NO_CRITERIA_BODY)

                line = self.stopped(run, run.deliver(plan=plan), "setup", "owner-decision")

                root = run.runs()[0]
                self.assertTrue(line["detail"].startswith(
                    f"The {route} procedure stopped at step criteria with setup, which needs owner-decision. "
                    "no acceptance criteria restates the close-out criteria check"), line["detail"])
                self.assertEqual([e.get("named") for e in run.events(root) if e["event"] == "stop_reached"], [named])
                found = self.stored(root, "criteria")
                self.assertEqual(found["verdict"], "no-criteria")
                self.assertIn("no acceptance criteria", found["detail"])
                self.assertEqual([e["step"] for e in run.events(root) if e["event"] == "step_entered"], ["criteria"])
                for directory in run.run_dirs():
                    if (directory / "events.jsonl").is_file():
                        kinds = {e["event"] for e in run.events(directory)}
                        self.assertNotIn("session_starting", kinds)
                self.assertEqual(run.claims(), [])

    def test_the_outline_reply_has_exactly_the_ruled_members(self):
        schema = json.loads((PROCEDURES / "outline.reply.json").read_text("utf-8"))
        properties = schema["properties"]
        self.assertEqual(set(properties), {"status", "approach", "rejected", "slices", "criteria", "risks", "questions",
                                           "obsolete_facts", "problems"})
        self.assertEqual(properties["status"], {"enum": ["planned", "blocked", "no-longer-applies"]})
        slice_schema = properties["slices"]["items"]
        self.assertEqual(set(slice_schema["properties"]), {
            "n", "change", "files", "test", "assertion", "carries", "depends", "decided_in", "extends",
            "expensive_reason"})
        self.assertEqual(slice_schema["properties"]["carries"], {"type": "string"})
        self.assertEqual(slice_schema["properties"]["files"], {"type": "array", "items": {"type": "string"}})
        criterion = properties["criteria"]["items"]
        self.assertEqual(set(criterion["properties"]), {"id", "text", "kind", "slice"})
        self.assertEqual(criterion["properties"]["kind"], {"enum": ["code", "evidence", "human", "note"]})
        for node in (schema, slice_schema, criterion):
            self.assertIs(node["additionalProperties"], False)
            optional = ({"depends", "decided_in", "extends", "expensive_reason"} if node is slice_schema
                        else {"problems"} if node is schema else set())  # `problems` is optional on every reply (#2489)
            self.assertEqual(set(node["required"]), set(node["properties"]) - optional)
        self.assertEqual(properties["risks"], {"type": "array", "items": {"type": "string"}})
        self.assertEqual(properties["questions"], {"type": "array", "items": {"type": "string"}})

    def test_an_outline_reply_without_carries_on_a_slice_is_refused_before_the_design_review(self):
        run = self.outlined({"outline": NO_CARRIES})

        self.finish(run, "plan-failed", "retry")

        self.assertIn(("outline", "no-reply"), run.transitions(run.runs()[0]))
        self.assertEqual(self.launched(run, "design-review"), [])
        self.assertEqual(self.launched(run, "build"), [])

    def test_an_outline_session_at_its_role_bound_ends_at_plan_failed(self):
        run = self.outlined({"outline": {"reply": OUTLINE, "result": "max-budget"}})

        self.finish(run, "plan-failed", "retry")

        self.assertIn(("outline", "out-of-bounds"), run.transitions(run.runs()[0]))
        launches = self.launched(run, "outline")
        self.assertEqual(len(launches), 1)
        argv = launches[0]["argv"]
        self.assertEqual(argv[argv.index("--max-budget-usd") + 1], f"{engine_session.ROLE_BOUNDS['planner'].spend_usd:.2f}")
        self.assertEqual(argv[argv.index("--max-budget-usd") + 1], "15.00")

    def test_no_agent_step_of_the_outline_procedures_carries_a_per_step_value(self):
        for name in ("outline", "outline-build", "outline-slice"):
            allowed = PLAN_MEMBERS | {"worktree", "nonblank", "grounded"} | ({"max_visits"} if name in ("outline-build", "outline-slice") else set())
            for step in procedure_document(name)["steps"]:
                if step["kind"] == "agent":
                    self.assertLessEqual(set(step), allowed, f"{name}.{step['id']}")
                    self.assertEqual("grounded" in step, "no-longer-applies" in step.get("on", {}), f"{name}.{step['id']}")

    def test_no_command_step_of_the_outline_route_is_given_outline_or_setup_text(self):
        seen = 0
        for name in ("outline", "outline-build", "outline-lane", "outline-slice"):
            for step in procedure_document(name)["steps"]:
                if step["kind"] == "command" and str(step.get("subcommand", "")).startswith("outline-"):
                    seen += 1
                    for path in step["in"]:
                        self.assertTrue(path.startswith("run.") or path.endswith(".digest"), f"{name}.{step['id']}: {path}")
        self.assertEqual(seen, 10)


if __name__ == "__main__":
    unittest.main()
