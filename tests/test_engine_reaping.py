"""Contract tests for the engine's reaping of its sessions (`agent_tools.delivery.engine_session.reaping`).

Covers when a stop closes the session registry and that no session is spawned after it closes.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_commands, engine_session, engine_stop
from agent_tools.delivery.engine_commands import PLATFORM_MODULES, CommandTable
from agent_tools.delivery.engine_guard import Hook
from agent_tools.delivery.engine_session import launch
from tests.engine_fixture import narrowed_subprocess
from tests.engine_guards import standin_guard
from tests.test_engine_stop import gone, reap

TIER = "integration"

REPO_ROOT = Path(__file__).resolve().parents[1]

SESSIONS = 20
THREAD_CEILING = 8
TRAPPING_SHELL = ("trap '' TERM; echo ready; i=0; "
                  "while [ $i -lt 120 ]; do sleep 1 >/dev/null; i=$((i+1)); done")


TRAP_CODE = ("import os, signal, subprocess, sys, time\n"
             "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
             "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)\n"
             "open(sys.argv[1], 'w').write(f'{os.getpid()} {child.pid}')\n"
             "time.sleep(60)\n")


class ReapingTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = directory.name
        self.allow = Hook(str(standin_guard(Path(self.tmp), "allow", "allow",
                                            os.path.join(self.tmp, "allow.log"))), 5)

    def table(self, **entries: list[str]) -> CommandTable:
        return CommandTable(PLATFORM_MODULES, {name: {"argv": argv, "cwd": self.tmp, "env": []}
                                               for name, argv in entries.items()}, "/root")

    def test_a_reap_ends_a_running_command_member_and_its_detached_child(self):
        pidfile = os.path.join(self.tmp, "pids")
        table = self.table(trap=[sys.executable, "-c", TRAP_CODE, pidfile])
        outcome: dict[str, object] = {}

        def member() -> None:
            try:
                outcome["ran"] = engine_commands.run(table, "trap", None, (), guard=self.allow,
                                                     on_start=lambda pid: None)
            except BaseException as error:  # the case reads what the member raised
                outcome["error"] = error

        worker = threading.Thread(target=member)
        self.addCleanup(worker.join, 30)
        worker.start()
        pids: list[int] = []
        limit = time.monotonic() + 30
        while len(pids) != 2 and time.monotonic() < limit:
            time.sleep(0.05)
            try:
                pids = [int(word) for word in Path(pidfile).read_text().split()]
            except (FileNotFoundError, ValueError):
                pids = []
        self.assertEqual(len(pids), 2)
        for pid in pids:
            self.addCleanup(reap, pid)
        leader, child = pids
        session = subprocess.Popen(["sleep", "60"], start_new_session=True)
        self.addCleanup(session.wait)
        self.addCleanup(reap, session.pid)
        real_end_trees = engine_stop.end_trees
        calls: list[tuple[threading.Thread, list[int]]] = []

        def recording(roots):
            roots = list(roots)
            calls.append((threading.current_thread(), sorted(roots)))
            return real_end_trees(roots)

        with mock.patch.object(engine_session, "_closed", False), \
                mock.patch.object(engine_commands, "_closed", False, create=True), \
                mock.patch.object(engine_stop, "end_trees", side_effect=recording), \
                mock.patch.dict(engine_session._live, {session.pid: engine_session._Registered()}, clear=True):
            engine_session._reap()
            worker.join(engine_stop.END_SECONDS + 10)
        self.assertFalse(worker.is_alive(), "the reap left the command member running")
        error = outcome.get("error")
        self.assertIsInstance(error, SystemExit)
        self.assertEqual(error.code, 143)
        self.assertLessEqual({leader, child}, set(error.ended))
        reaped = [roots for walker, roots in calls if walker is threading.main_thread()]
        self.assertEqual(len(reaped), 1)
        self.assertLessEqual({session.pid, leader}, set(reaped[0]))
        gone(self, leader)
        gone(self, child)
        # the test's own child: until waited for it is a zombie, which still answers `kill 0`
        self.assertIn(session.wait(timeout=5), (-signal.SIGTERM, -signal.SIGKILL))

    def test_no_command_is_spawned_after_the_command_registry_closes(self):
        marker = os.path.join(self.tmp, "marker")
        table = self.table(mark=[sys.executable, "-c", "import sys; open(sys.argv[1], 'w').close()", marker])
        with self.subTest("an open registry"), mock.patch.object(engine_commands, "_closed", False, create=True):
            ran = engine_commands.run(table, "mark", None, (), guard=self.allow, on_start=lambda pid: None)
            self.assertNotEqual(ran.outcome, "refused")
            self.assertTrue(os.path.exists(marker))
        if os.path.exists(marker):
            os.remove(marker)
        with self.subTest("a closed registry"), mock.patch.object(engine_commands, "_closed", True, create=True):
            with self.assertRaises(SystemExit) as raised:
                engine_commands.run(table, "mark", None, (), guard=self.allow, on_start=lambda pid: None)
            self.assertEqual(raised.exception.code, 143)
            self.assertFalse(hasattr(raised.exception, "ended"))
            self.assertFalse(os.path.exists(marker))

    def test_only_a_stop_in_the_main_thread_closes_the_session_registry(self):
        script = textwrap.dedent("""
            import json, sys, threading
            from agent_tools.delivery import engine_session as session

            codes, ending = [], []

            def run():
                ending.append(session.ending())
                codes.append(session.launch([sys.executable, "-c", "pass"], ".", "",
                                            on_start=lambda pid: None).exit_code)

            try:
                with session.reaping():
                    raise ValueError("an ordinary exception")
            except ValueError:
                pass
            run()

            def worker():
                try:
                    with session.reaping():
                        raise KeyboardInterrupt
                except KeyboardInterrupt:
                    pass

            thread = threading.Thread(target=worker)
            thread.start()
            thread.join()
            run()
            try:
                with session.reaping():
                    raise KeyboardInterrupt
            except KeyboardInterrupt:
                pass
            run()
            run()
            print(json.dumps({"codes": codes, "ending": ending}))
        """)

        ran = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                             env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "python")},
                             timeout=60)

        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertEqual(json.loads(ran.stdout),
                         {"codes": [0, 0, 127, 127], "ending": [False, False, True, True]})

    def test_a_sigterm_the_interpreter_has_taken_ends_the_engine_before_the_main_thread_runs_it(self):
        script = textwrap.dedent("""
            import json, os, signal
            from agent_tools.delivery import engine_session as session

            seen = []
            with session.reaping():
                wake = signal.set_wakeup_fd(-1)  # the descriptor the C handler writes to
                signal.set_wakeup_fd(wake)
                os.write(wake, bytes([signal.SIGINT]))
                seen.append(session.ending())
                os.write(wake, bytes([signal.SIGTERM]))
                seen.append(session.ending())
            print(json.dumps({"seen": seen, "after": session.ending()}))
        """)

        ran = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                             env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "python")},
                             timeout=60)

        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertEqual(json.loads(ran.stdout), {"seen": [False, True], "after": True})

    def test_a_session_is_never_spawned_after_the_registry_closes(self):
        real = subprocess.Popen
        closers: list[threading.Thread] = []
        closed_at_spawn: list[bool] = []

        def popen(*args, **kwargs):
            if closers:  # only the session's own spawn: the process-table read of an ended tree is a spawn too
                return real(*args, **kwargs)
            # A shutdown reaching the registry just as a worker is about to spawn its session.
            closer = threading.Thread(target=engine_session._reap)
            closers.append(closer)
            closer.start()
            closer.join(0.5)
            closed_at_spawn.append(engine_session._closed)
            return real(*args, **kwargs)

        with mock.patch.object(engine_session, "_closed", False), \
                mock.patch.object(engine_commands, "_closed", False), \
                mock.patch.object(engine_session, "subprocess", narrowed_subprocess(popen)):
            launched = launch(["sleep", "30"], tempfile.gettempdir(), "",
                              on_start=lambda pid: None)
            for closer in closers:
                closer.join(30)
        self.assertEqual(closed_at_spawn, [False])
        self.assertEqual(launched.exit_code, -signal.SIGTERM)  # `sleep` takes the first signal of `end_tree`

    def test_ending_twenty_sessions_at_once_uses_one_poller_and_few_threads(self):
        processes = [subprocess.Popen(["sh", "-c", TRAPPING_SHELL], start_new_session=True,
                                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                     for _ in range(SESSIONS)]

        def kill_all():
            for process in processes:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
                process.wait()
                process.stdout.close()

        self.addCleanup(kill_all)
        for process in processes:  # the trap is installed before the end begins
            self.assertEqual(process.stdout.readline(), b"ready\n")
        entries = {process.pid: engine_session._Registered() for process in processes}
        counts: list[int] = []
        sampling = threading.Event()

        def sample():
            while not sampling.is_set():
                counts.append(threading.active_count())
                time.sleep(0.005)

        sampler = threading.Thread(target=sample)
        real_walk = engine_stop._walk
        walkers: list[threading.Thread] = []  # the thread objects themselves, so no id is reused
        hands: list[int] = []

        def recording():
            walkers.append(threading.current_thread())
            with engine_stop._poll_lock:
                hands.append(len(engine_stop._roots))
            return real_walk()

        with mock.patch.object(engine_session, "_closed", False), \
                mock.patch.object(engine_commands, "_closed", False), \
                mock.patch.object(engine_stop, "_walk", side_effect=recording), \
                mock.patch.dict(engine_session._live, entries, clear=True):
            sampler.start()
            try:
                engine_session._reap()
            finally:
                sampling.set()
                sampler.join()
        self.assertGreater(len(counts), 0)
        self.assertLessEqual(max(counts), THREAD_CEILING, f"{max(counts)} threads at the peak")
        self.assertGreaterEqual(len(walkers), 2)
        self.assertTrue(all(walker is walkers[0] for walker in walkers), "a walk ran off the one poller thread")
        self.assertEqual(walkers[0].name, "end-trees")
        self.assertEqual(max(hands), SESSIONS)
        for process in processes:
            process.wait(timeout=10)
            self.assertEqual(process.returncode, -signal.SIGKILL)  # it trapped SIGTERM, so only SIGKILL ended it
            self.assertIn(process.pid, entries[process.pid].ended)
            self.assertTrue(entries[process.pid].done.is_set())
