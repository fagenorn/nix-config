"""Home's page in Chromium (issue 2801): `page.html` with its layout meta set to home, served from a route-fulfilled
`http://console.test/` over the fixture views of `console_home_fixtures`.

Run: just test-files tests/test_console_home_page.py
"""
import copy
import json
import re
import struct
import unittest
import zlib

from agent_tools.console import home
from agent_tools.console.view import encode_view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .console_browser import LAUNCH_ARGS, chromium_or_skip
from .console_home_fixtures import (
    DAY, FIXTURES, LONG_QUESTION, LOOK_SPRINT, MIXED_NOW, NOW, REVIEW_ASK, REVIEW_CONTEXT_FIRST, REVIEW_DONE, REVIEW_LONG, REVIEW_LONG_UPDATE, REVIEW_PAUSED, REVIEW_SUBJECT,
    REVIEW_TITLES, REVIEW_TWO, REVIEW_TWO_UPDATE, SHORT_QUESTION, STATUS, held_checks, home_caught_up, home_page_text, home_stuck, purchase_question, repeated_look,
    reviewed_workload, with_cards, with_desk_parts, work_page_text)
from .test_console_controls import CONSOLE_URL, PAGE_STUBS, SETTLE
from .test_console_page import question
from .test_console_view import MIN, R, first_screen_view

TIER = "nightly"  # quarantined retired legacy daemon / console browser test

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
    """The pages the service serves, with the test's token: Home at `/`, `/projects` and `/project/<id>` (a query is not part of the
    route), today's page at `/work`."""
    path = (route.request.url.removeprefix(CONSOLE_URL) or "/").split("?")[0]
    if path == "/" or path == "/projects" or path.startswith("/project/"):
        route.fulfill(status=200, content_type="text/html", body=home_page_text())
    elif path == "/work":
        route.fulfill(status=200, content_type="text/html", body=work_page_text())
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

    def opened_view(self, view: dict, width: int, height: int, path: str = "/"):
        """The page loaded at `path` showing `view` as its first frame, with no error so far."""
        page = self.browser.new_page(viewport={"width": width, "height": height})
        self.addCleanup(page.close)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.route(f"{CONSOLE_URL}/**", served)
        page.add_init_script(PAGE_STUBS)
        page.clock.set_fixed_time(NOW / 1000)  # the Python API takes seconds
        page.goto(CONSOLE_URL + path)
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
                self.assertEqual(drawn["rows"], [{"text": f"{name} On track", "href": f"/project/{pid}"}
                                                 for pid, name in (("p02", "nodo"), ("p01", "jarbird"), ("p00", "nix-config"))])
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


def title_of(item: dict) -> str:
    """The text the queue draws for a decision, with the commit a sentence names left out."""
    found = item.get("headline") or item["title"]
    return re.sub(r"\s+at\s+[0-9a-f]{7,40}\b", "", found)  # a brief has a title only


def headline_of(view: dict, key: str) -> str:
    (found,) = [item for item in view["inbox"]["open"] if item["key"] == key]
    return title_of(found)


class HomeDecisionsTest(HomeCase):
    def test_the_decisions_expand_exactly_one_form_and_list_three_titles_then_view_all(self):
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
                # The queue: the other cards by their titles, then each wait that has no card, as a plain line naming its project.
                names = {p["project_id"]: p["name"] for p in view["home"]["projects"]["active"]}
                queued = [headline_of(view, key) for key in order[1:]] + [
                    f"{names[wait['project_id']]} is waiting for you. No question has been asked yet."
                    for wait in view["home"]["decisions"]["waiting"]]
                if fixture == "home-one":
                    page.get_by_role("button", name="Something else").click()  # a question's writing space opens from it
                    self.assertEqual(page.evaluate(DECISIONS)["writing"], 1)
                if width == 390:  # a phone draws the queue as one line, whose opening draws the titles (HomePhoneTest)
                    self.assertEqual((drawn["heading"], drawn["titles"]), ([], []))
                    page.click("#home-next .home-queue-line")
                    drawn = page.evaluate(DECISIONS)
                self.assertEqual(drawn["heading"], ["Up next"])
                self.assertEqual(drawn["titles"], queued[:3])
                # View all is there only for decisions the three titles leave out.
                self.assertEqual((drawn["viewAll"], drawn["viewAfterTitles"]), (["View all"], True) if len(queued) > 3 else ([], False))
                if len(queued) <= 3:
                    continue
                page.click("#home-next .home-view-all")
                every = page.evaluate(DECISIONS)
                self.assertEqual(every["titles"], queued)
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
    """`view` as a later frame: its cards in the published `order`, without the `answered` card, whose sprint then moves on, and the
    one set of decisions and the projects' counts as the console publishes them for what is left."""
    gone = [item for item in view["inbox"]["open"] if item["key"] == answered]
    cards = [item for item in view["inbox"]["open"] if item["key"] != answered]
    entries = copy.deepcopy(view["entries"])
    for entry in entries:
        for each in entry.get("projects", (entry,)):
            for sprint in each["sprints"]:
                if any(item.get("sprint_id") == sprint["sprint_id"] for item in gone):
                    sprint.update(state="on_track", state_text="on track", turn="moving", turn_text="moving on its own")
    decisions = {**home.decision_order(cards, entries), "order": order}
    return json.loads(encode_view({**view, "entries": entries, "inbox": {**view["inbox"], "open": cards},
                                   "home": {"projects": home.projects(entries, ()), "decisions": decisions}}))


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


STUCK = "nix-config may be stuck. Work has stopped progressing."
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
                # No card, but a project that may be stuck: Home does not read caught up, and the project's one sentence stands alone.
                self.assertEqual(drawn["lines"], [STUCK])
                self.assertNotIn("on track", " ".join(drawn["lines"]))
                # A paused project reads Paused alone, an unconfirmed one Unable to confirm, and neither is a stuck sentence.
                self.assertCountEqual([row["text"] for row in drawn["rows"]], [
                    "nix-config May be stuck", "jarbird Paused", "nodo Unable to confirm"])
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
        stuck_two = with_cards(home_stuck(), [repeated_look(), purchase_question()])
        for label, view, exception in (("reviewed", FIXTURES["home-reviewed"](), False), ("stuck", stuck_two, True)):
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
                self.assertEqual([line["text"] for line in drawn["queue"]], ["1 more decision"])
                self.assertEqual(drawn["titles"], [])
                self.assertEqual((drawn["positioned"], drawn["wide"], drawn["body"]), ([], False, False))
                page.click("#home-next .home-queue-line")
                opened = page.evaluate(PHONE)
                self.assertEqual(len(opened["titles"]), 1)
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
            re.compile(r"\b\d+-\d{8}T\d{6}Z-[0-9a-f]{4}\b"), re.compile(r"\bp\d{2}\b"),
            re.compile(r"\bs(?:ession)?[-_ ]?[0-9a-f]{6,}\b", re.I))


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
        titles = {item["key"]: title_of(item) for item in view["inbox"]["open"]}
        counts = []
        for key in view["home"]["decisions"]["order"]:
            with self.subTest(focal=key):
                if page.evaluate(FOCAL) != [key] and not page.evaluate(PICK, titles[key]):
                    page.click("#home-next .home-view-all")  # the title is among the ones the first three leave out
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
        # Each of the two decisions in the focal place in turn: whichever the owner is reading, its first screen is plain and short.
        reviewed = FIXTURES["home-reviewed"]()
        self.assertEqual(len(self.plain(self.opened_view(reviewed, 1440, 900), reviewed, True)), 2)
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
        if page.get_by_text("Details", exact=True).count() > 0:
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
        # The purchase question has nothing behind a Details, so that control is reached on a brief's card, below.
        self.assertEqual(sorted(reached), sorted(set(HOME_CONTROLS) - {"Details"}), f"tabbing reached {sorted(reached)}")

    def test_a_cards_details_is_a_text_disclosure_that_shows_focus(self):
        view = FIXTURES["home-every-kind"]()
        (brief,) = [item for item in view["inbox"]["open"] if item["reason"] == "brief"]
        page = self.opened_view(view, 1440, 900)
        page.click("#home-next .home-view-all")
        self.assertTrue(page.evaluate(PICK, title_of(brief)))
        summary = page.locator("#home-left .home-details > summary")
        summary.focus()
        page.keyboard.press("Shift+Tab")  # the keyboard has moved focus away and back, so the ring is the keyboard's
        page.keyboard.press("Tab")
        stop = page.evaluate(TAB_STOP, HOME_CONTROLS)
        self.assertIn("Details", stop["kinds"])
        self.assertTrue(stop["outline"] != "none" and stop["width"] != "0px" or stop["shadow"] != "none")
        self.assertEqual(page.evaluate("(node) => getComputedStyle(node).borderTopWidth", summary.element_handle()), "0px")


# --- one set of decisions, one question that stands alone, the removed words, the light and the type (issue 2801, round 1) ----------

HEADINGS = """() => {
  const shown = (node) => node.checkVisibility({checkOpacity: true, checkVisibilityCSS: true});
  const heading = (selector) => Array.from(document.querySelectorAll(selector)).filter(shown).map((node) => ({
    text: node.textContent.trim().replace(/\\s+/g, " "), top: Math.round(node.getBoundingClientRect().top)}));
  const all = document.querySelector("#home .home-all");
  return {forYou: heading("#home-for-you"), projects: heading("#home .home-right .home-head"),
          all: all === null ? null : {text: all.textContent.trim(), href: all.getAttribute("href")},
          rows: Array.from(document.querySelectorAll("#home-rows .home-row")).map((row) => row.textContent.trim().replace(/\\s+/g, " "))};
}"""


# The lines of the queue that name no card, and how many buttons each holds.
PLAIN_WAITS = """() => Array.from(document.querySelectorAll("#home-next .home-next-wait")).map((node) => ({
  buttons: node.querySelectorAll("button").length + (node.tagName === "BUTTON" ? 1 : 0), text: node.textContent.trim()}))"""


class HomeOneSetTest(HomeCase):
    def test_the_for_you_total_counts_questions_and_each_projects_row_counts_sprints_so_the_two_differ_by_design(self):
        for width, height in WIDTHS:
            with self.subTest(width=width):
                drawn = self.opened("home-reviewed", width, height).evaluate(HEADINGS)
                self.assertEqual([h["text"] for h in drawn["forYou"]], ["For you · 2"])
                waiting = sum(int(m.group(1)) for row in drawn["rows"] for m in [re.search(r"(\d+) waiting for you", row)] if m)
                self.assertEqual(waiting, 2, drawn["rows"])  # the two questions are asked of two sprints on the owner's turn: nodo's and nix-config's
                self.assertIn("nodo 1 waiting for you", drawn["rows"])

    def test_a_wait_with_no_card_is_a_queue_line_counted_in_neither_number_and_is_never_featured(self):
        # nix-config's sprint reads the owner's turn and no card is for it: "For you" counts the one card, never the wait, and nix-config's row counts its sprint.
        page = self.opened("home-one", 1440, 900)
        drawn = page.evaluate(HEADINGS)
        self.assertEqual([h["text"] for h in drawn["forYou"]], ["For you · 1"])
        self.assertEqual([row for row in drawn["rows"] if "waiting for you" in row],
                         ["nodo 1 waiting for you", "nix-config 4 on track · 1 waiting for you · 1 paused"])
        self.assertEqual(page.evaluate(TITLES), ["nix-config is waiting for you. No question has been asked yet."])
        self.assertEqual(page.evaluate(FOCAL), [FIXTURES["home-one"]()["home"]["decisions"]["order"][0]])  # the card, never the wait
        self.assertEqual(page.evaluate(PLAIN_WAITS), [{"buttons": 0, "text": "nix-config is waiting for you. No question has been asked yet."}])

    def test_with_nothing_to_answer_but_waits_with_no_card_home_counts_nothing_is_not_caught_up_and_features_nothing(self):
        view = with_cards(reviewed_workload(), [])
        page = self.opened_view(view, 1440, 900)
        drawn = page.evaluate(HEADINGS)
        self.assertEqual(drawn["forYou"], [])  # no total is shown: nothing is a question to answer
        self.assertEqual(page.evaluate(FOCAL), [])
        self.assertEqual(page.evaluate(DRAWN)["lines"], [])  # neither "You're caught up." nor the second line
        self.assertEqual(sorted(page.evaluate(TITLES)), ["nix-config is waiting for you. No question has been asked yet.",
                                                         "nodo is waiting for you. No question has been asked yet."])
        self.assertEqual([row for row in drawn["rows"] if "waiting for you" in row],
                         ["nodo 1 waiting for you", "nix-config 4 on track · 1 waiting for you · 1 paused"])  # rows count sprints, not questions

    def test_an_answered_card_leaves_the_total_at_once_and_its_projects_row_changes_only_with_the_next_frame(self):
        view = FIXTURES["home-one"]()
        page = self.opened_view(view, 1440, 900)
        page.click("#home-left .home-focal .opt")  # the renewal opens unchosen: the owner picks "Renew for $48"
        page.click("#home-left .home-focal .send")
        page.clock.install(time=NOW / 1000)
        page.clock.run_for(6000)  # the undo window, then the answer is sent; the console's next frame has not come
        drawn = page.evaluate(HEADINGS)
        self.assertEqual([h["text"] for h in drawn["forYou"]], [])  # the card was the one question; the wait of nix-config stays a queue line, uncounted
        self.assertEqual([row for row in drawn["rows"] if "waiting for you" in row],
                         ["nodo 1 waiting for you", "nix-config 4 on track · 1 waiting for you · 1 paused"])  # no frame has come: rows are as drawn
        self.assertNotIn("nodo On track", drawn["rows"])

    def test_a_frame_that_no_longer_holds_a_decision_clears_that_projects_wait_and_the_total(self):
        view = FIXTURES["home-reviewed"]()
        first, *rest = view["home"]["decisions"]["order"]  # nodo's purchase question
        page = self.opened_view(view, 1440, 900)
        page.evaluate("(view) => window.__step({ frame: view })", later_frame(view, rest, answered=first))
        page.evaluate(SETTLE)
        drawn = page.evaluate(HEADINGS)
        self.assertEqual([h["text"] for h in drawn["forYou"]], ["For you · 1"])
        self.assertIn("nodo On track", drawn["rows"])


class HomeSectionsTest(HomeCase):
    def test_the_two_headings_are_aligned_and_all_opens_every_project(self):
        for fixture in ("home-reviewed", "home-one"):
            with self.subTest(fixture):
                drawn = self.opened(fixture, 1440, 900).evaluate(HEADINGS)
                (for_you,), (projects,) = drawn["forYou"], drawn["projects"]
                self.assertEqual((projects["text"], drawn["all"]), ("Projects", {"text": "All ›", "href": "/projects"}))
                self.assertEqual(for_you["top"], projects["top"])
                self.assertFalse([row for row in drawn["rows"] if row.startswith("All ")], drawn["rows"])  # no row for the inactive ones

    def test_the_headings_stay_aligned_when_an_exception_stands_above_the_decision(self):
        view = with_cards(home_stuck(), [purchase_question()])
        drawn = self.opened_view(view, 1440, 900).evaluate(HEADINGS)
        (for_you,), (projects,) = drawn["forYou"], drawn["projects"]
        self.assertEqual(for_you["top"], projects["top"])


# The focal card's own words, as drawn: what is there, in what order, and how it is set.
CARD = """() => {
  const shown = (node) => node.checkVisibility({checkOpacity: true, checkVisibilityCSS: true});
  const card = document.querySelector("#home-left .home-focal");
  const first = (selector) => Array.from(card.querySelectorAll(selector)).find(shown);
  const box = (node) => node === undefined ? null : node.getBoundingClientRect();
  const style = (node, ...names) => node === undefined ? null : names.map((name) => getComputedStyle(node)[name]);
  const rec = first(".opt .rec");
  return {
    head: Array.from((first(".head") || {children: []}).children).map((node) => node.textContent.trim()),
    q: (first(".q") || {textContent: ""}).textContent.trim(),
    qStyle: style(first(".q"), "fontSize", "lineHeight", "fontWeight", "color"),
    context: (first(".context") || {textContent: ""}).textContent.trim(),
    contextStyle: style(first(".context"), "fontSize", "lineHeight"),
    contextAboveOptions: box(first(".context")) !== null && box(first(".context")).bottom <= box(first(".opt")).top,
    removed: ["svg.ic", ".kind", ".sprint-title", ".held.blocks"].filter((selector) => first(selector) !== undefined),
    recStyle: style(rec, "borderTopWidth", "backgroundColor"),
    keyStyle: style(first(".opt kbd"), "backgroundColor", "borderTopWidth"),
    optionRadius: style(first(".opt"), "borderTopLeftRadius"),
    send: style(first(".send"), "minHeight", "backgroundColor"),
    elseRow: (() => { const e = first(".home-else"), s = first(".send"); return e && s ? Math.abs((box(e).top + box(e).bottom) - (box(s).top + box(s).bottom)) / 2 : null; })(),
    card: style(card, "borderTopLeftRadius", "backdropFilter", "paddingTop", "borderTopColor", "borderLeftColor", "borderBottomColor",
                "borderRightColor"),
    cardImage: getComputedStyle(card).backgroundImage,
    page: getComputedStyle(document.documentElement).backgroundImage,
    pageColor: getComputedStyle(document.documentElement).backgroundColor,
    separators: Array.from(document.querySelectorAll("#home-next .home-next-title")).filter(shown).map(
      (node) => getComputedStyle(node).borderTopLeftRadius),
    cardTop: Math.round(card.getBoundingClientRect().top),
    headingBottom: Math.round(document.getElementById("home-for-you").getBoundingClientRect().bottom),
  };
}"""


# The featured card's options and which of them is picked, and the requests the page has sent since `RECORD` ran.
OPTIONS = """() => ({
  options: Array.from(document.querySelectorAll("#home-left .home-focal .opt")).map((node) => ({
    text: node.querySelector(".ot").textContent.trim(), picked: node.classList.contains("picked") || node.getAttribute("aria-pressed") === "true",
    recommended: node.querySelector(".rec") !== null})),
  focal: Array.from(document.querySelectorAll("#home-left .home-focal")).map((node) => node.dataset.key),
  asked: window.__asked})"""
RECORD_CALLS = """() => { window.__calls = []; const real = window.fetch; window.fetch = (url, options, ...rest) => { window.__calls.push([(options && options.method) || "GET", String(url)]); return real(url, options, ...rest); }; }"""
RECORD = """() => { window.__asked = []; const real = window.fetch; window.fetch = (url, ...rest) => { window.__asked.push(String(url)); return real(url, ...rest); }; }"""


class HomeRenewalTest(HomeCase):
    """The stand-in renewal is consequential: it opens with nothing chosen, and only the owner's own pick approves it (issue 2837)."""

    def test_the_untouched_renewal_is_approved_neither_by_send_answer_nor_by_enter(self):
        view = FIXTURES["home-one"]()
        page = self.opened_view(view, 1440, 900)
        page.evaluate(RECORD)
        key = view["home"]["decisions"]["order"][0]
        opened = page.evaluate(OPTIONS)
        self.assertEqual(opened["focal"], [key])
        self.assertEqual([(o["text"], o["picked"], o["recommended"]) for o in opened["options"]],
                         [("Renew for $48", False, True), ("Not this month", False, False)])  # the badge stays, the pick does not
        page.click("#home-left .home-focal .send", force=True)
        page.keyboard.press("Enter")
        page.clock.install(time=NOW / 1000)
        page.clock.run_for(6000)  # past the undo window, when an answer would be sent
        after = page.evaluate(OPTIONS)
        self.assertEqual([url for url in after["asked"] if "answer" in url], [])  # a renewal question posts to /api/round-answer, any answer endpoint would show
        self.assertEqual(after["focal"], [key])  # the card stays featured


# The featured card's question line and the paragraph right after it, and every paragraph of the card that says the whole question.
HEADING = """() => {
  const card = document.querySelector("#home-left .home-focal");
  const q = card.querySelector(".q");
  const next = q.nextElementSibling;
  return {q: q.textContent.trim(), next: next === null ? null : {tag: next.tagName, classes: Array.from(next.classList), text: next.textContent.trim()},
          contexts: Array.from(card.querySelectorAll(".context")).map((node) => node.textContent.trim()),
          folded: Array.from(card.querySelectorAll(".home-details .context, .home-details .q")).length};
}"""


class HomeLongQuestionTest(HomeCase):
    """A long question is a short heading over its whole text (issue 2837); a short one is drawn as it was."""

    def test_a_200_character_question_is_a_heading_of_at_most_90_with_its_whole_text_in_the_body_and_a_60_character_one_is_unchanged(self):
        self.assertEqual((len(LONG_QUESTION), len(SHORT_QUESTION)), (200, 60))
        for width, height in WIDTHS:
            with self.subTest(width=width):
                long = self.opened("home-long-question", width, height).evaluate(HEADING)
                self.assertLessEqual(len(long["q"]), 90)
                self.assertTrue(long["q"].endswith("\u2026"), long["q"])  # a first sentence over 90 characters is cut at a word
                self.assertTrue(LONG_QUESTION.startswith(long["q"][:-1].rstrip()))
                self.assertEqual((long["next"]["tag"], long["next"]["classes"], long["next"]["text"]), ("P", ["context"], LONG_QUESTION))
                self.assertEqual((long["contexts"], long["folded"]), ([LONG_QUESTION], 0))  # shown, not folded into Details
                short = self.opened("home-short-question", width, height).evaluate(HEADING)
                self.assertEqual(short["q"], SHORT_QUESTION)
                self.assertEqual(short["contexts"], [])  # no paragraph is added
                self.assertTrue(short["next"] is None or short["next"]["text"] != SHORT_QUESTION)


class HomeCardTest(HomeCase):
    def test_the_featured_question_says_what_is_bought_and_what_deferring_does_above_the_choices(self):
        for width, height in WIDTHS:
            with self.subTest(width=width):
                drawn = self.opened("home-reviewed", width, height).evaluate(CARD)
                self.assertEqual(drawn["head"], ["nodo", "·", "waiting 5 h"])  # the project's name and its wait on one line, no id
                self.assertEqual(drawn["q"], "Renew nodo.example for $48 a year?")
                self.assertIn("If you choose Not this month, nodo.example stops loading that day", drawn["context"])
                self.assertTrue(drawn["contextAboveOptions"])
                self.assertEqual(drawn["removed"], [])  # no branching icon, Question label, sprint title or Blocks line

    def test_the_card_is_set_in_the_type_and_the_controls_of_the_look(self):
        for (width, height), q, radius in zip(WIDTHS, (("26px", "34px"), ("22px", "29px")), ("22px", "18px")):
            with self.subTest(width=width):
                drawn = self.opened("home-reviewed", width, height).evaluate(CARD)
                self.assertEqual(drawn["qStyle"], [q[0], q[1], "600", "rgb(233, 237, 255)"])
                self.assertEqual(drawn["contextStyle"], ["16px", "25px"])
                self.assertEqual(drawn["card"][0], radius)
                self.assertEqual(drawn["card"][2], "28px" if width == 1440 else "18px")
                self.assertEqual(drawn["recStyle"][0], "0px")  # the recommendation is a word, not a capsule
                self.assertEqual(drawn["optionRadius"], ["12px"])
                self.assertNotEqual(drawn["keyStyle"][0], "rgba(0, 0, 0, 0)")  # a filled number key
                self.assertEqual(drawn["send"][0], "44px")
                self.assertLess(drawn["elseRow"], 4)  # the other answer and Send answer stand on one line

    def test_the_page_has_light_in_it_and_the_card_is_one_pane_of_smoked_glass(self):
        drawn = self.opened("home-reviewed", 1440, 900).evaluate(CARD)
        self.assertEqual(drawn["page"].count("radial-gradient"), 3, drawn["page"])
        for colour in ("rgb(70, 69, 120)", "rgb(36, 72, 84)", "rgb(73, 54, 78)"):
            self.assertIn(colour, drawn["page"])
        self.assertEqual(drawn["pageColor"], "rgb(30, 32, 48)")
        self.assertIn("blur(26px)", drawn["card"][1])
        self.assertIn("saturate(1.25)", drawn["card"][1])
        self.assertIn("linear-gradient", drawn["cardImage"])
        # The rim is lighter on top (29%) than at the left (22%) and elsewhere (15%).
        alphas = [float(re.findall(r"[\d.]+", colour)[3]) for colour in (drawn["card"][3], drawn["card"][4], drawn["card"][5], drawn["card"][6])]
        self.assertEqual(alphas, [0.29, 0.22, 0.15, 0.15])
        # Section and card spacing: 12px under the heading, 24px between the card and Up next.
        self.assertEqual(drawn["cardTop"] - drawn["headingBottom"], 12)

    def test_up_next_separators_are_straight_hairlines(self):
        self.assertEqual(set(self.opened("home-reviewed", 1440, 900).evaluate(CARD)["separators"]), {"0px"})


# The text of the focal card with its rect and colour, for the rendered contrast check below.
TEXT_RECTS = """() => {
  const card = document.querySelector("#home-left .home-focal");
  const shown = (n) => n.checkVisibility({checkOpacity: true, checkVisibilityCSS: true});
  const found = [];
  const walker = document.createTreeWalker(card, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
    const el = node.parentElement;
    if (node.textContent.trim() === "" || !shown(el) || el.closest(":disabled, [aria-disabled='true']") !== null) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    const r = range.getBoundingClientRect();
    let opacity = 1;
    for (let n = el; n !== null; n = n.parentElement) opacity *= parseFloat(getComputedStyle(n).opacity);
    found.push({what: node.textContent.trim().slice(0, 30), colour: getComputedStyle(el).color.match(/[\\d.]+/g).map(Number), opacity,
                x: Math.floor(r.left), y: Math.floor(r.top), w: Math.ceil(r.width), h: Math.ceil(r.height)});
  }
  return found;
}"""


def png_rows(data: bytes) -> list[bytes]:
    """The rows of an 8-bit RGB or RGBA PNG, unfiltered (the screenshot Chromium writes: no interlace, no palette)."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, parts = 8, []
    width = height = depth = kind = 0
    while pos < len(data):
        size, name = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + size]
        pos += 12 + size
        if name == b"IHDR":
            width, height, depth, kind = struct.unpack(">IIBB", body[:10])
        elif name == b"IDAT":
            parts.append(body)
    assert depth == 8 and kind in (2, 6)
    step = 3 if kind == 2 else 4
    raw, stride = zlib.decompress(b"".join(parts)), width * step
    rows: list[bytes] = []
    for y in range(height):
        line = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        mode, prior = raw[y * (stride + 1)], rows[-1] if rows else bytes(stride)
        for x in range(stride):
            left = line[x - step] if x >= step else 0
            up, corner = prior[x], prior[x - step] if x >= step else 0
            if mode == 1:
                line[x] = (line[x] + left) & 255
            elif mode == 2:
                line[x] = (line[x] + up) & 255
            elif mode == 3:
                line[x] = (line[x] + (left + up) // 2) & 255
            elif mode == 4:
                est = left + up - corner
                near = min((abs(est - left), left), (abs(est - up), up), (abs(est - corner), corner))[1]
                line[x] = (line[x] + near) & 255
        rows.append(bytes(line))
    return [row if step == 4 else b"".join(row[i:i + 3] + b"\xff" for i in range(0, len(row), 3)) for row in rows]


class HomeRenderedContrastTest(HomeCase):
    def test_every_text_of_the_card_reads_at_4_5_over_the_lightest_pixel_the_glass_leaves_behind_it(self):
        for width, height in WIDTHS:
            with self.subTest(width=width):
                page = self.opened("home-reviewed", width, height)
                page.get_by_role("button", name="Something else").click()
                texts = page.evaluate(TEXT_RECTS)
                self.assertGreater(len(texts), 5)
                # The card drawn with its text made clear: what is left is the glass over the light, and each control's own fill.
                page.add_style_tag(content="#home-left .home-focal * { color: transparent !important; -webkit-text-fill-color: transparent !important; }")
                rows = png_rows(page.screenshot())
                failures = []
                for text in texts:
                    lightest = None
                    for y in range(max(0, text["y"]), min(len(rows), text["y"] + text["h"])):
                        for x in range(max(0, text["x"]), min(len(rows[y]) // 4, text["x"] + text["w"])):
                            pixel = tuple(float(c) for c in rows[y][x * 4:x * 4 + 3]) + (1.0,)
                            lightest = pixel if lightest is None or sum(pixel) > sum(lightest) else lightest
                    red, green, blue, alpha = text["colour"] if len(text["colour"]) == 4 else [*text["colour"], 1]
                    got = ratio(over((red, green, blue, alpha * text["opacity"]), lightest), lightest)
                    if got < MIN_RATIO:
                        failures.append(f"{text['what']!r} reads {got:.2f}:1")
                self.assertEqual(failures, [])


if __name__ == "__main__":
    unittest.main()


# --- a project's view (issue 2844, ADR-console-147) ---------------------------------------------------------------------

# The project view's sections as drawn: each heading and the rows under it (a folded section's rows are read though not drawn).
SECTIONS = """() => {
  const shown = (node) => node.checkVisibility({checkOpacity: true, checkVisibilityCSS: true});
  const flat = (node) => node.textContent.trim().replace(/\\s+/g, " ");
  return {
    view: document.getElementById("project-view") !== null && shown(document.getElementById("project-view")),
    home: shown(document.getElementById("home")),
    name: Array.from(document.querySelectorAll("#project-view .project-name")).filter(shown).map(flat),
    back: Array.from(document.querySelectorAll("#project-view .project-back")).filter(shown).map(flat),
    sections: Array.from(document.querySelectorAll("#project-view .project-section")).filter(shown).map((section) => ({
      heading: flat(section.querySelector(".project-head")),
      rows: Array.from(section.querySelectorAll(".home-row")).map((row) => Array.from(row.closest("li").children).map(flat).join(" ").replace(/ \u203a/g, ""))})),  // a row's own chevron is read by the navigation test
  };
}"""
# What only today's page draws: the lane, its legend and the per-row report fold.
DESK_ONLY = """() => {
  const shown = (node) => node.checkVisibility({checkOpacity: true, checkVisibilityCSS: true});
  return [".lane", ".lane-legend", ".pip-legend", ".closing-report", ".sprint-detail"].filter((selector) =>
    Array.from(document.querySelectorAll(selector)).some(shown));
}"""


class ProjectMixedFixtureTest(unittest.TestCase):
    """The project-mixed view holds the sprint states its docstring promises, whatever the browser tier can run (issue 2855)."""

    def test_the_view_holds_a_sprint_quiet_past_sixty_minutes_and_a_sprint_paused_for_quota(self):
        view = FIXTURES["project-mixed"]()
        lines = {s["sprint_id"][0]: (s["state"], s["turn"]) for e in view["entries"] if e["project_id"] == "p00" for s in e["sprints"]}
        self.assertEqual(lines["s"][0], "quiet")  # reads may be stuck: quiet past sixty minutes, not a stated pause or a short quiet
        self.assertEqual(lines["f"], ("quota", "paused"))  # a paused sprint is a quota pause, not a pause the lead states


class ProjectViewTest(HomeCase):
    maxDiff = None

    def test_the_view_draws_its_sections_in_order_and_none_of_the_desks_parts_while_work_still_does(self):
        view = FIXTURES["project-mixed"]()
        page = self.opened_view(view, 1440, 900, "/project/p00")
        got = page.evaluate(SECTIONS)
        self.assertEqual((got["view"], got["home"], got["name"], got["back"]), (True, False, ["nix-config"], ["\u2039 Projects"]))
        for section in got["sections"]:
            section["rows"] = [re.sub(r"(Resumes) .*$", r"\1", row) for row in section["rows"]]
        # The sections of the issue's order, only those that hold a sprint; the question is the card's own, a state word is only where the heading is silent.
        self.assertEqual(got["sections"], [
            {"heading": "Needs an answer", "rows": [
                "Review the new login " + STATUS["asking"],
                "Redo the settings page " + STATUS["asking"] + " Does the settings page look right now?"
                " This is the second time the pictures were taken; the first set showed the old header."]},  # the question whole, then the context's first sentence
            {"heading": "May be stuck", "rows": ["Speed up the export " + STATUS["going"]]},
            {"heading": "In progress", "rows": ["Import the invoices " + STATUS["going"], "Resume after a crash " + STATUS["going"]]},
            {"heading": "Paused", "rows": ["Move the billing page " + STATUS["paused"] + " Resumes"]},  # its quota reset, whose time the zone writes
            {"heading": "1 completed", "rows": ["Fix the empty list " + STATUS["done"]]}])
        drawn = page.evaluate(DRAWN)
        self.assertEqual(drawn["header"][-3:], ["Ask", "New goal", "Menu"])
        self.assertEqual(page.evaluate(FIRST_SCREEN)["removed"], [])
        self.assertEqual(page.evaluate(DESK_ONLY), [])
        # Today's page, over the same view, draws each of those.
        work = self.opened_view(with_desk_parts(view), 1440, 900, "/work")
        work.click(".notices summary")
        self.assertEqual(work.evaluate(DRAWN)["layout"], "desk")
        self.assertLessEqual({".digest", "#digest", ".notice", ".new-replies", "#projects"}, set(work.evaluate(FIRST_SCREEN)["removed"]))
        # The fixture carries no lane figures, so the lane and its legend are not fed; the row's report fold is, and its pip legend once opened.
        self.assertEqual(work.evaluate(DESK_ONLY), [".sprint-detail"])
        work.click(".sprint-detail > summary")
        self.assertEqual(work.evaluate(DESK_ONLY), [".pip-legend", ".sprint-detail"])

    def test_a_row_shows_only_the_managers_status_or_the_consoles_pause_line_and_no_invented_sentence(self):
        view = FIXTURES["project-rows"]()
        paused = next(s for s in view["entries"][0]["sprints"] if s["sprint_id"] == "f" * 16)
        self.assertEqual((paused["turn_text"], paused["turn_until"] is not None), ("paused until", True))
        page = self.opened_view(view, 1440, 900, "/project/p00")
        rows = page.evaluate("""() => Object.fromEntries(Array.from(document.querySelectorAll("#project-view .project-row")).map((row) => [
          row.querySelector(".project-row-title").textContent, {
            text: row.textContent.trim().replace(/\\s+/g, " "),
            parts: Array.from(row.children).map((node) => node.className),
            stamps: Array.from(row.querySelectorAll("time")).map((node) => node.getAttribute("datetime"))}]))""")
        self.assertEqual(sorted(rows), ["Import the invoices", "Move the billing page", "Resume after a crash", "Review the new login"])
        # A status the manager wrote is the whole of its row after the title; one it did not write leaves the title alone.
        self.assertEqual(rows["Import the invoices"]["text"], "Import the invoices " + STATUS["going"] + " \u203a")
        self.assertEqual(rows["Resume after a crash"]["text"], "Resume after a crash \u203a")
        self.assertEqual(rows["Resume after a crash"]["parts"], ["project-row-title", "project-chevron"])
        # A sprint on the owner's turn with no card asks no question and states no turn.
        self.assertEqual(rows["Review the new login"]["text"], "Review the new login The login pages are ready for you to read. \u203a")
        self.assertEqual(rows["Review the new login"]["parts"], ["project-row-title", "project-row-status", "project-chevron"])
        # A paused sprint adds the console's pause line, "Resumes" and the time its turn is paused until, and prints neither the turn's words nor the stated until.
        pause = rows["Move the billing page"]
        self.assertEqual(pause["parts"], ["project-row-title", "project-row-status", "project-row-pause", "project-chevron"])
        self.assertTrue(pause["text"].startswith("Move the billing page Waiting for the build to finish. Resumes "), pause["text"])
        self.assertNotIn("paused until", pause["text"])
        self.assertEqual(pause["stamps"], [paused["turn_until"]])
        words = page.evaluate("document.getElementById('project-view').textContent")
        for invented in ("A question about the next step is waiting for you", "moving on its own", "waits on you", "waiting for you"):
            self.assertNotIn(invented, words)

    def test_a_pause_a_held_check_hid_reads_resumes_with_its_home_lines_time(self):
        view = FIXTURES["project-reviewed"]()
        paused = next(s for s in view["entries"][0]["sprints"] if s["sprint_id"] == REVIEW_PAUSED)
        until = paused["turn_until"]
        # The sprint's own line waits on the owner's held check and carries no time; Home reads the line again without it (issue 2855).
        paused.update(state="waiting", turn="owner", turn_text="waits on you", turn_until=None,
                      home_line={"state": "quiet", "turn": "paused", "turn_text": "paused until", "turn_until": until, "turn_to": None})
        page = self.opened_view(view, 1440, 900, "/project/p00")
        got = page.evaluate("""() => Array.from(document.querySelectorAll("#project-view .project-row-pause")).map((node) =>
          Array.from(node.querySelectorAll("time")).map((time) => time.getAttribute("datetime")))""")
        self.assertEqual(got, [[until]])

    def test_a_paused_sprint_reads_resumes_under_paused_alone_and_no_row_carries_a_clipped_update_or_a_removed_text(self):
        view = FIXTURES["project-reviewed"]()
        paused = next(s for s in view["entries"][0]["sprints"] if s["sprint_id"] == REVIEW_PAUSED)
        self.assertEqual((paused["state"], paused["turn_text"], view["home"]["projects"]["active"][0]["sprints"][REVIEW_PAUSED]), ("quiet", "paused until", "paused"))
        self.assertIsNone(view["home"]["projects"]["active"][0]["sentence"])
        page = self.opened_view(view, 1440, 900, "/project/p00")
        got = page.evaluate("""() => ({
          sections: Array.from(document.querySelectorAll("#project-view .project-section")).map((section) => ({
            heading: section.querySelector(".project-head").textContent.trim(),
            rows: Array.from(section.querySelectorAll(".project-row")).map((row) => ({
              title: row.querySelector(".project-row-title").textContent,
              status: Array.from(row.querySelectorAll(".project-row-status")).map((node) => node.textContent),
              pause: Array.from(row.querySelectorAll(".project-row-pause")).map((node) => ({text: node.textContent.trim().replace(/\\s+/g, " "),
                stamps: Array.from(node.querySelectorAll("time")).map((time) => time.getAttribute("datetime"))}))}))})),
          stuck: document.querySelectorAll("#project-view .project-sentence").length})""")
        under = {section["heading"]: [row["title"] for row in section["rows"]] for section in got["sections"] if section["rows"]}
        self.assertEqual(under, {"Needs an answer": [REVIEW_TITLES["a" * 16]], "In progress": [REVIEW_TITLES[REVIEW_LONG], REVIEW_TITLES[REVIEW_TWO]],
                                 "Paused": [REVIEW_TITLES[REVIEW_PAUSED]], "1 completed": [REVIEW_TITLES[REVIEW_DONE]]})  # in no May be stuck, and no stuck line above the sections
        self.assertEqual(got["stuck"], 0)
        rows = {row["title"]: row for section in got["sections"] for row in section["rows"]}
        pause = rows[REVIEW_TITLES[REVIEW_PAUSED]]
        self.assertEqual(pause["status"], ["Waiting for the build to finish."])  # one sentence of at most 100 characters
        self.assertEqual([(each["text"].startswith("Resumes "), each["stamps"]) for each in pause["pause"]], [(True, [paused["turn_until"]])])
        # An update of 120 characters, and one of two sentences, are not in their rows.
        self.assertEqual([rows[REVIEW_TITLES[sid]]["status"] for sid in (REVIEW_LONG, REVIEW_TWO)], [[], []])
        # Each is whole on its detail, with no ellipsis anywhere on the page, and none of the removed texts.
        removed = ("Work has stopped progressing", "card open", "Finished the sprint", "paused until")
        ends = """() => { const walk = document.createTreeWalker(document.getElementById("project-view"), NodeFilter.SHOW_TEXT); const found = [];
          while (walk.nextNode()) if (walk.currentNode.textContent.trim().endsWith("\u2026")) found.push(walk.currentNode.textContent.trim());
          return {ends: found, text: document.getElementById("project-view").textContent}; }"""
        for sid, update in ((REVIEW_LONG, REVIEW_LONG_UPDATE), (REVIEW_TWO, REVIEW_TWO_UPDATE)):
            detail = self.opened_view(view, 1440, 900, "/project/p00?sprint=" + sid)
            shown = detail.evaluate("""() => Array.from(document.querySelectorAll("#project-view .report-status")).filter((node) =>
              node.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})).map((node) => node.textContent)""")
            self.assertEqual(shown, [update])
            drawn = detail.evaluate(ends)
            self.assertEqual(drawn["ends"], [])
            for text in removed[:3]:
                self.assertNotIn(text, drawn["text"])
        for path in ("/project/p00", "/projects"):
            drawn = self.opened_view(view, 1440, 900, path).evaluate(ends)
            self.assertEqual(drawn["ends"], [], path)
            for text in removed:
                self.assertNotIn(text, drawn["text"], path)
        # The finished sprint is a Recent outcome by its title alone.
        outcomes = page.evaluate("""() => Array.from(document.querySelectorAll("#project-view .project-section")).filter((section) =>
          section.querySelector(".project-head").textContent.trim() === "Recent outcomes").flatMap((section) =>
          Array.from(section.querySelectorAll(".project-line-text")).map((node) => node.textContent))""")
        self.assertEqual(outcomes, [REVIEW_TITLES[REVIEW_DONE]])

    def test_sprint_detail_is_headed_by_its_title_with_the_managers_notes_before_folded_details_and_end_the_sprint_last(self):
        view = FIXTURES["project-mixed"]()
        running = next(s for s in view["entries"][0]["sprints"] if s["sprint_id"] == "a" * 16)
        self.assertTrue(running["status"] and running["next"] and running["milestone"])
        running["sessions"] = [{"name": "nix-config sprint aaaa", "state": "idle", "state_text": "waiting"}]  # a run of the sprint
        probe = """() => {
          const shown = (node) => node.checkVisibility({checkOpacity: true, checkVisibilityCSS: true});
          const flat = (node) => node.textContent.trim().replace(/\\s+/g, " ");
          const root = document.getElementById("project-view");
          const folds = Array.from(root.querySelectorAll("details.sprint-detail"));
          const fold = folds[0];
          const after = (a, b) => a !== null && b !== null && Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
          const notes = ["report-status", "next"].map((cls) => root.querySelector("." + cls));
          const tell = root.querySelector("button.tell-open");
          const end = root.querySelector("details.sprint-more");
          const controls = Array.from(root.querySelectorAll("button, summary, a[href]")).filter((node) => node.closest(".home-bar") === null);
          return {
            h1: Array.from(root.querySelectorAll("h1")).filter(shown).map(flat),
            notes: notes.map((node) => node === null ? null : flat(node)),
            notesVisible: notes.every((node) => node !== null && shown(node) && node.closest("details") === null),
            folds: folds.length, closed: fold !== undefined && !fold.open, summary: fold === undefined ? null : flat(fold.querySelector("summary")),
            order: notes.every((node) => after(node, tell)) && after(tell, fold) && after(fold, end),
            inside: fold === undefined ? [] : [".sprint-goal-full", ".sprint-issues, .sprint-report", ".sprint-sessions"].map((q) => fold.querySelector(q) !== null),
            outside: end === null ? null : end.closest("details.sprint-detail") === null,
            last: end !== null && root.querySelector("[data-sprint-id]").lastElementChild === end,
            lastControl: flat(controls[controls.length - 1].closest("details.sprint-more") === null ? controls[controls.length - 1]
              : controls[controls.length - 1].closest("details.sprint-more").querySelector("summary")),
            wrapper: root.querySelectorAll("li.sprint, .sprint").length,
            lane: root.querySelectorAll(".sp-lane, .lane, .lane-axis, .lane-legend, .pips, .pip-legend, .sp-prog, .sp-head, .timeline").length,
            tasks: root.querySelectorAll(".milestone").length,
            words: root.textContent};
        }"""
        page = self.opened_view(view, 1440, 900, "/project/p00?sprint=" + "a" * 16)
        got = page.evaluate(probe)
        self.assertEqual(got["h1"], ["Import the invoices"])
        self.assertEqual(got["notes"], [running["status"], "Next: " + running["next"]])
        self.assertEqual(got["tasks"], 0)  # a sprint's detail has no Task list line, whatever the milestone says (issue 2865)
        self.assertTrue(got["notesVisible"])
        self.assertEqual((got["folds"], got["closed"], got["summary"]), (1, True, "Details"))
        self.assertEqual(got["inside"], [True, True, True])  # the goal and report, the issues, the runs
        self.assertEqual((got["order"], got["outside"], got["last"], got["lastControl"]), (True, True, True, "End the sprint"))
        self.assertEqual((got["wrapper"], got["lane"]), (0, 0))
        self.assertNotIn("moving on its own", got["words"])
        self.assertNotIn("a" * 8, got["words"])  # no sprint code
        self.assertEqual(got["words"].count("nix-config sprint aaaa"), 1)  # its run is named once, in the fold
        # Tell the manager keeps its place and opens in the detail; End the sprint stays the last thing drawn.
        page.click("#project-view button.tell-open")
        self.assertEqual(page.evaluate("document.querySelectorAll('#project-view textarea.tell').length"), 1)
        self.assertEqual(page.evaluate(probe)["last"], True)

        # A finished sprint opens the same shape, with neither Tell nor End.
        page = self.opened_view(view, 1440, 900, "/project/p00?sprint=" + "g" * 16)
        got = page.evaluate(probe)
        self.assertEqual(got["h1"], ["Fix the empty list"])
        self.assertEqual(got["notes"][0], STATUS["done"])
        self.assertEqual((got["folds"], got["closed"], got["summary"]), (1, True, "Details"))
        self.assertEqual(page.evaluate("document.querySelectorAll('#project-view button.tell-open, #project-view details.sprint-more').length"), 0)
        self.assertEqual((got["wrapper"], got["lane"]), (0, 0))

    def test_sprint_detail_keeps_the_live_fault_inside_details_with_withdraw_notice_and_has_no_task_list_line(self):
        view = FIXTURES["project-reviewed"]()
        first = view["entries"][0]["sprints"][0]
        self.assertEqual((len(first["live_faults"]), first["milestone"], first["title"]), (1, first["title"], REVIEW_TITLES["a" * 16]))
        probe = """() => {
          const root = document.getElementById("project-view");
          const host = root.querySelector(".project-detail");
          const fold = host.querySelector("details.sprint-detail");
          const before = Array.from(host.children).slice(0, Array.from(host.children).indexOf(fold));
          const faults = Array.from(root.querySelectorAll(".live-fault"));
          return {
            faultsInFold: faults.map((node) => node.closest("details.sprint-detail") === fold && fold !== null),
            buttons: Array.from(root.querySelectorAll(".live-fault-withdraw")).map((node) => node.textContent.trim()),
            before: before.map((node) => node.className),
            notes: Array.from(host.querySelector(".project-notes").children).map((node) => node.className),
            tasks: Array.from(root.querySelectorAll(".milestone")).map((node) => node.textContent),
            ahead: faults.length === 1 && fold.querySelector(".sprint-report, .sprint-goal-full") !== null
              && Boolean(faults[0].compareDocumentPosition(fold.querySelector(".sprint-goal-full")) & Node.DOCUMENT_POSITION_FOLLOWING),
            text: root.textContent};
        }"""
        page = self.opened_view(view, 1440, 900, "/project/p00?sprint=" + "a" * 16)
        got = page.evaluate(probe)
        self.assertEqual(got["faultsInFold"], [True])
        self.assertEqual(got["buttons"], ["Withdraw notice"])
        self.assertEqual(got["before"], ["project-ask", "project-notes", "sprint-acts"])  # the question, the update with Next, the Tell controls
        self.assertEqual(got["notes"], ["report-status", "next"])
        self.assertEqual(got["tasks"], [])
        self.assertTrue(got["ahead"])  # in Details, ahead of its report and history
        self.assertNotIn("Task list: " + first["title"], got["text"])
        # A task list that is not the sprint's title is left out too.
        other = self.opened_view(view, 1440, 900, "/project/p00?sprint=" + REVIEW_LONG).evaluate(probe)
        self.assertEqual(other["tasks"], [])

    def test_a_sprints_detail_says_it_may_be_stuck_only_when_that_sprint_may_be_stuck_never_for_its_project(self):
        view = FIXTURES["project-mixed"]()
        states = view["home"]["projects"]["active"][0]["sprints"]
        self.assertEqual((states["s" * 16], states["a" * 16]), ("may_be_stuck", "on_track"))
        self.assertIsInstance(view["home"]["projects"]["active"][0]["sentence"], str)  # the project may be stuck
        lines = "() => Array.from(document.querySelectorAll('#project-view .project-sentence')).map((node) => node.textContent.trim())"
        self.assertEqual(self.opened_view(view, 1440, 900, "/project/p00?sprint=" + "a" * 16).evaluate(lines), [])
        stuck = self.opened_view(view, 1440, 900, "/project/p00?sprint=" + "s" * 16)
        self.assertEqual(stuck.evaluate(lines), ["May be stuck"])
        # The heading already names the sprint, so its title is drawn once (issue 2878).
        self.assertEqual(stuck.evaluate("document.querySelector('#project-view').textContent.split('Speed up the export').length - 1"), 1)

    def test_a_home_row_opens_its_view_back_keeps_the_featured_decision_and_unfinished_answer_and_a_reload_shows_the_same_view(self):
        third = question(0, "Which store keeps the checkpoints?", ["sqlite", "files"], "files",
                         key="question/hhhhhhhhhhhhhhhh/70/0", project_id="p01", sprint_id="h" * 16,
                         title="Make the importer resumable", issue=70, waiting_since="2026-11-12T08:00:00+00:00")
        view = with_cards(reviewed_workload(), [purchase_question(), repeated_look(), third])
        look = repeated_look()["key"]
        chosen = view["home"]["decisions"]["order"][-1]
        self.assertEqual(chosen, third["key"])
        headline = {item["key"]: item["headline"] for item in view["inbox"]["open"]}
        page = self.opened_view(view, 1440, 900)
        path = "location.pathname + location.search"
        row = "#home-rows .home-row[href='/project/p00']"
        self.assertEqual(page.get_attribute(row, "href"), "/project/p00")
        page.get_by_role("button", name=headline[chosen]).click()
        page.get_by_role("button", name="Something else").click()
        page.fill("#home-left .home-focal textarea.words-text", "half written")

        # A project row opens that project's view in place, and the back action shows Home as it was left.
        page.click(row)
        self.assertEqual(page.evaluate(path), "/project/p00")
        opened = page.evaluate(SECTIONS)
        self.assertEqual((opened["view"], opened["home"], opened["name"]), (True, False, ["nix-config"]))
        self.assertTrue(opened["sections"])
        def to_home():
            """The project's back action names the list of every project, whose own names Home."""
            page.click("#project-view .project-back")
            page.wait_for_function("() => location.pathname === '/projects'")
            page.click("#project-view .project-back")

        for back in (to_home, page.go_back):
            back()
            page.wait_for_function("() => location.pathname === '/'")
            self.assertEqual(page.evaluate(FOCAL), [chosen])
            self.assertEqual(page.evaluate(FIELD)["value"], "half written")
            self.assertEqual(page.evaluate(SECTIONS)["view"], False)
            page.click(row)
            self.assertEqual(page.evaluate(path), "/project/p00")

        # A Needs-an-answer row's question opens that card in the view, and Home's own featured decision and its half-written answer are not taken from it.
        self.assertNotEqual(page.evaluate(FOCAL), [look])
        page.click("#project-view .project-row-ask")
        self.assertEqual(page.evaluate("document.querySelectorAll('#project-view .home-focal').length"), 1)
        to_home()
        page.wait_for_function("() => location.pathname === '/'")
        self.assertEqual(page.evaluate(FOCAL), [chosen])
        self.assertEqual(page.evaluate(FIELD)["value"], "half written")
        page.click(row)

        # A reload of the view's address draws the same sections.
        to_home()  # the opened card closes with the view
        page.wait_for_function("() => location.pathname === '/'")
        page.click(row)
        page.wait_for_function("() => location.pathname === '/project/p00'")
        before = page.evaluate(SECTIONS)
        page.reload()
        page.evaluate(SETTLE)
        page.evaluate("(view) => window.__step({ frame: view })", json.loads(encode_view(view)))
        page.evaluate(SETTLE)
        self.assertEqual(page.evaluate(path), "/project/p00")
        self.assertEqual(page.evaluate(SECTIONS), before)

        # All opens every project, those with no work too, each opening its own view.
        to_home()  # a reloaded page has no history of its own to go back to: it shows Home
        page.wait_for_function("() => location.pathname === '/'")
        page.click("#home .home-all")
        self.assertEqual(page.evaluate(path), "/projects")
        listed = page.evaluate("""() => ({home: document.getElementById("home").checkVisibility(),
          rows: Array.from(document.querySelectorAll("#project-view .home-row")).map((row) => [row.getAttribute("href"),
            row.querySelector(".home-row-name").textContent])})""")
        everything = view["home"]["projects"]["all"]
        self.assertEqual(len(everything), 5)
        self.assertEqual(listed, {"home": False, "rows": [[f"/project/{each['project_id']}", each["name"]] for each in everything]})
        self.assertIn("arcwave", [name for _, name in listed["rows"]])  # a project with no work
        page.click("#project-view .home-row[href='/project/p03']")
        self.assertEqual(page.evaluate(path), "/project/p03")
        self.assertEqual(page.evaluate(SECTIONS)["name"], ["arcwave"])

    def test_ask_and_new_goal_open_with_the_viewed_project_selected_and_opening_ask_posts_nothing(self):
        view = FIXTURES["project-mixed"]()
        self.assertEqual(view["recent_projects"][0], "p01")  # the goal box would choose p01 unasked; the chat box would choose All projects
        # The project's page and one of its sprints' detail alike: the viewed project is selected, whatever the box would choose unasked.
        for address in ("/project/p00", "/project/p00?sprint=" + "a" * 16):
            with self.subTest(address):
                page = self.opened_view(view, 1440, 900, address)
                page.evaluate(RECORD_CALLS)  # the page's fetch is a stub, so the browser's own request log sees nothing
                page.click("#home-ask")
                self.assertTrue(page.evaluate("() => document.getElementById('chat').hasAttribute('data-open')"))
                self.assertEqual(page.evaluate("() => document.querySelector('#chat .chat-project').value"), "p00")
                self.assertTrue(page.evaluate("() => document.getElementById('chat').checkVisibility()"))  # the owner sees the box, not only the page's state
                page.click("#home-goal")
                self.assertEqual(page.evaluate("""() => Array.from(document.querySelectorAll("#goal .goal-project[aria-pressed='true']")).map((b) => b.textContent)"""),
                                 ["p00"])
                self.assertTrue(page.evaluate("() => document.getElementById('goal').checkVisibility()"))  # the goal box is drawn in the project's view, not inside the hidden Home
                page.evaluate(SETTLE)
                self.assertEqual([call for call in page.evaluate("window.__calls") if call[0] == "POST"], [])

    def test_a_sprint_row_opened_with_enter_approves_no_brief_hidden_on_home(self):
        brief = next(item for item in first_screen_view()[0]["inbox"]["open"] if item["reason"] == "brief")
        view = with_cards(FIXTURES["project-mixed"](), [brief])
        self.assertEqual(view["home"]["decisions"]["order"], [brief["key"]])
        page = self.opened_view(view, 1440, 900, "/project/p00")
        page.evaluate(RECORD_CALLS)
        page.focus(".project-row")
        page.keyboard.press("Enter")
        self.assertIn("?sprint=", page.evaluate("location.search"))  # the row opened the sprint's depth
        page.clock.install(time=NOW / 1000)
        page.clock.run_for(6000)  # past the undo window, when an approval would be sent
        self.assertEqual([call for call in page.evaluate("window.__calls") if call[0] == "POST"], [])
        self.assertEqual(page.evaluate("document.querySelectorAll('.undo, [data-phase=waiting]').length"), 0)

    def test_back_returns_only_within_the_pages_own_history_and_otherwise_replaces_the_entry_with_the_level_above(self):
        view = FIXTURES["project-mixed"]()
        # A project's view opened first, a sprint opened from it: Back goes back through the history to the project, then each action names the level above.
        page = self.opened_view(view, 1440, 900, "/project/p00")
        page.click(".project-row")
        self.assertIn("?sprint=", page.evaluate("location.search"))
        page.click("#project-view .project-back")
        page.wait_for_function("() => location.search === ''")
        page.click("#project-view .project-back")
        page.wait_for_function("() => location.pathname === '/projects'")
        page.click("#project-view .project-back")
        page.wait_for_function("() => location.pathname === '/'")
        self.assertTrue(page.evaluate("document.getElementById('home').checkVisibility()"))
        # A sprint's depth opened first: Back shows the project's sections, then every project, then Home, and adds no entry to the history.
        page = self.opened_view(view, 1440, 900, "/project/p00?sprint=" + "a" * 16)
        length = page.evaluate("history.length")
        page.click("#project-view .project-back")
        self.assertEqual(page.evaluate("location.pathname + location.search"), "/project/p00")
        page.click("#project-view .project-back")
        self.assertEqual(page.evaluate("location.pathname"), "/projects")
        page.click("#project-view .project-back")
        self.assertEqual(page.evaluate("location.pathname"), "/")
        self.assertEqual(page.evaluate("history.length"), length)
        self.assertTrue(page.evaluate("document.getElementById('home').checkVisibility()"))

    def test_a_quiet_project_opened_from_all_lists_its_finished_sprints_and_a_finished_sprint_opens_with_its_whole_status(self):
        view = FIXTURES["project-mixed"]()
        done = next(s for s in view["entries"][0]["sprints"] if s["sprint_id"] == "g" * 16)
        quiet = next(e for e in view["entries"] if e["project_id"] == "p01")
        quiet["finished_sprints"] = {"label": "Finished sprints", "count": 1, "sprints": [{**done, "sprint_id": "q" * 16, "title": "Old arcwave work"}]}
        page = self.opened_view(view, 1440, 900, "/projects")
        page.click("#project-view .home-row[href='/project/p01']")
        self.assertEqual(page.evaluate(SECTIONS)["name"], ["arcwave"])
        page.click("#project-view details.project-section > summary")
        self.assertEqual([s["rows"] for s in page.evaluate(SECTIONS)["sections"]], [["Old arcwave work " + STATUS["done"]]])
        # Its depth, with no closing report, draws the manager's whole sentence, not behind a second closed disclosure.
        page.click("#project-view .project-row")
        self.assertEqual(page.evaluate("[...document.querySelectorAll('#project-view .report-status')].filter((n) => n.checkVisibility()).map((n) => n.textContent)"),
                         [done["status"]])

    def test_a_question_in_a_project_row_is_the_card_home_draws_and_a_held_check_is_never_one(self):
        view = with_cards(reviewed_workload(), [*held_checks(), repeated_look()])
        look = repeated_look()
        # The daily card of checks asks the sprints it holds open, but it is no Home decision (ADR-console-146): the sprint's row shows the look card's question.
        self.assertEqual(view["home"]["decisions"]["asked"], {LOOK_SPRINT: look["key"]})
        page = self.opened_view(view, 1440, 900, "/project/p00")
        self.assertEqual(page.evaluate("[...document.querySelectorAll('#project-view .project-row-ask')].map((n) => n.textContent)"),
                         [look["headline"]])
        self.assertNotIn("manual-check", page.evaluate("document.getElementById('project-view').innerHTML"))

    def test_a_140_character_question_is_whole_under_its_row_and_on_its_detail_with_the_contexts_first_sentence(self):
        view = FIXTURES["project-reviewed"]()
        sprint_id = view["entries"][0]["sprints"][0]["sprint_id"]
        self.assertEqual(len(REVIEW_ASK), 140)
        self.assertEqual(view["home"]["decisions"]["asked"], {sprint_id: view["inbox"]["open"][0]["key"]})
        # Under its Needs an answer row: the question whole (no 90-character heading with an ellipsis), the context's first sentence beneath.
        page = self.opened_view(view, 1440, 900, "/project/p00")
        row = """() => ({ask: Array.from(document.querySelectorAll("#project-view .project-row-ask")).map((node) => node.textContent),
          context: Array.from(document.querySelectorAll("#project-view .project-row-context")).map((node) => node.textContent)})"""
        self.assertEqual(page.evaluate(row), {"ask": [REVIEW_ASK], "context": [REVIEW_CONTEXT_FIRST]})
        # On the sprint's detail, before the update: the same question and the same context line.
        page = self.opened_view(view, 1440, 900, "/project/p00?sprint=" + sprint_id)
        detail = """() => ({ask: Array.from(document.querySelectorAll("#project-view .project-question")).map((node) => node.textContent),
          context: Array.from(document.querySelectorAll("#project-view .project-question-context")).map((node) => node.textContent),
          first: document.querySelector("#project-view .project-detail").firstElementChild.classList.contains("project-ask")})"""
        self.assertEqual(page.evaluate(detail), {"ask": [REVIEW_ASK], "context": [REVIEW_CONTEXT_FIRST], "first": True})
        self.assertNotIn("\u2026", page.evaluate("document.getElementById('project-view').textContent"))
        # Opened in place from its row, the card keeps the question whole as its heading, with no ellipsis anywhere (issue 2865).
        page = self.opened_view(view, 1440, 900, "/project/p00")
        page.click(f"#project-view li[data-sprint-id='{sprint_id}'] .project-row-ask")
        self.assertEqual(page.evaluate("[...document.querySelectorAll('#project-view .home-focal .q')].map((node) => node.textContent.trim())"), [REVIEW_ASK])
        self.assertNotIn("\u2026", page.evaluate("document.getElementById('project-view').textContent"))

    def test_a_needs_an_answer_row_opens_homes_card_in_place_one_at_a_time_and_its_answer_is_homes_request(self):
        look = repeated_look()
        login_sprint = "c" * 16
        login = question(0, "Which login page keeps the old header?", ["the first", "the second"], "the first",
                         key=f"question/{login_sprint}/104/0", project_id="p00", sprint_id=login_sprint,
                         title="Review the new login", issue=104, waiting_since="2026-11-12T08:00:00+00:00")
        view = with_cards(FIXTURES["project-mixed"](), [look, login])
        self.assertEqual(view["home"]["decisions"]["asked"], {LOOK_SPRINT: look["key"], login_sprint: login["key"]})
        page = self.opened_view(view, 1440, 900, "/project/p00")
        asks = "() => Array.from(document.querySelectorAll('#project-view .project-row-ask')).map((node) => node.textContent.trim())"
        opened = "() => Array.from(document.querySelectorAll('#project-view .home-focal')).map((node) => ({key: node.dataset.key, row: node.closest('li').querySelector('.project-row-title').textContent, options: Array.from(node.querySelectorAll('.opt .ot')).map((o) => o.textContent.trim())}))"
        # Each row shows the question of its card, and no card is open until one is selected.
        self.assertEqual(page.evaluate(asks), [login["headline"], look["headline"]])
        self.assertEqual(page.evaluate(opened), [])
        page.click(f"#project-view li[data-sprint-id='{LOOK_SPRINT}'] .project-row-ask")
        self.assertEqual(page.evaluate("location.pathname + location.search"), "/project/p00")  # opened in place, no navigation
        self.assertEqual(page.evaluate(opened), [{"key": look["key"], "row": "Redo the settings page", "options": look["questions"][0]["options"]}])
        # Selecting the second closes the first.
        page.click(f"#project-view li[data-sprint-id='{login_sprint}'] .project-row-ask")
        self.assertEqual(page.evaluate(opened), [{"key": login["key"], "row": "Review the new login", "options": login["questions"][0]["options"]}])
        self.assertEqual(page.evaluate("document.querySelectorAll('#project-view .home-focal').length"), 1)
        # An answer sent from the view is the request Home sends for the same card and option: the same path and body.
        record = """() => { window.__sent = []; const real = window.fetch; window.fetch = (url, options, ...rest) => { window.__sent.push([(options && options.method) || "GET", String(url), (options && options.body) || null]); return real(url, options, ...rest); }; }"""
        posts = "() => window.__sent.filter((call) => call[0] === 'POST')"

        def answered(opened_page, picked: int, scope: str):
            opened_page.evaluate(record)
            opened_page.click(f"{scope} .home-focal .opt >> nth={picked}")
            opened_page.click(f"{scope} .home-focal .send")
            opened_page.clock.install(time=NOW / 1000)
            opened_page.clock.run_for(6000)  # past the undo window, when an answer is sent
            return opened_page.evaluate(posts)

        for card, row in ((login, "the second"), (look, "approve")):
            with self.subTest(card=card["key"]):
                index = card["questions"][0]["options"].index(row)
                home = self.opened_view(view, 1440, 900, "/")
                if card["key"] != view["home"]["decisions"]["order"][0]:
                    home.get_by_role("button", name=card["headline"]).click()
                self.assertEqual(home.evaluate(FOCAL), [card["key"]])
                from_home = answered(home, index, "#home-left")
                viewed = self.opened_view(view, 1440, 900, "/project/p00")
                viewed.click(f"#project-view li[data-sprint-id='{card['sprint_id']}'] .project-row-ask")
                from_view = answered(viewed, index, "#project-view")
                self.assertEqual(len(from_home), 1, from_home)
                self.assertTrue(from_home[0][2])  # the request carries the answer, so equal requests are not two empty ones
                self.assertEqual(from_view, from_home)

    def test_a_sprint_awaiting_an_answer_has_an_answer_button_below_its_question_that_opens_homes_card_in_place_and_a_sprint_with_none_has_no_button(self):
        look = repeated_look()
        login_sprint = "c" * 16
        login = question(0, "Which login page keeps the old header?", ["the first", "the second"], "the first",
                         key=f"question/{login_sprint}/104/0", project_id="p00", sprint_id=login_sprint,
                         title="Review the new login", issue=104, waiting_since="2026-11-12T08:00:00+00:00")
        view = with_cards(FIXTURES["project-mixed"](), [look, login])
        order = view["home"]["decisions"]["order"]
        page = self.opened_view(view, 1440, 900, "/project/p00?sprint=" + login_sprint)
        # One button "Answer", the element after the question block's text, as the last line of the first .project-ask.
        ask = """() => { const block = document.querySelector('#project-view .project-ask'); const last = block.lastElementChild;
          return {buttons: Array.from(block.querySelectorAll('button')).map((n) => n.textContent.trim()), last: last.tagName + '.' + last.className.split(' ')[0],
                  before: last.previousElementSibling.className, expanded: last.getAttribute('aria-expanded'),
                  all: document.querySelectorAll('#project-view .project-answer').length}; }"""
        self.assertEqual(page.evaluate(ask), {"buttons": ["Answer"], "last": "BUTTON.project-answer", "before": "project-question", "expanded": "false", "all": 1})
        opened = """() => Array.from(document.querySelectorAll('#project-view .home-focal')).map((node) => ({key: node.dataset.key,
          under: node.closest('.project-card').previousElementSibling.querySelector('.project-answer') !== null,
          options: Array.from(node.querySelectorAll('.opt .ot')).map((o) => o.textContent.trim()), send: node.querySelectorAll('.send').length}))"""
        self.assertEqual(page.evaluate(opened), [])
        page.click("#project-view .project-answer")
        self.assertEqual(page.evaluate("location.pathname + location.search"), "/project/p00?sprint=" + login_sprint)  # opened in place
        shown = [{"key": login["key"], "under": True, "options": ["the first", "the second"], "send": 1}]
        self.assertEqual(page.evaluate(opened), shown)
        self.assertEqual(page.get_attribute("#project-view .project-answer", "aria-expanded"), "true")
        # A frame arriving with the form open keeps it open.
        page.evaluate("(view) => window.__step({ frame: view })", later_frame(view, order))
        page.evaluate(SETTLE)
        self.assertEqual(page.evaluate(opened), shown)
        # A second press closes it.
        page.click("#project-view .project-answer")
        self.assertEqual(page.evaluate(opened), [])
        # Back to the project does not show the card open on its row.
        page.click("#project-view .project-answer")
        self.assertEqual(len(page.evaluate(opened)), 1)
        page.click("#project-view .project-back")
        page.wait_for_function("() => location.pathname === '/project/p00' && location.search === ''")
        self.assertEqual(page.evaluate("document.querySelectorAll('#project-view .home-focal').length"), 0)
        # A sprint with no question has no button.
        quiet = self.opened_view(view, 1440, 900, "/project/p00?sprint=" + "a" * 16)
        self.assertEqual(quiet.evaluate("document.querySelectorAll('#project-view .project-answer').length"), 0)

    def test_a_sprint_whose_card_is_a_failed_start_has_no_answer_button_since_it_asks_no_question(self):
        sprint_id = "c" * 16
        failed = {"type": "inbox_item", "reason": "failed_start", "key": "failed-start/" + sprint_id, "project_id": "p00",
                  "sprint_id": sprint_id, "title": "Review the new login", "headline": "The manager for Review the new login failed to start.",
                  "last_reason": "The manager did not start.", "answered": False, "waiting_since": "2026-11-12T08:00:00+00:00",
                  "to": None, "to_owner_at": None}
        view = with_cards(FIXTURES["project-mixed"](), [failed])
        self.assertEqual(view["home"]["decisions"]["asked"], {sprint_id: failed["key"]})
        page = self.opened_view(view, 1440, 900, "/project/p00?sprint=" + sprint_id)
        self.assertEqual(page.evaluate("document.querySelectorAll('#project-view .project-answer').length"), 0)

    def test_recent_outcomes_and_conversations_follow_active_work_with_no_unread_count_completed_last_and_empty_ones_absent(self):
        view = FIXTURES["project-history"]()
        self.assertEqual(len(view["home"]["outcomes"]["p00"]), 5)  # seven finished sprints are held; the view keeps the five newest
        page = self.opened_view(view, 1440, 900, "/project/p00")
        lines = """() => Object.fromEntries(Array.from(document.querySelectorAll("#project-view .project-section")).map((section) => [
          section.querySelector(".project-head").textContent.trim(), {
            folded: section.tagName === "DETAILS" && !section.open,
            rows: Array.from(section.querySelectorAll(".home-row")).map((row) => ({
              parts: Array.from(row.querySelectorAll(".project-line-text, .project-line-where")).map((node) => node.textContent),
              days: Array.from(row.querySelectorAll("time")).map((node) => [node.dataset.form, Date.parse(node.getAttribute("datetime"))]),
              text: row.textContent.trim().replace(/\\s+/g, " ")}))}]))"""
        got = page.evaluate(lines)
        heads = page.evaluate("Array.from(document.querySelectorAll('#project-view .project-head')).map((node) => node.textContent.trim())")
        # Active work first, then Recent outcomes and Conversations, and Completed last and folded.
        self.assertEqual(heads, ["Needs an answer", "May be stuck", "In progress", "Paused", "Recent outcomes", "Conversations", "1 completed"])
        self.assertTrue(got["1 completed"]["folded"])
        # Five of the seven outcomes, newest first, each one line with its day.
        self.assertEqual([row["parts"] for row in got["Recent outcomes"]["rows"]], [[f"Outcome {n}"] for n in range(1, 6)])
        self.assertEqual([row["days"] for row in got["Recent outcomes"]["rows"]], [[["day", R - n * DAY]] for n in range(1, 6)])
        # The conversations (`home.conversations`): three threads and the owner's messages to the managers, newest first, at most five (the 48-hour-old message is the sixth), no count.
        hour = 60 * MIN
        self.assertEqual([row["parts"] for row in got["Conversations"]["rows"]], [
            ["Please check the totals 1", "Import the invoices"], ["What did the import do 1?"], ["What did the import do 2?"],
            ["Please check the totals 2", "Resume after a crash"], ["What did the import do 3?"]])
        self.assertEqual([row["days"] for row in got["Conversations"]["rows"]],
                         [[["day", MIXED_NOW - hours * hour]] for hours in (1, 2, 5, 10, 30)])
        self.assertEqual(page.evaluate("document.querySelectorAll('#project-view .message-new, #project-view .thread-more').length"), 0)
        self.assertNotRegex(page.evaluate("document.getElementById('project-view').textContent"), r"urchase|new repl|\(\d")
        # A thread opens where it opens today, in the Ask box; a message opens in its sprint's detail.
        page.click("#project-view .home-row:has-text('What did the import do 2?')")
        self.assertTrue(page.evaluate("() => document.getElementById('chat').hasAttribute('data-open')"))
        self.assertEqual(page.evaluate("() => document.querySelector('#chat .chat-thread[aria-expanded=true] .chat-thread-first').textContent"),
                         "What did the import do 2?")
        page.click("#project-view .home-row:has-text('Please check the totals 2')")
        self.assertEqual(page.evaluate("location.pathname + location.search"), "/project/p00?sprint=" + "b" * 16)
        # A project with neither draws neither heading: nix-config with no outcome and no thread, and a project that holds nothing at all.
        for name, bare, address in (("no outcome and no thread", FIXTURES["project-mixed"](), "/project/p00"), ("nothing", view, "/project/p01")):
            with self.subTest(name):
                heads = self.opened_view(bare, 1440, 900, address).evaluate(
                    "Array.from(document.querySelectorAll('#project-view .project-head')).map((node) => node.textContent.trim())")
                self.assertNotIn("Recent outcomes", heads)
                self.assertNotIn("Conversations", heads)

    def test_conversations_draw_one_row_per_owner_conversation_with_its_whole_subject(self):
        view = FIXTURES["project-reviewed"]()
        self.assertEqual(len(view["home"]["conversations"]["p00"]), 1)
        page = self.opened_view(view, 1440, 900, "/project/p00")
        rows = """() => Array.from(document.querySelectorAll("#project-view .project-conversation")).map((row) => row.querySelector(".project-line-text").textContent)"""
        # The thread alone: the lead's two posts and the console's low-allowance message are not the owner's, and the subject is its first sentence, whole.
        self.assertEqual(page.evaluate(rows), [REVIEW_SUBJECT])
        self.assertNotIn("\u2026", page.evaluate("document.getElementById('project-view').textContent"))
        # The owner's own typed message is a conversation too, newest first, and opens its sprint.
        sprint_id = view["entries"][0]["sprints"][0]["sprint_id"]
        typed = {"kind": "message", "subject": "Hold the release until Friday", "at": view["home"]["conversations"]["p00"][0]["at"], "sprint_id": sprint_id}
        view["home"]["conversations"]["p00"].insert(0, typed)
        page = self.opened_view(view, 1440, 900, "/project/p00")
        self.assertEqual(page.evaluate(rows), ["Hold the release until Friday", REVIEW_SUBJECT])
        page.click("#project-view .project-conversation:has-text('Hold the release until Friday')")
        self.assertEqual(page.evaluate("location.pathname + location.search"), "/project/p00?sprint=" + sprint_id)

    def test_conversations_list_a_repeated_question_once_and_a_long_one_within_100_characters_ended_with_an_ellipsis(self):
        view = FIXTURES["project-on-track"]()
        rows = """() => Array.from(document.querySelectorAll("#project-view .project-conversation .project-line-text")).map((node) => node.textContent)"""
        expected = ["Could you go through every open issue in the tracker and tell me which of them are blocked on\u2026",  # whole words, then the ellipsis
                    "IS THE IMPORT STILL ON SCHEDULE?",  # asked twice (the older in lower case): once, as its newest thread
                    "Does the invoice list keep the customer name and the amount due in view on a phone?"]  # the first of two sentences
        for width, height in ((1440, 900), (390, 844)):
            with self.subTest(width=width):
                page = self.opened_view(view, width, height, "/project/p00")
                self.assertEqual(page.evaluate(rows), expected)
                self.assertEqual(page.evaluate("document.getElementById('project-view').textContent").count("\u2026"), 1)  # only the cut line
                self.assertEqual(page.evaluate("""() => Array.from(document.querySelectorAll("#project-view .project-conversation .project-line-text"))
                    .map((node) => getComputedStyle(node).textOverflow)"""), ["clip"] * 3)

    def test_all_projects_shows_homes_state_words_and_no_active_work_and_a_stalled_page_carries_the_amber_sentence_and_heading(self):
        view = FIXTURES["project-mixed"]()
        rows = """(root) => Array.from(document.querySelectorAll(root + " .home-row")).filter((row) => row.checkVisibility()).map((row) => ({
          text: row.textContent.trim().replace(/\\s+/g, " ").replace(/ \u203a$/, ""), marks: row.querySelectorAll(".home-mark").length}))"""  # the list's chevron is read by the navigation test
        on_home = self.opened_view(view, 1440, 900).evaluate(rows, "#home-rows")
        self.assertEqual(len(on_home), 1)
        self.assertIn("may be stuck", on_home[0]["text"])
        # Each row of All reads what Home's own row reads, with its mark; a project with no running sprint reads "No active work", unmarked.
        listed = self.opened_view(view, 1440, 900, "/projects").evaluate(rows, "#project-view")
        self.assertEqual(listed, [on_home[0], {"text": "arcwave No active work", "marks": 0}])
        self.assertEqual(on_home[0]["marks"], 1)

        # A stalled project's page shows Home's sentence above its sections, and its May be stuck heading is amber.
        page = self.opened_view(view, 1440, 900, "/project/p00")
        got = page.evaluate("""() => {
          const view = document.getElementById("project-view");
          const sentences = Array.from(view.querySelectorAll(".project-sentence"));
          const first = view.querySelector(".project-section");
          const color = (state) => { const head = view.querySelector('h2.home-head[data-state="' + state + '"]'); return head === null ? null : getComputedStyle(head).color; };
          return {sentences: sentences.map((node) => node.textContent.trim()),
                  above: sentences.length === 1 && Boolean(sentences[0].compareDocumentPosition(first) & Node.DOCUMENT_POSITION_FOLLOWING),
                  stuck: color("may_be_stuck"), calm: color("on_track"),
                  heads: Array.from(view.querySelectorAll("section > h2")).map((node) => node.className)};
        }""")
        self.assertEqual(got["sentences"], ["nix-config may be stuck."])  # the page's own line; Home's sentence is not drawn here
        self.assertTrue(got["above"])
        self.assertNotIn("Work has stopped progressing", page.evaluate("document.getElementById('project-view').textContent"))
        self.assertEqual(got["stuck"], "rgb(243, 229, 189)")
        self.assertNotEqual(got["calm"], got["stuck"])
        self.assertTrue(got["heads"] and all("home-head" in each for each in got["heads"]), got["heads"])
        # A project that is not stalled has no sentence.
        steady = self.opened_view(FIXTURES["project-on-track"](), 1440, 900, "/project/p00")
        self.assertEqual(steady.evaluate("document.querySelectorAll('#project-view .project-sentence').length"), 0)

    def test_the_back_actions_name_their_level_and_each_navigable_row_is_one_full_width_link_ending_in_a_chevron(self):
        view = FIXTURES["project-history"]()
        page = self.opened_view(view, 1440, 900, "/project/p00")
        page.evaluate("window.__same = 'one document'")  # a navigation in place keeps it; a page load drops it
        path = "location.pathname + location.search"
        back = "() => Array.from(document.querySelectorAll('#project-view .project-back')).filter((n) => n.checkVisibility()).map((n) => n.textContent.trim())"
        # Every row that opens something, in the list it is drawn in: one `a[href]` as wide as that list, its text ending in the chevron.
        rows = """(selector) => Array.from(document.querySelectorAll(selector)).filter((node) => node.checkVisibility()).map((node) => ({
          kind: node.classList.contains("project-row") ? "sprint" : "other", tag: node.tagName, href: node.getAttribute("href"), role: node.getAttribute("role"), text: node.textContent.trim().replace(/\\s+/g, " "),
          wide: Math.abs(node.getBoundingClientRect().width - node.closest("ul").getBoundingClientRect().width) <= 1,
          inner: node.querySelectorAll("button, a").length}))"""
        self.assertEqual(page.evaluate(back), ["‹ Projects"])
        page.click("#project-view details.project-section > summary")  # the folded Completed rows are rows too
        got = page.evaluate(rows, "#project-view .project-row, #project-view .project-conversation")
        sprints = {s["sprint_id"] for e in view["entries"] if e["project_id"] == "p00" for s in e["sprints"]}
        self.assertEqual(len(got), 7 + 5)  # seven sprints (one completed) and five conversations
        for row in got:
            with self.subTest(row=row["text"]):
                self.assertEqual((row["tag"], row["role"], row["wide"], row["inner"]), ("A", None, True, 0))
                self.assertTrue(row["href"].startswith("/project/p00"), row["href"])
                self.assertTrue(row["text"].endswith("›"), row["text"])
        self.assertEqual({row["href"].split("sprint=")[1] for row in got if row["kind"] == "sprint"}, sprints)
        self.assertIn("/project/p00", [row["href"] for row in got])  # a thread row opens the Ask box, at the project's own address
        # A row that only states something is no link: the outcomes open nothing.
        outcomes = page.evaluate("Array.from(document.querySelectorAll('#project-view .project-outcome')).map((n) => [n.tagName, n.getAttribute('href'), n.getAttribute('role')])")
        self.assertEqual(outcomes, [["DIV", None, None]] * 5)

        # A plain click on a sprint row opens its detail in place, and its back action names the project.
        page.click("#project-view .project-row:has-text('Import the invoices')")
        self.assertEqual(page.evaluate(path), "/project/p00?sprint=" + "a" * 16)
        self.assertEqual(page.evaluate("window.__same"), "one document")
        self.assertEqual(page.evaluate(back), ["‹ nix-config"])
        page.click("#project-view .project-back")
        self.assertEqual(page.evaluate(path), "/project/p00")
        self.assertEqual(page.evaluate(back), ["‹ Projects"])
        # The project's back action goes to the list of every project, whose own goes Home.
        page.click("#project-view .project-back")
        self.assertEqual(page.evaluate(path), "/projects")
        self.assertEqual(page.evaluate(back), ["‹ Home"])
        listed = page.evaluate(rows, "#project-view .home-row")
        self.assertEqual([(row["tag"], row["href"], row["wide"]) for row in listed],
                         [("A", f"/project/{each['project_id']}", True) for each in view["home"]["projects"]["all"]])
        self.assertTrue(all(row["text"].endswith("›") and row["role"] is None for row in listed), listed)
        page.click("#project-view .project-back")
        self.assertEqual(page.evaluate(path), "/")
        self.assertEqual(page.evaluate("window.__same"), "one document")

    def test_at_390_px_the_view_the_depth_and_the_list_scroll_no_wider_than_the_screen_and_draw_no_overlay(self):
        view = FIXTURES["project-history"]()  # outcomes and conversations as well as the sections
        # A title, a status, an outcome and a conversation with no break in them, as a long identifier is: they wrap inside the column.
        long = "Reconcile_the_" + "very_long_unbroken_name_" * 4
        for entry in view["entries"]:
            if entry["project_id"] == "p00":
                entry["sprints"][0]["title"] = long
                entry["sprints"][0]["status"] = "status_" + "unbroken_status_word_" * 5
                entry["sprints"][0]["messages"][0]["text"] = "message_" + "unbroken_message_word_" * 5
        view["home"]["outcomes"]["p00"][0]["text"] = "Landed_" + "unbroken_outcome_name_" * 5
        view["home"]["conversations"]["p00"][0]["subject"] = "message_" + "unbroken_message_word_" * 5
        stacked = """() => Array.from(document.querySelectorAll("#project-view .project-section")).filter((node) =>
          node.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})).map((node) => ({
          heading: node.querySelector(".project-head").textContent.trim(), left: node.getBoundingClientRect().left,
          right: node.getBoundingClientRect().right, top: node.getBoundingClientRect().top, bottom: node.getBoundingClientRect().bottom}))"""
        reach = """() => Math.max(...Array.from(document.querySelectorAll("#project-view *")).filter((node) =>
          node.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})).map((node) => node.getBoundingClientRect().right))"""
        gutter = """() => { const node = document.querySelector("#project-view ul, #project-view .project-detail").getBoundingClientRect(); return [node.left, 390 - node.right]; }"""
        for label, path in (("view", "/project/p00"), ("card", "/project/p00"), ("depth", "/project/p00?sprint=" + "a" * 16),
                            ("folds", "/project/p00?sprint=" + "a" * 16), ("list", "/projects")):
            with self.subTest(label):
                page = self.opened_view(view, 390, 844, path)
                if label == "card":
                    page.click("#project-view .project-row-ask")
                    self.assertEqual(page.evaluate("document.querySelectorAll('#project-view .home-focal').length"), 1)
                if label == "folds":  # the fold and End the sprint opened, Tell the manager opened
                    page.click("#project-view details.sprint-detail > summary")
                    page.click("#project-view details.sprint-more > summary")
                    page.click("#project-view button.tell-open")
                drawn = page.evaluate(PHONE)
                self.assertEqual((drawn["wide"], drawn["body"]), (False, False))
                self.assertEqual(drawn["positioned"], [])
                self.assertTrue(page.evaluate("document.getElementById('project-view').checkVisibility()"))
                # The phone gives the page its own gutter, not the desktop's 48 px, so the column is not a strip.
                self.assertLessEqual(max(page.evaluate(gutter)), 24)
                self.assertLessEqual(page.evaluate(reach), 390)
                sections = page.evaluate(stacked)
                if label in ("view", "card"):
                    self.assertEqual([each["heading"] for each in sections],
                                     ["Needs an answer", "May be stuck", "In progress", "Paused", "Recent outcomes", "Conversations", "1 completed"])
                    self.assertIn(long, page.evaluate("document.getElementById('project-view').textContent"))
                if label == "card":
                    focal = page.evaluate("""() => { const node = document.querySelector("#project-view .home-focal").getBoundingClientRect();
                      const list = document.querySelector("#project-view .home-focal").closest("ul").getBoundingClientRect();
                      return [node.left >= list.left - 1, node.right <= list.right + 1]; }""")
                    self.assertEqual(focal, [True, True])
                if label == "list":
                    self.assertEqual(page.evaluate("document.querySelectorAll('#project-view .home-row').length"), len(view["home"]["projects"]["all"]))
                for above, below in zip(sections, sections[1:]):
                    self.assertLessEqual(above["bottom"], below["top"])
                for each in sections:
                    self.assertTrue(0 <= each["left"] and each["right"] <= 390, each)


class ProjectViewFaultsTest(HomeCase):
    """Faults the review found in a project's view (issue 2844): a card found by its key alone, a stale frame kept on All projects, a check
    line that opens nothing, a Tell box that loses its focus, a shortcut that skips the viewed project, a paused project's words."""
    maxDiff = None

    def test_a_card_is_found_by_its_project_and_key_when_two_projects_share_a_key(self):
        look = repeated_look()
        login_sprint = "c" * 16
        shared = f"question/{login_sprint}/104/0"
        login = question(0, "Which login page keeps the old header?", ["the first", "the second"], "the first",
                         key=shared, project_id="p00", sprint_id=login_sprint, title="Review the new login", issue=104,
                         waiting_since="2026-11-12T08:00:00+00:00")
        twin = question(0, "Does the other project want a dark theme?", ["dark", "light"], "dark",
                        key=shared, project_id="p01", sprint_id="z" * 16, title="Theme", issue=900,
                        waiting_since="2026-11-12T08:00:00+00:00")  # listed after the login card: the last of a key wins a lookup by key alone
        view = with_cards(FIXTURES["project-mixed"](), [look, login, twin])
        self.assertEqual(view["home"]["decisions"]["asked"][login_sprint], shared)
        page = self.opened_view(view, 1440, 900, "/project/p00")
        row = f"#project-view li[data-sprint-id='{login_sprint}']"
        self.assertEqual(page.inner_text(f"{row} .project-row-ask").strip(), login["headline"])
        page.click(f"{row} .project-row-ask")
        opened = page.evaluate("""() => Array.from(document.querySelectorAll('#project-view .home-focal')).map((node) => ({
          key: node.dataset.key, options: Array.from(node.querySelectorAll('.opt .ot')).map((o) => o.textContent.trim())}))""")
        self.assertEqual(opened, [{"key": shared, "options": login["questions"][0]["options"]}])

    def test_all_projects_leaves_no_card_open_so_a_later_frame_reaches_home(self):
        look, login_sprint = repeated_look(), "c" * 16
        login = question(0, "Which login page keeps the old header?", ["the first", "the second"], "the first",
                         key=f"question/{login_sprint}/104/0", project_id="p00", sprint_id=login_sprint,
                         title="Review the new login", issue=104, waiting_since="2026-11-12T08:00:00+00:00")
        view = with_cards(FIXTURES["project-mixed"](), [look, login])
        order = view["home"]["decisions"]["order"]
        self.assertEqual(len(order), 2)
        first = next(item for item in view["inbox"]["open"] if item["key"] == order[0])
        page = self.opened_view(view, 1440, 900, "/project/p00")
        page.click(f"#project-view li[data-sprint-id='{first['sprint_id']}'] .project-row-ask")
        self.assertEqual(page.evaluate("document.querySelectorAll('#project-view .home-focal').length"), 1)
        page.click("#project-view .project-back")
        page.wait_for_function("() => location.pathname === '/projects'")
        # The first decision is answered elsewhere while the owner reads All projects; the next frame no longer holds it.
        page.evaluate("(view) => window.__step({ frame: view })", later_frame(view, order[1:], order[0]))
        page.evaluate(SETTLE)
        page.click("#project-view .project-back")
        page.wait_for_function("() => location.pathname === '/'")
        self.assertEqual(page.evaluate(FOCAL), [order[1]])
        self.assertEqual(page.inner_text("#home-for-you"), "For you \u00b7 1")  # the old frame still held both

    def test_a_check_line_in_a_sprints_detail_is_a_plain_line_since_no_card_can_open_there(self):
        view = FIXTURES["project-mixed"]()
        sprint = next(s for s in view["entries"][0]["sprints"] if s["sprint_id"] == "a" * 16)
        sprint["checks"] = [{"project_id": "p00", "key": "p00/manual-check/100", "issue": 100, "question": "Is the list easy to read?",
                             "text": "Check: is the list easy to read?"}]  # a held check's card is no decision: Home never draws it
        page = self.opened_view(view, 1440, 900, "/project/p00?sprint=" + "a" * 16)
        self.assertEqual(page.evaluate("document.querySelectorAll('#project-view .sprint-check').length"), 0)
        # The held check's line is a technical record: it sits in the closed Details fold (issue 2865).
        self.assertIn("easy to read", page.text_content("#project-view details.sprint-detail .sprint-checks"))

    def test_a_failed_check_draws_no_your_check_line_under_its_sprint_and_a_held_check_still_does(self):
        view = FIXTURES["project-mixed"]()
        sprint = next(s for s in view["entries"][0]["sprints"] if s["sprint_id"] == "a" * 16)
        sprint["checks"] = [
            {"project_id": "p00", "key": "p00/k12", "issue": 12, "question": "Did the build pass on the server?",
             "text": "Check: did the build pass on the server?", "decision": False},  # a failed check, as the view publishes it (issue 2892)
            {"project_id": "p00", "key": "p00/manual-check/100", "issue": 100, "question": "Is the list easy to read?",
             "text": "Check: is the list easy to read?"}]
        page = self.opened_view(view, 1440, 900, "/project/p00?sprint=" + "a" * 16)
        words = page.text_content("#project-view details.sprint-detail .sprint-checks")
        self.assertIn("easy to read", words)
        self.assertNotIn("build pass", words)

    def test_a_words_box_keeps_its_focus_and_selection_when_a_frame_arrives(self):
        view = FIXTURES["project-mixed"]()
        page = self.opened_view(view, 1440, 900, "/project/p00?sprint=" + "a" * 16)
        page.click("#project-view button.tell-open")
        page.fill("#project-view textarea.tell", "keep these words")
        page.evaluate("() => document.querySelector('#project-view textarea.tell').setSelectionRange(5, 10)")
        page.evaluate("(frame) => window.__step({ frame })", json.loads(encode_view(view)))
        page.evaluate(SETTLE)
        self.assertEqual(page.evaluate("""() => { const area = document.querySelector('#project-view textarea.tell');
          return {focused: document.activeElement === area, value: area.value, start: area.selectionStart, end: area.selectionEnd}; }"""),
                         {"focused": True, "value": "keep these words", "start": 5, "end": 10})

    def test_the_new_goal_shortcut_selects_the_viewed_project_as_its_button_does(self):
        view = FIXTURES["project-mixed"]()
        self.assertEqual(view["recent_projects"][0], "p01")  # unasked, the box would choose p01
        for address in ("/project/p00", "/project/p00?sprint=" + "a" * 16):
            with self.subTest(address):
                page = self.opened_view(view, 1440, 900, address)
                page.evaluate("() => document.activeElement && document.activeElement.blur()")
                page.keyboard.press("g")
                self.assertEqual(page.evaluate("""() => Array.from(document.querySelectorAll("#goal .goal-project[aria-pressed='true']")).map((b) => b.textContent)"""),
                                 ["p00"])

    def test_a_project_with_only_a_paused_sprint_reads_paused_in_all_as_on_home(self):
        view = FIXTURES["project-mixed"]()
        for listing in (view["home"]["projects"]["active"], view["home"]["projects"]["all"]):
            row = next(each for each in listing if each["project_id"] == "p00")
            row.update(state="paused", text="1 paused")  # the console's own words for it: Home's page words a lone pause "Paused"
        row = next(each for each in view["home"]["projects"]["active"] if each["project_id"] == "p00")
        row["counts"] = {"paused": 1}
        words = "(root) => document.querySelector(`${root} .home-row[href='/project/p00'] .home-row-state`).textContent.trim()"
        on_home = self.opened_view(view, 1440, 900).evaluate(words, "#home-rows")
        listed = self.opened_view(view, 1440, 900, "/projects").evaluate(words, "#project-view")
        self.assertEqual((on_home, listed), ("Paused", "Paused"))
