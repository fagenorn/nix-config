"""The judge of a re-review brief: can it be filled from what git holds (issue 2294)?

`branch_head(worktree, branch)` reads the local head of `refs/heads/<branch>` (a full sha) for the step that runs before
a fix starts: the fix's true starting point, which can be ahead of `origin/<branch>` (the review group's checks can
commit after the publish push). A worktree that is not a repository, or a branch with no such ref, raises `Unreadable`.

`judge(worktree, branch, began_from, start_head, commit, notes, reviewed_head="")` reads the three values a fix reported
(the head it began from, the commit it ended at and its notes) against the head the engine recorded before the fix
(`began_from`) and the worktree's git, and returns one of three results, each a dict with a `verdict`. A `began_from`
that is not a string or is blank means no head was recorded (its route's mark step did not run before the fix): the
range then starts at the start head the fix reported, and the `diff` and `detail` of a `filled` or `empty` result begin
with `UNMARKED_RANGE`, which says that the range leaves out any commit an earlier attempt made before that start head.
When that start head names no commit, the range starts at `reviewed_head` (the head the review's checks ran on) when it
names one, and the `diff` and `detail` begin with `REVIEWED_RANGE` instead; the start comparison is then skipped.

- `filled`: `{verdict, diff: "git diff <S>..<C>", start_head: S, commit: C, detail}`, S and C being the full shas as
  resolved, S different from C.
- `empty`: `{verdict, diff: "no diff: the fix committed nothing, and its start head and its commit are both <C>, the
  branch's live head", start_head: C, commit: C, detail}`: the deliberate empty fix, S equal to C.
- `unfillable`: `{verdict, named: [{finding, restates}, ...], detail}` with `detail` "The re-review brief cannot be
  filled: " then each `<finding>: <restates>` joined by "; ". The causes, named in the order mark or start, end, notes:
  - no recorded `began_from`, a start that names no commit and no `reviewed_head` that names one: the missing head is named (`MARK`, restating
    `UNMARKED`) in place of a start entry, and the end's comparison with `began_from` is skipped;
  - an end that is the live head's short sha filled out with zeros (at least 7 digits, then only zeros) names the live
    head the engine read, and the result carries that head; a zero-filled prefix of any other commit names no commit;
  - a start or an end that names no commit: it resolves only when it is a string of 40 lowercase hex digits that
    `git rev-parse --verify --quiet <value>^{commit}` prints back (a short sha or an invented tail never resolves); the
    value is shown cut to its first 80 characters, or as `a blank value` when it is not a non-blank string;
  - a resolved start that is neither `began_from`, the head the fix began from, nor a commit between it and the end
    (one `began_from` is an ancestor of and, when the end resolved, an ancestor of or equal to the end): a fix a
    continue re-entered begins on the commits its earlier attempt made (issue 2313), and the range still starts at
    `began_from`, so it covers every attempt's commits. A start equal to the end is accepted: a continued attempt that
    committed nothing reports exactly that, and the range is `began_from`'s whatever start was reported;
  - a resolved end that is not `refs/heads/<branch>`, the branch's live head (so a same-commit range on a branch that
    moved is refused too), unless the live head follows the end on the branch's first-parent line through merge commits
    alone (the fail proof's sync merges the integration branch in after the fix; such a range is filled or empty over
    the reported end, the detail naming the live head), or one that does not descend from `began_from` (a branch rewound or rewritten during the
    fix); the comparisons are skipped for an end that did not resolve;
  - notes for which `is_placeholder` holds: not a string, blank, or text made only of placeholder words (case-folded)
    and angle-bracket or double-brace templates. Prose that only mentions such a word is not a placeholder.

The judge only reads git: no fetch and no ref change. A worktree that is not a repository, a branch with no
`refs/heads/<branch>` in it, or a non-blank `began_from` that names no commit raises `Unreadable`.
"""

from __future__ import annotations

import os
import re
import subprocess

from agent_tools.delivery.engine_session import REPOSITORY_ENV

MARK = "the head the fix began from"
START = "the diff range's start"
END = "the diff range's end"
NOTES = "the implementer notes"
PLACEHOLDER_TEXT = "blank or placeholder text"
UNMARKED = ("no recorded head (the route's mark step did not run before this fix, and neither the fix's start head "
            "nor the head the review's checks ran on names a commit)")
UNMARKED_RANGE = ("No head was recorded before the fix (its route's mark step did not run), so the range starts at the "
                  "start head the fix reported and leaves out any commit an earlier attempt made before it. ")
REVIEWED_RANGE = ("No head was recorded before the fix (its route's mark step did not run) and the fix reported no "
                  "start head that names a commit, so the range starts at the head the review's checks ran on. ")

GIT_SECONDS = 60
SHA = re.compile(r"[0-9a-f]{40}")
SHOWN = 80
ABBREVIATION = 7
PLACEHOLDER_WORDS = frozenset({"placeholder", "tbd", "todo", "fixme", "xxx", "n/a", "...", "…"})
TEMPLATE = re.compile(r"<[^<>]*>|\{\{[^{}]*\}\}")


class Unreadable(Exception):
    """The worktree, `refs/heads/<branch>` in it, or the head the fix began from could not be read."""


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
    """Whether `notes` is no real text: not a string, blank, or only placeholder words and templates."""
    if not isinstance(notes, str):
        return True
    words = TEMPLATE.sub(" ", notes).split()
    return all(word.casefold() in PLACEHOLDER_WORDS for word in words)


def _shown(value: object) -> str:
    return value[:SHOWN] if isinstance(value, str) and value.strip() else "a blank value"


def _resolve(worktree: str, value: object) -> str | None:
    if not isinstance(value, str) or not SHA.fullmatch(value):
        return None
    return value if _rev(worktree, f"{value}^{{commit}}") == value else None


def abbreviates(value: object, live: str) -> bool:
    """Whether `value` is 40 lowercase hex digits that are the branch's live head cut to a prefix of at least
    `ABBREVIATION` digits and filled out with zeros: the short sha an agent that has only that in view types (issue
    2470). It only recognises the live head the engine read; no value is padded or truncated into a revision."""
    if not isinstance(value, str) or not SHA.fullmatch(value):
        return False
    shared = next((i for i, (a, b) in enumerate(zip(value, live)) if a != b), min(len(value), len(live)))
    return shared >= ABBREVIATION and set(value[shared:]) <= {"0"}  # the head's own zeros belong to the prefix


def _live(worktree: str, branch: str) -> str:
    git_dir = _git(worktree, "rev-parse", "--git-dir")
    if git_dir.returncode != 0:
        raise Unreadable((git_dir.stderr or git_dir.stdout).strip() or f"{worktree!r} is not a repository")
    live = _rev(worktree, f"refs/heads/{branch}")
    if live is None:
        raise Unreadable(f"{worktree!r} has no branch {branch} (refs/heads/{branch})")
    return live


def branch_head(worktree: str, branch: str) -> dict:
    """`{verdict: "read", began_from: <the full sha of refs/heads/<branch>>}`."""
    return {"verdict": "read", "began_from": _live(worktree, branch)}


def _descends(worktree: str, ancestor: str, commit: str) -> bool:
    done = _git(worktree, "merge-base", "--is-ancestor", ancestor, commit)
    if done.returncode not in (0, 1):
        raise Unreadable((done.stderr or done.stdout).strip() or f"git merge-base failed in {worktree!r}")
    return done.returncode == 0


def _merged_after(worktree: str, end: str, live: str) -> bool:
    """Whether `live` follows `end` on the branch's first-parent line through merge commits alone: what the proof's
    sync leaves when it merges the integration branch in after the fix (a commit of the fix's own after `end` is not)."""
    done = _git(worktree, "rev-list", "--first-parent", "--parents", f"{end}..{live}")
    if done.returncode != 0:
        raise Unreadable((done.stderr or done.stdout).strip() or f"git rev-list failed in {worktree!r}")
    rows = [line.split() for line in done.stdout.splitlines() if line.strip()]
    return bool(rows) and all(len(row) >= 3 for row in rows) and rows[-1][1] == end


def judge(worktree: str, branch: str, began_from: object, start_head: object, commit: object, notes: object,
          reviewed_head: object = "") -> dict:
    """The verdict on a brief of `start_head`, `commit` and `notes` for `branch` in `worktree`, the fix having begun
    from `began_from` (`reviewed_head`, the head the review's checks ran on, stands in for a start that names no commit
    when `began_from` is blank)."""
    live = _live(worktree, branch)
    unmarked = not isinstance(began_from, str) or not began_from.strip()
    start = _resolve(worktree, start_head)
    began = start if unmarked else _resolve(worktree, began_from)
    reviewed = unmarked and began is None
    if reviewed:
        began = _resolve(worktree, reviewed_head)
        reviewed = began is not None
    if began is None and not unmarked:
        raise Unreadable(f"the head the fix began from ({_shown(began_from)}) names no commit in {worktree!r}")

    end = _resolve(worktree, commit)
    if end is None and abbreviates(commit, live):
        end = live
    named: list[dict] = []
    if began is None:
        named.append({"finding": MARK, "restates": UNMARKED})
    elif reviewed:
        pass  # the range starts at the reviewed head: the fix reported no start that names a commit
    elif start is None:
        named.append({"finding": START, "restates": f"a revision that names no commit ({_shown(start_head)})"})
    elif start != began and (not _descends(worktree, began, start)
                             or (end is not None and not _descends(worktree, start, end))):
        named.append({"finding": START, "restates": f"a commit the fix did not begin from ({start}; "
                                                    f"it began from {began})"})
    if end is None:
        named.append({"finding": END, "restates": f"a revision that names no commit ({_shown(commit)})"})
    elif end != live and not _merged_after(worktree, end, live):
        named.append({"finding": END, "restates": f"a commit that is not the branch's live head ({end}; "
                                                  f"{branch} is at {live})"})
    elif began is not None and not _descends(worktree, began, end):
        named.append({"finding": END, "restates": f"a commit that does not descend from the head the fix began "
                                                  f"from ({end}; it began from {began})"})
    if is_placeholder(notes):
        named.append({"finding": NOTES, "restates": PLACEHOLDER_TEXT})
    if named:
        detail = "The re-review brief cannot be filled: " + "; ".join(
            f"{entry['finding']}: {entry['restates']}" for entry in named)
        return {"verdict": "unfillable", "named": named, "detail": detail}
    lead = REVIEWED_RANGE if reviewed else UNMARKED_RANGE if unmarked else ""
    if end != live:
        synced = f"{branch} has since moved to {live} by merges alone"
        if began == end:
            return {"verdict": "empty", "start_head": end, "commit": end,
                    "diff": lead + f"no diff: the fix committed nothing, and its start head and its commit are both {end}",
                    "detail": lead + f"The fix committed nothing: its start head and its commit are both {end} ({synced})."}
        return {"verdict": "filled", "start_head": began, "commit": end, "diff": lead + f"git diff {began}..{end}",
                "detail": lead + f"The fix ran from {began} to {end} ({synced})."}
    if began == end:
        return {"verdict": "empty", "start_head": end, "commit": end,
                "diff": lead + f"no diff: the fix committed nothing, and its start head and its commit are both {end}, "
                               f"the branch's live head",
                "detail": lead + f"The fix committed nothing: its start head and its commit are both {end}, "
                                 f"the live head of {branch}."}
    return {"verdict": "filled", "start_head": began, "commit": end, "diff": lead + f"git diff {began}..{end}",
            "detail": lead + f"The fix ran from {began} to {end}, the live head of {branch}."}
