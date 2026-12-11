"""Contract tests for `run-retire` (`agent_tools.delivery.run_retire`, issue 2607).

Each case seeds a root run through `engine_ledger` in a hermetic project from `GuardPolicyWorld` (a git
repository with a bare origin) and runs the command in process, inside that project, with a stand-in
`forge-claim` (the platform's `dotnet` row, `AGENT_TOOLS_DOTNET`) that records its calls. No `engine deliver` runs.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine, engine_housekeeping, engine_ledger, run_retire
from tests.guard_policy_world import install_platform_manifest_in_environ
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

    def seed(self, issue: int, stop: str = "needs-owner", need: str = "owner-decision") -> Path:
        """A root run of `issue` that stopped at `stop`, its claim held by `host/<issue>-holder`."""
        procedures = Path(tempfile.mkdtemp(dir=self.project.tmp))
        (procedures / "deliver.json").write_text("{}", encoding="utf-8")
        with self.project.inside():
            run = engine_ledger.create_run(
                project=PROJECT, issue=issue, procedure="deliver", procedures_dir=procedures,
                platform_revision="source", host="test", now=STARTED, tracker=TRACKER,
                inputs={"issue": issue, "repo": PROJECT, "holder": f"host/{issue}-holder",
                        "repo_root": str(self.project.root)})
            for event in ({"event": "step_entered", "stage": "setup", "step": "scope", "visit": 1},
                          {"event": "stop_reached", "step": "scope", "stop": stop, "need": need}):
                engine_ledger.append_event(run, {"at": engine_ledger.now(), **event})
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


class RetireTest(RetireCase):
    def test_a_closed_issue_run_stopped_for_the_owner_is_retired_and_status_reads_it_ended(self):
        run = self.seed(2607)
        self.assertEqual(self.status(2607)["stop"], {"name": "needs-owner", "need": "owner-decision"})

        code, out = self.call(run_retire.main, "retire", "2607", "--reason", "closed")

        self.assertEqual(code, 0, out)
        said = json.loads(out)
        self.assertEqual((said["verdict"], said["run"], said["stop"], said["retired"], said["claim"], said["branch"], said["head"]),
                         ("retired", run.name, "needs-owner", "closed", "host/2607-holder", None, None))
        self.assertEqual(self.status(2607)["stop"],
                         {"name": "superseded", "need": "nothing", "retired": "closed"})
        with self.project.inside():
            self.assertEqual(engine_ledger.find_runs(engine_ledger.runs_root(), 2607, PROJECT), [run])
            ended = [json.loads(line) for line in engine_housekeeping.history_path().read_text().splitlines()]
        self.assertEqual([(line["run"], line["end"], line["need"]) for line in ended],
                         [(run.name, "superseded", "nothing")])
        self.assertIn(f"release --repo {PROJECT} --issue 2607 --holder host/2607-holder",
                      self.claims.read_text())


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
        self.assertEqual((said["verdict"], said["branch"], said["head"], said["worktree"]),
                         ("retired", BRANCH, head, {"path": str(self.worktree.resolve()), "state": "kept"}))
        self.assertEqual(said["kept"], {"branch": BRANCH, "worktree": str(self.worktree.resolve()), "pull_request": 7})
        self.assertEqual(self.status(2607)["stop"], {"name": "superseded", "need": "nothing", "retired": "abandoned"})
        self.assertEqual(self.project.world.git(self.project.root, "rev-parse", BRANCH).strip(), head)
        self.assertTrue((self.worktree / "work.txt").is_file())
        self.assertEqual(self.pulls.read_bytes(), pulls)
        self.assertIn(f"release --repo {PROJECT} --issue 2607 --holder host/2607-holder", self.claims.read_text())


class RetiredNeighbourTest(BranchWorldCase):
    def test_a_branch_an_earlier_run_retired_is_not_the_branch_of_the_next_run(self):
        run = self.seed(2607)
        self.commit_on_branch()  # the earlier run's branch keeps its unmerged work, and its head is the newest
        run_retire.mark_retired(str(self.project.root), BRANCH, "earlier-run", None)
        fresh, tree = BRANCH + "-2", self.project.tmp / "fresh"
        self.project.world.git(self.project.root, "worktree", "add", "-q", "-b", fresh, str(tree), "main")

        code, out = self.call(run_retire.main, "retire", "2607", "--reason", "closed")

        self.assertEqual(code, 0, out)
        said = json.loads(out)
        self.assertEqual((said["verdict"], said["branch"]), ("retired", fresh))
        self.assertEqual(run_retire.issue_branch.retired_branches(str(self.project.root)), {BRANCH, fresh})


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
            "worktree": {"path": str(self.worktree.resolve()), "verdict": "ended"},
            "branch": {"name": BRANCH, "head": head, "verdict": "kept"},
            "pull_request": None})
        self.assertEqual(self.snapshot(run), before)
        self.assertEqual(self.status(2607)["stop"], {"name": "needs-owner", "need": "owner-decision"})

        code, out = self.call(run_retire.main, "retire", "2607", "--reason", "closed")

        self.assertEqual(code, 0, out)
        self.assertEqual(self.status(2607)["stop"], {"name": "superseded", "need": "nothing", "retired": "closed"})
        self.assertNotEqual((run / "events.jsonl").read_bytes(), before["run"]["events.jsonl"])


# A stand-in `gh`: an issue read answers that issue's payload file, the open pull request listing answers `pulls.json`.
SWEEP_GH = ('#!/bin/sh\nfor last; do :; done\ncase "$last" in\n  */issues/*) cat "%(dir)s/issue-${last##*/}.json" ;;\n'
            '  *) echo "[[]]" ;;\nesac\n')


class SweepTest(RetireCase):
    def closed_issue(self, issue: int) -> None:
        gh = self.project.bin / "gh"
        gh.write_text(SWEEP_GH % {"dir": self.project.tmp}, encoding="utf-8")
        gh.chmod(0o755)
        (self.project.tmp / f"issue-{issue}.json").write_text(json.dumps({
            "number": issue, "state": "closed", "closed_at": "2026-12-06T00:00:00Z", "title": "t", "body": None,
            "repository_url": f"https://api.github.com/repos/{PROJECT}"}), encoding="utf-8")

    def branch_in_worktree(self, issue: int, name: str) -> Path:
        tree = self.project.tmp / name
        self.project.world.git(self.project.root, "worktree", "add", "-q", "-b", name, str(tree), "main")
        (tree / f"{name}.txt").write_text("work\n", encoding="utf-8")
        self.project.world.git(tree, "add", f"{name}.txt")
        self.project.world.git(tree, "commit", "-q", "-m", f"work of issue {issue}")
        return tree

    def test_a_closed_issue_run_with_merged_work_is_retired_and_one_with_unmerged_work_is_kept(self):
        merged, ahead, delivering = 11, 12, 13
        gh = self.project.bin / "gh"
        gh.write_text(SWEEP_GH % {"dir": self.project.tmp}, encoding="utf-8")
        gh.chmod(0o755)
        for issue in (merged, ahead, delivering):
            (self.project.tmp / f"issue-{issue}.json").write_text(json.dumps({
                "number": issue, "state": "closed", "closed_at": "2026-12-06T00:00:00Z", "title": "t", "body": None,
                "repository_url": f"https://api.github.com/repos/{PROJECT}"}), encoding="utf-8")
        merged_branch, ahead_branch = "issue-11-merged-work", "issue-12-unmerged-work"
        self.branch_in_worktree(merged, merged_branch)
        self.branch_in_worktree(ahead, ahead_branch)
        git = self.project.world.git
        git(self.project.root, "merge", "-q", "--ff-only", merged_branch)
        git(self.project.root, "push", "-q", "origin", "main")
        runs = {issue: self.seed(issue) for issue in (merged, ahead, delivering)}
        before = {issue: (run / "events.jsonl").read_bytes() for issue, run in runs.items()}

        code, out = self.call(run_retire.main, "sweep", "--repo-root", str(self.project.root), "--issue", str(delivering))

        self.assertEqual(code, 0, out)
        said = json.loads(out)
        self.assertEqual(said["verdict"], "swept")
        self.assertEqual([entry["run"] for entry in said["retired"]], [runs[merged].name])
        self.assertEqual([entry["run"] for entry in said["kept"]], [runs[ahead].name])
        self.assertNotEqual((runs[merged] / "events.jsonl").read_bytes(), before[merged])
        self.assertEqual(self.status(merged)["stop"], {"name": "superseded", "need": "nothing", "retired": "closed"})
        self.assertEqual((runs[ahead] / "events.jsonl").read_bytes(), before[ahead])
        self.assertEqual((runs[delivering] / "events.jsonl").read_bytes(), before[delivering])
        self.assertTrue(all(run.is_dir() for run in runs.values()))
        self.assertIn(f"release --repo {PROJECT} --issue {merged} --holder host/{merged}-holder", self.claims.read_text())
        self.assertNotIn(f"--issue {ahead}", self.claims.read_text())


    def test_a_run_directory_whose_run_json_cannot_be_read_does_not_stop_the_sweep(self):
        self.closed_issue(11)
        stopped = self.seed(11)
        with self.project.inside():
            broken = engine_ledger.runs_root() / "99-20261101T000000Z-abcd"
        broken.mkdir()
        (broken / "run.json").write_text("{}", encoding="utf-8")

        code, out = self.call(run_retire.main, "sweep", "--repo-root", str(self.project.root), "--issue", "13")

        self.assertEqual(code, 0, out)
        self.assertEqual([entry["run"] for entry in json.loads(out)["retired"]], [stopped.name])
        self.assertEqual(self.status(11)["stop"], {"name": "superseded", "need": "nothing", "retired": "closed"})

    def test_a_run_whose_branch_cannot_be_marked_is_kept_unchanged_not_reported_retired(self):
        self.closed_issue(11)
        stopped = self.seed(11)
        self.project.world.git(self.project.root, "branch", "issue-11-merged-work", "main")
        git_dir = Path(self.project.world.git(self.project.root, "rev-parse", "--absolute-git-dir").strip())
        (git_dir / "config.lock").write_text("", encoding="utf-8")  # git cannot write the mark while this exists
        before = (stopped / "events.jsonl").read_bytes()

        code, out = self.call(run_retire.main, "sweep", "--repo-root", str(self.project.root), "--issue", "13")

        self.assertEqual(code, 0, out)
        said = json.loads(out)
        self.assertEqual(said["retired"], [])
        self.assertEqual([entry["run"] for entry in said["kept"]], [stopped.name])
        self.assertEqual((stopped / "events.jsonl").read_bytes(), before)
        self.assertFalse(self.claims.exists())

    def test_past_its_deadline_the_sweep_retires_nothing_more_and_names_each_run_it_left(self):
        self.closed_issue(11)
        stopped = self.seed(11)
        before = (stopped / "events.jsonl").read_bytes()

        with mock.patch.object(run_retire, "SWEEP_DEADLINE", 0):
            code, out = self.call(run_retire.main, "sweep", "--repo-root", str(self.project.root), "--issue", "13")

        self.assertEqual(code, 0, out)
        said = json.loads(out)
        self.assertEqual(said["retired"], [])
        self.assertEqual([(entry["run"], "ran out of time" in entry["reason"]) for entry in said["kept"]], [(stopped.name, True)])
        self.assertEqual((stopped / "events.jsonl").read_bytes(), before)
