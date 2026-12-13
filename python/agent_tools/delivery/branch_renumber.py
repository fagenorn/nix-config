"""`branch_renumber`: the renumber of a branch's colliding decision records after it takes in main (issue 2733).

`renumber_taken(path, base_ref)` renumbers each record HEAD of the worktree `path` added whose number `base_ref` also uses
(`adr_number.taken`), one commit per record (`Renumber <from> to <to> after taking in main`), and returns the
`{from, to, record, commit}` of each, none when nothing collides. It runs only from a clean tree: no uncommitted change
(untracked files included, whatever `status.showUntrackedFiles` says), because the tool also rewrites uncommitted lines, and
no merge in progress, because a commit would conclude the owner's merge. It is all or nothing: a refusal of the tool or a
failed commit puts the worktree back at the HEAD it started from (a `git reset --hard`, safe because the tree was clean),
so a retry sees every record as it was. Anything it cannot do is a `Refused` (`detail`, one `named` entry).

`recorded(path, base_ref)` is the `{from, to, commit}` of each renumber commit of `base_ref..HEAD`, oldest first, read from
git by its subject, so a run cut between the commit and the storing of its answer still reports the move.

`with_renumber(answer, path, base_ref)` is `answer` with the renumber taken into it: `report` names every recorded move;
when this call renumbered, also `renumbered`, the new `head` and the same sentences at the end of `detail`."""

from __future__ import annotations

import re
from pathlib import Path

from agent_tools.delivery import adr_number

MOVED = re.compile(r"^Renumber (ADR-\S+) to (ADR-\S+) after taking in main$")


class Refused(Exception):
    """A renumber that did not happen: `detail` (the reason) and the one `named` entry a stop's card reads."""

    def __init__(self, detail: str, named: list[dict]) -> None:
        super().__init__(detail)
        self.detail = detail
        self.named = named


def _named(root: Path, record: Path | None, reason: str) -> list[dict]:
    where = record.relative_to(root).as_posix() if record else "a branch record"
    return [{"finding": f"{where} shares its number with a record main holds", "restates": reason}]


def _refuse(root: Path, record: Path | None, reason: str) -> Refused:
    return Refused(reason, _named(root, record, reason))


def _clean(root: Path, record: Path) -> None:
    """Raise `Refused` unless `root` has no merge in progress and no change, untracked files included."""
    if adr_number.run_git(root, "rev-parse", "-q", "--verify", "MERGE_HEAD").returncode == 0:
        raise _refuse(root, record, f"{root} has a merge in progress, which a renumber commit would conclude")
    if adr_number.git(root, "status", "--porcelain", "--untracked-files=all").strip():
        raise _refuse(root, record, f"{root} holds uncommitted changes, which a renumber would rewrite too")


def renumber_taken(path: str, base_ref: str) -> list[dict]:
    root = Path(adr_number.git(Path(path), "rev-parse", "--show-toplevel").strip())
    current: Path | None = None
    try:
        records = adr_number.taken(root, base_ref)
        if not records:
            return []
        _clean(root, records[0])
        start = adr_number.git(root, "rev-parse", "HEAD").strip()
        moves: list[dict] = []
        try:
            for record in records:
                current = record
                done = adr_number.renumber(root, record, base_ref, None)
                adr_number.git(root, "rm", "--quiet", "--cached", "--ignore-unmatch", "--",
                               record.relative_to(root).as_posix())
                adr_number.git(root, "add", "--", done["record"], *done["rewritten"])
                adr_number.git(root, "commit", "--quiet", "-m", f"Renumber {done['from']} to {done['to']} after taking in main")
                moves.append({"from": done["from"], "to": done["to"], "record": done["record"],
                              "commit": adr_number.git(root, "rev-parse", "HEAD").strip()})
        except BaseException:
            adr_number.run_git(root, "reset", "--quiet", "--hard", start)  # the tree was clean: only this call's work goes
            raise
    except adr_number.NumberRefusal as refusal:
        raise _refuse(root, current, f"adr-number refused: {refusal.code} ({refusal.detail})") from None
    return moves


def recorded(path: str, base_ref: str) -> list[dict]:
    root = Path(path)
    try:
        log = adr_number.git(root, "log", "--reverse", "--format=%H%x00%s", f"{base_ref}..HEAD")
    except adr_number.NumberRefusal as refusal:
        raise _refuse(root, None, f"adr-number refused: {refusal.code} ({refusal.detail})") from None
    found = []
    for line in log.splitlines():
        commit, _, subject = line.partition("\0")
        if match := MOVED.match(subject):
            found.append({"from": match.group(1), "to": match.group(2), "commit": commit})
    return found


def _sentences(moves: list[dict]) -> str:
    return " ".join(f"Renumbered {move['from']} to {move['to']} after taking in main." for move in moves)


def with_renumber(answer: dict, path: str, base_ref: str) -> dict:
    moves = renumber_taken(path, base_ref)
    history = recorded(path, base_ref)
    if not history:
        return answer
    out = {**answer, "report": _sentences(history)}
    if moves:
        out = {**out, "head": moves[-1]["commit"], "renumbered": moves, "detail": f"{answer['detail']}. {_sentences(moves)}"}
    return out
