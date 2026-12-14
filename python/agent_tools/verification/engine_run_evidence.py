"""Engine run evidence, read as the engine's ledger reads a run (`agent_tools.delivery.engine_ledger`).

A verification check may not import the delivery area, so this module holds the ledger's contract for what a check
reads and `tests/test_verify_engine_past_setup.py` pins each member of it to the ledger's own tables and verdicts.
A run is a directory named by a run id whose `run.json` holds the run members and names that run; an event is a line
of strict JSON whose members are exactly those its type carries. `runs` and `lines` raise `EvidenceError` when the
evidence cannot be read, so a check never picks a verdict without it; `event` raises `ValueError` for a line the
ledger would refuse.
"""

from __future__ import annotations

import json
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.canonical import parse_rfc3339_utc, reject_duplicate_keys, reject_nonfinite_literal

RUN_ID_RE = re.compile(r"^([1-9][0-9]*)-([0-9]{8}T[0-9]{6}Z)-([a-z0-9]{4})$")
NAME_RE = re.compile(r"^[a-z][a-z0-9-]*$")
DROPPED_FINDING_RE = re.compile(r"^[a-z][a-z0-9-]*:[1-9][0-9]*$")
RUN_MEMBERS = frozenset(("host", "inputs", "issue", "platform_revision", "procedure", "project",
                         "run", "sequence", "started"))
OPTIONAL_RUN_MEMBERS = frozenset(("tracker", "parent", "starter"))
STAGES = ("setup", "planning", "plan review", "building", "final review",
          "verifying", "awaiting look", "landing", "closing out", "done")
NEEDS = ("owner-decision", "owner-look", "retry", "nothing")
# The causes a `process_stopped` names (the ledger's `STOP_CAUSES`; pinned to it by the contract test).
STOP_CAUSES = ("request", "bound", "signal", "exit", "stray")
# The members of each event type besides `event` and `at`, and those it may carry besides.
EVENT_MEMBERS = {
    "step_entered": ("step", "visit", "stage"),
    "session_starting": ("step", "visit", "session", "role", "account"),
    "process_started": ("step", "visit", "pid", "started"),
    "process_stopped": ("step", "visit", "cause", "ended"),
    "session_resuming": ("step", "visit", "session", "attempt"),
    "session_answered": ("step", "visit", "session", "attempt", "account"),
    "result_stored": ("step", "visit", "result", "wall_seconds", "turns", "tokens", "spend_usd"),
    "outcome_graded": ("step", "visit", "outcome"),
    "transition_taken": ("step", "visit", "outcome", "to"),
    "wait_started": ("wait", "until"),
    "wait_ended": ("wait",),
    "stop_reached": ("step", "stop", "need"),
    "call": ("step", "visit", "child", "index", "items"),
    "keep_alive_ran": ("step", "visit", "attempt", "verdict"),
    "run_continued": ("step",),
    "procedure_migrated": ("from", "to", "changed"),
    "procedure_reentered": ("from", "to", "step", "stood"),
    "engine_reloading": ("from", "to"),
    "run_reloaded": ("from", "to"),
    "review_round": ("stop", "findings"),
    "issue_read": ("state", "digest"),
    "answer_unread": ("stop",),
    "run_done": (),
    "run_started": ("trials",),
}
EVENT_OPTIONAL = {"result_stored": ("outcome", "startup_seconds"),
                  "transition_taken": ("dropped", "named"), "process_started": ("answered", "cwd"),
                  "stop_reached": ("named", "look", "head", "repeated", "fault", "answerable", "echoes", "retired"),
                  "run_continued": ("visit", "answer", "carry", "grant"),
                  "engine_reloading": ("kept",), "run_reloaded": ("kept",)}


ROLES = ("planner", "implementer", "reviewer", "reviewer-lite")
WAITS = ("usage-limit", "host-slot", "host-build", "lock", "checks")
TOKEN_COUNTS = frozenset(("input", "cache_write", "cache_read", "output"))
HEAD_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


class EvidenceError(Exception):
    """The evidence could not be read: `kind` is the label a check reports."""

    def __init__(self, kind: str, detail: str):
        super().__init__(detail)
        self.kind = kind


def _int(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def _is_dropped(one: object) -> bool:
    """One entry of a `transition_taken`'s `dropped`, as the ledger reads it."""
    return (isinstance(one, dict) and set(one) == {"finding", "criteria"}
            and isinstance(one["finding"], str) and DROPPED_FINDING_RE.fullmatch(one["finding"]) is not None
            and isinstance(one["criteria"], list) and bool(one["criteria"])
            and all(isinstance(c, str) and c for c in one["criteria"]))


def _is_named(one: object) -> bool:
    """One entry of a `named`, as the ledger reads it."""
    return (isinstance(one, dict) and set(one) == {"finding", "restates", "file", "summary"}
            and all(isinstance(one[k], str) and DROPPED_FINDING_RE.fullmatch(one[k]) is not None
                    for k in ("finding", "restates"))
            and isinstance(one["file"], str) and isinstance(one["summary"], str))


def _name(value: object) -> bool:
    return isinstance(value, str) and value != ""


def _instant(value: object) -> bool:
    try:
        parse_rfc3339_utc(value)  # type: ignore[arg-type]
    except ValueError:
        return False
    return True


def _text(pattern: re.Pattern[str]):
    return lambda value: isinstance(value, str) and pattern.fullmatch(value) is not None


def _amount(value: object) -> bool:
    return (_int(value, 0) or isinstance(value, float) and math.isfinite(value) and value >= 0)


# The check of each member the ledger validates by name; any other member is a non-empty string.
MEMBER_CHECKS = {
    "at": _instant, "started": _instant, "until": lambda v: v is None or _instant(v),
    "claim": lambda v: _int(v, 1), "step": _text(NAME_RE), "stood": _text(NAME_RE),
    "visit": lambda v: _int(v, 1), "attempt": lambda v: _int(v, 1),
    "pid": lambda v: _int(v, 1), "child": _text(RUN_ID_RE), "index": lambda v: _int(v, 0),
    "items": lambda v: _int(v, 1), "turns": lambda v: _int(v, 0), "wall_seconds": _amount,
    "spend_usd": _amount, "startup_seconds": _amount,
    "tokens": lambda v: isinstance(v, dict) and set(v) == TOKEN_COUNTS and all(_int(n, 0) for n in v.values()),
    "head": _text(HEAD_RE), "stage": lambda v: v in STAGES, "role": lambda v: v in ROLES,
    "need": lambda v: v in NEEDS, "wait": lambda v: v in WAITS, "result": _name,
    "dropped": lambda v: isinstance(v, list) and bool(v) and all(_is_dropped(one) for one in v),
    "named": lambda v: isinstance(v, list) and bool(v) and all(_is_named(one) for one in v),
    "findings": lambda v: isinstance(v, list) and all(isinstance(one, dict) for one in v),
    "answered": lambda v: v is True, "cause": lambda v: v in STOP_CAUSES,
    "ended": lambda v: isinstance(v, list) and all(_int(one, 1) for one in v),
    "cwd": lambda v: isinstance(v, str) and os.path.isabs(v), "repeated": lambda v: _int(v, 3) and v == 3,
    "carry": lambda v: (isinstance(v, dict) and set(v) == {"step", "child", "seen"} and _text(NAME_RE)(v["step"])
                        and _text(RUN_ID_RE)(v["child"]) and _int(v["seen"], 0)),
    "grant": lambda v: isinstance(v, dict) and set(v) == {"by"} and v["by"] in ("lead", "owner"),
    "trials": lambda v: isinstance(v, dict) and all(
        isinstance(n, str) and NAME_RE.fullmatch(n) is not None and type(on) is bool for n, on in v.items()),
    "kept": lambda v: (isinstance(v, dict) and set(v) == {"step", "visit", "minutes"} and _text(NAME_RE)(v["step"])
                       and _int(v["visit"], 1) and _int(v["minutes"], 0)),
    "state": lambda v: v in ("open", "closed"), "digest": _text(re.compile(r"^[0-9a-f]{16}$"))}

_SHA256 = _text(re.compile(r"[0-9a-f]{64}"))
_PROCEDURE_STEP = _text(re.compile(r"[a-z][a-z0-9-]*/[a-z][a-z0-9-]*"))
# The members the ledger validates by the event's type, which take no check by name.
KIND_CHECKS = {
    ("stop_reached", "answerable"): lambda v: v is False,
    ("stop_reached", "retired"): lambda v: v in ("closed", "superseded", "abandoned"),
    ("procedure_migrated", "from"): _SHA256, ("procedure_migrated", "to"): _SHA256,
    ("procedure_reentered", "from"): _SHA256, ("procedure_reentered", "to"): _SHA256,
    ("procedure_migrated", "changed"): lambda v: isinstance(v, list) and all(_PROCEDURE_STEP(one) for one in v),
    ("engine_reloading", "from"): lambda v: isinstance(v, dict) and all(d is None or _SHA256(d) for d in v.values()),
    ("engine_reloading", "to"): lambda v: isinstance(v, dict) and all(d is None or _SHA256(d) for d in v.values()),
    ("run_reloaded", "from"): lambda v: isinstance(v, dict) and all(d is None or _SHA256(d) for d in v.values()),
    ("run_reloaded", "to"): lambda v: isinstance(v, dict) and all(d is None or _SHA256(d) for d in v.values())}


def _strict(text: str) -> object:
    return json.loads(text, object_pairs_hook=reject_duplicate_keys, parse_constant=reject_nonfinite_literal)


def named_start(run_id: str) -> datetime:
    """The second a run id names, which is the run's start."""
    return datetime.strptime(RUN_ID_RE.fullmatch(run_id).group(2),
                             "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def read_run(run_dir: Path) -> tuple[datetime, dict]:
    """The start and `run.json` of a run, as the ledger reads a run; `ValueError` when it is not one."""
    document = _strict((run_dir / "run.json").read_text(encoding="utf-8"))
    if (not isinstance(document, dict) or not RUN_MEMBERS <= set(document)
            or not set(document) <= RUN_MEMBERS | OPTIONAL_RUN_MEMBERS):
        raise ValueError("run.json does not have exactly the run members")
    parent, tracker, starter = (document.get(member) for member in ("parent", "tracker", "starter"))
    if "parent" in document and not (isinstance(parent, str) and RUN_ID_RE.fullmatch(parent)):
        raise ValueError("run.json parent is not a run id")
    if any(member in document and not (isinstance(value, str) and value)
           for member, value in (("tracker", tracker), ("starter", starter))):
        raise ValueError("run.json tracker or starter is not a non-empty string")
    if not isinstance(document["project"], str) or not _int(document["sequence"], 1):
        raise ValueError("run.json project is not a string or sequence not an integer of at least 1")
    if document["run"] != run_dir.name:
        raise ValueError("run.json run is not the name of its run directory")
    return parse_rfc3339_utc(document["started"]), document


def runs(runs_root: Path, since: datetime) -> list[tuple[datetime, str, Path, dict]]:
    """The (started, id, directory, run.json) of each published run under `runs_root`, earliest first.

    An unpublished `.<run id>.tmp` directory is no run. A runs root that cannot be listed (an absent one holds
    none), or a run named at or after `since` that is not read as the ledger reads one, is an `EvidenceError`;
    a run named before `since` that does not read is no candidate and is skipped."""
    try:
        names = sorted(path for path in runs_root.iterdir() if RUN_ID_RE.fullmatch(path.name) and path.is_dir())
    except FileNotFoundError:
        return []
    except OSError as error:
        raise EvidenceError("runs_unreadable", f"{runs_root}: {type(error).__name__}") from error
    found = []
    for run_dir in names:
        try:
            started, document = read_run(run_dir)
        except (OSError, ValueError) as error:
            if not run_dir.exists() or named_start(run_dir.name) < since:
                continue  # renamed away by a housekeeping sweep, or older than any delivery that counts
            raise EvidenceError("run_unreadable", f"{run_dir.name}: {error}") from error
        found.append((started, run_dir.name, run_dir, document))
    return sorted(found, key=lambda run: run[:2])


def lines(run_dir: Path) -> list[bytes]:
    """The complete lines of a run's `events.jsonl`; a last segment with no newline is a write cut short.

    No lines when the file is absent; an `EvidenceError` when it cannot be read."""
    try:
        data = (run_dir / "events.jsonl").read_bytes()
    except FileNotFoundError:
        return []
    except OSError as error:
        raise EvidenceError("run_unreadable", f"{run_dir.name}: {type(error).__name__}") from error
    return data.split(b"\n")[:-1]


def event(line: bytes) -> dict:
    """The event one line holds, `ValueError` when the ledger would refuse it.

    Its members are exactly those its type carries and each is validated as the ledger does, so a line the status
    reader refuses is never evidence."""
    loaded = _strict(line.decode("utf-8"))
    kind = loaded.get("event") if isinstance(loaded, dict) else None
    if kind not in EVENT_MEMBERS:
        raise ValueError("not an event of a known type")
    required = {"event", "at", *EVENT_MEMBERS[kind]}
    if not required <= set(loaded) <= required | set(EVENT_OPTIONAL.get(kind, ())):
        raise ValueError(f"{kind} does not have exactly its members")
    for member, value in loaded.items():
        if member != "event" and not KIND_CHECKS.get((kind, member), MEMBER_CHECKS.get(member, _name))(value):
            raise ValueError(f"{member} of {kind} is not valid")
    if "result" in loaded and loaded["result"] != f"results/{loaded['step']}.{loaded['visit']}.json":
        raise ValueError("result does not name results/<step>.<visit>.json")
    if kind == "call" and loaded["index"] >= loaded["items"]:
        raise ValueError("call index is not below items")
    return loaded
