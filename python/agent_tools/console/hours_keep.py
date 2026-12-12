"""The hours summary's kept past days (#2750, ADR-console-137).

`view.host_time` places each row's week over six days ago to now and today over midnight to now. A row's past part, six days ago to
UTC midnight, changes only when the record behind it does, so a pass that finds the same inputs reuses it. The keep has two levels.
A run's past `TaskTime` is kept per (row, run), by the value of that run's own inputs (its events, roots, liveness, closing, the
owning sprint's holds and the owner records it reads), so a live run's new event today places only that run again. A row's past lane
is kept by what its runs' past parts gave, in claim order (their segments and spans), and by its activity and colleague intervals
clipped at midnight: it holds the lane's stretches (`open` cleared at the join) and the tasks' spans clipped at midnight, so the lane
is kept when a run's past segments come out unchanged. A run that is over before midnight, its past span ending there or ending before the week began, places nothing for today (the
empty `TaskTime` the whole way gives), and the keep counts each pass's `place_task` calls and row lanes (`placed`). It stores no minutes: `join` puts the past and today stretches together at midnight the way
`sprint_time._stretches` joins adjacent equal buckets, so the minutes come out of the same lists the whole way builds.

It learns by comparing values, never by dates: an entry is reused only when this pass's inputs compare equal and the window
(week start, midnight) is the same, so a late event, a run another sprint claimed, a stated hold, an answered check or a dead engine
each changes a compared input. A new window drops every entry; a pass keeps only the entries it used; and they are swapped in when
the pass ends without raising, so a failed pass leaves the keep as it was. One lock serialises a pass. It is in memory only:
nothing reads or writes a file, and it starts empty.

    keep = HoursKeep()
    with keeping(keep):
        host_time(...)        # works each row's past part out once, then reuses it while its inputs compare equal

With no keep active `host_time` works the whole week out. The keep is a `ContextVar`, as `clock_due.collecting` is, so it is no
argument of `derive_view` and no part of the plan's key.
"""
from __future__ import annotations

import contextlib
import contextvars
import copy
import dataclasses
import threading
from collections.abc import Hashable, Iterator, Sequence
from datetime import datetime
from typing import Any, Callable, NamedTuple

from agent_tools.console import sprint_time

Window = tuple[datetime, datetime]
Span = tuple[datetime, datetime]


class Past(NamedTuple):
    """What a row's past part gave: its lane's stretches over (week start, midnight) and its tasks' spans clipped there."""

    stretches: tuple[sprint_time.Stretch, ...]
    spans: tuple[Span, ...]


class PastRun(NamedTuple):
    """A run's past `TaskTime`, and whether the run is over before midnight, so it places nothing for today."""

    task: sprint_time.TaskTime
    over: bool


@dataclasses.dataclass
class Placed:
    """What a pass worked out: runs placed with `place_task` over the past window and over today's, and rows' past lanes."""

    past: int = 0
    today: int = 0
    lanes: int = 0


class _Entry(NamedTuple):
    inputs: Any
    past: Any  # a `Past` for a row, a `sprint_time.TaskTime` for a run


class HoursKeep:
    """The past parts of the rows, by row, and of their runs, by (row, run), each with the inputs it was worked out from.
    In memory, one lock."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._window: Window | None = None
        self._entries: dict[Hashable, _Entry] = {}
        self._runs: dict[Hashable, _Entry] = {}
        self.placed = Placed()  # the last pass's count, reset at each pass

    @contextlib.contextmanager
    def session(self, window: Window) -> Iterator[Session]:
        """One pass over `window`: the keep is held for the whole pass and takes the pass's entries only when it ends without raising."""
        with self._lock:
            same = window == self._window
            session = Session(self._entries if same else {}, self._runs if same else {})
            self.placed = session.placed
            yield session
            self._window, self._entries, self._runs = window, session.used, session.used_runs


class Session:
    """One pass's view of the keep: `run` and `row` each reuse an entry whose inputs compare equal, else work it out."""

    def __init__(self, entries: dict[Hashable, _Entry], runs: dict[Hashable, _Entry]) -> None:
        self._entries, self._runs = entries, runs
        self.used: dict[Hashable, _Entry] = {}
        self.used_runs: dict[Hashable, _Entry] = {}
        self.placed = Placed()

    def run(self, key: Hashable, inputs: Any, work: Callable[[], PastRun]) -> PastRun:
        """The past part of the run at `key` (its row and run) for `inputs`: the kept one when its inputs are equal, else `work()`'s.
        A kept entry holds a copy of the inputs by value, so the caller editing an event in place changes the next pass's compare."""
        entry = self._runs.get(key)
        if entry is None or entry.inputs != inputs:
            self.placed.past += 1
            entry = _Entry(copy.deepcopy(inputs), work())
        self.used_runs[key] = entry
        return entry.past

    def today(self, work: Callable[[], sprint_time.TaskTime]) -> sprint_time.TaskTime:
        """A run's `TaskTime` over today's part, which `work()` places and the pass counts."""
        self.placed.today += 1
        return work()

    def row(self, row: Hashable, inputs: Any, work: Callable[[], Past]) -> Past:
        """The past part of `row` for `inputs`: the kept one when its inputs are equal, else `work()`'s."""
        entry = self._entries.get(row)
        if entry is None or entry.inputs != inputs:
            self.placed.lanes += 1
            entry = _Entry(inputs, work())
        self.used[row] = entry
        return entry.past


_active: contextvars.ContextVar[HoursKeep | None] = contextvars.ContextVar("hours_keep", default=None)


@contextlib.contextmanager
def keeping(keep: HoursKeep) -> Iterator[HoursKeep]:
    """Make `host_time` keep the past of its rows in `keep` inside the block."""
    token = _active.set(keep)
    try:
        yield keep
    finally:
        _active.reset(token)


def active() -> HoursKeep | None:
    """The keep `host_time` uses now, None with none."""
    return _active.get()


def _later(first: datetime | None, second: datetime | None) -> datetime | None:
    return second if first is None else first if second is None else max(first, second)


def join(past: Sequence[sprint_time.Stretch], today: Sequence[sprint_time.Stretch], midnight: datetime,
         end: datetime) -> list[sprint_time.Stretch]:
    """The week's lane from the past lane (over week start to `midnight`) and today's (over `midnight` to `end`): the past's
    last stretch loses its `open` and joins today's first when they meet with one bucket, taking the later deadline.
    With `end` at `midnight` today's lane is empty and the past one's open stretch stays open."""
    if end <= midnight:
        return list(past)
    found = [stretch._replace(open=False) for stretch in past]
    for stretch in today:
        if found and found[-1].end == stretch.start and found[-1].bucket == stretch.bucket:
            found[-1] = found[-1]._replace(end=stretch.end, until=_later(found[-1].until, stretch.until), open=stretch.open)
        else:
            found.append(stretch)
    return found
