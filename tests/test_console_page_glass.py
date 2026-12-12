"""The desk page's glass: shared tokens, blur only where supported, solid under reduced transparency (#2627)."""
import re
import unittest
from pathlib import Path

TIER = "fast"

PAGE = Path(__file__).resolve().parents[1] / "python/agent_tools/console/page.html"
SUPPORTS_BLUR = re.compile(r"@supports\s*\(?\s*\(\s*(?:-webkit-)?backdrop-filter\s*:\s*blur\(1px\)\s*\)")
BLURRED = ("main", "aside.side", ".top")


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


if __name__ == "__main__":
    unittest.main()
