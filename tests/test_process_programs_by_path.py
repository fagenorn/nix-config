"""No module under `python/` starts `ps`, `lsof` or `pgrep` by bare name or through `shutil.which` (#2576).

The claude-code package puts a procps `ps` first on PATH that misreads the state column, so every process reader runs the
constants of `agent_tools.system.process_programs`. The scan reads each module with ast and refuses a list or tuple argv
whose first element is one of the names, and a `which` of one of them; it checks itself against a planted module.

Proof. `test_no_module_under_python_runs_ps_lsof_or_pgrep_by_name` is the case that fails without the change: on `main`
it names the bare ps calls of `engine_stop.py`, `engine_strays.py`, `manager_check.py` and `host_readiness.py`. The other
two cases, `test_the_scan_refuses_a_planted_module_with_each_form` and
`test_the_scan_leaves_an_absolute_path_and_a_constant_alone`, are the scanner's own guards: the scanner lives in this file,
so they pass on `main` by design, and they keep the scan from going blind or from refusing a path.
"""

from __future__ import annotations

import ast
import unittest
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


def _is_name(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and node.value in NAMES


def offences(source: str) -> list[int]:
    """The lines of `source` that start `ps`, `lsof` or `pgrep` by bare name or look one up with `which`."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.List, ast.Tuple)) and node.elts and _is_name(node.elts[0]):
            found.append(node.lineno)
        elif isinstance(node, ast.Call) and node.args and _is_name(node.args[0]):
            function = node.func
            if (isinstance(function, ast.Attribute) and function.attr == "which") or (
                    isinstance(function, ast.Name) and function.id == "which"):
                found.append(node.lineno)
    return sorted(found)


class ProcessProgramsByPathTest(unittest.TestCase):
    def test_no_module_under_python_runs_ps_lsof_or_pgrep_by_name(self):
        modules = sorted(PYTHON_ROOT.rglob("*.py"))
        self.assertTrue(modules, "no module found under python/")
        found = [f"{path.relative_to(REPO_ROOT)}:{line}"
                 for path in modules for line in offences(path.read_text(encoding="utf-8"))]
        self.assertEqual(found, [], "these start ps, lsof or pgrep by name; use agent_tools.system.process_programs")

    def test_the_scan_refuses_a_planted_module_with_each_form(self):
        self.assertEqual(offences(PLANTED), PLANTED_LINES)

    def test_the_scan_leaves_an_absolute_path_and_a_constant_alone(self):
        source = 'import subprocess\nsubprocess.run(["/bin/ps", "-A"])\nsubprocess.run([PS, "-A"])\nwhich(name)\n'
        self.assertEqual(offences(source), [])


if __name__ == "__main__":
    unittest.main()
