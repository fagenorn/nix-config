"""The `.NET Solution` job of `.github/workflows/ci.yaml` and Nix Eval's cache restore.

Pins the job's steps as written (the package build, the tests check and the planted
formatter proof that expects exit 1 and the verdict line), its attribute lines (hard
timeout, runner, the condition that runs it on every event but the schedule), that
only a push saves the Nix store, that Nix Eval restores the same key and prefix and
never saves, and that the job is the fourth required context. It also pins that every
member `just test-touched` leaves out runs in a required job (the `_on_dotnet` members in
the `Agent Workflow Tests .NET` shards, the rest in the plain shards) and that the
tools-path integration test's own limits fit the timeout of the job that runs it.
"""

import contextlib
import importlib
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery.local_suite import local_members, online_only_entries
from agent_tools.delivery.suite_patterns import directory_listing, expand
from agent_tools.delivery.suite_runner import SUITE_RECIPE, suite_members
from tests import test_dotnet_tools_path
from tests.test_branch_protection import (
    REPO_ROOT,
    REQUIRED_CONTEXTS,
    CONFORMANCE_WORKFLOW,
    DOTNET_FINAL_JOB_NAME,
    DOTNET_SHARD_JOB,
    SHARD_JOB,
    WORKFLOW,
    job_blocks,
    job_body,
    dotnet_final_job_problems,
    dotnet_shard_job_problems,
    job_if_expression,
    required_contexts,
    required_jobs,
    shard_job_problems,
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
# A commit of `main` (the pull request's base line, the generation hosts roll back to) that holds the Python
# forge-claim and its fake-clock launcher: the replay's previous generation is read from it, never from the tree.
PREVIOUS_GENERATION = "90caf164289fa777eb841608b1d41a7fab337386"
PREVIOUS_FORGE_CLAIM = (
    "\"$(command -v env) PYTHONPATH=$RUNNER_TEMP/previous/python "
    "$(command -v python3) $RUNNER_TEMP/previous/tests/claims_parity_clock.py\"")
# The last commit that held the Python owner-actions: the owner-actions replay's previous generation is built from
# its python/. It is older than the forge-claim pin, whose tree no longer holds that module.
PREVIOUS_OWNER_ACTIONS_GENERATION = "67eeeda7fdc792790ae4893d65f81498da08f096"
PREVIOUS_OWNER_ACTIONS = (
    "\"$(command -v env) PYTHONPATH=$RUNNER_TEMP/previous-owner-actions/python "
    "$(command -v python3) -m agent_tools.claims.owner_actions\"")
# The step fetches and archives the two pinned commits only: the forge-claim generation with its launcher, then the
# owner-actions one.
PINNED_GIT_CALLS = [
    f"fetch --no-tags --depth 1 origin {PREVIOUS_GENERATION}",
    f"archive --format=tar {PREVIOUS_GENERATION} python tests/claims_parity_clock.py",
    f"fetch --no-tags --depth 1 origin {PREVIOUS_OWNER_ACTIONS_GENERATION}",
    f"archive --format=tar {PREVIOUS_OWNER_ACTIONS_GENERATION} python",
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
        f"          previous={PREVIOUS_GENERATION}",
        '          git fetch --no-tags --depth 1 origin "$previous"',
        '          mkdir "$RUNNER_TEMP/previous"',
        '          git archive --format=tar "$previous" python tests/claims_parity_clock.py '
        '| tar -x -C "$RUNNER_TEMP/previous"',
        f"          previous_owner_actions={PREVIOUS_OWNER_ACTIONS_GENERATION}",
        '          git fetch --no-tags --depth 1 origin "$previous_owner_actions"',
        '          mkdir "$RUNNER_TEMP/previous-owner-actions"',
        '          git archive --format=tar "$previous_owner_actions" python '
        '| tar -x -C "$RUNNER_TEMP/previous-owner-actions"',
        "          code=0",
        "          python3 tests/claims_parity.py "
        "--only acquire,renew,release,park,status,usage,help,land/acquire/,land/release/,land/status/,land/refresh/,land/usage/,land/help/,land/acquire-wait/,land/forget/,land/hold/,owner-actions/,rollback/ "
        "--forge-claim \"$exe forge-claim\" --owner-actions \"$exe owner-actions\" "
        f"--previous-forge-claim {PREVIOUS_FORGE_CLAIM} --previous-owner-actions {PREVIOUS_OWNER_ACTIONS} "
        "> \"$RUNNER_TEMP/parity.txt\" || code=$?",
        '          cat "$RUNNER_TEMP/parity.txt"',
        '          test "$code" = 0',
        '          test "$(tail -n 1 "$RUNNER_TEMP/parity.txt")" = "parity: 188 cases, 0 differ"',
        "          code=0",
        "          python3 tests/claims_parity.py --only owner-action/ "
        "--forge-claim \"$exe forge-claim\" > \"$RUNNER_TEMP/parity-owner-action.txt\" || code=$?",
        '          cat "$RUNNER_TEMP/parity-owner-action.txt"',
        '          test "$code" = 0',
        '          test "$(tail -n 1 "$RUNNER_TEMP/parity-owner-action.txt")" = "parity: 71 cases, 0 differ"',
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


def make_stand_ins(scratch, stand_ins):
    """Write each stand-in command (name -> script text) into `scratch/bin`, runnable; return that directory."""
    bin_dir = Path(scratch, "bin")
    bin_dir.mkdir()
    for name, text in stand_ins.items():
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    return bin_dir


def run_replay(script, scratch, stand_ins):
    """Run the replay `script` with `scratch/bin` ahead of the host PATH, after checking that every stand-in
    name resolves on that PATH to its file there and so runs, never to a real tool of the host: a stand-in the
    shell cannot run (a directory mounted without exec rights, a sandbox) fails the test naming it."""
    bin_dir = Path(scratch, "bin")
    path = f"{bin_dir}:{os.environ['PATH']}"
    for name in stand_ins:
        found = shutil.which(name, path=path)
        if found != str(bin_dir / name):
            raise AssertionError(
                f"the stand-in {name} cannot run ({bin_dir / name} is not executable here), so the shell would "
                f"run {found or 'no command'} instead")
    return subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", script], cwd=scratch, capture_output=True, text=True,
        env={"PATH": path, "RUNNER_TEMP": scratch}, timeout=60)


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
        # (last line and exit of the claim run, last line and exit of the owner-action run, whether the step passes)
        for claims, owner, passes in (
            (("parity: 188 cases, 0 differ", 0), ("parity: 71 cases, 0 differ", 0), True),
            (("parity: 187 cases, 0 differ", 0), ("parity: 71 cases, 0 differ", 0), False),
            (("parity: 188 cases, 1 differ", 1), ("parity: 71 cases, 0 differ", 0), False),
            (("parity: 188 cases, 0 differ", 1), ("parity: 71 cases, 0 differ", 0), False),
            (("parity: 188 cases, 0 differ", 0), ("parity: 70 cases, 0 differ", 0), False),
            (("parity: 188 cases, 0 differ", 0), ("parity: 71 cases, 1 differ", 1), False),
            (("parity: 188 cases, 0 differ", 0), ("parity: 71 cases, 0 differ", 1), False),
            (("parity: 188 cases, 0 differ", 0), ("parity: 188 cases, 0 differ", 0), False),
        ):
            with self.subTest(claims=claims, owner=owner), tempfile.TemporaryDirectory() as scratch:
                stand_ins = {
                    "nix": "#!/bin/sh\necho /nowhere\n",
                    "git": "#!/bin/sh\necho \"$*\" >> \"$RUNNER_TEMP/git.log\"\n"
                           "case \"$1\" in archive) tar -cf - -T /dev/null;; esac\n",
                    "python3": "#!/bin/sh\necho 'a/case: same'\n"
                               f"case \"$*\" in\n  *--only\\ owner-action/\\ *) echo '{owner[0]}'; exit {owner[1]};;\n"
                               f"  *) echo '{claims[0]}'; exit {claims[1]};;\nesac\n",
                }
                make_stand_ins(scratch, stand_ins)
                done = run_replay(script, scratch, stand_ins)
                self.assertEqual(passes, done.returncode == 0, done.stdout + done.stderr)
                self.assertEqual(Path(scratch, "git.log").read_text().splitlines(), PINNED_GIT_CALLS)

    def test_a_replay_stand_in_the_shell_cannot_run_fails_the_test_naming_it(self):
        script = "\n".join(line[10:] for line in owned(
            step_blocks(DOTNET_JOB, WORKFLOW)["Replay the claims parity corpus"])[2:])
        for broken in ("nix", "git", "python3"):
            with self.subTest(stand_in=broken), tempfile.TemporaryDirectory() as scratch:
                stand_ins = {name: "#!/bin/sh\nexit 0\n" for name in ("nix", "git", "python3")}
                bin_dir = make_stand_ins(scratch, stand_ins)
                (bin_dir / broken).chmod(0o644)
                with self.assertRaisesRegex(AssertionError, f"the stand-in {broken} cannot run"):
                    run_replay(script, scratch, stand_ins)
                self.assertFalse(Path(scratch, "git.log").exists())  # nothing ran, the real tool included

    def test_the_rollback_replay_reads_the_previous_forge_claim_from_a_pinned_main_commit(self):
        sha = PREVIOUS_GENERATION
        script = "\n".join(line[10:] for line in owned(
            step_blocks(DOTNET_JOB, WORKFLOW)["Replay the claims parity corpus"])[2:])
        self.assertIn(f"previous={sha}\n", script)
        self.assertNotIn("python3 tests/claims_parity_clock.py", script)  # never the tree's launcher
        self.assertEqual(1, script.count("--previous-forge-claim "))
        self.assertIn(f"--previous-forge-claim {PREVIOUS_FORGE_CLAIM} ", script)
        self.assertIn(f"previous_owner_actions={PREVIOUS_OWNER_ACTIONS_GENERATION}\n", script)
        self.assertEqual(1, script.count("--previous-owner-actions "))
        self.assertIn(f"--previous-owner-actions {PREVIOUS_OWNER_ACTIONS} ", script)
        # The step fetches and archives the pinned shas only, then passes the archived launcher and python/.
        with tempfile.TemporaryDirectory() as scratch:
            stand_ins = {
                "nix": "#!/bin/sh\necho /nowhere\n",
                "git": "#!/bin/sh\necho \"$*\" >> \"$RUNNER_TEMP/git.log\"\n"
                       "case \"$1\" in archive) tar -cf - -T /dev/null;; esac\n",
                "python3": "#!/bin/sh\necho \"$*\" >> \"$RUNNER_TEMP/python.log\"\necho 'a/case: same'\n"
                           "case \"$*\" in\n  *--only\\ owner-action/\\ *) echo 'parity: 71 cases, 0 differ';;\n"
                           "  *) echo 'parity: 188 cases, 0 differ';;\nesac\n",
            }
            make_stand_ins(scratch, stand_ins)
            done = run_replay(script, scratch, stand_ins)
            self.assertEqual(0, done.returncode, done.stdout + done.stderr)
            self.assertEqual(Path(scratch, "git.log").read_text().splitlines(), PINNED_GIT_CALLS)
            replay = Path(scratch, "python.log").read_text().splitlines()[0]
            self.assertIn(f"--previous-forge-claim {shutil.which('env') or '/usr/bin/env'} "
                          f"PYTHONPATH={scratch}/previous/python ", replay)
            self.assertTrue(replay.split("--previous-forge-claim ")[1].split(" --")[0]
                            .endswith(f"{scratch}/previous/tests/claims_parity_clock.py"), replay)
        # The pin is a commit of main, and its tree holds the Python the replay reads and the launcher.
        git = lambda *args: subprocess.run(["git", "-C", str(REPO_ROOT), *args], capture_output=True, text=True)
        self.assertEqual(0, git("merge-base", "--is-ancestor", sha, "origin/main").returncode)
        self.assertEqual(f"{sha}\n", git("rev-parse", "--verify", f"{sha}^{{commit}}").stdout)
        for path in ("python/agent_tools/claims/forge_claim.py", "tests/claims_parity_clock.py"):
            self.assertEqual(0, git("cat-file", "-e", f"{sha}:{path}").returncode, path)
        # The owner-actions pin is a commit of main too, and its tree holds the Python owner-actions the replay runs.
        older = PREVIOUS_OWNER_ACTIONS_GENERATION
        self.assertEqual(0, git("merge-base", "--is-ancestor", older, "origin/main").returncode)
        self.assertEqual(0, git("cat-file", "-e", f"{older}:python/agent_tools/claims/owner_actions.py").returncode)

    def test_the_pinned_previous_generation_holds_the_python_claims_modules_and_head_holds_none(self):
        gone = ("python/agent_tools/claims/forge_claim.py", "python/agent_tools/claims/claim_takeover.py",
                "python/agent_tools/claims/forge_land_lock.py", "tests/claims_parity_clock.py")
        git = lambda *args: subprocess.run(["git", "-C", str(REPO_ROOT), *args], capture_output=True, text=True)
        for path in gone:
            self.assertEqual(0, git("cat-file", "-e", f"{PREVIOUS_GENERATION}:{path}").returncode, path)
        listed = git("ls-files", "python/agent_tools/claims", "tests").stdout.splitlines()
        self.assertEqual([], [path for path in gone if path in listed])

    def test_the_job_is_a_required_context(self):
        self.assertIn(DOTNET_CONTEXT, required_contexts())
        self.assertEqual(DOTNET_CONTEXT, REQUIRED_CONTEXTS[3])  # the fourth; the .NET-driven suite's is the fifth
        self.assertEqual(5, len(REQUIRED_CONTEXTS))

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
SUITE_RECIPE_NAME = SUITE_RECIPE.removesuffix(" *args:")
DOTNET_SUITE_RECIPE_NAME = "agent-workflow-tests-on-dotnet"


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
    joined = []
    for command in commands:
        if joined and joined[-1].endswith("\\"):
            joined[-1] = f"{joined[-1][:-1]} {command}"
        else:
            joined.append(command)
    return joined


def runs_the_recipe(tokens, index):
    """True when `just agent-workflow-tests` at `index` is what the command executes: after any `NAME=value`
    assignments it is the command itself, or follows `nix shell ... --command`, so an `echo` of it is not."""
    prefix = tokens[:index]
    while prefix and re.fullmatch(r"\w+=\S*", prefix[0]):
        prefix = prefix[1:]
    return not prefix or (prefix[:2] == ["nix", "shell"] and prefix[-1] == "--command")


def suite_entries_run(command, recipe=SUITE_RECIPE_NAME):
    """The member entries a `just <recipe>` call that `command` executes passes, options left out; None when it
    executes none (one that only prints or quotes it, or calls another recipe, counts for nothing)."""
    if recipe not in command:
        return None
    tokens = shlex.split(command.rstrip("\\ "))
    for index in range(len(tokens) - 1):
        if tokens[index:index + 2] != ["just", recipe] or not runs_the_recipe(tokens, index):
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


def suite_jobs_running(member, path=WORKFLOW, justfile_text=None, recipe=SUITE_RECIPE_NAME):
    """The jobs of the workflow whose `run:` command of `just <recipe>` selects `member`, by job key.

    The recipe is one of the two that run the suite runner (`agent-workflow-tests`, the default, and
    `agent-workflow-tests-on-dotnet`). The runner gets the call's entries first, then the recipe's own (whatever
    follows the runner's module name in the recipe's body), and expands them together.
    """
    justfile = justfile_text or (REPO_ROOT / "justfile").read_text(encoding="utf-8")
    lines = justfile.splitlines()
    start = lines.index(f"{recipe} *args:")
    body = []
    for line in lines[start + 1:]:
        if not line.startswith("  "):
            break
        body.append(line.strip().removesuffix("\\").rstrip())
    runner = " ".join(body).split("agent_tools.delivery.suite_runner", 1)[1]
    own = [token for token in shlex.split(runner) if not token.startswith("{{")]
    jobs = []
    for key in job_blocks(path):
        for command in run_commands(key, path):
            entries = suite_entries_run(command, recipe)
            if entries is not None and member in expand([*entries, *own], directory_listing(REPO_ROOT)):
                jobs.append(key)
                break
    return jobs


def recorded_calls(case, **replaced):
    """Every `subprocess.run` call that running the test case class `case` makes, in order, as
    (command, `timeout=`), each call counted as often as it happens (None for a call that passes no timeout).

    The cases run through unittest's own lifecycle (`setUp`, the test, `tearDown`) with `subprocess.run`
    answering success without starting anything; `replaced` names the module-level helpers of the case's
    module to swap out for the run. A run that does not pass raises AssertionError.
    """
    calls = []

    def record(command, *args, **kwargs):
        calls.append((list(command), kwargs.get("timeout")))
        return subprocess.CompletedProcess(command, 0, stdout="/nix/store/stub", stderr="")

    result = unittest.TestResult()
    module = importlib.import_module(case.__module__)
    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(subprocess, "run", side_effect=record))
        for name, helper in replaced.items():
            stack.enter_context(mock.patch.object(module, name, helper))
        unittest.defaultTestLoader.loadTestsFromTestCase(case).run(result)
    problems = [text for _, text in [*result.errors, *result.failures]]
    if problems or result.testsRun == 0:
        raise AssertionError(f"{case.__name__} ran {result.testsRun} tests: {problems}")
    return calls


def limits_of_a_run_of_the_solution(case, **replaced):
    """The `timeout=` of every `subprocess.run` call of `case`, in order, once the case has run `dotnet test`
    of the solution (a `dotnet` command: `test`, `dotnet/AgentTools.slnx`); AssertionError when it never did,
    since limits that bound no .NET run say nothing about the job that runs it."""
    calls = recorded_calls(case, **replaced)
    if not any(Path(command[0]).name == "dotnet" and command[1:] == ["test", "dotnet/AgentTools.slnx"]
               for command, _ in calls):
        raise AssertionError(f"{case.__name__} never ran dotnet test of the solution: {calls}")
    return [limit for _, limit in calls]


def runs_in_the_required_shard(member, path=WORKFLOW):
    """True when the required shard job's `just agent-workflow-tests` call selects `member`, whatever other jobs run it."""
    return SHARD_JOB in suite_jobs_running(member, path)


def required_shard_jobs_running(member, path=WORKFLOW):
    """The shard jobs behind a required context that select `member`: the plain shard job when its
    `just agent-workflow-tests` call does, the .NET shard job when its `just agent-workflow-tests-on-dotnet` call does."""
    jobs = []
    if SHARD_JOB in suite_jobs_running(member, path):
        jobs.append(SHARD_JOB)
    if DOTNET_SHARD_JOB in suite_jobs_running(member, path, recipe=DOTNET_SUITE_RECIPE_NAME):
        jobs.append(DOTNET_SHARD_JOB)
    return jobs


JUSTFILE_TEXT = (REPO_ROOT / "justfile").read_text(encoding="utf-8")


def online_only_members(recipe_text, root):
    """The suite members the `test-touched` recipe in `recipe_text` leaves out of the local run, the entries' globs expanded."""
    members = suite_members(JUSTFILE_TEXT, REPO_ROOT)
    kept = local_members(members, online_only_entries(recipe_text, root))
    return [member for member in members if member not in kept]


class DotnetToolsPathTestRunsOnlineTest(unittest.TestCase):
    def test_a_glob_or_a_second_option_of_the_recipe_is_judged_by_the_files_it_leaves_out(self):
        """Checks the test module's own reader on a planted recipe: a glob entry names every file it matches, and an `--online-only` argument beside the list file adds its file. It reads no code under change, so it passes before and after; it keeps that measuring logic honest."""
        recipe = ("test-touched:\n  python3 -m x --online-only-file lists.json --online-only tests/test_local_suite.py\n")
        with tempfile.TemporaryDirectory() as scratch:
            Path(scratch, "lists.json").write_text('["tests/test_engine_land_*.py"]', encoding="utf-8")
            left_out = online_only_members(recipe, Path(scratch))
        lands = sorted(path.relative_to(REPO_ROOT).as_posix() for path in REPO_ROOT.glob("tests/test_engine_land_*.py"))
        self.assertGreater(len(lands), 1)
        self.assertEqual(sorted([*lands, "tests/test_local_suite.py"]), sorted(left_out))

    def test_a_required_job_runs_every_online_only_member_on_every_pull_request(self):
        """Expands the `test-touched` recipe's own online-only exclusions (every `--online-only` and `--online-only-file` entry, globs included) against the suite's members and checks that exactly one required shard job selects each file they leave out of the local run: the .NET shard job's `just agent-workflow-tests-on-dotnet` call for an `_on_dotnet` member, the plain shard job's `just agent-workflow-tests` call for any other. Both shard jobs are sound and each is needed by its required context, so a member that leaves the local run still runs in a required CI check."""
        left_out = online_only_members(JUSTFILE_TEXT, REPO_ROOT)
        self.assertTrue(left_out, "the recipe leaves no member out of the local run")
        self.assertTrue([member for member in left_out if member.endswith("_on_dotnet.py")])
        self.assertTrue([member for member in left_out if not member.endswith("_on_dotnet.py")])
        for member in left_out:
            with self.subTest(member):
                expected = [DOTNET_SHARD_JOB] if member.endswith("_on_dotnet.py") else [SHARD_JOB]
                self.assertEqual(expected, required_shard_jobs_running(member),
                                 f"{member} is not selected by its one required shard job")
        self.assertEqual([], shard_job_problems())  # the shard job runs the whole suite on every event but the schedule
        gate = job_blocks(WORKFLOW)[required_jobs()["Agent Workflow Tests"][1]]
        self.assertIn(f"    needs: {SHARD_JOB}", gate)
        self.assertIn("Agent Workflow Tests", required_contexts())
        # The .NET shards run their members on every event but the schedule, and their join is required too.
        self.assertEqual([], dotnet_shard_job_problems())
        self.assertEqual([], dotnet_final_job_problems())
        dotnet_gate = job_blocks(WORKFLOW)[required_jobs()[DOTNET_FINAL_JOB_NAME][1]]
        self.assertIn(f"    needs: {DOTNET_SHARD_JOB}", dotnet_gate)
        self.assertIn(DOTNET_FINAL_JOB_NAME, required_contexts())

    def test_only_a_run_command_that_selects_the_member_counts_as_running_it(self):
        """Checks the test module's own reader, which the criteria use to measure where and within what limit the tools-path test runs. It reads no code under change, so it passes before and after; it keeps that measuring logic honest."""
        workflow = (
            "name: t\njobs:\n"
            "  named-only:\n    steps:\n      - name: Run just agent-workflow-tests\n        run: echo nothing\n"
            "  options:\n    steps:\n      - run: nix shell --command just agent-workflow-tests --jobs 2\n"
            "  left-out:\n    steps:\n      - run: |\n          echo start\n"
            f"          just agent-workflow-tests '!{TOOLS_PATH_TEST}'\n"
            "  continued:\n    steps:\n      - run: |\n          just agent-workflow-tests \\\n"
            f"            '!{TOOLS_PATH_TEST}'\n"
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
        seconds = limits_of_a_run_of_the_solution(test_dotnet_tools_path.DotnetToolsPathTest,
                                                  copy_solution=lambda *_: None)
        self.assertGreater(len(seconds), 0)
        self.assertTrue(all(isinstance(limit, int) and limit > 0 for limit in seconds), seconds)
        job = job_body(SHARD_JOB, WORKFLOW)
        minutes = int(re.search(r"^    timeout-minutes: (\d+)$", job, re.MULTILINE).group(1))
        self.assertLess(sum(seconds), minutes * 60)

    def test_a_limit_set_in_setup_or_repeated_in_a_loop_is_counted_where_it_runs(self):
        """Checks the test module's own reader, which the criteria use to measure where and within what limit the tools-path test runs. It reads no code under change, so it passes before and after; it keeps that measuring logic honest."""
        class Case(unittest.TestCase):
            def setUp(self):
                subprocess.run(["a"], timeout=600)

            def test_a(self):
                for _ in range(2):
                    subprocess.run(["b"], timeout=900)
                subprocess.run(["c"])

        self.assertEqual([(["a"], 600), (["b"], 900), (["b"], 900), (["c"], None)], recorded_calls(Case))

    def test_a_case_that_fails_or_runs_nothing_is_refused(self):
        """Checks the test module's own reader, which the criteria use to measure where and within what limit the tools-path test runs. It reads no code under change, so it passes before and after; it keeps that measuring logic honest."""
        class Failing(unittest.TestCase):
            def test_a(self):
                self.fail("x")

        class Empty(unittest.TestCase):
            pass

        for case in (Failing, Empty):
            with self.subTest(case=case.__name__), self.assertRaises(AssertionError):
                recorded_calls(case)

    def test_limits_that_bound_no_dotnet_test_of_the_solution_are_refused(self):
        """Checks the test module's own reader, which the criteria use to measure where and within what limit the tools-path test runs. It reads no code under change, so it passes before and after; it keeps that measuring logic honest."""
        class Nix(unittest.TestCase):
            def test_a(self):
                subprocess.run(["nix", "eval"], timeout=600)
                subprocess.run(["nix", "build"], timeout=600)

        class Other(Nix):
            def test_a(self):
                subprocess.run(["/nix/store/x/bin/dotnet", "test", "dotnet/Other.slnx"], timeout=900)

        class Solution(Nix):
            def test_a(self):
                subprocess.run(["nix", "eval"], timeout=600)
                subprocess.run(["/nix/store/x/bin/dotnet", "test", "dotnet/AgentTools.slnx"], timeout=900)

        for case in (Nix, Other):
            with self.subTest(case=case.__name__), self.assertRaises(AssertionError):
                limits_of_a_run_of_the_solution(case)
        self.assertEqual([600, 900], limits_of_a_run_of_the_solution(Solution))

    def test_a_second_job_that_runs_the_member_leaves_the_required_shard_running_it(self):
        """Checks the test module's own reader, which the criteria use to measure where and within what limit the tools-path test runs. It reads no code under change, so it passes before and after; it keeps that measuring logic honest."""
        run = "      - run: just agent-workflow-tests\n"
        workflow = f"jobs:\n  {SHARD_JOB}:\n    steps:\n{run}  extra:\n    steps:\n{run}"
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch, "ci.yaml")
            path.write_text(workflow, encoding="utf-8")
            self.assertEqual([SHARD_JOB, "extra"], suite_jobs_running(TOOLS_PATH_TEST, path))
            self.assertTrue(runs_in_the_required_shard(TOOLS_PATH_TEST, path))
            path.write_text(workflow.replace(f"  {SHARD_JOB}:\n    steps:\n{run}", f"  {SHARD_JOB}:\n    steps:\n      - run: true\n"),
                            encoding="utf-8")
            self.assertFalse(runs_in_the_required_shard(TOOLS_PATH_TEST, path))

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


if __name__ == "__main__":
    unittest.main()
