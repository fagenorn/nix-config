"""`sprint ask` reads a look card against the shoot the engine recorded for it (issue 2707).

A shoot keeps `<run-dir>/look/<head>/{before,after}/<name>.png` and the engine records its pictures on the run's
`stop_reached` event as `look.pictures`. A look card whose pictures carry an `after` mark and no `before` mark is an
after-only card; only a shoot can give one, and neither a folder shaped like a shoot's nor the files now in a run
directory is a shoot: the recorded stop is.

- the card's `look` names an `issue` and a 40-hex `head`, and the shoot is the last `stop_reached` event with a `look` of
  that head, across the root run directories the engine's ledger records for that issue (`engine_run_dirs`, oldest run
  first): a later stop supersedes an earlier one, and a stop that only gives a failure `reason` is the last one too, so it
  lists no picture; a later `awaiting-look` stop with no `look` at all (a look with no states, so no shoot, whose stop names
  no head) supersedes every earlier shoot too. Its pictures must all lie under `<run-dir>/look/<head>/`. The card cannot name its run (it carries the
  issue, not the run id), so the console confines the check as far as it knows: to the runs recorded for the card's issue
  and, when it knows it (the console does: the asking sprint's), its project; an issue whose runs belong to several
  projects, with no project given, names no run, so a card for it is refused;
- the marked `after` file is the stop's `after` item, and every other `file` of the card is one of its `picture` items;
  never a picture id or a file taken elsewhere, and never an unpaired detail standing for the `after` picture;
- the stop holds no picture of the before run (a `before` item, or a `picture` under `before/` when the runs shared no
  file name), else the card is refused naming it: it leaves out a before the shoot made, and the new-state line would
  be false;
- the card holds every `after` and `picture` item of the stop (it leaves out none the shoot took), each as many times as
  the stop lists it (two files of the same bytes share an id), and no picture but the
  `after` one carries the new-state sentence, which only the shoot gives;
- only then does the shoot, not the manager, give that picture `NEW_STATE_LINE` as its line. The line says what the shoot
  saw, that its before run took no picture of the state, never that the state is new: the recipe writes nothing for a state it
  does not know, so an existing page could be told as new.

The console repeats the check on every ask (`shoot_refusal`, from `service._checked_ask`), whoever sent the card, comparing
picture ids (the sha256 of a picture's bytes, as the console stores it) instead of paths: a card posted straight to the
console with a hand-made `after` picture is refused as `sprint ask` refuses it. The shoot records each picture's id on the
stop (`look.pictures[].id`, hashed from the bytes it copied, kept in the folder's `ids.json`, and read from there by `rematch`, which refuses a file replaced since) and the console reads those recorded ids, never the files as they
are now, so a file overwritten after the shoot is no picture of the stop; a stop with no recorded id (an older ledger) lists
no picture. The console also sets the shoot's `NEW_STATE_LINE` on the `after` picture of a card it takes, whatever sentence
the sender put there (`with_shoot_line`), as `sprint ask` does (ADR-console-140).

A card with a `before` mark, or with no `after` mark, is as given (the console judges it).
"""
from __future__ import annotations

import os
import re
from collections import Counter
from pathlib import Path
from typing import Callable

from agent_tools.console import sprints
from agent_tools.delivery import engine_ledger
from agent_tools.project_contract import resolve_project

HEAD = re.compile(r"[0-9a-f]{40}")  # `look_shoot.HEAD`'s shape; the console may not import it
REFUSED = "sprint: refused before sending:"
NEW_STATE_LINE = "No picture was taken of this page state in the before run, so the shoot cannot tell whether the before run ran it."
LEAVES_OUT = ("question {n} leaves out the before picture the shoot made ({before}): attach it marked "
              '"pair": "before"')
ONLY_THE_AFTER_SAYS_IT = ('question {n} picture {m} carries the sentence that says the state is new: only the shoot gives it, '
                          'and only to the after picture')
NEW_STATE_SENTENCES = (NEW_STATE_LINE, "This page state is new at this head.")  # the server's, and the one a sender once typed
LOOK_STOP = "awaiting-look"  # the stop that asks the owner's look: it carries `look` when a shoot gave it pictures
LONE_AFTER = sprints.LOOK_PAIR  # the one refusal of a look card that lacks its before and is no shoot's after-only card


class Refused(Exception):
    """What `sprint` refuses to send, or the console refused: `str` is the stderr line."""


def engine_run_dirs(issue: int, project: str | None = None, root: Path | None = None) -> list[Path]:
    """The root run directories the ledger under `root` (the process's own when None) records for `issue` (of `project`,
    when given), oldest first; none when it cannot name them."""
    try:
        return engine_ledger.find_runs(engine_ledger.runs_root() if root is None else root, issue, project)
    except (engine_ledger.LedgerError, OSError):
        return []


def run_dirs_in(root: Path | None, project: str | None) -> Callable[[int], list[Path]]:
    """The run directories of an issue in the ledger under `root`, the one a service monitors; with no `root` (a service
    that reads no engine ledger) it names none, so no after-only card stands."""
    return lambda issue: [] if root is None else engine_run_dirs(issue, project, root)


def sprint_project(root: str | None) -> str | None:
    """The id of the project at `root` (the manager's own root; the working directory when None), the one its runs carry in
    the engine's ledger; None when its contract cannot be read."""
    try:
        return resolve_project.resolve_core(root)["project"]["id"]
    except (resolve_project.ContractError, OSError, KeyError):
        return None


def last_listing(run_dirs: list[Path], head: str) -> list[dict]:
    """The pictures of the last `stop_reached` of `run_dirs` (oldest run first) that carries a look of `head`; none when
    there is no such stop, its ledger cannot be read, the stop gave no pictures (a failed shoot) or one lies outside
    `<run-dir>/look/<head>/`. A later stop supersedes an earlier one, whatever it holds, and so does a run whose ledger cannot
    be read: only a later readable stop establishes a listing again."""
    last: tuple[Path, dict] | None = None
    for run_dir in run_dirs:
        try:
            events = engine_ledger.replay(run_dir / "events.jsonl")
        except (engine_ledger.LedgerError, OSError):
            last = None  # a ledger that cannot be read may hold a later stop: the earlier listing stands no more
            continue
        for event in events:
            look = event.get("look") if event["event"] == "stop_reached" else None
            if isinstance(look, dict) and look.get("head") == head:
                last = (run_dir, look)
            elif event["event"] == "stop_reached" and event.get("stop") == LOOK_STOP and look is None:
                last = None  # a look stop with no `look` (no states, so no shoot) names no head: no earlier shoot stands past it
    if last is None:
        return []
    run_dir, look = last
    final = os.path.realpath(run_dir / "look" / head)
    pictures = look.get("pictures")
    if not isinstance(pictures, list) or not all(os.path.realpath(item["path"]).startswith(final + os.sep) for item in pictures):
        return []
    return pictures


def path_of_member(member: dict) -> str | None:
    """The card file a member names, as the real path `sprint ask` compares with a stop's `path`."""
    return os.path.realpath(member["file"]) if isinstance(member.get("file"), str) else None


def path_of_item(item: dict) -> str | None:
    return os.path.realpath(item["path"])


def id_of_member(member: dict) -> str | None:
    """The picture id a member names, as the console compares it with the id of a stop's file."""
    return member["picture"] if isinstance(member.get("picture"), str) else None


def id_of_item(item: dict) -> str | None:
    """The picture id the shoot recorded for a stop's file (the sha256 of its bytes); None for a stop that records none."""
    return item["id"] if isinstance(item.get("id"), str) else None


def shoot_listing(question: dict, after: dict, run_dirs: Callable[[int], list[Path]],
                  of_member: Callable[[dict], str | None] = path_of_member,
                  of_item: Callable[[dict], str | None] = path_of_item) -> list[dict] | None:
    """The pictures the last recorded shoot lists for the card's `look`, or None when `after` or another member of the card
    is none of that stop's `after` or `picture` items (counted: a member names one item), each told by `of_member` and
    `of_item` (paths, or picture ids)."""
    look = question.get("look")
    issue, head = (look.get("issue"), look.get("head")) if isinstance(look, dict) else (None, None)
    if (of_member(after) is None or not isinstance(issue, int) or isinstance(issue, bool)
            or not isinstance(head, str) or not HEAD.fullmatch(head)):
        return None
    listing = last_listing(run_dirs(issue), head)
    held = Counter(of_item(item) for item in listing if item["kind"] in ("after", "picture"))
    given = Counter(key for m in question["pictures"] if isinstance(m, dict) and (key := of_member(m)) is not None)
    return listing if of_member(after) in held and not given - held else None


def after_only(question: dict) -> dict | None:
    """The `after` member of a look card that marks an `after` picture and no `before` one, else None."""
    listed = question.get("pictures") if "look" in question else None
    pictures = [m for m in listed if isinstance(m, dict)] if isinstance(listed, list) else []
    after = next((m for m in pictures if m.get("pair") == "after"), None)
    return None if after is None or any(m.get("pair") == "before" for m in pictures) else after


def refusal(n: int, question: dict, after: dict, run_dirs: Callable[[int], list[Path]],
            of_member: Callable[[dict], str | None], of_item: Callable[[dict], str | None]) -> str | None:
    """Why the shoot does not let the after-only card `question` stand, or None when it does."""
    shot = shoot_listing(question, after, run_dirs, of_member, of_item)
    before = next((Path(item["path"]).name for item in shot or []
                   if item["kind"] == "before" or Path(item["path"]).parent.name == "before"), None)
    if before is not None:
        return LEAVES_OUT.format(n=n, before=before)
    members = [m for m in question["pictures"] if isinstance(m, dict)]
    held = Counter(of_item(item) for item in shot or [] if item["kind"] in ("after", "picture"))
    if (shot is None or {of_item(item) for item in shot if item["kind"] == "after"} != {of_member(after)}
            or held - Counter(of_member(m) for m in members)):  # the card leaves out a picture of the after run
        return LONE_AFTER.format(n=n)
    for m, member in enumerate(question["pictures"], 1):
        if member is not after and isinstance(member, dict) and _says_new(member.get("line")):
            return ONLY_THE_AFTER_SAYS_IT.format(n=n, m=m)
    return None


def _says_new(line: object) -> bool:
    """Whether `line` is, up to case and spacing, one of the sentences that says a page state is new."""
    return isinstance(line, str) and " ".join(line.lower().split()) in {" ".join(t.lower().split()) for t in NEW_STATE_SENTENCES}


def shoot_refusal(n: int, question: dict, run_dirs: Callable[[int], list[Path]] | None = None,
                  project: str | None = None) -> str | None:
    """The console's repeat of `checked_question`: why an after-only look card's picture ids are no shoot's, else None.

    `project` is the asking sprint's: the ledger's runs are read for it alone."""
    after = after_only(question)
    return None if after is None else refusal(
        n, question, after, run_dirs or (lambda issue: engine_run_dirs(issue, project)), id_of_member, id_of_item)


def with_shoot_line(question: dict) -> dict:
    """`question` with the shoot's `NEW_STATE_LINE` on the `after` picture of an after-only look card, else as given."""
    after = after_only(question)
    if after is None:
        return question
    return {**question, "pictures": [{**m, "line": NEW_STATE_LINE} if m is after else m for m in question["pictures"]]}


def checked_question(n: int, question: dict, run_dirs: Callable[[int], list[Path]]) -> dict:
    """`question` as given, or, for an after-only look card, with the shoot's line on its `after` picture."""
    after = after_only(question)
    if after is None:
        return question
    if (why := refusal(n, question, after, run_dirs, path_of_member, path_of_item)) is not None:
        raise Refused(f"{REFUSED} {why}")
    return with_shoot_line(question)


def checked_against_shoot(round_: dict, run_dirs: Callable[[int], list[Path]] | None = None,
                          root: str | None = None) -> dict:
    """`round_` with each question read by `checked_question`; a `Refused` names the first card the shoot refuses.

    `run_dirs` names the engine run directories of an issue: by default the ledger's, of the project at `root`."""
    questions = round_.get("questions")
    if not isinstance(questions, list):
        return round_
    named = run_dirs or (lambda issue: engine_run_dirs(issue, sprint_project(root)))
    return {**round_, "questions": [
        checked_question(n, question, named) if isinstance(question, dict) else question
        for n, question in enumerate(questions, 1)]}
