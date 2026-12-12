"""`held_findings`: what a stored independent-review result says about calibration (issue 2484).

A result the `independent-review` command stores has `held`, the findings the review held as not a fault, and
`calibrated`, whether the run's `review-calibration` switch reached the command (an outline-build review is given no
switches, so the switch recorded on its run did not change what blocked). `read` is the one reader of `held` for the
landing body and the trial report: a result with no `held` holds none, and a `held` that is not a list of findings (each
a map with a `class` of fault, rule or style and string `rule`, `severity` and `summary`) is a `ValueError`, so neither
reader counts a malformed list as zero findings or fails later on a wrong type."""

from __future__ import annotations

from typing import Mapping

CLASSES = ("fault", "rule", "style")
TEXTS = ("rule", "severity", "summary")


def read(result: object) -> list[dict]:
    """The findings the stored result `result` held; `ValueError` when the result or its `held` is malformed."""
    if not isinstance(result, Mapping):
        raise ValueError("the result is not an object")
    held = result.get("held", [])
    if not isinstance(held, list):
        raise ValueError("held is not a list")
    for each in held:
        if not (isinstance(each, dict) and each.get("class") in CLASSES
                and all(isinstance(each.get(name), str) for name in TEXTS)):
            raise ValueError(f"held holds a finding that is not one: {each!r}")
    return held


def calibrated(result: object) -> bool:
    """Whether the stored result says the review ran with `review-calibration` on."""
    return isinstance(result, Mapping) and result.get("calibrated") is True
