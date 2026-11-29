"""The engine's file locks: a run's `<run>/lock`, held by the one process that walks it, and the issue's creation lock.

`take_run_lock` takes an exclusive non-blocking `flock` on `<run>/lock` and writes the holder's `{"pid", "started"}` in it;
`lock_holder` reads that document back while the lock is held, never creating the file. `lock_creation` takes the issue's
creation lock under the runs root. `release` closes every descriptor of a list of held locks. The shell
(`engine_shell`) owns when each is taken; this module owns how.
"""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path

from agent_tools.delivery import engine_ledger
from agent_tools.delivery.engine_ledger import creation_lock_path

LOCK_NAME = "lock"


def lock_holder(run_dir: Path) -> dict | None:
    """The `{"pid", "started"}` of the process holding `run_dir/lock`, or None (never creates it)."""
    try:
        descriptor = os.open(Path(run_dir) / LOCK_NAME, os.O_RDONLY)
    except FileNotFoundError:
        return None
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            try:  # a holder that wrote no document (a housekeeping sweep) is no deliver process
                with os.fdopen(os.dup(descriptor), encoding="utf-8") as handle:
                    document = json.load(handle)
                return {"pid": document["pid"], "started": document["started"]}
            except (ValueError, KeyError, TypeError):
                return None
        return None
    finally:
        os.close(descriptor)


def take_run_lock(run_dir: Path, at: str) -> int:
    descriptor = os.open(run_dir / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.ftruncate(descriptor, 0)
        os.write(descriptor, json.dumps({"pid": os.getpid(), "started": at},
                                        sort_keys=True, separators=(",", ":")).encode("utf-8"))
        os.fsync(descriptor)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def lock_creation(issue: int) -> int:
    root = engine_ledger.runs_root()
    engine_ledger.make_root(root)
    descriptor = os.open(creation_lock_path(root, issue), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def release(held: list[int]) -> None:
    while held:
        os.close(held.pop())
