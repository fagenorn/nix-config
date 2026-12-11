"""The three `repeat-look-*` screenshot states: a look card that asks again about a head the owner already approved (#2674).

Each state is `owner/web`'s one approved sprint with two look questions on issue 12, pull request 34: an earlier card, answered
with its approval and posted (`look_state` `posted`), whose four pictures are on record (`APPROVED`), and the repeat card, open,
asking again about `LOOK_FOUND` with `repeat.from` the approved head. The console hides a picture of the repeat card only when
the picture is marked `unchanged` and its id is on the approved card, and says how many it hid in one line under the card's context:

- `repeat-look-hidden`: the before picture and a third picture are marked `unchanged` and are on the approved card, so both are
  hidden and the line reads "2 more pictures are the same as the ones you approved"; the changed after picture is shown.
- `repeat-look-unmatched`: the after picture is marked `unchanged` but is on no approved card, so the console cannot match it and
  shows it, beside the unmarked before picture, with no line.
- `repeat-look-both`: the before picture is marked `unchanged` and matched (hidden, counted: "1 more picture is the same as the
  one you approved"), the after picture is marked `unchanged` and unmatched (shown), and a fourth, unmarked, changed picture is shown.

Each is shot at 1440 and 390 px (`WIDTHS`, whatever `--widths` says when it is left to its default), so the pictures can be taken
from `repeat-look-hidden-1440.png`, `repeat-look-hidden-390.png` and the like. A base console (before #2546) has no marks to read and
draws every picture of the repeat card, the before picture.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from agent_tools.console import pictures

from .console_screenshot_stand_ins import solid_png

if TYPE_CHECKING:
    from .console_screenshots import _Seed

MINUTE = 60.0  # console_screenshots' own constant: importing it at run time would be a cycle
HIDDEN_STATE = "repeat-look-hidden"
UNMATCHED_STATE = "repeat-look-unmatched"
BOTH_STATE = "repeat-look-both"
STATES = (HIDDEN_STATE, UNMATCHED_STATE, BOTH_STATE)
WIDTHS = (1440, 390)
APPROVED_HEAD = "3f9c1d27a05be84c61d9f0273b8e5a14c7d0962e"
REPEAT_HEAD = "8e41b0a6d2c7f35918ae04b7c6d1259f3e0a7b84"
APPROVE = "Approve this version"
ASK = "Does the settings page still look right?"
UNCHANGED_LINE_MANY = "2 more pictures are the same as the ones you approved"
UNCHANGED_LINE_ONE = "1 more picture is the same as the one you approved"
# The approved card's pictures, by name: (line, colour, pair).
APPROVED = {"before": ("Before, 1440 px", (222, 226, 232), "before"),
            "after": ("After, 1440 px", (196, 224, 205), "after"),
            "dark": ("Dark theme, 1440 px", (60, 64, 92), None),
            "narrow": ("Narrow, 390 px", (240, 219, 190), None)}
# Pictures on no approved card: a changed after picture, a changed before picture and an extra one.
NEW = {"after": ("After, 1440 px", (236, 196, 196), "after"),
       "before": ("Before, 1440 px", (200, 208, 236), "before"),
       "extra": ("Print layout, 1440 px", (226, 210, 236), None)}


def seed_repeat_look(seed: "_Seed", web: str, state: str) -> None:
    sid, goal = seed.sprint(web, "Fix the settings page", started=60 * MINUTE, report=6 * MINUTE)
    base = {"sprint_id": sid, "goal": goal}
    stored: dict[tuple[str, str], str] = {}
    for group, table in (("approved", APPROVED), ("new", NEW)):
        for name, (_, colour, _) in table.items():
            picture, _ = pictures.store(seed.pictures_dir, solid_png(colour))
            seed.put(30 * MINUTE, *pictures.entry(web, sid, picture))
            stored[(group, name)] = picture

    def shown(group: str, name: str, *, unchanged: bool = False) -> dict:
        line, _, pair = (APPROVED if group == "approved" else NEW)[name]
        return {"picture": stored[(group, name)], "line": line, **({"pair": pair} if pair else {}),
                **({"unchanged": True} if unchanged else {})}

    look = {"issue": 12, "pr": 34, "approve": APPROVE}
    options = [APPROVE, "Approve with one fix", "Ask for changes"]
    first = seed.put(25 * MINUTE, "questions.asked", web, {**base, "blocker": False, "look_repo": "owner/web", "questions": [{
        "question": "Does the settings page look right?", "blocks": "the merge of issue 12", "options": options,
        "recommended": APPROVE, "look": {**look, "head": APPROVED_HEAD},
        "pictures": [shown("approved", name) for name in APPROVED]}]})
    answered = seed.put(20 * MINUTE, "question.answered", web, {
        **base, "round": first.seq, "index": 0, "question": "Does the settings page look right?", "answer": APPROVE,
        "chosen": APPROVE, "recommended": APPROVE, "differs": False,
        "look": {"issue": 12, "pr": 34, "head": APPROVED_HEAD, "repo": "owner/web"}})
    seed.put(19 * MINUTE, "look.recorded", web, {
        **base, "round": first.seq, "index": 0, "outcome": "posted", "message": answered.seq, "comment_id": 7001})
    cards = {
        HIDDEN_STATE: [shown("approved", "before", unchanged=True), shown("new", "after"),
                       shown("approved", "dark", unchanged=True)],
        UNMATCHED_STATE: [shown("new", "before"), {**shown("new", "after"), "unchanged": True}],
        BOTH_STATE: [shown("approved", "before", unchanged=True), {**shown("new", "after"), "unchanged": True},
                     shown("new", "extra")]}
    seed.put(4 * MINUTE, "questions.asked", web, {**base, "blocker": False, "look_repo": "owner/web", "questions": [{
        "question": ASK, "blocks": "the merge of issue 12",
        "context": "The settings page after the fix for the review, from the same pull request.",
        "options": options, "recommended": APPROVE, "pictures": cards[state],
        "look": {**look, "head": REPEAT_HEAD, "repeat": {"from": APPROVED_HEAD, "why": "the review fix changed the layout"}}}]})
