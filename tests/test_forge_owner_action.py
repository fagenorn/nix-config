"""The owner-action marker format (issue 636): tick bodies, recommendations, decision boxes and the label
reconcile, against the fake gh. The commands that write the markers are the .NET `forge-claim owner-action` (its
xUnit tests and the recorded parity corpus)."""
import ast
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.claims import forge_markers as fm
from agent_tools.claims import forge_owner_action as foa
from .forge_world import ForgeWorld

SLUG, ISSUE = "octo/widgets", 7
ME = "h1/b1"
T0 = "2026-11-06T10:00:00Z"
OA_ENSURE = ["api", "-X", "POST", f"repos/{SLUG}/labels", "-f", "name=owner-action", "-f", "color=D93F0B"]
OA_ADD = ["api", "-X", "POST", f"repos/{SLUG}/issues/{ISSUE}/labels", "-f", "labels[]=owner-action"]
OA_REMOVE = ["api", "-X", "DELETE", f"repos/{SLUG}/issues/{ISSUE}/labels/owner-action"]
IP_ENSURE = ["api", "-X", "POST", f"repos/{SLUG}/labels", "-f", "name=in-progress", "-f", "color=FBCA04"]
IP_ADD = ["api", "-X", "POST", f"repos/{SLUG}/issues/{ISSUE}/labels", "-f", "labels[]=in-progress"]
IP_REMOVE = ["api", "-X", "DELETE", f"repos/{SLUG}/issues/{ISSUE}/labels/in-progress"]
OK_ENSURE = ["api", "-X", "POST", f"repos/{SLUG}/labels", "-f", "name=owner-answered", "-f", "color=0E8A16"]
OK_ADD = ["api", "-X", "POST", f"repos/{SLUG}/issues/{ISSUE}/labels", "-f", "labels[]=owner-answered"]
OK_REMOVE = ["api", "-X", "DELETE", f"repos/{SLUG}/issues/{ISSUE}/labels/owner-answered"]
REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "owner-action-prompts.json"
# The sentence of each reason, from the fixture the .NET OwnerActionPrompt also reads: not from the module under test.
SENTENCES = json.loads(FIXTURE.read_text("utf-8"))["sentences"]
QUESTIONS = [{"question": "Which host runs the paid smoke test?", "options": ["Run it on host one.", "Run it on host two."]},
             {"question": "May the delivery push the scratch branch?", "options": ["Approve: push the scratch branch."]}]


NOW = ["api", "--include", "rate_limit"]


def comment(cid, body, association="OWNER", login="octo", updated_at=T0):
    return {"id": cid, "body": body, "updated_at": updated_at, "created_at": updated_at,
            "author_association": association, "user": {"login": login}}


def marker_body(reason="decision", items=("Which flag?",), holder=ME):
    return fm.render("owner-action", {"issue": str(ISSUE), "reason": reason, "holder": holder},
                     SENTENCES[reason], "\n".join(f"- {item}" for item in items))


def box_body(questions=QUESTIONS, ticks=(), clears=None, round_no=1, rec=None):
    """A decision prompt; `ticks` holds (question index, option index) pairs to tick."""
    fields = {"issue": str(ISSUE), "reason": "decision", "holder": ME, "round": str(round_no),
              "opts": foa.options_digest(questions), **({"rec": rec} if rec else {}),
              **({"clears": clears} if clears else {})}
    lines = []
    for qi, q in enumerate(questions):
        lines += ["", f"**Q{qi + 1}.** {q['question']}"]
        lines += [f"- [{'x' if (qi, oi) in ticks else ' '}] {o}" for oi, o in enumerate(q["options"])]
    return fm.render("owner-action", fields, SENTENCES["decision"], "\n".join(lines))


CALLERS = ("python/agent_tools/console/answer.py", "python/agent_tools/console/inbox.py",
           "python/agent_tools/claims/owner_actions.py", "python/agent_tools/verification/verify_checks.py",
           "python/agent_tools/verification/verify_owner.py", "python/agent_tools/verification/verify_run.py")


def names_read_from_the_module(source):
    """Every name a caller reads off `forge_owner_action`, under whichever alias it imports it as."""
    tree = ast.parse(source)
    aliases = {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
               and n.module == "agent_tools.claims" for a in n.names if a.name == "forge_owner_action"}
    names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
             and isinstance(n.value, ast.Name) and n.value.id in aliases}
    names |= {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
              and n.module == "agent_tools.claims.forge_owner_action" for a in n.names}
    return names


class FormatHalfTest(unittest.TestCase):
    def test_the_module_is_the_format_half_its_in_process_callers_read(self):
        for gone in ("add_actions", "_post", "_end", "_status"):
            with self.subTest(gone=gone):
                self.assertFalse(hasattr(foa, gone), f"{gone} is the command half; the .NET tool owns it")
        for path in CALLERS:
            read = names_read_from_the_module((REPO_ROOT / path).read_text(encoding="utf-8"))
            self.assertTrue(read, f"{path} reads nothing from forge_owner_action: the caller list is stale")
            for name in sorted(read):
                with self.subTest(caller=path, name=name):
                    self.assertTrue(hasattr(foa, name), f"{path} reads forge_owner_action.{name}")


class Base(unittest.TestCase):
    def setUp(self):
        self.world = ForgeWorld(self)
        for argv in (OA_ENSURE, OA_ADD, OA_REMOVE, IP_ENSURE, IP_ADD, IP_REMOVE, OK_ENSURE, OK_ADD, OK_REMOVE):
            self.world.respond("gh", argv)
        self.world.respond("gh", NOW, stdout="HTTP/2.0 200 OK\nDate: Fri, 06 Nov 2026 10:00:00 GMT\n\n{}")
        self.tmp = Path(tempfile.mkdtemp())

    def store(self, *comments, next_id=40):
        self.world.comment_store(SLUG, ISSUE, list(comments), next_id=next_id)

    def items(self, value):
        path = self.tmp / f"items-{len(list(self.tmp.iterdir()))}.json"  # one file per call
        path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")
        return str(path)

    def mutations(self):
        return [argv for argv in self.world.argvs("gh") if "-X" in argv]

    def live(self):
        markers = [m for m in (fm.parse(c) for c in self.world.stored()) if m]
        return [m.comment_id for m in markers if m.kind == "owner-action" and fm.is_live(m, markers)]


class StatusTest(Base):


    def test_marker_sentence_is_the_second_line(self):
        marker = fm.parse(comment(30, marker_body("conflict", items=("Merge conflict in flake.lock", "second"))))
        self.assertEqual(foa.marker_sentence(marker), SENTENCES["conflict"])
        spaced = fm.parse(comment(31, fm.render("owner-action", {"issue": str(ISSUE), "reason": "conflict",
                                                                 "holder": ME}, "  Two   spaces  ")))
        self.assertEqual(foa.marker_sentence(spaced), "Two spaces")


class TickBodyTest(unittest.TestCase):
    def test_tick_body_ticks_exactly_the_chosen_boxes(self):
        self.assertEqual(foa.tick_body(box_body(), [1, 0]), box_body(ticks={(0, 1), (1, 0)}))

    def test_tick_body_replaces_an_earlier_tick(self):
        self.assertEqual(foa.tick_body(box_body(ticks={(0, 0)}), [1, 0]), box_body(ticks={(0, 1), (1, 0)}))

    def test_tick_body_keeps_crlf_and_every_other_line(self):
        lines = box_body().replace("\n", "\r\n").split("\r\n")
        lines.insert(4, "Some free text.")  # after the Q1 header
        lines.insert(2, "- [ ] stray box")  # before the first header
        body = "\r\n".join(lines)
        result = foa.tick_body(body, [0, 0])
        self.assertEqual(len(result), len(body))
        changed = [(a, b) for a, b in zip(body, result) if a != b]
        self.assertEqual(changed, [(" ", "x"), (" ", "x")])
        self.assertEqual(result.count("\r\n"), body.count("\r\n"))
        self.assertIn("- [ ] stray box", result)

    def test_tick_body_refuses_a_wrong_choice(self):
        for choices in ([0], [0, 0, 0], [2, 0], [-1, 0], [True, 0], ["0", 0]):
            with self.subTest(choices=choices), self.assertRaises(ValueError):
                foa.tick_body(box_body(), choices)

    def test_a_ticked_body_reads_as_answered(self):
        marker = fm.parse({"id": 1, "body": foa.tick_body(box_body(), [1, 0]), "updated_at": T0})
        self.assertTrue(foa.answered(marker))
        self.assertEqual([q["chosen"] for q in foa.verified_questions(marker)],
                         ["Run it on host two.", "Approve: push the scratch branch."])


class RecommendedTest(Base):
    def test_recommended_reads_the_rec_field(self):
        marker = fm.parse(comment(1, box_body(rec="2.0")))
        self.assertEqual(foa.recommended(marker), ["Run it on host two.", None])

    def test_a_malformed_rec_names_nothing(self):
        for rec, expected in ((None, [None, None]), ("1", [None, None]), ("2.0.1", [None, None]),
                              ("x.1", [None, None]), ("3.0", [None, None])):
            with self.subTest(rec=rec):
                self.assertEqual(foa.recommended(fm.parse(comment(1, box_body(rec=rec)))), expected)
        edited = box_body(rec="2.1").replace("host two", "host nine")
        self.assertEqual(foa.recommended(fm.parse(comment(1, edited))), [])


class DecisionBoxTest(Base):


    # One test per body: the fake's call log is never cleared by `store`, so a loop would accumulate.


    def test_box_lines_before_any_question_header_are_ignored(self):
        body = fm.render("owner-action", {"issue": str(ISSUE), "reason": "decision", "holder": ME},
                         SENTENCES["decision"], "- [x] stray\n- [ ] other")
        self.assertEqual(foa.read_questions(body), [])


    def test_no_text_says_reply_on_this_issue(self):
        roots = [REPO_ROOT / "python/agent_tools", REPO_ROOT / "home/common/claude-code/skills",
                 REPO_ROOT / "home/common/agent-skills/skills", REPO_ROOT / "home/common/agent-skills/standards"]
        def hits(phrase, among):
            return [str(p) for root in among for p in root.rglob("*") if p.is_file()
                    and p.suffix in (".py", ".js", ".md") and phrase in p.read_text(encoding="utf-8").lower()]
        self.assertEqual(hits("reply on this issue", roots), [])
        self.assertEqual(hits("say how", roots[:1]), [])
        self.assertNotIn("say how", " ".join(SENTENCES.values()))


HR_REMOVE = ["api", "-X", "DELETE", f"repos/{SLUG}/issues/{ISSUE}/labels/agent%3Ahuman-required"]
ANSWERED = {(0, 0), (1, 0)}


class ReconcileTest(Base):
    def setUp(self):
        super().setUp()
        self.world.respond("gh", HR_REMOVE)

    def labelled(self, *comments, labels=("owner-action",), fail_once=()):
        self.world.comment_store(SLUG, ISSUE, list(comments), next_id=40, labels=list(labels),
                                 fail_once=list(fail_once))

    def label_writes(self):
        return [a for a in self.mutations() if "labels" in a[3]]

    def test_a_ticked_approve_box_is_answered_in_one_pass(self):
        self.labelled(comment(30, box_body([QUESTIONS[1]], ticks={(0, 0)})))
        self.assertEqual([(l["issue"], l["state"], l["reason"]) for l in foa.reconcile(SLUG)],
                         [(ISSUE, "answered", "owner_answered")])
        self.assertEqual(self.world.issue()["labels"], ["owner-answered"])
        self.assertEqual(self.label_writes(), [OK_ENSURE, OK_ADD, OA_REMOVE])

    def test_a_ticked_option_box_is_answered_in_one_pass(self):
        self.labelled(comment(30, box_body(ticks={(0, 1), (1, 0)})))
        foa.reconcile(SLUG)
        self.assertEqual(self.world.issue()["labels"], ["owner-answered"])

    def test_an_unanswered_prompt_keeps_owner_action(self):
        for ticks in (set(), {(0, 0)}):
            with self.subTest(ticks=ticks):
                self.labelled(comment(30, box_body(ticks=ticks)))
                self.assertEqual(foa.reconcile(SLUG)[0]["state"], "open")
                self.assertEqual(self.world.issue()["labels"], ["owner-action"])

    def test_a_second_pass_writes_nothing(self):
        self.labelled(comment(30, box_body(ticks=ANSWERED)))
        foa.reconcile(SLUG)
        before = len(self.mutations())
        foa.reconcile(SLUG)
        self.assertEqual(len(self.mutations()), before)

    def test_an_interrupted_label_write_is_repaired_by_the_next_pass(self):
        self.labelled(comment(30, box_body(ticks=ANSWERED)), fail_once=["remove_label"])
        self.assertEqual(foa.reconcile(SLUG)[0]["reason"], "forge_error")
        self.assertEqual(sorted(self.world.issue()["labels"]), ["owner-action", "owner-answered"])
        foa.reconcile(SLUG)
        self.assertEqual(self.world.issue()["labels"], ["owner-answered"])

    def test_an_unticked_box_flips_back_to_owner_action(self):
        self.labelled(comment(30, box_body(ticks={(0, 0)})), labels=("owner-answered",))
        foa.reconcile(SLUG)
        self.assertEqual(self.world.issue()["labels"], ["owner-action"])

    def test_an_ended_prompt_drops_owner_answered(self):
        self.labelled(comment(30, box_body(ticks=ANSWERED)), comment(31, fm.end_body(30, "resolved")),
                      labels=("owner-answered",))
        self.assertEqual(foa.reconcile(SLUG)[0]["state"], "none")
        self.assertEqual(self.world.issue()["labels"], [])

    def test_an_answered_prompt_that_clears_human_required_removes_it(self):
        self.labelled(comment(30, box_body(ticks=ANSWERED, clears="agent:human-required")),
                      labels=("owner-action", "agent:human-required"))
        foa.reconcile(SLUG)
        self.assertEqual(self.world.issue()["labels"], ["owner-answered"])

    def test_a_prompt_without_clears_keeps_human_required(self):
        self.labelled(comment(30, box_body(ticks=ANSWERED)), labels=("owner-action", "agent:human-required"))
        foa.reconcile(SLUG)
        self.assertEqual(sorted(self.world.issue()["labels"]), ["agent:human-required", "owner-answered"])
        self.assertNotIn(HR_REMOVE, self.mutations())

    def test_an_untrusted_prompt_counts_for_nothing(self):
        self.labelled(comment(30, box_body(ticks=ANSWERED), "NONE"))
        self.assertEqual(foa.reconcile(SLUG)[0]["state"], "none")
        self.assertEqual(self.world.issue()["labels"], ["owner-action"])

    def test_an_answered_decision_beside_another_live_owner_action_keeps_both(self):
        self.labelled(comment(30, box_body(ticks=ANSWERED)), comment(31, marker_body("conflict", ("Fix it.",))))
        self.assertEqual(foa.reconcile(SLUG)[0]["state"], "open")
        self.assertEqual(sorted(self.world.issue()["labels"]), ["owner-action", "owner-answered"])

    def test_a_later_unanswered_round_keeps_owner_action(self):
        self.labelled(comment(30, box_body(ticks=ANSWERED)), comment(31, box_body(round_no=2)))
        self.assertEqual(foa.reconcile(SLUG)[0]["state"], "open")
        self.assertEqual(self.world.issue()["labels"], ["owner-action"])


def marker_of(fields, body, kind="owner-action"):
    return fm.Marker(1, kind, dict(fields), body, datetime(2026, 11, 6, tzinfo=timezone.utc))


class PromptFixtureTest(unittest.TestCase):
    """tests/fixtures/owner-action-prompts.json is the prompt format both languages hold; the .NET
    OwnerActionPrompt reads the same file, so an edit to it is re-judged by both."""

    @classmethod
    def setUpClass(cls):
        cls.cases = json.loads(FIXTURE.read_text("utf-8"))

    def test_every_fixture_case_holds(self):
        self.assertEqual(list(foa.TRUSTED), self.cases["trusted"])
        ids = []
        for section, check in (("render", self.check_render), ("digest", self.check_digest),
                               ("read", self.check_read), ("verify", self.check_verify),
                               ("recommended", self.check_recommended), ("tick", self.check_tick)):
            self.assertTrue(self.cases[section], section)
            for case in self.cases[section]:
                ids.append(case["id"])
                with self.subTest(case["id"]):
                    check(case)
        self.assertEqual(len(ids), len(set(ids)), "case ids are unique")

    def check_render(self, case):
        self.assertEqual(foa.render_questions(case["questions"]), case["text"])

    def check_digest(self, case):
        self.assertEqual(foa.options_digest(case["questions"]), case["digest"])

    def check_read(self, case):
        self.assertEqual(foa.read_questions(case["body"]), case["questions"])

    def check_verify(self, case):
        marker = marker_of(case["fields"], case["body"], case.get("kind", "owner-action"))
        self.assertEqual(foa.verified_questions(marker), case["verified"])
        self.assertEqual(foa.answered(marker), case["answered"])

    def check_recommended(self, case):
        self.assertEqual(foa.recommended(marker_of(case["fields"], case["body"])), case["recommended"])

    def check_tick(self, case):
        if case.get("refused"):
            with self.assertRaises(ValueError):
                foa.tick_body(case["body"], case["choices"])
        else:
            self.assertEqual(foa.tick_body(case["body"], case["choices"]), case["ticked"])
