"""The host build slots (#2447): `build_slot.hold` bounds the builds of every account on one host."""

from __future__ import annotations

import errno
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
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import host_admission, size_caps
from agent_tools.delivery.engine_ledger import RunState
from agent_tools.hosts import build_slot, slot_ancestry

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
        patched = mock.patch.object(host_admission, "load_optional_declaration", lambda: None)  # a count host, whatever this host declares
        patched.start()
        self.addCleanup(patched.stop)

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

    def test_a_process_carrying_a_holders_value_with_no_marker_is_refused_where_the_process_tables_answer(self) -> None:
        _, first_value = self.start_holder("a", 2)
        _, second_value = self.start_holder("b", 2)
        for value in (first_value, second_value):
            with mock.patch.dict(os.environ, {build_slot.ENV: value}):
                with self.assertRaises(build_slot.NoBuildSlot):
                    with build_slot.hold(2, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0.3):
                        self.fail("a process that carries a holder's value, with tables that answer, skipped admission")

    def test_holders_of_two_homes_share_the_host_slots_and_a_sigkilled_holder_frees_its_own(self) -> None:
        first, first_value = self.start_holder("a", 2)
        second, second_value = self.start_holder("b", 2)

        self.assertEqual(stat.S_IMODE(self.slots.stat().st_mode), 0o1777)
        # The slots, and the queue's two files; a waiter that took its slot left no ticket behind (issue 2492).
        self.assertEqual(sorted(path.name for path in self.slots.iterdir()),
                         ["queue.lock", "slot-0.lock", "slot-1.lock"])
        for path in self.slots.iterdir():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o666)
        first_file = first_value.rsplit(":", 1)[0]
        second_file = second_value.rsplit(":", 1)[0]
        self.assertEqual({Path(first_file).name, Path(second_file).name}, {"slot-0.lock", "slot-1.lock"})

        # This process is no descendant of either holder: their exported values name no descriptor of its own, so
        # `inherited` is false. A build that carries one and is marked handed (the 2493 engine marks what it starts) still
        # waits, and gives up, while both slots are held.
        self.assertFalse(build_slot.inherited({}))
        for value in (first_value, second_value):
            self.assertFalse(build_slot.inherited({build_slot.ENV: value}))
            with mock.patch.dict(os.environ, {build_slot.ENV: value, build_slot.HANDED_ENV: "1"}):
                with self.assertRaises(build_slot.NoBuildSlot):
                    with build_slot.hold(2, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0.3):
                        self.fail("a process that carries a holder's value and the handed marker skipped admission")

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

    def test_a_slot_is_free_when_the_block_that_took_it_ends_whatever_a_detached_child_kept_open(self) -> None:
        # The owner's answer (#2511): a slot is released when the run or command that took it ends, for `take` (the
        # engine's heavy steps, `verify-slot run --build`) and `hold` (`fail-proof`) alike.
        for taker in (build_slot.take, build_slot.hold):
            with self.subTest(taker=taker.__name__):
                with taker(1, on_wait=lambda: None, on_waited=lambda: None) as slot:
                    descriptors = (slot.descriptor,) if slot is not None else build_slot.fds()  # `hold` yields None
                    self.assertEqual(len(descriptors), 1)
                    server = subprocess.Popen(
                        [sys.executable, "-c", "import time; time.sleep(120)"], pass_fds=descriptors,
                        start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL)
                    self.holders.append(server)
                try:
                    with build_slot.take(1, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0):
                        pass
                except build_slot.NoBuildSlot:
                    self.fail("the slot stayed held after the block that took it ended")
                self.assertIsNone(server.poll())  # the child outlived the block, holding the descriptor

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

    def test_a_claim_an_older_process_wrote_with_more_fields_is_read_for_its_kind_admission_and_arrival_only(self) -> None:
        directory = build_slot.slot_dir()
        taken = [build_slot._take(directory, 4) for _ in range(4)]
        self.addCleanup(lambda: [os.close(descriptor) for _path, descriptor in taken])
        older = {"admitted_at": 5.5, "alone": True, "arrived": 7, "charge": 1 << 30, "holder": 99, "kind": "o/r just test",
                 "orphaned": False, "raises": {"1:ab": 3}, "used": 4, "used_at": 6.0}
        build_slot._write(taken[0][1], json.dumps(older).encode("utf-8"))
        build_slot._write(taken[1][1], b"not json")
        build_slot._write(taken[2][1], json.dumps({**older, "key": "run-a/build"}).encode("utf-8"))
        build_slot._write(taken[3][1], json.dumps({**older, "key": 4242}).encode("utf-8"))
        self.assertEqual(build_slot.held_claims(directory, 4), [
            build_slot.Claim("o/r just test", 5.5, 7, None), build_slot.Claim(None, None),
            build_slot.Claim("o/r just test", 5.5, 7, "run-a/build"), build_slot.Claim("o/r just test", 5.5, 7, None)])

    def test_a_slot_a_count_host_admits_records_the_takers_key_kind_and_admitted_time_and_the_reader_lists_them(self) -> None:
        before = time.time()
        for key, expected in (("run-a/build", "run-a/build"), (None, str(os.getpid()))):
            with self.subTest(key=key):
                with build_slot.take(2, on_wait=lambda: None, on_waited=lambda: None, key=key, kind="build") as slot:
                    claim = json.loads(slot.path.read_text(encoding="utf-8"))
                    self.assertEqual((claim["key"], claim["kind"]), (expected, "build"))
                    state = build_slot.slots(2)[0]
                    self.assertEqual((state.held, state.key, state.kind), (True, expected, "build"))
                    self.assertTrue(before <= state.admitted_at <= time.time())

    def test_a_claim_is_read_whole_at_the_largest_size_the_reader_takes_and_a_longer_key_and_kind_are_cut_to_fit(self) -> None:
        directory = build_slot.slot_dir()
        taken = [build_slot._take(directory, 2) for _ in range(2)]
        self.addCleanup(lambda: [os.close(descriptor) for _path, descriptor in taken])
        room = build_slot.CLAIM_BYTES - len(build_slot._claim_bytes(build_slot.Claim("build", 5.5, 1, "")))
        exact = build_slot.Claim("build", 5.5, 1, "k" * room)
        build_slot._write(taken[0][1], build_slot._claim_bytes(exact))
        self.assertEqual(os.fstat(taken[0][1]).st_size, build_slot.CLAIM_BYTES)  # the record is as large as the reader reads
        long = build_slot.Claim("b" * 1200, 5.5, 1, "k" * 3000)
        build_slot._write(taken[1][1], build_slot._claim_bytes(long))
        self.assertLessEqual(os.fstat(taken[1][1]).st_size, build_slot.CLAIM_BYTES)
        self.assertEqual(build_slot.held_claims(directory, 2)[0], exact)
        clipped = build_slot.held_claims(directory, 2)[1]
        self.assertEqual((clipped.admitted_at, clipped.arrived), (5.5, 1))
        self.assertTrue(clipped.key and "k" * 3000 != clipped.key and "k" * len(clipped.key) == clipped.key)
        self.assertTrue(clipped.kind and "b" * len(clipped.kind) == clipped.kind)

    def test_the_slot_reader_reads_slot_files_it_may_only_read(self) -> None:
        directory = build_slot.slot_dir()
        held = build_slot._take(directory, 2, build_slot.Claim("build", 5.5, 1, "run-a/build"))
        self.addCleanup(os.close, held[1])
        free = directory / "slot-1.lock"
        free.write_bytes(build_slot._claim_bytes(build_slot.Claim("stale", 6.5, 2, "gone")))
        for path in (held[0], free):
            path.chmod(0o444)  # a reader with no write access to a regular slot file
        self.assertEqual(build_slot.slots(2), [build_slot.SlotState(0, True, "run-a/build", "build", 5.5), build_slot.SlotState(1, False)])
        self.assertEqual(build_slot.held_count(directory, 2), 1)

    def test_an_activation_waiting_in_line_takes_the_first_freed_slot_ahead_of_two_waiting_deliveries_which_keep_their_order(self) -> None:
        directory = build_slot.slot_dir()
        occupants = [build_slot._take(directory, 2) for _ in range(2)]
        line = {"a": build_slot.join(directory, "a", False), "b": build_slot.join(directory, "b", False)}
        line["activation"] = build_slot.join(directory, "activation", False, activation=True)
        for waiting in line.values():
            self.addCleanup(build_slot.leave, waiting)
        # Both slots are held: nobody takes one, the activation included.
        self.assertIsNone(build_slot.try_admit(directory, 2, line["activation"]))

        # One slot frees and the deliveries poll first: the activation, last to arrive, is still served first.
        os.close(occupants[0][1])
        self.assertIsNone(build_slot.try_admit(directory, 2, line["a"]))
        self.assertIsNone(build_slot.try_admit(directory, 2, line["b"]))
        first = build_slot.try_admit(directory, 2, line["activation"])
        self.assertIsNotNone(first)
        self.addCleanup(os.close, line["activation"].holding)  # the activation marker goes with its slot

        # The next freed slots go to a, then b, whatever the order of their polls.
        os.close(occupants[1][1])
        self.assertIsNone(build_slot.try_admit(directory, 2, line["b"]))
        second = build_slot.try_admit(directory, 2, line["a"])
        self.assertIsNotNone(second)
        self.assertIsNone(build_slot.try_admit(directory, 2, line["b"]))
        os.close(first[1])
        third = build_slot.try_admit(directory, 2, line["b"])
        self.assertIsNotNone(third)
        for _path, descriptor in (second, third):
            os.close(descriptor)

    def test_an_activation_never_takes_a_held_slot_and_a_second_activation_waits_behind_the_first(self) -> None:
        directory = build_slot.slot_dir()
        holders = [self.start_holder(name, 2)[0] for name in ("h0", "h1")]
        first = build_slot.join(directory, "first", False, activation=True)
        second = build_slot.join(directory, "second", False, activation=True)
        delivery = build_slot.join(directory, "delivery", False)
        for waiting in (first, second, delivery):
            self.addCleanup(build_slot.leave, waiting)
        # Every slot is held by another process: the activations' polls take nothing and every holder keeps its slot.
        for waiting in (first, second, delivery):
            self.assertIsNone(build_slot.try_admit(directory, 2, waiting))
        self.assertTrue(all(process.poll() is None for process in holders))
        self.assertIsNone(build_slot._take(directory, 2))

        # One slot frees: the first activation takes it.
        holders[0].kill()
        holders[0].wait()
        taken = build_slot.try_admit(directory, 2, first)
        self.assertIsNotNone(taken)

        # Another frees while the first activation holds its slot: the second takes none, and a delivery behind it does,
        # though a second activation announced itself ahead of it.
        holders[1].kill()
        holders[1].wait()
        self.assertIsNone(build_slot.try_admit(directory, 2, second))
        announced = build_slot.announce(directory, build_slot.arrival_stamp(), False, True)
        self.addCleanup(build_slot.withdraw, announced)
        taken_delivery = build_slot.try_admit(directory, 2, delivery)
        self.assertIsNotNone(taken_delivery)
        self.assertIsNone(build_slot.try_admit(directory, 2, second))

        # The first activation's slot frees: the second takes it.
        os.close(first.holding)
        os.close(taken[1])
        taken_second = build_slot.try_admit(directory, 2, second)
        self.assertIsNotNone(taken_second)
        for _path, descriptor in (taken_delivery, taken_second):
            os.close(descriptor)
        os.close(second.holding)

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

    def test_the_slot_reader_takes_no_queue_lock_creates_or_removes_nothing_and_gives_an_empty_list_for_an_unreadable_directory(self) -> None:
        self.assertEqual(build_slot.slots(2), [])  # no slot directory: nothing is listed free, and nothing is created
        self.assertFalse(self.slots.exists())
        directory = build_slot.slot_dir()
        taken = build_slot._take(directory, 1)
        self.assertIsNotNone(taken)
        self.addCleanup(os.close, taken[1])
        ready = self.tmp / "queue-ready"
        script = ("import sys, time\nfrom pathlib import Path\nfrom agent_tools.delivery import verify_queue\n"
                  "assert verify_queue.lock_queue(Path(sys.argv[1])) is not None\nPath(sys.argv[2]).write_text('ok')\ntime.sleep(120)\n")
        process = subprocess.Popen([sys.executable, "-c", script, str(directory), str(ready)],
                                   env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "python")})
        self.holders.append(process)
        self.wait_for(ready.exists, "the child never took queue.lock")
        before = sorted(os.listdir(directory))
        answers: list[list[build_slot.SlotState]] = []
        reader = threading.Thread(target=lambda: answers.append(build_slot.slots(4)), daemon=True)
        reader.start()
        reader.join(10)  # a reader that waited for queue.lock would still be waiting, the child holding it for 120 s
        self.assertFalse(reader.is_alive(), "the reader waited for queue.lock")
        self.assertIsNone(process.poll())  # the child still holds queue.lock as the read returns
        states = answers[0]
        self.assertEqual([state.held for state in states], [True, False, False, False])  # a taken queue.lock stops no read
        self.assertEqual(sorted(os.listdir(directory)), before)
        with mock.patch("os.listdir", side_effect=PermissionError(errno.EACCES, "not readable")):  # whatever the reader's privilege
            self.assertEqual(build_slot.slots(2), [])  # a directory it may not read lists no slot held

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
        # The one new file is the live waiter's marker, which stays like the slot files.
        self.assertEqual(sorted(path.name for path in directory.iterdir()),
                         sorted([name for name in before if name != "ticket-000000000001.lock"]
                                + [build_slot.LIVE_MARKER]))

    def test_the_line_reader_shows_a_waiting_activation_first_and_marks_it_and_creates_nothing(self) -> None:
        directory = build_slot.slot_dir()
        line = {name: build_slot.join(directory, name, False) for name in ("a", "b")}
        line["activation"] = build_slot.join(directory, "activation", False, activation=True)
        for waiting in line.values():
            self.addCleanup(build_slot.leave, waiting)
        before = sorted(path.name for path in directory.iterdir())

        listed = [(waiter.key, waiter.activation) for waiter in build_slot.line()]
        self.assertEqual(listed, [("activation", True), ("a", False), ("b", False)])
        self.assertEqual([build_slot.place(name) for name in ("activation", "a", "b")], [1, 2, 3])

        since = "2026-11-21T16:00:00Z"
        viewed = {name: build_slot.wait_view(
            RunState(run=name, project="p", issue=1, stage=None, step=None, wait={"wait": "host-build", "since": since},
                     stop=None, done=False, last_event=None, process=None, alive=True),
            datetime(2026, 11, 21, 16, 0, 5, tzinfo=timezone.utc)) for name in ("activation", "a")}
        viewed = {name: state.wait for name, state in viewed.items()}
        self.assertEqual({name: wait["activation_ahead"] for name, wait in viewed.items()},
                         {"activation": False, "a": True})
        self.assertEqual(sorted(path.name for path in directory.iterdir()), before)

    def test_the_status_reading_of_a_run_not_in_line_shows_no_activation_ahead_of_it(self) -> None:
        directory = build_slot.slot_dir()
        waiting = build_slot.join(directory, "activation", False, activation=True)
        self.addCleanup(build_slot.leave, waiting)
        state = RunState(run="between-polls", project="p", issue=1, stage=None, step=None,
                         wait={"wait": "host-build", "since": "2026-11-21T16:00:00Z"},
                         stop=None, done=False, last_event=None, process=None, alive=True)
        viewed = build_slot.wait_view(state, datetime(2026, 11, 21, 16, 0, 5, tzinfo=timezone.utc)).wait
        self.assertEqual((viewed["place"], viewed["activation_ahead"]), (None, False))

    def test_the_line_reader_ranks_a_waiting_activation_last_while_another_activation_holds_the_marker(self) -> None:
        directory = build_slot.slot_dir()
        first = build_slot.join(directory, "first", False, activation=True)
        second = build_slot.join(directory, "second", False, activation=True)
        delivery = build_slot.join(directory, "delivery", False)
        for waiting in (first, second, delivery):
            self.addCleanup(build_slot.leave, waiting)
        taken = build_slot.try_admit(directory, 1, first)  # the first activation takes the slot and the marker
        self.assertIsNotNone(taken)
        self.addCleanup(os.close, taken[1])
        self.addCleanup(os.close, first.holding)

        # try_admit passes a delivery over the second activation now, and the readers show the same order.
        self.assertEqual([waiter.key for waiter in build_slot.line()], ["delivery", "second"])
        self.assertEqual(build_slot.standing("delivery"), (1, False))
        self.assertEqual(build_slot.standing("second"), (2, False))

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


    def start_waiter(self, key: str, events: list[str], release: threading.Event, **options) -> threading.Event:
        """A thread that waits in `hold` under `key`; the event it returns is set once it holds a slot."""
        got = threading.Event()

        def run() -> None:
            with build_slot.hold(1, on_wait=lambda: None, on_waited=lambda: None, key=key, **options):
                events.append(key)
                got.set()
                release.wait(30)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 30)
        self.addCleanup(release.set)
        return got

    def test_a_waiter_that_found_the_queue_lock_taken_keeps_its_place_ahead_of_later_arrivals(self) -> None:
        directory = build_slot.slot_dir()
        occupant = build_slot._take(directory, 1)
        lock = build_slot.verify_queue.lock_queue(directory)
        self.assertIsNotNone(lock)
        waited: list[str] = []
        events: list[str] = []
        release = threading.Event()
        with mock.patch.object(build_slot, "QUEUE_RETRY_SECONDS", 1.0):
            got = self.start_waiter("a", events, release)
            time.sleep(0.5)  # A has arrived, found the queue lock taken and sleeps until its retry
            os.close(lock)
            line = {name: build_slot.join(directory, name, False) for name in ("b", "c")}
            for waiting in line.values():
                self.addCleanup(build_slot.leave, waiting)
            self.wait_for(lambda: len(list(directory.glob("ticket-*.lock"))) == 3, "A never joined the line")
            self.assertEqual(build_slot.place("a"), 1)
            self.assertEqual([build_slot.place(name) for name in ("b", "c")], [2, 3])
            os.close(occupant[1])
            self.assertIsNone(build_slot.try_admit(directory, 1, line["c"]))
            self.assertIsNone(build_slot.try_admit(directory, 1, line["b"]))
            self.assertTrue(got.wait(30))
            self.assertEqual(events, ["a"])
            self.assertIsNone(build_slot.try_admit(directory, 1, line["b"]))
            release.set()

    def test_a_free_slot_is_not_taken_by_a_later_arrival_while_an_earlier_one_has_no_ticket_yet(self) -> None:
        directory = build_slot.slot_dir()
        lock = build_slot.verify_queue.lock_queue(directory)
        self.assertIsNotNone(lock)
        events: list[str] = []
        release = threading.Event()
        with mock.patch.object(build_slot, "QUEUE_RETRY_SECONDS", 1.0):
            got = self.start_waiter("a", events, release)
            time.sleep(0.5)
            os.close(lock)
            later = build_slot.join(directory, "b", False)
            self.addCleanup(build_slot.leave, later)
            self.assertIsNone(build_slot.try_admit(directory, 1, later))
            self.assertTrue(got.wait(30))
            self.assertEqual(events, ["a"])

    def test_a_waiter_is_reported_waiting_only_once_it_has_its_place_in_the_line(self) -> None:
        directory = build_slot.slot_dir()
        occupant = build_slot._take(directory, 1)
        self.addCleanup(os.close, occupant[1])
        lock = build_slot.verify_queue.lock_queue(directory)
        waiting_places: list[int | None] = []
        reported = threading.Event()

        def run() -> None:
            try:
                with build_slot.hold(1, on_wait=lambda: (waiting_places.append(build_slot.place("w")), reported.set()),
                                     on_waited=lambda: None, key="w", wait_limit=1.5):
                    pass
            except build_slot.NoBuildSlot:
                pass

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 30)
        time.sleep(0.5)
        self.assertFalse(reported.is_set())  # the queue lock is taken: no ticket, so no wait is reported
        os.close(lock)
        self.assertTrue(reported.wait(30))
        self.assertEqual(waiting_places, [1])

    def test_a_dead_waiters_ticket_does_not_hold_back_the_next_waiter_while_a_reader_holds_a_shared_lock_on_it(self) -> None:
        directory = build_slot.slot_dir()
        dead = build_slot.join(directory, "dead", False)
        ticket = dead.ticket.path
        os.close(dead.ticket.descriptor)  # the waiter was killed: its lock is gone, its file stays
        reader = os.open(ticket, os.O_RDWR)
        self.addCleanup(os.close, reader)
        fcntl.flock(reader, fcntl.LOCK_SH | fcntl.LOCK_NB)  # a status reader is suspended holding its probe
        line = build_slot.join(directory, "next", False)
        self.addCleanup(build_slot.leave, line)
        taken = build_slot.try_admit(directory, 1, line)
        self.assertIsNotNone(taken)
        os.close(taken[1])
        self.assertFalse(ticket.exists())

    def test_a_slot_file_that_cannot_be_read_does_not_stop_a_free_one_being_taken_and_none_is_created_beyond_it(self) -> None:
        directory = build_slot.slot_dir()
        victim = self.tmp / "victim"
        victim.write_text("victim", encoding="utf-8")
        (directory / "slot-1.lock").symlink_to(victim)
        line = build_slot.join(directory, "a", False)
        self.addCleanup(build_slot.leave, line)
        taken = build_slot.try_admit(directory, 3, line)
        self.assertIsNotNone(taken)
        self.assertEqual(taken[0].name, "slot-0.lock")
        os.close(taken[1])
        self.assertFalse((directory / "slot-2.lock").exists())
        self.assertEqual(victim.read_text(encoding="utf-8"), "victim")

    def test_an_ordinary_waiter_yields_to_a_live_waiter_of_an_older_module_that_has_no_ticket(self) -> None:
        directory = build_slot.slot_dir()
        # An older module's live waiter registers a shared lock on the marker and takes no ticket.
        marker = build_slot.verify_queue.open_shared(directory / build_slot.LIVE_MARKER)
        fcntl.flock(marker, fcntl.LOCK_SH | fcntl.LOCK_NB)
        line = build_slot.join(directory, "ordinary", False)
        self.addCleanup(build_slot.leave, line)
        self.assertIsNone(build_slot.try_admit(directory, 1, line))
        os.close(marker)
        taken = build_slot.try_admit(directory, 1, line)
        self.assertIsNotNone(taken)
        os.close(taken[1])

    def test_take_hands_each_thread_its_own_slot_and_leaves_the_environment_alone(self) -> None:
        first_has, second_has = threading.Event(), threading.Event()
        release_first, release_second = threading.Event(), threading.Event()
        slots: dict[str, object] = {}
        environment: dict[str, object] = {}

        def work(name: str, has: threading.Event, release: threading.Event) -> None:
            with build_slot.take(2, on_wait=lambda: None, on_waited=lambda: None) as slot:
                slots[name] = slot
                environment[name] = os.environ.get(build_slot.ENV)
                has.set()
                release.wait(30)

        threads = [threading.Thread(target=work, args=("first", first_has, release_first)),
                   threading.Thread(target=work, args=("second", second_has, release_second))]
        for thread in threads:
            thread.start()
            self.addCleanup(thread.join, 30)
            self.addCleanup(release_first.set)
            self.addCleanup(release_second.set)
        self.assertTrue(first_has.wait(30) and second_has.wait(30))
        self.assertEqual({slot.path.name for slot in slots.values()}, {"slot-0.lock", "slot-1.lock"})
        self.assertFalse(any(slot.inherited for slot in slots.values()))
        self.assertEqual(environment, {"first": None, "second": None})
        self.assertNotIn(build_slot.ENV, os.environ)

        # A third take waits while both are held, and gets a slot once one of the two ends.
        waiting, got = threading.Event(), threading.Event()

        def third() -> None:
            with build_slot.take(2, on_wait=waiting.set, on_waited=lambda: None):
                got.set()

        last = threading.Thread(target=third)
        last.start()
        self.addCleanup(last.join, 30)
        self.assertTrue(waiting.wait(30))
        time.sleep(0.5)
        self.assertFalse(got.is_set())
        release_first.set()
        self.assertTrue(got.wait(30))
        release_second.set()


PROBE_TAKE = """
import sys
from agent_tools.hosts import build_slot
try:
    with build_slot.take(2, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0) as slot:
        print("none" if slot is None else "slot")
except build_slot.NoBuildSlot:
    print("no-slot")
"""

# The same probe with every process-table reader answering nothing, as ps does in a sandboxed shell: only the name route can answer.
PROBE_BLIND = """
from agent_tools.hosts import slot_ancestry
slot_ancestry._linux_ancestors = lambda: []
slot_ancestry._macos_ancestors = lambda: ([], True)
slot_ancestry._linux_holding = slot_ancestry._macos_holding = lambda files: None  # unreadable, not "nobody holds"
""" + PROBE_TAKE


class ProcessTablesUnreadableTest(unittest.TestCase):
    """The readers answer None, not "nobody holds", when the process tables cannot be read, and the name route then decides
    (#2561, ADR-delivery-042). The real readers run; only what ps, lsof and /proc would print is stubbed."""

    ANCESTOR = 4242

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.slots = Path(scratch.name)
        self.path = self.slots / "slot-0.lock"
        self.path.touch()

    def lsof(self, own: str, ancestors: str):
        """A `_run` whose lsof prints `own` when asked about this process alone and `ancestors` when asked about the ancestors."""
        def run(argv: list[str]) -> str:
            return own if argv[argv.index("-p") + 1] == str(os.getpid()) else ancestors
        return run

    def test_the_macos_reader_is_unreadable_when_lsof_does_not_show_this_process_its_own_open_file(self) -> None:
        with mock.patch.object(slot_ancestry, "_macos_ancestors", return_value=([self.ANCESTOR], True)):
            with mock.patch.object(slot_ancestry, "_run", self.lsof("", f"p{self.ANCESTOR}\n")):
                self.assertIsNone(slot_ancestry._macos_holding([self.path]))
            with mock.patch.object(slot_ancestry, "_run", self.lsof(f"p{os.getpid()}\n", "")):
                self.assertEqual(slot_ancestry._macos_holding([self.path]), [])
            with mock.patch.object(slot_ancestry, "_run", self.lsof(f"p{os.getpid()}\n", f"p{self.ANCESTOR}\n")):
                self.assertEqual(slot_ancestry._macos_holding([self.path]), [self.path])
        with mock.patch.object(slot_ancestry, "_macos_ancestors", return_value=([], True)):
            self.assertIsNone(slot_ancestry._macos_holding([self.path]))

    def test_an_lsof_read_that_times_out_on_a_slot_file_leaves_the_tables_unreadable(self) -> None:
        def run(argv: list[str], **_: object) -> types.SimpleNamespace:
            if argv[argv.index("-p") + 1] != str(os.getpid()):
                raise subprocess.TimeoutExpired(argv, slot_ancestry.TABLE_SECONDS)
            return types.SimpleNamespace(stdout=f"p{os.getpid()}\n", returncode=0)
        fake_subprocess = types.SimpleNamespace(run=run, DEVNULL=subprocess.DEVNULL, SubprocessError=subprocess.SubprocessError,
                                                TimeoutExpired=subprocess.TimeoutExpired)
        with mock.patch.object(slot_ancestry, "_macos_ancestors", return_value=([self.ANCESTOR], True)), \
                mock.patch.object(slot_ancestry, "subprocess", fake_subprocess):
            self.assertIsNone(slot_ancestry._macos_holding([self.path]))

    def test_an_lsof_read_with_no_answer_on_a_later_slot_file_keeps_a_locked_holder_already_found(self) -> None:
        other = self.slots / "slot-1.lock"
        other.touch()

        def run(argv: list[str]) -> str | None:
            if argv[argv.index("-p") + 1] == str(os.getpid()):
                return f"p{os.getpid()}\n"
            return None if argv[-1] == str(other) else f"p{self.ANCESTOR}\n"
        with mock.patch.object(slot_ancestry, "_macos_ancestors", return_value=([self.ANCESTOR], True)), \
                mock.patch.object(slot_ancestry, "_run", run), mock.patch.object(slot_ancestry, "sys", types.SimpleNamespace(platform="darwin")):
            self.assertIsNone(slot_ancestry._macos_holding([self.path, other]))  # slot-0 is open but unlocked: no holder found
            with open(self.path, "rb") as holder:
                fcntl.flock(holder, fcntl.LOCK_EX)
                self.assertEqual(slot_ancestry._macos_holding([self.path, other]), [self.path])
                self.assertEqual(slot_ancestry._macos_holding([other, self.path]), [self.path])  # any listing order
                self.assertTrue(slot_ancestry.held_by_ancestor(self.slots))

    def test_the_linux_reader_is_unreadable_when_no_ancestors_descriptors_can_be_listed(self) -> None:
        with mock.patch.object(slot_ancestry, "_linux_ancestors", return_value=[self.ANCESTOR]):
            with mock.patch.object(os, "listdir", side_effect=OSError("sandboxed")):
                self.assertIsNone(slot_ancestry._linux_holding([self.path]))
            with mock.patch.object(os, "listdir", lambda path: []):
                self.assertEqual(slot_ancestry._linux_holding([self.path]), [])
        with mock.patch.object(slot_ancestry, "_linux_ancestors", return_value=[]):
            self.assertIsNone(slot_ancestry._linux_holding([self.path]))

    def test_with_unreadable_tables_the_name_decides_and_with_readable_ones_no_ancestor_holding_means_no_holder(self) -> None:
        named = {slot_ancestry.ENV: f"{self.path}:5"}
        blind = self.lsof("", f"p{self.ANCESTOR}\n")
        sees = self.lsof(f"p{os.getpid()}\n", "")
        fake_darwin = types.SimpleNamespace(platform="darwin")
        with open(self.path, "rb") as holder, mock.patch.object(slot_ancestry, "sys", fake_darwin), \
                mock.patch.object(slot_ancestry, "_macos_ancestors", return_value=([self.ANCESTOR], True)):
            fcntl.flock(holder, fcntl.LOCK_EX)
            with mock.patch.object(slot_ancestry, "_run", blind):
                with mock.patch.dict(os.environ, named):
                    os.environ.pop(slot_ancestry.HANDED_ENV, None)
                    self.assertTrue(slot_ancestry.held_by_ancestor(self.slots))
                with mock.patch.dict(os.environ, {**named, slot_ancestry.HANDED_ENV: "1"}):
                    self.assertFalse(slot_ancestry.held_by_ancestor(self.slots))
                with mock.patch.dict(os.environ, {}, clear=False):
                    os.environ.pop(slot_ancestry.ENV, None)
                    os.environ.pop(slot_ancestry.HANDED_ENV, None)
                    self.assertFalse(slot_ancestry.held_by_ancestor(self.slots))
            with mock.patch.object(slot_ancestry, "_run", sees), mock.patch.dict(os.environ, named):
                os.environ.pop(slot_ancestry.HANDED_ENV, None)
                self.assertFalse(slot_ancestry.held_by_ancestor(self.slots))

    def test_a_ps_read_that_times_out_leaves_the_tables_unreadable_and_the_handed_name_starts_the_take_at_once(self) -> None:
        def run(argv: list[str], **_: object) -> types.SimpleNamespace:
            if argv[0] == slot_ancestry.PS:
                run.ps_reads += 1
                if run.ps_reads > 1:
                    raise subprocess.TimeoutExpired(argv, slot_ancestry.TABLE_SECONDS)
                return types.SimpleNamespace(stdout=f"{self.ANCESTOR}\n", returncode=0)
            asked = argv[argv.index("-p") + 1]
            return types.SimpleNamespace(stdout=f"p{os.getpid()}\n" if asked == str(os.getpid()) else "", returncode=1)
        run.ps_reads = 0
        fake_subprocess = types.SimpleNamespace(run=run, DEVNULL=subprocess.DEVNULL, SubprocessError=subprocess.SubprocessError,
                                                TimeoutExpired=subprocess.TimeoutExpired)
        waited = mock.Mock()
        environment = {slot_ancestry.ENV: f"{self.path}:999", build_slot.DIR_ENV: str(self.slots)}
        with open(self.path, "rb") as holder, mock.patch.object(slot_ancestry, "sys", types.SimpleNamespace(platform="darwin")), \
                mock.patch.object(slot_ancestry, "subprocess", fake_subprocess), mock.patch.dict(os.environ, environment):
            os.environ.pop(slot_ancestry.HANDED_ENV, None)
            fcntl.flock(holder, fcntl.LOCK_EX)
            self.assertIsNone(slot_ancestry._macos_holding([self.path]))
            self.assertTrue(slot_ancestry.held_by_ancestor(self.slots))
            with build_slot.take(2, on_wait=waited, on_waited=waited, wait_limit=0) as slot:
                self.assertIsNone(slot)
        waited.assert_not_called()

    def test_a_ps_read_that_prints_a_partial_table_and_exits_non_zero_leaves_the_tables_unreadable(self) -> None:
        def run(argv: list[str], **_: object) -> types.SimpleNamespace:
            if argv[0] == slot_ancestry.PS:
                run.ps_reads += 1
                if run.ps_reads == 1:
                    return types.SimpleNamespace(stdout=f"{self.ANCESTOR}\n", returncode=0)
                return types.SimpleNamespace(stdout="1\n", returncode=1)
            asked = argv[argv.index("-p") + 1]
            return types.SimpleNamespace(stdout=f"p{os.getpid()}\n" if asked == str(os.getpid()) else "", returncode=1)
        run.ps_reads = 0
        fake_subprocess = types.SimpleNamespace(run=run, DEVNULL=subprocess.DEVNULL, SubprocessError=subprocess.SubprocessError,
                                                TimeoutExpired=subprocess.TimeoutExpired)
        environment = {slot_ancestry.ENV: f"{self.path}:999", build_slot.DIR_ENV: str(self.slots)}
        with open(self.path, "rb") as holder, mock.patch.object(slot_ancestry, "sys", types.SimpleNamespace(platform="darwin")), \
                mock.patch.object(slot_ancestry, "subprocess", fake_subprocess), mock.patch.dict(os.environ, environment):
            os.environ.pop(slot_ancestry.HANDED_ENV, None)
            fcntl.flock(holder, fcntl.LOCK_EX)
            self.assertIsNone(slot_ancestry._macos_holding([self.path]))
            self.assertTrue(slot_ancestry.held_by_ancestor(self.slots))

    def test_a_ps_read_cut_above_the_holder_still_finds_a_holder_among_the_pids_already_listed(self) -> None:
        def run(argv: list[str], **_: object) -> types.SimpleNamespace:
            if argv[0] == slot_ancestry.PS:
                run.ps_reads += 1
                if run.ps_reads > 1:
                    raise subprocess.TimeoutExpired(argv, slot_ancestry.TABLE_SECONDS)
                return types.SimpleNamespace(stdout=f"{self.ANCESTOR}\n", returncode=0)
            asked = argv[argv.index("-p") + 1]
            shown = f"p{os.getpid()}\n" if asked == str(os.getpid()) else f"p{self.ANCESTOR}\n"
            return types.SimpleNamespace(stdout=shown, returncode=0)
        run.ps_reads = 0
        fake_subprocess = types.SimpleNamespace(run=run, DEVNULL=subprocess.DEVNULL, SubprocessError=subprocess.SubprocessError,
                                                TimeoutExpired=subprocess.TimeoutExpired)
        environment = {build_slot.DIR_ENV: str(self.slots)}
        with open(self.path, "rb") as holder, mock.patch.object(slot_ancestry, "sys", types.SimpleNamespace(platform="darwin")), \
                mock.patch.object(slot_ancestry, "subprocess", fake_subprocess), mock.patch.dict(os.environ, environment):
            os.environ.pop(slot_ancestry.ENV, None)
            os.environ.pop(slot_ancestry.HANDED_ENV, None)
            fcntl.flock(holder, fcntl.LOCK_EX)
            self.assertEqual(slot_ancestry._macos_holding([self.path]), [self.path])
            self.assertTrue(slot_ancestry.held_by_ancestor(self.slots))

    def _run_with_ps(self, ps_parent: object, holds: Path | None) -> object:
        """A stub of subprocess.run: ps answers by `ps_parent(read number)`; lsof shows the ancestor open on `holds` only."""
        def run(argv: list[str], **_: object) -> types.SimpleNamespace:
            if argv[0] == slot_ancestry.PS:
                run.ps_reads += 1
                answer = ps_parent(run.ps_reads)
                if answer is None:
                    raise subprocess.TimeoutExpired(argv, slot_ancestry.TABLE_SECONDS)
                return types.SimpleNamespace(stdout=f"{answer}\n", returncode=0)
            asked = argv[argv.index("-p") + 1]
            shown = f"p{os.getpid()}\n" if asked == str(os.getpid()) else (f"p{self.ANCESTOR}\n" if argv[-1] == str(holds) else "")
            return types.SimpleNamespace(stdout=shown, returncode=0)
        run.ps_reads = 0
        return types.SimpleNamespace(run=run, DEVNULL=subprocess.DEVNULL, SubprocessError=subprocess.SubprocessError,
                                     TimeoutExpired=subprocess.TimeoutExpired)

    def test_a_ps_read_cut_with_a_listed_ancestor_that_holds_the_file_unlocked_leaves_the_tables_unreadable(self) -> None:
        other = self.slots / "slot-2.lock"
        other.touch()
        fake_subprocess = self._run_with_ps(lambda read: self.ANCESTOR if read == 1 else None, self.path)
        environment = {build_slot.DIR_ENV: str(self.slots), slot_ancestry.ENV: f"{other}:5"}
        with open(other, "rb") as engine, mock.patch.object(slot_ancestry, "sys", types.SimpleNamespace(platform="darwin")), \
                mock.patch.object(slot_ancestry, "subprocess", fake_subprocess), mock.patch.dict(os.environ, environment):
            os.environ.pop(slot_ancestry.HANDED_ENV, None)
            fcntl.flock(engine, fcntl.LOCK_EX)  # the whole-run engine above the cut holds slot-2; slot-0 is open, unlocked
            self.assertIsNone(slot_ancestry._macos_holding([self.path, other]))
            self.assertTrue(slot_ancestry.held_by_ancestor(self.slots))

    def test_a_walk_stopped_by_the_depth_cap_has_not_reached_the_top(self) -> None:
        fake_subprocess = self._run_with_ps(lambda read: self.ANCESTOR + read, None)
        with mock.patch.object(slot_ancestry, "sys", types.SimpleNamespace(platform="darwin")), \
                mock.patch.object(slot_ancestry, "subprocess", fake_subprocess):
            pids, complete = slot_ancestry._macos_ancestors()
        self.assertEqual(len(pids), slot_ancestry.MAX_DEPTH)
        self.assertFalse(complete)


class AncestorHolderTest(unittest.TestCase):
    """A holder that hands nothing down (the engine installed before 2493) is an ancestor's slot (#2511, ADR-delivery-042)."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)
        self.procs: list[subprocess.Popen] = []
        self.addCleanup(self.kill_all)
        self.env = {**os.environ, "HOME": str(self.tmp), "BUILD_SLOT_DIR": str(self.tmp / "slots"),
                    "PYTHONPATH": str(REPO_ROOT / "python")}
        self.env.pop(build_slot.ENV, None)
        self.env.pop(build_slot.HANDED_ENV, None)

    def kill_all(self) -> None:
        for process in self.procs:
            process.kill()
            process.wait()
            if process.stdout is not None:
                process.stdout.close()

    def wait_for(self, condition, message: str) -> None:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not condition():
            time.sleep(0.05)
        self.assertTrue(condition(), message)

    def test_a_take_under_an_ancestor_holder_that_hands_nothing_down_takes_none_and_one_marked_handed_or_unrelated_waits(self) -> None:
        unrelated = self.tmp / "ready-unrelated"
        self.procs.append(subprocess.Popen([sys.executable, str(HOLDER), "2", str(unrelated)], env=self.env))
        self.wait_for(unrelated.exists, "the unrelated holder never held a slot")
        probe = [sys.executable, "-c", PROBE_TAKE]

        def under_holder(name: str, env: dict[str, str]) -> str:
            ready = self.tmp / f"ready-{name}"
            holder = subprocess.Popen([sys.executable, str(HOLDER), "--hand-nothing", "2", str(ready), *probe],
                                      env=env, stdout=subprocess.PIPE, text=True)
            self.procs.append(holder)
            output, _ = holder.communicate(timeout=60)
            return output.strip()

        self.assertEqual(under_holder("plain", self.env), "none")
        self.assertEqual(under_holder("handed", {**self.env, build_slot.HANDED_ENV: "1"}), "no-slot")
        # Both slots held again, the second by a holder that has no child: no holder started this probe, so it waits.
        second = self.tmp / "ready-second"
        self.procs.append(subprocess.Popen([sys.executable, str(HOLDER), "2", str(second)], env=self.env))
        self.wait_for(second.exists, "the second holder never held a slot")
        alone = subprocess.run(probe, env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(alone.stdout.strip(), "no-slot")

    def test_a_take_under_a_holder_that_hands_down_only_the_slots_name_takes_none_even_when_the_process_tables_answer_nothing(self) -> None:
        unrelated = self.tmp / "ready-unrelated"
        self.procs.append(subprocess.Popen([sys.executable, str(HOLDER), "2", str(unrelated)], env=self.env))  # slot-0
        self.wait_for(unrelated.exists, "the unrelated holder never held a slot")
        probe = [sys.executable, "-c", PROBE_BLIND]

        def under_holder(env: dict[str, str]) -> str:
            holder = subprocess.Popen([sys.executable, str(HOLDER), "--hand-name-only", "2", str(self.tmp / "ready-name"), *probe],
                                      env=env, stdout=subprocess.PIPE, text=True)
            self.procs.append(holder)
            output, _ = holder.communicate(timeout=60)
            return output.strip()

        self.assertEqual(under_holder(self.env), "none")
        self.assertEqual(under_holder({**self.env, build_slot.HANDED_ENV: "1"}), "no-slot")
        # Both slots held, so a probe that no holder started waits unless its own environment names a locked regular slot file.
        second = self.tmp / "ready-second"
        self.procs.append(subprocess.Popen([sys.executable, str(HOLDER), "2", str(second)], env=self.env))  # slot-1
        self.wait_for(second.exists, "the second holder never held a slot")
        slots = self.tmp / "slots"
        (slots / "slot-2.lock").touch()  # a slot file of the directory that nobody holds
        (slots / "slot-3.lock").symlink_to(slots / "slot-1.lock")  # a link to a locked slot is no slot file

        def alone(name: str, **extra: str) -> str:
            env = {**self.env, build_slot.ENV: f"{slots}/{name}:5", **extra}
            return subprocess.run(probe, env=env, capture_output=True, text=True, timeout=60).stdout.strip()

        self.assertEqual(alone("slot-1.lock"), "none")
        self.assertEqual(alone("slot-1.lock", **{build_slot.HANDED_ENV: "1"}), "no-slot")
        self.assertEqual(alone("slot-2.lock"), "no-slot")
        self.assertEqual(alone("slot-3.lock"), "no-slot")
        self.assertEqual(alone("../elsewhere/slot-1.lock"), "no-slot")

    def test_an_ancestor_with_a_free_slot_file_open_is_no_holder_while_an_unrelated_run_holds_another_slot(self) -> None:
        ready = self.tmp / "ready-unrelated"
        self.procs.append(subprocess.Popen([sys.executable, str(HOLDER), "2", str(ready)], env=self.env))  # holds slot-0
        self.wait_for(ready.exists, "the unrelated holder never held a slot")
        (self.tmp / "slots/slot-1.lock").touch()  # the second slot's file, which no one has taken yet
        # The ancestor has slot-1.lock open and takes no lock on it (what a queue probe does): it holds nothing, though
        # slot-0 is locked by someone else, so the probe below is admitted to the free slot-1 and gets a slot of its own.
        ancestor = ("import subprocess, sys\n"
                    "handle = open(sys.argv[1] + '/slot-1.lock', 'rb')\n"
                    "sys.stdout.write(subprocess.run([sys.executable, '-c', sys.argv[2]], capture_output=True, text=True).stdout)\n")
        done = subprocess.run([sys.executable, "-c", ancestor, str(self.tmp / "slots"), PROBE_TAKE],
                              env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout.strip(), "slot")


class FloorAdmissionTest(unittest.TestCase):
    """The pool admits by one rule on eleven-m5's committed declaration, with its floor record pointed at a fixture:
    the first waiter starts when the floor shows `START_ROOM_GIB` free above the floor and no start came in the last
    `START_SPACING_SECONDS`, fewer than `POOL_SLOTS` files being locked."""

    GIB = 1 << 30
    FLOOR = 10  # GiB, the floor the fixture record states

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)
        patched = mock.patch.dict(os.environ, {build_slot.DIR_ENV: str(self.tmp / "slots")})
        patched.start()
        self.addCleanup(patched.stop)
        os.environ.pop(build_slot.ENV, None)
        self.record = self.tmp / "floor.json"
        committed = json.loads((REPO_ROOT / "home/common/agent-skills/host-declarations/eleven-m5.json").read_text(encoding="utf-8"))
        committed["verify_memory"]["floor_record"] = str(self.record)
        declaration = host_admission.validate_declaration(committed)
        patched = mock.patch.object(host_admission, "load_optional_declaration", lambda: declaration)
        patched.start()
        self.addCleanup(patched.stop)
        self.directory = build_slot.slot_dir()
        self.pool = build_slot.pool()
        self.assertIsNotNone(self.pool)  # the committed declaration states `memory_budget_gib`: eleven-m5 is a pool host
        self.assertEqual(build_slot.declared(), build_slot.POOL_SLOTS)

    def read_floor(self, free_gib: float, seconds_ago: float = 0) -> None:
        """A floor record showing `free_gib` free above the 10 GiB floor, read `seconds_ago` before now."""
        self.record.write_text(json.dumps({"floor_bytes": self.FLOOR * self.GIB,
                                           "available_bytes": round((self.FLOOR + free_gib) * self.GIB),
                                           "available_at": datetime.fromtimestamp(time.time() - seconds_ago, timezone.utc).isoformat()}), encoding="utf-8")

    def last_start(self, seconds_ago: float) -> None:
        """The `last-start` stamp as a start `seconds_ago` before now left it (a negative figure is a stamp ahead of now)."""
        (self.directory / build_slot.LAST_START).write_text(repr(time.time() - seconds_ago), encoding="utf-8")

    def waiter(self, key: str, arrived: int, live: bool = False, activation: bool = False) -> build_slot.Waiting:
        waiting = build_slot.join(self.directory, key, live, arrived, None, key, activation)
        self.addCleanup(build_slot.leave, waiting)
        return waiting

    def admit(self, waiting: build_slot.Waiting) -> tuple[Path, int] | None:
        taken = build_slot.try_admit(self.directory, build_slot.POOL_SLOTS, waiting, self.pool)
        if taken is not None:
            self.addCleanup(os.close, taken[1])
        return taken

    def starts(self, free_gib: float, seconds_ago: float = 11) -> bool:
        """Whether a lone waiter starts on a reading of `free_gib` above the floor, the last start `seconds_ago` ago; its slot is freed."""
        self.read_floor(free_gib)
        self.last_start(seconds_ago)
        waiting = build_slot.join(self.directory, "lone", False, None, None, "lone")
        try:
            taken = build_slot.try_admit(self.directory, build_slot.POOL_SLOTS, waiting, self.pool)
        finally:
            build_slot.leave(waiting)
        if taken is not None:
            os.close(taken[1])
        return taken is not None

    def test_on_the_hosts_declaration_the_first_waiter_starts_at_8_gib_above_the_floor_with_no_start_in_10_s_and_waits_otherwise(self) -> None:
        self.assertTrue(self.starts(9, seconds_ago=11))
        self.assertFalse(self.starts(7, seconds_ago=11))
        self.assertFalse(self.starts(9, seconds_ago=5))
        self.assertTrue(self.starts(9, seconds_ago=-30))  # a stamp ahead of now (a clock that stepped back) blocks no one

        self.read_floor(9)
        self.last_start(11)
        waiting = self.waiter("lone", 1)
        before = time.time()
        taken = self.admit(waiting)
        self.assertIsNotNone(taken)
        claim = json.loads(taken[0].read_text(encoding="utf-8"))  # the claim is a label: kind, admission time and arrival
        self.assertEqual(sorted(claim), ["admitted_at", "arrived", "key", "kind"])
        self.assertEqual(claim["kind"], "lone")
        self.assertEqual(claim["key"], "lone")
        self.assertGreaterEqual(claim["admitted_at"], before)
        self.assertGreaterEqual(float((self.directory / build_slot.LAST_START).read_text(encoding="utf-8")), before)  # the taker stamped the start

        later = self.waiter("later", 2)
        self.assertIsNone(self.admit(later))  # the start just stamped is within 10 s
        self.assertIn("last start was", later.blocked)
        self.last_start(11)
        self.read_floor(7)
        self.assertIsNone(self.admit(later))
        self.assertIn("7.0 GiB", later.blocked)  # the room free above the floor ...
        self.assertIn("8 GiB", later.blocked)  # ... against the 8 GiB a start needs

    def test_a_slot_taken_with_a_key_records_that_key_in_its_claim_and_one_taken_without_a_key_records_its_pid(self) -> None:
        for key, expected in (("run-a/build", "run-a/build"), (None, str(os.getpid()))):
            with self.subTest(key=key):
                self.read_floor(9)
                self.last_start(11)
                with build_slot.take(build_slot.POOL_SLOTS, on_wait=lambda: None, on_waited=lambda: None, key=key, kind="build") as slot:
                    self.assertIsNotNone(slot)
                    claim = json.loads(slot.path.read_text(encoding="utf-8"))
                self.assertEqual(claim["key"], expected)

    def test_the_slot_reader_lists_each_slot_by_index_free_or_held_with_its_holders_key_kind_and_admitted_time(self) -> None:
        before = time.time()
        taken = []
        for arrived, (key, kind) in enumerate((("run-a/build", "build"), ("filler", "filler"), ("run-b/verify", "verify")), start=1):
            self.read_floor(9)
            self.last_start(11)
            waiting = build_slot.join(self.directory, key, False, arrived, None, kind)
            self.addCleanup(build_slot.leave, waiting)
            taken.append(build_slot.try_admit(self.directory, build_slot.POOL_SLOTS, waiting, self.pool))
            self.assertIsNotNone(taken[-1])
            if kind != "filler":
                self.addCleanup(os.close, taken[-1][1])
        after = time.time()
        os.close(taken[1][1])  # the filler's descriptor closes: its file still holds its claim, but nobody locks it
        states = build_slot.slots(build_slot.POOL_SLOTS)
        self.assertEqual([state.index for state in states], list(range(build_slot.POOL_SLOTS)))
        self.assertEqual([(state.held, state.key, state.kind) for state in states[:3]],
                         [(True, "run-a/build", "build"), (False, None, None), (True, "run-b/verify", "verify")])
        self.assertIsNone(states[1].admitted_at)
        persisted = [json.loads(path.read_text(encoding="utf-8"))["admitted_at"] for path, _descriptor in (taken[0], taken[2])]
        self.assertNotEqual(persisted[0], persisted[1])  # each holder was admitted at a time of its own
        for state, stamp in ((states[0], persisted[0]), (states[2], persisted[1])):
            self.assertTrue(before <= state.admitted_at <= after)
            self.assertEqual(state.admitted_at, stamp)  # each slot shows its own holder's admission time
        self.assertEqual([state.held for state in states[3:]], [False] * (build_slot.POOL_SLOTS - 3))
        self.assertEqual(len(build_slot.slots(2)), 2)

    def test_a_start_waits_for_a_floor_reading_later_than_the_last_start(self) -> None:
        """One frozen reading must not admit a start every 10 s (a floor daemon whose read hangs): the reading's stamp must be later than the last start."""
        self.read_floor(9, seconds_ago=30)
        self.last_start(20)  # the last start came after the reading, and more than 10 s ago
        waiting = self.waiter("lone", 1)
        self.assertIsNone(self.admit(waiting))
        self.assertIn("floor reading", waiting.blocked)
        self.read_floor(9)  # the daemon's next sample is stamped after the last start
        self.assertIsNotNone(self.admit(waiting))

    def test_the_readings_of_12_dec_start_nothing_while_under_8_gib_is_free_above_the_floor_and_a_small_held_check_blocks_no_one(self) -> None:
        for name, held_gib, free_gib, expected in (
                ("a check at 1.7 GiB, early in its growth", 1.7, 22.3, True),
                ("the same check grown to 19.2 GiB", 19.2, 4.8, False),
                ("a suite run of 9.2 GiB", 9.2, 6.5, False),
                ("a held check of 0.3 GiB with 24 GiB free above the floor", 0.3, 24.0, True)):
            held = build_slot._take(self.directory, build_slot.POOL_SLOTS, build_slot.Claim(name, time.time() - 60, 0))
            with self.subTest(name):
                self.assertEqual(self.starts(free_gib), expected)
            os.close(held[1])

    def test_the_line_is_first_come_first_served_and_never_runs_more_than_12_holders(self) -> None:
        self.read_floor(30)
        self.last_start(11)
        first, second, third = (self.waiter(name, index) for index, name in enumerate(("first", "second", "third"), 1))
        self.assertIsNone(self.admit(third))  # room and spacing are there, but two arrived before it
        self.assertIsNone(self.admit(second))
        self.assertIsNotNone(self.admit(first))
        self.assertIsNone(self.admit(third))
        self.assertIsNone(self.admit(second))  # the first just started: 10 s apart
        self.last_start(11)
        self.assertIsNotNone(self.admit(second))
        self.last_start(11)
        self.assertIsNotNone(self.admit(third))  # three hold now, in the order they came

        held = [build_slot._take(self.directory, build_slot.POOL_SLOTS) for _ in range(build_slot.POOL_SLOTS - 3)]
        self.addCleanup(lambda: [os.close(descriptor) for _path, descriptor in held])
        self.assertEqual(len(held), 9)  # 12 files are locked: the pool is full whatever the room
        capped = self.waiter("capped", 4)
        self.last_start(11)
        self.assertIsNone(self.admit(capped))
        self.assertIn("12", capped.blocked)
        os.close(held.pop()[1])
        self.last_start(11)
        self.assertIsNotNone(self.admit(capped))

    def test_a_start_is_admitted_at_exactly_8_gib_and_10_s_and_refused_one_byte_or_one_millisecond_short(self) -> None:
        now = 1_800_000_000.0  # a whole second, so the record's stamp and the clock compare exactly
        stamp = datetime.fromtimestamp(now - 5, timezone.utc).isoformat()

        def starts(available_bytes: int, since: float) -> bool:
            self.record.write_text(json.dumps({"floor_bytes": self.FLOOR * self.GIB, "available_bytes": available_bytes,
                                               "available_at": stamp}), encoding="utf-8")
            (self.directory / build_slot.LAST_START).write_text(repr(now - since), encoding="utf-8")
            with mock.patch.object(build_slot.time, "time", return_value=now):
                waiting = build_slot.join(self.directory, "lone", False, None, None, "lone")
                try:
                    taken = build_slot.try_admit(self.directory, build_slot.POOL_SLOTS, waiting, self.pool)
                finally:
                    build_slot.leave(waiting)
            if taken is not None:
                os.close(taken[1])
            return taken is not None

        edge = (self.FLOOR + build_slot.START_ROOM_GIB) * self.GIB
        self.assertTrue(starts(edge, 10.0))
        self.assertFalse(starts(edge - 1, 10.0))
        self.assertFalse(starts(edge, 10.0 - 0.001))

    def test_a_mixed_line_serves_an_activation_then_a_live_run_then_the_ordinary_job_that_arrived_first(self) -> None:
        self.read_floor(30)
        ordinary = self.waiter("ordinary", 1)
        live = self.waiter("live", 2, live=True)
        activation = self.waiter("activation", 3, activation=True)
        self.last_start(11)
        self.assertIsNone(self.admit(ordinary))
        self.assertIsNone(self.admit(live))
        taken = self.admit(activation)
        self.assertIsNotNone(taken)
        self.addCleanup(os.close, activation.holding)
        for name, waiting in (("live", live), ("ordinary", ordinary)):
            self.last_start(11)
            if name == "live":
                self.assertIsNone(self.admit(ordinary))  # the live run was asked first: the earlier ordinary job still waits
            self.assertIsNotNone(self.admit(waiting), name)

    def test_a_slot_file_with_a_claim_nested_past_the_recursion_limit_stops_no_start(self) -> None:
        self.read_floor(30)
        self.last_start(11)
        held = build_slot._take(self.directory, build_slot.POOL_SLOTS)
        self.addCleanup(os.close, held[1])
        os.pwrite(held[1], b"[" * 4096, 0)
        self.assertEqual(build_slot.held_count(self.directory, build_slot.POOL_SLOTS), 1)
        self.assertIsNotNone(self.admit(self.waiter("next", 1)))

    def test_a_last_start_stamp_that_cannot_be_written_frees_the_slot_and_raises_rather_than_admit(self) -> None:
        self.read_floor(30)
        self.last_start(11)
        stamp = self.directory / build_slot.LAST_START
        stamp.unlink()
        stamp.symlink_to(self.tmp / "elsewhere")  # a link is never written through
        waiting = self.waiter("next", 1)
        with self.assertRaises(OSError):
            build_slot.try_admit(self.directory, build_slot.POOL_SLOTS, waiting, self.pool)
        self.assertEqual(build_slot.held_count(self.directory, build_slot.POOL_SLOTS), 0)
        self.assertEqual((self.directory / "slot-0.lock").read_bytes(), b"")
        self.assertFalse((self.tmp / "elsewhere").exists())

    def test_a_waiter_refused_before_the_start_rule_is_read_still_says_why(self) -> None:
        self.read_floor(30)
        self.last_start(11)
        waiting = self.waiter("next", 1)
        lock = build_slot.verify_queue.lock_queue(self.directory)
        self.assertIsNone(self.admit(waiting))
        os.close(lock)
        self.assertTrue(waiting.blocked)
        announced = build_slot.announce(self.directory, 0, False)  # an arrival ahead of it that has no ticket yet
        self.addCleanup(build_slot.withdraw, announced)
        waiting.blocked = ""
        self.assertIsNone(self.admit(waiting))
        self.assertTrue(waiting.blocked)
        activation = self.waiter("activation", 2, activation=True)
        marker = build_slot._hold_activation(self.directory)  # another activation holds the line
        self.addCleanup(os.close, marker)
        self.assertIsNone(self.admit(activation))
        self.assertTrue(activation.blocked)


class EnginePackageTest(unittest.TestCase):
    def test_the_engine_package_leaves_out_the_build_slot_and_its_import_chain(self) -> None:
        delivery = REPO_ROOT / "python/agent_tools/delivery"
        names = {p.name for p in size_caps.engine_modules(delivery)}
        self.assertEqual(names & {"build_slot.py", "verify_queue.py", "verify_history.py", "verify_slot.py"}, set())
        self.assertEqual(Path(build_slot.__file__).resolve().parent, REPO_ROOT / "python/agent_tools/hosts")


if __name__ == "__main__":
    unittest.main()
