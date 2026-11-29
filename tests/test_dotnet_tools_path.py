"""The platform's .NET tools directory runs `dotnet test` with a `PATH` of that directory alone.

On macOS the prebuilt SDK's build steps call `sh`, and the touched-tests runner's child
environment holds nothing but the tools directory on `PATH`, so the directory itself must
provide the shell and the few basic commands those steps call. This test builds the
directory for the host's system, runs `dotnet test` of the solution that way, and expects it
to pass.
Run: just agent-workflow-tests
"""

import subprocess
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
BUILD_TIMEOUT = 1200
TEST_TIMEOUT = 1800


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
        done = subprocess.run(
            [f"{tools}/dotnet", "test", SOLUTION],
            cwd=ROOT, capture_output=True, text=True, timeout=TEST_TIMEOUT, env=env,
        )
        self.assertEqual(0, done.returncode, (done.stdout + done.stderr)[-4000:])


if __name__ == "__main__":
    unittest.main()
