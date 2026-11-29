"""The picture run's `coming-up` state: one owner check he can act on and one that is not ready (#1805).

`owner/web` has a running sprint whose report names issue 40, an answerable check on issue 11 and a second check on
issue 12 whose item carries `blocked_by: [40]`. The branch's console says "1 thing needs you" with one card and one
quiet Coming up line; a base console, which ignores `blocked_by`, says "2 things need you" with two cards: the
before picture.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .console_screenshots import _Seed

MINUTE = 60.0  # console_screenshots' own constant: importing it at run time would be a cycle
COMING_UP_STATE = "coming-up"
BLOCKER = 40


def seed_coming_up(seed: _Seed, web: str) -> None:
    """The ready check, the sprint that names the blocker and the check blocked by it."""
    seed.check(web, 11, 3 * MINUTE)
    seed.sprint(web, "Keep the importer fast", started=30 * MINUTE, report=6 * MINUTE,
                issues=[{"issue": BLOCKER, "stage": "building"}])
    seed.check(web, 12, 4 * MINUTE, blocked_by=[BLOCKER], question="Do the hourly rows look right?")
