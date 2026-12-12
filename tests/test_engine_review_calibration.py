"""The review-calibration trial (#2484) on the engine's tallies: with the switch on, only an important fault in the
independent review's findings starts a fix round. Pure calls: the calibration step, the switch reading and the graders."""

from __future__ import annotations

import unittest

from agent_tools.delivery import engine_trials, independent_review
from agent_tools.delivery.engine_graders import GRADERS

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
