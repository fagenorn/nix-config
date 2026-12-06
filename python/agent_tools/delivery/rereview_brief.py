"""The judge of a re-review brief: can it be filled from what git holds (issue 2294)?

`judge(worktree, branch, start_head, commit, notes)` reads the three values a fix reported (the head it began from, the
commit it ended at and its notes) against the worktree's git, and returns one of three results, each a dict with a
`verdict`:

- `filled`: `{verdict, diff: "git diff <S>..<C>", start_head: S, commit: C, detail}`, S and C being the full shas as
  resolved, S different from C.
- `empty`: `{verdict, diff: "no diff: the fix committed nothing, and its start head and its commit are both <C>, the
  branch's live head", start_head: C, commit: C, detail}`: the deliberate empty fix, S equal to C.
- `unfillable`: `{verdict, named: [{finding, restates}, ...], detail}` with `detail` "The re-review brief cannot be
  filled: " then each `<finding>: <restates>` joined by "; ". The causes, named in the order start, end, notes:
  - a start or an end that names no commit: it resolves only when it is a string of 40 lowercase hex digits that
    `git rev-parse --verify --quiet <value>^{commit}` prints back (a short sha or an invented tail never resolves); the
    value is shown cut to its first 80 characters, or as `a blank value` when it is not a non-blank string;
  - a resolved start that is not `refs/remotes/origin/<branch>`, the head the fix began from (last moved by the
    publish push), or that has no such ref;
  - a resolved end that is not `refs/heads/<branch>`, the branch's live head (so a same-commit range on a branch that
    moved is refused too); the comparison is skipped for an end that did not resolve;
  - notes for which `is_placeholder` holds: not a string, blank, one of a few placeholder words (case-folded), or fully
    an angle-bracket or double-brace template. Prose that only mentions such a word is not a placeholder.

The judge only reads git: no fetch and no ref change. A worktree that is not a repository, or a branch with no
`refs/heads/<branch>` in it, raises `Unreadable`.
"""

from __future__ import annotations

import os
import re
import subprocess

from agent_tools.delivery.engine_session import REPOSITORY_ENV

START = "the diff range's start"
END = "the diff range's end"
NOTES = "the implementer notes"
PLACEHOLDER_TEXT = "blank or placeholder text"

GIT_SECONDS = 60
SHA = re.compile(r"[0-9a-f]{40}")
SHOWN = 80
PLACEHOLDER_WORDS = frozenset({"placeholder", "tbd", "todo", "fixme", "xxx", "n/a", "...", "…"})
TEMPLATE = re.compile(r"<[^<>]*>|\{\{[^{}]*\}\}")


class Unreadable(Exception):
    """The worktree, or `refs/heads/<branch>` in it, could not be read."""


def _git(worktree: str, *args: str) -> subprocess.CompletedProcess:
    environ = {key: value for key, value in os.environ.items() if key not in REPOSITORY_ENV}
    try:
        return subprocess.run(["git", "-C", worktree, *args], env=environ, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=GIT_SECONDS, check=False)
    except subprocess.TimeoutExpired:
        raise Unreadable(f"git {args[0]} in {worktree!r} timed out") from None
    except OSError as error:
        raise Unreadable(f"git {args[0]} in {worktree!r} could not run: {error}") from None


def _rev(worktree: str, ref: str) -> str | None:
    done = _git(worktree, "rev-parse", "--verify", "--quiet", ref)
    return done.stdout.strip() if done.returncode == 0 and done.stdout.strip() else None


def is_placeholder(notes: object) -> bool:
    """Whether `notes` is no real text: not a string, blank, a placeholder word, or a template."""
    if not isinstance(notes, str):
        return True
    text = notes.strip()
    if not text or text.casefold() in PLACEHOLDER_WORDS:
        return True
    return TEMPLATE.fullmatch(text) is not None


def _shown(value: object) -> str:
    return value[:SHOWN] if isinstance(value, str) and value.strip() else "a blank value"


def _resolve(worktree: str, value: object) -> str | None:
    if not isinstance(value, str) or not SHA.fullmatch(value):
        return None
    return value if _rev(worktree, f"{value}^{{commit}}") == value else None


def judge(worktree: str, branch: str, start_head: object, commit: object, notes: object) -> dict:
    """The verdict on a brief of `start_head`, `commit` and `notes` for `branch` in `worktree`."""
    git_dir = _git(worktree, "rev-parse", "--git-dir")
    if git_dir.returncode != 0:
        raise Unreadable((git_dir.stderr or git_dir.stdout).strip() or f"{worktree!r} is not a repository")
    live = _rev(worktree, f"refs/heads/{branch}")
    if live is None:
        raise Unreadable(f"{worktree!r} has no branch {branch} (refs/heads/{branch})")
    origin = _rev(worktree, f"refs/remotes/origin/{branch}")

    start = _resolve(worktree, start_head)
    end = _resolve(worktree, commit)
    named: list[dict] = []
    if start is None:
        named.append({"finding": START, "restates": f"a revision that names no commit ({_shown(start_head)})"})
    elif start != origin:
        named.append({"finding": START, "restates": f"a commit the fix did not begin from ({start}; "
                                                    f"origin/{branch} is at {origin or 'no commit'})"})
    if end is None:
        named.append({"finding": END, "restates": f"a revision that names no commit ({_shown(commit)})"})
    elif end != live:
        named.append({"finding": END, "restates": f"a commit that is not the branch's live head ({end}; "
                                                  f"{branch} is at {live})"})
    if is_placeholder(notes):
        named.append({"finding": NOTES, "restates": PLACEHOLDER_TEXT})
    if named:
        detail = "The re-review brief cannot be filled: " + "; ".join(
            f"{entry['finding']}: {entry['restates']}" for entry in named)
        return {"verdict": "unfillable", "named": named, "detail": detail}
    if start == end:
        return {"verdict": "empty", "start_head": end, "commit": end,
                "diff": f"no diff: the fix committed nothing, and its start head and its commit are both {end}, "
                        f"the branch's live head",
                "detail": f"The fix committed nothing: its start head and its commit are both {end}, the live head of {branch}."}
    return {"verdict": "filled", "start_head": start, "commit": end, "diff": f"git diff {start}..{end}",
            "detail": f"The fix ran from {start} to {end}, the live head of {branch}."}
