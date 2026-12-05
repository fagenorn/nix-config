"""The process waits of the four files a whole-suite run at 16 jobs faulted read one allowance, or run alone (#2288).

`tests/test_engine_stop.py` runs alone (`python/agent_tools/delivery/suite_alone.json`): its in-process `end_tree` cases read
`ps` under the product's 1 s `WALK_SECONDS`, which no test allowance can widen. The wake proof, resume and strays read
`tests/process_allowance.py` `PROCESS_WAIT_SECONDS`.

Run: just agent-workflow-tests
"""

from __future__ import annotations

import ast
import inspect
import unittest
from pathlib import Path

from agent_tools.delivery import suite_runner

from . import test_engine_resume, test_engine_stop, wake_proof_world
from .process_allowance import PROCESS_WAIT_SECONDS

TIER = "fast"  # in process: reads signatures and source trees, starts nothing

TESTS = Path(__file__).resolve().parent
ALLOWANCE_FILES = ("wake_proof_world.py", "test_engine_stop.py", "test_engine_resume.py", "test_engine_strays.py")
WAIT_HELPERS = {"until", "gone", "wait_until"}
CALL_WAITS = {"run", "communicate", "wait"}  # a child's wait: a positional or `timeout=` seconds
SECONDS_KEYWORDS = {"seconds", "timeout"}


def is_number(node: ast.AST) -> bool:
    return (isinstance(node, ast.Constant) and isinstance(node.value, (int, float))
            and not isinstance(node.value, bool))


def is_clock_read(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"monotonic", "time"})


def literal_waits(source: str, name: str) -> list[str]:
    """Each call in `source` that passes a numeric literal as the seconds of a wait: a helper's third positional or
    `seconds=`, and, outside `test_engine_stop.py` (whose `Popen` reaps are no polled wait), a child's `wait` or
    `communicate` positional and the `timeout=` of a `run`, `wait` or `communicate`; and each deadline written by
    hand, a clock read plus a numeric literal."""
    children = name != "test_engine_stop.py"
    found = []
    for node in ast.walk(ast.parse(source, filename=name)):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            literal = node.right if is_clock_read(node.left) else node.left if is_clock_read(node.right) else None
            if literal is not None and is_number(literal):
                found.append(f"{name}:{literal.lineno} deadline({ast.unparse(node)})")
            continue
        if not isinstance(node, ast.Call):
            continue
        function = node.func
        called = function.id if isinstance(function, ast.Name) else (
            function.attr if isinstance(function, ast.Attribute) else "")
        passed = []
        if called in WAIT_HELPERS:
            passed = node.args[2:] + [k.value for k in node.keywords if k.arg in SECONDS_KEYWORDS]
        elif called == "run" or (children and called in CALL_WAITS):
            passed = [k.value for k in node.keywords if k.arg == "timeout"]
            if children and called in CALL_WAITS:
                passed += node.args[:1]
        found += [f"{name}:{value.lineno} {called}({ast.unparse(value)})" for value in passed if is_number(value)]
    return found


class ProcessWaitAllowanceTest(unittest.TestCase):
    def test_each_load_faulted_file_reads_the_allowance_or_runs_alone(self):
        self.assertIn("tests/test_engine_stop.py", suite_runner.load_alone())
        for helper in (test_engine_stop.until, test_engine_stop.gone, test_engine_resume.wait_until):
            with self.subTest(helper=helper.__qualname__):
                self.assertEqual(inspect.signature(helper).parameters["seconds"].default,
                                 PROCESS_WAIT_SECONDS)
        self.assertEqual(wake_proof_world.SAFETY, PROCESS_WAIT_SECONDS)
        self.assertEqual(wake_proof_world.HANG_BOUND, PROCESS_WAIT_SECONDS)
        # The fakes and the launcher run these as text: the numbers they hold are the same.
        self.assertIn(f"SAFETY = {PROCESS_WAIT_SECONDS} ", wake_proof_world.LAUNCHER)
        self.assertIn(f"BOUND = {PROCESS_WAIT_SECONDS}\n", wake_proof_world.HANG)
        # A hung run must end in the launcher's diagnostic, not in `TimeoutExpired`.
        self.assertGreater(wake_proof_world.RUN_TIMEOUT, wake_proof_world.SAFETY)
        self.assertGreater(wake_proof_world.RUN_TIMEOUT, wake_proof_world.HANG_BOUND)
        # A fixture a test waits to be ended by the engine outlives the allowance, or `gone` could pass on its own.
        self.assertGreater(test_engine_resume.ORPHAN_SLEEP_SECONDS, PROCESS_WAIT_SECONDS)
        self.assertIn("time.sleep({ORPHAN_SLEEP_SECONDS})", inspect.getsource(test_engine_resume.orphan_sleeper))
        for name in ALLOWANCE_FILES:
            with self.subTest(file=name):
                self.assertEqual(literal_waits((TESTS / name).read_text(encoding="utf-8"), name), [])

    def test_the_scan_finds_a_literal_wait(self):
        # The scan is only as good as what it can see: one planted source with each shape of literal.
        planted = ("until(self, ready, 10)\nwait_until(t, ready, seconds=3)\ngone(t, 1, seconds=2.5)\n"
                   "proc.wait(7)\nsubprocess.run(a, timeout=60)\nproc.communicate(timeout=5)\n"
                   "until(self, ready)\ngone(t, 1)\nproc.wait(PROCESS_WAIT_SECONDS)\n"
                   "deadline = time.monotonic() + 5\nlate = 2 + time.time()\n"
                   "fine = time.monotonic() + PROCESS_WAIT_SECONDS\n")
        self.assertEqual(len(literal_waits(planted, "test_planted.py")), 8)


if __name__ == "__main__":
    unittest.main()
