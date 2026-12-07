"""Support for the tests that run a workflow step's replay script against stand-in commands.

It lives outside the test files so that the fail proof, which keeps every test file as it is when it removes a
change, runs the tests without this guard in its run without the change: a stand-in the shell cannot run then
no longer fails the test naming it.
Run: just test-files tests/test_dotnet_solution_job.py
"""

import os
import shutil
import subprocess
from pathlib import Path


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
