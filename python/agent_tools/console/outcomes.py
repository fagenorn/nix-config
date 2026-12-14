"""A project's recent outcomes, read only from records the console already holds (issue 2844, ADR-console-148, amended by issue 2865).

`recent(entries)` gives `{project_id: [outcome, ...]}` for every project of `entries` (a project with none has an empty list, so the page
draws no heading), each list at most `LIMIT` long, newest first, each outcome `{"kind", "text", "at"}`: `at` is the UTC instant the record
gives and the page draws its day. The one source is a finished sprint of the project (`finished_sprints`, with its `ended_at` and a title),
as `{"kind": "sprint", "text": <the title alone>, "at": <ended_at>}`.

No landed issue, no activation and no release is a source (a release card names no project, `release_card.inbox_entries`), and no purchase is
one either: the console holds no purchase record. Nothing here reads a manager's sentence, and nothing reads the clock.
"""

from collections.abc import Iterable, Mapping
from datetime import datetime


LIMIT = 5
SPRINT = "sprint"


def _instant(text: object) -> datetime | None:
    try:
        when = datetime.fromisoformat(text)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo is not None else None


def recent(entries: Iterable[Mapping]) -> dict[str, list[dict]]:
    """The `LIMIT` newest finished sprints of each project of `entries` (the view's project entries, quiet ones too), newest first."""
    projects = {p["project_id"]: p for entry in entries for p in entry.get("projects", (entry,))}
    found: dict[str, list[tuple[datetime, dict]]] = {pid: [] for pid in projects}
    for pid, project in projects.items():
        for sprint in (project.get("finished_sprints") or {}).get("sprints") or ():
            when = _instant(sprint.get("ended_at"))
            if when is not None and sprint.get("title"):
                found[pid].append((when, {"kind": SPRINT, "text": sprint["title"], "at": sprint["ended_at"]}))
    return {pid: [outcome for _, outcome in sorted(held, key=lambda held_: (held_[0], held_[1]["text"]), reverse=True)[:LIMIT]]
            for pid, held in found.items()}
