"""The console's capacity: what each profile's last limit reading says it has left (#860).

Nothing here reads a clock, a file or the environment: `now` is always an argument. Each reset it compares with `now` names its instant to `clock_due` (#2590).

Events: the cache proxy reports one reading per reply that carried the unified limit headers.
`capacity.reading` (project `None`) has the payload

    {"profile": "<name>", "http_status": 429, "status": "rejected", "reset": 1794816000,
     "binding": "7d", "claim": "seven_day", "account": "<id>" | null, "session_id": "<id>" | null,
     "windows": {"7d": {"status": "rejected", "utilization": 1.0, "reset": 1794816000},
                 "5h": {"status": "allowed", "utilization": 0.0, "reset": 1794430800}}}

and `capacity.stop` (project `None`) is added beside it when the reply was a refusal
(`http_status` 429 with `status` "rejected"), with the payload `{"profile", "window", "reset"}`:
`window` is `binding` when set, else the first of "7d", "5h" whose window status is "rejected",
else null; `reset` is that window's reset when known, else the report's `reset`.

`parse_report` validates the proxy's report and returns only the members above, raising
`ValueError` when it is not one: an object; `http_status` an int in 100..599; `status` a token
(`^[a-z0-9_]{1,40}$`); `reset` an int with `0 < reset < 10**11`, or null; `binding` "5h", "7d" or
null; `claim` a token or null; `account` and `session_id` matching `^[A-Za-z0-9-]{1,64}$` or null;
`windows` an object of the keys "5h" and "7d", each `{"status": token | null, "utilization":
number with 0 <= u <= 10 and not a bool | null, "reset": int as above | null}`. Any other member,
anywhere, is dropped and never stored. These bounds are exactly those the proxy's producer
normalizes to, so every document it can produce passes unchanged.

`capacity_state` folds readings onto the last reading per profile (`readings`), the newest reading
per profile and proxy account id (`kept[profile][account]`, the id None among them), and the
profile each id was last seen with (`accounts[account] = profile`, last wins); other kinds and
malformed payloads are ignored. `CapacityState(readings, accounts)` leaves `kept` empty, and a
profile then holds only its last reading.

`out_through[profile]` (issue 2400, ADR-console-117) is folded the same way: the profile's latest out stretch as an
`OutStretch`, absent for a profile never read out. A reading is out when `profile_capacity`, at the reading's own time
(its event's `at`), reads it out; a later out reading replaces the stretch (`through`: its `out_until`, or `math.inf` while
none is known; `seq`: that reading's) and clears its `closers`. A reading of the profile that is not out ends a stretch
still open, or with a reset ahead, at its own time (`through`). A room reading of any other profile that finds a stretch
still open or with a reset ahead is kept beside it as a closer, the first of each run of one proxy account id: the
profile may share the account, and the first such reading that belongs to it is the moment the account had room.
`account_out_through` folds the stretches that belong to one account (below). The service reads it to clear a no-progress
mark at the reset.

`profile_capacity` returns `{"profile", "state", "week_left", "five_hour_left", "week_reset",
"five_hour_reset", "next_reset", "out_until", "read_at"}`, every time an ISO 8601 UTC string.
`week_reset` and `five_hour_reset` are each window's effective reset (below) while it is still
ahead, else null (also when the window is absent from the reading); the owner's page does not draw
them, the guest pool does (#1341). A window's effective reset is its own
`reset` when known, else the reading's `reset` (a refused window that lost its own reset would
otherwise stay out forever, since no request is made while out). A window whose effective reset has
passed reads 100 left and is not out, never its stale utilization; otherwise its left is
`round(100 * max(0, 1 - utilization))`, null when the utilization is unknown, and it is out when its
status is "rejected" or its utilization is at least 1. The reading is refused when its status is
"rejected" and its refusal reset is unknown or still ahead; that reset is the report's `reset`, else
the reset of the window the refusal names (`binding`, else the first of "7d", "5h" that is
"rejected"), so a window that has reset clears a refusal whose top-level reset was lost. `state` is
"out" when refused or any window is out; "reset" when there is a window and every window has passed
(or there is no window and the report's reset has passed); else "ok"; a profile with no reading is
"unknown" with every other member null. `out_until` is the latest known reset among the out windows
and, when refused, the refusal reset (null when none is known, when an out window's own reset is
unknown, since the account is then out past every known reset, when the refusal's own reset is
unknown, or when not out); `next_reset` the
earliest reset still ahead.

`left_candidate(state, profile, folded)` is the reading the profile took under the account it is
about to leave (`signin.entry`'s `left_seq` and `reading_account`): the oldest reading it holds above
the folded `account_seq` that does not carry the folded `left_reading` id (skipped only while the
folded `left_account` differs from its `account`), else None.

`capacity_view(profiles, state, now, signins=None, excluded=frozenset(), pinned=None, owners=..., reads=None)` returns `{"tight", "all_out", "resumes_at",
"no_reading", "profiles": [<profile_capacity>]}` over
exactly the named profiles, sorted: the configured ones, so a profile removed with
`claude-account rm` stops counting at once while its readings stay in the log and the fold. `tight`
is true when exactly one profile has room (state "ok" or "reset") among at least two and every
other profile is out, so a profile with no reading never makes it tight; `all_out` when there is a
profile and every one is out; `resumes_at` the earliest `out_until` then, null when none is known;
`no_reading` is "<n> with no reading yet" over the profiles in state "unknown", null when none.

Each profile entry also carries `"signin"` (#1010): `signin.profile_signin(signins.get(name), now)`
for the optional `signins` argument, the unknown sign-in when it is None or holds no entry for the
profile. A profile whose `signin["state"]` is "signed_out" is left out of the room count, the
no-reading count, `all_out`, `resumes_at` and `tight`, which are evaluated over the other entries
exactly as above (`tight` still needs at least two of them): its client cannot make a request, so
an old reading of it gives no room, and it is not a profile that merely has no reading. It stays in
`profiles`, its reading kept. Without `signins` every result is the same apart from that member.

Each entry also carries `"excluded"` (#1028): whether its name is in the optional `excluded`
collection, always present, after `"signin"`. An excluded profile is left out of the room count,
the no-reading count, `all_out`, `resumes_at` and `tight` as a signed-out entry is, and stays in
`profiles` with its reading and sign-in kept. Without `excluded` every result is the same apart
from that member.

Each entry also carries `"pinned"` (#1029): whether its name is the optional `pinned` name (the
owner's pin, ADR-console-023), always present, after `"excluded"`. It marks the entry for the
session-profile rule (`manager.session_profile`) and changes no aggregate: `tight`, `all_out`,
`resumes_at` and `no_reading` are the same with or without it.
Each entry also carries three members after `"pinned"` (#1036), always present, in this order.
`"account"` is the account name the entry's sign-in reading holds when its state is "signed_in" or
"unknown" (a failed status read does not forget it), else None. `"same_account_as"` is the sorted names of the other entries with the same non-null
account, `[]` when none. `"duplicate_of"` is, for every entry of an account shared by two or more
entries other than the counted one, the counted entry's name, else None. A profile's reading counts
only when it was taken under its current account: of the readings the profile holds (`kept` and
the last) a reading is dropped when its sign-in has an `account_seq` and the reading's `seq` is
not above it (a profile that switched account has no reading until its next one), or when the
sign-in names a `left_account` other than its account and the reading carries the proxy account id
`left_reading` (a late reply of the account it left), shared account or not; the profile's counted
reading is the newest left. A reading that was taken under the account a profile left (the
reading with that id, or with `seq` equal to `account_seq` when the id is None) belongs to that
`left_account`, whichever profile has it now. The account's reading is the newest, by `seq`, of
the counted readings of all of the group's entries, excluded and pinned ones included, and the
readings left under it by profiles that moved away, and every entry of the group takes its
capacity members from it, so which profile took the reading
never decides what the account has left. The counted entry is the minimum by (excluded, not
pinned, name); choosing it never changes the reading, it only decides which profile is launched and
drawn. Every aggregate is evaluated over the entries that are not signed out, not excluded and not
a duplicate, so one account's allowance is counted once.
`counted_reading(state, profile, signin)` is that profile's counted reading (the newest reading it
holds taken under its current account, else None), and its `account` is the proxy account id the
service compares.

Each entry also carries `"owner"` (#1343, ADR-console-087), always present, after
`"duplicate_of"`: the login the optional `owners` mapping (profile to the colleague who added it)
gives the profile, else None. The owner's page shows it beside the row; it changes no aggregate and
no other member, and without `owners` every entry's `owner` is None.

`capacity_view` also returns `"words"` (#1799, ADR-console-033): a copy of `CAPACITY_WORDS`, the fixed
phrases the strip, the promoted list, the account rows and the guest pool line say, so the page composes none
of them. `account` is the prefix of a named row; `out_until` and `out_unknown` say an account has no allowance
left (with and without a known reset); `signed_out` and `excluded` say why an account is not counted;
`every_excluded` is the strip's word when every account is excluded; `need_one` and `need_many` (whose `{n}`
the page fills in) name how many accounts need signing in; `pool_out_until` and `pool_out_unknown` are the
guest pool's line. The page appends only the reset time, which it formats in the browser's own zone, so
`EMPTY` carries the table too and `guest.pool_view` passes it on as `pool.words`.

Each entry also carries `"read"` (issue 2466, ADR-console-006), always present, after `"owner"`: how the latest
allowance read of an account with no reading stands. The optional `reads` mapping gives each profile its
`ReadAttempt(running, failed, kind, next_due)`, the service's latest attempt (`next_due` epoch seconds, None while it
runs). `read` is None when the entry's sign-in is "signed_out", when its `state` is not "unknown" (it has a counted
reading, the shared reading of a duplicate group included), or when `reads` names no attempt for it, so it is None
for every entry when `reads` is omitted. Otherwise it is `{"state", "kind", "next_at"}`: `state` "running" while the
attempt runs (it wins over an earlier failure; `kind` and `next_at` are then null), "failed" when it failed (`kind`
one of `probe.KINDS` with `not_installed` named `missing`, null for any other failure, and `next_at` the ISO time of the next try), else "not_run" (`kind`
null, `next_at` the ISO time of the first read). It changes no aggregate: `tight`, `all_out`, `resumes_at` and
`no_reading` are the same with or without `reads`. The words for it are `read_running` (being read now);
`read_failed_<kind>` for each of those kinds and `read_failed` for a failure of no known kind; `read_next`, the
lead-in of the next-try time after a failure, and `read_not_run`, the lead-in of the first-read time. The page adds
only that time, in the browser's own zone.

The quota move's choice of target (`room_for_move`, `move_account`, `move_note`) follows the view, below it.
"""

import math
import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from types import MappingProxyType

from agent_tools.console import clock_due, manager, probe, sprints
from agent_tools.console import signin as signin_state
from agent_tools.console.event_log import Event

READING = "capacity.reading"
STOP = "capacity.stop"
WINDOWS = ("5h", "7d")
MAX_RESET = 10**11
MAX_UTILIZATION = 10

_TOKEN = re.compile(r"[a-z0-9_]{1,40}")
_ID = re.compile(r"[A-Za-z0-9-]{1,64}")


@dataclass(frozen=True)
class Reading:
    profile: str
    account: str | None
    session_id: str | None
    http_status: int
    status: str
    reset: int | None
    binding: str | None
    claim: str | None
    windows: dict
    seq: int
    at: str


MAX_CLOSERS = 32


@dataclass(frozen=True)
class OutStretch:
    """A profile's latest out stretch (`CapacityState.out_through`): it counts through `through` (epoch seconds, `math.inf`
    while open); `seq` is the seq of its latest out reading; `closers` the room readings of each other profile found
    after it, `profile: ((seq, at seconds, proxy account id), ...)` oldest first, one per run of the same account id
    (a reading of the id None is always kept), at most `MAX_CLOSERS` (the first and the newest ones)."""

    through: float
    seq: int
    closers: Mapping[str, tuple[tuple[int, float, str | None], ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class CapacityState:
    readings: dict[str, Reading]
    accounts: dict[str, str]
    kept: dict[str, dict[str | None, Reading]] = field(default_factory=dict)
    out_through: dict[str, OutStretch] = field(default_factory=dict)


def _token(value: object, name: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, str) and _TOKEN.fullmatch(value):
        return value
    raise ValueError(f"{name} is not a token")


def _identifier(value: object, name: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, str) and _ID.fullmatch(value):
        return value
    raise ValueError(f"{name} is not an identifier")


def _reset(value: object, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool) and 0 < value < MAX_RESET:
        return value
    raise ValueError(f"{name} is not a reset time")


def _utilization(value: object) -> float | None:
    if value is None:
        return None
    if (isinstance(value, (int, float)) and not isinstance(value, bool)
            and 0 <= value <= MAX_UTILIZATION):
        return value
    raise ValueError("utilization is out of range")


def _window(value: object, name: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"window {name} is not an object")
    return {"status": _token(value.get("status"), f"{name} status"),
            "utilization": _utilization(value.get("utilization")),
            "reset": _reset(value.get("reset"), f"{name} reset")}


def parse_report(document: object) -> dict:
    """The whitelisted members of the proxy's report; `ValueError` when it is not one."""
    if not isinstance(document, dict):
        raise ValueError("a report is an object")
    http_status = document.get("http_status")
    if not isinstance(http_status, int) or isinstance(http_status, bool) \
            or not 100 <= http_status <= 599:
        raise ValueError("http_status is not an HTTP status")
    status = _token(document.get("status"), "status")
    if status is None:
        raise ValueError("status is required")
    binding = document.get("binding")
    if binding is not None and binding not in WINDOWS:
        raise ValueError("binding is not a window")
    windows = document.get("windows", {})
    if not isinstance(windows, dict):
        raise ValueError("windows is not an object")
    return {
        "http_status": http_status,
        "status": status,
        "reset": _reset(document.get("reset"), "reset"),
        "binding": binding,
        "claim": _token(document.get("claim"), "claim"),
        "account": _identifier(document.get("account"), "account"),
        "session_id": _identifier(document.get("session_id"), "session_id"),
        "windows": {name: _window(windows[name], name) for name in WINDOWS if name in windows},
    }


FIGURES = ("account", "http_status", "status", "reset", "binding", "claim", "windows")


def _figure(held: Reading) -> tuple:
    return tuple(getattr(held, name) for name in FIGURES)


def figures(state: CapacityState, signins: Mapping[str, signin_state.SignIn] | None = None) -> CapacityState:
    """`state` as the page derives from it: each Reading, in `readings` and in `kept`, without its `at` and `session_id`, and
    with its `seq` replaced by its rank among the seqs of every reading in `state` and the `account_seq` of each of `signins`.

    The page compares seqs only with each other and with an `account_seq` (`_current`, `left_candidate`, `_of_left`, the
    newest pick and the pool's dedupe), and a rank keeps every such comparison. Two states with equal figures, drawn under
    the same `signins`, draw the same page apart from `read_at` (the time of the reading), so the pass's quiet compare treats
    them as equal (#2701); a reading that falls on the other side of an `account_seq` is not equal. `accounts` and
    `out_through` are kept whole.
    """
    held = [*state.readings.values(), *(r for each in state.kept.values() for r in each.values())]
    bounds = (one.account_seq for one in (signins or {}).values() if one.account_seq is not None)
    ranks = {seq: rank for rank, seq in enumerate(sorted({*(r.seq for r in held), *bounds}))}

    def bare(reading: Reading) -> Reading:
        return replace(reading, seq=ranks[reading.seq], at="", session_id=None)

    return CapacityState({name: bare(reading) for name, reading in state.readings.items()}, state.accounts,
                         {name: {key: bare(reading) for key, reading in each.items()} for name, each in state.kept.items()},
                         state.out_through)


def repeats(held: Reading | None, report: dict) -> bool:
    """True when `report` says what the folded `held` reading says on what the page derives from.

    The page derives from `FIGURES` (the account, `http_status`, `status`, `reset`, `binding`, `claim` and `windows`, the tuple
    `figures` keeps); `seq` and `at` (its time) and `session_id` are ignored. No view code reads `session_id`, and one account's
    sessions alternate their readings with equal values (524 of the 528 changes in one live hour, #2553), so the row is still
    stored and folded but must not mark the view.

    A refusal is never a repeat: it also appends a `capacity.stop` row.
    """
    return (held is not None and not _refusal(report)
            and _figure(held) == tuple(report[name] for name in FIGURES))


def _refusal(report: dict) -> bool:
    return report["http_status"] == 429 and report["status"] == "rejected"


def _stopped_window(binding: str | None, windows: dict) -> str | None:
    """The window a refusal names: `binding`, else the first of "7d", "5h" that is "rejected"."""
    if binding is not None:
        return binding
    return next((w for w in ("7d", "5h") if windows.get(w, {}).get("status") == "rejected"), None)


def report_entries(report: dict, profile: str) -> list[tuple[str, None, dict]]:
    """The `capacity.reading` entry for a parsed report, plus a `capacity.stop` when it is a refusal."""
    entries: list[tuple[str, None, dict]] = [(READING, None, {**report, "profile": profile})]
    if _refusal(report):
        windows = report["windows"]
        name = _stopped_window(report["binding"], windows)
        reset = windows.get(name, {}).get("reset") if name is not None else None
        if reset is None:
            reset = report["reset"]
        entries.append((STOP, None, {"profile": profile, "window": name, "reset": reset}))
    return entries


def _fold_out(held: dict[str, OutStretch], reading: Reading) -> None:
    """Fold `reading` into `held` (`CapacityState.out_through`): an out reading starts or replaces its profile's stretch;
    one that is not out shortens its own profile's stretch to its time when that is open or has a reset ahead, and is
    kept as a closer of every other profile's such stretch (see `OutStretch`)."""
    at = datetime.fromisoformat(reading.at).timestamp()
    entry = profile_capacity(reading.profile, reading, at)
    if entry["state"] == "out":
        through = math.inf if entry["out_until"] is None else datetime.fromisoformat(entry["out_until"]).timestamp()
        held[reading.profile] = OutStretch(through, reading.seq)
        return
    for name, stretch in list(held.items()):
        if at >= stretch.through:
            continue
        if name == reading.profile:
            held[name] = replace(stretch, through=at)
        else:
            kept = stretch.closers.get(reading.profile, ())
            if kept and reading.account is not None and kept[-1][2] == reading.account:
                continue
            kept = (*kept, (reading.seq, at, reading.account))
            if len(kept) > MAX_CLOSERS:
                kept = (kept[0], *kept[-(MAX_CLOSERS - 1):])
            held[name] = replace(stretch, closers={**stretch.closers, reading.profile: kept})


def capacity_state(events: Iterable[Event], state: CapacityState | None = None) -> CapacityState:
    readings = dict(state.readings) if state else {}
    accounts = dict(state.accounts) if state else {}
    kept = {name: dict(held) for name, held in state.kept.items()} if state else {}
    out_through = dict(state.out_through) if state else {}
    for event in events:
        if event.kind != READING:
            continue
        profile = event.payload.get("profile")
        if not isinstance(profile, str) or not profile:
            continue
        try:
            report = parse_report(event.payload)
        except ValueError:
            continue
        readings[profile] = Reading(
            profile, report["account"], report["session_id"], report["http_status"],
            report["status"], report["reset"], report["binding"], report["claim"],
            report["windows"], event.seq, event.at)
        kept.setdefault(profile, {})[report["account"]] = readings[profile]
        if report["account"] is not None:
            accounts[report["account"]] = profile
        _fold_out(out_through, readings[profile])
    return CapacityState(readings, accounts, kept, out_through)


def _iso(seconds: int | None) -> str | None:
    return None if seconds is None else datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def profile_capacity(profile: str, reading: Reading | None, now: float) -> dict:
    if reading is None:
        return {"profile": profile, "state": "unknown", "week_left": None,
                "five_hour_left": None, "week_reset": None, "five_hour_reset": None,
                "next_reset": None, "out_until": None, "read_at": None}
    left: dict[str, int | None] = {}
    resets: dict[str, int | None] = {}
    passed: dict[str, bool] = {}
    out_resets: list[int | None] = []
    for name, window in reading.windows.items():
        reset = window["reset"] if window["reset"] is not None else reading.reset
        utilization = window["utilization"]
        has_passed = reset is not None and now >= reset
        resets[name] = reset
        passed[name] = has_passed
        left[name] = 100 if has_passed else (
            None if utilization is None else round(100 * max(0.0, 1.0 - utilization)))
        if not has_passed and (window["status"] == "rejected"
                               or (utilization is not None and utilization >= 1.0)):
            out_resets.append(reset)
    stopped = reading.reset
    if stopped is None:
        name = _stopped_window(reading.binding, reading.windows)
        stopped = reading.windows.get(name, {}).get("reset") if name is not None else None
    refused = reading.status == "rejected" and (stopped is None or now < stopped)
    out = refused or bool(out_resets)
    if out:
        state = "out"
    elif passed and all(passed.values()):
        state = "reset"
    elif not passed and reading.reset is not None and now >= reading.reset:
        state = "reset"
    else:
        state = "ok"
    week_reset, five_hour_reset = (
        _iso(r) if r is not None and r > now else None for r in (resets.get("7d"), resets.get("5h")))
    known_out = [r for r in out_resets if r is not None]
    if refused and stopped is not None:
        known_out.append(stopped)
    ahead = [r for r in (*resets.values(), reading.reset) if r is not None and r > now]
    for reset in (*ahead, stopped):  # each comparison of `now` with a reset flips there (a window passing, a refusal ending)
        if reset is not None:
            clock_due.flips_at(now * 1000, reset * 1000)
    return {
        "profile": profile,
        "state": state,
        "week_left": left.get("7d"),
        "five_hour_left": left.get("5h"),
        "week_reset": week_reset,
        "five_hour_reset": five_hour_reset,
        "next_reset": _iso(min(ahead)) if ahead else None,
        "out_until": (_iso(max(known_out))
                      if out and known_out and None not in out_resets
                      and not (refused and stopped is None) else None),
        "read_at": reading.at,
    }


def _pool(state: CapacityState, name: str) -> list[Reading]:
    """Every reading the profile holds: its newest per proxy account id, and its last."""
    pool = list(state.kept.get(name, {}).values())
    last = state.readings.get(name)
    if last is not None and all(held.seq != last.seq for held in pool):
        pool.append(last)
    return pool


def left_candidate(state: CapacityState, name: str,
                   folded: signin_state.SignIn | None) -> Reading | None:
    """The reading the profile took under the account it is about to leave, else None.

    The oldest of the readings it holds above the folded sign-in's `account_seq` and not carrying
    its `left_reading` id while that left account is not the one it is on again (a left account it
    has signed back in to is inactive, so its id skips nothing): the profile was on that account
    when the boundary was set, so its first reading after it was taken there, while a newer one
    may already be the next account's (the account changed before the status was read).
    """
    boundary = (folded.account_seq or 0) if folded is not None else 0
    left = _left(folded)
    skip = left[1] if left is not None else None
    return min((r for r in _pool(state, name)
                if r.seq > boundary and (skip is None or r.account != skip)),
               key=lambda r: r.seq, default=None)


def _left(one: signin_state.SignIn | None) -> tuple[str, str | None] | None:
    """The account the profile left and the proxy account id its readings carried, else None."""
    if one is None or one.left_account is None or one.left_account == one.account:
        return None
    return one.left_account, one.left_reading


def _current(reading: Reading, one: signin_state.SignIn | None,
             left: tuple[str, str | None] | None) -> bool:
    """Whether the reading was taken under the profile's current account."""
    if one is not None and one.account_seq is not None and reading.seq <= one.account_seq:
        return False
    return not (left is not None and left[1] is not None and reading.account == left[1])


def counted_reading(state: CapacityState, name: str,
                    one: signin_state.SignIn | None) -> Reading | None:
    """The newest reading the profile holds taken under its current account, else None."""
    left = _left(one)
    return max((r for r in _pool(state, name) if _current(r, one, left)),
               key=lambda r: r.seq, default=None)


def _of_left(reading: Reading, one: signin_state.SignIn, left: tuple[str, str | None]) -> bool:
    """Whether the reading was taken under the account the profile left."""
    if left[1] is not None:
        return reading.account == left[1]
    return reading.seq == one.account_seq


CAPACITY_WORDS = MappingProxyType({
    "account": "account",
    "out_until": "no allowance left until",
    "out_unknown": "no allowance left, reset time unknown",
    "signed_out": "signed out",
    "excluded": "excluded",
    "every_excluded": "every account excluded",
    "need_one": "1 account needs signing in",
    "need_many": "{n} accounts need signing in",
    "pool_out_until": "No account has allowance left until",
    "pool_out_unknown": "No account has allowance left; when one comes back is unknown.",
    "read_running": "being read now",
    "read_failed": "the read failed",
    "read_failed_missing": "the read could not start: the program is missing",
    "read_failed_timed_out": "the read timed out",
    "read_failed_unavailable": "the read could not run",
    "read_failed_exited": "the read ended with an error",
    "read_next": "the next try is at",
    "read_not_run": "not read yet; the next read is at",
})


# `probe.KINDS` members the view names differently: its words table and its JSON are read by tests that forbid the
# substring "stalled", which `not_installed` and the key built from it carry.
READ_KIND_NAMES = MappingProxyType({"not_installed": "missing"})


@dataclass(frozen=True)
class ReadAttempt:
    """A profile's latest allowance read (`capacity_view`'s `reads`): `running` while its probe is in flight, `failed`
    with `kind` (a `probe.KINDS` member, else None) when the last one raised, `next_due` epoch seconds (None while
    it runs)."""

    running: bool
    failed: bool
    kind: str | None
    next_due: float | None


def _read(attempt: ReadAttempt) -> dict:
    """The `read` member of an entry with no reading, from its latest attempt."""
    if attempt.running:
        return {"state": "running", "kind": None, "next_at": None}
    next_at = None if attempt.next_due is None else _iso(math.ceil(attempt.next_due))
    if attempt.failed:
        kind = attempt.kind if attempt.kind in probe.KINDS else None
        return {"state": "failed", "kind": READ_KIND_NAMES.get(kind, kind), "next_at": next_at}
    return {"state": "not_run", "kind": None, "next_at": next_at}


def capacity_view(profiles: Iterable[str], state: CapacityState, now: float,
                  signins: Mapping[str, signin_state.SignIn] | None = None,
                  excluded: Collection[str] = frozenset(),
                  pinned: str | None = None,
                  owners: Mapping[str, str] = MappingProxyType({}),
                  reads: Mapping[str, ReadAttempt] | None = None) -> dict:
    names = sorted(set(profiles))
    signins = signins or {}
    counted: dict[str, Reading | None] = {}
    left_readings: dict[str, list[Reading]] = {}
    entries = []
    for name in names:
        one = signins.get(name)
        left = _left(one)
        pool = _pool(state, name)
        counted[name] = counted_reading(state, name, one)
        if left is not None:
            left_readings.setdefault(left[0], []).extend(
                r for r in pool if _of_left(r, one, left))
        entries.append({**profile_capacity(name, counted[name], now),
                        "signin": signin_state.profile_signin(one, now),
                        "excluded": name in excluded,
                        "pinned": name == pinned,
                        "account": one.account if one is not None
                        and one.state in ("signed_in", "unknown") else None,
                        "same_account_as": [],
                        "duplicate_of": None,
                        "owner": owners.get(name),
                        "read": None})
    groups: dict[str, list[dict]] = {}
    for entry in entries:
        if entry["account"] is not None:
            groups.setdefault(entry["account"], []).append(entry)
    for account, group in groups.items():
        held = [counted[e["profile"]] for e in group if counted[e["profile"]] is not None]
        held.extend(left_readings.get(account, ()))
        newest = max(held, key=lambda r: r.seq) if held else None
        keeper = min(group, key=lambda e: (e["excluded"], not e["pinned"], e["profile"]))
        for entry in group:
            entry.update(profile_capacity(entry["profile"], newest, now))
            entry["same_account_as"] = sorted(e["profile"] for e in group if e is not entry)
            if entry is not keeper:
                entry["duplicate_of"] = keeper["profile"]
    for entry in entries:
        attempt = (reads or {}).get(entry["profile"])
        if (attempt is not None and entry["signin"]["state"] != "signed_out"
                and entry["state"] == "unknown"):
            entry["read"] = _read(attempt)
    considered = [entry for entry in entries
                  if entry["signin"]["state"] != "signed_out" and not entry["excluded"]
                  and entry["duplicate_of"] is None]
    room = sum(entry["state"] in ("ok", "reset") for entry in considered)
    unknown = sum(entry["state"] == "unknown" for entry in considered)
    all_out = bool(considered) and all(entry["state"] == "out" for entry in considered)
    until = [entry["out_until"] for entry in considered if entry["out_until"] is not None]
    return {
        "tight": len(considered) >= 2 and room == 1 and all(
            entry["state"] == "out" for entry in considered
            if entry["state"] not in ("ok", "reset")),
        "all_out": all_out,
        "resumes_at": min(until) if all_out and until else None,
        "no_reading": f"{unknown} with no reading yet" if unknown else None,
        "profiles": entries,
        "words": dict(CAPACITY_WORDS),
    }


EMPTY = capacity_view((), CapacityState({}, {}), 0.0)


def account_out_through(view: Mapping, state: CapacityState, signins: Mapping[str, signin_state.SignIn],
                        profile: str) -> float | None:
    """The latest moment `profile`'s account is shown out (issue 2400, ADR-console-117): the largest `through` of the
    out stretches that belong to it, each cut at its first closer that belongs to it too; None when there is none.

    The account is the profile and its `same_account_as`, and the profiles that left it (the view credits their readings
    under it): a reading of a current member counts when it is above the member's `account_seq`, one of a member that
    left, at or below it."""
    entry = next((e for e in view["profiles"] if e["profile"] == profile), None)
    if entry is None:
        return None
    current = {profile, *entry["same_account_as"]}
    left = {name for name, one in signins.items() if name not in current and entry["account"] is not None
            and (gone := _left(one)) is not None and gone[0] == entry["account"]}

    def belongs(name: str, seq: int) -> bool:
        boundary = signins[name].account_seq or 0 if name in signins else 0
        return seq > boundary if name in current else name in left and seq <= boundary

    through = []
    for name in current | left:
        stretch = state.out_through.get(name)
        if stretch is not None and belongs(name, stretch.seq):
            firsts = (next((at for seq, at, _ in kept if belongs(closer, seq)), None)
                      for closer, kept in stretch.closers.items())
            through.append(min([stretch.through, *(at for at in firsts if at is not None)]))
    return max(through, default=None)


# Which profile a quota move may take a manager to: pure functions of the capacity view and the
# readings the caller passes. They live here, not in `service` or `view`, which are over the size limit.
UNMATCHED_REASON = ("the session registry lists the manager under the sprint's name, "
                    "but no session the console holds carries that name")
NO_ROOM_TEXT = f"{manager.ACCOUNT_OUT_PREFIX}: no other account has room"
UNMATCHED_TEXT = (f"{manager.ACCOUNT_OUT_PREFIX}: its move did not start because the console "
                  "could not match its session")
CALLED_OFF_TEXT = f"{manager.ACCOUNT_OUT_PREFIX}: its move to an account with room was called off"
NO_ROOM_REFUSAL = "no other account has room"


@dataclass(frozen=True)
class MoveNote:
    """The sprint line's sentence for a manager out of quota that is not moving, and whether it offers the move."""

    text: str
    offer: bool


def move_note(target: str | None, cancelled: bool, unmatched: bool) -> MoveNote | None:
    """Why a manager out of quota is not moved: no target has room, its session is unmatched or its move was called off."""
    if target is None:
        return MoveNote(NO_ROOM_TEXT, False)
    if unmatched:
        return MoveNote(UNMATCHED_TEXT, True)
    return MoveNote(CALLED_OFF_TEXT, True) if cancelled else None


def move_account(view: Mapping, readings: CapacityState, signins: Mapping,
                 profile: str) -> tuple[str | None, str | None]:
    """The identity of `profile`'s account, its sign-in account and its counted reading's account id."""
    entry = {e["profile"]: e for e in view["profiles"]}.get(profile)
    own = counted_reading(readings, profile, signins.get(profile))
    return (entry["account"] if entry is not None else None,
            own.account if own is not None else None)


def account_ids(readings: CapacityState, signins: Mapping,
                by_name: Mapping[str, Mapping], profile: str) -> set[str]:
    """The account ids the counted readings of `profile` and its sign-in aliases carry."""
    entry = by_name.get(profile)
    names = [profile, *(entry["same_account_as"] if entry is not None else ())]
    held = (counted_reading(readings, name, signins.get(name)) for name in names)
    return {reading.account for reading in held
            if reading is not None and reading.account is not None}


def room_for_move(view: Mapping, readings: CapacityState, signins: Mapping,
                  waiting_logins: frozenset[str], sprint: sprints.SprintState, mine: str | None,
                  choice: object) -> bool:
    """Whether `choice` is another account with room than `mine`, the profile the sprint's manager runs under
    (`manager.live_profile`, given by the caller, issue 2539).

    The reading behind the entry may be an alias's (profiles on one sign-in share the newest),
    so the account ids of the readings of `choice` and its aliases are compared with the
    manager's. A duplicate of any profile is not a move, and a colleague's account kept for a
    waiting sprint of another login is not either (the rule `manager.choose_profile` applies).
    """
    if not isinstance(choice, str) or choice == mine:
        return False
    by_name = {entry["profile"]: entry for entry in view["profiles"]}
    chosen = by_name.get(choice)
    if chosen is None or not manager.has_room(chosen) or chosen.get("duplicate_of") is not None:
        return False
    if mine in chosen["same_account_as"]:
        return False
    starter = sprint.started_by
    owners = {owner for name in (choice, *chosen["same_account_as"])
              if (owner := (by_name.get(name) or {}).get("owner")) is not None}
    if any(login in waiting_logins and login != starter for login in owners):
        return False
    if mine is None:
        return True
    return not (account_ids(readings, signins, by_name, mine)
                & account_ids(readings, signins, by_name, choice))
