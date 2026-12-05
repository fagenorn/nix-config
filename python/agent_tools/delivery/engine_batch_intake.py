"""The pure intake of `engine batch` (#2063): which issues of a batch are final before any child runs.

`intake(issues, facts)` takes the batch's issue numbers in the owner's order and, for each, its `IssueFacts`:
the tracker state (`open` or `closed`), its native blockers with their states, whether its lane read and, in `needs`
(#2175), the entries its body lists under `## Needs from a person` (`engine_needs.Entry`s, none by default); the intake
decides nothing by them.
A `Blocker` is one `blocked_by` ref; its `number` is the issue number in this project's repository, and None
for a ref in another repository, so an outside blocker is never taken for a batch member of the same number.
It does no I/O.

It returns an `Intake`:
- `rows`: one `Row(issue, end, need, detail)` for each issue that is already final, in the owner's order, the
  first of these that holds:
  - `closed`: the issue is closed;
  - `blocked`: an open blocker outside the batch, the detail naming every such ref;
  - `blocked`: the issue is on a blocker cycle inside the batch (a self-block included), the detail naming the
    cycle's issues; every issue of the cycle reads it;
  - `no-lane`: the issue's lane did not read.
  A blocker already closed blocks nothing. `need` is None on these rows.
- `eligible`: the other issues, ordered so that every blocker inside the batch comes first (ties keep the
  owner's order).
- `blockers`: each eligible issue's open blockers inside the batch, sorted. One of them may be an issue that
  has a final row; the driver reads that issue blocked by it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

from agent_tools.delivery.engine_needs import Entry

CLOSED = "closed"
BLOCKED = "blocked"
NO_LANE = "no-lane"
OPEN = "open"


@dataclass(frozen=True)
class Blocker:
    ref: str
    number: int | None
    state: str


@dataclass(frozen=True)
class IssueFacts:
    issue: int
    state: str
    blockers: Sequence[Blocker]
    lane_read: bool
    needs: Sequence[Entry] = ()


@dataclass(frozen=True)
class Row:
    issue: int
    end: str
    need: str | None
    detail: str


@dataclass(frozen=True)
class Intake:
    rows: list[Row]
    eligible: list[int]
    blockers: dict[int, list[int]]


def _open_inside(fact: IssueFacts, members: set[int]) -> list[int]:
    """The batch issues that still block `fact`, sorted."""
    return sorted({b.number for b in fact.blockers
                   if b.state == OPEN and b.number is not None and b.number in members})


def _cycles(graph: Mapping[int, list[int]]) -> dict[int, list[int]]:
    """Each issue on a cycle of `graph`, mapped to the sorted issues of its cycle (Tarjan's components)."""
    index: dict[int, int] = {}
    low: dict[int, int] = {}
    stack: list[int] = []
    on_stack: set[int] = set()
    found: dict[int, list[int]] = {}
    counter = [0]

    def visit(node: int) -> None:
        index[node] = low[node] = counter[0]
        counter[0] += 1
        stack.append(node)
        on_stack.add(node)
        for neighbour in graph[node]:
            if neighbour not in index:
                visit(neighbour)
                low[node] = min(low[node], low[neighbour])
            elif neighbour in on_stack:
                low[node] = min(low[node], index[neighbour])
        if low[node] == index[node]:
            component = []
            while True:
                member = stack.pop()
                on_stack.discard(member)
                component.append(member)
                if member == node:
                    break
            if len(component) > 1 or node in graph[node]:
                for member in component:
                    found[member] = sorted(component)

    for node in graph:
        if node not in index:
            visit(node)
    return found


def intake(issues: Sequence[int], facts: Mapping[int, IssueFacts]) -> Intake:
    members = set(issues)
    missing = [n for n in issues if n not in facts]
    if missing:
        raise ValueError(f"no facts for issue {missing[0]}")
    graph = {n: _open_inside(facts[n], members) for n in issues if facts[n].state != CLOSED}
    graph = {n: [b for b in blockers if b in graph] for n, blockers in graph.items()}
    cycles = _cycles(graph)
    rows: list[Row] = []
    eligible: list[int] = []
    for n in issues:
        fact = facts[n]
        outside = [b.ref for b in fact.blockers
                   if b.state == OPEN and (b.number is None or b.number not in members)]
        if fact.state == CLOSED:
            rows.append(Row(n, CLOSED, None, f"issue #{n} is closed"))
        elif outside:
            rows.append(Row(n, BLOCKED, None, "open blockers outside the batch: " + ", ".join(outside)))
        elif n in cycles:
            cycle = ", ".join(f"#{m}" for m in cycles[n])
            rows.append(Row(n, BLOCKED, None, f"blocked by a blocker cycle inside the batch: {cycle}"))
        elif not fact.lane_read:
            rows.append(Row(n, NO_LANE, None, f"no lane could be read for issue #{n}"))
        else:
            eligible.append(n)
    blockers = {n: graph[n] for n in eligible}
    return Intake(rows, _blockers_first(eligible, blockers), blockers)


def _blockers_first(eligible: list[int], blockers: Mapping[int, list[int]]) -> list[int]:
    """`eligible` with every blocker before the issues it blocks, ties in the given order."""
    remaining = list(eligible)
    ordered: list[int] = []
    while remaining:
        ready = next(n for n in remaining
                     if all(b in ordered for b in blockers[n] if b in blockers))
        ordered.append(ready)
        remaining.remove(ready)
    return ordered
