"""With CONSOLE_REQUIRE_CHROMIUM set, a console browser test fails, never skips, when playwright is missing (#2586).

Run: just agent-workflow-tests
"""
import ast
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import browser_tier

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "integration"  # it runs a console test file in a child process

REPO_ROOT = Path(__file__).resolve().parents[1]
TESTS = REPO_ROOT / "tests"
BROWSER_FILE = "tests.test_console_goal_box"
BROWSER_CLASS = "GoalRefusalChromiumTest"


def own_nodes(function: ast.AST):
    """The nodes of a function's own body, leaving out the functions defined inside it."""
    todo = list(ast.iter_child_nodes(function))
    while todo:
        node = todo.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            todo.extend(ast.iter_child_nodes(node))


def called_name(node: ast.Call):
    func = node.func
    return func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)


def unguarded_playwright_functions(tree: ast.AST) -> list:
    """Names of the functions that import playwright with no `chromium_or_skip` call before it.

    A function is guarded when it calls the helper above its first playwright import, or when every
    function that calls it does so below a helper call of its own.
    """
    functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    first_call = {}
    for fn in functions:
        calls = sorted(((n.lineno, called_name(n)) for n in own_nodes(fn) if isinstance(n, ast.Call)), key=lambda call: call[0])
        first_call[fn] = calls

    def helper_line(fn):
        return min((line for line, name in first_call[fn] if name == "chromium_or_skip"), default=None)

    def guarded(fn, seen=()) -> bool:
        imports = [n.lineno for n in own_nodes(fn) if isinstance(n, (ast.Import, ast.ImportFrom))
                   and n.lineno and _is_playwright(n)]
        if not imports or (helper_line(fn) or 10 ** 9) < min(imports):
            return True
        return False

    def reached_guarded(fn, seen=()) -> bool:
        if guarded(fn):
            return True
        callers = [(g, line) for g in functions if g is not fn and g not in seen
                   for line, name in first_call[g] if name == fn.name]
        return bool(callers) and all(
            (helper_line(g) or 10 ** 9) < line or reached_guarded(g, seen + (fn,)) for g, line in callers)

    bad = [fn.name for fn in functions if not reached_guarded(fn)]
    module_level = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom)) and _is_playwright(n)]
    return bad + ["<module>"] * len(module_level)


def _is_playwright(node) -> bool:
    if isinstance(node, ast.ImportFrom):
        return (node.module or "").split(".")[0] == "playwright"
    return any(a.name.split(".")[0] == "playwright" for a in node.names)


class BrowserRequiredTest(unittest.TestCase):
    def test_a_browser_file_fails_every_browser_test_when_playwright_is_unimportable_and_chromium_is_required(self):
        with tempfile.TemporaryDirectory() as shim:
            package = Path(shim) / "playwright"
            package.mkdir()
            (package / "__init__.py").write_text('raise ImportError("playwright is hidden by the test")\n')
            env = {**os.environ, "CONSOLE_REQUIRE_CHROMIUM": "1",
                   "PYTHONPATH": os.pathsep.join([shim, str(REPO_ROOT / "python")])}
            run = subprocess.run([sys.executable, "-B", "-m", "unittest", "-v", BROWSER_FILE],
                                 cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=300)
        report = run.stderr
        failed = re.findall(r"^FAIL: (\S+) \(" + re.escape(BROWSER_FILE) + r"\.(\w+)\.", report, re.M)
        refused = re.findall(r"^AssertionError: playwright is not installed$", report, re.M)
        self.assertEqual(run.returncode, 1, report)
        self.assertEqual({cls for _, cls in failed}, {"GoalRefusalChromiumTest", "GoalPlaceChromiumTest"}, report)
        self.assertEqual(len(refused), len(failed), report)
        self.assertRegex(report, rf"FAILED \(failures={len(failed)}\)\n")
        self.assertNotIn("skipped", report.rsplit("\nRan ", 1)[1])

    def test_every_console_test_file_that_imports_playwright_calls_the_helper_first(self):
        browser = []
        for path in sorted(TESTS.glob("test_console_*.py")):
            tree = ast.parse(path.read_text())
            if any(_is_playwright(n) for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))):
                browser.append((path, tree))
        self.assertGreaterEqual(len(browser), 10)
        self.assertLessEqual({f"tests/{path.name}" for path, _ in browser}, set(browser_tier.files(REPO_ROOT)),
                             "the browser tier must run every console file that imports playwright")
        for path, tree in browser:
            with self.subTest(path.name):
                self.assertEqual(unguarded_playwright_functions(tree), [])


if __name__ == "__main__":
    unittest.main()
