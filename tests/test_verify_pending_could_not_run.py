"""A passing held check is silent and a check that could not run is not a failure (issue 2274).

Runner passes over a held issue against ForgeWorld: a pass closes the issue and prompts nobody; a check
a missing tool, a 401, a 429 or a trigger that has not fired ended is recorded as `could_not_run`, labels
nothing, files nothing and is run again by the next pass.
Run: just agent-workflow-tests
"""
import dataclasses
import unittest

from agent_tools.claims import forge_markers as fm
from agent_tools.verification import verify_exec as vx, verify_run as vr

from .test_verify_pending import ISSUE, RELEASES, SLUG, PassBase, Refs, bindings, check, line, ok_check

TIER = "integration"  # its pass cases run PassBase passes against ForgeWorld and spawn real children

SILENT_KINDS = ("owner-action", "verify-ask", "verify-approve", "verify-act", "verify-decision", "verify-stale-check")


class PassIsSilentTest(PassBase):
    def setUp(self):
        super().setUp()
        self.world.respond_json("gh", ["api", "user"], {"login": "octo"})
        self.world.respond_json("gh", ["api", f"repos/{SLUG}"], {"owner": {"login": "octo", "type": "User"}})

    def test_a_passing_check_closes_its_issue_and_prompts_nobody(self):
        self.hold(ok_check())
        lines = vr.pass_repo(self.project, "mbp", Refs())
        self.assertEqual(lines[:2], [line(0, "AC1", "pass", "changed"), line(None, None, "closed", "verified")])
        self.assertEqual((self.world.issue()["state"], self.world.issue()["state_reason"]), ("closed", "completed"))
        for kind in SILENT_KINDS:
            self.assertEqual(self.markers(kind), [], kind)
        self.assertEqual([m for m in self.markers("owner-action")], [])
        labels = [argv[-1] for argv in self.mutations() if "/labels" in argv[3] and argv[2] == "POST"]
        self.assertEqual([name for name in labels if "owner" in name], [])
        self.assertEqual(self.world.issue()["labels"], [])
        posted = [fm.parse(c) for c in self.world.stored()]
        self.assertEqual(sorted(m.kind for m in posted if m), ["verify-closed", "verify-result"])


class CouldNotRunTest(PassBase):
    """Each ending is a `could_not_run` line that writes only its one due marker, then is run again."""

    def hold_bad(self, **over):
        self.hold(check(run={"command": "check-bad"}, **over))

    def assert_could_not_run(self, cause):
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", cause)])
        self.assertEqual(self.markers("verify-result"), [])
        self.assertEqual(self.markers("verify-followup"), [])
        self.assertEqual(self.world.issue()["created"], [])
        self.assertEqual(self.world.issue()["labels"], ["needs-verification"])
        self.assertEqual(self.world.issue()["state"], "open")
        self.assertEqual([m for m in self.markers("owner-action")], [])
        self.assertEqual(len(self.markers("verify-due")), 1)
        self.assertIn("could not run", self.markers("verify-due")[0].body)

    def assert_retried(self, tool, cause):
        spawned = self.spawned(tool)
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", cause)])
        self.assertEqual(self.spawned(tool), spawned + 1)
        self.assertEqual(self.markers("verify-result"), [])
        self.assertEqual(len(self.markers("verify-due")), 1)

    def test_a_missing_tool_is_could_not_run_and_is_retried(self):
        missing = {**bindings(self.world.checkout)}
        missing["commands"] = {**missing["commands"],
                               "check-missing": {"argv": ["verify-not-installed"], "cwd": str(self.world.checkout),
                                                 "env": []}}
        missing["workflow"] = {"verification": [*missing["workflow"]["verification"], "check-missing"]}
        self.project = dataclasses.replace(self.project, bindings=missing)
        self.hold(check(run={"command": "check-missing"}))
        self.assert_could_not_run("missing_tool")
        self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", "missing_tool")])
        self.assertEqual(self.markers("verify-result"), [])
        installed = {**missing, "commands": {**missing["commands"], "check-missing": {
            "argv": ["verify-ok"], "cwd": str(self.world.checkout), "env": []}}}
        self.project = dataclasses.replace(self.project, bindings=installed)
        self.assertEqual(self.run_pass(), [line(0, "AC1", "pass", "changed"), line(None, None, "closed", "verified")])
        self.assertEqual(self.world.issue()["state"], "closed")

    def test_a_shell_that_cannot_find_the_tool_is_could_not_run_and_is_retried(self):
        self.world.respond("verify-bad", [], exit=127, stderr="verify-bad: command not found\n")
        self.hold_bad()
        self.assert_could_not_run("missing_tool")
        self.assert_retried("verify-bad", "missing_tool")

    def test_a_refused_login_is_could_not_run_and_is_retried(self):
        self.world.respond("verify-bad", [], exit=1, stderr="gh: Bad credentials (HTTP 401)\n")
        self.hold_bad()
        self.assert_could_not_run("unauthorized")
        self.assert_retried("verify-bad", "unauthorized")

    def test_a_rate_limit_is_could_not_run_and_is_retried(self):
        self.world.respond("verify-bad", [], exit=1, stderr="gh: API rate limit exceeded for user ID 1 (HTTP 429)\n")
        self.hold_bad()
        self.assert_could_not_run("rate_limited")
        self.assert_retried("verify-bad", "rate_limited")

    def test_a_trigger_that_has_not_fired_is_could_not_run_and_is_retried(self):
        self.hold(check(run={"command": "check-later"}))
        self.assert_could_not_run("not_yet")
        self.assert_retried("verify-later", "not_yet")

    def observe(self, tool, cause, **response):
        """An observation (`mode: observe`) that could not run is no miss: it files nothing and the issue stays open."""
        self.world.respond(tool, [], **response)
        self.hold(check(run={"command": "check-" + tool.split("-")[1]}, mode="observe"))
        self.assert_could_not_run(cause)
        self.assert_retried(tool, cause)
        self.assertEqual(self.world.issue()["state"], "open")

    def test_an_observation_that_hit_a_missing_tool_is_not_a_miss(self):
        self.observe("verify-bad", "missing_tool", exit=127, stderr="verify-bad: command not found\n")

    def test_an_observation_refused_its_login_is_not_a_miss(self):
        self.observe("verify-bad", "unauthorized", exit=1, stderr="gh: Bad credentials (HTTP 401)\n")

    def test_an_observation_that_hit_a_rate_limit_is_not_a_miss(self):
        self.observe("verify-bad", "rate_limited", exit=1, stderr="gh: API rate limit exceeded (HTTP 429)\n")

    def test_an_observation_whose_trigger_has_not_fired_is_not_a_miss(self):
        self.observe("verify-later", "not_yet", exit=75)

    def test_an_observation_that_judged_is_a_miss_and_closes_the_issue(self):
        self.hold(check(run={"command": "check-bad"}, mode="observe"))
        self.assertEqual(self.run_pass(), [line(0, "AC1", "miss", "changed"), line(None, None, "closed", "verified")])
        self.assertEqual(self.world.issue()["state"], "closed")

    def test_a_check_that_could_not_run_then_passes_and_closes_the_issue(self):
        self.world.respond("verify-bad", [], exit=1, stderr="gh: API rate limit exceeded (HTTP 429)\n")
        self.hold_bad()
        self.run_pass()
        self.world.respond("verify-bad", [], exit=0)
        self.assertEqual(self.run_pass(), [line(0, "AC1", "pass", "changed"), line(None, None, "closed", "verified")])

    def test_a_failure_whose_assertion_names_a_status_is_still_a_failure(self):
        for text in ("FAIL: rate limit not enforced", "AssertionError: expected 401 Unauthorized for anonymous request",
                     "expected HTTP 401, got HTTP 200"):
            with self.subTest(text):
                self.world.respond("verify-bad", [], exit=1, stderr=text + "\n")
                self.hold_bad()
                self.earlier_fails()
                self.assertEqual(self.run_pass(), [line(0, "AC1", "fail", "changed")])
                self.assertIn("verification-failed", self.world.issue()["labels"])

    def test_a_built_in_probe_refused_by_the_forge_is_could_not_run_and_the_next_check_runs(self):
        for stderr, cause in (("gh: API rate limit exceeded (HTTP 429)", "rate_limited"),
                              ("gh: Bad credentials (HTTP 401)", "unauthorized")):
            with self.subTest(cause):
                self.world.respond("gh", RELEASES, exit=1, stderr=stderr + "\n")
                probe = check(run={"probe": "count_since", "source": "releases",
                                   "since": "2026-11-01T00:00:00+00:00", "n": 1})
                self.hold(probe, ok_check(ac="AC2"))
                self.assertEqual(self.run_pass(), [line(0, "AC1", "could_not_run", cause),
                                                   line(1, "AC2", "pass", "changed")])

    def test_a_built_in_probe_that_the_forge_failed_otherwise_still_skips_the_issue(self):
        self.world.respond("gh", RELEASES, exit=1, stderr="gh: Forbidden (HTTP 403)\n")
        probe = check(run={"probe": "count_since", "source": "releases", "since": "2026-11-01T00:00:00+00:00", "n": 1})
        self.hold(probe, ok_check(ac="AC2"))
        self.assertEqual(self.run_pass(), [line(None, None, "skipped", "forge_error")])

    def test_a_plain_failure_is_still_a_failure(self):
        self.hold_bad()
        self.earlier_fails()
        self.assertEqual(self.run_pass(), [line(0, "AC1", "fail", "changed")])
        self.assertIn("verification-failed", self.world.issue()["labels"])


class CauseTest(unittest.TestCase):
    """`could_not_run` reads the ending of a run that did not pass; a run that passed or was ended by a signal has none."""

    def cause(self, exit, stdout="", stderr="", timed_out=False):
        return vx.could_not_run(vx.Result(exit, stdout, stderr, timed_out))

    def test_what_a_run_that_did_not_pass_says(self):
        self.assertEqual(self.cause(None, stderr="[Errno 2] No such file or directory"), "missing_tool")
        self.assertEqual(self.cause(126, stderr="permission denied"), "missing_tool")
        self.assertEqual(self.cause(127), "missing_tool")
        self.assertEqual(self.cause(1, stderr="gh: Bad credentials (HTTP 401)"), "unauthorized")
        self.assertEqual(self.cause(2, stdout="HTTP/2.0 401 Unauthorized"), "unauthorized")
        self.assertEqual(self.cause(22, stderr="curl: (22) The requested URL returned error: 401"), "unauthorized")
        self.assertEqual(self.cause(1, stderr="gh: API rate limit exceeded (HTTP 429)"), "rate_limited")
        self.assertEqual(self.cause(1, stdout="HTTP/1.1 429 Too Many Requests"), "rate_limited")
        self.assertEqual(self.cause(22, stderr="curl: (22) The requested URL returned error: 429"), "rate_limited")

    def test_a_run_that_passed_or_ended_otherwise_has_no_cause(self):
        self.assertIsNone(self.cause(0, stdout="HTTP 429 seen and retried"))
        self.assertIsNone(self.cause(75, stderr="HTTP 429"))
        self.assertIsNone(self.cause(None, timed_out=True))
        self.assertIsNone(self.cause(137, stderr="Killed"))
        self.assertIsNone(self.cause(-15))
        self.assertIsNone(self.cause(1, stdout="expected 4010 rows, got 3"))
        self.assertIsNone(self.cause(1))

    def test_an_assertion_that_names_a_status_or_a_limit_is_a_judged_failure(self):
        for text in ("FAIL: rate limit not enforced", "rate limit was not enforced",
                     "AssertionError: expected 401 Unauthorized for anonymous request",
                     "expected HTTP 401, got HTTP 200", "expected 429 after 100 requests, got 200",
                     "expected Bad credentials error"):
            for out in ({"stdout": text}, {"stderr": text}):
                self.assertIsNone(self.cause(1, **out), text)


if __name__ == "__main__":
    unittest.main()
