"""Review calibration (#2484, every run since #2848) on the engine's tallies: only an important fault in the independent
review's findings starts a fix round, with no trial switch set. Pure calls: the calibration step and the graders."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from agent_tools.delivery import (calibration_body, engine_ledger,
                                  engine_trials, held_findings, independent_review, land_tally, landing, trial_report)
from agent_tools.delivery.engine_commands import PLATFORM_MODULES, CommandTable
from agent_tools.delivery.engine_graders import GRADERS
from tests.engine_procedure_copies import PROCEDURES
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.land_ledger_support import AT, NOW, LedgerMaker

setUpModule = install_platform_manifest_in_environ

TIER = "fast"

CRITERIA = [{"id": "AC1", "text": "t", "kind": "code", "result": "r"}]
GRADED = [{"id": "AC1", "met": True, "evidence": "ran it"}]
STYLE = {"class": "style", "failing_input": "", "file": "src/b.py:4", "rule": "",
         "severity": "important", "summary": "I1 src/b.py:4 the name is vague. class: style"}
FAULT = {"class": "fault", "failing_input": "", "file": "src/c.py:5", "rule": "",
         "severity": "important", "summary": "I2 src/c.py:5 add() drops the carry. class: fault"}
RULE = {"class": "rule", "failing_input": "", "file": "src/d.py:6", "rule": "P17",
        "severity": "important", "summary": "I3 src/d.py:6 no test pins it. class: rule P17"}
TALLIES = (("direct-lite-tally", "lite"), ("direct-full-tally", "full"))


def independent(findings):
    """The independent result of a run, as the command's production disposition of one slice's findings builds it."""
    answer = independent_review.disposition("base", "head", None, [None], [findings])
    return {"verdict": answer["verdict"], "findings": answer["findings"]}


def grade(tally, prefix, result):
    claude = {"verdict": "pass", "findings": [], "acceptance": GRADED}
    results = {f"{prefix}-review.{name}": value for name, value in claude.items()}
    results.update({f"{prefix}-independent.{name}": value for name, value in result.items()})
    results["implement.acceptance"] = CRITERIA
    if prefix == "lite":
        results["lite-review.escalate"] = False
    return GRADERS[tally].grade(results)


class CalibrationTallyTest(unittest.TestCase):
    def test_with_no_switch_set_only_an_important_fault_starts_a_fix_round_in_the_light_and_full_tallies(self):
        for tally, prefix in TALLIES:
            with self.subTest(tally=tally):
                both = independent([STYLE, FAULT])
                self.assertEqual(grade(tally, prefix, both), "findings")
                self.assertEqual(both["findings"], [FAULT])
                self.assertEqual(grade(tally, prefix, independent([STYLE])), "clean")
                self.assertEqual(grade(tally, prefix, independent([RULE])), "clean")


def step_in(procedure, step):
    document = json.loads((PROCEDURES / f"{procedure}.json").read_text(encoding="utf-8"))
    return next(item["in"] for item in document["steps"] if item["id"] == step)


class CalibrationWiringTest(unittest.TestCase):
    """No trial switch reaches the independent review steps: neither procedure gives them the run's `trials`, so the
    command is called with no `--trials`."""

    def invocation(self, procedure, step):
        args = [(path, "x") for path in step_in(procedure, step)]
        return CommandTable(PLATFORM_MODULES, {}, "/root").invocation("independent-review", "code", args)

    def test_no_independent_review_step_is_given_the_run_trials(self):
        for procedure in ("direct", "outline-build"):
            for step in ("lite-independent", "full-independent"):
                with self.subTest(procedure=procedure, step=step):
                    self.assertNotIn("run.trials", step_in(procedure, step))
                    invocation = self.invocation(procedure, step)
                    self.assertNotIn("--trials", invocation.argv)
                    self.assertNotIn("--trials", dict(json.loads(invocation.stdin)) if invocation.stdin else {})

    def test_a_stored_procedure_copy_that_still_gives_the_run_trials_runs_the_review_with_no_trials_flag(self):
        stored = ["run.repo_root", "run.issue", "preflight.worktree_path", "preflight.branch",
                  "preflight.integration_branch", "preflight.base", "implement.acceptance", "run.trials"]   # direct.json before #2848
        args = [(path, "[]" if path == "implement.acceptance" else "1" if path == "run.issue"
                 else '{"review-calibration":true}' if path == "run.trials" else "x") for path in stored]

        invocation = CommandTable(PLATFORM_MODULES, {}, "/root").invocation("independent-review", "code", args)

        self.assertNotIn("--trials", invocation.argv)
        self.assertNotIn("--trials", dict(json.loads(invocation.stdin)) if invocation.stdin else {})
        parsed = independent_review._parser().parse_args(list(invocation.argv[invocation.argv.index("code"):]))
        self.assertEqual(parsed.issue, 1)

    def test_the_command_takes_no_trials_flag(self):
        with self.assertRaises(SystemExit):
            independent_review._parser().parse_args(
                ["code", "--repo-root", "r", "--worktree-path", "w", "--branch", "b", "--integration-branch", "i",
                 "--issue", "1", "--acceptance", "[]", "--trials", "{}"])


SWITCH = "plan-review"   # any switch the report can place an arm by; review calibration has none
RUN_ON, RUN_ON_2, RUN_OFF = "301-20261201T000000Z-aaaa", "302-20261201T010000Z-bbbb", "303-20261201T020000Z-cccc"


def calibration_sentence(holder):
    return calibration_body.sentence(holder, landing.FINDINGS_BYTES, landing.guard_safe)


def held(klass, rule=""):
    return {"class": klass, "failing_input": "", "file": "src/a.py:1", "rule": rule, "severity": "important",
            "summary": f"a {klass} finding"}


def history_line(run, issue, trials):
    return {"format": 1, "run": run, "project": "example/engine", "issue": issue, "end": "done", "need": None,
            "ended": "2026-12-09T10:00:00Z", "steps": [], "trials": trials}


class CalibrationReportTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="calibration-report-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.runs = self.root / "runs"

    def store(self, run, name, content):
        directory = self.runs / run / "results"
        directory.mkdir(parents=True, exist_ok=True)
        text = content if isinstance(content, str) else json.dumps(content)
        (directory / name).write_text(text, encoding="utf-8")

    def arms(self):
        """The report over three issues."""
        history = self.root / "history.jsonl"
        off = engine_trials.read({})
        on = {**off, SWITCH: True}  # a run made while the switch ran recorded it on
        history.write_text("".join(json.dumps(history_line(run, issue, trials)) + "\n"
                                   for run, issue, trials in (
            (RUN_ON, 301, on), (RUN_ON_2, 302, on), (RUN_OFF, 303, off))), encoding="utf-8")
        document = trial_report.report(history, [trial_report.parse_arm(f"on=on:{SWITCH}"),
                                                 trial_report.parse_arm(f"off=off:{SWITCH}")], runs=self.runs)
        return {each["arm"]: each for each in document["arms"]}

    def test_the_trial_report_counts_held_findings_by_class_and_lists_the_rules_they_cite_by_frequency(self):
        self.runs.mkdir()
        self.store(RUN_ON, "lite-independent.1.json", {"findings": [], "held": [held("rule", "P17"), held("style")],
                                                       "calibrated": True})
        self.store(RUN_ON, "full-independent.2.json", {"findings": [], "held": [held("rule", "B3"), held("rule", "P17")],
                                                       "calibrated": True})
        self.store(RUN_ON, "lite-independent.2.json", {"findings": [held("rule", "P9")], "verdict": "findings"})  # no held
        self.store(RUN_ON_2, "implement.1.json", {"held": [held("style")]})  # not an independent result
        self.store(RUN_OFF, "lite-independent.1.json", {"findings": [], "held": []})

        found = self.arms()

        self.assertEqual(found["on"]["held_findings"], {"by_class": {"rule": 3, "style": 1}, "rules": [["P17", 2], ["B3", 1]]})
        self.assertEqual(found["off"]["held_findings"], {"by_class": {}, "rules": []})

    def test_a_results_directory_that_cannot_be_listed_is_a_report_error_and_one_that_vanished_holds_nothing(self):
        self.runs.mkdir()
        self.store(RUN_ON, "lite-independent.1.json", {"findings": [], "held": [held("style")]})

        listing = Path.iterdir

        def failing(error):
            return lambda path: (_ for _ in ()).throw(error) if path.name == "results" else listing(path)

        with mock.patch.object(Path, "iterdir", autospec=True, side_effect=failing(PermissionError(13, "denied"))):
            with self.assertRaises(trial_report.ReportError) as raised:
                self.arms()
        self.assertIn(RUN_ON, str(raised.exception))
        with mock.patch.object(Path, "iterdir", autospec=True, side_effect=failing(FileNotFoundError(2, "gone"))):
            self.assertEqual(self.arms()["on"]["held_findings"], {"by_class": {}, "rules": []})

    def test_a_held_finding_that_is_not_one_is_a_report_error_not_a_count_or_a_type_error(self):
        self.runs.mkdir()
        for bad in ([{}], [dict(held("rule", "P17"), rule=17)], "style", [None]):
            with self.subTest(bad=bad):
                self.store(RUN_ON, "lite-independent.1.json", {"findings": [], "held": bad, "calibrated": True})

                with self.assertRaises(trial_report.ReportError) as raised:
                    self.arms()

                self.assertIn(RUN_ON, str(raised.exception))

    def test_an_unreadable_independent_result_is_a_report_error_naming_the_run(self):
        self.runs.mkdir()
        self.store(RUN_ON, "lite-independent.1.json", "{not json")

        with self.assertRaises(trial_report.ReportError) as raised:
            self.arms()

        self.assertIn(RUN_ON, str(raised.exception))


class HeldFindingsTest(unittest.TestCase):
    def test_a_result_with_no_held_holds_none_and_a_list_of_findings_is_returned(self):
        self.assertEqual(held_findings.read({"verdict": "pass"}), [])
        self.assertEqual(held_findings.read({"held": [STYLE, RULE]}), [STYLE, RULE])

    def test_a_result_or_a_held_that_is_not_findings_is_a_value_error(self):
        for bad in ([], {"held": {}}, {"held": [{}]}, {"held": [dict(RULE, rule=17)]}, {"held": [dict(STYLE, **{"class": "nit"})]},
                    {"held": ["style"]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                held_findings.read(bad)

    def test_calibrated_is_true_only_for_a_stored_true(self):
        self.assertEqual([held_findings.calibrated(each) for each in ({"calibrated": True}, {"calibrated": False}, {}, {"calibrated": 1}, [])],
                         [True, False, False, False, False])


class CalibrationBodyTest(LedgerMaker, unittest.TestCase):
    """The pull request body names every finding the independent review held, from the stored results, whatever trial
    switch the run recorded."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.dict(os.environ, {"HOME": tmp.name})
        patch.start()
        self.addCleanup(patch.stop)
        self.use_home(Path(tmp.name))

    def delivery_with(self, trials, applied=True):
        """A deliver run recorded with `trials` and its direct child: the light result holds the style finding, the full
        one a `rule P17` finding and the style finding again."""
        root = engine_ledger.create_run(
            project="example/project", issue=7, procedure="deliver", procedures_dir=self.procedures,
            platform_revision="0" * 40, host="host-a", inputs={"holder": "host-a/x"}, now=NOW, token=next(self.token),
            root=self.home / ".agents" / "state" / "engine" / "runs", trials=trials)
        direct = self.run_of("direct", parent=root)
        self.call(root, direct)
        clean = {"verdict": "pass", "findings": [], "detail": "", "raw_summary": ""}
        self.visit(direct, "lite-independent", 1, "pass", dict(clean, held=[STYLE], calibrated=applied))
        self.visit(direct, "full-independent", 1, "pass", dict(clean, held=[RULE, STYLE], calibrated=applied))
        return "host-a/" + root.name

    def test_the_body_names_every_finding_the_independent_review_held_with_no_switch_set(self):
        holder = self.delivery_with(engine_trials.read({}))

        self.assertEqual(land_tally.review_held(holder), [STYLE, RULE])
        self.assertEqual(
            calibration_sentence(holder),
            "Review calibration: on; the independent review held 2 findings as not a fault, which started no fix round "
            "and stay stored with the run: important style: I1 src/b.py:4 the name is vague. class: style; "
            "important rule P17: I3 src/d.py:6 no test pins it. class: rule P17")
        self.assertEqual(calibration_sentence(None), "")

    def test_a_review_that_was_not_calibrated_is_not_named_on_the_pull_request(self):
        self.assertEqual(calibration_sentence(self.delivery_with(engine_trials.read({}), applied=False)), "")

    def test_a_run_that_recorded_the_retired_switch_gets_the_same_sentence(self):
        old = {**engine_trials.read({}), "review-calibration": True}

        self.assertEqual(calibration_sentence(self.delivery_with(old)),
                         calibration_sentence(self.delivery_with(engine_trials.read({}))))

    def test_a_held_list_that_is_not_findings_is_a_ledger_unreadable_tally_error(self):
        on = engine_trials.read({})
        for bad in ([{}], [dict(RULE, rule=17)], "style"):
            with self.subTest(bad=bad):
                holder = self.delivery_with(on)
                direct = land_tally.delivery_runs(holder)[1]
                self.visit(direct, "lite-independent", 2, "pass", {"verdict": "pass", "findings": [], "detail": "",
                                                                   "raw_summary": "", "held": bad, "calibrated": True})

                with self.assertRaises(land_tally.TallyError) as raised:
                    land_tally.review_held(holder)

                self.assertEqual(raised.exception.code, "ledger_unreadable")


GUARD_SOURCE = Path(__file__).resolve().parents[1] / "home/common/claude-code/lifecycle_guard.py"


class HeldSentenceTest(unittest.TestCase):
    """The held-findings sentence of the pull request body: inert issue citations and a hard byte budget."""

    def finding(self, summary):
        return dict(STYLE, summary=summary)

    def test_a_closing_phrase_quoted_by_a_held_finding_settles_no_issue_in_the_look_gate(self):
        spec = importlib.util.spec_from_file_location("lifecycle_guard_calibration", GUARD_SOURCE)
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        quote = ("the commit says Fixes #123, closes example/project#124 and resolves "
                 "https://github.com/example/project/issues/125")

        body = calibration_body.held_sentence([self.finding(quote)], 6000, landing.guard_safe)

        self.assertEqual(guard.look_issue_numbers("topic", quote, "example/project"), [123, 124, 125])  # the control
        self.assertEqual(guard.look_issue_numbers("topic", body, "example/project"), [])
        self.assertIn("Fixes # 123", body)

    def test_an_oversized_first_finding_is_cut_to_the_budget_and_the_rest_are_counted(self):
        found = [self.finding("x" * 9000 + "%"), self.finding("second"), self.finding("third")]

        body = calibration_body.held_sentence(found, 1000, landing.guard_safe)

        self.assertLessEqual(len(body.encode("utf-8")), 1000)
        self.assertTrue(body.endswith("and 2 more; the run's stored independent results list every one"), body)
        self.assertNotIn("second", body)

    def test_the_notice_is_inside_the_budget_when_a_later_finding_does_not_fit(self):
        found = [self.finding("a" * 300), self.finding("b" * 300), self.finding("c" * 300)]

        body = calibration_body.held_sentence(found, 900, landing.guard_safe)

        self.assertLessEqual(len(body.encode("utf-8")), 900)
        self.assertIn("; and 1 more;", body)
        self.assertNotIn("ccc", body)

    def test_findings_that_fit_are_all_shown_without_a_notice(self):
        body = calibration_body.held_sentence([self.finding("one"), self.finding("two")], 6000, landing.guard_safe)

        self.assertTrue(body.endswith("important style: one; important style: two"), body)
