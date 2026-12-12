"""`sprint ask` reads a look card against the shoot that took its files (issue 2707).

A shoot keeps `<run-dir>/look/<head>/{before,after}/<name>.png` and `look_shoot.shot_pictures` names its pair. A look card
whose pictures carry an `after` mark and no `before` mark is an after-only card; only a shoot can give one, and a folder
shaped like a shoot's is not a shoot:

- the card's `look` names an `issue` and a 40-hex `head`, and the shoot is the one `<run-dir>/look/<head>/` of a root run
  directory the engine's ledger records for that issue (`engine_run_dirs`). The card cannot name its run (it carries the
  issue, not the run id), so the console confines the check as far as it knows: to the runs recorded for the card's issue;
  an issue whose runs belong to several projects names no run, so a card for it is refused;
- that shoot's listing (`look_shoot.shot_pictures`) is not empty, and every `file` the card carries is one of its `after`
  or `picture` paths; the `after` picture is under that folder's `after/`, never a picture id or a file taken elsewhere;
- the listing has no `before` item, else the card is refused naming the before picture it leaves out (a shoot's pair is
  the first name both runs wrote, whichever `after` file the card marks);
- only then does the shoot, not the manager, give that picture `NEW_STATE_LINE` as its line.

A card with a `before` mark, or with no `after` mark, is as given (the console judges it).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

from agent_tools.delivery import engine_ledger, look_shoot

REFUSED = "sprint: refused before sending:"
NEW_STATE_LINE = "This page state is new at this head and has no earlier picture."


class Refused(Exception):
    """What `sprint` refuses to send, or the console refused: `str` is the stderr line."""


def engine_run_dirs(issue: int) -> list[Path]:
    """The root run directories the engine's ledger records for `issue`; none when it cannot name them."""
    try:
        return engine_ledger.find_runs(engine_ledger.runs_root(), issue, None)
    except (engine_ledger.LedgerError, OSError):
        return []


def shoot_listing(question: dict, after: dict, run_dirs: Callable[[int], list[Path]]) -> list[dict] | None:
    """The pictures one recorded shoot lists for the card's `look`, or None when `after` is no file of a shoot's
    `after/` folder in it or another `file` of the card is none of the shoot's `after` or `picture` paths."""
    look = question.get("look")
    issue, head = (look.get("issue"), look.get("head")) if isinstance(look, dict) else (None, None)
    if (not isinstance(after.get("file"), str) or not isinstance(issue, int) or isinstance(issue, bool)
            or not isinstance(head, str) or not look_shoot.HEAD.fullmatch(head)):
        return None
    files = [os.path.realpath(m["file"]) for m in question["pictures"]
             if isinstance(m, dict) and isinstance(m.get("file"), str)]
    chosen = os.path.realpath(after["file"])
    for run_dir in run_dirs(issue):
        listing = look_shoot.shot_pictures(str(run_dir), head)
        held = {os.path.realpath(item["path"]) for item in listing if item["kind"] in ("after", "picture")}
        if chosen in held and Path(chosen).parent.name == "after" and all(path in held for path in files):
            return listing
    return None


def checked_question(n: int, question: dict, run_dirs: Callable[[int], list[Path]]) -> dict:
    """`question` as given, or, for an after-only look card, with the shoot's line on its `after` picture."""
    listed = question.get("pictures") if "look" in question else None
    pictures = [m for m in listed if isinstance(m, dict)] if isinstance(listed, list) else []
    after = next((m for m in pictures if m.get("pair") == "after"), None)
    if after is None or any(m.get("pair") == "before" for m in pictures):
        return question
    shot = shoot_listing(question, after, run_dirs)
    if shot is None:
        raise Refused(f"{REFUSED} question {n} is a look card with an after picture and no before: only a shoot's "
                      "after file (look/<head>/after/ of the engine run recorded for the card's look issue, with every "
                      "other file of the card taken by that shoot) can stand alone, so attach the before picture "
                      "marked \"pair\": \"before\"")
    before = next((Path(item["path"]).name for item in shot if item["kind"] == "before"), None)
    if before is not None:
        raise Refused(f"{REFUSED} question {n} leaves out the before picture the shoot made ({before}): "
                      "attach it marked \"pair\": \"before\"")
    return {**question, "pictures": [{**m, "line": NEW_STATE_LINE} if m is after else m for m in listed]}


def checked_against_shoot(round_: dict, run_dirs: Callable[[int], list[Path]] = engine_run_dirs) -> dict:
    """`round_` with each question read by `checked_question`; a `Refused` names the first card the shoot refuses.

    `run_dirs` names the engine run directories of an issue (the ledger's, unless a test names its own)."""
    questions = round_.get("questions")
    if not isinstance(questions, list):
        return round_
    return {**round_, "questions": [
        checked_question(n, question, run_dirs) if isinstance(question, dict) else question
        for n, question in enumerate(questions, 1)]}
