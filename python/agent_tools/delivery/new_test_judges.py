"""The meta-tests that judge a new test file (issue 2159).

`NEW_TEST_JUDGES` is the path of the one list, `new_test_judges.json`, a JSON list of suite members
(`tests/test_suite_tiers.py`, which asks a new test file for a tier). A branch that adds a test file runs them: `touched_tests --new-test-judges PATH` selects them
for verification. A future judge joins by adding one entry to the list.

`parse(parser, path)` reads a list file and is a usage error (`parser.error`) when it cannot be read or is not a
non-empty JSON list of non-empty strings. `added_files(root, base)` lists the paths `git diff --diff-filter=A
<base>...HEAD` adds. A test file is what the tier gate (`tests/test_suite_tiers.py`) calls one: a suite member, a
file a nightly recipe runs (`nightly_files`), or a path named like a test (`TEST_NAME_PATTERNS`) outside a fixture
directory, whatever its extension (`adds_test_file`); both selectors read that one rule. `judges(added, members,
listed, nightly)` is the listed judges that are members, in member order, when a test file is added, else none.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import shlex
import subprocess
from collections.abc import Iterable, Sequence
from pathlib import Path

NEW_TEST_JUDGES = "python/agent_tools/delivery/new_test_judges.json"
# The tier gate's candidate rules (`tests/test_suite_tiers.py`); the gate and the fixtures import this one list.
NIGHTLY_RECIPES = ("evals", "console-screenshots", "engine-cut-sweep", "dotnet-analyzer-probe",
                   "agent-installed-skill-tests", "agent-activated-skill-tests",
                   "legacy-daemon-tests", "retired-console-browser-tests")
TEST_NAME_PATTERNS = ("test_*.py", "*_test.py", "test_*.sh", "test-*.sh", "*-test.sh", "*_test.sh")
FIXTURE_PREFIX = "home/common/agent-skills/evals/fixture-repo/"
MODULE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
PYTHON_WORD = re.compile(r"^python[0-9.]*$")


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


def nightly_files(justfile_text: str) -> set[str]:
    """The `.py` and `.sh` words, and the `python -m` modules as paths, of the nightly recipes' command lines."""
    found: set[str] = set()
    lines = justfile_text.splitlines()
    for name in NIGHTLY_RECIPES:
        header = re.compile(r"^" + re.escape(name) + r"(?:\s[^:]*)?:")
        start = next((i for i, line in enumerate(lines) if header.match(line)), None)
        for line in [] if start is None else lines[start + 1:]:
            if not line.startswith("  "):
                break
            try:
                words = shlex.split(line.rstrip().removesuffix("\\"), comments=True)
            except ValueError:
                words = line.split()
            for index, word in enumerate(words):
                if (word == "-m" and 0 < index < len(words) - 1 and PYTHON_WORD.match(words[index - 1].rsplit("/", 1)[-1])
                        and MODULE_NAME.match(words[index + 1])):
                    found.add(words[index + 1].replace(".", "/") + ".py")
                if word.removeprefix("./").endswith((".py", ".sh")):
                    found.add(word.removeprefix("./"))
    return found


def added_since(root: Path, base: str) -> list[str]:
    """The paths `git diff --diff-filter=A <base>` adds to the working tree (tracked paths only), NUL-delimited."""
    result = subprocess.run(["git", "-C", str(root), "diff", "--no-renames", "--diff-filter=A", "--name-only", "-z",
                             base], capture_output=True)
    if result.returncode != 0:
        raise OSError(result.stderr.decode("utf-8", errors="replace").rstrip("\n"))
    return [name.decode("utf-8", errors="surrogateescape") for name in result.stdout.split(b"\0") if name]


def adds_test_file(added: Iterable[str], members: Iterable[str], nightly: Iterable[str] = ()) -> bool:
    """Whether `added` holds a test file by the tier gate's rules: a member, a nightly file or a test-named path."""
    members, nightly = set(members), set(nightly)
    for path in added:
        if path in members or path in nightly:
            return True
        parts = path.split("/")
        if "fixtures" in parts[:-1] or path.startswith(FIXTURE_PREFIX):
            continue
        if any(fnmatch.fnmatchcase(parts[-1], pattern) for pattern in TEST_NAME_PATTERNS):
            return True
    return False


def judges(added: Iterable[str], members: Sequence[str], listed: Iterable[str],
           nightly: Iterable[str] = ()) -> list[str]:
    """The listed judges that are suite members, in member order, when `added` holds a test file."""
    if not adds_test_file(added, members, nightly):
        return []
    wanted = set(listed)
    return [member for member in members if member in wanted]
