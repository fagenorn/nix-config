"""The registry of fixed size, length and count rules (`agent_tools.delivery.size_rules`).

The registry is checked against the source it describes: every cap constant of the lint
modules the conformance check runs and of the engine-check modules, and every reporting
never-rise enforcer, must have an entry, so a cap or enforcer cannot change unlisted.
"""

import ast
import importlib
import json
import re
import unittest
from pathlib import Path

from agent_tools.delivery import rule_ids, size_lint, size_rules
from agent_tools.delivery.never_rise import Snapshot, Violation
from agent_tools.delivery.size_rules import SizeRule
from agent_tools.project_contract import conformance_checks

TIER = "fast"

PACKAGE = Path(__file__).resolve().parents[1] / "python/agent_tools"
BAR = Path(__file__).resolve().parents[1] / "home/common/agent-skills/standards/the-bar.md"
CAP_WORDS = {"MAX", "BUDGET", "BUDGETS", "CAP", "LIMIT", "LINES", "CHARS"}
CAP_TABLES = {"CONSOLE_PAGES"}
ENGINE_MODULES = ("size_caps", "procedure_check")


def module_path(name: str) -> Path:
    for directory in (PACKAGE / "delivery", PACKAGE):
        if (directory / f"{name}.py").is_file():
            return directory / f"{name}.py"
    raise AssertionError(f"no module {name}")


def tree_of(name: str) -> ast.Module:
    return ast.parse(module_path(name).read_text(encoding="utf-8"))


def constants(name: str) -> dict[str, ast.expr]:
    """The module-level upper-case assignments of the module `name`."""
    found = {}
    for node in tree_of(name).body:
        target = node.targets[0] if isinstance(node, ast.Assign) else getattr(node, "target", None)
        if isinstance(target, ast.Name) and target.id.isupper() and node.value is not None:
            found[target.id] = node.value
    return found


def holds_number(value: ast.expr) -> bool:
    if isinstance(value, ast.Call) and ast.unparse(value.func).startswith("re."):
        return False
    return any(isinstance(node, ast.Constant) and type(node.value) in (int, float)
               for node in ast.walk(value))


def lint_modules() -> set[str]:
    """The `*_lint` modules the conformance checks import, and those they import in turn."""
    pending, seen = ["conformance_checks"], set()
    root = PACKAGE / "project_contract" / "conformance_checks.py"
    while pending:
        name = pending.pop()
        path = root if name == "conformance_checks" else module_path(name)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module in ("agent_tools", "agent_tools.delivery"):
                for alias in node.names:
                    if alias.name.endswith("_lint") and alias.name not in seen:
                        seen.add(alias.name)
                        pending.append(alias.name)
    return seen


def cap_constants() -> set[str]:
    found = set()
    for name in lint_modules():
        for constant, value in constants(name).items():
            if (set(constant.split("_")) & CAP_WORDS or constant in CAP_TABLES) and holds_number(value):
                found.add(f"{name}.{constant}")
    for name in ENGINE_MODULES:
        found |= {f"{name}.{constant}" for constant, value in constants(name).items()
                  if holds_number(value) and not constant.endswith("_RE")}
    return found


class SizeRulesTest(unittest.TestCase):
    def test_every_cap_in_conformance_and_engine_check_is_listed(self):
        listed = {rule.constant for rule in size_rules.RULES}
        enforcers = conformance_checks.never_rise_enforcers({"bindings": {}})
        reporting = {e.rule for e in enforcers if e.reports or e.reports_kinds}
        enforced = {rule.enforcer for rule in size_rules.RULES}
        self.assertEqual(sorted(cap_constants() - listed), [])
        self.assertEqual(sorted(reporting - enforced), [])
        self.assertEqual(size_rules.problems(size_rules.RULES), [])

    def test_the_scan_finds_the_caps_it_is_meant_to_find(self):
        found = cap_constants()
        self.assertLessEqual(
            {"size_lint.BUDGET", "comment_lint.MAX_BLOCK_LINES", "record_lint.RECORD_BYTES_CAP",
             "skill_lint.BODY_MAX_LINES", "size_caps.PACKAGE_LINES", "size_caps.PROMPT_BYTES"},
            found)
        self.assertNotIn("record_lint.MIGRATION_BLANK_BYTES", found)

    def test_every_listed_constant_exists_with_a_number(self):
        for rule in size_rules.RULES:
            if rule.constant is None:
                continue
            with self.subTest(constant=rule.constant):
                module, name = rule.constant.split(".")
                self.assertTrue(holds_number(constants(module)[name]))
                owner = (f"agent_tools.delivery.{module}" if module_path(module).parent.name == "delivery"
                         else f"agent_tools.{module}")
                self.assertTrue(hasattr(importlib.import_module(owner), name))

    def test_every_listed_rule_is_a_rule_of_the_bar(self):
        bar = set(rule_ids.sections(BAR.read_text(encoding="utf-8")))
        self.assertEqual(sorted(bar), sorted(f"B{n}" for n in range(1, 27) if n != 8),
                         "the bar keeps 25 rules, B8 retired")
        for rule in size_rules.RULES:
            if rule.rule is not None:
                with self.subTest(rule=rule.rule):
                    self.assertIn(rule.rule, bar)

    def test_the_registry_refuses_what_it_must_refuse(self):
        good = SizeRule("B17", "size_lint.BUDGET", "lines", "never-rise", "B17", "report", "why")
        bad = {
            "a contract with no reason": SizeRule(
                "B25", "instruction_surface_lint.BUDGETS", "bytes", "never-rise", "B25", "contract", " "),
            "a transitional rule": SizeRule(
                "B17", "size_lint.BUDGET", "lines", "never-rise", "B17", "transitional", "why"),
            "an unknown treatment": SizeRule("B17", "size_lint.BUDGET", "lines", "x", "B17", "fail", "why"),
            "a constant listed twice": good,
        }
        self.assertEqual(size_rules.problems((good,)), [])
        for name, rule in bad.items():
            with self.subTest(name):
                entries = (good, rule) if rule is good else (rule,)
                self.assertNotEqual(size_rules.problems(entries), [])
        engine = SizeRule(None, "size_caps.CORE_LINES", "lines", "engine check", "size_caps", "transitional", "why")
        self.assertNotEqual(size_rules.problems((engine,)), [])

    def test_the_contracts_name_their_reason(self):
        contracts = [rule for rule in size_rules.RULES if rule.treatment == "contract"]
        self.assertEqual({rule.constant for rule in contracts},
                         {"instruction_surface_lint.BUDGETS", "skill_lint.DESCRIPTION_MAX_CHARS"})
        for rule in contracts:
            self.assertTrue(re.search(r"\w", rule.reason), rule.constant)

    def test_the_engine_check_caps_report(self):
        engine = [rule for rule in size_rules.RULES if (rule.constant or "").split(".")[0] in ENGINE_MODULES]
        self.assertEqual(len(engine), 6)
        for rule in engine:
            self.assertEqual(rule.treatment, "report", rule.constant)


class SizeLintTest(unittest.TestCase):
    CONTRACT = ".agents/project.json"
    LONG = size_lint.BUDGET + 1

    def snapshot(self, declared):
        contract = {"bindings": {"workflow": {"tests": {"paths": ["tests/test_*.py"]}} if declared else {}}}
        counts = {"tests/test_big.py": self.LONG, "src/big.py": self.LONG}
        return Snapshot("a" * 40, counts, contents={self.CONTRACT: json.dumps(contract).encode()})

    def test_a_declared_test_file_over_the_line_budget_reports_no_finding_and_a_source_file_still_does(self):
        self.assertEqual(size_lint.find(self.snapshot(True)), [Violation("B17", "src/big.py", self.LONG)])
        self.assertEqual([v.path for v in size_lint.find(self.snapshot(False))],
                         ["src/big.py", "tests/test_big.py"])


if __name__ == "__main__":
    unittest.main()
