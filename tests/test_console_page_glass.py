"""The desk page's glass: shared tokens, blur only where supported, solid under reduced transparency (#2627); Home's focal card takes
the same glass, reads at 4.5:1 on the composited background and every Home control shows a focus ring, read in Chromium (issue 2801).

Run: just test-files tests/test_console_page_glass.py
"""
import re
import unittest
from pathlib import Path

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)
from .console_browser import chromium_or_skip
from .test_console_home_page import HomeCase

TIER = "integration"  # its HomeGlassTest drives Chromium; the rest of the file reads the page's style text

PAGE = Path(__file__).resolve().parents[1] / "python/agent_tools/console/page.html"
SUPPORTS_BLUR = re.compile(r"@supports\s*\(?\s*\(\s*(?:-webkit-)?backdrop-filter\s*:\s*blur\(1px\)\s*\)")
BLURRED = ("main::before", "aside.side::before", ".top")  # the column glass is a layer behind each column, so it takes no room (#2627)
HOME_CARD = ".home-left #inbox .home-focal"  # Home's focal card: the one glass surface of the home layout (issue 2801)
HOME_BLURRED = (*BLURRED, HOME_CARD)


def style_text() -> str:
    text = PAGE.read_text(encoding="utf-8")
    block = text[text.index("<style>") + len("<style>"):text.index("</style>")]
    return re.sub(r"/\*.*?\*/", "", block, flags=re.S)


def blocks(css: str, atrules: tuple[str, ...] = ()) -> list[tuple[tuple[str, ...], str, str]]:
    """Every declaration block of `css` as (enclosing at-rule preludes, selector, body), nesting followed."""
    found = []
    pos = 0
    while pos < len(css):
        open_at = css.find("{", pos)
        if open_at < 0:
            break
        prelude = css[pos:open_at].strip()
        depth, end = 1, open_at + 1
        while depth:
            depth += {"{": 1, "}": -1}.get(css[end], 0)
            end += 1
        body = css[open_at + 1:end - 1]
        if prelude.startswith("@") and not prelude.startswith("@font-face"):
            found.extend(blocks(body, (*atrules, prelude)))
        else:
            found.append((atrules, prelude, body))
        pos = end
    return found


def declared(body: str, prop: str) -> list[str]:
    return re.findall(rf"(?<![\w-]){re.escape(prop)}\s*:\s*([^;]+)", body)


PHONE, DESK = 390, 1440  # the viewport widths the glass is read at


REDUCED = "(prefers-reduced-transparency: reduce)"


def width_holds(prelude: str, width: int) -> bool | None:
    """Whether the `(max-width: Npx)` / `(min-width: Npx)` conditions of a `@media` prelude hold at `width`; None when the prelude holds anything else."""
    conditions = re.findall(r"\(\s*(max|min)-width\s*:\s*([\d.]+)px\s*\)", prelude)
    rest = re.sub(r"\(\s*(?:max|min)-width\s*:\s*[\d.]+px\s*\)|@media|\band\b|\s", "", prelude)
    if not prelude.startswith("@media") or rest:
        return None
    return all(width <= float(px) if kind == "max" else width >= float(px) for kind, px in conditions)


def environment_matches(at: tuple[str, ...], supported: bool, reduced: bool, width: int = DESK) -> bool:
    """Whether every at-rule around a block holds in a browser `width` px wide that does (not) support the blur and does (not) ask for reduced transparency; any other at-rule is left out."""
    for prelude in at:
        if SUPPORTS_BLUR.match(prelude):
            if not supported:
                return False
        elif REDUCED in prelude:
            if not reduced or not width_holds(prelude.replace(REDUCED, ""), width):  # a `not (...)` or any other remainder is no active block
                return False
        elif not width_holds(prelude, width):
            return False
    return True


def cascaded(blocks_: list[tuple[tuple[str, ...], str, str]], selector: str, prop: str, supported: bool, reduced: bool, width: int = DESK) -> str | None:
    """The last value `prop` is given for `selector` in that environment (source order, the rules here share one specificity), or None."""
    value = None
    for at, sel, body in blocks_:
        if selector in {s.strip() for s in sel.split(",")} and environment_matches(at, supported, reduced, width) and (found := declared(body, prop)):
            value = found[-1].strip()
    return value


def resolved(value: str, blocks_: list[tuple[tuple[str, ...], str, str]], supported: bool, reduced: bool, width: int = DESK) -> str:
    """`value` with each var(--token) replaced by the :root token's cascaded value in that environment."""
    while match := re.search(r"var\(\s*(--[\w-]+)\s*\)", value):
        name = match.group(1)
        token = cascaded(blocks_, ":root", name, supported, reduced, width)
        assert token is not None, f"{name} is not declared on :root"
        value = value[:match.start()] + resolved(token, blocks_, supported, reduced, width) + value[match.end():]
    return value


class GlassStyleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.blocks = blocks(style_text())

    def test_the_served_page_blurs_its_panels_only_where_supported_and_turns_solid_under_reduced_transparency(self) -> None:
        # (1) :root declares the glass tokens.
        root = "\n".join(body for at, sel, body in self.blocks if sel == ":root" and not at)
        for token in ("--glass-fill", "--glass-blur", "--glass-edge", "--glass-shadow", "--glass-radius", "--glass-radius-sm"):
            self.assertTrue(declared(root, token), f":root lacks {token}")
        # (2) Every backdrop-filter lies in an @supports blur block, and sits on main, aside.side and .top only.
        filters = [(at, sel) for at, sel, body in self.blocks
                   if declared(body, "backdrop-filter") or declared(body, "-webkit-backdrop-filter")]
        for at, sel in filters:
            if any("prefers-reduced-transparency" in a for a in at):
                continue  # `none` under reduced transparency is checked in (3)
            self.assertTrue(any(SUPPORTS_BLUR.match(a) for a in at), f"{sel} blurs outside @supports")
        blurred = {s.strip() for at, sel in filters if any(SUPPORTS_BLUR.match(a) for a in at) for s in sel.split(",")}
        self.assertEqual(blurred, set(HOME_BLURRED))
        # (3) Reduced transparency: solid mantle, no blur, no colour fields.
        reduced = [(sel, body) for at, sel, body in self.blocks if any("prefers-reduced-transparency: reduce" in a for a in at)]
        self.assertTrue(reduced, "no prefers-reduced-transparency: reduce block")
        joined = "\n".join(body for _, body in reduced)
        self.assertRegex(joined, r"--glass-fill\s*:\s*var\(--mantle\)|--glass-fill\s*:\s*#1e2030")
        self.assertRegex(joined, r"backdrop-filter\s*:\s*none")
        fields = [body for sel, body in reduced if "body::before" in sel]
        self.assertTrue(fields and all(declared(b, "display") == ["none"] for b in fields), "colour field layer stays shown")
        # (4) Where the blur is supported and nothing is reduced, the colour-field layer paints its five gradients; elsewhere it stays hidden.
        for supported, shown in ((True, "block"), (False, "none")):
            for reduction in (False, True):
                display = cascaded(self.blocks, "body::before", "display", supported, reduction)
                self.assertEqual(display, shown if not reduction else "none", f"the colour-field layer displays {display} (supported={supported}, reduced={reduction})")
        self.assertEqual(cascaded(self.blocks, "body::before", "background", True, False).count("radial-gradient("), 5, "the colour-field layer paints no five gradients")

    def test_each_blurred_panel_computes_a_real_blur_and_a_translucent_fill_where_supported_and_none_and_a_solid_fill_otherwise_at_a_phone_and_a_desk_width(self) -> None:
        # A `--glass-blur: none` or an opaque `--glass-fill` keeps every token and reference the test above reads, and so would pass it with the glass gone;
        # a width condition on the reduced-transparency block would leave the phone translucent while the desk reads solid.
        for panel in HOME_BLURRED:
            fill_prop = "background"
            for width in (PHONE, DESK):
                for supported, reduced in ((True, False), (False, False), (True, True), (False, True)):
                    with self.subTest(panel=panel, width=width, supported=supported, reduced=reduced):
                        blur = cascaded(self.blocks, panel, "backdrop-filter", supported, reduced, width)
                        raw_fill = cascaded(self.blocks, panel, fill_prop, supported, reduced, width)
                        self.assertIsNotNone(raw_fill, f"{panel} has no fill")
                        fill = parse_colour(resolved(raw_fill, self.blocks, supported, reduced, width), {})
                        if supported and not reduced:
                            self.assertIsNotNone(blur, f"{panel} does not blur where supported")
                            match = re.search(r"blur\(\s*([\d.]+)px\s*\)", resolved(blur, self.blocks, supported, reduced, width))
                            self.assertTrue(match and float(match.group(1)) > 0, f"{panel} computes no blur: {blur}")
                            self.assertLess(fill[3], 1, f"{panel}'s fill is opaque where the blur shows through")
                        else:
                            self.assertIn(blur and resolved(blur, self.blocks, supported, reduced, width), (None, "none"), f"{panel} blurs")
                            self.assertEqual(fill[3], 1, f"{panel}'s fill is not solid")


# --- contrast (#2627, the project lead's 4.5:1 condition) -------------------------------------------------------

MIN_RATIO = 4.5
STATE_COLOURS = ("--peach", "--green", "--red", "--yellow", "--ov2")  # waiting on you, moving, problems, waiting on the lead, paused
TEXT_COLOURS = ("--text", "--sub1", "--sub0", "--ov2")
Colour = tuple[float, float, float, float]


def parse_colour(value: str, tokens: dict[str, str]) -> Colour:
    value = value.strip()
    if match := re.fullmatch(r"var\(\s*(--[\w-]+)\s*\)", value):
        return parse_colour(tokens[match.group(1)], tokens)
    if match := re.fullmatch(r"#([0-9a-fA-F]{6})", value):
        return (*(int(match.group(1)[i:i + 2], 16) for i in (0, 2, 4)), 1.0)
    if match := re.fullmatch(r"rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+)\s*)?\)", value):
        return (float(match.group(1)), float(match.group(2)), float(match.group(3)), float(match.group(4) or 1))
    raise AssertionError(f"not a colour the contrast test reads: {value!r}")


def over(top: Colour, below: Colour) -> Colour:
    alpha = top[3] + below[3] * (1 - top[3])
    return (*((top[i] * top[3] + below[i] * below[3] * (1 - top[3])) / alpha for i in range(3)), alpha)


def luminance(colour: Colour) -> float:
    lin = [(c / 255 / 12.92) if c / 255 <= 0.04045 else ((c / 255 + 0.055) / 1.055) ** 2.4 for c in colour[:3]]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def ratio(a: Colour, b: Colour) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def root_tokens(blocks_: list[tuple[tuple[str, ...], str, str]], supported: bool) -> dict[str, str]:
    """The :root custom properties; with `supported`, the @supports blur block's values on top."""
    tokens: dict[str, str] = {}
    for at, sel, body in blocks_:
        if sel != ":root" or (at and not (supported and any(SUPPORTS_BLUR.match(a) for a in at))):
            continue
        tokens.update((name, value.strip()) for name, value in re.findall(r"(--[\w-]+)\s*:\s*([^;]+)", body))
    return tokens


class GlassContrastTest(unittest.TestCase):
    def setUp(self) -> None:
        self.blocks = blocks(style_text())

    def test_every_turn_state_and_text_colour_reads_at_4_5_on_every_surface_over_the_lightest_and_darkest_background(self) -> None:
        tokens = root_tokens(self.blocks, supported=True)
        for name in ("--base", "--mantle", "--glass-fill", "--glass-fill-bar", *STATE_COLOURS, *TEXT_COLOURS):
            self.assertIn(name, tokens, f":root lacks {name}")
        layer = "\n".join(body for at, sel, body in self.blocks if sel == "body::before")
        stops = re.findall(r"radial-gradient\([^,()]*,\s*(var\(--field-[\w-]+\))", layer)
        self.assertEqual(len(stops), 5, "the colour-field layer lacks its five fields")
        base = parse_colour("var(--base)", tokens)
        lightest = base
        for stop in reversed(stops):  # the first gradient paints on top; every field at its peak alpha, all overlapping
            lightest = over(parse_colour(stop, tokens), lightest)
        points = {"darkest point (--base)": base, "lightest point (--base with every field at peak)": lightest}
        white = (255.0, 255.0, 255.0, 1.0)  # the sticky bar scrolls over a screenshot, and a screenshot can be white
        points_under_the_bar = {**points, "white screenshot scrolled beneath": white}
        failures = []
        surfaces_over = {
            "glass fill": ("--glass-fill", points),
            "glass bar fill (sticky header)": ("--glass-fill-bar", points_under_the_bar),
            "solid mantle fallback": ("--mantle", points_under_the_bar),
            "opened report's solid panel": ("--mantle", points),
        }
        for surface, (fill_token, backgrounds) in surfaces_over.items():
            for point, background in backgrounds.items():
                fill = over(parse_colour(f"var({fill_token})", tokens), background)
                for name in dict.fromkeys((*STATE_COLOURS, *TEXT_COLOURS)):
                    got = ratio(over(parse_colour(f"var({name})", tokens), fill), fill)
                    if got < MIN_RATIO:
                        failures.append(f"{name} on {surface} over the {point} reads {got:.2f}:1")
        self.assertEqual(failures, [], f"under {MIN_RATIO}:1:\n" + "\n".join(failures))

    def test_the_floating_panels_take_the_thick_glass_fill_token_which_is_translucent_over_the_blurred_page_and_reads_at_4_5_over_a_white_screenshot(self) -> None:
        # Today's solid mantle panels read at 4.5:1 too, so the fill each panel names and the token's thickness are what this checks (#2627).
        tokens = root_tokens(self.blocks, supported=True)
        thin, thick = (parse_colour(tokens[name], tokens) for name in ("--glass-fill", "--glass-fill-bar"))
        self.assertLess(thick[3], 1, "the thick fill is opaque where the blur shows through")
        self.assertGreater(thick[3], thin[3], "the thick fill is not thicker than the columns' fill")
        white = (255.0, 255.0, 255.0, 1.0)  # the chat, the account panels and the goal box float over whatever the page shows, a white screenshot included
        failures = []
        for panel in (".chat", ".acct-panel", ".goal-box"):
            raw = cascaded(self.blocks, panel, "background", True, False)
            self.assertEqual(raw, "var(--glass-fill-bar)", f"{panel} does not take the thick glass fill")
            self.assertEqual(parse_colour(resolved(raw, self.blocks, False, False), {})[3], 1, f"{panel}'s fill is not solid where the blur is unsupported")
            fill = over(parse_colour(resolved(raw, self.blocks, True, False), tokens), white)
            for name in dict.fromkeys((*STATE_COLOURS, *TEXT_COLOURS)):
                got = ratio(over(parse_colour(f"var({name})", tokens), fill), fill)
                if got < MIN_RATIO:
                    failures.append(f"{name} on {panel} over a white screenshot reads {got:.2f}:1")
        # An expanded chat thread lays its hover tint over the chat's fill; the text the row holds reads on both (GL-01).
        chat = over(parse_colour(resolved("var(--glass-fill-bar)", self.blocks, True, False), tokens), white)
        tint = cascaded(self.blocks, '.chat-thread[aria-expanded="true"]', "background", True, False)
        self.assertIsNotNone(tint, "an expanded chat thread has no tint")
        expanded = over(parse_colour(tint, tokens), chat)
        for selector in (".chat-thread-first", ".chat-thread-project", ".chat-thread-age"):
            text = cascaded(self.blocks, selector, "color", True, False)
            self.assertIsNotNone(text, f"{selector} has no colour")
            for layer, fill in (("the chat's fill", chat), ("an expanded thread's tint", expanded)):
                got = ratio(over(parse_colour(text, tokens), fill), fill)
                if got < MIN_RATIO:
                    failures.append(f"{selector} ({text}) on {layer} over a white screenshot reads {got:.2f}:1")
        # The capacity button in the sticky header lays its hover tint over the thick bar fill, over whatever screenshot scrolls beneath; its words read on both (G01).
        header = over(parse_colour(resolved("var(--glass-fill-bar)", self.blocks, True, False), tokens), white)
        hover = cascaded(self.blocks, '.btn-quiet:hover:not(:disabled):not([aria-disabled="true"])', "background", True, False)
        self.assertIsNotNone(hover, "a quiet button has no hover tint")
        hovered = over(parse_colour(resolved(hover, self.blocks, True, False), tokens), header)
        for selector in (".cap-none", ".cap"):
            text = cascaded(self.blocks, selector, "color", True, False)
            self.assertIsNotNone(text, f"{selector} has no colour")
            got = ratio(over(parse_colour(resolved(text, self.blocks, True, False), tokens), hovered), hovered)
            if got < MIN_RATIO:
                failures.append(f"{selector} ({text}) on the hovered capacity button over a white screenshot reads {got:.2f}:1")
        self.assertEqual(failures, [], f"under {MIN_RATIO}:1:\n" + "\n".join(failures))

    def test_main_stacks_above_the_side_column_so_the_goal_box_hanging_below_a_short_main_is_not_covered(self) -> None:
        # The blur makes main and aside.side each a stacking context; with equal order the later side column paints over the box (#2627).
        def stacking(selector: str) -> tuple[str | None, str | None]:
            return (cascaded(self.blocks, selector, "position", True, False), cascaded(self.blocks, selector, "z-index", True, False))

        position, z_main = stacking("main")
        self.assertIn(position, ("relative", "absolute", "sticky"), "main's z-index takes no effect")
        _, z_side = stacking("aside.side")
        self.assertGreater(int(z_main or 0), int(z_side or 0), "the side column is not below main")

    def test_the_column_glass_takes_no_room_so_each_column_keeps_the_box_and_every_child_the_place_it_has_on_main(self) -> None:
        # A padded, bordered or inset column pushed the content down and in (#2627); the glass is a layer reaching out past the column instead.
        for column in ("main", "aside.side"):
            for width in (DESK, 480, PHONE):
                for prop in ("padding", "border", "margin", "background"):
                    self.assertIsNone(cascaded(self.blocks, column, prop, True, False, width), f"{column} takes room or paints its own box ({prop}) at {width}px")
            self.assertEqual(cascaded(self.blocks, f"{column}::before", "position", True, False), "absolute", f"{column}'s glass layer takes room")

    def test_main_glass_reaches_past_the_lead_cards_bleed_and_the_two_layers_fit_the_gap_at_every_width(self) -> None:
        # Between 901 and 1180 px the 32px bleed of the lead card hung outside main's layer and touched the side column's (#2627).
        def px(value: str | None) -> int:
            return int(re.fullmatch(r"-?(\d+)px", value.strip()).group(1))

        for width in (1440, 1180, 1024, 901, 900, 480, 390):
            bleed = px(cascaded(self.blocks, ".card.lead", "margin", True, False, width).split()[-1])
            reach = px(cascaded(self.blocks, "main", "--px", True, False, width))
            side = px(cascaded(self.blocks, "aside.side", "--px", True, False, width))
            self.assertGreaterEqual(reach, bleed, f"the lead card's {bleed}px bleed leaves main's glass at {width}px")
            if width > 900:  # two columns: the layers share the grid's column gap
                gap = px(cascaded(self.blocks, ".desk-grid", "column-gap", True, False, width))
                self.assertLessEqual(reach + side, gap, f"the two glass layers overlap at {width}px")

    def test_the_main_and_side_columns_each_take_the_glass_fill_and_blur_from_the_shared_tokens_and_go_solid_under_reduced_transparency(self) -> None:
        def rules(column: str, matches) -> list[str]:
            return [body for at, sel, body in self.blocks
                    if column in {s.strip() for s in sel.split(",")} and matches(at)]

        def supported(at: tuple[str, ...]) -> bool:
            return any(SUPPORTS_BLUR.match(a) for a in at)

        def reduced(at: tuple[str, ...]) -> bool:
            return any("prefers-reduced-transparency: reduce" in a for a in at)

        for column in ("main::before", "aside.side::before"):
            fills = [v for body in rules(column, lambda at: not at) for v in declared(body, "background")]
            self.assertIn("var(--glass-fill)", fills, f"{column} lacks the shared glass fill")
            blurs = [v.strip() for body in rules(column, supported) for p in ("backdrop-filter", "-webkit-backdrop-filter")
                     for v in declared(body, p)]
            self.assertEqual(blurs, ["var(--glass-blur)"] * 2, f"{column} lacks the shared glass blur where supported")
            solid = [v.strip() for body in rules(column, reduced) for v in declared(body, "backdrop-filter")]
            self.assertEqual(solid, ["none"], f"{column} still blurs under reduced transparency")
        # The fill the columns take is the solid mantle under reduced transparency.
        roots = [v.strip() for at, sel, body in self.blocks if sel == ":root" and reduced(at) for v in declared(body, "--glass-fill")]
        self.assertEqual(roots, ["var(--mantle)"])


# --- Home's focal card in Chromium (issue 2801) ------------------------------------------------------------------

FIELDS = ("--field-peach", "--field-violet", "--field-teal", "--field-blue", "--field-green")
# The page's colour tokens, and for every drawn text of the focal card (and every drawn field) its colour, its opacity and the
# background layers from it up to and including the card's own fill. A disabled control is left out (it is exempt from contrast).
CARD_READING = """() => {
  const card = document.querySelector("#home-left .home-focal");
  const probe = (value) => { const n = document.createElement("i"); n.style.color = value; document.body.appendChild(n);
    const got = getComputedStyle(n).color; n.remove(); return got; };
  const rgba = (css) => { const m = css.match(/[\\d.]+/g).map(Number); return [m[0], m[1], m[2], m.length > 3 ? m[3] : 1]; };
  const root = getComputedStyle(document.documentElement);
  const tokens = {};
  for (const name of ["--base", ...__FIELDS__]) tokens[name] = rgba(probe(root.getPropertyValue(name).trim()));
  const shown = (n) => n.checkVisibility({checkOpacity: true, checkVisibilityCSS: true});
  const inert = (n) => n.closest(":disabled, [aria-disabled='true']") !== null;
  const stack = (el) => {
    const layers = [];
    let opacity = 1;
    for (let n = el; n !== null; n = n === card ? null : n.parentElement) {
      const s = getComputedStyle(n);
      opacity *= parseFloat(s.opacity);
      const bg = rgba(s.backgroundColor);
      if (bg[3] > 0) layers.push(bg);
    }
    return {layers, opacity};
  };
  const found = [];
  const walker = document.createTreeWalker(card, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
    const el = node.parentElement;
    if (node.textContent.trim() === "" || !shown(el) || inert(el) || el.closest("img, figure") !== null) continue;
    found.push({what: node.textContent.trim().slice(0, 40), colour: rgba(getComputedStyle(el).color), ...stack(el)});
  }
  for (const field of card.querySelectorAll("textarea, input")) {
    if (shown(field) && !inert(field)) found.push({what: "field " + field.className, colour: rgba(getComputedStyle(field).color), ...stack(field)});
  }
  const style = getComputedStyle(card);
  return {tokens, found, fill: rgba(style.backgroundColor), blur: style.backdropFilter,
          supported: CSS.supports("backdrop-filter", "blur(1px)"), reduced: matchMedia("(prefers-reduced-transparency: reduce)").matches};
}""".replace("__FIELDS__", str(list(FIELDS)))
# The Home controls by name, and what a tab stop's ring is.
HOME_CONTROLS = {
    "header Ask": "#home-ask", "header New goal": "#home-goal", "menu": "#home-menu-open",
    "menu item": ".home-menu-list a, .home-menu-list button", "option": "#home-left .home-focal .opt",
    "Details": "#home-left .home-details > summary", "Something else": "#home-left .home-else",
    "Up next title": "#home-next .home-next-title", "project row": "#home-rows .home-row",
}
TAB_STOP = """(controls) => {
  const el = document.activeElement;
  const style = getComputedStyle(el);
  const kinds = Object.entries(controls).filter(([, selector]) => el.matches(selector)).map(([kind]) => kind);
  return {kinds, id: el.id || el.className || el.tagName, home: el.closest("header.top, #home") !== null,
          outline: style.outlineStyle, width: style.outlineWidth, shadow: style.boxShadow, body: el === document.body};
}"""


class HomeGlassTest(HomeCase):
    @classmethod
    def setUpClass(cls) -> None:
        # The gate is called in this file, where the browser tier looks for it; Home's own setup then launches the browser.
        chromium_or_skip(cls("run"))
        super().setUpClass()

    def read_card(self, page) -> dict:
        page.get_by_text("Details", exact=True).click()  # the card's other parts are read too
        page.get_by_role("button", name="Something else").click()  # and its writing space
        return page.evaluate(CARD_READING)

    def contrast_failures(self, read: dict) -> list[str]:
        tokens = {name: tuple(value) for name, value in read["tokens"].items()}
        lightest = tokens["--base"]
        for name in reversed(FIELDS):  # every colour field at its peak, all overlapping, as the contrast test above reads them
            lightest = over(tokens[name], lightest)
        failures = []
        for point, background in (("darkest point (--base)", tokens["--base"]), ("lightest point (every field at peak)", lightest)):
            for found in read["found"]:
                fill = background
                for layer in reversed(found["layers"]):
                    fill = over(tuple(layer), fill)
                red, green, blue, alpha = found["colour"]
                text = over((red, green, blue, alpha * found["opacity"]), fill)
                got = ratio(text, fill)
                if got < MIN_RATIO:
                    failures.append(f"{found['what']!r} reads {got:.2f}:1 over the {point}")
        return failures

    def test_the_focal_card_reads_at_4_5_on_the_composited_background_goes_solid_under_reduced_transparency_and_every_control_shows_focus(self) -> None:
        # Where the blur is supported the card is translucent glass that blurs, and its words and controls read at 4.5:1 over the lightest and
        # darkest point of the page behind it.
        page = self.opened("home-reviewed", 1440, 900)
        glass = self.read_card(page)
        self.assertTrue(glass["supported"] and not glass["reduced"])
        self.assertGreater(len(glass["found"]), 5, "the card's words and controls were not read")
        self.assertLess(glass["fill"][3], 1, "the card's fill is opaque where the blur shows through")
        self.assertRegex(glass["blur"], r"blur\(\s*[\d.]+px\s*\)", "the card does not blur where supported")
        self.assertEqual(self.contrast_failures(glass), [], f"under {MIN_RATIO}:1")

        # Under reduced transparency the same card is opaque, has no blur, and still reads.
        cdp = page.context.new_cdp_session(page)
        cdp.send("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-transparency", "value": "reduce"}]})
        solid = page.evaluate(CARD_READING)
        self.assertTrue(solid["reduced"])
        self.assertEqual((solid["fill"][3], solid["blur"]), (1, "none"))
        self.assertEqual(self.contrast_failures(solid), [], f"under {MIN_RATIO}:1")

        # Tabbing from the top of the page reaches every kind of Home control with a ring (an outline or a shadow), the menu opened by the keyboard.
        page = self.opened("home-reviewed", 1440, 900)
        reached: dict[str, list[str]] = {}
        stops = []
        for _ in range(60):
            page.keyboard.press("Tab")
            stop = page.evaluate(TAB_STOP, HOME_CONTROLS)
            if stop["body"]:
                break
            stops.append(stop)
            ring = stop["outline"] != "none" and stop["width"] != "0px" or stop["shadow"] != "none"
            if stop["home"]:
                self.assertTrue(ring, f"{stop['id']} takes focus with no ring")
            for kind in stop["kinds"]:
                reached.setdefault(kind, []).append(stop["id"])
            if "menu" in stop["kinds"]:
                page.keyboard.press("Enter")  # open the menu: its items follow in the tab order
        self.assertEqual(sorted(reached), sorted(HOME_CONTROLS), f"tabbing reached {sorted(reached)}")


if __name__ == "__main__":
    unittest.main()
