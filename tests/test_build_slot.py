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
        self.assertEqual(sorted(path.name for path in self.slots.iterdir()),
                         ["slot-0.lock", "slot-1.lock"])
        for path in self.slots.iterdir():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o666)
        first_file, first_token = first_value.rsplit(":", 1)
        second_file, second_token = second_value.rsplit(":", 1)
        self.assertEqual({Path(first_file).name, Path(second_file).name}, {"slot-0.lock", "slot-1.lock"})
        self.assertNotEqual(first_token, second_token)

        # A child that carries a live holder's token is inherited; one that carries none is not.
        self.assertTrue(build_slot.inherited({build_slot.ENV: first_value}))
        self.assertTrue(build_slot.inherited({build_slot.ENV: second_value}))
        self.assertFalse(build_slot.inherited({}))
        self.assertFalse(build_slot.inherited({build_slot.ENV: f"{first_file}:{second_token}"}))
        # The probe released what it took: the holders still hold, so nothing is free yet.
        with self.assertRaises(build_slot.NoBuildSlot):
            with build_slot.hold(2, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0.3):
                self.fail("a third build took a slot while both were held")

        # A nested start under a live holder yields at once, with no wait and the env unchanged.
        waits: list[str] = []
        with mock.patch.dict(os.environ, {build_slot.ENV: first_value}):
            with build_slot.hold(2, on_wait=lambda: waits.append("wait"),
                                 on_waited=lambda: waits.append("waited")):
                self.assertEqual(os.environ[build_slot.ENV], first_value)
        self.assertEqual(waits, [])
        # No declared count means no bound.
        with build_slot.hold(None, on_wait=lambda: waits.append("wait"),
                             on_waited=lambda: waits.append("waited")):
            pass
        self.assertEqual(waits, [])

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
        self.assertNotEqual(seen["value"].rsplit(":", 1)[1], first_token)

        # The dead holder's token no longer counts, though its file is locked again by the third
        # build under another token; the live holder's still does until it dies.
        self.assertFalse(build_slot.inherited({build_slot.ENV: first_value}))
        self.assertTrue(build_slot.inherited({build_slot.ENV: second_value}))
        second.send_signal(signal.SIGKILL)
        second.wait()
        self.assertFalse(build_slot.inherited({build_slot.ENV: second_value}))

        release.set()
        thread.join(30)
        self.assertEqual(seen["after"], "")
        self.assertFalse(build_slot.inherited({build_slot.ENV: seen["value"]}))

    def test_a_slot_file_that_is_a_symlink_is_never_written_through(self) -> None:
        self.slots.mkdir(mode=0o1777)
        victim = self.tmp / "victim"
        victim.write_text("victim-original", encoding="utf-8")
        (self.slots / "slot-0.lock").symlink_to(victim)
        with self.assertRaises(OSError):
            with build_slot.hold(1, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0.3):
                self.fail("a symlinked slot was taken")
        self.assertEqual(victim.read_text(encoding="utf-8"), "victim-original")

    def test_a_token_is_inherited_only_from_a_slot_file_of_the_configured_directory_that_is_locked(self) -> None:
        self.slots.mkdir(mode=0o1777)
        outside = self.tmp / "slot-0.lock"
        descriptor = os.open(outside, os.O_RDWR | os.O_CREAT, 0o666)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.pwrite(descriptor, b"tok", 0)
        self.assertFalse(build_slot.inherited({build_slot.ENV: f"{outside}:tok"}))
        inside = self.slots / "slot-0.lock"
        taken = os.open(inside, os.O_RDWR | os.O_CREAT, 0o666)
        self.addCleanup(os.close, taken)
        os.pwrite(taken, b"tok", 0)
        # A dead holder's token is refused even while another probe holds a lock on the file.
        probe = os.open(inside, os.O_RDWR)
        self.addCleanup(os.close, probe)
        fcntl.flock(probe, fcntl.LOCK_SH)
        self.assertFalse(build_slot.inherited({build_slot.ENV: f"{inside}:tok"}))
        fcntl.flock(probe, fcntl.LOCK_UN)
        fcntl.flock(taken, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertTrue(build_slot.inherited({build_slot.ENV: f"{inside}:tok"}))

    def test_a_new_holder_clears_the_dead_holders_token_as_it_takes_the_slot(self) -> None:
        self.slots.mkdir(mode=0o1777)
        (self.slots / "slot-0.lock").write_text("dead-token", encoding="utf-8")
        taken = build_slot._take(self.slots, 1)
        self.assertIsNotNone(taken)
        path, descriptor = taken
        self.addCleanup(os.close, descriptor)
        self.assertEqual(path.read_text(encoding="utf-8"), "")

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
