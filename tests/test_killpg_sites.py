"""Every `os.killpg` in `agent_tools` treats a refused group as gone (#2243).

macOS answers EPERM to a signal sent to a process group that holds only zombies. A kill site that catches only
`ProcessLookupError` lets that refusal escape as an error, so one test walks the package with `ast` and lists each
`os.killpg` call that is not guarded by a handler naming `PermissionError` or `OSError`. The cases after it stub
`killpg` to refuse and call each engine or verification kill site that no other file already covers.
"""

from __future__ import annotations

import ast
import signal
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_stop, verify_slot
from agent_tools.verification import verify_exec

TIER = "fast"

PACKAGE = Path(__file__).resolve().parents[1] / "python" / "agent_tools"
TREATS_AS_GONE = {"PermissionError", "OSError"}
REFUSED = PermissionError(1, "Operation not permitted")


def _names(node: ast.expr | None) -> set[str]:
    """The exception names an `except` type or a `suppress` argument list spells out."""
    if node is None:
        return set()
    if isinstance(node, ast.Tuple):
        return set().union(*(_names(element) for element in node.elts))
    if isinstance(node, ast.Name):
        return {node.id}
    if isinstance(node, ast.Attribute):
        return {node.attr}
    return set()


def _is_killpg(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "killpg"
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "os")


def _is_suppress(item: ast.withitem) -> bool:
    call = item.context_expr
    if not isinstance(call, ast.Call):
        return False
    name = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")
    return name == "suppress" and any(_names(argument) & TREATS_AS_GONE for argument in call.args)


def _guarded(call: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    """Whether a `try` with a gone-group handler covers `call`'s statement, or a `suppress` block holds it."""
    child, node = call, parents.get(call)
    while node is not None:
        if isinstance(node, ast.Try) and child in node.body and any(
                _names(handler.type) & TREATS_AS_GONE for handler in node.handlers):
            return True
        if isinstance(node, ast.With) and child in node.body and any(_is_suppress(item) for item in node.items):
            return True
        child, node = node, parents.get(node)
    return False


def unguarded_killpg(source: str) -> list[int]:
    """The line of each `os.killpg` call in `source` that does not treat a refused group as gone."""
    tree = ast.parse(source)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    return sorted(node.lineno for node in ast.walk(tree) if _is_killpg(node) and not _guarded(node, parents))


class KillpgSitesTest(unittest.TestCase):
    def test_every_killpg_in_the_package_treats_a_refused_group_as_gone(self):
        reverted = "import os\ntry:\n    os.killpg(1, 9)\nexcept ProcessLookupError:\n    pass\n"
        self.assertEqual(unguarded_killpg(reverted), [3])
        self.assertEqual(unguarded_killpg(reverted.replace("ProcessLookupError", "(ProcessLookupError, OSError)")), [])
        suppressed = "import contextlib, os\nwith contextlib.suppress(ProcessLookupError):\n    os.killpg(1, 9)\n"
        self.assertEqual(unguarded_killpg(suppressed), [3])
        unguarded = {
            str(path.relative_to(PACKAGE)): lines
            for path in sorted(PACKAGE.rglob("*.py"))
            if (lines := unguarded_killpg(path.read_text()))
        }
        self.assertEqual(unguarded, {})

    def test_the_engines_group_signal_that_is_refused_is_not_an_error(self):
        killpg = mock.Mock(side_effect=REFUSED)
        with mock.patch.object(engine_stop.os, "killpg", killpg):
            self.assertIsNone(engine_stop._send_group(4242, signal.SIGTERM))
        self.assertEqual(killpg.call_args_list, [mock.call(4242, signal.SIGTERM)])

    def test_a_verify_slot_group_that_refuses_the_signal_is_gone_and_not_an_error(self):
        with mock.patch.object(verify_slot.os, "killpg", side_effect=REFUSED):
            self.assertFalse(verify_slot._group_alive(4242))
            verify_slot._kill_group(4242, signal.SIGTERM)
            run = verify_slot._Run()
            run.child, run.grouped = mock.Mock(pid=4242), True
            run.handle(signal.SIGTERM, None)
        self.assertEqual(run.received, signal.SIGTERM)

    def test_a_verify_exec_timeout_whose_group_refuses_the_kill_still_reports_the_timeout(self):
        process = mock.Mock(pid=4242)
        process.communicate.side_effect = [subprocess.TimeoutExpired(["slow"], 1), ("out", "err")]
        with mock.patch.object(verify_exec.subprocess, "Popen", return_value=process), mock.patch.object(
                verify_exec.os, "killpg", side_effect=REFUSED):
            result = verify_exec.execute(["slow"], Path("."), timeout=1)
        self.assertTrue(result.timed_out)
        self.assertEqual((result.stdout, result.stderr), ("out", "err"))


if __name__ == "__main__":
    unittest.main()
