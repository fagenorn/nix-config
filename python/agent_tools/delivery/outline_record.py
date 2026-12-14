"""Reading an outline run's store: the approved record, the setup snapshot, the built slices and the outline text.

The outline of a run exists only in the run store of its root run (D6). A command is handed `run.holder` and
`run.issue`; `root_run` finds the root run from them, and every other function reads that run's results. No
function reads the worktree or derives a branch: the store is the only source.

- `latest` is the result of the last `result_stored` event, in ledger order, of a step that passes a test. The
  step is looked up by id in the run's own copy of its procedure.
- `outline` is the outline members of the latest result of any step whose reply is `OUTLINE_REPLY`.
- `snapshot` is the setup facts the build reads, `SNAPSHOT`: the latest result of each named step, flattened.
- `approved` is the latest result of the note step that posted. It never reads a later outline reply, so the
  approved outline is the one the note stored.
- `built(run, digest)` maps a slice number to the `build` result of the latest `SLICE_PROCEDURE` run that ended
  `done` and whose `SLICE_READ` step was given the approved outline of `digest`, so a slice built under an earlier
  approved outline is never taken for one of this outline. The runs are those named by the `call` events of the
  `BUILD_PROCEDURE` children the root's own `call` events name, either directly (the one-lane shape: root, build,
  slice) or through a `LANE_PROCEDURE` child (root, build, lane, slice); a later `call` event wins.
  The build run may also call a `TOGETHER_PROCEDURE` child (the one-builder shape): from each `TOGETHER_BUILD`
  result of one, judged against the `TOGETHER_READ` result before it when that was given the approved digest, each entry of its `slices` counts as the
  build of slice `n` when `n` (an integer, or a whole JSON number) is one that read assigned to the session and the
  reply gives once, its status is done and its start_head, commit and holds are non-blank (`engine_graders.slice_done`,
  the test the `slice-built` grader applies) and full commit ids (`full_sha`: a name such as `HEAD` is no fixed commit). The run need not have ended done; a blocked or incomplete entry is left out, so its
  slice stays unbuilt. A call event later than another's wins, as for slice runs.
- `built_by(run, digest)` is `(built, walking)`: `built` as above, `walking` the numbers whose winning entry the latest
  together run recorded while it has not ended (the session now walking, not one walked on from). An engine update or
  fault walks that run on in place with its pending assignment, so it takes no entry from the session.
- `render` writes an outline as the text the design review reads and the forge comment carries. A slice's optional
  `depends` prints a `Needs:` line only when it is non-empty, so an outline approved without it keeps its digest. A slice's optional `decided_in`, `extends` and
  `expensive_reason` print their `Decided in`, `Extends` and `Expensive level` lines only when the slice holds them,
  for the same reason.
- `read_members(issue, outline)` is what `outline-read` prints of an outline: `text` (`render`) and, for the
  `plan-review-gate` grader, the outline's `questions` and `risks` and the `files` of every slice in order.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from pathlib import Path

from agent_tools.delivery import engine_graders, engine_ledger, engine_resume

OUTLINE_REPLY = "outline.reply.json"
NOTE_SUBCOMMAND = "outline-note"
BUILD_PROCEDURE = "outline-build"
LANE_PROCEDURE = "outline-lane"
SLICE_PROCEDURE = "outline-slice"
SLICE_READ = "slice"
TOGETHER_PROCEDURE = "outline-together"
TOGETHER_READ = "read"
TOGETHER_BUILD = "build-all"
PLAN_FIELD_LABELS = (("decided_in", "Decided in"), ("extends", "Extends"), ("expensive_reason", "Expensive level"))
OUTLINE_MEMBERS = ("approach", "rejected", "slices", "criteria", "risks", "questions")
SNAPSHOT = (("start", ("merged_refs",)),
            ("plan-preflight", ("branch", "worktree_path", "integration_branch", "issue_text", "routed",
                                "route_detail")))


class RecordError(Exception):
    def __init__(self, code: str, detail: str):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def root_run(holder: str, issue: int) -> Path:
    """The root run of `holder` (`<host>/<run id>`) for `issue`; `run_unknown` when it names no such run."""
    name = holder.partition("/")[2]
    if "/" not in holder or name in ("", ".", "..") or "/" in name:
        raise RecordError("run_unknown", f"{holder!r} does not name a run")
    run_dir = engine_ledger.runs_root() / name
    try:
        document = engine_ledger.read_run(run_dir)
    except engine_ledger.LedgerError as error:
        raise RecordError("run_unknown", f"no readable run {name}: {error}") from error
    if document["issue"] != issue:
        raise RecordError("run_unknown", f"run {name} is not a run of issue #{issue}")
    return run_dir


def procedure_steps(run_dir: Path) -> dict[str, dict]:
    """The steps of the run's own procedure copy by id, in procedure order."""
    procedure = engine_ledger.read_run(run_dir)["procedure"]
    try:
        document = json.loads((run_dir / "procedure" / f"{procedure}.json").read_text(encoding="utf-8"))
        return {step["id"]: step for step in document["steps"]}
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise RecordError("run_unknown", f"run {run_dir.name} holds no readable procedure {procedure}") from error


def latest(run_dir: Path, step: Callable[[Mapping], bool],
           result: Callable[[Mapping], bool] = lambda r: True) -> dict | None:
    """The result of the last `result_stored` event whose step passes `step` and whose result passes `result`."""
    found = latest_at(run_dir, step, result)
    return None if found is None else found[1]


def latest_at(run_dir: Path, step: Callable[[Mapping], bool],
              result: Callable[[Mapping], bool] = lambda r: True) -> tuple[int, dict] | None:
    """`latest` with the position of its event in the run's ledger, so two results can be ordered."""
    found = results_at(run_dir, step, result)
    return found[-1] if found else None


def results_at(run_dir: Path, step: Callable[[Mapping], bool],
               result: Callable[[Mapping], bool] = lambda r: True) -> list[tuple[int, dict]]:
    """Every result `latest_at` chooses among, oldest first, each with the position of its `result_stored` event."""
    run_dir = Path(run_dir)
    steps = procedure_steps(run_dir)
    found = []
    for index, event in enumerate(engine_ledger.replay(run_dir / "events.jsonl")):
        if event["event"] != "result_stored" or event["step"] not in steps:
            continue
        if not step(steps[event["step"]]):
            continue
        try:
            stored = json.loads((run_dir / event["result"]).read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise RecordError("run_unknown", f"cannot read {event['result']} of run {run_dir.name}") from error
        if isinstance(stored, dict) and result(stored):
            found.append((index, stored))
    return found


def _members(stored: Mapping, members: tuple[str, ...], what: str) -> dict:
    missing = [member for member in members if member not in stored]
    if missing:
        raise RecordError("plan_missing", f"the latest {what} lacks {', '.join(missing)}")
    return {member: stored[member] for member in members}


def outline(run_dir: Path) -> dict:
    stored = latest(run_dir, lambda step: step.get("reply") == OUTLINE_REPLY)
    if stored is None:
        raise RecordError("plan_missing", "the run has no outline reply")
    return _members(stored, OUTLINE_MEMBERS, "outline reply")


def snapshot(run_dir: Path) -> dict:
    facts: dict = {}
    for step_id, members in SNAPSHOT:
        stored = latest(run_dir, lambda step, step_id=step_id: step.get("id") == step_id)
        if stored is None:
            raise RecordError("plan_missing", f"the run has no result of step {step_id}")
        facts.update(_members(stored, members, f"{step_id} result"))
    return facts


def approved(run_dir: Path) -> dict:
    stored = latest(run_dir,
                    lambda step: step.get("kind") == "command" and step.get("subcommand") == NOTE_SUBCOMMAND,
                    lambda result: result.get("verdict") == "posted")
    if stored is None:
        raise RecordError("plan_missing", "the run has no posted outline note")
    return stored


def _called(run_dir: Path, *procedures: str) -> list[Path]:
    """The child runs of any of `procedures` the run's `call` events name, in event order."""
    children = []
    for event in engine_ledger.replay(run_dir / "events.jsonl"):
        if event["event"] != "call":
            continue
        child = engine_ledger.runs_root() / event["child"]
        try:
            if engine_ledger.read_run(child)["procedure"] in procedures:
                children.append(child)
        except engine_ledger.LedgerError:
            continue
    return children


def _build_children(build_run: Path) -> list[Path]:
    """The slice and together runs of one build run, whether it called the slices itself or through its lane runs."""
    runs: list[Path] = []
    for child in _called(build_run, SLICE_PROCEDURE, LANE_PROCEDURE, TOGETHER_PROCEDURE):
        if engine_ledger.read_run(child)["procedure"] == LANE_PROCEDURE:
            runs += _called(child, SLICE_PROCEDURE)
        else:
            runs.append(child)
    return runs


FULL_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def full_sha(value: object) -> bool:
    """Whether `value` is a full commit id: a name such as `HEAD`, an abbreviation or an option names no fixed commit."""
    return isinstance(value, str) and FULL_SHA.fullmatch(value) is not None


def _slice_number(value: object) -> int | None:
    """`value` as a slice number: an integer, or a whole number the reply validator also accepts (`2.0`)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value) if isinstance(value, int) or value.is_integer() else None


def _together_built(child: Path, digest: str) -> dict[int, dict]:
    """The done entries of every `TOGETHER_BUILD` result of a together run, read under `digest`, by slice; a later one wins.

    Each result is judged against the read (the one that assigned slices) before it: only a slice that read assigned
    counts, and a number the reply gives twice counts for neither. A read that found nothing to build assigns none."""
    reads = results_at(child, lambda step: step.get("id") == TOGETHER_READ, lambda r: r.get("verdict") == "read")
    slices: dict[int, dict] = {}
    for index, stored in results_at(child, lambda step: step.get("id") == TOGETHER_BUILD):
        read = next((r for i, r in reversed(reads) if i < index), None)
        entries = stored.get("slices")
        if read is None or read.get("digest") != digest or not isinstance(entries, list):
            continue
        assigned = {_slice_number(item.get("n")) for item in read.get("slices") or [] if isinstance(item, dict)}
        numbered = [(_slice_number(entry.get("n")), entry) for entry in entries if isinstance(entry, dict)]
        counts = [n for n, _ in numbered]
        slices.update({n: {**entry, "n": n} for n, entry in numbered
                       if n in assigned and counts.count(n) == 1
                       and engine_graders.slice_done(entry.get("status"), entry.get("start_head"), entry.get("commit"),
                                                     entry.get("holds"))
                       and all(full_sha(entry[member]) for member in ("start_head", "commit", "holds"))})
    return slices


def built_by(run_dir: Path, digest: str) -> tuple[dict[int, dict], set[int]]:
    """`(built, walking)`: the built slices by number, and the numbers whose entry the session now walking recorded.

    That session is the latest together run, while it has not ended; the replies of an earlier together run, or of
    one a rewound call replaced, are of a walk the run is walked on from."""
    slices: dict[int, dict] = {}
    latest_together: tuple[Path, dict[int, dict]] | None = None
    for build_run in _called(Path(run_dir), BUILD_PROCEDURE):
        for child in _build_children(build_run):
            if engine_ledger.read_run(child)["procedure"] == TOGETHER_PROCEDURE:
                entries = _together_built(child, digest)
                slices.update(entries)
                latest_together = (child, entries)
                continue
            if engine_resume.ended(child) != engine_resume.DONE:
                continue
            read = latest(child, lambda step: step.get("id") == SLICE_READ)
            stored = latest(child, lambda step: step.get("id") == "build")
            item = engine_ledger.read_run(child)["inputs"].get("item")
            if stored is not None and isinstance(item, int) and read is not None and read.get("digest") == digest:
                slices[item] = stored
    if latest_together is None or engine_resume.ended(latest_together[0]) is not None:
        return slices, set()
    entries = latest_together[1]
    return slices, {n for n, entry in entries.items() if slices[n] is entry}


def built(run_dir: Path, digest: str) -> dict[int, dict]:
    """The built slices by number, as `built_by` reads them."""
    return built_by(run_dir, digest)[0]


def render(issue: int, outline: Mapping) -> str:
    lines = [f"# Outline of issue #{issue}", "", "## Approach", outline["approach"], "",
             "## Rejected alternative", outline["rejected"], "", "## Slices"]
    for item in outline["slices"]:
        lines += [f"### Slice {item['n']}: {item['change']}", f"- Files: {', '.join(item['files'])}",
                  f"- Proving test: {item['test']}: {item['assertion']}"]
        if "carries" in item:  # a slice saved before the member existed keeps its reviewed digest
            lines.append(f"- Carries: {item['carries'] or '(empty)'}")
        if item.get("depends"):  # a slice without the member, or with none, keeps its reviewed digest
            lines.append(f"- Needs: {', '.join(f'slice {n}' for n in item['depends'])}")
        for member, label in PLAN_FIELD_LABELS:  # a slice without the members keeps its reviewed digest
            if member in item:
                lines.append(f"- {label}: {item[member] or '(empty)'}")
    lines += ["", "## Acceptance criteria"]
    lines += [f"- {c['id']} ({c['kind']}, slice {c['slice']}): {c['text']}" for c in outline["criteria"]]
    lines += ["", "## Risks"] + [f"- {risk}" for risk in outline["risks"] or ["none"]]
    lines += ["", "## Owner questions"] + [f"- {question}" for question in outline["questions"] or ["none"]]
    return "\n".join(lines) + "\n"


def read_members(issue: int, outline: Mapping) -> dict:
    return {"text": render(issue, outline), "questions": outline["questions"], "risks": outline["risks"],
            "files": [name for item in outline["slices"] for name in item["files"]]}
