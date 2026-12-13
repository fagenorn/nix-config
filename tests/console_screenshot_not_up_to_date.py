"""The picture run's desk while the stream is broken and after it is back (#2697).

`shoot_not_up_to_date` serves the `page.html` of the `agent_tools.console` package it imports over a loopback door whose update
stream sends one desk view and ends, refuses the next request with the door's 403 (a browser closes an EventSource for good on
it, so the page opens a new one itself) and holds the one after until the shot is taken. At `WIDTHS` (1440 and 390 px) it writes
`not-up-to-date-<width>.png` while `#offline` shows over the last view, then admits the held request and writes
`back-up-to-date-<width>.png` once the fresh view is drawn; the pictures are rewritten on each run and never committed.
`shot_misses` judges each picture: the line must be shown in the first and hidden in the second, with no sideways scroll and no
picture over `pictures.MAX_BYTES`.

`just console-screenshots` runs this as its own command after the states. A failing run of either fails the recipe.
`python3 -m tests.console_screenshot_not_up_to_date --out <dir>` runs it alone.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from agent_tools.console import pictures
from agent_tools.console.peer import UNREADABLE_TEXT

from . import console_screenshot_clock as shot_clock
from .console_test_support import WORK_PAGE_PATH
from .console_desk_moments import NOW, moment_1, moment_2
from .console_screenshot_desk_moments import HEIGHT, Unavailable, served_page

TIER = "nightly"  # drawn by the console-screenshots recipe; launches a browser
WIDTHS = (1440, 390)
WAIT_MS = 30000  # a ceiling for each wait on the page, never a pause
RETRY_MS = 200  # the browser's own retry after the first stream ends
FIRST_HEADLINE = "You're done for now"
FRESH_HEADLINE = "2 cards need you"

READING = """() => ({
  headline: [...document.querySelectorAll('#statement h1')].map((n) => n.textContent.trim()),
  offline: { hidden: document.getElementById('offline').hidden, text: document.getElementById('offline').textContent },
  scroll_width: document.documentElement.scrollWidth,
})"""


class _Door(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, html: bytes, first: dict, fresh: dict):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.html, self.first, self.fresh = html, first, fresh
        self.streams = 0
        self.lock = threading.Lock()
        self.refused = threading.Event()  # set when the second stream request has been refused
        self.admit = threading.Event()
        self.closing = threading.Event()


class _Handler(BaseHTTPRequestHandler):
    def reply(self, status: int, kind: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def view(self, frame: dict, retry: bool) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        head = f"retry: {RETRY_MS}\n\n" if retry else ""
        self.wfile.write(f"{head}event: view\ndata: {json.dumps(frame)}\n\n".encode())
        self.wfile.flush()

    def do_GET(self) -> None:
        if self.path == WORK_PAGE_PATH:
            self.reply(200, "text/html; charset=utf-8", self.server.html)
        elif self.path == "/api/stream":
            with self.server.lock:
                self.server.streams += 1
                number = self.server.streams
            try:
                if number == 1:
                    self.view(self.server.first, retry=True)
                elif number == 2:
                    self.reply(403, "text/plain", UNREADABLE_TEXT.encode())
                    self.server.refused.set()
                else:
                    self.server.admit.wait()
                    self.view(self.server.fresh, retry=False)
                    self.server.closing.wait()
            except OSError:
                pass
        else:
            self.reply(404, "text/plain", b"")

    def log_message(self, format, *args) -> None:
        pass


def shot_misses(label: str, reading: dict, line_shown: bool, width: int, size: int) -> list[str]:
    """What one picture's reading gets wrong: the line, a sideways scroll, an oversize picture."""
    misses = []
    shown = not reading["offline"]["hidden"] and reading["offline"]["text"].strip() != ""
    if line_shown and not shown:
        misses.append(f"{label}: the line says nothing while the view is not up to date")
    if not line_shown and shown:
        misses.append(f"{label}: the line still shows after the fresh view")
    if reading["scroll_width"] > width:
        misses.append(f"{label}: scrolls sideways ({reading['scroll_width']} > {width})")
    if size > pictures.MAX_BYTES:
        misses.append(f"{label}: {size} bytes, over the {pictures.MAX_BYTES} a picture may be")
    return misses


def _shoot(browser, width: int, out: Path) -> tuple[list[Path], list[str]]:
    door = _Door(served_page(), moment_1(), moment_2())
    threading.Thread(target=door.serve_forever, daemon=True).start()
    page = shot_clock.open_page(browser, width, HEIGHT, NOW / 1000)
    page.set_default_timeout(WAIT_MS)
    try:
        page.goto(f"http://127.0.0.1:{door.server_address[1]}{WORK_PAGE_PATH}")
        if not door.refused.wait(WAIT_MS / 1000):
            raise TimeoutError(f"{width} px: the page never asked to refresh")
        page.wait_for_function("() => !document.getElementById('offline').hidden")
        first = out / f"not-up-to-date-{width}.png"
        reading = page.evaluate(READING)
        shot_clock.screenshot(page, first)
        misses = shot_misses(first.name, reading, True, width, first.stat().st_size)
        if reading["headline"] != [FIRST_HEADLINE]:
            misses.append(f"{first.name}: the last view reads {reading['headline']}, not {[FIRST_HEADLINE]}")
        door.admit.set()
        page.wait_for_function(
            "(h) => [...document.querySelectorAll('#statement h1')].some((n) => n.textContent.trim() === h)", arg=FRESH_HEADLINE)
        back = out / f"back-up-to-date-{width}.png"
        reading = page.evaluate(READING)
        shot_clock.screenshot(page, back)
        misses += shot_misses(back.name, reading, False, width, back.stat().st_size)
        return [first, back], misses
    finally:
        page.close()
        door.admit.set()
        door.closing.set()
        door.shutdown()
        door.server_close()


def shoot_not_up_to_date(out: Path, widths: tuple[int, ...] = WIDTHS) -> tuple[list[Path], list[str]]:
    """Draw the desk not up to date and back at each width under `out`; the pictures and the misses."""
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
            for width in widths:
                shot, missed = _shoot(browser, width, out)
                paths += shot
                misses += missed
        finally:
            browser.close()
    return paths, misses


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="console-screenshot-not-up-to-date", description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", required=True, help="the directory the PNG files go to")
    args = parser.parse_args(argv)
    try:
        paths, misses = shoot_not_up_to_date(Path(args.out))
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
