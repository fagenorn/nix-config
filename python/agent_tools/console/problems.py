"""`problems`: the problems a manager or a step agent met, one counted entry per key (#2489, ADR-console-135).

A problem is something that went wrong around the work, not in it: a `kind` (`environment`, `tool`, `task` or
`credential`), a `what` line that names it and `evidence` that shows it. `sprint problem` appends exactly one
`problem.reported` row per call, `{sprint_id, goal, problem: {kind, what, evidence}}`, and `sprint problem --closed
<id>` one `problem.closed` row, `{sprint_id, goal, problem: <id>}`. Both kinds are in `event_log.KEPT_KINDS`.
Nothing raises a card: no view, card or sprint fold reads these rows, so a report never changes what the owner sees.

A report may carry a `key` (a non-blank string of at most `MAX_KEY` characters, #2489): the step engine's retry token for
one entry of one step visit. A report whose `(sprint_id, key)` the fold already holds is no new row and changes no count:
the console answers it with the entry the first one opened or counted into (`keyed`), so a post sent again after a stop
or a crash is counted once. A report with no `key` is counted every time, as before.

`checked(problem)` is the one check, shared by the command's console route and the fold: `kind` is one of `KINDS`;
`what` is one non-blank line of at most `MAX_WHAT` characters (its whitespace collapsed to single spaces); `evidence` is
a non-blank string of at most `MAX_EVIDENCE` characters (stripped). Anything else is a `ValueError` carrying the reason.

`fold(appended, state)` folds the rows into a `Problems` value and never changes the one it is given. A key is the
kind and the `what` line. The first report of a key with no open entry opens an `Entry` whose id is the report row's
`seq`, with count 1; each later report of the key raises the count by one, replaces the evidence with the newest and
adds the sprint to the entry's `sprints`. A key's open entry is ended only by a `problem.closed` row for its id; the
entry stays, closed, so a second close of it is known as one, and a report after that opens a new entry with a new id
and count 1. A row that does not check, or a close for an id that is not an open entry, changes nothing.

The readers: `open_entries(state)` (every open entry, oldest first), `open_for(state, kind, what)`, `visible(entry,
sprint_id)` (which sprint may see and close an entry: every sprint for an `environment` or `credential` problem, only
the sprints that reported a `task` or `tool` problem) and `closable(state, problem_id, sprint_id)` (the entry a
sprint's close may end, else `sprints.Refused`).

What a sprint's inbox shows (#2489): `visible_entries(state, sprint_id)` is the open entries the sprint sees, oldest
first, and `listing(entries)` is the `/api/problems` answer's list, `{"problem": id, "kind", "count", "what"}` each
(never the evidence). `block(listing)` is the inbox's problem block: the head `BLOCK_HEAD` and one `- problem <id>,
<kind>, count <n>: <what>` line each, or `""` for an empty list.
"""

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace

from agent_tools.canonical import reject_duplicate_keys, reject_nonfinite_literal
from agent_tools.console import sprints
from agent_tools.console.event_log import PROBLEM_CLOSED, PROBLEM_REPORTED, Event

KINDS = ("environment", "tool", "task", "credential")
HOST_KINDS = frozenset({"environment", "credential"})  # the kinds every sprint on the host sees
MAX_WHAT = 200
MAX_EVIDENCE = 2000
MAX_KEY = 200

BLOCK_HEAD = "Open problems on this host (information only, never a card):"
UNKNOWN = "no such open problem"
ALREADY_CLOSED = "this problem was already closed"


@dataclass(frozen=True)
class Entry:
    """One problem key's entry: opened by the report row `problem_id` names, closed by a `problem.closed` row."""
    problem_id: int
    kind: str
    what: str
    count: int
    evidence: str
    sprints: frozenset[str]
    closed_at: str | None = None


@dataclass(frozen=True)
class Problems:
    """Every entry by id, and the id of each key's open entry."""
    entries: Mapping[int, Entry] = field(default_factory=dict)
    open_ids: Mapping[tuple[str, str], int] = field(default_factory=dict)
    keyed: Mapping[tuple[str, str], int] = field(default_factory=dict)  # (sprint_id, key) -> the entry id it counted into


EMPTY = Problems()


def checked(problem: object) -> dict:
    """The problem as stored, `{kind, what, evidence}`; `ValueError` with the reason for one that is not valid."""
    if not isinstance(problem, dict) or set(problem) != {"kind", "what", "evidence"}:
        raise ValueError("a problem is an object of kind, what and evidence")
    kind, what, evidence = problem["kind"], problem["what"], problem["evidence"]
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    if not isinstance(what, str) or not what.strip() or len(what.strip().splitlines()) != 1:
        raise ValueError("what must be one non-blank line")
    what = " ".join(what.split())
    if len(what) > MAX_WHAT:
        raise ValueError(f"what is at most {MAX_WHAT} characters")
    if not isinstance(evidence, str) or not evidence.strip():
        raise ValueError("evidence must be a non-blank string")
    evidence = evidence.strip()
    if len(evidence) > MAX_EVIDENCE:
        raise ValueError(f"evidence is at most {MAX_EVIDENCE} characters")
    return {"kind": kind, "what": what, "evidence": evidence}


def checked_key(key: object) -> str:
    """The retry key as sent; `ValueError` for one that is not a non-blank string of at most `MAX_KEY` characters."""
    if not isinstance(key, str) or not key.strip() or len(key) > MAX_KEY:
        raise ValueError(f"key must be a non-blank string of at most {MAX_KEY} characters")
    return key


def parse_request(body: bytes) -> tuple[str, str, dict | None, int | None, str | None]:
    """`(sprint_id, secret, problem, closed, key)` of a `/api/problem` body: one of `problem` (checked) and `closed` is
    set; `key` (checked) only comes with `problem`."""
    try:
        value = json.loads(body.decode("utf-8"), object_pairs_hook=reject_duplicate_keys,
                           parse_constant=reject_nonfinite_literal)
    except RecursionError as error:
        raise ValueError("the body is nested too deeply") from error
    if (not isinstance(value, dict) or not {"sprint_id", "secret"} <= set(value)
            or len(set(value) - {"key"}) != 3 or ("key" in value and "problem" not in value)):
        raise ValueError("the body must be an object of sprint_id, secret and one of problem (with an optional key) or closed")
    sprint_id = value["sprint_id"]
    if not isinstance(sprint_id, str) or sprints.SPRINT_ID.fullmatch(sprint_id) is None:
        raise ValueError("sprint_id must be 16 lowercase hex characters")
    if not isinstance(value["secret"], str):
        raise ValueError("secret must be a string")
    if "problem" in value:
        return (sprint_id, value["secret"], checked(value["problem"]), None,
                checked_key(value["key"]) if "key" in value else None)
    closed = value.get("closed")
    if not isinstance(closed, int) or isinstance(closed, bool) or closed < 1:
        raise ValueError("closed must be an integer of at least 1")
    return sprint_id, value["secret"], None, closed, None


def fold(appended: Iterable[Event], state: Problems | None = None) -> Problems:
    """`state` with the problem rows of `appended` folded in; `state` itself when none changes it."""
    state = EMPTY if state is None else state
    rows = [event for event in appended if event.kind in (PROBLEM_REPORTED, PROBLEM_CLOSED)]
    if not rows:  # an unrelated event copies nothing
        return state
    entries, open_ids, keyed = dict(state.entries), dict(state.open_ids), dict(state.keyed)
    changed = False
    for event in rows:
        payload = event.payload
        if event.kind == PROBLEM_REPORTED:
            sprint_id = payload.get("sprint_id")
            try:
                problem = checked(payload.get("problem"))
                key = checked_key(payload["key"]) if "key" in payload else None
            except ValueError:
                continue
            if not isinstance(sprint_id, str) or (key is not None and (sprint_id, key) in keyed):
                continue
            problem_key = (problem["kind"], problem["what"])
            open_id = open_ids.get(problem_key)
            if open_id is None:
                entries[event.seq] = Entry(event.seq, problem["kind"], problem["what"], 1,
                                           problem["evidence"], frozenset({sprint_id}))
                open_ids[problem_key] = open_id = event.seq
            else:
                entry = entries[open_id]
                entries[open_id] = replace(entry, count=entry.count + 1, evidence=problem["evidence"],
                                           sprints=entry.sprints | {sprint_id})
            if key is not None:
                keyed[(sprint_id, key)] = open_id
            changed = True
        else:
            problem_id = payload.get("problem")
            entry = entries.get(problem_id) if isinstance(problem_id, int) else None
            if entry is None or entry.closed_at is not None:
                continue
            entries[problem_id] = replace(entry, closed_at=event.at)
            del open_ids[(entry.kind, entry.what)]
            changed = True
    return Problems(entries, open_ids, keyed) if changed else state


def keyed_entry(state: Problems, sprint_id: str, key: str) -> Entry | None:
    """The entry the report of `key` counted into, if the sprint already sent it."""
    problem_id = state.keyed.get((sprint_id, key))
    return None if problem_id is None else state.entries[problem_id]


def open_entries(state: Problems) -> list[Entry]:
    """Every open entry, oldest first."""
    return [state.entries[problem_id] for problem_id in sorted(state.open_ids.values())]


def open_for(state: Problems, kind: str, what: str) -> Entry | None:
    """The open entry of the key `kind` and `what`, if any."""
    problem_id = state.open_ids.get((kind, what))
    return None if problem_id is None else state.entries[problem_id]


def visible(entry: Entry, sprint_id: str) -> bool:
    """Whether the sprint sees the entry: every environment and credential problem, its own task and tool problems."""
    return entry.kind in HOST_KINDS or sprint_id in entry.sprints


def visible_entries(state: Problems, sprint_id: str) -> list[Entry]:
    """The open entries the sprint sees, oldest first."""
    return [entry for entry in open_entries(state) if visible(entry, sprint_id)]


def listing(entries: Iterable[Entry]) -> list[dict]:
    """The `/api/problems` list: id, kind, count and what of each entry; the evidence stays in the log."""
    return [{"problem": entry.problem_id, "kind": entry.kind, "count": entry.count, "what": entry.what}
            for entry in entries]


def block(entries: list) -> str:
    """The inbox's problem block for a `/api/problems` list, or `""` for none; `ValueError` for a list not of that shape."""
    lines = []
    for entry in entries:
        try:
            problem_id, kind, count, what = entry["problem"], entry["kind"], entry["count"], entry["what"]
        except (KeyError, TypeError) as error:
            raise ValueError(f"a problem entry is not an object of problem, kind, count and what: {error}") from error
        if type(problem_id) is not int or type(count) is not int or not isinstance(kind, str) or not isinstance(what, str):
            raise ValueError("a problem entry has a member of the wrong type")
        lines.append(f"- problem {problem_id}, {kind}, count {count}: {' '.join(what.split())}")
    return "\n".join([BLOCK_HEAD, *lines]) if lines else ""


def closable(state: Problems, problem_id: int, sprint_id: str) -> Entry:
    """The entry the sprint may close, else `sprints.Refused`: one it cannot see reads as unknown."""
    entry = state.entries.get(problem_id)
    if entry is None or not visible(entry, sprint_id):
        raise sprints.Refused(UNKNOWN)
    if entry.closed_at is not None:
        raise sprints.Refused(ALREADY_CLOSED)
    return entry
