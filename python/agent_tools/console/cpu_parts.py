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

`meter.take()` returns the totals (`{group: {name: seconds}}`), the meter's own cost (the seconds of one extra
clock read after each frame's bookkeeping) and the count of timings (each recorded part and each lap), and clears
all three in one step under the meter's lock, so a frame ending on another thread lands wholly in one take. No
separate totals or reset exists.

State. The totals, the cost and the count live in memory on the `Meter`, persist across passes and polling rounds,
start empty with the meter and are lost on restart; only `take()` clears them. The thread-local stack and active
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


class _Frame:
    __slots__ = ("start", "children")

    def __init__(self, start: float):
        self.start = start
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

    @contextlib.contextmanager
    def part(self, group: str, name: str) -> Iterator[None]:
        stack = _stack()
        frame = _Frame(self._clock())
        stack.append(frame)
        try:
            yield
        finally:
            end = self._clock()
            stack.pop()
            elapsed = end - frame.start
            if stack:
                stack[-1].children += elapsed
            self._record(group, name, elapsed - frame.children, end, name != INSIDE)

    def lap(self, group: str, name: str, seconds: float, now: float) -> None:
        """Charge `seconds` (read at `now`) to `name`, and leave them out of the open frame's own seconds."""
        stack = _stack()
        if stack:
            stack[-1].children += seconds
        self._record(group, name, seconds, now, True)

    def _record(self, group: str, name: str, seconds: float, now: float, keep: bool) -> None:
        with self._lock:
            if keep:
                parts = self._totals.setdefault(group, {})
                parts[name] = parts.get(name, 0.0) + seconds
                self._count += 1
            self._cost += self._clock() - now

    def take(self) -> Taken:
        with self._lock:
            taken = Taken({group: dict(parts) for group, parts in self._totals.items()}, self._cost, self._count)
            self._totals, self._cost, self._count = {}, 0.0, 0
        return taken

    def now(self) -> float:
        return self._clock()


@contextlib.contextmanager
def active(meter: Meter) -> Iterator[None]:
    """Make `meter` the current thread's active meter for the length of the context."""
    previous = getattr(_local, "meter", None)
    _local.meter = meter
    try:
        yield
    finally:
        _local.meter = previous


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
