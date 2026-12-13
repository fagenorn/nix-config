"""The console's engine runs: one reading per run, from the engine's own fold of its ledger.

The engine writes each run as a directory under the runs root: `run.json` (never changes), `events.jsonl`
(append-only; the engine cuts a torn tail and writes over it) and `lock` (the deliver process's
`{"pid","started"}`). This module reads them with no lock and writes nothing. Each poll lists the root with
`os.scandir`, which may be absent, and keeps the names that match the run id form and are directories.
It reads each `run.json` once per name and shows no run whose document has a `parent`; it reads such a child
run's session events only, and names them among the sessions of the root run it descends from, because a
call step's sessions live in the child's ledger. Per (project, issue) it reads only the root run with
the greatest (`sequence`, name), which is the order the engine's `find_runs` uses.

`events.jsonl` is read by byte offset. Per run the reader keeps the inode, the offset just past the last
newline consumed and the events parsed so far, and never a partial tail. A torn tail stays unread until a
newline completes it, so a tail the engine cut and rewrote is read right. A different inode or a size below
the offset restarts at byte 0, a size equal to the offset opens nothing, and an absent file is no events.
A line the ledger refuses, or a `run.json` it refuses, names the run in `unreadable` and keeps the run's last
good events and state. A run directory that vanished leaves the states and the caches.

Each poll folds again with `engine_ledger.fold(run, events, alive, read_holder(run_dir))`; the console has no
fold of its own, so `engine status` and this view agree on the fold. `engine status` alone adds `strays`, which
needs a reading of the process table that a console poll does not take. The rules the readings follow:

- P1. The engine is the process in the run's `lock`, read with a plain open; it is not the fold's step process. It lives
  only while a process holds that lock (`engine_ledger.lock_holder`, a non-blocking shared probe released at once, as `engine
  status` makes): an unheld lock file naming a live pid, a reused one, is no engine. A reader given its own `alive` trusts it alone.
- P2. A live engine ends any step past its bound, so a live engine is moving and no step bound is read.
- P3. Waits are keyed by the ledger's `WAITS`; the `checks` and `lock` waits keep the sprint wording.
- P4. The reading is the first that holds of: done, stopped, waiting, moving; a poll no longer produces `not running` (P16).
- P5. Engine run states live in memory and are not logged (but for the ending of P10); a restart reads each ledger once from its start.
- P6. The newest root run of each (project, issue) is shown once it entered a step or stopped; a done run or one stopped
  with need `nothing` leaves the page a day after its last event.
- P7. A fan-out reads `building task n of m` from the newest `call` event since the last step entered.
- P8. A run's line is one statement of who acts on it (`who`, `WHO_TEXT`, ADR-console-127): `done` for a done run or a stop whose need is
  `nothing`, `needs you` for need `owner-look` while a card for its issue is open (`card`), else `its manager is working on it`, which owes
  the card, `held on request` for the engine's `stopped-by-request`, `waiting for its turn` for a stop in `TURN_STOPS` and for a waiting
  run, `its manager is working on it` for every other stop (answerable or not, issue 2331, which the page's heading never counts as the
  owner's) and for a moving run. A stopped or done run reads that statement alone, never its stop's
  name, `continue` or `retry`; a moving or waiting run reads the statement, then the words of `STAGE_LINE_WORDS` (planning, building, testing, going in; a stage with none, such as awaiting look, leaves the statement alone). It shows on its project's run line only
  and is not counted in the heading (#2303, ADR-console-111). When `now_ms` is known, a run that reads stopped with `who` `manager`
  and whose last event is older than `STOPPED_SINCE_MS` (one day) reads `stopped, with its manager, since` and carries the stamp as
  `since`, which the page draws as a day; its `who` stays `manager`, so it keeps its colour and the heading counts nothing. Every
  other entry has `since` null and its words.
- P9. A sprint reads `sprint_engine` of its issues: a run that reads moving or waiting moves it at once whatever its
  age, a run in any other reading moves nothing, a shown run carries its issue, and the sessions of every run of its
  issues are its engine sessions. A run of the project whose `starter` (the session id in `run.json`) is the sprint's
  manager session (`sprint_engine`'s `is_manager`) is the sprint's too, whether or not its report names the run's issue:
  it is read and shown like the others, and `sprint_started` gives the issues of such runs.
- P11. A run's `delivery_reruns` (not in `as_json`) are the reruns its land attempts' own `ci-rerun` steps started (issue
  2166): each `unrelated` visit of a child `land-attempt` run graded `rerun` whose next `ci-rerun` visit graded `ok` starts a
  run, read from that visit's stored result (`results/unrelated.<visit>.json`); the runs of one delivery (root run) at one
  head are one `DeliveryRerun(head, run, members)` (its first run, the members of them all), because the delivery's rerun
  is once per head. The shown run (the issue's newest root) holds the reruns of every delivery of the issue, the earlier
  ones' included, listed oldest delivery first. The permit counts them toward a head's two reruns (ADR-console-108); a
  result that cannot be read is reported as unreadable and skipped.
- P10. A shown run that ended (read done, or stopped with need `nothing`) is logged once as `engine_run.ended`
  (`ENGINE_RUN_ENDED`, project column the run's project, payload `{"run_id", "issue", "stage", "done"}`), so the digest
  names the delivery and a restart, which folds the run ids of those rows (`ended_runs`), names it no second time;
  a run already hidden a day after it ended is never logged.

- P12. A run whose last answer no agent step read (`RunState.answer_unread`, from the ledger's `answer_unread`, cleared by
  the next answered continue) carries `an answer given to it was not taken up` as the entry's `unread` (null otherwise), in every
  reading, and the page ends the line with it after `; `, after any `since` day and until time; `text` and `line_text` never hold it.

- P13. A run's `tests_measured` and `tests_reason` (issue 2139; not in `as_json`, which is the engine's own status) are the `measured`
  and `reason` of the latest stored result of a `prove` step in the run's family (the root run and its child runs; the
  last child by name, its highest visit), null while none is stored; a result that cannot be read is reported as
  unreadable and skipped. The entry carries both, and the page shows `tests not measured: <reason>` for a false one.

- P14. A poll carries, on `EnginePoll.events`, each shown run's family events by run id (issue 1795): the shown root run's events and
  those of the child runs descending from it, merged in `at` order (a tie keeps the root first, then the children by name), from the
  tails already kept; a run no longer shown has none, and a child that cannot be read adds none. `EnginePoll.roots` carries the shown root's own
  events apart: a child's `run_done` ends the child, never the run. They are the time of the sprint lanes.

- P15. A poll carries, on `EnginePoll.earlier`, the issue's older root runs (every root run of a project and issue but its newest) as
  `RunState`s, ordered by project, issue and run id (#1796); their family events and own events are on `events` and `roots` by run id.
  They are the time of the host's earlier weeks; no line, entry, count or ended-run log reads them.

- P16. A poll reads a run through `engine_ledger.read_state`, as `engine status` does: a run with no final event and no live
  engine reads stopped at `no-record`, need `retry`; an `engine-fault` stop reads as stopped unless a live engine that took
  the lock after it (its `started` later than the stop) walks on. The `no-record` stop has no time of its own, so the poll
  dates it: `RunState.gone_ms` is the poll clock at the first poll that read the run so (kept across polls, dropped once it reads
  otherwise), which `helper_wait.unnoticed` reads as the end (#2753). The date is logged as one `engine_run.gone` row
  (`ENGINE_RUN_GONE`, project column the run's project, payload `{"run_id", "gone_ms"}`) per date, for the issue's older runs too, and a
  row with `gone_ms` null when the run reads otherwise again; a restart seeds the poll with the latest of each run (`gone_dates`,
  `EngineRuns.date_gone`), so a restart keeps the date and a run that lived between two deaths is dated afresh.

- P17. The service posts one `sprint.messaged` row with `engine_stop` (`stop_key`, which a housekeeping event such as a
  stray sweep's `process_stopped` does not move, and which carries the ledger position of the last decisive event) and `stop_message`'s text per stop of a
  shown stopped run whose stop waits on someone (need not `nothing`, and not `engine-updated`, which the engine continues
  itself by reload, and not a run `lapsed` names, P18), to its newest open sprint, once the issue is read open or cannot be read.

- P18. Work reads as stopped only when it was being built or checked and no longer is (issue 2770). Two stops of a shown run are
  no stop of work and show on no run line, count in no sprint's `stopped` and move nothing (`lapsed`; the run's sessions stay the
  sprint's, as for a closed issue): a merged change waiting for a reading, which is a run whose last stage is `closing out`
  (the `deliver` procedure enters it only after its landing ended `done`) stopped at `hold` (`HELD_CLOSE_STOPS`: the close-out
  hold the merged change's criteria wait on); its other stops (`close-out`, a dirty worktree or a failed issue close, `code-unmet`
  and `close-main-red`) need someone to act and read stopped; and a `claim-lost`
  stop (the claim renewal failed, as when the manager's session moved to another account) of a run whose engine lives, or of an
  issue whose newer run (the greater run id of the project and issue) reads moving or waiting. A run whose engine is gone and
  is not merged, and a claim lost with no live engine and no newer moving run, still read stopped.
  The page says nothing new where merged changes wait for readings, and adds no count line: those changes already show as held
  checks (the daily card's checks, `held_checks`) and as their issues the tracker still reads open, so a line of their own
  would say it twice, and a count beside stopped work would read as stopped work again.

No line says a run is quiet or stuck: a live engine is moving, whatever the time since its last event.
"""

import json
import os
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import BinaryIO, Callable, Collection, Iterable, Mapping, NamedTuple, Sequence

from agent_tools.canonical import parse_rfc3339_utc
from agent_tools.console import clock_due, spend as spend_module, sprints
from agent_tools.console.deliveries import stage_words
from agent_tools.console.event_log import Event
from agent_tools.delivery import engine_ledger, procedure_terms
from agent_tools.delivery.engine_ledger import LedgerError, RunState

ENGINE_RUN_ENDED = "engine_run.ended"
ENGINE_RUN_GONE = "engine_run.gone"
ATTEMPT = "land-attempt"
UNRELATED, CI_RERUN = "unrelated", "ci-rerun"
PROVE = "prove"

READINGS = ("moving", "waiting", "stopped", "not_running", "done")
WAIT_TEXT = {"usage-limit": "waiting out a usage limit",
             "host-slot": "waiting for a free session slot on this host",
             "host-build": "waiting for a free build slot on this host",
             "lock": sprints.NOW_LOCK_TEXT, "checks": sprints.NOW_CI_TEXT}
# Who acts on a run, in the words its line reads (ADR-console-127): the reader is never asked to continue or retry.
WHO = ("request", "turn", "you", "manager", "done")
# The engine's stop at the lead's request (the delivery area's STOPPED_BY_REQUEST); the layout rule bars the console from importing it.
STOPPED_BY_REQUEST = "stopped-by-request"
WHO_TEXT = {"request": "held on request", "turn": "waiting for its turn", "you": "needs you",
            "manager": "its manager is working on it", "done": "done"}
# The `retry` stops that only wait for a shared thing to free; a stop not listed reads as its manager's.
TURN_STOPS = frozenset({"land-contended", "sync-contention", "checks-pending", "look-checks-pending", "blocker-unlanded",
                        "main-red", "claim", procedure_terms.QUOTA_WAIT, procedure_terms.ENGINE_UPDATED})
# The stage a run enters only after its change merged, and the one stop there that is a wait for a reading (P18).
CLOSING_STAGE = "closing out"
HELD_CLOSE_STOPS = frozenset({"hold"})
ENDED_SHOWN_MS = 24 * 60 * 60 * 1000
# How long a run stopped with its manager goes unmoved before its line says since when (P8).
STOPPED_SINCE_MS = 24 * 60 * 60 * 1000
STOPPED_SINCE_TEXT = "stopped, with its manager, since"
EVENTS_NAME = "events.jsonl"


# The words a moving or waiting run's line carries after its statement, one key for every engine stage; None leaves the
# statement alone. The sprint rows and `stage_text` keep `stage_words`.
STAGE_LINE_WORDS: dict[str, str | None] = {
    "setup": None, "planning": "planning", "plan review": None, "building": "building", "final review": None,
    "verifying": "testing", "awaiting look": None, "landing": "going in", "closing out": None, "done": None}


def stage_text(state: RunState) -> str | None:
    """The stage in words, with the task of a fan-out; None before the first step."""
    if state.stage == "building" and state.fanout:
        return f"building task {state.fanout['task']} of {state.fanout['tasks']}"
    return stage_words(state.stage) if state.stage else state.stage


def reading(state: RunState) -> str:
    """One of `READINGS`: done, stopped, not running, waiting, then moving."""
    if state.done:
        return "done"
    if state.stop:
        return "stopped"
    if not state.engine_alive:
        return "not_running"
    return "waiting" if state.wait else "moving"


def wait_text(state: RunState) -> str | None:
    """The open wait in words while the run reads waiting, else None."""
    return WAIT_TEXT[state.wait["wait"]] if reading(state) == "waiting" else None  # type: ignore[index]


UNREAD_TEXT = "an answer given to it was not taken up"


def line_text(state: RunState, card: bool = True) -> str:
    """The run's one line; the run has a stage, or it stopped. `card` is whether a card for its issue is open (see `who`).

    It is the statement alone, without `UNREAD_TEXT`, which the entry carries as `unread`.
    """
    return _line_reading(state, card)


def who(state: RunState, card: bool = True) -> str:
    """One of `WHO`: who acts on the run, from what it records and whether a card for its issue is open (ADR-console-127).

    A done run, or one stopped with need `nothing`, is `done`; need `owner-look` is `you` while `card` is true, else
    `manager`, who owes the card; the engine's request stop is `request`; a stop in `TURN_STOPS` and a waiting run are `turn`; every other stop and a moving run are `manager`.
    """
    kind = reading(state)
    if kind == "done":
        return "done"
    if kind == "stopped":
        stop = state.stop
        if stop["need"] == "nothing":  # type: ignore[index]
            return "done"
        if stop["need"] == "owner-look":  # type: ignore[index]
            return "you" if card else "manager"
        if stop["name"] == STOPPED_BY_REQUEST:  # type: ignore[index]
            return "request"
        return "turn" if stop["name"] in TURN_STOPS else "manager"  # type: ignore[index]
    return "turn" if kind == "waiting" else "manager"


def _line_reading(state: RunState, card: bool) -> str:
    statement = WHO_TEXT[who(state, card)]
    kind = reading(state)
    if kind in ("done", "stopped"):
        return statement
    stage = STAGE_LINE_WORDS[state.stage] if state.stage else None
    if stage == "building" and state.fanout:
        stage = f"building task {state.fanout['task']} of {state.fanout['tasks']}"
    return statement if stage is None else f"{statement}, {stage}"


NO_RECORD_DETAIL = "; it left no record of how it ended"
FAULT_DETAIL = "; the error: {fault}"
STOP_MESSAGE = ("The engine run {run} of issue #{issue} stopped at step {step} ({stop}), need {need}{detail}. "
                "Read it with engine status; if the owner must decide, raise a card with sprint ask.")


def stop_awaited(state: RunState) -> bool:
    """Whether the run is stopped on someone: its need is not `nothing` and the engine does not reload past it."""
    return (reading(state) == "stopped" and state.stop["need"] != "nothing"  # type: ignore[index]
            and state.stop["name"] != procedure_terms.ENGINE_UPDATED)  # type: ignore[index]


def _decisive(event: Mapping) -> bool:
    return event["event"] not in engine_ledger.NOT_DECISIVE and event.get("wait") != procedure_terms.BUILD_WAIT


def stop_key(state: RunState, events: Sequence[Mapping] = ()) -> str:
    """The identity of one stop of a run: the run, the stop's name, and the time and ledger position of the run's last
    decisive event.

    `events` are the run's own events. A housekeeping event (`engine_ledger.NOT_DECISIVE`, such as a stray sweep's
    `process_stopped`) can land on a stopped run and leaves its stop in place, so it does not move the key; nor does a
    `host-build` wait. The position tells two stops of one name that fall in one second apart.
    """
    position = next((i for i in range(len(events) - 1, -1, -1) if _decisive(events[i])), None)
    at = events[position]["at"] if position is not None else state.last_event
    return f"{state.run} {state.stop['name']} {at} {position}"  # type: ignore[index]


def stop_step(state: RunState, events: Sequence[Mapping] = ()) -> str:
    """The step the run's recorded `stop_reached` names; a stop the run never recorded (`no-record`), or a ledger with
    none, reads the step the run last stood in, else `none`."""
    if state.stop["name"] != engine_ledger.NO_RECORD:  # type: ignore[index]
        recorded = next((e for e in reversed(events) if e["event"] == "stop_reached"), None)
        if recorded is not None:
            return recorded["step"]
    return state.step or "none"


def stop_message(state: RunState, events: Sequence[Mapping] = ()) -> str:
    """The manager's word that the run stopped: where, why and what it needs, with the error when it has one.

    `events` are the run's own events, which name the step the stop was reached at."""
    stop = state.stop
    if "fault" in stop:  # type: ignore[operator]
        detail = FAULT_DETAIL.format(fault=stop["fault"])  # type: ignore[index]
    else:
        detail = NO_RECORD_DETAIL if stop["name"] == engine_ledger.NO_RECORD else ""  # type: ignore[index]
    return STOP_MESSAGE.format(run=state.run, issue=state.issue, step=stop_step(state, events), stop=stop["name"],  # type: ignore[index]
                               need=stop["need"], detail=detail)  # type: ignore[index]


def _ended(state: RunState, kind: str) -> bool:
    return kind == "done" or (kind == "stopped" and state.stop["need"] == "nothing")  # type: ignore[index]


def engine_entry(state: RunState, now_ms: int | None, spend: Mapping | None = None, card: bool = True) -> dict | None:
    """The run's entry for the page; None before its first step unless it stopped there (a claim lost) or waits there
    (for a host build slot, ADR-delivery-042), or a day after it ended.

    Its `spend` is the run's figure over the days of the spend view (`spend.run_figure`), null without one; `card` is
    whether a card for its issue is open, which its `who` and `text` read (`who`).
    """
    kind = reading(state)
    if state.stage is None and not state.stop and kind != "waiting":
        return None
    if now_ms is not None and _ended(state, kind):
        last_ms = parse_rfc3339_utc(state.last_event).timestamp() * 1000  # type: ignore[arg-type]
        if clock_due.reaches(now_ms, last_ms, ENDED_SHOWN_MS):
            return None
    text, since = line_text(state, card), None
    if now_ms is not None and kind == "stopped" and who(state, card) == "manager" and state.last_event:
        last_ms = parse_rfc3339_utc(state.last_event).timestamp() * 1000
        clock_due.passes(now_ms, last_ms + STOPPED_SINCE_MS)  # the line reads since when from the first millisecond past the day (#2590)
        if now_ms - last_ms > STOPPED_SINCE_MS:
            text, since = STOPPED_SINCE_TEXT, state.last_event
    return {"run_id": state.run, "issue": state.issue, "stage": state.stage,
            "stage_text": stage_text(state), "reading": kind, "text": text, "since": since,
            "unread": UNREAD_TEXT if state.answer_unread else None, "who": who(state, card),
            "wait_until": state.wait["until"] if kind == "waiting" and state.wait else None,
            "need": state.stop["need"] if kind == "stopped" else None,  # type: ignore[index]
            "last_event_at": state.last_event,
            "spend": spend_module.run_figure(spend, state.run),
            "tests_measured": state.tests_measured,
            "tests_reason": state.tests_reason if state.tests_measured is False else None}


def _moves(state: RunState) -> bool:
    return reading(state) in ("moving", "waiting")


def lapsed(states: Iterable[RunState]) -> frozenset[str]:
    """The run ids of `states` whose stopped reading is no stopped work (P18): a merged change waiting for a reading, and a
    claim lost while the run's engine lives or a newer run of its issue moves."""
    states = list(states)
    found: set[str] = set()
    for state in states:
        if reading(state) != "stopped":
            continue
        name = state.stop["name"]  # type: ignore[index]
        if state.stage == CLOSING_STAGE and name in HELD_CLOSE_STOPS:
            found.add(state.run)
        elif name == procedure_terms.CLAIM_LOST and (state.engine_alive or any(
                other.project == state.project and other.issue == state.issue and other.run > state.run
                and _moves(other) for other in states)):
            found.add(state.run)
    return frozenset(found)


def ended_changes(states: Iterable[RunState], recorded: Collection[str],
                  now_ms: int) -> list[tuple[str, str, dict]]:
    """The `engine_run.ended` rows to append: one per shown run that ended (see P10) and is not in `recorded`."""
    changes = []
    for state in states:
        entry = engine_entry(state, now_ms)
        if entry is None or state.stage is None or state.run in recorded or not _ended(state, entry["reading"]):
            continue
        changes.append((ENGINE_RUN_ENDED, state.project,
                        {"run_id": state.run, "issue": state.issue, "stage": state.stage, "done": state.done}))
    return changes


def gone_changes(states: Iterable[RunState], recorded: Mapping[str, int]) -> list[tuple[str, str, dict]]:
    """The `engine_run.gone` rows to append: one per run whose poll date (`RunState.gone_ms`) is not the one `recorded` holds.

    A run that reads otherwise again while `recorded` holds a date gets a row with `gone_ms` null, which drops the date."""
    return [(ENGINE_RUN_GONE, state.project, {"run_id": state.run, "gone_ms": state.gone_ms})
            for state in states if recorded.get(state.run) != state.gone_ms]


def gone_dates(events: Iterable[Event], known: Mapping[str, int] | None = None) -> dict[str, int]:
    """The poll date of each run the log holds an `engine_run.gone` row of (the latest row wins, a null one drops it), added to `known`."""
    found = dict(known or {})
    for event in events:
        if event.kind == ENGINE_RUN_GONE and isinstance(event.payload, dict):
            run, at = event.payload.get("run_id"), event.payload.get("gone_ms")
            if isinstance(run, str) and type(at) is int:
                found[run] = at
            elif isinstance(run, str) and at is None:
                found.pop(run, None)
    return found


def ended_runs(events: Iterable[Event], known: Collection[str] = frozenset()) -> frozenset[str]:
    """The run ids the log holds an `engine_run.ended` row of, added to `known`."""
    found = set(known)
    for event in events:
        if event.kind == ENGINE_RUN_ENDED and isinstance(event.payload, dict):
            run = event.payload.get("run_id")
            if isinstance(run, str):
                found.add(run)
    return frozenset(found)


def project_lines(states: Iterable[RunState], now_ms: int | None, spend: Mapping | None = None,
                  cards: Mapping[str, Collection[int]] | None = None) -> dict[str, list[dict]]:
    """Each project's shown entries in (issue, run id) order; a project with none is absent.

    `cards` maps a project to the issues that have a card open on the page; a run reads `needs you` only for one of
    them (`who`). Without it no run has a card.
    """
    lines: dict[str, list[dict]] = {}
    states = list(states)
    skipped = lapsed(states)
    for state in states:
        if state.run in skipped:
            continue
        entry = engine_entry(state, now_ms, spend, state.issue in (cards or {}).get(state.project, ()))
        if entry is not None:
            lines.setdefault(state.project, []).append(entry)
    for entries in lines.values():
        entries.sort(key=lambda entry: (entry["issue"], entry["run_id"]))
    return lines


@dataclass(frozen=True)
class SprintEngine:
    """What the engine runs of a sprint's issues say about the sprint: moving, open waits, sessions, issues shown,
    `stages`, the `(issue, stage, stage text)` of each shown run that is moving or waiting, `running`, the `(issue, run
    id, started_at, stage text or wait text, build_wait_since)` of each such run (one waiting in `host-build` before its
    first step included; `started_at` is the run id's start stamp, which a continue never moves, None for a name that
    is no run id, and `build_wait_since` the `since` of its open `host-build` wait, else None), and `moving_issues`,
    the issues whose shown run reads `moving`."""

    moving: bool = False
    waits: frozenset[str] = frozenset()
    sessions: frozenset[str] = frozenset()
    issues: frozenset[int] = frozenset()
    limit_until: str | None = None
    stages: tuple[tuple[int, str, str], ...] = ()
    stopped: bool = False
    moving_issues: tuple[int, ...] = ()
    running: tuple[tuple[int, str, str | None, str, str | None], ...] = ()

    def running_view(self) -> list[dict]:
        """`running` as the published sprint entry carries it."""
        return [{"issue": issue, "run": run, "started_at": started_at, "stage_text": text,
                 "build_wait_since": since} for issue, run, started_at, text, since in self.running]

    @property
    def moves(self) -> bool:
        return self.moving or bool(self.waits)

    @property
    def texts(self) -> frozenset[str]:
        return frozenset(WAIT_TEXT[wait] for wait in self.waits)

    @property
    def later(self) -> str | None:
        """The wait that ends by itself, a usage limit before a free host slot, a session slot before a build slot."""
        for wait in ("usage-limit", "host-slot", "host-build"):
            if wait in self.waits:
                return WAIT_TEXT[wait]
        return None

    @property
    def later_until(self) -> str | None:
        """The end time of the usage limit `later` names, the earliest of the runs' own; None when it has none."""
        return self.limit_until if "usage-limit" in self.waits else None

    def as_json(self) -> dict:
        return {"moving": self.moving, "waits": sorted(self.waits)}


NO_ENGINE = SprintEngine()


class DeliveryRerun(NamedTuple):
    """One run the delivery's own `ci-rerun` started again: the head it failed at and the failing suite members."""

    head: str
    run: int
    members: tuple[str, ...]


def _started(state: RunState, is_manager: Callable[[str], bool] | None) -> bool:
    return is_manager is not None and state.starter is not None and is_manager(state.starter)


def sprint_started(states: Iterable[RunState], project: str, is_manager: Callable[[str], bool]) -> set[int]:
    """The issues of the runs of `project` that a session `is_manager` admits started; see P9."""
    return {state.issue for state in states if state.project == project and _started(state, is_manager)}


def _run_started_at(run: str) -> str | None:
    """The UTC start of a run from its id (`<issue>-<yyyymmddThhmmssZ>-<tag>`), as an RFC 3339 time; None for a name
    that is no run id (an age that cannot be read is unknown, never an error)."""
    match = engine_ledger.RUN_ID_RE.fullmatch(run)
    if match is None:
        return None
    stamp = match.group(2)
    return f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}T{stamp[9:11]}:{stamp[11:13]}:{stamp[13:15]}Z"


def sprint_engine(states: Iterable[RunState], project: str, issues: Collection[int],
                  now_ms: int | None, is_manager: Callable[[str], bool] | None = None,
                  closed: Collection[int] = ()) -> SprintEngine:
    """The reading of the runs of `project` whose issue is in `issues` or that `is_manager` admits the starter of;
    see P9. A stopped run of an issue in `closed` (the tracker reads it closed) is no stop and shows nowhere,
    but its sessions stay the engine's, so its child sessions' output is never the sprint's movement."""
    moving, stopped, waits, sessions, shown, limits, stages = False, False, set(), set(), set(), [], []
    building: set[int] = set()
    running: list[tuple[int, str, str | None, str, str | None]] = []
    states = list(states)
    skipped = lapsed(state for state in states if state.project == project)
    for state in states:
        if state.project != project or (state.issue not in issues and not _started(state, is_manager)):
            continue
        sessions.update(state.sessions)
        if state.run in skipped or engine_entry(state, now_ms) is None:
            continue
        kind = reading(state)
        if kind == "stopped" and state.issue in closed:
            continue
        shown.add(state.issue)
        if kind in ("moving", "waiting"):
            queued = kind == "waiting" and state.wait["wait"] == procedure_terms.BUILD_WAIT  # type: ignore[index]
            words = stage_text(state) or wait_text(state) or ""
            running.append((state.issue, state.run, _run_started_at(state.run), words,
                            state.wait["since"] if queued else None))  # type: ignore[index]
        if kind in ("moving", "waiting") and state.stage is not None:
            stages.append((state.issue, state.stage, stage_text(state)))
        moving = moving or kind == "moving"
        if kind == "moving":
            building.add(state.issue)
        stopped = stopped or (kind == "stopped" and state.stop["need"] != "nothing")  # type: ignore[index]
        if kind == "waiting":
            waits.add(state.wait["wait"])  # type: ignore[index]
            if state.wait["wait"] == "usage-limit" and state.wait["until"] is not None:  # type: ignore[index]
                limits.append(state.wait["until"])  # type: ignore[index]
    return SprintEngine(moving, frozenset(waits), frozenset(sessions), frozenset(shown),
                        min(limits, key=lambda until: parse_rfc3339_utc(until), default=None),
                        tuple(sorted(stages)), stopped, tuple(sorted(building)),
                        tuple(sorted(running, key=lambda each: (each[0], each[1]))))


@dataclass(frozen=True)
class EnginePoll:
    """The states of one poll, by (project, issue), and the `(run id, reason)` of each run it could not read."""

    states: tuple[RunState, ...]
    unreadable: tuple[tuple[str, str], ...]
    events: Mapping[str, tuple[dict, ...]] = field(default_factory=dict)  # by shown run id: its family's events in `at` order (P14)
    roots: Mapping[str, tuple[dict, ...]] = field(default_factory=dict)  # by shown run id: the root run's own events (P14)
    earlier: tuple[RunState, ...] = ()  # the issue's older root runs; their events are in `events` and `roots` (P15)


@dataclass(frozen=True)
class _Tail:
    inode: int
    offset: int
    events: tuple[dict, ...]


def _open_binary(path: Path) -> BinaryIO:
    return open(path, "rb")


def _reason(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}"


def _root_of(name: str, parents: dict[str, str]) -> str:
    """The run a child descends from, through its parents; a parent that is no run here, or a loop, ends it."""
    seen = {name}
    while parents.get(name) is not None:
        name = parents[name]
        if name in seen:
            break
        seen.add(name)
    return name


def run_tracker(run: Mapping[str, object]) -> str | None:
    """The tracker identity the run's `run.json` records; a run from before that member (a legacy one) names its
    repository only in `inputs.repo`, which reads as the identity of that repository on github.com. None when it
    records neither."""
    recorded = run.get("tracker")
    if isinstance(recorded, str) and recorded:
        return recorded
    inputs = run.get("inputs")
    repo = inputs.get("repo") if isinstance(inputs, Mapping) else None
    return f"github:{repo}" if isinstance(repo, str) and repo else None


def _one_per_head(found: Iterable[DeliveryRerun]) -> list[DeliveryRerun]:
    """One `DeliveryRerun` for each head of one delivery's: its first run, and the members of all its runs (P11)."""
    merged: dict[str, DeliveryRerun] = {}
    for rerun in found:
        first = merged.get(rerun.head)
        merged[rerun.head] = rerun if first is None else DeliveryRerun(
            rerun.head, first.run, tuple(dict.fromkeys((*first.members, *rerun.members))))
    return list(merged.values())


class EngineRuns:
    def __init__(self, root: Path, alive: Callable[[int, str], bool] | None = None,
                 opener: Callable[[Path], BinaryIO] = _open_binary, clock: Callable[[], float] = time.time):
        self._root, self._alive, self._opener = Path(root), alive or engine_ledger.process_alive, opener
        self._clock = clock
        self._gone: dict[str, int] = {}  # run name -> `RunState.gone_ms`, kept while the run reads with no engine and no recorded end
        self._probe = alive is None  # the lock is probed as `engine status` does; a given `alive` is the whole reading
        self._documents: dict[str, dict] = {}
        self._tails: dict[str, _Tail] = {}
        self._states: dict[str, RunState] = {}

    @property
    def root(self) -> Path:
        return self._root

    def date_gone(self, dates: Mapping[str, int]) -> None:
        """Take the poll dates a restart reads back from the log (`gone_dates`) for the runs it has not dated yet."""
        for run, at in dates.items():
            self._gone.setdefault(run, at)

    def poll(self) -> EnginePoll:
        names = self._names()
        unreadable: list[tuple[str, str]] = []
        self._documents = {name: doc for name, doc in self._documents.items() if name in names}
        newest: dict[tuple[str, int], tuple[tuple[int, str], str]] = {}
        issue_of: dict[str, tuple[str, int]] = {}
        parents: dict[str, str] = {}
        for name in names:
            document = self._document(name, unreadable)
            if document is None:
                continue
            if engine_ledger.PARENT_MEMBER in document:
                parents[name] = document[engine_ledger.PARENT_MEMBER]
                continue
            key = (document["project"], document["issue"])
            issue_of[name] = key
            order = (document["sequence"], name)
            if key not in newest or order > newest[key][0]:
                newest[key] = (order, name)
        chosen = {name for _, name in newest.values()}
        descendants = {name: root for name in parents if (root := _root_of(name, parents)) in issue_of}
        older = set(issue_of) - chosen
        for cache in (self._tails, self._states, self._gone):
            for name in [name for name in cache if name not in chosen and name not in descendants and name not in older]:
                del cache[name]
        for name in sorted(chosen):
            self._fold(name, unreadable)
        for name in sorted(older):
            self._fold(name, [])  # an older run that cannot be read is skipped, never reported
        child_sessions: dict[str, list[str]] = {}
        family: dict[str, list[tuple[dict, ...]]] = {}
        delivered: dict[str, list[DeliveryRerun]] = {}
        proofs: dict[str, tuple[bool, str]] = {}
        for name in sorted(chosen):
            found = self._proof(name, self._tails[name].events if name in self._tails else (), unreadable)
            if found is not None:
                proofs[name] = found
        for name, root in sorted(descendants.items()):
            events = self._child_events(name, unreadable)
            if root in chosen or root in older:
                family.setdefault(root, []).append(events)
            if root in chosen:
                child_sessions.setdefault(root, []).extend(
                    event["session"] for event in events
                    if event["event"] in ("session_starting", "session_resuming", "session_answered"))
            delivered.setdefault(root, []).extend(self._delivery_reruns(name, events, unreadable))
            found = self._proof(name, events, unreadable)
            if found is not None and root in chosen:
                proofs[root] = found
        child_reruns: dict[str, list[DeliveryRerun]] = {}
        for root in sorted(delivered, key=lambda root: (newest[issue_of[root]][1], root)):
            # an earlier delivery of the issue counts for the run the poll shows, as the delivery's one rerun of a head
            child_reruns.setdefault(newest[issue_of[root]][1], []).extend(_one_per_head(delivered[root]))
        for name in chosen:
            if name in self._states:
                known = self._states[name].sessions
                measured = proofs.get(name)
                self._states[name] = replace(
                    self._states[name], delivery_reruns=tuple(child_reruns.get(name, ())),
                    tracker=run_tracker(self._documents[name]),
                    tests_measured=measured[0] if measured else None, tests_reason=measured[1] if measured else None,
                    sessions=known + tuple(dict.fromkeys(
                        session for session in child_sessions.get(name, ()) if session not in known)))
        states = sorted((self._states[name] for name in chosen if name in self._states),
                        key=lambda state: (state.project, state.issue))
        earlier = sorted((self._states[name] for name in older if name in self._states),
                         key=lambda state: (state.project, state.issue, state.run))
        shown = {state.run: tuple(sorted((event for part in (self._tails[state.run].events, *family.get(state.run, ()))
                                          for event in part), key=lambda event: parse_rfc3339_utc(event["at"])))
                 for state in (*states, *earlier) if state.run in self._tails}
        roots = {state.run: tuple(self._tails[state.run].events) for state in (*states, *earlier) if state.run in self._tails}
        return EnginePoll(tuple(states), tuple(sorted(unreadable)), shown, roots, tuple(earlier))

    def _names(self) -> list[str]:
        try:
            with os.scandir(self._root) as entries:
                return sorted(entry.name for entry in entries
                              if engine_ledger.RUN_ID_RE.match(entry.name) and entry.is_dir())
        except FileNotFoundError:
            return []

    def _document(self, name: str, unreadable: list[tuple[str, str]]) -> dict | None:
        if name not in self._documents:
            try:
                document = engine_ledger.read_run(self._root / name)
            except LedgerError as error:
                if (self._root / name).is_dir():
                    unreadable.append((name, str(error)))
                return None
            if engine_ledger.RUN_ID_RE.match(name).group(1) != str(document["issue"]):  # type: ignore[union-attr]
                return None
            self._documents[name] = document
        return self._documents[name]

    def _fold(self, name: str, unreadable: list[tuple[str, str]]) -> None:
        run_dir = self._root / name
        try:
            events = self._events(name, run_dir / EVENTS_NAME)
        except (LedgerError, OSError) as error:
            unreadable.append((name, _reason(error) if isinstance(error, OSError) else str(error)))
            return
        state = engine_ledger.read_state(engine_ledger.fold(
            self._documents[name], events, self._alive, engine_ledger.read_holder(run_dir)), events,
            not self._probe or engine_ledger.lock_holder(run_dir) is not None)
        if state.stop is not None and state.stop["name"] == engine_ledger.NO_RECORD:  # its end is unrecorded: the first poll that saw it is its date (#2753)
            state = replace(state, gone_ms=self._gone.setdefault(name, int(self._clock() * 1000)))
        else:
            self._gone.pop(name, None)
        self._states[name] = state

    def _child_events(self, name: str, unreadable: list[tuple[str, str]]) -> tuple[dict, ...]:
        """A child run's events; none for a child it cannot read."""
        try:
            return self._events(name, self._root / name / EVENTS_NAME)
        except (LedgerError, OSError) as error:
            unreadable.append((name, _reason(error) if isinstance(error, OSError) else str(error)))
            return ()

    def _proof(self, name: str, events: Iterable[dict], unreadable: list[tuple[str, str]]) -> tuple[bool, str] | None:
        """The `(measured, reason)` of the run's latest stored `prove` result (P13), None when it has none or it is unreadable."""
        stored = [event for event in events if event["event"] == "result_stored" and event["step"] == PROVE]
        if not stored:
            return None
        path = self._root / name / max(stored, key=lambda event: event["visit"])["result"]
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
            measured, reason = result["measured"], result.get("reason", "")
            if type(measured) is not bool or not isinstance(reason, str):
                raise ValueError("the stored result names no measured and reason")
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            unreadable.append((name, _reason(error)))
            return None
        return measured, reason

    def _delivery_reruns(self, name: str, events: Iterable[dict],
                         unreadable: list[tuple[str, str]]) -> list[DeliveryRerun]:
        """A land attempt's reruns (P11): each `unrelated` visit graded `rerun` that the next `ci-rerun` visit graded `ok` follows."""
        if self._documents[name].get("procedure") != ATTEMPT:
            return []
        events = list(events)
        graded = {(event["step"], event["visit"]): event["outcome"] for event in events
                  if event["event"] == "outcome_graded"}
        found: list[DeliveryRerun] = []
        pending = None
        for event in events:
            if event["event"] != "step_entered":
                continue
            step, visit = event["step"], event["visit"]
            if step == UNRELATED:
                pending = visit if graded.get((step, visit)) == "rerun" else None
            elif step == CI_RERUN and pending is not None and graded.get((step, visit)) == "ok":
                path = self._root / name / "results" / f"{UNRELATED}.{pending}.json"
                pending = None
                try:
                    result = json.loads(path.read_text(encoding="utf-8"))
                    head, run, members = result["head"], result["run"], result.get("members", [])
                    if (not isinstance(head, str) or type(run) is not int
                            or not isinstance(members, list) or not all(isinstance(m, str) for m in members)):
                        raise ValueError("the stored result names no head, run and members")
                except (OSError, ValueError, KeyError, TypeError) as error:
                    unreadable.append((name, _reason(error)))
                    continue
                found.append(DeliveryRerun(head, run, tuple(members)))
        return found

    def _events(self, name: str, path: Path) -> tuple[dict, ...]:
        try:
            stat = os.stat(path)
        except FileNotFoundError:
            self._tails.pop(name, None)
            return ()
        known = self._tails.get(name)
        if known is None or known.inode != stat.st_ino or stat.st_size < known.offset:
            known = _Tail(stat.st_ino, 0, ())
        if stat.st_size == known.offset:
            self._tails[name] = known
            return known.events
        with self._opener(path) as handle:
            handle.seek(known.offset)
            data = handle.read(stat.st_size - known.offset)
        end = data.rfind(b"\n") + 1
        parsed = tuple(engine_ledger.parse_event_line(part) for part in data[:end].split(b"\n")[:-1])
        tail = _Tail(stat.st_ino, known.offset + end, known.events + parsed)
        self._tails[name] = tail
        return tail.events
