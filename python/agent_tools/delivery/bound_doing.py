"""What a bounded command was doing: the doing log `verify-slot` gives its bounded child (issue 2642).

`verify-slot run` gives a short command it will end at a bound one append-only file of JSON
lines in its slot directory and names it in `VERIFY_SLOT_DOING` (`ENV`). A program the command
runs records what it is about to do or wait on with `note`; when the bound ends the run,
`verify-slot` reads the file with `doing` before it signals the command's group, says what the
command was doing and adds it to `--report` as `doing`. An unbounded command has no such file
and `ENV` removed from its environment.

`note(kind, value, state)` appends one line `{"kind": ..., "value": ..., "state": ...}` to the
file `ENV` names, with one `O_APPEND` write, never creating the file and never following a
link. It does nothing when `ENV` is unset or empty, and it never fails its caller: a file that
cannot be opened or written is skipped.

Kinds and states: `MEMBER` (`RUNNING`, the member a verification command is starting), `LOCK`
(`WAITING`, `TAKEN`, `RELEASED`, a lock path) and `BUILD` (`RUNNING`, `ENDED`, a build's target).

`doing(path)` folds the file into `{"member", "lock", "build"}`, each a string or None: the
last member noted, the lock last waited on that no later `TAKEN` or `RELEASED` line of the same
lock followed, and the build last started that no later `ENDED` line of the same build followed.
It reads the file without following a link, only when it is a regular file of this account, and
at most its last `MAX_BYTES`; a line that is not a JSON object of three strings is skipped, and a
file that cannot be read folds to all None.

Command line: `python3 -m agent_tools.delivery.bound_doing build <label> -- <argv>` notes build `<label>` as
running, runs `argv` with this process's stdin and stderr and its stdout passed through, notes the build as ended
and exits with the code of `argv`: 127 and a `bound-doing: cannot start <argv0>: <error>` line on stderr when
`argv` cannot start, 128 plus the signal for one that a signal ended. With `ENV` unset it only runs `argv`. The
`conformance` recipe realises the agent platform through it, so a stop during that build names the build.

No engine module imports this module.
"""

import json
import os
import stat
import subprocess
import sys

ENV = "VERIFY_SLOT_DOING"
MEMBER = "member"
LOCK = "lock"
BUILD = "build"
RUNNING = "running"
WAITING = "waiting"
TAKEN = "taken"
RELEASED = "released"
ENDED = "ended"
MAX_BYTES = 1 << 20


def note(kind: str, value: str, state: str) -> None:
    """Append one line to the file `ENV` names; nothing when it is unset, never an error."""
    path = os.environ.get(ENV)
    if not path:
        return
    try:
        line = json.dumps({"kind": kind, "value": value, "state": state}, separators=(",", ":")) + "\n"
        descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW)
        try:
            os.write(descriptor, line.encode())
        finally:
            os.close(descriptor)
    except (OSError, TypeError, ValueError):
        pass


def _read(path: str) -> str:
    """The last `MAX_BYTES` of the regular file `path` of this account, never through a link; "" otherwise."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return ""
    try:
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode) or status.st_uid != os.getuid():
            return ""
        start = max(0, status.st_size - MAX_BYTES)
        data = os.pread(descriptor, MAX_BYTES, start)
    except OSError:
        return ""
    finally:
        os.close(descriptor)
    text = data.decode("utf-8", errors="replace")
    return text.partition("\n")[2] if start else text


def doing(path: str | os.PathLike) -> dict[str, str | None]:
    """The last member, the lock still waited on and the build still running, as the file `path` shows."""
    folded: dict[str, str | None] = {MEMBER: None, LOCK: None, BUILD: None}
    for text in _read(os.fspath(path)).splitlines():
        try:
            line = json.loads(text)
        except ValueError:
            continue
        if not isinstance(line, dict):
            continue
        kind, value, state = line.get("kind"), line.get("value"), line.get("state")
        if not (isinstance(kind, str) and isinstance(value, str) and isinstance(state, str)):
            continue
        if kind == MEMBER:
            folded[MEMBER] = value
        elif kind == LOCK and state == WAITING:
            folded[LOCK] = value
        elif kind == LOCK and state in (TAKEN, RELEASED) and folded[LOCK] == value:
            folded[LOCK] = None
        elif kind == BUILD and state == RUNNING:
            folded[BUILD] = value
        elif kind == BUILD and state == ENDED and folded[BUILD] == value:
            folded[BUILD] = None
    return folded


def main(argv: list[str]) -> int:
    """`build <label> -- <argv>`: run `argv` as a noted build and return its exit code."""
    if len(argv) < 4 or argv[0] != "build" or argv[2] != "--":
        print("usage: bound_doing build <label> -- <argv>", file=sys.stderr)
        return 2
    label, command = argv[1], argv[3:]
    note(BUILD, label, RUNNING)
    try:
        try:
            code = subprocess.run(command).returncode
        except OSError as error:
            print(f"bound-doing: cannot start {command[0]}: {error}", file=sys.stderr)
            return 127
    finally:
        note(BUILD, label, ENDED)
    return 128 - code if code < 0 else code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
