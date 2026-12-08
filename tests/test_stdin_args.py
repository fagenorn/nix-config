"""Contract tests for `--stdin-args` (`agent_tools.delivery.stdin_args`, issue 2165).

A platform command whose agent-written flags would put model text on a command line takes them as one JSON list of
`[flag, word]` pairs on standard input instead, behind the one word `--stdin-args` in argv. Each receiving module
reads the pairs before `parse_args`, so a flag answers exactly as it does when it comes in argv.
"""

from __future__ import annotations

import contextlib
import importlib
import io
import json
import unittest
from unittest import mock

from agent_tools.delivery import closing, independent_review, issue_setup, landing
from agent_tools.delivery.engine_commands import PLATFORM_MODULES, STDIN_ARGS

TIER = "fast"

NOTES = "ran `git push origin main` with $HOME and a \"quoted\" word"   # a backticked git word, a `$` and a `"`


def call(main, argv: list[str], stdin: str | None = None) -> tuple[int, str]:
    """`main(argv)` with `stdin` as standard input: (exit status, the standard output it printed)."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), mock.patch("sys.stdin", io.StringIO(stdin or "")):
        try:
            status = main(argv)
        except SystemExit as stop:
            status = stop.code
    return status, out.getvalue()


def pairs(*flags: tuple[str, str]) -> str:
    return json.dumps([list(pair) for pair in flags])


class StdinArgsTest(unittest.TestCase):
    def same_as_argv(self, main, head: list[str], flags: list[tuple[str, str]], tail: list[str] = ()) -> str:
        """The output of `main` with `flags` on stdin equals the output with them in argv; returns it."""
        in_argv = call(main, [*head, *(word for pair in flags for word in pair), *tail])
        on_stdin = call(main, [*head, "--stdin-args", *tail], pairs(*flags))
        self.assertEqual(in_argv, on_stdin)
        return on_stdin[1]

    def test_each_receiving_module_reads_its_flags_from_stdin_as_from_argv(self):
        fixed = self.same_as_argv(landing.main, ["fixed"], [
            ("--status", "done"), ("--start-head", "a" * 40), ("--commit", "b" * 40),
            ("--tests", json.dumps(["just test"])), ("--notes", NOTES)], ["--head", "a" * 40])
        self.assertEqual("not-done", json.loads(fixed)["verdict"])  # no worktree: a reply is never taken on trust

        posted: list[str] = []

        def gh(argv):
            posted.append(argv[-1])
            return 0, json.dumps({"id": 41})

        with mock.patch.object(issue_setup.forge_api, "run_gh", gh):
            note = self.same_as_argv(issue_setup.main, ["note", "--repo", "o/n", "--issue", "7"],
                                     [("--evidence", NOTES)])
        self.assertEqual({"verdict": "posted", "comment_id": 41}, json.loads(note))
        self.assertEqual([f"body={NOTES}"] * 2, posted)

        measure = "the result of `git push` is $posted and \"quoted\""
        measured = self.same_as_argv(closing.main, ["measured", "--repo", "o/n", "--issue", "7", "--pr", "8"], [
            ("--asked", json.dumps([{"id": "AC1", "measure": measure}])),
            ("--citations", json.dumps([{"id": "AC1", "url": "not a comment url"}]))])
        self.assertEqual({"named": [{"finding": "AC1", "restates": f"no posted result: {measure}"}],
                          "missing": ["AC1"], "verdict": "missing"}, json.loads(measured))

        seen: list = []

        def review(args):
            seen.append(args.acceptance)
            return independent_review.reply("none", "stub")

        with mock.patch.object(independent_review, "run_review", review):
            self.same_as_argv(independent_review.main, ["code", "--repo-root", "/r", "--worktree-path", "/w",
                                                        "--branch", "b", "--integration-branch", "main"],
                              [("--issue", "7"), ("--acceptance", json.dumps([{"id": "AC1", "text": NOTES}]))])
        self.assertEqual([[{"id": "AC1", "text": NOTES}]] * 2, seen)

    def test_a_word_that_starts_with_two_dashes_is_read_as_the_value_of_its_flag(self):
        for word in ("--head=abc", "--", "--evidence", "-x", ""):
            with self.subTest(word=word):
                posted: list[str] = []

                def gh(argv):
                    posted.append(argv[-1])
                    return 0, json.dumps({"id": 41})

                with mock.patch.object(issue_setup.forge_api, "run_gh", gh):
                    status, out = call(issue_setup.main, ["note", "--repo", "o/n", "--issue", "7", "--stdin-args"],
                                       pairs(("--evidence", word)))
                self.assertEqual((0, {"verdict": "posted", "comment_id": 41}), (status, json.loads(out)))
                self.assertEqual([f"body={word}"], posted)

    def test_every_module_the_engine_hands_stdin_args_expands_it(self):
        self.assertEqual({"closing", "fail-proof", "independent-review", "issue-setup", "landing"}, set(STDIN_ARGS))
        for name in sorted(STDIN_ARGS):
            with self.subTest(command=name):
                module = importlib.import_module(f"agent_tools.{PLATFORM_MODULES[name]}")
                said = io.StringIO()
                with contextlib.redirect_stderr(said):
                    status, out = call(module.main, ["--stdin-args"], "not json")
                self.assertEqual(2, status)
                self.assertIn("--stdin-args needs standard input", out + said.getvalue())

    def test_a_malformed_payload_or_a_duplicate_flag_is_a_usage_error(self):
        for stdin in ("not json", json.dumps({"--notes": "x"}), json.dumps([["--notes"]]), json.dumps([["--notes", 1]]),
                      pairs(("notes", "a")), pairs(("--notes=a", "b")), pairs(("--", "a")),
                      pairs(("--notes", "a"), ("--notes", "b"))):
            with self.subTest(stdin=stdin):
                status, out = call(landing.main, ["fixed", "--stdin-args"], stdin)
                self.assertEqual(2, status)
                self.assertEqual("usage", json.loads(out)["error"])

    def test_a_flag_both_on_stdin_and_in_argv_is_a_usage_error(self):
        status, out = call(landing.main, ["fixed", "--stdin-args", "--notes", "a"], pairs(("--notes", "b")))
        self.assertEqual(2, status)
        self.assertEqual("usage", json.loads(out)["error"])


if __name__ == "__main__":
    unittest.main()
