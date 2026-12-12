"""The Work list's phone-width shape, laid out in a real Chromium (#2635).

The paused fold applies at phone width only (480 px and under, ADR-console-133): above it the page draws every paused row plainly,
as before. `READ` is the browser reading: the turn-count line's "<n> paused", the fold's summary text and whether it is displayed, and
how many of the five paused rows the owner can see.
The test replays the thirteen-row frame (1 waits on the owner, 7 move, 5 are paused) into the real page at 1440 and 390 px.

Run: just test-files tests/test_console_page_phone_lanes.py
"""
import re
import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .console_browser import LAUNCH_ARGS, chromium_or_skip
from .test_console_controls import CONSOLE_URL, PAGE_STUBS, SETTLE, served
from .test_console_page_paused_fold import PAUSED_ROWS, frame

TIER = "integration"  # it drives Chromium against the real page

WIDE = 1440
PHONE = 390

READ = """(() => {
  const drawn = (n) => n.checkVisibility({ visibilityProperty: true }); // false in a closed details' hidden content too
  const summary = document.querySelector("#projects details.paused-fold > summary");
  const count = document.querySelector("#projects .turn-count");
  const rows = Array.from(document.querySelectorAll("#projects details.paused-fold li.sprint"));
  return {
    count: count === null ? null : count.textContent,
    summary: summary === null ? null : summary.textContent,
    summaryShown: summary !== null && getComputedStyle(summary).display !== "none",
    rows: rows.length,
    rowsShown: rows.filter(drawn).length,
  };
})()"""


class PhoneLanesTest(unittest.TestCase):
    def read_at(self, browser, width: int, tap: bool = False) -> dict:
        page = browser.new_page(viewport={"width": width, "height": 900})
        self.addCleanup(page.close)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.route(f"{CONSOLE_URL}/**", served)
        page.add_init_script(PAGE_STUBS)
        page.clock.install(time=0)
        page.clock.set_system_time(0)
        page.goto(CONSOLE_URL + "/")
        page.evaluate(SETTLE)
        page.evaluate("(view) => window.__step({ frame: view })", frame())
        page.evaluate(SETTLE)
        found = {"before": page.evaluate(READ)}
        if tap:
            page.click("#projects details.paused-fold > summary")
            page.evaluate(SETTLE)
            found["after"] = page.evaluate(READ)
        self.assertEqual(errors, [], f"the page threw at {width}")
        return found

    def test_the_paused_fold_applies_at_390_only_and_agrees_with_the_count_line_at_1440_and_390(self) -> None:
        chromium_or_skip(self)
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        browser = pw.chromium.launch(args=LAUNCH_ARGS)
        self.addCleanup(browser.close)
        paused = len(PAUSED_ROWS)
        wide = self.read_at(browser, WIDE)["before"]
        self.assertFalse(wide["summaryShown"], "the fold's summary is not displayed above phone width")
        self.assertEqual(wide["rows"], paused)
        self.assertEqual(wide["rowsShown"], paused, "all the paused rows are drawn plainly at 1440")
        self.assertEqual(int(re.search(r"(\d+) paused", wide["count"]).group(1)), wide["rowsShown"],
                         "the count line agrees with the rows shown")
        phone = self.read_at(browser, PHONE, tap=True)
        self.assertEqual(phone["before"]["summary"], f"{paused} paused")
        self.assertTrue(phone["before"]["summaryShown"])
        self.assertEqual(int(re.search(r"(\d+) paused", phone["before"]["count"]).group(1)), paused,
                         "the summary reads the number the count line reads")
        self.assertEqual(phone["before"]["rowsShown"], 0, "the paused rows are folded at 390 until the summary is tapped")
        self.assertEqual(phone["after"]["rowsShown"], paused, "a tap on the summary shows all the paused rows")


if __name__ == "__main__":
    unittest.main()
