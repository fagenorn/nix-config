"""The desk page draws each running sprint as one closed calm row (#1806)."""
import copy
import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_page import REPORTED, START, full, has_class, nodes, render, sprint_lines, utc, visible, with_sprints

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
        turns = {"text": "1 waits on you, 1 on the lead, 4 moving on their own, 1 paused until",
                 "until": THRESHOLD, "order": [ids[n] for n in "abcdegf"]}
        frame = {**with_sprints([by[n] for n in "fcdaebg"]), "turns": turns}

        def drawn(view):
            (snap,) = render([START, {"frame": view}, {"snapshot": True}])
            return snap, [full(n)[-1] for n in nodes(snap["projects"]) if has_class(n, "title-line")]

        snap, titles = drawn(frame)
        self.assertEqual(titles, list("abcdegf"))
        everything = nodes(snap["projects"])
        (count,) = [n for n in everything if has_class(n, "turn-count")]
        self.assertEqual(full(count), "1 waits on you, 1 on the lead, 4 moving on their own, 1 paused until Thu 04:30")
        (blocks,) = [n for n in everything if n["tag"] == "ul" and has_class(n, "sprint-blocks")]
        self.assertLess(everything.index(count), everything.index(blocks))
        labels = [[full(n) for n in nodes(line) if has_class(n, "sprint-ball")] for line in sprint_lines(snap)]
        self.assertEqual(labels[3], ["may be stuck"])
        self.assertEqual([has_class(n, "needs") for line in sprint_lines(snap) for n in nodes(line)
                          if has_class(n, "sprint-ball")], [True] + [False] * 6)
        _, titles = drawn({**frame, "turns": {**turns, "order": [ids["a"]]}})
        self.assertEqual(titles, list("afcdebg"), "a sprint missing from the order comes last, in view order")
        snap, titles = drawn(with_sprints([by[n] for n in "fcdaebg"]))
        self.assertEqual(titles, list("fcdaebg"))
        self.assertEqual([n for n in nodes(snap["projects"]) if has_class(n, "turn-count")], [])
