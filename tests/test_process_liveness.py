"""`process_alive` tells a running process, a zombie and an absent pid apart, and refuses to guess when `ps` fails.
`processes_visible` answers from a `ps` state and a group kill of a throwaway child, never from the host.

Run: just agent-workflow-tests
"""
import contextlib
import os
import signal
import subprocess
import sys
import time
import unittest
from unittest import mock

from . import process_liveness
from .process_liveness import process_alive

TIER = "integration"  # it spawns real child processes and runs ps


class ProcessAliveTest(unittest.TestCase):
    def test_a_running_child_is_alive_and_a_reaped_one_is_not(self):
        child = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (child.kill(), child.wait()))
        self.assertTrue(process_alive(child.pid))
        child.kill()
        child.wait()
        self.assertFalse(process_alive(child.pid))

    def test_a_zombie_is_not_alive(self):
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        self.addCleanup(child.wait)
        deadline = time.monotonic() + 10
        while process_alive(child.pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(process_alive(child.pid))

    def test_a_failed_inspection_is_an_error_not_a_dead_process(self):
        child = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (child.kill(), child.wait()))
        failed = subprocess.CompletedProcess(["ps"], 2, stdout="", stderr="ps: boom\n")
        with mock.patch("tests.process_liveness.subprocess.run", return_value=failed):
            with self.assertRaisesRegex(RuntimeError, "boom"):
                process_alive(child.pid)

    def test_an_empty_successful_answer_is_an_error_not_a_live_process(self):
        child = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (child.kill(), child.wait()))
        empty = subprocess.CompletedProcess(["ps"], 0, stdout="  \n", stderr="")
        with mock.patch("tests.process_liveness.subprocess.run", return_value=empty):
            with self.assertRaisesRegex(RuntimeError, "no state"):
                process_alive(child.pid)

    def test_a_silent_exit_1_after_the_pid_vanishes_is_a_dead_process(self):
        child = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (child.kill(), child.wait()))
        gone = subprocess.CompletedProcess(["ps"], 1, stdout="", stderr="")
        with mock.patch("tests.process_liveness.subprocess.run", return_value=gone):
            self.assertFalse(process_alive(child.pid))


class ProcessProbeTest(unittest.TestCase):
    def setUp(self):
        process_liveness.processes_visible.cache_clear()
        self.addCleanup(process_liveness.processes_visible.cache_clear)

    def probe(self, ps_stdout, killpg, limit=None):
        """Run the probe with `ps` and `os.killpg` stubbed; return (answer, recorded child, seconds)."""
        real_popen = subprocess.Popen
        children = []

        def recording_popen(*args, **kwargs):
            child = real_popen(*args, **kwargs)
            children.append(child)
            return child

        self.addCleanup(lambda: [(c.kill(), c.wait()) for c in children])
        process_liveness.processes_visible.cache_clear()
        ps = subprocess.CompletedProcess(["ps"], 0, stdout=ps_stdout, stderr="")
        started = time.monotonic()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch("tests.process_liveness.subprocess.run", return_value=ps))
            stack.enter_context(mock.patch("tests.process_liveness.subprocess.Popen",
                                           side_effect=recording_popen))
            stack.enter_context(mock.patch("tests.process_liveness.os.killpg", side_effect=killpg))
            if limit is not None:
                stack.enter_context(mock.patch.object(process_liveness, "PROBE_LIMIT_SECONDS", limit))
            answer = process_liveness.processes_visible()
        self.assertEqual(len(children), 1)
        return answer, children[0], time.monotonic() - started

    def assertReaped(self, child):
        if child.returncode is not None:
            return
        with self.assertRaises(ChildProcessError):
            os.waitpid(child.pid, os.WNOHANG)

    def test_the_probe_answers_from_the_ps_state_and_the_group_kill_and_always_ends_its_child(self):
        self.assertEqual(process_liveness.PROBE_LIMIT_SECONDS, 30)
        self.assertIn("sandboxed", process_liveness.SANDBOXED)

        pgids = []

        def kill_the_child(pgid, sig):
            pgids.append(pgid)
            os.kill(pgid, signal.SIGKILL)

        with self.subTest("a state and a group kill that ends the child"):
            answer, child, _ = self.probe("S\n", kill_the_child)
            self.assertTrue(answer)
            self.assertEqual(pgids, [child.pid])
            self.assertReaped(child)
            with mock.patch("tests.process_liveness.subprocess.Popen",
                            side_effect=AssertionError("spawned again")):
                self.assertTrue(process_liveness.processes_visible())  # memoised

        with self.subTest("ps reports no state"):
            answer, child, _ = self.probe("", kill_the_child)
            self.assertFalse(answer)
            self.assertReaped(child)

        with self.subTest("the group kill is refused"):
            def refuse(pgid, sig):
                raise PermissionError("not permitted")
            answer, child, _ = self.probe("S\n", refuse)
            self.assertFalse(answer)
            self.assertReaped(child)

        with self.subTest("the group kill does nothing and the limit runs out"):
            answer, child, seconds = self.probe("S\n", lambda pgid, sig: None, limit=2)
            self.assertFalse(answer)
            self.assertLess(seconds, 2 + 5)
            self.assertReaped(child)


if __name__ == "__main__":
    unittest.main()
