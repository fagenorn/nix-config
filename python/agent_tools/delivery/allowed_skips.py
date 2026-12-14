"""The committed list of skipped tests a run allows, and the judge that holds a run to it (issue 2586).

`allowed_skips.json` is a strict JSON list of `{"reason", "where", "count"}` objects, each `local` or `both` one with a
`host` too, and nothing else; an entry may leave `count` out, and then no number of skips for it is refused (issue 2831:
the browser tests that skip for want of playwright, whose number changes with every browser test a branch adds).
`reason` is the text of a skipped test's reason, with a final `*` standing for any trailing text (so one entry covers a
reason that ends in an error or a recipe); `where` is `online` (CI), `local` or `both`; `count`, when given, is how many
tests may skip for it in one whole-suite run at that place, a whole number above 0; `host`
is the short host name (`host_name()`) the local count was measured on, required on a `local` or `both` entry and
refused on an `online` one, so every host keeps its own local counts (issue 2602). Two entries never share a reason and
place (online, or local on one host), and no entry names `NO_REASON`: a skip with no reason is never allowed. `parse`
also holds each entry to two rules, each applying only to entries that share a place:

- a `*` only ends a reason, so it stands for a trailing detail and never for the subject a reason names (a variable's
  name, a missing tool); an entry for each subject is spelled out, not covered by a wildcard;
- an entry an earlier entry that shares a place already matches could never be reached, because a reason is judged by
  the first entry that matches it, so it is refused (the later reason's `*` read as literal text); a count for the
  later entry's own reason belongs in an entry the earlier one does not cover, one entry for each reason and place.

`judge(skips, allowed, place, host)` takes the rows of a skip table (`{reason, count, members}`, the suite runner's
and the timing join's) and returns one line for each breach, empty when the run fits:

- `<reason>: not allowed at <place>` for a reason no entry for this place matches;
- `<entry reason>: <n> skipped, <m> allowed` for the tests matched by one entry that are more than its count;
- `<no reason printed>: <n> skipped with no reason` for tests skipped with an empty reason, or whose reason the
  runner never saw printed.

A reason is judged by the first entry for this place (and, locally, this host) that matches it, in file order. A local
run on a host no entry names is unmeasured: `judge` returns only the no-reason breaches for it, and `to_commit(skips,
allowed, host)` lists the entries to commit for that host, one `{reason, where: local, host, count}` for each reason,
reusing the pattern of an existing local or both entry that matches a reason (the counts of the reasons it covers
summed, and no `count` at all when that entry holds none) and otherwise the exact reason. `host_name()` is `socket.gethostname()` cut at its first dot, the justfile's
`hostname`.

`unemitted(allowed, root)` is the check that the list holds only reasons a test emits (issue 2598): it returns
`<reason>: no test file emits this reason` for each entry that no string of a test file can produce. A test file is a
`.py` file with a `tests` directory in its path under `root` (hidden and `fixtures` directories are left out). A string
it can produce is a string constant, or an f-string that spells out at least `MIN_LITERAL` letters and digits and whose
substituted parts stand for any text, except a part that is a name bound once at module level to a string constant,
which stands for that text (so `f"{ENV} is unset"` with `ENV = "WIDGET_HOME"` says `WIDGET_HOME is unset`). An entry is met by a string when either one, with its `*` or substituted parts
read as `x`, matches the other. The match is an upper bound, not a proof the skip runs.
"""

import ast
import json
import os
import re
import socket
import warnings
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

NO_REASON = "<no reason printed>"
PLACES = ("online", "local")
WHERES = (*PLACES, "both")
PLACE_ENV = "SUITE_RUNNER_SKIP_PLACE"
DEFAULT_PLACE = "local"
COMMITTED = Path(__file__).with_name("allowed_skips.json")
KEYS = frozenset({"reason", "where", "count"})
HOST_KEY = "host"
COUNT_KEY = "count"
REPO_ROOT = Path(__file__).resolve().parents[3]
MIN_LITERAL = 8  # letters an f-string must spell out to count: `f"{a}: {b}"` could say anything


class AllowedSkipsError(ValueError):
    """The list, or the place a run is judged for, is unusable; the message says why."""


@dataclass(frozen=True)
class Allowance:
    reason: str
    where: str
    count: int | None  # None: any number of skips is allowed
    host: str | None = None

    def matches(self, reason: str) -> bool:
        return re.fullmatch(".*".join(re.escape(part) for part in self.reason.split("*")), reason, re.DOTALL) is not None

    def applies_at(self, place: str, host: str | None) -> bool:
        """Whether the entry judges a run at `place`: online, or local on the host the entry was measured on."""
        return self.where in (place, "both") and (place == "online" or self.host == host)

    def shares_place(self, where: str, host: str | None) -> bool:
        """Whether an entry for `where` and `host` would judge a run this entry also judges."""
        online = self.where in ("online", "both") and where in ("online", "both")
        local = self.where != "online" and where != "online" and self.host == host
        return online or local


def host_name() -> str:
    """The short host name: `socket.gethostname()` up to its first dot, as the justfile's `hostname` prints it."""
    return socket.gethostname().split(".")[0]


def parse(text: str) -> list[Allowance]:
    """The entries of a list's text; anything but the strict shape raises `AllowedSkipsError`."""
    try:
        rows = json.loads(text)
    except ValueError as error:
        raise AllowedSkipsError(f"not valid JSON: {error}") from None
    if not isinstance(rows, list):
        raise AllowedSkipsError("not a JSON list")
    entries: list[Allowance] = []
    for index, row in enumerate(rows):
        if not (isinstance(row, dict) and KEYS - {COUNT_KEY} <= set(row) <= KEYS | {HOST_KEY}):
            raise AllowedSkipsError(f"entry {index} is not an object with exactly reason, where and count "
                                    "(the count may be left out), and a host only on a local or both entry")
        reason, where, count, host = row["reason"], row["where"], row.get(COUNT_KEY), row.get(HOST_KEY)
        if not (isinstance(reason, str) and reason.strip() and reason == " ".join(reason.split())):
            raise AllowedSkipsError(f"entry {index}: reason is not a non-empty text on one line with single spaces")
        if reason == NO_REASON:
            raise AllowedSkipsError(f"entry {index}: a skip with no reason is never allowed")
        if where not in WHERES:
            raise AllowedSkipsError(f"entry {index}: where is not one of {', '.join(WHERES)}")
        if COUNT_KEY in row and not (isinstance(count, int) and not isinstance(count, bool) and count > 0):
            raise AllowedSkipsError(f"entry {index}: count is not a whole number above 0")
        if where == "online":
            if HOST_KEY in row:
                raise AllowedSkipsError(f"entry {index}: an online entry has no host")
        elif not (isinstance(host, str) and host and host == "".join(host.split())):
            raise AllowedSkipsError(f"entry {index}: a {where} entry needs a host, a name without spaces")
        if "*" in reason[:-1] or reason == "*":
            raise AllowedSkipsError(f"entry {index}: a * may only end a reason, after the text it follows")
        shared = [known for known in entries if known.shares_place(where, host)]
        if any(known.reason == reason for known in shared):
            raise AllowedSkipsError(f"entry {index}: {reason!r} is listed twice for one place")
        if any(known.matches(reason) for known in shared):
            raise AllowedSkipsError(f"entry {index}: {reason!r} is never reached, an earlier entry for one place "
                                    "already matches it")
        entries.append(Allowance(reason, where, count, host))
    return entries


def load(path: Path = COMMITTED) -> list[Allowance]:
    """The committed list, read afresh; a missing or malformed file raises `AllowedSkipsError`, never an empty list."""
    try:
        return parse(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise AllowedSkipsError(f"{path}: cannot read the allowed skips: {error}") from None
    except AllowedSkipsError as error:
        raise AllowedSkipsError(f"{path}: {error}") from None


def place_from(environ: Mapping[str, str]) -> str:
    """The place a run is judged for: `SUITE_RUNNER_SKIP_PLACE` when set and non-empty, else local."""
    place = environ.get(PLACE_ENV) or DEFAULT_PLACE
    if place not in PLACES:
        raise AllowedSkipsError(f"{PLACE_ENV} is {place!r}, not one of {', '.join(PLACES)}")
    return place


def measured(allowed: Iterable[Allowance], place: str, host: str | None) -> bool:
    """Whether a run at `place` on `host` has counts to be held to: always online, locally when an entry names `host`."""
    return place == "online" or (host is not None and any(entry.host == host for entry in allowed))


def notes(skips: Iterable[Mapping], allowed: Iterable[Allowance], place: str, host: str) -> list[str]:
    """The lines a judged run says before its breaches: the host it was judged on and, when a local run's host has no
    entries, that it is unmeasured with the `skip to commit` entries (as JSON) that would measure it."""
    allowed = list(allowed)
    lines = [f"skip judged on {host}"]
    if not measured(allowed, place, host):
        lines.append(f"skip unmeasured on {host}")
        lines.extend(f"skip to commit: {json.dumps(entry)}" for entry in to_commit(skips, allowed, host))
    return lines


def judge(skips: Iterable[Mapping], allowed: Iterable[Allowance], place: str, host: str | None) -> list[str]:
    """One line for each breach of `allowed` at `place` (on `host`, locally) by the rows of a skip table.

    A local run on a host no entry names is unmeasured: only its skips with no reason are breaches."""
    allowed = list(allowed)
    counted = measured(allowed, place, host)
    here = [entry for entry in allowed if entry.applies_at(place, host)]
    used: dict[Allowance, int] = {}
    lines = []
    for row in skips:
        reason, count = row["reason"], row["count"]
        if reason == NO_REASON:
            lines.append(f"{NO_REASON}: {count} skipped with no reason")
            continue
        if not counted:
            continue
        entry = next((entry for entry in here if entry.matches(reason)), None)
        if entry is None:
            lines.append(f"{reason}: not allowed at {place}")
        else:
            used[entry] = used.get(entry, 0) + count
    lines.extend(f"{entry.reason}: {count} skipped, {entry.count} allowed"
                 for entry, count in used.items() if entry.count is not None and count > entry.count)
    return lines


def to_commit(skips: Iterable[Mapping], allowed: Iterable[Allowance], host: str) -> list[dict]:
    """The entries to commit for `host` from the rows of a skip table: one `{reason, where, host, count}` for each reason (no `count` for one an uncapped entry covers).

    A reason an existing local or both entry matches is committed under that entry's pattern, with the counts of every
    reason the pattern covers summed; any other reason is committed as it is, or, when `parse` would refuse its text (a
    `*` before the end, a doubled or edge space, a line break), as the text up to that point followed by `*`. A skip with
    no reason, and a reason with nothing before such a point, has no entry."""
    patterns = [entry for entry in allowed if entry.where != "online"]
    counts: dict[str, int] = {}
    uncapped: set[str] = set()
    for row in skips:
        reason = row["reason"]
        if reason != NO_REASON:
            covering = next((entry for entry in patterns if entry.matches(reason)), None)
            pattern = covering.reason if covering else _acceptable(reason)
            if pattern is not None:
                counts[pattern] = counts.get(pattern, 0) + row["count"]
                if covering is not None and covering.count is None:
                    uncapped.add(pattern)
    return [{"reason": reason, "where": "local", "host": host, **({} if reason in uncapped else {"count": count})}
            for reason, count in counts.items()]


def _acceptable(reason: str) -> str | None:
    """`reason`, or the entry `parse` accepts that covers it: its text up to the first fault, then `*`; None for none."""
    for index, char in enumerate(reason):
        if (char == "*" and index < len(reason) - 1) or (char.isspace() and (
                char != " " or index == 0 or reason[index - 1] == " ")):
            reason = reason[:index] + "*"
            break
    else:
        if reason.endswith(" "):
            reason += "*"
    return None if reason in ("", "*") else reason


def _test_files(root: Path) -> Iterable[Path]:
    for directory, names, files in os.walk(root):
        names[:] = [name for name in names if not name.startswith(".") and name != "fixtures"]
        if "tests" in Path(directory).relative_to(root).parts:
            yield from (Path(directory, name) for name in files if name.endswith(".py"))


def _strings(path: Path) -> set[tuple[str, ...]]:
    """The texts a file's strings can produce: each as the tuple of the literal parts around its substituted parts."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(path.read_bytes())
    except (OSError, SyntaxError, ValueError):
        return set()
    constants = _string_constants(tree)
    found: set[tuple[str, ...]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.add((node.value,))
        elif isinstance(node, ast.JoinedStr):
            parts = [""]
            for part in node.values:
                if isinstance(part, ast.Constant):
                    parts[-1] += part.value
                elif _is_constant_name(part, constants):
                    parts[-1] += constants[part.value.id]
                else:
                    parts.append("")
            if sum(char.isalnum() for char in "".join(parts)) >= MIN_LITERAL:
                found.add(tuple(parts))
    return found


def _string_constants(tree: ast.Module) -> dict[str, str]:
    """The names a module binds exactly once, at its top level, to a string constant, with their texts."""
    bound: dict[str, list[ast.AST | None]] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        for target in targets:
            for name in (found for found in ast.walk(target) if isinstance(found, ast.Name)):
                bound.setdefault(name.id, []).append(value if isinstance(target, ast.Name) else None)
    return {name: values[0].value for name, values in bound.items()
            if len(values) == 1 and isinstance(values[0], ast.Constant) and isinstance(values[0].value, str)}


def _is_constant_name(part: ast.AST, constants: Mapping[str, str]) -> bool:
    """Whether an f-string's substituted part is a bare name of a string constant, with no conversion or format."""
    return (isinstance(part, ast.FormattedValue) and part.conversion == -1 and part.format_spec is None
            and isinstance(part.value, ast.Name) and part.value.id in constants)


def unemitted(allowed: Iterable[Allowance], root: Path = REPO_ROOT) -> list[str]:
    """One line for each entry of `allowed` whose reason no string of a test file under `root` can produce."""
    texts: set[tuple[str, ...]] = set()
    for path in _test_files(root):
        texts |= _strings(path)
    pending = list(allowed)
    for parts in texts:
        if not pending:
            break
        pending = [entry for entry in pending if not _emits(parts, entry)]
    return [f"{entry.reason}: no test file emits this reason" for entry in pending]


def _emits(parts: tuple[str, ...], entry: Allowance) -> bool:
    """Whether a string spelled as `parts` (substituted text between them) and `entry` can say the same text."""
    if entry.matches("x".join(parts)):
        return True
    wanted = entry.reason.replace("*", "x")
    return len(parts) > 1 and re.fullmatch(".*".join(re.escape(part) for part in parts), wanted, re.DOTALL) is not None
