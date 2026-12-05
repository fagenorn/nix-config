"""The local suite: the `agent-workflow-tests` members that `test-touched` runs, less the online-only list (issue 2271).

`online_only.json` is a JSON list of `fnmatch` globs naming suite members that leave the local run. `just
test-touched` reads it through `touched_tests --online-only-file`, and `Agent Workflow Tests` in CI still runs every
member, so a listed member runs on every pull request. The list changes only through a committed edit.

`load_online_only(path)` reads that file as a strict JSON list of strings and raises `ValueError` for anything else.
`local_members(members, online_only)` is the members no entry matches (`fnmatch.fnmatchcase`).
`over_ceiling(timings, members, ceiling)` is the `(member, seconds)` pairs of `members` whose recorded time is strictly
above `ceiling`, slowest first; a member with no row is skipped. `CEILING_SECONDS` is the per-file ceiling, 60 s.
`recorded_total(timings, members)` is the sum of the recorded times of `members` (a member with no row adds nothing);
`TOTAL_SECONDS` is the ceiling of that sum, 3,000 s.
"""

import fnmatch
import json
from collections.abc import Mapping, Sequence
from pathlib import Path

CEILING_SECONDS = 60.0
TOTAL_SECONDS = 3000.0


def load_online_only(path: Path) -> list[str]:
    """The entries of the JSON list at `path`; `ValueError` when it is not valid JSON or not a list of strings."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"{path}: not valid JSON: {error}") from error
    if not isinstance(data, list) or not all(isinstance(entry, str) for entry in data):
        raise ValueError(f"{path}: must be a JSON list of strings")
    return data


def local_members(members: Sequence[str], online_only: Sequence[str]) -> list[str]:
    """`members` that no `online_only` entry matches with `fnmatchcase`, in order."""
    return [m for m in members if not any(fnmatch.fnmatchcase(m, entry) for entry in online_only)]


def over_ceiling(timings: Mapping[str, float], members: Sequence[str], ceiling: float) -> list[tuple[str, float]]:
    """The `(member, seconds)` pairs of `members` recorded strictly above `ceiling`, slowest first; no row, skipped."""
    over = [(m, timings[m]) for m in members if m in timings and timings[m] > ceiling]
    return sorted(over, key=lambda pair: pair[1], reverse=True)


def recorded_total(timings: Mapping[str, float], members: Sequence[str]) -> float:
    """The sum of the recorded seconds of `members`; a member with no row adds nothing."""
    return sum(timings[m] for m in members if m in timings)
