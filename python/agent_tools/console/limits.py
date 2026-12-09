"""What `sprint limits` prints (#2479): the limits a manager works under, in plain lines.

It reads the console's published view (`GET /api/state`, the same bytes the page draws) and the host's slot files, and
nothing else. It takes no lock: a slot file is probed with a non-blocking shared `flock` and read, never written, and the
view is read off the console's published copy, so it answers while the console holds its ingest lock. Nothing here reads
a clock or the environment but through its arguments: `now` is epoch seconds and the directories are given.

The lines, in order:

    account: <profile>, <n>% of its weekly allowance left
    other accounts with room: <profile> (<n>% left), ... | none
    sprint age: <age>
    running deliveries: <n> | none
      issue <n>: <stage>, running for <age>
    build slot <i>: free | taken, holder not named | taken by <command> in <repository>
    check slot <i>: (the same three)
    check queue: <n> waiting | empty
      <k>. <repository>[, live]

An account has room as `manager.has_room` and the console's choice say (ADR-console-023): a reading that is not out, not
signed out, not excluded, and not a second profile on an account already counted. Build slots are the host's
`build_slots` `flock` files, which hold nothing (ADR-delivery-042), so a taken one names no holder unless a record in
it does; check slots are the verify queue's `slot-<i>.lock` files, whose record names the command and repository, and the
queue is its `ticket-<n>.lock` files that a live waiter still locks, live runs first, then by number
(`verify_queue.service_order`). A slot nobody has taken yet has no file and reads free; the counts are the host
declaration's `build_slots` and `verify_slots`, else the files present (a host with no `build_slots` has no build bound and prints `build slots: no bound declared`).
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from agent_tools.console import manager
from agent_tools.delivery import host_admission, verify_queue

READ_BYTES = 4096
NO_ACCOUNT = "account: none yet (no manager has started on a profile)"
_OPEN = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_SLOT = re.compile(r"slot-(\d+)\.lock")
_TICKET = re.compile(r"ticket-(\d{12})\.lock")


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


def _left(entry: Mapping) -> str:
    left = entry.get("week_left")
    return "no weekly reading yet" if left is None else f"{left}% left"


def account_lines(view: Mapping, sprint: Mapping) -> list[str]:
    """The manager's account with its weekly allowance left, and every other account with room."""
    profiles = view.get("capacity", {}).get("profiles", [])
    own = sprint.get("manager_profile")
    if own is None:
        return [NO_ACCOUNT, _others([e for e in profiles if _room(e)])]
    mine = next((e for e in profiles if e["profile"] == own), None)
    left = "no reading of its weekly allowance yet" if mine is None or mine.get("week_left") is None \
        else f"{mine['week_left']}% of its weekly allowance left"
    return [f"account: {own}, {left}", _others([e for e in profiles if e["profile"] != own and _room(e)])]


def _room(entry: Mapping) -> bool:
    return manager.has_room(entry) and not entry.get("duplicate_of")


def _others(entries: list[Mapping]) -> str:
    named = ", ".join(f"{e['profile']} ({_left(e)})" for e in entries)
    return f"other accounts with room: {named or 'none'}"


def delivery_lines(sprint: Mapping, now: float) -> list[str]:
    """The sprint's age, and each running delivery's issue, stage and age."""
    age = _seconds_since(sprint.get("stated_at"), now)
    lines = [f"sprint age: {'unknown' if age is None else age_words(age)}"]
    running = sprint.get("running") or []
    lines.append(f"running deliveries: {len(running) or 'none'}")
    for run in running:
        started = _seconds_since(run.get("started_at"), now) if run.get("started_at") else None
        lines.append(f"  issue {run['issue']}: {run['stage_text']}, "
                     + ("start time unknown" if started is None else f"running for {age_words(started)}"))
    return lines


def _probe(path: Path) -> tuple[bool, bytes]:
    """`(held, content)` of a slot or ticket file: whether some process holds its lock, and what it says.

    A file that is absent, not a regular file or cannot be opened is not held and says nothing. Nothing is written and
    the lock this probe may take is released at once."""
    try:
        descriptor = os.open(path, _OPEN)
    except OSError:
        return False, b""
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            return False, b""
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True, os.pread(descriptor, READ_BYTES, 0)
        except OSError:
            return False, b""
        return False, b""
    finally:
        os.close(descriptor)


def _record(content: bytes) -> dict | None:
    try:
        record = json.loads(content)
    except ValueError:
        return None
    return record if isinstance(record, dict) else None


def _holder(content: bytes) -> str | None:
    record = _record(content)
    command, repository = (record or {}).get("command"), (record or {}).get("repository")
    if not isinstance(command, str) or not command:
        return None
    return command if not isinstance(repository, str) else f"{command} in {repository}"


def _count(directory: Path, declared: int | None) -> int:
    """The slots to list: the declared count, or more when higher-numbered files exist; the files alone when undeclared."""
    present = 0
    try:
        for name in os.listdir(directory):
            match = _SLOT.fullmatch(name)
            if match:
                present = max(present, int(match.group(1)) + 1)
    except OSError:
        pass
    return max(present, declared or 0)


def slot_lines(label: str, directory: Path, declared: int | None) -> list[str]:
    """One line per slot of `directory`: free, or taken with its holder where the file's record names one."""
    lines = []
    total = _count(directory, declared)
    if total == 0:
        return [f"{label} slots: no bound declared"]
    for index in range(total):
        held, content = _probe(directory / f"slot-{index}.lock")
        holder = _holder(content) if held else None
        lines.append(f"{label} slot {index}: " + ("free" if not held else
                                                  "taken, holder not named" if holder is None else f"taken by {holder}"))
    return lines


def queue_lines(directory: Path) -> list[str]:
    """The runs waiting for a check slot, live runs first and then by ticket number."""
    waiting = []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        names = []
    for name in names:
        match = _TICKET.fullmatch(name)
        if match is None:
            continue
        held, content = _probe(directory / name)
        record = _record(content) if held else None
        if record is None or record.get("reserved_until") is not None:
            continue
        repository = record.get("repository")
        waiting.append((record.get("live") is not True, int(match.group(1)),
                        repository if isinstance(repository, str) else verify_queue.OUTSIDE,
                        record.get("live") is True))
    if not waiting:
        return ["check queue: empty"]
    return [f"check queue: {len(waiting)} waiting",
            *(f"  {place}. {repository}" + (", live" if live else "")
              for place, (_, _, repository, live) in enumerate(sorted(waiting), 1))]


def declared_counts() -> tuple[int | None, int | None]:
    """The host declaration's `build_slots` (None when it states none or none is readable) and its verify slot count."""
    try:
        declaration = host_admission.load_optional_declaration()
    except (host_admission.DeclarationError, OSError):
        declaration = None
    if declaration is None:
        return None, host_admission.DEFAULT_VERIFY_SLOTS
    return declaration.get("build_slots"), host_admission.verify_slots(declaration)


def limits_lines(view: Mapping, sprint_id: str, now: float, build_dir: Path, check_dir: Path,
                 declared: tuple[int | None, int | None]) -> list[str] | None:
    """Every line before the console's answer time, or None when the published view does not list the sprint."""
    sprint = find_sprint(view, sprint_id)
    if sprint is None:
        return None
    build, check = declared
    return [*account_lines(view, sprint), *delivery_lines(sprint, now),
            *slot_lines("build", build_dir, build), *slot_lines("check", check_dir, check), *queue_lines(check_dir)]
