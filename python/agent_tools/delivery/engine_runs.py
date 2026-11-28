"""What the engine shell reads of a run's directory and an issue's runs, apart from walking them.

`Refused` is the shell's refusal (it re-exports it). `load` is the strict JSON object loader for every file the engine reads back (a duplicate key or a
non-finite literal is refused, as is a document that is not an object). `open_runs` keeps the runs
that are neither done nor superseded, and `unreadable_format` tells whether a run's procedure copy is
in a format the engine does not read. This module does not import the shell.
"""

from __future__ import annotations

import json
from pathlib import Path

from agent_tools.canonical import reject_duplicate_keys, reject_nonfinite_literal
from agent_tools.delivery import engine_ledger, procedure_terms


class Refused(Exception):
    """The procedure or the project cannot be run; nothing was created."""


def load(path: Path) -> dict:
    document = json.loads(path.read_text(encoding="utf-8"),
                          object_pairs_hook=reject_duplicate_keys,
                          parse_constant=reject_nonfinite_literal)
    if not isinstance(document, dict):
        raise ValueError(f"{path.name} is not a JSON object")
    return document


def open_runs(runs: list[Path]) -> list[Path]:
    open_runs = []
    for existing in runs:
        state = engine_ledger.fold(engine_ledger.read_run(existing),
                                   engine_ledger.replay(existing / "events.jsonl"),
                                   engine_ledger.process_alive)
        if not state.done and (state.stop or {}).get("name") != procedure_terms.SUPERSEDED:
            open_runs.append(existing)
    return open_runs


def unreadable_format(run_dir: Path) -> bool:
    """Whether the run's procedure copy is in a format the engine does not read; a copy that does
    not parse is not (it is refused later, by `_validate`)."""
    try:
        name = engine_ledger.read_run(run_dir)["procedure"]
        document = load(run_dir / "procedure" / f"{name}.json")
    except (ValueError, OSError, KeyError, engine_ledger.LedgerError):
        return False
    return not procedure_terms.readable_format(document.get("format"))
