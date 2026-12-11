"""`process_alive` tells a running process, a zombie and an absent pid apart, and refuses to guess when `ps` fails.

Run: just agent-workflow-tests
"""
import contextlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.system.process_programs import PS

from .process_liveness import process_alive

TIER = "integration"  # it spawns real child processes and runs ps

STATE_SECONDS = 15

# What the procps `ps` first on PATH prints on darwin: the state column loses its first letter (#2576).
FAKE_PS = """#!{python}
import sys
ROWS = {rows!r}
if sys.argv[1:4] != ["-o", "stat=", "-p"] or sys.argv[4] not in ROWS:
    sys.exit(1)
print(ROWS[sys.argv[4]])
"""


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
        failed = subprocess.CompletedProcess([PS], 2, stdout="", stderr="ps: boom\n")
        with mock.patch("tests.process_liveness.subprocess.run", return_value=failed):
            with self.assertRaisesRegex(RuntimeError, "boom"):
                process_alive(child.pid)

    def test_an_empty_successful_answer_is_an_error_not_a_live_process(self):
        child = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (child.kill(), child.wait()))
        empty = subprocess.CompletedProcess([PS], 0, stdout="  \n", stderr="")
        with mock.patch("tests.process_liveness.subprocess.run", return_value=empty):
            with self.assertRaisesRegex(RuntimeError, "no state"):
                process_alive(child.pid)

    def test_a_silent_exit_1_after_the_pid_vanishes_is_a_dead_process(self):
        child = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (child.kill(), child.wait()))
        gone = subprocess.CompletedProcess([PS], 1, stdout="", stderr="")
        with mock.patch("tests.process_liveness.subprocess.run", return_value=gone):
            self.assertFalse(process_alive(child.pid))

    def test_a_process_being_reaped_is_not_alive(self):
        child = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (child.kill(), child.wait()))
        reaped = subprocess.CompletedProcess([PS], 0, stdout="X\n", stderr="")
        with mock.patch("tests.process_liveness.subprocess.run", return_value=reaped):
            self.assertFalse(process_alive(child.pid))

    def test_a_ps_first_on_path_that_drops_the_state_letter_leaves_a_sleeping_and_a_stopped_child_alive_and_a_zombie_dead(self):
        sleeping = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"], stdin=subprocess.DEVNULL)
        stopped = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"], stdin=subprocess.DEVNULL)
        zombie = subprocess.Popen([sys.executable, "-c", "pass"], stdin=subprocess.DEVNULL)  # never waited for
        for child in (sleeping, stopped, zombie):
            self.addCleanup(self._end, child)
        os.kill(stopped.pid, signal.SIGSTOP)
        self.until_state(sleeping.pid, "S")
        self.until_state(stopped.pid, "T")
        self.until_state(zombie.pid, "Z")

        rows = {str(sleeping.pid): "", str(stopped.pid): "", str(zombie.pid): "s"}  # the fault: S and T print blank, Zs prints s
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        fake = directory / "ps"
        fake.write_text(FAKE_PS.format(python=sys.executable, rows=rows), encoding="utf-8")
        fake.chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{directory}{os.pathsep}{os.environ['PATH']}"}):
            self.assertEqual(shutil.which("ps"), str(fake))
            self.assertTrue(process_alive(sleeping.pid), "a sleeping child reads as not alive")
            self.assertTrue(process_alive(stopped.pid), "a stopped child reads as not alive")
            self.assertFalse(process_alive(zombie.pid), "a zombie reads as alive")

    @staticmethod
    def system_ps_state(pid: int) -> str:
        done = subprocess.run([PS, "-o", "stat=", "-p", str(pid)], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=10, check=False)
        return done.stdout.strip()

    def until_state(self, pid: int, letter: str) -> None:
        deadline = time.monotonic() + STATE_SECONDS
        state = ""
        while time.monotonic() < deadline:
            state = self.system_ps_state(pid)
            if state.startswith(letter):
                return
            time.sleep(0.05)
        raise AssertionError(f"the system ps ({PS}) reads pid {pid} as {state!r}, not as a state starting with {letter}")

    @staticmethod
    def _end(child: subprocess.Popen) -> None:
        with contextlib.suppress(ProcessLookupError):
            child.kill()
        child.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
