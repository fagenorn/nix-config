"""`step_problems`: post the problems an agent step's reply reports to the console (#2489, ADR-console-139).

A shipped `*.reply.json` carries an optional `problems` member: a list of `{kind, what, evidence}` objects, `kind` one
of `environment`, `tool`, `task` or `credential`. It is stored with the step's result like any other member. It is not
the verify round's `round.problems` (the failed checks `{{round.problems}}` reads): a prompt that wants this list writes
`{{<step>.problems}}` of an agent step's reply.

`entry_problem(problems, where)` is the console's own check (`system.problem_entry.checked`) applied to each entry, so a
reply whose `what` spans two lines or runs past 200 characters, or whose evidence runs past 2000, is a reply that
breaks its schema: `engine_reply.reply_problem` returns it, and the session is asked again once like any other miss,
never graded with an entry the console would refuse.

`post(problems, environ, run=subprocess.run)` runs `console.sprint problem --problem-file -` once per entry, as a
list argv with no shell (`sibling_argv`), the checked `{kind, what, evidence}` entry alone as JSON on stdin (text in argv
cannot carry a NUL or start with `--`). It posts only when `environ` holds both `CONSOLE_SPRINT_ID` and
`CONSOLE_SPRINT_SECRET`: a run outside a sprint keeps the list in its results only.

A step's problems are posted at most once, right after the fresh store of its reply; a continued, re-entered or
adopted run never posts a stored visit's problems again. A refused or failed post (a refusal, a failed start or a
timeout) is one stderr line `engine: problem not posted: <why>`, never a `Fault` (the step's outcome is the reply's),
and is not sent again: the entry stays in the run's results file. Retries of console calls belong to the console
sprint (#2462, #2473), not to the engine.
"""

import json
import subprocess
import sys
from collections.abc import Callable, Mapping

from agent_tools.system import problem_entry
from agent_tools.system.siblings import sibling_argv

SPRINT_ENV = "CONSOLE_SPRINT_ID"
SECRET_ENV = "CONSOLE_SPRINT_SECRET"
TIMEOUT_SECONDS = 30


def entry_problem(problems: object, where: str = "reply") -> str | None:
    """None when every entry of `problems` is one the console stores, else the first reason it would refuse."""
    if not isinstance(problems, list):
        return None
    for index, entry in enumerate(problems):
        try:
            problem_entry.checked(entry)
        except ValueError as error:
            return f"{where}.problems[{index}]: {error}"
    return None


def post(problems: object, environ: Mapping[str, str], run: Callable = subprocess.run) -> None:
    """Report each entry of `problems` with `sprint problem`; one stderr line for each that is not posted."""
    if (not isinstance(problems, list) or not problems or not environ.get(SPRINT_ENV)
            or not environ.get(SECRET_ENV)):
        return
    for entry in problems:
        try:
            entry = problem_entry.checked(entry)  # the normalized entry: what the console limits the body to
        except ValueError as error:
            _say(str(error))
            continue
        argv = [*sibling_argv("console.sprint"), "problem", "--problem-file", "-"]
        try:
            done = run(argv, input=json.dumps(entry), capture_output=True, text=True, env=dict(environ),
                       timeout=TIMEOUT_SECONDS)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            _say(f"{type(error).__name__}: {error}")
            continue
        if done.returncode != 0:
            lines = (done.stderr or "").strip().splitlines()
            _say(" ".join(lines[-1].split()) if lines else f"sprint problem exited {done.returncode}")


def _say(why: str) -> None:
    print(f"engine: problem not posted: {why}", file=sys.stderr)
