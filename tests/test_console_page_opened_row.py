"""An opened sprint row reads in one order: just finished, next, tasks done with its grid, the problems and the
grouped report with small issue links (#1794). The closed row stays 1806's.

Run: just agent-workflow-tests
"""
import re
import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_page import (
    PAGE, REPORTED, START, detail, full, has_class, nodes, render, sprint_lines, utc, visible, visible_text, with_sprints)
from . import test_console_page_desk_rows as desk_rows

TIER = "fast"

ID = "a" * 16
URL = "https://github.com/owner/p00/issues/{}"
TASKS = (
    ("delivery", "Working now", ((101, "Resume a broken upload"), (102, "Save a checkpoint per part"))),
    ("queued", "Next", ((103, "Show the retry button"),)),
    ("landed", "Done", ((104, "Count the parts sent"),)),
    ("held", "Waiting for proof it works", ((105, "Warn about a stale link"),)),
)
FAULT_TEXT = "Fault users meet now in production on #104: uploads restart from zero, seen this morning, proven by a replay"
HIT_TEXT = "Users hit: uploads restart from zero"
FIXTURE = {
    **REPORTED, "sprint_id": ID, "turn_until": None, "faults_text": None, "status_at": utc(60000),
    "progress": {"landed": 1, "in_delivery": 2, "queued": 1, "held": 1, "total": 5},
    "progress_text": "1 done, 2 in work, 1 waiting to start, 1 waiting for a check",
    "legend": [{"group": "landed", "count": 1, "text": "1 done"}, {"group": "delivery", "count": 2, "text": "2 in work"},
               {"group": "queued", "count": 1, "text": "1 waiting to start"},
               {"group": "held", "count": 1, "text": "1 waiting for a check"}],
    "issues": [{"issue": n, "stage": s, "stage_text": s} for n, s in (
        (101, "building"), (102, "plan review"), (103, "queued"), (104, "landed"), (105, "held"))],
    "now_titled": True, "work_text": None,
    "now_text": "Working on: “Resume a broken upload” and “Save a checkpoint per part”\n"
                "Just finished: “Count the parts sent”\nNext: “Show the retry button”",
    "finished_text": "Just finished: “Count the parts sent”", "next_text": "Next: “Show the retry button”",
    "done_text": "1 of 5 tasks done",
    "report_groups": [{"group": g, "text": label, "issues": [
        {"issue": n, "title": t, "url": URL.format(n)} for n, t in tasks]} for g, label, tasks in TASKS],
    "next": "start the resume slice",
    "live_faults": [{"id": 1, "issue": 104, "observed": "uploads restart from zero", "when": "this morning",
                     "proven": "a replay", "at": utc(0), "text": FAULT_TEXT,
                     "hit_text": HIT_TEXT, "evidence_text": "Seen this morning on #104, proven by a replay"}],
    "messages": [{"kind": "note", "text": "keep going", "state_text": "delivered", "new": False}],
    "checks": [], "waits": [], "steer": False,
}


def opened():
    (snap,) = render([START, {"frame": with_sprints([FIXTURE])}, {"open": "sprint:" + ID}, {"snapshot": True}])
    (line,) = sprint_lines(snap)
    return line


class PageOpenedRowTest(unittest.TestCase):
    def test_an_opened_row_reads_finished_next_done_problems_and_the_grouped_report_in_order(self) -> None:
        line = opened()
        shown = visible(detail(line))

        def first(cls: str) -> int:
            (found,) = [i for i, n in enumerate(shown) if has_class(n, cls)]
            return found

        (work,) = [n for n in shown if has_class(n, "sp-work")]
        self.assertEqual([full(c) for c in work["children"]],
                         ["Just finished: “Count the parts sent”", "Next: “Show the retry button”"])
        (done,) = [n for n in shown if has_class(n, "sp-done")]
        self.assertEqual(full(done), "1 of 5 tasks done")
        (report,) = [n for n in shown if has_class(n, "sprint-report")]
        labels = [n for n in visible(report) if has_class(n, "report-label")]
        self.assertEqual([full(n) for n in labels], [label for _, label, _ in TASKS])
        links = [(full(n), n["href"]) for n in visible(report) if n["tag"] == "a"]
        self.assertEqual(links, [("#%d" % n, URL.format(n)) for _, _, tasks in TASKS for n, _ in tasks])
        report_text = " ".join(full(report).split())
        for _, _, tasks in TASKS:
            for number, title in tasks:
                self.assertIn(f"{title} #{number}", report_text)
        self.assertEqual([n for n in shown if has_class(n, "sprint-issues")], [], "the grouped report replaces the list")
        order = [c for c in ("sp-work", "sp-done", "sp-prog", "sp-status", "live-fault-text", "sprint-report", "next")]
        self.assertEqual(sorted(order, key=first), order)
        self.assertEqual(first("sp-prog") - first("sp-done"), 1, "the pip grid follows the done line")
        self.assertEqual(len([n for n in shown if has_class(n, "legend-item")]), 4)
        self.assertEqual(full(shown[first("live-fault-text")]), HIT_TEXT)
        self.assertEqual(full(shown[first("next")]), "Next: start the resume slice")
        self.assertEqual([n for n in shown if "lane" in n["cls"]], [])
        (closed,) = render([START, {"frame": with_sprints([FIXTURE])}, {"snapshot": True}])
        (closed_line,) = sprint_lines(closed)
        # A titled row's head carries the first line of its reading only.
        head = {**FIXTURE, "now_text": FIXTURE["now_text"].split("\n")[0]}
        desk_rows.PageDeskRowsTest.closed_row(self, closed_line, head)

    def test_an_opened_row_with_figures_shows_only_the_enlarged_lane_with_its_long_stretches_labelled(self) -> None:
        lane = {"stretches": desk_rows.LANES["a"]}
        frame = {"frame": {**with_sprints([{**FIXTURE, "lane": lane}]), "time": desk_rows.TIME}}
        shut, wide, again = render([desk_rows.LANE_START, frame, {"snapshot": True}, {"open": "sprint:" + ID},
                                    {"snapshot": True}, {"close": "sprint:" + ID}, {"snapshot": True}])

        def lanes_of(snap: dict) -> list:
            (line,) = sprint_lines(snap)
            return [n for n in nodes(line) if has_class(n, "sp-lane")]

        (small,) = lanes_of(shut)
        self.assertFalse(has_class(small, "lane-big"))
        self.assertEqual([full(n) for n in nodes(small) if has_class(n, "lane-stretch")], [""] * 4,
                         "the closed row's lane carries no labels")
        (big,) = lanes_of(wide)
        self.assertTrue(has_class(big, "lane-big"), "opening the row leaves the enlarged lane alone")
        stretches = [n for n in nodes(big) if has_class(n, "lane-stretch")]
        self.assertEqual([full(n) for n in stretches],
                         ["building 2 h 00, since 02:00", "", "", "waiting on you 6 h 30, since 06:30"],
                         "the long stretches are labelled with their words and local start time")
        self.assertEqual([n["width"] for n in stretches], ["8.33%", "4.17%", "2.08%", "27.08%"])
        self.assertEqual([n["title"] for n in stretches][3], "waiting on you, 06:30 to 13:00")
        (line,) = sprint_lines(wide)
        self.assertEqual(len([n for n in nodes(line) if "lane" in n["cls"] and has_class(n, "sp-lane")]), 1)
        (back,) = lanes_of(again)
        self.assertFalse(has_class(back, "lane-big"), "closing the row returns the closed lane")
        axis = [n for n in nodes(wide["projects"]) if has_class(n, "lane-axis")]
        self.assertEqual(len(axis), 1)
        marks = {cls: [full(n) for n in axis[0]["children"] if has_class(n, cls)]
                 for cls in ("lane-mark-first", "lane-mark-middle", "lane-mark-last")}
        self.assertEqual(marks, {"lane-mark-first": ["18:00"], "lane-mark-middle": ["00:00"], "lane-mark-last": ["now"]},
                         "the axis keeps three marks on a phone")
        self.assertEqual(len(axis[0]["children"]), 4)
        css = PAGE.read_text(encoding="utf-8")
        self.assertRegex(css, r"(?s)@media \(max-width: 480px\) \{[^@]*\.lane-tick:not\(\.lane-mark-first\)[^{]*\{[^}]*display: none")
        # A word in a stretch shows whole or not at all (the owner's fix on #1795): no lane rule clips it with an ellipsis, and the stretch wraps a word wider than itself onto a second line it clips.
        lane_rules = re.findall(r"(?m)^([^{\n]*\.lane-[^{\n]*)\{([^}\n]*)\}", css)
        self.assertEqual([sel for sel, body in lane_rules if "text-overflow" in body], [], "a cut-short word is never drawn in a lane")
        self.assertRegex(css, r"(?m)^\.lane-stretch \{[^}\n]*flex-wrap: wrap;[^}\n]*align-content: flex-start;[^}\n]*overflow: hidden")
        self.assertRegex(css, r"(?m)^\.lane-stretch::before \{[^}\n]*width: 0;[^}\n]*height: 100%")
        self.assertRegex(css, r"(?m)^\.lane-label, \.lane-end \{[^}\n]*flex: none;[^}\n]*white-space: nowrap")

    def test_an_open_stretch_label_moves_on_with_the_page_clock_and_no_new_view(self) -> None:
        # The owner stretch runs to now: the view gives its start and `open`, never its end or its length, which the page reads from its clock.
        running = [desk_rows.stretch("working-build", "08:00", "11:55", "building 3 h 55"),
                   {**desk_rows.stretch("owner", "11:55", "13:00"), "to": None, "open": True}]
        frame = {"frame": {**with_sprints([{**FIXTURE, "lane": {"stretches": running}}]), "time": desk_rows.TIME}}
        step = 10 * 60 * 1000
        first, later = render([desk_rows.LANE_START, frame, {"open": "sprint:" + ID}, {"snapshot": True},
                               {"clock": desk_rows.CLOCK + step}, {"snapshot": True}])

        def open_stretch(snap: dict) -> dict:
            (line,) = sprint_lines(snap)
            return [n for n in nodes(line) if has_class(n, "lane-stretch")][-1]

        before, after = open_stretch(first), open_stretch(later)
        self.assertEqual(full(before), "waiting on you 1 h 05, since 11:55")
        self.assertEqual(full(after), "waiting on you 1 h 15, since 11:55")
        self.assertEqual((before["width"], after["width"]), ("4.51%", "5.21%"))
        self.assertEqual((before["title"], after["title"]),
                         ("waiting on you, 11:55 to 13:00", "waiting on you, 11:55 to 13:10"))

    def test_an_open_stretch_that_starts_after_the_page_clock_grows_in_once_the_clock_reaches_it(self) -> None:
        """#2590 M4: the browser clock behind the server's draws no width at first, yet the stretch must have its node to grow."""
        running = [{**desk_rows.stretch("owner", "13:30", "13:45"), "to": None, "open": True}]
        frame = {"frame": {**with_sprints([{**FIXTURE, "lane": {"stretches": running}}]), "time": desk_rows.TIME}}
        step = 40 * 60 * 1000
        _, later = render([desk_rows.LANE_START, frame, {"open": "sprint:" + ID}, {"snapshot": True},
                           {"clock": desk_rows.CLOCK + step}, {"snapshot": True}])
        (line,) = sprint_lines(later)
        (node,) = [n for n in nodes(line) if has_class(n, "lane-stretch")]
        self.assertEqual(node["title"], "waiting on you, 13:30 to 13:40")

    def test_a_second_tap_on_an_open_stretch_closes_its_note_after_the_clock_moved_its_words_on(self) -> None:
        running = [{**desk_rows.stretch("owner", "11:55", "13:00"), "to": None, "open": True}]
        frame = {"frame": {**with_sprints([{**FIXTURE, "lane": {"stretches": running}}]), "time": desk_rows.TIME}}
        step = 10 * 60 * 1000
        opened, moved, closed = render([desk_rows.LANE_START, frame, {"click": "lane-stretch"}, {"snapshot": True},
                                        {"clock": desk_rows.CLOCK + step}, {"snapshot": True},
                                        {"click": "lane-stretch"}, {"snapshot": True}])

        def notes(snap: dict) -> list[str]:
            return [full(n) for n in nodes(snap["projects"]) if has_class(n, "lane-note")]

        self.assertEqual(notes(opened), ["waiting on you, 11:55 to 13:00"])
        self.assertEqual(notes(moved), ["waiting on you, 11:55 to 13:10"], "an open note moves on with the page clock")
        self.assertEqual(notes(closed), [], "the second tap closes the note, whatever the clock did to its words")

    def test_the_messages_sit_in_a_closed_fold_after_the_report_and_a_second_tap_closes_the_row(self) -> None:
        frame = {"frame": with_sprints([FIXTURE])}
        (line,) = sprint_lines(render([START, frame, {"open": "sprint:" + ID}, {"snapshot": True}])[0])
        fold = detail(line)
        shown = visible(fold)
        children = fold["children"]
        (thread,) = [c for c in children if has_class(c, "sprint-thread")]
        self.assertEqual(thread["tag"], "details")
        self.assertFalse(thread["open"])
        self.assertEqual(thread["key"], "thread:" + ID)
        (summary,) = [c for c in thread["children"] if c["tag"] == "summary"]
        self.assertEqual(full(summary), "Messages")
        self.assertNotIn("keep going", " ".join(n["text"] for n in shown))
        order = [(c["cls"].split() or [c["tag"]])[0] for c in children]
        self.assertEqual([c for c in order if c in ("sp-work", "sp-done", "sprint-checks", "sprint-report", "next",
                                                    "sprint-thread", "tracker", "sprint-more")],
                         ["sp-work", "sp-done", "sprint-checks", "sprint-report", "next", "sprint-thread",
                          "tracker", "sprint-more"])
        self.assertEqual(order[-3:], ["sprint-thread", "tracker", "sprint-more"])
        key = "sprint:" + ID
        (back,) = render([START, frame, {"open": key}, {"close": key}, {"snapshot": True}])
        (closed_line,) = sprint_lines(back)
        head = {**FIXTURE, "now_text": FIXTURE["now_text"].split("\n")[0]}
        desk_rows.PageDeskRowsTest.closed_row(self, closed_line, head)

    def test_the_managers_note_lines_sit_under_their_own_label_after_the_last_report_group(self) -> None:
        fold = detail(opened())
        children = fold["children"]
        (report,) = [c for c in children if has_class(c, "sprint-report")]
        start = children.index(report) + 1
        self.assertEqual([c["tag"] for c in children[start:start + 4]], ["p"] * 4)
        self.assertEqual([full(c) for c in children[start:start + 4]],
                         ["The manager's notes", FIXTURE["status"], "Next: " + FIXTURE["next"],
                          "Task list: " + FIXTURE["milestone"]],
                         "the label and the three note lines follow the report together, with nothing between them")
        self.assertEqual([[k for k in ("report-notes", "report-status", "next", "milestone") if has_class(c, k)]
                          for c in children[start:start + 4]],
                         [["report-notes"], ["report-status"], ["next"], ["milestone"]])
        self.assertEqual(len([n for n in visible(fold) if has_class(n, "report-notes")]), 1, "one label")
        self.assertRegex(PAGE.read_text(encoding="utf-8"), r"(?m)^\.sprint-detail \.report-notes \{[^}\n]*color: var\(--ov2\)",
                         "the label's colour outranks `.sprint-detail p`")
        # A grouped report's picture is drawn once, after the Task list line.
        picture = {"id": "e" * 64, "line": "the upload bar at 390", "pair": None}
        (pictured,) = render([START, {"frame": with_sprints([{**FIXTURE, "pictures": [picture]}])},
                              {"open": "sprint:" + ID}, {"snapshot": True}])
        (pictured_line,) = sprint_lines(pictured)
        kids = detail(pictured_line)["children"]
        task = next(i for i, c in enumerate(kids) if has_class(c, "milestone"))
        self.assertEqual([i for i, c in enumerate(kids) if has_class(c, "pics")], [task + 1],
                         "one gallery, right after the Task list line")
        # An ungrouped report draws no label.
        ungrouped = {k: v for k, v in FIXTURE.items() if k != "report_groups"}
        (snap,) = render([START, {"frame": with_sprints([ungrouped])}, {"open": "sprint:" + ID}, {"snapshot": True}])
        (line,) = sprint_lines(snap)
        self.assertEqual([n for n in nodes(line) if has_class(n, "report-notes")], [])

    def test_a_report_with_no_groups_draws_the_note_lines_without_a_label(self) -> None:
        picture = {"id": "d" * 64, "line": "the upload bar at 1440", "pair": None}
        empty = {**FIXTURE, "report_groups": [], "pictures": [picture]}
        (snap,) = render([START, {"frame": with_sprints([empty])}, {"open": "sprint:" + ID}, {"snapshot": True}])
        (line,) = sprint_lines(snap)
        self.assertEqual([n for n in nodes(line) if has_class(n, "report-notes")], [], "no group, so no label")
        children = detail(line)["children"]
        (status,) = [i for i, c in enumerate(children) if has_class(c, "report-status")]
        kinds = [[k for k in ("report-status", "next", "pics", "milestone") if has_class(c, k)]
                 for c in children[status:status + 4]]
        self.assertEqual(kinds, [["report-status"], ["next"], ["pics"], ["milestone"]],
                         "the note lines run together, the report's pictures right after the Next line")
        self.assertEqual([full(c) for c in children[status:status + 2]],
                         [FIXTURE["status"], "Next: " + FIXTURE["next"]])

    def test_a_tap_on_the_rows_head_opens_the_row_and_a_second_tap_on_it_closes_it(self) -> None:
        frame = {"frame": with_sprints([FIXTURE])}
        shut, opened_row, closed_again = render([
            START, frame, {"snapshot": True}, {"click": "sp-head"}, {"snapshot": True},
            {"click": "sp-head"}, {"snapshot": True}])
        states = []
        for snap in (shut, opened_row, closed_again):
            (line,) = sprint_lines(snap)
            states.append(detail(line)["open"])
        self.assertEqual(states, [False, True, False])

    def folds(self, line: dict) -> tuple[dict, dict, dict]:
        """The row's sprint, Messages and Evidence folds, found by key."""
        found = {}
        for key in ("sprint:" + ID, "thread:" + ID, "evidence:" + ID + "#1"):
            (found[key],) = [n for n in nodes(line) if n["tag"] == "details" and n["key"] == key]
        return found["sprint:" + ID], found["thread:" + ID], found["evidence:" + ID + "#1"]

    def test_the_messages_and_evidence_folds_stay_as_left_when_only_the_row_redraws(self) -> None:
        frame = {"frame": with_sprints([FIXTURE])}
        opened_row = [START, frame, {"open": "sprint:" + ID}]
        both = [{"open": "thread:" + ID}, {"open": "evidence:" + ID + "#1"}]
        redraw = [{"click": "tell-open"}, {"snapshot": True}]
        (kept,) = render([*opened_row, *both, *redraw])
        (shut,) = render([*opened_row, *both, {"close": "thread:" + ID}, {"close": "evidence:" + ID + "#1"}, *redraw])
        for snap, want in ((kept, True), (shut, False)):
            (line,) = sprint_lines(snap)
            self.assertEqual([n for n in nodes(line) if has_class(n, "tell-open")], [], "the row did redraw")
            self.assertEqual(len([n for n in nodes(line) if has_class(n, "tell")]), 1, "the row did redraw")
            sprint, thread, evidence = self.folds(line)
            self.assertIs(sprint["open"], True)
            self.assertIs(thread["open"], want)
            self.assertIs(evidence["open"], want)
            for fold, words in ((thread, "keep going"), (evidence, "Seen this morning on #104, proven by a replay")):
                if want:
                    self.assertIn(words, visible_text(fold))
                else:
                    self.assertNotIn(words, visible_text(fold))

    def test_the_messages_and_evidence_folds_stay_open_across_a_new_frame(self) -> None:
        frame = {"frame": with_sprints([FIXTURE])}
        (kept,) = render([START, frame, {"open": "sprint:" + ID}, {"open": "thread:" + ID},
                          {"open": "evidence:" + ID + "#1"}, frame, {"snapshot": True}])
        (line,) = sprint_lines(kept)
        _, thread, evidence = self.folds(line)
        self.assertIs(thread["open"], True)
        self.assertIs(evidence["open"], True)
        self.assertIn("keep going", visible_text(thread))
        self.assertIn("Seen this morning on #104, proven by a replay", visible_text(evidence))
