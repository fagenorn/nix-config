"""The local suite: the `agent-workflow-tests` members that `test-touched` runs, less the online-only list (issue 2271).

`online_only.json` is a JSON list of `fnmatch` globs naming suite members that leave the local run. `just
test-touched` reads it through `touched_tests --online-only-file`, and `Agent Workflow Tests` in CI still runs every
member, so a listed member runs on every pull request. The list changes only through a committed edit.

`load_online_only(path)` reads that file as a strict JSON list of strings and raises `ValueError` for anything else.
`local_members(members, online_only)` is the members no entry matches (`fnmatch.fnmatchcase`).
`over_ceiling(timings, members, ceiling)` is the `(member, seconds)` pairs of `members` whose recorded time is strictly
above `ceiling`, slowest first; a member with no row is skipped. `CEILING_SECONDS` is the per-file ceiling, 60 s.
`recipe_option_values(justfile_text, option)` is the values of every `option` (`--opt V` or `--opt=V`) on the command lines
of the justfile's `test-touched` recipe; `online_only_entries(justfile_text, root)` is the globs that recipe leaves out,
its `--online-only` values and the entries of each `--online-only-file` (resolved against `root`); and
`local_run_members(members, justfile_text, root)` is what `just test-touched` can run locally: `members` less those
entries, plus the target of each `--pair SOURCE=TARGET` that is not a member (the lifecycle guard's table), so the
ceiling and the total cover every file a local check runs.
`recorded_total(timings, members)` is the sum of the recorded times of `members` (a member with no row adds nothing);
`TOTAL_SECONDS` is the ceiling of that sum, 3,000 s.
`needless_online_only(timings, members, entries, local)` is the `(entry, seconds)` pairs of the `entries` that match no member
recorded over the ceiling and whose matched members' recorded total, added to `recorded_total(timings, local)`, stays at or
under the total: bringing that entry back local would break neither limit (an entry matching nothing, or only unrecorded
members, weighs 0 s).
`platform_skipped(root, entries, members)` is the `members` that an `entries` glob leaves out of the local run and that hold
a `skipIf`/`skipUnless` (a decorator or a call) whose condition reads `sys.platform` or `platform.system()`, directly, through
a module-level constant bound to such a read (here or in a helper of `tests/`) or through a decorator a helper binds (imported
by name or reached as `helper.NAME`), or a `skipTest(...)` or `raise SkipTest` under an `if` on such a condition: online CI
is a single platform, so such a test runs nowhere.
"""

import ast
import fnmatch
import json
import shlex
from collections.abc import Collection, Mapping, Sequence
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


def needless_online_only(timings: Mapping[str, float], members: Sequence[str], entries: Sequence[str],
                         local: Sequence[str]) -> list[tuple[str, float]]:
    """The `(entry, seconds)` of each `entries` glob that matches no member over `CEILING_SECONDS` and whose matched members, added to `local`'s recorded total, stay at or under `TOTAL_SECONDS`."""
    base = recorded_total(timings, local)
    needless = []
    for entry in entries:
        matched = [m for m in members if fnmatch.fnmatchcase(m, entry)]
        seconds = recorded_total(timings, matched)
        if not over_ceiling(timings, matched, CEILING_SECONDS) and base + seconds <= TOTAL_SECONDS:
            needless.append((entry, seconds))
    return needless


TOUCHED_RECIPE = "test-touched:"


def recipe_option_values(justfile_text: str, option: str) -> list[str]:
    """The values of `option` (`--opt V` or `--opt=V`) on the `test-touched` recipe's command lines; `ValueError` without the recipe."""
    lines = justfile_text.splitlines()
    if TOUCHED_RECIPE not in lines:
        raise ValueError(f"justfile has no {TOUCHED_RECIPE!r} recipe")
    body: list[str] = []
    for line in lines[lines.index(TOUCHED_RECIPE) + 1:]:
        if not line.startswith("  "):
            break
        body.append(line.strip().removesuffix(" \\"))
    words = shlex.split(" ".join(body))
    values = [words[i + 1] for i, word in enumerate(words[:-1]) if word == option]
    return values + [word.partition("=")[2] for word in words if word.startswith(option + "=")]


def online_only_entries(justfile_text: str, root: Path) -> list[str]:
    """The globs the `test-touched` recipe leaves out: its `--online-only` values and each `--online-only-file`'s entries."""
    entries = recipe_option_values(justfile_text, "--online-only")
    for file in recipe_option_values(justfile_text, "--online-only-file"):
        entries += load_online_only(Path(root) / file)
    return entries


def local_run_members(members: Sequence[str], justfile_text: str, root: Path) -> list[str]:
    """What `just test-touched` can run locally: `members` less the recipe's online-only entries, plus each `--pair` target that is no member."""
    local = local_members(members, online_only_entries(justfile_text, root))
    targets = [pair.partition("=")[2] for pair in recipe_option_values(justfile_text, "--pair")]
    return local + [t for t in dict.fromkeys(targets) if t and t not in members]


SKIP_NAMES = ("skipIf", "skipUnless")
SKIP_RAISED = ("SkipTest",)


def reads_platform(node: ast.AST, names: Collection[str] = ()) -> bool:
    """Whether `node` reads `sys.platform`, calls `platform.system()` or reads a module-level name of `names` bound to one."""
    for part in ast.walk(node):
        if isinstance(part, ast.Attribute) and isinstance(part.value, ast.Name):
            if (part.value.id, part.attr) in (("sys", "platform"), ("platform", "system")):
                return True
        if isinstance(part, ast.Name) and part.id in names:
            return True
    return False


def call_name(node: ast.AST) -> str:
    """The name a call's function ends in (`skipIf` for `unittest.skipIf(...)` and `skipIf(...)`), else an empty string."""
    func = node.func if isinstance(node, ast.Call) else node
    return func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""


def is_platform_skip(node: ast.AST, names: Collection[str] = ()) -> bool:
    """Whether `node` is a `skipIf`/`skipUnless` call (`unittest.skipIf(...)` or an imported `skipIf(...)`) with a platform condition."""
    if not isinstance(node, ast.Call) or not node.args:
        return False
    return call_name(node) in SKIP_NAMES and reads_platform(node.args[0], names)


def is_skip_in_body(node: ast.AST) -> bool:
    """Whether `node` skips from inside a test: a `.skipTest(...)` call or a `raise` of a `SkipTest`."""
    if isinstance(node, ast.Call):
        return call_name(node) == "skipTest"
    return isinstance(node, ast.Raise) and node.exc is not None and call_name(node.exc) in SKIP_RAISED


def parse(path: Path) -> ast.Module | None:
    """The syntax tree of the file at `path`; None when it is missing or does not parse."""
    try:
        return ast.parse(Path(path).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return None


def platform_names(tree: ast.Module, known: Collection[str] = ()) -> set[str]:
    """The module-level names bound to a value that reads the platform (through `known` or another such name)."""
    names = set(known)
    grew = True
    while grew:
        grew = False
        for node in tree.body:
            if isinstance(node, ast.Assign) and reads_platform(node.value, names):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id not in names:
                        names.add(target.id)
                        grew = True
    return names


def platform_decorators(tree: ast.Module, known: Collection[str] = ()) -> set[str]:
    """The module-level names bound to a platform-conditioned skip decorator."""
    names = platform_names(tree, known)
    return {target.id for node in tree.body if isinstance(node, ast.Assign) and is_platform_skip(node.value, names)
            for target in node.targets if isinstance(target, ast.Name)}


def dotted(node: ast.AST) -> str:
    """`a.b.c` for a chain of attributes on a name, else an empty string."""
    if isinstance(node, ast.Name):
        return node.id
    return dotted(node.value) + "." + node.attr if isinstance(node, ast.Attribute) and dotted(node.value) else ""


def helper_bindings(root: Path, tree: ast.Module) -> tuple[set[str], set[str], dict[str, set[str]]]:
    """What `tree` imports from helper files in `tests/`: the platform names, the platform skip decorators, and per imported module (as written) its decorators."""
    names: set[str] = set()
    decorators: set[str] = set()
    modules: dict[str, set[str]] = {}

    def helper(stem: str) -> ast.Module | None:
        return parse(Path(root) / "tests" / (stem.split(".")[-1] + ".py"))

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            source = helper(node.module) if node.module else None
            if source is not None:
                bound, skips = platform_names(source), platform_decorators(source)
                for alias in node.names:
                    local = alias.asname or alias.name
                    if alias.name in bound:
                        names.add(local)
                    if alias.name in skips:
                        decorators.add(local)
            imports = [(alias.asname or alias.name, alias.name) for alias in node.names]
        elif isinstance(node, ast.Import):
            imports = [(alias.asname or alias.name, alias.name) for alias in node.names]
        else:
            continue
        for local, stem in imports:
            module = helper(stem)
            if module is not None:
                modules[local] = platform_decorators(module)
    return names, decorators, modules


def holds_platform_skip(root: Path, tree: ast.Module) -> bool:
    """Whether `tree` skips for the platform: a `skipIf`/`skipUnless` call on a platform condition (a read or a name bound to one), a `skipTest` or `raise SkipTest` under an `if` on one, or a decoration with a platform skip a helper in `tests/` binds."""
    helper_names, imported, modules = helper_bindings(root, tree)
    names = platform_names(tree, helper_names)
    for node in ast.walk(tree):
        if is_platform_skip(node, names):
            return True
        if isinstance(node, (ast.If, ast.IfExp)) and reads_platform(node.test, names):
            if any(is_skip_in_body(part) for part in ast.walk(node)):
                return True
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for decorator in node.decorator_list:
                if isinstance(decorator, ast.Name) and decorator.id in imported:
                    return True
                if isinstance(decorator, ast.Attribute) and decorator.attr in modules.get(dotted(decorator.value), ()):
                    return True
    return False


def platform_skipped(root: Path, entries: Sequence[str], members: Sequence[str]) -> list[str]:
    """The `members` that an `entries` glob leaves out of the local run and whose source holds a platform skip, in order."""
    online = [m for m in members if m not in local_members([m], entries)]
    found = []
    for member in online:
        tree = parse(Path(root) / member) if member.endswith(".py") else None
        if tree is not None and holds_platform_skip(root, tree):
            found.append(member)
    return found
