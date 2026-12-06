"""Issue claims on GitHub issue comments (issue 623): acquire, renew, release and status.

Source entry `python -m agent_tools.claims.forge_claim`, library `agent_tools.claims.forge_markers`. One
session at a time delivers a forge issue, and every fact is held in issue comments called
markers. A claim is a `claim` marker and the `in-progress`
label is only a filter over it. Contention is settled by the marker contest (D2): the smallest
live claim comment id of the issue wins, and `acquire` never steals a claim, stale or not, except one
whose holder provably no longer runs (the D6 early takeover).

Subcommands: each of `acquire`, `renew`, `release`, `park` and `status` takes `--repo <owner/name>
--issue <n> --holder <host>/<batch_id>` (a session without a batch uses `<host>/session-<id>`).
`acquire` and `renew` also take an optional `--branch <name>`, recorded as the claim's `branch`
field (the staleness activity source); `release` takes `--reason` (default `done`); `park` takes
`--stop <name>` (see D12); `status` takes no more. `acquire` posts the claim and adds the `in-progress` label. `status` reports the
verdict and never takes a claim. `acquire` and `renew` also record the caller's Claude Code session
(`CLAUDE_CODE_SESSION_ID`) as `session` and its console sprint (`CONSOLE_SPRINT_ID`, never the sprint
secret) as `sprint`, each only when the environment holds a value of its form, so a claim names the
session that holds it; `renew` removes either field it cannot record, so a renewed claim never names
an earlier session, and keeps a claim's `took` and `tookbranch` only when it records the same session and
sprint again. A batch holder (`<host>/<id>` whose id does not begin `session-`) records its runner's process instead: the nearest ancestor of the caller that this host's session registry shows running, and none when no ancestor shows one. They also record the caller's own running process from its session's registry record as
`pid` and, on a host with `/proc`, `pstart` (its start time), only when exactly one running record
names the session; `renew` removes both when it cannot.

D3, a renewal changes the body: `renew` rewrites the claim's first line with `renewed=<n+1>`
so the edit always moves the server's `updated_at`, then re-lists and reports `not_held` when
the claim was ended meanwhile. A holder renews before each irreversible step and stops on
`not_held`.

D7, labels: a label is ensured (HTTP 422 means it exists) before it is added; removing a label
that is not there is success.

D8, output: every call, a usage error included, prints exactly one JSON object on one stdout
line with the keys `command`, `repo`, `issue`, `holder`, `verdict`, `comment_id` and `by`.
Exit 0 carries `acquired`, `already_held`, `renewed`, `released` and every `status` verdict
(`free`, `held_by`, `stale`, `takeover-eligible`) and `parked`; exit 3 is contention (`acquire` answers `held_by` or `lost_to`,
`renew`, `release` and `park` answer `not_held`); exit 1 is a forge error (`verdict: "error"`, `error`
the `ForgeError` code, `detail`, and `transient`, true when the error is a transport error: a
`gh` timeout, an HTTP 5xx or a connection failure); exit 2 is usage (`verdict: "error"`,
`error: "usage"`, `detail` the parser's message), and `-h`/`--help` alone prints argparse help
and exits 0. Verdict-specific keys: `acquire` and `status` add `released_by_owner` (the claim
ids ended by a ticked owner-action box) and `released_abandoned` (the claim ids released as
abandoned, D6, `[]` when none), `release` adds `label_removed`, and `status` adds
`activity_at` (UTC, null when free). Every
`acquire` answer, an error included, also carries `takeover`: null, or after an early takeover (D6)
an object with `claim` (the taken claim's id), `holder` (its holder), `branch` (its branch, or null),
`worktree` (the claimed worktree's path, null when it cannot be found in this repository) and
`uncommitted` (that worktree's uncommitted paths from `git status --porcelain -z`, `[]` when clean,
null when unreadable); a handover (D12) adds `reason`: `handover`.

D9, ending is append-only: `release` posts an `end` marker first, then edits the claim to
`released=<reason>`, retires the issue's obsolete `owner-action` markers and removes
`in-progress` only when no other live claim remains, restoring it when a claim was acquired
between its listing and the removal. A delayed `renew` PATCH can drop the `released` field but
never the `end`, so a released claim cannot come back. A `release` retried after any step past
the `end` failed finishes the remaining steps and answers `released`, but only for the issue's
newest claim: a holder whose old claim was followed by another gets `not_held` and leaves that
claim untouched. A repeat `release` of the newest claim after a complete one likewise answers
`released` (exit 0) and changes nothing.

D10, owner-action retirement: `renew` and `release` end every live `owner-action` marker that
names their claim, a `status` whose verdict is `free`, `held_by`, `stale` or `takeover-eligible`
ends every live stale-claim `owner-action` naming a claim other than the winner's (`renewed`, or `released`
when that claim is gone), a `stale` or `takeover-eligible` one also ends the winner's own (`withdrawn`: a
stale claim asks nobody, so a prompt posted before is withdrawn and none is posted), and the `owner-action` label
goes when none of any reason remains live on the issue. Retirement ends only markers that carry a
`claim` field: a claim-less marker, or a prompt of another reason such as a verify-pending
prompt, is never ended here and counts as live, so it keeps the label.

D4, branch activity: a claim recorded with `--branch` counts the branch's last push (the
repository activity API for `refs/heads/<branch>`) and the `updated_at` of the pull requests
whose head is that branch as activity beside its own renewals; a claim with no branch counts only
its own `updated_at`.

D5, server now: "now" is the server's `Date` header of `gh api --include rate_limit`
(`forge_api.server_now`), never the host clock, so a skewed host clock changes no verdict. A
claim is stale when `now - activity >= 24 hours` and abandoned when `now - activity >= 72 hours`, where
activity is the latest of the claim's own `updated_at` (moved by each renewal, D3) and the branch activity of D4.

D6, stale and abandoned: a stale claim (24 hours) is never stolen, except by the early takeover below, and
asks nobody: `status` answers `stale`, posts no `owner-action` marker, adds no label and withdraws any
stale-claim prompt posted before (D10); `acquire` against it is `held_by`. A claim idle for 72 hours is
abandoned and is released by the next `status` or `acquire` of another holder (never of its own holder, whose
`acquire` resumes it). `status` judges it for another holder's winner before the early-takeover verdict (which
keeps working below 72 hours); `acquire` judges it where it would answer `held_by`, reading the server clock
there, so every contended `acquire` reads it. The release reads the activity and the server time first, takes a
fresh listing and ends only a claim still live with the body and `updated_at` it judged: the `end` marker
(reason `abandoned`) is the commit point, then the claim's `owner-action` prompts are ended (`released`),
`in-progress` is removed the restoring way (a claim acquired meanwhile keeps it) and `released=abandoned` is
written last, as the completion mark. The verb then runs once more from a new listing and never judges
abandonment again in that invocation. Every `status` and `acquire` first finishes any claim ended `abandoned`
that lacks `released` (a retry after a lost reply or a failed label call) and whose `end` marker an author in
`forge_owner_action.TRUSTED` posted (judged on one trusted listing, taken only when there is such a claim: an `end`
of any other author alone ends nothing for good, since deleting it restores the claim, and the edit that cannot be
undone is never made on its word), and answers it in `released_abandoned` with the claims it released itself. A box ticked on a prompt posted before is still
honoured by the next `status` or `acquire`, only while the claim it names is live and still stale at that
moment: the claim is ended (reason `owner-action`), edited to `released=owner-action`, and the marker ended
(reason `released`). An honour that ends a claim removes `in-progress` the same restoring way. A box ticked on
a claim that is no longer stale is ended (reason `renewed`) and releases nothing.

An honour reads the server time and the branch activity first, then takes a fresh listing and ends
the claim right after judging that listing's `updated_at`, so a renewal that landed before that
listing is never undone. A renewal that lands between that listing and the end, or a branch push
after the activity read, can still lose the claim; the holder's `renew` then answers `not_held`
(D3).

D6 early takeover: a claim whose holder provably no longer runs is taken over at once by a manager of
the same sprint, with no day's wait and no owner box. `acquire` takes it when all hold: the claim
records `sprint` and `pid` (and `session`; a batch claim records its runner's process, which alone decides, and may name no session), or `session` and `sprint` alone (a claim written before the process was recorded, with neither `pid` nor `pstart`), and then must also have had no renewal, push or pull request activity for 24 hours, read before the final listing, and no live session running in its worktree; its holder's host (the text before the first `/`) is this host
(`hostname -s`); the caller's session and sprint are recorded in its environment, the session differs
from the claim's and the sprint equals it; and `agent_tools.claims.claim_takeover` reads the claim's
session as gone: this host's Claude Code session registry (the default root's profiles always among
it, whatever `CLAUDE_ACCOUNTS_DIR` names), read whole without an error, shows the caller's own session
running, and the process the claim records (a running session rewrites its record when its id changes,
so a missing record is no proof) and every record of the claim's session are shown dead by the
console's strict process check and a conclusive reading. Anything else, a registry, profile or record
that cannot be read (an entry that is not a readable regular file included) or a malformed record of
any session, keeps the rule above. The claimed worktree is the one `git worktree list` registers for
the branch and does not mark prunable. `acquire` reads the claimed worktree first, then takes a fresh
listing and ends the claim only when the fresh claim's whole body and `updated_at` are the ones it
judged and the registry, read again, still shows the session gone. The `end` marker carries
`reason=holder-gone`, `successor` and `sprint` (the caller's). Only the caller whose `end` is the
claim's first, in comment order, goes on: the claim is edited to `released=holder-gone`, its
owner-action prompts are retired (`released`), and the caller's claim records `took=<the taken
claim's id>` and the former branch when `--branch` is absent; a caller whose `end` came second
acquires as if the issue were free. The takeover never resets, cleans, stashes or discards the
worktree: it reports it, reading git with no repository-selecting variable and no optional lock.
A takeover survives a retry and a re-call: when no claim is live and the issue's newest claim was first ended, in comment order, `holder-gone` by an `end` marker whose `successor` and `sprint` are the caller's, `acquire` finishes the steps left (the `released` edit only when absent, the prompt retirement) and claims as the takeover would (a replacement claim that loses to a claim of the same holder reports the takeover only when the winner records the caller's session, sprint and `took`); any other first `end`, such as one of `release --reason holder-gone` or another successor's, grants nothing. A caller whose own live claim records its session, its sprint and `took` gets the report again with `already_held`. Within one invocation the tries share the worktree report read before the claim changed hands, so a retry reports what was read then and runs no git command. A claim of the caller's own holder that records another session, gone under the same rule (a batch relaunched under the same holder), is taken over in place: after the same fresh-listing and registry checks it is edited to the caller's `session`, `sprint` and process and `took=<its own id>` with `tookbranch` (the branch it
had, `-` for none, so a later renewal's `--branch` cannot change the replayed report); only when a new listing's winner is that claim and still records them are the owner-action prompts that were live before the edit retired (`renewed`), (a prompt posted and labelled meanwhile keeps the label, restored after the removal when a new listing shows it live) and `already_held` carries the report; a retry of that invocation retires those prompts only, and a later call none. When a listing shows the claim released, another winner or another session's identity, `acquire` goes on as it would for that winner. A claim that records the caller's session and no `took`, or another sprint, stays `already_held` with no edit.
`status` answers `takeover-eligible` (exit 0, `by` the holder) for a claim of another holder that qualifies and is not abandoned; it posts no owner-action prompt, withdraws the winner's own and adds no label, so its caller goes on to `acquire`, which decides alone and checks everything again.

D12, handover: `park --repo --issue --holder --stop <name>` edits the holder's live claim to record
`stopped=<name>`, the stop a run ended at for the owner's decision (`not_held` when the holder holds no live
claim; the claim is otherwise unchanged), and `renew` removes the field, so the run's own continue clears it. `acquire`
hands a live claim marked `stopped` to a caller of another holder on the claim's holder host (`hostname -s`) whose
sprint (`CONSOLE_SPRINT_ID`) equals the claim's recorded `sprint`: no session, process or day's wait is read,
because the run stopped for the owner. It reads the claimed worktree, takes a fresh listing and goes on only when
the fresh claim's whole body and `updated_at` are the ones it judged and it is still marked and eligible (a
renewal, which clears `stopped`, or an edit in between keeps the claim); then it posts an `end` with
`reason=handover`, `successor` (the caller's holder) and `sprint`, edits the claim to `released=handover` and the
caller's claim records `took=<the handed claim's id>` and the former branch when `--branch` is absent, as for an
early takeover (D6); only the caller whose `end` is the claim's first goes on, and a retry finishes the steps left.
A claim not marked `stopped`, or another host's or sprint's, is `held_by` as ever.

The `land` subcommand (`land acquire|release|status|refresh|hold`, issue 629; `land release --keep-place
--since <forge seconds>` keeps the caller's place in the queue, issue 1999, and starts the hidden `land keep`
beater, which follows the session above this process's step when the hidden `--from-step` says a step process
runs it; `land forget --repo --branch --pr <n>` deletes the return registrations and free times of that pull
request and nothing else, once, never retried) is the cross-host land lock
of `agent_tools.claims.forge_land_lock`: `main` routes it there and reports its usage errors in its
own one-line shape. `land acquire --release` (issue 875) acquires it for a release pull request,
and with `--wait --follow-head` at that pull request's current head (issue 901).

The `owner-action` subcommand (`owner-action post|end|status`, issue 636, D6) is
`agent_tools.claims.forge_owner_action`: the decision, conflict and needs-label markers a batch posts
for the owner. They carry no `claim` field, and claim retirement (`retire_obsolete`,
`retire_owner_actions`) ends only owner-action markers that name a claim, so `status`, `renew`
and `release` never end one of them or remove the label while one lives.

D11, transport retry (issue 740): `acquire`, `renew`, `release`, `status`, a one-shot `land
acquire`, `land release` and `owner-action status` retry the whole verb when it fails with a
transient `ForgeError` (a `gh` timeout, an HTTP 5xx or a connection failure): three tries, 20 s
then 40 s between them. The verb is retried whole, never one gh call inside it, because each is
idempotent for its holder under a lost reply (#623), so a retry finishes the same outcome
(`already_held` for an acquire whose claim landed). Each gh call also has its own 30 s timeout, so
a hanging forge holds a retried verb for about 150 s (3 x 30 s + 60 s), more when earlier calls of
a try answer slowly: a caller gives the command a Bash timeout well above that (the delivery
programs give 20 minutes). `land acquire --wait` keeps its own D8 bound and is never wrapped;
`owner-action post`, `owner-action end`, `land status`, `land refresh` (its holder runs it
again within minutes) and `land hold` run once. Every exit-1 line carries
`transient`: true when the error was a transport error (the tries ran out). A retried `land
acquire` that raised after it sent a create or a swap reports `acquired`, not `already_held`, for
a lock then found at its sha: the programs recheck the base on `acquired`. The hidden `--tries <1..3>` of
`land acquire` (a usage error with `--wait`) and `land release` caps the tries of that retry, the backoff
unchanged; the hidden `--bound <0..3000>` of `land acquire --wait` (a usage error without `--wait`) replaces
the D8 bound of the wait. A retried `renew`
also sheds the `owner-action` label its lost-reply retirement left behind.
"""
import argparse
import json
import os
import re
import sys
import time
from collections.abc import Callable, Collection, Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from agent_tools.claims import claim_takeover
from agent_tools.claims import forge_land_lock
from agent_tools.claims import forge_owner_action
from agent_tools.claims import forge_markers as fm
from agent_tools.claims.forge_markers import Marker
from agent_tools.system import forge_api
from agent_tools.system.forge_api import ForgeError

CLAIM_KIND = "claim"
IN_PROGRESS = ("in-progress", "FBCA04")
STALE_AFTER = timedelta(hours=24)
ABANDONED_AFTER = timedelta(hours=72)
ABANDONED_REASON = "abandoned"
WITHDRAWN_REASON = "withdrawn"
RELEASE_BOX = "Release this claim"
TAKEOVER_REASON = "holder-gone"
HANDOVER_REASON = claim_takeover.HANDOVER_REASON
STOPPED = claim_takeover.STOPPED_FIELD
STOP_NAME = r"[a-z][a-z0-9-]*"
CALLER_KEYS = (*claim_takeover.IDENTITY_KEYS, *claim_takeover.PROCESS_KEYS)
TOOK_KEYS = ("took", "tookbranch")
NO_BRANCH = "-"
TICKED = re.compile(rf"\s*[-*] \[[xX]\] {RELEASE_BOX}\s*")

CONTENDED, FORGE_ERROR, USAGE = 3, 1, 2

TRIES = 3
BACKOFF = (20, 40)  # seconds slept after the first and after the second transient failure
sleep = time.sleep  # a module attribute so tests patch it


class UsageError(Exception):
    """The command line was rejected; carries the parser's message."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        raise UsageError(message)


def _pattern(regex: str, what: str):
    def check(value: str) -> str:
        if not re.fullmatch(regex, value):
            raise argparse.ArgumentTypeError(f"{what} {value!r} is outside {regex}")
        return value
    return check


def _issue(value: str) -> int:
    if not re.fullmatch(r"[0-9]+", value) or int(value) < 1:
        raise argparse.ArgumentTypeError(f"issue {value!r} is not an integer of at least 1")
    return int(value)


def _seconds(value: str) -> int:
    if not re.fullmatch(r"[0-9]+", value):
        raise argparse.ArgumentTypeError(f"{value!r} is not a non-negative integer")
    return int(value)


def _ranged(low: int, high: int, what: str) -> Callable[[str], int]:
    def parse(value: str) -> int:
        if not re.fullmatch(r"[0-9]+", value) or not low <= int(value) <= high:
            raise argparse.ArgumentTypeError(f"{what} {value!r} is not an integer from {low} to {high}")
        return int(value)
    return parse


def _hold_seconds(value: str) -> int:
    if not re.fullmatch(r"[0-9]+", value) or int(value) > forge_land_lock.HOLD_MAX:
        raise argparse.ArgumentTypeError(f"seconds {value!r} is not an integer from 0 to {forge_land_lock.HOLD_MAX}")
    return int(value)


REPO = _pattern(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", "repo")
HOLDER = _pattern(r"[A-Za-z0-9][A-Za-z0-9.-]*/[A-Za-z0-9][A-Za-z0-9._-]*", "holder")
BRANCH = _pattern(r"[A-Za-z0-9_][A-Za-z0-9_./-]*", "branch")
SHA = _pattern(r"[0-9a-f]{40}", "sha")
REASON = _pattern(r"[A-Za-z0-9._:/@+-]+", "reason")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="forge-claim", description="Claim a forge issue so one session delivers it.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("acquire", "renew", "release", "park", "status"):
        sub = commands.add_parser(name)
        sub.add_argument("--repo", required=True, type=REPO)
        sub.add_argument("--issue", required=True, type=_issue)
        sub.add_argument("--holder", required=True, type=HOLDER)
        if name in ("acquire", "renew"):
            sub.add_argument("--branch", type=BRANCH, default=None)
        elif name == "release":
            sub.add_argument("--reason", type=REASON, default="done")
        elif name == "park":
            sub.add_argument("--stop", required=True, type=_pattern(STOP_NAME, "stop"))
    owner = commands.add_parser("owner-action")
    forge_owner_action.add_actions(owner)
    land = commands.add_parser("land")
    actions = land.add_subparsers(dest="action", required=True)
    for name in forge_land_lock.ACTIONS:
        sub = actions.add_parser(name)
        sub.add_argument("--repo", required=True, type=REPO)
        sub.add_argument("--branch", required=True, type=BRANCH)
        if name != "forget":
            sub.add_argument("--sha", required=True, type=SHA)
        if name == "acquire":
            sub.add_argument("--wait", action="store_true")
            sub.add_argument("--release", action="store_true")
            sub.add_argument("--follow-head", action="store_true")
            sub.add_argument("--lease", action="store_true")
            sub.add_argument("--bound", type=_ranged(0, forge_land_lock.BOUND, "bound"), default=None,
                             help=argparse.SUPPRESS)
            sub.add_argument("--tries", type=_ranged(1, TRIES, "tries"), default=None, help=argparse.SUPPRESS)
        elif name == "release":
            sub.add_argument("--tries", type=_ranged(1, TRIES, "tries"), default=None, help=argparse.SUPPRESS)
            sub.add_argument("--keep-place", action="store_true")
            sub.add_argument("--since", type=_seconds, default=None)
            sub.add_argument("--from-step", action="store_true", help=argparse.SUPPRESS)
        elif name == "hold":
            sub.add_argument("--seconds", type=_hold_seconds, default=0)
            sub.add_argument("--detach", action="store_true")
            sub.add_argument("--owner", type=int, default=None, help=argparse.SUPPRESS)
            sub.add_argument("--owner-start", default=None, help=argparse.SUPPRESS)
        elif name == "forget":
            sub.add_argument("--pr", required=True, type=_issue)
        elif name == "keep":
            sub.add_argument("--pr", required=True, type=_issue)
            sub.add_argument("--since", required=True, type=_seconds)
            sub.add_argument("--seconds", type=_hold_seconds, default=forge_land_lock.HOLD_BOUND)
            sub.add_argument("--owner", type=int, default=None, help=argparse.SUPPRESS)
            sub.add_argument("--owner-start", default=None, help=argparse.SUPPRESS)
    return parser


def _result(args: argparse.Namespace, verdict: str, comment_id: int | None = None,
            by: str | None = None, **extra: Any) -> dict[str, Any]:
    return {"command": args.command, "repo": args.repo, "issue": args.issue, "holder": args.holder,
            "verdict": verdict, "comment_id": comment_id, "by": by, **extra}


def _holder_of(marker: Marker | None) -> str | None:
    return marker.fields.get("holder") if marker is not None else None


def _mark_in_progress(args: argparse.Namespace) -> None:
    forge_api.ensure_label(args.repo, *IN_PROGRESS)
    forge_api.add_label(args.repo, args.issue, IN_PROGRESS[0])


def retire_owner_actions(slug: str, issue: int, markers: list[Marker], claim_id: int | None,
                         reason: str, only: Collection[int] | None = None) -> list[int]:
    """End the live `owner-action` markers naming `claim_id` (every one naming a claim when None,
    only those in `only` when given) with `reason` (D10). A marker with no `claim` field is never
    ended here (issue 636, D6). When none is live but those ended, the label is removed, and with
    `only` a new listing puts it back when a prompt posted meanwhile is live. Returns the ids ended."""
    live = [m for m in markers if m.kind == forge_owner_action.KIND and fm.is_live(m, markers)]
    named = sorted(m.comment_id for m in live if "claim" in m.fields
                   and (claim_id is None or m.fields["claim"] == str(claim_id))
                   and (only is None or m.comment_id in only))
    for comment_id in named:
        fm.end(slug, issue, comment_id, reason)
    if named and not any(m.comment_id not in named for m in live):
        forge_api.remove_label(slug, issue, forge_owner_action.LABEL[0])
        if only is not None:
            again = fm.list_markers(slug, issue)
            if any(m.kind == forge_owner_action.KIND and fm.is_live(m, again) for m in again):
                forge_api.ensure_label(slug, *forge_owner_action.LABEL)
                forge_api.add_label(slug, issue, forge_owner_action.LABEL[0])
    return named


def branch_activity(slug: str, claim: Marker) -> list[datetime]:
    """The last push and the newest pull request `updated_at` of the claim's branch, when it
    records one and they exist (D4)."""
    branch = claim.fields.get("branch")
    if not branch:
        return []
    return [m for m in (fm.latest_push(slug, branch), fm.latest_pr_event(slug, branch)) if m is not None]


def activity_at(slug: str, claim: Marker) -> datetime:
    """The claim's latest activity: its `updated_at`, and, only when it records a branch, the
    branch's last push and the newest `updated_at` of the branch's pull requests (D4)."""
    return max([claim.updated_at, *branch_activity(slug, claim)])


def is_stale(activity: datetime, now: datetime) -> bool:
    return now - activity >= STALE_AFTER


def is_abandoned(activity: datetime, now: datetime) -> bool:
    return now - activity >= ABANDONED_AFTER


def release_abandoned(slug: str, issue: int, claim: Marker) -> bool:
    """End `claim`, judged abandoned, when a fresh listing still shows it live with the body and
    `updated_at` it was judged at; the `end` (reason `abandoned`) is the commit point and
    `finish_abandoned` does the rest. True when this call ended the claim."""
    markers = fm.list_markers(slug, issue)
    fresh = next((m for m in markers if m.comment_id == claim.comment_id), None)
    if fresh is None or not fm.is_live(fresh, markers) or not _unchanged(fresh, claim):
        return False
    fm.end(slug, issue, claim.comment_id, ABANDONED_REASON)
    finish_abandoned(slug, issue, fm.list_markers(slug, issue))
    return True


def finish_abandoned(slug: str, issue: int, markers: list[Marker]) -> tuple[list[int], list[Marker]]:
    """Finish the release of every claim of the issue an `end` marker ended as abandoned and that
    carries no `released` field (an earlier try stopped after the `end`): its prompts are ended,
    `in-progress` is settled (a claim acquired since keeps it) and `released=abandoned` is written
    last, as the completion mark. Returns the claim ids finished, ascending, and a fresh listing
    when it finished any (else `markers`)."""
    named = {int(m.fields["of"]) for m in markers if m.kind == fm.END_KIND
             and m.fields.get("reason") == ABANDONED_REASON and m.fields.get("of", "").isdigit()}
    pending = [m for m in markers if m.kind == CLAIM_KIND and m.fields.get("issue") == str(issue)
               and m.comment_id in named and "released" not in m.fields]
    if pending:
        # The `end` alone can be deleted, but the edit below cannot be undone: only an `end` of a trusted author
        # (`forge_owner_action.TRUSTED`) is finished, judged on one trusted listing taken when there is one to judge.
        trusted = {m.comment_id for m in fm.list_markers(slug, issue, forge_owner_action.TRUSTED)}
        by_trusted = {int(m.fields["of"]) for m in markers if m.comment_id in trusted and m.kind == fm.END_KIND
                      and m.fields.get("reason") == ABANDONED_REASON and m.fields.get("of", "").isdigit()}
        pending = [m for m in pending if m.comment_id in by_trusted]
    for claim in sorted(pending, key=lambda m: m.comment_id):
        if not retire_owner_actions(slug, issue, markers, claim.comment_id, "released"):
            _retired_owner_action_label(slug, issue, markers, claim.comment_id)  # a retried release
        _settle_in_progress(slug, issue)
        fm.edit(slug, claim.comment_id, fm.with_fields(claim, released=ABANDONED_REASON))
    if not pending:
        return [], markers
    return sorted(m.comment_id for m in pending), fm.list_markers(slug, issue)


def _withdraw_prompts(slug: str, issue: int, markers: list[Marker], winner_id: int) -> None:
    """A stale claim asks nobody: end every live stale-claim prompt posted before (D6, D10), the
    winner's `withdrawn`, another claim's as `retire_obsolete` words it."""
    gone = retire_obsolete(slug, issue, markers, winner_id)
    rest = [m for m in markers if m.comment_id not in gone]
    if not retire_owner_actions(slug, issue, rest, winner_id, WITHDRAWN_REASON):
        _retired_owner_action_label(slug, issue, rest, winner_id)  # a retried withdrawal: its prompt is ended already


def _ticked(marker: Marker) -> bool:
    return any(TICKED.fullmatch(line) for line in marker.body.splitlines()[1:])


def _live_owner_actions(markers: list[Marker]) -> list[Marker]:
    return [m for m in markers if m.kind == forge_owner_action.KIND and fm.is_live(m, markers)]


def _claim_named(markers: list[Marker], owner_action: Marker) -> Marker | None:
    return next((m for m in markers if m.kind == CLAIM_KIND
                 and str(m.comment_id) == owner_action.fields.get("claim")), None)


def honour_ticks(slug: str, issue: int, markers: list[Marker]) -> tuple[list[Marker], list[int]]:
    """Honour the ticked release boxes of the issue's live stale-claim `owner-action` markers (D6).

    Returns the markers to continue with (a fresh listing when anything was ended) and the
    claim ids released, ascending. The server clock is read at most once, and only when a
    ticked box exists."""
    ticked = [m for m in _live_owner_actions(markers)
              if m.fields.get("issue") == str(issue) and m.fields.get("reason") == "stale-claim"
              and _ticked(m)]
    if not ticked:
        return markers, []
    now: datetime | None = None
    released: list[int] = []

    def judge(owner_action: Marker, snapshot: list[Marker],
              early: tuple[Marker, list[datetime]] | None = None
              ) -> tuple[Marker | None, str, list[datetime]]:
        """Returns the named claim, the verdict and the branch activity judged. `early` is the
        claim as an earlier listing showed it and its branch activity, read before `snapshot`
        was taken, so only the `updated_at` comparison follows `snapshot`."""
        nonlocal now
        claim = _claim_named(snapshot, owner_action)
        if claim is None or claim.comment_id in released or not fm.is_live(claim, snapshot):
            return claim, "released", []
        now = forge_api.server_now() if now is None else now
        if early is None:
            moments = branch_activity(slug, claim)
        elif claim.fields.get("branch") != early[0].fields.get("branch"):
            return claim, "renewed", []  # only a renewal since the earlier listing changes the branch
        else:
            moments = early[1]
        return claim, ("stale" if is_stale(max([claim.updated_at, *moments]), now) else "renewed"), moments

    def still_ticked(owner_action: Marker, snapshot: list[Marker]) -> Marker | None:
        return next((m for m in _live_owner_actions(snapshot)
                     if m.comment_id == owner_action.comment_id and _ticked(m)), None)

    for marker in ticked:
        current = still_ticked(marker, markers)
        if current is None:
            continue  # ended, or untick, since the listing this loop started from
        claim, verdict, moments = judge(current, markers)
        if verdict == "stale":
            # The snapshot can be old: a renewal ends the box and moves the claim. The branch
            # activity was read after that snapshot; judge once more, on it and a fresh listing,
            # immediately before the irreversible end of the claim, so no forge read sits between
            # that listing and the end.
            early = (claim, moments)
            markers = fm.list_markers(slug, issue)
            current = still_ticked(current, markers)
            if current is None:
                continue
            claim, verdict, _ = judge(current, markers, early)
        if verdict == "stale":
            fm.end(slug, issue, claim.comment_id, "owner-action")
            fm.edit(slug, claim.comment_id, fm.with_fields(claim, released="owner-action"))
            fm.end(slug, issue, current.comment_id, "released")
            released.append(claim.comment_id)
        else:
            fm.end(slug, issue, current.comment_id, verdict)
    again = fm.list_markers(slug, issue)
    if released:
        # Like release: a claim acquired between `again` and the removal gets its label back.
        _, again = _settle_in_progress(slug, issue, again)
    if not _live_owner_actions(again):
        forge_api.remove_label(slug, issue, forge_owner_action.LABEL[0])
    return again, sorted(released)


def retire_obsolete(slug: str, issue: int, markers: list[Marker], keep: int | None) -> list[int]:
    """End every live stale-claim `owner-action` of the issue naming a claim other than `keep` (D10).

    An `owner-action` of any other reason (a verify-pending prompt, say) is never ended here
    but still counts as live, and a marker with no `claim` field is never ended and still counts
    as live for the label (issue 636, D6). The reason is `renewed` when that claim is live in
    `markers`, else `released`. When at least one was ended and no live `owner-action` of any
    reason remains, the `owner-action` label goes. Returns the ended ids, ascending."""
    live = _live_owner_actions(markers)
    kept = None if keep is None else str(keep)
    obsolete = [m for m in live if m.fields.get("reason") == "stale-claim"
                and "claim" in m.fields and m.fields["claim"] != kept]
    for marker in obsolete:
        claim_live = any(c.kind == CLAIM_KIND and str(c.comment_id) == marker.fields.get("claim")
                         and fm.is_live(c, markers) for c in markers)
        fm.end(slug, issue, marker.comment_id, "renewed" if claim_live else "released")
    if obsolete and len(obsolete) == len(live):
        forge_api.remove_label(slug, issue, forge_owner_action.LABEL[0])
    return sorted(m.comment_id for m in obsolete)


def acquire(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    markers, freed = honour_ticks(args.repo, args.issue, fm.list_markers(args.repo, args.issue))
    finished, markers = finish_abandoned(args.repo, args.issue, markers)
    return _acquire(args, markers, freed, finished, True)


def _acquire(args: argparse.Namespace, markers: list[Marker], freed: list[int], abandoned: list[int],
             may_release: bool) -> tuple[int, dict[str, Any]]:
    """`acquire` from `markers`. Where it would answer `held_by` it reads the server clock and, when
    the winner's own `updated_at` is 72 hours old, its activity: an abandoned winner is released and the
    verb runs once more from a new listing, which judges abandonment no more (`may_release`)."""
    match = {"issue": str(args.issue)}
    held = fm.contest(markers, CLAIM_KIND, match)
    winner = held[0] if held else None
    takeover = None
    if (winner is not None and _holder_of(winner) != args.holder
            and claim_takeover.handover_eligible(winner, os.environ)):
        winner, takeover, markers = _hand_over(args, winner, match)
    elif winner is not None and _holder_of(winner) != args.holder and _qualifies(args, winner):
        winner, takeover, markers = _take_over(args, winner, match)
    elif winner is not None and _holder_of(winner) == args.holder:
        winner, takeover, markers = _own_takeover(args, markers, winner, match)
    if winner is None:
        if takeover is None:
            takeover = _resume_takeover(args, markers)
        written = fm.write(args.repo, args.issue, CLAIM_KIND, _claim_fields(args, takeover),
                           f"Claimed by {args.holder}.", match)
        if written.won:
            _mark_in_progress(args)
            return 0, _result(args, "acquired", written.own_id, released_by_owner=freed,
                              released_abandoned=abandoned, takeover=takeover)
        winner = written.winner
        comment_id = winner.comment_id if winner is not None else None
        if _holder_of(winner) == args.holder:
            if takeover is not None and not _records_takeover(winner, takeover):
                takeover = None
            return 0, _result(args, "already_held", comment_id, released_by_owner=freed,
                              released_abandoned=abandoned, takeover=takeover)
        return CONTENDED, _result(args, "lost_to", comment_id, _holder_of(winner), released_by_owner=freed,
                                  released_abandoned=abandoned, takeover=None)
    if _holder_of(winner) == args.holder:
        _mark_in_progress(args)
        return 0, _result(args, "already_held", winner.comment_id, released_by_owner=freed,
                          released_abandoned=abandoned, takeover=takeover)
    if may_release:
        now = forge_api.server_now()
        if now - winner.updated_at >= ABANDONED_AFTER and is_abandoned(activity_at(args.repo, winner), now):
            released = release_abandoned(args.repo, args.issue, winner)
            return _acquire(args, fm.list_markers(args.repo, args.issue), freed,
                            [*abandoned, winner.comment_id] if released else abandoned, False)
    return CONTENDED, _result(args, "held_by", winner.comment_id, _holder_of(winner),
                              released_by_owner=freed, released_abandoned=abandoned, takeover=None)


def _records_takeover(claim: Marker, takeover: dict[str, Any]) -> bool:
    """Whether `claim` records this caller's session and sprint and the taken claim, as this caller's own would."""
    identity = claim_takeover.identity_fields(os.environ)
    return (all(claim.fields.get(k) == identity.get(k) for k in claim_takeover.IDENTITY_KEYS)
            and claim.fields.get("took") == str(takeover["claim"]))


def _unchanged(a: Marker, b: Marker) -> bool:
    return (a.comment_id, a.body, a.updated_at) == (b.comment_id, b.body, b.updated_at)


def _first_end(markers: list[Marker], claim_id: int) -> Marker | None:
    """The `end` marker of lowest comment id naming the claim."""
    return min((m for m in markers if m.kind == fm.END_KIND and m.fields.get("of") == str(claim_id)),
               key=lambda m: m.comment_id, default=None)


def _takeover_report(claim: Marker, report: tuple[str | None, list[str] | None],
                     branch: str | None, reason: str = TAKEOVER_REASON) -> dict[str, Any]:
    found = {"claim": claim.comment_id, "holder": _holder_of(claim), "branch": branch,
             "worktree": report[0], "uncommitted": report[1]}
    return {**found, "reason": reason} if reason == HANDOVER_REASON else found


def _taken_branch(former: Marker, claim: Marker) -> str | None:
    """The branch the takeover found on `former`; an in-place one (`former` is `claim`) kept it in `tookbranch`."""
    recorded = claim.fields.get("tookbranch") if former is claim else None
    if recorded is not None:
        return None if recorded == NO_BRANCH else recorded
    return former.fields.get("branch")


def _finish_takeover(args: argparse.Namespace, markers: list[Marker], claim: Marker,
                     report: tuple[str | None, list[str] | None], reason: str = TAKEOVER_REASON) -> dict[str, Any]:
    """The steps after the takeover's (or handover's) `end`; each is idempotent."""
    if "released" not in claim.fields:
        fm.edit(args.repo, claim.comment_id, fm.with_fields(claim, released=reason))
    if not retire_owner_actions(args.repo, args.issue, markers, claim.comment_id, "released"):
        _retired_owner_action_label(args.repo, args.issue, markers, claim.comment_id)
    return _takeover_report(claim, report, claim.fields.get("branch"), reason)


def _take_over(args: argparse.Namespace, winner: Marker, match: dict[str, str]
               ) -> tuple[Marker | None, dict[str, Any] | None, list[Marker]]:
    """End `winner` when its holder is provably gone: returns the winner to go on with, the report
    (None unless this caller's `end` is the claim's first) and the newest listing. Nothing reads
    the forge between the fresh listing and the end."""
    report = claim_takeover.worktree_report(args.repo, winner.fields.get("branch"))
    read = _read_idle(args, winner, report)
    markers = fm.list_markers(args.repo, args.issue)
    held = fm.contest(markers, CLAIM_KIND, match)
    fresh = held[0] if held else None
    if fresh is None or not _unchanged(fresh, winner) or not _qualifies(args, fresh, read):
        return fresh, None, markers
    identity = claim_takeover.identity_fields(os.environ)
    _kept(args, "takeover_reports")[fresh.comment_id] = report
    end_id = fm.end(args.repo, args.issue, fresh.comment_id, TAKEOVER_REASON,
                    successor=identity["session"], sprint=identity["sprint"])
    again = fm.list_markers(args.repo, args.issue)
    first = _first_end(again, fresh.comment_id)
    if first is None or first.comment_id != end_id:
        held = fm.contest(again, CLAIM_KIND, match)
        return (held[0] if held else None), None, again
    return None, _finish_takeover(args, again, fresh, report), again


def _hand_over(args: argparse.Namespace, winner: Marker, match: dict[str, str]
               ) -> tuple[Marker | None, dict[str, Any] | None, list[Marker]]:
    """End `winner`, a claim its run parked, for this caller (D12): returns the winner to go on with, the report
    (None unless this caller's `end` is the claim's first) and the newest listing. Nothing reads the forge
    between the fresh listing and the end."""
    report = claim_takeover.worktree_report(args.repo, winner.fields.get("branch"))
    markers = fm.list_markers(args.repo, args.issue)
    held = fm.contest(markers, CLAIM_KIND, match)
    fresh = held[0] if held else None
    if fresh is None or not _unchanged(fresh, winner) or not claim_takeover.handover_eligible(fresh, os.environ):
        return fresh, None, markers
    identity = claim_takeover.identity_fields(os.environ)
    _kept(args, "takeover_reports")[fresh.comment_id] = report
    end_id = fm.end(args.repo, args.issue, fresh.comment_id, HANDOVER_REASON,
                    successor=args.holder, sprint=identity["sprint"])
    again = fm.list_markers(args.repo, args.issue)
    first = _first_end(again, fresh.comment_id)
    if first is None or first.comment_id != end_id:
        held = fm.contest(again, CLAIM_KIND, match)
        return (held[0] if held else None), None, again
    return None, _finish_takeover(args, again, fresh, report, HANDOVER_REASON), again


def _kept(args: argparse.Namespace, name: str) -> dict[int, Any]:
    """The store one invocation's tries share: `run_verb` hands every try the same `args`."""
    return vars(args).setdefault(name, {})


def _interrupted_takeover(markers: list[Marker], issue: int, identity: dict[str, str]) -> Marker | None:
    """The issue's newest claim when its first `end` is a takeover by this session and sprint."""
    if "session" not in identity or "sprint" not in identity:
        return None
    claims = [m for m in markers if m.kind == CLAIM_KIND and m.fields.get("issue") == str(issue)]
    if not claims:
        return None
    newest = max(claims, key=lambda m: m.comment_id)
    first = _first_end(markers, newest.comment_id)
    if (first is not None and first.fields.get("reason") == TAKEOVER_REASON
            and first.fields.get("successor") == identity["session"]
            and first.fields.get("sprint") == identity["sprint"]):
        return newest
    return None


def _interrupted_handover(markers: list[Marker], issue: int, holder: str, identity: dict[str, str]) -> Marker | None:
    """The issue's newest claim when its first `end` is a handover to this holder in this sprint."""
    claims = [m for m in markers if m.kind == CLAIM_KIND and m.fields.get("issue") == str(issue)]
    if not claims or "sprint" not in identity:
        return None
    newest = max(claims, key=lambda m: m.comment_id)
    first = _first_end(markers, newest.comment_id)
    if (first is not None and first.fields.get("reason") == HANDOVER_REASON
            and first.fields.get("successor") == holder and first.fields.get("sprint") == identity["sprint"]):
        return newest
    return None


def _resume_takeover(args: argparse.Namespace, markers: list[Marker]) -> dict[str, Any] | None:
    identity = claim_takeover.identity_fields(os.environ)
    reason = TAKEOVER_REASON
    claim = _interrupted_takeover(markers, args.issue, identity)
    if claim is None:
        claim, reason = _interrupted_handover(markers, args.issue, args.holder, identity), HANDOVER_REASON
    if claim is None:
        return None
    report = _kept(args, "takeover_reports").get(claim.comment_id)
    if report is None:
        report = claim_takeover.worktree_report(args.repo, claim.fields.get("branch"))
    return _finish_takeover(args, markers, claim, report, reason)


def _own_takeover(args: argparse.Namespace, markers: list[Marker], winner: Marker, match: dict[str, str]
                  ) -> tuple[Marker | None, dict[str, Any] | None, list[Marker]]:
    """The winner to go on with, the report (None unless the caller's claim records a takeover) and the
    newest listing, for a claim of the caller's own holder."""
    identity = claim_takeover.identity_fields(os.environ)
    if "session" not in identity:
        return winner, None, markers
    if (winner.fields.get("session") == identity["session"] and "sprint" in identity
            and winner.fields.get("sprint") == identity["sprint"]):
        took = winner.fields.get("took")
        if took is None:
            return winner, None, markers
        former = winner if took == str(winner.comment_id) else next(
            (m for m in markers if m.kind == CLAIM_KIND and str(m.comment_id) == took), None)
        if former is None:
            return winner, None, markers
        branch = _taken_branch(former, winner)
        report = _kept(args, "takeover_reports").get(former.comment_id)
        if report is None:
            report = claim_takeover.worktree_report(args.repo, branch)
        ids = _kept(args, "handoff_prompts").get(winner.comment_id) if former is winner else None
        if ids and not retire_owner_actions(args.repo, args.issue, markers, winner.comment_id, "renewed",
                                            only=ids):
            _retired_owner_action_label(args.repo, args.issue, markers, winner.comment_id)
        return winner, _takeover_report(former, report, branch), markers
    if not _qualifies(args, winner):
        return winner, None, markers
    report = claim_takeover.worktree_report(args.repo, winner.fields.get("branch"))
    read = _read_idle(args, winner, report)
    fresh_markers = fm.list_markers(args.repo, args.issue)
    held = fm.contest(fresh_markers, CLAIM_KIND, match)
    fresh = held[0] if held else None
    if fresh is None or not _unchanged(fresh, winner) or not _qualifies(args, fresh, read):
        return fresh, None, fresh_markers
    ids = [m.comment_id for m in fresh_markers if m.kind == forge_owner_action.KIND
           and m.fields.get("claim") == str(fresh.comment_id) and fm.is_live(m, fresh_markers)]
    _kept(args, "takeover_reports")[fresh.comment_id] = report
    _kept(args, "handoff_prompts")[fresh.comment_id] = ids
    fields = {k: v for k, v in fresh.fields.items() if k not in CALLER_KEYS}
    fields.update(_caller_fields(os.environ, args.holder))
    fields.update(took=str(fresh.comment_id), tookbranch=fresh.fields.get("branch") or NO_BRANCH)
    fm.edit(args.repo, fresh.comment_id, fm.rewritten(fresh, fields))
    again = fm.list_markers(args.repo, args.issue)
    held = fm.contest(again, CLAIM_KIND, match)
    now = held[0] if held else None
    if (now is None or now.comment_id != fresh.comment_id
            or now.fields.get("session") != identity["session"]
            or now.fields.get("sprint") != identity["sprint"]
            or now.fields.get("took") != str(fresh.comment_id)):
        return now, None, again
    if ids and not retire_owner_actions(args.repo, args.issue, again, fresh.comment_id, "renewed", only=ids):
        _retired_owner_action_label(args.repo, args.issue, again, fresh.comment_id)
    return now, _takeover_report(fresh, report, fresh.fields.get("branch")), again


def _read_idle(args: argparse.Namespace, claim: Marker, report: tuple[str | None, list[str] | None]
               ) -> tuple[bool, str | None] | None:
    """What a claim that records no process needs read from the forge before the caller's final listing:
    whether it is stale (branch activity and server time, read now) and its worktree; None for any other."""
    if claim.fields.get("pid") is not None:
        return None
    return is_stale(activity_at(args.repo, claim), forge_api.server_now()), report[0]


def _qualifies(args: argparse.Namespace, claim: Marker,
               read: tuple[bool, str | None] | None = None) -> bool:
    """`claim_takeover.qualifies`, with the proof a claim that records no process also needs: 24 hours
    unrenewed (`read`, taken before the final listing, else read now) and no live session in its worktree
    (always read last, locally)."""
    def idle() -> bool:
        stale, worktree = read or _read_idle(args, claim, claim_takeover.worktree_report(
            args.repo, claim.fields.get("branch"))) or (False, None)
        caller = claim_takeover.identity_fields(os.environ).get("session", "")
        return stale and not claim_takeover.worktree_held(worktree, caller)
    return claim_takeover.qualifies(claim, os.environ, idle)


def _caller_fields(environ: Mapping[str, str], holder: str) -> dict[str, str]:
    """The fields naming the caller's session, sprint and the process that holds `holder`'s claim (a batch's
    runner, else the caller's own), each only when it can be recorded."""
    return {**claim_takeover.identity_fields(environ), **claim_takeover.process_fields(environ, holder)}


def _claim_fields(args: argparse.Namespace, takeover: dict[str, Any] | None) -> dict[str, str]:
    fields = {"issue": str(args.issue), "holder": args.holder}
    branch = args.branch or (takeover or {}).get("branch")
    if branch:
        fields["branch"] = branch
    fields.update(_caller_fields(os.environ, args.holder))
    if takeover:
        fields["took"] = str(takeover["claim"])
    return fields


def renew(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    markers = fm.list_markers(args.repo, args.issue)
    held = fm.contest(markers, CLAIM_KIND, {"issue": str(args.issue)})
    winner = held[0] if held else None
    if winner is None or _holder_of(winner) != args.holder:
        return CONTENDED, _result(args, "not_held", None, _holder_of(winner))
    previous = winner.fields.get("renewed", "0")
    count = int(previous) if previous.isdigit() else 0
    updates = {"renewed": str(count + 1)}
    if args.branch:
        updates["branch"] = args.branch
    identity = claim_takeover.identity_fields(os.environ)
    same = all(k in identity and identity[k] == winner.fields.get(k) for k in claim_takeover.IDENTITY_KEYS)
    fields = {k: v for k, v in winner.fields.items() if k not in (*CALLER_KEYS, *TOOK_KEYS, STOPPED)}
    fields.update(updates)
    fields.update(_caller_fields(os.environ, args.holder))
    if same:
        fields.update({k: winner.fields[k] for k in TOOK_KEYS if k in winner.fields})
    fm.edit(args.repo, winner.comment_id, fm.rewritten(winner, fields))
    again = fm.list_markers(args.repo, args.issue)
    if not any(m.comment_id == winner.comment_id and fm.is_live(m, again) for m in again):
        return CONTENDED, _result(args, "not_held", winner.comment_id)
    if not retire_owner_actions(args.repo, args.issue, again, winner.comment_id, "renewed"):
        _retired_owner_action_label(args.repo, args.issue, again, winner.comment_id)  # a retried renew
    return 0, _result(args, "renewed", winner.comment_id)


def park(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    markers = fm.list_markers(args.repo, args.issue)
    held = fm.contest(markers, CLAIM_KIND, {"issue": str(args.issue)})
    winner = held[0] if held else None
    if winner is None or _holder_of(winner) != args.holder:
        return CONTENDED, _result(args, "not_held", None, _holder_of(winner))
    fm.edit(args.repo, winner.comment_id, fm.rewritten(winner, {**winner.fields, STOPPED: args.stop}))
    again = fm.list_markers(args.repo, args.issue)
    if not any(m.comment_id == winner.comment_id and fm.is_live(m, again) for m in again):
        return CONTENDED, _result(args, "not_held", winner.comment_id)
    return 0, _result(args, "parked", winner.comment_id)


def _last_release(markers: list[Marker], issue: int, holder: str, reason: str) -> Marker | None:
    """The claim a retried `release` finishes: the issue's newest claim, when it is the holder's
    and an `end` marker with `reason` ended it. Its release may have stopped after the `end`
    (the `released` edit, the owner-action retirement or a label call failed), or a delayed
    `renew` PATCH may have dropped its `released` field (D9); every remaining step is idempotent.
    An older claim of the holder is never one: a later claim means its release is long over."""
    claims = [m for m in markers if m.kind == CLAIM_KIND and m.fields.get("issue") == str(issue)]
    newest = max(claims, key=lambda m: m.comment_id, default=None)
    if newest is None or _holder_of(newest) != holder:
        return None
    ended = any(m.kind == fm.END_KIND and m.fields.get("of") == str(newest.comment_id)
                and m.fields.get("reason") == reason for m in markers)
    return newest if ended else None


def _retired_owner_action_label(slug: str, issue: int, markers: list[Marker], claim_id: int) -> None:
    """Remove the `owner-action` label a retried release's retirement left behind: when the claim
    had an `owner-action` marker and none of the issue is live any more (D10)."""
    named = any(m.kind == forge_owner_action.KIND and m.fields.get("claim") == str(claim_id) for m in markers)
    if named and not _live_owner_actions(markers):
        forge_api.remove_label(slug, issue, forge_owner_action.LABEL[0])


def _settle_in_progress(slug: str, issue: int,
                        markers: list[Marker] | None = None) -> tuple[bool, list[Marker]]:
    """Remove the `in-progress` label when no live claim remains, judged on `markers` (a fresh
    listing when None). Returns whether it stays removed and the newest listing taken.

    Removal is not atomic with the listing that justified it, so a listing after the removal
    restores the label when a claim was acquired in between (that acquirer's own labelling may
    have come first)."""
    match = {"issue": str(issue)}
    markers = fm.list_markers(slug, issue) if markers is None else markers
    if fm.contest(markers, CLAIM_KIND, match):
        return False, markers
    forge_api.remove_label(slug, issue, IN_PROGRESS[0])
    markers = fm.list_markers(slug, issue)
    if fm.contest(markers, CLAIM_KIND, match):
        forge_api.ensure_label(slug, *IN_PROGRESS)
        forge_api.add_label(slug, issue, IN_PROGRESS[0])
        return False, markers
    return True, markers


def release(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    markers = fm.list_markers(args.repo, args.issue)
    mine = [m for m in fm.contest(markers, CLAIM_KIND, {"issue": str(args.issue)})
            if _holder_of(m) == args.holder]
    if mine:
        claim = mine[0]
        fm.end(args.repo, args.issue, claim.comment_id, args.reason)
    else:
        claim = _last_release(markers, args.issue, args.holder, args.reason)
        if claim is None:
            # Nothing of this holder's to end; a free issue still sheds a label an earlier release
            # left behind, and a live claim of anyone else keeps it.
            return CONTENDED, _result(args, "not_held",
                                      label_removed=_settle_in_progress(args.repo, args.issue)[0])
    if mine or "released" not in claim.fields:
        fm.edit(args.repo, claim.comment_id, fm.with_fields(claim, released=args.reason))
    if not retire_owner_actions(args.repo, args.issue, markers, claim.comment_id, "released") and not mine:
        _retired_owner_action_label(args.repo, args.issue, markers, claim.comment_id)
    return 0, _result(args, "released", claim.comment_id,
                      label_removed=_settle_in_progress(args.repo, args.issue)[0])


def status(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    markers, freed = honour_ticks(args.repo, args.issue, fm.list_markers(args.repo, args.issue))
    abandoned, markers = finish_abandoned(args.repo, args.issue, markers)
    may_release = True
    while True:
        held = fm.contest(markers, CLAIM_KIND, {"issue": str(args.issue)})
        report = {"released_by_owner": freed, "released_abandoned": abandoned, "activity_at": None}
        if not held:
            retire_obsolete(args.repo, args.issue, markers, None)
            return 0, _result(args, "free", **report)
        winner = held[0]
        activity = activity_at(args.repo, winner)
        now = forge_api.server_now()
        mine = _holder_of(winner) == args.holder
        if may_release and not mine and is_abandoned(activity, now):
            if release_abandoned(args.repo, args.issue, winner):
                abandoned = [*abandoned, winner.comment_id]
            markers, may_release = fm.list_markers(args.repo, args.issue), False
            continue
        report["activity_at"] = activity.strftime("%Y-%m-%dT%H:%M:%SZ")
        base = (winner.comment_id, _holder_of(winner))
        if not mine and _qualifies(args, winner):
            _withdraw_prompts(args.repo, args.issue, markers, winner.comment_id)
            return 0, _result(args, "takeover-eligible", *base, **report)
        if not is_stale(activity, now):
            retire_obsolete(args.repo, args.issue, markers, None)
            return 0, _result(args, "held_by", *base, **report)
        _withdraw_prompts(args.repo, args.issue, markers, winner.comment_id)
        return 0, _result(args, "stale", *base, **report)


COMMANDS = {"acquire": acquire, "renew": renew, "release": release, "park": park, "status": status}


def _emit(result: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")


def retried(args: argparse.Namespace) -> bool:
    """True for the verbs retried whole on a transport error (issue 740, D3)."""
    if args.command in COMMANDS:
        return True
    if args.command == "land":
        return args.action == "release" or (args.action == "acquire" and not args.wait)
    return args.command == "owner-action" and args.action == "status"


def _error_result(args: argparse.Namespace, error: ForgeError) -> dict[str, Any]:
    fields = {"error": error.code, "detail": error.detail, "transient": error.transient}
    if args.command == "land":
        return forge_land_lock.result(args, "error", **fields)
    if args.command == "owner-action":
        return forge_owner_action.result(args, "error", **fields)
    if args.command == "acquire":
        fields["takeover"] = None
    return _result(args, "error", **fields)


def run_verb(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    """Run the parsed verb once, or up to `TRIES` times when `retried` and the failure is transient."""
    tries = min(TRIES, getattr(args, "tries", None) or TRIES) if retried(args) else 1
    attempts = forge_land_lock.Attempts()
    for attempt in range(tries):
        try:
            return (forge_land_lock.run(args, attempts) if args.command == "land"
                    else forge_owner_action.run(args) if args.command == "owner-action"
                    else COMMANDS[args.command](args))
        except ForgeError as error:
            attempts.failed()
            if not error.transient or attempt + 1 >= tries:
                return FORGE_ERROR, _error_result(args, error)
            sleep(BACKOFF[attempt])
    raise AssertionError("unreachable")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    try:
        args = build_parser().parse_args(argv)
    except UsageError as error:
        if argv[:1] == ["owner-action"]:
            _emit(forge_owner_action.usage_result(argv, str(error)))
            return USAGE
        if argv[:1] == ["land"]:
            _emit(forge_land_lock.usage_result(argv, str(error)))
            return USAGE
        usage = {"command": argv[0] if argv and argv[0] in COMMANDS else None, "repo": None,
                 "issue": None, "holder": None, "verdict": "error", "comment_id": None, "by": None,
                 "error": "usage", "detail": str(error)}
        if argv[:1] == ["acquire"]:
            usage["takeover"] = None
        _emit(usage)
        return USAGE
    except SystemExit as stop:  # -h/--help: argparse printed the help text
        return stop.code if isinstance(stop.code, int) else 0
    code, result = run_verb(args)
    _emit(result)
    return code


if __name__ == "__main__":
    sys.exit(main())
