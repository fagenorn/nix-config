"""The `.NET Solution` job of `.github/workflows/ci.yaml` and Nix Eval's cache restore.

Pins the job's steps as written (the package build, the tests check and the planted
formatter proof that expects exit 1 and the verdict line), its attribute lines (hard
timeout, runner, the condition that runs it on every event but the schedule), that
only a push saves the Nix store, that Nix Eval restores the same key and prefix and
never saves, and that the job is the fourth required context. It also pins that the
tools-path integration test, which `just test-touched` leaves out, runs in a required job
and that its own limits fit that job's timeout.
"""

import ast
import os
import re
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery.suite_patterns import directory_listing, expand
from agent_tools.delivery.suite_runner import SUITE_RECIPE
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
RUN_RE = re.compile(r"^(\s*)(?:-\s+)?run:\s*(.*)$")
VALUE_OPTIONS = ("--jobs", "--changed-since", "--proof-base", "--results")


def run_commands(key, path):
    """The lines the job's `run:` entries execute: a one-line value, or the lines of a `|` or `>` block."""
    lines = job_body(key, path).splitlines()
    commands = []
    for number, line in enumerate(lines):
        run = RUN_RE.match(line)
        if run is None:
            continue
        if run.group(2) not in ("|", ">", "|-", ">-"):
            commands.append(run.group(2))
            continue
        for body in lines[number + 1:]:
            if body.strip() and len(body) - len(body.lstrip()) <= len(run.group(1)):
                break
            commands.append(body.strip())
    return commands


def runs_the_recipe(tokens, index):
    """True when `just agent-workflow-tests` at `index` is what the command executes: after any `NAME=value`
    assignments it is the command itself, or follows `nix shell ... --command`, so an `echo` of it is not."""
    prefix = tokens[:index]
    while prefix and re.fullmatch(r"\w+=\S*", prefix[0]):
        prefix = prefix[1:]
    return not prefix or (prefix[:2] == ["nix", "shell"] and prefix[-1] == "--command")


def suite_entries_run(command):
    """The member entries a `just agent-workflow-tests` call that `command` executes passes, options left out;
    None when it executes none (one that only prints or quotes it counts for nothing)."""
    if "agent-workflow-tests" not in command:
        return None
    tokens = shlex.split(command.rstrip("\\ "))
    for index in range(len(tokens) - 1):
        if tokens[index:index + 2] != ["just", "agent-workflow-tests"] or not runs_the_recipe(tokens, index):
            continue
        entries, skip = [], False
        for token in tokens[index + 2:]:
            if token in ("&&", "||", ";", "|"):
                break
            if skip:
                skip = False
            elif token in VALUE_OPTIONS:
                skip = True
            elif not token.startswith("--"):
                entries.append(token)
        return entries
    return None


def suite_jobs_running(member, path=WORKFLOW, justfile_text=None):
    """The jobs of the workflow whose `run:` command of `just agent-workflow-tests` selects `member`, by job key.

    The runner gets the call's entries first, then the recipe's own, and expands them together.
    """
    justfile = justfile_text or (REPO_ROOT / "justfile").read_text(encoding="utf-8")
    lines = justfile.splitlines()
    start = lines.index(SUITE_RECIPE)
    runner = lines[start + 1].split("agent_tools.delivery.suite_runner", 1)[1].removesuffix(" \\")
    recipe = [token for token in shlex.split(runner) if not token.startswith("{{")]
    continuation = []
    for line in lines[start + 2:]:
        if not line.startswith("  "):
            break
        continuation.append(line.strip().removesuffix(" \\"))
    recipe.extend(shlex.split(" ".join(continuation)))
    jobs = []
    for key in job_blocks(path):
        for command in run_commands(key, path):
            entries = suite_entries_run(command)
            if entries is not None and member in expand([*entries, *recipe], directory_listing(REPO_ROOT)):
                jobs.append(key)
                break
    return jobs


def timeout_seconds(source):
    """The `timeout=` of every `subprocess.run` call the module's `test_*` methods reach, in order, a call
    that a helper method (`self.name()`) or a module function makes counted once for each time it is called:
    a literal or a module-level integer constant, None for a call that passes no timeout.
    A call (or helper call) inside a loop or comprehension raises ValueError: its repeat count is not read."""
    tree = ast.parse(source)
    constants = {target.id: node.value.value for node in tree.body if isinstance(node, ast.Assign)
                 and isinstance(node.value, ast.Constant) for target in node.targets
                 if isinstance(target, ast.Name)}
    functions = {node.name: node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}

    def reached(function):
        for loop in ast.walk(function):
            if isinstance(loop, (ast.For, ast.AsyncFor, ast.While, ast.ListComp, ast.SetComp,
                                 ast.DictComp, ast.GeneratorExp)):
                for node in ast.walk(loop):
                    if isinstance(node, ast.Call):
                        name = ast.unparse(node.func)
                        if name == "subprocess.run" or name.removeprefix("self.") in functions:
                            raise ValueError(f"line {node.lineno}: a repeated call has no bound this reader can sum")
        seconds = []
        calls = sorted((n for n in ast.walk(function) if isinstance(n, ast.Call)),
                       key=lambda n: (n.lineno, n.col_offset))
        for call in calls:
            name = ast.unparse(call.func)
            if name == "subprocess.run":
                value = next((k.value for k in call.keywords if k.arg == "timeout"), None)
                seconds.append(constants[value.id] if isinstance(value, ast.Name)
                               else getattr(value, "value", None))
            elif name.removeprefix("self.") in functions and function is not functions[name.removeprefix("self.")]:
                seconds.extend(reached(functions[name.removeprefix("self.")]))
        return seconds

    return [limit for name, function in functions.items() if name.startswith("test_")
            for limit in reached(function)]


class DotnetToolsPathTestRunsOnlineTest(unittest.TestCase):
    def test_a_required_job_runs_the_tools_path_test_on_every_pull_request(self):
        """Checks the test module's own reader, which the criteria use to measure where and within what limit the tools-path test runs. It reads no code under change, so it passes before and after; it keeps that measuring logic honest."""
        jobs = suite_jobs_running(TOOLS_PATH_TEST)
        self.assertEqual(["agent-workflow-tests-shard"], jobs)
        self.assertEqual("github.event_name != 'schedule'", job_if_expression(jobs[0], WORKFLOW))
        gate = job_blocks(WORKFLOW)[required_jobs()["Agent Workflow Tests"][1]]
        self.assertIn(f"    needs: {jobs[0]}", gate)
        self.assertIn("Agent Workflow Tests", required_contexts())

    def test_only_a_run_command_that_selects_the_member_counts_as_running_it(self):
        """Checks the test module's own reader, which the criteria use to measure where and within what limit the tools-path test runs. It reads no code under change, so it passes before and after; it keeps that measuring logic honest."""
        workflow = (
            "name: t\njobs:\n"
            "  named-only:\n    steps:\n      - name: Run just agent-workflow-tests\n        run: echo nothing\n"
            "  options:\n    steps:\n      - run: nix shell --command just agent-workflow-tests --jobs 2\n"
            "  left-out:\n    steps:\n      - run: |\n          echo start\n"
            f"          just agent-workflow-tests '!{TOOLS_PATH_TEST}'\n"
            "  printed:\n    steps:\n      - run: echo just agent-workflow-tests\n"
            "      - run: echo nix shell --command just agent-workflow-tests\n"
            "  other-recipe:\n    steps:\n      - run: just agent-workflow-tests-on-dotnet\n"
        )
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch, "ci.yaml")
            path.write_text(workflow, encoding="utf-8")
            self.assertEqual(["options"], suite_jobs_running(TOOLS_PATH_TEST, path))

    def test_the_tools_path_tests_own_limits_fit_the_timeout_of_the_job_that_runs_it(self):
        """Checks the test module's own reader, which the criteria use to measure where and within what limit the tools-path test runs. It reads no code under change, so it passes before and after; it keeps that measuring logic honest."""
        seconds = timeout_seconds((REPO_ROOT / TOOLS_PATH_TEST).read_text(encoding="utf-8"))
        self.assertGreater(len(seconds), 0)
        self.assertTrue(all(isinstance(limit, int) and limit > 0 for limit in seconds), seconds)
        job = job_body(suite_jobs_running(TOOLS_PATH_TEST)[0], WORKFLOW)
        minutes = int(re.search(r"^    timeout-minutes: (\d+)$", job, re.MULTILINE).group(1))
        self.assertLess(sum(seconds), minutes * 60)

    def test_a_call_with_a_larger_limit_than_the_job_allows_is_summed_in(self):
        """Checks the test module's own reader, which the criteria use to measure where and within what limit the tools-path test runs. It reads no code under change, so it passes before and after; it keeps that measuring logic honest."""
        source = ("BUILD_TIMEOUT = 600\nclass T:\n  def test_a(self):\n"
                  "    subprocess.run(a, timeout=BUILD_TIMEOUT)\n    subprocess.run(b, timeout=3600)\n"
                  "    subprocess.run(c, timeout=BUILD_TIMEOUT)\n")
        self.assertEqual([600, 3600, 600], timeout_seconds(source))

    def test_a_subprocess_call_without_a_timeout_is_read_as_unlimited(self):
        """Checks the test module's own reader, which the criteria use to measure where and within what limit the tools-path test runs. It reads no code under change, so it passes before and after; it keeps that measuring logic honest."""
        source = "class T:\n  def test_a(self):\n    subprocess.run(a, timeout=600)\n    subprocess.run(b)\n"
        self.assertEqual([600, None], timeout_seconds(source))

    def test_a_helper_called_twice_counts_its_limits_twice(self):
        """Checks the test module's own reader, which the criteria use to measure where and within what limit the tools-path test runs. It reads no code under change, so it passes before and after; it keeps that measuring logic honest."""
        source = ("class T:\n  def helper(self):\n    subprocess.run(a, timeout=600)\n"
                  "  def test_a(self):\n    self.helper()\n    self.helper()\n"
                  "    subprocess.run(b, timeout=900)\n"
                  "  def test_b(self):\n    subprocess.run(c, timeout=60)\n")
        self.assertEqual([600, 600, 900, 60], timeout_seconds(source))

    def test_an_exclusion_beside_the_runner_arguments_takes_the_member_out_of_the_job(self):
        """Checks the test module's own reader, which the criteria use to measure where and within what limit the tools-path test runs. It reads no code under change, so it passes before and after; it keeps that measuring logic honest."""
        text = (REPO_ROOT / "justfile").read_text(encoding="utf-8")
        runner = "{{args}} \\\n"
        self.assertIn(runner, text)
        left_out = text.replace(runner, "{{args}} '!" + TOOLS_PATH_TEST + "' \\\n", 1)
        self.assertEqual(["agent-workflow-tests-shard"], suite_jobs_running(TOOLS_PATH_TEST))
        self.assertEqual([], suite_jobs_running(TOOLS_PATH_TEST, justfile_text=left_out))

    def test_an_exclusion_on_the_same_line_as_another_takes_the_member_out_of_the_job(self):
        """Checks the test module's own reader: two exclusions on one recipe line reach the shell as two arguments."""
        text = (REPO_ROOT / "justfile").read_text(encoding="utf-8")
        line = "    '!tests/test_agent_tools_launchers.py' \\\n"
        self.assertIn(line, text)
        left_out = text.replace(line, line.replace(" \\\n", " '!" + TOOLS_PATH_TEST + "' \\\n"), 1)
        self.assertEqual([], suite_jobs_running(TOOLS_PATH_TEST, justfile_text=left_out))

    def test_a_subprocess_call_in_a_loop_is_refused_as_unbounded(self):
        """Checks the test module's own reader: a retry loop repeats a limit that one call site shows once."""
        looped = ("class T:\n  def helper(self):\n    subprocess.run(a, timeout=600)\n"
                  "  def test_a(self):\n    for _ in range(2):\n      self.helper()\n")
        with self.assertRaises(ValueError):
            timeout_seconds(looped)
        direct = ("class T:\n  def test_a(self):\n    while True:\n      subprocess.run(a, timeout=600)\n")
        with self.assertRaises(ValueError):
            timeout_seconds(direct)


if __name__ == "__main__":
    unittest.main()
