"""The `dotnet-format-lint` command (ADR-delivery-012).

`python -m agent_tools.delivery.dotnet_format_lint --root <root>` checks that the
C# under `<root>/dotnet` is formatted. These tests run it as a child against stub
`nix` and `dotnet` programs written per row, so no SDK is needed: they pin what the
command finds, what it starts, with which argv and environment, and how each
outcome maps to its exit.
"""

import contextlib
import errno
import fcntl
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import dotnet_format_lint
from agent_tools.delivery.dotnet_format_lint import cache_key, format_argv, main

TIER = "integration"

REPO_ROOT = Path(__file__).resolve().parents[1]
INTERPRETER_KEYS = frozenset({"LC_CTYPE", "__CF_USER_TEXT_ENCODING"})
FIXED_ENV = {
    "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
    "DOTNET_NOLOGO": "1",
    "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
    "MSBUILDDISABLENODEREUSE": "1",
    "DOTNET_CLI_USE_MSBUILD_SERVER": "0",
    "LANG": "C",
}
NO_SOURCES = "dotnet-format-lint: no .NET sources under dotnet/"
SLNX = '<Solution>\n  <Project Path="A/A.csproj" />\n</Solution>\n'
SLN = ('Microsoft Visual Studio Solution File, Format Version 12.00\n'
       'Project("{9A19103F-16F7-4668-BE54-9A1E7A4F7556}") = "A", "A\\A.csproj",'
       ' "{11111111-1111-1111-1111-111111111111}"\nEndProject\n')
SLN_FOLDER = ('Project("{2150E333-8FDC-42A3-9474-1A3956D46DE8}") = "src", "src",'
              ' "{22222222-2222-2222-2222-222222222222}"\nEndProject\n')


def stub_text(log: Path, code: int, lines: list[str], link: bool = False) -> str:
    linking = (
        "if '--out-link' in sys.argv:\n"
        "    target = sys.argv[sys.argv.index('--out-link') + 1]\n"
        "    if os.path.islink(target):\n"
        "        os.unlink(target)\n"
        f"    os.symlink({lines[0] if lines else ''!r}, target)\n") if link else ""
    return (
        f"#!{sys.executable} -I\n"
        "import json, os, sys\n"
        f"with open({str(log)!r}, 'a') as f:\n"
        "    f.write(json.dumps({'argv': sys.argv, 'env': dict(os.environ),"
        " 'cwd': os.getcwd()}) + '\\n')\n"
        f"{linking}"
        f"for line in {lines!r}:\n"
        "    print(line)\n"
        f"sys.exit({code})\n")


def write_stub(path: Path, log: Path, code: int = 0, lines: list[str] | None = None,
               link: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(stub_text(log, code, lines or [], link), "utf-8")
    path.chmod(0o755)
    return path


def read_log(log: Path) -> list[dict]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text("utf-8").splitlines()]


class LintCase(unittest.TestCase):
    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._directory.cleanup)
        self.base = Path(self._directory.name).resolve()
        self.root = self.base / "root"
        self.root.mkdir()
        self.stubs = self.base / "stubs"
        self.stubs.mkdir()
        self.home = self.base / "home"
        self.home.mkdir()
        self.temp = self.base / "temp"
        self.temp.mkdir()
        self.nix_log = self.base / "nix.log"
        self.dotnet_log = self.base / "dotnet.log"

    def file(self, relative: str, text: str = "x\n") -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, "utf-8")
        return path

    def outside(self, relative: str, text: str = "x\n") -> Path:
        path = self.base / "outside" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, "utf-8")
        return path

    def tools(self, with_dotnet: bool = True, code: int = 0) -> Path:
        out = self.base / "tools-out"
        (out / "bin").mkdir(parents=True, exist_ok=True)
        if with_dotnet:
            write_stub(out / "bin" / "dotnet", self.dotnet_log, code)
        return out

    def nix(self, code: int = 0, lines: list[str] | None = None, link: bool = False) -> None:
        write_stub(self.stubs / "nix", self.nix_log, code, lines, link)

    @property
    def cache(self) -> Path:
        return self.home / ".cache" / "agent-platform" / "dotnet-tools"

    def key_inputs(self) -> None:
        self.file("flake.nix", "{ }\n")
        self.file("flake.lock", "{}\n")
        self.file("lib/agent-tools.nix", "{ }\n")

    def run_lint(self, root: str | Path | None = None, temp: bool = True,
                 home: str | None = None):
        for log in (self.nix_log, self.dotnet_log):
            log.unlink(missing_ok=True)
        env = {
            "PATH": f"{self.stubs}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(self.home) if home is None else home,
            "PYTHONPATH": str(REPO_ROOT / "python"),
            "DOTNET_FORMAT_LINT_LEAK": "1",
        }
        if temp:
            env["TMPDIR"] = str(self.temp)
        return subprocess.run(
            [sys.executable, "-m", "agent_tools.delivery.dotnet_format_lint",
             "--root", str(self.root if root is None else root)],
            env=env, capture_output=True, text=True, timeout=60)

    def planted(self) -> Path:
        self.key_inputs()
        self.file("dotnet/A/A.cs")
        self.file("dotnet/A/A.csproj")
        return self.file("dotnet/One.slnx", SLNX)


class NoSourcesTest(LintCase):
    def test_no_dotnet_sources_passes_without_starting_a_child(self):
        def readme():
            self.file("dotnet/README.md")

        def only_ignored():
            self.file("dotnet/X/obj/A.cs")
            self.file("dotnet/X/bin/B.cs")

        def linked_root():
            self.outside("dotnet/A/A.cs")
            self.outside("dotnet/A.slnx")
            os.symlink(self.base / "outside" / "dotnet", self.root / "dotnet")

        def linked_file():
            real = self.outside("Real.cs")
            (self.root / "dotnet").mkdir()
            os.symlink(real, self.root / "dotnet" / "Linked.cs")

        def linked_directory():
            self.outside("dir/A.cs")
            (self.root / "dotnet").mkdir()
            os.symlink(self.base / "outside" / "dir", self.root / "dotnet" / "Linked")

        def fifo():
            (self.root / "dotnet").mkdir()
            os.mkfifo(self.root / "dotnet" / "A.cs")

        rows = {"no dotnet": lambda: None, "readme": readme, "ignored": only_ignored,
                "linked root": linked_root, "linked file": linked_file,
                "linked directory": linked_directory, "fifo": fifo}
        for name, arrange in rows.items():
            with self.subTest(name):
                shutil.rmtree(self.root)
                self.root.mkdir()
                arrange()
                self.nix()
                result = self.run_lint()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), [NO_SOURCES])
                self.assertEqual(read_log(self.nix_log), [])
                self.assertEqual(read_log(self.dotnet_log), [])


class SolutionTest(LintCase):
    def test_sources_without_exactly_one_solution_fail_before_any_child(self):
        def alone():
            self.file("dotnet/A/A.cs")

        def linked_solution():
            self.file("dotnet/A/A.cs")
            os.symlink(self.outside("Real.slnx"), self.root / "dotnet" / "Linked.slnx")

        def two():
            self.file("dotnet/A/A.cs")
            self.file("dotnet/One.slnx")
            self.file("dotnet/Two.sln")

        rows = [("alone", alone, "no_solution"), ("linked", linked_solution, "no_solution"),
                ("two", two, "several_solutions")]
        for name, arrange, reason in rows:
            with self.subTest(name):
                shutil.rmtree(self.root)
                self.root.mkdir()
                arrange()
                self.nix()
                result = self.run_lint()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stderr.splitlines(), [f"dotnet-format-lint: {reason}"])
                self.assertEqual(read_log(self.nix_log), [])


class ProjectsTest(LintCase):
    def test_sources_outside_the_solution_fail_before_any_child(self):
        def unregistered_project():
            self.planted()
            self.file("dotnet/NewArea/NewArea.csproj")
            self.file("dotnet/NewArea/Bad.cs")

        def loose_source():
            self.planted()
            self.file("dotnet/Loose/Bad.cs")

        def project_without_a_listing():
            self.file("dotnet/A/A.cs")
            self.file("dotnet/A/A.csproj")
            self.file("dotnet/One.slnx", "<Solution />\n")

        def broken_solution():
            self.planted()
            self.file("dotnet/One.slnx", "<Solution>")

        def sln_with_a_solution_folder():
            self.file("dotnet/A/A.cs")
            self.file("dotnet/A/A.csproj")
            self.file("dotnet/Loose/Bad.cs")
            self.file("dotnet/One.sln", SLN + SLN_FOLDER)

        rows = [
            ("sln folder", sln_with_a_solution_folder, "dotnet/Loose/Bad.cs"),
            ("unregistered", unregistered_project,
             "dotnet/NewArea/Bad.cs, dotnet/NewArea/NewArea.csproj"),
            ("loose", loose_source, "dotnet/Loose/Bad.cs"),
            ("unlisted", project_without_a_listing, "dotnet/A/A.cs, dotnet/A/A.csproj"),
            ("broken", broken_solution, "dotnet/A/A.cs, dotnet/A/A.csproj")]
        for name, arrange, listed in rows:
            with self.subTest(name):
                shutil.rmtree(self.root)
                self.root.mkdir()
                arrange()
                self.nix(0, [str(self.tools())])
                result = self.run_lint()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stderr.splitlines(), [
                    f"dotnet-format-lint: projects_outside_solution ({listed})"])
                self.assertEqual(read_log(self.nix_log), [])
                self.assertEqual(read_log(self.dotnet_log), [])

    def test_sources_inside_the_solution_reach_the_formatter(self):
        def slnx_nested():
            self.planted()
            self.file("dotnet/A/Deep/B.cs")

        def sln():
            self.key_inputs()
            self.file("dotnet/A/A.cs")
            self.file("dotnet/A/A.csproj")
            self.file("dotnet/One.sln", SLN)

        for name, arrange in {"slnx": slnx_nested, "sln": sln}.items():
            with self.subTest(name):
                shutil.rmtree(self.root)
                self.root.mkdir()
                arrange()
                self.nix(0, [str(self.tools())])
                result = self.run_lint()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), ["dotnet-format-lint: passed"])
                self.assertEqual(len(read_log(self.dotnet_log)), 1)


class DiscoveryErrorTest(LintCase):
    def test_an_unreadable_dotnet_directory_fails_instead_of_finding_no_sources(self):
        self.planted()
        directory = self.root / "dotnet"
        listing = os.scandir

        def unreadable(path):
            if os.fspath(path) == str(directory):
                raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))
            return listing(path)

        self.nix(0, [str(self.tools())])
        out, err = io.StringIO(), io.StringIO()
        with (mock.patch.dict(os.environ, {"PATH": f"{self.stubs}{os.pathsep}{os.environ['PATH']}"}),
              mock.patch("os.scandir", unreadable),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
            code = main(["--root", str(self.root)])
        self.assertEqual(code, 2, out.getvalue())
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue().splitlines(),
                         ["dotnet-format-lint: discovery_failed (Permission denied)"])
        self.assertEqual(read_log(self.nix_log), [])


class ToolsTest(LintCase):
    def test_a_tools_build_that_gives_no_dotnet_is_tools_unavailable(self):
        self.planted()
        empty = self.tools(with_dotnet=False)
        rows = {"exit 1": (1, [str(empty)]), "two lines": (0, [str(empty), str(empty)]),
                "relative": (0, ["tools-out"]), "no dotnet": (0, [str(empty)])}
        for name, (code, lines) in rows.items():
            with self.subTest(name):
                self.nix(code, lines)
                result = self.run_lint()
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stderr.splitlines(),
                                 ["dotnet-format-lint: tools_unavailable"])
                self.assertEqual(read_log(self.dotnet_log), [])


class RunTest(LintCase):
    def test_the_tools_build_and_the_format_run_have_their_exact_argv_and_env(self):
        slnx = self.planted()
        out = self.tools()
        for temp in (True, False):
            with self.subTest(temp=temp):
                self.nix(0, [str(out)])
                result = self.run_lint(temp=temp)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), ["dotnet-format-lint: passed"])
                (nix,) = read_log(self.nix_log)
                self.assertEqual(Path(nix["argv"][0]).resolve(),
                                 (self.stubs / "nix").resolve())
                self.assertEqual(Path(nix["cwd"]).resolve(), self.root)
                self.assertEqual(nix["argv"][1:4], [
                    "--extra-experimental-features", "nix-command flakes", "build"])
                self.assertEqual(nix["argv"][4], "--out-link")
                self.assertEqual(nix["argv"][6:], [
                    "--print-out-paths", f"{self.root}#agent-platform.dotnet-tools"])
                self.assertEqual(len(nix["argv"]), 8)
                self.assertEqual(Path(nix["argv"][5]).parent, self.cache)
                self.assertRegex(Path(nix["argv"][5]).name, "^[0-9a-f]{64}$")
                self.assertEqual(format_argv(slnx),
                                 ["dotnet", "format", str(slnx), "--verify-no-changes"])
                (dotnet,) = read_log(self.dotnet_log)
                self.assertEqual(Path(dotnet["argv"][0]).resolve(),
                                 (out / "bin" / "dotnet").resolve())
                self.assertEqual(dotnet["argv"][1:],
                                 ["format", str(slnx), "--verify-no-changes"])
                self.assertEqual(Path(dotnet["cwd"]).resolve(), self.root / "dotnet")
                expected = {**FIXED_ENV, "PATH": f"{out}/bin", "HOME": str(self.home)}
                if temp:
                    expected["TMPDIR"] = str(self.temp)
                env = {k: v for k, v in dotnet["env"].items() if k not in INTERPRETER_KEYS}
                self.assertEqual(env, expected)

    def test_dotnet_exits_map_to_the_lint_exit(self):
        self.planted()
        out = self.tools()
        self.nix(0, [str(out)])
        rows = [(2, 1, "dotnet-format-lint: dotnet format would change files"),
                (3, 2, "dotnet-format-lint: dotnet_failed (exit 3)")]
        for dotnet_exit, expected, line in rows:
            with self.subTest(dotnet_exit):
                self.tools(code=dotnet_exit)
                result = self.run_lint()
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertEqual(result.stderr.splitlines(), [line])


class CacheTest(LintCase):
    def test_a_second_run_with_unchanged_key_inputs_starts_no_nix(self):
        self.planted()
        out = self.tools()
        self.nix(0, [str(out)], link=True)
        first = self.run_lint()
        second = self.run_lint()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(second.stdout.splitlines(), ["dotnet-format-lint: passed"])
        self.assertEqual(read_log(self.nix_log), [])
        (dotnet,) = read_log(self.dotnet_log)
        self.assertEqual(Path(dotnet["argv"][0]).resolve(), (out / "bin" / "dotnet").resolve())

    def test_a_changed_key_input_builds_again(self):
        for name in ("flake.nix", "flake.lock", "lib/agent-tools.nix"):
            with self.subTest(name):
                shutil.rmtree(self.home / ".cache", ignore_errors=True)
                self.planted()
                self.nix(0, [str(self.tools())], link=True)
                self.assertEqual(self.run_lint().returncode, 0)
                with (self.root / name).open("a", encoding="utf-8") as handle:
                    handle.write("# changed\n")
                second = self.run_lint()
                self.assertEqual(second.returncode, 0, second.stderr)
                self.assertEqual(len(read_log(self.nix_log)), 1)
                third = self.run_lint()
                self.assertEqual(third.returncode, 0, third.stderr)
                self.assertEqual(read_log(self.nix_log), [])

    def test_a_cached_link_without_dotnet_builds_again(self):
        empty = self.base / "empty-out"
        (empty / "bin").mkdir(parents=True)
        for name, target in {"no dotnet": empty, "dangling": self.base / "gone"}.items():
            with self.subTest(name):
                shutil.rmtree(self.home / ".cache", ignore_errors=True)
                self.planted()
                out = self.tools()
                self.nix(0, [str(out)], link=True)
                self.assertEqual(self.run_lint().returncode, 0)
                (link,) = [p for p in self.cache.iterdir() if p.is_symlink()]
                os.unlink(link)
                os.symlink(target, link)
                result = self.run_lint()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), ["dotnet-format-lint: passed"])
                self.assertEqual(len(read_log(self.nix_log)), 1)
                (dotnet,) = read_log(self.dotnet_log)
                self.assertEqual(Path(dotnet["argv"][0]).resolve(),
                                 (out / "bin" / "dotnet").resolve())

    def test_a_cached_target_with_a_colon_is_not_searched_as_a_path(self):
        self.planted()
        out = self.tools()
        self.nix(0, [str(out)], link=True)
        self.assertEqual(self.run_lint().returncode, 0)
        (link,) = [p for p in self.cache.iterdir() if p.is_symlink()]
        os.unlink(link)
        os.symlink(f"{self.base / 'gone'}:{out}", link)
        result = self.run_lint()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(read_log(self.nix_log)), 1)
        self.assertEqual(os.readlink(link), str(out))

    def test_a_tools_directory_with_a_colon_is_launched_by_its_path(self):
        self.planted()
        out = self.base / "tools:out"
        (out / "bin").mkdir(parents=True)
        write_stub(out / "bin" / "dotnet", self.dotnet_log)
        self.nix(0, [str(out)], link=True)
        for name in ("build", "cached"):
            with self.subTest(name):
                result = self.run_lint()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), ["dotnet-format-lint: passed"])
                (dotnet,) = read_log(self.dotnet_log)
                self.assertEqual(Path(dotnet["argv"][0]).resolve(),
                                 (out / "bin" / "dotnet").resolve())
                self.assertEqual(len(read_log(self.nix_log)), 1 if name == "build" else 0)

    def test_an_unreadable_key_input_or_home_is_tools_unavailable(self):
        rows = ["flake.nix missing", "flake.lock missing", "lib/agent-tools.nix missing",
                "relative home", "cache not creatable"]
        for name in rows:
            with self.subTest(name):
                shutil.rmtree(self.root)
                self.root.mkdir()
                shutil.rmtree(self.home / ".cache", ignore_errors=True)
                (self.home / ".cache").unlink(missing_ok=True)
                self.planted()
                self.nix(0, [str(self.tools())], link=True)
                home = None
                if name.endswith(" missing"):
                    (self.root / name.removesuffix(" missing")).unlink()
                elif name == "relative home":
                    home = "relative-home"
                else:
                    (self.home / ".cache").write_text("x\n", "utf-8")
                result = self.run_lint(home=home)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stderr.splitlines(),
                                 ["dotnet-format-lint: tools_unavailable"])
                self.assertEqual(read_log(self.nix_log), [])
                self.assertEqual(read_log(self.dotnet_log), [])


STALE_KEY = "0" * 64


class PruneTest(LintCase):
    def key_links(self) -> list[str]:
        return sorted(p.name for p in self.cache.iterdir()
                      if p.is_symlink() and re.fullmatch("[0-9a-f]{64}", p.name))

    def change_key_input(self) -> None:
        with (self.root / "flake.lock").open("a", encoding="utf-8") as handle:
            handle.write("# changed\n")

    def stale_cache(self) -> None:
        self.planted()
        out = self.tools()
        self.nix(0, [str(out)], link=True)
        self.assertEqual(self.run_lint().returncode, 0)
        os.symlink(out, self.cache / STALE_KEY)
        self.change_key_input()

    def run_in_process(self, unlink):
        for log in (self.nix_log, self.dotnet_log):
            log.unlink(missing_ok=True)
        out, err = io.StringIO(), io.StringIO()
        with (mock.patch.dict(os.environ, {
                  "PATH": f"{self.stubs}{os.pathsep}{os.environ['PATH']}",
                  "HOME": str(self.home)}),
              mock.patch("os.unlink", side_effect=unlink),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
            code = main(["--root", str(self.root)])
        return code, out.getvalue(), err.getvalue()

    def failing_once(self, failure: OSError, after_removing: bool = False):
        """An `os.unlink` whose first call on a key-named link fails and every other call works."""
        real = os.unlink
        failed = []

        def unlink(path, *args, **kwargs):
            if not failed and re.fullmatch("[0-9a-f]{64}", Path(path).name):
                failed.append(path)
                if after_removing:
                    real(path, *args, **kwargs)
                raise failure
            return real(path, *args, **kwargs)

        return unlink

    def git(self, *args: str, cwd: Path | None = None) -> None:
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
        subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=cwd or self.root, env=env,
                       check=True, capture_output=True, text=True)

    def test_a_build_keeps_the_link_of_every_live_worktrees_key(self):
        self.planted()
        out = self.tools()
        self.nix(0, [str(out)], link=True)
        self.git("init", "-q")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "tree")
        second = self.base / "second"
        self.git("worktree", "add", "-q", str(second))
        with (second / "flake.lock").open("a", encoding="utf-8") as handle:
            handle.write("# second\n")
        second_key = cache_key(second)
        self.assertNotEqual(second_key, cache_key(self.root))
        self.cache.mkdir(parents=True)
        os.symlink(out, self.cache / second_key)
        os.symlink(out, self.cache / STALE_KEY)
        result = self.run_lint()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(read_log(self.nix_log)), 1)
        self.assertEqual(self.key_links(), sorted([cache_key(self.root), second_key]))

    def test_a_build_outside_git_keeps_only_the_current_keys_link(self):
        self.planted()
        out = self.tools()
        self.nix(0, [str(out)], link=True)
        self.assertEqual(self.run_lint().returncode, 0)
        (first_key,) = self.key_links()
        (self.cache / "keep.txt").write_text("x\n", "utf-8")
        os.symlink(out, self.cache / STALE_KEY)
        self.change_key_input()
        result = self.run_lint()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(read_log(self.nix_log)), 1)
        (current,) = self.key_links()
        self.assertNotIn(current, (first_key, STALE_KEY))
        self.assertTrue((self.cache / "keep.txt").is_file())

    def test_a_build_keeps_links_whose_names_are_not_keys(self):
        self.planted()
        out = self.tools()
        self.nix(0, [str(out)], link=True)
        self.assertEqual(self.run_lint().returncode, 0)
        names = (f"{'1' * 64}.tmp-1-2", "other")
        for name in names:
            os.symlink(out, self.cache / name)
        self.change_key_input()
        result = self.run_lint()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(read_log(self.nix_log)), 1)
        for name in names:
            self.assertTrue((self.cache / name).is_symlink(), name)

    def test_a_cache_hit_removes_nothing(self):
        self.planted()
        out = self.tools()
        self.nix(0, [str(out)], link=True)
        self.assertEqual(self.run_lint().returncode, 0)
        os.symlink(out, self.cache / STALE_KEY)
        result = self.run_lint()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(read_log(self.nix_log), [])
        self.assertTrue((self.cache / STALE_KEY).is_symlink())

    def test_a_failed_prune_is_tools_unavailable(self):
        self.stale_cache()
        denied = PermissionError(errno.EACCES, os.strerror(errno.EACCES))
        code, out, err = self.run_in_process(denied)
        self.assertEqual(code, 2, out)
        self.assertEqual(err.splitlines(), ["dotnet-format-lint: tools_unavailable"])
        self.assertEqual(out, "")
        self.assertEqual(read_log(self.dotnet_log), [])

    def test_a_failed_prune_leaves_a_state_the_next_unchanged_run_repairs(self):
        self.stale_cache()
        code, out, err = self.run_in_process(self.failing_once(
            PermissionError(errno.EACCES, os.strerror(errno.EACCES))))
        self.assertEqual(code, 2, out)
        self.assertEqual(err.splitlines(), ["dotnet-format-lint: tools_unavailable"])
        self.assertEqual(len(read_log(self.nix_log)), 1)
        result = self.run_lint()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(read_log(self.nix_log)), 1)
        (current,) = self.key_links()
        self.assertNotEqual(current, STALE_KEY)

    def test_a_link_another_run_already_removed_is_skipped_and_the_rest_are_pruned(self):
        self.stale_cache()
        other_stale = "1" * 64
        os.symlink(self.base / "tools-out", self.cache / other_stale)
        gone = FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT))
        code, out, err = self.run_in_process(self.failing_once(gone, after_removing=True))
        self.assertEqual(code, 0, err)
        self.assertEqual(out.splitlines(), ["dotnet-format-lint: passed"])
        self.assertEqual(err, "")
        self.assertEqual(len(read_log(self.dotnet_log)), 1)
        (current,) = self.key_links()
        self.assertNotIn(current, (STALE_KEY, other_stale))


class LockTest(LintCase):
    def hold_lock(self):
        self.cache.mkdir(parents=True)
        handle = open(self.cache / ".lock", "w", encoding="utf-8")
        fcntl.flock(handle, fcntl.LOCK_EX)
        self.addCleanup(handle.close)
        return handle

    def start_lint(self) -> subprocess.Popen:
        env = {"PATH": f"{self.stubs}{os.pathsep}{os.environ['PATH']}", "HOME": str(self.home),
               "PYTHONPATH": str(REPO_ROOT / "python"), "TMPDIR": str(self.temp)}
        process = subprocess.Popen(
            [sys.executable, "-m", "agent_tools.delivery.dotnet_format_lint",
             "--root", str(self.root)],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(process.kill)
        return process

    def test_a_build_waits_for_the_cache_lock(self):
        self.planted()
        self.nix(0, [str(self.tools())], link=True)
        descriptor = self.hold_lock()
        process = self.start_lint()
        with self.assertRaises(subprocess.TimeoutExpired):
            process.wait(timeout=1)
        self.assertEqual(read_log(self.nix_log), [])
        descriptor.close()
        out, err = process.communicate(timeout=60)
        self.assertEqual(process.returncode, 0, err)
        self.assertEqual(len(read_log(self.nix_log)), 1)

    def test_a_link_published_while_waiting_for_the_lock_is_used_without_a_build(self):
        self.planted()
        out = self.tools()
        self.nix(0, [str(out)], link=True)
        descriptor = self.hold_lock()
        process = self.start_lint()
        with self.assertRaises(subprocess.TimeoutExpired):
            process.wait(timeout=1)
        os.symlink(out, self.cache / cache_key(self.root))
        descriptor.close()
        stdout, err = process.communicate(timeout=60)
        self.assertEqual(process.returncode, 0, err)
        self.assertEqual(stdout.splitlines(), ["dotnet-format-lint: passed"])
        self.assertEqual(read_log(self.nix_log), [])


class BoundedTest(LintCase):
    HOLDER = REPO_ROOT / "tests/fixtures/build-slot/holder.py"

    def lint(self, *flags, extra_env=None, **popen) -> subprocess.Popen:
        env = {"PATH": f"{self.stubs}{os.pathsep}{os.environ['PATH']}", "HOME": str(self.home),
               "PYTHONPATH": str(REPO_ROOT / "python"), "TMPDIR": str(self.temp),
               "BUILD_SLOT_DIR": str(self.base / "slots"), **(extra_env or {})}
        process = subprocess.Popen(
            [sys.executable, "-m", "agent_tools.delivery.dotnet_format_lint", "--root", str(self.root), *flags],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **popen)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stderr.close)
        return process

    def hold_slot(self) -> subprocess.Popen:
        """A process that holds the host's one build slot until it is ended."""
        ready = self.base / "ready"
        ready.unlink(missing_ok=True)
        holder = subprocess.Popen(
            [sys.executable, str(self.HOLDER), "1", str(ready)],
            env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "python"), "BUILD_SLOT_DIR": str(self.base / "slots"),
                 "HOME": str(self.home)})
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        for _ in range(200):
            if ready.exists():
                return holder
            time.sleep(0.05)
        self.fail("the holder never took the slot")

    def test_a_bounded_lint_neither_waits_on_the_sdk_lock_nor_builds_and_prepare_builds_in_a_build_slot(self):
        self.planted()
        out = self.tools()
        self.nix(0, [str(out)], link=True)
        declaration = json.loads((REPO_ROOT / "home/common/agent-skills/host-declarations/eleven-m5.json").read_text())
        declaration.pop("memory_budget_gib")  # these tests drive the count; the pool has its own tests
        target = self.home / ".agents/share/host-declaration.json"
        target.parent.mkdir(parents=True)
        target.write_text(json.dumps({**declaration, "build_slots": 1}), "utf-8")
        self.cache.mkdir(parents=True)
        with open(self.cache / ".lock", "w", encoding="utf-8") as locked:
            fcntl.flock(locked, fcntl.LOCK_EX)
            bounded = self.lint(extra_env={"VERIFY_SLOT_BOUND_SECONDS": "30"})
            _, err = bounded.communicate(timeout=10)
        self.assertEqual(bounded.returncode, 2, err)
        self.assertEqual(err.splitlines(), ["dotnet-format-lint: tools_unprepared"])
        self.assertEqual(read_log(self.nix_log), [])
        holder = self.hold_slot()
        prepare = self.lint("--prepare")
        with self.assertRaises(subprocess.TimeoutExpired):
            prepare.wait(timeout=1.5)
        self.assertEqual(read_log(self.nix_log), [])
        holder.kill()
        holder.wait()
        _, err = prepare.communicate(timeout=60)
        self.assertEqual(prepare.returncode, 0, err)
        self.assertIn("all 1 build slots of this host are taken; waiting", err)
        self.assertEqual(len(read_log(self.nix_log)), 1)
        self.assertEqual(read_log(self.dotnet_log), [])
        self.hold_slot()
        hit = self.lint("--prepare")
        self.assertEqual(hit.communicate(timeout=10)[0], "")
        self.assertEqual(hit.returncode, 0)
        self.assertEqual(len(read_log(self.nix_log)), 1)
        bounded = self.lint(extra_env={"VERIFY_SLOT_BOUND_SECONDS": "30"})
        self.assertEqual(bounded.communicate(timeout=60)[0], "dotnet-format-lint: passed\n")
        self.assertEqual(len(read_log(self.nix_log)), 1)

    def test_a_prepare_that_finds_no_free_slot_exits_75_and_starts_no_nix(self):
        self.planted()
        self.nix(0, [str(self.tools())], link=True)
        declaration = json.loads((REPO_ROOT / "home/common/agent-skills/host-declarations/eleven-m5.json").read_text())
        declaration.pop("memory_budget_gib")  # these tests drive the count; the pool has its own tests
        target = self.home / ".agents/share/host-declaration.json"
        target.parent.mkdir(parents=True)
        target.write_text(json.dumps({**declaration, "build_slots": 1}), "utf-8")
        self.hold_slot()
        err = io.StringIO()
        with (mock.patch.dict(os.environ, {"HOME": str(self.home), "BUILD_SLOT_DIR": str(self.base / "slots"),
                                           "PATH": f"{self.stubs}{os.pathsep}{os.environ['PATH']}"}),
              mock.patch.object(dotnet_format_lint, "SLOT_WAIT_SECONDS", 1),
              contextlib.redirect_stderr(err)):
            code = main(["--root", str(self.root), "--prepare"])
        self.assertEqual(code, 75, err.getvalue())
        self.assertIn("dotnet-format-lint: no build slot came free within 1s; nothing built", err.getvalue())
        self.assertEqual(read_log(self.nix_log), [])


class RootTest(LintCase):
    def test_a_relative_or_missing_root_exits_2(self):
        for value in (".", str(self.base / "missing")):
            with self.subTest(value):
                result = self.run_lint(root=value)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stderr.splitlines(), [
                    f"dotnet-format-lint: --root must be an absolute directory: {value}"])


if __name__ == "__main__":
    unittest.main()
