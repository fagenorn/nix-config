"""Every `os.killpg` in `agent_tools` has a pinned outcome for a refused group (#2243).

macOS answers EPERM to a signal sent to a process group that holds only zombies. A kill site that catches only
`ProcessLookupError` lets that refusal escape as an error. One test walks the package with `ast`, classifies how each
`os.killpg` call handles the refusal (`refusal_outcomes`) and compares the result with `SITES`, which pins every site's
outcome: `gone` (the group is treated as ended), `alive` (a probe that answers the group is still there),
`conditional` (the refusal is re-raised only in some cases), `raises`, `escapes` (no handler names the refusal) or
`unrecognized` (a handler shape the classifier does not read; no site may be one). `tree_alive` is the one documented
`alive` site. The cases after the walk stub `killpg` to refuse and call each engine or verification kill site that no
other file already covers.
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
REFUSAL_NAMES = {"PermissionError", "OSError"}
OUTCOMES = ("gone", "alive", "conditional", "raises", "escapes", "unrecognized")
SITES = {
    "console/activation_run.py::tree_alive": "alive",  # root under sudo answers EPERM too; the wait goes on
    "console/activation_run.py::stop_tree": "gone",
    "console/manager.py::_kill_group": "gone",
    "console/signin_run.py::_Client.kill_group": "conditional",  # EPERM is ended only on macOS once the leader exited
    "delivery/engine_stop.py::_send_group": "gone",
    "delivery/verify_slot.py::_Run.handle": "gone",
    "delivery/verify_slot.py::_group_alive": "gone",
    "delivery/verify_slot.py::_kill_group": "gone",
    "hosts/omlx_reactive_restart.py::run_gate": "gone",
    "system/forge_api.py::_run_cancellable": "gone",
    "verification/verified_tree.py::_signal_group": "gone",
    "verification/verify_exec.py::execute": "gone",
}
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


def _qualname(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> str:
    """The enclosing class and def names of `node` joined by `.`, or `<module>`."""
    names = []
    parent = parents.get(node)
    while parent is not None:
        if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.append(parent.name)
        parent = parents.get(parent)
    return ".".join(reversed(names)) or "<module>"


def _suppresses_refusal(item: ast.withitem) -> bool:
    call = item.context_expr
    if not isinstance(call, ast.Call):
        return False
    name = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")
    return name == "suppress" and any(_names(argument) & REFUSAL_NAMES for argument in call.args)


def _handler_outcome(handler: ast.ExceptHandler) -> str:
    """What the refusal handler does with the refusal: raise it, raise it sometimes, end it, or answer a probe."""
    body = handler.body
    if any(isinstance(statement, ast.Raise) for statement in body):
        return "raises"
    if any(isinstance(node, ast.Raise) for statement in body for node in ast.walk(statement)):
        return "conditional"
    if all(isinstance(statement, ast.Pass) for statement in body):
        return "gone"
    first = body[0]
    if isinstance(first, ast.Return) and isinstance(first.value, ast.Constant):
        if first.value.value is False:
            return "gone"
        if first.value.value is True:
            return "alive"
    return "unrecognized"


def _call_outcome(call: ast.AST, parents: dict[ast.AST, ast.AST]) -> str:
    """The outcome of one `os.killpg` call, by the rules in the order the task states them."""
    chain, child, node = [], call, parents.get(call)
    while node is not None:
        chain.append((child, node))
        child, node = node, parents.get(node)
    if any(isinstance(node, ast.With) and child in node.body and any(_suppresses_refusal(item) for item in node.items)
           for child, node in chain):
        return "gone"
    for child, node in chain:
        if isinstance(node, ast.Try) and child in node.body:
            for handler in node.handlers:
                if _names(handler.type) & REFUSAL_NAMES:
                    return _handler_outcome(handler)
    return "escapes"


def refusal_outcomes(source: str) -> dict[str, str]:
    """Map the qualname of the function enclosing each `os.killpg` call in `source` to that call's outcome.

    A second call in one qualname takes `#2`, a third `#3`, in line order."""
    tree = ast.parse(source)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    calls = sorted((node for node in ast.walk(tree) if _is_killpg(node)),
                   key=lambda node: (node.lineno, node.col_offset))
    outcomes: dict[str, str] = {}
    for call in calls:
        name = _qualname(call, parents)
        seen = sum(1 for key in outcomes if key == name or key.startswith(f"{name}#"))
        outcomes[name if not seen else f"{name}#{seen + 1}"] = _call_outcome(call, parents)
    return outcomes


CHECKER_CASES = (
    ("the reverted site", "try:\n    os.killpg(1, 9)\nexcept ProcessLookupError:\n    pass", {"<module>": "escapes"}),
    ("a suppress naming only the lookup error",
     "with contextlib.suppress(ProcessLookupError):\n    os.killpg(1, 9)", {"<module>": "escapes"}),
    ("a suppress naming the refusal",
     "with contextlib.suppress(ProcessLookupError, PermissionError):\n    os.killpg(1, 9)", {"<module>": "gone"}),
    ("a passing tuple handler",
     "def end(g):\n    try:\n        os.killpg(g, 9)\n    except (ProcessLookupError, OSError):\n        pass",
     {"end": "gone"}),
    ("the tree_alive counterexample",
     "def probe(g):\n    try:\n        os.killpg(g, 0)\n    except ProcessLookupError:\n        return False\n"
     "    except PermissionError:\n        return True\n    return True", {"probe": "alive"}),
    ("an unconditional re-raise",
     "def end(g):\n    try:\n        os.killpg(g, 9)\n    except (ProcessLookupError, PermissionError):\n        raise",
     {"end": "raises"}),
    ("a wrapping re-raise",
     "def end(g):\n    try:\n        os.killpg(g, 9)\n    except ProcessLookupError:\n        pass\n"
     "    except PermissionError as error:\n        raise RuntimeError(g) from error", {"end": "raises"}),
    ("a conditional re-raise",
     "class C:\n    def end(self, g):\n        try:\n            os.killpg(g, 9)\n"
     "        except ProcessLookupError:\n            pass\n        except PermissionError:\n"
     "            if sys.platform != \"darwin\":\n                raise", {"C.end": "conditional"}),
    ("the _group_alive shape",
     "def probe(g):\n    try:\n        os.killpg(g, 0)\n    except (ProcessLookupError, PermissionError):\n"
     "        return False\n    return True", {"probe": "gone"}),
    ("_group_alive with its refusal flipped",
     "def probe(g):\n    try:\n        os.killpg(g, 0)\n    except (ProcessLookupError, PermissionError):\n"
     "        return True\n    return True", {"probe": "alive"}),
    ("a handler that only logs",
     "def end(g):\n    try:\n        os.killpg(g, 9)\n    except PermissionError:\n        print(g)",
     {"end": "unrecognized"}),
    ("a handler that returns None",
     "def probe(g):\n    try:\n        os.killpg(g, 0)\n    except PermissionError:\n        return None\n"
     "    return True",
     {"probe": "unrecognized"}),
)


class KillpgSitesTest(unittest.TestCase):
    def test_the_checker_tells_each_refusal_outcome_apart(self):
        for label, body, expected in CHECKER_CASES:
            with self.subTest(label):
                self.assertEqual(refusal_outcomes("import contextlib, os, sys\n" + body + "\n"), expected)

    def test_every_killpg_in_the_package_has_its_expected_refusal_outcome(self):
        found = {}
        for path in sorted(PACKAGE.rglob("*.py")):
            found.update({f"{path.relative_to(PACKAGE)}::{name}": outcome
                          for name, outcome in refusal_outcomes(path.read_text()).items()})
        self.assertEqual({key: outcome for key, outcome in found.items() if outcome == "unrecognized"}, {})
        self.assertEqual(found, SITES)
        self.assertLessEqual(set(SITES.values()), set(OUTCOMES) - {"unrecognized"})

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
