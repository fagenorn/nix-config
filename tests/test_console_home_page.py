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
        return self.opened(fixture, width, height).evaluate(DRAWN)

    def opened(self, fixture: str, width: int, height: int):
        """The page showing the fixture's frame, with no error so far."""
        page = self.browser.new_page(viewport={"width": width, "height": height})
        self.addCleanup(page.close)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.route(f"{CONSOLE_URL}/**", served)
        page.add_init_script(PAGE_STUBS)
        page.clock.set_fixed_time(NOW / 1000)  # the Python API takes seconds
        page.goto(CONSOLE_URL + "/")
        page.evaluate(SETTLE)
        page.evaluate("(view) => window.__step({ frame: view })", json.loads(encode_view(FIXTURES[fixture]())))
        page.evaluate(SETTLE)
        self.assertEqual(errors, [])
        page.on("pageerror", lambda err: self.fail(str(err)))
        return page


# The decision part of the left column: the cards drawn, their writing space and the Up next list, by what is visible.
DECISIONS = """() => {
  const shown = (node) => node.checkVisibility({checkOpacity: true, checkVisibilityCSS: true});
  const all = (selector) => Array.from(document.querySelectorAll(selector)).filter(shown);
  const text = (nodes) => nodes.map((node) => node.textContent.trim().replace(/\\s+/g, " "));
  const view = all("#home-next .home-view-all");
  const last = all("#home-next .home-next-title").pop();
  return {
    focal: all("#home-left .home-focal").map((node) => node.dataset.key),
    cards: all("#home-left .card, #home-left li.row").filter((node) => node.closest(".home-focal") === null).length,
    forms: all("#home-left .abox").length,
    writing: all("#home-left .home-focal textarea").length,
    nextForms: all("#home-next .abox, #home-next textarea, #home-next input, #home-next .opt").length,
    heading: text(all("#home-next .home-next-head")),
    titles: text(all("#home-next .home-next-title")),
    viewAll: text(view),
    viewAfterTitles: view.length === 1 && (last === undefined || !!(last.compareDocumentPosition(view[0]) & Node.DOCUMENT_POSITION_FOLLOWING)),
  };
}"""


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


def headline_of(view: dict, key: str) -> str:
    (found,) = [item.get("headline") or item["title"] for item in view["inbox"]["open"] if item["key"] == key]  # a brief has a title only
    return found


class HomeDecisionsTest(HomeCase):
    def test_four_decisions_expand_exactly_one_form_and_list_three_titles_then_view_all(self):
        for fixture, width, height in (("home-one", 1440, 900), ("home-reviewed", 1440, 900), ("home-every-kind", 1440, 900),
                                       ("home-reviewed", 390, 844)):
            with self.subTest(fixture=fixture, width=width):
                view = FIXTURES[fixture]()
                order = view["home"]["decisions"]["order"]
                page = self.opened(fixture, width, height)
                drawn = page.evaluate(DECISIONS)
                # Exactly one card is expanded, and it is the first of the published order, which is not the first card
                # the view lists nor the first kind the desk would draw.
                self.assertEqual(drawn["focal"], [order[0]])
                self.assertEqual((drawn["cards"], drawn["forms"] <= 1), (0, True))
                if fixture == "home-every-kind":
                    self.assertNotEqual(order[0], view["inbox"]["open"][0]["key"])
                    self.assertEqual(len(order), len(view["inbox"]["open"]))
                # The writing space is closed until Something else is chosen.
                self.assertEqual(drawn["writing"], 0)
                self.assertEqual(drawn["nextForms"], 0)
                queued = order[1:]
                if not queued:
                    self.assertEqual((drawn["heading"], drawn["titles"], drawn["viewAll"]), ([], [], []))
                    page.get_by_role("button", name="Something else").click()  # a question's writing space opens from it
                    self.assertEqual(page.evaluate(DECISIONS)["writing"], 1)
                    continue
                self.assertEqual(drawn["heading"], ["Up next"])
                self.assertEqual(drawn["titles"], [headline_of(view, key) for key in queued[:3]])
                self.assertEqual((drawn["viewAll"], drawn["viewAfterTitles"]), (["View all"], True))
                page.click("#home-next .home-view-all")
                every = page.evaluate(DECISIONS)
                self.assertEqual(every["titles"], [headline_of(view, key) for key in queued])
                self.assertEqual((every["nextForms"], every["focal"]), (0, [order[0]]))


if __name__ == "__main__":
    unittest.main()
