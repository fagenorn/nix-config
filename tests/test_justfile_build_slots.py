"""Every justfile recipe that runs a build or a test runs it in a build slot (#2511, ADR-delivery-042).

The check reads `just --dump`, the text form: the JSON form keeps only the current OS's recipes, so the `[macos]` or the
`[linux]` `build` would drop out. A recipe whose body holds a build or test marker either runs every line that holds one
under `{{ build_slot }}` (a wrapped line does not cover another line of the recipe; for a private `_` recipe, every
recipe that calls it does so on such a line instead) or is named, with its
reason, in the closed exemption table: the recipes no agent step starts. The table cannot go stale (an entry with no
marker is refused) or swallow an agent command (an entry that is a contract command recipe is refused).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import bound_doing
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
    re.compile(NIX + r"\s+(?:shell|run|develop)\b[^\n]*?(?:\.#|justfile_directory\(\)[^\n]*?#)"),
    re.compile(NIX + r"\s+flake\s+check\b"),
    re.compile(r"(?<![\w-])nix-build\b"),
    re.compile(r"(?<![\w-])darwin-rebuild\s+build\b"),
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
    "legacy-daemon-tests": "nightly tier (docs/standards/testing.md): quarantined disabled legacy daemon tests, run by hand only",
    "retired-console-browser-tests": "nightly tier (docs/standards/testing.md): quarantined retired console browser tests, run by hand only",
    "swarm-test": "fast standalone Swarm E2E test suite (<10s, no Nix or heavy builds; run directly or via test-touched)",
}
# A contract command the host declares short (ADR-delivery-024) takes no build slot: its bound of seconds would end it while it
# waited for one (`just conformance` ran past its 90 s bound waiting on 9 Dec). The host declaration is the source of the list.
SHORT = {"conformance": "the host declares it short (verify_short_lane of eleven-m5): a short command takes no build slot"}
HOST_DECLARATION = REPO_ROOT / "home/common/agent-skills/host-declarations/eleven-m5.json"
WRAPPED = ["agent-tools-dotnet-build", "agent-workflow-tests", "build", "build", "conformance-tools", "console-browser-tests",
           "look-screenshots", "test", "test-files", "test-proof", "test-touched"]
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


def bare_line(line: str) -> bool:
    """True when `line` runs a build or test that does not run under the wrap: it has none, or the wrap comes after the
    first build or test marker (`nix build .#x && {{ build_slot }} true` builds with no slot)."""
    starts = [match.start() for marker in MARKERS for match in [marker.search(line)] if match]
    return bool(starts) and (WRAP not in line or line.index(WRAP) > min(starts))


def check(dump: str, exempt: dict[str, str], contract: set[str],
          short: frozenset[str] = frozenset()) -> tuple[list[str], list[str]]:
    """(the marked recipes found wrapped, sorted, a private `_name` as `name`; the problems found)."""
    parts = recipes(dump)
    problems: list[str] = []
    wrapped: list[str] = []
    for name, tail, body in parts:
        if not marked(body):
            continue
        if name in short:
            if WRAP in body:
                problems.append(f"{name}: declared short (no build slot) but runs under {WRAP}")
            continue
        if name in exempt:
            continue
        bare = [line for line in body.splitlines() if bare_line(line)]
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
        if name in contract and name not in short:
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
            wrapped, problems = check(dump_text(REPO_ROOT / "justfile"), EXEMPT, contract, frozenset(SHORT))
            self.assertEqual(problems, [])
            self.assertEqual(wrapped, WRAPPED)
        with self.subTest(case="the short list is the host's declared short commands that run a build or test"):
            lane = json.loads(HOST_DECLARATION.read_text(encoding="utf-8"))["verify_short_lane"]["commands"]
            declared = {(entry if isinstance(entry, list) else entry["argv"])[1]
                        for entry in lane["fagenorn/nix-config"]}
            marked_recipes = {name for name, _, body in recipes(dump_text(REPO_ROOT / "justfile")) if marked(body)}
            self.assertEqual(set(SHORT), declared & marked_recipes)
        with self.subTest(case="a planted unwrapped nix build recipe"):
            dump = self.planted("[macos]\nbuild:\n  nix --extra-experimental-features 'nix-command flakes' build .#x\n\n"
                                "[linux]\nbuild:\n  nixos-rebuild build --flake .#x\n\nplain:\n  nix build .#y\n")
            self.assertEqual(check(dump, {}, set()), ([], [
                f"build: runs a build or test outside {WRAP} and is not exempt: "
                "nix --extra-experimental-features 'nix-command flakes' build .#x",
                f"build: runs a build or test outside {WRAP} and is not exempt: nixos-rebuild build --flake .#x",
                f"plain: runs a build or test outside {WRAP} and is not exempt: nix build .#y"]))
        with self.subTest(case="a planted unwrapped recipe of each other build form"):
            forms = {"run": "nix run .#tool", "check": "nix flake check", "legacy": "nix-build release.nix",
                     "develop": "nix develop .#shell --command true", "darwin": "darwin-rebuild build --flake .#x"}
            dump = self.planted("".join(f"{name}:\n  {line}\n\n" for name, line in forms.items()))
            self.assertEqual(check(dump, {}, set())[1],
                             [f"{name}: runs a build or test outside {WRAP} and is not exempt: {line}"
                              for name, line in forms.items()])
        with self.subTest(case="a recipe with one wrapped line and one bare build line"):
            dump = self.planted("mixed:\n  {{build_slot}} nix shell .#agent-platform --command true\n  nix build .#heavy\n")
            self.assertEqual(check(dump, {}, set()),
                             ([], [f"mixed: runs a build or test outside {WRAP} and is not exempt: nix build .#heavy"]))
        with self.subTest(case="a build that runs before the wrap on the same line"):
            dump = self.planted("late:\n  nix build .#heavy && {{build_slot}} true\n")
            self.assertEqual(check(dump, {}, set()),
                             ([], [f"late: runs a build or test outside {WRAP} and is not exempt: "
                                   f"nix build .#heavy && {WRAP} true"]))
        with self.subTest(case="a private body recipe wrapped on one line only, called wrapped"):
            dump = self.planted("_body:\n  {{build_slot}} nix build .#x\n  nix build .#y\n\n"
                                "caller:\n  {{build_slot}} just _body\n")
            self.assertEqual(check(dump, {}, set()), (["body"], []))
        with self.subTest(case="a private body recipe with one unwrapped caller"):
            dump = self.planted("_body:\n  nix build .#x\n\nwrapped:\n  {{build_slot}} just _body\n\nbare:\n  just _body\n")
            self.assertEqual(check(dump, {}, set())[1],
                             [f"_body: runs a build or test and a caller runs it outside {WRAP}"])
        with self.subTest(case="a planted exemption of test-touched"):
            _, problems = check(dump_text(REPO_ROOT / "justfile"), {**EXEMPT, "test-touched": "tried"}, contract, frozenset(SHORT))
            self.assertEqual(problems, ["test-touched: exempt (tried) but is a contract command recipe"])
        with self.subTest(case="an exemption of a recipe that runs no build or test"):
            _, problems = check(dump_text(REPO_ROOT / "justfile"), {**EXEMPT, "lint": "stale"}, contract, frozenset(SHORT))
            self.assertIn("lint: exempt (stale) but runs no build or test", problems)


class BuildSlotCommandTest(unittest.TestCase):
    """The justfile's `build_slot` word runs what follows it through `build-slot run`, or bare on a host with no `python3`."""

    def setUp(self) -> None:
        self.assertIsNotNone(JUST, "just is not on PATH")
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        (self.bin / "sh").symlink_to(shutil.which("sh"))
        self.record = self.tmp / "record"
        self.install("probe", 'echo "probe $*" >> "$RECORD"; exit 7')

    def install(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)

    def word(self) -> str:
        done = subprocess.run([JUST, "--justfile", str(REPO_ROOT / "justfile"), "--evaluate", "build_slot"],
                              capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def run_word(self) -> int:
        return subprocess.run(f"{self.word()} probe a 'b c'", shell=True, timeout=60, check=False,
                              env={"PATH": str(self.bin), "RECORD": str(self.record)}).returncode

    def test_a_host_with_no_python3_runs_the_command_bare_and_one_with_it_runs_it_through_build_slot_run(self) -> None:
        with self.subTest(host="no python3"):
            self.assertEqual(self.run_word(), 7)  # the command's own exit code
            self.assertEqual(self.record.read_text(encoding="utf-8"), "probe a b c\n")
        self.record.unlink()
        self.install("python3", 'echo "python3 PYTHONPATH=$PYTHONPATH $*" >> "$RECORD"; exit 9')
        with self.subTest(host="python3 on PATH"):
            self.assertEqual(self.run_word(), 9)
            self.assertEqual(self.record.read_text(encoding="utf-8"),
                             f"python3 PYTHONPATH={REPO_ROOT / 'python'} -m agent_tools.hosts.build_slot_run run "
                             "--wait-limit 600 -- probe a b c\n")


class ToolsRecipeTest(unittest.TestCase):
    """The committed `conformance-tools` recipe, run through `just` and the real build-slot runner against a stub `nix`."""

    STUB = (
        '#!/bin/sh\n'
        'case "$1" in\n'
        '  eval) echo "$STUB_OUT";;\n'
        '  build) echo "$*|$AGENT_BUILD_SLOT" >> "$STUB_LOG"; echo "stub nix: build said so" >&2; exit "${STUB_BUILD_CODE:-0}";;\n'
        '  *) exit 2;;\n'
        'esac\n')

    def setUp(self) -> None:
        self.assertIsNotNone(JUST, "just is not on PATH")
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name).resolve()
        (self.tmp / "fakebin").mkdir()
        nix = self.tmp / "fakebin" / "nix"
        nix.write_text(self.STUB, encoding="utf-8")
        nix.chmod(0o755)
        declaration = json.loads(HOST_DECLARATION.read_text(encoding="utf-8"))
        target = self.tmp / ".agents/share/host-declaration.json"
        target.parent.mkdir(parents=True)
        target.write_text(json.dumps({**declaration, "build_slots": 1}), encoding="utf-8")
        self.log = self.tmp / "builds.log"
        self.slots = self.tmp / "build-slots"

    def run_recipe(self, out: Path, build_code: int = 0) -> subprocess.CompletedProcess:
        path = ":".join([str(self.tmp / "fakebin"), str(Path(shutil.which("python3")).parent),
                         str(Path(JUST).parent), "/usr/bin", "/bin"])
        env = {"PATH": path, "HOME": str(self.tmp), "BUILD_SLOT_DIR": str(self.slots), "STUB_OUT": str(out),
               "STUB_LOG": str(self.log), "STUB_BUILD_CODE": str(build_code)}
        return subprocess.run([JUST, "--justfile", str(REPO_ROOT / "justfile"), "--working-directory", str(self.tmp),
                               "conformance-tools"], cwd=self.tmp, env=env, capture_output=True, text=True, timeout=120,
                              check=False)

    def builds(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    def test_conformance_tools_builds_the_platform_in_a_build_slot_only_when_its_out_path_is_missing(self) -> None:
        with self.subTest(case="out path missing"):
            done = self.run_recipe(self.tmp / "store" / "agent-platform")
            self.assertEqual(done.returncode, 0, done.stderr)
            (line,) = self.builds()
            argv, slot = line.split("|")
            self.assertEqual(argv, f"build --no-link {REPO_ROOT}#agent-platform")
            self.assertTrue(slot.startswith(f"{self.slots}/"), slot)
        self.log.unlink()
        with self.subTest(case="out path present"):
            present = self.tmp / "store" / "present"
            present.mkdir(parents=True)
            done = self.run_recipe(present)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(self.builds(), [])
        with self.subTest(case="out path missing and the build fails"):
            done = self.run_recipe(self.tmp / "store" / "agent-platform", build_code=7)
            self.assertEqual(done.returncode, 7, done.stderr)
            self.assertEqual(len(self.builds()), 1)
            self.assertIn("stub nix: build said so", done.stderr)


class ConformanceRecipeTest(unittest.TestCase):
    """The committed `conformance` recipe, run through `just` against a stub `nix` whose build blocks until released."""

    NIX = (
        '#!/bin/sh\n'
        'test "$1" = build || exit 2\n'
        'echo "$*" > "$STUB_BUILD_ARGS"; : > "$STUB_STARTED"\n'
        'while [ ! -e "$STUB_RELEASE" ]; do sleep 0.05; done\n'
        'test "${STUB_BUILD_CODE:-0}" = 0 || exit "$STUB_BUILD_CODE"\n'
        'echo "$STUB_OUT"\n')
    CONFORMANCE = '#!/bin/sh\necho "$*" > "$STUB_CONFORMANCE_ARGV"\nexit 5\n'

    def setUp(self) -> None:
        self.assertIsNotNone(JUST, "just is not on PATH")
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name).resolve()
        (self.tmp / "fakebin").mkdir()
        nix = self.tmp / "fakebin" / "nix"
        nix.write_text(self.NIX, encoding="utf-8")
        nix.chmod(0o755)
        self.out = self.tmp / "store" / "agent-platform"
        (self.out / "bin").mkdir(parents=True)
        conformance = self.out / "bin" / "conformance"
        conformance.write_text(self.CONFORMANCE, encoding="utf-8")
        conformance.chmod(0o755)
        self.doing = self.tmp / "doing.jsonl"
        self.doing.touch()
        self.env = {
            "PATH": ":".join([str(self.tmp / "fakebin"), str(Path(shutil.which("python3")).parent),
                              str(Path(JUST).parent), "/usr/bin", "/bin"]),
            "HOME": str(self.tmp), "VERIFY_SLOT_DOING": str(self.doing), "STUB_OUT": str(self.out),
            "STUB_BUILD_ARGS": str(self.tmp / "build.args"), "STUB_STARTED": str(self.tmp / "started"),
            "STUB_RELEASE": str(self.tmp / "release"), "STUB_CONFORMANCE_ARGV": str(self.tmp / "conformance.argv")}

    def start(self, **env: str) -> subprocess.Popen:
        process = subprocess.Popen(
            [JUST, "--justfile", str(REPO_ROOT / "justfile"), "--working-directory", str(self.tmp), "conformance"],
            cwd=self.tmp, env={**self.env, **env}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stderr.close)
        return process

    def await_started(self) -> None:
        for _ in range(400):
            if (self.tmp / "started").exists():
                return
            time.sleep(0.05)
        self.fail("the stub nix never started its build")

    def test_conformance_notes_the_platform_build_while_it_runs_and_then_runs_the_built_conformance(self) -> None:
        label = f"{REPO_ROOT}#agent-platform"
        process = self.start()
        self.await_started()
        self.assertEqual(bound_doing.doing(self.doing)["build"], label)
        (self.tmp / "release").touch()
        process.communicate(timeout=60)
        self.assertEqual(process.returncode, 5)
        self.assertIsNone(bound_doing.doing(self.doing)["build"])
        self.assertEqual((self.tmp / "build.args").read_text().strip(), f"build --no-link --print-out-paths {label}")
        self.assertEqual((self.tmp / "conformance.argv").read_text().strip(), "run --purpose ci --lint-times")
        (self.tmp / "started").unlink()
        (self.tmp / "release").unlink()
        (self.tmp / "conformance.argv").unlink()
        self.doing.write_text("")
        failing = self.start(STUB_BUILD_CODE="7")
        self.await_started()
        self.assertEqual(bound_doing.doing(self.doing)["build"], label)
        (self.tmp / "release").touch()
        failing.communicate(timeout=60)
        self.assertEqual(failing.returncode, 7)
        self.assertFalse((self.tmp / "conformance.argv").exists())
        self.assertIsNone(bound_doing.doing(self.doing)["build"])
        self.assertIn('"state":"ended"', self.doing.read_text())

    def test_a_build_that_prints_no_out_path_stops_conformance_without_running_one_from_path(self) -> None:
        process = self.start(STUB_OUT="")
        self.await_started()
        (self.tmp / "release").touch()
        _, err = process.communicate(timeout=60)
        self.assertNotEqual(process.returncode, 0)
        self.assertNotEqual(process.returncode, 5)
        self.assertFalse((self.tmp / "conformance.argv").exists())
        self.assertIn("no out path", err)


if __name__ == "__main__":
    unittest.main()
