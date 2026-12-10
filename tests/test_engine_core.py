"""Contract tests for the engine core (`agent_tools.delivery.engine_core`, #1510).

The core is a pure function from a procedure, the run inputs and the events so
far to the next action. These cases drive it over the checked toy procedure in
`tests/fixtures/engine-core` and over one-mutation copies of it.
"""

from __future__ import annotations

import ast
import copy
import json
import shutil
import tempfile
import threading
import unittest
from collections import deque
from dataclasses import replace
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_core, engine_graders, procedure_check, procedure_terms
from agent_tools.delivery.engine_core import (
    Done,
    Graded,
    Reentry,
    RunCall,
    RunCommand,
    RunGroup,
    StartSession,
    Stop,
    Transition,
    call_outcome,
    next_action,
    reentry,
    replay,
)
from agent_tools.delivery.engine_graders import Grader
from tests.engine_walks import (
    describe,
    edges,
    reply_errors,
    reply_schemas,
    result_for,
    step_outcomes,
    walk_edges,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE = REPO_ROOT / "tests/fixtures/engine-core"
SHIPPED_TOY = REPO_ROOT / "python/agent_tools/delivery/procedures/toy.json"
FAN = REPO_ROOT / "tests/fixtures/engine-fan"
INPUTS = {"holder": "h", "issue": "1510", "range": "a..b", "repo": "o/r"}


def toy() -> dict:
    return json.loads((FIXTURE / "toy-core.json").read_text(encoding="utf-8"))


def step(doc: dict, step_id: str) -> dict:
    return next(item for item in doc["steps"] if item["id"] == step_id)


def pair(step_id: str, outcome: str, result: object = None) -> list:
    outcome_event = {"type": "outcome", "step": step_id, "outcome": outcome}
    if result is not None:
        outcome_event["result"] = result
    return [{"type": "entered", "step": step_id}, outcome_event]


def draft_with(items: object) -> list:
    return pair("draft", "drafted", {"status": "drafted", "summary": "s", "items": items})


def entries(*ends: str) -> list[dict]:
    return [{"end": end, "item": item, "run": RUN} for end, item in zip(ends, ("x", "y", "z"))]


RUN = "1-20261121T000000Z-aaaa"
D = draft_with(["x", "y", "z"])
G = [{"type": "entered", "step": "checks"}]
MEMBERS_PASS = pair("lint", "ok") + pair("claim", "free")
LINT = RunCommand("lint", 1, "diff-scope", None, (("run.range", "a..b"),))
CLAIM = RunCommand("claim", 1, "forge-claim", "status", (("run.repo", "o/r"), ("run.issue", "1510"), ("run.holder", "h")))
FAN_CALL = RunCall("fan", 1, "toy-fan-child", ("x", "y", "z"), 2, (("draft.items", ["x", "y", "z"]),))


def refusals(doc: dict, draft_outcomes: tuple[str, ...] = ()) -> tuple:
    """The checker's refusals of `doc` beside the fixture's prompts, its draft reply enum widened by `draft_outcomes`."""
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        for source in FIXTURE.iterdir():
            shutil.copy(source, directory / source.name)
        reply = json.loads((directory / "draft.reply.json").read_text(encoding="utf-8"))
        reply["properties"]["status"]["enum"] += list(draft_outcomes)
        (directory / "draft.reply.json").write_text(json.dumps(reply), encoding="utf-8")
        (directory / "toy-core.json").write_text(json.dumps(doc), encoding="utf-8")
        return procedure_check.check_directory(directory, procedure_terms.load_commands()).refusals


def fan() -> dict:
    return json.loads((FAN / "toy-fan.json").read_text(encoding="utf-8"))


def fan_refusals(doc: dict) -> tuple:
    """The checker's refusals of the fan `doc` beside the fan fixture's prompts and child."""
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        for source in FAN.iterdir():
            shutil.copy(source, directory / source.name)
        (directory / "toy-fan.json").write_text(json.dumps(doc), encoding="utf-8")
        return procedure_check.check_directory(directory, procedure_terms.load_commands()).refusals


STOP = Stop(name="needs-owner", need="owner-decision", reenter="draft")


class ToyTest(unittest.TestCase):
    def test_the_core_toy_is_a_checked_procedure(self) -> None:
        result = procedure_check.check_directory(FIXTURE, procedure_terms.load_commands())
        self.assertEqual(result.refusals, ())
        self.assertEqual(result.procedures, ("toy-core",))


class ActionTest(unittest.TestCase):
    def test_no_events_runs_the_first_command(self) -> None:
        self.assertEqual(
            next_action(toy(), INPUTS, []),
            RunCommand(step="scope", visit=1, command="diff-scope", subcommand=None, args=(("run.range", "a..b"),)),
        )

    def test_an_entered_step_returns_the_same_action(self) -> None:
        self.assertEqual(
            next_action(toy(), INPUTS, [{"type": "entered", "step": "scope"}]),
            next_action(toy(), INPUTS, []),
        )

    def test_an_agent_step_starts_a_session(self) -> None:
        self.assertEqual(
            next_action(toy(), INPUTS, pair("scope", "ok")),
            StartSession(
                step="draft",
                visit=1,
                role="implementer",
                prompt="draft.md",
                reply="draft.reply.json",
                args=(("run.issue", "1510"),),
            ),
        )

    def test_args_read_the_latest_result(self) -> None:
        events = (
            pair("scope", "ok")
            + pair("draft", "stuck", {"status": "stuck", "summary": "s1"})
            + pair("draft", "drafted", {"status": "drafted", "summary": "s2"})
        )
        self.assertEqual(
            next_action(toy(), INPUTS, events),
            StartSession(
                step="review",
                visit=1,
                role="reviewer",
                prompt="review.md",
                reply="review.reply.json",
                args=(("draft.summary", "s2"),),
            ),
        )

    def test_a_decide_step_publishes_its_verdict(self) -> None:
        doc = toy()
        step(doc, "tally")["on"]["accept"] = "publish"
        doc["steps"].append(
            {"id": "publish", "stage": "final review", "kind": "command", "command": "diff-scope",
             "holds": "run", "in": ["tally.verdict"], "on": {"ok": "done", "failed": "needs-owner", "refused": "needs-owner"}}
        )
        self.assertEqual(refusals(doc), ())
        events = (
            pair("scope", "ok")
            + pair("draft", "drafted", {"summary": "s"})
            + pair("review", "approve", {"verdict": "approve"})
        )
        self.assertEqual(
            next_action(doc, INPUTS, events),
            RunCommand(step="publish", visit=1, command="diff-scope", subcommand=None, args=(("tally.verdict", "accept"),)),
        )

    def test_a_decide_step_publishes_nothing_but_its_verdict(self) -> None:
        doc = toy()
        step(doc, "tally")["on"]["accept"] = "publish"
        doc["steps"].append(
            {"id": "publish", "stage": "final review", "kind": "command", "command": "diff-scope",
             "holds": "run", "in": ["tally.score"], "on": {"ok": "done", "failed": "needs-owner", "refused": "needs-owner"}}
        )
        self.assertEqual([(item.step, item.defect) for item in refusals(doc)], [("publish", "unknown_member")])

    def test_an_outcome_is_followed_to_a_stop(self) -> None:
        result = replay(toy(), INPUTS, pair("scope", "failed"))
        self.assertEqual(result.action, STOP)
        self.assertEqual(result.transitions, (Transition("scope", "failed", "needs-owner"),))

    def test_an_approved_review_is_done(self) -> None:
        events = (
            pair("scope", "ok")
            + pair("draft", "drafted", {"summary": "s"})
            + pair("review", "approve", {"verdict": "approve"})
        )
        result = replay(toy(), INPUTS, events)
        self.assertEqual(result.action, Done())
        self.assertEqual(result.transitions[-1], Transition("tally", "accept", "done"))

    def test_shell_outcomes_are_ordinary(self) -> None:
        for outcome in ("no-reply", "refused"):
            with self.subTest(outcome=outcome):
                doc = toy()
                step(doc, "draft")["on"][outcome] = "needs-owner"
                widening = () if outcome == "no-reply" else (outcome,)
                self.assertEqual(refusals(doc, widening), ())
                result = replay(doc, INPUTS, pair("scope", "ok") + pair("draft", outcome))
                self.assertEqual(result.action, STOP)
                self.assertEqual(result.transitions[-1], Transition("draft", outcome, "needs-owner"))


    def test_a_fired_bound_is_an_ordinary_outcome_of_the_core(self) -> None:
        doc = toy()
        self.assertEqual(refusals(doc), ())
        result = replay(doc, INPUTS, pair("scope", "ok") + pair("draft", "out-of-bounds", {"bound": "wall-time"}))
        self.assertEqual(result.action, Stop(name="step-failed", need="retry", reenter="draft"))
        self.assertEqual(result.transitions[-1], Transition("draft", "out-of-bounds", "step-failed"))


class GroupTest(unittest.TestCase):
    def test_a_group_runs_its_members_beside_each_other(self) -> None:
        self.assertEqual(fan_refusals(fan()), ())
        self.assertEqual(next_action(fan(), INPUTS, D), RunGroup("checks", 1, (LINT, CLAIM)))
        self.assertEqual(next_action(fan(), INPUTS, D + G), RunGroup("checks", 1, (LINT, CLAIM)))

    def test_a_reported_member_leaves_the_group_action(self) -> None:
        self.assertEqual(next_action(fan(), INPUTS, D + G + pair("lint", "ok")), RunGroup("checks", 1, (CLAIM,)))

    def test_a_group_passes_when_every_member_outcome_is_in_its_pass_set(self) -> None:
        for claim in ("free", "held_by"):
            with self.subTest(claim=claim):
                result = replay(fan(), INPUTS, D + G + pair("lint", "ok") + pair("claim", claim))
                self.assertEqual(result.action, FAN_CALL)
                self.assertIn(Transition("checks", "pass", "fan"), result.transitions)

    def test_a_group_is_blocked_when_one_member_outcome_is_outside_its_pass_set(self) -> None:
        result = replay(fan(), INPUTS, D + G + pair("lint", "failed") + pair("claim", "free"))
        self.assertIn(Transition("checks", "blocked", "checks"), result.transitions)
        self.assertEqual(
            result.action,
            RunGroup("checks", 2, (replace(LINT, visit=2), replace(CLAIM, visit=2))),
        )

    def test_member_outcomes_arrive_in_any_order(self) -> None:
        shuffled = (
            D
            + G
            + [{"type": "entered", "step": "lint"}, {"type": "entered", "step": "claim"}]
            + [{"type": "outcome", "step": "claim", "outcome": "free"}]
            + [{"type": "outcome", "step": "lint", "outcome": "ok"}]
        )
        self.assertEqual(replay(fan(), INPUTS, shuffled), replay(fan(), INPUTS, D + G + MEMBERS_PASS))
        self.assertEqual(next_action(fan(), INPUTS, shuffled), FAN_CALL)

    def test_a_member_result_is_read_under_the_member_id(self) -> None:
        doc = fan()
        step(doc, "once")["in"] = ["claim.verdict"]
        self.assertEqual(fan_refusals(doc), ())
        events = D + G + pair("lint", "ok") + pair("claim", "free", {"verdict": "free"})
        events += pair("fan", "done", {"items": entries("done", "done", "done")})
        self.assertEqual(
            next_action(doc, INPUTS, events),
            RunCall("once", 1, "toy-fan-child", None, 1, (("claim.verdict", "free"),)),
        )

    def test_a_member_past_its_bound_is_exhausted_and_blocks_the_group(self) -> None:
        doc = fan()
        step(doc, "lint")["max_visits"] = 1
        self.assertEqual(fan_refusals(doc), ())
        blocked = D + G + pair("lint", "failed") + pair("claim", "free")
        self.assertEqual(
            next_action(doc, INPUTS, blocked),
            RunGroup("checks", 2, (replace(CLAIM, visit=2),)),
        )
        result = replay(doc, INPUTS, blocked + G + pair("claim", "free"))
        self.assertEqual(
            result.transitions[-3:],
            (
                Transition("checks", "blocked", "checks"),
                Transition("checks", "blocked", "checks"),
                Transition("checks", "exhausted", "needs-owner"),
            ),
        )
        self.assertEqual(result.action, Stop("needs-owner", "owner-decision", "draft"))
        self.assertEqual(
            result.graded,
            (Graded("checks", 1, "blocked", "checks"), Graded("checks", 2, "blocked", "checks")),
        )

    def test_each_group_grade_is_named_with_its_visit(self) -> None:
        failed = G + pair("lint", "failed") + pair("claim", "free")
        first = replay(fan(), INPUTS, D + failed)
        self.assertEqual(first.graded, (Graded("checks", 1, "blocked", "checks"),))
        second = replay(fan(), INPUTS, D + failed + failed)
        self.assertEqual(
            second.graded,
            (Graded("checks", 1, "blocked", "checks"), Graded("checks", 2, "blocked", "checks")),
        )
        self.assertEqual(second.transitions[-1], Transition("checks", "exhausted", "needs-owner"))
        self.assertNotIn("exhausted", [grade.outcome for grade in second.graded])

    def test_a_group_of_decide_members_is_graded_with_no_action(self) -> None:
        doc = decide_member()
        del step(doc, "checks")["members"][1]
        doc["steps"] = [item for item in doc["steps"] if item["id"] != "claim"]
        self.assertEqual(fan_refusals(doc), ())
        result = replay(doc, INPUTS, summarised("approve"))
        self.assertEqual(result.action, FAN_CALL)
        self.assertEqual(result.graded, (Graded("checks", 1, "pass", "fan"),))

    def test_a_decide_member_is_graded_when_its_group_is_entered(self) -> None:
        doc = decide_member()
        self.assertEqual(fan_refusals(doc), ())
        self.assertEqual(next_action(doc, INPUTS, summarised("approve")), RunGroup("checks", 1, (CLAIM,)))
        passed = replay(doc, INPUTS, summarised("approve") + G + pair("claim", "free"))
        self.assertEqual(passed.action, FAN_CALL)
        blocked = replay(doc, INPUTS, summarised("s") + G + pair("claim", "free"))
        self.assertIn(Transition("checks", "blocked", "checks"), blocked.transitions)
        self.assertEqual(blocked.graded, (Graded("checks", 1, "blocked", "checks"),))

    def test_a_group_with_an_input_that_has_no_value_raises_before_any_member_runs(self) -> None:
        doc = fan()
        step(doc, "checks")["in"] = ["draft.ghost"]
        with self.assertRaises(engine_core.CoreError):
            replay(doc, INPUTS, D)

    def test_a_walk_that_raises_after_a_group_grade_reports_the_grade(self) -> None:
        doc = fan()
        step(doc, "fan")["each"] = "draft.status"
        with self.assertRaises(engine_core.CoreError) as raised:
            replay(doc, INPUTS, D + G + MEMBERS_PASS)
        self.assertEqual(raised.exception.graded, (Graded("checks", 1, "pass", "fan"),))


def summarised(summary: str) -> list:
    return pair("draft", "drafted", {"status": "drafted", "summary": summary, "items": ["x", "y", "z"]})


def decide_member() -> dict:
    doc = fan()
    doc["steps"][2] = {"id": "lint", "stage": "final review", "kind": "decide", "grader": "toy-tally",
                       "holds": "run", "in": ["draft.summary"], "max_visits": 2}
    step(doc, "checks")["members"][0] = {"step": "lint", "pass": ["accept"]}
    return doc


def absent_member_procedure(members: list[str]) -> dict:
    """A decide `d` reading `.verdict` of each of `members`, behind a group `g` of those that are steps."""
    steps = [{"id": "d", "stage": "final review", "kind": "decide", "grader": "probe", "holds": "run",
              "in": [f"{name}.verdict" for name in members], "on": {"seen": "done"}}]
    return {"format": 1, "inputs": [], "stops": {}, "steps": steps}


class AbsentMemberTest(unittest.TestCase):
    def read(self, procedure: dict, events: list) -> tuple:
        calls: list[dict] = []

        def record(values: dict) -> str:
            calls.append(dict(values))
            return "seen"

        with mock.patch.dict(engine_graders.GRADERS, {"probe": Grader(("seen",), record)}):
            return replay(procedure, {}, events).action, calls

    def test_a_decide_after_a_group_reads_none_for_a_member_that_stored_no_such_member(self) -> None:
        procedure = absent_member_procedure(["a", "b"])
        procedure["steps"] = [
            {"id": "g", "stage": "final review", "kind": "group", "holds": "run",
             "members": [{"step": "a", "pass": ["ok"]}, {"step": "b", "pass": ["ok"]}],
             "on": {"pass": "d", "blocked": "d"}},
            {"id": "a", "stage": "final review", "kind": "agent", "holds": "run", "role": "reviewer",
             "prompt": "p.md", "reply": "r.json", "outcome_from": "status", "in": [], "on": {}},
            {"id": "b", "stage": "final review", "kind": "command", "holds": "run", "command": "c",
             "in": [], "on": {}},
        ] + procedure["steps"]
        events = [{"type": "entered", "step": "g"}] + pair("a", "no-reply", {}) + pair(
            "b", "ok", {"verdict": "ok"})
        action, calls = self.read(procedure, events)
        self.assertEqual(action, Done())
        self.assertEqual(calls, [{"a.verdict": None, "b.verdict": "ok"}])

    def test_a_decide_reading_an_absent_member_of_a_non_member_step_still_raises(self) -> None:
        procedure = absent_member_procedure(["c"])
        procedure["steps"][0]["in"] = ["c.missing"]
        procedure["steps"].insert(0, {"id": "c", "stage": "final review", "kind": "command",
                                      "holds": "run", "command": "c", "in": [], "on": {"ok": "d"}})
        with self.assertRaises(engine_core.CoreError) as raised:
            self.read(procedure, pair("c", "ok", {}))
        self.assertIn("c.missing", str(raised.exception))


class CallTest(unittest.TestCase):
    def test_a_call_over_a_list_returns_its_items_and_bound(self) -> None:
        self.assertEqual(next_action(fan(), INPUTS, D + G + MEMBERS_PASS), FAN_CALL)
        self.assertEqual(next_action(fan(), INPUTS, D + G + MEMBERS_PASS + [{"type": "entered", "step": "fan"}]), FAN_CALL)
        stopped = D + G + MEMBERS_PASS + pair("fan", "child-stop", {"items": entries("done", "child-stop", "done")})
        self.assertEqual(next_action(fan(), INPUTS, stopped), Stop("needs-owner", "owner-decision", "draft"))

    def test_a_sequential_call_reports_no_item_after_one_that_did_not_end_done(self) -> None:
        procedure = fan()
        call = step(procedure, "fan")
        del call["parallel"]
        call["sequential"] = True
        before = D + G + MEMBERS_PASS
        halted = before + pair("fan", "child-stop", {"items": entries("done", "child-stop")})
        self.assertEqual(next_action(procedure, INPUTS, halted), Stop("needs-owner", "owner-decision", "draft"))
        for ends, outcome in ((("child-stop", "done", "done"), "child-stop"), (("done", "child-stop", "done"), "child-stop")):
            with self.subTest(ends=ends), self.assertRaises(engine_core.CoreError) as raised:
                next_action(procedure, INPUTS, before + pair("fan", outcome, {"items": entries(*ends)}))
            self.assertIn("sequential", str(raised.exception))

    def test_a_call_without_each_runs_once(self) -> None:
        events = D + G + MEMBERS_PASS + pair("fan", "done", {"items": entries("done", "done", "done")})
        self.assertEqual(next_action(fan(), INPUTS, events), RunCall("once", 1, "toy-fan-child", None, 1, ()))
        once = pair("once", "done", {"items": [{"end": "done", "item": None, "run": RUN}]})
        self.assertEqual(next_action(fan(), INPUTS, events + once), Done())

    def test_a_call_over_an_empty_list_has_no_items_and_is_done(self) -> None:
        empty = draft_with([]) + G + MEMBERS_PASS
        self.assertEqual(next_action(fan(), INPUTS, empty), RunCall("fan", 1, "toy-fan-child", (), 2, (("draft.items", []),)))
        events = empty + pair("fan", "done", {"items": []})
        self.assertEqual(next_action(fan(), INPUTS, events), RunCall("once", 1, "toy-fan-child", None, 1, ()))

    def test_call_outcome_is_done_or_the_first_stop_in_list_order(self) -> None:
        self.assertEqual(call_outcome([]), "done")
        self.assertEqual(call_outcome(["done", "done"]), "done")
        self.assertEqual(call_outcome(["done", "b-stop", "a-stop"]), "b-stop")
        self.assertEqual(call_outcome(["a-stop"]), "a-stop")


class VisitTest(unittest.TestCase):
    def test_the_entry_past_max_visits_is_exhausted(self) -> None:
        events = pair("scope", "ok") + pair("draft", "stuck")
        second = next_action(toy(), INPUTS, events)
        self.assertIsInstance(second, StartSession)
        self.assertEqual((second.step, second.visit), ("draft", 2))
        result = replay(toy(), INPUTS, events + pair("draft", "stuck"))
        self.assertEqual(result.action, STOP)
        self.assertNotIsInstance(result.action, (RunCommand, StartSession))
        self.assertEqual(
            result.transitions[-2:],
            (Transition("draft", "stuck", "draft"), Transition("draft", "exhausted", "needs-owner")),
        )

    def test_max_visits_defaults_to_one(self) -> None:
        doc = toy()
        del step(doc, "draft")["max_visits"]
        result = replay(doc, INPUTS, pair("scope", "ok") + pair("draft", "stuck"))
        self.assertEqual(result.action, STOP)
        self.assertEqual(result.transitions[-1], Transition("draft", "exhausted", "needs-owner"))

    def test_an_entry_past_the_exhausted_entry_raises(self) -> None:
        doc = toy()
        step(doc, "draft")["on"]["exhausted"] = "draft"
        events = pair("scope", "ok") + pair("draft", "stuck") * 2
        caught: list[BaseException] = []

        def run() -> None:
            try:
                replay(doc, INPUTS, events)
            except BaseException as error:  # noqa: BLE001 - the thread reports what it raised
                caught.append(error)

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(timeout=10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(caught), 1)
        self.assertIsInstance(caught[0], engine_core.CoreError)


class DecideTest(unittest.TestCase):
    def test_a_decide_step_follows_its_grader(self) -> None:
        for returned in ("revise", "accept"):
            with self.subTest(returned=returned):
                calls: list[dict] = []
                recorder = Grader(("accept", "revise"), lambda values: calls.append(dict(values)) or returned)
                events = (
                    pair("scope", "ok")
                    + pair("draft", "drafted", {"summary": "s"})
                    + pair("review", "approve", {"verdict": "seen"})
                )
                with mock.patch.dict(engine_graders.GRADERS, {"toy-tally": recorder}):
                    result = replay(toy(), INPUTS, events)
                self.assertEqual(calls, [{"review.verdict": "seen"}])
                if returned == "revise":
                    self.assertEqual(result.action, STOP)
                    self.assertEqual(result.transitions[-1], Transition("tally", "revise", "needs-owner"))
                else:
                    self.assertEqual(result.action, Done())

    def test_a_decide_transition_carries_the_findings_its_grader_names(self) -> None:
        doc = inline(
            [{"id": "d", "stage": "final review", "kind": "decide", "grader": "named-stub", "holds": "run",
              "in": [], "on": {"x": "done"}}],
            "d",
        )
        stub = Grader(("x",), lambda r: "x", names=lambda r: ({"finding": "a:1", "restates": "b:1"},))
        with mock.patch.dict(engine_graders.GRADERS, {"named-stub": stub}):
            result = replay(doc, {}, [])
        self.assertEqual(result.transitions[0].named, ({"finding": "a:1", "restates": "b:1"},))
        self.assertEqual(result.transitions[0], Transition("d", "x", "done", 1))

    def test_the_toy_grader_reads_the_result_not_the_outcome(self) -> None:
        prefix = pair("scope", "ok") + pair("draft", "drafted", {"summary": "s"})
        revised = prefix + pair("review", "approve", {"verdict": "revise"})
        approved = prefix + pair("review", "approve", {"verdict": "approve"})
        self.assertEqual(next_action(toy(), INPUTS, revised), STOP)
        self.assertEqual(next_action(toy(), INPUTS, approved), Done())


DRAFTED = {"status": "drafted", "summary": "s"}
E1 = (
    pair("scope", "ok")
    + pair("draft", "drafted", DRAFTED)
    + [
        {"type": "entered", "step": "review"},
        {"type": "outcome", "step": "review", "outcome": "revise", "result": {"verdict": "revise"}, "head": "h1"},
    ]
)
DONE_EVENTS = (
    pair("scope", "ok") + pair("draft", "drafted", DRAFTED) + pair("review", "approve", {"verdict": "approve"})
)


def C(step_id: str, visit: int | None) -> dict:
    return {"type": "continued", "step": step_id, "visit": visit}


def DRAFT(visit: int) -> StartSession:
    return StartSession(
        step="draft",
        visit=visit,
        role="implementer",
        prompt="draft.md",
        reply="draft.reply.json",
        args=(("run.issue", "1510"),),
    )


def SCOPE(visit: int, recheck: bool = False) -> RunCommand:
    return RunCommand(
        step="scope",
        visit=visit,
        command="diff-scope",
        subcommand=None,
        args=(("run.range", "a..b"),),
        recheck=recheck,
    )


def M(visit: int, recheck: bool) -> RunCommand:
    return RunCommand(
        step="m",
        visit=visit,
        command="diff-scope",
        subcommand=None,
        args=(("run.range", "a..b"),),
        recheck=recheck,
    )


def inline(steps: list[dict], reenter: str) -> dict:
    return {
        "inputs": ["holder", "issue", "range", "repo"],
        "stops": {"needs-owner": {"need": "owner-decision", "reenter": reenter}},
        "steps": steps,
    }


DECIDE = inline(
    [
        {"id": "scope", "stage": "setup", "kind": "command", "command": "diff-scope", "holds": "run",
         "in": ["run.range"], "on": {"ok": "tally", "failed": "needs-owner"}},
        {"id": "tally", "stage": "final review", "kind": "decide", "grader": "toy-tally", "holds": "run",
         "in": ["scope.verdict"], "on": {"accept": "done", "revise": "needs-owner"}},
    ],
    "tally",
)
LOOP = inline(
    [
        {"id": "a", "stage": "setup", "kind": "command", "command": "diff-scope", "holds": "live",
         "in": ["run.range"], "on": {"ok": "m", "failed": "needs-owner"}},
        {"id": "m", "stage": "building", "kind": "command", "command": "diff-scope", "holds": "run",
         "mutates": True, "check": {"command": "diff-scope"}, "max_visits": 3, "in": ["run.range"],
         "on": {"ok": "m", "failed": "needs-owner", "exhausted": "done"}},
    ],
    "a",
)


class ContinueTest(unittest.TestCase):
    def test_a_moved_head_reenters_at_the_head_step_and_rewinds_its_visit(self) -> None:
        self.assertEqual(reentry(toy(), INPUTS, E1, "h2"), Reentry(step="review", visit=1, stale=("review",)))
        self.assertEqual(
            next_action(toy(), INPUTS, E1 + [C("review", 1)]),
            StartSession(
                step="review",
                visit=2,
                role="reviewer",
                prompt="review.md",
                reply="review.reply.json",
                args=(("draft.summary", "s"),),
            ),
        )

    def test_a_rewind_forgets_the_heads_it_discarded(self) -> None:
        self.assertEqual(reentry(toy(), INPUTS, E1 + [C("review", 1)], "h2"), Reentry("review", 2, ()))

    def test_an_unchanged_head_reenters_at_the_stops_reenter_step(self) -> None:
        self.assertEqual(reentry(toy(), INPUTS, E1, "h1"), Reentry("draft", 1, ()))

    def test_a_pinned_stop_reenters_at_its_reenter_step_whatever_is_stale(self) -> None:
        doc = toy()
        doc["stops"]["needs-owner"]["pinned"] = True
        self.assertEqual(reentry(doc, INPUTS, E1, "h2"), Reentry("draft", 1, ()))
        self.assertEqual(reentry(doc, INPUTS, E1, None), Reentry("draft", 1, ()))
        step(doc, "scope")["holds"] = "live"
        self.assertEqual(reentry(doc, INPUTS, E1, "h1"), Reentry("draft", 1, ()))
        self.assertEqual(next_action(doc, INPUTS, E1 + [C("draft", 1)]), DRAFT(2))

    def test_a_stop_with_again_reenters_the_latest_arrival_of_those_steps(self) -> None:
        doc = toy()
        doc["stops"]["needs-owner"]["reenter"] = "scope"
        doc["stops"]["needs-owner"]["again"] = ["draft"]
        self.assertEqual(reentry(doc, INPUTS, E1, "h1"), Reentry("draft", 1, ()))
        self.assertEqual(engine_core.again(doc, INPUTS, E1), Reentry("draft", 1, ()))

    def test_a_stop_with_again_and_no_arrival_of_those_steps_reenters_its_reenter_step(self) -> None:
        events = pair("scope", "failed")
        doc = toy()
        doc["stops"]["needs-owner"]["again"] = ["review"]
        self.assertEqual(reentry(doc, INPUTS, events, "h1"), Reentry("draft", None, ()))
        self.assertIsNone(engine_core.again(doc, INPUTS, events))

    def test_again_is_none_at_a_stop_without_again(self) -> None:
        self.assertIsNone(engine_core.again(toy(), INPUTS, E1))

    def test_a_stale_result_wins_over_again(self) -> None:
        doc = toy()
        doc["stops"]["needs-owner"]["reenter"] = "scope"
        doc["stops"]["needs-owner"]["again"] = ["draft"]
        plain = toy()
        plain["stops"]["needs-owner"]["reenter"] = "scope"
        self.assertEqual(reentry(doc, INPUTS, E1, "h2"), reentry(plain, INPUTS, E1, "h2"))
        self.assertEqual(engine_core.again(doc, INPUTS, E1), Reentry("draft", 1, ()))

    def test_again_leaves_an_uninterrupted_walk_unchanged(self) -> None:
        doc = toy()
        doc["stops"]["needs-owner"]["again"] = ["draft"]
        self.assertEqual(replay(doc, INPUTS, E1).action, replay(toy(), INPUTS, E1).action)
        self.assertEqual(replay(doc, INPUTS, E1).transitions, replay(toy(), INPUTS, E1).transitions)

    def test_a_stop_reenter_step_never_reached_is_entered_fresh(self) -> None:
        events = pair("scope", "failed")
        self.assertEqual(reentry(toy(), INPUTS, events, "h1"), Reentry("draft", None, ()))
        self.assertEqual(next_action(toy(), INPUTS, events + [C("draft", None)]), DRAFT(1))

    def test_a_rewind_to_a_stop_reenter_restores_its_visit_bound(self) -> None:
        events = pair("scope", "ok") + pair("draft", "stuck") * 2
        self.assertEqual(reentry(toy(), INPUTS, events, None), Reentry("draft", 2, ()))
        self.assertEqual(next_action(toy(), INPUTS, events + [C("draft", 2)]), DRAFT(4))
        result = replay(toy(), INPUTS, events + [C("draft", 2)] + pair("draft", "stuck"))
        self.assertEqual(result.action, STOP)
        self.assertEqual(result.transitions[-1], Transition("draft", "exhausted", "needs-owner"))

    def test_a_transition_names_the_visit_it_left_and_a_rewind_never_reuses_a_number(self) -> None:
        events = pair("scope", "ok") + pair("draft", "stuck") * 2
        walked = replay(toy(), INPUTS, events)
        self.assertEqual([(t.step, t.outcome, t.visit) for t in walked.transitions],
                         [("scope", "ok", 1), ("draft", "stuck", 1), ("draft", "stuck", 2),
                          ("draft", "exhausted", 3)])
        again = replay(toy(), INPUTS, events + [C("draft", 2)] + pair("draft", "stuck"))
        self.assertEqual([(t.step, t.outcome, t.visit) for t in again.transitions],
                         [("scope", "ok", 1), ("draft", "stuck", 1), ("draft", "stuck", 4),
                          ("draft", "exhausted", 5)])

    def test_a_stop_reentering_a_graded_decide_rewinds_it_at_its_visit(self) -> None:
        events = pair("scope", "ok", {"verdict": "revise"})
        self.assertEqual(reentry(DECIDE, INPUTS, events, None), Reentry("tally", 1, ()))
        result = replay(DECIDE, INPUTS, events + [C("tally", 1)])
        self.assertEqual(result.action, Stop("needs-owner", "owner-decision", "tally"))
        self.assertEqual(result.transitions, replay(DECIDE, INPUTS, events).transitions)

    def test_an_interrupted_step_is_reentered_under_a_new_visit(self) -> None:
        events = pair("scope", "ok") + [{"type": "entered", "step": "draft"}]
        self.assertEqual(reentry(toy(), INPUTS, events, None), Reentry("draft", 1, ()))
        self.assertEqual(next_action(toy(), INPUTS, events + [C("draft", 1)]), DRAFT(2))

    def test_a_step_never_entered_keeps_its_visit(self) -> None:
        events = pair("scope", "ok")
        self.assertEqual(reentry(toy(), INPUTS, events, None), Reentry("draft", 1, ()))
        self.assertEqual(next_action(toy(), INPUTS, events + [C("draft", 1)]), DRAFT(1))

    def test_a_live_result_is_stale_whatever_the_head(self) -> None:
        doc = toy()
        step(doc, "scope")["holds"] = "live"
        events = pair("scope", "ok") + [{"type": "entered", "step": "draft"}]
        self.assertEqual(reentry(doc, INPUTS, events, "h1"), Reentry("scope", 1, ("scope",)))
        self.assertEqual(next_action(doc, INPUTS, events + [C("scope", 1)]), SCOPE(2))

    def test_a_read_result_is_stale_whatever_the_head(self) -> None:
        doc = toy()
        step(doc, "scope")["holds"] = "read"
        events = pair("scope", "ok") + [{"type": "entered", "step": "draft"}]
        self.assertEqual(reentry(doc, INPUTS, events, "h1"), Reentry("scope", 1, ("scope",)))

    def test_an_unreadable_or_unrecorded_head_is_stale(self) -> None:
        self.assertEqual(reentry(toy(), INPUTS, E1, None).stale, ("review",))
        unrecorded = copy.deepcopy(E1)
        del unrecorded[-1]["head"]
        self.assertEqual(reentry(toy(), INPUTS, unrecorded, "h1").stale, ("review",))

    def test_the_earliest_stale_result_in_executed_order_wins(self) -> None:
        doc = toy()
        by_id = {item["id"]: item for item in doc["steps"]}
        doc["steps"] = [by_id[name] for name in ("scope", "tally", "review", "draft")]
        by_id["draft"]["holds"] = "live"
        self.assertEqual(reentry(doc, INPUTS, E1, "h2"), Reentry("draft", 1, ("draft", "review")))
        self.assertEqual(next_action(doc, INPUTS, E1 + [C("draft", 1)]), DRAFT(2))

    def test_only_a_steps_latest_result_is_judged(self) -> None:
        doc = toy()
        step(doc, "draft")["holds"] = "head"
        events = (
            pair("scope", "ok")
            + [
                {"type": "entered", "step": "draft"},
                {"type": "outcome", "step": "draft", "outcome": "stuck", "head": "h0"},
                {"type": "entered", "step": "draft"},
                {"type": "outcome", "step": "draft", "outcome": "drafted", "result": DRAFTED, "head": "h1"},
                {"type": "entered", "step": "review"},
            ]
        )
        self.assertEqual(reentry(doc, INPUTS, events, "h1"), Reentry("review", 1, ()))

    def test_a_mutating_command_is_rechecked_once_for_each_visit_a_rewind_discarded(self) -> None:
        history = pair("a", "ok") + pair("m", "ok") + [{"type": "entered", "step": "m"}]
        self.assertEqual(next_action(LOOP, INPUTS, pair("a", "ok")), M(1, False))
        self.assertEqual(
            next_action(LOOP, INPUTS, pair("a", "ok") + [{"type": "entered", "step": "m"}, C("m", 1)]),
            M(2, True),
        )
        rewound = history + [C("a", 1)]
        again = next_action(LOOP, INPUTS, rewound)
        self.assertIsInstance(again, RunCommand)
        self.assertEqual((again.step, again.visit, again.recheck), ("a", 2, False))
        self.assertEqual(next_action(LOOP, INPUTS, rewound + pair("a", "ok")), M(3, True))
        self.assertEqual(next_action(LOOP, INPUTS, rewound + pair("a", "ok") + pair("m", "ok")), M(4, True))
        self.assertEqual(next_action(LOOP, INPUTS, rewound + pair("a", "ok") + pair("m", "ok") * 2), M(5, False))
        second = rewound + pair("a", "ok") + [{"type": "entered", "step": "m"}, C("m", 3)]
        self.assertEqual(next_action(LOOP, INPUTS, second), M(4, True))
        self.assertEqual(next_action(LOOP, INPUTS, second + pair("m", "ok")), M(5, True))
        self.assertEqual(next_action(toy(), INPUTS, [{"type": "entered", "step": "scope"}, C("scope", 1)]), SCOPE(2))

    def test_a_rewound_upstream_that_changes_the_arguments_still_owes_the_check(self) -> None:
        doc = inline(
            [
                {"id": "s", "stage": "setup", "kind": "command", "command": "diff-scope", "holds": "head",
                 "in": ["run.range"], "on": {"ok": "m", "failed": "needs-owner"}},
                {"id": "m", "stage": "building", "kind": "command", "command": "diff-scope", "holds": "run",
                 "mutates": True, "check": {"command": "diff-scope"}, "in": ["s.title"],
                 "on": {"ok": "done", "failed": "needs-owner"}},
            ],
            "s",
        )
        first = pair("s", "ok", {"title": "t1"})
        events = first + [{"type": "entered", "step": "m"}, C("s", 1)] + pair("s", "ok", {"title": "t2"})
        action = next_action(doc, INPUTS, events)
        self.assertEqual((action.step, action.args, action.recheck), ("m", (("s.title", "t2"),), True))
        self.assertEqual(next_action(doc, INPUTS, first), RunCommand(
            "m", 1, "diff-scope", None, (("s.title", "t1"),), False))

    def test_a_mutating_group_member_is_rechecked_once_for_each_visit_a_rewind_discarded(self) -> None:
        doc = fan()
        step(doc, "lint").update(mutates=True, check={"command": "diff-scope"})
        killed = D + G + pair("lint", "ok") + [{"type": "entered", "step": "claim"}]
        owing = replace(LINT, visit=2, recheck=True)
        self.assertEqual(next_action(doc, INPUTS, D + G), RunGroup("checks", 1, (LINT, CLAIM)))
        again = next_action(doc, INPUTS, killed + [C("checks", 1)])
        self.assertEqual(again, RunGroup("checks", 2, (owing, replace(CLAIM, visit=2))))
        entered = killed + [C("checks", 1)] + G + [{"type": "entered", "step": "lint"}]
        self.assertEqual(next_action(doc, INPUTS, entered).members[0], replace(LINT, visit=2))
        rewound = killed + [C("draft", 1)] + D
        self.assertEqual(next_action(doc, INPUTS, rewound), RunGroup("checks", 2, (owing, replace(CLAIM, visit=2))))

    def test_a_call_a_rewind_discarded_owes_the_check_of_its_children(self) -> None:
        events = D + G + MEMBERS_PASS
        self.assertEqual(next_action(fan(), INPUTS, events + [{"type": "entered", "step": "fan"}]), FAN_CALL)
        self.assertEqual(
            next_action(fan(), INPUTS, events + [{"type": "entered", "step": "fan"}, C("fan", 1)]),
            replace(FAN_CALL, visit=2, recheck=True),
        )

    def test_a_granted_continue_leaves_a_pending_call_for_the_named_step_and_owes_its_recheck(self) -> None:
        granted = {"type": "continued", "step": "checks", "visit": None, "granted": True}
        pending = D + G + MEMBERS_PASS + [{"type": "entered", "step": "fan"}]
        self.assertEqual(next_action(fan(), INPUTS, pending), FAN_CALL)
        action = next_action(fan(), INPUTS, pending + [granted])
        self.assertIsInstance(action, RunGroup)
        self.assertEqual((action.step, action.visit), ("checks", 2))
        again = next_action(fan(), INPUTS, pending + [granted] + G + MEMBERS_PASS)
        self.assertEqual(again, replace(FAN_CALL, visit=2, recheck=True))
        plain = {key: value for key, value in granted.items() if key != "granted"}
        with self.assertRaisesRegex(engine_core.CoreError, "continued without a visit while 'fan' is pending"):
            next_action(fan(), INPUTS, pending + [plain])

    def test_a_done_run_has_no_reentry(self) -> None:
        with self.assertRaises(engine_core.CoreError):
            reentry(toy(), INPUTS, DONE_EVENTS, "h1")


def R(step_id: str, visits: dict[str, int]) -> dict:
    return {"type": "reentered", "step": step_id, "visits": visits}


def REVIEW(summary: str) -> StartSession:
    return StartSession(step="review", visit=1, role="reviewer", prompt="review.md", reply="review.reply.json",
                        args=(("draft.summary", summary),))


class ReentryTest(unittest.TestCase):
    def test_a_reentered_run_starts_at_its_step_with_the_results_of_the_steps_the_procedure_still_has(self) -> None:
        gone = pair("a-step-an-update-removed", "ok", {"x": 1})
        events = pair("scope", "ok") + pair("draft", "drafted", DRAFTED) + gone
        events.append(R("review", {"scope": 1, "draft": 1, "a-step-an-update-removed": 4}))

        self.assertEqual(next_action(toy(), INPUTS, events), REVIEW("s"))

    def test_a_reentered_step_takes_the_next_visit_number_and_a_mutating_command_owes_its_check(self) -> None:
        before = pair("a", "ok") + pair("m", "ok") + pair("m", "ok") + [{"type": "entered", "step": "m"}]
        events = before + [R("m", {"a": 1, "m": 3})]

        self.assertEqual(next_action(LOOP, INPUTS, events), M(4, True))
        self.assertEqual(next_action(LOOP, INPUTS, events + [{"type": "entered", "step": "m"}]), M(4, False))
        self.assertEqual(next_action(LOOP, INPUTS, events + pair("m", "ok")), M(5, False))

    def test_only_the_latest_reentered_event_starts_the_walk_and_the_events_before_it_leave_their_latest_results(self) -> None:
        events = (pair("scope", "ok") + pair("draft", "drafted", {"status": "drafted", "summary": "first"})
                  + [R("draft", {"scope": 1, "draft": 1})]
                  + pair("draft", "drafted", {"status": "drafted", "summary": "second"})
                  + [R("review", {"scope": 1, "draft": 2})])

        self.assertEqual(next_action(toy(), INPUTS, events), REVIEW("second"))

    def test_a_reentered_event_naming_no_step_of_the_procedure_is_an_error(self) -> None:
        with self.assertRaises(engine_core.CoreError):
            next_action(toy(), INPUTS, pair("scope", "ok") + [R("renamed", {"scope": 1})])


def skipped_mark(brief_kind: str = "command", mutates: bool = False, mark_subcommand: str | None = "branch-head",
                 reads: str = "mark.began_from") -> dict:
    """A `fix` then a `brief` reading `reads` (a member of `mark`) and `fix.start_head`, `mark` a step a re-entry at
    `fix` skipped (`mark` is never reached)."""
    brief = {"id": "brief", "stage": "final review", "kind": brief_kind, "holds": "run",
             "in": [reads, "fix.start_head"], "on": {"filled": "done"}}
    if brief_kind == "command":
        brief.update(command="c", **({"mutates": True} if mutates else {}))
    else:
        brief.update(role="reviewer", prompt="p.md", reply="r.json", outcome_from="status")
    fix = {"id": "fix", "stage": "final review", "kind": "agent", "holds": "run", "role": "reviewer",
           "prompt": "p.md", "reply": "r.json", "outcome_from": "status", "in": [], "on": {"done": "brief"}}
    mark = {"id": "mark", "stage": "final review", "kind": "command", "holds": "run", "command": "c", "in": [],
            "on": {"read": "fix"}}
    if mark_subcommand:
        mark["subcommand"] = mark_subcommand
    return {"format": 1, "inputs": [], "stops": {}, "steps": [fix, brief, mark]}


class ReentrySkippedStepTest(unittest.TestCase):
    AFTER_RE_ENTRY = pair("fix", "done", {"start_head": "s1"}) + [R("fix", {"fix": 1})] + pair(
        "fix", "done", {"start_head": "s2"})

    def test_a_command_reached_after_a_re_entry_reads_a_step_with_no_result_as_blank(self) -> None:
        action = next_action(skipped_mark(), INPUTS, self.AFTER_RE_ENTRY)

        self.assertIsInstance(action, RunCommand)
        self.assertEqual(action.step, "brief")
        self.assertEqual(action.args, (("mark.began_from", ""), ("fix.start_head", "s2")))

    def test_with_no_re_entry_a_read_of_a_step_with_no_result_still_raises(self) -> None:
        with self.assertRaises(engine_core.CoreError):
            next_action(skipped_mark(), INPUTS, pair("fix", "done", {"start_head": "s1"}))

    def test_the_step_re_entered_at_still_raises_for_a_step_with_no_result(self) -> None:
        with self.assertRaises(engine_core.CoreError):
            next_action(skipped_mark(), INPUTS, pair("fix", "done", {"start_head": "s1"}) + [R("brief", {"fix": 1})])

    def test_a_mutating_command_after_a_re_entry_still_raises(self) -> None:
        with self.assertRaises(engine_core.CoreError):
            next_action(skipped_mark(mutates=True), INPUTS, self.AFTER_RE_ENTRY)

    def test_a_non_mutating_command_after_a_re_entry_still_raises_for_a_step_that_is_not_a_mark(self) -> None:
        # a command that is not a `branch-head` mark (a merge declared without `mutates`, reading a pull request)
        for subcommand in (None, "pr-create"):
            with self.subTest(subcommand=subcommand), self.assertRaises(engine_core.CoreError):
                next_action(skipped_mark(mark_subcommand=subcommand), INPUTS, self.AFTER_RE_ENTRY)

    def test_an_agent_step_after_a_re_entry_still_raises(self) -> None:
        with self.assertRaises(engine_core.CoreError):
            next_action(skipped_mark(brief_kind="agent"), INPUTS, self.AFTER_RE_ENTRY)

    def test_a_step_with_a_result_that_lacks_the_member_still_raises_after_a_re_entry(self) -> None:
        with self.assertRaises(engine_core.CoreError):
            next_action(skipped_mark(), INPUTS, pair("mark", "read", {}) + self.AFTER_RE_ENTRY)

    def test_a_non_mutating_command_after_a_re_entry_still_raises_for_any_other_member_of_a_step_with_no_result(self) -> None:
        for member in ("mark.verdict", "mark.start_head", "mark.began_from_head"):
            with self.subTest(member=member), self.assertRaises(engine_core.CoreError):
                next_action(skipped_mark(reads=member), INPUTS, self.AFTER_RE_ENTRY)


def checked_brief(subcommand: str | None = "rereview-brief", reads: str = "checks.head", mutates: bool = False) -> dict:
    """A `checks` command then a `brief` command reading `reads` (a member of `checks`)."""
    checks = {"id": "checks", "stage": "final review", "kind": "command", "holds": "run", "command": "c", "in": [],
              "on": {"passed": "brief"}}
    brief = {"id": "brief", "stage": "final review", "kind": "command", "holds": "run", "command": "c",
             "in": [reads], "on": {"filled": "done"}, **({"subcommand": subcommand} if subcommand else {}),
             **({"mutates": True} if mutates else {})}
    return {"format": 1, "inputs": [], "stops": {}, "steps": [checks, brief]}


class AbsentHeadTest(unittest.TestCase):
    def test_a_re_review_brief_reads_the_head_a_checks_result_lacks_as_blank_with_no_re_entry(self) -> None:
        action = next_action(checked_brief(), INPUTS, pair("checks", "passed", {"verdict": "error"}))

        self.assertIsInstance(action, RunCommand)
        self.assertEqual((action.step, action.args), ("brief", (("checks.head", ""),)))

    def test_a_re_review_brief_reads_the_head_a_checks_result_carries(self) -> None:
        action = next_action(checked_brief(), INPUTS, pair("checks", "passed", {"head": "h1"}))

        self.assertEqual(action.args, (("checks.head", "h1"),))

    def test_a_step_that_is_not_a_re_review_brief_still_raises_for_the_head_a_result_lacks(self) -> None:
        for subcommand in (None, "branch-head", "pr-create"):
            with self.subTest(subcommand=subcommand), self.assertRaises(engine_core.CoreError):
                next_action(checked_brief(subcommand), INPUTS, pair("checks", "passed", {"verdict": "error"}))

    def test_a_re_review_brief_still_raises_for_any_other_member_a_result_lacks(self) -> None:
        for member in ("checks.verdict", "checks.results", "checks.head_of"):
            with self.subTest(member=member), self.assertRaises(engine_core.CoreError):
                next_action(checked_brief(reads=member), INPUTS, pair("checks", "passed", {"head": "h1"}))

    def test_a_mutating_re_review_brief_still_raises_for_the_head_a_result_lacks(self) -> None:
        with self.assertRaises(engine_core.CoreError):
            next_action(checked_brief(mutates=True), INPUTS, pair("checks", "passed", {"verdict": "error"}))


class EventErrorTest(unittest.TestCase):
    def test_an_unknown_event_type_raises(self) -> None:
        cases = (
            [{"type": "step-skipped", "step": "scope"}],
            pair("scope", "ok") + [{"type": "note"}],
            ["entered"],
        )
        for index, events in enumerate(cases):
            with self.subTest(index=index):
                with self.assertRaises(engine_core.CoreError) as caught:
                    next_action(toy(), INPUTS, events)
                if index == 0:
                    self.assertIn("step-skipped", str(caught.exception))

    def test_each_bad_sequence_raises(self) -> None:
        exhausted_draft = pair("scope", "ok") + pair("draft", "exhausted")
        table = (
            ("outcome before entered", toy(), INPUTS, [{"type": "outcome", "step": "scope", "outcome": "ok"}]),
            ("entered for another step", toy(), INPUTS, [{"type": "entered", "step": "draft"}]),
            ("entered twice", toy(), INPUTS, [{"type": "entered", "step": "scope"}] * 2),
            (
                "outcome for another step",
                toy(),
                INPUTS,
                [
                    {"type": "entered", "step": "scope"},
                    {"type": "outcome", "step": "draft", "outcome": "drafted"},
                ],
            ),
            (
                "event after the run stopped",
                toy(),
                INPUTS,
                pair("scope", "failed") + [{"type": "entered", "step": "draft"}],
            ),
            ("reported exhausted", toy(), INPUTS, exhausted_draft),
            ("unmapped outcome", toy(), INPUTS, pair("scope", "maybe")),
            ("result not an object", toy(), INPUTS, pair("scope", "ok", ["x"])),
            (
                "missing result member",
                toy(),
                INPUTS,
                pair("scope", "ok") + pair("draft", "drafted", {"status": "drafted"}),
            ),
            (
                "missing member resolved before a later approval",
                toy(),
                INPUTS,
                pair("scope", "ok") + pair("draft", "drafted", {"status": "drafted"}) + pair("review", "approve", {"verdict": "approve"}),
            ),
            ("missing run input", toy(), {}, []),
            ("a member entered before its group", fan(), INPUTS, D + [{"type": "entered", "step": "lint"}]),
            ("a member entered twice", fan(), INPUTS, D + G + [{"type": "entered", "step": "lint"}] * 2),
            ("continued after done", toy(), INPUTS, DONE_EVENTS + [C("scope", 1)]),
            ("continued to an arrival the walk lacks", toy(), INPUTS, pair("scope", "ok") + [C("review", 1)]),
            ("continued with no visit while a step is pending", toy(), INPUTS, pair("scope", "ok") + [C("draft", None)]),
            ("continued to no step", toy(), INPUTS, pair("scope", "failed") + [C("nope", None)]),
            ("a granted continue that is not true", toy(), INPUTS,
             pair("scope", "failed") + [{**C("draft", None), "granted": "yes"}]),
            ("a granted continue that carries a visit", toy(), INPUTS,
             pair("scope", "ok") + [{**C("scope", 1), "granted": True}]),
            (
                "continued without a step",
                toy(),
                INPUTS,
                pair("scope", "failed") + [{"type": "continued", "visit": None}],
            ),
            (
                "a member outcome before its entered",
                fan(),
                INPUTS,
                D + G + [{"type": "outcome", "step": "lint", "outcome": "ok"}],
            ),
            (
                "an outcome naming the group",
                fan(),
                INPUTS,
                D + G + [{"type": "outcome", "step": "checks", "outcome": "pass"}],
            ),
            ("an event naming a step outside the group", fan(), INPUTS, D + G + [{"type": "entered", "step": "fan"}]),
            ("a member reporting exhausted", fan(), INPUTS, D + G + pair("lint", "exhausted")),
            (
                "each not a list",
                fan(),
                INPUTS,
                draft_with("x") + G + MEMBERS_PASS,
            ),
            (
                "an item that is an object",
                fan(),
                INPUTS,
                draft_with(["approve", {"id": 2}]) + G + MEMBERS_PASS,
            ),
            (
                "an item that is a boolean",
                fan(),
                INPUTS,
                draft_with([True]) + G + MEMBERS_PASS,
            ),
            (
                "a call outcome that disagrees with its ends",
                fan(),
                INPUTS,
                D + G + MEMBERS_PASS + pair("fan", "child-stop", {"items": entries("done", "done", "done")}),
            ),
            (
                "a call result with a wrong entry count",
                fan(),
                INPUTS,
                D + G + MEMBERS_PASS + pair("fan", "done", {"items": []}),
            ),
            ("a member that is a call step", call_member(), INPUTS, D),
        )
        for name, doc, inputs, events in table:
            with self.subTest(name=name):
                before = copy.deepcopy((doc, inputs, events))
                with self.assertRaises(engine_core.CoreError):
                    next_action(doc, inputs, events)
                self.assertEqual((doc, inputs, events), before)


def call_member() -> dict:
    doc = fan()
    step(doc, "lint").update(kind="call", procedure="toy-fan-child")
    del step(doc, "lint")["command"], step(doc, "lint")["in"]
    return doc


PURE_CALLS = {"open", "exec", "eval", "compile", "__import__", "input", "breakpoint"}


def impure(source: str, allowed: set[str]) -> list[str]:
    """Every import outside `allowed` and every call of a builtin that reads or runs code, sorted."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                found.add(".")
            elif node.module.startswith("agent_tools"):
                found.update(f"{node.module}.{alias.name}" for alias in node.names)
            else:
                found.add(node.module)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in PURE_CALLS:
            found.add(f"call:{node.func.id}")
    return sorted(name for name in found if name not in allowed)


def toy_coverage():
    return walk_edges(toy(), INPUTS, step_outcomes(FIXTURE, "toy-core"), reply_schemas(FIXTURE, "toy-core"))


def loop_toy() -> dict:
    """The toy with a loop: a review goes through `gate` back to a second draft, and `gate`, entered a second time, is
    exhausted into `late`. Two prefixes (review approve, or revise, then draft and review again) reach one state before
    the second `gate`; `late` is reachable only after it, and its `error` edge is one no walk takes."""
    doc = toy()
    doc["steps"] = [item for item in doc["steps"] if item["id"] != "tally"]
    step(doc, "review")["max_visits"] = 2
    step(doc, "review")["on"].update({"approve": "gate", "revise": "gate"})
    doc["steps"] += [
        {"id": "gate", "stage": "final review", "kind": "command", "command": "diff-scope", "holds": "run",
         "in": ["run.range"], "max_visits": 1,
         "on": {"ok": "draft", "failed": "needs-owner", "refused": "needs-owner", "exhausted": "late"}},
        {"id": "late", "stage": "final review", "kind": "command", "command": "diff-scope", "holds": "run",
         "in": ["run.range"], "on": {"ok": "done", "failed": "needs-owner", "error": "needs-owner"}},
    ]
    return doc


def exhaustive_walk(doc: dict, outcomes: dict, schemas: dict):
    """The breadth-first search of `walk_edges` before it merged prefixes, for command and agent steps only: every
    prefix is replayed and extended, so its replay count is the exhaustive one."""
    wanted = edges(doc)
    found: dict = {}
    after_bound: dict = {}
    queue: deque = deque([()])
    while queue and len(found) < len(wanted):
        events = queue.popleft()
        replayed = engine_core.replay(doc, INPUTS, list(events))
        action = replayed.action
        if isinstance(action, (RunCommand, StartSession)):
            for outcome in outcomes[action.step]:
                result = result_for(doc, action.step, outcome, schemas)
                queue.append(events + (
                    {"type": "entered", "step": action.step},
                    {"type": "outcome", "step": action.step, "outcome": outcome, "result": result},
                ))
            continue
        fired = any(event.get("outcome") == "out-of-bounds" for event in events)
        for taken in replayed.transitions:
            key = (taken.step, taken.outcome)
            if key not in wanted or key in found:
                continue
            if fired and taken.outcome != "out-of-bounds":
                after_bound.setdefault(key, (taken, events, replayed.transitions, getattr(action, "name", "done")))
            else:
                found[key] = (taken, events, replayed.transitions, getattr(action, "name", "done"))
    credited = {**after_bound, **found}
    return (
        tuple(credited[key] for key in wanted if key in credited),
        tuple(key for key in wanted if key not in credited),
    )


class WalkTest(unittest.TestCase):
    def test_the_walks_take_every_edge_of_the_toy(self) -> None:
        doc = toy()
        coverage = toy_coverage()
        self.assertEqual(coverage.unwalked, ())
        self.assertEqual([(w.edge.step, w.edge.outcome) for w in coverage.walks], list(edges(doc)))
        for walk in coverage.walks:
            self.assertTrue(walk.end == "done" or walk.end in doc["stops"])
            print(describe(walk))
        self.assertEqual(
            [describe(walk) for walk in coverage.walks],
            [
                "scope:ok -> draft | scope=ok draft=no-reply => step-failed",
                "scope:failed -> needs-owner | scope=failed => needs-owner",
                "scope:refused -> needs-owner | scope=refused => needs-owner",
                "draft:drafted -> review | scope=ok draft=drafted review=approve => done",
                "draft:stuck -> draft | scope=ok draft=stuck draft=stuck => needs-owner",
                "draft:no-reply -> step-failed | scope=ok draft=no-reply => step-failed",
                "draft:exhausted -> needs-owner | scope=ok draft=stuck draft=stuck => needs-owner",
                "draft:out-of-bounds -> step-failed | scope=ok draft=out-of-bounds => step-failed",
                "review:approve -> tally | scope=ok draft=drafted review=approve => done",
                "review:revise -> tally | scope=ok draft=drafted review=revise => needs-owner",
                "review:no-reply -> step-failed | scope=ok draft=drafted review=no-reply => step-failed",
                "review:out-of-bounds -> step-failed | scope=ok draft=drafted review=out-of-bounds => step-failed",
                "tally:accept -> done | scope=ok draft=drafted review=approve => done",
                "tally:revise -> needs-owner | scope=ok draft=drafted review=revise => needs-owner",
            ],
        )

    def test_the_walks_take_every_edge_of_the_fan_toy(self) -> None:
        doc = fan()
        self.assertEqual(fan_refusals(doc), ())
        coverage = walk_edges(doc, INPUTS, step_outcomes(FAN, "toy-fan"), reply_schemas(FAN, "toy-fan"))
        self.assertEqual(coverage.unwalked, ())
        self.assertEqual([(w.edge.step, w.edge.outcome) for w in coverage.walks], list(edges(doc)))
        wanted = edges(doc)
        for edge in (
            ("checks", "pass"),
            ("checks", "blocked"),
            ("checks", "exhausted"),
            ("fan", "done"),
            ("fan", "child-stop"),
            ("once", "done"),
            ("once", "child-stop"),
        ):
            self.assertIn(edge, wanted)
        self.assertEqual([edge for edge in wanted if edge[0] in ("lint", "claim")], [])
        for walk in coverage.walks:
            self.assertTrue(walk.end == "done" or walk.end in doc["stops"])
        stop = next(w for w in coverage.walks if (w.edge.step, w.edge.outcome) == ("fan", "child-stop"))
        reported = {e["step"]: e["result"] for e in stop.events if e["type"] == "outcome"}
        self.assertTrue(reported["draft"]["items"])
        ends = [entry["end"] for entry in reported["fan"]["items"]]
        self.assertEqual(len(ends), len(reported["draft"]["items"]))
        self.assertEqual(call_outcome(ends), "child-stop")

    def test_the_walks_report_schema_valid_replies(self) -> None:
        expected = {
            "draft": {"status": "drafted", "summary": "draft.summary", "items": []},
            "review": {"verdict": "approve", "notes": "x"},
        }
        schemas = reply_schemas(FIXTURE, "toy-core")
        seen: set[str] = set()
        for walk in toy_coverage().walks:
            for event in walk.events:
                if event["type"] == "outcome" and event["step"] in schemas:
                    result = event["result"]
                    if event["outcome"] == "no-reply":
                        self.assertEqual(result, {})
                        continue
                    if event["outcome"] == "out-of-bounds":
                        self.assertEqual(result, {"bound": "wall-time"})
                        continue
                    self.assertEqual(reply_errors(schemas[event["step"]], result), [])
                    self.assertEqual(sorted(result), sorted(expected[event["step"]]))
                    self.assertEqual(result[next(iter(expected[event["step"]]))], event["outcome"])
                    seen.add(event["step"])
        self.assertEqual(seen, set(expected))

    def test_a_reply_the_schema_rejects_is_refused(self) -> None:
        schema = reply_schemas(FIXTURE, "toy-core")["draft"]
        self.assertNotEqual(reply_errors(schema, {"status": "drafted", "summary": "s"}), [])
        self.assertNotEqual(reply_errors(schema, {"status": "other", "summary": "s", "items": []}), [])
        self.assertNotEqual(reply_errors(schema, {"status": "drafted", "summary": 1, "items": []}), [])
        self.assertEqual(reply_errors(schema, {"status": "drafted", "summary": "s", "items": ["a"]}), [])

    def test_the_shipped_toy_with_a_group_has_step_outcomes(self) -> None:
        self.assertEqual(
            step_outcomes(SHIPPED_TOY.parent, "toy"),
            {
                "scope": ("ok", "failed", "refused"),
                "draft": ("drafted", "stuck", "no-reply", "out-of-bounds"),
                "review-a": ("approve", "revise", "no-reply"),
                "review-b": ("approve", "revise", "no-reply"),
                "children": ("done", "child-stop", "claim-lost"),
            },
        )

    def test_an_edge_reachable_only_through_a_bound_is_credited_to_that_walk(self) -> None:
        doc = toy()
        step(doc, "draft")["on"]["out-of-bounds"] = "recover"
        doc["steps"].append(
            {"id": "recover", "stage": "building", "kind": "command", "command": "diff-scope",
             "in": ["run.range"], "on": {"ok": "done", "failed": "needs-owner"}}
        )
        outcomes = {**step_outcomes(FIXTURE, "toy-core"), "recover": ("ok", "failed")}
        coverage = walk_edges(doc, INPUTS, outcomes, reply_schemas(FIXTURE, "toy-core"))
        self.assertEqual(coverage.unwalked, ())
        self.assertEqual(
            [describe(walk) for walk in coverage.walks if walk.edge.step == "recover"],
            [
                "recover:ok -> done | scope=ok draft=out-of-bounds recover=ok => done",
                "recover:failed -> needs-owner | scope=ok draft=out-of-bounds recover=failed => needs-owner",
            ],
        )

    def test_an_edge_no_walk_takes_is_reported(self) -> None:
        doc = toy()
        step(doc, "scope")["on"]["error"] = "needs-owner"
        coverage = walk_edges(doc, INPUTS, step_outcomes(FIXTURE, "toy-core"), reply_schemas(FIXTURE, "toy-core"))
        self.assertEqual(coverage.unwalked, (("scope", "error"),))


    def counted(self, walk, *args):
        with mock.patch.object(engine_core, "replay", wraps=engine_core.replay) as spy:
            result = walk(*args)
        return result, spy.call_count

    def test_prefixes_that_reach_one_state_are_expanded_once_and_the_coverage_equals_the_exhaustive_walk(self) -> None:
        schemas = reply_schemas(FIXTURE, "toy-core")
        base = {**step_outcomes(FIXTURE, "toy-core"), "gate": ("ok", "failed", "refused"), "late": ("ok", "failed")}
        for label, outcomes, unwalked in (
            ("an edge no walk takes", base, (("late", "error"),)),
            ("that edge made walkable, only after the loop", {**base, "late": ("ok", "failed", "error")}, ()),
        ):
            with self.subTest(label):
                doc = loop_toy()
                (reference, missing), exhaustive_count = self.counted(exhaustive_walk, doc, outcomes, schemas)
                coverage, merged_count = self.counted(lambda: walk_edges(doc, INPUTS, outcomes, schemas))
                self.assertEqual(missing, unwalked)
                self.assertEqual(coverage.unwalked, unwalked)
                self.assertEqual(
                    [(w.edge, w.events, w.transitions, w.end) for w in coverage.walks],
                    [(edge, events, transitions, end) for edge, events, transitions, end in reference],
                )
                self.assertLess(merged_count, exhaustive_count)
        late = next(w for w in coverage.walks if (w.edge.step, w.edge.outcome) == ("late", "error"))
        self.assertEqual(late.end, "needs-owner")
        self.assertEqual(sum(1 for event in late.events if event["step"] == "review" and event["type"] == "entered"), 2)


class PurityTest(unittest.TestCase):
    def test_the_core_returns_the_same_action_for_the_same_inputs(self) -> None:
        doc = toy()
        for walk in toy_coverage().walks:
            for k in range(len(walk.events) + 1):
                with self.subTest(edge=describe(walk), k=k):
                    events = list(walk.events[:k])
                    snapshot = copy.deepcopy((doc, INPUTS, events))
                    first = next_action(*copy.deepcopy((doc, INPUTS, events)))
                    second = next_action(*copy.deepcopy((doc, INPUTS, events)))
                    third = next_action(doc, INPUTS, events)
                    self.assertEqual(first, second)
                    self.assertEqual(first, third)
                    self.assertEqual((doc, INPUTS, events), snapshot)

    def test_the_core_imports_only_pure_modules(self) -> None:
        delivery = REPO_ROOT / "python/agent_tools/delivery"
        core = (delivery / "engine_core.py").read_text(encoding="utf-8")
        graders = (delivery / "engine_graders.py").read_text(encoding="utf-8")
        common = {"__future__", "dataclasses", "typing", "collections.abc"}
        actions = (delivery / "engine_actions.py").read_text(encoding="utf-8")
        self.assertEqual(impure(actions, common), [])
        action_names = ("Action", "Done", "Graded", "Replay", "RunCall", "RunCommand", "RunGroup", "StartSession", "Stop", "Transition")
        core_imports = {"agent_tools.delivery.engine_graders"} | {f"agent_tools.delivery.engine_actions.{name}" for name in action_names}
        self.assertEqual(impure(core, common | core_imports), [])
        lane_rule = (delivery / "lane_rule.py").read_text(encoding="utf-8")
        grading = {"agent_tools.delivery.lane_rule", "agent_tools.claims.issue_body"}
        self.assertEqual(impure(graders, common | grading), [])
        self.assertEqual(impure(lane_rule, common | {"re"}), [])
        criteria = (delivery.parent / "claims/issue_body.py").read_text(encoding="utf-8")
        parser_allowed = {"__future__", "dataclasses", "re"}
        self.assertEqual(impure(criteria, parser_allowed), [])
        self.assertNotEqual(impure(criteria + "\nimport typing\n", parser_allowed), [])

    def test_the_purity_check_refuses_an_impure_source(self) -> None:
        allowed = {"__future__", "dataclasses", "typing"}
        sources = (
            "import time",
            "from datetime import datetime",
            "from pathlib import Path",
            "import subprocess",
            "import os.path",
            "import random",
            "from . import engine_graders",
            "from agent_tools.delivery import procedure_check",
            "open('f')",
            "__import__('os')",
        )
        for source in sources:
            with self.subTest(source=source):
                self.assertNotEqual(impure(source, allowed), [])
        self.assertEqual(impure("from dataclasses import dataclass", {"dataclasses"}), [])


if __name__ == "__main__":
    unittest.main()
