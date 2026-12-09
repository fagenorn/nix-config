"""Every justfile recipe that runs a build or a test runs it in a build slot (#2511, ADR-delivery-042).

The check reads `just --dump`, the text form: the JSON form keeps only the current OS's recipes, so the `[macos]` or the
`[linux]` `build` would drop out. A recipe whose body holds a build or test marker either runs every line that holds one
under `{{ build_slot }}` (a wrapped line does not cover another line of the recipe; for a private `_` recipe, every
recipe that calls it does so on such a line instead) or is named, with its
reason, in the closed exemption table: the recipes no agent step starts. The table cannot go stale (an entry with no
marker is refused) or swallow an agent command (an entry that is a contract command recipe is refused).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.project_contract import resolve_project

TIER = "integration"  # it needs the `just` binary to parse the justfile: continuation lines, shebang bodies, per-OS recipes

REPO_ROOT = Path(__file__).resolve().parents[1]
JUST = shutil.which("just")

WRAP = "{{ build_slot }}"
# Words, in the text form, that make a recipe line a build or a test: Nix builds and the build of this repository's flake
# (`nix shell .#...` or `nix shell <justfile directory>#...`, not `nixpkgs#...`), the .NET build and tests, and the suite.
NIX_OPTION = r"(?:\s+--[\w-]+(?:\s+(?:'[^']*'|\"[^\"]*\"))?)*"
NIX = r"(?<![\w./-])nix(?![\w-])" + NIX_OPTION
MARKERS = (
    re.compile(NIX + r"\s+build\b"),
    re.compile(r"(?<![\w-])nixos-rebuild\s+build\b"),
    re.compile(NIX + r"\s+shell\b[^\n]*?(?:\.#|justfile_directory\(\)[^\n]*?#)"),
    re.compile(r"\bdotnet\s+(?:build|test)\b"),
    re.compile(r"\bsuite_runner\b"),
    re.compile(r"\btouched_tests\b"),
    re.compile(r"\bverification_command\s+test\b"),
    re.compile(r"-m\s+unittest\b"),
)
EXEMPT = {
    "agent-workflow-tests-on-dotnet": "CI's .NET shard only, on GitHub-hosted runners that declare no build slots",
    "engine-cut-sweep": "nightly tier (docs/standards/testing.md): run by hand or on a schedule, never on the merge path",
    "console-screenshots": "nightly tier (docs/standards/testing.md): run by hand, never on the merge path",
    "dotnet-analyzer-probe": "nightly tier (docs/standards/testing.md): run by hand or on a schedule, never on the merge path",
    "agent-installed-skill-tests": "nightly tier (docs/standards/testing.md): run by hand after a host build",
    "agent-activated-skill-tests": "nightly tier (docs/standards/testing.md): run by hand on an activated host",
    "engine-cut-reference": "a hand-run rewrite of a committed record",
}
WRAPPED = ["agent-tools-dotnet-build", "agent-workflow-tests", "build", "build", "conformance", "test", "test-files",
           "test-proof", "test-touched"]
HEADER = re.compile(r"^(@?[A-Za-z_][\w-]*)((?:\s[^:]*)?):(?!=)(.*)$")


def dump_text(justfile: Path) -> str:
    done = subprocess.run([JUST, "--justfile", str(justfile), "--dump"], capture_output=True, text=True, timeout=60,
                          check=False)
    if done.returncode:
        raise AssertionError(done.stderr)
    return done.stdout


def recipes(dump: str) -> list[tuple[str, str, str]]:
    """Each recipe of the text dump, both OS variants of one name included, as (name, header tail, body with its
    `\\` continuations joined)."""
    found: list[tuple[str, str, str]] = []
    lines = dump.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        match = HEADER.match(line)
        if match is None or " := " in line or line.startswith("set "):
            continue
        body: list[str] = []
        while index < len(lines) and (not lines[index] or lines[index][0].isspace()):
            body.append(lines[index].strip())
            index += 1
        found.append((match.group(1).removeprefix("@"), match.group(3), re.sub(r"\\\n\s*", "", "\n".join(body))))
    return found


def marked(body: str) -> bool:
    return any(marker.search(body) for marker in MARKERS)


def check(dump: str, exempt: dict[str, str], contract: set[str]) -> tuple[list[str], list[str]]:
    """(the marked recipes found wrapped, sorted, a private `_name` as `name`; the problems found)."""
    parts = recipes(dump)
    problems: list[str] = []
    wrapped: list[str] = []
    for name, tail, body in parts:
        if not marked(body):
            continue
        if name in exempt:
            continue
        bare = [line for line in body.splitlines() if marked(line) and WRAP not in line]
        if not bare:
            wrapped.append(name)
        elif name.startswith("_"):
            callers = [(who, where) for who, head, text in parts if who != name
                       for where in (head, *text.splitlines()) if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", where)]
            if callers and all(WRAP in where for _, where in callers):
                wrapped.append(name.removeprefix("_"))
            else:
                problems.append(f"{name}: runs a build or test and a caller runs it outside {WRAP}")
        else:
            problems.append(f"{name}: runs a build or test outside {WRAP} and is not exempt: {bare[0]}")
    marked_names = {name for name, _, body in parts if marked(body)}
    for name, reason in exempt.items():
        if name not in marked_names:
            problems.append(f"{name}: exempt ({reason}) but runs no build or test")
        if name in contract:
            problems.append(f"{name}: exempt ({reason}) but is a contract command recipe")
    return sorted(wrapped), problems


def contract_recipes() -> set[str]:
    with mock.patch.dict(os.environ, {"AGENT_PLATFORM_ROOT": str(REPO_ROOT / "home/common/agent-skills")}):
        commands = resolve_project.resolve(str(REPO_ROOT))["bindings"]["commands"]
    return {entry["argv"][1] for entry in commands.values() if entry["argv"][0] == "just" and len(entry["argv"]) > 1}


class JustfileBuildSlotTest(unittest.TestCase):
    def setUp(self) -> None:
        self.assertIsNotNone(JUST, "just is not on PATH")
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)

    def planted(self, text: str) -> str:
        path = self.tmp / "justfile"
        path.write_text("build_slot := 'wrap'\n\n" + text, encoding="utf-8")
        return dump_text(path)

    def test_every_recipe_that_runs_a_build_or_test_runs_under_the_build_slot(self) -> None:
        contract = contract_recipes()
        with self.subTest(case="the repository's justfile"):
            wrapped, problems = check(dump_text(REPO_ROOT / "justfile"), EXEMPT, contract)
            self.assertEqual(problems, [])
            self.assertEqual(wrapped, WRAPPED)
        with self.subTest(case="a planted unwrapped nix build recipe"):
            dump = self.planted("[macos]\nbuild:\n  nix --extra-experimental-features 'nix-command flakes' build .#x\n\n"
                                "[linux]\nbuild:\n  nixos-rebuild build --flake .#x\n\nplain:\n  nix build .#y\n")
            self.assertEqual(check(dump, {}, set()), ([], [
                f"build: runs a build or test outside {WRAP} and is not exempt: "
                "nix --extra-experimental-features 'nix-command flakes' build .#x",
                f"build: runs a build or test outside {WRAP} and is not exempt: nixos-rebuild build --flake .#x",
                f"plain: runs a build or test outside {WRAP} and is not exempt: nix build .#y"]))
        with self.subTest(case="a recipe with one wrapped line and one bare build line"):
            dump = self.planted("mixed:\n  {{build_slot}} nix shell .#agent-platform --command true\n  nix build .#heavy\n")
            self.assertEqual(check(dump, {}, set()),
                             ([], [f"mixed: runs a build or test outside {WRAP} and is not exempt: nix build .#heavy"]))
        with self.subTest(case="a private body recipe wrapped on one line only, called wrapped"):
            dump = self.planted("_body:\n  {{build_slot}} nix build .#x\n  nix build .#y\n\n"
                                "caller:\n  {{build_slot}} just _body\n")
            self.assertEqual(check(dump, {}, set()), (["body"], []))
        with self.subTest(case="a private body recipe with one unwrapped caller"):
            dump = self.planted("_body:\n  nix build .#x\n\nwrapped:\n  {{build_slot}} just _body\n\nbare:\n  just _body\n")
            self.assertEqual(check(dump, {}, set())[1],
                             [f"_body: runs a build or test and a caller runs it outside {WRAP}"])
        with self.subTest(case="a planted exemption of test-touched"):
            _, problems = check(dump_text(REPO_ROOT / "justfile"), {**EXEMPT, "test-touched": "tried"}, contract)
            self.assertEqual(problems, ["test-touched: exempt (tried) but is a contract command recipe"])
        with self.subTest(case="an exemption of a recipe that runs no build or test"):
            _, problems = check(dump_text(REPO_ROOT / "justfile"), {**EXEMPT, "lint": "stale"}, contract)
            self.assertIn("lint: exempt (stale) but runs no build or test", problems)


if __name__ == "__main__":
    unittest.main()
