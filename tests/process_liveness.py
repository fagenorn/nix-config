"""One portable answer to "is this process running?" for tests that check a killed process is gone.

`os.kill(pid, 0)` succeeds for a zombie, and `/proc` exists only on Linux, so the state is read
with `ps`, which Linux and macOS both have.

`processes_visible()` asks once per process whether this shell can see and signal a process group:
a throwaway child in its own session must show a `ps` state, and a group SIGKILL must end it, all
within `PROBE_LIMIT_SECONDS`. A sandboxed shell answers False, and `require_process_visibility(test)`
then skips the test with `SANDBOXED`, so it counts as not measured; the probe starts and ends only
its own child. Tests of the probe call `processes_visible.cache_clear()` in setUp and in cleanup.
"""
import functools
import os
import signal
import subprocess
import sys
import time

from agent_tools.system.process_programs import PS

SANDBOXED = "this shell cannot see or signal processes (sandboxed): not measured"
PROBE_LIMIT_SECONDS = 30
REAP_LIMIT_SECONDS = 2  # how long the probe waits for its child after its own kill, which a sandbox may refuse


def process_alive(pid: int) -> bool:
    """True when `pid` exists and is not a zombie (state `Z`); raises when `ps` cannot answer.

    The state is read through the system `ps` by absolute path (`process_programs.PS`), never a bare `ps`: the procps `ps`
    first on PATH drops the first letter of the state column, so a sleeping or stopped process reads blank and a zombie's
    `Zs` reads `s` (ADR-system-008).
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    answer = subprocess.run([PS, "-o", "stat=", "-p", str(pid)], capture_output=True, text=True,
                            check=False)
    state = answer.stdout.strip()
    if answer.returncode == 1 and not state and not answer.stderr.strip():
        return False  # `ps` selected no process: the pid is gone
    if answer.returncode != 0:
        raise RuntimeError(f"ps could not inspect pid {pid}: exit {answer.returncode}: "
                           f"{answer.stderr.strip()}")
    if not state:
        raise RuntimeError(f"ps reported no state for pid {pid} but exited 0")
    return not state.startswith("Z")


@functools.cache
def processes_visible() -> bool:
    """True when a throwaway child in its own session shows a `ps` state and a group SIGKILL ends it."""
    deadline = time.monotonic() + PROBE_LIMIT_SECONDS
    child = None
    try:
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                 start_new_session=True, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        answer = subprocess.run(["ps", "-o", "stat=", "-p", str(child.pid)], capture_output=True,
                                text=True, check=False,
                                timeout=max(deadline - time.monotonic(), 0.001))
        if answer.returncode != 0 or not answer.stdout.strip():
            return False
        os.killpg(child.pid, signal.SIGKILL)
        child.wait(timeout=max(deadline - time.monotonic(), 0.001))
        return True
    except (OSError, subprocess.SubprocessError):
        return False
    finally:
        if child is not None:
            try:
                child.kill()
            except OSError:
                pass
            try:
                child.wait(timeout=REAP_LIMIT_SECONDS)  # a refused kill leaves the child to end itself, not to hold the test
            except subprocess.TimeoutExpired:
                pass


def require_process_visibility(test) -> None:
    """Skip `test` as not measured, with `SANDBOXED`, when this shell cannot see or signal processes."""
    if not processes_visible():
        test.skipTest(SANDBOXED)


@functools.cache
def process_tables_answer() -> bool:
    """True when the process tables answer the slot ancestry check: ps, lsof and /proc show this process what it has open
    (a sandboxed shell's lsof does not show a process its own open file). Asked of a slot file this process holds open."""
    import tempfile
    from pathlib import Path

    from agent_tools.hosts import slot_ancestry

    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "slot-0.lock"
        with open(path, "wb"):
            return slot_ancestry.holding([path]) is not None


def require_process_tables(test) -> None:
    """Skip `test` as not measured, with `SANDBOXED`, when the process tables cannot answer who holds a slot file."""
    if not process_tables_answer():
        test.skipTest(SANDBOXED)
