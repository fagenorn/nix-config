"""The held check that a Mac runs no console of its own.

Run: just agent-workflow-tests
"""
import contextlib
import io
import json
import subprocess
import unittest
from pathlib import Path

from agent_tools.console import absent_check, service
from tests.test_verify_checks import committed_mode
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

ROOT = Path(__file__).resolve().parents[1]
WRAPPER = "home/common/verify-pending/checks/console-absent"
LAUNCHCTL = "/bin/launchctl"
LSOF = "/usr/sbin/lsof"
GUI = [LAUNCHCTL, "print", "gui/501/org.nixos.agent-console"]
SYSTEM = [LAUNCHCTL, "print", "system/org.nixos.agent-console"]
LISTEN = [LSOF, "-nP", "-a", "-iTCP:27184", "-sTCP:LISTEN", "-Fpc"]


def done(argv, code, out=""):
    return subprocess.CompletedProcess(argv, code, out, "")


def fake_run(answers, seen):
    """A `run` that records each argv and answers by command: a CompletedProcess or an exception."""
    def run(argv, **kwargs):
        seen.append(list(argv))
        answer = answers[argv[1] + (argv[2].split("/")[0] if argv[1] == "print" else "")]
        if isinstance(answer, BaseException):
            raise answer
        return answer
    return run


def run_check(gui, system, lsof, argv=None):
    """Run `main` on the three readings; (exit code, printed JSON, argv read)."""
    seen: list = []
    answers = {"printgui": gui, "printsystem": system, "-nP": lsof}
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = absent_check.main(
            ["--port", "27184", "--launchctl", LAUNCHCTL, "--lsof", LSOF] if argv is None else argv,
            run=fake_run(answers, seen), uid=501)
    return code, json.loads(out.getvalue()), seen


NO_SERVICE = done(GUI, 113, "")
FORWARD_ONLY = done(LISTEN, 0, "p4242\ncssh\nf5\n")


class ConsoleAbsentTest(unittest.TestCase):
    def test_a_mac_with_no_console_and_only_the_forward_is_met(self):
        seen: list = []
        answers = {"printgui": done(GUI, 113, "Could not find service"),
                   "printsystem": done(SYSTEM, 113, "Could not find service"),
                   "-nP": FORWARD_ONLY}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = absent_check.main(
                ["--port", "27184", "--launchctl", "/bin/launchctl", "--lsof", "/usr/sbin/lsof"],
                run=fake_run(answers, seen), uid=501)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue()),
                         {"gui": False, "system": False, "listeners": ["ssh"], "status": "met"})
        self.assertEqual(seen, [GUI, SYSTEM, LISTEN])
        self.assertEqual(out.getvalue().count("\n"), 1)

    def test_the_rules_in_order(self):
        rows = [
            ("nothing loaded, nothing listening", done(GUI, 113), done(SYSTEM, 113),
             done(LISTEN, 1, ""), (0, "met", None), {"listeners": []}, True),
            ("no service by 112 and 125, the forward listens", done(GUI, 112), done(SYSTEM, 125),
             done(LISTEN, 0, "p1\ncssh\n"), (0, "met", None), {}, True),
            ("launchctl gui times out", subprocess.TimeoutExpired(GUI, 10), done(SYSTEM, 113),
             FORWARD_ONLY, (75, "not_yet", "launchctl_unread"), {"gui": None, "listeners": None},
             False),
            ("launchctl gui cannot start", OSError("no launchctl"), done(SYSTEM, 113), FORWARD_ONLY,
             (75, "not_yet", "launchctl_unread"), {}, False),
            ("launchctl system exits 5", done(GUI, 113), done(SYSTEM, 5), FORWARD_ONLY,
             (75, "not_yet", "launchctl_unread"), {"gui": False, "system": None}, False),
            ("loaded in the gui domain", done(GUI, 0, "service"), done(SYSTEM, 113), FORWARD_ONLY,
             (1, "not_met", "console_loaded"), {"gui": True}, False),
            ("loaded in the system domain", done(GUI, 113), done(SYSTEM, 0, "service"),
             FORWARD_ONLY, (1, "not_met", "console_loaded"), {"system": True}, True),
            ("lsof exits 2", done(GUI, 113), done(SYSTEM, 113), done(LISTEN, 2, ""),
             (75, "not_yet", "lsof_unread"), {"listeners": None}, True),
            ("lsof exits 1 with output", done(GUI, 113), done(SYSTEM, 113),
             done(LISTEN, 1, "p1\ncssh\n"), (75, "not_yet", "lsof_unread"), {}, True),
            ("lsof cannot start", done(GUI, 113), done(SYSTEM, 113), OSError("no lsof"),
             (75, "not_yet", "lsof_unread"), {}, True),
            ("another program listens", done(GUI, 113), done(SYSTEM, 113),
             done(LISTEN, 0, "p1\ncpython3.12\nf9\n"), (1, "not_met", "port_taken"),
             {"listeners": ["python3.12"]}, True),
            ("the forward and another program listen", done(GUI, 113), done(SYSTEM, 113),
             done(LISTEN, 0, "p1\ncssh\np2\ncpython3\n"), (1, "not_met", "port_taken"),
             {"listeners": ["python3", "ssh"]}, True),
            ("a name that only starts with ssh", done(GUI, 113), done(SYSTEM, 113),
             done(LISTEN, 0, "p1\ncsshd\n"), (1, "not_met", "port_taken"), {}, True),
        ]
        for name, gui, system, lsof, expected, shown, _ in rows:
            with self.subTest(name):
                code, printed, seen = run_check(gui, system, lsof)
                self.assertEqual((code, printed["status"], printed.get("reason")), expected)
                for key, value in shown.items():
                    self.assertEqual(printed[key], value)
                listed = LISTEN in seen
                self.assertEqual(listed, expected[2] in (None, "port_taken", "lsof_unread"))

    def test_the_port_defaults_to_the_console_port(self):
        code, _, seen = run_check(done(GUI, 113), done(SYSTEM, 113), FORWARD_ONLY, argv=[])
        self.assertEqual(code, 0)
        self.assertEqual(seen[-1], ["/usr/sbin/lsof", "-nP", "-a", f"-iTCP:{service.DEFAULT_PORT}",
                                    "-sTCP:LISTEN", "-Fpc"])
        self.assertEqual(service.DEFAULT_PORT, 27184)
        self.assertEqual(absent_check.LABEL, "org.nixos.agent-console")


class WrapperTest(unittest.TestCase):
    def test_the_wrapper_is_committed_executable_and_runs_the_module(self):
        self.assertEqual(committed_mode(WRAPPER), "100755")
        lines = (ROOT / WRAPPER).read_text().splitlines()
        self.assertIn('PYTHONPATH=python exec python3 -m agent_tools.console.absent_check "$@"', lines)


if __name__ == "__main__":
    unittest.main()
