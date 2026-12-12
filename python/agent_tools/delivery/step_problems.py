"""`step_problems`: post the problems an agent step's reply reports to the console (#2489, ADR-console-135).

A shipped `*.reply.json` carries an optional `problems` member: a list of `{kind, what, evidence}` objects, `kind` one
of `environment`, `tool`, `task` or `credential`, `what` and `evidence` non-blank strings. It is stored with the step's
result like any other member. It is not the verify round's `round.problems` (the failed checks `{{round.problems}}`
reads): a prompt that wants this list writes `{{<step>.problems}}` of an agent step's reply.

`post(problems, environ, run=subprocess.run)` runs `console.sprint problem --kind <kind> --what <what> --evidence
<evidence>` once per entry, as a list argv with no shell (`sibling_argv`, the way `engine_batch` runs `sprint ask`), in
the inherited environment. It posts only when `environ` holds both `CONSOLE_SPRINT_ID` and `CONSOLE_SPRINT_SECRET`: a
run outside a sprint keeps the list in its results only. A refusal, a failed start or a timeout is one stderr line
`engine: problem not posted: <why>` and never a `Fault`: the step's outcome is the reply's, as without the member.
The engine calls it once, right after a fresh `store`, never for an adopted or resumed stored result, so a resume does
not post twice and a crash between the store and the post loses that post rather than counting it twice.
"""

import subprocess
import sys
from collections.abc import Callable, Mapping

from agent_tools.system.siblings import sibling_argv

SPRINT_ENV = "CONSOLE_SPRINT_ID"
SECRET_ENV = "CONSOLE_SPRINT_SECRET"
TIMEOUT_SECONDS = 30


def post(problems: object, environ: Mapping[str, str], run: Callable = subprocess.run) -> None:
    """Report each entry of `problems` with `sprint problem`; one stderr line for each that is not posted."""
    if not isinstance(problems, list) or not environ.get(SPRINT_ENV) or not environ.get(SECRET_ENV):
        return
    for entry in problems:
        if not isinstance(entry, dict):
            continue
        argv = [*sibling_argv("console.sprint"), "problem", "--kind", str(entry.get("kind")),
                "--what", str(entry.get("what")), "--evidence", str(entry.get("evidence"))]
        try:
            done = run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, env=dict(environ),
                       timeout=TIMEOUT_SECONDS)
        except (OSError, subprocess.SubprocessError) as error:
            _say(f"{type(error).__name__}: {error}")
            continue
        if done.returncode != 0:
            lines = (done.stderr or "").strip().splitlines()
            _say(" ".join(lines[-1].split()) if lines else f"sprint problem exited {done.returncode}")


def _say(why: str) -> None:
    print(f"engine: problem not posted: {why}", file=sys.stderr)
