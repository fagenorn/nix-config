"""Conversations list only the owner's own threads and messages (issue 2865, ADR-console-149)."""

import json
import unittest

from agent_tools.console import event_log, project_question, sprints
from agent_tools.console.view import derive_view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_view import MESSAGE_SID, R, message_at, message_row, message_rows, messaged_row, state

TIER = "fast"

# 130 characters over two sentences: its subject is the first sentence, never a clipped one.
LONG = "Does the invoice list keep the customer name and the amount due in view on a phone? Please look at it before the release goes out."
FIRST = "Does the invoice list keep the customer name and the amount due in view on a phone?"
TYPED_BODY = json.dumps({"project_id": "p00", "sprint_id": MESSAGE_SID, "text": "Hold the release until Friday", "typed": True}).encode()


def asked(question_id, text, seq, by=None, thread_id=None):
    return project_question.AskedQuestion(question_id, text, message_at(seq), seq, state=project_question.ANSWERED, answer="Yes.",
                                          answered_at=message_at(seq), thread_id=thread_id, by=by)


def conversations(rows, questions):
    folded = sprints.sprint_states(rows)
    view = derive_view([state("p00", 1)], sprints=folded, project_questions={"p00": questions}, now_ms=R)
    return view, folded


class OwnerConversationsTest(unittest.TestCase):
    def test_the_owners_thread_and_typed_message_are_conversations_and_the_leads_and_managers_messages_are_not(self):
        # The AC5 inputs: one owner Ask thread, two messages the lead posted (no typed mark), one console message to the manager (low allowance).
        reviewed = message_rows(
            messaged_row(3, "Slice one is ready for review"), messaged_row(4, "Slice two is building"),
            message_row(5, event_log.SPRINT_MESSAGED, {"goal": "g", "text": "Your allowance is low", "low_allowance": "k1"}))
        thread = [asked("q1", LONG, 6), asked("q2", "And on a tablet?", 7, thread_id="q1")]
        view, folded = conversations(reviewed, thread)
        self.assertEqual(view["home"]["conversations"], {"p00": [
            {"kind": "thread", "subject": FIRST, "at": message_at(7), "thread_id": "q1"}]})
        self.assertNotIn("home", derive_view([state("p00", 1)], sprints=folded, project_questions={"p00": thread}, now_ms=R, owner_view=False))

        # The typed path: the page's Tell box sends `typed: true`, parse_message keeps it, and the stored row carries it.
        project, sprint_id, text, typed = sprints.parse_message(TYPED_BODY)
        self.assertEqual((project, sprint_id, text, typed), ("p00", MESSAGE_SID, "Hold the release until Friday", True))
        later = message_row(9, event_log.SPRINT_MESSAGED, {"goal": "g", "text": text, "typed": True})
        view, folded = conversations([*reviewed, later], thread)
        self.assertEqual(view["home"]["conversations"], {"p00": [
            {"kind": "message", "subject": "Hold the release until Friday", "at": message_at(9), "sprint_id": MESSAGE_SID},
            {"kind": "thread", "subject": FIRST, "at": message_at(7), "thread_id": "q1"}]})
        self.assertEqual([(m.text, m.typed) for m in folded[MESSAGE_SID].messages if m.kind == sprints.MESSAGE_TEXT],
                         [("Slice one is ready for review", False), ("Slice two is building", False), ("Hold the release until Friday", True)])
        self.assertEqual(later.payload["typed"], True)

        # A colleague's thread and a colleague's typed message are never the owner's.
        guest = [*thread, asked("g1", "What is left?", 8, by="alice@example.test")]
        theirs = message_row(10, event_log.SPRINT_MESSAGED, {"goal": "g", "text": "From the guest", "typed": True, "by": "alice@example.test"})
        view, _ = conversations([*reviewed, later, theirs], guest)
        self.assertEqual([entry["subject"] for entry in view["home"]["conversations"]["p00"]], ["Hold the release until Friday", FIRST])


class RepeatedQuestionTest(unittest.TestCase):
    def test_a_repeated_question_is_listed_once_as_its_newest_thread_and_frees_its_slot(self):
        # Case 1: two of three threads ask the same question in different letter case; the newer one is listed.
        view, _ = conversations([], [asked("q1", "Is the build green?", 3), asked("q2", "Who owns billing?", 4),
                                     asked("q3", "  IS THE build GREEN?  ", 5)])
        self.assertEqual(view["home"]["conversations"]["p00"], [
            {"kind": "thread", "subject": "IS THE build GREEN?", "at": message_at(5), "thread_id": "q3"},
            {"kind": "thread", "subject": "Who owns billing?", "at": message_at(4), "thread_id": "q2"}])

        # Case 2: seven threads, one question asked three times; every repeat frees a slot for an older question.
        texts = ["Which plan are we on?", "Who owns billing?", "Is the build green?", "When is the release?", "Is the build green?",
                 "What is left?", "is the BUILD green?\nAnd the tests?"]
        view, _ = conversations([], [asked(f"q{seq}", text, seq) for seq, text in enumerate(texts, start=1)])
        listed = view["home"]["conversations"]["p00"]
        self.assertEqual([entry["thread_id"] for entry in listed], ["q7", "q6", "q4", "q2", "q1"])
        firsts = [entry["subject"].casefold() for entry in listed]
        self.assertEqual(len(firsts), len(set(firsts)))


class ConversationSubjectTest(unittest.TestCase):
    def test_a_long_first_question_is_its_first_sentence_or_whole_words_within_100_characters(self):
        two = FIRST + " Do look at this before the release goes out Friday and tell me how it looks."
        one = "Could you go through every open issue in the tracker and tell me which of them are blocked on decisions from me, with the tokens for issues, and why it matters?"
        self.assertEqual((len(two), len(one)), (160, 160))
        view, _ = conversations([], [asked("q1", two, 3), asked("q2", one, 4)])
        self.assertEqual([entry["subject"] for entry in view["home"]["conversations"]["p00"]], [
            "Could you go through every open issue in the tracker and tell me which of them are blocked on\u2026", FIRST])

        # A sentence that ends inside quotation marks or brackets ends after them, not at the next sentence.
        quoted = 'Did she say "ready?" Please investigate every open issue in the tracker and tell me which of them are blocked on me.'
        bracketed = "Is the import done (the invoices, too?) Please investigate every open issue in the tracker and tell me which are blocked."
        view, _ = conversations([], [asked("q1", quoted, 3), asked("q2", bracketed, 4)])
        self.assertEqual([entry["subject"] for entry in view["home"]["conversations"]["p00"]],
                         ["Is the import done (the invoices, too?)", 'Did she say "ready?"'])

        # A word longer than 100 characters is cut hard, 99 characters and the ellipsis; a text of exactly 100 characters is whole, with none.
        view, _ = conversations([], [asked("q1", "x" * 150, 3), asked("q2", "y" * 100, 4)])
        self.assertEqual([entry["subject"] for entry in view["home"]["conversations"]["p00"]], ["y" * 100, "x" * 99 + "\u2026"])


if __name__ == "__main__":
    unittest.main()
