"""The console's own read of a project's declared read-only production routes (#2784, ADR-console-151).

Run: just agent-workflow-tests
"""

import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.console import production_read, project_question
from agent_tools.system import forge_api

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "fast"
ROOT = "/p/root"
NOW = "2026-12-14T09:15:00+00:00"
ROUTE = project_question.Route("live-version", ("devenv", "shell", "--", "just", "version"), ROOT)
OTHER = project_question.Route("queue", ("just", "queue"), ROOT)
TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"


def completed(argv, code=0, out="", err=""):
    return subprocess.CompletedProcess(argv, code, out, err)


class Runner:
    """A fake `subprocess.run`: each route's argv maps to a result or an exception to raise."""

    def __init__(self, outcomes):
        self.outcomes, self.calls = outcomes, []

    def __call__(self, argv, **kwargs):
        argv = tuple(argv)
        if argv[3:5] == ("sh", "-c"):  # started behind a marker line: the declared argv is what follows the marker word
            argv = argv[:3] + argv[7:]
        self.calls.append((argv, kwargs))
        outcome = self.outcomes[argv]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def read(routes, outcomes, **kwargs):
    runner = Runner(outcomes)
    results = production_read.read_production(routes, run=runner, env={"PATH": "/bin"}, clock=lambda: NOW, **kwargs)
    return results, runner


class ProductionReadTest(unittest.TestCase):
    def test_a_read_that_fails_is_carried_as_a_named_failure_with_its_reason(self):
        cases = {
            "exit": (completed(ROUTE.argv, 1, "", "warming up\nerror: no such queue\n"), "exited 1: error: no such queue"),
            "missing": (FileNotFoundError(2, "No such file"), "devenv is not installed here"),
            "slow": (subprocess.TimeoutExpired(ROUTE.argv, 7), "gave no answer within 7 s"),
            "secret": (completed(ROUTE.argv, 2, "", f"token {TOKEN}\n"),
                       f"exited 2: {project_question.WITHHELD_TEXT}"),
            "silent": (completed(ROUTE.argv, 3, "", ""), "exited 3"),
        }
        for name, (outcome, reason) in cases.items():
            with self.subTest(name):
                results, _ = read([ROUTE], {ROUTE.argv: outcome}, timeout=7)
                self.assertEqual(results, [{"id": "live-version", "state": "failed", "reason": reason, "at": NOW}])
                self.assertNotIn(TOKEN, repr(results))

    def test_a_passing_route_gives_its_output_cut_to_the_cap_and_withheld(self):
        out = "version 1.79.0\n" + f"key {TOKEN}\n" + "x" * (production_read.MAX_OUTPUT_CHARS * 2)
        results, runner = read([ROUTE, OTHER], {ROUTE.argv: completed(ROUTE.argv, 0, out), OTHER.argv: completed(OTHER.argv, 0, "3 queued\n")})
        self.assertEqual([r["id"] for r in results], ["live-version", "queue"])
        first, second = results
        self.assertEqual((first["state"], first["at"]), ("ok", NOW))
        self.assertLessEqual(len(first["output"]), production_read.MAX_OUTPUT_CHARS + len(project_question.WITHHELD_TEXT) + 1)
        self.assertTrue(first["output"].startswith("version 1.79.0\n"))
        self.assertNotIn(TOKEN, first["output"])
        self.assertEqual(second, {"id": "queue", "state": "ok", "output": "3 queued\n", "at": NOW})
        (argv, kwargs), _ = runner.calls
        self.assertEqual(argv, ROUTE.argv)
        self.assertEqual((kwargs["cwd"], kwargs["env"], kwargs["stdin"], kwargs["timeout"]),
                         (ROOT, {"PATH": "/bin"}, subprocess.DEVNULL, production_read.READ_TIMEOUT_SECONDS))

    def test_a_declared_read_whose_program_is_a_key_file_of_the_project_runs_from_the_project_and_answers(self):
        with tempfile.TemporaryDirectory() as name:
            root = os.path.realpath(name)
            program = Path(root, "deploy", "ops", "prog")
            program.parent.mkdir(parents=True)
            program.write_text("#!/bin/sh\necho \"prog says $1\"\n")
            program.chmod(0o755)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(["git", "add", "deploy"], cwd=root, check=True)
            snapshot = {
                "project": {"root": root},
                "production": {"status": "declared", "changes": {"commands": [], "key_files": ["deploy/*"], "mcp_tools": []},
                               "read_only": {"commands": ["prod-status"], "mcp_tools": []}},
                "bindings": {"commands": {"prod-status": {"argv": ["prog", "status"], "cwd": root, "env": []}}},
            }
            (route,) = project_question.read_only_routes(snapshot)
            self.assertEqual(route.argv, (str(program), "status"))
            results = production_read.read_production(
                [route], run=project_question.run_route, env={"PATH": "/bin:/usr/bin"}, clock=lambda: NOW)
            self.assertEqual(results, [{"id": "prod-status", "state": "ok", "output": "prog says status\n", "at": NOW}])
            Path(root, "devenv.nix").write_text("{}\n")
            (route,) = project_question.read_only_routes(snapshot)
            self.assertEqual(route.argv, ("devenv", "shell", "--", str(program), "status"))

    def test_the_lines_devenv_prints_before_the_program_starts_are_not_the_programs_output(self):
        launched = []

        def run(argv, **kwargs):
            launched.append(list(argv))
            self.assertEqual(argv[:5], ["devenv", "shell", "--", "sh", "-c"])
            mark = argv[6]  # `sh -c <script> <mark> <declared argv>`: the script's `$0`, which it prints on both streams first
            self.assertEqual(argv[7:], ["just", "version"])
            return subprocess.CompletedProcess(argv, 0, f"10.0.401\n{mark}\nok commit abc1234\n", f"hint\n{mark}\n")

        (result,) = production_read.read_production([ROUTE], run=run, env={}, clock=lambda: NOW)
        self.assertEqual(result, {"id": "live-version", "state": "ok", "output": "ok commit abc1234\n", "at": NOW})

        def fail(argv, **kwargs):
            mark = argv[6]
            return subprocess.CompletedProcess(argv, 1, f"10.0.401\n{mark}\n", f"See https://devenv.sh/hint\n{mark}\nreal reason\n")

        (result,) = production_read.read_production([ROUTE], run=fail, env={}, clock=lambda: NOW)
        self.assertEqual(result["reason"], "exited 1: real reason")

        def broken(argv, **kwargs):  # devenv itself failed: no mark was printed, and its last line is the reason
            return subprocess.CompletedProcess(argv, 1, "", "error: devenv.nix is broken\n")

        (result,) = production_read.read_production([ROUTE], run=broken, env={}, clock=lambda: NOW)
        self.assertEqual(result["reason"], "exited 1: error: devenv.nix is broken")
        (result,) = production_read.read_production([OTHER], run=lambda argv, **kw: launched.append(list(argv)) or completed(argv, 0, "3\n"),
                                                    env={}, clock=lambda: NOW)
        self.assertEqual(launched[-1], ["just", "queue"])
        ran = subprocess.run(production_read.launch_argv(["devenv", "shell", "--", "echo", "hi"])[3:], capture_output=True, text=True)
        self.assertEqual((ran.stdout, ran.stderr), (f"{production_read.START_MARK}\nhi\n", f"{production_read.START_MARK}\n"))

    def test_no_routes_give_no_results_and_run_nothing(self):
        results, runner = read([], {})
        self.assertEqual((results, runner.calls), ([], []))

    def test_a_route_that_cannot_be_started_or_read_is_a_failed_result_and_the_routes_after_it_are_read(self):
        cases = {
            "no exec bit": (PermissionError(13, "Permission denied"), "devenv could not be run: Permission denied"),
            "not a directory": (NotADirectoryError(20, "Not a directory"), "devenv could not be run: Not a directory"),
            "not utf-8": (UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"), "its output could not be read"),
        }
        for name, (outcome, reason) in cases.items():
            with self.subTest(name):
                results, runner = read([ROUTE, OTHER], {ROUTE.argv: outcome, OTHER.argv: completed(OTHER.argv, 0, "3 queued\n")})
                self.assertEqual(results, [{"id": "live-version", "state": "failed", "reason": reason, "at": NOW},
                                           {"id": "queue", "state": "ok", "output": "3 queued\n", "at": NOW}])
                self.assertEqual(len(runner.calls), 2)

    def test_a_cancel_event_is_handed_to_the_run_and_a_route_not_yet_read_when_it_is_set_is_not_run(self):
        cancel = threading.Event()
        results, runner = read([ROUTE], {ROUTE.argv: completed(ROUTE.argv, 0, "v\n")}, cancel=cancel)
        self.assertIs(runner.calls[0][1]["cancel"], cancel)
        self.assertEqual(results[0]["state"], "ok")
        cancel.set()
        results, runner = read([ROUTE, OTHER], {}, cancel=cancel)
        self.assertEqual(runner.calls, [])
        self.assertEqual([(r["id"], r["state"], r["reason"]) for r in results],
                         [("live-version", "failed", "the console is stopping"), ("queue", "failed", "the console is stopping")])


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class DefaultSeamsTest(unittest.TestCase):
    """The default production seams of the service: the environment, the runner and the release reader, on real processes."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name)

    def test_the_production_environment_drops_the_repository_selection_and_the_contracts_credentials(self):
        environ = {"PATH": "/bin", "GIT_DIR": "/elsewhere/.git", "GIT_WORK_TREE": "/elsewhere", "GH_TOKEN": "stale", "KEEP": "1"}
        self.assertEqual(project_question.production_environment(environ, ("GH_TOKEN", "ABSENT")),
                         {"PATH": "/bin", "KEEP": "1"})
        self.assertEqual(environ["GH_TOKEN"], "stale")

    def test_the_default_runner_gives_non_utf8_output_and_reports_a_program_it_may_not_run_as_a_failed_result(self):
        route = project_question.Route("v", ("/bin/sh", "-c", "printf 'version 1.2.3\\377\\n'"), str(self.dir))
        (done,) = production_read.read_production([route], run=project_question.run_route, env={"PATH": "/bin"}, clock=lambda: NOW)
        self.assertEqual((done["state"], done["output"]), ("ok", "version 1.2.3\ufffd\n"))
        script = self.dir / "prod-status"
        script.write_text("#!/bin/sh\necho hi\n")
        script.chmod(0o644)
        route = project_question.Route("s", (str(script),), str(self.dir))
        (done,) = production_read.read_production([route], run=project_question.run_route, env={"PATH": "/bin"}, clock=lambda: NOW)
        self.assertEqual((done["state"], done["reason"]), ("failed", f"{script} could not be run: Permission denied"))

    def test_the_default_runner_kills_the_whole_group_on_a_timeout_and_on_a_cancel(self):
        for how in ("timeout", "cancel"):
            with self.subTest(how):
                pidfile = self.dir / f"{how}.pid"
                argv = ("/bin/sh", "-c", f"sleep 30 & echo $! > {pidfile}; wait")
                cancel = threading.Event()
                if how == "cancel":
                    threading.Timer(0.5, cancel.set).start()
                started = time.monotonic()
                kwargs = {"timeout": 0.5} if how == "timeout" else {"timeout": 30, "cancel": cancel}
                if how == "timeout":
                    with self.assertRaises(subprocess.TimeoutExpired):
                        project_question.run_route(argv, capture_output=True, text=True, **kwargs)
                else:
                    done = project_question.run_route(argv, capture_output=True, text=True, **kwargs)
                    self.assertNotEqual(done.returncode, 0)
                self.assertLess(time.monotonic() - started, 10)
                pid = int(pidfile.read_text())
                for _ in range(50):
                    if not alive(pid):
                        break
                    time.sleep(0.1)
                self.assertFalse(alive(pid))

    def test_the_default_release_reader_reads_the_repositorys_releases_or_the_roots_tags(self):
        body = [{"tag_name": "v2", "name": "Two", "published_at": "2026-12-12T00:00:00Z", "html_url": "u2"}, "junk"]
        with mock.patch.object(forge_api, "api_get", return_value=body) as get:
            self.assertEqual(project_question.read_releases("/r", "o/p"),
                             [{"tag": "v2", "name": "Two", "published_at": "2026-12-12T00:00:00Z", "url": "u2"}])
        get.assert_called_once_with(f"repos/o/p/releases?per_page={project_question.RELEASE_LIMIT}")
        with mock.patch.object(forge_api, "api_get", return_value={"message": "x"}), self.assertRaises(ValueError):
            project_question.read_releases("/r", "o/p")
        git = lambda *args: subprocess.run(["git", "-C", str(self.dir), *args], check=True, capture_output=True,
                                           env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"})
        git("init", "-q")
        git("-c", "user.name=t", "-c", "user.email=t@t.invalid", "commit", "-q", "--allow-empty", "-m", "c")
        git("tag", "v1.0")
        with mock.patch.dict(os.environ, {"GIT_DIR": str(self.dir / "nowhere")}):  # an inherited GIT_DIR must not redirect the read
            (found,) = project_question.read_releases(str(self.dir), None)
        self.assertEqual((found["tag"], found["name"], found["url"]), ("v1.0", "v1.0", None))
        self.assertRegex(found["published_at"], r"^\d{4}-\d\d-\d\dT")


if __name__ == "__main__":
    unittest.main()
