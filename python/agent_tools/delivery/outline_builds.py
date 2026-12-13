"""The approved outline's slices as the build steps read them: which are built, what a build owes, and where a lane lives.

Every function but `unbuilt_together` is pure: it reads the approved record (`outline_record.approved`) and the built
slices (`outline_record.built_by`) it is given and nothing else; `unbuilt_together` also calls the `on_branch` it is
given, which `issue_setup` backs with a git read. `issue_setup` raises the failures and runs the git reads.

- `acceptance(record, item, result)` is `(entries, absent ids)`: the entries of a slice's build for the criteria the
  outline assigns to slice `item`, and the ids of those it returned none for.
- `criteria(record, built)` is `(acceptance, absent ids)`: each approved criterion's entry from the build of the slice
  the outline assigns it to, in the outline's order (none when any is absent), and the ids a build returned no entry for.
- `is_built(record, built, item)` is whether slice `item` has a done build that left no assigned criterion without an
  entry; a build that did is built again, for keeping it would fail every build.
- `unbuilt_together(record, built, walking, on_branch)` is the approved slices the one session of the one-builder switch
  still owes, in outline order: a slice counts as built when its commit is `on_branch` and its entry is one the session
  now walking recorded (`walking`, whichever criteria it names: `outline-built` owes the acceptance) or `is_built`.
- `lane_names(record, k)` is `(worktree path, branch)` of lane `k`: those of the issue, suffixed by the outline's digest
  and `k`. `lane_of(lanes, item)` is the number of the lane holding slice `item`.
- `facts(record, path, branch, diff, commits, fail_proof)` is the `read` verdict a build step is given: the members
  of the approved record, whichever slice or slices it builds, with the worktree it builds in.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence


def acceptance(record: Mapping, item: int, result: Mapping) -> tuple[list, list]:
    entries = result.get("acceptance")
    entries = entries if isinstance(entries, list) else []
    found, absent = [], []
    for criterion in record["outline"]["criteria"]:
        if criterion["slice"] != item:
            continue
        match = [e for e in entries if isinstance(e, Mapping) and str(e.get("id")).upper() == criterion["id"].upper()]
        if match:
            found.append(match[0])
        else:
            absent.append(criterion["id"])
    return found, absent


def criteria(record: Mapping, built: Mapping[int, Mapping]) -> tuple[list, list]:
    numbers = [s["n"] for s in record["outline"]["slices"]]
    by_slice = {n: acceptance(record, n, built[n]) for n in numbers}
    absent = [i for n in numbers for i in by_slice[n][1]]
    entries = {str(e["id"]).upper(): e for n in numbers for e in by_slice[n][0]}
    return [entries[c["id"].upper()] for c in record["outline"]["criteria"] if not absent], absent


def is_built(record: Mapping, built: Mapping[int, Mapping], item: int) -> bool:
    return item in built and not acceptance(record, item, built[item])[1]


def unbuilt_together(record: Mapping, built: Mapping[int, Mapping], walking: set[int],
                     on_branch: Callable[[str], bool]) -> list[Mapping]:
    return [s for s in record["outline"]["slices"]
            if not (s["n"] in built and on_branch(built[s["n"]]["commit"])
                    and (s["n"] in walking or is_built(record, built, s["n"])))]


def lane_names(record: Mapping, k: int) -> tuple[str, str]:
    suffix = f"-lane-{record['digest'][:8]}-{k}"
    return record["worktree_path"] + suffix, record["branch"] + suffix


def lane_of(lanes: Sequence[Sequence[Mapping]], item: int) -> int:
    return next(k for k, lane in enumerate(lanes, 1) if any(s["n"] == item for s in lane))


def facts(record: Mapping, path: str, branch: str, diff: str, commits: list, fail_proof: str) -> dict:
    return {"verdict": "read", "digest": record["digest"], "worktree_path": path, "branch": branch,
            "integration_branch": record["integration_branch"], "outline": record["text"],
            "details": record.get("details", ""),  # only for procedure copies stored before #2478; drop once none is in flight
            "merged_refs": record["merged_refs"], "routed": record["routed"],
            "route_detail": record["route_detail"], "reads": record["reads"], "diff": diff,
            "commits": commits, "fail_proof": fail_proof}
