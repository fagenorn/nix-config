"""The project question read as it runs (#2783): what the box shows of an answer, line by line.

Run: just agent-workflow-tests
"""

from __future__ import annotations

TIER = "fast"

import dataclasses
import json
import os
import sys
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.console import manager, project_question
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)
from .test_console_project_question import FAKE_CREDENTIALS

NOTE = project_question.WITHHELD_TEXT


class ShownLinesTest(unittest.TestCase):
    def test_a_secret_split_across_two_lines_is_shown_on_neither_and_withhold_is_unchanged(self):
        token = FAKE_CREDENTIALS["github"]
        assignment = FAKE_CREDENTIALS["assignment"]
        split = {
            "github token": (token[:20], token[20:]),
            "token assignment": (assignment[:9], assignment[9:]),
            "address": ("write to someone@", "example.org"),
        }
        for name, (first, second) in split.items():
            with self.subTest(split=name):
                text = f"Answer: before\n{first}\n{second}\nafter"
                # Neither half is a credential or an address alone, so the store keeps both, as it does today.
                self.assertEqual(project_question.withhold(text), (text, 0))
                expected = f"Answer: before\nafter\n{NOTE}"
                self.assertEqual(project_question.shown_text(text), expected)
                self.assertEqual(project_question.shown_text(project_question.withhold(text)[0]), expected)
                self.assertEqual(project_question.released_text(text.split("\n")), f"Answer: before\n{NOTE}")
                self.assertEqual(project_question.released_text(text.split("\n") + ["tail"]),
                                 f"Answer: before\nafter\n{NOTE}")
        # A join with a space between also counts: the assignment's value after a line break.
        self.assertEqual(project_question.shown_text("GH_TOKEN=\nabc123def456\nend"), f"end\n{NOTE}")

        lines = {**{name: f"why does {value} fail?" for name, value in FAKE_CREDENTIALS.items()},
                 "email": "ask someone@example.org"}
        self.assertEqual([n for n, _ in project_question.CREDENTIAL_SHAPES], list(FAKE_CREDENTIALS))
        for name, line in lines.items():
            with self.subTest(shape=name):
                text = f"before\n{line}\nafter"
                expected = f"before\nafter\n{NOTE}"
                self.assertEqual(project_question.withhold(text), (expected, 1))
                self.assertEqual(project_question.shown_text(text), expected)
                self.assertEqual(project_question.shown_text(project_question.withhold(text)[0]), expected)
                self.assertEqual(project_question.released_text(text.split("\n")), f"before\n{NOTE}")
                self.assertEqual(project_question.released_text(text.split("\n") + ["tail"]), expected)

    def test_a_half_whose_other_half_shares_its_line_with_a_withheld_shape_is_shown_on_neither(self):
        token = FAKE_CREDENTIALS["github"]
        text = "\n".join(["Here it is:", token[:20], f"{token[20:]} mail me at x@example.com", "Thanks."])
        expected = f"Here it is:\nThanks.\n{NOTE}"
        self.assertEqual(project_question.shown_text(text), expected)
        self.assertEqual(project_question.released_text(text.split("\n")), f"Here it is:\n{NOTE}")
        self.assertEqual(project_question.released_text([*text.split("\n"), "tail"]), f"Here it is:\nThanks.\n{NOTE}")
        # A line withheld on its own does not take its clean neighbours with it.
        self.assertEqual(project_question.shown_text("before\nask x@example.com\nafter"), f"before\nafter\n{NOTE}")

    def test_a_half_whose_other_half_shares_its_line_with_a_shape_of_the_same_kind_is_shown_on_neither(self):
        token = FAKE_CREDENTIALS["github"]
        cases = {
            "address beside an address": ("someone@", "example.org also y@z.com"),
            "token beside a token": (token[:20], f"{token[20:]} {token}"),
            "token assignment beside an address": ("note GH_TOKEN=", "abc123def456 mail x@example.com"),
        }
        for name, (first, second) in cases.items():
            with self.subTest(split=name):
                text = f"before\n{first}\n{second}\nafter"
                # The token beside a token ends its line, so 'after' goes too (the decision of 13 Dec 2026, issue 2818, below).
                expected = f"before\n{NOTE}" if name == "token beside a token" else f"before\nafter\n{NOTE}"
                self.assertEqual(project_question.shown_text(text), expected)
                self.assertEqual(project_question.released_text(text.split("\n")), f"before\n{NOTE}")
        # A line that ends in a whole address does not take the next line with it.
        self.assertEqual(project_question.shown_text("ask x@example.com\nafter"), f"after\n{NOTE}")
        # A line that ends in a whole credential takes the first word of the next line with it, because that word cannot be
        # told from the credential's tail. This rule was changed by the owner's decision of 13 Dec 2026, issue 2818: it
        # used to show 'after'. The test now withholds more.
        self.assertEqual(project_question.shown_text(f"why {token}\nafter"), NOTE)

    def test_a_line_that_ends_in_an_address_leaves_the_next_line_whole_when_it_starts_with_an_acronym(self):
        # The joined domain reads on into 'API' (a run of capitals), which is not a plain word, so the whole line used to go.
        for first, second in (("write to x@example.org", "API checks passed"), ("x@example.org", "OK done")):
            with self.subTest(second=second):
                self.assertEqual(project_question.shown_text(f"{first}\n{second}"), f"{second}\n{NOTE}")
        # An address cut over two lines is still withheld, whatever the second half starts with.
        self.assertEqual(project_question.shown_text("write to someone@\nexample.org\nafter"), f"after\n{NOTE}")

    def test_a_line_that_ends_in_an_address_leaves_the_next_line_whole_when_it_starts_with_a_mixed_case_word(self):
        # The joined domain reads on into 'GitHub' or 'iPhone', letters only, which is the next sentence and not an address's rest.
        for first, second in (("x@example.org", "GitHub checks passed"), ("write to x@example.org", "iPhone ok")):
            with self.subTest(second=second):
                self.assertEqual(project_question.shown_text(f"{first}\n{second}"), f"{second}\n{NOTE}")
        # The rest of an address with a digit or a dot in it is still the address's.
        self.assertEqual(project_question.shown_text("x@example.org\nGitHub2.com ok"), NOTE)

    def test_the_first_word_after_a_line_that_ends_in_a_credential_is_withheld_and_the_rest_of_that_line_shown(self):
        token = FAKE_CREDENTIALS["github"]
        slack = "xo" + "xb-1234567890-abcdefghij"
        cases = {
            "slack": (f"token {slack}", "klmnop here", "here", ("abcdefghij", "klmnop")),
            "github": (f"token {token}", "x9Zq there", "there", (token, "x9Zq")),
            "trailing white space": (f"token {slack}  ", "klmnop here", "here", ("abcdefghij", "klmnop")),
            "indented next line": (f"token {slack}", "   klmnop here", "here", ("abcdefghij", "klmnop")),
            "only the tail": (f"token {slack}", "klmnop", None, ("abcdefghij", "klmnop")),
        }
        for name, (first, second, rest, hidden) in cases.items():
            with self.subTest(case=name):
                text = f"before\n{first}\n{second}\nafter"
                expected = f"before\n{rest}\nafter\n{NOTE}" if rest else f"before\nafter\n{NOTE}"
                for drawn in (project_question.shown_text(text), project_question.shown_text(project_question.stored_text(text)),
                              project_question.stored_text(text), project_question.released_text(text.split("\n"), final=True)):
                    self.assertEqual(drawn, expected)
                    for word in hidden:
                        self.assertNotIn(word, drawn)

    def test_a_credential_that_ends_before_the_end_of_its_line_leaves_the_next_line_whole(self):
        slack = "xo" + "xb-1234567890-abcdefghij"
        for first in (f"why {slack}.", f"why {slack} ok", f"why {slack}, ok", f"{slack}) fine"):
            with self.subTest(first=first):
                text = f"before\n{first}\nafter"
                self.assertEqual(project_question.shown_text(text), f"before\nafter\n{NOTE}")
                self.assertEqual(project_question.stored_text(text), f"before\nafter\n{NOTE}")
                self.assertEqual(project_question.released_text(text.split("\n"), final=True), f"before\nafter\n{NOTE}")

    def test_a_credential_split_across_two_pieces_of_the_partial_stream_follows_the_rule_of_two_lines(self):
        slack = "xo" + "xb-1234567890-abcdefghij"
        records = Path("/var/console/project-question-settings/0123456789abcdef.records.json")
        for pieces, expected in {
            ("token ", f"{slack}\nklm", "nop here\nafter\n"): f"here\nafter\n{NOTE}",
            ("token ", f"{slack} ", "ok\nklmnop here\nafter\n"): f"klmnop here\nafter\n{NOTE}",
        }.items():
            with self.subTest(pieces=pieces):
                progress = project_question.Progress()
                for piece in pieces:
                    progress = project_question.progress_after(progress, _text(piece), (), records)
                progress = project_question.progress_after(
                    progress, json.dumps({"type": "result", "subtype": "success", "result": "".join(pieces)}), (), records)
                shown = project_question.progress_text(progress)
                self.assertEqual(shown, expected)

    def test_a_credential_split_after_a_prefix_that_is_already_one_is_shown_on_neither_half(self):
        slack, github = FAKE_CREDENTIALS["slack"], FAKE_CREDENTIALS["github"]
        cases = {
            "slack token split after its ten digits": (slack[:15], slack[15:]),
            "github token whole, its tail on the next line": (github, "x9Zq"),
        }
        for name, (first, second) in cases.items():
            with self.subTest(split=name):
                text = f"before\n{first}\n{second}\nafter"
                expected = f"before\nafter\n{NOTE}"
                self.assertEqual(project_question.shown_text(text), expected)
                self.assertEqual(project_question.shown_text(project_question.stored_text(text)), expected)
                for half in (first, second):
                    self.assertNotIn(half, project_question.stored_text(text))
                self.assertEqual(project_question.released_text(text.split("\n") + ["tail"]), expected)
                self.assertNotIn(second, project_question.released_text(text.split("\n")))

    def test_an_address_split_over_a_line_withheld_for_its_own_address_is_drawn_as_the_stream_showed_it(self):
        lines = ["before", "name@", " contact@example.org ", "example.com", "after"]
        text = "\n".join(lines)
        expected = f"before\nafter\n{NOTE}"
        self.assertEqual(project_question.shown_text(text), expected)
        stored = project_question.stored_text(text)
        self.assertEqual(project_question.shown_text(stored), expected)  # the store may keep both halves; the drawing shows neither
        self.assertNotIn("contact@example.org", stored)
        # a line the stream released is never taken back by the lines after it
        released = [project_question.released_text(lines[:count]) for count in range(1, len(lines) + 1)]
        for half in ("name@", "example.com", "contact@example.org"):
            for one in released:
                self.assertNotIn(half, one)
        self.assertEqual(project_question.released_text(lines, final=True), expected)

    def test_an_address_split_by_a_carriage_return_is_shown_on_neither_half(self):
        text = "before\r\nsomeone@\r\nexample.org\r\nafter"
        self.assertEqual(project_question.shown_text(text), f"before\nafter\n{NOTE}")
        self.assertEqual(project_question.shown_text("a\rsomeone@\rexample.org\rz"), f"a\nz\n{NOTE}")

    def test_a_split_secret_whose_first_half_ends_a_line_with_a_carriage_return_is_not_released_before_its_other_half(self):
        # A delta that ends in CRLF leaves the line with its '\r'; it must not read as a blank line after the half.
        token = FAKE_CREDENTIALS["github"]
        for first in ("someone@", token[:20]):
            with self.subTest(first=first):
                crlf, plain = ["before\r", f"{first}\r"], ["before", first]
                self.assertEqual(project_question.released_text(plain), "before")
                self.assertEqual(project_question.released_text(crlf), "before")
                progress = project_question.Progress()
                for piece in (f"before\r\n{first}\r", "\n"):
                    progress = project_question.progress_after(progress, _text(piece), (), Path("/var/q.records.json"))
                self.assertEqual(project_question.progress_text(progress), "before")

    def test_a_finished_answer_releases_its_last_line(self):
        lines = ["First line", "Last line"]
        self.assertEqual(project_question.released_text(lines), "First line")
        self.assertEqual(project_question.released_text(lines, final=True), "First line\nLast line")


def _assistant(*blocks):
    return json.dumps({"type": "assistant", "message": {"role": "assistant", "content": list(blocks)}})


def _tool(name, **tool_input):
    return _assistant({"type": "tool_use", "id": "toolu_1", "name": name, "input": tool_input})


def _delta(kind, **fields):
    return json.dumps({"type": "stream_event", "event": {
        "type": "content_block_delta", "index": 0, "delta": {"type": kind, **fields}}})


def _text(text):
    return _delta("text_delta", text=text)


class ProgressFoldTest(unittest.TestCase):
    def test_every_event_kind_gives_a_doing_line_from_the_closed_list_and_never_its_tool_path_or_command(self):
        records = Path("/var/console/project-question-settings/0123456789abcdef.records.json")
        route = ("devenv", "shell", "--", "prod-status", "--json")
        routes = (project_question.Route("prod", route, "/srv/p01"),)
        secret_path = "/srv/p01/secrets/plan.md"
        events = [
            ("init", json.dumps({"type": "system", "subtype": "init", "tools": ["Read", "Bash"]}),
             "Getting ready to read", ()),
            ("records file", _tool("Read", file_path=str(records), offset=0, limit=50),
             "Reading the console's records", (str(records),)),
            ("records grep", _tool("Grep", pattern="spend", path=str(records)),
             "Reading the console's records", (str(records),)),
            ("declared route", _tool("Bash", command=" ".join(route)), "Reading production", route),
            ("git log", _tool("Bash", command="git log --oneline -5"), "Reading the releases", ("git log",)),
            ("git tag", _tool("Bash", command="git tag -l"), "Reading the releases", ("git tag",)),
            ("git describe", _tool("Bash", command="git describe --tags"), "Reading the releases", ("git describe",)),
            ("gh release", _tool("Bash", command="gh release list --repo a/b"), "Reading the releases",
             ("gh release", "a/b")),
            ("gh issue", _tool("Bash", command="gh issue view 7 --repo a/b"), "Reading the tracker",
             ("gh issue", "a/b")),
            ("gh pr", _tool("Bash", command="gh pr list --repo a/b"), "Reading the tracker", ("gh pr", "a/b")),
            ("other git", _tool("Bash", command="git diff HEAD~1 -- docs"), "Reading the project's history",
             ("git diff", "HEAD~1")),
            ("read", _tool("Read", file_path=secret_path), "Reading the project's files", (secret_path,)),
            ("grep", _tool("Grep", pattern="ADR", path="/srv/p01/docs"), "Reading the project's files",
             ("/srv/p01/docs",)),
            ("glob", _tool("Glob", pattern="**/*.md"), "Reading the project's files", ("**/*.md",)),
            ("other bash", _tool("Bash", command="ls /srv/p01"), "Reading the project", ("ls /srv",)),
            ("unbalanced bash", _tool("Bash", command="echo 'open"), "Reading the project", ("echo",)),
            ("other tool", _tool("Agent", prompt="dig"), "Reading the project", ("dig",)),
            ("thinking", _delta("thinking_delta", thinking="hmm, the plan.md"), "Thinking it over", ("plan.md",)),
            ("text", _text("An answer"), "Writing the answer", ()),
            ("tool result", json.dumps({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "toolu_1", "content": "/srv/p01/secrets/x"}]}}),
             None, ("/srv/p01/secrets/x",)),
            ("result", json.dumps({"type": "result", "subtype": "success", "result": "An answer"}),
             None, ()),
            ("garbage", "this is not json {", None, ()),
            ("garbage bytes", b"\xff\xfe", None, ()),
            ("not an object", "[1, 2]", None, ()),
            ("untyped object", json.dumps({"event": 1}), None, ()),
        ]
        progress = project_question.Progress(project_question.START_DOING, (), "")
        self.assertEqual(progress.doing, "Getting ready to read")
        for name, line, expected, forbidden in events:
            with self.subTest(event=name):
                before = progress
                progress = project_question.progress_after(progress, line, routes, records)
                self.assertIn(progress.doing, project_question.DOING_TEXTS)
                self.assertEqual(progress.doing, before.doing if expected is None else expected)
                for word in forbidden:
                    self.assertNotIn(word, progress.doing)
                for tool in ("Read", "Grep", "Glob", "Bash", "Agent", "git", "gh", "devenv"):
                    self.assertNotIn(tool, progress.doing.split())
        # The result event ended the answer: the line under way is complete and the last line is released.
        self.assertEqual(progress.lines, ("An answer",))
        self.assertEqual((progress.partial, progress.final), ("", True))
        self.assertEqual(project_question.START_DOING, project_question.DOING_TEXTS[0])
        self.assertEqual(set(project_question.DOING_TEXTS), {
            "Getting ready to read", "Reading the console's records", "Reading production",
            "Reading the releases", "Reading the tracker", "Reading the project's history",
            "Reading the project's files", "Thinking it over", "Writing the answer", "Reading the project"})

        # An unreadable line changes nothing at all, text under way included.
        self.assertEqual(project_question.progress_after(progress, "}{", routes, records), progress)

    def test_text_deltas_build_complete_lines_in_order_and_a_tool_use_after_text_empties_them(self):
        records = Path("/var/q.records.json")
        progress = project_question.Progress(project_question.START_DOING, (), "")
        for piece in ("First li", "ne\nSecond line\nTh", "ird"):
            progress = project_question.progress_after(progress, _text(piece), (), records)
        self.assertEqual(progress.lines, ("First line", "Second line"))
        self.assertEqual(progress.partial, "Third")
        self.assertEqual(progress.doing, "Writing the answer")
        # The last complete line waits for its neighbour, so only the first is shown yet.
        self.assertEqual(project_question.progress_text(progress), "First line")

        progress = project_question.progress_after(progress, _text(" one\n"), (), records)
        self.assertEqual(progress.lines, ("First line", "Second line", "Third one"))
        self.assertEqual(progress.partial, "")
        self.assertEqual(project_question.progress_text(progress), "First line\nSecond line")

        progress = project_question.progress_after(progress, _tool("Glob", pattern="*"), (), records)
        self.assertEqual((progress.lines, progress.partial), ((), ""))
        self.assertEqual(progress.doing, "Reading the project's files")
        self.assertEqual(project_question.progress_text(progress), "")

        progress = project_question.progress_after(progress, _text("Final\nanswer\n"), (), records)
        self.assertEqual(progress.lines, ("Final", "answer"))
        self.assertEqual(project_question.progress_text(progress), "Final")

    def test_the_result_event_ends_the_answer_so_a_one_line_answer_with_no_newline_is_shown(self):
        records = Path("/var/q.records.json")
        progress = project_question.progress_after(
            project_question.Progress(), _text("Only line, no newline"), (), records)
        self.assertEqual(project_question.progress_text(progress), "")
        failed = project_question.progress_after(
            progress, json.dumps({"type": "result", "is_error": True, "result": "boom"}), (), records)
        self.assertEqual(project_question.progress_text(failed), "")
        done = project_question.progress_after(
            progress, json.dumps({"type": "result", "subtype": "success", "result": "Only line, no newline"}),
            (), records)
        self.assertEqual(project_question.progress_text(done), "Only line, no newline")
        self.assertEqual((done.lines, done.partial), (("Only line, no newline",), ""))


CHILD = """
import sys
for line in sys.argv[2:]:
    print(line, flush=True)
with open(sys.argv[1]) as gate:
    gate.read()
print(sys.stdin_result, flush=True)
""".replace("sys.stdin_result", "RESULT")


class StreamRunTest(unittest.TestCase):
    def test_each_answer_line_reaches_the_report_before_the_session_ends(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "root"
            root.mkdir()
            gate = Path(directory) / "gate"
            os.mkfifo(gate)
            result = json.dumps({"type": "result", "subtype": "success", "is_error": False,
                                 "result": "Line one\nLine two\nLine three"})
            script = CHILD.replace("RESULT", repr(result))
            ask = project_question.new_ask(
                "c" * 16, "owner/p01", str(root), "what shipped?", "work",
                (project_question.Route("prod", ("prod-status",), str(root)),),
                Path(directory) / "state" / project_question.SETTINGS_DIR,
                session_id="00000000-0000-4000-8000-000000000001")
            seen, reached = [], threading.Event()

            def report(progress):
                seen.append(project_question.progress_text(progress))
                if seen[-1]:
                    reached.set()

            ask = dataclasses.replace(ask, report=report)

            def run(argv, **kwargs):
                lines = [_text("Line one\n"), _text("Line two\n")]
                return manager.run_streaming(
                    [sys.executable, "-c", script, str(gate), *lines], **kwargs)

            outcomes = []
            runner = threading.Thread(target=lambda: outcomes.append(project_question.run_question(
                ask, None, platform="linux", run=run, environ={"HOME": directory, "PATH": os.environ["PATH"]})))
            runner.start()
            try:
                self.assertTrue(reached.wait(30), "no line reached the report while the session ran")
                self.assertTrue(runner.is_alive(), "the session ended before the gate opened")
                self.assertEqual(seen[-1], "Line one")
                self.assertNotIn("Line two", "\n".join(seen))
            finally:
                with open(gate, "w") as release:
                    release.write("go")
                runner.join(30)
            self.assertFalse(runner.is_alive())
            self.assertEqual(outcomes, [project_question.Outcome(
                project_question.ANSWERED, answer="Line one\nLine two\nLine three")])


class RunStreamingTest(unittest.TestCase):
    """`manager.run_streaming` keeps every line the child wrote, whatever its line callback or a grandchild does."""

    def test_a_slow_line_callback_does_not_cost_the_caller_the_lines_already_written(self):
        child = "import sys\nfor n in range(3):\n    print('line', n, flush=True)\n"
        seen = []

        def slow(line):
            time.sleep(0.5)
            seen.append(line)

        with mock.patch.object(manager, "READER_JOIN_SECONDS", 0.2):
            done = manager.run_streaming([sys.executable, "-c", child], timeout=30, on_line=slow,
                                         stdout=subprocess.PIPE, start_new_session=True)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(done.stdout, b"line 0\nline 1\nline 2\n")

    def test_a_grandchild_holding_the_pipe_open_leaves_no_reader_behind(self):
        child = ("import subprocess, sys\nprint('answer', flush=True)\n"
                 "subprocess.Popen(['sleep', '4'], stdout=sys.stdout)\n")
        before = threading.active_count()
        started = time.monotonic()
        with mock.patch.object(manager, "READER_JOIN_SECONDS", 0.3):
            done = manager.run_streaming([sys.executable, "-c", child], timeout=30,
                                         stdout=subprocess.PIPE, start_new_session=True)
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(done.stdout, b"answer\n")
        deadline = time.monotonic() + 1.5  # well before the grandchild lets go of the pipe
        while threading.active_count() > before and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(threading.active_count(), before)
