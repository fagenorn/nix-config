"""The engine's save of a session cut at its bound (ADR-delivery-032).

`save(worktree, ...)` reads `git status --porcelain` in a worktree the engine has confirmed. When the tree is dirty in
paths that are not ignored, it stages everything that is not ignored and commits it with `--no-verify` on the worktree's
own branch, under the subject `unfinished: <step> visit <n> cut at <bound> (run <id>)`, and returns the new commit's sha.
A clean tree, or one that changed only ignored paths, has nothing to stage: it returns None and makes no commit. A git
step that fails raises `SaveFailed`, whose message names the worktree and git's own error; the edits stay where they are,
with no reset, no stash and no checkout. The commit uses the host's git configuration, signing included.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping

from agent_tools.delivery import engine_session

GIT_SECONDS = 120


class SaveFailed(Exception):
    """A git step of the save failed; the worktree's edits are as the session left them."""


def subject(step: str, visit: int, bound: str, run: str) -> str:
    return f"unfinished: {step} visit {visit} cut at {bound} (run {run})"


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


def save(worktree: str, *, step: str, visit: int, bound: str, run: str) -> str | None:
    """Commit the worktree's loose, not ignored edits as an `unfinished:` commit; its sha, or None when none."""
    environ = {key: value for key, value in os.environ.items() if key not in engine_session.REPOSITORY_ENV}
    if not _git(worktree, environ, "status", "--porcelain").strip():
        return None
    _git(worktree, environ, "add", "--all")
    if not _git(worktree, environ, "diff", "--cached", "--name-only").strip():
        return None
    _git(worktree, environ, "commit", "--quiet", "--no-verify", "-m", subject(step, visit, bound, run))
    return _git(worktree, environ, "rev-parse", "HEAD").strip()
