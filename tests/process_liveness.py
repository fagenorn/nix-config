"""One portable answer to "is this process running?" for tests that check a killed process is gone.

`os.kill(pid, 0)` succeeds for a zombie, and `/proc` exists only on Linux, so the state is read
with `ps`, which Linux and macOS both have.
"""
import os
import subprocess


def process_alive(pid: int) -> bool:
    """True when `pid` exists and is not a zombie (state `Z`); raises when `ps` cannot answer."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    answer = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True,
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
