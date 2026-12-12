"""What each job kind costs of the host's memory budget, worked out from the slot history (issue 2638).

On a host that states `memory_budget_gib`, one pool of memory replaces the build-slot and verify-slot counts for the sessions'
heavy starts. This module is the pure part: it reads no file and starts no process.

`charges(records, now)` is the charge of each job kind (`verify_history.job_kind`, the line's `kind`) over the 7 days before `now`,
an epoch second, from the lines that carry a `tree_peak_bytes`, that a run's tree reached:
- a kind with fewer than `MIN_RECORDS` such lines is `UNMEASURED_BYTES` (8 GiB), whatever they hold;
- else its nearest-rank p90 (`verify_history.nearest_rank_p90`), at least `MIN_CHARGE_BYTES` (0.5 GiB);
- else its 7-day maximum when that is over twice the p90, so a heavy-tailed kind is charged for the run that reached it.

A line counts when it ended after `now` less 7 days and no later than `now` (a line that ended later is a record of the future).
A run that ended before the sampler's first reading (held under `verify_tree.TREE_FIRST_SECONDS`, no peak, not `tree_peak_outer`) is
a record of its kind at `peakless_peaks(records, now)`: the nearest-rank p90 of the kind's short runs, those with a peak that held
under `SHORT_RUN_SECONDS` and were read once at most, or `MIN_CHARGE_BYTES` when it has none; never zero. A `tree_peak_outer` line
adds nothing, its memory being inside the outer run's peak, and a peakless line held longer (a failed sampler) is no record.

An overrun needs no rule of its own: its recorded peak is in the next computation. A kind with no line in the table is
unmeasured as well, so the caller charges `UNMEASURED_BYTES` for it.

`ci_held_peak(records, start, end)` is the most memory, by tree peak, that `ci: true` lines held at once within the window
`start`..`end` (epoch seconds). A line holds from the end of its wait (its start plus `waited_seconds`) for its `held_seconds`; a
line with no hold, no peak or no `ci: true` (an older line reads as not CI) adds nothing, and a hold that ends as another begins
does not overlap it.

`effective_budget(declared_gib, records, now)` is the declared `memory_budget_gib` less the 7-day `ci_held_peak`, never under
`MIN_CHARGE_BYTES`. Nothing is counted as already within the declared figure: the 04:24 derivation of the figure held no CI line.

`most_free`, `never_fits`, `runs_alone`, `reserver` and `next_start` (and the `Admission` methods of those names) take `freeing`, the
memory each holder frees when it ends, in the order of `held` (`held` itself when none is given). The caller works it out per holder:
the holder's measured use while that use is fresh (written within `FLOOR_STALE_SECONDS`, and not ahead of now), else its charge, so a
holder that samples nothing counts at its charge. The never-fits judgement counts `freeing`; the budget sum and the `admitted` and
`passed` charges stay on charges. A use under a charge makes a job that fits only beside the charge a never-fit one.

`next_start(held, line, budget, floor, admitted, passed, alone, waited, freeing)` answers which waiter of `line` may start now, as its index, or
None. `held` is the charge of each running holder, `line` the charges of the waiters in service order, `floor` a `FloorReading`,
`admitted` the charges of the holders admitted at or after the reading's `available_at`, `passed` the charges of the holders that
arrived after the reserving waiter (the ones that started past it), `alone` whether a holder runs alone and `waited` the seconds the
first waiter has waited. Every charge is capped at `budget`, so a kind charged over it starts once nothing is held rather than
starving. Nothing starts while `alone` is true. A waiter may start when
- fewer than `MAX_HOLDERS` are held;
- the held charges and its own fit `budget`;
- the reading's `available_bytes` less its `floor_bytes` and less `admitted` covers its own charge;
- and, for a waiter after the reserving one, the reserving waiter's charge, which it reserves because that waiter cannot start, fits
  beside its own and beside the `passed` charges. The reserving waiter is the first whose charge can ever fit (`never_fits`): it is
  the first waiter, unless that one's charge is more than the most that can be free above the floor even with every holder ended
  (`most_free`, the reading less the floor plus what the holders free once they end: the `freeing` of each, below). Only it reserves. The holders it waits on are not added to
  that sum, as it does not fit beside them and no later job could ever pass; the `passed` ones are, so the jobs that start past it
  never hold more than the budget less its charge, and it starts once the holders ahead of it end, however many small jobs follow.
  It also fits in free memory (the reading less the floor and the `admitted` charges) beside that charge, so a stream of small jobs
  cannot keep free memory under what it needs.

A first waiter that can never fit (today the Nodo main build, 20.4 GiB, under the four-slot rule) is not refused: it runs alone, ADR-delivery-051.
A charge is classed so only on a reading taken after the last holder ended (`FloorReading.settled`, which the caller works out); on an
older one the waiter is an ordinary head until a newer reading is taken.
It starts, whatever the floor says, once nothing is held (`runs_alone`; the caller records the claim as alone). The caller passes
`alone` true for every other waiter while such a claim is held, except that the claim is re-judged on each reading taken after it
started (`Admission.alone_fits`): once its whole charge is free above the floor it holds the pool no longer, `alone` is false and the
ordinary rule admits others beside it. While holders remain, jobs behind it pass it, each by the rules above, for at most `ALONE_PASS_SECONDS`
of its `waited`; after that nothing starts and the line drains until the holders have ended and it starts. It never stalls the line
and is never starved.

`inputs(declaration, directory, clock)` reads what the decision needs: the slot history in `directory` and the floor record that
`verify_memory` names, the one the watcher enforces. `clock` is a callable answering the epoch second (`time.time` by default),
and `now` is taken from it after both reads, the history first and then the floor record's fields: a record the watcher rewrites
while the history is read is stamped no later than that `now`, so a slow read cannot make a fresh record look future-stamped. A stamp
at most `FLOOR_AHEAD_SECONDS` (5 s) ahead of that `now`, which only a clock step can produce, is read as fresh and its `available_at`
is clamped to `now`, but `settled` is judged on the stamp less 5 s (`FloorReading.sampled`), as the sample may have been taken that much
earlier, before a holder ended; one further ahead is refused as stamped in the future. Whatever `now` is, a reading's `counted_from` is its stamp
less `FLOOR_AHEAD_SECONDS`, a time fixed by the sample: the holders admitted at or after it are `admitted`, and an alone claim fits
only on a reading whose `counted_from` is after the claim's start, so the clock step is on the cautious side and two readers of one
sample never drop a charge between them. It answers None for a host that states no `memory_budget_gib` (both counts stay as
declared), else an `Admission`. When either input is absent, unreadable, malformed or stale (its `available_at` more than
`FLOOR_STALE_SECONDS` old, or more than `FLOOR_AHEAD_SECONDS` ahead of `now`), the `Admission` is a count: `FALLBACK_COUNT` (four)
holders at once, never unlimited and never by memory, and never while a holder runs alone: a held alone claim admits nothing on
this count either. The `Admission` records the failed input's name in `unread`, for the waiting words. It writes one stderr line
naming the input that failed, once per process (`_fallback_said`, which lives as long as the process), however many decisions follow.

The decision's cost is bounded by reuse. `_history_cache`, which lives as long as the process and is never written to disk, holds per
history path the parsed records, keyed by the file's device, inode, size and `st_mtime_ns`, taken from a descriptor opened as
`verify_history.read` opens it (no symlink followed, a regular file with one link, readable), and a read parses that same descriptor, so
the key and the records are of one file whatever happens to the path meanwhile: every decision opens the file, so a file that is
replaced by a link, unlinked or made unreadable falls back whatever the cache holds. A decision whose key equals the cached one
skips `verify_history.read`; one whose key differs reads again. Only a successful read is stored, and it is stored before the floor
record is judged, so a decision that falls back on the floor record leaves the records for the next. The derived charge table and
`ci_held_peak` are one immutable value, published only once both are worked out, with the span of `now` over which they cannot change
(between two of the times a line enters or leaves the 7-day window or a hold crosses its start); a `now` outside the span, or at one
of those times itself (where a hold that starts there has no overlap yet), computes them again and is not kept. The effective budget is
the declared figure less the cached peak (never under `MIN_CHARGE_BYTES`), so a change of declaration needs no recompute.
"""

from __future__ import annotations

import bisect
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
import json
import math
import os
from pathlib import Path
import sys
import time
from typing import NamedTuple

from agent_tools import canonical
from agent_tools.delivery import host_admission, verify_history, verify_tree

GIB = 1 << 30
UNMEASURED_BYTES = 8 * GIB
MIN_CHARGE_BYTES = GIB // 2
MIN_RECORDS = 5
SHORT_RUN_SECONDS = verify_tree.TREE_FIRST_SECONDS + verify_tree.TREE_SECONDS
WINDOW_SECONDS = 7 * 24 * 3600
ALONE_PASS_SECONDS = 600.0  # how long jobs may pass a first waiter that runs alone, before the line drains for it
MAX_HOLDERS = 12
FALLBACK_COUNT = 4
FLOOR_STALE_SECONDS = 60  # the same bound as `verify_slot.MEMORY_STALE_SECONDS`, which a test pins
FLOOR_AHEAD_SECONDS = 5  # a stamp this far ahead of `now` is a small clock step, read as fresh
FALLBACK_LINE = "build-budget: the {name} is {why}; admitting {count} at a time until it can be read"
_fallback_said = False


class FloorReading(NamedTuple):
    """A fresh reading of the floor record: available memory, the floor, the epoch second the available memory was read, and
    whether it was read after the last holder ended (`settled`, judged on `sampled`; one read before shows memory those holders have since freed)."""

    available_bytes: int
    floor_bytes: int
    available_at: float
    settled: bool = True
    counted_from: float | None = None  # the time the admitted charges count from, fixed by the sample; None: `available_at`
    sampled_from: float | None = None  # the earliest time the sample can have been taken; None: `available_at`

    @property
    def since(self) -> float:
        """The time from which holders' admissions are not yet in the reading's available memory."""
        return self.available_at if self.counted_from is None else self.counted_from

    @property
    def sampled(self) -> float:
        """The time the sample is surely no earlier than, against which `settled` is judged. A stamp ahead of the reader's `now` may be
        a clock step, the sample having been taken up to `FLOOR_AHEAD_SECONDS` before its stamp, so then it is the stamp less that."""
        return self.available_at if self.sampled_from is None else self.sampled_from


def record_start(record: Mapping) -> float:
    """The run's start in epoch seconds: to the microsecond when the line carries it, else `started`."""
    micros = record.get("started_micros")
    if micros is not None:
        return micros / 1_000_000
    return canonical.parse_rfc3339_utc(record["started"]).timestamp()


def record_hold(record: Mapping) -> tuple[float, float] | None:
    """The epoch seconds the run held from and to, or None when it held nothing."""
    if record.get("held_seconds") is None:
        return None
    begun = record_start(record) + float(record["waited_seconds"])
    return begun, begun + float(record["held_seconds"])


def record_end(record: Mapping) -> float:
    """The run's end in epoch seconds: its `ended_micros`, else the end of its hold, else the end of its wait."""
    micros = record.get("ended_micros")
    if micros is not None:
        return micros / 1_000_000
    hold = record_hold(record)
    return hold[1] if hold else record_start(record) + float(record["waited_seconds"])


def _in_window(record: Mapping, now: float) -> bool:
    return now - WINDOW_SECONDS < record_end(record) <= now


def _short(record: Mapping) -> bool:
    """A run with a recorded peak that held under `SHORT_RUN_SECONDS`, so the sampler read it once at most."""
    held = record.get("held_seconds")
    return record.get("tree_peak_bytes") is not None and held is not None and held < SHORT_RUN_SECONDS


def is_peakless(record: Mapping) -> bool:
    """A run that held a slot, under `verify_tree.TREE_FIRST_SECONDS`, and ended before the sampler's first reading.

    A `tree_peak_outer` line is not one: its memory is inside the outer run's peak. A peakless line held longer is a sampler
    that failed, and it is no record."""
    held = record.get("held_seconds")
    return (record.get("tree_peak_bytes") is None and not record.get("tree_peak_outer")
            and held is not None and held < verify_tree.TREE_FIRST_SECONDS)


def peakless_peaks(records: Iterable[Mapping], now: float) -> dict[str, int]:
    """The peak in bytes imputed to a peakless run of each kind that has one, over the 7 days before `now`.

    It is the nearest-rank p90 of the kind's short runs, `MIN_CHARGE_BYTES` when it has none, and never under that."""
    records = [record for record in records if _in_window(record, now)]
    short: dict[str, list[int]] = defaultdict(list)
    for record in records:
        if _short(record):
            short[record["kind"]].append(record["tree_peak_bytes"])
    return {kind: max(MIN_CHARGE_BYTES, verify_history.nearest_rank_p90(short[kind]) if short[kind] else 0)
            for kind in {record["kind"] for record in records if is_peakless(record)}}


def charges(records: Iterable[Mapping], now: float) -> dict[str, int]:
    """The charge in bytes of each job kind the records name, over the 7 days before `now`."""
    records = [record for record in records if _in_window(record, now)]
    imputed = peakless_peaks(records, now)
    peaks: dict[str, list[int]] = defaultdict(list)
    for record in records:
        peak = record.get("tree_peak_bytes")
        if peak is None and is_peakless(record):
            peak = imputed[record["kind"]]
        if peak is not None:
            peaks[record["kind"]].append(peak)
    table = {}
    for kind, values in peaks.items():
        if len(values) < MIN_RECORDS:
            table[kind] = UNMEASURED_BYTES
            continue
        p90 = verify_history.nearest_rank_p90(values)
        table[kind] = max(MIN_CHARGE_BYTES, max(values) if max(values) > 2 * p90 else p90)
    return table


def ci_held_peak(records: Iterable[Mapping], start: float, end: float) -> int:
    """The most bytes of tree peak the `ci: true` lines held at once within `start`..`end`."""
    events: list[tuple[float, int]] = []
    for record in records:
        hold, peak = record_hold(record), record.get("tree_peak_bytes")
        if not record.get("ci") or hold is None or peak is None:
            continue
        begun, ended = max(hold[0], start), min(hold[1], end)
        if begun < ended:
            events += [(begun, peak), (ended, -peak)]
    held = most = 0
    for _, change in sorted(events):  # at one instant the ends (negative) come before the starts
        held += change
        most = max(most, held)
    return most


def _budget(declared_gib: float, held_peak: int) -> int:
    return max(MIN_CHARGE_BYTES, round(declared_gib * GIB) - held_peak)


def effective_budget(declared_gib: float, records: Iterable[Mapping], now: float) -> int:
    """The declared budget in bytes less the most memory `ci: true` lines held at once over the 7 days before `now`."""
    return _budget(declared_gib, ci_held_peak(records, now - WINDOW_SECONDS, now))


def most_free(held: Sequence[int], floor: FloorReading, freeing: Sequence[int] | None = None) -> int:
    """The most memory that can be free above the floor: the reading less the floor, plus what the holders free once they end.
    `freeing` is that per holder (`held` when None): a holder's measured use while its reading is fresh, else its charge."""
    return floor.available_bytes - floor.floor_bytes + sum(held if freeing is None else freeing)


def never_fits(charge: int, held: Sequence[int], floor: FloorReading, freeing: Sequence[int] | None = None) -> bool:
    """True when `charge` is more than `most_free`, so no ending of the holders can make room for it; never on a reading that is not
    `settled`, which may not show the memory a holder that ended since has freed."""
    return floor.settled and charge > most_free(held, floor, freeing)


def runs_alone(charge: int, held: Sequence[int], floor: FloorReading, freeing: Sequence[int] | None = None) -> bool:
    """True when a first waiter charged `charge` starts alone: nothing is held and its charge never fits the floor."""
    return not held and never_fits(charge, held, floor, freeing)


def reserver(held: Sequence[int], line: Sequence[int], budget: int, floor: FloorReading,
             freeing: Sequence[int] | None = None) -> int | None:
    """The index in `line` of the waiter that reserves when none starts: the first whose charge can ever fit, else None."""
    for index, raw in enumerate(line):
        if not never_fits(min(raw, budget), held, floor, freeing):
            return index
    return None


def next_start(held: Sequence[int], line: Sequence[int], budget: int, floor: FloorReading, admitted: Sequence[int],
               passed: Sequence[int] = (), alone: bool = False, waited: float = 0.0,
               freeing: Sequence[int] | None = None) -> int | None:
    """The index in `line` of the first waiter that may start now, or None (see the module docstring)."""
    if alone or len(held) >= MAX_HOLDERS:
        return None
    if line and never_fits(min(line[0], budget), held, floor, freeing):  # the first waiter runs alone
        if runs_alone(min(line[0], budget), held, floor, freeing):
            return 0
        if waited >= ALONE_PASS_SECONDS:
            return None  # the line drains for it
    taken = sum(min(charge, budget) for charge in held)
    free = floor.available_bytes - floor.floor_bytes - sum(admitted)
    reserved = None
    behind = sum(min(charge, budget) for charge in passed)
    for index, raw in enumerate(line):
        charge = min(raw, budget)
        if (taken + charge <= budget and charge <= free
                and (reserved is None or (reserved + behind + charge <= budget and reserved + charge <= free))):
            return index
        if reserved is None and not never_fits(charge, held, floor, freeing):
            reserved = charge
    return None


class Unread(Exception):
    """An input the decision needs cannot be used; `name` is the input and `why` how it failed."""

    def __init__(self, name: str, why: str) -> None:
        super().__init__(f"{name}: {why}")
        self.name, self.why = name, why


@dataclass(frozen=True)
class Admission:
    """How one host admits heavy starts: by memory when `budget` is set, else `FALLBACK_COUNT` at a time."""

    budget: int | None
    table: Mapping[str, int] = field(default_factory=dict)
    floor: FloorReading | None = None
    unread: str | None = None  # on the count fallback, the name of the input that failed (`fallback`)

    def charge(self, kind: str) -> int:
        """The bytes `kind` is charged, `UNMEASURED_BYTES` for a kind the history does not measure, capped at the budget."""
        raw = self.table.get(kind, UNMEASURED_BYTES)
        return raw if self.budget is None else min(raw, self.budget)

    def next_start(self, held: Sequence[int], line: Sequence[int], admitted: Sequence[int] = (),
                   passed: Sequence[int] = (), alone: bool = False, waited: float = 0.0,
                   freeing: Sequence[int] | None = None) -> int | None:
        """The index in `line` of the waiter that may start now, or None (`next_start` by memory, else the count)."""
        if alone:
            return None  # nothing is admitted while a holder runs alone, by memory or by the count
        if self.budget is None or self.floor is None:
            return 0 if line and len(held) < FALLBACK_COUNT else None
        return next_start(held, line, self.budget, self.floor, admitted, passed, alone, waited, freeing)

    def alone_fits(self, charge: int, since: float | None) -> bool:
        """True when a claim that runs alone, charged `charge` and admitted at `since`, would now fit as an ordinary job: a reading
        taken after it started shows its whole charge free above the floor, so the claim no longer holds the pool."""
        return (self.budget is not None and self.floor is not None and since is not None and self.floor.since > since
                and min(charge, self.budget) <= self.floor.available_bytes - self.floor.floor_bytes)

    def reserver(self, held: Sequence[int], line: Sequence[int], freeing: Sequence[int] | None = None) -> int | None:
        """The index in `line` of the waiter that reserves (`reserver`); the first when the count decides."""
        if self.budget is None or self.floor is None:
            return 0 if line else None
        return reserver(held, line, self.budget, self.floor, freeing)

    def runs_alone(self, held: Sequence[int], charge: int, freeing: Sequence[int] | None = None) -> bool:
        """True when a first waiter charged `charge` starts alone (`runs_alone`); never on a count."""
        return self.budget is not None and self.floor is not None and runs_alone(min(charge, self.budget), held, self.floor, freeing)


def _open_history(path: Path) -> int:
    """A descriptor on the history file, opened as `verify_history.read` opens it: no symlink followed, a regular file with one
    link, readable. A file that fails that is unread, whatever the cache holds."""
    try:
        return verify_history.regular_descriptor(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), path)
    except FileNotFoundError:
        raise Unread("slot history", "absent") from None
    except OSError as error:
        raise Unread("slot history", f"unreadable ({error})") from None


def _read_history(path: Path, descriptor: int) -> list[dict]:
    """The records of the file `descriptor` is open on, which `verify_history.read` closes."""
    try:
        records, skipped = verify_history.read(path, descriptor)
    except (OSError, ValueError) as error:
        raise Unread("slot history", f"unreadable ({error})") from None
    if not records and skipped:
        raise Unread("slot history", "malformed")
    return records


@dataclass(frozen=True)
class _Derived:
    """The charge table and CI peak over the span `valid` of `now` in which neither can change."""

    valid: tuple[float, float]
    table: dict[str, int]
    peak: int


_NOT_CACHED = (math.inf, -math.inf)  # a span no `now` is in


@dataclass
class _Cached:
    """The parsed records of one history file at one `key`, and the latest `_Derived` of them (replaced whole, never filled in)."""

    key: tuple[int, int, int, int]
    records: list[dict]
    derived: _Derived | None = None

    def derive(self, now: float) -> _Derived:
        """The table and peak at `now`: the last derivation when `now` is in its span, else a new one, published only when complete."""
        derived = self.derived
        if derived is not None and derived.valid[0] <= now < derived.valid[1]:
            return derived
        times = set()
        for line in self.records:
            end = record_end(line)
            times.update((end, end + WINDOW_SECONDS))
            hold = record_hold(line)
            if hold is not None:
                times.update((*hold, hold[0] + WINDOW_SECONDS, hold[1] + WINDOW_SECONDS))
        ordered = sorted(times)
        below = bisect.bisect_right(ordered, now)  # the table and the peak change only at these times
        lower = ordered[below - 1] if below else -math.inf
        upper = ordered[below] if below < len(ordered) else math.inf
        # at a change time itself a hold that starts there has no overlap yet, and has one an instant on: that value is `now`'s alone
        derived = _Derived(_NOT_CACHED if lower == now else (lower, upper), charges(self.records, now),
                           ci_held_peak(self.records, now - WINDOW_SECONDS, now))
        self.derived = derived
        return derived


_history_cache: dict[Path, _Cached] = {}


def _history(path: Path) -> _Cached:
    """The parsed history at `path`: the cached records when the file's key equals the cached one, else the file read again. The key
    and the records come from one descriptor, so a file that is replaced or unlinked meanwhile is read as it was keyed. The key is
    taken before the read: a line appended during it can only cost one more read later. A new read is stored at once, before the
    floor record is judged."""
    descriptor = _open_history(path)
    try:
        status = os.fstat(descriptor)
        key = (status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns)
        cached = _history_cache.get(path)
        if cached is not None and cached.key == key:
            return cached
        owned, descriptor = descriptor, None  # `verify_history.read` closes what it is given
        cached = _history_cache[path] = _Cached(key, _read_history(path, owned))
        return cached
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _read_floor_fields(record: Path) -> tuple[int, int, float]:
    """The floor record's available bytes, floor and the epoch second it was read; its stamp is judged by `_judge_floor`."""
    try:
        value = json.loads(record.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise Unread("floor record", "absent") from None
    except (OSError, ValueError, RecursionError):  # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise Unread("floor record", "unreadable") from None
    if not isinstance(value, dict):
        raise Unread("floor record", "malformed")
    floor, available, stamp = (value.get(name) for name in ("floor_bytes", "available_bytes", "available_at"))
    if type(floor) is not int or type(available) is not int or not isinstance(stamp, str):
        raise Unread("floor record", "malformed")
    try:
        read_at = datetime.fromisoformat(stamp)
    except ValueError:
        raise Unread("floor record", "malformed") from None
    if read_at.tzinfo is None or read_at.utcoffset() is None:
        raise Unread("floor record", "malformed")
    return available, floor, read_at.timestamp()


def _judge_floor(fields: tuple[int, int, float], now: float) -> FloorReading:
    """The reading of the floor record's `fields` judged against `now`, taken after the record was read."""
    available, floor, sampled = fields
    stamp = sampled
    if sampled > now + FLOOR_AHEAD_SECONDS:
        raise Unread("floor record", "stamped in the future")
    sampled = min(sampled, now)  # a stamp up to FLOOR_AHEAD_SECONDS ahead is clamped: every comparison stays on times no later than now
    if now - sampled > FLOOR_STALE_SECONDS:
        raise Unread("floor record", "stale")
    earliest = stamp - FLOOR_AHEAD_SECONDS
    return FloorReading(available, floor, sampled, True, earliest, earliest if stamp > now else None)


def fallback(name: str, why: str) -> Admission:
    """The count admission of `FALLBACK_COUNT` holders, after one stderr line per process naming the input that failed."""
    global _fallback_said
    if not _fallback_said:
        _fallback_said = True
        print(FALLBACK_LINE.format(name=name, why=why, count="four"), file=sys.stderr)
    return Admission(None, unread=name)


def inputs(declaration: dict, directory: Path, clock: Callable[[], float] = time.time) -> Admission | None:
    """The admission for this host, from the history in `directory`, at the `clock` second taken after both reads
    (see the module docstring)."""
    declared = host_admission.memory_budget_gib(declaration)
    if declared is None:
        return None
    path = verify_history.history_path(directory)
    try:
        cached = _history(path)
        member = host_admission.verify_memory(declaration, None)
        if member is None:
            raise Unread("floor record", "not declared")
        fields = _read_floor_fields(member[0])
        now = clock()
        floor = _judge_floor(fields, now)
    except Unread as unread:
        return fallback(unread.name, unread.why)
    derived = cached.derive(now)
    return Admission(_budget(declared, derived.peak), derived.table, floor)
