"""The `test-files +files` justfile recipe (issue 2087): it runs the files it is given through the
suite runner, in parallel, and the runner names each failed file. The tests extract the recipe's
command from the justfile and run it with `nix` stubbed to print a fake tools directory."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import comment_lint

TIER = "integration"  # it runs the real justfile recipe through `just`, with `nix` stubbed

REPO_ROOT = Path(__file__).resolve().parents[1]

PASSING = "import unittest\nclass T(unittest.TestCase):\n    def test_it(self):\n        pass\n"
FAILING = "import unittest\nclass T(unittest.TestCase):\n    def test_it(self):\n        self.fail('boom')\n"


JUST = shutil.which("just")


def recipe_text() -> str:
    """The recipe as `just` prints it, attributes and body."""
    done = subprocess.run([JUST, "--justfile", str(REPO_ROOT / "justfile"), "--show", "test-files"],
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


class TestFilesRecipe(unittest.TestCase):
    def run_recipe(self, files: list[str], work: Path, nix_script: str,
                   extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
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
        env = {"PATH": f"{bin_dir}:{python_dir}:{Path(JUST).parent}:/usr/bin:/bin", "HOME": str(work),
               "VERIFY_SLOT_DIR": str(work / "slots"), "STUB_ARGV": str(work / "argv.txt"),
               **(extra_env or {})}
        return subprocess.run([JUST, "--justfile", str(REPO_ROOT / "justfile"), "--working-directory", str(work),
                               "test-files", *files], cwd=work, env=env,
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


if __name__ == "__main__":
    unittest.main()
