"""The platform's .NET tools directory runs `dotnet test` with a `PATH` of that directory alone.

On macOS the prebuilt SDK's build steps call `sh`, and the touched-tests runner's child
environment holds nothing but the tools directory on `PATH`, so the directory itself must
provide the shell and the few basic commands those steps call. This test builds the
directory for the host's system, runs `dotnet test` of the solution that way in a clean copy
of the solution (no earlier `bin` or `obj`), and expects it to pass.
Run: just agent-workflow-tests (`just test-touched` leaves this file out; `just test` and CI run it)
"""

import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery.dotnet_format_lint import child_env

try:
    from . import accounts_sandbox
    from .dotnet_solution_copy import copy_solution
except ImportError:  # run directly: no parent package, and tests/ is sys.path[0]
    import accounts_sandbox
    from dotnet_solution_copy import copy_solution

TIER = "integration"  # this module builds the tools directory and runs the .NET tests

ROOT = Path(__file__).resolve().parent.parent
SOLUTION = "dotnet/AgentTools.slnx"
NIX = ["nix", "--extra-experimental-features", "nix-command flakes"]
# Two Nix calls and one `dotnet test` run: 2 * 600 + 900 s stays under
# the 45-minute timeout of the CI shard job that runs this file.
BUILD_TIMEOUT = 600
TEST_TIMEOUT = 900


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
        with tempfile.TemporaryDirectory() as scratch:
            copy = Path(scratch)
            env = {**child_env(tools), **(copy_solution(ROOT, copy) or {})}
            self.assertEqual(tools, env["PATH"])
            done = subprocess.run(
                [f"{tools}/dotnet", "test", SOLUTION],
                cwd=copy, capture_output=True, text=True, timeout=TEST_TIMEOUT, env=env,
            )
        self.assertEqual(0, done.returncode, (done.stdout + done.stderr)[-4000:])


if __name__ == "__main__":
    unittest.main()
