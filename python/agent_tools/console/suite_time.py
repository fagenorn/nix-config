"""The console's reading of each project's suite time over the weeks (issue 2140).

`read(root, now)` reads locally and calls no forge. When the project's contract declares
`bindings.workflow.tests.record`, it takes up to `WEEKS` weekly points of the sum of the timings file on
`refs/remotes/origin/<integration branch>`: for each of the `WEEKS` week boundaries `now - k * 7 days`
(`k` from `WEEKS - 1` down to 0), the file as of the last commit that touches it with a commit time before the
boundary, found by one first-parent `git log` (the integration branch's own history, so a commit made before a
boundary but merged after it is dated by its merge) and read by `git show`. A boundary before the file's first commit gives no point.
The reading is `SuiteTime(weeks, text)`: `weeks` the sums in seconds, oldest first, and `text` the latest sum
with the change since the point a week earlier in plain words, for example
`Suite time 20 min 40 s, 35 s slower than a week ago` (`faster`, or `the same as a week ago`; with one point only
`Suite time 20 min 40 s`). None is the answer for a project with no record declaration, no contract that resolves
or no commit of the file.

A failed git read or an unreadable timings file raises; the service keeps the last reading and prints one stderr line.
`wire` is the entry the view carries as a project's `suite_time`: `{"weeks": [seconds, ...], "text": "<text>"}`.
"""

import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from agent_tools.project_contract import resolve_project
from agent_tools.verification import suite_record

WEEKS = 12
WEEK_SECONDS = 7 * 86400
GIT_SECONDS = 30


@dataclass(frozen=True)
class SuiteTime:
    weeks: tuple[float, ...]
    text: str


def wire(reading: SuiteTime) -> dict:
    return {"weeks": list(reading.weeks), "text": reading.text}


def duration(seconds: float) -> str:
    minutes, rest = divmod(round(seconds), 60)
    if not minutes:
        return f"{rest} s"
    return f"{minutes} min {rest} s" if rest else f"{minutes} min"


def sentence(weeks: tuple[float, ...]) -> str:
    latest = f"Suite time {duration(weeks[-1])}"
    if len(weeks) < 2:
        return latest
    change = round(weeks[-1]) - round(weeks[-2])
    if not change:
        return f"{latest}, the same as a week ago"
    return f"{latest}, {duration(abs(change))} {'slower' if change > 0 else 'faster'} than a week ago"


def _git(root: str, *args: str) -> str:
    done = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, timeout=GIT_SECONDS,
                          check=False)
    if done.returncode != 0:
        detail = (done.stderr.strip().splitlines() or [f"exit {done.returncode}"])[0]
        raise RuntimeError(f"git {args[0]} failed: {detail}")
    return done.stdout


def read(root: str, now: float, resolve: Callable[[str], Mapping] = resolve_project.resolve) -> SuiteTime | None:
    try:
        contract = resolve(root)
        record = (contract["bindings"]["workflow"].get("tests") or {}).get("record")
        branch = contract["bindings"]["vcs"]["integration_branch"]
    except Exception:
        return None
    if record is None:
        return None
    path = record["timings"]
    commits = [(sha, int(at)) for sha, at in (
        line.split() for line in _git(root, "log", "--first-parent", "--format=%H %ct", f"refs/remotes/origin/{branch}",
                                      "--", path).splitlines())]
    sums: dict[str, float] = {}
    weeks = []
    for back in range(WEEKS - 1, -1, -1):
        boundary = now - back * WEEK_SECONDS
        sha = next((sha for sha, at in commits if at < boundary), None)
        if sha is None:
            continue
        if sha not in sums:
            sums[sha] = float(sum(suite_record.load_timings(_git(root, "show", f"{sha}:{path}")).values()))
        weeks.append(sums[sha])
    if not weeks:
        return None
    return SuiteTime(tuple(weeks), sentence(tuple(weeks)))
