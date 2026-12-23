"""Contract tests for `resolve-project` (`agent_tools.project_contract.resolve_project`).

Runs the resolver's command line against temporary repository roots and parses
its stdout, the seam established by test_resolve_bindings.py. `run` runs it in this process (`_inprocess_cli`, issue
612); `run_child` and `run_with_path` run it as a real child process, and
`ProcessWiringTest` pins that a child's exit code, stdout and stderr are the
in-process run's. The resolver is imported in process only by the cases
whose seam no subprocess run can reach — the generic failure wrapper, the
emit-side non-finite guard (both through the shared `load_module` below) and
the public `resolve()` seam (`PublicResolveTest`, #279).

This file is also the resolver family's fixture module. The platform-era cases
live beside it — `test_resolve_platform.py` for the manifest gate and the
contract's `platform` interval, `test_resolve_platform_status.py` for the
`platform-status` subcommand and its fleet view — because this file is the
review package's binding member. They import the helpers below rather than
restating them, and no `TestCase` crosses over, so no file collects another's
tests.
"""

from __future__ import annotations

import contextlib
import copy
import functools
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agent_tools.project_contract import adopt_apply, agent_platform, resolve_project

from ._inprocess_cli import run_module
from .locked_workflow_fixture import EXPECTED_LOCKED_WORKFLOW, EXPECTED_WORKFLOW

MANIFEST = Path(__file__).resolve().parents[1] / "platform-manifest.json"
DECLARATION = Path(__file__).resolve().parents[1] / "host-declaration.json"
STANDARDS = Path(__file__).resolve().parents[1] / "standards"
REPO_ROOT = Path(__file__).resolve().parents[4]
EVAL_FIXTURE = REPO_ROOT / "home/common/agent-skills/evals/fixture-repo"
RELEASE_FIXTURES = REPO_ROOT / "tests/fixtures/release"

# `install_home`'s default: copy the committed manifest verbatim. A distinct
# sentinel because `None` already means "install no manifest at all".
COMMITTED = object()

CAPABILITY_NAMES = (
    "tracker", "worktrees", "knowledge.context", "knowledge.standards",
    "knowledge.architecture", "knowledge.hints", "verification",
    "review.plan", "review.code", "release",
)
# `capabilities.release` is derived from the `release` member (D1), never
# authored: an authored contract carries these nine, a resolved snapshot all
# ten.
AUTHORED_CAPABILITY_NAMES = tuple(
    name for name in CAPABILITY_NAMES if name != "release")
BINDING_NAMESPACES = ("vcs", "tracker", "paths", "commands", "workflow")
CAPABILITY_STATES = ("available", "unsupported", "blocked")


def install_home(home: Path, manifest: object = COMMITTED, *,
                 declaration: object = COMMITTED,
                 standards: object = COMMITTED) -> Path:
    """Populate `home` as the platform installation the resolver reads (D23).

    Every invocation in this suite runs under a temporary `HOME`, so the
    manifest has to be materialized there: the resolver loads it from
    `$HOME/.agents/share`, with no fallback path.

    `manifest` is the override hook: `COMMITTED` copies the repository's own
    manifest byte for byte, `None` installs none at all, a `str` is written
    verbatim (for the malformed-JSON cases) and anything else is serialized as
    JSON.

    `declaration` is the third hook, for the host agent-slot declaration at
    `$HOME/.agents/share/host-declaration.json` (#150 D24), with `manifest`'s
    semantics: `COMMITTED` copies the repository's own declaration, `None`
    installs none, a `str` is written verbatim and anything else as JSON.

    `standards` is the fourth hook, for the platform standards directory at
    `$HOME/.agents/standards`: `COMMITTED` copies the repository's own
    `standards` tree (replacing any existing copy), `None` installs none.
    """
    share = home / ".agents" / "share"
    share.mkdir(parents=True, exist_ok=True)
    target = share / "platform-manifest.json"
    target.unlink(missing_ok=True)
    if manifest is COMMITTED:
        shutil.copy(MANIFEST, target)
    elif manifest is None:
        pass
    elif isinstance(manifest, str):
        target.write_text(manifest, encoding="utf-8")
    else:
        target.write_text(json.dumps(manifest), encoding="utf-8")
    declared = share / "host-declaration.json"
    declared.unlink(missing_ok=True)
    if declaration is COMMITTED:
        shutil.copy(DECLARATION, declared)
    elif declaration is None:
        pass
    elif isinstance(declaration, str):
        declared.write_text(declaration, encoding="utf-8")
    else:
        declared.write_text(json.dumps(declaration), encoding="utf-8")
    installed = home / ".agents" / "standards"
    if installed.exists():
        shutil.rmtree(installed)
    if standards is COMMITTED:
        shutil.copytree(STANDARDS, installed)
    return home


def make_home(manifest: object = COMMITTED) -> Path:
    return install_home(Path(tempfile.mkdtemp()).resolve(), manifest)


def registry(*entries: dict) -> dict:
    """The fleet registry document naming `entries`, in the order given.

    The file's shape is the design's, not the reader's: two members, and each
    entry closed on `{project_id, root}` plus the one optional
    `branch_override` (D18; issue 363 D3). `adopt-project verify --register`
    writes it; the suite stages this file by hand so the read side is
    exercised apart from its writer.
    """
    return {"schema_version": 1, "projects": list(entries)}


def install_registry(home: Path, content: object) -> Path:
    """Write `$HOME/.agents/state/fleet/registry.json` and return its path.

    A `str` is written verbatim, for the malformed cases; anything else is
    serialized as JSON.
    """
    path = home / ".agents" / "state" / "fleet" / "registry.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, str):
        path.write_text(content, encoding="utf-8")
    else:
        path.write_text(json.dumps(content), encoding="utf-8")
    return path


def committed_manifest() -> dict:
    return json.loads(MANIFEST.read_text("utf-8"))


def mutated_manifest(**changes: object) -> dict:
    manifest = committed_manifest()
    manifest.update(changes)
    return manifest


MANIFEST_MEMBERS = (
    "schema_version", "platform_version", "project_schema_versions",
    "resolved_schema_version", "migrations", "deprecations", "removals",
)
SUBCOMMANDS = ("resolve", "check-projections", "write-projections",
               "platform-status")


def run(*args: str, home: Path, cwd: Path | None = None) -> tuple[int, str, str]:
    """The resolver's command line run in this process (issue 612)."""
    proc = run_module("agent_tools.project_contract.resolve_project", args,
                      env={**os.environ, "HOME": str(home)}, cwd=cwd)
    return proc.returncode, proc.stdout, proc.stderr


def run_child(*args: str, home: Path) -> tuple[int, str, str]:
    """The resolver as a real child process, for the process wiring itself."""
    proc = subprocess.run(
        [sys.executable, "-m", "agent_tools.project_contract.resolve_project", *args],
        capture_output=True, text=True, timeout=60,
        env={**os.environ, "HOME": str(home)},
    )
    return proc.returncode, proc.stdout, proc.stderr


def git(root: Path, *args: str) -> str:
    """Run git in `root` with a hermetic identity and return its stdout."""
    proc = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True, text=True, timeout=60, check=True,
        env=dict(
            os.environ,
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_SYSTEM=os.devnull,
            GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
            GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
        ),
    )
    return proc.stdout


def tree_snapshot(root: Path) -> list[tuple[str, str, int | None]]:
    """Every path under `root` outside `.git`, with its type and file mtime.

    Directories are included so that creating an empty one is caught; `.git`
    is excluded because git's own bookkeeping is not the resolver's writing.
    """
    out = []
    for path in sorted(root.rglob("*")):
        if ".git" in path.relative_to(root).parts:
            continue
        kind = "d" if path.is_dir() else "f"
        out.append((
            str(path.relative_to(root)), kind,
            None if kind == "d" else path.stat().st_mtime_ns,
        ))
    return out


def assert_read_only(case: unittest.TestCase, root: Path,
                     expected_code: int, *args: str) -> None:
    """Assert the resolver invocation `args` writes nothing under `root`.

    Three independent witnesses, because each misses what the others catch:
    `git status --porcelain` bytes catch a tracked-content or index change, the
    recursive path/type set catches a created empty directory, and the file
    mtimes catch a rewrite with identical bytes (SF-001, AC-5).
    """
    git(root, "add", "-A")
    git(root, "commit", "--quiet", "-m", "fixture")
    before_status = git(root, "status", "--porcelain")
    before_tree = tree_snapshot(root)
    code, _, err = run(*args, "--repo-root", str(root), home=case.home)
    case.assertEqual(code, expected_code, err)
    case.assertEqual(git(root, "status", "--porcelain"), before_status)
    case.assertEqual(tree_snapshot(root), before_tree)


# P11: a pinned schema-2 contract, so a later change to this repository's own contract cannot move the suites.
SCHEMA_TWO_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "project-contract-schema-2.json"
# The snapshot the base resolver printed for that fixture, with the temp root spelled `<root>`.
def canonical_json(document: object) -> str:
    """The document's JSON text with sorted keys, so a scalar's type (`true` against `1`) is kept."""
    return json.dumps(document, sort_keys=True, separators=(",", ":"))


SCHEMA_TWO_SNAPSHOT = Path(__file__).resolve().parent / "fixtures" / "project-contract-schema-2.snapshot.json"


def source_contract() -> dict:
    return json.loads(SCHEMA_TWO_FIXTURE.read_text("utf-8"))


def without_review_commands(contract: dict) -> dict:
    """The contract with neither platform review command authored (#1450)."""
    commands = contract["bindings"]["commands"]
    commands.pop("codex-plan-review", None)
    commands.pop("codex-diff-review", None)
    return contract


def platform_entry(command_id: str, root: str) -> dict:
    """The snapshot entry the platform defines under `command_id`, at `root`."""
    return {"argv": list(agent_platform.PLATFORM_COMMANDS[command_id]["argv"]),
            "cwd": root, "env": []}


def forge_profile() -> dict:
    return json.loads(
        (RELEASE_FIXTURES / "github-release-profile.json").read_text("utf-8"))


def publication_free_profile() -> dict:
    return json.loads(
        (RELEASE_FIXTURES / "publication-free-profile.json").read_text("utf-8"))


WORKFLOW_ENTRY = {"id": "conformance.workflow", "kind": "conformance_workflow",
                  "target": ".github/workflows/conformance.yaml"}
WORKFLOW_TARGET = ".github/workflows/conformance.yaml"


def with_workflow_entry(contract: dict) -> dict:
    """A deep copy of `contract` with the conformance workflow entry appended."""
    contract = copy.deepcopy(contract)
    contract["projections"].append(copy.deepcopy(WORKFLOW_ENTRY))
    return contract


def codex_header(version: int) -> str:
    return (
        "<!-- generated by resolve-project from .agents/instructions/bootstrap.md "
        f"(project schema {version}). Do not edit; edit the source and run "
        "`resolve-project write-projections`. -->"
    )


CODEX_HEADER = codex_header(2)
MANAGED_LINE = "@.agents/instructions/bootstrap.md"


_INIT_TEMPLATE = tempfile.TemporaryDirectory()


@functools.cache
def _init_template() -> Path:
    """An empty `git init` checkout, made once per process and copied into every
    project root (issue 612, the #500 pattern)."""
    root = Path(_INIT_TEMPLATE.name).resolve() / "repo"
    root.mkdir()
    git(root, "init", "--quiet")
    return root


def make_project_root(contract: object | None = None, *,
                      projections: bool = True) -> Path:
    """A temp root holding a valid contract, its instruction source, and —
    unless `projections=False` — both projection targets rendered current.

    `resolve` refuses a drifted projection before it reaches anything else
    (D10), so a root without current targets would refuse for a reason no
    caller here means to exercise. Only the cases that must start from an
    unwritten state opt out.
    """
    # `.resolve()` because the platform temp dir is reached through a
    # symlink on macOS (/var -> /private/var) while the resolver's own
    # root is always the physical path; without it every `str(root)`
    # comparison below would compare two spellings of one directory.
    root = Path(tempfile.mkdtemp()).resolve()
    shutil.copytree(_init_template(), root, symlinks=True, dirs_exist_ok=True)
    (root / "home" / "common" / "agent-skills" / "standards").mkdir(parents=True)
    (root / "docs" / "standards").mkdir(parents=True)
    (root / ".out-of-scope").mkdir()
    (root / ".worktrees").mkdir()
    (root / ".agents" / "instructions").mkdir(parents=True)
    (root / ".agents" / "instructions" / "bootstrap.md").write_text(
        "# invariants\n", encoding="utf-8")
    if contract is None:
        contract = source_contract()
    if contract is not False:
        (root / ".agents" / "project.json").write_text(
            json.dumps(contract), encoding="utf-8")
    body = "# authored body\n"
    if projections:
        source = (root / ".agents" / "instructions" / "bootstrap.md").read_bytes()
        version = contract.get("schema_version") if isinstance(contract, dict) else None
        if isinstance(version, bool) or not isinstance(version, int):
            version = 2
        (root / "AGENTS.md").write_bytes(
            codex_header(version).encode() + b"\n\n" + source)
        body += MANAGED_LINE + "\n"
    (root / "CLAUDE.md").write_text(body, encoding="utf-8")
    return root


# The binding and capability member that project schema 2 retired. Tests that build a
# schema-1 contract name it through this constant.
RETIRED_MEMBER = "deploy"


def schema_one(contract: dict) -> dict:
    """The schema-1 form of the pinned contract: the two inert deploy members back,
    `schema_version` 1 and the 1.x platform interval. Platform 2.0.0 refuses such a
    contract; the only code that reads one is `adopt-project` (the
    `bindings-deploy.retire` migration) and the `platform-status` report."""
    out = json.loads(json.dumps(contract))
    out["schema_version"] = 1
    out["bindings"][RETIRED_MEMBER] = {"adapter": "none", "command": None, "config": {}}
    out["capabilities"][RETIRED_MEMBER] = {"support": "unsupported"}
    out["platform"] = {"min_inclusive": "1.0.0", "max_exclusive": "2.0.0"}
    return out


class CoAuthorMemberTest(unittest.TestCase):
    SCOPE = ("python/agent_tools", "home/common/agent-skills/skills", "home/common/agent-guidance",
             "home/common/claude-code")

    def test_only_the_resolver_names_the_co_author_member(self):
        found = []
        for scope in self.SCOPE:
            top = REPO_ROOT / scope
            self.assertTrue(top.is_dir(), scope)
            for directory, names, files in os.walk(top, followlinks=False):
                names[:] = [n for n in names if n != "__pycache__"]
                for name in files:
                    path = Path(directory) / name
                    if path.is_symlink() or not path.is_file():
                        continue
                    if b"co_authored_by" in path.read_bytes():
                        found.append(path.relative_to(REPO_ROOT).as_posix())
        self.assertEqual(sorted(found), ["python/agent_tools/project_contract/resolve_project.py",
                          "python/agent_tools/project_contract/schema_three.py"])

    def test_the_retired_member_is_written_false_and_is_a_schema_two_commit_member(self):
        self.assertEqual(dict(resolve_project.RETIRED_COMMIT_MEMBERS), {"co_authored_by": False})
        self.assertLessEqual(set(resolve_project.RETIRED_COMMIT_MEMBERS),
                             set(resolve_project.COMMIT_MEMBERS))


class SchemaTwoFixtureTest(unittest.TestCase):
    def test_the_fixture_is_schema_two_without_either_deploy_member(self):
        contract = source_contract()
        self.assertEqual(contract["schema_version"], 2)
        self.assertNotIn("deploy", contract["bindings"])
        self.assertNotIn("deploy", contract["capabilities"])

    def test_the_fixture_authors_no_platform_command(self):
        bindings = source_contract()["bindings"]
        self.assertTrue(set(agent_platform.PLATFORM_COMMANDS).isdisjoint(bindings["commands"]))
        self.assertEqual(bindings["workflow"]["review"],
                         {"plan": "codex-plan-review", "code": "codex-diff-review"})


class ResolverTestCase(unittest.TestCase):
    def setUp(self) -> None:
        # Every subcommand loads the installed manifest before it looks at the
        # repository (R1.3), so a case without one on disk would refuse
        # `resolver_failure` whatever else it meant to exercise.
        self.home = make_home()

    def set_manifest(self, manifest: object) -> None:
        """Replace this case's installed manifest with the fixture given."""
        install_home(self.home, manifest)

    def make_root(self, contract: object | None = None, *,
                  projections: bool = True) -> Path:
        return make_project_root(contract, projections=projections)

    def resolve(self, root: Path, *extra: str) -> tuple[int, object, str]:
        code, out, err = run("resolve", "--repo-root", str(root), *extra,
                             home=self.home)
        try:
            payload: object = json.loads(out)
        except json.JSONDecodeError:
            payload = None
        return code, payload, err

    def assert_refusal(self, code: int, payload: object, expected: str) -> dict:
        self.assertEqual(code, 2)
        self.assertIsInstance(payload, dict)
        self.assertEqual(sorted(payload), ["error"])
        self.assertNotIn("schema_version", payload)
        error = payload["error"]
        # D7: `reason_code` is a member of the error object exactly when the
        # code is `unsupported_schema`, and of no other refusal.
        self.assertEqual(
            sorted(error),
            ["code", "reason_code", "repair_id", "violations"]
            if expected == "unsupported_schema"
            else ["code", "repair_id", "violations"])
        self.assertEqual(error["code"], expected)
        self.assertTrue(error["violations"])
        pointers = [v["pointer"] for v in error["violations"]]
        self.assertEqual(pointers, sorted(pointers))
        for violation in error["violations"]:
            self.assertEqual(sorted(violation), ["message", "pointer"])
        return error


class SchemaTwoSnapshotPinTest(ResolverTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)

    def test_the_pinned_schema_two_fixture_resolves_to_the_stored_snapshot(self):
        root = self.make_root(source_contract())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        stub = make_stub_bin(("codex-companion", "gh", "git", "just"))
        self.addCleanup(shutil.rmtree, stub, ignore_errors=True)
        code, out, err = run_with_path(str(stub), "resolve", "--repo-root", str(root),
                                       home=self.home)
        self.assertEqual(code, 0, err)
        self.assertEqual(canonical_json(json.loads(out.replace(str(root), "<root>"))),
                         canonical_json(json.loads(SCHEMA_TWO_SNAPSHOT.read_text("utf-8"))))

    def test_the_snapshot_pin_tells_a_boolean_from_an_integer(self):
        stored = json.loads(SCHEMA_TWO_SNAPSHOT.read_text("utf-8"))
        changed = copy.deepcopy(stored)
        self.assertIs(stored["bindings"]["vcs"]["commit"]["signed"], True)
        changed["bindings"]["vcs"]["commit"]["signed"] = 1
        self.assertEqual(changed, stored)
        self.assertNotEqual(canonical_json(changed), canonical_json(stored))

    def test_the_stored_snapshot_has_the_schema_two_shape(self):
        stored = json.loads(SCHEMA_TWO_SNAPSHOT.read_text("utf-8"))
        self.assertEqual(stored["schema_version"], 2)
        self.assertEqual(sorted(stored["project"]), ["id", "name", "root"])
        self.assertIn("artifacts", stored["bindings"]["paths"])
        self.assertEqual(sorted(stored["bindings"]["vcs"]["commit"]),
                         ["co_authored_by", "signed"])
        self.assertNotIn("commit-environment", stored["bindings"]["commands"])


class SchemaTwoContractTest(ResolverTestCase):
    def test_schema_two_projections_carry_schema_two(self):
        root = self.make_root(source_contract())
        self.assertIn("(project schema 2)", (root / "AGENTS.md").read_text("utf-8"))
        code, _, err = run("check-projections", "--repo-root", str(root), home=self.home)
        self.assertEqual(code, 0, err)

    def test_schema_two_refuses_each_retired_member_as_not_part_of_the_schema(self):
        for pointer, repair in (("/bindings/deploy", "contract.bindings.member_unexpected"),
                                ("/capabilities/deploy", "contract.capabilities.member_unexpected")):
            with self.subTest(pointer=pointer):
                contract = source_contract()
                parent, name = pointer.strip("/").split("/")
                contract[parent][name] = {"adapter": "none", "command": None, "config": {}}
                code, payload, _ = self.resolve(self.make_root(contract))
                error = self.assert_refusal(code, payload, "invalid_contract")
                self.assertEqual([v["pointer"] for v in error["violations"]], [pointer])
                self.assertEqual(error["repair_id"], repair)

    def test_schema_one_is_unsupported(self):
        contract = source_contract()
        contract["schema_version"] = 1
        code, payload, _ = self.resolve(self.make_root(contract))
        error = self.assert_refusal(code, payload, "unsupported_schema")
        self.assertEqual(error["reason_code"], "project_schema_unsupported")


class SnapshotShapeTest(ResolverTestCase):
    def test_resolve_returns_exactly_six_top_level_members(self):
        code, snap, err = self.resolve(self.make_root())
        self.assertEqual(code, 0, err)
        self.assertEqual(
            sorted(snap),
            ["bindings", "capabilities", "production", "project", "release", "schema_version"])
        self.assertEqual(snap["production"], {"status": "not_declared"})
        self.assertEqual(sorted(snap["release"]), ["targets"])
        self.assertEqual(snap["schema_version"], 2)
        self.assertEqual(sorted(snap["project"]), ["id", "name", "root"])
        self.assertEqual(sorted(snap["bindings"]), sorted(BINDING_NAMESPACES))
        self.assertEqual(sorted(snap["capabilities"]), sorted(CAPABILITY_NAMES))
        for name, entry in snap["capabilities"].items():
            with self.subTest(capability=name):
                self.assertEqual(sorted(entry), ["reason_code", "repair_id", "state"])
                self.assertIn(entry["state"], CAPABILITY_STATES)

    def test_identity_is_copied_verbatim_from_the_source(self):
        root = self.make_root()
        code, snap, err = self.resolve(root)
        self.assertEqual(code, 0, err)
        self.assertEqual(snap["project"]["id"], "fagenorn/nix-config")
        self.assertEqual(snap["project"]["name"], "nix-config")
        self.assertEqual(snap["project"]["root"], str(root.resolve()))

    def test_unsupported_capabilities_carry_null_reason_and_repair(self):
        code, snap, err = self.resolve(self.make_root())
        self.assertEqual(code, 0, err)
        for name in ("knowledge.context", "knowledge.hints"):
            with self.subTest(capability=name):
                entry = snap["capabilities"][name]
                self.assertEqual(entry["state"], "unsupported")
                self.assertIsNone(entry["reason_code"])
                self.assertIsNone(entry["repair_id"])

    def test_committed_review_bindings_have_the_companion_shape(self):
        # Through the resolver (D16): bindings only, because capability state
        # follows the host's PATH, which lacks `codex-companion` in CI (D18).
        code, snap, err = self.resolve(self.make_root())
        self.assertEqual(code, 0, err)
        bindings = snap["bindings"]
        self.assertEqual(bindings["workflow"]["review"],
                         {"plan": "codex-plan-review", "code": "codex-diff-review"})
        self.assertNotIn("codex-review", bindings["commands"])
        for review_id in ("codex-plan-review", "codex-diff-review"):
            with self.subTest(review_id=review_id):
                self.assertEqual(bindings["commands"][review_id], {
                    "argv": list(agent_platform.PLATFORM_COMMANDS[review_id]["argv"]),
                    "cwd": snap["project"]["root"],
                    "env": [],
                })

    def test_two_runs_emit_byte_identical_stdout(self):
        root = self.make_root()
        first = run("resolve", "--repo-root", str(root), home=self.home)
        # A child, so the two runs differ in hash seed as well (issue 612).
        second = run_child("resolve", "--repo-root", str(root), home=self.home)
        self.assertEqual(first[0], 0, first[2])
        self.assertEqual(first[1], second[1])

    def test_stdout_is_compact_sorted_json_with_a_trailing_newline(self):
        code, out, err = run("resolve", "--repo-root", str(self.make_root()),
                             home=self.home)
        self.assertEqual(code, 0, err)
        self.assertTrue(out.endswith("\n"))
        self.assertNotIn("\n", out[:-1])
        self.assertEqual(out, json.dumps(
            json.loads(out), sort_keys=True, separators=(",", ":")) + "\n")


class PlatformCommandsTest(ResolverTestCase):
    """#1450: every snapshot carries the platform's two review commands."""

    IDS = ("codex-plan-review", "codex-diff-review")

    def test_a_contract_authoring_no_review_command_resolves_with_both_platform_entries(self):
        root = self.make_root(without_review_commands(source_contract()))
        code, snap, err = self.resolve(root)
        self.assertEqual(code, 0, err)
        for command_id in self.IDS:
            with self.subTest(command_id=command_id):
                self.assertEqual(snap["bindings"]["commands"][command_id],
                                 platform_entry(command_id, snap["project"]["root"]))
        self.assertEqual(snap["bindings"]["workflow"]["review"],
                         {"plan": "codex-plan-review", "code": "codex-diff-review"})

    def test_a_contract_with_no_review_binding_still_carries_both_platform_entries(self):
        contract = without_review_commands(source_contract())
        contract["bindings"]["workflow"]["review"] = {"plan": None, "code": None}
        contract["capabilities"]["review.plan"] = {"support": "unsupported"}
        contract["capabilities"]["review.code"] = {"support": "unsupported"}
        code, snap, err = self.resolve(self.make_root(contract))
        self.assertEqual(code, 0, err)
        for command_id in self.IDS:
            with self.subTest(command_id=command_id):
                self.assertEqual(snap["bindings"]["commands"][command_id],
                                 platform_entry(command_id, snap["project"]["root"]))
        self.assertEqual(snap["capabilities"]["review.plan"]["state"], "unsupported")
        self.assertEqual(snap["capabilities"]["review.code"]["state"], "unsupported")

    def test_an_entry_authored_under_a_platform_id_is_read_as_authored(self):
        contract = without_review_commands(source_contract())
        contract["bindings"]["commands"]["codex-plan-review"] = {
            "argv": ["true"], "cwd": ".", "env": []}
        code, snap, err = self.resolve(self.make_root(contract))
        self.assertEqual(code, 0, err)
        root = snap["project"]["root"]
        commands = snap["bindings"]["commands"]
        self.assertEqual(commands["codex-plan-review"],
                         {"argv": ["true"], "cwd": root, "env": []})
        self.assertEqual(commands["codex-diff-review"],
                         platform_entry("codex-diff-review", root))

    def test_every_command_reference_may_name_a_platform_id(self):
        def verification(contract):
            contract["bindings"]["workflow"]["verification"] = [
                "nix-build", "codex-plan-review"]

        def commit_environment(contract):
            contract["bindings"]["vcs"]["commit"]["environment"] = "codex-diff-review"

        def read_only(contract):
            contract["production"] = copy.deepcopy(ProductionRulesTest.VALID)
            contract["production"]["read_only"]["commands"] = [
                "nix-build", "codex-plan-review"]

        for name, arrange in (("verification", verification),
                              ("commit.environment", commit_environment),
                              ("production.read_only.commands", read_only)):
            with self.subTest(reference=name):
                contract = without_review_commands(source_contract())
                arrange(contract)
                code, _, err = self.resolve(self.make_root(contract))
                self.assertEqual(code, 0, err)

    def test_an_id_neither_authored_nor_platform_is_still_refused(self):
        contract = source_contract()
        contract["bindings"]["workflow"]["review"]["plan"] = "no-such-review"
        code, payload, _ = self.resolve(self.make_root(contract))
        error = self.assert_refusal(code, payload, "invalid_contract")
        self.assertIn("/bindings/workflow/review/plan",
                      [v["pointer"] for v in error["violations"]])
        self.assertEqual(error["repair_id"], "contract.workflow.unknown_command_id")


class NormalizationTest(ResolverTestCase):
    def test_every_path_is_absolute_under_project_root(self):
        root = self.make_root()
        code, snap, err = self.resolve(root)
        self.assertEqual(code, 0, err)
        paths = snap["bindings"]["paths"]
        candidates = [paths["artifacts"]["specs"], paths["artifacts"]["plans"]]
        for key in ("context", "standards", "architecture", "operations",
                    "hints", "rejections"):
            candidates.extend(paths[key])
        candidates.extend(c["cwd"] for c in snap["bindings"]["commands"].values())
        for value in candidates:
            with self.subTest(path=value):
                self.assertTrue(Path(value).is_absolute())
                self.assertTrue(
                    value == str(root.resolve())
                    or value.startswith(str(root.resolve()) + "/"))

    def test_the_source_file_keeps_its_relative_values(self):
        """D30: exactly what the name promises, and no literal path.

        The authored value stays relative — not absolute, no leading `/`, no
        `..` segment — and the snapshot's value is that same path joined to the
        project root. Pinning a literal directory here would instead make this
        case fail the moment an artifact directory is relocated, which is a
        move the contract is meant to absorb.
        """
        root = self.make_root()
        code, snap, err = self.resolve(root)
        self.assertEqual(code, 0, err)
        on_disk = json.loads((root / ".agents" / "project.json").read_text("utf-8"))
        for name in ("specs", "plans"):
            with self.subTest(artifacts=name):
                authored = on_disk["bindings"]["paths"]["artifacts"][name]
                self.assertIsInstance(authored, str)
                self.assertTrue(authored)
                self.assertFalse(authored.startswith("/"))
                self.assertFalse(Path(authored).is_absolute())
                self.assertNotIn("..", Path(authored).parts)
                self.assertEqual(
                    snap["bindings"]["paths"]["artifacts"][name],
                    str(root / authored))

    def test_non_path_binding_values_pass_through_unchanged(self):
        root = self.make_root()
        code, snap, err = self.resolve(root)
        self.assertEqual(code, 0, err)
        source = json.loads((root / ".agents" / "project.json").read_text("utf-8"))
        self.assertEqual(snap["bindings"]["vcs"], source["bindings"]["vcs"])
        self.assertEqual(snap["bindings"]["tracker"], source["bindings"]["tracker"])
        self.assertEqual(snap["bindings"]["workflow"], source["bindings"]["workflow"])


class ReadOnlyTest(ResolverTestCase):
    """AC-5: running the resolver leaves the working tree unchanged (SF-001)."""

    def test_resolve_leaves_the_tree_untouched(self):
        assert_read_only(self, self.make_root(), 0, "resolve")

    def test_a_refusing_resolve_leaves_the_tree_untouched(self):
        root = self.make_root()
        (root / ".agents" / "project.json").write_text("{", encoding="utf-8")
        assert_read_only(self, root, 2, "resolve")

    def test_platform_status_leaves_the_tree_untouched(self):
        assert_read_only(self, self.make_root(), 0, "platform-status")

    def test_a_refusing_platform_status_leaves_the_tree_untouched(self):
        root = self.make_root()
        (root / ".agents" / "project.json").write_text("{", encoding="utf-8")
        assert_read_only(self, root, 2, "platform-status")


class ErrorOutputTest(ResolverTestCase):
    def test_missing_contract_is_not_onboarded(self):
        root = self.make_root(contract=False)
        code, payload, _ = self.resolve(root)
        error = self.assert_refusal(code, payload, "not_onboarded")
        self.assertEqual(error["repair_id"], "onboarding.contract.missing")

    def test_repo_root_does_not_walk_up(self):
        root = self.make_root()
        nested = root / "sub" / "deeper"
        nested.mkdir(parents=True)
        code, payload, _ = self.resolve(nested)
        self.assert_refusal(code, payload, "not_onboarded")

    def test_non_json_contract_is_invalid_contract(self):
        root = self.make_root()
        (root / ".agents" / "project.json").write_text("{not json", encoding="utf-8")
        code, payload, _ = self.resolve(root)
        error = self.assert_refusal(code, payload, "invalid_contract")
        self.assertEqual(error["repair_id"], "contract.parse")

    def test_a_non_finite_number_is_invalid_contract(self):
        """COR-001: Python's decoder accepts bare `NaN`; the contract does not.

        An adapter `config` is an unconstrained dict, so no later shape
        rule would have stopped the token: it would reach the snapshot and be
        re-emitted as JSON no standards parser can read. The refusal is the
        closed `invalid_contract`, not `resolver_failure`.
        """
        expected = (".agents/project.json holds NaN, Infinity or -Infinity, "
                    "which JSON has no value for")
        for token, value in (("NaN", float("nan")),
                             ("Infinity", float("inf")),
                             ("-Infinity", float("-inf"))):
            with self.subTest(token=token):
                contract = source_contract()
                contract["project"]["extra"] = {"threshold": value}
                root = self.make_root(contract)
                # The fixture writes the contract with `json.dumps`, which
                # emits the bare token: assert the input really carries it.
                self.assertIn(
                    f": {token}}}",
                    (root / ".agents" / "project.json").read_text("utf-8"))
                code, payload, _ = self.resolve(root)
                error = self.assert_refusal(code, payload, "invalid_contract")
                self.assertEqual(error["repair_id"], "contract.parse")
                self.assertEqual(
                    [v["message"] for v in error["violations"]], [expected])

    def test_non_object_contract_is_invalid_contract(self):
        root = self.make_root(contract=[1, 2, 3])
        error = self.assert_refusal(*self.resolve(root)[:2], "invalid_contract")
        self.assertEqual(error["repair_id"], "contract.parse")

    def test_missing_schema_version_is_invalid_contract(self):
        contract = source_contract()
        del contract["schema_version"]
        code, payload, _ = self.resolve(self.make_root(contract))
        error = self.assert_refusal(code, payload, "invalid_contract")
        self.assertEqual(error["repair_id"], "contract.schema_version.invalid")

    def test_boolean_schema_version_is_invalid_contract(self):
        contract = source_contract()
        contract["schema_version"] = True
        code, payload, _ = self.resolve(self.make_root(contract))
        error = self.assert_refusal(code, payload, "invalid_contract")
        self.assertEqual(error["repair_id"], "contract.schema_version.invalid")

    def test_other_integer_schema_version_is_unsupported_schema(self):
        contract = source_contract()
        # P3: schema 2 is supported since platform 1.2.0. Platform 2.2.0 reads
        # schemas 2 and 3; 4 is an unsupported integer.
        contract["schema_version"] = 4
        code, payload, _ = self.resolve(self.make_root(contract))
        error = self.assert_refusal(code, payload, "unsupported_schema")
        self.assertEqual(error["repair_id"], "contract.schema_version.unsupported")

    def test_an_unknown_top_level_member_is_refused(self):
        contract = source_contract()
        contract["extra"] = {}
        code, payload, _ = self.resolve(self.make_root(contract))
        self.assert_refusal(code, payload, "invalid_contract")

    def test_all_violations_are_reported_in_one_pass(self):
        contract = source_contract()
        del contract["bindings"]["paths"]
        del contract["capabilities"]["worktrees"]
        code, payload, _ = self.resolve(self.make_root(contract))
        error = self.assert_refusal(code, payload, "invalid_contract")
        pointers = [v["pointer"] for v in error["violations"]]
        self.assertIn("/bindings/paths", pointers)
        self.assertIn("/capabilities/worktrees", pointers)


class WorkflowRefusalFixtureTest(ResolverTestCase):
    SNAPSHOT_MEMBERS = ("schema_version", "project", "bindings", "capabilities", "release")

    def assert_workflow_refusal(self, root, code_name, repair_id):
        before = tree_snapshot(root)
        code, out, err = run("resolve", "--repo-root", str(root), home=self.home)
        self.assertEqual(code, 2, err)
        self.assertEqual(tree_snapshot(root), before)
        payload = json.loads(out)
        self.assertEqual(set(payload), {"error"})
        self.assertEqual(payload["error"]["code"], code_name)
        self.assertEqual(payload["error"]["repair_id"], repair_id)
        self.assertTrue(payload["error"]["violations"])
        for member in self.SNAPSHOT_MEMBERS:
            self.assertNotIn(member, payload)

    def test_missing_contract_fails_closed(self):
        self.assert_workflow_refusal(
            self.make_root(contract=False),
            "not_onboarded",
            "onboarding.contract.missing",
        )

    def test_malformed_contract_fails_closed(self):
        root = self.make_root()
        (root / ".agents" / "project.json").write_text("{", encoding="utf-8")
        self.assert_workflow_refusal(root, "invalid_contract", "contract.parse")

    def test_non_repository_without_contract_fails_closed(self):
        root = Path(tempfile.mkdtemp()).resolve()
        self.assert_workflow_refusal(
            root,
            "not_onboarded",
            "onboarding.contract.missing",
        )

    def test_stale_projection_fails_closed(self):
        root = self.make_root()
        with (root / "AGENTS.md").open("a", encoding="utf-8") as handle:
            handle.write("\nhand edit\n")
        self.assert_workflow_refusal(
            root,
            "invalid_projection",
            "projection.codex.entry.stale",
        )


class NoDefaultingTest(ResolverTestCase):
    def test_dropping_any_binding_namespace_refuses(self):
        for namespace in BINDING_NAMESPACES:
            with self.subTest(namespace=namespace):
                contract = source_contract()
                del contract["bindings"][namespace]
                code, payload, _ = self.resolve(self.make_root(contract))
                self.assertEqual(code, 2)
                self.assertEqual(payload["error"]["code"], "invalid_contract")
                self.assertIn(f"/bindings/{namespace}",
                              [v["pointer"] for v in payload["error"]["violations"]])

    def test_dropping_any_capability_declaration_refuses(self):
        for name in AUTHORED_CAPABILITY_NAMES:
            with self.subTest(capability=name):
                contract = source_contract()
                del contract["capabilities"][name]
                code, payload, _ = self.resolve(self.make_root(contract))
                self.assertEqual(code, 2)
                self.assertEqual(payload["error"]["code"], "invalid_contract")

    def test_a_dangling_command_id_refuses(self):
        contract = source_contract()
        contract["bindings"]["workflow"]["verification"] = ["no-such-command"]
        code, payload, _ = self.resolve(self.make_root(contract))
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"]["code"], "invalid_contract")

    def test_unsafe_authored_paths_refuse(self):
        for value in ("/etc", "../escape", "a/../../b"):
            with self.subTest(path=value):
                contract = source_contract()
                contract["bindings"]["paths"]["artifacts"]["plans"] = value
                code, payload, _ = self.resolve(self.make_root(contract))
                self.assertEqual(code, 2)
                self.assertEqual(payload["error"]["code"], "invalid_contract")

    def test_a_refusal_emits_no_snapshot_member(self):
        contract = source_contract()
        del contract["bindings"]["vcs"]
        code, out, _ = run("resolve", "--repo-root", str(self.make_root(contract)),
                           home=self.home)
        self.assertEqual(code, 2)
        for member in ("schema_version", "project", "bindings", "capabilities"):
            self.assertNotIn(f'"{member}"', out)


class MalformedValueTest(ResolverTestCase):
    """B-003: a wrongly typed or empty leaf is a violation, never a snapshot."""

    CASES = (
        ("/bindings/vcs/default_branch", ("bindings", "vcs", "default_branch"), None),
        ("/bindings/vcs/branch_pattern", ("bindings", "vcs", "branch_pattern"), ""),
        ("/bindings/vcs/kind", ("bindings", "vcs", "kind"), 1),
        ("/bindings/vcs/commit/signed", ("bindings", "vcs", "commit", "signed"), 1),
        ("/bindings/tracker/repo_slug", ("bindings", "tracker", "repo_slug"), []),
        ("/bindings/tracker/cli", ("bindings", "tracker", "cli"), ""),
    )

    def test_each_malformed_leaf_is_an_invalid_contract_violation(self):
        for pointer, path, bad in self.CASES:
            with self.subTest(pointer=pointer):
                source = source_contract()
                target = source
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = bad
                root = self.make_root(source)
                code, payload, _ = self.resolve(root)
                self.assertEqual(code, 2)
                self.assertEqual(payload["error"]["code"], "invalid_contract")
                self.assertIn(pointer,
                              [v["pointer"] for v in payload["error"]["violations"]])
                self.assertNotIn("schema_version", payload)


class CommandArgvTest(ResolverTestCase):
    """COR-002: every `argv` word is a non-empty string, at its own pointer.

    An empty `argv` list is already refused, and an empty word is the same
    break one level down: `[""]` names no executable, and an empty later word
    is an argument the callee cannot have meant.
    """

    CASES = (
        ("an empty executable", ["", "build"], 0),
        ("an empty later argument", ["just", ""], 1),
    )

    def test_an_empty_argv_word_is_an_invalid_contract_violation(self):
        for label, argv, index in self.CASES:
            with self.subTest(case=label):
                contract = source_contract()
                contract["bindings"]["commands"]["nix-build"]["argv"] = argv
                code, payload, _ = self.resolve(self.make_root(contract))
                self.assertEqual(code, 2)
                self.assertEqual(payload["error"]["code"], "invalid_contract")
                self.assertIn(
                    f"/bindings/commands/nix-build/argv/{index}",
                    [v["pointer"] for v in payload["error"]["violations"]])

    def test_an_unreferenced_commands_entry_is_validated_too(self):
        """Validation walks every entry, not only the ids workflow names."""
        contract = source_contract()
        contract["bindings"]["commands"]["orphan"] = {
            "argv": [""], "cwd": ".", "env": []}
        code, payload, _ = self.resolve(self.make_root(contract))
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"]["code"], "invalid_contract")
        self.assertIn("/bindings/commands/orphan/argv/0",
                      [v["pointer"] for v in payload["error"]["violations"]])

    def test_a_non_string_argv_word_is_still_refused(self):
        contract = source_contract()
        contract["bindings"]["commands"]["nix-build"]["argv"] = ["just", 7]
        code, payload, _ = self.resolve(self.make_root(contract))
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"]["code"], "invalid_contract")
        self.assertIn("/bindings/commands/nix-build/argv/1",
                      [v["pointer"] for v in payload["error"]["violations"]])


QUERY_PARAMETERS = [
    {"name": "query", "kind": "choice",
     "values": ["relay-outcomes", "balance-capture"]},
    {"name": "hours", "kind": "integer", "min": 1, "max": 168},
]


def parameterized_contract() -> dict:
    contract = source_contract()
    contract["bindings"]["commands"]["readonly-query"] = {
        "argv": ["deploy/ops/readonly-query"], "cwd": ".", "env": [],
        "parameters": copy.deepcopy(QUERY_PARAMETERS)}
    return contract


class CommandParametersTest(ResolverTestCase):
    """A command entry may declare typed parameters; a bare run site refuses one."""

    PARAMETERS = "/bindings/commands/readonly-query/parameters"

    def test_a_command_declaring_typed_parameters_resolves_with_them_in_the_snapshot(self):
        contract = parameterized_contract()
        code, payload, err = self.resolve(self.make_root(contract))
        self.assertEqual(code, 0, err)
        commands = payload["bindings"]["commands"]
        self.assertEqual(commands["readonly-query"]["parameters"], QUERY_PARAMETERS)
        self.assertNotIn("parameters", commands["nix-build"])

    def test_a_malformed_parameter_declaration_is_refused_at_its_pointer(self):
        word = {"name": "q", "kind": "choice", "values": ["a"]}
        rows = (
            ("not a list", {"name": "q"}, ""),
            ("a string", "", ""),
            ("empty list", [], ""),
            ("unknown kind", [{"name": "q", "kind": "text"}], "/0/kind"),
            ("bad name",
             [{"name": "Query", "kind": "choice", "values": ["a"]}], "/0/name"),
            ("duplicate name", [dict(word), dict(word)], "/1/name"),
            ("choice without values",
             [{"name": "q", "kind": "choice"}], "/0/values"),
            ("choice value not a word",
             [{"name": "q", "kind": "choice", "values": ["ok", "x; id"]}],
             "/0/values/1"),
            ("duplicate choice value",
             [{"name": "q", "kind": "choice", "values": ["a", "a"]}],
             "/0/values/1"),
            ("extra member",
             [{"name": "q", "kind": "choice", "values": ["a"], "max": 3}],
             "/0/max"),
            ("pattern outside the grammar",
             [{"name": "q", "kind": "pattern", "pattern": "(a+)+b"}],
             "/0/pattern"),
            ("unbounded repeat",
             [{"name": "q", "kind": "pattern", "pattern": "a*"}], "/0/pattern"),
            ("more than 16 atoms",
             [{"name": "q", "kind": "pattern", "pattern": "a" * 17}],
             "/0/pattern"),
            ("repeat bound above 128",
             [{"name": "q", "kind": "pattern", "pattern": "[a-z]{1,129}"}],
             "/0/pattern"),
            ("integer min below zero",
             [{"name": "h", "kind": "integer", "min": -1, "max": 5}], "/0/min"),
            ("integer max below min",
             [{"name": "h", "kind": "integer", "min": 5, "max": 4}], "/0/max"),
            ("integer bound a boolean",
             [{"name": "h", "kind": "integer", "min": True, "max": 4}],
             "/0/min"),
        )
        for label, parameters, suffix in rows:
            with self.subTest(case=label):
                contract = parameterized_contract()
                contract["bindings"]["commands"]["readonly-query"][
                    "parameters"] = parameters
                code, payload, _ = self.resolve(self.make_root(contract))
                self.assertEqual(code, 2)
                self.assertEqual(payload["error"]["code"], "invalid_contract")
                self.assertIn(
                    self.PARAMETERS + suffix,
                    [v["pointer"] for v in payload["error"]["violations"]])

    def test_a_parameterized_command_whose_id_no_verify_block_can_name_is_refused_at_the_command(self):
        for command_id in ("Query", "_query", "query id"):
            with self.subTest(command_id=command_id):
                contract = parameterized_contract()
                commands = contract["bindings"]["commands"]
                commands[command_id] = commands.pop("readonly-query")
                code, payload, _ = self.resolve(self.make_root(contract))
                self.assertEqual(code, 2)
                self.assertIn(
                    f"/bindings/commands/{command_id}",
                    [v["pointer"] for v in payload["error"]["violations"]])

    def test_a_command_declaring_parameters_is_refused_where_it_would_run_without_arguments(self):
        def verification(contract):
            workflow = contract["bindings"]["workflow"]
            index = len(workflow["verification"])
            workflow["verification"].append("readonly-query")
            return f"/bindings/workflow/verification/{index}"

        def before_pull_request(contract):
            contract["bindings"]["workflow"][
                "verification_before_pull_request"] = ["readonly-query"]
            return "/bindings/workflow/verification_before_pull_request/0"

        for label, arrange in (("verification", verification),
                               ("before pull request", before_pull_request)):
            with self.subTest(site=label):
                contract = parameterized_contract()
                pointer = arrange(contract)
                code, payload, _ = self.resolve(self.make_root(contract))
                self.assertEqual(code, 2)
                error = payload["error"]
                self.assertEqual(error["code"], "invalid_contract")
                self.assertIn(
                    pointer, [v["pointer"] for v in error["violations"]])
                self.assertEqual(
                    error["repair_id"], "contract.workflow.command_needs_arguments")


class OnePassCollectionTest(ResolverTestCase):
    """B-004: `invalid_contract` reports every violation, `schema_version` included."""

    def test_an_invalid_schema_version_is_collected_with_the_others(self):
        source = source_contract()
        source["schema_version"] = "2"
        del source["bindings"]["paths"]
        root = self.make_root(source)
        code, payload, _ = self.resolve(root)
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"]["code"], "invalid_contract")
        pointers = [v["pointer"] for v in payload["error"]["violations"]]
        self.assertIn("/schema_version", pointers)
        self.assertIn("/bindings/paths", pointers)
        self.assertEqual(pointers, sorted(pointers))

    def test_an_unsupported_integer_version_short_circuits(self):
        source = source_contract()
        # Platform 2.2.0 reads schemas 2 and 3; 4 is an unsupported integer.
        source["schema_version"] = 4
        del source["bindings"]["paths"]
        root = self.make_root(source)
        code, payload, _ = self.resolve(root)
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"]["code"], "unsupported_schema")
        self.assertEqual(
            [v["pointer"] for v in payload["error"]["violations"]],
            ["/schema_version"])

    def test_every_interval_shape_violation_joins_the_same_pass(self):
        """R2.2: the interval is validated with the rest, not on its own."""
        source = source_contract()
        source["platform"] = {"min_inclusive": "1.0", "max_exclusive": 7,
                              "extra": True}
        del source["bindings"]["paths"]
        code, payload, _ = self.resolve(self.make_root(source))
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"]["code"], "invalid_contract")
        pointers = [v["pointer"] for v in payload["error"]["violations"]]
        for pointer in ("/bindings/paths", "/platform/extra",
                        "/platform/max_exclusive", "/platform/min_inclusive"):
            self.assertIn(pointer, pointers)
        self.assertEqual(pointers, sorted(pointers))

    def test_an_inverted_interval_joins_the_same_pass(self):
        """The ordering violation needs both bounds to parse, so it is a
        separate case from the malformed-bound one above."""
        source = source_contract()
        source["platform"] = {"min_inclusive": "2.0.0",
                              "max_exclusive": "1.0.0"}
        del source["capabilities"]["worktrees"]
        code, payload, _ = self.resolve(self.make_root(source))
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"]["code"], "invalid_contract")
        pointers = [v["pointer"] for v in payload["error"]["violations"]]
        self.assertIn("/capabilities/worktrees", pointers)
        self.assertIn("/platform/max_exclusive", pointers)
        self.assertEqual(pointers, sorted(pointers))


class DiscoveryTest(ResolverTestCase):
    """SF-002: the nearest-ancestor walk taken without `--repo-root`."""

    def resolve_from(self, cwd: Path) -> tuple[int, object, str]:
        code, out, err = run("resolve", home=self.home, cwd=cwd)
        try:
            payload: object = json.loads(out)
        except json.JSONDecodeError:
            payload = None
        return code, payload, err

    def test_a_nested_directory_finds_the_nearest_ancestor(self):
        root = self.make_root()
        nested = root / "home" / "common" / "agent-skills" / "standards"
        code, snap, err = self.resolve_from(nested)
        self.assertEqual(code, 0, err)
        self.assertEqual(snap["project"]["root"], str(root))

    def test_no_contract_above_the_start_directory_is_not_onboarded(self):
        bare = Path(tempfile.mkdtemp())
        code, payload, _ = self.resolve_from(bare)
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"]["code"], "not_onboarded")


class UsageErrorTest(ResolverTestCase):
    """SF-002: a missing subcommand is argparse's error, not JSON.

    `write-projections` left this list when Task 3 registered it, and
    `check-projections` when this task did (D18): every subcommand the
    resolver names is now implemented, so only the empty argv remains. A
    registered subcommand cannot stand in for one, because this case passes
    no `--repo-root` and would walk up from the runner's own directory onto
    the live checkout.
    """

    def test_an_unregistered_subcommand_exits_two_without_json(self):
        for args in ((),):
            with self.subTest(args=args):
                code, out, err = run_child(*args, home=self.home)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertNotEqual(err, "")


class ProcessWiringTest(ResolverTestCase):
    """The real `python -m agent_tools.project_contract.resolve_project` child answers exactly what
    the in-process `run` answers: argv parsing, the exit code and both streams
    (issue 612)."""

    def test_a_child_process_matches_the_in_process_run(self):
        root = self.make_root()
        broken = self.make_root(projections=False)
        (broken / ".agents/project.json").write_text("{ not json", "utf-8")
        rows = (
            ("snapshot", ("resolve", "--repo-root", str(root))),
            ("refusal", ("resolve", "--repo-root", str(broken))),
            ("usage error", ("resolve", "--no-such-flag")),
            ("help", ("--help",)),
        )
        for name, args in rows:
            with self.subTest(name):
                child = run_child(*args, home=self.home)
                self.assertEqual(run(*args, home=self.home), child)
                self.assertEqual(child[0], {"snapshot": 0, "help": 0}.get(name, 2))


def load_module():
    """The resolver module, `agent_tools.project_contract.resolve_project`.

    Reserved for the seams no subprocess run can reach: the generic failure
    wrapper, and the emit-side guard that the parse-side guard keeps unreachable
    from any authored contract.
    """
    return resolve_project


class InProcessTestCase(unittest.TestCase):
    """A temporary `HOME` for the cases that import the resolver in process.

    `HOME` is patched on this process rather than a child's environment, and
    restored afterwards, because the manifest load — inside `main` for the
    wrapper and emit-guard cases, inside `resolve()` for `PublicResolveTest` —
    reads it directly.
    """

    def setUp(self) -> None:
        self.home = make_home()
        previous = os.environ["HOME"]
        os.environ["HOME"] = str(self.home)
        self.addCleanup(os.environ.__setitem__, "HOME", previous)


class ResolverFailureTest(InProcessTestCase):
    """SF-002: the generic handler maps an unexpected exception to the closed code.

    No external input reaches this branch deterministically — every I/O and
    shape failure is already classified — so the seam is the wrapper itself.
    """

    def test_an_unexpected_exception_becomes_resolver_failure(self):
        module = load_module()
        original = module.load_contract
        # A sentinel no fixed refusal sentence can contain: the prescribed
        # message is "the resolver failed unexpectedly", so a shorter probe
        # like "unexpected" would match the message rather than the leak.
        module.load_contract = lambda root: (_ for _ in ()).throw(
            RuntimeError("sentinel-exception-detail"))
        buffer = io.StringIO()
        try:
            with contextlib.redirect_stdout(buffer):
                code = module.main(["resolve", "--repo-root", str(REPO_ROOT)])
        finally:
            module.load_contract = original
        self.assertEqual(code, 2)
        payload = json.loads(buffer.getvalue())
        self.assertEqual(payload["error"]["code"], "resolver_failure")
        self.assertEqual(payload["error"]["repair_id"], "resolver.internal")
        self.assertNotIn("schema_version", payload)
        self.assertNotIn("sentinel-exception-detail", json.dumps(payload),
                         "the internal message must not leak the exception text")


class EmitGuardTest(InProcessTestCase):
    """COR-001: the writing side refuses a non-finite float on its own.

    The parse-side guard keeps this unreachable from any authored contract,
    which is the point — it is the second half of the check, not a duplicate
    of the first: `emit_json` never prints a token another JSON parser would
    reject, whatever put the value in front of it.
    """

    def test_emitting_a_non_finite_float_raises(self):
        module = load_module()
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=repr(value)):
                buffer = io.StringIO()
                with self.assertRaises(ValueError):
                    with contextlib.redirect_stdout(buffer):
                        module.emit_json({"config": value})
                self.assertNotIn("NaN", buffer.getvalue())
                self.assertNotIn("Infinity", buffer.getvalue())

    def test_emitting_finite_values_is_unchanged(self):
        module = load_module()
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            module.emit_json({"b": 1, "a": [2.5, "x"]})
        self.assertEqual(buffer.getvalue(), '{"a":[2.5,"x"],"b":1}\n')


class CommittedContractTest(ResolverTestCase):
    def test_the_repositorys_own_contract_is_structurally_valid(self):
        contract = source_contract()
        self.assertEqual(contract["schema_version"], 2)
        self.assertEqual(sorted(contract["capabilities"]), sorted(AUTHORED_CAPABILITY_NAMES))
        self.assertEqual(sorted(contract["bindings"]), sorted(BINDING_NAMESPACES))

    def test_orchestration_values_are_committed_contract_values(self):
        orchestration = source_contract()["bindings"]["workflow"]["orchestration"]
        self.assertEqual(orchestration["max_parallel"], 2)
        self.assertEqual(orchestration["attempt_budget_minutes"], 240)
        self.assertFalse((REPO_ROOT / ".claude" / "skills.config.json").exists())  # policy-gate-pattern

    def test_the_repositorys_own_contract_declares_host_activation_as_production(self):
        # P11: this means this repository's own live contract, not the pinned schema-2 fixture.
        # Issue 1206: nix-activate is production, approved only through the console's Activate.
        code, out, err = run("resolve", "--repo-root", str(REPO_ROOT), home=self.home)
        self.assertEqual(code, 0, err or out)
        self.assertEqual(json.loads(out)["production"], {"status": "declared",
            "changes": {"commands": ["nix-activate"], "key_files": [], "mcp_tools": []},
            "read_only": {"commands": ["nix-build"], "mcp_tools": []},
            "release_profile": "github-release",
            "console_activation": "nix-activate"})

    def test_nix_activate_is_exact_and_the_snapshot_has_no_deploy(self):
        # P11: this means this repository's own live contract, not the pinned schema-2 fixture.
        code, out, err = run("resolve", "--repo-root", str(REPO_ROOT), home=self.home)
        self.assertEqual(code, 0, err or out)
        snapshot = json.loads(out)
        self.assertEqual(snapshot["bindings"]["commands"]["nix-activate"], {
            "argv": ["just", "switch"],
            "cwd": str(REPO_ROOT),
            "env": [],
        })
        self.assertNotIn("deploy", snapshot["bindings"])
        self.assertNotIn("deploy", snapshot["capabilities"])

    def test_the_test_members_are_the_contracts_own_commands(self):
        from agent_tools.delivery.verification_command import members
        code, out, err = run("resolve", "--repo-root", str(REPO_ROOT), home=self.home)
        self.assertEqual(code, 0, err or out)
        commands = json.loads(out)["bindings"]["commands"]
        for m in members("test", REPO_ROOT):
            self.assertEqual(
                commands[m.id], {"argv": list(m.argv), "cwd": str(REPO_ROOT), "env": []}, m.id)

    def test_the_repositorys_own_verification_is_lint_then_test(self):
        # P11: this means this repository's own live contract, not the pinned schema-2 fixture.
        code, out, err = run("resolve", "--repo-root", str(REPO_ROOT), home=self.home)
        self.assertEqual(code, 0, err or out)
        snapshot = json.loads(out)
        self.assertEqual(snapshot["bindings"]["workflow"]["verification"], ["lint", "test"])
        commands = snapshot["bindings"]["commands"]
        for name, argv in (("lint", ["just", "lint"]), ("test", ["just", "test"]),
                           ("nix-build", ["just", "build"])):
            self.assertEqual(commands[name], {"argv": argv, "cwd": str(REPO_ROOT), "env": []}, name)

    def test_the_repositorys_own_contract_runs_its_commit_through_the_devenv_shell(self):
        # P11: this means this repository's own live contract, not the pinned schema-2 fixture.
        code, out, err = run("resolve", "--repo-root", str(REPO_ROOT), home=self.home)
        self.assertEqual(code, 0, err or out)
        snapshot = json.loads(out)
        self.assertEqual(snapshot["bindings"]["vcs"]["commit"], {
            "co_authored_by": False,
            "signed": True,
            "environment": "commit-environment",
        })
        self.assertEqual(snapshot["bindings"]["commands"]["commit-environment"], {
            "argv": ["devenv", "shell", "--"],
            "cwd": str(REPO_ROOT),
            "env": [],
        })
        self.assertNotIn("commit-environment", snapshot["bindings"]["workflow"]["verification"])

    def test_adoption_apply_resolves_the_repositorys_commit_environment(self):
        # P11: this means this repository's own live contract, not the pinned schema-2 fixture.
        code, out, err = run("resolve", "--repo-root", str(REPO_ROOT), home=self.home)
        self.assertEqual(code, 0, err or out)
        snapshot = json.loads(out)
        environment = adopt_apply.commit_environment(snapshot, REPO_ROOT)
        self.assertEqual(environment, {
            "id": "commit-environment",
            "argv": ["devenv", "shell", "--"],
            "cwd": str(REPO_ROOT.resolve()),
        })


def run_with_path(path_value: str, *args: str, home: Path) -> tuple[int, str, str]:
    """Run the resolver with `PATH` replaced by exactly `path_value`.

    The interpreter is `sys.executable`, an absolute path, because `PATH` here
    holds only the stub directory and no Python (B-002).
    """
    env = dict(os.environ, PATH=path_value, HOME=str(home))
    proc = subprocess.run(
        [sys.executable, "-m", "agent_tools.project_contract.resolve_project", *args],
        capture_output=True, text=True, timeout=60, env=env,
    )
    return proc.returncode, proc.stdout, proc.stderr


def make_stub_bin(names: tuple[str, ...]) -> Path:
    """A directory holding executable no-op stubs for the named binaries."""
    stub = Path(tempfile.mkdtemp())
    for name in names:
        target = stub / name
        target.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        target.chmod(target.stat().st_mode | stat.S_IXUSR)
    return stub


class WorkflowTestsTest(ResolverTestCase):
    POINTER = "/bindings/workflow/tests"
    RECORD = {"timings": "python/suite_timings.json", "catches": "python/suite_catches.json",
              "case_separator": "::"}

    def member_with(self, **changes) -> dict:
        member = {"paths": ["tests/test_*.py"], "run": "nix-build",
                  "results": {"file": ".test-proof/results.json"}, "record": dict(self.RECORD)}
        member.update(changes)
        return member

    def resolve_tests(self, member: dict) -> tuple[int, object]:
        contract = source_contract()
        contract["bindings"]["workflow"]["tests"] = member
        code, payload, _ = self.resolve(self.make_root(contract))
        return code, payload

    def refusal(self, record: object) -> dict:
        code, payload = self.resolve_tests(self.member_with(record=record))
        error = self.assert_refusal(code, payload, "invalid_contract")
        self.assertEqual(error["repair_id"], "contract.workflow.tests_record")
        return error

    def test_a_tests_record_needs_a_timings_and_a_catches_path_and_is_returned_as_authored(self):
        for record in (self.RECORD, {"timings": "a.json", "catches": "b.json"}):
            code, payload = self.resolve_tests(self.member_with(record=record))
            self.assertEqual(code, 0, payload)
            self.assertEqual(payload["bindings"]["workflow"]["tests"]["record"], record)
        for record in ({"timings": "a.json"}, {"catches": "b.json"},
                       {"timings": "/abs/a.json", "catches": "b.json"},
                       {"timings": "a.json", "catches": "../b.json"},
                       {"timings": "", "catches": "b.json"},
                       {"timings": "a.json", "catches": "b.json", "case_separator": ""},
                       {"timings": "a.json", "catches": "b.json", "case_separator": 1},
                       {"timings": "a.json", "catches": "b.json", "extra": 1},
                       "a.json", []):
            with self.subTest(record=record):
                error = self.refusal(record)
                self.assertTrue(all(v["pointer"].startswith(self.POINTER + "/record")
                                    for v in error["violations"]), error)


class CapabilityStateTest(ResolverTestCase):
    def resolve_with_path(self, root: Path, stub: Path, *extra: str):
        code, out, err = run_with_path(
            str(stub), "resolve", "--repo-root", str(root), *extra,
            home=self.home)
        try:
            payload: object = json.loads(out)
        except json.JSONDecodeError:
            payload = None
        return code, payload, out, err

    def test_available_when_every_prerequisite_is_present(self):
        root = self.make_root()
        stub = make_stub_bin(("gh", "git", "just", "codex-companion"))
        code, snap, _, err = self.resolve_with_path(root, stub)
        self.assertEqual(code, 0, err)
        for name in ("tracker", "worktrees", "knowledge.standards",
                     "knowledge.architecture", "verification",
                     "review.plan", "review.code"):
            with self.subTest(capability=name):
                entry = snap["capabilities"][name]
                self.assertEqual(entry["state"], "available")
                self.assertIsNone(entry["reason_code"])
                self.assertIsNone(entry["repair_id"])

    def test_tracker_is_blocked_when_its_cli_is_absent(self):
        root = self.make_root()
        stub = make_stub_bin(("git", "just", "codex-companion"))
        code, snap, _, err = self.resolve_with_path(root, stub)
        self.assertEqual(code, 0, err)
        entry = snap["capabilities"]["tracker"]
        self.assertEqual(entry["state"], "blocked")
        self.assertEqual(entry["reason_code"], "tracker_cli_missing")
        self.assertEqual(entry["repair_id"], "capability.tracker.tracker_cli_missing")

    def test_worktrees_is_blocked_when_git_is_absent(self):
        root = self.make_root()
        stub = make_stub_bin(("gh", "just", "codex-companion"))
        code, snap, _, err = self.resolve_with_path(root, stub)
        self.assertEqual(code, 0, err)
        entry = snap["capabilities"]["worktrees"]
        self.assertEqual(entry["state"], "blocked")
        self.assertEqual(entry["reason_code"], "vcs_worktree_unsupported")
        self.assertEqual(entry["repair_id"],
                         "capability.worktrees.vcs_worktree_unsupported")

    def test_verification_is_blocked_when_a_command_binary_is_absent(self):
        root = self.make_root()
        stub = make_stub_bin(("gh", "git", "codex-companion"))
        code, snap, _, err = self.resolve_with_path(root, stub)
        self.assertEqual(code, 0, err)
        entry = snap["capabilities"]["verification"]
        self.assertEqual(entry["state"], "blocked")
        self.assertEqual(entry["reason_code"], "command_missing")
        self.assertEqual(entry["repair_id"], "capability.verification.command_missing")

    def test_knowledge_is_blocked_when_a_declared_path_is_absent(self):
        # The absent path is declared rather than deleted: `CLAUDE.md` is a
        # projection target, and removing it would refuse as drift (D10)
        # before any readiness is computed.
        contract = source_contract()
        contract["bindings"]["paths"]["architecture"] = ["docs/architecture.md"]
        root = self.make_root(contract)
        stub = make_stub_bin(("gh", "git", "just", "codex-companion"))
        code, snap, _, err = self.resolve_with_path(root, stub)
        self.assertEqual(code, 0, err)
        entry = snap["capabilities"]["knowledge.architecture"]
        self.assertEqual(entry["state"], "blocked")
        self.assertEqual(entry["reason_code"], "knowledge_path_missing")
        self.assertEqual(entry["repair_id"],
                         "capability.knowledge.architecture.knowledge_path_missing")

    def test_every_blocked_reason_code_is_from_the_closed_set(self):
        root = self.make_root()
        code, snap, _, err = self.resolve_with_path(root, make_stub_bin(()))
        self.assertEqual(code, 0, err)
        for name, entry in snap["capabilities"].items():
            with self.subTest(capability=name):
                if entry["state"] == "blocked":
                    self.assertIn(entry["reason_code"],
                                  ("tracker_cli_missing", "vcs_worktree_unsupported",
                                   "knowledge_path_missing", "command_missing",
                                   "release_adapter_unavailable"))
                    self.assertEqual(entry["repair_id"],
                                     f"capability.{name}.{entry['reason_code']}")
                else:
                    self.assertIsNone(entry["reason_code"])
                    self.assertIsNone(entry["repair_id"])

    def test_unsupported_capabilities_never_evaluate_prerequisites(self):
        root = self.make_root()
        code, snap, _, err = self.resolve_with_path(root, make_stub_bin(()))
        self.assertEqual(code, 0, err)
        for name in ("knowledge.context", "knowledge.hints"):
            with self.subTest(capability=name):
                self.assertEqual(snap["capabilities"][name]["state"], "unsupported")

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0,
                     "mode bits do not bind root")
    def test_worktrees_is_blocked_when_the_worktree_parent_is_unwritable(self):
        root = self.make_root()
        stub = make_stub_bin(("gh", "git", "just", "codex-companion"))
        # The parent of `.worktrees` is the checkout itself: a read-only
        # checkout is the failure this prerequisite exists to catch.
        parent = root
        original = parent.stat().st_mode
        parent.chmod(0o500)
        try:
            code, snap, _, err = self.resolve_with_path(root, stub)
        finally:
            parent.chmod(original)
        self.assertEqual(code, 0, err)
        entry = snap["capabilities"]["worktrees"]
        self.assertEqual(entry["state"], "blocked")
        self.assertEqual(entry["reason_code"], "vcs_worktree_unsupported")

    def test_worktrees_is_available_when_the_worktree_root_is_absent(self):
        """The worktree root is created on first use, so its absence is normal.

        `.worktrees` is ignored by git and therefore missing from every fresh
        clone; blocking on it would report a working capability as broken.
        """
        root = self.make_root()
        stub = make_stub_bin(("gh", "git", "just", "codex-companion"))
        shutil.rmtree(root / ".worktrees")
        code, snap, _, err = self.resolve_with_path(root, stub)
        self.assertEqual(code, 0, err)
        entry = snap["capabilities"]["worktrees"]
        self.assertEqual(entry["state"], "available")
        self.assertIsNone(entry["reason_code"])
        self.assertIsNone(entry["repair_id"])

    def test_a_relative_executable_resolves_against_its_command_cwd(self):
        """DISC-001: the base is the entry's `cwd`, not `project.root`."""
        source = source_contract()
        source["bindings"]["commands"]["local-check"] = {
            "argv": ["./check"], "cwd": "tools", "env": []}
        source["bindings"]["workflow"]["verification"] = ["local-check"]
        source["bindings"]["workflow"].pop("verification_conditions", None)
        root = self.make_root(source)
        stub = make_stub_bin(("gh", "git", "just", "codex-companion"))

        (root / "tools").mkdir()
        code, snap, _, err = self.resolve_with_path(root, stub)
        self.assertEqual(code, 0, err)
        self.assertEqual(snap["capabilities"]["verification"]["state"], "blocked")

        target = root / "tools" / "check"
        target.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        target.chmod(target.stat().st_mode | stat.S_IXUSR)
        code, snap, _, err = self.resolve_with_path(root, stub)
        self.assertEqual(code, 0, err)
        self.assertEqual(snap["capabilities"]["verification"]["state"], "available")

    def test_a_relative_executable_at_the_root_does_not_satisfy_a_cwd_entry(self):
        source = source_contract()
        source["bindings"]["commands"]["local-check"] = {
            "argv": ["./check"], "cwd": "tools", "env": []}
        source["bindings"]["workflow"]["verification"] = ["local-check"]
        source["bindings"]["workflow"].pop("verification_conditions", None)
        root = self.make_root(source)
        (root / "tools").mkdir()
        decoy = root / "check"
        decoy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        decoy.chmod(decoy.stat().st_mode | stat.S_IXUSR)
        stub = make_stub_bin(("gh", "git", "just", "codex-companion"))
        code, snap, _, err = self.resolve_with_path(root, stub)
        self.assertEqual(code, 0, err)
        self.assertEqual(snap["capabilities"]["verification"]["state"], "blocked")


class ReleaseMemberTest(ResolverTestCase):
    STUBS = ("gh", "git", "just", "codex-companion", "claude-bash-lifecycle-guard")

    def profiles(self, profile=None):
        contract = source_contract()
        contract["release"] = {"profiles": {"github-release": profile or forge_profile()}}
        return contract

    def release_state(self, contract, stubs=STUBS):
        code, out, err = run_with_path(str(make_stub_bin(stubs)), "resolve", "--repo-root",
                                       str(self.make_root(contract)), home=self.home)
        self.assertEqual(code, 0, err or out)
        return json.loads(out)["capabilities"]["release"]

    def test_unsupported_release_resolves_unsupported(self):
        contract = source_contract()
        contract["release"] = "unsupported"
        self.assertEqual(self.release_state(contract),
                         {"state": "unsupported", "reason_code": None, "repair_id": None})

    def test_omitted_release_is_invalid_contract(self):
        contract = source_contract()
        del contract["release"]
        code, payload, _ = self.resolve(self.make_root(contract))
        error = self.assert_refusal(code, payload, "invalid_contract")
        self.assertEqual([v["pointer"] for v in error["violations"]], ["/release"])
        self.assertEqual(error["repair_id"], "contract.top_level.member_missing")

    def test_leftover_authored_release_flags_are_unexpected(self):
        for mutate, pointer in (
                (lambda c: c["capabilities"].update(release={"support": "unsupported"}),
                 "/capabilities/release"),
                (lambda c: c["bindings"]["workflow"].update(release=None),
                 "/bindings/workflow/release")):
            with self.subTest(pointer=pointer):
                contract = source_contract()
                mutate(contract)
                code, payload, _ = self.resolve(self.make_root(contract))
                error = self.assert_refusal(code, payload, "invalid_contract")
                self.assertIn(pointer, [v["pointer"] for v in error["violations"]])

    def test_profiles_derive_the_capability(self):
        self.assertEqual(self.release_state(self.profiles())["state"], "available")
        blocked = self.release_state(self.profiles(), stubs=("gh", "git", "just", "codex-companion"))
        self.assertEqual(blocked, {"state": "blocked", "reason_code": "release_adapter_unavailable",
                                   "repair_id": "capability.release.release_adapter_unavailable"})
        profile = forge_profile()
        del profile["publication"]["actions"][0]["observation_deadline_ms"]
        self.assertEqual(self.release_state(self.profiles(profile))["reason_code"],
                         "release_profile_inadmissible")

    def test_a_grammar_violation_is_a_contract_error(self):
        profile = forge_profile()
        profile["limits"] = {"max_spend": 1}
        code, payload, _ = self.resolve(self.make_root(self.profiles(profile)))
        self.assert_refusal(code, payload, "invalid_contract")

    # Issue 368: a forge target without a publication, and the `release.targets` member.

    UNSUPPORTED = {"state": "unsupported", "reason_code": None, "repair_id": None}
    REPOSITORY = {"handle": "repository", "kind": "github_repository",
                  "repository": "fagenorn/nix-config", "branch": "main"}

    def declaring(self, **profiles):
        contract = source_contract()
        contract["release"] = {"profiles": {name.replace("_", "-"): profile
                                            for name, profile in profiles.items()}}
        return contract

    def snapshot(self, contract, stubs=STUBS):
        code, out, err = run_with_path(str(make_stub_bin(stubs)), "resolve", "--repo-root",
                                       str(self.make_root(contract)), home=self.home)
        self.assertEqual(code, 0, err or out)
        return json.loads(out)

    def test_a_publishing_profile_lists_its_target_with_its_operations(self):
        snap = self.snapshot(self.profiles())
        self.assertEqual(snap["release"], {"targets": [{
            "profile": "github-release", "adapter": "github-forge",
            "target": self.REPOSITORY, "operations": ["release", "tag"]}]})
        self.assertEqual(snap["capabilities"]["release"]["state"], "available")

    def test_unsupported_release_lists_no_target(self):
        contract = source_contract()
        contract["release"] = "unsupported"
        self.assertEqual(self.snapshot(contract)["release"], {"targets": []})

    def test_targets_are_sorted_and_operations_belong_to_their_handle(self):
        repository = {"adapter": "forge", "kind": "github_repository",
                      "repository": "fagenorn/nix-config", "branch": "main"}
        profile = forge_profile()
        profile["bindings"]["targets"] = {"zeta": dict(repository), "repository": dict(repository),
                                          "alpha": dict(repository)}
        tag, release = profile["publication"]["actions"]
        release["target"] = "alpha"
        profile["publication"]["actions"].append(dict(tag, id="tag-again", deps=["tag"]))
        profile["recovery"]["units"]["tag-again"] = dict(profile["recovery"]["units"]["tag"])
        snap = self.snapshot(self.declaring(zulu=profile))
        self.assertEqual(snap["release"], {"targets": [
            {"profile": "zulu", "adapter": "github-forge", "operations": operations,
             "target": dict(self.REPOSITORY, handle=handle)}
            for handle, operations in (("alpha", ["release"]), ("repository", ["tag"]),
                                       ("zeta", []))]})
        self.assertEqual(snap["capabilities"]["release"]["state"], "available")

    def test_release_capability_is_unsupported_when_no_profile_publishes(self):
        release = {"profiles": {"forge-target": publication_free_profile()}}
        self.assertEqual(
            resolve_project.release_capability(release, source_contract(), Path("/nonexistent")),
            self.UNSUPPORTED)

    def test_an_inadmissible_profile_still_lists_its_target(self):
        profile = forge_profile()
        del profile["publication"]["actions"][0]["observation_deadline_ms"]
        snap = self.snapshot(self.profiles(profile))
        self.assertEqual(snap["capabilities"]["release"]["reason_code"],
                         "release_profile_inadmissible")
        self.assertEqual(snap["release"]["targets"][0]["operations"], ["release", "tag"])

    def test_a_publication_free_profile_exposes_its_target_and_no_capability(self):
        snap = self.snapshot(self.declaring(forge_target=publication_free_profile()))
        self.assertEqual(snap["release"], {"targets": [{
            "profile": "forge-target", "adapter": "github-forge",
            "target": self.REPOSITORY, "operations": []}]})
        self.assertEqual(snap["capabilities"]["release"], self.UNSUPPORTED)
        self.assertEqual(sorted(snap), ["bindings", "capabilities", "production", "project",
                                        "release", "schema_version"])

    def test_a_publication_free_profile_needs_no_adapter_executable(self):
        snap = self.snapshot(self.declaring(forge_target=publication_free_profile()),
                             stubs=("just", "codex-companion"))
        self.assertEqual(snap["capabilities"]["release"], self.UNSUPPORTED)

    def test_a_publication_free_target_for_another_repository_is_refused(self):
        for member, value in (("repository", "elsewhere/other"), ("branch", "dev")):
            with self.subTest(member=member):
                profile = publication_free_profile()
                profile["bindings"]["targets"]["repository"][member] = value
                code, payload, _ = self.resolve(
                    self.make_root(self.declaring(forge_target=profile)))
                error = self.assert_refusal(code, payload, "invalid_contract")
                self.assertEqual(
                    [v["pointer"] for v in error["violations"]],
                    ["/release/profiles/forge-target/bindings/targets/repository/" + member])
                self.assertEqual(error["repair_id"], "contract.release.same_repository")
                self.assertNotIn("release", payload)

    def test_one_publishing_profile_beside_a_publication_free_one_is_available(self):
        free = publication_free_profile()
        free["target"]["concurrency_keys"] = ["release/fagenorn/nix-config/target-only"]
        snap = self.snapshot(self.declaring(forge_target=free, github_release=forge_profile()))
        self.assertEqual(snap["capabilities"]["release"]["state"], "available")
        self.assertEqual([(t["profile"], t["operations"]) for t in snap["release"]["targets"]],
                         [("forge-target", []), ("github-release", ["release", "tag"])])


class HostLocalReleaseTest(ResolverTestCase):
    """Issue 547 AC1: a host-local activation profile resolves through the real registry."""

    STUBS = ("gh", "git", "just", "codex-companion", "claude-bash-lifecycle-guard",
             "codesign", "security", "launchctl")

    def contract(self):
        # The publication-free profile supplies the `github_repository` target the guard rows need.
        contract = source_contract()
        contract["release"] = {"profiles": {
            "argus": json.loads((RELEASE_FIXTURES / "argus-shaped-profile.json").read_text("utf-8")),
            "forge-target": publication_free_profile()}}
        return contract

    def snapshot(self, stubs):
        code, out, err = run_with_path(str(make_stub_bin(stubs)), "resolve", "--repo-root",
                                       str(self.make_root(self.contract())), home=self.home)
        self.assertEqual(code, 0, err or out)
        return json.loads(out)

    def test_the_argus_shaped_contract_resolves_available(self):
        snap = self.snapshot(self.STUBS)
        self.assertEqual(snap["capabilities"]["release"],
                         {"state": "available", "reason_code": None, "repair_id": None})
        self.assertEqual(
            [(t["profile"], t["adapter"], t["target"], t["operations"])
             for t in snap["release"]["targets"]],
            [("argus", "launchd-agent",
              {"handle": "daemon", "kind": "launchd_gui_agent", "label": "dev.argus.daemon"},
              ["activate"]),
             ("argus", "codesigned-artifact",
              {"handle": "notifier", "kind": "installed_bundle",
               "path": "~/Library/Application Support/Argus/Argus.app"}, ["install"]),
             ("forge-target", "github-forge",
              {"handle": "repository", "kind": "github_repository",
               "repository": "fagenorn/nix-config", "branch": "main"}, [])])

    def test_a_missing_launchctl_blocks_the_capability(self):
        snap = self.snapshot(self.STUBS[:-1])
        self.assertEqual(snap["capabilities"]["release"], {
            "state": "blocked", "reason_code": "release_adapter_unavailable",
            "repair_id": "capability.release.release_adapter_unavailable"})


class ContradictionTest(ResolverTestCase):
    def refuse(self, contract: dict) -> dict:
        code, payload, _ = self.resolve(self.make_root(contract))
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"]["code"], "invalid_contract")
        return payload["error"]

    def test_supported_tracker_with_kind_none_is_a_contract_error(self):
        contract = source_contract()
        contract["bindings"]["tracker"]["kind"] = "none"
        self.assertIn("/bindings/tracker/kind",
                      [v["pointer"] for v in self.refuse(contract)["violations"]])

    def test_supported_tracker_with_an_empty_cli_is_a_contract_error(self):
        contract = source_contract()
        contract["bindings"]["tracker"]["cli"] = ""
        self.refuse(contract)

    def test_supported_worktrees_with_a_non_git_vcs_is_a_contract_error(self):
        contract = source_contract()
        contract["bindings"]["vcs"]["kind"] = "hg"
        self.refuse(contract)

    def test_supported_knowledge_with_an_empty_path_list_is_a_contract_error(self):
        contract = source_contract()
        contract["bindings"]["paths"]["standards"] = []
        self.assertIn("/bindings/paths/standards",
                      [v["pointer"] for v in self.refuse(contract)["violations"]])

    def test_supported_verification_with_no_ids_is_a_contract_error(self):
        contract = source_contract()
        contract["bindings"]["workflow"]["verification"] = []
        self.refuse(contract)

    def test_supported_review_with_a_null_id_is_a_contract_error(self):
        contract = source_contract()
        contract["bindings"]["workflow"]["review"]["plan"] = None
        self.refuse(contract)

    def test_unsupported_capabilities_impose_no_binding_requirement(self):
        contract = source_contract()
        contract["release"] = "unsupported"
        code, _, err = self.resolve(self.make_root(contract))
        self.assertEqual(code, 0, err)


class RequireTest(ResolverTestCase):
    def test_requiring_an_unsupported_capability_refuses(self):
        root = self.make_root()
        code, out, _ = run_with_path(
            str(make_stub_bin(("gh", "git", "just", "codex-companion"))),
            "resolve", "--repo-root", str(root), "--require", "knowledge.hints",
            home=self.home)
        payload = json.loads(out)
        self.assertEqual(code, 2)
        error = payload["error"]
        self.assertEqual(error["code"], "capability_unavailable")
        self.assertEqual([v["pointer"] for v in error["violations"]],
                         ["/capabilities/knowledge.hints"])
        self.assertEqual(error["repair_id"], "capability.knowledge.hints.unsupported")
        self.assertNotIn("schema_version", payload)

    def test_requiring_a_blocked_capability_names_its_reason_code(self):
        root = self.make_root()
        code, out, _ = run_with_path(
            str(make_stub_bin(("git", "just", "codex-companion"))),
            "resolve", "--repo-root", str(root), "--require", "tracker",
            home=self.home)
        error = json.loads(out)["error"]
        self.assertEqual(code, 2)
        self.assertEqual(error["code"], "capability_unavailable")
        self.assertEqual(error["repair_id"], "capability.tracker.tracker_cli_missing")

    def test_several_offending_requirements_are_reported_in_pointer_order(self):
        root = self.make_root()
        code, out, _ = run_with_path(
            str(make_stub_bin(("gh", "git", "just", "codex-companion"))),
            "resolve", "--repo-root", str(root),
            "--require", "knowledge.hints", "--require", "knowledge.context",
            home=self.home)
        error = json.loads(out)["error"]
        self.assertEqual(code, 2)
        pointers = [v["pointer"] for v in error["violations"]]
        self.assertEqual(pointers, ["/capabilities/knowledge.context",
                                    "/capabilities/knowledge.hints"])
        self.assertEqual(error["repair_id"], "capability.knowledge.context.unsupported")

    def test_requiring_an_available_capability_returns_the_snapshot(self):
        root = self.make_root()
        code, out, err = run_with_path(
            str(make_stub_bin(("gh", "git", "just", "codex-companion"))),
            "resolve", "--repo-root", str(root), "--require", "tracker",
            home=self.home)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["schema_version"], 2)

    def test_an_unknown_require_name_is_an_argparse_usage_error(self):
        root = self.make_root()
        code, out, err = run("resolve", "--repo-root", str(root),
                             "--require", "orchestration", home=self.home)
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("orchestration", err)


class NoSubprocessTest(ResolverTestCase):
    def test_readiness_runs_no_child_process(self):
        """An empty PATH must still produce a snapshot, not an execution error."""
        root = self.make_root()
        code, out, err = run_with_path(
            str(make_stub_bin(())), "resolve", "--repo-root", str(root),
            home=self.home)
        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out)["schema_version"], 2)

    def test_platform_status_runs_no_child_process(self):
        """R3.6: the administrative operation reads too, and starts nothing."""
        root = self.make_root()
        code, out, err = run_with_path(
            str(make_stub_bin(())), "platform-status", "--repo-root", str(root),
            "--fleet", home=self.home)
        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        payload = json.loads(out)
        self.assertTrue(payload["compatibility"]["compatible"])
        self.assertEqual(payload["fleet"], [])


class WriteProjectionsTest(ResolverTestCase):
    def write(self, root: Path) -> tuple[int, object, str]:
        code, out, err = run("write-projections", "--repo-root", str(root),
                             home=self.home)
        try:
            payload: object = json.loads(out)
        except json.JSONDecodeError:
            payload = None
        return code, payload, err

    def actions(self, payload: object) -> dict:
        return {p["id"]: p["action"] for p in payload["projections"]}

    def test_a_fresh_root_writes_both_projections(self):
        root = self.make_root(projections=False)
        code, payload, err = self.write(root)
        self.assertEqual(code, 0, err)
        self.assertEqual(sorted(payload), ["projections"])
        self.assertEqual(self.actions(payload),
                         {"codex.entry": "written", "claude.entry": "written"})
        self.assertTrue((root / "AGENTS.md").is_file())

    def test_the_codex_target_is_header_blank_line_then_the_source(self):
        root = self.make_root(projections=False)
        source = (root / ".agents" / "instructions" / "bootstrap.md").read_bytes()
        self.assertEqual(self.write(root)[0], 0)
        rendered = (root / "AGENTS.md").read_bytes()
        self.assertEqual(rendered, CODEX_HEADER.encode() + b"\n\n" + source)

    def test_the_claude_target_keeps_its_authored_body_and_gains_one_line(self):
        root = self.make_root(projections=False)
        body = (root / "CLAUDE.md").read_text("utf-8")
        self.assertEqual(self.write(root)[0], 0)
        after = (root / "CLAUDE.md").read_text("utf-8")
        self.assertIn(body, after)
        self.assertEqual(after.splitlines().count(MANAGED_LINE), 1)

    def test_a_second_run_reports_unchanged_and_touches_no_mtime(self):
        root = self.make_root(projections=False)
        self.assertEqual(self.write(root)[0], 0)
        before = {name: (root / name).stat().st_mtime_ns
                  for name in ("AGENTS.md", "CLAUDE.md")}
        code, payload, err = self.write(root)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.actions(payload),
                         {"codex.entry": "unchanged", "claude.entry": "unchanged"})
        after = {name: (root / name).stat().st_mtime_ns
                 for name in ("AGENTS.md", "CLAUDE.md")}
        self.assertEqual(before, after)

    def test_a_hand_edited_codex_target_is_rewritten(self):
        root = self.make_root()
        self.assertEqual(self.write(root)[0], 0)
        (root / "AGENTS.md").write_bytes(b"hand written\n")
        code, payload, err = self.write(root)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.actions(payload)["codex.entry"], "written")
        source = (root / ".agents" / "instructions" / "bootstrap.md").read_bytes()
        self.assertEqual((root / "AGENTS.md").read_bytes(),
                         CODEX_HEADER.encode() + b"\n\n" + source)

    def test_a_missing_claude_target_is_created_holding_only_the_line(self):
        root = self.make_root()
        (root / "CLAUDE.md").unlink()
        contract = source_contract()
        contract["bindings"]["paths"]["architecture"] = ["AGENTS.md"]
        (root / ".agents" / "project.json").write_text(
            json.dumps(contract), encoding="utf-8")
        self.assertEqual(self.write(root)[0], 0)
        self.assertEqual((root / "CLAUDE.md").read_text("utf-8"),
                         MANAGED_LINE + "\n")

    def test_a_duplicated_managed_line_is_refused_and_not_rewritten(self):
        root = self.make_root()
        (root / "CLAUDE.md").write_text(
            f"# body\n{MANAGED_LINE}\nmore\n{MANAGED_LINE}\n", encoding="utf-8")
        before = (root / "CLAUDE.md").read_text("utf-8")
        code, payload, _ = self.write(root)
        self.assertEqual(code, 2)
        error = payload["error"]
        self.assertEqual(error["code"], "invalid_projection")
        self.assertEqual(error["repair_id"], "projection.claude.entry.stale")
        self.assertEqual([v["pointer"] for v in error["violations"]],
                         ["/projections/claude.entry"])
        self.assertEqual((root / "CLAUDE.md").read_text("utf-8"), before)

    def test_a_missing_source_is_a_contract_error(self):
        root = self.make_root()
        (root / ".agents" / "instructions" / "bootstrap.md").unlink()
        code, payload, _ = self.write(root)
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"]["code"], "invalid_contract")
        self.assertEqual(payload["error"]["repair_id"],
                         "contract.projections.source_missing")

    def test_rendering_is_deterministic_across_runs(self):
        root = self.make_root()
        self.assertEqual(self.write(root)[0], 0)
        first = (root / "AGENTS.md").read_bytes()
        (root / "AGENTS.md").unlink()
        self.assertEqual(self.write(root)[0], 0)
        self.assertEqual((root / "AGENTS.md").read_bytes(), first)

    def test_a_write_preserves_the_targets_permission_bits(self):
        """The atomic replace must not narrow the mode tempfile creates at."""
        root = self.make_root(projections=False)
        # 0750, a mode no other actor here produces: under the umask below a
        # created file lands on 0644 and `tempfile` creates at 0600, so an
        # implementation that ignored the existing target's bits — whichever
        # of those two it fell back to — fails this assertion instead of
        # matching it by coincidence (COR-004).
        os.chmod(root / "CLAUDE.md", 0o750)
        # The child inherits this umask, so the created target's mode is a
        # fixed expectation rather than whatever the machine happens to set.
        previous = os.umask(0o022)
        self.addCleanup(os.umask, previous)
        self.assertEqual(self.write(root)[0], 0)
        kept = (root / "CLAUDE.md").stat().st_mode & 0o777
        self.assertEqual(oct(kept), oct(0o750))
        created = (root / "AGENTS.md").stat().st_mode & 0o777
        self.assertEqual(oct(created), oct(0o644))
        self.assertTrue(created & stat.S_IRGRP and created & stat.S_IROTH,
                        oct(created))

    def test_no_stray_temporary_file_survives_a_write(self):
        root = self.make_root(projections=False)
        before = sorted(path.name for path in root.iterdir())
        self.assertEqual(self.write(root)[0], 0)
        self.assertEqual(sorted(path.name for path in root.iterdir()),
                         sorted([*before, "AGENTS.md"]))

    def test_a_failed_replace_leaves_no_temporary_file_behind(self):
        """A non-empty directory cannot be replaced by a file, so the write
        fails with the temporary file already on disk."""
        root = self.make_root(projections=False)
        (root / "AGENTS.md").mkdir()
        (root / "AGENTS.md" / "occupant").write_text("x", encoding="utf-8")
        before = sorted(path.name for path in root.iterdir())
        code, _, _ = self.write(root)
        self.assertEqual(code, 2)
        self.assertEqual(sorted(path.name for path in root.iterdir()), before)


class ProjectionCollisionTest(ResolverTestCase):
    """The writer visits entries in order and never re-reads what it wrote, so
    a collision between two declared entries has to be refused by the validator
    or it exits 0 having left one projection stale.
    """

    def contract_with(self, mutate) -> dict:
        contract = copy.deepcopy(source_contract())
        mutate(contract["projections"])
        return contract

    def refusal(self, contract: dict) -> dict:
        root = self.make_root(contract, projections=False)
        before = tree_snapshot(root)
        code, out, err = run("write-projections", "--repo-root", str(root),
                             home=self.home)
        self.assertEqual(code, 2, err)
        # The refusal precedes every write: nothing under the root moved.
        self.assertEqual(tree_snapshot(root), before)
        return json.loads(out)["error"]

    def test_two_entries_on_one_target_are_refused(self):
        error = self.refusal(self.contract_with(
            lambda entries: entries[1].__setitem__("target", entries[0]["target"])))
        self.assertEqual(error["code"], "invalid_contract")
        self.assertEqual(error["repair_id"],
                         "contract.projections.duplicate_target")
        self.assertEqual([v["pointer"] for v in error["violations"]],
                         ["/projections/1/target"])

    def test_a_target_that_is_also_a_source_is_refused(self):
        error = self.refusal(self.contract_with(
            lambda entries: entries[0].__setitem__(
                "target", entries[0]["source"])))
        self.assertEqual(error["code"], "invalid_contract")
        self.assertEqual(error["repair_id"],
                         "contract.projections.target_is_source")
        self.assertEqual([v["pointer"] for v in error["violations"]],
                         ["/projections/0/target"])

    def test_a_nested_target_is_written_rather_than_failing_on_its_parent(self):
        """`generated/AGENTS.md` is a safe path the validator accepts; the
        writer must create the directory it names instead of surfacing the
        missing parent as `resolver_failure`.
        """
        contract = self.contract_with(
            lambda entries: entries[0].__setitem__("target", "generated/AGENTS.md"))
        root = self.make_root(contract, projections=False)
        code, out, err = run("write-projections", "--repo-root", str(root),
                             home=self.home)
        self.assertEqual(code, 0, err)
        self.assertEqual(
            {p["id"]: p["action"] for p in json.loads(out)["projections"]},
            {"codex.entry": "written", "claude.entry": "written"})
        source = (root / ".agents" / "instructions" / "bootstrap.md").read_bytes()
        self.assertEqual((root / "generated" / "AGENTS.md").read_bytes(),
                         CODEX_HEADER.encode() + b"\n\n" + source)


class ConformanceWorkflowProjectionTest(ResolverTestCase):
    """The `conformance_workflow` kind: a generated workflow with no source."""

    def run_in(self, command: str, root: Path) -> tuple[int, object, str]:
        code, out, err = run(command, "--repo-root", str(root), home=self.home)
        try:
            payload: object = json.loads(out)
        except json.JSONDecodeError:
            payload = None
        return code, payload, err

    def actions(self, payload: object) -> dict:
        return {p["id"]: p["action"] for p in payload["projections"]}

    def workflow_root(self) -> Path:
        return self.make_root(with_workflow_entry(source_contract()))

    def refusal(self, contract: dict, root: Path | None = None) -> dict:
        root = root or self.make_root(contract, projections=False)
        before = tree_snapshot(root)
        code, payload, err = self.run_in("write-projections", root)
        self.assertEqual(code, 2, err)
        self.assertEqual(tree_snapshot(root), before)
        return payload["error"]

    def pointers(self, error: dict) -> set:
        return {v["pointer"] for v in error["violations"]}

    def repairs(self, contract: dict) -> set:
        """Each (pointer, repair id) the entry validator reports for `contract`.

        The refusal on the wire carries one repair id for the whole list, so
        the per-violation ids are read from the validator itself.
        """
        found: list[dict] = []
        resolve_project.validate_projection_entries(contract, found)
        return {(v["pointer"], v["repair_id"]) for v in found}

    def assert_refused(self, contract: dict, pointer: str, repair_id: str,
                       root: Path | None = None) -> dict:
        error = self.refusal(contract, root)
        self.assertEqual(error["code"], "invalid_contract")
        self.assertIn(pointer, self.pointers(error))
        self.assertIn((pointer, repair_id), self.repairs(contract))
        return error

    def test_write_projections_writes_a_declared_conformance_workflow(self):
        root = self.workflow_root()
        code, payload, err = self.run_in("write-projections", root)
        self.assertEqual(code, 0, err)
        self.assertEqual(
            self.actions(payload),
            {"codex.entry": "unchanged", "claude.entry": "unchanged",
             "conformance.workflow": "written"})
        self.assertEqual((root / WORKFLOW_TARGET).read_bytes(), EXPECTED_LOCKED_WORKFLOW.encode())

    def test_the_render_is_the_pinned_text_with_the_branch_and_version(self):
        render = functools.partial(resolve_project.render_conformance_workflow, locked=False)
        self.assertEqual(render("main", 2), EXPECTED_WORKFLOW.encode())
        self.assertEqual(
            render("trunk", 3),
            EXPECTED_WORKFLOW.replace('- "main"', '- "trunk"')
            .replace("project schema 2", "project schema 3").encode())
        lines = render("null", 2).decode().splitlines()
        self.assertEqual(lines.count('      - "null"'), 2)
        self.assertNotIn("      - null", lines)
        with self.assertRaises(ValueError):
            render("main: x", 2)

    def test_a_second_write_reports_the_workflow_unchanged(self):
        root = self.workflow_root()
        self.assertEqual(self.run_in("write-projections", root)[0], 0)
        target = root / WORKFLOW_TARGET
        before = target.stat().st_mtime_ns
        code, payload, err = self.run_in("write-projections", root)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.actions(payload)["conformance.workflow"],
                         "unchanged")
        self.assertEqual(target.stat().st_mtime_ns, before)

    def test_a_hand_edited_or_missing_workflow_is_named_and_write_projections_repairs_it(self):
        root = self.workflow_root()
        self.assertEqual(self.run_in("write-projections", root)[0], 0)
        target = root / WORKFLOW_TARGET
        with target.open("ab") as handle:
            handle.write(b"# hand edit\n")
        code, payload, _ = self.run_in("check-projections", root)
        self.assertEqual(code, 2)
        error = payload["error"]
        self.assertEqual(error["code"], "invalid_projection")
        self.assertEqual(error["repair_id"],
                         "projection.conformance.workflow.stale")
        self.assertEqual([v["pointer"] for v in error["violations"]],
                         ["/projections/conformance.workflow"])
        code, payload, err = self.run_in("write-projections", root)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.actions(payload)["conformance.workflow"],
                         "written")
        self.assertEqual(target.read_bytes(), EXPECTED_LOCKED_WORKFLOW.encode())
        self.assertEqual(self.run_in("check-projections", root)[0], 0)
        target.unlink()
        code, payload, _ = self.run_in("check-projections", root)
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"]["repair_id"],
                         "projection.conformance.workflow.missing")
        self.assertEqual(self.run_in("write-projections", root)[0], 0)
        self.assertEqual(target.read_bytes(), EXPECTED_LOCKED_WORKFLOW.encode())

    def test_a_symlinked_workflow_directory_is_refused_and_nothing_is_written_through_it(self):
        root = self.workflow_root()
        with tempfile.TemporaryDirectory() as outside_name:
            outside = Path(outside_name)
            (root / ".github").mkdir()
            (root / ".github" / "workflows").symlink_to(outside)
            before = sorted(outside.iterdir())
            code, payload, err = self.run_in("write-projections", root)
            self.assertEqual(code, 2, err)
            error = payload["error"]
            self.assertEqual(error["code"], "invalid_projection")
            self.assertEqual([v["pointer"] for v in error["violations"]],
                             ["/projections/conformance.workflow"])
            self.assertEqual(sorted(outside.iterdir()), before)
            self.assertEqual(list(outside.iterdir()), [])

    def test_a_workflow_entry_carries_only_id_kind_and_target(self):
        base = source_contract()
        for member, value in (("agent", "codex"),
                              ("source", ".agents/instructions/bootstrap.md")):
            contract = with_workflow_entry(base)
            contract["projections"][2][member] = value
            self.assert_refused(contract, f"/projections/2/{member}",
                                "contract.projections.member_unexpected")
        contract = with_workflow_entry(base)
        del contract["projections"][2]["target"]
        self.assert_refused(contract, "/projections/2/target",
                            "contract.projections.member_missing")
        contract = copy.deepcopy(base)
        del contract["projections"][0]["source"]
        self.assert_refused(contract, "/projections/0/source",
                            "contract.projections.member_missing")

    def test_a_second_conformance_workflow_entry_is_refused(self):
        contract = with_workflow_entry(source_contract())
        contract["projections"].append({
            "id": "conformance.other", "kind": "conformance_workflow",
            "target": ".github/workflows/other.yaml"})
        self.assert_refused(
            contract, "/projections/3/kind",
            "contract.projections.duplicate_conformance_workflow")

    def test_an_unsafe_integration_branch_is_refused_only_with_a_declared_workflow(self):
        contract = source_contract()
        contract["bindings"]["vcs"]["integration_branch"] = "main: x"
        self.assert_refused(
            with_workflow_entry(contract), "/bindings/vcs/integration_branch",
            "contract.projections.workflow_branch_unsafe")
        root = self.make_root(contract)
        code, _, err = self.run_in("write-projections", root)
        self.assertEqual(code, 0, err)

    def test_a_contract_without_the_entry_writes_no_workflow(self):
        root = self.make_root(projections=False)
        code, payload, err = self.run_in("write-projections", root)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.actions(payload),
                         {"codex.entry": "written", "claude.entry": "written"})
        self.assertFalse((root / ".github").exists())

    def test_a_workflow_entry_may_name_only_the_canonical_target(self):
        for target in (".agents/project.json", "AGENTS.md",
                       ".github/workflows/other.yaml"):
            with self.subTest(target=target):
                contract = with_workflow_entry(source_contract())
                contract["projections"][2]["target"] = target
                root = self.make_root(contract, projections=False)
                authored = (root / ".agents/project.json").read_bytes()
                self.assert_refused(contract, "/projections/2/target",
                                    "contract.projections.workflow_target", root)
                self.assertEqual((root / ".agents/project.json").read_bytes(),
                                 authored)

    def test_a_malformed_kind_or_vcs_is_a_refusal_not_a_crash(self):
        for kind in (["conformance_workflow"], {"x": 1}):
            with self.subTest(kind=kind):
                contract = with_workflow_entry(source_contract())
                contract["projections"][2]["kind"] = kind
                self.assert_refused(contract, "/projections/2/kind",
                                    "contract.projections.invalid_kind")
        for member, pointer in (("vcs", "/bindings/vcs"), ("bindings", "/bindings")):
            with self.subTest(member=member):
                contract = with_workflow_entry(source_contract())
                if member == "vcs":
                    contract["bindings"]["vcs"] = None
                else:
                    contract["bindings"] = None
                error = self.refusal(contract)
                self.assertEqual(error["code"], "invalid_contract")
                self.assertIn(pointer, self.pointers(error))
                self.assertNotIn("/bindings/vcs/integration_branch",
                                 self.pointers(error))
                self.assertNotIn("/bindings/vcs/integration_branch",
                                 {p for p, _ in self.repairs(contract)})


class CommittedProjectionTest(ResolverTestCase):
    def test_the_repository_projections_are_present_and_current(self):
        # P11: this means this repository's own live contract, not the pinned schema-1 fixture.
        self.assertTrue((REPO_ROOT / "AGENTS.md").is_file())
        code, out, err = run("check-projections", "--repo-root", str(REPO_ROOT), home=self.home)
        self.assertEqual(code, 0, err or out)
        payload = json.loads(out)
        self.assertEqual({p["action"] for p in payload["projections"]},
                         set() if not payload["projections"] else {"unchanged"})

    def test_the_committed_conformance_workflow_is_its_render(self):
        code, out, err = run("resolve", "--repo-root", str(REPO_ROOT), home=self.home)
        self.assertEqual(code, 0, err)
        branch = json.loads(out)["bindings"]["vcs"]["integration_branch"]
        code, out, err = run("platform-status", "--repo-root", str(REPO_ROOT),
                             home=self.home)
        self.assertEqual(code, 0, err)
        version = json.loads(out)["project"]["project_schema_version"]
        rendered = resolve_project.render_conformance_workflow(branch, version, locked=False)
        self.assertEqual(
            rendered,
            (REPO_ROOT / ".github" / "workflows" / "conformance.yaml").read_bytes(),
            "the committed conformance workflow differs from its render; regenerate it "
            "by writing render_conformance_workflow(integration_branch, "
            "project_schema_version) from `resolve-project resolve` and "
            "`resolve-project platform-status` over .github/workflows/conformance.yaml "
            "(the tree's own resolver, never by hand)")


class CheckProjectionsTest(ResolverTestCase):
    def check(self, root: Path) -> tuple[int, object, str]:
        code, out, err = run("check-projections", "--repo-root", str(root),
                             home=self.home)
        try:
            payload: object = json.loads(out)
        except json.JSONDecodeError:
            payload = None
        return code, payload, err

    def test_in_sync_reports_every_projection_unchanged(self):
        code, payload, err = self.check(self.make_root())
        self.assertEqual(code, 0, err)
        self.assertEqual(sorted(payload), ["projections"])
        self.assertEqual({p["action"] for p in payload["projections"]}, {"unchanged"})
        self.assertEqual([p["id"] for p in payload["projections"]],
                         ["codex.entry", "claude.entry"])

    def test_an_appended_byte_in_the_codex_target_is_drift(self):
        root = self.make_root()
        with (root / "AGENTS.md").open("a", encoding="utf-8") as handle:
            handle.write("\nhand edit\n")
        code, payload, _ = self.check(root)
        self.assertEqual(code, 2)
        error = payload["error"]
        self.assertEqual(error["code"], "invalid_projection")
        self.assertEqual([v["pointer"] for v in error["violations"]],
                         ["/projections/codex.entry"])
        self.assertEqual(error["repair_id"], "projection.codex.entry.stale")

    def test_a_missing_codex_target_is_drift(self):
        root = self.make_root()
        (root / "AGENTS.md").unlink()
        code, payload, _ = self.check(root)
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"]["repair_id"], "projection.codex.entry.missing")

    def test_a_deleted_managed_line_is_drift(self):
        root = self.make_root()
        (root / "CLAUDE.md").write_text("# authored body\n", encoding="utf-8")
        code, payload, _ = self.check(root)
        self.assertEqual(code, 2)
        error = payload["error"]
        self.assertEqual([v["pointer"] for v in error["violations"]],
                         ["/projections/claude.entry"])
        self.assertEqual(error["repair_id"], "projection.claude.entry.stale")

    def test_a_duplicated_managed_line_is_drift(self):
        root = self.make_root()
        with (root / "CLAUDE.md").open("a", encoding="utf-8") as handle:
            handle.write(MANAGED_LINE + "\n")
        code, payload, _ = self.check(root)
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"]["code"], "invalid_projection")

    def test_both_drifted_projections_are_reported_in_pointer_order(self):
        root = self.make_root()
        (root / "AGENTS.md").unlink()
        (root / "CLAUDE.md").write_text("# authored body\n", encoding="utf-8")
        code, payload, _ = self.check(root)
        self.assertEqual(code, 2)
        self.assertEqual([v["pointer"] for v in payload["error"]["violations"]],
                         ["/projections/claude.entry", "/projections/codex.entry"])
        self.assertEqual(payload["error"]["repair_id"],
                         "projection.claude.entry.stale")

    def test_a_missing_source_is_a_contract_error_not_drift(self):
        root = self.make_root()
        (root / ".agents" / "instructions" / "bootstrap.md").unlink()
        code, payload, _ = self.check(root)
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"]["code"], "invalid_contract")

    def test_check_projections_writes_nothing(self):
        """SF-001: the same three witnesses Task 1's `ReadOnlyTest` uses."""
        assert_read_only(self, self.make_root(), 0, "check-projections")

    def test_a_refusing_check_projections_writes_nothing(self):
        root = self.make_root()
        with (root / "AGENTS.md").open("a", encoding="utf-8") as handle:
            handle.write("x\n")
        assert_read_only(self, root, 2, "check-projections")

    def test_a_refusing_resolve_on_drift_writes_nothing(self):
        root = self.make_root()
        with (root / "AGENTS.md").open("a", encoding="utf-8") as handle:
            handle.write("x\n")
        assert_read_only(self, root, 2, "resolve")


class ResolveFreshnessTest(ResolverTestCase):
    def test_resolve_refuses_a_drifted_projection_with_no_snapshot(self):
        root = self.make_root()
        with (root / "AGENTS.md").open("a", encoding="utf-8") as handle:
            handle.write("hand edit\n")
        code, out, _ = run("resolve", "--repo-root", str(root), home=self.home)
        self.assertEqual(code, 2)
        payload = json.loads(out)
        self.assertEqual(sorted(payload), ["error"])
        self.assertEqual(payload["error"]["code"], "invalid_projection")
        for member in ("schema_version", "project", "bindings", "capabilities"):
            self.assertNotIn(f'"{member}"', out)

    def test_resolve_refuses_a_deleted_managed_line(self):
        root = self.make_root()
        (root / "CLAUDE.md").write_text("# authored body\n", encoding="utf-8")
        code, payload, _ = self.resolve(root)
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"]["code"], "invalid_projection")

    def test_resolve_still_writes_nothing_when_it_refuses(self):
        root = self.make_root()
        (root / "AGENTS.md").unlink()
        before = sorted(str(p.relative_to(root)) for p in root.rglob("*"))
        self.assertEqual(self.resolve(root)[0], 2)
        after = sorted(str(p.relative_to(root)) for p in root.rglob("*"))
        self.assertEqual(before, after)


class DriftGateTest(ResolverTestCase):
    """Seam 9: this repository's own committed contract must resolve."""

    def test_the_repository_resolves_and_its_projections_are_current(self):
        # P11: this means this repository's own live contract, not the pinned schema-1 fixture.
        code, out, err = run("resolve", "--repo-root", str(REPO_ROOT),
                             home=self.home)
        self.assertEqual(code, 0, err or out)
        snapshot = json.loads(out)
        self.assertEqual(snapshot["schema_version"], 2)
        self.assertEqual(sorted(snapshot["capabilities"]), sorted(CAPABILITY_NAMES))
        self.assertEqual(snapshot["project"]["id"], "fagenorn/nix-config")
        self.assertEqual(snapshot["project"]["root"], str(REPO_ROOT))
        # Resolution also succeeds when context is unsupported, so pin it.
        self.assertEqual(snapshot["capabilities"]["knowledge.context"]["state"],
                         "available")
        self.assertEqual(snapshot["bindings"]["paths"]["context"],
                         [str(REPO_ROOT / "docs/CONTEXT-MAP.md")])

    def test_the_repository_snapshot_reports_no_co_author_lines(self):
        # P11: this reads this repository's own live contract, not the pinned fixture.
        code, out, err = run("resolve", "--repo-root", str(REPO_ROOT),
                             home=self.home)
        self.assertEqual(code, 0, err or out)
        self.assertIs(
            json.loads(out)["bindings"]["vcs"]["commit"]["co_authored_by"], False)

    def test_the_repository_check_projections_is_clean(self):
        code, out, err = run("check-projections", "--repo-root", str(REPO_ROOT),
                             home=self.home)
        self.assertEqual(code, 0, err or out)
        projections = json.loads(out)["projections"]
        self.assertEqual({p["action"] for p in projections},
                         {"unchanged"} if projections else set())

    def test_eval_fixture_resolves_with_current_projections(self):
        code, out, err = run("resolve", "--repo-root", str(EVAL_FIXTURE), home=self.home)
        self.assertEqual(code, 0, err or out)
        snapshot = json.loads(out)
        self.assertEqual(snapshot["project"]["id"], "fixture/tinytask")
        self.assertEqual(
            snapshot["bindings"]["paths"]["artifacts"],
            {"specs": str(EVAL_FIXTURE / ".claude/specs"),
             "plans": str(EVAL_FIXTURE / ".claude/plans")},
        )
        self.assertEqual(
            {name: entry["state"] for name, entry in snapshot["capabilities"].items()},
            {"tracker": "unsupported", "worktrees": "available",
             "knowledge.context": "available", "knowledge.standards": "available",
             "knowledge.architecture": "available", "knowledge.hints": "unsupported",
             "verification": "available", "review.plan": "unsupported",
             "review.code": "unsupported", "release": "unsupported"},
        )
        code, out, err = run("check-projections", "--repo-root", str(EVAL_FIXTURE), home=self.home)
        self.assertEqual(code, 0, err or out)
        self.assertEqual({entry["action"] for entry in json.loads(out)["projections"]},
                         {"unchanged"})


class LightLaneTest(ResolverTestCase):
    """#279: the optional `bindings.workflow.light_lane` member (parent D13)."""

    VALID = {"mode": "shadow", "budget_minutes": 45,
             "risk_paths": ["python/agent_tools/project_contract/resolve_project.py",
                            "home/common/agent-skills/scripts/workflow*"]}

    def contract_with(self, light_lane):
        contract = source_contract()
        contract["bindings"]["workflow"]["light_lane"] = light_lane
        return contract

    def test_a_valid_light_lane_round_trips_unchanged(self):
        for light_lane in (self.VALID,
                           {"mode": "active", "budget_minutes": 1, "risk_paths": []}):
            with self.subTest(light_lane=light_lane):
                code, snap, err = self.resolve(self.make_root(self.contract_with(light_lane)))
                self.assertEqual(code, 0, err)
                self.assertEqual(snap["bindings"]["workflow"]["light_lane"], light_lane)

    def test_an_absent_member_stays_absent(self):
        contract = source_contract()
        contract["bindings"]["workflow"].pop("light_lane", None)
        code, snap, err = self.resolve(self.make_root(contract))
        self.assertEqual(code, 0, err)
        self.assertNotIn("light_lane", snap["bindings"]["workflow"])

    def test_null_stays_null(self):
        code, snap, err = self.resolve(self.make_root(self.contract_with(None)))
        self.assertEqual(code, 0, err)
        self.assertIn("light_lane", snap["bindings"]["workflow"])
        self.assertIsNone(snap["bindings"]["workflow"]["light_lane"])

    REFUSALS = (
        ([], "/bindings/workflow/light_lane", "contract.workflow.not_object"),
        ({**VALID, "lane": "light"}, "/bindings/workflow/light_lane/lane",
         "contract.workflow.member_unexpected"),
        ({"budget_minutes": 45, "risk_paths": []}, "/bindings/workflow/light_lane/mode",
         "contract.workflow.member_missing"),
        ({**VALID, "mode": "fast"}, "/bindings/workflow/light_lane/mode",
         "contract.workflow.light_lane_mode"),
        ({**VALID, "mode": 1}, "/bindings/workflow/light_lane/mode",
         "contract.workflow.light_lane_mode"),
        ({**VALID, "budget_minutes": 0}, "/bindings/workflow/light_lane/budget_minutes",
         "contract.workflow.not_positive_int"),
        ({**VALID, "budget_minutes": -5}, "/bindings/workflow/light_lane/budget_minutes",
         "contract.workflow.not_positive_int"),
        ({**VALID, "budget_minutes": True}, "/bindings/workflow/light_lane/budget_minutes",
         "contract.workflow.not_positive_int"),
        ({**VALID, "risk_paths": "python/*"}, "/bindings/workflow/light_lane/risk_paths",
         "contract.workflow.not_list"),
        ({**VALID, "risk_paths": ["../outside/*"]}, "/bindings/workflow/light_lane/risk_paths/0",
         "contract.workflow.unsafe_path"),
        ({**VALID, "risk_paths": ["/abs/*"]}, "/bindings/workflow/light_lane/risk_paths/0",
         "contract.workflow.unsafe_path"),
        ({**VALID, "risk_paths": [""]}, "/bindings/workflow/light_lane/risk_paths/0",
         "contract.workflow.unsafe_path"),
        ({**VALID, "risk_paths": ["ok/*", 3]}, "/bindings/workflow/light_lane/risk_paths/1",
         "contract.workflow.unsafe_path"),
        # COR-003: contract globs are matched against canonical paths unchanged,
        # so a non-canonical glob could never match and is refused.
        ({**VALID, "risk_paths": ["./a.py"]}, "/bindings/workflow/light_lane/risk_paths/0",
         "contract.workflow.noncanonical_path"),
        ({**VALID, "risk_paths": ["ok/*", "a//b.py"]},
         "/bindings/workflow/light_lane/risk_paths/1", "contract.workflow.noncanonical_path"),
        ({**VALID, "risk_paths": ["a/"]}, "/bindings/workflow/light_lane/risk_paths/0",
         "contract.workflow.noncanonical_path"),
        ({**VALID, "risk_paths": ["a\\b.py"]}, "/bindings/workflow/light_lane/risk_paths/0",
         "contract.workflow.noncanonical_path"),
        ({**VALID, "risk_paths": ["a/./b.py"]}, "/bindings/workflow/light_lane/risk_paths/0",
         "contract.workflow.noncanonical_path"),
    )

    def test_canonical_glob_patterns_are_accepted(self):
        light_lane = {**self.VALID, "risk_paths": ["src/**/*.py", "*.nix", "a/[bc]?.py"]}
        code, snap, err = self.resolve(self.make_root(self.contract_with(light_lane)))
        self.assertEqual(code, 0, err)
        self.assertEqual(snap["bindings"]["workflow"]["light_lane"], light_lane)

    def test_each_malformed_light_lane_is_refused_with_its_pointer(self):
        for light_lane, pointer, repair_id in self.REFUSALS:
            with self.subTest(pointer=pointer, light_lane=light_lane):
                code, payload, _ = self.resolve(self.make_root(self.contract_with(light_lane)))
                self.assertEqual(code, 2)
                error = payload["error"]
                self.assertEqual(error["code"], "invalid_contract")
                self.assertEqual(error["repair_id"], repair_id)
                self.assertEqual([v["pointer"] for v in error["violations"]], [pointer])


class StallMinutesTest(ResolverTestCase):
    """#310 D1: the optional `bindings.workflow.orchestration.stall_minutes` member."""

    POINTER = "/bindings/workflow/orchestration/stall_minutes"

    def contract_with(self, **members):
        contract = source_contract()
        orchestration = contract["bindings"]["workflow"]["orchestration"]
        orchestration.pop("stall_minutes", None)
        orchestration.update(members)
        return contract

    def test_absent_null_and_positive_values_round_trip(self):
        for members in ({}, {"stall_minutes": None}, {"stall_minutes": 1},
                        {"stall_minutes": 90}):
            with self.subTest(members=members):
                code, snap, err = self.resolve(self.make_root(self.contract_with(**members)))
                self.assertEqual(code, 0, err)
                self.assertEqual(snap["bindings"]["workflow"]["orchestration"],
                                 {"max_parallel": 2, "attempt_budget_minutes": 240, **members})

    def test_each_malformed_value_is_refused_with_its_pointer(self):
        for value in (0, -5, True, False, "90", 1.5, [90]):
            with self.subTest(value=value):
                code, payload, _ = self.resolve(
                    self.make_root(self.contract_with(stall_minutes=value)))
                self.assertEqual(code, 2)
                error = payload["error"]
                self.assertEqual((error["code"], error["repair_id"]),
                                 ("invalid_contract", "contract.workflow.not_positive_int"))
                self.assertEqual([v["pointer"] for v in error["violations"]], [self.POINTER])


class VerificationConditionsTest(ResolverTestCase):
    """Issue 437: the optional `bindings.workflow.verification_conditions` member (D1, D2)."""

    POINTER = "/bindings/workflow/verification_conditions"
    CONDITION = {"when_changed": ["python/*", "tests/*", "justfile"],
                 "skip_reason": "no agent-tooling paths changed"}
    VALID = {"agent-workflow-tests": CONDITION}
    FLAG = {"pre_commit": True}
    ABSENT = object()

    def contract_with(self, conditions):
        contract = source_contract()
        workflow = contract["bindings"]["workflow"]
        workflow["verification"] = ["nix-build", "agent-workflow-tests"]
        workflow.pop("verification_conditions", None)
        if conditions is not self.ABSENT:
            workflow["verification_conditions"] = conditions
        return contract

    def resolved_member(self, conditions):
        code, snap, err = self.resolve(self.make_root(self.contract_with(conditions)))
        self.assertEqual(code, 0, err)
        return snap["bindings"]["workflow"]

    def test_a_valid_member_round_trips_unchanged(self):
        globbed = {"agent-workflow-tests": {
            "when_changed": ["src/**/*.py", "*.nix", "a/[bc]?.py", "AGENTS.md"],
            "skip_reason": "nothing the suite reads changed"}}
        for conditions in (self.VALID, globbed, {}):
            with self.subTest(conditions=conditions):
                workflow = self.resolved_member(conditions)
                # Passed through as authored: no glob is made absolute (D1).
                self.assertEqual(workflow["verification_conditions"], conditions)
                self.assertEqual(workflow["verification"],
                                 ["nix-build", "agent-workflow-tests"])

    def test_an_absent_member_stays_absent(self):
        self.assertNotIn("verification_conditions", self.resolved_member(self.ABSENT))

    def test_null_stays_null(self):
        workflow = self.resolved_member(None)
        self.assertIn("verification_conditions", workflow)
        self.assertIsNone(workflow["verification_conditions"])

    REFUSALS = (
        # (member, pointer suffix, repair id); the suffix is rooted at POINTER.
        ([], "", "contract.workflow.not_object"),
        ("python/*", "", "contract.workflow.not_object"),
        ({"lint": CONDITION}, "/lint", "contract.workflow.unknown_verification_id"),
        ({"agent-workflow-tests": ["python/*"]}, "/agent-workflow-tests",
         "contract.workflow.not_object"),
        ({"agent-workflow-tests": {"skip_reason": "x"}},
         "/agent-workflow-tests/when_changed", "contract.workflow.member_missing"),
        ({"agent-workflow-tests": {"when_changed": ["python/*"]}},
         "/agent-workflow-tests/skip_reason", "contract.workflow.member_missing"),
        # The issue's "unknown key".
        ({"agent-workflow-tests": {**CONDITION, "paths": ["python/*"]}},
         "/agent-workflow-tests/paths", "contract.workflow.member_unexpected"),
        ({"agent-workflow-tests": {**CONDITION, "when_changed": "python/*"}},
         "/agent-workflow-tests/when_changed", "contract.workflow.not_list"),
        # The issue's "empty path list".
        ({"agent-workflow-tests": {**CONDITION, "when_changed": []}},
         "/agent-workflow-tests/when_changed", "contract.workflow.empty_path_list"),
        # The issue's "absolute path".
        ({"agent-workflow-tests": {**CONDITION, "when_changed": ["/abs/*"]}},
         "/agent-workflow-tests/when_changed/0", "contract.workflow.unsafe_path"),
        ({"agent-workflow-tests": {**CONDITION, "when_changed": ["../outside/*"]}},
         "/agent-workflow-tests/when_changed/0", "contract.workflow.unsafe_path"),
        ({"agent-workflow-tests": {**CONDITION, "when_changed": ["python/*", ""]}},
         "/agent-workflow-tests/when_changed/1", "contract.workflow.unsafe_path"),
        ({"agent-workflow-tests": {**CONDITION, "when_changed": ["python/*", 3]}},
         "/agent-workflow-tests/when_changed/1", "contract.workflow.unsafe_path"),
        ({"agent-workflow-tests": {**CONDITION, "when_changed": ["./a.py"]}},
         "/agent-workflow-tests/when_changed/0", "contract.workflow.noncanonical_path"),
        ({"agent-workflow-tests": {**CONDITION, "when_changed": ["a/"]}},
         "/agent-workflow-tests/when_changed/0", "contract.workflow.noncanonical_path"),
        ({"agent-workflow-tests": {**CONDITION, "when_changed": ["a\\b.py"]}},
         "/agent-workflow-tests/when_changed/0", "contract.workflow.noncanonical_path"),
        ({"agent-workflow-tests": {**CONDITION, "skip_reason": ""}},
         "/agent-workflow-tests/skip_reason", "contract.workflow.not_string"),
        ({"agent-workflow-tests": {**CONDITION, "skip_reason": 7}},
         "/agent-workflow-tests/skip_reason", "contract.workflow.not_string"),
        ({"nix-build": CONDITION, "agent-workflow-tests": CONDITION}, "",
         "contract.workflow.no_unconditional_verification"),
        # Issue 771 D2: the pre_commit flag.
        ({"agent-workflow-tests": {"pre_commit": "yes"}},
         "/agent-workflow-tests/pre_commit", "contract.workflow.not_boolean"),
        ({"agent-workflow-tests": {"pre_commit": True, "skip_reason": "x"}},
         "/agent-workflow-tests/when_changed", "contract.workflow.member_missing"),
        ({"agent-workflow-tests": {"pre_commit": True, "when_changed": ["python/*"]}},
         "/agent-workflow-tests/skip_reason", "contract.workflow.member_missing"),
        ({"nix-build": {**CONDITION, "pre_commit": True}, "agent-workflow-tests": CONDITION},
         "", "contract.workflow.no_unconditional_verification"),
    )

    def test_a_pre_commit_flag_resolves_into_the_snapshot(self):
        # Issue 771 AC1 (D2, D3): the flag rides alone or beside a condition, and a
        # flag-only entry on every declared id leaves them all unconditional.
        for conditions in (
                {"agent-workflow-tests": self.FLAG},
                {"agent-workflow-tests": {**self.CONDITION, "pre_commit": True}},
                {"agent-workflow-tests": {"pre_commit": False}},
                {"nix-build": self.FLAG, "agent-workflow-tests": self.CONDITION},
                {"nix-build": self.FLAG, "agent-workflow-tests": self.FLAG}):
            with self.subTest(conditions=conditions):
                workflow = self.resolved_member(conditions)
                self.assertEqual(workflow["verification_conditions"], conditions)

    def test_a_pre_commit_flag_on_an_undeclared_id_is_refused(self):
        # Issue 771 AC1 (D4): the unknown-id rule covers a flag-only entry.
        code, payload, _ = self.resolve(self.make_root(self.contract_with({"lint": self.FLAG})))
        error = self.assert_refusal(code, payload, "invalid_contract")
        self.assertEqual(error["repair_id"], "contract.workflow.unknown_verification_id")
        self.assertEqual([v["pointer"] for v in error["violations"]], [self.POINTER + "/lint"])

    def test_each_malformed_member_is_refused_with_its_pointer(self):
        for conditions, suffix, repair_id in self.REFUSALS:
            with self.subTest(pointer=suffix, conditions=conditions):
                code, payload, _ = self.resolve(
                    self.make_root(self.contract_with(conditions)))
                error = self.assert_refusal(code, payload, "invalid_contract")
                self.assertEqual(error["repair_id"], repair_id)
                self.assertEqual([v["pointer"] for v in error["violations"]],
                                 [self.POINTER + suffix])
                self.assertTrue(error["violations"][0]["message"])

    def test_a_non_string_verification_id_is_reported_once_and_never_crashes(self):
        # Every string id is conditional, so the unconditional-id check reaches
        # the list entry and must skip it rather than hash it.
        contract = self.contract_with(
            {"nix-build": self.CONDITION, "agent-workflow-tests": self.CONDITION})
        contract["bindings"]["workflow"]["verification"] = [
            "nix-build", "agent-workflow-tests", ["nix-build"]]
        code, payload, _ = self.resolve(self.make_root(contract))
        error = self.assert_refusal(code, payload, "invalid_contract")
        self.assertEqual([v["pointer"] for v in error["violations"]],
                         ["/bindings/workflow/verification/2"])


class RequiredChecksTest(ResolverTestCase):
    """Issue 552 D1: the optional `bindings.vcs.merge.required_checks` member."""

    POINTER = "/bindings/vcs/merge/required_checks"
    ABSENT = object()
    MERGE = {"strategy": "merge", "delete_branch": True}

    def contract_with(self, checks):
        contract = source_contract()
        merge = contract["bindings"]["vcs"]["merge"]
        merge.pop("required_checks", None)
        if checks is not self.ABSENT:
            merge["required_checks"] = checks
        return contract

    def resolved_merge(self, checks):
        code, snap, err = self.resolve(self.make_root(self.contract_with(checks)))
        self.assertEqual(code, 0, err)
        return snap["bindings"]["vcs"]["merge"]

    def test_a_valid_list_round_trips_unchanged(self):
        for checks in (["memory foundation (unit + forced checks)"],
                       ["lint", "CI / build", "Nix Eval"], ["café ✓", "a\tb"]):
            with self.subTest(checks=checks):
                # Passed through as authored: neither sorted nor restricted (D1).
                self.assertEqual(self.resolved_merge(checks),
                                 {**self.MERGE, "required_checks": checks})

    def test_an_absent_member_stays_absent(self):
        self.assertEqual(self.resolved_merge(self.ABSENT), self.MERGE)

    def test_null_stays_null(self):
        self.assertEqual(self.resolved_merge(None), {**self.MERGE, "required_checks": None})

    REFUSALS = (
        # (member, pointer suffixes in order, the error's repair id); suffixes are
        # rooted at POINTER, and the error carries the first violation's repair id.
        ("CI", [""], "contract.vcs.not_list"),
        ({"CI": True}, [""], "contract.vcs.not_list"),
        ([], [""], "contract.vcs.empty_required_checks"),
        (["CI", ""], ["/1"], "contract.vcs.not_string"),
        (["CI", 7], ["/1"], "contract.vcs.not_string"),
        ([None], ["/0"], "contract.vcs.not_string"),
        (["CI", "lint", "CI"], ["/2"], "contract.vcs.duplicate_required_check"),
        (["CI", 7, 7, "CI"], ["/1", "/2", "/3"], "contract.vcs.not_string"),
    )

    def test_each_malformed_member_is_refused_with_its_pointer(self):
        for checks, suffixes, repair_id in self.REFUSALS:
            with self.subTest(checks=checks):
                code, payload, _ = self.resolve(self.make_root(self.contract_with(checks)))
                error = self.assert_refusal(code, payload, "invalid_contract")
                self.assertEqual(error["repair_id"], repair_id)
                self.assertEqual([v["pointer"] for v in error["violations"]],
                                 [self.POINTER + suffix for suffix in suffixes])
                self.assertTrue(all(v["message"] for v in error["violations"]))

    def test_any_other_merge_member_is_still_unexpected(self):
        contract = self.contract_with(self.ABSENT)
        contract["bindings"]["vcs"]["merge"]["required_check"] = ["CI"]
        code, payload, _ = self.resolve(self.make_root(contract))
        error = self.assert_refusal(code, payload, "invalid_contract")
        self.assertEqual(error["repair_id"], "contract.vcs.member_unexpected")
        self.assertEqual([v["pointer"] for v in error["violations"]],
                         ["/bindings/vcs/merge/required_check"])


class CommitEnvironmentTest(ResolverTestCase):
    """Issue 1249 (ADR-project-contract-008): the optional bindings.vcs.commit.environment member."""

    POINTER = "/bindings/vcs/commit/environment"

    def contract_with(self, **members):
        contract = source_contract()
        contract["bindings"]["vcs"]["commit"].update(members)
        return contract

    def test_a_commit_environment_naming_a_command_resolves_verbatim(self):
        root = self.make_root(self.contract_with(environment="nix-build"))
        code, snap, err = self.resolve(root)
        self.assertEqual(code, 0, err)
        self.assertEqual(snap["bindings"]["vcs"]["commit"],
                         {"co_authored_by": True, "signed": True,
                          "environment": "nix-build"})

    def test_a_contract_without_one_resolves_with_none_inserted(self):
        root = self.make_root(source_contract())
        code, snap, err = self.resolve(root)
        self.assertEqual(code, 0, err)
        self.assertEqual(snap["bindings"]["vcs"]["commit"],
                         {"co_authored_by": True, "signed": True})

    def test_a_commit_environment_naming_no_command_is_refused(self):
        root = self.make_root(self.contract_with(environment="dev-shell"))
        code, payload, _ = self.resolve(root)
        error = self.assert_refusal(code, payload, "invalid_contract")
        self.assertEqual([v["pointer"] for v in error["violations"]], [self.POINTER])
        self.assertEqual(error["repair_id"], "contract.vcs.unknown_command_id")

    def test_a_commit_environment_that_is_not_a_non_empty_string_is_refused(self):
        for value in (1, "", None, ["nix-build"]):
            with self.subTest(value=value):
                root = self.make_root(self.contract_with(environment=value))
                code, payload, _ = self.resolve(root)
                error = self.assert_refusal(code, payload, "invalid_contract")
                self.assertEqual([v["pointer"] for v in error["violations"]],
                                 [self.POINTER])
                self.assertEqual(error["repair_id"], "contract.vcs.not_string")

    def test_any_other_commit_member_is_still_unexpected(self):
        root = self.make_root(self.contract_with(hooks="nix-build"))
        code, payload, _ = self.resolve(root)
        error = self.assert_refusal(code, payload, "invalid_contract")
        self.assertEqual([v["pointer"] for v in error["violations"]],
                         ["/bindings/vcs/commit/hooks"])
        self.assertEqual(error["repair_id"], "contract.vcs.member_unexpected")


class ProductionRulesTest(ResolverTestCase):
    """#1148: the optional `production` member and the snapshot's derived one."""

    VALID = {
        "none": False,
        "changes": {"commands": ["nix-activate"],
                    "key_files": ["hosts/*", "flake.lock"],
                    "mcp_tools": ["mcp__deploy__promote"]},
        "read_only": {"commands": ["nix-build"],
                      "mcp_tools": ["mcp__deploy__status"]},
        "release_profile": "github-release",
    }

    def contract_with(self, production):
        contract = source_contract()
        contract["production"] = copy.deepcopy(production)
        return contract

    def test_an_absent_section_resolves_as_not_declared(self):
        code, snap, err = self.resolve(self.make_root(source_contract()))
        self.assertEqual(code, 0, err)
        self.assertEqual(snap["production"], {"status": "not_declared"})

    def test_a_no_production_declaration_resolves_as_none(self):
        code, snap, err = self.resolve(self.make_root(self.contract_with({"none": True})))
        self.assertEqual(code, 0, err)
        self.assertEqual(snap["production"], {"status": "none"})
        self.assertNotEqual(snap["production"], {"status": "not_declared"})

    def test_a_declared_section_resolves_and_the_snapshot_carries_it_verbatim(self):
        code, snap, err = self.resolve(self.make_root(self.contract_with(self.VALID)))
        self.assertEqual(code, 0, err)
        self.assertEqual(snap["production"], {
            "status": "declared",
            "changes": self.VALID["changes"],
            "read_only": self.VALID["read_only"],
            "release_profile": "github-release"})

    def test_console_activation_names_a_changing_command(self):
        production = {**self.VALID, "console_activation": "nix-activate"}
        code, snap, err = self.resolve(self.make_root(self.contract_with(production)))
        self.assertEqual(code, 0, err)
        self.assertEqual(snap["production"]["console_activation"], "nix-activate")

    def test_console_activation_outside_changes_is_refused(self):
        production = {**self.VALID, "console_activation": "nix-build"}
        code, payload, _ = self.resolve(self.make_root(self.contract_with(production)))
        error = self.assert_refusal(code, payload, "invalid_contract")
        self.assertEqual([v["pointer"] for v in error["violations"]],
                         ["/production/console_activation"])
        self.assertEqual(error["repair_id"], "contract.production.console_activation_not_a_change")

    def test_console_activation_beside_none_is_refused(self):
        production = {"none": True, "console_activation": "nix-activate"}
        code, payload, _ = self.resolve(self.make_root(self.contract_with(production)))
        error = self.assert_refusal(code, payload, "invalid_contract")
        self.assertEqual([v["pointer"] for v in error["violations"]],
                         ["/production/console_activation"])
        self.assertEqual(error["repair_id"], "contract.production.none_with_rules")

    def test_console_activation_must_be_a_string(self):
        production = {**self.VALID, "console_activation": 1}
        code, payload, _ = self.resolve(self.make_root(self.contract_with(production)))
        error = self.assert_refusal(code, payload, "invalid_contract")
        self.assertEqual([v["pointer"] for v in error["violations"]],
                         ["/production/console_activation"])
        self.assertEqual(error["repair_id"], "contract.production.not_string")

    def test_no_production_beside_rules_is_refused(self):
        production = {"none": True, "changes": self.VALID["changes"],
                      "release_profile": "github-release"}
        code, payload, _ = self.resolve(self.make_root(self.contract_with(production)))
        error = self.assert_refusal(code, payload, "invalid_contract")
        self.assertEqual([v["pointer"] for v in error["violations"]],
                         ["/production/changes", "/production/release_profile"])
        self.assertEqual(error["repair_id"], "contract.production.none_with_rules")

    def valid_with(self, mutate):
        production = copy.deepcopy(self.VALID)
        replaced = mutate(production)
        return production if replaced is None else replaced

    def refusals(self):
        def set_path(path, value):
            def mutate(production):
                target = production
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = value
            return mutate

        def delete(path):
            def mutate(production):
                target = production
                for key in path[:-1]:
                    target = target[key]
                del target[path[-1]]
            return mutate

        empty = {"commands": [], "key_files": [], "mcp_tools": []}
        return (
            (lambda p: [], "/production", "contract.production.not_object"),
            (delete(("none",)), "/production/none", "contract.production.member_missing"),
            (set_path(("none",), "no"), "/production/none",
             "contract.production.not_boolean"),
            (delete(("read_only",)), "/production/read_only",
             "contract.production.member_missing"),
            (set_path(("owner",), "x"), "/production/owner",
             "contract.production.member_unexpected"),
            (set_path(("changes", "commands"), ["nix-deploy"]),
             "/production/changes/commands/0", "contract.production.unknown_command_id"),
            (set_path(("changes",), empty), "/production/changes",
             "contract.production.no_change_route"),
            (set_path(("changes", "key_files"), "hosts/*"),
             "/production/changes/key_files", "contract.production.not_list"),
            (set_path(("changes", "key_files"), ["../etc/*"]),
             "/production/changes/key_files/0", "contract.production.unsafe_path"),
            (set_path(("changes", "key_files"), ["hosts//*"]),
             "/production/changes/key_files/0", "contract.production.noncanonical_path"),
            (set_path(("changes", "mcp_tools"), ["deploy.promote"]),
             "/production/changes/mcp_tools/0", "contract.production.not_mcp_tool"),
            (set_path(("changes", "mcp_tools"), ["mcp__claude_ai_Claude_Docs"]),
             "/production/changes/mcp_tools/0", "contract.production.not_mcp_tool"),
            (set_path(("changes", "mcp_tools"), ["mcp__deploy__promote\n"]),
             "/production/changes/mcp_tools/0", "contract.production.not_mcp_tool"),
            (set_path(("read_only", "mcp_tools"), ["mcp__deploy__promote\n"]),
             "/production/read_only/mcp_tools/0", "contract.production.not_mcp_tool"),
            (set_path(("read_only", "commands"), ["nix-activate"]),
             "/production/read_only/commands/0", "contract.production.route_both_ways"),
            (set_path(("read_only", "mcp_tools"), ["mcp__deploy__promote"]),
             "/production/read_only/mcp_tools/0", "contract.production.route_both_ways"),
            (set_path(("read_only", "commands"), ["status"]),
             "/production/read_only/commands/0", "contract.production.unknown_command_id"),
            (set_path(("release_profile",), "fly-deploy"), "/production/release_profile",
             "contract.production.unknown_release_profile"),
            (set_path(("release_profile",), ""), "/production/release_profile",
             "contract.production.not_string"),
        )

    def test_each_malformed_section_is_refused_with_its_named_violation(self):
        for mutate, pointer, repair_id in self.refusals():
            with self.subTest(pointer=pointer, repair_id=repair_id):
                contract = self.contract_with(self.valid_with(mutate))
                code, payload, _ = self.resolve(self.make_root(contract))
                error = self.assert_refusal(code, payload, "invalid_contract")
                self.assertIn(pointer, [v["pointer"] for v in error["violations"]])
                self.assertEqual(error["repair_id"], repair_id)
        with self.subTest(release="unsupported"):
            contract = self.contract_with(self.VALID)
            contract["release"] = "unsupported"
            code, payload, _ = self.resolve(self.make_root(contract))
            error = self.assert_refusal(code, payload, "invalid_contract")
            self.assertIn("/production/release_profile",
                          [v["pointer"] for v in error["violations"]])
            self.assertEqual(error["repair_id"],
                             "contract.production.unknown_release_profile")

    def test_a_malformed_release_adds_no_release_profile_violation(self):
        contract = self.contract_with(self.VALID)
        contract["release"] = {"profiles": []}
        code, payload, _ = self.resolve(self.make_root(contract))
        error = self.assert_refusal(code, payload, "invalid_contract")
        self.assertNotIn("/production/release_profile",
                         [v["pointer"] for v in error["violations"]])


class PublicResolveTest(InProcessTestCase):
    """#279 D1: `resolve()` is `command_resolve`'s composition, importable.

    `InProcessTestCase` patches `HOME` on this process, which the manifest gate
    inside `resolve()` reads; the subprocess run it is compared with gets the
    same `HOME` through `run(..., home=self.home)`.
    """

    def printed(self, root: Path, *extra: str) -> tuple[int, object]:
        code, out, _ = run("resolve", "--repo-root", str(root), *extra, home=self.home)
        return code, json.loads(out)

    def test_resolve_returns_the_snapshot_the_command_prints(self):
        root = make_project_root()
        code, printed = self.printed(root)
        self.assertEqual(code, 0)
        self.assertEqual(resolve_project.resolve(str(root)), printed)

    def raised_refusal(self, root: Path, *required: str) -> dict:
        with self.assertRaises(resolve_project.ContractError) as raised:
            resolve_project.resolve(str(root), list(required) or None)
        return {"code": raised.exception.code, "repair_id": raised.exception.repair_id,
                "violations": raised.exception.violations}

    def test_resolve_raises_the_refusal_the_command_prints(self):
        contract = source_contract()
        contract["bindings"]["workflow"]["light_lane"] = {"mode": "fast",
                                                          "budget_minutes": 1,
                                                          "risk_paths": []}
        root = make_project_root(contract)
        code, printed = self.printed(root)
        self.assertEqual(code, 2)
        self.assertEqual(self.raised_refusal(root), printed["error"])

    def test_resolve_applies_required_capabilities(self):
        root = make_project_root()
        code, printed = self.printed(root, "--require", "knowledge.hints")
        self.assertEqual(code, 2)
        self.assertEqual(printed["error"]["code"], "capability_unavailable")
        self.assertEqual(self.raised_refusal(root, "knowledge.hints"), printed["error"])

    def test_resolve_raises_the_failure_the_command_prints_for_an_oversized_integer(self):
        """COR-002: an integer past Python's digit limit is not a contract error.

        `load_contract` does not translate the `ValueError` the decoder raises
        for it, so the command prints the fixed `resolver_failure`; `resolve()`
        raises that same refusal, so no caller of the API evaluates a project
        the command refuses.
        """
        contract = source_contract()
        contract["project"]["extra"] = {"threshold": 271828}
        root = make_project_root(contract)
        path = root / ".agents" / "project.json"
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count("271828"), 1)
        path.write_text(text.replace("271828", "9" * 5000), encoding="utf-8")
        code, out, _ = run("resolve", "--repo-root", str(root), home=self.home)
        self.assertEqual(code, 2)
        self.assertEqual(out, '{"error":{"code":"resolver_failure","repair_id":'
                              '"resolver.internal","violations":[{"message":'
                              '"the resolver failed unexpectedly","pointer":""}]}}\n')
        self.assertEqual(self.raised_refusal(root), json.loads(out)["error"])


class PlatformCommandsInProcessTest(InProcessTestCase):
    """#1450 I5, I6: the platform definition is data the resolver never changes."""

    def test_resolving_leaves_the_platform_definition_unchanged(self):
        before = copy.deepcopy(agent_platform.PLATFORM_COMMANDS)
        root = make_project_root(without_review_commands(source_contract()))
        resolve_project.resolve(str(root))
        resolve_project.resolve(str(root))
        self.assertEqual(agent_platform.PLATFORM_COMMANDS, before)
        for entry in agent_platform.PLATFORM_COMMANDS.values():
            self.assertEqual(entry["cwd"], ".")

    def test_the_platform_entries_have_the_authored_command_shape(self):
        violations: list[dict] = []
        resolve_project.validate_commands(
            copy.deepcopy(agent_platform.PLATFORM_COMMANDS), violations)
        self.assertEqual(violations, [])
        self.assertEqual(sorted(agent_platform.PLATFORM_COMMANDS),
                         ["codex-diff-review", "codex-plan-review"])


if __name__ == "__main__":
    unittest.main()
