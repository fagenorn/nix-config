"""`agent_tools.delivery.decision_card`: the one home for raising a marked-issue decision card (issue 2257).

The restart card's constants and entry points stay in `omlx_restart_card`; the route (the trusted marked issue, the
`owner-action post --reason decision` child, the prompt lookup and the cancel) is tested here. The children are real
processes that a patched `siblings.platform_argv` names; the forge reads are patched at `forge_api` and `forge_markers`.
Run: just agent-workflow-tests
"""
import contextlib
import io
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.claims import forge_markers, forge_owner_action
from agent_tools.delivery import cleanup_issue, decision_card
from agent_tools.hosts import omlx_restart_card
from agent_tools.system import siblings

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "fast"

QUESTIONS = [{"question": "q", "options": ["a", "b"]}]
OTHER_QUESTIONS = [{"question": "other", "options": ["a", "b"]}]


def prompt(comment_id: int, questions: list[dict], *, ticked: bool = False) -> forge_markers.Marker:
    """A decision prompt as the .NET writer posts it, read back by `forge_markers.parse` from an owner's comment."""
    fields = {"issue": "7", "reason": "decision", "holder": "h", "round": "1",
              "opts": forge_owner_action.options_digest(questions)}
    body = forge_markers.render(forge_owner_action.KIND, fields, "A decision is needed.",
                                forge_owner_action.render_questions(questions))
    if ticked:
        body = body.replace("- [ ] a", "- [x] a", 1)
    found = forge_markers.parse({"id": comment_id, "body": body, "updated_at": "2026-12-07T00:00:00Z",
                                 "author_association": "OWNER"})
    assert found is not None
    return found


def ending(comment_id: int, of: int) -> forge_markers.Marker:
    found = forge_markers.parse({"id": comment_id, "body": forge_markers.end_body(of, "superseded"),
                                 "updated_at": "2026-12-07T00:00:00Z", "author_association": "OWNER"})
    assert found is not None
    return found


class FakeTracker:
    """A `cleanup_issue.GitHubTracker` that holds the given issues and records what it creates."""

    def __init__(self, bodies: list[str], *, trusted: bool = True):
        self.issues = [mock.Mock(number=number, body=body) for number, body in enumerate(bodies, 1)]
        self.trusted = trusted
        self.created: list[tuple[str, str]] = []

    def __call__(self, slug):
        return self

    def open_issues(self):
        return self.issues

    def trusted_writer(self):
        return self.trusted

    def create(self, title, body):
        self.created.append((title, body))
        return 99


class DecisionCardTest(unittest.TestCase):
    def test_the_restart_card_raises_through_the_shared_route(self):
        calls = []

        def recorder(*args, **kwargs):
            calls.append((args, kwargs))
            return True

        with mock.patch.object(omlx_restart_card.decision_card, "raise_decision", recorder):
            self.assertIs(omlx_restart_card.raise_card("o/r", "the text"), True)
        self.assertEqual(calls, [(("o/r",), {
            "marker": omlx_restart_card.MARKER, "title": omlx_restart_card.TITLE, "body": omlx_restart_card.BODY,
            "holder": omlx_restart_card.HOLDER, "question": "the text", "options": omlx_restart_card.OPTIONS,
            "prog": omlx_restart_card.PROG, "timeout": omlx_restart_card.POST_TIMEOUT_SECONDS})])

    def test_prompt_state_reads_the_issue_and_the_cards_prompt(self):
        labelled = {"state": "open", "labels": [{"name": "owner-action"}]}
        unlabelled = {"state": "open", "labels": []}
        live = prompt(10, QUESTIONS)
        ended = [prompt(10, QUESTIONS), ending(11, 10)]
        cases = [
            ("closed", {"state": "closed"}, [], decision_card.CLOSED),
            ("answered", labelled, [prompt(10, QUESTIONS, ticked=True)], decision_card.ANSWERED),
            ("ended", labelled, ended, decision_card.ANSWERED),
            ("open", labelled, [live], decision_card.OPEN),
            ("unlabelled", unlabelled, [live], decision_card.UNLABELLED),
            ("absent", labelled, [], decision_card.ABSENT),
            ("another digest", labelled, [prompt(10, OTHER_QUESTIONS)], decision_card.ABSENT),
        ]
        for name, issue, markers, expected in cases:
            with self.subTest(name), \
                    mock.patch.object(decision_card.forge_api, "api_get", return_value=issue) as get, \
                    mock.patch.object(decision_card.forge_markers, "list_markers", return_value=markers) as listed:
                state = decision_card.prompt_state("o/r", 7, question="q", options=("a", "b"))
                self.assertEqual(state, expected)
                get.assert_called_once_with("repos/o/r/issues/7")
                if name == "closed":
                    listed.assert_not_called()
                else:
                    listed.assert_called_once_with("o/r", 7, forge_owner_action.TRUSTED)

    def test_a_cancel_ends_a_running_child_and_reaps_it(self):
        with tempfile.TemporaryDirectory() as directory:
            ready = Path(directory) / "ready"
            child = [sys.executable, "-c",
                     f"import os, time; open({str(ready)!r}, 'w').write(str(os.getpid())); time.sleep(30)"]
            cancel = threading.Event()
            result = []
            errors = io.StringIO()

            def run():
                result.append(decision_card.post("o/r", 7, holder="h", question="q", options=("a", "b"),
                                                 prog="p", cancel=cancel, timeout=20))

            with mock.patch.object(siblings, "platform_argv", return_value=child), \
                    contextlib.redirect_stderr(errors):
                thread = threading.Thread(target=run)
                thread.start()
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and not (ready.exists() and ready.read_text()):
                    time.sleep(0.02)
                self.assertTrue(ready.exists() and ready.read_text(), "the child never started")
                pid = int(ready.read_text())
                cancel.set()
                thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(result, [False])
            self.assertEqual(errors.getvalue().splitlines(), ["p: the card was not raised (cancelled)"])
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)

    def test_an_open_issue_of_another_marker_is_not_reused(self):
        other = FakeTracker(["<!-- m key=a -->\nx\n"])
        with mock.patch.object(decision_card.cleanup_issue, "GitHubTracker", other):
            made = decision_card.marked_issue("o/r", marker="<!-- m key=b -->", title="t",
                                              body="<!-- m key=b -->\nx\n")
        self.assertEqual(made, 99)
        self.assertEqual(other.created, [("t", "<!-- m key=b -->\nx\n")])

        same = FakeTracker(["<!-- m key=a -->  \r\nx\n"])
        with mock.patch.object(decision_card.cleanup_issue, "GitHubTracker", same):
            found = decision_card.marked_issue("o/r", marker="<!-- m key=a -->", title="t", body="b")
        self.assertEqual(found, 1)
        self.assertEqual(same.created, [])

        untrusted = FakeTracker([], trusted=False)
        with mock.patch.object(decision_card.cleanup_issue, "GitHubTracker", untrusted), \
                self.assertRaises(cleanup_issue.Refusal):
            decision_card.marked_issue("o/r", marker="<!-- m key=a -->", title="t", body="b")
        self.assertEqual(untrusted.created, [])

    def test_a_failing_child_or_verdict_raises_nothing(self):
        refused = [sys.executable, "-c", "print('{\"verdict\": \"refused\"}')"]
        again = [sys.executable, "-c", "print('{\"verdict\": \"already_posted\"}')"]
        cases = [
            ("tool unset", {"side_effect": siblings.DotnetToolUnset("unset")}, False),
            ("no json", {"return_value": ["false"]}, False),
            ("refused", {"return_value": refused}, False),
            ("already posted", {"return_value": again}, True),
        ]
        for name, patch, expected in cases:
            errors = io.StringIO()
            with self.subTest(name), mock.patch.object(siblings, "platform_argv", **patch), \
                    contextlib.redirect_stderr(errors):
                self.assertIs(decision_card.post("o/r", 7, holder="h", question="q", options=("a", "b"),
                                                 prog="p", timeout=20), expected)
            lines = errors.getvalue().splitlines()
            if expected:
                self.assertEqual(lines, [])
            else:
                self.assertEqual(len(lines), 1)
                self.assertTrue(lines[0].startswith("p: the card was not raised"), lines)

    def test_label_adds_the_inbox_label(self):
        with mock.patch.object(decision_card.forge_api, "ensure_label") as ensure, \
                mock.patch.object(decision_card.forge_api, "add_label") as add:
            decision_card.label("o/r", 7)
        ensure.assert_called_once_with("o/r", "owner-action", "D93F0B")
        add.assert_called_once_with("o/r", 7, "owner-action")


if __name__ == "__main__":
    unittest.main()
