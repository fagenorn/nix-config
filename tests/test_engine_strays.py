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
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_ledger, engine_process_events, engine_session, engine_strays
from tests.process_liveness import require_process_visibility
from tests.test_process_wait_allowance import PROCESS_WAIT_SECONDS
from tests.test_engine_deliver_on_dotnet import STANDIN, EngineProject, step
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
    launcher = ("import subprocess, sys\n"
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], cwd=sys.argv[1],\n"
                "                     start_new_session=True, stdin=subprocess.DEVNULL,\n"
                "                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
                "print(p.pid)\n")
    # the launcher exits at once: the sleeper is left to init, as a stray of an ended tree is (a child of the test
    # process would be under whatever terminal runs the suite, which is a person's side)
    launched = subprocess.run([sys.executable, "-c", launcher, str(cwd)], capture_output=True, text=True, check=True,
                              timeout=PROCESS_WAIT_SECONDS)
    pid = int(launched.stdout)
    test.addCleanup(reap, pid)
    return pid


def reap_run(running: subprocess.Popen) -> None:
    """End a run's process at teardown inside the allowance: a descendant that holds its pipe must not block it."""
    try:
        running.communicate(timeout=PROCESS_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        running.kill()
        running.wait(timeout=PROCESS_WAIT_SECONDS)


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
        self.addCleanup(reap_run, running)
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
        stopped = subprocess.run(argv, capture_output=True, timeout=PROCESS_WAIT_SECONDS, **options)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        self.assertEqual(running.wait(PROCESS_WAIT_SECONDS), 3)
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
    def setUp(self):
        require_process_visibility(self)

    def agent_step_leader_ended(self) -> None:
        project, running, hold = self.started_run(CLAUDE_STUB_ORPHANS="own-group,new-session")
        leader, in_group, in_session = (int(word) for word in hold.read_text(encoding="utf-8").split())
        for pid in (leader, in_group, in_session):
            self.addCleanup(reap, pid)
        self.assertNotEqual(os.getpgid(in_group), leader)  # neither child is in the leader's group
        self.assertNotEqual(os.getsid(in_session), os.getsid(leader))
        os.kill(leader, signal.SIGTERM)  # as the memory floor does: the leader only
        out, err = running.communicate(timeout=PROCESS_WAIT_SECONDS)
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
        self.addCleanup(reap_run, running)
        self.addCleanup(running.kill)
        until(self, lambda: pid_in(project.trap_hold) and len(project.trap_hold.read_text().split()) == 3)
        leader, in_session, in_group = (int(word) for word in project.trap_hold.read_text().split())
        for pid in (leader, in_session, in_group):
            self.addCleanup(reap, pid)
        os.kill(leader, signal.SIGTERM)  # the trap-mode leader ignores the first one
        time.sleep(1)
        os.kill(leader, signal.SIGTERM)
        out, err = running.communicate(timeout=PROCESS_WAIT_SECONDS)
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


AT = "2026-01-01T00:00:00Z"


class ActiveRunTest(unittest.TestCase):
    """A run that is live, or whose lock a neighbour holds, keeps its worktrees out of the sweep and of status."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "runs"
        self.root.mkdir()
        self.worktree = Path(self.tmp.name) / "worktree"
        self.worktree.mkdir()
        self.other = Path(self.tmp.name) / "other-worktree"
        self.other.mkdir()
        self.ended = mock.patch.object(engine_strays.engine_stop, "end_tree", side_effect=lambda pid: (pid,)).start()
        mock.patch.object(engine_strays, "_unchanged", return_value=True).start()  # no pid here is a live process
        self.addCleanup(mock.patch.stopall)

    def run_dir(self, name: str, *worktrees: Path, child: str | None = None, events: bool = True) -> Path:
        run = self.root / name
        run.mkdir()
        lines = [json.dumps({"event": "process_started", "at": AT, "step": "draft", "visit": visit, "pid": 1000 + visit,
                             "started": AT, "cwd": str(tree.resolve())})
                 for visit, tree in enumerate(worktrees, start=1)]
        if child:
            lines.append(json.dumps({"event": "call", "at": AT, "step": "fan", "visit": 1, "child": child,
                                     "index": 0, "items": 1}))
        (run / "events.jsonl").write_text("".join(line + "\n" for line in lines) if events else "", encoding="utf-8")
        return run

    def hold(self, run: Path) -> None:
        descriptor = engine_ledger.take_run_lock(run, AT)
        self.addCleanup(os.close, descriptor)

    def reading(self, read: dict[int, str], parents: dict[int, int] | None = None):
        links = {pid: (1, pid) for pid in read} if parents is None else {pid: (ppid, pid) for pid, ppid in parents.items()}
        return mock.patch.object(engine_strays, "_reading", return_value=(read, links), create=True)

    def stopped(self, run: Path) -> list[dict]:
        return [e for e in engine_ledger.replay(run / "events.jsonl") if e["event"] == "process_stopped"]

    def test_a_stopped_runs_worktree_shared_with_a_run_whose_lock_is_held_is_neither_reported_nor_ended(self):
        a = self.run_dir("2224-20260101T000000Z-aaaa", self.worktree)
        b = self.run_dir("2230-20260101T000001Z-bbbb", self.worktree)
        self.hold(b)
        with self.reading({910001: str(self.worktree.resolve())}):
            self.assertEqual(engine_strays.sweep(self.root), ())
            self.assertEqual(engine_strays.strays(a), [])
        self.ended.assert_not_called()
        self.assertEqual(self.stopped(a), [])

    def test_a_finished_child_runs_worktree_is_kept_while_its_parent_holds_its_lock(self):
        child = "2224-20260101T000002Z-cccc"
        parent = self.run_dir("2224-20260101T000000Z-pppp", child=child)
        c = self.run_dir(child, self.worktree)
        x = self.run_dir("2230-20260101T000003Z-xxxx", self.worktree)
        self.hold(parent)
        with self.reading({910001: str(self.worktree.resolve())}):
            self.assertEqual(engine_strays.sweep(self.root), ())
            self.assertEqual(engine_strays.strays(c), [])
            self.assertEqual(engine_strays.strays(x), [])
        self.ended.assert_not_called()
        self.assertEqual(self.stopped(c), [])
        self.assertEqual(self.stopped(x), [])

    def test_a_newer_run_of_the_same_issue_that_holds_its_lock_keeps_every_older_runs_worktree(self):
        old = self.run_dir("2224-20260101T000000Z-oooo", self.worktree)
        newer = self.run_dir("2224-20260102T000000Z-nnnn", events=False)
        self.hold(newer)
        with self.reading({910001: str(self.worktree.resolve())}):
            self.assertEqual(engine_strays.sweep(self.root), ())
            self.assertEqual(engine_strays.strays(old), [])
        self.ended.assert_not_called()
        self.assertEqual(self.stopped(old), [])

    def test_a_run_whose_lock_is_taken_while_the_table_is_read_keeps_its_worktree(self):
        for label, other_name, empty in (("other issue", "2230-20260101T000001Z-bbbb", False),
                                         ("same issue", "2224-20260102T000000Z-nnnn", True)):
            with self.subTest(label), tempfile.TemporaryDirectory() as name:
                self.root = Path(name)
                self.ended.reset_mock()
                a =self.run_dir("2224-20260101T000000Z-aaaa", self.worktree)
                other = self.run_dir(other_name, *(() if empty else (self.worktree,)), events=not empty)

                def taking(other=other):
                    self.hold(other)
                    return {910001: str(self.worktree.resolve())}, {910001: (1, 910001)}

                with mock.patch.object(engine_strays, "_reading", side_effect=taking, create=True):
                    self.assertEqual(engine_strays.sweep(self.root), ())
                self.ended.assert_not_called()
                for run in (a, other):
                    self.assertEqual(self.stopped(run), [])

    def test_a_run_published_locked_while_the_table_is_read_keeps_the_worktree_though_it_was_not_listed_before(self):
        for label, other_name, empty in (("other issue", "2230-20260101T000001Z-bbbb", False),
                                         ("same issue", "2224-20260102T000000Z-nnnn", True)):
            with self.subTest(label), tempfile.TemporaryDirectory() as name:
                self.root = Path(name)
                self.ended.reset_mock()
                a = self.run_dir("2224-20260101T000000Z-aaaa", self.worktree)

                def publishing():
                    other = self.run_dir(other_name, *(() if empty else (self.worktree,)), events=not empty)
                    self.hold(other)
                    return {910001: str(self.worktree.resolve())}, {910001: (1, 910001)}

                with mock.patch.object(engine_strays, "_reading", side_effect=publishing, create=True):
                    self.assertEqual(engine_strays.sweep(self.root), ())
                self.ended.assert_not_called()
                self.assertEqual(self.stopped(a), [])

    def test_a_stray_whose_child_works_in_a_live_runs_worktree_is_left_whole(self):
        a = self.run_dir("2224-20260101T000000Z-aaaa", self.worktree)
        b = self.run_dir("2230-20260101T000001Z-bbbb", self.other)
        self.hold(b)
        read = {910001: str(self.worktree.resolve()), 910002: str(self.other.resolve())}
        with self.reading(read, {910001: 1, 910002: 910001}):
            self.assertEqual(engine_strays.sweep(self.root), ())
            self.assertEqual(engine_strays.strays(a), [])
        self.ended.assert_not_called()

    def test_with_every_lock_free_the_shared_worktrees_stray_is_ended_once_and_every_lock_is_released(self):
        a = self.run_dir("2224-20260101T000000Z-aaaa", self.worktree)
        b = self.run_dir("2230-20260101T000001Z-bbbb", self.worktree)
        with self.reading({910001: str(self.worktree.resolve())}):
            self.assertEqual(engine_strays.sweep(self.root), (910001,))
        self.ended.assert_called_once_with(910001)
        stopped = self.stopped(a)
        self.assertEqual(len(stopped), 1)
        self.assertEqual((stopped[0]["cause"], stopped[0]["ended"]), ("stray", [910001]))
        self.assertEqual(self.stopped(b), [])
        for run in (b, a):
            os.close(engine_ledger.take_run_lock(run, AT))


    def describe(self, run: Path, project: str) -> None:
        """Give `run` the `run.json` of a run of `project`."""
        document = {"host": "h", "inputs": {}, "issue": int(run.name.split("-")[0]), "platform_revision": "r",
                    "procedure": "p", "project": project, "run": run.name, "sequence": 1, "started": AT}
        (run / "run.json").write_text(json.dumps(document), encoding="utf-8")

    def test_a_session_that_ends_by_itself_ends_nothing_in_a_worktree_another_live_run_recorded(self):
        asking = self.run_dir("2224-20260101T000000Z-aaaa", self.worktree)
        sharing = self.run_dir("2230-20260101T000001Z-bbbb", self.worktree)
        self.hold(asking)  # the asking engine holds its own lock
        other = engine_ledger.take_run_lock(sharing, AT)
        launched = engine_session.Launched(-15, b"", b"", 1.0)
        now = lambda: AT  # noqa: E731
        with self.reading({910001: str(self.worktree.resolve())}), \
                mock.patch.object(engine_process_events.engine_session, "ending", return_value=False):
            engine_process_events.session_ended(asking, "draft", 1, launched, str(self.worktree.resolve()), True, now)
            self.ended.assert_not_called()
            self.assertEqual(self.stopped(asking), [])
            os.close(other)  # the other engine has finished: nothing shares the worktree
            engine_process_events.session_ended(asking, "draft", 1, launched, str(self.worktree.resolve()), True, now)
        self.ended.assert_called_once_with(910001)
        self.assertEqual([(e["cause"], e["ended"]) for e in self.stopped(asking)], [("exit", [910001])])

    def test_a_step_of_a_parent_or_its_called_child_sharing_a_worktree_ends_what_its_leader_left_there(self):
        child = "2224-20260101T000002Z-cccc"
        parent = self.run_dir("2224-20260101T000000Z-pppp", self.worktree, child=child)
        called = self.run_dir(child, self.worktree)
        self.hold(parent)
        self.hold(called)  # one engine holds both, and both recorded the one worktree
        with self.reading({910001: str(self.worktree.resolve())}):
            self.assertEqual(engine_strays.end_in_worktree(self.worktree.resolve(), called), (910001,))
            self.assertEqual(engine_strays.end_in_worktree(self.worktree.resolve(), parent), (910001,))
        self.assertEqual(self.ended.call_count, 2)

    def test_a_called_childs_step_still_spares_a_run_of_another_engine_that_shares_its_worktree(self):
        child = "2224-20260101T000002Z-cccc"
        parent = self.run_dir("2224-20260101T000000Z-pppp", child=child)
        called = self.run_dir(child, self.worktree)
        other = self.run_dir("2230-20260101T000003Z-xxxx", self.worktree)
        for run in (parent, called, other):
            self.hold(run)
        with self.reading({910001: str(self.worktree.resolve())}):
            self.assertEqual(engine_strays.end_in_worktree(self.worktree.resolve(), called), ())
        self.ended.assert_not_called()

    def test_a_stray_whose_process_group_holds_a_process_in_a_live_runs_worktree_is_left_whole(self):
        a = self.run_dir("2224-20260101T000000Z-aaaa", self.worktree)
        b = self.run_dir("2230-20260101T000001Z-bbbb", self.other)
        self.hold(b)
        read = {910001: str(self.worktree.resolve()), 910002: str(self.other.resolve())}
        links = {910001: (1, 910001), 910002: (1, 910001)}  # 910002 is no descendant of 910001, but is in its group
        with mock.patch.object(engine_strays, "_reading", return_value=(read, links)):
            self.assertEqual(engine_strays.sweep(self.root), ())
            self.assertEqual(engine_strays.strays(a), [])
        self.ended.assert_not_called()

    def test_a_live_run_of_one_projects_issue_leaves_the_same_numbered_issue_of_another_project_to_the_sweep(self):
        a = self.run_dir("2224-20260101T000000Z-aaaa", self.worktree)
        b = self.run_dir("2224-20260101T000001Z-bbbb", self.other)
        self.describe(a, "owner/stopped")
        self.describe(b, "owner/live")
        self.hold(b)
        with self.reading({910001: str(self.worktree.resolve())}):
            self.assertEqual(engine_strays.strays(a), [{"pid": 910001, "cwd": str(self.worktree.resolve())}])
            self.assertEqual(engine_strays.sweep(self.root), (910001,))
        self.ended.assert_called_once_with(910001)
        self.assertEqual([e["ended"] for e in self.stopped(a)], [[910001]])

    def test_a_live_run_of_the_same_project_and_issue_keeps_a_stopped_run_whole(self):
        a = self.run_dir("2224-20260101T000000Z-aaaa", self.worktree)
        b = self.run_dir("2224-20260101T000001Z-bbbb", self.other)
        self.describe(a, "owner/same")
        self.describe(b, "owner/same")
        self.hold(b)
        with self.reading({910001: str(self.worktree.resolve())}):
            self.assertEqual(engine_strays.strays(a), [])
            self.assertEqual(engine_strays.sweep(self.root), ())
        self.ended.assert_not_called()


class PersonSideTest(unittest.TestCase):
    def test_a_command_of_a_terminal_session_is_no_candidate_but_an_orphan_of_an_ended_tree_is(self):
        """The Bash tool of a terminal Claude session runs each command with no tty under a process that has one."""
        table = {ENGINE_PID: engine_strays.Process(1, False, True), 1: engine_strays.Process(0, False, True),
                 910010: engine_strays.Process(1, True, True),  # the terminal session
                 910011: engine_strays.Process(910010, False, True),  # its tool command's shell, with no tty
                 910012: engine_strays.Process(910011, False, True),  # what that command runs
                 910013: engine_strays.Process(1, False, True)}  # left to init
        asked: list = []

        def listing(pids):
            asked.append(sorted(pids))
            return {pid: "/worktree" for pid in pids}

        with mock.patch.object(engine_strays, "_table", return_value=table), \
                mock.patch.object(engine_strays, "cwds", side_effect=listing):
            self.assertEqual(engine_strays.reading(), {910013: "/worktree"})
        self.assertEqual(asked, [[910013]])


class ReusedPidTest(unittest.TestCase):
    """A candidate is signalled only while its cwd is still the one read, so a pid reused meanwhile is spared."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "runs"
        self.root.mkdir()
        self.worktree = self.base / "wt"
        self.worktree.mkdir()
        self.cwd = {910001: str(self.worktree), 910002: str(self.worktree)}
        self.read = dict(self.cwd)

        def end(pid):
            self.cwd[910002] = "/somewhere/else"  # the second candidate exited and its pid went to another process
            return (pid,)

        self.ended = mock.patch.object(engine_strays.engine_stop, "end_tree", side_effect=end).start()
        mock.patch.object(engine_strays, "cwds", side_effect=lambda pids: {p: self.cwd[p] for p in pids if p in self.cwd}).start()
        mock.patch.object(engine_strays, "_reading", return_value=(self.read, {pid: (1, pid) for pid in self.read})).start()
        self.addCleanup(mock.patch.stopall)

    def test_a_sweep_signals_no_candidate_whose_cwd_changed_while_an_earlier_tree_ended(self):
        run = self.root / "2224-20260101T000000Z-aaaa"
        run.mkdir()
        line = json.dumps({"event": "process_started", "at": AT, "step": "draft", "visit": 1, "pid": 1001,
                           "started": AT, "cwd": str(self.worktree)})
        (run / "events.jsonl").write_text(line + "\n", encoding="utf-8")
        self.assertEqual(engine_strays.sweep(self.root), (910001,))
        self.ended.assert_called_once_with(910001)
        stopped = [e for e in engine_ledger.replay(run / "events.jsonl") if e["event"] == "process_stopped"]
        self.assertEqual([e["ended"] for e in stopped], [[910001]])

    def test_ending_a_worktrees_processes_signals_no_candidate_whose_cwd_changed_meanwhile(self):
        self.assertEqual(engine_strays.end_in_worktree(self.worktree), (910001,))
        self.ended.assert_called_once_with(910001)


class IdentityTest(unittest.TestCase):
    """A recorded worktree matches as recorded, and only while it is still its own real directory."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()  # real on macOS, where /var is a link
        self.root = self.base / "runs"
        self.root.mkdir()
        self.trees = self.base / "trees"
        self.trees.mkdir()
        self.ended = mock.patch.object(engine_strays.engine_stop, "end_tree", side_effect=lambda pid: (pid,)).start()
        mock.patch.object(engine_strays, "_unchanged", return_value=True).start()  # no pid here is a live process
        self.addCleanup(mock.patch.stopall)

    def recorded(self, name: str, worktree: Path) -> Path:
        run = self.root / name
        run.mkdir()
        line = json.dumps({"event": "process_started", "at": AT, "step": "draft", "visit": 1, "pid": 1001,
                           "started": AT, "cwd": str(worktree)})
        (run / "events.jsonl").write_text(line + "\n", encoding="utf-8")
        return run

    def reading(self, read: dict[int, str]):
        return mock.patch.object(engine_strays, "_reading", return_value=(read, {pid: (1, pid) for pid in read}))

    def stopped(self, run: Path) -> list[dict]:
        return [e for e in engine_ledger.replay(run / "events.jsonl") if e["event"] == "process_stopped"]

    def test_a_recorded_worktree_replaced_by_a_symlink_is_neither_reported_nor_swept(self):
        worktree = self.trees / "wt"
        other = self.trees / "other"
        worktree.mkdir()
        other.mkdir()
        a = self.recorded("2224-20260101T000000Z-aaaa", worktree)
        os.rmdir(worktree)
        os.symlink(other, worktree)
        with self.reading({910001: str(worktree), 910002: str(other)}):
            self.assertEqual(engine_strays.sweep(self.root), ())
            self.assertEqual(engine_strays.strays(a), [])
        self.ended.assert_not_called()
        self.assertEqual(self.stopped(a), [])

    def test_a_recorded_worktree_under_a_parent_replaced_by_a_symlink_matches_nothing(self):
        parent = self.trees / "parent"
        (parent / "wt").mkdir(parents=True)
        worktree = parent / "wt"
        a = self.recorded("2224-20260101T000000Z-aaaa", worktree)
        moved = self.trees / "moved"
        os.rename(parent, moved)
        os.symlink(moved, parent)
        self.assertTrue(worktree.is_dir())  # still there through the link
        read = {910001: str(worktree), 910002: str(moved / "wt")}
        with self.reading(read):
            self.assertEqual(engine_strays.in_worktrees([str(worktree)], read), {str(worktree): []})
            self.assertEqual(engine_strays.sweep(self.root), ())
        self.ended.assert_not_called()
        self.assertEqual(self.stopped(a), [])

    def test_an_intact_worktree_matches_its_own_and_deeper_cwds_only_under_the_key_it_was_given(self):
        worktree = self.trees / "wt"
        (worktree / "sub").mkdir(parents=True)
        path = str(worktree)
        read = {910001: path, 910002: path + "/sub", 910003: path + "-sibling"}
        expected = [{"pid": 910001, "cwd": path}, {"pid": 910002, "cwd": path + "/sub"}]
        self.assertEqual(engine_strays.in_worktrees([path], read)[path], expected)
        self.assertEqual(engine_strays.in_worktrees([Path(path)], read), {Path(path): expected})


class AttributionTest(unittest.TestCase):
    """Each stray is recorded on the step and visit of the last launch whose worktree holds it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "runs"
        self.root.mkdir()
        self.ended = mock.patch.object(engine_strays.engine_stop, "end_tree", side_effect=lambda pid: (pid,)).start()
        mock.patch.object(engine_strays, "_unchanged", return_value=True).start()  # no pid here is a live process
        self.addCleanup(mock.patch.stopall)

    def tree(self, name: str) -> Path:
        path = self.base / name
        (path / "sub").mkdir(parents=True)
        return path

    def run_of(self, name: str, *launches: tuple[str, int, Path]) -> Path:
        run = self.root / name
        run.mkdir()
        lines = [json.dumps({"event": "process_started", "at": AT, "step": step, "visit": visit, "pid": 1000 + number,
                             "started": AT, "cwd": str(tree)})
                 for number, (step, visit, tree) in enumerate(launches, start=1)]
        (run / "events.jsonl").write_text("".join(line + "\n" for line in lines), encoding="utf-8")
        return run

    def sweep(self, run: Path, read: dict[int, str]) -> tuple[tuple[int, ...], list[tuple]]:
        with mock.patch.object(engine_strays, "_reading", return_value=(read, {pid: (1, pid) for pid in read})):
            result = engine_strays.sweep(self.root, now=lambda: "2026-01-02T00:00:00Z")
        events = [(e["step"], e["visit"], e["cause"], e["ended"])
                  for e in engine_ledger.replay(run / "events.jsonl") if e["event"] == "process_stopped"]
        return result, events

    def test_strays_in_two_visits_worktrees_are_recorded_on_their_own_step_and_visit(self):
        w1, w2 = self.tree("w1"), self.tree("w2")
        run = self.run_of("2224-20260101T000000Z-aaaa", ("draft", 1, w1), ("fix", 2, w2))
        result, events = self.sweep(run, {910001: str(w1), 910002: str(w2 / "sub")})
        self.assertEqual(result, (910001, 910002))
        self.assertEqual(events, [("draft", 1, "stray", [910001]), ("fix", 2, "stray", [910002])])

    def test_a_tree_ended_from_one_stray_is_recorded_on_that_strays_launch(self):
        w1, w2 = self.tree("w1"), self.tree("w2")
        run = self.run_of("2224-20260101T000000Z-aaaa", ("draft", 1, w1), ("fix", 2, w2))
        self.ended.side_effect = lambda pid: (pid, 910005) if pid == 910001 else (pid,)
        result, events = self.sweep(run, {910001: str(w1), 910002: str(w2 / "sub")})
        self.assertEqual(result, (910001, 910002, 910005))
        self.assertEqual(events, [("draft", 1, "stray", [910001, 910005]), ("fix", 2, "stray", [910002])])

    def test_a_reused_worktree_is_recorded_on_its_last_visit_once_however_often_that_visit_launched(self):
        w, v = self.tree("w"), self.tree("v")
        run = self.run_of("2224-20260101T000000Z-aaaa", ("draft", 1, w), ("fix", 1, v), ("fix", 2, w), ("fix", 2, w))
        result, events = self.sweep(run, {910001: str(w), 910002: str(v), 910003: str(w / "sub")})
        self.assertEqual(result, (910001, 910002, 910003))
        self.assertEqual(events, [("fix", 1, "stray", [910002]), ("fix", 2, "stray", [910001, 910003])])


if __name__ == "__main__":
    unittest.main()
