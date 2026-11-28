"""The requisite check of `lib/agent-platform-check.nix` fails when it cannot read the graph.

The check passes only when the platform package's own path is a line of the requisites file
and the .NET package's path is not. A missing or unreadable file, or one that does not hold the
platform path, must fail it. The test runs the shell block between the `requisites-begin` and
`requisites-end` comments of the Nix text against fabricated requisites files, with the Nix
interpolations replaced by store-shaped paths.
Run: just agent-workflow-tests
"""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

TIER = "fast"  # this module runs a shell block over temporary files

ROOT = Path(__file__).resolve().parent.parent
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
    def test_a_graph_with_the_platform_and_without_dotnet_passes(self):
        self.assertEqual(0, run([PLATFORM, OTHER])[0])

    def test_a_graph_holding_dotnet_fails(self):
        status, message = run([PLATFORM, DOTNET, OTHER])
        self.assertEqual(1, status)
        self.assertIn("agent-tools-dotnet is a requisite of agent-platform", message)

    def test_a_missing_graph_file_fails(self):
        self.assertEqual(1, run(None)[0])

    def test_an_empty_graph_fails(self):
        self.assertEqual(1, run([])[0])

    def test_a_graph_without_the_platform_path_fails_even_with_dotnet_absent(self):
        self.assertEqual(1, run([OTHER])[0])

    def test_the_platform_path_must_be_a_whole_line(self):
        self.assertEqual(1, run([PLATFORM + "-extra", OTHER])[0])
        self.assertEqual(1, run(["x" + PLATFORM, OTHER])[0])


if __name__ == "__main__":
    unittest.main()
