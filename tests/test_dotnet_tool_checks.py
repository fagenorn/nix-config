"""Where the .NET-driven suite members get the built `agent-tools` executable.

A member named `tests/test_*_on_dotnet.py` runs against the executable that
`AGENT_TOOLS_DOTNET` names. This module pins the local half in the justfile: the
suite recipe sets the variable from the `./result` that `just build` saved unless
the environment already has it, and the on-dotnet recipe runs those members.
"""

import re
import unittest
from pathlib import Path

TIER = "fast"  # this module reads the committed justfile

JUSTFILE = Path(__file__).resolve().parents[1] / "justfile"

SUITE_MEMBERS = [
    "'tests/test_*.py'",
    "'home/common/agent-skills/tests/test_*.py'",
    "home/common/agent-skills/evals/tests/test-run-eval-tree.sh",
    "'!tests/test_agent_tools_launchers.py'",
    "'!tests/test_claude_code_installed.py'",
    "'!tests/test_claude_permission_guard.py'",
    "'!tests/test_claude_permission_guard_own_files.py'",
    "'!tests/test_impeccable_installed.py'",
    "'!tests/test_promotion_installed.py'",
    "'!tests/test_omlx_configure.py'",
    "'!tests/test_engine_cut_sweep_daily.py'",
]
SAVED_BUILD_RECIPE = "agent-tools-dotnet-path"


def recipe_body(name: str) -> list[str]:
    """The indented body lines of the justfile recipe `name`."""
    lines = JUSTFILE.read_text().splitlines()
    header = re.compile(rf"^{re.escape(name)}(\s[^:]*)?:\s*$")
    start = next(i for i, line in enumerate(lines) if header.match(line)) + 1
    body = []
    for line in lines[start:]:
        if line and not line[0].isspace():
            break
        body.append(line)
    return body


class LocalRunner(unittest.TestCase):
    def test_the_local_runner_sets_the_tool_from_the_saved_build(self):
        body = recipe_body("agent-workflow-tests")
        runner = next(line for line in body if "suite_runner" in line)
        self.assertIn(
            'AGENT_TOOLS_DOTNET="${AGENT_TOOLS_DOTNET:-$('
            "{{just_executable()}} --justfile {{justfile()}} "
            f'{SAVED_BUILD_RECIPE})}}"',
            runner,
        )
        members = [line.strip().rstrip("\\").strip() for line in body[body.index(runner) + 1 :]]
        self.assertEqual([m for m in members if m], SUITE_MEMBERS)

        saved = "\n".join(recipe_body(SAVED_BUILD_RECIPE))
        self.assertIn("./result", saved)
        self.assertIn("-agent-tools-dotnet", saved)
        self.assertIn("/bin/agent-tools", saved)

        on_dotnet = "\n".join(recipe_body("agent-workflow-tests-on-dotnet"))
        self.assertIn("tests/test_*_on_dotnet.py", on_dotnet)
        self.assertIn("AGENT_TOOLS_DOTNET", on_dotnet)
        self.assertIn("AGENT_PLATFORM_TOOLS", on_dotnet)


if __name__ == "__main__":
    unittest.main()
