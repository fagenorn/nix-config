"""Every `os.killpg` in `agent_tools` has a pinned outcome for a refused group (#2243).

macOS answers EPERM to a signal sent to a process group that holds only zombies. A kill site that catches only
`ProcessLookupError` lets that refusal escape as an error. One test walks the package with `ast`, classifies how each
`os.killpg` call handles the refusal (`refusal_outcomes`) and compares the result with `SITES`, which pins every site's
outcome: `gone` (the group is treated as ended), `alive` (a probe that answers the group is still there),
`conditional` (the refusal is re-raised only in some cases), `raises`, `escapes` (no handler names the refusal) or
`unrecognized` (a handler shape the classifier does not read; no site may be one). A handler (or a `suppress`) that only
passes falls through to the statement after it: a `return True` there makes the site `alive`. `tree_alive` is the one documented
`alive` site. The cases after the walk stub `killpg` to refuse and call each engine or verification kill site that no
other file already covers.
"""

from __future__ import annotations

import ast
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import decision_card, engine_stop, verify_slot
from agent_tools.system import forge_api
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
    "delivery/decision_card.py::_kill_group": "gone",
    "delivery/engine_stop.py::_send_group": "gone",
    "delivery/never_rise.py::_end_child": "gone",
    "delivery/verify_slot.py::_Run.handle": "gone",
    "delivery/verify_slot.py::_group_alive": "gone",
    "delivery/verify_slot.py::_kill_group": "gone",
    "hosts/omlx_reactive_restart.py::run_gate": "gone",
    "release/railway_deploy_adapter.py::_git": "gone",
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


def _next_statement(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> ast.stmt | None:
    """The statement that runs after `node` when it completes, within its function: the next one in its block, else
    the next after the block's owner. None when the function (or module) ends first."""
    while (parent := parents.get(node)) is not None:
        for field in ("body", "orelse", "finalbody"):
            block = getattr(parent, field, None)
            if isinstance(block, list) and node in block and block.index(node) + 1 < len(block):
                return block[block.index(node) + 1]
        if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
            return None
        node = parent
    return None


def _fallthrough(after: ast.stmt | None) -> str:
    """The outcome when a pass-through refusal runs on into `after`: a probe's `return True`/`return False`, a
    `return` of anything else is `unrecognized`, and any other statement or none is the end of a kill."""
    if isinstance(after, ast.Return):
        if isinstance(after.value, ast.Constant) and after.value.value is True:
            return "alive"
        if isinstance(after.value, ast.Constant) and after.value.value is False:
            return "gone"
        return "unrecognized"
    return "gone"


def _handler_outcome(handler: ast.ExceptHandler, after: ast.stmt | None) -> str:
    """What the refusal handler does with the refusal: raise it, raise it sometimes, end it, or answer a probe.
    A handler that only passes falls through to `after`, the statement that follows the `try`."""
    body = handler.body
    if any(isinstance(statement, ast.Raise) for statement in body):
        return "raises"
    if any(isinstance(node, ast.Raise) for statement in body for node in ast.walk(statement)):
        return "conditional"
    if all(isinstance(statement, ast.Pass) for statement in body):
        return _fallthrough(after)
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
    for child, node in chain:
        if (isinstance(node, ast.With) and child in node.body
                and any(_suppresses_refusal(item) for item in node.items)):
            return _fallthrough(_next_statement(node, parents))
    for child, node in chain:
        if isinstance(node, ast.Try) and child in node.body:
            for handler in node.handlers:
                if _names(handler.type) & REFUSAL_NAMES:
                    return _handler_outcome(handler, _next_statement(node, parents))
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
    ("_group_alive with its handler body replaced by pass",
     "def probe(g):\n    try:\n        os.killpg(g, 0)\n    except (ProcessLookupError, PermissionError):\n"
     "        pass\n    return True", {"probe": "alive"}),
    ("a pass handler whose try ends an if body that falls through to a True",
     "def probe(g, ok):\n    if ok:\n        try:\n            os.killpg(g, 0)\n"
     "        except PermissionError:\n            pass\n    return True", {"probe": "alive"}),
    ("a suppress of the refusal that falls through to a True",
     "def probe(g):\n    with contextlib.suppress(ProcessLookupError, PermissionError):\n        os.killpg(g, 0)\n"
     "    return True", {"probe": "alive"}),
    ("a pass handler that falls through to a False",
     "def probe(g):\n    try:\n        os.killpg(g, 0)\n    except PermissionError:\n        pass\n"
     "    return False", {"probe": "gone"}),
    ("a pass handler followed by more work",
     "def end(child, g):\n    try:\n        os.killpg(g, 9)\n    except PermissionError:\n        pass\n"
     "    child.wait()\n    return True", {"end": "gone"}),
    ("a pass handler that falls through to a computed answer",
     "def probe(g):\n    try:\n        os.killpg(g, 0)\n    except PermissionError:\n        pass\n"
     "    return g > 0", {"probe": "unrecognized"}),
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

    def test_a_decision_card_group_that_refuses_the_kill_is_reaped_and_not_an_error(self):
        process = mock.Mock(pid=4242)
        with mock.patch.object(decision_card.os, "killpg", side_effect=REFUSED):
            self.assertIsNone(decision_card._kill_group(process))
        process.wait.assert_called_once_with()

    def test_a_verify_slot_group_that_refuses_the_signal_is_gone_and_not_an_error(self):
        with mock.patch.object(verify_slot.os, "killpg", side_effect=REFUSED):
            self.assertFalse(verify_slot._group_alive(4242))
            verify_slot._kill_group(4242, signal.SIGTERM)
            run = verify_slot._Run()
            run.child, run.grouped = mock.Mock(pid=4242), True
            run.handle(signal.SIGTERM, None)
        self.assertEqual(run.received, signal.SIGTERM)

    def test_a_short_bound_whose_group_refuses_both_signals_ends_the_leader_and_returns(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        refused = mock.Mock(side_effect=REFUSED)
        run, result = verify_slot._Run(), []
        worker = threading.Thread(target=lambda: result.append(verify_slot._wait_bounded(child, 1, run)),
                                  daemon=True)
        try:
            with mock.patch.object(verify_slot.os, "killpg", refused), \
                    mock.patch.object(verify_slot, "SHORT_GRACE_SECONDS", 0.5), \
                    mock.patch.object(verify_slot, "_say"):
                worker.start()
                worker.join(15)
            stuck, left_running = worker.is_alive(), child.poll() is None
        finally:
            if child.poll() is None:
                child.kill()
            child.wait()
            worker.join(5)
        self.assertFalse(stuck)
        self.assertFalse(left_running)
        self.assertEqual((result, run.bound_ended), ([verify_slot.BOUND_EXIT], 1))
        self.assertIn(signal.SIGTERM, [call.args[1] for call in refused.call_args_list])
        self.assertIn(signal.SIGKILL, [call.args[1] for call in refused.call_args_list])

    def test_a_long_command_that_ignores_the_forwarded_signal_is_killed_by_pid_after_the_grace(self):
        with tempfile.TemporaryDirectory() as scratch:
            ready = Path(scratch, "ready")
            ignore = ("import os,signal,time\nsignal.signal(signal.SIGTERM,signal.SIG_IGN)\n"
                      f"open({str(ready)!r},'w').close()\ntime.sleep(30)\n")
            run, result = verify_slot._Run(), []
            worker = threading.Thread(
                target=lambda: result.append(verify_slot._run_child([sys.executable, "-c", ignore], run)),
                daemon=True)
            try:
                with mock.patch.object(verify_slot, "SHORT_GRACE_SECONDS", 0.5):
                    worker.start()
                    deadline = time.monotonic() + 15
                    while not ready.exists() and time.monotonic() < deadline:
                        time.sleep(0.05)
                    run.handle(signal.SIGTERM, None)  # what the handler does, on the worker's thread's behalf
                    worker.join(10)
                stuck = worker.is_alive()
            finally:
                if run.child is not None and run.child.poll() is None:
                    run.child.kill()
                    run.child.wait()
                worker.join(5)
        self.assertFalse(stuck)
        self.assertEqual(result, [128 + signal.SIGTERM])

    def test_a_cancelled_forge_call_whose_group_refuses_the_kill_lets_go_of_a_pipe_a_survivor_holds(self):
        with tempfile.TemporaryDirectory() as scratch:
            release, ready = Path(scratch, "release"), Path(scratch, "ready")
            hold = (f"import os,time\nend=time.monotonic()+30\n"
                    f"while not os.path.exists({str(release)!r}) and time.monotonic()<end: time.sleep(0.05)\n")
            leader = (f"import subprocess,sys\nHOLD={hold!r}\nsubprocess.Popen([sys.executable,'-c',HOLD])\n"
                      f"open({str(ready)!r},'w').close()\nexec(HOLD)\n")
            outcome: list[BaseException | None] = []

            def call() -> None:
                try:
                    forge_api._run_cancellable([sys.executable, "-c", leader], 60, dict(os.environ), ready.exists)
                    outcome.append(None)
                except BaseException as error:  # noqa: BLE001 - the thread hands the error to the test
                    outcome.append(error)

            worker = threading.Thread(target=call, daemon=True)
            try:
                with mock.patch.object(forge_api.os, "killpg", side_effect=REFUSED), \
                        mock.patch.object(forge_api, "REAP_SECONDS", 0.5):
                    worker.start()
                    worker.join(15)
                stuck = worker.is_alive()
            finally:
                release.touch()
                worker.join(15)
        self.assertFalse(stuck)
        self.assertEqual([getattr(error, "code", error) for error in outcome], ["cancelled"])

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
