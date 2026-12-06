"""The integration land lock of a two-branch release (issue 875, ADR-release-011).

A release pull request's head is the integration branch itself, so every landing there moves
the release head and restarts its required checks. The release therefore holds the land lock
of the integration branch (the .NET `forge-claim land`, ADR-claims-009) from the moment its head is
fixed until it has merged. The caller of the driver acquires the lock, with a wait, before the
first preview; the driver's preview takes it one-shot when it is free (issue 1376,
ADR-release-008), and `run` re-checks and releases it, through the two calls here.

`call(action, repository, branch, sha)` runs one `forge-claim land <action> --repo <repository>
--branch <branch> --sha <sha>` child through `land_lock_adapter`, with `--release --tries 2` on
`acquire` and `--tries 1` on `release`, and never `--wait`. It returns `{verdict, lock_sha,
detail}` from the one JSON line the child prints:

- `acquire`: `already_held` (the lock is at `sha`), `acquired` (it was free or stale and is now
  at `sha`), `moved`, `held_by` or `lost_to` (`lock_sha` is the holder's sha, `detail` its pull
  request and holder), or `error`;
- `release`: `released` (the lock is gone, whether or not this call removed it), `not_held`
  (the lock is at another sha, `lock_sha`, and was left alone), or `error`.

`error` covers `no_open_pr` (no open release pull request from `branch` has head `sha`, which
`gone` tells apart) and every forge failure; `detail` names it and `lock_sha` is null. The child
retries an `acquire` that fails with a transient forge error (a `gh` timeout, an HTTP 5xx or a
connection failure) once more, after its 20 s first backoff, as `forge-claim` retries a one-shot
`land acquire`; a `release` is tried once, since it runs after the merge and a lock left behind
is stale. `call` never raises: a lock that cannot be released must not fail a published release,
and a child that cannot start or prints a line that is no answer, or an `already_held` or `acquired` that does not
name `sha` as the lock's, is an `error` verdict. A lock
left behind is taken over by the staleness rules of the .NET land lock (D3 once the release pull
request is merged or closed, D4 after 45 minutes idle).
"""

from typing import Any

from agent_tools.claims import land_lock_adapter
from agent_tools.system import siblings

OPTIONS = {"acquire": ("--release", "--tries", "2"), "release": ("--tries", "1")}  # the child's flags, by action
ACTIONS = tuple(OPTIONS)
HELD = "already_held"
NO_OPEN_PR = "no_open_pr"
DETAIL_LIMIT = 240


def gone(lock: dict[str, Any]) -> bool:
    """`lock` is the answer `no_open_pr`: the release pull request is not open at the sha."""
    return lock["verdict"] == "error" and (lock["detail"] or "").startswith(NO_OPEN_PR + ":")


def call(action: str, repository: str, branch: str, sha: str) -> dict[str, Any]:
    """One one-shot land lock call as `{verdict, lock_sha, detail}`; never raises."""
    if action not in ACTIONS:
        raise ValueError(f"no land lock action {action!r}")
    try:
        argv = [*siblings.platform_argv(land_lock_adapter.NAME, land_lock_adapter.ROW), "land", action,
                "--repo", repository, "--branch", branch, "--sha", sha, *OPTIONS[action]]
        result = land_lock_adapter.land(argv)
        detail = None
        if action == "acquire" and result["verdict"] in (HELD, "acquired") and result["lock_sha"] != sha:
            raise ValueError(f"the {result['verdict']} answer holds {result['lock_sha']!r}, not {sha}")
        if result["verdict"] == "error":
            detail = f"{result.get('error')}: {result.get('detail')}"[:DETAIL_LIMIT]
        elif result["pr"] is not None and result["verdict"] in ("held_by", "lost_to", "not_held"):
            detail = f"pull request {result['pr']}" + (f", {result['by']}" if result["by"] else "")
        return {"verdict": result["verdict"], "lock_sha": result["lock_sha"], "detail": detail}
    except Exception as error:  # a lock failure must never fail a published release
        return {"verdict": "error", "lock_sha": None,
                "detail": f"{type(error).__name__}: {error}"[:DETAIL_LIMIT]}
