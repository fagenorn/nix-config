"""Tests of the default entry of `engine deliver`: with no `--plan` the lane step sends a small issue to the small route
(`direct`) and a planned issue to the outline route, and `--plan blueprint` and `--plan outline` each run their own
route.

The one whole delivery here is reference row 3 of the test pass, the outline route: a planned issue run as a stubbed
`engine deliver` child process against a built fixture project, a fake tracker and a stubbed launcher
(`tests/engine_stubbed_world.py`). Every other branch is the step that decides it, replayed in this process:
`engine_core.replay` walks the shipped `default`, `deliver` and `outline` procedures over prepared `entered` and
`outcome` events (`tests/engine_route_walk.py`), the core grading the lane, the route and the look gate with the real
`GRADERS` itself, and a re-entry after a stop is the `reentered` event the stop's own `reenter` names. That a `--plan`
runs its own entry procedure, and none the default one, is `tests/test_engine_deliver_on_dotnet.py`'s
`test_each_plan_runs_its_own_entry_and_no_plan_runs_the_default_entry`; the branches of the outline route are
`tests/test_engine_outline_route_steps.py` and `tests/test_engine_outline_build.py`."""

from __future__ import annotations

import sys
import unittest

from agent_tools.delivery import engine_core
from agent_tools.delivery.engine_core import Done, RunCall, StartSession, Stop
from tests.engine_fixture import AdoptedFixtures
from tests.engine_outline_fixtures import DESIGN_PASS, OUTLINE
from tests.engine_outline_scenario import STANDARD, OutlineScenario, procedure_document, procedure_of
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import ARM_OFF, Replayed, reported
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import LOOK_BODY, Scenario
from tests.engine_stubbed_world import DEFAULT_BODY
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_outline_route_steps import CRITERIA, FIRST_READ, INPUTS, PREFLIGHT, START, called

TIER = "integration"  # the whole delivery builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()

JUDGED = ("default.start", "default.issue", "default.lane", "default.plan-preflight", "default.outline",
          "default.outline-mapped", "default.outline-proven", "default.outline-tested", "default.outline-read", "default.design-review",
          "default.design-graded", "default.outline-note", "default.route", "default.direct-lane", "default.build",
          "default.verification", "default.look-gate", "default.looking", "default.land-gate", "default.landing", "default.closing")
STEPS = StepCoverage(PROCEDURES, ("default",), only=JUDGED)
LANE_PATHS = {"secrets": ["secrets/"]}  # the fixture project's lane paths
ARMED = reported("review-arm", "off", ARM_OFF)  # the one-review route of a run with the switch off (issue 2485)


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], (Scenario, Replayed))


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], (Scenario, Replayed))


def read_issue(body: str, marked: bool = False, lane_paths: dict | None = LANE_PATHS,
               criteria: bool = True) -> list[dict]:
    """The events of the entry's setup, up to the issue read the lane is judged from; the blueprint entry has no
    criteria step."""
    return ((reported("criteria", "clear", CRITERIA) if criteria else []) + reported("start", "done", START)
            + reported("issue", "read", {"body": body, "marked": marked, "lane_paths": lane_paths}))


def synced(step: str) -> list[dict]:
    """A stack-sync or landing-gate step of an issue that is not stacked: it answers `free`."""
    return reported(step, "free", {"verdict": "free", "detail": "the run is not stacked"})


def outlined() -> list[dict]:
    """The events of a planned issue's outline, passed by its design review and posted, with the syncs before the
    planning and the routing."""
    return (synced("stack-sync-plan") + reported("plan-preflight", "clear", PREFLIGHT) + reported("outline", "planned", OUTLINE)
            + reported("outline-read", "read", FIRST_READ) + reported("design-review", "pass", DESIGN_PASS)
            + reported("outline-note", "posted") + synced("stack-sync-route"))


class DefaultEntryWalk(Replayed):
    def default(self, *events: list[dict]) -> engine_core.Replay:
        return self.replay("default", INPUTS, *events)

    def edges(self, replay: engine_core.Replay) -> list[tuple[str, str]]:
        return [(taken.step, taken.outcome) for taken in replay.transitions]


class DefaultEntryRouteTest(DefaultEntryWalk):
    def test_with_no_plan_a_small_issue_runs_the_small_route(self):
        asked = self.default(read_issue(DEFAULT_BODY), synced("stack-sync-route"))

        done = self.default(read_issue(DEFAULT_BODY), synced("stack-sync-route"), ARMED, called("direct-lane", "done"),
                            synced("stack-sync-verify"), called("verification", "done"),
                            synced("land-gate"), called("landing", "done"), called("closing", "done"))

        self.assertEqual(self.edges(asked), [("criteria", "clear"), ("start", "done"), ("issue", "read"),
                                             ("lane", "direct"), ("stack-sync-route", "free"), ("route", "direct")])
        self.assertEqual((asked.action.step, asked.action.command), ("review-arm", "issue-setup"))
        self.assertEqual(self.edges(done)[3:], [("lane", "direct"), ("stack-sync-route", "free"), ("route", "direct"),
                                                ("review-arm", "off"), ("direct-lane", "done"), ("stack-sync-verify", "free"),
                                                ("verification", "done"), ("look-gate", "unmarked"),
                                                ("land-gate", "free"), ("landing", "done"), ("closing", "done")])
        self.assertEqual(done.action, Done())
        self.assertNotIn("outline", [step for step, _ in self.edges(done)])

    def test_with_no_plan_a_planned_issue_goes_through_the_outline_to_the_outline_build(self):
        replay = self.default(read_issue(STANDARD), outlined())

        self.assertEqual(self.edges(replay)[3:6], [("lane", "standard"), ("stack-sync-plan", "free"), ("plan-preflight", "clear")])
        self.assertEqual(self.edges(replay)[-3:], [("outline-note", "posted"), ("stack-sync-route", "free"), ("route", "standard")])
        self.assertIsInstance(replay.action, RunCall)
        self.assertEqual((replay.action.step, replay.action.procedure), ("build", "outline-build"))

    def test_plan_blueprint_plans_the_issue_in_its_blueprint_route_and_never_outlines_it(self):
        deliver = self.replay("deliver", INPUTS, read_issue(STANDARD, criteria=False), reported("plan-preflight", "clear", PREFLIGHT))

        self.assertIsInstance(deliver.action, StartSession)
        self.assertEqual((deliver.action.step, deliver.action.role), ("plan", "planner"))
        self.assertNotIn("outline", [item["id"] for item in procedure_document("deliver")["steps"]])
        self.assertEqual(procedure_document("deliver")["steps"][0]["id"], "start")

    def test_plan_outline_plans_a_small_issue_too(self):
        replay = self.replay("outline", INPUTS, read_issue(DEFAULT_BODY), reported("plan-preflight", "clear", PREFLIGHT))

        self.assertEqual((replay.action.step, replay.action.role), ("outline", "planner"))
        self.assertNotIn("direct-lane", [item["id"] for item in procedure_document("outline")["steps"]])

    def test_a_rerun_after_an_ineligible_stop_grades_the_lane_again_on_what_the_repository_says_now(self):
        stopped = self.default(read_issue(DEFAULT_BODY), synced("stack-sync-route"), ARMED, called("direct-lane", "ineligible"))
        again = self.default(read_issue(DEFAULT_BODY), synced("stack-sync-route"), ARMED, called("direct-lane", "ineligible"),
                             [{"type": "reentered", "step": stopped.action.reenter}],
                             reported("issue", "read", {"body": DEFAULT_BODY, "marked": False, "lane_paths": None}))

        self.assertEqual(stopped.action, Stop("ineligible", "owner-decision", "issue"))
        # a decide step is no entered step
        self.assertEqual(self.edges(again), [("issue", "read"), ("lane", "standard")])
        self.assertEqual(again.action.step, "stack-sync-plan")

    def test_with_no_plan_a_marked_issue_stops_at_awaiting_look_with_the_look_gate_marked(self):
        replay = self.default(read_issue(LOOK_BODY, marked=True), outlined(), called("build", "done"),
                              synced("stack-sync-verify"), called("verification", "done"),
                              called("looking", "awaiting-look"))

        self.assertIn(("lane", "standard"), self.edges(replay))
        self.assertIn(("look-gate", "marked"), self.edges(replay))
        self.assertEqual(replay.action, Stop("awaiting-look", "owner-look", "looking"))


class DefaultEntryTest(OutlineScenario):
    def test_with_no_plan_a_planned_issue_runs_the_outline_route(self):
        run = self.outlined(reads=True)

        done = run.deliver(plan=None)

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        entered = self.entered(run, run.runs()[0])
        self.assertEqual(procedure_of(run.runs()[0]), "default")
        for step in ("outline", "design-review", "build"):
            self.assertIn(step, entered)
        for step in ("plan", "direct-lane"):
            self.assertNotIn(step, entered)
        self.assertEqual(len(self.named(run, "outline-build")), 1)
        self.assertEqual(self.named(run, "direct"), [])


class DefaultShapeTest(unittest.TestCase):
    def test_the_default_entry_judges_the_lane_and_retries_an_unreadable_issue_and_outline_plans_every_issue(self):
        default = procedure_document("default")
        step = {item["id"]: item for item in default["steps"]}
        self.assertEqual(step["issue"]["on"], {"read": "lane", "error": "no-lane", "refused": "no-lane"})
        self.assertEqual(default["stops"]["no-lane"], {"need": "retry", "reenter": "issue"})
        self.assertEqual(step["lane"]["on"], {"direct": "stack-sync-route", "standard": "stack-sync-plan"})
        self.assertEqual(step["route"]["on"], {"direct": "review-arm", "standard": "build"})
        # an ineligible stop reads the issue again, so a rerun grades the lane on what the issue and repository say now
        self.assertEqual(default["stops"]["ineligible"],
                         {"need": "owner-decision", "reenter": "issue", "answerable": False})
        outline = procedure_document("outline")
        self.assertEqual({item["id"]: item for item in outline["steps"]}["issue"]["on"]["read"], "plan-preflight")
        self.assertNotIn("lane", [item["id"] for item in outline["steps"]])


if __name__ == "__main__":
    unittest.main()
