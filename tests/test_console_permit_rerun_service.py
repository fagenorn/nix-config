"""A manager's reruns of one head are counted from the event log and a third is refused (ADR-console-106).

Run: just agent-workflow-tests
"""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.console import permission, permit
from agent_tools.delivery import engine_ledger

from . import console_test_support as support
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .land_ledger_support import AT, NOW as RUN_NOW, ZERO_TOKENS
from .test_console_manager_service import MERGE, NOW, ROOT, SLUG, PermitCase, issues_report
from .test_console_permit import HEAD, SHA, FakeForge

TIER = "fast"  # a local service on a free port and the standard library


class PermitRerunServiceTest(PermitCase):
    def test_a_manager_reruns_one_head_twice_each_recorded_and_a_third_is_refused(self):
        svc, sid = self.boot()
        self.fake.run = {**self.fake.run, "members": ["tests/test_a.py"]}
        rerun = f"gh run rerun 55 --failed --repo {SLUG}"
        for call, count in (("t-1", 1), ("t-2", 2)):
            verdict = self.judge(svc, sid, rerun, call=call)
            self.assertEqual((verdict.decision, verdict.verb), ("allow", "rerun"))
            self.assertEqual({"run": 55, "pr": 7, "head": SHA, "count": count,
                              "members": ["tests/test_a.py"]},
                             self.rows("permit.judged")[-1]["target"])
        third = self.judge(svc, sid, rerun, call="t-3")
        self.assertEqual((third.decision, third.reason), ("deny", permit.RERUN_LIMIT.format(
            pr=7, head=SHA, reruns="run 55 (failing: tests/test_a.py) and run 55 (failing: tests/test_a.py)")))
        self.assertEqual([("allow", "allow", "deny")], [tuple(
            row["decision"] for row in self.rows("permit.judged"))])
        self.fake.pr = {**self.fake.pr, "head": HEAD}
        self.fake.run = {**self.fake.run, "head": HEAD}
        fresh = self.judge(svc, sid, rerun, call="t-4")
        self.assertEqual((fresh.decision, fresh.target["count"]), ("allow", 1))

    PR_RUN = {"event": "pull_request", "branch": "develop", "repo": SLUG, "head": SHA, "prs": [9],
              "failed": ["Nix Eval"]}
    PUSH_RUN = {**PR_RUN, "event": "push", "prs": []}

    @staticmethod
    def rerun_of(number, repo=SLUG):
        return f"gh run rerun {number} --failed --repo {repo}"

    def release_boot(self):
        svc, sid = self.boot()
        svc._slug_of = lambda root: SLUG if root == ROOT else "o/other"
        self.fake.release_pr = {"pr": 9, "branch": "develop", "head": SHA, "base": "main"}
        return svc, sid

    def test_a_projects_manager_reruns_its_release_runs_and_another_projects_manager_is_refused(self):
        svc, sid = self.release_boot()
        self.fake.run = self.PR_RUN
        first = self.judge(svc, sid, self.rerun_of(55), call="t-1")
        self.assertEqual((first.decision, first.verb), ("allow", "rerun"))
        self.assertEqual({"run": 55, "pr": 9, "head": SHA, "count": 1, "members": [],
                          "release": "pull_request"}, self.rows("permit.judged")[-1]["target"])
        self.fake.run = self.PUSH_RUN
        second = self.judge(svc, sid, self.rerun_of(56), call="t-2")
        self.assertEqual((second.decision, second.verb), ("allow", "rerun"))
        self.assertEqual({"run": 56, "pr": 9, "head": SHA, "count": 2, "members": [], "release": "push"},
                         self.rows("permit.judged")[-1]["target"])
        other = self.sprint(svc, "make the exporter resumable", project="owner/p00")
        self.seen(svc, other, "s-2", project="owner/p00")
        for call, run, command, reason in (
                ("o-1", self.PR_RUN, self.rerun_of(55), permit.OTHER_REPO),
                ("o-2", self.PR_RUN, self.rerun_of(55, "o/other"), permit.NOT_OWN_RUN.format(run=55)),
                ("o-3", self.PUSH_RUN, self.rerun_of(56), permit.OTHER_REPO),
                ("o-4", self.PUSH_RUN, self.rerun_of(56, "o/other"),
                 permit.DEPLOY_RERUN.format(run=56, event="push"))):
            with self.subTest(call):
                self.fake.run = run
                verdict = svc.permit(other, self.secret(other), "s-2", call, command)
                self.assertEqual((verdict.decision, verdict.reason), ("deny", reason))
        self.fake.run = self.PUSH_RUN
        third = self.judge(svc, sid, self.rerun_of(56), call="t-3")
        self.assertEqual((third.decision, third.reason), ("deny", permit.RERUN_LIMIT.format(
            pr=9, head=SHA, reruns="run 55 (failing: no members reported) and "
                                   "run 56 (failing: no members reported)")))
        self.assertEqual(["allow", "allow", "deny", "deny", "deny", "deny", "deny"],
                         [row["decision"] for row in self.rows("permit.judged")])

    def test_release_rerun_counts_survive_a_restart(self):
        svc, sid = self.release_boot()
        self.fake.run = self.PR_RUN
        self.judge(svc, sid, self.rerun_of(55), call="t-1")
        self.fake.run = self.PUSH_RUN
        self.judge(svc, sid, self.rerun_of(56), call="t-2")
        again = self.start(
            launcher=support.Launches(), session_poll_seconds=3600, slug_of=lambda root: SLUG,
            merge_binding_of=lambda root: ("merge", True),
            branch_pattern_of=lambda root: "issue-<num>-<slug>", permit_forge=self.fake.forge())
        verdict = again.permit(sid, self.secret(sid), "s-1", "t-3", self.rerun_of(56))
        self.assertEqual((verdict.decision, verdict.reason), ("deny", permit.RERUN_LIMIT.format(
            pr=9, head=SHA, reruns="run 55 (failing: no members reported) and "
                                   "run 56 (failing: no members reported)")))

    def test_the_count_of_reruns_of_a_head_survives_a_restart(self):
        svc, sid = self.boot()
        rerun = f"gh run rerun 55 --failed --repo {SLUG}"
        self.judge(svc, sid, rerun, call="t-1")
        self.judge(svc, sid, rerun, call="t-2")
        again = self.start(
            launcher=support.Launches(), session_poll_seconds=3600, slug_of=lambda root: SLUG,
            merge_binding_of=lambda root: ("merge", True),
            branch_pattern_of=lambda root: "issue-<num>-<slug>", permit_forge=self.fake.forge())
        verdict = again.permit(sid, self.secret(sid), "s-1", "t-3", rerun)
        self.assertEqual((verdict.decision, verdict.reason), ("deny", permit.RERUN_LIMIT.format(
            pr=7, head=SHA, reruns="run 55 (failing: no members reported) and run 55 (failing: no members reported)")))

    RERUN = f"gh run rerun 55 --failed --repo {SLUG}"

    def landed_row(self, sid, call="t-1"):
        return {"sprint_id": sid, "session_id": "s-1", "tool_use_id": call, "repo": SLUG, "verb": "rerun",
                "target": {"run": 55}}

    def test_a_rerun_the_manager_ran_after_its_allow_is_recorded_as_landed(self):
        svc, sid = self.boot()
        verdict = self.judge(svc, sid, self.RERUN, call="t-1")
        self.assertEqual((verdict.decision, verdict.verb), ("allow", "rerun"))
        self.assertTrue(svc.permit_landed(sid, self.secret(sid), "s-1", "t-1", self.RERUN))
        self.assertEqual(self.rows("permit.landed"), [self.landed_row(sid)])
        with self.subTest("prefixed"):
            svc, sid = self.boot()
            prefixed = "env -u GITHUB_TOKEN -u GH_TOKEN " + self.RERUN
            self.assertEqual(self.judge(svc, sid, prefixed, call="t-1").decision, "allow")
            self.assertTrue(svc.permit_landed(sid, self.secret(sid), "s-1", "t-1", prefixed))
            self.assertEqual(self.rows("permit.landed")[-1], self.landed_row(sid))

    def test_a_rerun_lands_only_for_its_own_allowed_call_of_the_same_run_within_thirty_minutes(self):
        now = [NOW]
        svc, sid = self.boot(clock=lambda: now[0])
        secret = self.secret(sid)
        with self.subTest("before the allow"):
            self.assertFalse(svc.permit_landed(sid, secret, "s-1", "t-1", self.RERUN))
        self.assertEqual(self.judge(svc, sid, self.RERUN, call="t-1").decision, "allow")
        for name, session, call, command in (
                ("other session", "s-2", "t-1", self.RERUN),
                ("other call", "s-1", "t-9", self.RERUN),
                ("other run", "s-1", "t-1", f"gh run rerun 56 --failed --repo {SLUG}"),
                ("extra flag", "s-1", "t-1", self.RERUN + " --job 9"),
                ("other repository", "s-1", "t-1", "gh run rerun 55 --failed --repo o/other"),
                ("merge text on the rerun's call", "s-1", "t-1", MERGE)):
            with self.subTest(name):
                self.assertFalse(svc.permit_landed(sid, secret, session, call, command))
        self.assertEqual(self.rows("permit.landed"), [])
        self.assertEqual(self.judge(svc, sid, self.RERUN, call="t-2").decision, "allow")
        with self.subTest("denied third rerun"):
            third = self.judge(svc, sid, self.RERUN, call="t-3")
            self.assertEqual(third.decision, "deny")
            self.assertFalse(svc.permit_landed(sid, secret, "s-1", "t-3", self.RERUN))
        with self.subTest("thirty minutes"):
            now[0] = NOW + 30 * 60
            self.assertTrue(svc.permit_landed(sid, secret, "s-1", "t-1", self.RERUN))
            now[0] = NOW + 30 * 60 + 1
            self.assertFalse(svc.permit_landed(sid, secret, "s-1", "t-2", self.RERUN))
        self.assertEqual(self.rows("permit.landed"), [self.landed_row(sid)])

    def test_the_same_landed_notification_delivered_twice_records_one_row(self):
        svc, sid = self.boot()
        self.assertEqual(self.judge(svc, sid, self.RERUN, call="t-1").decision, "allow")
        self.assertTrue(svc.permit_landed(sid, self.secret(sid), "s-1", "t-1", self.RERUN))
        self.assertFalse(svc.permit_landed(sid, self.secret(sid), "s-1", "t-1", self.RERUN))
        self.assertEqual(self.rows("permit.landed"), [self.landed_row(sid)])

    def test_a_landing_whose_append_is_rolled_back_can_be_retried(self):
        svc, sid = self.boot()
        self.assertEqual(self.judge(svc, sid, self.RERUN, call="t-1").decision, "allow")
        with mock.patch.object(svc.log, "append", side_effect=sqlite3.OperationalError("rolled back")):
            with self.assertRaises(sqlite3.OperationalError):
                svc.permit_landed(sid, self.secret(sid), "s-1", "t-1", self.RERUN)
        self.assertEqual(self.rows("permit.landed"), [])
        self.assertTrue(svc.permit_landed(sid, self.secret(sid), "s-1", "t-1", self.RERUN))
        self.assertEqual(self.rows("permit.landed"), [self.landed_row(sid)])

    def test_a_rerun_allow_whose_judged_append_is_rolled_back_cannot_land(self):
        svc, sid = self.boot()
        with mock.patch.object(svc.log, "append", side_effect=sqlite3.OperationalError("rolled back")):
            with self.assertRaises(sqlite3.OperationalError):
                self.judge(svc, sid, self.RERUN, call="t-1")
        self.assertEqual(self.rows("permit.judged"), [])
        self.assertFalse(svc.permit_landed(sid, self.secret(sid), "s-1", "t-1", self.RERUN))
        self.assertEqual(self.rows("permit.landed"), [])

    def test_an_allowed_rerun_records_the_rerun_rule_the_guards_policy_declares_for_its_project(self):
        def policy(changes):
            path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "policy.json"
            row = {"default_branch": "main", "integration_branch": "main", "required_checks": [], "evidence": {},
                   "production": {"changes": changes, "read_only": [], "release_profile": "p"}}
            path.write_text(json.dumps({"derived_repositories": {SLUG: row}, "derivation": None}))
            return path

        declared = {"id": "deploy-rerun", "argv": ["gh", "run", "rerun"]}
        rules = {"declared": (policy([declared]), declared),
                 "program path": (policy([{"id": "d", "argv": ["/usr/bin/gh", "run", "rerun"]}]),
                                  {"id": "d", "argv": ["/usr/bin/gh", "run", "rerun"]}),
                 "gh run only": (policy([{"id": "d", "argv": ["gh", "run"]}]), None),
                 "no policy": (Path("/nonexistent/policy.json"), None)}
        for name, (path, rule) in rules.items():
            with self.subTest(name), mock.patch.object(permission, "policy_file", return_value=path):
                svc, sid = self.boot()
                self.assertEqual(self.judge(svc, sid, self.RERUN, call="t-1").decision, "allow")
                row = self.rows("permit.judged")[-1]
                self.assertEqual(rule, row.get("rule"))
                self.assertEqual(rule is not None, "rule" in row)
        with self.subTest("a refused rerun"), mock.patch.object(permission, "policy_file", return_value=rules["declared"][0]):
            svc, sid = self.boot()
            for call in ("t-1", "t-2", "t-3"):
                self.judge(svc, sid, self.RERUN, call=call)
            rows = self.rows("permit.judged")
            self.assertEqual(["allow", "allow", "deny"], [row["decision"] for row in rows])
            self.assertEqual([True, True, False], ["rule" in row for row in rows])


class EngineRunRerunTest(PermitCase):
    """A rerun of the pull request an engine run of the manager's session opened is the sprint's own, and the delivery's
    own rerun of that head counts toward the cap of two (issue 2166, ADR-console-108)."""

    PROJECT = "owner/p01"
    RERUN = f"gh run rerun 55 --failed --repo {SLUG}"

    def ledger(self, runs, procedure, *, parent=None, starter=None, token="a111", issue=12):
        procedures = runs.parent / "procedures"
        procedures.mkdir(exist_ok=True)
        (procedures / f"{procedure}.json").write_text("{}", encoding="utf-8")
        return engine_ledger.create_run(
            project=self.PROJECT, issue=issue, procedure=procedure, procedures_dir=procedures,
            platform_revision="0" * 40, host="host-a", inputs={}, now=RUN_NOW, token=token, starter=starter,
            parent=None if parent is None else parent.name, root=runs)

    @staticmethod
    def visit(run, step, number, outcome, result):
        engine_ledger.append_event(run, {"event": "step_entered", "at": AT, "step": step, "visit": number,
                                         "stage": "landing"})
        engine_ledger.store_result(run, step=step, visit=number, result=result, at=AT, wall_seconds=0, turns=0,
                                   tokens=dict(ZERO_TOKENS), spend_usd=0)
        engine_ledger.append_event(run, {"event": "outcome_graded", "at": AT, "step": step, "visit": number,
                                         "outcome": outcome})

    def start_with_runs(self, *, starter, deliveries=(), strangers=()):
        """A console whose sprint reports issue 12 with no delivery of its own, over the engine runs of issue 12 that
        `starter` started, oldest first: each delivery's land attempt holds one rerun of the head per run it lists. The report
        also names each issue of `strangers`, of which another session started an engine run."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        runs = Path(tmp.name) / "runs"
        runs.mkdir()
        for issue in strangers:
            self.ledger(runs, "deliver", starter="s-9", token=f"x{issue % 100:02d}0", issue=issue)
        for number, reruns in enumerate(deliveries if starter is not None else (), 1):
            root = self.ledger(runs, "deliver", starter=starter, token=f"r{number}00")
            attempt = self.ledger(runs, "land-attempt", parent=root, token=f"t{number}00")
            for visit, run in enumerate(reruns, 1):
                self.visit(attempt, "unrelated", visit, "rerun", {
                    "verdict": "rerun", "run": run, "runs": list(reruns), "members": [f"tests/test_{run}.py"],
                    "touched": [], "head": SHA})
                self.visit(attempt, "ci-rerun", visit, "ok", {"verdict": "ok"})
        svc = self.start(
            launcher=support.Launches(), session_poll_seconds=3600, slug_of=lambda root: SLUG,
            merge_binding_of=lambda root: ("merge", True), permit_forge=(fake := FakeForge()).forge(),
            branch_pattern_of=lambda root: "issue-<num>-<slug>", engine_runs_root=runs)
        self.fake = fake
        sid = self.sprint(svc, "make the importer resumable")
        self.seen(svc, sid, "s-1")
        svc.send_report(sid, self.secret(sid), issues_report(12, *strangers))
        svc.poll_engine_runs()
        return svc, sid

    def boot_runs(self, **kwargs):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.store = root / "state/console/events.sqlite3"
        self.registry = root / "state/fleet/registry.json"
        support.write_registry(self.registry, support.entries(2))
        return self.start_with_runs(**kwargs)

    def test_rerun_of_an_engine_runs_pull_request_is_the_sprints_own_and_counts_its_rerun(self):
        with self.subTest("no engine run: not the sprint's own"):
            svc, sid = self.boot_runs(starter=None)
            verdict = self.judge(svc, sid, self.RERUN)
            self.assertEqual((verdict.decision, verdict.verb, verdict.reason),
                             ("deny", "rerun", permit.NOT_OWN_RUN.format(run=55)))
        with self.subTest("an engine run another session started"):
            svc, sid = self.boot_runs(starter="s-9", deliveries=[[201]])
            self.assertEqual(self.judge(svc, sid, self.RERUN).decision, "deny")
        with self.subTest("an engine run of the manager's session"):
            svc, sid = self.boot_runs(starter="s-1", deliveries=[[]])
            verdict = self.judge(svc, sid, self.RERUN)
            self.assertEqual((verdict.decision, verdict.verb, verdict.target["count"]), ("allow", "rerun", 1))
        with self.subTest("the delivery's rerun counts"):
            svc, sid = self.boot_runs(starter="s-1", deliveries=[[201]])
            self.fake.run = {**self.fake.run, "members": ["tests/test_b.py"]}
            first = self.judge(svc, sid, self.RERUN, call="t-1")
            self.assertEqual((first.decision, first.verb, first.target["count"]), ("allow", "rerun", 2))
            second = self.judge(svc, sid, self.RERUN, call="t-2")
            self.assertEqual((second.decision, second.reason), ("deny", permit.RERUN_LIMIT.format(
                pr=7, head=SHA, reruns="run 201 (failing: tests/test_201.py) and "
                                       "run 55 (failing: tests/test_b.py)")))

    def test_the_merge_of_an_engine_runs_pull_request_is_the_sprints_own_and_another_sessions_is_refused(self):
        svc, sid = self.boot_runs(starter="s-1", deliveries=[[]], strangers=(13,))
        merge = MERGE.replace("merge 7 ", "merge {} ")
        for number, branch, decision, reason in ((7, "issue-12-x", "allow", ""),
                                                 (8, "issue-13-x", "deny", permit.NOT_OWN_PR.format(pr=8))):
            with self.subTest(pr=number):
                self.fake.pr = {**self.fake.pr, "branch": branch}
                verdict = self.judge(svc, sid, merge.format(number), call=f"t-{number}")
                self.assertEqual((verdict.decision, verdict.verb, verdict.reason), (decision, "merge", reason))
                self.assertEqual(verdict.target["pr"] if decision == "allow" else number, number)

    def test_one_delivery_rerunning_several_workflows_counts_one_rerun_of_the_head(self):
        svc, sid = self.boot_runs(starter="s-1", deliveries=[[201, 202, 203]])
        first = self.judge(svc, sid, self.RERUN, call="t-1")
        self.assertEqual((first.decision, first.target["count"]), ("allow", 2))

    def test_the_rerun_of_an_earlier_delivery_of_the_same_issue_and_head_still_counts(self):
        svc, sid = self.boot_runs(starter="s-1", deliveries=[[201], [301]])
        verdict = self.judge(svc, sid, self.RERUN, call="t-1")
        self.assertEqual((verdict.decision, verdict.reason), ("deny", permit.RERUN_LIMIT.format(
            pr=7, head=SHA, reruns="run 301 (failing: tests/test_301.py) and run 201 (failing: tests/test_201.py)")))


if __name__ == "__main__":
    unittest.main()
