"""The never-rise comparison: does a branch hold more violations than its base?

This module is the comparison core of the never-rise check (#1455). It judges
the committed tree of the branch against the committed tree of its merge base
with the integration branch, once per enforcer, and reports each rule that rose.

Two revisions. The head is `HEAD`; the base is `git merge-base HEAD
refs/remotes/origin/<integration branch>`, never the integration tip, so work
that landed on the integration branch after the branch forked is not charged to
the branch. Only commits are read: an uncommitted or untracked file is never
judged, and a missing remote-tracking ref, a root that is no repository or any
failed git read is no verdict (`None`), never a pass.

Both sides are judged by the enforcers passed in, so a rule introduced by the
branch itself is measured on the base by the same code and passes while its
violations only persist. Each enforcer is a `rule` id and a `find` function
over a `Snapshot` (the revision, every path, every tracked text file's line count and
its committed bytes, and the committed bytes of each path an enforcer `reads`); it may
emit only its own rule id, else the comparison raises `ValueError`.
An enforcer may also declare `fix`, which the cleanup command runs and the
never-rise check never calls.

A `Snapshot` also carries `files` (path to blob oid for every regular text file,
mode 100644 or 100755, an empty one included; a symlink, a submodule and a
binary file are no file), the `root` of the repository and the `timeout` its
reads use. `read_files(snapshot, paths)` returns the committed bytes of those
paths, never the working tree's, through one `cat-file --batch`; it raises
`ValueError` for a snapshot built by hand or a path that is no file of it, and
`HistoryUnavailable` when the git read fails or answers something malformed.
`judge` turns `HistoryUnavailable` from an enforcer into no verdict (`None`),
like every other failed git read. An enforcer that cannot judge for a reason of
its own raises `EnforcerFailed(enforcer, reason)`; `compare` and `judge` let it
propagate, so such an enforcer is never a pass and never a verdict.

The comparison, per enforcer in the order given. A count rule (the default)
compares the project total: it rises when the branch has more violations than
the base, so a rename or a move that keeps the count passes and a rule at zero
rises from zero. `Rise.new` names the violations the branch added, the
multiset difference of `(path, line)` keys, branch minus base, in branch order.
A per-file rule (`per_file=True`) compares each branch violation with the
violation of the same file on the base, matched through git renames
(`diff-tree -M`): it rises for a violation whose matched base path has no
violation of that rule, or one whose measure is smaller: a violation's `measure`
when it carries one, else its `line`. A rename git pairs carries the source's
violation to the target unless the enforcer has a `carries` function and it
refuses the pair's bytes (old, new); a refused target is judged as if the base
held no violation for it. With `exempts_carried`, a rename the enforcer carries
never rises, whatever its measure: a move that only adds bytes the rule does not
judge (a header, a pointer line) cannot turn the rule red. An enforcer's
`carries_from`, when set, names the source paths a rename may be carried from:
a rename from any other path is judged as a new file, as no move of a file the
rule never judged can be a migration. A move git does not pair is a new file. A
per-file rule whose violation paths name no file (`follows_renames=False`)
matches each branch violation with the base violation of the same path only, so
a file git moves onto such a path carries, exempts and charges nothing.

A reporting enforcer (`reports=True`) never fails the comparison: a rise of its rule is a
`Finding` (rule, path, line, base measure, branch measure; `Finding.text()` is `<rule>
<path>:<line> <base>-><branch>`) on `Verdict.findings`, and not a `Rise`. A per-file rule's
base measure is the matched base violation's measure; when the base holds none it is the
enforcer's optional `size(snapshot, path, kind)` of the matched base path and the violation's
kind, else 0, so a file that crosses its line reads 1490->1530 and not 0->1530. A count rule's are the base and branch
counts. `compare_all` returns `(rises, findings)`; `compare` returns the rises alone.
A reporting rule's base side is counted from all its violations before reasoned suppressions
and its branch side from those left after them, so removing a reasoned marker over an existing
measure is no growth, while adding one still hides the finding; a bare marker keeps gating. A
count rule's reporting count rises when the branch holds more violations, suppressed or not,
than the base, so a suppressed violation the branch carries never hides one it adds. When
that count rises, its findings are the branch violations no base violation
reaches through the renames and the `line_changes` hunks (`compare_all`'s `changes`, empty for a
pure caller), by the matching `added_suppressions` uses, so a violation that only moved because
lines above it were added or removed is never reported.
A violation may carry a `kind`, a second measure of one file: a per-file rule compares a
violation with the base violation of the same path and kind, so two measures of one file
never collide. An enforcer with `reports_kinds` reports the violations of those kinds
and gates the rest; a finding's base for a kind other than `""` is the base violation's
measure, else 0.

A `Verdict` also lists the blob paths the head adds over the base (`added`, a
rename target included), the renames git pairs (`renamed`, new path to old
path) and each pair's committed bytes (`rename_blobs`, base bytes of the source
and head bytes of the target).

Suppressions (#1459). A suppression marker (`agent_tools.delivery.rule_ids`) is read
from every text file at a revision into `Snapshot.suppressions`, in path then line
order. `counted(enforcer, snapshot)` is the count both sides of the comparison use,
returned as `(findings left, marker violations)`: a finding is dropped when a reasoned
marker naming the enforcer's rule sits on its `(path, line)`, and each marker that is
bare (no reason) and names the rule, or names no rule and sits on one of the rule's
findings, is one violation of the rule at the marker's own line. A marker naming
another rule, or none and off a finding, counts nothing. The count of a rule is the sum
of both lists, so deleting a reason, or adding a bare marker, rises. A per-file rule
compares the findings left as before and the marker violations as a count, so a bare
marker on a held finding rises though the finding itself held. A bare marker naming a rule
no enforcer holds is no finding's marker but still a violation of that rule: `compare` counts
each such rule as a count rule of its own, so adding one rises.

`Verdict.suppressions` lists each reasoned suppression the branch adds, by
`added_suppressions`: those of the branch not matched, as a multiset of `(rule, path,
line, reason)`, by a reasoned suppression of the base carried to the branch. A base
suppression is carried by `line_changes`, the hunks of `git diff-tree -M -U0` from base to
head: its path follows the git renames, and its line moves by the net lines the hunks above
it add or remove, or, inside a hunk that replaces as many lines as it removes, to the same
place in the replacement. One inside a hunk is also held for that hunk: a branch suppression
inside the same hunk with its rule and reason, however its line moved, is the base's. So the
one listed is the one the branch added, wherever it sits. It lists and never fails: a listed
suppression raises no count. `Suppression.text()` is `<rule> <path>:<line> <reason>` on one
line, path and reason escaped as below. `text(limit)` holds the line to `limit` characters
by bounding each field alone: the rule to `RULE_FIELD`, the path to `PATH_FIELD` keeping its
end, the reason to what remains, so no field costs another its place.

Output line, one per violation: `Violation.text()` is the rule id, one space,
the repository-relative path escaped, a colon and the 1-based line. The escape
doubles a backslash, writes a newline, carriage return and tab as `\\n`, `\\r`
and `\\t`, any other C0 character and DEL as `\\xNN`, a byte of the name that
is no UTF-8 (read back as a surrogate U+DC80 to U+DCFF) as the `\\xNN` of that
byte, and the Unicode line separators U+0085, U+2028 and U+2029 as `\\uNNNN`, so
a path never splits one violation across two physical lines and is always valid
UTF-8.

Every git child is read-only, never fetches and is bounded by the caller's
`timeout`: it drops the variables that select a repository other than the one
under `root` (`SELECTION_VARIABLES`), sets `GIT_NO_LAZY_FETCH=1` so a partial
clone with a missing blob is no verdict instead of a network fetch, passes
`--no-color` so forced colour changes no path, and runs only `rev-parse`,
`merge-base`, `ls-tree`, `cat-file` and `diff-tree`. An argument git cannot be
given (a NUL in a branch name) is a failed read, never an error. Every git child
runs in a process group of its own that is killed whole when the timeout
passes, so a child or a grandchild it started cannot hold a read past its bound;
the read then gives up its pipe without waiting for end of file. A SIGTERM to
the process while a child runs ends that group the same way before the exit. Git reads
`cat-file`'s object ids from an anonymous temporary file made in a temporary
directory outside the repository, chosen by inspection alone and never the
current directory (with no such directory the read fails), and its stderr is
discarded, so a read never fills a pipe in each direction.

A file is text or binary by its committed bytes alone: a NUL among its first
8,000 bytes makes it binary, as git decides it for `grep -I`, whatever a
`diff` or `binary` attribute says, so no attribute hides a file from an
enforcer.

`command_snapshot(command, repo_root, revision)` is the preamble the registered
never-rise commands share: it prints `<command>: <reason>` on stderr and returns
`None` for a relative root, a root that is not a directory, a root below the
repository's top level, or a revision it cannot resolve or read.
"""

import contextlib
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
from collections import Counter
from collections.abc import Callable, Hashable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import NamedTuple

from agent_tools.delivery import rule_ids

REMOTE = "origin"
REAP_SECONDS = 5.0
TEMPORARY_VARIABLES = ("TMPDIR", "TEMP", "TMP")
TEMPORARY_DIRECTORIES = ("/tmp", "/var/tmp", "/usr/tmp")
SELECTION_VARIABLES = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR")
TEXT_ESCAPES = {"\\": "\\\\", "\n": "\\n", "\r": "\\r", "\t": "\\t"}
UNICODE_LINE_SEPARATORS = ("\x85", " ", " ")
HEX = frozenset("0123456789abcdef")
RULE_FIELD = 16
PATH_FIELD = 80
LINE_FIELD = 12
ELLIPSIS = "..."


def escape_path(path: str) -> str:
    """Escape a path so one violation stays on one physical line."""
    pieces = []
    for character in path:
        escape = TEXT_ESCAPES.get(character)
        if escape is not None:
            pieces.append(escape)
        elif character < " " or character == "\x7f":
            pieces.append(f"\\x{ord(character):02x}")
        elif "\udc80" <= character <= "\udcff":
            pieces.append(f"\\x{ord(character) - 0xDC00:02x}")
        elif character in UNICODE_LINE_SEPARATORS:
            pieces.append(f"\\u{ord(character):04x}")
        else:
            pieces.append(character)
    return "".join(pieces)


class Violation(NamedTuple):
    rule: str
    path: str
    line: int
    measure: int | None = None
    kind: str = ""

    def magnitude(self) -> int:
        return self.line if self.measure is None else self.measure

    def text(self) -> str:
        return f"{self.rule} {escape_path(self.path)}:{self.line}"


class Suppression(NamedTuple):
    rule: str | None
    path: str
    line: int
    reason: str

    @property
    def reasoned(self) -> bool:
        return rule_ids.is_reasoned(self.rule, self.reason)

    def text(self, limit: int | None = None) -> str:
        rule, path, reason = str(self.rule), escape_path(self.path), escape_path(self.reason)
        if limit is None:
            return f"{rule} {path}:{self.line} {reason}"
        rule = rule[:RULE_FIELD]
        if len(path) > PATH_FIELD:
            path = ELLIPSIS + path[len(path) - PATH_FIELD + len(ELLIPSIS):]
        room = max(limit - len(rule) - len(path) - LINE_FIELD - 3, len(ELLIPSIS))
        if len(reason) > room:
            reason = reason[:room - len(ELLIPSIS)] + ELLIPSIS
        return f"{rule} {path}:{self.line} {reason}"


class Hunk(NamedTuple):
    """One `@@ -old_start,old_count +new_start,new_count @@` hunk of a zero-context diff."""
    old_start: int
    old_count: int
    new_start: int
    new_count: int


class Snapshot(NamedTuple):
    revision: str
    line_counts: Mapping[str, int]
    files: Mapping[str, str] = MappingProxyType({})
    root: Path | None = None
    timeout: float | None = None
    suppressions: tuple[Suppression, ...] = ()
    contents: Mapping[str, bytes] = MappingProxyType({})
    blobs: Mapping[str, bytes] = MappingProxyType({})
    paths: frozenset[str] = frozenset()


class Fix(NamedTuple):
    changed: Mapping[str, bytes]
    fixed: int


@dataclass(frozen=True)
class Enforcer:
    rule: str
    find: Callable[[Snapshot], list[Violation]]
    per_file: bool = False
    carries: Callable[[bytes, bytes], bool] | None = None
    exempts_carried: bool = False
    carries_from: Callable[[str], bool] | None = None
    reads: Callable[[str], bool] | None = None
    fix: Callable[[Snapshot, Sequence[str]], Fix] | None = None
    follows_renames: bool = True
    reports: bool = False
    size: Callable[[Snapshot, str, str], int] | None = None
    reports_kinds: frozenset[str] = frozenset()

    def reporting(self, violation: "Violation") -> bool:
        return self.reports or violation.kind in self.reports_kinds


class HistoryUnavailable(Exception):
    """A git read of committed history failed or answered something malformed."""


class EnforcerFailed(Exception):
    """An enforcer could not judge; the check fails closed instead of passing."""

    def __init__(self, enforcer: str, reason: str) -> None:
        super().__init__(f"{enforcer}: {reason}")
        self.enforcer = enforcer
        self.reason = reason


class Rise(NamedTuple):
    rule: str
    base_count: int
    branch_count: int
    new: tuple[Violation, ...]


class Finding(NamedTuple):
    """One rise of a reporting enforcer: a measure to read, never a failure."""
    rule: str
    path: str
    line: int
    base: int
    branch: int

    def text(self) -> str:
        return f"{self.rule} {escape_path(self.path)}:{self.line} {self.base}->{self.branch}"

    def log_line(self) -> str:
        return f"size finding {self.rule} {escape_path(self.path)} {self.base}->{self.branch}"


class Verdict(NamedTuple):
    merge_base: str
    head: str
    rises: tuple[Rise, ...]
    suppressions: tuple[Suppression, ...] = ()
    added: tuple[str, ...] = ()
    renamed: Mapping[str, str] = MappingProxyType({})
    rename_blobs: Mapping[str, tuple[bytes, bytes]] = MappingProxyType({})
    findings: tuple[Finding, ...] = ()


def _object_id_directory(root: Path) -> str | None:
    """The first writable temporary directory outside `root`, found by inspection alone."""
    top = Path(root).resolve()
    try:
        identity = os.stat(root)
    except OSError:
        identity = None
    candidates = [tempfile.tempdir] if tempfile.tempdir is not None else []
    candidates += [os.environ.get(name) for name in TEMPORARY_VARIABLES]
    candidates += TEMPORARY_DIRECTORIES
    for candidate in candidates:
        if not candidate:
            continue
        name = os.fsdecode(candidate)
        place = Path(name).resolve()
        if place == top or top in place.parents or _is_within(place, identity):
            continue
        if os.path.isdir(name) and os.access(name, os.W_OK | os.X_OK):
            return name
    return None


def _is_within(place: Path, identity: os.stat_result | None) -> bool:
    """True when `place` or one of its ancestors is the very directory `identity` describes,
    whatever the spelling of its name."""
    if identity is None:
        return False
    for ancestor in (place, *place.parents):
        try:
            if os.path.samestat(os.stat(ancestor), identity):
                return True
        except OSError:
            continue
    return False


def _git(root: Path, args: Sequence[str], timeout: float | None,
         stdin: bytes | None = None) -> bytes | None:
    """Run one read-only git child; its stdout, or None when it did not succeed."""
    env = {k: v for k, v in os.environ.items() if k not in SELECTION_VARIABLES}
    env["GIT_NO_LAZY_FETCH"] = "1"
    argv = ["git", "-C", str(root), *args]
    try:
        with contextlib.ExitStack() as stack:
            state = _end_on_sigterm(stack)
            try:
                source = subprocess.DEVNULL
                if stdin is not None:
                    directory = _object_id_directory(root)
                    if directory is None:
                        return None
                    source = stack.enter_context(tempfile.TemporaryFile(dir=directory))
                    source.write(stdin)
                    source.seek(0)
                child = subprocess.Popen(
                    argv, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    env=env, start_new_session=True)
            except (OSError, ValueError):
                if state["signalled"]:
                    raise SystemExit(128 + signal.SIGTERM)
                return None
            state["child"] = child
            stack.callback(child.stdout.close)
            try:
                if state["signalled"]:
                    raise SystemExit(128 + signal.SIGTERM)
                out, _ = child.communicate(timeout=timeout)
            except (subprocess.TimeoutExpired, OSError):
                _end_child(child)
                return None
            except BaseException:
                _end_child(child)
                raise
    except OSError:
        return None
    return out if child.returncode == 0 else None


def _end_on_sigterm(stack: contextlib.ExitStack) -> dict:
    """Make a SIGTERM raise `SystemExit` once a git child runs, so the caller's cleanup ends
    that child's group; a signal that arrives before the child exists is held until it does.

    The handler is installed on the main thread only and the previous one is put back when
    `stack` closes; a repeated signal while the exit unwinds is ignored."""
    state = {"child": None, "signalled": False}
    if threading.current_thread() is not threading.main_thread():
        return state

    def handler(signum, frame):
        if state["signalled"]:
            return
        state["signalled"] = True
        if state["child"] is not None:
            raise SystemExit(128 + signum)

    previous = signal.signal(signal.SIGTERM, handler)
    stack.callback(signal.signal, signal.SIGTERM,
                   previous if previous is not None else signal.SIG_DFL)
    return state


def _end_child(child: subprocess.Popen) -> None:
    """End a git child that is still running and wait a bounded time for it to go.

    The whole group is killed first; a group the system refuses is answered by
    killing the leader itself, and a leader that still does not go is left, never waited
    for without a bound."""
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except OSError:
        pass
    with contextlib.suppress(OSError):
        child.kill()
    child.stdout.close()
    try:
        child.wait(timeout=REAP_SECONDS)
    except subprocess.TimeoutExpired:
        pass


def _revision(output: bytes | None) -> str | None:
    text = output.decode("ascii", errors="replace").strip() if output is not None else ""
    return text if len(text) == 40 and set(text) <= HEX else None


def revisions(root: Path, integration_branch: str, timeout: float | None) -> tuple[str, str] | None:
    """The merge base and the head, both 40-hex, or None."""
    head = resolve_commit(root, "HEAD", timeout)
    if head is None:
        return None
    base = _revision(_git(
        root, ["merge-base", head, f"refs/remotes/{REMOTE}/{integration_branch}"], timeout))
    return (base, head) if base is not None else None


def resolve_commit(root: Path, revision: str, timeout: float | None) -> str | None:
    """The 40-hex commit a revision names, or None; reads no object from a remote."""
    return _revision(_git(root, ["rev-parse", "--verify", f"{revision}^{{commit}}"], timeout))


def in_subdirectory(root: Path, timeout: float | None) -> bool:
    """True when `root` is a directory below the top level of its repository."""
    prefix = _git(root, ["rev-parse", "--show-prefix"], timeout)
    return prefix is not None and prefix.strip() != b""


BINARY_PROBE_BYTES = 8000
REGULAR_MODES = frozenset({"100644", "100755"})


def _read_blobs(root: Path, oids: Sequence[str], timeout: float | None) -> list[bytes] | None:
    """The bytes of each blob, in order, from one `cat-file --batch`; None when malformed."""
    if not oids:
        return []
    out = _git(root, ["cat-file", "--batch"], timeout,
               stdin="".join(f"{oid}\n" for oid in oids).encode("ascii"))
    if out is None:
        return None
    contents: list[bytes] = []
    position = 0
    for oid in oids:
        end = out.find(b"\n", position)
        header = out[position:end].split(b" ") if end >= 0 else []
        if (len(header) != 3 or header[0].decode("ascii", "replace") != oid
                or header[1] != b"blob" or not header[2].isdigit()):
            return None
        start = end + 1
        size = int(header[2])
        if out[start + size:start + size + 1] != b"\n":
            return None
        contents.append(out[start:start + size])
        position = start + size + 1
    if position != len(out):
        return None
    return contents


def read_snapshot(root: Path, revision: str, timeout: float | None,
                  keep: Callable[[str], bool] | None = None) -> Snapshot | None:
    """Every path, every text file's line count and committed bytes, every regular text
    file and the kept blobs' bytes at a revision.

    Lines are counted as `git grep -c` counts them: the newline-terminated lines
    plus an unterminated last line, empty files not counted. A file with a NUL in
    its first `BINARY_PROBE_BYTES` bytes is binary and in none of `line_counts`,
    `contents` and `files`; a submodule is no file; a symlink is counted but is no
    regular file, so it is not in `files`. `paths` holds every blob's path and
    `blobs` the bytes of each blob `keep` accepts (every blob when `keep` is None),
    empty and binary ones included. A blob that cannot be read is no snapshot.
    """
    listing = _git(root, ["ls-tree", "-r", "-z", "--full-tree", revision], timeout)
    if listing is None:
        return None
    paths: dict[str, tuple[str, str]] = {}
    for entry in listing.split(b"\0"):
        if not entry:
            continue
        meta, _, name = entry.partition(b"\t")
        mode, kind, oid = meta.decode("ascii").split(" ")
        if kind == "blob":
            paths[os.fsdecode(name)] = (mode, oid)
    contents = _read_blobs(root, [oid for _, oid in paths.values()], timeout)
    if contents is None:
        return None
    counts: dict[str, int] = {}
    texts: dict[str, bytes] = {}
    files: dict[str, str] = {}
    blobs: dict[str, bytes] = {}
    found: list[Suppression] = []
    for (path, (mode, oid)), content in zip(paths.items(), contents):
        if keep is None or keep(path):
            blobs[path] = content
        if b"\0" in content[:BINARY_PROBE_BYTES]:
            continue
        if content:
            counts[path] = content.count(b"\n") + (0 if content.endswith(b"\n") else 1)
            texts[path] = content
            if rule_ids.SUPPRESS.encode() in content:
                found.extend(
                    Suppression(m.rule, path, m.line, m.reason)
                    for m in rule_ids.markers(content.decode("utf-8", errors="replace"),
                                              rule_ids.is_python(path)))
        if mode in REGULAR_MODES:
            files[path] = oid
    found.sort(key=lambda s: (s.path, s.line))
    return Snapshot(revision, counts, MappingProxyType(files), root, timeout, tuple(found),
                    MappingProxyType(texts), MappingProxyType(blobs), frozenset(paths))


def read_files(snapshot: Snapshot, paths: Sequence[str]) -> dict[str, bytes]:
    """The committed bytes of each path of a snapshot, never the working tree's."""
    if not paths:
        return {}
    if snapshot.root is None:
        raise ValueError("the snapshot was not read from a repository")
    missing = [path for path in paths if path not in snapshot.files]
    if missing:
        raise ValueError(f"not a regular text file of the snapshot: {missing[0]}")
    contents = _read_blobs(
        snapshot.root, [snapshot.files[path] for path in paths], snapshot.timeout)
    if contents is None:
        raise HistoryUnavailable()
    return dict(zip(paths, contents))


def command_snapshot(command: str, repo_root: str, revision: str) -> Snapshot | None:
    """The snapshot a never-rise command judges, or None after one stderr line `<command>: <reason>`."""
    root = Path(repo_root)
    if not root.is_absolute():
        reason = f"--repo-root must be absolute: {root}"
    elif not root.is_dir():
        reason = f"not a directory: {root}"
    elif in_subdirectory(root, timeout=None):
        reason = f"--repo-root is not the repository top level: {root}"
    else:
        sha = resolve_commit(root, revision, timeout=None)
        snapshot = read_snapshot(root, sha, timeout=None) if sha else None
        if snapshot is not None:
            return snapshot
        reason = f"cannot read {revision} in {root}"
    print(f"{command}: {reason}", file=sys.stderr)
    return None


def renames(root: Path, base: str, head: str, timeout: float | None) -> dict[str, str] | None:
    """Each path git pairs as a rename from base to head, new path to old path."""
    out = _git(root, ["diff-tree", "--no-color", "-r", "-z", "-M", "--diff-filter=R",
                      "--name-status", base, head], timeout)
    if out is None:
        return None
    tokens = [os.fsdecode(token) for token in out.split(b"\0") if token]
    return {tokens[i + 2]: tokens[i + 1] for i in range(0, len(tokens) - 2, 3)}


HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
QUOTED_ESCAPES = {"a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11, "\\": 92, '"': 34}


def _unquote(name: bytes) -> bytes:
    """A path as git writes it in a diff header: C-quoted when it holds a special character."""
    if not (len(name) >= 2 and name.startswith(b'"') and name.endswith(b'"')):
        return name
    body, out, i = name[1:-1], bytearray(), 0
    while i < len(body):
        if body[i] == 92 and i + 1 < len(body):
            octal = re.match(rb"[0-7]{1,3}", body[i + 1:])
            if octal:
                out.append(int(octal[0], 8) & 255)
                i += 1 + len(octal[0])
                continue
            out.append(QUOTED_ESCAPES.get(chr(body[i + 1]), body[i + 1]))
            i += 2
        else:
            out.append(body[i])
            i += 1
    return bytes(out)


def line_changes(root: Path, base: str, head: str,
                 timeout: float | None) -> dict[str, tuple[Hunk, ...]] | None:
    """The zero-context hunks from base to head, keyed by the path they leave at head."""
    out = _git(root, ["-c", "core.quotepath=off", "diff-tree", "--no-color", "-r", "-M", "-p",
                      "-U0", "--src-prefix=a/", "--dst-prefix=b/", base, head], timeout)
    if out is None:
        return None
    changes: dict[str, list[Hunk]] = {}
    path: str | None = None
    in_hunks = False
    for raw in out.split(b"\n"):
        # A hunk body line starts with ' ', '+', '-' or '\\', so only a header starts `diff --git `
        # or `@@`; the `---` and `+++` file headers are read before a section's first hunk only,
        # for an added line that reads `++ x` is printed `+++ x` inside a hunk.
        if raw.startswith(b"diff --git "):
            path, in_hunks = None, False
        elif not in_hunks and raw.startswith(b"+++ "):
            name = _unquote(raw[4:].rstrip(b"\t"))
            path = os.fsdecode(name[2:]) if name.startswith(b"b/") else None
        elif raw.startswith(b"@@"):
            in_hunks = True
            match = HUNK_HEADER.match(raw.decode("ascii", errors="replace"))
            if match and path is not None:
                old_start, old_count, new_start, new_count = (
                    int(g) if g is not None else 1 for g in match.groups())
                changes.setdefault(path, []).append(
                    Hunk(old_start, old_count, new_start, new_count))
    return {name: tuple(hunks) for name, hunks in changes.items()}


def carried(line: int, hunks: Sequence[Hunk]) -> tuple[int | None, int | None]:
    """A base line as `(line it is at on the branch, index of the hunk that replaced it)`.

    The first is None when a hunk replaced the line and removed a different number of lines than
    it adds; the second is None when no hunk replaced it.
    """
    offset = 0
    for number, hunk in enumerate(hunks):
        if line <= (hunk.old_start if hunk.old_count == 0 else hunk.old_start - 1):
            break
        if hunk.old_count and line < hunk.old_start + hunk.old_count:
            same = hunk.old_count == hunk.new_count
            return (hunk.new_start + (line - hunk.old_start) if same else None), number
        offset += hunk.new_count - hunk.old_count
    return line + offset, None


def holding(line: int, hunks: Sequence[Hunk]) -> int | None:
    """The index of the hunk whose added lines hold a branch line, else None."""
    for number, hunk in enumerate(hunks):
        if hunk.new_count and hunk.new_start <= line < hunk.new_start + hunk.new_count:
            return number
    return None


def violations(enforcer: Enforcer, snapshot: Snapshot) -> list[Violation]:
    found = enforcer.find(snapshot)
    for violation in found:
        if violation.rule != enforcer.rule:
            raise ValueError(
                f"enforcer {enforcer.rule} emitted a violation of rule {violation.rule}")
    return found


def _carried_source(enforcer: Enforcer, base: Snapshot, branch: Snapshot,
                    renamed: Mapping[str, str], path: str) -> str | None:
    """The source a rename to `path` carries violations from, or None when it carries none."""
    source = renamed.get(path)
    if source is None or (enforcer.carries_from is not None
                          and not enforcer.carries_from(source)):
        return None
    if enforcer.carries is not None and not enforcer.carries(
            base.blobs.get(source, b""), branch.blobs.get(path, b"")):
        return None
    return source


def _base_measure(enforcer: Enforcer, base: Snapshot, branch: Snapshot,
                  renamed: Mapping[str, str], base_measure: Mapping[tuple[str, str], int],
                  violation: Violation) -> int:
    if violation.path not in renamed:
        return base_measure.get((violation.path, violation.kind), 0)
    source = _carried_source(enforcer, base, branch, renamed, violation.path)
    return 0 if source is None else base_measure.get((source, violation.kind), 0)


def _judged(enforcer: Enforcer, snapshot: Snapshot
            ) -> tuple[list[Violation], list[Violation], list[Violation]]:
    """Every violation, the findings left after reasoned suppressions, and the bare markers'."""
    found = violations(enforcer, snapshot)
    suppressed = {(s.path, s.line) for s in snapshot.suppressions
                  if s.reasoned and s.rule == enforcer.rule}
    on_finding = {(v.path, v.line) for v in found}
    kept = [v for v in found if (v.path, v.line) not in suppressed]
    marked = [Violation(enforcer.rule, s.path, s.line) for s in snapshot.suppressions
              if not s.reasoned and (s.rule == enforcer.rule
                                     or (s.rule is None and (s.path, s.line) in on_finding))]
    return found, kept, marked


def counted(enforcer: Enforcer, snapshot: Snapshot) -> tuple[list[Violation], list[Violation]]:
    """The findings left after reasoned suppressions, and the violations of bare markers."""
    return _judged(enforcer, snapshot)[1:]


def _added(after: Sequence[Violation], before: Sequence[Violation]) -> list[Violation]:
    """The multiset difference of `(path, line)` keys, `after` minus `before`, in `after` order."""
    remaining = Counter((v.path, v.line) for v in before)
    new = []
    for violation in after:
        key = (violation.path, violation.line)
        if remaining[key] > 0:
            remaining[key] -= 1
        else:
            new.append(violation)
    return new


def _bare(snapshot: Snapshot, rule: str) -> list[Violation]:
    """The bare markers naming `rule`, each a violation of it at its own line."""
    return [Violation(rule, s.path, s.line) for s in snapshot.suppressions
            if s.rule == rule and not s.reasoned]


def _per_file_base(enforcer: Enforcer, base: Snapshot, renamed: Mapping[str, str],
                   kept_before: Sequence[Violation], violation: Violation) -> int:
    """The base measure a finding starts from: the matched base violation's of the same
    kind, else the enforcer's `size` of the matched base path and that kind, else 0."""
    matched = renamed.get(violation.path, violation.path)
    for earlier in kept_before:
        if earlier.path == matched and earlier.kind == violation.kind:
            return earlier.magnitude()
    if enforcer.size is not None:
        return enforcer.size(base, matched, violation.kind)
    return 0


def compare_all(base: Snapshot, branch: Snapshot, renamed: Mapping[str, str],
                enforcers: Sequence[Enforcer],
                changes: Mapping[str, Sequence[Hunk]] = MappingProxyType({})
                ) -> tuple[tuple[Rise, ...], tuple[Finding, ...]]:
    """The rules whose branch violations rose over the base, and the findings of the
    reporting enforcers' rises, which are not rises; pure.

    A finding carries the rule, the file, the line, the base measure and the branch
    measure. A per-file rule's base measure is the matched base violation's measure, or
    the enforcer's `size` of the matched base path when the base holds no violation for
    it; a count rule's are the base and branch counts. A reporting rule's base is counted
    from all its violations, reasoned suppressions not applied, and its branch from those
    left after them; a bare marker still gates. A count rule's findings are the branch
    violations no base violation reaches through `renamed` and the `changes` hunks.
    """
    rises = []
    found = []
    for enforcer in enforcers:
        every_before, kept_before, marked_before = _judged(enforcer, base)
        every_after, kept_after, marked_after = _judged(enforcer, branch)
        gating: list[Violation] = []
        reported: list[Violation] = []
        trend: dict[Violation, tuple[int, int]] = {}
        before_view = [v for v in every_before if enforcer.reporting(v)] + [
            v for v in kept_before if not enforcer.reporting(v)]
        if enforcer.per_file:
            base_measure = {(v.path, v.kind): v.magnitude() for v in before_view}
            moved = renamed if enforcer.follows_renames else MappingProxyType({})
            new = [v for v in kept_after
                   if not (enforcer.exempts_carried
                           and _carried_source(enforcer, base, branch, moved, v.path) is not None)
                   and _base_measure(enforcer, base, branch, moved, base_measure, v)
                   < v.magnitude()]
            reported = [v for v in new if enforcer.reporting(v)]
            trend = {v: (_per_file_base(enforcer, base, moved, before_view, v), v.magnitude())
                     for v in reported}
            gating = [v for v in new if not enforcer.reporting(v)]
            if len(marked_after) > len(marked_before):
                gating += _added(marked_after, marked_before)
        else:
            sized_before = [v for v in every_before if enforcer.reporting(v)]
            sized_after = [v for v in kept_after if enforcer.reporting(v)]
            if sum(1 for v in every_after if enforcer.reporting(v)) > len(sized_before):
                reported = [sized_after[number] for number in _unmatched(
                    [(v.path, v.line, v.kind) for v in sized_before],
                    [(v.path, v.line, v.kind) for v in sized_after], renamed, changes)]
                trend = {v: (len(sized_before), len(sized_after)) for v in reported}
            held_before = [v for v in kept_before if not enforcer.reporting(v)] + marked_before
            held_after = [v for v in kept_after if not enforcer.reporting(v)] + marked_after
            if len(held_after) > len(held_before):
                gating = _added(held_after, held_before)
        found.extend(Finding(v.rule, v.path, v.line, *trend[v]) for v in reported)
        if gating:
            before = len(kept_before) + len(marked_before)
            after = len(kept_after) + len(marked_after)
            if enforcer.reports or enforcer.reports_kinds:
                before = sum(1 for v in kept_before if not enforcer.reporting(v)) + len(marked_before)
                after = sum(1 for v in kept_after if not enforcer.reporting(v)) + len(marked_after)
            rises.append(Rise(enforcer.rule, before, after, tuple(gating)))
    held = {enforcer.rule for enforcer in enforcers}
    for rule in sorted({s.rule for snapshot in (base, branch) for s in snapshot.suppressions
                        if s.rule is not None and not s.reasoned} - held):
        before = _bare(base, rule)
        after = _bare(branch, rule)
        if len(after) > len(before):
            rises.append(Rise(rule, len(before), len(after), tuple(_added(after, before))))
    return tuple(rises), tuple(found)


def compare(base: Snapshot, branch: Snapshot, renamed: Mapping[str, str],
            enforcers: Sequence[Enforcer]) -> tuple[Rise, ...]:
    """The rules whose branch violations rose and gate; the reporting rules' findings are
    in `compare_all`; pure."""
    return compare_all(base, branch, renamed, enforcers)[0]


def _unmatched(before: Sequence[tuple[str, int, Hashable]],
               after: Sequence[tuple[str, int, Hashable]], renamed: Mapping[str, str],
               changes: Mapping[str, Sequence[Hunk]]) -> list[int]:
    """The indexes of the `after` items no `before` item reaches, in `after` order; pure.

    An item is `(path, line, tag)`. A `before` item is carried to its path through `renamed`
    and its line through the `changes` hunks of that path. An `after` item equal to one carried
    over (path, line, tag) is the base's; of the rest, one inside a hunk that replaced a
    `before` item of the same tag is the base's too, as many as the hunk replaced. Every other
    item is unmatched. Suppressions and count violations are matched by this one rule.
    """
    moved = {old: new for new, old in renamed.items()}
    at_line: dict[tuple, list[int]] = {}
    in_hunk: dict[tuple, list[int]] = {}
    for number, (old_path, old_line, tag) in enumerate(before):
        path = moved.get(old_path, old_path)
        line, hunk = carried(old_line, changes.get(path, ()))
        if line is not None:
            at_line.setdefault((tag, path, line), []).append(number)
        if hunk is not None:
            in_hunk.setdefault((tag, path, hunk), []).append(number)
    spent: set[int] = set()

    def take(index: Mapping[tuple, Sequence[int]], key: tuple) -> bool:
        for number in index.get(key, ()):
            if number not in spent:
                spent.add(number)
                return True
        return False

    rest = [number for number, (path, line, tag) in enumerate(after)
            if not take(at_line, (tag, path, line))]
    unmatched = []
    for number in rest:
        path, line, tag = after[number]
        hunk = holding(line, changes.get(path, ()))
        if hunk is None or not take(in_hunk, (tag, path, hunk)):
            unmatched.append(number)
    return unmatched


def added_suppressions(base: Snapshot, branch: Snapshot, renamed: Mapping[str, str],
                       changes: Mapping[str, Sequence[Hunk]]) -> tuple[Suppression, ...]:
    """The reasoned suppressions the branch adds, those the base does not carry over; pure.

    A base suppression is carried to its path through `renamed` and its line through the
    `changes` hunks of that path. A branch suppression equal to one carried over (rule, path,
    line, reason) is the base's; of the rest, one inside a hunk that replaced a base
    suppression of the same rule and reason is the base's too, as many as the hunk replaced.
    Every other is added.
    """
    held = [s for s in base.suppressions if s.reasoned]
    ordered = [s for s in sorted(branch.suppressions, key=lambda s: (s.path, s.line))
               if s.reasoned]
    unmatched = _unmatched([(s.path, s.line, (s.rule, s.reason)) for s in held],
                           [(s.path, s.line, (s.rule, s.reason)) for s in ordered],
                           renamed, changes)
    return tuple(ordered[number] for number in unmatched)


def judge(root: Path, integration_branch: str, enforcers: Sequence[Enforcer],
          timeout: float | None) -> Verdict | None:
    """Compare the head with the merge base; None when any git read fails."""
    pair = revisions(root, integration_branch, timeout)
    if pair is None:
        return None
    base, head = pair
    def keep(path: str) -> bool:
        return any(e.reads is not None and e.reads(path) for e in enforcers)

    base_snapshot = read_snapshot(root, base, timeout, keep)
    branch_snapshot = read_snapshot(root, head, timeout, keep)
    renamed = renames(root, base, head, timeout)
    changes = line_changes(root, base, head, timeout)
    if base_snapshot is None or branch_snapshot is None or renamed is None or changes is None:
        return None
    added = tuple(sorted(branch_snapshot.paths - base_snapshot.paths))
    rename_blobs = {new: (base_snapshot.blobs.get(old, b""), branch_snapshot.blobs.get(new, b""))
                    for new, old in renamed.items()}
    try:
        rises, findings = compare_all(
            base_snapshot, branch_snapshot, renamed, enforcers, changes)
    except HistoryUnavailable:
        return None
    return Verdict(
        base, head, rises,
        added_suppressions(base_snapshot, branch_snapshot, renamed, changes),
        added, renamed, rename_blobs, findings)
