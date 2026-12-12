"""`step_problems`: post the problems an agent step's reply reports to the console (#2489, ADR-console-137).

A shipped `*.reply.json` carries an optional `problems` member: a list of `{kind, what, evidence}` objects, `kind` one
of `environment`, `tool`, `task` or `credential`. It is stored with the step's result like any other member. It is not
the verify round's `round.problems` (the failed checks `{{round.problems}}` reads): a prompt that wants this list writes
`{{<step>.problems}}` of an agent step's reply.

`entry_problem(problems, where)` is the console's own check (`console.problems.checked`) applied to each entry, so a
reply whose `what` spans two lines or runs past 200 characters, or whose evidence runs past 2000, is a reply that
breaks its schema: `engine_reply.reply_problem` returns it, and the session is asked again once like any other miss,
never graded with an entry the console would refuse.

`post(run_dir, step, visit, problems, environ, run=subprocess.run)` runs `console.sprint problem --problem-file -` once
per entry, as a list argv with no shell (`sibling_argv`), the entry as JSON on stdin (text in argv cannot carry a NUL
or start with `--`) and a `key` of the run, step visit and entry index: the console counts a key of the sprint once, so
a post sent again is not counted again. It posts only when `environ` holds both `CONSOLE_SPRINT_ID` and
`CONSOLE_SPRINT_SECRET`: a run outside a sprint keeps the list in its results only. A refusal, a failed start or a
timeout is one stderr line `engine: problem not posted: <why>` and never a `Fault`: the step's outcome is the reply's.
When every entry was posted the visit's progress is on disk (`sessions/<step>.<visit>.problems-posted`) and the visit
is not posted again.

The engine calls `post` right after a fresh `store`, and `recover(run_dir, ledger, environ)` when it continues an open
run: it posts, with the same keys, each agent visit whose result was stored and whose progress is not on disk, so a stop
or a kill after the store, or part-way through the posting, loses no report and counts none twice.
"""

import json
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

from agent_tools.console import problems as console_problems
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
            console_problems.checked(entry)
        except ValueError as error:
            return f"{where}.problems[{index}]: {error}"
    return None


def progress_path(run_dir: Path, step: str, visit: int) -> Path:
    return run_dir / "sessions" / f"{step}.{visit}.problems-posted"


def post(run_dir: Path, step: str, visit: int, problems: object, environ: Mapping[str, str],
         run: Callable = subprocess.run) -> None:
    """Report each entry of `problems` with `sprint problem`; one stderr line for each that is not posted."""
    if (not isinstance(problems, list) or not problems or not environ.get(SPRINT_ENV)
            or not environ.get(SECRET_ENV) or progress_path(run_dir, step, visit).exists()):
        return
    posted = True
    for index, entry in enumerate(problems):
        if not isinstance(entry, dict):
            continue
        payload = json.dumps({**entry, "key": f"{run_dir.name}:{step}.{visit}.{index}"})
        argv = [*sibling_argv("console.sprint"), "problem", "--problem-file", "-"]
        try:
            done = run(argv, input=payload, capture_output=True, text=True, env=dict(environ),
                       timeout=TIMEOUT_SECONDS)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            _say(f"{type(error).__name__}: {error}")
            posted = False
            continue
        if done.returncode != 0:
            posted = False
            lines = (done.stderr or "").strip().splitlines()
            _say(" ".join(lines[-1].split()) if lines else f"sprint problem exited {done.returncode}")
    if posted:
        progress_path(run_dir, step, visit).write_text("posted\n", encoding="utf-8")


def recover(run_dir: Path, ledger: list[dict], environ: Mapping[str, str], run: Callable = subprocess.run) -> None:
    """Post what a stopped or killed engine left unposted: the `problems` of each agent visit with a stored result."""
    visits = sorted({(e["step"], e["visit"]) for e in ledger if e["event"] == "session_starting"})
    stored = {(e["step"], e["visit"]) for e in ledger if e["event"] == "result_stored" and e.get("outcome") is not None}
    for step, visit in visits:
        if (step, visit) not in stored:
            continue
        try:
            result = json.loads((run_dir / "results" / f"{step}.{visit}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(result, dict):
            post(run_dir, step, visit, result.get("problems"), environ, run)


def _say(why: str) -> None:
    print(f"engine: problem not posted: {why}", file=sys.stderr)
