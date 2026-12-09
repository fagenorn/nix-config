"""What `sprint limits` prints (#2479): the limits a manager works under, in plain lines.

It reads the console's published view (`GET /api/state`, the same bytes the page draws) and, for the build lines, the
host's declared build slot count and each waiting delivery's place, through `build_slot.declared()` and
`build_slot.place(run)` and nothing else. It takes no lock: the view is read off the console's published copy, so it
answers while the console holds its ingest lock, and it writes nothing. Nothing here reads a clock: `now` is epoch
seconds, given.

The lines, in order:

    account: <profile>, <n>% of its weekly allowance left
    other accounts with room: <profile> (<n>% left), ... | none
    sprint age: <age>
    running deliveries: <n> | none
      issue <n>: <stage>, running for <age>
    build slots declared: <n> | build slots: no bound declared
      issue <n> holds a build slot
      issue <n> waits at place <k>, for <age>
    a place missing from the sprint's own waiters is another waiter on this host

An account has room as `manager.has_room` and the console's choice say (ADR-console-023): a reading that is not out, not
signed out, not excluded, and not a second profile on an account already counted; the manager's own account, under any
of its profiles, is never listed among the others. A running delivery with no open `host-build` wait holds a build slot
when the host declares a count (an approximation: a nested run that inherited its parent's slot is counted too); one
with that wait is listed by place, then run, with `build_slot.place` as of the call (`place unknown` when it is in no
line) and the wait's age. The last line is printed only when a delivery of the sprint waits: the places the sprint's
deliveries do not take are other waiters on the host. A declaration that is invalid is one line,
`build slots: the host declaration is unusable (<why>)`, with no holder and the waiters still listed: it never stops the
account and age lines. There is no line per slot, no holder's name and no check slot.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from agent_tools.console import manager
from agent_tools.delivery import host_admission
from agent_tools.hosts import build_slot

NO_ACCOUNT = "account: none yet (no manager has started on a profile)"
GAP_LINE = "a place missing from the sprint's own waiters is another waiter on this host"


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


def build_lines(sprint: Mapping, now: float) -> list[str]:
    """The host's declared build slot count, the sprint's deliveries that hold a slot and those that wait, by place."""
    try:
        count = build_slot.declared()
        lines = ["build slots: no bound declared" if count is None else f"build slots declared: {count}"]
    except host_admission.DeclarationError as error:
        count = None
        lines = [f"build slots: the host declaration is unusable ({error})"]
    running = sprint.get("running") or []
    waiters = []
    for run in running:
        if run.get("build_wait_since") is not None:
            waiters.append((build_slot.place(run["run"]), run))
        elif count is not None:
            lines.append(f"  issue {run['issue']} holds a build slot")
    for place, run in sorted(waiters, key=lambda each: (each[0] is None, each[0] or 0, each[1]["run"])):
        lines.append(f"  issue {run['issue']} waits at place {'unknown' if place is None else place}, "
                     f"for {_age(run['build_wait_since'], now)}")
    if waiters:
        lines.append(GAP_LINE)
    return lines


def limits_lines(view: Mapping, sprint_id: str, now: float) -> list[str] | None:
    """Every line before the console's answer time, or None when the published view does not list the sprint."""
    sprint = find_sprint(view, sprint_id)
    if sprint is None:
        return None
    return [*account_lines(view, sprint), *delivery_lines(sprint, now), *build_lines(sprint, now)]
