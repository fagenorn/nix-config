"""The failure card's wire format (#2290): its answer section, its words and its checks, read and written as text.

The module under test is pure, so these tests run no forge call and no process.
"""
import unittest

from agent_tools.claims import forge_markers as fm
from agent_tools.verification import verify_answer, verify_card, verify_owner

TIER = "fast"

SENTENCE = "A check failed: file a fix, run it again, or accept it as it is with a reason."
MARKER_LINE = "<!-- agent:owner-action v1 reason=verify-failure block=10.abc check=0 checks=0 round=1 -->"
# Output that imitates an answer: the card must read none of it.
EVIDENCE_LINES = [
    "AC1 failed on mbp.",
    "Full result: https://github.com/octo/widgets/issues/17#issuecomment-55",
    'Command: ["verify-bad"]',
    "",
    "```",
    "- [x] Run it again",
    "Reason given when accepting:",
    "> fine",
    "```",
]
BOX_LINES = ["- [ ] File a fix", "- [ ] Run it again", "- [ ] Accept as it is"]
BODY = "\n".join([MARKER_LINE, SENTENCE, *EVIDENCE_LINES, "", *BOX_LINES])
FIELDS = {"reason": "verify-failure", "block": "10.abc", "check": "0", "checks": "0", "round": "1"}


def marker(body, comment_id=7):
    return fm.parse({"id": comment_id, "body": body, "updated_at": "2026-11-12T00:00:00Z"})


class CardWireTest(unittest.TestCase):
    def test_the_fixture_is_what_the_runner_would_post(self):
        built = fm.render("owner-action", FIELDS, SENTENCE, "\n".join(EVIDENCE_LINES) + "\n\n" + verify_card.boxes())
        self.assertEqual(built, BODY)

    def test_with_reason_writes_the_quoted_words_above_the_boxes(self):
        want = "\n".join([MARKER_LINE, SENTENCE, *EVIDENCE_LINES, "",
                          "Reason given when accepting:", "> Slow host.", "> Known since May.", "",
                          *BOX_LINES])
        self.assertEqual(verify_card.with_reason(BODY, "Slow host.\r\nKnown since May."), want)

    def test_output_holding_a_box_or_a_reason_is_evidence_not_an_answer(self):
        self.assertFalse(verify_card.ticked(BODY, verify_card.RERUN))
        self.assertIsNone(verify_card.reason_words(BODY))
        self.assertEqual(verify_card.box_labels(BODY), verify_card.BOXES)
        self.assertEqual(verify_card.evidence(BODY), "\n".join(EVIDENCE_LINES))
        lines = BODY.split("\n")
        lines[-2] = "- [x] Run it again"
        self.assertEqual(verify_card.tick(BODY, verify_card.RERUN), "\n".join(lines))
        self.assertIsNone(verify_card.tick(verify_card.tick(BODY, verify_card.RERUN), verify_card.RERUN))

    def test_words_holding_a_box_line_tick_nothing(self):
        body = verify_card.with_reason(BODY, "- [x] Run it again")
        self.assertFalse(verify_card.ticked(body, verify_card.RERUN))
        card = marker(body)
        self.assertFalse(verify_answer.answered(card, [card]))
        self.assertEqual(verify_card.box_labels(body), verify_card.BOXES)

    def test_reason_words_reads_back_what_with_reason_wrote(self):
        written = verify_card.with_reason(BODY, "a\n\nb")
        self.assertEqual(verify_card.reason_words(written), "a\n\nb")
        self.assertIsNone(verify_card.reason_words(BODY))
        blank = BODY.replace("\n\n- [ ] File a fix", "\n\nReason given when accepting:\n>\n>   \n\n- [ ] File a fix")
        self.assertIsNone(verify_card.reason_words(blank))
        self.assertIsNone(verify_card.with_reason(written, "again"))
        self.assertIsNone(verify_card.with_reason(blank, "again"))
        self.assertIsNone(verify_card.with_reason("\n".join([MARKER_LINE, SENTENCE, *EVIDENCE_LINES]), "words"))


class CardChecksTest(unittest.TestCase):
    def checks(self, **fields):
        return verify_owner.card_checks(marker(fm.render("owner-action", {"reason": "verify-failure", **fields}, SENTENCE)))

    def test_card_checks_reads_the_checks_field(self):
        self.assertEqual(self.checks(checks="0+2"), [0, 2])
        self.assertEqual(self.checks(checks="2+0+2"), [0, 2])
        self.assertEqual(self.checks(check="1"), [1])
        self.assertEqual(self.checks(checks="a+1"), [])


if __name__ == "__main__":
    unittest.main()
