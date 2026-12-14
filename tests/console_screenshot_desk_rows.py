"""The picture run's `desk-rows` state: one project with seven running sprints, one for each turn the desk tells apart (#1806).

`owner/web` has a manager that failed to start (the owner's turn, in a card of 160 px: a question card is 516 px at 390, so tall
that no row would fit under it), a refused merge, a working manager, a delivery waiting its turn to merge, a quiet
sprint, a stated pause and a stated wait two hours ahead. Every row is one a base console also understands, so a base
console draws the same seven sprints as tall blocks: the before picture, where the branch draws one closed row each.
Its sprints started ten hours ago, and the stated pause and wait were reported nine hours ago, so the digest above the rows
stays short. Its issue 12 is the one `fixture.holding` puts in the merge lock, so the other sprints own other issues.

`desk-row-open` (#1794) is one running sprint on `owner/web` whose row its shot opens: a report of five titled tasks (two in
work, one queued, one landed and just finished, one held), a thread of two lead messages with a manager reply and one
declared live fault. The shot leaves the Messages and Evidence folds closed. Its titles come from the stand-in tracker.

After its picture the `desk-row-open` shot reads `ROW_OPEN_LINKS`, and `row_open_misses` judges it: all five report links are
drawn, each one at least 24 by 24 px, and so is an untitled task's link. The shot then opens End the sprint and asks a stop
(`ROW_OPEN_PARTS` after each), taps the report fold twice and then the row's head (`ROW_HEAD`, its title) twice (`ROW_OPEN_FOLD`
after each): every stopping control sits at or below the row's last part before the End fold, the fold's rule has 12 px of clear
space above it, no stopping control lies beside Tell or within 24 px under it, the second tap on either target closes the row and
hides Tell and the third opens it with Tell shown. The links and the stopping controls are read again at 390 px (`PHONE_WIDTH`,
`narrow`) whatever width the shot is, so a layout fault confined to a phone fails the run.

`desk-lanes` (#1795) is four running sprints on `owner/web`, each with one task whose engine run has a ledger under the fixture's
engine runs root (`fixture.engine_runs`, rebuilt with the fixture on every run): a run stopped for the owner's decision with an
open check beside it, a run that waited in line to merge and then met a refused merge, a run waiting on a usage limit, and (#2458) a
sprint a colleague started (`DESK_COLLEAGUE`) whose run stopped five hours ago and whose manager stalled three hours ago, so the open
stall card waits on them: its lane draws their three hours as waiting on the colleague. The lanes sit on the view's last 24 hours, so
the biggest wait is still the owner's seven. Its shot opens the first row, so the opened row's enlarged lane is drawn beside three
closed lanes. A base console draws the same rows without lanes (and without the colleague's wait): its before picture.

`spend-page` (#1796) seeds two running sprints on `owner/web` the same way (`SPEND_RUNS`, times in minutes), each with a run that waited on
checks, so the Spend page's Time section reads "Most waiting ...: checking ... across 2 sprints" and a base console draws the page without it.

`desk-busy-idle` (#2399) is a busy sprint beside a truly idle one on `owner/web`, the look the lane, the idle-hours sentences, the no-progress card
and the row's sign are judged on. The busy sprint ("Keep the importer fast") has three runs stopped with no card (`BUSY_IDLE_RUNS`, issues 31 to 33,
which a base console draws as idle), a manager session (`BUSY_MANAGER`, named by the launched short id of its `manager.started` row) read working in
two `session.seen` rows and never read idle after, a `delivery.seen` row of that session that moved ten minutes ago, and an open question card. The
idle sprint ("Try a new cache") has one stopped run (issue 51) and no session row or delivery. The event log holds the rows `console/activity.py`
folds into the busy sprint's working and delivery-moving time; each run's ledger sits under the fixture's engine runs root, as `desk-lanes`'.
The scene is shot on the desk page; its fixture also holds the spend page's rows, which one state's shot does not draw (a state is one page).

`desk-lane-pauses` (#2430) is two running sprints on `owner/web` whose lanes are about usage-limit pauses (`PAUSE_LANE_RUNS`, issues 21 and 31). The
first started 31 hours ago and its run's usage-limit wait began 30 hours ago with its deadline an hour ahead, so its one paused stretch is cut at
the window's start, fills the lane and carries "until HH:MM". The second has three ended waits, each with its deadline after its end: two narrow
ones (the first starts before the window) and one about four hours wide, whose "until" fits the closed lane at 1440 px and not at 390
(it never fits the opened lane's longer words). Its shot
opens the first sprint's row. `desk-lanes` is left as it was.

`desk-paused-delivery` (#2452) is one running sprint on `owner/web` ("Keep the importer fast") whose manager session (`PAUSED_MANAGER`, named by the launched short id of its
`manager.started` row) reads working in two `session.seen` rows and whose report states a pause ("paused") for one delivery (issue 21), while a second issue (31) has an engine
run moving under `fixture.engine_runs` (`PAUSED_DELIVERY_RUNS`, one `step_entered` row and a held lock). The sprint's row reads "moving on its own" and "Building 1 issue", and
it draws the play icon: the branch's picture. A base console reads the same rows and draws the pause icon beside the same words: the before picture. The shot is the desk page
at 1440 and 390 px with the row closed, as its icon is on the row's head.

`desk-many-rows` (#2635) is thirteen running sprints in `owner/web`, the seed for any change to the Work list: one with an open question card (it waits on
the owner), seven moving (a report minutes old, a building issue each) and five whose report states a pause (`PAUSED_ROWS`), which the phone page folds into one
"5 paused" line (ADR-console-134). `desk-many-rows-open` is the same rows with that fold tapped (`PAUSED_FOLD_SUMMARY`) at 390 px before the picture. A base
console draws the same thirteen rows with no fold: the before picture. One run (`MANY_ROWS_RUNS`, issue 102, a moving row) gives the view its `time`, so the lanes and the phone's lane line are drawn. Every row is one a base console also understands.

`FIT_READING` is the page's layout reading the fit test takes at each width.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from agent_tools.console import manager
from agent_tools.delivery import engine_ledger

from .console_screenshot_controls import END_FOLD, END_OPEN, PHONE_WIDTH, SPRINT_FOLD

if TYPE_CHECKING:
    from .console_screenshots import _Seed

MINUTE = 60.0  # console_screenshots' own constant: importing it at run time would be a cycle
DESK_ROWS_STATE = "desk-rows"
DESK_ROW_OPEN_STATE = "desk-row-open"
SPEND_PAGE_STATE = "spend-page"
DESK_LANES_STATE = "desk-lanes"
DESK_BUSY_IDLE_STATE = "desk-busy-idle"
DESK_LANE_PAUSES_STATE = "desk-lane-pauses"
DESK_PAUSED_DELIVERY_STATE = "desk-paused-delivery"
DESK_MANY_ROWS_STATE = "desk-many-rows"
DESK_MANY_ROWS_OPEN_STATE = "desk-many-rows-open"
PAUSED_FOLD_SUMMARY = "#projects details.paused-fold > summary"  # the phone's one line for the paused rows (#2635)
PAUSED_DELIVERY_TITLE = "Keep the importer fast"
PAUSED_MANAGER = "5a1b2c3d-0000-4000-8000-0000000000b2"
DESK_BUSY_TITLE = "Keep the importer fast"
DESK_IDLE_TITLE = "Try a new cache"
BUSY_MANAGER = "5a1b2c3d-0000-4000-8000-0000000000b1"
SPRINT_COUNT = 7
WAIT_AHEAD = 2 * 3600.0
MANY_OWNER = 1
MANY_MOVING = 7
MANY_PAUSED = 5
MANY_TITLES = [f"Sprint {n:02d} of the many" for n in range(1, MANY_OWNER + MANY_MOVING + MANY_PAUSED + 1)]
DESK_MILESTONES = {"Speed up the nightly build": "the cached build",
                   "Tidy the release notes": "the notes page",
                   **{title: f"part {n}" for n, title in enumerate(MANY_TITLES, 1)}}
_REFUSED = "merge refused: the checks failed"
_QUIET = 45 * MINUTE
_STUCK = 65 * MINUTE  # past the hour a quiet sprint reads may be stuck
LONG_AGO = 10 * 3600.0  # past the digest's eight hours

# Each running row's top and bottom in the page, how many folds are open and where the last owner card ends.
FIT_READING = """() => {
  const rect = (node) => {
    const r = node.getBoundingClientRect();
    const style = getComputedStyle(node);
    return { top: r.top, bottom: r.bottom, width: r.width, shown: style.display !== 'none' && style.visibility === 'visible' };
  };
  const cards = [...document.querySelectorAll('#inbox article.card, #inbox li.row')].filter((n) => n.getClientRects().length > 0);
  return {
    scroll: window.scrollY,
    open_folds: document.querySelectorAll('li.sprint details[open]').length,
    owner_bottom: Math.max(0, ...cards.map((n) => n.getBoundingClientRect().bottom)),
    rows: [...document.querySelectorAll('li.sprint')].map(rect),
  };
}"""


REPORT_TASKS = 5  # the report tasks `seed_desk_row_open` seeds
LINK_FLOOR = 24

# Every drawn report issue link's box, and the box of an untitled task's link, which the fixture does not draw (each of its
# tasks has a title): the expression adds that one to the first group, measures it and takes it away again.
ROW_OPEN_LINKS = """() => {
  const box = (node) => { const r = node.getBoundingClientRect(); return { width: r.width, height: r.height }; };
  const drawn = (node) => node.getClientRects().length > 0 && getComputedStyle(node).visibility !== 'hidden';
  const links = [...document.querySelectorAll('#projects li.sprint .sprint-report a.report-issue')].filter(drawn).map(box);
  const group = document.querySelector('#projects li.sprint .sprint-report .report-group');
  let probe = null;
  if (group) {
    const task = document.createElement('span');
    task.className = 'report-task';
    const link = document.createElement('a');
    link.className = 'report-issue';
    link.textContent = '#7';
    link.href = 'https://example.test/7';
    task.appendChild(link);
    group.appendChild(task);
    probe = box(link);
    task.remove();
  }
  return { links: links, probe: probe };
}"""


STOPS_BY_PHASE = {"end": {"stop", "withdraw"}, "asking": {"stop-ask", "stop-confirm", "stop-cancel", "withdraw"}}
CLEAR_SPACE = 12
TELL_GAP = 24

# The top and bottom of Tell, of the row's last part before the End fold (its `previousElementSibling`), of the End fold, and
# of every drawn stopping control. The controls are selected from the row, not from the End fold, so one drawn outside the fold
# is still measured. `cls` is the control's first class.
ROW_OPEN_PARTS = """() => {
  const drawn = (node) => node.getClientRects().length > 0 && getComputedStyle(node).visibility !== 'hidden';
  const span = (node) => { if (!node) return null; const r = node.getBoundingClientRect(); return { top: r.top, bottom: r.bottom }; };
  const more = document.querySelector('#projects li.sprint details.sprint-more');
  const stops = [...document.querySelectorAll(
    '#projects li.sprint :is(button.stop, .stop-ask, button.stop-confirm, button.stop-cancel, button.withdraw)')].filter(drawn)
    .map((node) => ({ cls: node.classList[0], ...span(node) }));
  return {
    tell: span(document.querySelector('#projects li.sprint .sprint-detail > .sprint-acts')),
    before: span(more && more.previousElementSibling),
    more: span(more),
    stops: stops,
  };
}"""

# Whether the sprint's own fold is open and whether Tell is drawn. A closed fold's body keeps client rects in Chromium, so Tell
# counts as drawn only when `checkVisibility` agrees.
ROW_OPEN_FOLD = """() => ({
  open: document.querySelector('#projects li.sprint details.sprint-detail').open,
  tell_shown: [...document.querySelectorAll('#projects li.sprint .sprint-acts')].some(
    (node) => node.getClientRects().length > 0 && node.checkVisibility()),
})"""


ROW_HEAD = "#projects li.sprint .sp-head .title-line"  # the row's visible head, outside the fold: a tap on its title
ROW_OPEN_STOP = "#projects li.sprint button.stop"
ROW_OPEN_CANCEL = "#projects li.sprint button.stop-cancel"


def read_row_open(page, height: int) -> dict:
    """The opened row's report links, then its stop controls after End the sprint opens and while a stop is asked, then the fold
    after a second and a third tap on its summary and after a fourth and a fifth on the row's head. It then resizes the page to
    `PHONE_WIDTH` (`height` tall) and reads the links and the stop controls again there (`narrow`): while the stop is still asked,
    then after Cancel brings Stop and report back. It clicks through the row, so it is the last reading of the shot."""
    reading = page.evaluate(ROW_OPEN_LINKS)
    page.click(END_FOLD)
    page.wait_for_selector(END_OPEN)
    reading["end"] = page.evaluate(ROW_OPEN_PARTS)
    page.click(ROW_OPEN_STOP)
    page.wait_for_selector("#projects li.sprint .stop-ask")
    reading["asking"] = page.evaluate(ROW_OPEN_PARTS)
    page.click(SPRINT_FOLD)
    reading["shut"] = page.evaluate(ROW_OPEN_FOLD)
    page.click(SPRINT_FOLD)
    reading["reopened"] = page.evaluate(ROW_OPEN_FOLD)
    page.click(ROW_HEAD)
    reading["head_shut"] = page.evaluate(ROW_OPEN_FOLD)
    page.click(ROW_HEAD)
    reading["head_reopened"] = page.evaluate(ROW_OPEN_FOLD)
    page.set_viewport_size({"width": PHONE_WIDTH, "height": height})
    narrow = page.evaluate(ROW_OPEN_LINKS)
    narrow["asking"] = page.evaluate(ROW_OPEN_PARTS)
    page.click(ROW_OPEN_CANCEL)
    page.wait_for_selector(ROW_OPEN_STOP)
    narrow["end"] = page.evaluate(ROW_OPEN_PARTS)
    reading["narrow"] = narrow
    return reading


def stop_misses(phase: str, parts: dict, at: str = "") -> list[str]:
    """What a `ROW_OPEN_PARTS` reading of one phase gets wrong about where the stopping controls sit; `at` leads each miss."""
    missing = [name for name in ("tell", "before", "more") if parts[name] is None]
    if missing:
        return [f"{at}{phase}: the row has no {name} part" for name in missing]
    tell, before, more, stops = parts["tell"], parts["before"], parts["more"], parts["stops"]
    misses = []
    classes = {stop["cls"] for stop in stops}
    if classes != STOPS_BY_PHASE[phase]:
        misses.append(f"{at}{phase}: stop controls are {sorted(classes)}, not {sorted(STOPS_BY_PHASE[phase])}")
    if more["top"] - before["bottom"] < CLEAR_SPACE:
        misses.append(f"{at}{phase}: only {more['top'] - before['bottom']:g} px of clear space above the End fold, under {CLEAR_SPACE}")
    for stop in stops:
        where = f"{stop['top']:g}-{stop['bottom']:g} px"
        if stop["top"] < before["bottom"]:
            misses.append(f"{at}{phase}: stop {stop['cls']} at {where} sits above the last part before the End fold, "
                          f"which ends at {before['bottom']:g} px")
        if not (stop["bottom"] <= tell["top"] or stop["top"] >= tell["bottom"] + TELL_GAP):
            misses.append(f"{at}{phase}: stop {stop['cls']} at {where} is beside or under Tell at {tell['top']:g}-{tell['bottom']:g} px")
    return misses


def layout_misses(reading: dict, at: str = "") -> list[str]:
    """What a reading's report links and stop controls get wrong at the width it was taken; `at` (such as "at 390 px: ") leads each miss."""
    links = reading["links"]
    probe = reading["probe"]
    misses = []
    if len(links) != REPORT_TASKS:
        misses.append(f"{at}{len(links)} report links shown, not {REPORT_TASKS}")
    misses += [f"{at}report link {link['width']:g}x{link['height']:g} px" for link in links
               if link["width"] < LINK_FLOOR or link["height"] < LINK_FLOOR]
    if probe is None:
        misses.append(f"{at}no report group for an untitled link")
    elif probe["width"] < LINK_FLOOR or probe["height"] < LINK_FLOOR:
        misses.append(f"{at}untitled report link {probe['width']:g}x{probe['height']:g} px")
    for phase in STOPS_BY_PHASE:
        misses += stop_misses(phase, reading[phase], at)
    return misses


def row_open_misses(reading: dict) -> tuple[str, ...]:
    """What the opened row gets wrong in a `read_row_open` reading, at the shot's width and at `PHONE_WIDTH` (`narrow`, whose
    misses begin "at 390 px: "): a missing or small report link, a stopping control above the last part before the End fold or
    beside or under Tell, no clear space above the fold's rule; and, at the shot's width, a second tap on the report fold or on
    the row's head that does not close the row and hide Tell, or a third that does not open it with Tell shown."""
    misses = layout_misses(reading)
    narrow = reading.get("narrow")
    if narrow is None:
        misses.append(f"no reading at {PHONE_WIDTH} px")
    else:
        misses += layout_misses(narrow, f"at {PHONE_WIDTH} px: ")
    for target, shut, reopened in (("report fold", "shut", "reopened"), ("row's head", "head_shut", "head_reopened")):
        if reading[shut] != {"open": False, "tell_shown": False}:
            misses.append(f"a second tap on the {target} leaves {reading[shut]}, not a closed row with no Tell")
        if reading[reopened] != {"open": True, "tell_shown": True}:
            misses.append(f"a third tap on the {target} leaves {reading[reopened]}, not an open row with Tell shown")
    return tuple(misses)


def open_paused_fold(page) -> None:
    """Tap the phone's paused fold when its summary is drawn, so the paused rows' summaries can be tapped; a wide page draws no summary (ADR-console-134)."""
    summary = page.locator(PAUSED_FOLD_SUMMARY)
    if summary.count() > 0 and summary.first.is_visible():
        summary.first.click()


def whole_rows(rows: list[dict], floor: float, screen: float) -> list[dict]:
    """The `FIT_READING` rows drawn in full between `floor` and `screen`: shown, with a positive width and height."""
    return [r for r in rows if r["shown"] and r["width"] > 0 and r["bottom"] > r["top"]
            and r["top"] >= floor and r["bottom"] <= screen]


def seed_desk_rows(seed: _Seed, web: str) -> None:
    """The seven sprints, each reporting its own issues; the one waiting for the merge lock owns issue 12."""
    seed.failed_start(web, "Add resumable uploads", 3 * MINUTE)
    seed.sprint(web, "Fix the settings page", started=LONG_AGO, report=6 * MINUTE,
                report_extra={"status": _REFUSED}, issues=[{"issue": 21, "stage": "building"}])
    seed.sprint(web, "Keep the importer fast", started=LONG_AGO, report=4 * MINUTE,
                issues=[{"issue": 31, "stage": "building"}, {"issue": 32, "stage": "queued"}])
    seed.sprint(web, "Retire the old exporter", started=LONG_AGO, report=_QUIET,
                issues=[{"issue": 12, "stage": "building"}, {"issue": 13, "stage": "queued"}])
    # Its one issue is held, no open one: a sprint quiet for the hour with open work also raises the held-work owner card (`card_entries.HELD_AFTER_MS`),
    # a second card above the rows that pushes the first row past the 900 px of the phone's first screen.
    seed.sprint(web, "Try a new cache", started=LONG_AGO, report=_STUCK, issues=[{"issue": 51, "stage": "held"}])
    seed.sprint(web, "Speed up the nightly build", started=LONG_AGO, report=LONG_AGO - 3600,
                report_extra={"paused": "the lead freed its account for a release"},
                issues=[{"issue": 61, "stage": "building"}])
    seed.sprint(web, "Tidy the release notes", started=LONG_AGO, report=LONG_AGO - 3600,
                report_extra={"wait_until": datetime.fromtimestamp(seed.now_s + WAIT_AHEAD, timezone.utc).isoformat(
                    timespec="microseconds"), "wait_reason": "the daily verification workflow"},
                issues=[{"issue": 71, "stage": "building"}])


def seed_desk_many_rows(seed: _Seed, web: str) -> None:
    """Thirteen sprints, each reporting an issue of its own (101 to 113): one with an open question card, seven moving, five paused."""
    owner, moving, paused = (MANY_TITLES[:MANY_OWNER], MANY_TITLES[MANY_OWNER:MANY_OWNER + MANY_MOVING],
                             MANY_TITLES[MANY_OWNER + MANY_MOVING:])
    for n, title in enumerate(MANY_TITLES, 101):
        issues = [{"issue": n, "stage": "building"}]
        if title in owner:
            seed.sprint(web, title, started=LONG_AGO, report=4 * MINUTE, asks=True, issues=issues)
        elif title in moving:
            seed.sprint(web, title, started=LONG_AGO, report=4 * MINUTE, issues=issues)
        else:
            seed.sprint(web, title, started=LONG_AGO, report=LONG_AGO - 3600,
                        report_extra={"paused": "the lead freed its account for a release"}, issues=issues)


def seed_desk_row_open(seed: _Seed, web: str) -> None:
    """One running sprint: five titled tasks (21 landed since the last report), a thread with a reply and one live fault."""
    building = [{"issue": 41, "stage": "building"}, {"issue": 42, "stage": "building"},
                {"issue": 23, "stage": "queued"}, {"issue": 21, "stage": "building"}, {"issue": 24, "stage": "held"}]
    sid, goal = seed.sprint(web, "Fix the settings page", started=40 * MINUTE, report=10 * MINUTE, issues=building,
                            then=(2 * MINUTE, [{**row, "stage": "landed"} if row["issue"] == 21 else row
                                               for row in building]))
    seed.message(web, sid, goal, sent=8 * MINUTE, read=7 * MINUTE, replied=6 * MINUTE)
    seed.message(web, sid, goal, sent=4 * MINUTE, read=3 * MINUTE, replied=3 * MINUTE - 30)
    seed.put(MINUTE, "fault.declared", web, {"sprint_id": sid, "goal": goal, "fault": {
        "issue": 21, "observed": "saving the settings form drops the billing address", "when": "12:10 UTC today",
        "proven": "a saved form read back from the production database"}})


HOUR = 3600.0
# The engine runs of the `desk-lanes` sprints, by the issue each owns: its events as (hours before now, event). Every
# run has a live engine (this process holds its lock), so an open stop or wait runs to now.
LANE_RUNS = {
    21: [(10, {"event": "step_entered", "stage": "setup", "step": "claim", "visit": 1}),
         (9, {"event": "step_entered", "stage": "building", "step": "build", "visit": 1}),
         (7.5, {"event": "step_entered", "stage": "final review", "step": "review", "visit": 1}),
         (7, {"event": "stop_reached", "need": "owner-decision", "step": "review", "stop": "claim-lost"})],
    31: [(9, {"event": "step_entered", "stage": "building", "step": "build", "visit": 1}),
         (5, {"event": "step_entered", "stage": "landing", "step": "land", "visit": 1}),
         (4, {"event": "wait_started", "wait": "lock", "until": None}),
         (2.5, {"event": "wait_ended", "wait": "lock"})],
    51: [(8, {"event": "step_entered", "stage": "building", "step": "build", "visit": 1}),
         (6, {"event": "step_entered", "stage": "verifying", "step": "verify", "visit": 1}),
         (2, {"event": "wait_started", "wait": "usage-limit", "until": ("ahead", 1)})],
    61: [(8, {"event": "step_entered", "stage": "building", "step": "build", "visit": 1}),
         (5, {"event": "stop_reached", "need": "retry", "step": "build", "stop": "claim-lost"})],
}
DESK_COLLEAGUE = "colleague@example.invalid"  # who started the `desk-lanes` fourth sprint


_STOP = {"event": "stop_reached", "need": "retry", "step": "build", "stop": "claim-lost"}
_BUILD = {"event": "step_entered", "stage": "building", "step": "build", "visit": 1}
# The `desk-busy-idle` runs, by issue, in hours before now: each one stopped with a retry need and no card, so a console that reads
# only the runs draws every one of them idle from its stop to now.
BUSY_IDLE_RUNS = {31: [(10, _BUILD), (8, _STOP)], 32: [(9, _BUILD), (7, _STOP)], 33: [(8, _BUILD), (6, _STOP)],
                  51: [(9, _BUILD), (5, _STOP)]}


# The `desk-paused-delivery` run, by issue, in hours before now: issue 31's build is under way (no stop, no wait), so it moves.
PAUSED_DELIVERY_RUNS = {31: [(0.2, _BUILD)]}
# The `desk-many-rows` run: issue 102's build, under way for three hours, so the view carries `time` and the phone page draws the lane line (#2635).
MANY_ROWS_RUNS = {102: [(3, _BUILD)]}


_WAIT = {"event": "wait_started", "wait": "usage-limit"}
_WAIT_END = {"event": "wait_ended", "wait": "usage-limit"}
# The `desk-lane-pauses` runs, by issue, in hours before now. `("ahead", h)` is `h` hours from now, a negative `h` a deadline already past: sprint A's
# one wait began 30 hours ago and ends an hour ahead; sprint B's three ended before their deadlines, with build steps between them.
PAUSE_LANE_RUNS = {
    21: [(31, _BUILD), (30, {**_WAIT, "until": ("ahead", 1)})],
    31: [(26, _BUILD), (24.2, {**_WAIT, "until": ("ahead", -23.5)}), (23.9, _WAIT_END),
         (23.5, _BUILD), (9, {**_WAIT, "until": ("ahead", -4.5)}), (5, _WAIT_END),
         (4.5, _BUILD), (3, {**_WAIT, "until": ("ahead", -2.5)}), (2.8, _WAIT_END),
         (2.5, _BUILD)],
}


def _stamp(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# The engine runs of the `spend-page` sprints (#1796), in the same shape with each time in minutes before now: the first sprint
# reports issue 12 and the second issue 22, and each waited on checks, so the Time section's sentence names checking across two sprints.
SPEND_RUNS = {
    12: [(18, {"event": "step_entered", "stage": "building", "step": "build", "visit": 1}),
         (14, {"event": "wait_started", "wait": "checks", "until": None}),
         (3, {"event": "wait_ended", "wait": "checks"})],
    22: [(17, {"event": "step_entered", "stage": "building", "step": "build", "visit": 1}),
         (10, {"event": "wait_started", "wait": "checks", "until": None}),
         (5, {"event": "wait_ended", "wait": "checks"}),
         (3, {"event": "stop_reached", "need": "owner-decision", "step": "review", "stop": "claim-lost"})],
}


_HELD_LOCKS: list[int] = []  # the lock descriptors stay open for the life of the process, as a running engine's does


def write_lane_runs(root: Path, project: str, now_s: float, runs: dict = LANE_RUNS, unit: float = HOUR, *,
                    tracker: str | None = None) -> None:
    """One run ledger per issue of `runs` under `root`: `run.json` (with `tracker` if given), events, a held lock."""
    root.mkdir(parents=True, exist_ok=True)
    for issue, events in runs.items():
        first = now_s - events[0][0] * unit
        name = f"{issue}-{_stamp(first).replace('-', '').replace(':', '')}-ab12"
        run = root / name
        run.mkdir()
        document = {
            "host": "x", "inputs": {}, "issue": issue, "platform_revision": "x", "procedure": "x", "project": project,
            "run": name, "sequence": issue, "started": _stamp(first)}
        if tracker is not None:
            document["tracker"] = tracker
        (run / "run.json").write_text(json.dumps(document, separators=(",", ":")))
        lines = []
        for ago, event in events:
            until = event.get("until")
            if isinstance(until, tuple):
                event = {**event, "until": _stamp(now_s + until[1] * unit)}
            lines.append(json.dumps({"at": _stamp(now_s - ago * unit), **event}, sort_keys=True, separators=(",", ":")))
        (run / "events.jsonl").write_text("\n".join(lines) + "\n")
        # A poll reads the lock as `engine status` does, so a file naming this process is no engine unless it holds the lock (#2328).
        _HELD_LOCKS.append(engine_ledger.take_run_lock(run, _stamp(first)))


def seed_desk_lanes(seed: _Seed, web: str) -> None:
    """The four sprints, each reporting the one issue whose ledger `write_lane_runs` writes; the first has an open check of the owner's.
    The colleague's (with a manager that stalled three hours ago, an open card on them, under the owner's seven hours) is seeded first
    so the owner's sprint still leads the Work column and its row is the one the shot opens."""
    sid, _ = seed.sprint(web, "Tidy the release notes", started=8 * HOUR, report=5 * HOUR, issues=[{"issue": 61, "stage": "building"}],
                         by=DESK_COLLEAGUE)
    seed.put(3 * HOUR, "manager.stalled", web, {"sprint_id": sid, "reason": "the manager did not answer"})
    seed.sprint(web, "Fix the settings page", started=11 * HOUR, report=6 * HOUR, issues=[{"issue": 21, "stage": "building"}])
    seed.check(web, 21, 7 * HOUR)
    seed.sprint(web, "Keep the importer fast", started=10 * HOUR, report=1.5 * HOUR,
                report_extra={"status": _REFUSED}, issues=[{"issue": 31, "stage": "building"}])
    seed.sprint(web, "Try a new cache", started=9 * HOUR, report=2 * HOUR, issues=[{"issue": 51, "stage": "building"}])


def seed_desk_lane_pauses(seed: _Seed, web: str) -> None:
    """The two sprints, each reporting the one issue whose ledger `write_lane_runs` writes from `PAUSE_LANE_RUNS`."""
    seed.sprint(web, "Fix the settings page", started=31 * HOUR, report=HOUR, issues=[{"issue": 21, "stage": "building"}])
    seed.sprint(web, "Keep the importer fast", started=27 * HOUR, report=HOUR, issues=[{"issue": 31, "stage": "building"}])


def seed_spend_page_sprint(seed: _Seed, web: str) -> tuple[str, ...]:
    """The `spend-page` state's second sprint, reporting issue 22 whose ledger `SPEND_RUNS` writes."""
    return (seed.sprint(web, "Keep the importer fast", started=19 * MINUTE, report=2 * MINUTE,
                        issues=[{"issue": 22, "stage": "building"}])[0],)


def seed_desk_busy_idle(seed: _Seed, web: str, web_root: str) -> None:
    """The busy sprint (issues 31 to 33, an open question card, its manager's working readings and a delivery that moved ten minutes
    ago) and the idle one (issue 51), whose ledgers `write_lane_runs` writes from `BUSY_IDLE_RUNS`."""
    sid, _ = seed.sprint(web, DESK_BUSY_TITLE, started=11 * HOUR, report=30 * MINUTE, asks=True,
                         issues=[{"issue": issue, "stage": "building"} for issue in (31, 32, 33)], short_id=BUSY_MANAGER[:8])
    seed.sprint(web, DESK_IDLE_TITLE, started=10 * HOUR, report=3 * HOUR, issues=[{"issue": 51, "stage": "building"}])
    for ago in (6 * HOUR, 2 * HOUR):
        seed.put(ago, "session.seen", web, {"session_id": BUSY_MANAGER, "cwd": web_root, "repo": web_root,
                                            "state": "working", "name": manager.session_name(web, sid)})
    seed.put(10 * MINUTE, "delivery.seen", web, {
        "session_id": BUSY_MANAGER, "run_id": "wf_busy", "moved_ms": int((seed.now_s - 10 * MINUTE) * 1000),
        "issues": [{"issue": 31, "stage": "building", "task": None, "tasks": None, "locking": False}]})


def seed_desk_paused_delivery(seed: _Seed, web: str, web_root: str) -> None:
    """The one sprint: a report that states a pause for issue 21 beside issue 31, whose ledger `write_lane_runs` writes from
    `PAUSED_DELIVERY_RUNS`, and a manager session read working."""
    sid, _ = seed.sprint(web, PAUSED_DELIVERY_TITLE, started=3 * HOUR, report=30 * MINUTE,
                         report_extra={"paused": "the lead paused issue 21 for a release"},
                         issues=[{"issue": 21, "stage": "building"}, {"issue": 31, "stage": "building"}],
                         short_id=PAUSED_MANAGER[:8])
    for ago in (2 * HOUR, 5 * MINUTE):
        seed.put(ago, "session.seen", web, {"session_id": PAUSED_MANAGER, "cwd": web_root, "repo": web_root,
                                            "state": "working", "name": manager.session_name(web, sid)})
