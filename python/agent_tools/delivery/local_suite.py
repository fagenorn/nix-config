"""The local suite: the `agent-workflow-tests` members that `test-touched` runs, less the online-only list (issue 2271).

`online_only.json` is a JSON list of `fnmatch` globs naming suite members that leave the local run. `just
test-touched` reads it through `touched_tests --online-only-file`, and `Agent Workflow Tests` in CI still runs every
member, so a listed member runs on every pull request. The list changes only through a committed edit.

`load_online_only(path)` reads that file as a strict JSON list of strings and raises `ValueError` for anything else.
`local_members(members, online_only)` is the members no entry matches (`fnmatch.fnmatchcase`).
"""

import fnmatch
import json
from collections.abc import Sequence
from pathlib import Path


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
