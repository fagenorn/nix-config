"""Which suite members read what a change edits, not only import its module or match a broad cover glob (issue 2624).

`listing_readers(changed, members, read)` is the members that list a changed file's directory with a pattern that
matches the file, and `name_readers(names, members, read)` the members that load a changed module-level name.
`agent_tools.delivery.touched_tests` returns them as the selection's `near` list and gives them priority inside the
online-only budget.

Listing readers: a member reads a changed file by listing when it, or a `tests/` helper module it imports (`from
tests.helper import NAME`, `from tests import helper`, `import tests.helper as helper`), binds a name to a value holding
a string that is the file's directory (`PROCEDURES = Path(__file__).parents[1] / "python/pkg/procedures"`), and the member
lists that name: `NAME.glob(pattern)` or `NAME.rglob(pattern)` with a string pattern `fnmatch` matches to the file's
name (a pattern holding `/` never matches), `NAME.iterdir()` or `os.listdir(NAME)` (these name no pattern, so they match
every file of the directory). A name read through the helper module (`helper.NAME`) counts the same. A directory built
from parts, an f-string or `Path(__file__).with_name(...)`, or a pattern that is not a string literal, is not found.

Name readers: `changed_names(base_text, head_text)` is the module-level names whose binding statement (a `def`, `class`,
assignment or import alias, compared as its syntax tree) differs between the two texts, added and removed names included;
a text that does not parse gives no names. A member reads a changed name of module `M` when it loads `<alias>.<name>`
through `import M`, `import M as alias`, `from P import m` (M being `P.m`) or imports the name with `from M import name`.
A change that binds no name (a docstring, a bare call) gives none. Every name reader is already an importer of `M`, so
the rule only marks `near`.

Near readers: a selection's `near` holds the selected members that are listing readers of a changed path, and (given the
changed names of a path) the members that read a name of it; it is empty for a full selection. The online-only budget (`touched_tests.online_only_budget`) keeps the members the change edits first,
then the near ones fastest first while the total stays within the budget, then the other selected ones fastest first. A
near reader that does not fit is left out and reported like any other. The selection file gains the `near` list; each run
rewrites the file whole and `compare` does not replay it.
"""

import ast
import fnmatch
import functools
import posixpath
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence

HELPER_ROOT = "tests"
_ANY_FILE = "*"


@functools.lru_cache(maxsize=4096)
def _parse(text: str) -> ast.Module | None:
    """The syntax tree of `text`, kept per text: a selection asks for each member and helper once per changed path, and the trees are only read."""
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError):
        return None


def _holds_directory(value: ast.AST, directory: str) -> bool:
    return any(isinstance(node, ast.Constant) and isinstance(node.value, str)
               and node.value.rstrip("/") == directory for node in ast.walk(value))


@functools.lru_cache(maxsize=4096)
def _bound_names(tree: ast.Module, directory: str) -> frozenset[str]:
    """The names the module binds to a value holding the directory as a string, kept per tree and directory."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and _holds_directory(node.value, directory):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif (isinstance(node, ast.AnnAssign) and node.value is not None
              and isinstance(node.target, ast.Name) and _holds_directory(node.value, directory)):
            names.add(node.target.id)
    return frozenset(names)


def _helper_path(module: str) -> str | None:
    parts = module.split(".")
    return posixpath.join(*parts) + ".py" if parts[0] == HELPER_ROOT and len(parts) > 1 else None


def _references(tree: ast.Module, directory: str, read: Callable[[str], str]
                ) -> tuple[set[str], set[tuple[str, str]]]:
    """The names a module can use for the directory: bound in it or imported from a helper, and `(module alias, name)` pairs."""
    names = set(_bound_names(tree, directory))
    qualified: set[tuple[str, str]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            for alias in node.names:
                helper = _helper_path(f"{node.module}.{alias.name}") if node.module == HELPER_ROOT else None
                source = _helper_path(node.module)
                if helper:
                    parsed = _parse(read(helper))
                    qualified.update((alias.asname or alias.name, n)
                                     for n in (_bound_names(parsed, directory) if parsed else ()))
                elif source:
                    parsed = _parse(read(source))
                    if parsed and alias.name in _bound_names(parsed, directory):
                        names.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                source = _helper_path(alias.name)
                parsed = _parse(read(source)) if source and alias.asname else None
                qualified.update((alias.asname or "", n) for n in (_bound_names(parsed, directory) if parsed else ()))
    return names, qualified


def _is_directory(node: ast.AST, names: set[str], qualified: set[tuple[str, str]]) -> bool:
    if isinstance(node, ast.Name):
        return node.id in names
    return (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
            and (node.value.id, node.attr) in qualified)


def _listed_patterns(tree: ast.Module, names: set[str], qualified: set[tuple[str, str]]) -> Iterable[str]:
    """The patterns the module lists the directory with; `*` for a listing that names none."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        method, owner = node.func.attr, node.func.value
        if method in ("glob", "rglob") and _is_directory(owner, names, qualified):
            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                yield node.args[0].value
        elif method == "iterdir" and _is_directory(owner, names, qualified):
            yield _ANY_FILE
        elif (method == "listdir" and isinstance(owner, ast.Name) and owner.id == "os"
              and node.args and _is_directory(node.args[0], names, qualified)):
            yield _ANY_FILE


def lists_changed_file(path: str, text: str, read: Callable[[str], str]) -> bool:
    """Whether the member `text` lists `path`'s directory with a pattern matching the file's name."""
    directory, name = posixpath.split(path)
    if not directory or not any(word in text for word in ("glob(", "iterdir(", "listdir(")):
        return False
    tree = _parse(text)
    if tree is None:
        return False
    names, qualified = _references(tree, directory, read)
    return any("/" not in pattern and fnmatch.fnmatchcase(name, pattern)
               for pattern in _listed_patterns(tree, names, qualified))


def listing_readers(changed: Sequence[str], members: Sequence[str], read: Callable[[str], str]) -> list[str]:
    """The members, in order, that list a changed file's directory with a pattern matching that file."""
    return [m for m in members if any(lists_changed_file(p, read(m), read) for p in changed)]


def _binding_names(target: ast.AST) -> Iterable[str]:
    if isinstance(target, ast.Name):
        yield target.id
    elif isinstance(target, (ast.Tuple, ast.List)):
        for element in target.elts:
            yield from _binding_names(element)
    elif isinstance(target, ast.Starred):
        yield from _binding_names(target.value)


def _bindings(text: str) -> dict[str, tuple[str, ...]] | None:
    """Each module-level name to the dumps of the statements binding it; None when the text does not parse."""
    tree = _parse(text)
    if tree is None:
        return None
    found: dict[str, list[str]] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.setdefault(node.name, []).append(ast.dump(node))
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for name in {n for target in targets for n in _binding_names(target)}:
                found.setdefault(name, []).append(ast.dump(node))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                source = f"{getattr(node, 'level', 0)}:{getattr(node, 'module', None)}:"
                found.setdefault(bound, []).append(source + ast.dump(alias))
    return {name: tuple(dumps) for name, dumps in found.items()}


def changed_names(base_text: str, head_text: str) -> set[str]:
    """The module-level names whose binding statement differs between the two texts, added and removed ones included."""
    before, after = _bindings(base_text), _bindings(head_text)
    if before is None or after is None:
        return set()
    return {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}


def _dotted(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        head = _dotted(node.value)
        return f"{head}.{node.attr}" if head else None
    return None


def reads_name(text: str, module: str, names: Collection[str]) -> bool:
    """Whether the member `text` loads one of `names` of `module`: `<alias>.<name>` through an import of it, or `from module import name`."""
    tree = _parse(text)
    if tree is None or not names:
        return False
    prefixes: set[str] = set()
    parent, _, leaf = module.rpartition(".")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == module:
                    prefixes.add(alias.asname or module)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module == module and any(alias.name in names for alias in node.names):
                return True
            if parent and node.module == parent:
                prefixes.update(alias.asname or alias.name for alias in node.names if alias.name == leaf)
    return any(isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load) and node.attr in names
               and _dotted(node.value) in prefixes for node in ast.walk(tree))


def name_readers(changed: Mapping[str, Collection[str]], members: Sequence[str], read: Callable[[str], str]) -> list[str]:
    """The members, in order, that read a changed name; `changed` maps a dotted module name to its changed names."""
    return [m for m in members if any(reads_name(read(m), module, names) for module, names in changed.items())]
