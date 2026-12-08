"""`land_tally`: what a delivery's landing counted, read back from its engine ledger; nothing here writes.

`landing` imports this module and no `engine_*.py` module does, so it is outside the engine package's line cap.
A procedure cannot hold a count a visit bound cannot hold (a count a continue or a release resets, a wait budget,
a count that spans attempts), so each is read here from the ledger, as `deliver-standard.js` held it in memory.

The delivery's runs: the root run is `<runs root>/<the text after the last "/" of the holder>`; its runs are
the root, then every run its `call` events name, each followed by its own descendants, in `call` event order.
The attempt runs are those whose procedure is `ATTEMPT`; the counting runs are those whose procedure is in
`COUNTING` (a look run or a land attempt); the current run is the last counting run.

Rules, each with the program line it ports:

- `held(trans)`: an outcome in `HOLDS` takes the lock, one in `FREES` frees it.
- `pending_spent(trans)` (`deliver-standard.js:3609`, 3712): a pending read of a `CHECK_STEPS` step counts as a
  wait while the lock is held (never reset) and as a read before it otherwise (reset by any other outcome of a
  `CHECK_STEPS` step before the lock). Spent when the counter the last such pending incremented is
  `PENDING_WAITS` or more; none at all is not spent.
- `look_pending_spent(trans)`: a look run counts every pending read of a `CHECK_STEPS` step, whether the branch
  was up to date or behind (a read that found it behind is counted before it syncs), and never resets: a red read,
  a fix or a sync between them resets nothing. Spent at `PENDING_WAITS` or more.
- `stale_eligible(trans)` (`deliver-standard.js:3612-3619`): only the poll after a rerun of the failed jobs may
  answer stale: the last `RERUN_FROM` rerun answered `unchanged` or `silent`, no `STALE` follows it, every
  `CHECK_STEPS` poll after it but the last is pending and the last is red. The `(UNRELATED, "rerun-done")` transition (the
  delivery's own rerun of the failed runs, issue 2166) is a rerun marker like `ci-fixed` `unchanged`/`silent`. A green `GATE` read that the
  `REQUIRED` read follows is the first half of that one poll, so it is not a poll of its own.
- `ci_rerun_visits(holder)`, `rerun_set(holder)`, `reruns_before_set(holder)` and `rerun_done(holder)` (issue 2166): the record
  of the delivery's own rerun of a red head's failed runs, read across the counting runs in ledger order. `ci_rerun_visits`
  is the graded outcome of every entered `CI_RERUN` visit (`""` for one never graded: the rerun may have started), `rerun_set`
  the stored result of the first `UNRELATED` visit graded `rerun` (the head, the runs, the members and the touched paths of
  the set; None when none), `reruns_before_set` the `CI_RERUN` visits before that visit (all of them with no set) and
  `rerun_done` whether an `UNRELATED` visit graded `rerun-done`. The rerun is never invalidated within a delivery.
- `lock_answers(run_dir)`: each graded visit of a `LOCK_WAIT_STEPS` step in order; a `contended` one adds its
  stored `lock` answer to the open run of waits, a `held` one closes the run.
- `lock_budget(runs)` (`deliver-standard.js:3048-3059`): the waited seconds of every answer of every run (at
  least `LAND_WAIT_CALL_S` each) plus one more call fit `LAND_WAIT_MAX_S`, and in the last run the answers that
  ended neither first in line nor in a better place than the one before number `LAND_WAIT_RETRIES` or fewer.
- `locked_shas(run_dir)`: the `lock.lock_sha` of every result graded in `HOLDS`: the shas this landing held.
- `held_shas(holder)`: the union of `locked_shas` over every attempt run of the delivery: a continue after a stop
  that left the lock makes a new attempt that took none, and a release must still free the earlier one's.
- `selection_rules(holder)`: the `rules` of the touched-tests selection the latest stored result across the
  delivery's runs carries in one of its `results` entries (the verification's check results), or None.
- `forced_waits(holder)`: for each `fresh` result graded `forced`, or `merge-state` result graded `behind` (the merge
  refused by the up-to-date rule after a fresh read that let it through), across the delivery's attempt runs, the first
  `CHECK_STEPS` result graded `green` stored after it, as `{rule, minutes, since, until}` (`since` and `until` the
  two `result_stored` times, `minutes` their gap to one decimal); a forced result with no green after it is not paired,
  nor is a green naming the head the last `expect` result named then (a sync that stopped before its push).
- `main_waits(run_dir)` and `main_budget(run_dir)` (issue 1999): the `main-wait` visits of one land attempt that answered
  `again`, and whether another poll of a red `main` fits `MAIN_WAITS`. A new attempt counts from zero.
- `main_moves(run_dir)` (issue 2219): the `(merge-of, moved)` transitions of one land attempt, the times the integration
  branch moved past a merge of it during this landing; `MAIN_MOVES` of them are the most a landing syncs again for. A new
  attempt counts from zero.
- `first_since(holder)` (issue 1999, ADR-claims-013): the `since` of the first stored result of a `LOCK_WAIT_STEPS`
  step, across the delivery's attempt runs in order, whose `lock` answer carries an integer one: the place the delivery
  first took in the land lock's queue, which a later attempt or a continue keeps. A landing that frees the lock to sync
  (`landing free --keep-place`) asks for its place back at it. None when no answer carries one.
- `minutes_waited(holder)`: `gate_minutes` and `lock_minutes`, the time of every visit of a `CHECK_STEPS` step and of a
  `LOCK_WAIT_STEPS` step across the delivery's attempt runs, each from the visit's `step_entered` to its `transition_taken`,
  in minutes to one decimal (`landing forced-wait` reports them for each landing).
- `synced_head(holder)`: the head the delivery's landing itself made and, where it holds a commit, a review passed,
  across its counting runs (the latest first): the `head` of a `merge-of` result graded `clean` (a merge commit with no
  commit of its own on it), or of an `expect` result graded `clean` that the graded step before it in its run led
  to: a `merge-of` that was `clean`, or a `merge-review` or `merge-rereview` that passed (a sync fix or merge fix tree
  the review passed) or a `ci-review` that passed (a check fix the review passed). A fix no review passed is no such
  `expect`'s predecessor. `landing prepare --holder` answers `synced` for a clean worktree on that head when
  `unreviewed(holder)` is false; the gate's required checks on that head are its verification. None when there is none.
- `merge_reviews(holder)` (issues 2389 and 2368): the delivery's one record of its merges of the integration branch, as
  `Reviews(refused, accepted, made, blockers)`, read in one walk over `delivery_runs` with every result read by `result`, which
  raises `ledger_unreadable` for a missing, unreadable or non-object document (`stored` stays lenient for its other callers).
  A read is a `merge-of` of a run whose procedure is in `READS` graded in its outcomes (`review` for a land attempt and a look
  run, `review`, `moved` or `clean` for a main-merge run): the pair `(merge_commit, head)`. A settle (`SETTLES`: a merge review
  or re-review `pass`, or a main-merge run's `held` answering `kept`; its stored result must read and carry that verdict, else
  `ledger_unreadable`) settles only the open read of its own run, and accepts
  `(merge_commit, end)`, `end` the read's head or, when a `merge-fixed` `committed` came between, the `merge-fix` commit. A read
  no settle of its own run followed is refused, and no other run removes that refusal. `made` is the merge commit each sync
  operation of the run recorded when it made it (`MADE`: the `head` of a `merged` answer, the `synced` member of a prove or the
  outline lanes, the `merge` member of a landing sync agent's reply, a `Reported` entry that `main_merge` credits only when the
  merge carries the sign the agent's own merge wrote, `SYNC_SIGN`), `blockers` the `tip` of every `BLOCKER_TIPS` result; a
  `merge-of` is in neither, as it reads history that may hold a merge made outside the run. A carried child with fewer events
  than the `seen` its continue recorded is `ledger_short`. `unpassed_merges(holder)` is the `refused` of it. The record also
  carries `base` (the `base_sha` of the earliest graded `made`, `adopted` or `dirty` `worktree` result of a `setup` run: `""`
  when that result names none, None when there is none; a value that is neither is `ledger_unreadable`), `forwarded` (the
  `forwarded` head of each `several` or `error` `lanes` result of an `outline-build` run that names one, a fast-forward of
  the branch's own base, in walk order: a lane that fails to be made after the fast-forward reports it with its error), `fixes` (the `(first merge, fix commit, read head)` of each accepted range that ends at a merge fix) and `tasks` (the `(start head, commit)` of each commit a session of the run made, written when the run made it: the `commit` a `TASKS` step reported with its `start_head`, and the `saved` commit of a session the engine cut; the slice merges of `outline-build`'s `merge` step are `made` through their `merges` member).
  `held_refusal(holder, git, target)` is the first refused merge that `target` holds (`git` runs one git command and answers
  its exit status and text): a merge missing from the object store is held by nothing, and any exit other than 0 or 1 of the
  ancestry check is `git_failed`. `merge_commit` or `head` missing from a read is `ledger_unreadable`. `issue-setup
  integration-sync`, `landing prepare` and `landing head` refuse a head that holds one.
- `answer_read(holder)`: whether the owner answer standing on the delivery's root run was read by a step (true when
  none stands), as `engine_rounds.unread_standing` reads it.
- `answer_apply_pending(holder)`: whether a build's `answer-apply` step was entered and no transition left it since (a
  session cut before it finished); `landing answer-place` then places the answer as unread, over the edits it left.
- `recorded(holder, steps)`: the stored result of the latest graded visit among `steps` in the last counting run
  that has one, which is what a re-entered look reads of the earlier ones (`LOOK_READS`, `OPENED`, and `PLACED`, the
  answer fix's placement whose `base` a pending review must cover).
- `review_fallback(holder)`: the `fallback` member of the newest `INDEPENDENT_STEPS` result across the delivery's
  runs when it names a reason, else None; a later result without one clears an earlier fallback.
- Per-delivery counts (`entered` over `counting`): one red-check fix and one sync-review fix a delivery, whether it
  was entered in a look run or a land attempt.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

from agent_tools.canonical import parse_rfc3339_utc
from agent_tools.delivery import engine_ledger

ATTEMPT = "land-attempt"
LOOK = "look"
COUNTING = (ATTEMPT, LOOK)
GATE = "gate"
REQUIRED = "required"
CHECK_STEPS = (GATE, "retake", "policy", REQUIRED)
LOCK_WAIT_STEPS = ("lock", "relock")
CI_FIX = "ci-fix"
ANSWER_FIX = "answer-fix"
ANSWER_APPLY = "answer-apply"
FIX_REPLIES = (CI_FIX, ANSWER_FIX)
SYNC_FIX = "merge-fix"
MERGE_OF = "merge-of"
EXPECT = "expect"
# The `(step, outcome)` of a graded step that leads straight to an `expect` of a head the landing itself made and a review
# passed (or no commit of its own is on): `synced_head` takes that `expect`'s head.
SYNCED_BY = frozenset({(MERGE_OF, "clean"), ("merge-review", "pass"), ("merge-rereview", "pass"),
                       ("ci-review", "pass")})
MAIN_MERGE = "main-merge"  # issue 2368: the child run that resolves a conflict with main and reviews the merge
SHA = re.compile(r"[0-9a-f]{40}")
# The merge-review record (`merge_reviews`, D6, D21): per procedure, the `merge-of` outcomes that read a merge for review and
# the `(step, outcome)` pairs that settle the read of their own run. A land attempt's or look run's `moved` and `clean` reads
# are no read: they credit nothing. A main-merge run's `held` gate settles what its one-sided check let through.
_MERGE_PASSES = frozenset({("merge-review", "pass"), ("merge-rereview", "pass")})
READS: Mapping[str, frozenset[str]] = {ATTEMPT: frozenset({"review"}), LOOK: frozenset({"review"}),
                                       MAIN_MERGE: frozenset({"review", "moved", "clean"})}
SETTLES: Mapping[str, frozenset[tuple[str, str]]] = {ATTEMPT: _MERGE_PASSES, LOOK: _MERGE_PASSES,
                                                     MAIN_MERGE: frozenset({("held", "kept")})}
# `(procedure, step)` -> (the outcomes, or None for any, and the result member that names the merge commit the operation made)
# for each step that merges the integration branch (or a blocker's tip) for the run: D16, D20. The merge-of steps are not
# here: they read current history, which may hold a merge made outside the run.
_STACK_SYNCS = {"default": ("stack-sync-plan", "stack-sync-route", "stack-sync-verify"),
                "deliver": ("stack-sync-build", "stack-sync-verify"), "outline": ("stack-sync-build", "stack-sync-verify")}
_REPROVES = ("prove", "lite-reprove", "escalated-reprove", "full-reprove")
MADE: Mapping[tuple[str, str], tuple[frozenset[str] | None, str]] = {
    **{(procedure, step): (frozenset({"merged"}), "head") for procedure, syncs in _STACK_SYNCS.items()
       for step in ("continue-sync", "land-gate", *syncs)},
    **{("restack", step): (frozenset({"merged"}), "head") for step in ("sync", "resynced")},
    **{(procedure, step): (None, "synced") for procedure in ("direct", "outline-build") for step in _REPROVES},
    ("outline-build", "lanes"): (frozenset({"several"}), "synced"),
    ("outline-build", "merge"): (frozenset({"merged", "conflict"}), "merges"),
    **{(procedure, step): (frozenset({"done"}), "merge") for procedure, steps in (
        (ATTEMPT, ("resync", "lock-sync", "remerge", "presync")), (LOOK, ("presync",))) for step in steps}}
# The `setup` run's step whose result names the delivery's base (`base_sha`), and the outcomes that carry one.
SETUP = "setup"
WORKTREE = "worktree"
BASED = frozenset({"made", "adopted", "dirty"})
# The commits the run's own sessions made (issue 2415): `procedure` -> the agent steps whose result names `start_head` and `commit`
# (the first-parent commits between them that are no merge are the run's), and the outcomes of a session the engine cut, whose
# result names the `saved` commit the engine made of its loose work.
TASKS: Mapping[str, frozenset[str]] = {
    "direct": frozenset({"implement", "answer-apply", "prove-answer", "lite-fix", "escalated-fix", "full-fix"}),
    "outline-build": frozenset({"answer-apply", "prove-answer", "prove-fix", "lite-fix", "escalated-fix", "full-fix"}),
    "outline-slice": frozenset({"build"}), "verify": frozenset({"fix"}), MAIN_MERGE: frozenset({"merge-fix"}),
    ATTEMPT: frozenset({"ci-fix", SYNC_FIX}), LOOK: frozenset({"answer-fix", "owner-fix", "ci-fix", SYNC_FIX})}
CUT = frozenset({"out-of-bounds", "no-reply"})
# `(procedure, step)` -> the outcomes whose result's `forwarded` member is the head the step fast-forwarded the branch to.
FORWARDS: Mapping[tuple[str, str], frozenset[str]] = {("outline-build", "lanes"): frozenset({"several", "error"})}
# Every `(procedure, step)` whose command is `issue-setup stack-sync` or `stack-landed`: its result's `tip` is a blocker tip.
BLOCKER_TIPS: frozenset[tuple[str, str]] = frozenset(
    [(procedure, step) for procedure, syncs in _STACK_SYNCS.items() for step in ("land-gate", *syncs)]
    + [("restack", "sync"), ("restack", "resynced")])
RERUN_FROM = "ci-fixed"
UNRELATED = "unrelated"
CI_RERUN = "ci-rerun"
# The `(step, outcome)` transitions after which only the next poll may answer stale: a rerun of the failed jobs.
RERUN_MARKS = frozenset({(RERUN_FROM, "unchanged"), (RERUN_FROM, "silent"), (UNRELATED, "rerun-done")})
# The look run's steps whose stored result `recorded` reads back: the look read, and the pull request opened.
LOOK_READS = ("answer", "reread", "recheck")
OPENED = ("opened",)
PLACED = ("answer-placed",)
VERIFY = "verify"
INDEPENDENT_STEPS = ("lite-independent", "full-independent")
# `unreviewed`: the `(procedure, step, outcome)` of a transition that can leave a local commit no review has passed,
# and of one a review pass settles. A look run and a land attempt share step names. A fix step that stops `untested`,
# `not-done` or `silent` (a fix agent that returned `blocked` grades as one of them) may have committed before it
# stopped, so it raises the flag as a `committed` one does; `unchanged` and `refused` made no commit. The look run's
# answer fix (`answer-fixed`) is one of them; only its `answer-graded` `clear` settles it, as a raw `answer-review`
# pass is graded again by `answer-graded` before the look run takes the commit. An answer fix whose check failed
# (`error`, `refused`) or never ran (`exhausted`) may still have committed, so it raises the flag too: only its
# `unchanged` does not.
FIX_STOPS = ("committed", "untested", "not-done", "silent")
COMMITS = frozenset([(proc, "merge-of", "review") for proc in COUNTING]
                    + [(proc, step, outcome) for proc in COUNTING
                       for step in ("ci-fixed", "owner-fixed", "merge-fixed", "answer-fixed")
                       for outcome in FIX_STOPS]
                    + [(proc, "answer-fixed", outcome) for proc in COUNTING
                       for outcome in ("error", "refused", "exhausted")])
REVIEWED = frozenset((proc, step, outcome) for proc in COUNTING
                     for step, outcome in (("ci-review", "pass"), ("owner-graded", "clear"),
                                           ("answer-graded", "clear"),
                                           ("merge-review", "pass"), ("merge-rereview", "pass")))
# a `moved` merge-of may leave a resolved conflict no review passed (a flag of its own); a `clean` one grades every
# merge since the published head, so it settles that flag and no other, and a review pass settles the merge it covers
MOVES = frozenset((proc, "merge-of", "moved") for proc in COUNTING)
MOVES_SETTLED = REVIEWED | frozenset((proc, "merge-of", "clean") for proc in COUNTING)
VERIFY_COMMITS = frozenset((VERIFY, "fixed", outcome) for outcome in ("done", "unrelated"))
VERIFY_REVIEWED = frozenset({(VERIFY, "round", "passed"), (VERIFY, "retested", "done")})
STALE = "stale"
COUNTED_STEPS = (ATTEMPT, *CHECK_STEPS, *LOCK_WAIT_STEPS, CI_FIX, SYNC_FIX, RERUN_FROM, STALE)
HOLDS = ("held", "retaken")
FREES = ("released", "contended")
PENDING_WAITS = 3
MAIN = "main-wait"
MAIN_WAITS = 20  # issue 1999: a landing waits at most this many polls of a red `main` before it stops `main-red`
MOVED = "moved"
MAIN_MOVES = 3  # issue 2219: a landing syncs again at most this many times for a main that moved past its merge
LAND_WAIT_RETRIES = 3
LAND_WAIT_MAX_S = 6 * 3600
LAND_WAIT_CALL_S = 3000


class TallyError(Exception):
    """A ledger that cannot be counted: `code` is `no_run`, `no_attempt` or `ledger_unreadable`."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def _events(run_dir: Path) -> list[dict]:
    try:
        return engine_ledger.replay(Path(run_dir) / "events.jsonl")
    except engine_ledger.LedgerError as error:
        raise TallyError("ledger_unreadable", str(error)) from None


def _descendants(root: Path, run_dir: Path, seen: set[str]) -> list[Path]:
    found = [run_dir]
    seen.add(run_dir.name)
    for event in _events(run_dir):
        if event["event"] == "call" and event["child"] not in seen:
            found.extend(_descendants(root, root / event["child"], seen))
    return found


def delivery_runs(holder: str, root: Path | None = None) -> list[Path]:
    """The delivery's root run, then every run it called and their descendants, in `call` event order."""
    base = engine_ledger.runs_root() if root is None else Path(root)
    run_dir = base / holder.rsplit("/", 1)[-1]
    if not (run_dir / "run.json").is_file():
        raise TallyError("no_run", f"no run {run_dir.name} under the runs root")
    return _descendants(base, run_dir, set())


def _procedure(run_dir: Path) -> str:
    try:
        return engine_ledger.read_run(run_dir)["procedure"]
    except engine_ledger.LedgerError as error:
        raise TallyError("ledger_unreadable", str(error)) from None


def attempts(holder: str, root: Path | None = None) -> list[Path]:
    """The delivery's `ATTEMPT` runs, in `delivery_runs` order."""
    return [run for run in delivery_runs(holder, root) if _procedure(run) == ATTEMPT]


def counting(holder: str, root: Path | None = None) -> list[Path]:
    """The delivery's `COUNTING` runs (look runs and land attempts), in `delivery_runs` order."""
    return [run for run in delivery_runs(holder, root) if _procedure(run) in COUNTING]


def looked(holder: str, root: Path | None = None) -> bool:
    """Whether the delivery has a `LOOK` run, which makes it a marked delivery."""
    return any(_procedure(run) == LOOK for run in delivery_runs(holder, root))


def current(holder: str, root: Path | None = None) -> Path:
    """The last look or attempt run of the delivery, whichever it entered last."""
    found = counting(holder, root)
    if not found:
        raise TallyError("no_attempt", f"the delivery has no {LOOK} run and no {ATTEMPT} run")
    return found[-1]


def answer_read(holder: str, root: Path | None = None) -> bool:
    """Whether the delivery's standing owner answer was read by a step: true when none stands or a step entered with
    `answered` since it, false while it stands unread (`engine_rounds.unread_standing`)."""
    from agent_tools.delivery import engine_rounds  # local: no import cycle can form
    return engine_rounds.unread_standing(delivery_runs(holder, root)[0]) is None


def transitions(run_dir: Path) -> list[tuple[str, str]]:
    """`(step, outcome)` of every transition the run took, in ledger order."""
    return [(event["step"], event["outcome"]) for event in _events(run_dir)
            if event["event"] == "transition_taken"]


def held(trans: Sequence[tuple[str, str]]) -> bool:
    """Whether the transitions leave the land lock held."""
    holding = False
    for _, outcome in trans:
        if outcome in HOLDS:
            holding = True
        elif outcome in FREES:
            holding = False
    return holding


def pending_spent(trans: Sequence[tuple[str, str]]) -> bool:
    """Whether the last pending read of a check step used up its `PENDING_WAITS`."""
    waits = pends = 0
    spent = False
    holding = False
    for step, outcome in trans:
        if step in CHECK_STEPS:
            if outcome == "pending":
                if holding:
                    waits += 1
                    spent = waits >= PENDING_WAITS
                else:
                    pends += 1
                    spent = pends >= PENDING_WAITS
            elif not holding:
                pends = 0
        if outcome in HOLDS:
            holding = True
        elif outcome in FREES:
            holding = False
    return spent


def look_pending_spent(trans: Sequence[tuple[str, str]]) -> bool:
    """Whether a look run read its checks pending `PENDING_WAITS` times; no outcome resets the count."""
    return sum(1 for step, outcome in trans if step in CHECK_STEPS and outcome == "pending") >= PENDING_WAITS


def stale_eligible(trans: Sequence[tuple[str, str]]) -> bool:
    """Whether the read now is the first poll after a rerun, and it is red."""
    reruns = [index for index, (step, outcome) in enumerate(trans)
              if (step, outcome) in RERUN_MARKS]
    if not reruns:
        return False
    after = trans[reruns[-1] + 1:]
    if any(step == STALE for step, _ in after):
        return False
    reads = [(step, outcome) for step, outcome in after if step in CHECK_STEPS]
    polls = [outcome for at, (step, outcome) in enumerate(reads)
             if not (step == GATE and outcome == "green" and at + 1 < len(reads) and reads[at + 1][0] == REQUIRED)]
    return bool(polls) and polls[-1] == "red" and all(outcome == "pending" for outcome in polls[:-1])


def entered(runs: Sequence[Path], step: str) -> int:
    """The `step_entered` events of `step` over the runs."""
    return sum(1 for run in runs for event in _events(run)
               if event["event"] == "step_entered" and event["step"] == step)


def stored(run_dir: Path, step: str, visit: int) -> dict:
    path = Path(run_dir) / "results" / f"{step}.{visit}.json"
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise TallyError("ledger_unreadable", f"cannot read {path.name}: {error}") from None
    return loaded if isinstance(loaded, dict) else {}


def _graded(run_dir: Path) -> list[tuple[str, int, str]]:
    return [(event["step"], event["visit"], event["outcome"]) for event in _events(run_dir)
            if event["event"] == "outcome_graded"]


def _trail(holder: str, root: Path | None) -> list[tuple[str, str, Path, int]]:
    """`(step, graded outcome or "", run, visit)` of every entered `UNRELATED` and `CI_RERUN` visit of the delivery's
    counting runs, in ledger order."""
    found: list[tuple[str, str, Path, int]] = []
    for run in counting(holder, root):
        graded = {(step, visit): outcome for step, visit, outcome in _graded(run)}
        found.extend((event["step"], graded.get((event["step"], event["visit"]), ""), run, event["visit"])
                     for event in _events(run)
                     if event["event"] == "step_entered" and event["step"] in (UNRELATED, CI_RERUN))
    return found


def ci_rerun_visits(holder: str, root: Path | None = None) -> list[str]:
    """The graded outcome of every `CI_RERUN` visit of the delivery's counting runs, in order (`""` when never graded)."""
    return [outcome for step, outcome, _, _ in _trail(holder, root) if step == CI_RERUN]


def rerun_set(holder: str, root: Path | None = None) -> dict | None:
    """The stored result of the delivery's first `UNRELATED` visit graded `rerun`, else None."""
    for step, outcome, run, visit in _trail(holder, root):
        if step == UNRELATED and outcome == "rerun":
            return stored(run, step, visit)
    return None


def reruns_before_set(holder: str, root: Path | None = None) -> int:
    """The `CI_RERUN` visits before the first `UNRELATED` visit graded `rerun` (all of them when there is none)."""
    count = 0
    for step, outcome, _, _ in _trail(holder, root):
        if step == UNRELATED and outcome == "rerun":
            break
        count += step == CI_RERUN
    return count


def rerun_done(holder: str, root: Path | None = None) -> bool:
    """Whether an `UNRELATED` visit of the delivery graded `rerun-done`."""
    return any(step == UNRELATED and outcome == "rerun-done" for step, outcome, _, _ in _trail(holder, root))


def lock_answers(run_dir: Path) -> list[list[dict]]:
    """The contended lock answers of the run, in runs of waits each ended by a hold; the last is current."""
    runs: list[list[dict]] = [[]]
    for step, visit, outcome in _graded(run_dir):
        if step not in LOCK_WAIT_STEPS:
            continue
        if outcome == "contended":
            lock = stored(run_dir, step, visit).get("lock")
            runs[-1].append(lock if isinstance(lock, dict) else {})
        elif outcome == "held" and runs[-1]:
            runs.append([])
    return runs


def _waited(lock: Mapping) -> int:
    waited = lock.get("waited_s")
    return waited if isinstance(waited, int) and not isinstance(waited, bool) and waited >= 0 else 0


def _position(lock: Mapping) -> int | None:
    position = lock.get("position")
    return position if (isinstance(position, int) and not isinstance(position, bool)
                        and position >= 1) else None


def main_waits(run_dir: Path) -> int:
    """The polls of a red `main` the attempt `run_dir` has waited: its `main-wait` visits answered `again`. A new attempt
    counts from zero."""
    return sum(1 for step, outcome in transitions(run_dir) if step == MAIN and outcome == "again")


def main_budget(run_dir: Path) -> bool:
    """Whether another poll of a red `main` fits the attempt's `MAIN_WAITS` (issue 1999)."""
    return main_waits(run_dir) < MAIN_WAITS


def main_moves(run_dir: Path) -> int:
    """The times the integration branch moved past the attempt `run_dir`'s merge of it: its `merge-of` visits answered
    `moved`. A new attempt counts from zero."""
    return sum(1 for step, outcome in transitions(run_dir) if (step, outcome) == (MERGE_OF, MOVED))


def lock_budget(runs: Sequence[Sequence[Mapping]]) -> bool:
    """Whether another lock wait fits the budget (`waitBudget` of the program)."""
    total = sum(max(_waited(lock), LAND_WAIT_CALL_S) for run in runs for lock in run if lock)
    spent = 0
    place: int | None = None
    for lock in runs[-1] if runs else ():
        at = _position(lock)
        if not (at == 1 or (at is not None and place is not None and at < place)):
            spent += 1
        place = at
    return spent <= LAND_WAIT_RETRIES and total + LAND_WAIT_CALL_S <= LAND_WAIT_MAX_S


def locked_shas(run_dir: Path) -> set[str]:
    """The `lock.lock_sha` of every result of the run graded in `HOLDS`."""
    shas: set[str] = set()
    for step, visit, outcome in _graded(run_dir):
        if outcome in HOLDS:
            lock = stored(run_dir, step, visit).get("lock")
            sha = lock.get("lock_sha") if isinstance(lock, dict) else None
            if isinstance(sha, str):
                shas.add(sha)
    return shas


def held_shas(holder: str, root: Path | None = None) -> set[str]:
    """The union of `locked_shas` over every attempt run of the delivery (a release frees any of them)."""
    return {sha for run in attempts(holder, root) for sha in locked_shas(run)}


def unreviewed(holder: str, root: Path | None = None) -> bool:
    """Whether a run may have left a local commit that no review passed and no push published.

    A `COMMITS` outcome raises its kind's flag and a `REVIEWED` one lowers it; a check or merge fix, a verify fix and
    a merge main moved past (`MOVES`, settled by `MOVES_SETTLED`) are three kinds, so a passing verify never clears a
    CI fix its review rejected, nor a clean re-sync a fix no review has passed."""
    flags: dict[str, bool] = {"review": False, "verify": False, "move": False}
    for run in delivery_runs(holder, root):
        procedure = _procedure(run)
        for step, outcome in transitions(run):
            for kind, table in (("review", COMMITS), ("verify", VERIFY_COMMITS), ("move", MOVES)):
                if (procedure, step, outcome) in table:
                    flags[kind] = True
            for kind, table in (("review", REVIEWED), ("verify", VERIFY_REVIEWED), ("move", MOVES_SETTLED)):
                if (procedure, step, outcome) in table:
                    flags[kind] = False
    return any(flags.values())


def answer_unreviewed(holder: str, root: Path | None = None) -> bool:
    """Whether the look run's answer fix may have left a commit its `answer-graded` `clear` has not passed: the answer
    fix's own flag of `unreviewed`, which a check or merge fix, a verify fix and a merge main moved past never raise
    (the placement base of an answer fix does not cover them). An answer fix entered again while an earlier one never
    reached its `answer-fixed` check (a run cut after the fixer started) raises it too, and an `unchanged` check does
    not lower it: the earlier fixer may have committed. It does when the placement the fix ran over has its `base` at
    its `head`, as the range then holds no answer commit."""
    return _answer_state(holder, root)[0]


def answer_fix_pending(holder: str, root: Path | None = None) -> bool:
    """Whether an answer fix started (its `answer-fix` step was entered) and no `answer-fixed` check took a transition
    since: a run cut there may have left a commit the check never judged, and the check is still owed."""
    return _answer_state(holder, root)[1]


def answer_apply_pending(holder: str, root: Path | None = None) -> bool:
    """Whether a build's `answer-apply` session was entered and no transition left that step since: a run cut there (or
    rewound by its preflight) never made the change the owner's answer asks for, though the session's process read it."""
    pending = False
    for run in delivery_runs(holder, root):
        for event in _events(run):
            if event.get("step") != ANSWER_APPLY:
                continue
            if event["event"] == "step_entered":
                pending = True
            elif event["event"] == "transition_taken":
                pending = False
    return pending


def _answer_state(holder: str, root: Path | None) -> tuple[bool, bool]:
    """`(answer_unreviewed, answer_fix_pending)`, read from the delivery's events in order."""
    flag = pending = empty = False
    for run in delivery_runs(holder, root):
        procedure = _procedure(run)
        for event in _events(run):
            step, kind = event.get("step"), event["event"]
            if kind == "outcome_graded" and step in PLACED:
                placed = stored(run, step, event["visit"])
                empty = isinstance(placed.get("base"), str) and bool(placed["base"]) and placed["base"] == placed.get("head")
            elif kind == "step_entered" and step == "answer-fix":
                flag, pending = flag or pending, True
            elif kind == "transition_taken" and step == "answer-fixed":
                flag = flag or (procedure, step, event["outcome"]) in COMMITS
                if event["outcome"] == "unchanged" and empty:
                    flag = False  # the placement's base is its head: the range holds no answer commit, cut fix or not
                pending = False
            elif step == "answer-graded" and kind == "transition_taken" and (procedure, step, event["outcome"]) in REVIEWED:
                flag = False
    return flag, pending


def moved_commit(holder: str, root: Path | None = None) -> str | None:
    """The `commit` of the latest `answer-fixed` result while the look's last `relooked` stopped `moved` and no later
    `looked` passed: the commit its review covered, which a re-entry's `looked` must still find at the worktree's
    `HEAD`; else None."""
    commit = covered = None
    for run in counting(holder, root):
        for step, visit, outcome in _graded(run):
            if step == "answer-fixed":
                commit = stored(run, step, visit).get("commit")
            elif step == "relooked":
                covered = commit if outcome == "moved" else None
            elif step == "looked" and outcome != "moved":
                covered = None
    return covered if isinstance(covered, str) and covered else None


def synced_head(holder: str, root: Path | None = None) -> str | None:
    """The latest head the delivery's landing made that a review passed or that holds no commit of its own; None when
    there is none (see the module docstring)."""
    for run in reversed(counting(holder, root)):
        graded = _graded(run)
        for at in range(len(graded) - 1, -1, -1):
            step, visit, outcome = graded[at]
            led = at > 0 and (graded[at - 1][0], graded[at - 1][2]) in SYNCED_BY
            if (step, outcome) == (MERGE_OF, "clean") or ((step, outcome) == (EXPECT, "clean") and led):
                head = stored(run, step, visit).get("head")
                if isinstance(head, str) and head:
                    return head
    return None


def result(run_dir: Path, step: str, visit: int) -> dict:
    """The stored result of a graded visit, read strictly: a ledger never records a graded step with no result document
    (`engine_ledger` writes the file before the event), so a missing file, an unreadable one and a document that is not an
    object are each `ledger_unreadable`. `stored` reads leniently for its other callers."""
    path = Path(run_dir) / "results" / f"{step}.{visit}.json"
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise TallyError("ledger_unreadable", f"cannot read {path.name} of {Path(run_dir).name}: {error}") from None
    if not isinstance(loaded, dict):
        raise TallyError("ledger_unreadable", f"{path.name} of {Path(run_dir).name} is not an object")
    return loaded


class Reviews(NamedTuple):
    """What a delivery's ledger records of its merges of the integration branch: `refused` the merges a review read and no
    settle of their own run accepted (sticky), `accepted` the `(first merge, end)` ranges a review accepted, `made` the merge
    commits its own sync operations recorded, `blockers` the blocker tips its stack syncs read, `base` the `base_sha` of the
    first `worktree` result (`made`, `adopted` or `dirty`) of a `setup` run, in `delivery_runs` order (`""` when that result
    names none, None when there is no such result), `forwarded` the head each `lanes` result (`several` or `error`) of an
    `outline-build` run fast-forwarded the branch to, `fixes` the `(first merge, fix commit, read head)` of each accepted range that
    ends at a merge fix, and `tasks` the `(start head, commit)` of each commit the run's sessions made (`TASKS`: a session's
    reported range, its `start_head` "" when it names none; `CUT`: the `saved` commit the engine made of a cut session's work)."""

    refused: list[str]
    accepted: list[tuple[str, str]]
    made: list[str]
    blockers: list[str]
    base: str | None = None
    forwarded: Sequence[str] = ()
    fixes: Sequence[tuple[str, str, str]] = ()
    tasks: Sequence[tuple[str, str]] = ()


class Reported(str):
    """A merge commit a sync agent's reply named in `Reviews.made`, where the other entries are what a command recorded
    in-process: an agent's word is no proof it made the commit, so `main_merge` exempts one only when its message carries
    the sign the agent's own merge wrote (`SYNC_SIGN`). It compares and hashes as the plain sha."""

    __slots__ = ()


SYNC_SIGN = " (landing sync of {head})"  # the end of the subject the agent's merge writes, `head` the head it merged into


def _unreadable(run_dir: Path, step: str, visit: int, what: str) -> TallyError:
    return TallyError("ledger_unreadable", f"the {step} result {visit} of {Path(run_dir).name} {what}")


def _is_sha(value: object) -> bool:
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def _carried(base: Path, events: Sequence[dict]) -> None:
    for event in events:
        carry = event.get("carry") if event["event"] == "run_continued" else None
        if isinstance(carry, dict) and len(_events(base / carry["child"])) < carry["seen"]:
            raise TallyError("ledger_short", f"the carried run {carry['child']} replays fewer than the {carry['seen']} events "
                                             "its continue recorded")


def _reads(run: Path, procedure: str, graded: Sequence[tuple[str, int, str]], found: Reviews) -> None:
    """The reads and settles of one run (D6): a read is a `READS` `merge-of`; a `SETTLES` pair settles the run's own open read."""
    reads, settles = READS.get(procedure), SETTLES.get(procedure, frozenset())
    if reads is None:
        return
    read: tuple[str, str] | None = None
    fix: str | None = None
    fix_visit: int | None = None
    own: list[str] = []
    for step, visit, outcome in graded:
        if step == MERGE_OF and outcome in reads:
            document = result(run, step, visit)
            merge, head = document.get("merge_commit"), document.get("head")
            if not (isinstance(merge, str) and merge and isinstance(head, str) and head):
                raise _unreadable(run, step, visit, "names no merge commit and head")
            read, fix = (merge, head), None
            if merge not in own:
                own.append(merge)
        elif step == SYNC_FIX:
            fix_visit = visit
        elif step == "merge-fixed" and outcome == "committed" and read is not None:
            commit = result(run, SYNC_FIX, fix_visit).get("commit") if fix_visit is not None else None
            if not (isinstance(commit, str) and commit):
                raise _unreadable(run, step, visit, "follows a merge fix that names no commit")
            fix = commit
        elif (step, outcome) in settles and read is not None:
            if result(run, step, visit).get("verdict") != outcome:  # a grade with no readable result of it accepts nothing
                raise _unreadable(run, step, visit, f"does not carry the verdict {outcome} it was graded")
            if read[0] in own:
                own.remove(read[0])
            found.accepted.append((read[0], fix or read[1]))
            if fix:
                found.fixes.append((read[0], fix, read[1]))
            read, fix = None, None
    found.refused.extend(merge for merge in own if merge not in found.refused)


def _made(run: Path, procedure: str, step: str, visit: int, outcome: str, found: Reviews) -> None:
    """The merge commit a sync operation of the run recorded (`MADE`) and the blocker tip a stack sync read."""
    made, tips = MADE.get((procedure, step)), (procedure, step) in BLOCKER_TIPS
    made = made if made is not None and (made[0] is None or outcome in made[0]) else None
    if made is None and not tips:
        return
    document = result(run, step, visit)
    if made is not None:
        value = document.get(made[1])
        if made[1] == "head":
            if not (isinstance(value, str) and value):
                raise _unreadable(run, step, visit, "names no head")
            found.made.append(value)
        elif made[1] == "merges":  # a result written before the member existed names none: its merges read as unrecorded
            if value is not None and not (isinstance(value, list) and all(_is_sha(each) for each in value)):
                raise _unreadable(run, step, visit, "names merges that are no commits")
            found.made.extend(value or [])
        elif made[1] == "synced":
            if value not in (None, ""):
                if not _is_sha(value):
                    raise _unreadable(run, step, visit, "names a synced merge that is no commit")
                found.made.append(value)
        elif _is_sha(value):  # an agent's reply: anything but a commit is no merge, never an error
            found.made.append(Reported(value))
    if tips and "tip" in document:
        if not _is_sha(document["tip"]):
            raise _unreadable(run, step, visit, "names a tip that is no commit")
        found.blockers.append(document["tip"])


def _tasked(run: Path, step: str, visit: int, cut: bool, found: Reviews) -> None:
    """The commit a session of the run made, as `(start head, commit)` (`TASKS`, `CUT`): a result that names none records
    nothing (such a commit reads as unrecorded, which a review settles), never an error."""
    document = stored(run, step, visit)
    if cut:
        if _is_sha(document.get("saved")):
            found.tasks.append(("", document["saved"]))
    elif _is_sha(document.get("commit")):
        start = document.get("start_head")
        found.tasks.append((start if _is_sha(start) else "", document["commit"]))


def merge_reviews(holder: str, root: Path | None = None) -> Reviews:
    """The delivery's record of its merges of the integration branch, in one walk over `delivery_runs` (see the module
    docstring). It reads every result strictly and raises `TallyError`: `no_run`, `ledger_unreadable` (a missing child, a bad
    event line, a missing or malformed result or member) or `ledger_short` (a carried child with fewer events than the
    continue that carried it recorded)."""
    base = engine_ledger.runs_root() if root is None else Path(root)
    found = Reviews([], [], [], [], None, [], [], [])
    based: str | None = None
    for run in delivery_runs(holder, root):
        events = _events(run)
        _carried(base, events)
        procedure = _procedure(run)
        graded = [(event["step"], event["visit"], event["outcome"]) for event in events
                  if event["event"] == "outcome_graded"]
        _reads(run, procedure, graded, found)
        for step, visit, outcome in graded:
            _made(run, procedure, step, visit, outcome, found)
            if procedure == SETUP and step == WORKTREE and outcome in BASED and based is None:
                based = result(run, step, visit).get("base_sha") or ""
                if based and not _is_sha(based):
                    raise _unreadable(run, step, visit, "names a base that is no commit")
            if step in TASKS.get(procedure, ()) or outcome in CUT:
                _tasked(run, step, visit, outcome in CUT, found)
            if outcome in FORWARDS.get((procedure, step), ()):
                head = result(run, step, visit).get("forwarded")  # an `error` result of the step may carry it too
                if head is not None:
                    if not _is_sha(head):
                        raise _unreadable(run, step, visit, "names a forwarded head that is no commit")
                    found.forwarded.append(head)
    return found._replace(base=based, forwarded=tuple(found.forwarded), fixes=tuple(found.fixes), tasks=tuple(found.tasks))


def unpassed_merges(holder: str, root: Path | None = None) -> list[str]:
    """The merges a review read and no settle of their own run accepted (`merge_reviews(holder).refused`)."""
    return merge_reviews(holder, root).refused


def held_refusal(holder: str | None, git: Callable[..., tuple[int, str]], target: str, root: Path | None = None,
                 merges: Sequence[str] | None = None) -> str | None:
    """The first of `unpassed_merges(holder)` (or of `merges`, when given: then `holder` may be None) that `target` holds,
    else None. `git(*args)` runs one git command in the worktree and answers its (exit status, text); a merge no longer in
    the object store (a reset-off merge git pruned) cannot be an ancestor of `target`, so it is held by nothing."""
    for merge in unpassed_merges(holder, root) if merges is None else merges:
        status, _ = git("rev-parse", "--verify", "--quiet", f"{merge}^{{commit}}")
        if status == 1:
            continue
        if status != 0:
            raise TallyError("git_failed", f"git rev-parse could not read {merge}")
        status, text = git("merge-base", "--is-ancestor", merge, target)
        if status == 0:
            return merge
        if status != 1:
            raise TallyError("git_failed", text)
    return None


def refusal_named(merge: str) -> list[dict]:
    """The `named` entry of a stop that refuses a head holding `merge` (see `held_refusal`)."""
    return [{"finding": f"the branch holds merge {merge}, which no landing review passed",
             "restates": "a refused merge review: no head that holds it lands"}]


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def first_since(holder: str, root: Path | None = None) -> int | None:
    """The first `since` a lock step of the delivery's attempts answered (see the module docstring)."""
    for run in attempts(holder, root):
        for step, visit, _ in _graded(run):
            if step in LOCK_WAIT_STEPS:
                lock = stored(run, step, visit).get("lock")
                since = lock.get("since") if isinstance(lock, dict) else None
                if _is_count(since):
                    return since
    return None


def _seconds_between(start: str, end: str) -> float:
    try:
        return max((parse_rfc3339_utc(end) - parse_rfc3339_utc(start)).total_seconds(), 0.0)
    except ValueError as error:
        raise TallyError("ledger_unreadable", f"a result time is not a timestamp: {error}") from None


def minutes_waited(holder: str, root: Path | None = None) -> dict:
    """`gate_minutes` and `lock_minutes` of the delivery's attempt runs (see the module docstring)."""
    seconds = {"gate_minutes": 0.0, "lock_minutes": 0.0}
    for run in attempts(holder, root):
        entered: dict[tuple[str, int], str] = {}
        for event in _events(run):
            key = (event.get("step"), event.get("visit"))
            if event["event"] == "step_entered":
                entered[key] = event["at"]
            elif event["event"] == "transition_taken" and key in entered:
                for name, steps in (("gate_minutes", CHECK_STEPS), ("lock_minutes", LOCK_WAIT_STEPS)):
                    if key[0] in steps:
                        seconds[name] += _seconds_between(entered[key], event["at"])
    return {name: round(value / 60, 1) for name, value in seconds.items()}


def latest_result(run_dir: Path, steps: Sequence[str],
                  keep: Callable[[dict], bool] | None = None) -> dict | None:
    """The stored result of the latest graded visit among `steps` (that `keep` accepts, when given); else None."""
    graded = [(step, visit) for step, visit, _ in _graded(run_dir) if step in steps]
    for step, visit in reversed(graded):
        result = stored(run_dir, step, visit)
        if keep is None or keep(result):
            return result
    return None


def review_fallback(holder: str, root: Path | None = None) -> dict | None:
    """The `fallback` of the delivery's newest independent review result, or None.

    The newest result among `INDEPENDENT_STEPS`, from the last run back, decides: its `fallback` when that is a dict
    whose `reason` is a non-empty string, else None. Raises `TallyError` as `delivery_runs` does."""
    for run in reversed(delivery_runs(holder, root)):
        result = latest_result(run, INDEPENDENT_STEPS)
        if result is not None:
            found = result.get("fallback")
            reason = found.get("reason") if isinstance(found, dict) else None
            return found if isinstance(reason, str) and reason else None
    return None


def recorded(holder: str, steps: Sequence[str], root: Path | None = None,
             keep: Callable[[dict], bool] | None = None) -> dict | None:
    """The latest graded result among `steps` of the last counting run that has one; None when no run has one.

    With `keep`, a result it refuses is passed over, so a later `error` answer cannot hide an earlier one that
    `keep` accepts."""
    for run in reversed(counting(holder, root)):
        found = latest_result(run, steps, keep)
        if found is not None:
            return found
    return None


def _rules_of(result: object) -> Mapping | None:
    """The `rules` of the last `results` entry of the stored result that carries a selection with rules."""
    entries = result.get("results") if isinstance(result, dict) else None
    found = None
    for entry in entries if isinstance(entries, list) else ():
        picked = entry.get("selection") if isinstance(entry, dict) else None
        rules = picked.get("rules") if isinstance(picked, dict) else None
        if isinstance(rules, dict) and rules:
            found = rules
    return found


def selection_rules(holder: str, root: Path | None = None) -> Mapping | None:
    """The `rules` of the latest stored result of the delivery's runs that carries a selection with rules."""
    found = None
    for run in delivery_runs(holder, root):
        for event in _events(run):
            if event["event"] != "result_stored":
                continue
            path = Path(run) / event["result"]
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as error:
                raise TallyError("ledger_unreadable", f"cannot read {path.name}: {error}") from None
            found = _rules_of(loaded) or found
    return found


FRESH = "fresh"
MERGE_STATE = "merge-state"
EXPECT = "expect"
FORCED_RULE = "required_status_checks.strict"


def _stored_results(run_dir: Path) -> list[tuple[str, int, str, str]]:
    """`(step, visit, outcome, at)` of every graded stored result of the run, in ledger order."""
    graded = {(step, visit): outcome for step, visit, outcome in _graded(run_dir)}
    return [(event["step"], event["visit"], graded[(event["step"], event["visit"])], event["at"])
            for event in _events(run_dir)
            if event["event"] == "result_stored" and (event["step"], event["visit"]) in graded]


def _head_of(run_dir: Path, step: str, visit: int) -> str | None:
    head = stored(run_dir, step, visit).get("head")
    return head if isinstance(head, str) else None


def forced_waits(holder: str, root: Path | None = None) -> list[dict]:
    """The waits branch protection's up-to-date rule forced: each `forced` fresh result with the next green check."""
    waits: list[dict] = []
    since: tuple[str, str, str | None] | None = None  # (rule, at, head) of the forced result awaiting a green check
    head: str | None = None  # the head of the latest `expect` result, the head the checks last read
    for run in attempts(holder, root):
        for step, visit, outcome, at in _stored_results(run):
            if step == EXPECT:
                head = _head_of(run, step, visit) or head
            elif ((step == FRESH and outcome == "forced") or (step == MERGE_STATE and outcome == "behind")) \
                    and since is None:
                rule = stored(run, step, visit).get("rule")
                since = (rule if isinstance(rule, str) else FORCED_RULE, at, head)
            elif step in CHECK_STEPS and outcome == "green" and since is not None:
                green = _head_of(run, step, visit)
                if green is not None and green == since[2]:
                    continue  # the green of the head the forced result was read at: no sync was pushed
                try:
                    seconds = (parse_rfc3339_utc(at) - parse_rfc3339_utc(since[1])).total_seconds()
                except ValueError as error:
                    raise TallyError("ledger_unreadable", f"a result time is not a timestamp: {error}") from None
                waits.append({"rule": since[0], "minutes": round(max(seconds, 0) / 60, 1),
                              "since": since[1], "until": at})
                since = None
    return waits
