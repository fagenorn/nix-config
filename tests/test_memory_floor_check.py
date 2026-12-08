"""The eleven-m5 memory floor's post-deploy verify check: a quiet week, the held priority and a session kill.

Runs `agent_tools.hosts.memory_floor_check` and its committed wrapper as children against scratch
record, state and reports directories: when the week is not yet, met or not met (a panic report or
an oMLX jetsam exit after the floor started), and when the priority record shows the declared
value held without a reset, and when the log holds a run-bound kill of an agent session tree.
Run: just agent-workflow-tests
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from agent_tools.hosts.omlx_memory_watch import kill_line

TIER = "fast"

ROOT = Path(__file__).resolve().parent.parent
WRAPPER = "home/common/verify-pending/checks/memory-floor"
SINCE = "2026-11-25T12:00:00+00:00"
DAYS = ["2026-11-25", "2026-11-26", "2026-11-27", "2026-11-28", "2026-11-29", "2026-11-30", "2026-12-01"]
PANIC = "panic-full-2026-11-24-045716.0002.panic"
LATER_PANIC = "panic-full-2026-11-28-101500.0002.panic"


THROUGH_DEC_5 = DAYS + ["2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05"]
THROUGH_DEC_13 = [(date(2026, 11, 25) + timedelta(days=offset)).isoformat() for offset in range(19)]
ANCHOR_ENV = "VERIFY_PENDING_ANCHOR"
ANCHOR = "2026-11-29T00:00:00+00:00"


def stamp(day):
    return datetime.fromisoformat(f"{day}T12:00:00+00:00").timestamp()


def peaks_line(day, exits=0, ats=None, earliest=None):
    """One finished day of the watcher's peaks file: its exits and, when known, the time of each and the time of the
    sample before it (by default the exit's own time, as when no sample was missed)."""
    return {"day": day, "jetsam_exits": exits,
            **({} if ats is None else {"jetsam_exit_ats": ats, "jetsam_exit_earliest_ats": earliest or ats})}


def watcher_state(day, exits=0, ats=None, observed=None, earliest=None):
    """The watcher's state for `day`: its exits and the time of its last sample (by default noon of `day`)."""
    return {**peaks_line(day, exits, ats, earliest),
            "last_sample": {"day": day, "line": {"at": observed or f"{day}T12:00:00+00:00"}}}


def write_week(scratch, jetsam=None, state_jetsam=0, panics=None, days=DAYS, state_day="2026-12-02"):
    """A record, a peaks file over `days`, a watcher state at `state_day` and panic reports in `scratch`."""
    scratch.record.write_text(json.dumps({"since": SINCE}))
    lines = [peaks_line(day, (jetsam or {}).get(day, 0)) for day in days]
    (scratch.state / "memory-peaks.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
    (scratch.state / "memory-watch.json").write_text(json.dumps(watcher_state(state_day, state_jetsam)))
    for name, day in {PANIC: "2026-11-24", **(panics or {})}.items():
        path = scratch.reports / name
        path.write_text("panic")
        os.utime(path, (stamp(day), stamp(day)))


class Scratch(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name)
        self.record = self.scratch / "floor.json"
        self.state = self.scratch / "state"
        self.reports = self.scratch / "reports"
        self.state.mkdir()
        self.reports.mkdir()

    def child(self, *argv, wrapper=False, env=None):
        env = {**{key: value for key, value in os.environ.items() if key != ANCHOR_ENV},
               "PYTHONPATH": str(ROOT / "python"), "TZ": "UTC", **(env or {})}
        command = ([str(ROOT / WRAPPER)] if wrapper
                   else [sys.executable, "-m", "agent_tools.hosts.memory_floor_check"])
        return subprocess.run([*command, *argv], capture_output=True, text=True, env=env, cwd=ROOT if wrapper else self.scratch)

    def assert_unreadable(self, result):
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertTrue(result.stderr)


class WeekTest(Scratch):
    def arrange(self, jetsam=None, state_jetsam=0, panics=None, **more):
        write_week(self, jetsam, state_jetsam, panics, **more)

    def week(self, now="2026-12-02T13:00:00+00:00", extra=(), wrapper=False, env=None):
        return self.child("week", "--record", str(self.record), "--state-dir", str(self.state),
                          "--reports-dir", str(self.reports), "--now", now, *extra,
                          wrapper=wrapper, env=env)

    def anchored(self, anchor=ANCHOR, now="2026-12-06T13:00:00+00:00", **more):
        return self.week(now=now, extra=("--anchor", anchor), **more)

    def arrange_to_dec_5(self, **more):
        self.arrange(jetsam={"2026-11-27": 2}, panics={LATER_PANIC: "2026-11-28"},
                     days=THROUGH_DEC_5, state_day="2026-12-06", **more)

    def test_an_anchor_counts_the_week_from_it(self):
        self.arrange_to_dec_5()
        self.assertEqual(self.week(now="2026-12-06T13:00:00+00:00").returncode, 1)
        result = self.anchored()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "verdict": "met", "since": ANCHOR, "until": "2026-12-06T00:00:00+00:00",
            "panics": [], "jetsam_exits": 0})

    def test_an_anchor_week_is_not_yet_before_seven_days_from_it(self):
        self.arrange_to_dec_5()
        result = self.anchored(anchor="2026-11-30T00:00:00+00:00")
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "verdict": "not_yet", "since": "2026-11-30T00:00:00+00:00", "until": "2026-12-07T00:00:00+00:00"})

    def test_a_jetsam_exit_on_the_anchor_day_counts(self):
        self.arrange(jetsam={"2026-11-29": 1}, days=THROUGH_DEC_5, state_day="2026-12-06")
        result = self.anchored(anchor="2026-11-29T12:00:00+00:00", now="2026-12-07T13:00:00+00:00")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)["jetsam_exits"], 1)

    def test_a_late_run_counts_only_the_anchored_week(self):
        inside = "panic-full-2026-12-02-101500.0002.panic"
        after = "panic-full-2026-12-07-101500.0002.panic"
        rows = {
            "inside_and_after": ({"2026-12-03": 1, "2026-12-09": 4}, {inside: "2026-12-02", after: "2026-12-07"},
                                 1, [inside], 1),
            "after_only": ({"2026-12-09": 4}, {after: "2026-12-07"}, 0, [], 0),
        }
        for name, (jetsam, panics, code, found, exits) in rows.items():
            with self.subTest(name):
                shutil.rmtree(self.reports)
                self.reports.mkdir()
                self.arrange(jetsam=jetsam, panics=panics, days=THROUGH_DEC_13, state_day="2026-12-14")
                result = self.anchored(now="2026-12-14T13:00:00+00:00")
                self.assertEqual(result.returncode, code, result.stderr)
                answer = json.loads(result.stdout)
                self.assertEqual(answer["panics"], found)
                self.assertEqual(answer["jetsam_exits"], exits)

    # The anchor is 2026-11-29T12:00 here, so the week is [11-29T12:00, 12-06T12:00): an exit the watcher dated is
    # placed in it by its time, on the opening and the closing day alike.
    NOON = "2026-11-29T12:00:00+00:00"
    CLOSE = "2026-12-06T12:00:00+00:00"

    def arrange_timed(self, opening=(), closing=(), observed=None):
        """Peaks lines through 12-05 (the opening day's carrying `opening`, exits dated) and the watcher's state for the
        closing day carrying `closing`; every other day is quiet."""
        lines = [peaks_line(day, len(opening) if day == "2026-11-29" else 0,
                            list(opening) if day == "2026-11-29" else None) for day in THROUGH_DEC_5]
        (self.state / "memory-peaks.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
        (self.state / "memory-watch.json").write_text(json.dumps(
            watcher_state("2026-12-06", len(closing), list(closing), observed or "2026-12-06T15:00:00+00:00")))
        panic = self.reports / PANIC
        panic.write_text("panic")
        os.utime(panic, (stamp("2026-11-24"), stamp("2026-11-24")))

    def timed_week(self, **more):
        self.arrange_timed(**more)
        result = self.anchored(anchor=self.NOON, now="2026-12-07T13:00:00+00:00")
        return result.returncode, json.loads(result.stdout)

    def test_an_exit_before_the_anchor_on_its_own_day_is_not_counted(self):
        code, answer = self.timed_week(opening=["2026-11-29T09:00:00+00:00"])
        self.assertEqual((code, answer["verdict"], answer["jetsam_exits"]), (0, "met", 0))

    def test_an_exit_after_the_anchor_on_its_own_day_counts(self):
        code, answer = self.timed_week(opening=["2026-11-29T09:00:00+00:00", "2026-11-29T15:00:00+00:00"])
        self.assertEqual((code, answer["verdict"], answer["jetsam_exits"]), (1, "not_met", 1))

    def test_an_exit_at_or_after_the_end_on_the_closing_day_is_not_counted(self):
        code, answer = self.timed_week(closing=[self.CLOSE, "2026-12-06T13:00:00+00:00"])
        self.assertEqual((code, answer["verdict"], answer["jetsam_exits"]), (0, "met", 0))

    def test_an_exit_just_before_the_end_on_the_closing_day_counts(self):
        code, answer = self.timed_week(closing=["2026-12-06T11:59:59+00:00"])
        self.assertEqual((code, answer["verdict"], answer["jetsam_exits"]), (1, "not_met", 1))

    def test_an_exit_learned_of_after_the_end_in_a_gap_that_straddles_it_counts(self):
        # The watcher sampled until 01:00 on the closing day and resumed at 13:00: an exit it dates to 13:00 may have
        # happened at any time between, so inside the window.
        for name, closing, quiet in (
                ("same_day", "2026-12-06T13:00:00+00:00", "2026-12-06T01:00:00+00:00"),
                ("next_day", "2026-12-07T01:00:00+00:00", "2026-12-06T11:00:00+00:00")):
            with self.subTest(name):
                self.arrange_timed()
                days = THROUGH_DEC_5 + (["2026-12-06"] if name == "next_day" else [])
                (self.state / "memory-peaks.jsonl").write_text("".join(
                    json.dumps(peaks_line(day)) + "\n" for day in days))
                (self.state / "memory-watch.json").write_text(json.dumps(watcher_state(
                    closing[:10], 1, [closing], observed=closing, earliest=[quiet])))
                result = self.anchored(anchor=self.NOON, now="2026-12-08T13:00:00+00:00")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(
                    (json.loads(result.stdout)["verdict"], json.loads(result.stdout)["jetsam_exits"]), ("not_met", 1))

    def test_an_exit_whose_gap_began_at_the_end_is_not_counted(self):
        self.arrange_timed()
        (self.state / "memory-watch.json").write_text(json.dumps(watcher_state(
            "2026-12-06", 1, ["2026-12-06T13:00:00+00:00"], observed="2026-12-06T13:00:00+00:00",
            earliest=[self.CLOSE])))
        result = self.anchored(anchor=self.NOON, now="2026-12-07T13:00:00+00:00")
        self.assertEqual((result.returncode, json.loads(result.stdout)["jetsam_exits"]), (0, 0))

    def test_a_day_whose_exits_are_not_all_dated_counts_whole(self):
        lines = [peaks_line(day, 1 if day == "2026-11-29" else 0, [] if day == "2026-11-29" else None)
                 for day in THROUGH_DEC_5]
        self.arrange_timed()
        (self.state / "memory-peaks.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
        result = self.anchored(anchor=self.NOON, now="2026-12-07T13:00:00+00:00")
        self.assertEqual((result.returncode, json.loads(result.stdout)["jetsam_exits"]), (1, 1))

    def test_a_watcher_that_stopped_before_the_end_never_certifies_the_week(self):
        self.arrange_timed(observed="2026-12-06T01:00:00+00:00")
        result = self.anchored(anchor=self.NOON, now="2026-12-07T13:00:00+00:00")
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "verdict": "not_yet", "since": self.NOON, "until": self.CLOSE,
            "observed_until": "2026-12-06T01:00:00+00:00"})

    def test_a_watcher_state_that_names_no_last_sample_never_certifies_the_week(self):
        self.arrange_timed()
        (self.state / "memory-watch.json").write_text(json.dumps(peaks_line("2026-12-06")))
        result = self.anchored(anchor=self.NOON, now="2026-12-07T13:00:00+00:00")
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertIsNone(json.loads(result.stdout)["observed_until"])

    def test_a_stale_watcher_never_reads_as_a_quiet_week(self):
        self.arrange()
        result = self.anchored(now="2026-12-14T13:00:00+00:00")
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "verdict": "not_yet", "since": ANCHOR, "until": "2026-12-06T00:00:00+00:00",
            "unwatched": ["2026-12-03", "2026-12-04", "2026-12-05", "2026-12-06"]})

    def test_a_day_the_watcher_missed_is_not_a_quiet_one(self):
        self.arrange(days=[day for day in THROUGH_DEC_5 if day != "2026-12-02"], state_day="2026-12-06")
        result = self.anchored(now="2026-12-07T13:00:00+00:00")
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertEqual(json.loads(result.stdout)["unwatched"], ["2026-12-02"])

    def test_with_an_anchor_the_record_is_not_read(self):
        self.arrange_to_dec_5()
        self.record.unlink()
        result = self.anchored()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["verdict"], "met")

    def test_the_week_reads_the_anchor_from_the_environment(self):
        self.arrange_to_dec_5()
        result = self.week(now="2026-12-06T13:00:00+00:00", wrapper=True, env={ANCHOR_ENV: ANCHOR})
        self.assertEqual(result.returncode, 0, result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(answer["verdict"], "met")
        self.assertEqual(answer["since"], ANCHOR)

    def test_the_environment_anchor_beats_the_argument(self):
        self.arrange_to_dec_5()
        result = self.anchored(anchor="2026-11-20T00:00:00+00:00", env={ANCHOR_ENV: ANCHOR})
        self.assertEqual(result.returncode, 0, result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(answer["verdict"], "met")
        self.assertEqual(answer["since"], ANCHOR)

    def test_an_anchor_without_an_offset_is_unreadable(self):
        self.arrange_to_dec_5()
        self.assert_unreadable(self.anchored(anchor="2026-11-29T00:00:00"))

    def test_a_quiet_week_after_the_floor_started_is_met(self):
        self.arrange()
        result = self.week()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout),
                         {"verdict": "met", "since": SINCE, "panics": [], "jetsam_exits": 0})

    def test_the_week_is_not_yet_before_seven_days(self):
        self.arrange()
        result = self.week(now="2026-11-30T13:00:00+00:00")
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"verdict": "not_yet", "since": SINCE})

    def test_a_panic_after_the_floor_started_is_not_met(self):
        self.arrange(panics={LATER_PANIC: "2026-11-28"})
        result = self.week()
        self.assertEqual(result.returncode, 1, result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(answer["verdict"], "not_met")
        self.assertEqual(answer["panics"], [LATER_PANIC])

    def test_an_omlx_jetsam_exit_is_not_met(self):
        rows = {"a_peaks_line": {"jetsam": {"2026-11-27": 1}, "state_jetsam": 0},
                "todays_state": {"jetsam": None, "state_jetsam": 1}}
        for name, row in rows.items():
            with self.subTest(name):
                self.arrange(**row)
                result = self.week()
                self.assertEqual(result.returncode, 1, result.stderr)
                answer = json.loads(result.stdout)
                self.assertEqual(answer["verdict"], "not_met")
                self.assertEqual(answer["jetsam_exits"], 1)
                self.assertEqual(answer["panics"], [])

    def test_a_reports_dir_that_cannot_be_listed_is_unreadable_not_met(self):
        for name in ("missing", "not_a_directory"):
            with self.subTest(name):
                self.arrange(panics={LATER_PANIC: "2026-11-28"})
                shutil.rmtree(self.reports)
                if name == "not_a_directory":
                    self.reports.write_text("x")
                self.assert_unreadable(self.week())
                if self.reports.is_file():
                    self.reports.unlink()
                self.reports.mkdir(exist_ok=True)

    def test_a_missing_peaks_file_or_state_file_is_unreadable_not_met(self):
        for name in ("memory-peaks.jsonl", "memory-watch.json"):
            with self.subTest(name):
                self.arrange()
                (self.state / name).unlink()
                self.assert_unreadable(self.week())


class SessionKillTest(Scratch):
    ROOTED = "agent:/Users/anis/Projects/jarbird/.worktrees/w1"

    def kill(self, workload, at, pid=1, command="x", reason="run_bound", **extra):
        entry = {"at": at, "reason": reason, "owner": "anis", "root_pid": pid, "root_command": command,
                 "processes": 3, "tree_bytes": 30 * 2**30, "available_before_bytes": 2**30,
                 "available_after_bytes": 40 * 2**30, "signals": ["SIGTERM"], **extra}
        if workload is not None:
            entry["workload"] = workload
        return kill_line(entry)

    def arrange(self, *lines):
        self.log = self.scratch / "memory-floor.log"
        self.log.write_text("".join(lines))

    def session_kill(self, wrapper=False):
        return self.child("session-kill", "--log", str(self.log), wrapper=wrapper)

    def arrange_met(self):
        self.arrange(
            self.kill("agent:session:7000", "2026-11-27T08:00:00-08:00", reason="floor"),
            self.kill(self.ROOTED, "2026-11-27T08:30:00-08:00"),
            self.kill("agent:session:6100", "2026-11-27T09:00:00-08:00", pid=6100, command="node build.js"),
            self.kill("agent:session:7524", "2026-11-27T14:15:33-08:00", pid=7524, command="python3 probe.py"),
            "2026-11-27T14:16:00-08:00 floor_unmet available_gib=4.6 largest_gib=3.2\n",
        )

    def test_a_run_bound_kill_outside_every_root_is_met(self):
        self.arrange_met()
        result = self.session_kill()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "verdict": "met", "at": "2026-11-27T14:15:33-08:00", "workload": "agent:session:7524",
            "root_pid": 7524, "root": "python3 probe.py"})

    def test_no_run_bound_kill_outside_every_root_is_not_yet(self):
        forged = ("agent:/Users/anis/Projects/x\n2026-11-27T14:15:33-08:00 memory_kill reason=run_bound "
                  "owner=anis workload=agent:session:9 root_pid=9 root=\"x\"/.worktrees/w1")
        rows = {
            "only_other_kills": [
                self.kill("agent:session:7000", "2026-11-27T08:00:00-08:00", reason="floor"),
                self.kill(self.ROOTED, "2026-11-27T08:30:00-08:00"),
            ],
            "line_without_workload": [self.kill(None, "2026-11-27T09:00:00-08:00")],
            "forged_rooted_name": [self.kill(forged, "2026-11-27T10:00:00-08:00")],
        }
        for name, lines in rows.items():
            with self.subTest(name):
                self.arrange(*lines)
                if name == "forged_rooted_name":
                    self.assertEqual(self.log.read_text().count("\n"), 1)
                result = self.session_kill()
                self.assertEqual(result.returncode, 75, result.stderr)
                self.assertEqual(json.loads(result.stdout), {"verdict": "not_yet"})

    def test_a_missing_log_is_unreadable(self):
        missing = self.scratch / "absent.log"
        result = self.child("session-kill", "--log", str(missing))
        self.assert_unreadable(result)
        self.assertIn(str(missing), result.stderr)

    def test_the_wrapper_runs_the_session_kill_check(self):
        self.arrange_met()
        result = self.session_kill(wrapper=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("agent:session:7524", result.stdout)


    def test_a_session_kill_line_with_a_class_and_a_local_count_still_counts(self):
        line = self.kill(
            "agent:session:300", "2026-11-27T14:15:33-08:00", pid=300, command="node",
            **{"class": "agent_run", "local_processes": 0},
        )
        self.assertTrue(line.endswith(" class=agent_run local_processes=0\n"))
        self.arrange(line)
        result = self.session_kill()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["root_pid"], 300)


class CiOrderTest(Scratch):
    ANCHOR = "2026-11-20T00:00:00+00:00"
    START = f"{ANCHOR} floor_start classes=agent_run,verify_run,agent_session,ci_job\n"

    def kill(self, at, reason="floor", cls="ci_job", local=0, pid=601, unread=0):
        entry = {"at": at, "reason": reason, "owner": "anis", "workload": "ci:_runner:601", "root_pid": pid,
                 "root_command": "Runner.Worker", "processes": 2, "tree_bytes": 8 * 2**30,
                 "available_before_bytes": 10 * 2**30, "available_after_bytes": 18 * 2**30, "signals": "term"}
        if cls is not None:
            entry.update({"class": cls, "local_processes": local, "unread_processes": unread})
        return kill_line(entry)

    def arrange(self, *lines):
        self.log = self.scratch / "memory-floor.log"
        self.log.write_text("".join(lines))

    def ci_order(self, now="2026-11-28T00:00:00+00:00", wrapper=False):
        return self.child("ci-order", "--log", str(self.log), "--now", now, wrapper=wrapper)

    def arrange_met(self):
        self.arrange(
            self.START,
            self.kill("2026-11-20T01:00:00+00:00"),
            self.kill("2026-11-20T02:00:00+00:00", cls="agent_run", local=3, pid=300),
            self.kill("2026-11-20T03:00:00+00:00", reason="run_bound", local=1),
            self.kill("2026-11-20T04:00:00+00:00", cls=None),
        )

    def test_a_floor_ci_kill_with_no_local_process_left_is_met(self):
        self.arrange_met()
        result = self.ci_order()
        self.assertEqual(result.returncode, 0, result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual((answer["verdict"], answer["ci_floor_kills"], answer["violations"]), ("met", 1, []))

    def test_only_a_floor_ci_kill_inside_the_interval_with_a_local_process_left_is_a_violation(self):
        inside = "2026-11-21T00:00:00+00:00"
        before = self.kill("2026-11-19T23:00:00+00:00", local=2)
        after = self.kill("2026-11-27T01:00:00+00:00", local=2)
        self.arrange(before, self.START, self.kill(inside, local=2), after)
        result = self.ci_order()
        self.assertEqual(result.returncode, 1, result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(answer["verdict"], "not_met")
        self.assertEqual(answer["ci_floor_kills"], 1)
        self.assertEqual(answer["violations"], [{"at": inside, "root_pid": 601, "local_processes": 2}])
        self.arrange(before, self.START, after)
        result = self.ci_order()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_floor_ci_kill_with_unread_members_and_a_local_process_left_is_a_violation(self):
        inside = "2026-11-21T00:00:00+00:00"
        self.arrange(self.START, self.kill(inside, local=2, unread=3))
        result = self.ci_order()
        self.assertEqual(result.returncode, 1, result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(answer["violations"], [{"at": inside, "root_pid": 601, "local_processes": 2}])

    def test_no_floor_start_line_is_not_yet(self):
        self.arrange(self.kill("2026-11-21T00:00:00+00:00", local=2))
        result = self.ci_order()
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"verdict": "not_yet"})

    def test_before_the_interval_has_run_is_not_yet(self):
        self.arrange_met()
        result = self.ci_order(now="2026-11-23T00:00:00+00:00")
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"verdict": "not_yet", "since": self.ANCHOR})

    def test_a_missing_log_is_unreadable(self):
        result = self.child("ci-order", "--log", str(self.scratch / "absent.log"))
        self.assert_unreadable(result)

    def test_the_wrapper_runs_the_ci_order_check(self):
        self.arrange_met()
        result = self.ci_order(wrapper=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["verdict"], "met")


class PriorityTest(Scratch):
    def priority(self):
        return self.child("priority", "--record", str(self.record))

    def test_the_priority_check_reads_the_record(self):
        def record(kernel, declared, reads, resets, error=None, pid=73552):
            return {"since": SINCE, "omlx_pid": pid, "omlx_kernel_priority": kernel,
                    "omlx_priority_reads": reads, "omlx_priority_resets": resets,
                    "declared_priority": declared, "omlx_priority_error": error}

        rows = {
            "held": (record(100, 100, 5, 0), 0),
            "above_declared": (record(200, 190, 5, 0), 0),
            "refused": (record(40, 100, 5, 0, "EPERM"), 1),
            "refused_read": (record(None, 190, 5, 0, "EPERM"), 1),
            "put_back_each_sample": (record(40, 100, 5, 4), 1),
            "put_back_once": (record(100, 100, 5, 1), 1),
            "first_read": (record(40, 100, 1, 0), 75),
            "no_pid": (record(None, 100, 5, 0, pid=None), 75),
            "no_record": (None, 75),
        }
        for name, (content, code) in rows.items():
            with self.subTest(name):
                self.record.unlink(missing_ok=True)
                if content is not None:
                    self.record.write_text(json.dumps(content))
                result = self.priority()
                self.assertEqual(result.returncode, code, result.stderr)
                answer = json.loads(result.stdout)
                if name == "put_back_each_sample":
                    self.assertEqual(answer["verdict"], "not_met")
                    self.assertEqual(answer["omlx_priority_resets"], 4)
                if name in ("refused", "refused_read"):
                    self.assertEqual(answer["verdict"], "not_met")
                    self.assertEqual(answer["omlx_priority_error"], "EPERM")


class UnreadableTest(Scratch):
    def test_a_record_that_is_not_json_is_unreadable(self):
        self.record.write_text("{")
        result = self.child("priority", "--record", str(self.record))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertTrue(result.stderr)


class WrapperTest(Scratch):
    def test_the_wrapper_is_committed_executable_and_runs_the_check(self):
        listed = subprocess.run(["git", "ls-files", "-s", WRAPPER], capture_output=True, text=True,
                                cwd=ROOT, check=True).stdout
        self.assertTrue(listed.startswith("100755"), listed)
        self.record.write_text(json.dumps({"since": SINCE, "omlx_pid": 7, "omlx_kernel_priority": 100,
                                           "omlx_priority_reads": 5, "omlx_priority_resets": 0,
                                           "declared_priority": 100, "omlx_priority_error": None}))
        result = self.child("priority", "--record", str(self.record), wrapper=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["verdict"], "met")


if __name__ == "__main__":
    unittest.main()
