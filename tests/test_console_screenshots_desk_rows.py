"""The desk's seven running sprints, drawn as closed rows, fit the first screen in Chromium (#1806)."""
import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from . import console_screenshot_clock as shot_clock
from . import console_screenshots as shots
from .console_screenshot_desk_rows import DESK_ROWS_STATE, FIT_READING, SPRINT_COUNT
from .test_console_screenshot_clock import LAUNCH_ARGS, chromium_or_skip, own_tempdir

TIER = "integration"  # it serves the seeded console and drives Chromium

SCREEN = 900


class DeskRowsFitTest(unittest.TestCase):
    def read(self, width: int) -> dict:
        """The seeded console's rows, folds and owner cards as Chromium lays them out at `width`, scroll 0."""
        from playwright.sync_api import sync_playwright

        fixture = shots.build_fixture(own_tempdir(self) / f"fixture-{width}", DESK_ROWS_STATE, shot_clock.READING)
        service = shots.start_service(fixture, shot_clock.READING)
        try:
            host, port = service.address
            with sync_playwright() as pw:
                browser = pw.chromium.launch(args=LAUNCH_ARGS)
                try:
                    page = shot_clock.open_page(browser, width, SCREEN, shot_clock.READING)
                    page.goto(f"http://{host}:{port}/")
                    page.wait_for_function(f"document.querySelectorAll('li.sprint').length === {SPRINT_COUNT}")
                    return page.evaluate(FIT_READING)
                finally:
                    browser.close()
        finally:
            service.close()

    def test_four_whole_rows_fit_the_first_900_px_at_1440_and_one_below_the_owners_cards_at_390(self) -> None:
        chromium_or_skip(self)
        wide, phone = self.read(1440), self.read(390)
        for reading in (wide, phone):
            self.assertEqual((reading["scroll"], reading["open_folds"], len(reading["rows"])), (0, 0, SPRINT_COUNT))
        whole = [r for r in wide["rows"] if r["top"] >= 0 and r["bottom"] <= SCREEN]
        self.assertGreaterEqual(len(whole), 4, wide["rows"])
        self.assertGreater(phone["owner_bottom"], 0, "the seeded failed start is an owner card above the rows")
        below = [r for r in phone["rows"] if r["top"] >= phone["owner_bottom"] and r["bottom"] <= SCREEN]
        self.assertGreaterEqual(len(below), 1, phone)


if __name__ == "__main__":
    unittest.main()
