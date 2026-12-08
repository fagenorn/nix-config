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

from agent_tools.delivery import engine_ledger, issue_setup, land_tally, stacked_branch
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
        self.started: dict[str, int] = {}  # holder -> the `start` visits `_child` has called
        self.world = GuardPolicyWorld(case)
        self.runs = RunTree(case, Path(self.world.home) / ".agents" / "state" / "engine" / "runs")
        run = self.runs.run("default", [{"id": "start", "kind": "command"}], issue=ISSUE, inputs={})
        self.unstacked = f"host-a/{run.name}"  # the holder of a real run with no `stack.json`
        self.root = self.world.project(SLUG, SLUG, register=False)
        self.base = self.git("rev-parse", "origin/main")
        self.worktree = Path(self.world.home) / "change"
        self.git("worktree", "add", "--no-track", "-b", BRANCH, str(self.worktree), self.base)
        self.own = self.commit("own.txt", "own\n", "own commit")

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

    def advance_main(self, path: str, text: str, commits: int = 1, message: str | None = None) -> str:
        """Commit `commits` times on `origin/main` through a detached clone worktree, each writing `text` and the commit's
        index to `path`, with the message `message` (default `main change <i>`); push it and return the new tip."""
        other = Path(self.world.home) / "main-clone"
        if not other.exists():
            self.git("worktree", "add", "--detach", str(other), "origin/main")
        for index in range(commits):
            (other / path).write_text(f"{text}{index}\n" if commits > 1 else text, encoding="utf-8")
            self.world.git(other, "add", path)
            self.world.git(other, "commit", "-m", message if message is not None else f"main change {index}")
        self.world.git(other, "push", "origin", "HEAD:refs/heads/main")
        return self.world.git(other, "rev-parse", "HEAD").strip()

    def stacked(self, head: str | None = None) -> str:
        """The holder of a run stacked on a blocker, #41, whose recorded head is `head` (the world's base by default)."""
        run = self.runs.run("default", [{"id": "start", "kind": "command"}], issue=ISSUE, inputs={})
        self.git("branch", "issue-41-the-blocker", head or self.base)
        stacked_branch.write(run, stacked_branch.Stack(41, "41-20261127T120000Z-0001", "issue-41-the-blocker",
                                                       head or self.base))
        return f"host-a/{run.name}"

    def delivery(self, *reads: tuple[str, str, str]) -> str:
        """The holder of a root run of procedure `default` with one `main-merge` child that, per `(merge commit, head,
        held verdict)` of `reads`, ran `merge-of` (graded `review`, reading the merge at the head) and then `held`
        (answering the verdict), in order, as the engine records them."""
        runs = self.runs  # the one tree, so `unstacked` and a second call name other runs
        steps = [{"id": "start", "kind": "command"}]
        root = runs.run("default", steps, issue=ISSUE, inputs={})
        child = runs.run("main-merge", steps, issue=ISSUE, inputs={})
        runs.call(root, "main-merge", 1, child, 0, 1)
        holder = f"host-a/{root.name}"
        for visit, (merge, head, held) in enumerate(reads, start=1):
            self.recorded(holder, ("merge-of", visit, "review", {"verdict": "review", "merge_commit": merge, "head": head}),
                          ("held", visit, held, {"verdict": held, "files": [], "named": []}))
        return holder

    def recorded(self, holder: str, *steps: tuple[str, int, str, dict], run: str = "main-merge") -> None:
        """Append each `(step, visit, outcome, result)` (the stored result, its grade and its transition) to the holder's
        last `main-merge` child, or to its root run with `run="root"`."""
        root = self.runs.root / holder.rsplit("/", 1)[-1]
        target = root
        if run != "root":
            children = [path for path in land_tally.delivery_runs(holder) if path.name != root.name
                        and engine_ledger.read_run(path)["procedure"] == run]
            target = children[-1]
        for step, visit, outcome, result in steps:
            self.runs.result(target, step, visit, result)
            for kind, extra in (("outcome_graded", {}), ("transition_taken", {"to": "next"})):
                engine_ledger.append_event(target, {"event": kind, "at": "2026-11-27T12:00:00Z", "step": step,
                                                    "visit": visit, "outcome": outcome, **extra})

    def _child(self, holder: str, procedure: str, *steps: tuple[str, int, str, dict]) -> None:
        """A `procedure` child of the holder's root run, called at its next free `start` visit, that recorded `steps`."""
        root = self.runs.root / holder.rsplit("/", 1)[-1]
        child = self.runs.run(procedure, [{"id": "start", "kind": "command"}], issue=ISSUE, inputs={})
        visit = self.started[holder] = self.started.get(holder, 0) + 1
        self.runs.call(root, "start", visit, child, 0, 1)
        self.recorded(holder, *steps, run=procedure)

    def based(self, holder: str, base: str, verdict: str = "made") -> None:
        """Record on the holder's root a `setup` child whose `worktree` step answered `verdict` with the merge-base `base`."""
        self._child(holder, "setup", ("worktree", 1, verdict, {
            "verdict": verdict, "worktree": str(self.worktree), "branch": self.BRANCH, "head": base, "base_sha": base,
            "status": "", "detail": ""}))

    def built(self, holder: str, commit: str, start: str = "", step: str = "implement", procedure: str = "direct",
              outcome: str = "done") -> None:
        """Record on the holder's root a `procedure` child whose agent step `step` answered `outcome` and reported `commit`
        made from `start` (a commit the run's own session made)."""
        self._child(holder, procedure, (step, 1, outcome, {"status": "done", "start_head": start, "commit": commit,
                                                           "notes": "", "tests": []}))

    def cut(self, holder: str, commit: str, step: str = "implement", procedure: str = "direct") -> None:
        """Record on the holder's root a `procedure` child whose session in `step` the engine cut at a bound, saving its
        loose work as `commit`."""
        self._child(holder, procedure, (step, 1, "out-of-bounds", {"bound": "wall_time", "saved": commit}))

    def sliced(self, holder: str, *merges: str, verdict: str = "merged") -> None:
        """Record on the holder's root an `outline-build` child whose `merge` step made the slice `merges` and answered
        `verdict`."""
        self._child(holder, "outline-build", ("merge", 1, verdict, {"verdict": verdict, "merged": list(range(len(merges))),
                                                                    "merges": list(merges)}))

    def forwarded(self, holder: str, head: str, verdict: str = "several") -> None:
        """Record on the holder's root an `outline-build` child whose `lanes` step fast-forwarded the branch to `head` and
        answered `verdict` (`error` for a lane it then failed to make)."""
        self._child(holder, "outline-build", ("lanes", 1, verdict, {"verdict": verdict, "lanes": [1, 2],
                                                                    "forwarded": head}))

    def merged_main(self) -> str:
        """Advance `origin/main` once and merge it into the worktree's branch (`--no-ff`); the merge commit."""
        self.advance_main("merged.txt", "merged")
        self.worktree_git("fetch", "origin")
        self.worktree_git("merge", "--no-ff", "--no-edit", "origin/main")
        return self.head()

    def refused(self, merge: str, root: Path | None = None, visit: int = 1) -> str:
        """The holder of a delivery (a new `deliver` root, or `root`, whose `land` call is `visit`) whose landing review of
        `merge` was refused: a `land` run, its `land-attempt` with a `merge-of` that read `merge` for review and a
        `merge-review` that found."""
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
        return f"host-a/{top.name}"

    def run(self, argv: list[str]) -> tuple[int, dict]:
        """`issue-setup <argv>`, run in this process: (exit status, the document it printed)."""
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(out):
            code = issue_setup.main(argv)
        return code, json.loads(out.getvalue())

    def sync(self, holder: str) -> tuple[int, dict]:
        """`issue-setup integration-sync` for `holder` over the worktree; an answer `merged` is recorded on the holder's
        root run, when it exists, as the next `continue-sync` visit graded `merged`, as the engine does."""
        code, answer = self.run(["integration-sync", "--holder", holder, "--issue", str(ISSUE), "--branch", BRANCH,
                                 "--worktree-path", str(self.worktree)])
        root = self.runs.root / holder.rsplit("/", 1)[-1]
        if answer.get("verdict") == "merged" and (root / "run.json").is_file():
            visits = sum(1 for event in engine_ledger.replay(root / "events.jsonl")
                         if event["event"] == "outcome_graded" and event["step"] == "continue-sync")
            self.recorded(holder, ("continue-sync", visits + 1, "merged", answer), run="root")
        return code, answer
