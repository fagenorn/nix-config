"""The console's first complete read since its start, which settles Home (issues 2837 and 2845, ADR-console-144).

`FirstRead` holds the marks, in memory only and never logged: a `_poll_round` has returned (`note(poll_round=True)`), each project's tracker has been read
(`tracker=<project id>`: its read succeeded, failed or was passed over as inactive or slug-less, so a pass the stop cuts short keeps the marks it made),
and each project with a running sprint has its movement stored (`movement=<project id>`: after a failed local, session or pull read too, which
`movement.ProjectMovement.failed` carries, so a failed read is Unable to confirm on that project's row and holds no other project back).
`note` returns True once every project among `projects` holds the marks it is due: with no tracker given (`tracker_given` False) every tracker counts as read,
and with no pull reader (`pulls_given` False) or no running sprint a project's movement counts as read. The caller settles Home on the first True and never
goes back before a restart. It holds `ConsoleService._ingest` while it calls.
"""
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field


@dataclass
class FirstRead:
    tracker_given: bool
    pulls_given: bool
    round_ran: bool = False
    trackers: set[str] = field(default_factory=set)
    movements: set[str] = field(default_factory=set)

    def note(self, projects: Iterable[str], running: Collection[str], *, poll_round: bool = False,
             tracker: str | None = None, movement: str | None = None) -> bool:
        """Add the marks given; whether every project among `projects` is now read and a round has returned."""
        self.round_ran = self.round_ran or poll_round
        self.trackers.update(() if tracker is None else (tracker,))
        self.movements.update(() if movement is None else (movement,))
        return self.round_ran and all(
            (not self.tracker_given or project in self.trackers)
            and (not self.pulls_given or project not in running or project in self.movements) for project in projects)
