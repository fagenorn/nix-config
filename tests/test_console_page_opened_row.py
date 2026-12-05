"""An opened sprint row reads in one order: just finished, next, tasks done with its grid, the problems and the
grouped report with small issue links (#1794). The closed row stays 1806's.

Run: just agent-workflow-tests
"""
import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_page import REPORTED, START, detail, full, has_class, render, sprint_lines, utc, visible, with_sprints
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
                     "proven": "a replay", "at": utc(0), "text": FAULT_TEXT}],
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
        self.assertEqual(full(shown[first("live-fault-text")]), FAULT_TEXT)
        self.assertEqual(full(shown[first("next")]), "Next: start the resume slice")
        self.assertEqual([n for n in shown if "lane" in n["cls"]], [])
        (closed,) = render([START, {"frame": with_sprints([FIXTURE])}, {"snapshot": True}])
        (closed_line,) = sprint_lines(closed)
        # A titled row's head carries the first line of its reading only.
        head = {**FIXTURE, "now_text": FIXTURE["now_text"].split("\n")[0]}
        desk_rows.PageDeskRowsTest.closed_row(self, closed_line, head)
