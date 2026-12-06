"""One runner pass over the held verification issues of a repository (issue 630, P1-P18).

`pass_issue` takes one GraphQL issue node and, for the trusted block it holds (P3), decides per
check whether it is this host's and due, runs it through `verify_exec` (never here), records one
result marker per state change (P4), labels failures (P16), files one follow-up issue per observed
miss under a claim (P10) and closes the issue once through a contested `verify-closed` marker
(P9). Every forge call goes through `forge_api` or `forge_markers` and every marker write names `TRUSTED`
associations, so a marker by any other author neither wins a contest nor ends one (P3). "Now" is
only `Context.now()`, the forge's clock (P6, P7).

A check is this host's when its effective host equals the host, is `any` or lists it. The effective
host maps each host of `RETIRED_HOSTS` to its successor for a check the unattended gate would run
(a script only when its text at the commit it runs at is readable and names nothing in `LINUX_ONLY`,
for the successor is darwin) and to nobody otherwise; a check nobody can take is one `pending` line
with reason `host_retired` on every host, is never answered and is never executed. A writing pass
ends a retired host's live prompts and due markers with reason `host_retired`, except an ask or act
prompt a retired host posted for a check others can answer: that is renamed in place to the successor,
its boxes kept; seen and the silence expiry follow the effective host, and a taken check
expires as silent only after its successor has reported on the block. A due command check the unattended
gate stops at `command_not_verification`, a declared command outside `workflow.verification` that declares no
parameters (a live or paid one too: the approval of its effects would never run it; a command declaring
`parameters` is not stopped, and runs with the block's arguments as its own argv members), is asked of the
owner like an `ask` check (issue 2183, ADR-verification-011): one `verify-ask` prompt names the command and the
fired trigger and says no host runs it unattended, an accept records `pass` and a reject `fail` with nothing
run, and it waits and lapses like an `ask` check. The runner asks for `ASKED_GATES`, the `OWNER_GATES` and that
reason; `OWNER_GATES` stays what `verify_wait` reads. A retired host's check stopped there is taken and asked
by its successor, and an act's `then` outside the list is asked the same way after the act. A run of a check
holds a lease (P8), a `verify-run` marker it wins and deletes when it is done, so no two runs of
one check overlap whatever their host (a run that died leaves a claim `LEASE`, 30 minutes, ends:
the next run ends it). The lease is a marker contest settled by the smallest live comment id, this
host's own earlier run included, and the loser reports `lost_contest`; the winner re-reads the
markers once it holds the lease, and reports `lost_contest` itself when another run recorded a
result it had not seen. The issue is finished only if the block it ran is still the held one.

A write pass first checks that its own `gh` account would be trusted, since it reads back only
trusted markers: the owner of a user-owned repository or an active member of the owning
organization. Any other account (a collaborator) ends the project with one `runner_untrusted` line
and a stderr message before any write or run, and exit 1.

The markers a pass writes are `verify-result` (`block`, `check`, `ac`, `state`, `host`, plus
`exit`, `rev`, `tag` and, on a `miss`, `followup`), `verify-run`, `verify-due` and `window-open`,
`verify-followup`, `verify-followup-of` and `verify-closed` (`block`, `outcome`); the `block` field
carries the block version of `verify_issues`. One result is posted per state change (P4): `assert`
checks end `pass` or `fail`, `observe` checks `hit` or `miss`, and an `expires_after_days` window
(default 21) from the `verify-due` marker, or from its `until` when that is later, ends `expired`, whatever `on_expire` says. A `fail` adds
the `verification-failed` label (P16) unless `on_fail` is `ask`, which only chooses the label. A `miss` files one
`verification-follow-up` issue under a `verify-followup` claim and records its number on the
result (P10): the claim names a host, so after filing a run lists the tagged issues again and
closes its own when a lower number exists, which leaves one open follow-up when two runs of one
host overlap, and closes every other tagged follow-up it finds, a duplicate an earlier run left
open included, before it records the number on the result. The issue closes once through a
contested `verify-closed` marker when every check has ended (P9), none of them `fail` or `expired` (those stay for
the failure card, so nothing closes as not verified in silence; a `rejected` check alone still closes it), after
re-reading that the block
the pass ran is still the issue's held block; otherwise the issue stays open with a
`block_changed` line and the next pass runs the replacement. `verified` removes the delivery labels
`in-progress` and `agent:ready` (an absent one is a no-op) and `verification-failed`, closes the
issue completed and removes `needs-verification` last: every other label goes before the close,
because a closed issue is no longer listed and could not retry a failed removal, so a failure
between steps leaves the issue listed for the next pass to finish (P18). The recovery order of P4,
P6, P9, P10, P16 and P18 lets a re-run post nothing twice.

Every forge write is ordered so that the step that takes the issue out of the listing, or makes the
next pass skip work, comes after the step it would strand; a `ForgeError` ends the pass with a
`forge_error` line and the next pass finishes the work.

A check only the owner can answer reaches the owner through an `owner-action` prompt (issue 631),
one comment with check boxes, posted once per identity ever: `verify-ask` (a question for the
owner), `verify-approve` (a live or paid command awaiting a tick), `verify-act` (something the owner
must do), `verify-decision` (an answer to a legacy decision is still honoured, but none is posted any more),
`verify-failure` (the failure card); a `verify-stale-check` prompt an earlier runner posted is still honoured, but none
is posted any more: a check bound to one other host that has not reported for seven days (`silence_base`, restarted
by a run again) is recorded `expired` with the quiet host in `stale`, and the failure card says so. Contesting a
prompt is once-only, so an ended prompt is never posted again. The tick of an approve prompt covers the check's reruns in that block version while the
run digest is unchanged (the consumption record names the digest that ran): each rerun re-reads the held block
under the lease first, a changed command asks afresh, and an unticked round of the same command beside it ends
`covered`. Only a prompt carrying `covers=reruns` stands: one an earlier runner posted promised a single run and
is honoured once. A later prompt for another command or block version spends every earlier approval, so
restoring the old command asks again. An `expired` check over the next runs records its count of the window. The failure card (issue 2290, `verify_card_flow`) is the one prompt for a check that counts
as failed or ran out of time, whatever `on_fail` and `on_expire` say: it is posted at the end of a pass, one per
held issue at a time, covers every such check with its output or its numbers and is settled only once every check
it covers is accounted (`verify_owner.settle_reason`). The runner never edits a card: a card that must show more
becomes the next round and the old one ends `revised`, and a live unticked legacy decision of a carded check ends
`carded` (also by a later pass, should the end have failed). A script that declares `# verify-period: fixed` (or `# verify-period: fixed <first-arg>`, for the runs whose first
argument is that word) measures a period that is already over: the card of its check (its `act` `then` included)
offers no `Run it again`, ends its sentence on that, and says why in one line above the boxes. A script that cannot
be read, or is not UTF-8, is never fixed. A failed or expired check whose host is retired still
gets its card, without `Run it again` and never ended `host_retired`: the card is the only way out of a recorded
failure. Of several live cards the winner of the highest round stays and the others end `revised`. A card whose
`File a fix` is ticked is not settled, and the issue does not close, until the fix is filed (a tick that lands after the
pass read the card's answers is filed by the next pass). A check whose latest result is `fail` or `expired` gets no new approval round (`pending on_card`). Run
again (the card's `Run it again` box, alone) is honoured by `verify_card_flow.answer_card` right after the retirement
step: each carded check gets one `rerun` result naming the card (`owner=<card id>`) under its lease, after its live
`verify-due` is ended `rerun`, so the expiry window restarts; the rerun result carries `anchor`, the forge's time of
the answer, and every run of that check while the rerun is its latest result gets it as `VERIFY_PENDING_ANCHOR`, so a
check that measures a period measures the one starting there (when a not-yet answer names the end of that period, as
`until`, the new `verify-due` carries it and the expiry window waits for it, at most `MAX_PERIOD` after the marker; a
`verify-due` written before that end was known is ended `until` and replaced by one that carries it); the check then
runs again in the same pass, a failure
right after it counts at once, and an ask or act prompt is posted afresh. The card ends `answered` only once every
check it covers has its result, so a check whose lease was lost is finished by a later pass; with `Accept as it is`
also ticked nothing is recorded (`pending owner_ambiguous`). `Accept as it is` is honoured the same way only with
its reason: each carded check gets one `accepted` result naming the card, whose body quotes the owner's words, and a
tick without words records nothing (`pending reason_missing`). Accept is an issue-level disposition: once no check is
`fail` or `expired` and some check is `accepted`, the issue closes `completed` with `verify-closed` outcome `accepted`
(`Accepted as it is: <acs>.`, then `Verified: <acs>.` and `Not checked: <acs>.` when there are such criteria), whatever
the state of its other checks, which keep their actual results. `File a fix` (`verify_card_flow.file_fix`, also first in
`answer_card`) files one fix issue per held block version under a per-block lease (`verify-run` with `fix=file`),
tagged `verify-fix-of` (found again by `filed` after a lost reply, the lowest number standing), under the held
issue's milestone only when it is open, blocks the held issue by it once and only then records `verify-fix-filed`,
whose sentence the card shows; the card stays open for run again and accept. A pass records that a host looked at the issue in a `verify-seen` report
marker, which is what the silence expiry reads, and sweeps the prompts the freshly read held block no
longer needs, keeping the `owner-action` label on the issue exactly while one `owner-action` marker
stands. Every writing pass also keeps `owner-answered` in step with the live decision prompts
(issue 670) through the one label writer, `forge_owner_action.apply_labels`: the sweep calls it
for each held issue, then `pass_repo` reconciles the open issues carrying either label. The `verify-` prefix keeps these reasons apart from the `owner-action` markers a batch posts
(issue 636), and the sweep only ends a marker of these reasons that carries `block` and `check`, so
it never settles another writer's owner-action. `approve_all_live` is the owner's bulk tick of the
live approve prompts of a repository, outside any pass.

A run that never judged the check is `could_not_run`, never `fail` or `miss` (issue 2274): its tool is missing
(`missing_tool`), its login was refused (`unauthorized`, 401), it hit a rate limit (`rate_limited`, 429) or its
trigger has not fired (`not_yet`, exit 75). The pass writes the one `verify-due` marker and no result, label or
follow-up, so the next pass runs the check again. A pass of a check is a `verify-result` and the close, and posts
no owner prompt.

A check over the next N runs of a workflow (`over`, #2277) is counted by the runner, never by a sprint: `window`
lists the runs created after the hold (or after the answer of a Run it again) once per pass, and the check's
command judges the first N, so fewer than N finished runs, or a listing the forge refused with 401 or 429, is
`could_not_run` (D7). Its command must be in `workflow.verification`; one outside it stays `pending
command_not_verification`, never asked and never closed (D10). A paid or live one asks for approval only once its
window is complete, and once (D11). A wait for runs is never offered the stale-check waiver: its
`expires_after_days` bounds it and an expiry raises the failure card (D12).

An unattended assert check that fails counts as failed only when three passes agree: each of the
first two failing runs writes a `verify-fail-run` note and a `pending` line (`fail_1_of_3`, `fail_2_of_3`), and the
third records the `fail`, labels and prompts as before. A pass settles the check, so no later failure counts (it
posts one `verify-fail-cleared` note first, which closes every earlier `verify-fail-run` note in one write); a
`could_not_run` run, like a `timeout` or an interruption, neither adds a note nor clears them. An observation
(`mode: observe`), a run the owner approved and a check the owner acted on are judged on their first run.

A run a signal ended is `interrupted`, never a result: the pass starts that check once more after the
back-off `verify_interrupt` computes, still under the lease, and a second interruption holds the check
`interrupted_twice` until the next pass, whose back-off is longer. Any run that ends without a signal
clears the streak, and each interrupted run writes one stderr line.
"""
import json
import re
import tempfile
import types
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from agent_tools.verification import (verify_answer, verify_block, verify_card, verify_card_flow, verify_exec,
                                      verify_facts, verify_interrupt, verify_issues, verify_over, verify_owner)
from agent_tools.claims import forge_markers, forge_owner_action
from agent_tools.claims.forge_markers import Marker
from agent_tools.system import forge_api
from agent_tools.system.forge_api import ForgeError

NEEDS = "needs-verification"
# A retired host to the successor that takes its checks (issue 1291, ADR-verification-010).
RETIRED_HOSTS: Mapping[str, str] = types.MappingProxyType({"anis-desktop": "eleven-m5"})
# What a Linux-only script names: a retired host is Linux and its successor is darwin, so a script that
# reads any of these is not portable and nobody takes it (ADR-verification-010).
LINUX_ONLY = re.compile(
    r"\b(?:systemctl|journalctl|loginctl|nixos-rebuild|nixos-option|nvidia-smi)\b"
    r"|/proc/|/sys/|/etc/(?:os-release|nixos|systemd)\b|/run/(?:current-system|systemd|user|wrappers)\b"
    r"|/usr/lib/systemd")
# A script's own declaration that it measures a period that is already over, so running it again measures the same
# one: `# verify-period: fixed` marks every run of the script, `# verify-period: fixed <word>` only the runs whose
# first argument is `<word>`.
FIXED_PERIOD = re.compile(r"^# verify-period: fixed(?: (?P<first>\S+))?[ \t\r]*$", re.MULTILINE)


def fixed_period_of(text: str, args: Sequence[str]) -> bool:
    """Whether the script `text` run with `args` declares a fixed period."""
    return any(found["first"] is None or (bool(args) and args[0] == found["first"])
               for found in FIXED_PERIOD.finditer(text))


def effective_run(check: Mapping) -> Mapping:
    """The run the runner actually executes for `check`: the `then` of an `act`, else its `run`."""
    run = check["run"]
    return run["then"] if "act" in run else run


# Delivery labels a verified close drops with NEEDS; removing an absent one is a no-op (404).
DELIVERY = ("in-progress", "agent:ready")
FAILED = ("verification-failed", "B60205")
FOLLOW_UP = ("verification-follow-up", "FBCA04")
QUERY = (
    'query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) '
    '{ issues(first: 100, states: OPEN, labels: ["needs-verification"], '
    'orderBy: {field: CREATED_AT, direction: ASC}) { nodes { number labels(first: 50) { nodes { name } } '
    'comments(last: 100) { totalCount nodes { fullDatabaseId authorAssociation body createdAt updatedAt } } } } } }'
)
APPROVE_QUERY = (
    'query($owner: String!, $name: String!, $after: String) { repository(owner: $owner, name: $name) '
    '{ issues(first: 100, after: $after, states: OPEN, labels: ["needs-verification"], '
    'orderBy: {field: CREATED_AT, direction: ASC}) { pageInfo { hasNextPage endCursor } '
    'nodes { number comments(last: 100) { totalCount '
    'nodes { fullDatabaseId authorAssociation body createdAt updatedAt } } } } } }'
)
FINAL = ("pass", "hit", "miss", "expired", "rejected", "accepted")
PENDING_OUTCOMES = ("timeout", "exit_unexpected", "interrupted", "interrupted_twice")
# A run that never judged the check: its tool is missing, its login was refused (401), it hit a rate limit (429)
# or its trigger has not fired (75). It is recorded as `could_not_run`, never a failure, and run again next pass.
COULD_NOT_RUN = ("missing_tool", "unauthorized", "rate_limited", "not_yet")
OWNER_GATES = ("owner_check", "effects_live", "effects_paid")
# The gate reasons this runner asks the owner about: `OWNER_GATES` plus a command no host runs unattended.
# `verify_wait` reuses `OWNER_GATES` alone, so the console never mistakes a command check for an owner wait.
ASKED_GATES = (*OWNER_GATES, "command_not_verification")
DEFAULT_EXPIRY_DAYS = verify_card.DEFAULT_EXPIRY_DAYS
# The longest a check's own `until` can hold its expiry window open from the time its `verify-due` marker was written:
# a check names the end of its period, but the runner decides how long it waits for one.
MAX_PERIOD = timedelta(days=30)
LEASE = timedelta(minutes=30)
TRUSTED = verify_issues.TRUSTED


@dataclass(frozen=True)
class Project:
    project_id: str
    slug: str
    root: Path
    contract_root: Path
    commit: str
    bindings: Mapping[str, Any]


def list_held(slug: str) -> list[dict]:
    """The open `needs-verification` issue nodes of the repository, with their last comments."""
    owner, name = slug.split("/", 1)
    payload = forge_api.graphql(QUERY, {"owner": owner, "name": name})
    try:
        nodes = payload["data"]["repository"]["issues"]["nodes"]
    except (KeyError, TypeError):
        raise ForgeError("payload_invalid", "no issues listing") from None
    if not isinstance(nodes, list) or not all(isinstance(node, dict) for node in nodes):
        raise ForgeError("payload_invalid", "issues are not an array of objects")
    return [with_every_comment(slug, node) for node in nodes]


def with_every_comment(slug: str, node: dict) -> dict:
    """`node`, its comment listing replaced by every comment when the `last: 100` window cut it short.

    A block or a ticked prompt older than the window would otherwise be invisible to a pass. The
    REST listing is read only for such an issue, and its comments are given the GraphQL node shape."""
    listing = node.get("comments")
    total = listing.get("totalCount") if isinstance(listing, dict) else None
    window = listing.get("nodes") if isinstance(listing, dict) else None
    if not _is_int(total) or not isinstance(window, list) or total <= len(window):
        return node
    if not _is_int(node.get("number")):
        raise _invalid("an issue has no integer number")
    every = verify_issues.comments_from_rest(forge_api.api_pages(f"repos/{slug}/issues/{node['number']}/comments?per_page=100"))
    return {**node, "comments": {**listing, "nodes": [
        {"fullDatabaseId": str(c.id), "authorAssociation": c.association, "body": c.body,
         "createdAt": c.created_at, "updatedAt": c.created_at} for c in every]}}


def _invalid(what: str) -> ForgeError:
    return ForgeError("payload_invalid", what)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def held_issues(slug: str) -> list[tuple[int, list[verify_issues.Comment]]]:
    """Every open `needs-verification` issue of the repository with all of its comments.

    Every page of issues is read; an issue with more comments than the listing returned has them
    read from the REST listing instead. An incomplete or malformed listing is a `ForgeError`, never
    a partial result."""
    owner, name = slug.split("/", 1)
    variables = {"owner": owner, "name": name}
    held: list[tuple[int, list[verify_issues.Comment]]] = []
    while True:
        payload = forge_api.graphql(APPROVE_QUERY, variables)
        try:
            issues = payload["data"]["repository"]["issues"]
            info, nodes = issues["pageInfo"], issues["nodes"]
            more = info["hasNextPage"]
        except (KeyError, TypeError):
            raise _invalid("no issues page") from None
        if not isinstance(more, bool) or not isinstance(nodes, list):
            raise _invalid("issues page is malformed")
        for node in nodes:
            if not isinstance(node, dict) or not _is_int(node.get("number")):
                raise _invalid("an issue has no integer number")
            listing = node.get("comments")
            if not isinstance(listing, dict) or not _is_int(listing.get("totalCount")) \
                    or not isinstance(listing.get("nodes"), list):
                raise _invalid(f"issue {node['number']} has no comment listing")
            if listing["totalCount"] > len(listing["nodes"]):
                comments = verify_issues.comments_from_rest(forge_api.api_pages(
                    f"repos/{slug}/issues/{node['number']}/comments?per_page=100"))
            else:
                comments = verify_issues.comments_from_graphql(listing["nodes"])
            held.append((node["number"], comments))
        if not more:
            return held
        cursor = info.get("endCursor")
        if not isinstance(cursor, str) or not cursor:
            raise _invalid("a next page has no cursor")
        variables = {"owner": owner, "name": name, "after": cursor}


def approve_all_live(slug: str) -> list[dict]:
    """Tick the `Run it` box of every live, unconsumed approve prompt of a live-effects check in `slug`.

    Only a prompt of its issue's current trusted block version is ticked, and only when the check
    at its index has `effects: live`: a `paid` prompt is never edited. Every listing is read before
    the first edit, and a `ForgeError` propagates. The runner still decides, on its own host and
    against the prompt's digest, whether the tick lets the command run."""
    if not runner_trusted(slug):
        return [{"repo": slug, "issue": None, "check": None, "ac": None, "comment": None,
                 "state": "skipped", "reason": "runner_untrusted"}]
    edits: list[tuple[dict, str]] = []
    for number, comments in held_issues(slug):
        held = verify_issues.select(comments)
        if held is None or not isinstance(held.block, dict) or not isinstance(held.block.get("checks"), list):
            continue
        checks = held.block["checks"]
        for prompt in held.markers:
            if (prompt.kind != verify_owner.KIND or prompt.fields.get("reason") != verify_owner.APPROVE
                    or prompt.fields.get("block") != held.key
                    or not forge_markers.is_live(prompt, held.markers)):
                continue
            index = prompt.fields.get("check", "")
            if not re.fullmatch(r"[0-9]+", index) or int(index) >= len(checks) \
                    or not isinstance(checks[int(index)], dict) or checks[int(index)].get("effects") != "live":
                continue
            ticked = verify_owner.tick(prompt.body, verify_owner.RUN_IT)
            if ticked is None or verify_owner.consumed(held.markers, prompt.comment_id):
                continue
            edits.append(({"repo": slug, "issue": number, "check": int(index),
                           "ac": checks[int(index)].get("ac"), "comment": prompt.comment_id,
                           "state": "approved", "reason": "all_live"}, ticked))
    for line, body in edits:
        forge_markers.edit(slug, line["comment"], body)
    return [line for line, _ in edits]


def runner_trusted(slug: str) -> bool:
    """Whether the authenticated `gh` account's own comments would count as trusted (`TRUSTED`).

    The runner reads back only trusted markers, so one whose account the forge labels anything
    else (a collaborator, say) cannot see what it wrote: it would repost every marker each pass
    and never expire a check. The association is the forge's, so it is derived the way the forge
    derives it: the owner of a user-owned repository, or an active member of the owning
    organization. A payload without the fields it needs is a `ForgeError`."""
    user = forge_api.api_get("user")
    login = user.get("login") if isinstance(user, dict) else None
    repository = forge_api.api_get(f"repos/{slug}")
    owner = repository.get("owner") if isinstance(repository, dict) else None
    owner_login = owner.get("login") if isinstance(owner, dict) else None
    if not (isinstance(login, str) and login and isinstance(owner_login, str) and owner_login):
        raise ForgeError("payload_invalid", "no authenticated login or repository owner")
    if owner.get("type") != "Organization":
        return login.lower() == owner_login.lower()
    membership = forge_api.api_get(f"user/memberships/orgs/{quote(owner_login, safe='')}", allow=(403, 404))
    return isinstance(membership, dict) and membership.get("state") == "active"


def effective_host(host: str | list[str], takeable: Callable[[], bool],
                   retired: Mapping[str, str] = RETIRED_HOSTS) -> str | list[str] | None:
    """`host` with each retired host replaced by its successor when `takeable()` and dropped otherwise
    (duplicates removed in order); None when no host is left."""
    def one(name: str) -> str | None:
        if name not in retired:
            return name
        return retired[name] if takeable() else None
    if isinstance(host, str):
        return one(host)
    mapped = list(dict.fromkeys(name for name in map(one, host) if name is not None))
    return mapped or None


def pass_repo(project: Project, host: str, refs: verify_block.References, *,
              issue: int | None = None, report: bool = False,
              retired: Mapping[str, str] = RETIRED_HOSTS,
              interruptions: verify_interrupt.Interruptions | None = None) -> list[dict]:
    """One pass over every listed issue (only `issue` when given); a listing failure propagates.

    A pass that writes first checks the runner's own account is trusted and otherwise ends with
    one `runner_untrusted` line, before any write or run; a report writes nothing and skips the check."""
    if not report and not runner_trusted(project.slug):
        return [{"repo": project.slug, "issue": None, "check": None, "ac": None,
                 "state": "skipped", "reason": "runner_untrusted"}]
    lines: list[dict] = []
    interruptions = interruptions or verify_interrupt.Interruptions.at_home()
    for node in list_held(project.slug):
        if issue is None or node.get("number") == issue:
            lines.extend(pass_issue(project, host, node, refs, report=report, retired=retired,
                                    interruptions=interruptions))
    if not report:
        try:
            lines.extend(forge_owner_action.reconcile(project.slug, issue=issue))
        except ForgeError:
            lines.append({"repo": project.slug, "issue": None, "check": None, "ac": None,
                          "state": "skipped", "reason": "forge_error"})
    return lines


def pass_issue(project: Project, host: str, node: dict, refs: verify_block.References, *,
               report: bool = False, retired: Mapping[str, str] = RETIRED_HOSTS,
               interruptions: verify_interrupt.Interruptions | None = None) -> list[dict]:
    """The report lines of one issue's pass; a forge failure ends it with one `forge_error` line."""
    run = _Pass(project, host, node, refs, report, retired,
                interruptions or verify_interrupt.Interruptions.at_home())
    try:
        run.execute()
    except ForgeError:
        run.line(None, None, "skipped", "forge_error")
    return run.lines


def _fenced_of(body: str) -> str:
    """The fenced output a result marker carries, or an empty string."""
    lines = body.split("\n")
    for index, text in enumerate(lines):
        if text.startswith("```"):
            return "\n".join(lines[index:])
    return ""


class _Pass:
    def __init__(self, project: Project, host: str, node: dict, refs: verify_block.References,
                 report: bool, retired: Mapping[str, str] = RETIRED_HOSTS,
                 interruptions: verify_interrupt.Interruptions | None = None) -> None:
        self.project, self.host, self.refs, self.report = project, host, refs, report
        self.retired = retired
        self.interruptions = interruptions
        self.scripts: dict[tuple[str, str], bool | None] = {}
        self.bodies: dict[tuple[str, str], str | None] = {}
        self.slug = project.slug
        self.number = node["number"]
        self.node = node
        self.lines: list[dict] = []
        self.block: dict = {}
        self.block_key = ""
        self.block_id = 0
        self.markers: list[Marker] = []
        self.states: list[str | None] = []
        self.followups: dict[int, str] = {}
        self.owner_posted = False
        self.fix_waiting = False
        self.prompted: set[int] = set()
        labels = (node.get("labels") or {}).get("nodes")
        self.labels: set[str] = {n["name"] for n in labels if isinstance(n, dict)
                                 and isinstance(n.get("name"), str)} if isinstance(labels, list) else set()
        self.trusted: list[Marker] = []
        self.block_at = datetime.min.replace(tzinfo=timezone.utc)

    def line(self, check: int | None, ac: str | None, state: str, reason: str) -> None:
        self.lines.append({"repo": self.slug, "issue": self.number, "check": check, "ac": ac,
                           "state": state, "reason": reason})

    def write(self, kind: str, fields: Mapping[str, str], sentence: str, match: Mapping[str, str],
              extra: str = "") -> forge_markers.WriteResult:
        return forge_markers.write(self.slug, self.number, kind, fields, sentence, match, extra,
                                   associations=verify_issues.TRUSTED)

    def live(self, kind: str, match: Mapping[str, str]) -> Marker | None:
        return verify_issues.live_one(self.markers, kind, match)

    # --- the pass ------------------------------------------------------------

    def execute(self) -> None:
        nodes = (self.node.get("comments") or {}).get("nodes")
        if not isinstance(nodes, list):
            raise ForgeError("payload_invalid", "issue node has no comments")
        comments = verify_issues.comments_from_graphql(nodes)
        held = verify_issues.select(comments)
        if held is None:
            return self.line(None, None, "skipped", "no_block")
        if held.block is None or not verify_block.lint_block(held.block, refs=self.refs)["ok"]:
            return self.line(None, None, "skipped", "block_invalid")
        self.block, self.block_key, self.markers = held.block, held.key, held.markers
        self.block_id = held.block_id
        self.block_at = next(verify_block.parse_time(c.created_at) for c in comments if c.id == held.block_id)
        parsed = [forge_markers.parse({"id": c.id, "body": c.body, "updated_at": c.created_at})
                  for c in comments if c.association in TRUSTED]
        self.trusted = [m for m in parsed if m is not None]
        closed = self.live(verify_issues.CLOSED, {"block": self.block_key})
        if closed is not None and closed.fields.get("outcome") in ("verified", "expired", "accepted"):
            outcome = closed.fields["outcome"]
            completed = outcome in ("verified", "accepted")
            if not self.report:
                self.owner_sweep()
                if not self.conclude(completed):
                    return
            return self.line(None, None, "closed", outcome if completed else "not_verified")
        bindings = self.project.bindings
        self.ctx = verify_facts.Context(self.slug, self.project.root, bindings["vcs"]["default_branch"],
                                        bindings["tracker"], self.markers)
        checks = self.block["checks"]
        self.states = [None] * len(checks)
        self.windows: dict[tuple[str, str], verify_over.Count | str] = {}
        if not self.report:
            self.retire()
            verify_card_flow.answer_card(self)
        for index, check in enumerate(checks):
            self.check(index, check)
        if not self.report:
            self.report_seen(checks)
            for index, check in enumerate(checks):
                self.stale(index, check)
            verify_card_flow.raise_card(self)
            self.owner_sweep()
            self.close()

    def check(self, index: int, check: Mapping) -> None:
        ac = check["ac"]
        key = {"block": self.block_key, "check": str(index)}
        previous = verify_issues.latest_result(self.markers, self.block_key, index)
        prev = previous.fields.get("state") if previous is not None else None
        self.states[index] = prev
        if prev in FINAL:
            self.line(index, ac, prev, "resolved")
            if prev == "miss":
                if "followup" in previous.fields:
                    self.followups[index] = previous.fields["followup"]
                elif not self.report:
                    self.follow_up(index, ac, key, previous, _fenced_of(previous.body))
            return
        bound = self.bound(check)
        if bound is None:
            return self.line(index, ac, "pending", "host_retired")
        if not self.report and self.answer(index, check, ac, key, previous):
            return
        if not (bound == self.host or bound == "any" or (isinstance(bound, list) and self.host in bound)):
            return self.line(index, ac, "pending", "not_this_host")
        if check.get("over") and "command" in check["run"] \
                and check["run"]["command"] not in verify_exec.unattended_commands(self.project.bindings):
            return self.line(index, ac, "pending", "command_not_verification")  # no judge runs it: never asked
        gate = verify_exec.gate(check, verify_exec.unattended_commands(self.project.bindings))
        if not gate.runnable and (self.report or gate.reason not in ASKED_GATES):
            return self.line(index, ac, "pending", gate.reason)
        merge = self.block["merge"]
        due = verify_facts.evaluate_when(check["when"], merge, self.ctx)
        if not due.due:
            if due.open_window is not None and not self.report:
                event = due.open_window
                self.write(verify_issues.WINDOW, {"event": event, "merge": merge, "host": self.host},
                           f"The {event} window opened, seen on {self.host}.",
                           {"event": event, "merge": merge})
            return self.line(index, ac, "pending", due.reason)
        if self.report:
            return self.line(index, ac, "due", "due")
        if not gate.runnable:
            return self.owner_form(index, check, ac, key, previous, prev, due, gate.reason)
        self.run_leased(index, check, ac, key, previous, prev, due)

    def takeable(self, check: Mapping) -> bool:
        """Whether a successor may take `check` from a retired host: the unattended gate would run it, or
        stops it only at `command_not_verification` (the successor asks it of the owner), and, for a
        script, the script at the commit it runs at is readable and names nothing Linux-only."""
        gate = verify_exec.gate(check, verify_exec.unattended_commands(self.project.bindings))
        run = check.get("run") or {}
        return (gate.runnable or gate.reason == "command_not_verification") \
            and ("script" not in run or self.portable(run) is True)

    def unreadable(self, check: Mapping) -> bool:
        """Whether `check` is a script the unattended gate would run but this host cannot read at its commit:
        whether it is portable is unknown here, so no prompt of it is ended on this host's word."""
        run = check.get("run") or {}
        return "script" in run and self.portable(run) is None \
            and verify_exec.gate(check, verify_exec.unattended_commands(self.project.bindings)).runnable

    def portable(self, run: Mapping) -> bool | None:
        """Whether the script of `run` names nothing only Linux has; None when it cannot be read here
        (a git fetch that failed on this host says nothing of the script), read once per pass."""
        path, commit = run["script"], run.get("at") or self.block["merge"]
        if (commit, path) not in self.scripts:
            text = self.script_body(run)
            self.scripts[commit, path] = None if text is None else LINUX_ONLY.search(text) is None
        return self.scripts[commit, path]

    def script_body(self, run: Mapping, commit: str | None = None) -> str | None:
        """The text of the script of `run` at `commit` (default: the commit it runs at), None when it cannot be read
        here or is not UTF-8 (`verify_exec` decodes strictly and its reader catches only `OSError` and
        `SubprocessError`); read once per pass."""
        path, commit = run["script"], commit or run.get("at") or self.block["merge"]
        if (commit, path) not in self.bodies:
            try:
                self.bodies[commit, path] = verify_exec.script_text(self.project.root, commit, path)
            except UnicodeDecodeError:
                self.bodies[commit, path] = None
        return self.bodies[commit, path]

    def fixed_period(self, check: Mapping) -> bool:
        """Whether `check` runs a script that declares a fixed period, at the commit it runs at or at the runner's own
        commit (a hold pinned before the script was marked still measures the period the mark names); an unreadable
        script is never fixed."""
        run = effective_run(check)
        if "script" not in run:
            return False
        args = run.get("args", [])
        for commit in (None, self.project.commit):
            body = self.script_body(run, commit)
            if body is not None and fixed_period_of(body, args):
                return True
        return False

    def bound(self, check: Mapping) -> str | list[str] | None:
        """The check's effective host (`effective_host` over the check's `host`), None when no host can take it."""
        return effective_host(check["host"], lambda: self.takeable(check), self.retired)

    def obsolete(self, marker: Marker) -> bool:
        """Whether `marker` is a runner prompt of this block that waits on a retired host or a check no host can take.

        An approve or stale prompt names the check's host in `host`; an ask or act prompt names the host
        that posted it, which says nothing about who can answer, so only `bound` decides those, and never
        for a script this host cannot read (`unreadable`)."""
        if not verify_answer.is_runner_prompt(marker) or marker.fields.get("block") != self.block_key:
            return False
        if marker.fields.get("reason") in (verify_owner.APPROVE, verify_owner.STALE) \
                and any(name in self.retired for name in marker.fields.get("host", "").split("+")):
            return True
        if marker.fields.get("reason") == verify_owner.FAILURE:
            return False  # the only way out of a recorded failure, whatever hosts remain: the owner can still accept or fix
        try:
            check = self.block["checks"][int(marker.fields["check"])]
        except (ValueError, IndexError):
            return False
        return self.bound(check) is None and not self.unreadable(check)

    def retire(self) -> None:
        """End the live prompts and due markers of this block that wait on a retired host, and hand an
        ask or act prompt it posted for a check others can answer to the successor, answer state kept."""
        gone = False
        for m in self.markers:
            waits = m.kind == verify_issues.DUE and m.fields.get("block") == self.block_key \
                and m.fields.get("host") in self.retired
            if not forge_markers.is_live(m, self.markers):
                continue
            if waits or self.obsolete(m):
                forge_markers.end(self.slug, self.number, m.comment_id, "host_retired")
                gone = True
            elif self.posted_by_retired(m):
                self.transfer(m)
                gone = True
        if gone:
            self.markers = verify_issues.visible(
                forge_markers.list_markers(self.slug, self.number, TRUSTED), self.block_id)

    def posted_by_retired(self, marker: Marker) -> bool:
        """Whether `marker` is an ask or act prompt of this block that a retired host posted."""
        return verify_answer.is_runner_prompt(marker) and marker.fields.get("block") == self.block_key \
            and marker.fields.get("reason") in (verify_owner.ASK, verify_owner.ACT) \
            and marker.fields.get("host") in self.retired

    def transfer(self, marker: Marker) -> None:
        """Rename the retired host in `marker` (its `host` field and its sentence) to the successor, in place:
        the comment keeps its id and its boxes, so an answer already ticked is still read."""
        old = marker.fields["host"]
        new = self.retired[old]
        body = forge_markers.with_fields(marker, host=new)
        first, _, rest = body.partition("\n")
        sentence, newline, extra = rest.partition("\n")
        forge_markers.edit(self.slug, marker.comment_id,
                           f"{first}\n{sentence.replace(old, new)}{newline}{extra}")

    def run_leased(self, index: int, check: Mapping, ac: str, key: Mapping[str, str], previous: Marker | None,
                   prev: str | None, due: verify_facts.Due, *, approved: bool = False) -> None:
        """Run `check` and record what changed, under the check's lease; an `approved` run is attended."""
        lease = self.take_lease(ac, key)
        if lease is None:
            return self.line(index, ac, "pending", "lost_contest")
        try:
            if not self.unchanged_since(index, previous):
                return self.line(index, ac, "pending", "lost_contest")
            self.settle(index, check, ac, key, prev, due, approved=approved)
        finally:
            forge_markers.delete(self.slug, lease)

    def take_lease(self, ac: str, key: Mapping[str, str]) -> int | None:
        """The comment id of this run's lease on the check, or None when another run holds it.

        A claim older than `LEASE` is a run that died: it is ended (append-only) and does not
        count. The lease is won by the smallest live `verify-run` comment, this host's own
        earlier run included, so two runs of one host never overlap either."""
        now = self.ctx.now()
        held = False
        for claim in forge_markers.contest(self.markers, verify_issues.RUN, key):
            if now >= claim.updated_at + LEASE:
                forge_markers.end(self.slug, self.number, claim.comment_id, "stale")
            else:
                held = True
        if held:
            return None
        won = self.write(verify_issues.RUN, {**key, "host": self.host}, f"{self.host} runs {ac}.", key)
        return won.own_id if won.won else None

    def unchanged_since(self, index: int, previous: Marker | None) -> bool:
        """Re-read the markers under the lease: False when a run that held it before recorded a
        result this one has not seen (it then waits for the next pass). Later reads use the fresh markers."""
        self.markers = verify_issues.visible(
            forge_markers.list_markers(self.slug, self.number, TRUSTED), self.block_id)
        latest = verify_issues.latest_result(self.markers, self.block_key, index)
        return (latest.comment_id if latest else None) == (previous.comment_id if previous else None)

    def settle(self, index: int, check: Mapping, ac: str, key: Mapping[str, str], prev: str | None,
               due: verify_facts.Due, *, approved: bool = False) -> None:
        """Run the check and record what changed, under its lease; an `approved` run is the owner's one run,
        so its failure counts at once."""
        waiting = self.live(verify_issues.DUE, key)
        # a counted failure is no longer waiting: its card holds the owner's answer, so it never lapses
        lapsed = waiting is not None and prev not in verify_card.OPEN_STATES and self.lapsed(
            check, self.due_start(waiting))
        if lapsed:  # whatever `on_expire` says: the failure card, not a close, is what an expiry raises
            self.record_expired(index, check, ac)
            return self.line(index, ac, "expired", "changed")
        outcome, code, output, command, facts = self.run_interruptible(index, check, ac, self.rerun_anchor(index))
        if outcome in PENDING_OUTCOMES or outcome in COULD_NOT_RUN:
            could_not = outcome in COULD_NOT_RUN
            if waiting is not None and "until" in facts and "until" not in waiting.fields:
                # the period's end is found only now (a week that waited for its activation): the marker that
                # carries it replaces the one that does not, so the expiry window cannot cut the period short
                forge_markers.end(self.slug, self.number, waiting.comment_id, "until")
                waiting = None
            if waiting is None:
                until = {"until": facts["until"]} if "until" in facts else {}
                self.write(verify_issues.DUE, {**key, "host": self.host, **until},
                           f"{ac} could not run on {self.host}: {outcome}." if could_not
                           else f"{ac} is not yet resolved on {self.host}.", key)
            return self.line(index, ac, "could_not_run" if could_not else "pending", outcome)
        assertion = check.get("mode", "assert") == "assert"
        state = ("pass" if outcome == "met" else "fail") if assertion else (
            "hit" if outcome == "met" else "miss")
        if state == prev:
            return self.line(index, ac, state, "unchanged")
        if state != "fail":
            self.clear_fail_runs(ac, key)
        if state == "fail" and not approved and prev != "rerun":  # a person asked for the run again: it counts at once
            seen = self.fail_runs(key) + 1
            if seen < verify_issues.FAIL_RUNS:
                if waiting is None:
                    self.write(verify_issues.DUE, {**key, "host": self.host},
                               f"{ac} failed on {self.host}: not yet counted.", key)
                self.write_fail_run(index, ac, key, seen)
                return self.line(index, ac, "pending", f"fail_{seen}_of_{verify_issues.FAIL_RUNS}")
        facts = {**due.facts, **facts}
        if state == "fail" and check.get("on_fail", "label") == "ask":  # `ask` only leaves the label off
            self.record(index, ac, state, code, facts, command, output)
            return self.line(index, ac, state, "fail_ask")
        if state == "fail":
            forge_api.ensure_label(self.slug, *FAILED)
            forge_api.add_label(self.slug, self.number, FAILED[0])
        posted = self.record(index, ac, state, code, facts, command, output)
        self.line(index, ac, state, "changed")
        if state == "miss":
            self.follow_up(index, ac, key, posted, _fenced_of(posted.body))

    def fail_runs(self, key: Mapping[str, str]) -> int:
        """The failing runs noted for the check `key` since its last result or clearing, ended or not: either
        settles the check, so a note before it belongs to a streak already closed."""
        settled = max((m.comment_id for m in self.markers if m.kind in (verify_issues.RESULT, verify_issues.FAIL_CLEARED)
                       and all(m.fields.get(k) == v for k, v in key.items())), default=0)
        return sum(1 for m in forge_markers.contest(self.markers, verify_issues.FAIL_RUN, key)
                   if m.comment_id > settled)

    def clear_fail_runs(self, ac: str, key: Mapping[str, str]) -> None:
        """Close the failing runs noted for the check `key` with one write, before the result that settles it is
        posted: the write either lands whole or fails whole, and a result that never reaches the forge must not
        leave notes standing for a later pass to count."""
        if self.fail_runs(key):
            forge_markers.post(self.slug, self.number, forge_markers.render(
                verify_issues.FAIL_CLEARED, {**key, "ac": ac, "host": self.host},
                f"{ac} passed on {self.host}: its earlier failing runs no longer count."))

    def write_fail_run(self, index: int, ac: str, key: Mapping[str, str], seen: int) -> None:
        """Note one failing run of the check, which no result records until the last one agrees."""
        forge_markers.post(self.slug, self.number, forge_markers.render(
            verify_issues.FAIL_RUN, {**key, "ac": ac, "host": self.host},
            f"{ac} failed on {self.host}: {seen} of {verify_issues.FAIL_RUNS} passes."))

    # --- running ---------------------------------------------------------------

    def rerun_anchor(self, index: int) -> str | None:
        """The time of the answer of a Run it again that is the check's latest live result, else None: every run
        of the check while that rerun stands gets it, so a run that could not finish keeps it for the next pass."""
        latest = verify_issues.latest_result(self.markers, self.block_key, index)
        anchor = latest.fields.get("anchor") if latest is not None and latest.fields.get("state") == "rerun" else None
        try:
            verify_block.parse_time(anchor)
        except ValueError:
            return None
        return anchor

    def record_expired(self, index: int, check: Mapping, ac: str, **extra: str) -> Marker:
        """Record the `expired` result of a check; one over the next runs of a workflow carries the count of its
        window as of now, so the failure card tells the owner how far the wait got (`2 of 3`). A listing that cannot
        be read now only leaves the count out: an expiry is never held back by it."""
        if check.get("over"):
            try:
                counted = self.window(check, self.rerun_anchor(index))
            except ForgeError as error:
                if error.code == "cancelled":
                    raise
                counted = None
            if isinstance(counted, verify_over.Count):
                return self.record(index, ac, "expired", None, {}, f"count {check['over']['workflow']}", counted.line,
                                   **extra)
        return self.record(index, ac, "expired", None, {}, "", "", **extra)

    def window(self, check: Mapping, anchor: str | None) -> verify_over.Count | str:
        """The runs a check over the next runs of a workflow is judged on, counted once per pass for its anchor.

        `anchor` is the time of the answer of a Run it again, else the hold's time. A listing the forge refused
        with a login or rate-limit status is the cause string (`unauthorized`, `rate_limited`); any other forge
        error, a truncated listing included, propagates and ends the issue's pass."""
        over = check["over"]
        since = anchor or self.block_at.isoformat()
        memo = (json.dumps(over, sort_keys=True), since)
        if memo not in self.windows:
            try:
                self.windows[memo] = verify_over.count(self.ctx, over, since)
            except ForgeError as error:
                cause = verify_exec.http_cause(error.detail) if error.code == "gh_failed" else None
                if cause is None:
                    raise
                self.windows[memo] = cause
        return self.windows[memo]

    def due_start(self, due: Marker) -> datetime:
        """When the expiry window of the `verify-due` marker `due` starts: its time, or the end of the period a
        not-yet answer named (its `until`) when that is later, so a period check is not expired before it can answer."""
        until = due.fields.get("until")
        if until is not None:
            try:
                return max(due.updated_at, min(verify_block.parse_time(until), due.updated_at + MAX_PERIOD))
            except (ValueError, OverflowError):
                pass
        return due.updated_at

    def run_interruptible(self, index: int, check: Mapping, ac: str,
                          anchor: str | None = None) -> tuple[str, int | None, str, str, dict[str, str]]:
        """`run`, started once more after the back-off when a signal ended it; a second signal holds it."""
        first = self.run(check, anchor)
        key = verify_interrupt.key(self.slug, self.number, self.block_key, index)
        if first[0] != "interrupted":
            self.interruptions.clear(key)
            return first
        wait = self.interruptions.backoff(key)
        self.interruptions.note(
            host=self.host, repo=self.slug, issue=self.number, check=index, ac=ac,
            signal=verify_exec.signal_of(first[1]),
            next_at=self.interruptions.clock() + timedelta(seconds=wait), then="rerun")
        self.interruptions.sleep(wait)
        second = self.run(check, anchor)
        if second[0] != "interrupted":
            self.interruptions.clear(key)
            return second
        self.interruptions.hold(key)
        self.interruptions.note(
            host=self.host, repo=self.slug, issue=self.number, check=index, ac=ac,
            signal=verify_exec.signal_of(second[1]), next_at=self.interruptions.next_pass(), then="held")
        return ("interrupted_twice", *second[1:])

    def run(self, check: Mapping, anchor: str | None = None) -> tuple[str, int | None, str, str, dict[str, str]]:
        """The outcome, exit, trimmed output, command line and facts of one run. A script or command run gets
        `anchor` as the child's `VERIFY_PENDING_ANCHOR`; a probe ignores it. A not-yet run whose answer names the
        end of its period (`until`) returns it as its one fact."""
        run, expect = check["run"], check.get("expect")
        if "probe" in run:
            try:
                probe = verify_facts.run_probe(run, self.ctx)
            except ForgeError as error:
                cause = verify_exec.http_cause(error.detail) if error.code == "gh_failed" else None
                if cause is None:
                    raise
                return cause, None, verify_exec.trim(error.detail), f"probe {run['probe']}", {}
            outcome = verify_exec.classify(verify_exec.Result(probe.exit, probe.output, "", False), expect)
            return outcome, probe.exit, verify_exec.trim(probe.output), f"probe {run['probe']}", probe.facts
        counted = None
        if check.get("over"):
            counted = self.window(check, anchor)
            label = f"count {check['over']['workflow']}"
            if isinstance(counted, str):
                return counted, None, "", label, {}
            if counted.runs is None:
                return "not_yet", None, counted.line, label, {}
        commit = self.project.commit if "command" in run else (run.get("at") or self.block["merge"])
        try:
            with tempfile.TemporaryDirectory() as scratch, \
                    verify_exec.workspace(self.project.root, commit) as wt:
                argv, cwd = verify_exec.run_argv(run, self.project.bindings, self.project.contract_root, wt)
                given: dict[str, str] = {} if anchor is None else {"anchor": anchor}
                if counted is not None:
                    given["runs"] = str(Path(scratch) / "runs.json")
                    Path(given["runs"]).write_text(json.dumps(counted.runs), encoding="utf-8")
                result = verify_exec.execute(argv, cwd, **given)
        except verify_exec.WorkspaceError:
            return "exit_unexpected", None, "", "", {}
        output = verify_exec.trim(result.stdout + result.stderr)
        if counted is not None:
            output = verify_exec.trim(f"{result.stdout}{result.stderr}".rstrip("\n") + "\n" + counted.line)
        outcome = verify_exec.could_not_run(result) or verify_exec.classify(result, expect)
        end = verify_exec.period_end(result.stdout) if outcome == "not_yet" else None
        return outcome, result.exit, output, json.dumps(argv), {"until": end} if end else {}

    def record(self, index: int, ac: str, state: str, code: int | None, facts: Mapping[str, str],
               command: str, output: str, *, words: str = "", **extra: str) -> Marker:
        """Post one result marker and note the check's new state; `extra` fields follow the host. `words` is the
        owner's reason of an accepted result: the body then quotes them instead of a command and its output."""
        fields = {"block": self.block_key, "check": str(index), "ac": ac, "state": state,
                  "host": self.host, **extra}
        if code is not None:
            fields["exit"] = str(code)
        for name in ("rev", "tag"):
            value = facts.get(name)
            if isinstance(value, str) and re.fullmatch(forge_markers.VALUE, value):
                fields[name] = value
        extra = f"Command: {command}\n\n{verify_card.fence(output)}" if command else ""
        if words:
            extra = verify_card.quoted(words)
        body = forge_markers.render(verify_issues.RESULT, fields, f"{ac} {state} on {self.host}.", extra)
        comment_id = forge_markers.post(self.slug, self.number, body)
        self.states[index] = state
        return forge_markers.parse({"id": comment_id, "body": body, "updated_at": self.ctx.now().isoformat()})

    # --- follow-up (P10) -----------------------------------------------------

    def follow_up(self, index: int, ac: str, key: Mapping[str, str], result: Marker, fenced: str) -> None:
        n = self.number
        claim = self.live(verify_issues.FOLLOWUP, key)
        if claim is not None:
            claim_host = claim.fields.get("host")
            if claim_host != self.host and self.retired.get(claim_host) != self.host:
                return
        else:
            won = self.write(verify_issues.FOLLOWUP, {**key, "host": self.host},
                             f"Filing the follow-up of {ac}.", key)
            if not won.won:
                return
            claim = won.winner
        tag_fields = {"issue": str(n), "block": self.block_key, "check": str(index)}
        found = self.filed(claim.updated_at, tag_fields)
        if not found:
            forge_api.ensure_label(self.slug, *FOLLOW_UP)
            body = forge_markers.render(
                verify_issues.FOLLOWUP_OF, tag_fields,
                f"Follow-up of #{n}: {ac} observed below target on {self.host}.", fenced)
            created = forge_api.create_issue(
                self.slug, f"Follow-up: {ac} of #{n} observed below target", body, (FOLLOW_UP[0],))
            # The claim names a host, not a run, so another run on this host may have listed none
            # too and filed its own: the lowest number stands (CR-2).
            found = [*self.filed(claim.updated_at, tag_fields), created]
        number = min(found)
        # Every other follow-up is closed here, not only the one this run created: a run that
        # stopped before closing its own duplicate leaves it for the next run to close (COR-003).
        # Closing a closed issue is a no-op, and the result is edited only after, so the follow-up
        # is never recorded while a duplicate is open.
        for extra in sorted(set(found) - {number}):
            forge_api.close_issue(self.slug, extra, "not_planned")
        forge_markers.edit(self.slug, result.comment_id, forge_markers.with_fields(result, followup=str(number)))
        self.followups[index] = str(number)

    def filed(self, since: datetime, tag_fields: Mapping[str, str], label: str = FOLLOW_UP[0],
              kind: str = verify_issues.FOLLOWUP_OF) -> list[int]:
        """The numbers of the trusted issues of `label` updated since `since` whose first line is a `kind` marker
        with exactly `tag_fields`, closed ones included: the follow-ups, or with `label` and `kind` of the fix
        (`verify_card_flow.file_fix`), the fixes."""
        found = []
        for issue in forge_api.list_issues(self.slug, label, since):
            if issue.get("author_association") not in TRUSTED or isinstance(issue.get("number"), bool) \
                    or not isinstance(issue.get("number"), int):
                continue
            tag = forge_markers.parse({"id": issue["number"], "body": issue.get("body"),
                                       "updated_at": issue.get("updated_at")})
            if tag is not None and tag.kind == kind and tag.fields == tag_fields:
                found.append(issue["number"])
        return found

    # --- owner prompts (issue 631) ---------------------------------------------

    def rerun_at(self, index: int) -> int:
        """The comment id of the newest live `rerun` result of the check in this block, else 0."""
        return max((m.comment_id for m in self.markers if m.kind == verify_issues.RESULT
                    and m.fields.get("block") == self.block_key and m.fields.get("check") == str(index)
                    and m.fields.get("state") == "rerun" and forge_markers.is_live(m, self.markers)), default=0)

    def prompt(self, reason: str, index: int, fields: Mapping[str, str], sentence: str, extra: str,
               match_keys: Sequence[str] = (), *, identity: Sequence[str] | None = None, after: int = 0) -> bool:
        """Post one prompt unless one of its identity was ever posted, ended ones included.

        The identity is `reason`, `block` and `check` plus `match_keys`, or exactly the keys of `identity` when given.
        Only a prompt with a comment id greater than `after` counts: run again asks a check afresh.

        The prompt is posted first and the comments re-read after; the smallest comment of the
        identity wins and a loser deletes its own, so racing runners and a pass holding an old
        listing leave exactly one prompt. `forge_markers.write` would not do: its contest ignores
        ended markers, so it would post again once the first prompt was answered and ended."""
        all_fields = {"reason": reason, "block": self.block_key, "check": str(index), **fields}
        match = {k: all_fields[k] for k in (identity if identity is not None else ("reason", "block", "check", *match_keys))}
        body = forge_markers.render(verify_owner.KIND, all_fields, sentence, extra)
        own = forge_markers.post(self.slug, self.number, body)
        reread = forge_markers.list_markers(self.slug, self.number, TRUSTED)
        first = min([m.comment_id for m in verify_owner.same_identity(reread, match) if m.comment_id > after] + [own])
        if first != own:
            forge_markers.delete(self.slug, own)
            return False
        self.owner_posted = True
        self.prompted.add(index)
        return True

    def report_seen(self, checks: Sequence[Mapping]) -> None:
        """Keep this host's one `verify-seen` marker for the held block: posted once, edited once a day.

        A host with an unresolved check of its own that runs passes is reporting, whether or not
        the check is due, so it is never called silent."""
        if not any(self.bound(check) == self.host and self.states[i] not in FINAL for i, check in enumerate(checks)):
            return
        today = f"{self.ctx.now():%Y-%m-%d}"
        key = {"block": self.block_key, "host": self.host}
        seen = self.live(verify_owner.SEEN, key)
        if seen is None:
            self.write(verify_owner.SEEN, {**key, "on": today}, f"{self.host} is reporting on this block version.", key)
        elif seen.fields.get("on") != today:
            forge_markers.edit(self.slug, seen.comment_id, forge_markers.with_fields(seen, on=today))

    def silence_base(self, index: int, host: str, markers: Sequence[Marker]) -> datetime:
        """When `host`'s silence on the check began: the latest of the held block's time, the host's last report in
        `markers` and the newest live `rerun` result of the check in `markers` (a requested run again restarts
        the seven days). The check is silent once `STALE_AGE` has passed since."""
        reruns = [m.updated_at for m in markers if m.kind == verify_issues.RESULT
                  and m.fields.get("block") == self.block_key and m.fields.get("check") == str(index)
                  and m.fields.get("state") == "rerun" and forge_markers.is_live(m, markers)]
        return max(self.block_at, verify_owner.last_seen(markers, host) or self.block_at, *reruns)

    def undecided(self, index: int) -> bool:
        """Whether the check's newest result in `self.markers` is neither final nor a failure: a waiver's pass or a
        later runner's verdict ends the silence, whatever the listing the pass began with showed."""
        latest = verify_issues.latest_result(self.markers, self.block_key, index)
        return latest is None or latest.fields.get("state") not in (*FINAL, "fail")

    def person_waiting(self, index: int, markers: Sequence[Marker]) -> bool:
        """Whether a live, not obsolete prompt of the check other than a stale one waits on a person: an ask or
        act check expires through `expire_waiting`, never because its host is quiet."""
        others = tuple(r for r in verify_owner.REASONS if r != verify_owner.STALE)
        return any(not self.obsolete(p) for p in verify_owner.live_prompts(markers, others, self.block_key, index))

    def stale(self, index: int, check: Mapping) -> None:
        """Expire a check bound to one other host that has not reported for `STALE_AGE`, so the failure card asks.

        No prompt is posted. The silence is judged on the pass-start listing plus what this pass wrote (a run again
        it recorded), then again on a fresh listing under the check's lease: a report, a result or a prompt that
        landed in between writes nothing. The result carries `stale`, the host that went quiet."""
        host = self.bound(check)
        if not isinstance(host, str) or host in ("any", self.host) or self.states[index] in (*FINAL, "fail") \
                or index in self.prompted:
            return
        if host != check["host"] and self.live(verify_owner.SEEN, {"block": self.block_key, "host": host}) is None:
            return  # a taken check expires only once its successor has reported on this block
        if self.person_waiting(index, self.markers):
            return
        now = self.ctx.now()
        if now < self.silence_base(index, host, [*self.trusted, *self.markers]) + verify_owner.STALE_AGE:
            return
        ac, key = check["ac"], {"block": self.block_key, "check": str(index)}
        previous = verify_issues.latest_result(self.markers, self.block_key, index)
        lease = self.take_lease(ac, key)
        if lease is None:
            return
        try:
            # `previous` can already hold a result another runner wrote after the pass-start listing (an earlier check's
            # lease refreshed `self.markers`), so the fresh latest result's own state is judged too.
            if self.unchanged_since(index, previous) and not self.person_waiting(index, self.markers) \
                    and self.undecided(index) \
                    and now >= self.silence_base(index, host, self.markers) + verify_owner.STALE_AGE:
                self.record_expired(index, check, ac, stale=host)
        finally:
            forge_markers.delete(self.slug, lease)

    def owner_form(self, index: int, check: Mapping, ac: str, key: Mapping[str, str], previous: Marker | None,
                   prev: str | None, due: verify_facts.Due, gate_reason: str) -> None:
        """What a due check only the owner can answer does this pass: ask once, then wait."""
        if "ask" in check["run"]:
            return self.ask(index, check, ac, key, previous, check["run"]["ask"])
        if "act" in check["run"]:
            return self.act(index, check, ac, key, previous, prev, due)
        if gate_reason in ("effects_live", "effects_paid"):
            return self.approve(index, check, ac, key, previous, prev, due)
        if gate_reason == "command_not_verification":
            return self.ask_command(index, check, ac, key, previous, check["run"])
        self.line(index, ac, "pending", gate_reason)

    def ask(self, index: int, check: Mapping, ac: str, key: Mapping[str, str], previous: Marker | None,
            text: str) -> None:
        """Ask the owner once, with `text` and the fired trigger above the boxes, then wait.

        An unanswered ask lapses like an approval (`expire_waiting`) and `answer` settles it."""
        start = self.rerun_at(index)  # run again asks afresh: only the prompts after its result count
        asked = [p for p in verify_owner.prompts(self.markers, verify_owner.ASK, self.block_key, index)
                 if p.comment_id > start]
        if asked:
            waiting = [p for p in verify_owner.live_prompts(self.markers, (verify_owner.ASK,), self.block_key, index)
                       if p.comment_id > start]
            if self.expire_waiting(index, check, ac, key, previous, waiting):
                return
            return self.line(index, ac, "pending", "owner_waiting")
        trigger = f"Trigger fired: {verify_owner.trigger_words(check['when'])}."
        won = self.prompt(verify_owner.ASK, index, {"host": self.host}, verify_owner.ask_sentence(ac),
                          f"{text}\n\n{trigger}\n\n{verify_owner.box(verify_owner.ACCEPT)}\n"
                          f"{verify_owner.box(verify_owner.REJECT)}", after=start)
        self.line(index, ac, "pending", "owner_asked" if won else "owner_waiting")

    def ask_command(self, index: int, check: Mapping, ac: str, key: Mapping[str, str], previous: Marker | None,
                    run: Mapping) -> None:
        """Ask the owner to perform by hand a due command outside `workflow.verification`.

        No host runs it unattended (ADR-verification-003), so the prompt names the command and the
        fired trigger and the owner's answer is recorded without anything running."""
        cwd = self.command_identity(run)["cwd"]
        expect = check.get("expect")
        passes = "exit 0" + (f" and the output meets {json.dumps(expect)}" if expect else "")
        text = (f"Command `{run['command']}`: {self.command_text(run)}\n\n"
                f"Working directory: {'the contract root' if cwd == '.' else cwd}. It passes when it ends with {passes}.\n\n"
                "No host runs this command unattended, so perform it by hand and answer below.")
        self.ask(index, check, ac, key, previous, text)

    def act(self, index: int, check: Mapping, ac: str, key: Mapping[str, str], previous: Marker | None,
            prev: str | None, due: verify_facts.Due) -> None:
        """A due act check: ask the owner once to act, and only on a later pass run its `then`."""
        run = check["run"]
        start = self.rerun_at(index)  # run again asks afresh: only the prompts after its result count
        if not [p for p in verify_owner.prompts(self.markers, verify_owner.ACT, self.block_key, index)
                if p.comment_id > start]:
            won = self.prompt(verify_owner.ACT, index, {"host": self.host},
                              f"{ac} needs the owner to act on {self.host}; the runner then checks it.",
                              f"{verify_card.fence(run['act'])}\n\nThen: {self.command_text(run['then'])}",
                              after=start)
            return self.line(index, ac, "pending", "owner_asked" if won else "owner_waiting")
        then_check = {**check, "kind": "evidence", "run": run["then"]}
        gate = verify_exec.gate(then_check, verify_exec.unattended_commands(self.project.bindings))
        if not gate.runnable and gate.reason in ("effects_live", "effects_paid"):
            return self.approve(index, then_check, ac, key, previous, prev, due)  # the `then` is approved like any live check
        if not gate.runnable and gate.reason == "command_not_verification":
            return self.ask_command(index, then_check, ac, key, previous, run["then"])  # asked after the act
        if not gate.runnable:
            return self.line(index, ac, "pending", gate.reason)
        self.run_leased(index, then_check, ac, key, previous, prev, due, approved=True)  # the owner acted: attended

    def command_entry(self, run: Mapping) -> Mapping | None:
        """The contract command entry a `command` run resolves to, else None."""
        return self.project.bindings["commands"][run["command"]] if "command" in run else None

    def command_identity(self, run: Mapping) -> Mapping | None:
        """The command entry of `run` as every host and pass sees it: the contract is resolved
        under a fresh scratch export each pass, so `cwd` is taken relative to the contract root."""
        entry = self.command_entry(run)
        if entry is None:
            return None
        try:
            cwd = Path(entry["cwd"]).relative_to(self.project.contract_root).as_posix()
        except ValueError:
            cwd = entry["cwd"]
        return {**entry, "cwd": cwd}

    def command_text(self, run: Mapping) -> str:
        """The command line an approve prompt shows for `run`."""
        if "command" in run:
            return json.dumps(verify_exec.command_argv(run, self.command_entry(run)))
        if "script" in run:
            return json.dumps([run["script"], *run.get("args", [])]) + f" at {run.get('at') or self.block['merge']}"
        return f"probe {run['probe']}"

    def approve(self, index: int, check: Mapping, ac: str, key: Mapping[str, str], previous: Marker | None,
                prev: str | None, due: verify_facts.Due) -> None:
        """A due live or paid check: ask once per round, run it for a ticked box, and rerun it under that approval.

        The box is bound to the digest of the run and command entry this pass would execute, so a
        contract edited after the prompt needs a new prompt and a new tick. A tick is consumed
        by a `verify-run` marker its winner never deletes, under the check's lease; later passes
        run the check again under that consumed approval (`run_standing`) while its digest stands."""
        rest = verify_exec.gate({**check, "effects": "none"}, verify_exec.unattended_commands(self.project.bindings))
        if rest.reason == "command_not_verification":
            return self.ask_command(index, check, ac, key, previous, check["run"])  # no tick runs it: a person does
        if not rest.runnable:
            return self.line(index, ac, "pending", rest.reason)
        run = check["run"]
        digest = verify_owner.run_digest(run, self.command_identity(run))
        live = verify_owner.live_prompts(self.markers, (verify_owner.APPROVE,), self.block_key, index)
        for p in live:
            if p.fields.get("run") != digest and not verify_owner.consumed(self.markers, p.comment_id):
                forge_markers.end(self.slug, self.number, p.comment_id, "changed")
        waiting = [p for p in live if p.fields.get("run") == digest
                   and not verify_owner.consumed(self.markers, p.comment_id)]
        covering = verify_owner.standing(self.markers, self.block_key, index, digest)
        ticked = next((p for p in waiting if verify_owner.ticked(p, verify_owner.RUN_IT)), None)
        if ticked is not None:
            return self.consume(index, check, ac, key, previous, prev, due, ticked, digest)
        if covering is not None:
            waiting = []  # an unticked round of a command already approved is covered: the sweep ends it
        if self.expire_waiting(index, check, ac, key, previous, waiting):
            return
        if waiting:
            return self.line(index, ac, "pending", "owner_waiting")
        if prev in verify_card.OPEN_STATES:  # the failure card is the one prompt of a failed check
            return self.line(index, ac, "pending", "on_card")
        if check.get("over"):  # a window still open asks for nothing: the unapproved run only waits and notes it
            counted = self.window(check, self.rerun_anchor(index))
            if isinstance(counted, str) or counted.runs is None:
                return self.run_leased(index, check, ac, key, previous, prev, due)
        if covering is not None:
            return self.run_standing(index, check, ac, key, previous, prev, due, digest)
        host = check["host"]
        host_text = "+".join(host) if isinstance(host, list) else host
        round_no = len(verify_owner.prompts(self.markers, verify_owner.APPROVE, self.block_key, index)) + 1
        won = self.prompt(
            verify_owner.APPROVE, index,
            {"host": host_text, "effects": check["effects"], "round": str(round_no), "run": digest,
             "covers": verify_owner.COVERS_RERUNS},
            f"{ac} has {check['effects']} effects: tick the box to run it on {host_text}. "
            "One tick covers its reruns until the check or its command changes.",
            f"Command: {self.command_text(run)}\n\n{verify_owner.box(verify_owner.RUN_IT)}", ("round",))
        self.line(index, ac, "pending", "owner_asked" if won else "owner_waiting")

    def expire_waiting(self, index: int, check: Mapping, ac: str, key: Mapping[str, str],
                       previous: Marker | None, waiting: Sequence[Marker]) -> bool:
        """Apply `expires_after_days` to a check that waits for a tick; True when it added the check's line.

        The check has waited since the earliest of its `verify-due` marker and its unticked
        approve prompts. A lapsed check never runs: it records `expired` whatever `on_expire` says, and the failure
        card is what asks the owner."""
        since = [m.updated_at for m in (self.live(verify_issues.DUE, key), *waiting) if m is not None]
        counted = previous is not None and previous.fields.get("state") in verify_card.OPEN_STATES
        if counted or not since or not self.lapsed(check, min(since)):  # a counted failure waits on its card
            return False
        lease = self.take_lease(ac, key)
        if lease is None:
            self.line(index, ac, "pending", "lost_contest")
            return True
        try:
            if not self.unchanged_since(index, previous):
                self.line(index, ac, "pending", "lost_contest")
            else:
                self.record_expired(index, check, ac)
                self.line(index, ac, "expired", "changed")
        finally:
            forge_markers.delete(self.slug, lease)
        return True

    def lapsed(self, check: Mapping, since: datetime) -> bool:
        """Whether a check that has waited since `since` is past its `expires_after_days`."""
        days = check.get("expires_after_days") or DEFAULT_EXPIRY_DAYS
        try:
            return self.ctx.now() >= since + timedelta(days=days)
        except OverflowError:  # a `since` so far ahead that its window has no end the clock can name
            return False

    def consume(self, index: int, check: Mapping, ac: str, key: Mapping[str, str], previous: Marker | None,
                prev: str | None, due: verify_facts.Due, ticked: Marker, digest: str) -> None:
        """Run the check once for the ticked box `ticked`, under the check's lease."""
        lease = self.take_lease(ac, key)
        if lease is None:
            return self.line(index, ac, "pending", "lost_contest")
        try:
            if not self.unchanged_since(index, previous):
                return self.line(index, ac, "pending", "lost_contest")
            if not self.current():  # the approval is for the block this pass holds, not a replaced one
                return self.line(index, ac, "pending", "block_changed")
            again = verify_owner.live_prompts(self.markers, (verify_owner.APPROVE,), self.block_key, index)
            if not any(p.comment_id == ticked.comment_id and p.fields.get("run") == digest
                       and verify_owner.ticked(p, verify_owner.RUN_IT) for p in again) \
                    or verify_owner.consumed(self.markers, ticked.comment_id):
                return self.line(index, ac, "pending", "owner_waiting")
            mark = str(ticked.comment_id)
            won = self.write(verify_issues.RUN, {"consumed": mark, "host": self.host, "run": digest,
                                                 "of_block": self.block_key, "of_check": str(index)},
                             f"{self.host} consumes approval {mark}.", {"consumed": mark})
            if not won.won:
                return self.line(index, ac, "pending", "lost_contest")
            self.settle(index, check, ac, key, prev, due, approved=True)
            forge_markers.end(self.slug, self.number, ticked.comment_id, "consumed")
        finally:
            forge_markers.delete(self.slug, lease)

    def run_standing(self, index: int, check: Mapping, ac: str, key: Mapping[str, str], previous: Marker | None,
                     prev: str | None, due: verify_facts.Due, digest: str) -> None:
        """Run the check again under the approval already consumed for it, under the check's lease.

        The block is re-read first and the standing approval read again from the fresh markers, so a block the
        owner replaced, or a consumption record that no longer names `digest`, runs nothing. It writes no consumption
        marker: the approval was consumed once."""
        lease = self.take_lease(ac, key)
        if lease is None:
            return self.line(index, ac, "pending", "lost_contest")
        try:
            if not self.unchanged_since(index, previous):
                return self.line(index, ac, "pending", "lost_contest")
            if not self.current():
                return self.line(index, ac, "pending", "block_changed")
            if verify_owner.standing(self.markers, self.block_key, index, digest) is None:
                return self.line(index, ac, "pending", "owner_waiting")
            self.settle(index, check, ac, key, prev, due, approved=True)
        finally:
            forge_markers.delete(self.slug, lease)

    def answer(self, index: int, check: Mapping, ac: str, key: Mapping[str, str], previous: Marker | None) -> bool:
        """Record the owner's answer to a live ask prompt of this check; True when it added the check's line."""
        reasons = (verify_owner.ASK, verify_owner.DECISION, verify_owner.STALE)

        def verdict_of(p: Marker) -> str | None:
            if p.fields.get("reason") == verify_owner.STALE:
                return verify_owner.answer(p, verify_owner.waive_label(p.fields.get("host", "")))
            boxes = ((verify_owner.PASSED, verify_owner.NOT_VERIFIED) if p.fields.get("reason") == verify_owner.DECISION
                     else (verify_owner.ACCEPT, verify_owner.REJECT))
            return verify_owner.answer(p, *boxes)

        found = [p for p in verify_owner.live_prompts(self.markers, reasons, self.block_key, index)
                 if not self.obsolete(p)]
        prompt = next((p for p in found if verdict_of(p)), None)
        if prompt is None:
            return False
        verdict = verdict_of(prompt)
        if verdict == "ambiguous":
            self.line(index, ac, "pending", "owner_ambiguous")
            return True
        met = verdict == "yes"
        decision = prompt.fields.get("reason") == verify_owner.DECISION
        waived = prompt.fields.get("reason") == verify_owner.STALE
        if met:
            state = "pass" if check.get("mode", "assert") == "assert" else "hit"
        elif decision:
            state = "rejected"
        else:
            state = "fail" if check.get("mode", "assert") == "assert" else "miss"
        lease = self.take_lease(ac, key)
        if lease is None:
            self.line(index, ac, "pending", "lost_contest")
            return True
        try:
            if not self.unchanged_since(index, previous):
                self.line(index, ac, "pending", "lost_contest")
                return True
            again = verify_owner.live_prompts(self.markers, reasons, self.block_key, index)
            if not any(p.comment_id == prompt.comment_id and verdict_of(p) == verdict for p in again):
                self.line(index, ac, "pending", "owner_waiting")
                return True
            if state == "fail" and check.get("on_fail", "label") == "label":
                forge_api.ensure_label(self.slug, *FAILED)
                forge_api.add_label(self.slug, self.number, FAILED[0])
            posted = self.record(index, ac, state, None, {}, "", "", **(
                {"waived": prompt.fields["host"]} if waived else {}), owner=str(prompt.comment_id))
            forge_markers.end(self.slug, self.number, prompt.comment_id, "answered")
            self.line(index, ac, state, "owner_waived" if waived else "owner_answered")
            if state == "miss":
                self.follow_up(index, ac, key, posted, "")
        finally:
            forge_markers.delete(self.slug, lease)
        return True

    def owner_sweep(self, closing: bool = False) -> None:
        """End the prompts that are settled and keep the `owner-action` label in step with the live ones.

        Settlement is judged against the block held now, never the one this pass ran: a pass
        that ran an older version must not end a prompt of the version now held. When the issue
        is closing, or is no longer listed because another run closed it, no question on it can
        be answered any more: every live prompt ends as `closed`, so a closed issue never keeps a
        prompt that no later pass will sweep. Another writer's owner-action marker (one without
        `block` and `check`, such as a batch's) is never ended here, and the label stays while
        one stands: that writer ends it and drops the label."""
        if not (self.owner_posted or verify_owner.LABEL[0] in self.labels
                or any(m.kind == verify_owner.KIND for m in self.trusted)):
            return
        held_key, labels = self.fresh_held()
        closing = closing or labels is None
        labels = self.labels if labels is None else labels
        fresh = forge_markers.list_markers(self.slug, self.number, TRUSTED)
        gone: set[int] = set()
        for m in fresh:
            if m.kind != verify_owner.KIND or not forge_markers.is_live(m, fresh) \
                    or m.fields.get("reason") not in verify_owner.REASONS \
                    or "block" not in m.fields or "check" not in m.fields:
                continue  # another writer's owner-action (a batch's, issue 636) is never this sweep's to end
            why = (verify_owner.settle_reason(m, fresh, held_key, FINAL)
                   or ("host_retired" if self.obsolete(m) else None) or ("closed" if closing else None))
            if why in ("answered", "resolved") and not closing and verify_card_flow.fix_pending(m, fresh):
                self.fix_waiting = True  # a fix asked after this pass read the card's answers: file it first
                continue
            if why is not None:
                forge_markers.end(self.slug, self.number, m.comment_id, why)
                gone.add(m.comment_id)
        # The label writer reads the trust set reconcile does (a collaborator's batch may post a decision
        # prompt), or the two disagree on the same issue and the labels flap or owner-action is stripped.
        wide = forge_markers.list_markers(self.slug, self.number, forge_owner_action.TRUSTED)
        forge_owner_action.apply_labels(self.slug, self.number,
                                        [m for m in wide if m.comment_id not in gone], labels, drop_bare=True)

    # --- closing (P9) ----------------------------------------------------------

    def close(self) -> None:
        checks, states = self.block["checks"], self.states
        acs = [check["ac"] for check in checks]
        if any(state in verify_card.OPEN_STATES for state in states):
            return  # the issue stays open for the failure card
        if self.fix_waiting:
            return  # a card still asks for a fix: the next pass files it before the issue closes
        rejected = list(dict.fromkeys(ac for ac, state in zip(acs, states) if state == "rejected"))
        if "accepted" in states:  # the owner's issue-level disposition, whatever a legacy `rejected` result says
            accepted = list(dict.fromkeys(ac for ac, state in zip(acs, states) if state == "accepted"))
            unchecked = list(dict.fromkeys(ac for ac, state in zip(acs, states) if state not in FINAL))
            passed = [ac for ac in dict.fromkeys(acs) if ac not in accepted and ac not in unchecked
                      and all(state in ("pass", "hit") for a, state in zip(acs, states) if a == ac)]
            outcome = "accepted"
            sentence = f"Accepted as it is: {', '.join(accepted)}." + (
                f" Verified: {', '.join(passed)}." if passed else "") + (
                f" Not checked: {', '.join(unchecked)}." if unchecked else "")
        elif rejected:
            outcome, sentence = "expired", f"Not verified: {', '.join(rejected)} rejected."
        elif all(state in ("pass", "hit", "miss") for state in states) and all(
                index in self.followups for index, state in enumerate(states) if state == "miss"):
            verified = [ac for ac in dict.fromkeys(acs)
                        if all(state in ("pass", "hit") for a, state in zip(acs, states) if a == ac)]
            outcome = "verified"
            sentence = f"Verified: {', '.join(verified) if verified else 'none'}." + "".join(
                f" Observed below target: {acs[i]} (follow-up #{self.followups[i]})."
                for i, state in enumerate(states) if state == "miss")
        else:
            return
        block = {"block": self.block_key}
        if not self.write(verify_issues.CLOSED, {**block, "outcome": outcome}, sentence, block).won:
            return
        if self.conclude(outcome in ("verified", "accepted")):
            self.line(None, None, "closed", outcome if outcome in ("verified", "accepted") else "not_verified")

    def fresh_held(self) -> tuple[str | None, set[str] | None]:
        """This issue's held block key and label names from a fresh listing, `(None, None)` when
        the issue is no longer listed."""
        for node in list_held(self.slug):
            if node.get("number") == self.number:
                nodes = (node.get("comments") or {}).get("nodes")
                if not isinstance(nodes, list):
                    raise ForgeError("payload_invalid", "issue node has no comments")
                held = verify_issues.select(verify_issues.comments_from_graphql(nodes))
                labels = (node.get("labels") or {}).get("nodes")
                names = {n["name"] for n in labels if isinstance(n, dict) and isinstance(n.get("name"), str)} \
                    if isinstance(labels, list) else set()
                return (held.key if held is not None else None), names
        return None, None

    def current(self) -> bool:
        """Whether the block this pass ran is still the issue's held block, read afresh."""
        return self.fresh_held()[0] == self.block_key

    def conclude(self, verified: bool) -> bool:
        """Finish the issue only if its held block is still the one this pass ran: an owner who
        replaced or edited the block while a check ran has checks nobody has run yet (COR-002)."""
        if not self.current():
            self.line(None, None, "skipped", "block_changed")
            return False
        if not self.report:
            self.owner_sweep(closing=True)
        self.finish(verified)
        return True

    def finish(self, verified: bool) -> None:
        """The idempotent finishing steps: the one that unlists the issue comes last."""
        if verified:
            # Every label but NEEDS goes before the close: a closed issue is no longer listed, so a
            # label left on it by a failed removal could never be retried.
            for name in (*DELIVERY, FAILED[0]):
                forge_api.remove_label(self.slug, self.number, name)
            forge_api.close_issue(self.slug, self.number, "completed")
            forge_api.remove_label(self.slug, self.number, NEEDS)
        else:
            forge_api.close_issue(self.slug, self.number, "not_planned")
