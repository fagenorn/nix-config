"""End-to-end tests for `agent_tools.delivery.suite_runner`, the scheduler behind
`just agent-workflow-tests` (issue 436).

Most cases run `python -m agent_tools.delivery.suite_runner` in a temporary working
directory over fixture members written there. The report-ordering case and the
members' environment cases (issues 496 and 499) call the module's functions
directly, and one control runs a fixture member with `bash` outside the runner.
Members that must overlap meet at a filesystem barrier instead of sleeping, so
no assertion depends on how long anything took (D9). The one exception is
`CpuTimeTest`, which compares each member's CPU with its wall time by design
(issue 497 D4).
"""

from __future__ import annotations

import contextlib
import io
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import tomllib
import unittest
from unittest import mock
from collections.abc import Mapping
from pathlib import Path

from agent_tools.delivery import allowed_skips, engine_stop, suite_member_env, suite_runner
from agent_tools.delivery.suite_runner import MemberResult
from agent_tools.hosts import build_slot
from tests.process_liveness import process_alive
from tests.test_process_wait_allowance import PROCESS_WAIT_SECONDS

REPO_ROOT = Path(__file__).resolve().parents[1]
EVAL_TREE_SCRIPT = "home/common/agent-skills/evals/tests/test-run-eval-tree.sh"

# Members over 35 s of wall time on the green main push run the committed suite timings were last
# refreshed from: https://github.com/fagenorn/nix-config/actions/runs/48441317673
# (jobs `Agent Workflow Tests` and `Agent Workflow Tests .NET`, merge of #2541). A refresh from a newer run replaces both.
SLOW_ON_LAST_FULL_RUN: tuple[str, ...] = (
    "tests/test_engine_check.py",
    "tests/test_engine_outline_parallel_on_dotnet.py",
    "tests/test_engine_outline_refusal_on_dotnet.py",
    "tests/test_engine_stubbed_review_early_on_dotnet.py",
    "tests/test_engine_cut_sweep_on_dotnet.py",
    "tests/test_engine_stubbed_rounds_on_dotnet.py",
    "tests/test_engine_update_reload_on_dotnet.py",
    "tests/test_engine_update_continue_on_dotnet.py",
    "tests/test_engine_land_sync_verified_on_dotnet.py",
    "tests/test_engine_land_two_runs_on_dotnet.py",
    "tests/test_engine_direct_fix_answer_on_dotnet.py",
    "tests/test_engine_stubbed_issue_moved_on_dotnet.py",
    "tests/test_engine_stubbed_findings_on_dotnet.py",
    "tests/test_engine_cut_continue_on_dotnet.py",
    "tests/test_engine_stubbed_review_fixes_on_dotnet.py",
    "tests/test_verified_tree.py",
    "tests/test_engine_stubbed_world.py",
    "tests/test_engine_brief_standards_on_dotnet.py",
    "tests/test_engine_land_forced_wait_report_on_dotnet.py",
    "tests/test_proof_run_on_dotnet.py",
    "tests/test_engine_fail_proof_stop_on_dotnet.py",
    "tests/test_engine_look_shoot_on_dotnet.py",
    "tests/test_console_commit_failure.py",
    "tests/test_engine_answer_stops_on_dotnet.py",
    "tests/test_engine_fail_proof_on_dotnet.py",
    "tests/test_engine_plan_refused_continue_on_dotnet.py",
    "tests/test_engine_stubbed_lane_on_dotnet.py",
    "tests/test_engine_close_out_main_red_on_dotnet.py",
    "tests/test_engine_fail_proof_packet_on_dotnet.py",
    "tests/test_engine_stubbed_stack_on_dotnet.py",
    "tests/test_engine_batch_on_dotnet.py",
    "tests/test_engine_trial_switch_on_dotnet.py",
    "tests/test_engine_deliver_on_dotnet.py",
    "tests/test_memory_floor.py",
    "tests/test_verify_pending_owner.py",
    "home/common/agent-skills/tests/test_conformance_registry.py",
    "tests/test_console_sprint_command.py",
    "tests/test_engine_land_moved_main_on_dotnet.py",
    "tests/test_engine_stop.py",
    "home/common/agent-skills/tests/test_conformance.py",
    "tests/test_issue_setup.py",
    "tests/test_release_driver_on_dotnet.py",
    "tests/test_console_page.py",
    "tests/test_engine_fanout.py",
    "home/common/agent-skills/tests/test_conformance_checks.py",
    "tests/test_verify_slot.py",
    "tests/test_guard_policy.py",
    "tests/test_engine_session.py",
    "tests/test_engine_land_lock_on_dotnet.py",
    "tests/test_engine_verify_fix_answer_on_dotnet.py",
    "tests/test_engine_look_answer_on_dotnet.py",
    "tests/test_landing.py",
    "tests/test_engine_default_entry_on_dotnet.py",
    "tests/test_release_sync_on_dotnet.py",
    "tests/test_engine_stubbed_close_out_continue_on_dotnet.py",
    "tests/test_engine_land_red_check_on_dotnet.py",
    "tests/test_verify_pending_failure_card.py",
    "tests/test_engine_resume.py",
    "tests/test_engine_look_on_dotnet.py",
    "tests/test_engine_prove_error_answer_on_dotnet.py",
    "tests/test_engine_verify_rounds_stops_on_dotnet.py",
    "tests/test_engine_stubbed_run_on_dotnet.py",
    "tests/test_engine_stubbed_close_out_on_dotnet.py",
    "tests/test_engine_whole_shell_on_dotnet.py",
    "tests/test_engine_prove_resolve_on_dotnet.py",
    "tests/test_engine_history_steps_on_dotnet.py",
    "tests/test_engine_cut_save_on_dotnet.py",
    "tests/test_engine_land_forced_wait_on_dotnet.py",
    "tests/test_dotnet_sdk_check.py",
    "tests/test_verify_pending.py",
    "tests/test_look_approval.py",
    "tests/test_verify_pending_anchor.py",
    "tests/test_release_crash_matrix_on_dotnet.py",
    "tests/test_console_capacity_check.py",
    "tests/test_omlx_memory_watch.py",
    "tests/test_touched_tests.py",
    "home/common/agent-skills/tests/test_adopt_apply.py",
    "tests/test_dotnet_tools_path.py",
    "tests/test_engine_claim_park_on_dotnet.py",
    "tests/test_verify_slot_short_lane.py",
    "tests/test_verify_pending_card_fix.py",
    "tests/test_engine_stubbed_planned_on_dotnet.py",
    "tests/test_engine_rounds.py",
    "tests/test_engine_slots.py",
    "tests/test_console_credential_timing.py",
    "tests/test_release_lock.py",
    "tests/test_engine_plan_facts_on_dotnet.py",
    "tests/test_runner_verify_slot.py",
    "tests/test_console_bypass_proof.py",
    "tests/test_build_slot.py",
    "tests/test_omlx_reactive_restart.py",
    "tests/test_engine_verify_retest_on_dotnet.py",
    "home/common/agent-skills/tests/test_node_lint.py",
    "tests/test_engine_keep_alive.py",
    "tests/test_engine_continue.py",
    "tests/test_engine_land_lock_wait_on_dotnet.py",
)

# A unittest module that meets its peers at the barrier. It holds a live token
# until `min(cap, members not yet done)` tokens are live, writes three stdout
# and three stderr markers while that token is still live, and records the most
# live tokens it ever counted. A member whose name starts `test_fail` then fails.
BARRIER_MEMBER = textwrap.dedent('''\
    import os
    import sys
    import time
    import unittest
    from pathlib import Path

    BARRIER = Path(os.environ["SUITE_RUNNER_TEST_BARRIER"])
    CAP = int(os.environ["SUITE_RUNNER_TEST_CAP"])
    TOTAL = int(os.environ["SUITE_RUNNER_TEST_TOTAL"])
    NAME = Path(__file__).name


    def count(state):
        return len(list((BARRIER / state).iterdir()))


    class Member(unittest.TestCase):
        def test_member(self):
            token = BARRIER / "live" / NAME
            token.touch()
            seen = 0
            deadline = time.monotonic() + 60
            while True:
                live = count("live")
                seen = max(seen, live)
                if live >= min(CAP, TOTAL - count("done")):
                    break
                if time.monotonic() > deadline:
                    self.fail(f"{NAME}: the barrier was not met within 60 s")
                time.sleep(0.01)
            for n in range(3):
                print(f"marker {NAME} stdout {n}", flush=True)
                print(f"marker {NAME} stderr {n}", file=sys.stderr, flush=True)
                seen = max(seen, count("live"))
            (BARRIER / "seen" / NAME).write_text(str(seen))
            token.unlink()
            (BARRIER / "done" / NAME).touch()
            if NAME.startswith("test_fail"):
                self.fail(f"{NAME}: deliberate failure")
''')

# A unittest module that holds a live token until the test creates `release`.
HOLD_MEMBER = textwrap.dedent('''\
    import os
    import time
    import unittest
    from pathlib import Path

    BARRIER = Path(os.environ["SUITE_RUNNER_TEST_BARRIER"])
    NAME = Path(__file__).name


    class Member(unittest.TestCase):
        def test_member(self):
            token = BARRIER / "live" / NAME
            token.touch()
            deadline = time.monotonic() + 60
            while not (BARRIER / "release").exists():
                if time.monotonic() > deadline:
                    self.fail(f"{NAME}: never released")
                time.sleep(0.01)
            token.unlink()
            (BARRIER / "done" / NAME).touch()
''')

# A unittest module that prints a marker, then holds until the test creates
# `release`. The test creates `release` only after it has read the marker, so a
# runner that holds a member's output until exit fails it at the deadline (D15).
LIVE_MEMBER = textwrap.dedent('''\
    import os
    import time
    import unittest
    from pathlib import Path

    BARRIER = Path(os.environ["SUITE_RUNNER_TEST_BARRIER"])


    class Member(unittest.TestCase):
        def test_member(self):
            print("live marker", flush=True)
            deadline = time.monotonic() + 60
            while not (BARRIER / "release").exists():
                if time.monotonic() > deadline:
                    self.fail("never released while running")
                time.sleep(0.01)
''')

# Runs the runner with SIGINT raised right after the first worker thread
# starts, before the others have (D14).
STARTUP_INTERRUPT = textwrap.dedent('''\
    import signal
    import sys
    import threading

    from agent_tools.delivery import suite_runner

    start = threading.Thread.start
    started = []


    def start_then_interrupt(thread):
        start(thread)
        started.append(thread)
        if len(started) == 1:
            signal.raise_signal(signal.SIGINT)


    threading.Thread.start = start_then_interrupt
    sys.exit(suite_runner.main(sys.argv[1:]))
''')

# Runs the runner with SIGINT raised right after its first member's process
# launches in serial mode, before the runner waits for it.
SERIAL_LAUNCH_INTERRUPT = textwrap.dedent('''\
    import signal
    import subprocess
    import sys

    from agent_tools.delivery import suite_runner

    popen = subprocess.Popen
    launched = []


    def popen_then_interrupt(*args, **kwargs):
        process = popen(*args, **kwargs)
        launched.append(process)
        if len(launched) == 1:
            signal.raise_signal(signal.SIGINT)
        return process


    subprocess.Popen = popen_then_interrupt
    sys.exit(suite_runner.main(sys.argv[1:]))
''')

# Runs the runner with SIGINT raised right after it reaps its first member in
# serial mode, before it records the result (issue 497 D2).
SERIAL_REAP_INTERRUPT = textwrap.dedent('''\
    import os
    import signal
    import sys

    from agent_tools.delivery import suite_runner

    wait4 = os.wait4
    reaped = []


    def wait4_then_interrupt(*args):
        reaped.append(wait4(*args))
        if len(reaped) == 1:
            signal.raise_signal(signal.SIGINT)
        return reaped[-1]


    os.wait4 = wait4_then_interrupt
    sys.exit(suite_runner.main(sys.argv[1:]))
''')


# Runs the runner with SIGINT raised right after its first non-reaping wait
# returns in serial mode, so the member has exited unreaped, and a second SIGINT
# raised right after the interrupt path's own reap, before its end line
# (issue 497 D6, D7).
SERIAL_INTERRUPTED_REAP_INTERRUPT = textwrap.dedent('''\
    import os
    import signal
    import sys

    from agent_tools.delivery import suite_runner

    waitid = os.waitid
    wait4 = os.wait4
    waited = []


    def waitid_then_interrupt(*args):
        result = waitid(*args)
        waited.append(result)
        if len(waited) == 1:
            signal.raise_signal(signal.SIGINT)
        return result


    def wait4_then_interrupt(*args):
        reaped = wait4(*args)
        signal.raise_signal(signal.SIGINT)
        return reaped


    os.waitid = waitid_then_interrupt
    os.wait4 = wait4_then_interrupt
    sys.exit(suite_runner.main(sys.argv[1:]))
''')


PLAIN_MEMBER = textwrap.dedent('''\
    import unittest


    class Member(unittest.TestCase):
        def test_member(self):
            pass
''')

# A shell member that commits once in a fresh repository of its own, with
# global and system git configuration nulled and a fixed identity. Only the
# commit is traced, to the absolute file $SUITE_RUNNER_TEST_TRACE (issue 496).
COMMIT_MEMBER = textwrap.dedent('''\
    set -eu
    export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
    export GIT_AUTHOR_NAME=Suite GIT_AUTHOR_EMAIL=suite@example.invalid
    export GIT_COMMITTER_NAME=Suite GIT_COMMITTER_EMAIL=suite@example.invalid
    repo=$(mktemp -d)
    trap 'rm -rf "$repo"' EXIT
    cd "$repo"
    git init -q -b main
    echo probe > probe.txt
    git add probe.txt
    GIT_TRACE2_EVENT="$SUITE_RUNNER_TEST_TRACE" git commit -q -m probe
''')

# A unittest module that runs a grandchild spinning until it has used 1.0 s of
# its own CPU. Around the grandchild it measures its share of a CPU: the change
# in its own and its children's CPU seconds over the change in wall seconds. It
# writes the share to `seen`, then its `done` marker (issue 497 D4).
BUSY_MEMBER = textwrap.dedent('''\
    import os
    import subprocess
    import sys
    import time
    import unittest
    from pathlib import Path

    BARRIER = Path(os.environ["SUITE_RUNNER_TEST_BARRIER"])
    NAME = Path(__file__).name
    SPIN = "while __import__('time').process_time() < 1.0: pass"


    def cpu_seconds():
        times = os.times()
        return times.user + times.system + times.children_user + times.children_system


    class Member(unittest.TestCase):
        def test_member(self):
            cpu, wall = cpu_seconds(), time.monotonic()
            subprocess.run([sys.executable, "-c", SPIN], check=True)
            share = (cpu_seconds() - cpu) / (time.monotonic() - wall)
            (BARRIER / "seen" / NAME).write_text(repr(share))
            (BARRIER / "done" / NAME).touch()
''')

# A unittest module that waits for a `done` marker, then sleeps 1.0 s. Run
# after the busy member in parallel mode, it is still running when the runner
# reaps the busy member (issue 497 D4).
SLEEP_MEMBER = textwrap.dedent('''\
    import os
    import time
    import unittest
    from pathlib import Path

    BARRIER = Path(os.environ["SUITE_RUNNER_TEST_BARRIER"])


    class Member(unittest.TestCase):
        def test_member(self):
            deadline = time.monotonic() + 60
            while not any((BARRIER / "done").iterdir()):
                if time.monotonic() > deadline:
                    self.fail("the busy member never finished")
                time.sleep(0.01)
            time.sleep(1.0)
''')

# A unittest module that records, from inside its run, the bytecode cache it
# sees: the prefix, whether its own module's bytecode exists at the path CPython
# derives for it there, whether bytecode writing is enabled, and whether a
# `__pycache__` directory exists beside its source (issue 499).
CACHE_MEMBER = textwrap.dedent('''\
    import importlib.util
    import json
    import os
    import sys
    import unittest
    from pathlib import Path

    BARRIER = Path(os.environ["SUITE_RUNNER_TEST_BARRIER"])
    NAME = Path(__file__).name


    class Member(unittest.TestCase):
        def test_member(self):
            (BARRIER / "seen" / NAME).write_text(json.dumps({
                "prefix": sys.pycache_prefix,
                "cached": Path(importlib.util.cache_from_source(__file__)).is_file(),
                "writing": not sys.dont_write_bytecode,
                "beside": (Path(__file__).parent / "__pycache__").exists()}))
''')

# A member that reports the build slot directory it is given, whether it inherited a slot, and whether it can take
# one of a single slot at once (issue 2492).
SLOT_PROBE_MEMBER = textwrap.dedent('''\
    import json
    import os
    import unittest
    from pathlib import Path

    from agent_tools.hosts import build_slot

    BARRIER = Path(os.environ["SUITE_RUNNER_TEST_BARRIER"])
    NAME = Path(__file__).name


    class Member(unittest.TestCase):
        def test_member(self):
            record = {"dir": os.environ.get(build_slot.DIR_ENV),
                      "inherited_slot": os.environ.get(build_slot.ENV)}
            try:
                with build_slot.hold(1, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0):
                    record["held"] = True
                    record["slot"] = os.environ.get(build_slot.ENV)
            except build_slot.NoBuildSlot:
                record["held"] = False
            record["dir_exists"] = Path(record["dir"]).is_dir()
            (BARRIER / "seen" / NAME).write_text(json.dumps(record))
''')

RUNNER_LINE = re.compile(r"^suite-runner: ")
START = re.compile(r"^suite-runner: start (\S+)$")
END = re.compile(r"^suite-runner: end (\S+) (passed|failed) exit=(\S+) \d+\.\ds$")
ROW = re.compile(r"^suite-runner: +(?P<wall>\d+\.\d)s wall +(?P<cpu>\d+\.\d)s cpu "
                 r"(?P<state>passed|failed) (?P<member>\S+)$")
SUMMARY = re.compile(r"^suite-runner: summary members=(\d+) passed=(\d+) failed=(\d+) "
                     r"jobs=(\d+) wall=(?P<wall>\d+\.\d)s cpu=(?P<cpu>\d+\.\d)s$")


def without_command_git_config(environ: Mapping[str, str]) -> dict[str, str]:
    """`environ` less every variable that carries command-scope git
    configuration: `GIT_CONFIG_PARAMETERS`, `GIT_CONFIG_COUNT` and its key and
    value variables. This module runs under the suite runner, which gives it the
    suite's git entries (issue 496); a case that kept them would pass against a
    runner that adds nothing."""
    return {key: value for key, value in environ.items()
            if key not in ("GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT")
            and not key.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))}


class RunnerCase(unittest.TestCase):
    def setUp(self) -> None:
        raw = tempfile.TemporaryDirectory()
        self.addCleanup(raw.cleanup)
        root = Path(raw.name).resolve()
        self.work = root / "work"
        self.barrier = root / "barrier"
        self.work.mkdir()
        for state in ("live", "done", "seen"):
            (self.barrier / state).mkdir(parents=True)

    def member(self, name: str, source: str) -> str:
        (self.work / name).write_text(source, encoding="utf-8")
        return name

    def barrier_members(self, *names: str) -> list[str]:
        return [self.member(name, BARRIER_MEMBER) for name in names]

    def environment(self, cap: int, total: int, extra: dict) -> dict:
        return {**os.environ, "SUITE_RUNNER_TEST_BARRIER": str(self.barrier),
                "SUITE_RUNNER_TEST_CAP": str(cap), "SUITE_RUNNER_TEST_TOTAL": str(total),
                **extra}

    def run_suite(self, *args: str, cap: int = 1, total: int = 1,
                  env: dict | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "agent_tools.delivery.suite_runner", *args],
            cwd=self.work, env=self.environment(cap, total, env or {}),
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300,
            check=False)

    def seen(self) -> dict[str, int]:
        return {path.name: int(path.read_text())
                for path in (self.barrier / "seen").iterdir()}

    def nothing_started(self) -> bool:
        return not any(any((self.barrier / state).iterdir())
                       for state in ("live", "done", "seen"))

    @staticmethod
    def most_open(stdout: str) -> int:
        open_now = most = 0
        for line in stdout.splitlines():
            if START.match(line):
                open_now += 1
                most = max(most, open_now)
            elif END.match(line):
                open_now -= 1
        return most

    @staticmethod
    def block(stdout: str, member: str) -> tuple[list[str], str]:
        """The lines strictly between `member`'s begin and end lines, and that end line."""
        lines = stdout.splitlines()
        begin = lines.index(f"suite-runner: begin {member}")
        end = next(index for index in range(begin + 1, len(lines))
                   if lines[index].startswith(f"suite-runner: end {member} "))
        return lines[begin + 1:end], lines[end]


class FailureIsolationTest(RunnerCase):
    def test_a_failing_member_fails_the_run_and_keeps_its_output_in_one_block(self):
        members = self.barrier_members("test_fail_bad.py", "test_good.py")
        result = self.run_suite("--jobs", "2", *members, cap=2, total=2)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        inside, end = self.block(result.stdout, "test_fail_bad.py")
        self.assertRegex(end, r" failed exit=1 ")
        # unittest's progress text and a marker can share a line, so markers
        # are matched within lines.
        lines = result.stdout.splitlines()
        for n in range(3):
            for stream in ("stdout", "stderr"):
                marker = f"marker test_fail_bad.py {stream} {n}"
                self.assertEqual(sum(marker in line for line in lines), 1, marker)
                self.assertTrue(any(marker in line for line in inside), marker)
        self.assertTrue(any("test_fail_bad.py: deliberate failure" in line for line in inside))
        intruders = [line for line in inside
                     if RUNNER_LINE.match(line) or "marker test_good.py" in line]
        self.assertEqual(intruders, [])
        self.assertRegex(self.block(result.stdout, "test_good.py")[1], r" passed exit=0 ")


class DefaultJobsTest(unittest.TestCase):
    def test_the_default_is_cpus_minus_two_capped_at_eight_with_a_floor_of_one(self):
        for cpus, expected in ((2, 1), (4, 2), (10, 8), (32, 8), (None, 1), (1, 1)):
            with self.subTest(cpus=cpus):
                self.assertEqual(suite_runner.default_jobs(cpus, {}), expected)

    def test_the_environment_overrides_the_derived_default(self):
        for cpus in (2, 10, 32, None):
            with self.subTest(cpus=cpus):
                self.assertEqual(
                    suite_runner.default_jobs(cpus, {suite_runner.JOBS_ENV: "4"}), 4)

    def test_an_empty_environment_value_is_unset(self):
        self.assertEqual(suite_runner.default_jobs(10, {suite_runner.JOBS_ENV: ""}), 8)

    def test_a_bad_environment_value_is_a_usage_error(self):
        for text in ("0", "-1", "many"):
            with self.subTest(text=text):
                with self.assertRaises(suite_runner.UsageError):
                    suite_runner.default_jobs(10, {suite_runner.JOBS_ENV: text})


class ScheduleOrderTest(RunnerCase):
    members = ["a.py", "b.py", "c.py", "d.py", "e.py"]

    def test_members_start_longest_first_unknown_first_ties_in_list_order(self):
        timings = {"a.py": 5.0, "b.py": 50.0, "d.py": 5.0, "e.py": 20.0}
        order = suite_runner.schedule_order(self.members, timings)
        self.assertEqual([self.members[i] for i in order],
                         ["c.py", "b.py", "e.py", "a.py", "d.py"])

    def test_no_timings_keeps_list_order(self):
        self.assertEqual(suite_runner.schedule_order(self.members, {}), [0, 1, 2, 3, 4])

    def test_a_missing_or_malformed_timing_file_is_empty(self):
        self.assertEqual(suite_runner.load_timings(self.work / "absent.json"), {})
        bad = self.work / "bad.json"
        bad.write_text("[1", encoding="utf-8")
        self.assertEqual(suite_runner.load_timings(bad), {})
        good = self.work / "good.json"
        good.write_text('{"a.py": 1.5, "b.py": "x", "c.py": true, "d.py": NaN, '
                        f'"e.py": {"9" * 400}, "f.py": Infinity}}', encoding="utf-8")
        self.assertEqual(suite_runner.load_timings(good), {"a.py": 1.5})

    def test_a_parallel_run_starts_in_schedule_order_and_reports_failures_in_list_order(self):
        names = [self.member(f"test_m{n}.py", "") for n in range(4)]
        for n, name in enumerate(names):
            self.member(name, "import unittest\nclass T(unittest.TestCase):\n"
                              f"    def test_x(self): self.assertTrue({n % 2 == 1})\n")
        out = io.BytesIO()
        timings = {"test_m0.py": 1.0, "test_m1.py": 9.0, "test_m2.py": 5.0, "test_m3.py": 7.0}
        cwd = os.getcwd()
        os.chdir(self.work)
        try:
            code = suite_runner.run_suite(names, jobs=2, out=out, timings=timings)
        finally:
            os.chdir(cwd)
        lines = out.getvalue().decode().splitlines()
        self.assertEqual(code, 1, "\n".join(lines))
        starts = [line.split()[-1] for line in lines if line.startswith("suite-runner: start ")]
        self.assertEqual(starts, ["test_m1.py", "test_m3.py", "test_m2.py", "test_m0.py"])
        failed = [line.split()[-1] for line in lines if line.startswith("suite-runner: failed ")]
        self.assertEqual(failed, ["test_m0.py", "test_m2.py"])


class AloneMemberTest(RunnerCase):
    def test_an_alone_member_runs_after_the_parallel_members_with_no_other_member_running(self):
        # Each member logs its start and end instants (`time.time()`, one file per member). The four
        # ordinary members each leave a token and hold until all four are live, so they overlap by
        # construction, not by a sleep; the alone member leaves none and holds nothing. No member is
        # recorded, so without the hold-back the first listed, the alone ones, start first. Two members are
        # marked alone and each holds 0.3 s between its instants: run at the pool's width they would overlap.
        stamp = f'"{sys.executable}" -c "import time; print(repr(time.time()))"'
        source = (f'name="$(basename "$0")"\n'
                  f'{stamp} > "$SUITE_RUNNER_TEST_BARRIER/seen/$name.start"\n'
                  'case "$name" in alone*.sh) sleep 0.3 ;; esac\n'
                  'if [ "${name#alone}" = "$name" ]; then\n'
                  '  touch "$SUITE_RUNNER_TEST_BARRIER/live/$name"\n'
                  '  waited=0\n'
                  '  while [ "$(ls "$SUITE_RUNNER_TEST_BARRIER/live" | wc -l)" -lt 4 ]; do\n'
                  '    sleep 0.01; waited=$((waited + 1))\n'
                  '    [ "$waited" -gt 6000 ] && { echo "$name: the barrier was not met" >&2; exit 1; }\n'
                  '  done\n'
                  'fi\n'
                  f'{stamp} > "$SUITE_RUNNER_TEST_BARRIER/seen/$name.end"\n')
        names = ["alone.sh", "alone2.sh", "a.sh", "b.sh", "c.sh", "d.sh"]
        alone_names = ["alone.sh", "alone2.sh"]
        for name in names:
            self.member(name, source)
        alone_file = self.work / "alone.json"
        alone_file.write_text(json.dumps([*alone_names, "absent.sh"]), encoding="utf-8")
        self.assertEqual(suite_runner.load_alone(alone_file), [*alone_names, "absent.sh"])
        results_path = self.work / "results.json"
        out = io.BytesIO()
        cwd = os.getcwd()
        os.chdir(self.work)
        try:
            with mock.patch.dict(os.environ, {"SUITE_RUNNER_TEST_BARRIER": str(self.barrier)}):
                # The list is read by the runner's own default loading, as a normal invocation reads it.
                with mock.patch.object(suite_runner.load_alone, "__defaults__", (alone_file,)):
                    code = suite_runner.run_suite(names, jobs=4, out=out, results_path=results_path)
        finally:
            os.chdir(cwd)
        text = out.getvalue().decode()
        self.assertEqual(code, 0, text)

        def instant(name: str, edge: str) -> float:
            return float((self.barrier / "seen" / f"{name}.{edge}").read_text())

        others = [name for name in names if name not in alone_names]
        first, second = sorted(alone_names, key=lambda name: instant(name, "start"))
        self.assertGreater(instant(first, "start"), max(instant(n, "end") for n in others))
        self.assertGreaterEqual(instant(second, "start"), instant(first, "end"))
        self.assertTrue(all(instant(n, "start") <= instant(n, "end") for n in names))
        # The others still ran side by side: the hold-back takes nothing from the pool.
        self.assertLess(max(instant(n, "start") for n in others),
                        min(instant(n, "end") for n in others))
        for name in alone_names:
            self.assertRegex(self.block(text, name)[1], r" passed exit=0 ")
            self.assertTrue(any(ROW.match(line) and line.endswith(f" {name}")
                                for line in text.splitlines()))
        results = json.loads(results_path.read_text(encoding="utf-8"))
        self.assertEqual([row["name"] for row in results["tests"]], names)
        self.assertTrue(all(row["passed"] for row in results["tests"]))

    def test_a_damaged_run_alone_list_is_a_usage_error_never_an_empty_list(self):
        for text in (None, "{", "{}", '["a.sh", 3]', '"a.sh"'):
            with self.subTest(text=text):
                path = self.work / "damaged.json"
                if text is not None:
                    path.write_text(text, encoding="utf-8")
                with self.assertRaises(suite_runner.UsageError) as caught:
                    suite_runner.load_alone(path)
                self.assertIn(str(path), str(caught.exception))

    def test_a_member_is_alone_by_the_file_it_runs_however_the_path_is_spelled(self):
        cwd = self.work
        alone = ["tests/test_x.py"]
        for member in ("tests/test_x.py", "./tests/test_x.py", "tests/../tests/test_x.py",
                       "tests/test_x.py::Class", "./tests/test_x.py::Class.method"):
            with self.subTest(member=member):
                self.assertTrue(suite_runner.is_alone(member, alone, cwd))
        for member in ("tests/test_y.py", "./tests/test_y.py::Class", "test_x.py", "tests/test_x.sh"):
            with self.subTest(member=member):
                self.assertFalse(suite_runner.is_alone(member, alone, cwd))
        self.assertTrue(suite_runner.is_alone("tests/test_x.py", ["./tests/test_x.py"], cwd))


class AloneListPackagedTest(unittest.TestCase):
    def test_the_run_alone_list_ships_with_the_module_that_reads_it(self):
        pyproject = tomllib.loads((REPO_ROOT / "python" / "pyproject.toml").read_text(encoding="utf-8"))
        shipped = pyproject["tool"]["setuptools"]["package-data"]["agent_tools.delivery"]
        self.assertIn(suite_runner.ALONE_FILE.name, shipped)
        self.assertTrue(suite_runner.ALONE_FILE.is_file())


class CommittedTimingsTest(unittest.TestCase):
    def assert_names_every_present_slow_member(self, timings):
        present = [m for m in SLOW_ON_LAST_FULL_RUN if (REPO_ROOT / m).exists()]
        self.assertEqual(
            [m for m in present if m not in timings], [],
            "suite_timings.json has no row for these members of the last full run: run the refresh"
            " (`python3 -m agent_tools.delivery.suite_refresh refresh`, over that run's reports) at this head;"
            " a merge of main can bring a measured member the refresh ran before.")

    def test_the_timings_name_every_member_slower_than_35_seconds_on_the_last_full_run(self):
        self.assert_names_every_present_slow_member(suite_runner.load_timings())

    def test_a_member_the_timings_lack_is_named_with_the_instruction_to_run_the_refresh(self):
        with self.assertRaises(AssertionError) as raised:
            self.assert_names_every_present_slow_member({})
        self.assertIn("tests/test_engine_check.py", str(raised.exception))
        self.assertIn("run the refresh", str(raised.exception))


class ShardAssignmentTest(unittest.TestCase):
    MEMBERS = ["a.py", "b.py", "c.py", "d.py", "e.py", "f.py", "g.py"]
    # f.py and g.py are unrecorded; gone.py is not a member.
    TIMINGS = {"a.py": 50.0, "b.py": 40.0, "c.py": 30.0, "d.py": 20.0, "e.py": 10.0,
               "gone.py": 99.0}

    def test_every_member_lands_in_exactly_one_shard_and_an_unrecorded_one_too(self):
        members = self.MEMBERS
        for count in (1, 2, 3, 4, 7):
            for timings in (self.TIMINGS, {}):
                with self.subTest(count=count, recorded=bool(timings)):
                    shards = suite_runner.assign_shards(members, timings, count)
                    flat = [m for shard in shards for m in shard]
                    self.assertEqual(len(shards), count)
                    self.assertEqual(sorted(flat), sorted(members))
                    self.assertEqual(len(flat), 7)
                    for name in ("f.py", "g.py"):
                        self.assertEqual(sum(name in shard for shard in shards), 1)
                    self.assertNotIn("gone.py", flat)
                    for shard in shards:
                        self.assertEqual(shard, sorted(shard, key=members.index))

    def test_shards_balance_recorded_time_longest_first(self):
        cases = (
            (self.MEMBERS, self.TIMINGS, 3,
             [["a.py", "d.py"], ["b.py", "g.py"], ["c.py", "e.py", "f.py"]]),
            (["a.py", "b.py", "c.py", "d.py", "e.py"], {}, 2,
             [["a.py", "c.py", "e.py"], ["b.py", "d.py"]]),
        )
        for members, timings, count, expected in cases:
            with self.subTest(count=count, recorded=bool(timings)):
                self.assertEqual(
                    suite_runner.assign_shards(members, timings, count), expected)

    def test_a_shard_count_below_one_is_refused(self):
        with self.assertRaises(ValueError):
            suite_runner.assign_shards(["a.py"], {}, 0)

    def test_the_shard_variable_parses_index_over_count(self):
        self.assertIsNone(suite_runner.shard_from({}))
        self.assertIsNone(suite_runner.shard_from({"SUITE_RUNNER_SHARD": ""}))
        self.assertEqual(suite_runner.shard_from({"SUITE_RUNNER_SHARD": "1/4"}), (1, 4))
        self.assertEqual(suite_runner.shard_from({"SUITE_RUNNER_SHARD": "4/4"}), (4, 4))
        for text in ("0/4", "5/4", "1/0", "a/4", "1", "1/4/2", " 1/4", "-1/4", "01/4",
                     "1.0/4"):
            with self.subTest(text=text):
                with self.assertRaises(suite_runner.UsageError) as caught:
                    suite_runner.shard_from({"SUITE_RUNNER_SHARD": text})
                self.assertTrue(
                    str(caught.exception).startswith("SUITE_RUNNER_SHARD: "),
                    str(caught.exception))


# Rebinds `load_timings` before `main` reads it, so a child runner sees the recorded seconds
# argv[1] carries, not the committed file's.
DRIVER = textwrap.dedent('''\
    import json
    import sys

    from agent_tools.delivery import suite_runner


    def recorded_timings(path=suite_runner.TIMINGS_FILE):
        return dict(json.loads(sys.argv[1]))


    suite_runner.load_timings = recorded_timings
    raise SystemExit(suite_runner.main(sys.argv[2:]))
''')


class ShardBoundTest(RunnerCase):
    def main_in_process(self, shard: str, names: list[str]):
        counts: list[int] = []

        def assign(members, timings, count):
            counts.append(count)
            return [list(members)]
        with mock.patch.dict(os.environ, {"SUITE_RUNNER_SHARD": shard}), \
                mock.patch.object(suite_runner, "assign_shards", side_effect=assign), \
                mock.patch.object(suite_runner, "run_suite", return_value=0) as ran, \
                mock.patch.object(suite_runner, "load_timings", return_value={}), \
                mock.patch.object(Path, "cwd", return_value=self.work):
            try:
                code = suite_runner.main(["--jobs", "1", *names])
            except SystemExit as stop:
                code = stop.code
        return code, counts, ran

    def test_an_index_past_the_members_is_refused_before_any_partition(self):
        names = [self.member("test_b0.py", ShardRunTest.PASSING)]
        code, counts, ran = self.main_in_process("999999999/999999999", names)
        self.assertEqual((code, counts), (2, []))
        ran.assert_not_called()

    def test_the_partition_never_has_more_shards_than_members(self):
        names = [self.member("test_b0.py", ShardRunTest.PASSING)]
        code, counts, ran = self.main_in_process("1/999999999", names)
        self.assertEqual((code, counts), (0, [1]))
        self.assertEqual(ran.call_args.args[0], ["test_b0.py"])


class ShardRunTest(RunnerCase):
    PASSING = "import unittest\nclass T(unittest.TestCase):\n    def test_x(self): pass\n"

    def run_recorded(self, recorded: dict, *args: str,
                     env: dict) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-c", DRIVER, json.dumps(recorded), *args],
            cwd=self.work, env=self.environment(1, 1, env),
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300,
            check=False)

    def test_a_sharded_run_runs_its_shard_only_and_records_it_in_the_report(self):
        names = [self.member(f"test_s{n}.py", self.PASSING) for n in range(4)]
        result = self.run_recorded(
            {"test_s0.py": 10.0, "test_s1.py": 9.0, "test_s2.py": 1.0, "test_s3.py": 1.0},
            "--jobs", "2", *names,
            env={"SUITE_RUNNER_SHARD": "2/2", "SUITE_RUNNER_REPORT": "out/r.json"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        started = {START.match(line).group(1) for line in result.stdout.splitlines()
                   if START.match(line)}
        self.assertEqual(started, {"test_s1.py", "test_s2.py"})
        report = json.loads((self.work / "out/r.json").read_text(encoding="utf-8"))
        self.assertEqual(report["members"], 2)
        self.assertEqual(report["shard"], 2)
        self.assertEqual(report["shard_count"], 2)
        self.assertEqual(list(report)[-2:], ["shard", "shard_count"])
        self.assertEqual({row["member"] for row in report["timings"]},
                         {"test_s1.py", "test_s2.py"})

    def test_a_named_timings_file_replaces_the_committed_one_and_a_damaged_one_is_a_usage_error(self):
        names = [self.member(f"test_t{n}.py", self.PASSING) for n in range(4)]
        named = self.work / "schedule.json"
        named.write_text(json.dumps(
            {"test_t0.py": 10.0, "test_t1.py": 9.0, "test_t2.py": 1.0, "test_t3.py": 1.0}), encoding="utf-8")
        result = self.run_suite("--jobs", "2", *names, env={
            "SUITE_RUNNER_SHARD": "2/2", "SUITE_RUNNER_TIMINGS": str(named)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        started = {START.match(line).group(1) for line in result.stdout.splitlines() if START.match(line)}
        self.assertEqual(started, {"test_t1.py", "test_t2.py"})
        for label, text in (("malformed", "[1"), ("not a map", "[1]"), ("a non-number row", '{"test_t0.py": "x"}')):
            with self.subTest(label):
                named.write_text(text, encoding="utf-8")
                result = self.run_suite("--jobs", "2", *names, env={
                    "SUITE_RUNNER_SHARD": "2/2", "SUITE_RUNNER_TIMINGS": str(named)})
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("SUITE_RUNNER_TIMINGS", result.stderr)
        with self.subTest("an unreadable file"):
            result = self.run_suite("--jobs", "2", *names, env={
                "SUITE_RUNNER_SHARD": "2/2", "SUITE_RUNNER_TIMINGS": str(self.work / "absent.json")})
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("SUITE_RUNNER_TIMINGS", result.stderr)

    def test_a_bad_shard_variable_or_an_empty_shard_is_a_usage_error(self):
        cases = (
            ("5/4", "SUITE_RUNNER_SHARD: '5/4'"),
            ("3/3", "shard 3 of 3 has no member"),
        )
        for shard, text in cases:
            with self.subTest(shard=shard):
                names = [self.member(f"test_u{n}.py", self.PASSING) for n in range(2)]
                result = self.run_recorded({}, "--jobs", "2", *names,
                                           env={"SUITE_RUNNER_SHARD": shard})
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(text, result.stderr)
                self.assertNotIn("suite-runner: start", result.stdout)


class CapTest(RunnerCase):
    def test_two_jobs_reach_two_open_members_and_never_exceed_them(self):
        members = self.barrier_members(*(f"test_m{n}.py" for n in range(5)))
        result = self.run_suite("--jobs", "2", *members, cap=2, total=5)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.most_open(result.stdout), 2)
        self.assertEqual(sorted(self.seen()), sorted(members))
        self.assertEqual(max(self.seen().values()), 2)

    def test_an_explicit_jobs_wins_over_a_bad_environment_value(self):
        members = self.barrier_members("test_m0.py")
        result = self.run_suite("--jobs", "1", *members, env={suite_runner.JOBS_ENV: "many"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        bad = self.run_suite(*members, env={suite_runner.JOBS_ENV: "many"})
        self.assertEqual(bad.returncode, 2, bad.stdout + bad.stderr)
        self.assertIn(suite_runner.JOBS_ENV, bad.stderr)

    def test_one_job_runs_members_one_at_a_time_with_their_output_live(self):
        members = self.barrier_members("test_m0.py", "test_m1.py", "test_m2.py")
        result = self.run_suite("--jobs", "1", *members, cap=1, total=3)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.most_open(result.stdout), 1)
        self.assertEqual(self.seen(), {member: 1 for member in members})
        for member in members:
            inside, end = self.block(result.stdout, member)
            self.assertRegex(end, r" passed exit=0 ")
            self.assertEqual(inside, [f"marker {member} stdout {n}" for n in range(3)])
            for n in range(3):
                self.assertIn(f"marker {member} stderr {n}", result.stderr)
                self.assertNotIn(f"marker {member} stderr {n}", result.stdout)

    def test_one_job_passes_a_members_output_through_while_it_runs(self):
        member = self.member("test_live.py", LIVE_MEMBER)
        runner = subprocess.Popen(
            [sys.executable, "-m", "agent_tools.delivery.suite_runner", "--jobs", "1", member],
            cwd=self.work, env=self.environment(1, 1, {}), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(runner.stdout.close)
        self.addCleanup(runner.wait, 120)
        self.addCleanup(runner.kill)
        self.addCleanup((self.barrier / "release").touch)
        lines = []
        for line in runner.stdout:
            lines.append(line.rstrip("\n"))
            if line.startswith("live marker"):
                break
        (self.barrier / "release").touch()
        lines += runner.stdout.read().splitlines()
        self.assertEqual(runner.wait(timeout=120), 0, "\n".join(lines))
        inside, end = self.block("\n".join(lines), member)
        self.assertIn("live marker", inside)
        self.assertRegex(end, r" passed exit=0 ")


class ReportTest(RunnerCase):
    def test_every_run_ends_with_a_report_covering_every_member(self):
        members = self.barrier_members(
            "test_m0.py", "test_fail_m1.py", "test_m2.py", "test_fail_m3.py")
        result = self.run_suite("--jobs", "2", *members, cap=2, total=4)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        report = lines[lines.index("suite-runner: timings, slowest first") + 1:]
        rows = [ROW.match(line) for line in report[:len(members)]]
        self.assertTrue(all(rows), report)
        self.assertEqual({row["member"]: row["state"] for row in rows}, {
            "test_m0.py": "passed", "test_fail_m1.py": "failed",
            "test_m2.py": "passed", "test_fail_m3.py": "failed"})
        seconds = [float(row["wall"]) for row in rows]
        self.assertEqual(seconds, sorted(seconds, reverse=True))
        self.assertEqual(report[len(members):-1], [
            "suite-runner: failed test_fail_m1.py", "suite-runner: failed test_fail_m3.py"])
        summary = SUMMARY.match(report[-1])
        self.assertIsNotNone(summary, report[-1])
        self.assertEqual(summary.group(1, 2, 3, 4), ("4", "2", "2", "2"))

    def test_rows_run_slowest_first_with_ties_in_list_order(self):
        results = [
            MemberResult(index=0, member="a.py", returncode=0, seconds=2.0, cpu_seconds=1.5),
            MemberResult(index=1, member="b.py", returncode=0, seconds=5.0, cpu_seconds=2.0),
            MemberResult(index=2, member="c.py", returncode=1, seconds=2.0, cpu_seconds=0.04),
            MemberResult(index=3, member="d.py", returncode=-9, seconds=0.04, cpu_seconds=0.04),
            MemberResult(index=4, member="e.py", returncode=0, seconds=5.0, cpu_seconds=4.9),
            MemberResult(index=5, member="f.py", returncode=0, seconds=3.21, cpu_seconds=0.04),
            MemberResult(index=6, member="g.sh", returncode=None, seconds=3.24, cpu_seconds=0.0),
        ]
        lines = suite_runner.report_lines(
            list(reversed(results)), jobs=3, wall_seconds=12.34)
        # c, d and f spend 0.04 s each: their rows print 0.0, and the total
        # counts their 0.12 s, so it is 8.5 where the printed rows add to 8.4.
        self.assertEqual(lines, [
            "suite-runner: timings, slowest first",
            "suite-runner:     5.0s wall     2.0s cpu passed b.py",
            "suite-runner:     5.0s wall     4.9s cpu passed e.py",
            "suite-runner:     3.2s wall     0.0s cpu passed f.py",
            "suite-runner:     3.2s wall     0.0s cpu failed g.sh",
            "suite-runner:     2.0s wall     1.5s cpu passed a.py",
            "suite-runner:     2.0s wall     0.0s cpu failed c.py",
            "suite-runner:     0.0s wall     0.0s cpu failed d.py",
            "suite-runner: failed c.py",
            "suite-runner: failed d.py",
            "suite-runner: failed g.sh",
            "suite-runner: summary members=7 passed=4 failed=3 jobs=3 wall=12.3s cpu=8.5s",
        ])


class SkipCountTest(RunnerCase):
    """The runner counts the `... skipped '<reason>'` lines of its `.py` members per reason (issue 2586)."""

    @staticmethod
    def skipping(*reasons: str) -> str:
        tests = "".join(f"    def test_{index}(self):\n        self.skipTest({reason!r})\n"
                        for index, reason in enumerate(reasons))
        return f"import unittest\n\n\nclass T(unittest.TestCase):\n{tests}"

    def test_skips_are_counted_per_reason_across_members_and_a_reasonless_skip_is_counted_apart(self):
        members = [self.member("test_a.py", self.skipping("A", "B")),
                   self.member("test_b.py", self.skipping("A", "")),
                   self.member("test_c.py", "import unittest\n\n\nclass T(unittest.TestCase):\n"
                                            "    def test_ok(self):\n        pass\n")]
        for jobs in ("1", "2"):
            with self.subTest(jobs=jobs):
                result = self.run_suite("--jobs", jobs, *members,
                                        env={"SUITE_RUNNER_REPORT": f"out/{jobs}.json"})
                # the committed allowance list names none of the fixture's reasons, so the gate fails the run
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                lines = result.stdout.splitlines()
                self.assertEqual(
                    [line for line in lines if line.startswith("suite-runner: skipped ")],
                    ["suite-runner: skipped 2 A", "suite-runner: skipped 1 <no reason printed>",
                     "suite-runner: skipped 1 B"])
                self.assertLess(lines.index("suite-runner: skipped 2 A"),
                                max(i for i, line in enumerate(lines) if line.startswith("suite-runner: summary")))
                report = json.loads((self.work / f"out/{jobs}.json").read_text(encoding="utf-8"))
                self.assertEqual(report["skips"], [
                    {"reason": "A", "count": 2, "members": ["test_a.py", "test_b.py"]},
                    {"reason": "<no reason printed>", "count": 1, "members": ["test_b.py"]},
                    {"reason": "B", "count": 1, "members": ["test_a.py"]}])

    def test_a_skip_the_summary_counts_but_no_line_names_is_counted_as_reasonless(self):
        counted = suite_runner.count_skips
        member = MemberResult(0, "test_a.py", 0, 0.0, 0.0)
        for case, output, skips in (
                ("no skip line printed", "Ran 2 tests in 0.0s\n\nOK (skipped=2)\n", ((suite_runner.NO_REASON, 2),)),
                ("one of two lines printed", "test_a (t.T.test_a) ... skipped 'A'\nRan 2 tests\n\nOK (skipped=2)\n",
                 (("A", 1), (suite_runner.NO_REASON, 1))),
                ("every line printed", "test_a (t.T.test_a) ... skipped 'A'\nRan 1 test\n\nOK (skipped=1)\n",
                 (("A", 1),))):
            with self.subTest(case):
                self.assertEqual(counted(member, output.encode()).skips, skips)

    def test_a_run_with_no_skip_prints_no_skipped_line_and_reports_an_empty_table(self):
        member = self.member("test_ok.py", "import unittest\n\n\nclass T(unittest.TestCase):\n"
                                           "    def test_ok(self):\n        pass\n")
        result = self.run_suite("--jobs", "1", member, env={"SUITE_RUNNER_REPORT": "out/r.json"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("suite-runner: skipped", result.stdout)
        self.assertEqual(json.loads((self.work / "out/r.json").read_text(encoding="utf-8"))["skips"], [])


class AllowedSkipsTest(RunnerCase):
    """The runner fails a run whose skips are not all on the allowance list for its place (issue 2586)."""

    ALLOWED = [allowed_skips.Allowance("A", "both", 2, "eleven-m5"), allowed_skips.Allowance("B *", "local", 1, "eleven-m5")]

    def judged(self, sources: list[str], allowed, place: str = "local", jobs: int = 1,
               host: str = "eleven-m5") -> tuple[int, str]:
        members = [self.member(f"test_{index}.py", source) for index, source in enumerate(sources)]
        out = io.BytesIO()
        member_stderr = io.TextIOWrapper(io.BytesIO())  # a serial run copies each member's stderr to ours
        with contextlib.chdir(self.work), contextlib.redirect_stderr(member_stderr):
            code = suite_runner.run_suite(members, jobs=jobs, out=out, allowed_skips=allowed, skip_place=place,
                                    skip_host=host)
        return code, out.getvalue().decode()

    def test_a_run_fails_for_an_unlisted_reason_a_count_over_its_allowance_and_a_reasonless_skip(self):
        skipping = SkipCountTest.skipping
        for jobs in (1, 2):
            with self.subTest(jobs=jobs, case="every skip fits"):
                code, out = self.judged([skipping("A", "B 1"), skipping("A")], self.ALLOWED, jobs=jobs)
                self.assertEqual(code, 0, out)
                self.assertNotIn("suite-runner: skip refused", out)
            for case, sources, place, named in (
                    ("an unlisted reason", [skipping("A"), skipping("Z")], "local", "Z"),
                    ("a count over its allowance", [skipping("A", "A"), skipping("A")], "local", "A"),
                    ("a reason allowed only at the other place", [skipping("B 1")], "online", "B 1"),
                    ("an empty reason", [skipping("A", "")], "local", suite_runner.NO_REASON)):
                with self.subTest(jobs=jobs, case=case):
                    code, out = self.judged(sources, self.ALLOWED, place, jobs)
                    self.assertEqual(code, 1, out)
                    refused = [line for line in out.splitlines() if line.startswith("suite-runner: skip refused")]
                    self.assertEqual(len(refused), 1, out)
                    self.assertIn(named, refused[0])
        code, out = self.judged([skipping("Z")], None)
        self.assertEqual(code, 0, out)  # no list given: nothing is judged

    def test_a_local_run_on_a_host_with_no_measured_counts_reports_its_skips_fails_only_a_reasonless_skip_and_lists_the_counts_to_commit(self):
        skipping = SkipCountTest.skipping
        sources = [skipping("Z"), skipping("B 1", "B 2")]
        code, out = self.judged(sources + [skipping("")], self.ALLOWED, host="anis-desktop")
        lines = out.splitlines()
        self.assertEqual(code, 1, out)
        self.assertIn("suite-runner: skip judged on anis-desktop", lines)
        self.assertIn("suite-runner: skip unmeasured on anis-desktop", lines)
        self.assertEqual([line for line in lines if line.startswith("suite-runner: skip refused")],
                         [f"suite-runner: skip refused: {suite_runner.NO_REASON}: 1 skipped with no reason"])
        prefix = "suite-runner: skip to commit: "
        self.assertEqual(sorted((json.loads(line[len(prefix):]) for line in lines if line.startswith(prefix)),
                                key=lambda row: row["reason"]),
                         [{"reason": "B *", "where": "local", "host": "anis-desktop", "count": 2},
                          {"reason": "Z", "where": "local", "host": "anis-desktop", "count": 1}])
        code, out = self.judged(sources, self.ALLOWED, host="anis-desktop")
        self.assertEqual(code, 0, out)
        self.assertNotIn("skip refused", out)
        code, out = self.judged(sources, self.ALLOWED)  # eleven-m5 has entries: Z is not allowed there
        self.assertEqual(code, 1, out)
        self.assertIn("suite-runner: skip judged on eleven-m5", out)
        self.assertNotIn("skip unmeasured", out)
        self.assertIn("suite-runner: skip refused: Z: not allowed at local", out)
        self.assertIn("suite-runner: skip refused: B *: 2 skipped, 1 allowed", out)
        for hosts in (("one", "two"), ("two", "one")):
            allowed_skips.parse(json.dumps([{"reason": "same", "where": "local", "count": 1, "host": host}
                                            for host in hosts]))
        for row in ({"reason": "r", "where": "local", "count": 1}, {"reason": "r", "where": "both", "count": 1},
                    {"reason": "r", "where": "online", "count": 1, "host": "h"}):
            with self.assertRaises(allowed_skips.AllowedSkipsError):
                allowed_skips.parse(json.dumps([row]))

    def test_every_entry_to_commit_is_one_the_list_accepts_and_a_malformed_online_entry_is_not_blamed_on_its_host(self):
        table = [{"reason": reason, "count": 1, "members": []}
                 for reason in ("boom * bang", "two  spaces", "tail  ", "*", "plain")]
        entries = allowed_skips.to_commit(table, [], "h")
        parsed = allowed_skips.parse(json.dumps(entries))  # parse refuses a * not at the end and a doubled space
        self.assertEqual(sorted(entry.reason for entry in parsed), ["boom *", "plain", "tail *", "two *"])
        for entry in parsed:
            self.assertTrue(entry.matches(next(row["reason"] for row in table
                                               if row["reason"].startswith(entry.reason.rstrip("*")))))
        with self.assertRaisesRegex(allowed_skips.AllowedSkipsError, "a host only on a local or both entry"):
            allowed_skips.parse('[{"reason": "r", "where": "online", "count": 1, "cuont": 1}]')

    def test_main_judges_with_the_committed_list_for_the_place_in_the_environment_and_a_proof_base_run_judges_nothing(self):
        member = self.member("test_a.py", "import unittest\n")
        place = {"SUITE_RUNNER_SKIP_PLACE": "online"}
        with contextlib.chdir(self.work), mock.patch.object(suite_runner, "run_suite", return_value=0) as run, \
                mock.patch.object(suite_runner, "proof_targets", return_value=([member], frozenset(), {})):
            with mock.patch.dict(os.environ, place):
                suite_runner.main(["--jobs", "1", member])
                self.assertEqual(run.call_args.kwargs["allowed_skips"], allowed_skips.load())
                self.assertEqual(run.call_args.kwargs["skip_place"], "online")
                suite_runner.main(["--jobs", "1", "--proof-base", "HEAD", member])
                self.assertIsNone(run.call_args.kwargs["allowed_skips"])
            with mock.patch.dict(os.environ, {"SUITE_RUNNER_SKIP_PLACE": ""}):
                suite_runner.main(["--jobs", "1", member])
                self.assertEqual(run.call_args.kwargs["skip_place"], "local")
            with mock.patch.dict(os.environ, {"SUITE_RUNNER_SKIP_PLACE": "cloud"}), \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as refused:
                suite_runner.main(["--jobs", "1", member])
            self.assertEqual(refused.exception.code, 2)

    def test_the_committed_list_allows_any_number_of_browser_skips_of_a_run_without_playwright(self):
        # The playwright entry holds no count, so a new Chromium-backed test needs no change to the list.
        committed = allowed_skips.load()
        browser = [known for known in committed if known.reason == "playwright is not installed" and known.host == "eleven-m5"]
        self.assertEqual([None], [known.count for known in browser])
        for place in allowed_skips.PLACES:
            for number in (1, 117, 118, 5000):
                with self.subTest(place=place, number=number):
                    self.assertEqual([], allowed_skips.judge([{"reason": "playwright is not installed", "count": number}],
                                                             committed, place, "eleven-m5"))
            for other in ("playwright is not installed: boom", "playwright", "playwright is installed"):
                with self.subTest(place=place, other=other):  # the entry is that one reason, not a wildcard for its family
                    self.assertEqual([f"{other}: not allowed at {place}"],
                                     allowed_skips.judge([{"reason": other, "count": 1}], committed, place, "eleven-m5"))

    def test_an_entry_without_a_count_has_no_cap_and_a_count_that_is_given_must_still_be_a_whole_number_above_0(self):
        uncapped = allowed_skips.parse('[{"reason": "r", "where": "both", "host": "h"}]')
        self.assertEqual([None], [entry.count for entry in uncapped])
        self.assertEqual([], allowed_skips.judge([{"reason": "r", "count": 10**6}], uncapped, "local", "h"))
        self.assertEqual(["x: not allowed at local"], allowed_skips.judge([{"reason": "x", "count": 1}], uncapped, "local", "h"))
        for count in ("0", "null", "true", "1.5", "-1"):
            text = '[{"reason": "r", "where": "both", "host": "h", "count": %s}]' % count
            with self.subTest(text=text), self.assertRaises(allowed_skips.AllowedSkipsError):
                allowed_skips.parse(text)
        self.assertEqual([2], [entry.count for entry in allowed_skips.parse(
            '[{"reason": "r", "where": "both", "host": "h", "count": 2}]')])

    def test_an_entry_to_commit_has_no_count_when_the_entry_that_covers_its_reason_holds_none(self):
        allowed = allowed_skips.parse('[{"reason": "r *", "where": "both", "host": "h"},'
                                      ' {"reason": "s", "where": "local", "host": "h", "count": 1}]')
        table = [{"reason": reason, "count": count, "members": []} for reason, count in (("r 1", 4), ("r 2", 3), ("s", 2))]
        self.assertEqual([{"reason": "r *", "where": "local", "host": "g"},
                          {"reason": "s", "where": "local", "host": "g", "count": 2}],
                         allowed_skips.to_commit(table, allowed, "g"))

    def test_an_entry_to_commit_takes_its_count_policy_from_the_entry_it_reuses_not_from_another_hosts_entry(self):
        # Host a lists "r" with a cap and host b lists "r" with none; the first match, a's, is the one reused for host c.
        allowed = allowed_skips.parse('[{"reason": "r", "where": "local", "host": "a", "count": 2},'
                                      ' {"reason": "r", "where": "local", "host": "b"}]')
        table = [{"reason": "r", "count": 3, "members": []}]
        self.assertEqual([{"reason": "r", "where": "local", "host": "c", "count": 3}],
                         allowed_skips.to_commit(table, allowed, "c"))

    def test_the_committed_list_loads_and_a_malformed_list_is_refused(self):
        committed = allowed_skips.load()
        self.assertTrue(committed)
        self.assertNotIn(suite_runner.NO_REASON, [entry.reason for entry in committed])
        for text in ("{}", "[1]", '[{"reason": "", "where": "both", "count": 1}]',
                     '[{"reason": "x", "where": "elsewhere", "count": 1}]',
                     '[{"reason": "x", "where": "both", "count": 0}]',
                     '[{"reason": "x", "where": "both", "host": "h", "count": true}]',
                     '[{"reason": "x", "where": "both", "count": 1, "extra": 1}]',
                     '[{"reason": "<no reason printed>", "where": "both", "count": 1}]',
                     '[{"reason": "x", "where": "both", "count": 1}, {"reason": "x", "where": "both", "count": 2}]'):
            with self.subTest(text=text), self.assertRaises(allowed_skips.AllowedSkipsError):
                allowed_skips.parse(text)

    def test_each_unset_variable_has_its_own_reachable_entry_no_wildcard_hides_a_subject_and_a_no_chromium_skip_is_refused(self):
        def entry(reason: str, where: str, count: int = 1) -> dict:
            row = {"reason": reason, "where": where, "count": count}
            return row if where == "online" else {**row, "host": "h"}

        for case, rows in (
                ("a wildcard for the whole subject", [entry("* is unset; run *", "local")]),
                ("a wildcard inside a subject", [entry("A or * is unset", "local")]),
                ("a later entry an earlier one already matches",
                 [entry("A *", "both"), entry("A is unset; run *", "local")]),
                ("a later entry an earlier one of a shared place matches",
                 [entry("A *", "online"), entry("A is unset; run *", "both")])):
            with self.subTest(case), self.assertRaises(allowed_skips.AllowedSkipsError):
                allowed_skips.parse(json.dumps(rows))
        allowed_skips.parse(json.dumps([entry("A *", "online"), entry("A is unset; run *", "local")]))
        allowed_skips.parse(json.dumps([entry("A is unset; run *", "local"), entry("A or B is unset; run *", "local")]))

        committed = allowed_skips.load()
        for place in allowed_skips.PLACES:
            with self.subTest(place=place, case="no Chromium"):
                self.assertEqual(["no Chromium to launch: boom: not allowed at " + place],
                                 allowed_skips.judge([{"reason": "no Chromium to launch: boom", "count": 1, "members": []}],
                                                     committed, place, "eleven-m5"))
        recipe = "`just agent-installed-skill-tests`"
        for phrase, tail in (
                ("CLAUDE_SETTINGS_PATH", "to check the settings the Nix build generates"),
                ("CLAUDE_CODE_PACKAGE", "to check the package the Nix build installs"),
                ("AGENT_SKILLS_INSTALLED_HOME or CLAUDE_SETTINGS_PATH", "to check the hooks the Nix build installs"),
                ("AGENT_SKILLS_INSTALLED_HOME", "")):
            reason = f"{phrase} is unset; run {recipe} {tail}".strip()
            own = [known for known in committed
                   if known.applies_at("local", "eleven-m5") and known.reason.startswith(f"{phrase} is unset;")]
            with self.subTest(phrase=phrase):
                self.assertEqual(1, len(own), own)
                self.assertEqual("local", own[0].where)
                at = lambda count: [{"reason": reason, "count": count, "members": []}]  # noqa: E731
                self.assertEqual([], allowed_skips.judge(at(own[0].count), committed, "local", "eleven-m5"))
                self.assertEqual([f"{own[0].reason}: {own[0].count + 1} skipped, {own[0].count} allowed"],
                                 allowed_skips.judge(at(own[0].count + 1), committed, "local", "eleven-m5"))
        online = [known for known in committed
                  if known.applies_at("online", None) and known.reason.startswith("AGENT_SKILLS_INSTALLED_HOME is unset;")]
        self.assertEqual([("online", 3)], [(known.where, known.count) for known in online])


class EmittedReasonsTest(RunnerCase):
    """The allowance holds only reasons a test file can emit (issue 2598)."""

    def tree(self, files: Mapping[str, str]) -> Path:
        for name, text in files.items():
            path = self.work / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return self.work

    def test_an_entry_whose_reason_no_test_file_emits_is_refused_by_name(self):
        root = self.tree({
            "tests/test_a.py": 'import unittest\nclass A(unittest.TestCase):\n'
                               '    def test_x(self):\n        self.skipTest("the disk is full")\n',
            "tests/helper.py": 'def go(err):\n    raise Unavailable(f"no widget: {err}")\n',
            "home/x/tests/test_b.py": 'import unittest\n@unittest.skipUnless(False, "only on a " "big host")\n'
                                      'def test_y(self): pass\n',
            "tests/fixtures/stub/tests/test_c.py": 'skip("a fixture reason")\n',
            "lib/notes.py": 'REASON = "a reason outside the tests"\n',
        })
        allowed = [allowed_skips.Allowance("the disk is full", "both", 1, "h"),
                   allowed_skips.Allowance("no widget: *", "local", 2, "h"),
                   allowed_skips.Allowance("* is full", "local", 1, "h"),
                   allowed_skips.Allowance("only on a big host", "local", 1, "h"),
                   allowed_skips.Allowance("a fixture reason", "local", 1, "h"),
                   allowed_skips.Allowance("a reason outside the tests", "local", 1, "h"),
                   allowed_skips.Allowance("the disk is not full", "online", 1)]
        self.assertEqual(["a fixture reason: no test file emits this reason",
                          "a reason outside the tests: no test file emits this reason",
                          "the disk is not full: no test file emits this reason"],
                         allowed_skips.unemitted(allowed, root))

    def test_an_fstring_naming_a_module_constant_emits_that_constants_text(self):
        root = self.tree({
            "tests/test_a.py": 'import unittest\nENV = "WIDGET_HOME"\n\n\nclass A(unittest.TestCase):\n'
                               '    def test_x(self):\n'
                               '        self.skipTest(f"{ENV} is unset; run `just widgets` to check")\n',
        })
        allowed = [allowed_skips.Allowance("WIDGET_HOME is unset; run *", "local", 1, "h"),
                   allowed_skips.Allowance("OTHER_HOME is unset; run *", "local", 1, "h")]
        self.assertEqual(["OTHER_HOME is unset; run *: no test file emits this reason"],
                         allowed_skips.unemitted(allowed, root))

    def test_the_committed_list_holds_no_reason_the_tests_stopped_emitting(self):
        committed = allowed_skips.load()
        self.assertEqual([], allowed_skips.unemitted(committed, REPO_ROOT))
        self.assertEqual([], [entry.reason for entry in committed if "cannot see or signal" in entry.reason])


class ReportFileTest(RunnerCase):
    def test_timing_report_lists_every_member_slowest_first_with_the_summary_figures(self):
        results = [
            MemberResult(index=0, member="a.py", returncode=0, seconds=2.0, cpu_seconds=1.5),
            MemberResult(index=1, member="b.py", returncode=0, seconds=5.0, cpu_seconds=2.0),
            MemberResult(index=2, member="c.py", returncode=1, seconds=2.0, cpu_seconds=0.04),
            MemberResult(index=3, member="d.py", returncode=-9, seconds=0.04, cpu_seconds=0.04),
            MemberResult(index=4, member="e.py", returncode=0, seconds=5.0, cpu_seconds=4.9),
            MemberResult(index=5, member="f.py", returncode=0, seconds=3.21, cpu_seconds=0.04),
            MemberResult(index=6, member="g.sh", returncode=None, seconds=3.24, cpu_seconds=0.0),
        ]
        report = suite_runner.timing_report(
            list(reversed(results)), jobs=3, wall_seconds=12.34)
        # The member times are written unrounded, so rows run slowest first by the full time
        # (g.sh at 3.24 s before f.py at 3.21 s) and the member total is 20.49 s.
        self.assertEqual(list(report), [
            "version", "members", "passed", "failed", "jobs", "wall_seconds",
            "member_seconds", "cpu_seconds", "timings", "skips"])
        self.assertAlmostEqual(report.pop("member_seconds"), 20.49, places=9)
        self.assertEqual(report, {
            "version": 1, "members": 7, "passed": 4, "failed": 3, "jobs": 3,
            "wall_seconds": 12.3, "cpu_seconds": 8.5, "skips": [],
            "timings": [
                {"member": "b.py", "seconds": 5.0, "cpu_seconds": 2.0, "passed": True},
                {"member": "e.py", "seconds": 5.0, "cpu_seconds": 4.9, "passed": True},
                {"member": "g.sh", "seconds": 3.24, "cpu_seconds": 0.0, "passed": False},
                {"member": "f.py", "seconds": 3.21, "cpu_seconds": 0.0, "passed": True},
                {"member": "a.py", "seconds": 2.0, "cpu_seconds": 1.5, "passed": True},
                {"member": "c.py", "seconds": 2.0, "cpu_seconds": 0.0, "passed": False},
                {"member": "d.py", "seconds": 0.04, "cpu_seconds": 0.0, "passed": False},
            ]})

    def test_a_member_time_just_over_a_tenth_is_not_rounded_in_the_report(self):
        results = [MemberResult(index=0, member="a.py", returncode=0, seconds=60.04,
                                cpu_seconds=1.0)]
        report = suite_runner.timing_report(results, jobs=1, wall_seconds=60.04)
        self.assertEqual(report["timings"][0]["seconds"], 60.04)
        self.assertEqual(report["member_seconds"], 60.04)

    def test_a_completed_run_writes_the_timing_report_the_environment_names(self):
        members = self.barrier_members("test_m0.py", "test_fail_m1.py")
        result = self.run_suite("--jobs", "2", *members, cap=2, total=2,
                                env={"SUITE_RUNNER_REPORT": "out/report.json"})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = json.loads((self.work / "out/report.json").read_text(encoding="utf-8"))
        self.assertEqual(
            {key: report[key] for key in ("version", "members", "passed", "failed", "jobs")},
            {"version": 1, "members": 2, "passed": 1, "failed": 1, "jobs": 2})
        self.assertEqual({t["member"]: t["passed"] for t in report["timings"]},
                         {"test_m0.py": True, "test_fail_m1.py": False})
        seconds = [t["seconds"] for t in report["timings"]]
        self.assertEqual(seconds, sorted(seconds, reverse=True))
        summary = SUMMARY.match(result.stdout.splitlines()[-1])
        self.assertIsNotNone(summary, result.stdout)
        self.assertEqual(report["wall_seconds"], float(summary.group("wall")))
        self.assertEqual(report["cpu_seconds"], float(summary.group("cpu")))
        self.assertEqual([path.name for path in (self.work / "out").iterdir()],
                         ["report.json"])

    def test_a_green_run_writes_the_report_too(self):
        members = self.barrier_members("test_m0.py", "test_m1.py")
        result = self.run_suite("--jobs", "2", *members, cap=2, total=2,
                                env={"SUITE_RUNNER_REPORT": "out/green.json"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads((self.work / "out/green.json").read_text(encoding="utf-8"))
        self.assertEqual(
            {key: report[key] for key in ("version", "members", "passed", "failed", "jobs")},
            {"version": 1, "members": 2, "passed": 2, "failed": 0, "jobs": 2})
        self.assertEqual(sorted(t["member"] for t in report["timings"]), sorted(members))

    def test_no_report_without_the_variable(self):
        members = self.barrier_members("test_m0.py", "test_m1.py")
        for extra in ({}, {"SUITE_RUNNER_REPORT": ""}):
            with self.subTest(extra=extra):
                inherited = {key: value for key, value in os.environ.items()
                             if key != "SUITE_RUNNER_REPORT"}
                with mock.patch.dict(os.environ, inherited, clear=True):
                    result = self.run_suite("--jobs", "2", *members, cap=2, total=2,
                                            env=extra)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                summary = SUMMARY.match(result.stdout.splitlines()[-1])
                self.assertIsNotNone(summary, result.stdout)
                self.assertEqual(summary.group(1, 2, 3), ("2", "2", "0"))
                self.assertEqual(sorted(path.name for path in self.work.iterdir()),
                                 sorted(members))

    def test_members_do_not_inherit_the_report_or_shard_variable(self):
        parent = {"SUITE_RUNNER_REPORT": "x.json", "SUITE_RUNNER_SHARD": "1/4", "KEEP": "1"}
        environment = suite_runner.member_environment(parent, "/tmp/c")
        self.assertNotIn("SUITE_RUNNER_REPORT", environment)
        self.assertNotIn("SUITE_RUNNER_SHARD", environment)
        self.assertEqual(environment["KEEP"], "1")
        self.assertIn("SUITE_RUNNER_REPORT", parent)
        self.assertIn("SUITE_RUNNER_SHARD", parent)

    def test_members_do_not_inherit_the_timings_variable(self):
        parent = {"SUITE_RUNNER_TIMINGS": "t.json", "KEEP": "1"}
        environment = suite_runner.member_environment(parent, "/tmp/c")
        self.assertNotIn("SUITE_RUNNER_TIMINGS", environment)
        self.assertEqual(environment["KEEP"], "1")


class CpuTimeTest(RunnerCase):
    """A busy member's CPU is close to its wall time and a sleeping member's far
    below it, in both modes (issue 497 D4). No bound rests on host load: the
    busy member spins to a CPU target and measures the share of a CPU it got,
    and load only lengthens the sleeping member's wall time."""

    def assert_cpu_follows_the_work(self, jobs: str) -> None:
        members = [self.member("test_busy.py", BUSY_MEMBER),
                   self.member("test_sleep.py", SLEEP_MEMBER)]
        result = self.run_suite("--jobs", jobs, *members)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        report = lines[lines.index("suite-runner: timings, slowest first") + 1:]
        rows = [ROW.match(line) for line in report[:2]]
        self.assertTrue(all(rows), report)
        figures = {row["member"]: (float(row["wall"]), float(row["cpu"])) for row in rows}
        self.assertEqual(sorted(figures), sorted(members))
        busy_wall, busy_cpu = figures["test_busy.py"]
        sleep_wall, sleep_cpu = figures["test_sleep.py"]
        share = float((self.barrier / "seen" / "test_busy.py").read_text())
        # The grandchild alone spent 1.0 s.
        self.assertGreaterEqual(busy_cpu, 1.0, report)
        # The member and its grandchild never run at once, so their CPU cannot
        # outrun the wall clock; 0.1 s covers the rounding of both figures.
        self.assertLessEqual(busy_cpu, busy_wall + 0.1, report)
        # Close to wall, scaled by the share of a CPU the host gave the member.
        self.assertGreaterEqual(busy_cpu, share * busy_wall / 2, (share, report))
        self.assertLessEqual(sleep_cpu, sleep_wall / 4, report)
        summary = SUMMARY.match(report[-1])
        self.assertIsNotNone(summary, report[-1])
        total = float(summary.group("cpu"))
        self.assertGreaterEqual(total, 1.0, report[-1])
        self.assertLessEqual(abs(total - busy_cpu - sleep_cpu), 0.15, report)

    def test_parallel_rows_show_busy_cpu_near_wall_and_sleeping_cpu_far_below(self):
        self.assert_cpu_follows_the_work("2")

    def test_serial_rows_show_busy_cpu_near_wall_and_sleeping_cpu_far_below(self):
        self.assert_cpu_follows_the_work("1")


class ExitStatusTest(RunnerCase):
    def test_each_kind_of_member_failure_fails_the_run_and_every_member_runs(self):
        members = [self.member("test_plain.py", PLAIN_MEMBER),
                   self.member("test_empty.py", "import unittest\n"),
                   self.member("killed.sh", "kill -9 $$\n")]
        result = self.run_suite("--jobs", "2", *members)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        ends = {match.group(1): match.group(2, 3)
                for match in map(END.match, result.stdout.splitlines()) if match}
        self.assertEqual(ends, {"test_plain.py": ("passed", "0"),
                                "test_empty.py": ("failed", "5"),
                                "killed.sh": ("failed", "signal-9")})
        self.assertEqual(
            [line for line in result.stdout.splitlines()
             if line.startswith("suite-runner: failed ")],
            ["suite-runner: failed test_empty.py", "suite-runner: failed killed.sh"])

    def test_a_member_that_cannot_launch_fails_with_its_launch_error_as_output(self):
        empty = self.work.parent / "empty-path"
        empty.mkdir()
        members = [self.member("test_plain.py", PLAIN_MEMBER),
                   self.member("hello.sh", "echo hello\n")]
        result = self.run_suite("--jobs", "2", *members, env={"PATH": str(empty)})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        inside, end = self.block(result.stdout, "hello.sh")
        self.assertRegex(end, r" failed exit=launch-error ")
        self.assertTrue(any("'bash'" in line for line in inside), inside)
        self.assertNotIn("hello", inside)
        self.assertRegex(self.block(result.stdout, "test_plain.py")[1], r" passed exit=0 ")


class UsageTest(RunnerCase):
    def test_usage_errors_exit_2_before_any_member_starts(self):
        good = self.barrier_members("test_good.py")[0]
        self.member("notes.txt", "notes\n")
        (self.work / "folder.py").mkdir()
        outside = self.work.parent / "outside"
        outside.mkdir()
        (outside / "test_outside.py").write_text(PLAIN_MEMBER, encoding="utf-8")
        cases = {
            "zero jobs": ("--jobs", "0", good),
            "negative jobs": ("--jobs", "-1", good),
            "non-integer jobs": ("--jobs", "two", good),
            "fractional jobs": ("--jobs", "1.5", good),
            "no members": ("--jobs", "2"),
            "duplicate member": (good, f"./{good}"),
            "missing member": (good, "test_missing.py"),
            "directory member": (good, "folder.py"),
            "member outside the working directory": (good, "../outside/test_outside.py"),
            "unknown suffix": (good, "notes.txt"),
        }
        for name, args in cases.items():
            with self.subTest(name):
                # `--jobs 1` keeps an invalid installed host declaration from being the cause.
                given = args if "--jobs" in args else ("--jobs", "1", *args)
                result = self.run_suite(*given)
                self.assertEqual((result.returncode, result.stdout), (2, ""), result.stderr)
                self.assertIn("agent-workflow-tests: error:", result.stderr)
                self.assertTrue(self.nothing_started())


class InterruptTest(RunnerCase):
    def launch(self, *argv: str) -> subprocess.Popen:
        """Start `python <argv>` in the work directory over held members. A caught
        handler is reset to the default across exec, so the runner takes SIGINT
        as KeyboardInterrupt even when this process inherited SIGINT ignored."""
        previous = signal.signal(signal.SIGINT, signal.default_int_handler)
        self.addCleanup(signal.signal, signal.SIGINT, previous)
        runner = subprocess.Popen(
            [sys.executable, *argv], cwd=self.work, env=self.environment(1, 1, {}),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True)
        self.addCleanup(runner.stderr.close)
        self.addCleanup(runner.stdout.close)
        self.addCleanup(runner.wait, 120)
        self.addCleanup(runner.kill)
        self.addCleanup((self.barrier / "release").touch)
        return runner

    def interrupted_lines(self, runner: subprocess.Popen) -> list[str]:
        """Release the held members only once the runner says it is waiting for
        them, then require exit 130, the interrupted line, an end line for each
        started member and no report, and return the runner's stdout lines.
        The members write nothing to stdout, so every stdout line is the
        runner's."""
        lines = []
        for line in runner.stdout:
            lines.append(line.rstrip("\n"))
            if line.startswith("suite-runner: interrupted"):
                break
        (self.barrier / "release").touch()
        # Members write only a few lines to stderr, so reading stdout to its end
        # first cannot fill the stderr pipe.
        lines += runner.stdout.read().splitlines()
        errors = runner.stderr.read()
        self.assertEqual(runner.wait(timeout=120), 130, "\n".join(lines) + errors)
        self.assertIn("suite-runner: interrupted, waiting for running members", lines)
        starts = [match.group(1) for match in map(START.match, lines) if match]
        self.assertEqual(sorted(match.group(1) for match in map(END.match, lines) if match),
                         sorted(starts))
        self.assertEqual([line for line in lines if line.startswith(
            ("suite-runner: timings", "suite-runner: summary"))], [])
        return lines

    def finish_interrupted(self, runner: subprocess.Popen) -> list[str]:
        """The members the interrupted run started, in start order."""
        return [match.group(1) for match in map(START.match, self.interrupted_lines(runner))
                if match]

    def interrupt_while_running(self, jobs: int) -> None:
        """SIGINT the runner alone once `jobs` held members are live."""
        members = [self.member(f"test_hold{n}.py", HOLD_MEMBER) for n in range(4)]
        runner = self.launch("-m", "agent_tools.delivery.suite_runner", "--jobs", str(jobs), *members)
        deadline = time.monotonic() + 60
        while len(list((self.barrier / "live").iterdir())) < jobs:
            self.assertLess(time.monotonic(), deadline, "the held members never started")
            time.sleep(0.01)
        runner.send_signal(signal.SIGINT)
        self.assertEqual(self.finish_interrupted(runner), members[:jobs])

    def test_an_interrupt_in_parallel_mode_starts_nothing_more_and_prints_no_report(self):
        self.interrupt_while_running(2)

    def test_an_interrupt_in_serial_mode_starts_nothing_more_and_prints_no_report(self):
        self.interrupt_while_running(1)

    def test_an_interrupt_while_workers_start_still_stops_and_waits(self):
        """SIGINT lands after the first worker thread starts and before the rest
        do. Workers may or may not have taken a member when the stop flag is
        set, so the started members are only required to be a list-order
        prefix of at most the cap."""
        members = [self.member(f"test_hold{n}.py", HOLD_MEMBER) for n in range(6)]
        runner = self.launch("-c", STARTUP_INTERRUPT, "--jobs", "4", *members)
        starts = self.finish_interrupted(runner)
        self.assertLessEqual(len(starts), 4, starts)
        self.assertEqual(starts, members[:len(starts)])

    def test_an_interrupt_as_a_serial_member_launches_still_waits_for_it(self):
        """SIGINT lands after the first member's process launches and before the
        runner waits for it. The runner exits only once that member has, so its
        done marker is there and its live token is gone."""
        members = [self.member(f"test_hold{n}.py", HOLD_MEMBER) for n in range(3)]
        runner = self.launch("-c", SERIAL_LAUNCH_INTERRUPT, "--jobs", "1", *members)
        self.assertEqual(self.finish_interrupted(runner), members[:1])
        self.assertEqual(sorted(path.name for path in (self.barrier / "done").iterdir()),
                         members[:1])
        self.assertEqual(list((self.barrier / "live").iterdir()), [])

    def test_an_interrupt_right_after_a_serial_reap_keeps_the_members_exit_status(self):
        """SIGINT lands right after the runner reaps its first member in serial
        mode, before it records the result. The runner still reports that
        member's own exit status, then stops (issue 497 D2)."""
        members = [self.member("exit3.sh", "exit 3\n"),
                   self.member("test_plain.py", PLAIN_MEMBER)]
        runner = self.launch("-c", SERIAL_REAP_INTERRUPT, "--jobs", "1", *members)
        lines = self.interrupted_lines(runner)
        self.assertEqual([match.group(1, 2, 3) for match in map(END.match, lines) if match],
                         [("exit3.sh", "failed", "3")], lines)

    def test_a_second_interrupt_during_the_interrupted_serial_reap_waits_for_its_end_line(self):
        """SIGINT lands once the first serial member has exited unreaped, and a
        second one right after the interrupt path reaps it. The second is held
        until that member's end line is written, so the runner still reports
        its own exit status, then stops (issue 497 D6, D7). The test fails if
        the interrupt path's hold is removed or released before the end line."""
        members = [self.member("exit3.sh", "exit 3\n"),
                   self.member("test_plain.py", PLAIN_MEMBER)]
        runner = self.launch("-c", SERIAL_INTERRUPTED_REAP_INTERRUPT, "--jobs", "1", *members)
        lines = self.interrupted_lines(runner)
        self.assertEqual([match.group(1, 2, 3) for match in map(END.match, lines) if match],
                         [("exit3.sh", "failed", "3")], lines)


class MemberEnvironmentTest(unittest.TestCase):
    """`member_environment` observed through what git reads under its result
    (issue 496) and through its bytecode variables (issue 499). Each case
    fails for one wrong composition."""

    def setUp(self) -> None:
        raw = tempfile.TemporaryDirectory()
        self.addCleanup(raw.cleanup)
        self.scratch = Path(raw.name).resolve()
        self.parent = {**without_command_git_config(os.environ),
                       "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        self.cache = str(self.scratch / "run-cache")

    def read(self, environment: Mapping[str, str], key: str) -> str | None:
        """The value git reads for `key` under `environment`, or None when it
        has none. Any other exit, such as 128 for a `GIT_CONFIG_PARAMETERS` git
        cannot parse, fails the case."""
        result = subprocess.run(
            ["git", "config", "--get", key], cwd=self.scratch, env=environment,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
            check=False)
        self.assertIn(result.returncode, (0, 1), result.stderr)
        return result.stdout.strip() if result.returncode == 0 else None

    def compose(self, inherited: str | None) -> dict[str, str]:
        parent = dict(self.parent)
        if inherited is not None:
            parent["GIT_CONFIG_PARAMETERS"] = inherited
        return suite_runner.member_environment(parent, self.cache)

    def assert_suite_entries(self, environment: Mapping[str, str]) -> None:
        self.assertEqual(self.read(environment, "maintenance.auto"), "false")
        self.assertEqual(self.read(environment, "gc.auto"), "0")

    def test_with_nothing_inherited_git_reads_the_suite_entries(self):
        self.assert_suite_entries(self.compose(None))

    def test_an_inherited_entry_still_reads_beside_the_suite_entries(self):
        environment = self.compose("'user.name'='Inherited'")
        self.assertEqual(self.read(environment, "user.name"), "Inherited")
        self.assert_suite_entries(environment)

    def test_an_empty_inherited_value_still_parses(self):
        self.assert_suite_entries(self.compose(""))

    def test_the_suite_entry_wins_over_an_inherited_entry_for_the_same_key(self):
        environment = self.compose("'maintenance.auto'='true'")
        self.assertEqual(self.read(environment, "maintenance.auto"), "false")

    def test_a_tests_own_config_count_keeps_the_suite_entries(self):
        # As the retired review tests did with a hostile git environment.
        environment = {**self.compose(None), "GIT_CONFIG_COUNT": "1",
                       "GIT_CONFIG_KEY_0": "user.name", "GIT_CONFIG_VALUE_0": "Counted"}
        self.assertEqual(self.read(environment, "user.name"), "Counted")
        self.assert_suite_entries(environment)

    def test_the_run_cache_replaces_an_inherited_prefix(self):
        parent = {**self.parent, "PYTHONPYCACHEPREFIX": str(self.scratch / "foreign")}
        environment = suite_runner.member_environment(parent, self.cache)
        self.assertEqual(environment["PYTHONPYCACHEPREFIX"], self.cache)

    def test_an_inherited_dont_write_bytecode_is_dropped(self):
        parent = {**self.parent, "PYTHONDONTWRITEBYTECODE": "1"}
        environment = suite_runner.member_environment(parent, self.cache)
        self.assertNotIn("PYTHONDONTWRITEBYTECODE", environment)

    def test_an_inherited_platform_root_is_dropped(self):
        parent = {**self.parent,
                  "AGENT_PLATFORM_ROOT": "/nix/store/x-agent-platform/share/agent-platform"}
        environment = suite_runner.member_environment(parent, self.cache)
        self.assertNotIn("AGENT_PLATFORM_ROOT", environment)
        self.assertIn("AGENT_PLATFORM_ROOT", parent)

    def test_only_the_git_and_bytecode_variables_change_and_the_parent_is_untouched(self):
        parent = {**self.parent, "GIT_CONFIG_PARAMETERS": "'user.name'='Inherited'",
                  "PYTHONPYCACHEPREFIX": str(self.scratch / "foreign"),
                  "PYTHONDONTWRITEBYTECODE": "1",
                  "AGENT_PLATFORM_ROOT": "/nix/store/x-agent-platform/share/agent-platform",
                  engine_stop.OWNER_ENV: "inherited-token"}
        before = dict(parent)
        environment = suite_runner.member_environment(parent, self.cache)
        self.assertEqual(parent, before)
        self.assertNotIn(engine_stop.OWNER_ENV, environment)
        changed = ("GIT_CONFIG_PARAMETERS", "PYTHONPYCACHEPREFIX", "PYTHONDONTWRITEBYTECODE",
                   "AGENT_PLATFORM_ROOT", engine_stop.OWNER_ENV)
        self.assertEqual({key: value for key, value in environment.items() if key not in changed},
                         {key: value for key, value in before.items() if key not in changed})


class ForeignOrphanSweepTest(RunnerCase):
    def test_an_orphan_a_launched_member_leaves_survives_this_process_end_tree_sweep(self):
        # This process imported `engine_stop`, so its environment holds the token a member would inherit
        # if the runner launched members with the parent environment; `end_tree` here sweeps the
        # init-parented orphans that carry it. The runner is started, and its member is running, before
        # `end_tree` is entered; the member is released during the second walk of the poller, so the orphan
        # it leaves is new to that walk and its group leader, and no start-up of the runner lies inside the
        # window `end_tree` waits for.
        self.assertIn(engine_stop.OWNER_ENV, os.environ)
        pidfile, ready, release = self.work / "orphan.pid", self.work / "ready", self.work / "release"
        starter = ("import subprocess, sys; "
                   "p = subprocess.Popen(['sleep', '3600'], start_new_session=True, stdin=subprocess.DEVNULL, "
                   "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
                   "open(sys.argv[1], 'w').write(str(p.pid))")
        self.member("daemon.sh", f'touch "{ready}"\n'
                                 f'while [ ! -e "{release}" ]; do sleep 0.01; done\n'
                                 f'"{sys.executable}" -c "{starter}" "{pidfile}"\n')
        runner = subprocess.Popen(
            [sys.executable, "-m", "agent_tools.delivery.suite_runner", "daemon.sh"],
            cwd=self.work, env=self.environment(1, 1, {}), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

        def teardown() -> None:
            # The member waits for `release`: free it first, so a failed assertion above leaves it no runner to hold,
            # then end the runner inside the allowance and whatever orphan the member published.
            release.touch()
            if runner.poll() is None:
                try:
                    runner.communicate(timeout=PROCESS_WAIT_SECONDS)
                except subprocess.TimeoutExpired:
                    runner.kill()
                    runner.wait(timeout=PROCESS_WAIT_SECONDS)
            with contextlib.suppress(OSError, ValueError):
                subprocess.run(["kill", "-9", str(int(pidfile.read_text()))], capture_output=True, check=False)

        self.addCleanup(teardown)
        deadline = time.monotonic() + PROCESS_WAIT_SECONDS
        while not ready.exists():
            self.assertLess(time.monotonic(), deadline, "the member did not start")
            self.assertIsNone(runner.poll(), "the runner ended before the member started")
            time.sleep(0.01)
        root = subprocess.Popen(["sleep", "3600"], start_new_session=True, stdin=subprocess.DEVNULL)
        self.addCleanup(lambda: subprocess.run(["kill", "-9", str(root.pid)], capture_output=True, check=False))
        threading.Thread(target=root.wait, daemon=True).start()  # the root leaves the table once it ends
        real_walk = engine_stop._walk
        walks: list[int] = []
        seen: list[bool] = []

        def walk():
            # At the second walk the member is released and the walk returns the table that shows its orphan under
            # init, so the sweep of that walk sees it as new. The wait is for the orphan alone, inside the time
            # `end_tree` itself waits; the runner's output is read after `end_tree` returns, outside the poller.
            walks.append(1)
            if len(walks) != 2:
                return real_walk()
            release.touch()
            stop = time.monotonic() + engine_stop.END_SECONDS
            while time.monotonic() < stop:
                table = real_walk()
                with contextlib.suppress(OSError, ValueError):
                    if table is not None and table.get(int(pidfile.read_text()), (None,))[0] == 1:
                        seen.append(True)
                        return table
                time.sleep(0.01)
            return real_walk()

        with mock.patch.object(engine_stop, "_walk", walk):
            engine_stop.end_tree(root.pid)
        self.assertEqual(seen, [True], "the orphan never appeared under init during the second walk")
        output, _ = runner.communicate(timeout=PROCESS_WAIT_SECONDS)
        self.assertEqual(runner.returncode, 0, output)
        orphan = int(pidfile.read_text())
        self.assertEqual(engine_stop._owned({orphan}), set())
        self.assertTrue(process_alive(orphan))


class GitMaintenanceTest(RunnerCase):
    """A commit under the runner starts no `git maintenance` child (issue 496),
    against a control that shows the same commit outside the runner does."""

    def environment(self, cap: int, total: int, extra: dict) -> dict:
        return without_command_git_config(super().environment(cap, total, extra))

    def trace_events(self) -> list[dict]:
        return [json.loads(line)
                for line in self.trace.read_text(encoding="utf-8").splitlines() if line]

    def setUp(self) -> None:
        super().setUp()
        self.trace = self.work.parent / "trace.jsonl"
        self.commit = self.member("commit.sh", COMMIT_MEMBER)

    def commit_under_the_runner(self, jobs: str) -> None:
        result = self.run_suite("--jobs", jobs, self.commit,
                                env={"SUITE_RUNNER_TEST_TRACE": str(self.trace)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        events = self.trace_events()
        self.assertTrue(any(event["event"] == "start" and "commit" in event["argv"]
                            for event in events), events)
        self.assertEqual([event["argv"] for event in events
                          if "maintenance" in event.get("argv", [])], [])

    def test_a_commit_in_serial_mode_starts_no_maintenance_child(self):
        self.commit_under_the_runner("1")

    def test_a_commit_in_parallel_mode_starts_no_maintenance_child(self):
        self.commit_under_the_runner("2")

    def test_the_same_commit_outside_the_runner_starts_a_maintenance_child(self):
        # maintenance.autoDetach=false runs the maintenance child in the
        # foreground, so it has finished when the commit returns.
        environment = {**self.environment(1, 1, {"SUITE_RUNNER_TEST_TRACE": str(self.trace)}),
                       "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "maintenance.autoDetach",
                       "GIT_CONFIG_VALUE_0": "false"}
        result = subprocess.run(
            ["bash", self.commit], cwd=self.work, env=environment,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300,
            check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        children = [event["argv"] for event in self.trace_events()
                    if event["event"] == "child_start"]
        self.assertTrue(any(argv[:4] == ["git", "maintenance", "run", "--auto"]
                            for argv in children), children)


class BytecodeCacheTest(RunnerCase):
    """The members of a run share one bytecode cache that the runner creates and
    removes, at both launch sites (issue 499). This module runs under the suite
    runner, so each case hands the inner runner a sentinel `PYTHONPYCACHEPREFIX`
    and `PYTHONDONTWRITEBYTECODE=1` of its own: a case that kept the outer run's
    cache would pass against a runner that sets nothing."""

    def setUp(self) -> None:
        super().setUp()
        self.sentinel = self.work.parent / "sentinel-pycache"
        self.sentinel.mkdir()

    def environment(self, cap: int, total: int, extra: dict) -> dict:
        return {**super().environment(cap, total, extra),
                "PYTHONPYCACHEPREFIX": str(self.sentinel), "PYTHONDONTWRITEBYTECODE": "1"}

    def assert_members_share_one_removed_cache(self, jobs: str) -> None:
        members = [self.member(name, CACHE_MEMBER)
                   for name in ("test_cache_a.py", "test_cache_b.py")]
        result = self.run_suite("--jobs", jobs, *members)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        seen = {path.name: json.loads(path.read_text(encoding="utf-8"))
                for path in (self.barrier / "seen").iterdir()}
        self.assertEqual(sorted(seen), members)
        prefixes = {record["prefix"] for record in seen.values()}
        self.assertEqual(len(prefixes), 1, seen)
        prefix = prefixes.pop()
        self.assertIsNotNone(prefix, seen)
        self.assertNotEqual(Path(prefix).resolve(), self.sentinel, seen)
        self.assertEqual(seen, {member: {"prefix": prefix, "cached": True, "writing": True,
                                         "beside": False} for member in members})
        self.assertFalse(Path(prefix).exists(), prefix)

    def test_serial_members_share_one_cache_the_run_removes(self):
        self.assert_members_share_one_removed_cache("1")

    def test_parallel_members_share_one_cache_the_run_removes(self):
        self.assert_members_share_one_removed_cache("2")


class BuildSlotDirectoryTest(RunnerCase):
    """Every member gets a throwaway build slot directory the run removes, never the host's (issue 2492)."""

    def test_every_member_takes_a_build_slot_from_a_throwaway_directory_while_every_slot_of_the_inherited_one_is_held(self):
        held_dir = self.work.parent / "held-slots"
        for jobs in ("1", "2"):
            with self.subTest(jobs=jobs), mock.patch.dict(os.environ, {build_slot.DIR_ENV: str(held_dir)}):
                os.environ.pop(build_slot.ENV, None)
                for old in (self.barrier / "seen").iterdir():
                    old.unlink()
                member = self.member("test_slot_probe.py", SLOT_PROBE_MEMBER)
                with build_slot.hold(1, on_wait=lambda: None, on_waited=lambda: None):
                    result = self.run_suite(
                        "--jobs", jobs, member,
                        env={build_slot.DIR_ENV: str(held_dir),
                             build_slot.ENV: f"{held_dir / 'slot-0.lock'}:99"})
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                seen = json.loads((self.barrier / "seen" / member).read_text(encoding="utf-8"))
                self.assertNotIn(seen["dir"], (str(held_dir), build_slot.DEFAULT_SLOT_DIR))
                self.assertTrue(seen["held"], seen)
                self.assertEqual(Path(seen["slot"].rsplit(":", 1)[0]).parent, Path(seen["dir"]), seen)
                self.assertTrue(seen["dir_exists"], seen)
                self.assertIsNone(seen["inherited_slot"], seen)
                self.assertFalse(Path(seen["dir"]).exists(), seen)

    def test_a_member_variable_naming_a_build_slot_directory_does_not_move_the_probe_to_it(self):
        real_dir = self.work.parent / "real-slots"
        real_dir.mkdir()
        for jobs in ("1", "2"):
            with self.subTest(jobs=jobs), mock.patch.dict(os.environ):
                os.environ.pop(build_slot.DIR_ENV, None)
                os.environ.pop(build_slot.ENV, None)
                for old in (self.barrier / "seen").iterdir():
                    old.unlink()
                member = self.member("test_slot_probe.py", SLOT_PROBE_MEMBER)
                result = self.run_suite(
                    "--jobs", jobs, member,
                    env={suite_member_env.ENV: f"*test_slot_probe.py={build_slot.DIR_ENV}=echo {real_dir}"})
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                seen = json.loads((self.barrier / "seen" / member).read_text(encoding="utf-8"))
                # The file the probe took its slot from is not under the directory the member variable named.
                self.assertTrue(seen["held"], seen)
                self.assertNotEqual(Path(seen["slot"].rsplit(":", 1)[0]).parent, real_dir, seen)
                self.assertNotEqual(seen["dir"], str(real_dir), seen)
                self.assertEqual(list(real_dir.iterdir()), [])

    def test_a_member_variable_naming_a_build_slot_variable_neither_skips_the_members_nor_runs_its_command(self):
        for name in (build_slot.DIR_ENV, build_slot.ENV):
            for jobs in ("1", "2"):
                with self.subTest(name=name, jobs=jobs), mock.patch.dict(os.environ):
                    os.environ.pop(build_slot.DIR_ENV, None)
                    os.environ.pop(build_slot.ENV, None)
                    for old in (self.barrier / "seen").iterdir():
                        old.unlink()
                    member = self.member("test_slot_probe.py", SLOT_PROBE_MEMBER)
                    result = self.run_suite(
                        "--jobs", jobs, member,
                        env={suite_member_env.ENV: f"*test_slot_probe.py={name}=false"})
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertNotIn("skipped", result.stderr)
                    self.assertNotIn("nothing left to run", result.stdout)
                    seen = json.loads((self.barrier / "seen" / member).read_text(encoding="utf-8"))
                    self.assertTrue(seen["held"], seen)


class RecipeWiringTest(unittest.TestCase):
    def test_the_recipe_hands_its_member_entries_to_the_runner(self):
        lines = (REPO_ROOT / "justfile").read_text(encoding="utf-8").splitlines()
        start = lines.index("agent-workflow-tests *args:")
        end = next((i for i in range(start + 1, len(lines)) if not lines[i].startswith("  ")), len(lines))
        body = lines[start + 1:end]
        self.assertEqual(
            body[0],
            '  {{dotnet_env}}; {{build_slot}} sh -c \'dir="$1"; path="$2"; shift 2;'
            ' tools="$(nix build --no-link --print-out-paths "$dir#agent-platform.tools")"'
            ' && test -n "$tools" && AGENT_PLATFORM_TOOLS="$tools/bin"'
            ' PYTHONPATH="$path" python3 -m agent_tools.delivery.suite_runner "$@"\''
            ' sh {{quote(justfile_directory())}} {{quote(agent_tools_path)}} {{args}} \\')
        self.assertTrue(all(line.endswith(" \\") for line in body[:-1]), body)
        self.assertFalse(body[-1].endswith("\\"), body[-1])
        entries = [line.strip().removesuffix(" \\") for line in body[1:]]
        self.assertTrue(all(line.startswith("    ") for line in body[1:]), body)
        self.assertEqual(entries[:2], ["'tests/test_*.py'", "'home/common/agent-skills/tests/test_*.py'"])
        self.assertIn(EVAL_TREE_SCRIPT, entries)
        members = suite_runner.suite_members("\n".join(lines), REPO_ROOT)
        self.assertIn("tests/test_suite_runner.py", members)
        suite_runner.validate_members(members, REPO_ROOT)

    def recipe_command(self) -> str:
        lines = (REPO_ROOT / "justfile").read_text(encoding="utf-8").splitlines()
        first = lines[lines.index("agent-workflow-tests *args:") + 1]
        return (first.strip().removesuffix(" \\").removeprefix("{{dotnet_env}}; ")
                .replace("{{build_slot}} ", "")  # the build slot is the wrapper's, not this stub run's
                .replace("{{quote(justfile_directory())}}", "/repo")
                .replace("{{quote(agent_tools_path)}}", "/repo/python").replace("{{args}}", ""))

    def run_recipe(self, nix_script: str) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp) / "bin"
            bin_dir.mkdir()
            marker = Path(tmp) / "ran"
            for name, body in (("nix", nix_script),
                               ("python3", f'echo "$AGENT_PLATFORM_TOOLS" > "{marker}"\n')):
                fake = bin_dir / name
                fake.write_text("#!/bin/sh\n" + body, encoding="utf-8")
                fake.chmod(0o755)
            done = subprocess.run(
                ["/bin/sh", "-c", self.recipe_command()], env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
                capture_output=True, text=True, timeout=60)
            return done.returncode, marker.read_text(encoding="utf-8").strip() if marker.exists() else ""

    def test_the_suite_never_starts_when_the_pinned_tools_do_not_build(self):
        self.assertNotEqual(self.run_recipe("exit 1\n")[0], 0)
        self.assertEqual(self.run_recipe("exit 1\n")[1], "")
        self.assertEqual(self.run_recipe("exit 0\n")[1], "")

    def test_the_suite_starts_with_the_built_tools_directory(self):
        self.assertEqual(self.run_recipe("echo /pinned\n"), (0, "/pinned/bin"))


TMPDIR_MEMBER = (
    "import os, tempfile, unittest\n"
    "class T(unittest.TestCase):\n"
    "    def test_it(self):\n"
    "        open(os.environ['SUITE_RUNNER_TEST_SEEN'], 'w').write(tempfile.gettempdir())\n"
    "        self.assertEqual(os.environ.get('SUITE_RUNNER_TEST_FAIL'), None)\n")


# Two members that overlap: each lists its TMPDIR, puts a file in it and waits for the other to
# do the same. Then test_a.py leaves a read-only directory holding a file and ends, while
# test_b.py stays until test_a.py's TMPDIR is gone and records that its own still exists.
OWN_TMPDIR_MEMBER = textwrap.dedent('''\
    import json
    import os
    import tempfile
    import time
    import unittest
    from pathlib import Path

    SEEN = Path(os.environ["SUITE_RUNNER_TEST_SEEN"])
    NAME = Path(__file__).name


    def wait_for(condition, message):
        deadline = time.monotonic() + 60
        while not condition():
            if time.monotonic() > deadline:
                raise AssertionError(message)
            time.sleep(0.01)


    class Member(unittest.TestCase):
        def test_member(self):
            tmp = Path(tempfile.gettempdir())
            listing = sorted(path.name for path in tmp.iterdir())
            (tmp / f"file-of-{NAME}").write_text("x")
            (SEEN / f"{NAME}.json").write_text(json.dumps(
                {"tmpdir": str(tmp), "listing": listing}))
            wait_for(lambda: len(list(SEEN.glob("test_*.json"))) == 2,
                     "the other member never started")
            if NAME == "test_a.py":
                locked = tmp / "locked"
                locked.mkdir()
                (locked / "file").write_text("x")
                locked.chmod(0o500)
            else:
                first = Path(json.loads((SEEN / "test_a.py.json").read_text())["tmpdir"])
                wait_for(lambda: not first.exists(), "the first member's TMPDIR survived it")
                (SEEN / "after.json").write_text(json.dumps({"own_exists": tmp.exists()}))
            self.assertEqual(os.environ.get("SUITE_RUNNER_TEST_FAIL"), None)
''')


class FakeClock:
    """A clock that advances 0.01 per reading and counts the readings."""

    def __init__(self) -> None:
        self.calls = 0
        self.now = 0.0

    def __call__(self) -> float:
        self.calls += 1
        self.now = 0.01 * self.calls
        return self.now


def writable(root: str) -> None:
    """Make every directory under `root` writable again, so a failed case can clean up."""
    for directory, _, _ in os.walk(root, topdown=True):
        os.chmod(directory, 0o755)


class ParallelMemberTmpdirTest(RunnerCase):
    def run_pair(self, env: dict) -> tuple[subprocess.CompletedProcess, dict[str, dict]]:
        seen = self.barrier / f"own-tmpdir-{len(list(self.barrier.iterdir()))}"
        seen.mkdir()
        members = [self.member(name, OWN_TMPDIR_MEMBER) for name in ("test_a.py", "test_b.py")]
        result = self.run_suite("--jobs", "2", *members,
                                env={"SUITE_RUNNER_TEST_SEEN": str(seen), **env})
        records = {path.name: json.loads(path.read_text()) for path in seen.iterdir()}
        return result, records

    def test_a_stale_run_directory_in_the_inherited_tmpdir_is_swept_by_the_disk_fallback(self):
        root = self.barrier / "root-sweep"
        root.mkdir()
        stale = root / "suite-runner-tmp-stale"
        stale.mkdir()
        (stale / "file").write_text("x")
        os.utime(stale, (time.time() - 90000, time.time() - 90000))
        result, _ = self.run_pair({"SUITE_RUNNER_SCRATCH": "disk", "TMPDIR": str(root)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(stale.exists())

    def test_a_member_directory_that_cannot_be_removed_fails_its_member(self):
        name = self.member("test_ok.py", "import unittest\nclass T(unittest.TestCase):\n"
                                         "    def test_x(self): pass\n")
        original = tempfile.TemporaryDirectory.cleanup

        def cleanup(directory):
            original(directory)
            if Path(directory.name).name.startswith("member"):
                raise PermissionError(13, "Permission denied", directory.name)

        out = io.BytesIO()
        cwd = os.getcwd()
        os.chdir(self.work)
        try:
            with mock.patch.object(tempfile.TemporaryDirectory, "cleanup", cleanup), \
                    mock.patch.dict(os.environ, {"SUITE_RUNNER_SCRATCH": "disk"}):
                code = suite_runner.run_suite([name], jobs=2, out=out)
        finally:
            os.chdir(cwd)
        text = out.getvalue().decode()
        self.assertEqual(code, 1, text)
        self.assertRegex(text, r"member0-\S+ was not removed: .*Permission denied")
        self.assertRegex(text, r"suite-runner: end test_ok\.py failed exit=1 ")

    def test_a_run_start_stops_sweeping_at_the_bound_and_its_member_runs_while_work_is_pending(self):
        root = self.barrier / "root-bounded"
        root.mkdir()
        old = time.time() - 90000
        for index in range(40):
            stale = root / f"suite-runner-tmp-old-{index}"
            stale.mkdir()
            for number in range(50):
                (stale / f"file-{number}").write_text("x")
            os.utime(stale, (old, old))
        name = self.member("test_pending.py", textwrap.dedent('''\
            import os
            import unittest


            class PendingTest(unittest.TestCase):
                def test_sweep_work_is_left(self):
                    names = os.listdir(os.environ["PENDING_ROOT"])
                    self.assertTrue(any(entry.startswith(("suite-runner-tmp-old-", "suite-runner-swept-"))
                                        for entry in names), names)
            '''))
        fake = FakeClock()
        out = io.BytesIO()
        cwd = os.getcwd()
        os.chdir(self.work)
        try:
            with mock.patch.dict(os.environ, {"SUITE_RUNNER_SCRATCH": str(root),
                                              "PENDING_ROOT": str(root)}), \
                    mock.patch.object(suite_runner, "sweep_clock", fake), \
                    mock.patch.object(suite_runner, "SCRATCH_SWEEP_SECONDS", 0.5):
                code = suite_runner.run_suite([name], jobs=2, out=out)
        finally:
            os.chdir(cwd)
        self.assertEqual(code, 0, out.getvalue().decode())
        self.assertLessEqual(fake.now, 0.51)
        pending = [entry for entry in os.listdir(root)
                   if entry.startswith(("suite-runner-tmp-old-", "suite-runner-swept-"))]
        left = sum(len(files) for entry in pending for _, _, files in os.walk(root / entry))
        self.assertTrue(0 < left < 40 * 50, left)  # swept before the member started, but not all of it

    def test_each_parallel_member_gets_its_own_empty_tmpdir_removed_after_it_ends(self):
        for name, extra, code in (("passing", {}, 0), ("failing", {"SUITE_RUNNER_TEST_FAIL": "1"}, 1)):
            for scratch in ("disk", "named"):
                with self.subTest(name, scratch=scratch):
                    root = self.barrier / f"root-{name}-{scratch}"
                    root.mkdir()
                    env = ({"SUITE_RUNNER_SCRATCH": "disk", "TMPDIR": str(root)}
                           if scratch == "disk" else {"SUITE_RUNNER_SCRATCH": str(root)})
                    result, records = self.run_pair({**env, **extra})
                    self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                    self.assertEqual(sorted(records), ["after.json", "test_a.py.json", "test_b.py.json"],
                                     result.stdout + result.stderr)
                    # test_b.py saw test_a.py's directory gone while its own survived.
                    self.assertEqual(records["after.json"], {"own_exists": True})
                    tmpdirs = [Path(records[f"test_{n}.py.json"]["tmpdir"]) for n in "ab"]
                    self.assertNotEqual(tmpdirs[0], tmpdirs[1])
                    self.assertEqual(tmpdirs[0].parent, tmpdirs[1].parent)
                    self.assertEqual(tmpdirs[0].parent.parent, root)
                    self.assertTrue(tmpdirs[0].parent.name.startswith("suite-runner-tmp-"))
                    for n in "ab":
                        self.assertEqual(records[f"test_{n}.py.json"]["listing"], [])
                    self.assertEqual(list(root.iterdir()), [])


class ScratchRootTest(unittest.TestCase):
    def test_the_choice_follows_the_variable_then_the_memory_directory(self):
        with tempfile.TemporaryDirectory() as memory:
            missing = os.path.join(memory, "absent")
            table = [
                ({}, memory, memory),
                ({"SUITE_RUNNER_SCRATCH": ""}, memory, memory),
                ({}, missing, None),
                ({"SUITE_RUNNER_SCRATCH": "disk"}, memory, None),
                ({"SUITE_RUNNER_SCRATCH": "/named/dir"}, memory, "/named/dir"),
                ({"SUITE_RUNNER_SCRATCH": "/named/dir"}, missing, "/named/dir"),
                ({"SUITE_RUNNER_SCRATCH": "relative/dir"}, missing,
                 os.path.abspath("relative/dir")),
            ]
            for environ, root, expected in table:
                with self.subTest(environ=environ, root=root):
                    self.assertEqual(suite_runner.scratch_root(environ, root), expected)

    def test_a_memory_directory_is_usable_only_with_room_and_where_a_script_runs(self):
        with tempfile.TemporaryDirectory() as memory:
            self.assertIs(suite_runner.usable_memory_root(memory, 1), True)
            self.assertIs(suite_runner.usable_memory_root(memory, 2 ** 62), False)
            self.assertIs(suite_runner.usable_memory_root(os.path.join(memory, "absent"), 1), False)
            with mock.patch.object(suite_runner, "_runs", return_value=False):
                self.assertIs(suite_runner.usable_memory_root(memory, 1), False)
            with mock.patch.object(suite_runner.os, "posix_spawn",
                                   side_effect=PermissionError("noexec")):
                self.assertIs(suite_runner.usable_memory_root(memory, 1), False)
            self.assertEqual(os.listdir(memory), [])
        with tempfile.NamedTemporaryFile() as handle:
            self.assertIs(suite_runner.usable_memory_root(handle.name, 1), False)

    def test_only_this_users_day_old_run_directories_are_swept(self):
        with tempfile.TemporaryDirectory() as root:
            now = time.time()
            made = {}
            for name, age in (("suite-runner-tmp-old", 90000), ("suite-runner-tmp-new", 60),
                              ("other-old", 90000)):
                made[name] = Path(root, name)
                made[name].mkdir()
                (made[name] / "file").write_text("x")
                os.utime(made[name], (now - age, now - age))
            Path(root, "suite-runner-tmp-file").write_text("x")
            os.utime(Path(root, "suite-runner-tmp-file"), (now - 90000, now - 90000))
            suite_runner.sweep_stale_scratch(root, now)
            self.assertEqual(sorted(os.listdir(root)),
                             ["other-old", "suite-runner-tmp-file", "suite-runner-tmp-new"])
            suite_runner.sweep_stale_scratch(os.path.join(root, "absent"), now)

    def test_a_sweep_stops_at_its_budget_on_a_fake_clock_and_the_next_sweep_finishes(self):
        with tempfile.TemporaryDirectory() as root:
            now = time.time()
            old = Path(root, "suite-runner-tmp-old")
            for directory in range(10):
                (old / f"d{directory}").mkdir(parents=True)
                for number in range(100):
                    (old / f"d{directory}" / f"f{number}").write_text("x")
            os.utime(old, (now - 90000, now - 90000))
            fake = FakeClock()
            suite_runner.sweep_stale_scratch(root, now, budget=2.0, clock=fake)
            names = os.listdir(root)
            self.assertNotIn("suite-runner-tmp-old", names)
            swept = [name for name in names if name.startswith("suite-runner-swept-")]
            self.assertEqual(len(swept), 1, names)
            left = sum(len(files) for _, _, files in os.walk(os.path.join(root, swept[0])))
            self.assertGreaterEqual(left, 800)
            self.assertLessEqual(fake.calls, 201)
            suite_runner.sweep_stale_scratch(root, now, budget=3600.0, clock=fake)
            self.assertEqual(os.listdir(root), [])

    def test_the_walk_and_the_renames_also_stop_at_the_budget(self):
        with tempfile.TemporaryDirectory() as root:
            now = time.time()
            for index in range(300):
                directory = Path(root, f"suite-runner-tmp-old-{index}")
                directory.mkdir()
                (directory / "file").write_text("x")
                os.utime(directory, (now - 90000, now - 90000))
            fake = FakeClock()
            suite_runner.sweep_stale_scratch(root, now, budget=1.0, clock=fake)
            self.assertLessEqual(fake.calls, 101)
            untouched = [name for name in os.listdir(root)
                         if name.startswith("suite-runner-tmp-old-")]
            self.assertGreaterEqual(len(untouched), 200)

    def test_a_walk_that_fills_the_budget_still_removes_the_trees_it_found(self):
        with tempfile.TemporaryDirectory() as root:
            now = time.time()
            for index in range(300):
                directory = Path(root, f"suite-runner-tmp-old-{index}")
                directory.mkdir()
                (directory / "file").write_text("x")
                os.utime(directory, (now - 90000, now - 90000))
            suite_runner.sweep_stale_scratch(root, now, budget=1.0, clock=FakeClock())
            self.assertLessEqual(len(os.listdir(root)), 290)

    def test_a_directory_that_is_a_link_is_not_entered_and_nothing_behind_it_is_removed(self):
        with tempfile.TemporaryDirectory() as parent:
            outside = Path(parent, "outside")
            (outside / "deeper").mkdir(parents=True)
            (outside / "keep.txt").write_text("x")
            (outside / "deeper" / "keep.txt").write_text("x")
            link = Path(parent, "link")
            link.symlink_to(outside, target_is_directory=True)
            self.assertIs(suite_runner._empty_tree(str(link), math.inf, time.monotonic), True)
            self.assertEqual(sorted(p.relative_to(outside).as_posix() for p in outside.rglob("*")),
                             ["deeper", "deeper/keep.txt", "keep.txt"])

    def test_a_directory_replaced_by_a_link_after_it_was_seen_is_not_entered(self):
        with tempfile.TemporaryDirectory() as parent:
            root, outside = Path(parent, "root"), Path(parent, "outside")
            root.mkdir()
            outside.mkdir()
            (outside / "keep.txt").write_text("x")
            swept = root / "suite-runner-swept-abc"
            (swept / "sub").mkdir(parents=True)
            (swept / "sub" / "inner").write_text("x")
            real_open = os.open

            def replacing(path, flags, *args, **kwargs):
                if path == "sub" and kwargs.get("dir_fd") is not None and not (swept / "sub").is_symlink():
                    (swept / "sub" / "inner").unlink()
                    (swept / "sub").rmdir()
                    (swept / "sub").symlink_to(outside, target_is_directory=True)
                return real_open(path, flags, *args, **kwargs)

            with mock.patch.object(suite_runner.os, "open", replacing):
                suite_runner.sweep_stale_scratch(str(root), time.time())
            self.assertEqual(os.listdir(outside), ["keep.txt"])
            self.assertTrue((swept / "sub").is_symlink())
            suite_runner.sweep_stale_scratch(str(root), time.time())
            self.assertEqual(os.listdir(root), [])
            self.assertEqual(os.listdir(outside), ["keep.txt"])

    def test_a_read_only_tree_copied_from_the_nix_store_is_removed(self):
        with tempfile.TemporaryDirectory() as root:
            self.addCleanup(writable, root)
            tree = Path(root, "suite-runner-tmp-ro")
            (tree / "sub" / "deeper").mkdir(parents=True)
            (tree / "sub" / "deeper" / "g").write_text("x")
            (tree / "sub" / "f").write_text("x")
            os.utime(tree, (time.time() - 90000, time.time() - 90000))
            for directory in (tree / "sub" / "deeper", tree / "sub", tree):
                os.chmod(directory, 0o555)
            suite_runner.sweep_stale_scratch(root, time.time())
            self.assertEqual(os.listdir(root), [])

    def test_a_swept_folder_is_removed_whatever_its_age_and_no_link_is_followed(self):
        with tempfile.TemporaryDirectory() as parent:
            root = Path(parent, "root")
            outside = Path(parent, "outside")
            root.mkdir()
            outside.mkdir()
            (outside / "keep.txt").write_text("x")
            swept = root / "suite-runner-swept-abc"
            swept.mkdir()
            (swept / "file").write_text("x")
            (swept / "link").symlink_to(outside)
            (root / "suite-runner-tmp-new").mkdir()
            suite_runner.sweep_stale_scratch(str(root), time.time())
            self.assertEqual(sorted(os.listdir(root)), ["suite-runner-tmp-new"])
            self.assertTrue((outside / "keep.txt").exists())


class ScratchDirectoryTest(RunnerCase):
    def seen_tmpdir(self, env: dict) -> tuple[subprocess.CompletedProcess, str]:
        seen = self.barrier / "tmpdir"
        member = self.member("test_tmp.py", TMPDIR_MEMBER)
        result = self.run_suite("--jobs", "1", member,
                                env={"SUITE_RUNNER_TEST_SEEN": str(seen), **env})
        return result, seen.read_text()

    def test_members_get_a_run_directory_under_the_named_root_and_it_is_removed(self):
        for name, extra, code in (("passing", {}, 0), ("failing", {"SUITE_RUNNER_TEST_FAIL": "1"}, 1)):
            with self.subTest(name):
                root = self.barrier / f"scratch-{name}"
                root.mkdir()
                result, seen = self.seen_tmpdir({"SUITE_RUNNER_SCRATCH": str(root), **extra})
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertEqual(Path(seen).parent, root)
                self.assertTrue(Path(seen).name.startswith("suite-runner-tmp-"))
                self.assertEqual(list(root.iterdir()), [])

    def test_disk_keeps_the_inherited_tmpdir(self):
        inherited = self.barrier / "inherited"
        inherited.mkdir()
        result, seen = self.seen_tmpdir({"SUITE_RUNNER_SCRATCH": "disk", "TMPDIR": str(inherited)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(Path(seen), inherited)
