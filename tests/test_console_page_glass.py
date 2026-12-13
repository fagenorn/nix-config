"""The desk page's glass: shared tokens, blur only where supported, solid under reduced transparency (#2627)."""
import colorsys
import re
import unittest
from pathlib import Path

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "fast"

PAGE = Path(__file__).resolve().parents[1] / "python/agent_tools/console/page.html"
SUPPORTS_BLUR = re.compile(r"@supports\s*\(?\s*\(\s*(?:-webkit-)?backdrop-filter\s*:\s*blur\(1px\)\s*\)")
BLURRED = ("main::before", "aside.side::before", ".top")  # the column glass is a layer behind each column, so it takes no room (#2627)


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
        self.assertEqual(blurred, set(BLURRED))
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
        for panel in BLURRED:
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

    def test_words_on_every_glass_control_read_at_4_5_and_the_focus_ring_at_3_over_the_lightest_and_darkest_background(self) -> None:
        # The glass buttons and its hover, the field and code well, and the primary's gradient stops (#2628), over the column glass or the thick bar glass, over the lightest and darkest background points
        # (and a white screenshot under the bar); the lavender ring over the glass it is drawn over.
        tokens = root_tokens(self.blocks, supported=True)
        for name in ("--glass-control", "--glass-control-hover", "--glass-well", "--glass-peach-top", "--glass-peach-bottom", "--glass-peach-top-hover", "--glass-peach-bottom-hover"):
            self.assertIn(name, tokens, f":root lacks {name}")
        layer = "\n".join(body for at, sel, body in self.blocks if sel == "body::before")
        stops = re.findall(r"radial-gradient\([^,()]*,\s*(var\(--field-[\w-]+\))", layer)
        base = parse_colour("var(--base)", tokens)
        lightest = base
        for stop in reversed(stops):
            lightest = over(parse_colour(stop, tokens), lightest)
        points = {"darkest point": base, "lightest point": lightest}
        white = (255.0, 255.0, 255.0, 1.0)
        points_under_the_bar = {**points, "white screenshot scrolled beneath": white}
        kept = ":not(.field-bare):not(:disabled):not([aria-disabled=\"true\"]):not([aria-busy=\"true\"])"
        failures = []
        for width in (PHONE, DESK):
            for supported, reduced in ENVIRONMENTS:
                def colour(expr: str) -> Colour:
                    return parse_colour(resolved(expr, self.blocks, supported, reduced, width), {})

                def fill_of(selector: str, prop: str = "background") -> Colour:
                    raw = cascaded(self.blocks, selector, prop, supported, reduced, width)
                    self.assertIsNotNone(raw, f"{selector} has no {prop}")
                    return colour(raw)

                glass = {"column glass": (colour("var(--glass-fill)"), points), "bar glass": (colour("var(--glass-fill-bar)"), points_under_the_bar)}
                surfaces = {}
                for kind in GLASS_KINDS:
                    for state, selector in (("", f"{kind}{KEEPS_ITS_LOOK}"), (" hover", f"{kind}:hover{KEEPS_ITS_LOOK}")):
                        surfaces[f"{kind[1:]}{state}"] = fill_of(selector)
                for kind in (".field-line", ".field-area", ".field-code"):
                    surfaces[f"{kind[1:]} well"] = fill_of(f"{kind}{kept}")
                surfaces["md-pre well"], surfaces["md-code well"] = fill_of(".md-pre"), fill_of("code.md-code")
                for layer_name, (below, backgrounds) in glass.items():
                    for point, background in backgrounds.items():
                        under = over(below, background)
                        for surface, fill in surfaces.items():
                            on = over(fill, under)
                            for name in dict.fromkeys((*STATE_COLOURS, *TEXT_COLOURS)):
                                got = ratio(over(colour(f"var({name})"), on), on)
                                if got < MIN_RATIO:
                                    failures.append(f"{name} on {surface} on the {layer_name} over the {point} at {width}px (blur {supported}, reduced {reduced}) reads {got:.2f}:1")
                        ring = colour(self.ring(width, supported, reduced))
                        got = ratio(over(ring, under), under)
                        if got < 3:
                            failures.append(f"the focus ring on the {layer_name} over the {point} at {width}px (blur {supported}, reduced {reduced}) reads {got:.2f}:1")
                peach = colour("var(--peach)")
                crust = colour("var(--crust)")
                for state, selector in (("rest", ".btn-primary"), ("hover", ".btn-primary:hover:not(:disabled):not([aria-disabled=\"true\"])")):
                    names = re.findall(r"var\((--[\w-]+)\)", cascaded(self.blocks, selector, "background-image", supported, reduced, width) or "")
                    self.assertGreaterEqual(len(names), 2, f"the {state} primary has no gradient stops")
                    for name in names:
                        stop = over(colour(f"var({name})"), peach)
                        got = ratio(crust, stop)
                        if got < MIN_RATIO:
                            failures.append(f"crust on the {state} primary's stop {name} reads {got:.2f}:1")
        self.assertEqual(failures, [], f"under their ratio:\n" + "\n".join(dict.fromkeys(failures)))

    def test_a_sprint_rows_progress_track_shows_at_3_to_1_against_the_glass_at_phone_and_desk_width(self) -> None:
        # The --mantle track over the --mantle-based column glass read about 1:1 (#2628): the track takes a 1px inset edge from a glass token, a box-shadow and no border so the 16px and 28px tracks keep their inner box;
        # the edge is drawn by the track's ::after, over its stretches (an opaque stretch fills the track and would paint over the track's own shadow);
        # laid over the column glass at the darkest and the lightest background point it reads 3:1 or better against that glass, and the dark fill stays apart from the idle grey.
        tokens = root_tokens(self.blocks, supported=True)
        layer = "\n".join(body for at, sel, body in self.blocks if sel == "body::before")
        stops = re.findall(r"radial-gradient\([^,()]*,\s*(var\(--field-[\w-]+\))", layer)
        base = parse_colour("var(--base)", tokens)
        lightest = base
        for stop in reversed(stops):
            lightest = over(parse_colour(stop, tokens), lightest)
        points = {"darkest point": base, "lightest point": lightest}
        failures = []
        for selector in (".lane-track", ".lane-big .lane-track"):
            for width in (PHONE, DESK):
                for supported, reduced in ENVIRONMENTS:
                    edge_layer = ".lane-track::after"
                    shadow = cascaded(self.blocks, edge_layer, "box-shadow", supported, reduced, width)
                    match = re.fullmatch(r"inset 0 0 0 1px (var\(--glass-[\w-]+\))", shadow or "")
                    self.assertIsNotNone(match, f"the track's ::after box-shadow {shadow} is not a 1px inset edge from a glass token at {width}px")
                    for prop, want in (("content", '""'), ("position", "absolute"), ("inset", "0"), ("border-radius", "inherit"), ("pointer-events", "none")):
                        self.assertEqual(cascaded(self.blocks, edge_layer, prop, supported, reduced, width), want, f"the edge layer's {prop} at {width}px")
                    self.assertIsNone(cascaded(self.blocks, ".lane-track", "box-shadow", supported, reduced, width), "the track's own shadow is painted under its stretches")
                    self.assertIsNone(cascaded(self.blocks, ".lane-big .lane-track::after", "box-shadow", supported, reduced, width), "the big track overrides the edge")
                    self.assertIsNone(cascaded(self.blocks, ".lane-stretch", "z-index", supported, reduced, width), "a stretch is lifted over the edge")
                    self.assertIsNone(cascaded(self.blocks, edge_layer, "z-index", supported, reduced, width), "the edge layer leaves the tree order that puts it over the stretches")
                    for prop in ("border", "border-width", "border-style", "border-color", "outline"):
                        self.assertIsNone(cascaded(self.blocks, selector, prop, supported, reduced, width), f"{selector} takes room with a {prop} at {width}px")
                    self.assertIsNone(cascaded(self.blocks, ".lane-big .lane-track", "box-shadow", supported, reduced, width), "the big track overrides the edge")
                    edge = parse_colour(resolved(match.group(1), self.blocks, supported, reduced, width), {})
                    column = parse_colour(resolved("var(--glass-fill)", self.blocks, supported, reduced, width), {})
                    for point, background in points.items():
                        glass = over(column, background)
                        got = ratio(over(edge, glass), glass)
                        if got < 3:
                            failures.append(f"the track's edge over the column glass at the {point} at {width}px (blur {supported}, reduced {reduced}) reads {got:.2f}:1")
                    fill = parse_colour(resolved(cascaded(self.blocks, ".lane-track", "background", supported, reduced, width), self.blocks, supported, reduced, width), {})
                    idle = parse_colour(resolved(cascaded(self.blocks, ".lane-idle", "background", supported, reduced, width), self.blocks, supported, reduced, width), {})
                    self.assertGreaterEqual(ratio(fill, idle), 2, f"the dark track fill is not apart from the idle grey at {width}px")
        self.assertEqual(failures, [], "under 3:1:\n" + "\n".join(dict.fromkeys(failures)))

    def ring(self, width: int, supported: bool, reduced: bool) -> str:
        """The colour of the cascaded focus ring of every control kind (they must agree), as the page names it."""
        colours = set()
        for selector in (":focus-visible", ".btn-primary:focus-visible", ".btn-quiet:focus-visible", ".btn-danger:focus-visible", ".btn-option:focus-visible",
                         ".field-line:focus-visible", ".field-area:focus-visible", ".field-code:focus-visible"):
            outline = cascaded(self.blocks, selector, "outline", supported, reduced, width)
            self.assertIsNotNone(outline, f"{selector} draws no ring")
            colours.add(outline.split()[-1])
        self.assertEqual(len(colours), 1, f"the rings disagree: {colours}")
        return colours.pop()


# --- the controls (#2628) -----------------------------------------------------------------------------------------

GLASS_KINDS = (".btn-quiet", ".btn-danger", ".btn-option")
ENVIRONMENTS = ((True, False), (False, False), (True, True), (False, True))  # (the blur is supported, reduced transparency is asked for)
KEEPS_ITS_LOOK = ":not(.btn-bare):not(:disabled):not([aria-disabled=\"true\"]):not([aria-busy=\"true\"]):not([aria-pressed=\"true\"])"  # bare, disabled, busy and pressed buttons keep their look


class GlassControlTest(unittest.TestCase):
    def setUp(self) -> None:
        self.blocks = blocks(style_text())

    def test_the_quiet_danger_and_option_buttons_take_the_dark_glass_fill_and_light_edge_from_the_shared_tokens(self) -> None:
        # The glass is the desk addendum's: no backdrop-filter of their own (the column glass behind them blurs), solid wherever the blur is not.
        base = parse_colour("var(--base)", root_tokens(self.blocks, supported=True))
        for kind in GLASS_KINDS:
            rest, hover = f"{kind}{KEEPS_ITS_LOOK}", f"{kind}:hover{KEEPS_ITS_LOOK}"
            for width in (PHONE, DESK):
                for supported, reduced in ENVIRONMENTS:
                    with self.subTest(kind=kind, width=width, supported=supported, reduced=reduced):
                        fills = {}
                        for state, selector in (("rest", rest), ("hover", hover)):
                            raw = cascaded(self.blocks, selector, "background", supported, reduced, width)
                            self.assertRegex(raw or "none", r"var\(--glass-[\w-]+\)", f"{kind} {state} fill is {raw}, not one --glass-* token")
                            fills[state] = parse_colour(resolved(raw, self.blocks, supported, reduced, width), {})
                            self.assertEqual(fills[state][3] < 1, supported and not reduced, f"{kind} {state} fill {fills[state]} is not translucent exactly where the blur is supported")
                            for prop in ("backdrop-filter", "-webkit-backdrop-filter"):
                                self.assertIsNone(cascaded(self.blocks, selector, prop, supported, reduced, width), f"{kind} {state} blurs on its own")
                        self.assertEqual(cascaded(self.blocks, rest, "border-color", supported, reduced, width), "var(--glass-edge)")
                        self.assertEqual(cascaded(self.blocks, rest, "box-shadow", supported, reduced, width), "inset 0 1px 0 var(--glass-edge-top)")
                        self.assertEqual(cascaded(self.blocks, hover, "border-color", supported, reduced, width), "var(--glass-edge-top)", f"{kind}'s hover edge is not a shared glass edge token")
                        self.assertGreater(luminance(over(fills["hover"], base)), luminance(over(fills["rest"], base)), f"{kind}'s hover fill is not lighter")


    def test_the_main_button_keeps_a_peach_glass_gradient_and_glow_and_drops_them_when_disabled(self) -> None:
        # The main button is still orange, as tinted glass: a peach gradient over its peach colour, a light top highlight and a soft peach glow, all tokens;
        # the disabled one is the solid --s1 button again.
        rest = ".btn-primary"
        hover = ".btn-primary:hover:not(:disabled):not([aria-disabled=\"true\"])"
        disabled = (".btn-primary:disabled", ".btn-primary[aria-disabled=\"true\"]")
        for width in (PHONE, DESK):
            for supported, reduced in ENVIRONMENTS:
                with self.subTest(width=width, supported=supported, reduced=reduced):
                    tokens = root_tokens(self.blocks, supported)
                    peach = parse_colour(resolved(cascaded(self.blocks, rest, "background", supported, reduced, width), self.blocks, supported, reduced, width), {})
                    self.assertEqual(peach[:3], parse_colour("var(--peach)", tokens)[:3], "the main button lost its peach colour")
                    crust = parse_colour("var(--crust)", tokens)
                    lightness = {}
                    for state, selector in (("rest", rest), ("hover", hover)):
                        raw = cascaded(self.blocks, selector, "background-image", supported, reduced, width)
                        self.assertRegex(raw or "none", r"^linear-gradient\(", f"{state} background-image is {raw}, not a gradient")
                        names = re.findall(r"var\((--[\w-]+)\)", raw)
                        self.assertGreaterEqual(len(names), 2, f"{state} gradient has fewer than two token stops: {raw}")
                        stops = []
                        for name in names:
                            self.assertTrue(name.startswith("--glass-peach"), f"{state} stop {name} is no peach glass token")
                            stop = over(parse_colour(resolved(f"var({name})", self.blocks, supported, reduced, width), {}), peach)
                            hue = colorsys.rgb_to_hls(*(c / 255 for c in stop[:3]))[0] * 360
                            self.assertTrue(10 <= hue <= 35, f"{state} stop {name} has hue {hue:.0f}, not peach")
                            self.assertGreaterEqual(ratio(crust, stop), MIN_RATIO, f"crust on {state} stop {name} reads {ratio(crust, stop):.2f}")
                            stops.append(stop)
                        lightness[state] = sum(luminance(stop) for stop in stops) / len(stops)
                    self.assertGreater(lightness["hover"], lightness["rest"], "the hover gradient is not lighter")
                    shadow = cascaded(self.blocks, rest, "box-shadow", supported, reduced, width)
                    match = re.fullmatch(r"inset 0 1px 0 var\((--glass-[\w-]+)\), 0 \d+px \d+px var\((--glass-peach-glow)\)", shadow or "")
                    self.assertIsNotNone(match, f"box-shadow {shadow} is not a light top highlight and a peach glow token")
                    self.assertGreater(luminance(parse_colour(resolved(f"var({match.group(1)})", self.blocks, supported, reduced, width), {})), luminance(peach), "the top highlight is not lighter than the peach")
                    glow = parse_colour(resolved("var(--glass-peach-glow)", self.blocks, supported, reduced, width), {})
                    self.assertTrue(10 <= colorsys.rgb_to_hls(*(c / 255 for c in glow[:3]))[0] * 360 <= 35 and glow[3] < 1, f"the glow {glow} is not a soft peach")
                    for selector in disabled:
                        background = cascaded(self.blocks, selector, "background", supported, reduced, width)
                        self.assertEqual(background, "var(--s1)", f"{selector} background is {background}")
                        self.assertIsNone(cascaded(self.blocks, selector, "background-image", supported, reduced, width), f"{selector} keeps a gradient")
                        self.assertEqual(cascaded(self.blocks, selector, "box-shadow", supported, reduced, width), "none", f"{selector} keeps the glow")

    def test_text_boxes_and_code_blocks_take_the_darker_translucent_fill_and_light_edge_from_the_shared_tokens(self) -> None:
        # A text box, the code field, a code block and inline code sit in a well darker than the glass: the --glass-well token, translucent only where the blur is supported, solid otherwise;
        # the boxes take the glass edge, the disabled and busy ones keep their dashed or dotted --s1 border, and a badge takes the glass edge unless it is pressed.
        base = parse_colour("var(--base)", root_tokens(self.blocks, supported=True))
        kept = ":not(.field-bare):not(:disabled):not([aria-disabled=\"true\"]):not([aria-busy=\"true\"])"
        wells = [f"{kind}{kept}" for kind in (".field-line", ".field-area", ".field-code")] + [".md-pre", "code.md-code"]
        for selector in wells:
            for width in (PHONE, DESK):
                for supported, reduced in ENVIRONMENTS:
                    with self.subTest(selector=selector, width=width, supported=supported, reduced=reduced):
                        raw = cascaded(self.blocks, selector, "background", supported, reduced, width)
                        self.assertEqual(raw, "var(--glass-well)", f"{selector} background is {raw}, not the well token")
                        well = parse_colour(resolved(raw, self.blocks, supported, reduced, width), {})
                        fill = parse_colour(resolved("var(--glass-fill)", self.blocks, supported, reduced, width), {})
                        self.assertEqual(well[3] < 1, supported and not reduced, f"{selector}'s well {well} is not translucent exactly where the blur is supported")
                        self.assertLess(luminance(over(well, base)), luminance(over(fill, base)), f"{selector}'s well is not darker than the glass fill")
                        if selector.startswith(".field-"):
                            self.assertEqual(cascaded(self.blocks, selector, "border-color", supported, reduced, width), "var(--glass-edge)")
                        else:
                            self.assertIn("var(--glass-edge)", cascaded(self.blocks, selector, "border", supported, reduced, width) or "", f"{selector} has no glass edge")
                        for prop in ("backdrop-filter", "-webkit-backdrop-filter"):
                            self.assertIsNone(cascaded(self.blocks, selector, prop, supported, reduced, width), f"{selector} blurs on its own")
        for kind in (".field-line", ".field-area", ".field-code"):
            for state in (":disabled", "[aria-disabled=\"true\"]"):
                self.assertEqual(cascaded(self.blocks, f"{kind}{state}", "border-color", True, False), "var(--s1)", f"{kind}{state} lost its --s1 border")
                self.assertEqual(cascaded(self.blocks, f"{kind}{state}", "border-style", True, False), "dashed")
            self.assertEqual(cascaded(self.blocks, f"{kind}[aria-busy=\"true\"]", "border-style", True, False), "dotted")
        for badge in ("kbd", ".btn-option kbd"):
            self.assertEqual(cascaded(self.blocks, badge, "border-color", True, False), "var(--glass-edge)", f"{badge} has no glass edge")
        pressed = ".btn-option[aria-pressed=\"true\"] kbd"
        self.assertEqual(cascaded(self.blocks, pressed, "background", True, False), "var(--lav)")
        self.assertEqual(cascaded(self.blocks, pressed, "border-color", True, False), "var(--lav)")


if __name__ == "__main__":
    unittest.main()
