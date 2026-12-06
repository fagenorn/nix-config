"""The runner's failure-card steps (issue 2290), as functions over the pass.

Each function takes the `_Pass` of `verify_run` as `run`; this module never imports `verify_run`, which calls it.

A held issue gets one failure card at a time: a runner `owner-action` prompt of reason `verify-failure` that lists
every check whose latest result is `fail` or `expired`, with its output or its numbers, and offers three answers.
`raise_card` posts it at the end of a pass: a check needs a card when its latest result is open (`fail` or
`expired`), some host can take it and no card of the block that covers it was posted after that result. With no live
card the pass posts one covering every check that needs one; with a live card that carries no run-again or accept
tick it posts the next round covering the live card's still-open checks plus the new ones and ends the old card
`revised`, so the inbox shows one card holding every output; a live card that carries an answer is never revised,
because its answer is honoured first. Of several live cards the one kept is the contest winner of the highest round
(its smallest comment id), never the newest comment, since a losing poster deletes its own. A card is posted once per (`block`, `round`): a racing pass loses the
contest and deletes its own.

`Run it again` is honoured only while some host can run every check of the card (`rerunnable`): a card posted while
its host was live may outlive it, and a live card whose ticked box no host can honour is replaced by a card without
the box. A check whose script declares a fixed period (`verify_run.FIXED_PERIOD`) cannot run again either
(`can_run_again`): a card covering one has no box, and says why in one line above the boxes. A check whose recorded run again no host ran (its host retired since) is open again for a new card. The rerun result
names the time of the answer (`anchor`, the card's last edit, kept whichever pass honours it), and the check run again measures from it.

The runner never edits a card: the console's one write is the only edit of a card's answer section, and an edit is a
whole-body PATCH with no condition, so two writers of one comment would lose each other's update.

`Accept as it is` is honoured only with its reason (`verify_card.reason_words`): each carded check gets one
`accepted` result naming the card and quoting the words, under its lease, and a tick without words records nothing
(`pending reason_missing`). The runner's `close` then closes the issue completed, whatever the state of its other
checks (`verify_run`).

A live unticked legacy `verify-decision` of a carded check is ended `carded` when the card is posted, so the inbox
never shows both; a ticked one is still honoured by the pass's `answer`, and its check stays off the card that pass.

`File a fix` files one fix issue per held block version, whatever the number of passes, hosts or overlapping runs
(`file_fix`): under a per-block lease (a `verify-run` of `block` and `fix=file`), found again by its `verify-fix-of`
tag after a create whose reply was lost, the lowest number standing, under the held issue's milestone only when that
sprint is open. The held issue is then blocked by the fix exactly once (`link_fix`, matched by database id across
every page of its blockers), and only then does a `verify-fix-filed` marker name the fix: the inbox shows its
sentence as the card's last line and offers no second fix. The card stays open for run again and accept.
"""
from collections.abc import Sequence
from datetime import datetime

from agent_tools.claims import forge_markers
from agent_tools.claims.forge_markers import Marker
from agent_tools.system import forge_api
from agent_tools.verification import verify_card, verify_issues, verify_owner

FIX_LABEL = ("verification-fix", "1D76DB")


def covers(card: Marker, index: int) -> bool:
    """Whether the failure `card` covers the check `index`."""
    return index in verify_owner.card_checks(card)


def accounted(markers: Sequence[Marker], block_key: str, card: Marker, index: int) -> bool:
    """Whether the check `index` needs no more of `card`: a live result of it names the card as its answer, or its
    latest result is no longer one a card is about."""
    named = any(m.kind == verify_issues.RESULT and m.fields.get("block") == block_key
                and m.fields.get("check") == str(index) and m.fields.get("owner") == str(card.comment_id)
                and forge_markers.is_live(m, markers) for m in markers)
    latest = verify_issues.latest_result(list(markers), block_key, index)
    return named or not verify_owner.card_open(card, latest)


def candidates(markers: Sequence[Marker], block_key: str) -> list[Marker]:
    """The cards of the block whose answer is still honoured: the live ones and those ended `revised`, which the
    owner may have answered just before the next round replaced them, ascending id."""
    markers = list(markers)
    revised = {int(m.fields["of"]) for m in markers if m.kind == forge_markers.END_KIND
               and m.fields.get("reason") == "revised" and m.fields.get("of", "").isdigit()}
    return [card for card in verify_owner.same_identity(markers, {"reason": verify_owner.FAILURE, "block": block_key})
            if forge_markers.is_live(card, markers) or card.comment_id in revised]


def answer_card(run) -> None:
    """Honour the answer ticked on a card of the block, once per carded check; no report line of its own for a
    check it recorded (the check loop writes that line)."""
    checks = run.block["checks"]
    cards = candidates(run.markers, run.block_key)
    asked = [card for card in cards if verify_card.ticked(card.body, verify_owner.FIX)]
    if asked and verify_issues.live_one(run.markers, verify_issues.FIX_FILED, {"block": run.block_key}) is None:
        live = [card for card in cards if forge_markers.is_live(card, run.markers)]
        file_fix(run, max(live or asked, key=lambda card: card.comment_id))
    for card in candidates(run.markers, run.block_key):
        covered = verify_owner.card_checks(card)
        if not covered or covered[0] >= len(checks):
            continue
        rerun = verify_card.ticked(card.body, verify_owner.RERUN)
        accept = verify_card.ticked(card.body, verify_owner.ACCEPT_AS_IS)
        if rerun and accept:
            run.line(covered[0], checks[covered[0]]["ac"], "pending", "owner_ambiguous")
        elif rerun:
            if rerunnable(run, card):  # a card posted while its host was live may outlive it: nothing runs again then
                settle_card(run, card, "rerun")
        elif accept:
            words = verify_card.reason_words(card.body)
            if words is None:
                run.line(covered[0], checks[covered[0]]["ac"], "pending", "reason_missing")
            else:
                settle_card(run, card, "accepted", words)


def rerunnable(run, card: Marker) -> bool:
    """Whether some host can run again every check of `card`: none that nobody takes or that measures a fixed period."""
    checks = run.block["checks"]
    return all(can_run_again(run, checks[i]) for i in verify_owner.card_checks(card) if i < len(checks))


def can_run_again(run, check) -> bool:
    """Whether `check` can be run again: some host takes it, and its script does not declare a fixed period."""
    return run.bound(check) is not None and not run.fixed_period(check)


def _open(run, index: int) -> bool:
    """Whether the check `index` is one a card is about: its latest result is open, or a run again was recorded for
    it and no host can take it to run it, which leaves it with no way out but a new card."""
    state = run.states[index]
    return state in verify_card.OPEN_STATES or (state == "rerun" and run.bound(run.block["checks"][index]) is None)


def answered_at(run, card: Marker) -> datetime:
    """The forge's time of the owner's answer on `card`: the card's last edit, which only the owner's tick makes (the
    runner never edits a card), never the time of the pass that honours it, so a pass that resumes a day later still
    measures the period that started at the tick. The pass's own listing carries only the time a comment was posted,
    so the edit time is read from a fresh listing; capped at the pass's time."""
    fresh = next((m for m in forge_markers.list_markers(run.slug, run.number, verify_issues.TRUSTED)
                  if m.comment_id == card.comment_id), card)
    return min(fresh.updated_at, run.ctx.now())


def settle_card(run, card: Marker, state: str, words: str = "") -> bool:
    """Record `state` for each check of `card` not yet accounted, under the check's lease; True when every check
    of the card is accounted afterwards. It never ends the card: the pass's sweep ends it once all are accounted,
    and a check whose lease was lost is finished by a later pass. `words` is the owner's reason an accepted result
    carries."""
    key, checks = run.block_key, run.block["checks"]
    recorded = False
    answered = answered_at(run, card) if state == "rerun" else None
    for index in verify_owner.card_checks(card):
        if index >= len(checks) or accounted(run.markers, key, card, index):
            continue
        ac, match = checks[index]["ac"], {"block": key, "check": str(index)}
        previous = verify_issues.latest_result(run.markers, key, index)
        lease = run.take_lease(ac, match)
        if lease is None:
            run.line(index, ac, "pending", "lost_contest")
            continue
        try:
            if not run.unchanged_since(index, previous):
                run.line(index, ac, "pending", "lost_contest")
                continue
            if state == "rerun":  # the expiry window restarts: its due marker goes before the result lands
                for due in forge_markers.contest(run.markers, verify_issues.DUE, match):
                    forge_markers.end(run.slug, run.number, due.comment_id, "rerun")
            extra = {"anchor": answered.isoformat()} if answered is not None else {}
            run.record(index, ac, state, None, {}, "", "", words=words, owner=str(card.comment_id), **extra)
            recorded = True
        finally:
            forge_markers.delete(run.slug, lease)
    if recorded:
        run.markers = verify_issues.visible(
            forge_markers.list_markers(run.slug, run.number, verify_issues.TRUSTED), run.block_id)
    return all(accounted(run.markers, key, card, i) for i in verify_owner.card_checks(card) if i < len(checks))


def held_facts(run) -> tuple[str, int | None]:
    """The held issue's title and the number of its milestone when that milestone is open, else None."""
    issue = forge_api.api_get(f"repos/{run.slug}/issues/{run.number}")
    title = issue.get("title") if isinstance(issue, dict) else None
    if not isinstance(title, str):
        raise forge_api.ForgeError("payload_invalid", "the held issue has no title")
    milestone = issue.get("milestone")
    number = milestone.get("number") if isinstance(milestone, dict) and milestone.get("state") == "open" else None
    return title, number if isinstance(number, int) and not isinstance(number, bool) else None


def link_fix(run, fix: int) -> None:
    """Block the held issue by the issue `fix` unless a blocker of it already has the fix's database id, which is
    read on every page: a blocker of another repository with the same number is not the fix."""
    fix_id = forge_api.api_get(f"repos/{run.slug}/issues/{fix}")
    fix_id = fix_id.get("id") if isinstance(fix_id, dict) else None
    if not isinstance(fix_id, int) or isinstance(fix_id, bool):
        raise forge_api.ForgeError("payload_invalid", "the fix has no database id")
    pages = forge_api.api_pages(f"repos/{run.slug}/issues/{run.number}/dependencies/blocked_by?per_page=100")
    if not all(isinstance(page, list) and all(isinstance(entry, dict) for entry in page) for page in pages):
        raise forge_api.ForgeError("payload_invalid", "blockers are not an array of objects")
    if any(entry.get("id") == fix_id and not isinstance(entry.get("id"), bool) for page in pages for entry in page):
        return
    forge_api.add_blocked_by(run.slug, run.number, fix_id)


def _carded_states(markers: Sequence[Marker], key: str, card: Marker, count: int) -> list[str]:
    """The newest `fail` or `expired` result of each check of `card`, which is what the owner asked a fix for even
    when the check has passed since; a check with none counts as failed."""
    states = []
    for index in verify_owner.card_checks(card):
        if index >= count:
            continue
        open_results = [m for m in markers if m.kind == verify_issues.RESULT and m.fields.get("block") == key
                        and m.fields.get("check") == str(index) and m.fields.get("state") in verify_card.OPEN_STATES
                        and forge_markers.is_live(m, markers)]
        newest = max(open_results, key=lambda m: m.comment_id, default=None)
        states.append(newest.fields["state"] if newest is not None else "fail")
    return states


def file_fix(run, card: Marker) -> None:
    """File the one fix of this held block version for `card`'s checks, link it and record it; never edits a card.

    Everything runs under the block's fix lease, so another run of any host is filing when it is not won."""
    key = run.block_key
    lease = run.take_lease("the fix", {"block": key, "fix": "file"})
    if lease is None:
        return
    try:
        run.markers = verify_issues.visible(
            forge_markers.list_markers(run.slug, run.number, verify_issues.TRUSTED), run.block_id)
        if verify_issues.live_one(run.markers, verify_issues.FIX_FILED, {"block": key}) is not None:
            return
        title, milestone = held_facts(run)
        text = verify_card.fix_title(run.number, title, _carded_states(run.markers, key, card, len(run.block["checks"])))
        tag = {"issue": str(run.number), "block": key}
        found = run.filed(run.block_at, tag, FIX_LABEL[0], verify_issues.FIX_OF)
        if not found:
            forge_api.ensure_label(run.slug, *FIX_LABEL)
            body = forge_markers.render(verify_issues.FIX_OF, tag, f"Fix of #{run.number}.",
                                        verify_card.evidence(card.body))
            created = forge_api.create_issue(run.slug, text, body, (FIX_LABEL[0],), milestone=milestone)
            found = [*run.filed(run.block_at, tag, FIX_LABEL[0], verify_issues.FIX_OF), created]
        fix = min(found)
        for extra in sorted(set(found) - {fix}):
            forge_api.close_issue(run.slug, extra, "not_planned")
        link_fix(run, fix)
        run.write(verify_issues.FIX_FILED, {"block": key, "fix": str(fix), "host": run.host},
                  verify_card.fix_line(fix, text), {"block": key})
    finally:
        forge_markers.delete(run.slug, lease)


def _round(card: Marker) -> int:
    """The round of a failure card; a card with no readable round is the oldest."""
    value = card.fields.get("round", "")
    return int(value) if value.isdigit() else 0


def _decided(run, markers: Sequence[Marker], index: int) -> bool:
    """Whether a live legacy decision of the check carries a ticked box: `answer` honours it this pass."""
    return any(verify_owner.ticked(p, label) for p in verify_owner.live_prompts(
        markers, (verify_owner.DECISION,), run.block_key, index)
        for label in (verify_owner.PASSED, verify_owner.NOT_VERIFIED))


def fix_pending(card: Marker, markers: Sequence[Marker]) -> bool:
    """Whether the failure `card` asks for a fix that no live `verify-fix-filed` marker of its block names yet: the
    card is not settled, whatever its checks say now, until a pass has filed the fix."""
    return (card.fields.get("reason") == verify_owner.FAILURE and verify_card.ticked(card.body, verify_owner.FIX)
            and verify_issues.live_one(list(markers), verify_issues.FIX_FILED,
                                       {"block": card.fields.get("block", "")}) is None)


def _end_decisions(run, markers: Sequence[Marker], indices: Sequence[int]) -> None:
    """End the live legacy decisions of the checks `indices` that carry no tick, `carded`: the card replaces them. A
    ticked one is honoured by the pass's `answer`."""
    for index in indices:
        for decision in verify_owner.live_prompts(markers, (verify_owner.DECISION,), run.block_key, index):
            if not any(verify_owner.ticked(decision, label) for label in (verify_owner.PASSED, verify_owner.NOT_VERIFIED)):
                forge_markers.end(run.slug, run.number, decision.comment_id, "carded")


def raise_card(run) -> None:
    """Post the failure card of the held issue when a check needs one; no report line."""
    checks = run.block["checks"]
    if not any(_open(run, i) for i in range(len(checks))):
        return
    markers = run.markers = verify_issues.visible(
        forge_markers.list_markers(run.slug, run.number, verify_issues.TRUSTED), run.block_id)
    key = run.block_key
    cards = verify_owner.same_identity(markers, {"reason": verify_owner.FAILURE, "block": key})
    live = [card for card in cards if forge_markers.is_live(card, markers)]
    top = max((_round(card) for card in live), default=0)
    # the contest winner of the highest round (its smallest comment id): a loser of that round is deleted by its poster
    current = min((card for card in live if _round(card) == top), key=lambda card: card.comment_id, default=None)
    for stray in live:  # a run that stopped between posting a card and ending the one it replaced, or its own loser
        if stray is not current:
            forge_markers.end(run.slug, run.number, stray.comment_id, "revised")
    if current is not None:  # a run that stopped between posting the card and ending the decisions it replaces
        _end_decisions(run, markers, verify_owner.card_checks(current))
    opened = [i for i in range(len(checks))
              if _open(run, i)
              and verify_issues.latest_result(markers, key, i) is not None and not _decided(run, markers, i)]
    # a live card whose ticked run again no host can honour is a dead answer: its checks need a card without that box
    dead = current is not None and not rerunnable(run, current) \
        and verify_card.ticked(current.body, verify_owner.RERUN) \
        and not verify_card.ticked(current.body, verify_owner.ACCEPT_AS_IS)
    needing = [i for i in opened if (dead and covers(current, i)) or not any(
        covers(card, i) and card.comment_id > verify_issues.latest_result(markers, key, i).comment_id
        for card in cards)]
    if not needing:
        return
    answered = current is not None and not dead and any(
        verify_card.ticked(current.body, label) for label in (verify_owner.RERUN, verify_owner.ACCEPT_AS_IS))
    if answered and not all(accounted(markers, key, current, i)
                            for i in verify_owner.card_checks(current) if i < len(checks)):
        return  # its answer is honoured first
    if answered:  # its answer was honoured: the sweep ends it, and the failures it did not cure need a new card
        current = None
    covered = sorted(set(needing) | ({i for i in verify_owner.card_checks(current) if i in opened}
                                     if current is not None else set()))
    filed = verify_issues.live_one(markers, verify_issues.FIX_FILED, {"block": key})
    runnable = all(can_run_again(run, checks[i]) for i in covered)  # nobody takes it, or its period is over
    fixed = sum(1 for i in covered if run.fixed_period(checks[i]))
    labels = tuple(label for label in verify_card.BOXES
                   if (label != verify_owner.FIX or filed is None) and (label != verify_owner.RERUN or runnable))
    ticked = (verify_owner.FIX,) if filed is None and any(
        verify_card.ticked(card.body, verify_owner.FIX) for card in cards) else ()
    parts = [_part(run, markers, i, checks[i]) for i in covered]
    fields = {"reason": verify_owner.FAILURE, "block": key, "check": str(covered[0]),
              "checks": "+".join(map(str, covered)), "round": str(len(cards) + 1)}
    note = verify_card.no_rerun_line(fixed, len(covered)) if fixed else None
    sentence, extra = verify_card.card_text(fields, parts, labels, ticked, note=note)
    won = run.prompt(verify_owner.FAILURE, covered[0], {"checks": fields["checks"], "round": fields["round"]},
                     sentence, extra, identity=("reason", "block", "round"))
    if not won:
        return
    if current is not None:
        forge_markers.end(run.slug, run.number, current.comment_id, "revised")
    _end_decisions(run, markers, covered)


def _part(run, markers: Sequence[Marker], index: int, check) -> verify_card.Part:
    """What the card says of the check `index`, from its latest result."""
    open_results = [m for m in markers if m.kind == verify_issues.RESULT and m.fields.get("block") == run.block_key
                    and m.fields.get("check") == str(index) and m.fields.get("state") in verify_card.OPEN_STATES
                    and forge_markers.is_live(m, markers)]
    # the newest failure or expiry, which a recorded run again that no host ran leaves as the evidence
    latest = max(open_results, key=lambda m: m.comment_id, default=None) \
        or verify_issues.latest_result(markers, run.block_key, index)
    command, output = verify_card.unfenced(latest.body)
    due = run.live(verify_issues.DUE, {"block": run.block_key, "check": str(index)})
    lines = due.body.split("\n") if due is not None else []
    # a check that expired because its host went silent ran out of the host's seven days, not its own window
    days = verify_owner.STALE_AGE.days if "stale" in latest.fields \
        else check.get("expires_after_days") or verify_card.DEFAULT_EXPIRY_DAYS
    return verify_card.Part(
        ac=check["ac"], state=latest.fields["state"], host=latest.fields.get("host", "a host"),
        url=f"https://github.com/{run.slug}/issues/{run.number}#issuecomment-{latest.comment_id}",
        command=command, output=output, days=days,
        due=lines[1] if len(lines) > 1 else None)
