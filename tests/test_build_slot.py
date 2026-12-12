"""The host build slots (#2447): `build_slot.hold` bounds the builds of every account on one host."""

from __future__ import annotations

import contextlib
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
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import host_admission, size_caps, verify_history
from agent_tools.delivery.engine_ledger import RunState
from agent_tools.hosts import build_budget, build_slot, slot_ancestry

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
        before = set(threading.enumerate())
        self.addCleanup(self.assert_no_thread_left, before)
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

    def assert_no_thread_left(self, before: set[threading.Thread]) -> None:
        """Runs after every other cleanup, before the folder goes: a thread the test started must have ended."""
        left = [thread for thread in set(threading.enumerate()) - before if thread.is_alive()]
        for thread in left:
            thread.join(2)
        left = [thread.name for thread in left if thread.is_alive()]
        if left:
            self.fail(f"threads started by this test are still alive: {left}")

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

    def test_a_small_waiter_passes_a_held_heavy_charge_while_a_second_heavy_waiter_keeps_its_reservation(self) -> None:
        gib = 1 << 30
        heavy, small = (verify_history.job_kind("o/r", ["just", name]) for name in ("heavy", "test"))
        history = self.tmp / "verify"
        history.mkdir()
        now = datetime.now(timezone.utc)
        for step in range(6):
            for name, peak in (("heavy", 20.4), ("test", 0.1)):
                line = verify_history.entry("o/r", ["just", name], now - timedelta(hours=step + 1), 0.0, 60.0, 0, None,
                                            tree_peak_bytes=round(peak * gib))
                verify_history.append(history / verify_history.HISTORY_FILE, {**line, "tree_peak_at": line["started"]})
        floor = self.tmp / "floor.json"

        def read_floor() -> None:  # a fresh reading: 60 GiB available over a 10 GiB floor, room for the passing job beside the reserved 20.4
            floor.write_text(json.dumps({"available_bytes": 60 * gib, "floor_bytes": 10 * gib,
                                         "available_at": datetime.now(timezone.utc).isoformat()}))

        read_floor()
        declaration = host_admission.validate_declaration({
            "schema_version": 1, "routes": {"engine": {"support": "supported", "agent_slots": 3}}, "memory_budget_gib": 30,
            "verify_memory": {"floor_record": str(floor), "default_run_gib": 2, "repository_run_gib": {}}})
        patched = mock.patch.multiple(host_admission, load_optional_declaration=lambda: declaration)
        patched.start()
        self.addCleanup(patched.stop)
        patched_dir = mock.patch.dict(os.environ, {"VERIFY_SLOT_DIR": str(history)})
        patched_dir.start()
        self.addCleanup(patched_dir.stop)
        count = build_slot.declared()
        self.assertEqual(count, 12)  # a budget host's pool, whatever `build_slots` says

        events = {name: threading.Event() for name in ("second waits", "small got", "second got", "nested raised")}
        release = {name: threading.Event() for name in ("first", "small", "second")}
        seen: dict[str, object] = {}
        waits: list[str] = []

        def claim(slot: build_slot.Slot) -> dict:
            record = json.loads(slot.path.read_text(encoding="utf-8"))
            return {**record, "charge": max([record["charge"], *record.get("raises", {}).values()])}  # the effective charge: a raise is its own entry

        def second() -> None:
            with build_slot.take(count, kind=heavy, on_wait=events["second waits"].set, on_waited=lambda: None) as slot:
                seen["second"] = claim(slot)
                events["second got"].set()
                release["second"].wait(30)

        def small_one() -> None:
            with build_slot.hold(count, kind=small, on_wait=lambda: waits.append("wait"), on_waited=lambda: None) as slot:
                seen["small"] = claim(slot)
                events["small got"].set()
                with build_slot.hold(count, kind=heavy, on_wait=lambda: waits.append("wait"), on_waited=lambda: None):
                    seen["raised"] = claim(slot)  # the nested heavy start took no slot and did not wait
                seen["restored"] = claim(slot)
                events["nested raised"].set()
                release["small"].wait(30)

        threads: list[threading.Thread] = []

        def finish() -> None:
            for event in release.values():
                event.set()
            for thread in threads:
                thread.join(30)

        self.addCleanup(finish)
        with build_slot.take(count, kind=heavy, on_wait=lambda: None, on_waited=lambda: None) as first:
            seen["first"] = claim(first)
            threads += [threading.Thread(target=second), threading.Thread(target=small_one)]
            threads[0].start()
            self.assertTrue(events["second waits"].wait(30))  # a second heavy charge does not fit beside the first
            threads[1].start()
            self.assertTrue(events["small got"].wait(30))  # the small waiter passes the heavy one, which keeps its place
            self.assertTrue(events["nested raised"].wait(30))
            time.sleep(0.6)
            self.assertFalse(events["second got"].is_set())
        read_floor()
        self.assertTrue(events["second got"].wait(30))  # the first holder closed: the heavy waiter is admitted
        for event in release.values():
            event.set()
        for thread in threads:
            thread.join(30)

        self.assertEqual(waits, [])
        self.assertEqual({name: seen[name]["kind"] for name in ("first", "second", "small", "raised", "restored")},
                         {"first": heavy, "second": heavy, "small": small, "raised": small, "restored": small})
        self.assertAlmostEqual(seen["first"]["charge"] / gib, 20.4, places=6)
        self.assertAlmostEqual(seen["small"]["charge"] / gib, 0.5, places=6)
        self.assertAlmostEqual(seen["raised"]["charge"] / gib, 20.4, places=6)  # raised in place for the nested start
        self.assertEqual(seen["restored"], seen["small"])  # and put back
        self.assertEqual(sorted(path.name for path in self.slots.glob("ticket-*.lock")), [])

    def test_a_waiter_for_the_memory_budget_says_what_the_budget_holds_and_then_how_long_it_has_waited(self) -> None:
        gib = 1 << 30
        history = self.tmp / "verify"
        history.mkdir()
        (history / verify_history.HISTORY_FILE).write_text("", encoding="utf-8")
        floor = self.tmp / "floor.json"
        floor.write_text(json.dumps({"available_bytes": 43 * gib, "floor_bytes": 10 * gib,
                                     "available_at": datetime.now(timezone.utc).isoformat()}))
        declaration = host_admission.validate_declaration({
            "schema_version": 1, "routes": {"engine": {"support": "supported", "agent_slots": 3}}, "memory_budget_gib": 30,
            "verify_memory": {"floor_record": str(floor), "default_run_gib": 2, "repository_run_gib": {}}})
        for patched in (mock.patch.multiple(host_admission, load_optional_declaration=lambda: declaration),
                        mock.patch.dict(os.environ, {"VERIFY_SLOT_DIR": str(history)}),
                        mock.patch.object(build_slot, "BUDGET_REPORT_SECONDS", 0.3)):
            patched.start()
            self.addCleanup(patched.stop)
        directory = build_slot.slot_dir()
        held = [build_slot._take(directory, 12, build_slot.Claim("held", charge * gib, time.time())) for charge in (20, 5)]
        self.addCleanup(lambda: [os.close(descriptor) for _path, descriptor in held])
        said: list[str] = []
        waits: list[str] = []

        with self.assertRaises(build_slot.NoBuildSlot):  # an unmeasured kind is charged 8 GiB, which 25 held leave no room for
            with build_slot.take(12, kind="unmeasured", on_wait=lambda: waits.append("wait"), on_waited=lambda: None,
                                 wait_limit=1.0, say=said.append):
                self.fail("a start that does not fit the budget took a slot")

        self.assertEqual(waits, ["wait"])
        self.assertEqual(said[0], "waiting for the memory budget of this host: 25.0 GiB of 30.0 held by 2 jobs, and this job needs 8.0 GiB"
                                  "; the budget has no room beside the jobs that hold it")
        repeats = [float(line.removeprefix("still waiting for the memory budget of this host: waited ").removesuffix("s"))
                   for line in said[1:]]
        self.assertGreaterEqual(len(repeats), 2)  # a line each interval of 0.3 s over the one second it waited
        self.assertEqual(repeats, sorted(repeats))
        self.assertTrue(all(0.3 <= waited <= 1.0 + 0.3 for waited in repeats), repeats)
        self.assertFalse([line for line in said if "slots" in line])

    def budget_host(self, available_gib: float = 43.0, ci_peak_gib: float | None = None, seconds_ago: float = 0.0) -> None:
        """A 30 GiB budget host with a floor reading of `available_gib` over a 10 GiB floor, read `seconds_ago` seconds ago, and an
        empty history, or one that holds a single CI run of `ci_peak_gib`; an unmeasured kind is charged 8 GiB."""
        gib = 1 << 30
        history = self.tmp / "verify"
        history.mkdir()
        (history / verify_history.HISTORY_FILE).write_text("", encoding="utf-8")
        if ci_peak_gib is not None:
            line = verify_history.entry("o/r", ["just", "test"], datetime.now(timezone.utc) - timedelta(hours=1), 0.0, 60.0, 0,
                                        None, tree_peak_bytes=round(ci_peak_gib * gib), account="_github-runner-1")
            verify_history.append(history / verify_history.HISTORY_FILE, {**line, "tree_peak_at": line["started"]})
        floor = self.tmp / "floor.json"
        self.read_floor(available_gib, seconds_ago)
        declaration = host_admission.validate_declaration({
            "schema_version": 1, "routes": {"engine": {"support": "supported", "agent_slots": 3}}, "memory_budget_gib": 30,
            "verify_memory": {"floor_record": str(floor), "default_run_gib": 2, "repository_run_gib": {}}})
        for patched in (mock.patch.multiple(host_admission, load_optional_declaration=lambda: declaration),
                        mock.patch.dict(os.environ, {"VERIFY_SLOT_DIR": str(history)})):
            patched.start()
            self.addCleanup(patched.stop)

    def read_floor(self, available_gib: float, seconds_ago: float = 0.0) -> None:
        """The floor record as the watcher writes it: `available_gib` over a 10 GiB floor, read `seconds_ago` seconds ago."""
        gib = 1 << 30
        (self.tmp / "floor.json").write_text(json.dumps({
            "available_bytes": round(available_gib * gib), "floor_bytes": 10 * gib,
            "available_at": (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).isoformat()}))

    def wait_in_vain(self, said: list[str], wait_limit: float = 0.5, **options) -> None:
        with self.assertRaises(build_slot.NoBuildSlot):
            with build_slot.take(12, kind="unmeasured", on_wait=lambda: None, on_waited=lambda: None, wait_limit=wait_limit,
                                 say=said.append, **options):
                self.fail("a start that does not fit took a slot")

    ALONE = ("THIS JOB RUNS ALONE: its charge is more than the 3.0 GiB that can be free above the floor with the holders it waits "
             "on, so it starts above the floor margin once nothing else is held; other jobs pass it for 10 minutes of its wait at "
             "most, then the line drains for it")

    def test_a_charge_that_free_memory_can_never_cover_says_loudly_that_it_runs_alone_when_nothing_else_is_held(self) -> None:
        self.budget_host(available_gib=12.0)  # 2 GiB above the floor: the unmeasured 8 GiB can never fit, and one GiB is held
        held = build_slot._take(build_slot.slot_dir(), 12, build_slot.Claim("held", 1 << 30, time.time()))
        self.addCleanup(os.close, held[1])
        said: list[str] = []
        self.wait_in_vain(said)
        self.assertEqual(said[0], "waiting for the memory budget of this host: 1.0 GiB of 30.0 held by 1 job, and this job needs 8.0 GiB; "
                                  + self.ALONE)

    def test_a_job_whose_charge_can_never_fit_runs_alone_and_says_so(self) -> None:
        self.budget_host(available_gib=12.0)
        with build_slot.take(12, kind="earlier", on_wait=lambda: None, on_waited=lambda: None):
            pass  # a holder came and went; the reading below is taken after it ended, so the pool is empty on a current reading
        self.read_floor(12.0)  # nothing held, 2 GiB above the floor: the unmeasured 8 GiB runs alone
        said: list[str] = []
        waits: list[str] = []
        with build_slot.take(12, kind="heavy", on_wait=lambda: waits.append("wait"), on_waited=lambda: None, say=said.append):
            self.assertEqual(waits, [])
            self.assertEqual([claim.alone for claim in build_slot.held_claims(build_slot.slot_dir(), 12)], [True])
            self.assertEqual(said, ["THE JOB heavy RUNS ALONE ABOVE THE FLOOR MARGIN: its charge 8.0 GiB is more than the 2.0 GiB free "
                                    "above the floor now; nothing else is admitted while it runs, and the floor watcher may still stop it"])
        self.assertEqual(build_slot.held_claims(build_slot.slot_dir(), 12), [])  # it ended: the file holds no claim

    def test_a_reading_older_than_the_last_holder_does_not_make_an_ordinary_session_run_alone(self) -> None:
        self.budget_host(available_gib=12.0, seconds_ago=30.0)  # a busy host as it was 30 s ago: 2 GiB above the floor
        with build_slot.take(12, kind="earlier", on_wait=lambda: None, on_waited=lambda: None):
            pass  # the last holder ended after that reading, and freed memory it does not show
        said: list[str] = []
        self.wait_in_vain(said)  # the 8 GiB session is no never-fit on that reading: it waits as an ordinary head
        self.assertTrue(said[0].endswith("only 2.0 GiB is free above the floor"), said[0])
        self.assertEqual(build_slot.held_claims(build_slot.slot_dir(), 12), [])
        self.read_floor(43.0)  # memory recovered, and read after the holder ended: it starts beside nothing, not alone
        with build_slot.take(12, kind="unmeasured", on_wait=lambda: None, on_waited=lambda: None, wait_limit=1.0):
            self.assertEqual([claim.alone for claim in build_slot.held_claims(build_slot.slot_dir(), 12)], [False])

        # a clock that stepped back leaves the file the last holder ended in stamped in the future: no reading settles after it,
        # until the first admission pass re-stamps it at now
        for path in build_slot.slot_dir().glob("slot-*.lock"):
            os.utime(path, (time.time() + 3600, time.time() + 3600))
        self.read_floor(12.0)
        said = []
        self.wait_in_vain(said)  # this reading is older than the re-stamp the pass makes: an ordinary head
        self.assertTrue(said[0].endswith("only 2.0 GiB is free above the floor"), said[0])
        time.sleep(0.05)
        self.read_floor(12.0)  # a reading taken after the re-stamp settles: the 8 GiB never fits and runs alone
        with build_slot.take(12, kind="unmeasured", on_wait=lambda: None, on_waited=lambda: None, wait_limit=1.0):
            self.assertEqual([claim.alone for claim in build_slot.held_claims(build_slot.slot_dir(), 12)], [True])

    def test_a_reading_taken_while_a_holder_runs_is_older_than_the_end_of_that_holder(self) -> None:
        self.budget_host(available_gib=43.0)
        with build_slot.take(12, kind="earlier", on_wait=lambda: None, on_waited=lambda: None):
            time.sleep(0.05)  # the holder took its slot before the reading
            self.read_floor(12.0)  # a busy host as the holder runs: 2 GiB above the floor
            time.sleep(0.05)
        # the holder ended after the reading; only the stamp it leaves as it ends dates that, its claim being older than the reading
        said: list[str] = []
        self.wait_in_vain(said)  # the 8 GiB session is no never-fit on that reading: it waits as an ordinary head, not alone
        self.assertTrue(said[0].endswith("only 2.0 GiB is free above the floor"), said[0])
        self.assertEqual(build_slot.held_claims(build_slot.slot_dir(), 12), [])

        # a holder killed with SIGKILL ends with no end: the kernel only releases its lock, leaving the claim in an unlocked file
        # stamped at the holder's start; that file is dated by the first admission pass that finds it, at now
        directory = build_slot.slot_dir()
        path, descriptor = build_slot._take(directory, 12, build_slot.Claim("killed", 8 << 30, time.time()))
        time.sleep(0.05)
        self.read_floor(12.0)  # taken while the holder runs
        time.sleep(0.05)
        os.close(descriptor)
        self.assertNotEqual(path.read_bytes(), b"")
        said = []
        self.wait_in_vain(said)  # the reading is older than the holder's end: an ordinary head, nothing says alone
        self.assertTrue(said[0].endswith("only 2.0 GiB is free above the floor"), said[0])
        self.assertNotIn("RUNS ALONE", said[0])
        self.assertEqual(path.read_bytes(), b"")  # the claim is emptied
        self.assertEqual(build_slot.held_claims(directory, 12), [])

    def test_a_holder_charged_8_gib_whose_sampler_published_2_gib_makes_a_20_gib_build_never_fit_and_small_jobs_pass_it(self) -> None:
        gib = 1 << 30
        history = self.tmp / "verify"
        history.mkdir()
        now = datetime.now(timezone.utc)
        for step in range(6):
            for name, peak in (("build", 20.4), ("test", 0.1)):
                line = verify_history.entry("o/r", ["just", name], now - timedelta(hours=step + 1), 0.0, 60.0, 0, None,
                                            tree_peak_bytes=round(peak * gib))
                verify_history.append(history / verify_history.HISTORY_FILE, {**line, "tree_peak_at": line["started"]})
        floor = self.tmp / "floor.json"
        floor.write_text(json.dumps({"available_bytes": 24 * gib, "floor_bytes": 10 * gib,  # 14 GiB above the floor
                                     "available_at": datetime.now(timezone.utc).isoformat()}))
        declaration = host_admission.validate_declaration({
            "schema_version": 1, "routes": {"engine": {"support": "supported", "agent_slots": 3}}, "memory_budget_gib": 30,
            "verify_memory": {"floor_record": str(floor), "default_run_gib": 2, "repository_run_gib": {}}})
        for patched in (mock.patch.multiple(host_admission, load_optional_declaration=lambda: declaration),
                        mock.patch.dict(os.environ, {"VERIFY_SLOT_DIR": str(history)})):
            patched.start()
            self.addCleanup(patched.stop)
        directory = build_slot.slot_dir()
        path, descriptor = build_slot._take(directory, 12, build_slot.Claim("held", 8 * gib, time.time() - 1000))  # an 8 GiB claim, admitted before the reading
        self.addCleanup(os.close, descriptor)
        build, small = (verify_history.job_kind("o/r", ["just", name]) for name in ("build", "test"))
        head_charge = round(20.4 * gib)

        def publish(age: float) -> None:  # the sampler of the holder wrote 2 GiB `age` seconds ago
            real = time.time()
            with mock.patch.object(build_slot.time, "time", lambda: real - age):
                build_slot.publish_use(build_slot.Slot(path, descriptor, False), 2 * gib)
            self.assertAlmostEqual(json.loads(path.read_text(encoding="utf-8"))["used_at"], real - age, places=3)

        def head_says() -> str:
            said: list[str] = []
            with self.assertRaises(build_slot.NoBuildSlot):
                with build_slot.take(12, kind=build, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0.5, say=said.append):
                    self.fail("a build that does not fit took a slot")
            return said[0]

        def small_job() -> tuple[list[str], list[str]]:
            """What a 0.5 GiB job behind the 20.4 GiB head says as it waits, and the waits it reported; it takes its slot when it can."""
            head = build_slot.join(directory, "head", False, None, head_charge, build)
            self.addCleanup(build_slot.leave, head)
            said, waits = [], []
            try:
                with build_slot.take(12, kind=small, on_wait=lambda: waits.append("wait"), on_waited=lambda: None, wait_limit=0.5,
                                     say=said.append):
                    said.append("started")
            except build_slot.NoBuildSlot:
                pass
            build_slot.leave(head)
            return said, waits

        publish(61.0)  # a reading older than the 60 s a use counts: the holder counts at its 8 GiB charge
        self.assertTrue(head_says().endswith("only 14.0 GiB is free above the floor"))  # an ordinary head: 14 + 8 holds the 20.4
        said, waits = small_job()
        self.assertEqual(waits, ["wait"])
        self.assertTrue(said[0].endswith("the first waiter's 20.4 GiB is reserved ahead of this job"), said[0])
        self.assertNotIn("started", said)

        publish(0.0)  # a fresh reading: 14 GiB free and 2 GiB freed by the holder is 16 GiB, under the 20.4 the head is charged
        self.assertIn("THIS JOB RUNS ALONE: its charge is more than the 16.0 GiB that can be free above the floor", head_says())
        said, waits = small_job()
        self.assertEqual((waits, said), ([], ["started"]))  # the small job starts past the head, which no ending can make room for

    def test_a_use_stamped_ahead_of_now_counts_at_the_charge_and_a_fresh_one_at_the_use(self) -> None:
        gib, now = 1 << 30, time.time()
        for used_at, freed in ((now - 1, 2 * gib), (now - 61, 8 * gib), (now + 30, 8 * gib)):  # fresh, older than 60 s, ahead of now
            claim = build_slot.Claim("held", 8 * gib, now - 100, None, False, 2 * gib, used_at)
            self.assertEqual(claim.freeing(now), freed, used_at - now)

    def test_an_alone_claim_whose_job_fits_on_a_fresh_reading_releases_the_pool_to_others(self) -> None:
        self.budget_host(available_gib=25.0)  # 15 GiB above the floor, under the 20 GiB the alone job is charged
        alone = build_slot._take(build_slot.slot_dir(), 12, build_slot.Claim("held", 20 << 30, time.time() - 1000, None, True))
        self.addCleanup(os.close, alone[1])
        self.wait_in_vain([])  # its 20 GiB does not fit the free memory yet: it keeps the pool
        self.read_floor(43.0)  # memory recovered: 33 GiB above the floor, read after the job started
        with build_slot.take(12, kind="small", on_wait=lambda: None, on_waited=lambda: None, wait_limit=1.0):
            pass  # an ordinary 8 GiB job starts beside it, under the ordinary rule

    def test_nothing_else_is_admitted_while_a_claim_says_a_job_runs_alone(self) -> None:
        self.budget_host(available_gib=25.0)  # 15 GiB above the floor: an unmeasured 8 GiB job fits the budget and the floor beside 20 held
        directory = build_slot.slot_dir()
        ordinary = build_slot._take(directory, 12, build_slot.Claim("held", 20 << 30, time.time() - 1000))
        with build_slot.take(12, kind="small", on_wait=lambda: None, on_waited=lambda: None, wait_limit=1.0):
            pass  # beside an ordinary holder it starts
        os.close(ordinary[1])
        alone = build_slot._take(directory, 12, build_slot.Claim("held", 20 << 30, time.time() - 1000, None, True))
        self.addCleanup(os.close, alone[1])
        said: list[str] = []
        self.wait_in_vain(said)
        self.assertEqual(said[0], "waiting for the memory budget of this host: 20.0 GiB of 30.0 held by 1 job, and this job needs 8.0 GiB; "
                                  "a job that runs alone above the floor margin holds the budget, and nothing starts beside it")

    def alone_head(self, waited_seconds: float) -> None:
        """A 25 GiB first waiter that can never fit (12 GiB above the floor), which has waited `waited_seconds` by the clock
        `arrival_stamp` reads, and a held 1 GiB."""
        self.budget_host(available_gib=22.0)
        directory = build_slot.slot_dir()
        held = build_slot._take(directory, 12, build_slot.Claim("held", 1 << 30, time.time()))
        head = build_slot.join(directory, "head", False, 1, 25 << 30, "heavy")
        self.addCleanup(os.close, held[1])
        self.addCleanup(build_slot.leave, head)
        stamp = mock.patch.object(build_slot, "arrival_stamp", lambda: 1 + round(waited_seconds * 1e9))
        stamp.start()
        self.addCleanup(stamp.stop)

    def test_a_job_passes_a_first_waiter_that_runs_alone_until_the_bound_is_reached(self) -> None:
        self.alone_head(build_budget.ALONE_PASS_SECONDS - 1)
        waits: list[str] = []
        with build_slot.take(12, kind="small", on_wait=lambda: waits.append("wait"), on_waited=lambda: None, wait_limit=1.0):
            self.assertEqual(waits, [])  # 8 GiB fits beside the held 1 GiB and the floor, so it passes the head

    def test_a_never_fit_job_behind_another_waiter_is_not_told_it_runs_alone(self) -> None:
        self.budget_host(available_gib=12.0)  # 2 GiB above the floor, 3 with the held 1 GiB: a 25 GiB and an unmeasured 8 GiB both never fit
        directory = build_slot.slot_dir()
        held = build_slot._take(directory, 12, build_slot.Claim("held", 1 << 30, time.time()))
        self.addCleanup(os.close, held[1])
        first = build_slot.join(directory, "first", False, 1, 25 << 30, "heavy")
        self.addCleanup(build_slot.leave, first)
        stamp = mock.patch.object(build_slot, "arrival_stamp", lambda: 1 + 10**9)  # the first has waited 1 s: far under the pass bound
        stamp.start()
        self.addCleanup(stamp.stop)
        self.assertIsNone(build_slot.try_admit(directory, 12, first, build_slot.budget_admission()))
        self.assertIn("THIS JOB RUNS ALONE", first.blocked)  # the first waiter is told
        said: list[str] = []
        self.wait_in_vain(said)  # behind it, the 8 GiB job never fits either
        self.assertNotIn("RUNS ALONE", said[0])
        self.assertTrue(said[0].endswith("only 1.0 GiB is free above the floor"), said[0])  # the ordinary blocker words

    def test_the_line_drains_for_a_first_waiter_that_runs_alone_once_the_bound_is_reached(self) -> None:
        self.alone_head(build_budget.ALONE_PASS_SECONDS)
        said: list[str] = []
        self.wait_in_vain(said)
        self.assertEqual(said[0], "waiting for the memory budget of this host: 1.0 GiB of 30.0 held by 1 job, and this job needs 8.0 GiB; "
                                  "the first waiter's 25.0 GiB runs alone above the floor margin, so the line drains for it and "
                                  "nothing starts before it")

    def test_the_waiting_words_show_the_effective_budget_and_what_cut_it(self) -> None:
        self.budget_host(ci_peak_gib=6.0)  # CI held 6 GiB at once: the effective budget is 24
        held = build_slot._take(build_slot.slot_dir(), 12, build_slot.Claim("held", 20 << 30, time.time()))
        self.addCleanup(os.close, held[1])
        said: list[str] = []
        self.wait_in_vain(said)
        cut = " (declared 30 GiB, less the 6.0 GiB that CI jobs held at once in the last 7 days)"
        self.assertEqual(said[0], "waiting for the memory budget of this host: 20.0 GiB of 24.0 held by 1 job, and this job needs "
                                  f"8.0 GiB{cut}; the budget has no room beside the jobs that hold it")

    def test_the_waiting_words_name_the_floor_when_it_is_what_blocks(self) -> None:
        self.budget_host(available_gib=19.0)  # 9 GiB above the floor, 4 of them admitted since the reading
        held = build_slot._take(build_slot.slot_dir(), 12, build_slot.Claim("held", 4 << 30, time.time()))
        self.addCleanup(os.close, held[1])
        said: list[str] = []
        self.wait_in_vain(said)
        self.assertEqual(said[0], "waiting for the memory budget of this host: 4.0 GiB of 30.0 held by 1 job, and this job needs "
                                  "8.0 GiB; only 5.0 GiB is free above the floor")

    def test_the_waiting_words_name_the_first_waiters_reservation_when_it_is_what_blocks(self) -> None:
        self.budget_host()
        directory = build_slot.slot_dir()
        held = build_slot._take(directory, 12, build_slot.Claim("held", 20 << 30, time.time()))
        self.addCleanup(os.close, held[1])
        first = build_slot.join(directory, "first", False, 1, 25 << 30, "heavy")  # does not fit beside the 20 held
        self.addCleanup(build_slot.leave, first)
        said: list[str] = []
        self.wait_in_vain(said)
        self.assertEqual(said[0], "waiting for the memory budget of this host: 20.0 GiB of 30.0 held by 1 job, and this job needs "
                                  "8.0 GiB; the first waiter's 25.0 GiB is reserved ahead of this job")

    def test_an_engine_heavy_step_says_what_the_budget_holds_while_it_waits(self) -> None:
        gib = 1 << 30
        self.budget_host()
        held = build_slot._take(build_slot.slot_dir(), 12, build_slot.Claim("held", 25 * gib, time.time()))
        self.addCleanup(os.close, held[1])
        buffer = io.StringIO()
        with contextlib.redirect_stderr(buffer), self.assertRaises(RuntimeError):
            with build_slot.heavy(True, key="step", stop=lambda: True, ending=lambda: False, stopped=lambda: RuntimeError("stopped"),
                                  record=lambda *_args, **_fields: None, kind="unmeasured"):
                self.fail("a start that does not fit took a slot")
        self.assertEqual(buffer.getvalue(), "build-slot: waiting for the memory budget of this host: 25.0 GiB of 30.0 held by 1 job, "
                                            "and this job needs 8.0 GiB; the budget has no room beside the jobs that hold it\n")

    def test_a_declaration_that_cannot_be_read_as_a_start_begins_admits_four_at_a_time_never_the_pool(self) -> None:
        directory = build_slot.slot_dir()
        taken = [build_slot._take(directory, 12, build_slot.Claim("held", 1 << 28, time.time())) for _ in range(4)]
        self.addCleanup(lambda: [os.close(descriptor) for _path, descriptor in taken])
        error = host_admission.DeclarationError("declaration_invalid", "unreadable now")
        patched = mock.patch.multiple(host_admission, load_optional_declaration=mock.Mock(side_effect=error))
        patched.start()
        self.addCleanup(patched.stop)
        said: list[str] = []
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), mock.patch.object(build_budget, "_fallback_said", False):
            self.wait_in_vain(said)
        self.assertEqual(sorted(path.name for path in directory.glob("slot-*.lock")), [f"slot-{index}.lock" for index in range(4)])
        self.assertIn("build-budget: the host declaration is unreadable", stderr.getvalue())
        self.assertIn("admitting four at a time", stderr.getvalue())
        self.assertTrue(said[0].endswith("4 jobs at a time while the host declaration cannot be read"), said[0])  # names the input that failed
        self.assertNotIn("history", said[0])
        self.assertNotIn("floor record", said[0])

    def test_a_lock_file_with_no_claim_counts_8_gib_a_killed_holder_counts_nothing_and_a_leaked_alone_claim_keeps_its_charge(self) -> None:
        gib = 1 << 30
        directory = build_slot.slot_dir()
        admission = self.budget_admission(30)
        older = build_slot._take(directory, 12)  # an older generation's holder: it locks its file and writes no claim
        self.assertEqual([claim.charge for claim in build_slot.held_claims(directory, 12)], [8 * gib])
        too_big, fits = (build_slot.join(directory, name, False, index, charge * gib, "k")
                         for index, (name, charge) in enumerate((("big", 23), ("fits", 22))))
        for waiting in (too_big, fits):
            self.addCleanup(build_slot.leave, waiting)
        self.assertIsNone(build_slot.try_admit(directory, 12, too_big, admission))  # 8 + 23 > 30
        build_slot.leave(too_big)  # it was first in line, and reserves its charge against the jobs behind it
        taken = build_slot.try_admit(directory, 12, fits, admission)  # 8 + 22 = 30
        self.assertIsNotNone(taken)
        os.close(taken[1])

        # a holder of a budget host that is killed with SIGKILL frees its charge: the lock goes with the process
        os.close(older[1])
        process, _child = self.claim_holder("killed", 25 * gib)
        self.assertEqual([claim.charge for claim in build_slot.held_claims(directory, 12)], [25 * gib])
        process.kill()
        process.wait()
        self.assertEqual(build_slot.held_claims(directory, 12), [])
        big = build_slot.join(directory, "after-kill", False, 9, 25 * gib, "k")
        self.addCleanup(build_slot.leave, big)
        after = build_slot.try_admit(directory, 12, big, admission)
        self.assertIsNotNone(after)
        os.close(after[1])
        build_slot.leave(big)

        # an alone claim whose holder is killed while a child keeps the descriptor: the file stays locked, the claim keeps its
        # charge (the child may still use memory) and drops its alone flag
        leaked, child = self.claim_holder("leaked", 25 * gib, alone=True, child=True)
        path = directory / "slot-0.lock"
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["holder"], leaked.pid)
        killed = time.time()
        leaked.kill()
        leaked.wait()  # reaped: its pid is gone, the child lives
        os.kill(child, 0)
        self.assertEqual([(claim.charge, claim.alone) for claim in build_slot.held_claims(directory, 12)], [(25 * gib, False)])
        big = build_slot.join(directory, "big-after-leak", False, 10, 25 * gib, "k")
        self.addCleanup(build_slot.leave, big)
        self.assertIsNone(build_slot.try_admit(directory, 12, big, admission))  # 25 kept + 25 > 30
        build_slot.leave(big)
        waiter = build_slot.join(directory, "after-leak", False, 11, 4 * gib, "k")
        self.addCleanup(build_slot.leave, waiter)
        admitted = build_slot.try_admit(directory, 12, waiter, admission)
        self.assertIsNotNone(admitted)  # the pool is not held alone
        os.close(admitted[1])
        self.assertNotEqual(admitted[0], path)  # the child still locks the leaked file
        claim = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((claim["orphaned"], claim["alone"]), (True, True))
        self.assertGreaterEqual(path.stat().st_mtime, killed)

    def claim_holder(self, name: str, charge: int, alone: bool = False, child: bool = False) -> tuple[subprocess.Popen, int]:
        """A `python -c` process that takes a slot with a claim of `charge` and waits; with `child` it also starts a `sleep` that
        inherits the descriptor and writes its pid. Returns the process and the child's pid (0 without one)."""
        ready, pids = self.tmp / f"ready-{name}", self.tmp / f"child-{name}"
        code = ("import os, subprocess, sys, time\nfrom agent_tools.hosts import build_slot\n"
                f"path, fd = build_slot._take(build_slot.slot_dir(), 12, build_slot.Claim('heavy', {charge}, time.time(), None, {alone}))\n"
                + ("os.set_inheritable(fd, True)\n"
                   "sleeper = subprocess.Popen(['sleep', '120'], pass_fds=(fd,))\n"
                   f"open({str(pids)!r}, 'w').write(str(sleeper.pid))\n" if child else "")
                + f"open({str(ready)!r}, 'w').close()\ntime.sleep(120)\n")
        process = subprocess.Popen([sys.executable, "-c", code], env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "python")})
        self.holders.append(process)
        self.wait_for(ready.exists, "the holder never took its claim")
        if not child:
            return process, 0
        pid = int(pids.read_text())
        self.addCleanup(self.stop, pid)
        return process, pid

    def stop(self, pid: int) -> None:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)

    def test_nested_children_of_one_holder_that_end_out_of_order_never_drop_the_claim_under_a_block_that_still_runs(self) -> None:
        gib = 1 << 30
        directory = build_slot.slot_dir()
        path, descriptor = build_slot._take(directory, 12, build_slot.Claim("small", gib // 2, time.time()))
        self.addCleanup(os.close, descriptor)
        slot = build_slot.Slot(path, descriptor, False)
        charge = lambda: build_slot._read_claim(descriptor).charge  # noqa: E731
        end_first = build_slot._raise_claim(slot, 10 * gib, "mid")
        end_second = build_slot._raise_claim(slot, 20 * gib, "heavy")
        self.assertEqual(charge(), 20 * gib)
        end_first()  # the child that raised first ends first, while the second still runs
        self.assertEqual(charge(), 20 * gib)
        end_second()  # each removes only its own raise: the claim is its base again, not the first's 10 GiB
        self.assertEqual(charge(), gib // 2)

        # in order, each puts back what it found
        end_inner = build_slot._raise_claim(slot, 15 * gib, "inner")
        self.assertEqual(charge(), 15 * gib)
        end_inner()
        self.assertEqual(charge(), gib // 2)

        # two children in different processes: A reads the claim, then waits for B's raise to land, then goes on with the claim
        # it read before, so an unserialised write of A's would come after B's and take it back
        child = (
            "import os, sys, time\nfrom pathlib import Path\nfrom agent_tools.hosts import build_slot\n"
            "role, fd, flags, file = sys.argv[1], int(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4])\n"
            "def wait(name, seconds):\n"
            "    deadline = time.monotonic() + seconds\n"
            "    while not (flags / name).exists() and time.monotonic() < deadline:\n"
            "        time.sleep(0.01)\n"
            "slot = build_slot.Slot(file, fd, True)\n"
            "if role == 'a':\n"
            "    real = build_slot._read_claim\n"
            "    def read(descriptor):\n"
            "        earlier = real(descriptor)\n"
            "        (flags / 'a-read').touch()\n"
            "        wait('b-raised', 1.0)\n"
            "        return earlier\n"
            "    build_slot._read_claim = read\n"
            f"    end = build_slot._raise_claim(slot, {10 * gib}, 'mid')\n"
            "else:\n"
            "    wait('a-read', 30)\n"
            f"    end = build_slot._raise_claim(slot, {20 * gib}, 'heavy')\n"
            "    (flags / 'b-raised').touch()\n"
            "(flags / f'{role}-raised').touch()\n"
            "wait(f'end-{role}', 60)\n"
            "end()\n")
        os.set_inheritable(descriptor, True)
        flags = self.tmp / "raise-flags"
        flags.mkdir()
        env = {**os.environ, "PYTHONPATH": str(REPO_ROOT / "python")}
        children = {role: subprocess.Popen([sys.executable, "-c", child, role, str(descriptor), str(flags), str(path)], env=env,
                                           pass_fds=(descriptor,)) for role in ("a", "b")}
        self.holders.extend(children.values())
        self.wait_for(lambda: all((flags / f"{role}-raised").exists() for role in children), "a child never finished its raise")
        self.assertEqual(charge(), 20 * gib)  # both raises are in
        (flags / "end-b").touch()
        self.assertEqual(children["b"].wait(30), 0)
        self.assertEqual(charge(), 10 * gib)  # B's raise is gone, A's stays
        (flags / "end-a").touch()
        self.assertEqual(children["a"].wait(30), 0)
        self.assertEqual(charge(), gib // 2)

    def budget_admission(self, budget_gib: float | None, table: dict[str, int] | None = None) -> build_budget.Admission:
        """An admission over a fresh floor reading of 43 GiB free over 10 GiB (None: the fallback count)."""
        if budget_gib is None:
            return build_budget.Admission(None)
        floor = build_budget.FloorReading(43 << 30, 10 << 30, time.time() - 1)
        return build_budget.Admission(round(budget_gib * (1 << 30)), table or {}, floor)

    def test_a_stream_of_small_jobs_cannot_hold_the_first_waiter_back_once_the_holder_it_waited_on_ends(self) -> None:
        gib = 1 << 30
        directory = build_slot.slot_dir()
        admission = self.budget_admission(30)
        holder = build_slot._take(directory, 12, build_slot.Claim("a", 6 * gib, time.time() - 100, 1))  # before the first waiter
        released = threading.Event()  # set once the body closes the holder's descriptor itself
        self.addCleanup(lambda: released.is_set() or os.close(holder[1]))
        heavy = build_slot.join(directory, "heavy", False, 10, 25 * gib, "heavy")
        smalls = [build_slot.join(directory, f"small-{index}", False, 11 + index, 5 * gib, "small") for index in range(4)]
        for waiting in (heavy, *smalls):
            self.addCleanup(build_slot.leave, waiting)
        self.assertIsNone(build_slot.try_admit(directory, 12, heavy, admission))  # 6 + 25 does not fit

        # one small job fits beside the first waiter's reservation (25 + 5 = 30) ...
        first = build_slot.try_admit(directory, 12, smalls[0], admission)
        self.assertIsNotNone(first)
        self.addCleanup(os.close, first[1])
        # ... but a second would take what the first waiter needs once the holder ends: it waits
        for small in smalls[1:]:
            self.assertIsNone(build_slot.try_admit(directory, 12, small, admission))

        # the holder ends: the first waiter starts at once, however many small jobs wait behind it
        os.close(holder[1])
        released.set()
        taken = build_slot.try_admit(directory, 12, heavy, admission)
        self.assertIsNotNone(taken)
        self.addCleanup(os.close, taken[1])

    def test_with_the_floor_or_history_unreadable_four_run_at_a_time_counting_holders_in_every_slot_file(self) -> None:
        directory = build_slot.slot_dir()
        admission = self.budget_admission(None)
        claim = build_slot.Claim("held", 1 << 30, time.time())
        # budget mode left 8 holders in slot-4..11 (the first four ended): four more must not start beside them
        taken = [build_slot._take(directory, 12, claim) for _ in range(12)]
        for _path, descriptor in taken[:4]:
            os.close(descriptor)
        self.addCleanup(lambda: [os.close(descriptor) for _path, descriptor in taken[4:7]])
        waiting = build_slot.join(directory, "fallback", False, 1, None, "small")
        self.addCleanup(build_slot.leave, waiting)
        self.assertIsNone(build_slot.try_admit(directory, 12, waiting, admission))

        # with three holders left, the fourth starts, in a file of the first four
        for _path, descriptor in taken[7:]:
            os.close(descriptor)
        got = build_slot.try_admit(directory, 12, waiting, admission)
        self.assertIsNotNone(got)
        self.addCleanup(os.close, got[1])
        self.assertIn(got[0].name, [f"slot-{index}.lock" for index in range(build_budget.FALLBACK_COUNT)])

    def test_on_the_count_fallback_a_waiter_beside_a_held_alone_claim_is_told_that_and_not_the_count(self) -> None:
        directory = build_slot.slot_dir()
        alone = build_slot._take(directory, 12, build_slot.Claim("heavy", 30 << 30, time.time(), None, True))
        self.addCleanup(os.close, alone[1])
        waiting = build_slot.join(directory, "fallback", False, 1, None, "small")
        self.addCleanup(build_slot.leave, waiting)
        self.assertIsNone(build_slot.try_admit(directory, 12, waiting, self.budget_admission(None)))
        self.assertEqual(waiting.blocked, build_slot.BUDGET_ALONE_HELD_TEXT)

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
        ended = threading.Event()  # set when the test ends: a waiter still without a slot then stops

        def run() -> None:
            try:
                with build_slot.hold(1, on_wait=lambda: None, on_waited=lambda: None, key=key, stop=ended.is_set,
                                     **options):
                    events.append(key)
                    got.set()
                    release.wait(30)
            except build_slot.WaitStopped:
                pass
            except BaseException as error:  # reported by the test's cleanup, after the join: not lost with the thread
                crashed.append(error)

        crashed: list[BaseException] = []
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(lambda: crashed and self.fail(f"the waiter {key} crashed: {crashed[0]!r}"))
        self.addCleanup(thread.join, 30)
        self.addCleanup(ended.set)
        self.addCleanup(release.set)
        return got

    def test_a_waiter_that_never_gets_a_slot_has_ended_when_its_test_ends(self) -> None:
        started: list[threading.Thread] = []
        gots: list[threading.Event] = []

        class Inner(BuildSlotTest):
            def test_waiter_behind_the_only_slot(inner) -> None:
                before = set(threading.enumerate())
                occupant = build_slot._take(build_slot.slot_dir(), 1)
                inner.addCleanup(os.close, occupant[1])
                events: list[str] = []
                release = threading.Event()
                got = inner.start_waiter("a", events, release)
                gots.append(got)
                started.extend(set(threading.enumerate()) - before)
                inner.assertFalse(got.wait(0.5))

        outcome = unittest.TextTestRunner(stream=io.StringIO()).run(
            unittest.TestSuite([Inner("test_waiter_behind_the_only_slot")]))
        self.assertTrue(outcome.wasSuccessful(), outcome.errors + outcome.failures)
        self.assertEqual(len(started), 1)
        self.assertFalse(started[0].is_alive())
        self.assertFalse(gots[0].is_set(), "the waiter took the slot once the test's cleanup freed it: it was not stopped")

    def test_a_waiter_that_crashes_fails_its_test_at_cleanup(self) -> None:
        class Inner(BuildSlotTest):
            def test_crashing_waiter(inner) -> None:
                with mock.patch.object(build_slot, "budget_admission", side_effect=RuntimeError("boom")):
                    got = inner.start_waiter("a", [], threading.Event())
                    inner.assertFalse(got.wait(0.5))

        outcome = unittest.TextTestRunner(stream=io.StringIO()).run(
            unittest.TestSuite([Inner("test_crashing_waiter")]))
        self.assertFalse(outcome.wasSuccessful())
        self.assertIn("boom", "".join(text for _case, text in outcome.failures + outcome.errors))

    @staticmethod
    def closing(stack: contextlib.ExitStack, descriptor: int) -> Callable[[], None]:
        """Close `descriptor` when `stack` unwinds, or earlier when the returned function is called; once either way."""
        pending = [descriptor]

        def close() -> None:
            if pending:
                os.close(pending.pop())

        stack.callback(close)
        return close

    def place_scenario(self, folder: str, unlocked_for: float = 0.0) -> None:
        """A waiter that found the queue lock taken keeps its place ahead of two later arrivals, in a fresh slot folder.

        With `unlocked_for`, the new ticket of the waiter's thread stays unlocked that long after its creation, and then
        stays locked but empty that long before its record is written."""
        real_open, real_write = build_slot.verify_queue.open_shared, build_slot.verify_queue._write
        written = threading.Event()  # set once the waiter's thread has written its ticket's record

        def open_shared(path: Path) -> int:
            created = "ticket-" in path.name and not path.exists() and threading.current_thread() is not main
            descriptor = real_open(path)
            if created:
                time.sleep(unlocked_for)
            return descriptor

        def write(descriptor: int, data: bytes) -> None:
            if threading.current_thread() is main:
                return real_write(descriptor, data)
            time.sleep(unlocked_for)
            real_write(descriptor, data)
            written.set()

        main = threading.current_thread()
        real_join = build_slot.join
        refused, later_joined = threading.Event(), threading.Event()

        def join(*args, **options):
            """The waiter's thread: its first try finds the queue lock taken, and its retry waits for b and c's tickets."""
            if threading.current_thread() is main:
                return real_join(*args, **options)
            if refused.is_set():
                later_joined.wait(30)
            result = real_join(*args, **options)
            refused.set()
            return result

        before = set(threading.enumerate())
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, {build_slot.DIR_ENV: str(self.tmp / folder)}))
            directory = build_slot.slot_dir()
            occupied = build_slot._take(directory, 1)
            release_occupant = self.closing(stack, occupied[1])
            lock = build_slot.verify_queue.lock_queue(directory)
            self.assertIsNotNone(lock)
            release_lock = self.closing(stack, lock)
            events: list[str] = []
            release = threading.Event()
            stack.callback(release.set)
            stack.enter_context(mock.patch.object(build_slot, "QUEUE_RETRY_SECONDS", 0.02))
            stack.enter_context(mock.patch.object(build_slot, "POLL_SECONDS", 0.02))
            stack.enter_context(mock.patch.object(build_slot, "budget_admission", lambda: None))  # the count decides here
            stack.enter_context(mock.patch.object(build_slot.verify_queue, "open_shared", open_shared))
            stack.enter_context(mock.patch.object(build_slot.verify_queue, "_write", write))
            stack.enter_context(mock.patch.object(build_slot, "join", join))
            stack.callback(later_joined.set)
            got = self.start_waiter("a", events, release)
            self.wait_for(refused.is_set, "A never found the queue lock taken")
            release_lock()
            line = {}
            for name in ("b", "c"):
                stamp = build_slot.arrival_stamp()
                self.wait_for(lambda: line.update({name: build_slot.join(directory, name, False, stamp)}) or line[name],
                              f"{name} never joined")  # A may hold queue.lock for a moment
                stack.callback(build_slot.leave, line[name])
            held = lambda: [path for path in directory.glob("ticket-*.lock") if build_slot.verify_queue.held(path)]
            later_joined.set()  # b and c have their tickets: a retries now, behind both of them
            self.wait_for(written.is_set, "A never wrote its ticket")  # a locked ticket without its record is no place in line
            self.wait_for(lambda: len(held()) == 3, "A never held its ticket")  # a file alone is no place in line
            self.assertEqual(build_slot.place("a"), 1)
            self.assertEqual([build_slot.place(name) for name in ("b", "c")], [2, 3])
            release_occupant()
            self.assertIsNone(build_slot.try_admit(directory, 1, line["c"]))
            self.assertIsNone(build_slot.try_admit(directory, 1, line["b"]))
            self.assertTrue(got.wait(30))
            self.assertEqual(events, ["a"])
            self.assertIsNone(build_slot.try_admit(directory, 1, line["b"]))
            release.set()
            for thread in set(threading.enumerate()) - before:
                thread.join(30)

    def test_a_waiter_that_found_the_queue_lock_taken_keeps_its_place_ahead_of_later_arrivals(self) -> None:
        self.place_scenario("slots-once")

    def test_the_place_test_reads_the_line_only_after_three_held_tickets_fifty_times(self) -> None:
        for run in range(50):
            self.place_scenario(f"slots-{run}", unlocked_for=0.03)

    @staticmethod
    def create_and_remove(path: Path) -> int:
        """The new file and its removal by a prober, before its creator locks it: the creator's descriptor."""
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o666)
        path.unlink()
        return descriptor

    @staticmethod
    def nameless(descriptor: int, path: Path) -> int:
        """What `open_shared` does with a file found nameless: it raises the real `EINVAL`."""
        return build_slot.verify_history.regular_descriptor(descriptor, path)

    def test_a_waiter_whose_arrival_file_is_removed_before_its_lock_announces_again_under_its_stamp_and_is_served_first(self) -> None:
        directory = build_slot.slot_dir()
        occupant = build_slot._take(directory, 1)
        real_open = build_slot.verify_queue.open_shared
        removed, proceed = threading.Event(), threading.Event()
        names: list[str] = []

        def open_shared(path: Path) -> int:
            if not path.name.startswith("arriving-"):
                return real_open(path)
            names.append(path.name)
            if len(names) > 1:
                return real_open(path)
            descriptor = self.create_and_remove(path)
            removed.set()
            proceed.wait(30)  # waiter b arrives and joins meanwhile
            return self.nameless(descriptor, path)

        events: list[str] = []
        release = threading.Event()
        try:
            with mock.patch.object(build_slot, "QUEUE_RETRY_SECONDS", 0.02), \
                    mock.patch.object(build_slot, "POLL_SECONDS", 0.02), \
                    mock.patch.object(build_slot, "budget_admission", lambda: None), \
                    mock.patch.object(build_slot.verify_queue, "open_shared", open_shared):
                got = self.start_waiter("a", events, release)
                self.addCleanup(proceed.set)
                self.assertTrue(removed.wait(30), "a never made its arrival file")
                waiting_b = build_slot.join(directory, "b", False, build_slot.arrival_stamp())
                self.assertIsNotNone(waiting_b)
                self.addCleanup(build_slot.leave, waiting_b)
                proceed.set()
                held = lambda: [path for path in directory.glob("ticket-*.lock") if build_slot.verify_queue.held(path)]
                self.wait_for(lambda: len(held()) == 2, "a never held its ticket")
                self.assertEqual(names[0], names[1])  # announced again under the first stamp
                self.assertEqual(len(set(names)), 1)
                self.wait_for(lambda: build_slot.place("a") is not None, "a never published its ticket's record")
                self.assertEqual(build_slot.place("a"), 1)
                self.assertEqual(build_slot.place("b"), 2)
                os.close(occupant[1])
                occupant = None
                self.assertTrue(got.wait(10), "a was never admitted")
                self.assertEqual(events, ["a"])
                self.assertIsNone(build_slot.try_admit(directory, 1, waiting_b))
        finally:
            if occupant is not None:
                os.close(occupant[1])

    def test_a_waiter_whose_arrival_is_being_retried_holds_no_slot_until_its_new_arrival_file_is_held(self) -> None:
        directory = build_slot.slot_dir()
        real_open, real_join = build_slot.verify_queue.open_shared, build_slot.join
        opened: list[Path] = []
        retrying, proceed = threading.Event(), threading.Event()
        at_join: list[tuple[bool, bool]] = []  # whether the arrival file existed and was held when a joined the line

        def open_shared(path: Path) -> int:
            if not path.name.startswith("arriving-"):
                return real_open(path)
            opened.append(path)
            if len(opened) > 1:
                retrying.set()  # the retry: paused before it makes the new file
                proceed.wait(30)
                return real_open(path)
            return self.nameless(self.create_and_remove(path), path)

        def join(*args, **options):
            arrival = opened[0].with_suffix(".lock")
            at_join.append((arrival.exists(), arrival.exists() and build_slot.verify_queue.held(arrival)))
            return real_join(*args, **options)

        events: list[str] = []
        release = threading.Event()
        self.addCleanup(proceed.set)
        with mock.patch.object(build_slot, "QUEUE_RETRY_SECONDS", 0.02), \
                mock.patch.object(build_slot, "POLL_SECONDS", 0.02), \
                mock.patch.object(build_slot, "budget_admission", lambda: None), \
                mock.patch.object(build_slot, "join", join), \
                mock.patch.object(build_slot.verify_queue, "open_shared", open_shared):
            got = self.start_waiter("a", events, release)
            self.assertTrue(retrying.wait(30), "a never retried its arrival")
            self.assertFalse(got.wait(0.5), "a took a slot while its arrival was being retried")  # the only slot is free
            self.assertEqual(build_slot.held_claims(directory, 1), [])
            self.assertEqual(list(directory.glob("ticket-*.lock")), [])
            self.assertEqual(at_join, [])
            proceed.set()
            self.assertTrue(got.wait(30), "a never took the free slot")
            self.assertEqual(at_join, [(True, True)])  # its new arrival file was held before it joined
            self.assertEqual(opened[0], opened[1])
            self.assertEqual(events, ["a"])
            self.assertEqual(len(build_slot.held_claims(directory, 1)), 1)

    def test_a_waiter_whose_arrival_file_keeps_being_removed_still_ends_at_its_limit_and_at_a_stop(self) -> None:
        real_open = build_slot.verify_queue.open_shared
        calls = [0]

        def open_shared(path: Path) -> int:
            if not path.name.startswith("arriving-"):
                return real_open(path)
            calls[0] += 1
            if calls[0] > 300:  # only so that a wait that ignores its limit and its stop ends the test, with a slot taken
                return real_open(path)
            return self.nameless(self.create_and_remove(path), path)

        def wait(**options) -> None:
            calls[0] = 0
            with build_slot.hold(1, on_wait=lambda: None, on_waited=lambda: None, **options):
                self.fail("a waiter took the free slot though its arrival file was never held")

        with mock.patch.object(build_slot, "QUEUE_RETRY_SECONDS", 0.001), \
                mock.patch.object(build_slot, "budget_admission", lambda: None), \
                mock.patch.object(build_slot.verify_queue, "open_shared", open_shared):
            with self.assertRaises(build_slot.NoBuildSlot):
                wait(wait_limit=0.05)
            with self.assertRaises(build_slot.WaitStopped):
                wait(stop=lambda: calls[0] > 3)
        self.assertEqual(list(self.slots.glob("arriving-*.lock")), [])

    def test_an_arrival_is_never_visible_unlocked_so_an_admission_pass_cannot_remove_it_before_its_lock(self) -> None:
        directory = build_slot.slot_dir()
        real_open = build_slot.verify_queue.open_shared
        created, proceed = threading.Event(), threading.Event()
        opened: list[Path] = []
        main = threading.current_thread()

        def open_shared(path: Path) -> int:
            descriptor = real_open(path)
            if path.name.startswith("arriving-") and threading.current_thread() is not main:  # the announcer, not a probe
                opened.append(path)
                created.set()  # the file exists and its creator has not yet locked it
                proceed.wait(30)
            return descriptor

        result: list[object] = []
        self.addCleanup(proceed.set)
        with mock.patch.object(build_slot.verify_queue, "open_shared", open_shared):
            thread = threading.Thread(target=lambda: result.append(build_slot.announce(directory, 1, False)), daemon=True)
            thread.start()
            self.addCleanup(thread.join, 30)
            self.assertTrue(created.wait(30), "a never created its arrival file")
            later = build_slot.join(directory, "b", False, build_slot.arrival_stamp())
            self.assertIsNotNone(later)
            self.addCleanup(build_slot.leave, later)
            taken = build_slot.try_admit(directory, 1, later)  # the pass that removes every announcement nobody holds
            if taken is not None:
                os.close(taken[1])
            proceed.set()
            thread.join(30)
        self.assertEqual(len(opened), 1, "a's arrival was removed under it and announced again")
        self.assertEqual(len(result), 1)
        self.assertIsNotNone(result[0], "a's arrival was taken from under it")
        path, descriptor = result[0]
        self.addCleanup(build_slot.withdraw, result[0])
        self.assertTrue(path.exists())
        self.assertTrue(build_slot.verify_queue.held(path))

    def test_an_arrival_file_removed_between_a_lost_creation_race_and_the_reopen_is_announced_again_but_a_missing_directory_raises(self) -> None:
        directory = build_slot.slot_dir()
        real_open = os.open

        def lose_the_race(path, flags, *args, **options):
            if str(path).endswith(".new") and flags & os.O_EXCL:
                real_open(path, flags, *args, **options)  # another creator wins the creation ...
                Path(path).unlink()  # ... and its file is removed before the reopen
                raise FileExistsError(errno.EEXIST, "File exists", str(path))
            return real_open(path, flags, *args, **options)

        with mock.patch.object(build_slot.verify_queue.os, "open", lose_the_race):
            self.assertIsNone(build_slot.announce(directory, 1, False))
        self.assertEqual(list(directory.glob("arriving-*")), [])
        with self.assertRaises(FileNotFoundError):
            build_slot.announce(directory / "gone", 1, False)

    def test_the_admission_pass_keeps_its_probe_locked_while_it_removes_an_arrival_nobody_holds(self) -> None:
        directory = build_slot.slot_dir()
        dead = directory / build_slot.ARRIVING.format(rank=0, stamp=build_slot.arrival_stamp(), pid=os.getpid())
        os.close(os.open(dead, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o666))
        later = build_slot.join(directory, "b", False, build_slot.arrival_stamp())
        self.assertIsNotNone(later)
        self.addCleanup(build_slot.leave, later)
        real_unlink = build_slot.verify_queue._unlink
        lockable: list[bool] = []  # whether another process could take the file exclusively as it was removed

        def unlink(path: Path) -> None:
            if path == dead:
                probe = os.open(path, os.O_RDWR)
                try:
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    lockable.append(True)
                except BlockingIOError:
                    lockable.append(False)
                finally:
                    os.close(probe)
            real_unlink(path)

        with mock.patch.object(build_slot.verify_queue, "_unlink", unlink):
            taken = build_slot.try_admit(directory, 1, later)
        self.assertIsNotNone(taken)
        self.addCleanup(os.close, taken[1])
        self.assertEqual(lockable, [False], "the file was unlocked between the probe and the removal")

    def test_an_arrival_file_nobody_holds_is_removed_by_the_admission_pass_and_holds_back_no_one(self) -> None:
        directory = build_slot.slot_dir()
        dead = directory / build_slot.ARRIVING.format(rank=0, stamp=build_slot.arrival_stamp(), pid=os.getpid())
        os.close(os.open(dead, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o666))  # an announcement whose waiter died: unlocked
        later = build_slot.join(directory, "b", False, build_slot.arrival_stamp())
        self.assertIsNotNone(later)
        self.addCleanup(build_slot.leave, later)
        self.assertTrue(dead.exists())
        taken = build_slot.try_admit(directory, 1, later)
        self.assertIsNotNone(taken)  # the earlier stamp of a dead announcement holds nobody back
        self.addCleanup(os.close, taken[1])
        self.assertFalse(dead.exists())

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


class EnginePackageTest(unittest.TestCase):
    def test_the_engine_package_leaves_out_the_build_slot_and_its_import_chain(self) -> None:
        delivery = REPO_ROOT / "python/agent_tools/delivery"
        names = {p.name for p in size_caps.engine_modules(delivery)}
        self.assertEqual(names & {"build_slot.py", "verify_queue.py", "verify_history.py", "verify_slot.py"}, set())
        self.assertEqual(Path(build_slot.__file__).resolve().parent, REPO_ROOT / "python/agent_tools/hosts")


if __name__ == "__main__":
    unittest.main()
