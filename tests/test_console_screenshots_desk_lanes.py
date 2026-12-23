"""The desk's lane colours, as the seeded desk-lanes console draws them in Chromium: building, in review and checking are three
distinct tones of one working family, apart from every other family's colour (#2310).

`LANE_TONE_READING` is every legend swatch's and every drawn stretch's computed fill by its bucket class (the lane-* class that is not
`lane-work`), with whether it is visible, and the colour stops of the pause hatch. `lane_tone_misses` judges it: each working tone
(building, in review, checking) has a visible, opaque stretch and a visible, opaque swatch, sits in the green-to-teal hue band, and is at
least `TONE_GAP` apart in CIELAB (ΔE76) from the other working tones and from the merge, lead, idle and owner fills and the pause stops.
The colleague-wait tone (`lane-colleague`, #2458) likewise has a visible, opaque stretch and swatch, at least `TONE_GAP` from every working
tone, the merge, lead, idle and owner fills and the pause stops, and is no orange itself.
Orange is right on the owner-wait stretch and its swatch and nowhere else in a lane (the lead's ruling under #1795).

A pause's words are drawn whole or not at all (#1795's rule, held under #2430): `LANE_LABEL_READING` is every lane's track, stretches and
`.lane-label` / `.lane-end` boxes, each with the box of its text (a DOM range), on the seeded desk-lane-pauses console, closed and with each
pause sprint's row opened, at 1440 and 390 px. `lane_label_misses` judges it: a label's box and its text's box lie whole inside the overlap of
its stretch's box and its track's box, and its text inside the label's own box, or are wholly outside it (never partly visible, so a label that
clips its own text is a miss); the wide pauses draw their words whole (`WIDE_DRAWN`: the first sprint's closed lane its "until HH:MM" and its
opened lane its "paused ..., since HH:MM" at both widths, the second sprint's closed lane its four-hour pause's "until HH:MM" at 1440 px); a
pause under `NARROW_PX` wide draws no label; and every pause stretch with no drawn label keeps a `title` naming its words and times and
`tabindex="0"`, which is where the words stay reachable."""
import math
import re
import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from . import console_screenshot_clock as shot_clock
from . import console_test_support as support
from . import console_screenshots as shots
from .console_screenshot_desk_rows import DESK_LANE_PAUSES_STATE, DESK_LANES_STATE, open_paused_fold
from .console_browser import LAUNCH_ARGS, chromium_or_skip
from .test_console_screenshot_clock import own_tempdir

TIER = "nightly"  # quarantined retired legacy daemon / console browser test

SCREEN = 900

WORKING_TONES = ("lane-build", "lane-review", "lane-checks")
OTHER_TONES = ("lane-merge", "lane-lead", "lane-idle", "lane-owner")
COLLEAGUE_TONE = "lane-colleague"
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
            if part["visible"] and part["bucket"] in WORKING_TONES + OTHER_TONES + (COLLEAGUE_TONE,):  # the pause hatch is a gradient, read by its stops
                drawn.setdefault(part["bucket"], set()).add(part["colour"])
                if _parse(part["colour"])[1] != 1 or part["opacity"] != 1:
                    misses.append(f"{part['bucket']} {kind} {part['colour']} is not opaque (opacity {part['opacity']:g})")
        for name in WORKING_TONES + (COLLEAGUE_TONE,):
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
    for colour in sorted(drawn.get(COLLEAGUE_TONE, ())):
        lab = _lab(colour)
        for label, other in [(name, c) for name in WORKING_TONES for c in sorted(drawn.get(name, ()))] + others:
            gap = math.dist(lab, _lab(other))
            if gap < TONE_GAP:
                misses.append(f"{COLLEAGUE_TONE} {colour} and {label} {other} are ΔE {gap:.1f} apart, under {TONE_GAP:g}")
    return misses


PEACH_ROWS = ("peach-only-needs", "peach-only-needs-gradient")
# Orange painted on the merge stretch and as the owner stretch's label text, neither of which the rule allows.
PEACH_ELSEWHERE = ".lane-merge { background: rgb(245, 169, 127) !important; background-image: linear-gradient(rgb(245, 169, 127), rgb(245, 169, 127)) !important } .lane-owner .lane-label { color: rgb(245, 169, 127) !important }"

GOOD = {"lane-build": "rgb(166, 218, 149)", "lane-review": "rgb(79, 191, 174)", "lane-checks": "rgb(61, 154, 85)",
        "lane-merge": "rgb(138, 173, 244)", "lane-lead": "rgb(198, 160, 246)", "lane-idle": "rgb(54, 58, 79)",
        "lane-owner": "rgb(245, 169, 127)", "lane-colleague": "rgb(236, 217, 106)"}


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

    def test_a_colleague_tone_under_the_gap_of_any_other_lane_colour_or_without_a_visible_part_is_a_miss(self) -> None:
        for other in ("lane-owner", "lane-merge", "lane-build", "lane-idle"):
            misses = lane_tone_misses(good_reading(**{"lane-colleague": {"colour": GOOD[other]}}))
            self.assertTrue(any("lane-colleague" in miss and other in miss and "apart" in miss for miss in misses), (other, misses))
        pause = good_reading(**{"lane-colleague": {"colour": "rgb(91, 96, 120)"}})
        self.assertTrue(any("pause stop 2" in miss for miss in lane_tone_misses(pause)), lane_tone_misses(pause))
        reading = good_reading()
        reading["stretches"] = [{**part, "visible": False} if part["bucket"] == "lane-colleague" else part for part in reading["stretches"]]
        self.assertEqual(lane_tone_misses(reading), ["lane-colleague has no visible stretch"])
        reading = good_reading()
        reading["swatches"] = [part for part in reading["swatches"] if part["bucket"] != "lane-colleague"]
        self.assertEqual(lane_tone_misses(reading), ["lane-colleague has no visible swatch"])
        faint = {"lane-colleague": {"colour": "rgba(236, 217, 106, 0.01)"}}
        self.assertTrue(any("not opaque" in miss for miss in lane_tone_misses(good_reading(**faint))))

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
                    support.open_todays_page(page, f"http://{host}:{port}")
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


FIRST_SPRINT = "Fix the settings page"  # the desk-lane-pauses sprint whose one pause fills its lane and carries "until HH:MM"
SECOND_SPRINT = "Keep the importer fast"  # the one with two narrow pauses and a wide one
NARROW_PX = 40  # a pause stretch under this wide has no room for any label
WIDE_DRAWN = (  # (sprint, lane opened, label kind, its text's start, the least viewport width the label is required at)
    (FIRST_SPRINT, False, "lane-end", "until ", 0),
    (FIRST_SPRINT, True, "lane-label", "paused ", 0),
    (SECOND_SPRINT, False, "lane-end", "until ", 1440),  # the four-hour pause is ~71 px wide at 1440, ~54 at 390, its label ~57 px
)
EDGE_PX = 0.5  # the layout's rounding slack when a box is compared with the box that clips it
TITLE_WORDS = re.compile(r"\S.*\d\d:\d\d to \d\d:\d\d")  # a stretch's title: its words, then its local start and end

LANE_LABEL_READING = """() => {
  const rect = (b) => ({ left: b.left, top: b.top, right: b.right, bottom: b.bottom });
  const box = (n) => rect(n.getBoundingClientRect());
  const textBox = (n) => { const range = document.createRange(); range.selectNodeContents(n); return rect(range.getBoundingClientRect()); };
  const colours = (image) => [...new Set(image.match(/rgba?\\([^)]*\\)/g) || [])];
  const parse = (colour) => {
    const m = colour.match(/rgba?\\(\\s*(\\d+)[ ,]+(\\d+)[ ,]+(\\d+)(?:[ ,/]+([\\d.]+))?/);
    return m ? [Number(m[1]), Number(m[2]), Number(m[3]), m[4] === undefined ? 1 : Number(m[4])] : null;
  };
  const over = (top, below) => 'rgb(' + [0, 1, 2].map((i) => Math.round(top[3] * top[i] + (1 - top[3]) * below[i])).join(', ') + ')';
  // What shows directly behind a node's text, as opaque colours: the nearest opaque fill, or every stop of the nearest gradient, walking up
  // from the node, with each translucent fill passed on the way composited over it (white where nothing is opaque).
  const behind = (node) => {
    const layers = [];
    let base = null;
    for (let n = node; n && !base; n = n.parentElement) {
      const style = getComputedStyle(n), fill = parse(style.backgroundColor);
      if (style.backgroundImage !== 'none') base = colours(style.backgroundImage).length ? colours(style.backgroundImage) : ['unreadable'];
      else if (fill && fill[3] === 1) base = [style.backgroundColor];
      else if (fill && fill[3] > 0) layers.push(fill);
    }
    base = base || ['rgb(255, 255, 255)'];
    for (const layer of layers.reverse()) base = base.map((stop) => (parse(stop) && parse(stop)[3] === 1 ? over(layer, parse(stop)) : stop));
    return base;
  };
  const opacity = (node) => { let value = 1; for (let n = node; n; n = n.parentElement) value *= Number(getComputedStyle(n).opacity); return value; };
  // Whether a node's background paints: it is drawn (not hidden or removed) and its image has a size (`background-size: 0 0` paints nothing).
  const paints = (n) => { const s = getComputedStyle(n); return s.visibility === 'visible' && s.display !== 'none' && !/(^|\\s)0(px|%)?(\\s|$)/.test(s.backgroundSize); };
  const swatch = document.querySelector('i.lane-swatch.lane-pause');
  return [...document.querySelectorAll('#projects li.sprint')].map((item) => {
    const lane = item.querySelector('.sp-lane'), track = lane && lane.querySelector('.lane-track');
    if (!track) return null;
    return { sprint: item.querySelector('.title-line').textContent, opened: lane.classList.contains('lane-big'), track: box(track),
      swatch: swatch ? getComputedStyle(swatch).backgroundImage : null, swatch_paints: swatch ? paints(swatch) : false,
      stretches: [...track.querySelectorAll('span.lane-stretch')].map((stretch) => ({
        pause: stretch.classList.contains('lane-pause'), title: stretch.getAttribute('title'), tabindex: stretch.getAttribute('tabindex'),
        box: box(stretch), image: getComputedStyle(stretch).backgroundImage, paints: paints(stretch),
        labels: [...stretch.querySelectorAll('.lane-label, .lane-end')].map((n) => {
          const style = getComputedStyle(n);
          return { kind: n.classList.contains('lane-label') ? 'lane-label' : 'lane-end', text: n.textContent, box: box(n), text_box: textBox(n),
                   shown: style.display !== 'none' && style.visibility !== 'hidden', colour: style.webkitTextFillColor, opacity: opacity(n), behind: behind(n),
                   fill: style.backgroundColor, fill_image: style.backgroundImage };
        }) })) };
  }).filter((lane) => lane !== null);
}"""


def _inside(box: dict, area: dict) -> bool | None:
    """True when `box` lies whole in `area`, False when it is empty or wholly outside it, None when it is partly inside."""
    if box["right"] <= box["left"] or box["bottom"] <= box["top"]:
        return False
    if box["left"] >= area["right"] - EDGE_PX or box["right"] <= area["left"] + EDGE_PX or box["top"] >= area["bottom"] - EDGE_PX or box["bottom"] <= area["top"] + EDGE_PX:
        return False
    whole = box["left"] >= area["left"] - EDGE_PX and box["right"] <= area["right"] + EDGE_PX and box["top"] >= area["top"] - EDGE_PX and box["bottom"] <= area["bottom"] + EDGE_PX
    return True if whole else None


def _drawn(label: dict, stretch: dict, track: dict) -> bool | None:
    """True when the label's box and its text's box lie whole in the overlap of its stretch's and its track's boxes and the text lies whole in
    the label's own box, False when it is hidden or wholly outside that overlap (clipped away), None when it is partly inside (a cut word)."""
    area = {"left": max(stretch["box"]["left"], track["left"]), "top": max(stretch["box"]["top"], track["top"]),
            "right": min(stretch["box"]["right"], track["right"]), "bottom": min(stretch["box"]["bottom"], track["bottom"])}
    if not label["shown"]:
        return False
    # The text's range is a font-height taller than the line it sits in, so only its extent along the line is judged.
    text = {**label["text_box"], "top": label["box"]["top"], "bottom": label["box"]["bottom"]}
    states = [_inside(label["box"], area), _inside(text, area), _inside(text, label["box"])]
    if states[0] is False or states[1] is False:
        return False
    return True if all(states) else None


def lane_label_misses(reading: list[dict], width: int = 0) -> list[str]:
    """What a `LANE_LABEL_READING` taken at viewport `width` gets wrong (see the module docstring), one line each naming the sprint, the lane
    (closed or opened) and the stretch."""
    misses = []
    for lane in reading:
        where = f"{lane['sprint']!r} {'opened' if lane['opened'] else 'closed'} lane"
        for i, stretch in enumerate(lane["stretches"]):
            wide = stretch["box"]["right"] - stretch["box"]["left"]
            shown = [(label, _drawn(label, stretch, lane["track"])) for label in stretch["labels"]]
            for label, state in shown:
                if state is None:
                    misses.append(f"{where}, stretch {i}: {label['kind']} {label['text']!r} is partly visible")
            drawn = [label for label, state in shown if state]
            if stretch["pause"] and wide < NARROW_PX and drawn:
                misses.append(f"{where}, stretch {i}: a pause {wide:.0f} px wide draws {drawn[0]['text']!r}")
            if stretch["pause"] and not drawn and not (isinstance(stretch["title"], str) and TITLE_WORDS.match(stretch["title"]) and stretch["tabindex"] == "0"):
                misses.append(f"{where}, stretch {i}: a pause with no drawn label lacks a title of its words and times or tabindex 0 "
                              f"(title {stretch['title']!r}, tabindex {stretch['tabindex']!r})")
        for sprint, opened, kind, start, least in WIDE_DRAWN:
            if lane["sprint"] == sprint and lane["opened"] == opened and width >= least and not any(
                    state and label["kind"] == kind and label["text"].startswith(start) and stretch["box"]["right"] - stretch["box"]["left"] >= NARROW_PX
                    for stretch in lane["stretches"] for label, state in ((l, _drawn(l, stretch, lane["track"])) for l in stretch["labels"])):
                misses.append(f"{where}: the wide pause does not draw its {start.strip()!r} words whole ({kind})")
    return misses


def _box(left: float, right: float, top: float = 0, bottom: float = 16) -> dict:
    return {"left": left, "right": right, "top": top, "bottom": bottom}


def pause_reading(*, label: dict | None = None, title: str | None = "Usage limit, 09:00 to 10:00", tabindex: str | None = "0",
                  sprint: str = SECOND_SPRINT, opened: bool = False, stretch: dict | None = None) -> list[dict]:
    """One lane of one pause stretch (100 to 400 px of a 0 to 500 px track, 16 px high) carrying `label` (a `LANE_LABEL_READING` entry)."""
    one = {"pause": True, "title": title, "tabindex": tabindex, "box": stretch or _box(100, 400), "labels": [label] if label else []}
    return [{"sprint": sprint, "opened": opened, "track": _box(0, 500), "stretches": [one]}]


def end_label(**changes) -> dict:
    label = {"kind": "lane-end", "text": "until 11:00", "box": _box(104, 170, 3, 13), "shown": True, **changes}
    return {"text_box": label["box"], **label}


class LaneLabelJudgeTest(unittest.TestCase):
    def test_a_whole_label_and_a_pause_whose_title_and_tabindex_hold_its_words_have_no_miss(self) -> None:
        self.assertEqual(lane_label_misses(pause_reading(label=end_label())), [])

    def test_a_label_cut_at_the_left_is_a_miss(self) -> None:
        # The stretch's left edge is the track's, and the label starts 20 px before it.
        reading = pause_reading(label=end_label(box=_box(-20, 46, 3, 13)), stretch=_box(0, 300))
        self.assertEqual(lane_label_misses(reading), ["'Keep the importer fast' closed lane, stretch 0: lane-end 'until 11:00' is partly visible"])

    def test_a_label_cut_at_the_top_is_a_miss(self) -> None:
        reading = pause_reading(label=end_label(box=_box(104, 170, -6, 4)))
        self.assertTrue(any("partly visible" in miss for miss in lane_label_misses(reading)), lane_label_misses(reading))

    def test_a_label_wrapped_wholly_below_the_stretch_is_not_drawn_and_needs_the_title(self) -> None:
        below = end_label(box=_box(104, 170, 17, 27))
        self.assertEqual(lane_label_misses(pause_reading(label=below)), [])
        self.assertTrue(any("lacks a title" in miss for miss in lane_label_misses(pause_reading(label=below, tabindex=None))))

    def test_a_hidden_label_is_not_drawn_and_a_pause_with_none_drawn_needs_its_title_and_tabindex(self) -> None:
        hidden = end_label(shown=False)
        self.assertEqual(lane_label_misses(pause_reading(label=hidden)), [])
        for changes in ({"title": None}, {"title": "Usage limit"}, {"tabindex": None}, {"tabindex": "-1"}):
            misses = lane_label_misses(pause_reading(label=hidden, **changes))
            self.assertEqual(len(misses), 1, changes)
            self.assertIn("lacks a title of its words and times or tabindex 0", misses[0])

    def test_a_narrow_pause_that_draws_a_label_is_a_miss(self) -> None:
        narrow = pause_reading(label=end_label(box=_box(102, 130, 3, 13)), stretch=_box(100, 134))
        self.assertTrue(any("34 px wide draws 'until 11:00'" in miss for miss in lane_label_misses(narrow)), lane_label_misses(narrow))

    def test_a_label_whose_box_fits_but_whose_text_runs_past_it_is_a_miss(self) -> None:
        # A `.lane-end` clipped by its own max-width: the box lies inside the stretch while the deadline's last digits are cut off.
        clipped = end_label(box=_box(104, 149, 3, 13), text_box=_box(104, 170, 3, 13))
        self.assertEqual(lane_label_misses(pause_reading(label=clipped)),
                         ["'Keep the importer fast' closed lane, stretch 0: lane-end 'until 11:00' is partly visible"])

    def test_a_label_whose_text_runs_past_the_stretch_is_a_miss(self) -> None:
        reading = pause_reading(label=end_label(box=_box(104, 450, 3, 13), text_box=_box(104, 450, 3, 13)))
        self.assertEqual(lane_label_misses(reading), ["'Keep the importer fast' closed lane, stretch 0: lane-end 'until 11:00' is partly visible"])

    def test_the_first_sprints_closed_lane_must_draw_its_until_whole(self) -> None:
        self.assertEqual(lane_label_misses(pause_reading(label=end_label(), sprint=FIRST_SPRINT)), [])
        gone = lane_label_misses(pause_reading(label=end_label(shown=False), sprint=FIRST_SPRINT))
        self.assertEqual(gone, ["'Fix the settings page' closed lane: the wide pause does not draw its 'until' words whole (lane-end)"])

    def test_the_first_sprints_opened_lane_must_draw_its_paused_words_whole_at_any_width(self) -> None:
        words = {"kind": "lane-label", "text": "paused 24 h 00, since 09:30"}
        self.assertEqual(lane_label_misses(pause_reading(label=end_label(**words), sprint=FIRST_SPRINT, opened=True)), [])
        for narrow_screen in (0, 390, 1440):
            gone = lane_label_misses(pause_reading(label=end_label(shown=False, **words), sprint=FIRST_SPRINT, opened=True), narrow_screen)
            self.assertEqual(gone, ["'Fix the settings page' opened lane: the wide pause does not draw its 'paused' words whole (lane-label)"], narrow_screen)
        # An 'until' where the opened lane must have its words is not the words.
        self.assertEqual(len(lane_label_misses(pause_reading(label=end_label(), sprint=FIRST_SPRINT, opened=True))), 1)

    def test_the_second_sprints_closed_lane_must_draw_its_wide_pauses_until_at_1440_and_not_at_390(self) -> None:
        reading = pause_reading(label=end_label(shown=False))
        self.assertEqual(lane_label_misses(reading, 390), [])
        self.assertEqual(lane_label_misses(reading, 1440),
                         ["'Keep the importer fast' closed lane: the wide pause does not draw its 'until' words whole (lane-end)"])
        self.assertEqual(lane_label_misses(pause_reading(label=end_label()), 1440), [])
        # A narrow pause's drawn 'until' is not the wide pause's.
        narrow = pause_reading(label=end_label(shown=False), stretch=_box(100, 134))
        self.assertEqual(len(lane_label_misses(narrow, 1440)), 1)


def on_pauses_page(test: unittest.TestCase, width: int, script: str, mutation: str = "") -> list[dict]:
    """`on_pauses_pages` with the one `mutation` ("" for none)."""
    return on_pauses_pages(test, width, script, (mutation,))[0]


def on_pauses_pages(test: unittest.TestCase, width: int, script: str, mutations: tuple[str, ...]) -> list[list[dict]]:
    """`script` (a `LANE_LABEL_READING`-shaped reading of every lane) on the seeded desk-lane-pauses console at `width`, once for each of
    `mutations` (css added to the page for that reading alone, "" for none): the closed lanes, then each pause sprint's enlarged lane with
    its row opened (and closed again before the next). One fixture and one browser serve every reading."""
    from playwright.sync_api import sync_playwright

    fixture = shots.build_fixture(own_tempdir(test) / f"fixture-{width}", DESK_LANE_PAUSES_STATE, shot_clock.READING)
    service = shots.start_service(fixture, shot_clock.READING)
    try:
        host, port = service.address
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=LAUNCH_ARGS)
            try:
                page = shot_clock.open_page(browser, width, SCREEN, shot_clock.READING)
                support.open_todays_page(page, f"http://{host}:{port}")
                page.wait_for_selector("#projects li.sprint span.lane-stretch")
                open_paused_fold(page)  # at 390 px the paused sprints sit in the phone's closed fold, where their summaries cannot be tapped
                readings = []
                for mutation in mutations:
                    style = page.add_style_tag(content=mutation) if mutation else None
                    reading = page.evaluate(script)
                    for title in (FIRST_SPRINT, SECOND_SPRINT):
                        row = page.locator("#projects li.sprint", has=page.locator(".title-line", has_text=title))
                        row.locator("details.sprint-detail > summary").click()
                        row.locator(".lane-big span.lane-stretch").first.wait_for()
                        reading += [lane for lane in page.evaluate(script) if lane["opened"] and lane["sprint"] == title]
                        row.locator("details.sprint-detail > summary").click()
                        row.locator(".sp-lane:not(.lane-big)").wait_for()
                    if style:
                        style.evaluate("node => node.remove()")
                    readings.append(reading)
                return readings
            finally:
                browser.close()
    finally:
        service.close()


class PauseLabelFitTest(unittest.TestCase):
    def test_a_pause_label_is_drawn_whole_or_not_at_all_in_closed_and_opened_lanes_at_1440_and_390(self) -> None:
        chromium_or_skip(self)
        for width in (1440, 390):
            reading = on_pauses_page(self, width, LANE_LABEL_READING)
            self.assertEqual(sorted((lane["sprint"], lane["opened"]) for lane in reading),
                             sorted([(FIRST_SPRINT, False), (SECOND_SPRINT, False), (FIRST_SPRINT, True), (SECOND_SPRINT, True)]), f"at {width} px")
            self.assertEqual(lane_label_misses(reading, width), [], f"at {width} px: {reading}")
            narrow = [s for lane in reading if lane["sprint"] == SECOND_SPRINT for s in lane["stretches"]
                      if s["pause"] and s["box"]["right"] - s["box"]["left"] < NARROW_PX]
            self.assertEqual(len(narrow), 4, f"the second sprint's two narrow pauses, closed and opened, at {width} px: {reading}")


HATCH_ANGLE = "135deg"
HATCH_STOPS = [("rgb(147, 154, 183)", "0px"), ("rgb(147, 154, 183)", "3px"), ("rgb(54, 58, 79)", "3px"), ("rgb(54, 58, 79)", "6px")]  # --ov2 then --s0, 3 px each
CONTRAST_MIN = 4.5  # WCAG 2.x AA for text



def _luminance(colour: str) -> float:
    """The WCAG 2.x relative luminance of a computed `rgb(r, g, b)` colour."""
    r, g, b = [v / 255 / 12.92 if v / 255 <= 0.03928 else ((v / 255 + 0.055) / 1.055) ** 2.4 for v in _parse(colour)[0]]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(one: str, other: str) -> float:
    high, low = sorted((_luminance(one), _luminance(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def _is_hatch(image: str | None) -> bool:
    """True when `image` is the pause hatch: a repeating linear gradient at `HATCH_ANGLE` whose stops, colours and positions, are `HATCH_STOPS`
    (a band of no width keeps the colours and loses the stripe)."""
    if not isinstance(image, str):
        return False
    head = re.match(r"repeating-linear-gradient\(([\d.]+deg),", image)
    return head is not None and head[1] == HATCH_ANGLE and re.findall(r"(rgba?\([^)]*\)) ([\d.]+(?:px|%))", image) == HATCH_STOPS


def pause_label_contrast_misses(reading: list[dict]) -> list[str]:
    """What a `LANE_LABEL_READING` gets wrong, one line each: a drawn label on a pause stretch whose text is under `CONTRAST_MIN` to 1
    against any colour directly behind it (or whose text or backing is translucent or unreadable); a pause stretch without the two-stop hatch,
    or no wider than a drawn label's box; a legend swatch for paused without the hatch; a label on another stretch with a fill."""
    misses = []
    for lane in reading:
        where = f"{lane['sprint']!r} {'opened' if lane['opened'] else 'closed'} lane"
        if not _is_hatch(lane["swatch"]):
            misses.append(f"{where}: the paused swatch lacks the two-stop hatch ({lane['swatch']!r})")
        elif not lane.get("swatch_paints", True):
            misses.append(f"{where}: the paused swatch does not paint its hatch (hidden or a zero background size)")
        for i, stretch in enumerate(lane["stretches"]):
            wide = stretch["box"]["right"] - stretch["box"]["left"]
            if stretch["pause"] and not _is_hatch(stretch["image"]):
                misses.append(f"{where}, stretch {i}: the pause lacks the two-stop hatch ({stretch['image']!r})")
            elif stretch["pause"] and not stretch.get("paints", True):
                misses.append(f"{where}, stretch {i}: the pause does not paint its hatch (hidden or a zero background size)")
            for label in stretch["labels"]:
                if not stretch["pause"]:
                    if label["fill_image"] != "none" or _parse(label["fill"])[1] != 0:
                        misses.append(f"{where}, stretch {i}: {label['kind']} {label['text']!r} on a stretch that is no pause has a fill "
                                      f"({label['fill']!r}, {label['fill_image']!r})")
                    continue
                if not _drawn(label, stretch, lane["track"]):
                    continue
                if wide <= label["box"]["right"] - label["box"]["left"]:
                    misses.append(f"{where}, stretch {i}: the stretch ({wide:.0f} px) is no wider than its label's box, so no stripe shows beside it")
                try:
                    text, alpha = _parse(label["colour"])
                    ratios = [(stop, _contrast(label["colour"], stop)) for stop in label["behind"]]
                    translucent = alpha != 1 or any(_parse(stop)[1] != 1 for stop in label["behind"])
                except ValueError:
                    misses.append(f"{where}, stretch {i}: {label['kind']} {label['text']!r} has a colour that cannot be read "
                                  f"({label['colour']!r} on {label['behind']!r})")
                    continue
                if translucent or label.get("opacity", 1) != 1:
                    misses.append(f"{where}, stretch {i}: {label['kind']} {label['text']!r} has a translucent text or backing colour "
                                  f"or opacity ({label.get('opacity', 1):g})")
                for stop, ratio in ratios:
                    if ratio < CONTRAST_MIN:
                        misses.append(f"{where}, stretch {i}: {label['kind']} {label['text']!r} is {ratio:.1f}:1 against {stop}, under {CONTRAST_MIN}:1")
    return misses


def contrast_label(**changes) -> dict:
    """A drawn pause label's entry: light text on an opaque dark backing."""
    return {**end_label(), "colour": "rgb(202, 211, 245)", "opacity": 1.0, "behind": ["rgb(54, 58, 79)"], "fill": "rgb(54, 58, 79)", "fill_image": "none", **changes}


HATCH_IMAGE = "repeating-linear-gradient(135deg, rgb(147, 154, 183) 0px, rgb(147, 154, 183) 3px, rgb(54, 58, 79) 3px, rgb(54, 58, 79) 6px)"


def contrast_reading(*, label: dict | None = None, swatch: str | None = HATCH_IMAGE, image: str = HATCH_IMAGE, pause: bool = True,
                     stretch: dict | None = None) -> list[dict]:
    """One lane of one stretch (100 to 400 px of a 0 to 500 px track) carrying `label` (a `contrast_label` entry)."""
    one = {"pause": pause, "box": stretch or _box(100, 400), "image": image, "labels": [label or contrast_label()]}
    return [{"sprint": SECOND_SPRINT, "opened": False, "track": _box(0, 500), "swatch": swatch, "stretches": [one]}]


class PauseLabelContrastJudgeTest(unittest.TestCase):
    def test_light_text_on_an_opaque_backing_over_a_hatch_wider_than_the_label_has_no_miss(self) -> None:
        self.assertEqual(pause_label_contrast_misses(contrast_reading()), [])

    def test_text_on_the_stripe_is_a_miss_even_when_the_other_stop_is_fine(self) -> None:
        # #cad3f5 on #939ab7 is 1.9:1; on #363a4f it is 7.5:1.
        misses = pause_label_contrast_misses(contrast_reading(label=contrast_label(behind=["rgb(147, 154, 183)", "rgb(54, 58, 79)"])))
        self.assertEqual(misses, ["'Keep the importer fast' closed lane, stretch 0: lane-end 'until 11:00' is 1.9:1 against rgb(147, 154, 183), under 4.5:1"])

    def test_the_contrast_floor_is_4_5_to_1(self) -> None:
        # White on #767676 is the well-known 4.54:1 and on #777777 4.48:1 (WCAG's often-cited boundary grey).
        white = {"colour": "rgb(255, 255, 255)"}
        self.assertEqual(pause_label_contrast_misses(contrast_reading(label=contrast_label(behind=["rgb(118, 118, 118)"], **white))), [])
        self.assertEqual(len(pause_label_contrast_misses(contrast_reading(label=contrast_label(behind=["rgb(119, 119, 119)"], **white)))), 1)

    def test_a_translucent_text_or_backing_colour_is_a_miss(self) -> None:
        for changes in ({"behind": ["rgba(54, 58, 79, 0.5)"]}, {"colour": "rgba(202, 211, 245, 0.5)"}):
            misses = pause_label_contrast_misses(contrast_reading(label=contrast_label(**changes)))
            self.assertTrue(any("translucent" in miss for miss in misses), (changes, misses))

    def test_an_unreadable_backing_is_a_miss(self) -> None:
        misses = pause_label_contrast_misses(contrast_reading(label=contrast_label(behind=["unreadable"])))
        self.assertEqual(len(misses), 1)
        self.assertIn("cannot be read", misses[0])

    def test_a_label_that_is_not_drawn_is_not_judged_for_contrast(self) -> None:
        self.assertEqual(pause_label_contrast_misses(contrast_reading(label=contrast_label(shown=False, behind=["rgb(147, 154, 183)"]))), [])

    def test_a_pause_without_the_two_stop_hatch_is_a_miss(self) -> None:
        for image in ("none", "linear-gradient(rgb(147, 154, 183), rgb(54, 58, 79))", "repeating-linear-gradient(135deg, rgb(147, 154, 183) 0px, rgb(147, 154, 183) 6px)"):
            misses = pause_label_contrast_misses(contrast_reading(image=image))
            self.assertEqual(len(misses), 1, image)
            self.assertIn("the pause lacks the two-stop hatch", misses[0])

    def test_a_stretch_no_wider_than_its_drawn_labels_box_is_a_miss(self) -> None:
        misses = pause_label_contrast_misses(contrast_reading(stretch=_box(100, 170), label=contrast_label(box=_box(100, 170, 3, 13))))
        self.assertEqual(len(misses), 1)
        self.assertIn("no wider than its label's box", misses[0])

    def test_a_swatch_without_the_hatch_or_none_at_all_is_a_miss(self) -> None:
        for swatch in ("none", None):
            misses = pause_label_contrast_misses(contrast_reading(swatch=swatch))
            self.assertEqual(len(misses), 1, swatch)
            self.assertIn("paused swatch lacks the two-stop hatch", misses[0])

    def test_a_hatch_with_a_band_of_no_width_or_another_angle_is_a_miss_though_its_colours_stay(self) -> None:
        for image in (HATCH_IMAGE.replace("rgb(147, 154, 183) 3px", "rgb(147, 154, 183) 0px"), HATCH_IMAGE.replace("135deg", "45deg")):
            for misses in (pause_label_contrast_misses(contrast_reading(image=image)), pause_label_contrast_misses(contrast_reading(swatch=image))):
                self.assertEqual(len(misses), 1, image)
                self.assertIn("two-stop hatch", misses[0])

    def test_a_label_at_zero_effective_opacity_is_a_miss_though_its_colours_read_well(self) -> None:
        misses = pause_label_contrast_misses(contrast_reading(label=contrast_label(opacity=0.0)))
        self.assertEqual(len(misses), 1)
        self.assertIn("opacity (0)", misses[0])

    def test_a_label_on_another_stretch_keeps_a_transparent_fill(self) -> None:
        plain = {"fill": "rgba(0, 0, 0, 0)", "fill_image": "none"}
        self.assertEqual(pause_label_contrast_misses(contrast_reading(pause=False, image="none", label=contrast_label(**plain))), [])
        for fill in ({"fill": "rgb(54, 58, 79)", "fill_image": "none"}, {"fill": "rgba(0, 0, 0, 0)", "fill_image": HATCH_IMAGE}):
            misses = pause_label_contrast_misses(contrast_reading(pause=False, image="none", label=contrast_label(**fill)))
            self.assertEqual(len(misses), 1, fill)
            self.assertIn("is no pause has a fill", misses[0])


class PauseLabelContrastTest(unittest.TestCase):
    def test_a_pause_label_reads_at_4_5_to_1_over_its_backing_and_the_stripes_stay_at_1440_and_390(self) -> None:
        chromium_or_skip(self)
        for width in (1440, 390):
            reading = on_pauses_page(self, width, LANE_LABEL_READING)
            self.assertEqual(pause_label_contrast_misses(reading), [], f"at {width} px: {reading}")
            stretches = [s for lane in reading for s in lane["stretches"]]
            drawn = [l for lane in reading for s in lane["stretches"] if s["pause"] for l in s["labels"] if _drawn(l, s, lane["track"])]
            self.assertGreaterEqual(len(drawn), 2, f"the pause labels the judge read at {width} px: {reading}")
            self.assertTrue(any(not s["pause"] and s["labels"] for s in stretches), f"a label on a stretch that is no pause at {width} px: {reading}")

    def test_the_browser_reading_catches_invisible_text_a_thinned_backing_and_a_stripe_that_lost_its_paint_at_1440_and_390(self) -> None:
        chromium_or_skip(self)
        label = ".lane-stretch.lane-pause > .lane-label, .lane-stretch.lane-pause > .lane-end"
        hatch = "repeating-linear-gradient(135deg, var(--ov2) 0 0px, var(--s0) 0px 6px)"
        cases = (
            ("invisible text", f"{label} {{ opacity: 0 !important }}", "opacity (0)"),
            ("transparent text fill", f"{label} {{ -webkit-text-fill-color: transparent !important }}", "translucent text or backing"),
            ("a thin backing", f"{label} {{ background: rgba(54, 58, 79, 0.3) !important }}", "against rgb(119, 125, 152), under 4.5:1"),
            ("stripes without width", f".lane-stretch.lane-pause {{ background: {hatch} !important }}", "the pause lacks the two-stop hatch"),
            ("stripes sized to nothing", ".lane-stretch.lane-pause { background-size: 0 0 !important }", "the pause does not paint its hatch"),
            ("a swatch without width", f".lane-swatch.lane-pause {{ background: {hatch} !important }}", "the paused swatch lacks the two-stop hatch"),
            ("a hidden swatch", ".lane-swatch.lane-pause { visibility: hidden !important }", "the paused swatch does not paint its hatch"))
        thick = f"{label} {{ background: rgba(0, 0, 0, 0.9) !important }}"
        for width in (1440, 390):
            readings = on_pauses_pages(self, width, LANE_LABEL_READING, ("", *(mutation for _, mutation, _ in cases), thick))
            self.assertEqual(pause_label_contrast_misses(readings[0]), [], f"the unmutated page at {width} px")
            for (name, _, expected), reading in zip(cases, readings[1:-1]):
                misses = pause_label_contrast_misses(reading)
                self.assertTrue(any(expected in miss for miss in misses), f"{name} at {width} px: {misses}")
            self.assertEqual(pause_label_contrast_misses(readings[-1]), [], f"a thick translucent backing reads at {width} px")


if __name__ == "__main__":
    unittest.main()
