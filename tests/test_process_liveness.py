"""`process_alive` tells a running process, a zombie and an absent pid apart, and refuses to guess when `ps` fails.
`processes_visible` answers from a `ps` state and a group kill of a throwaway child, never from the host.

Run: just agent-workflow-tests
"""
import contextlib
import importlib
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

    def probe(self, ps_stdout, killpg, limit=None, kill_refused=False):
        """Run the probe with `ps` and `os.killpg` stubbed; return (answer, recorded child, seconds)."""
        real_popen = subprocess.Popen
        children = []

        def recording_popen(*args, **kwargs):
            child = real_popen(*args, **kwargs)
            if kill_refused:
                child.kill = mock.Mock(side_effect=PermissionError("not permitted"))
            children.append(child)
            return child

        self.addCleanup(lambda: [(subprocess.Popen.kill(c), c.wait()) for c in children])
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

        with self.subTest("every kill is refused, so the probe does not wait out the child's own life"):
            def refuse(pgid, sig):
                raise PermissionError("not permitted")
            answer, child, seconds = self.probe("S\n", refuse, kill_refused=True)
            self.assertFalse(answer)
            self.assertLess(seconds, 10)  # the child sleeps 30 s

        with self.subTest("the group kill does nothing and the limit runs out"):
            answer, child, seconds = self.probe("S\n", lambda pgid, sig: None, limit=2)
            self.assertFalse(answer)
            self.assertLess(seconds, 2 + 5)
            self.assertReaped(child)


PROCESS_GROUP_TESTS = (
    ("tests.test_engine_commands",
     "GradeTest.test_a_timed_out_command_whose_group_refuses_the_kill_still_returns_the_timeout"),
    ("tests.test_engine_strays", "SessionEndedFromOutsideTest"),
    ("tests.test_engine_session",
     "DeliverSessionTest.test_a_session_past_a_shortened_wall_bound_ends_with_its_child_as_out_of_bounds"),
    ("tests.test_verify_slot", "VerifySlotTest"),
    ("tests.test_verify_slot", "VerifySlotReportTest"),
    ("tests.test_console_bypass_proof",
     "BypassProofRunTest.test_a_timed_out_session_ends_its_whole_process_group"),
    ("tests.test_console_bypass_proof",
     "BypassProofRunTest.test_the_group_assertion_fails_while_a_child_of_the_group_is_alive"),
)


class ProbeGateTest(unittest.TestCase):
    def setUp(self):
        process_liveness.processes_visible.cache_clear()
        self.addCleanup(process_liveness.processes_visible.cache_clear)

    def test_with_the_probe_saying_cannot_each_process_group_test_is_skipped_with_the_reason_and_the_run_passes(self):
        loader = unittest.TestLoader()  # loaded by id here, so this module does not collect their classes
        suites = []
        for module_name, name in PROCESS_GROUP_TESTS:
            module = importlib.import_module(module_name)
            suite = loader.loadTestsFromName(name, module)
            self.assertGreater(suite.countTestCases(), 0, name)
            suites.append(suite)
        everything = unittest.TestSuite(suites)
        result = unittest.TestResult()
        with mock.patch("tests.process_liveness.processes_visible", return_value=False):
            everything.run(result)
        self.assertEqual(result.testsRun, everything.countTestCases())
        self.assertEqual(len(result.skipped), everything.countTestCases(), result.skipped[:3])
        self.assertEqual({reason for _, reason in result.skipped}, {process_liveness.SANDBOXED})
        self.assertTrue(result.wasSuccessful(), result.errors + result.failures)

    def test_with_the_probe_saying_can_the_gate_does_not_skip_and_consults_the_probe(self):
        class Standin(unittest.TestCase):
            def runTest(self):
                process_liveness.require_process_visibility(self)

        with mock.patch("tests.process_liveness.processes_visible", return_value=True) as probe:
            result = unittest.TestResult()
            Standin().run(result)
        self.assertEqual((result.testsRun, result.skipped, result.wasSuccessful()), (1, [], True))
        probe.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
