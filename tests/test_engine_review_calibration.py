"""The review-calibration trial (#2484) on the engine's tallies: with the switch on, only an important fault in the
independent review's findings starts a fix round. Pure calls: the calibration step, the switch reading and the graders."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.delivery import engine_ledger, engine_rounds, engine_trials, independent_review
from agent_tools.delivery.engine_commands import PLATFORM_MODULES, CommandTable
from agent_tools.delivery.engine_graders import GRADERS
from tests.engine_procedure_copies import PROCEDURES
from tests.guard_policy_world import install_platform_manifest_in_environ

setUpModule = install_platform_manifest_in_environ

TIER = "fast"

CRITERIA = [{"id": "AC1", "text": "t", "kind": "code", "result": "r"}]
GRADED = [{"id": "AC1", "met": True, "evidence": "ran it"}]
STYLE = {"class": "style", "failing_input": "", "file": "src/b.py:4", "rule": "",
         "severity": "important", "summary": "I1 src/b.py:4 the name is vague. class: style"}
FAULT = {"class": "fault", "failing_input": "", "file": "src/c.py:5", "rule": "",
         "severity": "important", "summary": "I2 src/c.py:5 add() drops the carry. class: fault"}
TALLIES = (("direct-lite-tally", "lite"), ("direct-full-tally", "full"))


def independent(findings, switch):
    """The stand-in independent result of a run recorded with `switch` on ('' for none): calibrated as the command does,
    the verdict read from the findings that remain."""
    trials = engine_trials.read({engine_trials.ENV: switch})
    kept, _ = independent_review.calibrate(findings, trials)
    return {"verdict": "findings" if any(f["severity"] != "minor" for f in kept) else "pass", "findings": kept}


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
