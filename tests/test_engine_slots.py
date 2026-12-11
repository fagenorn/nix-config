"""Contract tests for the engine's agent slots (#1522): `engine deliver` runs only on a host whose
declaration admits the engine route, and an agent session holds one counted slot of its run.

Each case runs `engine deliver` against the stand-in project command
(tests/fixtures/engine-deliver/standin.py) or, for an agent step, the stand-in launcher
(tests/fixtures/engine-slots/launcher.py), with the host declaration the case writes.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from agent_tools.delivery import engine_ledger, engine_shell, engine_slots
from tests.process_liveness import process_alive as alive  # the system ps, never the first on PATH (ADR-system-008)
from tests.test_engine_deliver_on_dotnet import EngineProject, step
from tests.test_engine_session import agent_step, copy_roles, one_step, write_procedures

TIER = "integration"  # every case runs `engine deliver` against a stand-in

REPO_ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = REPO_ROOT / "tests/fixtures/engine-slots/launcher.py"
HOLDER = REPO_ROOT / "tests/fixtures/engine-slots/holder.py"
BUILD_HOLDER = REPO_ROOT / "tests/fixtures/build-slot/holder.py"
CLAUDE_CODE = {"support": "supported", "agent_slots": 7}
ONE_SLOT = {"schema_version": 1,
            "routes": {"claude-code": CLAUDE_CODE,
                       "engine": {"support": "supported", "agent_slots": 1}}}
TWO_SLOTS = {"schema_version": 1,
             "routes": {"claude-code": CLAUDE_CODE,
                        "engine": {"support": "supported", "agent_slots": 2}}}


def install_launcher(project: EngineProject, mode: str) -> Path:
    """Put the stand-in launcher first on the project's PATH; return the log it appends to."""
    log = project.tmp / "launcher.log"
    launcher = project.bin / "claude-account"
    launcher.write_text(f"#!/bin/sh\nexec {sys.executable} {LAUNCHER} {log} {mode} \"$@\"\n",
                        encoding="utf-8")
    launcher.chmod(0o755)
    return log


def held_slots(run: Path) -> int:
    """The slot files of `run` that some descriptor holds, probed with a fresh open."""
    held = 0
    for path in sorted((run / "slots").glob("slot-*.lock")):
        descriptor = os.open(path, os.O_RDWR)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            held += 1
        finally:
            os.close(descriptor)
    return held


def kill_quietly(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def heavy(document: dict) -> dict:
    """`document`, a command step, marked `heavy`: the engine holds a build slot around its processes."""
    return {**document, "heavy": True}


def started(project: EngineProject) -> list[dict]:
    """The `process_started` events of every run of `project`."""
    return [e for run in project.runs() for e in project.events(run) if e["event"] == "process_started"]


def wait_for(test: unittest.TestCase, condition, message: str, seconds: float = 30) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.05)
    test.fail(message)


class RouteRefusalTest(unittest.TestCase):
    def test_deliver_refuses_each_route_the_declaration_does_not_admit(self) -> None:
        cases = (
            ("missing", None, "declaration_missing"),
            ("invalid", "{", "declaration_invalid"),
            ("unsupported",
             {"schema_version": 1,
              "routes": {"claude-code": CLAUDE_CODE, "engine": {"support": "unsupported"}}},
             "declared_unsupported"),
            ("undeclared",
             {"schema_version": 1,
              "routes": {"claude-code": CLAUDE_CODE, "codex": {"support": "unsupported"}}},
             "route_undeclared"),
            # These guard the shape of `build_slot_wrapped_repositories`. They pass without the member too (a host that does
            # not know it refuses every unknown member as `declaration_invalid`, so a bad value and an unknown member read the
            # same); the admitted list is proved by `test_a_declaration_listing_wrapped_repositories_is_admitted` and the
            # slot behavior by `HostBuildSlotsTest`.
            *((f"wrapped repositories {label}", {**ONE_SLOT, "build_slot_wrapped_repositories": listed}, "declaration_invalid")
              for label, listed in (("not a list", "fagenorn/nix-config"), ("a duplicate", ["a/b", "a/b"]),
                                    ("not a slug", ["nix-config"]), ("not a string", [3]), ("in capitals", ["Fagenorn/Nix-Config"]))),
        )
        for label, value, code in cases:
            with self.subTest(label):
                project = EngineProject(self)
                project.declare(value)
                procedures = project.procedures([step("a", "standin-record", "done")])
                done = project.deliver(procedures)
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertEqual(done.stdout, "")
                self.assertEqual(len(done.stderr.splitlines()), 1, done.stderr)
                self.assertTrue(done.stderr.startswith(f"engine: {code}:"), done.stderr)
                self.assertEqual(project.runs(), [])
                self.assertFalse(project.record.exists())
                self.assertFalse((project.world.home / ".agents/state/engine/runs").exists())

    def test_a_declaration_admitting_the_engine_route_runs(self) -> None:
        project = EngineProject(self)
        project.declare({"schema_version": 1,
                         "routes": {"engine": {"support": "supported", "agent_slots": 1}}})
        done = project.deliver(project.procedures([step("a", "standin-json", "done")]))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(project.runs()), 1)

    def test_a_declaration_listing_wrapped_repositories_is_admitted(self) -> None:
        for label, listed in (("one repository", ["fagenorn/nix-config"]), ("none", [])):
            with self.subTest(label):
                project = EngineProject(self)
                project.declare({**ONE_SLOT, "build_slot_wrapped_repositories": listed})
                done = project.deliver(project.procedures([step("a", "standin-json", "done")]))
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(len(project.runs()), 1)


class SlotWaitTest(unittest.TestCase):
    def test_a_launch_with_every_slot_held_waits_then_launches_once_one_is_freed(self) -> None:
        project = EngineProject(self)
        project.env.pop("CLAUDE_ACCOUNT", None)
        copy_roles(project, "implementer")
        project.declare(ONE_SLOT)
        log = install_launcher(project, "reply")
        procedures = write_procedures(project, [
            step("a", "standin-block", "b"), step("b", "standin-json", "draft"),
            agent_step("draft", "implementer", {"drafted": "done", "stuck": "needs-owner"})])
        argv, options = project.command("deliver", "1512", "--procedures", str(procedures), "--plan", "blueprint",
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        process = subprocess.Popen(argv, **options)
        self.addCleanup(process.communicate)  # cleanups run last-in first: kill, then reap
        self.addCleanup(process.kill)

        def started() -> bool:
            runs = project.runs()
            return bool(runs) and any(
                e["event"] == "process_started" and e["step"] == "a"
                for e in project.events(runs[0]))

        wait_for(self, started, "the run never started its first step")
        (run,) = project.runs()
        ready = project.tmp / "ready"
        holder = subprocess.Popen([sys.executable, str(HOLDER), str(run / "slots"), "0",
                                   str(ready)])
        self.addCleanup(holder.wait)  # cleanups run last-in first: kill, then reap
        self.addCleanup(holder.kill)
        wait_for(self, ready.exists, "the holder never took the slot")
        project.release.write_text("go", encoding="utf-8")
        wait_for(self, lambda: any(e["event"] == "wait_started" for e in project.events(run)),
                 "the run never waited for a slot")
        time.sleep(1.0)
        waiting = project.events(run)
        status = project.status(1512)
        launched = log.exists()
        holder.send_signal(signal.SIGKILL)
        holder.wait()
        stdout, stderr = process.communicate(timeout=60)

        self.assertEqual([e for e in waiting if e["event"] == "session_starting"], [])
        self.assertFalse(launched)
        names = [(e["event"], e.get("step")) for e in waiting]
        self.assertLess(names.index(("transition_taken", "b")), names.index(("wait_started", None)))
        (started_wait,) = [e for e in waiting if e["event"] == "wait_started"]
        self.assertEqual({k: v for k, v in started_wait.items() if k != "at"},
                         {"event": "wait_started", "wait": "host-slot", "until": None})
        self.assertEqual(status.returncode, 0, status.stderr)
        state = json.loads(status.stdout)
        self.assertEqual(state["wait"], {"wait": "host-slot", "since": started_wait["at"],
                                         "until": None})
        self.assertEqual(state["step"], "draft")

        self.assertEqual(process.returncode, 0, stderr)
        self.assertEqual(json.loads(stdout)["end"], "done")
        events = project.events(run)
        self.assertEqual(len([e for e in events if e["event"] == "wait_started"]), 1)
        (ended,) = [e for e in events if e["event"] == "wait_ended"]
        self.assertEqual(ended["wait"], "host-slot")
        order = [(e["event"], e.get("step")) for e in events]
        self.assertLess(order.index(("wait_started", None)), order.index(("wait_ended", None)))
        self.assertLess(order.index(("wait_ended", None)),
                        order.index(("session_starting", "draft")))
        self.assertLess(order.index(("session_starting", "draft")),
                        order.index(("process_started", "draft")))
        lines = log.read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line)["held"] for line in lines], [1])


class SlotCountTest(unittest.TestCase):
    def test_deliver_holds_the_slot_that_is_free_of_the_declared_two(self) -> None:
        project = EngineProject(self)
        project.env.pop("CLAUDE_ACCOUNT", None)
        copy_roles(project, "implementer")
        project.declare(TWO_SLOTS)
        log = install_launcher(project, "reply")
        procedures = write_procedures(project, [
            step("a", "standin-block", "b"), step("b", "standin-json", "draft"),
            agent_step("draft", "implementer", {"drafted": "done", "stuck": "needs-owner"})])
        argv, options = project.command("deliver", "1512", "--procedures", str(procedures), "--plan", "blueprint",
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        process = subprocess.Popen(argv, **options)
        self.addCleanup(process.communicate)  # cleanups run last-in first: kill, then reap
        self.addCleanup(process.kill)
        wait_for(self, lambda: bool(project.runs()) and any(
            e["event"] == "process_started" and e["step"] == "a"
            for e in project.events(project.runs()[0])), "the run never started its first step")
        (run,) = project.runs()
        holders = []
        for index in (0, 1):
            ready = project.tmp / f"ready-{index}"
            holder = subprocess.Popen([sys.executable, str(HOLDER), str(run / "slots"),
                                       str(index), str(ready)])
            self.addCleanup(holder.wait)
            self.addCleanup(holder.kill)
            wait_for(self, ready.exists, f"the holder never took slot {index}")
            holders.append(holder)
        project.release.write_text("go", encoding="utf-8")
        wait_for(self, lambda: any(e["event"] == "wait_started" for e in project.events(run)),
                 "the run never waited for a slot")
        holders[1].send_signal(signal.SIGKILL)
        holders[1].wait()
        wait_for(self, lambda: any(e["event"] == "process_started" and e["step"] == "draft"
                                   for e in project.events(run)),
                 "the run did not launch on the freed slot")
        stdout, stderr = process.communicate(timeout=60)
        held_by_holder = held_slots(run)
        holders[0].send_signal(signal.SIGKILL)
        holders[0].wait()

        self.assertEqual(process.returncode, 0, stderr)
        self.assertEqual([json.loads(line)["held"]
                          for line in log.read_text(encoding="utf-8").splitlines()], [2])
        self.assertEqual(held_by_holder, 1)


class SlotReleaseTest(unittest.TestCase):
    def deliver_with(self, mode: str):
        project = EngineProject(self)
        project.env.pop("CLAUDE_ACCOUNT", None)
        copy_roles(project, "implementer")
        log = install_launcher(project, mode)
        procedures = one_step(project)
        with project.inside():
            if mode in ("reply", "orphan", "pipes"):
                code, _ = engine_shell.deliver(1512, procedures)
                self.assertEqual(code, 0)
            elif mode == "prose":  # a miss: resumed once, then `no-reply` stops the run
                code, _ = engine_shell.deliver(1512, procedures)
                self.assertEqual(code, 3)
            else:
                with self.assertRaises(engine_shell.Fault):
                    engine_shell.deliver(1512, procedures)
        pid_file = Path(f"{log}.orphan.pid")
        if pid_file.exists():
            self.addCleanup(kill_quietly, int(pid_file.read_text(encoding="utf-8")))
        (run,) = project.runs()
        lines = log.read_text(encoding="utf-8").splitlines()
        launches = 2 if mode == "prose" else 1  # each launch of a session holds its slot
        self.assertEqual([json.loads(line)["held"] for line in lines], [1] * launches)
        self.assertEqual(held_slots(run), 0)
        self.assertEqual([e for e in project.events(run) if e["event"] == "wait_started"], [])
        return log

    def test_a_slot_is_free_after_a_reply_a_missing_answer_and_a_killed_process(self) -> None:
        for mode in ("reply", "prose", "kill"):
            with self.subTest(mode):
                self.deliver_with(mode)

    def test_a_process_the_session_leaves_behind_holds_no_slot(self) -> None:
        log = self.deliver_with("orphan")
        os.kill(int(Path(f"{log}.orphan.pid").read_text(encoding="utf-8")), 0)

    def test_a_slot_is_free_when_a_process_left_behind_keeps_the_output_pipes_open(self) -> None:
        for mode in ("pipes", "killpipes"):
            with self.subTest(mode):
                started = time.monotonic()
                self.deliver_with(mode)
                self.assertLess(time.monotonic() - started, 30)


class BatchSlotsTest(unittest.TestCase):
    def two_delivers(self, project: EngineProject, procedures: Path, bound: int, *flags: str) -> list[str]:
        """Run `engine deliver` of issues 1512 and 1513 beside each other, each launching a stub session that
        marks `start`, waits until the marks hold two `start` lines or `bound` seconds pass (polling every 0.1 s),
        then runs the launcher and marks `end`; return the stub's `start`/`end` marks in order."""
        marks = project.tmp / "marks.log"
        stub = project.bin / "claude-account"
        stub.write_text(
            "#!/bin/sh\n"
            f"echo start >> {marks}\n"
            f"waited=0\nwhile [ \"$(cat {marks} 2>/dev/null | grep -c start)\" -lt 2 ] && [ $waited -lt {bound * 10} ]; do\n"
            "  sleep 0.1\n  waited=$((waited + 1))\ndone\n"
            f"{sys.executable} {LAUNCHER} {project.tmp / 'launcher.log'} reply \"$@\"\n"
            f"code=$?\necho end >> {marks}\nexit $code\n", encoding="utf-8")
        stub.chmod(0o755)
        processes = []
        for issue in (1512, 1513):
            argv, options = project.command("deliver", str(issue), "--procedures", str(procedures),
                                            "--plan", "blueprint", *flags,
                                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            processes.append(subprocess.Popen(argv, **options))
            self.addCleanup(processes[-1].communicate)
            self.addCleanup(processes[-1].kill)
            if issue == 1512:  # the second starts once the first session is live
                wait_for(self, marks.exists, "the first stub session never started")
        for process in processes:
            stdout, stderr = process.communicate(timeout=60)
            self.assertEqual(process.returncode, 0, stderr)
        return [line for line in marks.read_text(encoding="utf-8").split()]

    @staticmethod
    def most_live(marks: list) -> int:
        live = most = 0
        for mark in marks:
            live += 1 if mark == "start" else -1
            most = max(most, live)
        return most

    def project(self) -> tuple[EngineProject, Path]:
        project = EngineProject(self)
        project.env.pop("CLAUDE_ACCOUNT", None)
        copy_roles(project, "implementer")
        project.declare(ONE_SLOT)
        return project, one_step(project)

    def test_two_delivers_of_one_batch_share_its_declared_slots(self) -> None:
        project, procedures = self.project()
        batch = project.tmp / "batch"
        marks = self.two_delivers(project, procedures, 2, "--batch", str(batch))
        self.assertEqual(marks, ["start", "end", "start", "end"])
        self.assertEqual(self.most_live(marks), 1)
        runs = project.runs()
        self.assertEqual(len(runs), 2)
        self.assertEqual(sorted(p.name for p in (batch / "slots").iterdir()), ["slot-0.lock"])
        self.assertEqual([run for run in runs if (run / "slots").exists()], [])
        waits = [[e for e in project.events(run) if e["event"] in ("wait_started", "wait_ended")]
                 for run in runs]
        self.assertEqual(sorted(len(w) for w in waits), [0, 2])
        (waited,) = [w for w in waits if w]
        self.assertEqual([(e["event"], e["wait"]) for e in waited],
                         [("wait_started", "host-slot"), ("wait_ended", "host-slot")])

    def test_without_the_batch_flag_each_run_holds_its_own_slot_and_the_sessions_overlap(self) -> None:
        project, procedures = self.project()
        marks = self.two_delivers(project, procedures, 30)
        self.assertEqual(marks, ["start", "start", "end", "end"])
        self.assertEqual(self.most_live(marks), 2)
        self.assertEqual(len([run for run in project.runs() if (run / "slots").exists()]), 2)


class HostBuildSlotsTest(unittest.TestCase):
    def project_with_slots(self, builds: int = 1, directory: Path | None = None,
                           wrapped: tuple[str, ...] = ("example/engine",)) -> tuple[EngineProject, Path]:
        """A project whose host declares `builds` build slots, in a slot directory of its own (or `directory`), and lists
        `wrapped` as the repositories whose recipes take their own slot (the fixture's own, so no session holds one)."""
        project = EngineProject(self)
        project.env.pop("CLAUDE_ACCOUNT", None)
        slots = directory or project.tmp / "build-slots"
        project.env["BUILD_SLOT_DIR"] = str(slots)
        project.env["VERIFY_SLOT_DIR"] = str(project.tmp / "verify-slots")
        project.declare({**ONE_SLOT, "build_slots": builds, "build_slot_wrapped_repositories": list(wrapped)})
        return project, slots

    def hold_slot(self, project: EngineProject, slots: Path, ready: Path) -> subprocess.Popen:
        """A holder fixture that joins the line for the one build slot and writes `ready` once it has it."""
        holder = subprocess.Popen(
            [sys.executable, str(BUILD_HOLDER), "1", str(ready)],
            env={**os.environ, "BUILD_SLOT_DIR": str(slots), "PYTHONPATH": str(REPO_ROOT / "python")})
        self.addCleanup(holder.wait)  # cleanups run last-in first: kill, then reap
        self.addCleanup(holder.kill)
        return holder

    def deliver_process(self, project: EngineProject, procedures: Path, issue: int = 1512) -> subprocess.Popen:
        argv, options = project.command("deliver", str(issue), "--procedures", str(procedures), "--plan", "blueprint",
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        process = subprocess.Popen(argv, **options)
        self.addCleanup(process.communicate)  # cleanups run last-in first: kill, then reap
        self.addCleanup(process.kill)
        self.addCleanup(project.release.write_text, "go", encoding="utf-8")
        return process

    def test_an_agent_session_of_a_repository_whose_recipes_take_no_slot_holds_one_and_a_listed_repositorys_session_holds_none(self) -> None:
        for name, wrapped, held in (("unlisted", ("example/other",), True), ("listed", ("example/engine",), False)):
            with self.subTest(name):
                project, slots = self.project_with_slots(wrapped=wrapped)
                project.env["AGENT_BUILD_SLOT_HANDED"] = "1"  # an engine started from a marked shell: a held session must not inherit it
                copy_roles(project, "implementer")
                log = install_launcher(project, "block")
                seen = project.tmp / "session.env"
                launcher = project.bin / "claude-account"  # records the session's slot variables, then is the stand-in
                launcher.write_text(
                    f'#!/bin/sh\necho "slot=${{AGENT_BUILD_SLOT-unset}} handed=${{AGENT_BUILD_SLOT_HANDED-unset}}" > {seen}\n'
                    f'exec {sys.executable} {LAUNCHER} {log} block "$@"\n', encoding="utf-8")
                process = self.deliver_process(project, one_step(project))
                wait_for(self, Path(f"{log}.pid").exists, "the agent session never started")
                ready = project.tmp / "ready"
                holder = self.hold_slot(project, slots, ready)
                wait_for(self, lambda: ready.exists() or len(list(slots.glob("ticket-*.lock"))) == 1,
                         "the holder neither took the slot nor joined the line")
                time.sleep(1.0)
                self.assertEqual(ready.exists(), not held, "the holder's admission during the session is wrong")
                self.assertIsNone(process.poll())
                Path(f"{log}.release").write_text("go", encoding="utf-8")
                stdout, stderr = process.communicate(timeout=60)
                self.assertEqual(process.returncode, 0, stderr)
                wait_for(self, ready.exists, "the holder never took the slot after the session ended")
                self.assertIsNone(holder.poll())
                slot, handed = seen.read_text(encoding="utf-8").split()
                if held:
                    self.assertRegex(slot, r"^slot=.*/slot-0\.lock:\d+$")
                    self.assertEqual(handed, "handed=unset")
                else:
                    self.assertEqual((slot, handed), ("slot=unset", "handed=1"))

    def test_a_run_holds_a_build_slot_only_during_its_heavy_steps_and_another_run_takes_it_while_its_agent_step_runs(self) -> None:
        project, slots = self.project_with_slots()
        copy_roles(project, "implementer")
        log = install_launcher(project, "block")
        procedures = write_procedures(project, [
            heavy(step("a", "standin-nested", "draft")),
            agent_step("draft", "implementer", {"drafted": "c", "stuck": "needs-owner"}),
            heavy(step("c", "standin-block", "done"))])
        process = self.deliver_process(project, procedures)
        nested = project.tmp / "nested.code"
        wait_for(self, nested.exists, "the first heavy step never ran its nested verify-slot")
        ready = project.tmp / "ready"
        holder = self.hold_slot(project, slots, ready)
        wait_for(self, lambda: len(list(slots.glob("ticket-*.lock"))) == 1, "the holder never joined the line")
        time.sleep(1.0)
        self.assertFalse(ready.exists(), "the holder took the slot while the first heavy step ran")
        project.release.write_text("go", encoding="utf-8")
        wait_for(self, lambda: ready.exists() and Path(f"{log}.pid").exists(),
                 "the holder did not take the slot while the agent session ran")
        self.assertIsNone(process.poll())
        (run,) = project.runs()
        self.assertNotIn(("step_entered", "c"), [(e["event"], e.get("step")) for e in project.events(run)])
        Path(f"{log}.release").write_text("go", encoding="utf-8")
        wait_for(self, lambda: any(e["event"] == "wait_started" for e in project.events(run)),
                 "the second heavy step never waited for the slot")
        time.sleep(1.0)
        self.assertFalse(any(e["event"] == "process_started" and e["step"] == "c" for e in project.events(run)))
        holder.kill()  # its slot frees with it
        holder.wait()
        stdout, stderr = process.communicate(timeout=60)

        self.assertEqual(process.returncode, 0, stderr)
        self.assertEqual(nested.read_text(encoding="utf-8"), "0")  # the nested `--build` inherited the step's slot
        events = project.events(run)
        self.assertEqual([(e["event"], e["wait"]) for e in events if e["event"] in ("wait_started", "wait_ended")],
                         [("wait_started", "host-build"), ("wait_ended", "host-build")])
        order = [(e["event"], e.get("step")) for e in events]
        self.assertLess(order.index(("step_entered", "c")), order.index(("wait_started", None)))
        self.assertLess(order.index(("wait_started", None)), order.index(("wait_ended", None)))
        self.assertLess(order.index(("wait_ended", None)), order.index(("process_started", "c")))
        self.assertLess(order.index(("process_started", "a")), order.index(("session_starting", "draft")))
        self.assertLess(order.index(("session_starting", "draft")), order.index(("step_entered", "c")))

    def test_delivers_of_two_accounts_hold_at_most_the_declared_host_builds_and_a_sigkilled_one_frees_its_slot(self) -> None:
        shared = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(shared, ignore_errors=True))
        projects, processes = [], []
        for issue in (1512, 1513, 1514):  # each project has its own HOME and holder; the slot directory is shared
            project, _ = self.project_with_slots(2, shared / "slots")
            procedures = project.procedures([heavy(step("a", "standin-block", "done"))])
            projects.append((project, procedures, issue))
        self.assertEqual(len({project.world.home for project, _, _ in projects}), 3)

        def start(index: int) -> subprocess.Popen:
            project, procedures, issue = projects[index]
            processes.append(self.deliver_process(project, procedures, issue))
            return processes[-1]

        for index in (0, 1):
            start(index)
            wait_for(self, lambda index=index: started(projects[index][0]), f"delivery {index} never started its step", 60)
        start(2)
        third = projects[2][0]
        wait_for(self, lambda: any(e["event"] == "wait_started" for run in third.runs()
                                   for e in third.events(run)), "the third delivery never waited", 30)
        time.sleep(1.0)
        (run,) = third.runs()
        waiting = third.events(run)
        processes[0].send_signal(signal.SIGKILL)
        processes[0].wait()
        # SIGKILL ends the engine and leaves its step running: the step is a build still, so its slot stays held.
        pids = [started(project)[0]["pid"] for project, _, _ in projects[:2]]
        time.sleep(2.0)
        self.assertTrue(alive(pids[0]))
        self.assertEqual(started(third), [], "the third delivery started while the killed one's step still built")
        kill_quietly(pids[0])  # only now does the killed delivery's work end
        wait_for(self, lambda: started(third), "the third delivery did not start on the freed slot", 60)
        pids.append(started(third)[0]["pid"])
        wait_for(self, lambda: not alive(pids[0]), "the killed delivery's step is still alive", 30)
        self.assertEqual([alive(pid) for pid in pids], [False, True, True])  # never three builds at once
        for project, _, _ in projects:
            project.release.write_text("go", encoding="utf-8")
        for process in processes[1:]:
            stdout, stderr = process.communicate(timeout=60)
            self.assertEqual(process.returncode, 0, stderr)

        (started_wait,) = [e for e in waiting if e["event"] == "wait_started"]
        self.assertEqual({k: v for k, v in started_wait.items() if k != "at"},
                         {"event": "wait_started", "wait": "host-build", "until": None})
        self.assertEqual([e for e in waiting if e["event"] in ("process_started", "wait_ended")], [])
        events = third.events(run)
        (ended,) = [e for e in events if e["event"] == "wait_ended"]
        self.assertEqual(ended["wait"], "host-build")
        order = [(e["event"], e.get("step")) for e in events]
        self.assertLess(order.index(("step_entered", "a")), order.index(("wait_started", None)))
        self.assertLess(order.index(("wait_started", None)), order.index(("wait_ended", None)))
        self.assertLess(order.index(("wait_ended", None)), order.index(("process_started", "a")))
        for project, _, _ in projects[:2]:  # the first two found a slot free, so recorded no wait
            for run in project.runs():
                self.assertEqual([e for e in project.events(run) if e["event"] == "wait_started"], [])

    def test_a_stop_request_ends_a_delivery_that_waits_for_a_build_slot(self) -> None:
        project, slots = self.project_with_slots()
        procedures = project.procedures([heavy(step("a", "standin-block", "done"))])
        ready = project.tmp / "ready"
        self.hold_slot(project, slots, ready)
        wait_for(self, ready.exists, "the holder never took the build slot")
        process = self.deliver_process(project, procedures)
        wait_for(self, lambda: any(e["event"] == "wait_started" for run in project.runs()
                                   for e in project.events(run)), "the delivery never waited for a build slot")
        # The waiting run shows its place in line and its age (issue 2492).
        status_argv, status_options = project.command("status", "1512")
        shown = subprocess.run(status_argv, capture_output=True, timeout=30, **status_options)
        self.assertEqual(shown.returncode, 0, shown.stderr)
        wait = json.loads(shown.stdout)["wait"]
        self.assertEqual((wait["wait"], wait["place"]), ("host-build", 1))
        self.assertGreaterEqual(wait["seconds"], 0)
        stop_argv, stop_options = project.command("stop", "1512")
        asked = subprocess.run(stop_argv, capture_output=True, timeout=30, **stop_options)
        self.assertEqual(asked.returncode, 0, asked.stderr)
        stdout, stderr = process.communicate(timeout=30)

        self.assertEqual(process.returncode, 3, stderr)
        self.assertEqual(json.loads(stdout)["end"], "stopped-by-request")
        (run,) = project.runs()
        names = [(e["event"], e.get("wait") or e.get("stop")) for e in project.events(run)
                 if e["event"] in ("wait_started", "wait_ended", "stop_reached")]
        self.assertEqual(names, [("wait_started", "host-build"), ("wait_ended", "host-build"),
                                 ("stop_reached", "stopped-by-request")])

    def test_a_sigterm_while_waiting_for_or_holding_a_build_slot_ends_the_wait_and_frees_the_slot(self) -> None:
        with self.subTest("waiting"):
            project, slots = self.project_with_slots()
            procedures = project.procedures([heavy(step("a", "standin-block", "done"))])
            ready = project.tmp / "ready"
            self.hold_slot(project, slots, ready)
            wait_for(self, ready.exists, "the holder never took the build slot")
            process = self.deliver_process(project, procedures)
            wait_for(self, lambda: any(e["event"] == "wait_started" for run in project.runs()
                                       for e in project.events(run)), "the delivery never waited for a build slot")
            self.assertEqual(len(list(slots.glob("ticket-*.lock"))), 1)

            process.send_signal(signal.SIGTERM)
            process.communicate(timeout=30)

            # An exit (128 + SIGTERM), not the default kill (-SIGTERM): the wait's end is recorded and the line left (issue 2492).
            self.assertEqual(process.returncode, 128 + signal.SIGTERM)
            (run,) = project.runs()
            names = [(e["event"], e.get("wait")) for e in project.events(run) if e["event"] in ("wait_started", "wait_ended")]
            self.assertEqual(names, [("wait_started", "host-build"), ("wait_ended", "host-build")])
            self.assertEqual(list(slots.glob("ticket-*.lock")), [])
        with self.subTest("holding"):
            project, slots = self.project_with_slots()
            procedures = project.procedures([heavy(step("a", "standin-block", "done"))])
            process = self.deliver_process(project, procedures)
            wait_for(self, lambda: started(project), "the delivery never started its heavy step")
            (pid,) = [e["pid"] for e in started(project)]
            ready = project.tmp / "ready"
            holder = self.hold_slot(project, slots, ready)
            wait_for(self, lambda: len(list(slots.glob("ticket-*.lock"))) == 1, "the holder never joined the line")
            time.sleep(0.5)
            self.assertFalse(ready.exists(), "the holder took the slot while the step held it")

            process.send_signal(signal.SIGTERM)
            process.communicate(timeout=30)

            # The engine ends the step's group before it exits, so the step's descriptor and ticket are gone with it.
            self.assertEqual(process.returncode, 128 + signal.SIGTERM)
            wait_for(self, ready.exists, "the holder did not take the slot after the engine's end")
            self.assertFalse(alive(pid))
            with self.assertRaises(ProcessLookupError):
                os.killpg(pid, 0)
            self.assertEqual(list(slots.glob("ticket-*.lock")), [])
            self.assertIsNone(holder.poll())

    def test_engine_stop_ends_a_continued_delivery_that_waits_for_a_build_slot(self) -> None:
        project, slots = self.project_with_slots()
        procedures = project.procedures([heavy(step("a", "standin-block", "done"))])
        deliver_argv, deliver_options = project.command("deliver", "1512", "--procedures", str(procedures), "--plan", "blueprint",
                                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        stop_argv, stop_options = project.command("stop", "1512")

        def stopped(process: subprocess.Popen) -> None:
            asked = subprocess.run(stop_argv, capture_output=True, timeout=30, **stop_options)
            self.assertEqual(asked.returncode, 0, asked.stderr)
            self.assertTrue(json.loads(asked.stdout)["requested"], asked.stdout)
            stdout, stderr = process.communicate(timeout=30)
            self.assertEqual(process.returncode, 3, stderr)
            self.assertEqual(json.loads(stdout)["end"], "stopped-by-request")

        # The run reaches a stop while it holds the slot, which it frees by ending.
        first = subprocess.Popen(deliver_argv, **deliver_options)
        self.addCleanup(first.communicate)
        self.addCleanup(first.kill)
        wait_for(self, lambda: any(e["event"] == "process_started" for run in project.runs()
                                   for e in project.events(run)), "the run never started its step process")
        stopped(first)

        ready = project.tmp / "ready"
        self.hold_slot(project, slots, ready)
        wait_for(self, ready.exists, "the holder never took the build slot")
        (run,) = project.runs()
        second = subprocess.Popen(deliver_argv, **deliver_options)
        self.addCleanup(second.communicate)
        self.addCleanup(second.kill)
        wait_for(self, lambda: any(e["event"] == "wait_started" for e in project.events(run)),
                 "the continued delivery never waited for a build slot")
        stopped(second)

        names = [(e["event"], e.get("wait") or e.get("stop")) for e in project.events(run)
                 if e["event"] in ("wait_started", "wait_ended", "stop_reached")]
        self.assertEqual(names, [("stop_reached", "stopped-by-request"), ("wait_started", "host-build"),
                                 ("wait_ended", "host-build"), ("stop_reached", "stopped-by-request")])

    def test_a_stop_request_reaches_a_holder_that_waits_for_a_build_slot_in_the_second_of_the_stop(self) -> None:
        # The ledger and the lock name seconds: a continue that waits in the very second of the earlier stop still
        # shows the open `host-build` wait after it, which is what tells it from the holder that reached the stop.
        at = "2026-12-08T10:00:00Z"
        stop = {"at": at, "event": "stop_reached", "step": "a", "stop": "stopped-by-request", "need": "owner-decision"}
        wait = {"at": at, "event": "wait_started", "wait": "host-build", "until": None}
        for events, expected in (([stop], None), ([stop, wait], {"pid": os.getpid(), "started": at}),
                                 ([stop, wait, {"at": at, "event": "wait_ended", "wait": "host-build"}], None)):
            with self.subTest(events=[e["event"] for e in events]), tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "events.jsonl").touch()
                for event in events:
                    engine_ledger.append_event(Path(tmp), event)
                held = engine_ledger.take_run_lock(Path(tmp), at)
                try:
                    self.assertEqual(engine_shell.request_stop(Path(tmp)), expected)
                finally:
                    os.close(held)


class HoldTest(unittest.TestCase):
    def test_hold_takes_only_the_declared_slots_and_reports_one_wait(self) -> None:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        calls: list[str] = []
        entered = threading.Event()
        taken: list[int] = []

        def third() -> None:
            with engine_slots.hold(root, 2, on_wait=lambda: calls.append("wait"),
                                   on_waited=lambda: calls.append("waited")) as index:
                taken.append(index)
                entered.set()

        with engine_slots.hold(root, 2, on_wait=lambda: calls.append("wait"),
                               on_waited=lambda: calls.append("waited")) as first:
            with engine_slots.hold(root, 2, on_wait=lambda: calls.append("wait"),
                                   on_waited=lambda: calls.append("waited")) as second:
                self.assertEqual({first, second}, {0, 1})
                self.assertEqual(calls, [])
                thread = threading.Thread(target=third)
                thread.start()
                wait_for(self, lambda: calls == ["wait"], "the third hold never waited", 5)
                time.sleep(0.5)
                self.assertEqual(calls, ["wait"])
                self.assertFalse(entered.is_set())
            self.assertTrue(entered.wait(5))
        thread.join(5)
        self.assertEqual(calls, ["wait", "waited"])
        self.assertEqual(sorted(p.name for p in engine_slots.slot_dir(root).iterdir()),
                         ["slot-0.lock", "slot-1.lock"])
