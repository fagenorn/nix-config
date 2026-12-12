"""The trial switches of an engine run (#2525): which were on, read once when a run is created.

A trial changes one part of how the engine delivers an issue, behind a switch that is off unless the lead turns it on for
a host. The host sets at most one switch, by naming it in the environment variable `ENV` (`ENGINE_TRIAL_SWITCH`), so the
arms of a comparison do not mix; with the variable unset or empty every switch reads off. `SWITCHES` lists every switch a
trial declares: a trial adds its name there with the behaviour it switches. A value that is not one name of `SWITCHES` is
refused (`TrialError`), never read as every switch off, because a typo would otherwise put a run in the wrong arm.

`read` answers `{switch: bool}` for every switch of `SWITCHES`; a run records that answer on its first ledger event
(`run_started`) and in its history line (`trials`). A child run records its root run's answer. `recorded` reads that record back from a run's store, so a
switch decides a step from what its run was created under, never from what the host has set since: the one-builder
switch steers the outline route's `lanes` step (`issue_setup`, `outline-lanes`)."""

from __future__ import annotations

from pathlib import Path
from typing import Mapping

from agent_tools.delivery import engine_ledger

ENV = "ENGINE_TRIAL_SWITCH"
SWITCHES = ("one-builder",)


class TrialError(Exception):
    """The host names a trial switch that no trial declares, or more than one."""


def read(environ: Mapping[str, str]) -> dict[str, bool]:
    """Every switch of `SWITCHES` with whether the host has it on."""
    named = environ.get(ENV, "").strip()
    if named and named not in SWITCHES:
        raise TrialError(f"{ENV} is {named!r}: it must name one of {', '.join(SWITCHES)} or be unset")
    return {name: name == named for name in SWITCHES}


def recorded(run_dir: Path) -> dict[str, bool]:
    """The switches a run recorded on its first event, or every switch off for a run made before the record."""
    events = engine_ledger.replay(Path(run_dir) / "events.jsonl")
    if events and events[0]["event"] == "run_started":
        return dict(events[0]["trials"])
    return read({})
