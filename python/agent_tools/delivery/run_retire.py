"""`run-retire`: end a stopped delivery run by hand (issue 2607).

`retire <issue> [--project <id>] --reason closed|superseded|abandoned`, run from the project, plans the newest root run of the
issue and retires it. A run that is already ended (it is done, or its stop needs `nothing`) or that has no stop is refused:
exit 1 and one JSON line `{verdict: "refused", reason}`, with nothing written. Otherwise, holding the issue's creation lock and
the run's lock, both taken without blocking (a lock another process holds refuses), and reading the run's last event again under
them, it:

0. refuses, with nothing written, when a lock of the run's family (`engine_runs.family`) has a live holder, when the branch (local or on
   origin) holds commits that are not on `origin/<integration branch>`, or when an open same-repository pull request heads the branch
   (`worktree_forge.open_pull_heads`); the reason names the cause. `origin/<integration branch>` is read as the clone holds it, never fetched;
1. ends the run's forge claim (`engine_runs.release_claim`; a claim that cannot be ended refuses, before any write);
2. appends `stop_reached {stop: superseded, need: nothing, retired: <reason>, head: <branch head>}` to the run's ledger;
3. appends the run's history line (`engine_housekeeping.record_history`);
4. marks the branch retired, `branch.<b>.retired = "<run> <head>"` in the project repository's git config (`mark_retired`), so that
   `issue_branch.derive` never re-adopts it and takes a suffixed name instead; the branch itself is left as it is;
5. removes the branch's worktree (`git worktree remove`, never `--force`) when the branch is merged and the worktree is clean, else keeps it;
6. prints one JSON line `{verdict: "retired", run, stop, retired, claim, branch, head, worktree, kept}`, `stop` the stop the run was at, `claim`
   the holder whose claim ended (null when the run recorded none), `branch` the newest local or origin branch of the issue
   under the project's branch pattern and `head` its commit (both null when no such branch exists), `worktree` null or
   `{path, state: "removed"|"kept"}` for the worktree that has the branch checked out, and `kept` `{branch, worktree, pull_request}`
   naming what the command left in place (the branch name, the worktree path, the open pull request's number; each null when
   there is none or it was removed).

`--discard` only lifts the refusal for unmerged work (step 0's second and third causes). The run ends, its claim is released and the
history line is written, but the branch, its worktree and any open pull request are kept and named in `kept`: a command of ours
never deletes work. A live holder still refuses.

`--dry-run` plans the same way (the refusals above included) and then prints one JSON line `{verdict: "planned", dry_run: true, reason, run,
stop, claim, worktree, branch, pull_request}` instead of retiring: `run` and `stop` `{name, verdict}`, `claim` `{holder, verdict}`, `worktree`
`{path, verdict}`, `branch` `{name, head, verdict}` and `pull_request` `{number, verdict}`, each part null when there is none and each `verdict`
`ended` (the run, its stop, the claim, a clean merged worktree that would be removed) or `kept` (the branch always, a worktree with changes or
unmerged work, an open pull request, a claim the run never recorded). It takes no lock and writes, removes and releases nothing.

It never starts a run, never deletes a run directory (`engine_housekeeping.sweep_runs` does, 14 days after the issue closes) and
never deletes a branch. A later `engine deliver` of the issue starts a fresh run and acquires a new claim. A usage
error is exit 2; a project, ledger, git or claim failure that stops the command is exit 1 with `{verdict: "error", reason}`.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.delivery import (
    engine_commands, engine_guard, engine_housekeeping, engine_ledger, engine_runs, issue_branch, procedure_terms,
    worktree_forge)
from agent_tools.project_contract import resolve_project
from agent_tools.system import forge_api

REASONS = ("closed", "superseded", "abandoned")
GIT_SECONDS = 60


class Refusal(Exception):
    """The run is not retired and nothing was written; `verdict` is `refused` for a run that cannot be, else `error`."""

    def __init__(self, reason: str, verdict: str = "refused") -> None:
        super().__init__(reason)
        self.verdict = verdict


def _state(run_dir: Path) -> engine_ledger.RunState:
    return engine_ledger.fold(engine_ledger.read_run(run_dir), engine_ledger.replay(run_dir / "events.jsonl"),
                              engine_ledger.process_alive)


def _unretirable(state: engine_ledger.RunState) -> str | None:
    """Why the run cannot be retired, or None."""
    if state.done:
        return f"run {state.run} is done"
    if state.stop is None:
        return f"run {state.run} has no stop"
    if state.stop["need"] == "nothing":
        return f"run {state.run} is already ended at its stop {state.stop['name']}"
    return None


def _head(root: str, ref: str) -> str | None:
    done = subprocess.run(["git", "-C", root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
                          capture_output=True, text=True, timeout=GIT_SECONDS, check=False)
    return done.stdout.strip() if done.returncode == 0 else None


def _branch(snapshot: dict, issue: int) -> tuple[str | None, str | None]:
    """The newest local or origin branch of `issue` under the branch pattern, with its head; (None, None) for none."""
    vcs, root = snapshot["bindings"]["vcs"], snapshot["project"]["root"]
    match = issue_branch.matcher(vcs["branch_pattern"], issue)
    if match is None:
        return None, None
    try:
        dates = issue_branch.ref_dates(root)
    except issue_branch.BranchRefusal as refusal:
        raise Refusal(f"git could not list the branches: {refusal.detail}", "error") from None
    skipped = {vcs["integration_branch"], vcs["default_branch"]}
    found = sorted((name for name in dates if match.fullmatch(name) and name not in skipped),
                   key=lambda name: (-dates[name], name))
    for name in found:
        head = _head(root, f"refs/heads/{name}") or _head(root, f"refs/remotes/origin/{name}")
        if head is not None:
            return name, head
    return None, None


def _git(root: str, *words: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", root, *words], capture_output=True, text=True, timeout=GIT_SECONDS, check=False)


def _unmerged(root: str, integration: str, name: str) -> list[str]:
    """The refs of branch `name` (local, then origin's) whose head holds commits that are not on `origin/<integration>`."""
    if _head(root, f"refs/remotes/origin/{integration}") is None:
        raise Refusal(f"origin/{integration} is not known to this clone, so the branch {name} cannot be judged merged", "error")
    found = []
    for ref in (f"refs/heads/{name}", f"refs/remotes/origin/{name}"):
        if _head(root, ref) is None:
            continue
        done = _git(root, "merge-base", "--is-ancestor", ref, f"refs/remotes/origin/{integration}")
        if done.returncode == 1:
            found.append(ref)
        elif done.returncode != 0:
            raise Refusal(f"git could not compare {ref} with origin/{integration}: {done.stderr.strip()}", "error")
    return found


def _worktree(root: str, name: str) -> str | None:
    """The path of the linked worktree that has branch `name` checked out, or None (the project's own checkout is never one)."""
    done = _git(root, "worktree", "list", "--porcelain")
    if done.returncode != 0:
        raise Refusal(f"git could not list the worktrees: {done.stderr.strip()}", "error")
    blocks = [block.splitlines() for block in done.stdout.split("\n\n") if block.strip()]
    for block in blocks[1:]:  # the first block is the main worktree
        if f"branch refs/heads/{name}" in block and block[0].startswith("worktree "):
            return block[0][len("worktree "):]
    return None


def plan(snapshot: dict, issue: int, run_dir: Path,
         discard: bool = False) -> tuple[str | None, str | None, str | None, int | None, bool]:
    """The branch, its head, its worktree, its open pull request's number and whether it holds unmerged work, or a `Refusal` for a
    live holder, unmerged commits or an open pull request (the last two only when not `discard`)."""
    for member in engine_runs.family(run_dir):
        if (holder := engine_ledger.lock_holder(member)) is not None:
            raise Refusal(f"run {member.name} is held by a live process (pid {holder['pid']})")
    branch, head = _branch(snapshot, issue)
    if branch is None:
        return None, None, None, None, False
    vcs, root = snapshot["bindings"]["vcs"], snapshot["project"]["root"]
    unmerged = _unmerged(root, vcs["integration_branch"], branch)
    if unmerged and not discard:
        raise Refusal(f"branch {branch} holds commits that are not on origin/{vcs['integration_branch']} ({', '.join(unmerged)})")
    pull = None
    if slug := snapshot["bindings"]["tracker"].get("repo_slug"):
        try:
            pull = worktree_forge.open_pull_heads(slug).get(branch)
        except forge_api.ForgeError as error:
            raise Refusal(f"the open pull requests of {slug} could not be read: {error}", "error") from None
        if pull is not None and not discard:
            raise Refusal(f"pull request #{pull['number']} is open on branch {branch}")
    return branch, head, _worktree(root, branch), None if pull is None else pull["number"], bool(unmerged)


def mark_retired(root: str, branch: str, run: str, head: str | None) -> None:
    """Record in the project's git config that `run` retired `branch` (at `head`); `issue_branch.retired_branches` reads it."""
    done = _git(root, "config", f"branch.{branch}.retired", f"{run} {head or ''}".strip())
    if done.returncode != 0:
        raise Refusal(f"git could not mark {branch} retired: {done.stderr.strip()}", "error")


def _clean(path: str) -> bool:
    """Whether the worktree has no change; `status` is told not to refresh the index, so it writes nothing."""
    done = _git(path, "--no-optional-locks", "status", "--porcelain")
    return done.returncode == 0 and not done.stdout.strip()


def _remove_worktree(root: str, path: str) -> str:
    """`removed` when the worktree is clean and `git worktree remove` (without `--force`) took it away, else `kept`."""
    try:
        if not _clean(path):
            return "kept"
        return "removed" if _git(root, "worktree", "remove", path).returncode == 0 else "kept"
    except subprocess.TimeoutExpired:  # the run is already retired: the worktree is only kept
        return "kept"


@contextlib.contextmanager
def _locked(root: Path, issue: int, run_dir: Path) -> Iterator[None]:
    """The issue's creation lock and the run's lock, both exclusive and taken without blocking."""
    held: list[int] = []
    try:
        for path, what in ((engine_ledger.creation_lock_path(root, issue), f"a delivery of issue {issue} is being created"),
                           (run_dir / engine_ledger.HOLDER_FILE, f"run {run_dir.name} is held by a live process")):
            descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
            held.append(descriptor)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Refusal(what) from None
        yield
    finally:
        for descriptor in reversed(held):
            os.close(descriptor)


def _claim_holder(run_dir: Path) -> str | None:
    holder = engine_ledger.read_run(run_dir)["inputs"].get("holder")
    return holder if isinstance(holder, str) and holder else None


def _planned(run_dir: Path, reason: str, state: engine_ledger.RunState, holder: str | None, branch: str | None,
             head: str | None, worktree: str | None, pull: int | None, unmerged: bool) -> dict:
    """The `--dry-run` document: for each part of the retire what it would do, `ended`, `kept` or (a refusal never gets here) `refused`."""
    removed = worktree is not None and not unmerged and pull is None and _clean(worktree)
    return {"verdict": "planned", "dry_run": True, "reason": reason,
            "run": {"name": run_dir.name, "verdict": "ended"}, "stop": {"name": state.stop["name"], "verdict": "ended"},
            "claim": {"holder": holder, "verdict": "kept" if holder is None else "ended"},
            "worktree": None if worktree is None else {"path": worktree, "verdict": "ended" if removed else "kept"},
            "branch": None if branch is None else {"name": branch, "head": head, "verdict": "kept"},
            "pull_request": None if pull is None else {"number": pull, "verdict": "kept"}}


def retire(args: argparse.Namespace) -> dict:
    try:
        snapshot = resolve_project.resolve(None)
        table = engine_commands.CommandTable.from_snapshot(snapshot)
    except resolve_project.ContractError as error:
        raise Refusal(f"{error.code}: {error.repair_id}", "error") from None
    except procedure_terms.DeclarationError as error:
        raise Refusal(str(error), "error") from None
    project = args.project or snapshot["project"]["id"]
    root = engine_ledger.runs_root()
    try:
        run_dir = engine_ledger.find_run(root, args.issue, project)
        if run_dir is None:
            raise Refusal(f"issue {args.issue} has no run of project {project}")
        if (why := _unretirable(_state(run_dir))) is not None:
            raise Refusal(why)
        branch, head, worktree, pull, unmerged = plan(snapshot, args.issue, run_dir, args.discard)
        if args.dry_run:  # no lock is taken and nothing is written or removed
            return _planned(run_dir, args.reason, _state(run_dir), _claim_holder(run_dir), branch, head, worktree, pull, unmerged)
        with _locked(root, args.issue, run_dir):
            state = _state(run_dir)  # read again under the locks: a delivery may have ended or continued the run
            if (why := _unretirable(state)) is not None:
                raise Refusal(why)
            holder = _claim_holder(run_dir)
            try:
                engine_runs.release_claim(table, engine_guard.locate(engine_guard.settings_path(os.environ)), run_dir,
                                          snapshot["bindings"]["tracker"].get("repo_slug"), args.issue)
            except engine_runs.Refused as refusal:
                raise Refusal(str(refusal)) from None
            step = [e for e in engine_ledger.replay(run_dir / "events.jsonl") if e["event"] == "stop_reached"][-1]["step"]
            engine_ledger.append_event(run_dir, {
                "event": "stop_reached", "at": engine_ledger.now(), "step": step, "stop": "superseded", "need": "nothing",
                "retired": args.reason, **({} if head is None else {"head": head})})
            engine_housekeeping.record_history(run_dir, lambda: datetime.now(timezone.utc))
            if branch is not None:
                mark_retired(snapshot["project"]["root"], branch, run_dir.name, head)
            kept = None if worktree is None else {
                "path": worktree, "state": "kept" if unmerged or pull is not None
                else _remove_worktree(snapshot["project"]["root"], worktree)}
    except (engine_ledger.LedgerError, OSError, KeyError) as error:
        raise Refusal(" ".join(str(error).split()), "error") from None
    return {"verdict": "retired", "run": run_dir.name, "stop": state.stop["name"], "retired": args.reason,
            "claim": holder, "branch": branch, "head": head, "worktree": kept,
            "kept": {"branch": branch, "worktree": kept["path"] if kept and kept["state"] == "kept" else None,
                     "pull_request": pull}}


def _issue(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a positive integer: {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"not a positive integer: {text!r}")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="run-retire", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("retire", help="end the newest root run of an issue that stopped for a person")
    one.add_argument("issue", type=_issue)
    one.add_argument("--project")
    one.add_argument("--reason", required=True, choices=REASONS)
    one.add_argument("--dry-run", action="store_true", help="print what would be ended, kept or refused; write nothing and keep no lock")
    one.add_argument("--discard", action="store_true", help="retire although the branch holds unmerged work or has an open pull request; nothing is deleted")
    return parser


def _say(document: dict) -> None:
    sys.stdout.write(json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        _say(retire(args))
    except Refusal as refusal:
        _say({"verdict": refusal.verdict, "reason": str(refusal)})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
