"""The Work list folds its paused sprints into one counted line, and its phone line names the lane window (#2635).

Run: just test-files tests/test_console_page_paused_fold.py
"""
import unittest

from agent_tools.console import turns as turns_module

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_page import PAGE, REPORTED, START, full, has_class, nodes, render, with_sprints
from .test_console_page_desk_rows import LANE_START, TIME

TIER = "fast"

OWNER = ("owner", "waits on you", "waiting for your answer: which host?")
MOVING = ("moving", "moving on its own", "two slices are building")
PAUSED = ("paused", "paused", "paused: the lead paused it")
CARD_WAIT = ("paused", "1 card open", "waiting for a card nobody has answered")  # the count line counts it apart, not as paused


def row(name: str, shape: tuple) -> dict:
    turn, turn_text, now_text = shape
    return {**REPORTED, "sprint_id": name.ljust(16, "0"), "title": "Sprint " + name, "turn": turn, "turn_text": turn_text,
            "now_text": now_text, "ball": "owner" if turn == "owner" else "manager"}


# Fourteen running sprints in the order the view sends: 1 waits on the owner, 7 move, 5 are paused, 1 is a card wait.
OWNER_ROWS = [row("o1", OWNER)]
MOVING_ROWS = [row(f"m{i}", MOVING) for i in range(1, 8)]
PAUSED_ROWS = [row(f"p{i}", PAUSED) for i in range(1, 6)]
CARD_ROWS = [row("c1", CARD_WAIT)]
RUNNING = OWNER_ROWS + MOVING_ROWS + PAUSED_ROWS + CARD_ROWS


def frame() -> dict:
    text, until = turns_module.count_line(RUNNING)
    return {**with_sprints(RUNNING), "turns": {"text": text, "until": until, "order": turns_module.order(RUNNING)}}


def titles(tree: dict) -> list:
    return [full(n) for n in nodes(tree) if has_class(n, "title-line")]


def paused_folds(snap: dict) -> list:
    return [n for n in nodes(snap["projects"]) if n["tag"] == "details" and has_class(n, "paused-fold")]


class PausedFoldTest(unittest.TestCase):
    def test_paused_rows_fold_into_one_counted_line_that_opens_and_stays_open_across_a_new_view(self) -> None:
        view = frame()
        shown, reopened = render([START, {"frame": view}, {"snapshot": True},
                                  {"open": "paused"}, {"frame": frame()}, {"snapshot": True}])
        (fold,) = paused_folds(shown)
        self.assertFalse(fold["open"], "the fold is closed until it is opened")
        (summary,) = [c for c in fold["children"] if c["tag"] == "summary"]
        self.assertEqual(full(summary), "5 paused")
        self.assertEqual(titles(fold), [f"Sprint p{i}" for i in range(1, 6)], "the fold holds exactly the five paused rows")
        self.assertEqual(len([n for n in nodes(fold) if n["tag"] == "li" and has_class(n, "sprint")]), 5)
        (blocks,) = [n for n in nodes(shown["projects"]) if n["tag"] == "ul" and has_class(n, "sprint-blocks")]
        outside = [full(n) for n in nodes(blocks) if has_class(n, "title-line")]
        self.assertEqual(outside, ["Sprint o1"] + [f"Sprint m{i}" for i in range(1, 8)] + ["Sprint c1"],
                         "the owner, moving and card-wait rows stay outside the fold, in turn order")
        (count,) = [n for n in nodes(shown["projects"]) if has_class(n, "turn-count")]
        self.assertIn("1 waiting, not on you, 5 paused", full(count), "the summary's number is the count line's paused part")
        (open_fold,) = paused_folds(reopened)
        self.assertTrue(open_fold["open"], "an open fold is still open after the frame is sent again")

    def test_the_wide_page_hides_the_summary_only_where_the_browser_can_show_the_rows(self) -> None:
        css = PAGE.read_text(encoding="utf-8")
        guard = "@supports selector(::details-content) {"
        self.assertEqual(css.count(guard), 1)
        start = css.index(guard)
        guarded = css[start:css.index("\n}\n", start)]
        hide = ".paused-fold > summary { display: none; }"
        self.assertEqual(css.count(hide), 1, "the summary is hidden by one rule")
        self.assertIn(hide, guarded, "a browser without ::details-content keeps the summary, the only way to open the rows")


    def test_the_phone_summary_keeps_the_disclosure_triangle_that_turns_when_open(self) -> None:
        css = PAGE.read_text(encoding="utf-8")
        phone = css[css.index("@media (max-width: 480px) {"):]
        rules = [line for line in phone.splitlines() if line.strip().startswith(".paused-fold > summary {")]
        self.assertEqual(len(rules), 1, "the phone has one rule for the fold's summary")
        rule = rules[0]
        # `display: flex` or `list-style: none` on a summary removes its marker, the triangle "Show the report" shows (#2635).
        self.assertNotRegex(rule, r"display:\s*(?!list-item)", "the summary stays a list item, which carries the marker")
        self.assertNotRegex(rule, r"list-style", "the summary keeps the browser's own marker, which turns when the fold opens")
        self.assertNotIn("-webkit-details-marker", css[css.index(".paused-fold"):css.index(".sprint {")])
        self.assertIn("min-height: 44px", rule, "the tap target stays 44 px")


class LaneWhatTest(unittest.TestCase):
    def test_the_phone_line_reads_its_hours_from_the_lane_window_constant(self) -> None:
        (snap,) = render([LANE_START, {"frame": {**frame(), "time": TIME}}, {"snapshot": True}])
        (line,) = [n for n in nodes(snap["projects"]) if has_class(n, "lane-what")]
        self.assertEqual(full(line), "Bars: last 24 h · key")
        page = PAGE.read_text(encoding="utf-8")
        draw = page[page.index("function drawLaneWhat()"):page.index("function drawLaneTop(")]
        self.assertIn("LANE_HOURS", draw, "the hours are the window's constant, not a second copy of 24")
        self.assertNotIn("24", draw)


if __name__ == "__main__":
    unittest.main()
