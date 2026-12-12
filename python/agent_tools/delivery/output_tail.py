"""The last line a bounded command wrote, kept while its output goes on to the caller (issue 2716).

`verify-slot run` runs a short command at a bound. When the bound ends it, the run's history line names the last
non-empty line the command wrote to stdout or stderr. `Relay` makes that possible without changing what the caller
sees: for each of stdout and stderr that is not a terminal, `streams()` answers `subprocess.PIPE`, and once the child
exists `start(child)` reads each pipe in a daemon thread and writes every byte, unchanged, to this process's own fd 1 or
2. A stream that is a terminal is answered `None`, so the child inherits it as before, and it contributes no line.
When this process's fd 1 and fd 2 are the same file (a caller that merged them, `2>&1`), both go through one pipe
(`stderr=subprocess.STDOUT`) and one relay writes it to fd 1, so the caller sees the two streams in the order the
command wrote them, as it did when the command wrote straight to the shared fd.

The tail is one line shared by both streams: the last non-empty line of the most recent write, a line being cut at
`\\n` or `\\r` and the unfinished end of a write counting as a line, so a command that stalled in the middle of a
line is named by it. It is decoded as UTF-8 with replacement, stripped of surrounding white space and cut to its first
`LINE_CHARACTERS` characters. Each stream holds at most `PARTIAL_BYTES` of an unfinished line. The tail lives in memory
for the one run.

`join()` waits up to `JOIN_SECONDS` in all for the relays to see their pipes close, so a command that ended loses no
output; it is for a run whose group was ended, where nothing is left to hold a pipe. `finish()` is for a command that
passed and left its group alone: each relay reads what its pipe holds and stops once the pipe is idle, and a pipe that is
still open, because a background member holds it, goes to a detached relay (`python output_tail.py FD:TARGET ...`) that
goes on writing to the caller's fd until the pipe closes, so the run neither waits for that member nor cuts its later
output off. A caller whose fd cannot be written still has its pipe read, so the command never blocks on it; a caller whose
fd has no reader left (EPIPE) has the pipe's read end closed, so the command is ended by SIGPIPE as it was when it wrote
straight to that fd.
"""

import os
import re
import select
import subprocess
import sys
import threading
import time

LINE_CHARACTERS = 200
PARTIAL_BYTES = 4 * LINE_CHARACTERS  # a character is at most four bytes of UTF-8
JOIN_SECONDS = 2.0
CHUNK_BYTES = 65536
POLL_SECONDS = 0.05  # how long an idle relay waits for more before it looks at `finish()`
OK, BROKEN, UNWRITABLE = "ok", "broken", "unwritable"
_BREAKS = re.compile(rb"[\r\n]")


class Relay:
    """Relays a child's non-terminal stdout and stderr to this process's own, keeping their last non-empty line."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last: str | None = None
        self._threads: list[threading.Thread] = []
        self._pipes: list = []  # held, so no pipe is closed behind a relay that still reads it
        self._open: list[tuple] = []  # (pipe, target) of each relay that stopped on an idle pipe that was still open
        self._closing = threading.Event()
        self._joined = False

    def streams(self) -> tuple[int | None, int | None]:
        """The `stdout` and `stderr` arguments for the child's `Popen`: `PIPE` for a stream that is not a terminal."""
        out, err = (None if os.isatty(number) else subprocess.PIPE for number in (1, 2))
        if out is not None and err is not None and _same_file(1, 2):
            err = subprocess.STDOUT  # one pipe, so the order the command wrote its two streams in survives
        return out, err

    def start(self, child: subprocess.Popen) -> None:
        """Start one daemon relay for each pipe the child was given."""
        for pipe, number in ((child.stdout, 1), (child.stderr, 2)):
            if pipe is not None:
                self._pipes.append(pipe)
                thread = threading.Thread(target=self._relay, args=(pipe, number), daemon=True)
                thread.start()
                self._threads.append(thread)

    def join(self) -> None:
        """Wait up to `JOIN_SECONDS` in all, once, for the relays to end."""
        if self._joined:
            return
        self._joined = True
        end = time.monotonic() + JOIN_SECONDS
        for thread in self._threads:
            thread.join(max(0.0, end - time.monotonic()))

    def finish(self) -> None:
        """For a command that passed and left its group alone: drain what the pipes hold, then hand open pipes on."""
        if self._joined:
            return
        self._joined = True
        self._closing.set()
        end = time.monotonic() + JOIN_SECONDS
        for thread in self._threads:
            thread.join(max(0.0, end - time.monotonic()))
        with self._lock:
            handoff, self._open = self._open, []
        if handoff:
            self._hand_on(handoff)

    def last_output(self) -> str | None:
        """The last non-empty line written so far, or `None` when there is none."""
        with self._lock:
            return self._last

    def _hand_on(self, handoff: list[tuple]) -> None:
        """Start the detached relay for the pipes a background member still holds, then close this process's ends."""
        pairs = [f"{pipe.fileno()}:{number}" for pipe, number in handoff]
        try:
            subprocess.Popen([sys.executable, "-I", os.path.abspath(__file__), *pairs],
                             pass_fds=[pipe.fileno() for pipe, _ in handoff], stdin=subprocess.DEVNULL,
                             start_new_session=True)
        except OSError:
            pass  # nothing more can be relayed; the run's own exit is unchanged
        for pipe, _ in handoff:
            pipe.close()

    def _relay(self, pipe, target: int) -> None:
        source = pipe.fileno()
        partial = b""
        writable = True
        try:
            while True:
                try:
                    if not select.select([source], [], [], POLL_SECONDS)[0]:
                        if self._closing.is_set():  # idle with `finish()` called: what the pipe held has been relayed
                            with self._lock:
                                self._open.append((pipe, target))
                            return
                        continue
                    chunk = os.read(source, CHUNK_BYTES)
                except (OSError, ValueError):
                    break
                if not chunk:
                    break
                if writable:
                    written = _write_all(target, chunk)
                    if written == BROKEN:
                        break  # no reader is left: closing this end ends the command as its own write would have
                    writable = written == OK
                *lines, rest = _BREAKS.split(partial + chunk)
                partial = rest[:PARTIAL_BYTES]
                candidates = [line for line in (*lines, rest) if line.strip()]
                if candidates:
                    text = candidates[-1][:PARTIAL_BYTES].decode("utf-8", errors="replace").strip()[:LINE_CHARACTERS]
                    with self._lock:
                        self._last = text or self._last
        finally:
            with self._lock:
                handed_on = any(held is pipe for held, _ in self._open)
            if not handed_on:
                pipe.close()


def _same_file(first: int, second: int) -> bool:
    """Whether two descriptors name the same file or pipe."""
    try:
        one, two = os.fstat(first), os.fstat(second)
    except OSError:
        return False
    return (one.st_dev, one.st_ino) == (two.st_dev, two.st_ino)


def _write_all(number: int, data: bytes) -> str:
    """Write all of `data` to fd `number`: `OK`; `BROKEN` when it has no reader left; `UNWRITABLE` for any other failure."""
    view = memoryview(data)
    while view:
        try:
            view = view[os.write(number, view):]
        except BlockingIOError:
            select.select([], [number], [], 1.0)
        except BrokenPipeError:
            return BROKEN
        except OSError:
            return UNWRITABLE
    return OK


def _detached(pairs: list[str]) -> None:
    """The detached relay: copy each `FD:TARGET` pipe to its target until every pipe closes."""
    sources = {int(pair.split(":")[0]): int(pair.split(":")[1]) for pair in pairs}
    writable = dict.fromkeys(sources, True)
    while sources:
        for number in select.select(list(sources), [], [])[0]:
            try:
                chunk = os.read(number, CHUNK_BYTES)
            except OSError:
                chunk = b""
            written = _write_all(sources[number], chunk) if chunk and writable[number] else OK
            if not chunk or written == BROKEN:
                os.close(number)
                del sources[number]
            else:
                writable[number] = written == OK


if __name__ == "__main__":
    _detached(sys.argv[1:])
