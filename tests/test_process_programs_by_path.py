"""No module under `python/` starts `ps`, `lsof` or `pgrep` by bare name or through `shutil.which` (#2576).

The claude-code package puts a procps `ps` first on PATH that misreads the state column, so every process reader runs the
constants of `agent_tools.system.process_programs`. The scan reads each module with ast and refuses a list or tuple argv
whose first element is one of the names, and a `which` of one of them; it checks itself against a planted module.

Proof. `test_no_module_under_python_runs_ps_lsof_or_pgrep_by_name` is the case that fails without the change: on `main`
it names the bare ps calls of `engine_stop.py`, `engine_strays.py`, `manager_check.py` and `host_readiness.py`. The other
two cases, `test_the_scan_refuses_a_planted_module_with_each_form` and
`test_the_scan_leaves_an_absolute_path_and_a_constant_alone`, are the scanner's own guards: the scanner lives in this file,
so they pass on `main` by design, and they keep the scan from going blind or from refusing a path.

`test_no_test_module_skips_for_a_shell_that_cannot_see_or_signal_processes` (#2566) is the case that fails without the
removal of the sandbox skip: it reads the text of every module under `tests/` (this one excluded) and names each that
still carries a removed probe helper, the phrase of its skip reason or the old name of the suite runner's reason test
(`tests/test_suite_runner_results.py` now skips with a reason of its own: the runner knows no sandbox reason). It parses nothing.

`test_no_test_module_starts_ps_lsof_or_pgrep_by_bare_name` (#2566) is the case that fails without the switch of the two test
helpers to the system ps: it refuses the list or tuple argv form under `tests/` (this module excluded), and parses only the
modules whose text holds a quoted `ps`, `lsof` or `pgrep`, since every such argv holds one. It skips the `which` form because
`tests/test_engine_process_tables.py` asserts `shutil.which("ps")` to show that its fake ps stands first on PATH.

The case that must fail without the change is
`test_a_ps_first_on_path_that_drops_the_state_letter_leaves_a_sleeping_and_a_stopped_child_alive_and_a_zombie_dead` in
`tests/test_process_liveness.py`: a fake ps first on PATH drops the state letter, and `process_alive` still judges a sleeping
and a stopped child alive and a zombie dead. It fails on `main`, whose `tests/process_liveness.py` runs a bare `ps`, and
passes with the change. The process tests that read a state through `process_alive` (`tests/test_engine_slots.py`) or the
stub's system ps (`tests/fixtures/engine-session/claude_stub.py`) rely on that case.

The cases that pass on `main` and stay: each is "unskipped or switched to the system ps: a regression guard that must run in
every shell". #2576 already moved the engine onto `/bin/ps`, so on `main`, in the proof's shell, they run and pass; the change
removes their skips (the removed probe helpers) or points their helper at the system ps, and adds no engine behaviour. None
is weakened or dropped.
"""

from __future__ import annotations

import ast
import re
import unittest
import warnings
from pathlib import Path

TIER = "fast"

REPO_ROOT = Path(__file__).resolve().parents[1]
PYTHON_ROOT = REPO_ROOT / "python"
NAMES = frozenset({"ps", "lsof", "pgrep"})

PLANTED = '''
import shutil
import subprocess

subprocess.run(["ps", "-A"])
subprocess.run(("lsof", "-p", "1"))
subprocess.run(["pgrep", "-f", "x"])
shutil.which("ps")
which("lsof")
shutil.which("pgrep", path="/bin")
'''
PLANTED_LINES = [5, 6, 7, 8, 9, 10]

TESTS_ROOT = REPO_ROOT / "tests"
QUOTED_NAME = re.compile(r"""(['"])(?:ps|lsof|pgrep)\1""")
REMOVED_PROBE_TEXT = re.compile(r"\b(?:require_process_visibility|require_process_tables|processes_visible|"
                                r"process_tables_answer)\b|cannot see or signal processes|shell_cannot_see_processes")


def _is_name(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and node.value in NAMES


def argv_lines(source: str) -> list[int]:
    """The lines of `source` with a list or tuple argv that starts `ps`, `lsof` or `pgrep` by bare name."""
    return sorted(node.lineno for node in ast.walk(ast.parse(source))
                  if isinstance(node, (ast.List, ast.Tuple)) and node.elts and _is_name(node.elts[0]))


def which_lines(source: str) -> list[int]:
    """The lines of `source` that look `ps`, `lsof` or `pgrep` up with `which`."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and node.args and _is_name(node.args[0]):
            function = node.func
            if (isinstance(function, ast.Attribute) and function.attr == "which") or (
                    isinstance(function, ast.Name) and function.id == "which"):
                found.append(node.lineno)
    return sorted(found)


def offences(source: str) -> list[int]:
    """The lines of `source` that start `ps`, `lsof` or `pgrep` by bare name or look one up with `which`."""
    return sorted(argv_lines(source) + which_lines(source))


class ProcessProgramsByPathTest(unittest.TestCase):
    def test_no_module_under_python_runs_ps_lsof_or_pgrep_by_name(self):
        modules = sorted(PYTHON_ROOT.rglob("*.py"))
        self.assertTrue(modules, "no module found under python/")
        found = [f"{path.relative_to(REPO_ROOT)}:{line}"
                 for path in modules for line in offences(path.read_text(encoding="utf-8"))]
        self.assertEqual(found, [], "these start ps, lsof or pgrep by name; use agent_tools.system.process_programs")

    def test_no_test_module_skips_for_a_shell_that_cannot_see_or_signal_processes(self):
        modules = sorted(path for path in TESTS_ROOT.rglob("*.py") if path != Path(__file__).resolve())
        self.assertTrue(modules, "no module found under tests/")
        found = [f"{path.relative_to(REPO_ROOT)}: {hit.group(0)}" for path in modules
                 for hit in REMOVED_PROBE_TEXT.finditer(path.read_text(encoding="utf-8"))]
        self.assertEqual(found, [], "a test reads a process state through process_alive and never skips for a shell")

    def test_no_test_module_starts_ps_lsof_or_pgrep_by_bare_name(self):
        modules = sorted(path for path in TESTS_ROOT.rglob("*.py") if path != Path(__file__).resolve())
        self.assertTrue(modules, "no module found under tests/")
        found = []
        for path in modules:
            text = path.read_text(encoding="utf-8")
            if not QUOTED_NAME.search(text):  # every counted argv holds such a literal, so the rest cannot offend
                continue
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                found.extend(f"{path.relative_to(REPO_ROOT)}:{line}" for line in argv_lines(text))
        self.assertEqual(found, [], "these start ps, lsof or pgrep by name; use the system ps (ADR-system-008)")

    def test_the_scan_refuses_a_planted_module_with_each_form(self):
        self.assertEqual(offences(PLANTED), PLANTED_LINES)
        self.assertEqual(argv_lines(PLANTED), [5, 6, 7])
        self.assertEqual(which_lines(PLANTED), [8, 9, 10])

    def test_the_scan_leaves_an_absolute_path_and_a_constant_alone(self):
        source = 'import subprocess\nsubprocess.run(["/bin/ps", "-A"])\nsubprocess.run([PS, "-A"])\nwhich(name)\n'
        self.assertEqual(offences(source), [])


if __name__ == "__main__":
    unittest.main()
