"""The Work list's phone-width shape, laid out in a real Chromium (#2635).

The paused fold applies at phone width only (480 px and under, ADR-console-133): above it the page draws every paused row plainly,
as before. `READ` is the browser reading: the turn-count line's "<n> paused", the fold's summary text and whether it is displayed, and
how many of the five paused rows the owner can see.
The line above the rows (`p.lane-what`, 480 px and under) says what a bar is and links to the lane key.
The tests replay the thirteen-row frame (1 waits on the owner, 7 move, 5 are paused) into the real page at 1440 and 390 px.

Run: just test-files tests/test_console_page_phone_lanes.py
"""
import json
import re
import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .console_browser import LAUNCH_ARGS, chromium_or_skip
from .console_screenshot_desk_rows import PAUSED_FOLD_SUMMARY
from .test_console_controls import CONSOLE_URL, PAGE_STUBS, SETTLE, served
from .test_console_page_desk_rows import TIME
from .test_console_page_paused_fold import PAUSED_ROWS, frame

TIER = "integration"  # it drives Chromium against the real page

WIDE = 1440
PHONE = 390

READ = """(() => {
  const drawn = (n) => n.checkVisibility({ visibilityProperty: true }); // false in a closed details' hidden content too
  const summary = document.querySelector(__FOLD_SUMMARY__);
  const count = document.querySelector("#projects .turn-count");
  const rows = Array.from(document.querySelectorAll("#projects details.paused-fold li.sprint"));
  return {
    count: count === null ? null : count.textContent,
    summary: summary === null ? null : summary.textContent,
    summaryShown: summary !== null && getComputedStyle(summary).display !== "none",
    rows: rows.length,
    rowsShown: rows.filter(drawn).length,
  };
})()""".replace("__FOLD_SUMMARY__", json.dumps(PAUSED_FOLD_SUMMARY))


WHAT = """(() => {
  const line = document.querySelector("#projects p.lane-what");
  const row = document.querySelector("#projects li.sprint");
  const key = document.querySelector("#projects ul.lane-legend");
  const link = line === null ? null : line.querySelector("a");
  const box = (n) => n.getBoundingClientRect();
  return {
    shown: line !== null && line.checkVisibility({ visibilityProperty: true }),
    text: line === null ? null : line.textContent,
    above: line !== null && row !== null && box(line).bottom <= box(row).top,
    hrefTarget: link === null ? null : link.getAttribute("href"),
    keyId: key === null ? null : key.id,
    keyInView: key !== null && box(key).top >= 0 && box(key).bottom <= window.innerHeight,
  };
})()"""


class PhoneLanesTest(unittest.TestCase):
    def read_at(self, browser, width: int, tap: bool = False, script: str = READ, link: str | None = None,
                time: dict | None = None) -> dict:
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
        view = frame() if time is None else {**frame(), "time": time}
        page.evaluate("(view) => window.__step({ frame: view })", view)
        page.evaluate(SETTLE)
        found = {"before": page.evaluate(script)}
        if link is not None:
            page.click(link)
            page.evaluate(SETTLE)
            found["after"] = page.evaluate(script)
        if tap:
            page.click(PAUSED_FOLD_SUMMARY)
            page.evaluate(SETTLE)
            found["after"] = page.evaluate(script)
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

    def test_at_390_a_line_above_the_first_row_says_what_a_bar_is_and_one_tap_reaches_the_key(self) -> None:
        chromium_or_skip(self)
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        browser = pw.chromium.launch(args=LAUNCH_ARGS)
        self.addCleanup(browser.close)
        phone = self.read_at(browser, PHONE, script=WHAT, time=TIME, link="#projects p.lane-what a")
        before = phone["before"]
        self.assertTrue(before["shown"], "the line is drawn at 390")
        self.assertIn("24 hours", before["text"])
        self.assertIn("colours", before["text"])
        self.assertTrue(before["above"], "the line sits above the first row")
        self.assertEqual(before["hrefTarget"], "#" + before["keyId"], "the link points at the lane key's id")
        self.assertFalse(before["keyInView"], "the key is under the rows, out of the first screen")
        self.assertTrue(phone["after"]["keyInView"], "one tap on the link brings the key into the viewport")
        wide = self.read_at(browser, WIDE, script=WHAT, time=TIME)["before"]
        self.assertFalse(wide["shown"], "the line is not displayed at 1440")


if __name__ == "__main__":
    unittest.main()
