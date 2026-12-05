"""Contract tests for the processes left in a stopped run's worktree (#2224).

An agent step that names a worktree records it as the `cwd` of its `process_started`; `engine status` of a run whose lock
has no live holder lists, as `strays`, each live process of the engine's uid with no controlling tty whose cwd is at or under
a worktree the run recorded. Every case runs the engine as a child process on a fixture project with a stand-in launcher.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_ledger, engine_strays
from tests.test_engine_deliver import STANDIN, EngineProject, step
from tests.test_engine_session import (
    RESULT_NORMAL, agent_step, copy_roles, install_stub, write_procedures,
)
from tests.test_engine_stop import TrappingCommandProject, gone, pid_in, reap, reap_recorded, until

TIER = "integration"  # the cases start engine and stand-in processes

BRANCH = "issue-branch"


class WorktreeProject(EngineProject):
    """A project whose command `standin-worktree` names a worktree of the project, as the step before an implementer does."""

    def add_standins(self, contract: dict) -> None:
        super().add_standins(contract)
        self.worktree = self.tmp / "issue-worktree"
        document = json.dumps({"path": str(self.worktree), "branch": BRANCH})
        contract["bindings"]["commands"]["standin-worktree"] = {
            "argv": [sys.executable, str(STANDIN), "emit", "0", document], "cwd": ".", "env": []}


def sleeper(test: unittest.TestCase, cwd: Path) -> int:
    """A detached python process sleeping in `cwd`, with no controlling tty."""
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], cwd=cwd,
                               start_new_session=True, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    threading.Thread(target=process.wait, daemon=True).start()  # reaped when it ends, so it is gone, not a zombie
    test.addCleanup(reap, process.pid)
    return process.pid


class WorktreeRunTest(unittest.TestCase):
    def started_run(self, **env: str) -> tuple[WorktreeProject, subprocess.Popen, Path]:
        """A run of an implementer step in a worktree, its stub session started and holding (`env` goes to the stub)."""
        project = WorktreeProject(self)
        project.env.pop("CLAUDE_ACCOUNT", None)
        project.env.update(env)
        copy_roles(project, "implementer")
        hold = project.tmp / "hold.pids"
        install_stub(project, RESULT_NORMAL, hold=hold)
        project.git("worktree", "add", str(project.worktree), "-b", BRANCH)
        procedures = write_procedures(
            project,
            [step("prep", "standin-worktree", "draft"),
             agent_step("draft", "implementer", {"drafted": "done", "stuck": "needs-owner"},
                        **{"in": ["prep.path", "prep.branch"],
                           "worktree": {"path": "prep.path", "branch": "prep.branch"}})],
            files={"draft.md": "Draft in {{prep.path}} on {{prep.branch}}.\n",
                   "draft.reply.json": json.dumps({
                       "type": "object", "additionalProperties": False, "required": ["status"],
                       "properties": {"status": {"enum": ["drafted", "stuck"]}}})})
        argv, options = project.command("deliver", "2224", "--procedures", str(procedures), "--plan", "blueprint",
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        running = subprocess.Popen(argv, **options)
        self.addCleanup(running.communicate)
        self.addCleanup(reap_recorded, project)
        self.addCleanup(running.kill)
        until(self, lambda: any(e["event"] == "process_started" and e["step"] == "draft"
                                for run in project.runs() for e in project.events(run)) and pid_in(hold))
        return project, running, hold


class StrayStatusTest(WorktreeRunTest):
    def stopped_run(self) -> tuple[WorktreeProject, Path]:
        """A run of an implementer step in a worktree, stopped by request while its session hangs."""
        project, running, _ = self.started_run()
        argv, options = project.command("stop", "2224")
        stopped = subprocess.run(argv, capture_output=True, timeout=60, **options)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        self.assertEqual(running.wait(60), 3)
        (run,) = project.runs()
        return project, run

    def strays(self, project: EngineProject) -> list[dict]:
        done = project.status(2224)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout)["strays"]

    def test_status_reports_a_live_process_whose_cwd_is_a_stopped_runs_worktree(self):
        project, run = self.stopped_run()
        worktree = os.path.realpath(project.worktree)
        (started,) = [e for e in project.events(run) if e["event"] == "process_started" and e["step"] == "draft"]
        self.assertEqual(started["cwd"], worktree)
        self.assertEqual(self.strays(project), [])
        with tempfile.TemporaryDirectory() as elsewhere:
            unrelated = sleeper(self, Path(elsewhere))
            stray = sleeper(self, project.worktree)
            until(self, lambda: self.strays(project) != [])
            self.assertEqual(self.strays(project), [{"cwd": worktree, "pid": stray}])
            self.assertNotIn(unrelated, [one["pid"] for one in self.strays(project)])
            held = engine_ledger.take_run_lock(run, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
            try:
                self.assertEqual(self.strays(project), [])
            finally:
                os.close(held)
            self.assertEqual(self.strays(project), [{"cwd": worktree, "pid": stray}])
        os.kill(stray, signal.SIGKILL)

    def test_an_engine_start_ends_a_stopped_runs_stray_and_reports_it(self):
        project, run = self.stopped_run()
        worktree = os.path.realpath(project.worktree)
        stray = sleeper(self, project.worktree)
        until(self, lambda: self.strays(project) != [])
        self.assertEqual(self.strays(project), [{"cwd": worktree, "pid": stray}])
        begun = len(project.events(run))
        started = project.deliver(project.procedures([step("a", "standin-json", "done")]), issue=2225)
        self.assertEqual(started.returncode, 0, started.stdout + started.stderr)
        gone(self, stray)
        (stopped,) = [e for e in project.events(run)[begun:] if e["event"] == "process_stopped"]
        self.assertEqual((stopped["cause"], stopped["step"], stopped["visit"]), ("stray", "draft", 1))
        self.assertIn(stray, stopped["ended"])
        self.assertEqual(self.strays(project), [])
        again = project.deliver(project.procedures([step("a", "standin-json", "done")]), issue=2226)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertEqual(len([e for e in project.events(run) if e["event"] == "process_stopped"]), 2)


class SessionEndedFromOutsideTest(WorktreeRunTest):
    def agent_step_leader_ended(self) -> None:
        project, running, hold = self.started_run(CLAUDE_STUB_ORPHANS="own-group,new-session")
        leader, in_group, in_session = (int(word) for word in hold.read_text(encoding="utf-8").split())
        for pid in (leader, in_group, in_session):
            self.addCleanup(reap, pid)
        self.assertNotEqual(os.getpgid(in_group), leader)  # neither child is in the leader's group
        self.assertNotEqual(os.getsid(in_session), os.getsid(leader))
        os.kill(leader, signal.SIGTERM)  # as the memory floor does: the leader only
        out, err = running.communicate(timeout=60)
        self.assertIn("exit -15", err, out + err)
        for pid in (leader, in_group, in_session):
            gone(self, pid)
        (run,) = project.runs()
        (stopped,) = [e for e in project.events(run) if e["event"] == "process_stopped"]
        self.assertEqual((stopped["step"], stopped["visit"], stopped["cause"]), ("draft", 1, "exit"))
        self.assertLessEqual({in_group, in_session}, set(stopped["ended"]))

    def command_step_leader_ended(self) -> None:
        project = TrappingCommandProject(self)
        project.env.update(CLAUDE_STUB_TRAP="1", CLAUDE_STUB_ORPHANS="group")
        procedures = project.procedures([step("a", "standin-trap", "done", on={
            "ok": "done", "failed": "done", "out-of-bounds": "done"})])
        argv, options = project.command("deliver", "2224", "--procedures", str(procedures), "--plan", "blueprint",
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        running = subprocess.Popen(argv, **options)
        self.addCleanup(running.communicate)
        self.addCleanup(running.kill)
        until(self, lambda: pid_in(project.trap_hold) and len(project.trap_hold.read_text().split()) == 3)
        leader, in_session, in_group = (int(word) for word in project.trap_hold.read_text().split())
        for pid in (leader, in_session, in_group):
            self.addCleanup(reap, pid)
        os.kill(leader, signal.SIGTERM)  # the trap-mode leader ignores the first one
        time.sleep(1)
        os.kill(leader, signal.SIGTERM)
        out, err = running.communicate(timeout=60)
        self.assertEqual(running.returncode, 0, out + err)
        for pid in (leader, in_group):
            gone(self, pid)
        (run,) = project.runs()
        (stopped,) = [e for e in project.events(run) if e["event"] == "process_stopped"]
        self.assertEqual((stopped["step"], stopped["visit"], stopped["cause"]), ("a", 1, "exit"))
        self.assertIn(in_group, stopped["ended"])
        # a child in a session of its own has no link left to a dead command's tree: only a worktree finds it (an agent step's)

    def test_a_session_ended_from_outside_leaves_no_group_member_or_worktree_process_alive(self):
        with self.subTest(step="agent"):
            self.agent_step_leader_ended()
        with self.subTest(step="command"):
            self.command_step_leader_ended()


RUNS = 5
ENGINE_PID = os.getpid()
CANDIDATES = (910001, 910002)  # own uid, no controlling tty, not on the engine side
KEPT_OUT = {910003: engine_strays.Process(1, True, True),  # a controlling tty
            910004: engine_strays.Process(1, False, False),  # another uid
            910005: engine_strays.Process(ENGINE_PID, False, True)}  # the engine's own child


class OneReadingTest(unittest.TestCase):
    def test_a_sweep_of_many_runs_reads_the_process_table_and_the_cwds_once(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            for number in range(RUNS):
                run = root / f"{2200 + number}-20260101T000000Z-abc{number}"
                run.mkdir()
                lines = []
                for visit, side in enumerate(("a", "b"), start=1):
                    worktree = root / f"worktree-{number}-{side}"
                    worktree.mkdir()
                    lines.append(json.dumps({"event": "process_started", "at": "2026-01-01T00:00:00Z", "step": "draft",
                                             "visit": visit, "pid": 1000 + visit, "started": "2026-01-01T00:00:00Z",
                                             "cwd": str(worktree.resolve())}))
                (run / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
            table = {ENGINE_PID: engine_strays.Process(1, False, True), 1: engine_strays.Process(0, False, True),
                     **{pid: engine_strays.Process(1, False, True) for pid in CANDIDATES}, **KEPT_OUT}
            asked: list = []

            def listing(pids=None):
                asked.append(pids)
                return {pid: "/nowhere" for pid in (pids or ())}  # none is in a worktree: nothing is ended

            with mock.patch.object(engine_strays, "_table", return_value=table) as reads, \
                    mock.patch.object(engine_strays, "cwds", side_effect=listing):
                self.assertEqual(engine_strays.sweep(root), ())
        self.assertEqual(reads.call_count, 1)
        self.assertEqual([sorted(pids) for pids in asked], [list(CANDIDATES)])


if __name__ == "__main__":
    unittest.main()
