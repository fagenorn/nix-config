"""A held check without steps is withheld, and its sprint's manager is asked once for them (issue 1791).

Run: just agent-workflow-tests
"""
import dataclasses
import unittest
from pathlib import Path

from agent_tools.console import event_log, held_check, sprints
from agent_tools.console.event_log import Event
from agent_tools.console.sprints import Message, sprint_states

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_messages import PARTS, life
from .test_console_view import (
    REPORT_ROW, A, MIN, R, T0, entry, line, message_at, message_row, message_rows, messaged_row, reported, started)

TIER = "fast"
KEY = "octo/p00#7/ac1"
ASKED = "The owner has not been asked the held check"


def sprint_rows(seq, project, sprint, issues, inbox=()):
    """The rows of one open sprint of `project` whose report names `issues` and `inbox`."""
    row = {"sprint_id": sprint}
    rows = [(event_log.GOAL_STATED, {"goal": "make the importer resumable"}),
            (event_log.MANAGER_STARTED, {"profile": "work", "session_name": "m"}),
            (event_log.BRIEF_SENT, {"version": 1, "goal": "g", "brief": PARTS}),
            (event_log.BRIEF_APPROVED, {"version": 1, "goal": "g"}),
            (event_log.SPRINT_REPORTED, {"report": {**REPORT_ROW,
                                                    "issues": [{"issue": i, "stage": "building"} for i in issues],
                                                    "inbox": list(inbox)}})]
    return [Event(seq + n, message_at(seq + n), kind, project, {**row, **payload})
            for n, (kind, payload) in enumerate(rows)]


def extra_row(seq, project, sprint, kind, payload):
    return Event(seq, message_at(seq), kind, project, {"sprint_id": sprint, **payload})


def bare(issue=7, key=KEY, **more):
    return {"key": key, "issue": issue, "reason": "held-review", "question": "The card reads right",
            "criterion": 1, "check_id": "", "steps_missing": True, **more}


def states_of(rows):
    return sprint_states(rows).values()


class WithholdTest(unittest.TestCase):
    def test_a_bare_item_named_by_an_open_sprint_is_withheld_and_asked_for(self):
        rows = sprint_rows(1, "owner/p00", "s1", (7,))
        folded = sprint_states(rows)["s1"]
        self.assertEqual(folded.project_id, "owner/p00")
        self.assertIn(7, {i for i, _ in folded.report.issues})
        item = bare()
        self.assertEqual(
            held_check.withhold("owner/p00", [item], states_of(rows)),
            ([], [{"sprint_id": "s1", "goal": "make the importer resumable", "text": held_check.ask_text(item),
                   "check": KEY}]))

    def test_an_item_with_steps_or_without_the_member_is_shown(self):
        states = states_of(sprint_rows(1, "owner/p00", "s1", (7,)))
        with_steps = bare(steps_missing=False)
        without = {k: v for k, v in bare(key="octo/p00#7/ac2").items() if k != "steps_missing"}
        self.assertEqual(held_check.withhold("owner/p00", [with_steps, without], states),
                         ([with_steps, without], []))

    def test_a_stopped_or_ended_or_other_project_sprint_does_not_withhold(self):
        item = bare()
        base = sprint_rows(1, "owner/p00", "s1", (7,))
        stopped = base + [extra_row(10, "owner/p00", "s1", event_log.SPRINT_STOP_REQUESTED, {"goal": "g"}),
                          extra_row(11, "owner/p00", "s1", event_log.MANAGER_STOPPED, {"goal": "g"})]
        closed = base + [extra_row(10, "owner/p00", "s1", event_log.SPRINT_CLOSED, {"goal": "g", "closing": {
            "summary": "Importer resumes", "issues": [{"issue": 7, "stage": "landed"}],
            "differently": "nothing"}})]
        for label, rows in (("stopped", stopped), ("ended", closed),
                            ("other project", sprint_rows(1, "owner/p01", "s1", (7,)))):
            with self.subTest(label):
                folded = sprint_states(rows)["s1"]
                if label == "stopped":
                    self.assertIsNotNone(folded.stopped_at)
                if label == "ended":
                    self.assertIsNotNone(sprints.ended_at(folded))
                self.assertEqual(held_check.withhold("owner/p00", [item], states_of(rows)), ([item], []))
        with self.subTest("named only in the inbox"):
            rows = sprint_rows(1, "owner/p00", "s1", (), inbox=(7,))
            shown, asks = held_check.withhold("owner/p00", [item], states_of(rows))
            self.assertEqual((shown, len(asks)), ([], 1))

    def test_an_asked_check_stays_withheld_and_is_not_asked_again(self):
        rows = sprint_rows(1, "owner/p00", "s1", (7,)) + [
            extra_row(20, "owner/p00", "s1", event_log.SPRINT_MESSAGED,
                      {"goal": "g", "text": "ask", "check": KEY})]
        self.assertEqual(held_check.withhold("owner/p00", [bare()], states_of(rows)), ([], []))

    def test_a_request_to_a_sprint_that_ended_does_not_hold_back_a_new_sprints(self):
        asked = extra_row(10, "owner/p00", "s1", event_log.SPRINT_MESSAGED, {"goal": "g", "text": "ask", "check": KEY})
        closing = {"summary": "Importer resumes", "issues": [{"issue": 7, "stage": "landed"}],
                   "differently": "nothing"}
        closed = extra_row(11, "owner/p00", "s1", event_log.SPRINT_CLOSED, {"goal": "g", "closing": closing})
        stopped = [extra_row(11, "owner/p00", "s1", event_log.SPRINT_STOP_REQUESTED, {"goal": "g"}),
                   extra_row(12, "owner/p00", "s1", event_log.MANAGER_STOPPED, {"goal": "g"})]
        for label, end in (("closed", [closed]), ("stopped", stopped)):
            with self.subTest(label):
                rows = [*sprint_rows(1, "owner/p00", "s1", (7,)), asked, *end, *sprint_rows(20, "owner/p00", "s2", (7,))]
                shown, asks = held_check.withhold("owner/p00", [bare()], states_of(rows))
                self.assertEqual((shown, [row["sprint_id"] for row in asks]), ([], ["s2"]))

    def test_a_request_to_the_former_of_two_open_sprints_is_repeated_to_the_current_one_once(self):
        rows = [*sprint_rows(1, "owner/p00", "s1", (7,)),
                extra_row(10, "owner/p00", "s1", event_log.SPRINT_MESSAGED, {"goal": "g", "text": "ask", "check": KEY}),
                *sprint_rows(20, "owner/p00", "s2", (7,))]
        self.assertEqual([row["sprint_id"] for row in held_check.withhold("owner/p00", [bare()], states_of(rows))[1]],
                         ["s2"])
        rows.append(extra_row(30, "owner/p00", "s2", event_log.SPRINT_MESSAGED,
                              {"goal": "g", "text": "ask", "check": KEY}))
        self.assertEqual(held_check.withhold("owner/p00", [bare()], states_of(rows)), ([], []))

    def test_an_answered_item_is_shown_and_never_asked_for(self):
        states = states_of(sprint_rows(1, "owner/p00", "s1", (7,)))
        item = bare(answered=True)
        self.assertEqual(held_check.withhold("owner/p00", [item], states), ([item], []))

    def test_two_naming_sprints_get_one_request_on_the_latest(self):
        rows = sprint_rows(1, "owner/p00", "s1", (7,)) + sprint_rows(20, "owner/p00", "s2", (7,))
        shown, asks = held_check.withhold("owner/p00", [bare()], states_of(rows))
        self.assertEqual(shown, [])
        self.assertEqual([row["sprint_id"] for row in asks], ["s2"])

    def test_the_request_text_names_the_check_and_fits_a_message(self):
        review = bare(criterion=3, question="The card reads right")
        self.assertEqual(held_check.check_name(review), "AC3")
        self.assertEqual(held_check.ask_text(review), (
            'The owner has not been asked the held check AC3 of issue #7 ("The card reads right"): its criterion '
            'gives no steps and no pass condition. Under that criterion in the issue body, add a "Steps:" (or '
            '"Where:") line and a "Pass:" line, and a "Why:" line saying why only the owner can check it. The card '
            'reaches the owner at the console\'s next read.'))
        ask = {"key": KEY, "issue": 7, "reason": "manual-check", "check_id": "AC4", "question": "q"}
        self.assertEqual(held_check.check_name(ask), "AC4")
        self.assertEqual(held_check.check_name({**ask, "check_id": ""}), KEY)
        self.assertLessEqual(len(held_check.ask_text(bare(question="x" * 5000))), sprints.MAX_MESSAGE_CHARS)


class StepsMessageTest(unittest.TestCase):
    def test_a_messaged_row_with_a_check_folds_to_a_steps_message_the_inbox_returns(self):
        rows = message_rows(messaged_row(3, "plain"),
                            message_row(4, event_log.SPRINT_MESSAGED, {"goal": "g", "text": "ask", "check": KEY}))
        plain, steps = sprint_states(rows)["a" * 16].messages
        self.assertEqual((plain.kind, plain.check), ("text", None))
        self.assertEqual((steps.kind, steps.check), ("steps", KEY))
        self.assertEqual(sprints.inbox_entry(steps)["check"], KEY)
        self.assertEqual(sprints.inbox_entry(steps)["kind"], "steps")
        self.assertNotIn("check", sprints.inbox_entry(plain))

    def test_the_owners_sprint_block_leaves_the_steps_message_out(self):
        rows = message_rows(
            message_row(3, event_log.BRIEF_SENT, {"version": 1, "goal": "g", "brief": PARTS}),
            message_row(4, event_log.BRIEF_APPROVED, {"version": 1, "goal": "g"}),
            message_row(5, event_log.SPRINT_MESSAGED, {"goal": "g", "text": "ask", "check": KEY}),
            messaged_row(6, "from the owner"))
        shown = [m for m in life(rows, 7 * MIN)["messages"] if m["kind"] != "approved"]
        self.assertEqual([m["text"] for m in shown], ["from the owner"])

    def test_a_delivered_steps_request_does_not_read_as_the_owners_unread_message(self):
        base = reported(started(A), R)
        baseline = entry(line(base, R + 4 * MIN))["now_text"]
        unread_text = "waiting for the manager to read your message"
        for kind, check in (("steps", KEY), ("text", None)):
            with self.subTest(kind):
                message = Message(9, kind, T0, None, "ask", delivered_at=T0, check=check)
                shown = entry(line(dataclasses.replace(base, messages=(message,)), R + 4 * MIN))["now_text"]
                if kind == "steps":
                    self.assertEqual(shown, baseline)
                    self.assertNotEqual(shown, unread_text)
                else:
                    self.assertEqual(shown, unread_text)


CONTRACT = Path(__file__).resolve().parents[1] / "python/agent_tools/console/manager-contract.md"


class ContractTest(unittest.TestCase):
    def test_the_manager_contract_says_how_to_answer_a_steps_message(self):
        text = CONTRACT.read_text(encoding="utf-8")
        self.assertIn("## A held check with no steps", text)
        section = text.split("## A held check with no steps", 1)[1].split("\n## ", 1)[0]
        for needle in ("`steps`", "Steps:", "Where:", "Pass:", "Why:"):
            with self.subTest(needle=needle):
                self.assertIn(needle, section)


if __name__ == "__main__":
    unittest.main()
