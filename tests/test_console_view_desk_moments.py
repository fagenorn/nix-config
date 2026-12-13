"""A sprint row reads what is going on, with a wait or an open card beside it and never in its place (#2303)."""
import dataclasses
import unittest

from agent_tools.console import view
from agent_tools.console.deliveries import DeliveryState, IssueStage
from agent_tools.console.sprints import LOOK_POSTING, NOW_DECISION_TEXT, Question

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .console_screenshot_desk_moments import MOMENTS
from .console_desk_moments import (
    CARD_QUESTION, COLLEAGUE, HELPER_REASON, STATED_UNTIL, TITLES, WAIT_REASON, deaf_only, folded_sprint, moment_1, moment_2, moment_3, moment_4,
    moment_5, moment_6, moment_8, moment_9, moment_10)
from .test_console_engine_runs import LIVE
from .test_console_sprint_engine import engine_state
from .test_console_view import (
    A, MIN, R, SEVEN, entry, iso, line, open_item, out, reported, session, started, state, with_manager)
from .test_console_view_held_sprint import HeldSprintViewTest

TIER = "fast"

BUILDING = "Building 3 issues: “Resume the import”, “Retry on a crash” and 1 more"


def row(view):
    got = entry(view)
    return got["turn_text"], got["now_text"], got["now_until"]


class DeskMomentsTest(unittest.TestCase):
    def test_a_sprint_with_deliveries_moving_reads_what_is_built_beside_a_wait_or_an_open_card(self):
        one = moment_1()
        self.assertEqual(row(one), ("moving on its own", BUILDING, None))
        self.assertEqual(one["next_expected"], STATED_UNTIL)
        self.assertEqual(row(moment_2()), ("waits on you", BUILDING, None))
        quota = moment_1(capacity=out())
        self.assertEqual(row(quota), ("paused until", BUILDING, None))

    def test_a_stalled_sprint_reads_nothing_is_running_with_or_without_an_open_card(self):
        self.assertEqual(row(moment_3()), ("waits on you", "nothing is running", None))
        self.assertEqual(row(moment_3(answered=True)), ("may be stuck", "nothing is running", None))

    def test_an_open_card_beside_a_newer_stated_wait_reads_the_wait_and_its_reason_under_a_quiet_card_count(self):
        def read(view):
            got = entry(view)
            return got["turn_text"], got["now_text"], got["now_until"], got["now_reason"]

        # The fold keeps a stated time as the checked report writes it: whole seconds, `+00:00`.
        # The sentence is the manager's wait, not the reader's: the tag counts the open card, quietly (#2401).
        waits = ("1 card open", "waiting until", "2026-11-12T12:01:00+00:00", WAIT_REASON)
        self.assertEqual(read(moment_5()), waits)
        self.assertEqual((entry(moment_5())["turn"], entry(moment_5())["turn_until"]), ("paused", None))
        self.assertEqual(moment_5()["turns"], {"text": "1 waiting, not on you", "until": None, "order": [A]},
                         "the line above the rows counts it as waiting, never as paused")
        (card,) = moment_5()["inbox"]["open"]
        self.assertEqual((card["headline"], card["waiting_since"]), (CARD_QUESTION, iso(R - 10 * MIN)),
                         "the old card stays open beside the wait")
        idle = moment_5(now=R + 120 * MIN, until=iso(R + 240 * MIN))
        self.assertEqual(read(idle), ("1 card open", "waiting until", "2026-11-12T14:01:00+00:00", WAIT_REASON),
                         "a quiet sprint with work queued reads the wait, not that nothing is running")
        for name, view in (("no stated wait", moment_5(until=None, reason=None)),
                           ("a wait that has passed", moment_5(until=iso(R + 3 * MIN))),
                           ("a wait with no reason", moment_5(reason=None))):
            with self.subTest(name):
                self.assertEqual(read(view), ("waits on you", NOW_DECISION_TEXT, None, None))

    def test_a_sprint_that_finished_work_since_its_card_opened_reads_what_just_finished_beside_the_card(self):
        def read(view):
            got = entry(view)
            return got["turn_text"], got["now_text"]

        self.assertEqual(read(moment_6()), ("waits on you", "Just finished: \u201cResume the import\u201d"))
        (open_card,) = moment_6()["inbox"]["open"]
        self.assertEqual(open_card["headline"], CARD_QUESTION, "the card stays open beside what just finished")
        card = ("waits on you", NOW_DECISION_TEXT)
        for name, view in (("finished before the card opened", moment_6(opened=R + 3 * MIN, finished=R + 2 * MIN)),
                           ("carried forward by a later report", moment_6(opened=R + 3 * MIN, finished=R + 2 * MIN, later=R + 4 * MIN)),
                           ("finished the instant the card opened", moment_6(opened=R + 2 * MIN)),
                           ("nothing finished", moment_6(finished=None))):
            with self.subTest(name):
                self.assertEqual(read(view), card)

    def test_work_finished_one_microsecond_after_the_card_opened_reads_as_finished(self):
        # The milliseconds below carry a thousandth: one microsecond after the card opened.
        got = entry(moment_6(opened=R + 2 * MIN, finished=R + 2 * MIN + 0.001))["now_text"]
        self.assertEqual(got, "Just finished: \u201cResume the import\u201d")

    def test_a_replaced_question_and_a_look_card_still_posting_keep_their_age_against_work_finished_since(self):
        landed = tuple((n, "landed" if n == 4 else stage) for n, stage in SEVEN)
        sprint = folded_sprint((R, SEVEN, {}), (R + 2 * MIN, landed, {}))
        replacing = Question(2, 0, iso(R + 3 * MIN), False, "Which store?", "the slice", ("a", "b"), "a",
                             first_asked=iso(R + MIN))
        pending = Question(3, 0, iso(R + MIN), False, "Which look?", "the slice", ("a", "b"), "a", answer="a",
                           look_state=LOOK_POSTING)
        for name, question in (("a replaced question keeps the age of the first one asked", replacing),
                               ("an answered look card still posting", pending)):
            with self.subTest(name):
                got = entry(view.derive_view([state("p00", 1)], sprints={A: dataclasses.replace(sprint, questions=(question,))},
                                             now_ms=R + 5 * MIN, issue_titles=TITLES))
                self.assertEqual((got["turn_text"], got["now_text"]),
                                 ("waits on you", "Just finished: \u201cResume the import\u201d"))

    def test_a_delivery_session_working_on_the_sprints_issue_keeps_nothing_is_running_off_the_row(self):
        held = HeldSprintViewTest.held
        now = R + 120 * MIN
        delivering = {("d1", "wf_1"): DeliveryState("d1", "wf_1", 1, (IssueStage(12, "building"),))}
        card = {("p00", "k1"): open_item("p00", "k1", 13)}
        for working, text in (("working", NOW_DECISION_TEXT), ("idle", "nothing is running")):
            with self.subTest(working):
                got = entry(line(held, now, card, sessions=[session("d1", working)], deliveries=delivering))
                self.assertEqual((got["turn_text"], got["now_text"]), ("waits on you", text))
        quiet = entry(line(held, now, sessions=[session("d1", "working")], deliveries=delivering))
        self.assertNotEqual(quiet["now_text"], "nothing is running", "no card: the quiet fallback keeps its words too")

    def test_a_stalled_manager_or_one_making_no_progress_reads_nothing_is_running_beside_its_card(self):
        base = reported(with_manager(started(A)), R)
        for field, value in (("stalled", "launch failed"), ("no_progress_at", iso(R))):
            with self.subTest(field):
                got = entry(line(dataclasses.replace(base, **{field: value}), R + 120 * MIN))
                self.assertEqual((got["ball"], got["turn_text"], got["now_text"]),
                                 ("owner", "waits on you", "nothing is running"))
                moving = entry(line(dataclasses.replace(base, **{field: value}), R + 120 * MIN,
                                    engine_runs=[engine_state("sprint-moving.jsonl", LIVE, issue=4)]))
                self.assertEqual((moving["turn_text"], moving["now_text"]), ("waits on you", "Building 1 issue"))

    def test_the_headline_counts_only_the_open_cards_and_names_a_deaf_sprint_left_alone(self):
        statement = moment_4()["statement"]
        self.assertEqual(statement["inbox_items"], len(moment_4()["inbox"]["open"]))
        self.assertEqual((statement["inbox_items"], statement["headline"]), (5, "5 cards need you"))
        deaf = deaf_only()["statement"]
        self.assertEqual((deaf["inbox_items"], deaf["headline"], deaf["sentence"]),
                         (0, view.DEAF_HEADLINE, "Bring Ship the importer's manager back, or drop it."))
        self.assertEqual(view.DEAF_HEADLINE, "A sprint's manager cannot hear the console")

    def test_the_colleague_moment_holds_a_held_sprint_a_colleagues_card_and_an_owners_card(self):
        shown = moment_8()
        statement = shown["statement"]
        self.assertEqual((statement["inbox_items"], statement["headline"]), (2, "2 cards need you"))
        reasons = [item["reason"] for item in shown["inbox"]["open"]]
        self.assertEqual(sorted(reasons[:2]), ["held_sprint", "question"])
        self.assertEqual(reasons[2:], ["brief"])
        brief = shown["inbox"]["open"][-1]
        self.assertEqual((brief["to"], brief["waits_on"]), (COLLEAGUE, "Waits on " + COLLEAGUE + "; you may answer too"))
        rows = {sprint["turn_text"] for project in shown["entries"] for sprint in project["sprints"]}
        self.assertIn("waits on " + COLLEAGUE, rows)
        self.assertEqual(shown["turns"]["text"], "1 waits on you, 1 may be stuck, 1 waiting, not on you",
                         "the colleague's row is counted as waiting, not on you, never dropped")


class DeskMomentsViewTest(unittest.TestCase):
    def test_the_helper_wait_moments_read_the_helper_alive_then_gone_with_its_age(self):
        alive = entry(moment_9())
        self.assertEqual(alive["helper"], {"kind": "delivery", "name": HELPER_REASON, "alive": True,
                                           "since": iso(R), "waited_text": "waited 12 min"})
        gone = entry(moment_10())
        self.assertEqual(gone["helper"], {"kind": "delivery", "name": HELPER_REASON, "alive": False,
                                          "since": iso(R), "waited_text": "waited 12 min"})
        self.assertNotEqual(gone["now_text"], "waiting until")
        self.assertNotEqual(gone["ball"], "waiting")
        self.assertEqual((alive["turn_text"], alive["sign"]), ("moving on its own", "moving"))
        self.assertEqual((gone["turn_text"], gone["sign"]), ("may be stuck", "nobody"))
        table = next(rows for number, _, _, _, rows in MOMENTS if number == 10)
        self.assertEqual([(gone["turn_text"], gone["now_text"])], table)
