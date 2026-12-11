"""The nudge commands: the relay and the wake that tell a manager to read its inbox (#889).

Run: just agent-workflow-tests
"""
import dataclasses
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.console import manager, nudge as nudge_module
from agent_tools.console.nudge import (NUDGE_TEXT, RELAY, RESTART_TEXT, REVIVE, UNKNOWN_SESSION,
                                       WAKE, Nudge, NudgeFailed, nudge_command, nudger_for,
                                       run_nudge)
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)
from .process_liveness import process_alive

SID = "a" * 16
NAME = "owner/p01 sprint " + SID


class NudgeCommandTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name

    def nudge(self, route=RELAY, session_id="s-1", root=None):
        return Nudge(SID, route, NAME, session_id, "work", self.root if root is None else root)

    def fake(self, stdout="", returncode=0, stderr=b"", raises=None):
        calls = []

        def run(argv, **kwargs):
            calls.append((argv, kwargs))
            if raises is not None:
                raise raises
            if hasattr(kwargs["stdout"], "write"):
                kwargs["stdout"].write(stdout.encode())
            kwargs["stderr"].write(stderr)
            return subprocess.CompletedProcess(argv, returncode)
        run.calls = calls
        return run

    def test_the_relay_command_sends_the_fixed_sentence_to_the_session_by_name(self):
        argv = nudge_command(self.nudge(RELAY), "linux")
        prompt = ('Use the SendMessage tool exactly once, to the peer session named "' + NAME
                  + '", with this message and nothing else: ' + NUDGE_TEXT
                  + " Then print SENT on its own line if the tool reported the message sent "
                    "or accepted, otherwise print FAILED.")
        self.assertEqual(
            ["claude-account", "run", "-p", "--tools", "SendMessage,ListAgents",
             "--allowedTools", "SendMessage", "--strict-mcp-config", "--no-session-persistence",
             prompt], argv)
        self.assertIn(NUDGE_TEXT, argv[-1])
        self.assertIn('"owner/p01 sprint ' + SID + '"', argv[-1])
        self.assertEqual(
            'A message is waiting for you on the console. Run "sprint inbox" now and act on '
            "what it returns.", NUDGE_TEXT)
        self.assertNotIn("owner", NUDGE_TEXT)

    def test_the_continue_command_relays_the_idle_sentence_to_the_session_by_name(self):
        it = Nudge(SID, nudge_module.CONTINUE, NAME, "s-1", "work", "/r")
        argv = nudge_command(it, "linux")
        prompt = ('Use the SendMessage tool exactly once, to the peer session named "' + NAME
                  + '", with this message and nothing else: ' + nudge_module.CONTINUE_TEXT
                  + " Then print SENT on its own line if the tool reported the message sent "
                    "or accepted, otherwise print FAILED.")
        self.assertEqual(
            ["claude-account", "run", "-p", "--tools", "SendMessage,ListAgents",
             "--allowedTools", "SendMessage", "--strict-mcp-config", "--no-session-persistence",
             prompt], argv)
        self.assertIn(nudge_module.CONTINUE_TEXT, argv[-1])
        self.assertNotIn(NUDGE_TEXT, argv[-1])
        self.assertIn('"' + NAME + '"', argv[-1])

    def test_a_relay_to_a_bypass_manager_runs_its_sender_in_bypass_with_only_the_messaging_tools(self):
        for route, text in ((RELAY, NUDGE_TEXT), (nudge_module.CONTINUE, nudge_module.CONTINUE_TEXT)):
            with self.subTest(route=route):
                n = Nudge(SID, route, NAME, "s-1", "work", self.root, sender_bypass=True)
                argv = nudge_command(n, "linux")
                self.assertEqual(
                    ["claude-account", "run", "-p", "--permission-mode", "bypassPermissions",
                     "--tools", "SendMessage,ListAgents", "--allowedTools", "SendMessage",
                     "--strict-mcp-config", "--no-session-persistence",
                     nudge_module.relay_prompt(NAME, text)], argv)
                self.assertNotIn("--mcp-config", argv)

    def test_each_relay_tool_list_ends_at_a_flag_and_the_prompt_is_last(self):
        for bypass in (False, True):
            for route, text in ((RELAY, NUDGE_TEXT),
                                (nudge_module.CONTINUE, nudge_module.CONTINUE_TEXT)):
                with self.subTest(bypass=bypass, route=route):
                    n = Nudge(SID, route, NAME, "s-1", "work", self.root, sender_bypass=bypass)
                    argv = nudge_command(n, "linux")
                    lists = [i for i, part in enumerate(argv) if part in ("--tools", "--allowedTools")]
                    self.assertEqual(2, len(lists))
                    for i in lists:
                        self.assertTrue(argv[i + 2].startswith("--"))
                    self.assertEqual(nudge_module.relay_prompt(NAME, text), argv[-1])

    def test_the_wake_and_revive_ignore_the_sender_mode(self):
        for route in (WAKE, REVIVE):
            for settings in (None, "/s/x"):
                with self.subTest(route=route, settings=settings):
                    self.assertEqual(
                        nudge_command(Nudge(SID, route, NAME, "s-1", "work", self.root, settings,
                                            sender_bypass=False), "linux"),
                        nudge_command(Nudge(SID, route, NAME, "s-1", "work", self.root, settings,
                                            sender_bypass=True), "linux"))

    def test_the_idle_sentence_is_fixed_and_names_recap_then_inbox(self):
        text = nudge_module.CONTINUE_TEXT
        self.assertEqual(
            'The console found you idle while your sprint has work. Run "sprint recap", then '
            '"sprint inbox", and go on with the next step.', text)
        self.assertLess(text.index("sprint recap"), text.index("sprint inbox"))

    def test_the_wake_command_resumes_the_session_in_place_in_its_own_scope(self):
        self.assertEqual(
            ["systemd-run", "--user", "--scope", "--quiet", "--collect",
             "--description=agent manager " + NAME, "--", "claude-account", "run",
             "--resume", "s-1", "--bg", NUDGE_TEXT],
            nudge_command(self.nudge(WAKE), "linux"))

    def test_the_revive_command_resumes_in_place_with_the_restart_sentence(self):
        revive = Nudge("0123456789abcdef", REVIVE, "p sprint 0123456789abcdef", "s-1", "work",
                       "/srv")
        self.assertEqual(
            ["systemd-run", "--user", "--scope", "--quiet", "--collect",
             "--description=agent manager p sprint 0123456789abcdef", "--", "claude-account",
             "run", "--resume", "s-1", "--bg", RESTART_TEXT],
            nudge_command(revive, "linux"))

    def test_a_wake_with_settings_passes_the_session_name_and_settings_file_again(self):
        settings = "/s/" + SID + ".settings.json"
        for route, text in ((WAKE, NUDGE_TEXT), (REVIVE, RESTART_TEXT)):
            with self.subTest(route=route):
                n = Nudge(SID, route, NAME, "s-1", "work", self.root, settings)
                self.assertEqual(
                    ["systemd-run", "--user", "--scope", "--quiet", "--collect",
                     "--description=agent manager " + NAME, "--", "claude-account", "run",
                     "--resume", "s-1", "--bg", "--name", NAME, "--settings", settings, text],
                    nudge_command(n, "linux"))

    def test_a_wake_without_settings_carries_no_name_or_settings_flag(self):
        for route, text in ((WAKE, NUDGE_TEXT), (REVIVE, RESTART_TEXT)):
            with self.subTest(route=route):
                argv = nudge_command(self.nudge(route), "linux")
                self.assertNotIn("--name", argv)
                self.assertNotIn("--settings", argv)
                self.assertEqual(text, argv[-1])
        self.assertEqual(
            nudge_command(self.nudge(RELAY), "linux"),
            nudge_command(Nudge(SID, RELAY, NAME, "s-1", "work", self.root, "/s/x"), "linux"))

    def test_a_macos_wake_resumes_the_session_in_its_own_session(self):
        settings = "/s/" + SID + ".settings.json"
        for route, text in ((WAKE, NUDGE_TEXT), (REVIVE, RESTART_TEXT)):
            for path, flags in ((None, []), (settings, ["--name", NAME, "--settings", settings])):
                with self.subTest(route=route, settings=path):
                    n = Nudge(SID, route, NAME, "s-1", "work", self.root, path)
                    self.assertEqual(
                        ["claude-account", "run", "--resume", "s-1", "--bg", *flags, text],
                        nudge_command(n, "darwin"))

    def test_a_macos_relay_is_the_linux_relay(self):
        for route in (RELAY, nudge_module.CONTINUE):
            for bypass in (False, True):
                with self.subTest(route=route, bypass=bypass):
                    n = Nudge(SID, route, NAME, "s-1", "work", self.root, sender_bypass=bypass)
                    self.assertEqual(nudge_command(n, "linux"), nudge_command(n, "darwin"))

    def test_run_nudge_on_macos_starts_a_wake_in_its_own_session(self):
        run = self.fake()
        run_nudge(self.nudge(WAKE), platform="darwin", run=run,
                  environ={"PATH": "/p", "HOME": "/h"})
        self.assertEqual(1, len(run.calls))
        argv, kwargs = run.calls[0]
        self.assertEqual("claude-account", argv[0])
        self.assertIs(True, kwargs["start_new_session"])

    def test_nudge_tools_name_what_each_platform_runs(self):
        self.assertEqual(nudge_module.NUDGE_TOOLS, nudge_module.nudge_tools("linux"))
        self.assertEqual(("claude-account",), nudge_module.nudge_tools("darwin"))
        self.assertEqual((), nudge_module.nudge_tools("win32"))

    def listing(self, stdout="", returncode=0, stderr=b"", raises=None):
        calls = []

        def run(argv, **kwargs):
            calls.append((argv, kwargs))
            if raises is not None:
                raise raises
            kwargs["stdout"].write(stdout.encode() if isinstance(stdout, str) else stdout)
            kwargs["stderr"].write(stderr)
            return subprocess.CompletedProcess(argv, returncode)
        run.calls = calls
        return run

    def test_the_full_listing_reads_every_session_id_under_the_profile(self):
        run = self.listing(json.dumps([
            {"kind": "background", "id": "0123abcd", "sessionId": "s-1", "state": "stopped"},
            {"kind": "background", "sessionId": "s-2", "state": "done"},
            {"kind": "interactive", "pid": 7, "sessionId": "s-3"},
            {"kind": "background", "sessionId": ""}, "junk", {"kind": "background"}]))
        environ = {"HOME": "/h", "PATH": "/bin", "CLAUDE_CONFIG_DIR": "/c",
                   "CONSOLE_SPRINT_SECRET": "x"}
        ids = nudge_module.read_full_listing("work", self.root, run=run, environ=environ)
        self.assertEqual(frozenset({"s-1", "s-2", "s-3"}), ids)
        self.assertEqual(1, len(run.calls))
        argv, kwargs = run.calls[0]
        self.assertEqual(["claude-account", "run", "agents", "--json", "--all"], argv)
        self.assertEqual(self.root, kwargs["cwd"])
        self.assertEqual("work", kwargs["env"]["CLAUDE_ACCOUNT"])
        self.assertNotIn("CLAUDE_CONFIG_DIR", kwargs["env"])
        self.assertNotIn("CONSOLE_SPRINT_SECRET", kwargs["env"])
        self.assertIs(subprocess.DEVNULL, kwargs["stdin"])
        self.assertIsNot(subprocess.PIPE, kwargs["stdout"])
        self.assertIsNot(subprocess.PIPE, kwargs["stderr"])
        self.assertIs(True, kwargs["start_new_session"])
        self.assertEqual(30, kwargs["timeout"])

    def test_the_full_entries_keep_each_sessions_name(self):
        run = self.listing(json.dumps([{"sessionId": "a", "name": "n a"}, "junk",
                                       {"name": "no id"}]))
        environ = {"HOME": "/h", "PATH": "/bin"}
        entries = nudge_module.read_full_entries("work", self.root, run=run, environ=environ)
        self.assertEqual([{"sessionId": "a", "name": "n a"}, {"name": "no id"}], entries)

    def test_an_unreadable_full_listing_raises_one_line_reasons(self):
        cases = [
            ("the listing is not a JSON array", self.root, dict(stdout="not json")),
            ("the listing is not a JSON array", self.root, dict(stdout='{"a": 1}')),
            ("the listing is not a JSON array", self.root, dict(stdout=b"\xff\xfe")),
            ("auth expired", self.root, dict(returncode=1, stderr=b"first\nauth expired\n\n")),
            ("the listing exited 3", self.root, dict(returncode=3)),
            ("claude-account is not installed", self.root, dict(raises=FileNotFoundError())),
            ("the listing did not return within 30 s", self.root,
             dict(raises=subprocess.TimeoutExpired("claude-account", 30))),
            ("the project root /nonexistent/root is not a directory", "/nonexistent/root", {}),
        ]
        for reason, cwd, kwargs in cases:
            with self.subTest(reason=reason, kwargs=kwargs):
                run = self.listing(**kwargs)
                with self.assertRaises(nudge_module.ListingUnreadable) as raised:
                    nudge_module.read_full_listing("work", cwd, run=run, environ={})
                self.assertEqual(reason, str(raised.exception))
                if cwd != self.root:
                    self.assertEqual([], run.calls)

    def test_full_lister_for_is_linux_and_macos_only(self):
        self.assertIs(nudge_module.read_full_listing, nudge_module.full_lister_for("linux"))
        self.assertIs(nudge_module.read_full_listing, nudge_module.full_lister_for("darwin"))
        self.assertIsNone(nudge_module.full_lister_for("win32"))

    def test_the_restart_sentence_is_fixed_and_names_contract_then_recap(self):
        self.assertEqual(
            'The console restarted this session because it had stopped while its sprint had '
            'work. Run "sprint contract", then "sprint recap", and go on.', RESTART_TEXT)
        self.assertLess(RESTART_TEXT.index("sprint contract"), RESTART_TEXT.index("sprint recap"))

    def test_a_revive_without_a_session_runs_nothing(self):
        run = self.fake()
        with self.assertRaises(NudgeFailed) as raised:
            run_nudge(self.nudge(REVIVE, session_id=None), platform="linux", run=run, environ={})
        self.assertEqual(UNKNOWN_SESSION, str(raised.exception))
        self.assertEqual([], run.calls)

    def test_there_is_no_command_on_an_unsupported_host(self):
        self.assertIsNone(nudge_command(self.nudge(RELAY), "win32"))

    def test_no_argv_element_or_environment_value_carries_anything_but_the_fixed_sentence(self):
        self.assertEqual(
            {"sprint_id", "route", "session_name", "session_id", "profile", "cwd", "settings",
             "sender_bypass"},
            {f.name for f in dataclasses.fields(Nudge)})
        environ = {"HOME": "/h", "PATH": "/bin", "CONSOLE_SPRINT_SECRET": "x",
                   "CONSOLE_SPRINT_ID": SID, "CLAUDE_CONFIG_DIR": "/c"}
        for route in (RELAY, WAKE):
            run = self.fake(stdout="SENT\n")
            run_nudge(self.nudge(route), platform="linux", run=run, environ=environ)
            self.assertEqual(1, len(run.calls))
            argv, kwargs = run.calls[0]
            env = kwargs["env"]
            self.assertEqual("work", env["CLAUDE_ACCOUNT"])
            self.assertEqual("/h/.agents/bin:/bin", env["PATH"])
            for dropped in ("CONSOLE_SPRINT_SECRET", "CONSOLE_SPRINT_ID", "CLAUDE_CONFIG_DIR"):
                self.assertNotIn(dropped, env)
            for value in env.values():
                self.assertNotIn(NUDGE_TEXT, value)
        with self.subTest(route="bypass relay"):
            run = self.fake(stdout="SENT\n")
            run_nudge(Nudge(SID, RELAY, NAME, "s-1", "work", self.root, sender_bypass=True),
                      platform="linux", run=run, environ=environ)
            argv, kwargs = run.calls[0]
            self.assertEqual([argv[-1]], [part for part in argv if "sprint" in part])
            for value in kwargs["env"].values():
                self.assertNotIn(NUDGE_TEXT, value)
        with self.subTest(route=nudge_module.CONTINUE):
            run = self.fake(stdout="SENT\n")
            run_nudge(self.nudge(nudge_module.CONTINUE), platform="linux", run=run,
                      environ=environ)
            argv, kwargs = run.calls[0]
            self.assertEqual([argv[-1]], [part for part in argv if "sprint" in part])
            self.assertEqual(nudge_module.relay_prompt(NAME, nudge_module.CONTINUE_TEXT), argv[-1])
            self.assertNotIn(NUDGE_TEXT, argv[-1])
            for value in kwargs["env"].values():
                self.assertNotIn(nudge_module.CONTINUE_TEXT, value)
        with self.subTest(route=REVIVE):
            run = self.fake()
            run_nudge(self.nudge(REVIVE), platform="linux", run=run, environ=environ)
            argv, kwargs = run.calls[0]
            self.assertEqual([RESTART_TEXT], [part for part in argv if "sprint" in part
                                              and part != NAME and "--description" not in part])
            self.assertEqual(RESTART_TEXT, argv[-1])
            for value in kwargs["env"].values():
                self.assertNotIn(RESTART_TEXT, value)
                self.assertNotIn(NUDGE_TEXT, value)
            self.assertTrue(hasattr(kwargs["stdout"], "write"))  # read for a copy's `backgrounded` line (#2445)
            self.assertEqual(nudge_module.WAKE_TIMEOUT, kwargs["timeout"])

    def test_a_relay_is_delivered_only_when_it_prints_sent(self):
        run_nudge(self.nudge(RELAY), platform="linux", environ={},
                  run=self.fake(stdout="working...\nSENT\n"))
        with self.assertRaises(NudgeFailed) as raised:
            run_nudge(self.nudge(RELAY), platform="linux", environ={},
                      run=self.fake(stdout="FAILED\n"))
        self.assertEqual("the relay did not confirm the message", str(raised.exception))

    def test_a_wake_that_prints_the_id_of_another_session_started_a_copy(self):
        resumed = "abcd1234-0000-4000-8000-000000000000"
        for route in (WAKE, REVIVE, nudge_module.RETRY_WAKE):
            with self.subTest(route=route), self.assertRaises(nudge_module.CopyStarted) as raised:
                run_nudge(self.nudge(route, session_id=resumed), platform="linux", environ={},
                          run=self.fake(stdout="\x1b[2mbackgrounded \u00b7 ffff9999 \u00b7 " + NAME + "\x1b[0m\n"))
            self.assertEqual("ffff9999", raised.exception.short_id)
            self.assertIsInstance(raised.exception, NudgeFailed)
        for printed in ("", "backgrounded \u00b7 abcd1234\n", "resumed\n"):  # the same session, or no id at all
            with self.subTest(printed=printed):
                run_nudge(self.nudge(WAKE, session_id=resumed), platform="linux", environ={},
                          run=self.fake(stdout=printed))

    def test_a_continue_relay_is_delivered_only_when_it_prints_sent(self):
        run = self.fake(stdout="SENT\n")
        run_nudge(self.nudge(nudge_module.CONTINUE, session_id=None), platform="linux",
                  environ={}, run=run)
        self.assertEqual(nudge_module.RELAY_TIMEOUT, run.calls[0][1]["timeout"])
        with self.assertRaises(NudgeFailed) as raised:
            run_nudge(self.nudge(nudge_module.CONTINUE), platform="linux", environ={},
                      run=self.fake(stdout="FAILED\n"))
        self.assertEqual(nudge_module.UNCONFIRMED_TEXT, str(raised.exception))

    def test_failures_are_one_line_reasons(self):
        def reason(nudge, platform="linux", **fake):
            run = self.fake(**fake)
            with self.assertRaises(NudgeFailed) as raised:
                run_nudge(nudge, platform=platform, environ={}, run=run)
            return str(raised.exception), run

        self.assertEqual(manager.UNAVAILABLE_TEXT, reason(self.nudge(), "win32")[0])
        gone = str(Path(self.root) / "missing")
        self.assertEqual(f"the project root {gone} is not a directory",
                         reason(self.nudge(root=gone))[0])
        self.assertEqual("claude-account is not installed",
                         reason(self.nudge(RELAY), raises=FileNotFoundError())[0])
        self.assertEqual("systemd-run is not installed",
                         reason(self.nudge(WAKE), raises=FileNotFoundError())[0])
        timeout = subprocess.TimeoutExpired("x", 1)
        self.assertEqual("the nudge did not return within 180 s",
                         reason(self.nudge(RELAY), raises=timeout)[0])
        self.assertEqual("the nudge did not return within 60 s",
                         reason(self.nudge(WAKE), raises=timeout)[0])
        self.assertEqual("last line", reason(self.nudge(WAKE), returncode=1,
                                             stderr=b"a\n\nlast line\n")[0])
        self.assertEqual("the nudge exited 3", reason(self.nudge(WAKE), returncode=3)[0])
        text, run = reason(self.nudge(WAKE, session_id=None))
        self.assertEqual("the manager's session is not known", text)
        self.assertEqual([], run.calls)

    def test_the_runner_never_pipes_and_runs_in_its_own_session(self):
        for route, timeout in ((RELAY, 180), (WAKE, 60)):
            run = self.fake(stdout="SENT\n")
            run_nudge(self.nudge(route), platform="linux", environ={}, run=run)
            kwargs = run.calls[0][1]
            self.assertIs(subprocess.DEVNULL, kwargs["stdin"])
            self.assertNotEqual(subprocess.PIPE, kwargs["stderr"])
            self.assertTrue(hasattr(kwargs["stderr"], "write"))
            self.assertTrue(hasattr(kwargs["stdout"], "write"))
            self.assertIs(True, kwargs["start_new_session"])
            self.assertEqual(self.root, kwargs["cwd"])
            self.assertEqual(timeout, kwargs["timeout"])
            self.assertIs(False, kwargs["check"])

    def test_a_timed_out_nudge_leaves_no_process_of_its_group_running(self):
        home = Path(self.root) / "home"
        (home / ".agents" / "bin").mkdir(parents=True)
        pidfile = Path(self.root) / "child.pid"
        wrapper = home / ".agents" / "bin" / "claude-account"
        wrapper.write_text(f"#!/bin/sh\nsleep 60 &\necho $! > {pidfile}\nwait\n")
        wrapper.chmod(0o755)
        environ = {"HOME": str(home), "PATH": os.environ["PATH"]}
        with mock.patch.object(nudge_module, "RELAY_TIMEOUT", 2):
            with self.assertRaises(NudgeFailed) as raised:
                run_nudge(self.nudge(RELAY), platform="linux", environ=environ)
        self.assertEqual("the nudge did not return within 2 s", str(raised.exception))
        child = int(pidfile.read_text())
        real_reader = process_alive
        gone = []

        def reader_that_turns_alive(pid):
            # After its first gone answer every read says alive, as a reaping state misread or a reused pid does to a
            # second read: only an assertion on the read that ended the wait passes through it.
            if gone:
                return True
            answer = real_reader(pid)
            if not answer:
                gone.append(pid)
            return answer

        reader = mock.patch("tests.test_console_nudge.process_alive", reader_that_turns_alive)
        reader.start()
        self.addCleanup(reader.stop)
        deadline = time.monotonic() + 10
        alive = process_alive(child)
        while alive and time.monotonic() < deadline:
            time.sleep(0.01)
            alive = process_alive(child)
        self.assertFalse(alive)  # the observation that ended the wait: a second read could meet a reused pid

    def test_nudger_for_is_linux_and_macos_only(self):
        self.assertIs(run_nudge, nudger_for("linux"))
        self.assertIs(run_nudge, nudger_for("darwin"))
        self.assertIsNone(nudger_for("win32"))


if __name__ == "__main__":
    unittest.main()
