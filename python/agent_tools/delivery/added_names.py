"""The module-level names a changed test file adds or edits, and the tests that reach them (issues 2232, 2251).

`touched_cases` maps a changed line of a test file to a test case. A line outside every test class (an import
alias, a constant, a helper class) cannot be mapped, so it gave the whole file. Such a change is read here by name
instead: the base and working texts are parsed with `ast`, and the module-level statements of each side are compared
by the name each binds (an import alias, an assignment target, a def, a class).

`changed_names(base_text, work_text, cases)` returns the `frozenset` of names the working text adds or edits, or the
reason (a `str`) the file must be measured whole. `cases` names the test classes that `touched_cases` measures by line:
they are left out of the comparison. An edited name is a def, an assignment or a helper class that holds no test method,
undecorated and bound once on each side. Every reason is a fallback to the whole file:

- a base name that is removed or rebound, an edited import, an edited class that holds a test method, an edited decorated
  def, an edited module fixture, a base statement moved past another (the order of the base's names is kept, compared by
  name and not by statement text: a constant moved across the rebinding of a name it loads is a changed fixture), or an
  added name bound twice or bound inside another statement;
- a changed statement that binds no name (a docstring, an `if`, a call, a `__future__` import);
- a star import;
- an added or changed `setUpModule`, `tearDownModule`, `part_finished` or `load_tests`;
- a `global` statement that is added or removed, or that the file holds when a name changes;
- an added or edited class that is subclassed in the file, an added class that is decorated, and an added decorated function;
- an added name that the base text already loads, which the base code would now read differently;
- a text that does not parse.

`reach(work_text, changed, tests)` lists the tests whose reach contains a changed name. `tests` is `touched_cases.class_tests`
of the working text. A test's reach starts from its method and the method's decorators and defaults, the hook members
(`setUp` and its kin) and class-level statements of its class and of its bases in the file, and the module fixtures.
It follows each loaded name into the module-level statement that binds it, except a class of the test's own lineage,
whose class level is already in the reach: a base named in a class header does not bring in the base's methods. It
follows each `self.<name>`, `cls.<name>` and `super().<name>` into the members of the class and of its bases in the
file, and a `<Class>.<name>` into that class's class level and the member its lookup finds.
A lookup follows the method resolution order of the file's classes (C3, depth first when the file's bases have none): a
changed member is reached through `self`, `cls` or `<Class>.<name>` only by the test whose lookup finds that member, so a
subclass that overrides it without `super()` is not reached, and a `<Class>.<name>` call reaches it from any class. A
`super().<name>` finds the first base after the class that holds the call, never a farther one, and the members a
`<Class>.<name>` call runs read `cls` as that class. A statement that binds no name of its own (an `if`, a `try`) is the
statement of every name bound inside it; a statement that binds no name at all, and a statement that calls or decorates
(`RESULT = register()`, a `for` loop, a `@register` def, a mutation such as `cache.append(value())`) whether or not it also
binds a name, runs at import, as does a class header with keywords (`metaclass=Meta`) or a subscript of a class of the file (`Helper[int]`, or of a name bound to one) in a base, an alias, an annotation or a class-level statement, so it is a root of every test, as are the module fixtures and each member of the test's class
that `unittest.TestCase` names or that is a dunder (`run`, `debug`, `__call__`, `__init__`, the hooks), which the framework
calls with no reference in a test body. An edited member of a helper class, or of a test class, is reached by a load of the
class name, a use of `cls`, `type(self)` or `self.__class__` as a value (a call, `cls.__new__(cls)`, `map(cls, ...)`, not
`cls.attr`) in a member that runs for that class, or of a class that inherits it in the file (an instance; a base named in a class header is not one) and by a `<Class>.<name>` lookup that finds it, not by
a lookup of another member. `inheritors(work_text, owner, test, tests)` lists
the copies of an edited or added test method of `owner` that its in-file descendants run: those that inherit it, and those
that override it and call `super().<test>` (the lookup goes on down the lineage) or `<Class>.<test>` (it runs what `<Class>`
resolves to, whatever a farther class of the lineage does). A class whose tests cannot be listed is one case,
reached through any member of it. The closure is read over the working
text, which is sound for an edit: a test's path to a changed name can change only through a statement that was itself
changed, and that statement is reached in the working text. It over-approximates (a local variable that shadows a module
name still counts), which only measures more tests.

`changed_members(base_text, work_text, owner)` does the same for the members of one test class that `touched_cases` would
measure whole for a changed non-test member: it returns the `frozenset` of members the working text adds to or edits in the
class, or the reason the whole class is measured. A non-test method or class attribute that is added or edited is reached by
a test through `self.<name>`, `cls.<name>`, `<Class>.<name>` or another member that reaches it, and `reach` takes those
changed members of each class beside the module-level names. Every reason is a fallback to the whole class:

- a removed member, an edited hook (`setUp`, `tearDown`, `setUpClass` and the like) or dunder, an edited member bound twice
  or read by a class-level statement of the class, a changed header, decorator or class-level statement that binds no name,
  an added member bound twice;
- a `global` statement in the class when a member is added or edited;
- an added member that `unittest.TestCase` or `IsolatedAsyncioTestCase` names (`setUp`, `tearDown`, `setUpClass`,
  `asyncSetUp`, `run` and the like) or a dunder: the framework calls it with no reference in a test body;
- an added member whose name a base of the class in the file defines, or that the base text reaches already through
  `self`, `cls`, `super()` or a class-level statement.

Accepted gap (ADR-delivery-039): a test that reaches an added or edited name only dynamically, through `getattr`, a
`mock.patch` string target, `importlib` or a name that a decorator injects, is not measured. An edited name used to keep
the whole file, so such a test was measured then; it is not now.
"""

from __future__ import annotations

import ast
import unittest
from collections.abc import Collection, Iterable, Mapping
from typing import NamedTuple

MODULE_FIXTURES = ("setUpModule", "tearDownModule", "part_finished", "load_tests")
BUILDERS = ("__new__", "__call__")
HOOKS = ("setUp", "tearDown", "setUpClass", "tearDownClass", "asyncSetUp", "asyncTearDown")
FUNCTIONS = ast.FunctionDef | ast.AsyncFunctionDef
DEFINITIONS = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
TESTCASE_NAMES = frozenset(dir(unittest.TestCase("run"))) | frozenset(dir(unittest.IsolatedAsyncioTestCase)) | frozenset(HOOKS)


def _stores(node: ast.AST) -> list[str]:
    return [name.id for name in ast.walk(node) if isinstance(name, ast.Name) and isinstance(name.ctx, ast.Store)]


def bound_units(node: ast.stmt) -> list[tuple[str, str]]:
    """The `(name, text)` of each name that a module-level statement binds; the text tells two units of one name apart.
    No pair for a statement that binds no name (a `__future__` import included)."""
    if isinstance(node, ast.ImportFrom):
        if node.module == "__future__":
            return []
        return [(alias.asname or alias.name, f"{node.level}:{node.module}:{ast.dump(alias)}") for alias in node.names]
    if isinstance(node, ast.Import):
        return [((alias.asname or alias.name).split(".")[0], ast.dump(alias)) for alias in node.names]
    if isinstance(node, DEFINITIONS):
        return [(node.name, ast.dump(node))]
    if isinstance(node, ast.Assign | ast.AnnAssign | ast.AugAssign):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        return [(name, ast.dump(node)) for target in targets for name in _stores(target)]
    return []


def _hidden(node: ast.stmt) -> set[str]:
    """Every name that a statement binds anywhere inside it."""
    names = {*_stores(node)}
    for inner in ast.walk(node):
        if isinstance(inner, ast.Import | ast.ImportFrom):
            names |= {(alias.asname or alias.name).split(".")[0] for alias in inner.names}
        elif isinstance(inner, DEFINITIONS):
            names.add(inner.name)
    return names


class Survey:
    """The module-level statements of one parsed text, apart from the test classes `touched_cases` measures by line."""

    def __init__(self, tree: ast.Module, cases: Collection[str]) -> None:
        self.named: dict[str, list[str]] = {}
        self.nodes: dict[str, ast.stmt] = {}
        self.plain: list[str] = []
        self.order: list[tuple[str, str]] = []
        self.hidden: set[str] = set()
        self.star = False
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name in cases:
                continue
            units = bound_units(node)
            if not units:
                self.plain.append(ast.dump(node))
                self.order.append(("", ast.dump(node)))
                self.hidden |= _hidden(node)
            self.order.extend((name, "") for name, _text in units)
            for name, text in units:
                self.named.setdefault(name, []).append(text)
                self.nodes.setdefault(name, node)
            self.star = self.star or (isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names))


def _loads(tree: ast.AST) -> set[str]:
    return {node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)}


def _globals(tree: ast.AST) -> list[str]:
    return sorted(ast.dump(node) for node in ast.walk(tree) if isinstance(node, ast.Global))


def _base_names(node: ast.ClassDef) -> list[str]:
    return [base.id for base in node.bases if isinstance(base, ast.Name)]


def _holds_test(node: ast.stmt) -> bool:
    return isinstance(node, ast.ClassDef) and any(_is_test_method(member) for member in node.body)


def _refused_edit(name: str, base: Survey, work: Survey) -> str | None:
    """The reason an edited base name keeps the whole file: it is removed, rebound, a fixture or an import, an edited class that holds
    a test, or decorated. None for an edited def, assignment or helper class bound once on each side."""
    texts, found = base.named[name], work.named.get(name)
    if found is None or len(texts) > 1 or len(found) > 1 or name in base.hidden | work.hidden:
        return f"the base name `{name}` is removed or rebound"
    if name in MODULE_FIXTURES:
        return f"the module fixture `{name}` is edited"
    for node in (base.nodes[name], work.nodes[name]):
        if not isinstance(node, DEFINITIONS | ast.Assign | ast.AnnAssign | ast.AugAssign):
            return f"the edited base name `{name}` is not a def, an assignment or a helper class"
        if _holds_test(node):
            return f"the edited class `{name}` holds a test method"
        if getattr(node, "decorator_list", []):
            return f"the edited `{name}` is decorated"
    return None


def changed_names(base_text: str, work_text: str, cases: Collection[str]) -> frozenset[str] | str:
    """The module-level names `work_text` adds to or edits in `base_text`, or the reason the file is measured whole."""
    try:
        base_tree, work_tree = ast.parse(base_text), ast.parse(work_text)
    except SyntaxError as error:
        return f"does not parse: {error.msg}"
    base, work = Survey(base_tree, cases), Survey(work_tree, cases)
    if base.star or work.star:
        return "a star import"
    if base.plain != work.plain:
        return "a changed statement that binds no name"
    edited: set[str] = set()
    for name, texts in base.named.items():
        if work.named.get(name) != texts:
            if (reason := _refused_edit(name, base, work)) is not None:
                return reason
            edited.add(name)
    if _globals(base_tree) != _globals(work_tree):
        return "a global rebinding"
    if [unit for unit in work.order if not unit[0] or unit[0] in base.named] != base.order:
        return "the order of the base statements is changed"
    added = frozenset(work.named) - frozenset(base.named)
    loaded = _loads(base_tree)
    for name in sorted(added):
        node = work.nodes[name]
        if name in MODULE_FIXTURES:
            return f"the module fixture `{name}` is added"
        if len(work.named[name]) > 1 or name in base.hidden | work.hidden:
            return f"the added name `{name}` is bound twice"
        if name in loaded:
            return f"the added name `{name}` is loaded by the base text"
        if getattr(node, "decorator_list", []):
            return f"the added `{name}` is decorated"
    changed = added | edited
    if changed and _globals(work_tree):
        return "a global rebinding in a file that changes a name"
    subclassed = {base_name for node in work_tree.body if isinstance(node, ast.ClassDef) for base_name in _base_names(node)}
    if subclassed & changed:
        return f"the changed class `{sorted(subclassed & changed)[0]}` is subclassed in the file"
    return frozenset(changed)


def _header(node: FUNCTIONS) -> Iterable[ast.AST]:
    """What a def evaluates where it is defined, never when it runs: decorators, defaults and annotations."""
    arguments = node.args
    every = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs, *filter(None, [arguments.vararg, arguments.kwarg])]
    return [*node.decorator_list, *arguments.defaults, *filter(None, arguments.kw_defaults),
            *filter(None, [node.returns, *(argument.annotation for argument in every)])]


def _class_level_of(node: ast.ClassDef) -> list[ast.AST]:
    """What a class evaluates where it is defined: its bases, decorators, class-level statements and def headers."""
    found: list[ast.AST] = [*node.bases, *node.keywords, *node.decorator_list]
    for member in node.body:
        found += _header(member) if isinstance(member, FUNCTIONS) else [member]
    return found


def _is_self(owner: ast.expr) -> bool:
    """`self`, `cls`, `super()`, `type(self)` or `self.__class__`."""
    if isinstance(owner, ast.Name):
        return owner.id in ("self", "cls")
    if isinstance(owner, ast.Attribute):
        return owner.attr == "__class__" and isinstance(owner.value, ast.Name) and owner.value.id in ("self", "cls")
    if isinstance(owner, ast.Call) and isinstance(owner.func, ast.Name):
        return owner.func.id == "super" or (owner.func.id == "type" and len(owner.args) == 1 and _is_self(owner.args[0]))
    return False


def _names_class(node: ast.AST) -> bool:
    """`cls`, `type(self)` or `self.__class__`: an expression that is the class a member runs for."""
    if isinstance(node, ast.Name):
        return node.id == "cls" and isinstance(node.ctx, ast.Load)
    if isinstance(node, ast.Attribute):
        return node.attr == "__class__" and isinstance(node.value, ast.Name) and node.value.id in ("self", "cls")
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "type" and len(node.args) == 1 \
        and isinstance(node.args[0], ast.Name) and node.args[0].id == "self"


def _subscripts_a_class(piece: ast.AST, classlike: Collection[str]) -> bool:
    """Whether a piece subscripts a class of the file (`Helper[int]`, `Helper.Inner[int]`, or an alias of one), which runs
    its `__class_getitem__` with no call node."""
    for inner in ast.walk(piece):
        if isinstance(inner, ast.Subscript):
            owner = inner.value
            while isinstance(owner, ast.Attribute):
                owner = owner.value
            if isinstance(owner, ast.Name) and owner.id in classlike:
                return True
    return False


def _class_aliases(tree: ast.Module, classes: Collection[str]) -> set[str]:
    """The classes of the file and the module-level names bound to one (`Same = Helper`), to a fixed point."""
    found = set(classes)
    grew = True
    while grew:
        grew = False
        for node in tree.body:
            if isinstance(node, ast.Assign | ast.AnnAssign) and isinstance(node.value, ast.Name) and node.value.id in found:
                for name in _stores(node):
                    if name not in found:
                        found.add(name)
                        grew = True
    return found


def _members(node: ast.ClassDef) -> dict[str, list[ast.AST]]:
    found: dict[str, list[ast.AST]] = {}
    for member in node.body:
        names = [member.name] if isinstance(member, DEFINITIONS) else _stores(member)
        for name in names:
            found.setdefault(name, []).append(member)
    return found


class _Reads:
    """What a node reads: bare names, `self`/`cls`/`super()` attributes, and `<Class>.<attribute>` of a class of the module.
    `names` holds every bare name; `used` leaves out the names in `bases` (the ids of the base expressions of a class header),
    which name a base and not an instance."""

    def __init__(self, node: ast.AST, classes: Collection[str], bases: Collection[int] = ()) -> None:
        self.names: set[str] = set()
        self.used: set[str] = set()
        self.attributes: set[str] = set()
        self.supers: set[str] = set()
        self.qualified: set[tuple[str, str]] = set()
        # `cls`, `type(self)` or `self.__class__` used as a value (called, passed to `cls.__new__(cls)`, `map(cls, ...)`,
        # `partial(cls)`, bound to a name) can build an instance of the class the node runs for; used only as the owner
        # of an attribute (`cls.attr`), it builds nothing, except `cls.__new__` and `cls.__call__`.
        nodes = list(ast.walk(node))
        receivers = {id(inner.value) for inner in nodes if isinstance(inner, ast.Attribute) and inner.attr not in BUILDERS}
        # `type(cls)` is the metaclass, not an instance of the class.
        receivers |= {id(argument) for inner in nodes if isinstance(inner, ast.Call) and isinstance(inner.func, ast.Name)
                      and inner.func.id == "type" for argument in inner.args}
        self.built = any((isinstance(inner, ast.Call) and _is_self(inner.func)) or (_names_class(inner) and id(inner) not in receivers)
                         for inner in nodes)
        qualified_owners: set[int] = set()
        for inner in ast.walk(node):
            if not isinstance(inner, ast.Attribute):
                continue
            owner = inner.value
            if isinstance(owner, ast.Name) and owner.id in classes:
                self.qualified.add((owner.id, inner.attr))
                qualified_owners.add(id(owner))
            elif _is_self(owner):
                if isinstance(owner, ast.Call) and isinstance(owner.func, ast.Name) and owner.func.id == "super":
                    self.supers.add(inner.attr)
                else:
                    self.attributes.add(inner.attr)
        self.names = {inner.id for inner in ast.walk(node)
                      if isinstance(inner, ast.Name) and isinstance(inner.ctx, ast.Load) and id(inner) not in qualified_owners}
        self.used = {inner.id for inner in ast.walk(node)
                     if isinstance(inner, ast.Name) and isinstance(inner.ctx, ast.Load)
                     and id(inner) not in qualified_owners and id(inner) not in bases}


def _classes(tree: ast.Module) -> dict[str, ast.ClassDef]:
    return {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}


def _depth_first(classes: Mapping[str, ast.ClassDef], name: str, seen: tuple[str, ...] = ()) -> list[ast.ClassDef]:
    found = [classes[name]]
    for base in _base_names(classes[name]):
        if base in classes and base not in seen:
            found += [parent for parent in _depth_first(classes, base, (*seen, name)) if parent not in found]
    return found


def _c3(classes: Mapping[str, ast.ClassDef], name: str, path: tuple[str, ...]) -> list[str]:
    """Python's method resolution order of the module's classes (its bases outside the module left out); ValueError for a
    cycle or an order Python refuses."""
    if name in path:
        raise ValueError(name)
    parents = [base for base in _base_names(classes[name]) if base in classes]
    sequences = [*(_c3(classes, parent, (*path, name)) for parent in parents), parents]
    merged = [name]
    while sequences := [sequence for sequence in sequences if sequence]:
        head = next((sequence[0] for sequence in sequences
                     if not any(sequence[0] in other[1:] for other in sequences)), None)
        if head is None:
            raise ValueError(name)
        merged.append(head)
        sequences = [sequence[1:] if sequence[0] == head else sequence for sequence in sequences]
    return merged


def _lineage(classes: Mapping[str, ast.ClassDef], name: str) -> list[ast.ClassDef]:
    """The class and its bases of the module in Python's method resolution order, the class first (depth first when
    the file's bases have no such order)."""
    try:
        return [classes[member] for member in _c3(classes, name, ())]
    except ValueError:
        return _depth_first(classes, name)


class _Found(NamedTuple):
    """What a lookup through a family finds for a member name: the class that defines it and the nodes it binds there."""
    definer: ast.ClassDef
    nodes: list[ast.AST]


def _winning(family: list[ast.ClassDef]) -> dict[str, _Found]:
    """Each member name of the family with what a lookup finds: the first class that defines it. One pass over the family."""
    found: dict[str, _Found] = {}
    for node in family:
        for name, nodes in _members(node).items():
            found.setdefault(name, _Found(node, nodes))
    return found


class _Walk(NamedTuple):
    """A node a reach reads, the class whose body holds it (the start of its `super()` lookup) and the class that `self` and
    `cls` stand for in it (the running test's class, or the receiver of a `<Class>.<name>` call); None outside a class."""
    node: ast.AST
    defining: str | None
    head: str | None


class _Closure(NamedTuple):
    names: set[str]
    resolved: set[tuple[str, str]]
    qualified: set[tuple[str, str]]
    used: set[str]


def _hit(found: _Closure, added: set[str], wanted: Mapping[str, Collection[str]], loadable: Collection[str]) -> bool:
    """Whether a reach holds a changed name, a changed member (`wanted` maps a class to them) that a lookup resolved to
    (the class that defines the member, its name), a load of a class (not as a base in a class header) that has a changed
    member or inherits one in the file (`loadable`), which reaches the member of an instance, or `<Class>.<name>` of a
    changed class that has no member-level change."""
    return bool(found.names & added
                or found.used & set(loadable)
                or any(attribute in wanted.get(definer, ()) for definer, attribute in found.resolved)
                or any(owner in added and owner not in wanted for owner, _attribute in found.qualified))


def reach(work_text: str, added: Collection[str], tests: Mapping[str, list[str] | None],
          members: Mapping[str, Collection[str]] | None = None) -> list[str]:
    """The cases `<Class>.<method>`, or `<Class>` for a class whose tests cannot be listed, whose reach holds a changed
    name, or a changed member of its class (`members` maps a class to the members `changed_members` found)."""
    tree = ast.parse(work_text)
    statements: dict[str, list[ast.stmt]] = {}
    classes = _classes(tree)
    for node in tree.body:
        # A statement that binds no name of its own (an `if`, a `try`, a `with`) binds the names inside it.
        for name in [unit for unit, _text in bound_units(node)] or _hidden(node):
            statements.setdefault(name, []).append(node)
    bases = {id(base) for node in classes.values() for base in node.bases}
    # What runs at import and every test sees: the module fixtures, each statement that binds no name, and each statement
    # that calls or decorates (`RESULT = register()`, a `for` loop, a `@register` def, a mutation such as
    # `cache.append(value())`), whether or not it also binds a name: a test reaches it only by loading what it binds.
    imported = [_Walk(node, None, None) for name in MODULE_FIXTURES for node in statements.get(name, [])]
    classlike = _class_aliases(tree, classes)
    for node in tree.body:
        if isinstance(node, ast.Import | ast.ImportFrom):
            continue
        if isinstance(node, ast.ClassDef):
            pieces = [(piece, node.name) for piece in _class_level_of(node)]
        elif isinstance(node, FUNCTIONS):
            pieces = [(piece, None) for piece in _header(node)]
        else:
            pieces = [(node, None)]
        # A class header with keywords (`metaclass=Meta`) runs the metaclass at import with no call node, and so does a
        # subscript of a class of the file wherever it is evaluated at import (a base, an alias, an annotation, a class-level
        # statement: `Helper[int]` runs `Helper.__class_getitem__`, then the `__init_subclass__` of what it returns).
        runs = (not bound_units(node) and not _hidden(node)) or (
            bool(getattr(node, "decorator_list", ())) or (isinstance(node, ast.ClassDef) and bool(node.keywords))
            or any(_subscripts_a_class(piece, classlike) for piece, _ in pieces)
            or any(isinstance(inner, ast.Call) for piece, _ in pieces for inner in ast.walk(piece)))
        imported += [_Walk(piece, owner, owner) for piece, owner in pieces] if runs else []
    wanted = members or {}
    changed = set(added)
    lineages: dict[str, list[ast.ClassDef]] = {}
    winnings: dict[str, dict[str, _Found]] = {}
    own: dict[int, dict[str, list[ast.AST]]] = {}

    def lineage(name: str) -> list[ast.ClassDef]:
        if name not in lineages:
            lineages[name] = _lineage(classes, name)
        return lineages[name]

    def winning(name: str) -> dict[str, _Found]:
        if name not in winnings:
            winnings[name] = _winning(lineage(name))
        return winnings[name]

    # A load of a class whose lineage in the file holds a class with a changed member builds an instance that inherits it.
    loadable = [name for name in classes if any(node.name in wanted for node in lineage(name))]

    def members_of(node: ast.ClassDef) -> dict[str, list[ast.AST]]:
        if id(node) not in own:
            own[id(node)] = _members(node)
        return own[id(node)]

    def after(defining: str, head: str) -> list[ast.ClassDef]:
        """The classes `super()` searches from a body of `defining`, for an instance of `head`."""
        chain = lineage(head)
        if all(node.name != defining for node in chain):
            chain = lineage(defining)
        return chain[[node.name for node in chain].index(defining) + 1:]

    def statement_walk(node: ast.stmt) -> _Walk:
        return _Walk(node, node.name, node.name) if isinstance(node, ast.ClassDef) else _Walk(node, None, None)

    def closure(roots: list[_Walk], family: list[ast.ClassDef]) -> _Closure:
        found = _Closure(set(), set(), set(), set())
        visited: set[tuple[int, str | None, str | None]] = set()
        queue: list[_Walk] = []
        followed: set[str] = set()
        leveled: set[str] = set()

        def push(walks: Iterable[_Walk]) -> None:
            for walk in walks:
                if (key := (id(walk.node), walk.defining, walk.head)) not in visited:
                    visited.add(key)
                    queue.append(walk)

        def resolve(attribute: str, found_in: _Found, heads: Iterable[str | None]) -> None:
            found.resolved.add((found_in.definer.name, attribute))
            push(_Walk(node, found_in.definer.name, head) for node in found_in.nodes for head in heads)

        push(roots)
        while queue:
            walk = queue.pop()
            reads = _Reads(walk.node, classes, bases)
            found.names.update(reads.names)
            found.used.update(reads.used)
            if reads.built and walk.head is not None:
                found.used.add(walk.head)
            for name in reads.names - followed:
                followed.add(name)
                push(statement_walk(node) for node in statements.get(name, []) if node not in family)
            if walk.head is not None:
                for attribute in reads.attributes:
                    if (hit := winning(walk.head).get(attribute)) is not None:
                        resolve(attribute, hit, [walk.head])
                for attribute in reads.supers if walk.defining is not None else ():
                    for parent in after(walk.defining, walk.head):
                        if attribute in members_of(parent):
                            resolve(attribute, _Found(parent, members_of(parent)[attribute]), [walk.head])
                            break
            for owner, attribute in reads.qualified:
                found.qualified.add((owner, attribute))
                if owner not in leveled:
                    leveled.add(owner)
                    push(_Walk(inner, node.name, owner) for node in lineage(owner) for inner in _class_level_of(node))
                if (hit := winning(owner).get(attribute)) is not None:
                    # `<Class>.<name>()` may run with `<Class>` as `cls` or with the caller's `self` passed in.
                    resolve(attribute, hit, [owner, *([walk.head] if walk.head not in (None, owner) else [])])
        return found

    def roots_of(owner: str, family: list[ast.ClassDef]) -> list[_Walk]:
        def walks(name: str, hit: _Found) -> list[_Walk]:
            return [_Walk(node, hit.definer.name, owner) for node in hit.nodes]

        # Every member the framework calls with no reference in a test body: the hooks, `run`, `debug`, an overridden
        # `__init__` (the loader builds each test through it) and any other member that `unittest.TestCase` names or a dunder.
        called = (walk for name, hit in winning(owner).items()
                  if name in TESTCASE_NAMES or (name.startswith("__") and name.endswith("__")) for walk in walks(name, hit))
        return [*imported, *called, *(_Walk(inner, node.name, owner) for node in family for inner in _class_level_of(node))]

    reached: list[str] = []
    for owner, listed in tests.items():
        if owner not in classes:
            continue
        family = lineage(owner)
        shared = roots_of(owner, family)
        if listed is None:
            if _hit(closure([*shared, *(_Walk(node, node.name, owner) for node in family)], family), changed, wanted,
                    loadable):
                reached.append(owner)
            continue
        for test in listed:
            hit = winning(owner).get(test)
            roots = [_Walk(node, hit.definer.name, owner) for node in hit.nodes] if hit is not None else []
            if _hit(closure([*shared, *roots], family), changed, wanted, loadable):
                reached.append(f"{owner}.{test}")
    return reached


def _runs_through(family: list[ast.ClassDef], owner: str, test: str, classes: Mapping[str, ast.ClassDef],
                  seen: tuple[str, ...] = ()) -> bool:
    """Whether the lookup of `test` through `family` runs the body that `owner` defines: `owner` is the first class that defines
    it, or each nearer class that defines it calls `super().<test>` and so goes on to a farther one, or calls `<Class>.<test>`
    and so runs what `<Class>` resolves to (a call to a class already followed runs nothing new). The walk of the family stops
    at a nearer class that calls neither."""
    seen = (*seen, family[0].name)
    for node in family:
        if test not in (defined := _members(node)):
            continue
        if node.name == owner:
            return True
        reads = [_Reads(member, classes) for member in defined[test]]
        for read in reads:
            for called, attribute in sorted(read.qualified):
                if attribute == test and called not in seen and (
                        called == owner or _runs_through(_lineage(classes, called), owner, test, classes, seen)):
                    return True
        if not any(test in read.supers for read in reads):
            return False
    return False


def inheritors(work_text: str, owner: str, test: str, tests: Mapping[str, list[str] | None]) -> list[str]:
    """The cases of the in-file descendants of `owner` that run its test method `test`: `<Class>.<test>`, or `<Class>` for a
    descendant whose tests cannot be listed. A descendant that inherits it, or overrides it and calls `super().<test>` or
    `<Class>.<test>`, is one; a class that overrides it without such a call, directly or through a nearer base of the
    file, is left out."""
    classes = _classes(ast.parse(work_text))
    found: list[str] = []
    for name, listed in tests.items():
        if name == owner or name not in classes:
            continue
        if not _runs_through(_lineage(classes, name), owner, test, classes):
            continue
        if listed is None:
            found.append(name)
        elif test in listed:
            found.append(f"{name}.{test}")
    return found


def _is_test_method(node: ast.stmt) -> bool:
    return isinstance(node, FUNCTIONS) and node.name.startswith("test")


def _member_units(node: ast.ClassDef) -> tuple[dict[str, list[str]], list[str]]:
    """The non-test members of a class by name (def, class, assignment target) with each one's text, and the texts of the
    class-level statements that bind no name. A test method is left out: `touched_cases` measures it by line."""
    named: dict[str, list[str]] = {}
    plain: list[str] = []
    for member in node.body:
        if _is_test_method(member):
            continue
        if isinstance(member, DEFINITIONS):
            names = [member.name]
        elif isinstance(member, ast.Assign | ast.AnnAssign | ast.AugAssign):
            names = _stores(member)
        else:
            names = []
        for name in names:
            named.setdefault(name, []).append(ast.dump(member))
        if not names:
            plain.append(ast.dump(member))
    return named, plain


def _header_text(node: ast.ClassDef) -> list[str]:
    return [ast.dump(inner) for inner in (*node.bases, *node.keywords, *node.decorator_list)]


def changed_members(base_text: str, work_text: str, owner: str) -> frozenset[str] | str:
    """The non-test members `work_text` adds to or edits in the class `owner`, or the reason the whole class is measured."""
    try:
        base_tree, work_tree = ast.parse(base_text), ast.parse(work_text)
    except SyntaxError as error:
        return f"does not parse: {error.msg}"
    base_classes, work_classes = _classes(base_tree), _classes(work_tree)
    if owner not in base_classes or owner not in work_classes:
        return f"the class `{owner}` is new or removed"
    base_class, work_class = base_classes[owner], work_classes[owner]
    if _header_text(base_class) != _header_text(work_class):
        return f"the header of `{owner}` is changed"
    base, base_plain = _member_units(base_class)
    work, work_plain = _member_units(work_class)
    if base_plain != work_plain:
        return f"a class-level statement of `{owner}` that binds no name is changed"
    class_level = {inner.id for statement in _class_level_of(base_class) for inner in ast.walk(statement)
                   if isinstance(inner, ast.Name) and isinstance(inner.ctx, ast.Load)}
    edited: set[str] = set()
    for name, texts in base.items():
        if work.get(name) == texts:
            continue
        if name not in work:
            return f"the member `{name}` of `{owner}` is removed"
        if (name.startswith("__") and name.endswith("__")) or name in TESTCASE_NAMES:
            return f"the member `{name}` that unittest.TestCase names or a dunder is edited"
        if len(texts) > 1 or len(work[name]) > 1:
            return f"the member `{name}` of `{owner}` is rebound"
        if name in class_level:
            return f"the edited member `{name}` is read by a class-level statement of `{owner}`"
        edited.add(name)
    added = frozenset(work) - frozenset(base)
    base_family, work_family = _lineage(base_classes, owner), _lineage(work_classes, owner)
    inherited = {name for parent in work_family[1:] for name in _members(parent)}
    read: set[str] = set()
    for node in base_family:
        reads = _Reads(node, base_classes)
        read |= reads.attributes | reads.supers | {attribute for _owner, attribute in reads.qualified}
        read |= {inner.id for statement in _class_level_of(node) for inner in ast.walk(statement)
                 if isinstance(inner, ast.Name) and isinstance(inner.ctx, ast.Load)}
    for name in sorted(added):
        if (name.startswith("__") and name.endswith("__")) or name in TESTCASE_NAMES:
            return f"the member `{name}` that unittest.TestCase names or a dunder is added"
        if len(work[name]) > 1:
            return f"the added member `{name}` is bound twice"
        if name in inherited:
            return f"the added member `{name}` is defined by a base of `{owner}` in the file"
        if name in read:
            return f"the added member `{name}` is reached by the base text"
    if (added or edited) and (_globals(base_class) or _globals(work_class)):
        return f"a global rebinding in `{owner}`, which changes a member"
    return added | edited
