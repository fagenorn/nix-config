"""`step_problems`: post the problems an agent step's reply reports to the console (#2489, ADR-console-139).

A shipped `*.reply.json` carries an optional `problems` member: a list of `{kind, what, evidence}` objects, `kind` one
of `environment`, `tool`, `task` or `credential`. It is stored with the step's result like any other member. It is not
the verify round's `round.problems` (the failed checks `{{round.problems}}` reads): a prompt that wants this list writes
`{{<step>.problems}}` of an agent step's reply.

`prompt_line(schema)` tells the agent those limits in its prompt, since the schema subset cannot state them.
`entry_problem(problems, where)` is the console's own check (`system.problem_entry.checked`) applied to each entry, so a
reply whose `what` spans two lines or runs past 200 characters, or whose evidence runs past 2000, is a reply that
breaks its schema: `engine_reply.reply_problem` returns it, and the session is asked again once like any other miss,
never graded with an entry the console would refuse.

`post(problems, environ, run=subprocess.run)` runs `console.sprint problem --problem-file -` once per entry, as a
list argv with no shell (`sibling_argv`), the checked `{kind, what, evidence}` entry alone as JSON on stdin (text in argv
cannot carry a NUL or start with `--`). It posts only when `environ` holds both `CONSOLE_SPRINT_ID` and
`CONSOLE_SPRINT_SECRET`: a run outside a sprint keeps the list in its results only.

A step's problems are posted right after the fresh store of its reply, before the visit is graded. Each entry that has
been tried (posted, refused or failed) leaves the marker `sessions/<step>.<visit>.problem-<n>.posted`; `post_visit` posts the
entries with no marker and `recover` does the same for a stored visit the engine stopped before it graded, so an
interrupted visit sends the entries it never reached and never an entry it tried. A kill between a post and its marker
sends that one entry twice. A refused or failed post (a refusal, a failed start or a timeout) is one stderr line
`engine: problem not posted: <why>`, never a `Fault` (the step's outcome is the reply's), and is not sent again: the
entry stays in the run's results file. Retries of console calls belong to the console sprint (#2462, #2473), not to the
engine.
"""

import json
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

from agent_tools.delivery import engine_ledger
from agent_tools.system import problem_entry
from agent_tools.system.siblings import sibling_argv

SPRINT_ENV = "CONSOLE_SPRINT_ID"
SECRET_ENV = "CONSOLE_SPRINT_SECRET"
TIMEOUT_SECONDS = 30
PROMPT_LINE = (
    "Problems: when something outside the task blocked you, the reply's optional `problems` list reports each as "
    f"{{kind, what, evidence}}: kind is one of {', '.join(problem_entry.KINDS)}; what is one line of at most "
    f"{problem_entry.MAX_WHAT} characters with no control character; evidence is at most {problem_entry.MAX_EVIDENCE} "
    "characters. An entry that breaks these limits makes the whole reply break its schema.")


def prompt_line(schema: Mapping) -> str:
    """The prompt's `Problems:` line for an agent step whose reply schema has a `problems` member, else `""`.

    The reply schema subset has no length or line keyword, so the limits `entry_problem` enforces reach the agent here."""
    properties = schema.get("properties")
    return PROMPT_LINE if isinstance(properties, Mapping) and "problems" in properties else ""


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


def post(problems: object, environ: Mapping[str, str], run: Callable = subprocess.run, *,
         settled: Callable[[int], bool] = lambda index: False, settle: Callable[[int], None] = lambda index: None) -> None:
    """Report each entry of `problems` that is not `settled` with `sprint problem`, `settle`-ing it once tried.

    One stderr line for each entry that is not posted."""
    if (not isinstance(problems, list) or not problems or not environ.get(SPRINT_ENV)
            or not environ.get(SECRET_ENV)):
        return
    for index, entry in enumerate(problems):
        if settled(index):
            continue
        _post_one(entry, environ, run)
        settle(index)


def post_visit(run_dir: Path, step: str, number: int, problems: object, environ: Mapping[str, str],
          run: Callable = subprocess.run) -> None:
    """`post` the problems of the visit `step`.`number`, marking each tried entry in the run's `sessions/`."""
    def name(index: int) -> str:
        return f"{step}.{number}.problem-{index + 1}.posted"

    post(problems, environ, run, settled=lambda index: (Path(run_dir) / "sessions" / name(index)).exists(),
         settle=lambda index: engine_ledger.store_session_file(run_dir, name(index), b""))


def recover(run_dir: Path, step: str, number: int, environ: Mapping[str, str], run: Callable = subprocess.run) -> None:
    """`post_visit` for the stored result of a visit the engine stopped before grading: its entries with no marker."""
    try:
        result = json.loads((Path(run_dir) / "results" / f"{step}.{number}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(result, dict):
        post_visit(run_dir, step, number, result.get("problems"), environ, run)


def _post_one(entry: object, environ: Mapping[str, str], run: Callable) -> None:
    try:
        entry = problem_entry.checked(entry)  # the normalized entry: what the console limits the body to
    except ValueError as error:
        _say(str(error))
        return
    argv = [*sibling_argv("console.sprint"), "problem", "--problem-file", "-"]
    try:
        done = run(argv, input=json.dumps(entry), capture_output=True, text=True, env=dict(environ),
                   timeout=TIMEOUT_SECONDS)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        _say(f"{type(error).__name__}: {error}")
        return
    if done.returncode != 0:
        lines = (done.stderr or "").strip().splitlines()
        _say(" ".join(lines[-1].split()) if lines else f"sprint problem exited {done.returncode}")


def _say(why: str) -> None:
    print(f"engine: problem not posted: {why}", file=sys.stderr)
