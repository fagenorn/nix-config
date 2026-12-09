"""What one manager request waited for, held and spent on its caller check (#2473).

A request handler thread serves one request at a time, so one record per thread is the request's.
`begin` resets it at the start of a request, `timed` takes a lock and adds the wait for it and the
time held to it, `add_peer` adds the caller-check time, and `end` returns the record and clears it.
Outside a request (no `begin`) `timed` is a plain acquisition and records nothing. Nothing is
persisted: the record lives in memory for the length of one request.
"""
import contextlib
import dataclasses
import threading
import time
from collections.abc import Iterator

SLOW_REQUEST_SECONDS = 2.0
SLOW_REBUILD_SECONDS = 1.0

_local = threading.local()


@dataclasses.dataclass
class Record:
    started: float
    wait: float = 0.0
    held: float = 0.0
    peer: float = 0.0


def begin() -> None:
    """Start the current thread's record for a new request, dropping any earlier one."""
    _local.record = Record(time.monotonic())


def end() -> tuple[Record, float] | None:
    """The record and the seconds since `begin`, or None when no request began; clears the record."""
    record = getattr(_local, "record", None)
    _local.record = None
    if record is None:
        return None
    return record, time.monotonic() - record.started


def add_peer(seconds: float) -> None:
    record = getattr(_local, "record", None)
    if record is not None:
        record.peer += seconds


@contextlib.contextmanager
def timed(lock) -> Iterator[None]:
    """Hold `lock` for the block, adding the wait and the hold to the current request's record."""
    asked = time.monotonic()
    lock.acquire()
    got = time.monotonic()
    try:
        yield
    finally:
        let_go = time.monotonic()
        lock.release()
        record = getattr(_local, "record", None)
        if record is not None:
            record.wait += got - asked
            record.held += let_go - got


def slow_request_line(path: str, record: Record) -> str:
    """The stderr line for a request over `SLOW_REQUEST_SECONDS`."""
    return (f"console: slow_request {path} wait={record.wait:.2f} held={record.held:.2f} "
            f"peer={record.peer:.2f}")


def slow_rebuild_line(cause: str, seconds: float) -> str:
    """The stderr line for a page rebuild over `SLOW_REBUILD_SECONDS`."""
    return f"console: slow_rebuild {cause} {seconds:.2f}"
