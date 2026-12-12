"""Which named part spent the console's processor seconds, measured cheaply (issue 2723).

A pure module of the standard library. A `Meter(clock)` reads `clock`, the service's thread processor clock, and
keeps, per group, the seconds each named part spent. Two ways to time code:

- `meter.part(group, name)`, a context on a thread-local stack. An outer part's own seconds leave out its inner
  parts' (the seconds of every frame inside it, whatever its group). A part named `INSIDE` takes part in that
  nesting but its seconds are kept out of the totals, so a pass run inside another part is subtracted from it and
  counted nowhere here.
- `laps(group)`, a marker that charges the seconds since the previous mark (or since `laps` was called) to the
  name it is called with: `lap = laps("draw")` then `lap("held")` after a section. It is a no-op marker when no
  meter is active on the thread, so code carrying laps behaves the same without a meter. `active(meter)` is the
  context that makes `meter` the thread's active one.

`meter.checkpoint()` charges the open part's seconds so far on the calling thread, so a part still open (a long scan) is in the first tally.

`meter.take()` returns the totals (`{group: {name: seconds}}`), the meter's own cost (the seconds a frame spends
opening, from one clock read before its bookkeeping to the read that starts it, and closing, from the read that ends
it to one more after its bookkeeping) and the count of timings (each recorded part and each lap), and clears all
three in one step under the meter's lock, so a frame ending on another thread lands wholly in one take. No separate
totals or reset exists.

`meter.first()` returns the first tally, a `Taken`, and closes it. The tally holds what the meter recorded from its
making, each part, lap and committed batch added with its cost and count in the same step under the meter's lock as
the hourly totals, and `take()` never clears it, so it survives an hourly take. `first()` is the one read: after
it the tally is closed, records reach the hourly totals only, a later `first()` returns an empty `Taken` and the
tally is never reopened.

`active(meter)` also holds back what the thread records: its parts and laps go to a `Batch` the context yields, not
to the meter, until `meter.commit(batch)` adds the whole batch in one step under the meter's lock. A caller that
keeps a total beside the parts (the service's draw seconds) commits the batch where it adds that total, so a
`take()` never separates the parts from their total.

State. The totals, the cost and the count live in memory on the `Meter`, persist across passes and polling rounds,
start empty with the meter and are lost on restart; only `take()` clears them. The first tally lives in memory too,
from the meter's making until `first()` closes it, and is lost on restart; nothing is persisted. A `Batch` is in memory too and lasts
as long as its `active` context and whatever holds it. The thread-local stack and active
meter last only as long as the frames and `active` contexts that set them.
"""
import contextlib
import threading
from collections.abc import Callable, Iterator
from typing import NamedTuple

INSIDE = "inside"  # a part of this name nests but is not recorded

_local = threading.local()  # `stack`: this thread's open frames; `meter`: its active meter


class Taken(NamedTuple):
    totals: dict[str, dict[str, float]]
    cost: float
    count: int


class Batch:
    """What one thread recorded under `active` and has not committed: the same three figures `take()` returns."""

    __slots__ = ("totals", "cost", "count")

    def __init__(self):
        self.totals: dict[str, dict[str, float]] = {}
        self.cost = 0.0
        self.count = 0

    def add(self, group: str, name: str, seconds: float, cost: float, keep: bool) -> None:
        if keep:
            parts = self.totals.setdefault(group, {})
            parts[name] = parts.get(name, 0.0) + seconds
            self.count += 1
        self.cost += cost


class _Frame:
    __slots__ = ("group", "name", "keep", "start", "children")

    def __init__(self, group: str, name: str):
        self.group, self.name, self.keep = group, name, name != INSIDE
        self.start = 0.0
        self.children = 0.0  # the seconds of the frames and laps closed inside this one


def _stack() -> list[_Frame]:
    stack = getattr(_local, "stack", None)
    if stack is None:
        stack = _local.stack = []
    return stack


class Meter:
    def __init__(self, clock: Callable[[], float]):
        self._clock = clock
        self._lock = threading.Lock()
        self._totals: dict[str, dict[str, float]] = {}
        self._cost = 0.0
        self._count = 0
        self._first: Batch | None = Batch()  # the first tally: None once `first()` has closed it

    @contextlib.contextmanager
    def part(self, group: str, name: str) -> Iterator[None]:
        stack = _stack()
        opened = self._clock()
        frame = _Frame(group, name)
        stack.append(frame)
        frame.start = self._clock()
        setup = frame.start - opened
        try:
            yield
        finally:
            end = self._clock()
            stack.pop()
            elapsed = end - frame.start
            if stack:
                stack[-1].children += elapsed
            self._record(group, name, elapsed - frame.children, end, name != INSIDE, setup)

    def checkpoint(self) -> None:
        """Charge the seconds the thread's innermost open part has spent so far, and go on timing it from now.

        A part is charged when its context exits; a long one still open when the first tally is read would be missing from it.
        Called from inside such a part (a scan checking its stop), it charges the part's own seconds up to now and leaves
        the open frame's parent the whole of them, so the part's total over its whole life is what it would have been
        without a checkpoint. A thread with no open part does nothing."""
        stack = _stack()
        if not stack:
            return
        frame, now = stack[-1], self._clock()
        elapsed = now - frame.start
        if len(stack) > 1:
            stack[-2].children += elapsed
        own = elapsed - frame.children
        frame.start, frame.children = now, 0.0
        self._record(frame.group, frame.name, own, now, frame.keep)

    def lap(self, group: str, name: str, seconds: float, now: float) -> None:
        """Charge `seconds` (read at `now`) to `name`, and leave them out of the open frame's own seconds."""
        stack = _stack()
        if stack:
            stack[-1].children += seconds
        self._record(group, name, seconds, now, True)

    def _record(self, group: str, name: str, seconds: float, now: float, keep: bool, setup: float = 0.0) -> None:
        batch = getattr(_local, "batch", None)
        if batch is not None:
            batch.add(group, name, seconds, setup + self._clock() - now, keep)
            return
        with self._lock:
            if keep:
                parts = self._totals.setdefault(group, {})
                parts[name] = parts.get(name, 0.0) + seconds
                self._count += 1
            cost = setup + self._clock() - now
            self._cost += cost
            if self._first is not None:
                self._first.add(group, name, seconds, cost, keep)

    def commit(self, batch: Batch) -> None:
        """Add everything `batch` holds, in one step under the meter's lock, and empty it."""
        with self._lock:
            for group, parts in batch.totals.items():
                into = self._totals.setdefault(group, {})
                for name, seconds in parts.items():
                    into[name] = into.get(name, 0.0) + seconds
            self._cost += batch.cost
            self._count += batch.count
            if self._first is not None:
                for group, parts in batch.totals.items():
                    into = self._first.totals.setdefault(group, {})
                    for name, seconds in parts.items():
                        into[name] = into.get(name, 0.0) + seconds
                self._first.cost += batch.cost
                self._first.count += batch.count
        batch.totals, batch.cost, batch.count = {}, 0.0, 0

    def take(self) -> Taken:
        with self._lock:
            taken = Taken({group: dict(parts) for group, parts in self._totals.items()}, self._cost, self._count)
            self._totals, self._cost, self._count = {}, 0.0, 0
        return taken

    def first(self) -> Taken:
        """Return everything recorded since the meter was made and close the tally; an empty `Taken` after the first call."""
        with self._lock:
            tally, self._first = self._first, None
        if tally is None:
            return Taken({}, 0.0, 0)
        return Taken(tally.totals, tally.cost, tally.count)

    def now(self) -> float:
        return self._clock()


@contextlib.contextmanager
def active(meter: Meter) -> Iterator[Batch]:
    """Make `meter` the current thread's active meter for the length of the context, and yield the `Batch` its parts and laps go to.

    The batch is the caller's to `meter.commit`, also after an exception; one never committed is dropped."""
    previous, held = getattr(_local, "meter", None), getattr(_local, "batch", None)
    batch = Batch()
    _local.meter, _local.batch = meter, batch
    try:
        yield batch
    finally:
        _local.meter, _local.batch = previous, held


class _Lap:
    __slots__ = ("meter", "group", "mark")

    def __init__(self, meter: Meter, group: str):
        self.meter = meter
        self.group = group
        self.mark = meter.now()

    def __call__(self, name: str) -> None:
        now = self.meter.now()
        seconds, self.mark = now - self.mark, now
        self.meter.lap(self.group, name, seconds, now)


def _no_lap(name: str) -> None:
    return None


def laps(group: str) -> Callable[[str], None]:
    """A marker charging the seconds since its previous call to `group`'s named part; a no-op with no active meter."""
    meter = getattr(_local, "meter", None)
    return _no_lap if meter is None else _Lap(meter, group)
