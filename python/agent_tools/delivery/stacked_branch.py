"""A dependent issue's stack on its blocker's verified branch, and the readings of that blocker (issue 2176).

A dependent issue starts on the branch of its one unmerged in-batch blocker once that blocker is built, and records
where it started. This module holds the record and the readings; the batch, `issue-setup` and the procedures use
them and it stores nothing else (ADR-delivery-040).

`Stack(blocker, run, branch, head)` is the record: the blocker's issue number, its root run id, its branch and the
head of that branch the dependent started from (40 hex). `write(run_dir, stack)` stores it as `stack.json` in a
dependent root run's directory, once: a second write is a `StackError`, and nothing rewrites or invalidates it (a new
run of the issue is stacked only when the batch hands it a new record). `read(run_dir)` gives the record, None when
the run has none and a `StackError` for a file that is not a record.

`built(runs_root, issue, project, repo_root)` reads the newest root run of the blocker `issue` under `runs_root`. It
gives a `Stack` only when that run stored a `verification` result whose items all ended `done` and the tip of the
branch its `start` result names has the tree the run's verified-tree record names; otherwise None. A blocker whose
tip is past the verified tree (a fix in progress) reads not built, so a dependent never starts from an unverified
head.

`blocker_state(stack, repo_root, integration)` recomputes one `Reading(state, tip, detail)` from git on each call:
`landed` when the recorded head is an ancestor of `origin/<integration>`, with `tip` that integration commit (it holds
all the blocker's work, so it is what a dependent takes in); else `dropped` when the blocker branch is absent locally and
on origin (origin is asked, never its cached remote-tracking ref, which a deleted branch leaves behind), or the recorded
head is not an ancestor of its tip (the branch was reset), with a detail that names `#<blocker>` and the reason; else
`live` with the branch's current tip (the local branch, else origin's). `tip` is None when the state is `dropped`.

`own_base(stack, repo_root, integration)` is the revision a stacked run's own work is measured from: the blocker's
current tip (a `Reading`'s `tip`, whether or not the run's HEAD holds it yet), else the recorded head when the blocker
is dropped or git cannot be read. `git diff <tip>...HEAD` starts at the merge base, so it never shows the blocker's
change, whichever of its commits the run has taken in, as the dependent's."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from agent_tools.delivery import engine_ledger, issue_branch
from agent_tools.verification import verified_tree

STACK_FILE = "stack.json"
STACK_MEMBERS = ("blocker", "branch", "head", "run")
GIT_TIMEOUT = 120
HEAD_RE = re.compile(r"[0-9a-f]{40}")
RESULT_RE = re.compile(r"^(?P<step>[a-z][a-z0-9-]*)\.(?P<visit>[1-9][0-9]*)\.json$")


class StackError(Exception):
    """A stack record that cannot be written or read, or a git read that failed."""


@dataclass(frozen=True)
class Stack:
    blocker: int
    run: str
    branch: str
    head: str


@dataclass(frozen=True)
class Reading:
    state: str
    tip: str | None
    detail: str


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    try:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=GIT_TIMEOUT, check=False, env=env, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise StackError(f"git {args[0]} failed: {error}") from None


def _rev(root: Path, revision: str) -> str | None:
    """The object id `revision` names, None when it does not exist."""
    done = _git(root, "rev-parse", "--verify", "--quiet", revision)
    return done.stdout.strip() if done.returncode == 0 and done.stdout.strip() else None


def _is_ancestor(root: Path, ancestor: str, descendant: str) -> bool:
    done = _git(root, "merge-base", "--is-ancestor", ancestor, descendant)
    if done.returncode not in (0, 1):
        raise StackError(f"git merge-base failed: {done.stderr.strip()}")
    return done.returncode == 0


def write(run_dir: Path, stack: Stack) -> None:
    """Store `stack` as the run's `stack.json`; a run that has one refuses (`StackError`)."""
    target = Path(run_dir) / STACK_FILE
    document = {"blocker": stack.blocker, "branch": stack.branch, "head": stack.head, "run": stack.run}
    descriptor, name = tempfile.mkstemp(dir=run_dir, prefix=".stack-", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(document, sort_keys=True, separators=(",", ":")))
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(name, target)
        except FileExistsError:
            raise StackError(f"{STACK_FILE} already exists in {Path(run_dir).name}") from None
    finally:
        os.unlink(name)


def read(run_dir: Path) -> Stack | None:
    """The run's `stack.json` record, None when it has none (a path that is not a record file is a `StackError`)."""
    path = Path(run_dir) / STACK_FILE
    if not os.path.lexists(path):
        return None
    return read_file(path)


def read_file(path: Path) -> Stack:
    """The stack record in the file `path`; one that is absent, unreadable or not a record is a `StackError`."""
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise StackError(f"{STACK_FILE} is not readable: {error}") from None
    if (not isinstance(document, dict) or set(document) != set(STACK_MEMBERS)
            or not isinstance(document["blocker"], int) or isinstance(document["blocker"], bool)
            or document["blocker"] < 1
            or not all(isinstance(document[key], str) and document[key] for key in ("branch", "head", "run"))
            or not HEAD_RE.fullmatch(document["head"])):
        raise StackError(f"{STACK_FILE} is not a stack record")
    return Stack(document["blocker"], document["run"], document["branch"], document["head"])


def _results(run_dir: Path, step: str) -> list[tuple[int, object]]:
    """The stored results of `step`, by visit; one that cannot be read is left out."""
    found = []
    for entry in (Path(run_dir) / "results").iterdir():
        match = RESULT_RE.match(entry.name)
        if match is None or match["step"] != step:
            continue
        try:
            found.append((int(match["visit"]), json.loads(entry.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            continue
    return sorted(found, key=lambda pair: pair[0])


def _is_done(result: object) -> bool:
    items = result.get("items") if isinstance(result, dict) else None
    return (isinstance(items, list) and bool(items)
            and all(isinstance(item, dict) and item.get("end") == "done" for item in items))


def built(runs_root: Path, issue: int, project: str, repo_root: Path) -> Stack | None:
    """The blocker `issue`'s verified branch head, None while its newest root run is not built."""
    run_dir = engine_ledger.find_run(Path(runs_root), issue, project)
    if run_dir is None:
        return None
    if not any(_is_done(result) for _, result in _results(run_dir, "verification")):
        return None
    starts = _results(run_dir, "start")
    start = starts[-1][1] if starts else None
    if not isinstance(start, dict) or not all(isinstance(start.get(key), str) and start[key]
                                              for key in ("branch", "worktree_path")):
        return None
    branch = start["branch"]
    head = _rev(Path(repo_root), f"refs/heads/{branch}")  # read once: the tree is that commit's, whatever moves the branch
    tree = _rev(Path(repo_root), f"{head}^{{tree}}") if head is not None else None
    if head is None or tree is None or not HEAD_RE.fullmatch(head):
        return None
    try:
        recorded = verified_tree.read_record(verified_tree.record_path(Path(start["worktree_path"])))
    except (verified_tree.VerifiedTreeError, OSError):
        return None
    if recorded is None or recorded["tree"] != tree:
        return None
    return Stack(issue, run_dir.name, branch, head)


def _remote_tip(root: Path, branch: str) -> str | None:
    """The commit origin's branch `branch` is at now, None when origin has no such branch.

    Origin is asked: the remote-tracking ref a fetch without pruning leaves behind is no proof that the branch exists. A
    tip this repository does not hold yet is fetched (once more when that fetch lost a race for a tracking ref to a
    concurrent fetch, as `issue_branch.fetch_origin` does); an origin that cannot be asked is a `StackError`."""
    done = _git(root, "ls-remote", "--exit-code", "--heads", "origin", f"refs/heads/{branch}")
    if done.returncode == 2:
        return None
    first = done.stdout.split()
    if done.returncode != 0 or not first or not HEAD_RE.fullmatch(first[0]):
        raise StackError(f"git ls-remote failed: {done.stderr.strip()}")
    if _rev(root, f"{first[0]}^{{commit}}") is None:
        fetched = _git(root, "fetch", "origin", f"refs/heads/{branch}")
        if fetched.returncode != 0 and any(marker in fetched.stderr for marker in issue_branch.RACE_FAILURES):
            time.sleep(issue_branch.FETCH_RETRY_PAUSE)  # lost a race for the tracking ref to the blocker run's own fetch
            fetched = _git(root, "fetch", "origin", f"refs/heads/{branch}")
        if fetched.returncode != 0:
            raise StackError(f"git fetch failed: {fetched.stderr.strip()}")
    return first[0]


def own_base(stack: Stack, repo_root: Path, integration: str) -> str:
    """The revision the stacked run's own work is measured from (see the module docstring)."""
    try:
        tip = blocker_state(stack, repo_root, integration).tip
    except StackError:
        return stack.head
    return stack.head if tip is None else tip


def blocker_state(stack: Stack, repo_root: Path, integration: str) -> Reading:
    """`landed`, `dropped` or `live` for the blocker of `stack`, read from git."""
    root = Path(repo_root)
    target = _rev(root, f"refs/remotes/origin/{integration}")
    if target is not None and _is_ancestor(root, stack.head, target):
        return Reading("landed", target, f"#{stack.blocker} landed: its head is on origin/{integration}")
    tip = _rev(root, f"refs/heads/{stack.branch}") or _remote_tip(root, stack.branch)
    if tip is None:
        return Reading("dropped", None, f"#{stack.blocker} was dropped: branch {stack.branch} is absent locally and on origin")
    if not _is_ancestor(root, stack.head, tip):
        return Reading("dropped", None, f"#{stack.blocker} was dropped: branch {stack.branch} was reset, its tip {tip[:12]} "
                       f"no longer holds the head {stack.head[:12]} the dependent started from")
    return Reading("live", tip, f"#{stack.blocker} is live at {tip[:12]}")
