"""Module-interface seam for agent_tools.system.siblings (#177 D5, D9, D15)."""

import os
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

from agent_tools.system import siblings


class SiblingArgvTest(unittest.TestCase):
    def argv_under(self, isolated):
        with mock.patch.object(siblings.sys, "flags",
                               types.SimpleNamespace(isolated=isolated)):
            return siblings.sibling_argv("project_contract.resolve_project")

    def test_a_non_isolated_caller_runs_its_sibling_without_isolation(self):
        self.assertEqual(self.argv_under(0),
                         [sys.executable, "-m", "agent_tools.project_contract.resolve_project"])

    def test_an_isolated_caller_runs_its_sibling_isolated(self):
        self.assertEqual(self.argv_under(1),
                         [sys.executable, "-I", "-m", "agent_tools.project_contract.resolve_project"])

    def test_the_argv_runs_the_named_package_module(self):
        completed = subprocess.run(
            [*siblings.sibling_argv("delivery.diff_scope"), "--help"],
            capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(completed.stdout.startswith("usage: diff-scope "),
                        completed.stdout[:200])


class PlatformArgvTest(unittest.TestCase):
    def test_a_dotnet_row_runs_the_named_dotnet_tool_and_an_installed_package_runs_the_rows_launcher(self):
        self.assertEqual(siblings.platform_argv("forge-claim", "delivery.diff_scope", {}),
                         siblings.sibling_argv("delivery.diff_scope"))
        self.assertEqual(
            siblings.platform_argv("forge-claim", "dotnet", {"AGENT_TOOLS_DOTNET": "/x/agent-tools"}),
            ["/x/agent-tools", "forge-claim"])
        with self.assertRaises(siblings.DotnetToolUnset):
            siblings.platform_argv("forge-claim", "dotnet", {})
        with self.assertRaises(siblings.DotnetToolUnset):
            siblings.platform_argv("forge-claim", "dotnet", {"AGENT_TOOLS_DOTNET": ""})
        with tempfile.TemporaryDirectory() as tmp:
            package = os.path.join(tmp, "pkg")
            os.makedirs(os.path.join(package, "bin"))
            os.makedirs(os.path.join(package, "share", "agent-platform"))
            launcher = os.path.join(package, "bin", "forge-claim")
            with open(launcher, "w") as handle:
                handle.write("#!/bin/sh\n")
            os.chmod(launcher, 0o755)
            environ = {"AGENT_PLATFORM_ROOT": os.path.join(package, "share", "agent-platform")}
            for row in ("delivery.diff_scope", "dotnet"):
                self.assertEqual(siblings.platform_argv("forge-claim", row, environ), [launcher])
            # A source run that sets the root but holds no launcher is not installed.
            self.assertEqual(siblings.platform_argv("other", "delivery.diff_scope", environ),
                             siblings.sibling_argv("delivery.diff_scope"))

    def test_a_source_manifest_root_does_not_select_an_unrelated_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "home", "bin"))
            root = os.path.join(tmp, "home", "common", "agent-skills")
            os.makedirs(root)
            stray = os.path.join(tmp, "home", "bin", "forge-claim")
            with open(stray, "w") as handle:
                handle.write("#!/bin/sh\n")
            os.chmod(stray, 0o755)
            environ = {"AGENT_PLATFORM_ROOT": root, "AGENT_TOOLS_DOTNET": "/x/agent-tools"}
            self.assertEqual(siblings.platform_argv("forge-claim", "delivery.diff_scope", environ),
                             siblings.sibling_argv("delivery.diff_scope"))
            self.assertEqual(siblings.platform_argv("forge-claim", "dotnet", environ),
                             ["/x/agent-tools", "forge-claim"])


if __name__ == "__main__":
    unittest.main()
