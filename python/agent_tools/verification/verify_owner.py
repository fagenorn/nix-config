"""The owner-prompt vocabulary of issue 631: the reasons, the check boxes, and when a prompt is settled.

A prompt is an `owner-action` marker the runner posts for a check only the owner can answer. This
module names the reasons and box labels, reads the boxes a prompt carries, finds the prompts of one
identity (an ended prompt still counts as posted) and says why a live prompt is settled. It runs no
process, reads no clock and calls no forge: every function takes the markers it judges.

Each prompt is an `owner-action` marker (`reason` `verify-ask`, `verify-approve`, `verify-act`,
`verify-decision`, `verify-stale-check` or `verify-failure`, with `block` and `check`; a failure
card also names its `checks`, read by `card_checks`), posted once per identity
ever, ended prompts included (plan D1), with its boxes (plan D5). Who honours a tick, how an
approve prompt is bound to its command by the `run` digest and consumed once, by the named host
only, through a `verify-run consumed=<id>` marker, and how a changed command is ended `changed` and
asked again are plan D2 and D3; approval lifts only the effects gate (D4). A consumed approval keeps
covering the reruns of its check in that block version while the digest is unchanged: `standing` finds
the prompt whose consumption record names the digest that ran, and an unticked round of the same
command beside it is settled `covered`. The outcomes, `rejected`
included, and the rule that only the owner's recorded answer or a final state settles a prompt are
D6; `act` is D10. A failure card is settled differently from every other prompt (issue 2290): only once every check
it covers is accounted, that is, a live result of the check names the card (`owner=<card id>`) or the check's
latest result is no longer `fail` or `expired`; it is then `answered` when some result names it, else `resolved`.
An ask or act prompt older than a live `rerun` result of its check is settled `superseded`: run again asks afresh,
so the inbox never lists the old prompt beside the new one.
A pass writes a `verify-seen` report marker for its host, and stale-check reads
it: a concrete host only, after 7 days, with the `unresolved` and `silent` causes and the `last`
report date (D7).

The sweep of `verify_run` (it ends the prompts the freshly read held block no longer needs and
keeps the `owner-action` label while one live marker stands) counts only a trusted (`OWNER` or
`MEMBER`) author's marker, leaves every other `owner-action` marker live and never touches
`agent:human-required` (D8). A decision whose post was lost is posted by the next pass (D13), and
`--report` touches nothing (D12). `apply_labels` removes a label an answered prompt `clears`.
`ask_sentence(ac)` is an ask prompt's first sentence; the console reads the check id back from it
(`verify_answer.ask_check_id`). `trigger_words(when)` says in plain words which trigger of a check
has fired, for the line an ask prompt carries (issue 2183): an `ask` check's own question, and the
body of the ask the runner posts for a command outside `workflow.verification`, which no host runs
unattended (ADR-verification-003) so the owner performs it by hand.
"""
import hashlib
import json
import re
from collections.abc import Collection, Iterable, Mapping
from datetime import datetime, timedelta, timezone

from agent_tools.verification import verify_issues
from agent_tools.claims import forge_markers, forge_owner_action
from agent_tools.claims.forge_markers import Marker

KIND = forge_owner_action.KIND
LABEL = forge_owner_action.LABEL
# Every reason carries the `verify-` prefix so it never names an `owner-action` reason of another writer
# (`forge_owner_action.REASONS`, issue 636, posts `decision` markers with no `block` or `check`).
ASK, APPROVE, ACT = "verify-ask", "verify-approve", "verify-act"
DECISION, STALE = "verify-decision", "verify-stale-check"
# The failure card (issue 2290): one prompt for a failed or expired held check, answered by its three boxes.
FAILURE = "verify-failure"
REASONS = (ASK, APPROVE, ACT, DECISION, STALE, FAILURE)
ACCEPT, REJECT = "Accept", "Reject"
RUN_IT = "Run it"
COVERS_RERUNS = "reruns"  # the `covers` field of an approve prompt whose tick stands for the check's reruns
PASSED, NOT_VERIFIED = "Accept as passed", "Close as not verified"
FIX, RERUN, ACCEPT_AS_IS = "File a fix", "Run it again", "Accept as it is"
# The states of a result a failure card is about: a check in one of them is still waiting for its owner.
OPEN_STATES = ("fail", "expired")
STALE_AGE = timedelta(days=7)
SEEN = "verify-seen"
REPORTS = (verify_issues.RESULT, verify_issues.DUE, verify_issues.WINDOW, SEEN)


def waive_label(host: str) -> str:
    """The box of a stale-check prompt that accepts the check without `host`."""
    return f"Accept without {host}"


def last_seen(markers: Iterable[Marker], host: str) -> datetime | None:
    """When `host` last reported on this issue, or None when no report marker names it.

    Only the report kinds count: a lease, a consumption or an owner action says nothing about the
    host. A `verify-seen` marker also counts its `on` day, at 00:00 UTC."""
    seen: list[datetime] = []
    for m in markers:
        if m.kind in REPORTS and m.fields.get("host") == host:
            seen.append(m.updated_at)
            if m.kind == SEEN:
                try:
                    seen.append(datetime.strptime(m.fields.get("on", ""), "%Y-%m-%d").replace(tzinfo=timezone.utc))
                except ValueError:
                    pass
    return max(seen, default=None)


def last_report(markers: Iterable[Marker], host: str) -> str:
    """`last_seen` as a date, or `never`."""
    seen = last_seen(markers, host)
    return "never" if seen is None else f"{seen:%Y-%m-%d}"


def card_checks(marker: Marker) -> list[int]:
    """The checks a failure card covers: its `checks` field split on `+`, ascending, without repeats.

    With no `checks` field it is the `check` field when that is all digits; any part that is not all
    digits gives `[]`."""
    text = marker.fields.get("checks", marker.fields.get("check", ""))
    parts = text.split("+") if "checks" in marker.fields else [text]
    if not all(part.isascii() and part.isdigit() for part in parts):
        return []
    return sorted({int(part) for part in parts})


def box(label: str, ticked: bool = False) -> str:
    """One check box line of a prompt."""
    return f"- [{'x' if ticked else ' '}] {label}"


def ask_sentence(ac: str) -> str:
    """The first sentence of an ask prompt for criterion `ac`."""
    return f"{ac}: the owner's answer is needed."


def trigger_words(when: Mapping) -> str:
    """The members of a check's `when`, each in plain words as a fact that now holds, joined by `and`.

    The runner asks only once the check is due, so every member holds: `not_before` names its time,
    `days_after` its days and event, and the sha and CI members their subject."""
    words: list[str] = []
    if "not_before" in when:
        words.append(f"the time {when['not_before']} has passed")
    if "days_after" in when:
        after = when["days_after"]
        days = after.get("days")
        words.append(f"{days} day{'' if days == 1 else 's'} have passed since the change was {after.get('event')}")
    if "deployed_includes" in when:
        words.append(f"commit {when['deployed_includes']} is deployed")
    if "released_includes" in when:
        words.append(f"commit {when['released_includes']} is released")
    if "ci_run_includes" in when:
        ci = when["ci_run_includes"]
        words.append(f"the {ci.get('workflow')} workflow passed on {ci.get('branch')} for commit {ci.get('sha')}")
    return " and ".join(words) or "the check's trigger"


def ticked(marker: Marker, label: str) -> bool:
    """Whether some line of the prompt after its marker line is the box `label`, ticked."""
    pattern = re.compile(rf"\s*[-*] \[[xX]\] {re.escape(label)}\s*")
    return any(pattern.fullmatch(text) for text in marker.body.split("\n")[1:])


def tick(body: str, label: str) -> str | None:
    """`body` with the first unticked box `label` after its marker line ticked, or None when there is none.

    Every other character is left as it was."""
    pattern = re.compile(rf"\s*[-*] \[ \] {re.escape(label)}\s*")
    lines = body.split("\n")
    for index in range(1, len(lines)):
        if pattern.fullmatch(lines[index]):
            lines[index] = lines[index].replace("[ ]", "[x]", 1)
            return "\n".join(lines)
    return None


def answer(marker: Marker, yes: str, no: str | None = None) -> str | None:
    """`"ambiguous"` when both boxes are ticked, `"yes"` or `"no"` when exactly one is, else None."""
    said_yes = ticked(marker, yes)
    said_no = no is not None and ticked(marker, no)
    if said_yes and said_no:
        return "ambiguous"
    if said_yes:
        return "yes"
    return "no" if said_no else None


def same_identity(markers: Iterable[Marker], match: Mapping[str, str]) -> list[Marker]:
    """Every prompt, live or ended, whose fields contain every `match` pair, ascending id."""
    return sorted((m for m in markers if m.kind == KIND
                   and all(m.fields.get(k) == v for k, v in match.items())),
                  key=lambda m: m.comment_id)


def prompts(markers: Iterable[Marker], reason: str, block: str, check: int) -> list[Marker]:
    """The prompts of `reason` posted for the check of block version `block`, live or ended."""
    return same_identity(markers, {"reason": reason, "block": block, "check": str(check)})


def live_prompts(markers: Iterable[Marker], reasons: Collection[str], block: str, check: int) -> list[Marker]:
    """The live prompts of any of `reasons` for the check of block version `block`, ascending id."""
    markers = list(markers)
    return sorted((m for m in markers if m.kind == KIND and m.fields.get("reason") in reasons
                   and m.fields.get("block") == block and m.fields.get("check") == str(check)
                   and forge_markers.is_live(m, markers)), key=lambda m: m.comment_id)


def answered(markers: Iterable[Marker], prompt: Marker) -> bool:
    """Whether a live result of the prompt's check names the prompt as the owner's answer."""
    markers = list(markers)
    return any(m.kind == verify_issues.RESULT and m.fields.get("block") == prompt.fields.get("block")
               and m.fields.get("check") == prompt.fields.get("check")
               and m.fields.get("owner") == str(prompt.comment_id) and forge_markers.is_live(m, markers)
               for m in markers)


def rerun_after(markers: Iterable[Marker], prompt: Marker) -> bool:
    """Whether a live `rerun` result of the prompt's check was posted after the prompt."""
    markers = list(markers)
    return any(m.kind == verify_issues.RESULT and m.fields.get("block") == prompt.fields.get("block")
               and m.fields.get("check") == prompt.fields.get("check") and m.fields.get("state") == "rerun"
               and m.comment_id > prompt.comment_id and forge_markers.is_live(m, markers) for m in markers)


def run_digest(run: Mapping, command: Mapping | None) -> str:
    """A short digest of the `run` a check names and the contract command entry it resolves to."""
    text = json.dumps({"run": run, "command": command}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def consumed(markers: Iterable[Marker], prompt_id: int) -> bool:
    """Whether a `verify-run` marker, live or ended, records the approve prompt `prompt_id` as consumed."""
    return any(m.kind == verify_issues.RUN and m.fields.get("consumed") == str(prompt_id) for m in markers)


def standing(markers: Iterable[Marker], block: str, check: int, digest: str | None = None) -> Marker | None:
    """The earliest approve prompt of the check of block version `block` whose consumption is on record, or None.

    A prompt stands when a `verify-run` marker records `consumed=<its id>` and a `run` equal to the prompt's own
    `run` field, and the block version and check index the approval was for (`of_block`, `of_check`, which are not
    the lease's `block` and `check`, so the record is never read as a lease): the record names what ran, so a prompt
    whose `run`, `block` or `check` field is edited afterwards approves nothing new. With `digest`, the prompt's
    `run` must also equal it. Only the markers the caller trusts are read.

    Two more things end a standing approval. A prompt without `covers=reruns` was posted by a runner that promised
    one run (`run it once`), so its tick runs once and covers nothing after. A later approve prompt of the same
    check index that names another block version or another `run` is the runner having seen the command change
    and asked afresh, so every earlier approval is spent: restoring the old command asks again."""
    markers = list(markers)
    asked = [p for p in markers if p.kind == KIND and p.fields.get("reason") == APPROVE
             and p.fields.get("check") == str(check)]
    for prompt in prompts(markers, APPROVE, block, check):
        run = prompt.fields.get("run")
        if not run or (digest is not None and run != digest) or prompt.fields.get("covers") != COVERS_RERUNS:
            continue
        if any(later.comment_id > prompt.comment_id
               and (later.fields.get("block") != block or later.fields.get("run") != run) for later in asked):
            continue
        if any(m.kind == verify_issues.RUN and m.fields.get("consumed") == str(prompt.comment_id)
               and m.fields.get("run") == run and m.fields.get("of_block") == block
               and m.fields.get("of_check") == str(check) for m in markers):
            return prompt
    return None


def card_open(card: Marker, latest: Marker | None) -> bool:
    """Whether `latest`, the newest result of a check `card` covers, is still one the card is about: a `fail` or an
    `expired`, or a `rerun` recorded before the card was posted, which no host has run since."""
    if latest is None:
        return False
    state = latest.fields.get("state")
    return state in OPEN_STATES or (state == "rerun" and latest.comment_id < card.comment_id)


def settle_reason(prompt: Marker, markers: Iterable[Marker], held_key: str | None,
                  final: Collection[str]) -> str | None:
    """Why the live `prompt` is settled, or None while it stands."""
    markers = list(markers)
    if held_key is not None and prompt.fields.get("block") != held_key:
        return "superseded"
    if prompt.fields.get("reason") == FAILURE:
        # A card is settled only once every check it covers is accounted: a live result of the check names the
        # card as its answer, or the check's latest result is no longer one the card is about.
        checks = card_checks(prompt)
        named = [any(m.kind == verify_issues.RESULT and m.fields.get("block") == prompt.fields.get("block")
                     and m.fields.get("check") == str(i) and m.fields.get("owner") == str(prompt.comment_id)
                     and forge_markers.is_live(m, markers) for m in markers) for i in checks]
        latest = [verify_issues.latest_result(markers, prompt.fields["block"], i) for i in checks]
        if not checks or not all(was_named or not card_open(prompt, r) for was_named, r in zip(named, latest)):
            return None
        return "answered" if any(named) else "resolved"
    if prompt.fields.get("reason") in (ASK, ACT) and rerun_after(markers, prompt):
        return "superseded"  # run again asks afresh: the new ask or act prompt replaces this one
    if prompt.fields.get("reason") in (ASK, DECISION, STALE):
        if answered(markers, prompt):
            return "answered"
        latest = verify_issues.latest_result(markers, prompt.fields["block"], int(prompt.fields["check"]))
        if latest is not None and latest.fields.get("state") in final:
            return "resolved"
    if prompt.fields.get("reason") in (APPROVE, ACT):
        if prompt.fields.get("reason") == APPROVE and consumed(markers, prompt.comment_id):
            return "consumed"
        if prompt.fields.get("reason") == APPROVE:
            covering = standing(markers, prompt.fields["block"], int(prompt.fields["check"]),
                                prompt.fields.get("run", ""))
            if covering is not None and covering.comment_id != prompt.comment_id:
                return "covered"
        latest = verify_issues.latest_result(markers, prompt.fields["block"], int(prompt.fields["check"]))
        if latest is not None and latest.fields.get("state") in final:
            return "resolved"
    return None
