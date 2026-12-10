"""The trial switches of an engine run (#2525): which were on, read once when a run is created.

A trial changes one part of how the engine delivers an issue, behind a switch that is off unless the lead turns it on for
a host. The host sets at most one switch, by naming it in the environment variable `ENV` (`ENGINE_TRIAL_SWITCH`), so the
arms of a comparison do not mix; with the variable unset or empty every switch reads off. `SWITCHES` lists every switch a
trial declares: a trial adds its name there with the behaviour it switches. A value that is not one name of `SWITCHES` is
refused (`TrialError`), never read as every switch off, because a typo would otherwise put a run in the wrong arm.

`read` answers `{switch: bool}` for every switch of `SWITCHES`; a run records that answer on its first ledger event
(`run_started`) and in its history line (`trials`). A child run records its root run's answer.

A trial that compares concurrent arms lists its switch in `CONTROLLED` (#2485). A root run created while a controlled switch
is on also records its arm: `key(project, issue)` is `<project>#<issue>`, and `arm(project, issue)` is `trial` when the
sha256 of that key, read as an integer, is even, else `control`, so an issue lands in one arm every time. `record` answers the
`arm` and `arm_key` members the run records on `run_started` and in its history line (nothing while no controlled switch is
on). They are written once, when the root run is created, and a child copies them from its root's record, never from the
host environment, so a continued run keeps its arm; a run made before the record has none and counts as switch off. This
module changes no delivery behaviour: nothing here reads a switch to decide a step. The `one-review` route reads the record
elsewhere: the parent procedures' `review-arm` step (`issue-setup review-arm`) answers `one` for an eligible trial-arm run, which
calls `direct-one` (`direct` with its light review session replaced by `fail-proof grade`), and every other answer calls `direct`."""

from __future__ import annotations

import hashlib
from typing import Mapping

ENV = "ENGINE_TRIAL_SWITCH"
SWITCHES = ("one-builder", "one-review")
CONTROLLED = ("one-review",)  # the switches whose runs record an arm
ARMS = ("trial", "control")


class TrialError(Exception):
    """The host names a trial switch that no trial declares, or more than one."""


def read(environ: Mapping[str, str]) -> dict[str, bool]:
    """Every switch of `SWITCHES` with whether the host has it on."""
    named = environ.get(ENV, "").strip()
    if named and named not in SWITCHES:
        raise TrialError(f"{ENV} is {named!r}: it must name one of {', '.join(SWITCHES)} or be unset")
    return {name: name == named for name in SWITCHES}


def key(project: str, issue: int) -> str:
    """The input of the arm rule: the issue's project and number."""
    return f"{project}#{issue}"


def arm(project: str, issue: int) -> str:
    """`trial` when the sha256 of the issue's key is even, else `control`."""
    return ARMS[int(hashlib.sha256(key(project, issue).encode("utf-8")).hexdigest(), 16) % 2]


def record(trials: Mapping[str, bool], project: str, issue: int) -> dict[str, str]:
    """The `arm` and `arm_key` a run records when it is created under `trials`; empty with no controlled switch on."""
    if not any(trials.get(name) for name in CONTROLLED):
        return {}
    return {"arm": arm(project, issue), "arm_key": key(project, issue)}
