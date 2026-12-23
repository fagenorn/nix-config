"""The Work list's phone-width shape, laid out in a real Chromium (#2635).

The paused fold applies at phone width only (480 px and under, ADR-console-134): above it the page draws every paused row plainly,
as before. `READ` is the browser reading: the turn-count line's "<n> paused", the fold's summary text and whether it is displayed, and
how many of the five paused rows the owner can see.
The line on the Work heading's row (`span.lane-what`, 480 px and under) says what a bar is and links to the lane key. It is one short
line beside the heading's count and takes no height of its own, so the first row sits where it does without the line.
The tests replay the thirteen-row frame (1 waits on the owner, 7 move, 5 are paused) into the real page at 1440 and 390 px.

Run: just test-files tests/test_console_page_phone_lanes.py
"""
import json
import re
import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .console_browser import LAUNCH_ARGS, chromium_or_skip
from .console_screenshot_desk_rows import PAUSED_FOLD_SUMMARY
from .console_test_support import WORK_PAGE_PATH
from .test_console_controls import CONSOLE_URL, PAGE_STUBS, SETTLE, served
from .test_console_page_desk_rows import TIME
from .test_console_page_paused_fold import PAUSED_ROWS, frame

TIER = "nightly"  # quarantined retired legacy daemon / console browser test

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
  const line = document.querySelector("#projects span.lane-what");
  const row = document.querySelector("#projects li.sprint");
  const key = document.querySelector("#projects ul.lane-legend");
  const head = document.querySelector("#projects h2");
  const link = line === null ? null : line.querySelector("a");
  const box = (n) => n.getBoundingClientRect();
  const shown = line !== null && line.checkVisibility({ visibilityProperty: true });
  const wordRects = [];
  if (shown) {
    const texts = document.createTreeWalker(line, NodeFilter.SHOW_TEXT);
    for (let t = texts.nextNode(); t !== null; t = texts.nextNode()) {
      const range = document.createRange();
      range.selectNodeContents(t);
      wordRects.push(...range.getClientRects()); // the text's own boxes: a link's padding is no line of its own
    }
  }
  const beside = shown ? [...head.children].filter((n) => n !== line) : [];
  return {
    shown,
    text: line === null ? null : line.textContent,
    firstRow: [box(row).top, box(row).bottom],
    // one line: the words' boxes span no more than one line height, and every word lies inside the line's own box
    wordsHeight: wordRects.length === 0 ? null : Math.max(...wordRects.map((q) => q.bottom)) - Math.min(...wordRects.map((q) => q.top)),
    lineHeight: shown ? parseFloat(getComputedStyle(line).lineHeight) : null,
    cut: shown && wordRects.some((q) => q.left < box(line).left - 0.5 || q.right > box(line).right + 0.5),
    // beside the heading, not over it: every other box of the heading ends before the line starts, and the line stays in the heading
    clear: shown && beside.every((n) => box(n).right <= box(line).left),
    inHeading: shown && box(line).left >= box(head).left && box(line).right <= box(head).right && box(line).right <= window.innerWidth,
    above: line !== null && row !== null && box(line).bottom <= box(row).top,
    hrefTarget: link === null ? null : link.getAttribute("href"),
    keyId: key === null ? null : key.id,
    keyInView: key !== null && box(key).top >= 0 && box(key).bottom <= window.innerHeight,
  };
})()"""


class PhoneLanesTest(unittest.TestCase):
    def read_at(self, browser, width: int, tap: bool = False, script: str = READ, link: str | None = None,
                time: dict | None = None, style: str | None = None) -> dict:
        page = browser.new_page(viewport={"width": width, "height": 900})
        self.addCleanup(page.close)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.route(f"{CONSOLE_URL}/**", served)
        page.add_init_script(PAGE_STUBS)
        page.clock.install(time=0)
        page.clock.set_system_time(0)
        page.goto(CONSOLE_URL + WORK_PAGE_PATH)
        page.evaluate(SETTLE)
        view = frame() if time is None else {**frame(), "time": time}
        page.evaluate("(view) => window.__step({ frame: view })", view)
        page.evaluate(SETTLE)
        if style is not None:
            page.add_style_tag(content=style)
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

    def test_at_390_a_short_line_on_the_headings_row_says_what_a_bar_is_and_one_tap_reaches_the_key(self) -> None:
        chromium_or_skip(self)
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        browser = pw.chromium.launch(args=LAUNCH_ARGS)
        self.addCleanup(browser.close)
        phone = self.read_at(browser, PHONE, script=WHAT, time=TIME, link="#projects span.lane-what a")
        before = phone["before"]
        self.assertTrue(before["shown"], "the line is drawn at 390")
        self.assertEqual(before["text"], "Bars: last 24 h · key")
        self.assertTrue(before["above"], "the line sits above the first row")
        self.assertLessEqual(before["wordsHeight"], before["lineHeight"], "the line is one line, it does not wrap to a second")
        self.assertFalse(before["cut"], "no word of the line is cut off")
        self.assertTrue(before["clear"], "the line does not overlap the heading's words or its count")
        self.assertTrue(before["inHeading"], "the line stays inside the heading's row and the screen")
        bare = self.read_at(browser, PHONE, script=WHAT, time=TIME, style="#projects .lane-what { display: none !important; }")["before"]
        self.assertFalse(bare["shown"], "the measuring rule takes the line away")
        for drawn, without in zip(before["firstRow"], bare["firstRow"]):
            self.assertAlmostEqual(drawn, without, delta=1, msg="the first row's top and bottom are where they are without the line")
        self.assertEqual(before["hrefTarget"], "#" + before["keyId"], "the link points at the lane key's id")
        self.assertFalse(before["keyInView"], "the key is under the rows, out of the first screen")
        self.assertTrue(phone["after"]["keyInView"], "one tap on the link brings the key into the viewport")
        wide = self.read_at(browser, WIDE, script=WHAT, time=TIME)["before"]
        self.assertFalse(wide["shown"], "the line is not displayed at 1440")


if __name__ == "__main__":
    unittest.main()
