"""`sprint ask` reads a look card against the shoot that took its files (issue 2707).

A shoot keeps `<run-dir>/look/<head>/{before,after}/<name>.png` and `look_shoot.shot_pictures` names its pair. A look card
whose pictures carry an `after` mark and no `before` mark is an after-only card; only a shoot can give one:

- its `after` picture is a `file` under `<run-dir>/look/<head>/after/`, never a picture id or a file taken elsewhere;
- the shoot's whole listing has no `before` item, else the card is refused naming the before picture it leaves out
  (a shoot's pair is the first name both runs wrote, whichever `after` file the card marks);
- the shoot, not the manager, gives that picture `NEW_STATE_LINE` as its line.

A card with a `before` mark, or with no `after` mark, is as given (the console judges it).
"""
from __future__ import annotations

import os
from pathlib import Path

from agent_tools.delivery import look_shoot

REFUSED = "sprint: refused before sending:"
NEW_STATE_LINE = "This page state is new at this head and has no earlier picture."


class Refused(Exception):
    """What `sprint` refuses to send, or the console refused: `str` is the stderr line."""


def shoot_listing(member: dict) -> tuple[Path, list[dict]] | None:
    """The shoot folder that holds a `file` member and the pictures `look_shoot` lists for it, or None when the
    member is no shoot's `after` file."""
    if not isinstance(member.get("file"), str):
        return None
    path = Path(os.path.abspath(member["file"]))
    final = path.parent.parent
    if path.parent.name != "after" or final.parent.name != "look":
        return None
    return final, look_shoot.shot_pictures(str(final.parent.parent), final.name)


def checked_question(n: int, question: dict) -> dict:
    """`question` as given, or, for an after-only look card, with the shoot's line on its `after` picture."""
    listed = question.get("pictures") if "look" in question else None
    pictures = [m for m in listed if isinstance(m, dict)] if isinstance(listed, list) else []
    after = next((m for m in pictures if m.get("pair") == "after"), None)
    if after is None or any(m.get("pair") == "before" for m in pictures):
        return question
    shot = shoot_listing(after)
    if shot is None:
        raise Refused(f"{REFUSED} question {n} is a look card with an after picture and no before: only a shoot's "
                      "after file (under look/<head>/after/) can stand alone, so attach the before picture marked "
                      "\"pair\": \"before\"")
    before = next((Path(item["path"]).name for item in shot[1] if item["kind"] == "before"), None)
    if before is not None:
        raise Refused(f"{REFUSED} question {n} leaves out the before picture the shoot made ({before}): "
                      "attach it marked \"pair\": \"before\"")
    return {**question, "pictures": [{**m, "line": NEW_STATE_LINE} if m is after else m for m in listed]}


def checked_against_shoot(round_: dict) -> dict:
    """`round_` with each question read by `checked_question`; a `Refused` names the first card the shoot refuses."""
    questions = round_.get("questions")
    if not isinstance(questions, list):
        return round_
    return {**round_, "questions": [
        checked_question(n, question) if isinstance(question, dict) else question
        for n, question in enumerate(questions, 1)]}
