"""A question's `need` mark (#2175): what it accepts, what the fold keeps and the one-open-round rule.

Run: just agent-workflow-tests
"""
from agent_tools.console import sprints

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_answer import view_of
from .test_console_page import START, frame, has_class, nodes, question, render
from .test_console_questions import ROUND, QuestionRoutes
from .test_console_sprints import QUESTION, SID, asked, question_state

TIER = "integration"  # the one-open-round case starts the console service

IN_PLACE = {"question": "Is the registrar key for #12 in place?", "blocks": "the deploy step of #12",
            "options": ["It is in place"], "recommended": "It is in place",
            "need": {"issue": 12, "credential": True, "start": True}}


class StartNeedsRoundTest(QuestionRoutes):
    def refused(self, question):
        with self.assertRaises(sprints.Refused) as raised:
            sprints.checked_round({"questions": [question]})
        return str(raised.exception)

    def test_a_one_option_credential_need_is_taken_as_an_ordinary_round_and_recorded(self):
        checked = sprints.checked_round({"questions": [IN_PLACE]})
        self.assertEqual(checked["questions"][0]["need"],
                         {"issue": 12, "credential": True, "start": True})
        (folded,) = question_state([asked(41, SID, checked["questions"])]).questions
        self.assertEqual(folded.need, {"issue": 12, "credential": True, "start": True})
        self.assertIsNone(question_state([asked(41, SID, [QUESTION])]).questions[0].need)

        without_need = {k: v for k, v in IN_PLACE.items() if k != "need"}
        self.assertEqual(self.refused(without_need), sprints.OPTION_COUNT.format(n=1))
        self.assertEqual(self.refused({**IN_PLACE, "need": {"issue": 12, "start": True}}),
                         sprints.OPTION_COUNT.format(n=1))
        self.assertEqual(self.refused({**IN_PLACE, "options": ["It is in place", "Not yet"]}),
                         sprints.OPTION_COUNT.format(n=1))
        self.assertEqual(self.refused({**IN_PLACE, "needs_words": ["It is in place"]}),
                         sprints.CREDENTIAL_WORDS.format(n=1))
        for bad in ({"issue": True}, {"issue": 0}, {"issue": 12, "credential": False},
                    {"issue": 12, "start": 1}, {"issue": 12, "other": True}, {"credential": True}, 12):
            self.assertEqual(self.refused({**IN_PLACE, "need": bad}), sprints.NEED_SHAPE.format(n=1))

        svc = self.open()
        sid, _ = self.asked(svc, ROUND)
        got = self.assert_unchanged(svc, lambda: self.ask(
            svc, sid, self.secret(sid), {"questions": [IN_PLACE]}))
        self.assertEqual((got[0], got[2]), (409, sprints.ROUND_OPEN.encode() + b"\n"))

    def test_a_credential_need_is_answered_by_its_one_option_and_never_by_typed_words(self):
        svc = self.open()
        sid, round_id = self.asked(svc, {"questions": [IN_PLACE]})
        for member in ({"choice": 0, "text": "sk-live-0123456789"}, {"text": "sk-live-0123456789"}):
            got = self.assert_unchanged(
                svc, lambda: self.reply(svc, self.answer_body(sid, round_id, 0, **member)))
            self.assertEqual((got[0], got[2]), (409, sprints.CREDENTIAL_ANSWER.encode() + b"\n"))
        self.assertEqual(self.reply(svc, self.answer_body(sid, round_id, 0, choice=0))[0], 204)
        (row,) = self.rows("question.answered")
        self.assertEqual((row["chosen"], row.get("words")), ("It is in place", None))

    def test_a_credential_card_carries_its_mark_and_the_page_draws_no_words_box_on_it(self):
        svc = self.open()
        self.asked(svc, {"questions": [IN_PLACE]})
        (item,) = view_of(svc)["inbox"]["open"]
        self.assertIs(item.get("credential"), True)

        plain = question(0, "Which store keeps the checkpoints?", ["sqlite", "files"], "files")
        key = question(1, "Is the key in place?", ["It is in place"], "It is in place", credential=True)
        (snap,) = render([START, {"frame": frame([plain, key])}, {"snapshot": True}])
        boxes = [n for n in nodes(snap["inbox"]) if has_class(n, "words-text")]
        self.assertEqual(len(boxes), 1)
