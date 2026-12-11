"""`run-retire`: end a stopped delivery run by hand (issue 2607).

`retire <issue> [--project <id>] --reason closed|superseded|abandoned`, run from the project, plans the newest root run of the
issue and retires it. A run that is already ended (it is done, or its stop needs `nothing`) or that has no stop is refused:
exit 1 and one JSON line `{verdict: "refused", reason}`, with nothing written. Otherwise, holding the issue's creation lock and
the run's lock, both taken without blocking (a lock another process holds refuses), and reading the run's last event again under
them, it:

1. ends the run's forge claim (`engine_runs.release_claim`; a claim that cannot be ended refuses, before any write);
2. appends `stop_reached {stop: superseded, need: nothing, retired: <reason>, head: <branch head>}` to the run's ledger;
3. appends the run's history line (`engine_housekeeping.record_history`);
4. prints one JSON line `{verdict: "retired", run, stop, retired, claim, branch, head}`, `stop` the stop the run was at, `claim`
   the holder whose claim ended (null when the run recorded none), `branch` the newest local or origin branch of the issue
   under the project's branch pattern and `head` its commit (both null when no such branch exists).

It never starts a run, never deletes a run directory (`engine_housekeeping.sweep_runs` does, 14 days after the issue closes) and
never touches a branch or a worktree. A later `engine deliver` of the issue starts a fresh run and acquires a new claim. A usage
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
    engine_commands, engine_guard, engine_housekeeping, engine_ledger, engine_runs, issue_branch, procedure_terms)
from agent_tools.project_contract import resolve_project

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
        branch, head = _branch(snapshot, args.issue)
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
    except (engine_ledger.LedgerError, OSError, KeyError) as error:
        raise Refusal(" ".join(str(error).split()), "error") from None
    return {"verdict": "retired", "run": run_dir.name, "stop": state.stop["name"], "retired": args.reason,
            "claim": holder, "branch": branch, "head": head}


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
