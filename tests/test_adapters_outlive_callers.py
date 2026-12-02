"""A JSON adapter to the .NET tool outlives neither its caller nor its logic-free shape.

ADR-system-007 keeps an adapter to the .NET tool logic-free: it runs the tool and
reads one JSON line. An adapter declares itself with a line of its module docstring
that reads, exactly, the sentence held in `MARKER` below (copy it from there). The
checker takes a root directory and reports every adapter that has no caller or that
holds logic, each finding naming the module. The real repository is expected to have
none.
"""

import ast
import inspect
import io
import os
import subprocess
import tempfile
import tokenize
import unittest
from pathlib import Path
from typing import NamedTuple

from agent_tools.delivery.touched_tests import import_base


TIER = "fast"

REPO_ROOT = Path(__file__).resolve().parents[1]
MARKER = "JSON adapter to the .NET tool."


class Finding(NamedTuple):
    kind: str
    module: str
    message: str


SKIPPED_DIRS = ("node_modules", "result")  # `result*` is a prefix, hidden names start with "."
BANNED_NODES = (
    ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.With, ast.AsyncWith, ast.Match,
    ast.IfExp, ast.BoolOp, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp,
    ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
)
if hasattr(ast, "TryStar"):
    BANNED_NODES += (ast.TryStar,)
IMPORT_FORMS = (
    "import a.b.x, from a.b import x, from a.b.x import f, from . import x, from .x import f"
)


def python_files(root: Path) -> list[Path]:
    found = []
    for directory, names, files in os.walk(root):
        names[:] = sorted(
            n for n in names
            if not n.startswith(".") and n != SKIPPED_DIRS[0] and not n.startswith(SKIPPED_DIRS[1]))
        found.extend(Path(directory, f) for f in sorted(files) if f.endswith(".py"))
    return found


def tracked_python_files(root: Path) -> list[Path]:
    """The `.py` files git tracks under `root`, so an untracked scratch file is no caller."""
    listing = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"], check=True, capture_output=True).stdout
    found = []
    for name in sorted(listing.decode("utf-8").split("\0")):
        parts = Path(name).parts
        if (name.endswith(".py") and (root / name).is_file()
                and not any(p.startswith(".") or p == SKIPPED_DIRS[0] or p.startswith(SKIPPED_DIRS[1])
                            for p in parts[:-1])):
            found.append(root / name)
    return found


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def parse(text: str) -> ast.Module | None:
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError):
        return None


def leading_docstring(text: str) -> str | None:
    """The module docstring; for source that does not parse, read from its leading string tokens."""
    tree = parse(text)
    if tree is not None:
        return ast.get_docstring(tree)
    pieces = []
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type == tokenize.STRING:
                pieces.append(ast.literal_eval(token.string))
            elif token.type not in (tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE,
                                    tokenize.ENCODING):
                break
    except (tokenize.TokenError, SyntaxError, ValueError):
        pass
    if not pieces or not all(isinstance(piece, str) for piece in pieces):
        return None
    return inspect.cleandoc("".join(pieces))


def is_adapter(text: str) -> bool:
    if MARKER not in text:
        return False
    doc = leading_docstring(text)
    return doc is not None and MARKER in (line.strip() for line in doc.splitlines())


def module_parts(root: Path, path: Path) -> list[str]:
    """The dotted-name parts of `path` relative to `python/` (or the root outside it)."""
    parts = list(path.relative_to(root).with_suffix("").parts)
    if parts[0] == "python":
        parts = parts[1:]
    return parts[:-1] if parts[-1] == "__init__" else parts


def is_test_file(root: Path, path: Path) -> bool:
    rel = path.relative_to(root)
    return "tests" in rel.parts[:-1] or path.name.startswith("test_")


def imported_names(root: Path, path: Path, tree: ast.Module) -> set[str]:
    """Every dotted name `tree` imports, and each `from` module joined with its names."""
    package = module_parts(root, path)
    if path.name != "__init__.py":
        package = package[:-1]
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = import_base(node, ".".join(package))
            if module is None:
                continue
            names.add(module)
            names.update(f"{module}.{alias.name}" if module else alias.name for alias in node.names)
    return names


def has_caller(root: Path, adapter: Path, dotted: str, candidates: list[Path]) -> bool:
    last = dotted.rsplit(".", 1)[-1]
    for path in candidates:
        if path == adapter or is_test_file(root, path):
            continue
        text = read(path)
        if last not in text:
            continue
        tree = parse(text)
        if tree is None:
            continue
        for name in imported_names(root, path, tree):
            if name == dotted or name.startswith(dotted + "."):
                return True
    return False


def is_json_loads(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "loads" and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "json")


def is_docstring(node: ast.stmt) -> bool:
    return (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str))


PERMITTED_CALLS = ("json.loads", "subprocess.run", "subprocess.check_output", "str", "os.fspath")
PLAIN_EXPRESSIONS = (
    ast.Name, ast.Attribute, ast.Constant, ast.List, ast.Tuple, ast.Dict, ast.JoinedStr,
    ast.FormattedValue, ast.keyword, ast.Load, ast.Store)


def dotted_call_name(node: ast.Call) -> str:
    names = []
    func = node.func
    while isinstance(func, ast.Attribute):
        names.append(func.attr)
        func = func.value
    return ".".join([func.id, *reversed(names)]) if isinstance(func, ast.Name) else ""


def expression_constructs(node: ast.AST | None, calls: bool) -> list[str]:
    """Each node of an expression that is no plain value and no call of a permitted tool function."""
    found = []
    for inner in ast.walk(node) if node is not None else ():
        if isinstance(inner, ast.Call):
            if not calls or dotted_call_name(inner) not in PERMITTED_CALLS:
                found.append(f"call of {dotted_call_name(inner) or 'an expression'} at line {inner.lineno}")
        elif not isinstance(inner, PLAIN_EXPRESSIONS):
            found.append(f"{type(inner).__name__} expression at line {inner.lineno}")
    return found


def statement_constructs(stmt: ast.stmt, calls: bool) -> list[str]:
    """The construct findings of one assignment, return or expression statement."""
    if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
        return expression_constructs(stmt.value, calls)
    if isinstance(stmt, ast.Return):
        value = stmt.value
        if value is None or isinstance(value, (ast.Name, ast.Constant)) or is_json_loads(value):
            return expression_constructs(value, calls)
        return [f"return of a {type(value).__name__} that is not the json.loads result "
                f"at line {stmt.lineno}"]
    return expression_constructs(stmt.value, calls)


def result_misuse(func: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """Each json.loads result that is used beyond being returned unchanged.

    A json.loads call is the whole value of a return, or the whole value of an assignment to
    one name; that name is then only ever returned bare. Anything else transforms the result.
    """
    returns = [n for n in ast.walk(func) if isinstance(n, ast.Return)]
    returned_bare = {id(n.value) for n in returns if isinstance(n.value, ast.Name)}
    whole = {id(n.value) for n in returns if is_json_loads(n.value)}
    bound: set[str] = set()
    for node in ast.walk(func):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and is_json_loads(node.value):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if len(targets) == 1 and isinstance(targets[0], ast.Name):
                whole.add(id(node.value))
                bound.add(targets[0].id)
    found = []
    for node in ast.walk(func):
        if is_json_loads(node) and id(node) not in whole:
            found.append(f"json.loads result used beyond a bare return at line {node.lineno}")
        elif (isinstance(node, ast.Name) and node.id in bound and isinstance(node.ctx, ast.Load)
                and id(node) not in returned_bare):
            found.append(f"json.loads result {node.id} used beyond a bare return at line {node.lineno}")
    return found


def logic_constructs(tree: ast.Module) -> list[str]:
    """Each construct beyond docstring, imports, constants and logic-free defs."""
    found = []

    def banned(node: ast.AST):
        for inner in ast.walk(node):
            if isinstance(inner, BANNED_NODES):
                found.append(f"{type(inner).__name__} at line {inner.lineno}")

    for stmt in tree.body:
        if is_docstring(stmt) or isinstance(stmt, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            banned(stmt)
            found.extend(statement_constructs(stmt, calls=False))
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            loads = 0
            for inner in stmt.body:
                if is_docstring(inner):
                    continue
                if isinstance(inner, (ast.Assign, ast.AnnAssign, ast.Return, ast.Expr)):
                    found.extend(statement_constructs(inner, calls=True))
                else:
                    if not isinstance(inner, BANNED_NODES):
                        found.append(f"{type(inner).__name__} statement at line {inner.lineno}")
                    banned(inner)
                loads += sum(is_json_loads(n) for n in ast.walk(inner))
            if loads > 1:
                found.append(f"{loads} json.loads calls in {stmt.name} at line {stmt.lineno}")
            found.extend(result_misuse(stmt))
        else:
            found.append(f"top-level {type(stmt).__name__} at line {stmt.lineno}")
    return found


def adapter_findings(root: Path, files: list[Path] | None = None) -> list[Finding]:
    files = python_files(root) if files is None else files
    findings = []
    for adapter in files:
        text = read(adapter)
        if not is_adapter(text):
            continue
        rel = adapter.relative_to(root)
        parts = module_parts(root, adapter)
        dotted = ".".join(parts)
        if rel.parts[0] != "python":
            findings.append(Finding(
                "unresolvable", str(rel),
                f"{rel} is an adapter outside python/, so it has no resolvable caller"))
        elif not has_caller(root, adapter, dotted, files):
            findings.append(Finding(
                "no-caller", dotted,
                f"{dotted} ({rel}) is imported by no non-test module (accepted forms: "
                f"{IMPORT_FORMS})"))
        tree = parse(text)
        if tree is None:
            try:
                ast.parse(text)
            except (SyntaxError, ValueError) as error:
                findings.append(Finding(
                    "unparsable", dotted,
                    f"{dotted} ({rel}) declares itself an adapter but does not parse: {error}"))
            continue
        for construct in logic_constructs(tree):
            findings.append(Finding(
                "logic", dotted, f"{dotted} ({rel}) holds logic: {construct}"))
    return findings


class AdaptersOutliveCallersTest(unittest.TestCase):
    def plant(self, files: dict[str, str]) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return root

    def test_the_real_repository_has_no_findings(self):
        self.assertEqual([], adapter_findings(REPO_ROOT, tracked_python_files(REPO_ROOT)))

    def test_planted_adapter_without_a_caller_is_named(self):
        root = self.plant({
            "python/agent_tools/system/widget_adapter.py": ADAPTER_OK,
            "python/agent_tools/system/other.py": '"""Other."""\n',
            "tests/test_widget_adapter.py": "from agent_tools.system import widget_adapter\n",
        })
        findings = adapter_findings(root)
        self.assertEqual(
            [("no-caller", "agent_tools.system.widget_adapter")],
            [(f.kind, f.module) for f in findings], findings)

    def test_planted_adapter_with_logic_is_named_with_its_construct(self):
        root = self.plant({
            "python/agent_tools/system/widget_adapter.py": ADAPTER_WITH_IF,
            "python/agent_tools/system/user.py": "from .widget_adapter import run\n",
        })
        findings = adapter_findings(root)
        self.assertEqual(
            [("logic", "agent_tools.system.widget_adapter")],
            [(f.kind, f.module) for f in findings], findings)
        self.assertIn("If", findings[0].message)

    def logic_kinds(self, adapter_text: str) -> list[tuple[str, str]]:
        root = self.plant({
            "python/agent_tools/system/widget_adapter.py": adapter_text,
            "python/agent_tools/system/user.py": "from .widget_adapter import run\n",
        })
        return sorted({(f.kind, f.module) for f in adapter_findings(root)})

    def test_a_branch_free_transformation_of_the_result_is_named(self):
        logic = [("logic", "agent_tools.system.widget_adapter")]
        for change in (
                ("json.loads(out.stdout)", "sorted(json.loads(out.stdout))"),
                ("json.loads(out.stdout)", "json.loads(out.stdout)[0]"),
                ("json.loads(out.stdout)", "json.loads(out.stdout) + [1]"),
                ("json.loads(out.stdout)", "len(json.loads(out.stdout))"),
                ("json.loads(out.stdout)", "{**json.loads(out.stdout)}")):
            with self.subTest(change=change[1]):
                self.assertEqual(logic, self.logic_kinds(ADAPTER_OK.replace(*change)))
        self.assertEqual([], self.logic_kinds(ADAPTER_OK))

    def test_a_branch_free_transformation_kept_in_a_name_is_named(self):
        text = ADAPTER_OK.replace(
            "    return json.loads(out.stdout)\n",
            "    data = json.loads(out.stdout)\n    data = sorted(data)\n    return data\n")
        self.assertEqual([("logic", "agent_tools.system.widget_adapter")], self.logic_kinds(text))

    def test_a_permitted_call_or_attribute_on_the_result_is_named(self):
        logic = [("logic", "agent_tools.system.widget_adapter")]
        for body in (
                "    text = str(json.loads(out.stdout))\n    return text\n",
                "    data = json.loads(out.stdout).items\n    return data\n",
                "    data = json.loads(out.stdout)\n    data = str(data)\n    return data\n",
                "    data = json.loads(out.stdout)\n    return str(data)\n",
                "    return str(json.loads(out.stdout))\n",
                "    return json.loads(out.stdout).items\n"):
            with self.subTest(body=body):
                text = ADAPTER_OK.replace("    return json.loads(out.stdout)\n", body)
                self.assertEqual(logic, self.logic_kinds(text))
        kept = ADAPTER_OK.replace(
            "    return json.loads(out.stdout)\n",
            "    data = json.loads(out.stdout)\n    return data\n")
        self.assertEqual([], self.logic_kinds(kept))

    def test_a_call_in_a_module_level_assignment_is_named(self):
        text = ADAPTER_OK.replace("\n\ndef run", "\nTOOLS = sorted([\"widget\"])\n\n\ndef run")
        self.assertEqual([("logic", "agent_tools.system.widget_adapter")], self.logic_kinds(text))

    def test_a_relative_import_climbing_to_the_top_of_the_package_is_no_caller(self):
        for level in ("...", "...."):
            with self.subTest(level=level):
                root = self.plant({
                    "python/agent_tools/system/widget_adapter.py": ADAPTER_OK,
                    "python/agent_tools/system/user.py":
                        f"from {level}agent_tools.system.widget_adapter import run\n",
                })
                self.assertEqual(
                    [("no-caller", "agent_tools.system.widget_adapter")],
                    [(f.kind, f.module) for f in adapter_findings(root)])

    def test_a_relative_import_resolves_only_within_its_package(self):
        def base(source: str, package: str):
            return import_base(ast.parse(source).body[0], package)
        self.assertEqual("a.b.x", base("from .x import f", "a.b"))
        self.assertEqual("a.x", base("from ..x import f", "a.b"))
        self.assertIsNone(base("from ...x import f", "a.b"))
        self.assertIsNone(base("from ..x import f", "a"))
        self.assertIsNone(base("from .x import f", ""))
        self.assertEqual("os.path", base("from os.path import join", ""))

    def test_an_untracked_file_is_no_caller_in_the_real_repository_scan(self):
        root = self.plant({
            "python/agent_tools/system/widget_adapter.py": ADAPTER_OK,
            "scratch.py": "from agent_tools.system import widget_adapter\n",
        })
        subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
        subprocess.run(
            ["git", "-C", str(root), "add", "python/agent_tools/system/widget_adapter.py"],
            check=True)
        self.assertEqual(
            [("no-caller", "agent_tools.system.widget_adapter")],
            [(f.kind, f.module) for f in adapter_findings(root, tracked_python_files(root))])
        self.assertEqual([], adapter_findings(root))

    def test_a_syntax_error_after_the_marker_docstring_is_named_with_its_file(self):
        root = self.plant({
            "python/agent_tools/system/widget_adapter.py": ADAPTER_OK + "\ndef broken(:\n",
            "python/agent_tools/system/user.py": "from .widget_adapter import run\n",
        })
        findings = adapter_findings(root)
        self.assertEqual(
            [("unparsable", "agent_tools.system.widget_adapter")],
            [(f.kind, f.module) for f in findings], findings)
        self.assertIn("widget_adapter.py", findings[0].message)

    def test_a_syntax_error_in_a_file_without_the_marker_is_not_named(self):
        root = self.plant({"python/agent_tools/system/other.py": '"""Other."""\ndef broken(:\n'})
        self.assertEqual([], adapter_findings(root))


ADAPTER_OK = f'''"""Runs widget.

{MARKER}
"""

import json
import subprocess


def run(path):
    """Run it."""
    out = subprocess.run(["widget", path], check=True, capture_output=True, text=True)
    return json.loads(out.stdout)
'''

ADAPTER_WITH_IF = ADAPTER_OK.replace(
    "    return json.loads(out.stdout)\n",
    "    if not out.stdout:\n        return None\n    return json.loads(out.stdout)\n")


if __name__ == "__main__":
    unittest.main()
