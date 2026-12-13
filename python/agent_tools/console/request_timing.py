"""What one manager request waited for, held and spent on its caller check (#2473).

A request handler thread serves one request at a time, so one record per thread is the request's.
`begin(clock)` resets it at the start of a request and keeps the clock on it, `timed` takes a lock and adds
the wait for it and the time held to it, `add_peer` adds the caller-check time, and `end` returns the
record and clears it. The clock is the service's `request_clock` (default `time.monotonic`), so a test
steps it and no request is slow in real seconds; `timed` and `end` read the record's clock, never the
real one. Outside a request (no `begin`) `timed` is a plain acquisition that records nothing and reads no
clock. Nothing is persisted: the record lives in memory for the length of one request.
"""
import contextlib
import dataclasses
import threading
import statistics
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import datetime, timezone

SLOW_REQUEST_SECONDS = 2.0
SLOW_REBUILD_SECONDS = 1.0

_local = threading.local()


@dataclasses.dataclass
class Record:
    clock: Callable[[], float]
    started: float
    wait: float = 0.0
    held: float = 0.0
    peer: float = 0.0
    mark: int | None = None  # the write mark the request's last write to the desk made while a reader was connected (#2667)


def begin(clock: Callable[[], float]) -> None:
    """Start the current thread's record for a new request, dropping any earlier one; it reads `clock`."""
    _local.record = Record(clock, clock())


def end() -> tuple[Record, float] | None:
    """The record and the seconds since `begin`, or None when no request began; clears the record."""
    record = getattr(_local, "record", None)
    _local.record = None
    if record is None:
        return None
    return record, record.clock() - record.started


def mark(value: int) -> None:
    """Keep `value`, a write's mark, on the current request's record; outside a request nothing is kept (#2667)."""
    record = getattr(_local, "record", None)
    if record is not None:
        record.mark = value


def add_peer(seconds: float) -> None:
    record = getattr(_local, "record", None)
    if record is not None:
        record.peer += seconds


@contextlib.contextmanager
def timed(lock) -> Iterator[None]:
    """Hold `lock` for the block, adding the wait and the hold to the current request's record."""
    record = getattr(_local, "record", None)
    if record is None:
        with lock:
            yield
        return
    asked = record.clock()
    lock.acquire()
    got = record.clock()
    try:
        yield
    finally:
        let_go = record.clock()
        lock.release()
        record.wait += got - asked
        record.held += let_go - got


def slow_request_line(path: str, record: Record) -> str:
    """The stderr line for a request over `SLOW_REQUEST_SECONDS`."""
    return (f"console: slow_request {path} wait={record.wait:.2f} held={record.held:.2f} "
            f"peer={record.peer:.2f}")


def slow_rebuild_line(cause: str, seconds: float) -> str:
    """The stderr line for a page rebuild over `SLOW_REBUILD_SECONDS`."""
    return f"console: slow_rebuild {cause} {seconds:.2f}"


def pass_counts_line(hour: int, skipped: int, run: int, reasons: Mapping[str, int], quiet: Mapping[str, int], writes: Sequence[float], peer: Mapping[str, int], held: int,
                      process: float, inside: float, plan: float, draw: float, write: float, reads: int, at_bound: int, read_cpu: float) -> str:
    """The stderr line for one UTC hour of rebuild passes (#2647): `hour` is whole hours since the epoch.

    The run passes follow `by`, each name with its count, most frequent first and ties by name (#2667); `-` when none ran.
    The quiet compare's skips (#2701) follow `quiet` as `capacity=<a> last_listed=<b> both=<c>`, 0 for each when none: each member's
    count is the passes it would have asked for alone, `both` holds the shared ones, and the three add up to the passes saved.
    The write-to-view seconds of the hour's writes to the desk follow `writes`: their count, median and worst with two
    decimals, `-` for each when there were none (#2667). The owner door's hour (#2691) follows `peer`: the final refusals by kind (`unreadable`, `not_found`,
    `other_user`) and `rescued`, the requests the second try admitted, each as `<name>=<n>`, 0 when none. The bytes of the held copy of
    the inputs follow `held` (#2667). The processor seconds follow the bytes as ` cpu process=<s> inside=<s> plan=<s> draw=<s> write=<s>
    rest=<s>`, two decimals each (#2712): `process` of the whole process, `inside` of the threads while they ran passes, the
    `plan`, `draw` and `write` parts of it, and `rest`, `inside` less those three. The state reads follow as ` reads=<n> at_bound=<n>
    read_cpu=<s>` (#2712): the `/api/state` answers, those that reached the wait's bound, and their processor seconds."""
    stamp = datetime.fromtimestamp(hour * 3600, timezone.utc).strftime("%Y-%m-%dT%H")
    by = ",".join(f"{name}={count}" for name, count in sorted(reasons.items(), key=lambda item: (-item[1], item[0]))) or "-"
    quieted = " ".join(f"{name}={quiet.get(name, 0)}" for name in ("capacity", "last_listed", "both"))
    median, worst = (f"{statistics.median(writes):.2f}", f"{max(writes):.2f}") if writes else ("-", "-")
    door = " ".join(f"{name}={peer.get(name, 0)}" for name in ("unreadable", "not_found", "other_user", "rescued"))
    return (f"console: passes {stamp} skipped {skipped} run {run} by {by} quiet {quieted} writes {len(writes)} median {median} worst {worst} peer {door} held {held}"
            f" cpu process={process:.2f} inside={inside:.2f} plan={plan:.2f} draw={draw:.2f} write={write:.2f} rest={inside - plan - draw - write:.2f}"
            f" reads={reads} at_bound={at_bound} read_cpu={read_cpu:.2f}")


def pass_parts_line(hour: int, draw_parts: Mapping[str, float], draw: float, plan_parts: Mapping[str, float], plan: float,
                    outside_parts: Mapping[str, float], outside: float, meter: float, timings: int) -> str:
    """The second stderr line for one UTC hour (#2723), beside `pass_counts_line`'s: `console: passes_cpu <hour> draw <parts> plan <parts>
    outside <parts> meter <s> timings <n>`, `hour` as there.

    Each group is the seconds of its named parts, `<name>=<s>` largest first and ties by name, then `rest=<s>`: the group's figure
    (`draw`, `plan` and `outside`, the processor seconds the first line carries or derives) less its parts. A group with no parts and a figure that rounds to zero is `-`; one with no parts and seconds left is its `rest` alone.
    Two decimals each; the rest is taken from the unrounded parts. `meter` is the processor seconds the measuring itself cost
    (`cpu_parts.Meter.take`) and `timings` the parts and laps it timed, so the cost per pass is `meter` over the passes."""
    stamp = datetime.fromtimestamp(hour * 3600, timezone.utc).strftime("%Y-%m-%dT%H")

    def group(parts: Mapping[str, float], figure: float) -> str:
        rest = figure - sum(parts.values())
        if not parts and abs(rest) < 0.005:
            return "-"
        named = [f"{name}={seconds:.2f}" for name, seconds in sorted(parts.items(), key=lambda item: (-item[1], item[0]))]
        return ",".join([*named, f"rest={rest:.2f}"])

    return (f"console: passes_cpu {stamp} draw {group(draw_parts, draw)} plan {group(plan_parts, plan)}"
            f" outside {group(outside_parts, outside)} meter {meter:.2f} timings {timings}")


@dataclasses.dataclass
class PlanTally:
    """The processor seconds of the rebuild plans, by half and by key, and how the passes ended (#2778); pure, nothing read from a clock.

    `add_plan` charges one timed plan: `gather` and `pack` are its two halves, `key` is `first` (a plan at the last redraw's clock,
    which a pass from the instant the last drawing named makes, and `verify_signature`, so it reads 0 in a clean hour) or `second` (a pass's plan at the real clock, its only one before that instant, #2794), whose seconds and count it adds to; `meter` is what the measuring
    cost and `timings` the clock reads it took. `end` counts one pass by its ending: `drew`, `first_key` (a pass from that instant only) or `signature`; a pass that ends at the real-clock plan's key ends under none. `merge`
    adds another tally into this one, so a pass's tally commits to the hour's."""
    gather: float = 0.0
    pack: float = 0.0
    first: float = 0.0
    first_count: int = 0
    second: float = 0.0
    second_count: int = 0
    drew: int = 0
    first_key: int = 0
    signature: int = 0
    meter: float = 0.0
    timings: int = 0

    def add_plan(self, key: str, gather: float, pack: float, meter: float = 0.0, timings: int = 0) -> None:
        if key not in ("first", "second"):
            raise ValueError(f"unknown plan key: {key!r}")
        self.gather += gather
        self.pack += pack
        if key == "first":
            self.first += gather + pack
            self.first_count += 1
        else:
            self.second += gather + pack
            self.second_count += 1
        self.meter += meter
        self.timings += timings

    def end(self, ending: str) -> None:
        if ending not in ("drew", "first_key", "signature"):
            raise ValueError(f"unknown pass ending: {ending!r}")
        setattr(self, ending, getattr(self, ending) + 1)

    def merge(self, other: "PlanTally") -> None:
        for field in dataclasses.fields(self):
            setattr(self, field.name, getattr(self, field.name) + getattr(other, field.name))


def plan_cpu_line(hour: int, tally: PlanTally) -> str:
    """The third stderr line for one UTC hour (#2778), after `pass_parts_line`'s: `console: plan_cpu <hour> gather=<s> pack=<s>
    first=<s>/<n> second=<s>/<n> drew=<n> first_key=<n> signature=<n> meter <s> timings <n>`, `hour` as there, seconds with two decimals.

    `gather` and `pack` are the processor seconds of the plans' two halves; `first` and `second` the seconds and count of the plans
    at each key. `drew`, `first_key` and `signature` count the passes by how they ended; `first=` and `first_key=` read 0 in a clean hour, and a pass that ends at its one plan's key is in `second=` and under no ending (#2794). It starts `console: plan_cpu`, not
    `console: passes`, so a filter on the latter still sees two lines an hour."""
    stamp = datetime.fromtimestamp(hour * 3600, timezone.utc).strftime("%Y-%m-%dT%H")
    return (f"console: plan_cpu {stamp} gather={tally.gather:.2f} pack={tally.pack:.2f} first={tally.first:.2f}/{tally.first_count}"
            f" second={tally.second:.2f}/{tally.second_count} drew={tally.drew} first_key={tally.first_key} signature={tally.signature}"
            f" meter {tally.meter:.2f} timings {tally.timings}")
