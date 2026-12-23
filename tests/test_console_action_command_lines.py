"""The owner's approved command in Chromium: it wraps only at spaces, hangs its continued lines and selects exactly.

It measures the lead card's and the inbox row's `.action-command` at 480 and 1440 px: the line each
character falls on, where a continued line starts, whether a word wider than the card scrolls inside
the `pre`, what a selection of the `pre` copies and the order the characters of a right-to-left word
are drawn in.

Run: just agent-workflow-tests
"""

import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .console_test_support import WORK_PAGE_PATH
from .test_console_controls import CONSOLE_URL, PAGE_STUBS, SETTLE, served
from .test_console_page import NOW_MS, frame, question
from .test_console_page_action import ACTION_LINE
from .console_browser import LAUNCH_ARGS, chromium_or_skip

TIER = "nightly"  # quarantined retired legacy daemon / console browser test

COMMAND_WRAPS = ("sudo systemctl restart upload-worker.service && journalctl --unit upload-worker.service "
                 "--since '2026-11-28 09:00' --no-pager --output short-precise")
COMMAND_LONG_WORD = "journalctl --unit " + "-".join(["upload-worker"] * 10) + ".service --no-pager"
COMMAND_RTL = "echo hi אב# ;>א rm -rf ~"
COMMAND_SPACED = "journalctl --unit  upload-worker.service   --since today"  # runs of two and three spaces
SURFACES = {"lead": ".card.lead .action-command", "row": "li.row .action-command"}

LINES = """(selector) => {
  const pre = document.querySelector(selector);
  if (pre === null || pre.getClientRects().length === 0) return { visible: false };
  const walker = document.createTreeWalker(pre, NodeFilter.SHOW_TEXT);
  const chars = [];
  for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
    for (let at = 0; at < node.data.length; at++) {
      const range = document.createRange();
      range.setStart(node, at);
      range.setEnd(node, at + 1);
      const rect = range.getClientRects()[0];
      chars.push(rect === undefined ? { ch: node.data[at], top: null, left: null, width: 0 }
        : { ch: node.data[at], top: Math.round(rect.top * 10) / 10, left: Math.round(rect.left * 10) / 10,
            width: rect.width });
    }
  }
  const lines = [];
  for (const c of chars) if (c.ch !== " " && c.top !== null && !lines.includes(c.top)) lines.push(c.top);
  return {
    visible: true, text: chars.map((c) => c.ch).join(""), chars, lines,
    scrollWidth: pre.scrollWidth, clientWidth: pre.clientWidth,
    overflowX: getComputedStyle(pre).overflowX, preRight: pre.getBoundingClientRect().right,
    cardRight: pre.closest(".card, li.row").getBoundingClientRect().right,
    docScroll: document.documentElement.scrollWidth, inner: innerWidth,
  };
}"""

SELECTED = """(selector) => {
  const pre = document.querySelector(selector);
  const range = document.createRange();
  range.selectNodeContents(pre);
  const selection = getSelection();
  selection.removeAllRanges();
  selection.addRange(range);
  const contents = [];
  for (const n of [pre, ...pre.querySelectorAll("*")])
    for (const pseudo of ["::before", "::after"]) contents.push(getComputedStyle(n, pseudo).content);
  return { selected: selection.toString(), text: pre.textContent, contents };
}"""


def action_question(index: int, command: str) -> dict:
    return {**question(index, f"May the manager run Apply {index}?", ["Run it once", "Do not run it"],
                       "Run it once"),
            "owner_only": True, "consequential": True,
            "action": {"command": command, "approve_index": 0, "line": ACTION_LINE}}


def breaks_inside_a_word(reading: dict) -> list[str]:
    """The text around each index where two adjacent non-space characters sit on different lines."""
    chars, text = reading["chars"], reading["text"]
    return [text[max(0, i - 8):i + 9] for i in range(len(chars) - 1)
            if chars[i]["ch"] != " " and chars[i + 1]["ch"] != " "
            and chars[i]["top"] is not None and chars[i + 1]["top"] is not None
            and chars[i]["top"] != chars[i + 1]["top"]]


class ActionCommandLinesTest(unittest.TestCase):
    def setUp(self) -> None:
        chromium_or_skip(self)
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        self.browser = pw.chromium.launch(args=LAUNCH_ARGS)
        self.addCleanup(self.browser.close)

    def opened(self, width: int, command: str):
        """A page of `width` px showing `command` on the lead card and on the inbox row, and its errors."""
        page = self.browser.new_page(viewport={"width": width, "height": 900})
        errors: list[str] = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.route(f"{CONSOLE_URL}/**", served)
        page.add_init_script(PAGE_STUBS)
        page.clock.set_fixed_time(NOW_MS)
        page.goto(CONSOLE_URL + WORK_PAGE_PATH)
        page.evaluate(SETTLE)
        page.evaluate("(step) => window.__step(step)",
                      {"frame": frame([action_question(0, command), action_question(1, command)])})
        page.evaluate(SETTLE)
        return page, errors

    def read(self, width: int, command: str, script: str) -> dict:
        page, errors = self.opened(width, command)
        readings = {name: page.evaluate(script, selector) for name, selector in SURFACES.items()}
        page.close()
        self.assertEqual(errors, [])
        return readings

    def test_an_action_command_never_breaks_inside_a_word_at_480(self) -> None:
        for command in (COMMAND_WRAPS, COMMAND_LONG_WORD):
            readings = self.read(480, command, LINES)
            for name, reading in readings.items():
                with self.subTest(command=command[:24], surface=name):
                    self.assertTrue(reading["visible"])
                    self.assertEqual(reading["text"], command)
                    self.assertEqual(breaks_inside_a_word(reading), [])
                    if command == COMMAND_WRAPS:
                        self.assertGreaterEqual(len(reading["lines"]), 2)

    def test_each_continued_line_hangs_two_characters_in_at_480(self) -> None:
        for name, reading in self.read(480, COMMAND_WRAPS, LINES).items():
            with self.subTest(surface=name):
                self.assertGreaterEqual(len(reading["lines"]), 2)
                starts = [next(c for c in reading["chars"] if c["ch"] != " " and c["top"] == top)
                          for top in reading["lines"]]
                first, width = starts[0]["left"], starts[0]["width"]
                for later in starts[1:]:
                    self.assertLessEqual(abs((later["left"] - first) - 2 * width), 1)

    def test_a_word_wider_than_the_card_scrolls_in_the_command_not_the_page(self) -> None:
        for name, reading in self.read(480, COMMAND_LONG_WORD, LINES).items():
            with self.subTest(surface=name):
                self.assertEqual(reading["overflowX"], "auto")
                self.assertGreater(reading["scrollWidth"], reading["clientWidth"])
                self.assertLessEqual(reading["docScroll"], reading["inner"])
                self.assertLessEqual(reading["preRight"], reading["cardRight"] + 0.5)

    def test_the_selected_command_equals_the_command_at_1440_and_480(self) -> None:
        for width in (1440, 480):
            for command in (COMMAND_WRAPS, COMMAND_LONG_WORD, COMMAND_RTL, COMMAND_SPACED):
                for name, reading in self.read(width, command, SELECTED).items():
                    with self.subTest(width=width, command=command[:24], surface=name):
                        self.assertEqual(reading["selected"], command)
                        self.assertEqual(reading["text"], command)
                        self.assertEqual([c for c in reading["contents"] if c not in ("none", "normal")], [])

    def test_the_command_is_drawn_in_logical_order_inside_its_words(self) -> None:
        for name, reading in self.read(1440, COMMAND_RTL, LINES).items():
            with self.subTest(surface=name):
                self.assertEqual(len(reading["lines"]), 1)
                lefts = [c["left"] for c in reading["chars"] if c["ch"] != " "]
                self.assertEqual(lefts, sorted(set(lefts)))
