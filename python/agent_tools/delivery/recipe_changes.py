"""Which suite members a changed justfile or Nix command table selects, read from the recipes and rows its diff changes (ADR-delivery-012).

`recipe_change(path, base, head, listing)` and `row_change(path, base, head)` compare a table file at the merge base and
at HEAD and return a `TableChange`; `table_members(change, members, read)` is the members that change selects.
`agent_tools.delivery.touched_tests` runs them for its `--recipes` and `--rows` flags.

Table scope: `--recipes PATH` names a justfile and `--rows PATH` a Nix file holding a
`commands = { "name" = "module"; ... };` table; a changed one is compared at the merge base and
at HEAD (`git show`), and its path then leaves the touched, path and `--build-when` rules.
What it changes is the recipes (a recipe of one name defined per platform is one) or rows whose
text differs, added or removed ones included. They select the members that use them: a member
whose text holds the name as a whole word (not inside a longer `-`/`_` word), or one named
`test_<name with _>.py` or starting `test_<name with _>_`. A changed recipe also selects the members that use a caller of
it, found through the justfile's call graph taken to its closure: a recipe calls another when its
header after the colon names it, when a body line (backslash continuations joined) runs `just` or
`just_executable()` and names it, or when it uses a variable whose value, through the variables
that value names, runs just and names it; a blank line before an indented line stays in the
body, and the graph is the union of both revisions, so a renamed or removed recipe still reaches the callers
that name it. `matched` states each caller as `<path>: <caller>
(calls <changed>)`. A recipe added or removed, or a row added, removed or changed in its value,
also selects the members whose text holds the table's path, the readers of the table. The
suite recipe is the exception: a member added to its list (the others unmoved) selects only the
added members. The whole tier is selected, as `whole_because` with the reason, when a justfile
line outside any recipe changes (a variable, an import or a setting), an alias is added, removed
or changed, a changed recipe or one it reaches has an alias (a call through an alias is not
followed), a change reaches a recipe that an unchanged recipe may call in a way the scan cannot
follow, the suite recipe's header or runner line changes or a member leaves or moves, a Nix line
outside the commands table changes, the table is missing at either revision, or the file was
added or deleted. The calls the scan cannot follow are: a variable whose value only runs just;
a variable that adds a runner variable to a value naming no recipe (another variable, a function
call), which may call any recipe; a parameter default that names a variable that runs just; and a
just with no recipe name after it in its command, the recipe being named in a parameter default or
on another line, where the reason says which. A change that only moves comments or blank lines leaves the file to the ordinary rules. A whole-tier
selection from a table builds only when a `--build-when` glob matches a changed path outside a
narrowed table: a recipe or row change alone never builds, because `just conformance` builds the
platform package. The selection file gains `matched` (`<path>: <name>` per recipe or row, and
`<path>: agent-workflow-tests (adds <members>)`) and `whole_because` when they are not empty,
and stderr names them as `test-touched: matched <path>: <names>; ...` and
`test-touched: running the whole tier: <reasons>`.
"""

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

from agent_tools.delivery.suite_patterns import expand, path_listing
from agent_tools.delivery.suite_runner import SUITE_RECIPE


class TableChange(NamedTuple):
    """What a diff did to a table file: the recipes or rows it changed, and why it needs the whole tier."""
    path: str
    names: tuple[str, ...] = ()
    structural: bool = False
    whole: tuple[str, ...] = ()
    added_members: tuple[str, ...] = ()
    callers: tuple[tuple[str, str], ...] = ()

    @property
    def narrow(self) -> bool:
        return not self.whole and bool(self.names or self.added_members)

    @property
    def matches(self) -> list[str]:
        found = [f"{self.path}: {name}" for name in self.names]
        found += [f"{self.path}: {caller} (calls {changed})" for caller, changed in self.callers]
        if self.added_members:
            found.append(f"{self.path}: {SUITE_NAME} (adds {', '.join(self.added_members)})")
        return found


SUITE_NAME = SUITE_RECIPE.split()[0]
SHARED_JUST = "a shared part changed (a variable, an import or a setting)"
_JUST_ASSIGNMENT = re.compile(r"^(?:export\s+)?[\w-]+\s*:?=")
_JUST_KEYWORDS = ("set", "import", "mod", "alias", "export")
_JUST_VARIABLE = re.compile(r"^(?:export\s+)?([\w-]+)\s*:?=\s*(.*)")
_JUST_ALIAS = re.compile(r"^alias\s+([\w-]+)\s*:?=\s*([\w-]+)")
_RUNS_JUST = re.compile(r"(?<![\w-])just(?![\w-])|just_executable\s*\(\s*\)")
_JUST_STRING = re.compile(r"""'[^']*'|"(?:[^"\\]|\\.)*"|`[^`]*`""")
_JUST_HEADER = re.compile(  # the first colon outside a quoted string ends the header
    rf"""^@?([A-Za-z_][\w-]*)(?:\s(?:{_JUST_STRING.pattern}|[^:'"`])*?)?\s*:(?!=)""")
_JUST_KNOWN_CALLS = frozenset({"just_executable", "quote", "justfile", "justfile_directory"})
_NIX_COMMANDS = re.compile(r"^\s*commands\s*=\s*\{\s*$")
_NIX_END = re.compile(r"^\s*\};\s*$")
_NIX_ROW = re.compile(r'\s*"([^"]+)"\s*=\s*"([^"]+)";\s*')


def parse_recipes(text: str) -> tuple[dict[str, tuple[tuple[str, ...], ...]], list[str]]:
    """The justfile's recipes (name to its definitions, doc comment and attributes first) and its shared lines."""
    recipes: dict[str, list[list[str]]] = {}
    shared: list[str] = []
    pending: list[str] = []
    current: list[str] | None = None
    blanks: list[str] = []
    for line in text.splitlines():
        if line[:1] in (" ", "\t"):
            if current is not None:
                current.extend(blanks)  # just reads a blank line before an indented one as body
                current.append(line)
            elif line.strip():
                shared.append(line.strip())
            blanks = []
            continue
        if not line.strip():
            if current is not None:
                blanks.append("")
            pending.clear()
            continue
        blanks = []
        current = None
        header = _JUST_HEADER.match(line)
        if line.startswith("#") or line.startswith("["):
            pending.append(line)
        elif (header and line.split()[0] not in _JUST_KEYWORDS
              and not _JUST_ASSIGNMENT.match(line)):
            current = [*pending, line]
            recipes.setdefault(header.group(1), []).append(current)
            pending = []
        else:
            pending.clear()
            shared.append(line.strip())
    done = {name: tuple(tuple("\n".join(definition).rstrip().split("\n"))
                        for definition in definitions)
            for name, definitions in recipes.items()}
    return done, shared


def _mentions(name: str, text: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text) is not None


def _holds_unresolved(value: str, runners: Collection[str]) -> bool:
    """Whether a variable's value holds a name that is neither a runner variable nor a known function."""
    return any(word not in runners and word not in _JUST_KNOWN_CALLS
               for word in re.findall(r"[A-Za-z_][\w-]*", _JUST_STRING.sub(" ", value)))


def _variable_calls(shared: Sequence[str], recipes: Sequence[str]
                    ) -> tuple[dict[str, set[str]], set[str], set[str]]:
    """Each variable's recipes it calls (it runs just and names the recipe, directly or through the variables it names), the variables that run just, and those among them that run just only by naming a runner variable and name no recipe.

    The last may call any recipe: it names no recipe and its value holds something this scan cannot resolve
    (a variable that is not a runner variable, a function call beyond `just_executable()`, `quote()`,
    `justfile()` and `justfile_directory()`); a bare runner variable, or one with flags added, is not among them.
    """
    values: dict[str, str] = {}
    last: str | None = None
    for line in shared:
        assignment = _JUST_VARIABLE.match(line)
        if assignment:
            last = assignment.group(1)
            values[last] = assignment.group(2)
        elif line.split()[0] in _JUST_KEYWORDS:
            last = None
        elif last is not None:
            values[last] += " " + line  # an indented continuation of the value
    calls = {name: {r for r in recipes if _mentions(r, value)} if _RUNS_JUST.search(value) else set()
             for name, value in values.items()}
    runners = {name for name, value in values.items() if _RUNS_JUST.search(value)}
    grown = True
    while grown:
        grown = False
        for name, value in values.items():
            for other in values:
                if other != name and _mentions(other, value):
                    if not calls[other] <= calls[name]:
                        calls[name] |= calls[other]
                        grown = True
                    if other in runners:
                        named = {r for r in recipes if _mentions(r, value)}
                        if not named <= calls[name]:
                            calls[name] |= named  # a runner variable's own recipe names are called too
                            grown = True
                        if name not in runners:
                            runners.add(name)
                            grown = True
    return calls, runners, {name for name in runners if not calls[name]
                            and _holds_unresolved(values[name], runners)}


_COMMAND_BREAK = re.compile(r"&&|\|\||[;|]")


def _runs_just_without_recipe(line: str, recipes: Sequence[str]) -> bool:
    """Whether some `just` on the line has no recipe name after it before the next command."""
    for command in _COMMAND_BREAK.split(line):
        found = list(_RUNS_JUST.finditer(command))
        for here, following in zip(found, [*found[1:], None]):
            after = command[here.end():following.start() if following else len(command)]
            if not any(_mentions(r, after) for r in recipes):
                return True
    return False


class _Unfollowed(NamedTuple):
    """A recipe that runs just in a way the call scan cannot read: the recipes it may call, and the reason."""
    caller: str
    candidates: frozenset[str]
    reason: str
    where: Mapping[str, frozenset[str]] | None = None  # per candidate, where the caller names it, when the reason says so


_PARAMETER_TOKEN = re.compile(
    rf"(?P<string>{_JUST_STRING.pattern})|(?P<prefix>(?<=\s)[*+$](?=[A-Za-z_]))|(?P<name>[A-Za-z_][\w-]*)|\S")


def _parameter_defaults(parameters: str) -> str:
    """The default expressions of a recipe header's parameters: its text without the parameter names."""
    kept: list[str] = []
    default = False
    complete = False  # the last token ended a value, so a bare name that follows is the next parameter's
    depth = 0  # a parameter starts, and a prefix means one, only outside a parenthesized expression
    for found in _PARAMETER_TOKEN.finditer(parameters):
        token, kind = found.group(), found.lastgroup
        if depth == 0 and (kind == "prefix" or (kind == "name" and default and complete)):
            default = complete = False
        elif token == "=" and depth == 0:
            default, complete = True, False
        elif default:
            kept.append(token)
            depth += (token == "(") - (token == ")")
            complete = kind in ("string", "name") or token == ")"
    return " ".join(kept)


_DEFAULT_PLACE = "in a parameter default"
_LINE_PLACE = "on another line"
_PLACES = (_DEFAULT_PLACE, _LINE_PLACE)


def _places_phrase(named_in: Mapping[str, Sequence[str]], say_which: bool) -> str:
    """The places a caller names the recipes a change reaches, each with those recipes when there are several."""
    return " and ".join(f"{place} ({', '.join(recipes)})" if say_which else place
                        for place, recipes in named_in.items() if recipes)


def _recipe_calls(name: str, definitions: Sequence[Sequence[str]], recipes: Sequence[str],
                  variables: Mapping[str, set[str]], runners: Collection[str],
                  unresolved: Collection[str]) -> tuple[set[str], list[_Unfollowed]]:
    """The recipes one recipe calls: by a dependency, by a body line that runs just, or by a variable that does.

    A recipe that runs just in a way this scan cannot follow, through a variable that only runs just, on a
    command that names no recipe after it (the recipe may be named in a parameter default or on another line) or through
    a variable a parameter default names, is also returned with the recipes it may call (every recipe, for a variable in `unresolved`).
    """
    calls: set[str] = set()
    unfollowed: list[_Unfollowed] = []
    for lines in definitions:
        start = next(i for i, line in enumerate(lines) if not line.startswith(("#", "[")))
        header = _JUST_HEADER.match(lines[start])
        dependencies = lines[start][header.end():] if header else ""
        defaults = _parameter_defaults(lines[start][header.end(1):header.end()]) if header else ""
        logical: list[str] = []
        joined = ""
        for line in lines[start + 1:]:
            piece = line.strip()
            if piece.endswith("\\"):
                joined += piece[:-1] + " "
                continue
            logical.append(joined + piece)
            joined = ""
        logical = [line for line in [*logical, joined] if line and not line.startswith("#")]
        calls.update(r for r in recipes if _mentions(r, dependencies))
        for line in logical:
            if _RUNS_JUST.search(line):
                calls.update(r for r in recipes if _mentions(r, line))
        text = "\n".join([dependencies, *logical])
        for variable, reached in variables.items():
            if _mentions(variable, text):
                calls |= reached
        named = frozenset(r for r in recipes if r != name and _mentions(r, f"{defaults}\n{text}"))
        for variable in runners:
            anything = frozenset(r for r in recipes if r != name) if variable in unresolved else frozenset()
            if variable in unresolved and _mentions(variable, text):
                unfollowed.append(_Unfollowed(
                    name, named | anything,
                    f"{name} calls through {variable}, a variable that runs just whose recipe name cannot be resolved"))
            elif not variables[variable] and _mentions(variable, text):
                unfollowed.append(_Unfollowed(
                    name, named, f"{name} calls through {variable}, a variable whose value only runs just"))
            if _mentions(variable, defaults):
                unfollowed.append(_Unfollowed(
                    name, named | anything | frozenset(variables[variable]),
                    f"{name} has a parameter default that names {variable}, a variable that runs just"))
        if any(_runs_just_without_recipe(line, recipes) for line in logical):
            others = [line for line in logical if not _RUNS_JUST.search(line)]
            where = {r: frozenset(place for place, found in (
                (_DEFAULT_PLACE, _mentions(r, defaults)),
                (_LINE_PLACE, any(_mentions(r, line) for line in others))) if found) for r in named}
            unfollowed.append(_Unfollowed(
                name, named, f"{name} runs just where no recipe name follows it, and a recipe named", where))
    return calls, unfollowed


def _callers(revisions: Sequence[tuple[Mapping[str, Sequence[Sequence[str]]], Sequence[str]]],
             names: Sequence[str], known: Sequence[str]
             ) -> tuple[tuple[tuple[str, str], ...], tuple[str, ...]]:
    """The unchanged recipes that reach a changed one through calls, each with the changed recipe it reaches first.

    The graph is the union of every revision's, with an edge to any name in `known`, so a recipe
    renamed or removed still reaches the callers that name it. The second value is the reasons the
    whole tier is needed: a recipe reached by a changed one has an alias, or an unchanged recipe
    runs just in a way the scan cannot follow and may call a recipe reached.
    """
    graph: dict[str, set[str]] = {}
    unfollowed: list[_Unfollowed] = []
    aliases: dict[str, str] = {}
    for recipes, shared in revisions:
        variables, runners, unresolved = _variable_calls(shared, known)
        for line in shared:
            alias = _JUST_ALIAS.match(line)
            if alias:
                aliases[alias.group(1)] = alias.group(2)
        for name, definitions in recipes.items():
            calls, found = _recipe_calls(name, definitions, known, variables, runners, unresolved)
            graph.setdefault(name, set()).update(calls)
            unfollowed.extend(found)
    origin = {name: name for name in names}
    queue = list(names)
    while queue:
        target = queue.pop(0)
        for caller, called in graph.items():
            if target in called and caller not in origin:
                origin[caller] = origin[target]
                queue.append(caller)
    reasons: list[str] = []
    for alias, target in aliases.items():
        if target in origin:
            reasons.append(f"alias {alias} names {target}, which a change reaches, and a call through an alias is not followed")
    for caller, candidates, reason, where in unfollowed:
        reached = sorted(candidates & set(origin))
        if caller in origin or not reached:
            continue
        if where:
            named_in = {place: [r for r in reached if place in where[r]] for place in _PLACES}
            reason = f"{reason} {_places_phrase(named_in, len(reached) > 1)} is not followed"
        said = f"{reason}, and {reached[0]} changed or is reached by a change"
        if said not in reasons:
            reasons.append(said)
    callers = tuple((caller, changed) for caller, changed in origin.items() if caller != changed
                    and caller not in names)
    return callers, tuple(reasons)


def _suite_parts(definitions: Sequence[Sequence[str]]) -> tuple[str, str, list[str]] | None:
    if len(definitions) != 1:
        return None
    lines = list(definitions[0])
    start = next(i for i, line in enumerate(lines) if not line.startswith(("#", "[")))
    body = [line.strip().removesuffix(" \\") for line in lines[start + 1:] if line.strip()]
    return (lines[start], body[0], body[1:]) if body else None


def _is_subsequence(part: Sequence[str], whole: Sequence[str]) -> bool:
    rest = iter(whole)
    return all(item in rest for item in part)


def _member_set(entries: Sequence[str], listing: Sequence[str]) -> set[str] | None:
    try:
        return set(expand(entries, path_listing(listing)))
    except ValueError:
        return None


def recipe_change(path: str, base: str | None, head: str | None,
                  listing: Sequence[str] = ()) -> TableChange:
    """The recipes the justfile text change touches; a shared line or the suite's runner line asks for the whole tier.

    The suite's member list is compared as the members its entries name in `listing` (the tree's
    paths): the entries added must leave every old member in, else the whole tier is selected.
    """
    if base is None or head is None:
        return TableChange(path, whole=(f"{path}: the file was added or deleted",))
    before, before_shared = parse_recipes(base)
    after, after_shared = parse_recipes(head)
    whole: list[str] = []
    plain = [[line for line in shared if not _JUST_ALIAS.match(line)]
             for shared in (before_shared, after_shared)]
    if plain[0] != plain[1]:
        whole.append(f"{path}: {SHARED_JUST}")
    if [line for line in before_shared if _JUST_ALIAS.match(line)] != [
            line for line in after_shared if _JUST_ALIAS.match(line)]:
        whole.append(f"{path}: a recipe alias changed")
    names: list[str] = []
    added: tuple[str, ...] = ()
    for name in [*after, *(n for n in before if n not in after)]:
        if before.get(name) == after.get(name):
            continue
        if name != SUITE_NAME:
            names.append(name)
            continue
        old = _suite_parts(before.get(name, ())) if name in before else None
        new = _suite_parts(after.get(name, ())) if name in after else None
        if old is None or new is None or old[:2] != new[:2]:
            whole.append(f"{path}: the suite recipe {name} changed beyond its member list")
        elif old[2] == new[2]:
            continue
        elif not (_is_subsequence(old[2], new[2]) and len(set(new[2])) == len(new[2])):
            whole.append(f"{path}: the suite member list lost or reordered a member")
        else:
            was, now = _member_set(old[2], listing), _member_set(new[2], listing)
            if was is None or now is None or not was <= now:
                whole.append(f"{path}: the suite member list lost or reordered a member")
            else:
                added = tuple(m for m in expand(new[2], path_listing(listing)) if m not in was)
    callers, unfollowable = _callers([(after, after_shared), (before, before_shared)], names,
                                     [*after, *(n for n in before if n not in after)])
    whole.extend(f"{path}: {reason}" for reason in unfollowable)
    return TableChange(path, tuple(names), set(before) != set(after), tuple(whole), added, callers)


def parse_rows(text: str) -> tuple[dict[str, str], list[str]] | None:
    """The `commands` table's rows and the file's other code lines (comments and blanks left out); None when unreadable."""
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if _NIX_COMMANDS.match(line)), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines)) if _NIX_END.match(lines[i])), None)
    if end is None:
        return None
    rows: dict[str, str] = {}
    for line in lines[start + 1:end]:
        row = _NIX_ROW.fullmatch(line)
        if row:
            rows[row.group(1)] = row.group(2)
        elif line.strip() and not line.strip().startswith("#"):
            return None
    outside = [line.strip() for line in [*lines[:start + 1], *lines[end:]]
               if line.strip() and not line.strip().startswith("#")]
    return rows, outside


def row_change(path: str, base: str | None, head: str | None) -> TableChange:
    """The command rows the Nix text change touches; any other code line changing asks for the whole tier."""
    if base is None or head is None:
        return TableChange(path, whole=(f"{path}: the file was added or deleted",))
    before, after = parse_rows(base), parse_rows(head)
    if before is None or after is None:
        return TableChange(path, whole=(f"{path}: no commands table to compare",))
    if before[1] != after[1]:
        return TableChange(path, whole=(f"{path}: a part outside the commands table changed",))
    names = [n for n in [*after[0], *(n for n in before[0] if n not in after[0])]
             if before[0].get(n) != after[0].get(n)]
    return TableChange(path, tuple(names), bool(names))


def _names(name: str, text: str, member: str) -> bool:
    stem = "test_" + name.replace("-", "_")
    base = Path(member).name
    return base == f"{stem}.py" or base.startswith(f"{stem}_") or _mentions(name, text)


def table_members(change: TableChange, members: Sequence[str],
                  read: Callable[[str], str]) -> set[str]:
    """The members using a changed recipe or row, the table's readers when a recipe was added or removed or a row changed, and the added suite members."""
    picked: set[str] = set()
    for member in members:
        text = read(member)
        if (member in change.added_members
                or (change.structural and change.path in text)
                or any(_names(name, text, member)
                       for name in (*change.names, *(caller for caller, _ in change.callers)))):
            picked.add(member)
    return picked
