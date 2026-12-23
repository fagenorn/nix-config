"""What the owner page does after one refused refresh, in a real Chromium (#2691, #2697).

The door refuses a connection it cannot read with a 403 (`peer.UNREADABLE_TEXT`, `Connection: close`). A
browser's EventSource closes for good on a non-200 answer, so the page opens a new one itself. Pinned here:
after the refusal the last view stays drawn under `#offline` ("Not up to date since 14:22. Trying again.")
with "Not connected" in `#conn`; the page then asks for the stream a third time without a reload, and when
the door admits it the fresh view is drawn, `#offline` is hidden and `#conn` is empty.

Run: just test-files tests/test_console_page_refused_refresh.py
"""
import http.server
import json
import threading
import unittest
from datetime import datetime, timezone

from agent_tools.console.peer import UNREADABLE_TEXT

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)
from .console_browser import LAUNCH_ARGS, chromium_or_skip
from .console_test_support import WORK_PAGE_PATH
from .test_console_controls import PAGE

TIER = "nightly"  # quarantined retired legacy daemon / console browser test

HEADLINE = "Refresh survives only until the door refuses"
FRESH_HEADLINE = "The door admitted the third try"
OPENED_AT = datetime(2026, 12, 11, 14, 22, tzinfo=timezone.utc)  # the page's fixed "now"
WAIT_MS = 15000  # a ceiling for each wait on the page, never a pause
RETRY_MS = 200  # the browser's own retry after the first stream ends


def frame(headline: str) -> dict:
    return {
        "statement": {"inbox_items": 0, "headline": headline, "sentence": "ok", "stale": False},
        "inbox": {"open": [], "answered": []},
        "project_count": 0, "entries": [], "unmanaged": [],
    }


class Door(http.server.ThreadingHTTPServer):
    """A local console: page.html; the first stream sends one view and ends, the second is refused with the
    door's 403, the third is held until `admit` is set and then sends a fresh view and stays open."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), DoorHandler)
        self.page_requests = 0
        self.stream_requests = 0
        self.requests = [threading.Event() for _ in range(3)]  # set as the 1st, 2nd and 3rd stream request arrives
        self.admit = threading.Event()
        self.done = threading.Event()
        self.lock = threading.Lock()


class DoorHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status: int, content_type: str, body: bytes):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def send_view(self, headline: str):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(f"retry: {RETRY_MS}\n\nevent: view\ndata: {json.dumps(frame(headline))}\n\n".encode())
        self.wfile.flush()

    def do_GET(self):
        if self.path == WORK_PAGE_PATH:
            with self.server.lock:
                self.server.page_requests += 1
            html = PAGE.read_text(encoding="utf-8").replace("__CONSOLE_TOKEN__", "test-token")
            self.reply(200, "text/html", html.encode())
        elif self.path == "/api/stream":
            with self.server.lock:
                self.server.stream_requests += 1
                number = self.server.stream_requests
            if number <= len(self.server.requests):
                self.server.requests[number - 1].set()
            if number == 1:
                self.send_view(HEADLINE)
            elif number == 2:
                self.reply(403, "text/plain", UNREADABLE_TEXT.encode())
            else:
                self.server.admit.wait(WAIT_MS / 1000)
                self.send_view(FRESH_HEADLINE)
                self.server.done.wait(WAIT_MS / 1000)  # the stream stays open: no fourth request
        else:
            self.reply(204, "text/plain", b"")


READ_PAGE = """({
  statement: document.getElementById("statement").textContent,
  offline: { hidden: document.getElementById("offline").hidden, text: document.getElementById("offline").textContent },
  conn: document.getElementById("conn").textContent })"""  # what the owner sees, as one object


class RefusedRefreshTest(unittest.TestCase):
    def test_a_refused_stream_reconnect_is_asked_again_and_draws_the_fresh_view(self):
        chromium_or_skip(self)
        from playwright.sync_api import sync_playwright
        door = Door()
        threading.Thread(target=door.serve_forever, daemon=True).start()
        self.addCleanup(door.server_close)
        self.addCleanup(door.shutdown)
        self.addCleanup(door.done.set)
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        browser = pw.chromium.launch(args=LAUNCH_ARGS)
        self.addCleanup(browser.close)
        page = browser.new_page(timezone_id="UTC")
        page.set_default_timeout(WAIT_MS)
        page.clock.set_fixed_time(OPENED_AT)  # a known 14:22; the page's timers keep running
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(f"http://127.0.0.1:{door.server_address[1]}{WORK_PAGE_PATH}")
        self.assertTrue(door.requests[1].wait(WAIT_MS / 1000), "the page never asked to refresh")
        # The refusal has closed the source for good: read the page once the corner word says so, in one step.
        before = page.wait_for_function(
            f'() => document.getElementById("conn").textContent === "Not connected" ? {READ_PAGE} : null').json_value()
        self.assertIn(HEADLINE, before["statement"])
        self.assertEqual(before["offline"], {"hidden": False, "text": "Not up to date since 14:22. Trying again."})
        self.assertEqual(before["conn"], "Not connected")
        door.admit.set()
        page.wait_for_function(
            "(headline) => document.getElementById('statement').textContent.includes(headline)", arg=FRESH_HEADLINE)
        after = page.evaluate(f"() => {READ_PAGE}")
        self.assertTrue(door.requests[2].is_set(), "the page never asked a third time")
        self.assertEqual(door.stream_requests, 3)
        self.assertEqual(door.page_requests, 1)  # no reload
        self.assertNotIn(HEADLINE, after["statement"])
        self.assertEqual(after["offline"]["hidden"], True)
        self.assertEqual(after["conn"], "")
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
