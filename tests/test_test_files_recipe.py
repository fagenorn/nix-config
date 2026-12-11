"""The `test-files +files` justfile recipe (issue 2087): it runs the files it is given through the
suite runner, in parallel, and the runner names each failed file. The tests extract the recipe's
command from the justfile and run it with `nix` stubbed to print a fake tools directory."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import comment_lint
from agent_tools.hosts import build_slot, build_slot_run

TIER = "integration"  # it runs the real justfile recipe through `just`, with `nix` stubbed

REPO_ROOT = Path(__file__).resolve().parents[1]

PASSING = "import unittest\nclass T(unittest.TestCase):\n    def test_it(self):\n        pass\n"
FAILING = "import unittest\nclass T(unittest.TestCase):\n    def test_it(self):\n        self.fail('boom')\n"


JUST = shutil.which("just")
HOLDER = REPO_ROOT / "tests/fixtures/build-slot/holder.py"


def recipe_text() -> str:
    """The body recipe as `just` prints it, attributes and body (the public `test-files` runs it in a build slot)."""
    done = subprocess.run([JUST, "--justfile", str(REPO_ROOT / "justfile"), "--show", "_test-files"],
                          capture_output=True, text=True, check=True, timeout=60)
    return done.stdout


NO_SLOT_LINE = "verify-slot: no verify slot came free within 600s; nothing ran"

# A stand-in for the built tools' `verify-slot`: it records its argv, then either reports no slot
# (exit 75, child never run) or runs the child after `--` and passes its exit code through.
VERIFY_SLOT_STUB = """#!/bin/sh
printf '%s\\n' "$@" > "$STUB_ARGV"
if [ "$STUB_NO_SLOT" = 1 ]; then
  echo "$STUB_NO_SLOT_LINE" >&2
  exit 75
fi
while [ "$1" != "--" ]; do shift; done
shift
exec "$@"
"""


def nix_for(work: Path) -> str:
    """A `nix build --print-out-paths` stand-in: the pinned-tools output holds no `verify-slot`; the
    platform package (the default output) holds it, as in lib/agent-tools.nix."""
    return (f'case "$*" in *agent-platform.tools*) echo {work}/tools;; '
            f'*agent-platform*) echo {work}/platform;; *) exit 2;; esac\n')


def prepare(work: Path, nix_script: str, slot_dir: Path, extra_env: dict[str, str] | None = None) -> dict[str, str]:
    """Lay the stubs of one `just test-files` run in `work` and return its environment: `nix` and `verify-slot`
    stubbed, `HOME` and the build slot directory the run's own."""
    bin_dir = work / "fakebin"
    bin_dir.mkdir()
    fake_nix = bin_dir / "nix"
    fake_nix.write_text("#!/bin/sh\n" + nix_script, encoding="utf-8")
    fake_nix.chmod(0o755)
    (work / "tools" / "bin").mkdir(parents=True)
    platform_bin = work / "platform" / "bin"
    platform_bin.mkdir(parents=True)
    stub = platform_bin / "verify-slot"
    stub.write_text(VERIFY_SLOT_STUB, encoding="utf-8")
    stub.chmod(0o755)
    python_dir = Path(sys.executable).parent
    return {"PATH": f"{bin_dir}:{python_dir}:{Path(JUST).parent}:/usr/bin:/bin", "HOME": str(work),
            "VERIFY_SLOT_DIR": str(work / "slots"), build_slot.DIR_ENV: str(slot_dir),
            "STUB_ARGV": str(work / "argv.txt"), **(extra_env or {})}


def recipe_argv(work: Path, files: list[str]) -> list[str]:
    return [JUST, "--justfile", str(REPO_ROOT / "justfile"), "--working-directory", str(work), "test-files", *files]


class TestFilesRecipe(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()  # a direct run never takes one of this host's real build slots
        self.addCleanup(scratch.cleanup)
        self.slot_dir = Path(scratch.name) / "build-slots"

    def run_recipe(self, files: list[str], work: Path, nix_script: str,
                   extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        env = prepare(work, nix_script, self.slot_dir, extra_env)
        return subprocess.run(recipe_argv(work, files), cwd=work, env=env,
                              capture_output=True, text=True, timeout=120, check=False)

    def test_two_passing_and_one_failing_file_exit_nonzero_naming_the_failed_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for name, source in (("test_a.py", PASSING), ("test_b.py", FAILING), ("test_c.py", PASSING)):
                (work / name).write_text(source, encoding="utf-8")
            done = self.run_recipe(["test_a.py", "test_b.py", "test_c.py"], work, nix_for(work))
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        output = done.stdout + done.stderr
        self.assertIn("suite-runner: failed test_b.py", output)
        self.assertNotIn("suite-runner: failed test_a.py", output)
        self.assertNotIn("suite-runner: failed test_c.py", output)

    def test_the_recipe_passes_no_jobs_number(self):
        command = recipe_text()
        self.assertNotIn("--jobs", command)
        self.assertNotIn("SUITE_RUNNER_JOBS", command)
        after = command.split("agent_tools.delivery.suite_runner", 1)[1]
        self.assertEqual(after.strip(), '"$@"')

    def test_a_file_name_with_a_space_reaches_the_runner_as_one_argument(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "sub dir").mkdir()
            (work / "sub dir" / "test_a.py").write_text(PASSING, encoding="utf-8")
            done = self.run_recipe(["sub dir/test_a.py"], work, nix_for(work))
            argv = (work / "argv.txt").read_text(encoding="utf-8").splitlines()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(argv[-1], "sub dir/test_a.py")

    def test_the_runner_runs_only_inside_a_bounded_verify_slot(self):
        files = ["test_c.py", "test_a.py", "test_b.py"]
        expected = ["run", "--wait-limit", "600", "--", "python3", "-m",
                    "agent_tools.delivery.suite_runner", *files]
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for name, source in (("test_a.py", PASSING), ("test_b.py", FAILING), ("test_c.py", PASSING)):
                (work / name).write_text(source, encoding="utf-8")
            nix = nix_for(work)
            ran = self.run_recipe(files, work, nix)
            self.assertEqual((work / "argv.txt").read_text(encoding="utf-8").splitlines(), expected)
            self.assertEqual(ran.returncode, 1, ran.stdout + ran.stderr)
            self.assertIn("suite-runner: failed test_b.py", ran.stdout + ran.stderr)

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            marker = work / "runner-started"
            (work / "test_a.py").write_text(
                PASSING + f"open({str(marker)!r}, 'w').close()\n", encoding="utf-8")
            denied = self.run_recipe(["test_a.py"], work, nix_for(work),
                                     {"STUB_NO_SLOT": "1", "STUB_NO_SLOT_LINE": NO_SLOT_LINE})
            self.assertEqual(denied.returncode, 75, denied.stdout + denied.stderr)
            self.assertIn(NO_SLOT_LINE, denied.stderr)
            self.assertFalse(marker.exists())
            self.assertNotIn("suite-runner", denied.stdout + denied.stderr)

    def test_the_comment_above_the_files_environment_fits_the_comment_line_limit(self):
        lines = (REPO_ROOT / "justfile").read_text(encoding="utf-8").splitlines()
        at = next(n for n, line in enumerate(lines) if line.startswith("dotnet_member_env :="))
        comment = []
        for line in reversed(lines[:at]):
            if not line.startswith("#"):
                break
            comment.append(line)
        self.assertTrue(comment)
        self.assertEqual([line for line in comment if len(line) > comment_lint.MAX_LINE_CHARS], [])

    def test_the_suite_never_starts_when_the_pinned_tools_do_not_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "test_b.py").write_text(FAILING, encoding="utf-8")
            done = self.run_recipe(["test_b.py"], work, "exit 1\n")
        self.assertNotEqual(done.returncode, 0)
        self.assertNotIn("suite-runner", done.stdout + done.stderr)


class TestFilesBuildSlotTest(unittest.TestCase):
    """`just test-files` runs in one of the host's build slots (#2511, ADR-delivery-042): it waits for one, and a call
    inside an engine heavy step's slot takes no second."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)
        self.slot_dir = self.tmp / "build-slots"
        self.procs: list[subprocess.Popen] = []
        self.addCleanup(self.kill_all)
        declaration = json.loads(
            (REPO_ROOT / "home/common/agent-skills/host-declarations/eleven-m5.json").read_text(encoding="utf-8"))
        declaration.pop("memory_budget_gib")  # these tests drive the count; the pool has its own tests
        self.declaration = json.dumps({**declaration, "build_slots": 1})

    def kill_all(self) -> None:
        for process in self.procs:  # each runs in its own session: its descendants must not outlive it holding pipes
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()

    def start(self, argv: list[str], **kwargs) -> subprocess.Popen:
        process = subprocess.Popen(argv, start_new_session=True, **kwargs)
        self.procs.append(process)
        return process

    def call(self, name: str, files: dict[str, str], declared: bool = True):
        """Lay out one `just test-files` run: its directory, files and environment (the declared slot, the `nix` stub
        that logs its use to `nix-ran`)."""
        work = self.tmp / name
        work.mkdir()
        for file, source in files.items():
            (work / file).write_text(source, encoding="utf-8")
        env = prepare(work, nix_for(work).replace("case", f"echo ran >> {work}/nix-ran; case", 1), self.slot_dir,
                      {"PYTHONPATH": str(REPO_ROOT / "python")})
        if declared:
            target = work / ".agents/share/host-declaration.json"
            target.parent.mkdir(parents=True)
            target.write_text(self.declaration, encoding="utf-8")
        return work, env

    def hold(self, argv: list[str] | None = None, env: dict[str, str] | None = None,
             cwd: Path | None = None, stderr=None) -> subprocess.Popen:
        """A stand-in for an engine heavy step: it holds the only slot, running `argv` (when given) inside it."""
        ready = self.tmp / "ready"
        holder_env = {**os.environ, "PYTHONPATH": str(REPO_ROOT / "python"), build_slot.DIR_ENV: str(self.slot_dir),
                      "HOME": str(self.tmp / "holder-home"), **(env or {})}
        holder = self.start([sys.executable, str(HOLDER), "1", str(ready), *(argv or [])], env=holder_env, cwd=cwd, stderr=stderr)
        self.wait_for(ready.exists, "the holder never held the slot")
        return holder

    def wait_for(self, condition, message: str) -> None:
        deadline = time.monotonic() + 60
        while not condition() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(condition(), message)

    def test_with_every_build_slot_held_the_call_waits_and_runs_nothing_until_one_frees_then_frees_its_slot(self) -> None:
        marker = self.tmp / "suite-ran"
        work, env = self.call("agent", {"test_a.py": PASSING + f"open({str(marker)!r}, 'w').close()\n"})
        waiting_line = build_slot_run.WAITING_LINE.format(count=1)
        holder = self.hold()
        agent = self.start(recipe_argv(work, ["test_a.py"]), cwd=work, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        lines: list[str] = []

        def read_stderr() -> None:
            lines.extend(line.rstrip("\n") for line in agent.stderr)

        reader = threading.Thread(target=read_stderr)
        reader.start()
        self.addCleanup(reader.join, 30)
        self.wait_for(lambda: waiting_line in lines, f"no waiting line on stderr: {lines}")
        self.assertFalse((work / "nix-ran").exists(), "nix ran while every slot was held")
        self.assertFalse(marker.exists(), "the suite ran while every slot was held")
        self.assertIsNone(agent.poll())

        os.killpg(holder.pid, signal.SIGKILL)  # the stand-in ends and its slot frees
        holder.wait()
        agent.stdout.read()
        self.assertEqual(agent.wait(60), 0, lines)
        reader.join(30)
        self.assertTrue((work / "nix-ran").exists())
        self.assertTrue(marker.exists(), "the suite never ran after the slot freed")
        with mock.patch.dict(os.environ, {build_slot.DIR_ENV: str(self.slot_dir)}), build_slot.take(
                1, on_wait=lambda: None, on_waited=lambda: None, wait_limit=0) as slot:
            self.assertIsNotNone(slot, "the call left its slot held")

    def test_a_call_inside_a_heavy_step_that_holds_a_slot_takes_no_second_slot(self) -> None:
        agent_marker = self.tmp / "agent-suite-ran"
        agent_work, agent_env = self.call(
            "agent", {"test_a.py": PASSING + f"open({str(agent_marker)!r}, 'w').close()\n"})
        agent_err = self.tmp / "agent.err"
        seen = self.tmp / "seen"
        # The nested call's suite reports, from inside the slot, what the waiting agent call has done by then.
        waiting_line = build_slot_run.WAITING_LINE.format(count=1)
        nested_test = (PASSING + "import os\n"
                       f"waiting = {waiting_line!r} in open({str(agent_err)!r}, encoding='utf-8').read()\n"
                       f"open({str(seen)!r}, 'w').write(f'{{waiting}} {{os.path.exists({str(agent_marker)!r})}}')\n")
        nested_work, nested_env = self.call("nested", {"test_n.py": nested_test})
        go = self.tmp / "go"
        gate = f'n=0; while [ ! -e {go} ] && [ $n -lt 1200 ]; do n=$((n+1)); sleep 0.05; done; exec "$@"'
        nested_err = self.tmp / "nested.err"
        with open(agent_err, "w", encoding="utf-8") as err, open(nested_err, "w", encoding="utf-8") as nested:
            holder = self.hold(["sh", "-c", gate, "sh", *recipe_argv(nested_work, ["test_n.py"])],
                               env=nested_env, cwd=nested_work, stderr=nested)
            agent = self.start(recipe_argv(agent_work, ["test_a.py"]), cwd=agent_work, env=agent_env,
                               stdout=subprocess.DEVNULL, stderr=err)
            self.wait_for(lambda: waiting_line in agent_err.read_text(encoding="utf-8"), "the agent call never waited")
            go.touch()
            self.assertEqual(holder.wait(60), 0, "the call inside the heavy step did not finish in its slot")
            self.assertEqual(agent.wait(60), 0)
        self.assertEqual(seen.read_text(encoding="utf-8"), "True False")  # agent waiting, nothing of it run, at that time
        self.assertTrue(agent_marker.exists())  # and it ran once the stand-in's slot freed
        self.assertNotIn(waiting_line, nested_err.read_text(encoding="utf-8"))  # it took no second slot, so never waited


if __name__ == "__main__":
    unittest.main()
