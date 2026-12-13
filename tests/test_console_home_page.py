"""Home's page in Chromium (issue 2801): `page.html` with its layout meta set to home, served from a route-fulfilled
`http://console.test/` over the fixture views of `console_home_fixtures`.

Run: just test-files tests/test_console_home_page.py
"""
import json
import re
import unittest

from agent_tools.console.view import encode_view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .console_browser import LAUNCH_ARGS, chromium_or_skip
from .console_home_fixtures import (
    FIXTURES, NOW, held_checks, home_caught_up, home_page_text, home_stuck, purchase_question, repeated_look,
    reviewed_workload, with_cards)
from .test_console_controls import CONSOLE_URL, PAGE_STUBS, SETTLE
from .test_console_page import question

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
        route.fulfill(status=200, content_type="text/html", body=home_page_text())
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

    def draw_view(self, view: dict, width: int, height: int) -> dict:
        """Load Home at `width` x `height` over `view` and read what is drawn."""
        return self.opened_view(view, width, height).evaluate(DRAWN)

    def opened(self, fixture: str, width: int, height: int):
        """The page showing the fixture's frame, with no error so far."""
        view = FIXTURES[fixture]()
        return self.opened_view(view, width, height)

    def opened_view(self, view: dict, width: int, height: int):
        """The page showing `view` as its first frame, with no error so far."""
        page = self.browser.new_page(viewport={"width": width, "height": height})
        self.addCleanup(page.close)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.route(f"{CONSOLE_URL}/**", served)
        page.add_init_script(PAGE_STUBS)
        page.clock.set_fixed_time(NOW / 1000)  # the Python API takes seconds
        page.goto(CONSOLE_URL + "/")
        page.evaluate(SETTLE)
        page.evaluate("(view) => window.__step({ frame: view })", json.loads(encode_view(view)))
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

    def test_a_sprint_waiting_on_someone_else_leaves_home_caught_up_with_no_second_line(self):
        view = home_caught_up()
        first = view["home"]["projects"]["active"][0]
        first.update(state="waiting_for_someone_else", text="1 waiting for someone else", counts={"waiting_for_someone_else": 1})
        self.assertEqual(view["home"]["decisions"]["order"], [])  # no card is addressed to the owner
        for width, height in WIDTHS:
            with self.subTest(width=width):
                drawn = self.draw_view(view, width, height)
                self.assertEqual(drawn["lines"], ["You're caught up."])
                self.assertIn(f"{first['name']} 1 waiting for someone else", [row["text"] for row in drawn["rows"]])


def headline_of(view: dict, key: str) -> str:
    (found,) = [item.get("headline") or item["title"] for item in view["inbox"]["open"] if item["key"] == key]  # a brief has a title only
    return re.sub(r"\s+at\s+[0-9a-f]{7,40}\b", "", found)  # Home leaves the commit a sentence names out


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
                if width == 390:  # a phone draws the queue as one line, whose opening draws the titles (HomePhoneTest)
                    self.assertEqual((drawn["heading"], drawn["titles"]), ([], []))
                    page.click("#home-next .home-queue-line")
                    drawn = page.evaluate(DECISIONS)
                self.assertEqual(drawn["heading"], ["Up next"])
                self.assertEqual(drawn["titles"], [headline_of(view, key) for key in queued[:3]])
                self.assertEqual((drawn["viewAll"], drawn["viewAfterTitles"]), (["View all"], True))
                page.click("#home-next .home-view-all")
                every = page.evaluate(DECISIONS)
                self.assertEqual(every["titles"], [headline_of(view, key) for key in queued])
                self.assertEqual((every["nextForms"], every["focal"]), (0, [order[0]]))


# The focal card's writing space with its caret, the focal card's key and the Up next titles, as drawn.
FIELD = """() => {
  const area = document.querySelector("#home-left .home-focal textarea.words-text");
  return area === null ? null : {value: area.value, start: area.selectionStart, end: area.selectionEnd,
                                 focused: document.activeElement === area, hidden: area.hidden};
}"""
FOCAL = "() => Array.from(document.querySelectorAll('#home-left .home-focal')).map((node) => node.dataset.key)"
TITLES = "() => Array.from(document.querySelectorAll('#home-next .home-next-title')).map((node) => node.textContent.trim())"


def later_frame(view: dict, order: list, answered: str | None = None) -> dict:
    """`view` as a later frame: its cards in the published `order`, without the `answered` card."""
    cards = [item for item in view["inbox"]["open"] if item["key"] != answered]
    return json.loads(encode_view({**view, "inbox": {**view["inbox"], "open": cards},
                                   "home": {**view["home"], "decisions": {"order": order, "count": len(order)}}}))


class HomeDraftTest(HomeCase):
    def test_a_selection_and_a_half_written_answer_survive_a_new_frame_and_an_answer_advances(self):
        third = question(0, "Which store keeps the checkpoints?", ["sqlite", "files"], "files",
                         key="question/hhhhhhhhhhhhhhhh/70/0", project_id="p01", sprint_id="h" * 16,
                         title="Make the importer resumable", issue=70, waiting_since="2026-11-12T08:00:00+00:00")
        view = with_cards(reviewed_workload(), [purchase_question(), repeated_look(), third])
        first, second, chosen = view["home"]["decisions"]["order"]
        self.assertEqual(chosen, third["key"])
        headline = {item["key"]: item["headline"] for item in view["inbox"]["open"]}
        page = self.opened_view(view, 1440, 900)
        self.assertEqual(page.evaluate(FOCAL), [first])
        page.get_by_role("button", name=headline[chosen]).click()  # the second title of Up next
        self.assertEqual(page.evaluate(FOCAL), [chosen])
        page.get_by_role("button", name="Something else").click()
        page.fill("#home-left .home-focal textarea.words-text", "half written")
        page.evaluate("() => document.querySelector('#home-left .home-focal textarea.words-text').setSelectionRange(4, 9)")

        # A frame that puts the second card first: the card being read stays, with its words and its caret.
        page.evaluate("(view) => window.__step({ frame: view })", later_frame(view, [second, first, chosen]))
        page.evaluate(SETTLE)
        self.assertEqual(page.evaluate(FOCAL), [chosen])
        self.assertEqual(page.evaluate(FIELD), {"value": "half written", "start": 4, "end": 9, "focused": True, "hidden": False})
        self.assertEqual(page.evaluate(TITLES), [headline[second], headline[first]])

        # Answering it clears the selection: the first of the order takes the focal place, before and after the console's frame.
        page.click("#home-left .home-focal .send")
        page.clock.install(time=NOW / 1000)
        page.clock.run_for(6000)  # the undo window, then the answer is sent
        self.assertEqual(page.evaluate(FOCAL), [second])
        page.evaluate("(view) => window.__step({ frame: view })", later_frame(view, [second, first], answered=chosen))
        self.assertEqual(page.evaluate(FOCAL), [second])
        self.assertEqual(page.evaluate(TITLES), [headline[first]])


STUCK = "nix-config may be stuck: nothing it reads has moved, so its work will not go on until someone looks."
# The line of text above the focal card, by where it is drawn.
ABOVE = """() => {
  const line = document.querySelector("#home-lines .home-line");
  const card = document.querySelector("#home-left .home-focal");
  return {line: line === null ? null : line.textContent.trim(), above: line !== null && card !== null
          && line.getBoundingClientRect().bottom <= card.getBoundingClientRect().top};
}"""


class HomeExceptionTest(HomeCase):
    def test_a_stuck_project_is_named_in_one_sentence_apart_from_a_paused_and_an_unconfirmed_one(self):
        for width, height in WIDTHS:
            with self.subTest(width=width):
                drawn = self.draw("home-stuck", width, height)
                # Caught up with no card: the stuck project's one sentence stands where the reassuring second line stood.
                self.assertEqual(drawn["lines"], ["You're caught up.", STUCK])
                self.assertNotIn("on track", " ".join(drawn["lines"]))
                # A paused project reads Paused alone, an unconfirmed one Unable to confirm, and neither is a stuck sentence.
                self.assertCountEqual([row["text"] for row in drawn["rows"]], [
                    "nix-config 1 may be stuck", "jarbird Paused", "nodo Unable to confirm"])
        # With a card to answer, the sentence is the line above it.
        page = self.opened_view(with_cards(home_stuck(), [purchase_question()]), 1440, 900)
        self.assertEqual(page.evaluate(ABOVE), {"line": STUCK, "above": True})
        self.assertEqual(page.evaluate(DRAWN)["lines"], [STUCK])


# The phone's pieces by where they sit, and every drawn control that is fixed or absolute.
PHONE = """() => {
  const shown = (node) => node.checkVisibility({checkOpacity: true, checkVisibilityCSS: true});
  const first = (selector) => Array.from(document.querySelectorAll(selector)).find(shown);
  const box = (node) => node === undefined ? null : {top: node.getBoundingClientRect().top, bottom: node.getBoundingClientRect().bottom};
  const control = "button, a, input, select, textarea, summary, [role=button]";
  const positioned = Array.from(document.body.querySelectorAll("*")).filter((node) => shown(node)
    && ["fixed", "absolute"].includes(getComputedStyle(node).position)
    && (node.matches(control) || node.querySelector(control) !== null)).map((node) => node.id || node.className || node.tagName);
  const doc = document.documentElement;
  return {
    header: box(first("header.top")), exception: box(first("#home-lines .home-line")), card: box(first("#home-left .home-focal")),
    queue: Array.from(document.querySelectorAll("#home-next .home-queue-line")).filter(shown).map((node) => ({
      text: node.textContent.trim(), ...box(node)})),
    titles: Array.from(document.querySelectorAll("#home-next .home-next-title")).filter(shown).map(box),
    row: box(first("#home-rows .home-row")), positioned, wide: doc.scrollWidth > doc.clientWidth, body: document.body.scrollWidth > doc.clientWidth,
  };
}"""


class HomePhoneTest(HomeCase):
    def test_the_phone_draws_header_exception_decision_one_queue_line_and_rows_with_no_overlay_or_sideways_scroll(self):
        stuck_four = with_cards(home_stuck(), [*held_checks(), repeated_look(), purchase_question()])
        for label, view, exception in (("reviewed", FIXTURES["home-reviewed"](), False), ("stuck", stuck_four, True)):
            with self.subTest(label):
                page = self.opened_view(view, 390, 844)
                drawn = page.evaluate(PHONE)
                order = [drawn["header"], drawn["exception"] if exception else None, drawn["card"],
                         drawn["queue"][0] if drawn["queue"] else None, drawn["row"]]
                self.assertEqual([p is None for p in order], [False, not exception, False, False, False])
                placed = [p for p in order if p is not None]
                for above, below in zip(placed, placed[1:]):
                    self.assertLessEqual(above["bottom"], below["top"])
                if not exception:
                    self.assertIsNone(drawn["exception"])
                # The rest of the queue is one line, and its titles are not drawn until it is opened.
                self.assertEqual([line["text"] for line in drawn["queue"]], ["3 more decisions"])
                self.assertEqual(drawn["titles"], [])
                self.assertEqual((drawn["positioned"], drawn["wide"], drawn["body"]), ([], False, False))
                page.click("#home-next .home-queue-line")
                opened = page.evaluate(PHONE)
                self.assertEqual(len(opened["titles"]), 3)
                self.assertEqual(len(opened["queue"]), 1)
                self.assertLessEqual(opened["queue"][0]["bottom"], opened["titles"][0]["top"])  # opened in place, below the line
                self.assertLessEqual(opened["titles"][-1]["bottom"], opened["row"]["top"])
                page.click("#home-next .home-queue-line")
                self.assertEqual(page.evaluate(PHONE)["titles"], [])
                # Ask opens in the page's flow, with nothing fixed or absolute, whatever the card did before.
                page.click("#home-ask")
                asked = page.evaluate(PHONE)
                self.assertTrue(page.evaluate("() => document.getElementById('chat').hasAttribute('data-open')"))
                self.assertEqual((asked["positioned"], asked["wide"], asked["body"]), ([], False, False))
                self.assertEqual(page.evaluate("() => getComputedStyle(document.getElementById('chat')).position"), "static")
                page.click("#home-goal")
                goal = page.evaluate(PHONE)
                self.assertEqual((goal["positioned"], goal["wide"], goal["body"]), ([], False, False))


# The words drawn inside the first viewport (a figure and a picture left out), the drawn elements of what Home does not draw, and
# every drawn control that is fixed or absolute.
FIRST_SCREEN = """() => {
  const shown = (node) => node.checkVisibility({checkOpacity: true, checkVisibilityCSS: true});
  const words = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
    const parent = node.parentElement;
    if (node.textContent.trim() === "" || parent.closest("script, style, template, img, figure") !== null || !shown(parent)) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    const rects = Array.from(range.getClientRects()).filter((r) => r.width > 0 && r.height > 0);
    if (rects.some((r) => r.top < window.innerHeight && r.bottom > 0)) words.push(...node.textContent.trim().split(/\\s+/));
  }
  const removed = [".timeline", ".digest", "#digest", ".notice", ".notice-post", ".new-replies", "#statement", "#promoted", "#projects",
                   "#reading", "#unmanaged", "#pool", "#chat-ask", ".chat-ask"].filter((selector) =>
    Array.from(document.querySelectorAll(selector)).some(shown));
  const control = "button, a, input, select, textarea, summary, [role=button]";
  const floating = Array.from(document.body.querySelectorAll("*")).filter((node) => shown(node)
    && ["fixed", "absolute"].includes(getComputedStyle(node).position)
    && (node.matches(control) || node.querySelector(control) !== null)).map((node) => node.id || node.className || node.tagName);
  return {words, removed, floating};
}"""
# What names the work's insides: an issue or pull request number, a hash, a run id or a session id.
INTERNAL = (re.compile(r"#\d+"), re.compile(r"\b(?:PR|pull request|issue)\s*#?\d+", re.I), re.compile(r"\b[0-9a-f]{7,40}\b"),
            re.compile(r"\b\d+-\d{8}T\d{6}Z-[0-9a-f]{4}\b"), re.compile(r"\bs(?:ession)?[-_ ]?[0-9a-f]{6,}\b", re.I))


PICK = """(title) => {
  for (const button of document.querySelectorAll("#home-next .home-next-title")) {
    if (button.textContent.trim() === title) { button.click(); return true; }
  }
  return false;
}"""


class HomeReviewedWorkloadTest(HomeCase):
    def plain(self, page, view: dict, count: bool) -> list:
        """The first screen of each card of `view` in the focal place in turn: no identifier, no element Home does not draw."""
        # A title Home draws is the console's sentence without the commit it names.
        titles = {item["key"]: re.sub(r"\s+at\s+[0-9a-f]{7,40}\b", "", item.get("headline") or item["title"])
                  for item in view["inbox"]["open"]}
        counts = []
        for key in view["home"]["decisions"]["order"]:
            with self.subTest(focal=key):
                if page.evaluate(FOCAL) != [key] and not page.evaluate(PICK, titles[key]):
                    page.click("#home-next .home-view-all")
                    self.assertTrue(page.evaluate(PICK, titles[key]), titles[key])
                self.assertEqual(page.evaluate(FOCAL), [key])
                drawn = page.evaluate(FIRST_SCREEN)
                text = " ".join(drawn["words"])
                found = [(pattern.pattern, match.group(0)) for pattern in INTERNAL for match in pattern.finditer(text)]
                self.assertEqual(found, [], text)
                self.assertEqual((drawn["removed"], drawn["floating"]), ([], []))
                counts.append(len(drawn["words"]))
                if count:
                    print(f"home-reviewed first screen at 1440x900, {key} featured: {len(drawn['words'])} words drawn, pictures excluded")
                    self.assertLess(len(drawn["words"]), 120, text)
        return counts

    def test_the_reviewed_workload_draws_no_identifier_or_removed_element_and_under_120_words_on_the_first_screen(self):
        # Each of the four decisions in the focal place in turn: whichever the owner is reading, its first screen is plain and short.
        reviewed = FIXTURES["home-reviewed"]()
        self.assertEqual(len(self.plain(self.opened_view(reviewed, 1440, 900), reviewed, True)), 4)
        # And a card of every kind the console has, whose headline or parts may name a commit.
        every = FIXTURES["home-every-kind"]()
        self.plain(self.opened_view(every, 1440, 900), every, False)


# --- the focal card's contrast and the Home controls' focus rings (issue 2801) ---------------------------------------

MIN_RATIO = 4.5
# For every drawn text of the focal card (and every drawn field): its colour, its opacity and the background layers from it up to and
# including the card's own fill. A disabled control is left out (it is exempt from contrast).
CARD_READING = """() => {
  const card = document.querySelector("#home-left .home-focal");
  const rgba = (css) => { const m = css.match(/[\\d.]+/g).map(Number); return [m[0], m[1], m[2], m.length > 3 ? m[3] : 1]; };
  const probe = document.createElement("i");
  probe.style.color = getComputedStyle(document.documentElement).getPropertyValue("--base").trim();
  document.body.appendChild(probe);
  const base = rgba(getComputedStyle(probe).color);
  probe.remove();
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
  return {base, found};
}"""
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


def over(top: tuple, below: tuple) -> tuple:
    alpha = top[3] + below[3] * (1 - top[3])
    return (*((top[i] * top[3] + below[i] * below[3] * (1 - top[3])) / alpha for i in range(3)), alpha)


def ratio(a: tuple, b: tuple) -> float:
    def luminance(colour: tuple) -> float:
        lin = [(c / 255 / 12.92) if c / 255 <= 0.04045 else ((c / 255 + 0.055) / 1.055) ** 2.4 for c in colour[:3]]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


class HomeFocalCardTest(HomeCase):
    def read_card(self, page) -> dict:
        page.get_by_text("Details", exact=True).click()  # the card's other parts are read too
        page.get_by_role("button", name="Something else").click()  # and its writing space
        return page.evaluate(CARD_READING)

    def contrast_failures(self, read: dict) -> list[str]:
        base = tuple(read["base"])
        failures = []
        for found in read["found"]:
            fill = base
            for layer in reversed(found["layers"]):
                fill = over(tuple(layer), fill)
            red, green, blue, alpha = found["colour"]
            got = ratio(over((red, green, blue, alpha * found["opacity"]), fill), fill)
            if got < MIN_RATIO:
                failures.append(f"{found['what']!r} reads {got:.2f}:1")
        return failures

    def test_the_focal_card_reads_at_4_5_and_every_control_shows_focus(self):
        page = self.opened("home-reviewed", 1440, 900)
        card = self.read_card(page)
        self.assertGreater(len(card["found"]), 5, "the card's words and controls were not read")
        self.assertEqual(self.contrast_failures(card), [], f"under {MIN_RATIO}:1")

        # Tabbing from the top of the page reaches every kind of Home control with a ring (an outline or a shadow), the menu opened by the keyboard.
        page = self.opened("home-reviewed", 1440, 900)
        reached: dict[str, list[str]] = {}
        for _ in range(60):
            page.keyboard.press("Tab")
            stop = page.evaluate(TAB_STOP, HOME_CONTROLS)
            if stop["body"]:
                break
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
