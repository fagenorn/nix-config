"""`process_alive` tells a running process, a zombie and an absent pid apart, and refuses to guess when `ps` fails.

Run: just agent-workflow-tests
"""
import subprocess
import sys
import time
import unittest
from unittest import mock

from .process_liveness import process_alive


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


if __name__ == "__main__":
    unittest.main()
