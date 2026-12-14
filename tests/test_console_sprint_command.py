"""The `sprint` command: a manager sends a brief and reads its sprint's status (#887).

Run: just agent-workflow-tests
"""
import ast
import json
import os
import re
import socket
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from unittest import mock

from agent_tools.console import manager, prompt_card, service, sprint, sprints
from agent_tools.delivery import look_marker

from . import console_test_support as support
from .test_console_answer import view_of
from .test_console_briefs import APPROVE, JSON, PARTS, REPLY
from .test_console_questions import Q0, Q1, ROUND_ANSWER
from .test_console_reports import CHECKED, CLOSING, REPORT
from .test_console_sprints import CLAIM, HEADS_UP, SID, asked, question_state
from .test_console_writes import Case
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

REPO_ROOT = Path(__file__).resolve().parents[1]
CONTRACT = REPO_ROOT / "python/agent_tools/console/manager-contract.md"
FAULT = {"issue": 12, "observed": "saving the settings form drops the billing address",
         "when": "12:10 UTC today",
         "proven": "a saved form read back from the production database"}


def no_steps_lines(round_id, questions):
    """The stderr `sprint ask` prints for the questions of a round with none of the card parts written."""
    return "".join(
        f'sprint: warning: question {n} "{q["question"]}" has no steps; send it again with steps, what, '
        f'why_you and "replaces": {{"round": {round_id}, "index": {n - 1}}}\n'
        for n, q in enumerate(questions, 1) if "steps" not in q)


def run_sprint(*args, stdin=None, env=None):
    inherited = {k: v for k, v in os.environ.items()
                 if k not in (manager.ID_ENV, manager.SECRET_ENV)}
    return subprocess.run(
        [sys.executable, "-m", "agent_tools.console.sprint", *map(str, args)],
        env={**inherited, "PYTHONPATH": str(REPO_ROOT / "python"), **(env or {})},
        input=stdin, capture_output=True, text=True, timeout=30)


class SprintCommandTest(Case):
    def open(self):
        support.write_registry(self.registry, support.entries(2))
        return self.start()

    def goal(self, svc):
        return svc.state_goal("owner/p01", "make the importer resumable")

    def files(self, sid, parts):
        brief_path = self.store.parent / f"brief-{sid}.json"
        brief_path.write_text(json.dumps(parts))
        return self.store.parent / "sprint-secrets" / sid, brief_path

    def port(self, svc):
        return str(svc.address[1])

    def sent(self, svc, sid, parts=PARTS):
        secret, brief = self.files(sid, parts)
        got = run_sprint("brief", "--sprint", sid, "--secret-file", secret,
                         "--brief-file", brief, "--port", self.port(svc))
        self.assertEqual((got.returncode, got.stderr), (0, ""))
        return got

    def status(self, svc, sid):
        return run_sprint("status", "--sprint", sid, "--port", self.port(svc))

    def page(self, svc, path, body):
        return support.post_page(svc.address, path, self.own(svc, **JSON),
                                 json.dumps(body).encode())

    def test_a_brief_sent_with_the_secret_is_one_counted_inbox_item(self):
        svc = self.open()
        sid = self.goal(svc)
        got = self.sent(svc, sid)
        self.assertEqual(got.stdout, "sprint: brief version 1 sent\n")
        current = view_of(svc)
        self.assertEqual(current["statement"]["inbox_items"], 1)
        self.assertEqual(current["statement"]["headline"], "1 card needs you")
        self.assertEqual([i["key"] for i in current["inbox"]["open"]], ["brief/" + sid])
        self.assertEqual(current["inbox"]["open"][0]["brief"], PARTS)

    def test_approving_answers_approved(self):
        svc = self.open()
        sid = self.goal(svc)
        self.sent(svc, sid)
        before = self.status(svc, sid)
        self.assertEqual(json.loads(before.stdout)["decision"], "none")
        got = self.page(svc, APPROVE, {"project_id": "owner/p01", "sprint_id": sid, "version": 1})
        self.assertEqual(got[0], 204)
        after = self.status(svc, sid)
        self.assertEqual(after.returncode, 0)
        self.assertEqual(json.loads(after.stdout), {
            "decision": "approved", "reply": None, "sprint_id": sid, "version": 1})
        self.assertEqual(len(after.stdout.splitlines()), 1)

    def test_a_reply_is_returned_in_the_owners_exact_words(self):
        svc = self.open()
        sid = self.goal(svc)
        self.sent(svc, sid)
        words = "Drop slice 2.\nKeep the rest. "
        got = self.page(svc, REPLY, {"project_id": "owner/p01", "sprint_id": sid,
                                     "version": 1, "reply": words})
        self.assertEqual(got[0], 204)
        after = self.status(svc, sid)
        self.assertEqual(after.returncode, 0)
        parsed = json.loads(after.stdout)
        self.assertEqual((parsed["decision"], parsed["reply"]), ("changes", words))

    def test_status_of_a_withdrawn_sprint(self):
        svc = self.open()
        sid = self.goal(svc)
        svc.withdraw_goal("owner/p01", sid)
        got = self.status(svc, sid)
        self.assertEqual(got.returncode, 0)
        self.assertEqual(json.loads(got.stdout)["decision"], "withdrawn")

    def test_refusals_exit_1_with_the_console_reason(self):
        svc = self.open()
        sid = self.goal(svc)
        real = (self.store.parent / "sprint-secrets" / sid).read_text().strip()
        wrong = self.store.parent / "wrong-secret"
        wrong.write_text("A" * 43 + "\n")
        secret, brief = self.files(sid, PARTS)
        _, no_risks = self.files(sid, {k: v for k, v in PARTS.items() if k != "risks"})
        port = self.port(svc)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            dead = str(probe.getsockname()[1])
        cases = [
            (("brief", "--sprint", sid, "--secret-file", wrong, "--brief-file", brief,
              "--port", port), "sprint: refused 403: secret refused\n"),
            (("brief", "--sprint", sid, "--secret-file", secret, "--brief-file", no_risks,
              "--port", port), "sprint: refused 409: the brief has no risks\n"),
            (("status", "--sprint", "e" * 16, "--port", port),
             "sprint: refused 404: this sprint is not known\n"),
        ]
        for args, text in cases:
            with self.subTest(args=args):
                got = self.assert_unchanged(svc, lambda: run_sprint(*args))
                self.assertEqual((got.returncode, got.stdout, got.stderr), (1, "", text))
                self.assertNotIn(real, got.stdout + got.stderr)
        got = self.assert_unchanged(svc, lambda: run_sprint(
            "brief", "--sprint", sid, "--secret-file", secret, "--brief-file", brief,
            "--port", dead))
        self.assertEqual((got.returncode, got.stdout), (1, ""))
        self.assertTrue(got.stderr.startswith("sprint: console unreachable on 127.0.0.1:"))
        self.assertNotIn(real, got.stderr)

    def test_bad_input_exits_2_and_sends_nothing(self):
        svc = self.open()
        sid = self.goal(svc)
        secret, brief = self.files(sid, PARTS)
        port = self.port(svc)
        junk = self.store.parent / "junk.json"
        junk.write_text("not json")
        array = self.store.parent / "array.json"
        array.write_text("[1]")
        missing = self.store.parent / "no-such-secret"
        cases = [
            (("brief", "--sprint", sid, "--secret-file", missing, "--brief-file", brief,
              "--port", port), "sprint: cannot read "),
            (("brief", "--sprint", sid, "--secret-file", secret, "--brief-file", junk,
              "--port", port), "sprint: cannot read "),
            (("brief", "--sprint", sid, "--secret-file", secret, "--brief-file", array,
              "--port", port), "sprint: cannot read "),
            (("status", "--sprint", "xyz", "--port", port), "usage:"),
        ]
        for args, start in cases:
            with self.subTest(args=args):
                got = self.assert_unchanged(svc, lambda: run_sprint(*args))
                self.assertEqual((got.returncode, got.stdout), (2, ""))
                self.assertTrue(got.stderr.startswith(start), got.stderr)

    def test_the_brief_may_come_from_stdin(self):
        svc = self.open()
        sid = self.goal(svc)
        secret = self.store.parent / "sprint-secrets" / sid
        got = run_sprint("brief", "--sprint", sid, "--secret-file", secret, "--brief-file", "-",
                         "--port", self.port(svc), stdin=json.dumps(PARTS))
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (0, "sprint: brief version 1 sent\n", ""))

    def test_the_sprint_and_secret_may_come_from_the_environment(self):
        svc = self.open()
        sid = self.goal(svc)
        secret, brief = self.files(sid, PARTS)
        text = secret.read_text()
        env = {manager.ID_ENV: sid, manager.SECRET_ENV: text}
        port = self.port(svc)
        got = run_sprint("brief", "--brief-file", brief, "--port", port, env=env)
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (0, "sprint: brief version 1 sent\n", ""))
        after = run_sprint("status", "--port", port, env=env)
        self.assertEqual(after.returncode, 0)
        parsed = json.loads(after.stdout)
        self.assertEqual((parsed["decision"], parsed["version"]), ("none", 1))
        for output in (got.stdout + got.stderr, after.stdout + after.stderr):
            self.assertNotIn(text.strip(), output)

    def test_a_missing_id_or_secret_exits_2_and_sends_nothing(self):
        svc = self.open()
        sid = self.goal(svc)
        secret, brief = self.files(sid, PARTS)
        text = secret.read_text()
        port = self.port(svc)
        no_id = "sprint: no sprint id: pass --sprint or set CONSOLE_SPRINT_ID\n"
        cases = [
            (("brief", "--brief-file", brief, "--port", port), {}, no_id),
            (("brief", "--brief-file", brief, "--port", port), {manager.ID_ENV: sid},
             "sprint: no secret: pass --secret-file or set CONSOLE_SPRINT_SECRET\n"),
            (("brief", "--brief-file", brief, "--port", port),
             {manager.ID_ENV: "XYZ", manager.SECRET_ENV: text},
             "sprint: CONSOLE_SPRINT_ID is not a sprint id (16 lowercase hex characters)\n"),
            (("status", "--port", port), {}, no_id),
        ]
        for args, env, line in cases:
            with self.subTest(args=args, env=sorted(env)):
                got = self.assert_unchanged(svc, lambda: run_sprint(*args, env=env))
                self.assertEqual((got.returncode, got.stdout, got.stderr), (2, "", line))
                self.assertNotIn(text.strip(), got.stderr)

    def test_flags_win_over_the_environment(self):
        svc = self.open()
        sid = self.goal(svc)
        secret, brief = self.files(sid, PARTS)
        env = {manager.ID_ENV: "b" * 16, manager.SECRET_ENV: "not the secret"}
        got = run_sprint("brief", "--sprint", sid, "--secret-file", secret,
                         "--brief-file", brief, "--port", self.port(svc), env=env)
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (0, "sprint: brief version 1 sent\n", ""))
        after = run_sprint("status", "--sprint", sid, "--port", self.port(svc), env=env)
        self.assertEqual(json.loads(after.stdout)["sprint_id"], sid)

    def messaged(self, svc, sid, text="leave the importer's schema alone"):
        """The id of one owner message, and the sprint's secret file."""
        secret, _ = self.files(sid, PARTS)
        return svc.send_message("owner/p01", sid, text), secret

    def test_inbox_prints_the_unread_messages_once(self):
        svc = self.open()
        sid = self.goal(svc)
        message, secret = self.messaged(svc, sid)
        args = ("inbox", "--sprint", sid, "--secret-file", secret, "--port", self.port(svc))
        first = run_sprint(*args)
        self.assertEqual((first.returncode, first.stderr), (0, ""))
        line, count = first.stdout.splitlines()
        self.assertEqual(count, "sprint: 1 messages, end of inbox")
        parsed = json.loads(line)
        self.assertIsInstance(parsed["messages"][0].pop("at"), str)
        self.assertEqual(parsed, {"messages": [{
            "id": message, "kind": "text", "text": "leave the importer's schema alone",
            "version": None}]})
        second = run_sprint(*args)
        self.assertEqual((second.returncode, second.stderr), (0, ""))
        self.assertEqual(second.stdout.splitlines(), ['{"messages":[]}', "sprint: 0 messages, end of inbox"])

    def test_inbox_cut_by_a_closed_pipe_confirms_nothing(self):
        svc = self.open()
        sid = self.goal(svc)
        message, secret = self.messaged(svc, sid)
        args = ("inbox", "--sprint", sid, "--secret-file", secret, "--port", self.port(svc))
        reads = lambda: [row for row in support.log_rows(self.store) if row[2] == "sprint.read"]
        read_end, write_end = os.pipe()
        os.close(read_end)
        try:
            cut = subprocess.run(
                [sys.executable, "-m", "agent_tools.console.sprint", *args],
                env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "python")},
                stdout=write_end, stderr=subprocess.PIPE, text=True, timeout=30)
        finally:
            os.close(write_end)
        self.assertEqual((cut.returncode, cut.stderr),
                         (1, "sprint: inbox output was cut; nothing confirmed\n"))
        self.assertEqual(reads(), [])
        again = run_sprint(*args)
        self.assertEqual((again.returncode, again.stderr), (0, ""))
        line, count = again.stdout.splitlines()
        self.assertEqual([(m["id"], m["repeat"]) for m in json.loads(line)["messages"]], [(message, 1)])
        self.assertEqual(count, "sprint: 1 messages, end of inbox")
        (read,) = reads()
        self.assertEqual(json.loads(read[4]),
                         {"sprint_id": sid, "through": message, "covers": [message]})
        done = run_sprint(*args)
        self.assertEqual((done.returncode, done.stdout.splitlines()),
                         (0, ['{"messages":[]}', "sprint: 0 messages, end of inbox"]))
        self.assertEqual(len(reads()), 1)

    def test_inbox_prints_an_approval_a_change_request_and_a_text_each_once_in_order(self):
        svc = self.open()
        sid = self.goal(svc)
        secret, _ = self.files(sid, PARTS)
        token = secret.read_text().strip()
        first = svc.send_message("owner/p01", sid, "start with the reader")
        svc.send_brief(sid, token, PARTS)
        svc.reply_brief("owner/p01", sid, 1, "smaller slices")
        svc.send_brief(sid, token, PARTS)
        svc.approve_brief("owner/p01", sid, 2)
        last = svc.send_message("owner/p01", sid, "and keep the tests")
        args = ("inbox", "--sprint", sid, "--secret-file", secret, "--port", self.port(svc))
        got = run_sprint(*args)
        self.assertEqual((got.returncode, got.stderr), (0, ""))
        line, count = got.stdout.splitlines()
        self.assertEqual(count, "sprint: 4 messages, end of inbox")
        messages = json.loads(line)["messages"]
        ids = [row[0] for row in support.log_rows(self.store)
               if row[2] in ("sprint.messaged", "brief.replied", "brief.approved")]
        self.assertEqual([m["id"] for m in messages], ids)
        self.assertEqual((ids[0], ids[-1]), (first, last))
        self.assertEqual(
            [(m["kind"], m["version"], m["text"]) for m in messages],
            [("text", None, "start with the reader"), ("changes", 1, "smaller slices"),
             ("approved", 2, None), ("text", None, "and keep the tests")])
        again = run_sprint(*args)
        line, count = again.stdout.splitlines()
        self.assertEqual((again.returncode, json.loads(line), count),
                         (0, {"messages": []}, "sprint: 0 messages, end of inbox"))

    def test_reply_records_under_its_message_and_without_the_secret_nothing(self):
        svc = self.open()
        sid = self.goal(svc)
        message, secret = self.messaged(svc, sid)
        port = self.port(svc)
        got = run_sprint("reply", "--sprint", sid, "--secret-file", secret,
                         "--message", str(message), "--reply-file", "-", "--port", port,
                         stdin="kept the schema; moved the change to the reader\n")
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (0, f"sprint: reply to message {message} sent\n", ""))
        folded = svc._sprints[sid].messages[0]
        self.assertEqual(folded.reply, "kept the schema; moved the change to the reader")
        wrong = self.store.parent / "wrong-secret"
        wrong.write_text("A" * 43 + "\n")
        before = len(support.log_rows(self.store))
        refused = self.assert_unchanged(svc, lambda: run_sprint(
            "reply", "--sprint", sid, "--secret-file", wrong, "--message", str(message),
            "--reply-file", "-", "--port", port, stdin="x"))
        self.assertEqual((refused.returncode, refused.stdout, refused.stderr),
                         (1, "", "sprint: refused 403: secret refused\n"))
        self.assertEqual(len(support.log_rows(self.store)), before)
        none = self.assert_unchanged(svc, lambda: run_sprint(
            "reply", "--sprint", sid, "--message", str(message), "--reply-file", "-",
            "--port", port, stdin="x"))
        self.assertEqual((none.returncode, none.stdout), (2, ""))
        self.assertIn("sprint: no secret", none.stderr)

    def test_inbox_and_reply_take_the_identity_from_the_environment(self):
        svc = self.open()
        sid = self.goal(svc)
        message, secret = self.messaged(svc, sid)
        env = {manager.ID_ENV: sid, manager.SECRET_ENV: secret.read_text()}
        port = self.port(svc)
        got = run_sprint("inbox", "--port", port, env=env)
        self.assertEqual((got.returncode, got.stderr), (0, ""))
        line, count = got.stdout.splitlines()
        self.assertEqual([m["id"] for m in json.loads(line)["messages"]], [message])
        self.assertEqual(count, "sprint: 1 messages, end of inbox")
        got = run_sprint("reply", "--message", str(message), "--reply-file", "-",
                         "--port", port, env=env, stdin="done")
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (0, f"sprint: reply to message {message} sent\n", ""))

    def test_reply_refuses_a_bad_message_id_and_an_unreadable_file(self):
        svc = self.open()
        sid = self.goal(svc)
        message, secret = self.messaged(svc, sid)
        port = self.port(svc)
        common = ("--sprint", sid, "--secret-file", secret, "--port", port)
        cases = [
            (("reply", *common, "--message", "0", "--reply-file", "-"), "usage:"),
            (("reply", *common, "--message", "x", "--reply-file", "-"), "usage:"),
            (("reply", *common, "--message", str(message), "--reply-file", "/nonexistent"),
             "sprint: cannot read /nonexistent: "),
        ]
        for args, start in cases:
            with self.subTest(args=args):
                got = self.assert_unchanged(svc, lambda: run_sprint(*args, stdin="x"))
                self.assertEqual((got.returncode, got.stdout), (2, ""))
                self.assertTrue(got.stderr.startswith(start), got.stderr)

    def reports(self, svc, sid, report):
        """An approved sprint, its secret file and a report file holding `report`."""
        secret, _ = self.files(sid, PARTS)
        svc.send_brief(sid, secret.read_text().strip(), PARTS)
        svc.approve_brief("owner/p01", sid, 1)
        path = self.store.parent / f"report-{sid}.json"
        path.write_text(json.dumps(report))
        return secret, path

    def test_a_report_sent_with_the_secret_is_stored(self):
        svc = self.open()
        sid = self.goal(svc)
        secret, path = self.reports(svc, sid, REPORT)
        port = self.port(svc)
        got = run_sprint("report", "--sprint", sid, "--secret-file", secret,
                         "--report-file", path, "--port", port)
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (0, "sprint: report sent\n", ""))
        self.assertEqual(support.log_rows(self.store)[-1][2], "sprint.reported")
        before = len(support.log_rows(self.store))
        got = run_sprint("report", "--sprint", sid, "--secret-file", secret,
                         "--report-file", "-", "--port", port, stdin=json.dumps(REPORT))
        self.assertEqual((got.returncode, got.stderr), (0, ""))  # the same report again is a repeat (ADR-console-122)
        self.assertRegex(got.stdout, r"^sprint: the console already had this report, stored at \S+\n$")
        self.assertEqual(len(support.log_rows(self.store)), before)

    def test_a_refused_report_exits_1_with_the_console_reason(self):
        svc = self.open()
        sid = self.goal(svc)
        secret, path = self.reports(svc, sid, REPORT)
        wrong = self.store.parent / "wrong-secret"
        wrong.write_text("A" * 43 + "\n")
        no_next = self.store.parent / "no-next.json"
        no_next.write_text(json.dumps({k: v for k, v in REPORT.items() if k != "next"}))
        port = self.port(svc)
        cases = [
            (wrong, path, "sprint: refused 403: secret refused\n"),
            (secret, no_next, "sprint: refused 409: the report has no valid next\n"),
        ]
        for secret_file, report_file, text in cases:
            with self.subTest(text=text):
                got = self.assert_unchanged(svc, lambda: run_sprint(
                    "report", "--sprint", sid, "--secret-file", secret_file,
                    "--report-file", report_file, "--port", port))
                self.assertEqual((got.returncode, got.stdout, got.stderr), (1, "", text))
        array = self.store.parent / "array.json"
        array.write_text("[]")
        got = self.assert_unchanged(svc, lambda: run_sprint(
            "report", "--sprint", sid, "--secret-file", secret, "--report-file", array,
            "--port", port))
        self.assertEqual((got.returncode, got.stdout), (2, ""))
        self.assertTrue(got.stderr.startswith("sprint: cannot read "), got.stderr)
        self.assertTrue(got.stderr.endswith("the report is not a JSON object\n"), got.stderr)

    def asking(self, svc, sid, round_=None):
        """An approved sprint, its secret file and a round file holding `round_`."""
        self.sent(svc, sid)
        got = self.page(svc, APPROVE, {"project_id": "owner/p01", "sprint_id": sid, "version": 1})
        self.assertEqual(got[0], 204)
        path = self.store.parent / f"round-{sid}.json"
        path.write_text(json.dumps(round_ if round_ is not None else {"questions": [Q0, Q1]}))
        return self.store.parent / "sprint-secrets" / sid, path

    def asked_rows(self):
        return [row for row in support.log_rows(self.store) if row[2] == "questions.asked"]

    def sent_round(self, svc, sid, round_=None):
        """A sent round: its secret file and its round id."""
        secret, path = self.asking(svc, sid, round_)
        got = run_sprint("ask", "--sprint", sid, "--secret-file", secret, "--round-file", path,
                         "--port", self.port(svc))
        r = self.asked_rows()[-1][0]
        questions = (round_ if round_ is not None else {"questions": [Q0, Q1]})["questions"]
        self.assertEqual((got.returncode, got.stderr), (0, no_steps_lines(r, questions)))
        return secret, r

    def withdraw(self, svc, sid, secret, *args):
        return run_sprint("withdraw-question", "--sprint", sid, "--secret-file", secret, *args,
                          "--port", self.port(svc))

    def test_withdraw_question_takes_one_open_question_back(self):
        svc = self.open()
        sid = self.goal(svc)
        secret, r = self.sent_round(svc, sid)
        before = support.log_rows(self.store)
        got = self.withdraw(svc, sid, secret, "--round", r, "--index", "0")
        after = support.log_rows(self.store)
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (0, f"sprint: round {r} question 0 withdrawn\n", ""))
        self.assertEqual(after[:len(before)], before)
        self.assertEqual(len(after), len(before) + 1)
        self.assertEqual(after[-1][2], "question.withdrawn")
        self.assertEqual([i["key"] for i in view_of(svc)["inbox"]["open"]],
                         [f"question/{sid}/{r}/1"])

    def test_withdraw_question_refusals_exit_1_and_bad_arguments_exit_2(self):
        svc = self.open()
        sid = self.goal(svc)
        secret, r = self.sent_round(svc, sid)
        self.assertEqual(self.withdraw(svc, sid, secret, "--round", r, "--index", "0").returncode, 0)
        got = self.assert_unchanged(svc, lambda: self.withdraw(
            svc, sid, secret, "--round", r, "--index", "0"))
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (1, "", "sprint: refused 409: this question is already withdrawn\n"))
        wrong = self.store.parent / "wrong-secret"
        wrong.write_text("A" * 43 + "\n")
        got = self.assert_unchanged(svc, lambda: self.withdraw(
            svc, sid, wrong, "--round", r, "--index", "1"))
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (1, "", "sprint: refused 403: secret refused\n"))
        for args in (("--round", r, "--index", "-1"), ("--round", r, "--index", "x"),
                     ("--round", "0", "--index", "0"), ("--index", "0")):
            with self.subTest(args=args):
                got = self.assert_unchanged(svc, lambda: self.withdraw(svc, sid, secret, *args))
                self.assertEqual((got.returncode, got.stdout), (2, ""))

    def secret_file(self, sid):
        return self.store.parent / "sprint-secrets" / sid

    def notice(self, svc, sid, notice):
        return run_sprint("notice", "--sprint", sid, "--secret-file", self.secret_file(sid),
                          "--notice-file", "-", "--port", self.port(svc),
                          stdin=json.dumps(notice))

    def notices(self, svc, sid):
        return run_sprint("notices", "--sprint", sid, "--secret-file", self.secret_file(sid),
                          "--port", self.port(svc))

    def withdraw_notice(self, svc, sid, *args):
        return run_sprint("withdraw-notice", "--sprint", sid,
                          "--secret-file", self.secret_file(sid), *args, "--port", self.port(svc))

    def notice_rows(self):
        return [row for row in support.log_rows(self.store) if row[2] == "notice.posted"]

    def live_fault(self, svc, sid, fault):
        return run_sprint("live-fault", "--sprint", sid, "--secret-file", self.secret_file(sid),
                          "--fault-file", "-", "--port", self.port(svc), stdin=json.dumps(fault))

    def fault_rows(self):
        return [row for row in support.log_rows(self.store) if row[2] == "fault.declared"]

    def reported_sprint(self, svc, goal="make the importer resumable", report=REPORT):
        sid = svc.state_goal("owner/p01", goal)
        secret = self.secret_file(sid).read_text().strip()
        svc.send_brief(sid, secret, PARTS)
        svc.approve_brief("owner/p01", sid, 1)
        svc.send_report(sid, secret, report)
        return sid

    def test_live_fault_declares_an_issue_of_the_latest_report_and_prints_its_id(self):
        svc = self.open()
        sid = self.reported_sprint(svc)
        got = self.live_fault(svc, sid, FAULT)
        rows = self.fault_rows()
        self.assertEqual(len(rows), 1)
        seq, at = rows[0][0], rows[0][1]
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (0, f"sprint: live fault {seq} declared\n", ""))
        self.assertEqual(json.loads(rows[0][4]), {
            "sprint_id": sid, "goal": "make the importer resumable", "fault": FAULT})
        secret = self.secret_file(sid).read_text().strip()
        self.assertEqual(svc.recap(sid, secret)["live_faults"], [{"id": seq, **FAULT, "at": at}])

    def test_live_fault_refuses_missing_evidence_and_an_issue_outside_the_sprint(self):
        svc = self.open()
        sid = self.reported_sprint(svc)
        unreported = svc.state_goal("owner/p01", "make the exporter resumable")
        secret_b = self.secret_file(unreported).read_text().strip()
        svc.send_brief(unreported, secret_b, PARTS)
        svc.approve_brief("owner/p01", unreported, 1)
        latest = self.reported_sprint(svc, "make the reader resumable")
        svc.send_report(latest, self.secret_file(latest).read_text().strip(), {
            **REPORT, "issues": [{"issue": 13, "stage": "landed"}], "inbox": []})
        ours = "the live fault's issue is not an issue of this sprint's latest report"
        cases = [
            (sid, {k: v for k, v in FAULT.items() if k != "observed"},
             "the live fault has no valid observed"),
            (sid, {k: v for k, v in FAULT.items() if k != "when"},
             "the live fault has no valid when"),
            (sid, {k: v for k, v in FAULT.items() if k != "proven"},
             "the live fault has no valid proven"),
            (sid, {**FAULT, "proven": "  "}, "the live fault has no valid proven"),
            (sid, {**FAULT, "observed": "\u200b\u200b", "when": "\u200b", "proven": "\u200b \u200b"},
             "the live fault has no valid observed"),
            (sid, {**FAULT, "when": "\u200b"}, "the live fault has no valid when"),
            (sid, {**FAULT, "proven": "\u200b"}, "the live fault has no valid proven"),
            (sid, {**FAULT, "observed": "\u3164", "when": "\u115f\u1160", "proven": "\u2800"},
             "the live fault has no valid observed"),
            (sid, {**FAULT, "when": "\u034f\ufe0f"}, "the live fault has no valid when"),
            (sid, {**FAULT, "proven": "\u2800"}, "the live fault has no valid proven"),
            (sid, {**FAULT, "observed": "saved form \ud800 dropped"},
             "the live fault has no valid observed"),
            (sid, {**FAULT, "issue": 99}, ours),
            (unreported, FAULT, ours),
            (latest, FAULT, ours),
        ]
        for target, value, reason in cases:
            with self.subTest(reason=reason, value=value):
                got = self.assert_unchanged(svc, lambda: self.live_fault(svc, target, value))
                self.assertEqual((got.returncode, got.stdout, got.stderr),
                                 (1, "", "sprint: refused 409: " + reason + "\n"))
        wrong = self.store.parent / "wrong-secret"
        wrong.write_text("A" * 43 + "\n")
        got = self.assert_unchanged(svc, lambda: run_sprint(
            "live-fault", "--sprint", sid, "--secret-file", wrong, "--fault-file", "-",
            "--port", self.port(svc), stdin=json.dumps(FAULT)))
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (1, "", "sprint: refused 403: secret refused\n"))
        self.assertEqual(self.live_fault(svc, sid, FAULT).returncode, 0)
        got = self.assert_unchanged(svc, lambda: self.live_fault(svc, sid, FAULT))
        self.assertEqual((got.returncode, got.stdout, got.stderr), (
            1, "", "sprint: refused 409: this issue is already declared a live fault\n"))
        got = self.assert_unchanged(svc, lambda: self.live_fault(svc, sid, []))
        self.assertEqual((got.returncode, got.stdout), (2, ""))
        self.assertTrue(got.stderr.startswith(
            "sprint: cannot read -: the live fault is not a JSON object"), got.stderr)
        got = self.assert_unchanged(svc, lambda: run_sprint(
            "live-fault", "--sprint", sid, "--fault-file", "-", "--port", self.port(svc),
            stdin=json.dumps(FAULT)))
        self.assertEqual((got.returncode, got.stdout, got.stderr), (2, "", (
            "sprint: no secret: pass --secret-file or set CONSOLE_SPRINT_SECRET\n")))

    def test_live_fault_exits_two_for_a_fault_file_nested_too_deeply(self):
        svc = self.open()
        sid = self.reported_sprint(svc)
        deep = "[" * 100000 + "]" * 100000
        got = self.assert_unchanged(svc, lambda: run_sprint(
            "live-fault", "--sprint", sid, "--secret-file", self.secret_file(sid),
            "--fault-file", "-", "--port", self.port(svc), stdin=deep))
        self.assertEqual((got.returncode, got.stdout), (2, ""))
        self.assertEqual(got.stderr, "sprint: cannot read -: the live fault is nested too deeply\n")

    def test_notice_posts_and_another_sprint_of_the_project_lists_it(self):
        svc = self.open()
        a = self.goal(svc)
        b = svc.state_goal("owner/p01", "make the exporter resumable")
        hand_off = {"kind": "hand-off", "text": "the exporter needs the new flag", "to": b}
        for notice in (CLAIM, HEADS_UP, hand_off):
            with self.subTest(kind=notice["kind"]):
                got = self.notice(svc, a, notice)
                seq = self.notice_rows()[-1][0]
                self.assertEqual((got.returncode, got.stdout, got.stderr),
                                 (0, f"sprint: notice {seq} posted\n", ""))
        got = self.notices(svc, b)
        self.assertEqual((got.returncode, got.stderr, got.stdout.count("\n")), (0, "", 1))
        listed = json.loads(got.stdout)["notices"]
        self.assertEqual([(n["kind"], n["text"]) for n in listed], [
            ("claim", "the page fold"), ("heads-up", HEADS_UP["text"]),
            ("hand-off", hand_off["text"])])
        for n in listed:
            self.assertEqual((n["sprint_id"], n["title"]), (a, "make the importer resumable"))

    AGE = r"(just now|\d+ min ago)"
    CLAIM_LINE = (r'- claim from "make the importer resumable", ' + AGE +
                  r': the page fold \(what: python/agent_tools/console/page\.html; '
                  r'until: the board fold lands\)')

    def inbox(self, svc, sid):
        return run_sprint("inbox", "--sprint", sid, "--secret-file", self.secret_file(sid),
                          "--port", self.port(svc))

    def status_with_secret(self, svc, sid):
        return run_sprint("status", "--sprint", sid, "--secret-file", self.secret_file(sid),
                          "--port", self.port(svc))

    def test_inbox_and_status_print_another_sprints_open_claim(self):
        svc = self.open()
        a = self.goal(svc)
        b = svc.state_goal("owner/p01", "make the exporter resumable")
        self.assertEqual(self.notice(svc, a, CLAIM).returncode, 0)
        env = {manager.ID_ENV: b, manager.SECRET_ENV: self.secret_file(b).read_text()}
        runs = {"inbox": self.inbox(svc, b), "status": self.status_with_secret(svc, b),
                "status env": run_sprint("status", "--port", self.port(svc), env=env)}
        for name, got in runs.items():
            with self.subTest(name):
                self.assertEqual((got.returncode, got.stderr), (0, ""))
                lines = got.stdout.splitlines()
                self.assertEqual(len(lines), 4 if name == "inbox" else 3)
                self.assertEqual(lines[1], sprints.NOTICE_BLOCK_HEAD)
                self.assertRegex(lines[2], self.CLAIM_LINE)
                if name == "inbox":
                    self.assertEqual(json.loads(lines[0]), {"messages": []})
                    self.assertEqual(lines[3], "sprint: 0 messages, end of inbox")
                else:
                    self.assertEqual(json.loads(lines[0])["decision"], "none")

    def test_every_open_sprints_inbox_lists_the_owners_notice_until_it_is_withdrawn(self):
        svc = self.open()
        a = self.goal(svc)
        b = svc.state_goal("owner/p01", "make the exporter resumable")
        n = svc.post_owner_notice("owner/p01", "routes are frozen until Friday")
        for sid in (a, b):
            with self.subTest(sid=sid, phase="open"):
                got = self.inbox(svc, sid)
                self.assertEqual((got.returncode, got.stderr), (0, ""))
                lines = got.stdout.splitlines()
                self.assertEqual(len(lines), 4)
                self.assertEqual(lines[1], sprints.NOTICE_BLOCK_HEAD)
                self.assertRegex(lines[2], r"- heads-up from the owner, (just now|\d+ min ago): "
                                           r"routes are frozen until Friday")
        svc.withdraw_owner_notice("owner/p01", n)
        for sid in (a, b):
            with self.subTest(sid=sid, phase="withdrawn"):
                got = self.inbox(svc, sid)
                self.assertEqual((got.returncode, got.stderr), (0, ""))
                self.assertEqual(len(got.stdout.splitlines()), 2)

    def test_inbox_and_status_print_no_block_without_another_sprints_notice(self):
        svc = self.open()
        a = self.goal(svc)
        b = svc.state_goal("owner/p01", "make the exporter resumable")
        d = svc.state_goal("owner/p00", "make the importer resumable")
        self.assertEqual(self.notice(svc, a, CLAIM).returncode, 0)
        for sid in (a, d):
            for got, lines in ((self.inbox(svc, sid), 2), (self.status_with_secret(svc, sid), 1)):
                self.assertEqual((got.returncode, len(got.stdout.splitlines())), (0, lines))
        notice = self.notice_rows()[-1][0]
        self.assertEqual(self.withdraw_notice(svc, a, "--notice", notice).returncode, 0)
        for got, lines in ((self.inbox(svc, b), 2), (self.status_with_secret(svc, b), 1)):
            self.assertEqual((got.returncode, len(got.stdout.splitlines())), (0, lines))

    def test_a_hand_off_is_for_you_in_its_addressees_block_and_plain_in_anothers(self):
        svc = self.open()
        a = self.goal(svc)
        b = svc.state_goal("owner/p01", "make the exporter resumable")
        c = svc.state_goal("owner/p01", "make the checker resumable")
        notice = {"kind": "hand-off", "text": "the exporter needs the new flag", "to": b}
        self.assertEqual(self.notice(svc, a, notice).returncode, 0)
        for read in (self.inbox, self.status_with_secret):
            with self.subTest(read.__name__):
                got = read(svc, b)
                self.assertRegex(
                    got.stdout.splitlines()[2],
                    r'- hand-off for you from "make the importer resumable", ' + self.AGE
                    + ": the exporter needs the new flag")
                got = read(svc, c)
                self.assertRegex(
                    got.stdout.splitlines()[2],
                    r'- hand-off from "make the importer resumable", ' + self.AGE
                    + ": the exporter needs the new flag")
                self.assertNotIn("for you", got.stdout)

    def test_status_shows_the_block_only_with_the_sprints_own_secret(self):
        svc = self.open()
        a = self.goal(svc)
        b = svc.state_goal("owner/p01", "make the exporter resumable")
        self.assertEqual(self.notice(svc, a, CLAIM).returncode, 0)
        own = self.secret_file(b).read_text()
        for env in (None, {manager.SECRET_ENV: own}, {manager.SECRET_ENV: "not the secret"}):
            with self.subTest(env=env):
                got = run_sprint("status", "--sprint", b, "--port", self.port(svc), env=env)
                self.assertEqual((got.returncode, len(got.stdout.splitlines())), (0, 1))

    def test_status_of_a_withdrawn_sprint_reads_no_secret_and_no_notices(self):
        svc = self.open()
        a = self.goal(svc)
        b = svc.state_goal("owner/p01", "make the exporter resumable")
        self.assertEqual(self.notice(svc, a, CLAIM).returncode, 0)
        text = self.secret_file(b).read_text()
        svc.withdraw_goal("owner/p01", b)
        port = self.port(svc)
        for got in (run_sprint("status", "--port", port,
                               env={manager.ID_ENV: b, manager.SECRET_ENV: text}),
                    run_sprint("status", "--sprint", b, "--secret-file", self.secret_file(b),
                               "--port", port)):
            self.assertEqual((got.returncode, got.stderr), (0, ""))
            self.assertEqual(len(got.stdout.splitlines()), 1)
            self.assertEqual(json.loads(got.stdout)["decision"], "withdrawn")

    def test_inbox_reads_the_notices_before_the_messages(self):
        paths = []

        def fake(port, method, path, body=None, headers=None, check=None, retry=False):
            paths.append(path)
            if path == service.NOTICES_PATH:
                raise sprint.Refused("sprint: refused 403: secret refused")
            return '{"messages":[]}'

        with mock.patch.object(sprint, "ask", side_effect=fake), \
                mock.patch.dict(os.environ, {manager.ID_ENV: "a" * 16, manager.SECRET_ENV: "s"}), \
                redirect_stderr(StringIO()):
            code = sprint.main(["inbox"])
        self.assertEqual((code, paths), (1, [service.NOTICES_PATH]))

    def test_after_the_first_sprint_closes_notices_lists_nothing(self):
        svc = self.open()
        a = self.goal(svc)
        b = svc.state_goal("owner/p01", "make the exporter resumable")
        self.sent(svc, a)
        got = self.page(svc, APPROVE, {"project_id": "owner/p01", "sprint_id": a, "version": 1})
        self.assertEqual(got[0], 204)
        self.assertEqual(self.notice(svc, a, CLAIM).returncode, 0)
        self.assertEqual(len(json.loads(self.notices(svc, b).stdout)["notices"]), 1)
        got = run_sprint("close", "--sprint", a, "--secret-file", self.secret_file(a),
                         "--closing-file", "-", "--port", self.port(svc),
                         stdin=json.dumps(CLOSING))
        self.assertEqual((got.returncode, got.stderr), (0, ""))
        self.assertEqual(json.loads(self.notices(svc, b).stdout), {"notices": [], "overlaps": []})

    def test_a_sprint_of_another_project_never_sees_the_notice(self):
        svc = self.open()
        a = self.goal(svc)
        c = svc.state_goal("owner/p00", "make the importer resumable")
        self.assertEqual(self.notice(svc, a, CLAIM).returncode, 0)
        self.assertEqual(json.loads(self.notices(svc, c).stdout), {"notices": [], "overlaps": []})

    def test_withdraw_notice_removes_its_own_and_refuses_anothers_or_an_ended_one(self):
        svc = self.open()
        a = self.goal(svc)
        b = svc.state_goal("owner/p01", "make the exporter resumable")
        self.assertEqual(self.notice(svc, a, CLAIM).returncode, 0)
        n1 = self.notice_rows()[-1][0]
        self.assertEqual(self.notice(svc, b, HEADS_UP).returncode, 0)
        n2 = self.notice_rows()[-1][0]
        got = self.withdraw_notice(svc, a, "--notice", n1)
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (0, f"sprint: notice {n1} withdrawn\n", ""))
        self.assertEqual([n["id"] for n in json.loads(self.notices(svc, b).stdout)["notices"]],
                         [n2])
        got = self.assert_unchanged(svc, lambda: self.withdraw_notice(svc, a, "--notice", n1))
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (1, "", "sprint: refused 409: this notice has ended\n"))
        got = self.assert_unchanged(svc, lambda: self.withdraw_notice(svc, a, "--notice", n2))
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (1, "", "sprint: refused 409: this notice belongs to another sprint\n"))
        for args in (("--notice", "0"), ("--notice", "x"), ()):
            with self.subTest(args=args):
                got = self.assert_unchanged(svc, lambda: self.withdraw_notice(svc, a, *args))
                self.assertEqual((got.returncode, got.stdout), (2, ""))

    def test_notice_refusals_exit_1_and_bad_input_exits_2(self):
        svc = self.open()
        a = self.goal(svc)
        got = self.assert_unchanged(svc, lambda: self.notice(
            svc, a, {**HEADS_UP, "text": "x" * 281}))
        self.assertEqual((got.returncode, got.stdout, got.stderr), (
            1, "", "sprint: refused 409: the notice's text is over 280 characters\n"))
        port = self.port(svc)
        got = self.assert_unchanged(svc, lambda: run_sprint(
            "notice", "--sprint", a, "--secret-file", self.secret_file(a),
            "--notice-file", "-", "--port", port, stdin="[]"))
        self.assertEqual((got.returncode, got.stdout), (2, ""))
        self.assertTrue(got.stderr.startswith(
            "sprint: cannot read -: the notice is not a JSON object"), got.stderr)
        got = self.assert_unchanged(svc, lambda: run_sprint(
            "notice", "--sprint", a, "--notice-file", "-", "--port", port,
            stdin=json.dumps(HEADS_UP)))
        self.assertEqual((got.returncode, got.stdout, got.stderr), (2, "", (
            "sprint: no secret: pass --secret-file or set CONSOLE_SPRINT_SECRET\n")))

    def test_ask_sends_a_replaces_mark_and_the_owner_sees_one_card(self):
        svc = self.open()
        sid = self.goal(svc)
        secret, r = self.sent_round(svc, sid, {"questions": [Q0]})
        path = self.store.parent / "replacing.json"
        path.write_text(json.dumps({"questions": [
            {**Q0, "context": "with the detail", "replaces": {"round": r, "index": 0}}]}))
        got = run_sprint("ask", "--sprint", sid, "--secret-file", secret, "--round-file", path,
                         "--port", self.port(svc))
        self.assertEqual((got.returncode, got.stderr), (0, no_steps_lines(self.asked_rows()[-1][0], [Q0])))
        (card,) = [i for i in view_of(svc)["inbox"]["open"] if i["reason"] == "question"]
        self.assertTrue(card["key"].endswith("/0"), card["key"])
        self.assertEqual(card["context"], "with the detail")

    def test_ask_sends_a_round_that_becomes_one_open_item_per_question(self):
        svc = self.open()
        sid = self.goal(svc)
        secret, path = self.asking(svc, sid)
        got = run_sprint("ask", "--sprint", sid, "--secret-file", secret, "--round-file", path,
                         "--port", self.port(svc))
        (row,) = self.asked_rows()
        self.assertEqual((got.returncode, got.stderr), (0, no_steps_lines(row[0], [Q0, Q1])))
        self.assertEqual(got.stdout, f"sprint: round {row[0]} sent, 2 questions\n")
        opened = view_of(svc)["inbox"]["open"]
        self.assertEqual([i["reason"] for i in opened], ["question", "question"])
        self.assertEqual([i["questions"][0]["recommended"] for i in opened], ["files", "no"])

    def test_ask_warns_the_manager_of_each_question_without_steps_with_its_replaces_mark(self):
        svc = self.open()
        sid = self.goal(svc)
        stepped = {**Q1, "steps": "1. Read both options\n2. Pick one"}
        secret, path = self.asking(svc, sid, {"questions": [stepped, Q0]})
        common = ("--sprint", sid, "--secret-file", secret, "--port", self.port(svc))
        got = run_sprint("ask", *common, "--round-file", path)
        (row,) = self.asked_rows()
        self.assertEqual((got.returncode, got.stdout), (0, f"sprint: round {row[0]} sent, 2 questions\n"))
        self.assertEqual(got.stderr, (
            f'sprint: warning: question 2 "{Q0["question"]}" has no steps; send it again with steps, what, '
            f'why_you and "replaces": {{"round": {row[0]}, "index": 1}}\n'))
        self.assertEqual(len(json.loads(row[4])["questions"]), 2)
        whole = self.store.parent / "whole.json"
        whole.write_text(json.dumps({"questions": [{**Q0, "question": "Which store keeps the leases?",
                                                    "steps": "1. Pick one"}]}))
        got = run_sprint("ask", *common, "--round-file", whole)
        self.assertEqual((got.returncode, got.stderr), (0, ""))

    def test_ask_follows_the_printed_repair_of_a_question_whose_ask_another_open_question_shares(self):
        svc = self.open()
        sid = self.goal(svc)
        twin0 = {**Q0, "context": "The resume job reads it first"}
        twin1 = {**Q0, "context": "The report job reads it later"}
        secret, r = self.sent_round(svc, sid, {"questions": [twin0, twin1]})
        common = ("--sprint", sid, "--secret-file", secret, "--port", self.port(svc))
        open_keys = lambda: {i["key"]: i["waiting_since"] for i in view_of(svc)["inbox"]["open"]  # noqa: E731
                             if i["reason"] == "question"}
        key = lambda index: f"question/{sid}/{r}/{index}"  # noqa: E731
        before = open_keys()
        self.assertEqual(set(before), {key(0), key(1)})
        repair = self.store.parent / "repair.json"
        repair.write_text(json.dumps({"questions": [{**twin0, "steps": "1. Read both options\n2. Pick one",
                                                    "replaces": {"round": r, "index": 0}}]}))
        got = run_sprint("ask", *common, "--round-file", repair)
        self.assertEqual((got.returncode, got.stderr), (0, ""))
        after = open_keys()
        self.assertEqual(set(after), {key(1), f"question/{sid}/{self.asked_rows()[-1][0]}/0"})
        self.assertEqual(after[key(1)], before[key(1)])

    def test_ask_sends_the_four_card_parts_and_a_round_without_them_as_today(self):
        svc = self.open()
        sid = self.goal(svc)
        parts = {"what": "  The store for the resume slice  ", "why_you": " Only you pick the disk  ",
                 "steps": "  1. Read both options\n2. Pick one  ", "after": " The slice starts "}
        secret, path = self.asking(svc, sid, {"questions": [{**Q0, **parts}, Q1]})
        port = self.port(svc)
        common = ("--sprint", sid, "--secret-file", secret, "--port", port)
        got = run_sprint("ask", *common, "--round-file", path)
        (row,) = self.asked_rows()
        self.assertEqual((got.returncode, got.stderr), (0, no_steps_lines(row[0], [{**Q0, **parts}, Q1])))
        logged = json.loads(row[4])["questions"]
        stripped = {"what": "The store for the resume slice", "why_you": "Only you pick the disk",
                    "steps": "1. Read both options\n2. Pick one", "after": "The slice starts"}
        self.assertEqual({k: logged[0][k] for k in stripped}, stripped)
        self.assertFalse(set(stripped) & set(logged[1]))
        folded = question_state([asked(4, SID, logged)]).questions
        self.assertEqual([getattr(folded[0], k) for k in stripped], list(stripped.values()))
        self.assertEqual([getattr(folded[1], k) for k in stripped], [None] * 4)
        limits = (("what", 141, sprints.MAX_WHAT_CHARS), ("why_you", 201, sprints.MAX_WHY_YOU_CHARS),
                  ("steps", 401, sprints.MAX_STEPS_CHARS), ("after", 201, sprints.MAX_AFTER_CHARS))
        for member, size, limit in limits:
            with self.subTest(member=member):
                self.assertEqual(size, limit + 1)
                over = self.store.parent / f"over-{member}.json"
                over.write_text(json.dumps({"questions": [{**Q1, "question": "A different ask?",
                                                           member: "x" * size}]}))
                got = self.assert_unchanged(svc, lambda: run_sprint(
                    "ask", *common, "--round-file", over))
                self.assertEqual((got.returncode, got.stdout), (1, ""))
                self.assertIn(f"question 1's {member.replace('_', ' ')} is over {limit} characters",
                              got.stderr)
        self.assertEqual(len(self.asked_rows()), 1)

    def test_ask_refusals_exit_1_with_the_console_reason(self):
        svc = self.open()
        sid = self.goal(svc)
        secret, path = self.asking(svc, sid, {"questions": [{**Q0, "options": ["sqlite"]}]})
        port = self.port(svc)
        common = ("--sprint", sid, "--secret-file", secret, "--port", port)
        got = self.assert_unchanged(svc, lambda: run_sprint(
            "ask", *common, "--round-file", path))
        self.assertEqual((got.returncode, got.stdout, got.stderr), (
            1, "", "sprint: refused 409: question 1 needs two to four options\n"))
        plain = self.store.parent / "plain.json"
        plain.write_text(json.dumps({"questions": [Q0]}))
        blocker = self.store.parent / "blocker.json"
        blocker.write_text(json.dumps({"questions": [Q1], "blocker": True}))
        first = run_sprint("ask", *common, "--round-file", plain)
        self.assertEqual((first.returncode, first.stderr), (0, no_steps_lines(self.asked_rows()[-1][0], [Q0])))
        got = self.assert_unchanged(svc, lambda: run_sprint(
            "ask", *common, "--round-file", plain))  # the round again whole is a repeat, not a refusal (ADR-console-122)
        self.assertEqual((got.returncode, got.stdout, got.stderr), (
            0, f"sprint: the console already had this round: round {self.asked_rows()[0][0]}, 1 question\n", ""))
        beside = self.store.parent / "beside.json"
        beside.write_text(json.dumps({"questions": [Q0, Q1]}))
        got = self.assert_unchanged(svc, lambda: run_sprint(
            "ask", *common, "--round-file", beside))
        self.assertEqual((got.returncode, got.stdout, got.stderr), (
            1, "", "sprint: refused 409: " + sprints.REPEATS_OPEN.format(
                n=1, round=self.asked_rows()[0][0], index=0) + "\n"))
        second = run_sprint("ask", *common, "--round-file", blocker)
        self.assertEqual((second.returncode, second.stderr),
                         (0, no_steps_lines(self.asked_rows()[-1][0], [Q1])))
        wrong = self.store.parent / "wrong-secret"
        wrong.write_text("A" * 43 + "\n")
        got = self.assert_unchanged(svc, lambda: run_sprint(
            "ask", "--sprint", sid, "--secret-file", wrong, "--round-file", plain,
            "--port", port))
        self.assertEqual((got.returncode, got.stdout, got.stderr), (
            1, "", "sprint: refused 403: secret refused\n"))
        self.assertNotIn(secret.read_text().strip(), got.stdout + got.stderr)

    def test_ask_refuses_a_round_repeating_an_open_question_word_for_word(self):
        svc = self.open()
        sid = self.goal(svc)
        secret, r = self.sent_round(svc, sid, {"questions": [Q0]})
        port = self.port(svc)
        common = ("--sprint", sid, "--secret-file", secret, "--port", port)
        (before,) = [i for i in view_of(svc)["inbox"]["open"] if i["reason"] == "question"]
        reason = sprints.REPEATS_OPEN.format(n=1, round=r, index=0)
        for name, round_ in (("beside a new question", {"questions": [Q0, Q1]}),
                             ("blocker", {"questions": [Q0], "blocker": True})):
            with self.subTest(round=name):
                path = self.store.parent / f"{name.split()[0]}.json"
                path.write_text(json.dumps(round_))
                got = self.assert_unchanged(svc, lambda: run_sprint(
                    "ask", *common, "--round-file", path))
                self.assertEqual((got.returncode, got.stdout, got.stderr),
                                 (1, "", f"sprint: refused 409: {reason}\n"))
        self.assertEqual(len(self.asked_rows()), 1)
        (after,) = [i for i in view_of(svc)["inbox"]["open"] if i["reason"] == "question"]
        self.assertEqual((after["key"], after["waiting_since"]),
                         (before["key"], before["waiting_since"]))

    def test_ask_refuses_a_repeat_anywhere_in_the_round_and_a_replace_frees_only_its_own_question(self):
        svc = self.open()
        sid = self.goal(svc)
        secret, r = self.sent_round(svc, sid, {"questions": [Q0, Q1]})
        port = self.port(svc)
        common = ("--sprint", sid, "--secret-file", secret, "--port", port)
        fresh = {**Q1, "question": "Which store keeps the leases?"}
        mark = {"round": r, "index": 0}
        (before,) = [i for i in view_of(svc)["inbox"]["open"] if i["reason"] == "question"
                     and i["key"] == f"question/{sid}/{r}/0"]
        repeats = lambda n, index: sprints.REPEATS_OPEN.format(n=n, round=r, index=index)  # noqa: E731
        cases = (
            ("second question repeats open index 1", {"questions": [fresh, Q1]},
             repeats(2, 1)),
            ("replace does not free another copy of its target",
             {"questions": [{**Q0, "replaces": mark}, Q0]}, repeats(2, 0)),
            ("replace of index 0 does not free a repeat of index 1",
             {"questions": [{**Q0, "replaces": mark}, Q1]}, repeats(2, 1)),
            ("replace that changes nothing", {"questions": [{**Q0, "replaces": mark}]},
             sprints.REPLACES_UNCHANGED.format(n=1, round=r, index=0)),
        )
        for name, round_, reason in cases:
            with self.subTest(case=name):
                path = self.store.parent / "case.json"
                path.write_text(json.dumps(round_))
                got = self.assert_unchanged(svc, lambda: run_sprint(
                    "ask", *common, "--round-file", path))
                self.assertEqual((got.returncode, got.stdout, got.stderr),
                                 (1, "", f"sprint: refused 409: {reason}\n"))
        self.assertEqual(len(self.asked_rows()), 1)
        (after,) = [i for i in view_of(svc)["inbox"]["open"]
                    if i["key"] == f"question/{sid}/{r}/0"]
        self.assertEqual((after["key"], after["waiting_since"]),
                         (before["key"], before["waiting_since"]))
        path = self.store.parent / "changed.json"
        path.write_text(json.dumps({"questions": [{
            **Q0, "question": "Which store keeps the checkpoints and leases?",
            "replaces": mark}]}))
        got = run_sprint("ask", *common, "--round-file", path)
        self.assertEqual((got.returncode, got.stderr), (0, no_steps_lines(
            self.asked_rows()[-1][0], [{**Q0, "question": "Which store keeps the checkpoints and leases?"}])))

    def test_ask_takes_a_second_round_beside_an_open_question_and_keeps_its_waiting_time(self):
        svc = self.open()
        sid = self.goal(svc)
        secret, r1 = self.sent_round(svc, sid, {"questions": [Q0]})
        (first_row,) = self.asked_rows()
        path = self.store.parent / "second.json"
        path.write_text(json.dumps({"questions": [Q1]}))
        got = run_sprint("ask", "--sprint", sid, "--secret-file", secret, "--round-file", path,
                         "--port", self.port(svc))
        r2 = self.asked_rows()[-1][0]
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (0, f"sprint: round {r2} sent, 1 question\n", no_steps_lines(r2, [Q1])))
        cards = [i for i in view_of(svc)["inbox"]["open"] if i["reason"] == "question"]
        self.assertEqual([c["key"] for c in cards],
                         [f"question/{sid}/{r1}/0", f"question/{sid}/{r2}/0"])
        self.assertEqual(cards[0]["waiting_since"], first_row[1])
        self.assertLess(cards[0]["waiting_since"], cards[1]["waiting_since"])

    def test_ask_bad_input_exits_2_and_sends_nothing(self):
        svc = self.open()
        sid = self.goal(svc)
        secret, _ = self.asking(svc, sid)
        array = self.store.parent / "array.json"
        array.write_text("[1]")
        missing = self.store.parent / "no-such-round.json"
        for name in (array, missing):
            with self.subTest(round=name.name):
                got = self.assert_unchanged(svc, lambda: run_sprint(
                    "ask", "--sprint", sid, "--secret-file", secret, "--round-file", name,
                    "--port", self.port(svc)))
                self.assertEqual((got.returncode, got.stdout), (2, ""))
                self.assertTrue(got.stderr.startswith("sprint: cannot read"), got.stderr)
        self.assertEqual(self.asked_rows(), [])

    def test_ask_reads_the_round_from_stdin_and_the_identity_from_the_environment(self):
        svc = self.open()
        sid = self.goal(svc)
        secret, _ = self.asking(svc, sid)
        env = {manager.ID_ENV: sid, manager.SECRET_ENV: secret.read_text()}
        got = run_sprint("ask", "--round-file", "-", "--port", self.port(svc), env=env,
                         stdin=json.dumps({"questions": [Q0]}))
        (row,) = self.asked_rows()
        self.assertEqual((got.returncode, got.stderr), (0, no_steps_lines(row[0], [Q0])))
        self.assertEqual(got.stdout, f"sprint: round {row[0]} sent, 1 question\n")

    def test_inbox_prints_an_answer_with_its_question(self):
        svc = self.open()
        sid = self.goal(svc)
        secret, path = self.asking(svc, sid)
        port = self.port(svc)
        self.assertEqual(run_sprint("ask", "--sprint", sid, "--secret-file", secret,
                                    "--round-file", path, "--port", port).returncode, 0)
        (row,) = self.asked_rows()
        got = self.page(svc, ROUND_ANSWER, {"project_id": "owner/p01", "sprint_id": sid,
                                            "round": row[0], "question": 0, "choice": 0})
        self.assertEqual(got[0], 204)
        got = run_sprint("inbox", "--sprint", sid, "--secret-file", secret, "--port", port)
        self.assertEqual((got.returncode, got.stderr), (0, ""))
        self.assertEqual(len(got.stdout.splitlines()), 2)
        last = json.loads(got.stdout.splitlines()[0])["messages"][-1]
        self.assertIsInstance(last.pop("at"), str)
        self.assertIsInstance(last.pop("id"), int)
        self.assertEqual(last, {
            "chosen": "sqlite", "kind": "answer", "question": "Which store keeps the checkpoints?",
            "round": row[0], "text": "sqlite", "version": None, "words": None})

    def test_close_sends_the_closing_report_and_a_refusal_exits_1(self):
        svc = self.open()
        sid = self.goal(svc)
        secret, path = self.reports(svc, sid, {**REPORT, "issues": [
            {"issue": 12, "stage": "building"}]})
        port = self.port(svc)
        self.assertEqual(run_sprint("report", "--sprint", sid, "--secret-file", secret,
                                    "--report-file", path, "--port", port).returncode, 0)
        closing = {**CLOSING, "issues": [{"issue": 12, "stage": "landed"}]}
        before = len(support.log_rows(self.store))
        got = run_sprint("close", "--sprint", sid, "--secret-file", secret,
                         "--closing-file", "-", "--port", port, stdin=json.dumps(closing))
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (0, "sprint: closing report sent\n", ""))
        rows = support.log_rows(self.store)
        self.assertEqual((len(rows), rows[-1][2]), (before + 1, "sprint.closed"))
        got = self.assert_unchanged(svc, lambda: run_sprint(
            "close", "--sprint", sid, "--secret-file", secret, "--closing-file", "-",
            "--port", port, stdin=json.dumps(closing)))
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (1, "", "sprint: refused 409: this sprint has ended\n"))
        got = self.assert_unchanged(svc, lambda: run_sprint(
            "close", "--sprint", sid, "--secret-file", secret, "--closing-file", "-",
            "--port", port, stdin="[]"))
        self.assertEqual((got.returncode, got.stdout), (2, ""))
        self.assertTrue(got.stderr.startswith("sprint: cannot read -:"), got.stderr)

    def printed_examples(self):
        """The example report and the example closing report, as the contract prints them."""
        text = run_sprint("contract").stdout
        reporting = text.partition("## Reporting")[2].partition("\n## ")[0]
        ending = text.partition("## Ending")[2]
        pattern = r"```json\n(.*?)\n\s*```"
        return (re.search(pattern, reporting, re.S).group(1),
                re.search(pattern, ending, re.S).group(1), re.findall(pattern, text, re.S))

    def test_the_printed_examples_are_accepted_as_printed(self):
        report, closing, blocks = self.printed_examples()
        self.assertEqual(len(blocks), 2)
        svc = self.open()
        sid = self.goal(svc)
        secret, _ = self.reports(svc, sid, REPORT)
        port = self.port(svc)
        got = run_sprint("report", "--sprint", sid, "--secret-file", secret,
                         "--report-file", "-", "--port", port, stdin=report)
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (0, "sprint: report sent\n", ""))
        got = run_sprint("close", "--sprint", sid, "--secret-file", secret,
                         "--closing-file", "-", "--port", port, stdin=closing)
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (0, "sprint: closing report sent\n", ""))

    SECTION = "## After a restart or a takeover\n\n1. When the console tells you that it restarted this session, or your first prompt says you take over a sprint whose manager is gone, run `sprint recap`, then `sprint inbox`, and act on what `sprint inbox` prints first. When your first prompt says the console resumed this conversation, you are the same manager: go on from what was said here, after `sprint recap` and `sprint inbox`. When it says you start fresh, say so in your first report's status line. When a prompt lists deliveries no running session holds any more, name each in your next report before anything else: say in its status line, in plain words without numbers, that they stopped, and in its next step how you resume each one.\n2. `sprint recap` prints the goal, the latest brief with its decision and the owner's reply, the last report and how many of the owner's messages are unread.\n3. The latest brief's decision comes before the last report, because a newer brief does not remove an older report:\n   - No brief: draft one, as Drafting the brief says.\n   - Decision `changes`: revise the brief from the reply `sprint recap` printed and send the new version, even when `sprint inbox` printed nothing.\n   - Decision `none`: the brief waits for the owner; end your turn.\n   - Decision `approved`: the last report may describe an earlier version, so check its next step against the approved brief before following it: continue only the work the brief still includes; follow After approval when there is no report or nothing is left.\n"

    def test_the_contract_says_a_bash_prompt_waits_for_the_owner_and_a_worktree_is_never_entered(self):
        section = run_sprint("contract").stdout.split("\n## ", 2)[1]
        self.assertTrue(section.startswith("Contract\n"), section)
        self.assertIn("- Give every Bash call a description that says why you run the command, on the first attempt. "
                      "A permission prompt for a Bash command in this session waits up to ten minutes for the owner to allow it once or refuse it on the console, "
                      "and only when the call's description says why you run the command: such a prompt whose call has no description, or a blank one, is refused at once, "
                      "so describe the call and run it again. Any other prompt is refused at once. Never wait for a prompt any other way.", section)
        self.assertIn("- Never enter or create a worktree yourself, because a delivery makes its "
                      "own.", section)

    def test_the_contract_says_a_look_or_layout_question_carries_its_pictures(self):
        section = run_sprint("contract").stdout.split("## Questions\n", 1)[1].split("\n## ", 1)[0]
        for needle in ("A question about look or layout carries its pictures", "pictures",
                       "in the format of Drafting the brief step 3", "screenshot", ".png", "refused"):
            self.assertIn(needle, section)
        brief = run_sprint("contract").stdout.split("## Drafting the brief\n", 1)[1].split("\n## ", 1)[0]
        self.assertIn('[{"file": "<path to a PNG>", "line": "<one line, at most 140 characters>"', brief)

    def test_the_contract_says_what_follows_a_restart_or_a_takeover(self):
        text = CONTRACT.read_text(encoding="utf-8")
        _, found, rest = text.partition("## After a restart or a takeover")
        self.assertTrue(found)
        section = (found + rest).split("\n## ", 1)[0]
        self.assertEqual(section.rstrip("\n") + "\n", self.SECTION)
        self.assertLess(section.index("`sprint recap`"), section.index("`sprint inbox`"))
        self.assertLess(section.index("Decision `changes`"), section.index("Decision `approved`"))


class RecapTest(Case):
    RECAP = "/api/recap"

    def open(self):
        support.write_registry(self.registry, support.entries(2))
        return self.start()

    def secret(self, sid):
        return (self.store.parent / "sprint-secrets" / sid).read_text().removesuffix("\n")

    def post(self, svc, body, headers=JSON):
        return support.post_page(svc.address, self.RECAP,
                                 headers, json.dumps(body).encode() if isinstance(body, dict) else body)

    def asked(self, svc, sid, secret, **headers):
        return self.post(svc, {"sprint_id": sid, "secret": secret}, {**JSON, **headers})

    def goal(self, svc):
        return svc.state_goal("owner/p01", "make the importer resumable")

    def test_recap_answers_the_goal_brief_decision_last_report_and_unread_count(self):
        svc = self.open()
        sid = self.goal(svc)
        secret = self.secret(sid)
        svc.send_brief(sid, secret, PARTS)
        svc.approve_brief("owner/p01", sid, 1)
        at = svc.send_report(sid, secret, REPORT)
        svc.send_message("owner/p01", sid, "hello")
        self.assertEqual(svc.recap(sid, secret), {
            "sprint_id": sid, "goal": "make the importer resumable",
            "brief": {"version": 1, "decision": "approved", "reply": None, "parts": PARTS},
            "report": {"at": at, "status": REPORT["status"], "phase": REPORT["phase"],
                       "milestone": REPORT["milestone"], "tracker_url": REPORT["tracker_url"],
                       "issues": CHECKED["issues"], "inbox": REPORT["inbox"],
                       "next": REPORT["next"]},
            "live_faults": [], "unread": 2})

    def test_recap_shows_the_wait_or_the_pause_the_report_states_beside_its_next_step(self):
        svc = self.open()
        sid = self.goal(svc)
        secret = self.secret(sid)
        svc.send_brief(sid, secret, PARTS)
        svc.approve_brief("owner/p01", sid, 1)
        svc.send_report(sid, secret, {**REPORT, "next": "deploy", "paused": "release in progress"})
        report = svc.recap(sid, secret)["report"]
        self.assertEqual((report["next"], report["paused"]), ("deploy", "release in progress"))
        self.assertNotIn("wait_until", report)
        until = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(hours=2)
        svc.send_report(sid, secret, {**REPORT, "wait_until": until.isoformat(), "wait_reason": "a build"})
        report = svc.recap(sid, secret)["report"]
        self.assertEqual(report["wait_until"], until.isoformat())
        self.assertNotIn("paused", report)

    def test_recap_of_a_sprint_without_brief_or_report_is_nulls_and_zero(self):
        svc = self.open()
        sid = self.goal(svc)
        self.assertEqual(svc.recap(sid, self.secret(sid)), {
            "sprint_id": sid, "goal": "make the importer resumable", "brief": None,
            "report": None, "live_faults": [], "unread": 0})

    def test_recap_of_a_changed_newer_brief_shows_the_reply_beside_the_old_report(self):
        svc = self.open()
        sid = self.goal(svc)
        secret = self.secret(sid)
        svc.send_brief(sid, secret, PARTS)
        svc.approve_brief("owner/p01", sid, 1)
        at = svc.send_report(sid, secret, REPORT)
        svc.send_brief(sid, secret, PARTS)
        svc.reply_brief("owner/p01", sid, 2, "split the importer")
        support.read_whole(svc, sid, secret)
        got = svc.recap(sid, secret)
        self.assertEqual(got["brief"], {"version": 2, "decision": "changes",
                                        "reply": "split the importer", "parts": PARTS})
        self.assertEqual(got["report"]["at"], at)
        self.assertEqual(got["unread"], 0)

    def test_recap_reads_nothing_as_read_and_appends_nothing(self):
        svc = self.open()
        sid = self.goal(svc)
        secret = self.secret(sid)
        svc.send_brief(sid, secret, PARTS)
        svc.approve_brief("owner/p01", sid, 1)
        svc.send_message("owner/p01", sid, "hello")
        self.assert_unchanged(svc, lambda: svc.recap(sid, secret))
        self.assertEqual([m["kind"] for m in svc.read_inbox(sid, secret, confirms=True)],
                         ["approved", "text"])

    def test_recap_is_refused_without_the_secret(self):
        svc = self.open()
        sid = self.goal(svc)
        with self.assertRaises(sprints.SecretRefused):
            svc.recap(sid, "wrong")
        got = self.assert_unchanged(svc, lambda: self.asked(svc, sid, "wrong"))
        self.assertEqual((got[0], got[2]), (403, b"secret refused\n"))
        wrong = self.store.parent / "wrong-secret"
        wrong.write_text("wrong")
        got = self.assert_unchanged(svc, lambda: run_sprint(
            "recap", "--sprint", sid, "--secret-file", wrong, "--port", svc.address[1]))
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (1, "", "sprint: refused 403: secret refused\n"))

    def test_recap_of_a_withdrawn_sprint_is_refused_409(self):
        svc = self.open()
        sid = self.goal(svc)
        secret = self.secret(sid)
        svc.withdraw_goal("owner/p01", sid)
        got = self.assert_unchanged(svc, lambda: self.asked(svc, sid, secret))
        self.assertEqual((got[0], got[2]), (409, b"this sprint is not open\n"))

    def test_the_recap_route_refuses_an_origin_and_a_bad_body(self):
        svc = self.open()
        sid = self.goal(svc)
        secret = self.secret(sid)
        origin = {"Origin": f"http://127.0.0.1:{svc.address[1]}"}
        got = self.assert_unchanged(svc, lambda: self.asked(svc, sid, secret, **origin))
        self.assertEqual((got[0], got[2]), (403, b"origin refused\n"))
        got = self.assert_unchanged(svc, lambda: self.post(svc, {"sprint_id": sid}))
        self.assertEqual((got[0], got[2]), (400, b"bad recap\n"))

    def test_sprint_recap_prints_the_consoles_answer(self):
        svc = self.open()
        sid = self.goal(svc)
        secret = self.secret(sid)
        svc.send_brief(sid, secret, PARTS)
        got = run_sprint("recap", "--port", svc.address[1], env={
            manager.ID_ENV: sid, manager.SECRET_ENV: secret})
        self.assertEqual((got.returncode, got.stderr), (0, ""))
        self.assertEqual(len(got.stdout.splitlines()), 1)
        self.assertEqual(json.loads(got.stdout), svc.recap(sid, secret))

    def test_sprint_recap_without_a_secret_exits_2_and_sends_nothing(self):
        svc = self.open()
        sid = self.goal(svc)
        got = self.assert_unchanged(svc, lambda: run_sprint(
            "recap", "--sprint", sid, "--port", svc.address[1]))
        self.assertEqual((got.returncode, got.stdout, got.stderr), (2, "", (
            "sprint: no secret: pass --secret-file or set CONSOLE_SPRINT_SECRET\n")))


class OldConsoleInboxTest(unittest.TestCase):
    def test_inbox_against_a_console_without_the_confirm_step_prints_one_line_and_reads_nothing(self):
        requests = []

        class OldConsole(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                requests.append((self.path, json.loads(body)))
                if self.path == service.NOTICES_PATH:
                    status, answer = 200, b'{"notices":[],"overlaps":[]}'
                elif self.path == service.PROBLEMS_PATH:
                    status, answer = 200, b'{"problems":[]}'
                elif self.path == service.INBOX_PATH and "confirms" in json.loads(body):
                    status, answer = 400, b"bad inbox"
                else:
                    status, answer = 200, b'{"messages":[{"id":3}]}'
                self.send_response(status)
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, *args):
                pass

        server = HTTPServer((service.HOST, 0), OldConsole)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            out, err = StringIO(), StringIO()
            with mock.patch.dict(os.environ, {manager.ID_ENV: "a" * 16, manager.SECRET_ENV: "s"}), \
                    redirect_stdout(out), redirect_stderr(err):
                code = sprint.main(["inbox", "--port", str(server.server_address[1])])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
        self.assertEqual((code, out.getvalue(), err.getvalue()), (1, "", sprint.OLD_CONSOLE_TEXT + "\n"))
        self.assertEqual(len(sprint.OLD_CONSOLE_TEXT.splitlines()), 1)
        for words in ("nothing was read", "run `sprint inbox` again after the console restarts"):
            self.assertIn(words, err.getvalue())
        self.assertEqual([path for path, _ in requests], [service.NOTICES_PATH, service.PROBLEMS_PATH, service.INBOX_PATH])
        self.assertEqual(requests[2][1]["confirms"], True)


class ConsoleBeforeProblemsInboxTest(unittest.TestCase):
    def test_inbox_against_a_console_that_answers_the_unknown_problems_route_405_still_prints_the_messages(self):
        """The console before #2489 refuses any unknown POST route with 405 (`_refuse_method`), not 404."""
        paths = []

        class PreviousConsole(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                paths.append(self.path)
                if self.path == service.NOTICES_PATH:
                    status, answer = 200, b'{"notices":[],"overlaps":[]}'
                elif self.path == service.PROBLEMS_PATH:
                    status, answer = 405, b"method not allowed\n"
                else:
                    status, answer = 200, b'{"messages":[{"id":3}]}'
                self.send_response(status)
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, *args):
                pass

        server = HTTPServer((service.HOST, 0), PreviousConsole)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            out, err = StringIO(), StringIO()
            with mock.patch.dict(os.environ, {manager.ID_ENV: "a" * 16, manager.SECRET_ENV: "s"}), \
                    redirect_stdout(out), redirect_stderr(err):
                code = sprint.main(["inbox", "--port", str(server.server_address[1])])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
        self.assertEqual((code, err.getvalue()), (0, ""))
        self.assertEqual(out.getvalue().splitlines()[0], '{"messages":[{"id":3}]}')
        self.assertNotIn("problem", out.getvalue())
        self.assertIn(service.PROBLEMS_PATH, paths)
        self.assertIn(service.INBOX_PATH, paths)


class StubbedConsoleTimeoutTest(unittest.TestCase):
    """The command's wording when the console does not answer, and when it answers a repeat (#2473)."""
    REPEAT_AT = "2026-12-08T10:00:00.000000Z"

    def serve(self, answer, hang=None, status=200):
        """An in-process console; `answer` None accepts a request and never answers it. The request paths seen.

        `hang` is how many leading requests are accepted and never answered (all of them when `answer` is None).
        `status` is the HTTP status of every answer."""
        seen, release = [], threading.Event()

        class Console(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                seen.append(self.path)
                if answer is None or len(seen) <= (hang or 0):
                    release.wait(10)
                    return
                self.send_response(status)
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer((service.HOST, 0), Console)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def stop():
            release.set()
            server.shutdown()
            server.server_close()
            thread.join()

        self.addCleanup(stop)
        return server.server_address[1], seen

    def run_command(self, port, *args):
        out, err = StringIO(), StringIO()
        with mock.patch.dict(os.environ, {manager.ID_ENV: "a" * 16, manager.SECRET_ENV: "s"}), \
                mock.patch.object(sprint, "TIMEOUT_SECONDS", 0.2), \
                redirect_stdout(out), redirect_stderr(err):
            code = sprint.main([*map(str, args), "--port", str(port)])
        return code, out.getvalue(), err.getvalue()

    def test_a_timed_out_send_says_it_may_be_taken_and_a_repeat_answer_says_the_console_had_it(self):
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory)
        report, reply = directory / "report.json", directory / "reply.txt"
        report.write_text(json.dumps(REPORT))
        reply.write_text("yes, go ahead")
        sends = {"report": ("report", "--report-file", report), "reply": ("reply", "--message", 3, "--reply-file", reply)}
        port, seen = self.serve(None)
        code, out, err = self.run_command(port, *sends["report"])
        self.assertEqual((code, out, len(seen)), (1, "", 1))
        self.assertIn("may have taken", err)
        self.assertIn("`sprint recap`", err)
        self.assertNotIn("unreachable", err)
        code, out, err = self.run_command(port, *sends["reply"])
        self.assertEqual((code, out, len(seen)), (1, "", 2))
        self.assertIn("may have taken", err)
        self.assertIn("send the same again", err)
        self.assertNotIn("`sprint recap`", err)
        self.assertNotIn("unreachable", err)

        port, seen = self.serve(json.dumps({"at": self.REPEAT_AT, "repeat": True}).encode())
        code, out, err = self.run_command(port, *sends["report"])
        self.assertEqual((code, err, len(seen)), (0, "", 1))
        self.assertIn("the console already had this", out)
        self.assertIn(self.REPEAT_AT, out)
        self.assertNotIn("report sent", out)

    def test_a_timed_out_withdrawal_or_close_names_the_refusal_a_second_send_would_get(self):
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory)
        closing = directory / "closing.json"
        closing.write_text("{}")
        port, seen = self.serve(None)
        sends = (("withdraw-question", "--round", 1, "--index", 1),
                 ("withdraw-notice", "--notice", 3),
                 ("close", "--closing-file", closing))
        for send in sends:
            with self.subTest(command=send[0]):
                code, out, err = self.run_command(port, *send)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("may have taken", err)
                self.assertIn("a refusal that says it was already taken back or has ended", err)
                self.assertNotIn("answers a repeat without storing it twice", err)  # a withdrawal repeated is refused
                self.assertNotIn("`sprint recap`", err)  # recap does not show a withdrawal or a close
        self.assertEqual(len(seen), len(sends))

        port, seen = self.serve(b"this notice has ended", status=409)  # the refusal a second send would get
        self.assertEqual(self.run_command(port, "withdraw-notice", "--notice", 3),
                         (1, "", "sprint: refused 409: this notice has ended\n"))
        self.assertEqual(len(seen), 1)  # a refusal is final: it is never sent again (#2473)

    def test_a_read_only_call_that_times_out_is_sent_once_more(self):
        answer = json.dumps({"notices": [], "overlaps": []})
        for command in ("recap", "notices"):
            with self.subTest(command=command):
                port, seen = self.serve(answer.encode(), hang=1)
                code, out, err = self.run_command(port, command)
                self.assertEqual((code, out.strip(), err, len(seen)), (0, answer, "", 2))
        port, seen = self.serve(None)
        code, out, err = self.run_command(port, "recap")
        self.assertEqual((code, out, len(seen)), (1, "", 2))
        self.assertIn("sprint: ", err)


class ManagerContractTest(unittest.TestCase):
    def test_contract_prints_the_packaged_document_and_exits_0(self):
        got = run_sprint("contract")
        self.assertEqual((got.returncode, got.stdout, got.stderr),
                         (0, CONTRACT.read_text(encoding="utf-8"), ""))

    def test_the_contract_says_the_goal_ends_before_the_consoles_pictures_block(self):
        text = " ".join(CONTRACT.read_text().split())
        step = text.partition("1. Read the goal:")[2].partition(" 2. Ground yourself")[0]
        self.assertNotEqual(step, "")
        for needle in ("`" + manager.GOAL_PICTURES_HEADER + "`", "the last line",
                       "refuses a goal that holds it", "in the console's picture store",
                       "named by its SHA-256", "no other path",
                       "the text after the first `The goal: ` in your first prompt "
                       "that is not on a line beginning with `- `"):
            with self.subTest(needle):
                self.assertIn(needle, step)

    def test_the_contract_says_to_mark_a_look_change_when_cutting_issues(self):
        text = run_sprint("contract").stdout
        after = text.partition("## After approval\n")[2].partition("\n## ")[0]
        found = re.search(r"`(- \[ \] \[human\] before merge: [^`]*)`", after)
        self.assertIsNotNone(found)
        marker = found.group(1)
        self.assertEqual(
            marker, "- [ ] [human] before merge: <what the owner looks at>"
                    " \u2014 measured: <who judges, where>")
        self.assertEqual(look_marker.read_look(marker).covers,
                         ("<what the owner looks at>",))
        item = next(line for line in after.split("\n") if line.startswith("3. "))
        item = " ".join(item.split())
        self.assertIn("`to-issues`", item)
        self.assertIn("Mark each slice that changes the look, a grant, the guard, a run's lifecycle "
                      "or what the owner is asked", item)

    def test_the_contract_says_how_to_declare_a_live_fault_and_where_scope_changes_go(self):
        text = run_sprint("contract").stdout
        flat = " ".join(text.split())
        section = flat.partition("## A live fault ")[2].partition(" ## ")[0]
        after = flat.partition("## After approval ")[2].partition(" ## ")[0]
        self.assertEqual(text.count("\n## A live fault\n"), 1)
        self.assertLess(text.index("## Questions"), text.index("## A live fault"))
        self.assertLess(text.index("## A live fault"), text.index("## Notices"))
        for needle in (
                "`sprint live-fault --fault-file -`", "`issue`", "`observed`", "`when`",
                "`proven`", "your latest report names", "needs no go-ahead",
                "never ask the owner about it", "`sprint: live fault <id> declared`",
                sprints.FAULT_MEMBER.format(member="<member>"), sprints.FAULT_NOT_OURS,
                sprints.FAULT_TWICE, "the owner may withdraw it there", "`sprint recap`",
                "`live_faults`",
                "scope changes go to the follow-up issue, never into the fix",
                '`"live_fault": true`'):
            with self.subTest(needle=needle):
                self.assertIn(needle, section)
        self.assertIn("it goes to the follow-up issue, as A live fault says", after)

    def test_the_contract_says_what_to_do_on_an_awaiting_look_stop(self):
        text = run_sprint("contract").stdout
        self.assertIn("\n## A look before merge\n", text)
        self.assertLess(text.index("## Reporting"), text.index("## A look before merge"))
        self.assertLess(text.index("## A look before merge"), text.index("## Questions"))
        section = " ".join(
            text.partition("## A look before merge\n")[2].partition("\n## ")[0].split())
        for needle in (
                "awaiting look", "stage `landing`", "`inbox`", "no issue number",
                "before and after pictures of the pull request's head", "`sprint ask`",
                '"pair": "before"', '"pair": "after"', "the same delivery's resume",
                "the full 40-hex sha of the head the pictures show",
                "the id of the `answer` message as `sprint inbox` printed it",
                "The console records the `approve`, `fix` and `changes` answers itself",
                "approve for that head",
                "changes with the owner's own words", "Never merge it any other way"):
            with self.subTest(needle):
                self.assertIn(needle, section)
        self.assertLess(section.index("Report it"), section.index("`sprint ask`"))
        self.assertLess(section.index("`sprint ask`"),
                        section.index("the same delivery's resume"))

    def test_the_contract_says_a_look_card_names_its_look_and_the_console_records_it(self):
        text = run_sprint("contract").stdout
        section = " ".join(
            text.partition("## A look before merge\n")[2].partition("\n## ")[0].split())
        for needle in ("`look`", "`issue`", "`pr`", "`head`", "`approve`",
                       "The console records the `approve`, `fix` and `changes` answers itself",
                       "never record an approval yourself",
                       "an approve with the owner's words beside it is refused",
                       "If the pull request moved, nothing is recorded",
                       "replace the open card at once with `replaces`",
                       "A look card opened without `look` records nothing",
                       "open a fresh one for that head with `look`",
                       "a `look-moved` message in `sprint inbox`", "with no `replaces`",
                       "never one of the `needs_words` options"):
            with self.subTest(needle):
                self.assertIn(needle, section)
        self.assertNotIn("The resume records the approval", section)

    def test_the_contract_lets_a_live_bound_stop_name_the_ordinary_delivery_the_look_forbids(self):
        text = " ".join(CONTRACT.read_text(encoding="utf-8").split())
        look = text.partition("## A look before merge")[2].partition("## Questions")[0]
        self.assertIn("never start another delivery of the issue (the one exception is the ordinary "
                      "delivery that a live-fault delivery's stop at `live-bound` names", look)
        fault = text.partition("## A live fault")[2].partition("## Notices")[0]
        self.assertIn("A fix or changes answer at that delivery's look stops it at `live-bound` too: "
                      "start the ordinary delivery its reason names, and give the head it opens a look "
                      "card of its own", fault)

    def test_the_contract_requires_owner_only_on_a_go_ahead_and_leaves_a_design_choice_to_the_starter(self):
        text = " ".join(CONTRACT.read_text(encoding="utf-8").split())
        (line,) = [part for part in text.split("- `") if part.startswith("owner_only`")]
        for action in ("run a release", "run a production step", "spend money",
                       "escalate a permission"):
            with self.subTest(action):
                self.assertIn(action, line)
        self.assertIn("required `true` on a question whose answer is itself the go-ahead for an "
                      "action", line)
        self.assertIn("A question that only chooses what to build is not a go-ahead, "
                      "even when the thing built is for production", line)
        self.assertIn("`owner_only` marks a go-ahead, which the starter of the sprint may give",
                      line)
        self.assertNotIn("a colleague who started the sprint cannot answer it", line)
        self.assertNotIn("asks for a release, paid or production decision", line)
        self.assertNotIn("another sprint's claim", line)

    def test_the_contract_says_only_an_approved_release_card_approves_a_release(self):
        text = " ".join(CONTRACT.read_text(encoding="utf-8").split())
        self.assertIn("Only an approved release card approves a release, and the lead posts that "
                      "card", text)
        self.assertIn("the owner's answer to a `sprint ask`, owner-only or not, never does", text)

    def test_the_contract_offers_consequential_as_an_optional_mark(self):
        text = " ".join(CONTRACT.read_text(encoding="utf-8").split())
        (line,) = [part for part in text.split("- `") if part.startswith("consequential`")]
        for phrase in ("optional", "opens with no option picked",
                       "Without it, a card that is not a look card opens with your recommended "
                       "option picked, as before",
                       "A look card is consequential without it"):
            with self.subTest(phrase):
                self.assertIn(phrase, line)
        r = text.index("- `replaces`")
        c = text.index("- `consequential`")
        self.assertLess(r, c)
        self.assertLess(c, text.index("- `pictures`", r))

    def test_the_contract_splits_the_starters_design_choices_from_the_owners_go_aheads(self):
        text = " ".join(CONTRACT.read_text(encoding="utf-8").split())
        self.assertIn("2. Bring every real choice in one round, everything at once, each answer that "
                      "is a matter of taste named in `context`, each on one card, a go-ahead "
                      "(see `owner_only`) included:", text)
        self.assertNotIn("a design choice for the sprint's starter to answer and a go-ahead", text)
        self.assertNotIn("Bring every real choice, one only the owner can make", text)

    def test_the_contract_tells_a_manager_to_attach_unpaired_pictures_to_a_design_choice(self):
        text = " ".join(CONTRACT.read_text(encoding="utf-8").split())
        self.assertIn("Mark the two pictures of a look before merge `pair` `before` and `after`; "
                      "the pictures of any other question carry no `pair`.", text)
        self.assertNotIn("a colleague who started the sprint cannot answer it", text)

    def test_the_contract_does_not_say_the_owner_stated_every_goal(self):
        text = " ".join(CONTRACT.read_text(encoding="utf-8").split())
        self.assertNotIn("one goal the owner stated", text)
        self.assertIn("one goal stated on the console", text)

    def test_the_inbox_help_names_a_colleague_s_message(self):
        listing = " ".join(run_sprint("--help").stdout.split())
        self.assertIn("print the unread messages to the sprint, the owner's and a colleague's",
                      listing)
        self.assertNotIn("print the owner's unread messages", listing)

    def test_the_contract_says_how_a_question_carries_pictures(self):
        text = CONTRACT.read_text(encoding="utf-8")
        for needle in ("pictures", "file", "line", "before", "after", "8", "140"):
            with self.subTest(needle):
                self.assertIn(needle, text)

    def test_the_contract_says_how_a_brief_and_a_report_carry_pictures(self):
        text = CONTRACT.read_text(encoding="utf-8")
        brief = text.partition("## Drafting the brief")[2].partition("\n## ")[0]
        for needle in ("`pictures`", "file", "line", "8", "140", "before", "after",
                       "named by nothing", "Reports and questions take the same list"):
            with self.subTest(needle=needle):
                self.assertIn(needle, brief)
        for heading in ("## Reporting", "## Questions"):  # the format is stated once, in the brief's step 3
            section = text.partition(heading)[2].partition("\n## ")[0]
            for needle in ("`pictures`", "in the format of Drafting the brief step 3"):
                with self.subTest(heading=heading, needle=needle):
                    self.assertIn(needle, section)

    def test_the_contract_says_a_refused_merge_goes_in_the_status_line_and_is_never_a_question(self):
        text = run_sprint("contract").stdout
        reporting = " ".join(text.partition("## Reporting\n")[2].partition("\n## ")[0].split())
        questions = " ".join(text.partition("## Questions\n")[2].partition("\n## ")[0].split())
        for needle in (
            "send a report at once whose `status` starts with `merge refused: ` followed by"
            " the guard's reason in plain words",
            "Never send a `sprint ask` question about it and never list its issue in `inbox`",
            "Keep that start on each later report while the merge stays refused, because a"
            " report without it clears the line",
        ):
            with self.subTest(needle):
                self.assertIn(needle, reporting)
        self.assertIn("A merge the guard refuses is reported as Reporting says, never asked.", questions)
        self.assertEqual(
            sprints.refused_reason("merge refused: required checks are not green"),
            "required checks are not green")

    def test_the_contract_names_needs_words_and_the_owners_words(self):
        text = " ".join(CONTRACT.read_text().split())
        section = text.partition("## Questions")[2].partition(" ## ")[0]
        look = text.partition("## A look before merge")[2].partition(" ## ")[0]
        for needle in ("`needs_words`", "`words`"):
            with self.subTest(needle):
                self.assertIn(needle, section)
        self.assertIn("needs_words", look)

    def test_the_report_help_names_its_optional_pictures(self):
        self.assertIn("pictures:", run_sprint("report", "--help").stdout)

    def test_the_contract_says_how_to_post_list_and_withdraw_a_notice(self):
        text = " ".join(CONTRACT.read_text().split())
        self.assertIn("## Notices", text)
        self.assertLess(text.index("## Questions"), text.index("## Notices"))
        self.assertLess(text.index("## Notices"), text.index("## Ending"))
        section = text.partition("## Notices")[2].partition(" ## ")[0]
        for needle in ("sprint notice --notice-file -", "sprint notices",
                       "sprint withdraw-notice --notice <id>", "`claim`", "`heads-up`",
                       "`hand-off`", "280 characters", "200 characters", "140 characters",
                       "at most 5 open notices",
                       "information for the other sprints of this project and for the owner, "
                       "never the owner's permission or approval for anything, "
                       "and the console never refuses work because of a claim",
                       "heads-up from the owner",
                       "withdraw refused with `this notice has ended` is final",
                       "do not run `sprint withdraw-notice` for it again"):
            with self.subTest(needle):
                self.assertIn(needle, section)

    def test_the_contract_says_to_check_claims_and_never_take_a_notice_as_permission(self):
        text = " ".join(CONTRACT.read_text().split())

        def section(name):
            return text.partition("## " + name)[2].partition(" ## ")[0]

        wanted = {
            "Notices": ("Check each slice against the open claims of other sprints",
                        "Only an overlap the rule cannot settle goes to the owner",
                        "never the owner's permission or approval",
                        "`claim`, posted when you start a slice", "`heads-up`, posted before you change",
                        "`hand-off`, posted when you leave work",
                        "Withdraw a notice", "as soon as it no longer holds",
                        "`hand-off for you`", "Your own notices are left out",
                        "Open notices of the other sprints of this project"),
            "Every turn": ("open notices",),
            "After approval": ("open claim",
                               "Notices orders it; no card asks about it"),
            "Drafting the brief": ("the text after the first `The goal: ` in your first prompt "
                                   "that is not on a line beginning with `- `",),
        }
        for name, needles in wanted.items():
            for needle in needles:
                with self.subTest(name, needle=needle):
                    self.assertIn(needle, section(name))
        self.assertEqual(text.count("## Notices"), 1)
        self.assertNotIn("for the owner's answer when this sprint asks",
                         section("After approval"))

    def test_the_contract_states_the_four_claim_rules(self):
        text = " ".join(CONTRACT.read_text(encoding="utf-8").split())
        section = text.partition("## Notices")[2].partition(" ## ")[0]
        for needle in ("names files or a narrow path, never a whole folder tree",
                       "ends when its slice lands",
                       "check the work already in delivery", "never claim over it",
                       "`in-progress`",
                       "a fix of a live fault outranks a feature",
                       "otherwise the earlier-started slice lands first",
                       "the slice that lands second rebases", "no question card",
                       "Only an overlap the rule cannot settle goes to the owner",
                       "as one line on the owner's page, never a card",
                       "Neither sprint sends a `sprint ask` card about it",
                       "`issue`", "`live_fault`", "`overlaps`"):
            with self.subTest(needle):
                self.assertIn(needle, section)
        self.assertNotIn("the later slice rebases", section)
        self.assertNotIn("`asks`", section)
        self.assertNotIn("ask the owner which lands first", section)
        self.assertNotIn('"owner_only": true', section)

    def test_contract_sends_no_request(self):
        out = StringIO()
        refused = AssertionError("sprint contract opened a connection")
        with mock.patch.object(sprint.http.client, "HTTPConnection", side_effect=refused), \
                mock.patch.dict(os.environ, clear=False) as environ, redirect_stdout(out):
            environ.pop(manager.ID_ENV, None)
            environ.pop(manager.SECRET_ENV, None)
            code = sprint.main(["contract"])
        self.assertEqual((code, out.getvalue()), (0, CONTRACT.read_text(encoding="utf-8")))

    def test_contract_takes_no_sprint_secret_or_port(self):
        for args in (("--sprint", "a" * 16), ("--secret-file", "x"), ("--port", "1")):
            with self.subTest(args=args):
                got = run_sprint("contract", *args)
                self.assertEqual((got.returncode, got.stdout), (2, ""))
                self.assertIn("unrecognized arguments", got.stderr)

    def test_the_package_ships_the_contract(self):
        config = tomllib.loads((REPO_ROOT / "python/pyproject.toml").read_text(encoding="utf-8"))
        shipped = config["tool"]["setuptools"]["package-data"]["agent_tools.console"]
        self.assertIn(CONTRACT.name, shipped)

    def test_the_contract_shows_its_send_command_and_never_handles_the_secret(self):
        text = CONTRACT.read_text(encoding="utf-8")
        self.assertIn("`sprint brief --brief-file -`", text)
        self.assertIn("`sprint contract`", text)
        for forbidden in ("--secret-file", "CONSOLE_SPRINT_SECRET", "bindings."):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, text)

    def test_the_contract_brings_real_choices_in_one_round(self):
        text = CONTRACT.read_text(encoding="utf-8")
        questions = text.partition("## Questions")[2].partition("\n## ")[0]
        self.assertTrue(questions)
        for needle in ("`sprint ask --round-file -`", "reversible", "may I proceed", "one round",
                       "two to four", "`blocks`", "`recommended`", '`"blocker": true`',
                       "kind `answer`"):
            with self.subTest(needle=needle):
                self.assertIn(needle, questions)
        self.assertNotIn("a round of questions is already open", questions)
        self.assertIn("`answer`", text.partition("## Every turn")[2].partition("\n## ")[0])

    def test_the_contract_says_to_replace_a_question_rather_than_ask_it_again(self):
        text = CONTRACT.read_text(encoding="utf-8")
        questions = " ".join(text.partition("## Questions")[2].partition("\n## ")[0].split())
        for needle in ("`replaces`", '`"replaces": {"round": <id>, "index": <n>}`',
                       "never ask it again", "`sprint withdraw-question --round <id> --index <n>`",
                       "counts from 0", "the owner sees one card",
                       "the manager took this question back",
                       "A new round adds its questions while earlier ones are open",
                       "Open questions stay as they are, with their first-asked time, "
                       "and are never carried again",
                       "A round repeating an open question word for word is refused "
                       "with the reason",
                       "marks only a question that stops all work",
                       "`replaces` is only for a question that changes",
                       "A replacing question keeps the waiting time of the question it replaces",
                       "are never carried again unchanged in a later round, in any form: "
                       "neither as a new question nor with `replaces`",
                       "A `replaces` that changes nothing is refused with the reason"):
            with self.subTest(needle=needle):
                self.assertIn(needle, questions)
        for gone in ("or re-ask it with `replaces` as item 4 says",
                     "one open round at a time", "a round of questions is already open",
                     "until every question of it is answered or taken back",
                     "until every question of it is answered, another round",
                     "a replacement round is still refused",
                     "replaces every one of them still open",
                     "item 3's rule still applies"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, questions)

    def test_the_contract_states_the_title_ask_context_and_option_limits(self):
        text = CONTRACT.read_text(encoding="utf-8")
        drafting = " ".join(text.partition("## Drafting the brief")[2].partition("\n## ")[0].split())
        questions = " ".join(text.partition("## Questions")[2].partition("\n## ")[0].split())
        for needle in ("`title`", f"at most {sprints.MAX_TITLE_CHARS} characters",
                       sprints.TITLE_TOO_LONG, "six parts"):
            with self.subTest(section="drafting", needle=needle):
                self.assertIn(needle, drafting)
        for needle in ("`context`", f"at most {sprints.MAX_ASK_CHARS} characters",
                       f"at most {sprints.MAX_CONTEXT_CHARS} characters",
                       f"at most {sprints.MAX_OPTION_CHARS} characters", "put the cause and the evidence in `context`",
                       sprints.ASK_TOO_LONG.format(n=1).split(":")[0]):
            with self.subTest(section="questions", needle=needle):
                self.assertIn(needle, questions)

    def test_the_contract_documents_the_four_optional_card_parts(self):
        text = CONTRACT.read_text(encoding="utf-8")
        questions = " ".join(text.partition("## Questions")[2].partition("\n## ")[0].split())
        (item,) = [part for part in questions.split(" - ") if part.startswith("`what`, `why_you`, `steps` and `after`")]
        self.assertRegex(item, r"^`what`, `why_you`, `steps` and `after`: four optional parts")
        # what, why_you and after are named in that order, each with its limit; steps follows with its own.
        self.assertIn(f"each one line of at most {sprints.MAX_WHAT_CHARS}, {sprints.MAX_WHY_YOU_CHARS} "
                      f"and {sprints.MAX_AFTER_CHARS} characters, and `steps` (what the owner does), "
                      f"at most {sprints.MAX_STEPS_CHARS}", item)
        self.assertIn("No steps given: ask the manager", questions)
        self.assertIn("fills", questions)
        for needle in ("Every question carries its `steps`", "A question sent without them is taken, but `sprint ask` prints a `has no steps` warning",
                       "send the question again at once with its steps and `replaces`"):
            with self.subTest(needle=needle):
                self.assertIn(needle, item)
        self.assertNotIn("on every card that asks the owner to do more than pick an option", item)
        self.assertIn('"recommended": ..., "steps": ...}]}', questions)  # the round template shows steps

    def test_the_contract_says_what_follows_an_approval(self):
        text = CONTRACT.read_text(encoding="utf-8")
        for needle in ("`sprint inbox`", "Start every turn",
                       "`sprint reply --message <id> --reply-file -`", "`sprint contract`",
                       "one tracker milestone", "`to-issues`", "`engine deliver <issue>`",
                       "`sprint report --report-file -`", "new brief", "approved"):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)
        self.assertNotIn("is not part of the contract yet", text)
        for needle in ("`sprint: <n> messages, end of inbox`", "counts as read only once the command has written all of it",
                       "A cut read ends with `sprint: inbox output was cut; nothing confirmed` on stderr and exit 1: run `sprint inbox` again",
                       "do not act again on a message whose id you already acted on or replied to",
                       "read that file in full and do not run `sprint inbox` again",
                       "never pipe `sprint inbox` into a reader that keeps only part"):
            with self.subTest(inbox=needle):
                self.assertIn(needle, text)
        after = text.partition("## After approval")[2]
        self.assertTrue(after)
        for needle in ("cut no issues", "`sprint status`", "`withdrawn`",
                       "this sprint is not open", "secret refused", "no tracker action"):
            with self.subTest(section=needle):
                self.assertIn(needle, after)


    def test_the_contract_says_not_to_act_twice_and_to_read_saved_output_in_full(self):
        text = CONTRACT.read_text(encoding="utf-8")
        for needle in ("`repeat`", "do not act again on a message whose id you already acted on or replied to",
                       "read that file in full and do not run `sprint inbox` again",
                       "`sprint: inbox output was cut; nothing confirmed`",
                       "(`repeat` may go with it)",
                       "wait for the console to restart and run `sprint inbox` again"):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)
        self.assertNotIn("output without the end line was cut", text)
        self.assertNotIn("so check for the end line", text)

    def test_the_contract_says_how_a_sprint_ends(self):
        text = CONTRACT.read_text(encoding="utf-8")
        after = text.partition("## Ending")[2]
        self.assertTrue(after)
        for needle in ("`sprint close --closing-file -`", '"summary"', '"differently"',
                       '"landed"', '"held"', '"dropped"', "mid-merge", "start nothing new",
                       "`stop`", "an issue of this sprint is neither landed nor dropped",
                       "no tracker action", "what you would do differently"):
            with self.subTest(needle=needle):
                self.assertIn(needle, after)
        self.assertNotIn("what went differently", after)

    def test_the_contract_and_the_help_name_every_member_the_console_requires(self):
        text = run_sprint("contract").stdout
        reporting = text.partition("## Reporting")[2].partition("\n## ")[0]
        ending = text.partition("## Ending")[2]
        for command, section, members in (
                ("report", reporting, sprints.REPORT_MEMBERS),
                ("close", ending, sprints.CLOSING_MEMBERS)):
            helped = run_sprint(command, "--help").stdout
            for member in members:
                for where, shown in (("contract", section), ("help", helped)):
                    with self.subTest(command=command, member=member, where=where):
                        self.assertIn(f"`{member}`" if where == "contract" else f"{member}:",
                                      shown)
        limit = f"{sprints.MAX_LINE_CHARS} characters"
        for where, shown in (("contract", ending), ("help", run_sprint("close", "--help").stdout)):
            with self.subTest(where=where, limit=limit):
                self.assertIn(f"first line is at most {limit}", " ".join(shown.split()))
        for phase in sprints.REPORT_PHASES:
            self.assertIn(f"`{phase}`", reporting)
            self.assertIn(phase, run_sprint("report", "--help").stdout)
        for stage in sprints.REPORT_STAGES:
            self.assertIn(stage, run_sprint("report", "--help").stdout)

    def test_the_contract_and_the_help_name_the_wait_and_pause_members(self):
        reporting = run_sprint("contract").stdout.partition("## Reporting")[2].partition("\n## ")[0]
        helped = run_sprint("report", "--help").stdout
        for member in sprints.REPORT_OPTIONAL:
            with self.subTest(member=member):
                self.assertIn(f"`{member}`", reporting)
                self.assertIn(f"{member}:", helped)
        limit = f"{sprints.MAX_WAIT_HOURS} hours"
        self.assertIn(limit, " ".join(reporting.split()))
        self.assertIn(limit, " ".join(helped.split()))

GREEN = "gh pr merge 7 --repo o/r --merge --match-head-commit " + "b" * 40 + " --delete-branch"


class PermitCommandTest(unittest.TestCase):
    """`sprint permit` is a PreToolUse and PostToolUse hook that asks the console and prints its verdict (#1377)."""

    ENV = {manager.ID_ENV: "a" * 16, manager.SECRET_ENV: "secret"}

    def run_permit(self, stdin, reply=None, *flags):
        sent, out = [], StringIO()

        def fake(port, method, path, body=None, headers=None):
            sent.append((port, method, path, json.loads(body)))
            if isinstance(reply, sprint.Refused):
                raise reply
            return reply

        with mock.patch.object(sprint, "ask", side_effect=fake), \
                mock.patch.dict(os.environ, self.ENV), \
                mock.patch.object(sys, "stdin", StringIO(stdin)), redirect_stdout(out), \
                redirect_stderr(StringIO()):
            code = sprint.main(["permit", *flags])
        return code, out.getvalue(), sent

    @staticmethod
    def hook(command=GREEN, **change):
        return json.dumps({"session_id": "s-1", "tool_use_id": "t-1", "tool_name": "Bash",
                           "tool_input": {"command": command}, **change})

    @staticmethod
    def decision(decision, reason=""):
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                       "permissionDecision": decision,
                                       "permissionDecisionReason": reason}}

    def test_permit_prints_the_consoles_decision(self):
        reply = json.dumps({"decision": "allow", "reason": ""})
        code, out, sent = self.run_permit(self.hook(), reply)
        self.assertEqual((code, json.loads(out)), (0, self.decision("allow")))
        self.assertEqual(len(out.splitlines()), 1)
        ((port, method, path, body),) = sent
        self.assertEqual((method, path), ("POST", service.PERMIT_PATH))
        self.assertEqual(body, {"sprint_id": "a" * 16, "secret": "secret", "phase": "judge",
                                "session_id": "s-1", "tool_use_id": "t-1", "command": GREEN})
        reply = json.dumps({"decision": "deny", "reason": "no"})
        code, out, _ = self.run_permit(self.hook(), reply)
        self.assertEqual((code, json.loads(out)), (0, self.decision("deny", "no")))

    def test_permit_prints_nothing_when_the_console_gives_no_decision(self):
        code, out, sent = self.run_permit(
            self.hook(), json.dumps({"decision": None, "reason": ""}))
        self.assertEqual((code, out, len(sent)), (0, "", 1))

    def test_permit_denies_when_the_console_cannot_answer(self):
        for name, reply in (("unreachable", sprint.Refused("sprint: console unreachable on x")),
                            ("refused", sprint.Refused("sprint: refused 403: secret refused")),
                            ("not json", "nope"), ("not an object", "[]"),
                            ("unknown decision", json.dumps({"decision": "ask", "reason": ""})),
                            ("no reason", json.dumps({"decision": "allow"}))):
            with self.subTest(name):
                code, out, _ = self.run_permit(self.hook(), reply)
                self.assertEqual(code, 0)
                hook = json.loads(out)["hookSpecificOutput"]
                self.assertEqual(hook["permissionDecision"], "deny")
                self.assertTrue(hook["permissionDecisionReason"].startswith(
                    "the console could not judge this command: "), hook)

    def test_permit_denies_a_bad_hook_input(self):
        for name, stdin in (("not json", "not json"), ("an array", "[]"),
                            ("no session", json.dumps({"tool_input": {"command": GREEN}})),
                            ("a numeric session", self.hook(session_id=3)),
                            ("no tool input", json.dumps({"session_id": "s-1"})),
                            ("no command", json.dumps({"session_id": "s-1", "tool_input": {}})),
                            ("a list command", self.hook(["gh"]))):
            with self.subTest(name):
                code, out, sent = self.run_permit(stdin)
                self.assertEqual((code, sent), (0, []))
                hook = json.loads(out)["hookSpecificOutput"]
                self.assertEqual(hook["permissionDecision"], "deny")
                self.assertTrue(hook["permissionDecisionReason"].startswith(
                    "the console could not judge this command: "))

    def test_permit_denies_a_judged_command_that_names_no_tool_call(self):
        for stdin in (self.hook(tool_use_id=None), self.hook(tool_use_id=""), self.hook(tool_use_id=3),
                      json.dumps({"session_id": "s-1", "tool_input": {"command": GREEN}})):
            with self.subTest(stdin=stdin[:40]):
                code, out, sent = self.run_permit(stdin)
                self.assertEqual((code, sent), (0, []))
                hook = json.loads(out)["hookSpecificOutput"]
                self.assertEqual(hook["permissionDecision"], "deny")
                self.assertIn("tool_use_id", hook["permissionDecisionReason"])
        self.assertEqual(self.run_permit(self.hook("git status", tool_use_id=None), "{}"), (0, "", []))

    def test_permit_denies_without_a_sprint_or_secret(self):
        with mock.patch.dict(os.environ, {}, clear=False) as environ:
            environ.pop(manager.ID_ENV, None)
            environ.pop(manager.SECRET_ENV, None)
            out = StringIO()
            with mock.patch.object(sys, "stdin", StringIO(self.hook())), redirect_stdout(out):
                code = sprint.main(["permit"])
        self.assertEqual(code, 0)
        hook = json.loads(out.getvalue())["hookSpecificOutput"]
        self.assertEqual(hook["permissionDecision"], "deny")

    def test_permit_landed_posts_and_prints_nothing(self):
        code, out, sent = self.run_permit(self.hook(), json.dumps({"recorded": True}), "--landed")
        self.assertEqual((code, out), (0, ""))
        ((_, _, path, body),) = sent
        self.assertEqual((path, body["phase"], body["command"]), (service.PERMIT_PATH, "landed", GREEN))

    def test_permit_landed_prints_nothing_in_every_case(self):
        for stdin, reply in ((self.hook(), sprint.Refused("sprint: console unreachable")),
                             (self.hook(), "nope"), ("not json", None),
                             (self.hook("npm test"), None)):
            with self.subTest(stdin=stdin[:20]):
                code, out, _ = self.run_permit(stdin, reply, "--landed")
                self.assertEqual((code, out), (0, ""))


class PromptCommandTest(unittest.TestCase):
    """`sprint permit --prompt` holds a manager's Bash prompt for the owner's answer on the console (#1424)."""

    ENV = {manager.ID_ENV: "a" * 16, manager.SECRET_ENV: "secret"}
    ASKED = {"prompt": 7, "state": "open"}

    @staticmethod
    def hook(**change):
        document = {"session_id": "s-1", "tool_name": "Bash",
                    "tool_input": {"command": "git worktree add ../w", "description": "Create it"}}
        return json.dumps({**document, **change})

    @staticmethod
    def honest(reply, request, secret="secret", nonce=None):
        """`reply` with the `mac` the console gives it for `request` (or for `nonce`), when it has a prompt and a state."""
        if not isinstance(reply, dict) or not {"prompt", "state"} <= set(reply):
            return reply
        return {**reply, "mac": prompt_card.reply_mac(
            secret, request["sprint_id"], nonce or request["nonce"], reply["prompt"], reply["state"])}

    @staticmethod
    def state(word, prompt=7):
        return {"prompt": prompt, "state": word}

    def run_prompt(self, stdin, replies, times=(0,), env=None, signer=None):
        """The exit code, the printed text, the requests `(path, body)` and the sleeps.

        Each request is checked to carry no secret and the `auth` of its other members under the
        sprint's secret, then kept without its `nonce` and `auth` (the nonces are in `self.nonces`,
        the byte lengths in `self.lengths`). Each reply that has a prompt and a state is sent with
        the console's honest `mac` for that request's nonce, which `signer` (a function of the
        reply and the request, returning what is sent) may replace."""
        sent, slept, out = [], [], StringIO()
        queue, ticks = list(replies), list(times)
        self.nonces, self.lengths = [], []

        honest = self.honest

        def fake(port, method, path, body=None, headers=None):
            request = json.loads(body)
            self.assertNotIn("secret", request)
            self.assertEqual(request["auth"], prompt_card.request_auth(
                "secret", prompt_card.signed_bytes(request)))
            self.assertRegex(request["nonce"], "^[0-9a-f]{32}$")
            self.nonces.append(request["nonce"])
            self.lengths.append(len(body))
            sent.append((path, {k: v for k, v in request.items() if k not in ("nonce", "auth")}))
            reply = queue.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return json.dumps((signer or honest)(reply, request))

        def clock():
            return ticks.pop(0) if len(ticks) > 1 else ticks[0]

        environment = dict(self.ENV if env is None else env)
        with mock.patch.object(sprint, "ask", side_effect=fake), \
                mock.patch.dict(os.environ, environment), \
                mock.patch.object(sys, "stdin", StringIO(stdin)), redirect_stdout(out):
            for name in (manager.ID_ENV, manager.SECRET_ENV, manager.ROOT_ENV):
                if name not in environment:
                    os.environ.pop(name, None)
            args = sprint.build_parser().parse_args(["permit", "--prompt"])
            code = sprint.run_prompt(args, clock=clock, sleep=slept.append)
        return code, out.getvalue(), sent, slept

    def test_an_allowed_prompt_prints_the_allow_decision(self):
        code, out, sent, slept = self.run_prompt(
            self.hook(), [self.ASKED, self.state("open"), self.state("allowed")])
        self.assertEqual((code, out), (0, prompt_card.hook_output("allow") + "\n"))
        self.assertEqual([path for path, _ in sent], [prompt_card.ASK_PATH] * 3)
        self.assertEqual(sent[0][1], {
            "sprint_id": "a" * 16, "phase": "ask", "session_id": "s-1",
            "command": "git worktree add ../w", "description": "Create it"})
        for _, body in sent[1:]:
            self.assertEqual(body, {"sprint_id": "a" * 16, "phase": "wait",
                                    "session_id": "s-1", "prompt": 7})
        self.assertEqual(slept, [prompt_card.POLL_SECONDS])

    def test_the_ask_carries_a_description_only_when_it_is_a_string(self):
        stdin = self.hook(tool_input={"command": "ls", "description": 3})
        _, _, sent, _ = self.run_prompt(stdin, [self.ASKED, self.state("allowed")])
        self.assertNotIn("description", sent[0][1])

    def test_a_refused_or_closed_prompt_prints_its_deny(self):
        for word, text in (("refused", prompt_card.OWNER_REFUSED_TEXT),
                           ("closed", prompt_card.EXPIRED_TEXT)):
            with self.subTest(word):
                code, out, sent, _ = self.run_prompt(self.hook(), [self.ASKED, self.state(word)])
                self.assertEqual((code, out), (0, prompt_card.hook_output("deny", text) + "\n"))
                self.assertEqual(len(sent), 2)

    def test_a_failed_wait_is_polled_again(self):
        code, out, _, slept = self.run_prompt(
            self.hook(), [self.ASKED, sprint.Refused("sprint: console unreachable"),
                          {"prompt": "x"}, self.state("allowed")])
        self.assertEqual(out, prompt_card.hook_output("allow") + "\n")
        self.assertEqual(slept, [prompt_card.POLL_SECONDS] * 2)

    def test_the_hold_ends_with_a_close_and_its_answer(self):
        over = prompt_card.HOLD_SECONDS
        cases = ((self.state("closed"), prompt_card.hook_output("deny", prompt_card.EXPIRED_TEXT)),
                 (self.state("allowed"), prompt_card.hook_output("allow")),
                 (self.state("refused"),
                  prompt_card.hook_output("deny", prompt_card.OWNER_REFUSED_TEXT)),
                 (self.state("open"), prompt_card.hook_output("deny", prompt_card.EXPIRED_TEXT)),
                 ({"nonsense": 1}, prompt_card.hook_output("deny", prompt_card.EXPIRED_TEXT)),
                 (sprint.Refused("sprint: console unreachable"),
                  prompt_card.hook_output("deny", prompt_card.EXPIRED_TEXT)))
        for reply, expected in cases:
            with self.subTest(reply=str(reply)):
                code, out, sent, slept = self.run_prompt(
                    self.hook(), [self.ASKED, self.state("open"), reply], times=[0, 0, over])
                self.assertEqual((code, out), (0, expected + "\n"))
                self.assertEqual([body["phase"] for _, body in sent], ["ask", "wait", "close"])
                self.assertEqual(sent[-1][1]["prompt"], 7)
                self.assertEqual(slept, [prompt_card.POLL_SECONDS])

    def test_anything_but_a_bash_command_is_refused_at_once(self):
        refusal = prompt_card.hook_output("deny", manager.REFUSAL) + "\n"
        for name, stdin in (
                ("a question", self.hook(tool_name="AskUserQuestion")),
                ("a write", self.hook(tool_name="Write")),
                ("no command", self.hook(tool_input={})),
                ("an empty command", self.hook(tool_input={"command": ""})),
                ("a list command", self.hook(tool_input={"command": ["ls"]})),
                ("too long", self.hook(tool_input={
                    "command": "x" * (prompt_card.MAX_COMMAND_CHARS + 1)})),
                ("no session", json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}})),
                ("bad json", "not json"), ("an array", "[]")):
            with self.subTest(name):
                code, out, sent, _ = self.run_prompt(stdin, [])
                self.assertEqual((code, out, sent), (0, refusal, []))
        with self.subTest("no secret"):
            code, out, sent, _ = self.run_prompt(
                self.hook(), [], env={manager.ID_ENV: "a" * 16})
            self.assertEqual((code, out, sent), (0, refusal, []))
        with self.subTest("no sprint"):
            code, out, sent, _ = self.run_prompt(self.hook(), [], env={})
            self.assertEqual((code, out, sent), (0, refusal, []))
        for name, reply in (("unreachable", sprint.Refused("sprint: console unreachable")),
                            ("not a reply", {"nonsense": 1}),
                            ("a bool prompt", {"prompt": True, "state": "open"}),
                            ("no prompt", {"prompt": None, "state": "refused"})):
            with self.subTest(name):
                code, out, sent, slept = self.run_prompt(self.hook(), [reply])
                self.assertEqual((code, out, len(sent), slept), (0, refusal, 1, []))

    def test_a_reply_the_console_did_not_sign_decides_nothing(self):
        # R1: another account's listener on the port gets no secret (the fake checks every request
        # carries none) and its allow, however well shaped, is not honoured.
        refusal = prompt_card.hook_output("deny", manager.REFUSAL) + "\n"
        honest = self.honest

        def forged(request_phase, **how):
            """A signer that signs every reply honestly except those of `request_phase`, which get `how`."""
            def sign(reply, request):
                if request["phase"] != request_phase:
                    return honest(reply, request)
                if "mac" in how:
                    return {**reply, **how} if how["mac"] is not None else reply
                return honest(reply, request, **how)
            return sign

        forgeries = (("a wrong mac", {"mac": "0" * 64}), ("no mac", {"mac": None}),
                     ("a number for a mac", {"mac": 7}),
                     ("a mac of another secret", {"secret": "other"}),
                     ("a mac of another nonce", {"nonce": "0" * 32}))
        for name, how in forgeries:
            with self.subTest("the ask answered with " + name):
                code, out, sent, slept = self.run_prompt(
                    self.hook(), [self.ASKED, self.state("allowed")], signer=forged("ask", **how))
                self.assertEqual((code, out, len(sent), slept), (0, refusal, 1, []))
            with self.subTest("the wait answered with " + name):
                code, out, sent, slept = self.run_prompt(
                    self.hook(), [self.ASKED, self.state("allowed")], signer=forged("wait", **how))
                self.assertEqual((code, out, slept), (0, refusal, []))
                self.assertEqual([body["phase"] for _, body in sent], ["ask", "wait"])
            with self.subTest("the close answered with " + name):
                code, out, sent, _ = self.run_prompt(
                    self.hook(), [self.ASKED, self.state("open"), self.state("allowed")],
                    times=[0, 0, prompt_card.HOLD_SECONDS], signer=forged("close", **how))
                self.assertEqual((code, out), (0, refusal))
                self.assertEqual([body["phase"] for _, body in sent], ["ask", "wait", "close"])
        with self.subTest("a reply the console signed for an earlier request"):
            earlier = []

            def replay(reply, request):
                if request["phase"] == "ask":
                    earlier.append(honest(reply, request))
                    return earlier[0]
                return earlier[0]

            code, out, sent, _ = self.run_prompt(
                self.hook(), [self.state("allowed"), self.state("allowed")], signer=replay)
            self.assertEqual((code, out), (0, refusal))
            self.assertEqual([body["phase"] for _, body in sent], ["ask", "wait"])
        with self.subTest("fresh nonces"):
            self.run_prompt(self.hook(), [self.ASKED, self.state("open"), self.state("allowed")])
            self.assertEqual(len(self.nonces), 3)
            self.assertEqual(len(set(self.nonces)), 3)

    def test_a_reply_naming_another_prompt_decides_nothing(self):
        # R2: only the prompt the hook asked about may be allowed, refused or closed.
        code, out, sent, slept = self.run_prompt(
            self.hook(), [self.ASKED, self.state("allowed", prompt=8), self.state("allowed")])
        self.assertEqual((code, out), (0, prompt_card.hook_output("allow") + "\n"))
        self.assertEqual(len(sent), 3)
        self.assertEqual(slept, [prompt_card.POLL_SECONDS])
        expired = prompt_card.hook_output("deny", prompt_card.EXPIRED_TEXT) + "\n"
        over = prompt_card.HOLD_SECONDS
        for name, replies in (
                ("a wait", [self.ASKED, self.state("refused", prompt=8), self.state("closed")]),
                ("a close", [self.ASKED, self.state("open"), self.state("allowed", prompt=8)])):
            with self.subTest(name):
                code, out, sent, _ = self.run_prompt(self.hook(), replies, times=[0, 0, over])
                self.assertEqual(out, expired)
                self.assertEqual([body["phase"] for _, body in sent], ["ask", "wait", "close"])

    def test_a_command_of_the_longest_length_in_any_script_fits_the_requests_limit(self):
        # R4: json escapes each astral character to twelve bytes, and the console limits the whole body.
        for text in ("\U0001F600" * 6000, "\U0001F600" * prompt_card.MAX_COMMAND_CHARS,
                     "\u2028" * prompt_card.MAX_COMMAND_CHARS, "\x00" * prompt_card.MAX_COMMAND_CHARS):
            with self.subTest(len(text)):
                code, out, sent, _ = self.run_prompt(
                    self.hook(tool_input={"command": text, "description": "d" * 4000}),
                    [self.ASKED, self.state("allowed")])
                self.assertEqual(out, prompt_card.hook_output("allow") + "\n")
                self.assertEqual(sent[0][1]["command"], text)
                self.assertLessEqual(self.lengths[0], service.MAX_PROMPT_BYTES)

    def test_a_closure_the_console_made_is_not_told_as_ten_minutes_unanswered(self):
        # R7: a stopped sprint or an ended session closes the prompt at once; the manager is told that.
        ended = prompt_card.hook_output("deny", prompt_card.ENDED_TEXT) + "\n"
        self.assertNotEqual(prompt_card.ENDED_TEXT, prompt_card.EXPIRED_TEXT)
        self.assertNotIn("ten minutes", prompt_card.ENDED_TEXT)
        code, out, sent, _ = self.run_prompt(self.hook(), [self.ASKED, self.state("ended")])
        self.assertEqual((code, out, len(sent)), (0, ended, 2))
        code, out, _, _ = self.run_prompt(
            self.hook(), [self.ASKED, self.state("open"), self.state("ended")],
            times=[0, 0, prompt_card.HOLD_SECONDS])
        self.assertEqual(out, ended)

    def test_a_request_to_run_outside_the_sandbox_is_refused_and_no_card_is_raised(self):
        # C1: Allow once would approve the whole tool input, the exception included.
        refusal = prompt_card.hook_output("deny", prompt_card.SANDBOX_TEXT) + "\n"
        for flag in (True, "true", 1, "yes"):
            with self.subTest(flag):
                code, out, sent, _ = self.run_prompt(self.hook(tool_input={
                    "command": "./check.sh", "dangerouslyDisableSandbox": flag}), [])
                self.assertEqual((code, out, sent), (0, refusal, []))
        for flag in (False, None):
            with self.subTest(flag):
                code, out, sent, _ = self.run_prompt(self.hook(tool_input={
                    "command": "./check.sh", "dangerouslyDisableSandbox": flag}),
                    [self.ASKED, self.state("allowed")])
                self.assertEqual(out, prompt_card.hook_output("allow") + "\n")
        self.assertNotIn("terminal", prompt_card.SANDBOX_TEXT.lower())

    def test_the_command_starts_in_a_fresh_interpreter(self):
        environment = {k: v for k, v in os.environ.items()
                       if k not in (manager.ID_ENV, manager.SECRET_ENV)}
        done = subprocess.run(
            [sys.executable, "-m", "agent_tools.console.sprint", "permit", "--prompt"],
            input='{"tool_name": "Write"}', capture_output=True, text=True, timeout=30,
            env={**environment, "PYTHONPATH": str(REPO_ROOT / "python")})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, prompt_card.hook_output("deny", manager.REFUSAL) + "\n")


class CommandContractTest(unittest.TestCase):
    def test_the_command_table_names_the_module_and_its_docstring_states_the_contract(self):
        table = (REPO_ROOT / "lib/agent-tools.nix").read_text()
        self.assertIsNotNone(re.search(r'^\s*"sprint" = "console\.sprint";$', table, re.M))
        source = (REPO_ROOT / "python/agent_tools/console/sprint.py").read_text()
        docstring = ast.get_docstring(ast.parse(source))
        for name in ("sprint brief", "sprint status", "--sprint", "--secret-file",
                     "--brief-file", "--port", "POST /api/brief", "GET /api/sprint-status",
                     "exit 0", "exit 1", "exit 2", "printed nowhere", "sprint report", "--report-file",
                     "POST /api/report", "sprint contract", "sprint ask", "--round-file",
                     "POST /api/ask", "chosen", "round or reply file",
                     '"context": "<optional, at most 400 characters>"',
                     "six parts, `title` first", "sprint withdraw-question",
                     "POST /api/withdraw-question", "--index", "replaces",
                     "sprints.notice_block",
                     "sprint status [--sprint <id>] [--secret-file <path>] [--port N]"):
            self.assertIn(name, docstring)
        self.assertEqual(sprint.build_parser().prog, "sprint")


if __name__ == "__main__":
    unittest.main()
