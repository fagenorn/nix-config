"""The runner's single-prompt owner path (#863): answer one verification prompt from the console.

`answer_prompt(slug, issue, comment_id, answer, note=None, paid=False)` is the one write the console
page may make on a runner prompt, and it runs as the owner: every call goes through `forge_api`, which
drops `GITHUB_TOKEN` and `GH_TOKEN`, so it uses the owner's `gh auth login`. `verify_run.answer` stays
the only reader of what the owner said; this module only ticks the box that reader honours (or ends a
stale prompt, or posts a note) and never records a result. `verify_pending approve --all-live`
(`verify_run.approve_all_live`) remains the CLI's bulk path and is not touched.

A runner prompt is an `owner-action` marker of a `verify-*` reason that carries `block` and `check`
(`is_runner_prompt`); the decision marker of a batch carries neither and is not one.
`ask_check_id(sentence)` is the check id an ask prompt's sentence names, read back through
`verify_owner.ask_sentence`, else `""`; the console's inbox reader uses it to head a manual check by its
own question (#1046). The answers each reason takes (`ANSWERS`): a manual check (ASK) takes `passed`, `failed` or `note`; a verdict (DECISION)
takes `passed` or `failed`; an approval (APPROVE) takes `approve`; a stale check (STALE) takes `keep` or
`drop`; an act prompt (ACT) has no box and takes none; a failure card (FAILURE, issue 2290) takes `fix`,
`rerun` or `accept`, through `answers_of`: only those whose box the card carries, and not `fix` while a live
`verify-fix-filed` marker of its block stands, and not `rerun` while `Accept as it is` is ticked without
`Run it again` (a second tick would leave the card ambiguous: the owner adds the words, or unticks it). The
card's boxes and words are read and written only in its answer section (`verify_card`), never in the
runner's output above it. `rerun` ticks `Run it again`, `fix` ticks `File a fix` (the card stays open, `OPEN_ANSWERS`), and `accept` carries the owner's words
(`WORDS_ANSWERS`: `note` and `accept`): it ticks `Accept as it is` and writes the words as a quoted reason
block above the boxes, in the one edit. The card is answered when `Run it again` is ticked, or `Accept as it
is` is ticked with a reason; both ticked is ambiguous.

The box each answer ticks: (ASK, passed) `Accept`, (ASK, failed) `Reject`, (DECISION, passed)
`Accept as passed`, (DECISION, failed) `Close as not verified`, (APPROVE, approve) `Run it`, (STALE,
drop) the `Accept without <host>` box. `keep` ends the stale prompt with an `end` marker `kept`, so the
runner never asks that stale identity again. A note is posted as a plain owner comment whose first line
is the fixed sentence of `note_body`, never a marker and, because a trusted non-marker comment holding a
`verify` fence becomes the held block, never one that matches `verify_block.FENCE`.

`held_acs(comments)` (#1113) is the set of `ac` ids, upper-cased, of the checks of the held verify block of an
issue: `comments` are `(comment id, author association, body)` triples, the block is the one
`verify_issues.select` chooses (the newest trusted block, so an untrusted comment is never one), and an
unparsable block, one without a `checks` list and a check without a string `ac` add nothing. The console reads
it so that a human criterion the runner will ask itself raises no review card of its own.

`held_check_at(comments, block, index)` is the check at `index` of that same block when the block's key is `block`, else
None: the console reads the check a runner prompt names (its `block` and `check` marker fields) through it.

`held_settled(comments)` (#1327) is whether the runner has already settled that block, over the same
triples and the same block, so the console raises no review card for it. It is true when the winning live
`verify-closed` marker of the block's version has an `outcome` in `CLOSED_OUTCOMES` (`verified`, `expired`, `accepted`:
the selection the runner makes before it closes the issue), or when the block's `checks` is a non-empty list
and every check has a live `verify-result` of the block's version whose `state` is in `SETTLED_STATES`
(`pass`, `hit`, `accepted`). A result of another block version, an ended or untrusted one, a `fail`, one check of two
passed, a block with `checks: []`, an unparsable block and no block settle nothing.

A prompt that already carries exactly the answer asked for is left alone and the call returns without a write:
the same box ticked, or for `keep` a `kept` end of it (checked before `GONE`, since the end makes the prompt
no longer live). Another answer is still `ALREADY`, and an `end` of another reason is still `GONE`. The
console retries the owner path on a transport failure (ADR-console-032), so a retry after a lost reply
succeeds instead of answering 409; a note is never idempotent, because it posts.

The checks, in order, each a `Refused` with its text as the reason, before the one write: the arguments
first (`ValueError`, before any call: `note` is given exactly when `answer` is `note` or `accept` and is a non-blank
`str` of at most `MAX_NOTE_CHARS` characters); the parent issue (a reply that is not an object with a
string `state` is `ForgeError("payload_invalid")`; any state but `open` is `CLOSED`); the prompt, among
the `TRUSTED` (OWNER, MEMBER) comments only and live in that listing (`GONE`); the answer is one the
reason takes (`NOT_AN_ANSWER`); the prompt is not already `answered` with another answer (`ALREADY`); it is not `ambiguous`,
both boxes ticked, which the runner keeps pending and still needs the owner to untick one (`AMBIGUOUS`);
its `content_version` is the `version` the owner saw (`EDITED`), so a prompt whose fields or text were
edited in place since the owner read it is never answered; a paid approval carries `paid=True`, its typed
confirmation (`PAID`); a note carries no `verify` fence (`NOTE_BLOCK`). When the box to tick is missing from the body, the answer is `CHANGED` and nothing is
edited.
"""
from collections.abc import Sequence

from agent_tools.canonical import telemetry_digest
from agent_tools.claims import forge_markers
from agent_tools.claims.forge_markers import Marker
from agent_tools.system import forge_api
from agent_tools.system.forge_api import ForgeError
from agent_tools.verification import verify_card, verify_issues, verify_owner
from agent_tools.verification.verify_block import FENCE
from agent_tools.verification.verify_owner import ACT, APPROVE, ASK, DECISION, FAILURE, STALE

TRUSTED: tuple[str, ...] = verify_issues.TRUSTED
SETTLED_STATES = ("pass", "hit", "accepted")
CLOSED_OUTCOMES = ("verified", "expired", "accepted")
ANSWERS: dict[str, tuple[str, ...]] = {ASK: ("passed", "failed", "note"), DECISION: ("passed", "failed"),
                                       APPROVE: ("approve",), STALE: ("keep", "drop"), ACT: (),
                                       FAILURE: ("fix", "rerun", "accept")}
KINDS = {ASK: "manual-check", ACT: "act", DECISION: "verdict", STALE: "stale-check", APPROVE: "approval",
         FAILURE: "failed-check"}
# The box of a failure card each answer ticks.
CARD_LABEL = {"fix": verify_owner.FIX, "rerun": verify_owner.RERUN, "accept": verify_owner.ACCEPT_AS_IS}
# The answers that carry the owner's words, and those after which the item stays open for another answer.
WORDS_ANSWERS = ("note", "accept")
OPEN_ANSWERS = ("note", "fix")
PAID_KIND = "paid-approval"
MAX_NOTE_CHARS = 600
KEPT = "kept"
CLOSED = "the issue is closed"
GONE = "the prompt is no longer open on the tracker"
NOT_AN_ANSWER = "this prompt does not take that answer"
ALREADY = "the prompt is already answered on the tracker"
CHANGED = "the prompt no longer carries that box"
PAID = "a paid check is approved only with its typed confirmation"
NOTE_BLOCK = "a note may not carry a verify block"
EDITED = "the prompt changed on the tracker since you read it"
AMBIGUOUS = "both boxes are ticked on the tracker; untick one there"
# Which of `labels(prompt)` an answer ticks.
BOX_OF = {"passed": 0, "failed": 1, "approve": 0, "drop": 0}


class Refused(Exception):
    """The answer is not written; `str(error)` is the one-line reason."""


def is_runner_prompt(marker: Marker) -> bool:
    """Whether `marker` is an owner prompt of the runner: a `verify-*` reason with `block` and `check`."""
    return (marker.kind == verify_owner.KIND and marker.fields.get("reason") in verify_owner.REASONS
            and "block" in marker.fields and "check" in marker.fields)


def is_paid(marker: Marker) -> bool:
    """Whether `marker` is an approval of a paid check."""
    return marker.fields.get("reason") == APPROVE and marker.fields.get("effects") == "paid"


def kind_of(marker: Marker) -> str:
    """The console's name for the prompt: `paid-approval` for a paid one, else its reason's kind."""
    return PAID_KIND if is_paid(marker) else KINDS[marker.fields["reason"]]


def content_version(marker: Marker) -> str:
    """A digest of what the owner reads in the prompt: its marker fields and its whole body.

    A failure card stays open after `fix` ticks its own box, so that box does not count: what the owner read before
    the fix still answers the card after it."""
    body = marker.body
    if marker.fields.get("reason") == FAILURE:
        body = verify_card.untick(body, verify_owner.FIX)
    return telemetry_digest({"fields": marker.fields, "body": body})


def labels(marker: Marker) -> tuple[str, ...]:
    """The runner's own answer boxes of the prompt."""
    reason = marker.fields.get("reason")
    if reason == FAILURE:
        return verify_card.box_labels(marker.body)
    if reason == ASK:
        return verify_owner.ACCEPT, verify_owner.REJECT
    if reason == DECISION:
        return verify_owner.PASSED, verify_owner.NOT_VERIFIED
    if reason == APPROVE:
        return (verify_owner.RUN_IT,)
    if reason == STALE:
        return (verify_owner.waive_label(marker.fields.get("host", "")),)
    return ()


def ask_check_id(sentence: str) -> str:
    """The check id an ask prompt's `sentence` names, else `""`."""
    candidate = sentence.partition(":")[0]
    if candidate and not any(ch.isspace() for ch in candidate) and sentence == verify_owner.ask_sentence(candidate):
        return candidate
    return ""


def held_acs(comments: Sequence[tuple[int, str, str]]) -> frozenset[str]:
    """The upper-cased `ac` ids of the checks of the issue's held verify block, else none."""
    held = verify_issues.select([verify_issues.Comment(cid, association, body, "1970-01-01T00:00:00Z")
                                 for cid, association, body in comments])
    block = held.block if held is not None else None
    checks = block.get("checks") if isinstance(block, dict) else None
    if not isinstance(checks, list):
        return frozenset()
    return frozenset(check["ac"].upper() for check in checks
                     if isinstance(check, dict) and isinstance(check.get("ac"), str))


def held_check_at(comments: Sequence[tuple[int, str, str]], block: object, index: int) -> dict | None:
    """The check at `index` of the issue's held verify block when that block's key is `block`, else None.

    `comments` are the same triples and the block the same one as `held_acs`; a block of another key, an
    unparsable one, one without a `checks` list, an index out of range and a check that is no object give None."""
    held = verify_issues.select([verify_issues.Comment(cid, association, body, "1970-01-01T00:00:00Z")
                                 for cid, association, body in comments])
    found = held.block if held is not None else None
    checks = found.get("checks") if isinstance(found, dict) else None
    if held is None or held.key != block or not isinstance(checks, list) or not 0 <= index < len(checks):
        return None
    check = checks[index]
    return check if isinstance(check, dict) else None


def held_settled(comments: Sequence[tuple[int, str, str]]) -> bool:
    """Whether the runner has settled the issue's held verify block: closed with an outcome, or every check passed."""
    held = verify_issues.select([verify_issues.Comment(cid, association, body, "1970-01-01T00:00:00Z")
                                 for cid, association, body in comments])
    block = held.block if held is not None else None
    checks = block.get("checks") if isinstance(block, dict) else None
    if held is None or not isinstance(checks, list) or not checks:
        return False
    closing = verify_issues.live_one(held.markers, verify_issues.CLOSED, {"block": held.key})
    if closing is not None and closing.fields.get("outcome") in CLOSED_OUTCOMES:
        return True
    for index in range(len(checks)):
        result = verify_issues.latest_result(held.markers, held.key, index)
        if result is None or result.fields.get("state") not in SETTLED_STATES:
            return False
    return True


def answers_of(prompt: Marker, markers: Sequence[Marker]) -> tuple[str, ...]:
    """The answers `prompt` takes now: for a failure card those whose box it carries, less `fix` while a live
    `verify-fix-filed` marker of its block stands in `markers`, and less `rerun` while `Accept as it is` is ticked
    (and `Run it again` is not), which a second tick would leave ambiguous; for any other reason `ANSWERS[reason]`."""
    reason = prompt.fields["reason"]
    if reason != FAILURE:
        return ANSWERS[reason]
    boxes = labels(prompt)
    filed = verify_issues.live_one(list(markers), verify_issues.FIX_FILED, {"block": prompt.fields.get("block", "")})
    # `Run it again` beside a ticked `Accept as it is` that has no reason yet would tick both boxes.
    accepting = _card_ticked(prompt, verify_owner.ACCEPT_AS_IS) and not _card_ticked(prompt, verify_owner.RERUN)
    withheld = ("fix",) * (filed is not None) + ("rerun",) * accepting
    return tuple(a for a in ANSWERS[FAILURE] if CARD_LABEL[a] in boxes and a not in withheld)


def _card_ticked(card: Marker, label: str) -> bool:
    return verify_card.ticked(card.body, label)


def ambiguous(marker: Marker) -> bool:
    """Whether both boxes of the prompt are ticked, which the runner keeps pending."""
    if marker.fields.get("reason") == FAILURE:
        return _card_ticked(marker, verify_owner.RERUN) and _card_ticked(marker, verify_owner.ACCEPT_AS_IS)
    boxes = labels(marker)
    return len(boxes) == 2 and verify_owner.answer(marker, *boxes) == "ambiguous"


def answered(marker: Marker, markers: Sequence[Marker]) -> bool:
    """Whether the prompt already carries the owner's answer; an ambiguous prompt does not."""
    reason = marker.fields.get("reason")
    if reason == ACT:
        return False
    if reason == FAILURE:
        return not ambiguous(marker) and (
            _card_ticked(marker, verify_owner.RERUN)
            or (_card_ticked(marker, verify_owner.ACCEPT_AS_IS) and verify_card.reason_words(marker.body) is not None))
    if reason == APPROVE:
        return verify_owner.ticked(marker, verify_owner.RUN_IT) or verify_owner.consumed(markers, marker.comment_id)
    return verify_owner.answer(marker, *labels(marker)) in ("yes", "no")


def _says(prompt: Marker, answer: str, note: str | None = None) -> bool:
    """Whether `prompt` already carries exactly `answer`: its box ticked, and for a two-box prompt only that one.

    A failure card says `accept` only with the very words of `note` written."""
    if prompt.fields.get("reason") == FAILURE:
        if answer == "accept":
            return (_card_ticked(prompt, verify_owner.ACCEPT_AS_IS)
                    and verify_card.reason_words(prompt.body) == verify_card.words_of(note or ""))
        return answer in CARD_LABEL and _card_ticked(prompt, CARD_LABEL[answer])
    if answer not in BOX_OF:
        return False
    boxes = labels(prompt)
    if answer in ("passed", "failed"):
        return verify_owner.answer(prompt, *boxes) == ("yes" if BOX_OF[answer] == 0 else "no")
    return verify_owner.ticked(prompt, boxes[0])


def _kept(prompt: Marker | None, markers: Sequence[Marker], comment_id: int) -> bool:
    """Whether stale prompt `prompt` is already ended as `kept` by an `end` marker of `comment_id`."""
    return (prompt is not None and is_runner_prompt(prompt) and prompt.fields.get("reason") == STALE
            and any(m.kind == forge_markers.END_KIND and m.fields.get("of") == str(comment_id)
                    and m.fields.get("reason") == KEPT for m in markers))


def note_body(slug: str, issue: int, comment_id: int, note: str) -> str:
    """The comment that carries an owner's note on prompt `comment_id`."""
    return (f"Owner's note on https://github.com/{slug}/issues/{issue}#issuecomment-{comment_id}, "
            f"sent from the console:\n\n{note}")


def _check_arguments(answer: str, note: str | None) -> None:
    if (answer in WORDS_ANSWERS) != (note is not None):
        raise ValueError("a note is given exactly when the answer is note or accept")
    if note is not None and (not isinstance(note, str) or not note.strip() or len(note) > MAX_NOTE_CHARS):
        raise ValueError(f"a note is a non-blank string of at most {MAX_NOTE_CHARS} characters")


def answer_prompt(slug: str, issue: int, comment_id: int, answer: str, *, version: str,
                  note: str | None = None, paid: bool = False) -> None:
    """Write the owner's `answer` to prompt `comment_id` of `issue`: one tick, one `end` or one note.

    `version` is the `content_version` of the prompt as the owner read it; a prompt that differs is refused."""
    _check_arguments(answer, note)
    parent = forge_api.api_get(f"repos/{slug}/issues/{issue}")
    if not isinstance(parent, dict) or not isinstance(parent.get("state"), str):
        raise ForgeError("payload_invalid", "issue reply has no state")
    if parent["state"] != "open":
        raise Refused(CLOSED)
    markers = forge_markers.list_markers(slug, issue, TRUSTED)
    prompt = next((m for m in markers if m.comment_id == comment_id), None)
    if answer == "keep" and _kept(prompt, markers, comment_id):
        return
    if prompt is None or not is_runner_prompt(prompt) or not forge_markers.is_live(prompt, markers):
        raise Refused(GONE)
    if answer not in answers_of(prompt, markers):
        raise Refused(NOT_AN_ANSWER)
    card = prompt.fields["reason"] == FAILURE
    if card and _says(prompt, answer, note):
        return
    if answered(prompt, markers):
        if not card and _says(prompt, answer):
            return
        raise Refused(ALREADY)
    if ambiguous(prompt):
        raise Refused(AMBIGUOUS)
    if version != content_version(prompt):
        raise Refused(EDITED)
    if is_paid(prompt) and answer == "approve" and not paid:
        raise Refused(PAID)
    if answer == "note":
        body = note_body(slug, issue, comment_id, note)
        if FENCE.search(body.replace("\r\n", "\n").replace("\r", "\n")):
            raise Refused(NOTE_BLOCK)
        forge_markers.post(slug, issue, body)
    elif answer == "keep":
        forge_markers.end(slug, issue, comment_id, KEPT)
    elif card:
        text = prompt.body
        if answer == "accept":
            if FENCE.search(verify_card.words_of(note)):
                raise Refused(NOTE_BLOCK)
            if not verify_card.ticked(text, verify_owner.ACCEPT_AS_IS):
                text = verify_card.tick(text, verify_owner.ACCEPT_AS_IS)
            written = None if text is None else verify_card.with_reason(text, note)
        else:
            written = verify_card.tick(text, CARD_LABEL[answer])
        if written is None:
            raise Refused(CHANGED)
        forge_markers.edit(slug, comment_id, written)
    else:
        ticked = verify_owner.tick(prompt.body, labels(prompt)[BOX_OF[answer]])
        if ticked is None:
            raise Refused(CHANGED)
        forge_markers.edit(slug, comment_id, ticked)
