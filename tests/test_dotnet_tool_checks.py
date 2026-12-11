"""Where the .NET-driven suite members get the built `agent-tools` executable.

A member named `tests/test_*_on_dotnet.py` runs against the executable that
`AGENT_TOOLS_DOTNET` names. This module pins the local half in the justfile: each recipe that
starts the suite runner (the suite, `test-files`) sets the variable from the `./result` that
`just build` saved unless the environment already has it, leaves it unset when there is no saved
build, and stops when the lookup fails; the on-dotnet recipe runs those members. `test-touched`
reads no `./result`: it gives the on-dotnet members it selects a fresh build's executable
(`TouchedRecipeTest`). The recipes run for real through `just`, with `nix`, `nix-store` and the
runner stubbed.
"""

import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from agent_tools.delivery import suite_runner
from agent_tools.hosts import build_slot_run
from tests.test_branch_protection import (
    DOTNET_FINAL_JOB,
    DOTNET_SHARD_ARTIFACT,
    DOTNET_SHARD_JOB,
    DOTNET_SHARD_JOB_NAME,
    REQUIRED_CONTEXTS,
    SHARD_ENV,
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
BUILD_RECIPE = "agent-tools-dotnet-build"
ON_DOTNET_RECIPE = "agent-workflow-tests-on-dotnet"
SAVED_PACKAGE = "/nix/store/0abc-agent-tools-dotnet-1.2"
SAVED_EXECUTABLE = f"{SAVED_PACKAGE}/bin/agent-tools"
# Every recipe that starts the suite runner, with the arguments it is called with.
RECIPES = {
    "agent-workflow-tests": [],
    "test-files": ["tests/test_a.py"],
}
UNSET = "<unset>"
# The one query the commands step may send nix: every row of the command table's .NET list, newline-joined.
QUERY = ("eval --raw .#packages.x86_64-linux.agent-platform.dotnetCommands "
         '--apply rows: builtins.concatStringsSep "\\n" rows')


def dotnet_rows():
    """The commands lib/agent-tools.nix maps to "dotnet", read from its command table."""
    table = (Path(__file__).resolve().parents[1] / "lib" / "agent-tools.nix").read_text(encoding="utf-8")
    rows = re.findall(r'^\s*"([a-z0-9-]+)"\s*=\s*"dotnet"\s*;', table, re.MULTILINE)
    # a row the pattern misses would drop out of every case: count every `"name" = "dotnet"` another way
    assert len(rows) == len(re.findall(r'"\s*=\s*"dotnet"', table)), f"a dotnet row the pattern misses: {rows}"
    return rows


def stub(path: Path, script: str) -> None:
    path.write_text("#!/bin/sh\n" + script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class LocalRunner(unittest.TestCase):
    def run_recipe(self, recipe, arguments, *, requisites=None, env=None, store_status=0, runner_status=0, members=(),
                   dotnet_build_status=0, platform_build_status=0):
        """Run `recipe` through just in a scratch directory whose name has a space; return the completed
        process and what the stubbed runner saw (`tools`, `dotnet`, `member_env`, `argv`, `slot`: which
        verify-slot ran it), or None when it never ran.
        `requisites` creates `./result` and is what the stubbed `nix-store` lists for it, before it exits
        with `store_status`; the stubbed runner exits with `runner_status`; `members` are files created
        in the directory; a `nix` call naming agent-tools-dotnet exits with `dotnet_build_status` when
        it is non-zero, after an error line on stderr. The platform package contains the .NET package
        (lib/agent-tools.nix), so a `nix` call building it also fails then, and with `platform_build_status`."""
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "a checkout"
            work.mkdir()
            (work / "bin").mkdir()
            for member in members:
                (work / member).parent.mkdir(parents=True, exist_ok=True)
                (work / member).write_text("", encoding="utf-8")
            (work / "out" / "bin").mkdir(parents=True)
            stub(work / "bin" / "nix",
                 f'case "$*" in *agent-tools-dotnet*) if [ {dotnet_build_status} -ne 0 ]; then '
                 f'echo "error: cannot build agent-tools-dotnet" >&2; exit {dotnet_build_status}; fi;;\n'
                 f'*"#agent-platform") if [ {platform_build_status or dotnet_build_status} -ne 0 ]; then '
                 f'echo "error: cannot build agent-platform" >&2; exit 1; fi;; esac\n'
                 f"echo {work}/out\n")
            stub(work / "out" / "bin" / "verify-slot",
                 f'echo platform > "{work}/slot"\nwhile [ "$1" != "--" ]; do shift; done; shift; exec "$@"\n')
            stub(work / "bin" / "nix-store", f'cat "{work}/requisites.txt"\nexit {store_status}\n')
            # The saved build is looked up in the justfile's own directory, so the recipe runs from a copy there.
            shutil.copy(JUSTFILE, work / "justfile")
            seen = work / "seen"
            # `-m agent_tools.delivery.verify_slot` is the source tree's slot: it runs what follows `--`; so does
            # `-m agent_tools.hosts.build_slot_run`, the build slot a wrapped recipe runs in.
            stub(work / "bin" / "python3",
                 f'if [ "$2" = agent_tools.delivery.verify_slot ]; then echo source > "{work}/slot"; '
                 'while [ "$1" != "--" ]; do shift; done; shift; exec "$@"; fi\n'
                 'if [ "$2" = agent_tools.hosts.build_slot_run ]; then '
                 'while [ "$1" != "--" ]; do shift; done; shift; exec "$@"; fi\n'
                 f'printf "tools=%s\\ndotnet=%s\\nmember_env=%s\\nargv=%s\\n" "$AGENT_PLATFORM_TOOLS" '
                 f'"${{AGENT_TOOLS_DOTNET-{UNSET}}}" "${{SUITE_RUNNER_MEMBER_ENV-{UNSET}}}" "$*" > "{seen}"\n'
                 f'exit {runner_status}\n')
            if requisites is not None:
                (work / "result").write_text("", encoding="utf-8")
                (work / "requisites.txt").write_text("".join(f"{line}\n" for line in requisites), encoding="utf-8")
            done = subprocess.run(
                [JUST, "--justfile", str(work / "justfile"), recipe, *arguments],
                cwd=work, capture_output=True, text=True, timeout=120, check=False,
                env={"PATH": f"{work}/bin:{Path(JUST).parent}:/usr/bin:/bin", "HOME": str(work), **(env or {})})
            ran = dict(line.split("=", 1) for line in seen.read_text().splitlines()) if seen.exists() else None
            if ran is not None:
                ran["slot"] = (work / "slot").read_text().strip() if (work / "slot").exists() else "none"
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
                done, ran = self.run_recipe(recipe, arguments + ["!tests/test_*_on_dotnet.py"])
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

    def test_test_files_hands_the_runner_the_on_dotnet_build_for_those_members_only(self):
        # The runner, not the recipe, picks the members (a `--changed-since` case included) and scopes the variable.
        done, ran = self.run_recipe("test-files", ["tests/test_a_on_dotnet.py::T.test_x", "tests/test_plain.py"])
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(ran["dotnet"], UNSET)
        self.assertRegex(ran["member_env"], r"^tests/test_\*_on_dotnet\.py=AGENT_TOOLS_DOTNET='.*' --justfile '.*' "
                                            r"agent-tools-dotnet-build$")
        self.assertTrue(ran["argv"].endswith("tests/test_a_on_dotnet.py::T.test_x tests/test_plain.py"), ran)
        self.assertEqual(ran["slot"], "platform")

    def test_test_files_with_a_failed_dotnet_build_still_runs_the_other_members(self):
        # The platform package contains the .NET package, so the failed build also leaves no platform verify-slot.
        done, ran = self.run_recipe("test-files", ["tests/test_a_on_dotnet.py", "tests/test_plain.py"],
                                    dotnet_build_status=1)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("test-files: the .NET build failed, so the platform package did not build", done.stderr)
        self.assertEqual(ran["slot"], "source")
        self.assertEqual(ran["argv"], "-m agent_tools.delivery.suite_runner tests/test_a_on_dotnet.py tests/test_plain.py")
        self.assertEqual(ran["dotnet"], UNSET)
        self.assertTrue(ran["member_env"].endswith("AGENT_TOOLS_DOTNET=false"), ran)

    def test_test_files_stops_when_the_platform_does_not_build_for_another_reason(self):
        done, ran = self.run_recipe("test-files", ["tests/test_plain.py"], platform_build_status=1)
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIsNone(ran)

    def test_test_files_keeps_a_given_tool_and_the_saved_build_for_every_member(self):
        done, ran = self.run_recipe("test-files", ["tests/test_a_on_dotnet.py", "tests/test_plain.py"],
                                    env={"AGENT_TOOLS_DOTNET": "/given/agent-tools"})
        self.assertEqual((done.returncode, ran["dotnet"]), (0, "/given/agent-tools"))
        done, ran = self.run_recipe("test-files", ["tests/test_a_on_dotnet.py"], requisites=[SAVED_PACKAGE])
        self.assertEqual((done.returncode, ran["dotnet"]), (0, SAVED_EXECUTABLE))

    def test_the_build_recipe_prints_the_executable_of_the_built_package(self):
        done, _ = self.run_recipe(BUILD_RECIPE, [])
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(done.stdout.endswith("/out/bin/agent-tools\n"), done.stdout)
        done, _ = self.run_recipe(BUILD_RECIPE, [], dotnet_build_status=1)
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(done.stdout, "")

    def test_a_dotnet_member_is_a_member_of_the_suite_by_its_name(self):
        member = "tests/test_representative_on_dotnet.py"
        members = suite_runner.suite_members(JUSTFILE.read_text(), [member])
        self.assertIn(member, members)

    def test_a_failed_query_of_the_saved_build_stops_the_lookup_even_when_it_printed_the_path(self):
        done, ran = self.run_recipe(SAVED_BUILD_RECIPE, [], requisites=[SAVED_PACKAGE], store_status=3)
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertEqual(done.stdout, "")
        for recipe, arguments in RECIPES.items():
            with self.subTest(recipe=recipe):
                done, ran = self.run_recipe(recipe, arguments, requisites=[SAVED_PACKAGE], store_status=3)
                self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIsNone(ran)

    def test_the_lookup_prints_the_executable_of_the_saved_build_and_nothing_without_one(self):
        done, _ = self.run_recipe(SAVED_BUILD_RECIPE, [], requisites=["/nix/store/0aaa-other-3.1", SAVED_PACKAGE])
        self.assertEqual((done.returncode, done.stdout), (0, SAVED_EXECUTABLE + "\n"))
        done, _ = self.run_recipe(SAVED_BUILD_RECIPE, [])
        self.assertEqual((done.returncode, done.stdout), (0, ""))

    def test_the_on_dotnet_recipe_hands_the_runner_the_members_and_the_executable(self):
        members = ["tests/test_b_on_dotnet.py", "tests/test_a_on_dotnet.py", "tests/test_plain.py"]
        done, ran = self.run_recipe(ON_DOTNET_RECIPE, ["--jobs", "2"], requisites=[SAVED_PACKAGE], members=members)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(ran["dotnet"], SAVED_EXECUTABLE)
        self.assertEqual(ran["argv"], "-m agent_tools.delivery.suite_runner --jobs 2 tests/test_*_on_dotnet.py")
        self.assertTrue(ran["tools"].endswith("/out/bin"), ran)
        done, ran = self.run_recipe(ON_DOTNET_RECIPE, [], members=members, env={"AGENT_TOOLS_DOTNET": "/given/agent-tools"})
        self.assertEqual((done.returncode, ran["dotnet"]), (0, "/given/agent-tools"))

    def test_the_on_dotnet_recipe_fails_when_the_runner_fails(self):
        done, ran = self.run_recipe(ON_DOTNET_RECIPE, [], requisites=[SAVED_PACKAGE], runner_status=7,
                                    members=["tests/test_a_on_dotnet.py"])
        self.assertIsNotNone(ran)
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_the_on_dotnet_recipe_refuses_to_run_without_an_executable(self):
        done, ran = self.run_recipe(ON_DOTNET_RECIPE, [], members=["tests/test_a_on_dotnet.py"])
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("AGENT_TOOLS_DOTNET is not set", done.stderr)
        self.assertIsNone(ran)

    def test_the_on_dotnet_recipe_with_no_member_runs_nothing_and_succeeds(self):
        done, ran = self.run_recipe(ON_DOTNET_RECIPE, [], members=["tests/test_plain.py"])
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("nothing to run", done.stdout)
        self.assertIsNone(ran)


class TouchedRecipeTest(unittest.TestCase):
    """`test-touched` in a fixture repository whose `nix` is a stub that records each build of the .NET package."""

    DELIVERY = JUSTFILE.parent / "python" / "agent_tools" / "delivery"
    SOURCE = (
        "import os\n"
        "import unittest\n\n\n"
        "class T(unittest.TestCase):\n"
        "    def test_it(self):\n"
        "        value = os.environ.get('AGENT_TOOLS_DOTNET', '<unset>')\n"
        "        open({seen!r}, 'w').write(value)\n"
        "{check}"
    )

    def run_under_whole_run_holder(self, work, recipe, run_env, build_slots):
        """Run `recipe` as the child of a holder that hands nothing down (today's installed engine), with every one of the
        `build_slots` taken: one by an unrelated holder, one by that holder. The recipe's call is followed, still inside the
        holder, by a count of the slot files that are locked. A run that outlasts its timeout is ended and fails the test."""
        declaration = json.loads(
            (JUSTFILE.parent / "home/common/agent-skills/host-declarations/eleven-m5.json").read_text(encoding="utf-8"))
        target = work / ".agents/share/host-declaration.json"
        target.parent.mkdir(parents=True)
        declaration.pop("memory_budget_gib")  # these tests drive the count; the pool has its own tests
        target.write_text(json.dumps({**declaration, "build_slots": build_slots}), encoding="utf-8")
        holder_env = {**run_env, "PYTHONPATH": str(JUSTFILE.parent / "python")}
        holder = str(JUSTFILE.parent / "tests/fixtures/build-slot/holder.py")
        count_locked = (
            "import fcntl, glob, os, subprocess, sys\n"
            "code = subprocess.run(sys.argv[1:]).returncode\n"
            "locked = 0\n"
            "for name in sorted(glob.glob(os.path.join(os.environ['BUILD_SLOT_DIR'], 'slot-*.lock'))):\n"
            "    probe = os.open(name, os.O_RDWR)\n"
            "    try:\n"
            "        fcntl.flock(probe, fcntl.LOCK_SH | fcntl.LOCK_NB)\n"
            "    except BlockingIOError:\n"
            "        locked += 1\n"
            "    os.close(probe)\n"
            "print(f'locked={locked}')\n"
            "sys.exit(code)\n")
        processes = []
        try:
            unrelated = work / "ready-unrelated"
            processes.append(subprocess.Popen([sys.executable, holder, str(build_slots), str(unrelated)],
                                              env=holder_env, start_new_session=True))
            self.wait_until(unrelated.exists, "the unrelated holder never held a slot")
            ready = work / "ready-whole-run"
            whole_run = subprocess.Popen(
                [sys.executable, holder, "--hand-nothing", str(build_slots), str(ready),
                 sys.executable, "-c", count_locked, *recipe],
                cwd=work, env=holder_env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                start_new_session=True)
            processes.append(whole_run)
            try:
                stdout, stderr = whole_run.communicate(timeout=90)
            except subprocess.TimeoutExpired:
                os.killpg(whole_run.pid, signal.SIGKILL)
                stdout, stderr = whole_run.communicate()
                self.fail(f"the wrapped recipe did not finish within 90 s under the whole-run holder: {stderr}")
            self.assertIsNone(processes[0].poll(), "the unrelated holder lost its slot")
            return subprocess.CompletedProcess(recipe, whole_run.returncode, stdout, stderr)
        finally:
            for process in processes:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()

    def wait_until(self, condition, message):
        deadline = time.monotonic() + 30
        while not condition() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(condition(), message)

    def run_touched(self, *, edit=("tests/test_plain.py", "tests/test_fixture_on_dotnet.py"), build_fails=False, env=None,
                    build_slots=None):
        """Return (completed process, what each member saw by stem, number of .NET builds, work directory). With
        `build_slots`, the recipe runs as the child of a holder that hands nothing down, every slot of that many held."""
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            (work / "seen").mkdir()
            (work / "tools" / "bin").mkdir(parents=True)
            (work / "fakebin").mkdir()
            (work / "justfile").write_text(
                "agent-workflow-tests *args:\n  runner {{args}} \\\n    'tests/test_*.py'\n", encoding="utf-8")
            for name in ("step_covers.json", "new_test_judges.json", "online_only.json"):
                target = work / "python" / "agent_tools" / "delivery" / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(self.DELIVERY / name, target)
            (work / "tests").mkdir()
            for stem, check in (("test_plain", ""),
                                ("test_fixture_on_dotnet", "        self.assertNotEqual(value, '<unset>')\n")):
                (work / "tests" / f"{stem}.py").write_text(
                    self.SOURCE.format(seen=str(work / "seen" / f"{stem}.txt"), check=check), encoding="utf-8")
            failure = 'echo "error: cannot build agent-tools-dotnet" >&2; exit 1; ' if build_fails else ""
            stub(work / "fakebin" / "nix",
                 f'case "$*" in *agent-platform.tools*) echo {work}/tools;; '
                 f'*agent-tools-dotnet*) echo x >> {work}/dotnet-builds.txt; {failure}echo {work}/dotnet-store;; '
                 '*) exit 2;; esac\n')
            git_env = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
                       "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}

            def git(*args):
                subprocess.run(["git", "-C", str(work), *args], check=True, capture_output=True, text=True,
                               env={**os.environ, **git_env})

            git("init", "-q", "-b", "main")
            git("add", "-A")
            git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "base")
            git("update-ref", "refs/remotes/origin/main", "HEAD")
            for path in edit:
                with open(work / path, "a", encoding="utf-8") as handle:
                    handle.write("# edited\n")
            git("add", "-A")
            git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "edit")
            path = ":".join([str(work / "fakebin"), str(Path(sys.executable).parent), str(Path(JUST).parent),
                             str(Path(shutil.which("git")).parent), "/usr/bin", "/bin"])
            run_env = {"PATH": path, "HOME": str(work), "BUILD_SLOT_DIR": str(work / "build-slots"), **git_env,
                       **(env or {})}
            recipe = [JUST, "--justfile", str(JUSTFILE), "--working-directory", str(work), "test-touched"]
            if build_slots is None:
                done = subprocess.run(recipe, cwd=work, capture_output=True, text=True, timeout=300, check=False,
                                      env=run_env)
            else:
                done = self.run_under_whole_run_holder(work, recipe, run_env, build_slots)
                self.locked = done.stdout.rsplit("locked=", 1)[1].split()[0]
            seen = {p.stem: p.read_text(encoding="utf-8") for p in (work / "seen").glob("*.txt")}
            builds = work / "dotnet-builds.txt"
            count = len(builds.read_text().splitlines()) if builds.exists() else 0
            return done, seen, count, work

    def test_an_on_dotnet_member_gets_the_built_tool_and_no_other_member_does(self):
        done, seen, builds, work = self.run_touched()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(seen["test_fixture_on_dotnet"], f"{work}/dotnet-store/bin/agent-tools")
        self.assertEqual(seen["test_plain"], UNSET)
        self.assertEqual(builds, 1)

    def test_a_failed_dotnet_build_skips_the_on_dotnet_members_and_passes(self):
        done, seen, _, _ = self.run_touched(build_fails=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertRegex(
            done.stderr,
            r"test-touched: skipped 1: AGENT_TOOLS_DOTNET is unavailable \(.*agent-tools-dotnet-build exited [1-9][0-9]*\): "
            r"tests/test_fixture_on_dotnet\.py")
        self.assertNotIn("test_fixture_on_dotnet", seen)
        self.assertEqual(seen["test_plain"], UNSET)

    def test_a_tool_the_environment_has_is_kept_and_nothing_is_built(self):
        done, seen, builds, _ = self.run_touched(build_fails=True, env={"AGENT_TOOLS_DOTNET": "/given/agent-tools"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(seen["test_fixture_on_dotnet"], "/given/agent-tools")
        self.assertEqual(builds, 0)

    def test_a_wrapped_test_touched_under_a_whole_run_holder_that_passes_no_slot_starts_at_once_with_every_slot_held(self):
        # Two slots, one held by an unrelated holder and one by the holder the recipe runs under, which passes it neither
        # the descriptor nor AGENT_BUILD_SLOT: a recipe that took a slot of its own would wait for ever (#2511, 9 Dec).
        done, seen, builds, _ = self.run_touched(build_slots=2)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn(build_slot_run.WAITING_LINE.format(count=2), done.stderr)
        self.assertEqual(seen["test_plain"], UNSET)  # its members ran
        self.assertRegex(seen["test_fixture_on_dotnet"], r"/dotnet-store/bin/agent-tools$")
        self.assertEqual(builds, 1)
        self.assertEqual(self.locked, "2")  # both holders still held their slots when it ended

    def test_a_change_touching_no_on_dotnet_member_builds_nothing(self):
        done, seen, builds, _ = self.run_touched(edit=("tests/test_plain.py",))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(seen["test_plain"], UNSET)
        self.assertEqual(builds, 0)
        self.assertNotIn("test_fixture_on_dotnet", seen)


DOTNET_CHECK = DOTNET_SHARD_JOB
DOTNET_CHECK_NAME = "Agent Workflow Tests .NET"
EXCLUSION = "'!tests/test_*_on_dotnet.py'"
CHECK_STEPS = [
    "Checkout",
    "Download the suite schedule",
    "Install Nix",
    "Restore the .NET job's Nix store",
    "Build the .NET executable",
    "Print the executable's commands",
    "Run the .NET-driven agent workflow tests",
    "Upload shard timing",
]
TIMING_REPORT = "suite-timing/suite-timing.json"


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

        run = steps["Run the .NET-driven agent workflow tests"]
        self.assertEqual(SHARD_ENV, step_env(run))
        self.assertEqual(["SUITE_RUNNER_JOBS: \"4\"", f"SUITE_RUNNER_REPORT: {TIMING_REPORT}"], SHARD_ENV[:2])
        self.assertIn(
            "        run: WORKFLOW_POLICY_SURFACE=source nix shell --inputs-from . nixpkgs#just "
            f"nixpkgs#nodejs --command just {ON_DOTNET_RECIPE}",
            run,
        )

    def commands_step(self, listing, status, rows=None, edit=lambda script: script):
        """Run the commands step's script, as the runner's default `bash -e` shell does, against an executable
        that prints `listing` and exits `status`, and a `nix` that answers the command-table query with `rows`
        (every `dotnet` row of lib/agent-tools.nix unless given), after `edit` rewrites the script; return the completed
        process."""
        script = "\n".join(line[10:] for line in owned(step_blocks(DOTNET_CHECK, WORKFLOW)["Print the executable's commands"])[2:])
        script = edit(script)
        rows = dotnet_rows() if rows is None else rows
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "agent-tools"
            stub(exe, f"printf '%s\\n' {listing}\nexit {status}\n")
            (Path(tmp) / "scratch").mkdir()
            (Path(tmp) / "bin").mkdir()
            # The step reads the table through `nix eval --raw ... dotnetCommands --apply <join>`; the stand-in
            # prints the rows newline-joined, as that join does, and refuses any other query (a different
            # attribute or an expression that keeps fewer rows than all of them).
            query = shlex.quote(QUERY)
            stub(Path(tmp) / "bin" / "nix",
                 f'if [ "$*" = {query} ]; then printf \'%s\' ' + shlex.quote("\n".join(rows))
                 + '; else echo "unexpected nix $*" >&2; exit 2; fi\n')
            return subprocess.run(["bash", "-e", "-c", script], capture_output=True, text=True, timeout=60, check=False,
                                  env={"PATH": f"{Path(tmp) / 'bin'}:/usr/bin:/bin", "RUNNER_TEMP": str(Path(tmp) / "scratch"),
                                       "AGENT_TOOLS_DOTNET": str(exe)})

    def test_the_commands_step_passes_only_for_an_executable_that_succeeds_and_lists_every_dotnet_row(self):
        rows = dotnet_rows()
        self.assertGreaterEqual(len(rows), 3)
        listing = " ".join(["other", *rows])
        done = self.commands_step(listing, 0)
        self.assertEqual((done.returncode, done.stdout), (0, "\n".join(["other", *rows]) + "\n"), done.stderr)
        for label, listing, status in (("fails after listing them", " ".join(rows), 1),
                                       ("lists none", "other", 0),
                                       ("fails without listing them", "other", 1)):
            with self.subTest(label):
                done = self.commands_step(listing, status)
                self.assertNotEqual(done.returncode, 0, done.stdout)
        for missing in rows:
            with self.subTest(missing=missing):
                done = self.commands_step(" ".join(row for row in rows if row != missing), 0)
                self.assertNotEqual(done.returncode, 0, done.stdout)
                self.assertIn(missing, done.stderr)
                for listed in rows:
                    if listed != missing:
                        self.assertNotIn(listed, done.stderr)

    def test_the_commands_step_reads_the_rows_from_the_table_and_lists_none_by_hand(self):
        rows = dotnet_rows()
        self.assertEqual({"forge-claim", "forge-issue", "owner-actions"} <= set(rows), True)
        step = "\n".join(owned(step_blocks(DOTNET_CHECK, WORKFLOW)["Print the executable's commands"]))
        self.assertIn("agent-platform.dotnetCommands", step)
        for row in rows:
            self.assertNotIn(row, step)
        # a table row added or dropped changes what the step checks: the step follows the query's answer
        done = self.commands_step("forge-issue", 0, rows=["forge-issue"])
        self.assertEqual(0, done.returncode, done.stderr)
        done = self.commands_step("forge-issue", 0, rows=["forge-issue", "new-row"])
        self.assertNotEqual(0, done.returncode)
        self.assertIn("new-row", done.stderr)

    def test_the_commands_step_fails_when_its_query_keeps_fewer_rows_than_the_table_has(self):
        rows = dotnet_rows()
        done = self.commands_step(" ".join(rows), 0)
        self.assertEqual(0, done.returncode, done.stderr)
        done = self.commands_step(
            " ".join(rows), 0,
            edit=lambda script: script.replace("builtins.concatStringsSep", "builtins.head").replace(
                '"\\n" rows', "rows"))
        self.assertNotEqual(0, done.returncode)
        self.assertIn("unexpected nix", done.stderr)

    def test_the_dotnet_shards_upload_under_their_own_prefix_the_plain_join_does_not_read(self):
        upload = step_blocks(DOTNET_CHECK, WORKFLOW)["Upload shard timing"]
        self.assertIn("        if: ${{ !cancelled() }}", upload)
        self.assertIn("        uses: actions/upload-artifact@v4", upload)
        self.assertEqual(TIMING_REPORT, with_value(upload, "path"))
        self.assertEqual("error", with_value(upload, "if-no-files-found"))
        name = with_value(upload, "name")
        self.assertEqual(DOTNET_SHARD_ARTIFACT, name)
        self.assertFalse(name.startswith("suite-timing-shard-"))
        join = "\n".join(job_blocks(WORKFLOW)["agent-workflow-tests"])
        self.assertIn("pattern: suite-timing-shard-*", join)
        self.assertNotIn(DOTNET_CHECK, join)

    def test_the_dotnet_check_is_a_required_context_joined_over_its_shards(self):
        attributes = [
            line for line in job_blocks(WORKFLOW)[DOTNET_CHECK]
            if line.startswith("    ") and not line.startswith("     ")
        ]
        self.assertEqual(
            [
                f"    name: {DOTNET_SHARD_JOB_NAME}",
                "    needs: suite-schedule",
                "    if: github.event_name != 'schedule'",
                "    runs-on: ubuntu-24.04",
                "    timeout-minutes: 30",
                "    strategy:",
                "    steps:",
            ],
            attributes,
        )
        self.assertEqual("github.event_name != 'schedule'", job_if_expression(DOTNET_CHECK, WORKFLOW))
        self.assertEqual(DOTNET_CHECK, job_names(WORKFLOW)[DOTNET_SHARD_JOB_NAME])
        self.assertEqual(DOTNET_FINAL_JOB, job_names(WORKFLOW)[DOTNET_CHECK_NAME])
        self.assertIn(DOTNET_CHECK_NAME, REQUIRED_CONTEXTS)
        self.assertNotIn(DOTNET_SHARD_JOB_NAME, REQUIRED_CONTEXTS)

if __name__ == "__main__":
    unittest.main()
