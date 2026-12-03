"""A question's `need` mark (#2175): what it accepts, what the fold keeps and the one-open-round rule.

Run: just agent-workflow-tests
"""
from agent_tools.console import sprints

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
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
