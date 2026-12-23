"""Shared support for the conformance suites.

Holds the fixture builders, the hermetic subprocess runner, the stub-`PATH`
bin, the shared report assertion, the rebinding cleanup and the S3 module
accessor that `test_conformance`, `test_conformance_checks` and
`test_conformance_registry` all reach for (D40). It declares no TestCase, so
it is support rather than a suite and is not listed as one.

Every run is environment-hermetic (D35): the child never inherits the caller's
environment, so no test can reach the network, the caller's credentials or a
tool the fixture did not place. HERMETIC_ENV points PATH at a stub bin holding
one exit-0 script per tool the contract names, except `git`, which is a link to
the real one (the never-rise check reads real history); a case that needs a
different tool outcome builds its own bin with make_stub_bin and overrides
PATH. The platform's pinned tools directory, `AGENT_PLATFORM_TOOLS`, passes
through as `git` does when the suite's environment has it, so the never-rise
check can run its pinned Ruff; no other inherited variable passes.

HERMETIC_ENV's HOME also holds the platform installation the resolver ladder
binds first — the committed manifest, host declaration and standards
directory, installed by the resolver family's own `install_home` (#147 D7). A
case that needs another manifest, declaration or none of the standards runs
under `platform_env` instead. HERMETIC_ENV's
PYTHONPATH is the recipe's, made absolute.

There are two seams. `run` starts the engine as a child process: the cases
about the process itself use it (the CI exit code, usage errors, stdout-only
output, the read-only checks and the validators). `run_in_process` calls
`conformance.main` in this process under the same hermetic environment and the
requested working directory, and answers the same (exit code, stdout, stderr):
the cases whose subject is the report use it, through `doctor`, because a child
costs an interpreter start-up and a full import of the engine each time. It
restores `os.environ` and the working directory, so nothing leaks between cases.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

from agent_tools.delivery import never_rise
from agent_tools.project_contract import conformance


REPO_ROOT = Path(__file__).resolve().parents[4]
STUB_TOOLS = ("codex-companion", "gh", "just")
INTEGRATION_REF = "refs/remotes/origin/main"
REAL_GIT = shutil.which("git")
if REAL_GIT is None:
    raise RuntimeError("conformance suites need git on PATH")


def make_stub_bin(directory: Path, exits: dict | None = None) -> str:
    """A bin directory holding one executable stub per STUB_TOOLS.

    Each stub prints nothing and exits 0 unless `exits` names a different code
    for it, so a fixture decides every tool outcome the engine can observe.
    `git` is the exception: the bin links the real one, so the engine reads
    the fixture repository's actual history.
    """
    directory.mkdir(parents=True, exist_ok=True)
    for tool in STUB_TOOLS:
        stub = directory / tool
        stub.write_text(f"#!/bin/sh\nexit {(exits or {}).get(tool, 0)}\n",
                        encoding="utf-8")
        stub.chmod(0o755)
    link = directory / "git"
    link.unlink(missing_ok=True)
    link.symlink_to(REAL_GIT)
    return str(directory)


# The resolver family's installer is the one home of the installed layout
# (#147 D7), so this module lends it to the conformance suites rather than
# copying it. Only the named helpers are imported, so no resolver TestCase
# enters a conformance suite's namespace.
from .test_resolve_project import (
    COMMITTED, MANIFEST, STANDARDS, install_home, mutated_manifest,
)

_HERMETIC_HOME = str(install_home(
    Path(tempfile.mkdtemp(prefix="conformance-home-")).resolve()))
HERMETIC_ENV = {
    "PATH": make_stub_bin(Path(tempfile.mkdtemp(prefix="conformance-bin-"))),
    "HOME": _HERMETIC_HOME,
    "TMPDIR": _HERMETIC_HOME,
    "LANG": "C",
    "GIT_CONFIG_NOSYSTEM": "1",
    # Absolute, so an engine child with its own `cwd` still imports the
    # package under test (parent D8). Outside a recipe this raises at import.
    "PYTHONPATH": os.pathsep.join(os.path.abspath(entry) for entry
                                  in os.environ["PYTHONPATH"].split(os.pathsep)),
    **({"AGENT_PLATFORM_TOOLS": os.environ["AGENT_PLATFORM_TOOLS"]}
       if "AGENT_PLATFORM_TOOLS" in os.environ else {}),
}


# A hang guard, not a speed limit: a hosted runner takes over a minute to run `doctor` here.
RUN_TIMEOUT_SECONDS = 300


def run(*args: str, env: dict | None = None,
        cwd: str | Path | None = None) -> tuple[int, str, str]:
    """One S1 subprocess run of the engine."""
    proc = subprocess.run(
        [sys.executable, "-m", "agent_tools.project_contract.conformance", *args],
        capture_output=True, text=True, timeout=RUN_TIMEOUT_SECONDS,
        env=HERMETIC_ENV if env is None else env, cwd=None if cwd is None else str(cwd),
    )
    return proc.returncode, proc.stdout, proc.stderr


def run_in_process(*args: str, env: dict | None = None,
                   cwd: str | Path | None = None) -> tuple[int, str, str]:
    """`run`'s answer without the child: `conformance.main` in this process.

    `os.environ` is replaced by `env` (HERMETIC_ENV by default) for the call and
    restored after it; the working directory is `cwd` for the call and restored
    after it. A `SystemExit` (the parser's usage exit) maps to its code.
    """
    out, err = io.StringIO(), io.StringIO()
    origin = os.getcwd()
    code: object
    with mock.patch.dict(os.environ, HERMETIC_ENV if env is None else env, clear=True), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            if cwd is not None:
                os.chdir(cwd)
            code = conformance.main(list(args))
        except SystemExit as stop:
            code = stop.code
        finally:
            os.chdir(origin)
    return (0 if code is None else code if isinstance(code, int) else 1), out.getvalue(), err.getvalue()


@contextlib.contextmanager
def fixture():
    """A temporary directory, as a Path."""
    with tempfile.TemporaryDirectory() as tmp:
        yield Path(tmp)


def doctor(case, root, *extra: str, env: dict | None = None) -> tuple[dict, dict]:
    """One `doctor` run: asserts exit 0, returns (report, {check id: check}).

    Tasks 2-7 read every check through this, so no case re-spells the run, the
    exit assertion or the id index.
    """
    code, out, err = run_in_process("run", "--purpose", "doctor", "--repo-root", str(root),
                                    *extra, env=env)
    case.assertEqual(code, 0, err)
    report = json.loads(out)
    return report, {c["id"]: c for c in report["checks"]}


CLEAN_MAP = """# Context Map

## Areas

| Area | Context file | Gist | governs |
|---|---|---|---|
| Fixture | [CONTEXT](./fixture-CONTEXT.md) | The fixture area | `.agents/project.json` |

## Terms

| Term | Area |
|---|---|
"""
CLEAN_AREA = """---
area: Fixture
budget: 20 lines
---

# Fixture
"""


def write_clean_map(target: Path) -> None:
    """A lint-clean context map at `target`, and its area file beside it."""
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(CLEAN_MAP, encoding="utf-8")
    (target.parent / "fixture-CONTEXT.md").write_text(CLEAN_AREA, encoding="utf-8")


def git(root: Path, *args: str) -> str:
    """One fixture git call under `root`; its stdout.

    The environment drops every repository-selection variable and pins the
    configuration and identity, so no inherited setting redirects a write.
    """
    env = {key: value for key, value in os.environ.items()
           if key not in never_rise.SELECTION_VARIABLES}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
               GIT_AUTHOR_NAME="fixture", GIT_COMMITTER_NAME="fixture",
               GIT_AUTHOR_EMAIL="fixture@example.invalid",
               GIT_COMMITTER_EMAIL="fixture@example.invalid")
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                          text=True, timeout=60, check=True, env=env).stdout


def commit_all(root: Path, message: str) -> None:
    """Commit every change under `root` as one commit."""
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)


def make_root(tmp: Path) -> Path:
    """A temporary project root a clean `doctor` run passes on.

    The committed contract, its instruction source and both projection targets
    are copied byte-for-byte, every directory a knowledge path names is
    created (a file-shaped one as an empty file, except the selected context
    map: a `CONTEXT-MAP.md` entry holds a lint-clean map with its area file
    beside it), and the root ignore file covers `.agents/runtime/`, so a
    fixture refuses only for the mutation a case applies to it. The root is a
    committed repository on `main` whose integration ref is its only commit, so
    the never-rise check finds a merge base level with the head.
    """
    root = tmp / "project"
    (root / ".agents" / "instructions").mkdir(parents=True)
    contract = json.loads(
        (REPO_ROOT / ".agents/project.json").read_text(encoding="utf-8")
    )
    if contract.get("projections"):
        for relative in (".agents/project.json", ".agents/instructions/bootstrap.md",
                         "AGENTS.md", "CLAUDE.md"):
            shutil.copy2(REPO_ROOT / relative, root / relative)
    else:
        bootstrap = "# Project invariants — fixture\n"
        (root / ".agents/instructions/bootstrap.md").write_text(bootstrap, encoding="utf-8")
        (root / "AGENTS.md").write_text(
            "<!-- generated by resolve-project from .agents/instructions/bootstrap.md "
            "(project schema 2). Do not edit; edit the source and run "
            "`resolve-project write-projections`. -->\n\n" + bootstrap,
            encoding="utf-8",
        )
        (root / "CLAUDE.md").write_text("@.agents/instructions/bootstrap.md\n", encoding="utf-8")
        contract["projections"] = [
            {"id": "codex.entry", "agent": "codex", "kind": "generated_file",
             "target": "AGENTS.md", "source": ".agents/instructions/bootstrap.md"},
            {"id": "claude.entry", "agent": "claude", "kind": "managed_import",
             "target": "CLAUDE.md", "source": ".agents/instructions/bootstrap.md"},
        ]
        (root / ".agents/project.json").write_text(
            json.dumps(contract, indent=2) + "\n", encoding="utf-8",
        )
    paths = contract["bindings"]["paths"]
    for member in ("context", "standards", "architecture", "operations",
                   "hints", "rejections"):
        for entry in paths[member]:
            target = root / entry
            if target.exists():  # a member that names an already copied file
                continue
            if target.suffix:
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.name == "CONTEXT-MAP.md":
                    write_clean_map(target)
                else:
                    target.touch()
            else:
                target.mkdir(parents=True)
    (root / ".gitignore").write_text(".agents/runtime/\n", encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    commit_all(root, "fixture")
    git(root, "update-ref", INTEGRATION_REF, "HEAD")
    return root


def load_module():
    """The engine module, `agent_tools.project_contract.conformance`, for the S3 seams."""
    return conformance


class ReportAssertions:
    """One assertion both report suites share: the engine's own output, judged
    by the very schema every consumer checks a report against."""

    def assert_validates(self, report: dict) -> None:
        with fixture() as tmp:
            path = tmp / "report.json"
            path.write_text(json.dumps(report), encoding="utf-8")
            code, out, _ = run("validate-report", "--input", str(path))
            self.assertEqual(code, 0, out)


class Rebinding:
    """Restore every module attribute a case replaces, so none leaks forward."""

    def rebind(self, owner, name, value):
        original = getattr(owner, name)
        self.addCleanup(setattr, owner, name, original)
        setattr(owner, name, value)


def platform_env(tmp: Path, manifest: object = COMMITTED, *,
                 declaration: object = COMMITTED,
                 standards: object = COMMITTED) -> dict:
    """HERMETIC_ENV with `HOME` at a platform installation built under `tmp`.

    `manifest`, `declaration` and `standards` are `install_home`'s override
    hooks, unchanged: `COMMITTED` copies the repository's manifest (or host
    declaration), `None` installs none, any other value is written in its
    place.
    """
    home = install_home(tmp / "home", manifest,
                        declaration=declaration, standards=standards)
    return {**HERMETIC_ENV, "HOME": str(home)}


class PlatformHome:
    """S3 cases run the ladder in this process, so `HOME` is pinned (#147 D7).

    In process the ladder loads the platform manifest from this process's own
    `$HOME/.agents/share`. Pinned to the hermetic installation, a case's
    outcome no longer depends on whether the machine has switched to a
    generation that installs the platform.
    """

    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.dict(os.environ, {"HOME": HERMETIC_ENV["HOME"]})
        patcher.start()
        self.addCleanup(patcher.stop)
