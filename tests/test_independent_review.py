"""Contract tests for `independent-review code` (`agent_tools.delivery.independent_review`).

Each case runs the module as a child process in a real git project with a local bare origin, the
stand-in `codex-companion` (`tests/fixtures/engine-stubbed-run/codex_companion_stub.py`) first on
`PATH`, and reads the one JSON line it printed and the stand-in's log.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import independent_review
from agent_tools.delivery.codex_review_effort import EFFORT

from .guard_policy_world import GuardPolicyWorld, install_platform_manifest_in_environ

TIER = "integration"  # every case starts the module and the stand-in as processes

setUpModule = install_platform_manifest_in_environ

REPO_ROOT = Path(__file__).resolve().parents[1]
STUB = REPO_ROOT / "tests/fixtures/engine-stubbed-run/codex_companion_stub.py"
CLAUDE_STUB = REPO_ROOT / "tests/fixtures/engine-stubbed-run/claude_stub.py"
SKILL = REPO_ROOT / "home/common/claude-code/skills/codex-collaboration/SKILL.md"
SLUG = "example/review"
ACCEPTANCE = '[{"id": "AC1", "text": "t", "kind": "code"}]'
COMPANION = ["codex-companion", "task", "--fresh", "--reviewer", "diff-review"]
RUNTIME = {"model": independent_review.MODEL, "reasoningEffort": EFFORT}
FINDING = "I1 src/a.py:3 add() drops the carry. confidence: high; unknowns: none"
CLEAN = "## Critical\nNone.\n## Important\nNone.\n## Minor\nNone.\n"


def payload(raw: str) -> str:
    return json.dumps({"status": 0, "touchedFiles": [], "runtime": RUNTIME, "rawOutput": raw})


VALID = {"stdout": payload(f"## Critical\nNone.\n## Important\n- {FINDING}\n## Minor\nNone.\n"), "exit": 0}
CLEAN_ANSWER = {"stdout": payload(CLEAN), "exit": 0}
LIMIT = {"stdout": json.dumps({"status": 1, "error": "You've hit your usage limit. Try again at 12:27."}),
         "exit": 1}


class ReviewCase(unittest.TestCase):
    def arrange(self, answers, *, supported=True, argv=None, files=("src/a.py",), claude=None):
        self.world = GuardPolicyWorld(self)
        shims = self.world.tmp / "shims"
        shims.mkdir()
        self.launch_log = shims / "launches.log"
        (shims / "scenario.json").write_text(json.dumps(claude or {}), encoding="utf-8")
        launcher = shims / "claude-account"
        self.pid_log = shims / "pids.log"
        launcher.write_text(f'#!/bin/sh\necho $$ >> {self.pid_log}\n'
                            f'exec {sys.executable} {CLAUDE_STUB} {shims}/scenario.json '
                            f'{self.launch_log} "$@"\n', encoding="utf-8")
        launcher.chmod(0o755)
        roles = self.world.home / ".claude/agents"
        roles.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO_ROOT / "home/common/claude-code/agents/reviewer.md", roles / "reviewer.md")
        self.answers_path = shims / "answers.json"
        self.log = shims / "log.jsonl"
        self.answers_path.write_text(json.dumps(answers), encoding="utf-8")
        shim = shims / "codex-companion"
        shim.write_text(f'#!/bin/sh\nexec {sys.executable} {STUB} {self.answers_path} {self.log} "$@"\n',
                        encoding="utf-8")
        shim.chmod(0o755)
        self.world.env["PATH"] = f"{shims}:{self.world.env['PATH']}"

        def mutate(contract):
            if supported:
                contract["capabilities"]["review.code"]["support"] = "supported"
            contract["bindings"]["commands"]["codex-diff-review"]["argv"] = argv or COMPANION

        self.root = self.world.project(SLUG, SLUG, mutate=mutate)
        self.world.git(self.root, "checkout", "--quiet", "-b", "topic")
        for name in files:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x = 1\n", encoding="utf-8")
        self.world.git(self.root, "add", "-A")
        self.world.git(self.root, "commit", "--quiet", "-m", "change")
        self.head = self.world.git(self.root, "rev-parse", "HEAD").strip()
        self.base = self.world.git(self.root, "merge-base", "refs/remotes/origin/main", "HEAD").strip()

    def run_review(self, *extra):
        done = subprocess.run(
            [sys.executable, "-m", "agent_tools.delivery.independent_review", "code",
             "--repo-root", str(self.root), "--issue", "7", "--worktree-path", str(self.root),
             "--branch", "topic", "--integration-branch", "main", "--acceptance", ACCEPTANCE, *extra],
            capture_output=True, text=True, timeout=300, env=self.world.env, cwd=self.world.tmp)
        lines = done.stdout.splitlines()
        self.assertEqual(len(lines), 1, done.stdout + done.stderr)
        return done.returncode, json.loads(lines[0])

    def command(self):
        return [sys.executable, "-m", "agent_tools.delivery.independent_review", "code",
                "--repo-root", str(self.root), "--issue", "7", "--worktree-path", str(self.root),
                "--branch", "topic", "--integration-branch", "main", "--acceptance", ACCEPTANCE]

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def launches(self):
        if not self.launch_log.exists():
            return []
        return [json.loads(line) for line in self.launch_log.read_text(encoding="utf-8").splitlines()]


class FallbackTest(ReviewCase):
    def test_a_usage_limit_twice_falls_back_to_one_claude_reviewer_on_the_same_packet(self):
        self.arrange([LIMIT, LIMIT], claude={"independent-fallback": {
            "review": f"## Critical\nNone.\n## Important\n- {FINDING}\n## Minor\nNone.\n"}})

        code, reply = self.run_review()

        reason = "runtime: You've hit your usage limit. Try again at 12:27."
        self.assertEqual((code, reply["verdict"]), (0, "findings"), reply)
        self.assertEqual(reply["findings"], [{"failing_input": "", "file": "src/a.py:3",
                                              "severity": "important", "summary": FINDING,
                                              "class": "fault", "rule": ""}])
        self.assertEqual(reply["fallback"], {"reason": reason, "reviewer": "claude", "role": "reviewer"})
        self.assertEqual(reply["raw_summary"].splitlines()[-1],
                         f"fallback: Claude reviewer; Codex unavailable: {reason}")
        (launch,) = self.launches()
        self.assertEqual(launch["prompt"], self.calls()[0]["stdin"] + independent_review.FALLBACK_FORMAT)
        argv = launch["argv"]
        self.assertEqual(Path(argv[argv.index("--append-system-prompt-file") + 1]).name,
                         "independent-fallback.1.system.md")

    def test_a_missing_sign_in_falls_back_to_the_claude_reviewer(self):
        signed_out = {"stdout": json.dumps({"status": 1, "error": "Not logged in. Run codex login first."}),
                      "exit": 1}
        self.arrange([signed_out, signed_out], claude={"independent-fallback": {"review": CLEAN}})

        code, reply = self.run_review()

        self.assertEqual((code, reply["verdict"]), (0, "pass"), reply)
        self.assertEqual(reply["fallback"]["reason"], "runtime: Not logged in. Run codex login first.")

    def test_a_missing_install_falls_back_to_the_claude_reviewer(self):
        missing = {"stdout": json.dumps({"status": 1, "error": "Codex CLI is not installed."}), "exit": 1}
        self.arrange([missing, missing], claude={"independent-fallback": {"review": CLEAN}})

        code, reply = self.run_review()

        self.assertEqual((code, reply["verdict"]), (0, "pass"), reply)
        self.assertIn("fallback", reply)

    def test_a_failure_of_another_kind_starts_no_claude_session(self):
        self.arrange([{"stdout": "not json", "exit": 0}] * 2,
                     claude={"independent-fallback": {"review": CLEAN}})

        code, reply = self.run_review()

        self.assertEqual((code, reply["verdict"]), (0, "unavailable"), reply)
        self.assertNotIn("fallback", reply)
        self.assertEqual(self.launches(), [])

    def test_a_fallback_that_gives_no_review_keeps_the_codex_answer(self):
        self.arrange([LIMIT, LIMIT], claude={})

        code, reply = self.run_review()

        self.assertEqual((code, reply["verdict"]), (0, "unavailable"), reply)
        self.assertEqual(reply["detail"], "runtime: You've hit your usage limit. Try again at 12:27.")
        self.assertNotIn("fallback", reply)
        lines = reply["raw_summary"].splitlines()
        self.assertEqual(lines[:2], ["scope: full", f"base {self.base} head {self.head}"])
        self.assertTrue(lines[2].startswith("fallback failed: "), lines)
        self.assertEqual(len(self.launches()), 1)

    def test_a_fallback_review_missing_a_heading_keeps_the_codex_answer(self):
        self.arrange([LIMIT, LIMIT], claude={"independent-fallback": {"review": "## Critical\nNone.\n"}})

        code, reply = self.run_review()

        self.assertEqual((code, reply["verdict"]), (0, "unavailable"), reply)
        self.assertNotIn("fallback", reply)

    def test_a_sliced_range_falls_back_to_one_whole_range_session(self):
        first = {**VALID, "when": "scoped to 20 of 21"}
        self.arrange([first, LIMIT], files=[f"src/f{n:02d}.py" for n in range(1, 22)],
                     claude={"independent-fallback": {"review": CLEAN}})

        code, reply = self.run_review()

        self.assertEqual((code, reply["verdict"]), (0, "pass"), reply)
        (launch,) = self.launches()
        self.assertIn("Review the diff", launch["prompt"])
        self.assertNotIn("Scoped files", launch["prompt"])
        self.assertEqual(reply["findings"], [])
        self.assertEqual(reply["raw_summary"].splitlines()[0], "scope: full")

    def test_an_available_codex_review_starts_no_claude_session(self):
        self.arrange([VALID])

        code, reply = self.run_review()

        self.assertEqual(code, 0)
        self.assertNotIn("fallback", reply)
        self.assertEqual(self.launches(), [])
        self.assertEqual(sorted(reply), ["detail", "findings", "held", "raw_summary", "verdict"])

    def test_the_session_does_not_outlive_a_sigkill_of_the_commands_group(self):
        """The engine ends a command by SIGKILL to its group; the session, in a group of its own, must go too."""
        self.arrange([LIMIT, LIMIT], claude={"independent-fallback": {"reply": {"review": CLEAN}, "sleep": 60}})
        command = subprocess.Popen(self.command(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   env=self.world.env, cwd=self.world.tmp, start_new_session=True)
        pid = None
        try:
            deadline = time.monotonic() + 60
            while pid is None and time.monotonic() < deadline:
                if self.pid_log.exists() and self.pid_log.read_text(encoding="utf-8").strip():
                    pid = int(self.pid_log.read_text(encoding="utf-8").split()[0])
                time.sleep(0.1)
            self.assertIsNotNone(pid, "the fallback session never started")
            os.killpg(command.pid, signal.SIGKILL)
            command.wait(timeout=30)
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and self.alive(pid):
                time.sleep(0.1)
            self.assertFalse(self.alive(pid), "the fallback session outlived the kill of the command's group")
        finally:
            if command.poll() is None:
                os.killpg(command.pid, signal.SIGKILL)
            command.communicate()
            if pid is not None and self.alive(pid):
                os.kill(pid, signal.SIGKILL)

    @staticmethod
    def alive(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    def test_the_fallback_gets_what_the_commands_wall_bound_leaves(self):
        wall = independent_review.engine_session.bounds("reviewer").wall_seconds
        reserve = independent_review.FALLBACK_RESERVE
        command = independent_review.COMMAND_SECONDS
        self.assertEqual(independent_review.fallback_seconds(0), wall)
        self.assertEqual(independent_review.fallback_seconds(command - reserve - 250), 250)
        self.assertLessEqual(independent_review.fallback_seconds(command - reserve), 0)
        self.assertLessEqual(independent_review.fallback_seconds(2 * 1700 + 100) + 2 * 1700 + 100 + reserve, command)

    def test_a_fallback_with_no_time_left_keeps_the_codex_answer_and_starts_no_session(self):
        self.arrange([LIMIT, LIMIT], claude={"independent-fallback": {"review": CLEAN}})
        args = argparse.Namespace(repo_root=str(self.root), issue=7, worktree_path=str(self.root), branch="topic",
                                  integration_branch="main", base=None, acceptance=json.loads(ACCEPTANCE), trials={})

        with mock.patch.dict(os.environ, self.world.env), \
                mock.patch.object(independent_review, "COMMAND_SECONDS", independent_review.FALLBACK_RESERVE):
            reply = independent_review.run_review(args)

        self.assertEqual(reply["verdict"], "unavailable", reply)
        self.assertNotIn("fallback", reply)
        self.assertEqual(reply["raw_summary"].splitlines()[2],
                         "fallback failed: no time is left in the command's wall bound")
        self.assertEqual(self.launches(), [])

    def test_a_cause_is_named_by_the_message(self):
        for message, cause in (("You've hit your usage limit.", "usage-limit"),
                               ("Not logged in. Run codex login", "signed-out"),
                               ("Codex CLI is not installed.", "not-installed"),
                               ("disk quota exceeded", None), ("stdout is not exactly one JSON object", None)):
            self.assertEqual(independent_review.fallback_cause(message), cause, message)


class ReviewTest(ReviewCase):
    def test_a_configured_companion_review_returns_its_important_finding(self):
        self.arrange([VALID])

        code, reply = self.run_review()

        self.assertEqual((code, reply["verdict"]), (0, "findings"), reply)
        self.assertEqual(reply["findings"], [{"failing_input": "", "file": "src/a.py:3",
                                              "severity": "important", "summary": FINDING,
                                              "class": "fault", "rule": ""}])
        (call,) = self.calls()
        self.assertEqual(call["argv"][-7:], ["--model", independent_review.MODEL, "--effort", EFFORT,
                                             "--cwd", str(self.root), "--json"])
        for text in (self.base, self.head, "AC1", "diff-review"):
            self.assertIn(text, call["stdin"])

    def test_a_given_base_starts_the_range_there_so_a_stacked_runs_blocker_change_is_not_reviewed(self):
        self.arrange([VALID])
        blocker_head = self.head  # the first commit stands for the blocker's work
        (self.root / "src" / "b.py").write_text("y = 2\n", encoding="utf-8")
        self.world.git(self.root, "add", "-A")
        self.world.git(self.root, "commit", "--quiet", "-m", "own")
        own_head = self.world.git(self.root, "rev-parse", "HEAD").strip()

        code, reply = self.run_review("--base", blocker_head)

        self.assertEqual((code, reply["verdict"]), (0, "findings"), reply)
        self.assertIn(f"base {blocker_head} head {own_head}", reply["raw_summary"])
        (call,) = self.calls()
        self.assertIn(blocker_head, call["stdin"])
        self.assertNotIn(self.base, reply["raw_summary"].splitlines()[1])

    def test_an_unsupported_review_code_answers_none_and_starts_nothing(self):
        self.arrange([VALID], supported=False)

        code, reply = self.run_review()

        self.assertEqual((code, reply["verdict"], reply["findings"]), (0, "none", []))
        self.assertEqual(self.calls(), [])

    def test_a_binding_that_is_not_the_companion_shape_is_unavailable_with_no_call(self):
        self.arrange([VALID], argv=[sys.executable, "-c", "pass"])

        code, reply = self.run_review()

        self.assertEqual((code, reply["verdict"]), (0, "unavailable"), reply)
        self.assertIn("expected codex-companion task [--fresh] --reviewer diff-review", reply["detail"])
        self.assertEqual(self.calls(), [])

    def test_a_usage_limit_twice_is_unavailable_with_the_message(self):
        self.arrange([LIMIT, LIMIT])

        code, reply = self.run_review()

        self.assertEqual((code, reply["verdict"]), (0, "unavailable"), reply)
        self.assertEqual(reply["detail"], "runtime: You've hit your usage limit. Try again at 12:27.")
        self.assertEqual(len(self.calls()), 2)

    def test_a_malformed_first_reply_is_retried_once(self):
        self.arrange([{"stdout": "not json", "exit": 0}, CLEAN_ANSWER])

        code, reply = self.run_review()

        self.assertEqual((code, reply["verdict"]), (0, "pass"), reply)
        self.assertEqual(len(self.calls()), 2)

    def test_a_reply_reporting_another_effort_is_a_schema_failure(self):
        stale = json.dumps({"status": 0, "touchedFiles": [],
                            "runtime": {**RUNTIME, "reasoningEffort": EFFORT + "-stale"},
                            "rawOutput": CLEAN})
        self.arrange([{"stdout": stale, "exit": 0}, {"stdout": stale, "exit": 0}])

        code, reply = self.run_review()

        self.assertEqual((code, reply["verdict"]), (0, "unavailable"), reply)
        self.assertTrue(reply["detail"].startswith("payload:"), reply["detail"])

    def test_a_reply_missing_a_heading_is_a_schema_failure(self):
        headless = {"stdout": payload("## Critical\nNone.\n## Important\nNone.\n"), "exit": 0}
        self.arrange([headless, headless])

        code, reply = self.run_review()

        self.assertEqual((code, reply["verdict"]), (0, "unavailable"), reply)
        self.assertTrue(reply["detail"].startswith("schema:"), reply["detail"])


class SliceTest(ReviewCase):
    def test_a_range_over_twenty_product_files_is_reviewed_in_slices_of_twenty(self):
        self.arrange([VALID], files=[f"src/f{n:02d}.py" for n in range(1, 22)])

        code, reply = self.run_review()

        self.assertEqual((code, reply["verdict"]), (0, "findings"), reply)
        self.assertEqual(len(reply["findings"]), 2)
        self.assertEqual(reply["findings"][0], reply["findings"][1])
        stdins = [call["stdin"] for call in self.calls()]
        self.assertEqual(len(stdins), 2)
        first = [s for s in stdins if "scoped to 20 of 21" in s]
        second = [s for s in stdins if "scoped to 1 of 21" in s]
        self.assertEqual((len(first), len(second)), (1, 1))
        self.assertIn("src/f01.py", first[0])
        self.assertNotIn("src/f21.py", first[0])
        self.assertIn("src/f21.py", second[0])
        self.assertNotIn("src/f01.py", second[0])
        for stdin in stdins:
            self.assertNotIn("diff --git", stdin)
        self.assertTrue(reply["raw_summary"].startswith("scope: 2 slices over 21 product files\n"),
                        reply["raw_summary"])
        lines = reply["raw_summary"].splitlines()
        self.assertIn("slice 1: scoped to 20 of 21 product files; findings", lines)
        self.assertIn("slice 2: scoped to 1 of 21 product files; findings", lines)

    def test_a_slice_that_fails_its_retry_is_unavailable_and_keeps_the_other_slices_findings(self):
        limit = {"when": "scoped to 1 of 21",
                 "stdout": json.dumps({"status": 1, "error": "You've hit your usage limit."}), "exit": 1}
        self.arrange([limit, VALID], files=[f"src/f{n:02d}.py" for n in range(1, 22)])

        code, reply = self.run_review()

        self.assertEqual((code, reply["verdict"]), (0, "unavailable"), reply)
        self.assertEqual(reply["detail"], "runtime: You've hit your usage limit.")
        self.assertEqual(len(reply["findings"]), 1)
        self.assertEqual(reply["raw_summary"].splitlines()[-1], "failed slices: 2")
        self.assertEqual(len(self.calls()), 3)

    def test_exactly_twenty_product_files_dispatch_whole(self):
        self.arrange([CLEAN_ANSWER], files=[f"src/f{n:02d}.py" for n in range(1, 21)])

        code, reply = self.run_review()

        self.assertEqual((code, reply["verdict"]), (0, "pass"), reply)
        (call,) = self.calls()
        self.assertNotIn("scoped to", call["stdin"])
        self.assertTrue(reply["raw_summary"].startswith("scope: full"), reply["raw_summary"])


STYLE = "I2 src/b.py:4 the name is vague. confidence: high; unknowns: none; class: style"
FAULT = "I3 src/c.py:5 add() drops the carry. confidence: high; unknowns: none; class: fault"
MINOR_STYLE = "I4 src/d.py:6 a nit. confidence: low; unknowns: none; class: style"
ON = ["--trials", '{"review-calibration": true}']


def answer(important=(), minor=()):
    bullets = lambda items: "".join(f"- {item}\n" for item in items) or "None.\n"
    return {"stdout": payload(f"## Critical\nNone.\n## Important\n{bullets(important)}"
                              f"## Minor\n{bullets(minor)}"), "exit": 0}


def finding(text, klass, severity="important"):
    return {"class": klass, "failing_input": "", "file": text.split()[1], "rule": "",
            "severity": severity, "summary": text}


class CalibrationTest(ReviewCase):
    def test_with_the_switch_on_codex_non_faults_are_held_and_the_verdict_reads_only_the_rest(self):
        self.arrange([answer([STYLE, FAULT])])

        code, reply = self.run_review(*ON)

        self.assertEqual((code, reply["verdict"]), (0, "findings"), reply)
        self.assertEqual(reply["findings"], [finding(FAULT, "fault")])
        self.assertEqual(reply["held"], [finding(STYLE, "style")])
        self.assertEqual(reply["detail"], "1 findings, 1 held as not a fault")

    def test_a_style_finding_alone_is_held_and_the_verdict_is_pass_but_a_minor_one_stays(self):
        self.arrange([answer([STYLE], [MINOR_STYLE])])

        code, reply = self.run_review(*ON)

        self.assertEqual((code, reply["verdict"]), (0, "pass"), reply)
        self.assertEqual(reply["findings"], [finding(MINOR_STYLE, "style", "minor")])
        self.assertEqual(reply["held"], [finding(STYLE, "style")])
        self.assertEqual(reply["detail"], "1 findings, 1 held as not a fault")

    def test_a_reply_says_whether_the_switch_reached_the_review_even_when_it_held_nothing(self):
        for extra, expected in ((ON, True), (["--trials", '{"review-calibration": false}'], False), ([], False)):
            with self.subTest(extra=extra):
                self.arrange([answer([FAULT])])

                code, reply = self.run_review(*extra)

                self.assertEqual((code, reply.get("calibrated", False)), (0, expected), reply)

    def test_a_claude_fallback_reply_says_the_switch_reached_it(self):
        self.arrange([LIMIT, LIMIT], claude={"independent-fallback": {
            "review": f"## Critical\nNone.\n## Important\nNone.\n## Minor\nNone.\n"}})

        code, reply = self.run_review(*ON)

        self.assertEqual((code, reply["calibrated"]), (0, True), reply)

    def test_a_review_that_ran_no_process_says_the_switch_did_not_reach_it(self):
        self.arrange([], supported=False)

        code, reply = self.run_review(*ON)

        self.assertEqual((code, reply["verdict"], reply.get("calibrated", False)), (0, "none", False), reply)

    def test_a_held_finding_is_named_in_the_detail_even_when_nothing_blocks(self):
        self.arrange([answer([STYLE])])

        code, reply = self.run_review(*ON)

        self.assertEqual((code, reply["verdict"], reply["findings"]), (0, "pass", []), reply)
        self.assertEqual(reply["detail"], "no findings, 1 held as not a fault")

    def test_with_the_switch_false_or_no_flag_both_findings_are_kept_and_nothing_is_held(self):
        for extra in (["--trials", '{"review-calibration": false}'], ["--trials", "{}"], []):
            with self.subTest(extra=extra):
                self.arrange([answer([STYLE, FAULT])])

                code, reply = self.run_review(*extra)

                self.assertEqual((code, reply["verdict"]), (0, "findings"), reply)
                self.assertEqual(reply["findings"], [finding(STYLE, "style"), finding(FAULT, "fault")])
                self.assertEqual(reply["held"], [])

    def test_a_mixed_format_review_with_the_switch_on_never_passes_with_its_unread_fault_dropped(self):
        mixed = {"stdout": payload("## Critical\nNone.\n## Important\n1. I1 src/a.py:3 drops the carry. class: fault\n"
                                   f"- {STYLE}\n## Minor\nNone.\n"), "exit": 0}
        self.arrange([mixed, mixed])

        code, reply = self.run_review(*ON)

        self.assertEqual((code, reply["verdict"]), (0, "unavailable"), reply)
        self.assertEqual((reply["findings"], reply["held"]), ([], []))

    def test_an_unavailable_sliced_review_keeps_its_verdict_and_splits_the_findings_it_has(self):
        limit = {"when": "scoped to 1 of 21", "stdout": json.dumps({"status": 1, "error": "boom"}), "exit": 1}
        self.arrange([limit, answer([STYLE, FAULT])], files=[f"src/f{n:02d}.py" for n in range(1, 22)])

        code, reply = self.run_review(*ON)

        self.assertEqual((code, reply["verdict"]), (0, "unavailable"), reply)
        self.assertEqual(reply["findings"], [finding(FAULT, "fault")])
        self.assertEqual(reply["held"], [finding(STYLE, "style")])
        self.assertEqual(reply["detail"], "runtime: boom; 1 held as not a fault")

    def test_a_review_no_reviewer_answered_says_the_switch_did_not_reach_it_and_a_clean_answer_says_it_did(self):
        broken = {"stdout": "not json", "exit": 0}
        for answers, claude, calibrated in (([broken, broken], None, False), ([LIMIT, LIMIT], {}, False),
                                            ([CLEAN_ANSWER], None, True)):
            with self.subTest(answers=len(answers), claude=claude):
                self.arrange(answers, claude=claude)

                code, reply = self.run_review(*ON)

                self.assertEqual((code, reply.get("calibrated", False)), (0, calibrated), reply)

    def test_a_failed_fallback_returns_the_codex_reply_split(self):
        self.arrange([answer([STYLE, FAULT]), LIMIT], files=[f"src/f{n:02d}.py" for n in range(1, 22)])

        code, reply = self.run_review(*ON)

        self.assertEqual((code, reply["verdict"]), (0, "unavailable"), reply)
        self.assertNotIn("fallback", reply)
        self.assertEqual(reply["findings"], [finding(FAULT, "fault")])
        self.assertEqual(reply["held"], [finding(STYLE, "style")])

    def test_a_claude_fallbacks_findings_are_split_like_codex_s_with_the_switch_on_and_kept_with_it_off(self):
        review = {"independent-fallback": {
            "review": f"## Critical\nNone.\n## Important\n- {STYLE}\n## Minor\nNone.\n"}}
        for extra, verdict, kept, held in ((ON, "pass", [], [finding(STYLE, "style")]),
                                           ([], "findings", [finding(STYLE, "style")], [])):
            with self.subTest(extra=extra):
                self.arrange([LIMIT, LIMIT], claude=review)

                code, reply = self.run_review(*extra)

                self.assertEqual((code, reply["verdict"]), (0, verdict), reply)
                self.assertEqual((reply["findings"], reply["held"]), (kept, held))
                self.assertEqual(reply["detail"], "no findings, 1 held as not a fault" if held else "1 findings")
                self.assertIn("fallback", reply)

    def test_the_fallback_is_asked_to_end_each_finding_with_its_class(self):
        self.arrange([LIMIT, LIMIT], claude={"independent-fallback": {"review": CLEAN}})

        self.run_review(*ON)

        self.assertIn("class: style", json.dumps(self.launches()))

    def test_a_trials_value_that_is_not_a_json_map_of_bools_is_a_usage_error(self):
        self.arrange([CLEAN_ANSWER])

        for bad in ("not json", "[true]", '{"review-calibration": "yes"}'):
            with self.subTest(bad=bad):
                code, reply = self.run_review("--trials", bad)

                self.assertEqual((code, reply["verdict"]), (2, "error"), reply)


class ParseFindingsTest(unittest.TestCase):
    def test_an_indented_sub_bullet_continues_its_finding_instead_of_opening_one(self):
        raw = ("## Critical\nNone.\n## Important\n- I1 src/a.py:3 add() drops the carry.\n"
               "  - evidence: tests/t.py:9 asserts nothing\n## Minor\nNone.\n")

        self.assertEqual(independent_review.parse_findings(raw), [{
            "failing_input": "", "file": "src/a.py:3", "severity": "important", "class": "fault", "rule": "",
            "summary": "I1 src/a.py:3 add() drops the carry. - evidence: tests/t.py:9 asserts nothing"}])

    def test_each_finding_carries_its_class_and_one_without_a_class_reads_as_a_fault(self):
        raw = ("## Critical\nNone.\n## Important\n"
               "- I1 src/a.py:3 the name is vague. confidence: high; unknowns: none; class: style\n"
               "- I2 src/b.py:4 no test pins it. confidence: high; unknowns: none; class: rule P17\n"
               "- I3 src/c.py:5 add() drops the carry. confidence: high; unknowns: none\n## Minor\nNone.\n")

        findings = independent_review.parse_findings(raw)

        self.assertEqual([(f["severity"], f["file"], f["class"], f["rule"]) for f in findings], [
            ("important", "src/a.py:3", "style", ""), ("important", "src/b.py:4", "rule", "P17"),
            ("important", "src/c.py:5", "fault", "")])
        self.assertEqual([f["summary"] for f in findings], [
            "I1 src/a.py:3 the name is vague. confidence: high; unknowns: none; class: style",
            "I2 src/b.py:4 no test pins it. confidence: high; unknowns: none; class: rule P17",
            "I3 src/c.py:5 add() drops the carry. confidence: high; unknowns: none"])

    def test_only_a_class_that_ends_the_finding_counts_so_quoted_evidence_does_not_hold_a_fault(self):
        raw = ("## Critical\nNone.\n## Important\n"
               "- I1 src/a.py:3 the test quotes `class: style` as input. confidence: high; unknowns: none\n"
               "- I2 src/b.py:4 drops the carry. class: rule P17 is cited in the doc; confidence: high; unknowns: none\n"
               "- I3 src/c.py:5 drops the carry. confidence: high; unknowns: none; class: rule\n"
               "- I4 src/d.py:6 drops the carry. confidence: high; unknowns: none; class: style.\n"
               "- I5 src/e.py:7 quotes class: rule P1 then ends. confidence: high; unknowns: none; class: fault\n"
               "## Minor\nNone.\n")

        findings = independent_review.parse_findings(raw)

        self.assertEqual([(f["file"], f["class"], f["rule"]) for f in findings], [
            ("src/a.py:3", "fault", ""), ("src/b.py:4", "fault", ""), ("src/c.py:5", "fault", ""),
            ("src/d.py:6", "style", ""), ("src/e.py:7", "fault", "")])


    def test_a_class_field_must_be_one_word_after_rule_so_a_sentence_after_it_holds_no_fault(self):
        raw = ("## Critical\nNone.\n## Important\n"
               "- I1 src/a.py:3 The parser accepts class: rule P17 in the middle of a sentence. "
               "Confidence high. Unknowns none.\n"
               "- I2 src/b.py:4 drops the carry. Confidence high. Unknowns none. class: rule P17.\n## Minor\nNone.\n")

        findings = independent_review.parse_findings(raw)

        self.assertEqual([(f["file"], f["class"], f["rule"]) for f in findings], [
            ("src/a.py:3", "fault", ""), ("src/b.py:4", "rule", "P17")])


class UnreadSectionTest(unittest.TestCase):
    """A section with text but no `- ` bullet finding must fail validation, not read as a clean review."""

    def done(self, raw):
        return subprocess.CompletedProcess([], 0, payload(raw), "")

    def test_a_numbered_finding_is_a_schema_failure_not_a_clean_review(self):
        raw = ("## Critical\nNone.\n## Important\n1. I1 src/a.py:3 add() drops the carry. class: fault\n"
               "## Minor\nNone.\n")

        with self.assertRaises(independent_review.Failure) as caught:
            independent_review.validate(self.done(raw))

        self.assertEqual(caught.exception.kind, "schema")
        self.assertIn("Important", caught.exception.message)

    def test_none_with_or_without_its_full_stop_and_a_bulleted_finding_are_read(self):
        for raw in (CLEAN, "## Critical\nNone\n## Important\n- " + FINDING + "\n## Minor\nNone.\n"):
            with self.subTest(raw=raw):
                self.assertEqual(independent_review.validate(self.done(raw)), raw)

    def test_a_numbered_finding_before_the_first_bullet_is_a_schema_failure_not_a_dropped_fault(self):
        raw = ("## Critical\nNone.\n## Important\n1. I1 src/a.py:3 drops the carry. class: fault\n"
               "- I2 src/b.py:4 the name is vague. class: style\n## Minor\nNone.\n")

        with self.assertRaises(independent_review.Failure) as caught:
            independent_review.validate(self.done(raw))

        self.assertEqual(caught.exception.kind, "schema")
        self.assertEqual(independent_review.unread_sections(raw), ["Important"])

    def test_a_plain_or_indented_line_after_a_bullet_is_a_continuation_and_is_read(self):
        raw = ("## Critical\nNone.\n## Important\n- " + FINDING +
               "\n  more detail\n  2. an indented step\nnext line\n## Minor\nNone.\n")

        self.assertEqual(independent_review.unread_sections(raw), [])

    def test_a_numbered_finding_after_a_bullet_is_a_schema_failure_not_a_style_class_given_to_a_fault(self):
        raw = ("## Critical\nNone.\n## Important\n- I1 src/a.py:3 drops the carry. class: fault\n"
               "2. I2 src/b.py:4 the name is vague. class: style\n## Minor\nNone.\n")

        with self.assertRaises(independent_review.Failure) as caught:
            independent_review.validate(self.done(raw))

        self.assertEqual(caught.exception.kind, "schema")
        self.assertEqual(independent_review.unread_sections(raw), ["Important"])

    def test_the_sections_with_text_and_no_finding_are_named(self):
        raw = "## Critical\nNone.\n## Important\n1. I1 src/a.py:3 drops the carry.\n## Minor\nNone.\n"

        self.assertEqual(independent_review.unread_sections(raw), ["Important"])
        self.assertEqual(independent_review.unread_sections(CLEAN), [])


class ContractTest(unittest.TestCase):
    def test_the_tail_matches_the_codex_collaboration_skill(self):
        found = re.search(r"--model (\S+) --effort (\S+)", SKILL.read_text(encoding="utf-8"))

        self.assertEqual(found.groups(), (independent_review.MODEL, independent_review.EFFORT))

    def test_the_fallback_line_matches_the_codex_collaboration_skill(self):
        line = independent_review.FALLBACK_LINE.strip()
        controller = REPO_ROOT / "home/common/claude-code/skills/deliver-standard/deliver-standard.js"

        self.assertIn(line, SKILL.read_text(encoding="utf-8"))
        self.assertIn(line, controller.read_text(encoding="utf-8"))



class DecoratedHeadingTest(unittest.TestCase):
    """A Claude reviewer decorates the three headings; Codex writes the bare word."""

    def test_markdown_colon_and_qualifier_forms_are_the_heading(self):
        for line in ("Critical", "## Critical", "**Critical**", "Critical:", "**Critical:**", "### Critical findings",
                     "Critical (must-fix-before-merge)", "critical issues (0)"):
            with self.subTest(line=line):
                self.assertTrue(independent_review._is_heading(line, "Critical"))

    def test_a_bullet_or_a_sentence_is_not_a_heading(self):
        for line in ("- Critical: the lock is not released", "* Critical", "Critical path through the gate fails",
                     "Importantly, nothing else", "Minority of cases"):
            with self.subTest(line=line):
                self.assertFalse(any(independent_review._is_heading(line, name)
                                     for name in independent_review.HEADINGS))

    def test_a_decorated_review_parses_to_its_findings(self):
        review = "## Critical\nNone.\n\n## Important\n- F1 tests/a.py:3 the stub never fails\n\n**Minor:**\nNone."
        findings = independent_review.parse_findings(review)
        self.assertEqual(["important"], [finding["severity"] for finding in findings])

if __name__ == "__main__":
    unittest.main()
