"""A git world for `issue-setup integration-sync` (issue 2301): a project with a local bare origin, a worktree on an issue
branch that holds one own commit, and the means to advance `origin/main` and to run the command in process.

A plain class, not a `TestCase`, so a test module that imports it runs no case twice."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import issue_setup, stacked_branch
from tests.guard_policy_world import REAL_GIT, GuardPolicyWorld
from tests.land_ledger_support import LedgerMaker
from tests.outline_runs import RunTree

SLUG = "example/setup"
BRANCH = "issue-7-the-change"
ISSUE = 7


class SyncWorld:
    SLUG, BRANCH, ISSUE = SLUG, BRANCH, ISSUE
    maker: LedgerMaker | None = None

    def __init__(self, case: unittest.TestCase) -> None:
        self.case = case
        self.world = GuardPolicyWorld(case)
        self.runs = RunTree(case, Path(self.world.home) / ".agents" / "state" / "engine" / "runs")
        run = self.runs.run("default", [{"id": "start", "kind": "command"}], issue=ISSUE, inputs={})
        self.unstacked = f"host-a/{run.name}"  # the holder of a real run with no `stack.json`
        self.root = self.world.project(SLUG, SLUG, register=False)
        self.base = self.git("rev-parse", "origin/main")
        self.worktree = Path(self.world.home) / "change"
        self.git("worktree", "add", "--no-track", "-b", BRANCH, str(self.worktree), self.base)
        self.commit("own.txt", "own\n", "own commit")

    @property
    def env(self) -> dict[str, str]:
        """The world's environment with a fixed git identity and no guessed one: a host with no identity configured must
        still merge, so the command runs with the identity this environment names."""
        return {**self.world.env, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "user.useConfigOnly",
                "GIT_CONFIG_VALUE_0": "true",
                "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}

    def git(self, *args: str) -> str:
        """`git <args>` at the project root, stripped."""
        return self.world.git(self.root, *args).strip()

    def worktree_git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        """`git <args>` in the worktree; a refusal is returned, not raised, when `check` is false."""
        return subprocess.run([REAL_GIT, "-C", str(self.worktree), *args], capture_output=True, text=True, timeout=120,
                              check=check, env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull,
                                                "GIT_CONFIG_SYSTEM": os.devnull, **{
                                                    k: v for k, v in self.env.items() if k.startswith("GIT_AUTHOR")
                                                    or k.startswith("GIT_COMMITTER")}})

    def head(self) -> str:
        return self.worktree_git("rev-parse", "HEAD").stdout.strip()

    def commit(self, path: str, text: str, message: str) -> str:
        """Write `text` to `path` in the worktree, commit it, and return the new HEAD."""
        (self.worktree / path).write_text(text, encoding="utf-8")
        self.worktree_git("add", path)
        self.worktree_git("commit", "-m", message)
        return self.head()

    def advance_main(self, path: str, text: str, commits: int = 1) -> str:
        """Commit `commits` times on `origin/main` through a detached clone worktree, each writing `text` and the commit's
        index to `path`; push it and return the new tip."""
        other = Path(self.world.home) / "main-clone"
        if not other.exists():
            self.git("worktree", "add", "--detach", str(other), "origin/main")
        for index in range(commits):
            (other / path).parent.mkdir(parents=True, exist_ok=True)
            (other / path).write_text(f"{text}{index}\n" if commits > 1 else text, encoding="utf-8")
            self.world.git(other, "add", path)
            self.world.git(other, "commit", "-m", f"main change {index}")
        self.world.git(other, "push", "origin", "HEAD:refs/heads/main")
        return self.world.git(other, "rev-parse", "HEAD").strip()

    @staticmethod
    def record(number: int, slug: str, area: str = "console") -> tuple[str, str]:
        """(path, text) of the ADR `<number>-<slug>` of `area`, its header naming `ADR-<area>-<number>`."""
        return (f"docs/areas/{area}/adr/{number:03d}-{slug}.md",
                f"# ADR-{area}-{number:03d} \u2014 {slug}\n\nThe {slug} decision.\n")

    def main_adds_record(self, number: int, slug: str, area: str = "console") -> str:
        """Publish the record `<number>-<slug>` on `origin/main`; the new tip."""
        path, text = self.record(number, slug, area)
        return self.advance_main(path, text)

    def branch_adds_record(self, number: int, slug: str, area: str = "console") -> str:
        """Commit the record `<number>-<slug>` on the worktree's branch, with `docs/guides/cite.md` citing it (one commit);
        the new HEAD."""
        path, text = self.record(number, slug, area)
        files = {path: text, "docs/guides/cite.md": f"See ADR-{area}-{number:03d}.\n"}
        for name, content in files.items():
            (self.worktree / name).parent.mkdir(parents=True, exist_ok=True)
            (self.worktree / name).write_text(content, encoding="utf-8")
            self.worktree_git("add", name)
        self.worktree_git("commit", "-m", f"add {slug}")
        return self.head()

    def stacked(self) -> str:
        """The holder of a run stacked on a blocker, #41."""
        run = self.runs.run("default", [{"id": "start", "kind": "command"}], issue=ISSUE, inputs={})
        self.git("branch", "issue-41-the-blocker", self.base)
        stacked_branch.write(run, stacked_branch.Stack(41, "41-20261127T120000Z-0001", "issue-41-the-blocker", self.base))
        return f"host-a/{run.name}"

    def merged_main(self) -> str:
        """Advance `origin/main` once and merge it into the worktree's branch (`--no-ff`); the merge commit."""
        self.advance_main("merged.txt", "merged")
        self.worktree_git("fetch", "origin")
        self.worktree_git("merge", "--no-ff", "--no-edit", "origin/main")
        return self.head()

    def refused(self, merge: str, root: Path | None = None, visit: int = 1, passed: bool = False) -> str:
        """The holder of a delivery (a new `deliver` root, or `root`, whose `land` call is `visit`) whose landing review of
        `merge` was refused: a `land` run, its `land-attempt` with a `merge-of` that read `merge` for review and a
        `merge-review` that found, and with `passed` a `merge-rereview` that then passed the mended tree."""
        if self.maker is None:  # one maker, so a second refusal's run ids never repeat the first's
            self.maker = LedgerMaker()
            self.maker.use_home(Path(self.world.home))
        maker = self.maker
        top = maker.run_of("deliver") if root is None else root
        land = maker.run_of("land", parent=top)
        maker.call(top, land, visit)
        attempt = maker.run_of("land-attempt", parent=land)
        maker.call(land, attempt)
        maker.visit(attempt, "merge-of", 1, "review", {"verdict": "review", "merge_commit": merge, "head": merge})
        maker.visit(attempt, "merge-review", 1, "findings", {"verdict": "findings", "findings": [
            {"severity": "important", "file": "main.txt:1", "failing_input": "x", "finding": "drops a side"}]})
        if passed:
            maker.visit(attempt, "merge-rereview", 1, "pass", {"verdict": "pass", "findings": []})
        return f"host-a/{top.name}"

    def run(self, argv: list[str]) -> tuple[int, dict]:
        """`issue-setup <argv>`, run in this process: (exit status, the document it printed)."""
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(out):
            code = issue_setup.main(argv)
        return code, json.loads(out.getvalue())

    def sync(self, holder: str) -> tuple[int, dict]:
        """`issue-setup integration-sync` for `holder` over the worktree."""
        return self.run(["integration-sync", "--holder", holder, "--issue", str(ISSUE), "--branch", BRANCH,
                         "--worktree-path", str(self.worktree)])
