"""`unrelated_red`: whether a red head failed outside the change, so the delivery reruns it before a CI fix (issue 2166).

Read-only: it reads the forge and the git worktree and the delivery's ledger, and never asks the forge for a write. The rerun
itself is the `ci-rerun` lifecycle step of `land-attempt`, a guard-judged command; this module only answers which run it
starts next. It is exposed as `landing unrelated --holder <h> --worktree-path <w> --integration-branch <i> --repo <o/n>
--pr <n> --head <sha>`.

The first reading of a delivery (`classify`) reads, at the head:

- the newest `pull_request` Actions run of each workflow of the pull request, which is `failed` only when it failed (a newer
  run that did not fail supersedes an older failure), and every `pull_request` run of the pull request with its `run_attempt`;
- the failed jobs of each failed run and, of each failed job's log, the `suite-runner: failed <member>` lines (the line
  ADR-console-106 records as rerun evidence; a `failed part` line names no member). A failed job whose log names none is
  a gate or aggregate job that failed because a job it needs did: it is ignored while another failed job of its run names a
  member, and a run no failed job of which names one is unread;
- the change's paths, `touched_tests.changed_paths` over `origin/<integration>...HEAD`.

The answer is the verdict and its members:

- `rerun` (`run`, `runs`, `members`, `touched`, `head`): every failed run named a member, none is a touched path (judged
  over all of them, the first `MAX_MEMBERS` shown) and every run of the head is at its first attempt. `run` is the next run to start again and `runs` the whole set, in run order.
- `related`: a member is a touched path (`members`, `touched`).
- `unread`: no failed run, a failed run with no failed job, or a failed run none of whose failed jobs names a member.
- `rerun-seen`: a run of the head is past its first attempt and the delivery did not rerun it (`runs`).

Later visits read the delivery's ledger (`land_tally`), never the forge, because the delivery's own rerun makes a run's
`run_attempt` 2: the set the delivery's first `rerun` result stored is the set. With that set, its head the asked head and
every `ci-rerun` visit since it began graded `ok`:

- `rerun` again, with the next run of the set that has no `ci-rerun` visit;
- `rerun-done` once every run of the set has one (the same members, `runs` and `head`).

`spent` answers every other later visit: a `ci-rerun` visit before the set began, one that was not `ok` (refused, failed,
exhausted or cut), a visit after `rerun-done`, or another head. The rerun is once per delivery and is never invalidated
within one, so a continue or a new attempt keeps it spent; a new delivery has none.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from agent_tools.delivery import land_tally, touched_tests
from agent_tools.system import forge_api

FAILED_MEMBER = re.compile(r"^(?:\S+Z )?suite-runner: failed (\S+)\s*$", re.MULTILINE)
MAX_MEMBERS = 50


class Unreadable(Exception):
    """A reading that cannot be made: the closed code, its detail and whether a retry may succeed."""

    def __init__(self, code: str, detail: object, transient: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail
        self.transient = transient


def _is_id(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _pages(path: str) -> list:
    try:
        return forge_api.api_pages(path)
    except forge_api.ForgeError as error:
        raise Unreadable(error.code, error.detail, error.transient) from None


def _listed(pages: Sequence, key: str) -> list[dict]:
    found: list[dict] = []
    for page in pages:
        listed = page.get(key) if isinstance(page, dict) else None
        if not isinstance(listed, list) or not all(isinstance(entry, dict) for entry in listed):
            raise Unreadable("payload_invalid", f"the Actions listing has no {key} list")
        found.extend(listed)
    return found


def _runs_of(repo: str, pr: int, head: str) -> list[dict]:
    """Every `pull_request` run of the pull request at `head`, each with an integer id and a string workflow id."""
    listed = _listed(_pages(f"repos/{repo}/actions/runs?event=pull_request&head_sha={head}&per_page=100"),
                     "workflow_runs")
    found = []
    for run in listed:
        numbers = [pull.get("number") for pull in run.get("pull_requests") or [] if isinstance(pull, dict)]
        if run.get("event") == "pull_request" and run.get("head_sha") == head and pr in numbers:
            if not _is_id(run.get("id")) or not _is_id(run.get("run_attempt")):
                raise Unreadable("payload_invalid", "an Actions run has no id or run_attempt")
            found.append(run)
    return found


def _newest_failed(runs: Sequence[dict]) -> list[dict]:
    """The newest run of each workflow, in run id order, when it failed: a newer run that did not fail supersedes it."""
    newest: dict[object, dict] = {}
    for run in runs:
        key = run.get("workflow_id")
        stamp = (str(run.get("created_at") or ""), run["id"])
        if key not in newest or stamp > (str(newest[key].get("created_at") or ""), newest[key]["id"]):
            newest[key] = run
    return sorted((run for run in newest.values() if run.get("conclusion") == "failure"), key=lambda run: run["id"])


def _failed_jobs(repo: str, run_id: int) -> list[int]:
    jobs = _listed(_pages(f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100"), "jobs")
    return [job["id"] for job in jobs if job.get("conclusion") == "failure" and _is_id(job.get("id"))]


def _job_members(repo: str, job_id: int) -> list[str]:
    """The members one failed job's log names, in order and once each; a log that cannot be read names none."""
    try:
        _, text = forge_api.run_gh(["api", f"repos/{repo}/actions/jobs/{job_id}/logs"])
    except forge_api.ForgeError:
        return []
    found: list[str] = []
    for member in FAILED_MEMBER.findall(text):
        if member not in found:
            found.append(member)
    return found


def touches(member: str, touched: Sequence[str]) -> bool:
    """Whether the member (a path, possibly with a `::` test part) is one of the touched paths."""
    path = member.split("::", 1)[0]
    return any(changed == path or changed.endswith("/" + path) for changed in touched)


def _touched(worktree: str, integration_branch: str) -> list[str]:
    try:
        return touched_tests.changed_paths(Path(worktree), f"origin/{integration_branch}")
    except (touched_tests.GitError, OSError) as error:
        raise Unreadable("compare_failed", str(error)) from None


def classify(repo: str, pr: int, head: str, worktree: str, integration_branch: str) -> dict:
    """The first reading of a red head: `rerun`, `related`, `unread` or `rerun-seen` (see the module docstring)."""
    runs = _runs_of(repo, pr, head)
    failed = _newest_failed(runs)
    if not failed:
        return {"verdict": "unread", "detail": "no failed pull request run of the head"}
    seen = sorted(run["id"] for run in runs if run["run_attempt"] > 1)
    if seen:
        return {"verdict": "rerun-seen", "runs": seen}
    members: list[str] = []
    for run in failed:
        jobs = _failed_jobs(repo, run["id"])
        named = [_job_members(repo, job) for job in jobs]
        if not any(named):  # a gate job that fails only because a job it needs failed names none: the run needs one that does
            return {"verdict": "unread", "detail": f"no failed job of run {run['id']} names a member"}
        members.extend(member for names in named for member in names if member not in members)
    touched = _touched(worktree, integration_branch)
    hit = [member for member in members if touches(member, touched)]
    if hit:
        return {"verdict": "related", "members": hit[:MAX_MEMBERS], "touched": touched}
    ids = [run["id"] for run in failed]
    return {"verdict": "rerun", "run": ids[0], "runs": ids, "members": members[:MAX_MEMBERS], "touched": touched,
            "head": head}


def next_visit(holder: str, head: str) -> dict | None:
    """The answer a later visit reads from the delivery's ledger, None when it has no set and no `ci-rerun` visit."""
    visits = land_tally.ci_rerun_visits(holder)
    stored: Mapping | None = land_tally.rerun_set(holder)
    if stored is None:
        return {"verdict": "spent"} if visits else None
    runs = stored.get("runs")
    if (not isinstance(runs, list) or not all(_is_id(run) for run in runs) or stored.get("head") != head
            or land_tally.reruns_before_set(holder) or land_tally.rerun_done(holder)
            or any(outcome != "ok" for outcome in visits)):
        return {"verdict": "spent"}
    kept = {name: stored.get(name) for name in ("runs", "members", "touched", "head")}
    if len(visits) >= len(runs):
        return {"verdict": "rerun-done", **kept}
    return {"verdict": "rerun", "run": runs[len(visits)], **kept}


def unrelated(holder: str, repo: str, pr: int, head: str, worktree: str, integration_branch: str) -> dict:
    """The answer of one `unrelated` visit: the ledger's when the delivery's rerun began or is spent, else `classify`."""
    try:
        later = next_visit(holder, head)
    except land_tally.TallyError as error:
        raise Unreadable(error.code, error.detail) from None
    return later if later is not None else classify(repo, pr, head, worktree, integration_branch)
