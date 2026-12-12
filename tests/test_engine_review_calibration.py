"""The review-calibration trial (#2484) on the engine's tallies: with the switch on, only an important fault in the
independent review's findings starts a fix round. Pure calls: the calibration step, the switch reading and the graders."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.delivery import (calibration_body, engine, engine_housekeeping, engine_ledger, engine_rounds,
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


def independent(findings, switch):
    """The independent result of a run recorded with `switch` on ('' for none), as the command's production
    disposition of one slice's findings builds it."""
    trials = engine_trials.read({engine_trials.ENV: switch})
    answer = independent_review.disposition("base", "head", None, [None], [findings], trials)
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
    def test_with_the_switch_on_only_an_important_fault_starts_a_fix_round_in_the_light_and_full_tallies(self):
        on, off = "review-calibration", ""
        for tally, prefix in TALLIES:
            with self.subTest(tally=tally):
                both_on = independent([STYLE, FAULT], on)
                self.assertEqual(grade(tally, prefix, both_on), "findings")
                self.assertEqual(both_on["findings"], [FAULT])
                self.assertEqual(grade(tally, prefix, independent([STYLE], on)), "clean")
                self.assertEqual(grade(tally, prefix, independent([RULE], on)), "clean")
                self.assertEqual(grade(tally, prefix, independent([RULE], off)), "findings")
                self.assertEqual(grade(tally, prefix, independent([STYLE], off)), "findings")
                both_off = independent([STYLE, FAULT], off)
                self.assertEqual(grade(tally, prefix, both_off), "findings")
                self.assertEqual(both_off["findings"], [STYLE, FAULT])


def step_in(procedure, step):
    document = json.loads((PROCEDURES / f"{procedure}.json").read_text(encoding="utf-8"))
    return next(item["in"] for item in document["steps"] if item["id"] == step)


class CalibrationWiringTest(unittest.TestCase):
    """The switches a run recorded reach the independent review steps of the direct procedure only, through the run's
    ledger input `trials`, and so the command's `--trials`."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="calibration-wiring-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def start(self, procedure, trials):
        return engine_ledger.create_run(
            project="project", issue=7, procedure=procedure, procedures_dir=PROCEDURES, platform_revision="revision",
            host="host", inputs={}, now=datetime(2026, 12, 2, tzinfo=timezone.utc), token="abcd", root=self.root,
            trials=trials)

    def invocation(self, run, procedure, step):
        document = json.loads((PROCEDURES / f"{procedure}.json").read_text(encoding="utf-8"))
        inputs = engine_rounds.run_inputs(run, document, {})
        args = [(path, inputs[path.split(".", 1)[1]] if path.startswith("run.") and path.split(".", 1)[1] in inputs
                 else "x") for path in step_in(procedure, step)]
        return CommandTable(PLATFORM_MODULES, {}, "/root").invocation("independent-review", "code", args)

    @staticmethod
    def flags(invocation):
        """Each flag the command receives with its word: on the command line, or on standard input for a word the
        shell would read (`--stdin-args`), as the independent-review command expands them."""
        argv = invocation.argv
        words = {argv[i]: argv[i + 1] for i, word in enumerate(argv) if word.startswith("--") and i + 1 < len(argv)}
        words.update(dict(json.loads(invocation.stdin)) if invocation.stdin else {})
        return words

    def test_every_direct_independent_review_step_is_given_the_switches_its_run_recorded(self):
        on = engine_trials.read({engine_trials.ENV: "review-calibration"})
        direct = json.loads((PROCEDURES / "direct.json").read_text(encoding="utf-8"))
        run = self.start("direct", on)
        self.assertEqual(engine_rounds.run_inputs(run, direct, {})["trials"], on)
        for step in ("lite-independent", "full-independent"):
            with self.subTest(step=step):
                self.assertIn("run.trials", step_in("direct", step))
                flags = self.flags(self.invocation(run, "direct", step))
                self.assertEqual(flags["--trials"], json.dumps(on, sort_keys=True, separators=(",", ":")))

    def test_a_run_with_no_record_reads_every_switch_off(self):
        direct = json.loads((PROCEDURES / "direct.json").read_text(encoding="utf-8"))
        run = self.start("direct", None)
        self.assertEqual(engine_rounds.run_inputs(run, direct, {})["trials"], engine_trials.read({}))

    def test_the_outline_build_independent_steps_are_given_no_switches(self):
        run = self.start("outline-build", engine_trials.read({engine_trials.ENV: "review-calibration"}))
        for step in ("lite-independent", "full-independent"):
            with self.subTest(step=step):
                self.assertNotIn("run.trials", step_in("outline-build", step))
                self.assertNotIn("--trials", self.flags(self.invocation(run, "outline-build", step)))


SWITCH = "review-calibration"
RUN_ON, RUN_ON_2, RUN_OFF = "301-20261201T000000Z-aaaa", "302-20261201T010000Z-bbbb", "303-20261201T020000Z-cccc"


def calibration_sentence(holder):
    return calibration_body.sentence(holder, landing.FINDINGS_BYTES, landing.guard_safe)


def held(klass, rule=""):
    return {"class": klass, "failing_input": "", "file": "src/a.py:1", "rule": rule, "severity": "important",
            "summary": f"a {klass} finding"}


def history_line(run, issue, trials, calibrated=None):
    line = {"format": 1, "run": run, "project": "example/engine", "issue": issue, "end": "done", "need": None,
            "ended": "2026-12-09T10:00:00Z", "steps": [], "trials": trials}
    return line if calibrated is None else {**line, "calibrated": calibrated}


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

    def arms(self, calibrated=None):
        """The report over three issues; `calibrated` maps a run to the `calibrated` member its history line carries."""
        history = self.root / "history.jsonl"
        on, off = engine_trials.read({engine_trials.ENV: SWITCH}), engine_trials.read({})
        history.write_text("".join(json.dumps(history_line(run, issue, trials, (calibrated or {}).get(run))) + "\n"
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

    def test_an_issue_whose_review_did_not_apply_the_switch_is_a_control_issue_not_a_calibrated_one(self):
        self.runs.mkdir()
        self.store(RUN_ON, "lite-independent.1.json", {"findings": [], "held": [], "calibrated": False})
        self.store(RUN_ON_2, "lite-independent.1.json", {"findings": [], "held": [], "calibrated": True})

        found = self.arms()

        self.assertEqual((found["on"]["issues"], found["off"]["issues"]), (1, 2))

    def test_a_control_issue_stays_in_the_control_arm_after_housekeeping_swept_its_results(self):
        self.runs.mkdir()   # no run directory: swept, so only the history line says whether the switch reached the review

        kept = self.arms({RUN_ON: False, RUN_ON_2: True})

        self.assertEqual((kept["on"]["issues"], kept["off"]["issues"]), (1, 2))

    def test_an_issue_with_no_stored_independent_result_keeps_the_arm_its_record_names(self):
        self.runs.mkdir()

        found = self.arms()

        self.assertEqual((found["on"]["issues"], found["off"]["issues"]), (2, 1))

    def test_an_unreadable_independent_result_is_a_report_error_naming_the_run(self):
        self.runs.mkdir()
        self.store(RUN_ON, "lite-independent.1.json", "{not json")

        with self.assertRaises(trial_report.ReportError) as raised:
            self.arms()

        self.assertIn(RUN_ON, str(raised.exception))


class CalibratedRecordTest(unittest.TestCase):
    """The history line keeps whether the switch reached a review, as the run directory that says so is swept."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="calibrated-record-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.run = engine_ledger.create_run(
            project="example/engine", issue=301, procedure="direct", procedures_dir=engine.PROCEDURES_DIR,
            platform_revision="rev", host="host", inputs={}, now=NOW, root=self.root / "runs",
            trials=engine_trials.read({engine_trials.ENV: SWITCH}))
        engine_ledger.append_event(self.run, {"event": "run_done", "at": "2026-12-09T11:00:00Z"})

    def store(self, name, content):
        (self.run / "results").mkdir(exist_ok=True)
        (self.run / "results" / name).write_text(json.dumps(content), encoding="utf-8")

    def lines(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.root / "home")}):
            engine_housekeeping.record_history(self.run, lambda: NOW)
            return [json.loads(each) for each in engine_housekeeping.history_path().read_text().splitlines()]

    def test_a_run_whose_independent_review_was_calibrated_records_it_and_one_that_was_not_records_the_opposite(self):
        self.store("lite-independent.1.json", {"findings": [], "held": [], "calibrated": True})
        self.assertEqual(self.lines()[0]["calibrated"], True)
        shutil.rmtree(self.root / "home")
        self.store("lite-independent.1.json", {"findings": [], "held": []})   # an outline-build review: no marker
        self.assertEqual(self.lines()[0]["calibrated"], False)

    def test_a_run_with_no_independent_result_records_nothing_and_the_sweeps_late_line_records_the_same(self):
        self.assertNotIn("calibrated", self.lines()[0])
        self.store("lite-independent.1.json", {"findings": [], "held": [], "calibrated": True})
        history = self.root / "late.jsonl"

        engine_housekeeping._record_end(self.run, history, NOW)

        self.assertEqual(json.loads(history.read_text())["calibrated"], True)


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
    """The pull request body names the switch and every finding the independent review held, from the stored results."""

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

    def test_the_body_names_the_switch_and_every_finding_the_independent_review_held(self):
        on = engine_trials.read({engine_trials.ENV: SWITCH})
        holder = self.delivery_with(on)

        self.assertEqual(land_tally.review_held(holder), [STYLE, RULE])
        self.assertEqual(
            calibration_sentence(holder),
            "Review calibration: on; the independent review held 2 findings as not a fault, which started no fix round "
            "and stay stored with the run: important style: I1 src/b.py:4 the name is vague. class: style; "
            "important rule P17: I3 src/d.py:6 no test pins it. class: rule P17")
        self.assertEqual(calibration_sentence(self.delivery_with(engine_trials.read({}))), "")
        self.assertEqual(calibration_sentence(None), "")

    def test_a_switch_the_review_did_not_apply_is_not_named_on_the_pull_request(self):
        on = engine_trials.read({engine_trials.ENV: SWITCH})

        self.assertEqual(calibration_sentence(self.delivery_with(on, applied=False)), "")

    def test_a_held_list_that_is_not_findings_is_a_ledger_unreadable_tally_error(self):
        on = engine_trials.read({engine_trials.ENV: SWITCH})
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
