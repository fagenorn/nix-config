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
- only then does the shoot, not the manager, give that picture `NEW_STATE_LINE` as its line.

A card with a `before` mark, or with no `after` mark, is as given (the console judges it).
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Callable

from agent_tools.delivery import engine_ledger

HEAD = re.compile(r"[0-9a-f]{40}")  # `look_shoot.HEAD`'s shape; the console may not import it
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


def shoot_listing(question: dict, after: dict, run_dirs: Callable[[int], list[Path]]) -> list[dict] | None:
    """The pictures one recorded shoot lists for the card's `look`, or None when `after` or another `file` of the card
    is none of that stop's `after` or `picture` paths."""
    look = question.get("look")
    issue, head = (look.get("issue"), look.get("head")) if isinstance(look, dict) else (None, None)
    if (not isinstance(after.get("file"), str) or not isinstance(issue, int) or isinstance(issue, bool)
            or not isinstance(head, str) or not HEAD.fullmatch(head)):
        return None
    files = [os.path.realpath(m["file"]) for m in question["pictures"]
             if isinstance(m, dict) and isinstance(m.get("file"), str)]
    for run_dir in run_dirs(issue):
        listing = recorded_pictures(run_dir, head)
        held = {os.path.realpath(item["path"]) for item in listing if item["kind"] in ("after", "picture")}
        if os.path.realpath(after["file"]) in held and all(path in held for path in files):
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
    before = next((Path(item["path"]).name for item in shot or [] if Path(item["path"]).parent.name == "before"), None)
    if before is not None:
        raise Refused(f"{REFUSED} question {n} leaves out the before picture the shoot made ({before}): "
                      "attach it marked \"pair\": \"before\"")
    if shot is None or {os.path.realpath(item["path"]) for item in shot if item["kind"] == "after"} != {
            os.path.realpath(after["file"])}:
        raise Refused(f"{REFUSED} question {n} is a look card with an after picture and no before: only a shoot's "
                      "after file (the `after` picture of the stop the engine run recorded for the card's look issue, "
                      "with every other file of the card a picture of that stop) can stand alone, so attach the "
                      "before picture marked \"pair\": \"before\"")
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
