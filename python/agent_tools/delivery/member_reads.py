"""Which suite members read what a change edits, not only import its module or match a broad cover glob (issue 2624).

`listing_readers(changed, members, read)` is the members that list a changed file's directory with a pattern that
matches the file. `agent_tools.delivery.touched_tests` selects them, returns them as the selection's `near` list and
gives them priority inside the online-only budget.

Listing readers: a member reads a changed file by listing when it, or a `tests/` helper module it imports (`from
tests.helper import NAME`, `from tests import helper`, `import tests.helper as helper`), binds a name to a value holding
a string that is the file's directory (`PROCEDURES = Path(__file__).parents[1] / "python/pkg/procedures"`), and the member
lists that name: `NAME.glob(pattern)` or `NAME.rglob(pattern)` with a string pattern `fnmatch` matches to the file's
name (a pattern holding `/` never matches), `NAME.iterdir()` or `os.listdir(NAME)` (these name no pattern, so they match
every file of the directory). A name read through the helper module (`helper.NAME`) counts the same. A directory built
from parts, an f-string or `Path(__file__).with_name(...)`, or a pattern that is not a string literal, is not found.

Near readers: a selection's `near` holds the selected members that are listing readers of a changed path, and is empty for
a full selection. The online-only budget (`touched_tests.online_only_budget`) keeps the members the change edits first,
then the near ones fastest first while the total stays within the budget, then the other selected ones fastest first. A
near reader that does not fit is left out and reported like any other. The selection file gains the `near` list; each run
rewrites the file whole and `compare` does not replay it.
"""

import ast
import fnmatch
import posixpath
from collections.abc import Callable, Iterable, Sequence

HELPER_ROOT = "tests"
_ANY_FILE = "*"


def _parse(text: str) -> ast.Module | None:
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError):
        return None


def _holds_directory(value: ast.AST, directory: str) -> bool:
    return any(isinstance(node, ast.Constant) and isinstance(node.value, str)
               and node.value.rstrip("/") == directory for node in ast.walk(value))


def _bound_names(tree: ast.Module, directory: str) -> set[str]:
    """The names the module binds to a value holding the directory as a string."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and _holds_directory(node.value, directory):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif (isinstance(node, ast.AnnAssign) and node.value is not None
              and isinstance(node.target, ast.Name) and _holds_directory(node.value, directory)):
            names.add(node.target.id)
    return names


def _helper_path(module: str) -> str | None:
    parts = module.split(".")
    return posixpath.join(*parts) + ".py" if parts[0] == HELPER_ROOT and len(parts) > 1 else None


def _references(tree: ast.Module, directory: str, read: Callable[[str], str]
                ) -> tuple[set[str], set[tuple[str, str]]]:
    """The names a module can use for the directory: bound in it or imported from a helper, and `(module alias, name)` pairs."""
    names = _bound_names(tree, directory)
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
