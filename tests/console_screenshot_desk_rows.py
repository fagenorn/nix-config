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
drawn, each one at least 24 by 24 px, and so is an untitled task's link.

`FIT_READING` is the page's layout reading the fit test takes at each width.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .console_screenshots import _Seed

MINUTE = 60.0  # console_screenshots' own constant: importing it at run time would be a cycle
DESK_ROWS_STATE = "desk-rows"
DESK_ROW_OPEN_STATE = "desk-row-open"
SPRINT_COUNT = 7
WAIT_AHEAD = 2 * 3600.0
DESK_MILESTONES = {"Speed up the nightly build": "the cached build",
                   "Tidy the release notes": "the notes page"}
_REFUSED = "merge refused: the checks failed on the pull request"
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


def read_row_open(page) -> dict:
    """The opened row's report links and the untitled-link probe, as `ROW_OPEN_LINKS` reads them."""
    return page.evaluate(ROW_OPEN_LINKS)


def row_open_misses(reading: dict) -> tuple[str, ...]:
    """What the opened row gets wrong in a `ROW_OPEN_LINKS` reading: a missing report link, or one under 24 by 24 px."""
    links = reading["links"]
    probe = reading["probe"]
    misses = []
    if len(links) != REPORT_TASKS:
        misses.append(f"{len(links)} report links shown, not {REPORT_TASKS}")
    misses += [f"report link {link['width']:g}x{link['height']:g} px" for link in links
               if link["width"] < LINK_FLOOR or link["height"] < LINK_FLOOR]
    if probe is None:
        misses.append("no report group for an untitled link")
    elif probe["width"] < LINK_FLOOR or probe["height"] < LINK_FLOOR:
        misses.append(f"untitled report link {probe['width']:g}x{probe['height']:g} px")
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
