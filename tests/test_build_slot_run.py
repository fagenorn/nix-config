"""`build-slot run` (#2511): a command started inside one of the host's build slots, waiting in line for a free one."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.hosts import build_slot, build_slot_run

TIER = "fast"  # standard library only; the holder and the wrapper are small child processes

REPO_ROOT = Path(__file__).resolve().parents[1]
HOLDER = REPO_ROOT / "tests/fixtures/build-slot/holder.py"
PROBE = """
import os, sys
from agent_tools.hosts import build_slot
open(sys.argv[1], "w").write(str(build_slot.inherited(os.environ)))
print("probe-output")
"""
# A stand-in for `dotnet build`: it leaves a server that keeps the slot's descriptor, as VBCSCompiler does, unless the
# compiler server and node reuse are off.
DOTNET_BUILD = """
import os, subprocess, sys
from agent_tools.hosts import build_slot
if (os.environ.get("UseSharedCompilation"), os.environ.get("MSBUILDDISABLENODEREUSE")) != ("false", "1"):
    server = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], pass_fds=build_slot.fds(),
                              start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL)
    open(sys.argv[1], "w").write(str(server.pid))
"""


class BuildSlotRunTest(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)
        self.slots = self.tmp / "slots"
        self.procs: list[subprocess.Popen] = []
        self.addCleanup(self.kill_all)
        patched = mock.patch.dict(os.environ, {build_slot.DIR_ENV: str(self.slots)})
        patched.start()
        self.addCleanup(patched.stop)
        os.environ.pop(build_slot.ENV, None)

    def kill_all(self) -> None:
        for process in self.procs:
            process.kill()
            process.wait()
            for pipe in (process.stdout, process.stderr):
                if pipe is not None:
                    pipe.close()

    def home(self, name: str, build_slots: int | None = None) -> Path:
        home = self.tmp / f"home-{name}"
        target = home / ".agents/share/host-declaration.json"
        target.parent.mkdir(parents=True)
        if build_slots is not None:
            declaration = json.loads((REPO_ROOT / "home/common/agent-skills/host-declarations/eleven-m5.json").read_text())
            target.write_text(json.dumps({**declaration, "build_slots": build_slots}))
        return home

    def env(self, home: Path) -> dict[str, str]:
        return {**os.environ, "HOME": str(home), "PYTHONPATH": str(REPO_ROOT / "python")}

    def test_with_every_slot_held_the_command_waits_and_starts_only_once_a_slot_frees_then_frees_it(self) -> None:
        ready = self.tmp / "ready"
        holder = subprocess.Popen([sys.executable, str(HOLDER), "1", str(ready)], env=self.env(self.home("holder")))
        self.procs.append(holder)
        deadline = time.monotonic() + 30
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(ready.exists(), "the holder never held the slot")

        marker = self.tmp / "marker"
        wrapped = subprocess.Popen(
            [sys.executable, "-m", "agent_tools.hosts.build_slot_run", "run", "--",
             sys.executable, "-c", PROBE, str(marker)],
            env=self.env(self.home("agent", build_slots=1)), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.procs.append(wrapped)
        lines: list[str] = []
        waiting = threading.Event()

        def read_stderr() -> None:
            for line in wrapped.stderr:
                lines.append(line.rstrip("\n"))
                if line.rstrip("\n") == build_slot_run.WAITING_LINE.format(count=1):
                    waiting.set()

        reader = threading.Thread(target=read_stderr)
        reader.start()
        self.addCleanup(reader.join, 30)
        self.assertTrue(waiting.wait(30), f"no waiting line on stderr: {lines}")
        self.assertFalse(marker.exists(), "the probe ran while the only slot was held")
        self.assertIsNone(wrapped.poll())

        holder.kill()
        holder.wait()
        output = wrapped.stdout.read()
        self.assertEqual(wrapped.wait(30), 0)
        reader.join(30)

        self.assertEqual(output, "probe-output\n")  # nothing on stdout but the probe's own output
        self.assertEqual(marker.read_text(encoding="utf-8"), "True")  # the probe holds the slot it was passed
        self.assertEqual(lines, [build_slot_run.WAITING_LINE.format(count=1)])  # the waiting line, once
        with build_slot.take(1, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0) as slot:
            self.assertIsNotNone(slot)  # the slot is free again
        self.assertEqual([p.name for p in self.slots.glob("ticket-*")] + [p.name for p in self.slots.glob("arriving-*")], [])

    def test_a_dotnet_build_in_a_slot_leaves_no_process_holding_it_once_it_returns(self) -> None:
        server_pid = self.tmp / "server-pid"
        self.addCleanup(lambda: server_pid.exists() and os.kill(int(server_pid.read_text()), 9))
        env = {**self.env(self.home("agent", build_slots=1)), "UseSharedCompilation": "true"}  # the caller's own value
        completed = subprocess.run(
            [sys.executable, "-m", "agent_tools.hosts.build_slot_run", "run", "--",
             sys.executable, "-c", DOTNET_BUILD, str(server_pid)],
            env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        try:
            with build_slot.take(1, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0):
                pass
        except build_slot.NoBuildSlot:
            self.fail("a process the build left behind still holds the slot")
        self.assertFalse(server_pid.exists(), "the build started a compiler server")


if __name__ == "__main__":
    unittest.main()
