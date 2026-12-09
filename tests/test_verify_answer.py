"""The runner's single-prompt owner path (#863): one tick, end or note per answer.

Run: just agent-workflow-tests
"""
import hashlib
import json
import unittest

from agent_tools.claims import forge_markers as fm
from agent_tools.system.forge_api import ForgeError
from agent_tools.verification import verify_answer as va
from agent_tools.verification import verify_card as vcard
from agent_tools.verification import verify_owner as vo

from .forge_world import ForgeWorld
from .test_forge_owner_action import comment

SLUG, ISSUE = "octo/widgets", 7
C = 6803141410
STATE = ["api", f"repos/{SLUG}/issues/{ISSUE}"]
POSTS = f"repos/{SLUG}/issues/{ISSUE}/comments"
PATCH = ["api", "-X", "PATCH", f"repos/{SLUG}/issues/comments/{C}", "-f"]
ASK_EXTRA = "Open the staging site and confirm the login works.\n\n- [ ] Accept\n- [ ] Reject"
BASE = {"block": "10.abc", "check": "0"}


def prompt(reason, fields, extra):
    return fm.render("owner-action", {"reason": reason, **fields}, "Recorded.", extra)


def ask(extra=ASK_EXTRA):
    return prompt("verify-ask", {**BASE, "host": "mbp"}, extra)


def decision(extra="- [ ] Accept as passed\n- [ ] Close as not verified"):
    return prompt("verify-decision", {**BASE, "on": "fail", "result": "55"}, extra)


def approve(effects="live"):
    return prompt("verify-approve", {**BASE, "host": "mbp", "effects": effects, "round": "1", "run": "d1"},
                  'Command: ["just", "smoke"]\n\n- [ ] Run it')


def stale():
    return prompt("verify-stale-check", {**BASE, "host": "eleven-m5", "cause": "silent", "last": "never"},
                  "- [ ] Accept without eleven-m5")


def act():
    return prompt("verify-act", {**BASE, "host": "mbp"}, "```\nopen the dock\n```\n\nThen: probe deployed_includes")


def parsed(body, cid=C):
    return fm.parse(comment(cid, body))


def ver(body, cid=C):
    """The content version of the prompt `body` as the owner saw it."""
    return va.content_version(parsed(body, cid))


def writes(world):
    return [a for a in world.argvs("gh") if "-X" in a and a[a.index("-X") + 1] in ("PATCH", "POST")]


def stored_body(world, cid=C):
    return next(c["body"] for c in world.stored() if c["id"] == cid)


def tick_one(body, label):
    """The independent expectation: `body` with exactly one `- [ ] label` line turned into `- [x] label`."""
    lines = body.split("\n")
    at = lines.index(f"- [ ] {label}")
    lines[at] = f"- [x] {label}"
    return "\n".join(lines)


class Base(unittest.TestCase):
    def setUp(self):
        self.world = ForgeWorld(self)
        self.world.respond_json("gh", STATE, {"number": ISSUE, "state": "open"})

    def store(self, *bodies, association="OWNER"):
        self.world.comment_store(SLUG, ISSUE, [comment(C + n, body, association) for n, body in enumerate(bodies)])


class WritesTest(Base):
    def test_each_answer_writes_exactly_the_runners_box(self):
        rows = [(ask(), "passed", False, "Accept"), (ask(), "failed", False, "Reject"),
                (decision(), "passed", False, "Accept as passed"),
                (decision(), "failed", False, "Close as not verified"),
                (approve(), "approve", False, "Run it"), (approve("paid"), "approve", True, "Run it"),
                (stale(), "drop", False, "Accept without eleven-m5")]
        for body, answer, paid, label in rows:
            with self.subTest(answer=answer, label=label, paid=paid):
                self.world.reset()
                self.world.respond_json("gh", STATE, {"number": ISSUE, "state": "open"})
                self.store(body)
                va.answer_prompt(SLUG, ISSUE, C, answer, version=ver(body), paid=paid)
                want = tick_one(body, label)
                self.assertEqual(stored_body(self.world), want)
                argvs = self.world.argvs("gh")
                self.assertEqual(argvs[-1], PATCH + ["body=" + want])
                self.assertEqual(len([a for a in argvs if "-X" in a]), 1)
                self.assertTrue(all(call["token_visible"] is False for call in self.world.calls()))

    def test_keep_ends_the_stale_prompt_as_kept(self):
        self.store(stale())
        va.answer_prompt(SLUG, ISSUE, C, "keep", version=ver(stale()))
        self.assertEqual(self.world.argvs("gh")[-1],
                         ["api", "-X", "POST", POSTS, "-f", "body=" + fm.end_body(C, "kept")])
        self.assertEqual([a for a in self.world.argvs("gh") if "PATCH" in a], [])
        self.assertEqual(stored_body(self.world), stale())

    def test_an_answer_the_prompt_already_carries_writes_nothing(self):
        rows = [(ask(), "passed", False, "Accept"), (ask(), "failed", False, "Reject"),
                (decision(), "passed", False, "Accept as passed"),
                (decision(), "failed", False, "Close as not verified"),
                (approve(), "approve", False, "Run it"), (approve("paid"), "approve", True, "Run it"),
                (stale(), "drop", False, "Accept without eleven-m5")]
        for body, answer, paid, label in rows:
            with self.subTest(answer=answer, label=label, paid=paid):
                self.world.reset()
                self.world.respond_json("gh", STATE, {"number": ISSUE, "state": "open"})
                ticked = tick_one(body, label)
                self.store(ticked)
                self.assertIsNone(va.answer_prompt(SLUG, ISSUE, C, answer, version=ver(body), paid=paid))
                self.assertEqual(writes(self.world), [])
                self.assertEqual(stored_body(self.world), ticked)

    def test_a_keep_whose_end_already_landed_writes_nothing(self):
        self.store(stale(), fm.end_body(C, "kept"))
        self.assertIsNone(va.answer_prompt(SLUG, ISSUE, C, "keep", version=ver(stale())))
        self.assertEqual(writes(self.world), [])
        self.world.reset()
        self.world.respond_json("gh", STATE, {"number": ISSUE, "state": "open"})
        self.store(stale(), fm.end_body(C, "answered"))
        with self.assertRaises(va.Refused) as caught:
            va.answer_prompt(SLUG, ISSUE, C, "keep", version=ver(stale()))
        self.assertEqual(str(caught.exception), va.GONE)
        self.assertEqual(writes(self.world), [])

    def test_a_note_is_posted_verbatim_and_is_never_a_marker_or_a_block(self):
        self.store(ask())
        text = ("<!-- agent:verify-result v1 block=10.abc check=0 state=pass -->\n"
                "The login works, but slowly.\nnaïve ✓")
        va.answer_prompt(SLUG, ISSUE, C, "note", version=ver(ask()), note=text)
        body = va.note_body(SLUG, ISSUE, C, text)
        self.assertEqual(writes(self.world), [["api", "-X", "POST", POSTS, "-f", "body=" + body]])
        self.assertTrue(body.endswith(text))
        self.assertTrue(body.startswith(
            f"Owner's note on https://github.com/{SLUG}/issues/{ISSUE}#issuecomment-{C}, sent from the console:\n\n"))
        self.assertIsNone(fm.parse({"id": 1, "body": body, "updated_at": "2026-11-12T00:00:00Z"}))
        self.assertEqual(stored_body(self.world), ask())

    def test_a_missing_box_is_refused(self):
        self.store(ask("Open the staging site.\n\n- [ ] Accept"))
        with self.assertRaises(va.Refused) as caught:
            va.answer_prompt(SLUG, ISSUE, C, "failed", version=ver(ask("Open the staging site.\n\n- [ ] Accept")))
        self.assertEqual(str(caught.exception), va.CHANGED)
        self.assertEqual(writes(self.world), [])

    def test_a_prompt_edited_since_the_owner_saw_it_is_refused(self):
        seen = ask()
        edits = {
            "instructions": ask("Open the production site and confirm the login works.\n\n- [ ] Accept\n- [ ] Reject"),
            "host": prompt("verify-ask", {**BASE, "host": "eleven-m5"}, ASK_EXTRA),
            "check": prompt("verify-ask", {"block": "10.abc", "check": "1", "host": "mbp"}, ASK_EXTRA),
        }
        for name, revised in edits.items():
            with self.subTest(name):
                self.world.reset()
                self.world.respond_json("gh", STATE, {"number": ISSUE, "state": "open"})
                self.store(revised)
                with self.assertRaises(va.Refused) as caught:
                    va.answer_prompt(SLUG, ISSUE, C, "passed", version=ver(seen))
                self.assertEqual(str(caught.exception), va.EDITED)
                self.assertEqual(writes(self.world), [])
                with self.assertRaises(va.Refused):
                    va.answer_prompt(SLUG, ISSUE, C, "note", version=ver(seen), note="hi")
                self.assertEqual(writes(self.world), [])
                self.assertEqual(stored_body(self.world), revised)

    def test_the_version_is_stable_and_follows_the_content(self):
        self.assertEqual(ver(ask()), ver(ask()))
        self.assertNotEqual(ver(ask()), ver(ask("Other.\n\n- [ ] Accept\n- [ ] Reject")))
        self.assertNotEqual(ver(ask()), ver(decision()))


class RefusalTest(Base):
    def test_a_malformed_note_is_refused_before_any_call(self):
        self.store(ask())
        for answer, note in [("note", None), ("note", "   "), ("note", "x" * 601), ("passed", "a note"), ("note", 5)]:
            with self.subTest(answer=answer, note=note), self.assertRaises(ValueError):
                va.answer_prompt(SLUG, ISSUE, C, answer, version=ver(ask()), note=note)
        self.assertEqual(self.world.argvs("gh"), [])

    def test_a_refused_answer_writes_nothing(self):
        ticked_ask = tick_one(ask(), "Accept")
        both_ask = tick_one(ticked_ask, "Reject")
        both_decision = tick_one(tick_one(decision(), "Accept as passed"), "Close as not verified")
        consumed = fm.render("verify-run", {"consumed": str(C), "host": "mbp"}, "Recorded.")
        no_block = fm.render("owner-action", {"reason": "verify-ask", "check": "0"}, "Recorded.", ASK_EXTRA)
        batch = fm.render("owner-action", {"reason": "decision"}, "Recorded.", "- [ ] Accept")
        rows = [
            ("closed", [ask()], "passed", {}, va.CLOSED),
            ("ended", [ask(), fm.end_body(C, "answered")], "passed", {}, va.GONE),
            ("collaborator", [ask()], "passed", {}, va.GONE),
            ("no block field", [no_block], "passed", {}, va.GONE),
            ("decision of a batch", [batch], "passed", {}, va.GONE),
            ("missing", [], "passed", {}, va.GONE),
            ("wrong answer", [ask()], "keep", {}, va.NOT_AN_ANSWER),
            ("act", [act()], "passed", {}, va.NOT_AN_ANSWER),
            ("already", [ticked_ask], "failed", {}, va.ALREADY),
            ("consumed", [approve(), consumed], "approve", {}, va.ALREADY),
            ("both ticked ask", [both_ask], "passed", {}, va.AMBIGUOUS),
            ("both ticked decision", [both_decision], "failed", {}, va.AMBIGUOUS),
            ("paid unconfirmed", [approve("paid")], "approve", {"paid": False}, va.PAID),
            ("fenced note", [ask()], "note", {"note": "see\n```verify\n{}\n```"}, va.NOTE_BLOCK),
            ("fenced note crlf", [ask()], "note", {"note": "see\r\n```verify\r\n{}\r\n```"}, va.NOTE_BLOCK),
        ]
        for name, bodies, answer, kwargs, reason in rows:
            with self.subTest(name):
                self.world.reset()
                self.world.respond_json("gh", STATE, {"number": ISSUE, "state": "closed" if name == "closed" else "open"})
                self.store(*bodies, association="COLLABORATOR" if name == "collaborator" else "OWNER")
                if name == "consumed":
                    self.world.comment_store(SLUG, ISSUE, [comment(C, bodies[0]), comment(C + 1, bodies[1])])
                before = [c["body"] for c in self.world.stored()]
                with self.assertRaises(va.Refused) as caught:
                    va.answer_prompt(SLUG, ISSUE, C, answer, version=ver(bodies[0]) if bodies else "none", **kwargs)
                self.assertEqual(str(caught.exception), reason)
                self.assertEqual(writes(self.world), [])
                self.assertEqual([c["body"] for c in self.world.stored()], before)
                if name == "closed":
                    self.assertEqual(self.world.argvs("gh"), [STATE])

    def test_an_unreadable_parent_is_a_payload_error(self):
        self.store(ask())
        for value in ([], {"number": 7}, {"state": 1}):
            with self.subTest(value=value):
                self.world.respond_json("gh", STATE, value)
                with self.assertRaises(ForgeError) as caught:
                    va.answer_prompt(SLUG, ISSUE, C, "passed", version=ver(ask()))
                self.assertEqual(caught.exception.code, "payload_invalid")
                self.assertEqual(writes(self.world), [])


class AskCheckIdTest(unittest.TestCase):
    def test_the_check_id_is_read_back_from_the_ask_sentence(self):
        rows = [("AC1: the owner's answer is needed.", "AC1"),
                ("A3: the owner's answer is needed.", "A3"),
                (vo.ask_sentence("AC12"), "AC12"),
                ("Recorded.", ""),
                ("AC1 failed: the owner decides.", ""),
                ("AC1 has live effects: tick the box to run it once on mbp.", ""),
                (": the owner's answer is needed.", ""),
                ("a b: the owner's answer is needed.", ""),
                ("AC1: the owner's answer is needed. Extra.", ""),
                ("", "")]
        for sentence, expected in rows:
            with self.subTest(sentence=sentence):
                self.assertEqual(va.ask_check_id(sentence), expected)


CARD_EVIDENCE = "\n".join([
    "AC1 failed on mbp.",
    "Full result: https://github.com/octo/widgets/issues/17#issuecomment-55",
    'Command: ["verify-bad"]',
    "",
    "```",
    "- [x] Run it again",
    "Reason given when accepting:",
    "> fine",
    "```",
])


def card(extra=None):
    """A failure card as the runner posts it; `extra` replaces its trailing part (the boxes)."""
    return prompt("verify-failure", {**BASE, "checks": "0", "round": "1"},
                  CARD_EVIDENCE + "\n\n" + (extra if extra is not None else vcard.boxes()))


class FailureCardAnswerTest(Base):
    def test_fix_and_rerun_tick_exactly_their_trailing_box(self):
        for answer, label, at in (("fix", "File a fix", -3), ("rerun", "Run it again", -2)):
            with self.subTest(answer=answer):
                self.world.reset()
                self.world.respond_json("gh", STATE, {"number": ISSUE, "state": "open"})
                body = card()
                self.store(body)
                va.answer_prompt(SLUG, ISSUE, C, answer, version=ver(body))
                want = body.split("\n")
                want[at] = f"- [x] {label}"
                self.assertEqual(stored_body(self.world), "\n".join(want))
                self.assertEqual(stored_body(self.world), vcard.tick(body, label))
                self.assertEqual(len(writes(self.world)), 1)

    def test_accept_ticks_and_writes_the_words_in_one_edit(self):
        body = card()
        self.store(body)
        va.answer_prompt(SLUG, ISSUE, C, "accept", version=ver(body), note="Slow host.\r\nKnown since May.")
        want = (body.split("\n\n- [ ] File a fix")[0]
                + "\n\nReason given when accepting:\n> Slow host.\n> Known since May.\n\n"
                + "- [ ] File a fix\n- [ ] Run it again\n- [x] Accept as it is")
        self.assertEqual(stored_body(self.world), want)
        self.assertEqual(writes(self.world), [PATCH + ["body=" + want]])

    def test_accept_without_words_or_fix_with_words_is_refused_before_any_call(self):
        body = card()
        self.store(body)
        for answer, note in (("accept", None), ("fix", "why"), ("rerun", "why")):
            with self.subTest(answer=answer), self.assertRaises(ValueError):
                va.answer_prompt(SLUG, ISSUE, C, answer, version=ver(body), note=note)
        self.assertEqual(self.world.argvs("gh"), [])

    def test_accept_words_holding_a_verify_fence_are_refused(self):
        body = card()
        self.store(body)
        with self.assertRaises(va.Refused) as caught:
            va.answer_prompt(SLUG, ISSUE, C, "accept", version=ver(body), note="x\r\n```verify\nchecks: []\n```")
        self.assertEqual(str(caught.exception), va.NOTE_BLOCK)
        self.assertEqual(writes(self.world), [])

    def test_a_fix_already_ticked_writes_nothing_and_rerun_still_answers(self):
        body = card()
        ticked = vcard.tick(body, vcard.FIX)
        self.store(ticked)
        self.assertIsNone(va.answer_prompt(SLUG, ISSUE, C, "fix", version=ver(ticked)))
        self.assertEqual(writes(self.world), [])
        va.answer_prompt(SLUG, ISSUE, C, "rerun", version=ver(ticked))
        self.assertEqual(len(writes(self.world)), 1)
        self.assertEqual(stored_body(self.world), vcard.tick(ticked, vcard.RERUN))

    def test_run_it_again_and_accept_take_the_version_read_before_a_fix_was_ticked(self):
        # A fix edits the card's own comment, and the card stays open: what the owner read before it must still do.
        seen = ver(card())
        for answer, note in (("rerun", None), ("accept", "Slow host.")):
            with self.subTest(answer=answer):
                self.world.reset()
                self.world.respond_json("gh", STATE, {"number": ISSUE, "state": "open"})
                ticked = vcard.tick(card(), vcard.FIX)
                self.store(ticked)
                va.answer_prompt(SLUG, ISSUE, C, answer, version=seen, note=note)
                self.assertEqual(len(writes(self.world)), 1)
                self.assertTrue(vcard.ticked(stored_body(self.world), va.CARD_LABEL[answer]))

    def test_the_fix_box_alone_does_not_change_a_cards_version_but_any_other_edit_does(self):
        body = card()
        self.assertEqual(ver(vcard.tick(body, vcard.FIX)), ver(body))
        for edited in (vcard.tick(body, vcard.RERUN), body.replace("AC1 failed on mbp.", "AC1 failed on eleven-m5."),
                       vcard.tick(vcard.tick(body, vcard.FIX), vcard.ACCEPT_AS_IS)):
            with self.subTest(edited=edited[-40:]):
                self.assertNotEqual(ver(edited), ver(body))

    def test_accept_with_other_words_on_an_accepted_card_is_already(self):
        accepted = vcard.tick(vcard.with_reason(card(), "Slow host."), vcard.ACCEPT_AS_IS)
        self.store(accepted)
        with self.assertRaises(va.Refused) as caught:
            va.answer_prompt(SLUG, ISSUE, C, "accept", version=ver(accepted), note="Other words.")
        self.assertEqual(str(caught.exception), va.ALREADY)
        self.assertEqual(writes(self.world), [])
        self.assertIsNone(va.answer_prompt(SLUG, ISSUE, C, "accept", version=ver(accepted), note="Slow host."))
        self.assertEqual(writes(self.world), [])

    def test_rerun_on_a_card_accepted_without_words_is_not_an_answer_and_writes_nothing(self):
        # The owner ticked "Accept as it is" on GitHub and has not yet given the words: a second tick would
        # leave both boxes ticked, an ambiguous card the runner keeps pending and the console refuses.
        ticked = vcard.tick(card(), vcard.ACCEPT_AS_IS)
        self.store(ticked)
        marker = parsed(ticked)
        self.assertFalse(va.answered(marker, [marker]))
        self.assertEqual(va.answers_of(marker, [marker]), ("fix", "accept"))
        with self.assertRaises(va.Refused) as caught:
            va.answer_prompt(SLUG, ISSUE, C, "rerun", version=ver(ticked))
        self.assertEqual(str(caught.exception), va.NOT_AN_ANSWER)
        self.assertEqual(writes(self.world), [])
        va.answer_prompt(SLUG, ISSUE, C, "accept", version=ver(ticked), note="Slow host.")
        self.assertFalse(va.ambiguous(parsed(stored_body(self.world))))

    def test_fix_on_a_card_whose_fix_is_filed_is_not_an_answer(self):
        body = card()
        filed = fm.render("verify-fix-filed", {**BASE, "fix": "500", "host": "mbp"}, "Fix filed as #500: x.")
        self.store(body, filed)
        with self.assertRaises(va.Refused) as caught:
            va.answer_prompt(SLUG, ISSUE, C, "fix", version=ver(body))
        self.assertEqual(str(caught.exception), va.NOT_AN_ANSWER)
        self.assertEqual(writes(self.world), [])


class ReadingTest(unittest.TestCase):
    def test_a_failure_cards_kind_and_answered(self):
        m = parsed(card())
        self.assertEqual((va.kind_of(m), va.labels(m)), ("failed-check", vcard.BOXES))
        self.assertFalse(va.answered(m, [m]))
        fix = parsed(vcard.tick(card(), vcard.FIX))
        self.assertFalse(va.answered(fix, [fix]))
        rerun = parsed(vcard.tick(card(), vcard.RERUN))
        self.assertTrue(va.answered(rerun, [rerun]))
        bare = parsed(vcard.tick(card(), vcard.ACCEPT_AS_IS))
        self.assertFalse(va.answered(bare, [bare]))
        words = parsed(vcard.tick(vcard.with_reason(card(), "Slow host."), vcard.ACCEPT_AS_IS))
        self.assertTrue(va.answered(words, [words]))
        both = parsed(vcard.tick(vcard.tick(card(), vcard.RERUN), vcard.ACCEPT_AS_IS))
        self.assertTrue(va.ambiguous(both))
        self.assertFalse(va.answered(both, [both]))

    def test_kinds_and_answered(self):
        paid = approve("paid")
        rows = [(ask(), "manual-check", ("Accept", "Reject"), "Accept"),
                (decision(), "verdict", ("Accept as passed", "Close as not verified"), "Accept as passed"),
                (approve(), "approval", ("Run it",), "Run it"),
                (paid, "paid-approval", ("Run it",), "Run it"),
                (stale(), "stale-check", ("Accept without eleven-m5",), "Accept without eleven-m5"),
                (act(), "act", (), None)]
        for body, kind, boxes, label in rows:
            with self.subTest(kind=kind):
                m = parsed(body)
                self.assertTrue(va.is_runner_prompt(m))
                self.assertEqual((va.kind_of(m), va.labels(m)), (kind, boxes))
                self.assertFalse(va.answered(m, [m]))
                if label is not None:
                    done = parsed(tick_one(body, label))
                    self.assertTrue(va.answered(done, [done]))
        self.assertTrue(va.is_paid(parsed(paid)))
        self.assertFalse(va.is_paid(parsed(approve())))
        live = parsed(approve())
        consumed = fm.parse(comment(C + 1, fm.render("verify-run", {"consumed": str(C), "host": "mbp"}, "Recorded.")))
        self.assertTrue(va.answered(live, [live, consumed]))
        self.assertFalse(va.is_runner_prompt(parsed(fm.render("owner-action", {"reason": "decision"}, "Recorded."))))

    def test_both_boxes_ticked_is_neither_answered_nor_settled(self):
        both = [parsed(tick_one(tick_one(ask(), "Accept"), "Reject")),
                parsed(tick_one(tick_one(decision(), "Accept as passed"), "Close as not verified"))]
        for m in both:
            with self.subTest(reason=m.fields["reason"]):
                self.assertFalse(va.answered(m, [m]))
                self.assertTrue(va.ambiguous(m))
        for m in (parsed(tick_one(ask(), "Accept")), parsed(tick_one(decision(), "Close as not verified"))):
            with self.subTest(single=m.fields["reason"]):
                self.assertTrue(va.answered(m, [m]))
                self.assertFalse(va.ambiguous(m))


class HeldSettledTest(unittest.TestCase):
    def triples(self, outcome):
        """A trusted held block (comment 10) and a trusted `verify-closed` of its version with `outcome`."""
        held = {"v": 1, "merge": "a" * 40, "checks": [{"ac": "AC1", "kind": "evidence", "host": "mbp"}]}
        text = "Held for verification.\n\n```verify\n" + json.dumps(held) + "\n```\n"
        key = f"10.{hashlib.sha256(json.dumps(held, sort_keys=True, separators=(',', ':')).encode()).hexdigest()[:16]}"
        closed = fm.render("verify-closed", {"block": key, "outcome": outcome}, "Closed.")
        return [(10, "OWNER", text), (11, "OWNER", closed)]

    def test_an_accepted_close_settles_the_block(self):
        self.assertTrue(va.held_settled(self.triples("accepted")))
        self.assertFalse(va.held_settled(self.triples("other")))


if __name__ == "__main__":
    unittest.main()
