"""The held check that a Mac runs no console of its own.

Run: just agent-workflow-tests
"""
import contextlib
import io
import json
import socket
import subprocess
import unittest
from pathlib import Path

from agent_tools.console import service
from agent_tools.verification import console_absent_check as absent_check
from tests.test_verify_checks import committed_mode
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "integration"  # the wrapper case reads the git index

ROOT = Path(__file__).resolve().parents[1]
WRAPPER = "home/common/verify-pending/checks/console-absent"
LAUNCHCTL = "/bin/launchctl"
LSOF = "/usr/sbin/lsof"
GUI = [LAUNCHCTL, "print", "gui/501/org.nixos.agent-console"]
SYSTEM = [LAUNCHCTL, "print", "system/org.nixos.agent-console"]
LISTEN = [LSOF, "-nP", "-a", "-iTCP:27184", "-sTCP:LISTEN", "-Fpcn"]


def done(argv, code, out="", err=""):
    return subprocess.CompletedProcess(argv, code, out, err)


def fake_run(answers, seen):
    """A `run` that records each argv and answers by command: a CompletedProcess or an exception."""
    def run(argv, **kwargs):
        seen.append(list(argv))
        answer = answers[argv[1] + (argv[2].split("/")[0] if argv[1] == "print" else "")]
        if isinstance(answer, BaseException):
            raise answer
        return answer
    return run


def run_check(gui, system, lsof, argv=None, in_use=False):
    """Run `main` on three readings and a bind finding the port `in_use`: (exit code, JSON, argv read)."""
    seen: list = []
    answers = {"printgui": gui, "printsystem": system, "-nP": lsof}
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = absent_check.main(
            ["--port", "27184", "--launchctl", LAUNCHCTL, "--lsof", LSOF] if argv is None else argv,
            run=fake_run(answers, seen), uid=501, in_use=lambda port: in_use)
    return code, json.loads(out.getvalue()), seen


NO_SERVICE = done(GUI, 113, "")
FORWARD_ONLY = done(LISTEN, 0, "p4242\ncssh\nf5\nn127.0.0.1:27184\n")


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
                run=fake_run(answers, seen), uid=501, in_use=lambda port: False)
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
             done(LISTEN, 0, "p1\ncssh\nn127.0.0.1:27184\n"), (0, "met", None), {}, True),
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
             FORWARD_ONLY, (1, "not_met", "console_loaded"), {"system": True}, False),
            ("loaded in the gui domain, the system query errors", done(GUI, 0, "service"),
             done(SYSTEM, 5), FORWARD_ONLY, (1, "not_met", "console_loaded"),
             {"gui": True, "system": None}, False),
            ("loaded in the gui domain, the system query times out", done(GUI, 0, "service"),
             subprocess.TimeoutExpired(SYSTEM, 10), FORWARD_ONLY,
             (1, "not_met", "console_loaded"), {"gui": True, "system": None}, False),
            ("loaded in the system domain, the gui query errors", done(GUI, 5),
             done(SYSTEM, 0, "service"), FORWARD_ONLY, (1, "not_met", "console_loaded"),
             {"gui": None, "system": True}, False),
            ("lsof exits 2", done(GUI, 113), done(SYSTEM, 113), done(LISTEN, 2, ""),
             (75, "not_yet", "lsof_unread"), {"listeners": None}, True),
            ("lsof exits 1 with output", done(GUI, 113), done(SYSTEM, 113),
             done(LISTEN, 1, "p1\ncssh\n"), (75, "not_yet", "lsof_unread"), {}, True),
            ("lsof cannot start", done(GUI, 113), done(SYSTEM, 113), OSError("no lsof"),
             (75, "not_yet", "lsof_unread"), {}, True),
            ("lsof reports a diagnostic and no output", done(GUI, 113), done(SYSTEM, 113),
             done(LISTEN, 1, "", "lsof: WARNING: can't stat() fs"),
             (75, "not_yet", "lsof_unread"), {"listeners": None}, True),
            ("lsof reports a diagnostic beside the forward", done(GUI, 113), done(SYSTEM, 113),
             done(LISTEN, 0, "p1\ncssh\nn127.0.0.1:27184\n", "lsof: WARNING: partial"),
             (75, "not_yet", "lsof_unread"), {}, True),
            ("another program listens", done(GUI, 113), done(SYSTEM, 113),
             done(LISTEN, 0, "p1\ncpython3.12\nf9\nn127.0.0.1:27184\n"), (1, "not_met", "port_taken"),
             {"listeners": ["python3.12"]}, True),
            ("the forward and another program listen", done(GUI, 113), done(SYSTEM, 113),
             done(LISTEN, 0, "p1\ncssh\nn127.0.0.1:27184\np2\ncpython3\nn*:27184\n"),
             (1, "not_met", "port_taken"), {"listeners": ["python3", "ssh"]}, True),
            ("a name that only starts with ssh", done(GUI, 113), done(SYSTEM, 113),
             done(LISTEN, 0, "p1\ncsshd\nn127.0.0.1:27184\n"), (1, "not_met", "port_taken"), {}, True),
            ("another program holds the wildcard", done(GUI, 113), done(SYSTEM, 113),
             done(LISTEN, 0, "p1\ncpython3\nn*:27184\n"), (1, "not_met", "port_taken"), {}, True),
            ("another program holds the ipv6 wildcard", done(GUI, 113), done(SYSTEM, 113),
             done(LISTEN, 0, "p1\ncpython3\nn[::]:27184\n"), (1, "not_met", "port_taken"), {}, True),
            ("another program holds only ::1, the forward holds 127.0.0.1", done(GUI, 113),
             done(SYSTEM, 113),
             done(LISTEN, 0, "p1\ncssh\nn127.0.0.1:27184\np2\ncpython3\nn[::1]:27184\n"),
             (0, "met", None), {"listeners": ["ssh"]}, True),
            ("another program holds only a LAN address", done(GUI, 113), done(SYSTEM, 113),
             done(LISTEN, 0, "p2\ncpython3\nn192.168.1.20:27184\n"), (0, "met", None),
             {"listeners": []}, True),
            ("one process holds ::1 and 127.0.0.1", done(GUI, 113), done(SYSTEM, 113),
             done(LISTEN, 0, "p2\ncpython3\nn[::1]:27184\nn127.0.0.1:27184\n"),
             (1, "not_met", "port_taken"), {"listeners": ["python3"]}, True),
        ]
        for name, gui, system, lsof, expected, shown, listed in rows:
            with self.subTest(name):
                code, printed, seen = run_check(gui, system, lsof)
                self.assertEqual((code, printed["status"], printed.get("reason")), expected)
                for key, value in shown.items():
                    self.assertEqual(printed[key], value)
                self.assertEqual(LISTEN in seen, listed)

    def test_a_listener_lsof_cannot_attribute_is_not_yet_never_free(self):
        """Another user's socket is absent from an unprivileged `lsof`; only the bind sees it."""
        for name, lsof, in_use, expected in [
            ("lsof empty, the port is in use", done(LISTEN, 1, ""), True,
             (75, "not_yet", "listener_unread")),
            ("lsof empty, the bind cannot be read", done(LISTEN, 1, ""), None,
             (75, "not_yet", "listener_unread")),
            ("lsof names only ::1, the port is in use", done(LISTEN, 0, "p2\ncpython3\nn[::1]:27184\n"),
             True, (75, "not_yet", "listener_unread")),
            ("lsof empty, the port is free", done(LISTEN, 1, ""), False, (0, "met", None)),
            ("the forward is named, the bind is not asked", done(LISTEN, 0, "p1\ncssh\nn127.0.0.1:27184\n"),
             "unasked", (0, "met", None)),
        ]:
            with self.subTest(name):
                if in_use == "unasked":
                    def asked(port):
                        raise AssertionError("bound the port though the forward was named")
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        code = absent_check.main(
                            ["--port", "27184", "--launchctl", LAUNCHCTL, "--lsof", LSOF],
                            run=fake_run({"printgui": done(GUI, 113), "printsystem": done(SYSTEM, 113),
                                          "-nP": lsof}, []), uid=501, in_use=asked)
                    printed = json.loads(out.getvalue())
                else:
                    code, printed, _ = run_check(done(GUI, 113), done(SYSTEM, 113), lsof, in_use=in_use)
                self.assertEqual((code, printed["status"], printed.get("reason")), expected)

    def test_the_bind_reads_a_held_port_and_a_free_one(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
            holder.bind(("127.0.0.1", 0))
            holder.listen()
            self.assertIs(absent_check.port_in_use(holder.getsockname()[1]), True)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        self.assertIs(absent_check.port_in_use(port), False)

    def test_the_port_defaults_to_the_console_port(self):
        code, _, seen = run_check(done(GUI, 113), done(SYSTEM, 113), FORWARD_ONLY, argv=[])
        self.assertEqual(code, 0)
        self.assertEqual(seen[-1], ["/usr/sbin/lsof", "-nP", "-a", f"-iTCP:{service.DEFAULT_PORT}",
                                    "-sTCP:LISTEN", "-Fpcn"])
        self.assertEqual(service.DEFAULT_PORT, 27184)
        self.assertEqual(absent_check.LABEL, "org.nixos.agent-console")


class WrapperTest(unittest.TestCase):
    def test_the_wrapper_is_committed_executable_and_runs_the_module(self):
        self.assertEqual(committed_mode(WRAPPER), "100755")
        lines = (ROOT / WRAPPER).read_text().splitlines()
        self.assertIn('PYTHONPATH=python exec python3 -m agent_tools.verification.console_absent_check "$@"', lines)


if __name__ == "__main__":
    unittest.main()
