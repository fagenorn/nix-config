"""The land lock as `landing` asks it: one `forge-claim land` child per call, its answer graded here.

`ask` runs one child through `land_lock_adapter` and returns its one JSON answer; a line that is no JSON answer, or a
`dotnet` row without `AGENT_TOOLS_DOTNET`, is a `Failure` `payload_invalid`. The answer's `verdict` and `error` are
graded, not an exit status: `reading` maps an `acquire` answer (`no_open_pr` is `no-pull`, `usage` a `usage` failure,
any other `error` a failure with its code, detail and `transient`; `land-contended`, `held_by` and `lost_to` are
`contended`), and `failure` is the `Failure` of an `error` answer. A one-shot `acquire` and a release that keeps no
place pass `--tries 1`; a release that keeps a place passes `--keep-place --since <since> --from-step`, so the keeper
follows the session above the step that ends with the call. `forget` runs one `land forget` child and ignores its
answer: a registration it leaves lapses after the land lock's `LEASE_LAPSE`. The lock is never imported.
"""

from __future__ import annotations

from collections.abc import Mapping

from agent_tools.claims import land_lock_adapter
from agent_tools.system import siblings

LOCK_BOUND_MAX = 3000  # the largest `--bound` the child takes
CONTENDED = ("land-contended", "held_by", "lost_to")  # the acquire verdicts of a lock another pull request holds


class Failure(Exception):
    """A closed failure: the code, its detail and whether a retry may succeed."""

    def __init__(self, code: str, detail: object, transient: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail
        self.transient = transient


def _argv(*tail: str) -> list[str]:
    return [*siblings.platform_argv(land_lock_adapter.NAME, land_lock_adapter.ROW), *tail]


def ask(action: str, repo: str, branch: str, sha: str, *, wait: bool = False, since: int | None = None,
        tries: int | None = None, bound: int | None = None) -> dict:
    """The answer of one `forge-claim land <action>` child; a `since` makes a release keep the caller's place at it
    (ADR-claims-013), `tries` caps its tries and `bound` its wait."""
    tail = ["land", action, "--repo", repo, "--branch", branch, "--sha", sha]
    tail += ["--wait"] if wait else []
    tail += ["--bound", str(bound)] if bound is not None else []
    tail += ["--tries", str(tries)] if tries is not None else []
    # `--from-step`: this process ends with the step, so the keeper follows the session above it, as it did in process
    tail += ["--keep-place", "--since", str(since), "--from-step"] if since is not None else []
    try:
        answer = land_lock_adapter.land(_argv(*tail))
    except (ValueError, OSError, siblings.DotnetToolUnset) as error:
        raise Failure("payload_invalid", f"the land lock answered no line: {error}") from None
    if not isinstance(answer, dict) or not isinstance(answer.get("verdict"), str):
        raise Failure("payload_invalid", "the land lock answered no verdict")
    return answer


def forget(repo: str, branch: str, pr: int) -> None:
    """One `land forget` child for `pr`; its answer, or its absence, is ignored."""
    try:
        land_lock_adapter.land(_argv("land", "forget", "--repo", repo, "--branch", branch, "--pr", str(pr)))
    except (ValueError, OSError, siblings.DotnetToolUnset):
        pass  # the registration lapses by itself after LEASE_LAPSE


def failure(answer: dict) -> Failure:
    """The `Failure` of an `error` answer: its code, detail and transient, as the forge failure it reports."""
    code = answer.get("error")
    return Failure(code if isinstance(code, str) else "payload_invalid", answer.get("detail"),
                   answer.get("transient") is True)


def reading(answer: dict, held: Mapping[str, str]) -> dict:
    """The verdict of an acquire answer: `held` maps the lock verdicts that are not contention."""
    verdict = answer["verdict"]
    if verdict == "error" and answer.get("error") == "no_open_pr":
        return {"verdict": "no-pull", "lock": answer}
    if verdict == "error" and answer.get("error") == "usage":
        raise Failure("usage", answer.get("detail"))
    if verdict == "error":
        raise failure(answer)
    if verdict in held:
        return {"verdict": held[verdict], "lock": answer}
    if verdict in CONTENDED:
        return {"verdict": "contended", "lock": answer}
    raise Failure("payload_invalid", f"the land lock answered {verdict}")
