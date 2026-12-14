"""The picture run's desk moments: the desk page drawn from the derived views of the ten moments of #2303, #2401, #2398, #2402 and #2490.

`tests/console_desk_moments.py` derives one view for each moment (a manager that stated a wait while three runs move; two open
cards while the same three move; a stalled sprint with one card open; five cards and six stopped runs; an old open card beside a
newer stated wait with its reason; an open card beside work finished since it opened; a manager that could not be woken, #2398; a held
sprint, an owner's question and a brief of a sprint a colleague started, which the desk reads "waits on <login>", #2402; a typed wait on a delivery run that is alive and the same wait once the run ended, #2490,
drawn with the helper's line after the sentence). `shoot_desk_moments`
serves the `page.html` of the `agent_tools.console` package it imports over a loopback server whose update stream sends each view
as its one frame, draws it at `MOMENT_WIDTHS` (1440 and 390 px) and writes `desk-moment-<n>-<width>.png` under the output
directory; the pictures are rewritten on each run and never committed. Each page is then read: the headline and the label and
sentence of each sprint row it draws must be those `MOMENTS` states, which are the expectations of
`tests/test_console_view_desk_moments.py` and `tests/test_console_page_desk_rows.py`, written out here and never read from the
view under test. A moment whose drawn headline or row differs, or is missing, is a miss, and so is a sideways scroll or a picture
over `pictures.MAX_BYTES`. The views carry no engine ledgers, so the rows draw no lane (proven by `tests/test_console_view_lanes.py`).

A base run is this command run from this checkout with a checkout of the integration branch's `python/` first on PYTHONPATH: it
derives the base's views, serves the base's page, and those pictures are the before set. It judges only the sideways scroll and the
picture size, because the text it draws is what the change alters. The same command with this checkout's `python/` draws the after
set and also judges each moment's headline and rows.

`just console-screenshots` runs this as its own command after the states. A failing run of either fails the recipe.
`python3 -m tests.console_screenshot_desk_moments --out <dir>` runs it alone.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
from collections.abc import Collection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import agent_tools.console
from agent_tools.console import pictures

from . import console_screenshot_clock as shot_clock
from .console_test_support import WORK_PAGE_PATH
from .console_desk_moments import (
    COLLEAGUE, HELPER_NOW, HELPER_REASON, MOMENT_8_NOW, NOW, UNWAKEABLE_NOW, WAIT_REASON, moment_1, moment_2, moment_3, moment_4, moment_5, moment_6,
    moment_7, moment_8, moment_9, moment_10)
from .test_console_view import MIN, R

TIER = "nightly"  # drawn by the console-screenshots recipe; launches a browser
MOMENT_WIDTHS = (1440, 390)
HEIGHT = 900
BUILDING = "Building 3 issues: “Resume the import”, “Retry on a crash” and 1 more"

# (moment, its view, the milliseconds its page clock stands at, the headline, the (label, sentence) rows it draws)
MOMENTS = (
    (1, moment_1, NOW, "You're done for now", [("moving on its own", BUILDING)]),
    (2, moment_2, NOW, "2 cards need you", [("waits on you", BUILDING)]),
    (3, moment_3, R + 120 * MIN, "1 card needs you", [("waits on you", "nothing is running")]),
    (4, moment_4, NOW, "5 cards need you", []),
    (5, moment_5, R + 5 * MIN, "1 card needs you", [("1 card open", f"waiting until Thu 12:01: {WAIT_REASON}")]),
    (6, moment_6, R + 5 * MIN, "1 card needs you", [("waits on you", "Just finished: “Resume the import”")]),
    (7, moment_7, UNWAKEABLE_NOW, "1 card needs you", [("waits on you", "waiting for you: the manager cannot be woken")]),
    (8, moment_8, MOMENT_8_NOW, "2 cards need you", [
        ("may be stuck", "nothing is running"),
        ("waits on you", "waiting for your answer: Which store keeps the checkpoints?"),
        ("waits on " + COLLEAGUE, f"waiting for {COLLEAGUE}'s approval of the brief")]),
    (9, moment_9, HELPER_NOW, "You're done for now", [("moving on its own", "Building 1 issue: “Resume the import”")]),
    (10, moment_10, HELPER_NOW, "You're done for now", [("may be stuck", "nothing is running")]),
)

# The helper line (#2490) the page draws under the row of a typed wait, by moment; the other moments draw none.
HELPER_LINES = {9: f"{HELPER_REASON}: still running, waited 12 min", 10: f"{HELPER_REASON}: it has ended, and the manager has still waited 12 min"}

# The drawn headline and each running row's label and sentence, as the page holds them.
READING = """() => ({
  headline: [...document.querySelectorAll('#statement h1')].map((n) => n.textContent.trim()),
  rows: [...document.querySelectorAll('#projects li.sprint')].map((row) => [
    (row.querySelector('.sprint-ball') || {textContent: ''}).textContent.trim(),
    (row.querySelector('.sp-now') || {textContent: ''}).textContent.trim()]),
  helpers: [...document.querySelectorAll('#projects li.sprint .sp-helper')].map((n) => {
    const box = n.getBoundingClientRect();
    return {text: n.textContent.trim(), left: box.left, right: box.right, height: box.height};
  }),
  scroll_width: document.documentElement.scrollWidth,
})"""


class Unavailable(Exception):
    """No Playwright or no Chromium to launch."""


class _Desk(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, html: bytes, frame: bytes):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.html, self.frame, self.closing = html, frame, threading.Event()


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/api/stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(b"event: view\ndata: " + self.server.frame + b"\n\n")
                self.wfile.flush()
                self.server.closing.wait()
            except OSError:
                pass
            return
        body, kind, status = (self.server.html, "text/html; charset=utf-8", 200) if self.path == WORK_PAGE_PATH else (b"", "text/plain", 404)
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args) -> None:
        pass


def console_dir() -> Path:
    """The directory of the `agent_tools.console` package this run imported."""
    return Path(next(iter(agent_tools.console.__path__)))


def branch_run(served: Path | None = None) -> bool:
    """True when the console package served is this checkout's own; a base run serves another checkout's."""
    here = Path(__file__).resolve().parents[1] / "python/agent_tools/console"
    return Path(served if served is not None else console_dir()).resolve() == here.resolve()


def served_page() -> bytes:
    return (console_dir() / "page.html").read_bytes()


def _shoot(browser, number: int, derived: dict, clock_ms: int, width: int, out: Path) -> tuple[Path, dict]:
    server = _Desk(served_page(), json.dumps(derived).encode())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    page = shot_clock.open_page(browser, width, HEIGHT, clock_ms / 1000)
    try:
        page.goto(f"http://127.0.0.1:{server.server_address[1]}{WORK_PAGE_PATH}")
        page.wait_for_selector("#statement h1")
        reading = page.evaluate(READING)
        path = out / f"desk-moment-{number}-{width}.png"
        shot_clock.screenshot(page, path)
        return path, reading
    finally:
        page.close()
        server.closing.set()
        server.shutdown()
        server.server_close()


def moment_misses(label: str, reading: dict, headline: str, rows: list, helper: str | None = None,
                  width: int | None = None) -> list[str]:
    """What a drawn page's reading gets wrong about the headline, the rows and the helper line the moment's view tests expect.

    The helper lines drawn must be exactly `helper` (none when it is None), and each must show: some height, and inside `width`."""
    misses = []
    lines = reading.get("helpers", [])
    if [line["text"] for line in lines] != ([] if helper is None else [helper]):
        misses.append(f"{label}: the helper lines read {[line['text'] for line in lines]}, not {[] if helper is None else [helper]}")
    for line in lines:
        if line["height"] <= 0 or line["left"] < 0 or (width is not None and line["right"] > width):
            misses.append(f"{label}: the helper line is not shown inside the page ({line['left']}..{line['right']}, height {line['height']})")
    if reading["headline"] != [headline]:
        misses.append(f"{label}: the headline reads {reading['headline']}, not {[headline]}")
    for row in rows:
        if tuple(row) not in map(tuple, reading["rows"]):
            misses.append(f"{label}: no row reads {row}; the page draws {reading['rows']}")
    if len(reading["rows"]) != len(rows):
        misses.append(f"{label}: {len(reading['rows'])} rows are drawn, not {len(rows)}")
    return misses


def reading_misses(label: str, reading: dict, headline: str, rows: list, width: int, size: int, branch: bool,
                   helper: str | None = None) -> list[str]:
    """The misses of one picture: the moment's text on a branch run, then a sideways scroll and an oversize picture on any run."""
    misses = moment_misses(label, reading, headline, rows, helper, width) if branch else []
    if reading["scroll_width"] > width:
        misses.append(f"{label}: scrolls sideways ({reading['scroll_width']} > {width})")
    if size > pictures.MAX_BYTES:
        misses.append(f"{label}: {size} bytes, over the {pictures.MAX_BYTES} a picture may be")
    return misses


def shoot_desk_moments(out: Path, widths: tuple[int, ...] = MOMENT_WIDTHS, branch: bool | None = None,
                       numbers: Collection[int] | None = None) -> tuple[list[Path], list[str]]:
    """Draw each moment at each width under `out`; the pictures and the misses (empty when every moment reads as expected).

    `branch` None means `branch_run()`: a base run judges the layout only. `numbers` None draws every moment, else only those."""
    branch = branch_run() if branch is None else branch
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as error:
        raise Unavailable("playwright is not installed") from error
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    misses: list[str] = []
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(args=shot_clock.LAUNCH_ARGS)
        except Error as error:
            raise Unavailable(f"no Chromium to launch: {' '.join(str(error).split())[:120]}") from error
        try:
            for number, derive, clock_ms, headline, rows in (m for m in MOMENTS if numbers is None or m[0] in numbers):
                derived = derive()
                for width in widths:
                    path, reading = _shoot(browser, number, derived, clock_ms, width, out)
                    paths.append(path)
                    misses += reading_misses(path.name, reading, headline, rows, width, path.stat().st_size, branch,
                                             HELPER_LINES.get(number))
        finally:
            browser.close()
    return paths, misses


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="console-screenshot-desk-moments", description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", required=True, help="the directory the PNG files go to")
    args = parser.parse_args(argv)
    try:
        paths, misses = shoot_desk_moments(Path(args.out))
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
