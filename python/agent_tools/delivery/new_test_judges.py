"""The meta-tests that judge a new test file (issue 2159).

`NEW_TEST_JUDGES` is the path of the one list, `new_test_judges.json`, a JSON list of suite members
(`tests/test_suite_tiers.py`, which asks a new test file for a tier, and `tests/test_suite_runner_split.py`, which
reads `suite_timings.json`). A branch that adds a test file runs them: `touched_tests --new-test-judges PATH` selects them
for verification. A future judge joins by adding one entry to the list.

`parse(parser, path)` reads a list file and is a usage error (`parser.error`) when it cannot be read or is not a
non-empty JSON list of non-empty strings. `added_files(root, base)` lists the paths `git diff --diff-filter=A
<base>...HEAD` adds. A test file is an added `.py` path that is a suite member or is named `test_*.py`, the rule
`touched_cases` reads too (`adds_test_file`). `judges(added, members, listed)` is the listed judges that are
members, in member order, when a test file is added, else none.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import subprocess
from collections.abc import Iterable, Sequence
from pathlib import Path

NEW_TEST_JUDGES = "python/agent_tools/delivery/new_test_judges.json"


def parse(parser: argparse.ArgumentParser, path: str) -> list[str]:
    """The judges a `--new-test-judges` file lists; a usage error when it cannot be read or has another shape."""
    try:
        listed = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        parser.error(f"--new-test-judges {path!r}: {error}")
    if (not isinstance(listed, list) or not listed
            or not all(isinstance(entry, str) and entry for entry in listed)):
        parser.error(f"--new-test-judges {path!r}: expected a non-empty JSON list of paths")
    return list(listed)


def added_files(root: Path, base: str, *, moved: bool = False) -> list[str]:
    """The paths `git diff --diff-filter=A` adds in `<base>...HEAD` (`HEAD...<base>` when `moved`), NUL-delimited."""
    span = f"HEAD...{base}" if moved else f"{base}...HEAD"
    result = subprocess.run(
        ["git", "-C", str(root), "diff", "--no-renames", "--diff-filter=A", "--name-only", "-z", span],
        capture_output=True)
    if result.returncode != 0:
        raise OSError(result.stderr.decode("utf-8", errors="replace").rstrip("\n"))
    return [name.decode("utf-8", errors="surrogateescape") for name in result.stdout.split(b"\0") if name]


def adds_test_file(added: Iterable[str], members: Iterable[str]) -> bool:
    members = set(members)
    return any(path.endswith(".py") and (fnmatch.fnmatchcase(Path(path).name, "test_*.py") or path in members)
               for path in added)


def judges(added: Iterable[str], members: Sequence[str], listed: Iterable[str]) -> list[str]:
    """The listed judges that are suite members, in member order, when `added` holds a test file."""
    if not adds_test_file(added, members):
        return []
    wanted = set(listed)
    return [member for member in members if member in wanted]
