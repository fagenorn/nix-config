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
    build slot <i>: free | unreadable, not known whether taken | taken, holder not named | taken by <command> in <repository>
    check slot <i>: (the same four)
    check queue: <n> waiting | empty
      <k>. <repository>[, live]
    short check slot <i>, short check queue: (the same, for a host that declares a short lane)

An account has room as `manager.has_room` and the console's choice say (ADR-console-023): a reading that is not out, not
signed out, not excluded, and not a second profile on an account already counted; the manager's own account, under any
of its profiles, is never listed among the others. Build slots are the host's
`build_slots` `flock` files, whose record names the command and repository of the holder (ADR-delivery-042; a file
with none, written by an older holder, reads `holder not named`); check slots are the verify queue's `slot-<i>.lock`
files, whose record names the same, and the queue is its `ticket-<n>.lock` files that a live waiter still locks, live
runs first, then by number (`verify_queue.service_order`). The short lane has its own `short-slot-<i>.lock` and
`short-ticket-<n>.lock` files (`verify_queue.slot_name`). A slot nobody has taken yet has no file and reads free; a
file that cannot be opened or locked reads unreadable, never free. The slots listed are the host declaration's count
(`build_slots`, `verify_slots`, the short lane's `slots`) and, beyond it, each slot file present that is still taken
or unreadable (a count lowered under a holder); a free file past the count is no slot. A host with no `build_slots`
has no build bound and prints `build slots: no bound declared`.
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
FREE, HELD, UNKNOWN = "free", "held", "unknown"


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
    account = {own, *(mine or {}).get("same_account_as", ())}
    return [f"account: {own}, {left}", _others([e for e in profiles if e["profile"] not in account and _room(e)])]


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


def _probe(path: Path) -> tuple[str, bytes]:
    """`(state, content)` of a slot or ticket file: `FREE` (absent, or no process holds its lock), `HELD` with what the
    file says, or `UNKNOWN` (it exists but cannot be opened, is not a regular file or cannot be locked).

    Nothing is written and the lock this probe may take is released at once."""
    try:
        descriptor = os.open(path, _OPEN)
    except FileNotFoundError:
        return FREE, b""
    except OSError:
        return UNKNOWN, b""
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            return UNKNOWN, b""
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return HELD, os.pread(descriptor, READ_BYTES, 0)
        except OSError:
            return UNKNOWN, b""
        return FREE, b""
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


def _prefix(lane: str) -> str:
    """The file-name prefix of `lane` (`verify_queue.slot_name` is the one place that says it)."""
    return verify_queue.slot_name(lane, 0).removesuffix("slot-0.lock")


def _present(directory: Path, pattern: re.Pattern) -> list[int]:
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    return sorted(int(match.group(1)) for match in map(pattern.fullmatch, names) if match)


def slot_lines(label: str, directory: Path, declared: int | None, lane: str = verify_queue.LONG_LANE) -> list[str]:
    """One line per slot of `directory`: the declared slots, and each higher-numbered file that is still not free.

    A slot reads free, unreadable, taken without a name or taken by the holder its record names."""
    pattern = re.compile(re.escape(_prefix(lane)) + r"slot-(\d+)\.lock")
    wanted = declared or 0
    probed = {index: _probe(directory / verify_queue.slot_name(lane, index)) for index in range(wanted)}
    for index in _present(directory, pattern):
        if index >= wanted:
            probed[index] = _probe(directory / verify_queue.slot_name(lane, index))
    shown = {index: probe for index, probe in probed.items() if index < wanted or probe[0] != FREE}
    if not shown:
        return [f"{label} slots: no bound declared"] if label == "build" else []
    lines = []
    for index, (state, content) in sorted(shown.items()):
        holder = _holder(content) if state == HELD else None
        lines.append(f"{label} slot {index}: " + (
            "free" if state == FREE else "unreadable, not known whether taken" if state == UNKNOWN
            else "taken, holder not named" if holder is None else f"taken by {holder}"))
    return lines


def queue_lines(directory: Path, label: str = "check", lane: str = verify_queue.LONG_LANE) -> list[str]:
    """The runs waiting for a slot of `lane`, live runs first and then by ticket number."""
    pattern = re.compile(re.escape(_prefix(lane)) + r"ticket-(\d{12})\.lock")
    waiting = []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        names = []
    for name in names:
        match = pattern.fullmatch(name)
        if match is None:
            continue
        state, content = _probe(directory / name)
        record = _record(content) if state == HELD else None
        if record is None or record.get("reserved_until") is not None:
            continue
        repository = record.get("repository")
        waiting.append((record.get("live") is not True, int(match.group(1)),
                        repository if isinstance(repository, str) else verify_queue.OUTSIDE,
                        record.get("live") is True))
    if not waiting:
        return [f"{label} queue: empty"]
    return [f"{label} queue: {len(waiting)} waiting",
            *(f"  {place}. {repository}" + (", live" if live else "")
              for place, (_, _, repository, live) in enumerate(sorted(waiting), 1))]


def declared_counts() -> tuple[int | None, int | None, int | None]:
    """The host declaration's `build_slots` (None when it states none or none is readable), its verify slot count and its
    short lane's slot count (None when it declares no short lane)."""
    try:
        declaration = host_admission.load_optional_declaration()
    except (host_admission.DeclarationError, OSError):
        declaration = None
    if declaration is None:
        return None, host_admission.DEFAULT_VERIFY_SLOTS, None
    return (declaration.get("build_slots"), host_admission.verify_slots(declaration),
            declaration.get("verify_short_lane", {}).get("slots"))


def limits_lines(view: Mapping, sprint_id: str, now: float, build_dir: Path, check_dir: Path,
                 declared: tuple[int | None, int | None, int | None]) -> list[str] | None:
    """Every line before the console's answer time, or None when the published view does not list the sprint."""
    sprint = find_sprint(view, sprint_id)
    if sprint is None:
        return None
    build, check, short = declared
    short_lane = verify_queue.SHORT_LANE
    return [*account_lines(view, sprint), *delivery_lines(sprint, now),
            *slot_lines("build", build_dir, build), *slot_lines("check", check_dir, check), *queue_lines(check_dir),
            *slot_lines("short check", check_dir, short, short_lane),
            *(queue_lines(check_dir, "short check", short_lane) if short else [])]
