"""No browser test waits on a bare expression string (issue 2641).

Playwright runs the text of `page.wait_for_function` with `globalThis.eval` inside the
page. The first poll runs synchronously inside Playwright's protocol call, where Chromium
allows eval; later polls run on `requestAnimationFrame`, where the console's CSP
(`script-src 'unsafe-inline'`, no `'unsafe-eval'`) applies. When the text evaluates to a
function, Playwright caches that function, so only the first, allowed poll evaluates text.
A bare expression is evaluated again on every poll, so it fails with `EvalError` whenever
the awaited state is not already true at the first check: the desk rows wait failed
whenever the seven rows were not drawn by then.

`bare_waits` reads every `wait_for_function` call in Python source and names `path:line`
for each whose expression is not function text. It fails closed: an argument it cannot
read (a computed one) is refused too.

The function predicate is safe only because the first poll is synchronous. If a
Playwright upgrade moves it into `requestAnimationFrame`, function waits fail under the
console CSP as well; the way out then is a locator wait, `expect(locator).to_have_count`,
which evaluates no text (it raises AssertionError, not the TimeoutError the browser tier
retries, so `browser_tier` needs to retry it too).
"""

from __future__ import annotations

import ast
import re
import unittest
import warnings
from pathlib import Path

TIER = "fast"

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent

WAIT = "wait_for_function"
PLAIN_NAME = re.compile(r"[A-Za-z_$][\w$]*")
ARROW = re.compile(r"\s*=>")


def closing_paren(text: str) -> int:
    """The index of the `)` that closes the `(` at index 0 of `text`, or -1 when it never closes."""
    depth = 0
    for index, char in enumerate(text):
        depth += (char == "(") - (char == ")")
        if depth == 0:
            return index
    return -1


def is_function_text(text: str) -> bool:
    """Whether `text` starts as a JavaScript function: `function`, `async`, `(params) =>` or `name =>`."""
    text = text.strip()
    if re.match(r"function\b", text):
        return True
    if re.match(r"async\b", text):
        text = text[len("async") :].lstrip()
        if re.match(r"function\b", text):
            return True
    if text.startswith("("):
        end = closing_paren(text)
        return end != -1 and ARROW.match(text, end + 1) is not None
    name = PLAIN_NAME.match(text)
    return name is not None and ARROW.match(text, name.end()) is not None


def literal_text(node: ast.expr, constants: dict[str, str]) -> str | None:
    """The text a wait argument starts with: a string, an f-string's leading text, a constant's value, else None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        leading = ""
        for part in node.values:
            if not (isinstance(part, ast.Constant) and isinstance(part.value, str)):
                break
            leading += part.value
        return leading
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    return None


def module_constants(tree: ast.Module) -> dict[str, str]:
    """The module-level names bound to a string literal."""
    constants: dict[str, str] = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            target, value = statement.targets[0], statement.value
        elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
            target, value = statement.target, statement.value
        else:
            continue
        if isinstance(target, ast.Name) and isinstance(value, ast.Constant) and isinstance(value.value, str):
            constants[target.id] = value.value
    return constants


def wait_expression(call: ast.Call) -> ast.expr | None:
    """The expression argument of a wait call (first positional or `expression=`), None when it is not plainly given."""
    if call.args and not isinstance(call.args[0], ast.Starred):
        return call.args[0]
    for keyword in call.keywords:
        if keyword.arg == "expression":
            return keyword.value
    return None


def bare_waits(text: str, path: str) -> list[str]:
    """`path:line` of each `wait_for_function` call in `text` whose expression is not function text."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        tree = ast.parse(text, filename=path)
    constants = module_constants(tree)
    refused = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == WAIT):
            continue
        expression = wait_expression(node)
        source = None if expression is None else literal_text(expression, constants)
        if source is None or not is_function_text(source):
            refused.append(f"{path}:{node.lineno}")
    return sorted(refused, key=lambda reference: int(reference.rsplit(":", 1)[1]))


PLANTED = '''\
BARE = "document.title === 'x'"
ARROW = "() => document.title === 'x'"


def waits(page, count, build):
    page.wait_for_function("document.title === 'x'")
    page.wait_for_function(f"document.querySelectorAll('li').length === {count}")
    page.wait_for_function(expression="document.title === 'x'")
    page.wait_for_function(BARE)
    page.wait_for_function(build(count))
    page.wait_for_function("(n) => n === 1", arg=1)
    page.wait_for_function("n => n === 1", arg=1)
    page.wait_for_function("() => document.title === 'x'")
    page.wait_for_function("function () { return document.title === 'x'; }")
    page.wait_for_function("async () => document.title === 'x'")
    page.wait_for_function(ARROW)
'''


class BareStringWaitTest(unittest.TestCase):
    def test_a_planted_bare_expression_wait_is_refused_naming_its_file_and_line(self) -> None:
        self.assertEqual(
            bare_waits(PLANTED, "planted.py"),
            ["planted.py:6", "planted.py:7", "planted.py:8", "planted.py:9", "planted.py:10"],
        )

    def test_a_function_with_a_destructured_or_defaulted_parameter_list_passes_and_a_parenthesised_expression_is_refused(
        self,
    ) -> None:
        source = (
            "def waits(page):\n"
            "    page.wait_for_function('({a}) => a === 1', arg={'a': 1})\n"
            "    page.wait_for_function('(a = f(1)) => a === 1')\n"
            "    page.wait_for_function('async function () { return 1; }')\n"
            "    page.wait_for_function('(document.title === 1)')\n"
            "    page.wait_for_function('asyncValue === 1')\n"
        )
        self.assertEqual(bare_waits(source, "planted.py"), ["planted.py:5", "planted.py:6"])

    def test_no_browser_test_in_the_tree_waits_on_a_bare_expression_string(self) -> None:
        refused = []
        for path in sorted(TESTS.rglob("*.py")):
            refused += bare_waits(path.read_text(encoding="utf-8"), path.relative_to(ROOT).as_posix())
        self.assertEqual(refused, [])


if __name__ == "__main__":
    unittest.main()
