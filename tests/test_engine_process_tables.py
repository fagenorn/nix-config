"""The engine's process tables come from the system `ps`, not from the `ps` first on PATH (#2576).

The claude-code package puts a procps `ps` first on PATH whose state column loses its first letter. A fake `ps` printing that
fault for two real children (a stopped one and an unreaped zombie) stands first on PATH, and `engine_stop._walk` and
`engine_strays._table` must still list the stopped child and leave out the zombie.
"""

from __future__ import annotations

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

from agent_tools.delivery import engine_stop, engine_strays

TIER = "integration"  # the case starts real children and reads the system ps

STATE_SECONDS = 15
# The test's own spelling of the system ps, not the engine's constant, so it also runs on a tree without that constant.
PS = next((path for path in ("/bin/ps", "/usr/bin/ps", "/run/current-system/sw/bin/ps") if os.path.exists(path)), "/bin/ps")

FAKE_PS = """#!{python}
import sys
ROWS = {rows!r}
columns = sys.argv[-1]
if sys.argv[1:3] != ["-A", "-o"] or columns not in ROWS:
    sys.exit(1)
for line in ROWS[columns]:
    print(line)
"""


def system_ps(pid: int, columns: str) -> str:
    """`columns` of `pid` as the system ps prints them, whitespace-joined."""
    done = subprocess.run([PS, "-o", columns, "-p", str(pid)], stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=10, check=False)
    return " ".join(done.stdout.split())


def until_state(pid: int, letter: str) -> str:
    """The state of `pid` through the system ps once it starts with `letter`; fails when it never does."""
    deadline = time.monotonic() + STATE_SECONDS
    state = ""
    while time.monotonic() < deadline:
        state = system_ps(pid, "stat=")
        if state.startswith(letter):
            return state
        time.sleep(0.05)
    raise AssertionError(f"the system ps ({PS}) reads pid {pid} as {state!r}, not as a state starting with {letter}")


class PathPsTableTest(unittest.TestCase):
    def test_a_ps_first_on_path_that_drops_the_state_letter_leaves_a_stopped_child_listed_and_a_zombie_out(self):
        stopped = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"], stdin=subprocess.DEVNULL)
        zombie = subprocess.Popen([sys.executable, "-c", "pass"], stdin=subprocess.DEVNULL)  # never waited for
        for child in (stopped, zombie):
            self.addCleanup(self._end, child)
        os.kill(stopped.pid, signal.SIGSTOP)
        until_state(stopped.pid, "T")
        until_state(zombie.pid, "Z")

        uid = os.getuid()
        walk_rows, table_rows = [], []
        for child, dropped in ((stopped, ""), (zombie, "s")):
            ppid, pgid, tty = (system_ps(child.pid, f"{column}=") for column in ("ppid", "pgid", "tty"))
            walk_rows.append(f"{child.pid} {ppid} {pgid} {dropped}")
            table_rows.append(f"{child.pid} {ppid} {uid} {pgid} {tty or '?'} {dropped}")
        rows = {"pid=,ppid=,pgid=,stat=": walk_rows, "pid=,ppid=,uid=,pgid=,tty=,stat=": table_rows}

        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        fake = directory / "ps"
        fake.write_text(FAKE_PS.format(python=sys.executable, rows=rows), encoding="utf-8")
        fake.chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{directory}{os.pathsep}{os.environ['PATH']}"}):
            self.assertEqual(shutil.which("ps"), str(fake))
            walked = engine_stop._walk()
            table = engine_strays._table()

        self.assertIsNotNone(walked)
        self.assertIsNotNone(table)
        self.assertIn(stopped.pid, walked, "the stopped child is missing from the engine_stop walk")
        self.assertNotIn(zombie.pid, walked, "the zombie child is listed as live by the engine_stop walk")
        self.assertIn(stopped.pid, table, "the stopped child is missing from the engine_strays table")
        self.assertNotIn(zombie.pid, table, "the zombie child is listed as live by the engine_strays table")

    @staticmethod
    def _end(child: subprocess.Popen) -> None:
        with contextlib.suppress(ProcessLookupError):
            child.kill()
        child.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
