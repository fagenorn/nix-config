"""The host build slots (#2447): `build_slot.hold` bounds the builds of every account on one host."""

from __future__ import annotations

import fcntl
import os
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import size_caps
from agent_tools.hosts import build_slot

TIER = "fast"  # standard library only; the holders are small child processes

REPO_ROOT = Path(__file__).resolve().parents[1]
HOLDER = REPO_ROOT / "tests/fixtures/build-slot/holder.py"
CHILD_REPORT = """
import sys
from agent_tools.hosts import build_slot
open(sys.argv[1], "w").write(str(build_slot.inherited(__import__("os").environ)))
"""
CHILD_SURVIVES = """
import os, sys, time
from agent_tools.hosts import build_slot
open(sys.argv[1] + ".part", "w").write(f"{os.getpid()} {build_slot.inherited(os.environ)}")
os.rename(sys.argv[1] + ".part", sys.argv[1])
time.sleep(120)
"""


class BuildSlotTest(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)
        self.slots = self.tmp / "slots"
        self.holders: list[subprocess.Popen] = []
        self.addCleanup(self.kill_holders)
        patched = mock.patch.dict(os.environ, {build_slot.DIR_ENV: str(self.slots)})
        patched.start()
        self.addCleanup(patched.stop)
        os.environ.pop(build_slot.ENV, None)

    def kill_holders(self) -> None:
        for process in self.holders:
            process.kill()
            process.wait()

    def start_holder(self, name: str, count: int) -> tuple[subprocess.Popen, str]:
        """A holder process under its own HOME; return it and the AGENT_BUILD_SLOT value it exported."""
        home = self.tmp / f"home-{name}"
        home.mkdir()
        ready = self.tmp / f"ready-{name}"
        env = {**os.environ, "HOME": str(home), "PYTHONPATH": str(REPO_ROOT / "python")}
        process = subprocess.Popen([sys.executable, str(HOLDER), str(count), str(ready)], env=env)
        self.holders.append(process)
        self.wait_for(ready.exists, f"holder {name} never held a slot")
        return process, ready.read_text(encoding="utf-8")

    def wait_for(self, condition, message: str, seconds: float = 30) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(0.05)
        self.fail(message)

    def test_holders_of_two_homes_share_the_host_slots_and_a_sigkilled_holder_frees_its_own(self) -> None:
        first, first_value = self.start_holder("a", 2)
        second, second_value = self.start_holder("b", 2)

        self.assertEqual(stat.S_IMODE(self.slots.stat().st_mode), 0o1777)
        # The slots, and the queue's two files; a waiter that took its slot left no ticket behind (issue 2492).
        self.assertEqual(sorted(path.name for path in self.slots.iterdir()),
                         ["live-waiting.lock", "queue.lock", "slot-0.lock", "slot-1.lock"])
        for path in self.slots.iterdir():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o666)
        first_file = first_value.rsplit(":", 1)[0]
        second_file = second_value.rsplit(":", 1)[0]
        self.assertEqual({Path(first_file).name, Path(second_file).name}, {"slot-0.lock", "slot-1.lock"})

        # This process is no descendant of either holder: their exported values grant it nothing, so a third build
        # that carries one still waits, and gives up, while both slots are held.
        self.assertFalse(build_slot.inherited({}))
        for value in (first_value, second_value):
            self.assertFalse(build_slot.inherited({build_slot.ENV: value}))
            with mock.patch.dict(os.environ, {build_slot.ENV: value}):
                with self.assertRaises(build_slot.NoBuildSlot):
                    with build_slot.hold(2, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0.3):
                        self.fail("a process that carries a holder's value skipped admission")

        # A third build waits, once, and gets a slot only after one holder is SIGKILLed.
        events: list[str] = []
        waiting = threading.Event()
        got = threading.Event()
        release = threading.Event()
        seen: dict[str, str] = {}

        def third() -> None:
            def on_wait() -> None:
                events.append("wait")
                waiting.set()

            with build_slot.hold(2, on_wait=on_wait, on_waited=lambda: events.append("waited")):
                seen["value"] = os.environ[build_slot.ENV]
                got.set()
                release.wait(30)
            seen["after"] = os.environ.get(build_slot.ENV, "")

        thread = threading.Thread(target=third)
        thread.start()
        self.addCleanup(thread.join, 30)
        self.addCleanup(release.set)
        self.assertTrue(waiting.wait(30))
        time.sleep(0.6)
        self.assertFalse(got.is_set())
        self.assertEqual(events, ["wait"])

        first.send_signal(signal.SIGKILL)
        first.wait()
        self.assertTrue(got.wait(30))
        self.assertEqual(events, ["wait", "waited"])
        self.assertEqual(seen["value"].rsplit(":", 1)[0], first_file)

        release.set()
        thread.join(30)
        self.assertEqual(seen["after"], "")

    def test_a_nested_start_in_the_holder_uses_its_slot_and_a_descendant_that_keeps_the_descriptor_inherits_it(self) -> None:
        waits: list[str] = []
        self.assertEqual(build_slot.fds(), ())
        with build_slot.hold(1, on_wait=lambda: waits.append("wait"), on_waited=lambda: waits.append("waited")):
            value = os.environ[build_slot.ENV]
            self.assertEqual(build_slot.fds(), (int(value.rsplit(":", 1)[1]),))
            with build_slot.hold(1, on_wait=lambda: waits.append("wait"), on_waited=lambda: waits.append("waited")):
                self.assertEqual(os.environ[build_slot.ENV], value)
            report = self.tmp / "report"
            done = subprocess.run(
                [sys.executable, "-c", CHILD_REPORT, str(report)], pass_fds=build_slot.fds(), timeout=30,
                env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "python")}, capture_output=True, text=True)
            self.assertEqual((done.returncode, report.read_text(encoding="utf-8")), (0, "True"), done.stderr)
            # A spawn that does not pass the descriptor on (`close_fds`, the default) does not inherit the slot.
            bare = self.tmp / "bare"
            subprocess.run([sys.executable, "-c", CHILD_REPORT, str(bare)], timeout=30, check=True,
                           env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "python")}, capture_output=True)
            self.assertEqual(bare.read_text(encoding="utf-8"), "False")
        self.assertEqual(waits, [])
        self.assertEqual(build_slot.fds(), ())
        # No declared count means no bound.
        with build_slot.hold(None, on_wait=lambda: waits.append("wait"), on_waited=lambda: waits.append("waited")):
            pass
        self.assertEqual(waits, [])

    def test_a_slot_stays_held_by_work_that_outlives_its_killed_holder(self) -> None:
        pids = self.tmp / "child-pid"
        home = self.tmp / "home-survivor"
        home.mkdir()
        ready = self.tmp / "ready-survivor"
        env = {**os.environ, "HOME": str(home), "PYTHONPATH": str(REPO_ROOT / "python")}
        holder = subprocess.Popen([sys.executable, str(HOLDER), "1", str(ready), sys.executable, "-c",
                                   CHILD_SURVIVES, str(pids)], env=env)
        self.holders.append(holder)
        self.wait_for(pids.exists, "the holder's child never started")
        pid, inherited = pids.read_text(encoding="utf-8").split()
        self.addCleanup(self.kill_quietly, int(pid))
        self.assertEqual(inherited, "True")  # the child holds the slot as the holder's descendant

        holder.send_signal(signal.SIGKILL)
        holder.wait()
        # The holder is dead but its child still builds: the slot is not free, so a waiter is not admitted.
        with self.assertRaises(build_slot.NoBuildSlot):
            with build_slot.hold(1, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0.5):
                self.fail("a build took the slot while a survivor of its killed holder still held it")
        self.kill_quietly(int(pid))
        self.wait_for(lambda: not self.alive(int(pid)), "the survivor did not end")
        with build_slot.hold(1, on_wait=lambda: None, on_waited=lambda: None, wait_limit=30):
            pass

    @staticmethod
    def alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    @staticmethod
    def kill_quietly(pid: int) -> None:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def test_a_slot_file_that_is_a_symlink_is_never_written_through(self) -> None:
        self.slots.mkdir(mode=0o1777)
        victim = self.tmp / "victim"
        victim.write_text("victim-original", encoding="utf-8")
        (self.slots / "slot-0.lock").symlink_to(victim)
        with self.assertRaises(OSError):
            with build_slot.hold(1, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0.3):
                self.fail("a symlinked slot was taken")
        self.assertEqual(victim.read_text(encoding="utf-8"), "victim-original")

    def test_a_value_is_inherited_only_from_a_descriptor_of_this_process_that_holds_a_slot_file_of_the_configured_directory(self) -> None:
        self.slots.mkdir(mode=0o1777)
        outside = self.tmp / "slot-0.lock"
        descriptor = os.open(outside, os.O_RDWR | os.O_CREAT, 0o666)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertFalse(build_slot.inherited({build_slot.ENV: f"{outside}:{descriptor}"}))
        inside = self.slots / "slot-0.lock"
        held = os.open(inside, os.O_RDWR | os.O_CREAT, 0o666)
        self.addCleanup(os.close, held)
        # Nothing holds the lock yet, so the file is no holder's.
        probe = os.open(inside, os.O_RDWR)
        self.addCleanup(os.close, probe)
        fcntl.flock(probe, fcntl.LOCK_SH)
        self.assertFalse(build_slot.inherited({build_slot.ENV: f"{inside}:{probe}"}))
        fcntl.flock(probe, fcntl.LOCK_UN)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertTrue(build_slot.inherited({build_slot.ENV: f"{inside}:{held}"}))
        # A descriptor of the same file that this process opened itself does not hold the lock that `held` does.
        self.assertFalse(build_slot.inherited({build_slot.ENV: f"{inside}:{probe}"}))
        # A descriptor of another file, one that is not open, a name that is no number and a missing value are refused.
        self.assertFalse(build_slot.inherited({build_slot.ENV: f"{inside}:{descriptor}"}))
        self.assertFalse(build_slot.inherited({build_slot.ENV: f"{inside}:9999"}))
        self.assertFalse(build_slot.inherited({build_slot.ENV: f"{inside}:token"}))
        self.assertFalse(build_slot.inherited({build_slot.ENV: f"{inside}:"}))
        self.assertFalse(build_slot.inherited({build_slot.ENV: str(held)}))
        # The probe left the lock as it found it: it is still held, so nothing else takes the slot.
        self.assertIsNone(build_slot._take(self.slots, 1))

    def test_a_live_waiter_is_next_for_a_freed_slot_and_an_ordinary_waiter_that_queued_first_waits_behind_it(self) -> None:
        holder, _ = self.start_holder("a", 1)
        order: list[str] = []
        waiting = {"ordinary": threading.Event(), "live": threading.Event()}
        got = {"ordinary": threading.Event(), "live": threading.Event()}
        release = {"ordinary": threading.Event(), "live": threading.Event()}

        def wait_for_slot(name: str, live: bool) -> None:
            with build_slot.hold(1, on_wait=waiting[name].set, on_waited=lambda: None, live=live):
                order.append(name)
                got[name].set()
                release[name].wait(30)

        threads = [threading.Thread(target=wait_for_slot, args=("ordinary", False)),
                   threading.Thread(target=wait_for_slot, args=("live", True))]
        for event in release.values():
            self.addCleanup(event.set)
        threads[0].start()
        self.addCleanup(threads[0].join, 30)
        self.assertTrue(waiting["ordinary"].wait(30))
        threads[1].start()
        self.addCleanup(threads[1].join, 30)
        self.assertTrue(waiting["live"].wait(30))

        holder.send_signal(signal.SIGKILL)
        holder.wait()
        self.assertTrue(got["live"].wait(30))
        time.sleep(0.6)
        self.assertEqual(order, ["live"])  # the live run was not overtaken, and the ordinary one does not preempt it
        self.assertFalse(got["ordinary"].is_set())
        release["live"].set()
        self.assertTrue(got["ordinary"].wait(30))
        self.assertEqual(order, ["live", "ordinary"])

    def test_freed_slots_go_to_waiters_in_arrival_order_even_when_the_latest_polls_first(self) -> None:
        directory = build_slot.slot_dir()
        occupant = build_slot._take(directory, 1)
        self.assertIsNotNone(occupant)
        line = {name: build_slot.join(directory, name, False) for name in ("a", "b", "c")}
        for waiting in line.values():
            self.addCleanup(build_slot.leave, waiting)
        # Nobody passes the held slot, and the latest waiter's poll finds nothing while it is held.
        self.assertIsNone(build_slot.try_admit(directory, 1, line["c"]))
        os.close(occupant[1])

        # The slot is free and C polls first: A, who arrived first, is next, so C gets nothing.
        self.assertIsNone(build_slot.try_admit(directory, 1, line["c"]))
        first = build_slot.try_admit(directory, 1, line["a"])
        self.assertIsNotNone(first)
        self.assertIsNone(build_slot.try_admit(directory, 1, line["c"]))
        self.assertIsNone(build_slot.try_admit(directory, 1, line["b"]))
        os.close(first[1])

        self.assertIsNone(build_slot.try_admit(directory, 1, line["c"]))
        second = build_slot.try_admit(directory, 1, line["b"])
        self.assertIsNotNone(second)
        os.close(second[1])
        third = build_slot.try_admit(directory, 1, line["c"])
        self.assertIsNotNone(third)
        os.close(third[1])
        # A waiter that took a slot has left the line, and a free slot with nobody ahead is taken at once.
        self.assertEqual(sorted(path.name for path in directory.glob("ticket-*.lock")), [])
        with build_slot.hold(1, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0):
            pass

    def test_several_slots_freed_at_once_go_to_the_first_waiters_even_when_the_latest_polls_first(self) -> None:
        directory = build_slot.slot_dir()
        occupants = [build_slot._take(directory, 3) for _ in range(3)]
        line = {name: build_slot.join(directory, name, False) for name in ("a", "b", "c")}
        for waiting in line.values():
            self.addCleanup(build_slot.leave, waiting)
        for occupant in occupants:
            os.close(occupant[1])

        # All three slots are free, yet C is third in line: A and B are served before it.
        self.assertIsNone(build_slot.try_admit(directory, 3, line["c"]))
        self.assertIsNone(build_slot.try_admit(directory, 3, line["b"]))
        taken = [build_slot.try_admit(directory, 3, line[name]) for name in ("a", "b", "c")]
        self.assertTrue(all(t is not None for t in taken), taken)
        for _path, descriptor in taken:
            os.close(descriptor)

    def test_a_taken_queue_lock_is_one_poll_that_finds_no_slot_and_never_a_hang(self) -> None:
        directory = build_slot.slot_dir()
        lock = build_slot.verify_queue.lock_queue(directory)
        self.assertIsNotNone(lock)
        self.addCleanup(os.close, lock)
        outcomes: list[object] = []

        def run(**options) -> None:
            try:
                with build_slot.hold(1, on_wait=lambda: None, on_waited=lambda: None, **options):
                    outcomes.append("held")
            except (build_slot.NoBuildSlot, build_slot.WaitStopped) as error:
                outcomes.append(type(error))

        for options, expected in (({"wait_limit": 0}, build_slot.NoBuildSlot),
                                  ({"stop": lambda: True}, build_slot.WaitStopped)):
            with self.subTest(options=list(options)):
                outcomes.clear()
                thread = threading.Thread(target=run, kwargs=options, daemon=True)
                thread.start()
                thread.join(5)
                self.assertEqual(outcomes, [expected])
        self.assertEqual(list(directory.glob("ticket-*.lock")), [])

    def test_the_line_reader_gives_each_waiter_its_place_and_creates_nothing(self) -> None:
        # No slot directory yet: the reader answers None and creates nothing.
        self.assertIsNone(build_slot.place("a"))
        self.assertFalse(self.slots.exists())

        directory = build_slot.slot_dir()
        line = {name: build_slot.join(directory, name, False) for name in ("a", "b", "c")}
        for waiting in line.values():
            self.addCleanup(build_slot.leave, waiting)
        before = sorted(path.name for path in directory.iterdir())
        self.assertEqual([build_slot.place(name) for name in ("a", "b", "c")], [1, 2, 3])
        self.assertIsNone(build_slot.place("not-in-line"))
        # A live waiter is served first, whatever its ticket number.
        late = build_slot.join(directory, "late-live", True)
        self.addCleanup(build_slot.leave, late)
        self.assertEqual([build_slot.place(name) for name in ("late-live", "a", "c")], [1, 2, 4])
        build_slot.leave(late)
        build_slot.leave(line["a"])
        self.assertIsNone(build_slot.place("a"))
        self.assertEqual(build_slot.place("b"), 1)
        self.assertEqual(sorted(path.name for path in directory.iterdir()),
                         [name for name in before if name != "ticket-000000000001.lock"])

    def test_a_waiter_killed_in_line_leaves_it_and_the_next_waiter_takes_the_freed_slot(self) -> None:
        occupant, _ = self.start_holder("occupant", 1)
        tickets = lambda: sorted(self.slots.glob("ticket-*.lock"))
        # A and B wait for the only slot, in that order; each holder process writes its ready file once it holds one.
        waiters = []
        for name in ("a", "b"):
            home = self.tmp / f"home-{name}"
            home.mkdir()
            ready = self.tmp / f"ready-{name}"
            env = {**os.environ, "HOME": str(home), "PYTHONPATH": str(REPO_ROOT / "python")}
            process = subprocess.Popen([sys.executable, str(HOLDER), "1", str(ready)], env=env)
            self.holders.append(process)
            waiters.append((process, ready))
            wanted = len(waiters)
            self.wait_for(lambda: len(tickets()) == wanted, f"waiter {name} never joined the line")
        (first, first_ready), (_, second_ready) = waiters
        dead_ticket = tickets()[0]

        first.kill()
        first.wait()
        occupant.kill()
        occupant.wait()

        # B, behind the dead A, takes the freed slot; a dead ticket counted as a waiter would block it forever.
        self.wait_for(second_ready.exists, "the waiter behind the killed one never took the freed slot")
        self.assertFalse(first_ready.exists())
        self.assertFalse(dead_ticket.exists())
        self.assertEqual(tickets(), [])

    def test_a_stop_ends_the_wait_for_a_slot_after_reporting_it(self) -> None:
        holder, _ = self.start_holder("a", 1)
        events: list[str] = []
        stop = iter([False, True])
        with self.assertRaises(build_slot.WaitStopped):
            with build_slot.hold(1, on_wait=lambda: events.append("wait"), on_waited=lambda: events.append("waited"),
                                 stop=lambda: next(stop)):
                self.fail("a build took a slot while the only one was held")
        self.assertEqual(events, ["wait", "waited"])
        self.assertNotIn(build_slot.ENV, os.environ)


class EnginePackageTest(unittest.TestCase):
    def test_the_engine_package_leaves_out_the_build_slot_and_its_import_chain(self) -> None:
        delivery = REPO_ROOT / "python/agent_tools/delivery"
        names = {p.name for p in size_caps.engine_modules(delivery)}
        self.assertEqual(names & {"build_slot.py", "verify_queue.py", "verify_history.py", "verify_slot.py"}, set())
        self.assertEqual(Path(build_slot.__file__).resolve().parent, REPO_ROOT / "python/agent_tools/hosts")


if __name__ == "__main__":
    unittest.main()
