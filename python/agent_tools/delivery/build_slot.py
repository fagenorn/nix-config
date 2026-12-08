"""The host's build slots (#2447): how many builds the host admits at once, across every run, sprint and account.

The host declaration names the count as `build_slots` (`host_admission.build_slots`); `declared()` reads it, and a
host that declares none, or has no declaration, has no build bound (None). The slots live in one directory for the
host, `$BUILD_SLOT_DIR` when set (a seam for tests) else `DEFAULT_SLOT_DIR`, made with mode 1777 with files of mode
0666, so every account shares them. A slot is an exclusive non-blocking `flock` on `slot-<i>.lock` taken on a
descriptor that is never inherited, so the kernel frees it when its holder dies, SIGKILL included. The files are
never cleared: the next holder overwrites the token.

`hold` takes a slot for a block, writes a fresh random token into the file and exports `AGENT_BUILD_SLOT=<file>:<token>`
to its descendants while it holds. A descendant counts as already holding the slot (`inherited`) only while that file
is still locked and still contains that token, so a nested start never takes a second slot or waits on its parent,
and the token of a dead holder grants nothing. With every slot taken `hold` calls `on_wait` once, polls every
`POLL_SECONDS`, and calls `on_waited` once when it gets one; when `wait_limit` seconds pass first it raises
`NoBuildSlot`. There is no FIFO among waiters (ADR-delivery-042)."""

from __future__ import annotations

import contextlib
import fcntl
import os
import secrets
import stat
import time
from pathlib import Path
from typing import Callable, Iterator, Mapping

from agent_tools.delivery import host_admission

DEFAULT_SLOT_DIR = "/tmp/agent-build-slots"
DIR_ENV = "BUILD_SLOT_DIR"
ENV = "AGENT_BUILD_SLOT"
POLL_SECONDS = 0.2


class NoBuildSlot(Exception):
    """Every build slot stayed taken for the whole `wait_limit`."""


def slot_dir() -> Path:
    """The host's build slot directory, made (sticky, world-writable) when absent."""
    directory = Path(os.environ.get(DIR_ENV) or DEFAULT_SLOT_DIR)
    directory.parent.mkdir(parents=True, exist_ok=True)
    old = os.umask(0)
    try:
        os.mkdir(directory, 0o1777)
    except FileExistsError:
        pass
    finally:
        os.umask(old)
    status = os.lstat(directory)
    if not stat.S_ISDIR(status.st_mode):
        raise NotADirectoryError(f"{directory} is not a directory")
    if status.st_uid == os.getuid() and stat.S_IMODE(status.st_mode) != 0o1777:
        os.chmod(directory, 0o1777)
    return directory


def declared() -> int | None:
    """The host's declared build slot count, or None when it declares none (no build bound)."""
    declaration = host_admission.load_optional_declaration()
    return None if declaration is None else host_admission.build_slots(declaration)


def inherited(environ: Mapping[str, str]) -> bool:
    """True when `environ` carries the token of a live holder: its file is still locked and still holds the token."""
    value = environ.get(ENV)
    if not value or ":" not in value:
        return False
    name, token = value.rsplit(":", 1)
    try:
        descriptor = os.open(name, os.O_RDWR)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            return False  # the probe got the lock, so no holder has it; the next line frees it
        return bool(token) and os.pread(descriptor, 256, 0).decode("utf-8", "replace") == token
    finally:
        os.close(descriptor)


def _take(directory: Path, count: int) -> tuple[Path, int] | None:
    """`(file, descriptor)` of the first slot of `count` that is free, else None."""
    for index in range(count):
        path = directory / f"slot-{index}.lock"
        old = os.umask(0)
        try:
            descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
        finally:
            os.umask(old)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(descriptor)
        except BaseException:
            os.close(descriptor)
            raise
        else:
            return path, descriptor
    return None


@contextlib.contextmanager
def hold(count: int | None, *, on_wait: Callable[[], None], on_waited: Callable[[], None],
         wait_limit: float | None = None) -> Iterator[None]:
    """Hold one of the host's `count` build slots for the block, waiting for a free one.

    Yields at once when `count` is None or the environment carries a live holder's token. Raises `NoBuildSlot` when
    `wait_limit` seconds pass with every slot taken."""
    if count is None or inherited(os.environ):
        yield
        return
    directory = slot_dir()
    deadline = None if wait_limit is None else time.monotonic() + wait_limit
    waited = False
    while True:
        taken = _take(directory, count)
        if taken is not None:
            break
        if not waited:
            waited = True
            on_wait()
        pause = POLL_SECONDS
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise NoBuildSlot(f"no build slot of {count} came free within {wait_limit}s")
            pause = min(pause, remaining)
        time.sleep(pause)
    path, descriptor = taken
    previous = os.environ.get(ENV)
    try:
        token = secrets.token_hex(16)
        os.ftruncate(descriptor, 0)
        os.pwrite(descriptor, token.encode("ascii"), 0)
        os.environ[ENV] = f"{path}:{token}"
        if waited:
            on_waited()
        yield
    finally:
        if previous is None:
            os.environ.pop(ENV, None)
        else:
            os.environ[ENV] = previous
        os.close(descriptor)
