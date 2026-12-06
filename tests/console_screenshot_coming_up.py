"""The picture run's `coming-up` state: one owner check he can act on and two items that are not ready.

`owner/web` has a running sprint whose report names blocker 40, an answerable check on 11, a second check on 12
and a decision on 13 with the options '80' and '8080', the last two carrying `blocked_by: [40]`. The branch's
console says "1 card needs you" with one card and two quiet Coming up lines; a base console, which ignores
`blocked_by`, says "3 cards need you" with three cards: the before picture. After the style reads the shot
opens the decision's line, clicks its second option and reads where the focus is after the redraw (#2260).
"""
from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_tools.console import inbox

if TYPE_CHECKING:
    from .console_screenshots import _Seed

MINUTE = 60.0  # console_screenshots' own constant: importing it at run time would be a cycle
COMING_UP_STATE = "coming-up"
COMING_UP_ROW = "#inbox details.coming > summary"
COMING_UP_CLOSED_ROW = "#inbox details.coming:not([open]) > summary"  # clicked after the first row opened: the other row
CLOSED_PROBE = "details.done-item.coming[data-style-probe]"
BLOCKER = 40
# The not-ready decision whose second option the focus reading chooses (the seed gives it the options '80' and '8080'):
# its Coming up row's `data-key` (`coming:` + the item's project and key), the chosen option's index among the row's
# options and its text.
CHOSEN_ROW_KEY = "coming:owner/web#owner/web#13/9003"
CHOSEN_INDEX = 1
CHOSEN_TEXT = "8080"
CHOSEN_ROW = f'details[data-key="{CHOSEN_ROW_KEY}"]'
CHOSEN_OPTION = CHOSEN_ROW + f" button.opt >> nth={CHOSEN_INDEX}"
# `document.activeElement` as `coming_up_focus_misses` reads it: whether it is the chosen option as the page redrew it
# (the row's controls queried again after the redraw), the Coming up row holding it (null when none does) and its text.
COMING_UP_FOCUS = """(() => {
  const active = document.activeElement;
  let row = active;
  while (row && !(row.tagName === "DETAILS" && row.className.includes("coming"))) row = row.parentNode;
  const label = active.querySelector(".ot") || active;
  return { chosen: active === document.querySelectorAll(%s)[%d], key: row ? row.dataset.key : null,
           text: label.textContent.trim() };
})()""" % (json.dumps(CHOSEN_ROW + " button.opt"), CHOSEN_INDEX)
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


def shows_coming_up() -> bool:
    """Whether this console lists a not-ready item in Coming up (a base commit's `inbox` has no `split_not_ready`)."""
    return hasattr(inbox, "split_not_ready")


def coming_up_focus_misses(reading: dict) -> tuple[str, ...]:
    """What the focus gets wrong after the chosen option of a Coming up decision was clicked and the page redrew.

    `reading` is what `COMING_UP_FOCUS` returns: `chosen` (the focus is the redrawn chosen option), `key` (the
    `data-key` of the Coming up row holding the focus, None when none does) and `text`. One miss, naming the chosen
    option, when the focus is not on it: another option, another row, or no row at all."""
    if reading["chosen"]:
        return ()
    held = "no Coming up row" if reading["key"] is None else f"{reading['text']!r} of {reading['key']}"
    return (f"coming-up-focus: the focus is on {held}, not on the chosen option {CHOSEN_TEXT!r} "
            f"(option {CHOSEN_INDEX}) of {CHOSEN_ROW_KEY}",)


def coming_up_focus(page) -> tuple[str, ...]:
    """The focus misses of the opened `coming-up` page: none on a console without Coming up, one when it lacks the chosen row.

    A console that lists not-ready items must draw the seeded decision's line: a page without it misses, so a changed
    key or a page drawing only the blocked check never turns the reading off. Otherwise open that line, focus and click
    its second option, wait for the redraw and judge where the focus is. The click only picks the option: nothing is
    pressed that would send an answer. The redrawn option carries `aria-pressed="true"`, so the read waits for the
    page's own redraw, never for a timer."""
    if not shows_coming_up():
        return ()
    if page.query_selector(CHOSEN_ROW) is None:
        return (f"coming-up-focus: the page draws no Coming up row {CHOSEN_ROW_KEY} to choose an option in",)
    if page.query_selector(CHOSEN_ROW + "[open]") is None:
        page.click(CHOSEN_ROW + " > summary")
    page.focus(CHOSEN_OPTION)
    page.click(CHOSEN_OPTION)
    page.wait_for_selector(CHOSEN_ROW + ' button.opt[aria-pressed="true"]')
    return coming_up_focus_misses(page.evaluate(COMING_UP_FOCUS))


def seed_coming_up(seed: _Seed, web: str) -> None:
    """The ready check, the sprint that names the blocker, the check blocked by it and a blocked decision with two options."""
    seed.check(web, 11, 3 * MINUTE)
    seed.sprint(web, "Keep the importer fast", started=30 * MINUTE, report=6 * MINUTE,
                issues=[{"issue": BLOCKER, "stage": "building"}])
    seed.check(web, 12, 4 * MINUTE, blocked_by=[BLOCKER], question="Do the hourly rows look right?")
    seed.put(5 * MINUTE, "inbox.seen", web, {
        "key": f"{web}#13/9003", "project_id": web, "repo": web, "issue": 13, "comment_id": 9003,
        "url": f"https://github.com/{web}/issues/13#issuecomment-9003", "reason": "decision", "kind": "decision",
        "question": "Which port should the importer use?", "detail": "", "check_id": "", "items": [], "answers": [],
        "questions": [{"question": "Which port should the importer use?", "options": ["80", CHOSEN_TEXT],
                       "chosen": None, "recommended": None}],
        "paid": False, "confirm": "", "answered": False, "held_work": 1, "blocking": [], "version": "v1",
        "blocked_by": [BLOCKER]})
