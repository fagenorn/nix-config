"""The platform's .NET tools directory runs `dotnet test` with a `PATH` of that directory alone.

On macOS the prebuilt SDK's build steps call `sh`, and the touched-tests runner's child
environment holds nothing but the tools directory on `PATH`, so the directory itself must
provide the shell and the few basic commands those steps call. This test builds the
directory for the host's system, runs `dotnet test` of the solution that way in a clean copy
of the solution (no earlier `bin` or `obj`), and expects it to pass.
Run: just agent-workflow-tests (`just test-touched` leaves this file out: only CI's `Agent Workflow Tests` runs it)
"""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery.dotnet_format_lint import child_env

try:
    from . import accounts_sandbox
except ImportError:  # run directly: no parent package, and tests/ is sys.path[0]
    import accounts_sandbox

TIER = "integration"  # this module builds the tools directory and runs the .NET tests

ROOT = Path(__file__).resolve().parent.parent
SOLUTION = "dotnet/AgentTools.slnx"
NIX = ["nix", "--extra-experimental-features", "nix-command flakes"]
FIXTURES = (Path("tests/fixtures/forge-issue-dependencies.json"),
            Path("tests/fixtures/forge-markers-grammar.json"),
            Path("tests/fixtures/claims-parity/forge-claim.json"),
            Path("tests/fixtures/fleet-registry-cases.json"))
# Two Nix calls and one `dotnet test` run: 2 * 600 + 900 s stays under the 45 minutes of the CI shard job that runs this file.
BUILD_TIMEOUT = 600
TEST_TIMEOUT = 900


def copy_solution(source_root, destination):
    """Copy the solution and the files its tests read, leaving out every `bin` and `obj`.

    The solution tests find the guide at `../docs/guides/architecture.md` and the recorded
    forge fixture at `../tests/fixtures/forge-issue-dependencies.json` from the solution
    root, so each lands at the same relative path and a run builds clean.
    """
    shutil.copytree(
        source_root / "dotnet", destination / "dotnet",
        ignore=shutil.ignore_patterns("bin", "obj"),
    )
    for read in (Path("docs/guides/architecture.md"), *FIXTURES):
        (destination / read).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_root / read, destination / read)


class CopySolutionTest(unittest.TestCase):
    def test_copy_carries_sources_and_guide_but_no_build_outputs(self):
        with tempfile.TemporaryDirectory() as scratch:
            source, copy = Path(scratch, "source"), Path(scratch, "copy")
            for name in ("dotnet/AgentTools.slnx", "dotnet/Hosts/Hosts.cs",
                         "docs/guides/architecture.md",
                         "tests/fixtures/forge-issue-dependencies.json",
                         "tests/fixtures/forge-markers-grammar.json",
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
                 "tests/fixtures/forge-markers-grammar.json"],
                found,
            )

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


class DotnetToolsPathTest(unittest.TestCase):
    def tools_directory(self):
        system = subprocess.run(
            [*NIX, "eval", "--impure", "--raw", "--expr", "builtins.currentSystem"],
            cwd=ROOT, capture_output=True, text=True, timeout=BUILD_TIMEOUT,
            env=accounts_sandbox.unsandboxed_environment(),
        ).stdout
        built = subprocess.run(
            [*NIX, "build", "--no-link", "--print-out-paths",
             f"{ROOT}#packages.{system}.agent-platform.dotnet-tools"],
            cwd=ROOT, capture_output=True, text=True, timeout=BUILD_TIMEOUT,
            env=accounts_sandbox.unsandboxed_environment(),
        )
        self.assertEqual(0, built.returncode, built.stderr[-4000:])
        return f"{built.stdout.strip()}/bin"

    def test_dotnet_test_of_the_solution_passes_with_only_the_tools_directory_on_path(self):
        tools = self.tools_directory()
        env = child_env(tools)
        self.assertEqual(tools, env["PATH"])
        with tempfile.TemporaryDirectory() as scratch:
            copy = Path(scratch)
            copy_solution(ROOT, copy)
            done = subprocess.run(
                [f"{tools}/dotnet", "test", SOLUTION],
                cwd=copy, capture_output=True, text=True, timeout=TEST_TIMEOUT, env=env,
            )
        self.assertEqual(0, done.returncode, (done.stdout + done.stderr)[-4000:])


if __name__ == "__main__":
    unittest.main()
