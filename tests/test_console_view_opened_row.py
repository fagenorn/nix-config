"""A reported sprint's entry carries the facts its opened row reads (#1794): the finished and next sentences,
the tasks-done line, the grouped report with issue links, and each live fault as one sentence with its evidence.

Run: just agent-workflow-tests
"""
import dataclasses
import unittest

from agent_tools.console.sprints import LiveFault

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_view import A, MIN, R, entry, iso, line, reported, started

TIER = "fast"

TITLES = {101: "Resume a broken upload", 102: "Save a checkpoint per part", 103: "Show the retry button",
          104: "Count the parts sent", 105: "Warn about a stale link"}
ISSUES = ((101, "building"), (102, "plan review"), (103, "queued"), (104, "landed"), (105, "held"))
SLUG = "acme/uploader"  # the repository the titles are read from; the project's id is "p00"
FAULT = LiveFault(1, iso(R), 104, "uploads restart from zero", "this morning", "a replay of the log")


def shown(**changes):
    sprint = dataclasses.replace(reported(started(A), R, issues=ISSUES), **changes)
    sprint = dataclasses.replace(sprint, report=dataclasses.replace(sprint.report, finished=(104,)))
    return entry(line(sprint, R + MIN, issue_titles={sprint.project_id: TITLES}, issue_repos={sprint.project_id: SLUG}))


def shown_with(issues, finished, titles, repos=True):
    sprint = reported(started(A), R, issues=issues)
    sprint = dataclasses.replace(sprint, report=dataclasses.replace(sprint.report, finished=finished))
    return entry(line(sprint, R + MIN, issue_titles={sprint.project_id: titles},
                      issue_repos={sprint.project_id: SLUG} if repos else None))


class ViewOpenedRowTest(unittest.TestCase):
    def test_a_one_task_sprint_reads_one_task_done_and_shows_only_its_group(self):
        got = shown_with(issues=((104, "landed"),), finished=(104,), titles={104: "Count the parts sent"})
        self.assertEqual(got["done_text"], "1 of 1 task done")
        self.assertEqual(got["report_groups"], [
            {"group": "landed", "text": "Done", "issues": [
                {"issue": 104, "title": "Count the parts sent", "url": "https://github.com/acme/uploader/issues/104"}]}])
        self.assertEqual(got["finished_text"], "Just finished: “Count the parts sent”")
        self.assertIsNone(got["next_text"])

    def test_a_report_link_names_the_repository_slug_not_the_project_id(self):
        got = shown_with(issues=((104, "landed"),), finished=(104,), titles={104: "Count the parts sent"})
        (task,) = got["report_groups"][0]["issues"]
        self.assertEqual(task["url"], "https://github.com/acme/uploader/issues/104")
        self.assertNotIn("p00", task["url"])

    def test_a_report_link_is_null_while_the_projects_slug_is_unknown(self):
        got = shown_with(issues=((104, "landed"),), finished=(104,), titles={104: "Count the parts sent"},
                         repos=False)
        self.assertEqual(got["report_groups"], [
            {"group": "landed", "text": "Done", "issues": [
                {"issue": 104, "title": "Count the parts sent", "url": None}]}])

    def test_an_untitled_task_keeps_its_place_in_its_group(self):
        got = shown_with(issues=((104, "landed"), (105, "held"), (106, "held")), finished=(104,),
                         titles={104: "Count the parts sent", 105: "Follow up on #7"})
        self.assertEqual(got["done_text"], "1 of 3 tasks done")
        self.assertEqual([g["group"] for g in got["report_groups"]], ["landed", "held"])
        self.assertEqual(got["report_groups"][1]["issues"], [
            {"issue": 105, "title": None, "url": "https://github.com/acme/uploader/issues/105"},
            {"issue": 106, "title": None, "url": "https://github.com/acme/uploader/issues/106"}])

    def test_a_reported_sprint_carries_its_opened_row_parts(self):
        got = shown(faults=(FAULT,))
        self.assertEqual(got["finished_text"], "Just finished: “Count the parts sent”")
        self.assertEqual(got["next_text"], "Next: “Show the retry button”")
        self.assertEqual(got["done_text"], "1 of 5 tasks done")
        url = "https://github.com/acme/uploader/issues/{}"
        self.assertEqual(got["report_groups"], [
            {"group": "delivery", "text": "Working now", "issues": [
                {"issue": 101, "title": "Resume a broken upload", "url": url.format(101)},
                {"issue": 102, "title": "Save a checkpoint per part", "url": url.format(102)}]},
            {"group": "queued", "text": "Next", "issues": [
                {"issue": 103, "title": "Show the retry button", "url": url.format(103)}]},
            {"group": "landed", "text": "Done", "issues": [
                {"issue": 104, "title": "Count the parts sent", "url": url.format(104)}]},
            {"group": "held", "text": "Waiting for proof it works", "issues": [
                {"issue": 105, "title": "Warn about a stale link", "url": url.format(105)}]}])
        (fault,) = got["live_faults"]
        self.assertEqual(fault["hit_text"], "Users hit: uploads restart from zero")
        self.assertEqual(fault["evidence_text"], "Seen this morning on #104, proven by a replay of the log")
        self.assertEqual(fault["text"], "Fault users meet now in production on #104: uploads restart from zero, "
                                        "seen this morning, proven by a replay of the log")
        self.assertEqual(got["now_text"], "Working on: \u201cResume a broken upload\u201d and "
                                          "\u201cSave a checkpoint per part\u201d\n"
                                          "Just finished: \u201cCount the parts sent\u201d\n"
                                          "Next: \u201cShow the retry button\u201d")
        self.assertIsNone(got["work_text"])
        self.assertEqual(got["legend"], [{"group": "landed", "count": 1, "text": "1 done"},
                                         {"group": "delivery", "count": 2, "text": "2 in work"},
                                         {"group": "queued", "count": 1, "text": "1 waiting to start"},
                                         {"group": "held", "count": 1, "text": "1 waiting for a check"}])
        self.assertEqual(got["progress_text"], "1 done, 2 in work, 1 waiting to start, 1 waiting for a check")
        self.assertEqual(got["next"], "start the resume slice")
