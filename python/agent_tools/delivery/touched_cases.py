"""The test cases a builder's own diff touches (issue 2131).

`cases(root, base)` reads `git diff -U0 --no-renames <base>` in `root` (the working tree against
the base, so an uncommitted edit counts) and the untracked files, and returns the suite runner
targets of the test files that changed, in file then line order, without duplicates.

A changed file is a test file when it is a `.py` member of the `agent-workflow-tests` recipe of
`<root>/justfile` (none when there is no such recipe), or a `.py` named `test_*.py`. Its base
and working texts are parsed with `ast`, and each changed line range of either side maps, line
by line, to the narrowest enclosing item of that side's module-level classes:

- a line inside a `test*` method gives `<file>::<Class>.<method>`;
- any other line inside a class gives `<file>::<Class>`, a decorator of the class or of a
  method belonging to the item it decorates, and a blank line between a class's methods none;
- a line outside every class gives nothing.

A target is kept only when its class or method exists in the working text, so a method present
only on the base side gives nothing, and a class target absorbs the method targets of its own
class. A file that does not parse on either side gives nothing. A file that is new, or
untracked, is read as changed in every line.
"""

from __future__ import annotations

import ast
import re
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

from agent_tools.delivery.suite_runner import suite_members

HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
DIFF = ("-c", "core.quotepath=off", "diff", "-U0", "--no-renames", "--no-color", "--no-ext-diff")


class Item(NamedTuple):
    name: str
    first: int
    last: int
    is_test: bool


class Ranges(NamedTuple):
    base: list[range]
    work: list[range]


def _git(root: Path, *argv: str) -> str:
    return subprocess.run(["git", "-C", str(root), *argv], capture_output=True, text=True,
                          check=True).stdout


def changed_ranges(root: Path, base: str) -> dict[str, Ranges]:
    """The changed line ranges of each path in `git diff -U0 <base>`, base side and working side."""
    diff = _git(root, *DIFF, base)
    found: dict[str, Ranges] = {}
    current: Ranges | None = None
    old_path = ""
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            current = None
        elif line.startswith("--- "):
            old_path = line[4:].removeprefix("a/")
        elif line.startswith("+++ "):
            path = line[4:].removeprefix("b/")
            current = found.setdefault(old_path if path == "/dev/null" else path, Ranges([], []))
        elif current is not None and (hunk := HUNK.match(line)):
            old_start, old_count, new_start, new_count = hunk.groups()
            current.base.append(range(int(old_start), int(old_start) + int(old_count or 1)))
            current.work.append(range(int(new_start), int(new_start) + int(new_count or 1)))
    return found


def is_test_file(path: str, members: Iterable[str]) -> bool:
    return path.endswith(".py") and (Path(path).name.startswith("test_") or path in members)


def suite_member_paths(root: Path, paths: list[str]) -> list[str]:
    try:
        return suite_members((root / "justfile").read_text(encoding="utf-8"), paths)
    except (OSError, ValueError):
        return []


def items(text: str) -> list[Item] | None:
    """The module-level classes of `text` and their methods, with decorators, or None when it does not parse."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    found: list[Item] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        found.append(Item(node.name, _first(node), node.end_lineno or node.lineno, False))
        for member in node.body:
            if isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef):
                found.append(Item(f"{node.name}.{member.name}", _first(member),
                                  member.end_lineno or member.lineno, member.name.startswith("test")))
    return found


def _first(node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    return min([node.lineno, *(decorator.lineno for decorator in node.decorator_list)])


def line_target(found: list[Item], lines: list[str], number: int) -> str | None:
    """The class or test method name that line `number` (1-based) belongs to, None for none."""
    enclosing = [item for item in found if item.first <= number <= item.last]
    method = next((item for item in enclosing if "." in item.name), None)
    owner = next((item for item in enclosing if "." not in item.name), None)
    if owner is None:
        return None
    if method is not None:
        return method.name if method.is_test else owner.name
    blank = number > len(lines) or not lines[number - 1].strip()
    return None if blank else owner.name


def mapped(found: list[Item], text: str, ranges: list[range]) -> set[str]:
    lines = text.splitlines()
    names = (line_target(found, lines, number) for span in ranges for number in span)
    return {name for name in names if name is not None}


def file_targets(base_text: str, work_text: str, ranges: Ranges) -> list[str]:
    """The class and method names of one file that its changed ranges touch, in working-text line order."""
    base_items, work_items = items(base_text), items(work_text)
    if base_items is None or work_items is None:
        return []
    existing = {item.name: item for item in work_items}
    names = (mapped(work_items, work_text, ranges.work)
             | mapped(base_items, base_text, ranges.base)) & existing.keys()
    classes = {name for name in names if "." not in name}
    kept = [name for name in names if "." not in name or name.split(".")[0] not in classes]
    return sorted(kept, key=lambda name: existing[name].first)


def cases(root: Path, base: str) -> list[str]:
    """The suite runner targets, `<file>::<Class>.<method>` or `<file>::<Class>`, of the changed test files."""
    ranges = changed_ranges(root, base)
    for path in _git(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0"):
        if path and path not in ranges:
            ranges[path] = Ranges([], [range(1, 1 + len((root / path).read_text(encoding="utf-8").splitlines()))])
    members = suite_member_paths(root, sorted(ranges))
    targets: list[str] = []
    for path in sorted(ranges):
        if not is_test_file(path, members) or not (root / path).is_file():
            continue
        try:
            base_text = _git(root, "show", f"{base}:{path}")
        except subprocess.CalledProcessError:
            base_text = ""
        work_text = (root / path).read_text(encoding="utf-8")
        targets.extend(f"{path}::{name}" for name in file_targets(base_text, work_text, ranges[path]))
    return targets
