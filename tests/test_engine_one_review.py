"""Contract tests for the one-review trial (#2485): the arm of a run, recorded once when the root run is created."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.delivery import (engine, engine_core, engine_graders, engine_housekeeping, engine_ledger, engine_shell,
                                  engine_trials, fail_proof, issue_setup, trial_report)
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import ARM_OFF, CLOSE_OUT_INPUTS, DirectWalk, Replayed, reported
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_world import DEFAULT_BODY
from tests.test_engine_check import SHIPPED_INPUTS, load
from tests.test_engine_outline_route_steps import CRITERIA, INPUTS, START

TIER = "fast"  # ledgers are written to a temporary directory; no repository is built and no child runs

# This module judges the steps issue 2485 added: the route's two steps in each parent and every step of `direct-one`.
# The steps `direct-one` shares with `direct` are judged by `direct`'s coverage and the invariant case below.
ROUTE = ("review-arm", "direct-one-lane")
STEPS = StepCoverage(PROCEDURES, ("deliver", "default", "direct-one"), only=(
    *ROUTE, *(f"direct-one.{step['id']}" for step in json.loads((PROCEDURES / "direct-one.json").read_text("utf-8"))["steps"])))


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Case)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Case)


class Case(unittest.TestCase):
    def run(self, result=None):
        STEPS.select(self.id())  # the runner runs only the tests it selected: select on this module's coverage
        return super().run(result)

NOW = datetime(2026, 12, 10, 10, tzinfo=timezone.utc)
PROJECT = "example/engine"
# sha256("example/engine#1") is even and sha256("example/engine#2") is odd (read with `shasum -a 256`, not the code).
TRIAL_ISSUE, CONTROL_ISSUE = 1, 2
OFF = {name: False for name in engine_trials.SWITCHES}
ON = {**OFF, "one-review": True}


def create(root: Path, issue: int, **given):
    return engine_ledger.create_run(
        project=PROJECT, issue=issue, procedure="direct", procedures_dir=engine.PROCEDURES_DIR,
        platform_revision="rev", host="host", inputs={}, now=NOW, root=root, **given)


def line_of(run: Path) -> dict:
    engine_ledger.append_event(run, {"event": "run_done", "at": "2026-12-10T11:00:00Z"})
    state = engine_ledger.fold(engine_ledger.read_run(run), engine_ledger.replay(run / "events.jsonl"),
                               lambda pid, started: False)
    return engine_housekeeping.history_line(state, NOW)


class ArmTest(Case):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "runs"

    def test_each_issue_lands_in_one_arm_by_its_hash_every_time_and_its_runs_record_it(self):
        self.assertEqual(engine_trials.CONTROLLED, ("one-review",))
        self.assertIn("one-review", engine_trials.SWITCHES)
        for issue, arm in ((TRIAL_ISSUE, "trial"), (CONTROL_ISSUE, "control")):
            for _ in range(2):
                self.assertEqual(engine_trials.key(PROJECT, issue), f"{PROJECT}#{issue}")
                self.assertEqual(engine_trials.arm(PROJECT, issue), arm)

        for issue, arm in ((TRIAL_ISSUE, "trial"), (CONTROL_ISSUE, "control")):
            key = f"{PROJECT}#{issue}"
            record = engine_trials.record(ON, PROJECT, issue)
            self.assertEqual(record, {"arm": arm, "arm_key": key})
            root = create(self.root, issue, trials=ON, **record)
            self.assertEqual(engine_ledger.replay(root / "events.jsonl")[0],
                             {"event": "run_started", "at": "2026-12-10T10:00:00Z", "trials": ON,
                              "arm": arm, "arm_key": key})
            # the child copies the root's record, whatever the host has set now
            child = create(self.root, issue, **engine_shell._trials_of(root))
            self.assertEqual(engine_ledger.replay(child / "events.jsonl")[0]["arm"], arm)
            self.assertEqual(engine_ledger.replay(child / "events.jsonl")[0]["arm_key"], key)
            for run in (root, child):
                line = line_of(run)
                self.assertEqual((line["arm"], line["arm_key"]), (arm, key))

    def test_with_the_switch_off_no_arm_is_recorded(self):
        self.assertEqual(engine_trials.record(OFF, PROJECT, TRIAL_ISSUE), {})
        root = create(self.root, TRIAL_ISSUE, trials=OFF, **engine_trials.record(OFF, PROJECT, TRIAL_ISSUE))

        self.assertEqual(engine_ledger.replay(root / "events.jsonl"),
                         [{"event": "run_started", "at": "2026-12-10T10:00:00Z", "trials": OFF}])
        line = line_of(root)
        self.assertNotIn("arm", line)
        self.assertNotIn("arm_key", line)
        self.assertEqual(engine_shell._trials_of(root), {"trials": OFF})

    def test_a_run_made_before_the_record_has_no_arm_and_a_malformed_arm_is_refused(self):
        old = create(self.root, TRIAL_ISSUE)

        self.assertEqual(engine_shell._trials_of(old), {"trials": OFF})
        for bad in ({"arm": "both", "arm_key": "a#1"}, {"arm": "trial", "arm_key": ""}):
            with self.assertRaises(engine_ledger.LedgerError):
                engine_ledger.validate_event({"event": "run_started", "at": "2026-12-10T10:00:00Z",
                                              "trials": ON, **bad})


TESTS = [  # the proof's rows, as `fail-proof prove` prints them
    {"name": "tests/test_a.py::ATest::test_fails_without", "passes_with_change": True, "fails_without_change": True, "seconds": 0.1},
    {"name": "tests/test_a.py::ATest::test_passes_without", "passes_with_change": True, "fails_without_change": False, "seconds": 0.1},
]


def acceptance(first: str, second: str) -> list[dict]:
    return [{"id": "AC1", "text": "one", "kind": "code", "result": first},
            {"id": "AC2", "text": "two", "kind": "code", "result": second},
            {"id": "AC3", "text": "three", "kind": "evidence", "result": "posted later"}]


def grade(criteria: list, tests: list, *extra: str) -> tuple[int, dict]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = fail_proof.main(["grade", "--acceptance", json.dumps(criteria), "--tests", json.dumps(tests), *extra])
    return code, json.loads(out.getvalue())


def tally(criteria: list, graded: dict) -> str:
    return engine_graders.GRADERS["direct-lite-tally"].grade({
        "lite-review.verdict": graded["verdict"], "lite-review.findings": graded["findings"],
        "lite-review.escalate": graded["escalate"], "lite-review.acceptance": graded["acceptance"],
        "lite-independent.verdict": "pass", "lite-independent.findings": [], "implement.acceptance": criteria})


class GradeTest(Case):
    def test_a_round_with_one_code_criterion_the_proof_leaves_ungraded_does_not_pass(self):
        criteria = acceptance("ATest.test_fails_without fails without the change", "test_passes_without passes")
        code, graded = grade(criteria, TESTS)

        self.assertEqual(code, 0)
        self.assertEqual((graded["verdict"], graded["findings"], graded["escalate"]), ("pass", [], False))
        self.assertEqual([(g["id"], g["met"]) for g in graded["acceptance"]], [("AC1", True), ("AC2", False)])
        self.assertIn("fails without the change", graded["acceptance"][0]["evidence"])
        self.assertIn("passes without the change", graded["acceptance"][1]["evidence"])
        self.assertEqual(tally(criteria, graded), "findings")

        both = acceptance("tests/test_a.py::ATest::test_fails_without", "test_fails_without")
        _, graded = grade(both, TESTS)
        self.assertEqual([g["met"] for g in graded["acceptance"]], [True, True])
        self.assertEqual(tally(both, graded), "clean")

    def test_a_result_naming_a_test_in_pytest_form_or_the_form_prove_writes_is_matched_and_one_of_another_file_is_not(self):
        rows = [{"name": "tests/test_a.py::GradeTest.test_x", "passes_with_change": True, "fails_without_change": True, "seconds": 0.1},
                {"name": "tests/test_b.py::GradeTest.test_y", "passes_with_change": True, "fails_without_change": False, "seconds": 0.1}]
        for result in ("tests/test_a.py::GradeTest::test_x passed", "tests/test_a.py::GradeTest.test_x passed",
                       "GradeTest::test_x passed", "GradeTest.test_x passed", "test_x passed"):
            with self.subTest(result):
                _, graded = grade(acceptance(result, result), rows)
                self.assertEqual([g["met"] for g in graded["acceptance"]], [True, True])
        for result in ("tests/test_b.py::GradeTest::test_x passed", "tests/test_b.py::GradeTest.test_x passed",
                       "tests/test_b.py::test_x passed"):
            with self.subTest(result):
                _, graded = grade(acceptance(result, result), rows)
                self.assertEqual([g["met"] for g in graded["acceptance"]], [False, False])

    def test_a_criterion_naming_no_row_or_only_part_of_a_name_or_under_an_unmeasured_proof_is_unmet(self):
        for result in ("no test named", "test_fails_without_more", "the fails_without test", ""):
            with self.subTest(result):
                _, graded = grade(acceptance(result, result), TESTS)
                self.assertEqual([g["met"] for g in graded["acceptance"]], [False, False])
                self.assertTrue(all(g["evidence"].strip() for g in graded["acceptance"]))
        named = acceptance("test_fails_without", "test_fails_without")
        code, graded = grade(named, [], "--measured", "false", "--reason", "no tests declaration")
        self.assertEqual((code, [g["met"] for g in graded["acceptance"]]), (0, [False, False]))
        self.assertIn("no tests declaration", graded["acceptance"][0]["evidence"])
        self.assertEqual(tally(named, graded), "findings")

    def test_a_malformed_acceptance_or_tests_is_an_error(self):
        for criteria, tests in (({"id": "AC1"}, TESTS), ([{"id": "AC1", "kind": "code"}], TESTS), (acceptance("a", "b"), {"name": "x"})):
            code, graded = grade(criteria, tests)
            self.assertEqual((code, graded["verdict"]), (1, "error"))
            self.assertTrue(graded["reason"])


def snapshot(code: str = "available", tests: object = None) -> dict:
    """The part of a resolved contract `review-arm` reads: the review.code capability and the declared workflow.tests."""
    declared = {"paths": ["tests/"], "run": "tests"} if tests is None else tests
    workflow = {"tests": declared} if declared else {}
    return {"capabilities": {"review.code": {"state": code}}, "bindings": {"workflow": workflow}}


class ReviewArmTest(Case):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "runs"

    def answer(self, run: Path, contract: dict) -> tuple[int, dict]:
        out = io.StringIO()
        with mock.patch.object(issue_setup, "_resolve", return_value=contract), contextlib.redirect_stdout(out):
            code = issue_setup.main(["review-arm", "--root-dir", str(run), "--repo-root", "/stand-in"])
        return code, json.loads(out.getvalue())

    def run_of(self, issue: int, trials: dict | None) -> Path:
        record = {} if trials is None else engine_trials.record(trials, PROJECT, issue)
        return create(self.root, issue, **({} if trials is None else {"trials": trials}), **record)

    def test_review_arm_answers_one_or_both_by_the_arm_only_for_an_eligible_run_and_outside_in_either_arm_otherwise(self):
        for issue, arm, verdict in ((TRIAL_ISSUE, "trial", "one"), (CONTROL_ISSUE, "control", "both")):
            run = self.run_of(issue, ON)
            code, answer = self.answer(run, snapshot())
            self.assertEqual((code, answer["verdict"], answer["arm"]), (0, verdict, arm))
            self.assertTrue(answer["reason"])
            for label, contract in (("unsupported", snapshot("unsupported")), ("blocked", snapshot("blocked")),
                                    ("no tests", snapshot(tests=False))):
                with self.subTest(f"{arm} {label}"):
                    code, answer = self.answer(run, contract)
                    self.assertEqual((code, answer["verdict"], answer["arm"]), (0, "outside", arm))
                    self.assertTrue(answer["reason"])

    def test_a_switch_off_run_or_one_made_before_the_record_answers_off(self):
        for label, trials in (("switch off", OFF), ("before the record", None)):
            with self.subTest(label):
                code, answer = self.answer(self.run_of(TRIAL_ISSUE, trials), snapshot())
                self.assertEqual((code, answer["verdict"], answer["arm"]), (0, "off", None))
                self.assertTrue(answer["reason"])

    def test_a_run_record_it_cannot_read_answers_error_with_the_reason(self):
        code, answer = self.answer(self.root / "missing", snapshot())
        self.assertEqual((code, answer["verdict"], answer["arm"]), (1, "error", None))
        self.assertTrue(answer["reason"])


def walked(case: unittest.TestCase, procedure: str, inputs: dict, events: list[dict]) -> engine_core.Replay:
    """`procedure` replayed over `events`, the steps the replay reached recorded on this module's coverage."""
    replay = engine_core.replay(load(PROCEDURES, procedure), inputs, events)
    reached = {taken.step for taken in replay.transitions} | {event["step"] for event in events if event["type"] == "outcome"}
    case.addCleanup(lambda: STEPS.record({(procedure, step) for step in reached}))
    return replay


def answered(verdict: str) -> list[dict]:
    """The `review-arm` step answering `verdict`."""
    return reported("review-arm", verdict, {**ARM_OFF, "verdict": verdict, "arm": "trial" if verdict == "one" else None})


def to_the_arm(procedure: str) -> list[dict]:
    """The events of `procedure` up to the `review-arm` step, the sync of a run that is not stacked before it."""
    if procedure == "deliver":
        return Replayed.events_to_direct_lane(arm=None)
    walked = [("criteria", "clear", CRITERIA), ("start", "done", START),
              ("issue", "read", {"body": DEFAULT_BODY, "marked": False, "lane_paths": {"secrets": ["secrets/"]}}),
              ("stack-sync-route", "free", {"verdict": "free"})]
    return [event for step in walked for event in reported(*step)]


def inputs_of(procedure: str) -> dict:
    return {**CLOSE_OUT_INPUTS, **INPUTS} if procedure == "default" else CLOSE_OUT_INPUTS


class RouteTest(Case):
    def parent(self, procedure: str, *events: list[dict]) -> engine_core.Replay:
        return walked(self, procedure, inputs_of(procedure), [event for part in events for event in part])

    def direct(self, procedure: str, *events: list[dict]) -> engine_core.Replay:
        return walked(self, procedure, {**SHIPPED_INPUTS, "rounds": [], "answers": []},
                      [event for part in events for event in part])

    def test_the_trial_arm_runs_the_independent_review_and_starts_no_light_review_session_and_the_control_arm_runs_both(self):
        for name in ("deliver", "default"):
            at_arm = self.parent(name, to_the_arm(name))
            with self.subTest(parent=name, at="review-arm"):
                self.assertEqual((type(at_arm.action), at_arm.action.step, at_arm.action.command, at_arm.action.subcommand),
                                 (engine_core.RunCommand, "review-arm", "issue-setup", "review-arm"))
                self.assertEqual(dict(at_arm.action.args), {"run.root_dir": "/runs/r", "run.repo_root": "/r"})
            chosen = self.parent(name, to_the_arm(name), answered("one"))
            with self.subTest(parent=name, verdict="one"):
                self.assertEqual((type(chosen.action), chosen.action.step, chosen.action.procedure),
                                 (engine_core.RunCall, "direct-one-lane", "direct-one"))
                landed = self.parent(name, to_the_arm(name), answered("one"),
                                     reported("direct-one-lane", "done", Replayed.ended("done")))
                self.assertEqual((landed.action.step, ("direct-one-lane", "done") in
                                  [(t.step, t.outcome) for t in landed.transitions]), ("stack-sync-verify", True))
            for verdict in ("both", "outside", "off", "error", "refused"):
                other = self.parent(name, to_the_arm(name), answered(verdict))
                with self.subTest(parent=name, verdict=verdict):
                    self.assertEqual((type(other.action), other.action.step, other.action.procedure),
                                     (engine_core.RunCall, "direct-lane", "direct"))

        built = DirectWalk.built()
        one = self.direct("direct-one", built, DirectWalk.published("lite"))
        both = self.direct("direct", built, DirectWalk.published("lite"))
        self.assertIsInstance(one.action, engine_core.RunGroup)
        self.assertEqual([(type(m), m.step) for m in one.action.members],
                         [(engine_core.RunCommand, "lite-review"), (engine_core.RunCommand, "lite-independent"),
                          (engine_core.RunCommand, "lite-checks")])
        self.assertEqual(DirectWalk.sessions(one), [])
        self.assertEqual((one.action.members[0].command, one.action.members[0].subcommand), ("fail-proof", "grade"))
        self.assertEqual(DirectWalk.sessions(both), ["lite-review"])
        self.assertEqual([m.step for m in both.action.members], ["lite-review", "lite-independent", "lite-checks"])

    def test_a_trial_arm_run_continued_from_a_direct_stop_goes_through_review_arm_and_calls_direct_one_again(self):
        stop = Replayed.ended("direct-review")
        stopped = self.parent("deliver", to_the_arm("deliver"), answered("one"), reported("direct-one-lane", "direct-review", stop))
        self.assertEqual(stopped.action, engine_core.Stop("direct-review", "owner-decision", "review-arm"))
        again = self.parent("deliver", to_the_arm("deliver"), answered("one"), reported("direct-one-lane", "direct-review", stop),
                            [{"type": "reentered", "step": stopped.action.reenter}], answered("one"))
        self.assertEqual((type(again.action), again.action.step, again.action.procedure),
                         (engine_core.RunCall, "direct-one-lane", "direct-one"))
        back = self.parent("deliver", to_the_arm("deliver"), answered("off"), reported("direct-lane", "direct-review", stop))
        self.assertEqual(back.action, engine_core.Stop("direct-review", "owner-decision", "review-arm"))

    def test_the_stack_sync_and_the_restack_reach_the_direct_lane_through_review_arm(self):
        for outcome in ("free", "current", "merged"):
            synced = self.parent("deliver", Replayed.events_to_direct_lane(synced=False, arm=None),
                                 reported("stack-sync-build", outcome, {"verdict": outcome}))
            self.assertEqual(synced.action.step, "review-arm")
        resynced = self.parent("deliver", Replayed.events_to_direct_lane(synced=False, arm=None),
                               reported("stack-sync-build", "conflict", {"verdict": "conflict"}),
                               reported("resync-build", "done", Replayed.ended("done")))
        self.assertEqual(resynced.action.step, "review-arm")

    def test_direct_one_equals_direct_except_for_its_lite_review_step(self):
        one, plain = load(PROCEDURES, "direct-one"), load(PROCEDURES, "direct")
        self.assertEqual({k: v for k, v in one.items() if k != "steps"}, {k: v for k, v in plain.items() if k != "steps"})
        self.assertEqual([s["id"] for s in one["steps"]], [s["id"] for s in plain["steps"]])
        different = [a["id"] for a, b in zip(one["steps"], plain["steps"]) if a != b]
        self.assertEqual(different, ["lite-group", "lite-review"])
        review = next(s for s in one["steps"] if s["id"] == "lite-review")
        self.assertEqual((review["kind"], review["command"], review["subcommand"], review["in"]),
                         ("command", "fail-proof", "grade", ["implement.acceptance", "prove.tests"]))
        # the grade answers `pass` or `error`, so `engine check` refuses a group that passes it on `findings` too
        group, plain_group = (next(s for s in doc["steps"] if s["id"] == "lite-group") for doc in (one, plain))
        self.assertEqual(group["members"][0], {"step": "lite-review", "pass": ["pass"]})
        self.assertEqual({k: v for k, v in group.items() if k != "members"}, {k: v for k, v in plain_group.items() if k != "members"})
        self.assertEqual(group["members"][1:], plain_group["members"][1:])
        # every other step is `direct`'s own, which `direct`'s coverage judges
        self.addCleanup(lambda: STEPS.record({("direct-one", step["id"]) for step in one["steps"]}))


def hstep(name: str, role: str | None = None, spend: float | None = None, turns: int | None = None, outcome: str = "ok") -> dict:
    return {"step": name, "visit": 1, "outcome": outcome, "wall_seconds": 60.0, "waits": [], "tokens": None,
            "spend_usd": spend, "account": None if role is None else "console", "role": role, "turns": turns,
            "startup_seconds": None, "procedure": "direct", "bounds": None}


def hline(run: str, issue: int, ended: str, steps: list[dict], arm: str | None = "trial", on: bool = True) -> dict:
    found = {"format": 1, "run": run, "project": PROJECT, "issue": issue, "end": "done", "need": None, "ended": ended,
             "steps": steps, "trials": {"one-builder": False, "one-review": on}}
    if arm is not None:
        found.update(arm=arm, arm_key=f"{PROJECT}#{issue}")
    return found


def routed(issue: int, arm: str, outcomes: tuple, ended: str, work: list[dict], light: bool = True) -> list[dict]:
    """An issue's two lines: the parent's, with a `review-arm` step per visit, and the child's, ahead of it by half an hour."""
    parent = [hstep("review-arm", outcome=outcome) for outcome in outcomes]
    child = [*work, hstep("lite-independent" if light else "full-independent")]
    return [hline(f"{issue}-child", issue, ended.replace("T1", "T0"), child, arm), hline(f"{issue}-root", issue, ended, parent, arm)]


# Each value below is worked out by hand from these numbers (merges 2026-12-09, faults from the faults file).
REPORT_HISTORY = [
    # trial arm, eligible: issue 1 spend 4+2+1=7 turns 10+5+3=18, one session cut, fix spend 2; issue 3 spend 6 turns 20
    *routed(1, "trial", ("one",), "2026-12-09T10:00:00Z", [
        hstep("implement", "implementer", 4.0, 10), hstep("lite-fix", "implementer", 2.0, 5),
        hstep("build", "implementer", 1.0, 3, "out-of-bounds")]),
    *routed(3, "trial", ("one", "one"), "2026-12-09T12:00:00Z", [hstep("implement", "implementer", 6.0, 20)]),
    # control arm, eligible: issue 2 spend 8+1+3=12 turns 16+4+6=26 fix spend 3; issue 4 spend 2 turns 4
    *routed(2, "control", ("both",), "2026-12-09T11:00:00Z", [
        hstep("implement", "implementer", 8.0, 16), hstep("lite-review", "reviewer-lite", 1.0, 4),
        hstep("lite-fix", "implementer", 3.0, 6)]),
    *routed(4, "control", ("both",), "2026-12-09T13:00:00Z", [hstep("implement", "implementer", 2.0, 4)]),
    # left out of their arm: outside (both arms), mixed outcomes (both arms), a full-route issue
    *routed(5, "trial", ("outside",), "2026-12-09T14:00:00Z", [hstep("implement", "implementer", 50.0, 90)]),
    *routed(6, "control", ("outside",), "2026-12-09T14:00:00Z", [hstep("implement", "implementer", 50.0, 90)]),
    *routed(7, "trial", ("one", "off"), "2026-12-09T14:00:00Z", [hstep("implement", "implementer", 50.0, 90)]),
    *routed(10, "control", ("both", "off"), "2026-12-09T14:00:00Z", [hstep("implement", "implementer", 50.0, 90)]),
    *routed(8, "trial", ("one",), "2026-12-09T14:00:00Z", [hstep("implement", "implementer", 50.0, 90)], light=False),
    # a line without an arm (the switch was on, no arm recorded) is in neither arm and no `left_out`
    hline("9-root", 9, "2026-12-09T14:00:00Z", [hstep("review-arm", outcome="one"), hstep("lite-independent")], arm=None),
    # the baseline window: before the switch, no arm
    hline("201-root", 201, "2026-12-02T09:00:00Z", [hstep("implement", "implementer", 5.0, 12)], arm=None, on=False),
]
REPORT_FAULTS = [
    {"issue": 1, "kind": "revert", "at": "2026-12-11T10:00:00Z"},     # 2 days after the merge: counts for the trial arm
    {"issue": 3, "kind": "follow-up", "at": "2026-12-18T12:00:00Z"},  # 9 days after: counts for none
    {"issue": 2, "kind": "follow-up", "at": "2026-12-10T11:00:00Z"},  # 1 day after: counts for the control arm
    {"issue": 5, "kind": "revert", "at": "2026-12-10T14:00:00Z"},     # an issue left out: counts for none
    {"issue": 201, "kind": "revert", "at": "2026-12-04T09:00:00Z"},   # the date arm's
]


class ReportTest(Case):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.history = self.dir / "history.jsonl"
        self.history.write_text("".join(json.dumps(each) + "\n" for each in REPORT_HISTORY), encoding="utf-8")
        self.faults = self.dir / "faults.jsonl"
        self.faults.write_text("".join(json.dumps(each) + "\n" for each in REPORT_FAULTS), encoding="utf-8")

    def main(self, *arms: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = trial_report.main(["--history", str(self.history), "--faults", str(self.faults), "--project", PROJECT,
                                      *(f"--arm={arm}" for arm in arms)])
        return code, out.getvalue(), err.getvalue()

    def test_the_report_groups_a_stand_in_history_by_its_recorded_arm_over_eligible_light_route_issues(self):
        code, out, _ = self.main("trial=trial:one-review", "control=control:one-review", "base=2026-12-01..2026-12-08")

        self.assertEqual(code, 0)
        trial, control, base = json.loads(out)["arms"]
        self.assertEqual(trial, {"arm": "trial", "issues": 2, "spend_usd": {"median": 6.5, "mean": 6.5},
                                 "turns": {"median": 19, "mean": 19}, "cut_sessions": 1, "fix_round_spend_usd": 1.0,
                                 "after_merge_faults": 1, "loosened_checks": None, "left_out": 3})
        self.assertEqual(control, {"arm": "control", "issues": 2, "spend_usd": {"median": 7.0, "mean": 7.0},
                                   "turns": {"median": 15, "mean": 15}, "cut_sessions": 0, "fix_round_spend_usd": 1.5,
                                   "after_merge_faults": 1, "loosened_checks": None, "left_out": 2})
        # the date arm is the separate comparison, as it was: no `left_out`, no eligibility
        self.assertEqual(base, {"arm": "base", "issues": 1, "spend_usd": {"median": 5.0, "mean": 5.0},
                                "turns": {"median": 12, "mean": 12}, "cut_sessions": 0, "fix_round_spend_usd": 0.0,
                                "after_merge_faults": 1, "loosened_checks": None})

    def test_an_on_arm_over_a_controlled_switch_keeps_its_issues_and_gives_no_left_out(self):
        _, out, _ = self.main("on=on:one-review")

        arm = json.loads(out)["arms"][0]
        self.assertEqual((arm["issues"], "left_out" in arm), (10, False))

    def test_merges_gives_each_done_issue_its_latest_line_instant(self):
        merged = trial_report.merges(trial_report.read_history(self.history))

        self.assertEqual(merged[1], datetime(2026, 12, 9, 10, tzinfo=timezone.utc))
        self.assertEqual(merged[201], datetime(2026, 12, 2, 9, tzinfo=timezone.utc))
        self.assertEqual(set(merged), {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 201})

    def test_a_malformed_arm_or_one_naming_a_switch_outside_controlled_exits_2(self):
        for spec in ("x=trial:one-builder", "x=control:no-such-switch", "x=trial", "x=trial:", "x=both:one-review", "trial:one-review"):
            with self.subTest(spec):
                code, out, err = self.main(spec)
                self.assertEqual((code, out), (2, ""))
                self.assertEqual(len(err.splitlines()), 1)
                self.assertIn("--arm", err)


if __name__ == "__main__":
    unittest.main()
