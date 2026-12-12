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
output; a descendant that left the command's group and still holds a pipe is not waited for any longer. A caller whose
fd cannot be written still has its pipe read, so the command never blocks on it.
"""

import os
import re
import select
import subprocess
import threading
import time

LINE_CHARACTERS = 200
PARTIAL_BYTES = 4 * LINE_CHARACTERS  # a character is at most four bytes of UTF-8
JOIN_SECONDS = 2.0
CHUNK_BYTES = 65536
_BREAKS = re.compile(rb"[\r\n]")


class Relay:
    """Relays a child's non-terminal stdout and stderr to this process's own, keeping their last non-empty line."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last: str | None = None
        self._threads: list[threading.Thread] = []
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
                thread = threading.Thread(target=self._relay, args=(pipe.fileno(), number), daemon=True)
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

    def last_output(self) -> str | None:
        """The last non-empty line written so far, or `None` when there is none."""
        with self._lock:
            return self._last

    def _relay(self, source: int, target: int) -> None:
        partial = b""
        writable = True
        while True:
            try:
                chunk = os.read(source, CHUNK_BYTES)
            except OSError:
                return
            if not chunk:
                return
            if writable:
                writable = _write_all(target, chunk)
            *lines, rest = _BREAKS.split(partial + chunk)
            partial = rest[:PARTIAL_BYTES]
            candidates = [line for line in (*lines, rest) if line.strip()]
            if candidates:
                text = candidates[-1][:PARTIAL_BYTES].decode("utf-8", errors="replace").strip()[:LINE_CHARACTERS]
                with self._lock:
                    self._last = text or self._last


def _same_file(first: int, second: int) -> bool:
    """Whether two descriptors name the same file or pipe."""
    try:
        one, two = os.fstat(first), os.fstat(second)
    except OSError:
        return False
    return (one.st_dev, one.st_ino) == (two.st_dev, two.st_ino)


def _write_all(number: int, data: bytes) -> bool:
    """Write all of `data` to fd `number`; `False` when it cannot be written, which ends the writing for good."""
    view = memoryview(data)
    while view:
        try:
            view = view[os.write(number, view):]
        except BlockingIOError:
            select.select([], [number], [], 1.0)
        except OSError:
            return False
    return True
