"""A JSON adapter to the .NET tool outlives neither its caller nor its logic-free shape.

ADR-system-007 keeps an adapter to the .NET tool logic-free: it runs the tool and
reads one JSON line. An adapter declares itself with a line of its module docstring
that reads, exactly, the sentence held in `MARKER` below (copy it from there). The
checker takes a root directory and reports every adapter that has no caller or that
holds logic, each finding naming the module. The real repository is expected to have
none.
"""

import ast
import os
import tempfile
import unittest
from pathlib import Path
from typing import NamedTuple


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


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def parse(text: str) -> ast.Module | None:
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError):
        return None


def is_adapter(text: str) -> bool:
    if MARKER not in text:
        return False
    tree = parse(text)
    doc = ast.get_docstring(tree) if tree else None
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
            base = node.module.split(".") if node.module else []
            if node.level:
                if node.level - 1 > len(package):
                    continue
                base = package[:len(package) - (node.level - 1)] + base
            names.add(".".join(base))
            names.update(".".join([*base, alias.name]) for alias in node.names)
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
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            loads = 0
            for inner in stmt.body:
                if not (is_docstring(inner) or isinstance(
                        inner, (ast.Assign, ast.AnnAssign, ast.Return, ast.Expr, *BANNED_NODES))):
                    found.append(f"{type(inner).__name__} statement at line {inner.lineno}")
                banned(inner)
                loads += sum(is_json_loads(n) for n in ast.walk(inner))
            if loads > 1:
                found.append(f"{loads} json.loads calls in {stmt.name} at line {stmt.lineno}")
        else:
            found.append(f"top-level {type(stmt).__name__} at line {stmt.lineno}")
    return found


def adapter_findings(root: Path) -> list[Finding]:
    files = python_files(root)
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
        for construct in logic_constructs(parse(text)):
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
        self.assertEqual([], adapter_findings(REPO_ROOT))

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
