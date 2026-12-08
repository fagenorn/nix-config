"""The desk's lane colours, as the seeded desk-lanes console draws them in Chromium: building, in review and checking are three
distinct tones of one working family, apart from every other family's colour (#2310).

`LANE_TONE_READING` is every legend swatch's and every drawn stretch's computed fill by its bucket class (the lane-* class that is not
`lane-work`), with whether it is visible, and the colour stops of the pause hatch. `lane_tone_misses` judges it: each working tone
(building, in review, checking) has a visible, opaque stretch and a visible, opaque swatch, sits in the green-to-teal hue band, and is at
least `TONE_GAP` apart in CIELAB (ΔE76) from the other working tones and from the merge, lead, idle and owner fills and the pause stops.
Orange is right on the owner-wait stretch and its swatch and nowhere else in a lane (the lead's ruling under #1795)."""
import math
import re
import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from . import console_screenshot_clock as shot_clock
from . import console_screenshots as shots
from .console_screenshot_desk_rows import DESK_LANES_STATE
from .test_console_screenshot_clock import LAUNCH_ARGS, chromium_or_skip, own_tempdir

TIER = "integration"  # it serves the seeded console and drives Chromium

SCREEN = 900

WORKING_TONES = ("lane-build", "lane-review", "lane-checks")
OTHER_TONES = ("lane-merge", "lane-lead", "lane-idle", "lane-owner")
TONE_GAP = 25.0  # CIELAB ΔE76, the least distance between two lane colours that must read as different
HUE_BAND = (100.0, 200.0)  # CIELAB hue angle in degrees: the green-to-teal arc that is the one working family

LANE_TONE_READING = """() => {
  const bucket = (node) => [...node.classList].find((c) => c.startsWith('lane-') && !['lane-swatch', 'lane-stretch', 'lane-work'].includes(c));
  const parts = (selector) => [...document.querySelectorAll(selector)].map((n) => {
    const style = getComputedStyle(n), box = n.getBoundingClientRect();
    return { bucket: bucket(n), colour: style.backgroundColor, opacity: Number(style.opacity),
             visible: box.width > 0 && box.height > 0 && style.display !== 'none' && style.visibility !== 'hidden' };
  });
  const hatch = document.querySelector('i.lane-swatch.lane-pause');
  const image = hatch ? getComputedStyle(hatch).backgroundImage : '';
  return { swatches: parts('i.lane-swatch'), stretches: parts('span.lane-stretch'),
           pause: [...new Set(image.match(/rgba?\\([^)]*\\)/g) || [])] };
}"""

_RGB = re.compile(r"rgba?\(\s*(\d+)[ ,]+(\d+)[ ,]+(\d+)(?:[ ,/]+([\d.]+))?")


def _parse(colour: str) -> tuple[tuple[int, int, int], float]:
    match = _RGB.match(colour)
    if match is None:
        raise ValueError(f"not an rgb colour: {colour!r}")
    return (int(match[1]), int(match[2]), int(match[3])), float(match[4] or 1)


def _lab(colour: str) -> tuple[float, float, float]:
    """The CIELAB (D65) of a computed `rgb(r, g, b)` colour."""
    linear = [((v / 255 + 0.055) / 1.055) ** 2.4 if v / 255 > 0.04045 else v / 255 / 12.92 for v in _parse(colour)[0]]
    r, g, b = linear
    xyz = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b, 0.2126729 * r + 0.7151522 * g + 0.0721750 * b,
           0.0193339 * r + 0.1191920 * g + 0.9503041 * b)
    f = [t ** (1 / 3) if t > 216 / 24389 else (24389 / 27 * t + 16) / 116 for t in (xyz[0] / 0.95047, xyz[1], xyz[2] / 1.08883)]
    return 116 * f[1] - 16, 500 * (f[0] - f[1]), 200 * (f[1] - f[2])


def lane_tone_misses(reading: dict) -> list[str]:
    """What a `LANE_TONE_READING` gets wrong (see the module docstring). Only visible parts count: a bucket with no visible stretch, or
    no visible swatch, among the working tones is a miss, as is a part that is not opaque (an alpha or opacity under 1 hides how
    near the lane's track it is); an other bucket with no visible part, or a pause hatch without two stops, is a miss too."""
    drawn: dict[str, set[str]] = {}
    misses = []
    for kind, parts in (("stretch", reading["stretches"]), ("swatch", reading["swatches"])):
        for part in parts:
            if part["visible"] and part["bucket"] in WORKING_TONES + OTHER_TONES:  # the pause hatch is a gradient, read by its stops
                drawn.setdefault(part["bucket"], set()).add(part["colour"])
                if _parse(part["colour"])[1] != 1 or part["opacity"] != 1:
                    misses.append(f"{part['bucket']} {kind} {part['colour']} is not opaque (opacity {part['opacity']:g})")
        for name in WORKING_TONES:
            if not any(part["visible"] and part["bucket"] == name for part in parts):
                misses.append(f"{name} has no visible {kind}")
    misses += [f"{name} is not drawn" for name in OTHER_TONES if name not in drawn]
    if len(reading["pause"]) != 2:
        misses.append(f"the pause hatch has {len(reading['pause'])} colour stops, not 2")
    others = [(name, colour) for name in OTHER_TONES for colour in sorted(drawn.get(name, ()))]
    others += [(f"pause stop {i + 1}", colour) for i, colour in enumerate(reading["pause"])]
    for i, name in enumerate(WORKING_TONES):
        for colour in sorted(drawn.get(name, ())):
            lab = _lab(colour)
            hue = math.degrees(math.atan2(lab[2], lab[1])) % 360
            if not HUE_BAND[0] <= hue <= HUE_BAND[1]:
                misses.append(f"{name} {colour} has hue {hue:.0f}°, outside {HUE_BAND[0]:g}-{HUE_BAND[1]:g}°")
            for later in WORKING_TONES[i + 1:]:
                for other in sorted(drawn.get(later, ())):
                    gap = math.dist(lab, _lab(other))
                    if gap < TONE_GAP:
                        misses.append(f"{name} {colour} and {later} {other} are ΔE {gap:.1f} apart, under {TONE_GAP:g}")
            for label, other in others:
                gap = math.dist(lab, _lab(other))
                if gap < TONE_GAP:
                    misses.append(f"{name} {colour} and {label} {other} are ΔE {gap:.1f} apart, under {TONE_GAP:g}")
    return misses


PEACH_ROWS = ("peach-only-needs", "peach-only-needs-gradient")
# Orange painted on the merge stretch and as the owner stretch's label text, neither of which the rule allows.
PEACH_ELSEWHERE = ".lane-merge { background: rgb(245, 169, 127) !important; background-image: linear-gradient(rgb(245, 169, 127), rgb(245, 169, 127)) !important } .lane-owner .lane-label { color: rgb(245, 169, 127) !important }"

GOOD = {"lane-build": "rgb(166, 218, 149)", "lane-review": "rgb(79, 191, 174)", "lane-checks": "rgb(61, 154, 85)",
        "lane-merge": "rgb(138, 173, 244)", "lane-lead": "rgb(198, 160, 246)", "lane-idle": "rgb(54, 58, 79)",
        "lane-owner": "rgb(245, 169, 127)"}


def good_reading(**changes: dict) -> dict:
    """A reading of well-separated, visible, opaque fills; `changes` replaces fields of one bucket's parts, `{bucket: {field: value}}`."""
    def part(name: str) -> dict:
        return {"bucket": name, "colour": GOOD[name], "opacity": 1.0, "visible": True, **changes.get(name, {})}
    every = [part(name) for name in GOOD]
    return {"swatches": every, "stretches": every, "pause": ["rgb(54, 58, 79)", "rgb(91, 96, 120)"]}


class LaneToneJudgeTest(unittest.TestCase):
    def test_a_reading_of_visible_opaque_distinct_tones_has_no_miss(self) -> None:
        self.assertEqual(lane_tone_misses(good_reading()), [])

    def test_two_working_tones_under_the_gap_are_a_miss(self) -> None:
        near = {"colour": "rgb(79, 191, 174)"}
        misses = lane_tone_misses(good_reading(**{"lane-checks": near}))
        self.assertTrue(any("lane-review" in miss and "lane-checks" in miss and "apart" in miss for miss in misses), misses)

    def test_a_working_tone_whose_stretches_are_all_hidden_is_a_miss_though_its_swatch_still_carries_the_colour(self) -> None:
        reading = good_reading()
        reading["stretches"] = [{**part, "visible": False} if part["bucket"] == "lane-checks" else part for part in reading["stretches"]]
        self.assertEqual(lane_tone_misses(reading), ["lane-checks has no visible stretch"])

    def test_a_working_tone_without_a_visible_swatch_is_a_miss(self) -> None:
        reading = good_reading()
        reading["swatches"] = [part for part in reading["swatches"] if part["bucket"] != "lane-review"]
        self.assertEqual(lane_tone_misses(reading), ["lane-review has no visible swatch"])

    def test_fills_of_one_percent_alpha_or_opacity_are_a_miss_though_their_colours_stay_apart(self) -> None:
        faint = {name: {"colour": GOOD[name].replace("rgb(", "rgba(").replace(")", ", 0.01)")} for name in WORKING_TONES}
        self.assertTrue(any("not opaque" in miss for miss in lane_tone_misses(good_reading(**faint))))
        dim = {name: {"opacity": 0.01} for name in WORKING_TONES}
        self.assertTrue(any("not opaque" in miss for miss in lane_tone_misses(good_reading(**dim))))


class DeskLanesColourTest(unittest.TestCase):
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
            reading = self.measure(width)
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
