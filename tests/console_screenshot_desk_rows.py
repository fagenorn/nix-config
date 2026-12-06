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

`desk-lanes` (#1795) is three running sprints on `owner/web`, each with one task whose engine run has a ledger under the fixture's
engine runs root (`fixture.engine_runs`, rebuilt with the fixture on every run): a run stopped for the owner's decision with an
open check beside it, a run that waited in line to merge and then met a refused merge, and a run waiting on a usage limit. The lanes
sit on the view's last 24 hours, so the biggest wait is the owner's seven. Its shot opens the first row, so the opened row's
enlarged lane is drawn beside two closed lanes. A base console draws the same three rows without lanes: its before picture.

`spend-page` (#1796) seeds two running sprints on `owner/web` the same way (`SPEND_RUNS`, times in minutes), each with a run that waited on
checks, so the Spend page's Time section reads "Most waiting ...: checking ... across 2 sprints" and a base console draws the page without it.

`LANE_TONE_READING` (#2310) is the lane colours the desk-lanes console draws, and `lane_tone_misses` judges them: the three working tones
(building, in review, checking) are at least `TONE_GAP` apart in CIELAB (ΔE76) from each other and from the merge, lead, idle and owner colours
and the pause hatch's two stops, and each sits in the green-to-teal hue band.

`FIT_READING` is the page's layout reading the fit test takes at each width.
"""
from __future__ import annotations

import json
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from .console_screenshot_controls import END_FOLD, END_OPEN, PHONE_WIDTH, SPRINT_FOLD

if TYPE_CHECKING:
    from .console_screenshots import _Seed

MINUTE = 60.0  # console_screenshots' own constant: importing it at run time would be a cycle
DESK_ROWS_STATE = "desk-rows"
DESK_ROW_OPEN_STATE = "desk-row-open"
SPEND_PAGE_STATE = "spend-page"
DESK_LANES_STATE = "desk-lanes"
SPRINT_COUNT = 7
WAIT_AHEAD = 2 * 3600.0
DESK_MILESTONES = {"Speed up the nightly build": "the cached build",
                   "Tidy the release notes": "the notes page"}
_REFUSED = "merge refused: the checks failed"
_QUIET = 45 * MINUTE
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
    seed.sprint(web, "Try a new cache", started=LONG_AGO, report=_QUIET, issues=[{"issue": 51, "stage": "building"}])
    seed.sprint(web, "Speed up the nightly build", started=LONG_AGO, report=LONG_AGO - 3600,
                report_extra={"paused": "the lead freed its account for a release"},
                issues=[{"issue": 61, "stage": "building"}])
    seed.sprint(web, "Tidy the release notes", started=LONG_AGO, report=LONG_AGO - 3600,
                report_extra={"wait_until": datetime.fromtimestamp(seed.now_s + WAIT_AHEAD, timezone.utc).isoformat(
                    timespec="microseconds"), "wait_reason": "the daily verification workflow"},
                issues=[{"issue": 71, "stage": "building"}])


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


def write_lane_runs(root: Path, project: str, now_s: float, runs: dict = LANE_RUNS, unit: float = HOUR) -> None:
    """One run ledger per issue of `runs` under `root` (times in `unit`s before now): its `run.json`, its `events.jsonl` and a lock this process holds."""
    root.mkdir(parents=True, exist_ok=True)
    for issue, events in runs.items():
        first = now_s - events[0][0] * unit
        name = f"{issue}-{_stamp(first).replace('-', '').replace(':', '')}-ab12"
        run = root / name
        run.mkdir()
        (run / "run.json").write_text(json.dumps({
            "host": "x", "inputs": {}, "issue": issue, "platform_revision": "x", "procedure": "x", "project": project,
            "run": name, "sequence": issue, "started": _stamp(first)}, separators=(",", ":")))
        lines = []
        for ago, event in events:
            until = event.get("until")
            if isinstance(until, tuple):
                event = {**event, "until": _stamp(now_s + until[1] * unit)}
            lines.append(json.dumps({"at": _stamp(now_s - ago * unit), **event}, sort_keys=True, separators=(",", ":")))
        (run / "events.jsonl").write_text("\n".join(lines) + "\n")
        (run / "lock").write_text(json.dumps({"pid": os.getpid(), "started": _stamp(first)}, separators=(",", ":")))


def seed_desk_lanes(seed: _Seed, web: str) -> None:
    """The three sprints, each reporting the one issue whose ledger `write_lane_runs` writes; the first has an open check of the owner's."""
    seed.sprint(web, "Fix the settings page", started=11 * HOUR, report=6 * HOUR, issues=[{"issue": 21, "stage": "building"}])
    seed.check(web, 21, 7 * HOUR)
    seed.sprint(web, "Keep the importer fast", started=10 * HOUR, report=1.5 * HOUR,
                report_extra={"status": _REFUSED}, issues=[{"issue": 31, "stage": "building"}])
    seed.sprint(web, "Try a new cache", started=9 * HOUR, report=2 * HOUR, issues=[{"issue": 51, "stage": "building"}])


def seed_spend_page_sprint(seed: _Seed, web: str) -> tuple[str, ...]:
    """The `spend-page` state's second sprint, reporting issue 22 whose ledger `SPEND_RUNS` writes."""
    return (seed.sprint(web, "Keep the importer fast", started=19 * MINUTE, report=2 * MINUTE,
                        issues=[{"issue": 22, "stage": "building"}])[0],)


WORKING_TONES = ("lane-build", "lane-review", "lane-checks")
OTHER_TONES = ("lane-merge", "lane-lead", "lane-idle", "lane-owner")
TONE_GAP = 25.0  # CIELAB ΔE76, the least distance between two lane colours that must read as different
HUE_BAND = (100.0, 200.0)  # CIELAB hue angle in degrees: the green-to-teal arc that is the one working family

# Every legend swatch's and every drawn stretch's computed background colour, by its bucket class (the lane-* class that is not
# `lane-work`), and the colour stops of the pause hatch (a gradient, so read from the swatch's background image).
LANE_TONE_READING = """() => {
  const bucket = (node) => [...node.classList].find((c) => c.startsWith('lane-') && !['lane-swatch', 'lane-stretch', 'lane-work'].includes(c));
  const colours = (selector) => [...document.querySelectorAll(selector)].map((n) => ({ bucket: bucket(n), colour: getComputedStyle(n).backgroundColor }));
  const hatch = document.querySelector('i.lane-swatch.lane-pause');
  const image = hatch ? getComputedStyle(hatch).backgroundImage : '';
  return { swatches: colours('i.lane-swatch'), stretches: colours('span.lane-stretch'),
           pause: [...new Set(image.match(/rgba?\\([^)]*\\)/g) || [])] };
}"""

_RGB = re.compile(r"rgba?\(\s*(\d+)[ ,]+(\d+)[ ,]+(\d+)")


def _lab(colour: str) -> tuple[float, float, float]:
    """The CIELAB (D65) of a computed `rgb(r, g, b)` colour."""
    match = _RGB.match(colour)
    if match is None:
        raise ValueError(f"not an rgb colour: {colour!r}")
    linear = [((v / 255 + 0.055) / 1.055) ** 2.4 if v / 255 > 0.04045 else v / 255 / 12.92 for v in map(int, match.groups())]
    r, g, b = linear
    xyz = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b, 0.2126729 * r + 0.7151522 * g + 0.0721750 * b,
           0.0193339 * r + 0.1191920 * g + 0.9503041 * b)
    f = [t ** (1 / 3) if t > 216 / 24389 else (24389 / 27 * t + 16) / 116 for t in (xyz[0] / 0.95047, xyz[1], xyz[2] / 1.08883)]
    return 116 * f[1] - 16, 500 * (f[0] - f[1]), 200 * (f[1] - f[2])


def lane_tone_misses(reading: dict) -> list[str]:
    """What a `LANE_TONE_READING` gets wrong: a working tone (building, in review, checking) under `TONE_GAP` ΔE76 from another working
    tone, from the merge, lead, idle or owner colour or from a pause stop, or with a Lab hue angle outside `HUE_BAND`; a working or other
    bucket never drawn, or a pause hatch without two stops, is a miss too (nothing to measure)."""
    drawn: dict[str, set[str]] = {}
    for part in reading["swatches"] + reading["stretches"]:
        drawn.setdefault(part["bucket"], set()).add(part["colour"])
    misses = [f"{name} is not drawn" for name in WORKING_TONES + OTHER_TONES if name not in drawn]
    if len(reading["pause"]) != 2:
        misses.append(f"the pause hatch has {len(reading['pause'])} colour stops, not 2")
    others = [(name, colour) for name in OTHER_TONES for colour in sorted(drawn.get(name, ()))]
    others += [(f"pause stop {i + 1}", colour) for i, colour in enumerate(reading["pause"])]
    for i, name in enumerate(WORKING_TONES):
        for colour in sorted(drawn.get(name, ())):
            lab = _lab(colour)
            hue = math.degrees(math.atan2(lab[2], lab[1])) % 360
            if not HUE_BAND[0] <= hue <= HUE_BAND[1]:
                misses.append(f"{name} {colour} has hue {hue:.0f}°, outside {HUE_BAND[0]:g}-{HUE_BAND[1]:g}°")
            for later in WORKING_TONES[i + 1:]:
                for other in sorted(drawn.get(later, ())):
                    gap = math.dist(lab, _lab(other))
                    if gap < TONE_GAP:
                        misses.append(f"{name} {colour} and {later} {other} are ΔE {gap:.1f} apart, under {TONE_GAP:g}")
            for label, other in others:
                gap = math.dist(lab, _lab(other))
                if gap < TONE_GAP:
                    misses.append(f"{name} {colour} and {label} {other} are ΔE {gap:.1f} apart, under {TONE_GAP:g}")
    return misses
