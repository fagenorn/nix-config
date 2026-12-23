"""The eleven-m5 memory floor's workload selection: which processes a workload holds and which are protected.

Calls `agent_tools.hosts.memory_floor` directly against stubbed process tables (no libproc, no
kernel call, so it runs on Linux): what protects a process, which declared owner a process belongs
to, how agent processes group by the declared root their cwd or ancestor is in, how CI jobs and
runner orphans are workloads of their runner user, and the order of a workload's pids.
Run: just agent-workflow-tests
"""

import contextlib
import dataclasses
import io as stdio
import json
import os
import re
import signal
import struct
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent_tools.hosts.memory_floor import (
    GIB,
    _owners,
    build_io,
    build_parser,
    Io,
    Limits,
    Loop,
    restore_loop,
    Owners,
    Proc,
    enforce_once,
    kill_line,
    next_interval,
    parse_launchctl_list,
    parse_ps,
    protected_pids,
    read_omlx_pid,
    runaways,
    read_table,
    selection,
    step,
    unattributed,
    workloads,
)
from agent_tools.hosts.memory_floor_readings import libproc_readers
from agent_tools.hosts.memory_floor_trees import UNREAD_UID, depths
from agent_tools.hosts.omlx_memory_watch import ReadingError

ROOT = Path(__file__).resolve().parents[1]

TIER = "fast"

W1 = "/Users/anis/Projects/jarbird/.worktrees/w1"
W2 = "/Users/anis/Projects/jarbird/.worktrees/w2"
OWNERS = Owners(
    501,
    "anis",
    ("/Users/anis/Projects/*/.worktrees/*", "/private/tmp/verify-pending-*"),
    ((534, "_github-runner-jarbird"),),
    agent_sessions=("claude", ".claude-unwrapped"),
    agent_git_roots=("/Users/anis/Projects/*/.git/worktrees/*",),
)
MAIN = "/Users/anis/Projects/nix-config"
SCRATCH = "/private/tmp/claude-501/scratch"


def proc(pid, ppid, uid, cwd, gib, command="node"):
    return Proc(pid, ppid, uid, command, cwd, int(gib * GIB))


def table_of(*procs):
    return {p.pid: p for p in procs}


def session_tree(probe_gib, **overrides):
    """A Claude Code session: a daemon, its pty host, a spare, the Bash tool shell and a probe below it."""
    table = table_of(
        proc(198, 1, 501, "/", 0, ".claude-unwrapped daemon run"),
        proc(199, 198, 501, "/", 0, "claude bg-pty-host"),
        proc(200, 199, 501, MAIN, 1, "claude bg-spare"),
        proc(300, 200, 501, MAIN, 0, "/bin/zsh -c source snapshot.sh"),
        proc(301, 300, 501, SCRATCH, probe_gib, "python3 probe.py"),
    )
    for pid, changes in overrides.items():
        table[int(pid)] = dataclasses.replace(table[int(pid)], **changes)
    return table


LIMITS = Limits(16 * GIB, 3, 5, 16 * GIB, 2 * GIB, 2, 10, 24 * GIB, 190, GIB)
KILL_LINE = re.compile(
    r"^2026-11-24T12:33:05\+00:00 memory_kill reason=(floor|run_bound) owner=anis workload=agent:/Users/anis/Projects/jarbird/\.worktrees/w1 root_pid=300"
    r' root="node vitest run" processes=3 tree_gib=\d+\.\d available_before_gib=\d+\.\d'
    r" available_after_gib=\d+\.\d signals=(term|term\+kill) class=agent_run local_processes=\d+\n$"
)


def selected(table, omlx_pid=None, services=()):
    return workloads(table, OWNERS, protected_pids(table, omlx_pid, set(services)))


class SelectionTest(unittest.TestCase):
    def test_a_protected_or_undeclared_process_is_never_selected_even_when_largest(self):
        small = proc(300, 1, 501, W1, 2)
        rows = {
            "omlx": (proc(400, 1, 501, W1, 150), 400, ()),
            "omlx_child": (proc(401, 400, 501, W1, 150), 400, ()),
            "console": (proc(402, 1, 501, W1, 150), None, (402,)),
            "launchd_service": (proc(403, 1, 534, None, 150, "/x/Runner.Listener"), None, (403,)),
            "undeclared": (proc(404, 300, 503, W1, 150), None, ()),
            "launchd": (proc(1, 0, 501, W1, 150, "/sbin/launchd"), None, ()),
        }
        for name, (large, omlx_pid, services) in rows.items():
            with self.subTest(name):
                members = [small, large]
                if name == "omlx_child":
                    members.append(proc(400, 1, 501, W1, 1))
                found = selected(table_of(*members), omlx_pid, services)
                self.assertEqual(found[0].key, f"agent:{W1}")
                self.assertNotIn(large.pid, [pid for w in found for pid in w.pids])

    def test_agent_processes_group_by_the_declared_root_their_cwd_or_ancestor_is_in(self):
        rows = {
            "orphans": (
                [proc(310, 1, 501, W1, 3), proc(311, 1, 501, W1, 3), proc(312, 1, 501, W1, 3)],
                {f"agent:{W1}": ({310, 311, 312}, 9 * GIB)},
            ),
            "child_elsewhere": (
                [proc(320, 1, 501, W1, 2), proc(321, 320, 501, "/tmp", 1)],
                {f"agent:{W1}": ({320, 321}, 3 * GIB)},
            ),
            "outside": (
                [proc(330, 1, 501, "/Users/anis/Projects/nix-config", 5)],
                {},
            ),
            "own_cwd_wins": (
                [proc(340, 1, 501, W1, 2), proc(341, 340, 501, W2, 4)],
                {f"agent:{W1}": ({340}, 2 * GIB), f"agent:{W2}": ({341}, 4 * GIB)},
            ),
            "verify": (
                [proc(350, 1, 501, "/private/tmp/verify-pending-ab12cd34/src", 6)],
                {"agent:/private/tmp/verify-pending-ab12cd34": ({350}, 6 * GIB)},
            ),
        }
        for name, (members, expected) in rows.items():
            with self.subTest(name):
                found = selected(table_of(*members))
                self.assertEqual(
                    {w.key: (set(w.pids), w.size) for w in found}, expected
                )
                self.assertEqual({w.owner for w in found}, {"anis"} if expected else set())
                sizes = [w.size for w in found]
                self.assertEqual(sizes, sorted(sizes, reverse=True))

    def test_ci_jobs_and_runner_orphans_are_workloads_of_their_runner_user(self):
        table = table_of(
            proc(600, 1, 534, None, 1, "/x/Runner.Listener run"),
            proc(601, 600, 534, None, 2, "/private/var/lib/github-runners/x/bin/Runner.Worker spawnclient 1 2"),
            proc(602, 601, 534, None, 3, "node build"),
            proc(603, 1, 534, None, 4, "node stray"),
        )
        found = {w.key: w for w in selected(table, services=(600,))}
        self.assertEqual(
            set(found), {"ci:_github-runner-jarbird:601", "ci:_github-runner-jarbird:orphans"}
        )
        job = found["ci:_github-runner-jarbird:601"]
        self.assertEqual(job.pids, (602, 601))
        self.assertEqual(job.owner, "_github-runner-jarbird")
        self.assertEqual(job.root_pid, 601)
        self.assertEqual(found["ci:_github-runner-jarbird:orphans"].pids, (603,))
        self.assertNotIn(600, [pid for w in found.values() for pid in w.pids])

    def test_pids_are_ordered_leaves_first(self):
        table = table_of(
            proc(300, 1, 501, W1, 1),
            proc(301, 300, 501, W1, 1),
            proc(302, 301, 501, W1, 1),
            proc(303, 300, 501, W1, 1),
        )
        (only,) = selected(table)
        self.assertEqual(only.pids, (302, 303, 301, 300))
        self.assertEqual(only.root_pid, 300)


    def test_an_agent_tree_outside_every_root_is_a_workload_below_its_session(self):
        rows = {
            "scratch_cwd": (
                {**session_tree(30), 302: proc(302, 301, 501, SCRATCH, 2, "python3 -c worker")},
                {"agent:session:300": (300, {300, 301, 302}, 32 * GIB)},
            ),
            "main_checkout_parent": (
                {**session_tree(30), 301: proc(301, 300, 501, MAIN, 30, "python3 probe.py")},
                {"agent:session:300": (300, {300, 301}, 30 * GIB)},
            ),
            "two_shells": (
                {
                    **session_tree(5),
                    310: proc(310, 200, 501, MAIN, 0, "/bin/zsh -c source snapshot.sh"),
                    311: proc(311, 310, 501, SCRATCH, 3, "python3 other.py"),
                },
                {
                    "agent:session:300": (300, {300, 301}, 5 * GIB),
                    "agent:session:310": (310, {310, 311}, 3 * GIB),
                },
            ),
            "nested_session": (
                {
                    **session_tree(0),
                    302: proc(302, 301, 501, MAIN, 1, "claude -p review"),
                    303: proc(303, 302, 501, MAIN, 0, "/bin/zsh -c source snapshot.sh"),
                    304: proc(304, 303, 501, SCRATCH, 30, "python3 probe.py"),
                },
                {
                    "agent:session:300": (300, {300, 301}, 0),
                    "agent:session:303": (303, {303, 304}, 30 * GIB),
                },
            ),
            "rooted_shell_wins": (
                {**session_tree(30), 300: proc(300, 200, 501, W1, 0, "/bin/zsh -c source snapshot.sh")},
                {f"agent:{W1}": (300, {300, 301}, 30 * GIB)},
            ),
        }
        for name, (table, expected) in rows.items():
            with self.subTest(name):
                found = selected(table)
                self.assertEqual({w.key: (w.root_pid, set(w.pids), w.size) for w in found}, expected)
                self.assertEqual({w.owner for w in found}, {"anis"})
                if name == "two_shells":
                    self.assertEqual([w.key for w in found], ["agent:session:300", "agent:session:310"])
                members = {pid for w in found for pid in w.pids}
                self.assertFalse(members & {198, 199, 200})
                if name == "nested_session":
                    self.assertNotIn(302, members)

    def test_protection_and_other_users_hold_below_a_session(self):
        rows = {
            "omlx_shell": (session_tree(30), 300, (), {}),
            "omlx_below_probe": (
                {**session_tree(30), 302: proc(302, 301, 501, SCRATCH, 40)}, 301, (), {"agent:session:300": {300}},
            ),
            "service_shell": (session_tree(30), None, (300,), {}),
            "service_session": (session_tree(30), None, (200,), {"agent:session:300": {300, 301}}),
            "omlx_session_and_service_child": (session_tree(30), 198, (200,), {}),
            "other_user_probe": (session_tree(30, **{"301": {"uid": 503}}), None, (), {"agent:session:300": {300}}),
            "other_users_session": (session_tree(30, **{"200": {"uid": 503}}), None, (), {}),
            "no_session": (
                table_of(
                    proc(400, 1, 501, SCRATCH, 30, "python3 probe.py"),
                    proc(401, 1, 501, "/", 30, "/Applications/Safari.app/Contents/MacOS/Safari"),
                ),
                None, (), {},
            ),
            "session_alone": (table_of(proc(200, 1, 501, MAIN, 50, "claude bg-spare")), None, (), {}),
        }
        for name, (table, omlx_pid, services, expected) in rows.items():
            with self.subTest(name):
                found = selected(table, omlx_pid, services)
                self.assertEqual({w.key: set(w.pids) for w in found}, expected)

    def test_a_session_executable_under_a_path_with_spaces_is_found_by_its_executable(self):
        spaced = "/Users/anis/Agent Tools/claude"
        table = session_tree(30, **{"200": {"command": f"{spaced} bg-spare", "executable": spaced}})
        self.assertEqual({w.key: set(w.pids) for w in selected(table)}, {"agent:session:300": {300, 301}})
        # An unrooted child of that spaced session joins the run bound too.
        child = table_of(
            dataclasses.replace(proc(200, 1, 501, MAIN, 0), command=f"{spaced} bg-spare", executable=spaced),
            proc(300, 200, 501, SCRATCH, 30, "python3 probe.py"),
        )
        self.assertEqual({w.key: set(w.pids) for w in selected(child)}, {"agent:session:300": {300}})

    def test_a_chain_deeper_than_the_recursion_limit_joins_the_root_at_its_top(self):
        depth = 5000
        top = proc(10, 1, 501, W1, 0)
        chain = [proc(11 + i, 10 + i, 501, SCRATCH, 0) for i in range(depth)]
        # Deepest first, so the first climb starts at the bottom of the chain and meets all of it.
        found = selected(table_of(*reversed(chain), top))
        self.assertEqual({w.key: set(w.pids) for w in found}, {f"agent:{W1}": {10, *(p.pid for p in chain)}})

    def test_a_chain_deeper_than_the_recursion_limit_joins_the_verify_slot_holder_at_its_top(self):
        depth = 5000
        holder = proc(10, 1, 501, SCRATCH, 0, "python3 -m agent_tools.delivery.verify_slot run")
        chain = [proc(11 + i, 10 + i, 501, SCRATCH, 0) for i in range(depth)]
        table = table_of(*reversed(chain), holder)
        found = workloads(table, OWNERS, protected_pids(table, None, set()), holders={10})
        (workload,) = found
        self.assertEqual(workload.key, "agent:holder:10")
        self.assertEqual(workload.cls, "verify_run")
        self.assertEqual(set(workload.pids), {10, *(p.pid for p in chain)})

    def test_a_cycle_in_the_parent_links_deeper_than_the_recursion_limit_is_climbed_without_error(self):
        depth = 5000
        pids = range(10, 10 + depth)

        class BoundedTable(dict):
            """A table that fails the test once the climbs read it past a cap, instead of letting a climb that
            lost its cycle check grow its path without end. The cap is the cost of the correct climb, which
            reads about depth squared times, plus half again; the path it can grow to stays far under 1 GiB."""

            reads = 0

            def get(self, pid, default=None):
                self.reads += 1
                if self.reads > depth * depth * 3 // 2:
                    raise AssertionError("a climb of the parent-link ring does not terminate")
                return super().get(pid, default)

        def ring(rooted):
            return BoundedTable(table_of(*(
                proc(pid, 10 + (pid - 10 + 1) % depth, 501, W1 if rooted and pid == 10 else SCRATCH, 0)
                for pid in pids
            )))

        found = selected(ring(rooted=True))
        self.assertEqual({w.key: set(w.pids) for w in found}, {f"agent:{W1}": set(pids)})
        self.assertEqual(selected(ring(rooted=False)), [])

    def test_a_runner_name_on_the_agent_uid_does_not_cut_a_child_off_its_rooted_parent(self):
        # Pins today's result: agent-uid precedence. A runner name declared on the agent uid does not stop the
        # climb before the rooted parent.
        aliased = dataclasses.replace(OWNERS, runners=((501, "_alias-of-anis"),))
        table = table_of(proc(10, 1, 501, W1, 0), proc(11, 10, 501, SCRATCH, 0))
        found = workloads(table, aliased, protected_pids(table, None, set()))
        self.assertEqual(
            [(w.key, w.owner, set(w.pids)) for w in found], [(f"agent:{W1}", "anis", {10, 11})]
        )

    def test_a_workload_is_not_inherited_across_owners_on_the_way_back_down_the_chain(self):
        # Pins today's result: inheritance stops at an owner change. A rooted agent parent, an unrooted runner
        # child (not a worker, not an orphan), an unrooted agent grandchild: the runner child cannot take the
        # parent's workload, so neither can anything below it. The grandchild comes first in the table, so
        # one climb meets the runner and the root together and must settle them from the top down.
        table = table_of(
            proc(12, 11, 501, SCRATCH, 0),
            proc(11, 10, 534, SCRATCH, 0),
            proc(10, 1, 501, W1, 0),
        )
        found = workloads(table, OWNERS, protected_pids(table, None, set()))
        self.assertEqual([(w.key, w.owner, set(w.pids)) for w in found], [(f"agent:{W1}", "anis", {10})])

    def test_a_protected_service_between_a_verify_slot_holder_and_its_child_cuts_the_child_off(self):
        # Pins today's result: a protected service cuts off holder inheritance, so the holder's child below it
        # joins no holder workload.
        holder = proc(10, 1, 501, SCRATCH, 0, "python3 -m agent_tools.delivery.verify_slot run")
        table = table_of(holder, proc(11, 10, 501, SCRATCH, 0), proc(12, 11, 501, SCRATCH, 0))
        found = workloads(table, OWNERS, protected_pids(table, None, {11}), holders={10})
        self.assertEqual({w.key: set(w.pids) for w in found}, {"agent:holder:10": {10}})

    def test_every_omlx_descendant_is_protected_through_a_service_child(self):
        self.assertEqual(protected_pids(session_tree(30), 198, {200}), {0, 1, 198, 199, 200, 300, 301})


class OwnersCliTest(unittest.TestCase):
    def test_parsed_session_programs_select_a_tree_below_each_one(self):
        args = build_parser().parse_args([
            "enforce", "--floor-gib", "10", "--run-bound-gib", "24", "--min-tree-gib", "1",
            "--omlx-jetsam-priority", "190", "--agent-user", "anis",
            "--agent-root", "/Users/anis/Projects/*/.worktrees/*",
            "--agent-session", "claude", "--agent-session", ".claude-unwrapped",
            "--record", "/nonexistent/floor.json",
        ])
        with mock.patch(
            "agent_tools.hosts.memory_floor.pwd.getpwnam", return_value=types.SimpleNamespace(pw_uid=501)
        ):
            owners = _owners(args)
        self.assertEqual(owners.agent_sessions, ("claude", ".claude-unwrapped"))
        rows = {
            "claude": "claude bg-spare",
            ".claude-unwrapped": "/nix/store/abc-claude-code-2.1.322/bin/.claude-unwrapped daemon run",
        }
        for name, session_command in rows.items():
            with self.subTest(name):
                table = table_of(
                    proc(200, 1, 501, MAIN, 0, session_command),
                    proc(300, 200, 501, MAIN, 0, "/bin/zsh -c source snapshot.sh"),
                    proc(301, 300, 501, SCRATCH, 30, "python3 probe.py"),
                )
                found = workloads(table, owners, protected_pids(table, None, set()))
                self.assertEqual(
                    [(w.key, w.root_pid, set(w.pids)) for w in found], [("agent:session:300", 300, {300, 301})]
                )

    def test_only_the_parsed_session_programs_select_a_tree(self):
        args = build_parser().parse_args([
            "enforce", "--floor-gib", "10", "--run-bound-gib", "24", "--min-tree-gib", "1",
            "--omlx-jetsam-priority", "190", "--agent-user", "anis",
            "--agent-root", "/Users/anis/Projects/*/.worktrees/*",
            "--agent-session", ".claude-unwrapped",
            "--record", "/nonexistent/floor.json",
        ])
        with mock.patch(
            "agent_tools.hosts.memory_floor.pwd.getpwnam", return_value=types.SimpleNamespace(pw_uid=501)
        ):
            owners = _owners(args)
        table = table_of(
            proc(200, 1, 501, MAIN, 0, "/nix/store/abc-claude-code/bin/.claude-unwrapped daemon run"),
            proc(300, 200, 501, MAIN, 0, "/bin/zsh -c source snapshot.sh"),
            proc(301, 300, 501, SCRATCH, 30, "python3 probe.py"),
            proc(210, 1, 501, MAIN, 0, "claude bg-spare"),
            proc(310, 210, 501, MAIN, 0, "/bin/zsh -c source snapshot.sh"),
            proc(311, 310, 501, SCRATCH, 30, "python3 probe.py"),
        )
        found = workloads(table, owners, protected_pids(table, None, set()))
        self.assertEqual({w.key: set(w.pids) for w in found}, {"agent:session:300": {300, 301}})


class KillLineTest(unittest.TestCase):
    base = {
        "at": "2026-11-24T12:33:05+00:00", "reason": "run_bound", "owner": "anis", "root_pid": 300,
        "root_command": "node", "processes": 2, "tree_bytes": 30 * GIB,
        "available_before_bytes": 50 * GIB, "available_after_bytes": 60 * GIB, "signals": "term",
    }

    def test_a_classless_entry_renders_as_before(self):
        self.assertEqual(
            kill_line(self.base),
            '2026-11-24T12:33:05+00:00 memory_kill reason=run_bound owner=anis root_pid=300 root="node"'
            " processes=2 tree_gib=30.0 available_before_gib=50.0 available_after_gib=60.0 signals=term\n",
        )

    def test_a_class_and_a_local_count_end_the_line(self):
        line = kill_line({**self.base, "class": "ci_job", "local_processes": 3})
        self.assertTrue(line.endswith(" signals=term class=ci_job local_processes=3\n"), line)

    def test_an_unsafe_workload_name_stays_on_one_line(self):
        base = self.base
        rows = {
            "unsafe": (
                "agent:/Users/anis/Projects/jar\nbird x/.worktrees/w1",
                " workload=agent:/Users/anis/Projects/jar%0Abird%20x/.worktrees/w1 root_pid=",
            ),
            "session": ("agent:session:300", " workload=agent:session:300 root_pid="),
        }
        for name, (key, fragment) in rows.items():
            with self.subTest(name):
                line = kill_line({**base, "workload": key})
                self.assertEqual(line.count("\n"), 1)
                self.assertTrue(line.endswith("\n"))
                self.assertIn(fragment, line)


class ParseTest(unittest.TestCase):
    def test_ps_and_launchctl_list_lines_parse_to_pids(self):
        text = "  1     0     0 /sbin/launchd\n 300 1 501 node vitest run --pool forks\n"
        self.assertEqual(
            parse_ps(text),
            {1: (0, 0, "/sbin/launchd"), 300: (1, 501, "node vitest run --pool forks")},
        )
        with self.assertRaises(ValueError):
            parse_ps("garbage")
        listing = "PID\tStatus\tLabel\n55731\t0\torg.nixos.omlx\n-\t0\torg.nixos.sops-nix\n"
        self.assertEqual(parse_launchctl_list(listing), {55731})


class FakeIo:
    """Readings in GiB (the last repeats); a pid dies on SIGKILL, or on SIGTERM unless stubborn."""

    def __init__(self, readings, table, stubborn=(), broken=()):
        self.readings = list(readings)
        self.base = dict(table)
        self.stubborn = set(stubborn)
        self.broken = set(broken)
        self.dead = set()
        self.signals = []
        self.stamps = []
        self.time = 1000.0

    def _read(self, name):
        if name in self.broken:
            raise ReadingError(f"{name} could not run")

    def available(self):
        self._read("available")
        value = self.readings.pop(0) if len(self.readings) > 1 else self.readings[0]
        return int(value * GIB)

    lingering = frozenset()  # pids that stay in the table once ended

    def _rows(self):
        return {
            pid: p if p.started is not None else dataclasses.replace(p, started=pid)  # a start the kernel read
            for pid, p in self.base.items() if pid not in self.dead or pid in self.lingering
        }

    def table(self):
        self._read("table")
        return self._rows()

    def identity(self, pid):
        """The kernel's `(ppid, start, uid)` of a pid now, read of no table: None once the pid is gone."""
        if pid in self.dead and pid not in self.lingering:
            return None
        row = self.base.get(pid)
        if row is None:
            return None
        return (row.ppid, row.started if row.started is not None else pid, row.uid)

    def services(self):
        self._read("services")
        return set()

    def omlx_pid(self):
        self._read("omlx_pid")
        return None

    def signal(self, pid, sig):
        self.signals.append((sig, pid))
        self.stamps.append(self.time)
        if sig == signal.SIGKILL or pid not in self.stubborn:
            self.dead.add(pid)

    def alive(self, pid):
        return pid not in self.dead

    def sleep(self, seconds):
        self.time += seconds

    def clock(self):
        return self.time

    def now(self):
        return datetime(2026, 11, 24, 12, 33, 5, tzinfo=timezone.utc)

    def priority_get(self, pid):
        return LIMITS.jetsam_priority

    def priority_set(self, pid, priority):
        pass

    def io(self):
        return Io(
            self.available, self.table, self.services, self.omlx_pid, self.signal, self.alive,
            self.sleep, self.clock, self.now, self.priority_get, self.priority_set, identity=self.identity,
        )


def w1_and_w2(w1_gib=(8, 6, 6)):
    first, second, third = w1_gib
    return table_of(
        proc(300, 1, 501, W1, first, "node vitest run"),
        proc(301, 300, 501, W1, second),
        proc(302, 301, 501, W1, third),
        proc(310, 1, 501, W2, 4),
    )


class Daemon:
    def __init__(self, readings, table, stubborn=(), broken=()):
        self.fake = FakeIo(readings, table, stubborn, broken)
        self.io = self.fake.io()
        self.loop = Loop()
        self.record = {}
        self.lines = []
        self.stderr = stdio.StringIO()

    def sample(self, times=1):
        interval = None
        with contextlib.redirect_stderr(self.stderr):
            for _ in range(times):
                interval = enforce_once(LIMITS, OWNERS, self.io, self.loop, self.record, self.lines.append)
        return interval


class FloorTest(unittest.TestCase):
    def test_under_the_floor_for_the_declared_samples_the_largest_workload_ends_leaves_first(self):
        daemon = Daemon([10, 10, 10, 40], w1_and_w2(), stubborn=(302,))
        daemon.sample(2)
        self.assertEqual(daemon.fake.signals, [])
        daemon.sample()
        self.assertEqual(
            daemon.fake.signals,
            [(signal.SIGTERM, 302), (signal.SIGTERM, 301), (signal.SIGTERM, 300), (signal.SIGKILL, 302)],
        )
        self.assertGreaterEqual(daemon.fake.stamps[-1] - daemon.fake.stamps[0], LIMITS.grace_seconds)
        self.assertNotIn(310, [pid for _, pid in daemon.fake.signals])

    def test_the_next_workload_ends_only_while_the_floor_is_still_breached(self):
        rows = {
            "recovered": ([10, 10, 10, 40], [300], 1),
            "still_low": ([10, 10, 10, 12, 30], [300, 310], 2),
        }
        for name, (readings, roots, kills) in rows.items():
            with self.subTest(name):
                daemon = Daemon(readings, w1_and_w2())
                daemon.sample(3)
                termed = {pid for sig, pid in daemon.fake.signals if sig == signal.SIGTERM}
                self.assertEqual({300, 310} & termed, set(roots))
                self.assertEqual([e["root_pid"] for e in daemon.record["recent"]], roots)
                self.assertEqual(len(daemon.record["recent"]), kills)

    def test_a_workload_that_exits_on_sigterm_gets_no_sigkill(self):
        daemon = Daemon([10, 10, 10, 40], w1_and_w2())
        daemon.sample(3)
        self.assertEqual({sig for sig, _ in daemon.fake.signals}, {signal.SIGTERM})
        self.assertEqual(daemon.record["recent"][0]["signals"], "term")

    def test_each_kill_prints_one_line_and_records_it(self):
        daemon = Daemon([10, 10, 10, 40], w1_and_w2())
        daemon.sample(3)
        (line,) = daemon.lines
        entry = daemon.record["recent"][0]
        self.assertEqual(line, kill_line(entry))
        self.assertRegex(line, KILL_LINE)
        self.assertEqual(entry["workload"], f"agent:{W1}")
        self.assertIn("reason=floor", line)
        self.assertEqual(daemon.record["kills"], 1)
        self.assertEqual(entry["seq"], 1)
        self.assertEqual(entry["available_before_bytes"], 10 * GIB)
        self.assertEqual(entry["available_after_bytes"], 40 * GIB)
        carried = Daemon([10, 10, 10, 40], w1_and_w2())
        carried.record = {"kills": 50, "recent": [{"seq": seq} for seq in range(1, 51)]}
        carried.sample(3)
        self.assertEqual(carried.record["kills"], 51)
        self.assertEqual([e["seq"] for e in carried.record["recent"]], list(range(2, 52)))

    def test_the_daemon_writes_only_its_record_and_never_follows_a_symlink(self):
        with tempfile.TemporaryDirectory() as scratch:
            directory = Path(scratch)
            target = directory / "target"
            target.write_text("keep\n")
            record_path = directory / "floor.json"
            log_path = directory / "memory-watch.log"
            record_path.symlink_to(target)
            log_path.symlink_to(target)
            daemon = Daemon([10, 10, 10, 40], w1_and_w2())
            lines = []
            with contextlib.redirect_stderr(daemon.stderr):
                for _ in range(3):
                    step(LIMITS, OWNERS, daemon.io, daemon.loop, daemon.record, record_path, lines.append)
            self.assertEqual(target.read_text(), "keep\n")
            self.assertFalse(record_path.is_symlink())
            self.assertEqual(json.loads(record_path.read_text())["kills"], 1)
            self.assertTrue(log_path.is_symlink())
            self.assertEqual(os.readlink(log_path), str(target))
            self.assertEqual(
                sorted(p.name for p in directory.iterdir()), ["floor.json", "memory-watch.log", "target"]
            )
            self.assertEqual(len(lines), 1)

    def test_an_unreadable_protection_input_ends_nothing(self):
        for name in ("table", "services", "omlx_pid", "available"):
            with self.subTest(name):
                daemon = Daemon([10], w1_and_w2(), broken=(name,))
                interval = daemon.sample(3)
                self.assertEqual(daemon.fake.signals, [])
                self.assertIn(f"{name} could not run", daemon.stderr.getvalue())
                if name == "available":
                    self.assertEqual(interval, LIMITS.fast_seconds)

    def test_a_breach_with_no_workload_logs_once_per_episode(self):
        only_protected = table_of(proc(400, 1, 501, "/Users/anis/Projects/nix-config", 50))
        daemon = Daemon([10, 10, 10, 10, 50, 10, 10, 10, 10], only_protected)
        daemon.sample(9)
        self.assertEqual(daemon.fake.signals, [])
        unmet = [line for line in daemon.lines if " unattributed_root " not in line]
        self.assertEqual(len(unmet), 2)
        for line in unmet:
            self.assertRegex(line, UNMET_LINE.format(available="10.0", largest="0.0"))


W3 = "/Users/anis/Projects/jarbird/.worktrees/w3"
W4 = "/Users/anis/Projects/jarbird/.worktrees/w4"
UNMET_LINE = r"^2026-11-24T12:33:05\+00:00 floor_unmet available_gib={available} largest_gib={largest}\n$"


def trees(*sizes):
    roots = (W1, W2, W3, W4)
    return table_of(*(proc(300 + 10 * i, 1, 501, roots[i], gib) for i, gib in enumerate(sizes)))


class UsefulKillTest(unittest.TestCase):
    def test_no_tree_under_the_declared_minimum_is_ended_even_when_it_would_reach_the_floor(self):
        rows = {
            "small_trees_at_13": ([13], (0.1, 0.5, 0.9)),
            "small_tree_that_would_reach_the_floor": ([15.5], (0.6,)),
        }
        for name, (readings, sizes) in rows.items():
            with self.subTest(name):
                daemon = Daemon(readings, trees(*sizes))
                daemon.sample(3)
                self.assertEqual(daemon.fake.signals, [])
                self.assertEqual(daemon.record.get("kills", 0), 0)

    def test_a_tree_whose_end_still_leaves_memory_under_the_floor_is_not_ended(self):
        rows = {
            "just_short": ([13, 13, 13, 40], (0.1, 0.5, 2.9), []),
            "exactly_over": ([13, 13, 13, 40], (0.1, 0.5, 3.0), [320]),
            "largest_of_two_that_help_ends_not_the_smaller": ([13, 13, 13, 40], (4.0, 5.0, 1.5), [310]),
            "a_four_gib_tree_among_small_ones": ([13, 13, 13, 40], (0.1, 0.5, 2.0, 4.0), [330]),
        }
        for name, (readings, sizes, expected) in rows.items():
            with self.subTest(name):
                daemon = Daemon(readings, trees(*sizes))
                daemon.sample(3)
                termed = [pid for sig, pid in daemon.fake.signals if sig == signal.SIGTERM]
                self.assertEqual(termed, expected)
                self.assertEqual([e["root_pid"] for e in daemon.record.get("recent", [])], expected)

    def test_an_episode_with_no_candidate_that_helps_logs_and_records_once(self):
        daemon = Daemon([13] * 8 + [50] + [13] * 4, trees(0.1, 0.5, 2.0))
        daemon.sample(8)
        self.assertEqual(daemon.fake.signals, [])
        (line,) = daemon.lines
        self.assertRegex(line, UNMET_LINE.format(available="13.0", largest="2.0"))
        self.assertEqual(daemon.record["floor_unmets"], 1)
        (entry,) = daemon.record["floor_unmet_recent"]
        self.assertEqual((entry["seq"], entry["available_bytes"], entry["largest_bytes"]), (1, 13 * GIB, 2 * GIB))
        daemon.sample(5)
        self.assertEqual(len(daemon.lines), 2)
        self.assertEqual(daemon.record["floor_unmets"], 2)
        self.assertEqual([e["seq"] for e in daemon.record["floor_unmet_recent"]], [1, 2])

    def test_a_healthy_sample_records_no_episodes_so_the_first_one_is_countable(self):
        daemon = Daemon([20], trees(2.0))
        daemon.sample()
        self.assertEqual((daemon.record["floor_unmets"], daemon.record["floor_unmet_recent"]), (0, []))

    def test_a_breach_after_a_kill_and_a_recovery_is_a_new_episode(self):
        daemon = Daemon([13, 13, 13, 13, 40, 13, 13, 13], trees(2.0))
        daemon.sample(3)
        self.assertEqual(daemon.record["floor_unmets"], 1)
        # A tree that helps arrives and is ended, memory recovers, then falls again.
        daemon.fake.base = trees(2.0, 4.0)
        daemon.sample(1)
        self.assertEqual(daemon.record["kills"], 1)
        daemon.sample(3)
        self.assertEqual(daemon.record["floor_unmets"], 2)
        self.assertEqual(len(daemon.lines), 3)

    def test_a_restart_in_an_open_episode_does_not_open_another(self):
        daemon = Daemon([13], trees(2.0))
        daemon.sample(3)
        self.assertEqual(daemon.record["floor_unmets"], 1)
        again = Daemon([13], trees(2.0))
        again.record = json.loads(json.dumps(daemon.record))
        again.loop = restore_loop(again.record)
        again.sample(3)
        started = [line for line in again.lines if " floor_start " in line]
        self.assertEqual(len(started), 1)
        self.assertEqual(
            ([line for line in again.lines if " floor_start " not in line], again.record["floor_unmets"]), ([], 1)
        )
        again.fake.readings = [40]
        again.sample(1)
        again.fake.readings = [13]
        again.sample(3)
        self.assertEqual(again.record["floor_unmets"], 2)


class FootprintReadTest(unittest.TestCase):
    def table_with_failed_reads(self, failing):
        listing = {300: (1, 501, "node vitest run"), 301: (300, 501, "node"), 302: (301, 501, "node")}
        return read_table(
            listing, OWNERS, lambda pid: None if pid in failing else 4 * GIB, lambda pid: W1, lambda pid: None,
            lambda pid: None,
        )

    def test_a_failed_footprint_read_is_logged_and_its_tree_stays_a_candidate(self):
        table = self.table_with_failed_reads({301})
        self.assertIsNone(table[301].footprint)
        self.assertEqual((table[300].footprint, table[302].footprint), (4 * GIB, 4 * GIB))
        (found,), _ = selection(table, OWNERS, protected_pids(table, None, set()))
        self.assertEqual((found.unread, found.size), (1, 8 * GIB))

        daemon = Daemon([40], table)
        daemon.sample(2)
        (line,) = [line for line in daemon.lines if " footprint_unread " in line]
        self.assertRegex(line, r" footprint_unread pid=301 owner=anis command=\"node\"\n$")

        # A tree whose every read failed is no small tree: under the floor it is still ended.
        failed = self.table_with_failed_reads({300, 301, 302})
        daemon = Daemon([13, 13, 13, 40], failed)
        daemon.sample(3)
        self.assertEqual({pid for _, pid in daemon.fake.signals}, {300, 301, 302})
        self.assertEqual(daemon.record["recent"][0]["unread_processes"], 3)
        self.assertEqual(daemon.record.get("floor_unmets", 0), 0)


def fake_libproc(rusage=0, bsdinfo=None, footprint=0, written=136):
    """A libSystem answering proc_pid_rusage and proc_pidinfo(PROC_PIDTBSDINFO) as the kernel lays them out:
    proc_pid_rusage's phys_footprint at byte 72, proc_bsdinfo's pbi_pid at 12, pbi_ppid at 16, start at 120.

    From <sys/proc_info.h>: PROC_PIDTBSDINFO is 3 and sizeof(struct proc_bsdinfo) is 136. The kernel answers
    no other flavor here, 0 for a buffer under 136 bytes, and else `written`, the bytes it filled."""
    lib = mock.MagicMock()

    def pid_rusage(pid, flavor, buffer):
        struct.pack_into("<Q", buffer, 72, footprint)
        return rusage

    def pidinfo(pid, flavor, arg, buffer, size):
        if bsdinfo is None or flavor != 3 or arg != 0:
            return -1
        if size < 136:
            return 0
        found, ppid, uid, seconds, microseconds = bsdinfo
        struct.pack_into("<III", buffer, 12, found, ppid, uid)
        struct.pack_into("<QQ", buffer, 120, seconds, microseconds)
        return written

    lib.proc_pid_rusage.side_effect = pid_rusage
    lib.proc_pidinfo.side_effect = pidinfo
    with mock.patch("ctypes.CDLL", return_value=lib):
        return libproc_readers("libSystem")


class LibprocReaderTest(unittest.TestCase):
    def test_a_failed_proc_pid_rusage_is_unread_never_0_bytes(self):
        self.assertIsNone(fake_libproc(rusage=-1, footprint=5 * GIB)[0](7))
        self.assertEqual(fake_libproc(rusage=0, footprint=5 * GIB)[0](7), 5 * GIB)

    def test_the_start_reading_is_the_kernels_parent_and_start_for_that_pid_only(self):
        read = fake_libproc(bsdinfo=(20, 10, 501, 1_000, 5))[3]
        self.assertEqual(read(20), (10, 1_000_000_005, 501))
        self.assertIsNone(read(21))  # the kernel answered for another pid
        self.assertIsNone(fake_libproc(bsdinfo=None)[3](20))
        self.assertIsNone(fake_libproc(bsdinfo=(20, 10, 501, 0, 0))[3](20))  # no start time
        self.assertIsNone(fake_libproc(bsdinfo=(20, 10, 501, 1_000, 5), written=100)[3](20))  # a short read


def eligible(table):
    """The rows that can join a workload: a dropped row stays in the table as an `UNREAD_UID` row, for `ps`'s parentage."""
    return {pid: p for pid, p in table.items() if p.uid != UNREAD_UID}


def table_read(listing, *reads):
    """read_table over `listing` with a start reader answering `reads` in order for every pid."""
    answers = iter(reads)
    return read_table(listing, OWNERS, lambda pid: GIB, lambda pid: W1, lambda pid: None, lambda pid: next(answers))


class StartedTest(unittest.TestCase):
    def test_a_start_is_read_for_a_row_and_an_unread_one_is_none(self):
        listing = {301: (300, 501, "node")}
        self.assertEqual(table_read(listing, (300, 7_000, 501), (300, 7_000, 501))[301].started, 7_000)
        self.assertIsNone(table_read(listing, None, None)[301].started)

    def test_a_pid_taken_by_another_user_after_the_listing_is_dropped(self):
        listing = {301: (300, 501, "node")}
        self.assertEqual(eligible(table_read(listing, (300, 7_000, 502), (300, 7_000, 502))), {})

    def test_a_pid_whose_user_changed_between_the_reads_is_dropped_though_its_start_held(self):
        listing = {301: (300, 501, "node")}
        for name, reads in (
            ("taken after the first read", [(300, 7_000, 501), (300, 7_000, 502)]),
            ("taken before the first read", [(300, 7_000, 502), (300, 7_000, 501)]),
        ):
            with self.subTest(name):
                self.assertEqual(eligible(table_read(listing, *reads)), {})

    def test_a_row_nothing_could_be_read_of_left_and_one_with_any_read_is_kept(self):
        listing = {301: (300, 501, "node")}
        nothing = (lambda pid: None,) * 4
        self.assertEqual(eligible(read_table(listing, OWNERS, *nothing)), {})
        # A zero footprint is a read; so is a footprint alone while the start cannot be read.
        table = read_table(listing, OWNERS, lambda pid: 0, nothing[1], nothing[2], nothing[3])
        self.assertEqual((table[301].footprint, table[301].started), (0, None))

    def test_a_row_whose_parent_changed_keeps_its_start_and_takes_the_kernels_parent(self):
        listing = {301: (300, 501, "node")}
        for name, reads in (
            ("reparented before the reads", [(1, 7_000, 501), (1, 7_000, 501)]),
            ("reparented between the reads", [(300, 7_000, 501), (1, 7_000, 501)]),
        ):
            with self.subTest(name):
                table = table_read(listing, *reads)
                self.assertEqual((table[301].ppid, table[301].started), (1, 7_000))


class ReusedPidTest(unittest.TestCase):
    def test_a_row_whose_start_changed_while_its_attributes_were_read_is_dropped(self):
        listing = {301: (300, 501, "node"), 302: (300, 501, "node")}
        reads = {301: [(300, 7_000, 501), (300, 8_000, 501)], 302: [(300, 7_000, 501), (300, 7_000, 501)]}

        def started(pid):
            return reads[pid].pop(0)

        table = read_table(listing, OWNERS, lambda pid: GIB, lambda pid: W1, lambda pid: None, started)
        # Pid 301 was another process by the time its start was read again: its cwd is not that process's.
        self.assertEqual({pid: p.started for pid, p in eligible(table).items()}, {302: 7_000})


class DroppedRowTest(unittest.TestCase):
    CHAIN = {50: (1, 501, "/opt/omlx serve"), 51: (50, 501, "sh -c server"), 52: (51, 501, "node worker")}

    def chain_read(self, started, listed_at=None, footprint=lambda pid: GIB, cwd=lambda pid: W1):
        return read_table(self.CHAIN, OWNERS, footprint, cwd, lambda pid: None, started, listed_at)

    def test_the_server_descendants_stay_protected_below_a_row_whose_start_could_not_be_confirmed(self):
        # Pid 51 changed its start between the reads: it is dropped from the candidates, not from the ancestry.
        reads = {51: iter([(50, 7_000, 501), (50, 8_000, 501)])}
        table = self.chain_read(lambda pid: next(reads[pid]) if pid in reads else (pid - 1, 1_000, 501))
        self.assertEqual(set(eligible(table)), {50, 52})
        self.assertEqual(protected_pids(table, 50, set()), {0, 1, 50, 51, 52})
        self.assertEqual(selection(table, OWNERS, protected_pids(table, 50, set()))[0], [])

    def test_a_row_that_started_after_the_listing_is_no_candidate_though_both_reads_agree(self):
        # A pid reused after `ps` listed it carries the old command: its own start is later than the listing.
        for name, listed_at, kept in (("began after", 6_999, False), ("began before", 7_000, True)):
            with self.subTest(name):
                table = self.chain_read(lambda pid: (pid - 1, 7_000, 501), listed_at)
                self.assertEqual(set(eligible(table)), {50, 51, 52} if kept else set())
                self.assertEqual(set(table), {50, 51, 52})

    def test_a_row_every_read_of_failed_is_logged_unread_and_is_no_candidate(self):
        failing = {51}
        table = self.chain_read(
            lambda pid: None if pid in failing else (pid - 1, 1_000, 501),
            footprint=lambda pid: None if pid in failing else GIB,
            cwd=lambda pid: None if pid in failing else W1,
        )
        self.assertEqual(set(eligible(table)), {50, 52})
        daemon = Daemon([40], table)
        daemon.sample(2)
        (line,) = [line for line in daemon.lines if " footprint_unread " in line]
        self.assertRegex(line, r" footprint_unread pid=51 owner=anis command=\"sh -c server\"\n$")


class UnattributedTest(unittest.TestCase):
    def test_an_agent_user_tree_in_no_workload_is_logged_once_per_root_with_its_count_and_size(self):
        tree = (
            proc(400, 1, 501, SCRATCH, 1, "node server.js"),
            proc(401, 400, 501, SCRATCH, 1, "node worker"),
            proc(402, 401, 501, SCRATCH, 0.5, "node leaf"),
        )
        others = (
            proc(300, 1, 501, W1, 4, "node vitest run"),  # a workload member
            proc(500, 1, 501, SCRATCH, 3, "/opt/omlx serve"),  # protected
            proc(501, 500, 501, SCRATCH, 3),  # protected: below the oMLX server
            proc(600, 1, 501, SCRATCH, 3, "/usr/sbin/cupsd"),  # a refused tree: launchd started it
            proc(601, 600, 501, SCRATCH, 3),
            proc(700, 1, 502, SCRATCH, 3),  # another user's
        )
        table = table_of(*tree, *others)
        protected = protected_pids(table, 500, set())
        found, refused = selection(table, OWNERS, protected)
        self.assertEqual([r.root_pid for r in refused], [600])
        (root,) = unattributed(table, OWNERS, protected, found, refused)
        self.assertEqual((root.owner, root.root_pid, root.root_command), ("anis", 400, "node server.js"))
        self.assertEqual((set(root.pids), root.size, root.unread), ({400, 401, 402}, int(2.5 * GIB), 0))

        # The daemon's stub holds no oMLX server, so the protected pair is not part of its table.
        table = {pid: p for pid, p in table.items() if pid not in {500, 501}}
        daemon = Daemon([40], table)
        daemon.sample(2)
        lines = [line for line in daemon.lines if " unattributed_root " in line]
        self.assertEqual(len(lines), 1)
        self.assertRegex(
            lines[0],
            r" unattributed_root owner=anis root_pid=400 root=\"node server.js\" processes=3 tree_gib=2.5 unread=0\n$",
        )
        # The tree leaves, and logs again when it returns.
        daemon.fake.base = {pid: p for pid, p in table.items() if pid not in {400, 401, 402}}
        daemon.sample()
        daemon.fake.base = table
        daemon.sample(2)
        self.assertEqual(len([line for line in daemon.lines if " unattributed_root " in line]), 2)


class StartLineTest(unittest.TestCase):
    def test_a_restarted_daemon_announces_its_class_order_once(self):
        daemon = Daemon([40], w1_and_w2())
        daemon.loop = restore_loop({})
        daemon.sample(2)
        self.assertEqual(
            daemon.lines,
            ["2026-11-24T12:33:05+00:00 floor_start classes=agent_run,verify_run,agent_session,ci_job\n"],
        )


class RecordTest(unittest.TestCase):
    def test_available_at_moves_only_when_memory_was_read(self):
        daemon = Daemon([30], w1_and_w2())
        daemon.sample(1)
        self.assertEqual(daemon.record["available_at"], "2026-11-24T12:33:05+00:00")
        later = datetime(2026, 11, 24, 12, 33, 35, tzinfo=timezone.utc)
        daemon.fake.broken.add("available")
        daemon.io = dataclasses.replace(daemon.io, now=lambda: later)
        daemon.sample(1)
        self.assertEqual(daemon.record["at"], "2026-11-24T12:33:35+00:00")
        self.assertEqual(daemon.record["available_at"], "2026-11-24T12:33:05+00:00")
        self.assertEqual(daemon.record["available_bytes"], 30 * GIB)
        daemon.fake.broken.discard("available")
        daemon.fake.readings = [14]
        daemon.sample(1)
        self.assertEqual(daemon.record["available_at"], "2026-11-24T12:33:35+00:00")
        self.assertEqual(daemon.record["available_bytes"], 14 * GIB)


    def test_available_at_is_when_the_memory_read_started_not_when_the_sample_ended(self):
        daemon = Daemon([10, 10, 10, 40], w1_and_w2())
        clock = {"t": datetime(2026, 11, 24, 12, 0, 0, tzinfo=timezone.utc)}
        reads = []
        fake = daemon.fake

        def available():
            reads.append(clock["t"])
            value = fake.available()
            clock["t"] += timedelta(seconds=7)
            return value

        def table():
            clock["t"] += timedelta(seconds=3)
            return fake.table()

        daemon.io = dataclasses.replace(daemon.io, available=available, table=table, now=lambda: clock["t"])
        daemon.sample(3)
        self.assertEqual(len(daemon.record["recent"]), 1)
        self.assertEqual(daemon.record["available_at"], reads[-1].isoformat(timespec="seconds"))
        self.assertLess(reads[-1].isoformat(), daemon.record["at"])


class OmlxPidReadingTest(unittest.TestCase):

    def launchctl(self, directory, code, out=""):
        path = Path(directory) / "launchctl"
        path.write_text(f"#!/bin/sh\ncat <<'EOF'\n{out}\nEOF\nexit {code}\n")
        path.chmod(0o755)
        return str(path)

    def test_a_job_that_is_not_loaded_has_no_pid_so_kills_stay_on(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertIsNone(read_omlx_pid(self.launchctl(directory, 113), "org.nixos.omlx"))

    def test_any_other_launchctl_failure_is_unreadable(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ReadingError, "launchctl exited 1$"):
                read_omlx_pid(self.launchctl(directory, 1), "org.nixos.omlx")


class RunBoundTest(unittest.TestCase):
    def test_a_workload_over_the_run_bound_ends_while_memory_is_over_the_floor(self):
        table = table_of(
            proc(300, 1, 501, W1, 30, "node vitest run"),
            proc(310, 1, 501, W2, 20),
        )
        daemon = Daemon([100], table)
        daemon.sample()
        self.assertEqual([pid for _, pid in daemon.fake.signals], [300])
        (line,) = daemon.lines
        self.assertIn("reason=run_bound", line)
        (entry,) = daemon.record["recent"]
        self.assertEqual(entry["reason"], "run_bound")
        self.assertEqual(daemon.record["kills"], 1)

    def test_an_agent_tree_outside_every_root_over_the_run_bound_is_ended(self):
        daemon = Daemon([100], session_tree(30))
        daemon.sample()
        self.assertEqual(daemon.fake.signals, [(signal.SIGTERM, 301), (signal.SIGTERM, 300)])
        (line,) = [line for line in daemon.lines if " unattributed_root " not in line]
        self.assertIn(" owner=anis workload=agent:session:300 root_pid=300 ", line)
        self.assertIn("reason=run_bound", line)
        self.assertEqual(daemon.record["recent"][0]["workload"], "agent:session:300")


class RunawayTest(unittest.TestCase):
    def test_a_runaway_tree_never_signals_a_protected_launchd_started_runner_or_other_user_process(self):
        root, service, omlx = 601, 650, 500
        signallable = [root, *range(1000, 2000)]  # 1001 processes of the agent user: over the 1000 bound
        excluded = {
            600: proc(600, 1, 501, SCRATCH, 0.001, "/usr/sbin/cupsd"),  # launchd started: the root's parent
            service: proc(service, root, 501, SCRATCH, 0.001, "node service"),
            omlx: proc(omlx, root, 501, SCRATCH, 0.001, "/opt/omlx serve"),
            501: proc(501, omlx, 501, SCRATCH, 0.001, "omlx worker"),
            502: proc(502, 501, 501, SCRATCH, 0.001, "omlx helper"),
            700: proc(700, root, 502, SCRATCH, 0.001, "other user"),  # another user's
            701: proc(701, root, 534, SCRATCH, 0.001, "runner job"),  # a runner user's
        }
        table = table_of(
            proc(root, 600, 501, SCRATCH, 0.001, "node fork.js"),
            *(proc(pid, root, 501, SCRATCH, 0.001, "node fork.js") for pid in signallable[1:]),
            *excluded.values(),
        )
        daemon = Daemon([100], table)  # memory is 84 GiB over the floor
        daemon.io = dataclasses.replace(daemon.io, services=lambda: {service}, omlx_pid=lambda: omlx)
        daemon.sample()
        signalled = [pid for _, pid in daemon.fake.signals]
        self.assertEqual(sorted(signalled), sorted(signallable))
        self.assertEqual({sig for sig, _ in daemon.fake.signals}, {signal.SIGTERM})
        self.assertFalse(set(signalled) & set(excluded))
        (line,) = [line for line in daemon.lines if "reason=runaway" in line]
        self.assertIn(f" root_pid={root} ", line)
        self.assertIn(" processes=1001 ", line)


    def test_an_agent_tree_over_1000_processes_ends_in_the_first_sample_over_the_floor_and_1000_does_not(self):
        def chain(depth):
            """A chain of `depth` agent-user processes in a scratch cwd; the root's parent is no table row."""
            return table_of(*(
                proc(2000 + i, 2000 + i - 1 if i else 400, 501, SCRATCH, 0.001, "node fork.js")
                for i in range(depth)
            ))

        for depth in (1001, 1400):
            with self.subTest(depth=depth):
                daemon = Daemon([100], chain(depth))  # memory is 84 GiB over the floor
                daemon.sample()
                self.assertEqual(sorted(pid for _, pid in daemon.fake.signals), list(range(2000, 2000 + depth)))
                (line,) = [line for line in daemon.lines if "memory_kill" in line]
                for field in (
                    "reason=runaway", "runaway_by=tree", "bound=1000", f"processes={depth}", "root_pid=2000",
                ):
                    self.assertIn(f" {field} ", line)
                self.assertLess(line.index(" runaway_by="), line.index(" local_processes="))
                self.assertNotIn(" class=", line)
                self.assertEqual(daemon.record["runaway_kills"], 1)
                self.assertEqual(daemon.record["kills"], 1)
                self.assertEqual(daemon.record["recent"][0]["runaway_by"], "tree")
                self.assertEqual(daemon.record["recent"][0]["runaway_bound"], 1000)
        with self.subTest(depth=1000):
            daemon = Daemon([100], chain(1000))
            daemon.sample()
            self.assertEqual(daemon.fake.signals, [])
            self.assertEqual([line for line in daemon.lines if "memory_kill" in line], [])
            self.assertEqual(daemon.record.get("runaway_kills", 0), 0)

    def test_1001_agent_processes_sharing_one_command_line_across_small_trees_all_end(self):
        worktree = "/Users/anis/Projects/jarbird/.worktrees/w1"  # a declared root: its trees are workloads

        def spread(count):
            """`count` processes of one command line in trees of three, every third tree inside a workload."""
            return table_of(*(
                proc(3000 + i, 3000 + i - 1 if i % 3 else 400, 501, worktree if i // 3 % 3 == 0 else SCRATCH, 0.001,
                     "node fork.js")
                for i in range(count)
            ))

        with self.subTest(count=1001):
            daemon = Daemon([100], spread(1001))  # memory is 84 GiB over the floor
            daemon.sample()
            self.assertEqual(sorted(pid for _, pid in daemon.fake.signals), list(range(3000, 4001)))
            (line,) = [line for line in daemon.lines if "memory_kill" in line]
            for field in (
                "reason=runaway", "runaway_by=command", "bound=1000", "processes=1001", "root_pid=3000",
                'root="node fork.js"',
            ):
                self.assertIn(f" {field} ", line)
            self.assertEqual(daemon.record["runaway_kills"], 1)
        with self.subTest(count=1000):
            daemon = Daemon([100], spread(1000))
            daemon.sample()
            self.assertEqual(daemon.fake.signals, [])
            self.assertEqual([line for line in daemon.lines if "memory_kill" in line], [])

    def test_one_command_line_is_grouped_by_its_whole_text_and_never_by_a_missing_one(self):
        def singles(count, command, start):
            """`count` agent-user processes, each its own tree rooted at a pid that is no table row."""
            return [proc(start + i, 400, 501, SCRATCH, 0.001, command) for i in range(count)]

        rows = {
            "the same program with other arguments": (
                singles(1000, "node fork.js", 3000) + singles(1, "node other.js", 5000)
            ),
            "1001 rows whose command ps could not list": singles(1001, "", 3000),
        }
        for name, procs in rows.items():
            with self.subTest(name):
                daemon = Daemon([100], table_of(*procs))
                daemon.sample()
                self.assertEqual(daemon.fake.signals, [])
                self.assertEqual([line for line in daemon.lines if "memory_kill" in line], [])

    def test_a_second_runaway_is_decided_on_a_table_read_after_the_first_one_ended(self):
        def chain(first, command, cwd):
            return [
                proc(first + i, first + i - 1 if i else 400, 501, cwd, 0.001, command) for i in range(1001)
            ]

        table = table_of(*chain(2000, "node a.js", W1), *chain(5000, "node b.js", W1))
        daemon = Daemon([100], table)
        real = daemon.fake.signal

        def signal_then_reuse(pid, sig):
            real(pid, sig)
            # While the first runaway ended, another user's process took the second runaway's root pid.
            daemon.fake.base[5000] = proc(5000, 400, 502, SCRATCH, 0.001, "other user")

        daemon.fake.signal = signal_then_reuse
        daemon.io = daemon.fake.io()
        daemon.sample()
        self.assertFalse(any(pid == 5000 for _, pid in daemon.fake.signals))
        self.assertEqual(len(daemon.record["recent"]), 1)

    def test_a_runaway_counts_only_the_processes_other_runaways_leave_running(self):
        def chain(first, command):
            return [proc(first + i, first + i - 1 if i else 400, 501, W1, 0.001, command) for i in range(1001)]

        daemon = Daemon([100], table_of(*chain(2000, "node a.js"), *chain(5000, "node b.js")))
        daemon.sample()
        first, second = daemon.record["recent"]
        self.assertEqual((first["root_pid"], first["local_processes"]), (2000, 1001))
        self.assertEqual((second["root_pid"], second["local_processes"]), (5000, 0))
        self.assertEqual(daemon.record["runaway_kills"], 2)

    def test_a_command_runaway_overlapping_a_tree_runaway_ends_only_what_is_left(self):
        # One chain of 1001 is both a tree and a command runaway: the second is decided on what the first left.
        daemon = Daemon([100], table_of(*(
            proc(2000 + i, 2000 + i - 1 if i else 400, 501, SCRATCH, 0.001, "node fork.js") for i in range(1001)
        )))
        daemon.sample()
        (entry,) = daemon.record["recent"]
        self.assertEqual((entry["runaway_by"], entry["processes"], entry["root_pid"]), ("tree", 1001, 2000))

    def test_a_pid_another_process_takes_during_the_grace_gets_no_sigkill(self):
        reuse = {
            "another user's process": dataclasses.replace(proc(2500, 400, 502, SCRATCH, 0.001, "other"), started=2),
            "another process of the agent user": dataclasses.replace(
                proc(2500, 400, 501, SCRATCH, 0.001, "node new.js"), started=2
            ),
        }
        for name, replacement in reuse.items():
            with self.subTest(name):
                daemon = Daemon([100], table_of(*(
                    dataclasses.replace(
                        proc(2000 + i, 2000 + i - 1 if i else 400, 501, SCRATCH, 0.001, "node fork.js"), started=1
                    )
                    for i in range(1001)
                )), stubborn=[2400])
                real = daemon.fake.signal

                def signal_then_reuse(pid, sig):
                    real(pid, sig)
                    if pid == 2500 and sig == signal.SIGTERM:  # it exits on SIGTERM and its pid is taken at once
                        daemon.fake.dead.discard(2500)
                        daemon.fake.base[2500] = replacement

                daemon.fake.signal = signal_then_reuse
                daemon.io = daemon.fake.io()
                daemon.sample()
                self.assertEqual([pid for sig, pid in daemon.fake.signals if sig == signal.SIGKILL], [2400])
                self.assertEqual([sig for sig, pid in daemon.fake.signals if pid == 2500], [signal.SIGTERM])

    def test_a_pid_another_process_takes_before_the_first_signal_reaches_it_gets_no_sigterm(self):
        reuse = {
            "another user's process": dataclasses.replace(proc(2500, 400, 502, SCRATCH, 0.001, "other"), started=2),
            "another process of the agent user": dataclasses.replace(
                proc(2500, 400, 501, SCRATCH, 0.001, "node new.js"), started=2
            ),
        }
        for name, replacement in reuse.items():
            with self.subTest(name):
                daemon = Daemon([100], table_of(*(
                    dataclasses.replace(
                        proc(2000 + i, 2000 + i - 1 if i else 400, 501, SCRATCH, 0.001, "node fork.js"), started=1
                    )
                    for i in range(1001)
                )))
                real = daemon.fake.signal

                def signal_then_reuse(pid, sig):
                    real(pid, sig)
                    daemon.fake.base[2500] = replacement  # its pid is taken while the loop is still signalling

                daemon.fake.signal = signal_then_reuse
                daemon.io = daemon.fake.io()
                daemon.sample()
                self.assertEqual([sig for sig, pid in daemon.fake.signals if pid == 2500], [])
                self.assertEqual(len({pid for sig, pid in daemon.fake.signals}), 1000)

    def test_a_member_whose_start_the_sample_could_not_read_gets_no_signal_even_when_it_reads_the_same_again(self):
        for name, now_read in (("unread now too", lambda row: None), ("read now", lambda row: (row.ppid, 7, row.uid))):
            with self.subTest(name):
                daemon = Daemon([100], table_of(*(
                    proc(2000 + i, 2000 + i - 1 if i else 400, 501, SCRATCH, 0.001, "node fork.js") for i in range(1001)
                )), stubborn=[2400])
                table, identity = daemon.fake.table, daemon.fake.identity
                daemon.fake.table = lambda: {
                    pid: dataclasses.replace(row, started=None) if pid == 2400 else row for pid, row in table().items()
                }
                daemon.fake.identity = lambda pid: now_read(daemon.fake.base[pid]) if pid == 2400 else identity(pid)
                daemon.io = daemon.fake.io()
                daemon.sample()
                self.assertEqual([sig for sig, pid in daemon.fake.signals if pid == 2400], [])
                self.assertEqual(len({pid for sig, pid in daemon.fake.signals}), 1000)

    def test_depths_are_walked_once_per_row_for_both_rules(self):
        class Counting(dict):
            reads = 0

            def __getitem__(self, pid):
                Counting.reads += 1
                return super().__getitem__(pid)

        chain = Counting(table_of(*(
            proc(2000 + i, 2000 + i - 1 if i else 400, 501, SCRATCH, 0.001, "node fork.js") for i in range(1401)
        )))
        Counting.reads = 0
        found = runaways(chain, OWNERS, set())
        self.assertEqual([(r.by, r.count) for r in found], [("tree", 1401), ("command", 1401)])
        self.assertEqual(found[0].pids[:2], (3400, 3399))  # deepest first
        self.assertLess(Counting.reads, 20 * len(chain))  # each member's own ancestor walk would read ~1M rows

    def test_the_depths_of_a_table_with_loops_and_missing_parents_are_each_ancestor_count(self):
        rows = {pid: proc(pid, parent, 501, SCRATCH, 0, "x") for pid, parent in
                ((1, 9), (2, 1), (3, 4), (4, 5), (5, 3), (6, 4), (7, 7), (8, 6), (9, 0))}
        expected = {1: 1, 2: 2, 3: 2, 4: 2, 5: 2, 6: 3, 7: 0, 8: 4, 9: 0}  # counted by hand: ancestors, each once
        known = {}
        depths(rows, [8, 2, 3, 7, 6, 1, 5, 4, 9], known)
        self.assertEqual({pid: known[pid] for pid in expected}, expected)

    def test_a_runaway_whose_every_member_left_before_the_signal_is_no_kill(self):
        """Pins that a runaway whose every member was already gone when signalled records no kill, no kill line and no runaway count.

        Main ends nothing here either, so it passes before and after; it fails if the rule counts a kill that signalled no live process.
        """
        daemon = Daemon([100], table_of(*(
            proc(2000 + i, 2000 + i - 1 if i else 400, 501, SCRATCH, 0.001, "node fork.js") for i in range(1001)
        )))

        def gone(pid, sig):
            daemon.fake.signals.append((sig, pid))
            raise ProcessLookupError(pid)

        daemon.fake.signal = gone
        daemon.io = daemon.fake.io()
        daemon.sample()
        self.assertEqual([line for line in daemon.lines if "memory_kill" in line], [])
        self.assertEqual(daemon.record.get("runaway_kills", 0), 0)
        self.assertEqual(daemon.record.get("kills", 0), 0)
        self.assertEqual(daemon.record.get("recent", []), [])


class PsListingTest(unittest.TestCase):
    def test_the_table_reads_each_command_line_whole_so_long_lines_differing_late_are_distinct(self):
        prefix = "node " + "x" * 200
        with tempfile.TemporaryDirectory() as tmp:
            ps = Path(tmp) / "ps"
            # A ps that cuts the command at 40 characters unless it is asked for unlimited width (`ww`).
            ps.write_text(
                "#!/bin/sh\n"
                'case "$1" in\n'
                f'  -axwwo) printf "%s\\n" "1500 1 501 {prefix} a" "1501 1 501 {prefix} b";;\n'
                '  *) printf "%s\\n" "1500 1 501 node xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx" '
                '"1501 1 501 node xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx";;\n'
                "esac\n"
            )
            ps.chmod(0o755)
            args = types.SimpleNamespace(
                libproc="unused", vm_stat="unused", sysctl="unused", census_record=None, ps=str(ps)
            )
            readers = (lambda pid: 0, lambda pid: None, lambda pid: None, lambda pid: None)
            with (
                mock.patch("agent_tools.hosts.memory_floor.libproc_readers", return_value=readers),
                mock.patch("agent_tools.hosts.memory_floor.memory_readings", return_value=(None, None)),
                mock.patch("agent_tools.hosts.memory_floor.memorystatus_control", return_value=None),
            ):
                table = build_io(args, OWNERS).table()
        self.assertEqual({pid: p.command for pid, p in table.items()}, {1500: f"{prefix} a", 1501: f"{prefix} b"})


class CadenceTest(unittest.TestCase):
    def test_the_interval_is_fast_while_memory_falls_or_sits_near_the_floor(self):
        rows = [
            (31 * GIB, None, 0, 2),
            (33 * GIB, None, 0, 10),
            (50 * GIB, 53 * GIB, 0, 2),
            (50 * GIB, 51 * GIB, 0, 10),
            (60 * GIB, 60 * GIB, 1, 2),
        ]
        for available, previous, streak, expected in rows:
            with self.subTest(available=available / GIB, previous=previous, streak=streak):
                self.assertEqual(next_interval(LIMITS, available, previous, streak), expected)


class CommandTest(unittest.TestCase):
    def test_the_floor_daemon_is_a_row_of_the_command_table(self):
        lines = (ROOT / "lib" / "agent-tools.nix").read_text().splitlines()
        self.assertEqual(lines.count('    "memory-floor" = "hosts.memory_floor";'), 1)
        verdicts = json.loads((ROOT / "python/agent_tools/delivery/command_verdicts.json").read_text())
        self.assertIsNone(verdicts["memory-floor"])
        env = {**os.environ, "PYTHONPATH": str(ROOT / "python")}
        base = [sys.executable, "-m", "agent_tools.hosts.memory_floor"]
        top = subprocess.run(base + ["--help"], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(top.returncode, 0)
        self.assertIn("enforce", top.stdout)
        enforce = subprocess.run(base + ["enforce", "--help"], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(enforce.returncode, 0)
        self.assertNotIn("--watch-log", enforce.stdout)
        self.assertIn("--agent-session", enforce.stdout)


if __name__ == "__main__":
    unittest.main()
