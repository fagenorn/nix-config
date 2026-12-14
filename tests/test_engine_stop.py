"""Contract tests for the stop request of `engine stop` and the polled waits it ends (#1524).

A stop request is a file in the run directory bound to the lock holder it names; a command step or
a session polls it while its process group runs, and a request ends that group with `Stopped`.
Every case that starts a process runs the stand-in project command or a launcher stand-in.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import io
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.canonical import parse_rfc3339_utc
from agent_tools.delivery.engine_guard import Hook, Unavailable
from agent_tools.delivery import (
    engine, engine_commands, engine_core, engine_ledger, engine_process_events, engine_session,
    engine_shell, engine_stop,
)
from tests.engine_guards import standin_guard
from tests.test_process_wait_allowance import PROCESS_WAIT_SECONDS
from tests.test_engine_commands import project, table
from tests.test_engine_deliver_on_dotnet import ANY_SENTENCE, EngineProject, step
from tests.test_engine_keep_alive import KEEP_ALIVE
from tests.test_engine_session import (
    LAUNCHER_STANDIN, RESULT_API_ERROR, STUB, RESULT_MISSING, RESULT_NORMAL, after,
    copy_roles, install_answers, install_stub, one_step,
)

TIER = "integration"  # the polled cases start process groups

HOLDER = {"pid": 42, "started": "2026-11-22T00:00:00Z"}


def gone(test: unittest.TestCase, pid: int, *, group: bool = False, seconds: float = PROCESS_WAIT_SECONDS) -> None:
    deadline = time.monotonic() + seconds
    probe = os.killpg if group else os.kill
    while True:
        try:
            probe(pid, 0)
        except ProcessLookupError:
            return
        if time.monotonic() > deadline:
            test.fail(f"{'group' if group else 'process'} {pid} is still alive")
        time.sleep(0.05)


def reap(pid: int) -> None:
    for kill in (os.killpg, os.kill):
        try:
            kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def reap_from(pidfile: Path) -> None:
    """Reap every pid the file names: one pid or several, whitespace apart; a missing or half-written file reaps none."""
    try:
        words = pidfile.read_text().split()
    except FileNotFoundError:
        return
    for word in words:
        try:
            reap(int(word))
        except ValueError:
            pass


class StopRequestTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_a_request_answers_only_for_the_holder_it_names(self):
        directory = self.dir
        with self.subTest("no file"):
            self.assertFalse(engine_stop.requested(directory, HOLDER))
        engine_stop.write_request(directory, HOLDER)
        with self.subTest("written for the holder"):
            self.assertTrue(engine_stop.requested(directory, HOLDER))
        with self.subTest("another pid"):
            self.assertFalse(engine_stop.requested(directory, {**HOLDER, "pid": 43}))
        with self.subTest("another start"):
            self.assertFalse(engine_stop.requested(
                directory, {**HOLDER, "started": "2026-11-22T00:00:01Z"}))
        engine_stop.clear(directory)
        with self.subTest("cleared"):
            self.assertFalse(engine_stop.requested(directory, HOLDER))
            self.assertFalse(engine_stop.request_path(directory).exists())
            engine_stop.clear(directory)
        for label, text, holder in (
                ("not json", "not json", HOLDER),
                ("not an object", "[1]", HOLDER),
                ("duplicate key", '{"pid":42,"pid":42,"started":"2026-11-22T00:00:00Z"}', HOLDER),
                ("a bool pid", '{"pid": true, "started": "S"}', {"pid": 1, "started": "S"})):
            with self.subTest(label):
                engine_stop.request_path(directory).write_text(text)
                self.assertFalse(engine_stop.requested(directory, holder))

    def test_a_request_file_that_cannot_be_read_is_an_error_not_an_absent_request(self):
        engine_stop.request_path(self.dir).mkdir()  # reading a directory raises an OSError
        with self.assertRaises(OSError):
            engine_stop.requested(self.dir, HOLDER)

    def test_write_request_publishes_only_the_request_file(self):
        path = engine_stop.write_request(self.dir, {"pid": 7, "started": "2026-11-22T00:00:00Z"})
        self.assertEqual(path, engine_stop.request_path(self.dir))
        self.assertEqual(os.listdir(self.dir), ["stop-request"])
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        document = json.loads(path.read_text())
        self.assertEqual(set(document), {"at", "pid", "started"})
        self.assertEqual((document["pid"], document["started"]), (7, "2026-11-22T00:00:00Z"))
        parse_rfc3339_utc(document["at"])
        engine_stop.write_request(self.dir, {"pid": 8, "started": "X"})
        self.assertEqual(os.listdir(self.dir), ["stop-request"])
        self.assertEqual(json.loads(path.read_text())["pid"], 8)


class StopPollTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.pidfile = self.dir / "grandchild"
        self.addCleanup(reap_from, self.pidfile)
        self.begun: float | None = None
        self.started: list[tuple[int, int]] = []
        self.allow = Hook(str(standin_guard(self.dir, "allow", "allow",
                                            str(self.dir / "allow.log"))), 5)

    def on_start(self, pid: int) -> None:
        self.addCleanup(reap, pid)
        self.started.append((pid, os.getpgid(pid)))
        self.begun = time.monotonic()

    def stop_soon(self) -> bool:
        return (self.begun is not None and self.pidfile.exists()
                and bool(self.pidfile.read_text()) and time.monotonic() - self.begun > 1)

    def hold(self, **keywords):
        entry = project("hold", str(self.pidfile), "0", cwd=self.tmp.name)
        began = time.monotonic()
        try:
            return engine_commands.run(table(hold=entry), "hold", None, (), guard=self.allow,
                                       on_start=self.on_start, **keywords)
        finally:
            self.elapsed = time.monotonic() - began

    def test_a_stop_ends_a_running_commands_whole_group(self):
        with self.assertRaises(engine_stop.Stopped):
            self.hold(stop=self.stop_soon)
        self.assertLess(self.elapsed, 10)
        self.assertEqual(len(self.started), 1)
        pid, pgid = self.started[0]
        self.assertEqual(pgid, pid)
        self.assertNotEqual(pgid, os.getpgrp())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        gone(self, int(self.pidfile.read_text()))

    def test_a_stop_during_the_guard_wait_reaps_the_guard_and_starts_no_command(self):
        pids = self.dir / "guard.pids"
        sleeper = Hook(str(standin_guard(self.dir, "sleeper", "sleep-away", str(pids))), 30)
        entry = project("hold", str(self.pidfile), "0", cwd=self.tmp.name)
        self.addCleanup(lambda: [reap(int(word)) for word in pids.read_text().split()]
                        if pids.exists() else None)
        began = time.monotonic()
        with self.assertRaises(engine_stop.Stopped):
            engine_commands.run(table(hold=entry), "hold", None, (), guard=sleeper,
                                on_start=self.on_start,
                                stop=lambda: len(pids.read_text().split()) == 2
                                if pids.exists() else False)
        self.assertLess(time.monotonic() - began, 10, "the guard wait did not poll the stop")
        guard_pid, child_pid = (int(word) for word in pids.read_text().split())
        gone(self, guard_pid)
        gone(self, child_pid)
        self.assertEqual(self.started, [])
        self.assertFalse(self.pidfile.exists())

    def test_a_stop_is_honored_before_a_guard_refusal_is_returned(self):
        refuse = Hook(str(standin_guard(self.dir, "refuse", "refuse", str(self.dir / "r.log"),
                                        "not allowed")), 5)
        entry = project("hold", str(self.pidfile), "0", cwd=self.tmp.name)
        for label, guard in (("a refusing guard", refuse),
                             ("an unusable guard", Unavailable("no"))):
            with self.subTest(label), self.assertRaises(engine_stop.Stopped):
                engine_commands.run(table(hold=entry), "hold", None, (), guard=guard,
                                    on_start=self.on_start, stop=lambda: True)
        self.assertEqual(self.started, [])

    def test_a_stop_ends_a_timed_command_before_its_timeout(self):
        with self.assertRaises(engine_stop.Stopped):
            self.hold(stop=self.stop_soon, timeout=60)
        self.assertLess(self.elapsed, 20)
        gone(self, int(self.pidfile.read_text()))

    def test_a_timed_command_polled_for_a_stop_still_times_out(self):
        ran = self.hold(stop=lambda: False, timeout=2)
        self.assertEqual(ran.outcome, engine_commands.TIMED_OUT)
        self.assertLess(self.elapsed, 20)
        self.assertIn(b"marker-hold", ran.stdout)
        gone(self, int(self.pidfile.read_text()))

    def test_a_command_polled_for_a_stop_runs_to_its_end_as_before(self):
        entry = project("verdict", "renewed", "0", cwd=self.tmp.name)
        for keywords in ({"timeout": 60}, {}):
            with self.subTest(**keywords):
                ran = engine_commands.run(
                    table(verdict=entry), "verdict", None, (("run.issue", 5),),
                    guard=self.allow, on_start=lambda pid: None, stop=lambda: False, **keywords)
                self.assertEqual(ran.stdout, b'{"argv":["5"],"verdict":"renewed"}\n')
                self.assertEqual(ran.stderr, b"")
                self.assertEqual((ran.outcome, ran.exit_code), ("renewed", 0))

    def test_a_request_made_before_a_fast_command_ends_is_never_graded_past(self):
        entry = project("verdict", "renewed", "0", cwd=self.tmp.name)
        for keywords in ({}, {"timeout": 60}):
            with self.subTest("requested while it runs", **keywords):
                started: list[int] = []
                with self.assertRaises(engine_stop.Stopped):
                    engine_commands.run(
                        table(verdict=entry), "verdict", None, (("run.issue", 5),),
                        guard=self.allow, on_start=started.append, stop=lambda: bool(started),
                        **keywords)
                self.assertEqual(len(started), 1)
                gone(self, started[0], group=True)
            with self.subTest("requested before it starts", **keywords):
                started = []
                with self.assertRaises(engine_stop.Stopped):
                    engine_commands.run(
                        table(verdict=entry), "verdict", None, (("run.issue", 5),),
                        guard=self.allow, on_start=started.append, stop=lambda: True, **keywords)
                self.assertEqual(started, [])

    def test_a_request_made_before_a_fast_session_ends_is_never_graded_past(self):
        argv = [sys.executable, "-c", "pass"]
        started: list[int] = []
        with self.assertRaises(engine_stop.Stopped):
            engine_session.launch(argv, self.tmp.name, "p", on_start=started.append,
                                  stop=lambda: bool(started))
        self.assertEqual(len(started), 1)
        started.clear()
        with self.assertRaises(engine_stop.Stopped):
            engine_session.launch(argv, self.tmp.name, "p", on_start=started.append,
                                  stop=lambda: True)
        self.assertEqual(started, [])

    def test_a_stopped_session_does_not_wait_for_a_descendant_outside_its_group(self):
        code = ("import subprocess,sys,time; subprocess.Popen([sys.executable, '-c', "
                "\"import os,sys,time; open(sys.argv[1], 'w').write(str(os.getpid())); "
                "time.sleep(3600)\", sys.argv[1]], start_new_session=True); time.sleep(3600)")
        timer = threading.Timer(10, reap_from, args=(self.pidfile,))  # frees the pipe if it hangs
        self.addCleanup(timer.cancel)
        timer.start()
        launcher: list[int] = []

        def on_start(pid: int) -> None:
            self.addCleanup(reap, pid)
            launcher.append(pid)

        began = time.monotonic()
        with self.assertRaises(engine_stop.Stopped):
            engine_session.launch([sys.executable, "-c", code, str(self.pidfile)], self.tmp.name,
                                  "p", on_start=on_start, stop=lambda: pid_in(self.pidfile))
        self.assertLess(time.monotonic() - began, 8, "the pipes' far end held the stop open")
        gone(self, launcher[0], group=True)

    def test_a_failing_on_start_does_not_wait_for_a_child_holding_the_pipe(self):
        entry = project("hold", str(self.pidfile), "1", cwd=self.tmp.name)  # the child escapes the group
        timer = threading.Timer(10, reap_from, args=(self.pidfile,))  # frees the pipe if it hangs
        self.addCleanup(timer.cancel)
        timer.start()
        launcher: list[int] = []

        def refuse(pid: int) -> None:
            self.addCleanup(reap, pid)
            launcher.append(pid)
            until(self, lambda: pid_in(self.pidfile))
            raise OSError("the ledger refused the event")

        began = time.monotonic()
        with self.assertRaises(OSError):
            engine_commands.run(table(hold=entry), "hold", None, (), guard=self.allow,
                                on_start=refuse)
        self.assertLess(time.monotonic() - began, 8, "the child held the callback failure open")
        gone(self, launcher[0], group=True)

    def test_ending_a_group_whose_unreaped_leader_refuses_the_signal_still_reaps_it(self):
        # macOS answers EPERM to a signal sent to an unreaped zombie: wait until the leader is one
        process = subprocess.Popen(["true"], start_new_session=True, stdout=subprocess.PIPE)
        self.addCleanup(process.wait)
        os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT)
        engine_stop.end_group(process)
        self.assertEqual(process.returncode, 0)
        self.assertTrue(process.stdout.closed)

    def test_a_failing_on_start_still_surfaces_when_the_exited_leader_refuses_the_signal(self):
        entry = project("true", cwd=self.tmp.name)

        def refuse(pid: int) -> None:
            raise RuntimeError("the ledger refused the event")

        with mock.patch.object(engine_stop.os, "killpg", side_effect=PermissionError):
            with self.assertRaises(RuntimeError):
                engine_commands.run(table(quick=entry), "quick", None, (), guard=self.allow,
                                    on_start=refuse)

    def test_a_sigterm_to_the_engine_ends_a_running_commands_whole_group(self):
        entry = project("hold", str(self.pidfile), "0", cwd=self.tmp.name)

        def probe(signum, frame):
            raise RuntimeError("the SIGTERM reached the handler the command run left in place")

        before = signal.signal(signal.SIGTERM, probe)
        self.addCleanup(signal.signal, signal.SIGTERM, before)

        def on_start(pid: int) -> None:
            self.addCleanup(reap, pid)
            self.started.append((pid, os.getpgid(pid)))

            def terminate() -> None:
                until(self, lambda: pid_in(self.pidfile))
                os.kill(os.getpid(), signal.SIGTERM)

            threading.Thread(target=terminate, daemon=True).start()

        with self.assertRaises(SystemExit) as raised:
            engine_commands.run(table(hold=entry), "hold", None, (), guard=self.allow,
                                on_start=on_start)
        self.assertEqual(raised.exception.code, 143)
        self.assertIs(signal.getsignal(signal.SIGTERM), probe)
        gone(self, self.started[0][0], group=True)
        gone(self, int(self.pidfile.read_text()))

    def test_a_stop_ends_a_running_sessions_whole_group(self):
        before = signal.getsignal(signal.SIGTERM)
        launcher: list[int] = []

        def on_start(pid: int) -> None:
            self.addCleanup(reap, pid)
            launcher.append(pid)

        def stop() -> bool:
            return self.pidfile.exists() and bool(self.pidfile.read_text())

        began = time.monotonic()
        with self.assertRaises(engine_stop.Stopped):
            engine_session.launch([sys.executable, "-c", LAUNCHER_STANDIN, str(self.pidfile)],
                                  self.tmp.name, "p", on_start=on_start, stop=stop)
        self.assertLess(time.monotonic() - began, 15)
        gone(self, launcher[0], group=True)
        gone(self, int(self.pidfile.read_text()))
        self.assertIs(signal.getsignal(signal.SIGTERM), before)

    def test_a_session_polled_for_a_stop_reads_its_whole_prompt(self):
        code = "import sys,time; time.sleep(1.5); data = sys.stdin.buffer.read(); print(len(data))"
        launched = engine_session.launch([sys.executable, "-c", code], self.tmp.name,
                                         "x" * 1_000_000, on_start=lambda pid: None,
                                         stop=lambda: False)
        self.assertEqual(launched.exit_code, 0)
        self.assertEqual(launched.stdout, b"1000000\n")

    def test_a_pause_with_no_stop_sleeps_once(self):
        with mock.patch("time.sleep") as sleep:
            engine_stop.pause(30, None)
        self.assertEqual([c.args for c in sleep.call_args_list], [(30,)])

    def test_a_pause_never_stopped_sleeps_its_whole_time_in_slices(self):
        with mock.patch("time.sleep") as sleep:
            engine_stop.pause(1.2, lambda: False)
        slices = [c.args[0] for c in sleep.call_args_list]
        self.assertEqual(len(slices), 3)
        self.assertTrue(all(piece <= engine_stop.POLL_SECONDS for piece in slices))
        self.assertAlmostEqual(sum(slices), 1.2)

    def test_a_pause_raises_stopped_once_a_stop_is_requested(self):
        calls = []

        def stop() -> bool:
            calls.append(None)
            return len(calls) >= 3

        with mock.patch("time.sleep") as sleep:
            with self.assertRaises(engine_stop.Stopped):
                engine_stop.pause(30, stop)
        self.assertEqual([c.args for c in sleep.call_args_list], [(0.5,), (0.5,)])


def reap_recorded(engine_project: EngineProject) -> None:
    for run in engine_project.runs():
        for event in engine_project.events(run):
            if event["event"] == "process_started":
                reap(event["pid"])


def until(test: unittest.TestCase, predicate, seconds: float = PROCESS_WAIT_SECONDS) -> None:
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() > deadline:
            test.fail("the condition did not come true in time")
        time.sleep(0.05)


def pid_in(path: Path) -> bool:
    return path.exists() and bool(path.read_text().strip())


TRAPPING_ROOT = (
    "import os,signal,subprocess,sys,time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(3600)'],\n"
    "                         start_new_session=True)\n"
    "open(sys.argv[1], 'w').write(f'{os.getpid()} {child.pid}')\n"
    "time.sleep(3600)\n")


class EndTreeTest(unittest.TestCase):
    def test_ending_a_tree_kills_a_member_that_traps_sigterm_and_its_child_in_a_new_session(self):
        with tempfile.TemporaryDirectory() as name:
            pidfile = Path(name) / "pids"
            root = subprocess.Popen([sys.executable, "-c", TRAPPING_ROOT, str(pidfile)],
                                    start_new_session=True, stdin=subprocess.DEVNULL)
            self.addCleanup(root.wait)
            self.addCleanup(reap_from, pidfile)
            self.addCleanup(reap, root.pid)
            until(self, lambda: pid_in(pidfile))
            root_pid, child_pid = (int(word) for word in pidfile.read_text().split())
            self.assertEqual(root_pid, root.pid)
            self.assertNotEqual(os.getpgid(child_pid), root.pid)  # the child left the root's group
            ended = engine_stop.end_tree(root.pid)
            self.assertIsInstance(ended, tuple)
            self.assertEqual(list(ended), sorted(ended))
            self.assertIn(root_pid, ended)
            self.assertIn(child_pid, ended)
            root.wait()
            gone(self, root_pid)
            gone(self, child_pid)


class NoPositivePidTest(unittest.TestCase):
    def test_a_root_that_is_not_a_positive_pid_is_signalled_by_no_call(self):
        """0, a negative pid and a bool reach `os.kill` as a group or a broadcast, so they are never signalled."""
        with mock.patch.object(engine_stop.os, "kill") as kill, mock.patch.object(engine_stop.os, "killpg") as killpg:
            ended = engine_stop.end_trees([0, -1, -4242, True])
            self.assertEqual(engine_stop.end_tree(0), ())
        self.assertEqual(ended, {0: (), -1: (), -4242: (), True: ()})
        kill.assert_not_called()
        killpg.assert_not_called()
        self.assertEqual(engine_stop._roots, [])


GROUP_ROOT = (
    "import os,signal,subprocess,sys,time\n"
    "member = subprocess.Popen([sys.executable, '-c',\n"
    "    'import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(3600)'])\n"
    "open(sys.argv[1], 'w').write(f'{os.getpid()} {member.pid}')\n"
    "if sys.argv[2] == 'stay':\n"
    "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "    time.sleep(3600)\n")


class FailedFirstReadTest(unittest.TestCase):
    ROOT = (
        "import os,subprocess,sys,time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(3600)'],\n"
        "                         start_new_session=True)\n"
        "open(sys.argv[1], 'w').write(f'{os.getpid()} {child.pid}')\n"
        "time.sleep(3600)\n")

    def test_a_first_read_that_fails_keeps_the_root_frozen_until_a_read_finds_its_detached_child(self):
        """A root that dies on SIGTERM leaves a child in a session of its own that only the table, read before, names."""
        real = engine_stop._walk
        reads: list[int] = []

        def walk():
            reads.append(1)
            return None if len(reads) == 1 else real()

        with tempfile.TemporaryDirectory() as name:
            pidfile = Path(name) / "pids"
            root = subprocess.Popen([sys.executable, "-c", self.ROOT, str(pidfile)],
                                    start_new_session=True, stdin=subprocess.DEVNULL)
            self.addCleanup(root.wait)
            self.addCleanup(reap_from, pidfile)
            self.addCleanup(reap, root.pid)
            until(self, lambda: pid_in(pidfile))
            root_pid, child_pid = (int(word) for word in pidfile.read_text().split())
            self.addCleanup(reap, child_pid)  # the pidfile is gone when cleanups run; a surviving child must still end
            self.addCleanup(reap, root_pid)
            with mock.patch.object(engine_stop, "_walk", side_effect=walk):
                ended = engine_stop.end_tree(root_pid)
            self.assertGreaterEqual(len(reads), 2)
            self.assertLessEqual({root_pid, child_pid}, set(ended))
            root.wait(10)
            gone(self, child_pid)

    def test_a_root_whose_every_read_fails_is_still_ended_after_the_retries(self):
        root = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3600)"],
                                start_new_session=True, stdin=subprocess.DEVNULL)
        self.addCleanup(root.wait)
        self.addCleanup(reap, root.pid)
        started = time.monotonic()
        with mock.patch.object(engine_stop, "_walk", return_value=None):
            ended = engine_stop.end_tree(root.pid)
        elapsed = time.monotonic() - started
        self.assertEqual(ended, (root.pid,))
        self.assertLess(root.wait(10), 0)
        self.assertLess(elapsed, engine_stop.END_SECONDS + engine_stop.WAIT_SLACK_SECONDS)


class UnreadTableTest(unittest.TestCase):
    def tree(self, mode: str) -> tuple[subprocess.Popen, int]:
        """A root in a group of its own and a member of that group that traps SIGTERM; the root stays or exits."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        pidfile = Path(directory.name) / "pids"
        root = subprocess.Popen([sys.executable, "-c", GROUP_ROOT, str(pidfile), mode],
                                start_new_session=True, stdin=subprocess.DEVNULL)
        self.addCleanup(reap, root.pid)
        self.addCleanup(root.wait)
        until(self, lambda: pid_in(pidfile))
        root_pid, member = (int(word) for word in pidfile.read_text().split())
        self.addCleanup(reap, member)
        self.assertEqual(os.getpgid(member), root_pid)  # the member is in the root's group
        return root, member

    def test_a_tree_whose_process_table_cannot_be_read_still_has_its_group_ended(self):
        with mock.patch.object(engine_stop, "_walk", return_value=None), \
                mock.patch.object(engine_stop, "GRACE_POLLS", 2):
            with self.subTest(root="alive"):
                root, member = self.tree("stay")
                engine_stop.end_tree(root.pid)
                root.wait(10)
                gone(self, member)
            with self.subTest(root="exited"):
                root, member = self.tree("exit")
                root.wait(10)  # the root is reaped, its group lives on through the member
                engine_stop.end_tree(root.pid)
                gone(self, member)


class OverflowTest(unittest.TestCase):
    def test_a_root_past_the_cap_has_its_detached_child_ended_and_named(self):
        """With the poller full, the root offered last is ended at once: its tree is read, not only its group."""
        with tempfile.TemporaryDirectory() as name:
            pidfile = Path(name) / "pids"
            held = [subprocess.Popen(["sleep", "3600"], start_new_session=True, stdin=subprocess.DEVNULL)
                    for _ in range(2)]
            last = subprocess.Popen([sys.executable, "-c", FailedFirstReadTest.ROOT, str(pidfile)],
                                    start_new_session=True, stdin=subprocess.DEVNULL)
            for process in (*held, last):
                self.addCleanup(process.wait)
                self.addCleanup(reap, process.pid)
            self.addCleanup(reap_from, pidfile)
            until(self, lambda: pid_in(pidfile))
            root_pid, child_pid = (int(word) for word in pidfile.read_text().split())
            self.addCleanup(reap, child_pid)
            self.assertNotEqual(os.getpgid(child_pid), root_pid)  # the child left the root's group
            with mock.patch.object(engine_stop, "MAX_ROOTS", 2):
                ended = engine_stop.end_trees([process.pid for process in (*held, last)])
            self.assertLessEqual({root_pid, child_pid}, set(ended[last.pid]))
            self.assertEqual(list(ended[last.pid]), sorted(ended[last.pid]))
            gone(self, child_pid)
            self.assertLess(last.wait(10), 0)  # killed, not left to run


class TermHandlerForkTest(unittest.TestCase):
    ROOT = (
        "import os,signal,subprocess,sys,time\n"
        "def handler(signum, frame):\n"
        "    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(3600)'], start_new_session=True)\n"
        "    open(sys.argv[1], 'w').write(str(child.pid))\n"
        "    os._exit(0)\n"
        "signal.signal(signal.SIGTERM, handler)\n"
        "open(sys.argv[2], 'w').write('ready')\n"
        "time.sleep(3600)\n")

    def test_a_child_a_term_handler_starts_in_a_new_session_before_it_exits_is_ended_too(self):
        with tempfile.TemporaryDirectory() as name:
            childfile, ready = Path(name) / "child", Path(name) / "ready"
            root = subprocess.Popen([sys.executable, "-c", self.ROOT, str(childfile), str(ready)],
                                    start_new_session=True, stdin=subprocess.DEVNULL)
            self.addCleanup(root.wait)
            self.addCleanup(reap, root.pid)
            self.addCleanup(reap_from, childfile)
            until(self, lambda: pid_in(ready))
            ended = engine_stop.end_tree(root.pid)
            self.assertTrue(pid_in(childfile))  # the handler ran, and the root left the table before any later walk
            child_pid = int(childfile.read_text())
            self.addCleanup(reap, child_pid)
            self.assertIn(root.pid, ended)
            self.assertIn(child_pid, ended)
            gone(self, child_pid)


    UNLINKED = ROOT.replace("start_new_session=True",
                            "start_new_session=True, env={k: v for k, v in os.environ.items() if k != 'ENGINE_STOP_OWNER'}")

    def test_a_process_with_no_link_to_the_tree_that_appears_under_init_meanwhile_is_left_alone(self):
        with tempfile.TemporaryDirectory() as name:
            childfile, ready = Path(name) / "child", Path(name) / "ready"
            root = subprocess.Popen([sys.executable, "-c", self.UNLINKED, str(childfile), str(ready)],
                                    start_new_session=True, stdin=subprocess.DEVNULL)
            self.addCleanup(root.wait)
            self.addCleanup(reap, root.pid)
            self.addCleanup(reap_from, childfile)
            until(self, lambda: pid_in(ready))
            ended = engine_stop.end_tree(root.pid)
            self.assertTrue(pid_in(childfile))  # the handler ran and left a child to init that carries no token
            child_pid = int(childfile.read_text())
            self.addCleanup(reap, child_pid)
            self.assertIn(root.pid, ended)
            self.assertNotIn(child_pid, ended)
            os.kill(child_pid, 0)  # still alive: an unrelated process of the same user is never ended


class ProcessEventsTest(unittest.TestCase):
    def test_a_stop_carrying_ended_pids_is_recorded_once_and_raised_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            (run_dir / "events.jsonl").write_bytes(b"")
            now = lambda: "2026-01-01T00:00:00Z"
            stopped, signalled, plain = engine_stop.Stopped(), SystemExit(143), RuntimeError()
            stopped.ended, signalled.ended = (6, 5), (7,)
            for error in (stopped, signalled, plain):
                with self.assertRaises(type(error)) as caught:
                    with engine_process_events.recording(run_dir, "a", 1, now):
                        raise error
                self.assertIs(caught.exception, error)
            events = [json.loads(line) for line in
                      (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(e["step"], e["visit"], e["cause"], e["ended"]) for e in events
                          if e["event"] == "process_stopped"],
                         [("a", 1, "request", [6, 5]), ("a", 1, "signal", [7])])


class SessionTrapEnd:
    """The trapping-session case, run as a method of `test_engine_session.DeliverSessionTest` (its selector is the
    one the issue names; that file is at its line budget, so the body lives here and is collected there, once)."""

    def trapping_session_ends_with_neither_child_alive(self):
        project = self.project
        hold = project.tmp / "hold.pids"
        install_stub(project, RESULT_NORMAL, hold=hold)
        procedures = self.capped_procedures()
        bounds = {**engine_session.ROLE_BOUNDS, "implementer": engine_session.Bounds(3, 300, 20.0)}
        real, seen = engine_session.launch, []

        def recording(*args, **kwargs):
            began = time.monotonic()
            launched = real(*args, **kwargs)
            seen.append((launched, time.monotonic() - began, kwargs.get("timeout")))
            return launched

        with project.inside(), mock.patch.dict(os.environ, {"CLAUDE_STUB_TRAP": "1"}), \
                mock.patch.object(engine_session, "ROLE_BOUNDS", bounds), \
                mock.patch.object(engine_session, "launch", recording):
            code, line = engine_shell.deliver(1520, procedures)
        pids = [int(word) for word in hold.read_text(encoding="utf-8").split()]
        self.assertEqual(len(pids), 2)
        for pid in pids:
            self.addCleanup(self.kill_quietly, pid)
        (launched, elapsed, timeout), = seen
        self.assertEqual((code, line["end"]), (3, "step-failed"), line)
        self.assertTrue(launched.timed_out)
        self.assertLess(elapsed, timeout + engine_stop.END_SECONDS + engine_session.DRAIN_SECONDS)
        self.assertLessEqual(set(pids), set(launched.ended))
        for pid in pids:
            with self.assertRaises(ProcessLookupError, msg=f"process {pid} outlived the step"):
                os.kill(pid, 0)
        events = project.events(self.run_dir())
        self.assertEqual([e["outcome"] for e in events if e["event"] == "outcome_graded"],
                         ["out-of-bounds"])


class TrappingCommandProject(EngineProject):
    """A project whose command `standin-trap` is the trap-mode stub: it ignores the first SIGTERM and detaches a child."""

    def add_standins(self, contract: dict) -> None:
        super().add_standins(contract)
        self.trap_hold = self.tmp / "trap.pids"
        contract["bindings"]["commands"]["standin-trap"] = {
            "argv": [sys.executable, str(STUB), str(self.tmp / "trap.log"), str(RESULT_NORMAL), "-", "0", "-",
                     str(self.trap_hold)],
            "cwd": ".", "env": []}


class EngineStopTest(unittest.TestCase):
    stop_began: float | None = None

    def start(self, engine_project: EngineProject, procedures: Path, issue: int):
        argv, options = engine_project.command(
            "deliver", str(issue), "--procedures", str(procedures), "--plan", "blueprint",
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        process = subprocess.Popen(argv, **options)
        self.addCleanup(process.communicate)
        self.addCleanup(reap_recorded, engine_project)
        self.addCleanup(process.kill)
        self.addCleanup(engine_project.release.write_text, "go", encoding="utf-8")
        return process

    def stop(self, engine_project: EngineProject, issue: int):
        argv, options = engine_project.command("stop", str(issue))
        self.stop_began = time.monotonic()  # the bound counts from the request, not from its answer
        return subprocess.run(argv, capture_output=True, timeout=PROCESS_WAIT_SECONDS, **options)

    def started(self, engine_project: EngineProject, name: str) -> bool:
        runs = engine_project.runs()
        return len(runs) == 1 and any(
            e["event"] == "process_started" and e["step"] == name
            for e in engine_project.events(runs[0]))

    def ended_with_stop(self, engine_project: EngineProject, process, run: Path):
        began = self.stop_began if self.stop_began is not None else time.monotonic()
        self.assertEqual(process.wait(max(0.1, 15 - (time.monotonic() - began))), 3)
        self.assertLess(time.monotonic() - began, 15)
        out, _ = process.communicate()
        (line,) = out.splitlines()
        result = json.loads(line)
        ANY_SENTENCE(self, result.pop("detail"))
        self.assertEqual(result, {"end": "stopped-by-request", "need": "retry",
                                  "run": run.name})
        self.assertFalse((run / "stop-request").exists())

    def trapping_project(self) -> tuple[EngineProject, Path, Path]:
        """A project whose agent step runs the trap-mode stub: it ignores the first SIGTERM and detaches a child."""
        project_ = EngineProject(self)
        project_.env.pop("CLAUDE_ACCOUNT", None)
        project_.env["CLAUDE_STUB_TRAP"] = "1"
        copy_roles(project_, "implementer")
        hold = project_.tmp / "hold.pids"
        install_stub(project_, RESULT_NORMAL, hold=hold)
        return project_, one_step(project_), hold

    def assert_stopped_by(self, project_: EngineProject, hold: Path, cause: str, name: str = "draft") -> None:
        pids = [int(word) for word in hold.read_text(encoding="utf-8").split()]
        self.assertEqual(len(pids), 2)
        for pid in pids:
            self.addCleanup(reap, pid)
            gone(self, pid)
        (run,) = project_.runs()
        events = project_.events(run)
        (stopped,) = [e for e in events if e["event"] == "process_stopped"]
        self.assertEqual((stopped["step"], stopped["visit"], stopped["cause"]), (name, 1, cause))
        self.assertTrue(all(isinstance(pid, int) for pid in stopped["ended"]))
        self.assertLessEqual(set(pids), set(stopped["ended"]))
        names = [e["event"] for e in events]
        later = {"request": "stop_reached", "bound": "result_stored"}.get(cause)
        if later is not None:
            self.assertLess(names.index("process_stopped"), names.index(later))

    def test_each_stop_cause_ends_the_trapping_session_tree_and_names_its_pids(self):
        with self.subTest(cause="request"):
            project_, procedures, hold = self.trapping_project()
            running = self.start(project_, procedures, 2224)
            until(self, lambda: self.started(project_, "draft") and pid_in(hold))
            stopped = self.stop(project_, 2224)
            self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
            self.assertEqual(running.wait(60), 3)
            self.assert_stopped_by(project_, hold, "request")
        with self.subTest(cause="bound"):
            project_, procedures, hold = self.trapping_project()
            bounds = {**engine_session.ROLE_BOUNDS, "implementer": engine_session.Bounds(3, 300, 20.0)}
            with project_.inside(), mock.patch.object(engine_session, "ROLE_BOUNDS", bounds):
                code, line = engine_shell.deliver(2224, procedures)
            self.assertEqual(code, 3, line)
            self.assert_stopped_by(project_, hold, "bound")
        with self.subTest(cause="signal"):
            project_, procedures, hold = self.trapping_project()
            running = self.start(project_, procedures, 2224)
            until(self, lambda: self.started(project_, "draft") and pid_in(hold))
            running.send_signal(signal.SIGTERM)
            running.wait(60)
            self.assert_stopped_by(project_, hold, "signal")

    def test_a_command_step_ended_by_request_or_bound_leaves_neither_process_alive_and_names_both(self):
        for cause in ("request", "bound"):
            with self.subTest(cause=cause):
                project_ = TrappingCommandProject(self)
                project_.env["CLAUDE_STUB_TRAP"] = "1"
                procedures = project_.procedures([step("a", "standin-trap", "done", on={"ok": "done", "failed": "done", "out-of-bounds": "done"})])
                hold = project_.trap_hold
                if cause == "request":
                    running = self.start(project_, procedures, 2224)
                    until(self, lambda: self.started(project_, "a") and pid_in(hold))
                    stopped = self.stop(project_, 2224)
                    self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
                    self.assertEqual(running.wait(60), 3)
                else:
                    with project_.inside(), mock.patch.dict(os.environ, {"CLAUDE_STUB_TRAP": "1"}), \
                            mock.patch.object(engine_commands, "PROJECT_WALL_SECONDS", 1):
                        engine_shell.deliver(2224, procedures)
                self.assert_stopped_by(project_, hold, cause, "a")

    def test_engine_stop_ends_a_hanging_agent_step_with_the_stop_code(self):
        project_ = EngineProject(self)
        project_.env.pop("CLAUDE_ACCOUNT", None)
        copy_roles(project_, "implementer")
        log = install_stub(project_, RESULT_NORMAL, exit="hang")
        procedures = one_step(project_)
        running = self.start(project_, procedures, 1524)
        until(self, lambda: self.started(project_, "draft") and log.exists()
              and '"hang"' in log.read_text())
        (run,) = project_.runs()
        (record,) = [json.loads(line) for line in log.read_text().splitlines()]
        self.addCleanup(reap, record["hang"]["child"])
        holder = json.loads((run / "lock").read_text())
        stopped = self.stop(project_, 1524)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        (line,) = stopped.stdout.splitlines()
        answer = json.loads(line)
        ANY_SENTENCE(self, answer.pop("detail"))
        self.assertEqual(answer, {"issue": 1524, "process": {"pid": running.pid,
                                                              "started": holder["started"]},
                                  "requested": True, "run": run.name})
        self.ended_with_stop(project_, running, run)
        events = project_.events(run)
        last = events[-1]
        self.assertEqual((last["event"], last["step"], last["stop"], last["need"]),
                         ("stop_reached", "draft", "stopped-by-request", "retry"))
        kinds = {e["event"] for e in events}
        self.assertFalse(kinds & {"result_stored", "outcome_graded", "transition_taken"})
        self.assertEqual(list((run / "results").iterdir()), [])
        self.assertFalse((run / "sessions/draft.1.json").exists())
        (starting,) = [e for e in events if e["event"] == "session_starting"]
        self.assertEqual(starting["session"], after(record["argv"], "--session-id"))
        (process,) = [e for e in events if e["event"] == "process_started"]
        gone(self, process["pid"], group=True)
        gone(self, record["hang"]["child"])
        status = json.loads(project_.status(1524).stdout)
        self.assertEqual(status["stop"], {"name": "stopped-by-request", "need": "retry"})
        self.assertIs(status["done"], False)

    def test_engine_stop_during_the_api_retry_pause_ends_the_run_within_seconds(self):
        project_ = EngineProject(self)
        project_.env.pop("CLAUDE_ACCOUNT", None)
        copy_roles(project_, "implementer")
        log = install_answers(project_, [
            {"stdout": str(RESULT_API_ERROR), "exit": 1, "account": "p1"},
            {"stdout": str(RESULT_NORMAL), "exit": 0, "account": "p1"}])
        procedures = one_step(project_, on={"drafted": "done", "stuck": "needs-owner",
                                            "no-reply": "needs-owner"})
        running = self.start(project_, procedures, 1524)

        def paused() -> bool:
            runs = project_.runs()
            return (len(runs) == 1 and log.exists() and len(log.read_text().splitlines()) == 1
                    and any(e["event"] == "session_answered" and e["attempt"] == 1
                            for e in project_.events(runs[0])))

        until(self, paused)
        (run,) = project_.runs()
        stopped = self.stop(project_, 1524)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        self.ended_with_stop(project_, running, run)
        self.assertEqual(len(log.read_text().splitlines()), 1)
        events = project_.events(run)
        kinds = {e["event"] for e in events}
        self.assertFalse(kinds & {"session_resuming", "result_stored", "outcome_graded"})
        last = events[-1]
        self.assertEqual((last["event"], last["step"], last["stop"]),
                         ("stop_reached", "draft", "stopped-by-request"))
        self.assertEqual(list((run / "results").iterdir()), [])

    def test_engine_stop_ends_a_hanging_resumed_session(self):
        project_ = EngineProject(self)
        project_.env.pop("CLAUDE_ACCOUNT", None)
        copy_roles(project_, "implementer")
        log = install_answers(project_, [
            {"stdout": str(RESULT_MISSING), "exit": 0, "account": "p1"},
            {"stdout": str(RESULT_NORMAL), "exit": "hang", "account": "p1"}])
        procedures = one_step(project_, on={"drafted": "done", "stuck": "needs-owner",
                                            "no-reply": "needs-owner"})
        running = self.start(project_, procedures, 1524)
        until(self, lambda: log.exists() and len(log.read_text().splitlines()) == 2
              and '"hang"' in log.read_text().splitlines()[1])
        (run,) = project_.runs()
        first, second = [json.loads(line) for line in log.read_text().splitlines()]
        self.addCleanup(reap, second["hang"]["child"])
        stopped = self.stop(project_, 1524)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        self.ended_with_stop(project_, running, run)
        events = project_.events(run)
        (resuming,) = [e for e in events if e["event"] == "session_resuming"]
        self.assertEqual(resuming["session"], after(first["argv"], "--session-id"))
        self.assertEqual(resuming["session"], after(second["argv"], "--resume"))
        kinds = {e["event"] for e in events}
        self.assertFalse(kinds & {"result_stored", "outcome_graded"})
        self.assertEqual(list((run / "results").iterdir()), [])
        process = [e for e in events if e["event"] == "process_started"][-1]
        gone(self, process["pid"], group=True)
        gone(self, second["hang"]["child"])

    def test_engine_stop_ends_a_hanging_command_step_and_its_group(self):
        project_ = EngineProject(self)
        procedures = project_.procedures([step("a", "standin-hold", "done")])
        running = self.start(project_, procedures, 1512)
        until(self, lambda: self.started(project_, "a") and pid_in(project_.hold))
        (run,) = project_.runs()
        self.addCleanup(reap, int(project_.hold.read_text()))
        stopped = self.stop(project_, 1512)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        self.ended_with_stop(project_, running, run)
        events = project_.events(run)
        self.assertEqual((events[-1]["event"], events[-1]["step"]), ("stop_reached", "a"))
        kinds = {e["event"] for e in events}
        self.assertFalse(kinds & {"result_stored", "outcome_graded", "transition_taken"})
        self.assertEqual(list((run / "results").iterdir()), [])
        (process,) = [e for e in events if e["event"] == "process_started"]
        gone(self, process["pid"], group=True)
        gone(self, int(project_.hold.read_text()))

    def test_engine_stop_during_a_keep_alive_ends_the_run_before_the_step(self):
        project_ = EngineProject(self)
        renewer = project_.tmp / "keep-alive.pid"
        project_.answer({"stdout": '{"verdict":"renewed"}', "sleep": 60, "exit": 0,
                         "pidfile": str(renewer)})
        procedures = project_.procedures(
            [step("a", "standin-record", "done", mutates=True)], keep_alive=KEEP_ALIVE)
        running = self.start(project_, procedures, 1512)
        until(self, lambda: pid_in(renewer))
        self.addCleanup(reap, int(renewer.read_text()))
        (run,) = project_.runs()
        stopped = self.stop(project_, 1512)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        self.ended_with_stop(project_, running, run)
        events = project_.events(run)
        kinds = {e["event"] for e in events}
        self.assertFalse(kinds & {"keep_alive_ran", "step_entered"})
        self.assertEqual((events[-1]["event"], events[-1]["step"]), ("stop_reached", "a"))
        self.assertFalse(project_.record.exists())
        gone(self, int(renewer.read_text()), group=True)

    def test_a_request_naming_an_engine_that_is_gone_does_not_stop_the_run(self):
        project_ = EngineProject(self)
        procedures = project_.procedures([step("a", "standin-block", "done")])
        running = self.start(project_, procedures, 1512)
        until(self, lambda: self.started(project_, "a"))
        (run,) = project_.runs()
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        engine_stop.write_request(run, {"pid": dead.pid, "started": "2026-01-01T00:00:00Z"})
        time.sleep(3)
        self.assertIsNone(running.poll())
        project_.release.write_text("go", encoding="utf-8")
        self.assertEqual(running.wait(60), 0)
        events = project_.events(run)
        self.assertEqual(events[-1]["event"], "run_done")
        self.assertNotIn("stop_reached", {e["event"] for e in events})

    def test_a_request_left_in_a_done_runs_directory_does_not_stop_the_next_deliver(self):
        project_ = EngineProject(self)
        first = project_.deliver(project_.procedures([step("a", "standin-json", "done")]))
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        (old,) = project_.runs()
        holder = json.loads((old / "lock").read_text())
        engine_stop.write_request(old, holder)
        project_.answer({"stdout": "{}", "sleep": 2, "exit": 0})
        second = project_.deliver(project_.procedures([step("a", "standin-keep-alive", "done")]))
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(json.loads(second.stdout)["end"], "done")
        runs = project_.runs()
        self.assertEqual(len(runs), 2)
        (new,) = [run for run in runs if run != old]
        events = project_.events(new)
        self.assertNotIn("stop_reached", {e["event"] for e in events})
        self.assertEqual(events[-1]["event"], "run_done")
        self.assertTrue((old / "stop-request").exists())

    def test_the_request_is_cleared_only_after_the_stop_is_recorded(self):
        project_ = EngineProject(self)
        procedures = project_.procedures([step("a", "standin-hold", "done")])
        seen: list[tuple] = []
        real = engine_stop.clear

        def spy(run_dir):
            events = engine_ledger.replay(run_dir / "events.jsonl")
            seen.append((events[-1]["event"], (run_dir / "stop-request").exists()))
            real(run_dir)

        def request():
            until(self, lambda: bool(project_.runs()) and self.started(project_, "a"))
            run = project_.runs()[0]
            engine_stop.write_request(run, json.loads((run / "lock").read_text()))

        thread = threading.Thread(target=request)
        self.addCleanup(thread.join)
        self.addCleanup(lambda: pid_in(project_.hold) and reap(int(project_.hold.read_text())))
        self.addCleanup(reap_recorded, project_)
        thread.start()
        with project_.inside(), mock.patch.object(engine_stop, "clear", side_effect=spy):
            code, line = engine_shell.deliver(1512, procedures)
        self.assertEqual(code, engine_shell.EXIT_STOP)
        self.assertEqual(line["end"], "stopped-by-request")
        self.assertEqual(seen, [("stop_reached", True)])
        self.assertFalse((project_.runs()[0] / "stop-request").exists())

    def accepted_at(self, project_: EngineProject, procedures: Path, action_type: type):
        """Deliver in process, a stop request accepted the moment the walk reaches `action_type`."""
        real = engine_core.replay
        accepted: list[object] = []

        def replay(*arguments, **keywords):
            walk = real(*arguments, **keywords)
            if isinstance(walk.action, action_type) and not accepted:
                accepted.append(engine_shell.request_stop(project_.runs()[0]))
            return walk

        with project_.inside(), mock.patch.object(engine_core, "replay", side_effect=replay):
            code, line = engine_shell.deliver(1512, procedures)
        self.assertEqual(len(accepted), 1)
        self.assertIsNotNone(accepted[0], "the request was refused, so it is not accepted late")
        (run,) = project_.runs()
        events = project_.events(run)
        self.assertEqual((code, line["end"]), (engine_shell.EXIT_STOP, "stopped-by-request"))
        self.assertEqual((events[-1]["event"], events[-1]["stop"], events[-1]["need"]),
                         ("stop_reached", "stopped-by-request", "retry"))
        self.assertNotIn("run_done", {e["event"] for e in events})
        self.assertFalse((run / "stop-request").exists())
        return run

    def test_a_request_accepted_as_the_run_reaches_done_is_honored_not_left_behind(self):
        project_ = EngineProject(self)
        procedures = project_.procedures([step("a", "standin-json", "done")])
        run = self.accepted_at(project_, procedures, engine_core.Done)
        # issue 2785: an answer at that stop has no step to read it; the continue ends the run done, records none, no `Fault`
        with project_.inside():
            code, line = engine_shell.deliver(1512, procedures, answer="the owner's answer")
        events = project_.events(run)
        self.assertEqual((code, line["end"]), (engine_shell.EXIT_DONE, "done"))
        self.assertEqual(events[-1]["event"], "run_done")
        self.assertEqual([e for e in events if e["event"] == "run_continued" and "answer" in e], [])

    def test_a_request_accepted_as_the_run_reaches_a_procedure_stop_is_honored(self):
        project_ = EngineProject(self)
        self.accepted_at(project_, project_.procedures([step("a", "standin-fail", "done")]),
                         engine_core.Stop)

    def test_a_second_stop_racing_the_engines_stop_leaves_no_request_behind(self):
        project_ = EngineProject(self)
        procedures = project_.procedures([step("a", "standin-hold", "done")])
        real_clear, real_write = engine_stop.clear, engine_stop.write_request
        cleared = threading.Event()
        second: list[threading.Thread] = []
        late: list[int] = []

        def clear(run_dir):
            real_clear(run_dir)
            cleared.set()

        def write(run_dir, holder):
            if threading.current_thread() is second[0]:
                cleared.wait(2)  # without the lock the engine records, clears, then this writes
            return real_write(run_dir, holder)

        def second_caller():
            with contextlib.redirect_stdout(io.StringIO()):
                late.append(engine._stop_run(1512, None))

        def request():
            until(self, lambda: bool(project_.runs()) and self.started(project_, "a"))
            run = project_.runs()[0]
            real_write(run, json.loads((run / "lock").read_text()))
            second.append(threading.Thread(target=second_caller))
            second[0].start()

        first = threading.Thread(target=request)
        self.addCleanup(first.join)
        self.addCleanup(lambda: second and second[0].join())
        self.addCleanup(lambda: pid_in(project_.hold) and reap(int(project_.hold.read_text())))
        self.addCleanup(reap_recorded, project_)
        first.start()
        with project_.inside(), mock.patch.object(engine_stop, "clear", side_effect=clear), \
                mock.patch.object(engine_stop, "write_request", side_effect=write):
            code, line = engine_shell.deliver(1512, procedures)
            second[0].join(10)
        self.assertEqual((code, line["end"]), (engine_shell.EXIT_STOP, "stopped-by-request"))
        self.assertEqual(len(late), 1)
        self.assertFalse((project_.runs()[0] / "stop-request").exists())

    def test_engine_stop_with_no_running_run_leaves_no_file_and_says_so(self):
        with self.subTest("no run"):
            project_ = EngineProject(self)
            stopped = self.stop(project_, 1512)
            self.assertEqual(stopped.returncode, 1, stopped.stdout + stopped.stderr)
            (line,) = stopped.stdout.splitlines()
            answer = json.loads(line)
            ANY_SENTENCE(self, answer.pop("detail"))
            self.assertEqual(answer, {"issue": 1512, "process": None, "requested": False,
                                      "run": None})
            self.assertFalse((project_.world.home / ".agents/state/engine/runs").exists())
        with self.subTest("engine gone"):
            project_ = EngineProject(self)
            done = project_.deliver(project_.procedures([step("a", "standin-json", "done")]))
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            (run,) = project_.runs()
            stopped = self.stop(project_, 1512)
            self.assertEqual(stopped.returncode, 1, stopped.stdout + stopped.stderr)
            answer = json.loads(stopped.stdout)
            ANY_SENTENCE(self, answer.pop("detail"))
            self.assertEqual(answer, {"issue": 1512, "process": None, "requested": False,
                                      "run": run.name})
            self.assertFalse((run / "stop-request").exists())

    def test_engine_stop_writes_the_request_and_signals_no_one(self):
        project_ = EngineProject(self)
        procedures = project_.procedures([step("a", "standin-json", "done")])
        run = engine_ledger.create_run(
            project="example/engine", issue=1512, procedure="deliver", procedures_dir=procedures,
            platform_revision="source", host="test", inputs={"issue": 1512},
            now=datetime.now(timezone.utc), root=project_.world.home / ".agents/state/engine/runs")
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3600)"])
        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)
        holder = {"pid": sleeper.pid, "started": "2026-11-22T00:00:00Z"}
        descriptor = os.open(run / "lock", os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        os.write(descriptor, json.dumps(holder).encode("utf-8"))
        before = (run / "events.jsonl").read_bytes()
        began = time.monotonic()
        stopped = self.stop(project_, 1512)
        self.assertLess(time.monotonic() - began, 10)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        answer = json.loads(stopped.stdout)
        self.assertEqual(answer["process"], holder)
        self.assertIs(answer["requested"], True)
        request = json.loads((run / "stop-request").read_text())
        self.assertEqual((request["pid"], request["started"]), (holder["pid"], holder["started"]))
        self.assertIsNone(sleeper.poll())
        self.assertEqual((run / "events.jsonl").read_bytes(), before)

    def test_stop_takes_only_an_issue_and_a_project(self):
        parser = engine.build_parser()
        action = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
        self.assertEqual({a.dest for a in action.choices["stop"]._actions},
                         {"help", "issue", "project"})
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            self.assertEqual(engine.main(["stop", "0"]), 2)
        self.assertEqual(len(errors.getvalue().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
