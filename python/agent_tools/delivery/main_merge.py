"""`main_merge`: three readings of a branch's merge with the integration branch (issue 2368); none changes a worktree, the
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
subject ending ` (#<n>)` (the title is the subject); a commit with neither has number None and its subject as the title.

`one_sided(path, merge_commit)` is `(file, side)` for each file the merge of `merge_commit`'s parents conflicts in
(`conflicted(M^1, M^2)`, so a both-sides edit git merged cleanly is never judged) whose blob at `HEAD` equals the blob at
`M^1` (side `"first"`, the branch's whole version) or at `M^2` (side `"second"`, the integration branch's whole version)
while the two parents' blobs differ. A path absent at a commit compares as absent. HEAD is read, not the merge commit, so a
fix committed on top that restores the other side's change makes the file kept."""

from __future__ import annotations

import re
from pathlib import Path

from agent_tools.delivery import fail_proof as proof

MERGE_SUBJECT = re.compile(r"^Merge pull request #(\d+) from ")
SQUASH_SUBJECT = re.compile(r" \(#(\d+)\)$")
FIELD = "\x1f"
RECORD = "\x1e"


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


def _pull(commit: str, subject: str, body: str) -> dict:
    merged = MERGE_SUBJECT.match(subject)
    if merged:
        title = next((line.strip() for line in body.splitlines() if line.strip()), subject)
        return {"number": int(merged.group(1)), "commit": commit, "title": title}
    squashed = SQUASH_SUBJECT.search(subject)
    return {"number": int(squashed.group(1)) if squashed else None, "commit": commit, "title": subject}


def intent(path: Path, base: str, tip: str, files: list[str]) -> list[dict]:
    listed = _git(path, "log", "--first-parent", f"--format={RECORD}%H{FIELD}%s{FIELD}%b", f"{base}..{tip}").stdout
    pulls: dict[str, list[dict]] = {name: [] for name in files}
    for record in listed.split(RECORD)[1:]:
        commit, subject, body = record.split(FIELD, 2)
        touched = _git(path, "diff", "--name-only", "--no-renames", "-z", f"{commit}^1", commit).stdout.split("\0")
        for name in files:
            if name in touched:
                pulls[name].append(_pull(commit, subject, body))
    return [{"file": name, "pulls": pulls[name]} for name in files]


def _blob(path: Path, revision: str, name: str) -> str | None:
    done = _git(path, "rev-parse", "--verify", "--quiet", f"{revision}:{name}", check=False)
    return done.stdout.strip() if done.returncode == 0 else None


def one_sided(path: Path, merge_commit: str) -> list[tuple[str, str]]:
    first, second = f"{merge_commit}^1", f"{merge_commit}^2"
    for parent in (first, second):
        _git(path, "rev-parse", "--verify", "--quiet", f"{parent}^{{commit}}")
    sides: list[tuple[str, str]] = []
    for name in conflicted(path, first, second):
        ours, theirs, kept = _blob(path, first, name), _blob(path, second, name), _blob(path, "HEAD", name)
        if ours == theirs:
            continue
        if kept == ours:
            sides.append((name, "first"))
        elif kept == theirs:
            sides.append((name, "second"))
    return sides
