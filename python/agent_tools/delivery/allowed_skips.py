"""The committed list of skipped tests a run allows, and the judge that holds a run to it (issue 2586).

`allowed_skips.json` is a strict JSON list of `{"reason", "where", "count"}` objects and nothing else. `reason` is
the text of a skipped test's reason, with `*` standing for any text (so one entry covers a reason that embeds an
error); `where` is `online` (CI), `local` or `both`; `count` is how many tests may skip for it in one whole-suite
run at that place, a whole number above 0. Two entries never share a reason and place, and no entry names
`NO_REASON`: a skip with no reason is never allowed.

`judge(skips, allowed, place)` takes the rows of a skip table (`{reason, count, members}`, the suite runner's
and the timing join's) and returns one line for each breach, empty when the run fits:

- `<reason>: not allowed at <place>` for a reason no entry for this place matches;
- `<entry reason>: <n> skipped, <m> allowed` for the tests matched by one entry that are more than its count;
- `<no reason printed>: <n> skipped with no reason` for tests skipped with an empty reason, or whose reason the
  runner never saw printed.

A reason is judged by the first entry for this place that matches it, in file order.
"""

import json
import re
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
        if any(known.reason == reason and (known.where == where or "both" in (known.where, where))
               for known in entries):
            raise AllowedSkipsError(f"entry {index}: {reason!r} is listed twice for one place")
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
