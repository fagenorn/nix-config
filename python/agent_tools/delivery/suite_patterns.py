"""Find the suite's members by pattern from a tree (issue 2078).

A library with no command. A member entry of the suite's runner line is a path, a
pattern or an exception:

- a path names that file and no other; an entry that is itself the path of a file in the tree
  names that file and no other, whatever characters it has, so a selected `tests/test_a[1].py`
  is not read as a pattern;
- a pattern has a `*`, `?` or `[` in its last segment only (`tests/test_*.py`) and names
  every file directly in that directory whose name matches (`fnmatch`, case-sensitive),
  sorted by path, so a new test file is a member with no edit to the entry;
- an exception is `!` before a path or a pattern, and removes every file it names from the
  entries, wherever the exception stands among them.

Entries are in order, a file is listed once, at its first entry. A pattern naming no file adds
none. A `!` entry names the few files that are no member: the ones that need a built system,
and any file that is no suite member.

The tree is read through a listing, a function of a directory that returns the repository
relative paths of the files directly in it: `directory_listing` for a working directory and
`path_listing` for a path list such as a git tree's.
"""

import fnmatch
import os
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path, PurePosixPath

WILDCARDS = "*?["
EXCEPTION = "!"

Listing = Callable[[str], Iterable[str]]


def entry_text(entry: str) -> str:
    """The entry as the shell reads it: one pair of single quotes around it removed."""
    if len(entry) >= 2 and entry[0] == entry[-1] == "'":
        return entry[1:-1]
    return entry


def is_pattern(path: str) -> bool:
    return any(char in path for char in WILDCARDS)


def directory_listing(root: Path) -> Listing:
    """The files directly in a directory of the working tree at `root`; a missing one has none, an unreadable one raises."""
    def listing(directory: str) -> list[str]:
        try:
            names = sorted(os.listdir(root / directory))
        except (FileNotFoundError, NotADirectoryError):
            return []
        return [f"{directory}/{name}" if directory else name
                for name in names if (root / directory / name).is_file()]
    return listing


def path_listing(paths: Iterable[str]) -> Listing:
    """The paths of `paths` directly in a directory."""
    parents: dict[str, list[str]] = {}
    for path in paths:
        parent = PurePosixPath(path).parent.as_posix()
        parents.setdefault("" if parent == "." else parent, []).append(path)

    def listing(directory: str) -> list[str]:
        return parents.get(directory, [])
    return listing


def named(entry: str, listing: Listing) -> list[str]:
    """The files one entry's path or pattern names, sorted."""
    directory, _, pattern = entry.rpartition("/")
    if not is_pattern(entry) or entry in listing(directory):
        return [entry]
    if is_pattern(directory):
        raise ValueError(f"{entry}: a wildcard is allowed in the last segment only")
    return sorted(path for path in listing(directory)
                  if fnmatch.fnmatchcase(path.rpartition("/")[2], pattern))


def expand(entries: Sequence[str], listing: Listing) -> list[str]:
    """The files the entries name, in entry order, without a file an exception names."""
    kept = [entry_text(entry) for entry in entries]
    removed = {path for entry in kept if entry.startswith(EXCEPTION)
               for path in named(entry.removeprefix(EXCEPTION), listing)}
    found: list[str] = []
    for entry in kept:
        if entry.startswith(EXCEPTION):
            continue
        found.extend(path for path in named(entry, listing) if path not in removed and path not in found)
    return found
