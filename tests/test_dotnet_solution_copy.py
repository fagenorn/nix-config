"""The scratch copy of the .NET solution that the tools-path test builds in.

`copy_solution` (in `tests/dotnet_solution_copy.py`) carries the solution sources and the
files its tests read, leaves out `bin`, `obj` and the tool-state folders `.devenv` and
`.direnv`, copies a file link as the file and never follows a folder link, so the Nix
store content behind `dotnet/.devenv` is not copied.
Run: just test-files tests/test_dotnet_solution_copy.py
"""

import re
import tempfile
import unittest
from pathlib import Path

from tests.dotnet_solution_copy import FIXTURES, copy_solution

ROOT = Path(__file__).resolve().parent.parent

TIER = "fast"  # in-process copies of a planted tree in a temporary directory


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

    def test_every_fixture_a_dotnet_test_reads_is_copied_and_in_the_nix_test_source(self):
        """A fixture read at test discovery that the Nix test source leaves out fails `.NET Solution`."""
        read = set()
        for source in (ROOT / "dotnet").glob("*.Tests/*.cs"):
            for call in re.findall(r'Path\.Combine\([^;]*"tests"[^;]*\)', source.read_text()):
                names = re.findall(r'"([^"]+)"', call)
                read.add(Path(*names[names.index("tests"):]))
        self.assertTrue(read, "no fixture read found in the .NET tests")
        nix = (ROOT / "lib" / "agent-tools-dotnet.nix").read_text()
        for fixture in sorted(read):
            self.assertIn(fixture, FIXTURES)
            self.assertIn(f"../{fixture.as_posix()}", nix)
