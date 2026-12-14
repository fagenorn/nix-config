"""The engine's save of a session cut at an ending (ADR-delivery-032).

`save(worktree, ...)` reads `git status --porcelain --untracked-files=all --ignore-submodules=none` in a worktree the
engine has confirmed (whatever the repository's own status configuration hides). When the tree is dirty in paths that are
not ignored, it stages everything that is not ignored and commits it with `--no-verify` on the worktree's own branch, under
the subject `unfinished: <step> visit <n> cut at <ending> (run <id>)`, and returns the new commit's sha. A clean tree, one
that changed only ignored paths, or one with unmerged paths (a merge left unresolved, its conflict markers kept) has nothing
to stage: it returns None and makes no commit. A git step that fails raises `SaveFailed`, whose message names the worktree
and git's own error; the edits stay where they are, with no reset, no stash and no checkout. So does a tree that is still
dirty once the save is done (an edit inside a submodule, which `git add` cannot stage in the parent): the message names the
worktree and the paths left. The commit uses the host's git configuration, signing included.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path

from agent_tools.delivery import engine_ledger, engine_session, engine_stop

GIT_SECONDS = 120


class SaveFailed(Exception):
    """A git step of the save failed; the worktree's edits are as the session left them."""


def subject(step: str, visit: int, ending: str, run: str) -> str:
    return f"unfinished: {step} visit {visit} cut at {ending} (run {run})"


def _git(worktree: str, environ: Mapping[str, str], *args: str) -> str:
    try:
        done = subprocess.run(["git", "-C", worktree, *args], env=dict(environ), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=GIT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        raise SaveFailed(f"saving the cut session's work in the worktree {worktree!r} failed: git {args[0]}: "
                         f"{error}") from error
    if done.returncode != 0:
        reason = (done.stderr or done.stdout).strip()
        raise SaveFailed(f"saving the cut session's work in the worktree {worktree!r} failed: git {args[0]} "
                         f"exited {done.returncode}: {reason}")
    return done.stdout


STATUS = ("status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none")


def _residue(worktree: str, environ: Mapping[str, str]) -> None:
    left = _git(worktree, environ, *STATUS).strip()
    if left:
        raise SaveFailed(f"saving the cut session's work in the worktree {worktree!r} left edits git cannot commit "
                         f"there (an edit inside a submodule, for example), which stay as they are:\n{left}")


def save(worktree: str, *, step: str, visit: int, ending: str, run: str) -> str | None:
    """Commit the worktree's loose, not ignored edits as an `unfinished:` commit; its sha, or None when none."""
    environ = {key: value for key, value in os.environ.items() if key not in engine_session.REPOSITORY_ENV}
    if not _git(worktree, environ, *STATUS).strip() or _git(worktree, environ, "diff", "--name-only", "--diff-filter=U").strip():
        return None  # nothing loose, or paths left unmerged: staging them would commit their conflict markers
    _git(worktree, environ, "add", "--all")
    if not _git(worktree, environ, "diff", "--cached", "--name-only").strip():
        _residue(worktree, environ)
        return None
    _git(worktree, environ, "commit", "--quiet", "--no-verify", "-m", subject(step, visit, ending, run))
    _residue(worktree, environ)
    return _git(worktree, environ, "rev-parse", "HEAD").strip()


def ending(stop: str | None, bound: str | None, no_reply: bool, replied: bool) -> str | None:
    """The word a round's loose edits are saved under, None for a done round (`replied`, no stop, no bound).

    A returned stop's `end` (`quota-wait`, `tool-denied`) wins, then the bound (over no reply), then `no-reply`, else
    `error-exit` (no structured reply)."""
    return stop or bound or ("no-reply" if no_reply else None if replied else "error-exit")


def began(run_dir: Path, step: str, visit: int) -> bool:
    """Whether the ledger holds a `process_started` of the visit: a session ran in it, an earlier attempt included."""
    events = engine_ledger.replay(Path(run_dir) / "events.jsonl")
    return any(e["event"] == "process_started" and (e["step"], e["visit"]) == (step, visit) for e in events)


def record(step: Mapping, worktree: Callable[[], str] | None, cut: tuple[str, int, str | None, Path],
           fault: type[Exception]) -> dict[str, str]:
    """The `{"saved": <sha>}` member of a cut step's stored result, `{}` when nothing was saved.

    A step is saved only when it `mutates` and names a worktree (`worktree` is then the callable that confirms and
    returns the worktree's path, called here and no sooner, else None), its `ending` is a word (None for a done round)
    and a session began in the visit (`began`): edits no session of the visit could have made are never committed.
    `cut` is the step's (name, visit, ending, run directory). A failed save raises `fault(message)`."""
    name, visit, ending, run_dir = cut
    if worktree is None or step.get("mutates") is not True or ending is None or not began(run_dir, name, visit):
        return {}
    try:
        sha = save(worktree(), step=name, visit=visit, ending=ending, run=run_dir.name)
    except SaveFailed as error:
        raise fault(str(error)) from error
    return {"saved": sha} if sha else {}


@contextlib.contextmanager
def on_stop(step: Mapping, worktree: Callable[[], str] | None, visit_of: tuple[str, int, Path],
            fault: type[Exception]) -> Iterator[None]:
    """Run the block; when a pause or stop (`engine_stop.Stopped`) ends it, `record` the visit's edits under
    `stopped-by-request` first (its process group has ended, so nothing writes during the save), then raise it again."""
    try:
        yield
    except engine_stop.Stopped:
        name, visit, run_dir = visit_of
        record(step, worktree, (name, visit, engine_stop.STOPPED_BY_REQUEST, run_dir), fault)
        raise
