"""The requisite check of `lib/agent-platform-check.nix` fails when it cannot read the graph.

The check passes only when the platform package's own path and the .NET package's path are both
lines of the requisites file. A missing or unreadable file, or one that does not hold the
platform path, must fail it. The test runs the shell block between the `requisites-begin` and
`requisites-end` comments of the Nix text against fabricated requisites files, with the Nix
interpolations replaced by store-shaped paths.
A second class evaluates the flake itself (no build): the flake's check must name the path of
the flake's `agent-tools-dotnet` package and run the linked executable's `commands`, and the
platform package's derivation and the check's derivation must both reach that package's
derivation, so a flake that wires the check to another package, or a platform that does not
link the .NET package, fails here.
Run: just agent-workflow-tests
"""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

try:
    from . import accounts_sandbox
except ImportError:  # run directly: no parent package, and tests/ is sys.path[0]
    import accounts_sandbox

TIER = "integration"  # this module evaluates the flake

ROOT = Path(__file__).resolve().parent.parent
SYSTEMS = ("x86_64-linux", "aarch64-darwin")
EVAL_TIMEOUT = 1200
NIX = ["nix", "--extra-experimental-features", "nix-command flakes"]
CHECK = ROOT / "lib" / "agent-platform-check.nix"
PLATFORM = "/nix/store/" + "a" * 32 + "-agent-platform"
DOTNET = "/nix/store/" + "b" * 32 + "-agent-tools-dotnet"
OTHER = "/nix/store/" + "c" * 32 + "-python3-3.13"


def block():
    text = CHECK.read_text(encoding="utf-8")
    found = re.search(r"^[ \t]*# requisites-begin\n(.*?)^[ \t]*# requisites-end\n", text, re.S | re.M)
    assert found, "lib/agent-platform-check.nix has no requisites-begin/requisites-end block"
    code = found.group(1)
    code = code.replace('${builtins.unsafeDiscardStringContext "${dotnet}"}', DOTNET)
    return code.replace("${platform}", PLATFORM)


def run(requisites):
    """The exit status of the block with TMPDIR holding `requisites` (a list of lines, or None)."""
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "platform-requisites"
        if requisites is not None:
            target.write_text("\n".join(requisites) + "\n", encoding="utf-8")
        env = {**os.environ, "TMPDIR": tmp}
        done = subprocess.run(
            ["bash", "-c", "set -e\n" + block()], env=env, capture_output=True, text=True, check=False
        )
        return done.returncode, done.stderr


class RequisiteCheckTest(unittest.TestCase):
    def test_a_graph_with_the_platform_and_dotnet_passes(self):
        self.assertEqual(0, run([PLATFORM, DOTNET, OTHER])[0])

    def test_a_graph_without_dotnet_fails(self):
        status, message = run([PLATFORM, OTHER])
        self.assertEqual(1, status)
        self.assertIn("agent-tools-dotnet is not a requisite of agent-platform", message)

    def test_a_missing_graph_file_fails(self):
        self.assertEqual(1, run(None)[0])

    def test_an_empty_graph_fails(self):
        self.assertEqual(1, run([])[0])

    def test_a_graph_without_the_platform_path_fails_even_with_dotnet_present(self):
        self.assertEqual(1, run([DOTNET, OTHER])[0])

    def test_the_platform_path_must_be_a_whole_line(self):
        self.assertEqual(1, run([PLATFORM + "-extra", DOTNET, OTHER])[0])
        self.assertEqual(1, run(["x" + PLATFORM, DOTNET, OTHER])[0])


class ExecutableCheckTest(unittest.TestCase):
    """The block between `exe-begin` and `exe-end` accepts only the intended package's bin/agent-tools."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.platform = self.tmp / "platform"
        self.dotnet = self.tmp / "dotnet"
        self.other = self.tmp / "other"
        for package in (self.dotnet, self.other):
            (package / "bin").mkdir(parents=True)
            executable = package / "bin" / "agent-tools"
            executable.write_text("#!/bin/sh\necho forge-issue\n", encoding="utf-8")
            executable.chmod(0o755)
        (self.platform / "libexec/agent-platform").mkdir(parents=True)
        self.exe = self.platform / "libexec/agent-platform/agent-tools"

    def run_block(self):
        text = CHECK.read_text(encoding="utf-8")
        found = re.search(r"^[ \t]*# exe-begin\n(.*?)^[ \t]*# exe-end\n", text, re.S | re.M)
        assert found, "lib/agent-platform-check.nix has no exe-begin/exe-end block"
        code = found.group(1).replace('${builtins.unsafeDiscardStringContext "${dotnet}"}', str(self.dotnet))
        code = code.replace("${platform}", str(self.platform))
        return subprocess.run(["bash", "-c", "set -e\n" + code], capture_output=True, text=True, check=False)

    def test_a_link_to_the_intended_package_passes(self):
        self.exe.symlink_to(self.dotnet / "bin/agent-tools")

        self.assertEqual(0, self.run_block().returncode)

    def test_a_link_to_another_package_that_lists_the_commands_fails(self):
        self.exe.symlink_to(self.other / "bin/agent-tools")

        done = self.run_block()

        self.assertEqual(1, done.returncode)
        self.assertIn("not a link to the agent-tools-dotnet package's bin/agent-tools", done.stderr)

    def test_a_stale_executable_file_at_the_path_fails(self):
        self.exe.write_text("#!/bin/sh\necho forge-issue\n", encoding="utf-8")
        self.exe.chmod(0o755)

        self.assertEqual(1, self.run_block().returncode)

    def test_a_missing_executable_fails(self):
        self.assertEqual(1, self.run_block().returncode)


def nix(*args):
    done = subprocess.run(
        list(args),
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=EVAL_TIMEOUT,
        env=accounts_sandbox.unsandboxed_environment(),
    )
    if done.returncode != 0:
        raise AssertionError(f"{' '.join(args)} failed:\n{done.stderr[-4000:]}")
    return done.stdout


def evaluation_command(attribute):
    # --no-eval-cache: with a warm evaluation cache, Nix can fail to decode the derivation string
    # context of a cached string value (this check's buildCommand) and raises "Bad String Context
    # element". The flag skips the cache read, so the evaluation does not depend on cache state.
    return [*NIX, "eval", "--no-eval-cache", "--raw", f"{ROOT}#{attribute}"]


def evaluate(attribute):
    return nix(*evaluation_command(attribute))


class FlakeWiringTest(unittest.TestCase):
    """The real flake outputs, evaluated and never built."""

    def test_every_evaluation_skips_the_evaluation_cache(self):
        received = []
        original = globals()["nix"]
        globals()["nix"] = lambda *args: received.append(list(args)) or ""
        try:
            evaluate("packages.x.y")
        finally:
            globals()["nix"] = original
        self.assertEqual(1, len(received))
        self.assertIn("--no-eval-cache", received[0])

    def test_the_check_names_the_flakes_dotnet_package_and_the_platform_closure_holds_it(self):
        for system in SYSTEMS:
            with self.subTest(system=system):
                dotnet_out = evaluate(f"packages.{system}.agent-tools-dotnet.outPath")
                dotnet_drv = evaluate(f"packages.{system}.agent-tools-dotnet.drvPath")
                platform_out = evaluate(f"packages.{system}.agent-platform.outPath")
                platform_drv = evaluate(f"packages.{system}.agent-platform.drvPath")
                check_drv = evaluate(f"checks.{system}.agent-platform.drvPath")
                script = evaluate(f"checks.{system}.agent-platform.buildCommand")
                lines = script.splitlines()
                self.assertTrue(
                    any(f"grep -qxF {dotnet_out} " in line and "|| status=$?" in line for line in lines),
                    f"the check does not look for {dotnet_out}",
                )
                self.assertTrue(
                    any(f"grep -qxF {platform_out} " in line for line in lines),
                    f"the check does not require {platform_out}",
                )
                self.assertTrue(
                    any('"$exe" commands' in line for line in lines),
                    "the check does not run the linked executable's commands",
                )
                for name, drv in (("platform package", platform_drv), ("platform check", check_drv)):
                    closure = nix("nix-store", "--query", "--requisites", drv).split()
                    self.assertTrue(dotnet_drv in closure, f"the {name} derivation does not reach {dotnet_drv}")


if __name__ == "__main__":
    unittest.main()
