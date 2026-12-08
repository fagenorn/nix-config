"""`main_merge`: the readings of a branch's merge with the integration branch (issue 2368); none changes a worktree, the
index, HEAD or a branch. It imports `land_tally`, `stacked_branch`, `engine_ledger` and `fail_proof`, and no engine module
imports it, so the engine package never holds it.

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

`standing(path, reviews, head, tip, fence)` is the one rule that says whether a head may be landed with the history of the
integration branch it holds: None, or `Standing(state, merge, reason)` for the first commit the delivery's record
(`land_tally.merge_reviews`) does not clear. It judges by content, not by the shape of the history (issue 2415). A merge of
main is a walked merge `_brings` names: `_takes_main` (a parent other than the first on `tip`'s first-parent line, or the
first on it, a merge made from main's tip with the branch as its second parent, and another parent off it that does not hold
that first parent) is kept as one input, and a parent after the first that reaches a commit of the main set the first
parent does not is the other. The main set (`_main_set`) is main's history since the delivery's base: the commits reached
from `tip` that the fork point, the recorded bases (`reviews.base` and the fast-forwards of `reviews.forwarded`) and the fence
do not hold, never entering the chain, so a later sync that takes a commit cannot hide an earlier copy of it. A walked commit
that is not in the main set carries main (`_carries`) when it adds to a path every non-blank line of a hunk a main set
commit added there, when in a hunk that adds no non-blank line it removes every non-blank line of a hunk a main set commit
removed there without adding any (one shared line is no carrying), or when its change to a path is opaque (binary, mode,
blank-only, an empty file) where a main set commit's is: a squash, a cherry-pick, a rebase. What a main set merge's own
settlement wrote (`_resolution`, the diff from a fresh merge of its parents, made with the plain conflict style whatever
the user configured) counts as a main set change, and a walked merge that is no merge of main is read by its own
settlement the same way, so a lane merge that slips main's change in is `brought`; only the lines a settlement added count,
for the lines it dropped (the markers, the side it did not keep) are no removal the merge made. With a recorded base, a head that does
not hold it, or a record that names none, is `unproven`, and a chain that sits on no recorded base or fast-forward is a
rebase, so its oldest commit is `brought`; a first-parent line that never meets main's is `unproven` with or without a
record.
`refused` is a merge a review read and none of its own run accepted. The walk takes every commit `head`
reaches through any parent and stops at that line and at the ancestry of the fence revisions (a stacked run's blocker head
and the blocker tips its syncs read, `fence`) and of the first commit of `head`'s first-parent sequence (the chain) that is on
it, so a head main already holds keeps its merges in view. A commit reached only off the chain (a lane merged into the issue
branch) that brings main is `imported`: nothing clears it. A chain commit is cleared by an accepted range whose both ends are
on the chain with it between them (a range ends at the reviewed fix, so it covers nothing in a head that lacks the fix; one
whose fix is not one commit on the head its review read, as an old record or a retained procedure copy can hold, ends at
that head, but only once the fix is on the chain: a head that lacks the fix gets no credit), or
when it is a plain merge (`_plain`) the delivery's own sync recorded as made (a merge another delivery recorded is no credit;
one only a sync agent's reply named, `land_tally.Reported`, also needs the agent's sign in its subject, `_signed`); a commit
that is not a merge has no such exemption. A walked commit that is a shallow boundary has parents this repository cannot
show, so it is a `MergeError` that starts `shallow_history:`; any git failure is one too.

`judge(path, holder, ref, integration, fetch=, root=)` is the one entry that fails closed: it reads the record, fetches the
integration branch (with `fetch`), resolves `ref` and `origin/<integration>` and answers `standing`; a holder it cannot read
the record of or a history it cannot walk is never None but `Standing("unreviewed", "", <reason>)`, with the reasons of
`Standing`. `standing_named(standing, integration)` is the `named` entry of a stop that refuses the head.

`one_sided(path, merge_commit, integration)` is `(file, side)` for each file the merge of `merge_commit`'s parents, or of any
later first-parent merge on `HEAD` (a merge made on top of a resolution the review must read too), conflicts in
(`stages(M^1, M^2)`, so a both-sides edit git merged cleanly is never judged) whose blob at `HEAD` equals one parent's blob
while the two differ: side `"branch"` for the branch's whole version, `"main"` for the integration branch's. Which parent is
main's is read from `origin/<integration>`: the second for an ordinary merge, the first for a merge made from main's tip
(`_main_first`), so the side names who kept the file, never the parent order. A side with no blob compares as absent; a revision or history git cannot read is a `MergeError`, never an
absent file. HEAD is read, not the merge commit, so a fix committed on top
that restores the other side's change makes the file kept."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

from agent_tools.delivery import engine_ledger, land_tally, stacked_branch
from agent_tools.delivery import fail_proof as proof

RESOLVE_MESSAGE = "Merge the integration branch at {tip}"  # the message `prove-resolve.md` has the builder's merge carry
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


def _plain(path: Path, merge: str) -> bool:
    """Whether a fresh merge of `merge`'s parents has `merge`'s tree: no conflict was settled by hand."""
    done = _git(path, "merge-tree", "--write-tree", f"{merge}^1", f"{merge}^2", check=False)
    if done.returncode not in (0, 1):
        raise MergeError(f"git merge-tree: {done.stderr.strip() or done.returncode}")
    tree = _git(path, "rev-parse", f"{merge}^{{tree}}").stdout.strip()
    return done.returncode == 0 and done.stdout.split("\n")[0].strip() == tree


def _signed(path: Path, merge: str) -> bool:
    """Whether `merge`'s subject ends with the sign a landing sync agent's own merge writes for the head it merged into
    (`land_tally.SYNC_SIGN`, with `merge`'s first parent): a merge made outside the run, or one that replaced it, has none."""
    parent = _git(path, "rev-parse", "--verify", f"{merge}^1").stdout.strip()
    subject = _git(path, "log", "-1", "--format=%s", merge).stdout.strip()
    return subject.endswith(land_tally.SYNC_SIGN.format(head=parent))


def _own_sync(path: Path, reviews: land_tally.Reviews, merge: str) -> bool:
    """Whether `merge` is a plain merge this delivery's own sync recorded as made: a command's record is its own word, a
    sync agent's reply (`land_tally.Reported`) counts only when the merge carries the agent's sign (`_signed`)."""
    named = [made for made in reviews.made if made == merge]
    if not named or not _plain(path, merge):
        return False
    return any(not isinstance(made, land_tally.Reported) for made in named) or _signed(path, merge)


class Standing(NamedTuple):
    """What a head's history of the integration branch stands at: `state` `refused` or `unreviewed`; `merge` the commit that
    carries it (the head itself for `unproven`; "" when the record or the history could not be read); `reason` `refused`,
    `imported`, `unreviewed` (a merge of main), `brought` (a commit that carries main's history without merging it: a
    squash, a cherry-pick, a rebase), `unproven` (a head the recorded base cannot prove) or the code of a failure
    (`no_holder`, `no_run`, `ledger_unreadable`, `ledger_short`, `fetch_failed`, `git_failed`, `shallow_history`,
    `stack_unreadable`)."""

    state: str
    merge: str
    reason: str


def builders_merge(path: Path | str, tip: str) -> bool:
    """Whether the merge open in `path` is the one the builder started: its `MERGE_HEAD` is `tip` and its message opens
    with `RESOLVE_MESSAGE` for `tip`. A merge the owner began on their own is neither, so it is never taken for the builder's."""
    if not tip:
        return False
    head = _git(Path(path), "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False)
    named = _git(Path(path), "rev-parse", "--path-format=absolute", "--git-path", "MERGE_MSG").stdout.strip()
    try:
        first = Path(named).read_text(encoding="utf-8").partition("\n")[0]
    except OSError:
        return False
    return head.returncode == 0 and head.stdout.strip() == tip and first == RESOLVE_MESSAGE.format(tip=tip)


def _exit(path: Path, *args: str) -> tuple[int, str]:
    done = _git(path, *args, check=False)
    return done.returncode, done.stderr.strip()


def _lines(path: Path, *args: str) -> list[str]:
    return _git(path, *args).stdout.split()


def _shallow(path: Path) -> set[str]:
    """The commits the repository's `shallow` file marks as boundaries (their parents are not here), else none."""
    if _git(path, "rev-parse", "--is-shallow-repository").stdout.strip() != "true":
        return set()
    name = _git(path, "rev-parse", "--path-format=absolute", "--git-path", "shallow").stdout.strip()
    try:
        return set(Path(name).read_text(encoding="utf-8").split())
    except OSError as error:
        raise MergeError(f"shallow_history: the shallow file cannot be read: {error}") from None


def _walk(path: Path, head: str, tip_line: set[str],
          fences: Sequence[str]) -> tuple[list[tuple[str, list[str]]], list[str], str | None]:
    """Every commit `head` reaches outside the tip's first-parent line and the fence (D23), as `(commit, parents)` in
    git's topological order, newest first, `head`'s own first-parent sequence through them, newest first, and the cut: the
    first commit of `head`'s first-parent list on the tip's first-parent line, None when none is."""
    first = _lines(path, "rev-list", "--first-parent", head)
    cut = next((commit for commit in first if commit in tip_line), None)
    excluded = ([cut] if cut else []) + list(fences)
    rows = {}
    order = []
    for line in _git(path, "rev-list", "--topo-order", "--parents", head,
                     *(["--not", *excluded] if excluded else [])).stdout.splitlines():
        commit, *parents = line.split()
        rows[commit] = parents
        order.append(commit)
    boundary = _shallow(path)
    walked: set[str] = set()
    pending = [head]
    while pending:
        commit = pending.pop()
        if commit in walked or commit in tip_line or commit not in rows:
            continue
        if commit in boundary:
            raise MergeError(f"shallow_history: {commit} is a shallow boundary: its parents are not in this repository")
        walked.add(commit)
        pending.extend(rows[commit])
    chain = []
    commit = head
    while commit in walked:
        chain.append(commit)
        commit = rows[commit][0] if rows[commit] else ""
    return [(commit, rows[commit]) for commit in order if commit in walked], chain, cut


def _takes_main(path: Path, parents: list[str], tip_line: set[str]) -> bool:
    """Whether a commit with these parents merges main's line: a parent after the first is on it, or the first is on it (a
    merge made from main's tip, the branch as the second parent) and another parent is off it without holding that first
    parent (a parent that holds it, a lane or side branch grown from main's line, takes nothing of main's)."""
    if len(parents) < 2:
        return False
    if any(parent in tip_line for parent in parents[1:]):
        return True
    if parents[0] not in tip_line:
        return False
    for parent in parents[1:]:
        code, error = _exit(path, "merge-base", "--is-ancestor", parents[0], parent)
        if code == 1:
            return True
        if code != 0:
            raise MergeError(f"git merge-base: {error or code}")
    return False


class Section(NamedTuple):
    """One file's part of one commit's `git log -p -U0` output: `added` the non-blank lines the hunks add, `hunks` the
    non-blank lines each hunk adds (one set per hunk that adds any), `drops` the non-blank lines each hunk that adds no
    non-blank line removes (one set per such hunk that removes any), `opaque` whether the change shows no line to compare
    (a binary file, a mode change, a hunk that adds and removes only blank lines, no hunk at all)."""

    added: frozenset[str]
    hunks: tuple[frozenset[str], ...]
    drops: tuple[frozenset[str], ...]
    opaque: bool


_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


def _unquoted(text: str) -> str:
    """A path git printed C-quoted (the text between the quotes), back to the path."""
    raw = text.encode("utf-8", "surrogateescape")
    done = re.sub(rb"\\([0-7]{3}|.)", lambda found: bytes([int(found.group(1), 8)]) if len(found.group(1)) == 3
                  else bytes([_ESCAPES.get(found.group(1).decode("latin-1"), found.group(1)[0])]), raw)
    return os.fsdecode(done)


def _named(header: str) -> str:
    """The path of a `diff --git a/<p> b/<p>` header (`--no-renames` makes both sides the one path)."""
    rest = header[len("diff --git "):]
    quoted = re.match(r'"((?:[^"\\]|\\.)*)"', rest)
    return _unquoted(quoted.group(1))[2:] if quoted else rest[:(len(rest) - 1) // 2][2:]


def _section(lines: list[str]) -> Section:
    """The `Section` of the lines after one `diff --git` header, up to the next."""
    hunks: list[tuple[list[str], list[str]]] = []
    opaque = False
    for line in lines:
        if line.startswith("@@"):
            hunks.append(([], []))
        elif hunks:
            if line.startswith("+"):
                hunks[-1][0].append(line[1:])
            elif line.startswith("-"):
                hunks[-1][1].append(line[1:])
        elif line.startswith(("Binary files ", "old mode ", "new mode ")):
            opaque = True
    added: set[str] = set()
    each: list[frozenset[str]] = []
    drops: list[frozenset[str]] = []
    for adds, removes in hunks:
        wrote = [line for line in adds if line.strip()]
        taken = [line for line in removes if line.strip()]
        opaque = opaque or (not wrote and (bool(adds) or not taken))  # nothing but blank lines changed
        added.update(wrote)
        if wrote:
            each.append(frozenset(wrote))
        elif taken:
            drops.append(frozenset(taken))
    return Section(frozenset(added), tuple(each), tuple(drops), opaque or not hunks)


def _grouped(body: str) -> dict[str, Section]:
    """`{path: Section}` of the `diff --git` groups of a diff's text."""
    groups: list[tuple[str, list[str]]] = []
    for line in body.split("\n"):
        if line.startswith("diff --git "):
            groups.append((_named(line), []))
        elif groups:
            groups[-1][1].append(line)
    return {name: _section(lines) for name, lines in groups}


_DIFF = ("-U0", "--no-renames", "--no-color", "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/")


def _sections(path: Path, *args: str) -> dict[str, dict[str, Section]]:
    """`{commit: {path: Section}}` of one `git log -p -U0 --no-renames` call given `args` (the commits and options)."""
    out = _git(path, "log", "-p", "--root", *_DIFF, "--format=%x00%H", *args).stdout
    found: dict[str, dict[str, Section]] = {}
    for chunk in out.split("\0")[1:]:
        commit, _, body = chunk.partition("\n")
        found[commit.strip()] = _grouped(body)
    return found


def _resolution(path: Path, merge: str, parents: list[str], names: Sequence[str] = ()) -> dict[str, Section]:
    """What `merge` holds that a fresh merge of its parents does not, per path (the sections of the diff from that merge's
    tree, written with its conflicts in place, to `merge`'s tree; of `names` only when given): the lines a hand settlement
    wrote. A merge of more than two parents is read against its first parent. Only the lines the settlement added count
    (`added` and `hunks`, and `opaque`): the lines it dropped are the markers and the side it did not keep, which no
    commit removed. The marker tree is made with the plain conflict style (`merge.conflictStyle=merge`), so a configured
    `diff3` base section is never in it."""
    left = f"{parents[0]}^{{tree}}"
    if len(parents) == 2:
        done = _git(path, "-c", "merge.conflictStyle=merge", "merge-tree", "--write-tree", "--no-messages", *parents,
                    check=False)
        if done.returncode not in (0, 1):
            raise MergeError(f"git merge-tree: {done.stderr.strip() or done.returncode}")
        left = done.stdout.split("\n")[0].strip()
    found = _grouped(_git(path, "diff", *_DIFF, left, f"{merge}^{{tree}}",
                          *(["--", *(f":(literal){name}" for name in names)] if names else [])).stdout)
    return {name: section._replace(drops=()) for name, section in found.items()}


def _main_set(path: Path, tip: str, excluded: Sequence[str], chain: Sequence[str]) -> dict[str, list[str]]:
    """Main's history since the delivery's base (D9) as `{commit: parents}`: the commits reached by walking parents from
    `tip` over the rows of `rev-list --parents <tip> --not <excluded>`, never entering a commit of `chain`, so the branch's
    own commits that main took, and the lane commits only the chain reaches, are not main's. `excluded` is the fork point,
    the recorded bases and the fence."""
    rows = {}
    for line in _git(path, "rev-list", "--parents", tip, *(["--not", *excluded] if excluded else [])).stdout.splitlines():
        commit, *parents = line.split()
        rows[commit] = parents
    barred = set(chain)
    found: dict[str, list[str]] = {}
    pending = [tip]
    while pending:
        commit = pending.pop()
        if commit in found or commit in barred or commit not in rows:
            continue
        found[commit] = rows[commit]
        pending.extend(rows[commit])
    return found


def _brings(path: Path, parents: list[str], tip_line: set[str], main_set: Mapping[str, list[str]]) -> bool:
    """Whether a merge with these parents takes main's history: `_takes_main` names it, or a parent after the first reaches
    a commit of `main_set` the first parent does not (a branch made from main's tip, or a main commit off its first-parent
    line)."""
    if len(parents) < 2:
        return False
    if _takes_main(path, parents, tip_line):
        return True
    return bool(main_set) and any(
        any(commit in main_set for commit in _lines(path, "rev-list", parent, "--not", parents[0]))
        for parent in parents[1:])


def _carries(mine: Mapping[str, Section], mains: Mapping[str, Section]) -> bool:
    """Whether a commit whose sections are `mine` carries history of main, per path both changed: it adds every non-blank
    line of a hunk a main commit added there; in a hunk adding no non-blank line it removes every non-blank line of a hunk
    a main commit removed there without adding any; or its change is opaque where a main commit's is. One line a main
    commit also added or removed is no carrying: ordinary lines (`return None`, a closing bracket) recur in unrelated
    changes."""
    for name, section in mine.items():
        main = mains.get(name)
        if main is None:
            continue
        if (section.opaque and main.opaque) or any(hunk <= section.added for hunk in main.hunks):
            return True
        if any(drop <= own for drop in main.drops for own in section.drops):
            return True
    return False


def _carriers(path: Path, candidates: list[str], merges: Mapping[str, list[str]], tip: str, excluded: Sequence[str],
              main_set: Mapping[str, list[str]]) -> set[str]:
    """The `candidates` (walked commits with at most one parent, not main's own) and the `merges` (walked merges that are
    neither a merge of main nor main's own: what each holds that a fresh merge of its parents does not, `_resolution`)
    that `_carries` main's history. Main's sections come from one `git log` of `tip`'s history since `excluded` (never
    `--not <head>`, which would hide a main commit a later sync took too) over the paths the candidates and merges change,
    kept for the commits of `main_set`, and the hand settlements of the merges of `main_set` (the lines a conflict's
    resolution wrote belong to no other commit)."""
    mine = _sections(path, "--no-walk", *candidates) if candidates else {}
    for commit, parents in merges.items():
        mine[commit] = _resolution(path, commit, parents)
    names = sorted({name for sections in mine.values() for name in sections})
    if not names:
        return set()
    merged: dict[str, Section] = {}

    def keep(sections: Mapping[str, Section]) -> None:
        for name, section in sections.items():
            old = merged.get(name)
            merged[name] = section if old is None else Section(
                old.added | section.added, old.hunks + section.hunks, old.drops + section.drops,
                old.opaque or section.opaque)

    theirs = _sections(path, "--no-merges", "--full-history", tip, *(["--not", *excluded] if excluded else []), "--",
                       *(f":(literal){name}" for name in names))
    for commit, sections in theirs.items():
        if commit in main_set:
            keep(sections)
    for commit, parents in main_set.items():
        if len(parents) >= 2:
            keep(_resolution(path, commit, parents, names))
    if not merged:
        return set()
    return {commit for commit in [*candidates, *merges] if _carries(mine.get(commit, {}), merged)}


def standing(path: Path, reviews: land_tally.Reviews, head: str, tip: str, fence: Sequence[str] = ()) -> Standing | None:
    """The first commit of `head`'s history that carries main's history and the record does not clear, else None (D7, D16,
    D22, D23; 2415).

    A merge the record refused (`reviews.refused`) that `head` holds is `refused`. Else a first-parent line that never
    meets `tip`'s is `unproven`, and, with a recorded base (`reviews.base` not None), so is a `head` that does not hold it
    or a record that names none; a first-parent line whose first commit on `tip`'s line is on no recorded base or
    fast-forward (`reviews.forwarded`) is a rebase: the oldest commit of the chain is `brought`. The walk takes every
    commit `head` reaches through any parent, stopping at `tip`'s first-parent line and at the ancestry of the `fence`
    revisions and of the first commit of `head`'s own first-parent line on that line (the cut); a walked commit that is a
    shallow boundary is a `MergeError` whose text starts `shallow_history:`. Main's history is the main set (`_main_set`).
    A merge of main is a walked merge `_brings` names (`_takes_main`, or a parent after the first reaching a main set commit
    the first does not); any other walked commit not in the main set (a merge by its own settlement) carries main when
    `_carries` says so by the lines it changes. One off `head`'s first-parent sequence (the chain) came in through a merged branch and is
    `imported`: no range and no made record clears it. One on the chain is cleared by an accepted range that holds both
    its ends on the chain with it between them (a fix that is not one commit on the head its review read, `reviews.fixes`,
    ends its range at that head once the fix is on the chain; each review's range is read with its own head, so two
    reviews that record one fix each keep their own), or, a merge, when the delivery recorded it as its own plain sync
    merge; else
    a commit that carries main or that the rebase rule marks is `brought`, and a merge of main `unreviewed`. Raises
    `MergeError` for any git failure."""
    try:
        refused = land_tally.held_refusal(None, lambda *args: _exit(path, *args), head, merges=reviews.refused)
    except land_tally.TallyError as error:
        raise MergeError(f"{error.code}: {error.detail}") from None
    if refused:
        return Standing("refused", refused, "refused")
    tip_line = set(_lines(path, "rev-list", "--first-parent", tip))
    fences = [rev for rev in fence if rev not in tip_line]
    walked, chain, cut = _walk(path, head, tip_line, fences)
    bases: list[str] = []
    marked = None
    unproven = Standing("unreviewed", head, "unproven")
    if cut is None:
        return unproven  # a first-parent line that never meets main's has no fork point to prove its commits from
    if reviews.base is not None:
        if not reviews.base:
            return unproven
        bases = [reviews.base, *reviews.forwarded]
        code, error = _exit(path, "merge-base", "--is-ancestor", reviews.base, head)
        if code == 1:
            return unproven
        if code != 0:
            raise MergeError(f"git merge-base: {error or code}")
        for base in bases:
            code, error = _exit(path, "merge-base", "--is-ancestor", cut, base)
            if code not in (0, 1):
                raise MergeError(f"git merge-base: {error or code}")
            if code == 0:
                break
        else:
            if not chain:
                return unproven
            marked = chain[-1]
    excluded = list(dict.fromkeys([*([cut] if cut else []), *bases, *fences]))
    main_set = _main_set(path, tip, excluded, chain)
    parents_of = dict(walked)
    bearing = {commit for commit, parents in walked if _brings(path, parents, tip_line, main_set)}
    candidates = [commit for commit, parents in walked if len(parents) < 2 and commit not in main_set]
    merges = {commit: parents for commit, parents in walked if len(parents) >= 2 and commit not in main_set
              and commit not in bearing}
    carriers = _carriers(path, candidates, merges, tip, excluded, main_set) if candidates or merges else set()
    flagged = bearing | carriers
    on_chain = set(chain)
    imported = [commit for commit, _ in reversed(walked) if commit in flagged and commit not in on_chain]
    if imported:
        return Standing("unreviewed", imported[0], "imported")
    covered: set[str] = set()
    reads: dict[tuple[str, str], list[str]] = {}
    for start, fix, read in reviews.fixes:
        reads.setdefault((start, fix), []).append(read)
    for start, end in reviews.accepted:
        ends = [end]
        if end in on_chain and (start, end) in reads:
            sole = _lines(path, "rev-list", "--parents", "-n", "1", end)[1:]
            # a fix that is not one commit on the head its review read: that range stops at that head
            ends = [end if sole == [read] else read for read in reads[(start, end)]]
        for stop in ends:
            if start in on_chain and stop in on_chain:
                covered.update(chain[chain.index(stop):chain.index(start) + 1])
    for commit in reversed(chain):
        if commit in covered or (commit != marked and commit not in flagged):
            continue
        if len(parents_of[commit]) >= 2 and _own_sync(path, reviews, commit):
            continue
        return Standing("unreviewed", commit, "unreviewed" if commit in bearing and commit != marked else "brought")
    return None


def fence(holder: str | None, reviews: land_tally.Reviews, root: Path | None = None) -> list[str]:
    """`[stack.head, *reviews.blockers]` when the root run `holder` names has a `stack.json`, else `[]`: the run's own walk
    stops at the head it started from and at every blocker tip its stack syncs read (D22). The holder is `<host>/<run id>`."""
    name = holder.partition("/")[2] if holder else ""
    if "/" not in (holder or "") or name in ("", ".", "..") or "/" in name:
        return []
    try:
        stack = stacked_branch.read((engine_ledger.runs_root() if root is None else Path(root)) / name)
    except stacked_branch.StackError as error:
        raise MergeError(f"stack_unreadable: {error}") from None
    return [] if stack is None else [stack.head, *reviews.blockers]


def judge(path: Path, holder: str | None, ref: str, integration: str, *, fetch: bool = True,
          root: Path | None = None) -> Standing | None:
    """`standing` of `ref` in `path` against `origin/<integration>`, fetched first with `fetch`. It never answers None
    when it cannot read: no holder, no run, an unreadable or short record, a failed fetch, a ref or tip it cannot resolve,
    a shallow boundary and an unreadable stack record are each `Standing("unreviewed", "", <reason>)`; it never raises."""
    if not holder:
        return Standing("unreviewed", "", "no_holder")
    try:
        reviews = land_tally.merge_reviews(holder, root)
    except land_tally.TallyError as error:
        return Standing("unreviewed", "", error.code if error.code in ("no_run", "ledger_short") else "ledger_unreadable")
    if fetch:
        try:
            proof.fetch_integration(path, integration)
        except proof.ProofError:
            return Standing("unreviewed", "", "fetch_failed")
    try:
        revisions = [_git(path, "rev-parse", "--verify", f"{name}^{{commit}}", check=False) for name in
                     (ref, f"origin/{integration}")]
        if any(done.returncode != 0 for done in revisions):
            return Standing("unreviewed", "", "git_failed")
        head, tip = (done.stdout.strip() for done in revisions)
        try:
            revs = fence(holder, reviews, root)
        except MergeError:
            return Standing("unreviewed", "", "stack_unreadable")
        return standing(path, reviews, head, tip, revs)
    except MergeError as error:
        return Standing("unreviewed", "", "shallow_history" if str(error).startswith("shallow_history:") else "git_failed")


def standing_named(found: Standing, integration: str) -> list[dict]:
    """The `named` entry of a stop that refuses the head `found` stands for (D11)."""
    if found.state == "refused":
        return land_tally.refusal_named(found.merge)
    if not found.merge:
        return [{"finding": f"the merge-review record could not be read: {found.reason}",
                 "restates": "an unreadable merge-review record: no head lands until it reads"}]
    if found.reason == "imported":
        return [{"finding": f"the branch holds merge {found.merge} of origin/{integration} inside a branch it merged, "
                            "which no review of this run reads",
                 "restates": "a merge of the integration branch brought in through a merged branch: "
                             "no head that holds it lands"}]
    if found.reason == "brought":
        return [{"finding": f"the branch holds commit {found.merge}, which carries history of origin/{integration} that no "
                            "review of this run accepted",
                 "restates": "history of the integration branch carried in without an accepted merge: "
                             "no head that holds it lands"}]
    if found.reason == "unproven":
        return [{"finding": f"the branch head {found.merge} does not hold the base this delivery recorded, so its history "
                            "cannot be proven to be its own commits and accepted merges",
                 "restates": "a head the merge judge cannot prove: no head that holds it lands"}]
    return [{"finding": f"the branch holds merge {found.merge} of origin/{integration}, which no review of this run accepted",
             "restates": "a merge of the integration branch no review accepted: no head that holds it lands"}]


def _blob(path: Path, revision: str, name: str) -> str | None:
    """The blob of `name` at `revision`, None when `revision` holds no such file; a revision git cannot read is a
    `MergeError`, never an absent file."""
    _git(path, "rev-parse", "--verify", f"{revision}^{{commit}}")
    done = _git(path, "rev-parse", "--verify", "--quiet", f"{revision}:{name}", check=False)
    if done.returncode == 0:
        return done.stdout.strip()
    if done.returncode == 1:
        return None
    raise MergeError(f"git rev-parse: {done.stderr.strip() or done.returncode}")


def _later_merges(path: Path, merge_commit: str) -> list[str]:
    """`merge_commit` and each first-parent merge after it on `HEAD`, oldest first; a history git cannot walk is a
    `MergeError`."""
    later = _git(path, "rev-list", "--first-parent", "--min-parents=2", "--reverse",
                 f"{merge_commit}^1..HEAD").stdout.split()
    return later if merge_commit in later else [merge_commit, *later]


def _main_first(path: Path, merge: str, tip_line: set[str]) -> bool:
    """Whether main is `merge`'s first parent: a merge made from main's tip, the branch its second parent (the one
    `_takes_main` also names). Any other merge has main as its second parent."""
    parents = _lines(path, "rev-list", "--parents", "-n", "1", merge)[1:]
    return len(parents) >= 2 and parents[1] not in tip_line and _takes_main(path, parents, tip_line)


def one_sided(path: Path, merge_commit: str, integration: str) -> list[tuple[str, str]]:
    for parent in (f"{merge_commit}^1", f"{merge_commit}^2"):
        _git(path, "rev-parse", "--verify", "--quiet", f"{parent}^{{commit}}")
    tip = _git(path, "rev-parse", "--verify", f"origin/{integration}^{{commit}}").stdout.strip()
    tip_line = set(_lines(path, "rev-list", "--first-parent", tip))
    sides: dict[str, str] = {}
    for merge in _later_merges(path, merge_commit):  # a merge made on top of a held resolution is read with it
        reverse = _main_first(path, merge, tip_line)  # then stage 2 (M^1) is main's version and stage 3 the branch's
        for name, (ours, theirs) in stages(path, f"{merge}^1", f"{merge}^2").items():
            kept = _blob(path, "HEAD", name)
            if ours == theirs or name in sides:
                continue
            if kept == ours:
                sides[name] = "main" if reverse else "branch"
            elif kept == theirs:
                sides[name] = "branch" if reverse else "main"
    return list(sides.items())
