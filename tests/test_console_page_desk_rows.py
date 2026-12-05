"""The desk page draws each running sprint as one closed calm row (#1806)."""
import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_page import REPORTED, START, full, has_class, nodes, render, sprint_lines, top, utc, with_sprints

TIER = "fast"

# The classes a closed row may carry: the row, its head, the mark, the project and title, the label and the sentence.
CLOSED_ROW = {"sprint", "sp-head", "sic", "sp-who", "sp-project", "title-line", "sprint-ball", "sp-now", "now-until", "until",
              "sp-faults", "needs", "st-go", "st-wait", "st-dim", "sic-play", "sic-pause", "sic-dashed"}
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


def outside(line):
    """The row's nodes outside its sprint-detail fold, summary and all."""
    return top(line)


class PageDeskRowsTest(unittest.TestCase):
    def test_a_closed_row_shows_one_label_and_one_sentence_and_no_grid_count_or_lane(self) -> None:
        (snap,) = render([START, {"frame": with_sprints(list(SEVEN))}, {"snapshot": True}])
        lines = sprint_lines(snap)
        self.assertEqual(len(lines), 7)
        for sprint, line in zip(SEVEN, lines):
            with self.subTest(sprint["title"]):
                shown = outside(line)
                classes = {c for n in shown for c in n["cls"].split()}
                self.assertLessEqual(classes, CLOSED_ROW, "only the closed row's parts lie outside the fold")
                self.assertEqual([n["tag"] for n in shown if n["tag"] in ("button", "input", "textarea", "select", "a")],
                                 [], "no Tell box, retry or link outside the fold")
                self.assertEqual([full(n) for n in shown if has_class(n, "sp-project")], ["owner/p00"])
                self.assertEqual([full(n) for n in shown if has_class(n, "title-line")], [sprint["title"]])
                (label,) = [n for n in shown if has_class(n, "sprint-ball")]
                self.assertTrue(full(label).startswith(sprint["turn_text"]), full(label))
                self.assertIs(has_class(label, "needs"), sprint["turn"] == "owner")
                (sentence,) = [n for n in shown if has_class(n, "sp-now")]
                self.assertTrue(full(sentence).startswith(sprint["now_text"]), full(sentence))
                faults = [full(n) for n in shown if has_class(n, "sp-faults")]
                self.assertEqual(faults, [] if sprint["faults_text"] is None else [sprint["faults_text"]])
                (fold,) = [n for n in nodes(line) if n["tag"] == "details" and has_class(n, "sprint-detail")]
                self.assertFalse(fold["open"])
        self.assertEqual([has_class(n, "needs") for n in nodes(snap["projects"]) if has_class(n, "sprint-ball")],
                         [True, False, False, False, False, False, False])
        paused = [full(n) for n in nodes(lines[5]) if has_class(n, "sprint-ball")]
        self.assertEqual(paused, ["paused until Thu 04:30"])
