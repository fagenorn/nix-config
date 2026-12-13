"""`build-slot run` (#2511): a command started inside one of the host's build slots, waiting in line for a free one."""

from __future__ import annotations

import contextlib
import io
import json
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

from agent_tools.canonical import parse_rfc3339_utc
from agent_tools.delivery import verify_history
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
# What a command inside a held slot inherits: the slot, its hand-down marker and the .NET switches; the activation mark is
# the console's, and an inherited one must never reach a test.
SLOT_AND_DOTNET_ENV = (build_slot.ENV, build_slot.HANDED_ENV, build_slot.ACTIVATION_ENV, *build_slot.DOTNET_ENV)
# A command that starts a server of its own that keeps the slot's descriptor and outlives it, whatever the .NET switches.
DETACHING = """
import subprocess, sys
from agent_tools.hosts import build_slot
server = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], pass_fds=build_slot.fds(),
                          start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL)
open(sys.argv[1], "w").write(str(server.pid))
"""
# Run inside a holder's slot: a `build-slot run` of its own, then whether the slot file is still locked by someone else.
NESTED_RUN = """
import fcntl, subprocess, sys
from agent_tools.hosts import build_slot
subprocess.run([sys.executable, "-m", "agent_tools.hosts.build_slot_run", "run", "--", sys.executable, "-c", "pass"],
               pass_fds=build_slot.fds(), check=True)
path = open(sys.argv[1]).read().rsplit(":", 1)[0]
try:
    fcntl.flock(open(path), fcntl.LOCK_EX | fcntl.LOCK_NB)
    print("freed")
except BlockingIOError:
    print("held")
"""


# The outer command runs a `build-slot run` of its own inside the slot it holds, lives long enough for a footprint read,
# and exits 3.
OUTER_AND_NESTED = """
import subprocess, sys, time
from agent_tools.hosts import build_slot
subprocess.run([sys.executable, "-m", "agent_tools.hosts.build_slot_run", "run", "--", sys.executable, "-c", "pass"],
               pass_fds=build_slot.fds(), check=True)
time.sleep(0.5)
sys.exit(3)
"""
GIB = 1 << 30
FOOTPRINT_REPORT = {"unit": "byte", "bytes per unit": 1, "errors": [], "total footprint": 3 * GIB, "processes": []}


class BuildSlotRunTest(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)
        self.slots = self.tmp / "slots"
        self.procs: list[subprocess.Popen] = []
        self.addCleanup(self.kill_all)
        self.history = self.tmp / "verify-slots" / "history.jsonl"
        footprint = self.tmp / "footprint"
        footprint.write_text(  # answers every read with one report, as `footprint -j <file>` would
            '#!/bin/sh\nwhile [ $# -gt 0 ]; do if [ "$1" = "-j" ]; then dest="$2"; fi; shift; done\n'
            f"printf '%s' '{json.dumps(FOOTPRINT_REPORT)}' > \"$dest\"\n")
        footprint.chmod(0o755)
        patched = mock.patch.dict(os.environ, {
            build_slot.DIR_ENV: str(self.slots), "VERIFY_SLOT_DIR": str(self.history.parent),
            "VERIFY_SLOT_FOOTPRINT": str(footprint), "VERIFY_SLOT_TREE_SECONDS": "0.05,0.2"})
        patched.start()
        self.addCleanup(patched.stop)
        for name in (*SLOT_AND_DOTNET_ENV, "AGENT_TREE_SAMPLED"):  # the proof itself may run inside a held, sampled slot
            os.environ.pop(name, None)

    def kill_all(self) -> None:
        for process in self.procs:
            process.kill()
            process.wait()
            for pipe in (process.stdout, process.stderr):
                if pipe is not None:
                    pipe.close()

    def home(self, name: str, build_slots: int | None = None, **extra: object) -> Path:
        home = self.tmp / f"home-{name}"
        target = home / ".agents/share/host-declaration.json"
        target.parent.mkdir(parents=True)
        if build_slots is not None:
            declaration = json.loads((REPO_ROOT / "home/common/agent-skills/host-declarations/eleven-m5.json").read_text())
            declaration.pop("memory_budget_gib")  # these tests drive the count; the pool has its own tests
            target.write_text(json.dumps({**declaration, "build_slots": build_slots, **extra}))
        return home

    def env(self, home: Path) -> dict[str, str]:
        inherited = {name: value for name, value in os.environ.items() if name not in SLOT_AND_DOTNET_ENV}
        return {**inherited, "HOME": str(home), "PYTHONPATH": str(REPO_ROOT / "python")}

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

    def test_the_slot_is_free_the_moment_the_command_returns_whatever_a_detached_child_kept_open(self) -> None:
        server_pid = self.tmp / "server-pid"
        self.addCleanup(lambda: server_pid.exists() and os.kill(int(server_pid.read_text()), 9))
        completed = subprocess.run(
            [sys.executable, "-m", "agent_tools.hosts.build_slot_run", "run", "--",
             sys.executable, "-c", DETACHING, str(server_pid)],
            env=self.env(self.home("agent", build_slots=1)), capture_output=True, text=True, timeout=60)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        os.kill(int(server_pid.read_text()), 0)  # the child is alive, with the slot's descriptor open
        try:
            with build_slot.take(1, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0):
                pass
        except build_slot.NoBuildSlot:
            self.fail("the slot stayed held after the command returned")

    def test_a_run_inside_a_slot_its_caller_holds_leaves_that_slot_held_when_it_returns(self) -> None:
        ready = self.tmp / "ready"
        home = self.home("agent", build_slots=1)
        outer = subprocess.Popen(
            [sys.executable, str(HOLDER), "1", str(ready), sys.executable, "-c", NESTED_RUN, str(ready)],
            env=self.env(home), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.procs.append(outer)
        stdout, stderr = outer.communicate(timeout=60)
        self.assertEqual((outer.returncode, stdout), (0, "held\n"), stderr)

    def test_a_declaration_the_validator_refuses_runs_the_command_with_no_bound_and_a_warning(self) -> None:
        home = self.home("agent", build_slots=1)
        target = home / ".agents/share/host-declaration.json"
        target.write_text(json.dumps({**json.loads(target.read_text()), "member_the_tree_dropped": 1}))
        completed = subprocess.run(
            [sys.executable, "-m", "agent_tools.hosts.build_slot_run", "run", "--",
             sys.executable, "-c", "print('ran'); raise SystemExit(7)"],
            env=self.env(home), capture_output=True, text=True, timeout=60)
        self.assertEqual((completed.returncode, completed.stdout), (7, "ran\n"))  # the command ran, and its code is the result
        self.assertTrue(completed.stderr.startswith("build-slot: the host declaration is unusable ("), completed.stderr)
        self.assertTrue(completed.stderr.endswith("); running with no build bound\n"), completed.stderr)

    def test_a_command_that_holds_no_slot_gets_no_dotnet_switches_of_its_own(self) -> None:
        show = "import os; print(os.environ.get('UseSharedCompilation'), os.environ.get('MSBUILDDISABLENODEREUSE'))"
        for name, build_slots, expected in (("unbounded", None, "true None\n"), ("bounded", 1, "false 1\n")):
            with self.subTest(host=name):
                completed = subprocess.run(
                    [sys.executable, "-m", "agent_tools.hosts.build_slot_run", "run", "--", sys.executable, "-c", show],
                    env={**self.env(self.home(name, build_slots=build_slots)), "UseSharedCompilation": "true"},
                    capture_output=True, text=True, timeout=60)
                self.assertEqual((completed.returncode, completed.stdout), (0, expected), completed.stderr)

    def test_a_memory_budget_host_with_no_floor_record_still_bounds_the_command_and_says_it_counts_four(self) -> None:
        show = "import os; print(os.environ.get('UseSharedCompilation'), os.environ.get('MSBUILDDISABLENODEREUSE'))"
        absent = {"floor_record": str(self.tmp / "absent-floor.json"), "default_run_gib": 3, "repository_run_gib": {}}
        completed = subprocess.run(
            [sys.executable, "-m", "agent_tools.hosts.build_slot_run", "run", "--", sys.executable, "-c", show],
            env={**self.env(self.home("budgeted", build_slots=1, memory_budget_gib=30, verify_memory=absent)), "UseSharedCompilation": "true"},
            capture_output=True, text=True, timeout=60)
        self.assertEqual((completed.returncode, completed.stdout), (0, "false 1\n"))
        self.assertEqual(completed.stderr, "build-slot: the floor record is missing; admitting four at a time, 10 s apart, until it can be read\n")

    def test_a_run_that_takes_a_slot_appends_one_record_and_a_run_inside_it_appends_none(self) -> None:
        completed = subprocess.run(
            [sys.executable, "-m", "agent_tools.hosts.build_slot_run", "run", "--",
             sys.executable, "-c", OUTER_AND_NESTED],
            env=self.env(self.home("agent", build_slots=1)), cwd=self.tmp, capture_output=True, text=True, timeout=60)
        self.assertEqual(completed.returncode, 3, completed.stderr)
        records, skipped = verify_history.read(self.history)
        self.assertEqual((len(records), skipped), (1, 0))
        record = records[0]
        self.assertEqual(record["lane"], "build-slot")
        self.assertEqual(record["exit"], 3)
        self.assertEqual(record["command"], f"{sys.executable} -c import")  # the outer run's, cut to three words
        self.assertGreaterEqual(record["held_seconds"], 0.5)  # the outer command's sleep, so not the nested run's hold
        self.assertLess(record["waited_seconds"], 30)
        self.assertEqual(record["tree_peak_bytes"], 3 * GIB)
        started = parse_rfc3339_utc(record["started"])
        peak_at = parse_rfc3339_utc(record["tree_peak_at"])
        self.assertLessEqual(started, peak_at)

    def logging_footprint(self) -> Path:
        """A fixture footprint that appends its arguments to a log, one line per call, and answers like the setUp one."""
        log = self.tmp / "footprint-calls"
        script = self.tmp / "logging-footprint"
        script.write_text(
            '#!/bin/sh\nwhile [ $# -gt 0 ]; do if [ "$1" = "-j" ]; then dest="$2"; fi; shift; done\n'
            f"echo call >> \"{log}\"\n"
            f"printf '%s' '{json.dumps(FOOTPRINT_REPORT)}' > \"$dest\"\n")
        script.chmod(0o755)
        return log

    def run_sleeping(self, marker: str | None, home: str) -> tuple[subprocess.CompletedProcess, dict]:
        env = {**self.env(self.home(home, build_slots=1)), "VERIFY_SLOT_FOOTPRINT": str(self.tmp / "logging-footprint")}
        if marker is not None:
            env["AGENT_TREE_SAMPLED"] = marker
        completed = subprocess.run(
            [sys.executable, "-m", "agent_tools.hosts.build_slot_run", "run", "--", sys.executable, "-c",
             "import os, time; time.sleep(0.6); print(os.environ.get('AGENT_TREE_SAMPLED', ''))"],
            env=env, cwd=self.tmp, capture_output=True, text=True, timeout=60)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        records, skipped = verify_history.read(self.history)
        self.assertEqual((len(records), skipped), (1, 0))
        return completed, records[0]

    def test_a_run_inside_an_already_sampled_command_makes_no_footprint_call_and_notes_the_outer_run(self) -> None:
        log = self.logging_footprint()
        with self.subTest(marker="a live pid"):
            completed, record = self.run_sleeping(str(os.getpid()), "live")
            self.assertFalse(log.exists(), "a run inside a sampled command read the tree")
            self.assertEqual((record["tree_peak_bytes"], record["tree_peak_at"], record["tree_peak_outer"]),
                             (None, None, True))
            self.assertEqual(completed.stdout.strip(), str(os.getpid()))  # the outer marker passes through unchanged
        self.history.unlink()
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        for name, marker in (("a dead pid", str(gone.pid)), ("no pid", "not-a-pid")):
            with self.subTest(marker=name):
                self.history.unlink(missing_ok=True)
                completed, record = self.run_sleeping(marker, name.replace(" ", "-"))
                self.assertTrue(log.exists(), "a run with no live outer sampler read nothing")
                self.assertEqual((record["tree_peak_bytes"], record["tree_peak_outer"]), (3 * GIB, False))
                self.assertRegex(completed.stdout.strip(), r"^\d+$")
                self.assertNotEqual(completed.stdout.strip(), marker)  # it exported its own pid to its command

    def test_a_run_that_samples_exports_its_own_pid_as_the_marker(self) -> None:
        wrapped = subprocess.Popen(
            [sys.executable, "-m", "agent_tools.hosts.build_slot_run", "run", "--", sys.executable, "-c",
             "import os; print(os.environ['AGENT_TREE_SAMPLED'])"],
            env=self.env(self.home("agent", build_slots=1)), cwd=self.tmp, stdout=subprocess.PIPE, text=True)
        self.procs.append(wrapped)
        self.assertEqual(wrapped.stdout.read().strip(), str(wrapped.pid))
        self.assertEqual(wrapped.wait(30), 0)

    def test_a_run_that_takes_its_slot_publishes_its_tree_reading_into_its_claim(self) -> None:
        # The command waits for the sampler's first reading to reach its own slot file, then prints the claim it holds.
        read_claim = (
            "import json, os, time\n"
            "path = os.environ['AGENT_BUILD_SLOT'].rsplit(':', 1)[0]\n"
            "deadline = time.monotonic() + {wait}\n"
            "claim = {{}}\n"
            "while time.monotonic() < deadline:\n"
            "    claim = json.loads(open(path).read() or '{{}}')\n"
            "    if claim.get('used') is not None:\n"
            "        break\n"
            "    time.sleep(0.05)\n"
            "print(json.dumps(claim))\n")
        results = {}
        for name, marker, wait in (("sampled", None, 20), ("outer sampled", str(os.getpid()), 1)):
            env = self.env(self.home(name.replace(" ", "-"), build_slots=1, memory_budget_gib=30))
            if marker is not None:
                env["AGENT_TREE_SAMPLED"] = marker  # an outer run's sampler reads this tree: this run starts none
            before = time.time()
            completed = subprocess.run(
                [sys.executable, "-m", "agent_tools.hosts.build_slot_run", "run", "--", sys.executable, "-c",
                 read_claim.format(wait=wait)],
                env=env, cwd=self.tmp, capture_output=True, text=True, timeout=60)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            results[name] = (json.loads(completed.stdout), before)

        claim, before = results["sampled"]
        self.assertEqual(claim["used"], 3 * GIB)  # the fixture footprint
        self.assertLess(time.time() - claim["used_at"], 60)
        self.assertGreaterEqual(claim["used_at"], before)
        self.assertEqual(claim["kind"], "(no repository) python3")  # nothing else of the claim changed
        self.assertEqual(claim["charge"], build_slot._DEFAULT_CHARGE)
        self.assertGreaterEqual(claim["admitted_at"], before)
        self.assertLessEqual(claim["admitted_at"], claim["used_at"])
        unsampled, _ = results["outer sampled"]
        self.assertIsNone(unsampled.get("used"))
        self.assertIsNone(unsampled.get("used_at"))

    def test_a_run_that_gives_up_waiting_appends_its_wait_and_no_hold(self) -> None:
        ready = self.tmp / "ready"
        holder = subprocess.Popen([sys.executable, str(HOLDER), "1", str(ready)], env=self.env(self.home("holder")))
        self.procs.append(holder)
        deadline = time.monotonic() + 30
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(ready.exists(), "the holder never held the slot")
        marker = self.tmp / "marker"
        command = [sys.executable, "-m", "agent_tools.hosts.build_slot_run", "run", "--wait-limit", "1", "--",
                   sys.executable, "-c", PROBE, str(marker)]
        env = self.env(self.home("agent", build_slots=1))

        def only_record(code: int) -> dict:
            self.assertFalse(marker.exists(), "the command ran without a slot")
            records, skipped = verify_history.read(self.history)
            self.assertEqual((len(records), skipped), (1, 0))
            record = records[0]
            self.assertEqual((record["lane"], record["exit"], record["held_seconds"], record["tree_peak_bytes"]),
                             ("build-slot", code, None, None))
            return record

        with self.subTest(ending="wait limit"):
            completed = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(completed.returncode, 75, completed.stderr)
            self.assertGreaterEqual(only_record(75)["waited_seconds"], 1)
        self.history.unlink()
        with self.subTest(ending="SIGTERM"):
            wrapped = subprocess.Popen(command[:5] + ["60"] + command[6:], env=env, stderr=subprocess.PIPE, text=True)
            self.procs.append(wrapped)
            self.assertEqual(wrapped.stderr.readline().rstrip("\n"), build_slot_run.WAITING_LINE.format(count=1))
            time.sleep(1.1)
            wrapped.send_signal(signal.SIGTERM)
            self.assertEqual(wrapped.wait(30), 143)
            self.assertGreaterEqual(only_record(143)["waited_seconds"], 1)

    def test_a_held_run_that_is_interrupted_appends_its_hold_and_exits_130(self) -> None:
        ready = self.tmp / "ready"
        wrapped = subprocess.Popen(
            [sys.executable, "-m", "agent_tools.hosts.build_slot_run", "run", "--", sys.executable, "-c",
             "import sys, time; open(sys.argv[1], 'w').close(); time.sleep(60)", str(ready)],
            env=self.env(self.home("agent", build_slots=1)), cwd=self.tmp, stderr=subprocess.PIPE, text=True)
        self.procs.append(wrapped)
        deadline = time.monotonic() + 30
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(ready.exists(), "the command never started")
        wrapped.send_signal(signal.SIGINT)
        self.assertEqual(wrapped.wait(30), 130, wrapped.stderr.read())
        records, skipped = verify_history.read(self.history)
        self.assertEqual((len(records), skipped), (1, 0))
        record = records[0]
        self.assertEqual((record["lane"], record["exit"]), ("build-slot", 130))
        self.assertGreater(record["held_seconds"], 0)

    def test_a_command_killed_by_a_signal_records_the_exit_code_the_run_returns(self) -> None:
        wrapped = subprocess.run(
            [sys.executable, "-m", "agent_tools.hosts.build_slot_run", "run", "--", sys.executable, "-c",
             "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"],
            env=self.env(self.home("agent", build_slots=1)), cwd=self.tmp, capture_output=True, text=True, timeout=60)
        self.assertEqual(wrapped.returncode, 128 + signal.SIGKILL, wrapped.stderr)
        records, skipped = verify_history.read(self.history)
        self.assertEqual((len(records), skipped), (1, 0))
        self.assertEqual((records[0]["lane"], records[0]["exit"]), ("build-slot", 128 + signal.SIGKILL))

    def test_a_run_whose_history_cannot_be_written_runs_and_exits_with_the_commands_code(self) -> None:
        command = [sys.executable, "-m", "agent_tools.hosts.build_slot_run", "run", "--",
                   sys.executable, "-c", "print('ran'); raise SystemExit(7)"]
        env = self.env(self.home("agent", build_slots=1))
        elsewhere = self.tmp / "elsewhere"
        elsewhere.write_text("")
        self.history.parent.mkdir()
        self.history.symlink_to(elsewhere)  # the history never follows a link
        broken = self.tmp / "not-a-directory"
        broken.write_text("")
        for case, environment, path in (
                ("a history that is a link", env, self.history),
                ("a slot directory that is a file", {**env, "VERIFY_SLOT_DIR": str(broken)}, broken / "history.jsonl")):
            with self.subTest(case):
                completed = subprocess.run(command, env=environment, cwd=self.tmp, capture_output=True, text=True, timeout=60)
                self.assertEqual((completed.returncode, completed.stdout), (7, "ran\n"), completed.stderr)
                lost = [line for line in completed.stderr.splitlines() if line.startswith("build-slot: cannot record")]
                self.assertEqual(len(lost), 1, completed.stderr)
                self.assertTrue(lost[0].startswith(f"build-slot: cannot record this run in {path}: "), lost[0])
                self.assertNotIn("cannot take a build slot", completed.stderr)
        self.assertEqual(elsewhere.read_text(), "")

    def test_a_run_marked_as_the_activation_holds_its_slot_as_the_activation_and_its_command_does_not_see_the_mark(self) -> None:
        seen = self.tmp / "seen"
        command = [sys.executable, "-c",
                   f"import os; open({str(seen)!r}, 'w').write(os.environ.get({build_slot.ACTIVATION_ENV!r}, 'absent'))"]
        with mock.patch.object(build_slot, "declared", return_value=1), \
                mock.patch.object(build_slot, "hold", wraps=build_slot.hold) as hold:
            with mock.patch.dict(os.environ, {build_slot.ACTIVATION_ENV: "1"}):
                self.assertEqual(build_slot_run.run_command(command, 5), 0)
            marked = hold.call_args.kwargs["activation"]
            marked_sees = seen.read_text(encoding="utf-8")
            self.assertEqual(build_slot_run.run_command(command, 5), 0)
            unmarked = hold.call_args.kwargs["activation"]
        self.assertEqual((marked, marked_sees, unmarked), (True, "absent", False))

    def test_a_waiter_on_a_pool_host_is_told_no_count_of_slots_where_a_host_with_none_is_told_its_count(self) -> None:
        @contextlib.contextmanager
        def waiting(*_args, on_wait, on_waited, **_kwargs):
            on_wait()
            on_waited()
            yield None

        said: dict[str, str] = {}
        for host, pooled in (("pool", True), ("counted", False)):
            with mock.patch.object(build_slot, "declared", return_value=12), \
                    mock.patch.object(build_slot, "pooled", return_value=pooled), \
                    mock.patch.object(build_slot, "hold", waiting), contextlib.redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(build_slot_run.run_command([sys.executable, "-c", "pass"], 5), 0)
            said[host] = stderr.getvalue()

        self.assertEqual(said["pool"], "")
        self.assertEqual(said["counted"], build_slot_run.WAITING_LINE.format(count=12) + "\n")

    def test_a_run_on_a_pool_host_that_gives_up_says_no_room_above_the_memory_floor_came_free(self) -> None:
        @contextlib.contextmanager
        def none_free(*_args, **_kwargs):
            raise build_slot.NoBuildSlot(12, 7)
            yield  # pragma: no cover

        said: dict[str, tuple[int, str]] = {}
        for host, pooled in (("pool", True), ("counted", False)):
            with mock.patch.object(build_slot, "declared", return_value=12), \
                    mock.patch.object(build_slot, "pooled", return_value=pooled), \
                    mock.patch.object(build_slot, "hold", none_free), contextlib.redirect_stderr(io.StringIO()) as stderr:
                code = build_slot_run.run_command([sys.executable, "-c", "pass"], 7)
            said[host] = (code, stderr.getvalue())

        self.assertEqual(said["pool"], (75, "build-slot: no room above the memory floor of this host came free within 7s; nothing ran\n"))
        self.assertNotIn("no build slot came free", said["pool"][1])
        self.assertNotIn("memory budget", said["pool"][1])
        self.assertEqual(said["counted"], (75, build_slot_run.NO_SLOT_LINE.format(limit=7) + "\n"))


if __name__ == "__main__":
    unittest.main()
