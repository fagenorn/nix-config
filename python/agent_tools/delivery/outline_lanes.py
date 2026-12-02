"""Splitting an approved outline's slices into lanes that can build side by side.

`lanes(slices)` groups the slices of an outline. Two slices share a lane when they name a common file, or when one
names the other in its optional `depends` list, in either direction; the grouping is transitive. A lane keeps its
slices in slice order and the lanes are ordered by their first slice. A slice that names itself in `depends` gains no
link. A `depends` entry that names no slice of the outline makes the whole outline one lane, so the slices build in
order as they did before lanes existed; the outline is never refused for it.

The function is pure: it reads the slices it is given and nothing else.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence


def lanes(slices: Sequence[Mapping]) -> list[list[Mapping]]:
    """The lanes of `slices`: lists of slices in slice order, ordered by their first slice."""
    ordered = sorted(slices, key=lambda item: item["n"])
    if not ordered:
        return []
    known = {item["n"] for item in ordered}
    if any(needed not in known for item in ordered for needed in item.get("depends") or ()):
        return [ordered]
    root = {n: n for n in known}

    def find(n: int) -> int:
        while root[n] != n:
            root[n] = root[root[n]]
            n = root[n]
        return n

    def join(first: int, second: int) -> None:
        a, b = find(first), find(second)
        if a != b:
            root[max(a, b)] = min(a, b)

    owner: dict[str, int] = {}
    for item in ordered:
        for path in item["files"]:
            join(item["n"], owner.setdefault(path, item["n"]))
        for needed in item.get("depends") or ():
            join(item["n"], needed)
    grouped: dict[int, list[Mapping]] = {}
    for item in ordered:
        grouped.setdefault(find(item["n"]), []).append(item)
    return sorted(grouped.values(), key=lambda lane: lane[0]["n"])
