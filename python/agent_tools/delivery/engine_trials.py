"""The trial switches of an engine run (#2525): which were on, read once when a run is created.

A trial changes one part of how the engine delivers an issue, behind a switch that is off unless the lead turns it on for
a host. The host sets at most one switch, by naming it in the environment variable `ENV` (`ENGINE_TRIAL_SWITCH`), so the
arms of a comparison do not mix; with the variable unset or empty every switch reads off. `SWITCHES` lists every switch a
trial declares: a trial adds its name there with the behaviour it switches. No trial is running, so `SWITCHES` is empty.
A value that is not one name of `SWITCHES` is refused (`TrialError`), never read as every switch off, because a typo would
otherwise put a run in the wrong arm; with no switch declared, every name is refused.

`read` answers `{switch: bool}` for every switch of `SWITCHES` (`{}` while none is declared); a run records that answer on
its first ledger event (`run_started`) and in its history line (`trials`). A child run records its root run's answer. This
module changes no delivery behaviour itself. `recorded` reads that record back from a run's events, so a switch decides a
step from what its run was created under, never from what the host has set since. A record may name a switch that
`SWITCHES` no longer lists, one of `ENDED` (a run made while `one-builder`, `review-calibration`, `mechanical-fix` or
`plan-review` was one): `recorded` hands it back as written, a run that recorded one still loads, and only the trial report
reads it (to compare the arms of such runs). An older run's record is never rewritten.
Review calibration (#2484) was a switch until #2848 and is what every run does: the independent review holds back its
non-fault critical and important findings (`independent_review.calibrate`), with no switch. The `mechanical-fix` switch
(#2486, a skipped-test lint in place of the review of a mechanical fix) and the `plan-review` switch (#2487, a gate that
skipped the design review of a plain outline) ended with their routes, which no procedure holds any more."""

from __future__ import annotations

from typing import Mapping, Sequence

ENV = "ENGINE_TRIAL_SWITCH"
SWITCHES: tuple[str, ...] = ()
ENDED = ("one-builder", "review-calibration", "mechanical-fix", "plan-review")  # switches a host can no longer set, still named by the history lines of runs made while they ran


class TrialError(Exception):
    """The host names a trial switch that no trial declares, or more than one."""


def read(environ: Mapping[str, str]) -> dict[str, bool]:
    """Every switch of `SWITCHES` with whether the host has it on."""
    named = environ.get(ENV, "").strip()
    if named and named not in SWITCHES:
        declared = ", ".join(SWITCHES) if SWITCHES else "none: no trial is running"
        raise TrialError(f"{ENV} is {named!r}: it must name one of the declared switches ({declared}) or be unset")
    return {name: name == named for name in SWITCHES}


def recorded(events: Sequence[Mapping]) -> dict[str, bool]:
    """The switches a run's ledger recorded on its first event, `run_started` (a child records its root's answer); every
    switch off when the run was made before the record, whatever the host has set now."""
    if events and events[0]["event"] == "run_started":
        return dict(events[0]["trials"])
    return read({})
