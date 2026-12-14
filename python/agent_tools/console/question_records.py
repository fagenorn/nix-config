"""The records document of one project: the file a project question session reads (#1271, ADR-console-089).

Why. A project question ("what did this project spend", "why did the run fail") is answered by a
read-only session (project_question.py). Its own tools reach only the project's files, so the console
hands it the console's own records of that one project as one JSON document. This module builds that
document from rows and states the caller already holds; it reads no clock, file or environment, so
the same arguments give the same document.

Shape. `project_records(project_id, *, root, events, spend, spend_state, live_runs, sprint_states, inbox,
written_at)` returns the dict below, every key always present, and `encode` writes it as
`json.dumps(records, indent=1, sort_keys=True, ensure_ascii=False)` plus a newline. A `<figure>` is
`figure(tokens)`: `{"tokens", "dollars", "approximate"}`, and every "tokens, dollars, approximate"
below is a figure merged into its entry.

    {"status": <the status part, written first>,
     "project_id", "written_at",
     "spend_state": "reading" | "read" | "unreadable", "spend_state_note": SPEND_STATE_NOTE,
     "spend": null | {"note": SPEND_NOTE, "first_day", "last_day",
         "days":    [{"day", tokens...}],          # every day of the view, oldest first
         "runs":    [{"run_id", "issues": [int], tokens..., "phases": {<phase>: <figure>},
                      "days": {<day>: <figure>}}],  # tokens above 0, most tokens first, then run id
         "issues":  [{"issue", tokens..., "runs": [id], "shared_runs": [id]}],
         "sprints": [{"sprint_id", "title", tokens..., "phases": {<phase>: <figure>}}]},
     "sprints":     [{"sprint_id", "title", "goal", "stated_at", "ended_at", "stop_reason",
                      "report": null | {"at", "status", "phase", "next_step",
                                        "issues": [{"issue", "status"}]},
                      "closing": null | {"at", "first_line", "issues": [{"issue", "status"}]}}],
     "deliveries":  [{"run_id", "session_id", "first_seen_at", "last_seen_at", "moved_at", "live",
                      "issues": [{"issue", "stage"}]}],     # newest row first
     "activations": [{"commit", "state", "started_at", "finished_at", "reason", "next_step"}],
     "held_checks": [{"key", "issue", "reason", "kind", "question", "detail", "waiting_since",
                      "answered", "answered_at", "wait"}],
     "transcripts": null | {"note": TRANSCRIPTS_NOTE, "first_at", "last_at", "runs", "agents",
         "scripts": [{"script", "runs", "agents", "messages", "tool_calls", "seconds", tokens...}],
         "phases":  [{"phase", "agents", "messages", "tool_calls", "seconds", tokens...}],
         "issues":  [{"issue", "runs", "shared_runs", "seconds", tokens...,
                      "phases": {<phase>: {"seconds", tokens...}}}]}}

Status part (#2784, ADR-console-151). `project_records(..., status=part)` holds the part `status_part` builds
when the caller passes one, and `encode` writes it as the first top-level member, ahead of the sorted rest, so a
session reads it whole and first. It is `{"gathered_at", "releases", "production", "building", "waiting"}`:
`releases` is `{"items": [{tag, name, published_at, url}], "omitted"}` or `{"state": "unreadable", "reason"}`;
`production` is `"not_declared"` or `{"items": [<the console's own read of each declared route: id, state `ok`
with its output or `failed` with its reason, at>], "omitted"}`; `building` holds the `deliveries` that are live
(run id, times, issues with their stages) and the `sprints` not ended (with their latest report); `waiting` holds
the asker's open `cards` and the `held_checks` not answered, each with its date (`wait_until` for a check that waits
on a time). Each of those lists is `{"items", "omitted"}`, cut to `STATUS_COUNTS` and every string to a byte cap (its size as JSON writes it, an escape counted)
with `CUT_MARK` at its end, so the encoded part stays under `STATUS_MAX_BYTES` and `STATUS_MAX_LINES`, well below
what one Read returns whole. `status_part` is pure: it reads no clock, file or environment, and a `guest`'s part
passes the same scrub as the rest of a guest's file (a sprint's `stop_reason` is `GUEST_STOP_REASON`, no `dollars`).

`transcripts` is the optional deep part (#1274): `project_records(..., transcripts=runs)` takes the
`RunDigest`s `transcript_digest.project_runs` read for the project and `transcripts_part` aggregates
them; without `transcripts` the key is present and null and every other part is unchanged. The part
holds counts, seconds and token figures only, never a run id, label, session id, path or transcript
text. `scripts` are ordered by most tokens then script, `phases` by most seconds then phase and
`issues` by most seconds then issue. A script's seconds sum its runs' wall seconds, a phase's sum its
agent-seconds, and an issue's `runs` and figures count only the runs that delivered it alone, its
`shared_runs` the runs that named it with others (the rule of the spend part).

Transcript window. `owner_since(events, project_id, root)` is None when no earlier owner of `root` left
it, else the ISO date of the day after the last day not counted: the UTC date of the row at which that
owner left, or the day before the project's own next registration of `root` after that row when it is
later (a predecessor who kept working there between the two is never counted); the spend part excludes
the same days. The caller starts the transcript read at the later of that
date and 30 days ago. `run_issues(events, project_id)` is the run id to sorted issues mapping of the
project's own delivery rows, the one the spend part and the transcript join share.

Ownership of a path (ADR-console-089). A checkout path can be registered to another project later,
and the activation rows name a path and the spend view is attributed by today's registry, so neither
says who owned the path when it was observed. The rows' registrations are folded in `seq` order
(`project.registered` carries the root, `project.unregistered` ends it): the newest row at which a
project other than `project_id` stopped owning `root` is its predecessor's end. Activation rows at or
before that `seq` are not counted, and neither are spend days up to and including that row's UTC date
(a day shared with a predecessor is not counted, so a figure is never the predecessor's), and, when `project_id`
registered `root` after that row, up to and including the day before that registration if later
(`_excluded_through`, shared with `owner_since`); `days` still
lists those days, with zero figures. Retention keeps the newest activation rows whatever their age, so it
keeps every registration row (`event_log`, #1271) and the unregistration that ends one: the evidence
of who owned a path lasts as long as the activation rows that name it. A registration row from before that
rule may already be gone from an older log; an activation row at or before the seq of `project_id`'s own
earliest retained registration at `root` is not counted either, since the project cannot have owned the path
before it was registered there. With neither bound nothing is dropped.

Scope (ADR-console-089). Every section holds only rows, keys and ids of `project_id`. A `delivery.seen` row counts
only when its project column is `project_id`. The activation rows have no project column, so one
counts only when its payload's `root` equals `root`. A sprint counts only when its `project_id` is
`project_id`, an inbox record only when `key[0]` is. The spend figures come only from
`day["project"][project_id]` and `day["project_items"][project_id]`, because a run id is unique only
within a project; a run id another project also uses never adds to these figures. An issue's tokens
sum only the runs whose issues are exactly that one issue; the runs that named it with others are its
`shared_runs`. A run's `issues` are the sorted union of the issues the project's delivery rows name
for that run id under any session, `[]` when none is retained. A run id that is credential-shaped
(`project_question.credential_shaped`, #1272) is shown as `RUN_WITHHELD` in `runs` and in an issue's
`runs` and `shared_runs`, and in a delivery's `run_id` and `session_id`, its figures kept, because the id is the
name of a directory in the transcript tree. `spend` is None when the view is None
or the records are a guest's (`guest=True`, #2625, ADR-console-136), and the rest is still written. The caller passes the view as it stands and never waits for a read
(ADR-console-128, #2606), so `spend_state` (the service's word, as in the console view) is written
beside `spend` and `SPEND_STATE_NOTE` tells the session that `reading` means spend is not read yet and
`unreadable` that the transcripts could not be read, never that nothing was spent. The `transcripts` part holds only what the
`RunDigest`s it is given hold, which `transcript_digest` read for `project_id` alone.

Deliveries. The rows are walked in `seq` order and parsed by `deliveries.delivery_states`; a row that
gives no state is skipped. A run is one `(session_id, run_id)`; its state is its last row's, and its
`first_seen_at` and `last_seen_at` are the `at` of its first and last row. `live` (ADR-console-089) is
`(session_id, run_id) in live_runs`, the service's own answer from its current fold and its sessions,
never inferred from the rows (a run of an ended session never gets a `delivery.gone` row). Any other
recorded run is listed with `live` false and its last stage.

Activations (ADR-console-089). The rows of the project's root, in `seq` order, folded as `activation_run.fold`
does: a started row opens an entry `running`; a finished row with a bool `ok` settles the newest open
entry of its commit as `activated` or `failed`, or opens a settled one with `started_at` None. They
are the console's record of why a production run failed. Newest first.

Held checks. An inbox item whose `reason` starts with `HELD_PREFIX` or equals `inbox.REVIEW_REASON`;
a tracker `decision` item is not one. `waiting_since` and `answered_at` are the `InboxRecord`'s own
attributes. Ordered by `(waiting_since, key)`.

Sections (ADR-console-089). `SECTIONS` names the six top-level members a session reads alone, `status` first, in the
order the prompt lists them; `DEEP_SECTIONS` adds `transcripts`, which only a deeper question's prompt
lists. `section_lines(text, names=SECTIONS)` gives, for each of `names` that `encode` wrote as a
top-level member of `text`, `(offset, limit)` for Read: `offset` is the 1-based number of the line that
starts the member (exactly one space, then `"<name>": `) and `limit` the lines up to, not including, the
next top-level member or the closing brace. Lines are counted by `text.split("\n")`, never
`splitlines()`: `encode` keeps U+2028, U+2029 and U+0085 raw inside a string and Read counts only LF.
It reads no JSON, never raises for any `str`, and gives a name that is not present no key.

Whole console (ADR-console-138). `console_records` writes one document for the All projects choice: the
top-level `written_at`, `view_at` and `CONSOLE_SECTIONS`, each section a flat list whose entries carry
`project_id`, with no spend and no transcripts member. See its docstring.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING

from agent_tools.console import deliveries, inbox as inbox_module, spend as spend_module, sprints
from agent_tools.console.event_log import (
    ACTIVATION_FINISHED, ACTIVATION_STARTED, PROJECT_REGISTERED as REGISTERED, PROJECT_UNREGISTERED, Event)

if TYPE_CHECKING:
    from agent_tools.console.transcript_digest import PhaseFigures, RunDigest
    from agent_tools.console.view import InboxRecord

HELD_PREFIX = "verify-"
RUN_WITHHELD = "(run id withheld)"
SPEND_NOTE = (
    "Tokens sum input, cache writes, cache reads and output; dollars are estimates at API list "
    "prices. A run's spend counts once, under that run; an issue's tokens count only the runs that "
    "delivered that issue alone, and shared_runs lists the runs that delivered it with other issues.")
SPEND_STATE_NOTE = (
    "spend is null when the console has no figures. spend_state says why: reading means spend is not read yet "
    "(the first read has not finished), unreadable means the transcripts could not be read, and read means the "
    "figures are the console's own. A null spend is never zero spend and never means nothing was spent.")
TRANSCRIPTS_NOTE = (
    "Counts, seconds and token figures read from this project's delivery transcripts; no "
    "transcript text is included. The window starts at the later of 30 days ago and the day the "
    "project began to hold its checkout. Seconds of a phase are agent-seconds, those of a run or "
    "an issue are wall seconds. An issue counts only the runs that delivered it alone; "
    "shared_runs counts the runs that named it with others.")


def _earlier_owner_left(rows: Iterable[Event], project_id: str, root: str) -> Event | None:
    """The newest row at which a project other than `project_id` stopped owning `root`, else None.

    The rows are folded in `seq` order into each project's registered root: a registration of another
    project under a different root, or its unregistration, while it held `root` ends its ownership; an
    unregistration names the root it ended in its payload, else the root the fold holds for the project.
    A registration names only the new root, so when retention pruned the registration that put the
    other project at `root`, its move away is told only by being the newest registration of another
    project under a different root before `project_id`'s own earliest registration at `root`, and only
    when an activation row of `root` precedes that registration: nothing else shows that anyone held
    `root` first, and without it a project registered after another owes that one nothing.
    """
    roots: dict[str, str] = {}
    left = None
    moved = before_own = None
    own_seen = root_used = False
    for event in rows:
        other = event.project
        if event.kind in (ACTIVATION_STARTED, ACTIVATION_FINISHED):
            root_used = root_used or (isinstance(event.payload, dict) and event.payload.get("root") == root)
        if event.kind == REGISTERED and isinstance(other, str):
            now = event.payload.get("root") if isinstance(event.payload, dict) else None
            if other != project_id and roots.get(other) == root and now != root:
                left = event
            if other != project_id and isinstance(now, str) and now != root:
                moved = event
            elif other == project_id and now == root and not own_seen:
                own_seen, before_own = True, moved if root_used else None
            if isinstance(now, str):
                roots[other] = now
        elif event.kind == PROJECT_UNREGISTERED and isinstance(other, str):
            named = event.payload.get("root") if isinstance(event.payload, dict) else None
            if other != project_id and (named if isinstance(named, str) and named else roots.get(other)) == root:
                left = event
            roots.pop(other, None)
    return left or before_own


def _owned_since(rows: Iterable[Event], project_id: str, root: str) -> int:
    """The `seq` of `project_id`'s earliest retained registration at `root`, else 0."""
    for event in rows:
        if (event.kind == REGISTERED and event.project == project_id
                and isinstance(event.payload, dict) and event.payload.get("root") == root):
            return event.seq
    return 0


def run_issues(events: Iterable[Event], project_id: str) -> dict[str, tuple[int, ...]]:
    """Each run id to the sorted union of the issues the project's own delivery rows name for it."""
    found: dict[str, set[int]] = {}
    for event in sorted(events, key=lambda event: event.seq):
        if event.kind != deliveries.DELIVERY_SEEN or event.project != project_id:
            continue
        for state in deliveries.delivery_states([event]).values():
            found.setdefault(state.run_id, set()).update(i.issue for i in state.issues)
    return {run: tuple(sorted(issues)) for run, issues in found.items()}


def _excluded_through(rows: Sequence[Event], project_id: str, root: str) -> str | None:
    """The last UTC date, `YYYY-MM-DD`, whose days are not counted for `project_id` at `root`, else None.

    That is the date of the row at which an earlier owner left `root`, or, when `project_id` registered
    `root` after that row, the day before that registration if later: the days between the two are
    nobody's known days at `root`, so a predecessor's later work there is never counted. The day of the
    registration itself counts for `project_id`.
    """
    left = _earlier_owner_left(rows, project_id, root)
    if left is None:
        return None
    through = left.at[:10]
    for event in rows:
        if (event.seq > left.seq and event.kind == REGISTERED and event.project == project_id
                and isinstance(event.payload, dict) and event.payload.get("root") == root):
            before = (date.fromisoformat(event.at[:10]) - timedelta(days=1)).isoformat()
            return max(through, before)
    return through


def owner_since(events: Iterable[Event], project_id: str, root: str) -> str | None:
    """The ISO date after the last day not counted for `project_id` at `root`, when an earlier owner left it."""
    through = _excluded_through(sorted(events, key=lambda event: event.seq), project_id, root)
    return None if through is None else (date.fromisoformat(through) + timedelta(days=1)).isoformat()


def figure(tokens: spend_module.Tokens) -> dict:
    return {"tokens": tokens.input + tokens.cache_write + tokens.cache_read + tokens.output,
            "dollars": round(tokens.dollars, 2), "approximate": tokens.approximate}


def encode(records: Mapping) -> str:
    """The records as JSON text: `status`, when present, as the first top-level member, the rest sorted."""
    rest = {name: value for name, value in records.items() if name != STATUS}
    text = json.dumps(rest, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    if STATUS not in records:
        return text
    member = json.dumps({STATUS: records[STATUS]}, indent=1, ensure_ascii=False)[1:-2]  # " "status": ..." without braces
    return "{" + member + (",\n" + text[2:] if rest else "\n}\n")


STATUS = "status"
SECTIONS = (STATUS, "spend", "sprints", "deliveries", "activations", "held_checks")
DEEP_SECTIONS = (*SECTIONS, "transcripts")
_MEMBER = re.compile(r' "([^"]+)": ')


def section_lines(text: str, names: Sequence[str] = SECTIONS) -> dict[str, tuple[int, int]]:
    lines = text.split("\n")
    found: dict[str, tuple[int, int]] = {}
    opened: tuple[str, int] | None = None
    for number, line in enumerate(lines, 1):
        if opened is not None and (line.startswith(' "') or line == "}"):
            name, start = opened
            if name in names:
                found[name] = (start, number - start)
            opened = None
        if opened is None and (match := _MEMBER.match(line)):
            opened = (match.group(1), number)
    return found


def _total(parts: Iterable[spend_module.Tokens]) -> spend_module.Tokens:
    total = spend_module.Tokens()
    for part in parts:
        total += part
    return total


def _ranked(entries: list[dict], name: str) -> list[dict]:
    return sorted(entries, key=lambda entry: (-entry["tokens"], entry[name]))


def _item_phases(day: Mapping, project_id: str, kind: str) -> dict:
    items = day.get("project_items", {}).get(project_id, {}).get(kind, {})
    return {item: {phase: spend_module.Tokens(**wire) for phase, wire in phases.items()}
            for item, phases in items.items()}


def _shown_run(run: str) -> str:
    """A run or session id as the document shows it: a credential-shaped one, a directory's name, is withheld."""
    from agent_tools.console.project_question import credential_shaped  # a cycle at import time only
    return RUN_WITHHELD if credential_shaped(run) else run


def _spend(project_id: str, view: Mapping, run_issues: Mapping[str, list[int]],
           sprint_states: Mapping[str, sprints.SprintState], after_day: str | None = None) -> dict:
    days = view["days"]
    counted = [after_day is None or day["day"] > after_day for day in days]
    run_phases: dict[str, dict[str, list]] = {}
    run_days: dict[str, dict[str, list]] = {}
    sprint_phases: dict[str, dict[str, list]] = {}
    for day, kept in zip(days, counted):
        if not kept:
            continue
        for run, phases in _item_phases(day, project_id, "run").items():
            for phase, tokens in phases.items():
                run_phases.setdefault(run, {}).setdefault(phase, []).append(tokens)
                run_days.setdefault(run, {}).setdefault(day["day"], []).append(tokens)
        for sprint_id, phases in _item_phases(day, project_id, "sprint").items():
            for phase, tokens in phases.items():
                sprint_phases.setdefault(sprint_id, {}).setdefault(phase, []).append(tokens)
    runs = []
    for run, phases in run_phases.items():
        total = _total(t for parts in phases.values() for t in parts)
        if figure(total)["tokens"] <= 0:
            continue
        runs.append({
            "run_id": _shown_run(run), "issues": run_issues.get(run, []), **figure(total),
            "phases": {phase: figure(_total(parts)) for phase, parts in sorted(phases.items())},
            "days": {name: figure(_total(parts)) for name, parts in sorted(run_days[run].items())}})
    runs = _ranked(runs, "run_id")
    by_issue: dict[int, dict[str, list]] = {}
    for entry in runs:
        for issue in entry["issues"]:
            by_issue.setdefault(issue, {"alone": [], "shared": []})[
                "alone" if entry["issues"] == [issue] else "shared"].append(entry)
    issues = [{"issue": issue, **figure(_total(
                  spend_module.Tokens(input=e["tokens"], dollars=e["dollars"],
                                      approximate=e["approximate"]) for e in groups["alone"])),
               "runs": [e["run_id"] for e in groups["alone"]],
               "shared_runs": [e["run_id"] for e in groups["shared"]]}
              for issue, groups in by_issue.items()]
    sprint_entries = []
    for sprint_id, phases in sprint_phases.items():
        total = _total(t for parts in phases.values() for t in parts)
        if figure(total)["tokens"] <= 0:
            continue
        state = sprint_states.get(sprint_id)
        own = state is not None and state.project_id == project_id
        sprint_entries.append({
            "sprint_id": sprint_id, "title": sprints.sprint_title(state) if own else None,
            **figure(total),
            "phases": {phase: figure(_total(parts)) for phase, parts in sorted(phases.items())}})
    names = [day["day"] for day in days]
    return {
        "note": SPEND_NOTE, "first_day": names[0] if names else None,
        "last_day": names[-1] if names else None,
        "days": [{"day": day["day"], **figure(spend_module.Tokens(
                    **(day["project"].get(project_id, spend_module.Tokens().wire()) if kept
                       else spend_module.Tokens().wire())))}
                 for day, kept in zip(days, counted)],
        "runs": runs,
        "issues": sorted(issues, key=lambda entry: (-entry["tokens"], entry["issue"])),
        "sprints": _ranked(sprint_entries, "sprint_id")}


def _without_dollars(part):
    """`part` with every `dollars` member removed at any depth (a guest's file holds no spend)."""
    if isinstance(part, dict):
        return {key: _without_dollars(value) for key, value in part.items() if key != "dollars"}
    if isinstance(part, list):
        return [_without_dollars(value) for value in part]
    return part


def transcripts_part(runs: Sequence[RunDigest], guest: bool = False) -> dict:
    """The aggregates of `runs` by script, phase and issue (see the module docstring); a `guest`'s hold no dollars."""
    part = _transcripts_part(runs)
    return _without_dollars(part) if guest else part


def _transcripts_part(runs: Sequence[RunDigest]) -> dict:
    by_script: dict[str, list] = {}
    by_phase: dict[str, list[PhaseFigures]] = {}
    by_issue: dict[int, dict[str, list]] = {}
    for run in runs:
        by_script.setdefault(run.script, []).append(run)
        for phase, figures in run.phases.items():
            by_phase.setdefault(phase, []).append(figures)
        for issue in run.issues:
            by_issue.setdefault(issue, {"alone": [], "shared": []})[
                "alone" if run.issues == (issue,) else "shared"].append(run)

    def count(figures: Iterable[PhaseFigures]) -> dict:
        figures = list(figures)
        return {"agents": sum(f.agents for f in figures), "messages": sum(f.messages for f in figures),
                "tool_calls": sum(f.tool_calls for f in figures),
                "seconds": sum(f.seconds for f in figures),
                **figure(_total(f.tokens for f in figures))}

    scripts = [{"script": script, "runs": len(group), "seconds": sum(r.seconds for r in group),
                **{k: v for k, v in count(f for r in group for f in r.phases.values()).items()
                   if k != "seconds"}}
               for script, group in by_script.items()]
    phases = [{"phase": phase, **count(group)} for phase, group in by_phase.items()]
    issues = []
    for issue, groups in by_issue.items():
        alone = groups["alone"]
        own: dict[str, list[PhaseFigures]] = {}
        for run in alone:
            for phase, figures in run.phases.items():
                own.setdefault(phase, []).append(figures)
        total = count(f for group in own.values() for f in group)
        issues.append({
            "issue": issue, "runs": len(alone), "shared_runs": len(groups["shared"]),
            "seconds": sum(r.seconds for r in alone),
            **{k: total[k] for k in ("tokens", "dollars", "approximate")},
            "phases": {phase: {k: v for k, v in count(group).items()
                               if k in ("seconds", "tokens", "dollars", "approximate")}
                       for phase, group in sorted(own.items())}})
    return {
        "note": TRANSCRIPTS_NOTE, "first_at": min((r.started_at for r in runs), default=None),
        "last_at": max((r.ended_at for r in runs), default=None), "runs": len(runs),
        "agents": sum(f.agents for r in runs for f in r.phases.values()),
        "scripts": sorted(scripts, key=lambda e: (-e["tokens"], e["script"])),
        "phases": sorted(phases, key=lambda e: (-e["seconds"], e["phase"])),
        "issues": sorted(issues, key=lambda e: (-e["seconds"], e["issue"]))}


def _pairs(rows: Iterable[tuple[int, str]]) -> list[dict]:
    return [{"issue": issue, "status": status} for issue, status in rows]


GUEST_STOP_REASON = "could not stop the manager; trying again"  # the guest page's `STOP_FAILED_TEXT`: a stop failure's reason can name a profile


def _sprint_entry(state: sprints.SprintState, guest: bool = False) -> dict:
    report, closing = state.report, state.closing
    return {
        "sprint_id": state.sprint_id, "title": sprints.sprint_title(state), "goal": state.goal,
        "stated_at": state.stated_at, "ended_at": sprints.ended_at(state),
        "stop_reason": GUEST_STOP_REASON if guest and state.stop_reason is not None else state.stop_reason,
        "report": None if report is None else {
            "at": report.at, "status": report.status, "phase": report.phase,
            "next_step": report.next_step, "issues": _pairs(report.issues)},
        "closing": None if closing is None else {
            "at": closing.at, "first_line": closing.first_line, "issues": _pairs(closing.issues)}}


def _moved_at(moved_ms: int) -> str:
    return datetime.fromtimestamp(moved_ms / 1000, timezone.utc).isoformat(timespec="seconds")


def _wire_stage(issue: deliveries.IssueStage) -> str:
    """The raw stage, or the building task's position; never the owner's display words."""
    if issue.stage == deliveries.BUILDING and issue.task is not None:
        return deliveries.stage_text(issue)
    return issue.stage


def _deliveries(rows: list[Event], live_runs: Collection[tuple[str, str]]) -> list[dict]:
    runs: dict[tuple[str, str], dict] = {}
    for event in rows:
        parsed = deliveries.delivery_states([event])
        if not parsed:
            continue
        (key, state), = parsed.items()
        entry = runs.get(key)
        runs[key] = {
            "run_id": _shown_run(state.run_id), "session_id": _shown_run(state.session_id),
            "first_seen_at": event.at if entry is None else entry["first_seen_at"],
            "last_seen_at": event.at, "moved_at": _moved_at(state.moved_ms), "live": key in live_runs,
            "issues": [{"issue": i.issue, "stage": _wire_stage(i)} for i in state.issues],
            "_seq": event.seq}
    ordered = sorted(runs.values(), key=lambda entry: -entry["_seq"])
    return [{k: v for k, v in entry.items() if k != "_seq"} for entry in ordered]


def _activations(events: Iterable[Event], root: str, after_seq: int = 0) -> list[dict]:
    entries: list[dict] = []
    for event in events:
        if event.kind not in (ACTIVATION_STARTED, ACTIVATION_FINISHED) or event.seq <= after_seq:
            continue
        payload = event.payload
        if not isinstance(payload, dict) or payload.get("root") != root:
            continue
        commit = payload.get("commit")
        if not isinstance(commit, str):
            continue
        if event.kind == ACTIVATION_STARTED:
            entries.append({"commit": commit, "state": "running", "started_at": event.at,
                            "finished_at": None, "reason": None, "next_step": None,
                            "_seq": event.seq})
            continue
        ok = payload.get("ok")
        if not isinstance(ok, bool):
            continue
        text = lambda name: payload[name] if isinstance(payload.get(name), str) else None  # noqa: E731
        settled = {"state": "activated" if ok else "failed", "finished_at": event.at,
                   "reason": text("reason"), "next_step": text("next_step"), "_seq": event.seq}
        open_entry = next((e for e in reversed(entries)
                           if e["commit"] == commit and e["state"] == "running"), None)
        if open_entry is None:
            entries.append({"commit": commit, "started_at": None, **settled})
        else:
            open_entry.update(settled)
    ordered = sorted(entries, key=lambda entry: -entry["_seq"])
    return [{k: v for k, v in entry.items() if k != "_seq"} for entry in ordered]


def _held(record: "InboxRecord") -> dict:
    item = record.item
    wait = item.get("wait")
    return {
        **{name: item.get(name) for name in ("key", "issue", "reason", "kind", "question", "detail")},
        "waiting_since": record.waiting_since, "answered": item.get("answered") is True,
        "answered_at": record.answered_at, "wait": wait if isinstance(wait, Mapping) else None}


def _is_held(item: Mapping) -> bool:
    reason = item.get("reason")
    return isinstance(reason, str) and (
        reason.startswith(HELD_PREFIX) or reason == inbox_module.REVIEW_REASON)


STATUS_MAX_BYTES = 40960
STATUS_MAX_LINES = 400
STATUS_COUNTS = {"releases": 8, "production": 6, "deliveries": 4, "delivery_issues": 4, "sprints": 2,
                 "sprint_issues": 4, "cards": 8, "held_checks": 8}
STATUS_TEXT_BYTES = 160
STATUS_OUTPUT_BYTES = 1200
CUT_MARK = " …[cut]"
NOT_DECLARED = "not_declared"
_RELEASE_FIELDS = ("tag", "name", "published_at", "url")
_CARD_FIELDS = ("reason", "headline", "waiting_since", "waits_on")


def _json_size(text: str) -> int:
    """The UTF-8 bytes `text` takes inside a JSON string as `encode` writes it (a quote is two, a control character two to six)."""
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8")) - 2


def _clip(value, limit: int = STATUS_TEXT_BYTES):
    """`value` as is when it is not text or its JSON form fits `limit` UTF-8 bytes, else cut at a character with `CUT_MARK` after it.

    The size is the escaped one, so the encoded part holds to its cap whatever the text holds (#2784 review)."""
    if not isinstance(value, str) or _json_size(value) <= limit:
        return value
    room = limit - _json_size(CUT_MARK)
    kept = []
    for character in value:
        room -= _json_size(character)
        if room < 0:
            break
        kept.append(character)
    return "".join(kept) + CUT_MARK


def _listed(items: Sequence, limit: int, shape) -> dict:
    """`{"items": the first `limit` of `items` through `shape`, "omitted": how many were left out}`."""
    return {"items": [shape(item) for item in items[:limit]], "omitted": max(len(items) - limit, 0)}


def _stages(issues: Sequence[Mapping], limit: int) -> dict:
    return _listed(issues, limit, lambda i: {"issue": i.get("issue"), "stage": _clip(i.get("stage"))})


def _status_delivery(entry: Mapping) -> dict:
    return {"run_id": _clip(entry.get("run_id")), "first_seen_at": entry.get("first_seen_at"),
            "moved_at": entry.get("moved_at"),
            "issues": _stages(entry.get("issues") or (), STATUS_COUNTS["delivery_issues"])}


def _status_sprint(entry: Mapping, guest: bool) -> dict:
    report = entry.get("report")
    stop = entry.get("stop_reason")
    return {
        "sprint_id": entry.get("sprint_id"), "title": _clip(entry.get("title")), "goal": _clip(entry.get("goal")),
        "stated_at": entry.get("stated_at"),
        "stop_reason": _clip(GUEST_STOP_REASON if guest and stop is not None else stop),
        "report": None if not isinstance(report, Mapping) else {
            "at": report.get("at"), "status": _clip(report.get("status")), "phase": report.get("phase"),
            "next_step": _clip(report.get("next_step")),
            "issues": _stages([{"issue": i.get("issue"), "stage": i.get("status")} for i in report.get("issues") or ()],
                              STATUS_COUNTS["sprint_issues"])}}


def _status_held(entry: Mapping) -> dict:
    wait = entry.get("wait")
    return {"issue": entry.get("issue"), "reason": _clip(entry.get("reason")), "question": _clip(entry.get("question")),
            "waiting_since": entry.get("waiting_since"),
            "wait_until": wait.get("until") if isinstance(wait, Mapping) else None}


def _status_production(item: Mapping) -> dict:
    shown = {"id": _clip(item.get("id")), "state": item.get("state")}
    if "output" in item:
        shown["output"] = _clip(item["output"], STATUS_OUTPUT_BYTES)
    if "reason" in item:
        shown["reason"] = _clip(item["reason"])
    return {**shown, "at": item.get("at")}


def status_part(
    gathered_at: str, *, releases: Sequence[Mapping] | str, production: Sequence[Mapping] | str,
    deliveries: Sequence[Mapping], sprints: Sequence[Mapping], cards: Sequence[Mapping],
    held_checks: Sequence[Mapping], guest: bool = False,
) -> dict:
    """The `status` part (see the module docstring): what the console gathered for a status or what-is-live question.

    `releases` is the list the console read or, when it could not read them, the reason as text; `production` is the
    results of the console's own read of each declared route, or `NOT_DECLARED` when the project declares none.
    `deliveries`, `sprints` and `held_checks` are the entries of the project's records (the live deliveries, the
    sprints not ended and the held checks not answered are kept) and `cards` the asker's open cards (`CARD_FIELDS`).
    Pure; every list is cut to `STATUS_COUNTS` and noted in `omitted`.
    """
    live = [entry for entry in deliveries if entry.get("live") is True]
    running = [entry for entry in sprints if entry.get("ended_at") is None]
    waiting = [entry for entry in held_checks if entry.get("answered") is not True]
    part = {
        "gathered_at": gathered_at,
        "releases": ({"state": "unreadable", "reason": _clip(releases)} if isinstance(releases, str) else _listed(
            releases, STATUS_COUNTS["releases"],
            lambda r: {name: _clip(r.get(name)) for name in _RELEASE_FIELDS})),
        "production": NOT_DECLARED if isinstance(production, str) else _listed(
            production, STATUS_COUNTS["production"], _status_production),
        "building": {
            "deliveries": _listed(live, STATUS_COUNTS["deliveries"], _status_delivery),
            "sprints": _listed(running, STATUS_COUNTS["sprints"], lambda entry: _status_sprint(entry, guest))},
        "waiting": {
            "cards": _listed(cards, STATUS_COUNTS["cards"],
                             lambda card: {name: _clip(card.get(name)) for name in _CARD_FIELDS}),
            "held_checks": _listed(waiting, STATUS_COUNTS["held_checks"], _status_held)}}
    return _without_dollars(part) if guest else part


def _owned_sections(
    project_id: str, root: str, rows: Sequence[Event], live_runs: Collection[tuple[str, str]],
    sprint_states: Mapping[str, sprints.SprintState], inbox: Mapping[tuple[str, str], "InboxRecord"], guest: bool,
) -> dict[str, list[dict]]:
    """The `sprints`, `deliveries`, `held_checks` and `activations` of one project with the ownership cut (`rows` ascending by `seq`).

    One reader of these four for both scopes (`project_records` and `console_records`), so a fix to what a project owns
    reaches the one-project file and the whole-console file alike.
    """
    seen_rows = [e for e in rows if e.kind == deliveries.DELIVERY_SEEN and e.project == project_id]
    left = _earlier_owner_left(rows, project_id, root)
    own = sorted((s for s in sprint_states.values() if s.project_id == project_id),
                 key=lambda state: -state.stated_seq)
    held = sorted((_held(record) for key, record in inbox.items()
                   if key[0] == project_id and _is_held(record.item)),
                  key=lambda entry: (str(entry["waiting_since"]), str(entry["key"])))
    return {
        "sprints": [_sprint_entry(state, guest) for state in own],
        "deliveries": _deliveries(seen_rows, live_runs),
        "held_checks": held,
        "activations": _activations(
            rows, root, max(_owned_since(rows, project_id, root), 0 if left is None else left.seq))}


def project_records(
    project_id: str, *, root: str, events: Iterable[Event], spend: Mapping | None, spend_state: str,
    live_runs: Collection[tuple[str, str]], sprint_states: Mapping[str, sprints.SprintState],
    inbox: Mapping[tuple[str, str], "InboxRecord"], written_at: str,
    transcripts: Sequence[RunDigest] | None = None, guest: bool = False, status: Mapping | None = None,
) -> dict:
    """The records of `project_id` (see the module docstring); `root` is its checkout root.

    `status`, the part `status_part` built, is the document's `status` member when given and absent otherwise.

    A `guest`'s records hold no spend, which stays the owner's (ADR-console-086, ADR-console-136); `spend` is None
    whatever the view holds, and the `transcripts` part of a deep question holds no `dollars`. They hold no account or
    profile name either: no section carries one (a sprint's `stop_reason`, which can name a profile, is `GUEST_STOP_REASON`), so a guest's file and the owner's differ only in those figures.
    """
    rows = sorted(events, key=lambda event: event.seq)
    owned = _owned_sections(project_id, root, rows, live_runs, sprint_states, inbox, guest)
    return {
        **({} if status is None else {STATUS: status}),
        "project_id": project_id, "written_at": written_at,
        "spend": None if guest or spend is None else _spend(
            project_id, spend, {run: list(issues) for run, issues in run_issues(rows, project_id).items()},
            sprint_states, _excluded_through(rows, project_id, root)),
        "spend_state": spend_state, "spend_state_note": SPEND_STATE_NOTE,
        "sprints": owned["sprints"], "deliveries": owned["deliveries"],
        "activations": owned["activations"], "held_checks": owned["held_checks"],
        "transcripts": None if transcripts is None else transcripts_part(transcripts, guest)}


CONSOLE_SECTIONS = ("sprints", "cards", "notices", "deliveries", "held_checks", "activations")
CARD_FIELDS = ("reason", "headline", "waiting_since", "waits_on")
NOTICE_FIELDS = ("title", "text", "at")


def _tagged(project_id: str, entries: Iterable[Mapping], fields: Sequence[str]) -> list[dict]:
    return [{"project_id": project_id, **{name: entry.get(name) for name in fields}} for entry in entries]


def console_records(
    projects: Iterable[tuple[str, str]], *, events: Iterable[Event], live_runs: Collection[tuple[str, str]],
    sprint_states: Mapping[str, sprints.SprintState], inbox: Mapping[tuple[str, str], "InboxRecord"],
    cards: Mapping[str, Sequence[Mapping]] | None, notices: Mapping[str, Sequence[Mapping]] | None,
    view_at: str | None, written_at: str, guest: bool = False,
) -> dict:
    """The records of a whole-console question (ADR-console-138): every listed project's sections in one document.

    `projects` are the listed `(project_id, root)` pairs; a project not among them has no entry in any
    section. The top level is `written_at`, `view_at` and `CONSOLE_SECTIONS`, each section a flat list
    whose entries carry `project_id`; there is no spend and no transcripts member. `sprints`,
    `deliveries`, `held_checks` and `activations` are those of `project_records`, with its ownership cut.
    `cards` (`CARD_FIELDS`) and `notices` (`NOTICE_FIELDS`) map a project id to the open cards and notices
    of the view the asker's page shows, built at `view_at`; while no view is built they are None, and
    `view_at`, `cards` and `notices` are written null, never as an empty list, so a missing view is never
    read as nothing waiting. A `guest`'s file scrubs a sprint's `stop_reason` and holds no `dollars`.
    """
    rows = sorted(events, key=lambda event: event.seq)
    sections: dict[str, list[dict] | None] = {name: [] for name in CONSOLE_SECTIONS}
    sections["cards"] = None if cards is None or view_at is None else []
    sections["notices"] = None if notices is None or view_at is None else []
    for project_id, root in projects:
        found = _owned_sections(project_id, root, rows, live_runs, sprint_states, inbox, guest)
        for name, entries in found.items():
            sections[name].extend({"project_id": project_id, **entry} for entry in entries)
        if sections["cards"] is not None and cards is not None:
            sections["cards"].extend(_tagged(project_id, cards.get(project_id, ()), CARD_FIELDS))
        if sections["notices"] is not None and notices is not None:
            sections["notices"].extend(_tagged(project_id, notices.get(project_id, ()), NOTICE_FIELDS))
    document = {"written_at": written_at, "view_at": view_at, **sections}
    return _without_dollars(document) if guest else document
