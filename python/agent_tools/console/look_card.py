"""`sprint ask` reads a look card against the shoot the engine recorded for it (issue 2707).

A shoot keeps `<run-dir>/look/<head>/{before,after}/<name>.png` and the engine records its pictures on the run's
`stop_reached` event as `look.pictures`. A look card whose pictures carry an `after` mark and no `before` mark is an
after-only card; only a shoot can give one, and neither a folder shaped like a shoot's nor the files now in a run
directory is a shoot: the recorded stop is.

- the card's `look` names an `issue` and a 40-hex `head`, and the shoot is the last `stop_reached` event with a
  `look.pictures` for that head, whose pictures all lie under `<run-dir>/look/<head>/`, in a root run directory the engine's
  ledger records for that issue (`engine_run_dirs`). The card cannot name its run (it carries the issue, not the run id),
  so the console confines the check as far as it knows: to the runs recorded for the card's issue; an issue whose runs
  belong to several projects names no run, so a card for it is refused;
- the marked `after` file is the stop's `after` item, and every other `file` of the card is one of its `picture` items;
  never a picture id or a file taken elsewhere, and never an unpaired detail standing for the `after` picture;
- the stop holds no picture of the before run (a `before` item, or a `picture` under `before/` when the runs shared no
  file name), else the card is refused naming it: it leaves out a before the shoot made, and the new-state line would
  be false;
- the card holds every `after` and `picture` item of the stop (it leaves out none the shoot took), and no picture but the
  `after` one carries the new-state sentence, which only the shoot gives;
- only then does the shoot, not the manager, give that picture `NEW_STATE_LINE` as its line. The line says what the shoot
  saw, that it took no picture of the state at main, never that the state is new: the recipe writes nothing for a state it
  does not know, so an existing page could be told as new.

The console repeats the check on every ask (`shoot_refusal`, from `service._checked_ask`), whoever sent the card, comparing
picture ids (the sha256 of a picture's bytes, as the console stores it) instead of paths: a card posted straight to the
console with a hand-made `after` picture is refused as `sprint ask` refuses it. The shoot records each picture's id on the
stop (`look.pictures[].id`, hashed from the bytes it copied, kept in the folder's `ids.json`, and read from there by `rematch`, which refuses a file replaced since) and the console reads those recorded ids, never the files as they
are now, so a file overwritten after the shoot is no picture of the stop; a stop with no recorded id (an older ledger) lists
no picture. The console also sets the shoot's `NEW_STATE_LINE` on the `after` picture of a card it takes, whatever sentence
the sender put there (`with_shoot_line`), as `sprint ask` does (ADR-console-137).

A card with a `before` mark, or with no `after` mark, is as given (the console judges it).
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Callable

from agent_tools.console import sprints
from agent_tools.delivery import engine_ledger

HEAD = re.compile(r"[0-9a-f]{40}")  # `look_shoot.HEAD`'s shape; the console may not import it
REFUSED = "sprint: refused before sending:"
NEW_STATE_LINE = "No picture was taken of this page state at main, so the shoot cannot tell whether main ran it."
LEAVES_OUT = ("question {n} leaves out the before picture the shoot made ({before}): attach it marked "
              '"pair": "before"')
ONLY_THE_AFTER_SAYS_IT = ('question {n} picture {m} carries the sentence that says the state is new: only the shoot gives it, '
                          'and only to the after picture')
NEW_STATE_SENTENCES = (NEW_STATE_LINE, "This page state is new at this head.")  # the server's, and the one a sender once typed
LONE_AFTER = sprints.LOOK_PAIR  # the one refusal of a look card that lacks its before and is no shoot's after-only card


class Refused(Exception):
    """What `sprint` refuses to send, or the console refused: `str` is the stderr line."""


def engine_run_dirs(issue: int) -> list[Path]:
    """The root run directories the engine's ledger records for `issue`; none when it cannot name them."""
    try:
        return engine_ledger.find_runs(engine_ledger.runs_root(), issue, None)
    except (engine_ledger.LedgerError, OSError):
        return []


def recorded_pictures(run_dir: Path, head: str) -> list[dict]:
    """The pictures of the last `stop_reached` of `run_dir` that carries a look of `head` whose pictures all lie under
    `<run-dir>/look/<head>/`; none when the run records no such stop or its ledger cannot be read."""
    final = os.path.realpath(run_dir / "look" / head)
    try:
        events = engine_ledger.replay(run_dir / "events.jsonl")
    except (engine_ledger.LedgerError, OSError):
        return []
    found: list[dict] = []
    for event in events:
        look = event.get("look") if event["event"] == "stop_reached" else None
        if (isinstance(look, dict) and look.get("head") == head and "pictures" in look
                and all(os.path.realpath(item["path"]).startswith(final + os.sep) for item in look["pictures"])):
            found = look["pictures"]
    return found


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
    """The pictures one recorded shoot lists for the card's `look`, or None when `after` or another member of the card
    is none of that stop's `after` or `picture` items, each told by `of_member` and `of_item` (paths, or picture ids)."""
    look = question.get("look")
    issue, head = (look.get("issue"), look.get("head")) if isinstance(look, dict) else (None, None)
    if (of_member(after) is None or not isinstance(issue, int) or isinstance(issue, bool)
            or not isinstance(head, str) or not HEAD.fullmatch(head)):
        return None
    keys = [of_member(m) for m in question["pictures"] if isinstance(m, dict)]
    for run_dir in run_dirs(issue):
        listing = recorded_pictures(run_dir, head)
        held = {of_item(item) for item in listing if item["kind"] in ("after", "picture")}
        if of_member(after) in held and all(key is None or key in held for key in keys):
            return listing
    return None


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
    before = next((Path(item["path"]).name for item in shot or [] if Path(item["path"]).parent.name == "before"), None)
    if before is not None:
        return LEAVES_OUT.format(n=n, before=before)
    members = [m for m in question["pictures"] if isinstance(m, dict)]
    held = {of_item(item) for item in shot or [] if item["kind"] in ("after", "picture")}
    if (shot is None or {of_item(item) for item in shot if item["kind"] == "after"} != {of_member(after)}
            or not held <= {of_member(m) for m in members}):  # the card leaves out a picture of the after run
        return LONE_AFTER.format(n=n)
    for m, member in enumerate(question["pictures"], 1):
        if member is not after and isinstance(member, dict) and _says_new(member.get("line")):
            return ONLY_THE_AFTER_SAYS_IT.format(n=n, m=m)
    return None


def _says_new(line: object) -> bool:
    """Whether `line` is, up to case and spacing, one of the sentences that says a page state is new."""
    return isinstance(line, str) and " ".join(line.lower().split()) in {" ".join(t.lower().split()) for t in NEW_STATE_SENTENCES}


def shoot_refusal(n: int, question: dict, run_dirs: Callable[[int], list[Path]] | None = None) -> str | None:
    """The console's repeat of `checked_question`: why an after-only look card's picture ids are no shoot's, else None."""
    after = after_only(question)
    return None if after is None else refusal(n, question, after, run_dirs or engine_run_dirs, id_of_member, id_of_item)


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


def checked_against_shoot(round_: dict, run_dirs: Callable[[int], list[Path]] = engine_run_dirs) -> dict:
    """`round_` with each question read by `checked_question`; a `Refused` names the first card the shoot refuses.

    `run_dirs` names the engine run directories of an issue (the ledger's, unless a test names its own)."""
    questions = round_.get("questions")
    if not isinstance(questions, list):
        return round_
    return {**round_, "questions": [
        checked_question(n, question, run_dirs) if isinstance(question, dict) else question
        for n, question in enumerate(questions, 1)]}
