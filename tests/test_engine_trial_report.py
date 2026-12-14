"""Contract tests for `trial-report` (#2525): the arms of a trial compared over the engine's run history.

The fixture history holds the runs of three arms of one comparison: the switch-on arm (101 to 103), the switch-off arm
(201 to 203, one of them a line written before the switch record existed) and the window 1 to 8 December. Every
expected value below is worked out by hand from the fixture's numbers.
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_ledger, trial_report

TIER = "fast"

SWITCH = "plan-review"
ON = {SWITCH: True}
OFF = {SWITCH: False}


def step(name: str, role: str | None, spend: float | None, turns: int | None, outcome: str = "ok") -> dict:
    return {"step": name, "visit": 1, "outcome": outcome, "wall_seconds": 60.0, "waits": [], "tokens": None,
            "spend_usd": spend, "account": None if role is None else "console", "role": role, "turns": turns,
            "startup_seconds": None, "procedure": "direct", "bounds": None}


def line(run: str, issue: int, ended: str, steps: list[dict], trials: dict | None = OFF,
         end: str = "done") -> dict:
    found = {"format": 1, "run": run, "project": "example/engine", "issue": issue, "end": end,
             "need": None if end == "done" else "retry", "ended": ended, "steps": steps}
    if trials is not None:
        found["trials"] = trials
    return found


HISTORY = [
    line("101-a", 101, "2026-12-09T10:00:00Z", [
        step("implement", "implementer", 4.0, 10), step("review", "reviewer", 1.0, 4),
        step("direct-fix", "implementer", 2.0, 6)], ON),
    # issue 102: a child run that was cut at a cap and a root run; a cut command step is no cut session
    line("102-b-child", 102, "2026-12-09T11:00:00Z", [
        step("build", "implementer", 3.0, 8, "out-of-bounds")], ON, end="done"),
    line("102-b", 102, "2026-12-09T12:00:00Z", [
        step("review", "reviewer", 1.0, 2), step("close", None, None, None, "out-of-bounds")], ON),
    # issue 103: its run was continued, so the earlier line of the run (spend 100) is replaced by the last one
    line("103-c", 103, "2026-12-09T13:00:00Z", [step("implement", "implementer", 100.0, 500)], ON,
         end="engine-fault"),
    line("103-c", 103, "2026-12-09T14:00:00Z", [
        step("implement", "implementer", 10.0, 30), step("checks-fix", "implementer", 1.0, 3)], ON),
    line("201-d", 201, "2026-12-02T09:00:00Z", [step("implement", "implementer", 5.0, 12)], OFF),
    line("202-e", 202, "2026-12-05T09:00:00Z", [step("implement", "implementer", 9.0, 20)], None),  # no record yet
    line("203-f", 203, "2026-12-09T15:00:00Z", [step("implement", "implementer", 1.0, 2)], OFF),
]

FAULTS = [
    {"issue": 101, "kind": "revert", "at": "2026-12-12T10:00:00Z"},      # 3 days after the merge: counts
    {"issue": 101, "kind": "follow-up", "at": "2026-12-20T10:00:00Z"},   # 11 days after: does not
    {"issue": 102, "kind": "follow-up", "at": "2026-12-10T08:00:00Z"},   # 20 hours after its merge: counts
    {"issue": 102, "kind": "revert", "at": "2026-12-09T08:00:00Z"},      # before the merge: does not
    {"issue": 201, "kind": "revert", "at": "2026-12-04T09:00:00Z"},      # 2 days after: counts
]

LAYOUT_EXCEPTION = """\
diff --git a/tests/test_agent_tools_layout.py b/tests/test_agent_tools_layout.py
--- a/tests/test_agent_tools_layout.py
+++ b/tests/test_agent_tools_layout.py
@@ -30,3 +30,4 @@ ALLOWED_IMPORTS: dict[str, frozenset[str]] = {
     "console": frozenset({
         "agent_tools.project_contract.agent_platform",  # service, permission
+        "agent_tools.delivery.engine_shell",  # the new report
     }),
"""
PLAIN_CODE = """\
diff --git a/python/agent_tools/delivery/engine_runs.py b/python/agent_tools/delivery/engine_runs.py
--- a/python/agent_tools/delivery/engine_runs.py
+++ b/python/agent_tools/delivery/engine_runs.py
@@ -1,2 +1,3 @@
 import os
+import sys
"""
CEILING_RAISED = """\
diff --git a/python/agent_tools/delivery/size_caps.py b/python/agent_tools/delivery/size_caps.py
--- a/python/agent_tools/delivery/size_caps.py
+++ b/python/agent_tools/delivery/size_caps.py
@@ -20,3 +20,3 @@
-CORE_LINES = 600
+CORE_LINES = 700
"""
CEILING_LOWERED = CEILING_RAISED.replace("-CORE_LINES = 600", "-CORE_LINES = 700").replace(
    "+CORE_LINES = 700", "+CORE_LINES = 600")

DIFFS = {101: PLAIN_CODE, 102: LAYOUT_EXCEPTION, 202: CEILING_RAISED, 203: CEILING_LOWERED}


def write_inputs(root: Path) -> tuple[Path, Path, Path]:
    history = root / "history.jsonl"
    history.write_text("".join(json.dumps(each) + "\n" for each in HISTORY), encoding="utf-8")
    faults = root / "faults.jsonl"
    faults.write_text("".join(json.dumps(each) + "\n" for each in FAULTS), encoding="utf-8")
    diffs = root / "diffs"
    diffs.mkdir()
    for issue, text in DIFFS.items():
        (diffs / f"{issue}.diff").write_text(text, encoding="utf-8")
    return history, faults, diffs


class Ledgers:
    """Run ledgers written with `engine_ledger.create_run` under `root/runs`, for the cases that read owner stops."""

    def __init__(self, root: Path):
        self.procedures = root / "procedures"
        self.procedures.mkdir()
        for name in ("deliver", "build"):
            (self.procedures / f"{name}.json").write_text(
                json.dumps({"steps": [], "inputs": [], "stops": {}}), encoding="utf-8")
        self.runs = root / "runs"
        self.runs.mkdir()
        self.made = 0

    def run_dir(self, issue: int, procedure: str, parent: Path | None = None) -> Path:
        self.made += 1
        return engine_ledger.create_run(
            project="example/engine", issue=issue, procedure=procedure, procedures_dir=self.procedures,
            platform_revision="0" * 40, host="host-a", inputs={}, root=self.runs,
            now=datetime(2026, 12, 1, 0, 0, self.made, tzinfo=timezone.utc), token="abcd",
            parent=None if parent is None else parent.name)

    def stop(self, run: Path, step: str, **more: str) -> None:
        engine_ledger.append_event(run, {"event": "stop_reached", "at": "2026-12-09T10:00:00Z", "step": step,
                                         "stop": "test-passes", "need": "owner-decision", **more})


class ReportTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.history, self.faults, self.diffs = write_inputs(Path(directory.name))
        self.ledgers = Ledgers(Path(directory.name))
        self.runs = self.ledgers.runs  # no case reads the host's runs root

    def arms(self, *specs: str, evidence: bool = True) -> dict[str, dict]:
        argv = ["--history", str(self.history), "--runs", str(self.runs)]
        if evidence:
            argv += ["--faults", str(self.faults), "--diffs", str(self.diffs)]
        for spec in specs:
            argv += ["--arm", spec]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = trial_report.main(argv)
        self.assertEqual((code, err.getvalue()), (0, ""))
        return {each["arm"]: each for each in json.loads(out.getvalue())["arms"]}

    def test_the_switch_on_arm_reports_its_issues_spend_turns_cuts_fix_spend_and_faults(self):
        arm = self.arms(f"on=on:{SWITCH}")["on"]

        self.assertEqual(arm["issues"], 3)
        self.assertEqual(arm["spend_usd"], {"median": 7.0, "mean": 7.33})      # 7, 4 and 11 over three issues
        self.assertEqual(arm["turns"], {"median": 20, "mean": 21.0})           # 20, 10 and 33
        self.assertEqual(arm["cut_sessions"], 1)                                # the child's build, not the command
        self.assertEqual(arm["fix_round_spend_usd"], 1.0)                       # (2 + 0 + 1) over three issues
        self.assertEqual(arm["after_merge_faults"], 2)

    def test_the_fix_round_spend_counts_the_verify_and_landing_fix_and_review_sessions_the_mechanical_trial_removes(self):
        steps = [step("implement", "implementer", 5.0, 9), step("fix", "implementer", 1.0, 2),
                 step("fix-review", "reviewer", 0.5, 2), step("fix-review-again", "reviewer", 0.25, 2),
                 step("retest", "implementer", 2.0, 4), step("ci-review", "reviewer", 0.75, 2),
                 step("merge-rereview", "reviewer", 1.5, 3), step("review", "reviewer", 9.0, 4)]
        self.history.write_text(json.dumps(line("301-a", 301, "2026-12-09T10:00:00Z", steps, ON)) + "\n",
                                encoding="utf-8")

        arm = self.arms(f"on=on:{SWITCH}", evidence=False)["on"]

        self.assertEqual(arm["fix_round_spend_usd"], 6.0)                       # 1 + 0.5 + 0.25 + 2 + 0.75 + 1.5

    def test_the_switch_off_arm_holds_the_runs_with_it_off_and_those_with_no_record(self):
        arm = self.arms(f"off=off:{SWITCH}")["off"]

        self.assertEqual(arm["issues"], 3)
        self.assertEqual(arm["spend_usd"], {"median": 5.0, "mean": 5.0})        # 5, 9 and 1
        self.assertEqual(arm["turns"], {"median": 12, "mean": 11.33})           # 12, 20 and 2
        self.assertEqual(arm["cut_sessions"], 0)
        self.assertEqual(arm["fix_round_spend_usd"], 0.0)
        self.assertEqual(arm["after_merge_faults"], 1)

    def test_a_named_date_window_holds_the_runs_that_ended_in_it_whatever_their_switch(self):
        arm = self.arms("baseline=2026-12-01..2026-12-08")["baseline"]

        self.assertEqual(arm["issues"], 2)
        self.assertEqual(arm["spend_usd"], {"median": 7.0, "mean": 7.0})        # 5 and 9
        self.assertEqual(arm["turns"], {"median": 16, "mean": 16.0})
        self.assertEqual(arm["after_merge_faults"], 1)

    def test_every_arm_is_reported_in_the_order_given(self):
        found = self.arms(f"on=on:{SWITCH}", "baseline=2026-12-01..2026-12-08", f"off=off:{SWITCH}")

        self.assertEqual(list(found), ["on", "baseline", "off"])

    def test_an_arm_counts_the_changes_that_loosened_the_rule_a_check_enforces(self):
        found = self.arms(f"on=on:{SWITCH}", f"off=off:{SWITCH}", "baseline=2026-12-01..2026-12-08")

        self.assertEqual(found["on"]["loosened_checks"], 1)        # 102 added a layout exception
        self.assertEqual(found["off"]["loosened_checks"], 1)       # 202 raised a ceiling; 203 lowered one
        self.assertEqual(found["baseline"]["loosened_checks"], 1)  # beside the baseline's own count

    def test_an_arm_reports_its_build_sessions_spend_and_cuts_per_issue(self):
        def build(procedure: str, name: str, spend: float, outcome: str = "ok", role: str | None = "implementer") -> dict:
            return {**step(name, role, spend, 5, outcome), "procedure": procedure}

        self.write_history(
            line("501-a", 501, "2026-12-09T10:00:00Z", [
                build("outline-slice", "build", 2.0), build("outline-slice", "build", 3.0, "out-of-bounds"),
                build("outline-slice", "build", 4.0),
                build("outline-slice", "build", 50.0, role=None),    # no session: not a build session
                build("direct", "build", 60.0),                      # another procedure's step of that name
                build("outline-slice", "prove", 70.0)], ON),         # another step of the procedure
            line("502-a", 502, "2026-12-09T11:00:00Z", [build("outline-together", "build-all", 6.0)], ON))  # an ended run's build step

        arm = self.arms(f"on=on:{SWITCH}", evidence=False)["on"]

        self.assertEqual(arm["build_sessions"], {"total": 4, "per_issue": 2.0})   # 3 and 1 over two issues
        self.assertEqual(arm["build_spend_usd"], {"total": 15.0, "per_issue": 7.5})  # 2 + 3 + 4 and 6
        self.assertEqual(arm["build_cuts"], {"total": 1, "per_issue": 0.5})        # the second slice build

    def test_a_per_issue_total_is_rounded_to_the_digits_given_zero_included(self):
        totals = {1: {"spend": 0.4}, 2: {"spend": 2.2}}
        self.assertEqual(trial_report._per_issue(totals, "spend", 0)["total"], 3.0)
        self.assertEqual(trial_report._per_issue(totals, "spend", 1)["total"], 2.6)
        self.assertEqual(trial_report._per_issue(totals, "spend")["total"], 0.4 + 2.2)

    def test_without_fault_or_diff_inputs_those_counts_are_unknown_not_zero(self):
        arm = self.arms(f"on=on:{SWITCH}", evidence=False)["on"]

        self.assertIsNone(arm["after_merge_faults"])
        self.assertIsNone(arm["loosened_checks"])
        self.assertEqual(arm["issues"], 3)

    def test_an_arm_with_no_run_reports_no_issues_and_no_statistics(self):
        arm = self.arms("later=2027-01-01..2027-01-02")["later"]

        self.assertEqual(arm["issues"], 0)
        self.assertEqual(arm["spend_usd"], {"median": None, "mean": None})
        self.assertEqual(arm["cut_sessions"], 0)

    def main(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = trial_report.main(["--runs", str(self.runs), *argv])
        return code, out.getvalue(), err.getvalue()

    def write_history(self, *lines: dict) -> None:
        self.history.write_text("".join(json.dumps(each) + "\n" for each in lines), encoding="utf-8")

    def test_an_issue_with_runs_in_both_arms_or_across_a_window_edge_is_counted_once_by_its_last_run(self):
        # issue 301: a child with the switch on, then a root with it off; both reach an owner stop
        root = self.ledgers.run_dir(301, "deliver")
        child = self.ledgers.run_dir(301, "build", root)
        self.ledgers.stop(child, "build-step")
        self.ledgers.stop(root, "verify")
        # issue 302: its two runs end either side of the window edge 8 / 9 December
        early, late = self.ledgers.run_dir(302, "deliver"), self.ledgers.run_dir(302, "deliver")
        self.write_history(
            line(child.name, 301, "2026-12-02T10:00:00Z", [step("build", "implementer", 3.0, 5)], ON),
            line(root.name, 301, "2026-12-03T10:00:00Z", [step("review", "reviewer", 2.0, 3)], OFF),
            line(early.name, 302, "2026-12-08T22:00:00Z", [step("implement", "implementer", 1.0, 1)], OFF),
            line(late.name, 302, "2026-12-09T09:00:00Z", [step("implement", "implementer", 2.0, 2)], OFF))

        code, out, err = self.main("--history", str(self.history), "--arm", f"on=on:{SWITCH}",
                                   "--arm", f"off=off:{SWITCH}", "--arm", "base=2026-12-01..2026-12-08",
                                   "--arm", "trial=2026-12-09..2026-12-10")
        document = json.loads(out)
        found = {each["arm"]: each for each in document["arms"]}

        self.assertEqual((code, err), (0, ""))
        self.assertEqual((found["on"]["issues"], found["on"]["placed"]), (0, 0))
        self.assertEqual((found["off"]["issues"], found["off"]["placed"]), (2, 1))  # 301 whole, 302 whole
        self.assertEqual(found["off"]["spend_usd"], {"median": 4.0, "mean": 4.0})  # 301: 3 + 2, 302: 1 + 2
        self.assertEqual(found["off"]["owner_stops"], {"median": 1.0, "mean": 1.0, "total": 2})  # 301's two
        self.assertEqual((found["base"]["issues"], found["base"]["placed"]), (1, 0))  # 301 only, its runs all inside
        self.assertEqual((found["trial"]["issues"], found["trial"]["placed"]), (1, 1))  # 302 with both its runs
        self.assertEqual(found["trial"]["spend_usd"], {"median": 3.0, "mean": 3.0})
        self.assertIn("last run", document["placement_rule"])

    def test_an_issue_whose_runs_record_their_arm_is_counted_in_that_arm_and_never_re_placed(self):
        def recorded(run: str, issue: int, ended: str, trials: dict, arm: str | None, switch: str = SWITCH) -> dict:
            found = line(run, issue, ended, [step("implement", "implementer", 2.0, 4)], trials)
            if arm is not None:
                found["trial_arm"] = {"switch": switch, "arm": arm}
            return found

        # issue 401: every run reads the switch on, but its runs record the control; 402: its last run reads off, its
        # latest recording line records the trial (an earlier one recorded the control)
        self.write_history(recorded("401-a", 401, "2026-12-02T10:00:00Z", ON, "control"),
                           recorded("401-b", 401, "2026-12-03T10:00:00Z", ON, None),
                           recorded("402-a", 402, "2026-12-02T10:00:00Z", ON, "control"),
                           recorded("402-b", 402, "2026-12-03T10:00:00Z", OFF, "trial"),
                           recorded("402-c", 402, "2026-12-04T10:00:00Z", OFF, None))
        code, out, err = self.main("--history", str(self.history), "--arm", f"on=on:{SWITCH}", "--arm", f"off=off:{SWITCH}")
        found = {each["arm"]: each for each in json.loads(out)["arms"]}

        self.assertEqual((code, err), (0, ""))
        self.assertEqual((found["on"]["issues"], found["on"]["placed"]), (1, 0))   # 402 whole: 3 runs, not re-placed
        self.assertEqual(found["on"]["spend_usd"], {"median": 6.0, "mean": 6.0})
        self.assertEqual((found["off"]["issues"], found["off"]["placed"]), (1, 0))  # 401 whole: both its runs
        self.assertEqual(found["off"]["spend_usd"], {"median": 4.0, "mean": 4.0})

        for malformed in ("trial", {"switch": SWITCH}, {"switch": "no-such-switch", "arm": "trial"},
                          {"switch": SWITCH, "arm": "both"}, {"switch": SWITCH, "arm": "trial", "extra": 1}):
            with self.subTest(trial_arm=malformed):
                bad = recorded("403-a", 403, "2026-12-03T10:00:00Z", ON, None)
                bad["trial_arm"] = malformed
                self.write_history(recorded("401-a", 401, "2026-12-02T10:00:00Z", ON, "control"), bad)
                code, out, err = self.main("--history", str(self.history), "--arm", f"on=on:{SWITCH}")
                self.assertEqual((code, out), (2, ""))
                self.assertIn("403-a", err)
                self.assertIn("trial_arm", err)

    def test_a_line_recording_the_ended_one_builder_arm_is_read_and_its_arm_can_still_be_named(self):
        old = line("9-a", 9, "2026-12-03T10:00:00Z", [step("implement", "implementer", 2.0, 4)],
                   {"one-builder": True, SWITCH: False})
        old["trial_arm"] = {"switch": "one-builder", "arm": "trial"}
        self.write_history(old, line("8-a", 8, "2026-12-04T10:00:00Z", [step("implement", "implementer", 1.0, 1)], OFF))

        code, out, err = self.main("--history", str(self.history), "--arm", "all=2026-12-01..2026-12-31",
                                   "--arm", "old=on:one-builder")
        found = {each["arm"]: each for each in json.loads(out)["arms"]}

        self.assertEqual((code, err), (0, ""))
        self.assertEqual((found["all"]["issues"], found["old"]["issues"]), (2, 1))

    def test_a_line_recording_only_the_ended_one_builder_switch_is_placed_by_it(self):
        self.write_history(
            line("9-a", 9, "2026-12-03T10:00:00Z", [step("implement", "implementer", 2.0, 4)], {"one-builder": True}),
            line("8-a", 8, "2026-12-04T10:00:00Z", [step("implement", "implementer", 1.0, 1)], {"one-builder": False}))

        code, out, err = self.main("--history", str(self.history), "--arm", "on=on:one-builder",
                                   "--arm", "off=off:one-builder")
        found = {each["arm"]: each for each in json.loads(out)["arms"]}

        self.assertEqual((code, err), (0, ""))
        self.assertEqual((found["on"]["issues"], found["off"]["issues"]), (1, 1))
        self.assertEqual(found["on"]["spend_usd"], {"median": 2.0, "mean": 2.0})

    def test_an_ended_review_calibration_arm_places_an_issue_whose_review_was_never_calibrated_in_the_off_arm(self):
        recorded_on = {"review-calibration": True, "mechanical-fix": False, SWITCH: False}
        steps = [step("implement", "implementer", 2.0, 4)]
        kept, unlabelled, swept = "301-20261201T000000Z-aaaa", "302-20261201T010000Z-bbbb", "303-20261201T020000Z-cccc"
        results = self.runs / unlabelled / "results"   # an outline-build review stored a result with no `calibrated`
        results.mkdir(parents=True)
        (results / "lite-independent.1.json").write_text('{"findings": [], "held": []}', encoding="utf-8")
        kept_results = self.runs / kept / "results"
        kept_results.mkdir(parents=True)
        (kept_results / "lite-independent.1.json").write_text('{"findings": [], "held": [], "calibrated": true}', encoding="utf-8")
        self.write_history(
            line(kept, 301, "2026-12-03T10:00:00Z", steps, recorded_on),
            line(unlabelled, 302, "2026-12-03T10:00:00Z", steps, recorded_on),
            {**line(swept, 303, "2026-12-03T10:00:00Z", steps, recorded_on), "calibrated": False})  # its run directory is swept

        code, out, err = self.main("--history", str(self.history), "--arm", "on=on:review-calibration",
                                   "--arm", "off=off:review-calibration")
        found = {each["arm"]: each for each in json.loads(out)["arms"]}

        self.assertEqual((code, err), (0, ""))
        self.assertEqual((found["on"]["issues"], found["off"]["issues"]), (1, 2))

    def test_a_malformed_trial_arm_refuses_the_report_only_when_the_line_is_one_the_report_reads(self):
        bad = line("6-a", 6, "2026-12-03T10:00:00Z", [step("implement", "implementer", 1.0, 1)], ON)
        bad["trial_arm"] = "trial"
        continued = line("6-a", 6, "2026-12-04T10:00:00Z", [step("implement", "implementer", 1.0, 1)], ON)
        other = {**bad, "run": "7-a", "issue": 7, "project": "example/other"}
        mine = line("8-a", 8, "2026-12-04T10:00:00Z", [step("implement", "implementer", 1.0, 1)], ON)
        self.write_history(bad, continued, other, mine)  # 6-a's malformed line is superseded; 7-a is another project's

        code, out, err = self.main("--history", str(self.history), "--project", "example/engine", "--arm", f"on=on:{SWITCH}")

        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["arms"][0]["issues"], 2)

    def test_a_runs_directory_that_is_missing_or_unreadable_is_a_usage_error_not_zero_stops(self):
        arm = ("--arm", f"on=on:{SWITCH}")
        code, out, err = self.main("--history", str(self.history), "--runs", str(self.runs / "mistyped"), *arm)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("mistyped", err)

        with mock.patch.object(Path, "iterdir", side_effect=PermissionError(13, "Permission denied")):
            code, out, err = self.main("--history", str(self.history), *arm)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("Permission denied", err)

    def test_a_history_of_several_projects_is_refused_until_one_is_named(self):
        other = {**line("5-x", 5, "2026-12-09T10:00:00Z", [step("implement", "implementer", 9.0, 9)], ON),
                 "project": "example/other"}
        mine = line("5-y", 5, "2026-12-09T11:00:00Z", [step("implement", "implementer", 1.0, 1)], ON)
        self.write_history(other, mine)
        arm = f"on=on:{SWITCH}"

        code, out, err = self.main("--history", str(self.history), "--arm", arm)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("--project", err)
        code, out, err = self.main("--history", str(self.history), "--project", "example/engine", "--arm", arm)
        self.assertEqual((code, err), (0, ""))
        found = json.loads(out)["arms"][0]
        self.assertEqual((found["issues"], found["spend_usd"]["mean"]), (1, 1.0))
        code, out, err = self.main("--history", str(self.history), "--project", "example/none", "--arm", arm)
        self.assertEqual((code, err, json.loads(out)["arms"][0]["issues"]), (0, "", 0))

    def test_an_issue_that_stopped_after_a_child_ended_done_never_merged(self):
        self.write_history(
            line("7-a-child", 7, "2026-12-09T10:00:00Z", [step("build", "implementer", 1.0, 1)], ON),
            line("7-a", 7, "2026-12-09T11:00:00Z", [step("review", "reviewer", 1.0, 1)], ON,
                 end="review-refused"))
        self.faults.write_text(json.dumps({"issue": 7, "kind": "revert", "at": "2026-12-10T00:00:00Z"}) + "\n")

        self.assertEqual(self.arms(f"on=on:{SWITCH}")["on"]["after_merge_faults"], 0)

    def test_a_step_with_a_malformed_number_counts_as_none_and_a_bad_history_line_is_skipped(self):
        bad = step("implement", "implementer", 1.0, 1)
        bad.update(spend_usd="12", turns=[3])
        self.write_history(
            line("8-a", 8, "2026-12-09T10:00:00Z", [bad, step("review", "reviewer", 2.0, 4)], ON),
            line("9-a", [9], "2026-12-09T10:00:00Z", [], ON))

        arm = self.arms(f"on=on:{SWITCH}")["on"]

        self.assertEqual((arm["issues"], arm["spend_usd"]["mean"], arm["turns"]["mean"]), (1, 2.0, 4.0))

    def test_a_diff_that_cannot_be_read_is_a_usage_error_not_a_traceback(self):
        read_text = Path.read_text

        def unreadable(path, *args, **kwargs):
            if path.name == "101.diff":
                raise PermissionError(13, "Permission denied", str(path))
            return read_text(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", unreadable):
            code, out, err = self.main("--history", str(self.history), "--diffs", str(self.diffs),
                                       "--arm", f"on=on:{SWITCH}")

        self.assertEqual((code, out), (2, ""))
        self.assertIn("101.diff", err)

    def test_a_malformed_arm_is_a_usage_error(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = trial_report.main(["--history", str(self.history), "--arm", "nonsense"])

        self.assertEqual((code, out.getvalue()), (2, ""))
        self.assertIn("--arm", err.getvalue())


class OwnerStopsTest(unittest.TestCase):
    """The owner stops of an arm are read from the run ledgers (issue 2529's reader), not the history lines."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        ledgers = Ledgers(self.root)
        self.runs, self.run_dir, self.stop = ledgers.runs, ledgers.run_dir, ledgers.stop

    def test_an_arm_counts_a_child_stop_and_its_parents_echo_once(self):
        parent = self.run_dir(1, "deliver")
        child = self.run_dir(1, "build", parent)
        self.stop(child, "build-step")
        self.stop(parent, "building", echoes=child.name)       # the parent's echo of the child's stop
        alone = self.run_dir(2, "deliver")
        self.stop(alone, "verify")
        quiet = self.run_dir(3, "deliver")
        steps = [step("implement", "implementer", 1.0, 1)]
        history = [line(child.name, 1, "2026-12-09T10:00:00Z", steps, ON),
                   line(parent.name, 1, "2026-12-09T11:00:00Z", steps, ON),
                   line(alone.name, 2, "2026-12-09T12:00:00Z", steps, ON),
                   line(quiet.name, 3, "2026-12-09T13:00:00Z", steps, ON)]
        path = self.root / "history.jsonl"
        path.write_text("".join(json.dumps(each) + "\n" for each in history), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            code = trial_report.main(["--history", str(path), "--runs", str(self.runs), "--arm", f"on=on:{SWITCH}"])
        arm = json.loads(out.getvalue())["arms"][0]

        self.assertEqual(code, 0)
        self.assertEqual(arm["owner_stops"], {"median": 1, "mean": 0.67, "total": 2})  # 1, 1 and 0, not 3 events
        self.assertEqual(arm["owner_stops_unread"], 0)

    def test_a_swept_run_and_a_run_with_a_corrupt_ledger_are_counted_unread_not_as_zero_stops(self):
        read = self.run_dir(1, "deliver")
        self.stop(read, "verify")
        corrupt = self.run_dir(2, "deliver")
        (corrupt / "events.jsonl").write_text("not a ledger\n", encoding="utf-8")
        steps = [step("implement", "implementer", 1.0, 1)]
        history = [line(read.name, 1, "2026-12-09T10:00:00Z", steps, ON),
                   line(corrupt.name, 2, "2026-12-09T11:00:00Z", steps, ON),
                   line("3-swept", 3, "2026-12-09T12:00:00Z", steps, ON)]  # no run directory
        path = self.root / "history.jsonl"
        path.write_text("".join(json.dumps(each) + "\n" for each in history), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            code = trial_report.main(["--history", str(path), "--runs", str(self.runs), "--arm", f"on=on:{SWITCH}"])
        arm = json.loads(out.getvalue())["arms"][0]

        self.assertEqual(code, 0)
        self.assertEqual(arm["owner_stops_unread"], 2)
        self.assertEqual(arm["owner_stops"]["total"], 1)


class LoosenedTest(unittest.TestCase):
    def test_what_loosens_a_rule_table_and_what_does_not(self):
        cases = {
            "an added import exception": (LAYOUT_EXCEPTION, True),
            "a raised ceiling": (CEILING_RAISED, True),
            "a lowered ceiling": (CEILING_LOWERED, False),
            "code outside every rule table": (PLAIN_CODE, False),
            "a widened allowed list": (
                "+++ b/tests/test_agent_tools_layout.py\n-    \"console\": frozenset({\"a.b\"}),\n"
                "+    \"console\": frozenset({\"a.b\", \"c.d\"}),\n", True),
            "a narrowed allowed list": (
                "+++ b/tests/test_agent_tools_layout.py\n-    \"console\": frozenset({\"a.b\", \"c.d\"}),\n"
                "+    \"console\": frozenset({\"a.b\"}),\n", False),
            "an exemption added to the agnostic lint": (
                "+++ b/python/agent_tools/delivery/agnostic_lint.py\n"
                "+    (\"home/common/agent-skills/skills/x/SKILL.md\", \"nix-config\"),\n", True),
            "a version bump in the project file, which holds no lint rule": (
                "+++ b/python/pyproject.toml\n-version = \"0.1.0\"\n+version = \"0.2.0\"\n", False),
            "a package-data file added in the project file": (
                "+++ b/python/pyproject.toml\n-\"agent_tools.x\" = [\"a.json\"]\n"
                "+\"agent_tools.x\" = [\"a.json\", \"b.json\"]\n", False),
            "a ceiling written with an underscore and lowered": (
                "+++ b/python/agent_tools/delivery/size_caps.py\n-PACKAGE_LINES = 12000\n"
                "+PACKAGE_LINES = 11_000\n", False),
            "a ceiling written with an underscore and raised": (
                "+++ b/python/agent_tools/delivery/size_caps.py\n-PACKAGE_LINES = 12000\n"
                "+PACKAGE_LINES = 13_000\n", True),
            "a removed exception": (
                "+++ b/tests/test_agent_tools_layout.py\n-        \"agent_tools.x.y\",  # old\n", False),
            "a comment added to a table": (
                "+++ b/tests/test_agent_tools_layout.py\n+        # why the table is what it is\n", False),
            "a test added to the layout test": (
                "+++ b/tests/test_agent_tools_layout.py\n+    def test_a_new_rule(self):\n"
                "+        self.assertEqual(flat_modules(PACKAGE), frozenset())\n", False),
            "a new capped entry in a table": (
                "+++ b/python/agent_tools/delivery/size_caps.py\n+EXTRA_LINES = 90\n", True),
            "an empty diff": ("", False),
        }
        for name, (diff, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(trial_report.loosens(diff), expected)


if __name__ == "__main__":
    unittest.main()
