"""The goal box's count, its over-the-limit Send and its refusal that survives closing the box (#1214)."""

import base64
import json
import os
import re
import unittest
from unittest import mock

from agent_tools.console import manager, pictures, sprints
from agent_tools.console.event_log import GOAL_STATED

from . import console_test_support as support
from . import test_console_pictures as pics
from .test_console_questions import JSON
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)
from .test_console_controls import CONSOLE_URL, PAGE, PAGE_STUBS, SETTLE, served
from .test_console_page import (
    A, ANSWERABLE, B, BRIEF, F3, FILLED, GOAL_ASK_FRAME, GOAL_FRAME, NOW_MS, SPRINT, START, box_open, full,
    goal_fail, goal_named, goals, has_class, nodes, render, with_class, with_sprints)

MANY_FRAME = {**GOAL_FRAME, "recent_projects": [f"owner/project-{i:02d}" for i in range(25)]}


def box_children(snap: dict) -> list[str]:
    """The `cls` of each direct child of the single goal-box node, in order."""
    (box,) = goal_named(snap, "goal-box")
    return [child["cls"] for child in box["children"]]


REFUSED = {"status": 409, "text": "this project is not registered\n"}
REFUSED_LINE = "Could not send: this project is not registered"


class GoalRefusalTest(unittest.TestCase):
    def test_a_refusal_survives_closing_and_reopening_the_box(self):
        closes = ({"key": "Escape"}, {"click": "goal-cancel"})
        for close in closes:
            with self.subTest(close=close):
                refused, closed, reopened, edited = render([
                    START, {"frame": GOAL_FRAME}, {"key": "g"},
                    {"input": {"cls": "goal-text", "value": "make it resumable"}},
                    {"respond": REFUSED}, {"click": "goal-send"}, {"snapshot": True},
                    close, {"snapshot": True},
                    {"key": "g"}, {"snapshot": True},
                    {"input": {"cls": "goal-text", "value": "make it fast"}}, {"snapshot": True},
                ])
                self.assertEqual(goal_fail(refused), [REFUSED_LINE])
                self.assertIs(box_open(closed), False)
                self.assertEqual(goal_fail(reopened), [REFUSED_LINE])
                (text,) = goal_named(reopened, "goal-text")
                self.assertEqual(text["value"], "make it resumable")
                self.assertEqual(goal_fail(edited), [])

    def test_the_refusal_sits_above_the_project_choice(self):
        (snap,) = render([
            START, {"frame": GOAL_FRAME}, {"key": "g"},
            {"input": {"cls": "goal-text", "value": "make it resumable"}},
            {"respond": REFUSED}, {"click": "goal-send"}, {"snapshot": True},
        ])
        kids = [cls.split() for cls in box_children(snap)]
        status = next(i for i, c in enumerate(kids) if "goal-status" in c)
        choice = next(i for i, c in enumerate(kids) if "goal-filter" in c)
        self.assertLess(status, choice)
        (box,) = goal_named(snap, "goal-box")
        held = box["children"][status]
        (fail,) = [n for n in nodes(held) if has_class(n, "fail")]
        self.assertEqual(full(fail), REFUSED_LINE)


def count_of(snap: dict) -> dict:
    """The single goal-count node of a snapshot."""
    (node,) = goal_named(snap, "goal-count")
    return node


def hint_of(snap: dict) -> str:
    (node,) = goal_named(snap, "goal-hint")
    return full(node)


def send_of(snap: dict) -> dict:
    (node,) = goal_named(snap, "goal-send")
    return node


def typed(text: str) -> list:
    return [START, {"frame": GOAL_FRAME}, {"key": "g"},
            {"input": {"cls": "goal-text", "value": text}}]


class GoalCountTest(unittest.TestCase):
    def test_the_count_sits_in_the_field_and_the_box_has_no_count_line(self):
        (snap,) = render([START, {"frame": GOAL_FRAME}, {"key": "g"}, {"snapshot": True}])
        (field,) = goal_named(snap, "goal-in")
        self.assertIn("goal-count", [c["cls"].split()[0] for c in field["children"]])
        (box,) = goal_named(snap, "goal-box")
        self.assertEqual([c.split()[0] for c in box_children(snap)],
                         ["goal-status", "goal-pictures", "goal-filter", "goal-projects", "goal-act"])
        self.assertEqual([n for n in nodes(box) if has_class(n, "goal-count")], [])

    def test_the_count_stays_silent_until_near_the_limit_then_changes_tone_over_it(self):
        cases = (
            (0, {"goal-count"}, ""),
            (1800, {"goal-count"}, ""),
            (1801, {"goal-count"}, "1801 / 2000"),
            (2000, {"goal-count"}, "2000 / 2000"),
            (2001, {"goal-count", "over"}, "2001 / 2000"),
        )
        steps = [START, {"frame": GOAL_FRAME}, {"key": "g"}]
        for n, _, _ in cases:
            steps += [{"input": {"cls": "goal-text", "value": "x" * n}}, {"snapshot": True}]
        snaps = render(steps)
        for (n, classes, text), snap in zip(cases, snaps, strict=True):
            with self.subTest(n=n):
                self.assertEqual(set(count_of(snap)["cls"].split()), classes)
                self.assertEqual(full(count_of(snap)), text)

    def test_over_the_limit_send_is_unavailable_and_one_hint_says_how_much_to_cut(self):
        cases = ((1900, "", None), (2000, "", None), (2001, "Cut 1 character to send", "true"),
                 (2100, "Cut 100 characters to send", "true"))
        steps = [START, {"frame": GOAL_FRAME}, {"key": "g"}]
        for n, _, _ in cases:
            steps += [{"input": {"cls": "goal-text", "value": "x" * n}}, {"snapshot": True}]
        for (n, hint, unavailable), snap in zip(cases, render(steps), strict=True):
            with self.subTest(n=n):
                self.assertEqual(hint_of(snap), hint)
                self.assertEqual(send_of(snap)["aria_disabled"], unavailable)
                self.assertIs(send_of(snap)["disabled"], False)
                self.assertEqual(goal_fail(snap), [])

    def test_the_count_matches_the_services_count(self):
        texts = (
            "  " + "\u00e9" * 1900 + "  ",
            "\n\t " + "x" * 1900 + " \u3000",
            "\u00a0" + "na\u00efve " * 301 + "\u00a0",
            "e\u0301" * 1900,
            "\U0001F680" * 1900,
            " \x1f" + "g" * 1900 + "\x85 ",
            "\ufeff" + "g" * 1900,
            "\U0001F680" * 2001,
        )
        for text in texts:
            with self.subTest(text=text.strip()[:6], length=len(text)):
                (snap,) = render(typed(text) + [{"snapshot": True}])
                shown = re.match(r"(\d+) / 2000", full(count_of(snap)))
                self.assertEqual(int(shown[1]), len(text.strip()))

    def test_make_it_a_goal_recounts_a_box_that_is_already_open(self):
        text = "w" * 1900
        (snap,) = render([
            START, {"frame": GOAL_ASK_FRAME}, {"click": "thread-open"}, {"key": "g"},
            {"input": {"cls": "goal-text", "value": text}},
            {"click": "ask-goal"}, {"snapshot": True}])
        (field,) = goal_named(snap, "goal-text")
        self.assertEqual(field["value"], FILLED)
        self.assertEqual(full(count_of(snap)), "")

    def test_the_page_never_sends_what_the_service_refuses_and_says_nothing_red(self):
        kept = "\x1f" + "x" * 2000 + "\x1f"
        (snap,) = render(typed(kept) + [{"click": "goal-send"}, {"snapshot": True}])
        self.assertEqual(goal_fail(snap), [])
        (post,) = goals(snap)
        self.assertEqual(json.loads(post["body"])["goal"], kept)
        for label, text in (("emoji", "\U0001F680" * 2001), ("edge", "x" * 2001)):
            with self.subTest(label):
                (snap,) = render(typed(text) + [{"click": "goal-send"}, {"snapshot": True}])
                self.assertEqual(goal_fail(snap), [])
                self.assertEqual(goals(snap), [])
                self.assertEqual(hint_of(snap), "Cut 1 character to send")
                (box,) = goal_named(snap, "goal-box")
                self.assertEqual([n for n in nodes(box) if has_class(n, "fail")], [])
        with self.subTest("posted at the edge"):
            (snap,) = render(typed("x" * 2000 + "   ") + [{"click": "goal-send"}, {"snapshot": True}])
            self.assertEqual(goal_fail(snap), [])
            self.assertEqual(len(goals(snap)), 1)

    def test_the_count_follows_each_edit_and_a_sent_goal_clears_it(self):
        snaps = render([
            START, {"frame": GOAL_FRAME}, {"key": "g"},
            {"input": {"cls": "goal-text", "value": "x" * 1900}}, {"snapshot": True},
            {"input": {"cls": "goal-text", "value": "x" * 2100}}, {"snapshot": True},
            {"input": {"cls": "goal-text", "value": "x" * 1950}}, {"snapshot": True},
            {"frame": GOAL_FRAME}, {"snapshot": True},
            {"key": "Escape"}, {"key": "g"}, {"snapshot": True},
            {"click": "goal-send"}, {"snapshot": True},
        ])
        self.assertEqual([full(count_of(s)) for s in snaps],
                         ["1900 / 2000", "2100 / 2000", "1950 / 2000", "1950 / 2000",
                          "1950 / 2000", ""])
        self.assertEqual([send_of(s)["aria_disabled"] for s in snaps[:5]],
                         [None, "true", None, None, None])
        self.assertIs(box_open(snaps[5]), False)

    def test_an_over_long_paste_keeps_the_text_and_the_box(self):
        pasted, sent = render(typed("x" * 2100) + [
            {"snapshot": True}, {"click": "goal-send"}, {"snapshot": True}])
        self.assertEqual(full(count_of(pasted)), "2100 / 2000")
        self.assertIn("over", count_of(pasted)["cls"].split())
        self.assertEqual(goal_fail(sent), [])
        self.assertEqual(goals(sent), [])
        (text,) = goal_named(sent, "goal-text")
        self.assertEqual(text["value"], "x" * 2100)
        self.assertTrue(box_open(sent))


class GoalPlaceTest(unittest.TestCase):
    def test_the_box_never_stays_open_beside_a_header_panel(self):
        frame = {**GOAL_FRAME, "capacity": F3["capacity"]}
        cases = (
            ("the picker open, then Accounts", [{"key": "g"}, {"click": "cap"}], False, True),
            ("Accounts open, then the field focused", [{"click": "cap"}, {"focus_on": "goal-text"}],
             True, False),
        )
        for label, moves, picker, accounts in cases:
            with self.subTest(label):
                (snap,) = render([START, {"frame": frame}, *moves, {"snapshot": True}])
                self.assertIs(box_open(snap), picker)
                self.assertIs(snap["accounts"]["hidden"], not accounts)

    def test_the_field_at_rest_holds_three_lines_in_the_stylesheet(self):
        css = PAGE.read_text(encoding="utf-8")
        (rule,) = re.findall(r"\n\.goal-in \.goal-text \{([^}]*)\}", css)
        px = {k: float(v) for k, v in re.findall(r"(?<![\w-])([a-z-]*height|padding): ?([\d.]+)px", rule)}
        (line,) = re.findall(r"line-height: ([\d.]+)px", rule)
        self.assertEqual(px["height"], px["min-height"])
        content = px["min-height"] - 2 * px["padding"]
        self.assertGreaterEqual(content, 3 * float(line))


class GoalRefusalChromiumTest(unittest.TestCase):
    def chromium(self):
        """A launched Chromium; the test is skipped when playwright or Chromium is missing."""
        try:
            from playwright.sync_api import Error, sync_playwright
        except ImportError:
            self.skipTest("playwright is not installed")
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        try:
            browser = pw.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"])
        except Error as err:
            self.skipTest(f"no Chromium to launch: {err}")
        self.addCleanup(browser.close)
        return browser

    def test_a_refusal_is_on_screen_in_the_box_and_again_after_a_reopen(self):
        browser = self.chromium()
        measure = """() => {
          const box = document.querySelector(".goal-box");
          const fail = document.querySelector(".goal-box .goal-status .fail");
          if (box === null || fail === null) return { box: box !== null, fail: false };
          const b = box.getBoundingClientRect(), f = fail.getBoundingClientRect();
          const hit = document.elementFromPoint(f.left + f.width / 2, f.top + f.height / 2);
          return { box: true, fail: true, text: fail.textContent.trim(),
                   shown: fail.getClientRects().length > 0 && f.width > 0 && f.height > 0
                          && getComputedStyle(fail).visibility !== "hidden",
                   inBox: f.top >= b.top && f.bottom <= b.bottom && f.left >= b.left && f.right <= b.right,
                   inViewport: f.top >= 0 && f.bottom <= innerHeight && f.left >= 0 && f.right <= innerWidth,
                   topmost: hit !== null && (hit === fail || fail.contains(hit)),
                   value: document.querySelector("textarea.goal-text").value };
        }"""
        step = "(step) => window.__step(step)"
        for width in (1440, 480):
            with self.subTest(width=width):
                page = browser.new_page(viewport={"width": width, "height": 900})
                errors = []
                page.on("pageerror", lambda err: errors.append(str(err)))
                page.route(f"{CONSOLE_URL}/**", served)
                page.add_init_script(PAGE_STUBS)
                page.clock.set_fixed_time(NOW_MS)
                page.goto(CONSOLE_URL + "/")
                page.evaluate(SETTLE)
                page.evaluate(step, {"frame": MANY_FRAME})
                page.evaluate(SETTLE)
                page.focus("textarea.goal-text")
                page.evaluate(SETTLE)
                for move in ({"input": {"cls": "goal-text", "value": "make it resumable"}},
                             {"respond": REFUSED}, {"click": "goal-send"}):
                    page.evaluate(step, move)
                    page.evaluate(SETTLE)
                refused = page.evaluate(measure)
                page.evaluate(step, {"key": "Escape"})
                page.evaluate(SETTLE)
                page.evaluate(step, {"key": "g"})
                page.evaluate(SETTLE)
                reopened = page.evaluate(measure)
                page.close()
                for label, state in (("refused", refused), ("reopened", reopened)):
                    with self.subTest(label):
                        self.assertEqual(state["text"], REFUSED_LINE)
                        for check in ("shown", "inBox", "inViewport", "topmost"):
                            self.assertTrue(state[check], check)
                        self.assertEqual(state["value"], "make it resumable")
                self.assertEqual(errors, [])

    def test_over_the_limit_nothing_moves_and_the_hint_sits_beside_send(self):
        browser = self.chromium()
        measure = """() => {
          const r = (sel) => { const b = document.querySelector(sel).getBoundingClientRect();
            return { left: b.left, right: b.right, top: b.top, bottom: b.bottom,
                     width: b.width, height: b.height }; };
          const shown = (sel) => { const n = document.querySelector(sel);
            return n.getClientRects().length > 0 && getComputedStyle(n).visibility !== "hidden"; };
          return { box: r(".goal-box"), field: r(".goal-in"), text: r("textarea.goal-text"),
                   send: r("button.goal-send"), hint: r(".goal-hint"), count: r(".goal-count"),
                   countShown: shown(".goal-count"), fails: document.querySelectorAll(".goal-box .fail").length,
                   color: getComputedStyle(document.querySelector(".goal-count")).color,
                   sendAria: document.querySelector("button.goal-send").getAttribute("aria-disabled"),
                   value: document.querySelector("textarea.goal-text").value.length,
                   scroll: document.documentElement.scrollWidth, inner: innerWidth };
        }"""
        for width in (1440, 480):
            with self.subTest(width=width):
                page = browser.new_page(viewport={"width": width, "height": 900})
                errors = []
                page.on("pageerror", lambda err: errors.append(str(err)))
                page.route(f"{CONSOLE_URL}/**", served)
                page.add_init_script(PAGE_STUBS)
                page.clock.set_fixed_time(NOW_MS)
                page.goto(CONSOLE_URL + "/")
                page.evaluate(SETTLE)
                page.evaluate("(step) => window.__step(step)", {"frame": MANY_FRAME})
                page.evaluate(SETTLE)
                page.focus("textarea.goal-text")
                page.evaluate(SETTLE)
                seen = {}
                for n in (1800, 1900, 2100):
                    page.evaluate("(step) => window.__step(step)",
                                  {"input": {"cls": "goal-text", "value": "x" * n}})
                    page.evaluate(SETTLE)
                    seen[n] = page.evaluate(measure)
                page.evaluate("(step) => window.__step(step)", {"click": "goal-send"})
                page.evaluate(SETTLE)
                after = page.evaluate(measure)
                page.close()
                quiet, near, over = seen[1800], seen[1900], seen[2100]
                self.assertFalse(quiet["countShown"] and quiet["count"]["width"] > 0)
                for state in (near, over):
                    for part in ("box", "field", "text", "send"):
                        self.assertEqual(state[part], quiet[part], part)
                    self.assertEqual(state["scroll"], state["inner"])
                c, f, t = over["count"], over["field"], over["text"]
                self.assertTrue(over["countShown"])
                self.assertLessEqual(c["right"], f["right"])
                self.assertLessEqual(c["bottom"], f["bottom"])
                self.assertGreaterEqual(c["top"], t["bottom"])
                self.assertNotEqual(over["color"], near["color"])
                self.assertEqual(near["sendAria"], None)
                self.assertEqual(over["sendAria"], "true")
                h, s = over["hint"], over["send"]
                self.assertGreater(h["width"], 0)
                self.assertGreaterEqual(h["left"], s["right"])
                self.assertLess(abs((h["top"] + h["bottom"]) / 2 - (s["top"] + s["bottom"]) / 2), 4)
                self.assertLessEqual(h["right"], over["box"]["right"])
                self.assertEqual(over["fails"], 0)
                self.assertEqual(after["fails"], 0)
                self.assertEqual(after["value"], 2100)
                self.assertEqual(after["box"], over["box"])
                self.assertEqual(errors, [])


class GoalPlaceChromiumTest(unittest.TestCase):
    chromium = GoalRefusalChromiumTest.chromium

    def test_the_box_sits_centred_before_the_headline_three_lines_tall_at_rest(self):
        browser = self.chromium()
        measure = """() => {
          const goal = document.getElementById("goal"), main = document.querySelector("main");
          const text = document.querySelector("textarea.goal-text");
          const g = goal.getBoundingClientRect(), m = main.getBoundingClientRect();
          const cs = getComputedStyle(text);
          const pad = parseFloat(cs.paddingTop) + parseFloat(cs.paddingBottom);
          return { before: goal.nextElementSibling !== null && goal.nextElementSibling.id === "statement",
                   inMain: goal.parentElement === main, inTop: goal.closest("header.top") !== null,
                   gCentre: (g.left + g.right) / 2, mCentre: (m.left + m.right) / 2,
                   gWidth: g.width, mWidth: m.width, shown: g.width > 0 && g.height > 0,
                   content: text.clientHeight - pad, line: parseFloat(cs.lineHeight),
                   scroll: document.documentElement.scrollWidth, inner: innerWidth };
        }"""
        for width in (1440, 480):
            with self.subTest(width=width):
                page = browser.new_page(viewport={"width": width, "height": 900})
                errors = []
                page.on("pageerror", lambda err: errors.append(str(err)))
                page.route(f"{CONSOLE_URL}/**", served)
                page.add_init_script(PAGE_STUBS)
                page.clock.set_fixed_time(NOW_MS)
                page.goto(CONSOLE_URL + "/")
                page.evaluate(SETTLE)
                page.evaluate("(step) => window.__step(step)", {"frame": MANY_FRAME})
                page.evaluate(SETTLE)
                seen = page.evaluate(measure)
                page.close()
                self.assertTrue(seen["shown"])
                self.assertTrue(seen["before"])
                self.assertTrue(seen["inMain"])
                self.assertFalse(seen["inTop"])
                self.assertAlmostEqual(seen["gCentre"], seen["mCentre"], delta=1)
                self.assertAlmostEqual(seen["gWidth"], min(seen["mWidth"], 720), delta=1)
                self.assertGreaterEqual(seen["content"], 3 * seen["line"])
                self.assertEqual(seen["scroll"], seen["inner"])
                self.assertEqual(errors, [])

    def test_the_box_grows_while_typing_and_stops_at_its_cap(self):
        browser = self.chromium()
        measure = """() => {
          const t = document.querySelector("textarea.goal-text");
          return { height: t.getBoundingClientRect().height, scroll: t.scrollHeight,
                   client: t.clientHeight, cap: parseFloat(getComputedStyle(t).maxHeight),
                   line: parseFloat(getComputedStyle(t).lineHeight) };
        }"""
        step = "(step) => window.__step(step)"
        six = "\n".join(f"line {i}" for i in range(1, 7))
        for width in (1440, 480):
            with self.subTest(width=width):
                page = browser.new_page(viewport={"width": width, "height": 900})
                errors = []
                page.on("pageerror", lambda err: errors.append(str(err)))
                page.route(f"{CONSOLE_URL}/**", served)
                page.add_init_script(PAGE_STUBS)
                page.clock.set_fixed_time(NOW_MS)
                page.goto(CONSOLE_URL + "/")
                page.evaluate(SETTLE)
                page.evaluate(step, {"frame": MANY_FRAME})
                page.evaluate(SETTLE)
                rest = page.evaluate(measure)
                for move in ({"key": "g"}, {"input": {"cls": "goal-text", "value": six}}):
                    page.evaluate(step, move)
                    page.evaluate(SETTLE)
                grown = page.evaluate(measure)
                page.evaluate(step, {"frame": MANY_FRAME})
                page.evaluate(SETTLE)
                redrawn = page.evaluate(measure)
                page.evaluate(step, {"input": {"cls": "goal-text", "value": "x" * 1800}})
                page.evaluate(SETTLE)
                capped = page.evaluate(measure)
                page.evaluate(step, {"input": {"cls": "goal-text", "value": ""}})
                page.evaluate(SETTLE)
                cleared = page.evaluate(measure)
                page.close()
                self.assertGreater(grown["height"], rest["height"])
                self.assertEqual(grown["scroll"], grown["client"])
                self.assertEqual(redrawn["height"], grown["height"])
                self.assertGreater(capped["cap"], grown["height"])
                self.assertGreaterEqual(capped["cap"], 8 * capped["line"])
                self.assertEqual(capped["height"], capped["cap"])
                self.assertGreater(capped["scroll"], capped["client"])
                self.assertEqual(cleared["height"], rest["height"])
                self.assertEqual(errors, [])

    def test_a_resize_refits_the_height_to_the_rewrapped_text(self):
        browser = self.chromium()
        measure = """() => {
          const t = document.querySelector("textarea.goal-text");
          return { height: t.getBoundingClientRect().height, scroll: t.scrollHeight, client: t.clientHeight,
                   cap: parseFloat(getComputedStyle(t).maxHeight) };
        }"""
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.route(f"{CONSOLE_URL}/**", served)
        page.add_init_script(PAGE_STUBS)
        page.clock.set_fixed_time(NOW_MS)
        page.goto(CONSOLE_URL + "/")
        page.evaluate(SETTLE)
        for step in ({"frame": MANY_FRAME}, {"input": {"cls": "goal-text", "value": "W" * 120}}):
            page.evaluate("(step) => window.__step(step)", step)
            page.evaluate(SETTLE)
        wide = page.evaluate(measure)
        page.set_viewport_size({"width": 375, "height": 900})
        # A resize observer is delivered at the next rendered frame, after layout and ahead of paint.
        page.evaluate("new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))")
        page.evaluate(SETTLE)
        narrow = page.evaluate(measure)
        page.close()
        self.assertGreater(narrow["height"], wide["height"])
        self.assertLess(narrow["height"], narrow["cap"])
        self.assertEqual(narrow["scroll"], narrow["client"])
        self.assertEqual(errors, [])

    def test_the_picker_opens_under_the_box_and_the_phone_page_keeps_its_gutter(self):
        browser = self.chromium()
        measure = """() => {
          const bar = document.getElementById("goal").getBoundingClientRect();
          const box = document.querySelector(".goal-box");
          const b = box.getBoundingClientRect();
          const hit = document.elementFromPoint((b.left + b.right) / 2, (b.top + b.bottom) / 2);
          return { barLeft: bar.left, barWidth: bar.width, barBottom: bar.bottom,
                   top: b.top, left: b.left, right: b.right, bottom: b.bottom,
                   covered: hit === null || hit.closest(".goal-box") === null,
                   scroll: document.documentElement.scrollWidth, inner: innerWidth,
                   high: innerHeight };
        }"""
        for width in (1440, 480):
            with self.subTest(width=width):
                page = browser.new_page(viewport={"width": width, "height": 900})
                errors = []
                page.on("pageerror", lambda err: errors.append(str(err)))
                page.route(f"{CONSOLE_URL}/**", served)
                page.add_init_script(PAGE_STUBS)
                page.clock.set_fixed_time(NOW_MS)
                page.goto(CONSOLE_URL + "/")
                page.evaluate(SETTLE)
                page.evaluate("(step) => window.__step(step)", {"frame": MANY_FRAME})
                page.evaluate(SETTLE)
                page.evaluate("(step) => window.__step(step)", {"key": "g"})
                page.evaluate(SETTLE)
                seen = page.evaluate(measure)
                page.close()
                self.assertAlmostEqual(seen["top"], seen["barBottom"] + 6, delta=1)
                self.assertAlmostEqual(seen["left"], seen["barLeft"], delta=1)
                self.assertFalse(seen["covered"])
                self.assertLessEqual(seen["right"], seen["inner"])
                self.assertLessEqual(seen["bottom"], seen["high"])
                if width == 480:
                    self.assertAlmostEqual(seen["barWidth"], seen["inner"] - 32, delta=1)
                    self.assertAlmostEqual(seen["barLeft"], 16, delta=1)
                self.assertEqual(seen["scroll"], seen["inner"])
                self.assertEqual(errors, [])


class GoalPictureRefusalTest(pics.PictureCase):
    def post_goal(self, svc, goal_pictures, goal="make the importer resumable"):
        body = {"project_id": "owner/p01", "goal": goal,
                "pictures": [base64.b64encode(data).decode() for data in goal_pictures]}
        return support.post_page(svc.address, "/api/goal", self.own(svc, **JSON), json.dumps(body).encode())

    def test_a_goal_with_a_bad_picture_is_refused_with_its_reason_and_stores_nothing(self):
        svc = self.open()
        refusals = [
            ("a JPEG", [pics.PIXEL, support.JPEG], f"picture 2: {pictures.SIGNATURE_WRONG}"),
            ("a PNG cut after its header", [pics.PIXEL, pics.PIXEL[:33]],
             f"picture 2: {pictures.INCOMPLETE}"),
            ("a PNG cut before its end", [pics.PIXEL[:-12]], f"picture 1: {pictures.INCOMPLETE}"),
            ("over 2 MiB", [pics.padded(pictures.MAX_BYTES + 1)], "picture 1 is over 2 MiB"),
            ("nine pictures", [pics.PIXEL] * 9, "a goal has at most 8 pictures"),
        ]
        for name, goal_pictures, reason in refusals:
            with self.subTest(name):
                status, _, body = self.post_goal(svc, goal_pictures)
                self.assertEqual((status, body), (409, f"{reason}\n".encode()))
                self.assertEqual(self.entries(), [])
                self.assertEqual(self.rows("goal.stated"), [])
                self.assertFalse((self.store.parent / "sprint-secrets").exists()
                                 and os.listdir(self.store.parent / "sprint-secrets"))
        status, _, _ = self.post_goal(svc, [pics.WIDE, pics.PIXEL])
        self.assertEqual(status, 204)
        self.assertEqual(len(self.entries()), 2)
        self.assertEqual(len(self.rows("goal.stated")), 1)

    def test_a_goal_whose_row_fails_to_append_removes_the_pictures_it_wrote_and_keeps_older_ones(self):
        svc = self.open()
        status, _, _ = self.post_goal(svc, [pics.PIXEL])
        self.assertEqual(status, 204)
        kept = self.entries()
        self.assertEqual(len(kept), 1)
        real = svc.log.append

        def failing(events, *args, **kwargs):
            if any(event[0] == GOAL_STATED for event in events):
                raise OSError("the event log is full")
            return real(events, *args, **kwargs)

        with mock.patch.object(svc.log, "append", side_effect=failing):
            status, _, _ = self.post_goal(svc, [pics.PIXEL, pics.WIDE, pics.padded(4096)])
        self.assertEqual(status, 500)
        self.assertEqual(self.entries(), kept)
        self.assertEqual(len(self.rows("goal.stated")), 1)
        self.assertEqual(os.listdir(self.store.parent / "sprint-secrets"),
                         [self.rows("goal.stated")[0][0]["sprint_id"]])

    def test_a_goal_with_two_faults_is_refused_for_the_first_in_order(self):
        svc = self.open()
        default = "make the importer resumable"
        header_goal = "make it resumable\n" + manager.GOAL_PICTURES_HEADER
        refusals = [
            ("header and nine pictures", header_goal, [pics.PIXEL] * 9,
             sprints.GOAL_HOLDS_PICTURES_HEADER),
            ("header and a JPEG", header_goal, [support.JPEG], sprints.GOAL_HOLDS_PICTURES_HEADER),
            ("too long and header", "x" * (sprints.MAX_GOAL_CHARS + 1) + "\n" + manager.GOAL_PICTURES_HEADER,
             [], sprints.TOO_LONG),
            ("nine pictures, one over 2 MiB", default,
             [pics.padded(pictures.MAX_BYTES + 1)] + [pics.PIXEL] * 8, "a goal has at most 8 pictures"),
            ("a JPEG, then one over 2 MiB", default,
             [support.JPEG, pics.padded(pictures.MAX_BYTES + 1)], "picture 2 is over 2 MiB"),
        ]
        for name, goal, goal_pictures, reason in refusals:
            with self.subTest(name):
                status, _, body = self.post_goal(svc, goal_pictures, goal)
                self.assertEqual((status, body), (409, f"{reason}\n".encode()))
                self.assertEqual(self.entries(), [])
                self.assertEqual(self.rows("goal.stated"), [])
                self.assertFalse((self.store.parent / "sprint-secrets").exists()
                                 and os.listdir(self.store.parent / "sprint-secrets"))


class GoalPictureCardTest(unittest.TestCase):
    PICTURES = [{"id": A, "line": "Picture 1 of the goal", "pair": None},
                {"id": B, "line": "Picture 2 of the goal", "pair": None}]
    FRAME = {**with_sprints([{**SPRINT, "goal_pictures": PICTURES}]),
             "inbox": {"open": [BRIEF, ANSWERABLE], "answered": []}}

    def test_the_goals_pictures_show_as_thumbnails_on_the_sprint_and_brief_cards_and_open_the_viewer(self):
        (snap,) = render([START, {"frame": self.FRAME}, {"snapshot": True}])
        (fold,) = [n for n in nodes(snap["projects"]) if has_class(n, "sprint-detail")]
        (brief,) = [n for n in nodes(snap["inbox"]) if n["tag"] == "article" and has_class(n, "brief")]
        (goal_fold,) = [n for n in nodes(brief) if n["tag"] == "details" and has_class(n, "brief-goal")]
        for name, card in (("the sprint fold", fold), ("the brief card's goal fold", goal_fold)):
            with self.subTest(name):
                thumbs = with_class(card, "pic-thumb")
                self.assertEqual([t["key"] for t in thumbs][0][-2:], "/0")
                self.assertEqual([n["alt"] for n in with_class(card, "pic-img")],
                                 [p["line"] for p in self.PICTURES])
                srcs = [n["src"] for n in nodes(card) if n["tag"] == "img"]
                self.assertEqual(len(srcs), 2)
                for src in srcs:
                    self.assertTrue(src.startswith("blob:"), src)
        made = {m["picture"]: m["url"] for m in snap["object_urls"]["made"]}
        for nth in (1, 3):
            with self.subTest(click=nth):
                (opened,) = render([START, {"frame": self.FRAME}, {"click": "pic-thumb", "nth": nth},
                                    {"snapshot": True}])
                self.assertFalse(opened["viewer"]["hidden"])
                (img,) = with_class(opened["viewer"], "viewer-img")
                self.assertEqual(img["src"], made[B])
                (count,) = with_class(opened["viewer"], "viewer-count")
                self.assertEqual(full(count), "2 of 2")


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


class GoalPictureBoxTest(unittest.TestCase):
    PNG = {"type": "image/png", "data": b64(pics.PIXEL)}
    JPEG = {"type": "image/jpeg", "data": b64(support.JPEG), "png": b64(pics.WIDE)}
    BIG = {"type": "image/jpeg", "data": b64(support.JPEG), "png": b64(pics.PIXEL),
           "png_size": pictures.MAX_BYTES + 1}
    BIG_LINE = "That picture is still over 2 MiB as a PNG"

    def test_a_pasted_or_dropped_image_adds_a_removable_preview_and_send_carries_it(self):
        opened = [START, {"frame": GOAL_FRAME}, {"key": "g"},
                  {"input": {"cls": "goal-text", "value": "make it resumable"}}]
        (pasted, dropped, removed, refused, sent) = render([
            *opened,
            {"paste": {"cls": "goal-text", "files": [self.PNG]}}, {"snapshot": True},
            {"drop": {"cls": "goal-box", "files": [self.JPEG]}}, {"snapshot": True},
            {"click": "goal-picture-remove"}, {"snapshot": True},
            {"drop": {"cls": "goal-box", "files": [self.BIG]}}, {"snapshot": True},
            {"click": "goal-send"}, {"snapshot": True},
        ])

        def previews(snap):
            return goal_named(snap, "goal-picture")

        def srcs(snap):
            return [n["src"] for n in goal_named(snap, "goal-picture-img")]

        self.assertEqual(len(previews(pasted)), 1)
        self.assertEqual(len(previews(dropped)), 2)
        self.assertEqual(srcs(dropped), ["blob:console/1", "blob:console/2"])
        (text,) = goal_named(dropped, "goal-text")
        box = goal_named(dropped, "goal-box")[0]
        order = [c["cls"].split()[0] for c in box["children"]]
        self.assertLess(order.index("goal-pictures"), order.index("goal-filter"))
        self.assertEqual(text["value"], "make it resumable")

        self.assertEqual(srcs(removed), ["blob:console/2"])
        self.assertEqual(removed["object_urls"]["revoked"], ["blob:console/1"])

        self.assertEqual(goal_fail(refused), [self.BIG_LINE])
        self.assertEqual(srcs(refused), ["blob:console/2"])
        self.assertEqual(goal_named(refused, "goal-status")[0]["children"][0]["text"], self.BIG_LINE)
        (text,) = goal_named(refused, "goal-text")
        self.assertEqual(text["value"], "make it resumable")

        (post,) = goals(sent)
        body = json.loads(post["body"])
        self.assertEqual(body["pictures"], [b64(pics.WIDE)])
        self.assertEqual(previews(sent), [])
        self.assertIn("blob:console/2", sent["object_urls"]["revoked"])

    HELD = {**JPEG, "held": True}
    OPENED = [START, {"frame": GOAL_FRAME}, {"key": "g"}, {"input": {"cls": "goal-text", "value": "make it resumable"}}]

    def test_send_waits_for_a_picture_still_converting_and_pictures_keep_the_order_added(self):
        (waiting, sent) = render([
            *self.OPENED,
            {"drop": {"cls": "goal-box", "files": [self.HELD]}},
            {"paste": {"cls": "goal-text", "files": [self.PNG]}},
            {"click": "goal-send"}, {"snapshot": True},
            {"release_pictures": True}, {"snapshot": True},
        ])
        self.assertEqual(goals(waiting), [])
        (post,) = goals(sent)
        self.assertEqual(json.loads(post["body"])["pictures"], [b64(pics.WIDE), b64(pics.PIXEL)])
        self.assertEqual(goal_named(sent, "goal-picture"), [])
        (text,) = goal_named(sent, "goal-text")
        self.assertEqual(text["value"], "")

    def test_a_picture_refused_while_send_waits_stops_send_with_its_reason(self):
        unreadable = {"type": "image/jpeg", "data": b64(support.JPEG), "unreadable": True}
        cases = {
            "over 2 MiB": ([{"drop": {"cls": "goal-box", "files": [{**self.BIG, "held": True}]}}],
                           self.BIG_LINE, 0),
            "unreadable": ([{"drop": {"cls": "goal-box", "files": [self.HELD, unreadable]}}],
                           "That picture could not be read", 1),
            "a ninth": ([{"drop": {"cls": "goal-box", "files": [self.HELD]}},
                         {"drop": {"cls": "goal-box", "files": [self.PNG] * 8}}],
                        "A goal has at most 8 pictures", 8),
        }
        for name, (arrange, reason, previews) in cases.items():
            with self.subTest(name):
                (snap,) = render([
                    *self.OPENED, *arrange, {"click": "goal-send"},
                    {"release_pictures": True}, {"snapshot": True},
                ])
                self.assertEqual(goals(snap), [])
                self.assertEqual(goal_fail(snap), [reason])
                self.assertIs(send_of(snap)["disabled"], False)
                (text,) = goal_named(snap, "goal-text")
                self.assertEqual(text["value"], "make it resumable")
                self.assertEqual(len(goal_named(snap, "goal-picture")), previews)

    def test_a_refusal_typed_over_while_send_waits_still_stops_send_with_its_reason(self):
        (snap,) = render([
            *self.OPENED,
            {"drop": {"cls": "goal-box", "files": [{**self.BIG, "held": True}]}},
            {"drop": {"cls": "goal-box", "files": [self.HELD]}},
            {"click": "goal-send"},
            {"release_pictures": True},
            {"input": {"cls": "goal-text", "value": "something else"}},
            {"release_pictures": True}, {"snapshot": True},
        ])
        self.assertEqual(goals(snap), [])
        self.assertEqual(goal_fail(snap), [self.BIG_LINE])
        (text,) = goal_named(snap, "goal-text")
        self.assertEqual(text["value"], "something else")
        self.assertIs(send_of(snap)["disabled"], False)
        self.assertEqual(len(goal_named(snap, "goal-picture")), 1)

    def test_send_sends_the_project_and_text_of_the_press_while_a_picture_converts(self):
        (snap,) = render([
            *self.OPENED,
            {"click": "goal-project", "nth": 1},
            {"drop": {"cls": "goal-box", "files": [self.HELD]}},
            {"click": "goal-send"},
            {"click": "goal-project", "nth": 2},
            {"input": {"cls": "goal-text", "value": "something else"}},
            {"release_pictures": True}, {"snapshot": True},
        ])
        (post,) = goals(snap)
        body = json.loads(post["body"])
        self.assertEqual(body["project_id"], "owner/alpha")
        self.assertEqual(body["goal"], "make it resumable")
        self.assertEqual(body["pictures"], [b64(pics.WIDE)])
        (text,) = goal_named(snap, "goal-text")
        self.assertEqual(text["value"], "something else")

    def test_removing_a_preview_after_send_still_sends_the_pictures_of_the_press(self):
        (snap,) = render([
            *self.OPENED,
            {"paste": {"cls": "goal-text", "files": [self.PNG]}},
            {"drop": {"cls": "goal-box", "files": [self.HELD]}},
            {"click": "goal-send"},
            {"click": "goal-picture-remove", "nth": 0},
            {"release_pictures": True}, {"snapshot": True},
        ])
        (post,) = goals(snap)
        self.assertEqual(json.loads(post["body"])["pictures"], [b64(pics.PIXEL), b64(pics.WIDE)])
        (text,) = goal_named(snap, "goal-text")
        self.assertEqual(text["value"], "make it resumable")
        self.assertEqual([n["src"] for n in goal_named(snap, "goal-picture-img")], ["blob:console/2"])

    def test_a_draft_replaced_while_send_waits_sends_nothing(self):
        (snap,) = render([
            START, {"frame": GOAL_ASK_FRAME}, {"key": "g"},
            {"input": {"cls": "goal-text", "value": "make it resumable"}},
            {"paste": {"cls": "goal-text", "files": [{**self.PNG, "held_read": True}]}},
            {"drop": {"cls": "goal-box", "files": [self.HELD]}},
            {"click": "goal-send"},
            {"click": "thread-open"}, {"click": "ask-goal"},
            # No read is released: Send is free again only if it stopped before reading the pictures' bytes.
            {"release_pictures": True}, {"snapshot": True},
        ])
        self.assertEqual(goals(snap), [])
        self.assertIs(send_of(snap)["disabled"], False)

    def test_a_draft_replaced_while_send_reads_its_pictures_sends_nothing(self):
        (snap,) = render([
            START, {"frame": GOAL_ASK_FRAME}, {"key": "g"},
            {"input": {"cls": "goal-text", "value": "make it resumable"}},
            {"paste": {"cls": "goal-text", "files": [{**self.PNG, "held_read": True}]}},
            {"click": "goal-send"},
            {"click": "thread-open"}, {"click": "ask-goal"},
            {"release_reads": True}, {"snapshot": True},
        ])
        self.assertEqual(goals(snap), [])
        self.assertIs(send_of(snap)["disabled"], False)

    def test_previews_removed_after_send_never_let_the_send_carry_more_than_eight(self):
        (snap,) = render([
            *self.OPENED,
            {"paste": {"cls": "goal-text", "files": [self.PNG] * 7}},
            {"drop": {"cls": "goal-box", "files": [self.HELD, self.PNG, self.PNG, self.PNG]}},
            {"click": "goal-send"},
            {"click": "goal-picture-remove", "nth": 0},
            {"click": "goal-picture-remove", "nth": 0},
            {"click": "goal-picture-remove", "nth": 0},
            {"release_pictures": True}, {"snapshot": True},
        ])
        self.assertEqual(goals(snap), [])
        self.assertIs(send_of(snap)["disabled"], False)
        self.assertEqual(len(goal_named(snap, "goal-picture")), 8)
        (line,) = goal_fail(snap)
        self.assertTrue(line.startswith("Could not send: a goal has at most 8 pictures"), line)

    def test_pictures_dropped_while_one_converts_never_pass_eight(self):
        (snap,) = render([
            *self.OPENED,
            {"drop": {"cls": "goal-box", "files": [self.HELD]}},
            {"drop": {"cls": "goal-box", "files": [self.PNG] * 8}},
            {"release_pictures": True}, {"snapshot": True},
        ])
        self.assertEqual([n["src"] for n in goal_named(snap, "goal-picture-img")],
                         [f"blob:console/{i}" for i in range(1, 9)])
        self.assertEqual(goal_fail(snap), ["A goal has at most 8 pictures"])

    def test_make_it_a_goal_drops_the_draft_pictures_even_those_still_converting(self):
        (snap,) = render([
            START, {"frame": GOAL_ASK_FRAME}, {"key": "g"},
            {"paste": {"cls": "goal-text", "files": [self.PNG]}},
            {"drop": {"cls": "goal-box", "files": [self.HELD]}},
            {"click": "thread-open"}, {"click": "ask-goal"},
            {"release_pictures": True}, {"snapshot": True},
        ])
        self.assertEqual(goal_named(snap, "goal-picture"), [])
        self.assertEqual(snap["object_urls"]["revoked"], ["blob:console/1"])
        self.assertEqual(len(snap["object_urls"]["made"]), 1)

    def test_a_dropped_file_with_no_mime_type_is_decoded_and_becomes_a_preview(self):
        untyped = {"type": "", "data": b64(pics.PIXEL), "png": b64(pics.WIDE)}
        (dropped, sent) = render([
            *self.OPENED,
            {"drop": {"cls": "goal-box", "files": [untyped]}}, {"snapshot": True},
            {"click": "goal-send"}, {"snapshot": True},
        ])
        self.assertEqual(len(goal_named(dropped, "goal-picture")), 1)
        (post,) = goals(sent)
        self.assertEqual(json.loads(post["body"])["pictures"], [b64(pics.WIDE)])

    def test_a_dropped_file_with_no_mime_type_that_does_not_decode_says_so(self):
        (snap,) = render([
            *self.OPENED,
            {"drop": {"cls": "goal-box", "files": [{"type": "", "data": b64(support.JPEG), "unreadable": True}]}},
            {"snapshot": True},
        ])
        self.assertEqual(goal_named(snap, "goal-picture"), [])
        self.assertEqual(goal_fail(snap), ["That picture could not be read"])

    def test_removed_previews_are_not_retained_by_the_draft(self):
        (three, one, none) = render([
            *self.OPENED,
            {"paste": {"cls": "goal-text", "files": [self.PNG] * 3}}, {"snapshot": True},
            {"click": "goal-picture-remove", "nth": 0}, {"click": "goal-picture-remove", "nth": 0},
            {"snapshot": True},
            {"click": "goal-picture-remove", "nth": 0}, {"snapshot": True},
        ])
        self.assertEqual((three["goal_landed"], one["goal_landed"], none["goal_landed"]), (3, 1, 0))

    def test_a_preview_removed_while_send_waits_is_released_once_a_failed_send_ends(self):
        (waiting, failed) = render([
            *self.OPENED,
            {"paste": {"cls": "goal-text", "files": [self.PNG] * 2}},
            {"drop": {"cls": "goal-box", "files": [self.HELD]}},
            {"respond": {"status": 409, "text": "refused"}},
            {"click": "goal-send"},
            {"click": "goal-picture-remove", "nth": 0},
            {"snapshot": True},
            {"release_pictures": True}, {"snapshot": True},
        ])
        self.assertEqual(waiting["goal_landed"], 2)
        (line,) = goal_fail(failed)
        self.assertEqual(line, "Could not send: refused")
        self.assertEqual(failed["goal_landed"], len(goal_named(failed, "goal-picture")))
        self.assertEqual(failed["goal_landed"], 2)

    def test_an_image_dropped_on_the_closed_goal_field_opens_the_box_with_its_preview(self):
        (snap,) = render([
            START, {"frame": GOAL_FRAME},
            {"drop": {"cls": "goal-in", "files": [self.PNG]}}, {"snapshot": True},
        ])
        self.assertIs(box_open(snap), True)
        self.assertEqual(len(goal_named(snap, "goal-picture")), 1)


if __name__ == "__main__":
    unittest.main()
