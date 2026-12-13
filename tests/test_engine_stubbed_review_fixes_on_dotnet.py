"""Tests of the fixes of the review route of the shipped `deliver` procedure: the one fix of the findings of an
escalated, a full or a lite review.

The escalated review's fix is reference row 6 of the test pass (issue 2061): the one whole stubbed `engine deliver` on the
fixture project (`tests/engine_stubbed_world.py`) this module keeps, from the escalation to the landed fix. It keeps two
more whole stubbed deliveries of the independent review's fallback (issue 2112): a usage-limited Codex review that runs
on a Claude reviewer and goes on to its checks, and a run stopped `codex-unavailable` that continues through the
fallback on a plain continue. Its fourth kept delivery runs with the `review-calibration` trial switch on (issue 2484):
its run is the on record the owner's look quotes. The off arm is today's walk, which
`test_findings_of_the_escalated_review_are_fixed_once_and_land_after_a_clean_rereview` and `ReviewFixesTest` already
cover, so the off arm adds no delivery. The full
review's fix, a re-review restating a fixed finding and an ineligible reply are replayed in this process:
`engine_core.replay` walks the shipped `direct` procedure over prepared `entered` and `outcome` events
(`tests/engine_route_walk.py`), the core grades each decide step with the real `GRADERS` itself, and the action it takes
next, with the transitions it took, is what each test reads; those steps are decided at step level in
`tests/test_engine_graders.py` and `tests/test_engine_direct_procedures.py`. The module checks the coverage of the `direct`
steps it judges (`JUDGED`) from the kept delivery's runs and those replays together."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

from agent_tools.delivery import (codex_review_effort, engine_core, engine_rounds, engine_trials, independent_review,
                                  rereview_brief)
from agent_tools.delivery.engine_core import Stop
from tests.engine_fixture import AdoptedFixtures
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import (FINDING, FULL_CLEAN, LITE_CLEAN, PREFLIGHT, REREVIEW_CLEAN, SHA, UNMEASURED,
                                     DirectWalk, Replayed, edges_of, fixed, preflighted, reported)
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import CLEAN_REREVIEW, Scenario, committing, full_findings, lite_findings
from tests.engine_stubbed_world import CLEAN_LITE, IMPLEMENTED
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # the kept delivery builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
LIMITED = {"stdout": json.dumps({"status": 1, "error": "You've hit your usage limit. Try again at 12:27."}),
           "exit": 1}
CLEAN_REVIEW = {"review": "## Critical\nNone.\n## Important\nNone.\n## Minor\nNone.\n"}
STYLE_SUMMARY = "I1 fixture/farewell.py:2 the helper name is vague."
FAULT_SUMMARY = "I2 fixture/farewell.py:3 farewell('') drops the greeting."


def codex_answer(*findings: str) -> dict:
    """One stand-in companion answer: each finding an important bullet that ends with its class."""
    bullets = "".join(f"- {text}\n" for text in findings) or "None.\n"
    raw = f"## Critical\nNone.\n## Important\n{bullets}## Minor\nNone.\n"
    runtime = {"model": independent_review.MODEL, "reasoningEffort": codex_review_effort.EFFORT}
    return {"stdout": json.dumps({"status": 0, "touchedFiles": [], "runtime": runtime, "rawOutput": raw}), "exit": 0}


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], unittest.TestCase)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], unittest.TestCase)


JUDGED = ("preflight", "implement", "implemented", "lite-group", "lite-review", "lite-independent", "full-group",
          "full-review", "full-independent", "lite-tally", "escalated", "escalated-tally", "full-tally", "lite-fix",
          "escalated-fix", "full-fix", "lite-fixed", "escalated-fixed", "full-fixed", "lite-rereview",
          "escalated-rereview", "full-rereview", "lite-settled", "escalated-settled", "full-settled",
          "escalated-repush", "full-repush", "escalated-reprove", "full-reprove", "lite-brief", "escalated-brief",
          "full-brief", "lite-mark", "escalated-mark", "full-mark", "escalated-reprove-gate")
STEPS = StepCoverage(PROCEDURES, ("direct",), only=JUDGED)


class ReviewRouteTest(Scenario):
    def test_findings_of_the_escalated_review_are_fixed_once_and_land_after_a_clean_rereview(self):
        fix = committing("fixture/second.py", "SECOND = 2\n")
        run = self.stubbed(replies={"lite-review": dict(CLEAN_LITE, escalate=True), "escalated": full_findings(),
                                     "escalated-fix": fix, "escalated-rereview": CLEAN_REREVIEW})

        self.finish(run, "done")

        transitions = run.transitions(self.child(run, "direct"))
        for edge in (("escalated-tally", "findings"), ("escalated-fixed", "done"), ("escalated-settled", "clean")):
            self.assertIn(edge, transitions)
        keys = self.keys(run)
        self.assertEqual(keys.count("escalated-fix"), 1)
        self.assertLess(keys.index("escalated"), keys.index("escalated-fix"))
        self.assertLess(keys.index("escalated-fix"), keys.index("escalated-rereview"))
        landed = run.world.git(run.fixture.root, "--git-dir", run.bare, "show", "main:fixture/second.py")
        self.assertEqual(landed, "SECOND = 2\n")

    def test_a_usage_limited_independent_review_runs_on_claude_goes_on_and_is_named_in_the_pull_request_body(self):
        run = self.stubbed(review_code=[LIMITED], replies={"independent-fallback": CLEAN_REVIEW})

        self.finish(run, "done")

        self.assertIn("independent-fallback", self.keys(run))
        child = self.child(run, "direct")
        transitions = run.transitions(child)
        independent = next(step for step in ("lite-independent", "full-independent") if step in run.visited())
        self.assertTrue(any(step in ("lite-tally", "full-tally") and outcome == "clean"
                            for step, outcome in transitions), transitions)
        self.assertTrue(self.child(run, "verify").is_dir())  # the verify procedure ran after the review
        self.assertNotIn("codex-unavailable", {outcome for _, outcome in transitions})
        stored = self.stored(child, independent)
        self.assertEqual(stored["verdict"], "pass")
        self.assertIn("hit your usage limit", stored["fallback"]["reason"])
        body = run.pulls()[0]["body"]
        self.assertTrue(body.startswith("Closes #41. Delivered by the engine. Independent review: ran on "
                                        "Claude because Codex was unavailable: "), body)
        self.assertIn("hit your usage limit", body)

    def test_a_run_stopped_codex_unavailable_continues_through_the_fallback_on_a_plain_continue(self):
        run = self.stubbed(review_code=[LIMITED])

        self.finish(run, "codex-unavailable", "retry")
        # the new direct child runs its steps again: the first child's commit cannot be made twice
        run.answer("implement#2", {"reply": IMPLEMENTED["reply"], "same_head": {}})
        run.answer("independent-fallback", CLEAN_REVIEW)
        self.finish(run, "done")

        child = self.child(run, "direct", last=True)
        independent = next(step for step in ("lite-independent", "full-independent") if step in run.visited())
        self.assertIn("fallback", self.stored(child, independent))

    def test_with_review_calibration_on_only_the_codex_fault_starts_the_fix_round_and_the_held_style_finding_is_named_on_the_pull_request(self):
        style = f"{STYLE_SUMMARY} confidence: high; unknowns: none; class: style"
        fault = f"{FAULT_SUMMARY} confidence: high; unknowns: none; class: fault"
        run = self.stubbed(review_code=[codex_answer(style, fault), codex_answer()],
                           replies={"lite-review": CLEAN_LITE,
                                    "lite-fix": committing("fixture/second.py", "SECOND = 2\n"),
                                    "lite-rereview": CLEAN_REREVIEW})
        run.env[engine_trials.ENV] = "review-calibration"

        self.finish(run, "done")

        child = self.child(run, "direct")
        self.assertEqual(run.events(child)[0]["trials"], {"one-builder": False, "review-calibration": True})
        stored = self.stored(child, "lite-independent")
        self.assertEqual([found["summary"] for found in stored["findings"]], [fault])
        self.assertEqual([(found["class"], found["summary"]) for found in stored["held"]], [("style", style)])
        self.assertEqual((stored["verdict"], stored["detail"]), ("findings", "1 findings, 1 held as not a fault"))
        self.assertIs(stored["calibrated"], True)
        self.assertIn(("lite-tally", "findings"), run.transitions(child))
        self.assertEqual(self.keys(run).count("lite-fix"), 1)
        brief = self.launch(run, "lite-fix")["prompt"]
        self.assertIn(FAULT_SUMMARY, brief)
        self.assertNotIn(STYLE_SUMMARY, brief)
        body = run.pulls()[0]["body"]
        self.assertIn("Review calibration: on; the independent review held 1 findings as not a fault, which started no "
                      f"fix round and stay stored with the run: important style: {style}", body)


class ReviewFixesTest(DirectWalk):
    def test_findings_of_the_full_review_of_a_sensitive_change_are_fixed_once_and_land_after_a_clean_rereview(self):
        built = self.built(sensitive=True)
        findings = dict(FULL_CLEAN, verdict="findings", findings=[FINDING])

        at_the_mark = self.direct(built, self.full_group(findings))
        at_the_fix = self.direct(built, self.full_group(findings), self.marked("full"))
        at_the_repush = self.direct(built, self.full_group(findings), self.marked("full"),
                                    reported("full-fix", "done", fixed()))
        at_the_brief = self.direct(built, self.full_group(findings), self.marked("full"),
                                   reported("full-fix", "done", fixed()), reported("full-repush", "done",
                                                                                    Replayed.ended("done")),
                                   reported("full-reprove", "unmeasured", UNMEASURED))
        at_the_rereview = self.direct(built, self.full_group(findings), self.marked("full"),
                                      reported("full-fix", "done", fixed()), self.repushed("full"))
        replay = self.direct(built, self.full_group(findings), self.marked("full"),
                             reported("full-fix", "done", fixed()),
                             self.repushed("full"), reported("full-rereview", "pass", REREVIEW_CLEAN))

        self.assertEqual((type(at_the_mark.action), at_the_mark.action.step), (engine_core.RunCommand, "full-mark"))
        self.assertEqual((type(at_the_fix.action), at_the_fix.action.step, at_the_fix.action.role),
                         (engine_core.StartSession, "full-fix", "implementer"))
        self.assertEqual((type(at_the_repush.action), at_the_repush.action.step, at_the_repush.action.procedure),
                         (engine_core.RunCall, "full-repush", "publish"))
        self.assertEqual((type(at_the_brief.action), at_the_brief.action.step),
                         (engine_core.RunCommand, "full-brief"))
        self.assertEqual((at_the_rereview.action.step, at_the_rereview.action.role), ("full-rereview", "reviewer-lite"))
        edges = edges_of(replay)
        for edge in (("implemented", "full"), ("full-tally", "findings"), ("full-mark", "read"), ("full-fixed", "done"),
                     ("full-repush", "done"), ("full-brief", "filled"), ("full-settled", "clean")):
            self.assertIn(edge, edges)
        self.assertNotIn("lite-group", {step for step, _ in edges})
        self.assertEqual([step for step, _ in edges].count("full-fix"), 1)
        self.assertEqual(replay.action, engine_core.Done())

    def test_a_reprove_of_the_escalated_fix_that_still_passes_stops_at_its_gate_naming_the_test(self):
        passing = {"verdict": "passing", "measured": True, "reason": "", "passing": ["checks/check_a.py"], "tests": [],
                   "named": [{"finding": "checks/check_a.py", "restates": "a test that passes without the change"}]}

        replay = self.direct(self.built(), self.lite_group(dict(LITE_CLEAN, escalate=True)),
                             reported("escalated", "findings", full_findings()), self.marked("escalated"),
                             reported("escalated-fix", "done", fixed()),
                             reported("escalated-repush", "done", Replayed.ended("done")),
                             reported("escalated-reprove", "passing", passing))

        self.assertEqual(edges_of(replay)[-2:], [("escalated-reprove", "passing"), ("escalated-reprove-gate", "stop")])
        self.assertEqual(replay.action, Stop("test-passes", "owner-decision", "prove-answer"))

    def test_a_re_review_restating_the_fixed_finding_stops_direct_review(self):
        findings = dict(LITE_CLEAN, verdict="findings", findings=[FINDING])
        restating = {"verdict": "findings", "findings": [dict(FINDING, restates="lite-review:1")]}

        replay = self.direct(self.built(), self.lite_group(findings), self.marked("lite"),
                             reported("lite-fix", "done", fixed()),
                             self.repushed("lite"), reported("lite-rereview", "findings", restating))

        self.assertEqual(replay.action, Stop("direct-review", "owner-decision", "preflight"))
        edges = edges_of(replay)
        self.assertEqual([step for step, _ in edges].count("lite-fix"), 1)
        self.assertEqual(edges[-1], ("lite-settled", "restated"))
        named = engine_rounds.stop_names(Path("."), [], replay.transitions[-1])
        self.assertEqual([(entry["finding"], entry["restates"]) for entry in named],
                         [("lite-rereview:1", "lite-review:1")])
        self.assertEqual(engine_rounds.named_sentence(named), " lite-rereview:1 restates lite-review:1.")

    def test_an_ineligible_reply_stops_with_no_review_started(self):
        refused = {"status": "blocked", "start_head": SHA, "commit": SHA, "notes": "n", "acceptance": [],
                   "sensitive": False, "ineligible": True, "tests": []}

        replay = self.direct(preflighted(PREFLIGHT), reported("implement", "blocked", refused),
                             reported("prove", "unmeasured", UNMEASURED))

        self.assertEqual(replay.action, Stop("ineligible", "owner-decision", "preflight"))
        steps = {step for step, _ in edges_of(replay)}
        self.assertEqual(steps, {"preflight", "answer-located", "answer-pending", "implement", "prove", "implemented"})
        self.assertIn(("implemented", "ineligible"), edges_of(replay))


class BlockedFixTest(Scenario):
    def test_a_fix_that_reports_the_rule_it_could_not_pass_stops_direct_fix_with_a_detail_naming_it(self):
        rule = "size cap PACKAGE_LINES must rise: passing needs it raised, which a fixer never does"
        run = self.stubbed(replies={"lite-review": lite_findings(),
                                    "lite-fix": {"status": "blocked", "start_head": "", "commit": "", "notes": rule,
                                                 "tests": [], "declines": []}})

        line = self.finish(run, "direct-fix", "owner-decision")

        self.assertIn(f" The lite-fix step reported it is blocked: {rule}", line["detail"])
        self.assertNotIn("lite-rereview", self.keys(run))


class BriefTest(Scenario):
    """The brief of a re-review (issue 2294): the engine checks it against git before the re-review is sent."""

    def test_a_fix_reply_with_placeholder_notes_stops_with_one_card_naming_the_notes_and_sends_no_re_review(self):
        run = self.stubbed(replies={"lite-review": lite_findings(),
                                    "lite-fix": {"reply": {"status": "done", "notes": "PLACEHOLDER", "tests": [],
                                                           "declines": []}, "same_head": {}}})

        line = self.finish(run, "direct-fix", "owner-decision")

        direct = self.child(run, "direct")
        prompt = direct / "sessions" / "lite-rereview.1.prompt.md"
        self.assertEqual(self.stored(direct, "lite-brief")["verdict"], "unfillable")
        self.assertIn(f" {rereview_brief.NOTES} restates {rereview_brief.PLACEHOLDER_TEXT}.", line["detail"])
        stops = [event for event in run.events(run.runs()[0]) if event["event"] == "stop_reached"]
        self.assertEqual(len(stops), 1)
        self.assertEqual(stops[0]["named"], [{"finding": rereview_brief.NOTES,
                                              "restates": rereview_brief.PLACEHOLDER_TEXT}])
        self.assertNotIn("lite-rereview", self.keys(run))
        self.assertFalse(prompt.exists())

    def test_a_completed_fix_reply_with_no_commit_stops_with_a_card_naming_the_blank_end_of_the_range(self):
        run = self.stubbed(replies={"lite-review": lite_findings(),
                                    "lite-fix": {"status": "done", "start_head": "", "commit": "",
                                                 "notes": "Fixed farewell('') with a regression test.",
                                                 "tests": [], "declines": []}})

        line = self.finish(run, "direct-fix", "owner-decision")

        direct = self.child(run, "direct")
        self.assertEqual(self.stored(direct, "lite-brief")["verdict"], "unfillable")
        self.assertIn(f" {rereview_brief.END} restates a revision that names no commit (a blank value)", line["detail"])
        self.assertNotIn("lite-rereview", self.keys(run))

    def test_a_fix_of_two_commits_is_re_reviewed_over_exactly_those_commits_with_its_stored_notes(self):
        notes = "Fixed farewell('') in two commits, each with its regression test."
        run = self.stubbed(replies={
            "lite-review": lite_findings(),
            "lite-fix": {**committing("fixture/second.py", "SECOND = 2\n", notes=notes),
                         "commit_again": {"path": "fixture/third.py", "text": "THIRD = 3\n"}},
            "lite-rereview": CLEAN_REREVIEW})

        self.finish(run, "done")

        direct = self.child(run, "direct")
        text = (direct / "sessions" / "lite-rereview.1.prompt.md").read_text(encoding="utf-8")
        fix = self.stored(direct, "lite-fix")
        brief = self.stored(direct, "lite-brief")
        self.assertEqual(fix["start_head"], self.stored(direct, "implement")["commit"])
        self.assertEqual(brief["verdict"], "filled")
        self.assertEqual(brief["diff"], f"git diff {fix['start_head']}..{fix['commit']}")
        self.assertIn(brief["diff"], text)
        commits = run.world.git(run.fixture.root, "--git-dir", run.bare, "rev-list",
                                f"{fix['start_head']}..{fix['commit']}").split()
        self.assertEqual(len(commits), 2)
        self.assertIn(fix["notes"], text)
        self.assertNotIn("{{", text)
        self.assertNotIn("PLACEHOLDER", text)

    def test_a_fix_that_committed_nothing_on_the_live_head_is_re_reviewed_with_a_brief_naming_that_one_commit(self):
        declined = {"status": "done", "notes": "Declined lite-review:1: farewell('') already returns the greeting.",
                    "tests": [], "declines": [{"finding": "lite-review:1",
                                               "reason": "farewell('') already returns the greeting"}]}
        run = self.stubbed(replies={"lite-review": lite_findings(), "lite-fix": {"reply": declined, "same_head": {}},
                                    "lite-rereview": CLEAN_REREVIEW})

        self.finish(run, "done")

        direct = self.child(run, "direct")
        text = (direct / "sessions" / "lite-rereview.1.prompt.md").read_text(encoding="utf-8")
        head = self.stored(direct, "lite-fix")["commit"]
        self.assertEqual(self.stored(direct, "lite-brief")["verdict"], "empty")
        self.assertIn("the fix committed nothing", text)
        self.assertIn(head, text)
        self.assertNotIn(f"git diff {head}..{head}", text)
        self.assertNotIn("{{", text)
        self.assertNotIn("PLACEHOLDER", text)


if __name__ == "__main__":
    unittest.main()
