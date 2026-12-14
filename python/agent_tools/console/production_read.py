"""The console's own read of a project's declared read-only production routes (#2784, ADR-console-151).

A status or what-is-live question is answered from what the console gathers before the session starts, so the session
runs no production command. `read_production(routes, *, run, env, clock, timeout=READ_TIMEOUT_SECONDS)` runs each
`project_question.Route` in turn through `run`, a `subprocess.run`-shaped callable the caller injects: the route's argv
(already wrapped in `devenv shell --` by `project_question.read_only_routes` where the root holds `devenv.nix`) in the
route's cwd, with `env`, stdin closed and `timeout` seconds to answer. `clock()` gives the ISO time each result carries.

It returns one result per route, in the routes' order, and nothing for no routes:

    {"id", "state": "ok", "output", "at"}      the output without each credential-shaped line (`stored_text`), cut to
                                               `MAX_OUTPUT_CHARS`;
    {"id", "state": "failed", "reason", "at"}  the reason in plain words: `exited <n>: <last stderr line, withheld>`
                                               (no line after the colon when stderr was empty), `<word> is not installed
                                               here` for a program that is missing, or `gave no answer within <n> s`.

A route that fails never raises and never stops the routes after it. Only the three failures above are carried as a
result; any other error is the caller's.
"""

import subprocess
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from agent_tools.console import project_question

READ_TIMEOUT_SECONDS = 60
MAX_OUTPUT_CHARS = 4000


def _cut(output: str) -> str:
    """`output` without credential-shaped lines, cut to `MAX_OUTPUT_CHARS`; the cut text is withheld again, since a cut can split a shape."""
    kept = project_question.stored_text(output)
    if len(kept) <= MAX_OUTPUT_CHARS:
        return kept
    return project_question.stored_text(kept[:MAX_OUTPUT_CHARS])


def _exit_reason(code: int, stderr: str) -> str:
    lines = [line.strip() for line in (stderr or "").splitlines() if line.strip()]
    if not lines:
        return f"exited {code}"
    return f"exited {code}: {project_question.stored_text(lines[-1]).strip()}"


def read_production(
    routes: Sequence[project_question.Route], *, run: Callable[..., Any], env: Mapping[str, str],
    clock: Callable[[], str], timeout: float = READ_TIMEOUT_SECONDS,
) -> list[dict]:
    """One result per route (see the module docstring)."""
    results = []
    for route in routes:
        try:
            done = run(list(route.argv), cwd=route.cwd, env=dict(env), stdin=subprocess.DEVNULL, capture_output=True,
                       text=True, timeout=timeout)
        except FileNotFoundError:
            result = {"state": "failed", "reason": f"{route.argv[0]} is not installed here"}
        except subprocess.TimeoutExpired:
            result = {"state": "failed", "reason": f"gave no answer within {timeout:g} s"}
        else:
            if done.returncode == 0:
                result = {"state": "ok", "output": _cut(done.stdout or "")}
            else:
                result = {"state": "failed", "reason": _exit_reason(done.returncode, done.stderr)}
        results.append({"id": route.id, **result, "at": clock()})
    return results
