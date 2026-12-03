"""Where the .NET-driven suite members get the built `agent-tools` executable.

A member named `tests/test_*_on_dotnet.py` runs against the executable that
`AGENT_TOOLS_DOTNET` names. This module pins the local half in the justfile: each recipe that
starts the suite runner (the suite, `test-files`, `test-touched`) sets the variable from the
`./result` that `just build` saved unless the environment already has it, leaves it unset when
there is no saved build, and stops when the lookup fails; the on-dotnet recipe runs those members.
The recipes run for real through `just`, with `nix`, `nix-store` and the runner stubbed.
"""

import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import suite_runner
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

TIER = "integration"  # it runs the committed justfile's recipes through `just`, with the tools stubbed

JUSTFILE = Path(__file__).resolve().parents[1] / "justfile"
JUST = shutil.which("just")

SAVED_BUILD_RECIPE = "agent-tools-dotnet-path"
SAVED_PACKAGE = "/nix/store/0abc-agent-tools-dotnet-1.2"
SAVED_EXECUTABLE = f"{SAVED_PACKAGE}/bin/agent-tools"
# Every recipe that starts the suite runner, with the arguments it is called with.
RECIPES = {
    "agent-workflow-tests": [],
    "test-files": ["tests/test_a.py"],
    "test-touched": [],
}
UNSET = "<unset>"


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


def stub(path: Path, script: str) -> None:
    path.write_text("#!/bin/sh\n" + script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class LocalRunner(unittest.TestCase):
    def run_recipe(self, recipe, arguments, *, requisites=None, env=None):
        """Run `recipe` through just in a scratch directory; return the completed process and what
        the stubbed runner saw (`tools`, `dotnet`), or None when it never ran. `requisites`
        creates `./result` and is what the stubbed `nix-store` lists for it."""
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "bin").mkdir()
            (work / "out" / "bin").mkdir(parents=True)
            stub(work / "bin" / "nix", f"echo {work}/out\n")
            stub(work / "out" / "bin" / "verify-slot", 'while [ "$1" != "--" ]; do shift; done; shift; exec "$@"\n')
            stub(work / "bin" / "nix-store", f'cat "{work}/requisites.txt"\n')
            # The saved build is looked up in the justfile's own directory, so the recipe runs from a copy there.
            shutil.copy(JUSTFILE, work / "justfile")
            seen = work / "seen"
            stub(work / "bin" / "python3",
                 f'printf "tools=%s\\ndotnet=%s\\n" "$AGENT_PLATFORM_TOOLS" "${{AGENT_TOOLS_DOTNET-{UNSET}}}" > "{seen}"\n')
            if requisites is not None:
                (work / "result").write_text("", encoding="utf-8")
                (work / "requisites.txt").write_text("".join(f"{line}\n" for line in requisites), encoding="utf-8")
            done = subprocess.run(
                [JUST, "--justfile", str(work / "justfile"), recipe, *arguments],
                cwd=work, capture_output=True, text=True, timeout=120, check=False,
                env={"PATH": f"{work}/bin:{Path(JUST).parent}:/usr/bin:/bin", "HOME": str(work), **(env or {})})
            ran = dict(line.split("=", 1) for line in seen.read_text().splitlines()) if seen.exists() else None
            return done, ran

    def test_each_runner_recipe_sets_the_tool_from_the_saved_build(self):
        requisites = ["/nix/store/0aaa-other-3.1", SAVED_PACKAGE]
        for recipe, arguments in RECIPES.items():
            with self.subTest(recipe=recipe):
                done, ran = self.run_recipe(recipe, arguments, requisites=requisites)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(ran["dotnet"], SAVED_EXECUTABLE)
                self.assertTrue(ran["tools"].endswith("/out/bin"), ran)

    def test_a_value_the_environment_already_has_is_kept(self):
        requisites = [SAVED_PACKAGE]
        for recipe, arguments in RECIPES.items():
            with self.subTest(recipe=recipe):
                done, ran = self.run_recipe(recipe, arguments, requisites=requisites,
                                            env={"AGENT_TOOLS_DOTNET": "/given/agent-tools"})
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(ran["dotnet"], "/given/agent-tools")

    def test_without_a_saved_build_the_runner_has_no_tool_variable(self):
        # The CI shard's case: no ./result, and the exclusion argument that leaves the .NET members out.
        for recipe, arguments in RECIPES.items():
            with self.subTest(recipe=recipe):
                done, ran = self.run_recipe(recipe, arguments + (["!tests/test_*_on_dotnet.py"] if recipe != "test-touched" else []))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(ran["dotnet"], UNSET)

    def test_a_failed_lookup_stops_the_recipe_before_the_runner_starts(self):
        for label, requisites in (("none", ["/nix/store/0aaa-other-3.1"]),
                                  ("two", [SAVED_PACKAGE, "/nix/store/0bbb-agent-tools-dotnet-1.3"])):
            for recipe, arguments in RECIPES.items():
                with self.subTest(requisites=label, recipe=recipe):
                    done, ran = self.run_recipe(recipe, arguments, requisites=requisites)
                    self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertIn("expected exactly one agent-tools-dotnet path", done.stderr)
                    self.assertIsNone(ran)

    def test_a_dotnet_member_is_a_member_of_the_suite_by_its_name(self):
        member = "tests/test_representative_on_dotnet.py"
        members = suite_runner.suite_members(JUSTFILE.read_text(), [member])
        self.assertIn(member, members)

    def test_the_saved_build_lookup_and_the_on_dotnet_recipe_exist(self):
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
