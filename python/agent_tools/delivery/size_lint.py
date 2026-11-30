"""The size enforcer: no source or test file is over 1,500 lines (rule B17, #1455).

A file is judged by its line count at a committed revision, counted as
`git grep -c` counts (`agent_tools.delivery.never_rise.read_snapshot`): the
newline-terminated lines plus an unterminated last line, binary files (a NUL in
the committed bytes, whatever a gitattribute says) and empty files not listed. A file is over the budget when it holds more than `BUDGET`
(1,500) lines; its violation is `Violation(RULE_ID, path, line_count)`, the line
being the file's last line, so a file that grows reports a larger line.

A source file is every tracked text file except documentation, data, lock files,
patches and licence files, named by `NON_SOURCE_SUFFIXES` (the lower-cased
extension) and `NON_SOURCE_NAMES` (the exact file name). A file with no
extension, an executable script or a sourced shell fragment, is therefore judged.

`ENFORCER` is a per-file reporting rule for the never-rise check: a file over the
budget that grows, or a file that crosses it, is a finding whose trend runs from the
file's line count on the merge base (`size`, of its kind) to its line count at the head. It fails
nothing; the finding is the review record. A console page of `CONSOLE_PAGES` whose gzip
bytes (`gzip.compress(bytes, 9)`) are over its cap is a second violation of the same
file, of kind `gzip` at line 1, its measure the gzip bytes, so a page that grows past
its cap reports a trend in bytes beside its line count.

The command `size-lint --repo-root <absolute directory> [--revision <rev>]`
prints every over-budget file at the revision (default `HEAD`) that no reasoned
suppression marker of the rule covers, and one line for each bare marker of the rule
(`agent_tools.delivery.never_rise.counted`, #1459), one line each on stdout, `<rule> <path>:<line>` with the path escaped as
`agent_tools.delivery.never_rise.Violation.text` defines. It exits 1 when it
printed any and 0 when none. It exits 2 with `size-lint: <reason>` on stderr for
a relative or missing root, a root below the repository's top level, an
unresolvable revision or a failed git read.
"""

import argparse
import gzip
from collections.abc import Mapping
from pathlib import PurePosixPath
from types import MappingProxyType

from agent_tools.delivery import never_rise
from agent_tools.delivery.never_rise import Enforcer, Snapshot, Violation

COMMAND = "size-lint"
RULE_ID = "B17"
BUDGET = 1500
NON_SOURCE_SUFFIXES: frozenset[str] = frozenset({
    ".md", ".markdown", ".rst", ".txt", ".adoc", ".json", ".jsonl", ".yaml", ".yml", ".toml",
    ".csv", ".tsv", ".xml", ".svg", ".lock", ".sum", ".patch", ".diff"})
NON_SOURCE_NAMES: frozenset[str] = frozenset({"LICENSE", "COPYING", "NOTICE", "AUTHORS", "CODEOWNERS"})


CONSOLE_PAGES: Mapping[str, int] = MappingProxyType({
    "python/agent_tools/console/page.html": 77824,
    "python/agent_tools/console/spend.html": 20480})
GZIP_KIND = "gzip"


def is_source(path: str) -> bool:
    pure = PurePosixPath(path)
    return pure.suffix.lower() not in NON_SOURCE_SUFFIXES and pure.name not in NON_SOURCE_NAMES


def find(snapshot: Snapshot) -> list[Violation]:
    found = [Violation(RULE_ID, path, count)
             for path, count in sorted(snapshot.line_counts.items())
             if is_source(path) and count > BUDGET]
    for path, cap in CONSOLE_PAGES.items():
        compressed = size(snapshot, path, GZIP_KIND)
        if compressed > cap:
            found.append(Violation(RULE_ID, path, 1, compressed, GZIP_KIND))
    return found


def size(snapshot: Snapshot, path: str, kind: str) -> int:
    """The line count of `path`, or for the `gzip` kind of a page its gzip bytes; 0 when absent."""
    if kind == GZIP_KIND:
        return len(gzip.compress(snapshot.contents[path], 9)) if path in snapshot.contents else 0
    return snapshot.line_counts.get(path, 0)


ENFORCER = Enforcer(RULE_ID, find, per_file=True, reports=True, size=size)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=COMMAND)
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--revision", default="HEAD")
    args = parser.parse_args(argv)
    snapshot = never_rise.command_snapshot(COMMAND, args.repo_root, args.revision)
    if snapshot is None:
        return 2
    kept, marked = never_rise.counted(ENFORCER, snapshot)
    found = sorted(kept + marked, key=lambda v: (v.path, v.line))
    for violation in found:
        print(violation.text())
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
