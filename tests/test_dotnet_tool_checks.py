"""Where the .NET-driven suite members get the built `agent-tools` executable.

A member named `tests/test_*_on_dotnet.py` runs against the executable that
`AGENT_TOOLS_DOTNET` names. This module pins the local half in the justfile: the
suite recipe sets the variable from the `./result` that `just build` saved unless
the environment already has it, and the on-dotnet recipe runs those members.
"""

import re
import unittest
from pathlib import Path

from tests.test_branch_protection import (
    REQUIRED_CONTEXTS,
    SHARD_JOB,
    WORKFLOW,
    job_blocks,
    job_if_expression,
    job_names,
    step_blocks,
    step_env,
    with_value,
)
from tests.test_dotnet_solution_job import (
    DOTNET_CACHE_KEY,
    DOTNET_CACHE_PREFIX,
    cache_problems,
    owned,
)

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


DOTNET_CHECK = "agent-workflow-tests-dotnet"
DOTNET_CHECK_NAME = "Agent Workflow Tests .NET"
ON_DOTNET_RECIPE = "agent-workflow-tests-on-dotnet"
EXCLUSION = "'!tests/test_*_on_dotnet.py'"
CHECK_STEPS = [
    "Checkout",
    "Install Nix",
    "Restore the .NET job's Nix store",
    "Build the .NET executable",
    "Print the executable's commands",
    "Run the .NET-driven agent workflow tests",
]


def jobs_where(predicate):
    """The ci.yaml job keys whose block satisfies `predicate`."""
    return {key for key, block in job_blocks(WORKFLOW).items() if predicate("\n".join(block))}


def restores_the_store(block):
    return f"primary-key: {DOTNET_CACHE_KEY}" in block


def sets_the_tool(block):
    return bool(re.search(r"AGENT_TOOLS_DOTNET=.*>>\s*\"\$GITHUB_ENV\"", block))


def runs_the_dotnet_members(block):
    return f"just {ON_DOTNET_RECIPE}" in block


class DotnetCheck(unittest.TestCase):
    def test_only_the_dotnet_check_restores_the_store_and_sets_the_tool(self):
        self.assertEqual({DOTNET_CHECK}, jobs_where(sets_the_tool))
        self.assertEqual({DOTNET_CHECK}, jobs_where(runs_the_dotnet_members))
        self.assertEqual(
            {DOTNET_CHECK, "dotnet-solution", "nix-eval"}, jobs_where(restores_the_store)
        )
        self.assertEqual(
            jobs_where(runs_the_dotnet_members),
            jobs_where(restores_the_store) & jobs_where(sets_the_tool),
        )

        shard = "\n".join(job_blocks(WORKFLOW)[SHARD_JOB])
        self.assertNotIn("nix-dotnet-", shard)
        self.assertNotIn("AGENT_TOOLS_DOTNET", shard)
        suite = step_blocks(SHARD_JOB, WORKFLOW)["Run agent workflow tests"]
        self.assertTrue(
            any(line.startswith("        run: ") and line.endswith(f" just agent-workflow-tests {EXCLUSION}")
                for line in suite)
        )

    def test_the_dotnet_check_restores_without_saving_builds_and_runs_the_demo(self):
        steps = step_blocks(DOTNET_CHECK, WORKFLOW)
        self.assertEqual(CHECK_STEPS, list(steps))
        dotnet_cache = step_blocks("dotnet-solution", WORKFLOW)["Restore and save the Nix store"]
        self.assertEqual([], cache_problems(steps["Restore the .NET job's Nix store"], dotnet_cache))
        self.assertEqual(DOTNET_CACHE_PREFIX, with_value(steps["Restore the .NET job's Nix store"], "restore-prefixes-first-match"))
        self.assertIn("          fetch-depth: 0", steps["Checkout"])
        self.assertIn("        uses: nixbuild/nix-quick-install-action@v36", steps["Install Nix"])

        build = "\n".join(owned(steps["Build the .NET executable"]))
        self.assertIn("'.#packages.x86_64-linux.agent-tools-dotnet'", build)
        self.assertIn('"AGENT_TOOLS_DOTNET=$exe" >> "$GITHUB_ENV"', build)
        self.assertIn("/bin/agent-tools", build)

        demo = "\n".join(owned(steps["Print the executable's commands"]))
        self.assertIn('"$AGENT_TOOLS_DOTNET" commands', demo)
        self.assertIn("tee", demo)
        self.assertIn("grep -qx forge-issue", demo)
        self.assertIn("DOTNET_CLI_TELEMETRY_OPTOUT=1", demo)

        run = steps["Run the .NET-driven agent workflow tests"]
        self.assertEqual(['SUITE_RUNNER_JOBS: "4"'], step_env(run))
        self.assertIn(
            "        run: WORKFLOW_POLICY_SURFACE=source nix shell --inputs-from . nixpkgs#just "
            f"nixpkgs#nodejs --command just {ON_DOTNET_RECIPE}",
            run,
        )

    def test_the_dotnet_check_is_not_a_required_context(self):
        attributes = [
            line for line in job_blocks(WORKFLOW)[DOTNET_CHECK]
            if line.startswith("    ") and not line.startswith("     ")
        ]
        self.assertEqual(
            [
                f"    name: {DOTNET_CHECK_NAME}",
                "    if: github.event_name != 'schedule'",
                "    runs-on: ubuntu-24.04",
                "    timeout-minutes: 20",
                "    steps:",
            ],
            attributes,
        )
        self.assertEqual("github.event_name != 'schedule'", job_if_expression(DOTNET_CHECK, WORKFLOW))
        self.assertEqual(DOTNET_CHECK, job_names(WORKFLOW)[DOTNET_CHECK_NAME])
        self.assertNotIn(DOTNET_CHECK_NAME, REQUIRED_CONTEXTS)


if __name__ == "__main__":
    unittest.main()
