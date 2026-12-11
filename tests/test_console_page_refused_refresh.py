"""What the owner page shows after one refused refresh, in a real Chromium (#2691).

The door refuses a connection it cannot read with a 403 (`peer.UNREADABLE_TEXT`, `Connection: close`). A
browser's EventSource closes for good on a non-200 answer, so the page is pinned here as it is: the last
view kept, "Reconnecting…" in `#conn` and no further stream request. The test changes nothing on the page.

Run: just test-files tests/test_console_page_refused_refresh.py
"""
import http.server
import json
import threading
import time
import unittest

from agent_tools.console.peer import UNREADABLE_TEXT

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)
from .console_browser import LAUNCH_ARGS, chromium_or_skip
from .test_console_controls import PAGE

TIER = "integration"  # it drives Chromium against a local server

HEADLINE = "Refresh survives only until the door refuses"
FRAME = {
    "statement": {"inbox_items": 0, "headline": HEADLINE, "sentence": "ok", "stale": False},
    "inbox": {"open": [], "answered": []},
    "project_count": 0, "entries": [], "unmanaged": [],
}
RETRY_MS = 200
WAIT_SECONDS = 1.5  # several retry intervals: a third request would have arrived


class Door(http.server.ThreadingHTTPServer):
    """A local console: page.html, one `view` frame on the first stream and the door's 403 on the next."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), DoorHandler)
        self.stream_requests = 0
        self.second_request = threading.Event()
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

    def do_GET(self):
        if self.path == "/":
            html = PAGE.read_text(encoding="utf-8").replace("__CONSOLE_TOKEN__", "test-token")
            self.reply(200, "text/html", html.encode())
        elif self.path == "/api/stream":
            with self.server.lock:
                self.server.stream_requests += 1
                number = self.server.stream_requests
            if number == 1:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(f"retry: {RETRY_MS}\n\nevent: view\ndata: {json.dumps(FRAME)}\n\n".encode())
                self.wfile.flush()
            else:
                self.server.second_request.set()
                self.reply(403, "text/plain", UNREADABLE_TEXT.encode())
        else:
            self.reply(204, "text/plain", b"")


class RefusedRefreshTest(unittest.TestCase):
    def test_a_refused_stream_reconnect_leaves_the_page_as_it_is_pinned(self):
        chromium_or_skip(self)
        from playwright.sync_api import sync_playwright
        door = Door()
        threading.Thread(target=door.serve_forever, daemon=True).start()
        self.addCleanup(door.server_close)
        self.addCleanup(door.shutdown)
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        browser = pw.chromium.launch(args=LAUNCH_ARGS)
        self.addCleanup(browser.close)
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(f"http://127.0.0.1:{door.server_address[1]}/")
        self.assertTrue(door.second_request.wait(10), "the page never asked to refresh")
        time.sleep(WAIT_SECONDS)
        shown = page.evaluate("""() => ({
          statement: document.getElementById("statement").textContent,
          conn: document.getElementById("conn").textContent })""")
        self.assertIn(HEADLINE, shown["statement"])
        self.assertEqual(shown["conn"], "Reconnecting…")
        self.assertEqual(door.stream_requests, 2)
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
