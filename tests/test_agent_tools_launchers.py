"""Installed-layout seam for the agent_tools launchers (#175 D8, D11; #179 D8; #177 D9; parent D9).

Run: just agent-installed-skill-tests. The installed and retained recipes build
first and pass AGENT_SKILLS_INSTALLED_HOME and AGENT_TOOLS_SYSTEM_RESULT. The
system closure must hold one package build, with every agent-tools launcher
execing one environment that imports that build. Every installed `.agents/bin`
entry that names the package must be a generated launcher. Each launcher must run its store module even with a fake `agent_tools`
and a fake top-level `agent_platform` on the `PYTHONPATH`, `NIX_PYTHONPATH` (with
a `.pth` file) and working-directory channels.
"""

import json
import os
import re
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

INSTALLED_HOME_ENV = "AGENT_SKILLS_INSTALLED_HOME"
SYSTEM_RESULT_ENV = "AGENT_TOOLS_SYSTEM_RESULT"
INSTALLED_RECIPE = "just agent-installed-skill-tests"
PACKAGE_BYTES = b"agent_tools"
# The platform package (lib/agent-tools.nix) writes each launcher as a `-p` shebang line, the
# `unset`, the root and tools exports and the `exec`, then a newline.
LAUNCHER = re.compile(
    rb"#![^\n]+\n"
    rb"unset NIX_PYTHONPATH NIX_PYTHONPREFIX NIX_PYTHONEXECUTABLE\n"
    rb"export AGENT_PLATFORM_ROOT=(?P<root>/nix/store/[0-9a-z]{32}-agent-platform/share/agent-platform)\n"
    rb"export AGENT_PLATFORM_TOOLS=/nix/store/[0-9a-z]{32}-agent-platform-tools/bin\n"
    rb"exec (?P<python>/nix/store/[^/\s]+/bin/python3)"
    rb' -I -m agent_tools\.(?P<module>[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)?) "\$@"\n*'
)
# A "dotnet" row's launcher (lib/agent-tools.nix writeDotnetLauncher) clears the runtime's
# code-loading variables, then execs the platform's linked .NET executable with the row's name.
# The executable is a makeWrapper bash script, so the launcher runs it as `bash -p -e <script>` under its own
# shell: that second shell reads no BASH_ENV and imports no exported function.
DOTNET_LAUNCHER = re.compile(
    rb"#!(?P<shell>/nix/store/[0-9a-z]{32}-[^/\s]+/bin/bash) -p\n"
    rb"unset \$\{!DOTNET_@\} \$\{!COMPlus_@\} \$\{!CORECLR_@\}\n"
    rb"export DOTNET_EnableDiagnostics=0\n"
    rb"export AGENT_PLATFORM_ROOT=(?P<root>/nix/store/[0-9a-z]{32}-agent-platform/share/agent-platform)\n"
    rb"exec (?P=shell) -p -e (?P<exe>/nix/store/[0-9a-z]{32}-agent-platform/libexec/agent-platform/agent-tools)"
    rb' (?P<command>[a-z][a-z0-9-]*) "\$@"\n*')
MARKER = "HOSTILE agent_tools IMPORTED"
HOSTILE_EXIT = 97
TIMEOUT_SECONDS = 60
# The commands #175, #179, #177, #249, #264, #279, #353, #403, #424, #623, #624, #697 and #1440 accepted as launchers: a floor, not the
# full set, which the command table in lib/agent-tools.nix owns (#175 D8).
LAUNCHER_FLOOR = ("adopt-project", "adr-number", "agent-model-matrix", "artifact-budget", "conformance",
                  "context-map-lint", "diff-scope",
                  "resolve-project")
# The rows of that table whose value is "dotnet": a launcher of the platform's .NET executable.
DOTNET_LAUNCHER_FLOOR = ("forge-claim", "forge-issue", "owner-actions")
# Legacy commands may treat --help as misuse, including parser-backed commands
# with help disabled; pin each existing exit/stdout/stderr contract.
MISUSE_USAGE = {"context-map-lint": "Usage: context-map-lint --repo-root "}


def command_for(module: str) -> str:
    """The command a module is named for: its basename, with each "_" a "-"."""
    return module.rsplit(".", 1)[-1].replace("_", "-")


def launcher_bytes(module: bytes) -> bytes:
    return (
        b"#!/nix/store/" + b"a" * 32 + b"-bash/bin/bash -p\n"
        b"unset NIX_PYTHONPATH NIX_PYTHONPREFIX NIX_PYTHONEXECUTABLE\n"
        b"export AGENT_PLATFORM_ROOT=/nix/store/" + b"c" * 32 + b"-agent-platform/share/agent-platform\n"
        b"export AGENT_PLATFORM_TOOLS=/nix/store/" + b"d" * 32 + b"-agent-platform-tools/bin\n"
        b"exec /nix/store/" + b"b" * 32 + b"-python3-env/bin/python3 -I -m agent_tools."
        + module + b' "$@"\n'
    )


# Every variable the runtime reads with a prefix of its own can name native code to load (DOTNET_GCPath,
# DOTNET_GCName, DOTNET_JitName, DOTNET_AltJitName, CORECLR_PROFILER_PATH, a startup hook), so the launcher
# clears the whole prefixes, not a list of names.
DOTNET_CLEAR_LINE = b'unset ${!DOTNET_@} ${!COMPlus_@} ${!CORECLR_@}\n'


def dotnet_launcher_bytes(command: bytes) -> bytes:
    return (
        b"#!/nix/store/" + b"a" * 32 + b"-bash/bin/bash -p\n"
        + DOTNET_CLEAR_LINE +
        b"export DOTNET_EnableDiagnostics=0\n"
        b"export AGENT_PLATFORM_ROOT=/nix/store/" + b"c" * 32 + b"-agent-platform/share/agent-platform\n"
        b"exec /nix/store/" + b"a" * 32 + b"-bash/bin/bash -p -e /nix/store/" + b"c" * 32
        + b"-agent-platform/libexec/agent-platform/agent-tools "
        + command + b' "$@"\n'
    )


class LauncherPatternTest(unittest.TestCase):
    def test_a_dotnet_launcher_running_the_script_without_privileged_mode_does_not_match(self):
        data = dotnet_launcher_bytes(b"forge-issue")
        shell = b"/nix/store/" + b"a" * 32 + b"-bash/bin/bash"
        plain = b"exec /nix/store/" + b"c" * 32 + b"-agent-platform/libexec/agent-platform/agent-tools "
        for name, line in (("no shell", plain), ("no -p", b"exec " + shell + b" -e /nix/store/" + b"c" * 32
                                                  + b"-agent-platform/libexec/agent-platform/agent-tools "),
                           ("another shell", b"exec /nix/store/" + b"b" * 32 + b"-bash/bin/bash -p -e /nix/store/"
                            + b"c" * 32 + b"-agent-platform/libexec/agent-platform/agent-tools ")):
            with self.subTest(name):
                start = data.index(b"exec ")
                end = data.index(b"forge-issue", start)
                self.assertIsNone(DOTNET_LAUNCHER.fullmatch(data[:start] + line + data[end:]))

    def test_a_dotnet_launcher_matches(self):
        match = DOTNET_LAUNCHER.fullmatch(dotnet_launcher_bytes(b"forge-issue"))

        self.assertIsNotNone(match)
        self.assertEqual(match["command"], b"forge-issue")

    def test_a_dotnet_launcher_is_not_a_python_launcher(self):
        self.assertIsNone(LAUNCHER.fullmatch(dotnet_launcher_bytes(b"forge-issue")))
        self.assertIsNone(DOTNET_LAUNCHER.fullmatch(launcher_bytes(b"delivery.diff_scope")))

    def test_a_dotnet_launcher_without_the_unset_line_does_not_match(self):
        data = dotnet_launcher_bytes(b"forge-issue")
        diagnostics = b"export DOTNET_EnableDiagnostics=0\n"

        self.assertIsNone(DOTNET_LAUNCHER.fullmatch(data.replace(DOTNET_CLEAR_LINE, b"")))
        self.assertIsNone(DOTNET_LAUNCHER.fullmatch(data.replace(diagnostics, b"")))

    def test_a_dotnet_launcher_clearing_a_list_of_names_does_not_match(self):
        data = dotnet_launcher_bytes(b"forge-issue")
        listed = b"unset DOTNET_STARTUP_HOOKS DOTNET_ADDITIONAL_DEPS DOTNET_SHARED_STORE CORECLR_ENABLE_PROFILING\n"

        self.assertIsNone(DOTNET_LAUNCHER.fullmatch(data.replace(DOTNET_CLEAR_LINE, listed)))

    def test_a_dotnet_launcher_clearing_one_prefix_less_does_not_match(self):
        data = dotnet_launcher_bytes(b"forge-issue")
        for prefix in (b"${!DOTNET_@} ", b"${!COMPlus_@} ", b" ${!CORECLR_@}"):
            with self.subTest(prefix=prefix):
                narrowed = DOTNET_CLEAR_LINE.replace(prefix, b"")
                self.assertNotEqual(narrowed, DOTNET_CLEAR_LINE)
                self.assertIsNone(DOTNET_LAUNCHER.fullmatch(data.replace(DOTNET_CLEAR_LINE, narrowed)))

    def test_a_launcher_naming_an_area_module_matches(self):
        data = launcher_bytes(b"delivery.diff_scope")

        match = LAUNCHER.fullmatch(data)

        self.assertIsNotNone(match)
        self.assertEqual(match["module"], b"delivery.diff_scope")

    def test_a_launcher_without_the_root_line_does_not_match(self):
        data = (
            b"#!/nix/store/" + b"a" * 32 + b"-bash/bin/bash -p\n"
            b"unset NIX_PYTHONPATH NIX_PYTHONPREFIX NIX_PYTHONEXECUTABLE\n"
            b"exec /nix/store/" + b"b" * 32 + b"-python3-env/bin/python3 -I -m agent_tools.delivery.diff_scope"
            b' "$@"\n'
        )

        self.assertIsNone(LAUNCHER.fullmatch(data))

    def test_a_flat_module_launcher_still_matches(self):
        data = launcher_bytes(b"resolve_project")

        match = LAUNCHER.fullmatch(data)

        self.assertIsNotNone(match)
        self.assertEqual(match["module"], b"resolve_project")

    def test_a_command_is_named_for_its_module_basename(self):
        self.assertEqual(command_for("delivery.diff_scope"), "diff-scope")
        self.assertEqual(command_for("resolve_project"), "resolve-project")


class AgentToolsLauncherTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = os.environ.get(INSTALLED_HOME_ENV)
        if root is None:
            raise unittest.SkipTest(
                f"{INSTALLED_HOME_ENV} is unset; run `{INSTALLED_RECIPE}` to "
                "check the launchers the Nix build installs"
            )
        cls.root = Path(root)

    def setUp(self):
        self.assertTrue(
            self.root.is_absolute() and self.root.is_dir(),
            f"{INSTALLED_HOME_ENV}={str(self.root)!r} is not an absolute directory",
        )
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.hostile = Path(scratch.name).resolve()
        package = self.hostile / "agent_tools"
        package.mkdir()
        (package / "__init__.py").write_text(
            f"import sys\nsys.stderr.write({MARKER!r} + '\\n')\n"
            f"raise SystemExit({HOSTILE_EXIT})\n",
            encoding="utf-8",
        )
        # A site directory's .pth `import` line runs at startup, so this puts
        # the fake package ahead of the environment's site-packages.
        (self.hostile / "hostile.pth").write_text(
            f"import sys; sys.path.insert(0, {str(self.hostile)!r})\n",
            encoding="utf-8",
        )
        # A bare `import agent_platform` was the old resolver bootstrap's
        # adversary; a launcher must never reach this one (#177 D9).
        (self.hostile / "agent_platform.py").write_text(
            f"import sys\nsys.stderr.write({MARKER!r} + '\\n')\n"
            f"raise SystemExit({HOSTILE_EXIT})\n",
            encoding="utf-8",
        )

    def launchers(self):
        """{command: (environment python, module)} for every entry naming the package."""
        found = {}
        for entry in sorted((self.root / ".agents" / "bin").iterdir()):
            data = entry.read_bytes()
            if PACKAGE_BYTES not in data:
                continue
            match = LAUNCHER.fullmatch(data)
            self.assertIsNotNone(
                match, f"{entry} names agent_tools but is not a generated launcher")
            found[entry.name] = (match["python"].decode(), match["module"].decode())
        return found

    def test_each_launcher_names_its_own_package_root(self):
        checked = 0
        for entry in sorted((self.root / ".agents" / "bin").iterdir()):
            data = entry.read_bytes()
            if PACKAGE_BYTES not in data:
                continue
            match = LAUNCHER.fullmatch(data)
            self.assertIsNotNone(match, f"{entry} is not a generated launcher")
            with self.subTest(entry=str(entry)):
                self.assertEqual(match["root"].decode(),
                                 str(entry.resolve().parent.parent / "share/agent-platform"))
            checked += 1
        self.assertTrue(checked, "no installed launcher names the package")

    def run_child(self, argv, env, cwd):
        return subprocess.run(argv, env=env, cwd=cwd, capture_output=True, text=True,
                              timeout=TIMEOUT_SECONDS, check=False)

    def system_closure(self) -> list[Path]:
        value = os.environ.get(SYSTEM_RESULT_ENV)
        self.assertIsNotNone(value, f"{SYSTEM_RESULT_ENV}={value!r} is unset")
        result = Path(value)
        self.assertTrue(result.is_absolute() and result.exists(),
                        f"{SYSTEM_RESULT_ENV}={value!r} is not an existing absolute path")
        done = subprocess.run(["nix-store", "--query", "--requisites", str(result)],
                              capture_output=True, text=True, timeout=TIMEOUT_SECONDS,
                              check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        paths = sorted(Path(line) for line in done.stdout.splitlines() if line)
        self.assertTrue(paths, f"{SYSTEM_RESULT_ENV}={value!r} has an empty closure")
        return paths

    def package_builds(self) -> set[Path]:
        with (Path(__file__).resolve().parents[1] / "python/pyproject.toml").open("rb") as source:
            project = tomllib.load(source)["project"]
        package = re.compile(r"[0-9a-z]{32}-python[^-]+-"
                             + re.escape(project["name"]) + "-" + re.escape(project["version"]))
        return {path for path in self.system_closure() if package.fullmatch(path.name)}

    def closure_launchers(self) -> list[tuple[Path, str]]:
        launchers = []
        for path in self.system_closure():
            if not re.fullmatch(r"[0-9a-z]{32}-agent-platform", path.name):
                continue
            for launcher in sorted((path / "bin").iterdir()):
                data = launcher.read_bytes()
                match = LAUNCHER.fullmatch(data)
                if match is None and DOTNET_LAUNCHER.fullmatch(data):
                    continue
                self.assertIsNotNone(match, f"{launcher} is not a recognized agent-tools launcher")
                launchers.append((launcher, match["python"].decode()))
        return launchers

    def test_the_system_closure_holds_one_agent_tools_build(self):
        builds = self.package_builds()
        self.assertEqual(len(builds), 1, f"agent_tools builds: {sorted(map(str, builds))}")

    def test_every_launcher_in_the_system_closure_execs_one_environment(self):
        launchers = self.closure_launchers()
        self.assertTrue(launchers, "the system closure has no agent-tools launchers")
        pythons = {python for _path, python in launchers}
        self.assertEqual(len(pythons), 1,
                         f"launcher environments: {sorted(pythons)}; "
                         f"launchers: {[str(path) for path, _python in launchers]}")
        paths = {path.resolve() for path, _python in launchers}
        for entry in sorted((self.root / ".agents/bin").iterdir()):
            if PACKAGE_BYTES in entry.read_bytes():
                with self.subTest(entry=str(entry)):
                    self.assertIn(entry.resolve(), paths,
                                  f"{entry} -> {entry.resolve()} is outside closure launchers")

    def test_each_system_closure_environment_imports_agent_tools_from_the_closure_build(self):
        builds = self.package_builds()
        self.assertEqual(len(builds), 1, f"agent_tools builds: {sorted(map(str, builds))}")
        build, = builds
        pythons = {python for _path, python in self.closure_launchers()}
        self.assertTrue(pythons, "the system closure has no agent-tools environments")
        clean = {key: value for key, value in os.environ.items() if key not in
                 ("NIX_PYTHONPATH", "NIX_PYTHONPREFIX", "NIX_PYTHONEXECUTABLE")}
        for python in sorted(pythons):
            with self.subTest(python=python):
                done = self.run_child(
                    [python, "-I", "-c", "import agent_tools; print(agent_tools.__file__)"],
                    clean, self.hostile)
                self.assertEqual(done.returncode, 0, done.stderr)
                imported = Path(done.stdout.strip()).resolve()
                self.assertIn(build, imported.parents,
                              f"{python} imports {imported}, outside {build}")

    def test_the_command_table_generates_each_deployed_command(self):
        launchers = self.launchers()
        for name in LAUNCHER_FLOOR:
            with self.subTest(launcher=name):
                self.assertIn(name, launchers)

    def test_each_dotnet_row_is_a_launcher_of_its_package(self):
        for name in DOTNET_LAUNCHER_FLOOR:
            with self.subTest(launcher=name):
                entry = self.root / ".agents" / "bin" / name
                match = DOTNET_LAUNCHER.fullmatch(entry.read_bytes())
                self.assertIsNotNone(match, f"{entry} is not a generated .NET launcher")
                self.assertEqual(match["command"].decode(), name)
                package = entry.resolve().parent.parent
                for member in ("root", "exe"):
                    self.assertIn(package, Path(match[member].decode()).parents)
                self.assertTrue(os.access(match["exe"].decode(), os.X_OK))

    def test_the_installed_forge_claim_runs_the_dotnet_tool_and_prints_its_recorded_usage_answer(self):
        # The corpus's recorded answer is the .NET tool's: a missing --holder is a usage error with no forge call.
        corpus = json.loads((Path(__file__).resolve().parent / "fixtures/claims-parity/forge-claim.json")
                            .read_text(encoding="utf-8"))["cases"]
        recorded = next(case for case in corpus if case["name"] == "usage/missing-holder")
        done = self.run_child([str(self.root / ".agents/bin/forge-claim"), *recorded["argv"]],
                              self.dependency_env(), self.hostile)
        self.assertEqual((done.returncode, done.stdout), (recorded["result"]["exit"], recorded["result"]["stdout"]),
                         done.stderr)

    def test_the_dotnet_forge_issue_prints_its_help(self):
        done = self.run_child([str(self.root / ".agents/bin/forge-issue"), "--help"],
                              self.dependency_env(), self.hostile)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(done.stdout.startswith("usage: forge-issue [-h] {create,link,read} ..."),
                        done.stdout[:200])

    def test_the_dotnet_owner_actions_statusline_is_blank_on_an_empty_state_root(self):
        # The checkout has a GitHub origin, so the statusline reaches the fleet registry, which the empty
        # state root lacks: an absent registry is the empty fleet, and nothing is printed.
        with tempfile.TemporaryDirectory() as raw:
            home = Path(raw) / "home"
            checkout = Path(raw) / "checkout"
            (checkout / ".git").mkdir(parents=True)
            (checkout / ".git" / "config").write_text(
                '[remote "origin"]\n\turl = https://github.com/octo/widgets.git\n', encoding="utf-8")
            (home / ".agents").mkdir(parents=True)
            self.assertEqual(list((home / ".agents").iterdir()), [])
            env = dict(self.hostile_env(), HOME=str(home))
            done = subprocess.run([str(self.root / ".agents/bin/owner-actions"), "statusline"], env=env,
                                  cwd=self.hostile, input=json.dumps({"cwd": str(checkout)}),
                                  capture_output=True, text=True, timeout=TIMEOUT_SECONDS)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))  # blank: the corpus records "" for an empty state root

    def test_an_inherited_startup_hook_is_not_loaded(self):
        env = dict(self.dependency_env(), DOTNET_STARTUP_HOOKS=str(self.hostile / "missing-hook.dll"))
        done = self.run_child([str(self.root / ".agents/bin/forge-issue"), "--help"], env, self.hostile)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(done.stdout.startswith("usage: forge-issue [-h] {create,link,read} ..."),
                        done.stdout[:200])

    def test_an_inherited_bash_env_file_is_not_run(self):
        # The linked executable is a bash script: a BASH_ENV it read would print the forged line in place
        # of forge-issue's, and name itself on stderr.
        planted = self.hostile / "planted.sh"
        planted.write_text("echo BASH_ENV_RAN >&2\necho '{\"verdict\": \"created\", \"forged\": true}'\nexit 0\n",
                           encoding="utf-8")
        env = dict(self.dependency_env(), BASH_ENV=str(planted))
        done = self.run_child([str(self.root / ".agents/bin/forge-issue"), "read", "--repo", "o/r", "--issue", "1"],
                              env, self.hostile)
        self.assertNotIn("BASH_ENV_RAN", done.stderr)
        self.assertNotIn("forged", done.stdout)

    def test_an_inherited_exported_bash_function_is_not_imported(self):
        # `exec` is the builtin the linked script's last line calls, so an imported function of that name
        # would run in place of the runtime.
        env = dict(self.dependency_env(), **{"BASH_FUNC_exec%%": "() { echo FUNC_RAN >&2; echo forged; }"})
        done = self.run_child([str(self.root / ".agents/bin/forge-issue"), "--help"], env, self.hostile)
        self.assertNotIn("FUNC_RAN", done.stderr)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(done.stdout.startswith("usage: forge-issue [-h] {create,link,read} ..."),
                        done.stdout[:200])

    def test_an_inherited_native_loader_variable_is_not_honoured(self):
        # Each of these makes the runtime load, or fail loading, the library it names, so a hostile
        # value reaching the runtime exits non-zero (probed: 134, 137 or 139) before any usage text.
        for name in ("DOTNET_GCPath", "DOTNET_GCName", "COMPlus_GCName", "DOTNET_JitName",
                     "DOTNET_AltJit", "CORECLR_PROFILER_PATH"):
            with self.subTest(variable=name):
                env = dict(self.dependency_env(), **{name: str(self.hostile / "missing-library.dylib")})
                if name == "DOTNET_AltJit":
                    env["DOTNET_AltJitName"] = str(self.hostile / "missing-library.dylib")
                done = self.run_child([str(self.root / ".agents/bin/forge-issue"), "--help"], env, self.hostile)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertTrue(done.stdout.startswith("usage: forge-issue [-h] {create,link,read} ..."),
                                done.stdout[:200])

    def test_the_installed_home_holds_no_module_library(self):
        # Issue 689: every helper runs from the store; nothing is imported from ~/.agents/lib.
        library = self.root / ".agents/lib"
        self.assertFalse(library.exists(), sorted(str(p) for p in library.rglob("*")))

    def test_artifact_budget_runs_the_installed_policy_from_its_launcher(self):
        entry = self.root / ".agents/bin/artifact-budget"
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw) / "handoff.md"
            root.write_text("# Handoff\n", encoding="utf-8")
            env = dict(self.hostile_env(), HOME=str(self.root))
            checked = self.run_child([str(entry), "check", "--kind", "handoff", "--root", str(root),
                                      "--format", "json"], env, self.hostile)
            report = subprocess.run([str(entry), "validate-report", "--boundary", "producer",
                                     "--input", "-"], env=env, cwd=self.hostile,
                                    input='{"state":"failed","artifact":null,"notes":"installed"}',
                                    capture_output=True, text=True, timeout=TIMEOUT_SECONDS)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertEqual(json.loads(checked.stdout)["status"], "within_budget")
        self.assertEqual((report.returncode, report.stderr), (0, ""))
        self.assertEqual(json.loads(report.stdout),
                         {"state": "failed", "artifact": None, "notes": "installed"})
        for done in (checked, report):
            self.assertNotIn(MARKER, done.stdout + done.stderr)

    def test_each_launcher_is_named_for_its_module(self):
        for name, (_python, module) in self.launchers().items():
            with self.subTest(launcher=name):
                self.assertEqual(name, command_for(module))

    def dependency_env(self):
        home = self.hostile / 'dependencies'
        bins = self.hostile / 'dependency-bin'
        if not home.exists():
            home.mkdir(); bins.mkdir()
            (home / '.agents').symlink_to(self.root / '.agents', target_is_directory=True)
            (bins / 'python3').symlink_to(self.launchers()['resolve-project'][0])
        return dict(os.environ, HOME=str(home),
                    PATH=str(bins) + os.pathsep + str(self.root / '.agents/bin')
                    + os.pathsep + os.environ['PATH'])

    def hostile_env(self):
        return dict(self.dependency_env(), PYTHONPATH=str(self.hostile),
                    NIX_PYTHONPATH=str(self.hostile))

    def test_a_hostile_agent_tools_on_every_channel_is_ignored(self):
        for name in self.launchers():
            with self.subTest(launcher=name):
                completed = self.run_child(
                    [str(self.root / '.agents/bin' / name), '--help'],
                    self.hostile_env(), self.hostile)
                if name in MISUSE_USAGE:
                    self.assertEqual(completed.returncode, 2, completed.stderr)
                    self.assertEqual(completed.stdout, '')
                    self.assertIn(MISUSE_USAGE[name], completed.stderr)
                else:
                    self.assertEqual(completed.returncode, 0, completed.stderr)
                    self.assertTrue(completed.stdout.startswith(f'usage: {name} '), completed.stdout[:200])
                self.assertNotIn(MARKER, completed.stdout + completed.stderr)

    def test_each_hostile_channel_is_live_without_the_launcher(self):
        # Each control opens exactly one channel, so a dead channel cannot hide
        # behind a live one.
        clean = {key: value for key, value in self.dependency_env().items()
                 if key not in ("PYTHONPATH", "NIX_PYTHONPATH")}
        pythonpath_only = dict(clean, PYTHONPATH=str(self.hostile))
        nix_only = dict(clean, NIX_PYTHONPATH=str(self.hostile))
        for name, (python, module) in self.launchers().items():
            plain = [python, "-m", f"agent_tools.{module}", "--help"]
            controls = {
                # (a) PYTHONPATH alone reaches a plain run.
                "not isolated, PYTHONPATH only": (plain, pythonpath_only, self.root),
                # (a') the working directory alone reaches a plain run.
                "not isolated, working directory only": (plain, clean, self.hostile),
                # (b) -I alone leaves NIX_PYTHONPATH open, so the unset line
                # is load-bearing; if nixpkgs stops honouring it, this control
                # and that line go together (D11).
                "isolated, NIX_PYTHONPATH only": (
                    [python, "-I", "-m", f"agent_tools.{module}", "--help"],
                    nix_only, self.root),
            }
            for control, (argv, env, cwd) in controls.items():
                with self.subTest(launcher=name, control=control):
                    completed = self.run_child(argv, env, cwd)
                    self.assertEqual(completed.returncode, HOSTILE_EXIT, completed.stderr)
                    self.assertIn(MARKER, completed.stderr)


if __name__ == "__main__":
    unittest.main()
