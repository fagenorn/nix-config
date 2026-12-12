"""The readings of a stacked issue's blocker (issue 2176, split out of `stacked_branch` by issue 2725).

`stacked_branch` holds the `Stack` record and `built`; this module reads the blocker it names from git. Only `issue_setup`
uses it (ADR-delivery-040). A failure is a `stacked_branch.StackError`.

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

import time
from dataclasses import dataclass
from pathlib import Path

from agent_tools.delivery import issue_branch, stacked_branch


@dataclass(frozen=True)
class Reading:
    state: str
    tip: str | None
    detail: str


def _is_ancestor(root: Path, ancestor: str, descendant: str) -> bool:
    done = stacked_branch._git(root, "merge-base", "--is-ancestor", ancestor, descendant)
    if done.returncode not in (0, 1):
        raise stacked_branch.StackError(f"git merge-base failed: {done.stderr.strip()}")
    return done.returncode == 0


def _remote_tip(root: Path, branch: str) -> str | None:
    """The commit origin's branch `branch` is at now, None when origin has no such branch.

    Origin is asked: the remote-tracking ref a fetch without pruning leaves behind is no proof that the branch exists. A
    tip this repository does not hold yet is fetched (once more when that fetch lost a race for a tracking ref to a
    concurrent fetch, as `issue_branch.fetch_origin` does); an origin that cannot be asked is a
    `stacked_branch.StackError`."""
    done = stacked_branch._git(root, "ls-remote", "--exit-code", "--heads", "origin", f"refs/heads/{branch}")
    if done.returncode == 2:
        return None
    first = done.stdout.split()
    if done.returncode != 0 or not first or not stacked_branch.HEAD_RE.fullmatch(first[0]):
        raise stacked_branch.StackError(f"git ls-remote failed: {done.stderr.strip()}")
    if stacked_branch._rev(root, f"{first[0]}^{{commit}}") is None:
        fetched = stacked_branch._git(root, "fetch", "origin", f"refs/heads/{branch}")
        if fetched.returncode != 0 and issue_branch.lost_race(fetched.stderr):
            time.sleep(issue_branch.FETCH_RETRY_PAUSE)  # lost a race for the tracking ref to the blocker run's own fetch
            fetched = stacked_branch._git(root, "fetch", "origin", f"refs/heads/{branch}")
        if fetched.returncode != 0:
            raise stacked_branch.StackError(f"git fetch failed: {fetched.stderr.strip()}")
    return first[0]


def own_base(stack: stacked_branch.Stack, repo_root: Path, integration: str) -> str:
    """The revision the stacked run's own work is measured from (see the module docstring)."""
    try:
        tip = blocker_state(stack, repo_root, integration).tip
    except stacked_branch.StackError:
        return stack.head
    return stack.head if tip is None else tip


def blocker_state(stack: stacked_branch.Stack, repo_root: Path, integration: str) -> Reading:
    """`landed`, `dropped` or `live` for the blocker of `stack`, read from git."""
    root = Path(repo_root)
    target = stacked_branch._rev(root, f"refs/remotes/origin/{integration}")
    if target is not None and _is_ancestor(root, stack.head, target):
        return Reading("landed", target, f"#{stack.blocker} landed: its head is on origin/{integration}")
    tip = stacked_branch._rev(root, f"refs/heads/{stack.branch}") or _remote_tip(root, stack.branch)
    if tip is None:
        return Reading("dropped", None, f"#{stack.blocker} was dropped: branch {stack.branch} is absent locally and on origin")
    if not _is_ancestor(root, stack.head, tip):
        return Reading("dropped", None, f"#{stack.blocker} was dropped: branch {stack.branch} was reset, its tip {tip[:12]} "
                       f"no longer holds the head {stack.head[:12]} the dependent started from")
    return Reading("live", tip, f"#{stack.blocker} is live at {tip[:12]}")
