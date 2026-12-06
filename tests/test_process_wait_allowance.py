"""The process waits of the four files a whole-suite run at 16 jobs faulted read one allowance, or run alone (#2288).

`tests/test_engine_stop.py` runs alone (`python/agent_tools/delivery/suite_alone.json`): its in-process `end_tree` cases read
`ps` under the product's 1 s `WALK_SECONDS`, which no test allowance can widen. The wake proof, resume and strays read
`PROCESS_WAIT_SECONDS` below.

The allowance lives in this test file, not in a helper module: the fail proof's run without the change removes every file
outside the declared test-file patterns, and the stop, resume and strays tests that import the allowance must still be
collected then, so that their verdicts name the behaviour the change fixes. The imports of the modules this file checks
are inside the test for the same reason: a helper the proof reverts is read only by the case that tests the change.

Run: just agent-workflow-tests
"""

from __future__ import annotations

import ast
import inspect
import re
import unittest
from pathlib import Path

TIER = "fast"  # in process: reads signatures and source trees, starts nothing

# The one allowance of real seconds a test's process wait tolerates under the suite's load.
# `tests/wake_proof_world.py` (`SAFETY`, `HANG_BOUND`), `tests/test_engine_stop.py` (`until`, `gone`),
# `tests/test_engine_resume.py` (`wait_until`) and `tests/test_engine_strays.py` read it; none holds a literal of seconds
# at a call site.
# Sizing. A wait that comes true ends in under a second on an idle host, so a larger allowance slows only a case that
# fails. 60 s is the bound the wake proof already held for its launcher and fakes, and twice the 30 s the `until` and
# `wait_until` helpers held. It was chosen as that margin over what those waits held, not measured: no whole-suite run
# at 16 jobs (`eleven-m5`'s `suite_jobs`) has recorded the slowest wait. The wake proof's `run` timeout is derived above it.
PROCESS_WAIT_SECONDS = 60

TESTS = Path(__file__).resolve().parent
ALLOWANCE_FILES = ("wake_proof_world.py", "test_engine_stop.py", "test_engine_resume.py", "test_engine_strays.py")
WAIT_HELPERS = {"until", "gone", "wait_until"}
CALL_WAITS = {"run", "communicate", "wait"}  # a child's wait: a positional or `timeout=` seconds
SECONDS_KEYWORDS = {"seconds", "timeout"}
ALLOWANCE_NAMES = {"PROCESS_WAIT_SECONDS", "RUN_TIMEOUT", "SAFETY", "HANG_BOUND"}  # the allowance and what derives from it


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


def unbounded_waits(source: str, name: str) -> list[str]:
    """Each `subprocess.run`, and outside `test_engine_stop.py` each child's `wait` or `communicate`, whose timeout is
    missing or reads none of the allowance's names: a wait with no bound hangs a faulted run instead of failing it."""
    children = name != "test_engine_stop.py"
    found = []
    for node in ast.walk(ast.parse(source, filename=name)):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        called, owner = node.func.attr, node.func.value
        if children and called == "addCleanup" and node.args and isinstance(node.args[0], ast.Attribute) \
                and node.args[0].attr in {"wait", "communicate"}:
            # A child's `wait` or `communicate` handed to a cleanup as a callable: it is called with no timeout
            # unless the cleanup is given the allowance, and a descendant holding the pipe then blocks teardown.
            passed = [k.value for k in node.keywords] + node.args[1:]
            called = f"addCleanup({node.args[0].attr})"
        elif called == "run" and isinstance(owner, ast.Name) and owner.id == "subprocess":
            passed = [k.value for k in node.keywords if k.arg == "timeout"]
        elif children and called in {"wait", "communicate"}:
            passed = [k.value for k in node.keywords if k.arg == "timeout"] + node.args[:1]
        else:
            continue
        names = {n.id for value in passed for n in ast.walk(value) if isinstance(n, ast.Name)}
        if not names & ALLOWANCE_NAMES:
            found.append(f"{name}:{node.lineno} {called}({', '.join(ast.unparse(v) for v in passed)})")
    return found


class ProcessWaitAllowanceTest(unittest.TestCase):
    def test_each_load_faulted_file_reads_the_allowance_or_runs_alone(self):
        from agent_tools.delivery import suite_runner

        from . import test_engine_resume, test_engine_stop, wake_proof_world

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
                source = (TESTS / name).read_text(encoding="utf-8")
                self.assertEqual(literal_waits(source, name), [])
                self.assertEqual(unbounded_waits(source, name), [])

    def test_a_fixture_a_test_waits_to_see_ended_outlives_the_allowance(self):
        # `gone` polls for the allowance: a fixture that sleeps no longer could end by itself and pass. A pause under
        # 10 s is a test's own delay, not a fixture.
        for name in ("test_engine_stop.py", "test_engine_strays.py"):
            source = (TESTS / name).read_text(encoding="utf-8")
            sleeps = [int(a or b) for a, b in re.findall(r"""sleep\((\d+)\)|["']sleep["'], ["'](\d+)["']""", source)]
            for seconds in (n for n in sleeps if n >= 10):
                with self.subTest(file=name, seconds=seconds):
                    self.assertGreater(seconds, PROCESS_WAIT_SECONDS)
            with self.subTest(file=name):
                self.assertTrue(any(n >= 10 for n in sleeps), "the scan found no fixture")

    def test_a_generated_fake_that_waits_for_a_cut_outlives_the_allowance(self):
        # The fakes run as generated text, which the AST scan reads as a string: the late-registration launcher must
        # stay alive past the child's wait for the cut (`HANG_BOUND`), or the failure the wake proof sees changes.
        from . import wake_proof_world

        self.assertGreater(wake_proof_world.LATE_LAUNCHER_LIFETIME, wake_proof_world.HANG_BOUND)
        self.assertIn("time.sleep({launcher_lifetime})", wake_proof_world.FAKE_CLIENT)
        sleeps = [int(n) for n in re.findall(r"time\.sleep\((\d+)\)", wake_proof_world.FAKE_CLIENT)]
        self.assertEqual([n for n in sleeps if n <= PROCESS_WAIT_SECONDS], [])

    def test_the_scan_finds_a_literal_wait(self):
        # The scan is only as good as what it can see: one planted source with each shape of literal.
        planted = ("until(self, ready, 10)\nwait_until(t, ready, seconds=3)\ngone(t, 1, seconds=2.5)\n"
                   "proc.wait(7)\nsubprocess.run(a, timeout=60)\nproc.communicate(timeout=5)\n"
                   "until(self, ready)\ngone(t, 1)\nproc.wait(PROCESS_WAIT_SECONDS)\n"
                   "deadline = time.monotonic() + 5\nlate = 2 + time.time()\n"
                   "fine = time.monotonic() + PROCESS_WAIT_SECONDS\n")
        self.assertEqual(len(literal_waits(planted, "test_planted.py")), 8)

    def test_the_scan_finds_a_wait_with_no_allowance(self):
        planted = ("subprocess.run(argv)\nsubprocess.run(argv, timeout=60)\nproc.communicate()\n"
                   "proc.wait(timeout=5)\nproc.communicate(timeout=OTHER)\n"
                   "subprocess.run(argv, timeout=PROCESS_WAIT_SECONDS)\nproc.wait(PROCESS_WAIT_SECONDS)\n"
                   "proc.communicate(timeout=2 * SAFETY)\nsubprocess.run(argv, timeout=RUN_TIMEOUT)\n"
                   "self.addCleanup(proc.communicate)\nself.addCleanup(proc.wait)\n"
                   "self.addCleanup(proc.wait, PROCESS_WAIT_SECONDS)\nself.addCleanup(reap_run, proc)\n")
        self.assertEqual(len(unbounded_waits(planted, "test_planted.py")), 7)


if __name__ == "__main__":
    unittest.main()
