"""The verify slot's memory wait: a long-lane run starts only on a fresh floor-record reading with room for it.

It starts `verify-slot` processes in scratch git repositories against a floor record the test writes.

Run: just agent-workflow-tests
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import verify_history, verify_queue, verify_slot
from agent_tools.hosts import build_slot, slot_ancestry
from agent_tools.delivery.verify_slot import (
    MEMORY_LINE, MEMORY_UNREAD_LINE, NO_SLOT_EXIT, NO_SLOT_LINE, WAITING_LINE, MemoryRule)
from .test_verify_slot import CHILD, REPO_ROOT, SLOT_DIR_ENV, SlotHarness, is_place, read_until, wait_for

TIER = "integration"

GIB = 1 << 30
FLOOR_GIB = 10
BIG_URL = "https://github.com/example/big.git"
SMALL_URL = "https://github.com/example/small.git"


def memory_line(available, bound, floor=FLOOR_GIB):
    return MEMORY_LINE.format(available=available, floor=floor, bound=bound)


def is_line(text):
    return lambda line: line == text


class MemoryAdmissionTest(SlotHarness, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.record = Path(self.home) / "floor.json"

    def declare_memory(self, **extra):
        self.declare(verify_memory={
            "floor_record": str(self.record), "default_run_gib": 4,
            "repository_run_gib": {"example/big": 9}}, **extra)

    def floor(self, available_gib, age=0):
        now = datetime.now(timezone.utc)
        self.write({"at": now.isoformat(), "floor_bytes": FLOOR_GIB * GIB,
                    "available_bytes": int(available_gib * GIB),
                    "available_at": (now - timedelta(seconds=age)).isoformat()})

    def write(self, value):
        text = value if isinstance(value, str) else json.dumps(value)
        self.record.write_text(text)

    def test_a_run_waits_while_memory_is_under_the_floor_plus_its_bound_and_starts_once_it_is_not(self):
        self.floor(13)
        self.declare_memory(verify_slots=2)
        p = self.start("a")
        lines = read_until(p, is_line(memory_line(13.0, 4)))
        self.assertEqual(lines[-1], "verify-slot: available memory 13.0 GiB is under the 10.0 GiB floor "
                                    "plus this repository's 4 GiB run bound; waiting")
        self.assertFalse(self.mark("a", "start").exists())
        self.floor(14)
        self.assertTrue(wait_for(self.mark("a", "start")))
        self.release("a")
        self.assertEqual(self.finish(p)[0], 0)

    def test_the_repository_bound_is_used_and_the_run_behind_it_keeps_its_place(self):
        self.floor(15)
        self.declare_memory(verify_slots=2)
        big = self.start("big", cwd=self.repository("big", BIG_URL))
        read_until(big, is_line(memory_line(15.0, 9)))
        small = self.start("small", cwd=self.repository("small", SMALL_URL))
        read_until(small, is_place(2))
        self.assertFalse(self.mark("small", "start").exists())
        big.kill()
        big.wait()
        self.assertTrue(wait_for(self.mark("small", "start")))
        self.release("small")
        self.assertEqual(self.finish(small)[0], 0)

    def test_the_slot_count_stays_the_upper_bound(self):
        self.floor(100)
        self.declare_memory(verify_slots=1)
        first = self.start("first")
        self.assertTrue(wait_for(self.mark("first", "start")))
        second = self.start("second")
        read_until(second, is_line(WAITING_LINE.format(count=1)))
        self.assertFalse(self.mark("second", "start").exists())
        self.release("first")
        self.assertEqual(self.finish(first)[0], 0)
        self.assertTrue(wait_for(self.mark("second", "start")))
        self.release("second")
        code, err = self.finish(second)
        self.assertEqual(code, 0)
        self.assertNotIn("available memory", err)

    def test_an_unusable_reading_waits_with_a_line_and_a_fresh_one_at_the_threshold_starts(self):
        now = datetime.now(timezone.utc).isoformat()
        self.declare_memory(verify_slots=2)
        rows = (
            ("missing", None),
            ("unreadable", "not json"),
            ("malformed", {"at": now, "floor_bytes": True, "available_bytes": 30 * GIB, "available_at": now}),
            ("malformed", {"at": now, "floor_bytes": FLOOR_GIB * GIB, "available_bytes": 30 * GIB}),
            ("stale", "stale"),
            ("future", "future"),
        )
        for number, (why, row) in enumerate(rows):
            with self.subTest(why=why, row=number):
                name = f"run{number}"
                self.record.unlink(missing_ok=True)
                if row == "stale":
                    self.floor(30, age=120)
                elif row == "future":
                    self.floor(30, age=-120)  # the clock stepped back after the floor stamped it
                elif row is not None:
                    self.write(row)
                p = self.start(name)
                read_until(p, is_line(MEMORY_UNREAD_LINE.format(why=why)))
                self.assertFalse(self.mark(name, "start").exists())
                self.floor(14)
                self.assertTrue(wait_for(self.mark(name, "start")))
                self.release(name)
                self.assertEqual(self.finish(p)[0], 0)

    def test_one_reading_with_room_for_one_run_admits_one_run(self):
        self.floor(15)  # 5 GiB over the floor: room for one 4 GiB run, not two
        self.declare_memory(verify_slots=2)
        a = self.start("a")
        self.assertTrue(wait_for(self.mark("a", "start")))
        b = self.start("b")
        read_until(b, is_line(memory_line(11.0, 4)))  # a's 4 GiB is already off the reading
        time.sleep(1)  # several polls on the same reading
        self.assertFalse(self.mark("b", "start").exists())
        self.floor(17, age=5)  # a reading taken before a started still counts a: 17 - 4 < 10 + 4
        time.sleep(1)
        self.assertFalse(self.mark("b", "start").exists())
        self.floor(17)  # a reading taken after a started has a in it
        self.assertTrue(wait_for(self.mark("b", "start")))
        self.release("a")
        self.release("b")
        self.assertEqual(self.finish(a)[0], 0)
        self.assertEqual(self.finish(b)[0], 0)

    def test_a_reading_stamped_after_now_is_never_room_for_a_run_admitted_before_the_stamp(self):
        self.floor(15, age=-120)  # 5 GiB over the floor, stamped two minutes ahead of the clock
        admitted = verify_queue.Holder(None, "just test", at=time.time() - 30, run_gib=4)
        for holders in ((), (admitted,)):
            with self.subTest(holders=len(holders)):
                self.assertEqual(
                    verify_slot.memory_wait(MemoryRule(self.record, 4), time.time(), holders),
                    ("unread", "future"),
                )

    def test_a_finished_run_no_longer_counts_against_the_reading(self):
        self.floor(15)
        self.declare_memory(verify_slots=2)
        a = self.start("a")
        self.assertTrue(wait_for(self.mark("a", "start")))
        b = self.start("b")
        read_until(b, is_line(memory_line(11.0, 4)))
        self.release("a")
        self.assertEqual(self.finish(a)[0], 0)
        self.assertTrue(wait_for(self.mark("b", "start")))
        self.release("b")
        self.assertEqual(self.finish(b)[0], 0)

    def test_a_memory_wait_ends_at_the_wait_limit(self):
        self.floor(1)
        self.declare_memory(verify_slots=2)
        p = self.start("a", "--wait-limit", "1")
        code, err = self.finish(p)
        self.assertEqual(code, NO_SLOT_EXIT)
        self.assertIn(NO_SLOT_LINE.format(limit=1), err)
        self.assertFalse(self.mark("a", "start").exists())

    def test_the_short_lane_ignores_memory(self):
        with tempfile.TemporaryDirectory() as scratch:
            record = Path(scratch) / "floor.json"
            now = datetime.now(timezone.utc).isoformat()
            record.write_text(json.dumps({"at": now, "floor_bytes": FLOOR_GIB * GIB,
                                          "available_bytes": GIB, "available_at": now}))
            slots = Path(scratch) / "slots"
            slots.mkdir()
            ticket, held, reason, _, _, _ = verify_slot._decide(
                slots, 1, False, None, "k", "just lint", None, 1,
                lane=verify_queue.SHORT_LANE, memory=MemoryRule(record, 4))
            try:
                self.assertIsNotNone(held)
                self.assertIsNone(reason)
            finally:
                if held is not None:
                    verify_slot._close_all(held[1], held[0])


# The lint's prepare (`just lint-tools` → `dotnet_format_lint --prepare`) as the host declares it: the real command on a cache miss
# (HOME is the scratch home, so its cache is empty), whose one stand-in is the `nix build` inside `_build`; it marks that it got there.
PREPARE = """
import os, sys
from agent_tools.delivery import dotnet_format_lint
def build(root, cache, link, key):
    open(os.path.join(sys.argv[2], "prepare.held"), "w").close()
    return "/nonexistent/bin"
dotnet_format_lint._build = build
sys.exit(dotnet_format_lint.main(["--root", sys.argv[1], "--prepare"]))
"""
PREPARE_WAIT = "build slots of this host are taken; waiting"  # what the real prepare says while it waits (it says no budget line)
BUDGET_WAIT = "waiting for the memory budget of this host"

ACCOUNT_RUN = ("import os, sys; from agent_tools.delivery import verify_history, verify_slot; "
               "verify_history.running_account = lambda: os.environ['TEST_ACCOUNT']; sys.exit(verify_slot.main(sys.argv[1:]))")


class BudgetLaneTest(SlotHarness, unittest.TestCase):
    """On a host that states `memory_budget_gib` the long lane's non-CI runs draw on the build-slot pool, CI runs do not."""

    URL = "https://github.com/example/r.git"
    HEAVY = ["heavy"]

    def setUp(self):
        super().setUp()
        self.record = Path(self.home) / "floor.json"
        lint = {"argv": [sys.executable, "-c", CHILD, str(self.marks), "lint"],
                "prepare": [sys.executable, "-c", PREPARE, str(REPO_ROOT), str(self.marks)]}
        self.declare(verify_slots=1, memory_budget_gib=30, verify_repository_slots={"example/r": 1},
                     verify_short_lane={"slots": 1, "bound_seconds": 60, "commands": {"example/r": [lint]}},
                     verify_memory={"floor_record": str(self.record), "default_run_gib": 4, "repository_run_gib": {}})
        self.repo = self.repository("r", self.URL)
        self.slots.mkdir()
        self.floor()
        run_kind = verify_history.job_kind("example/r", [sys.executable])
        blocker = verify_history.job_kind("example/r", self.HEAVY)
        started = datetime.now(timezone.utc) - timedelta(hours=2)
        for step in range(6):  # a run is charged 10 GiB and the blocker 25 GiB: both fit the 30 GiB budget alone, not together
            for kind, peak in ((run_kind, 10), (blocker, 25)):
                line = {**verify_history.entry("example/r", [sys.executable], started + timedelta(minutes=step), 0.0, 60.0, 0,
                                                None, tree_peak_bytes=peak * GIB), "kind": kind}
                verify_history.append(self.slots / verify_history.HISTORY_FILE, {**line, "tree_peak_at": line["started"]})
        environment = mock.patch.dict(os.environ, {"HOME": self.home, SLOT_DIR_ENV: str(self.slots),
                                                   build_slot.DIR_ENV: str(Path(self.home) / "build-slots")})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop(build_slot.HANDED_ENV, None)  # an engine's run carries it; the proof's runs do not, and the test must hold either way

    def floor(self):
        now = datetime.now(timezone.utc).isoformat()
        self.record.write_text(json.dumps({"at": now, "floor_bytes": FLOOR_GIB * GIB, "available_bytes": 43 * GIB,
                                           "available_at": now}))

    def launch(self, name, account, *limit, slot=None, wrapped=False):
        """A `verify-slot run` of this repository whose account reader answers `account`, with `limit` as its options;
        `slot` is the build slot its caller holds, passed down as an engine's check passes its own, and `wrapped` puts the
        recipe's outer `build-slot run` around it, as `just test-files` does."""
        outer = [sys.executable, "-m", "agent_tools.hosts.build_slot_run", "run", "--wait-limit", "60", "--"] if wrapped else []
        proc = subprocess.Popen(
            [*outer, sys.executable, "-c", ACCOUNT_RUN, "run", *limit, "--", sys.executable, "-c", CHILD, str(self.marks), name],
            # the test process holds the blocker, so without the mark the run would read it as an ancestor's slot and take none
            env={**self.env(), "TEST_ACCOUNT": account, build_slot.HANDED_ENV: "1",
                 **({} if slot is None else {build_slot.ENV: f"{slot.path}:{slot.descriptor}"})},
            pass_fds=() if slot is None else (slot.descriptor,), cwd=self.repo, stderr=subprocess.PIPE, text=True)
        self.procs.append(proc)
        return proc

    def blocker(self):
        return build_slot.take(build_slot.declared(), kind=verify_history.job_kind("example/r", self.HEAVY),
                               on_wait=lambda: None, on_waited=lambda: None)

    def test_a_ci_run_keeps_the_count_and_memory_gate_while_a_session_run_draws_on_the_pool(self):
        self.assertEqual(build_slot.declared(), 12)
        with self.blocker() as held:
            self.assertEqual(json.loads(held.path.read_text())["charge"], 25 * GIB)
            session = self.launch("session", "anis")
            # the blocker's 25 GiB of the 30 are held by one job and the session's kind is charged 10: no count of slots is told
            told = read_until(session, is_line("verify-slot: waiting for the memory budget of this host: "
                                               "25.0 GiB of 30.0 held by 1 job, and this job needs 10.0 GiB; the budget has no room beside the jobs that hold it"))
            self.assertEqual([line for line in told if "slots" in line], [])  # every line before it too
            ci = self.launch("ci", "_github-runner-1")  # the pool is full, and CI starts beside it
            self.assertTrue(wait_for(self.mark("ci", "start")))
            self.assertEqual(sorted(path.name for path in self.slots.glob("slot-*")), ["slot-0.lock"])
            self.assertFalse(self.mark("session", "start").exists())
        self.floor()  # the blocker is gone; the session has its pool charge but its repository (limit 1) is CI's
        read_until(session, is_line(verify_slot.SAME_REPOSITORY_LINE))
        self.assertFalse(self.mark("session", "start").exists())
        self.release("ci")
        self.assertEqual(self.finish(ci)[0], 0)
        self.assertTrue(wait_for(self.mark("session", "start")))
        # a CI run now waits on the repository limit behind the session; the session holds no verify slot
        ci_again = self.launch("again", "_github-runner-1")
        read_until(ci_again, is_line(verify_slot.SAME_REPOSITORY_LINE))
        self.assertFalse(self.mark("again", "start").exists())
        self.assertEqual(verify_queue.read_holders(self.slots, verify_queue.LONG_LANE), [])
        self.release("session")
        self.assertEqual(self.finish(session)[0], 0)
        self.assertTrue(wait_for(self.mark("again", "start")))
        self.release("again")
        self.assertEqual(self.finish(ci_again)[0], 0)
        written = self.history()[12:]  # after the seeded lines, in the order the runs ended: ci, session, again
        self.assertEqual([line["ci"] for line in written], [True, False, True])
        self.assertEqual([line["place"] is None for line in written], [False, True, False])  # the pool's run joined no verify queue

    def test_a_session_run_that_finds_no_room_in_the_memory_budget_says_so_rather_than_no_verify_slot(self):
        with self.blocker():
            code, err = self.finish(self.launch("session", "anis", "--wait-limit", "1"))
        self.assertEqual(code, verify_slot.NO_SLOT_EXIT)
        self.assertIn(verify_slot.NO_ROOM_LINE.format(limit=1), err.splitlines())
        self.assertNotIn("no verify slot", err)
        self.assertFalse(self.mark("session", "start").exists())

    def locked_pool_files(self):
        return sorted(path.name for path in (Path(self.home) / "build-slots").glob("slot-*") if slot_ancestry.locked(path))

    def test_a_checks_lint_prepare_and_test_file_job_start_at_once_in_its_held_slot_and_a_job_not_its_waits(self):
        with self.blocker() as held:  # the check's slot: its charge leaves nothing of the 30 GiB for a claim of any other kind
            # a job that is not the check's: no descriptor, so its prepare joins the line behind the budget
            outside = self.launch("lint", "anis")
            read_until(outside, lambda line: PREPARE_WAIT in line)
            self.assertFalse(self.mark("lint", "start").exists())
            outside.terminate()
            self.assertEqual(self.finish(outside)[0], 128 + 15)
            outside_job = self.launch("test-files", "anis", wrapped=True)
            read_until(outside_job, lambda line: BUDGET_WAIT in line)
            self.assertFalse(self.mark("test-files", "start").exists())
            outside_job.terminate()
            self.finish(outside_job)
            # the check's own jobs, started with its descriptor, run in its slot and take no claim of their own
            lint = self.launch("lint", "anis", slot=held)
            job = self.launch("test-files", "anis", slot=held, wrapped=True)
            self.assertTrue(wait_for(self.mark("lint", "start")))
            self.assertTrue(wait_for(self.mark("test-files", "start")))
            self.assertTrue(self.mark("prepare", "held").exists())
            self.assertEqual(self.locked_pool_files(), ["slot-0.lock"])
            self.release("lint")
            self.release("test-files")
            for proc in (lint, job):
                code, err = self.finish(proc)
                self.assertEqual(code, 0, err)
                self.assertNotIn(BUDGET_WAIT, err)
                self.assertNotIn(PREPARE_WAIT, err)
            self.assertEqual(self.locked_pool_files(), ["slot-0.lock"])


if __name__ == "__main__":
    unittest.main()
