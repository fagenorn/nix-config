"""The picture run's `card-parts` state: a question with its four parts, one with none and a look card (#1798).

`owner/web` has one approved sprint with three open questions: one in a round of its own that carries `what`,
`why_you`, `steps` and `after`, one in a second round that carries none (the console fills its after and says no
steps were given), and the look question with its before and after pair (the console fills all four parts). The
question with parts is in its own round because a base console refuses the unknown keys and drops that whole
round on read, so it still draws the other two cards: the before picture.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .console_screenshots import _Seed

MINUTE = 60.0  # console_screenshots' own constant: importing it at run time would be a cycle
CARD_PARTS_STATE = "card-parts"
GIVEN_ASK = "Which disk should the importer store checkpoints on?"
BARE_ASK = "Should the importer retry a failed upload?"
PARTS = {"what": "The disk for the importer's checkpoint files",
         "why_you": "Only you know which disk you can spare",
         "steps": "1. Read both options.\n2. Pick the disk, or write your own.",
         "after": "The importer's first slice starts on that disk"}


def seed_card_parts(seed: "_Seed", web: str) -> None:
    sid, goal = seed.sprint(web, "Add resumable uploads", started=30 * MINUTE, report=6 * MINUTE)
    base = {"sprint_id": sid, "goal": goal, "blocker": False}
    seed.put(5 * MINUTE, "questions.asked", web, {**base, "questions": [{
        "question": GIVEN_ASK, "blocks": "the first slice", "options": ["the fast disk", "the large disk"],
        "recommended": "the fast disk", **PARTS}]})
    seed.put(4 * MINUTE, "questions.asked", web, {**base, "questions": [{
        "question": BARE_ASK, "blocks": "the second slice", "options": ["retry twice", "do not retry"],
        "recommended": "retry twice"}]})
    seed.look(web, sid, goal)
