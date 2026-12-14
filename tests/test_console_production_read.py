"""The console's own read of a project's declared read-only production routes (#2784, ADR-console-151).

Run: just agent-workflow-tests
"""

import subprocess
import unittest

from agent_tools.console import production_read, project_question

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
        self.calls.append((tuple(argv), kwargs))
        outcome = self.outcomes[tuple(argv)]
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

    def test_no_routes_give_no_results_and_run_nothing(self):
        results, runner = read([], {})
        self.assertEqual((results, runner.calls), ([], []))


if __name__ == "__main__":
    unittest.main()
