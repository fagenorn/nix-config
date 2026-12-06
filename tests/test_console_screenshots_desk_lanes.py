"""The desk's lane colours, as the seeded desk-lanes console draws them in Chromium: building, in review and checking are three
distinct tones of one working family, apart from every other family's colour (#2310)."""
import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from . import console_screenshot_clock as shot_clock
from . import console_screenshots as shots
from .console_screenshot_desk_rows import DESK_LANES_STATE, LANE_TONE_READING, lane_tone_misses
from .test_console_screenshot_clock import LAUNCH_ARGS, chromium_or_skip, own_tempdir

TIER = "integration"  # it serves the seeded console and drives Chromium

SCREEN = 900


class DeskLanesColourTest(unittest.TestCase):
    readings: dict[int, dict] = {}  # per width, for this process only: the fixture and Chromium launch are shared by the tests

    def read(self, width: int) -> dict:
        """The seeded desk-lanes console's lane colours as Chromium draws them at `width`."""
        if width not in self.readings:
            self.readings[width] = self.measure(width)
        return self.readings[width]

    def measure(self, width: int) -> dict:
        from playwright.sync_api import sync_playwright

        fixture = shots.build_fixture(own_tempdir(self) / f"fixture-{width}", DESK_LANES_STATE, shot_clock.READING)
        service = shots.start_service(fixture, shot_clock.READING)
        try:
            host, port = service.address
            with sync_playwright() as pw:
                browser = pw.chromium.launch(args=LAUNCH_ARGS)
                try:
                    page = shot_clock.open_page(browser, width, SCREEN, shot_clock.READING)
                    page.goto(f"http://{host}:{port}/")
                    page.wait_for_selector("span.lane-stretch")
                    page.click(shots.SPRINT_FOLD)  # the opened row's enlarged lane is drawn beside the closed ones, as in the shot
                    page.wait_for_selector(".lane-big span.lane-stretch")
                    return page.evaluate(LANE_TONE_READING)
                finally:
                    browser.close()
        finally:
            service.close()

    def test_the_three_working_tones_differ_from_each_other_and_from_every_other_family_at_1440_and_390(self) -> None:
        chromium_or_skip(self)
        for width in (1440, 390):
            reading = self.read(width)
            self.assertEqual(lane_tone_misses(reading), [], f"at {width} px: {reading}")


if __name__ == "__main__":
    unittest.main()
