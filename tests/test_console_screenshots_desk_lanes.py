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

PEACH_ROWS = ("peach-only-needs", "peach-only-needs-gradient")
# Orange painted on the merge stretch and as the owner stretch's label text, neither of which the rule allows.
PEACH_ELSEWHERE = ".lane-merge { background: rgb(245, 169, 127) !important; background-image: linear-gradient(rgb(245, 169, 127), rgb(245, 169, 127)) !important } .lane-owner .lane-label { color: rgb(245, 169, 127) !important }"


class DeskLanesColourTest(unittest.TestCase):
    readings: dict[int, dict] = {}  # per width, for this process only: the fixture and Chromium launch are shared by the tests

    def read(self, width: int) -> dict:
        """The seeded desk-lanes console's lane colours as Chromium draws them at `width`."""
        if width not in self.readings:
            self.readings[width] = self.measure(width)
        return self.readings[width]

    def on_lanes_page(self, width: int, read):
        """`read(page)` on the seeded desk-lanes console as Chromium draws it at `width`, one lane opened as in the shot."""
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
                    return read(page)
                finally:
                    browser.close()
        finally:
            service.close()

    def measure(self, width: int) -> dict:
        return self.on_lanes_page(width, lambda page: page.evaluate(LANE_TONE_READING))

    def test_the_three_working_tones_differ_from_each_other_and_from_every_other_family_at_1440_and_390(self) -> None:
        chromium_or_skip(self)
        for width in (1440, 390):
            reading = self.read(width)
            self.assertEqual(lane_tone_misses(reading), [], f"at {width} px: {reading}")

    def test_the_owner_wait_stretch_and_swatch_may_be_orange_and_orange_elsewhere_is_still_a_break(self) -> None:
        chromium_or_skip(self)
        rows = [row for row in shots.STYLE_CHECKS if row.name in PEACH_ROWS]
        self.assertEqual(sorted(row.name for row in rows), sorted(PEACH_ROWS))
        self.assertIn(DESK_LANES_STATE, rows[0].states)

        def read(page) -> tuple[tuple[str, ...], tuple[str, ...]]:
            return shots.read_style(page, rows), shots.read_style(page, rows, mutation=PEACH_ELSEWHERE)

        plain, mutated = self.on_lanes_page(1440, read)
        self.assertEqual(plain, (), "the owner-wait stretch and swatch are the one place orange belongs in a lane")
        # A miss names an element by its tag and first class; the owner stretch and swatch are exempt, so a stretch or swatch miss is the
        # merge's, and the only label drawn peach is the owner stretch's.
        for row in PEACH_ROWS:
            for named in ("span.lane-stretch background-", "span.lane-label color is"):
                self.assertTrue(any(miss.startswith(f"{row}: {named}") for miss in mutated), (row, named, mutated))


if __name__ == "__main__":
    unittest.main()
