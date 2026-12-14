"""The pictures a look shoot takes: the states LOOK_STATES names, each at 1440 and 390 px (#2708).

`python3 -m tests.console_look_screenshots --out DIR` reads the comma list in LOOK_STATES and drops every name that is
not a console screenshot state or a desk moment (`desk-moment-<n>`, the `MOMENTS` of `console_screenshot_desk_moments`, #2753).
It writes `<state>-1440.png` and `<state>-390.png` for each state left, prints each path
and exits 0; with none left it writes nothing and exits 0. An unset or empty list is a one-line reason on stderr, exit 2
and nothing created; so is a missing playwright or Chromium. It runs none of `console_screenshots.main`'s judging lines
and writes no sheet, so a style miss never fails a look's run.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import console_screenshot_clock as shot_clock, console_screenshots as shots
from .console_screenshot_desk_moments import MOMENTS, Unavailable as MomentsUnavailable, shoot_desk_moments

WIDTHS = (1440, 390)


def known_states(listed: str) -> list[str]:
    """The listed names that are console screenshot states, once each, in the order listed."""
    names = (name.strip() for name in listed.split(","))
    return [name for name in dict.fromkeys(names) if name in shots.STATES]


def known_moments(listed: str) -> list[int]:
    """The numbers of the listed `desk-moment-<n>` names that are a desk moment, once each, in the order listed."""
    names = (name.strip() for name in listed.split(","))
    numbers = {f"desk-moment-{number}": number for number, *_ in MOMENTS}
    return [numbers[name] for name in dict.fromkeys(names) if name in numbers]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="console-look-screenshots",
                                     description="Shoot the states LOOK_STATES names at 1440 and 390 px.")
    parser.add_argument("--out", required=True, help="the directory the PNG files go to")
    args = parser.parse_args(argv)
    listed = os.environ.get("LOOK_STATES", "")
    if not listed.strip():
        print("console-look-screenshots: LOOK_STATES is unset or empty; it names the states to shoot", file=sys.stderr)
        return 2
    states, moments = known_states(listed), known_moments(listed)
    if not states and not moments:
        return 0
    try:
        with shot_clock.sandboxed_environ():
            paths = [shot.path for shot in shots.capture(Path(args.out), states=states, widths=WIDTHS)] if states else []
            if moments:  # the moments' text is judged by `console_screenshot_desk_moments`, never by a look's run
                paths += shoot_desk_moments(Path(args.out), WIDTHS, False, moments)[0]
    except (shots.Unavailable, MomentsUnavailable) as error:
        print(f"console-look-screenshots: {error}", file=sys.stderr)
        return 2
    for path in paths:
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
