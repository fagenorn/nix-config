"""Tests for `agent_tools.project_contract.command_parameters`: the typed parameters a contract command declares."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

from agent_tools.project_contract.command_parameters import (
    compile_pattern, declaration_violations, is_argument, pattern_matches, refusal)

TIER = "fast"

REPO_ROOT = Path(__file__).resolve().parents[1]
CHOICE = {"name": "query", "kind": "choice",
          "values": ["relay-outcomes", "balance-capture"]}
HOURS = {"name": "hours", "kind": "integer", "min": 1, "max": 168}
DAY = {"name": "day", "kind": "pattern", "pattern": "[0-9]{1,8}"}


class RefusalTest(unittest.TestCase):
    def test_refusal_accepts_a_declared_choice_an_in_range_integer_and_a_matching_pattern(self):
        slug = {"name": "slug", "kind": "pattern", "pattern": "[a-z]{1,20}-[0-9]?"}
        self.assertIsNone(refusal(CHOICE, "relay-outcomes"))
        self.assertIsNone(refusal(HOURS, "1"))
        self.assertIsNone(refusal(HOURS, "168"))
        self.assertIsNone(refusal(DAY, "20261206"))
        self.assertIsNone(refusal(slug, "relay-7"))

    def test_refusal_names_why_for_each_kind(self):
        for parameter, value in (
                (CHOICE, "unknown-query"), (HOURS, "0"), (HOURS, "169"),
                (HOURS, "024"), (HOURS, "24h"), (HOURS, "-1"),
                (DAY, "12a"), (DAY, "123456789")):
            with self.subTest(kind=parameter["kind"], value=value):
                reason = refusal(parameter, value)
                self.assertIsInstance(reason, str)
                self.assertTrue(reason)

    def test_the_word_rule_applies_under_every_kind(self):
        for parameter, value in (
                ({"name": "opt", "kind": "pattern", "pattern": "-[a-z-]{1,8}"},
                 "--flag"),
                ({"name": "none", "kind": "pattern", "pattern": "[a]?"}, "")):
            with self.subTest(value=value):
                atoms = compile_pattern(parameter["pattern"])
                self.assertTrue(pattern_matches(atoms, value))
                self.assertIsInstance(refusal(parameter, value), str)
        for value in ("a b", "x;id", "$(id)", "a=b", "--flag", ""):
            with self.subTest(word=value):
                self.assertFalse(is_argument(value))
        self.assertTrue(is_argument("relay-outcomes"))
        self.assertTrue(is_argument("24"))
        self.assertFalse(is_argument(24))

    def test_a_quantifier_bound_of_thousands_of_digits_is_refused_without_being_converted(self):
        huge = {"name": "q", "kind": "pattern", "pattern": "[a-z]{1," + "9" * 4301 + "}"}
        self.assertIsNone(compile_pattern(huge["pattern"]))
        self.assertEqual([found[0] for found in declaration_violations([huge], "/p")], ["/p/0/pattern"])

    def test_a_valid_declaration_has_no_violation(self):
        self.assertEqual(declaration_violations([CHOICE, HOURS, DAY], "/p"), [])

    def test_a_near_miss_of_the_largest_pattern_is_refused_within_its_bound(self):
        near = {"name": "near", "kind": "pattern",
                "pattern": "[a]{0,8}" * 15 + "b"}
        self.assertEqual(declaration_violations([near], "/p"), [])
        code = (
            "from agent_tools.project_contract.command_parameters import refusal\n"
            f"P = {near!r}\n"
            "print(repr(refusal(P, 'a' * 127)))\n")
        done = subprocess.run(
            [sys.executable, "-c", code],
            env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "python")},
            capture_output=True, text=True, timeout=10, cwd=REPO_ROOT)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertRegex(done.stdout.strip(), r"^'.*'$")


if __name__ == "__main__":
    unittest.main()
