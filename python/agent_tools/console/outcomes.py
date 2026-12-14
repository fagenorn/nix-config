"""A project's recent outcomes, read only from records the console already holds (issue 2844, ADR-console-148).

`recent(entries, deliveries, issue_titles, activation_run)` gives `{project_id: [outcome, ...]}` for every project of `entries` (a project with
none has an empty list), each list at most `LIMIT` long, newest first, each outcome `{"kind", "text", "at"}`: `at` is the UTC instant the
record gives and the page draws its day. The sources are:

- `issue`: an issue a delivery run of the project has landed (`deliveries`, an `IssueStage` whose stage is `landed`), at the run's `moved_ms`,
  named by `issue_titles` (project id to issue number to title) else by its number;
- `activation`: the host's newest activation, when it `activated` a merged change, for the project registered at the run's `root`;
- `sprint`: a finished sprint of the project (`finished_sprints`, its `ended_at`), by its title.

No release is a source: a release card names no project (`release_card.inbox_entries`), so none is attributed. No purchase is one either: a
purchase row needs a purchase record with amount, supplier, renewal terms and receipt, and the console holds none, so a row is never invented.
Nothing here reads a manager's sentence, and nothing reads the clock.
"""

from collections.abc import Iterable, Mapping
from datetime import datetime, timezone

from agent_tools.console.activation_run import LastRun
from agent_tools.console.deliveries import DeliveryState

LIMIT = 5
LANDED = "landed"
ISSUE, ACTIVATION, SPRINT = "issue", "activation", "sprint"


def _utc(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()


def _instant(text: object) -> datetime | None:
    try:
        when = datetime.fromisoformat(text)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo is not None else None


def recent(entries: Iterable[Mapping], deliveries: Mapping[tuple[str, str], DeliveryState] | None = None,
           issue_titles: Mapping[str, Mapping[int, str]] | None = None, activation_run: LastRun | None = None) -> dict[str, list[dict]]:
    """The `LIMIT` newest outcomes of each project of `entries` (the view's project entries, quiet ones too), newest first."""
    projects = {p["project_id"]: p for entry in entries for p in entry.get("projects", (entry,))}
    found: dict[str, list[tuple[datetime, dict]]] = {pid: [] for pid in projects}
    for run in (deliveries or {}).values():
        if run.project not in found:
            continue
        titles = (issue_titles or {}).get(run.project) or {}
        for stage in run.issues:
            if stage.stage == LANDED:
                found[run.project].append((datetime.fromtimestamp(run.moved_ms / 1000, timezone.utc), {
                    "kind": ISSUE, "text": f"Landed {titles.get(stage.issue) or f'issue {stage.issue}'}", "at": _utc(run.moved_ms)}))
    if activation_run is not None and activation_run.state == "activated" and activation_run.finished_ms is not None:
        for pid, project in projects.items():
            if project.get("root") == activation_run.root:
                found[pid].append((datetime.fromtimestamp(activation_run.finished_ms / 1000, timezone.utc), {
                    "kind": ACTIVATION, "at": _utc(activation_run.finished_ms),
                    "text": f"Switched on the merged change {activation_run.commit[:12]} on this host"}))
    for pid, project in projects.items():
        for sprint in (project.get("finished_sprints") or {}).get("sprints") or ():
            when = _instant(sprint.get("ended_at"))
            if when is not None and sprint.get("title"):
                found[pid].append((when, {"kind": SPRINT, "text": f"Finished the sprint {sprint['title']}", "at": sprint["ended_at"]}))
    return {pid: [outcome for _, outcome in sorted(held, key=lambda held_: (held_[0], held_[1]["text"]), reverse=True)[:LIMIT]]
            for pid, held in found.items()}
