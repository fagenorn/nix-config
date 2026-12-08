"""The picture run's account-out desk (issue 2400, AC4): the desk page drawn from the derived view of a sprint whose manager waits
for its account's reset, with and without another account having room, at 1440 and 390 px.

The sprint is approved and its manager is started on `work`, whose week allowance is used up until `U`; the no-progress mark was set
before that. With room, `home` has allowance left (`room=[A]` as the service would send it): the desk shows the one card that names
no step to press (the console moves the manager itself, #2418: the mark gates nothing) and the sprint's row says when it resumes. Without, `home` is out too: the desk shows no card and the row alone
says when it resumes. `shoot_account_out` serves the `page.html` of the `agent_tools.console` package it imports over a loopback
server whose update stream sends each view as its one frame (`console_screenshot_desk_moments`) and writes
`account-out-<case>-<width>.png` under the output directory; the pictures are rewritten on each run and never committed.

A base run is this command with a checkout of the integration branch's `python/` first on PYTHONPATH: it derives the base's view
(the keywords it does not know are left out), serves the base's page, and those pictures are the before set. It judges only the
sideways scroll. The same command with this checkout's `python/` draws the after set and also judges the card and the row.

`python3 -m tests.console_screenshot_account_out --out <dir>` runs it alone.
"""
from __future__ import annotations

import argparse
import dataclasses
import inspect
import json
import sys
import threading
from pathlib import Path

from agent_tools.console.view import derive_view

from . import console_screenshot_clock as shot_clock
from .console_screenshot_desk_moments import HEIGHT, MOMENT_WIDTHS, Unavailable, _Desk, branch_run, served_page
from .test_console_view import A, MIN, T0_MS, U, iso, out, started, state, with_manager

TIER = "nightly"  # drawn by hand with a Chromium; the recipe does not run it
NOW = T0_MS + 5 * MIN
KNOWN = "its account has no allowance left until"
READING = """() => ({
  cards: [...document.querySelectorAll('#inbox article.card.account-out')].map((n) => n.innerText.replace(/\\s+/g, ' ').trim()),
  buttons: [...document.querySelectorAll('#inbox article.card.account-out button')].map((n) => n.textContent.trim()),
  rows: [...document.querySelectorAll('#projects li.sprint .sp-now')].map((n) => n.textContent.trim()),
  scroll_width: document.documentElement.scrollWidth,
})"""


def derived(room: bool) -> dict:
    """The desk's view of the marked sprint whose manager's account is used up, `home` having room or not."""
    sprint = dataclasses.replace(with_manager(started(A)), no_progress_at=iso(T0_MS + MIN))
    capacity = out()
    other = {**capacity["profiles"][0], "profile": "home"}
    if room:
        other.update(state="ok", week_left=60, out_until=None)
    capacity["profiles"].append(other)
    wanted = {"capacity": capacity, "room": [A] if room else []}
    known = inspect.signature(derive_view).parameters
    return derive_view([state("p00", 1)], sprints={A: sprint}, now_ms=NOW,
                       **{name: value for name, value in wanted.items() if name in known})


def case_misses(label: str, reading: dict, room: bool, width: int, branch: bool) -> list[str]:
    """What a drawn desk gets wrong: a card missing, drawn without room or drawn with a button, a row that does not say when it resumes, a sideways scroll."""
    misses = []
    if branch:
        if room != (len(reading["cards"]) == 1):
            misses.append(f"{label}: {len(reading['cards'])} account-out cards are drawn, room is {room}")
        if room and reading["buttons"] != []:
            misses.append(f"{label}: the card's buttons read {reading['buttons']}, not none: the auto card has no button")
        if not any(row.startswith(KNOWN) for row in reading["rows"]):
            misses.append(f"{label}: no row reads {KNOWN!r}; the page draws {reading['rows']}")
    if reading["scroll_width"] > width:
        misses.append(f"{label}: scrolls sideways ({reading['scroll_width']} > {width})")
    return misses


def _shoot(browser, case: str, view: dict, width: int, out_dir: Path) -> tuple[Path, dict]:
    server = _Desk(served_page(), json.dumps(view).encode())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    page = shot_clock.open_page(browser, width, HEIGHT, NOW / 1000)
    try:
        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
        page.wait_for_selector("#statement h1")
        reading = page.evaluate(READING)
        path = out_dir / f"account-out-{case}-{width}.png"
        shot_clock.screenshot(page, path)
        return path, reading
    finally:
        page.close()
        server.closing.set()
        server.shutdown()
        server.server_close()


def shoot_account_out(out_dir: Path, widths: tuple[int, ...] = MOMENT_WIDTHS,
                      branch: bool | None = None) -> tuple[list[Path], list[str]]:
    """Draw each case at each width under `out_dir`; the pictures and the misses (empty when the desk reads as expected)."""
    branch = branch_run() if branch is None else branch
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as error:
        raise Unavailable("playwright is not installed") from error
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    misses: list[str] = []
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(args=shot_clock.LAUNCH_ARGS)
        except Error as error:
            raise Unavailable(f"no Chromium to launch: {' '.join(str(error).split())[:120]}") from error
        try:
            for case, room in (("room", True), ("alone", False)):
                view = derived(room)
                for width in widths:
                    path, reading = _shoot(browser, case, view, width, out_dir)
                    paths.append(path)
                    misses += case_misses(path.name, reading, room, width, branch)
        finally:
            browser.close()
    return paths, misses


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="console-screenshot-account-out", description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", required=True, help="the directory the PNG files go to")
    args = parser.parse_args(argv)
    try:
        paths, misses = shoot_account_out(Path(args.out))
    except Unavailable as error:
        print(f"console-screenshots: {error}", file=sys.stderr)
        return 2
    for path in paths:
        print(path)
    for miss in misses:
        print(f"console-screenshots: {miss}")
    return 1 if misses else 0


if __name__ == "__main__":
    sys.exit(main())
