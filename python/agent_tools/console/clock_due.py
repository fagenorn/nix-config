"""The instant a derive's clock comparisons next flip (#2590, ADR-console-129).

A view is a pure function of its inputs and the clock `now_ms`. Between two thresholds (a quiet sprint's fifteen minutes, a day after
a sprint ended, a reset passing) it does not depend on the clock, so a pass need not run until the earliest of them. The derive
reports that instant here: every comparison of the clock with a threshold calls `note(at_ms)` with the instant the comparison next
flips, and a caller reads the earliest one.

    with clock_due.collecting() as due:
        view = derive_view(..., now_ms=now_ms)
    due.at_ms        # the earliest noted instant in milliseconds, None when the view named none

`note` outside a `collecting` block does nothing. The minimum is kept in a `ContextVar`, so each thread (and each task) reads only
its own derive; a block nested in another passes its minimum up when it ends. The helpers each note the instant of one kind of
comparison, only when it is ahead of `now_ms` (a comparison that has flipped never flips back, the clock only advances):

- `flips_at(now_ms, at_ms)`: a comparison that flips at `at_ms` (`now_ms < until` flips at `until`).
- `passes(now_ms, at_ms)`: a comparison `now > at` that flips at the first whole millisecond after `at_ms`.
- `reaches(now_ms, since_ms, span_ms)`: `now_ms - since_ms >= span_ms`, which flips at `since_ms + span_ms`.
- `counts(now_ms, since_ms, unit_ms)`: a text of `(now_ms - since_ms) // unit_ms` whole units, which changes at each unit.
- `ago(now_ms, since_ms)`: `sprints.ago_text` of the elapsed time, which changes each minute, hour and day in its range.
- `minute(now_ms)` and `midnight(now_ms)`: a text of the wall clock's minute or UTC day, which changes at the next boundary of it.
"""

from __future__ import annotations

import contextlib
import contextvars
import math
from collections.abc import Iterator

MINUTE_MS = 60_000
HOUR_MS = 3_600_000
DAY_MS = 86_400_000


class Due:
    """The earliest instant noted inside one `collecting` block."""

    def __init__(self) -> None:
        self.at_ms: int | None = None

    def note(self, at_ms: int | float) -> None:
        if self.at_ms is None or math.ceil(at_ms) < self.at_ms:
            self.at_ms = math.ceil(at_ms)  # a comparison with a fractional instant flips at the next whole millisecond


_active: contextvars.ContextVar[Due | None] = contextvars.ContextVar("clock_due", default=None)


@contextlib.contextmanager
def collecting() -> Iterator[Due]:
    """Collect the instants noted inside the block; a block inside another passes its earliest on to it when it ends."""
    due = Due()
    outer = _active.get()
    token = _active.set(due)
    try:
        yield due
    finally:
        _active.reset(token)
        if outer is not None and due.at_ms is not None:
            outer.note(due.at_ms)


def note(at_ms: int | float) -> None:
    """Name `at_ms`, the instant a comparison of the derive next flips, to the block collecting now (none: nothing)."""
    due = _active.get()
    if due is not None:
        due.note(at_ms)


def flips_at(now_ms: int, at_ms: int | float) -> None:
    """A comparison that flips at `at_ms`, noted while `at_ms` is ahead of `now_ms`."""
    if at_ms > now_ms:
        note(at_ms)


def passes(now_ms: int | float, at_ms: int | float) -> None:
    """A comparison `now > at` (a deadline held up to its last instant): flips at the first whole millisecond after `at_ms`."""
    flips_at(now_ms, math.floor(at_ms) + 1)


def reaches(now_ms: int, since_ms: int, span_ms: int) -> bool:
    """`now_ms - since_ms >= span_ms`, noting the instant it turns true when it is not yet."""
    flips_at(now_ms, since_ms + span_ms)
    return now_ms - since_ms >= span_ms


def counts(now_ms: int, since_ms: int, unit_ms: int) -> None:
    """A text of the whole `unit_ms` since `since_ms` (zero before it): the next unit's instant."""
    elapsed = max(0, now_ms - since_ms)
    note(since_ms + (elapsed // unit_ms + 1) * unit_ms)


def ago(now_ms: int, since_ms: int) -> None:
    """`sprints.ago_text` of the time since `since_ms`: the next minute while under an hour, the next hour under a day, else the next day."""
    elapsed = max(0, now_ms - since_ms)
    unit = MINUTE_MS if elapsed < HOUR_MS else HOUR_MS if elapsed < DAY_MS else DAY_MS
    note(since_ms + (elapsed // unit + 1) * unit)


def minute(now_ms: int) -> None:
    """A text of the wall clock's whole minutes: the next minute."""
    note((now_ms // MINUTE_MS + 1) * MINUTE_MS)


def midnight(now_ms: int) -> None:
    """A text of the UTC day: the next UTC midnight."""
    note((now_ms // DAY_MS + 1) * DAY_MS)
