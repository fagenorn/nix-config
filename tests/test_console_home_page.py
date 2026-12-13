"""Home's page in Chromium (issue 2801): `page.html` with its layout meta set to home, served from a route-fulfilled
`http://console.test/` over the fixture views of `console_home_fixtures`.

Run: just test-files tests/test_console_home_page.py
"""
import json
import unittest

from agent_tools.console.view import encode_view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .console_browser import LAUNCH_ARGS, chromium_or_skip
from .console_home_fixtures import FIXTURES, HOME_PAGE_TEXT, NOW
from .test_console_controls import CONSOLE_URL, PAGE_STUBS, SETTLE

TIER = "integration"  # it drives Chromium

WIDTHS = ((1440, 900), (390, 844))
# What is drawn: the visible elements the page's body holds, and the words of every text node whose element is drawn.
DRAWN = """() => {
  const shown = (node) => node.checkVisibility({checkOpacity: true, checkVisibilityCSS: true});
  const words = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
    const parent = node.parentElement;
    if (parent.closest("script, style, template") === null && node.textContent.trim() !== "" && shown(parent)) {
      words.push(...node.textContent.trim().split(/\\s+/));
    }
  }
  const text = (selector) => Array.from(document.querySelectorAll(selector)).filter(shown).map((n) => n.textContent.trim());
  const drawn = (selector) => Array.from(document.querySelectorAll(selector)).some(shown);
  return {
    layout: document.getElementById("console-layout").content,
    words,
    header: text("header.top button, header.top .brand, header.top a"),
    lines: text("#home .home-line"),
    rows: Array.from(document.querySelectorAll("#home .home-row")).filter(shown).map((row) => ({
      text: row.textContent.trim().replace(/\\s+/g, " "), href: row.getAttribute("href")})),
    others: ["#statement", "#promoted", "#reading", "#inbox", "#digest", "#projects", "#unmanaged", "#register", "#pool",
             "#chat-ask", "#chat", "#goal", "#offline", ".home-menu-list", "#accounts", "#sharing", "#host-alerts", ".viewer"]
      .filter(drawn),
  };
}"""


def served(route) -> None:
    """Home at `/`: the page the service serves there, with the test's token."""
    path = route.request.url.removeprefix(CONSOLE_URL) or "/"
    if path == "/":
        route.fulfill(status=200, content_type="text/html", body=HOME_PAGE_TEXT)
    else:
        route.fulfill(status=204, body="")


class HomeCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        chromium_or_skip(cls("run"))  # raises SkipTest when there is no browser
        from playwright.sync_api import sync_playwright
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch(args=LAUNCH_ARGS)
        cls.addClassCleanup(cls.browser.close)

    def draw(self, fixture: str, width: int, height: int) -> dict:
        """Load Home at `width` x `height`, push the fixture's frame and read what is drawn."""
        page = self.browser.new_page(viewport={"width": width, "height": height})
        self.addCleanup(page.close)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.route(f"{CONSOLE_URL}/**", served)
        page.add_init_script(PAGE_STUBS)
        page.clock.set_fixed_time(NOW)
        page.goto(CONSOLE_URL + "/")
        page.evaluate(SETTLE)
        page.evaluate("(view) => window.__step({ frame: view })", json.loads(encode_view(FIXTURES[fixture]())))
        page.evaluate(SETTLE)
        self.assertEqual(errors, [])
        return page.evaluate(DRAWN)


class HomeCaughtUpTest(HomeCase):
    def test_caught_up_draws_the_header_two_lines_and_three_rows_in_under_40_words(self):
        for width, height in WIDTHS:
            with self.subTest(width=width):
                drawn = self.draw("home-caught-up", width, height)
                self.assertEqual(drawn["layout"], "home")
                self.assertEqual(drawn["header"], ["Console", "Ask", "New goal", "Menu"])
                self.assertEqual(drawn["lines"], ["You're caught up.", "All 3 projects are on track."])
                self.assertEqual(drawn["rows"], [{"text": f"{name} On track", "href": "/work"}
                                                 for name in ("nodo", "jarbird", "nix-config")])
                self.assertEqual(drawn["others"], [])  # the desk's sections, the Ask dock, the boxes and the menu are not drawn
                self.assertLess(len(drawn["words"]), 40, drawn["words"])


if __name__ == "__main__":
    unittest.main()
