"""The committed list of skipped tests a run allows, and the judge that holds a run to it (issue 2586).

`allowed_skips.json` is a strict JSON list of `{"reason", "where", "count"}` objects and nothing else. `reason` is
the text of a skipped test's reason, with a final `*` standing for any trailing text (so one entry covers a reason that
ends in an error or a recipe); `where` is `online` (CI), `local` or `both`; `count` is how many tests may skip for it in one whole-suite
run at that place, a whole number above 0. Two entries never share a reason and place, and no entry names
`NO_REASON`: a skip with no reason is never allowed. `parse` also holds each entry to two rules:

- a `*` only ends a reason, so it stands for a trailing detail and never for the subject a reason names (a variable's
  name, a missing tool); an entry for each subject is spelled out, not covered by a wildcard;
- an entry an earlier entry that shares a place already matches could never be reached, because a reason is judged by
  the first entry that matches it, so it is refused (the later reason's `*` read as literal text); a count for the
  later entry's own reason belongs in an entry the earlier one does not cover, one entry for each reason and place.

`judge(skips, allowed, place)` takes the rows of a skip table (`{reason, count, members}`, the suite runner's
and the timing join's) and returns one line for each breach, empty when the run fits:

- `<reason>: not allowed at <place>` for a reason no entry for this place matches;
- `<entry reason>: <n> skipped, <m> allowed` for the tests matched by one entry that are more than its count;
- `<no reason printed>: <n> skipped with no reason` for tests skipped with an empty reason, or whose reason the
  runner never saw printed.

A reason is judged by the first entry for this place that matches it, in file order.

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
REPO_ROOT = Path(__file__).resolve().parents[3]
MIN_LITERAL = 8  # letters an f-string must spell out to count: `f"{a}: {b}"` could say anything


class AllowedSkipsError(ValueError):
    """The list, or the place a run is judged for, is unusable; the message says why."""


@dataclass(frozen=True)
class Allowance:
    reason: str
    where: str
    count: int

    def matches(self, reason: str) -> bool:
        return re.fullmatch(".*".join(re.escape(part) for part in self.reason.split("*")), reason, re.DOTALL) is not None

    def applies_at(self, place: str) -> bool:
        return self.where in (place, "both")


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
        if not (isinstance(row, dict) and set(row) == KEYS):
            raise AllowedSkipsError(f"entry {index} is not an object with exactly reason, where and count")
        reason, where, count = row["reason"], row["where"], row["count"]
        if not (isinstance(reason, str) and reason.strip() and reason == " ".join(reason.split())):
            raise AllowedSkipsError(f"entry {index}: reason is not a non-empty text on one line with single spaces")
        if reason == NO_REASON:
            raise AllowedSkipsError(f"entry {index}: a skip with no reason is never allowed")
        if where not in WHERES:
            raise AllowedSkipsError(f"entry {index}: where is not one of {', '.join(WHERES)}")
        if not (isinstance(count, int) and not isinstance(count, bool) and count > 0):
            raise AllowedSkipsError(f"entry {index}: count is not a whole number above 0")
        if "*" in reason[:-1] or reason == "*":
            raise AllowedSkipsError(f"entry {index}: a * may only end a reason, after the text it follows")
        shared = [known for known in entries if known.where == where or "both" in (known.where, where)]
        if any(known.reason == reason for known in shared):
            raise AllowedSkipsError(f"entry {index}: {reason!r} is listed twice for one place")
        if any(known.matches(reason) for known in shared):
            raise AllowedSkipsError(f"entry {index}: {reason!r} is never reached, an earlier entry for one place "
                                    "already matches it")
        entries.append(Allowance(reason, where, count))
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


def judge(skips: Iterable[Mapping], allowed: Iterable[Allowance], place: str) -> list[str]:
    """One line for each breach of `allowed` at `place` by the rows of a skip table."""
    here = [entry for entry in allowed if entry.applies_at(place)]
    used: dict[Allowance, int] = {}
    lines = []
    for row in skips:
        reason, count = row["reason"], row["count"]
        if reason == NO_REASON:
            lines.append(f"{NO_REASON}: {count} skipped with no reason")
            continue
        entry = next((entry for entry in here if entry.matches(reason)), None)
        if entry is None:
            lines.append(f"{reason}: not allowed at {place}")
        else:
            used[entry] = used.get(entry, 0) + count
    lines.extend(f"{entry.reason}: {count} skipped, {entry.count} allowed"
                 for entry, count in used.items() if count > entry.count)
    return lines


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
