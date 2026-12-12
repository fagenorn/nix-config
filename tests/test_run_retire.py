"""Contract tests for `run-retire` (`agent_tools.delivery.run_retire`, issue 2607).

Each case seeds a root run through `engine_ledger` in a hermetic project from `GuardPolicyWorld` (a git
repository with a bare origin) and runs the command in process, inside that project, with a stand-in
`forge-claim` (the platform's `dotnet` row, `AGENT_TOOLS_DOTNET`) that records its calls. No `engine deliver` runs.
"""

from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine, engine_housekeeping, engine_ledger, issue_branch, run_retire
from tests.guard_policy_world import REPO_ROOT, install_platform_manifest_in_environ
from tests.test_engine_deliver_on_dotnet import EngineProject

TIER = "integration"  # the branch state is read through git in a project with an origin

setUpModule = install_platform_manifest_in_environ

PROJECT = "example/engine"
TRACKER = "github:example/engine"
STARTED = datetime(2026, 11, 1, 12, tzinfo=timezone.utc)
STAND_IN = '#!/bin/sh\necho "$@" >> "%s"\necho \'{"verdict":"released"}\'\n'
BRANCH = "issue-2607-a-stopped-run"
# A stand-in `gh` that answers the open pull request listing from a file the test writes.
GH = "#!/bin/sh\ncat '%s'\n"


class RetireCase(unittest.TestCase):
    """A project with a stand-in `forge-claim` and the means to seed a run stopped at a stop."""

    def setUp(self):
        self.project = EngineProject(self)
        self.claims = self.project.tmp / "claims.log"
        tool = self.project.tmp / "agent-tools"
        tool.write_text(STAND_IN % self.claims, encoding="utf-8")
        tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
        self.project.env["AGENT_TOOLS_DOTNET"] = str(tool)

    def stand_in(self, text: str) -> None:
        """Replace the stand-in `forge-claim` by the script `text`."""
        tool = Path(self.project.env["AGENT_TOOLS_DOTNET"])
        tool.write_text(text, encoding="utf-8")

    def seed(self, issue: int, stop: str | None = "needs-owner", need: str = "owner-decision",
             branch: str | None = BRANCH) -> Path:
        """A root run of `issue` that stopped at `stop` (none for `None`), its claim held by `host/<issue>-holder` and
        its `preflight` result naming `branch` (none for `None`)."""
        procedures = Path(tempfile.mkdtemp(dir=self.project.tmp))
        (procedures / "deliver.json").write_text("{}", encoding="utf-8")
        with self.project.inside():
            run = engine_ledger.create_run(
                project=PROJECT, issue=issue, procedure="deliver", procedures_dir=procedures,
                platform_revision="source", host="test", now=STARTED, tracker=TRACKER,
                inputs={"issue": issue, "repo": PROJECT, "holder": f"host/{issue}-holder",
                        "repo_root": str(self.project.root)})
            engine_ledger.append_event(run, {"at": engine_ledger.now(), "event": "step_entered", "stage": "setup",
                                             "step": "scope", "visit": 1})
            if branch is not None:
                engine_ledger.store_result(
                    run, step="preflight", visit=1, result={"verdict": "clear", "branch": branch}, at=engine_ledger.now(),
                    wall_seconds=0, turns=0, tokens={"input": 0, "cache_write": 0, "cache_read": 0, "output": 0},
                    spend_usd=0, outcome="clear")
            if stop is not None:
                engine_ledger.append_event(run, {"at": engine_ledger.now(), "event": "stop_reached", "step": "scope",
                                                 "stop": stop, "need": need})
        return run

    def call(self, main, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with self.project.inside(), contextlib.redirect_stdout(out):
            code = main(list(argv))
        return code, out.getvalue()

    def status(self, issue: int) -> dict:
        code, out = self.call(engine.main, "status", str(issue))
        self.assertEqual(code, 0, out)
        return json.loads(out)


class BranchWorldCase(RetireCase):
    """A world with the issue's branch checked out in a worktree, a stand-in forge listing the open pull requests."""

    def setUp(self):
        super().setUp()
        self.pulls = self.project.tmp / "pulls.json"
        self.pulls.write_text("[[]]", encoding="utf-8")
        gh = self.project.bin / "gh"
        gh.write_text(GH % self.pulls, encoding="utf-8")
        gh.chmod(0o755)
        self.worktree = self.project.tmp / "worktree"
        self.project.world.git(self.project.root, "worktree", "add", "-q", "-b", BRANCH, str(self.worktree), "main")

    def open_pull_request(self, number: int) -> None:
        repo = {"full_name": PROJECT}
        pull = {"number": number, "updated_at": "2026-11-01T00:00:00Z",
                "head": {"ref": BRANCH, "repo": repo}, "base": {"repo": repo}}
        self.pulls.write_text(json.dumps([[pull]]), encoding="utf-8")

    def commit_on_branch(self) -> None:
        (self.worktree / "work.txt").write_text("unmerged\n", encoding="utf-8")
        self.project.world.git(self.worktree, "add", "work.txt")
        self.project.world.git(self.worktree, "commit", "-q", "-m", "work not on main")

    def world_state(self, run: Path) -> dict:
        """Everything a refusal must leave as it was: the ledger, the history file, the claim calls, the worktree."""
        with self.project.inside():
            history = engine_housekeeping.history_path()
        calls = self.claims.read_bytes() if self.claims.exists() else None
        return {"events": (run / "events.jsonl").read_bytes(),
                "history": history.read_bytes() if history.exists() else None, "claims": calls,
                "worktree": self.project.world.git(self.worktree, "status", "--porcelain=v2", "--branch"),
                "listing": self.project.world.git(self.project.root, "worktree", "list", "--porcelain"),
                "branch": self.project.world.git(self.project.root, "rev-parse", BRANCH)}

    def refused(self, run: Path, reason: str, *flags: str) -> None:
        before = self.world_state(run)
        code, out = self.call(run_retire.main, "retire", "2607", "--reason", "closed", *flags)
        self.assertEqual(code, 1, out)
        said = json.loads(out)
        self.assertEqual(said["verdict"], "refused")
        self.assertIn(reason, said["reason"])
        self.assertEqual(self.world_state(run), before)


class RetireTest(BranchWorldCase):
    def test_a_closed_issue_run_stopped_for_the_owner_is_retired_and_status_reads_it_ended(self):
        run = self.seed(2607)
        head = self.project.world.git(self.project.root, "rev-parse", BRANCH).strip()
        self.assertEqual(self.status(2607)["stop"], {"name": "needs-owner", "need": "owner-decision"})

        code, out = self.call(run_retire.main, "retire", "2607", "--reason", "closed")

        self.assertEqual(code, 0, out)
        said = json.loads(out)
        self.assertEqual((said["verdict"], said["run"], said["stop"], said["retired"], said["claim"], said["branch"], said["head"]),
                         ("retired", run.name, "needs-owner", "closed", "host/2607-holder", BRANCH, head))
        self.assertEqual(self.status(2607)["stop"],
                         {"name": "superseded", "need": "nothing", "retired": "closed"})
        with self.project.inside():
            self.assertEqual(engine_ledger.find_runs(engine_ledger.runs_root(), 2607, PROJECT), [run])
            ended = [json.loads(line) for line in engine_housekeeping.history_path().read_text().splitlines()]
        self.assertEqual([(line["run"], line["end"], line["need"]) for line in ended],
                         [(run.name, "superseded", "nothing")])
        self.assertIn(f"release --repo {PROJECT} --issue 2607 --holder host/2607-holder",
                      self.claims.read_text())


class RetireRefusalTest(BranchWorldCase):
    def test_a_live_holder_unmerged_commits_or_an_open_pull_request_refuse_and_write_nothing(self):
        run = self.seed(2607)
        with self.subTest("a lock with a live holder"):
            with self.project.inside():
                held = engine_ledger.take_run_lock(run, engine_ledger.now())
            try:
                self.refused(run, "held by a live process")
            finally:
                os.close(held)
        with self.subTest("a commit on the branch that is not on main"):
            self.commit_on_branch()
            self.refused(run, "not on origin/main")
        with self.subTest("an open pull request heads the branch"):
            self.project.world.git(self.worktree, "reset", "-q", "--hard", "main")
            self.open_pull_request(7)
            self.refused(run, "pull request #7")


class DiscardTest(BranchWorldCase):
    def test_discard_ends_a_run_with_unmerged_work_and_keeps_its_branch_worktree_and_pull_request(self):
        run = self.seed(2607)
        self.commit_on_branch()
        self.open_pull_request(7)
        head = self.project.world.git(self.project.root, "rev-parse", BRANCH).strip()
        pulls = self.pulls.read_bytes()
        self.refused(run, "not on origin/main")

        code, out = self.call(run_retire.main, "retire", "2607", "--reason", "abandoned", "--discard")

        self.assertEqual(code, 0, out)
        said = json.loads(out)
        self.assertEqual((said["verdict"], said["branch"], said["head"]), ("retired", BRANCH, head))
        self.assertEqual(said["kept"], {"branch": BRANCH, "worktree": str(self.worktree.resolve()), "pull_request": 7})
        self.assertEqual(self.status(2607)["stop"], {"name": "superseded", "need": "nothing", "retired": "abandoned"})
        self.assertEqual(self.project.world.git(self.project.root, "rev-parse", BRANCH).strip(), head)
        self.assertTrue((self.worktree / "work.txt").is_file())
        self.assertEqual(self.pulls.read_bytes(), pulls)
        self.assertIn(f"release --repo {PROJECT} --issue 2607 --holder host/2607-holder", self.claims.read_text())


class RecordedBranchTest(BranchWorldCase):
    def test_the_branch_marked_is_the_one_the_run_recorded_not_a_newer_branch_of_the_issue(self):
        run = self.seed(2607)
        other, tree = "issue-2607-a-newer-one", self.project.tmp / "other"  # sorts first, and its tip is the newest commit
        self.project.world.git(self.project.root, "worktree", "add", "-q", "-b", other, str(tree), "main")
        self.project.world.git(tree, "commit", "-q", "--allow-empty", "-m", "someone else's newer work")

        code, out = self.call(run_retire.main, "retire", "2607", "--reason", "closed")

        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["branch"], BRANCH)
        self.assertEqual(issue_branch.retired_branches(str(self.project.root)), {BRANCH})
        self.assertTrue(run.is_dir())

    def test_a_run_that_recorded_no_branch_is_refused_and_nothing_is_marked(self):
        run = self.seed(2607, branch=None)
        before = (run / "events.jsonl").read_bytes()

        code, out = self.call(run_retire.main, "retire", "2607", "--reason", "closed")

        self.assertEqual(code, 1, out)
        self.assertEqual(json.loads(out)["verdict"], "refused")
        self.assertIn("records no branch", json.loads(out)["reason"])
        self.assertEqual((run / "events.jsonl").read_bytes(), before)
        self.assertEqual(issue_branch.retired_branches(str(self.project.root)), set())


class WorktreeKeptTest(BranchWorldCase):
    def test_a_clean_merged_worktree_is_never_removed_and_its_ignored_files_stay(self):
        self.seed(2607)
        common = Path(self.project.world.git(self.project.root, "rev-parse", "--git-common-dir").strip())
        common = common if common.is_absolute() else self.project.root / common
        (common / "info").mkdir(exist_ok=True)
        with (common / "info" / "exclude").open("a", encoding="utf-8") as handle:
            handle.write(".superpowers/\n")
        (self.worktree / ".superpowers").mkdir()
        (self.worktree / ".superpowers" / "plan.md").write_text("the plan\n", encoding="utf-8")
        self.assertEqual(self.project.world.git(self.worktree, "status", "--porcelain"), "")

        code, out = self.call(run_retire.main, "retire", "2607", "--reason", "closed")

        self.assertEqual(code, 0, out)
        said = json.loads(out)
        self.assertNotIn("worktree", said)
        self.assertEqual(said["kept"], {"branch": BRANCH, "worktree": str(self.worktree.resolve()), "pull_request": None})
        self.assertEqual((self.worktree / ".superpowers" / "plan.md").read_text(encoding="utf-8"), "the plan\n")
        self.assertIn(str(self.worktree.resolve()), self.project.world.git(self.project.root, "worktree", "list", "--porcelain"))


class UnretirableTest(BranchWorldCase):
    def refuses(self, run: Path, reason: str) -> None:
        self.refused(run, reason)
        self.assertEqual(issue_branch.retired_branches(str(self.project.root)), set())

    def test_a_done_run_is_refused_and_nothing_is_written(self):
        run = self.seed(2607)
        with self.project.inside():
            engine_ledger.append_event(run, {"at": engine_ledger.now(), "event": "run_done"})
        self.refuses(run, "is done")

    def test_a_run_with_no_stop_is_refused_and_nothing_is_written(self):
        self.refuses(self.seed(2607, stop=None), "has no stop")

    def test_an_already_ended_run_is_refused_and_nothing_is_written(self):
        self.refuses(self.seed(2607, stop="superseded", need="nothing"), "already ended at its stop superseded")


class UnderLocksTest(BranchWorldCase):
    def retire_after_the_plan(self, change) -> tuple[int, str]:
        """Retire with `change` made once the plan is made and before the locks are taken."""
        real = run_retire._plan_run

        def planned(*args, **kwargs):
            answer = real(*args, **kwargs)
            change()
            return answer

        with mock.patch.object(run_retire, "_plan_run", side_effect=planned):
            return self.call(run_retire.main, "retire", "2607", "--reason", "closed")

    def refused_under_the_locks(self, change, reason: str) -> None:
        run = self.seed(2607)
        before = (run / "events.jsonl").read_bytes()
        code, out = self.retire_after_the_plan(change)
        self.assertEqual(code, 1, out)
        self.assertIn(reason, json.loads(out)["reason"])
        self.assertEqual((run / "events.jsonl").read_bytes(), before)
        self.assertEqual(issue_branch.retired_branches(str(self.project.root)), set())

    def test_a_pull_request_opened_after_the_plan_refuses_under_the_locks(self):
        self.refused_under_the_locks(lambda: self.open_pull_request(7), "pull request #7")

    def test_a_commit_made_after_the_plan_refuses_under_the_locks(self):
        self.refused_under_the_locks(self.commit_on_branch, "not on origin/main")

    def test_a_creation_lock_another_process_holds_refuses_and_writes_nothing(self):
        run = self.seed(2607)
        with self.project.inside():
            path = engine_ledger.creation_lock_path(engine_ledger.runs_root(), 2607)
        held = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.refused(run, "is being created")
        finally:
            os.close(held)
        self.assertEqual(issue_branch.retired_branches(str(self.project.root)), set())


class ClaimFailureTest(BranchWorldCase):
    def test_a_claim_that_cannot_be_ended_refuses_takes_the_mark_back_and_writes_no_event(self):
        run = self.seed(2607)
        self.stand_in("#!/bin/sh\necho '{\"verdict\":\"failed\"}'\n")
        before = (run / "events.jsonl").read_bytes()

        code, out = self.call(run_retire.main, "retire", "2607", "--reason", "closed")

        self.assertEqual(code, 1, out)
        self.assertIn("could not be ended", json.loads(out)["reason"])
        self.assertEqual((run / "events.jsonl").read_bytes(), before)
        self.assertEqual(issue_branch.retired_branches(str(self.project.root)), set())
        with self.project.inside():
            self.assertFalse(engine_housekeeping.history_path().exists())

    def test_a_mark_that_git_cannot_take_back_is_named_in_the_error(self):
        run = self.seed(2607)
        git_dir = Path(self.project.world.git(self.project.root, "rev-parse", "--absolute-git-dir").strip())
        self.stand_in(f"#!/bin/sh\ntouch '{git_dir}/config.lock'\necho '{{\"verdict\":\"failed\"}}'\n")
        before = (run / "events.jsonl").read_bytes()

        code, out = self.call(run_retire.main, "retire", "2607", "--reason", "closed")

        self.assertEqual(code, 1, out)
        said = json.loads(out)
        self.assertEqual(said["verdict"], "error")
        self.assertIn(f"git could not take the mark of {BRANCH} back", said["reason"])
        self.assertIn("could not be ended", said["reason"])
        self.assertEqual((run / "events.jsonl").read_bytes(), before)

    def test_a_timeout_taking_the_mark_back_keeps_the_cause_and_names_the_mark(self):
        run = self.seed(2607)
        self.stand_in("#!/bin/sh\necho '{\"verdict\":\"failed\"}'\n")
        before = (run / "events.jsonl").read_bytes()
        real = run_retire._git

        def git(root, *words):
            if "--unset" in words:
                raise subprocess.TimeoutExpired(["git"], run_retire.GIT_SECONDS)
            return real(root, *words)

        with mock.patch.object(run_retire, "_git", git):
            code, out = self.call(run_retire.main, "retire", "2607", "--reason", "closed")

        self.assertEqual(code, 1, out)
        self.assertEqual(len(out.splitlines()), 1, out)
        said = json.loads(out)
        self.assertEqual(said["verdict"], "error")
        self.assertIn("could not be ended", said["reason"])
        self.assertIn(f"git could not take the mark of {BRANCH} back", said["reason"])
        self.assertIn("timed out", said["reason"])
        self.assertEqual((run / "events.jsonl").read_bytes(), before)

    def test_a_mark_that_git_cannot_write_is_reported_and_the_run_is_left_unchanged(self):
        run = self.seed(2607)
        git_dir = Path(self.project.world.git(self.project.root, "rev-parse", "--absolute-git-dir").strip())
        (git_dir / "config.lock").write_text("", encoding="utf-8")  # git cannot write the mark while this exists
        before = (run / "events.jsonl").read_bytes()

        code, out = self.call(run_retire.main, "retire", "2607", "--reason", "closed")

        self.assertEqual(code, 1, out)
        self.assertEqual(len(out.splitlines()), 1, out)
        said = json.loads(out)
        self.assertEqual(said["verdict"], "error")
        self.assertIn(f"git could not mark {BRANCH} retired", said["reason"])
        self.assertEqual((run / "events.jsonl").read_bytes(), before)
        self.assertFalse(self.claims.exists())
        self.assertEqual(issue_branch.retired_branches(str(self.project.root)), set())
        with self.project.inside():
            self.assertFalse(engine_housekeeping.history_path().exists())


class GitTimeoutTest(BranchWorldCase):
    def test_a_git_timeout_prints_one_error_line_and_no_traceback(self):
        run = self.seed(2607)
        before = (run / "events.jsonl").read_bytes()
        timeout = subprocess.TimeoutExpired(["git"], run_retire.GIT_SECONDS)

        with mock.patch.object(run_retire, "_git", side_effect=timeout):
            code, out = self.call(run_retire.main, "retire", "2607", "--reason", "closed")

        self.assertEqual(code, 1, out)
        lines = out.splitlines()
        self.assertEqual(len(lines), 1, out)
        self.assertEqual(json.loads(lines[0])["verdict"], "error")
        self.assertEqual((run / "events.jsonl").read_bytes(), before)


class DryRunTest(BranchWorldCase):
    def snapshot(self, run: Path) -> dict:
        """Every file of the run directory, the history file, the git config, the claim call log and the worktree."""
        with self.project.inside():
            history = engine_housekeeping.history_path()
        config = Path(self.project.world.git(self.project.root, "rev-parse", "--git-common-dir").strip())
        config = config if config.is_absolute() else self.project.root / config
        return {"run": {path.name: path.read_bytes() for path in sorted(run.iterdir()) if path.is_file()},
                "history": history.read_bytes() if history.exists() else None,
                "config": (config / "config").read_bytes(),
                "claims": self.claims.read_bytes() if self.claims.exists() else None,
                "worktree": sorted(path.name for path in self.worktree.iterdir()),
                "status": self.project.world.git(self.worktree, "status", "--porcelain=v2", "--branch")}

    def test_dry_run_prints_the_plan_and_writes_nothing(self):
        run = self.seed(2607)
        head = self.project.world.git(self.project.root, "rev-parse", BRANCH).strip()
        before = self.snapshot(run)

        code, out = self.call(run_retire.main, "retire", "2607", "--reason", "closed", "--dry-run")

        self.assertEqual(code, 0, out)
        said = json.loads(out)
        self.assertEqual(said, {
            "verdict": "planned", "dry_run": True, "reason": "closed",
            "run": {"name": run.name, "verdict": "ended"},
            "stop": {"name": "needs-owner", "verdict": "ended"},
            "claim": {"holder": "host/2607-holder", "verdict": "ended"},
            "worktree": {"path": str(self.worktree.resolve()), "verdict": "kept"},
            "branch": {"name": BRANCH, "head": head, "verdict": "kept"},
            "pull_request": None})
        self.assertEqual(self.snapshot(run), before)
        self.assertEqual(self.status(2607)["stop"], {"name": "needs-owner", "need": "owner-decision"})

        code, out = self.call(run_retire.main, "retire", "2607", "--reason", "closed")

        self.assertEqual(code, 0, out)
        self.assertEqual(self.status(2607)["stop"], {"name": "superseded", "need": "nothing", "retired": "closed"})
        self.assertNotEqual((run / "events.jsonl").read_bytes(), before["run"]["events.jsonl"])


class ImportTest(unittest.TestCase):
    def test_run_retire_imports_in_a_fresh_interpreter_with_no_import_loop_through_issue_branch(self):
        with tempfile.TemporaryDirectory() as empty:
            done = subprocess.run([sys.executable, "-c", "import agent_tools.delivery.run_retire"], cwd=empty,
                                  env={"PYTHONPATH": str(REPO_ROOT / "python"), "PATH": os.environ["PATH"]},
                                  capture_output=True, text=True, timeout=60, check=False)

        self.assertEqual((done.returncode, done.stderr), (0, ""))
