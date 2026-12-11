"""One portable answer to "is this process running?" for tests that check a killed process is gone.

`os.kill(pid, 0)` succeeds for a zombie, and `/proc` exists only on Linux, so the state is read
with `ps`, which Linux and macOS both have. A killed process passes through two dead states before its pid
goes: zombie (`Z`) and then `X` (dead, being reaped); both read as not alive, so a read in the window between
them cannot call a killed process alive.
"""
import os
import subprocess

from agent_tools.system.process_programs import PS


def process_alive(pid: int) -> bool:
    """True when `pid` exists and is neither a zombie (state `Z`) nor being reaped (state `X`); raises when `ps` cannot answer.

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
    return not state.startswith(("Z", "X"))
