"""The local suite: what `just test-touched` can run locally (issues 2271, 2574 and 2830).

`just test-touched` passes `--online-suite`: the required online checks (`Agent Workflow Tests`, `Agent Workflow Tests .NET`,
`.NET Solution`) run the suite and the .NET projects, so a selected suite member runs locally only its cases that the online
runners (Linux) skip, which single-platform online CI cannot run. There is no online-only list or budget. The local suite is
the members with such a case plus each `--pair` target that is no suite member (the lifecycle guard's table).

`load_online_only(path)` reads a JSON list of strings (the run-alone and by-class lists `suite_runner` reads) and raises
`ValueError` for anything else.
`over_ceiling(timings, members, ceiling)` is the `(member, seconds)` pairs of `members` whose recorded time is strictly
above `ceiling`, slowest first; a member with no row is skipped. `CEILING_SECONDS` is the per-file ceiling, 60 s.
`recipe_option_values(justfile_text, option)` is the values of every `option` (`--opt V` or `--opt=V`) on the command lines
of the justfile's `test-touched` recipe; `skipped_online(root, tree, host)` is the cases a Linux run (or a run on `host`) skips, as `""` (the whole file), `Class` or `Class.test`:
a `skipIf`/`skipUnless` decorator (a call that decorates nothing skips nothing) whose condition reads `sys.platform` or `platform.system()`, directly, through
a module-level constant bound to such a read (here or in a helper of `tests/`) or through a decorator a helper binds (imported
by name or reached as `helper.NAME`), or a `skipTest(...)` or `raise SkipTest` under an `if` on such a condition, counts when
the condition, worked out with `sys.platform == "linux"` and `platform.system() == "Linux"`, makes it skip; a condition the platform
does not decide (it calls a function) counts for nothing. A `skipTest(...)` or `raise SkipTest(...)` whose literal reason says the volume is
case sensitive (`CASE_BLIND_SKIP`) skips where the host's temporary volume is (Linux's is); a `Host` is what those conditions read.
`platform_skipped(root, members)` is the `members` with such a case,
`local_cases(root, member, host)` its entries for the suite runner (`member::Class`, or the member whole for a skip outside a class)
that a Linux run skips and `host` (this host unless told) runs, because a run of only skipped cases exits 5; and
`local_run_members(members, justfile_text, root)` is what `just test-touched` can run locally: those members, plus the
target of each `--pair SOURCE=TARGET` that is not a member, so the ceiling and the total cover every file a local check runs.
`recorded_total(timings, members)` is the sum of the recorded times of `members` (a member with no row adds nothing);
`TOTAL_SECONDS` is the ceiling of that sum, 3,000 s.
"""

import ast
import json
import platform
import re
import shlex
import sys
import tempfile
from collections.abc import Collection, Iterable, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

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


def over_ceiling(timings: Mapping[str, float], members: Sequence[str], ceiling: float) -> list[tuple[str, float]]:
    """The `(member, seconds)` pairs of `members` recorded strictly above `ceiling`, slowest first; no row, skipped."""
    over = [(m, timings[m]) for m in members if m in timings and timings[m] > ceiling]
    return sorted(over, key=lambda pair: pair[1], reverse=True)


def recorded_total(timings: Mapping[str, float], members: Sequence[str]) -> float:
    """The sum of the recorded seconds of `members`; a member with no row adds nothing."""
    return sum(timings[m] for m in members if m in timings)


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


def local_run_members(members: Sequence[str], justfile_text: str, root: Path) -> list[str]:
    """What `just test-touched` can run locally: the `members` whose source holds a platform skip, plus each `--pair` target that is no member."""
    targets = [pair.partition("=")[2] for pair in recipe_option_values(justfile_text, "--pair")]
    return platform_skipped(root, members) + [t for t in dict.fromkeys(targets) if t and t not in members]


SKIP_NAMES = ("skipIf", "skipUnless")
SKIP_RAISED = ("SkipTest",)
UNKNOWN = object()  # a value the online runner's platform does not decide
CASE_BLIND_SKIP = re.compile(r"case[- ]sensitive", re.IGNORECASE)  # the reason of a skip for a filesystem that tells `a` from `A`


class Host(NamedTuple):
    """What a skip condition reads of a host: `sys.platform`, `platform.system()`, and whether its temporary volume tells `a` from `A`."""
    platform: str
    system: str
    case_sensitive: bool


ONLINE = Host("linux", "Linux", True)  # the ubuntu runners of the required online checks


def case_sensitive_volume() -> bool:
    """Whether the temporary volume of this host tells `a` from `A`."""
    with tempfile.TemporaryDirectory() as scratch:
        (Path(scratch) / "a").touch()
        return not (Path(scratch) / "A").exists()


def local_host() -> Host:
    """This host as the skip conditions see it."""
    return Host(sys.platform, platform.system(), case_sensitive_volume())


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


def dotted(node: ast.AST) -> str:
    """`a.b.c` for a chain of attributes on a name, else an empty string."""
    if isinstance(node, ast.Name):
        return node.id
    return dotted(node.value) + "." + node.attr if isinstance(node, ast.Attribute) and dotted(node.value) else ""


def known(value: object) -> bool:
    return value is not UNKNOWN


def online_value(node: ast.AST, values: Mapping[str, object], host: Host = ONLINE) -> object:
    """What `node` is on `host` (the online runners unless told): `sys.platform`, `platform.system()`, a name of `values` is its
    value, and a comparison, `not`, `and`, `or`, `startswith`/`endswith` or a tuple over those is worked out; `UNKNOWN` otherwise."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return values.get(node.id, UNKNOWN)
    if isinstance(node, ast.Attribute):
        return host.platform if dotted(node) == "sys.platform" else UNKNOWN
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        items = [online_value(part, values, host) for part in node.elts]
        return tuple(items) if all(known(item) for item in items) else UNKNOWN
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        operand = online_value(node.operand, values, host)
        return (not operand) if known(operand) else UNKNOWN
    if isinstance(node, ast.BoolOp):
        parts = [online_value(part, values, host) for part in node.values]
        decided = isinstance(node.op, ast.Or)  # one known part of this truth decides the whole
        if any(known(part) and bool(part) == decided for part in parts):
            return decided
        return (not decided) if all(known(part) for part in parts) else UNKNOWN
    if isinstance(node, ast.Compare):
        operands = [online_value(part, values, host) for part in [node.left, *node.comparators]]
        if not all(known(operand) for operand in operands):
            return UNKNOWN
        tests = {ast.Eq: lambda a, b: a == b, ast.NotEq: lambda a, b: a != b, ast.In: lambda a, b: a in b,
                 ast.NotIn: lambda a, b: a not in b, ast.Is: lambda a, b: a is b, ast.IsNot: lambda a, b: a is not b}
        try:
            return all(tests[type(op)](a, b) for op, a, b in zip(node.ops, operands, operands[1:]))
        except (KeyError, TypeError):
            return UNKNOWN
    if isinstance(node, ast.Call):
        if dotted(node.func) == "platform.system" and not node.args:
            return host.system
        if isinstance(node.func, ast.Attribute) and node.func.attr in ("startswith", "endswith") and len(node.args) == 1:
            subject, argument = online_value(node.func.value, values, host), online_value(node.args[0], values, host)
            if isinstance(subject, str) and isinstance(argument, (str, tuple)):
                return getattr(subject, node.func.attr)(argument)
    return UNKNOWN


def module_values(tree: ast.Module, imported: Mapping[str, object] = {}, host: Host = ONLINE) -> dict[str, object]:
    """The module-level names bound to a value that reads the platform (here, through `imported` or through another such name), each with its value on `host`."""
    values: dict[str, object] = dict(imported)
    grew = True
    while grew:
        grew = False
        for node in tree.body:
            if isinstance(node, ast.Assign) and reads_platform(node.value, values):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id not in values:
                        values[target.id] = online_value(node.value, values, host)
                        grew = True
    return values


def skips_online(call: ast.Call, values: Mapping[str, object], host: Host = ONLINE) -> bool:
    """Whether the platform-conditioned `skipIf`/`skipUnless` `call` skips on `host`; false when the platform does not decide it."""
    condition = online_value(call.args[0], values, host)
    if not known(condition):
        return False
    return bool(condition) if call_name(call) == "skipIf" else not condition


def platform_decorators(tree: ast.Module, imported: Mapping[str, object] = {}, host: Host = ONLINE) -> dict[str, bool]:
    """The module-level names bound to a platform-conditioned skip decorator, each with whether it skips on `host`."""
    values = module_values(tree, imported, host)
    return {target.id: skips_online(node.value, values, host) for node in tree.body
            if isinstance(node, ast.Assign) and is_platform_skip(node.value, values)
            for target in node.targets if isinstance(target, ast.Name)}


class Bindings(NamedTuple):
    """What a test file's skips can name: platform values, and the decorators (by name, or by helper module alias and name) with whether each skips online."""
    values: dict[str, object]
    decorators: dict[str, bool]
    modules: dict[str, dict[str, bool]]


def helper_bindings(
    root: Path, tree: ast.Module, host: Host = ONLINE,
    helper_cache: dict[tuple[Path, Host], tuple[dict[str, object], dict[str, bool]] | None] | None = None,
) -> Bindings:
    """What `tree` imports from helper files in `tests/`: the platform values, the platform skip decorators, and per imported module (as written) its decorators."""
    values: dict[str, object] = {}
    decorators: dict[str, bool] = {}
    modules: dict[str, dict[str, bool]] = {}

    def helper_info(stem: str) -> tuple[dict[str, object], dict[str, bool]] | None:
        path = Path(root) / "tests" / (stem.split(".")[-1] + ".py")
        key = (path, host)
        if helper_cache is not None and key in helper_cache:
            return helper_cache[key]
        source = parse(path)
        info = None if source is None else (module_values(source, host=host), platform_decorators(source, host=host))
        if helper_cache is not None:
            helper_cache[key] = info
        return info

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            info = helper_info(node.module) if node.module else None
            if info is not None:
                bound, skips = info
                for alias in node.names:
                    local = alias.asname or alias.name
                    if alias.name in bound:
                        values[local] = bound[alias.name]
                    if alias.name in skips:
                        decorators[local] = skips[alias.name]
            imports = [(alias.asname or alias.name, alias.name) for alias in node.names]
        elif isinstance(node, ast.Import):
            imports = [(alias.asname or alias.name, alias.name) for alias in node.names]
        else:
            continue
        for local, stem in imports:
            info = helper_info(stem)
            if info is not None:
                modules[local] = info[1]
    return Bindings(values, decorators, modules)


def decorator_skips(node: ast.AST, bindings: Bindings, values: Mapping[str, object], host: Host = ONLINE) -> bool | None:
    """Whether the decorator `node` is a platform skip that skips on `host`: None when it is no platform skip."""
    if is_platform_skip(node, values):
        return skips_online(node, values, host)  # type: ignore[arg-type]
    if isinstance(node, ast.Name):
        return bindings.decorators.get(node.id)
    if isinstance(node, ast.Attribute):
        return bindings.modules.get(dotted(node.value), {}).get(node.attr)
    return None


def skips_in(statements: Iterable[ast.AST], values: Mapping[str, object]) -> bool:
    """Whether a skip call sits in `statements`, not counting one under a nested `if` that reads the platform (judged on its own)."""
    stack = list(statements)
    while stack:
        node = stack.pop()
        if is_skip_in_body(node):
            return True
        if isinstance(node, (ast.If, ast.IfExp)) and reads_platform(node.test, values):
            continue
        stack.extend(ast.iter_child_nodes(node))
    return False


def branch_skips(node: ast.If | ast.IfExp, values: Mapping[str, object], host: Host = ONLINE) -> bool:
    """Whether an `if` on a platform condition skips on `host`: a skip in the branch `host` takes (none when the platform does not decide it)."""
    condition = online_value(node.test, values, host)
    if not known(condition):
        return False
    branch = node.body if condition else node.orelse
    return skips_in(branch if isinstance(branch, list) else [branch], values)


def skip_reason(node: ast.AST) -> str:
    """The literal reason of a skip from inside a test (`skipTest("r")`, `raise SkipTest("r")`), else an empty string."""
    call = node.exc if isinstance(node, ast.Raise) else node
    first = call.args[0] if isinstance(call, ast.Call) and call.args else None
    return first.value if isinstance(first, ast.Constant) and isinstance(first.value, str) else ""


def collect_units(node: ast.AST, unit: str, top: str, bindings: Bindings, values: Mapping[str, object],
                  found: set[str], host: Host = ONLINE) -> None:
    """Add to `found` the unit (`""` the file, `Class`, `Class.method`) of every skip under `node` that skips on `host`: a platform-conditioned decorator, a skip under a platform `if`, or a skip whose reason says the volume is case sensitive and `host`'s is."""
    if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
        if isinstance(node, ast.ClassDef):
            inner = node.name if not top else unit
            inner_top = top or node.name
        elif top and unit == top:  # a method of a top-level class: a test is its own unit, any other method (`setUp`) is the class's
            inner, inner_top = (f"{top}.{node.name}" if node.name.startswith("test") else top), top
        else:
            inner, inner_top = unit, top
        for decorator in node.decorator_list:
            if decorator_skips(decorator, bindings, values, host):
                found.add(inner)
            collect_units(decorator, inner, inner_top, bindings, values, found, host)
        for part in node.body:
            collect_units(part, inner, inner_top, bindings, values, found, host)
        return
    if isinstance(node, (ast.If, ast.IfExp)) and reads_platform(node.test, values) and branch_skips(node, values, host):
        found.add(unit)
    elif is_skip_in_body(node) and CASE_BLIND_SKIP.search(skip_reason(node)) and host.case_sensitive:
        found.add(unit)  # the probe of a volume that tells `a` from `A` is no platform read, but a Linux volume does
    for part in ast.iter_child_nodes(node):
        collect_units(part, unit, top, bindings, values, found, host)


def skipped_online(
    root: Path, tree: ast.Module, host: Host = ONLINE,
    helper_cache: dict[tuple[Path, Host], tuple[dict[str, object], dict[str, bool]] | None] | None = None,
) -> list[str]:
    """The cases `tree` skips on `host` (the online runners unless told), as `""` (the whole file), `Class` or `Class.method`, sorted; a method of a skipped class is not named."""
    imported = helper_bindings(root, tree, host, helper_cache=helper_cache)
    values = module_values(tree, imported.values, host)
    bindings = Bindings(imported.values, {**platform_decorators(tree, imported.values, host), **imported.decorators}, imported.modules)
    found: set[str] = set()
    for node in tree.body:
        if not (isinstance(node, ast.Assign) and is_platform_skip(node.value, values)):  # that binds a decorator: its decoration is what skips
            collect_units(node, "", "", bindings, values, found, host)
    if "" in found:
        return [""]
    return sorted(unit for unit in found if unit.partition(".")[0] not in found or "." not in unit)


def platform_skipped(root: Path, members: Sequence[str]) -> list[str]:
    """The `members` whose source skips a case on the online runners, in order."""
    found = []
    helper_cache: dict[tuple[Path, Host], tuple[dict[str, object], dict[str, bool]] | None] = {}
    for member in members:
        if not member.endswith(".py"):
            continue
        path = Path(root) / member
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if "@" not in text and "skipTest" not in text and "SkipTest" not in text:
            continue
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            continue
        if skipped_online(root, tree, helper_cache=helper_cache):
            found.append(member)
    return found


def local_cases(
    root: Path, member: str, host: Host | None = None,
    helper_cache: dict[tuple[Path, Host], tuple[dict[str, object], dict[str, bool]] | None] | None = None,
) -> list[str]:
    """What of the suite member `member` the online runners skip and `host` (this host unless told) runs, as the entries the suite runner takes: the member whole, or one `member::Class` or `member::Class.method` per case; none when the online runners run it all or `host` skips it too (a run of only skipped cases exits 5)."""
    if not member.endswith(".py"):
        return []
    path = Path(root) / member
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    if "@" not in text and "skipTest" not in text and "SkipTest" not in text:
        return []
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    here = skipped_online(root, tree, host or local_host(), helper_cache=helper_cache)
    units = [unit for unit in skipped_online(root, tree, helper_cache=helper_cache)
             if "" not in here and unit not in here and unit.partition(".")[0] not in here]
    return [member if not unit else f"{member}::{unit}" for unit in units]
