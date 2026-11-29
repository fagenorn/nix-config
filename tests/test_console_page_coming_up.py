"""The desk page draws a card that is not ready as one quiet line that opens to its reason and answers."""
import unittest

from agent_tools.console import service

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_guest_page import harness
from .test_console_page import (
    ANSWERABLE, PAGE, SENT_TEXT, START, check_item, frame, full, has_class, nodes, render, visible)

TIER = "integration"
NOT_READY = "Not ready yet; the .NET sprint will tell you."
REASON = "Read the hourly rows after the migration."
LATER = check_item("owner/p00#31/9002", "manual-check", project_id="owner/p00", issue=31, url="https://github.com/owner/p00/issues/31#issuecomment-9002",
                   headline="Do the hourly rows look right?", question="Do the hourly rows look right?",
                   detail=REASON, check_id="c1", reading="the hourly rows", missing_pictures=["after.png"],
                   not_ready={"text": NOT_READY, "issues": [40]})
VIEW = {**frame([ANSWERABLE]), "inbox": {"open": [ANSWERABLE], "answered": [], "coming_up": [LATER]}}
KEY = "coming:owner/p00#owner/p00#31/9002"


def lines(snap: dict) -> list:
    return [n for n in nodes(snap["inbox"]) if n["tag"] == "details" and has_class(n, "coming")]


class PageComingUpTest(unittest.TestCase):
    def test_a_not_ready_card_is_one_quiet_line_that_opens_to_its_reason_and_answers(self) -> None:
        closed, opened = render([START, {"frame": VIEW}, {"snapshot": True}, {"open": KEY}, {"snapshot": True}])
        self.assertEqual(len([n for n in nodes(closed["inbox"]) if has_class(n, "card")]), 1)
        (line,) = lines(closed)
        self.assertEqual(line["key"], KEY)
        self.assertFalse(line["open"])
        (summary,) = [c for c in line["children"] if c["tag"] == "summary"]
        self.assertTrue(full(summary).startswith("Coming up:"))
        self.assertTrue(full(summary).endswith(NOT_READY))
        self.assertIn("Do the hourly rows look right?", full(summary))
        (shown,) = lines(opened)
        self.assertTrue(shown["open"])
        body = [c for n in shown["children"] if n["tag"] != "summary" for c in visible(n)]
        self.assertIn(REASON, [n["text"] for n in body], "the reason shows after the one tap")
        self.assertIn("Reading: the hourly rows", [n["text"] for n in body])
        self.assertIn("after.png was not found on this host.", [n["text"] for n in body])
        self.assertTrue([n for n in body if n["tag"] == "button"], "the answer controls show after the one tap")
        self.assertEqual([n["tag"] for n in body if n["tag"] == "a"], ["a"], "the tracker link is in the line")

    def test_a_frame_that_still_shows_the_item_not_ready_takes_back_its_sent_answer(self) -> None:
        sent, again = render([START, {"frame": VIEW}, {"open": KEY}, {"click": "ans-passed"}, {"clock": 5000},
                              {"snapshot": True}, {"frame": VIEW}, {"snapshot": True}])
        self.assertIn(SENT_TEXT, full(sent["inbox"]))
        self.assertNotIn(SENT_TEXT, full(again["inbox"]))
        self.assertIn("ans-passed", [n["cls"].split()[0] for n in visible(lines(again)[0]) if n["tag"] == "button"])

    def test_a_guest_sees_the_same_single_line_and_no_waiting_row_for_it(self) -> None:
        snap = harness([START, {"frame": VIEW}, {"snapshot": "page"}], service.GUEST_PAGE)[-1]
        (line,) = lines(snap)
        (summary,) = [c for c in line["children"] if c["tag"] == "summary"]
        self.assertTrue(full(summary).startswith("Coming up:"))
        self.assertTrue(full(summary).endswith(NOT_READY))
        self.assertEqual(len([n for n in nodes(snap["inbox"]) if has_class(n, "guest-item")]), 1)
        self.assertEqual([n for n in nodes(line) if n["tag"] in ("button", "input", "textarea", "select")], [])
        self.assertEqual([n for n in nodes(line) if n["tag"] == "a"], [], "no owner action link for a guest")

    def test_at_a_phone_width_the_question_shows_first_and_the_reason_wraps_instead_of_being_cut(self) -> None:
        try:
            from playwright.sync_api import Error, sync_playwright
        except ImportError:
            self.skipTest("playwright is not installed")
        long_reason = "Not ready yet; the Keep the importer fast sprint will tell you."
        later = {**LATER, "not_ready": {"text": long_reason, "issues": [40]}}
        view = {**VIEW, "inbox": {**VIEW["inbox"], "coming_up": [later]}}
        fakes = (
            "window.EventSource = class { constructor() { window.__src = this; this.l = {}; }"
            " addEventListener(name, fn) { this.l[name] = fn; } close() {} };"
            "window.fetch = () => Promise.resolve(new Response(null, {status: 204}));")
        measure = """() => {
          const box = (el) => { const r = el.getBoundingClientRect(); return {top: r.top, width: r.width, cut: el.scrollWidth > el.clientWidth}; };
          const summary = document.querySelector('#inbox details.coming > summary');
          return {head: box(summary.querySelector('b')), reason: box(summary.querySelector('span')), line: box(summary)};
        }"""
        html = PAGE.read_text(encoding="utf-8").replace("__CONSOLE_TOKEN__", "t")
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"])
            except Error as err:
                self.skipTest(f"no Chromium to launch: {err}")
            try:
                page = browser.new_page(viewport={"width": 390, "height": 900})
                page.add_init_script(fakes)
                page.route("http://console.test/", lambda route: route.fulfill(body=html, content_type="text/html"))
                page.goto("http://console.test/")
                page.evaluate("(f) => window.__src.l.view({data: JSON.stringify(f)})", view)
                got = page.evaluate(measure)
            finally:
                browser.close()
        self.assertGreater(got["head"]["width"], 100, "the Coming up question has room")
        self.assertFalse(got["head"]["cut"], "the Coming up question is not cut")
        self.assertFalse(got["reason"]["cut"], "the reason wraps instead of being cut")
        self.assertGreater(got["reason"]["top"], got["head"]["top"], "the reason wraps under the question")


if __name__ == "__main__":
    unittest.main()
