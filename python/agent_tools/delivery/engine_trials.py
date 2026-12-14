"""The trial switches of an engine run (#2525): which were on, read once when a run is created.

A trial changes one part of how the engine delivers an issue, behind a switch that is off unless the lead turns it on for
a host. The host sets at most one switch, by naming it in the environment variable `ENV` (`ENGINE_TRIAL_SWITCH`), so the
arms of a comparison do not mix; with the variable unset or empty every switch reads off. `SWITCHES` lists every switch a
trial declares: a trial adds its name there with the behaviour it switches. A value that is not one name of `SWITCHES` is
refused (`TrialError`), never read as every switch off, because a typo would otherwise put a run in the wrong arm.

`read` answers `{switch: bool}` for every switch of `SWITCHES`; a run records that answer on its first ledger event
(`run_started`) and in its history line (`trials`). A child run records its root run's answer. This module changes no
delivery behaviour itself. `recorded` reads that record back from a run's events, so a switch decides a step from what its
run was created under, never from what the host has set since. A record may name a switch that `SWITCHES` no longer lists
(a run made while `one-builder` was one): `recorded` hands it back as written and nothing reads it. `review-calibration` decides what blocks: with it on, the direct lane's independent review holds
back its non-fault critical and important findings (`independent_review.calibrate`, `held` in its reply), so only a fault
starts a fix round. It is off unless the host names it, and only the direct procedure is wired to it: a run of another
procedure records the switch but its review stores no `calibrated` true, and the landing body and the trial report read that.
`mechanical-fix` replaces the review of a mechanical fix (a failed check's fix on the verify route, a red required check's
fix and a merge from main on the landing and look routes) with the skipped-test lint of `mechanical_fix`; a route reads it
through `mechanical_fix.switched_on` and, with it off, walks the steps it always walked. `plan-review` (#2487) gates the design review of the outline route: with it
on, an outline listing no question, no risk and no path under a lane path set is posted and built with no design review
(`engine_graders`, `plan-review-gate`, read from `recorded` through the `trials` input of the `outline` procedure); a run that
recorded the switch off, or none, reviews every outline as before."""

from __future__ import annotations

from typing import Mapping, Sequence

ENV = "ENGINE_TRIAL_SWITCH"
SWITCHES = ("review-calibration", "mechanical-fix", "plan-review")
ENDED = ("one-builder",)  # switches a host can no longer set, still named by the history lines of runs made while they ran


class TrialError(Exception):
    """The host names a trial switch that no trial declares, or more than one."""


def read(environ: Mapping[str, str]) -> dict[str, bool]:
    """Every switch of `SWITCHES` with whether the host has it on."""
    named = environ.get(ENV, "").strip()
    if named and named not in SWITCHES:
        raise TrialError(f"{ENV} is {named!r}: it must name one of {', '.join(SWITCHES)} or be unset")
    return {name: name == named for name in SWITCHES}


def recorded(events: Sequence[Mapping]) -> dict[str, bool]:
    """The switches a run's ledger recorded on its first event, `run_started` (a child records its root's answer); every
    switch off when the run was made before the record, whatever the host has set now."""
    if events and events[0]["event"] == "run_started":
        return dict(events[0]["trials"])
    return read({})
