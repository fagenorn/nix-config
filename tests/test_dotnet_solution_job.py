"""The `.NET Solution` job of `.github/workflows/ci.yaml` and Nix Eval's cache restore.

Pins the job's steps as written (the package build, the tests check and the planted
formatter proof that expects exit 1 and the verdict line), its attribute lines (hard
timeout, runner, the condition that runs it on every event but the schedule), that
only a push saves the Nix store, that Nix Eval restores the same key and prefix and
never saves, and that the job is the fourth required context. It also pins that the
tools-path integration test, which `just test-touched` leaves out, runs in a required job
and that its own limits fit that job's timeout.
"""

import fnmatch
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery.suite_runner import suite_members
from tests.test_dotnet_tools_path import BUILD_TIMEOUT, TEST_TIMEOUT
from tests.test_branch_protection import (
    REPO_ROOT,
    REQUIRED_CONTEXTS,
    CONFORMANCE_WORKFLOW,
    WORKFLOW,
    job_blocks,
    job_body,
    job_if_expression,
    required_contexts,
    required_jobs,
    step_blocks,
    trigger_block,
    with_value,
)

TIER = "fast"  # this module reads committed workflow files

DOTNET_JOB = "dotnet-solution"
DOTNET_CONTEXT = ".NET Solution"
DOTNET_CACHE_KEY = (
    "nix-dotnet-${{ runner.os }}-${{ hashFiles('flake.nix', 'flake.lock', 'lib/agent-tools.nix', "
    "'lib/agent-tools-dotnet.nix', 'dotnet/**', 'docs/guides/architecture.md') }}"
)
DOTNET_CACHE_PREFIX = "nix-dotnet-${{ runner.os }}-"
DOTNET_STEPS = [
    "Checkout",
    "Install Nix",
    "Restore and save the Nix store",
    "Build the .NET package",
    "Run the .NET tests",
    "Run the built executable",
    "Replay the claims parity corpus",
    "Root the build outputs and inputs",
    "Prove the formatter fails an unformatted file",
]
DOTNET_STORE_LIMIT = "4G"
DOTNET_ROOT_BUILDS = [
    ("package", ".#packages.x86_64-linux.agent-tools-dotnet"),
    ("package-inputs", ".#packages.x86_64-linux.agent-tools-dotnet.inputDerivation"),
    ("tests", ".#checks.x86_64-linux.agent-tools-dotnet-tests"),
    ("tests-inputs", ".#checks.x86_64-linux.agent-tools-dotnet-tests.inputDerivation"),
]
DOTNET_RUNS = {
    "Checkout": [
        "      - name: Checkout",
        "        uses: actions/checkout@v4",
    ],
    "Install Nix": [
        "      - name: Install Nix",
        "        uses: nixbuild/nix-quick-install-action@v36",
    ],
    "Restore and save the Nix store": [
        "      - name: Restore and save the Nix store",
        "        uses: nix-community/cache-nix-action@v7",
        "        with:",
        f"          primary-key: {DOTNET_CACHE_KEY}",
        f"          restore-prefixes-first-match: {DOTNET_CACHE_PREFIX}",
        "          save: ${{ github.event_name == 'push' }}",
        f"          gc-max-store-size-linux: {DOTNET_STORE_LIMIT}",
    ],
    "Build the .NET package": [
        "      - name: Build the .NET package",
        "        run: nix build --no-link '.#packages.x86_64-linux.agent-tools-dotnet'",
    ],
    "Run the .NET tests": [
        "      - name: Run the .NET tests",
        "        run: nix build --no-link --print-build-logs "
        "'.#checks.x86_64-linux.agent-tools-dotnet-tests'",
    ],
    "Run the built executable": [
        "      - name: Run the built executable",
        "        run: |",
        '          mkdir "$RUNNER_TEMP/dotnet-home"',
        "          exe=\"$(nix build --no-link --print-out-paths "
        "'.#packages.x86_64-linux.agent-tools-dotnet')/bin/agent-tools\"",
        '          HOME="$RUNNER_TEMP/dotnet-home" DOTNET_CLI_TELEMETRY_OPTOUT=1 '
        '"$exe" commands > "$RUNNER_TEMP/commands.txt"',
        '          grep -qx commands "$RUNNER_TEMP/commands.txt"',
    ],
    "Replay the claims parity corpus": [
        "      - name: Replay the claims parity corpus",
        "        run: |",
        "          exe=\"$(nix build --no-link --print-out-paths "
        "'.#packages.x86_64-linux.agent-tools-dotnet')/bin/agent-tools\"",
        "          code=0",
        "          python3 tests/claims_parity.py "
        "--only acquire,renew,release,park,status,usage,help,land/acquire/,land/release/,land/status/,land/refresh/,land/usage/,land/help/,land/acquire-wait/ "
        "--forge-claim \"$exe forge-claim\" > \"$RUNNER_TEMP/parity.txt\" || code=$?",
        '          cat "$RUNNER_TEMP/parity.txt"',
        '          test "$code" = 0',
        '          test "$(tail -n 1 "$RUNNER_TEMP/parity.txt")" = "parity: 107 cases, 0 differ"',
    ],
    "Root the build outputs and inputs": [
        "      - name: Root the build outputs and inputs",
        "        run: |",
        '          mkdir -p "$RUNNER_TEMP/gcroots"',
        *[
            f"          nix build --out-link \"$RUNNER_TEMP/gcroots/{name}\" '{attribute}'"
            for name, attribute in DOTNET_ROOT_BUILDS
        ],
    ],
    "Prove the formatter fails an unformatted file": [
        "      - name: Prove the formatter fails an unformatted file",
        "        run: |",
        "          PYTHONPATH=python python3 -m agent_tools.delivery.dotnet_format_lint "
        '--root "$GITHUB_WORKSPACE"',
        "          printf 'namespace AgentTools.Hosts;\\n\\npublic static class Planted\\n{\\n"
        "public static int Value => 1;\\n}\\n' > dotnet/Hosts/Planted.cs",
        "          code=0",
        "          PYTHONPATH=python python3 -m agent_tools.delivery.dotnet_format_lint "
        '--root "$GITHUB_WORKSPACE" 2> "$RUNNER_TEMP/format.err" || code=$?',
        '          cat "$RUNNER_TEMP/format.err"',
        '          test "$code" = 1',
        "          grep -qx 'dotnet-format-lint: dotnet format would change files' "
        '"$RUNNER_TEMP/format.err"',
    ],
}
NIX_RESTORE = "      - name: Restore the .NET job's Nix store"
NIX_EVALUATE = "      - name: Evaluate nixosConfigurations.anis-desktop"


def owned(step):
    """The step's own lines: its first, then each later one up to the first that is neither blank
    nor indented by eight spaces, blank lines dropped (`step_blocks` also appends later comments).
    """
    lines = [step[0]]
    for line in step[1:]:
        if line.strip() and not line.startswith("        "):
            break
        if line.strip():
            lines.append(line)
    return lines


def cache_problems(nix_restore, dotnet_cache, consumer="nix-eval"):
    """Why `consumer` (Nix Eval, or Conformance) would not restore the .NET job's store, or the
    job would not save it, or []."""
    problems = []
    for label, step in ((consumer, nix_restore), ("dotnet", dotnet_cache)):
        if with_value(step, "primary-key") != DOTNET_CACHE_KEY:
            problems.append(f"{label}: the primary key differs")
        if "        uses: nix-community/cache-nix-action@v7" not in step:
            problems.append(f"{label}: not the cache action")
        if "restore-prefixes-first-match" not in "".join(step) \
                or with_value(step, "restore-prefixes-first-match") != DOTNET_CACHE_PREFIX:
            problems.append(f"{label}: the restore prefix differs")
        if any(line.strip().startswith("restore:") for line in step):
            problems.append(f"{label}: the step sets restore")
    if with_value(nix_restore, "save") != "false":
        problems.append(f"{consumer} saves")
    if with_value(dotnet_cache, "save") != "${{ github.event_name == 'push' }}":
        problems.append("the dotnet job does not save only on a push")
    return problems


class DotnetSolutionJobTest(unittest.TestCase):
    def test_the_dotnet_job_builds_tests_and_proves_the_formatter(self):
        jobs = required_jobs()
        self.assertEqual((WORKFLOW, DOTNET_JOB), jobs[DOTNET_CONTEXT])
        steps = step_blocks(DOTNET_JOB, WORKFLOW)
        self.assertEqual(DOTNET_STEPS, list(steps))
        for name in DOTNET_STEPS:
            with self.subTest(step=name):
                self.assertEqual(DOTNET_RUNS[name], owned(steps[name]))
        attributes = [
            line for line in job_blocks(WORKFLOW)[DOTNET_JOB]
            if line.startswith("    ") and not line.startswith("     ")
        ]
        self.assertEqual(
            [
                "    name: .NET Solution",
                "    if: github.event_name != 'schedule'",
                "    runs-on: ubuntu-24.04",
                "    timeout-minutes: 20",
                "    steps:",
            ],
            attributes,
        )

    def test_nix_eval_restores_the_dotnet_jobs_store_cache(self):
        nix_restore = step_blocks("nix-eval", WORKFLOW)["Restore the .NET job's Nix store"]
        dotnet_cache = step_blocks(DOTNET_JOB, WORKFLOW)["Restore and save the Nix store"]
        self.assertEqual([], cache_problems(nix_restore, dotnet_cache))
        nix_eval = job_blocks(WORKFLOW)["nix-eval"]
        self.assertLess(nix_eval.index(NIX_RESTORE), nix_eval.index(NIX_EVALUATE))

    def test_conformance_restores_the_dotnet_jobs_store_cache(self):
        restore = step_blocks("conformance", CONFORMANCE_WORKFLOW)["Restore the .NET job's Nix store"]
        dotnet_cache = step_blocks(DOTNET_JOB, WORKFLOW)["Restore and save the Nix store"]
        self.assertEqual([], cache_problems(restore, dotnet_cache, "conformance"))
        renamed = [line.replace("nix-dotnet-", "nix-dotnet2-") for line in dotnet_cache]
        self.assertTrue(cache_problems(restore, renamed, "conformance"))

    def test_a_nix_eval_restore_that_does_not_restore_is_a_problem(self):
        nix_restore = step_blocks("nix-eval", WORKFLOW)["Restore the .NET job's Nix store"]
        dotnet_cache = step_blocks(DOTNET_JOB, WORKFLOW)["Restore and save the Nix store"]
        for line in ("          restore: false", "          restore: 'false'"):
            with self.subTest(line=line):
                mutated = list(nix_restore)
                mutated.insert(mutated.index("          save: false"), line)
                self.assertTrue(cache_problems(mutated, dotnet_cache))
        no_prefix = [line for line in nix_restore if "restore-prefixes-first-match" not in line]
        self.assertTrue(cache_problems(no_prefix, dotnet_cache))

    def test_the_saved_store_is_bounded_and_the_build_is_rooted(self):
        steps = step_blocks(DOTNET_JOB, WORKFLOW)
        cache = steps["Restore and save the Nix store"]
        self.assertEqual(DOTNET_STORE_LIMIT, with_value(cache, "gc-max-store-size-linux"))
        self.assertRegex(DOTNET_STORE_LIMIT, r"^[1-9][0-9]*[KMG]$")
        built = [
            line.split("'")[1] for name in ("Build the .NET package", "Run the .NET tests")
            for line in steps[name] if line.startswith("        run: nix build")
        ]
        roots = "\n".join(owned(steps["Root the build outputs and inputs"]))
        for attribute in built:
            with self.subTest(attribute=attribute):
                self.assertIn(f"nix build --out-link \"$RUNNER_TEMP/gcroots/", roots)
                self.assertIn(f"'{attribute}'", roots)
                self.assertIn(f"'{attribute}.inputDerivation'", roots)

    def test_the_replay_step_passes_only_on_exactly_the_recorded_case_count(self):
        script = "\n".join(line[10:] for line in owned(
            step_blocks(DOTNET_JOB, WORKFLOW)["Replay the claims parity corpus"])[2:])
        for last, code, passes in (
            ("parity: 107 cases, 0 differ", 0, True),
            ("parity: 106 cases, 0 differ", 0, False),
            ("parity: 107 cases, 1 differ", 1, False),
            ("parity: 107 cases, 0 differ", 1, False),
        ):
            with self.subTest(last=last, code=code), tempfile.TemporaryDirectory() as scratch:
                bin_dir = Path(scratch, "bin")
                bin_dir.mkdir()
                (bin_dir / "nix").write_text("#!/bin/sh\necho /nowhere\n")
                (bin_dir / "python3").write_text(f"#!/bin/sh\necho 'a/case: same'\necho '{last}'\nexit {code}\n")
                for tool in bin_dir.iterdir():
                    tool.chmod(0o755)
                done = subprocess.run(
                    ["bash", "-e", "-o", "pipefail", "-c", script], cwd=scratch, capture_output=True, text=True,
                    env={"PATH": f"{bin_dir}:{os.environ['PATH']}", "RUNNER_TEMP": scratch}, timeout=60,
                )
                self.assertEqual(passes, done.returncode == 0, done.stdout + done.stderr)

    def test_the_job_is_a_required_context(self):
        self.assertIn(DOTNET_CONTEXT, required_contexts())
        self.assertEqual(DOTNET_CONTEXT, REQUIRED_CONTEXTS[-1])

    def test_the_job_runs_on_pull_requests_and_pushes_but_not_the_schedule(self):
        self.assertEqual("github.event_name != 'schedule'",
                         job_if_expression(DOTNET_JOB, WORKFLOW))

    def test_the_push_trigger_is_main_only_so_no_tag_push_runs_the_job(self):
        self.assertEqual(
            ["    branches:", "      - main"],
            [line for line in trigger_block("push", WORKFLOW) if line.strip()],
        )


TOOLS_PATH_TEST = "tests/test_dotnet_tools_path.py"
SUITE_RUN_RE = re.compile(r"just agent-workflow-tests((?: '[^']*')*)\s*$")


def suite_jobs_running(member):
    """The jobs of `ci.yaml` whose `just agent-workflow-tests` run selects `member`, by job key."""
    justfile = (REPO_ROOT / "justfile").read_text(encoding="utf-8")
    suite = suite_members(justfile, REPO_ROOT)
    jobs = []
    for key in job_blocks(WORKFLOW):
        for line in job_body(key, WORKFLOW).splitlines():
            run = SUITE_RUN_RE.search(line)
            if run is None:
                continue
            left_out = [a.strip("'")[1:] for a in re.findall(r"'[^']*'", run.group(1)) if a.startswith("'!")]
            if member in suite and not any(fnmatch.fnmatchcase(member, g) for g in left_out):
                jobs.append(key)
    return jobs


class DotnetToolsPathTestRunsOnlineTest(unittest.TestCase):
    def test_a_required_job_runs_the_tools_path_test_on_every_pull_request(self):
        jobs = suite_jobs_running(TOOLS_PATH_TEST)
        self.assertEqual(["agent-workflow-tests-shard"], jobs)
        self.assertEqual("github.event_name != 'schedule'", job_if_expression(jobs[0], WORKFLOW))
        gate = job_blocks(WORKFLOW)[required_jobs()["Agent Workflow Tests"][1]]
        self.assertIn(f"    needs: {jobs[0]}", gate)
        self.assertIn("Agent Workflow Tests", required_contexts())

    def test_the_tools_path_tests_own_limits_fit_the_timeout_of_the_job_that_runs_it(self):
        source = (REPO_ROOT / TOOLS_PATH_TEST).read_text(encoding="utf-8")
        builds, tests = source.count("timeout=BUILD_TIMEOUT"), source.count("timeout=TEST_TIMEOUT")
        self.assertGreater(builds + tests, 0)
        job = job_body(suite_jobs_running(TOOLS_PATH_TEST)[0], WORKFLOW)
        minutes = int(re.search(r"^    timeout-minutes: (\d+)$", job, re.MULTILINE).group(1))
        self.assertLess(builds * BUILD_TIMEOUT + tests * TEST_TIMEOUT, minutes * 60)


if __name__ == "__main__":
    unittest.main()
