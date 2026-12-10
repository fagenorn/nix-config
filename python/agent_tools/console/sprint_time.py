"""Where a sprint's minutes went (#1795): each task's window placed in one bucket per minute, or left unplaced.

A task is one issue of a sprint. `place_task` folds four inputs into ordered, non-overlapping stretches of one bucket each
over a window `(start, end)` of aware datetimes:

- `events`: the ledger events of the shown run and its child runs (each with its `event` and RFC3339 `at`);
- `inbox`: the issue's owner inbox records, each a mapping with `waiting_since` and `answered_at` (None while open);
- `holds`: the sprint report's stated holds, each a `Hold(kind, at, until)`: `PAUSED` (a stated pause, `until` None, or a
  stated wait to its time) and `REFUSED` (a shown merge refusal, `sprints.merge_refused`), `until` None while it shows;
- `engine_alive`: whether the run's engine process lives;
- `root_events`: the shown run's own events, when `events` also carries its child runs': only the run's own last decisive event ends
  the task, never a child's `run_done` (default: `events`).

The buckets follow the row turn of `turns.sprint_turn` (ADR-console-110), so a lane's last stretch agrees with its row:

- `OWNER`: an open inbox record (a stopped run is owner time only through an open record of its issue, #2303) and the
  awaiting-look stage, except where a stop or a wait cuts it as it cuts the step stage.
- `LEAD`: only a shown merge refusal.
- `PAUSE`: a stated pause or wait, and a usage-limit wait to its `until` (or its end, when that comes first).
- `MERGE_LINE`: a `lock` wait. `WORKING_CHECKS`: a `checks` wait and the verifying and landing stages.
  `WORKING_BUILD`: the setup, planning, building and closing out stages. `WORKING_REVIEW`: plan review and final review.
- `WORKING_BUILD` also draws the sprint's activity layer (below), the manager session's and the deliveries' working time.
- `IDLE`: a `host-slot` wait, a `stop_reached` with any need but `nothing` (a retry included), from the stop to the next
  event that moves the run (`RESUMING`), and the time after a dead engine's last event. Each cuts the step stage.

Where layers overlap the lowest `LAYERS` rank wins: owner, colleague, lead, step stage, stated hold, usage-limit pause, merge line,
checks, activity, idle; every open wait and a stop cut the step stage, so they win where they did. The last stage entered (the root's or a child's) is the step stage. A task is placed from its first event
to the end of its run (a `run_done`, or a `stop_reached` with need `nothing`, as the last decisive event) or to the window's end;
the minutes before the first event and after the end are unplaced, and so is any minute no layer covers: nothing is guessed.
A live engine's open waits and stage run to the window's end, a dead engine's end at its last event. A task passed `closed`
(its run is stopped and the tracker reads its issue closed, #2357) ends at its last event unless its run ended earlier, so
no idle or owner time accrues after it; the time already worked stays.

A pause stretch also carries the deadline its stated wait or usage limit names (`Stretch.until`), whole even where the window's end clips the stretch.

`TaskTime` holds the stretches, the minutes per bucket (every one of `BUCKETS`, zero when empty) and the `unplaced` minutes;
the two sum to the window's minutes. `unknown` is the part of `unplaced` inside the task's own span: the minutes from its first
event (or the window start) to its end (or the window end) that no layer places. `unplaced` also counts the minutes before the
first event and after the end, which are no gap in what was seen, so `unknown` never does. `sprint_minutes` sums tasks and `sprint_lane` gives the sprint's per-minute bucket,
the best-ranked of its tasks (the earlier task on a tie). Nothing is stored: all of it is derived on each view.

The activity layer (`L_ACTIVE`, #2399) belongs to the sprint, not to a task: `sprint_lane(tasks, active)` resolves the given
`(start, end)` intervals, clipped to the window when one is passed, together with the tasks' segments. The intervals come from
recorded session and delivery rows (`console/activity.py`), never from sampling. It ranks just above idle and is drawn as working time
(`WORKING_BUILD`), so a stopped run with no card reads working while its manager session works or a delivery moves, and it also
fills minutes no task places; it never beats owner, lead, a step stage, a stated hold, the usage-limit pause, the merge line or
checks. The colleague layer (`L_COLLEAGUE`) also belongs to the sprint: `sprint_lane(tasks, active, window, colleague)` resolves `(start, end)` intervals, clipped
to the window, drawn as `COLLEAGUE` (waiting on the person who started the sprint) right after the owner's rank, so the lane follows the row turn (ADR-console-110,
ADR-console-118). `colleague_intervals(waits, now)` turns each wait's `(since, end)` (end None while open) into such an interval, cut at the earliest of its end,
`since + held_checks.TO_OWNER_AFTER_MS` (the handover to the owner) and `now`; the minutes after that keep whatever bucket they have. `lane_unknown` gives the minutes inside the tasks' spans (`TaskTime.span`) that the lane places nowhere, each once, so the spend page's
not-known figure never overlaps its placed minutes. `lane_minutes` gives a lane's minutes per bucket, each minute once: a sprint's idle hours count the lane, not its tasks'
sum, so two runs idle together are idle once (this replaces ADR-console-110's "a sprint sums its tasks" for the sentences).
"""
from datetime import datetime, timedelta
from typing import Iterable, Mapping, NamedTuple, Sequence

from agent_tools.canonical import parse_rfc3339_utc
from agent_tools.delivery.engine_ledger import last_decisive

WORKING_BUILD, WORKING_REVIEW, WORKING_CHECKS = "working-build", "working-review", "working-checks"
MERGE_LINE, OWNER, LEAD, IDLE, PAUSE = "merge-line", "owner", "lead", "idle", "pause"
COLLEAGUE = "colleague"
BUCKETS = (WORKING_BUILD, WORKING_REVIEW, WORKING_CHECKS, MERGE_LINE, OWNER, LEAD, IDLE, PAUSE, COLLEAGUE)

PAUSED, REFUSED = "paused", "refused"  # the kinds of a `Hold`

# The layers, best rank first: owner, colleague, lead, step stage, stated hold, usage-limit pause, merge line, checks, activity, idle. The step
# stage is cut by every open wait and by a stop, so those still win where they did (#2303, ADR-console-110).
L_OWNER, L_COLLEAGUE, L_LEAD, L_STEP, L_STATED, L_USAGE, L_MERGE, L_CHECKS, L_ACTIVE, L_IDLE = range(10)
LAYERS = ("owner", "colleague", "lead", "step", "stated", "usage-limit", "merge-line", "checks", "active", "idle")

STAGE_BUCKET = {"setup": WORKING_BUILD, "planning": WORKING_BUILD, "building": WORKING_BUILD,
                "closing out": WORKING_BUILD, "plan review": WORKING_REVIEW, "final review": WORKING_REVIEW,
                "verifying": WORKING_CHECKS, "landing": WORKING_CHECKS}
AWAITING_LOOK = "awaiting look"
# The events that show a stopped run moving again.
RESUMING = frozenset(("run_continued", "run_reloaded", "step_entered", "session_starting", "session_resuming",
                      "process_started", "wait_started"))
NOTHING = "nothing"


class Hold(NamedTuple):
    """A hold the sprint's report states: `kind` (`PAUSED` or `REFUSED`), from `at` to `until` (None: while it shows)."""

    kind: str
    at: str
    until: str | None


class Stretch(NamedTuple):
    """One bucket over `[start, end)`; `until` is the deadline a pause states (a stated wait's time, a usage limit's), kept
    whole when it lies past `end` (a window's end or now clips the stretch, never the deadline). `open` marks the stretch that
    runs to the window's end, now: the view then gives no end and no length for it, and the page draws both from its own clock."""

    bucket: str
    start: datetime
    end: datetime
    until: datetime | None = None
    open: bool = False


class Segment(NamedTuple):
    """A stretch with the layer rank that placed it."""

    rank: int
    bucket: str
    start: datetime
    end: datetime
    until: datetime | None = None


class TaskTime(NamedTuple):
    """A task's placed stretches, its minutes per bucket, its unplaced minutes and the ranked segments behind the stretches."""

    stretches: list[Stretch]
    minutes: dict[str, float]
    unplaced: float
    segments: list[Segment]
    unknown: float = 0.0  # the unplaced minutes inside the task's own span, never the ones before its first event or after its end
    span: tuple[datetime, datetime] | None = None  # the task's own span clipped to the window, None when it has none


def _time(value: str) -> datetime:
    return parse_rfc3339_utc(value)


def _later(first: datetime | None, second: datetime | None) -> datetime | None:
    return second if first is None else first if second is None else max(first, second)


def _resolve(intervals: Sequence[Segment]) -> list[Segment]:
    """The segments over the intervals' endpoints, each with the best-ranked (first on a tie) interval covering it."""
    points = sorted({p for i in intervals for p in (i.start, i.end)})
    found: list[Segment] = []
    for start, end in zip(points, points[1:]):
        covering = [i for i in intervals if i.start <= start and end <= i.end]
        if covering:
            best = min(covering, key=lambda i: i.rank)
            if found and found[-1].end == start and (found[-1].rank, found[-1].bucket) == (best.rank, best.bucket):
                found[-1] = found[-1]._replace(end=end, until=_later(found[-1].until, best.until))
            else:
                found.append(Segment(best.rank, best.bucket, start, end, best.until))
    return found


def _stretches(segments: Iterable[Segment]) -> list[Stretch]:
    """The segments' buckets, adjacent equal buckets joined."""
    found: list[Stretch] = []
    for segment in segments:
        if found and found[-1].end == segment.start and found[-1].bucket == segment.bucket:
            found[-1] = found[-1]._replace(end=segment.end, until=_later(found[-1].until, segment.until))
        else:
            found.append(Stretch(segment.bucket, segment.start, segment.end, segment.until))
    return found


def _subtract(intervals: list[tuple[datetime, datetime]], cuts: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    for cut_start, cut_end in cuts:
        kept = []
        for start, end in intervals:
            if cut_end <= start or end <= cut_start:
                kept.append((start, end))
                continue
            if start < cut_start:
                kept.append((start, cut_start))
            if cut_end < end:
                kept.append((cut_end, end))
        intervals = kept
    return intervals


def _ended(events: Sequence[Mapping]) -> datetime | None:
    """When the run ended: its last decisive event is a `run_done` or a stop with need `nothing`."""
    last = last_decisive(events)
    if last is not None and (last["event"] == "run_done"
                             or (last["event"] == "stop_reached" and last.get("need") == NOTHING)):
        return _time(last["at"])
    return None


def _layers(events: Sequence[Mapping], inbox: Iterable[Mapping], holds: Iterable[Hold], engine_alive: bool,
            ended: datetime | None, window_end: datetime) -> list[Segment]:
    """Every layer's intervals, unclipped. Owner-side intervals run to the window's end while open; a dead engine's
    steps and waits end at its last event, where its idle tail starts."""
    last = _time(events[-1]["at"])
    horizon = ended or (window_end if engine_alive else last)
    open_end = window_end
    found: list[Segment] = []

    def add(rank: int, bucket: str, start: datetime, end: datetime, until: datetime | None = None) -> None:
        if start < end:
            found.append(Segment(rank, bucket, start, end, until))

    for record in inbox:
        add(L_OWNER, OWNER, _time(record["waiting_since"]),
            _time(record["answered_at"]) if record.get("answered_at") else open_end)
    for hold in holds:
        rank, bucket = (L_LEAD, LEAD) if hold.kind == REFUSED else (L_STATED, PAUSE)
        stated = _time(hold.until) if hold.until else None
        add(rank, bucket, _time(hold.at), stated or open_end, stated if bucket == PAUSE else None)

    stage: tuple[datetime, str] | None = None
    stages: list[tuple[datetime, datetime, str]] = []
    stop_since: datetime | None = None
    waits: list[tuple[str, datetime, datetime | None]] = []  # (wait, started, until) while open
    cuts: list[tuple[datetime, datetime]] = []  # where a wait or a stop takes the step stage's place

    def stop_ends(since: datetime, end: datetime) -> None:
        add(L_IDLE, IDLE, since, end)
        cuts.append((since, end))

    def close_wait(index: int, end: datetime) -> None:
        wait, started, until = waits.pop(index)
        if wait == "usage-limit":
            end = min(end, until) if until else end
            add(L_USAGE, PAUSE, started, end, until)
        elif wait == "lock":
            add(L_MERGE, MERGE_LINE, started, end)
        elif wait == "checks":
            add(L_CHECKS, WORKING_CHECKS, started, end)
        else:
            add(L_IDLE, IDLE, started, end)
        cuts.append((started, end))

    for event in events:
        kind, when = event["event"], _time(event["at"])
        if stop_since is not None and kind in RESUMING:
            stop_ends(stop_since, when)
            stop_since = None
        if kind == "step_entered":
            if stage is not None:
                stages.append((stage[0], when, stage[1]))
            stage = (when, event["stage"])
        elif kind == "wait_started":
            until = event.get("until")
            waits.append((event["wait"], when, _time(until) if until else None))
        elif kind == "wait_ended":
            index = next((i for i, w in enumerate(waits) if w[0] == event["wait"]), None)
            if index is not None:
                close_wait(index, when)
        elif kind in ("run_continued", "run_reloaded"):
            while waits:
                close_wait(0, when)
        elif kind == "stop_reached" and event.get("need") != NOTHING and stop_since is None:
            stop_since = when
    if stop_since is not None:
        stop_ends(stop_since, open_end)
    while waits:
        close_wait(0, horizon)
    if stage is not None:
        stages.append((stage[0], open_end if stage[1] == AWAITING_LOOK else horizon, stage[1]))
    for start, end, name in stages:
        if name == AWAITING_LOOK:
            for part in _subtract([(start, end)], cuts):
                add(L_OWNER, OWNER, *part)
        elif name in STAGE_BUCKET:
            for part in _subtract([(start, end)], cuts):
                add(L_STEP, STAGE_BUCKET[name], *part)
    if ended is None and not engine_alive:
        add(L_IDLE, IDLE, last, window_end)
    return found


def _clip(intervals: Iterable[Segment], start: datetime, end: datetime) -> list[Segment]:
    return [i._replace(start=max(i.start, start), end=min(i.end, end)) for i in intervals
            if max(i.start, start) < min(i.end, end)]


def _minutes(segments: Iterable[Segment]) -> dict[str, float]:
    totals = dict.fromkeys(BUCKETS, 0.0)
    for segment in segments:
        totals[segment.bucket] += (segment.end - segment.start).total_seconds() / 60
    return totals


def place_task(events: Sequence[Mapping], inbox: Iterable[Mapping], holds: Iterable[Hold], engine_alive: bool,
               window: tuple[datetime, datetime], root_events: Sequence[Mapping] | None = None,
               closed: bool = False) -> TaskTime:
    """One task's time over `window`: see the module docstring. No event leaves every minute unplaced.
    A `closed` task (its stopped run's issue reads closed) with no end of its own ends at its last event."""
    start, end = window
    total = (end - start).total_seconds() / 60
    ordered = sorted(events, key=lambda e: _time(e["at"]))
    if not ordered:
        return TaskTime([], dict.fromkeys(BUCKETS, 0.0), total, [])
    ended = _ended(ordered if root_events is None else sorted(root_events, key=lambda e: _time(e["at"])))
    if ended is None and closed:
        ended = _time(ordered[-1]["at"])
    span_start, span_end = max(_time(ordered[0]["at"]), start), min(ended or end, end)
    layers = _layers(ordered, inbox, holds, engine_alive, ended, end)
    segments = _resolve(_clip(layers, span_start, span_end)) if span_start < span_end else []
    minutes = _minutes(segments)
    span = (span_end - span_start).total_seconds() / 60 if span_start < span_end else 0.0
    return TaskTime(_stretches(segments), minutes, total - sum(minutes.values()), segments, span - sum(minutes.values()),
                    (span_start, span_end) if span_start < span_end else None)


def sprint_minutes(tasks: Sequence[TaskTime]) -> tuple[dict[str, float], float, float]:
    """The sprint's minutes per bucket, its unplaced minutes and its unknown minutes: the sum of its tasks'."""
    return ({bucket: sum(task.minutes[bucket] for task in tasks) for bucket in BUCKETS},
            sum(task.unplaced for task in tasks), sum(task.unknown for task in tasks))


def colleague_intervals(waits: Iterable[tuple[datetime, datetime | None]], now: datetime) -> list[tuple[datetime, datetime]]:
    """The `(start, end)` intervals a colleague was waited on: each wait's `since` to the earliest of its end (None while open),
    the handover `TO_OWNER_AFTER_MS` after `since`, and `now`; a wait that leaves no minute is dropped."""
    from agent_tools.console.held_checks import TO_OWNER_AFTER_MS  # held_checks reaches sprints, which imports this module
    handover = timedelta(milliseconds=TO_OWNER_AFTER_MS)
    cut = [(since, min(end, since + handover, now) if end is not None else min(since + handover, now)) for since, end in waits]
    return [(start, end) for start, end in cut if start < end]


def sprint_lane(tasks: Sequence[TaskTime], active: Iterable[tuple[datetime, datetime]] = (),
                window: tuple[datetime, datetime] | None = None,
                colleague: Iterable[tuple[datetime, datetime]] = ()) -> list[Stretch]:
    """The sprint's lane: each minute takes the best-ranked bucket among its tasks (the earlier task on a tie) and the `active`
    `(start, end)` intervals (clipped to `window` when given), which draw `WORKING_BUILD` at the activity rank, above idle only;
    the `colleague` intervals (clipped the same way) draw `COLLEAGUE` at the colleague rank; a minute nothing places has no stretch."""
    segments = [segment for task in tasks for segment in task.segments]
    for rank, bucket, intervals in ((L_ACTIVE, WORKING_BUILD, active), (L_COLLEAGUE, COLLEAGUE, colleague)):
        for start, end in intervals:
            if window is not None:
                start, end = max(start, window[0]), min(end, window[1])
            if start < end:
                segments.append(Segment(rank, bucket, start, end))
    found = _stretches(_resolve(segments))
    if window is not None:
        found = [stretch._replace(open=True) if stretch.end == window[1] else stretch for stretch in found]
    return found


def lane_unknown(tasks: Sequence[TaskTime], stretches: Iterable[Stretch]) -> float:
    """The minutes inside any of the tasks' own spans (`TaskTime.span`) that the sprint's lane places nowhere: each minute once, so
    parallel tasks unknown together are unknown once and a minute the lane places (its activity included) is not unknown."""
    merged: list[tuple[datetime, datetime]] = []
    for start, end in sorted(task.span for task in tasks if task.span is not None):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    gaps = _subtract(merged, [(stretch.start, stretch.end) for stretch in stretches])
    return sum((end - start).total_seconds() for start, end in gaps) / 60


def lane_minutes(stretches: Iterable[Stretch]) -> dict[str, float]:
    """A lane's minutes per bucket (every one of `BUCKETS`, zero when empty), each minute counted once: a lane's stretches
    never overlap, so this is the sprint's time where `sprint_minutes` would sum its tasks' overlapping minutes."""
    totals = dict.fromkeys(BUCKETS, 0.0)
    for stretch in stretches:
        totals[stretch.bucket] += (stretch.end - stretch.start).total_seconds() / 60
    return totals
