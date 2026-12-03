"""`suite_record`: the two record formats of a project's test suite and every calculation on them (issue 2140).

It is the sole owner of both formats. Every function here is pure except `read_proof` and `write_proof`, which
read and write the fail-proof hand-off file.

Timings are the flat `{test name: seconds}` object. `dump_timings` writes it with sorted keys and one row per line,
a blank line between two rows, so that branches changing different rows merge by lines: git treats edits of two
touching lines as a conflict, and the blank line keeps the rows' lines apart. Only a row added after the last one
changes the line before it (its comma), so that one edit still conflicts with another branch's edit of that last row.
Catches are a JSON list of recorded faults `{"proof": <40-hex head>, "failed": [sorted names]}`, sorted by proof, one
fault per line with a blank line between two (`dump_catches`).

`merge_timings(record, report_rows, exists, separator, paths)` replaces the seconds of every passed row of a
common-form report that is new or differs from the recorded seconds by more than `NOISE_SECONDS` and `NOISE_RATIO` of
them (a smaller difference is measurement noise and leaves the row as recorded, so concurrent deliveries seldom edit
the same row), drops each row whose test path (the name before `separator`, when it matches a glob of `paths`
under `fnmatch.fnmatchcase`) `exists` no longer reports, and keeps every other row.

`record_fault(faults, proof_head, proof_rows)` adds one fault naming every proof row with `fails_without_change`
true (a documented row is never one) and replaces an earlier fault of the same proof head; a proof with no failing
test adds nothing.

A name maps to a row when it equals the row or starts with `<row><separator>`; when it maps to several rows (`a.py`
and `a.py::Case.test_x` both recorded) it belongs to the longest, the most specific one. A row has an alone catch when
some fault's failing names all belong to that row, so a fault two rows fail together credits neither
(`alone_catchers`).
`uncaught` is every timings row with no alone catch, slowest first, ties by name.

`suite_line(base, head, changed_paths, separator)` is the one sentence for a pull request body: the sums of both
timings, and the seconds of the rows only `head` has (added), of the rows of both whose test path is in
`changed_paths`, counted at `head`'s seconds (changed), and of the rows only `base` has, counted at `base`'s
seconds (removed). The sums are rounded to 0.1 s only for display.

The hand-off file is `{"verdict", "head", "tests"}`: the measured result of a fail proof of a branch, with its
40-hex head and every test row. `read_proof` gives none for a missing or malformed file.

`load_timings` and `load_catches` refuse (ValueError) a text that is JSON of another shape, so no reader guesses it.
"""

import fnmatch
import json
import math
import os
import re
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path

HEAD = re.compile(r"[0-9a-f]{40}")
NO_RECORD = "Suite time: no record."
NOISE_SECONDS = 0.5
NOISE_RATIO = 0.25


def path_of(name: str, separator: str | None) -> str:
    return name.split(separator, 1)[0] if separator else name


def maps_to(name: str, row: str, separator: str | None) -> bool:
    return name == row or bool(separator) and name.startswith(row + separator)


def merge_timings(record: Mapping[str, float], report_rows: Iterable[Mapping], exists: Callable[[str], bool],
                  separator: str | None = None, paths: Sequence[str] = ()) -> dict[str, float]:
    merged = dict(record)
    for entry in report_rows:
        name, seconds = entry["name"], entry["seconds"]
        if entry["passed"] and (name not in merged
                                or abs(seconds - merged[name]) > max(NOISE_SECONDS, NOISE_RATIO * merged[name])):
            merged[name] = seconds
    return {name: seconds for name, seconds in merged.items()
            if not any(fnmatch.fnmatchcase(path_of(name, separator), glob) for glob in paths)
            or exists(path_of(name, separator))}


def record_fault(faults: Sequence[Mapping], proof_head: str, proof_rows: Iterable[Mapping]) -> list[dict]:
    failed = sorted(entry["name"] for entry in proof_rows
                    if entry["fails_without_change"] and "documents" not in entry)
    if not failed:
        return [dict(fault) for fault in faults]
    kept = [dict(fault) for fault in faults if fault["proof"] != proof_head]
    return sorted([*kept, {"proof": proof_head, "failed": failed}], key=lambda fault: fault["proof"])


def alone_catchers(faults: Iterable[Mapping], rows: Iterable[str], separator: str | None) -> set[str]:
    rows = list(rows)

    def owner(name: str) -> str | None:
        return max((row for row in rows if maps_to(name, row, separator)), key=len, default=None)

    caught: set[str] = set()
    for fault in faults:
        owners = {owner(name) for name in fault["failed"]}
        if len(owners) == 1 and None not in owners:
            caught |= owners
    return caught


def uncaught(timings: Mapping[str, float], faults: Iterable[Mapping],
             separator: str | None) -> list[tuple[str, float]]:
    caught = alone_catchers(faults, timings, separator)
    return sorted(((name, seconds) for name, seconds in timings.items() if name not in caught),
                  key=lambda row: (-row[1], row[0]))


def seconds_text(seconds: float) -> str:
    return f"{seconds:.1f} s"


def suite_line(base: Mapping[str, float] | None, head: Mapping[str, float] | None,
               changed_paths: Iterable[str], separator: str | None) -> str:
    if head is None:
        return NO_RECORD
    if base is None:
        return f"Suite time: no record at the merge base; {seconds_text(sum(head.values()))} after."
    changed = set(changed_paths)
    added = sum(seconds for name, seconds in head.items() if name not in base)
    removed = sum(seconds for name, seconds in base.items() if name not in head)
    edited = sum(seconds for name, seconds in head.items()
                 if name in base and path_of(name, separator) in changed)
    return (f"Suite time: {seconds_text(sum(base.values()))} before, {seconds_text(sum(head.values()))} after; "
            f"tests added {seconds_text(added)}, changed {seconds_text(edited)}, "
            f"removed {seconds_text(removed)}.")


def dump_timings(timings: Mapping[str, float]) -> str:
    if not timings:
        return "{}\n"
    rows = ",\n\n".join(f"{json.dumps(name)}: {json.dumps(timings[name])}" for name in sorted(timings))
    return "{\n" + rows + "\n}\n"


def load_timings(text: str) -> dict[str, float]:
    """The timings in `text`; a ValueError when it is not JSON or not an object of finite non-negative seconds."""
    value = json.loads(text)
    if not (isinstance(value, dict) and all(
            isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and math.isfinite(seconds)
            and seconds >= 0 for seconds in value.values())):
        raise ValueError("the timings are not an object of seconds")
    return value


def dump_catches(faults: Iterable[Mapping]) -> str:
    rows = ",\n\n".join(json.dumps({"proof": fault["proof"], "failed": sorted(fault["failed"])})
                      for fault in sorted(faults, key=lambda fault: fault["proof"]))
    return f"[\n{rows}\n]\n" if rows else "[]\n"


def load_catches(text: str) -> list[dict]:
    """The recorded faults in `text`; a ValueError when it is not JSON or not a list of `{proof, failed}` objects."""
    value = json.loads(text)
    if not (isinstance(value, list) and all(
            isinstance(fault, dict) and isinstance(fault.get("proof"), str) and isinstance(fault.get("failed"), list)
            and all(isinstance(name, str) for name in fault["failed"]) for fault in value)):
        raise ValueError("the catches are not a list of faults")
    return value


def write_proof(path: Path, head: str, result: Mapping) -> None:
    """Replace the hand-off file whole with the measured `result` of the proof of `head`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"verdict": result["verdict"], "head": head, "tests": result["tests"]}, sort_keys=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(body + "\n")
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def read_proof(path: Path) -> dict | None:
    try:
        proof = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not (isinstance(proof, dict) and set(proof) == {"verdict", "head", "tests"}
            and isinstance(proof["head"], str) and HEAD.fullmatch(proof["head"])
            and isinstance(proof["tests"], list)
            and all(isinstance(entry, dict) and isinstance(entry.get("name"), str)
                    and isinstance(entry.get("fails_without_change"), bool) for entry in proof["tests"])):
        return None
    return proof
