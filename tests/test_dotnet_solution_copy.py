"""The scratch copy of the .NET solution that the tools-path test builds in.

`copy_solution` (in `tests/dotnet_solution_copy.py`) carries the solution sources and the
files its tests read, leaves out `bin`, `obj` and the tool-state folders `.devenv` and
`.direnv`, copies a file link as the file and never follows a folder link, so the Nix
store content behind `dotnet/.devenv` is not copied. It also returns the environment a run in
the copy sets (`TMPDIR` inside the copy), so `dotnet`'s own temporary files live in the copy:
a normal end removes them with it and a killed run leaves one directory. Two cases run the
tools-path test over a stand-in `dotnet` in a child process and measure what a normal end and
a killed run leave in the inherited `TMPDIR`.
Run: just test-files tests/test_dotnet_solution_copy.py
"""

import contextlib
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from unittest import mock

from tests.dotnet_solution_copy import FIXTURES, copy_solution, tools_directory

ROOT = Path(__file__).resolve().parent.parent

# in-process copies of a planted tree in a temporary directory; two cases run the
# tools-path test in a child process over a stand-in `dotnet` that never builds anything
TIER = "fast"

CHILD = """
import sys
import unittest
from pathlib import Path

import tests.test_dotnet_tools_path as t

t.ROOT = Path(sys.argv[1])
t.DotnetToolsPathTest.tools_directory = lambda self: sys.argv[2]
unittest.main(module=t, argv=["t"], exit=False)
"""


class CopySolutionTest(unittest.TestCase):
    def test_copy_carries_sources_and_guide_but_no_build_outputs(self):
        with tempfile.TemporaryDirectory() as scratch:
            source, copy = Path(scratch, "source"), Path(scratch, "copy")
            for name in ("dotnet/AgentTools.slnx", "dotnet/Hosts/Hosts.cs",
                         "docs/guides/architecture.md",
                         "tests/fixtures/forge-issue-dependencies.json",
                         "tests/fixtures/forge-markers-grammar.json",
                         "tests/fixtures/owner-action-prompts.json",
                         "tests/fixtures/claims-parity/forge-claim.json",
                         "tests/fixtures/fleet-registry-cases.json",
                         "python/agent_tools/delivery/command_verdicts.json",
                         "dotnet/Hosts/bin/stale.dll", "dotnet/Hosts/obj/stale.cache",
                         "dotnet/obj/project.assets.json"):
                (source / name).parent.mkdir(parents=True, exist_ok=True)
                (source / name).write_text(name)
            copy.mkdir()
            copy_solution(source, copy)
            found = sorted(
                p.relative_to(copy).as_posix() for p in copy.rglob("*") if p.is_file()
            )
            self.assertEqual(
                ["docs/guides/architecture.md", "dotnet/AgentTools.slnx", "dotnet/Hosts/Hosts.cs",
                 "python/agent_tools/delivery/command_verdicts.json",
                 "tests/fixtures/claims-parity/forge-claim.json",
                 "tests/fixtures/fleet-registry-cases.json",
                 "tests/fixtures/forge-issue-dependencies.json",
                 "tests/fixtures/forge-markers-grammar.json",
                 "tests/fixtures/owner-action-prompts.json"],
                found,
            )

    def test_the_copy_follows_no_folder_link_and_leaves_out_tool_state(self):
        with tempfile.TemporaryDirectory() as scratch:
            source, copy = Path(scratch, "source"), Path(scratch, "copy")
            outside = Path(scratch, "outside")
            outside.mkdir()
            (outside / "store-file.txt").write_text("store content")
            for name in ("dotnet/AgentTools.slnx", "docs/guides/architecture.md",
                         *(fixture.as_posix() for fixture in FIXTURES)):
                (source / name).parent.mkdir(parents=True, exist_ok=True)
                (source / name).write_text(name)
            (source / "dotnet/.devenv").mkdir()
            (source / "dotnet/.devenv/profile").symlink_to(outside, target_is_directory=True)
            (source / "dotnet/.direnv").mkdir()
            (source / "dotnet/.direnv/state").write_text("state")
            (source / "dotnet/Hosts").mkdir()
            (source / "dotnet/Hosts/linked").symlink_to(outside, target_is_directory=True)
            copy.mkdir()
            copy_solution(source, copy)
            self.assertFalse((copy / "dotnet/.devenv").exists(follow_symlinks=False))
            self.assertFalse((copy / "dotnet/.direnv").exists(follow_symlinks=False))
            self.assertTrue((copy / "dotnet/Hosts/linked").is_symlink())
            self.assertEqual([], [p for p in copy.rglob("store-file.txt")])
            self.assertTrue((copy / "dotnet/AgentTools.slnx").is_file())

    def test_a_file_link_is_copied_as_the_file_it_points_to_even_when_its_target_is_outside_dotnet(self):
        with tempfile.TemporaryDirectory() as scratch:
            source, copy = Path(scratch, "source"), Path(scratch, "copy")
            for name in ("dotnet/AgentTools.slnx", "docs/guides/architecture.md",
                         *(fixture.as_posix() for fixture in FIXTURES)):
                (source / name).parent.mkdir(parents=True, exist_ok=True)
                (source / name).write_text(name)
            (source / "shared").mkdir()
            (source / "shared/Common.cs").write_text("class Common {}")
            (source / "dotnet/Hosts").mkdir()
            (source / "dotnet/Hosts/Common.cs").symlink_to("../../shared/Common.cs")
            copy.mkdir()
            copy_solution(source, copy)
            linked = copy / "dotnet/Hosts/Common.cs"
            self.assertFalse(linked.is_symlink())
            self.assertEqual("class Common {}", linked.read_text())

    def test_a_solution_root_that_is_a_folder_link_is_refused(self):
        with tempfile.TemporaryDirectory() as scratch:
            source, copy = Path(scratch, "source"), Path(scratch, "copy")
            target = Path(scratch, "elsewhere")
            target.mkdir()
            (target / "store-file.txt").write_text("store content")
            source.mkdir()
            (source / "dotnet").symlink_to(target, target_is_directory=True)
            copy.mkdir()
            with self.assertRaises(ValueError):
                copy_solution(source, copy)
            self.assertEqual([], list(copy.rglob("*")))

    def test_every_repository_file_a_dotnet_test_reads_is_copied_and_in_the_nix_test_source(self):
        """A `tests/` or `python/` file read by a .NET test that the copy or the Nix test source leaves out fails `.NET Solution`."""
        read = set()
        for source in (ROOT / "dotnet").glob("*.Tests/*.cs"):
            for call in re.findall(r'Path\.Combine\([^;]*"(?:tests|python)"[^;]*\)', source.read_text()):
                names = re.findall(r'"([^"]+)"', call)
                start = min(names.index(top) for top in ("tests", "python") if top in names)
                read.add(Path(*names[start:]))
        self.assertTrue(read, "no fixture read found in the .NET tests")
        nix = (ROOT / "lib" / "agent-tools-dotnet.nix").read_text()
        for fixture in sorted(read):
            self.assertIn(fixture, FIXTURES)
            self.assertIn(f"../{fixture.as_posix()}", nix)


class ToolsDirectoryTest(unittest.TestCase):
    def test_a_failed_system_eval_raises_its_own_stderr_and_starts_no_build(self):
        failed = subprocess.CompletedProcess(["nix", "eval"], 1, stdout="", stderr="error: evaluation exploded")
        with mock.patch("tests.dotnet_solution_copy.subprocess.run", return_value=failed) as run:
            with self.assertRaisesRegex(RuntimeError, "evaluation exploded"):
                tools_directory(ROOT, 5)
        self.assertEqual(1, run.call_count)

    def test_the_build_names_the_evaluated_system_and_returns_its_bin_directory(self):
        evaluated = subprocess.CompletedProcess(["nix", "eval"], 0, stdout="x86_64-test", stderr="")
        built = subprocess.CompletedProcess(["nix", "build"], 0, stdout="/store/tools\n", stderr="")
        with mock.patch("tests.dotnet_solution_copy.subprocess.run", side_effect=[evaluated, built]) as run:
            self.assertEqual("/store/tools/bin", tools_directory(ROOT, 5))
        self.assertIn(f"{ROOT}#packages.x86_64-test.agent-platform.dotnet-tools", run.call_args_list[1].args[0])


class KilledRunTest(unittest.TestCase):
    """The tools-path test over a stand-in `dotnet`, in a child process with its own `TMPDIR`."""

    def planted(self, last_line):
        """Plant a source tree, a stand-in `dotnet` and the child's empty `TMPDIR`; start the child."""
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source, outer, tools = scratch / "source", scratch / "outer", scratch / "tools"
        outside = scratch / "outside"
        outer.mkdir()
        tools.mkdir()
        outside.mkdir()
        for number in range(50):
            (outside / f"store-{number}.txt").write_text("store content")
        copied = ["dotnet/AgentTools.slnx", "dotnet/Hosts/Hosts.cs",
                  "docs/guides/architecture.md", *(fixture.as_posix() for fixture in FIXTURES)]
        for name in copied:
            (source / name).parent.mkdir(parents=True, exist_ok=True)
            (source / name).write_text(name)
        (source / "dotnet/.devenv").mkdir()
        (source / "dotnet/.devenv/profile").symlink_to(outside, target_is_directory=True)
        self.marker = scratch / "marker"
        dotnet = tools / "dotnet"
        dotnet.write_text(
            "#!/bin/sh\n"
            'echo temp > "$TMPDIR/dotnet-temp"\n'
            f'echo "$TMPDIR" > "{self.marker}"\n'
            f"{last_line}\n"
        )
        dotnet.chmod(0o755)
        self.outer = outer
        self.copied = copied
        self.expected_bytes = sum(len(name) for name in copied) + len(b"temp\n")
        self.expected_files = len(copied) + 1
        self.child = subprocess.Popen(
            [sys.executable, "-c", CHILD, str(source), str(tools)],
            cwd=ROOT,
            env={**os.environ, "TMPDIR": str(outer),
                 "PYTHONPATH": f"{ROOT / 'python'}{os.pathsep}{os.environ.get('PYTHONPATH', '')}"},
            start_new_session=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        self.addCleanup(self.reap)

    def reap(self):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self.child.pid, signal.SIGKILL)
        self.child.wait()
        self.child.stdout.close()

    def wait_for_marker(self):
        deadline = time.monotonic() + 30
        while not self.marker.exists():
            if self.child.poll() is not None:
                self.fail(f"the child ended before the stand-in ran:\n{self.child.stdout.read()}")
            if time.monotonic() > deadline:
                self.fail("the stand-in `dotnet` did not run within 30 s")
            time.sleep(0.05)

    def test_a_killed_tools_path_run_leaves_only_its_own_scratch_with_dotnets_temp_inside(self):
        self.planted("exec /bin/sleep 60")
        self.wait_for_marker()
        os.killpg(self.child.pid, signal.SIGKILL)
        self.child.wait()
        left = os.listdir(self.outer)
        self.assertEqual(1, len(left), left)
        scratch = self.outer / left[0]
        self.assertEqual(str(scratch / ".dotnet-tmp"), self.marker.read_text().strip())
        self.assertTrue((scratch / ".dotnet-tmp/dotnet-temp").is_file())
        left_over = sorted(
            (p.relative_to(self.outer).as_posix(),
             "link" if p.is_symlink() else "directory" if p.is_dir() else "file")
            for p in self.outer.rglob("*"))
        folders = {parent.as_posix() for name in self.copied for parent in Path(name).parents
                   if parent != Path(".")}
        expected = ({(f"{scratch.name}/{folder}", "directory") for folder in folders}
                    | {(f"{scratch.name}/{name}", "file") for name in self.copied}
                    | {(scratch.name, "directory"), (f"{scratch.name}/.dotnet-tmp", "directory"),
                       (f"{scratch.name}/.dotnet-tmp/dotnet-temp", "file")})
        self.assertEqual(sorted(expected), left_over)
        files = [p for p in self.outer.rglob("*") if p.is_file()]
        self.assertEqual([], [p for p in files if ".devenv" in p.parts])
        self.assertEqual(self.expected_files, len(files), sorted(files))
        self.assertEqual(self.expected_bytes, sum(p.stat().st_size for p in files))

    def test_a_finished_tools_path_run_leaves_nothing_in_its_tmpdir(self):
        self.planted("exit 0")
        output, _ = self.child.communicate(timeout=60)
        self.assertIn("OK", output)
        self.assertEqual([], os.listdir(self.outer))
