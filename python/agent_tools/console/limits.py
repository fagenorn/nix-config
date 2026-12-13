"""What `sprint limits` prints (#2479): the limits a manager works under, in plain lines.

It reads the console's published view (`GET /api/state`, the same bytes the page draws) and the host's slot reading the
caller passes (`build_slot.read_slots`, the build-slot module's one read-only reader): the build lines come from each running
delivery's `build_wait_since`, the `since` of its open `host-build` wait in the engine's ledger, and the host lines from the
reading, never from the host's build slot directory or declaration read here. The
activation line comes from the view's top-level `activation` line the same way: while its state is `running` (the
console's own Activate run, the only activation the host's build slots rank first) it is listed under the build slots
line; a pending, failed, activated or absent activation prints nothing.
It takes no lock: the view is read off the console's published copy, so it answers while the console holds its ingest
lock, and it writes nothing. Nothing here reads a clock: `now` is epoch seconds, given.

The lines, in order:

    account: <profile>, <n>% of its weekly allowance left
    other accounts with room: <profile> (<n>% left), ... | none
    sprint age: <age>
    running deliveries: <n> | none
      issue <n>: <stage>, running for <age>
    build slots: <n> of this sprint's deliveries wait for one | build slots: none of this sprint's deliveries waits for one
      issue <n> is not waiting for a build slot
      issue <n> waits for a build slot, for <age>
      activation of <commit12> is running: while it waits for a build slot it is served ahead of every delivery
    host build slots: <n> declared (only with a reading that has slots)
      slot <i>: taken by <holder>, for <age> | taken, holder not recorded | free
    waiting for a build slot on this host: <n> | nobody (only with a reading that has slots or waiters)
      <place>. <key> (<project>), waiting <age>

An account has room as `manager.has_room` and the console's choice say (ADR-console-023): a reading that is not out, not
signed out, not excluded, and not a second profile on an account already counted; the manager's own account, under any
of its profiles, is never listed among the others. A running delivery with an open `host-build` wait is listed as
waiting, the longest wait first (then by run), with the wait's age; one without it is listed as not waiting. The build lines
carry no slot count, no place in the line and no holder's name: those are the host's, and the host lines give them from
the slot reading, the waiting line in arrival order, with a slot's age left out when its claim records no usable time
and a waiter's project or age left out when its ticket records none.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import datetime

from agent_tools.console import manager
from agent_tools.hosts import build_slot

NO_ACCOUNT = "account: none yet (no manager has started on a profile)"


def age_words(seconds: float) -> str:
    """`seconds` as `under a minute`, `<m> min`, `<h> h <m> min` or `<d> d <h> h`."""
    minutes = max(0, int(seconds)) // 60
    if minutes < 1:
        return "under a minute"
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} h {minutes} min"
    days, hours = divmod(hours, 24)
    return f"{days} d {hours} h"


def find_sprint(view: Mapping, sprint_id: str) -> Mapping | None:
    """The sprint's entry in the published view, or None when no project entry lists it."""
    for entry in view.get("entries", ()):
        for project in entry.get("projects", [entry]):
            for sprint in project.get("sprints", ()):
                if sprint.get("sprint_id") == sprint_id:
                    return sprint
    return None


def _seconds_since(time: object, now: float) -> float | None:
    try:
        return now - datetime.fromisoformat(str(time)).timestamp()
    except ValueError:
        return None


def _age(time: object, now: float) -> str:
    seconds = _seconds_since(time, now) if time else None
    return "an unknown time" if seconds is None else age_words(seconds)


def _room(entry: Mapping) -> bool:
    return manager.has_room(entry) and not entry.get("duplicate_of")


def _left(entry: Mapping) -> str:
    left = entry.get("week_left")
    return "no weekly reading yet" if left is None else f"{left}% left"


def _others(entries: list[Mapping]) -> str:
    named = ", ".join(f"{e['profile']} ({_left(e)})" for e in entries)
    return f"other accounts with room: {named or 'none'}"


def account_lines(view: Mapping, sprint: Mapping) -> list[str]:
    """The manager's account with its weekly allowance left, and every other account with room."""
    profiles = view.get("capacity", {}).get("profiles", [])
    own = sprint.get("manager_profile")
    if own is None:
        return [NO_ACCOUNT, _others([e for e in profiles if _room(e)])]
    mine = next((e for e in profiles if e["profile"] == own), None)
    left = "no reading of its weekly allowance yet" if mine is None or mine.get("week_left") is None \
        else f"{mine['week_left']}% of its weekly allowance left"
    account = {own, *(mine or {}).get("same_account_as", ())}
    return [f"account: {own}, {left}", _others([e for e in profiles if e["profile"] not in account and _room(e)])]


def delivery_lines(sprint: Mapping, now: float) -> list[str]:
    """The sprint's age, and each running delivery's issue, stage and age."""
    age = _seconds_since(sprint.get("stated_at"), now)
    lines = [f"sprint age: {'unknown' if age is None else age_words(age)}"]
    running = sprint.get("running") or []
    lines.append(f"running deliveries: {len(running) or 'none'}")
    lines += [f"  issue {run['issue']}: {run['stage_text']}, running for {_age(run.get('started_at'), now)}"
              for run in running]
    return lines


def build_lines(sprint: Mapping, now: float, activation: Mapping | None = None) -> list[str]:
    """How many of the sprint's running deliveries wait for a build slot, each delivery's own state, and a running
    activation (the published view's `activation` line), which, while it waits for a slot, is served ahead of every delivery."""
    running = sprint.get("running") or []
    waiting = sorted((run for run in running if run.get("build_wait_since") is not None),
                     key=lambda run: (-(_seconds_since(run["build_wait_since"], now) or 0), run["run"]))
    lines = [f"build slots: {len(waiting)} of this sprint's deliveries wait for one" if waiting
             else "build slots: none of this sprint's deliveries waits for one"]
    if activation and activation.get("state") == "running":
        lines.append(f"  activation of {str(activation.get('commit', ''))[:12]} is running: "
                     "while it waits for a build slot it is served ahead of every delivery")
    lines += [f"  issue {run['issue']} is not waiting for a build slot"
              for run in running if run.get("build_wait_since") is None]
    lines += [f"  issue {run['issue']} waits for a build slot, for {_age(run['build_wait_since'], now)}"
              for run in waiting]
    return lines


def slot_lines(reading: build_slot.SlotReading, now: float) -> list[str]:
    """One line per declared build slot (taken, with its recorded holder, or free) and the whole waiting line in order, from
    the host's slot `reading`; nothing for a host with no slot and no waiter."""
    if not reading.slots and not reading.waiting:
        return []
    lines = [f"host build slots: {len(reading.slots)} declared"]
    for slot in reading.slots:
        if not slot.held:
            lines.append(f"  slot {slot.index}: free")
            continue
        who = ", holder not recorded" if slot.kind is None else f" by {slot.kind}"
        since = "" if slot.admitted_at is None or not math.isfinite(slot.admitted_at) else f", for {age_words(now - slot.admitted_at)}"
        lines.append(f"  slot {slot.index}: taken{who}{since}")
    lines.append(f"waiting for a build slot on this host: {len(reading.waiting) or 'nobody'}")
    for place, waiter in enumerate(reading.waiting, 1):
        project = "" if waiter.project is None else f" ({waiter.project})"
        age = "" if waiter.age is None else f", waiting {age_words(waiter.age)}"
        lines.append(f"  {place}. {waiter.key}{project}{age}")
    return lines


def limits_lines(view: Mapping, sprint_id: str, now: float, slots: build_slot.SlotReading | None = None) -> list[str] | None:
    """Every line before the console's answer time, or None when the published view does not list the sprint."""
    sprint = find_sprint(view, sprint_id)
    if sprint is None:
        return None
    return [*account_lines(view, sprint), *delivery_lines(sprint, now), *build_lines(sprint, now, view.get("activation")),
            *([] if slots is None else slot_lines(slots, now))]
