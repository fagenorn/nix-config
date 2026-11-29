"""The picture run's `coming-up` state: one owner check he can act on and one that is not ready.

`owner/web` has a running sprint whose report names blocker 40, an answerable check on 11 and a second check on
12 whose item carries `blocked_by: [40]`. The branch's console says "1 thing needs you" with one card and one
quiet Coming up line; a base console, which ignores `blocked_by`, says "2 things need you" with two cards: the
before picture.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .console_screenshots import _Seed

MINUTE = 60.0  # console_screenshots' own constant: importing it at run time would be a cycle
COMING_UP_STATE = "coming-up"
COMING_UP_ROW = "#inbox details.coming > summary"
CLOSED_PROBE = "details.done-item.coming[data-style-probe]"
BLOCKER = 40
_PHONE_TEST = ("tests/test_console_page_coming_up.py::PageComingUpTest::"
               "test_at_a_phone_width_the_question_shows_first_and_the_reason_wraps_instead_of_being_cut")
# What the phone layout test (skipped when Chromium would not launch) asserted, as `moved` arguments:
# test, selector, property, widths and the style row that reads it now.
COMING_UP_MOVED = (
    (_PHONE_TEST, COMING_UP_ROW, "flex-wrap", (480,), "coming-up-phone-wrap"),
    (_PHONE_TEST, COMING_UP_ROW + " > *", "flex-basis", (480,), "coming-up-phone-line"),
    (_PHONE_TEST, COMING_UP_ROW + " > *", "white-space", (1440, 480), "coming-up-text-white-space"),
    (_PHONE_TEST, COMING_UP_ROW + " > *", "text-overflow", (1440, 480), "coming-up-text-text-overflow"),
    (_PHONE_TEST, COMING_UP_ROW + " > *", "overflow-x", (1440, 480), "coming-up-text-overflow-x"),
    (_PHONE_TEST, CLOSED_PROBE + " > summary > *", "overflow-wrap", (480,), "coming-up-closed-overflow-wrap"),
    (_PHONE_TEST, CLOSED_PROBE + " > summary > *", "overflow-x", (480,), "coming-up-closed-overflow-x"),
    (_PHONE_TEST, CLOSED_PROBE + " > summary > *", "text-overflow", (480,), "coming-up-closed-text-overflow"),
)


# The probe markup of a closed row whose title is one unbroken word, placed beside the opened row the rows above read:
# at a phone width it must break inside the word instead of being clipped.
_CLOSED_MARKUP = ('<details class="done-item coming" data-style-probe><summary><b>Coming up: ' + "W" * 60 + "</b><span>Not ready yet; the "
                  + "W" * 60 + " sprint will tell you.</span></summary></details>")


def coming_up_style_checks(row, group) -> tuple:
    """The rows that read the opened Coming up row of `coming-up` (`STYLE_STEPS`): its text whole at both
    widths, and at a phone width its reason wrapped under the question."""
    every = COMING_UP_ROW + " > *"
    return (*group("coming-up-text", COMING_UP_STATE, every,
                   (("white-space", "equals", "normal", "nowrap"), ("text-overflow", "equals", "clip", "ellipsis"),
                    ("overflow-x", "equals", "visible", "hidden")), every=True),
            row("coming-up-phone-wrap", COMING_UP_STATE, COMING_UP_ROW, "flex-wrap", "equals", "wrap", "nowrap",
                widths=(480,)),
            row("coming-up-phone-line", COMING_UP_STATE, every, "flex-basis", "equals", "100%", "auto",
                widths=(480,), every=True),
            *group("coming-up-closed", COMING_UP_STATE, CLOSED_PROBE + " > summary > *",
                   (("overflow-wrap", "equals", "anywhere", "normal"), ("overflow-x", "equals", "visible", "hidden"),
                    ("text-overflow", "equals", "clip", "ellipsis")),
                   widths=(480,), probe=_CLOSED_MARKUP, every=True))


def seed_coming_up(seed: _Seed, web: str) -> None:
    """The ready check, the sprint that names the blocker and the check blocked by it."""
    seed.check(web, 11, 3 * MINUTE)
    seed.sprint(web, "Keep the importer fast", started=30 * MINUTE, report=6 * MINUTE,
                issues=[{"issue": BLOCKER, "stage": "building"}])
    seed.check(web, 12, 4 * MINUTE, blocked_by=[BLOCKER], question="Do the hourly rows look right?")
