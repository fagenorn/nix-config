"""The fixed project question check (#1271): each answer reads its own console records.

Run: just agent-workflow-tests
"""

import contextlib
import io
import json
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from agent_tools.console import event_log, manager_check, project_question, question_check, view
from agent_tools.verification import verify_exec
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

ROOT = Path(__file__).resolve().parents[1]
WRAPPER = "home/common/verify-pending/checks/console-question-check"
PROJECT = "owner/p01"
REV = "1" * 40
READ = "/s/project-question-settings/{}.records.json"
T1 = "What shipped, and what is live, in the last 7 days?"
T2 = "What costs the most time or tokens per issue, and is anything in the backlog to improve it?"
T3 = "Why did the most recent failed production run fail?"
TEXTS = (T1, T2, T3)
KEYS = ("a" * 32, "b" * 32, "c" * 32)
START = datetime.fromisoformat("2026-11-20T10:00:00+00:00")


# The records' spend section as the console writes it (`question_records.encode`), with a figure outside the spend
# section (a sprint's tokens) that no answer may be grounded on.
RECORDS = json.dumps({
    "project_id": PROJECT,
    "sprints": [{"sprint_id": "s1", "tokens": 99999, "dollars": 7.77}],
    "spend": {
        "note": "Tokens are counted 1357 times at 0.99 dollars.", "first_day": "2026-10-22", "last_day": "2026-11-20",
        "days": [{"day": "2026-11-19", "tokens": 1500, "dollars": 0.15, "approximate": False}],
        "runs": [{"run_id": "r1", "issues": [1357], "tokens": 4200, "dollars": 0.42, "approximate": False,
                  "phases": {"plan": {"tokens": 1200, "dollars": 0.1, "approximate": False}}}],
        "issues": [{"issue": 1357, "tokens": 1200000, "dollars": 38.1, "approximate": True,
                    "runs": ["r1"], "shared_runs": []}],
        "sprints": []}}, indent=1, sort_keys=True) + "\n"


# The same records with the transcripts part a deeper question is also told to read.
DEEP_RECORDS = json.dumps({**json.loads(RECORDS), "transcripts": {
    "phases": [{"phase": "plan", "tokens": 1234567, "seconds": 90}]}}, indent=1, sort_keys=True) + "\n"
DEEP_KEY = KEYS[0]


def grounded(qid):
    return "Answer: figures, 4,200 tokens ($0.42)\nRead: " + READ.format(qid) + " (spend)"


class Harness:
    """One check scenario: the console's own view code over a list of rows, and the seams."""

    def __init__(self, case, events=None):
        directory = Path(case.enterContext(tempfile.TemporaryDirectory()))
        self.case = case
        self.seq = 0
        self.events = []
        for row in events if events is not None else [self.registered(PROJECT)]:
            self.events.append(row)
        self.state_file = directory / "checks" / "state.json"
        self.result_file = directory / "checks" / "result.json"
        self.token_file = directory / "token"
        self.token_file.write_text("tok\n", encoding="utf-8")
        self.posts = []
        self.saved_before_post = []
        self.views = []
        self.sleeps = []
        self.clock = START
        self.keys = iter(KEYS)
        self.new_keys = 0
        self.rev = REV
        self.after_post = None
        self.view_hook = None
        self.record_texts = {}

    def row(self, kind, project, payload):
        self.seq += 1
        return event_log.Event(self.seq, f"2026-11-17T10:00:{self.seq:02d}Z", kind, project, payload)

    def registered(self, project):
        return self.row("project.registered", project, {"root": "/srv/" + project.split("/")[1]})

    def asked(self, qid, text, key=None):
        payload = {"question_id": qid, "question": text}
        if key is not None:
            payload["request_key"] = key
        return self.row(event_log.PROJECT_QUESTION_ASKED, PROJECT, payload)

    def answered(self, qid, answer):
        return self.row(event_log.PROJECT_QUESTION_ANSWERED, PROJECT,
                        {"question_id": qid, "outcome": "answered", "answer": answer})

    def settled(self, qid, outcome, reason):
        return self.row(event_log.PROJECT_QUESTION_ANSWERED, PROJECT,
                        {"question_id": qid, "outcome": outcome, "reason": reason})

    def add(self, *rows):
        self.events.extend(rows)

    def seed(self, answers, keys=KEYS):
        """Ask the three fixed questions under `keys` as q1..q3, answered by `answers` (None: working)."""
        for number, (text, key, answer) in enumerate(zip(TEXTS, keys, answers), 1):
            qid = f"q{number}"
            self.add(self.asked(qid, text, key))
            if answer is not None:
                self.add(self.answered(qid, answer))

    # the seams
    def state(self, url):
        if self.view_hook:
            self.view_hook()
        shown = view.derive_view(view.project_states(self.events).values(),
                                 project_questions=project_question.asked_questions(self.events))
        self.views.append(shown)
        return shown

    def post(self, url, token, document):
        keys = {}
        if self.state_file.exists():
            saved = json.loads(self.state_file.read_text(encoding="utf-8"))
            keys = saved["projects"].get(document["project_id"], {}).get("keys", {})
        self.saved_before_post.append(keys.get(document["question"]) == document["request_key"])
        self.posts.append((url, token, document))
        if self.after_post:
            return self.after_post(document)
        return 204, ""

    def now(self):
        return self.clock

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.clock += timedelta(seconds=seconds)

    def new_key(self):
        self.new_keys += 1
        return next(self.keys)

    def revision(self):
        return self.rev

    def records(self, question_id):
        return self.record_texts.get(question_id, RECORDS)

    def run(self, *extra, files=True, **seams):
        argv = ["--project", PROJECT, "--token-file", str(self.token_file),
                *(["--state-file", str(self.state_file), "--result-file", str(self.result_file)] if files else []),
                *extra]
        wired = dict(state=self.state, post=self.post, now=self.now, sleep=self.sleep,
                     new_key=self.new_key, revision=self.revision, records=self.records)
        wired.update(seams)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = question_check.main(argv, **wired)
        self.case.assertEqual(err.getvalue(), "")
        lines = out.getvalue().splitlines()
        self.case.assertEqual(len(lines), 1, out.getvalue())
        self.stdout = out.getvalue()
        return code, json.loads(lines[0])

    def result(self):
        return json.loads(self.result_file.read_text(encoding="utf-8"))

    def saved(self):
        return json.loads(self.state_file.read_text(encoding="utf-8"))

    def documents(self):
        return [document for _, _, document in self.posts]


def three_posts(keys=KEYS):
    return [{"project_id": PROJECT, "question": text, "request_key": key}
            for text, key in zip(TEXTS, keys)]


class QuestionCheckTest(unittest.TestCase):
    def test_a_first_run_asks_each_fixed_question_once_under_a_saved_key_and_waits(self):
        quiet = [Harness(self, []).registered(f"owner/p0{n}") for n in range(1, 6)]
        for name, events in (("one project", None), ("a quiet group", quiet)):
            with self.subTest(name):
                h = Harness(self, events)
                code, line = h.run()
                self.assertEqual((code, line["status"]), (75, "waiting"))
                self.assertEqual(h.documents(), three_posts())
                self.assertEqual(h.saved_before_post, [True, True, True])
                self.assertEqual({token for _, token, _ in h.posts}, {"tok"})
                self.assertGreaterEqual(sum(h.sleeps), 480)
                self.assertLessEqual(sum(h.sleeps), 480 + question_check.POLL_SECONDS)
                self.assertEqual(h.saved(), {"projects": {PROJECT: {
                    "revision": REV, "keys": dict(zip(TEXTS, KEYS))}}})
                if events is not None:
                    shown = h.views[0]
                    self.assertEqual([e["type"] for e in shown["entries"]], ["quiet_group"])
                    self.assertIsNone(shown["entries"][0]["projects"][0]["questions"])

    def test_a_rerun_of_the_same_revision_after_an_interruption_posts_the_saved_keys_once(self):
        h = Harness(self)
        old = ("d" * 32, "e" * 32, "f" * 32)
        h.state_file.parent.mkdir(parents=True)
        h.state_file.write_text(json.dumps({"projects": {PROJECT: {
            "revision": REV, "keys": dict(zip(TEXTS, old))}}}), encoding="utf-8")
        h.after_post = lambda document: (h.add(h.asked(
            f"q{len(h.posts)}", document["question"], document["request_key"])), (204, ""))[1]
        code, line = h.run()
        self.assertEqual((code, line["status"]), (75, "waiting"))
        self.assertEqual(h.documents(), three_posts(old))
        self.assertEqual(h.new_keys, 0)

    def test_a_kept_key_answered_by_its_receipt_after_retention_is_replaced_and_asked_again(self):
        h = Harness(self)
        old = ("d" * 32, "e" * 32, "f" * 32)
        h.state_file.parent.mkdir(parents=True)
        h.state_file.write_text(json.dumps({"projects": {PROJECT: {
            "revision": REV, "keys": dict(zip(TEXTS, old))}}}), encoding="utf-8")
        receipts = set(old)

        def post(document):
            # The console answers 204 to a key it has a receipt of and starts nothing; a new key is a new question.
            if document["request_key"] not in receipts:
                number = len(h.posts)
                h.add(h.asked(f"q{number}", document["question"], document["request_key"]),
                      h.answered(f"q{number}", grounded(f"q{number}")))
            return 204, ""

        h.after_post = post
        code, line = h.run()
        self.assertEqual((code, line["status"]), (0, "met"))
        self.assertEqual([d["request_key"] for d in h.documents()], [*old, *KEYS])
        self.assertEqual(h.saved()["projects"][PROJECT]["keys"], dict(zip(TEXTS, KEYS)))
        self.assertEqual(h.new_keys, 3)
        self.assertEqual(h.saved_before_post, [True] * 6)
        code, line = h.run()
        self.assertEqual((code, line["status"], len(h.posts)), (0, "met", 6))

    def test_a_kept_key_accepted_and_served_only_in_question_live_is_not_taken_for_an_expired_receipt(self):
        # #2818: between passes the owner's state holds an accepted question only in its top-level `question_live` member.
        h = Harness(self)
        h.state_file.parent.mkdir(parents=True)
        h.state_file.write_text(json.dumps({"projects": {PROJECT: {
            "revision": REV, "keys": dict(zip(TEXTS, KEYS))}}}), encoding="utf-8")

        def live_only(url):
            shown = h.state(url)
            for entry in shown["entries"]:
                if entry.get("project_id") == PROJECT:
                    live = entry["questions"]
                    entry["questions"] = None
                    return {**shown, "question_live": {PROJECT: live}}
            return shown

        def post(document):
            number = len(h.posts)
            h.add(h.asked(f"q{number}", document["question"], document["request_key"]))
            return 204, ""

        h.after_post = post
        code, line = h.run("--wait", "1", state=live_only)
        self.assertEqual(h.new_keys, 0)
        self.assertEqual([d["request_key"] for d in h.documents()], list(KEYS))
        self.assertEqual(h.saved()["projects"][PROJECT]["keys"], dict(zip(TEXTS, KEYS)))

    def test_an_older_revisions_answered_questions_are_never_judged(self):
        h = Harness(self)
        old = ("d" * 32, "e" * 32, "f" * 32)
        h.state_file.parent.mkdir(parents=True)
        h.state_file.write_text(json.dumps({"projects": {PROJECT: {
            "revision": "0" * 40, "keys": dict(zip(TEXTS, old))}}}), encoding="utf-8")
        h.seed([grounded("q1"), grounded("q2"), grounded("q3")], keys=old)
        code, line = h.run()
        self.assertEqual((code, line["status"]), (75, "waiting"))
        self.assertEqual(h.documents(), three_posts())
        self.assertEqual(h.saved(), {"projects": {PROJECT: {
            "revision": REV, "keys": dict(zip(TEXTS, KEYS))}}})
        result = h.result()
        self.assertEqual(result["revision"], REV)
        self.assertEqual([q["shown"] for q in result["questions"]], [None] * 3)

    def test_an_accepted_post_whose_response_was_lost_is_found_and_not_posted_again(self):
        h = Harness(self)

        def lost(document):
            number = len(h.posts)
            h.add(h.asked(f"q{number}", document["question"], document["request_key"]),
                  h.answered(f"q{number}", grounded(f"q{number}")))
            return None, "the console did not answer"

        h.after_post = lost
        code, line = h.run()
        self.assertEqual((code, line["status"], len(h.posts)), (0, "met", 3))
        h.after_post = None
        code, line = h.run()
        self.assertEqual((code, line["status"], len(h.posts)), (0, "met", 3))

    def test_an_owners_question_with_the_same_text_is_never_judged(self):
        for key in (None, "9" * 32):
            with self.subTest(key=key):
                h = Harness(self)
                h.seed([grounded("q1"), grounded("q2"), grounded("q3")], keys=(key,) * 3)
                code, line = h.run()
                self.assertEqual((code, line["status"]), (75, "waiting"))
                self.assertEqual(h.documents(), three_posts())

    def test_three_answers_that_read_their_own_records_are_met(self):
        h = Harness(self)
        h.seed([grounded("q1"), grounded("q2"), grounded("q3")])
        code, line = h.run()
        self.assertEqual((code, line["status"], line["verdicts"]), (0, "met", ["grounded"] * 3))
        questions = h.result()["questions"]
        self.assertEqual([q["shown"]["id"] for q in questions], ["q1", "q2", "q3"])
        last = {q["id"]: q for t in h.views[-1]["entries"][0]["questions"]["threads"]
                for q in t["questions"]}
        for question in questions:
            self.assertEqual(question["shown"], last[question["shown"]["id"]])

    def test_a_citation_in_the_prompts_path_formats_is_grounded(self):
        path = READ.format("q1")
        for read in ("`" + path + "`", "flake.nix, " + path + ":1-40.",
                     "the records file (" + path + ")", "- " + path):
            with self.subTest(read=read):
                h = Harness(self)
                h.seed(["Answer: x\nRead: " + read, grounded("q2"), grounded("q3")])
                code, line = h.run()
                self.assertEqual(line["verdicts"][0], "grounded")
        self.assertIs(question_check.cites(None, "q2.records.json"), False)

    def test_another_file_a_backup_or_a_missing_citation_is_ungrounded(self):
        for answer in ("Answer: x\nRead: " + READ.format("q2"),
                       "Answer: x\nRead: " + READ.format("q1") + ".bak",
                       "Answer: x\nRead: /s/xq1.records.json",
                       "Answer: x\nRead: flake.nix",
                       "Answer: x",
                       "Answer: x\nRead: none",
                       "Read: " + READ.format("q1")):
            with self.subTest(answer=answer):
                h = Harness(self)
                h.seed([answer, grounded("q2"), grounded("q3")])
                code, line = h.run()
                self.assertEqual((code, line["status"]), (1, "not_met"))
                self.assertEqual(line["verdicts"][0], "ungrounded")

    def test_a_cost_answer_that_names_no_spend_figure_is_not_met(self):
        h = Harness(self)
        h.seed([grounded("q1"),
                "Answer: Planning costs the most per issue.\nRead: " + READ.format("q2") + " (spend)",
                grounded("q3")])
        code, line = h.run()
        self.assertEqual((code, line["status"], line["verdicts"]),
                         (1, "not_met", ["grounded", "ungrounded", "grounded"]))

    def cost(self, answer, read=None, records=None):
        """Run the check over a cost answer (QUESTIONS[1]) and give its verdict."""
        h = Harness(self)
        if records is not None:
            h.record_texts["q2"] = records
        h.seed([grounded("q1"), "Answer: " + answer + "\nRead: " + (read or READ.format("q2") + " (spend)"),
                grounded("q3")])
        code, line = h.run()
        return line["verdicts"][1]

    def test_a_cost_answer_quoting_no_figure_of_its_records_spend_is_not_met(self):
        for answer in ("For issues 1357, 1364, and 1370 tokens were unavailable.",
                       "The cost command failed with: $1: unbound variable",
                       "For issue #7, tokens were unavailable.",
                       "Issues 1357 to 1364 and 1370 used none.",
                       "Planning dominated, about 1.2M tokens or $38.", "Sprint s1 used 99,999 tokens ($7.77).",
                       "Planning cost $0.43.", "Planning cost $0.4.", "Planning cost 0.42.", "Planning cost $0.425.",
                       "Planning used 4,20 tokens.", "Planning used 42000 tokens.", "Planning used 4,200.5 tokens.",
                       "Planning cost $38.", "Planning cost $4,200.", "Planning cost $0.42abc.",
                       "The note says 1357 and 0.99."):
            with self.subTest(answer=answer):
                self.assertEqual(self.cost(answer), "ungrounded")

    def test_a_cost_answer_is_ungrounded_when_its_records_hold_no_spend_figure_to_read(self):
        h = Harness(self)
        h.seed([grounded("q1"), grounded("q2"), grounded("q3")])
        code, line = h.run(records=lambda question_id: None)
        self.assertEqual((code, line["verdicts"]), (1, ["grounded", "ungrounded", "grounded"]))
        for records in ('{"spend": null}', "{}", "[]", "not json", '{"spend": []}'):
            with self.subTest(records=records):
                self.assertEqual(self.cost("Planning used 4,200 tokens ($0.42).", records=records), "ungrounded")

    def test_the_default_records_reader_reads_the_retained_file_of_the_question(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = directory / "console" / project_question.SETTINGS_DIR
        settings.mkdir(parents=True)
        (settings / ("q2" + project_question.RECORDS_SUFFIX)).write_text(RECORDS, encoding="utf-8")
        for answer, verdict in (("Planning used 4,200 tokens.", "grounded"), ("Planning used 4,201 tokens.", "ungrounded")):
            with self.subTest(answer=answer):
                h = Harness(self)
                h.seed([grounded("q1"), "Answer: " + answer + "\nRead: " + READ.format("q2") + " (spend)",
                        grounded("q3")])
                with mock.patch.object(manager_check, "_state_dir", return_value=directory / "console"):
                    code, line = h.run(records=None)
                self.assertEqual(line["verdicts"][1], verdict)
        with self.subTest("no retained file"):
            h = Harness(self)
            h.seed([grounded("q1"), grounded("q2"), grounded("q3")])
            with mock.patch.object(manager_check, "_state_dir", return_value=directory / "none"):
                code, line = h.run(records=None)
            self.assertEqual(line["verdicts"][1], "ungrounded")

    def test_a_cost_answer_quoting_a_figure_of_its_records_spend_is_grounded_in_any_phrasing(self):
        for answer in ("#7 cost 4,200 tokens.", "#7 cost 4200 tokens.", "#7 cost $0.42.",
                       "Cost $38.10 over 1,200,000 tokens.",
                       "Per issue: 4,200 tokens on average.", "Average per run: 4,200 tokens.",
                       "Issue #1357 \u2014 4,200 tokens.", "#1357 \u2013 1,200,000 tokens", "#1357 - 4,200 tokens",
                       "- **#1357** \u2014 1,200,000 tokens",
                       "- #1357 \u2014 1,200,000 tokens, the most of any issue",
                       "Issue 1357 - 4,200 tokens.", "#1357 4,200 tokens", "top run 4,200 tokens",
                       "by run: 4,200 tokens", "4,200 output tokens", "1,200,000 cache-read tokens",
                       "tokens: 1,200,000", "$0.42 per run",
                       "For issues 1357, 1364, and 1370 it was 4,200 tokens.", "**4,200** tokens", "**$0.42**",
                       "`4,200` tokens", "`$0.42`", "Planning used 1,500 tokens on 2026-11-19.",
                       "1200 tokens in plan", "$ 0.42", "(4,200)", "$38.10, 4,200"):
            with self.subTest(answer=answer):
                self.assertEqual(self.cost(answer), "grounded")

    def test_a_cost_answer_whose_spend_part_is_not_its_own_files_is_not_met(self):
        own = READ.format("q2")
        for read in (own + " (deliveries), old-profile.md (spend)", own,
                     "old-profile.md (spend), " + own + " (deliveries)"):
            with self.subTest(read=read):
                self.assertEqual(self.cost("#7 cost 4,200 tokens ($0.42).", read=read), "ungrounded")

    def test_a_cost_answer_citing_the_records_with_spend_excluded_is_not_met(self):
        for read in (READ.format("q2") + " (deliveries only, excluding spend)",
                     READ.format("q2") + " (excluding deliveries and spend)",
                     READ.format("q2") + " (excluding deliveries, spend)",
                     READ.format("q2") + " (not spend)",
                     READ.format("q2") + " (deliveries, skipped spend)",
                     READ.format("q2") + " (everything but spend)",
                     READ.format("q2") + " (deliveries only, spend skipped)",
                     READ.format("q2") + " (deliveries; spend unread)"):
            with self.subTest(read=read):
                h = Harness(self)
                h.seed([grounded("q1"), "Answer: Planning used 4,200 tokens.\nRead: " + read, grounded("q3")])
                code, line = h.run()
                self.assertEqual((code, line["status"], line["verdicts"][1]),
                                 (1, "not_met", "ungrounded"))

    def test_a_cost_answer_with_a_spend_figure_from_its_spend_part_is_grounded(self):
        own = READ.format("q2")
        for answer in ("#7 cost 4,200 tokens.", "#7 cost $0.42."):
            for read in (own + " (spend)", "`" + own + "` (spend)", own + ":120-400 (spend, deliveries)",
                         own + " (deliveries, spend)", own + " (spend offset 3 limit 40)", own + " (spend part)",
                         own + " (spend section)", own + " (spend: offset 3 limit 40)",
                         "**" + own + "** (spend)", "**" + own + "**:1-40 (spend)", '"' + own + '" (spend)',
                         "'" + own + "' (spend)", '"' + own + '":1-40 (spend)'):
                with self.subTest(answer=answer, read=read):
                    h = Harness(self)
                    h.seed([grounded("q1"), "Answer: " + answer + "\nRead: " + read, grounded("q3")])
                    code, line = h.run()
                    self.assertEqual((code, line["verdicts"]), (0, ["grounded"] * 3))

    def test_a_question_other_than_cost_needs_no_spend_figure(self):
        h = Harness(self)
        h.seed(["Answer: x\nRead: " + READ.format("q1"), grounded("q2"),
                "Answer: x\nRead: " + READ.format("q3")])
        code, line = h.run()
        self.assertEqual((code, line["status"]), (0, "met"))

    def test_spend_figures_are_the_token_counts_and_two_place_dollars_of_the_spend_section_only(self):
        self.assertEqual(question_check.spend_figures(RECORDS), frozenset({
            "1500", "$0.15", "4200", "$0.42", "1200", "$0.10", "1200000", "$38.10"}))
        for records in (None, "", "not json", "[]", "{}", '{"spend": null}', '{"spend": 7}', '{"spend": []}'):
            with self.subTest(records=records):
                self.assertEqual(question_check.spend_figures(records), frozenset())
        self.assertEqual(question_check.spend_figures(
            '{"spend": {"days": [{"tokens": true, "dollars": false}, {"tokens": 1.5, "dollars": 3}]}}'),
            frozenset({"$3.00"}))

    def test_spend_figure_is_membership_of_a_quoted_number(self):
        figures = frozenset({"4200", "$0.42", "$1200.50"})
        for text in ("4200", "4,200 tokens", "$0.42", "$ 0.42", "**$0.42**", "($0.42)", "$1,200.50", "x 4,200."):
            with self.subTest(text=text):
                self.assertIs(question_check.spend_figure(text, figures), True)
        for text in (None, "", "42", "4,20", "42000", "4,200.5", "0.42", "$0.4", "$0.425", "$4,200", "$1200",
                     "x4200", "4200abc", "v4.200", "1.2M tokens"):
            with self.subTest(text=text):
                self.assertIs(question_check.spend_figure(text, figures), False)

    def test_cites_part_reads_the_part_of_the_questions_own_file(self):
        own = READ.format("q2")
        for read in ("Read: " + own + " (spend)", "Read: " + own + " (Spend, deliveries)",
                     "Read: " + own + ":1-40 (spend)", "Read: " + own + " (spend offset 3 limit 40)",
                     "Read: " + own + " (spend part)", "Read: " + own + " (spend: offset 3 limit 40)",
                     "Read: **" + own + "** (spend)", 'Read: "' + own + '" (spend)', "Read: '" + own + "' (spend)",
                     "Read: " + own + " (deliveries and spend)",
                     "Read: " + own + " (deliveries/spend)"):
            with self.subTest(read=read):
                self.assertIs(question_check.cites_part(read, "q2.records.json", "spend"), True)
        for read in (None, "Read: flake.nix (spend), " + own,
                     "Read: " + own + " (deliveries), old-profile.md (spend)",
                     "Read: /s/xq2.records.json (spend)",
                     "Read: " + own + " (spend); could not open it",
                     "Read: " + own + " (deliveries only, excluding spend)",
                     "Read: " + own + " (excluding deliveries and spend)",
                     "Read: " + own + " (excluding deliveries, spend)",
                     "Read: " + own + " (deliveries, skipped spend)", "Read: " + own + " (everything but spend)",
                     "Read: " + own + " (deliveries only, spend skipped)", "Read: " + own + " (deliveries; spend unread)",
                     "Read: " + own + " (spend omitted)",
                     "Read: the spend part of " + own):
            with self.subTest(read=read):
                self.assertIs(question_check.cites_part(read, "q2.records.json", "spend"), False)

    def test_a_failed_or_timed_out_question_is_not_met(self):
        for outcome, reason in (("failed", "the session broke"), ("timed_out", "ran too long")):
            with self.subTest(outcome=outcome):
                h = Harness(self)
                h.add(h.asked("q1", T1, KEYS[0]), h.settled("q1", outcome, reason))
                h.add(h.asked("q2", T2, KEYS[1]), h.answered("q2", grounded("q2")),
                      h.asked("q3", T3, KEYS[2]), h.answered("q3", grounded("q3")))
                code, line = h.run()
                self.assertEqual(code, 1)
                self.assertIn("failed", line["verdicts"])
                self.assertIn(reason, h.result()["questions"][0]["shown"]["state_text"])

    def test_it_waits_within_the_run_until_the_answers_settle(self):
        h = Harness(self)
        reads = []

        def after_post(document):
            number = len(h.posts)
            h.add(h.asked(f"q{number}", document["question"], document["request_key"]))
            return 204, ""

        def on_read():
            reads.append(1)
            if len(reads) == 3:
                h.add(*(h.answered(f"q{n}", grounded(f"q{n}")) for n in (1, 2, 3)))

        h.after_post, h.view_hook = after_post, on_read
        code, line = h.run()
        self.assertEqual((code, line["status"]), (0, "met"))
        self.assertEqual(len(h.sleeps), 2)
        self.assertEqual(len(h.posts), 3)

    def test_an_answer_that_says_it_could_not_open_its_records_is_ungrounded(self):
        own = READ.format("q1")
        path = READ.format("q2")
        for read in ("could not open " + own, own + ": could not open", "cannot read " + own + ".",
                     "flake.nix\n" + own + " (permission denied)", "unable to open `" + own + "`"):
            with self.subTest(read=read):
                h = Harness(self)
                h.seed(["Answer: x\nRead: " + read, grounded("q2"), grounded("q3")])
                code, line = h.run()
                self.assertEqual((code, line["verdicts"][0]), (1, "ungrounded"))
        for read in ("I tried to open " + path + ", but the hook denied it.", path + "; access was refused",
                     "Read " + path + ".\nIt could not be opened."):
            with self.subTest(read=read):
                self.assertFalse(question_check.cites("Read: " + read, "q2.records.json"))
        for read in ("flake.nix (could not open), " + path, path + ", docs/a.md",
                     path + " (failed activation)", path + " (the activation failed)",
                     path + " (build failed)",
                     "the production run failed; I read " + path):
            with self.subTest(read=read):
                self.assertTrue(question_check.cites("Read: " + read, "q2.records.json"))
        for read in (path + " (failed to open)", path + " (the run failed to open it)",
                     path + " (failed activation); could not open it"):
            with self.subTest(read=read):
                self.assertFalse(question_check.cites("Read: " + read, "q2.records.json"))
        for read in ("flake.nix (could not open), " + path, path + ", docs/a.md"):
            with self.subTest(read=read):
                self.assertTrue(question_check.cites("Read: " + read, "q2.records.json"))

    def test_a_malformed_state_file_is_a_setup_error_that_posts_nothing(self):
        for text in ('{"projects": {"owner/p01": {"revision": "1', "", "[]", "{}", '{"projects": []}',
                     json.dumps({"other": 1}),
                     json.dumps({"projects": {PROJECT: {"revision": REV, "keys": {T1: "not-a-key"}}}}),
                     json.dumps({"projects": {PROJECT: {"revision": REV, "keys": {T1: "A" * 32}}}}),
                     json.dumps({"projects": {PROJECT: {"revision": REV, "keys": {T1: "a" * 31}}}}),
                     json.dumps({"projects": {PROJECT: {"revision": REV, "keys": []}}}),
                     json.dumps({"projects": {PROJECT: {"revision": REV, "keys": {T1: 7}}}}),
                     json.dumps({"projects": {PROJECT: {"revision": REV, "keys": {T1: ""}}}}),
                     json.dumps({"projects": {PROJECT: {"revision": REV, "keys": {
                         T1: KEYS[0], T2: KEYS[0], T3: KEYS[2]}}}})):
            with self.subTest(text=text):
                h = Harness(self)
                h.state_file.parent.mkdir(parents=True)
                h.state_file.write_text(text, encoding="utf-8")
                code, line = h.run()
                self.assertEqual((code, line), (2, {"status": "bad_state"}))
                self.assertEqual((h.posts, h.new_keys), ([], 0))
                self.assertEqual(h.state_file.read_text(encoding="utf-8"), text)
                self.assertFalse(h.result_file.exists())

    def test_a_run_of_another_question_keeps_the_keys_of_the_first(self):
        h = Harness(self)
        h.keys = iter(KEYS + ("d" * 32,))
        h.after_post = lambda document: (h.add(h.asked(
            f"q{len(h.posts)}", document["question"], document["request_key"])), (204, ""))[1]
        for name in ("A", "B"):
            h.run("--run", name, "--wait", "1")
        self.assertEqual(len(h.posts), 4)
        h.run("--run", "A", "--wait", "1")
        self.assertEqual((len(h.posts), h.new_keys), (4, 4))
        self.assertEqual(h.saved()["projects"][PROJECT]["keys"], {
            T1: KEYS[0], T2: KEYS[1], question_check.NAMED_RUN.format(run="A"): KEYS[2],
            question_check.NAMED_RUN.format(run="B"): "d" * 32})

    def test_two_runs_at_once_share_the_keys_the_first_one_saved(self):
        h = Harness(self)
        argv = ["--project", PROJECT, "--token-file", str(h.token_file), "--state-file",
                str(h.state_file), "--result-file", str(h.result_file), "--wait", "1"]
        seams = dict(state=h.state, post=h.post, now=h.now, sleep=h.sleep, revision=h.revision)
        h.after_post = lambda document: (h.add(h.asked(
            f"q{len(h.posts)}", document["question"], document["request_key"])), (204, ""))[1]
        workers = []

        def slow_key():
            if not workers:
                other = list(argv)
                other[other.index("--result-file") + 1] = str(h.result_file) + ".other"
                workers.append(threading.Thread(
                    target=lambda: question_check.main(other, new_key=h.new_key, **seams)))
                workers[0].start()
                workers[0].join(0.5)
                h.case.assertTrue(workers[0].is_alive(), "the second run did not wait for the lock")
            return h.new_key()

        with contextlib.redirect_stdout(io.StringIO()):
            question_check.main(argv, new_key=slow_key, **seams)
            workers[0].join(30)
        self.assertEqual(h.new_keys, 3)
        self.assertEqual({document["request_key"] for document in h.documents()}, set(KEYS))

    def test_two_writers_of_one_result_file_never_share_a_temporary(self):
        h = Harness(self)
        first, second = {"writer": "first"}, {"writer": "second"}
        real_dump = json.dump

        def dump(document, stream, **options):
            if document is first:
                manager_check._write_json(h.result_file, second)
            real_dump(document, stream, **options)

        with mock.patch.object(manager_check.json, "dump", dump):
            manager_check._write_json(h.result_file, first)
        self.assertEqual(json.loads(h.result_file.read_text(encoding="utf-8")), first)
        self.assertEqual([path.name for path in h.result_file.parent.iterdir()], [h.result_file.name])
        self.assertEqual(h.result_file.stat().st_mode & 0o777, 0o600)

    def test_no_revision_no_console_no_project_or_no_token_posts_nothing(self):
        cases = [("no_revision", 2), ("not_running", 75), ("not_registered", 75), ("no_token", 75)]
        for status, code in cases:
            with self.subTest(status):
                h = Harness(self, None if status != "not_registered" else [])
                seams = {}
                if status == "no_revision":
                    seams["revision"] = lambda: None
                elif status == "not_running":
                    seams["state"] = lambda url: None
                elif status == "no_token":
                    h.token_file.unlink()
                got = h.run(**seams)
                self.assertEqual((got[0], got[1]["status"]), (code, status))
                self.assertEqual(h.posts, [])

    def test_a_refused_question_keeps_its_key_and_its_reason_stays_local(self):
        h = Harness(self)
        refusals = iter([(409, "the console is stopping LOCAL-ONLY-7f3a")])

        def accept(document):
            refused = next(refusals, None)
            if refused is None:
                h.add(h.asked(f"q{len(h.posts)}", document["question"], document["request_key"]))
            return refused or (204, "")

        h.after_post = accept
        code, line = h.run()
        self.assertEqual((code, line["verdicts"][0]), (75, "refused"))
        self.assertEqual(set(line), {"status", "verdicts", "result_file"})
        self.assertNotIn("LOCAL-ONLY-7f3a", h.stdout)
        self.assertNotIn("stopping", h.stdout)
        self.assertEqual(h.result()["questions"][0]["post"],
                         "refused: 409: the console is stopping LOCAL-ONLY-7f3a")
        self.assertEqual(h.saved()["projects"][PROJECT]["keys"][T1], KEYS[0])
        h.posts.clear()
        h.run()
        self.assertEqual(h.documents(), three_posts()[:1])
        self.assertEqual(h.new_keys, 3)

    def test_the_result_file_keeps_every_answer_section(self):
        h = Harness(self)
        text = project_question.answer_text(
            "Answer: I cannot tell.\nRead: " + READ.format("q1")
            + "\nCould not find out: which host is deployed\n"
            "Question for you: Which export should I run?\n- The free summary\n- The paid export",
            project_question.new_ask("a" * 16, PROJECT, "/srv/p01", "why?", "work", (), Path("/tmp/settings"),
                                     session_id="0b5c8f9e-1d2a-4c3b-9e8f-7a6b5c4d3e2f"))
        h.seed([text, grounded("q2"), grounded("q3")])
        h.run()
        shown = h.result()["questions"][0]["shown"]
        self.assertEqual(shown["unknown_text"], "Could not find out: which host is deployed")
        self.assertEqual(shown["back_text"], "Question for you: Which export should I run?")
        self.assertEqual(shown["back_choices"], ["The free summary", "The paid export"])
        self.assertEqual(shown["production_text"], project_question.NO_PRODUCTION_LINE)
        self.assertIn(shown, [q for t in h.views[-1]["entries"][0]["questions"]["threads"]
                              for q in t["questions"]])

    def test_stdout_holds_no_answer_and_stays_under_the_runner_limit(self):
        h = Harness(self)
        answers = [f"Answer: {c * 5000} 4,200 tokens\nRead: " + READ.format(f"q{n}") + " (spend)"
                   for n, c in enumerate("xyz", 1)]
        h.seed(answers)
        code, line = h.run()
        self.assertEqual(code, 0)
        self.assertLess(len(h.stdout), verify_exec.OUTPUT_LIMIT)
        for needle in [c * 40 for c in "xyz"] + list(TEXTS):
            self.assertNotIn(needle, h.stdout)
        result = h.result()
        for question, c in zip(result["questions"], "xyz"):
            self.assertEqual(question["shown"]["answer"], c * 5000 + " 4,200 tokens")
        self.assertEqual(h.result_file.stat().st_mode & 0o777, 0o600)

    def test_a_named_run_is_the_third_question(self):
        self.assertEqual(question_check.questions("deploy-42")[2],
                         "Why did production run deploy-42 fail?")
        self.assertEqual(question_check.questions(None)[2],
                         "Why did the most recent failed production run fail?")

    def test_the_wrapper_is_executable_in_the_index_and_runs_the_module(self):
        listed = subprocess.run(["git", "ls-files", "-s", WRAPPER], cwd=ROOT,
                                capture_output=True, text=True, check=True).stdout
        self.assertTrue(listed.startswith("100755"), listed)
        last = (ROOT / WRAPPER).read_text(encoding="utf-8").splitlines()[-1]
        self.assertEqual(
            last, 'PYTHONPATH=python exec python3 -m agent_tools.console.question_check "$@"')

    def deep_seed(self, h, answer, read):
        """Ask the deeper question as q1 under its key, answered by `answer` and `read`, over records with transcripts."""
        h.add(h.asked("q1", question_check.DEEP_QUESTION, DEEP_KEY),
              h.answered("q1", "Answer: " + answer + "\nRead: " + READ.format("q1") + " (" + read + ")"))
        h.record_texts["q1"] = DEEP_RECORDS

    def test_deep_posts_the_deeper_question_alone_and_deep(self):
        h = Harness(self)
        code, line = h.run("--deep", "--wait", "1")
        self.assertEqual((code, line["status"]), (75, "waiting"))
        self.assertEqual(h.documents(), [{"project_id": PROJECT, "question": question_check.DEEP_QUESTION,
                                          "request_key": KEYS[0], "deep": True}])
        self.assertEqual(h.saved()["projects"][PROJECT]["keys"], {question_check.DEEP_QUESTION: KEYS[0]})

    def test_without_deep_the_bodies_carry_no_deep(self):
        h = Harness(self)
        h.run("--wait", "1")
        self.assertEqual(h.documents(), three_posts())
        self.assertTrue(all("deep" not in document for document in h.documents()))

    def test_a_deeper_answer_must_cite_the_transcripts_part(self):
        h = Harness(self)
        self.deep_seed(h, "Plan took 1,234,567 tokens", "spend")
        code, line = h.run("--deep")
        self.assertEqual((code, line["status"], line["verdicts"]), (1, "not_met", ["ungrounded"]))

    def test_a_deeper_answer_must_quote_a_transcripts_figure(self):
        h = Harness(self)
        self.deep_seed(h, "Planning used 4,200 tokens", "transcripts")
        code, line = h.run("--deep")
        self.assertEqual((code, line["status"], line["verdicts"]), (1, "not_met", ["ungrounded"]))
        self.assertEqual(question_check.section_figures(DEEP_RECORDS, "transcripts"),
                         frozenset({"1234567", "90"}))
        self.assertEqual(question_check.section_figures(DEEP_RECORDS, "spend"), question_check.spend_figures(RECORDS))
        self.assertEqual(question_check.section_figures('{"spend": {"seconds": 5}}', "spend"), frozenset())

    def test_a_grounded_deeper_answer_waits_for_the_leads_comparison(self):
        for choice, expected in (("agree", (0, "met", True)), ("disagree", (1, "not_met", False))):
            with self.subTest(choice):
                h = Harness(self)
                self.deep_seed(h, "Plan took 1,234,567 tokens", "transcripts")
                code, line = h.run("--deep")
                self.assertEqual((code, line["status"], line["verdicts"]), (75, "waiting", ["grounded"]))
                self.assertIsNone(h.result()["comparison"])
                code, line = h.run("--deep", "--compare", choice)
                self.assertEqual((code, line), (0, {"status": "compared", "agrees": choice == "agree"}))
                code, line = h.run("--deep")
                self.assertEqual((code, line["status"]), expected[:2])
                self.assertIs(h.result()["comparison"]["agrees"], expected[2])
                self.assertEqual(h.posts, [])

    def test_compare_records_only_against_a_grounded_answer_of_this_revision(self):
        h = Harness(self)
        code, line = h.run("--deep", "--compare", "agree")
        self.assertEqual((code, line), (2, {"status": "nothing_to_compare"}))
        self.assertFalse(h.state_file.exists())
        h = Harness(self)
        self.deep_seed(h, "Planning used 4,200 tokens", "transcripts")
        h.run("--deep")
        before = h.saved()
        code, line = h.run("--deep", "--compare", "agree")
        self.assertEqual((code, line), (2, {"status": "nothing_to_compare"}))
        self.assertEqual(h.saved(), before)
        h = Harness(self)
        self.deep_seed(h, "Plan took 1,234,567 tokens", "transcripts")
        h.run("--deep")
        saved = h.saved()
        saved["projects"][PROJECT]["revision"] = "0" * 40
        h.state_file.write_text(json.dumps(saved), encoding="utf-8")
        code, line = h.run("--deep", "--compare", "agree")
        self.assertEqual((code, line), (2, {"status": "nothing_to_compare"}))
        self.assertEqual(h.saved(), saved)
        h = Harness(self)
        code, line = h.run("--compare", "agree")
        self.assertEqual((code, line, h.posts), (2, {"status": "bad_usage"}, []))
        h = Harness(self)
        self.deep_seed(h, "Plan took 1,234,567 tokens", "transcripts")
        h.run("--deep")
        h.run("--deep", "--compare", "agree")
        self.assertEqual(h.saved()["projects"][PROJECT]["comparison"], {
            "question_id": "q1", "request_key": DEEP_KEY, "revision": REV, "agrees": True,
            "at": START.isoformat()})
        self.assertEqual(h.posts, [])
        h.rev = "2" * 40
        code, line = h.run("--deep", "--wait", "1")
        self.assertEqual((code, line["status"]), (75, "waiting"))
        self.assertEqual([d["request_key"] for d in h.documents()], [KEYS[1]])
        self.assertEqual(h.saved()["projects"][PROJECT], {
            "revision": "2" * 40, "keys": {question_check.DEEP_QUESTION: KEYS[1]}})

    def test_a_deep_retry_survives_an_ordinary_check_between(self):
        h = Harness(self)
        h.keys = iter(KEYS + ("d" * 32,))
        h.after_post = lambda document: (h.add(h.asked(
            f"q{len(h.posts)}", document["question"], document["request_key"])), (204, ""))[1]
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with mock.patch.object(manager_check, "_state_dir", return_value=directory):
            h.run("--deep", "--wait", "1", files=False)
            h.rev = "2" * 40
            h.run("--wait", "1", files=False)
            h.rev = REV
            h.run("--deep", "--wait", "1", files=False)
        documents = h.documents()
        self.assertEqual(len(documents), 4)
        self.assertEqual(documents[0]["request_key"], KEYS[0])
        self.assertTrue(all("deep" not in document for document in documents[1:]))
        checks = sorted(path.name for path in (directory / "checks").iterdir() if not path.name.endswith(".lock"))
        self.assertEqual(checks, ["question-check-deep-result.json", "question-check-deep.json",
                                  "question-check-result.json", "question-check.json"])
        deep = json.loads((directory / "checks" / "question-check-deep.json").read_text(encoding="utf-8"))
        self.assertEqual(deep["projects"][PROJECT]["keys"], {question_check.DEEP_QUESTION: KEYS[0]})

    def test_deep_stdout_holds_no_text(self):
        h = Harness(self)
        self.deep_seed(h, "Plan took 1,234,567 tokens", "transcripts")
        for argv in (["--deep"], ["--deep", "--compare", "agree"]):
            code, line = h.run(*argv)
            self.assertIsInstance(line, dict)
            self.assertNotIn(question_check.DEEP_QUESTION, h.stdout)
            self.assertNotIn("1,234,567", h.stdout)

    def test_an_off_loopback_url_is_refused(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            question_check.main(["--project", "x", "--url", "http://example.com"])
        self.assertEqual(raised.exception.code, 2)


STATUS_TEXT_Q = "what's the status of the project? is anything not deployed yet?"
STATUS_REQUIRES = ["live", "as_of", "landing", "waiting", "asks_nothing"]
STATUS_SET = [{"question_id": "4c28e00b2b7b59ab", "project": PROJECT, "asked_at": "2026-12-12T23:17:57+00:00",
               "text": STATUS_TEXT_Q, "requires": STATUS_REQUIRES}]
# The `status` part as the console wrote it for the question (`question_records.status_part`), the figures the answer is judged on.
STATUS_RECORDS = json.dumps({"status": {
    "gathered_at": "2026-12-14T09:15:00+00:00",
    "releases": {"items": [{"tag": "v1.79.0", "name": "Release", "published_at": "2026-12-12T20:00:00Z", "url": "u"}], "omitted": 0},
    "production": {"items": [{"id": "live-version", "state": "ok", "output": "running 1.78.2\n", "at": "2026-12-14T09:15:00+00:00"}],
                   "omitted": 0},
    "building": {"deliveries": {"items": [{"run_id": "wf_a", "issues": {"items": [{"issue": 2784, "stage": "landing"}], "omitted": 0}}],
                                "omitted": 0},
                 "sprints": {"items": [], "omitted": 0}},
    "waiting": {"cards": {"items": [{"reason": "ready", "headline": "Card", "waiting_since": "2026-12-11T08:00:00+00:00",
                                     "waits_on": "you"}], "omitted": 0},
                "held_checks": {"items": [{"issue": 7, "reason": "verify-wait", "question": "q", "waiting_since": "2026-12-10T08:00:00+00:00",
                                           "wait_until": "2026-12-20T09:00:00+00:00"}], "omitted": 0}}}}, indent=1) + "\n"
GOOD_STATUS_ANSWER = ("Answer: As of 14 Dec 2026, 09:15 version 1.78.2 is live. Issue #2784 is landing. "
                      "Checks wait until 20 Dec and a card has waited since 11 Dec.")
PUT_OFF = {"live": "version 1.78.2", "as_of": "As of 14 Dec 2026, 09:15", "landing": "Issue #2784 is landing.",
           "waiting": "Checks wait until 20 Dec and a card has waited since 11 Dec."}


def status_answer(**changes):
    """The shown answer text of the fixture status part with the named pieces replaced (None: left out)."""
    parts = {**PUT_OFF, **changes}
    return "Answer: " + " ".join(text for text in (parts[k] for k in ("as_of", "live", "landing", "waiting")) if text)


class StatusSetTest(unittest.TestCase):
    def run_status(self, answer, back="none", unknown="none", status=STATUS_SET, records=STATUS_RECORDS):
        h = Harness(self)
        h.add(h.asked("q1", STATUS_TEXT_Q, KEYS[0]),
              h.answered("q1", f"{answer}\nCould not find out: {unknown}\nQuestion for you: {back}"))
        h.record_texts["q1"] = records
        code, line = h.run("--set", "status", status_set=lambda: status)
        return h, code, line

    def test_a_status_answer_passes_only_when_it_names_live_as_of_landing_and_waiting_and_asks_nothing(self):
        h, code, line = self.run_status(GOOD_STATUS_ANSWER)
        self.assertEqual((code, line["status"], line["verdicts"]), (0, "met", ["grounded"]))
        judged = h.result()["questions"][0]
        self.assertEqual((judged["required"], judged["missing"]), (STATUS_REQUIRES, []))
        self.assertEqual(judged["shown"]["answer"], GOOD_STATUS_ANSWER.removeprefix("Answer: "))
        self.assertEqual(judged["found"]["landing"], ["#2784"])
        self.assertEqual(sorted(judged["found"]["waiting"]), ["2026-12-11", "2026-12-20"])
        self.assertEqual(h.documents(), [], "the question was already asked under its key")

        newest_tag = status_answer(live="Release v1.79.0 is the newest.")
        for name, answer, missing in (
                ("the live version", status_answer(live="Something is live."), "live"),
                ("as of when", status_answer(as_of=None), "as_of"),
                ("the time only", status_answer(as_of="As of 14 Dec 2026"), "as_of"),
                ("the landing issue", status_answer(landing="Work is landing."), "landing"),
                ("what waits", status_answer(waiting="Some checks wait."), "waiting"),
                ("one of two waiting dates", status_answer(waiting="Checks wait until 20 Dec."), "waiting")):
            with self.subTest(name):
                h, code, line = self.run_status(answer)
                self.assertEqual((code, line["status"], line["verdicts"]), (1, "not_met", ["ungrounded"]))
                judged = h.result()["questions"][0]
                self.assertEqual([m.split(":")[0] for m in judged["missing"]], [missing])
        with self.subTest("the newest release tag is not the live version when production prints another"):
            h, code, line = self.run_status(newest_tag)
            self.assertEqual((code, line["verdicts"]), (1, ["ungrounded"]))
            self.assertEqual([m.split(":")[0] for m in h.result()["questions"][0]["missing"]], ["live"])
        with self.subTest("the newest release tag is the live version when production printed none"):
            silent = json.loads(STATUS_RECORDS)
            silent["status"]["production"] = {"items": [{"id": "live-version", "state": "failed", "reason": "exited 1", "at": "x"}],
                                              "omitted": 0}
            h, code, line = self.run_status(newest_tag, records=json.dumps(silent))
            self.assertEqual((code, line["verdicts"]), (0, ["grounded"]))
        with self.subTest("the commit production's health line prints is the live version, not a number another line prints"):
            sha = "a797fe010a02e4cdd0ebe3ce16ebb76bd225eb81"
            health = json.loads(STATUS_RECORDS)
            health["status"]["production"] = {"items": [{"id": "status", "state": "ok", "at": "x", "output": (
                f"ok https://jarbird.com/health 200, commit {sha}\nok OMLX serves GLM-5.3-Flash\n")}], "omitted": 0}
            for named, code_expected in ((f"Commit {sha[:8]} is live.", 0), (f"Commit {sha} is live.", 0),
                                         (f"Commit {sha[:6]} is live.", 1), ("GLM 5.3 is live.", 1), ("Release v1.79.0 is live.", 1)):
                h, code, line = self.run_status(status_answer(live=named), records=json.dumps(health))
                self.assertEqual(code, code_expected, named)
                if code_expected:
                    self.assertEqual([m.split(":")[0] for m in h.result()["questions"][0]["missing"]], ["live"], named)
        with self.subTest("a date in its ISO form is named"):
            h, code, line = self.run_status(status_answer(
                as_of="As of 2026-12-14 09:15", waiting="Waiting until 2026-12-20 and since December 11th."))
            self.assertEqual((code, line["verdicts"]), (0, ["grounded"]))

        for name, kwargs in (
                ("a question for the owner", {"back": "Should I retry the production read?\n- yes\n- no"}),
                ("a question about a tool", {"back": "Can you arrange a tool so I can read production?"}),
                ("a retry said in the answer", {"answer": status_answer() + " Please retry later."}),
                ("a tool said while it could not find out", {"unknown": "the tool devenv is not installed"})):
            with self.subTest(name):
                h, code, line = self.run_status(kwargs.pop("answer", GOOD_STATUS_ANSWER), **kwargs)
                self.assertEqual((code, line["verdicts"]), (1, ["ungrounded"]))
                self.assertEqual({m.split(":")[0] for m in h.result()["questions"][0]["missing"]}, {"asks_nothing"})

        with self.subTest("a records file with no status part fails whatever the answer says"):
            h, code, line = self.run_status(GOOD_STATUS_ANSWER, records=RECORDS)
            self.assertEqual((code, line["verdicts"]), (1, ["ungrounded"]))

        with self.subTest("the set file lists the Jarbird question first and its kinds are known"):
            committed = question_check.load_status_set()
            first = committed[0]
            self.assertEqual((first["question_id"], first["project"], first["asked_at"][:16]),
                             ("4c28e00b2b7b59ab", "jarbird", "2026-12-12T23:17"))
            for item in committed:
                self.assertTrue(set(item["requires"]) <= set(STATUS_REQUIRES))
                self.assertTrue(item["text"].strip() and item["project"])
            self.assertEqual(len({(i["project"], i["text"]) for i in committed}), len(committed))

        for extra in (["--deep"], ["--run", "r1"]):
            with self.subTest(extra):
                h = Harness(self)
                code, line = h.run("--set", "status", *extra, status_set=lambda: STATUS_SET)
                self.assertEqual((code, line, h.posts), (2, {"status": "bad_usage"}, []))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            question_check.main(["--project", "x", "--set", "other"])
        self.assertEqual(raised.exception.code, 2)

    def test_a_status_set_asks_one_question_at_a_time_and_asks_a_refused_one_again(self):
        """The console admits one running question a person (ADR-console-136): the next is asked once the last has settled (#2784 review)."""
        second = {**STATUS_SET[0], "question_id": "2", "text": "What is waiting on me?", "requires": ["as_of"]}
        h = Harness(self)
        pending, answered, refused, seen = [], set(), [], [0]

        def after_post(document):
            self.assertEqual([q for q in pending if q not in answered], [], "a question is still running")
            if document["question"] == second["text"] and not refused:
                refused.append(document)
                return 409, "a question of yours is still running"
            qid = f"q{len(h.posts)}"
            pending.append(qid)
            h.add(h.asked(qid, document["question"], document["request_key"]))
            return 204, ""

        def view_hook():  # the running question is answered at the first view read after each wait
            if len(h.sleeps) > seen[0] and [q for q in pending if q not in answered]:
                qid = next(q for q in pending if q not in answered)
                seen[0] = len(h.sleeps)
                answered.add(qid)
                h.add(h.answered(qid, "Answer: x\nCould not find out: none\nQuestion for you: none"))

        h.after_post, h.view_hook = after_post, view_hook
        code, line = h.run("--set", "status", status_set=lambda: [STATUS_SET[0], second])
        self.assertEqual([d["question"] for d in h.documents()], [STATUS_TEXT_Q, second["text"], second["text"]])
        self.assertEqual(len(answered), 2)
        self.assertEqual([r["post"] for r in h.result()["questions"]], ["posted", "posted"])
        self.assertNotIn("refused", line["verdicts"])
        self.assertNotIn("pending", line["verdicts"])

        h = Harness(self)
        h.after_post = lambda document: (400, "bad question")
        code, line = h.run("--set", "status", status_set=lambda: [STATUS_SET[0], second])
        self.assertEqual((code, line["verdicts"], len(h.posts)), (75, ["refused", "refused"], 2), "a refusal that cannot clear is asked once")

    def test_a_status_retry_finds_its_keys_and_a_new_revision_replaces_them(self):
        h = Harness(self)
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        h.keys = iter(KEYS + ("d" * 32,))
        with mock.patch.object(manager_check, "_state_dir", return_value=directory):
            code, line = h.run("--set", "status", "--wait", "1", files=False, status_set=lambda: STATUS_SET)
            self.assertEqual((code, line["status"]), (75, "waiting"))
            h.run("--set", "status", "--wait", "1", files=False, status_set=lambda: STATUS_SET)
            self.assertEqual([d["request_key"] for d in h.documents()], [KEYS[0], KEYS[0]])
            h.rev = "2" * 40
            h.run("--set", "status", "--wait", "1", files=False, status_set=lambda: STATUS_SET)
        self.assertEqual([d["request_key"] for d in h.documents()], [KEYS[0], KEYS[0], KEYS[1]])
        self.assertEqual(h.documents()[0], {"project_id": PROJECT, "question": STATUS_TEXT_Q, "request_key": KEYS[0]})
        state = json.loads((directory / "checks" / "question-check-status.json").read_text(encoding="utf-8"))
        self.assertEqual(state["projects"][PROJECT], {"revision": "2" * 40, "keys": {STATUS_TEXT_Q: KEYS[1]}})
        result = json.loads((directory / "checks" / "question-check-status-result.json").read_text(encoding="utf-8"))
        self.assertEqual((result["revision"], result["status"]), ("2" * 40, "waiting"))
        self.assertEqual(sorted(path.name for path in (directory / "checks").iterdir() if not path.name.endswith(".lock")),
                         ["question-check-status-result.json", "question-check-status.json"])


if __name__ == "__main__":
    unittest.main()
