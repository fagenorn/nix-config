"""The console's own read of a project's declared read-only production routes (#2784, ADR-console-151).

A status or what-is-live question is answered from what the console gathers before the session starts, so the session
runs no production command. `read_production(routes, *, run, env, clock, timeout=READ_TIMEOUT_SECONDS)` runs each
`project_question.Route` in turn through `run`, a `subprocess.run`-shaped callable the caller injects: the route's argv
(already wrapped in `devenv shell --` by `project_question.read_only_routes` where the root holds `devenv.nix`, and then
started behind `START_MARK`, so devenv's start-up lines are cut from the output and the reason) in the route's cwd, with `env`, stdin closed and `timeout` seconds to answer. `clock()` gives the ISO time each result carries.

It returns one result per route, in the routes' order, and nothing for no routes:

    {"id", "state": "ok", "output", "at"}      the output without each credential-shaped line (`stored_text`), cut to
                                               `MAX_OUTPUT_CHARS`;
    {"id", "state": "failed", "reason", "at"}  the reason in plain words: `exited <n>: <last stderr line, withheld>`
                                               (no line after the colon when stderr was empty), `<word> is not installed
                                               here` for a program that is missing, or `gave no answer within <n> s`.

A route that fails never raises and never stops the routes after it: a program that cannot be started (`<word> could
not be run: <reason>`, a missing exec bit or directory) or whose output cannot be decoded (`its output could not be read`) is a
failed result like the three above. A `cancel` event, when given, is handed to `run` and ends the read in progress; a route
not yet read when it is set is `the console is stopping`.
"""

import subprocess
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from agent_tools.console import project_question

READ_TIMEOUT_SECONDS = 60
MAX_OUTPUT_CHARS = 4000
STOPPING_REASON = "the console is stopping"
START_MARK = "agent-tools console: the declared program starts here"
START_SCRIPT = 'echo "$0"; echo "$0" >&2; exec "$@"'


def launch_argv(argv: Sequence[str]) -> list[str]:
    """`argv`, started behind `START_MARK` printed on both streams when it runs in `devenv shell --`: devenv's own start-up lines
    (tasks, hints, what the shell prints as it is entered) come first and are not the program's, so what follows the mark is."""
    if len(argv) > 3 and tuple(argv[:3]) == ("devenv", "shell", "--"):
        return [*argv[:3], "sh", "-c", START_SCRIPT, START_MARK, *argv[3:]]
    return list(argv)


def _after_mark(text: str) -> str:
    """`text` after the first line that is `START_MARK`; all of it when there is none (devenv failed before the program)."""
    head, found, tail = ("\n" + text).partition("\n" + START_MARK + "\n")
    return tail if found else text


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
    clock: Callable[[], str], timeout: float = READ_TIMEOUT_SECONDS, cancel: threading.Event | None = None,
) -> list[dict]:
    """One result per route (see the module docstring)."""
    results = []
    for route in routes:
        extra = {} if cancel is None else {"cancel": cancel}
        try:
            if cancel is not None and cancel.is_set():
                result = {"state": "failed", "reason": STOPPING_REASON}
            else:
                done = run(launch_argv(route.argv), cwd=route.cwd, env=dict(env), stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=timeout, **extra)
                if done.returncode == 0:
                    result = {"state": "ok", "output": _cut(_after_mark(done.stdout or ""))}
                else:
                    result = {"state": "failed", "reason": _exit_reason(done.returncode, _after_mark(done.stderr or ""))}
        except FileNotFoundError:
            result = {"state": "failed", "reason": f"{route.argv[0]} is not installed here"}
        except subprocess.TimeoutExpired:
            result = {"state": "failed", "reason": f"gave no answer within {timeout:g} s"}
        except OSError as error:
            reason = project_question.stored_text(error.strerror or type(error).__name__).strip()
            result = {"state": "failed", "reason": f"{route.argv[0]} could not be run: {reason}"}
        except ValueError:  # UnicodeError included
            result = {"state": "failed", "reason": "its output could not be read"}
        results.append({"id": route.id, **result, "at": clock()})
    return results
