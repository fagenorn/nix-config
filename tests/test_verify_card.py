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


def part(n, output="", **over):
    base = {"ac": f"AC{n}", "state": "fail", "host": "mbp",
            "url": f"https://github.com/octo/widgets/issues/17#issuecomment-{50 + n}",
            "command": '["verify-bad"]', "output": output, "days": 21, "due": None}
    return verify_card.Part(**{**base, **over})


def render(sentence, extra):
    return fm.render("owner-action", FIELDS, sentence, extra)


class CardSentenceTest(unittest.TestCase):
    def test_the_sentence_names_how_many_checks_and_what_happened_to_them(self):
        tail = ": file a fix, run it again, or accept it as it is with a reason."
        table = [(["fail"], "A check failed"), (["fail", "fail"], "2 checks failed"),
                 (["expired"], "A check ran out of time"), (["expired"] * 3, "3 checks ran out of time"),
                 (["fail", "expired"], "2 checks failed or ran out of time")]
        for states, head in table:
            with self.subTest(states=states):
                self.assertEqual(verify_card.card_sentence(states), head + tail)


REASON_LINES = {
    (1, 1): "Run it again is not offered: this check measures a period that is already over, "
            "so a new run would measure the same one.",
    (3, 3): "Run it again is not offered: these checks measure periods that are already over, "
            "so a new run would measure the same ones.",
    (1, 3): "Run it again is not offered: 1 of these checks measures a period that is already over, "
            "so a new run would measure the same one.",
    (2, 3): "Run it again is not offered: 2 of these checks measure periods that are already over, "
            "so a new run would measure the same ones.",
}
NO_RERUN_BOXES = (verify_card.FIX, verify_card.ACCEPT_AS_IS)


class CardWithoutRunAgainTest(unittest.TestCase):
    def test_the_sentence_drops_run_it_again_with_its_box(self):
        self.assertEqual(verify_card.card_sentence(["fail"], rerun=False),
                         "A check failed: file a fix, or accept it as it is with a reason.")
        self.assertEqual(verify_card.card_sentence(["fail"], rerun=False), "A check failed" + verify_card.NO_RERUN_TAIL)
        self.assertEqual(verify_card.card_sentence(["fail"]), SENTENCE)

    def test_the_reason_line_names_how_many_checks_cannot_run_again(self):
        for (fixed, covered), want in REASON_LINES.items():
            with self.subTest(fixed=fixed, covered=covered):
                self.assertEqual(verify_card.no_rerun_line(fixed, covered), want)

    def test_the_note_stands_just_above_the_boxes(self):
        line = verify_card.no_rerun_line(1, 1)
        sentence, extra = verify_card.card_text(FIELDS, [part(1, "out")], labels=NO_RERUN_BOXES, note=line)
        self.assertEqual(sentence, "A check failed" + verify_card.NO_RERUN_TAIL)
        self.assertTrue(extra.endswith("\n\n" + line + "\n\n" + verify_card.boxes(NO_RERUN_BOXES)))
        self.assertEqual(verify_card.evidence(render(sentence, extra)).split("\n")[-1], line)

    def test_a_card_without_a_note_is_what_it_was(self):
        _, extra = verify_card.card_text(FIELDS, [part(1, "out")])
        self.assertTrue(extra.endswith("```\n\n" + verify_card.boxes()))

    def test_the_reason_and_sentence_are_plain_words(self):
        from agent_tools.console import sprint
        self.assertEqual(sprint.words_found("A check failed" + verify_card.NO_RERUN_TAIL), [])
        for key in REASON_LINES:
            with self.subTest(key=key):
                self.assertEqual(sprint.words_found(verify_card.no_rerun_line(*key)), [])


class CardTextTest(unittest.TestCase):
    def test_a_failed_check_shows_its_head_link_command_and_output_above_the_boxes(self):
        sentence, extra = verify_card.card_text(FIELDS, [part(1, "line one\nline two")])
        self.assertEqual(sentence, SENTENCE)
        self.assertEqual(extra, "\n".join([
            "AC1 failed on mbp.", "Full result: https://github.com/octo/widgets/issues/17#issuecomment-51",
            'Command: ["verify-bad"]', "", "```", "line one", "line two", "```", "", *BOX_LINES]))

    def test_an_expired_check_shows_its_numbers_and_the_due_sentence_and_no_output(self):
        gone = part(1, state="expired", command="", days=21, due="AC1 could not run on mbp: not_yet.")
        _, extra = verify_card.card_text(FIELDS, [gone], labels=verify_card.BOXES[1:], ticked=(verify_card.FIX,))
        self.assertEqual(extra, "\n".join([
            "AC1 ran out of time: no result in 21 days.", "AC1 could not run on mbp: not_yet.",
            "Full result: https://github.com/octo/widgets/issues/17#issuecomment-51", "",
            "- [ ] Run it again", "- [ ] Accept as it is"]))

    def test_parts_are_joined_by_an_empty_line(self):
        _, extra = verify_card.card_text(FIELDS, [part(1, "a"), part(2, "b")])
        self.assertIn("```\n\nAC2 failed on mbp.", extra)

    def test_unfenced_reads_back_the_command_and_the_output_of_a_result_body(self):
        output = "a ``` line\nsecond"
        body = fm.render("verify-result", {"block": "10.abc"}, "AC1 fail on mbp.",
                         f"Command: [\"x\"]\n\n{verify_card.fence(output)}")
        self.assertEqual(verify_card.unfenced(body), ('["x"]', output))
        self.assertEqual(verify_card.unfenced(fm.render("verify-result", {"block": "10.abc"}, "AC1 expired on mbp.")),
                         ("", ""))


class CardBudgetTest(unittest.TestCase):
    def long_output(self, n):
        return "\n".join(f"{n}-{i:03d} " + "x" * 12 for i in range(120))

    def test_a_card_keeps_each_checks_head_and_link_within_the_limit(self):
        parts = [part(n, self.long_output(n)) for n in (1, 2, 3)]
        sentence, extra = verify_card.card_text(FIELDS, parts, limit=3000)
        self.assertLessEqual(len(render(sentence, extra)) + verify_card.REASON_ROOM, 3000)
        for n in (1, 2, 3):
            self.assertIn(f"AC{n} failed on mbp.", extra)
            self.assertIn(f"Full result: https://github.com/octo/widgets/issues/17#issuecomment-{50 + n}", extra)
        self.assertIn(verify_card.CUT, extra)
        self.assertEqual(extra.count("```"), 6)  # every fence closed
        for n in (1, 2, 3):  # each section reads back as one command and its excerpt
            section = extra[extra.index(f"AC{n} failed"):].split("\n\nAC")[0]
            command, excerpt = verify_card.unfenced("x\ny\n" + section)
            self.assertEqual(command, '["verify-bad"]')
            self.assertEqual(excerpt.split("\n")[0], verify_card.CUT)
        shown = [line for line in extra.split("\n") if line.startswith("2-")]
        self.assertTrue(shown and shown[-1].startswith("2-119"))  # the last lines are the ones kept

    def test_a_share_too_small_for_a_line_drops_the_fence_and_keeps_the_command(self):
        sentence, extra = verify_card.card_text(FIELDS, [part(1, "x" * 2000)], limit=verify_card.REASON_ROOM + 600)
        self.assertNotIn("```", extra)
        self.assertIn('Command: ["verify-bad"]', extra)
        self.assertLessEqual(len(render(sentence, extra)) + verify_card.REASON_ROOM, verify_card.REASON_ROOM + 600)

    def test_commands_too_long_for_the_limit_are_cut_so_the_card_still_fits(self):
        huge = '["verify-bad", "' + "a" * 33000 + '"]'
        parts = [part(1, "out", command=huge), part(2, "out", command=huge)]
        sentence, extra = verify_card.card_text(FIELDS, parts)
        body = render(sentence, extra)
        self.assertLessEqual(len(body) + verify_card.REASON_ROOM, verify_card.MAX_CARD)
        self.assertLessEqual(len(verify_card.with_reason(body, "x" * 599)), 65536)
        for n in (1, 2):
            self.assertIn(f"AC{n} failed on mbp.", extra)
            self.assertIn(f"Full result: https://github.com/octo/widgets/issues/17#issuecomment-{50 + n}", extra)
        commands = [line for line in extra.split("\n") if line.startswith("Command: ")]
        self.assertEqual(len(commands), 2)
        self.assertTrue(all(line.startswith('Command: ["verify-bad", "aaa') and len(line) < 33000 for line in commands))

    def test_the_default_limit_leaves_room_for_the_owners_words_under_the_forges_limit(self):
        self.assertLessEqual(verify_card.MAX_CARD + verify_card.REASON_ROOM, 65536)
        sentence, extra = verify_card.card_text(FIELDS, [part(n, self.long_output(n) * 30) for n in range(1, 40)])
        body = render(sentence, extra)
        self.assertLessEqual(len(body) + verify_card.REASON_ROOM, verify_card.MAX_CARD)
        words = "\n".join("x" * 300)  # 599 characters: the console takes at most 600
        self.assertLessEqual(len(verify_card.with_reason(body, words)), verify_card.MAX_CARD + verify_card.REASON_ROOM)
        self.assertLessEqual(len(verify_card.with_reason(body, words)), 65536)


if __name__ == "__main__":
    unittest.main()
