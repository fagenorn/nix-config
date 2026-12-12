"""The verify-slot history: one JSON line per run, appended to a file the whole host shares.

`verify-slot run` appends one line to `history.jsonl` in the slot directory for every run that got
past setup: a run that held a slot, one that hit `--wait-limit` and one signalled while it waited.
A line is `json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)` plus a
newline, UTF-8, with these keys (the optional `prepare_` and `at_bound` keys below are the only others):

    {"ci":false,"command":"just test","command_digest":"<64 hex>","ended_micros":1763925872423456,"exit":0,"head":"<40 hex>","held_seconds":412.3,
     "kind":"owner/repo just test","lane":"long","owner":"...","place":2,"repository":"owner/repo","started":"2026-11-23T19:24:20Z",
     "started_micros":1763925860123456,"tree":"<40 hex>","tree_peak_at":"2026-11-23T19:24:30Z",
     "tree_peak_bytes":3221225472,"tree_peak_outer":false,"waited_seconds":12.0}

`head` and `tree` are the working directory's HEAD commit and the tree of its index with
tracked working-tree edits applied (`agent_tools.verification.verified_tree.current_tree`), read when the
run took its slot (when it never did, as the line is written), both null outside a git repository or
when either cannot be read. A line is readable with them both absent as in older lines, both null or both
full lowercase hex object names (one key present and the other absent is unreadable). `command_digest` is the SHA-256 of the canonical JSON of
{"argv": <the whole argv with each `NAME=value` word redacted as in `command`>, "directory": <the
working directory relative to the repository root, "" at the root or outside a repository>, and
"selection": <the non-empty `VERIFIED_TREE_BASE`, `VERIFIED_TREE_MEMBERS` and each of
`verified_tree.SELECTION_ENVIRONMENT` of the run, a member present only when it is set>}, so a narrowed run is not a repeat of a full one, and so two
commands that share their first words differ and so does one argv run in two directories; `started_micros` is `started` to the microsecond, as a count since the epoch, and `ended_micros` the
run's end on that scale, `started_micros` plus the unrounded wait and hold (the rounded seconds below
can end a short hold before a run that began during it). Each is
absent as in older lines, null, or (`command_digest`) 64 lowercase hex digits and (`started_micros`,
`ended_micros`) an integer of at least 0 and at most `MAX_MICROS`.

`kind` is the job kind (issue 2638): the repository (`NO_REPOSITORY` for null) and the argv's normalized command, `job_kind`.
For `just` it is the recipe, found after the options (`--justfile PATH` and its like take a value); for a script, run directly
or through a shell, its basename with its digit runs dropped (a job id), so `job1.sh` and `job2.sh` are one kind; for anything else
the first word's basename. `ci` is true only when the account the run ran under is a `_github-runner-*` account
(`is_ci_account`); `GITHUB_ACTIONS` never decides it, as anyone can set an environment. Both are absent as in older lines, `kind` a string
and `ci` a boolean, and `read` and `read_from` answer every record with both: an absent `kind` is derived by `job_kind`
from the line's `repository` and its `command` words (so `just --justfile PATH`, cut at three words, names no recipe), and an
absent `ci` is false, a line that names no account not being CI.

`repository` is the run's lowercased `owner/repo`, or null outside a repository. `command` is the
first `COMMAND_WORDS` whitespace-separated words of the argv, an argument that starts `NAME=` having its
whole value replaced by `<redacted>` first. `started` is the UTC instant the run
began waiting. `waited_seconds` is the time from just before the first slot try to the slot taken
(or to the end of the wait when none was taken); `held_seconds` is the time from the slot taken to
the slot and repository lock given back, or null when no slot was taken. Both are rounded to one
decimal. `exit` is the code the run returns. `place` is the place the run joined the queue at (at
re-join for a resumed request), or null when it never joined. `lane` is `"long"` or `"short"`, the
lane a verify-slot run queued and ran in, or `"build-slot"` (`BUILD_LANE`) for a run of `build-slot run`,
which has no queue lane. `runner(record)` answers `"build-slot"` for that lane and `"verify-slot"` for
`"long"`, `"short"` and a record with no lane. `owner` is the session that asked
the run (the caller's session id as set, in full), or null when none is set. `tree_peak_bytes` is the
largest footprint, in bytes, that `agent_tools.delivery.verify_tree` read of the command's whole process
tree while it ran, and `tree_peak_at` the UTC instant of that reading; both are null when nothing was read.
`tree_peak_outer` is true when the run started no sampler because an outer run's sampler already reads its tree
(the run sat inside an already-sampled command), and false otherwise; the entry always writes it.

The line has two more keys when, and only when, the run had a declared prepare that ended 0 (issue 2716): `prepare_started`,
the UTC instant the prepare began (RFC 3339, in whole seconds, as `started`), and `prepare_seconds`, its run time rounded to
one decimal. The list above is not exactly the line's keys: a run with no prepare writes neither, and both are absent in
older lines. A reader ignores them.

The line has one more key when, and only when, the run was a short command ended at its bound (issue 2716): `at_bound`,
an object with `seconds` (the bound), `member`, `lock` and `build` (the doing log's fold, each a string or null, as
`agent_tools.delivery.bound_doing.doing`) and `last_output`, the last non-empty line the command wrote to stdout or
stderr, cut to 200 characters, or null when it wrote none or its output went to a terminal
(`agent_tools.delivery.output_tail`). The file is readable by every account, so the line is stored as the watch alerts show
a command (`agent_tools.system.shown_words`): the value of a `NAME=value` word, a credential option, an
`Authorization:` header or a bearer scheme and the password of a `://user:password@` address are `<redacted>`. It holds the machine at the bound too (`agent_tools.delivery.bound_state`): `load_1min`,
the 1-minute load; `disk_read_bytes_per_second` and `disk_write_bytes_per_second`, the disk rates over the last seconds of
the run; `held_slots`, a list of `{"slot": "verify-long" | "verify-short" | "build", "kind"}` for the slots held then (the
run's own included); and `switch_on`, whether the build slots' activation marker was held. Each is null when it could not
be read (the test seam is `VERIFY_SLOT_MACHINE`). A run that passed, and a line of an older generation, has no `at_bound`.

The file is created with mode 0666, so every account of the host appends to it; it is opened
without following a symlink or blocking, and a path that is not a regular file with a single link
(a hard link planted by another account) is refused, for the append and the read alike. It is
appended without a lock, by one `O_APPEND` write per run, is never pruned, and is lost when the
host clears its temporary directory at boot.

`verify-slot report` reads the file back. A line is readable when it is a JSON object with exactly
the types above (`held_seconds` a number or null, the numbers finite and not below 0, `place`
absent as in older lines, null or an integer of at least 1; `lane` absent as in older lines or one
of `LANES`; `owner` absent as in older lines, null
or a string; `tree_peak_bytes` absent as in older lines, null or an integer from 0 to `MAX_TREE_BYTES` and
`tree_peak_at` absent, null or an RFC 3339 UTC string, the two both set or both null or absent;
`tree_peak_outer` absent as in older lines or a bool, and true only beside a null or absent peak);
any other line, a torn last one included, is skipped and counted. Over the runs that
started in the window, per repository (`NO_REPOSITORY` for null) and runner, it gives `runs`, the median and
the nearest-rank 90th percentile (the value at rank `ceil(0.9 * n)` of the sorted values) of the wait over every run,
and of the hold over the runs that held a slot, plus the sum of those holds. Its line is

    <label> runner=<runner> runs=N held_median=Ns held_p90=Ns held_total=Ns waited_median=Ns waited_p90=Ns same_tree=N

with each figure rounded to whole seconds, the hold medians `-` and the total `0s` when no run held
a slot, and ` over budget <budget>s` appended on a `verify-slot` line when the hold median is strictly above
the budget (a `build-slot` line is never marked). Lines are sorted by label, then runner.
`same_tree` counts the window's runs that were repeats at a tree that had already passed: runs that
carry a tree and held a slot (a run that waited out `--wait-limit` ran nothing and is neither a repeat
nor an earlier pass) and for which another run of the same repository, command (its `command_digest` when
both carry one, else its `command` words) and tree, over the whole history, exited 0 and had ended
(its `ended_micros` when it carries one, else started plus waited plus held, in epoch seconds) no later
than this run started.

`read_from(path, identity, offset, baseline=False, limit=READ_LIMIT)` reads only what a caller has not
consumed. It answers the readable
records after `offset`, the file's identity `[st_dev, st_ino]` and the new offset. It reads from
`offset` while `identity` is the file's and the file is not shorter than `offset`, and from the first
byte otherwise (a replaced or shrunk file); it seeks there and never reads the bytes before it. It
reads at most `limit` bytes (`READ_LIMIT`, 1 MiB) per call and consumes only through the last newline
of them, so a torn last line is read whole by a later call, and skips an unreadable consumed line. A
record longer than `limit` has no newline in the bytes read: they are consumed unread, so the offset
advances and the memory held stays at `limit`. `baseline=True` reads no record: it answers
`([], identity, offset)` with the offset after the last newline of the file's final `limit` bytes (the
end of the file when they hold none, 0 for a short file without one). An absent file answers
`([], None, 0)`; the open is `read`'s.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import pwd
import re
import stat
import statistics

from agent_tools import canonical
from agent_tools.system import shown_words

HISTORY_FILE = "history.jsonl"
COMMAND_WORDS = 3
READ_LIMIT = 1 << 20
NO_REPOSITORY = "(no repository)"
BUILD_LANE = "build-slot"
VERIFY_RUNNER = "verify-slot"
LANES = ("long", "short", BUILD_LANE)
MAX_TREE_BYTES = 1 << 63
CI_ACCOUNT_PREFIX = "_github-runner-"
SCRIPT_SUFFIXES = (".sh", ".bash", ".zsh")
SHELLS = ("bash", "sh", "zsh", "dash")
JUST_VALUED = ("--justfile", "-f", "--working-directory", "-d")
JOB_ID = re.compile(r"\d+")
ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=")
REVISION = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
DIGEST = re.compile(r"[0-9a-f]{64}")
MAX_MICROS = 10 ** 17
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _redacted(word: str) -> str:
    """`word` with the value of a leading `NAME=value` assignment replaced, whatever the value holds."""
    found = ASSIGNMENT.match(word)
    return word if found is None else f"{found.group(1)}=<redacted>"


def _shown_output(at_bound: Mapping[str, object]) -> dict:
    """`at_bound` with its `last_output` line redacted as the watch alerts show a command: the file is world-readable."""
    shown = dict(at_bound)
    if isinstance(shown.get("last_output"), str):
        shown["last_output"] = " ".join(shown_words.shown_words(shown["last_output"].split()))
    return shown


def is_ci_account(account: str | None) -> bool:
    """True only for a `_github-runner-*` account; a run that names no account is not CI."""
    return account is not None and account.startswith(CI_ACCOUNT_PREFIX)


def running_account() -> str | None:
    """The name of the account this process runs under, or None when the account database does not name it."""
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return None


def _recipe(words: Sequence[str]) -> str | None:
    """The `just` recipe in `words` (the argv after `just`): the first word that is not an option or an option's value."""
    skip = False
    for word in words:
        if skip:
            skip = False
        elif word in JUST_VALUED:
            skip = True
        elif not word.startswith("-"):
            return word
    return None


def _script(words: Sequence[str]) -> str | None:
    """The script's basename with its job ids dropped, for an argv that runs a script directly or through a shell."""
    candidate = words[0]
    if os.path.basename(candidate) in SHELLS:
        candidate = None
        for word in words[1:]:
            if word.startswith("-") and not word.startswith("--") and "c" in word[1:]:
                return None  # an inline command, not a script
            if not word.startswith("-"):
                candidate = word
                break
    if candidate is None or not candidate.endswith(SCRIPT_SUFFIXES):
        return None
    name = os.path.basename(candidate)
    stripped = JOB_ID.sub("", name)
    return name if stripped.startswith(".") else stripped


def job_kind(repository: str | None, argv: Sequence[str]) -> str:
    """The job kind of a run: its repository and its normalized command (see the module docstring)."""
    words = [word for word in argv if word]
    label = repository or NO_REPOSITORY
    if not words:
        return label
    first = os.path.basename(words[0])
    if first == "just":
        recipe = _recipe(words[1:])
        return f"{label} just" if recipe is None else f"{label} just {recipe}"
    return f"{label} {_script(words) or first}"


def history_path(directory: Path) -> Path:
    return directory / HISTORY_FILE


def entry(repository: str | None, argv: Sequence[str], started: datetime, waited: float,
          held: float | None, exit_code: int, place: int | None, owner: str | None = None,
          lane: str = "long", tree_peak_bytes: int | None = None,
          tree_peak_at: str | None = None, tree_peak_outer: bool = False, head: str | None = None,
          tree: str | None = None, directory: str | None = None,
          selection: Mapping[str, str] | None = None, account: str | None = None,
          prepare_started: datetime | None = None, prepare_seconds: float | None = None,
          at_bound: Mapping[str, object] | None = None) -> dict:
    """The record of one run, with its argv cut to `COMMAND_WORDS` words and its owner kept whole.

    `kind` is worked out from the whole argv and `ci` from `account`, the account the run ran under.

    `selection` is the environment that changes which tests the same argv runs; a non-empty one is part of
    the digest, so a narrowed run and a full run of one argv are not the same work.

    `prepare_started` and `prepare_seconds` are the start and the run time of the prepare the run ran; both keys are
    written only when both are given. `at_bound` is the object of a run ended at its bound; the key is written only
    when it is given."""
    redacted = [_redacted(word) for word in argv]
    identity = {"argv": redacted, "directory": directory or "", **({"selection": dict(selection)} if selection else {})}
    started_micros = (started - EPOCH) // timedelta(microseconds=1)
    prepared = ({"prepare_started": prepare_started.strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "prepare_seconds": round(prepare_seconds, 1)}
                if prepare_started is not None and prepare_seconds is not None else {})
    return {
        **prepared,
        **({"at_bound": _shown_output(at_bound)} if at_bound is not None else {}),
        "ci": is_ci_account(account),
        "kind": job_kind(repository, redacted),
        "command": " ".join(" ".join(redacted).split()[:COMMAND_WORDS]),
        "command_digest": hashlib.sha256(
            json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest(),
        "ended_micros": started_micros + round((waited + (held or 0.0)) * 1_000_000),
        "exit": exit_code,
        "head": head,
        "held_seconds": None if held is None else round(held, 1),
        "lane": lane,
        "owner": owner or None,
        "place": place,
        "repository": repository,
        "started": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "started_micros": started_micros,
        "tree": tree,
        "tree_peak_at": tree_peak_at,
        "tree_peak_bytes": tree_peak_bytes,
        "tree_peak_outer": tree_peak_outer,
        "waited_seconds": round(waited, 1),
    }


def regular_descriptor(descriptor: int, path: Path) -> int:
    """`descriptor` when it is a regular file with one link; otherwise close it and raise `OSError`.

    A second link is another account's hard link to a file that is not ours to append to.
    """
    try:
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode) or status.st_nlink != 1:
            raise OSError(errno.EINVAL, "not a regular file with one link", str(path))
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _open_history(path: Path) -> int:
    """Open the history file for appending, creating it with mode 0666 when it does not exist.

    The file sits in a directory every account can write to, so the open never follows a symlink,
    never blocks on a FIFO and refuses anything that is not a regular file with a single link.
    """
    flags = os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        return regular_descriptor(os.open(path, flags), path)
    except FileNotFoundError:
        pass
    old = os.umask(0)
    try:
        return regular_descriptor(os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o666), path)
    except FileExistsError:
        return regular_descriptor(os.open(path, flags), path)
    finally:
        os.umask(old)


def append(path: Path, line: Mapping) -> None:
    """Append `line` as one record; raise `OSError` when it cannot be written whole."""
    data = (json.dumps(line, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()
    descriptor = _open_history(path)
    try:
        if os.write(descriptor, data) != len(data):
            raise OSError(f"short write to {path}")
    finally:
        os.close(descriptor)


@dataclass(frozen=True)
class Summary:
    """One repository's figures over the report window; hold figures are None without a hold."""
    repository: str | None
    runner: str
    runs: int
    held_median: float | None
    held_p90: float | None
    held_total: float
    waited_median: float
    waited_p90: float
    same_tree_repeats: int = 0


def runner(record: Mapping) -> str:
    """`build-slot` for a record of the build-slot lane, else `verify-slot` (long, short or no lane)."""
    return BUILD_LANE if record.get("lane") == BUILD_LANE else VERIFY_RUNNER


def _is_seconds(value: object) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value >= 0)


def _is_place(value: object) -> bool:
    return value is None or (type(value) is int and value >= 1)


def _is_lane(record: Mapping) -> bool:
    return "lane" not in record or (type(record["lane"]) is str and record["lane"] in LANES)


def _is_owner(value: object) -> bool:
    return value is None or type(value) is str


def _is_tree(record: Mapping) -> bool:
    """Both tree keys null or absent, or a byte count of at least 0 with the UTC time it was read; `tree_peak_outer`
    absent or a bool, true only with both null or absent."""
    peak, at = record.get("tree_peak_bytes"), record.get("tree_peak_at")
    outer = record.get("tree_peak_outer", False)
    if type(outer) is not bool or (outer and (peak is not None or at is not None)):
        return False
    if peak is None or at is None:
        return peak is None and at is None
    if type(peak) is not int or not 0 <= peak <= MAX_TREE_BYTES:
        return False
    canonical.parse_rfc3339_utc(at)
    return True


def _is_revision(record: Mapping) -> bool:
    """`head` and `tree` both absent, both null or both full hex object names."""
    head, tree = record.get("head"), record.get("tree")
    if ("head" in record) != ("tree" in record):
        return False
    if head is None or tree is None:
        return head is None and tree is None
    return all(type(value) is str and REVISION.fullmatch(value) for value in (head, tree))


def _is_precision(record: Mapping) -> bool:
    """`command_digest`, `started_micros` and `ended_micros` each absent, null or well formed."""
    digest = record.get("command_digest")
    return ((digest is None or (type(digest) is str and DIGEST.fullmatch(digest) is not None))
            and all(micros is None or (type(micros) is int and 0 <= micros <= MAX_MICROS)
                    for micros in (record.get("started_micros"), record.get("ended_micros"))))


def _is_job_kind(record: Mapping) -> bool:
    """`kind` absent or a string, and `ci` absent or a boolean."""
    return type(record.get("kind", "")) is str and type(record.get("ci", False)) is bool


def _readable(line: bytes) -> dict | None:
    """The record `line` holds, or None when it is not a readable record."""
    try:
        record = json.loads(line.decode("utf-8"), parse_constant=canonical.reject_nonfinite_literal)
        if not isinstance(record, dict):
            return None
        canonical.parse_rfc3339_utc(record["started"])
        ok = (isinstance(record["repository"], (str, type(None)))
              and isinstance(record["command"], str)
              and type(record["exit"]) is int
              and _is_seconds(record["waited_seconds"])
              and (record["held_seconds"] is None or _is_seconds(record["held_seconds"]))
              and _is_place(record.get("place"))
              and _is_lane(record)
              and _is_owner(record.get("owner"))
              and _is_tree(record)
              and _is_revision(record)
              and _is_precision(record)
              and _is_job_kind(record))
    except (ValueError, KeyError, RecursionError, OverflowError):
        return None
    if not ok:
        return None
    record.setdefault("kind", job_kind(record["repository"], record["command"].split()))
    record.setdefault("ci", False)
    return record


def _pieces(path: Path, descriptor: int | None = None) -> list[bytes]:
    """The lines of `path`, without their newlines; absent is no lines. A `descriptor` already opened on it is read, and closed."""
    if descriptor is None:
        try:
            descriptor = regular_descriptor(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), path)
        except FileNotFoundError:
            return []
    with os.fdopen(descriptor, "rb") as handle:
        data = handle.read()
    pieces = data.split(b"\n")
    if pieces and pieces[-1] == b"":
        pieces.pop()
    return pieces


def read(path: Path, descriptor: int | None = None) -> tuple[list[dict], int]:
    """The readable records of `path` and the count of unreadable lines; absent is `([], 0)`. With a `descriptor` opened on it (as
    `regular_descriptor` answers), that file is read and the descriptor closed, whatever `path` names by then."""
    records = [_readable(piece) for piece in _pieces(path, descriptor)]
    return [record for record in records if record is not None], records.count(None)


def read_unnamed(path: Path) -> list[tuple[dict, bool]]:
    """The readable records of `path`, each with whether its line named no account: it carries no `ci` (a generation
    before issue 2638 wrote none), so `read` answers it as not CI."""
    records = [(_readable(piece), piece) for piece in _pieces(path)]
    return [(record, "ci" not in json.loads(piece)) for record, piece in records if record is not None]


def read_from(path: Path, identity: list[int] | None, offset: int, baseline: bool = False,
              limit: int = READ_LIMIT) -> tuple[list[dict], list[int] | None, int]:
    """The readable records of `path` after the consumed position, the file's identity and the new offset."""
    try:
        descriptor = regular_descriptor(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), path)
    except FileNotFoundError:
        return [], None, 0
    with os.fdopen(descriptor, "rb") as handle:
        status = os.fstat(handle.fileno())
        found = [status.st_dev, status.st_ino]
        if baseline:
            start = max(0, status.st_size - limit)
            handle.seek(start)
            tail = handle.read(limit)
            newline = tail.rfind(b"\n")
            return [], found, start + newline + 1 if newline >= 0 else (0 if start == 0 else status.st_size)
        start = offset if identity == found and status.st_size >= offset else 0
        handle.seek(start)
        data = handle.read(limit)
    consumed = data.rfind(b"\n") + 1
    if consumed == 0 and len(data) == limit:
        consumed = limit
    pieces = data[:consumed].split(b"\n")[:-1]
    records = [_readable(piece) for piece in pieces]
    return [record for record in records if record is not None], found, start + consumed


def nearest_rank_p90(values: Sequence[float]) -> float:
    """The 90th percentile of the non-empty `values` by the nearest-rank method."""
    return sorted(values)[math.ceil(0.9 * len(values)) - 1]


def _run_key(record: Mapping) -> tuple | None:
    """What makes two runs the same work, apart from the command: repository and tree.

    None for a run with no tree and for one that held no slot, which ran nothing."""
    return None if record.get("tree") is None or record["held_seconds"] is None else (
        record["repository"], record["tree"])


def _same_command(left: Mapping, right: Mapping) -> bool:
    """True when both carry a `command_digest` and it is equal, else when the `command` words are."""
    if left.get("command_digest") and right.get("command_digest"):
        return left["command_digest"] == right["command_digest"]
    return left["command"] == right["command"]


def _begun(record: Mapping) -> float:
    """The run's start in epoch seconds: to the microsecond when the line carries it, else `started`."""
    micros = record.get("started_micros")
    if micros is not None:
        return micros / 1_000_000
    return canonical.parse_rfc3339_utc(record["started"]).timestamp()


def _ended(record: Mapping) -> float:
    """The run's end in epoch seconds: its `ended_micros` when the line carries it, else the start plus the
    rounded wait and hold."""
    micros = record.get("ended_micros")
    if micros is not None:
        return micros / 1_000_000
    return _begun(record) + float(record["waited_seconds"]) + float(record["held_seconds"] or 0)


def _same_tree_repeats(records: Sequence[Mapping]) -> set[int]:
    """The positions of the runs that began at a tree where an earlier run of the same command passed.

    An earlier pass is another run of the same repository, command and tree that exited 0 and had
    ended no later than this run started."""
    passes: dict[tuple, list[tuple[int, float]]] = defaultdict(list)
    for position, record in enumerate(records):
        key = _run_key(record)
        if key is not None and record["exit"] == 0:
            passes[key].append((position, _ended(record)))
    repeats = set()
    for position, record in enumerate(records):
        key = _run_key(record)
        begun = _begun(record)
        if key is not None and any(other != position and end <= begun and _same_command(record, records[other])
                                   for other, end in passes[key]):
            repeats.add(position)
    return repeats


def summarize(records: Iterable[Mapping], since: datetime) -> list[Summary]:
    """Per-repository, per-runner figures over the records that started at or after `since`, by label then runner."""
    everything = list(records)
    repeats = _same_tree_repeats(everything)
    groups: dict[tuple[str | None, str], list[Mapping]] = defaultdict(list)
    repeated: dict[tuple[str | None, str], int] = defaultdict(int)
    for position, record in enumerate(everything):
        if canonical.parse_rfc3339_utc(record["started"]) >= since:
            key = (record["repository"], runner(record))
            groups[key].append(record)
            repeated[key] += position in repeats
    summaries = []
    for (repository, kind), runs in groups.items():
        waits = [record["waited_seconds"] for record in runs]
        holds = [record["held_seconds"] for record in runs if record["held_seconds"] is not None]
        summaries.append(Summary(
            repository, kind, len(runs),
            statistics.median(holds) if holds else None,
            nearest_rank_p90(holds) if holds else None,
            float(sum(holds)), statistics.median(waits), nearest_rank_p90(waits),
            repeated[(repository, kind)]))
    return sorted(summaries, key=lambda summary: (summary.repository or NO_REPOSITORY, summary.runner))


def report_line(summary: Summary, budget: int | None) -> str:
    """The report line of `summary`; a verify-slot line is marked when its hold median is strictly above `budget`."""
    def seconds(value: float | None) -> str:
        return "-" if value is None else f"{round(value)}s"
    line = (f"{summary.repository or NO_REPOSITORY} runner={summary.runner} runs={summary.runs}"
            f" held_median={seconds(summary.held_median)} held_p90={seconds(summary.held_p90)}"
            f" held_total={seconds(summary.held_total)} waited_median={seconds(summary.waited_median)}"
            f" waited_p90={seconds(summary.waited_p90)} same_tree={summary.same_tree_repeats}")
    if (summary.runner == VERIFY_RUNNER and budget is not None and summary.held_median is not None and summary.held_median > budget):
        line += f" over budget {budget}s"
    return line
