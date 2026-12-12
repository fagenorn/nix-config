"""The verify-slot short lane: a declared short command runs in its own slots, beside the long lane.

It starts `verify-slot` processes in scratch git repositories and reads the queue store and history. One class reads eleven-m5.json.

Run: just agent-workflow-tests
"""

import fcntl
import json
import os
import pty
import shlex
import signal
import subprocess
import sys
import termios
import time
import unittest
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from unittest import mock

from agent_tools.delivery import verify_history, verify_queue, verify_slot
from agent_tools.hosts import build_slot, slot_ancestry
from agent_tools.delivery.verify_slot import (
    DEFERRING_LINE, QUEUED_LINE, REPORT_SKIPPED_LINE, SAME_REPOSITORY_LINE, SLOT_DIR_ENV,
    WAITING_LINE)
from agent_tools.verification import verified_tree
from .test_verify_slot import (
    BUILD_HOLDER, CHILD, PLACE_PATTERN, REPO_ROOT, WAITED_PATTERN, SlotHarness, is_place, places, read_place,
    read_until, wait_for)
from .process_liveness import process_alive

TIER = "integration"

PAIR = """
import os, subprocess, sys, time
directory = sys.argv[1]
GRANDCHILD = '''
import os, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
path = os.path.join(sys.argv[1], "grandchild.pid")
with open(path + ".tmp", "w") as handle:
    handle.write(str(os.getpid()))
os.replace(path + ".tmp", path)
time.sleep(60)
'''
subprocess.Popen([sys.executable, "-c", GRANDCHILD, directory])
while not os.path.exists(os.path.join(directory, "grandchild.pid")):
    time.sleep(0.02)
with open(os.path.join(directory, "pair.pid"), "w") as handle:
    handle.write(str(os.getpid()))
time.sleep(60)
"""

# The same pair, its grandchild deaf to SIGINT as an asynchronous member of a non-interactive sh is.
PAIR_DEAF_TO_INTERRUPT = PAIR.replace("signal.SIGTERM", "signal.SIGINT")

TTY_CHILD = """
import os, sys
with open(os.path.join(sys.argv[1], "tty.foreground"), "w") as handle:
    handle.write(f"{os.tcgetpgrp(0) == os.getpgrp()} {os.getpgrp() != os.getpgid(os.getppid())}")
"""


def is_dead(pid, timeout=5):
    deadline = time.monotonic() + timeout
    while process_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    return not process_alive(pid)


class ShortLaneTest(SlotHarness, unittest.TestCase):
    def short(self, name):
        return [sys.executable, "-c", CHILD, str(self.marks), name]

    def declare_short(self, *names, slots=1, bound=30, repository="example/alpha", **extra):
        commands = {repository: [self.short(name) for name in names]}
        self.declare(verify_short_lane={
            "slots": slots, "bound_seconds": bound, "commands": commands}, **extra)

    def worktree(self, name, repository="alpha"):
        return self.repository(name, f"git@github.com:example/{repository}.git")

    def interactive(self, argv):
        """Run `argv` in a verify-slot run whose stdin is the controlling terminal; `(process, master fd)`."""
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)

        def take_terminal():
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        proc = subprocess.Popen(
            [sys.executable, "-m", "agent_tools.delivery.verify_slot", "run", "--", *argv],
            env=self.env(), cwd=self.worktree("alpha"), stdin=slave, stderr=subprocess.PIPE,
            text=True, preexec_fn=take_terminal)
        self.procs.append(proc)
        os.close(slave)
        return proc, master

    def test_a_short_command_started_with_build_takes_no_build_slot_while_every_slot_is_held_and_a_long_one_does(self):
        self.declare_short("lint", build_slots=1)
        ready = Path(self.home) / "holder-ready"
        holder = subprocess.Popen([sys.executable, str(BUILD_HOLDER), "1", str(ready)], env=self.env())
        self.procs.append(holder)
        self.assertTrue(wait_for(ready))
        self.release("lint")
        alpha = self.worktree("alpha")
        code, err = self.finish(self.start("lint", "--build", "--wait-limit", "1", argv=self.short("lint"),
                                           cwd=alpha), timeout=15)
        self.assertEqual(code, 0, err)
        self.assertTrue(self.mark("lint", "start").exists())
        self.release("suite")
        code, err = self.finish(self.start("suite", "--build", "--wait-limit", "1", cwd=alpha),
                                timeout=15)
        self.assertEqual(code, verify_slot.NO_SLOT_EXIT, err)
        self.assertFalse(self.mark("suite", "start").exists())

    def test_a_short_command_of_a_repository_that_holds_its_slot_starts_at_once(self):
        self.declare_short("lint", verify_slots=1)
        one = self.repository("alpha-one", "git@github.com:example/alpha.git")
        two = self.repository("alpha-two", "https://github.com/Example/alpha")
        suite = self.start("suite", cwd=one)
        self.assertTrue(wait_for(self.mark("suite", "start")))
        self.release("lint")
        lint = self.start("lint", argv=self.short("lint"), cwd=two)
        code, err = self.finish(lint, timeout=15)
        self.assertEqual(code, 0, err)
        for line in (WAITING_LINE.format(count=1), SAME_REPOSITORY_LINE, QUEUED_LINE):
            self.assertNotIn(line, err.splitlines())
        self.assertTrue(self.mark("lint", "start").exists())
        self.assertTrue(self.mark("lint", "end").exists())
        self.assertFalse(self.mark("suite", "end").exists())
        holders = verify_queue.read_holders(self.slots)
        self.assertEqual([holder.repository for holder in holders], ["example/alpha"])
        self.release("suite")
        self.assertEqual(self.finish(suite)[0], 0)
        history = self.history()
        self.assertEqual(len(history), 2)
        self.assertEqual({entry["lane"] for entry in history}, {"long", "short"})
        short = next(entry for entry in history if entry["lane"] == "short")
        self.assertIsInstance(short["held_seconds"], float)
        self.assertLess(short["waited_seconds"], 1.0)

    def test_a_long_command_of_that_repository_still_waits_its_turn(self):
        self.declare_short("lint", verify_slots=2)
        one = self.worktree("alpha-one")
        two = self.worktree("alpha-two")
        suite = self.start("suite", cwd=one)
        self.assertTrue(wait_for(self.mark("suite", "start")))
        other = self.start("other", cwd=two)
        read_until(other, lambda line: line == SAME_REPOSITORY_LINE)
        time.sleep(1.5)
        self.assertFalse(self.mark("other", "start").exists())
        self.release("suite")
        self.assertEqual(self.finish(suite)[0], 0)
        self.assertTrue(wait_for(self.mark("other", "start")))
        self.release("other")
        self.assertEqual(self.finish(other)[0], 0)
        lanes = {entry["command"]: entry["lane"] for entry in self.history()}
        self.assertEqual(set(lanes.values()), {"long"})

    def test_a_second_short_waiter_of_one_repository_is_admitted_beside_the_first(self):
        self.slots.mkdir()
        tickets = []
        self.addCleanup(lambda: [os.close(ticket.descriptor) for ticket in tickets])
        now = time.time()
        first = verify_queue.join(self.slots, "k1", False, "example/alpha", now,
                                  lane=verify_queue.SHORT_LANE)
        second = verify_queue.join(self.slots, "k2", False, "example/alpha", now,
                                   lane=verify_queue.SHORT_LANE)
        tickets.extend([first, second])
        result = verify_slot._decide(self.slots, 2, False, "example/alpha", "k2", "just lint",
                                     second, 1, lane=verify_queue.SHORT_LANE)
        self.assertIsNone(result[2])
        self.assertIsNone(result[1])

    def test_the_declared_argv_in_an_undeclared_repository_takes_the_long_lane(self):
        self.declare_short("lint", verify_slots=1)
        holder = self.start("l1", cwd=self.worktree("beta-one", "beta"))
        self.assertTrue(wait_for(self.mark("l1", "start")))
        self.release("lint")
        lint = self.start("lint", argv=self.short("lint"), cwd=self.worktree("beta-two", "beta"))
        read_until(lint, lambda line: line == SAME_REPOSITORY_LINE)
        time.sleep(1.5)
        self.assertFalse(self.mark("lint", "start").exists())
        self.release("l1")
        self.assertEqual((self.finish(holder)[0], self.finish(lint)[0]), (0, 0))

    def test_short_waiters_are_served_in_arrival_order_with_live_ones_first(self):
        self.declare_short("s1", "s2", "s3", "s4", slots=1)
        first = self.start("s1", argv=self.short("s1"), cwd=self.worktree("alpha-1"))
        self.assertTrue(wait_for(self.mark("s1", "start")))
        second = self.start("s2", argv=self.short("s2"), cwd=self.worktree("alpha-2"))
        self.assertEqual(read_place(second)[0], 1)
        third = self.start("s3", argv=self.short("s3"), cwd=self.worktree("alpha-3"))
        self.assertEqual(read_place(third)[0], 2)
        fourth = self.start("s4", "--live", argv=self.short("s4"), cwd=self.worktree("alpha-4"))
        read_until(fourth, is_place(1))
        for name in ("s2", "s3", "s4", "s1"):
            self.release(name)
        for proc in (first, second, third, fourth):
            self.assertEqual(self.finish(proc)[0], 0)
        started = {name: float(self.mark(name, "start").read_text()) for name in ("s2", "s3", "s4")}
        self.assertLess(started["s4"], started["s2"])
        self.assertLess(started["s2"], started["s3"])

    def test_a_short_waiter_takes_no_place_in_the_long_lanes_line(self):
        self.declare_short("s1", "s2", slots=1, verify_slots=1)
        long_holder = self.start("l1", cwd=self.worktree("beta", "beta"))
        self.assertTrue(wait_for(self.mark("l1", "start")))
        long_waiter = self.start("l2", cwd=self.worktree("gamma", "gamma"))
        place, holders, _ = read_place(long_waiter)
        self.assertEqual(place, 1)
        self.assertIn("example/beta", holders)
        self.assertNotIn("example/alpha", holders)
        short_holder = self.start("s1", argv=self.short("s1"), cwd=self.worktree("alpha-1"))
        self.assertTrue(wait_for(self.mark("s1", "start")))
        short_waiter = self.start("s2", argv=self.short("s2"), cwd=self.worktree("alpha-2"))
        place, holders, _ = read_place(short_waiter)
        self.assertEqual(place, 1)
        self.assertIn("example/alpha", holders)
        self.assertNotIn("example/beta", holders)
        self.release("l1")
        self.release("l2")
        lines = read_until(long_waiter, WAITED_PATTERN.match)
        self.assertLessEqual(set(places("\n".join(lines))), {1})
        for name in ("s1", "s2"):
            self.release(name)
        for proc in (long_holder, long_waiter, short_holder, short_waiter):
            self.assertEqual(self.finish(proc)[0], 0)

    def test_a_live_short_waiter_holds_back_no_ordinary_long_run(self):
        self.declare_short("s1", "s2", verify_slots=2)
        holder = self.start("s1", argv=self.short("s1"), cwd=self.worktree("alpha-1"))
        self.assertTrue(wait_for(self.mark("s1", "start")))
        waiter = self.start("s2", "--live", argv=self.short("s2"), cwd=self.worktree("alpha-2"))
        read_place(waiter)
        self.release("g")
        ordinary = self.start("g", cwd=self.worktree("gamma", "gamma"))
        self.assertTrue(wait_for(self.mark("g", "start"), 5))
        code, err = self.finish(ordinary, timeout=15)
        self.assertEqual(code, 0, err)
        self.assertNotIn(DEFERRING_LINE, err.splitlines())
        self.release("s1")
        self.release("s2")
        self.assertEqual((self.finish(holder)[0], self.finish(waiter)[0]), (0, 0))

    def test_a_short_run_does_not_defer_to_a_live_long_waiter(self):
        self.declare_short("lint", verify_slots=1)
        holder = self.start("l1", cwd=self.worktree("beta", "beta"))
        self.assertTrue(wait_for(self.mark("l1", "start")))
        waiter = self.start("l2", "--live", cwd=self.worktree("gamma", "gamma"))
        read_place(waiter)
        self.release("lint")
        lint = self.start("lint", argv=self.short("lint"), cwd=self.worktree("alpha"))
        code, err = self.finish(lint, timeout=15)
        self.assertEqual(code, 0, err)
        self.assertNotIn(DEFERRING_LINE, err.splitlines())
        self.release("l1")
        self.release("l2")
        self.assertEqual((self.finish(holder)[0], self.finish(waiter)[0]), (0, 0))

    def test_a_short_command_past_its_bound_is_ended_and_reported(self):
        self.declare_short("lint", bound=1)
        alpha = self.worktree("alpha")
        begin = time.monotonic()
        code, err = self.finish(self.start("lint", argv=self.short("lint"), cwd=alpha), timeout=20)
        elapsed = time.monotonic() - begin
        self.assertEqual(code, verify_slot.BOUND_EXIT, err)
        self.assertEqual(err.splitlines().count(verify_slot.SHORT_BOUND_LINE.format(bound=1)), 1)
        self.assertLess(elapsed, 1 + verify_slot.SHORT_GRACE_SECONDS + 3)
        self.assertTrue(is_dead(int(self.mark("lint", "pid").read_text())))
        self.assertFalse(self.mark("lint", "end").exists())
        (line,) = self.history()
        self.assertEqual((line["lane"], line["exit"]), ("short", 124))
        self.assertGreaterEqual(line["held_seconds"], 1.0)
        self.assertEqual(verify_queue.read_holders(self.slots, verify_queue.SHORT_LANE), [])

    def test_the_report_of_a_short_command_ended_at_its_bound_names_the_bound_and_its_own_124_does_not(self):
        own = [*self.short("own"), "124"]
        self.declare(verify_short_lane={
            "slots": 1, "bound_seconds": 1, "commands": {"example/alpha": [self.short("lint"), own]}})
        alpha = self.worktree("alpha")
        report = self.marks / "bound-report.json"
        code, err = self.finish(
            self.start("lint", "--report", str(report), argv=self.short("lint"), cwd=alpha), timeout=20)
        self.assertEqual(code, verify_slot.BOUND_EXIT, err)
        self.assertEqual(json.loads(report.read_text())["bound_seconds"], 1)
        self.release("own")
        report = self.marks / "own-report.json"
        code, err = self.finish(
            self.start("own", "--report", str(report), argv=own, cwd=alpha), timeout=20)
        self.assertEqual(code, verify_slot.BOUND_EXIT, err)
        self.assertNotIn("bound_seconds", json.loads(report.read_text()))

    def test_a_short_command_with_its_own_bound_is_ended_at_that_bound_not_the_lane_bound(self):
        self.declare(verify_short_lane={
            "slots": 1, "bound_seconds": 30,
            "commands": {"example/alpha": [{"argv": self.short("lint"), "bound_seconds": 1}]}})
        code, err = self.finish(
            self.start("lint", argv=self.short("lint"), cwd=self.worktree("alpha")), timeout=20)
        self.assertEqual(code, verify_slot.BOUND_EXIT, err)
        self.assertEqual(err.splitlines().count(verify_slot.SHORT_BOUND_LINE.format(bound=1)), 1)
        self.assertFalse(self.mark("lint", "end").exists())

    def test_a_short_command_with_a_longer_own_bound_outlives_the_lane_bound(self):
        self.declare(verify_short_lane={
            "slots": 1, "bound_seconds": 1,
            "commands": {"example/alpha": [{"argv": self.short("lint"), "bound_seconds": 30}]}})
        proc = self.start("lint", argv=self.short("lint"), cwd=self.worktree("alpha"))
        self.assertTrue(wait_for(self.mark("lint", "start")))
        time.sleep(2.5)
        self.release("lint")
        code, err = self.finish(proc)
        self.assertEqual(code, 0, err)
        self.assertNotIn(verify_slot.SHORT_BOUND_LINE.format(bound=1), err.splitlines())

    def test_a_short_command_with_a_longer_own_bound_is_still_ended_at_that_bound(self):
        self.declare(verify_slots=1, verify_short_lane={
            "slots": 1, "bound_seconds": 1,
            "commands": {"example/alpha": [{"argv": self.short("lint"), "bound_seconds": 2}]}})
        suite = self.start("suite", cwd=self.worktree("alpha-one"))
        self.assertTrue(wait_for(self.mark("suite", "start")))
        code, err = self.finish(
            self.start("lint", argv=self.short("lint"), cwd=self.worktree("alpha-two")), timeout=20)
        self.assertTrue(self.mark("lint", "start").exists())
        self.assertEqual([holder.repository for holder in verify_queue.read_holders(self.slots)],
                         ["example/alpha"])
        self.assertEqual(code, verify_slot.BOUND_EXIT, err)
        lines = err.splitlines()
        self.assertEqual(lines.count(verify_slot.SHORT_BOUND_LINE.format(bound=2)), 1)
        self.assertNotIn(verify_slot.SHORT_BOUND_LINE.format(bound=1), lines)
        self.assertFalse(self.mark("lint", "end").exists())
        self.assertTrue(is_dead(int(self.mark("lint", "pid").read_text())))
        self.release("suite")
        self.assertEqual(self.finish(suite)[0], 0)
        short = next(entry for entry in self.history() if entry["lane"] == "short")
        self.assertEqual(short["exit"], 124)
        self.assertGreaterEqual(short["held_seconds"], 2.0)

    def test_a_descendant_that_ignores_sigterm_is_killed_before_the_next_short_command_takes_the_slot(self):
        pair_argv = [sys.executable, "-c", PAIR, str(self.marks)]
        self.declare(verify_short_lane={
            "slots": 1, "bound_seconds": 1,
            "commands": {"example/alpha": [pair_argv, self.short("lint")]}})
        alpha = self.worktree("alpha")
        self.release("lint")
        grace = verify_slot.SHORT_GRACE_SECONDS
        begin = time.monotonic()
        pair = self.start("pair", argv=pair_argv, cwd=alpha)
        self.assertTrue(wait_for(self.mark("grandchild", "pid")))
        lint = self.start("lint", argv=self.short("lint"), cwd=alpha)
        self.assertTrue(wait_for(self.mark("lint", "start"), 1 + grace + 5))
        grandchild_alive = process_alive(int(self.mark("grandchild", "pid").read_text()))
        self.assertFalse(grandchild_alive)
        code, err = self.finish(pair)
        self.assertEqual(code, verify_slot.BOUND_EXIT, err)
        self.assertGreaterEqual(time.monotonic() - begin, 1 + grace - 0.5)
        self.assertEqual(self.finish(lint)[0], 0)
        self.assertFalse(process_alive(int(self.mark("pair", "pid").read_text())))

    def test_a_short_command_past_its_bound_is_ended_though_the_caller_closed_its_stderr(self):
        self.declare_short("lint", bound=1)
        proc = self.start("lint", argv=self.short("lint"), cwd=self.worktree("alpha"))
        self.assertTrue(wait_for(self.mark("lint", "start")))
        pid = int(self.mark("lint", "pid").read_text())
        proc.stderr.close()
        self.assertEqual(proc.wait(timeout=20), verify_slot.BOUND_EXIT)
        self.assertTrue(is_dead(pid, timeout=0.5))
        self.assertEqual(verify_queue.read_holders(self.slots, verify_queue.SHORT_LANE), [])

    def test_a_signalled_short_run_holds_its_slot_until_a_descendant_that_ignores_sigterm_is_gone(self):
        pair_argv = [sys.executable, "-c", PAIR, str(self.marks)]
        self.declare(verify_short_lane={
            "slots": 1, "bound_seconds": 30, "commands": {"example/alpha": [pair_argv]}})
        proc = self.start("pair", argv=pair_argv, cwd=self.worktree("alpha"))
        self.assertTrue(wait_for(self.mark("pair", "pid")))
        grandchild = int(self.mark("grandchild", "pid").read_text())
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.finish(proc)[0], 143)
        self.assertFalse(process_alive(grandchild))
        self.assertFalse(process_alive(int(self.mark("pair", "pid").read_text())))
        self.assertEqual(verify_queue.read_holders(self.slots, verify_queue.SHORT_LANE), [])

    def test_a_short_command_keeps_the_terminal_foreground_of_an_interactive_run(self):
        tty_argv = [sys.executable, "-c", TTY_CHILD, str(self.marks)]
        self.declare(verify_short_lane={
            "slots": 1, "bound_seconds": 30, "commands": {"example/alpha": [tty_argv]}})
        proc, _ = self.interactive(tty_argv)
        code, err = self.finish(proc, timeout=15)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.mark("tty", "foreground").read_text(), "True True")

    def test_a_terminal_interrupt_of_an_interactive_short_run_holds_its_slot_until_a_deaf_descendant_is_gone(self):
        pair_argv = [sys.executable, "-c", PAIR_DEAF_TO_INTERRUPT, str(self.marks)]
        self.declare(verify_short_lane={
            "slots": 1, "bound_seconds": 30, "commands": {"example/alpha": [pair_argv]}})
        proc, master = self.interactive(pair_argv)
        self.assertTrue(wait_for(self.mark("pair", "pid")))
        grandchild = int(self.mark("grandchild", "pid").read_text())
        self.addCleanup(lambda: process_alive(grandchild) and os.kill(grandchild, signal.SIGKILL))
        os.write(master, b"\x03")  # the terminal sends it to the foreground group, the command's alone
        code, err = self.finish(proc, timeout=20)
        self.assertEqual(code, 130, err)
        self.assertFalse(process_alive(grandchild))
        self.assertFalse(process_alive(int(self.mark("pair", "pid").read_text())))
        self.assertEqual(verify_queue.read_holders(self.slots, verify_queue.SHORT_LANE), [])

    def test_a_short_bound_too_large_for_a_timer_is_a_setup_error_and_nothing_runs(self):
        self.declare_short("lint", bound=10 ** 310)
        code, err = self.finish(
            self.start("lint", argv=self.short("lint"), cwd=self.worktree("alpha")), timeout=15)
        self.assertEqual(code, verify_slot.USAGE_EXIT, err)
        self.assertFalse(self.mark("lint", "start").exists())

    def test_a_long_command_is_never_ended_at_the_short_bound(self):
        self.declare_short("lint", bound=1)
        proc = self.start("suite", cwd=self.worktree("alpha"))
        self.assertTrue(wait_for(self.mark("suite", "start")))
        time.sleep(2.5)
        self.release("suite")
        code, err = self.finish(proc)
        self.assertEqual(code, 0, err)
        self.assertNotIn(verify_slot.SHORT_BOUND_LINE.format(bound=1), err.splitlines())

    def test_a_terminated_short_run_ends_its_command_group_and_frees_the_short_slot(self):
        self.declare_short("lint", bound=30)
        alpha = self.worktree("alpha")
        proc = self.start("lint", argv=self.short("lint"), cwd=alpha)
        self.assertTrue(wait_for(self.mark("lint", "start")))
        pid = int(self.mark("lint", "pid").read_text())
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.finish(proc)[0], 143)
        self.assertTrue(is_dead(pid))
        self.release("lint")
        again = self.start("lint", argv=self.short("lint"), cwd=alpha)
        self.assertEqual(self.finish(again, timeout=10)[0], 0)

    def test_a_line_with_an_unknown_lane_is_skipped_and_one_without_a_lane_is_read(self):
        started = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        record = {"command": "just lint", "exit": 0, "held_seconds": 2, "repository": "example/alpha",
                  "started": started, "waited_seconds": 1}
        readable = [record, {**record, "lane": "short"}]
        template = json.dumps({**record, "lane": "@"}, separators=(",", ":"))
        raw = [template.replace('"@"', bad) for bad in ('"medium"', "1", "null")]
        self.slots.mkdir()
        lines = [json.dumps(item, separators=(",", ":")) for item in readable] + raw
        (self.slots / "history.jsonl").write_text("".join(line + "\n" for line in lines))
        result = subprocess.run(
            [sys.executable, "-m", "agent_tools.delivery.verify_slot", "report", "--hours", "100000"],
            env=self.env(), cwd=self.home, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("example/alpha runner=verify-slot runs=2 "), result.stdout)
        self.assertIn(REPORT_SKIPPED_LINE.format(count=3, path=self.slots / "history.jsonl"),
                      result.stderr.splitlines())


NOTING_CHILD = """
import fcntl, sys, time
from agent_tools.delivery import bound_doing
mode, path = sys.argv[1], sys.argv[2]
bound_doing.note("member", "fixture-member", "running")
if mode == "lock":
    bound_doing.note("lock", path, "waiting")
    with open(path) as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
else:
    bound_doing.note("build", "fixture#build", "running")
    for line in ("first line", "last words before the stall"):
        print(line, file=sys.stderr, flush=True)
    time.sleep(60)
"""


# A machine reader whose counters grow on each call, standing in for `VERIFY_SLOT_MACHINE`.
GROWING_MACHINE = """#!{python}
import json, sys
path = {counter!r}
try:
    with open(path) as handle:
        calls = int(handle.read() or 0)
except FileNotFoundError:
    calls = 0
with open(path, "w") as handle:
    handle.write(str(calls + 1))
print(json.dumps({{"load_1min": 2.5, "read_bytes": 1000 + calls * 8000000, "written_bytes": 2000 + calls * 20000000}}))
"""


class DoingTest(SlotHarness, unittest.TestCase):
    def ended_at_its_bound(self, argv, cwd):
        report = self.marks / "doing-report.json"
        proc = self.start("noting", "--report", str(report), argv=argv, cwd=cwd)
        code, err = self.finish(proc, timeout=20)
        self.assertEqual(code, verify_slot.BOUND_EXIT, err)
        lines = err.splitlines()
        (bound,) = [at for at, line in enumerate(lines) if "ran past its 1s bound" in line]
        self.before = lines[:bound]
        return lines[bound + 1:], json.loads(report.read_text())

    def test_a_command_ended_at_its_bound_names_its_member_and_the_lock_it_waited_on_or_the_build_it_ran(self):
        lock = Path(self.home) / "fixture.lock"
        lock.write_text("")
        waits, builds = ([sys.executable, "-c", NOTING_CHILD, mode, str(lock)] for mode in ("lock", "build"))
        quick = [sys.executable, "-c", "import sys; open(sys.argv[1] + '/built', 'w').close()", str(self.marks)]
        self.declare(build_slots=1, verify_short_lane={
            "slots": 1, "bound_seconds": 1, "commands": {"example/alpha": [waits, {"argv": builds, "prepare": quick}]}})
        alpha = self.repository("alpha", "git@github.com:example/alpha.git")
        machine = Path(self.home) / "machine"
        machine.write_text(GROWING_MACHINE.format(python=sys.executable, counter=str(Path(self.home) / "machine-calls")))
        machine.chmod(0o755)
        build_directory = Path(self.home) / "build-slots"
        build_directory.mkdir()
        slot = os.open(build_directory / slot_ancestry.SLOT_FILE.format(index=0), os.O_RDWR | os.O_CREAT, 0o666)
        self.addCleanup(os.close, slot)
        fcntl.flock(slot, fcntl.LOCK_EX)
        build_slot._write(slot, build_slot._claim_bytes(build_slot.Claim("example/beta just build", 1, time.time())))
        marker = build_slot._hold_activation(build_directory)
        self.addCleanup(os.close, marker)
        with mock.patch.dict(os.environ, {"VERIFY_SLOT_MACHINE": str(machine)}), open(lock) as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            after, report = self.ended_at_its_bound(waits, alpha)
        self.assertTrue(after[0].startswith("verify-slot:"), after)
        self.assertIn("fixture-member", after[0])
        self.assertIn(str(lock), after[0])
        self.assertEqual(report["doing"], {"member": "fixture-member", "lock": str(lock), "build": None})
        with mock.patch.dict(os.environ, {"VERIFY_SLOT_MACHINE": str(machine)}):
            after, report = self.ended_at_its_bound(builds, alpha)
        self.assertIn("fixture-member", after[0])
        self.assertIn("fixture#build", after[0])
        self.assertEqual(report["doing"], {"member": "fixture-member", "lock": None, "build": "fixture#build"})
        self.assertEqual(self.before[-2:], ["first line", "last words before the stall"],
                         "the caller's stderr lacks the child's lines before the bound line")
        self.assertEqual(list(self.slots.glob("*doing*")), [])
        killed_waits, killed_builds = self.history()
        doing_keys = ("member", "lock", "build", "last_output")
        self.assertEqual({key: value for key, value in killed_builds.get("at_bound", {}).items() if key in doing_keys},
                         {"member": "fixture-member", "lock": None, "build": "fixture#build",
                          "last_output": "last words before the stall"}, "the builds line lacks its at_bound")
        self.assertEqual(killed_builds["at_bound"]["seconds"], 1)
        self.assertEqual({key: value for key, value in killed_waits.get("at_bound", {}).items() if key in doing_keys},
                         {"member": "fixture-member", "lock": str(lock), "build": None, "last_output": None},
                         "the waits line lacks its at_bound")
        self.assertEqual(report["at_bound"], killed_builds["at_bound"])
        self.assertTrue((self.marks / "built").exists())
        self.assertIn("prepare_seconds", killed_builds, "the killed run's history line lacks its prepare")
        self.assertIsInstance(killed_builds["prepare_seconds"], float)
        self.assertLessEqual(killed_builds["prepare_started"], killed_builds["started"])
        self.assertEqual(killed_builds["exit"], verify_slot.BOUND_EXIT)
        self.assertNotIn("prepare_seconds", killed_waits)
        self.assertNotIn("prepare_started", killed_waits)
        state = killed_builds["at_bound"]
        self.assertEqual(state.get("load_1min"), 2.5, "the builds line lacks the machine's load at the bound")
        self.assertGreater(state.get("disk_read_bytes_per_second") or 0, 0, "the machine's read rate is missing")
        self.assertGreater(state.get("disk_write_bytes_per_second") or 0, 0, "the machine's write rate is missing")
        held_slots = state.get("held_slots") or []
        self.assertIn({"slot": "build", "kind": "example/beta just build"}, held_slots, "the held build slot is missing")
        self.assertIn({"slot": "verify-short", "kind": killed_builds["kind"]}, held_slots,
                      "the run's own verify slot is missing or lacks its kind")
        self.assertTrue(killed_builds["kind"])
        self.assertIs(state.get("switch_on"), True, "the switch-on marker is not seen")


PREPARED_COMMAND = """
import os, sys
marks = sys.argv[1]
open(os.path.join(marks, "command.ran"), "w").close()
ok = os.path.exists(os.path.join(marks, "prepared")) and os.environ.get("VERIFY_SLOT_BOUND_SECONDS") == "1"
sys.exit(0 if ok else 9)
"""
SLOW_PREPARE = "import sys, time; time.sleep(2); open(sys.argv[1] + '/prepared', 'w').close()"


class PrepareTest(SlotHarness, unittest.TestCase):
    def test_a_declared_prepare_runs_before_the_bound_and_a_failed_one_stops_the_command(self):
        command = [sys.executable, "-c", PREPARED_COMMAND, str(self.marks)]
        slow = [sys.executable, "-c", SLOW_PREPARE, str(self.marks)]
        failing = [sys.executable, "-c", "import sys; sys.exit(3)"]
        stopped = [*command, "stopped"]
        self.declare(verify_short_lane={"slots": 1, "bound_seconds": 1, "commands": {"example/alpha": [
            {"argv": command, "prepare": slow}, {"argv": stopped, "prepare": failing}]}})
        alpha = self.repository("alpha", "git@github.com:example/alpha.git")
        code, err = self.finish(self.start("prepared", argv=command, cwd=alpha), timeout=20)
        self.assertEqual(code, 0, err)
        self.assertTrue((self.marks / "prepared").exists())
        (self.marks / "command.ran").unlink()
        code, err = self.finish(self.start("stopped", argv=stopped, cwd=alpha), timeout=20)
        self.assertEqual(code, 3, err)
        self.assertIn(verify_slot.PREPARE_FAILED_LINE.format(argv=shlex.join(failing), code=3), err.splitlines())
        self.assertFalse((self.marks / "command.ran").exists())

    def test_a_prepare_run_time_is_not_the_commands_wait(self):
        command = [sys.executable, "-c", PREPARED_COMMAND, str(self.marks)]
        slow = [sys.executable, "-c", SLOW_PREPARE, str(self.marks)]
        plain = [sys.executable, "-c", "pass"]
        self.declare(verify_short_lane={"slots": 1, "bound_seconds": 1, "commands": {"example/alpha": [
            {"argv": command, "prepare": slow}, plain]}})
        alpha = self.repository("alpha", "git@github.com:example/alpha.git")
        report = self.marks / "prepare-report.json"
        code, err = self.finish(self.start("prepared", "--report", str(report), argv=command, cwd=alpha), timeout=20)
        self.assertEqual(code, 0, err)
        self.assertLess(json.loads(report.read_text())["waited_seconds"], 1.0)  # the prepare took 2 s
        code, err = self.finish(self.start("plain", argv=plain, cwd=alpha), timeout=20)
        self.assertEqual(code, 0, err)
        prepared, unprepared = self.history()
        self.assertGreaterEqual(prepared["prepare_seconds"], 2.0)
        self.assertLessEqual(prepared["prepare_started"], prepared["started"])
        # The entry keys before the prepare fields (verify_history's docstring): a passing run gains only these two.
        before = {"ci", "command", "command_digest", "ended_micros", "exit", "head", "held_seconds", "kind", "lane",
                  "owner", "place", "repository", "started", "started_micros", "tree", "tree_peak_at",
                  "tree_peak_bytes", "tree_peak_outer", "waited_seconds"}
        self.assertEqual(set(prepared), before | {"prepare_started", "prepare_seconds"})
        self.assertEqual(set(unprepared), before)


ALTERNATING_CHILD = """
import sys
for number in range(1500):
    sys.stdout.write(f"out {number}\\n")
    sys.stdout.flush()
    sys.stderr.write(f"err {number}\\n")
    sys.stderr.flush()
sys.stdout.write("out unfinished")
sys.stderr.write("err unfinished")
"""


class RelayTest(SlotHarness, unittest.TestCase):
    """A command that passes within its bound gives its caller all its output, through the relay (issue 2716)."""

    def run_passing(self, **streams):
        """Run ALTERNATING_CHILD as a short command with the given stdout and stderr; its child lines, per stream."""
        argv = [sys.executable, "-c", ALTERNATING_CHILD]
        self.declare(verify_short_lane={"slots": 1, "bound_seconds": 30, "commands": {"example/alpha": [argv]}})
        alpha = self.repository("alpha", "git@github.com:example/alpha.git")
        proc = subprocess.Popen(
            [sys.executable, "-m", "agent_tools.delivery.verify_slot", "run", "--", *argv],
            env=self.env(), cwd=alpha, text=True, **streams)
        self.procs.append(proc)
        out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 0, err)
        mine = lambda text: [line for line in (text or "").split("\n") if not line.startswith("verify-slot:")]
        return mine(out), mine(err)

    def test_a_passing_command_gives_its_caller_all_its_stdout_and_stderr_complete(self):
        out, err = self.run_passing(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(out, [*(f"out {number}" for number in range(1500)), "out unfinished"])
        self.assertEqual(err, [*(f"err {number}" for number in range(1500)), "err unfinished"])

    def test_a_caller_that_merged_the_streams_gets_them_in_the_order_the_command_wrote_them(self):
        merged, _ = self.run_passing(stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        expected = [line for number in range(1500) for line in (f"out {number}", f"err {number}")]
        self.assertEqual(merged, expected + ["out unfinishederr unfinished"])

    def declared(self, argv, bound=30):
        self.declare(verify_short_lane={"slots": 1, "bound_seconds": bound, "commands": {"example/alpha": [argv]}})
        return self.repository("alpha", "git@github.com:example/alpha.git")

    def test_a_passing_command_that_leaves_a_member_holding_its_output_is_not_waited_for_and_keeps_that_output(self):
        go = self.marks / "go"
        self.addCleanup(go.touch)  # the background member ends with the test
        script = f"(while [ ! -e {shlex.quote(str(go))} ]; do sleep 0.05; done; echo late; echo late-err >&2) & echo first"
        argv = ["sh", "-c", script]
        alpha = self.declared(argv)
        # The run's relay waits up to a minute for a pipe to close, so a run that waits for the member's pipe is seen at once.
        runner = ("import sys; from agent_tools.delivery import output_tail, verify_slot; "
                  "output_tail.JOIN_SECONDS = 60.0; sys.exit(verify_slot.main(sys.argv[1:]))")
        proc = subprocess.Popen([sys.executable, "-c", runner, "run", "--", *argv], env=self.env(), cwd=alpha,
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.procs.append(proc)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.stderr.close)
        self.assertEqual(proc.stdout.readline(), "first\n")
        self.assertEqual(proc.wait(timeout=15), 0, "the run waited for the background member's pipe")
        go.touch()
        self.assertEqual(proc.stdout.read(), "late\n", "the member's later stdout was cut off")
        self.assertIn("late-err\n", proc.stderr.read(), "the member's later stderr was cut off")

    def test_a_caller_whose_reader_has_gone_ends_the_command_as_a_write_to_it_would_have(self):
        argv = ["sh", "-c", "while :; do echo line; sleep 0.05; done"]
        alpha = self.declared(argv, bound=20)
        proc = subprocess.Popen([sys.executable, "-m", "agent_tools.delivery.verify_slot", "run", "--", *argv],
                                env=self.env(), cwd=alpha, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.procs.append(proc)
        proc.stdout.close()  # the reader of `verify-slot run ... | head -1` is gone
        self.assertEqual(proc.wait(timeout=15), 128 + signal.SIGPIPE)


class HistoryRedactionTest(unittest.TestCase):
    """The history file is readable by every account, so a credential in the last output line is not stored (issue 2716)."""

    def test_the_last_output_line_is_stored_with_its_credentials_redacted(self):
        started = datetime(2026, 1, 1, tzinfo=timezone.utc)
        lines = {"curl --token s3cret-one https://x.invalid": "curl --token <redacted> https://x.invalid",
                 "GITHUB_TOKEN=s3cret-two build": "GITHUB_TOKEN=<redacted> build",
                 "clone https://bot:s3cret-three@host.invalid/r.git": "clone https://bot:<redacted>@host.invalid/r.git",
                 "compiling unit 4 of 9": "compiling unit 4 of 9"}
        for last, stored in lines.items():
            line = verify_history.entry("example/alpha", ["just", "check"], started, 0.0, 1.0, 124, None,
                                        at_bound={"seconds": 1, "last_output": last})
            self.assertEqual(line["at_bound"]["last_output"], stored)
        line = verify_history.entry("example/alpha", ["just", "check"], started, 0.0, 1.0, 124, None,
                                    at_bound={"seconds": 1, "last_output": None})
        self.assertIsNone(line["at_bound"]["last_output"])


class _OffsetClock:
    """Stands in for `time` inside verify_slot: the real clock plus an offset the test advances."""

    def __init__(self):
        self.offset = 0.0

    def monotonic(self):
        return time.monotonic() + self.offset

    def __getattr__(self, name):
        return getattr(time, name)


class _NeverFinishing:
    """A child that outlasts every bound: its wait spends the whole timeout on the offset clock."""

    def __init__(self, real, clock):
        self.real = real
        self.clock = clock

    def wait(self, timeout=None):
        self.clock.offset += timeout
        raise subprocess.TimeoutExpired(self.real.args, timeout)

    def __getattr__(self, name):
        return getattr(self.real, name)


class DeclaredBoundTest(SlotHarness, unittest.TestCase):
    def test_eleven_m5s_lint_and_conformance_bounds_reach_the_verified_tree_timeout_record(self):
        declaration = REPO_ROOT / "home/common/agent-skills/host-declarations/eleven-m5.json"
        installed = Path(self.home) / ".agents/share/host-declaration.json"
        installed.parent.mkdir(parents=True, exist_ok=True)
        installed.write_bytes(declaration.read_bytes())
        repo = self.repository("nix-config", "git@github.com:fagenorn/nix-config.git")
        bin_dir = Path(self.home) / "bin"
        bin_dir.mkdir()
        just = bin_dir / "just"
        # The declared prepares (`just lint-tools`, `just conformance-tools`) end at once; only the bounded command outlasts its bound.
        just.write_text('#!/bin/sh\ncase "$1" in *-tools) exit 0 ;; esac\nexec sleep 60\n')
        just.chmod(0o755)
        original = os.getcwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, original)
        seen = []
        clock = _OffsetClock()
        real_wait_bounded = verify_slot._wait_bounded

        def waited(child, bound, run):
            # The real wait loop, on a clock the child's wait advances: a child that outlasts the bound
            # never finishes, and the clock reads how long the loop let it run before ending its group.
            return real_wait_bounded(_NeverFinishing(child, clock), bound, run)

        def ended(child, bound, run):
            seen.append((bound, clock.offset))
            return real_end_group(child.real, bound, run)

        real_end_group = verify_slot._end_group

        def stub(argv, cwd, report, selection, base=None, members=None):
            Path(report).write_text(written)
            return code, "building\n"

        environment = {
            "HOME": self.home, SLOT_DIR_ENV: str(self.slots),
            "VERIFY_SLOT_FOOTPRINT": str(Path(self.home) / "no-footprint"),
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
        with mock.patch.dict(os.environ, environment), \
                mock.patch.object(verify_slot, "_owns_terminal", return_value=False), \
                mock.patch("sys.stderr", StringIO()), \
                mock.patch.object(verify_slot, "time", clock), \
                mock.patch.object(verify_slot, "_end_group", ended), \
                mock.patch.object(verify_slot, "_wait_bounded", waited):
            for argv, bound in [(["just", "lint"], 30), (["just", "conformance"], 90)]:
                with self.subTest(argv=argv):
                    seen.clear()
                    clock.offset = 0.0
                    report = Path(self.home) / f"{argv[1]}-report.json"
                    code = verify_slot.run_command(list(argv), 60, report=str(report))
                    written = report.read_text()
                    with mock.patch.object(verified_tree, "_slotted", stub):
                        result = verified_tree._run_command(
                            argv[1], {"argv": list(argv), "cwd": str(repo), "env": []}, [], repo)

                    (reported, let_run), = seen
                    self.assertEqual(reported, bound)
                    self.assertAlmostEqual(let_run, bound, delta=1)
                    self.assertEqual(code, verify_slot.BOUND_EXIT)
                    entry = json.loads(written)
                    self.assertEqual((entry["lane"], entry["bound_seconds"]), ("short", bound))
                    self.assertEqual((result["status"], result["bound_seconds"]), ("fail", bound))
                    self.assertEqual(result["elapsed_seconds"], round(entry["held_seconds"], 1))
                    self.assertNotIn("exit", result)
                    self.assertEqual(
                        result["summary"].splitlines()[0],
                        f"timed out after {result['elapsed_seconds']} s (bound {bound} s)")


if __name__ == "__main__":
    unittest.main()
