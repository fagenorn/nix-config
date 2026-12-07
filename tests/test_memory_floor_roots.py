"""The memory floor never roots a tree at a process launchd started, and logs each refusal.

A process whose parent is launchd and whose program is a system one (`/usr/libexec/lsd`) is a
service a user's launchd domain runs: it is never a member of a workload, so it is never signalled,
and the tree below it is refused with one `refused_root` line.

Run: just agent-workflow-tests
"""

import dataclasses
import pathlib
import re
import tempfile
import unittest

from agent_tools.hosts.memory_floor import (
    Refused, _candidates, launchd_started, protected_pids, read_git_worktrees, selection,
)

from .test_memory_floor import GIB, LIMITS, OWNERS, SCRATCH, W1, W2, W4, Daemon, proc, table_of
from .test_memory_floor_classes import ClassIo, daemon_of, every_class, termed

TIER = "fast"

RUNNER = "_github-runner-jarbird"


class RootIo(ClassIo):
    """The class readings plus the oMLX pid and a table that grows once something has been signalled."""

    def __init__(self, *args, omlx=None, late=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.omlx = omlx
        self.late = dict(late or {})

    def omlx_pid(self):
        return self._read("omlx_pid") or self.omlx

    def _rows(self):
        found = super()._rows()
        if self.signals:
            found.update({
                pid: p if p.started is not None else dataclasses.replace(p, started=pid)
                for pid, p in self.late.items() if pid not in self.dead
            })
        return found

    def io(self):
        return dataclasses.replace(super().io(), omlx_pid=self.omlx_pid)


def daemon_of_roots(readings, table, **kwargs):
    daemon = daemon_of(readings, table)
    daemon.fake = RootIo(readings, table, **kwargs)
    daemon.io = daemon.fake.io()
    return daemon


def lsd(pid, ppid=1, uid=534, gib=0.1):
    return dataclasses.replace(
        proc(pid, ppid, uid, None, gib, "/usr/libexec/lsd"), executable="/usr/libexec/lsd"
    )


def refused_lines(daemon):
    return [line for line in daemon.lines if " refused_root " in line]


class RootTest(unittest.TestCase):
    def test_a_tree_rooted_at_a_launchd_service_is_refused_with_a_line_and_never_ended(self):
        table = every_class()
        table.update(
            table_of(
                lsd(800),
                proc(801, 800, 534, None, 20, "node worker"),
                proc(900, 1, 501, W1, 150, "omlx serve"),
                proc(901, 900, 501, W1, 30),
                proc(902, 1, 501, W2, 120, "agent-console serve"),
            )
        )
        daemon = daemon_of_roots([10], table, holders={710}, services={902}, omlx=900)
        daemon.sample(3)
        self.assertEqual([e["root_pid"] for e in daemon.record["recent"]], [720, 730, 710, 700, 601])
        signalled = {pid for _, pid in daemon.fake.signals}
        self.assertEqual(signalled & {600, 800, 801, 900, 901, 902}, set())
        lines = refused_lines(daemon)
        self.assertEqual(len(lines), 1)
        self.assertRegex(
            lines[0],
            r"2026-11-24T12:33:05\+00:00 refused_root reason=launchd_service owner=_github-runner-jarbird"
            r' root_pid=800 root="/usr/libexec/lsd" processes=2 tree_gib=20\.1\n',
        )
        self.assertTrue(re.fullmatch(r".*\n", lines[0]))

    def test_a_refused_tree_with_an_unread_footprint_logs_how_many_are_unread(self):
        table = table_of(dataclasses.replace(lsd(800), footprint=None), proc(801, 800, 534, None, 2, "node worker"))
        daemon = daemon_of_roots([40], table)
        daemon.sample(2)
        (line,) = refused_lines(daemon)
        self.assertRegex(line, r" processes=2 tree_gib=2\.0 unread=1\n$")

    def test_the_root_stops_below_a_launchd_started_agent_process(self):
        table = table_of(
            dataclasses.replace(
                proc(810, 1, 501, W1, 0.2, "/usr/libexec/xpchelper"), executable="/usr/libexec/xpchelper"
            ),
            proc(811, 810, 501, W1, 3, "node vitest"),
        )
        found, refused = selection(table, OWNERS, protected_pids(table, None, set()))
        self.assertEqual(
            [(w.key, w.cls, w.root_pid, w.pids) for w in found],
            [("agent:" + W1, "agent_run", 811, (811,))],
        )
        self.assertEqual(
            refused,
            [Refused("anis", 810, "/usr/libexec/xpchelper", (810,), int(0.2 * 1024**3))],
        )

    def test_launchd_started_needs_launchd_as_parent_and_a_system_program(self):
        rows = (
            ("/usr/libexec/lsd", "/usr/libexec/lsd", 1, True),
            ("/System/Library/Frameworks/Security.framework/trustd", None, 1, True),
            ("/usr/sbin/cfprefsd agent", None, 1, True),
            ("/sbin/thing", None, 1, True),
            ("/bin/zsh -c x", "/bin/zsh", 1, False),
            ("/usr/bin/make", "/usr/bin/make", 1, False),
            ("/nix/store/x-node/bin/node", None, 1, False),
            ("/usr/libexec/lsd", "/usr/libexec/lsd", 600, False),
            ("node", "/usr/libexec/odd", 1, True),
            ("/usr/bin/ssh-agent -l", "/usr/bin/ssh-agent", 1, True),
            ("/usr/bin/ssh-agent -l", "/usr/bin/ssh-agent", 600, False),
            ("/usr/bin/ssh-add", "/usr/bin/ssh-add", 1, False),
        )
        for command, executable, ppid, expected in rows:
            with self.subTest(command=command, executable=executable, ppid=ppid):
                made = dataclasses.replace(proc(5, ppid, 534, None, 0, command), executable=executable)
                self.assertIs(launchd_started(made), expected)

    def test_a_runner_s_ssh_agent_started_by_its_launchd_is_refused_and_never_ended(self):
        agent = dataclasses.replace(
            proc(820, 1, 534, None, 0.3, "/usr/bin/ssh-agent -l"), executable="/usr/bin/ssh-agent"
        )
        table = table_of(*every_class().values(), agent)
        daemon = daemon_of_roots([10], table, holders={710})
        daemon.sample(3)
        self.assertEqual([e["root_pid"] for e in daemon.record["recent"]], [720, 730, 710, 700, 601])
        self.assertNotIn(820, {pid for _, pid in daemon.fake.signals})
        self.assertEqual(len(refused_lines(daemon)), 1)
        self.assertIn("root_pid=820", refused_lines(daemon)[0])

    def test_a_refused_tree_logs_once_while_it_stays_and_again_after_it_returns(self):
        table = table_of(lsd(800), proc(801, 800, 534, None, 2), proc(720, 1, 501, W1, 3, "node vitest run"))
        daemon = daemon_of_roots([40], table)
        daemon.sample(1)
        daemon.sample(1)
        self.assertEqual(len(refused_lines(daemon)), 1)
        gone = {pid: daemon.fake.base.pop(pid) for pid in (800, 801)}
        daemon.sample(1)
        daemon.fake.base.update(gone)
        daemon.sample(1)
        self.assertEqual(len(refused_lines(daemon)), 2)
        self.assertEqual(daemon.fake.signals, [])

    def test_a_small_runner_owned_refused_root_is_logged(self):
        daemon = daemon_of_roots([40], table_of(lsd(800, gib=0.5)))
        daemon.sample(1)
        lines = refused_lines(daemon)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].endswith('root_pid=800 root="/usr/libexec/lsd" processes=1 tree_gib=0.5\n'))
        self.assertEqual(daemon.fake.signals, [])

    def test_a_refused_root_found_on_a_re_read_after_a_kill_is_logged(self):
        table = table_of(proc(720, 1, 501, W1, 4, "node vitest run"), proc(730, 1, 501, W4, 3, "cargo test"))
        late = table_of(lsd(800), proc(801, 800, 534, None, 0.4))
        daemon = daemon_of_roots([10], table, late=late)
        daemon.sample(3)
        self.assertEqual(termed(daemon)[0], 720)
        lines = refused_lines(daemon)
        self.assertEqual(len(lines), 1)
        self.assertIn("root_pid=800 ", lines[0])
        self.assertIn("processes=2 ", lines[0])
        kill_at = next(i for i, line in enumerate(daemon.lines) if " memory_kill " in line)
        self.assertGreater(daemon.lines.index(lines[0]), kill_at)
        self.assertEqual({pid for _, pid in daemon.fake.signals} & {800, 801}, set())


class GitDirectoryTest(unittest.TestCase):
    def test_a_1000_deep_ppid_1_chain_in_a_worktree_git_directory_is_ended_under_the_floor(self):
        depth = 1000  # at the runaway bound, not over it: only the floor ends it
        git_dir = "/Users/anis/Projects/nix-config/.git/worktrees/issue-2372"
        chain = [proc(10 + i, 1 if i == 0 else 9 + i, 501, git_dir, 20 / depth) for i in range(depth)]
        pids = {p.pid for p in chain}
        table = table_of(*chain)
        found, refused = selection(table, OWNERS, protected_pids(table, None, set()))
        self.assertEqual([(w.key, w.root_pid, set(w.pids)) for w in found], [("agent:" + git_dir, 10, pids)])
        self.assertEqual(refused, [])

        # 20 GiB is under the 24 GiB run bound, so only the floor, after its third low sample, ends the chain.
        daemon = daemon_of_roots([10, 10, 10, 40], table)
        daemon.sample(2)
        self.assertEqual(daemon.fake.signals, [])
        daemon.sample()
        self.assertEqual({pid for _, pid in daemon.fake.signals}, pids)
        kills = [line for line in daemon.lines if " memory_kill " in line]
        self.assertEqual(len(kills), 1)
        self.assertIn(" reason=floor ", kills[0])
        self.assertIn(f" workload=agent:{git_dir} root_pid=10 ", kills[0])
        self.assertIn(" processes=1000 ", kills[0])

    def test_only_a_directory_below_a_worktrees_directory_is_a_worktree(self):
        with tempfile.TemporaryDirectory() as temp:
            worktrees = pathlib.Path(temp, "project", ".git", "worktrees")
            worktrees.mkdir(parents=True)
            pattern = str(worktrees / "*")
            (worktrees / "stray-file").write_text("left behind")
            (worktrees / "dangling").symlink_to(pathlib.Path(temp, "missing"))
            self.assertEqual(read_git_worktrees([pattern]), set())
            (worktrees / "issue-1").mkdir()
            self.assertEqual(read_git_worktrees([pattern]), {str(worktrees / "issue-1")})

    def test_a_process_in_the_common_git_directory_is_a_workload_only_while_its_project_has_a_worktree(self):
        common = "/Users/anis/Projects/nix-config/.git"
        table = table_of(proc(10, 1, 501, common + "/objects", 120))
        protected = protected_pids(table, None, set())
        has_one = {common + "/worktrees/x"}
        other = {"/Users/anis/Projects/ninfer/.git/worktrees/x"}
        for reading, key in ((has_one, "agent:" + common), (set(), None), (other, None)):
            with self.subTest(reading=sorted(reading)):
                found, _ = selection(table, OWNERS, protected, git_worktrees=reading)
                self.assertEqual([w.key for w in found], [key] if key else [])

        for reading, signalled in ((has_one, {10}), (set(), set())):
            with self.subTest(sampled=sorted(reading)):
                daemon = daemon_of_roots([10], table)
                daemon.io = dataclasses.replace(daemon.io, git_worktrees=lambda reading=reading: set(reading))
                daemon.sample(3)
                self.assertEqual({pid for _, pid in daemon.fake.signals}, signalled)

    def test_a_kill_counts_the_local_process_in_an_active_common_git_directory(self):
        common = "/Users/anis/Projects/nix-config/.git"
        table = table_of(proc(10, 1, 501, common + "/objects", 1), proc(20, 1, 501, W1, 150))
        for reading, left in (({common + "/worktrees/x"}, 1), (set(), 0)):
            with self.subTest(sampled=sorted(reading)):
                daemon = daemon_of_roots([10], table)
                daemon.io = dataclasses.replace(daemon.io, git_worktrees=lambda reading=reading: set(reading))
                daemon.sample(3)
                self.assertEqual(
                    [(e["root_pid"], e["local_processes"]) for e in daemon.record["recent"]], [(20, left)]
                )


def started(pid, ppid, cwd, start):
    return dataclasses.replace(proc(pid, ppid, 501, cwd, 1), started=start)


def members_of(found):
    return {w.key: set(w.pids) for w in found.workloads}


class OrphanTest(unittest.TestCase):
    def test_a_member_keeps_its_workload_after_its_parent_dies_and_a_reused_pid_does_not(self):
        first = table_of(
            started(10, 1, W1, 1_000), started(20, 10, SCRATCH, 2_000), started(21, 20, SCRATCH, 3_000)
        )
        second = {
            "the same start": table_of(started(20, 1, SCRATCH, 2_000), started(21, 20, SCRATCH, 3_000)),
            # Pid 20 died and another process took its pid; its surviving child 21 went to pid 1.
            "a different start": table_of(started(20, 1, SCRATCH, 2_001), started(21, 1, SCRATCH, 3_000)),
        }
        wanted = {"the same start": {"agent:" + W1: {20, 21}}, "a different start": {"agent:" + W1: {21}}}

        for name, table in second.items():
            with self.subTest(name):
                daemon = daemon_of_roots([40], first)
                sample = lambda: _candidates(LIMITS, daemon.io, OWNERS, daemon.loop, daemon.record, daemon.lines.append)
                self.assertEqual(members_of(sample()), {"agent:" + W1: {10, 20, 21}})
                daemon.fake.base = dict(table)
                self.assertEqual(members_of(sample()), wanted[name])

        self.assertEqual(selection(second["the same start"], OWNERS, protected_pids(second["the same start"], None, set()))[0], [])

    def test_an_orphan_that_changes_root_keeps_its_parent_history_and_its_new_workload_in_the_scratch(self):
        first = table_of(started(10, 1, W1, 1_000), started(20, 10, W1, 2_000))
        daemon = daemon_of_roots([40], first)
        sample = lambda: _candidates(LIMITS, daemon.io, OWNERS, daemon.loop, daemon.record, daemon.lines.append)
        self.assertEqual(members_of(sample()), {"agent:" + W1: {10, 20}})
        # Its parent dies and it moves to another root, then out of every root: it is still the orphan of that root.
        for cwd, wanted in ((W2, "agent:" + W2), (SCRATCH, "agent:" + W2), (SCRATCH, "agent:" + W2)):
            daemon.fake.base = table_of(started(20, 1, cwd, 2_000))
            self.assertEqual(members_of(sample()), {wanted: {20}})

    def test_an_orphan_below_a_live_verify_slot_holder_stays_in_its_verify_run(self):
        holder = dataclasses.replace(started(710, 1, SCRATCH, 1_000), command=every_class()[710].command)
        first = table_of(holder, started(711, 710, SCRATCH, 2_000), started(712, 711, SCRATCH, 3_000))
        daemon = daemon_of_roots([40], first, holders={710})
        sample = lambda: _candidates(LIMITS, daemon.io, OWNERS, daemon.loop, daemon.record, daemon.lines.append)

        def groups():
            return [(w.key, w.cls, w.holder, set(w.pids)) for w in sample().workloads]

        key = "agent:holder:710"
        self.assertEqual(groups(), [(key, "verify_run", 710, {710, 711, 712})])
        # The shell between the holder and its worker dies: the worker is a child of pid 1 and keeps its run.
        daemon.fake.base = table_of(holder, started(712, 1, SCRATCH, 3_000))
        for _ in range(2):
            self.assertEqual(groups(), [(key, "verify_run", 710, {710, 712})])

    def test_an_orphan_in_a_root_below_a_live_verify_slot_holder_stays_in_its_verify_run(self):
        holder = dataclasses.replace(started(710, 1, SCRATCH, 1_000), command=every_class()[710].command)
        first = table_of(holder, started(711, 710, SCRATCH, 2_000), started(712, 711, W1, 3_000))
        daemon = daemon_of_roots([40], first, holders={710})
        sample = lambda: _candidates(LIMITS, daemon.io, OWNERS, daemon.loop, daemon.record, daemon.lines.append)

        def of_worker():
            return [(w.key, w.cls, w.holder) for w in sample().workloads if 712 in w.pids]

        self.assertEqual(of_worker(), [("agent:" + W1, "verify_run", 710)])
        # The shell between the holder and a worker whose cwd is in a root dies: the run is still the holder's.
        daemon.fake.base = table_of(holder, started(712, 1, W1, 3_000))
        for _ in range(3):
            self.assertEqual(of_worker(), [("agent:" + W1, "verify_run", 710)])

    def test_an_orphan_that_is_a_launchd_program_by_name_keeps_the_workload_it_was_remembered_in(self):
        agent = dataclasses.replace(
            started(20, 10, SCRATCH, 2_000), command="/usr/bin/ssh-agent -l", executable="/usr/bin/ssh-agent"
        )
        daemon = daemon_of_roots([40], table_of(started(10, 1, W1, 1_000), agent))
        sample = lambda: _candidates(LIMITS, daemon.io, OWNERS, daemon.loop, daemon.record, daemon.lines.append)
        self.assertEqual(members_of(sample()), {"agent:" + W1: {10, 20}})
        daemon.fake.base = table_of(dataclasses.replace(agent, ppid=1))
        self.assertEqual(members_of(sample()), {"agent:" + W1: {20}})
        # A daemon the user's launchd started, never remembered below a parent, stays refused.
        daemon.fake.base = table_of(dataclasses.replace(agent, ppid=1, started=2_001))
        self.assertEqual(members_of(sample()), {})

    def test_an_orphan_below_a_replacement_holder_that_reused_the_old_holders_pid_is_not_in_its_run(self):
        holder = dataclasses.replace(started(710, 1, SCRATCH, 1_000), command=every_class()[710].command)
        first = table_of(holder, started(711, 710, SCRATCH, 2_000), started(712, 711, SCRATCH, 3_000))
        daemon = daemon_of_roots([40], first, holders={710})
        sample = lambda: _candidates(LIMITS, daemon.io, OWNERS, daemon.loop, daemon.record, daemon.lines.append)
        sample()
        # The run ended and a new one took its pid; the old worker lost its shell and survived.
        daemon.fake.base = table_of(dataclasses.replace(holder, started=5_000), started(712, 1, SCRATCH, 3_000))
        found = {(w.cls, w.holder): set(w.pids) for w in sample().workloads}
        self.assertEqual(found, {("verify_run", 710): {710}, ("agent_run", 0): {712}})

    def test_a_session_s_own_program_stays_in_the_session_class_after_its_session_dies(self):
        session = dataclasses.replace(started(10, 1, W1, 1_000), command="claude --session-id s1")
        helper = dataclasses.replace(started(20, 10, W1, 2_000), command="node mcp-server --stdio")
        daemon = daemon_of_roots([40], table_of(session, helper, started(21, 20, W1, 3_000)))
        sample = lambda: _candidates(LIMITS, daemon.io, OWNERS, daemon.loop, daemon.record, daemon.lines.append)

        def classes():
            return {(w.key, w.cls): set(w.pids) for w in sample().workloads}

        self.assertEqual(classes(), {("agent:" + W1, "agent_session"): {10, 20, 21}})
        daemon.fake.base = table_of(dataclasses.replace(helper, ppid=1), started(21, 20, W1, 3_000))
        for _ in range(2):
            self.assertEqual(classes(), {("agent:" + W1, "agent_session"): {20, 21}})

    def test_a_process_that_never_lost_a_parent_keeps_no_workload_once_it_leaves_its_match(self):
        common = "/Users/anis/Projects/nix-config/.git"
        rows = (
            ("it left its root", "agent:" + W1, W1, set(), SCRATCH, set()),
            (
                "its project's last worktree went", "agent:" + common, common + "/objects",
                {common + "/worktrees/x"}, common + "/objects", set(),
            ),
        )
        for name, key, first_cwd, first_reading, second_cwd, second_reading in rows:
            with self.subTest(name):
                reading = {"now": first_reading}
                daemon = daemon_of_roots([40], table_of(started(20, 1, first_cwd, 2_000)))
                daemon.io = dataclasses.replace(daemon.io, git_worktrees=lambda: set(reading["now"]))
                sample = lambda: _candidates(LIMITS, daemon.io, OWNERS, daemon.loop, daemon.record, daemon.lines.append)
                self.assertEqual(members_of(sample()), {key: {20}})
                # Already a child of pid 1 when it matched: nothing was lost, so nothing is kept.
                daemon.fake.base = table_of(started(20, 1, second_cwd, 2_000))
                reading["now"] = second_reading
                for _ in range(2):
                    self.assertEqual(members_of(sample()), {})

    def test_a_kept_workload_lasts_while_the_lost_parent_stays_lost(self):
        daemon = daemon_of_roots([40], table_of(started(10, 1, W1, 1_000), started(20, 10, SCRATCH, 2_000)))
        sample = lambda: _candidates(LIMITS, daemon.io, OWNERS, daemon.loop, daemon.record, daemon.lines.append)
        self.assertEqual(members_of(sample()), {"agent:" + W1: {10, 20}})
        daemon.fake.base = table_of(started(20, 1, SCRATCH, 2_000))
        for _ in range(3):
            self.assertEqual(members_of(sample()), {"agent:" + W1: {20}})


class UnattributedQuietTest(unittest.TestCase):
    def test_an_unattributed_tree_logs_once_only_when_large_many_or_six_samples_old(self):
        def tree(count, gib):
            """A chain of `count` agent-user processes in a scratch cwd, `gib` in all, rooted at pid 400."""
            return table_of(*(
                proc(400 + i, 400 + i - 1 if i else 1, 501, SCRATCH, gib / count, "sleep 30" if i == 0 else "node leaf")
                for i in range(count)
            ))

        def logged(daemon):
            return [line for line in daemon.lines if " unattributed_root " in line]

        with self.subTest("a small tree waits six samples"):
            daemon = Daemon([100], tree(1, 0.01))  # memory is well over the floor
            daemon.sample(5)
            self.assertEqual(logged(daemon), [])
            daemon.sample()
            self.assertEqual(len(logged(daemon)), 1)
            daemon.sample(3)
            self.assertEqual(len(logged(daemon)), 1)
        for name, count, gib in (("fifty processes", 50, 0.05), ("one GiB", 2, 1)):
            with self.subTest(name):
                daemon = Daemon([100], tree(count, gib))
                daemon.sample()
                self.assertEqual(len(logged(daemon)), 1)
                daemon.sample(3)
                self.assertEqual(len(logged(daemon)), 1)
        for name in ("table", "available"):
            with self.subTest(f"samples whose {name} could not be read break the run of six"):
                daemon = Daemon([100], tree(1, 0.01))
                daemon.sample()
                daemon.fake.broken.add(name)
                daemon.sample(4)
                daemon.fake.broken.clear()
                daemon.sample(5)  # five observations in a row since the break
                self.assertEqual(logged(daemon), [])
                daemon.sample()
                self.assertEqual(len(logged(daemon)), 1)
        with self.subTest("a root that leaves and returns starts its count again"):
            small = tree(1, 0.01)
            daemon = Daemon([100], small)
            daemon.sample(4)
            daemon.fake.base = {}
            daemon.sample()
            daemon.fake.base = small
            daemon.sample(5)
            self.assertEqual(logged(daemon), [])
            daemon.sample()
            self.assertEqual(len(logged(daemon)), 1)

    def test_a_sample_that_ends_a_runaway_counts_as_one_sample_of_an_unattributed_tree(self):
        def logged(daemon):
            return [line for line in daemon.lines if " unattributed_root " in line and " root_pid=9000 " in line]

        daemon = Daemon([100], table_of(proc(9000, 1, 501, SCRATCH, 0.01, "sleep 300")))
        for sample in range(1, 7):
            base = 10_000 * sample  # a new 1001-process agent chain in a workload: ended, then the table is read again
            daemon.fake.base.update({
                base + i: proc(base + i, base + i - 1 if i else 400, 501, W1, 0.001, "node fork.js")
                for i in range(1001)
            })
            daemon.sample()
            self.assertEqual(len([line for line in daemon.lines if "reason=runaway" in line]), sample)
            self.assertEqual(len(logged(daemon)), 1 if sample == 6 else 0, f"sample {sample}")

    def test_a_failed_table_read_after_a_runaway_kill_keeps_the_count_of_an_unattributed_tree(self):
        daemon = Daemon([100], table_of(proc(9000, 1, 501, SCRATCH, 0.01, "sleep 300")))
        daemon.sample(4)
        daemon.fake.base.update({
            10_000 + i: proc(10_000 + i, 10_000 + i - 1 if i else 400, 501, W1, 0.001, "node fork.js")
            for i in range(1001)
        })
        real = daemon.fake.signal

        def signal_then_break(pid, sig):
            real(pid, sig)
            daemon.fake.broken.add("table")  # the table read after the kill fails

        daemon.fake.signal = signal_then_break
        daemon.io = daemon.fake.io()
        daemon.sample()  # the fifth sample of the small tree
        daemon.fake.broken.clear()
        self.assertEqual([line for line in daemon.lines if " unattributed_root " in line], [])
        daemon.sample()  # the sixth
        self.assertEqual(len([line for line in daemon.lines if " unattributed_root " in line]), 1)


if __name__ == "__main__":
    unittest.main()
