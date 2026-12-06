"""The test cases a builder's diff touches (issue 2131).

`cases(root, base)` reads `git diff -U0 --no-renames <base>` in `root` (the working tree against
the base, so an uncommitted edit counts) and the untracked files, and returns the suite runner
targets of the test files that changed, in file then line order, without duplicates.

A changed file is a test file when it is a `.py` member of the `agent-workflow-tests` recipe of
`<root>/justfile` (none when there is no such recipe), or a `.py` named `test_*.py`. Its base
and working texts are parsed with `ast`, and each changed line range of either side maps, line
by line, to the narrowest enclosing item of that side's module-level classes:

- a line inside a `test*` method of a class that can be a case target (it holds a `test*` method, or
  has a base named `*TestCase` or a base that is such a class of the file) gives the case string
  `<file>::<Class>.<method>`;
- any other line inside such a class gives `<file>::<Class>`, a decorator of a method belonging to
  the method, and a blank line between a class's methods none;
- a method present only on the base side gives nothing, and a class target absorbs the method
  targets of its own class.

When the cases cannot be named the file is given whole, as one `{"target": <file>, "reason":
<text>}` entry that names the item and why, and it absorbs every case target of that file:

- a changed line outside every class: a module-level helper, constant or import, a fixture
  (`setUpModule`, `tearDownModule`, `part_finished`) or other module text;
- a change in a helper class, one that is no such case class (it would run no test);
- a change in a class that another class of the same file subclasses, a method of it included;
- a change to the decorator of a class;
- a file that is new at the base (added or untracked), read as changed in every line;
- a file that does not parse on either side, or cannot be read.

`cases` gives such a file whole. `proof_cases` reads a file whose only reasons are module-level statements or helper
classes by name, with `added_names` (issue 2232, ADR-delivery-039). `proof_selection` also marks each target that the
change neither adds nor edits (issue 2251, ADR-delivery-039): a test method whose own lines the change touches, or
an added one, is touched; so is the copy of an inherited test that the method resolution order reaches first, and
every case of a test class that is added or whose own lines outside every method (a class attribute, its header or
decorator) the change touches. An edit of a non-test method (`setUp`, a helper) edits no case.

Only the text of a test file is read: any other path, an untracked binary or a directory symlink included,
is used by its name alone. A changed path that is not a test file maps to the suite members that the `steps` entries of
`python/agent_tools/delivery/step_covers.json` select for it (`fnmatch`, members only, read through
`touched_tests.parse_cover_table`; no table, no lookup), each as a whole file with the reason `step <name> of
the step map names it for <path>`. A path that only the `catch_all` matches adds nothing: the checks step
runs it. A member that also has case targets or other reasons is one whole entry, its reasons joined.

New test judges: when the working tree adds a test file (one new at the base, added or untracked, of the kinds the
tier gate knows: `new_test_judges.adds_test_file`, not only a `.py` file), each judge that
`<root>/python/agent_tools/delivery/new_test_judges.json` lists (read through `new_test_judges.parse`; no list file,
no judges) and that is a suite member is a whole-file entry with the reason `judges the new test file <path>`, one
per new file. The same list is what `touched_tests --new-test-judges` reads, so `test-files --changed-since` brings
a builder the judges that verification will run.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import hashlib
import os
import re
import subprocess
from collections.abc import Collection, Iterable, Mapping
from pathlib import Path
from typing import NamedTuple, TypedDict

from agent_tools.delivery.added_names import MODULE_FIXTURES, added_members, added_names, reach
from agent_tools.delivery.new_test_judges import NEW_TEST_JUDGES, added_since, adds_test_file, judges, nightly_files
from agent_tools.delivery.new_test_judges import parse as parse_judges
from agent_tools.delivery.suite_runner import suite_members, test_classes
from agent_tools.delivery.touched_tests import parse_cover_table

HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
STEP_MAP = "python/agent_tools/delivery/step_covers.json"
DIFF = ("-c", "core.quotepath=off", "diff", "-U0", "--no-renames", "--no-color", "--no-ext-diff")


class WholeFile(TypedDict):
    target: str
    reason: str


Entry = str | WholeFile


class Item(NamedTuple):
    name: str
    first: int
    last: int
    is_test: bool
    decorators: range


class Side(NamedTuple):
    lines: list[str]
    items: list[Item]
    others: list[ast.stmt]
    subclassed: dict[str, str]


class Touch(NamedTuple):
    name: str | None
    owner: str | None
    reason: str | None
    narrowable: bool = False
    edited: str | None = None  # the test method or class whose own lines this line edits; a helper or fixture edits none


class Mapped(NamedTuple):
    names: list[str]
    reasons: list[str]
    narrowable: bool
    touched: tuple[str, ...] = ()
    edited: frozenset[str] | None = None


class Narrowable(NamedTuple):
    """A changed file that `added_names` or `added_members` may still narrow: its texts, the names its lines touch before a
    class that holds a touched name is dropped for its tests, and whether it is given whole for a module-level reason."""
    base_text: str
    work_text: str
    touched: tuple[str, ...]
    module: bool


class Selection(NamedTuple):
    entries: list[Entry]
    narrowable: dict[str, Narrowable]
    edited: dict[str, frozenset[str] | None]


class ProofSelection(NamedTuple):
    """The fail proof's targets, those of them the change neither adds nor edits, and the digest of each target's own
    text (`target_text`)."""
    targets: list[str]
    untouched: frozenset[str]
    texts: Mapping[str, str]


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


def suite_member_paths(root: Path, where: Path | list[str]) -> list[str]:
    try:
        return suite_members((root / "justfile").read_text(encoding="utf-8"), where)
    except (OSError, ValueError):
        return []


def _first(node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    return min([node.lineno, *(decorator.lineno for decorator in node.decorator_list)])


def _span(node: ast.stmt) -> range:
    return range(_first(node) if hasattr(node, "decorator_list") else node.lineno,
                 (node.end_lineno or node.lineno) + 1)


def _base_name(base: ast.expr) -> str:
    return base.id if isinstance(base, ast.Name) else base.attr if isinstance(base, ast.Attribute) else ""


def case_class_names(tree: ast.Module) -> set[str]:
    """The module-level classes that can be a case target: one holding a `test*` method, one with a base
    named `*TestCase`, and one with a base that is such a class of the module."""
    classes = [node for node in tree.body if isinstance(node, ast.ClassDef)]
    found = {node.name for node in classes
             if any(isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef) and member.name.startswith("test")
                    for member in node.body)
             or any(_base_name(base).endswith("TestCase") for base in node.bases)}
    while grown := {node.name for node in classes
                    if any(_base_name(base) in found for base in node.bases)} - found:
        found |= grown
    return found


def parse_side(text: str) -> Side | None:
    """The module-level classes of `text` with their methods, and its other module-level statements, or None when it does not parse."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    found: list[Item] = []
    subclassed: dict[str, str] = {}
    case_classes = case_class_names(tree)
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        decorators = [decorator.lineno for decorator in node.decorator_list]
        found.append(Item(node.name, _first(node), node.end_lineno or node.lineno,
                          node.name in case_classes, range(min(decorators), node.lineno) if decorators else range(0)))
        for base in node.bases:
            if isinstance(base, ast.Name):
                subclassed.setdefault(base.id, node.name)
        for member in node.body:
            if isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef):
                found.append(Item(f"{node.name}.{member.name}", _first(member),
                                  member.end_lineno or member.lineno, member.name.startswith("test"), range(0)))
    others = [node for node in tree.body if not isinstance(node, ast.ClassDef)]
    return Side(text.splitlines(), found, others, subclassed)


def module_item(node: ast.stmt) -> str:
    """What a module-level statement is, for a whole-file reason."""
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        kind = "fixture" if node.name in MODULE_FIXTURES else "helper"
        return f"module-level {kind} `{node.name}`"
    if isinstance(node, ast.Assign | ast.AnnAssign | ast.AugAssign):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        names = ", ".join(sorted(name.id for target in targets for name in ast.walk(target)
                                 if isinstance(name, ast.Name)))
        return f"module-level constant `{names}`" if names else f"module-level statement at line {node.lineno}"
    if isinstance(node, ast.Import | ast.ImportFrom):
        return "module-level import"
    return f"module-level statement at line {node.lineno}"


def touches(side: Side, ranges: list[range]) -> list[Touch]:
    """What each changed line of one side belongs to: a class or test method, or a reason for the whole file."""
    found: list[Touch] = []
    for span in ranges:
        for number in span:
            touch = line_touch(side, number)
            if touch is not None:
                found.append(touch)
    return found


def line_touch(side: Side, number: int) -> Touch | None:
    enclosing = [item for item in side.items if item.first <= number <= item.last]
    method = next((item for item in enclosing if "." in item.name), None)
    owner = next((item for item in enclosing if "." not in item.name), None)
    blank = number > len(side.lines) or not side.lines[number - 1].strip()
    if owner is None:
        node = next((node for node in side.others if number in _span(node)), None)
        if node is not None:
            return Touch(None, None, f"{module_item(node)} changed outside every class", True)
        return None if blank else Touch(None, None, f"module-level text at line {number} changed", True)
    if number in owner.decorators:
        return Touch(None, owner.name, f"decorator of class `{owner.name}` changed", edited=owner.name)
    if not owner.is_test and not blank:
        return Touch(None, owner.name, f"helper class `{owner.name}` changed, it holds no test", True)
    if method is not None:
        # a non-test method (`setUp`, a helper) names the class's cases but edits none of them
        return Touch(method.name if method.is_test else owner.name, owner.name, None,
                     edited=method.name if method.is_test else None)
    return None if blank else Touch(owner.name, owner.name, None, edited=owner.name)


def file_entries(base_text: str | None, work_text: str, ranges: Ranges) -> Mapped:
    """The case names of one file that its changed ranges touch, in working-text line order, the reasons
    its cases cannot be named (empty when they can), and whether every reason is a module-level statement or
    a helper class (`narrowable`: `added_names` may still name the cases)."""
    if base_text is None:
        return Mapped([], ["new test file"], False)
    base, work = parse_side(base_text), parse_side(work_text)
    unparsed = [f"does not parse on the {label} side" for label, side in (("base", base), ("working", work))
                if side is None]
    if base is None or work is None:
        return Mapped([], unparsed, False)
    subclassed = {**base.subclassed, **work.subclassed}
    existing = {item.name: item for item in work.items}
    reasons: list[str] = []
    narrowable: set[str] = set()
    names: set[str] = set()
    edited: set[str] = set()
    for touch in [*touches(work, ranges.work), *touches(base, ranges.base)]:
        reason = touch.reason
        narrow = touch.narrowable
        if touch.edited is not None:
            # a test method's own lines (`Class.method`) or a case class's own lines outside its methods (`Class`: a class
            # attribute, its header or decorator, an added class), kept when the next check makes the file whole
            edited.add(touch.edited)
        if (reason is None or reason.startswith("helper class")) and touch.owner in subclassed:
            reason = f"class `{touch.owner}` is subclassed by `{subclassed[touch.owner]}` in the same file"
            narrow = False
        if reason is None:
            names.add(touch.name)
        elif reason not in reasons:
            reasons.append(reason)
        if narrow and reason is not None:
            narrowable.add(reason)
    names &= existing.keys()
    touched = sorted(names, key=lambda name: existing[name].first)
    return Mapped(drop_covered(touched), reasons, bool(reasons) and all(reason in narrowable for reason in reasons),
                  tuple(touched), frozenset(edited & existing.keys()))


def drop_covered(names: Iterable[str]) -> list[str]:
    """`names` without the methods of a class that `names` holds whole."""
    names = list(names)
    classes = {name for name in names if "." not in name}
    return [name for name in names if "." not in name or name.split(".")[0] not in classes]


class _Refusing(argparse.ArgumentParser):
    def error(self, message: str):
        raise ValueError(message)


def step_members(root: Path, path: str, members: list[str]) -> list[tuple[str, str]]:
    """`(member, step name)` for each suite member that a `steps` entry of the step map selects for `path`."""
    table_path = root / STEP_MAP
    if not table_path.is_file():
        return []
    table = parse_cover_table(_Refusing(), str(table_path))
    return [(member, name) for name, group in table["steps"].items()
            if any(fnmatch.fnmatchcase(path, source) for source in group["sources"])
            for member in members if any(fnmatch.fnmatchcase(member, glob) for glob in group["members"])]


def cases(root: Path, base: str, only: Collection[str] | None = None) -> list[Entry]:
    """The suite runner targets of the changed paths: `<file>::<Class>.<method>` or `<file>::<Class>` for a
    case, `{"target": <file>, "reason": <text>}` for a whole file. With `only`, just the test files among those
    paths: every `.py` of them is a test file, and neither the step map nor the new test judges add a member."""
    return select_cases(root, base, only).entries


def select_cases(root: Path, base: str, only: Collection[str] | None = None) -> Selection:
    """`cases` and, for each file given whole only because of module-level statements or helper classes, its texts
    and line-based case names, from which `proof_cases` narrows it to the cases that reach an added name."""
    ranges = changed_ranges(root, base)
    if only is not None:
        ranges = {path: found for path, found in ranges.items() if path in only}
    untracked: set[str] = set()
    for path in _git(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0"):
        if path and path not in ranges and (only is None or path in only):
            ranges[path] = Ranges([], [])
            untracked.add(path)
    members = suite_member_paths(root, sorted(ranges))
    all_members = suite_member_paths(root, root)
    wholes: dict[str, list[str]] = {}
    found: dict[str, list[str]] = {}
    narrowable: dict[str, Narrowable] = {}
    edited: dict[str, frozenset[str] | None] = {}
    for path in sorted(ranges):
        if not (path.endswith(".py") if only is not None else is_test_file(path, members)):
            for member, name in ([] if only is not None else step_members(root, path, all_members)):
                reason = f"step {name} of the step map names it for {path}"
                if reason not in wholes.setdefault(member, []):
                    wholes[member].append(reason)
            continue
        if not (root / path).is_file():
            continue
        try:
            base_text = _git(root, "show", f"{base}:{path}")
        except subprocess.CalledProcessError:
            base_text = None
        try:
            work_text = (root / path).read_text(encoding="utf-8")
        except (OSError, ValueError) as error:
            wholes.setdefault(path, []).append(f"cannot be read: {error}")
            continue
        if path in untracked:
            ranges[path].work.append(range(1, 1 + len(work_text.splitlines())))
        mapped = file_entries(base_text, work_text, ranges[path])
        edited[path] = mapped.edited
        if mapped.reasons:
            wholes.setdefault(path, []).extend(mapped.reasons)
            if mapped.narrowable and base_text is not None:
                narrowable[path] = Narrowable(base_text, work_text, mapped.touched, True)
        else:
            found[path] = mapped.names
            if base_text is not None and any("." not in name for name in mapped.touched):
                narrowable[path] = Narrowable(base_text, work_text, mapped.touched, False)
    list_path = root / NEW_TEST_JUDGES
    new_files = sorted({*added_since(root, base), *untracked}) if list_path.is_file() and only is None else []
    listed = parse_judges(_Refusing(), str(list_path)) if new_files else []
    try:
        nightly = nightly_files((root / "justfile").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        nightly = set()
    for member in judges(new_files, all_members, listed, nightly):
        for path in (p for p in new_files if adds_test_file([p], all_members, nightly)):
            reason = f"judges the new test file {path}"
            if reason not in wholes.setdefault(member, []):
                wholes[member].append(reason)
    targets: list[Entry] = []
    for path in sorted({*wholes, *found}):
        if path in wholes:
            targets.append({"target": path, "reason": "; ".join(wholes[path])})
        else:
            targets.extend(f"{path}::{name}" for name in found[path])
    return Selection(targets, narrowable, edited)


def class_tests(tree: ast.Module) -> dict[str, list[str] | None]:
    """The test methods of each case class of `tree`, those of its bases of the module first; None for a class with a
    base that is neither a class of the module nor named `*TestCase` (its tests cannot be listed). A class that no
    `*TestCase` base reaches is no case: `unittest` collects none of its methods."""
    classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}

    def methods(name: str, seen: frozenset[str]) -> list[str] | None:
        found: list[str] = []
        for base in classes[name].bases:
            base_name = _base_name(base)
            if base_name in classes:
                inherited = [] if base_name in seen else methods(base_name, seen | {name})
                if inherited is None:
                    return None
                found += [method for method in inherited if method not in found]
            elif not base_name.endswith("TestCase") and base_name != "object":
                return None
        found += [member.name for member in classes[name].body
                  if isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef) and member.name.startswith("test")
                  and member.name not in found]
        return found

    def collected(name: str, seen: frozenset[str]) -> bool:
        return any(_base_name(base).endswith("TestCase")
                   or (_base_name(base) in classes and _base_name(base) not in seen
                       and collected(_base_name(base), seen | {name}))
                   for base in classes[name].bases)

    return {name: methods(name, frozenset()) for name in classes
            if name in case_class_names(tree) and (collected(name, frozenset()) or methods(name, frozenset()) is None)}


def stood_for(tree: ast.Module, tests: dict[str, list[str] | None]) -> dict[str, list[str]]:
    """The classes of `tree` that are never their own target (issue 2232, ADR-delivery-039), each with the in-file classes
    that stand for it: a class whose tests cannot be listed, that holds no test method of its own and that another class
    of the file subclasses. Run alone it would find no test; its subclasses run what it prepares, and the tests it
    inherits. The stand-ins are its subclasses, direct or not, that are not themselves stood for, in file order."""
    classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}
    children: dict[str, list[str]] = {name: [] for name in classes}
    for name, node in classes.items():
        for base in node.bases:
            if _base_name(base) in classes and _base_name(base) != name:
                children[_base_name(base)].append(name)
    dropped = {name for name, listed in tests.items() if listed is None and children.get(name)
               and not any(isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef) and member.name.startswith("test")
                           for member in classes[name].body)}

    def below(name: str, seen: frozenset[str]) -> list[str]:
        found: list[str] = []
        for child in children[name]:
            if child in seen:
                continue
            found += [child] if child not in dropped else below(child, seen | {name})
        return [item for item in found if item in tests]

    stands = {name: list(dict.fromkeys(below(name, frozenset({name})))) for name in dropped}
    return {name: found for name, found in stands.items() if found}


def line_measured(base_tree: ast.Module, work_tree: ast.Module) -> set[str]:
    """The classes that `cases` measures by line, `added_names` leaving them out: the case classes of both sides, a class
    that only one side has included, but never a class that is a case on one side alone."""
    base_cases, work_cases = class_tests(base_tree), class_tests(work_tree)
    base_classes = {node.name for node in base_tree.body if isinstance(node, ast.ClassDef)}
    work_classes = {node.name for node in work_tree.body if isinstance(node, ast.ClassDef)}
    return {name for name in {*base_cases, *work_cases}
            if (name in base_cases or name not in base_classes) and (name in work_cases or name not in work_classes)}


def narrowed(path: str, narrowable: Narrowable, tests: dict[str, list[str] | None]) -> list[str] | None:
    """The cases of a changed file read by name: its line-based case names, with each class that `added_members` finds only
    added members in (and whose tests can be listed) replaced by its tests that reach them, and, for a file given whole
    for module-level statements and helper classes, the tests that reach a name it adds. None when `added_names` gives a
    reason, and the file stays whole."""
    try:
        base_tree, work_tree = ast.parse(narrowable.base_text), ast.parse(narrowable.work_text)
    except SyntaxError:
        return None
    added: frozenset[str] = frozenset()
    if narrowable.module:
        found = added_names(narrowable.base_text, narrowable.work_text, line_measured(base_tree, work_tree))
        if isinstance(found, str):
            return None
        added = found
    base_cases = class_tests(base_tree)
    members: dict[str, frozenset[str]] = {}
    for owner in (name for name in narrowable.touched if "." not in name):
        found_members = added_members(narrowable.base_text, narrowable.work_text, owner)
        if not isinstance(found_members, str) and base_cases.get(owner) is not None and tests.get(owner) is not None:
            members[owner] = found_members
    kept = drop_covered(name for name in narrowable.touched if name not in members)
    return [f"{path}::{name}" for name in [*kept, *reach(narrowable.work_text, added, tests, members)]]


def proof_cases(root: Path, base: str, paths: Collection[str]) -> list[str]:
    """The suite runner targets that the fail proof (issue 2139) runs for the test `paths` (changed since `base` in the
    working tree), one per test case, so that each case has its own verdict and seconds: `<file>::<Class>.<method>`, or
    `<file>::<Class>` for a class whose tests cannot be listed, and a path that is not a `.py` file as it is.

    Only `paths` are read: no other changed path and no judge adds a target, so the same paths give the same targets
    in the working tree before and after the change's non-test part is removed. `cases` names what changed in a
    file; a class or a whole file is expanded to its test methods, a file that does not parse stays whole.

    A class of which only non-test members are added (a helper method, a class attribute) is read by name too: it is
    measured as its added or edited tests plus the tests that reach an added member through `self`, `cls`, `<Class>` or
    another member (`added_members`). An added member that `unittest.TestCase` names (`setUp` and the like) or a dunder,
    an edit or removal of a member of the base, an added member that a base of the class in the file defines or that the
    base text already reaches, and a class whose tests cannot be listed keep the whole class.

    A file that `cases` gives whole only for module-level statements, or for helper classes that hold no test, is read
    by name (issue 2232, ADR-delivery-039): when its changes only add names (an import alias, a constant, a def, a
    helper class), it is measured as its line-based cases plus the tests that reach an added name (`added_names`), and
    the file's other tests are not run. When a changed statement binds no name, a base name is edited, removed or
    rebound, a star import, `setUpModule`, a `global` or a name that the base text already loads is involved, or an
    added class is subclassed or decorated, the file is measured whole as before. A test that reaches an added name only
    dynamically (`getattr`, a `mock.patch` string, `importlib`) is not measured.

    A base class is never its own target when its tests cannot be listed (an imported base that is neither `*TestCase`
    nor `object`), it holds no test method of its own and another class of the file subclasses it: run alone it would
    find no test and end the run as not passing. Its in-file subclasses stand for it, listed or as class targets
    (`stood_for`), and still run the tests it inherits from a mixin. A base that the unittest loader lists (`suite_part
    --list`, read where the proof runs) collects a test from its imported base, which a subclass may override, so it is
    its own target as well; a listing that fails keeps the stand-ins alone. The file stays whole when such a class is
    touched.

    `proof_selection` gives the same targets and the ones the change neither adds nor edits."""
    return proof_selection(root, base, paths).targets


def in_file_mro(tree: ast.Module, owner: str) -> list[str] | None:
    """The C3 linearization of `owner` over the module-level classes of `tree`, as `type.mro()` orders it: a base that
    is not a module-level class of `tree` is left out. None when there is no consistent order, the bases cycle, or
    `owner` is no class of `tree`."""
    classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}

    def linearize(name: str, path: frozenset[str]) -> list[str] | None:
        if name in path:
            return None
        parents = [_base_name(base) for base in classes[name].bases if _base_name(base) in classes]
        sequences = [linearize(parent, path | {name}) for parent in parents]
        if any(sequence is None for sequence in sequences):
            return None
        pending = [sequence for sequence in [*sequences, parents] if sequence]
        merged = [name]
        while pending:
            head = next((sequence[0] for sequence in pending
                         if not any(sequence[0] in other[1:] for other in pending)), None)
            if head is None:
                return None
            merged.append(head)
            pending = [rest for sequence in pending if (rest := (sequence[1:] if sequence[0] == head else sequence))]
        return merged

    try:
        return linearize(owner, frozenset()) if owner in classes else None
    except RecursionError:
        return None


def defines(tree: ast.Module, owner: str, method: str) -> bool:
    return any(isinstance(node, ast.ClassDef) and node.name == owner
               and any(isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef) and member.name == method
                       for member in node.body) for node in tree.body)


def touched_target(tree: ast.Module, name: str, edited: frozenset[str]) -> bool:
    """Whether the case `name` (`Class.method` or `Class`) of the working `tree` is an added or edited test, given the
    test methods (`Class.method`) and the classes (`Class`) whose own lines the change touches, an added class
    included: a method is the copy the method resolution order of its class reaches first, or any case of a class of
    that order whose own lines changed, a class is any class of its order holding an edited method or edited itself. A
    class whose order cannot be read is touched."""
    owner, _, method = name.partition(".")
    order = in_file_mro(tree, owner)
    if order is None:
        return True
    if method:
        return (any(found in edited for found in order)
                or next((f"{found}.{method}" in edited for found in order if defines(tree, found, method)), False))
    return any(edit.partition(".")[0] in order for edit in edited)


def _first_line(node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    return min([node.lineno, *(decorator.lineno for decorator in node.decorator_list)])


def target_text(tree: ast.Module | None, source: bytes, name: str) -> str:
    """The sha256 digest (hex) of the text of the case `name` of a file whose bytes are `source` and whose parsed module is
    `tree` (None when it did not parse). A `Class.method` is the source of every class of `in_file_mro(tree, Class)` in
    order, each without its own test methods, then the copy of `method` that order reaches first, decorators included:
    a sibling test leaves it unchanged, while the method, an in-file parent's copy it inherits or a line of a class of the
    order outside its test methods changes it; the blank and comment-only lines between a class's members are left out of its piece, so
    adding, moving or removing a sibling test leaves it unchanged. A `Class` is the whole source of every class of that order. A name with no
    class (`""` for a whole file), a file that does not parse and a class or method the order cannot resolve give the
    digest of the whole file."""
    whole = hashlib.sha256(source).hexdigest()
    if tree is None:
        return whole
    try:
        text = source.decode("utf-8")
    except UnicodeDecodeError:
        return whole
    owner, _, method = name.partition(".")
    order = in_file_mro(tree, owner)
    if order is None:
        return whole
    lines = re.findall(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+", text)
    classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}

    def segment(node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef, cut: Collection[ast.AST] = (),
                gaps: bool = False) -> str:
        """The lines of `node` from its first decorator, without the lines of each node of `cut` and, with `gaps`, without the
        blank and comment-only lines between its members, which a sibling test added, removed or followed by a comment
        would otherwise move into or out of it (a comment after the last member lies outside the class until a sibling
        is appended after it)."""
        skipped = {number for gone in cut for number in range(_first_line(gone), gone.end_lineno + 1)}
        if gaps:
            held = {number for member in node.body for number in _span(member)}
            skipped |= {number for number, line in enumerate(lines, 1)
                        if (not line.strip() or line.lstrip().startswith("#")) and number not in held}
        return "".join(line for number, line in enumerate(lines, 1)
                       if _first_line(node) <= number <= node.end_lineno and number not in skipped)

    def own_tests(node: ast.ClassDef) -> list[ast.AST]:
        return [member for member in node.body
                if isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef) and member.name.startswith("test")]

    if method:
        copy = next((member for found in order for member in reversed(classes[found].body)
                     if isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef) and member.name == method), None)
        if copy is None:
            return whole
        pieces = [segment(classes[found], own_tests(classes[found]), True) for found in order] + [segment(copy)]
    else:
        pieces = [segment(classes[found]) for found in order]
    digest = hashlib.sha256()
    for piece in pieces:
        digest.update(piece.encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def proof_selection(root: Path, base: str, paths: Collection[str]) -> ProofSelection:
    """`proof_cases` and, of its targets, those the change neither adds nor edits (issue 2251, ADR-delivery-039): in a
    file whose lines `select_cases` read for edited test methods, a `<file>::<Class>.<method>` target is untouched
    unless the copy of `method` that the method resolution order of `Class` reaches first is an edited or added test
    or a class of that order is added or has its own lines changed, and a `<file>::<Class>` target unless an edited
    test belongs to a class of its order or such a class is added or changed. A target of a file new at the
    base, of a file that does not parse, a file as it is, and every target of a path that is not a `.py` file is never
    untouched. `texts` gives each target its `target_text` digest, over the file's bytes at the work tree."""
    targets: list[str] = []
    trees: dict[str, ast.Module] = {}
    sources: dict[str, bytes] = {}
    selection = select_cases(root, base, paths)
    entries = selection.entries
    for path in sorted({*paths}):
        if not path.endswith(".py"):
            targets.append(path)
            continue
        mine = [entry for entry in entries if (entry if isinstance(entry, str) else entry["target"]).partition("::")[0] == path]
        try:
            sources[path] = (root / path).read_bytes()
            tree = ast.parse(sources[path].decode("utf-8"))
            tests = class_tests(tree)
        except (OSError, ValueError, SyntaxError):
            targets += [path] if mine else []
            continue
        trees[path] = tree
        by_name = narrowed(path, selection.narrowable[path], tests) if path in selection.narrowable else None
        if by_name is not None:
            mine = by_name
        stand_ins = stood_for(tree, tests)
        # The loader decides what a class with an imported base collects: a base it lists has a test of its own to measure.
        collected = {name for name, _count in test_classes(path, dict(os.environ), root)} if stand_ins else set()
        for entry in mine:
            target = entry if isinstance(entry, str) else entry["target"]
            _file, _, name = target.partition("::")
            wanted = [name] if name else list(tests)
            for item in wanted:
                if item in stand_ins:
                    targets += [f"{path}::{item}"] if item in collected else []
                    targets += [f"{path}::{owner}" for owner in stand_ins[item]]
                    continue
                owner, _, method = item.partition(".")
                listed = tests.get(owner)
                if method:
                    targets.append(f"{path}::{item}")
                elif listed is None:
                    targets.append(f"{path}::{owner}")
                else:
                    targets += [f"{path}::{owner}.{test}" for test in listed]
    found = list(dict.fromkeys(targets))
    untouched: set[str] = set()
    for target in found:
        path, separator, name = target.partition("::")
        edited = selection.edited.get(path)
        if separator and edited is not None and path in trees and not touched_target(trees[path], name, edited):
            untouched.add(target)
    texts: dict[str, str] = {}
    for target in found:
        path, _separator, name = target.partition("::")
        if path not in sources:
            try:
                sources[path] = (root / path).read_bytes()
            except OSError:
                sources[path] = b""
        texts[target] = target_text(trees.get(path), sources[path], name)
    return ProofSelection(found, frozenset(untouched), texts)
