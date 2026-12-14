"""`verify-rounds`: what a delivery's verification rounds counted, read back from its engine ledger, its
contract and its worktree; nothing here writes.

    verify-rounds round --holder H --worktree-path P
    verify-rounds round-reviewed --holder H --worktree-path P
    verify-rounds fix-range --worktree-path P --head S [--holder H]
    verify-rounds retested --holder H --worktree-path P
    verify-rounds early --holder H --worktree-path P
    verify-rounds verified --holder H --worktree-path P

No engine module imports this module, so it is outside the engine package's line cap. A procedure cannot hold
a count a continue resets, so each is read here from the ledger, as `deliver-standard.js` held it in memory.
A continue starts a new verify run, hence the fix count is over the delivery's verify runs, not the current one.

The verify runs are the runs of `land_tally.delivery_runs(holder)` whose procedure is `VERIFY`; the current
run is the last. Each command prints one compact JSON line; a failure prints `{"verdict": "error", "error":
<code>, "detail": <text>}` and exits 1, with `error` one of `usage`, `no_run`, `no_verify_run`,
`no_verification`, `ledger_unreadable` or `contract_refused`.

`round` rules, in order, each with the program line it ports:

- no verify run is `no_verify_run`; the latest result of `VERIFICATION_STEPS` of the current run is the
  verification read, and none is `no_verification`.
- a read at a head other than the commit the last `ws-check` of the run read (the reviewed fix) is `verify`: the
  full rerun is bound to the reviewed commit, so a commit made after the review never lands unreviewed.
- a read whose verdict is `passed` is `retest` with `start_head = untested_start(runs)` when that is not None
  and not the read's own head, else `passed` (`deliver-standard.js:2941-2946`, the retest after the loop).
- any other verdict than `failed` or `dirty` is `verify` (`deliver-standard.js:2937`).
- any `fail` result with `no_slot` true is `verify`, before the dirty problem is looked at, so slot exhaustion
  never reaches a fix (`deliver-standard.js:2912`).
- (`round-reviewed` only; `round` keeps the verdicts a run saved before this subcommand maps, so a continued
  older run still validates) a run whose latest narrowing graded `findings` (a fix review with a blocking finding)
  and that no later fix review has graded, whatever transitions a continue added since, is `fix`, with each
  blocking finding of the latest fix review added to `problems` as `{id: review, status: finding, summary, file,
  failing_input, kind, reran: false}`, unless a finding repeats one an earlier fix addressed (below), which is
  `review-spent`; this is answered before the unreviewed-head rule, because the fix moved the head the
  verification read, and only the findings are compared: the read's check failures are the ones the fix
  addressed and no rerun has graded.
- otherwise `fix`, unless a problem repeats a failure an earlier fix addressed (below), which is `spent`;
  `problems` is one entry per `fail` result (`reran` its `reran is True`), then the `?` problem when the tree is not
  `clean` (`DIRTY`) or the verdict is `dirty` on a clean tree (`MOVED`) (`deliver-standard.js:2709-2719`).

- `guards` are the declared ids whose `verification_conditions` entry sets `pre_commit: true`, else the ids
  `verified-tree run` runs, each `{id, argv, cwd}` of the contract resolved in the worktree, `cwd` absolute
  (`deliver-standard.js:1578-1587`, `PRE_COMMIT` and `PUSH_TESTS`).

No count ends the fix rounds; a repeated failure does, as a review's restated finding does. A failure is keyed
`(id, member)` for each member of its `fail` result's `failed` list, else `(id,)`; a review finding
`(review, file, failing_input)`; a dirty or moved tree `(?, summary)`. The keys a `fix` addressed are those of the
`round` result graded just before that `fix` was entered (none for a fix whose reply called the failure `unrelated`, which
addressed no failure, so the retry after a `verify-unrelated` stop fixes it again), read from the stored result of each verify run of the
delivery, so the keys are re-derived on every call. A current problem whose key an earlier fix addressed is repeated.
The answer adds `repeated`, the repeated keys, each a list, and `named`, one `{finding: <id[: member]>, restates:
round <k>}` per repeated failure, `k` being the 1-based number of the earliest fix that addressed it over the
window's verify runs; both are `[]` when nothing repeated, and both are stored in the `round` step result.

The window of verify runs whose fixes count for that rule starts after the delivery's latest run of the `look`
procedure that entered `owner-fix` (a `changes` or `fix` answer), in `delivery_runs` order, so a look fix is
verified afresh and a failure fixed before the look is not a repeat; with no such look run the window is every
verify run of the delivery. Nothing is stored: the window is read from `delivery_runs` and the look run's ledger on
each call. The fix numbers `k` count within the window.

`untested_start(runs)` (the program never marks a verify fix; `deliver-standard.js:922-934` marks the others): at
each `ws-check` result of a verify run, with the latest `fix` result graded before it, no start pending, no
non-blank `tests` in that fix and the `ws-check` commit blank or other than its `start_head`, the pending start
becomes the `ws-check` `start_head`: the verified head before the fix, never a sha the fix reply names. A fix
entered whose `ws-check` recorded no result (the run stopped first, or the fix agent never replied) counts as
recording no test, and its start is the latest verification head before it (a `ws-check` result with no
`start_head` falls back to the same head). A `retested` transition with outcome `done` clears it, and so does a `checks` result that passed at the head a
`retested` transition with outcome `cut` was graded at, and a verification that passed at another head than the one a `retested`
transition with outcome `committed` was graded at; a pass clears it only when a check ran (a `synced_since` read, or one with no
`pass` result, runs none).

`fix-range` (`deliver-standard.js:2738-2744`): `commit` is the worktree's HEAD and the range is read by
`verified_tree.fix_range`; a range git cannot read answers `unread` with the `commit` still the HEAD it read (empty only when
HEAD itself is unreadable), so the narrowed rerun, which reads the stored results and not the range, is bound to it. With
`--holder` it also answers `notes` and `outside_diff` (the reply's `{file, why}` objects, kept whole), read from the latest `fix` reply of the current verify run
since its latest `round` result (a reply names them; a bound that fired stores `{bound}`, no reply). With no such reply,
a worktree whose HEAD descends from `--head`, differs from it and is clean answers `read` with `notes` saying the
session was cut by its wall bound after committing and `outside_diff` empty, so a committed fix cut by its bound
goes on to the fix review and the checks; any other worktree with no reply answers `uncommitted`, which stops
`verify-fix`. Nothing is stored: the reply, or its absence, is read from the ledger and the worktree each call.

With the `mechanical-fix` trial switch on for the current verify run (`mechanical_fix.switched_on`) and no `id: review`
problem in its latest `round` result (a fix of a failed check, not of a review finding), a `read` or `unread` answer is
`mechanical` in its place, with the same members: the fix goes to the skipped-test lint (`mechanical-fix lint`) and the rerun, not
to a fix review. An untested fix whose own `fix-lint` graded `held` is covered by that lint, as a `retested` done covers
it, so `untested_start` no longer holds it pending and no retest follows; a fix with no such lint (a review finding's fix, a
lint that rose, a fix the run stopped before the lint) stays pending and is retested as ever. The switch is read from the
run's `run_started` event on each call and with it off nothing here changes.

A lint rise fails the round as a review's finding does: `lint-narrowing` counts as a narrowing and `fix-lint` as a review, so
a `lint-narrowing` that graded `findings`, with no later `fix-lint` or fix review graded, makes `round-reviewed` answer `fix`
with each finding of that `fix-lint` result added to `problems` as `{id: skipped-test-lint, status: finding, summary, file,
failing_input, kind, reran: false}` (the check's failure is the one the fix addressed and no rerun graded). A finding keyed
`(review, file, failing_input)` like a review finding, repeated by a later fix, is `review-spent`, so a skip the fixes keep
adding stops the run at `verify-fix-review` and never reaches `done`. Nothing is stored: the keys are re-derived on each call.

`retested` (`deliver-standard.js:2942-2944`): `untested` unless the latest `retest` reply is `done`, names the
latest `round` result's head as its start and commit, the worktree's HEAD is that head and its `tests` hold a
non-blank string; then `dirty` unless the reply says `clean` and `git status --porcelain --untracked-files=all`
prints nothing (untracked files included whatever `status.showUntrackedFiles` says, so the reply's word is not
taken); else `done`. A retest session cut by its wall bound stored no reply: with the worktree clean and its HEAD
the round's head that is `cut` (the checks are rerun at that head), and with a clean HEAD that descends from the
round's head and differs from it `committed` (the commit takes the fix review); any other such worktree is
`untested`.

`early` (issue 2022) says whether the checks that ran beside the final review speak for the worktree now. It reads the
latest stored result of `lite-checks` or `full-checks` across the delivery's runs of the `direct` and `outline-build`
procedures (`EARLY_RUNS`), the one of the latest run that has any, and answers one of three verdicts; a result whose verdict is
not `passed` or `failed`, a head or results that are not well formed, and a delivery whose ledger holds no such result (a
run begun before the early checks existed) are `none`:
- `current`: that result's head is the worktree's HEAD, the tree is clean and the last verification file holds that
  head and the digest of that result's results. It copies the reading as its own (`head`, `clean`, `results`, `tree`)
  and adds `reading`, the early checks' verdict, because its own verdict is `current`; `round` grades that reading.
- `moved`: that result passed, HEAD descends from that head, differs from it and the tree is clean. It answers `head`
  (the early one), `commit` (HEAD) and `digest` (of the early results) for the narrowed run, which carries a pass only
  when its id is conditional and no path the fix changed matches its globs, and reruns every other check. An early
  result that failed is never `moved`, so its fix gets the plain checks.
- `none`: anything else, so the plain checks run; also whenever the delivery's latest verify run to reach a stop or done ended at `verify-unrelated`, so its retry runs the checks again (issue 2829).
Nothing is stored: the ledger and the worktree are read on every call. `round`, `untested_start` and the
unreviewed-head rule read an `early` result that is `current` as a verification (its `reading` as the verdict), and
read a `moved` or `none` one as no verification.

`verified` (issue 2167) says whether the delivery's verification passed at the worktree as it is now, so a continue from a
checks stop need not verify again. It reads the delivery's latest verify run (`verify_runs(holder)[-1]`) and answers:
- `current` (with `head`): that run reached `done`, the head of its latest `VERIFICATION_STEPS` result is the worktree's HEAD
  and the tree is clean.
- `moved` (with `head`, the verified one, and `commit`, the worktree's HEAD): that run reached `done` and the head differs or
  the tree is dirty, so the verification no longer speaks for the worktree.
- `none`: the delivery has no verify run, its latest one did not reach `done` (it stopped), or its latest verification has no
  well formed head, or the worktree's HEAD is unreadable.
Nothing is stored: the ledgers and the worktree are read on every call, so no answer goes stale.

`round` also answers `digest`, `verified_tree.results_digest` of the read's results: the narrowed `rerun` passes it
back, so only the results this round graded can be carried.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from agent_tools.delivery import engine_ledger, land_tally, mechanical_fix
from agent_tools.delivery.land_tally import TallyError
from agent_tools.delivery.procedure_terms import VERIFY_UNRELATED, WALKED_ON
from agent_tools.verification import verified_tree

VERIFY = "verify"
LOOK = "look"
OWNER_FIX = "owner-fix"
VERIFICATION_STEPS = ("checks", "rerun", "early", "narrowed")
EARLY = "early"
VERIFIED = "verified"
EARLY_RUNS = ("direct", "outline-build")
EARLY_CHECKS = ("lite-checks", "full-checks")
CURRENT, MOVED_HEAD, NONE = "current", "moved", "none"
ROUND = "round"
ROUND_REVIEWED = "round-reviewed"
FIX = "fix"
FIXED = "fixed"
WS_CHECK = "ws-check"
RETEST = "retest"
RETESTED = "retested"
REVIEWS = ("fix-review", "fix-review-again")
NARROWINGS = ("narrowing", "narrowing-again", "lint-narrowing")
LINT = "fix-lint"
LINT_NARROWING = "lint-narrowing"
LINT_ID = "skipped-test-lint"
DIRTY = "the worktree has uncommitted changes, so the verified tree is not the pushed head"
MOVED = "the head moved while the verification ran, so no result speaks for one commit"
UNTESTED = "the fix report records no test command, so its commit is not pushed"
CUT_NOTES = "the session was cut by its wall bound after committing, so it returned no notes"
UNCOMMITTED = "the fix session was cut by its bound and left no commit on the verified head"
CUT_RETEST = "the retest session was cut by its wall bound and returned no reply"
RETEST_DIRTY = "the retest left the worktree changed, so the tested contents are not the commit and it is not pushed"


def _events(run_dir: Path) -> list[dict]:
    try:
        return engine_ledger.replay(Path(run_dir) / "events.jsonl")
    except engine_ledger.LedgerError as error:
        raise TallyError("ledger_unreadable", str(error)) from None


def _window(holder: str, root: Path | None) -> list[Path]:
    """The verify runs after the delivery's latest look run that entered `owner-fix` or took the transition
    `("answer-fixed", "committed")` (an answer fix that committed), in `delivery_runs` order."""
    runs = land_tally.delivery_runs(holder, root)
    started = [at for at, run in enumerate(runs) if land_tally._procedure(run) == LOOK
               and (any(e["event"] == "step_entered" and e["step"] == OWNER_FIX for e in _events(run))
                    or ("answer-fixed", "committed") in land_tally.transitions(run))]
    return [run for run in runs[started[-1] + 1 if started else 0:] if land_tally._procedure(run) == VERIFY]


def verify_runs(holder: str, root: Path | None = None) -> list[Path]:
    """The delivery's runs of the `VERIFY` procedure, in `delivery_runs` order; none is `no_verify_run`."""
    found = [run for run in land_tally.delivery_runs(holder, root) if land_tally._procedure(run) == VERIFY]
    if not found:
        raise TallyError("no_verify_run", "the delivery has no verify run")
    return found


def _tested(reply: Mapping) -> bool:
    tests = reply.get("tests")
    return isinstance(tests, list) and any(isinstance(test, str) and test.strip() for test in tests)


def _ran(read: Mapping) -> bool:
    """Whether a verification read passed by running a check: not a synced skip, and at least one `pass` result."""
    results = read.get("results")
    return (read.get("verdict") == "passed" and not read.get("synced_since") and isinstance(results, list)
            and any(isinstance(r, dict) and r.get("status") == "pass" for r in results))


def _reading(read: Mapping) -> dict | None:
    """A verification step's stored result read as a verification: an `early` answer of `moved` or `none` reused
    nothing, so it is None, and one that is `current` carries the early checks' verdict as `reading`."""
    verdict = read.get("verdict")
    if verdict in (MOVED_HEAD, NONE):
        return None
    return {**read, "verdict": read.get("reading")} if verdict == CURRENT else dict(read)


def _latest_reading(run: Path) -> dict | None:
    """The latest verification of the run, as `_reading` reads it; None when there is none."""
    found = land_tally.latest_result(run, VERIFICATION_STEPS, keep=lambda read: _reading(read) is not None)
    return None if found is None else _reading(found)


def untested_start(runs: Sequence[Path]) -> str | None:
    """The verified head before the earliest fix no `retested` done has covered and that recorded no test.

    A fix whose `ws-check` never recorded its result (the run stopped first, or the fix agent never replied) is
    read from the latest verification head before it, and a reply-less fix counts as recording no test."""
    pending: str | None = None
    head: str | None = None
    cut_head: str | None = None
    committed_from: str | None = None
    for run in runs:
        fix: dict | None = None
        anchor: str | None = None
        unchecked = False
        own = False  # the pending start is this fix's own
        for event in _events(run):
            step = event.get("step")
            if event["event"] == "step_entered" and step == FIX:
                fix, anchor, unchecked, own = {}, head, True, False
            elif event["event"] == "transition_taken" and step == RETESTED and event["outcome"] == "done":
                pending = None
            elif event["event"] == "transition_taken" and step == RETESTED and event["outcome"] == "cut":
                cut_head, committed_from = head, None
            elif event["event"] == "transition_taken" and step == RETESTED and event["outcome"] == "committed":
                cut_head, committed_from = None, head
            elif event["event"] == "outcome_graded" and step in VERIFICATION_STEPS:
                read = _reading(land_tally.stored(run, step, event["visit"]))
                if read is None:
                    continue
                seen = read.get("head")
                head = seen if isinstance(seen, str) and seen else head
                if _ran(read) and ((step == "checks" and cut_head is not None and head == cut_head)
                                   or (committed_from is not None and head != committed_from)):
                    pending, cut_head, committed_from = None, None, None
            elif event["event"] == "outcome_graded" and step == FIX:
                fix = land_tally.stored(run, FIX, event["visit"])
            elif event["event"] == "outcome_graded" and step == WS_CHECK and fix is not None:
                check = land_tally.stored(run, WS_CHECK, event["visit"])
                start, commit = check.get("start_head") or anchor, check.get("commit")
                unchecked = False
                if (pending is None and not _tested(fix) and isinstance(start, str) and start
                        and (not commit or commit != start)):
                    pending, own = start, True
            elif (event["event"] == "outcome_graded" and step == LINT and own
                  and land_tally.stored(run, LINT, event["visit"]).get("verdict") == "held"):
                pending, own = None, False
        if unchecked and pending is None and fix is not None and not _tested(fix) and anchor:
            pending = anchor
    return pending


def _unreviewed(run: Path) -> bool:
    """Whether the latest verification of the run is at a head other than the fix `ws-check` last read."""
    reviewed: str | None = None
    moved = False
    for event in _events(run):
        step = event.get("step")
        if event["event"] != "outcome_graded":
            continue
        if step == WS_CHECK:
            commit = land_tally.stored(run, WS_CHECK, event["visit"]).get("commit")
            reviewed = commit if isinstance(commit, str) and commit else None
        elif step in VERIFICATION_STEPS and reviewed is not None:
            read = _reading(land_tally.stored(run, step, event["visit"]))
            if read is not None:
                head = read.get("head")
                moved = isinstance(head, str) and head != reviewed
    return moved


def _problems(read: Mapping) -> list[dict]:
    results = [r for r in read.get("results") or [] if isinstance(r, dict)]
    problems = [{"id": r.get("id", "?"), "status": "fail", "summary": r.get("summary", ""),
                 "reran": r.get("reran") is True} for r in results if r.get("status") == "fail"]
    if read.get("verdict") in ("failed", "dirty"):
        if read.get("clean") is not True:
            problems.append({"id": "?", "status": "dirty", "summary": DIRTY, "reran": False})
        elif read.get("verdict") == "dirty":
            problems.append({"id": "?", "status": "dirty", "summary": MOVED, "reran": False})
    return problems


def _findings(run: Path) -> list[dict] | None:
    """The blocking findings of the fix review that a narrowing took to `round` and no later review has
    graded: a continue's preflight and checks between them never hide the finding. None when there are none.

    `lint-narrowing` is a narrowing and `fix-lint` a review: the findings of a lint rise a `lint-narrowing` took to
    `round` and no later `fix-lint` or review has graded are the round's, each `{id: skipped-test-lint, status:
    finding, ...}` of the lint's own findings, keyed per file and input as a review finding is."""
    outstanding: str | None = None
    for event in _events(run):
        if event["event"] == "transition_taken" and event["step"] in NARROWINGS:
            outstanding = event["step"] if event["outcome"] == "findings" else None
        elif event["event"] == "outcome_graded" and event["step"] in (*REVIEWS, LINT):
            outstanding = None
    if outstanding is None:
        return None
    if outstanding == LINT_NARROWING:
        return _lint_findings(land_tally.latest_result(run, (LINT,)) or {})
    review = land_tally.latest_result(run, REVIEWS) or {}
    found = review.get("findings")
    return [{"id": "review", "status": "finding", "summary": f.get("summary", ""), "file": f.get("file", ""),
             "failing_input": f.get("failing_input", ""), "kind": f.get("kind", ""), "reran": False}
            for f in found if isinstance(f, dict) and f.get("severity") != "minor"] if isinstance(found, list) else []


def _lint_findings(lint: Mapping) -> list[dict]:
    found = lint.get("findings")
    return [{"id": LINT_ID, "status": "finding", "summary": f.get("summary", ""), "file": f.get("file", ""),
             "failing_input": f.get("failing_input", ""), "kind": f.get("kind", ""), "reran": False}
            for f in found if isinstance(f, dict)] if isinstance(found, list) else []


def _keys(results: Sequence, problems: Sequence) -> list[tuple[str, ...]]:
    """The failure keys of `problems`; the members of a failed id are read from its entry of `results`."""
    members = {r.get("id"): r.get("failed") for r in results if isinstance(r, dict) and r.get("status") == "fail"}
    keys: list[tuple[str, ...]] = []
    for problem in problems:
        if problem.get("status") == "fail":
            found = members.get(problem.get("id"))
            named = [m for m in found if isinstance(m, str) and m] if isinstance(found, list) else []
            keys += [(problem["id"], member) for member in named] or [(problem["id"],)]
        elif problem.get("status") == "finding":
            keys.append(("review", problem.get("file", ""), problem.get("failing_input", "")))
        elif problem.get("status") == "dirty":
            keys.append(("?", problem.get("summary", "")))
    return keys


def _addressed(runs: Sequence[Path]) -> list[list[tuple[str, ...]]]:
    """For each `fix` entered over the runs, in order, the keys of the `round` result graded just before it."""
    latest: list[tuple[str, ...]] = []
    addressed: list[list[tuple[str, ...]]] = []
    for run in runs:
        for event in _events(run):
            if event["event"] == "outcome_graded" and event["step"] == ROUND:
                read = land_tally.stored(run, ROUND, event["visit"])
                results, problems = read.get("results"), read.get("problems")
                latest = _keys(results if isinstance(results, list) else [],
                               [p for p in problems if isinstance(p, dict)] if isinstance(problems, list) else [])
            elif event["event"] == "step_entered" and event["step"] == FIX:
                addressed.append(latest)
            elif event["event"] == "transition_taken" and event["step"] == FIXED and event["outcome"] == "unrelated" and addressed:
                addressed[-1] = []  # a fix that called the failure unrelated addressed none, and still numbers its round
    return addressed


def _named(key: Sequence[str]) -> str:
    return f"{key[0]}: {key[1]}" if len(key) > 1 and key[1] and key[0] != "?" else key[0]


def _repeats(runs: Sequence[Path], current: Sequence[tuple[str, ...]]) -> tuple[list[list[str]], list[dict]]:
    """The keys of `current` an earlier fix addressed, and the `named` entries saying which round's fix did."""
    addressed = _addressed(runs)
    repeated: list[list[str]] = []
    named: list[dict] = []
    for key in current:
        earlier = next((number for number, keys in enumerate(addressed, 1) if key in keys), None)
        if earlier is not None and list(key) not in repeated:
            repeated.append(list(key))
            named.append({"finding": _named(key), "restates": f"round {earlier}"})
    return repeated, named


def _guards(worktree: str) -> list[dict]:
    root = Path(worktree)
    try:
        snapshot = verified_tree._resolved(root)
    except verified_tree.VerifiedTreeError as error:
        raise TallyError("contract_refused", str(error)) from None
    policy = verified_tree._policy(snapshot)
    conditions = policy["conditions"]
    ids = [i for i in policy["verification"]
           if isinstance(conditions.get(i), dict) and conditions[i].get("pre_commit") is True]
    commands = snapshot["bindings"]["commands"]
    return [{"id": i, "argv": commands[i]["argv"], "cwd": commands[i]["cwd"]}
            for i in ids or verified_tree._run_ids(policy)]


def answer(holder: str, worktree: str, root: Path | None = None, reviewed: bool = False) -> dict:
    """The round's `{verdict, head, clean, results, problems, start_head, guards, repeated, named}`; `reviewed` (the
    `round-reviewed` subcommand) also reads a fix review's outstanding findings."""
    runs = verify_runs(holder, root)
    window = _window(holder, root)
    read = _latest_reading(runs[-1])
    if read is None:
        raise TallyError("no_verification", "the current verify run has no verification result")
    guards = _guards(worktree)
    problems = _problems(read)
    results = read.get("results") if isinstance(read.get("results"), list) else []
    start = ""
    verdict = read.get("verdict")
    findings = _findings(runs[-1]) if reviewed else None
    repeated: list[list[str]] = []
    named: list[dict] = []
    if findings is not None:
        repeated, named = _repeats(window, _keys(results, findings))
        verdict = "review-spent" if repeated else "fix"
        problems += findings
    elif _unreviewed(runs[-1]):
        verdict = "verify"
    elif verdict == "passed":
        found = untested_start(runs)
        verdict, start = ("passed", "") if found is None or found == read.get("head") else ("retest", found)
    elif verdict not in ("failed", "dirty") or any(
            isinstance(r, dict) and r.get("status") == "fail" and r.get("no_slot") for r in results):
        verdict = "verify"
    else:
        repeated, named = _repeats(window, _keys(results, problems))
        verdict = "spent" if repeated else "fix"
    return {"verdict": verdict, "head": read.get("head", ""), "clean": read.get("clean"), "results": results,
            "digest": verified_tree.results_digest(results), "problems": problems, "start_head": start,
            "guards": guards, "repeated": repeated, "named": named}


def _reply(result: Mapping) -> dict | None:
    """The reply a step's stored result holds; a bound that fired stores `{"bound": ...}` and so no reply."""
    return dict(result) if result and "bound" not in result else None


def _fix_reply(run: Path) -> dict | None:
    """The latest `fix` reply of the run since its latest `round` result; None when that fix stored none."""
    reply: dict | None = None
    for event in _events(run):
        if event["event"] == "outcome_graded" and event["step"] == ROUND:
            reply = None
        elif event["event"] == "step_entered" and event["step"] == FIX:
            reply = None
        elif event["event"] == "outcome_graded" and event["step"] == FIX:
            reply = _reply(land_tally.stored(run, FIX, event["visit"]))
    return reply


def _justified(entry: object) -> bool:
    """Whether an `outside_diff` entry of a fix reply is a path or a `{file, why}` object, as the reply schema has it."""
    if isinstance(entry, str):
        return True
    return isinstance(entry, dict) and isinstance(entry.get("file"), str) and isinstance(entry.get("why"), str)


def _committed_since(root: Path, start_head: str) -> bool:
    """Whether the worktree's HEAD descends from `start_head`, differs from it and the tree is clean."""
    try:
        head = verified_tree._git(["rev-parse", "HEAD"], root)
        if head == start_head:
            return False
        verified_tree._git(["merge-base", "--is-ancestor", start_head, head], root)
        return not verified_tree._git(["status", "--porcelain", "--untracked-files=all"], root)
    except verified_tree.VerifiedTreeError:
        return False


def _mechanical(run: Path) -> bool:
    """Whether the run recorded the `mechanical-fix` switch on and its latest round holds no review finding."""
    if not mechanical_fix.switched_on(run):
        return False
    problems = (land_tally.latest_result(run, (ROUND,)) or {}).get("problems")
    return not (isinstance(problems, list) and any(isinstance(p, dict) and p.get("id") == "review" for p in problems))


def fix_range(worktree: str, start_head: str, holder: str | None = None, root: Path | None = None) -> dict:
    """The live head and the fix range `start_head`..HEAD; `unread` when git cannot read them.

    With `holder` it adds the fix reply's `notes` and `outside_diff`, and a fix that stored no reply is `read` as
    cut after committing when its commit is in the worktree, else `uncommitted`."""
    tree = Path(worktree)
    members: dict = {}
    mechanical = False
    if holder is not None:
        current = verify_runs(holder, root)[-1]
        mechanical = _mechanical(current)
        reply = _fix_reply(current)
        if reply is not None:
            outside = reply.get("outside_diff")
            members = {"notes": reply.get("notes") if isinstance(reply.get("notes"), str) else "",
                       "outside_diff": [p for p in outside if _justified(p)] if isinstance(outside, list) else []}
        elif _committed_since(tree, start_head):
            members = {"notes": CUT_NOTES, "outside_diff": []}
        else:
            return {"verdict": "uncommitted", "start_head": start_head, "commit": "", "whitespace_only": False,
                    "changed_paths": [], "notes": "", "outside_diff": [], "detail": UNCOMMITTED}
    commit = ""
    try:
        commit = verified_tree._git(["rev-parse", "HEAD"], tree)
        read = verified_tree.fix_range(tree, start_head, commit)
    except verified_tree.VerifiedTreeError as error:
        return {"verdict": "mechanical" if mechanical else "unread", "start_head": start_head, "commit": commit,
                "whitespace_only": False, "changed_paths": [], "detail": str(error), **members}
    return {"verdict": "mechanical" if mechanical else "read", "start_head": start_head, "commit": commit,
            "whitespace_only": read["whitespace_only"], "changed_paths": read["changed_paths"], **members}


def _retest_cut(run: Path) -> bool:
    """Whether the run's latest `retest` visit ended with no reply: its stored result is a fired bound's."""
    cut = False
    for event in _events(run):
        if event["event"] == "step_entered" and event["step"] == RETEST:
            cut = False
        elif event["event"] == "outcome_graded" and event["step"] == RETEST:
            cut = _reply(land_tally.stored(run, RETEST, event["visit"])) is None
    return cut


def _cut(worktree: Path, head: object) -> str | None:
    """`cut` or `committed` for a retest that stored no reply, by the worktree's HEAD against the round's `head`."""
    if not (isinstance(head, str) and head):
        return None
    try:
        live = verified_tree._git(["rev-parse", "HEAD"], worktree)
        clean = not verified_tree._git(["status", "--porcelain", "--untracked-files=all"], worktree)
    except verified_tree.VerifiedTreeError:
        return None
    if not clean:
        return None
    if live == head:
        return "cut"
    return "committed" if _committed_since(worktree, head) else None


def retested(holder: str, worktree: str, root: Path | None = None) -> dict:
    """`done`, `untested`, `dirty`, `cut` or `committed` for the latest retest against the latest round's head."""
    current = verify_runs(holder, root)[-1]
    reply = land_tally.latest_result(current, (RETEST,))
    latest = land_tally.latest_result(current, (ROUND,))
    head = latest.get("head") if isinstance(latest, dict) else None
    cut = _cut(Path(worktree), head) if _retest_cut(current) else None
    if cut is not None:
        return {"verdict": cut, "detail": CUT_RETEST}
    try:
        live = verified_tree._git(["rev-parse", "HEAD"], Path(worktree))
    except verified_tree.VerifiedTreeError:
        live = None
    if not (isinstance(reply, dict) and isinstance(head, str) and head and reply.get("status") == "done"
            and reply.get("start_head") == head and reply.get("commit") == head and live == head
            and _tested(reply)):
        return {"verdict": "untested", "detail": UNTESTED}
    try:
        changed = verified_tree._git(["status", "--porcelain", "--untracked-files=all"], Path(worktree))
    except verified_tree.VerifiedTreeError:
        changed = "?"
    if reply.get("clean") is not True or changed:
        return {"verdict": "dirty", "detail": RETEST_DIRTY}
    return {"verdict": "done", "detail": ""}


def _early_checks(holder: str, root: Path | None) -> dict | None:
    """The latest result of the early checks of the delivery's direct and outline-build runs; None when it has none."""
    for run in reversed(land_tally.delivery_runs(holder, root)):
        if land_tally._procedure(run) in EARLY_RUNS:
            found = land_tally.latest_result(run, EARLY_CHECKS)
            if found is not None:
                return found
    return None


def _unrelated_stopped(holder: str, root: Path | None) -> bool:
    """Whether the delivery's latest verify run that reached a stop (`WALKED_ON` aside) or done ended at `verify-unrelated`."""
    try:
        runs = verify_runs(holder, root)
    except TallyError:
        return False
    for run in reversed(runs):
        ended = [e for e in _events(run) if e["event"] == "run_done"
                 or (e["event"] == "stop_reached" and e["stop"] not in WALKED_ON)]  # as `unrelated_retry_due` reads
        if ended:
            return ended[-1]["event"] == "stop_reached" and ended[-1]["stop"] == VERIFY_UNRELATED
    return False


def early(holder: str, worktree: str, root: Path | None = None) -> dict:
    """`current`, `moved` or `none` for the delivery's early checks against the worktree's HEAD."""
    if _unrelated_stopped(holder, root):
        return {"verdict": NONE}  # a verify run that stopped `verify-unrelated` is retried on fresh checks (issue 2829)
    checks = _early_checks(holder, root)
    head, results = (checks or {}).get("head"), (checks or {}).get("results")
    verdicts = ("passed", "failed")
    if (checks is None or checks.get("verdict") not in verdicts or not isinstance(head, str)
            or not re.fullmatch(r"[0-9a-f]{40}", head) or not isinstance(results, list)):
        return {"verdict": NONE}
    tree = Path(worktree)
    digest = verified_tree.results_digest(results)
    try:
        live = verified_tree._git(["rev-parse", "HEAD"], tree)
        if live == head:
            last = verified_tree._read_last(tree)
            if (verified_tree._clean(tree) and last is not None and last["head"] == head
                    and verified_tree.results_digest(last["results"]) == digest):
                return {"verdict": CURRENT, "reading": checks["verdict"], "head": head, "clean": True,
                        "results": results, "tree": checks.get("tree", "")}
            return {"verdict": NONE}
    except verified_tree.VerifiedTreeError:
        return {"verdict": NONE}
    if checks["verdict"] == "passed" and _committed_since(tree, head):
        return {"verdict": MOVED_HEAD, "head": head, "commit": live, "digest": digest}
    return {"verdict": NONE}


def _reached_done(run: Path) -> bool:
    return any(event["event"] == "run_done" for event in _events(run))


def verified(holder: str, worktree: str, root: Path | None = None) -> dict:
    """`current`, `moved` or `none` for the delivery's latest verify run against the worktree's HEAD and status."""
    try:
        run = verify_runs(holder, root)[-1]
    except TallyError as error:
        if error.code == "no_verify_run":
            return {"verdict": NONE}
        raise
    read = _latest_reading(run) if _reached_done(run) else None
    head = (read or {}).get("head")
    if not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head):
        return {"verdict": NONE}
    tree = Path(worktree)
    try:
        live = verified_tree._git(["rev-parse", "HEAD"], tree)
        clean = not verified_tree._git(["status", "--porcelain", "--untracked-files=all"], tree)  # whatever git is set to show
    except verified_tree.VerifiedTreeError:
        return {"verdict": NONE}
    if live == head and clean:
        return {"verdict": CURRENT, "head": head}
    return {"verdict": MOVED_HEAD, "head": head, "commit": live}


def emit(value: Mapping) -> None:
    sys.stdout.write(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n")


def _failure(code: str, detail: str) -> int:
    emit({"verdict": "error", "error": code, "detail": detail})
    return 1


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        _failure("usage", message)
        raise SystemExit(1)


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="verify-rounds")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    for name, flags in (("round", ("holder", "worktree-path")), (ROUND_REVIEWED, ("holder", "worktree-path")),
                        ("fix-range", ("worktree-path", "head")),
                        (RETESTED, ("holder", "worktree-path")), (EARLY, ("holder", "worktree-path")),
                        (VERIFIED, ("holder", "worktree-path"))):
        command = commands.add_parser(name)
        for flag in flags:
            command.add_argument(f"--{flag}", required=True)
        if name == "fix-range":
            command.add_argument("--holder")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(sys.argv[1:] if argv is None else argv)
    try:
        if args.command == "fix-range":
            emit(fix_range(args.worktree_path, args.head, args.holder))
        elif args.command in ("round", ROUND_REVIEWED):
            emit(answer(args.holder, args.worktree_path, reviewed=args.command == ROUND_REVIEWED))
        elif args.command == EARLY:
            emit(early(args.holder, args.worktree_path))
        elif args.command == VERIFIED:
            emit(verified(args.holder, args.worktree_path))
        else:
            emit(retested(args.holder, args.worktree_path))
    except TallyError as error:
        return _failure(error.code, error.detail)
    return 0


if __name__ == "__main__":
    sys.exit(main())
