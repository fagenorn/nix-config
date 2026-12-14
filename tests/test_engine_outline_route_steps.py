"""Branch tests of the shipped `outline` procedure's revision steps, each replayed in this process.

`engine_core.replay` walks the shipped `outline` procedure over prepared `entered` and `outcome` events, in the shape of
`replayed` in `tests/engine_look_support.py`: the core grades each decide step with the real `GRADERS` itself, so the
mapped, proven and settled steps are executed, and the transitions it took name the steps reached. The module's
coverage judges the revision steps (`JUDGED`) from those transitions; the whole stubbed delivery of
`tests/test_engine_outline_on_dotnet.py` keeps the one walk of the route.

The command steps (`outline-read`, `outline-reread`, `outline-note`, `outline-revised-note`) run in this process through
`issue_setup.main`, with the arguments the shipped step's own `in` list names, the forge answered by
`ForgeWorld.answer_in_process` and the run a `LedgerMaker` outline run under a temporary `HOME`; the claim renewal before
a note is the shell's generic `keep_alive`, so the shape test names the procedure's `keep_alive`, its claim-lost stop and
its two mutating note steps.

The prompts of the design reviews, the revision and the slice implementer are rendered here too:
`engine_session.render_prompt` is applied to the shipped `.md` prompt with the arguments of the `StartSession` action the
replay reaches, the outline and slice texts being those `outline_record.render` gives prepared replies.

The `outline-build` review half (the lite, full and escalated review, fix and re-review rounds) is replayed the same way,
and its slice builds are tested through `outline-built` over a `LedgerMaker` run of the outline, its build and its slices."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_core, engine_ledger, engine_session, issue_setup, outline_record
from agent_tools.delivery.engine_commands import PLATFORM_MODULES, CommandTable
from agent_tools.delivery.engine_core import RunCall, StartSession, Stop
from agent_tools.delivery.engine_graders import GRADERS
from agent_tools.system import forge_api
from tests.engine_look_support import read_argv
from tests.engine_outline_fixtures import (CARRIES, CARRIES_FINDINGS, DESIGN_FINDINGS, DESIGN_PASS, OUTLINE, SLICE_ONE,
                                           SLICE_TWO, STATED, TWO_SLICES, UNPROVEN, UNSTATED, UNTESTED)
from tests.engine_plan_fixtures import NOHUP_PLAN_TEXT
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import BRIEF_FILLED, MARKED, UNMEASURED, preflighted
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import full_findings
from tests.forge_world import ForgeWorld
from tests.land_ledger_support import AT, NOW, LedgerMaker
from tests.test_engine_check import load
from tests.test_landing import SLUG

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs

JUDGED = ("outline.open-findings", "outline.outline-revise", "outline.revise-mapped", "outline.revise-proven", "outline.revise-tested", "outline.outline-reread",
          "outline.design-rereview", "outline.design-regraded", "outline.outline-revised-note",
          "outline-build.full-group", "outline-build.full-review", "outline-build.full-independent",
          "outline-build.escalated", "outline-build.escalated-tally", "outline-build.full-tally",
          "outline-build.lite-fix", "outline-build.escalated-fix", "outline-build.full-fix",
          "outline-build.lite-fixed", "outline-build.escalated-fixed", "outline-build.full-fixed",
          "outline-build.lite-rereview", "outline-build.escalated-rereview", "outline-build.full-rereview",
          "outline-build.lite-settled", "outline-build.escalated-settled", "outline-build.full-settled",
          "outline-build.lite-repush", "outline-build.escalated-repush", "outline-build.full-repush",
          "outline-build.lite-reprove", "outline-build.escalated-reprove", "outline-build.full-reprove",
          "outline-build.lite-brief", "outline-build.escalated-brief", "outline-build.full-brief",
          "outline-build.lite-mark", "outline-build.escalated-mark", "outline-build.full-mark",
          "outline-build.lite-reprove-gate", "outline-build.escalated-reprove-gate", "outline-build.full-reprove-gate")
STEPS = StepCoverage(PROCEDURES, ("outline", "outline-build"), only=JUDGED)

OUTLINE_PROCEDURE = load(PROCEDURES, "outline")
SLICE_PROCEDURE = load(PROCEDURES, "outline-slice")
INPUTS = {"holder": "h", "issue": "41", "repo": "o/r", "repo_root": "/r", "answers": []}
BODY = "title\n\nAdd greet().\n\n## Acceptance criteria\n\n- [ ] [code] greet() returns the greeting\n"
START = {"items": [{"end": "done"}], "merged_refs": [], "branch": "b", "worktree_path": "/w"}
PREFLIGHT = {"issue_text": BODY, "worktree_path": "/w", "branch": "b", "integration_branch": "main",
             "routed": None, "route_detail": None, "adopted": None}
CRITERIA = {"detail": "the acceptance criteria are in the checkbox form or absent"}
FIRST_READ = {"text": "FIRST", "digest": "d1"}
REREAD = {"text": "REVISED", "digest": "d2"}
SLICE_INPUTS = {"holder": "h", "issue": "41", "item": 2, "repo": "o/r", "repo_root": "/r"}
BUILD_PROCEDURE = load(PROCEDURES, "outline-build")
BUILD_INPUTS = {**INPUTS, "root_dir": "/runs/r", "documents": [], "accepted": [], "stopped": None, "answered": None,
                "rounds": [], "answers": []}
SHA = "a" * 40
BUILD_PREFLIGHT = {"branch": "b", "worktree_path": "/w", "integration_branch": "main", "base": "origin/main",
                   "issue_text": BODY, "plan": "", "slices": [1]}
GRADING = [{"id": "AC1", "met": True, "evidence": "test_x"}]
FINDING = {"severity": "important", "file": "a.py:1", "failing_input": "f('')", "summary": "s", "kind": "other"}
BUILT = {"status": "done", "start_head": SHA, "commit": SHA, "notes": "n", "tests": [], "ineligible": False,
         "acceptance": [{"id": "AC1", "text": "t", "kind": "code", "result": "r"}], "sensitive": False}
INDEPENDENT = {"verdict": "pass", "findings": []}
FIXED = {"status": "done", "start_head": SHA, "commit": "b" * 40, "notes": "n", "tests": [], "declines": []}
CLEAN_REREVIEW = {"verdict": "pass", "findings": []}


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


def reported(step: str, outcome: str, result: dict | None = None) -> list[dict]:
    return [{"type": "entered", "step": step},
            {"type": "outcome", "step": step, "outcome": outcome, **({"result": result} if result is not None else {})}]


def called(step: str, end: str) -> list[dict]:
    """A call step's entry and the outcome of its one child run that ended at `end`."""
    return reported(step, end, {"items": [{"end": end}]})


def synced(step: str = "stack-sync-verify") -> list[dict]:
    """The sync before the verification (or before the build), of a run that is not stacked."""
    return reported(step, "free", {"verdict": "free"})


def planned(outline: dict) -> list[dict]:
    return reported("outline", "planned", outline)


def read_of(outline: dict, digest: str) -> dict:
    """The reply of an outline read: the record text `outline_record.render` gives `outline`, and its digest."""
    return {"text": outline_record.render(41, outline), "digest": digest}


def to_the_design_review(outline: dict, fixed: dict | None = None, read: dict = FIRST_READ) -> list[dict]:
    """The events up to the first outline read: the outline, and `fixed` when the core refused it once."""
    events = (reported("criteria", "clear", CRITERIA) + reported("start", "done", START)
              + reported("issue", "read", {"marked": False, "lane_paths": None})
              + reported("plan-preflight", "clear", PREFLIGHT) + planned(outline))
    if fixed is not None:
        events += reported("outline-fix", "planned", fixed)
    return events + reported("outline-read", "read", read)


def reviewed(review: dict) -> list[dict]:
    return reported("design-review", review["verdict"], review)


def opened(review: dict, outline: dict) -> list[dict]:
    """The open findings the revise step answers: the review's findings and the outline the review read, rendered."""
    return reported("open-findings", "read", {"findings": review["findings"], "text": outline_record.render(41, outline)})


def revised(outline: dict, reread: dict = REREAD) -> list[dict]:
    return reported("outline-revise", "planned", outline) + reported("outline-reread", "read", reread)


def rereviewed(review: dict) -> list[dict]:
    return reported("design-rereview", review["verdict"], review)


class Replayed(unittest.TestCase):
    def run(self, result=None):
        # the runner runs only the tests it selected: select on the coverage of this module
        STEPS.select(self.id())
        return super().run(result)

    def replay(self, *events: list[dict]) -> engine_core.Replay:
        return self.replayed("outline", OUTLINE_PROCEDURE, INPUTS, events)

    def replayed(self, name: str, procedure: dict, inputs: dict, events) -> engine_core.Replay:
        flat = [event for part in events for event in part]
        replay = engine_core.replay(procedure, inputs, flat)
        # a group's members report outcomes the core folds into the group's own transition
        reached = {taken.step for taken in replay.transitions} | {e["step"] for e in flat if e["type"] == "outcome"}
        self.addCleanup(lambda: STEPS.record({(name, step) for step in reached}))
        return replay

    def edges(self, replay: engine_core.Replay) -> list[tuple[str, str]]:
        return [(taken.step, taken.outcome) for taken in replay.transitions]


class OutlineRouteTest(Replayed):
    def test_the_criteria_step_comes_first_and_sends_a_plain_form_to_the_setup_stop_that_re_enters_it(self):
        plain = self.replay(reported("criteria", "plain", {"detail": "plain"}))
        clear = self.replay(reported("criteria", "clear", CRITERIA))

        self.assertEqual(plain.action, Stop("setup", "owner-decision", "criteria"))
        self.assertEqual(self.edges(plain), [("criteria", "plain")])
        self.assertEqual(getattr(clear.action, "step", None), "start")
        self.assertEqual(OUTLINE_PROCEDURE["steps"][0]["id"], "criteria")

    def test_an_undeclared_evidence_command_stops_at_setup_before_the_issue_starts(self):
        undeclared = self.replay(reported("criteria", "undeclared", {"detail": "AC1 names `lnt`"}))

        self.assertEqual(undeclared.action, Stop("setup", "owner-decision", "criteria"))
        self.assertEqual(self.edges(undeclared), [("criteria", "undeclared")])

    def test_a_body_with_no_checkbox_criteria_stops_the_default_and_outline_entries_at_setup_before_start(self):
        events = reported("criteria", "no-criteria", {"detail": "the issue has no acceptance criteria"})

        outline = self.replay(events)
        default = self.replayed("default", load(PROCEDURES, "default"), INPUTS, (events,))

        for replay in (outline, default):
            self.assertEqual(replay.action, Stop("setup", "owner-decision", "criteria"))
            self.assertEqual(self.edges(replay), [("criteria", "no-criteria")])

    def test_one_revision_with_findings_again_ends_at_plan_refused(self):
        replay = self.replay(to_the_design_review(UNPROVEN, fixed=OUTLINE), reviewed(DESIGN_FINDINGS),
                             opened(DESIGN_FINDINGS, OUTLINE), revised(OUTLINE), rereviewed(DESIGN_FINDINGS))

        edges = self.edges(replay)
        self.assertEqual(replay.action, Stop("plan-refused", "owner-decision", "open-findings"))
        self.assertEqual(self.entries(edges, "design-review"), 1)
        self.assertEqual(self.entries(edges, "design-rereview"), 1)
        self.assertEqual(edges[-2:], [("design-rereview", "findings"), ("design-regraded", "findings")])
        self.assertNotIsInstance(replay.action, RunCall)

    def test_a_revision_that_drops_a_plan_field_ends_at_plan_refused_before_the_rereview_although_the_outline_held_them(self):
        replay = self.replay(to_the_design_review(OUTLINE), reviewed(DESIGN_FINDINGS), opened(DESIGN_FINDINGS, OUTLINE),
                             reported("outline-revise", "planned", UNTESTED))

        self.assertEqual(replay.action, Stop("plan-refused", "owner-decision", "open-findings"))
        self.assertEqual(self.edges(replay)[-1], ("revise-tested", "untested"))
        self.assertNotIn("design-rereview", [step for step, _ in self.edges(replay)])

    def test_a_revision_the_rereview_passes_is_posted_and_built(self):
        replay = self.replay(to_the_design_review(OUTLINE), reviewed(DESIGN_FINDINGS), opened(DESIGN_FINDINGS, OUTLINE),
                             revised(OUTLINE), rereviewed(DESIGN_PASS), reported("outline-revised-note", "posted"))

        self.assertEqual(self.edges(replay)[-3:], [("design-rereview", "pass"), ("design-regraded", "clean"),
                                                   ("outline-revised-note", "posted")])
        self.assertEqual(replay.action.step, "stack-sync-build", "the blocker is synced in before the build starts")
        built = self.replay(to_the_design_review(OUTLINE), reviewed(DESIGN_FINDINGS), opened(DESIGN_FINDINGS, OUTLINE),
                            revised(OUTLINE), rereviewed(DESIGN_PASS), reported("outline-revised-note", "posted"),
                            synced("stack-sync-build"))
        self.assertEqual(built.action.step, "build")
        self.assertIsInstance(built.action, RunCall)
        self.assertEqual(built.action.procedure, "outline-build")

    def test_a_design_review_flagging_a_slice_that_persists_state_with_empty_carries_goes_to_the_revise_and_rereview(
            self):
        replay = self.replay(to_the_design_review(UNSTATED), reviewed(CARRIES_FINDINGS),
                             opened(CARRIES_FINDINGS, UNSTATED), revised(STATED), rereviewed(DESIGN_PASS),
                             reported("outline-revised-note", "posted"))

        edges = self.edges(replay)
        self.assertIn(("design-review", "findings"), edges)
        self.assertEqual(edges[edges.index(("design-graded", "findings")):][:4],
                         [("design-graded", "findings"), ("open-findings", "read"), ("outline-revise", "planned"),
                          ("revise-mapped", "mapped")])
        self.assertIn(("design-rereview", "pass"), edges)
        self.assertEqual(replay.action.step, "stack-sync-build")

    def entries(self, edges: list[tuple[str, str]], step: str) -> int:
        return sum(1 for name, _ in edges if name == step)


def review(verdict: str, findings: list[dict], escalate: bool = False, acceptance: list[dict] = GRADING) -> dict:
    """A lite review's reply: only the lite reply schema has `escalate`; the full and escalated use `full_findings`."""
    return {"verdict": verdict, "findings": findings, "acceptance": acceptance, "escalate": escalate}


def to_the_implement() -> list[dict]:
    return (preflighted(BUILD_PREFLIGHT) + reported("lanes", "one")
            + reported("build-slices", "done", {"items": [{"end": "done", "item": 1, "run": "/r"}]}))


def to_the_review(built: dict = BUILT) -> list[dict]:
    return to_the_implement() + reported("implement", "built", built) + reported("prove", "unmeasured", UNMEASURED)


def group(*members: tuple[str, dict]) -> list[dict]:
    """A review group's entry and its members' replies, each reported under its own verdict; a group of both the
    review and the independent review is the first visit, which follows the publish call and holds the early checks."""
    (first, _), *_ = members
    lane = first.rsplit("-", 1)[0]
    first_visit = len(members) > 1
    return ((called(f"{lane}-publish", "done") if first_visit else [])
            + [{"type": "entered", "step": f"{lane}-group"}]
            + [event for step, reply in members for event in reported(step, reply["verdict"], reply)]
            + (reported(f"{lane}-checks", "passed", {"verdict": "passed"}) if first_visit else []))


def fixed_and_rereviewed(route: str, rereview: dict = CLEAN_REREVIEW) -> list[dict]:
    return (reported(f"{route}-mark", "read", MARKED) + reported(f"{route}-fix", "done", FIXED)
            + called(f"{route}-repush", "done")
            + reported(f"{route}-reprove", "unmeasured", UNMEASURED)
            + reported(f"{route}-brief", "filled", BRIEF_FILLED)
            + reported(f"{route}-rereview", rereview["verdict"], rereview))


class OutlineBuildRouteTest(Replayed):
    def build(self, *events: list[dict]) -> engine_core.Replay:
        return self.replayed("outline-build", BUILD_PROCEDURE, BUILD_INPUTS, events)

    def test_lite_findings_are_fixed_once_and_settle_clean_after_a_clean_rereview(self):
        replay = self.build(to_the_review(), group(("lite-review", review("findings", [FINDING])),
                                                   ("lite-independent", INDEPENDENT)),
                            fixed_and_rereviewed("lite"))

        self.assertEqual(self.edges(replay)[-9:], [("lite-tally", "findings"), ("lite-mark", "read"),
                                                   ("lite-fix", "done"), ("lite-fixed", "done"),
                                                   ("lite-repush", "done"), ("lite-reprove", "unmeasured"),
                                                   ("lite-brief", "filled"), ("lite-rereview", "pass"),
                                                   ("lite-settled", "clean")])
        self.assertIsInstance(replay.action, engine_core.Done)

    def test_findings_of_the_full_review_of_a_sensitive_change_are_fixed_once_and_settle_clean(self):
        replay = self.build(to_the_review(dict(BUILT, sensitive=True)),
                            group(("full-review", full_findings()), ("full-independent", INDEPENDENT)),
                            fixed_and_rereviewed("full"))

        self.assertEqual(self.edges(replay)[-12:], [
            ("implemented", "full"), ("full-publish", "done"), ("full-group", "pass"), ("full-tally", "findings"),
            ("full-mark", "read"), ("full-fix", "done"), ("full-fixed", "done"), ("full-repush", "done"),
            ("full-reprove", "unmeasured"), ("full-brief", "filled"),
            ("full-rereview", "pass"), ("full-settled", "clean")])
        self.assertIsInstance(replay.action, engine_core.Done)

    def test_findings_of_the_escalated_review_are_fixed_once_and_settle_clean(self):
        replay = self.build(to_the_review(), group(("lite-review", review("pass", [], escalate=True)),
                                                   ("lite-independent", INDEPENDENT)),
                            reported("escalated", "findings", full_findings()),
                            fixed_and_rereviewed("escalated"))

        edges = self.edges(replay)
        taken = [edge for edge in edges if edge in (("lite-tally", "escalate"), ("escalated-tally", "findings"),
                                                    ("escalated-fixed", "done"), ("escalated-settled", "clean"))]
        self.assertEqual(taken, [("lite-tally", "escalate"), ("escalated-tally", "findings"),
                                 ("escalated-fixed", "done"), ("escalated-settled", "clean")])
        self.assertIsInstance(replay.action, engine_core.Done)


class ReproveGateRouteTest(Replayed):
    """A re-prove that still passes reaches its own route's gate, which stops the run at `test-passes` naming the test."""

    PASSING = {"verdict": "passing", "measured": True, "reason": "", "passing": ["checks/check_a.py"], "tests": [], "test_only": False,
               "named": [{"finding": "checks/check_a.py", "restates": "a test that passes without the change"}]}

    def test_a_reprove_that_still_passes_stops_at_the_gate_of_its_route_in_each_route(self):
        routes = {"lite": (to_the_review(), group(("lite-review", review("findings", [FINDING])), ("lite-independent", INDEPENDENT))),
                  "escalated": (to_the_review(), group(("lite-review", review("pass", [], escalate=True)), ("lite-independent", INDEPENDENT))
                                + reported("escalated", "findings", full_findings())),
                  "full": (to_the_review(dict(BUILT, sensitive=True)),
                           group(("full-review", full_findings()), ("full-independent", INDEPENDENT)))}
        for route, reviewed in routes.items():
            with self.subTest(route=route):
                replay = self.replayed("outline-build", BUILD_PROCEDURE, BUILD_INPUTS, [
                    *reviewed, reported(f"{route}-mark", "read", MARKED), reported(f"{route}-fix", "done", FIXED),
                    called(f"{route}-repush", "done"), reported(f"{route}-reprove", "passing", self.PASSING)])
                self.assertEqual(self.edges(replay)[-2:], [(f"{route}-reprove", "passing"), (f"{route}-reprove-gate", "stop")])
                self.assertEqual(replay.action, Stop("test-passes", "owner-decision", "prove-answer"))


class ReproveAcceptedRouteTest(Replayed):
    """ADR-delivery-050: a build whose first proof the lead accepted proves its review fix with the acceptance."""

    ACCEPTANCE = [{"test": "checks/check_a.py", "head": SHA}]
    ERRORED = {"verdict": "error", "measured": False, "reason": "checks/check_a.py does not pass with the change",
               "tests": [], "passing": [], "named": [], "failing": ["checks/check_a.py"]}
    ACCEPT = {"status": "accepted", "start_head": SHA, "commit": SHA, "notes": "accepted: it needs a display", "tests": []}

    def reproved(self, *reprove: list[dict]) -> engine_core.Replay:
        inputs = {**BUILD_INPUTS, "stopped": "task", "answered": "task", "accepted": self.ACCEPTANCE}
        return self.replayed("outline-build", BUILD_PROCEDURE, inputs, [
            to_the_implement(), reported("implement", "built", dict(BUILT, sensitive=True)),
            reported("prove", "error", self.ERRORED), reported("prove-fix", "accepted", self.ACCEPT),
            group(("full-review", full_findings()), ("full-independent", INDEPENDENT)),
            reported("full-mark", "read", MARKED), reported("full-fix", "done", FIXED), called("full-repush", "done"),
            *reprove])

    def test_a_build_accepted_at_its_first_proof_passes_full_reprove_after_a_review_fix_and_an_erring_reprove_still_stops(self):
        entered = self.reproved()
        self.assertEqual(self.edges(entered)[-2:], [("full-fixed", "done"), ("full-repush", "done")])
        self.assertEqual((entered.action.step, dict(entered.action.args)["run.accepted"]),
                         ("full-reprove", self.ACCEPTANCE))
        kept = self.reproved(reported("full-reprove", "unmeasured", UNMEASURED))
        self.assertEqual((self.edges(kept)[-1], kept.action.step), (("full-reprove", "unmeasured"), "full-brief"))
        stopped = self.reproved(reported("full-reprove", "error", self.ERRORED))
        self.assertEqual(self.edges(stopped)[-1], ("full-reprove", "error"))
        self.assertEqual(stopped.action, Stop("prove-unresolved", "owner-decision", "preflight"))


class OutlinePromptTest(Replayed):
    """The prompts the replay's `StartSession` actions render: the shipped `.md` prompt with the action's own arguments."""

    def rendered(self, action) -> str:
        self.assertIsInstance(action, StartSession)
        return engine_session.render_prompt((PROCEDURES / action.prompt).read_text("utf-8"), action.args)

    def prompt_of(self, step: str, *events: list[dict]) -> str:
        action = self.replay(*events).action
        self.assertEqual(getattr(action, "step", None), step)
        return self.rendered(action)

    def slice_prompt(self, outline: dict, slice_: dict) -> str:
        """The implementer's prompt for `slice_` of `outline`, the slice command's reply being the approved record's."""
        read = {"verdict": "read", "digest": "d1", "worktree_path": "/w", "branch": "b", "integration_branch": "main",
                "slice": slice_, "outline": outline_record.render(41, outline), "merged_refs": [],
                "routed": None, "route_detail": None, "reads": [], "diff": "", "commits": [], "fail_proof": "builder"}
        action = engine_core.replay(SLICE_PROCEDURE, SLICE_INPUTS, reported("slice", "read", read)).action
        self.assertEqual(getattr(action, "step", None), "build")
        return self.rendered(action)

    def reviews(self, first: dict, review: dict, second: dict) -> tuple[str, str, str]:
        """The design-review, outline-revise and design-rereview prompts of an outline `first` that `second` revises."""
        before = to_the_design_review(first, read=read_of(first, "d1"))
        found, open_ = reviewed(review), opened(review, first)
        return (self.prompt_of("design-review", before),
                self.prompt_of("outline-revise", before, found, open_),
                self.prompt_of("design-rereview", before, found, open_, revised(second, read_of(second, "d2"))))

    def test_both_design_reviews_are_given_the_issue_checkout_and_the_rereview_the_reviewed_outline_too(self):
        review, _, rereview = self.reviews(dict(OUTLINE, approach="FIRST APPROACH"), DESIGN_FINDINGS,
                                           dict(OUTLINE, approach="REVISED APPROACH"))

        for prompt in (review, rereview):
            self.assertIn("Worktree: /w", prompt)
        self.assertIn("FIRST APPROACH", rereview)
        self.assertIn("REVISED APPROACH", rereview)
        self.assertIn("FIRST APPROACH", review)
        self.assertNotIn("REVISED APPROACH", review)

    def test_a_slice_that_persists_state_with_empty_carries_is_reviewed_then_revised_and_rereviewed_with_its_carries(self):
        review, revise, rereview = self.reviews(UNSTATED, CARRIES_FINDINGS, STATED)

        self.assertIn("- Carries: (empty)", review)
        self.assertIn("slice 1 carries state but states none", revise)
        self.assertIn("- Carries: (empty)", revise)
        self.assertIn(f"- Carries: {CARRIES}", rereview)

    def test_the_implementer_of_the_second_slice_is_given_its_change_and_the_outline(self):
        prompt = self.slice_prompt(TWO_SLICES, SLICE_TWO)

        self.assertIn("SECOND SLICE CHANGE", prompt)
        self.assertIn("### Slice 2: SECOND SLICE CHANGE", prompt)
        self.assertIn("### Slice 1: " + SLICE_ONE["change"], prompt)

    def test_an_outline_naming_nohup_reaches_the_implementer(self):
        prompt = self.slice_prompt(dict(OUTLINE, approach=NOHUP_PLAN_TEXT), SLICE_ONE)

        self.assertIn(NOHUP_PLAN_TEXT, prompt)


class OutlineRunTest(LedgerMaker, unittest.TestCase):
    """An outline run of a `LedgerMaker` and the shipped command steps run in process over it. The ledger, with the
    procedure copies the run reads, lives under the test's temporary `HOME` and is removed with it at cleanup."""

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, {"HOME": tmp}))
        self.use_home(Path(tmp), outline=True)
        self.run_dir = self.run_of("outline")
        self.holder = f"host-a/{self.run_dir.name}"
        self.forge = ForgeWorld(self)
        self.forge.answer_in_process(forge_api)
        self.forge.comment_store(SLUG, 7, labels=[])
        self.visit(self.run_dir, "criteria", 1, "clear", CRITERIA)
        self.visit(self.run_dir, "start", 1, "done", {k: START[k] for k in ("merged_refs",)})
        self.visit(self.run_dir, "plan-preflight", 1, "clear",
                   {k: PREFLIGHT[k] for k in ("branch", "worktree_path", "integration_branch", "issue_text", "routed",
                                              "route_detail", "adopted")})
        self.visit(self.run_dir, "outline", 1, "planned", OUTLINE)

    def revise(self) -> None:
        self.visit(self.run_dir, "outline-revise", 1, "planned", dict(OUTLINE, approach="REVISED APPROACH"))

    def spec(self, step: str, procedure: str = "outline") -> dict:
        return {s["id"]: s for s in json.loads((PROCEDURES / f"{procedure}.json").read_text("utf-8"))["steps"]}[step]

    def run_step(self, step: str, procedure: str = "outline", **values) -> tuple[int, dict]:
        """The step's command through `issue_setup.main`, its arguments built from the shipped step's `in` list."""
        spec = self.spec(step, procedure)
        known = {"run.repo": SLUG, "run.issue": 7, "run.holder": self.holder, **values}
        table = CommandTable(PLATFORM_MODULES, {}, "unused")
        invocation = table.invocation(spec["command"], spec["subcommand"], [(path, known[path]) for path in spec["in"]])
        argv = read_argv(invocation, spec["command"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = issue_setup.main(argv)
        return status, json.loads(out.getvalue())

    def marked(self, digest: str, text: str) -> str:
        return f"<!-- engine-plan:{digest} run:{self.holder} -->\n\n{text}"


class OutlineCommandStepTest(OutlineRunTest):
    """The four command steps of the shipped `outline` procedure."""

    def test_the_read_and_the_reread_render_and_digest_the_latest_outline(self):
        first = self.run_step("outline-read")
        self.revise()
        reread = self.run_step("outline-reread")
        stale = self.run_step("outline-read")

        revised = outline_record.render(7, dict(OUTLINE, approach="REVISED APPROACH"))
        self.assertEqual(first, (0, {"verdict": "read", "text": outline_record.render(7, OUTLINE),
                                     "digest": issue_setup.plan_digest(outline_record.render(7, OUTLINE))}))
        self.assertEqual(reread, (0, {"verdict": "read", "text": revised, "digest": issue_setup.plan_digest(revised)}))
        self.assertEqual(stale, reread)
        self.assertNotEqual(first[1]["digest"], reread[1]["digest"])

    def test_the_note_posts_the_read_outline_and_answers_posted(self):
        read = self.run_step("outline-read")[1]

        status, answer = self.run_step("outline-note", **{"outline-read.digest": read["digest"]})

        self.assertEqual((status, answer["verdict"], answer["text"]), (0, "posted", read["text"]), answer)
        self.assertEqual([c["body"] for c in self.forge.stored()], [self.marked(read["digest"], read["text"])])

    def test_the_revised_note_posts_the_reread_outline_and_answers_posted(self):
        self.revise()
        reread = self.run_step("outline-reread")[1]

        status, answer = self.run_step("outline-revised-note", **{"outline-reread.digest": reread["digest"]})

        self.assertEqual((status, answer["verdict"], answer["text"]), (0, "posted", reread["text"]), answer)
        self.assertIn("REVISED APPROACH", reread["text"])
        self.assertEqual([c["body"] for c in self.forge.stored()], [self.marked(reread["digest"], reread["text"])])

    def test_the_revised_note_given_the_first_read_digest_of_a_revised_outline_posts_nothing(self):
        first = self.run_step("outline-read")[1]
        self.revise()

        status, answer = self.run_step("outline-revised-note", **{"outline-reread.digest": first["digest"]})

        self.assertEqual((status, answer["verdict"], answer["error"]), (1, "error", "plan_changed"), answer)
        self.assertEqual(self.forge.stored(), [])


class OutlineSliceStepTest(OutlineRunTest, Replayed):
    """A slice build that returns no entry for its criterion: `outline-built` over a ledger of the slices' builds, and
    the replay of what the `outline-build` procedure does with its error. (The slice built again when continued is
    `tests/test_issue_setup.py`'s: `outline_slice`'s read branch runs `git diff` in a real worktree.)"""

    def approve(self, outline: dict) -> Path:
        """The posted outline note of `outline`, and the `outline-build` child the root calls for its build. No worktree
        exists here: the head `outline-built` answers is `SHA`."""
        self.enterContext(mock.patch.object(issue_setup, "_issue_head", return_value=SHA))
        self.visit(self.run_dir, "outline-note", 1, "posted", {"verdict": "posted", "digest": "d", "outline": outline})
        build = self.run_of("outline-build", parent=self.run_dir)
        self.call(self.run_dir, build)
        return build

    def built(self, build: Path, item: int, acceptance: list[dict]) -> None:
        """A done `outline-slice` child of `build` for `item` that read the approved outline and built `acceptance`."""
        child = engine_ledger.create_run(
            project="example/project", issue=7, procedure="outline-slice", procedures_dir=self.procedures,
            platform_revision="0" * 40, host="host-a", inputs={"holder": self.holder, "item": item}, now=NOW,
            token=next(self.token), parent=build.name,
            root=self.home / ".agents" / "state" / "engine" / "runs")
        self.call(build, child)
        self.visit(child, "slice", 1, "read", {"verdict": "read", "digest": "d"})
        self.visit(child, "build", 1, "done", dict(BUILT, acceptance=acceptance))
        engine_ledger.append_event(child, {"event": "run_done", "at": AT})

    def test_a_slice_reply_without_its_criterion_is_refused_by_outline_built_and_stops_at_task(self):
        self.built(self.approve(OUTLINE), 1, [])

        status, answer = self.run_step("implement", "outline-build")
        error = {"verdict": "error", "error": answer.get("error"), "detail": answer.get("detail")}
        replay = self.replayed("outline-build", BUILD_PROCEDURE, BUILD_INPUTS,
                               [to_the_implement(), reported("implement", "error", error)])

        self.assertEqual((status, answer["verdict"], answer["error"]), (1, "error", "acceptance_missing"), answer)
        self.assertIn("AC1", answer["detail"])
        reenter = {step["id"]: step for step in BUILD_PROCEDURE["steps"]}["preflight"]
        self.assertEqual(replay.action, Stop("task", "owner-decision", reenter["id"]))
        self.assertEqual(reenter["kind"], "command")
        self.assertEqual(self.edges(replay)[-1], ("implement", "error"))
        self.assertNotIn("implemented", [taken.step for taken in replay.transitions])

    def test_an_issue_with_no_acceptance_criteria_is_mapped_built_with_an_empty_acceptance_and_reviewed_lite_to_done(self):
        free = dict(OUTLINE, criteria=[])
        grading = {"outline.slices": free["slices"], "outline.criteria": [],
                   "plan-preflight.issue_text": "title\n\nAdd greet() to the fixture module.\n"}
        self.built(self.approve(free), 1, [])

        status, answer = self.run_step("implement", "outline-build")
        replay = self.replayed(
            "outline-build", BUILD_PROCEDURE, BUILD_INPUTS,
            [to_the_review(dict(BUILT, acceptance=[])),
             group(("lite-review", review("pass", [], acceptance=[])), ("lite-independent", INDEPENDENT))])

        self.assertEqual(GRADERS["outline-mapped"].grade(grading), "mapped")
        self.assertEqual((status, answer["verdict"], answer["acceptance"]), (0, "built", []), answer)
        self.assertEqual(self.edges(replay)[-4:], [("implemented", "lite"), ("lite-publish", "done"),
                                                   ("lite-group", "pass"), ("lite-tally", "clean")])
        self.assertIsInstance(replay.action, engine_core.Done)

    def test_the_parent_of_an_issue_with_no_criteria_lands_the_built_change_and_stops_at_hold_for_the_owner(self):
        free = dict(OUTLINE, criteria=[])
        preflight = dict(PREFLIGHT, issue_text="title\n\nAdd greet() to the fixture module.\n")
        design = (reported("criteria", "clear", CRITERIA) + reported("start", "done", START)
                  + reported("issue", "read", {"marked": False, "lane_paths": None})
                  + reported("plan-preflight", "clear", preflight) + planned(free)
                  + reported("outline-read", "read", FIRST_READ))

        replay = self.replay(design, reviewed(DESIGN_PASS), reported("outline-note", "posted"), synced("stack-sync-build"),
                             called("build", "done"), synced(), called("verification", "done"), called("land-gate", "free"), called("landing", "done"),
                             called("closing", "hold"))

        self.assertEqual(self.edges(replay)[-7:], [("build", "done"), ("stack-sync-verify", "free"), ("verification", "done"),
                                                   ("look-gate", "unmarked"), ("land-gate", "free"), ("landing", "done"),
                                                   ("closing", "hold")])
        self.assertEqual(replay.action, Stop("hold", "owner-decision", "closing"))


class OutlineShapeTest(unittest.TestCase):
    def test_the_outline_renews_the_claim_and_stops_when_it_is_lost_and_its_notes_mutate(self):
        document = json.loads((PROCEDURES / "outline.json").read_text("utf-8"))
        steps = {step["id"]: step for step in document["steps"]}

        self.assertEqual(document["keep_alive"]["subcommand"], "renew")
        self.assertIn("claim-lost", document["stops"])
        for note in ("outline-note", "outline-revised-note"):
            self.assertIs(steps[note]["mutates"], True, note)

    def test_the_outline_read_goes_straight_to_the_design_review(self):
        for name in ("outline", "default"):
            document = json.loads((PROCEDURES / f"{name}.json").read_text("utf-8"))
            steps = {step["id"]: step for step in document["steps"]}

            self.assertEqual(steps["outline-read"]["on"]["read"], "design-review", name)
            self.assertEqual([step["id"] for step in steps.values() if step.get("grader") == "plan-review-gate"], [], name)
            self.assertEqual([step["id"] for step in steps.values()
                              if any(source.startswith("run.trials") for source in step.get("in", []))], [], name)
            self.assertNotIn("trials", document["inputs"], name)
        self.assertNotIn("plan-review-gate", GRADERS)


if __name__ == "__main__":
    unittest.main()
