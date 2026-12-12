"""The desk page draws each running sprint as one closed calm row (#1806)."""
import copy
import re
import unittest
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.console import turns as turns_module
from agent_tools.console.sprints import NOW_DECISION_TEXT

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .console_screenshot_desk_moments import MOMENTS
from .console_desk_moments import (
    CARD_QUESTION, UNWAKEABLE_NOW, WAIT_REASON, moment_1, moment_2, moment_3, moment_4, moment_5, moment_6, moment_7)
from .test_console_page import PAGE, REPORTED, START, full, has_class, nodes, render, sprint_lines, utc, visible, with_sprints

TIER = "fast"

# The classes a closed row may carry: the row, its head, the mark, the project and title, the label and the sentence.
CLOSED_ROW = {"sprint", "sp-head", "sic", "sp-who", "sp-project", "title-line", "sprint-ball", "sp-now", "now-until", "until",
              "sp-faults", "sp-helper", "needs", "st-go", "st-wait", "st-dim", "sic-play", "sic-pause", "sic-dashed"}
THRESHOLD = "2026-11-12T04:30:00+00:00"


def row(sprint_id, turn, turn_text, now_text, **fields):
    """A reported sprint with everything the old block drew (grid, legend, ages, checks, messages), and its turn."""
    return {**REPORTED, "sprint_id": sprint_id * 16, "title": "Sprint " + sprint_id, "turn": turn,
            "turn_text": turn_text, "turn_until": None, "now_text": now_text, "faults_text": None,
            "ball": "owner" if turn == "owner" else "manager", "ball_text": "waiting on you" if turn == "owner" else "x",
            "legend": [{"group": "landed", "text": "3 done"}, {"group": "delivery", "text": "2 in work"}],
            "started_by": "anis", "status_at": utc(60000), "messages": [
                {"kind": "note", "text": "keep going", "state_text": "delivered", "new": False}],
            "checks": [{"project_id": "owner/p00", "key": "k", "issue": 1, "question": "q", "text": "Your check: q"}],
            "waits": [], "work_text": "two slices building", "steer": False, **fields}


SEVEN = (
    row("a", "owner", "waits on you", "waiting for your answer: which host?"),
    row("b", "lead", "waits on the lead", "the merge was refused: the checks failed"),
    row("c", "moving", "moving on its own", "two slices are building"),
    row("d", "moving", "may be stuck", "nothing is running; may be stuck", ball="nobody", ball_text="nothing running"),
    row("e", "moving", "moving on its own", "waiting for its turn to merge"),
    row("f", "paused", "paused until", "waiting until", turn_until=THRESHOLD, now_until=THRESHOLD),
    row("g", "paused", "paused", "paused: the lead paused it", faults_text="2 problems users are hitting"),
)

# The lanes (#1795): a clock at 13:00, so the shared axis runs the 24 hours from 13:00 the day before and each hour is a 24th of a lane.
CLOCK = int(datetime(2026, 11, 12, 13, 0, tzinfo=timezone.utc).timestamp() * 1000)
LANE_START = {"start": {"focused": False, "clock": CLOCK}}
WORDS = [("working-build", "building"), ("working-review", "in review"), ("working-checks", "checking"),
         ("merge-line", "in line to merge"), ("owner", "waiting on you"), ("lead", "waiting on the lead"),
         ("idle", "idle or stuck"), ("pause", "paused")]
TIME = {"legend": [{"bucket": b, "words": w} for b, w in WORDS], "text": "7 hours went on waiting for you, mostly p00's Sprint a"}


def stretch(bucket, start, end, label=None, until=None, day="2026-11-12"):
    """One stretch as the view writes it: ISO times on the day of the clock (`day`), its pause deadline `until` a full ISO time."""
    words = dict(WORDS)[bucket]
    return {"bucket": bucket, "from": f"{day}T{start}:00+00:00", "to": f"{day}T{end}:00+00:00",
            "words": words, "label": label, "until": until}


LANES = {
    "a": [stretch("working-build", "02:00", "04:00", "building 2 h 00"), stretch("working-review", "04:00", "05:00"),
          stretch("working-checks", "06:00", "06:30"), stretch("owner", "06:30", "13:00", "waiting on you 6 h 30")],
    "b": [stretch("working-build", "10:00", "12:30", day="2026-11-11"), stretch("merge-line", "07:00", "09:00"),
          stretch("lead", "09:00", "13:00")],
    "c": [stretch("idle", "03:00", "05:00"), stretch("pause", "05:00", "08:00"), stretch("working-build", "08:00", "13:00")],
}


def laned(sprint):
    key = sprint["title"][-1]
    return {**sprint, "lane": {"stretches": LANES[key]} if key in LANES else None}


def lane_nodes(snap):
    return [n for n in nodes(snap["projects"]) if any(c.startswith(("lane-", "sp-lane")) or c == "lane" for c in n["cls"].split())]


def outside(line):
    """The closed row as a reader sees it: the head and the closed fold's summary, not the fold's container or body."""
    return [n for n in visible(line) if not (n["tag"] == "details" and has_class(n, "sprint-detail"))]


class PageDeskRowsTest(unittest.TestCase):
    def closed_row(self, line, sprint) -> None:
        """What a reader sees of one closed row: its head and its closed fold's summary, and nothing else."""
        shown = outside(line)
        paused = sprint["turn_until"] is not None
        label_text = "paused until Thu 04:30" if paused else sprint["turn_text"]
        sentence_text = "waiting until Thu 04:30" if paused else sprint["now_text"]
        reading = ["owner/p00", sprint["title"], label_text, sentence_text]
        if sprint["faults_text"] is not None:
            reading.append(sprint["faults_text"])
        reading.append("Show the report")
        self.assertEqual(" ".join(" ".join(n["text"] for n in shown).split()), " ".join(reading),
                         "a closed row reads its project, title, label, sentence, faults and the fold's summary")
        self.assertEqual([full(n) for n in shown if n["tag"] == "summary"], ["Show the report"])
        classes = {c for n in shown for c in n["cls"].split()}
        self.assertLessEqual(classes, CLOSED_ROW, "only the closed row's parts lie outside the fold")
        self.assertEqual([n["tag"] for n in shown if n["tag"] in ("button", "input", "textarea", "select", "a")],
                         [], "no Tell box, retry or link outside the fold")
        self.assertEqual([full(n) for n in shown if has_class(n, "sp-project")], ["owner/p00"])
        self.assertEqual([full(n) for n in shown if has_class(n, "title-line")], [sprint["title"]])
        (label,) = [n for n in shown if has_class(n, "sprint-ball")]
        self.assertEqual(full(label), label_text)
        self.assertIs(has_class(label, "needs"), sprint["turn"] == "owner")
        (sentence,) = [n for n in shown if has_class(n, "sp-now")]
        self.assertEqual(full(sentence), sentence_text)
        faults = [full(n) for n in shown if has_class(n, "sp-faults")]
        self.assertEqual(faults, [] if sprint["faults_text"] is None else [sprint["faults_text"]])
        (fold,) = [n for n in nodes(line) if n["tag"] == "details" and has_class(n, "sprint-detail")]
        self.assertFalse(fold["open"])

    def test_a_count_in_a_closed_rows_fold_summary_fails_the_closed_row_checks(self) -> None:
        (snap,) = render([START, {"frame": with_sprints(list(SEVEN))}, {"snapshot": True}])
        line = sprint_lines(snap)[0]
        self.closed_row(line, SEVEN[0])
        injections = {
            "classless text": {"tag": "span", "cls": "", "text": "3 done", "children": [], "open": False},
            "a grid": {"tag": "span", "cls": "sp-grid", "text": "", "children": [], "open": False},
        }
        for name, extra in injections.items():
            with self.subTest(name):
                injected = copy.deepcopy(line)
                (fold,) = [n for n in nodes(injected) if n["tag"] == "details" and has_class(n, "sprint-detail")]
                (summary,) = [c for c in fold["children"] if c["tag"] == "summary"]
                summary["children"].append(copy.deepcopy(extra))
                with self.assertRaises(AssertionError):
                    self.closed_row(injected, SEVEN[0])

    def test_a_closed_row_shows_one_label_and_one_sentence_and_no_grid_count_or_lane(self) -> None:
        (snap,) = render([START, {"frame": with_sprints(list(SEVEN))}, {"snapshot": True}])
        lines = sprint_lines(snap)
        self.assertEqual(len(lines), 7)
        for sprint, line in zip(SEVEN, lines):
            with self.subTest(sprint["title"]):
                self.closed_row(line, sprint)
        self.assertEqual([has_class(n, "needs") for n in nodes(snap["projects"]) if has_class(n, "sprint-ball")],
                         [True, False, False, False, False, False, False])
        paused = [full(n) for n in nodes(lines[5]) if has_class(n, "sprint-ball")]
        self.assertEqual(paused, ["paused until Thu 04:30"])

    def test_rows_follow_whose_turn_under_one_count_line(self) -> None:
        by = {s["title"][-1]: s for s in SEVEN}
        by["g"] = {**by["g"], "turn": "moving", "turn_text": "moving on its own", "now_text": "starting up",
                   "faults_text": None}
        ids = {n: by[n]["sprint_id"] for n in by}
        turns = {"text": "1 waits on you, 1 on the lead, 3 moving on their own, 1 may be stuck, 1 paused until",
                 "until": THRESHOLD, "order": [ids[n] for n in "abcdegf"]}
        frame = {**with_sprints([by[n] for n in "fcdaebg"]), "turns": turns}

        def drawn(view):
            (snap,) = render([START, {"frame": view}, {"snapshot": True}])
            return snap, [full(n)[-1] for n in nodes(snap["projects"]) if has_class(n, "title-line")]

        snap, titles = drawn(frame)
        self.assertEqual(titles, list("abcdegf"))
        everything = nodes(snap["projects"])
        (count,) = [n for n in everything if has_class(n, "turn-count")]
        self.assertEqual(full(count), "1 waits on you, 1 on the lead, 3 moving on their own, 1 may be stuck, 1 paused until Thu 04:30")
        (blocks,) = [n for n in everything if n["tag"] == "ul" and has_class(n, "sprint-blocks")]
        self.assertLess(everything.index(count), everything.index(blocks))
        labels = [[full(n) for n in nodes(line) if has_class(n, "sprint-ball")] for line in sprint_lines(snap)]
        self.assertEqual(labels[3], ["may be stuck"])
        self.assertEqual([has_class(n, "needs") for line in sprint_lines(snap) for n in nodes(line)
                          if has_class(n, "sprint-ball")], [True] + [False] * 6)
        _, titles = drawn({**frame, "turns": {**turns, "order": [ids["a"]]}})
        self.assertEqual(titles, list("acdebgf"), "a sprint missing from the order comes last, in view order, and a paused one is folded after the rest")
        snap, titles = drawn(with_sprints([by[n] for n in "fcdaebg"]))
        self.assertEqual(titles, list("cdaebgf"), "with no order the rows keep view order, the paused one folded after the rest")
        self.assertEqual([n for n in nodes(snap["projects"]) if has_class(n, "turn-count")], [])

    def test_a_sprint_that_may_be_stuck_is_counted_apart_from_the_moving_ones_in_the_drawn_count_line(self) -> None:
        text, until = turns_module.count_line(SEVEN)
        frame = {**with_sprints(list(SEVEN)), "turns": {"text": text, "until": until, "order": turns_module.order(SEVEN)}}
        (snap,) = render([START, {"frame": frame}, {"snapshot": True}])
        (count,) = [n for n in nodes(snap["projects"]) if has_class(n, "turn-count")]
        self.assertEqual(full(count), "1 waits on you, 1 on the lead, 2 moving on their own, 1 may be stuck, 2 paused, "
                                      "the first until Thu 04:30")

    def test_closed_rows_draw_lanes_in_four_colour_families_only_when_figures_exist(self) -> None:
        rows = [laned(s) for s in SEVEN[:4]]
        (snap,) = render([LANE_START, {"frame": {**with_sprints(rows), "time": TIME}}, {"snapshot": True}])
        everything = nodes(snap["projects"])
        lines = sprint_lines(snap)
        self.assertEqual(len(lines), 4)

        def lane_of(line):
            return [n for n in nodes(line) if has_class(n, "sp-lane")]

        def stretches_of(line):
            return [n for n in nodes(line) if has_class(n, "lane-stretch")]

        self.assertEqual([len(lane_of(line)) for line in lines], [1, 1, 1, 0], "one lane per closed row with figures")
        self.assertEqual([len(stretches_of(line)) for line in lines], [4, 2, 3, 0],
                         "unplaced time and a stretch before the axis have no stretch node")
        family = lambda n: [c for c in n["cls"].split() if c not in ("lane-stretch",)]
        self.assertEqual([family(n) for n in stretches_of(lines[0])],
                         [["lane-work", "lane-build"], ["lane-work", "lane-review"], ["lane-work", "lane-checks"], ["lane-owner"]])
        self.assertEqual([family(n) for n in stretches_of(lines[1])], [["lane-merge"], ["lane-lead"]])
        self.assertEqual([family(n) for n in stretches_of(lines[2])], [["lane-idle"], ["lane-pause"], ["lane-work", "lane-build"]])
        self.assertEqual([[n["width"] for n in stretches_of(line)] for line in lines[:3]],
                         [["8.33%", "4.17%", "2.08%", "27.08%"], ["8.33%", "16.67%"], ["8.33%", "12.5%", "20.83%"]])
        owner = [(i, j) for i, line in enumerate(lines) for j, n in enumerate(stretches_of(line)) if has_class(n, "lane-owner")]
        self.assertEqual(owner, [(0, 3)], "the owner's colour is only on the owner's stretch")
        self.assertEqual([n["title"] for n in stretches_of(lines[0])], [
            "building, 02:00 to 04:00", "in review, 04:00 to 05:00", "checking, 06:00 to 06:30",
            "waiting on you, 06:30 to 13:00"])
        (pause,) = [n for n in stretches_of(lines[2]) if has_class(n, "lane-pause")]
        self.assertEqual(full(pause), "until 08:00", "a pause names its end")
        self.assertEqual([full(n) for n in stretches_of(lines[0]) + stretches_of(lines[1])], [""] * 6)

        css = PAGE.read_text(encoding="utf-8")
        peach = re.findall(r"(?m)^([^{\n]*lane[^{\n]*)\{[^}\n]*var\(--peach\)", css)
        self.assertTrue(peach and all("lane-owner" in r for r in peach), "orange is for the owner's stretches alone")
        self.assertRegex(css, r"(?m)^\.lane-stretch\.lane-pause[^{\n]*\{[^}\n]*repeating-linear-gradient")

        (legend,) = [n for n in everything if has_class(n, "lane-legend")]
        self.assertEqual([full(n) for n in legend["children"]], [w for _, w in WORDS])
        self.assertEqual([[c for c in n["children"][0]["cls"].split() if c != "lane-swatch"] for n in legend["children"]],
                         [["lane-work", "lane-build"], ["lane-work", "lane-review"], ["lane-work", "lane-checks"],
                          ["lane-merge"], ["lane-owner"], ["lane-lead"], ["lane-idle"], ["lane-pause"]])
        (axis,) = [n for n in everything if has_class(n, "lane-axis")]
        self.assertEqual([full(n) for n in axis["children"]], ["18:00", "00:00", "06:00", "now"])
        (sentence,) = [n for n in everything if has_class(n, "lane-sentence")]
        self.assertEqual(full(sentence), TIME["text"])
        (blocks,) = [n for n in everything if n["tag"] == "ul" and has_class(n, "sprint-blocks")]
        for above in (legend, axis, sentence):
            self.assertLess(everything.index(above), everything.index(blocks), "the key sits above the sprint list")

        (tapped,) = render([LANE_START, {"frame": {**with_sprints(rows), "time": TIME}}, {"click": "lane-stretch"},
                            {"snapshot": True}])
        (note,) = [n for n in nodes(tapped["projects"]) if has_class(n, "lane-note")]
        self.assertEqual(full(note), "building, 02:00 to 04:00", "a tap shows the stretch's words with its times")

        (bare,) = render([LANE_START, {"frame": with_sprints([laned(s) for s in SEVEN[:4]])}, {"snapshot": True}])
        self.assertEqual(lane_nodes(bare), [], "a view with no figures draws no lane, legend or axis")
        (unlaned,) = render([LANE_START, {"frame": {**with_sprints(list(SEVEN[:4])), "time": TIME}}, {"snapshot": True}])
        self.assertEqual([n for n in lane_nodes(unlaned) if has_class(n, "sp-lane") or has_class(n, "lane-stretch")], [],
                         "a row with no lane draws none")


    def test_the_axis_covers_the_24_hours_the_view_places_even_just_after_three_in_the_morning(self) -> None:
        early = int(datetime(2026, 11, 12, 3, 1, tzinfo=timezone.utc).timestamp() * 1000)
        owner = {**stretch("owner", "22:00", "03:01", day="2026-11-11"), "to": "2026-11-12T03:01:00+00:00"}
        pause = {**stretch("pause", "01:00", "03:01"), "until": "2026-11-12T09:30:00+00:00"}
        rows = [{**SEVEN[0], "lane": {"stretches": [owner]}}, {**SEVEN[1], "lane": {"stretches": [pause]}}]
        (snap,) = render([{"start": {"focused": False, "clock": early}}, {"frame": {**with_sprints(rows), "time": TIME}},
                          {"snapshot": True}])
        lines = sprint_lines(snap)
        stretches = [[n for n in nodes(line) if has_class(n, "lane-stretch")] for line in lines]
        (long_wait,), (still_paused,) = stretches
        self.assertEqual(long_wait["width"], "20.9%",
                         "a stretch 5 hours long fills a fifth of the lane at 03:01, not the whole of it")
        (axis,) = [n for n in nodes(snap["projects"]) if has_class(n, "lane-axis")]
        self.assertEqual([full(n) for n in axis["children"]], ["06:00", "12:00", "18:00", "00:00", "now"])
        self.assertEqual(full(still_paused), "until 09:30", "a pause running now names the deadline its report states")

    def test_a_closed_row_with_deliveries_moving_shows_the_building_sentence_beside_its_label(self) -> None:
        building = "Building 3 issues: \u201cResume the import\u201d, \u201cRetry on a crash\u201d and 1 more"
        for name, derived, label in (("a stated wait", moment_1(), "moving on its own"),
                                     ("two open cards", moment_2(), "waits on you")):
            with self.subTest(name):
                (snap,) = render([START, {"frame": derived}, {"snapshot": True}])
                (line,) = sprint_lines(snap)
                (shown_label,) = [full(n) for n in outside(line) if has_class(n, "sprint-ball")]
                (sentence,) = [full(n) for n in outside(line) if has_class(n, "sp-now")]
                self.assertEqual((shown_label, sentence), (label, building))

    def test_no_text_a_look_picture_draws_reads_undefined(self) -> None:
        """Each moment the picture run draws (the desk moments, and the two views of the not-up-to-date pictures) has
        every field its cards and rows print, so no drawn line reads `undefined`."""
        for number, derive, clock_ms, _headline, _rows in MOMENTS:
            with self.subTest(moment=number):
                (snap,) = render([{"start": {"focused": False, "clock": clock_ms}}, {"frame": derive()}, {"snapshot": "page"}])
                self.assertEqual([n["text"] for n in nodes(snap["page"]) if "undefined" in n["text"]], [])

    def test_a_closed_row_with_an_open_card_beside_a_stated_wait_shows_the_wait_and_its_reason_under_a_quiet_card_count(self) -> None:
        waiting = f"waiting until Thu 12:01: {WAIT_REASON}"
        for name, derived, label, sentence in (("a stated wait", moment_5(), "1 card open", waiting),
                                               ("no stated wait", moment_5(until=None, reason=None), "waits on you",
                                                NOW_DECISION_TEXT)):
            with self.subTest(name):
                (snap,) = render([START, {"frame": derived}, {"snapshot": True}])
                (line,) = sprint_lines(snap)
                (ball,) = [n for n in outside(line) if has_class(n, "sprint-ball")]
                shown_label = full(ball)
                self.assertEqual(has_class(ball, "st-dim"), label == "1 card open", "a card count is quiet, the owner's turn is not")
                (now,) = [n for n in outside(line) if has_class(n, "sp-now")]
                self.assertEqual((shown_label, full(now)), (label, sentence))
                self.assertEqual(now["title"], sentence)
                self.assertIn(CARD_QUESTION, full(snap["inbox"]), "the owner's card is drawn beside the row")

    def test_a_row_waiting_on_a_helper_draws_its_name_alive_or_gone_and_its_age(self) -> None:
        name = "waiting on the check of the importer change"
        for alive, drawn in ((True, "still running, waited 12 min"),
                             (False, "it has ended, and the manager has still waited 12 min"),
                             (None, "not seen yet, waited 12 min")):
            with self.subTest(alive=alive):
                helper = {"kind": "delivery", "name": name, "alive": alive, "since": utc(0), "waited_text": "waited 12 min"}
                sprint = row("a", "moving", "moving on its own", "waiting until", helper=helper)
                (snap,) = render([START, {"frame": with_sprints([sprint])}, {"snapshot": True}])
                (line,) = sprint_lines(snap)
                (shown,) = [n for n in outside(line) if has_class(n, "sp-helper")]
                self.assertEqual(full(shown), f"{name}: {drawn}")
                classes = {c for n in outside(line) for c in n["cls"].split()}
                self.assertLessEqual(classes, CLOSED_ROW)
        with self.subTest("a row with no helper"):
            sprint = row("a", "moving", "moving on its own", "waiting until", helper=None)
            (snap,) = render([START, {"frame": with_sprints([sprint])}, {"snapshot": True}])
            (line,) = sprint_lines(snap)
            self.assertEqual([n for n in nodes(line) if has_class(n, "sp-helper")], [])

    def test_a_closed_row_with_work_finished_since_its_card_shows_what_just_finished_beside_its_label(self) -> None:
        finished = "Just finished: \u201cResume the import\u201d"
        for name, derived, sentence in (("finished since the card", moment_6(), finished),
                                        ("nothing finished", moment_6(finished=None), NOW_DECISION_TEXT)):
            with self.subTest(name):
                (snap,) = render([START, {"frame": derived}, {"snapshot": True}])
                (line,) = sprint_lines(snap)
                (shown_label,) = [full(n) for n in outside(line) if has_class(n, "sprint-ball")]
                (now,) = [n for n in outside(line) if has_class(n, "sp-now")]
                self.assertEqual((shown_label, full(now)), ("waits on you", sentence))
                self.assertEqual(now["title"], sentence)
                self.assertIn(CARD_QUESTION, full(snap["inbox"]), "the owner's card is drawn beside the row")

    def test_a_stalled_closed_row_shows_nothing_is_running_beside_its_label(self) -> None:
        (snap,) = render([START, {"frame": moment_3()}, {"snapshot": True}])
        (line,) = sprint_lines(snap)
        (label,) = [full(n) for n in outside(line) if has_class(n, "sprint-ball")]
        (sentence,) = [full(n) for n in outside(line) if has_class(n, "sp-now")]
        self.assertEqual((label, sentence), ("waits on you", "nothing is running"))

    def test_a_manager_that_cannot_be_woken_draws_one_card_with_its_sprint_time_and_step(self) -> None:
        (snap,) = render([{"start": {"focused": False, "clock": UNWAKEABLE_NOW}}, {"frame": moment_7()}, {"snapshot": True}])
        (card,) = [n for n in nodes(snap["inbox"]) if has_class(n, "unwakeable")]
        self.assertEqual(card["tag"], "article")
        self.assertTrue(has_class(card, "card"))
        self.assertIn("The manager of Ship the importer cannot be woken", full(card))
        (meta,) = [n for n in nodes(card) if has_class(n, "meta")]
        self.assertEqual(full(meta), "not answered for 35 min")
        (since,) = [n for n in nodes(card) if n["tag"] == "time"]
        self.assertEqual(full(since), "35 min", "the first lost turn was 35 minutes before the page's clock")
        self.assertEqual([full(n) for n in nodes(card) if has_class(n, "unwakeable-steps")],
                         ["Send the message again to try once more, or drop the sprint."])
        self.assertEqual([full(n) for n in nodes(card) if n["tag"] == "button"], ["Drop the sprint"])
        (line,) = sprint_lines(snap)
        self.assertEqual([full(n) for n in nodes(line) if has_class(n, "message-state")],
                         ["not answered: the manager's turn ended early"])

    def test_a_desk_with_five_cards_and_stopped_runs_draws_the_headline_of_five_cards(self) -> None:
        (snap,) = render([START, {"frame": moment_4()}, {"snapshot": True}])
        (h1,) = [n for n in nodes(snap["statement"]) if n["tag"] == "h1"]
        self.assertEqual(full(h1), "5 cards need you")
        self.assertTrue(has_class(h1, "needs"))
