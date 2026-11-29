"""Migrate a run's procedure copy to its source when the active commands refuse the copy (#2056).

`migrate(run_dir, source, table)` returns `Kept` (the copy checks; nothing is written), `Migrated` or `Moved` (nothing is
changed: the ledger reaches another pending action through the source, or raises `CoreError`); a source that does not check,
caps included, is `Refused`. A migration appends `procedure_migrated {from, to, changed}` (the sha256 of each `SHA256SUMS`;
the `<procedure>/<step>`s whose `on` differs), renames the copy to `procedure-<from>/` and the staged `.procedure-next/` to
`procedure/`; `finish`, which `migrate` runs first, completes a swap cut after its event."""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.delivery import engine_check, engine_core, engine_ledger, engine_rounds
from agent_tools.delivery.engine_commands import CommandTable
from agent_tools.delivery.engine_runs import Refused, load

STAGED = ".procedure-next"


@dataclass(frozen=True)
class Kept: ...


@dataclass(frozen=True)
class Migrated:
    source: str
    target: str
    changed: tuple[str, ...]


@dataclass(frozen=True)
class Moved:
    reason: str


def digest(directory: Path) -> str | None:
    sums = directory / "SHA256SUMS"
    return hashlib.sha256(sums.read_bytes()).hexdigest() if sums.is_file() else None


def _pending(run_dir: Path, directory: Path, run: dict) -> engine_core.Action:
    from agent_tools.delivery import engine_shell  # engine_shell imports this module
    procedure = load(directory / f"{run['procedure']}.json")
    events = engine_shell.core_events(run_dir, engine_ledger.replay(run_dir / "events.jsonl"), engine_core.group_ids(procedure))
    return engine_core.replay(procedure, engine_rounds.run_inputs(run_dir, procedure, run["inputs"]), events).action


def _on(directory: Path) -> dict[str, object]:
    return {f"{path.stem}/{step['id']}": step.get("on")
            for path in directory.glob("*.json") for step in load(path).get("steps", ())}


def _swap(run_dir: Path, source: str) -> None:
    copy, kept = run_dir / "procedure", run_dir / f"procedure-{source}"
    if copy.exists():
        shutil.rmtree(copy) if kept.exists() else copy.rename(kept)  # kept: the same bytes
    (run_dir / STAGED).rename(copy)


def finish(run_dir: Path) -> None:
    last = [e for e in engine_ledger.replay(run_dir / "events.jsonl") if e["event"] == "procedure_migrated"][-1:]
    if last and digest(run_dir / "procedure") != last[0]["to"]:
        if digest(run_dir / STAGED) != last[0]["to"]:
            raise engine_ledger.LedgerError(f"the procedure copy is not {last[0]['to']} and no staged copy is left")
        _swap(run_dir, last[0]["from"])


def migrate(run_dir: Path, source: Path, table: CommandTable) -> Kept | Migrated | Moved:
    finish(run_dir)
    if not engine_check.verdict(run_dir / "procedure", table.project_ids(), caps=False)[1].get("refusals"):
        return Kept()
    checked = engine_check.verdict(source, table.project_ids(), caps=True)[1]
    if checked.get("refusals") or checked.get("breaches"):
        raise Refused(str((checked.get("refusals", []) + checked.get("breaches", []))[0]))
    run, staged = engine_ledger.read_run(run_dir), run_dir / STAGED
    try:
        load(run_dir / "procedure" / f"{run['procedure']}.json")
    except ValueError:  # a copy that does not parse is not migrated: nothing is written and the caller's refusal stands
        return Kept()
    shutil.rmtree(staged, ignore_errors=True)  # a staging a cut left before its event was appended
    engine_ledger.copy_procedures(source, staged)
    try:
        if _pending(run_dir, run_dir / "procedure", run) != _pending(run_dir, staged, run):
            raise engine_core.CoreError("the ledger reaches another pending action through the source")
    except engine_core.CoreError as error:
        shutil.rmtree(staged)
        return Moved(str(error))
    old, new = _on(run_dir / "procedure"), _on(staged)
    changed = sorted(name for name in old.keys() | new.keys() if old.get(name) != new.get(name))
    result = Migrated(digest(run_dir / "procedure"), digest(staged), tuple(changed))
    engine_ledger.append_event(run_dir, {
        "event": "procedure_migrated", "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "from": result.source, "to": result.target, "changed": changed})
    _swap(run_dir, result.source)
    return result
