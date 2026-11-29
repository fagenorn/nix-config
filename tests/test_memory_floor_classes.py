"""The memory floor ends trees by class: unslotted agent runs, verify runs, sessions, then CI jobs.

Each case runs `workloads` or `enforce_once` over a stubbed process table, with the verify-slot
holders and the table's lingering processes supplied through a `FakeIo` subclass.

Run: just agent-workflow-tests
"""

import contextlib
import dataclasses
import fcntl
import io
import json
import os
import re
import signal
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import verify_queue
from agent_tools.hosts import memory_floor_check
from agent_tools.hosts.memory_floor import (
    CLASSES,
    Proc,
    _is_verify_slot,
    holder_pids,
    local_processes,
    protected_pids,
    workloads,
)
from agent_tools.hosts.omlx_memory_watch import ReadingError

from .test_memory_floor import OWNERS, W1, W2, W3, W4, Daemon, FakeIo, proc, table_of, trees, w1_and_w2

TIER = "fast"

VERIFY = "/nix/store/abc-env/bin/python3 -I -m agent_tools.delivery.verify_slot run --wait-limit 600 -- just test"
RUNNER = "_github-runner-jarbird"


class ClassIo(FakeIo):
    """The base readings plus the verify-slot holder pids, and processes that stay in the table once ended."""

    def __init__(self, *args, holders=(), services=(), lingering=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.holder_set = set(holders)
        self.service_set = set(services)
        self.lingering = set(lingering)

    def holders(self):
        self._read("holders")
        return set(self.holder_set)

    def services(self):
        self._read("services")
        return set(self.service_set)

    def table(self):
        self._read("table")
        return {pid: p for pid, p in self.base.items() if pid not in self.dead or pid in self.lingering}

    def io(self):
        return dataclasses.replace(super().io(), holders=self.holders)


def daemon_of(readings, table, **kwargs):
    daemon = Daemon(readings, table)
    daemon.fake = ClassIo(readings, table, **kwargs)
    daemon.io = daemon.fake.io()
    return daemon


def ci_job():
    return [
        proc(600, 1, 534, None, 0, "/x/Runner.Listener run"),
        proc(601, 600, 534, None, 1, "/private/var/lib/github-runners/x/bin/Runner.Worker spawnclient 1 2"),
        proc(602, 601, 534, None, 7, "node build"),
    ]


def every_class():
    return table_of(
        *ci_job(),
        proc(700, 1, 501, W3, 6, "claude --session-id s1"),
        proc(710, 1, 501, W2, 0.1, VERIFY),
        proc(711, 710, 501, W2, 1, "just test"),
        proc(712, 711, 501, W2, 4, "node vitest"),
        proc(720, 1, 501, W1, 3, "node vitest run"),
        proc(730, 1, 501, W4, 2, "cargo test"),
    )


def termed(daemon):
    return [pid for sig, pid in daemon.fake.signals if sig == signal.SIGTERM]


class ClassOrderTest(unittest.TestCase):
    def test_under_the_floor_every_class_ends_in_order_and_the_ci_job_last(self):
        daemon = daemon_of([10], every_class(), holders={710})
        daemon.sample(3)
        self.assertEqual([e["root_pid"] for e in daemon.record["recent"]], [720, 730, 710, 700, 601])
        self.assertNotIn(600, termed(daemon))

    def test_workloads_name_each_group_s_class_and_root_it_at_the_work(self):
        table = every_class()
        table.update(
            table_of(
                proc(740, 1, 501, W1, 0.5, "claude --session-id s2"),
                proc(741, 740, 501, W1, 0, "/bin/zsh -c just verify"),
                proc(742, 741, 501, W1, 0.1, VERIFY),
                proc(743, 742, 501, W1, 2, "node vitest"),
            )
        )
        found = workloads(table, OWNERS, protected_pids(table, None, set()), {710, 742})
        self.assertEqual(
            {(w.key, w.cls, w.root_pid): set(w.pids) for w in found},
            {
                ("agent:" + W1, "agent_run", 720): {720, 741},
                ("agent:" + W1, "agent_session", 740): {740},
                ("agent:" + W1, "verify_run", 742): {742, 743},
                ("agent:" + W2, "verify_run", 710): {710, 711, 712},
                ("agent:" + W3, "agent_session", 700): {700},
                (f"ci:{RUNNER}:601", "ci_job", 601): {601, 602},
                (f"ci:{RUNNER}:orphans", "ci_job", 600): {600},
                ("agent:" + W4, "agent_run", 730): {730},
            },
        )
        indexes = [CLASSES.index(w.cls) for w in found]
        self.assertEqual(indexes, sorted(indexes))


class HolderTest(unittest.TestCase):
    def test_a_waiter_and_a_shell_naming_verify_slot_are_not_verify_runs(self):
        table = every_class()
        table.update(
            table_of(
                proc(715, 1, 501, W2, 0.05, VERIFY),
                dataclasses.replace(
                    proc(
                        716, 1, 501, W2, 0.05,
                        "/bin/zsh -c python3 -m agent_tools.delivery.verify_slot run -- x",
                    ),
                    executable="/bin/zsh",
                ),
            )
        )
        found = workloads(table, OWNERS, protected_pids(table, None, set()), {710, 716})
        runs = {(w.key, w.cls): w for w in found}
        self.assertLessEqual({715, 716}, set(runs[("agent:" + W2, "agent_run")].pids))
        self.assertEqual([w.root_pid for w in found if w.cls == "verify_run" and w.key == "agent:" + W2], [710])
        rows = {
            VERIFY: True,
            "python3 -m agent_tools.delivery.verify_slot run": True,
            "python3 -I -m agent_tools.delivery.verify_slot count": False,
            "python3 -c x -m agent_tools.delivery.verify_slot run": False,
            "/bin/zsh -c python3 -m agent_tools.delivery.verify_slot run": False,
        }
        for command, expected in rows.items():
            with self.subTest(command):
                self.assertIs(_is_verify_slot(Proc(1, 1, 501, command, None, 0)), expected)

    def test_a_holder_run_by_a_nix_wrapped_python_is_a_verify_run(self):
        wrapped = "/nix/store/abc-env/bin/.python3.13-wrapped"
        table = table_of(
            dataclasses.replace(
                proc(710, 1, 501, W2, 0.1, f"{wrapped} -I -m agent_tools.delivery.verify_slot run -- just test"),
                executable=wrapped,
            ),
            proc(711, 710, 501, W2, 4, "node vitest"),
            proc(720, 1, 501, W1, 1, "node vitest run"),
        )
        self.assertTrue(_is_verify_slot(table[710]))
        found = workloads(table, OWNERS, protected_pids(table, None, set()), {710})
        self.assertEqual(
            {(w.cls, w.root_pid): set(w.pids) for w in found},
            {("agent_run", 720): {720}, ("verify_run", 710): {710, 711}},
        )
        daemon = daemon_of([14], table, holders={710})
        daemon.sample(3)
        self.assertEqual([e["root_pid"] for e in daemon.record["recent"]][:1], [720])

    def test_a_holder_started_from_a_checkout_outside_every_root_by_a_login_shell_is_a_verify_run(self):
        table = table_of(
            *ci_job(),
            proc(749, 1, 501, "/Users/anis", 0, "-zsh"),
            proc(750, 749, 501, "/Users/anis/Projects/nix-config", 0.1, VERIFY),
            proc(751, 750, 501, "/Users/anis/Projects/nix-config", 0.3, "node vitest"),
            proc(752, 751, 501, "/Users/anis/Projects/nix-config", 0.2, "node worker"),
        )
        found = workloads(table, OWNERS, protected_pids(table, None, set()), {750})
        self.assertEqual(
            {(w.cls, w.root_pid): set(w.pids) for w in found if w.cls != "ci_job"},
            {("verify_run", 750): {750, 751, 752}},
        )
        daemon = daemon_of([10], table, holders={750})
        daemon.sample(3)
        self.assertEqual(daemon.fake.signals, [])  # the small run holds the CI job: it is seen
        self.assertEqual(local_processes(table, OWNERS, set(), (), {750}), 1)
        self.assertEqual(local_processes(table, OWNERS, set(), (), set()), 0)

    def test_two_holders_in_one_worktree_are_two_trees_and_only_the_larger_ends(self):
        table = table_of(
            proc(710, 1, 501, W2, 0.1, VERIFY),
            proc(711, 710, 501, W2, 1, "just test"),
            proc(712, 711, 501, W2, 4, "node vitest"),
            proc(750, 1, 501, W2, 0.1, VERIFY),
            proc(751, 750, 501, W2, 2, "node vitest"),
        )
        daemon = daemon_of([13, 13, 13, 18], table, holders={710, 750})
        daemon.sample(3)
        self.assertEqual(sorted(termed(daemon)), [710, 711, 712])
        self.assertEqual([e["root_pid"] for e in daemon.record["recent"]], [710])

    def test_holder_records_are_read_without_a_lock_and_fail_closed(self):
        long_lane, short_lane = verify_queue.LONG_LANE, verify_queue.SHORT_LANE
        with tempfile.TemporaryDirectory() as scratch:
            directory = Path(scratch) / "slots"
            directory.mkdir()
            (directory / verify_queue.slot_name(long_lane, 0)).write_text(
                '{"command": "x", "pid": 710, "repository": null}'
            )
            (directory / verify_queue.slot_name(long_lane, 1)).write_text("")
            (directory / verify_queue.slot_name(short_lane, 0)).write_text(
                '{"command": "y", "pid": 742, "repository": null}'
            )
            self.assertEqual(holder_pids(directory), {710, 742})
            self.assertEqual(holder_pids(Path(scratch) / "absent"), set())
            garbled = directory / verify_queue.slot_name(long_lane, 2)
            garbled.write_text("not json")
            self.assertEqual(holder_pids(directory), {710, 742})  # a leftover in a slot nobody holds
            held = os.open(garbled, os.O_RDWR)
            try:
                fcntl.flock(held, fcntl.LOCK_EX)
                with self.assertRaises(ReadingError):
                    holder_pids(directory)
            finally:
                os.close(held)
            garbled.unlink()
            os.symlink(directory / verify_queue.slot_name(long_lane, 0), directory / verify_queue.slot_name(long_lane, 3))
            with self.assertRaises(ReadingError):
                holder_pids(directory)
        daemon = daemon_of([10], w1_and_w2(), broken=("holders",))
        daemon.sample(3)
        self.assertEqual(daemon.fake.signals, [])
        self.assertIn("holders could not run", daemon.stderr.getvalue())


class HelpRuleTest(unittest.TestCase):
    def test_the_first_tree_in_order_ends_while_every_eligible_tree_together_could_reach_the_floor(self):
        daemon = Daemon([13, 13, 13, 14, 15.5, 16.5], trees(2.0, 1.5, 1.0))
        daemon.sample(3)
        self.assertEqual([e["root_pid"] for e in daemon.record["recent"]], [300, 310, 320])

    def test_nothing_ends_when_every_eligible_tree_together_could_not_reach_the_floor(self):
        daemon = Daemon([13], trees(2.0, 0.9))
        daemon.sample(3)
        self.assertEqual(daemon.fake.signals, [])
        (line,) = daemon.lines
        self.assertIn("floor_unmet available_gib=13.0 largest_gib=2.0", line)

    def test_a_ci_job_large_enough_alone_still_waits_for_the_local_runs(self):
        table = table_of(*ci_job(), proc(720, 1, 501, W1, 2), proc(730, 1, 501, W4, 2))
        daemon = daemon_of([10, 10, 10, 13, 17], table)
        daemon.sample(3)
        self.assertEqual([e["root_pid"] for e in daemon.record["recent"]], [720, 730])
        self.assertNotIn(601, termed(daemon))

    def over_the_bound(self):
        return table_of(
            proc(601, 1, 534, None, 1, "/private/var/lib/github-runners/x/bin/Runner.Worker spawnclient 1 2"),
            proc(602, 601, 534, None, 24, "node build"),
            proc(720, 1, 501, W1, 3, "node vitest run"),
        )

    def test_under_the_floor_a_ci_job_over_the_run_bound_still_waits_for_the_local_runs(self):
        daemon = daemon_of([10, 10, 10, 13, 40], self.over_the_bound())
        daemon.sample(1)
        self.assertEqual(daemon.fake.signals, [])
        daemon.sample(2)
        self.assertEqual(termed(daemon), [720, 602, 601])
        self.assertEqual([e["reason"] for e in daemon.record["recent"]], ["floor", "floor"])

    def test_a_run_bound_tree_over_the_floor_still_ends_at_once(self):
        daemon = daemon_of([40], self.over_the_bound())
        daemon.sample(1)
        self.assertEqual(termed(daemon), [602, 601])
        self.assertEqual([e["reason"] for e in daemon.record["recent"]], ["run_bound"])

    def test_a_ci_job_waits_while_an_ended_local_tree_is_still_in_the_table(self):
        table = table_of(*ci_job(), proc(720, 1, 501, W1, 3, "node vitest run"))
        daemon = daemon_of([10], table, lingering={720})
        daemon.sample(3)
        self.assertEqual(termed(daemon), [720])
        self.assertNotIn(601, [e["root_pid"] for e in daemon.record["recent"]])
        daemon.sample(1)
        self.assertEqual(termed(daemon), [720, 720])
        self.assertNotIn(601, [e["root_pid"] for e in daemon.record["recent"]])
        daemon.fake.lingering.clear()
        daemon.sample(1)
        self.assertEqual(termed(daemon)[2:], [602, 601])
        last = daemon.record["recent"][-1]
        self.assertEqual((last["root_pid"], last["reason"]), (601, "floor"))


class KillClassTest(unittest.TestCase):
    def kills(self, daemon):
        return [line for line in daemon.lines if " memory_kill " in line]

    def test_each_kill_line_names_its_class_and_the_local_processes_left(self):
        daemon = daemon_of([10], every_class(), holders={710})
        daemon.sample(3)
        found = [
            re.search(r" class=(\S+) local_processes=(\d+)\n$", line).groups() for line in self.kills(daemon)
        ]
        self.assertEqual(
            found,
            [("agent_run", "5"), ("agent_run", "4"), ("verify_run", "1"), ("agent_session", "0"), ("ci_job", "0")],
        )
        self.assertEqual(
            [e["class"] for e in daemon.record["recent"]],
            ["agent_run", "agent_run", "verify_run", "agent_session", "ci_job"],
        )

    def test_a_run_bound_ci_kill_over_the_floor_counts_the_local_run_still_running(self):
        daemon = daemon_of([40], HelpRuleTest().over_the_bound())
        daemon.sample(1)
        (line,) = self.kills(daemon)
        self.assertIn("reason=run_bound", line)
        self.assertTrue(line.endswith(" class=ci_job local_processes=1\n"), line)

    def test_a_later_run_bound_kill_counts_a_run_ended_before_it_only_while_it_lingers(self):
        table = table_of(
            proc(601, 1, 534, None, 1, "/private/var/lib/github-runners/x/bin/Runner.Worker spawnclient 1 2"),
            proc(602, 601, 534, None, 24, "node build"),
            proc(720, 1, 501, W1, 25, "node vitest run"),
        )
        rows = {"exits": ({}, "0"), "lingers": ({"lingering": {720}}, "1")}
        for name, (kwargs, expected) in rows.items():
            with self.subTest(name):
                daemon = daemon_of([40], table, **kwargs)
                daemon.sample(1)
                agent, ci = self.kills(daemon)
                self.assertTrue(agent.endswith(" class=agent_run local_processes=0\n"), agent)
                self.assertTrue(ci.endswith(f" class=ci_job local_processes={expected}\n"), ci)

    def test_a_floor_ci_kill_beside_a_launchd_started_agent_process_in_a_root_counts_it_and_fails_ci_order(self):
        launchd = dataclasses.replace(
            proc(810, 1, 501, W1, 0.2, "/usr/libexec/xpchelper"), executable="/usr/libexec/xpchelper"
        )
        daemon = daemon_of([10], table_of(*ci_job(), launchd))
        daemon.sample(3)
        (line,) = self.kills(daemon)
        self.assertIn("reason=floor", line)
        self.assertTrue(line.endswith(" class=ci_job local_processes=1\n"), line)
        with tempfile.TemporaryDirectory() as scratch:
            log = Path(scratch) / "memory-floor.log"
            log.write_text(
                "2026-11-24T00:00:00+00:00 floor_start classes=agent_run,verify_run,agent_session,ci_job\n"
                + "".join(daemon.lines)
            )
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = memory_floor_check.main(
                    ["ci-order", "--log", str(log), "--now", "2026-12-02T00:00:00+00:00"]
                )
        self.assertEqual(code, 1, out.getvalue())
        answer = json.loads(out.getvalue())
        self.assertEqual(answer["verdict"], "not_met")
        (violation,) = answer["violations"]
        self.assertEqual((violation["root_pid"], violation["local_processes"]), (601, 1))


class SmallTreeTest(unittest.TestCase):
    def small_run_beside_the_bound(self):
        table = HelpRuleTest().over_the_bound()
        table[720] = proc(720, 1, 501, W1, 0.5, "node vitest run")
        return table

    def test_a_ci_job_waits_for_a_local_run_under_the_minimum_and_the_episode_is_unmet(self):
        table = table_of(*ci_job(), proc(720, 1, 501, W1, 0.5, "node vitest run"))
        daemon = daemon_of([10], table)
        daemon.sample(3)
        self.assertEqual(daemon.fake.signals, [])
        unmet = [line for line in daemon.lines if " floor_unmet " in line]
        self.assertEqual(len(unmet), 1)
        self.assertIn("floor_unmet available_gib=10.0 largest_gib=8.0", unmet[0])

    def test_under_the_floor_a_run_bound_ci_job_waits_for_a_local_run_under_the_minimum(self):
        daemon = daemon_of([10], self.small_run_beside_the_bound())
        daemon.sample(3)
        self.assertEqual(daemon.fake.signals, [])

    def test_over_the_floor_a_run_bound_ci_job_still_ends_beside_a_small_local_run(self):
        daemon = daemon_of([40], self.small_run_beside_the_bound())
        daemon.sample(1)
        self.assertEqual(termed(daemon), [602, 601])
        self.assertEqual([e["reason"] for e in daemon.record["recent"]], ["run_bound"])

    def test_a_small_session_holds_the_ci_job_but_not_an_earlier_agent_run(self):
        table = table_of(
            *ci_job(),
            proc(720, 1, 501, W1, 7, "node vitest run"),
            proc(700, 1, 501, W3, 0.5, "claude --session-id s1"),
        )
        daemon = daemon_of([10], table)
        daemon.sample(3)
        self.assertEqual(termed(daemon), [720])
        unmet = [i for i, line in enumerate(daemon.lines) if " floor_unmet " in line]
        kills = [i for i, line in enumerate(daemon.lines) if " memory_kill " in line]
        self.assertEqual(len(unmet), 1)
        self.assertEqual(len(kills), 1)
        self.assertGreater(unmet[0], kills[0])


class WrapperTest(unittest.TestCase):
    def session_started_verify(self, run_gib):
        """A session, the Bash tool's shell and `just` above a verify-slot holder with a child of `run_gib`."""
        return table_of(
            proc(740, 1, 501, W1, 0.5, "claude --session-id s2"),
            proc(741, 740, 501, W1, 0.01, "/bin/zsh -c just verify"),
            proc(744, 741, 501, W1, 0.01, "just verify"),
            proc(742, 744, 501, W1, 0.1, VERIFY),
            proc(743, 742, 501, W1, run_gib, "node vitest"),
        )

    def test_the_wrapper_a_session_starts_above_a_verify_run_does_not_hold_it_under_the_floor(self):
        daemon = daemon_of([5], self.session_started_verify(12), holders={742})
        daemon.sample(3)
        self.assertEqual(termed(daemon), [743, 742])
        self.assertEqual(
            [(e["class"], e["reason"]) for e in daemon.record["recent"]], [("verify_run", "floor")]
        )

    def test_under_the_floor_a_run_bound_verify_run_ends_despite_the_wrapper_above_it(self):
        daemon = daemon_of([10], self.session_started_verify(30), holders={742})
        daemon.sample(1)
        self.assertEqual(termed(daemon), [743, 742])
        self.assertEqual([e["reason"] for e in daemon.record["recent"]], ["run_bound"])

    def test_a_small_tree_beside_the_run_and_not_above_it_still_holds_it(self):
        table = self.session_started_verify(12)
        table[760] = proc(760, 1, 501, W2, 0.1, "node vitest run")
        daemon = daemon_of([5], table, holders={742})
        daemon.sample(3)
        self.assertEqual(daemon.fake.signals, [])

    def test_the_wrapper_does_not_let_a_ci_job_end_while_a_local_tree_is_left(self):
        table = self.session_started_verify(0.2)
        table.update(table_of(*ci_job()))
        daemon = daemon_of([10], table, holders={742})
        daemon.sample(3)
        self.assertEqual(daemon.fake.signals, [])

    def two_sessions_each_started_a_verify(self, first_gib, second_gib):
        """Two sessions, each in its own worktree, each with its own shell, `just` and verify-slot holder."""

        def chain(base, root, gib):
            return [
                proc(base, 1, 501, root, 0.5, f"claude --session-id s{base}"),
                proc(base + 1, base, 501, root, 0.01, "/bin/zsh -c just verify"),
                proc(base + 4, base + 1, 501, root, 0.01, "just verify"),
                proc(base + 2, base + 4, 501, root, 0.1, VERIFY),
                proc(base + 3, base + 2, 501, root, gib, "node vitest"),
            ]

        return table_of(*chain(740, W1, first_gib), *chain(840, W4, second_gib))

    def test_a_wrapper_does_not_hold_the_run_of_another_session_under_the_floor(self):
        daemon = daemon_of([5], self.two_sessions_each_started_a_verify(12, 10), holders={742, 842})
        daemon.sample(3)
        self.assertEqual(termed(daemon)[:2], [743, 742])
        self.assertEqual({e["class"] for e in daemon.record["recent"]}, {"verify_run"})

    def test_a_wrapper_does_not_hold_the_run_of_another_session_that_is_over_the_run_bound(self):
        daemon = daemon_of([10], self.two_sessions_each_started_a_verify(30, 30), holders={742, 842})
        daemon.sample(1)
        self.assertEqual(termed(daemon)[:2], [743, 742])
        self.assertEqual({e["reason"] for e in daemon.record["recent"]}, {"run_bound"})

    def test_a_wrapper_with_work_of_its_own_beside_the_run_still_holds_the_run_of_another_session(self):
        table = self.two_sessions_each_started_a_verify(12, 10)
        table[790] = proc(790, 741, 501, W1, 0.1, "node vitest run")
        daemon = daemon_of([5], table, holders={742, 842})
        daemon.sample(3)
        self.assertEqual([pid for pid in termed(daemon) if pid in (842, 843)], [])


    def piped(self, first_gib, second_gib, command="tail -n 50"):
        """The two-session table with `just verify 2>&1 | <command>`: the filter is a sibling of `just`."""
        table = self.two_sessions_each_started_a_verify(first_gib, second_gib)
        table[745] = proc(745, 741, 501, W1, 0.001, command)
        table[845] = proc(845, 841, 501, W4, 0.001, command)
        return table

    def test_a_pipe_filter_beside_just_does_not_make_the_wrapper_hold_the_runs_under_the_floor(self):
        daemon = daemon_of([5], self.piped(12, 10), holders={742, 842})
        daemon.sample(3)
        self.assertEqual(termed(daemon)[:2], [743, 742])
        self.assertEqual({e["class"] for e in daemon.record["recent"]}, {"verify_run"})

    def test_a_pipe_filter_beside_just_does_not_make_the_wrapper_hold_the_runs_over_the_run_bound(self):
        daemon = daemon_of([10], self.piped(30, 30), holders={742, 842})
        daemon.sample(1)
        self.assertEqual(termed(daemon)[:2], [743, 742])
        self.assertEqual({e["reason"] for e in daemon.record["recent"]}, {"run_bound"})

    def test_the_filters_an_agent_pipes_verify_output_through_do_not_hold_the_runs(self):
        for command in ("rg -i fail", "/opt/homebrew/bin/rg fail", "jq .", "less", "ugrep fail", "bat -p", "column -t", "nl"):
            with self.subTest(command=command):
                daemon = daemon_of([5], self.piped(12, 10, command), holders={742, 842})
                daemon.sample(3)
                self.assertEqual(termed(daemon)[:2], [743, 742])

    def test_a_program_that_is_no_filter_beside_just_still_holds_the_runs(self):
        daemon = daemon_of([5], self.piped(12, 10, "node vitest run"), holders={742, 842})
        daemon.sample(3)
        self.assertEqual(daemon.fake.signals, [])

    def test_a_filter_with_a_child_of_its_own_still_holds_the_runs(self):
        table = self.piped(12, 10)
        table[746] = proc(746, 745, 501, W1, 0.1, "node vitest run")
        daemon = daemon_of([5], table, holders={742, 842})
        daemon.sample(3)
        self.assertEqual([pid for pid in termed(daemon) if pid in (842, 843)], [])


class SessionHelperTest(unittest.TestCase):
    """A program a session itself starts, not through its shell, is the session's, never an unslotted run."""

    HELPERS = ("caffeinate -i -t 300", "node mcp-server --stdio")

    def session_chain(self, base, root, gib, helper):
        rows = [
            proc(base, 1, 501, root, 0.5, f"claude --session-id s{base}"),
            proc(base + 1, base, 501, root, 0.01, "/bin/zsh -c just verify"),
            proc(base + 4, base + 1, 501, root, 0.01, "just verify"),
            proc(base + 2, base + 4, 501, root, 0.1, VERIFY),
            proc(base + 3, base + 2, 501, root, gib, "node vitest"),
        ]
        if helper:
            rows += [proc(base + 8, base, 501, root, 0.05, helper), proc(base + 9, base + 8, 501, root, 0.05, "node child")]
        return rows

    def two_sessions(self, first_gib, second_gib, helper):
        return table_of(*self.session_chain(740, W1, first_gib, helper), *self.session_chain(840, W4, second_gib, helper))

    def test_a_session_s_helper_and_its_children_join_the_session_not_the_unslotted_runs(self):
        for helper in self.HELPERS:
            table = self.two_sessions(12, 10, helper)
            found = workloads(table, OWNERS, protected_pids(table, None, set()), {742, 842})
            self.assertEqual(
                {(w.key, w.cls, w.root_pid): set(w.pids) for w in found},
                {
                    ("agent:" + W1, "agent_session", 740): {740, 748, 749},
                    ("agent:" + W1, "agent_run", 741): {741, 744},
                    ("agent:" + W1, "verify_run", 742): {742, 743},
                    ("agent:" + W4, "agent_session", 840): {840, 848, 849},
                    ("agent:" + W4, "agent_run", 841): {841, 844},
                    ("agent:" + W4, "verify_run", 842): {842, 843},
                },
                helper,
            )

    def test_a_helper_of_a_session_outside_every_root_is_a_session_tree_too(self):
        table = table_of(
            proc(700, 1, 501, "/", 0.5, "claude --session-id s1"),
            proc(701, 700, 501, "/", 3, "node mcp-server --stdio"),
            proc(702, 701, 501, "/", 3, "node child"),
            proc(703, 700, 501, "/", 0, "/bin/zsh -c node vitest run"),
            proc(704, 703, 501, "/", 3, "node vitest run"),
        )
        found = workloads(table, OWNERS, protected_pids(table, None, set()))
        self.assertEqual(
            {(w.key, w.cls): set(w.pids) for w in found},
            {("agent:session:701", "agent_session"): {701, 702}, ("agent:session:703", "agent_run"): {703, 704}},
        )

    def test_work_the_session_starts_through_its_shell_is_still_an_unslotted_run(self):
        table = table_of(
            proc(700, 1, 501, W1, 0.5, "claude --session-id s1"),
            proc(701, 700, 501, W1, 0, "/bin/zsh -c node vitest run"),
            proc(702, 701, 501, W1, 3, "node vitest run"),
        )
        found = workloads(table, OWNERS, protected_pids(table, None, set()))
        self.assertEqual(
            {(w.cls, w.root_pid): set(w.pids) for w in found},
            {("agent_session", 700): {700}, ("agent_run", 701): {701, 702}},
        )

    def test_a_helper_beside_each_session_s_wrapper_does_not_hold_either_run_under_the_floor(self):
        for helper in self.HELPERS:
            daemon = daemon_of([5], self.two_sessions(12, 10, helper), holders={742, 842})
            daemon.sample(3)
            self.assertEqual(termed(daemon)[:2], [743, 742], helper)
            self.assertEqual({e["class"] for e in daemon.record["recent"]}, {"verify_run"}, helper)

    def test_a_helper_beside_each_session_s_wrapper_does_not_hold_either_run_over_the_run_bound(self):
        for helper in self.HELPERS:
            daemon = daemon_of([10], self.two_sessions(30, 30, helper), holders={742, 842})
            daemon.sample(1)
            self.assertEqual(termed(daemon)[:2], [743, 742], helper)
            self.assertEqual({e["reason"] for e in daemon.record["recent"]}, {"run_bound"}, helper)

    def test_an_idle_session_with_only_a_helper_does_not_hold_the_run_of_another_session(self):
        for helper in self.HELPERS:
            table = table_of(
                *self.session_chain(740, W1, 12, None),
                proc(840, 1, 501, W4, 0.5, "claude --session-id s840"),
                proc(848, 840, 501, W4, 0.05, helper),
            )
            daemon = daemon_of([5], table, holders={742})
            daemon.sample(3)
            self.assertEqual(termed(daemon), [743, 742], helper)

    def test_a_session_s_helper_with_a_verify_run_below_it_leaves_the_run_a_verify_run(self):
        table = table_of(
            proc(700, 1, 501, W1, 0.5, "claude --session-id s1"),
            proc(701, 700, 501, W1, 0.05, "node mcp-server --stdio"),
            proc(702, 701, 501, W1, 0.1, VERIFY),
            proc(703, 702, 501, W1, 2, "node vitest"),
        )
        found = workloads(table, OWNERS, protected_pids(table, None, set()), {702})
        self.assertEqual(
            {(w.cls, w.root_pid): set(w.pids) for w in found},
            {("agent_session", 700): {700, 701}, ("verify_run", 702): {702, 703}},
        )


class SwapIo(ClassIo):
    """A table whose two trees swap sizes once the first one is signalled."""

    def __init__(self, *args, swap, **kwargs):
        super().__init__(*args, **kwargs)
        self.swap = swap
        self.swapped = False

    def signal(self, pid, sig):
        super().signal(pid, sig)
        if not self.swapped:
            self.swapped = True
            for pid_, gib in self.swap.items():
                self.base[pid_] = dataclasses.replace(self.base[pid_], footprint=int(gib * (1 << 30)))


class RunBoundOrderTest(unittest.TestCase):
    def test_the_next_tree_over_the_bound_is_chosen_from_the_table_read_after_the_kill(self):
        table = table_of(
            proc(720, 1, 501, W1, 30, "node vitest run"),
            proc(730, 1, 501, W4, 28, "node vitest run"),
            proc(740, 1, 501, W2, 26, "node vitest run"),
        )
        daemon = daemon_of([40], table)
        daemon.fake = SwapIo([40], table, swap={730: 25, 740: 29})
        daemon.io = daemon.fake.io()
        daemon.sample(1)
        self.assertEqual([e["root_pid"] for e in daemon.record["recent"]], [720, 740, 730])
        self.assertEqual([e["reason"] for e in daemon.record["recent"]], ["run_bound"] * 3)


if __name__ == "__main__":
    unittest.main()
