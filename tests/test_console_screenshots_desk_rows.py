"""The desk's seven running sprints, drawn as closed rows, fit the first screen in Chromium (#1806)."""
import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from . import console_screenshot_clock as shot_clock
from . import console_test_support as support
from . import console_screenshots as shots
from .console_screenshot_desk_rows import DESK_ROWS_STATE, FIT_READING, SPRINT_COUNT, whole_rows
from .console_browser import LAUNCH_ARGS, chromium_or_skip
from .test_console_screenshot_clock import own_tempdir

TIER = "nightly"  # quarantined retired legacy daemon / console browser test

SCREEN = 900

# Each row's turn label (`.sprint-ball`), read in the browser: its text, the distinct tops of the text before its deadline and of the
# deadline's own drawn boxes (a deadline with `display: none` has none, though it stays in the text), and the right edge of every box
# of the label against the row's. The reading lives here, not in the helper `FIT_READING`, so a proof's removal run keeps it.
LABEL_READING = """() => [...document.querySelectorAll('li.sprint')].map((row) => {
  const node = row.querySelector('.sp-head .sprint-ball');
  if (!node) return null;
  const tops = (range) => [...new Set([...range.getClientRects()].filter((q) => q.width > 0).map((q) => Math.round(q.top)))];
  const whole = document.createRange();
  whole.selectNodeContents(node);
  const deadline = node.querySelector('time');
  const before = document.createRange();
  before.selectNodeContents(node);
  const after = document.createRange();
  after.selectNodeContents(deadline || node);
  if (deadline) before.setEndBefore(deadline);
  const shown = deadline !== null && getComputedStyle(deadline).display !== 'none' && getComputedStyle(deadline).visibility === 'visible';
  return { text: node.textContent, lines: tops(whole).length, before: tops(before), deadline: shown ? tops(after) : [],
           right: Math.max(0, ...[...whole.getClientRects()].map((q) => q.right)), row_right: row.getBoundingClientRect().right };
})"""


class DeskRowsFitTest(unittest.TestCase):
    readings: dict[int, dict] = {}  # per width, for this process only: the fixture and Chromium launch are shared by the tests

    def read(self, width: int) -> dict:
        """The seeded console's rows, folds and owner cards as Chromium lays them out at `width`, scroll 0."""
        if width not in self.readings:
            self.readings[width] = self.measure(width)
        return self.readings[width]

    def measure(self, width: int) -> dict:
        from playwright.sync_api import sync_playwright

        fixture = shots.build_fixture(own_tempdir(self) / f"fixture-{width}", DESK_ROWS_STATE, shot_clock.READING)
        service = shots.start_service(fixture, shot_clock.READING)
        try:
            host, port = service.address
            with sync_playwright() as pw:
                browser = pw.chromium.launch(args=LAUNCH_ARGS)
                try:
                    page = shot_clock.open_page(browser, width, SCREEN, shot_clock.READING)
                    support.open_todays_page(page, f"http://{host}:{port}")
                    page.wait_for_function(
                        "(count) => document.querySelectorAll('li.sprint').length === count", arg=SPRINT_COUNT
                    )
                    return {**page.evaluate(FIT_READING), "labels": page.evaluate(LABEL_READING)}
                finally:
                    browser.close()
        finally:
            service.close()

    def test_four_whole_rows_fit_the_first_900_px_at_1440_and_one_below_the_owners_cards_at_390(self) -> None:
        chromium_or_skip(self)
        wide, phone = self.read(1440), self.read(390)
        for reading in (wide, phone):
            self.assertEqual((reading["scroll"], reading["open_folds"], len(reading["rows"])), (0, 0, SPRINT_COUNT))
        self.assertGreaterEqual(len(whole_rows(wide["rows"], 0, SCREEN)), 4, wide["rows"])
        self.assertGreater(phone["owner_bottom"], 0, "the seeded failed start is an owner card above the rows")
        self.assertGreaterEqual(len(whole_rows(phone["rows"], phone["owner_bottom"], SCREEN)), 1, phone)

    def test_the_paused_until_label_stays_on_one_line_inside_its_row_at_390(self) -> None:
        chromium_or_skip(self)
        labels = [label for label in self.read(390)["labels"] if label and label["text"].startswith("paused until")]
        self.assertEqual(len(labels), 1, labels)
        label = labels[0]
        self.assertEqual(label["text"], "paused until Fri 11:30", "the deadline is part of the label that is measured")
        self.assertEqual(label["lines"], 1, label)
        self.assertEqual((len(label["before"]), label["deadline"]), (1, label["before"]), "the deadline is drawn on the prefix's line")
        self.assertLessEqual(label["right"], label["row_right"], label)

    def test_a_row_that_is_not_drawn_never_counts_as_a_whole_row(self) -> None:
        hidden = {"top": 0, "bottom": 0, "width": 0, "shown": False}
        flat = {"top": 10, "bottom": 10, "width": 400, "shown": True}
        unseen = {"top": 10, "bottom": 110, "width": 400, "shown": False}
        drawn = {"top": 10, "bottom": 110, "width": 400, "shown": True}
        self.assertEqual(whole_rows([hidden] * SPRINT_COUNT, 0, SCREEN), [])
        self.assertEqual(whole_rows([hidden, flat, unseen, drawn], 0, SCREEN), [drawn])
        self.assertEqual(whole_rows([drawn], 50, SCREEN), [])


if __name__ == "__main__":
    unittest.main()
