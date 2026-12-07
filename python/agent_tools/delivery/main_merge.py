"""`main_merge`: five readings of a branch's merge with the integration branch (issue 2368); none changes a worktree, the
index, HEAD or a branch. Only `issue_setup` imports it, so the engine package never holds it.

`conflicted(path, ours, theirs)` is the list of paths a merge of the commit `theirs` into the commit `ours` would leave
conflicted, read by `git merge-tree --write-tree --name-only --no-messages -z`, which touches neither the index nor the
tree: exit 0 is `[]`, exit 1 names the paths after the result's tree id, in git's order, and any other exit is a
`MergeError`.

`intent(path, base, tip, files)` is, for each of `files` in that order, the pull requests that changed the file on the first
parent line of `base..tip`, newest first: `{"file": f, "pulls": [{"number": int | None, "commit": sha, "title": str}]}`. A
commit is listed when `git diff --name-only --no-renames <c>^1 <c>` names the file, so a pull request merged with a merge
commit is the merge commit (its first-parent diff is the whole pull request) and a squash is the one commit. The number is
read from `Merge pull request #<n> from ...` (the title is the first non-empty line of the body, else the subject) or from a
subject ending ` (#<n>)` (the title is the subject); a commit with neither has number None and its subject as the title. The
log is read with `-z` and NUL between fields, a byte no commit message holds, and the body is cut at `\n` only, so a message
holding the record separator bytes (0x1e, 0x1f) is read whole.

`stages(path, ours, theirs)` is, for each path the merge would leave conflicted, the blob git put at stage 2 (`ours`) and at
stage 3 (`theirs`), None where a side has none: the conflict's own stages, so a file one side renamed is compared by what each
side held before the merge.

`held_resolution(path, head, tip, passed)` is the first parent of the oldest first-parent merge of `head` that took part of
`tip` and settled a conflict (a fresh merge of its parents conflicts or has another tree), among the merges after the newest
head of `passed` that `head` holds (else after the merge base of `head` and `tip`), else None: a resolution no review may
be skipped for, however many merges lie on top of it (issue 2368).

`one_sided(path, merge_commit)` is `(file, side)` for each file the merge of `merge_commit`'s parents, or of any later
first-parent merge on `HEAD` (a merge made on top of a resolution the review must read too), conflicts in
(`stages(M^1, M^2)`, so a both-sides edit git merged cleanly is never judged) whose blob at `HEAD` equals the stage-2 blob
(side `"first"`, the branch's whole version) or the stage-3 blob (side `"second"`, the integration branch's whole version)
while the two differ. A side with no blob compares as absent. HEAD is read, not the merge commit, so a fix committed on top
that restores the other side's change makes the file kept."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

from agent_tools.delivery import fail_proof as proof

MERGE_SUBJECT = re.compile(r"^Merge pull request #(\d+) from ")
SQUASH_SUBJECT = re.compile(r" \(#(\d+)\)$")


class MergeError(Exception):
    """A git reading that failed; the text is the detail."""


def _git(path: Path, *args: str, check: bool = True):
    try:
        done = proof.git(path, *args, check=False)
    except proof.ProofError as error:
        raise MergeError(str(error)) from None
    if check and done.returncode != 0:
        raise MergeError(f"git {args[0]}: {done.stderr.strip() or done.returncode}")
    return done


def conflicted(path: Path, ours: str, theirs: str) -> list[str]:
    done = _git(path, "merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", ours, theirs, check=False)
    if done.returncode == 0:
        return []
    if done.returncode != 1:
        raise MergeError(f"git merge-tree: {done.stderr.strip() or done.returncode}")
    return [name for name in done.stdout.split("\0")[1:] if name]


def stages(path: Path, ours: str, theirs: str) -> dict[str, tuple[str | None, str | None]]:
    """For each path a merge of `theirs` into `ours` would leave conflicted, in git's order, the blob git put at stage 2
    (`ours`' side) and at stage 3 (`theirs`' side), None where a side has none. They are the conflict's own stages, so a
    file one side renamed is compared by the content each side had before the merge, whatever it was called there."""
    done = _git(path, "merge-tree", "--write-tree", "--no-messages", "-z", ours, theirs, check=False)
    if done.returncode == 0:
        return {}
    if done.returncode != 1:
        raise MergeError(f"git merge-tree: {done.stderr.strip() or done.returncode}")
    found: dict[str, list[str | None]] = {}
    for entry in done.stdout.split("\0")[1:]:
        info, _, name = entry.partition("\t")
        fields = info.split(" ")
        if name and len(fields) == 3 and fields[2] in ("2", "3"):
            found.setdefault(name, [None, None])[int(fields[2]) - 2] = fields[1]
        elif name and len(fields) == 3:
            found.setdefault(name, [None, None])
    return {name: (blobs[0], blobs[1]) for name, blobs in found.items()}


def _pull(commit: str, subject: str, body: str) -> dict:
    merged = MERGE_SUBJECT.match(subject)
    if merged:
        title = next((line.strip() for line in body.split("\n") if line.strip()), subject)
        return {"number": int(merged.group(1)), "commit": commit, "title": title}
    squashed = SQUASH_SUBJECT.search(subject)
    return {"number": int(squashed.group(1)) if squashed else None, "commit": commit, "title": subject}


def _commits(path: Path, base: str, tip: str) -> list[tuple[str, str, str]]:
    """`(sha, subject, body)` of each first-parent commit of `base..tip`, newest first. Git separates the fields and the
    records by NUL (`-z`), a byte a commit message cannot hold, so no byte of a message splits a record."""
    out = _git(path, "log", "--first-parent", "-z", "--format=%H%x00%s%x00%b", f"{base}..{tip}").stdout.split("\0")
    if len(out) % 3 == 1:  # the terminator after the last record
        out.pop()
    return [(out[i], out[i + 1], out[i + 2]) for i in range(0, len(out) - len(out) % 3, 3)]


def intent(path: Path, base: str, tip: str, files: list[str]) -> list[dict]:
    pulls: dict[str, list[dict]] = {name: [] for name in files}
    for commit, subject, body in _commits(path, base, tip):
        touched = _git(path, "diff", "--name-only", "--no-renames", "-z", f"{commit}^1", commit).stdout.split("\0")
        for name in files:
            if name in touched:
                pulls[name].append(_pull(commit, subject, body))
    return [{"file": name, "pulls": pulls[name]} for name in files]


def _under_review(path: Path, head: str, tip: str, passed: Sequence[str]) -> list[str]:
    """The first-parent merges of `head`, oldest first, that took part of `tip` (the second parent is in `tip`), after the
    newest of `passed` that `head` holds, else after the merge base of `head` and `tip`: the merges no review has passed."""
    base = next((sha for sha in passed
                 if _git(path, "merge-base", "--is-ancestor", sha, head, check=False).returncode == 0), "")
    if not base:
        base = _git(path, "merge-base", head, tip, check=False).stdout.strip()
    span = f"{base}..{head}" if base else head
    merges = _git(path, "rev-list", "--first-parent", "--min-parents=2", "--reverse", span).stdout.split()
    return [merge for merge in merges
            if _git(path, "merge-base", "--is-ancestor", f"{merge}^2", tip, check=False).returncode == 0]


def _plain(path: Path, merge: str) -> bool:
    """Whether a fresh merge of `merge`'s parents has `merge`'s tree: no conflict was settled by hand."""
    done = _git(path, "merge-tree", "--write-tree", f"{merge}^1", f"{merge}^2", check=False)
    if done.returncode not in (0, 1):
        raise MergeError(f"git merge-tree: {done.stderr.strip() or done.returncode}")
    tree = _git(path, "rev-parse", f"{merge}^{{tree}}").stdout.strip()
    return done.returncode == 0 and done.stdout.split("\n")[0].strip() == tree


def held_resolution(path: Path, head: str, tip: str, passed: Sequence[str] = ()) -> str | None:
    """The first parent of the oldest merge of `tip`'s history into `head` that is not a plain merge (a fresh merge of its
    parents conflicts, or has another tree than the commit) among the merges no review has passed, else None. Such a merge
    settled a conflict by hand, so its resolution is one a review must read, whatever has moved on main since, and so is
    every merge made after it, whatever its shape: the first parent is the commit `landing merge-of --since` reads the
    merges from. A review has passed the merges up to the newest of `passed` (heads, newest first, as the run records them
    in `land_tally.passed_merge_heads`) that `head` holds; with none that `head` holds, every merge after the merge base
    of `head` and `tip` is under review."""
    for merge in _under_review(path, head, tip, passed):
        if not _plain(path, merge):
            return _git(path, "rev-parse", f"{merge}^1").stdout.strip()
    return None


def _blob(path: Path, revision: str, name: str) -> str | None:
    done = _git(path, "rev-parse", "--verify", "--quiet", f"{revision}:{name}", check=False)
    return done.stdout.strip() if done.returncode == 0 else None


def _later_merges(path: Path, merge_commit: str) -> list[str]:
    """`merge_commit` and each first-parent merge after it on `HEAD`, oldest first."""
    later = _git(path, "rev-list", "--first-parent", "--min-parents=2", "--reverse", f"{merge_commit}^1..HEAD",
                 check=False).stdout.split()
    return later if merge_commit in later else [merge_commit, *later]


def one_sided(path: Path, merge_commit: str) -> list[tuple[str, str]]:
    for parent in (f"{merge_commit}^1", f"{merge_commit}^2"):
        _git(path, "rev-parse", "--verify", "--quiet", f"{parent}^{{commit}}")
    sides: dict[str, str] = {}
    for merge in _later_merges(path, merge_commit):  # a merge made on top of a held resolution is read with it
        for name, (ours, theirs) in stages(path, f"{merge}^1", f"{merge}^2").items():
            kept = _blob(path, "HEAD", name)
            if ours == theirs or name in sides:
                continue
            if kept == ours:
                sides[name] = "first"
            elif kept == theirs:
                sides[name] = "second"
    return list(sides.items())
