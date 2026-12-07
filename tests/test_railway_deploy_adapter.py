"""The railway-deploy watch adapter (issue 582 P1-P7). Run: just agent-workflow-tests"""
import itertools
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.release import railway_deploy_adapter as adapter
from agent_tools.release import release_adapter, release_profile, transaction_plan
from . import git_isolation
from . import release_test_support as support
from .railway_world import (BASE_TIP, CONFIG, GREEN, HEAD, HOTFIX, MERGE, OLDER, PR, PR_VIEW, RED,
                            REAL_GIT, RUNNING, SLUG, TIMED_OUT, UNWATCHED, RailwayWorld,
                            commit_argv, deployment, watched)

REFUSED = {"result": "rejected", "error_class": "unsupported_operation",
           "reference": "deploy: watch_only"}
TARGET = {"kind": "github_repository", "repository": SLUG, "branch": "main"}


def request(candidate=None, **config):
    return {"kind": "effect", "operation": "deploy", "parameters": {
        "target": dict(TARGET), "candidate": candidate or {"commit": MERGE},
        "config": {**CONFIG, **config}}}


def predicate(candidate=None, name="running_subject_identity"):
    value = request(candidate)
    return {"kind": "predicate", "predicate": name, "operation": "deploy",
            "parameters": value["parameters"]}


class DescriptorTest(unittest.TestCase):
    def test_deploy_is_a_registered_watch_only_activation_unit(self):
        descriptor = adapter.describe()
        self.assertEqual(release_adapter.descriptor_problems(descriptor), [])
        self.assertEqual(release_adapter.watch_operation(descriptor), "deploy")
        self.assertIs(release_adapter.REGISTRY["railway-deploy"], adapter)
        self.assertEqual(descriptor["executables"], ["gh", "railway"])
        self.assertEqual(descriptor["operations"]["deploy"]["config_schema"]["members"],
                         {"project": "string", "environment": "string", "services": "string_list"})
        self.assertEqual(descriptor["predicates"]["running_subject_identity"]["support"], "supported")
        self.assertNotIn("railway", release_adapter.REGISTRY)

    def test_the_descriptor_digest_is_unchanged_so_a_parked_release_resumes(self):
        self.assertEqual(
            release_adapter.descriptor_digest(adapter.describe()),
            "sha256:ffbca2508cdfee138ea850ee3d8098ceffefa4a2137fa19a40f8ba65ae95e57a")

    def test_invoke_refuses_every_request_without_a_child(self):
        world = RailwayWorld(self)
        for value in (request(), {}, None):
            self.assertEqual(adapter.invoke(value), REFUSED)
        self.assertEqual(world.calls(), [])

    def test_a_request_outside_the_closed_shape_spawns_nothing(self):
        world = RailwayWorld(self)
        bad = [request(services=[]), request(project=""), request(environment="a\nb"),
               request(extra="x"), request({"commit": "A" * 40})]
        bad[3]["parameters"]["config"]["extra"] = "x"
        for value in bad:
            observation = adapter.inspect(value)
            self.assertEqual((observation["outcome"], observation["reason"]),
                             ("unknown", "parameters_invalid"))
        self.assertEqual(world.calls(), [])

    def test_a_malformed_predicate_is_unobservable_and_spawns_nothing(self):
        world = RailwayWorld(self)
        bad_parameters = predicate()
        bad_parameters["parameters"]["config"]["services"] = []
        extra_member = predicate()
        extra_member["extra"] = True
        wrong_operation = predicate()
        wrong_operation["operation"] = "publish"
        for value in (bad_parameters, extra_member, wrong_operation):
            observation = adapter.inspect(value)
            self.assertEqual(release_adapter.predicate_observation_problems(observation), [])
            self.assertEqual((observation["outcome"], observation["reason"]),
                             ("unknown", "identity_unobservable"))
            self.assertIn(observation["reason"],
                          transaction_plan.DERIVED_REASONS["running_subject_identity"])
        self.assertEqual(world.calls(), [])


class ClassificationTest(unittest.TestCase):
    def setUp(self):
        self.world = RailwayWorld(self)
        self.world.status()

    def verdict(self, value=None):
        observation = adapter.inspect(value or request())
        self.assertEqual(release_adapter.effect_observation_problems(observation), [])
        return observation["outcome"], observation["reason"]

    def one_service(self, *entries):
        self.world.deployments("api", *entries)
        return self.verdict(request(services=["api"]))

    def test_the_per_service_table(self):
        cases = (
            ((), ("absent", "deployment_absent")),
            ((deployment("d1", MERGE, "BUILDING"),), ("in_progress", "deployment_in_progress")),
            ((deployment("d1", MERGE, "SUCCESS"),), ("satisfied", "deployed")),
            ((deployment("d1", MERGE, "SLEEPING"),), ("satisfied", "deployed")),
            ((deployment("d2", MERGE, "FAILED", "2026-11-08T11:00:00Z"),
              deployment("d1", OLDER, "REMOVED", "2026-11-08T09:00:00Z"),
              deployment("d0", OLDER, "SUCCESS", "2026-11-08T08:00:00Z")),
             ("diverged", "silent_rollback")),
            ((deployment("d1", MERGE, "CRASHED"),), ("diverged", "deployment_failed")),
            ((deployment("d2", OLDER, "SUCCESS", "2026-11-08T11:00:00Z"),
              deployment("d1", MERGE, "REMOVED")), ("diverged", "superseded")),
            ((deployment("d2", OLDER, "SUCCESS", "2026-11-08T11:00:00Z"),
              deployment("d1", MERGE, "BUILDING")), ("diverged", "superseded")),
            ((deployment("d1", MERGE, "REMOVED"),), ("diverged", "removed")),
            ((deployment("d1", MERGE, "TELEPORTING"),), ("unknown", "status_unrecognized")),
        )
        for entries, expected in cases:
            with self.subTest(expected=expected, entries=[e["id"] for e in entries]):
                self.assertEqual(self.one_service(*entries), expected)

    def test_another_branch_never_matches(self):
        self.assertEqual(self.one_service(deployment("d1", MERGE, branch="dev")),
                         ("absent", "deployment_absent"))

    def test_a_deployment_without_a_commit_serves_but_never_matches(self):
        upload = deployment("d2", None, "SUCCESS", "2026-11-08T11:00:00Z")
        self.assertEqual(self.one_service(upload, deployment("d1", MERGE, "REMOVED")),
                         ("diverged", "superseded"))

    def test_services_aggregate_diverged_then_unknown_then_in_progress_then_absent(self):
        self.world.deployments("api", deployment("d1", MERGE, "SUCCESS"))
        self.world.deployments("admin", deployment("d2", MERGE, "DEPLOYING"))
        self.assertEqual(self.verdict(), ("in_progress", "deployment_in_progress"))
        self.world.deployments("api", deployment("d1", MERGE, "FAILED"))
        self.world.deployments("admin", exit=1, stdout="")
        self.assertEqual(self.verdict(), ("diverged", "deployment_failed"))
        self.world.deployments("api", deployment("d1", MERGE, "SUCCESS"))
        self.world.deployments("admin", deployment("d2", MERGE, "SUCCESS"))
        self.assertEqual(self.verdict(), ("satisfied", "deployed"))

    def test_the_observation_names_each_matched_deployment(self):
        self.world.deployments("api", deployment("d1", MERGE))
        self.world.deployments("admin", deployment("d2", MERGE))
        observation = adapter.inspect(request())
        self.assertEqual(observation["references"],
                         ["railway:nodo-prod/production/api/d1",
                          "railway:nodo-prod/production/admin/d2"])
        self.assertEqual(observation["observed_subject"],
                         {"commit": MERGE, "deployments": {"api": "d1", "admin": "d2"}})
        self.assertEqual([s["service"] for s in observation["facts"]["services"]], ["api", "admin"])

    def test_a_wrongly_linked_project_reads_no_deployments(self):
        self.world.status(name="other-project")
        self.assertEqual(self.verdict(), ("unknown", "project_mismatch"))
        self.world.status(environments=("staging",))
        self.assertEqual(self.verdict(), ("unknown", "project_mismatch"))
        self.assertEqual({c["argv"][0] for c in self.world.calls("railway")}, {"status"})

    def test_a_null_meta_row_is_unavailable_identity_not_a_payload_error(self):
        history = deployment("d0", None, "REMOVED", "2026-11-01T10:00:00Z", meta=None)
        self.assertEqual(self.one_service(deployment("d1", MERGE), history),
                         ("satisfied", "deployed"))
        serving_unknown = deployment("d2", None, "SUCCESS", "2026-11-08T11:00:00Z", meta=None)
        self.assertEqual(self.one_service(serving_unknown, deployment("d1", MERGE, "REMOVED")),
                         ("diverged", "superseded"))

    def test_a_malformed_deployment_list_is_payload_invalid(self):
        self.world.deployments("api", stdout='[{"id": "d1"}]')
        self.assertEqual(self.verdict(request(services=["api"])), ("unknown", "payload_invalid"))

    def test_only_read_only_cli_verbs_are_used(self):
        self.world.deployments("api", deployment("d1", MERGE))
        self.world.deployments("admin", deployment("d2", MERGE))
        adapter.inspect(request())
        self.assertEqual({c["argv"][0] for c in self.world.calls("railway")},
                         {"status", "deployment"})
        self.assertEqual({c["argv"][1] for c in self.world.calls("railway")
                          if c["argv"][0] == "deployment"}, {"list"})


class SkipTest(unittest.TestCase):
    """Plan P5.5: Railway also skips after failed or timed-out CI, and a skip proves nothing
    about the serving code unless the serving row is the push's immediate predecessor at the
    released commit's first parent. Without both kinds of evidence a skip is never ok."""

    def setUp(self):
        self.world = RailwayWorld(self)
        self.world.status()

    def skipped_api(self, *runs, older=True, parent=OLDER, **options):
        entries = [deployment("d2", MERGE, "SKIPPED", "2026-11-08T11:00:00Z")]
        if older:
            entries.append(deployment("d1", OLDER, "SUCCESS"))
        self.world.deployments("api", *entries)
        if runs or options:
            self.world.check_runs(MERGE, *runs, **options)
        if parent is not None:
            self.world.commit_parents(MERGE, parent, HOTFIX)
        return self.observe()

    def observe(self):
        observation = adapter.inspect(request(services=["api"]))
        self.assertEqual(release_adapter.effect_observation_problems(observation), [])
        self.last = observation
        return observation["outcome"], observation["reason"]

    def detail(self):
        return self.last["facts"]["services"][0]["skip_evidence"]

    def reads(self, needle):
        return [c["argv"] for c in self.world.calls("gh") if any(needle in a for a in c["argv"])]

    def test_a_skip_with_green_checks_after_the_parent_serving_row_is_benign(self):
        self.assertEqual(self.skipped_api(GREEN, ("completed", "neutral")),
                         ("satisfied", "skipped"))
        self.assertEqual(self.detail(), "complete")
        self.assertEqual(self.reads("git/commits"), [adapter.parent_argv(SLUG, MERGE)])

    def test_a_skip_after_failed_or_timed_out_ci_is_diverged(self):
        self.assertEqual(self.skipped_api(GREEN, RED), ("diverged", "skipped_after_ci_failure"))
        self.setUp()
        self.assertEqual(self.skipped_api(TIMED_OUT), ("diverged", "skipped_after_ci_failure"))

    def test_a_skip_without_ci_evidence_is_unknown(self):
        cases = (
            dict(runs=(), options={"total": 0}),
            dict(runs=(RUNNING,), options={}),
            dict(runs=(GREEN,), options={"total": 150}),
            dict(runs=(), options={"exit": 1, "stdout": ""}),
            dict(runs=(GREEN,), options={}, older=False),
        )
        for case in cases:
            with self.subTest(case=case):
                self.setUp()
                self.assertEqual(self.skipped_api(*case["runs"], older=case.get("older", True),
                                                  **case["options"]),
                                 ("unknown", "skip_unexplained"))

    def test_a_check_run_without_a_conclusion_member_is_unread_not_a_crash(self):
        """Regression (COR-002): GitHub writes `conclusion: null` for a run in progress; a run
        with no `conclusion` member at all is outside the closed shape and must not raise."""
        payload = {"total_count": 1, "check_runs": [{"id": 1, "name": "ci",
                                                     "status": "in_progress"}]}
        self.assertEqual(self.skipped_api(stdout=json.dumps(payload)),
                         ("unknown", "skip_unexplained"))
        self.assertEqual(self.detail(), "checks_unread")

    def test_green_checks_after_a_failed_attempt_do_not_explain_the_skip(self):
        """Regression (COR-001): CI that failed, caused Railway's skip and then turned green
        leaves the older serving row without the candidate's changes; the skip is explained
        by a CI failure, not by an unchanged watch path, so it stays unknown."""
        self.assertEqual(self.skipped_api(("completed", "failure", "ci"),
                                          ("completed", "success", "ci"), GREEN),
                         ("unknown", "skip_unexplained"))
        self.assertEqual(self.detail(), "checks_rerun")
        self.setUp()
        self.assertEqual(self.skipped_api(("completed", "failure", "ci"),
                                          ("completed", "failure", "ci")),
                         ("diverged", "skipped_after_ci_failure"))

    def test_one_job_name_in_two_check_suites_is_two_checks_not_a_re_run(self):
        """Regression (nodo-prod v0.51.1): two workflows each publish a job named `lint`, each
        in its own check suite; nothing was re-run, so the CI route is complete."""
        self.assertEqual(self.skipped_api(GREEN + ("lint", 118372805136), GREEN + ("build", 5),
                                          GREEN + ("lint", 118373146276)),
                         ("satisfied", "skipped"))
        self.assertEqual(self.detail(), "complete")

    def test_a_second_run_of_a_name_within_one_check_suite_is_a_re_run(self):
        self.assertEqual(self.skipped_api(("completed", "failure", "lint", 7),
                                          GREEN + ("lint", 7), GREEN + ("lint", 8)),
                         ("unknown", "skip_unexplained"))
        self.assertEqual(self.detail(), "checks_rerun")
        self.setUp()
        self.assertEqual(self.skipped_api(GREEN + ("lint", 7), GREEN + ("lint", 7)),
                         ("unknown", "skip_unexplained"))
        self.assertEqual(self.detail(), "checks_rerun")

    def test_a_failure_in_one_suite_is_not_hidden_by_a_green_namesake_in_another(self):
        """A new workflow run of the commit is a new suite: the failed one stays its own
        check's latest run."""
        self.assertEqual(self.skipped_api(("completed", "failure", "lint", 7),
                                          GREEN + ("lint", 8)),
                         ("diverged", "skipped_after_ci_failure"))

    def test_a_malformed_check_suite_is_read_as_no_suite(self):
        payload = {"total_count": 2, "check_runs": [
            {"id": 1, "name": "lint", "status": "completed", "conclusion": "success",
             "check_suite": {"id": "7"}},
            {"id": 2, "name": "lint", "status": "completed", "conclusion": "success",
             "check_suite": None}]}
        self.assertEqual(self.skipped_api(stdout=json.dumps(payload)),
                         ("unknown", "skip_unexplained"))
        self.assertEqual(self.detail(), "checks_rerun")

    def test_a_full_page_of_green_checks_is_still_over_the_limit(self):
        self.assertEqual(self.skipped_api(*[GREEN] * 101), ("unknown", "skip_unexplained"))
        self.assertEqual(self.detail(), "checks_over_limit")

    def test_an_intervening_failed_deployment_leaves_the_skip_unexplained(self):
        """Regression (plan review PR-001): green checks and an older serving row are not enough
        when a failed push sits between them — its code never served."""
        self.world.deployments("api", deployment("d3", MERGE, "SKIPPED", "2026-11-08T12:00:00Z"),
                               deployment("d2", HOTFIX, "FAILED", "2026-11-08T11:00:00Z"),
                               deployment("d1", OLDER, "SUCCESS", "2026-11-08T10:00:00Z"))
        self.world.check_runs(MERGE, GREEN)
        self.world.commit_parents(MERGE, OLDER)
        self.assertEqual(self.observe(), ("unknown", "skip_unexplained"))
        self.assertEqual(self.detail(), "intervening_deployment")
        self.assertEqual(self.reads("git/commits"), [])

    def test_an_intervening_skipped_push_leaves_the_skip_unexplained(self):
        self.world.deployments("api", deployment("d3", MERGE, "SKIPPED", "2026-11-08T12:00:00Z"),
                               deployment("d2", HOTFIX, "SKIPPED", "2026-11-08T11:00:00Z"),
                               deployment("d1", OLDER, "SUCCESS", "2026-11-08T10:00:00Z"))
        self.world.check_runs(MERGE, GREEN)
        self.assertEqual(self.observe(), ("unknown", "skip_unexplained"))
        self.assertEqual(self.detail(), "intervening_deployment")

    def test_a_serving_row_of_unknown_identity_leaves_the_skip_unexplained(self):
        """Regression (plan review PR-001): a serving row without a commit proves nothing."""
        self.world.deployments("api", deployment("d2", MERGE, "SKIPPED", "2026-11-08T11:00:00Z"),
                               deployment("d1", None, "SUCCESS", meta=None))
        self.world.check_runs(MERGE, GREEN)
        self.assertEqual(self.observe(), ("unknown", "skip_unexplained"))
        self.assertEqual(self.detail(), "serving_identity_unknown")
        self.assertEqual(self.reads("git/commits"), [])

    def test_a_serving_commit_that_is_not_the_first_parent_leaves_the_skip_unexplained(self):
        self.assertEqual(self.skipped_api(GREEN, parent=HOTFIX), ("unknown", "skip_unexplained"))
        self.assertEqual(self.detail(), "serving_not_parent")

    def test_an_unread_parent_leaves_the_skip_unexplained(self):
        self.world.deployments("api", deployment("d2", MERGE, "SKIPPED", "2026-11-08T11:00:00Z"),
                               deployment("d1", OLDER, "SUCCESS"))
        self.world.check_runs(MERGE, GREEN)
        self.world.commit_parents(MERGE, exit=1, stdout="")
        self.assertEqual(self.observe(), ("unknown", "skip_unexplained"))
        self.assertEqual(self.detail(), "parent_unread")

    def test_supersession_is_judged_before_the_skip_and_reads_no_evidence(self):
        self.world.deployments("api", deployment("d3", OLDER, "SUCCESS", "2026-11-08T12:00:00Z"),
                               deployment("d2", MERGE, "SKIPPED", "2026-11-08T11:00:00Z"))
        self.assertEqual(self.observe(), ("diverged", "superseded"))
        self.assertEqual(self.reads("check-runs") + self.reads("git/commits"), [])

    def test_the_evidence_is_read_once_and_only_for_a_skip(self):
        self.world.deployments("api", deployment("d2", MERGE, "SKIPPED", "2026-11-08T11:00:00Z"),
                               deployment("d1", OLDER))
        self.world.deployments("admin", deployment("d4", MERGE, "SKIPPED", "2026-11-08T11:00:00Z"),
                               deployment("d3", OLDER))
        self.world.check_runs(MERGE, GREEN)
        self.world.commit_parents(MERGE, OLDER)
        self.assertEqual(adapter.inspect(request())["outcome"], "satisfied")
        self.assertEqual(self.reads("check-runs"), [adapter.check_runs_argv(SLUG, MERGE)])
        self.assertEqual(self.reads("git/commits"), [adapter.parent_argv(SLUG, MERGE)])
        self.assertIn("-X", self.reads("check-runs")[0])


NODO_DELTA = ("docs/operations/deploy.md", "docs/areas/data/adr/001-pooler.md",
              "src/Infrastructure/Data/Retry.cs", "src/Infrastructure/DependencyInjection.cs",
              "tests/Infrastructure.Tests/Data/RetryTests.cs")


class WatchPathSkipTest(unittest.TestCase):
    """ADR-release-013: a skip the CI route cannot explain is benign only when Railway says no
    watched file changed and the serving row's commit is an ancestor of the released commit
    with no change under the service's root directory. The shape is nodo-prod's v0.51.1: api
    deployed the merge commit, admin skipped it and still serves the previous main tip, which
    a release later disposed as failed had deployed."""

    def setUp(self):
        self.world = RailwayWorld(self)
        self.world.status()
        self.world.deployments("api", deployment("4fa7e1d2", MERGE, created="2026-11-08T14:02:33Z"))
        self.world.check_runs(MERGE, total=0)
        self.world.commit_parents(MERGE, BASE_TIP, HEAD)

    def admin(self, *older, skipped=None, files=NODO_DELTA, **compare):
        skipped = skipped or watched("86ee94aa", MERGE, "SKIPPED", "2026-11-08T14:02:33Z")
        older = older or (watched("10043c13", BASE_TIP, created="2026-11-08T04:05:53Z"),
                          watched("a10190b2", OLDER, "REMOVED", "2026-11-07T23:12:57Z"))
        self.world.deployments("admin", skipped, *older)
        self.world.compare(BASE_TIP, MERGE, *files, **compare)
        observation = adapter.inspect(request())
        self.assertEqual(release_adapter.effect_observation_problems(observation), [])
        self.last = observation
        entry = observation["facts"]["services"][1]
        return entry["outcome"], entry["reason"]

    def evidence(self):
        entry = self.last["facts"]["services"][1]
        return entry["skip_evidence"], entry.get("watch_evidence")

    def compares(self):
        return [c["argv"] for c in self.world.calls("gh") if "/compare/" in c["argv"][-1]]

    def refused(self, watch, ci="checks_none"):
        self.assertEqual((self.last["outcome"], self.last["reason"]),
                         ("unknown", "skip_unexplained"))
        self.assertEqual(self.evidence(), (ci, watch))
        self.assertEqual(self.last["references"][-1], f"railway-skip:admin/{ci}/{watch}")

    def test_the_nodo_shape_is_benign_whatever_ci_evidence_is_missing(self):
        for runs, options in (((), {"total": 0}), ((GREEN, GREEN + ("ci",), GREEN + ("ci",)), {}),
                              ((GREEN,), {"total": 150}), ((), {"exit": 1, "stdout": ""})):
            with self.subTest(runs=runs, options=options):
                self.world.check_runs(MERGE, *runs, **options)
                self.assertEqual(self.admin(ahead=7), ("satisfied", "skipped"))
                self.assertEqual(self.evidence(), ("watch_paths_unchanged", None))
        self.assertEqual(self.compares()[0], adapter.compare_argv(SLUG, BASE_TIP, MERGE))
        self.assertIn(f"github:{SLUG}/compare/{BASE_TIP}...{MERGE}", self.last["references"])
        self.assertEqual(self.last["observed_subject"]["deployments"],
                         {"api": "4fa7e1d2", "admin": "86ee94aa"})
        self.assertEqual(adapter.inspect(predicate())["reason"], "running")

    def test_a_failed_check_is_still_diverged_and_reads_no_comparison(self):
        self.world.check_runs(MERGE, RED)
        self.assertEqual(self.admin(), ("diverged", "skipped_after_ci_failure"))
        self.assertEqual(self.compares(), [])

    def test_the_ci_route_alone_reads_no_comparison(self):
        self.world.check_runs(MERGE, GREEN)
        self.assertEqual(self.admin(), ("satisfied", "skipped"))
        self.assertEqual(self.evidence(), ("complete", None))
        self.assertEqual(self.compares(), [])

    def test_a_serving_row_that_failed_crashed_or_was_removed_stays_unexplained(self):
        for status in ("FAILED", "CRASHED", "REMOVED", "REMOVING", "BUILDING"):
            with self.subTest(status=status):
                self.admin(watched("10043c13", BASE_TIP, status, "2026-11-08T04:05:53Z"),
                           watched("a10190b2", OLDER, created="2026-11-07T23:12:57Z"))
                self.refused("intervening_deployment", "intervening_deployment")
        self.assertEqual(self.compares(), [])

    def test_no_serving_row_stays_unexplained(self):
        self.admin(watched("0ld", BASE_TIP, "SKIPPED", "2026-11-08T04:05:53Z"))
        self.refused("no_serving_deployment", "intervening_deployment")
        self.world.deployments("admin", watched("86ee94aa", MERGE, "SKIPPED", "2026-11-08T14:02:33Z"))
        self.last = adapter.inspect(request())
        self.refused("no_serving_deployment", "no_serving_deployment")

    def test_a_serving_commit_that_is_not_an_ancestor_stays_unexplained(self):
        for compare in ({"status": "diverged", "behind": 2, "merge_base": OLDER},
                        {"status": "behind", "behind": 1, "merge_base": MERGE},
                        {"status": "ahead", "behind": 0, "merge_base": OLDER},
                        {"status": "ahead", "behind": 1}):
            with self.subTest(compare=compare):
                self.admin(**compare)
                self.refused("serving_not_ancestor")

    def test_a_serving_row_of_an_unrelated_branch_stays_unexplained(self):
        self.admin(watched("10043c13", BASE_TIP, created="2026-11-08T04:05:53Z", branch="dev"))
        self.refused("serving_identity_unknown", "serving_identity_unknown")
        self.assertEqual(self.compares(), [])

    def test_a_watched_path_changed_in_between_stays_unexplained(self):
        for files in ((*NODO_DELTA, "admin/src/App.tsx"), ("admin/railway.toml",),
                      (("docs/moved.md", "admin/README.md"),), (("admin/new.ts", "web/old.ts"),)):
            with self.subTest(files=files):
                self.admin(files=files)
                self.refused("watched_path_changed")
        self.admin(files=("administration/readme.md", "src/admin/page.cs"))
        self.assertEqual(self.last["outcome"], "satisfied")

    def test_a_service_at_the_repository_root_watches_every_path(self):
        rows = (watched("86ee94aa", MERGE, "SKIPPED", "2026-11-08T14:02:33Z", root=None),
                watched("10043c13", BASE_TIP, created="2026-11-08T04:05:53Z", root=None))
        self.admin(rows[1], skipped=rows[0])
        self.refused("watched_path_changed")
        self.admin(rows[1], skipped=rows[0], files=(), status="identical")
        self.assertEqual(self.last["outcome"], "satisfied")

    def test_a_skip_railway_does_not_attribute_to_watch_paths_stays_unexplained(self):
        for skipped in (None, "", "CI check suite failed", 7):
            with self.subTest(skipped=skipped):
                self.admin(skipped=watched("86ee94aa", MERGE, "SKIPPED", "2026-11-08T14:02:33Z",
                                           skipped=skipped))
                self.refused("skip_reason_unstated")
        self.assertEqual(self.compares(), [])
        self.assertEqual(UNWATCHED, adapter.SKIP_REASON_UNWATCHED)

    def test_watch_patterns_the_adapter_cannot_evaluate_stay_unexplained(self):
        for patterns, root in ((("/shared/**",), "admin"), (("**", "../api/**"), "admin"),
                               ("**", "admin"), (("**",), 7)):
            with self.subTest(patterns=patterns, root=root):
                self.admin(skipped=watched("86ee94aa", MERGE, "SKIPPED", "2026-11-08T14:02:33Z",
                                           patterns=patterns, root=root))
                self.refused("watch_patterns_unsupported")
        self.admin(watched("10043c13", BASE_TIP, created="2026-11-08T04:05:53Z", root="web"))
        self.refused("root_directory_changed")

    def test_an_unread_or_truncated_comparison_stays_unexplained(self):
        self.admin(exit=1, stdout="")
        self.refused("diff_unread")
        self.admin(stdout=json.dumps({"status": "ahead", "behind_by": 0,
                                      "merge_base_commit": {"sha": BASE_TIP}}))
        self.refused("diff_unread")
        self.admin(files=tuple(f"docs/{n}.md" for n in range(adapter.COMPARE_FILE_LIMIT)))
        self.refused("diff_over_limit")

    def test_absent_watch_patterns_cover_the_whole_root(self):
        bare = deployment("86ee94aa", MERGE, "SKIPPED", "2026-11-08T14:02:33Z",
                          meta={"commitHash": MERGE, "branch": "main", "rootDirectory": "admin",
                                "skippedReason": UNWATCHED})
        for name, skipped in (("null patterns",
                               watched("86ee94aa", MERGE, "SKIPPED", "2026-11-08T14:02:33Z",
                                       patterns=None)),
                              ("no manifest", bare)):
            with self.subTest(name):
                self.assertEqual(self.admin(skipped=skipped), ("satisfied", "skipped"))
                self.assertEqual(self.evidence(), ("watch_paths_unchanged", None))

    def test_a_config_file_outside_the_root_directory_is_watched(self):
        skipped = watched("86ee94aa", MERGE, "SKIPPED", "2026-11-08T14:02:33Z",
                          config="/deploy/admin.railway.toml")
        self.admin(skipped=skipped, files=(*NODO_DELTA, "deploy/admin.railway.toml"))
        self.refused("watched_path_changed")
        self.admin(skipped=skipped, files=NODO_DELTA)
        self.assertEqual(self.last["outcome"], "satisfied")

    def test_a_config_file_written_with_dot_segments_is_the_same_file(self):
        for config in ("./railway.toml", "/./railway.toml", "railway.toml/."):
            with self.subTest(config=config):
                skipped = watched("86ee94aa", MERGE, "SKIPPED", "2026-11-08T14:02:33Z",
                                  config=config)
                self.admin(skipped=skipped, files=(*NODO_DELTA, "railway.toml"))
                self.refused("watched_path_changed")
                self.assertEqual(self.admin(skipped=skipped, files=NODO_DELTA),
                                 ("satisfied", "skipped"))

    def test_a_config_file_the_adapter_cannot_read_stays_unexplained(self):
        for config in (123, {"path": "railway.toml"}, ["railway.toml"], "../railway.toml"):
            with self.subTest(config=config):
                self.admin(skipped=watched("86ee94aa", MERGE, "SKIPPED", "2026-11-08T14:02:33Z",
                                           config=config), files=("railway.toml",))
                self.refused("watch_patterns_unsupported")
        skipped = watched("86ee94aa", MERGE, "SKIPPED", "2026-11-08T14:02:33Z", config=None)
        self.assertEqual(self.admin(skipped=skipped), ("satisfied", "skipped"))

    def test_a_root_directory_written_with_slashes_is_the_same_root(self):
        skipped = watched("86ee94aa", MERGE, "SKIPPED", "2026-11-08T14:02:33Z", root="/admin/")
        serving = watched("10043c13", BASE_TIP, created="2026-11-08T04:05:53Z", root="admin")
        self.admin(serving, skipped=skipped, files=(*NODO_DELTA, "admin/src/App.tsx"))
        self.refused("watched_path_changed")
        self.assertEqual(self.admin(serving, skipped=skipped), ("satisfied", "skipped"))

    def test_a_root_directory_written_with_dot_segments_is_the_same_root(self):
        for root in ("./admin", "admin/.", ".//admin/", "./"):
            with self.subTest(root=root):
                skipped = watched("86ee94aa", MERGE, "SKIPPED", "2026-11-08T14:02:33Z", root=root)
                serving = watched("10043c13", BASE_TIP, created="2026-11-08T04:05:53Z", root=root)
                changed = "src/App.tsx" if root == "./" else "admin/src/App.tsx"
                self.admin(serving, skipped=skipped, files=(*NODO_DELTA, changed))
                self.refused("watched_path_changed")
        skipped = watched("86ee94aa", MERGE, "SKIPPED", "2026-11-08T14:02:33Z", root=".")
        serving = watched("10043c13", BASE_TIP, created="2026-11-08T04:05:53Z", root=".")
        self.admin(serving, skipped=skipped, files=("admin/src/App.tsx",))
        self.refused("watched_path_changed")
        skipped = watched("86ee94aa", MERGE, "SKIPPED", "2026-11-08T14:02:33Z", root="../admin")
        self.admin(skipped=skipped)
        self.refused("watch_patterns_unsupported")

    def test_a_malformed_manifest_or_build_is_not_absent_watch_patterns(self):
        for manifest in ("invalid", ["build"], {"build": "invalid"}, {"build": ["x"]},
                         {"build": {"watchPatterns": "**"}}):
            with self.subTest(manifest=manifest):
                skipped = watched("86ee94aa", MERGE, "SKIPPED", "2026-11-08T14:02:33Z")
                skipped["meta"]["serviceManifest"] = manifest
                self.admin(skipped=skipped)
                self.refused("watch_patterns_unsupported")
        for manifest in (None, {}, {"build": None}, {"build": {}}):
            with self.subTest(manifest=manifest):
                skipped = watched("86ee94aa", MERGE, "SKIPPED", "2026-11-08T14:02:33Z")
                skipped["meta"]["serviceManifest"] = manifest
                self.assertEqual(self.admin(skipped=skipped), ("satisfied", "skipped"))

    def test_a_rename_without_its_previous_name_is_an_unread_comparison(self):
        def payload(entry):
            return json.dumps({"status": "ahead", "behind_by": 0,
                               "merge_base_commit": {"sha": BASE_TIP}, "files": [entry]})
        for entry in ({"filename": "docs/moved.md", "status": "renamed"},
                      {"filename": "docs/moved.md", "status": "renamed", "previous_filename": ""}):
            with self.subTest(entry=entry):
                self.admin(stdout=payload(entry))
                self.refused("diff_unread")
        self.admin(stdout=payload({"filename": "docs/new.md", "status": "added"}))
        self.assertEqual(self.last["outcome"], "satisfied")

    def test_a_comparison_status_other_than_ahead_or_identical_is_not_an_ancestor(self):
        for status in ("diverged", "behind"):
            with self.subTest(status=status):
                self.admin(status=status)
                self.refused("serving_not_ancestor")

    def test_the_comparison_file_limit_is_three_hundred(self):
        self.assertEqual(self.admin(files=tuple(f"docs/{n}.md" for n in range(299))),
                         ("satisfied", "skipped"))
        self.admin(files=tuple(f"docs/{n}.md" for n in range(300)))
        self.refused("diff_over_limit")

    def test_older_skipped_pushes_are_stepped_over(self):
        """Two releases in a row that leave the service alone: the comparison spans both."""
        self.assertEqual(self.admin(watched("skip1", HOTFIX, "SKIPPED", "2026-11-08T09:00:00Z"),
                                    watched("10043c13", BASE_TIP, created="2026-11-08T04:05:53Z")),
                         ("satisfied", "skipped"))

    def test_supersession_and_silent_rollback_are_judged_before_any_skip_evidence(self):
        self.world.deployments("admin", watched("new", OLDER, created="2026-11-08T15:00:00Z"),
                               watched("86ee94aa", MERGE, "SKIPPED", "2026-11-08T14:02:33Z"))
        self.assertEqual(adapter.inspect(request())["reason"], "superseded")
        self.world.deployments("admin", watched("86ee94aa", MERGE, "FAILED", "2026-11-08T14:02:33Z"),
                               watched("10043c13", BASE_TIP, created="2026-11-08T04:05:53Z"))
        self.assertEqual(adapter.inspect(request())["reason"], "silent_rollback")
        self.assertEqual(self.compares(), [])

    def test_one_comparison_serves_every_skipped_service(self):
        rows = (watched("s2", MERGE, "SKIPPED", "2026-11-08T14:02:33Z", root="api"),
                watched("s1", BASE_TIP, created="2026-11-08T04:05:53Z", root="api"))
        self.world.deployments("api", *rows)
        self.assertEqual(self.admin(), ("satisfied", "skipped"))
        self.assertEqual(len(self.compares()), 1)


class MergeTest(unittest.TestCase):
    def setUp(self):
        self.world = RailwayWorld(self)
        self.world.status()

    def merge_candidate(self):
        return {"version": "v1.2.3", "commit": HEAD, "merge": {"pr": PR, "base_tip": BASE_TIP}}

    def test_the_merge_commit_is_the_watched_commit(self):
        self.world.merged()
        self.world.deployments("api", deployment("d1", MERGE))
        self.world.deployments("admin", deployment("d2", MERGE))
        observation = adapter.inspect(request(self.merge_candidate()))
        self.assertEqual((observation["outcome"], observation["facts"]["released"]),
                         ("satisfied", MERGE))
        self.assertEqual([c["argv"] for c in self.world.calls("gh")], [PR_VIEW, commit_argv(MERGE)])

    def test_an_open_release_pr_reads_no_railway_state(self):
        self.world.merged(state="OPEN", oid=None)
        observation = adapter.inspect(request(self.merge_candidate()))
        self.assertEqual((observation["outcome"], observation["reason"]),
                         ("absent", "release_unmerged"))
        self.assertEqual(self.world.calls("railway"), [])


class FailureTest(unittest.TestCase):
    def test_a_failed_status_read_is_unknown_with_its_detail(self):
        world = RailwayWorld(self)
        world.respond("railway", ["status", "--json"], None, exit=1,
                      stderr="Error: connection refused")
        observation = adapter.inspect(request())
        self.assertEqual((observation["outcome"], observation["reason"]), ("unknown", "lookup_failed"))
        self.assertIn("connection refused", observation["facts"]["detail"])
        self.assertFalse(any(r.startswith("next-step:") for r in observation["references"]))

    def test_a_missing_cli_is_executable_missing(self):
        RailwayWorld(self)
        empty = tempfile.TemporaryDirectory()
        self.addCleanup(empty.cleanup)
        with mock.patch.dict(os.environ, {"PATH": empty.name}):
            observation = adapter.inspect(request())
        self.assertEqual((observation["outcome"], observation["reason"]),
                         ("unknown", "executable_missing"))

    def test_a_missing_cli_names_where_the_project_provides_railway(self):
        RailwayWorld(self)
        empty = tempfile.TemporaryDirectory()
        self.addCleanup(empty.cleanup)
        with mock.patch.dict(os.environ, {"PATH": empty.name}):
            observation = adapter.inspect(request())
        self.assertEqual((observation["outcome"], observation["reason"]),
                         ("unknown", "executable_missing"))
        text = adapter.NEXT_STEPS["executable_missing"]
        self.assertEqual(observation["references"][-1], text)
        self.assertIn("no railway command was found", text)
        self.assertIn("dev shell", text)
        self.assertIn("no railway command was found", release_adapter.reference_text(observation))

    def unauthorized_status(self):
        world = RailwayWorld(self)
        world.respond("railway", ["status", "--json"], None, exit=1,
                      stderr="Unauthorized. Please login with `railway login`")
        return world

    def test_an_unauthorized_status_read_names_railway_login(self):
        world = self.unauthorized_status()
        observation = adapter.inspect(request())
        self.assertEqual((observation["outcome"], observation["reason"]),
                         ("unknown", "railway_unauthorized"))
        self.assertIn("Unauthorized", observation["facts"]["detail"])
        self.assertEqual(observation["references"][-1], adapter.NEXT_STEPS["railway_unauthorized"])
        self.assertIn("`railway login`", observation["references"][-1])
        self.assertEqual([c["argv"] for c in world.calls("railway")], [["status", "--json"]])

    def test_every_railway_auth_marker_is_unauthorized(self):
        for label, stdout, stderr in (
                ("stderr", "", "Unauthorized. Please run `railway login` again."),
                ("not authenticated", "", "Not authenticated"),
                ("stdout only", "Unauthorized", "")):
            with self.subTest(label):
                world = RailwayWorld(self)
                world._answer("railway", ["status", "--json"], stdout, 1, stderr, 0)
                observation = adapter.inspect(request())
                self.assertEqual(observation["reason"], "railway_unauthorized")

    def test_a_zero_exit_is_never_unauthorized(self):
        world = RailwayWorld(self)
        world._answer("railway", ["status", "--json"], json.dumps({
            "name": "nodo-prod",
            "environments": {"edges": [{"node": {"name": "production"}}]}}), 0, "Unauthorized", 0)
        world.deployments("api", deployment("d1", MERGE))
        observation = adapter.inspect(request(services=["api"]))
        self.assertEqual((observation["outcome"], observation["reason"]),
                         ("satisfied", "deployed"))
        self.assertFalse(any(r.startswith("next-step:") for r in observation["references"]))

    def test_an_unauthorized_service_read_ends_the_references_once(self):
        world = RailwayWorld(self)
        world.status()
        world.deployments("api", deployment("d1", MERGE))
        refused = "Unauthorized. Please run `railway login` again."
        admin = ["deployment", "list", "--service", "admin", "--environment", "production",
                 "--json"]
        world.respond("railway", admin, None, exit=1, stderr=refused)
        observation = adapter.inspect(request())
        text = adapter.NEXT_STEPS["railway_unauthorized"]
        self.assertEqual((observation["outcome"], observation["reason"]),
                         ("unknown", "railway_unauthorized"))
        self.assertEqual(observation["facts"]["services"][1]["reason"], "railway_unauthorized")
        self.assertEqual(observation["references"][-2], "railway:nodo-prod/production/api/d1")
        self.assertEqual(observation["references"][-1], text)
        world.respond("railway", ["deployment", "list", "--service", "api", "--environment",
                                  "production", "--json"], None, exit=1, stderr=refused)
        observation = adapter.inspect(request())
        self.assertEqual(
            [r for r in observation["references"] if r.startswith("next-step:")], [text])

    def test_one_budget_bounds_every_read(self):
        world = RailwayWorld(self)
        world.status()
        world.deployments("api", deployment("d1", MERGE), sleep=3)
        with mock.patch.object(adapter, "COLLECTION_BUDGET_SECONDS", 1):
            observation = adapter.inspect(request(services=["api"]))
        self.assertEqual((observation["outcome"], observation["reason"]),
                         ("unknown", "lookup_timeout"))


class RunningIdentityTest(unittest.TestCase):
    def setUp(self):
        self.world = RailwayWorld(self)
        self.world.status()

    def answer(self, value):
        observation = adapter.inspect(value)
        self.assertEqual(release_adapter.predicate_observation_problems(observation), [])
        if observation["outcome"] != "satisfied" and value["predicate"] == "running_subject_identity":
            self.assertIn(observation["reason"],
                          transaction_plan.DERIVED_REASONS["running_subject_identity"])
        return observation["outcome"], observation["reason"]

    def test_every_service_serving_the_released_commit_is_running(self):
        self.world.deployments("api", deployment("d1", MERGE))
        self.world.deployments("admin", deployment("d2", MERGE))
        self.assertEqual(self.answer(predicate()), ("satisfied", "running"))

    def test_a_service_serving_another_commit_is_a_subject_mismatch(self):
        self.world.deployments("api", deployment("d1", MERGE))
        self.world.deployments("admin", deployment("d3", MERGE, "FAILED", "2026-11-08T11:00:00Z"),
                               deployment("d2", OLDER))
        self.assertEqual(self.answer(predicate()), ("unsatisfied", "subject_mismatch"))

    def test_a_benign_skip_is_running_and_a_ci_failure_skip_is_a_mismatch(self):
        self.world.deployments("api", deployment("d1", MERGE))
        self.world.deployments("admin", deployment("d3", MERGE, "SKIPPED", "2026-11-08T11:00:00Z"),
                               deployment("d2", OLDER))
        self.world.check_runs(MERGE, GREEN)
        self.world.commit_parents(MERGE, OLDER)
        self.assertEqual(self.answer(predicate()), ("satisfied", "running"))
        self.world.check_runs(MERGE, RED)
        self.assertEqual(self.answer(predicate()), ("unsatisfied", "subject_mismatch"))
        self.world.check_runs(MERGE, RUNNING)
        self.assertEqual(self.answer(predicate()), ("unknown", "identity_unobservable"))

    def test_a_skip_without_code_evidence_is_never_running(self):
        self.world.deployments("api", deployment("d1", MERGE))
        self.world.check_runs(MERGE, GREEN)
        self.world.commit_parents(MERGE, OLDER)
        for older in ([deployment("d2", HOTFIX, "FAILED", "2026-11-08T10:30:00Z"),
                       deployment("d1o", OLDER, "SUCCESS", "2026-11-08T10:00:00Z")],
                      [deployment("d1o", None, "SUCCESS", "2026-11-08T10:00:00Z", meta=None)]):
            with self.subTest(older=[e["id"] for e in older]):
                self.world.deployments("admin",
                                       deployment("d3", MERGE, "SKIPPED", "2026-11-08T11:00:00Z"),
                                       *older)
                self.assertEqual(self.answer(predicate()), ("unknown", "identity_unobservable"))

    def test_an_unauthorized_read_is_unobservable_with_its_next_step(self):
        self.world.respond("railway", ["status", "--json"], None, exit=1,
                           stderr="Unauthorized. Please login with `railway login`")
        observation = adapter.inspect(predicate())
        self.assertEqual((observation["outcome"], observation["reason"]),
                         ("unknown", "identity_unobservable"))
        self.assertEqual(observation["references"][-1], adapter.NEXT_STEPS["railway_unauthorized"])

    def test_an_unreadable_service_is_unobservable_and_other_predicates_unsupported(self):
        self.world.deployments("api", deployment("d1", MERGE))
        self.world.deployments("admin", exit=1, stdout="")
        self.assertEqual(self.answer(predicate()), ("unknown", "identity_unobservable"))
        self.assertEqual(self.answer(predicate(name="publication_visible")),
                         ("unknown", "predicate_unsupported"))


class CompiledRailwayWatchTest(unittest.TestCase):
    """AC3: the unit the release core compiles and binds is one the real adapter accepts."""

    def setUp(self):
        self.world = RailwayWorld(self)
        self.world.status()

    def bound(self, profile, candidate):
        compiled = release_profile.compile_profile("railway", profile, support.base_contract())
        inputs = release_profile.bind_candidate(compiled, candidate)
        unit = next(u["parameters"] for u in inputs["proof"]["units"] if u["name"] == "deploy")
        return unit, release_adapter.core_binding(adapter, compiled, "railway")

    def test_a_railway_watched_profile_compiles_and_its_unit_is_accepted(self):
        unit, binding = self.bound(support.railway_watched_profile(), dict(support.CANDIDATE))
        self.assertEqual(unit["target"], {"handle": "railway-site", "kind": "github_repository",
                                          "repository": SLUG, "branch": "main"})
        self.assertEqual(unit["config"], support.RAILWAY_CONFIG)
        commit = support.CANDIDATE["commit"]
        self.world.deployments("api", deployment("d1", commit))
        self.world.deployments("admin", deployment("d2", commit))
        result = binding.inspect({"parameters": unit})
        self.assertEqual((result["outcome"], json.loads(result["reference"])["reason"]),
                         ("satisfied", "deployed"))
        observed = binding.observe({"predicate": "running_subject_identity",
                                    "parameters": {"name": "deploy", "parameters": unit}})
        self.assertEqual((observed["outcome"], observed["reason"]), ("satisfied", "running"))

    def test_the_merge_shape_watches_the_merge_commit(self):
        candidate = {**support.CANDIDATE, "merge": dict(support.MERGE)}
        unit, binding = self.bound(support.railway_watched_merge_profile(), candidate)
        self.assertEqual(unit["candidate"]["merge"], support.MERGE)
        self.world.merged(parents=(support.MERGE["base_tip"], support.CANDIDATE["commit"]))
        self.world.deployments("api", deployment("d1", MERGE))
        self.world.deployments("admin", deployment("d2", MERGE, "FAILED"))
        result = binding.inspect({"parameters": unit})
        self.assertEqual((result["outcome"], json.loads(result["reference"])["reason"]),
                         ("diverged", "deployment_failed"))


class LinkageTest(unittest.TestCase):
    CONFIG = {"project": "nodo-prod", "environment": "production", "services": ["api"]}
    PROBLEM = "the linked project is not nodo-prod with environment production"

    def test_a_matching_link_has_no_problem(self):
        payload = {"name": "nodo-prod", "environments": {"edges": [
            {"node": {"name": "staging"}}, {"node": {"name": "production"}}]}}
        self.assertIsNone(adapter.linkage_problem(payload, self.CONFIG))

    def test_another_project_or_a_missing_environment_is_a_problem(self):
        payloads = [
            {"name": "other", "environments": {"edges": [{"node": {"name": "production"}}]}},
            {"name": "nodo-prod", "environments": {"edges": [{"node": {"name": "staging"}}]}},
            {"name": "nodo-prod"},
            {"name": "nodo-prod", "environments": {"edges": ["x", {"node": "y"}]}},
            [],
        ]
        for payload in payloads:
            with self.subTest(payload=payload):
                self.assertEqual(adapter.linkage_problem(payload, self.CONFIG), self.PROBLEM)


F = {f"docs/{n}.md": str(n) for n in range(301)}


class LocalWatchProofTest(unittest.TestCase):
    """ADR-release-013: the changed paths come from git in a cached partial clone, with no file
    limit; GitHub's capped compare is only the fallback when the local read cannot run."""

    def setUp(self):
        self.fresh()

    def fresh(self, git=True):
        """One complete, isolated arrange: a new world, origin and serving commit."""
        self.world = RailwayWorld(self)
        self.world.status()
        self.origin = self.world.origin()
        if git:
            self.world.use_git()
        self.S = self.origin.commit(write={"admin/app.py": "a", "admin/railway.toml": "t",
                                           "src/keep.txt": "k"})
        return self.world, self.origin, self.S

    def admin(self, released, serving=None, config="/admin/railway.toml"):
        serving = self.S if serving is None else serving
        world = self.world
        world.check_runs(released, total=0)
        world.deployments("api", deployment("api1", released, created="2026-11-08T14:02:33Z"))
        world.deployments(
            "admin",
            watched("skip", released, "SKIPPED", "2026-11-08T14:02:33Z", config=config),
            watched("serve", serving, created="2026-11-08T04:05:53Z", config=config))
        observation = adapter.inspect(request(candidate={"commit": released}))
        self.assertEqual(release_adapter.effect_observation_problems(observation), [])
        self.last = observation
        return observation["facts"]["services"][1]

    def compares(self):
        return [c for c in self.world.calls("gh") if "/compare/" in c["argv"][-1]]

    def test_a_complete_local_diff_of_more_than_300_files_outside_the_root_is_benign(self):
        M = self.origin.commit(self.S, write=F)
        entry = self.admin(M)
        self.assertEqual((entry["outcome"], entry["reason"]), ("satisfied", "skipped"))
        self.assertEqual(entry["skip_evidence"], "watch_paths_unchanged")
        self.assertNotIn("watch_evidence", entry)
        self.assertEqual(self.compares(), [])
        self.assertIn(f"git:{SLUG}/{self.S}...{M}", self.last["references"])

    def test_one_watched_change_among_301_files_is_a_watched_change(self):
        P = "deploy/a\rb.toml"
        cases = {
            "watched file": lambda o, S: (S, o.commit(S, write={**F, "admin/app.py": "b"}), None),
            "rename": lambda o, S: (S, o.commit(S, write=F,
                                                rename={"admin/app.py": "docs/app.py"}), None),
            "config": lambda o, S: self.config_case(o, S, "deploy/admin.toml"),
            "carriage return": lambda o, S: self.config_case(o, S, P),
            "submodule": lambda o, S: self.submodule_case(o, S),
        }
        for name, build in cases.items():
            with self.subTest(name):
                _, origin, S = self.fresh()
                serving, M, config = build(origin, S)
                entry = self.admin(M, serving=serving, **({"config": config} if config else {}))
                self.assertEqual((entry["outcome"], entry["reason"]),
                                 ("unknown", "skip_unexplained"))
                self.assertEqual(entry["watch_evidence"], "watched_path_changed")
                self.assertTrue(self.last["references"][-1].endswith("/watched_path_changed"))
                self.assertIn(f"git:{SLUG}/{serving}...{M}", self.last["references"])

    def config_case(self, origin, S, path):
        S2 = origin.commit(S, write={path: "x"})
        return S2, origin.commit(S2, write={**F, path: "y"}), path

    def submodule_case(self, origin, S):
        self.world.gitconfig.write_text("[diff]\n\tignoreSubmodules = all\n", encoding="utf-8")
        S2 = origin.commit(S, gitlinks={"admin/vendor": "1" * 40})
        return S2, origin.commit(S2, write=F, gitlinks={"admin/vendor": "2" * 40}), None

    def test_a_serving_commit_that_is_not_an_ancestor_is_proven_locally(self):
        side = self.origin.commit(self.S, write={"docs/side.md": "s"})
        M = self.origin.commit(self.S, write=F)
        self.world.compare(side, M)
        entry = self.admin(M, serving=side)
        self.assertEqual(entry["watch_evidence"], "serving_not_ancestor")
        self.assertEqual(self.compares(), [])

    def test_a_local_read_that_cannot_run_falls_back_to_githubs_capped_compare(self):
        E = "e" * 40
        names = tuple(f"docs/{n}.md" for n in range(300))
        for name, git, serving, compare, evidence in (
                ("a1", False, "S", {"files": names}, "diff_over_limit"),
                ("a2", False, "S", {"exit": 1, "stdout": ""}, "diff_unread"),
                ("b1", True, E, {"files": names}, "diff_over_limit"),
                ("b2", True, E, {"exit": 1, "stdout": ""}, "diff_unread")):
            with self.subTest(name):
                _, origin, S = self.fresh(git=git)
                serving = S if serving == "S" else serving
                M = origin.commit(S, write=F)
                self.world.compare(serving, M, *compare.get("files", ()),
                                   **{k: v for k, v in compare.items() if k != "files"})
                entry = self.admin(M, serving=serving)
                self.assertEqual(entry["watch_evidence"], evidence)
                if evidence == "diff_over_limit":
                    self.assertIn(f"github:{SLUG}/compare/{serving}...{M}",
                                  self.last["references"])
                self.assertFalse([r for r in self.last["references"] if r.startswith("git:")])

    def store(self):
        return Path(os.environ["HOME"]) / ".cache/agent-platform/railway-deploy/fagenorn/nix-config.git"

    def tripping_store(self):
        """A store whose next fetch trips git's auto maintenance, and the marker its hook leaves.

        Returns `(M1, M2, marker, store)`: the store holds `M1`, its gc thresholds are one pack,
        and `M2` is a commit on the origin that no read has fetched yet.
        """
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("GIT_CONFIG_PARAMETERS", None)
        self.world.gitconfig.write_text("[fetch]\n\tunpackLimit = 1\n", encoding="utf-8")
        M1 = self.origin.commit(self.S, write={"docs/1.md": "1"})
        entry = self.admin(M1)
        self.assertEqual((entry["outcome"], entry["reason"]), ("satisfied", "skipped"))
        store = self.store()
        # `maintenance.strategy=gc` pins the task the hook belongs to: a newer git defaults to a
        # geometric repack, which never runs `gc --auto` and so never reaches `pre-auto-gc`.
        for key, value in (("gc.auto", "1"), ("gc.autoPackLimit", "1"),
                           ("maintenance.auto", "true"), ("maintenance.strategy", "gc")):
            subprocess.run([REAL_GIT, "config", "--file", str(store / "config"), key, value],
                           check=True, capture_output=True, env=git_isolation.git_env())
        marker = self.world.root / "auto-gc.pid"
        armed = self.world.root / "auto-gc.armed"
        hook =store / "hooks" / "pre-auto-gc"
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text(
            f"#!{sys.executable}\nimport os\n"
            f"if os.path.exists({str(armed)!r}):\n"
            f"    open({str(marker)!r}, 'a').close()\n"
            "raise SystemExit(1)\n", encoding="utf-8")
        hook.chmod(0o755)
        armed.touch()

        def end_maintenance():
            """Stop the hook from leaving a marker, then wait out the detached maintenance a
            trip starts, which outlives the fetch and can run the hook again during cleanup."""
            armed.unlink(missing_ok=True)
            busy = (store / "gc.pid", store / "objects" / "maintenance.lock")
            deadline = time.monotonic() + 10
            while any(path.exists() for path in busy) and time.monotonic() < deadline:
                time.sleep(0.05)

        self.addCleanup(end_maintenance)
        M2 = self.origin.commit(M1, write={"docs/2.md": "2"})
        return M1, M2, marker, store

    def test_a_read_in_a_store_whose_gc_thresholds_trip_leaves_no_maintenance_behind(self):
        M1, M2, marker, store = self.tripping_store()
        entry = self.admin(M2, serving=M1)
        self.assertEqual((entry["outcome"], entry["reason"]), ("satisfied", "skipped"))
        self.assertIn(f"git:{SLUG}/{M1}...{M2}", self.last["references"])
        deadline = time.monotonic() + 3
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(marker.exists(), "an adapter git child started auto maintenance")
        self.assertFalse((store / "gc.pid").exists())

    def test_the_tripping_fixture_starts_auto_maintenance_from_a_plain_fetch(self):
        M1, M2, marker, store = self.tripping_store()
        stray = self.world.root / "stray-objects"
        stray.mkdir()
        os.environ["GIT_OBJECT_DIRECTORY"] = str(stray)
        os.environ["GIT_COMMON_DIR"] = str(stray)
        env = {**git_isolation.git_env(), "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": str(self.world.gitconfig), "GIT_TERMINAL_PROMPT": "0",
               "GIT_NO_LAZY_FETCH": "1"}
        done = subprocess.run(
            [REAL_GIT, "--git-dir", str(store), "fetch", "--quiet", "--no-tags",
             f"file://{self.origin.path}", f"{M2}:refs/railway/{M2}"],
            capture_output=True, timeout=30, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(list(stray.iterdir()), [], "the fetch wrote outside the store")
        deadline = time.monotonic() + 10
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(marker.exists(),
                        "the fixture did not trip auto maintenance, so case A proves nothing")

    def test_the_store_is_a_blob_less_partial_clone_under_the_cache(self):
        self.world.gitconfig.write_text(
            "[gc]\n\tauto = 0\n[maintenance]\n\tauto = false\n", encoding="utf-8")
        M = self.origin.commit(self.S, write=F)
        entry = self.admin(M)
        self.assertEqual((entry["outcome"], entry["reason"]), ("satisfied", "skipped"))
        store = self.store()
        self.assertEqual(adapter.git_store(SLUG), store)
        for key, value in (("remote.origin.promisor", "true"),
                           ("remote.origin.partialclonefilter", "blob:none"),
                           ("remote.origin.url", "https://github.com/fagenorn/nix-config.git"),
                           ("gc.auto", "0"), ("maintenance.auto", "false")):
            done = subprocess.run([REAL_GIT, "config", "--file", str(store / "config"), "--get", key],
                                  capture_output=True, text=True, env=git_isolation.git_env())
            self.assertEqual(done.stdout.strip(), value, key)
        entry = self.admin(M)
        self.assertEqual((entry["outcome"], entry["reason"]), ("satisfied", "skipped"))

    def test_git_runs_through_gh_credentials_without_a_prompt_within_the_budget(self):
        M = self.origin.commit(self.S, write=F)
        ticks = itertools.count(1000.0, 0.5)
        seen = []

        class Recording(subprocess.Popen):
            def __init__(self, args, **kwargs):
                self.recorded_env = kwargs.get("env")
                super().__init__(args, **kwargs)

            def communicate(self, input=None, timeout=None):
                if timeout is not None:
                    seen.append((self.args, self.recorded_env, timeout))
                return super().communicate(input, timeout)

        with mock.patch.object(adapter.subprocess, "Popen", Recording), \
                mock.patch.object(adapter.time, "monotonic", side_effect=lambda: next(ticks)):
            entry = self.admin(M)
        self.assertEqual((entry["outcome"], entry["reason"]), ("satisfied", "skipped"))
        calls = [c for c in seen if c[0][0] == "git"]
        self.assertTrue(calls)
        timeouts = [timeout for _, _, timeout in calls]
        for _, env, timeout in calls:
            self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
            self.assertEqual(env["GIT_NO_LAZY_FETCH"], "1")
            self.assertTrue(0 < timeout <= adapter.COLLECTION_BUDGET_SECONDS)
        self.assertEqual(timeouts, sorted(set(timeouts), reverse=True))
        self.assertGreaterEqual(timeouts[0] - timeouts[-1], 0.5 * (len(timeouts) - 1))
        store = str(self.store())
        argvs = [argv for argv, _, _ in calls]
        self.assertIn(adapter.git_fetch_argv(store, self.S, M), argvs)
        self.assertIn(adapter.git_diff_argv(store, self.S, M), argvs)
        helper = ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"]
        self.assertEqual(adapter.git_fetch_argv("/s", "b", "h"), [
            "git", "--git-dir", "/s", *helper, "fetch", "--quiet", "--no-tags",
            "--no-auto-maintenance", "--filter=blob:none", "origin", "b:refs/railway/b", "h:refs/railway/h"])
        self.assertEqual(adapter.git_diff_argv("/s", "b", "h"), [
            "git", "--git-dir", "/s", *helper, "diff", "--name-status",
            "--no-renames", "-z", "--no-ext-diff", "--ignore-submodules=none", "b", "h"])

    def test_an_exported_git_dir_neither_redirects_the_store_nor_touches_that_repository(self):
        M = self.origin.commit(self.S, write=F)
        other = self.world.root / "other"
        env = {**git_isolation.git_env(), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        for args in (["init", "--bare", "--quiet", str(other)],
                     ["--git-dir", str(other), "config", "remote.origin.url",
                      "https://example.invalid/keep.git"]):
            subprocess.run([REAL_GIT, *args], check=True, capture_output=True, env=env)
        with mock.patch.dict(os.environ, {"GIT_DIR": str(other)}):
            entry = self.admin(M)
        self.assertEqual((entry["outcome"], entry["reason"]), ("satisfied", "skipped"))
        self.assertIn(f"git:{SLUG}/{self.S}...{M}", self.last["references"])
        for git_dir, url in ((other, "https://example.invalid/keep.git"),
                             (self.store(), "https://github.com/fagenorn/nix-config.git")):
            done = subprocess.run([REAL_GIT, "--git-dir", str(git_dir), "config", "--get",
                                   "remote.origin.url"], capture_output=True, text=True, env=env)
            self.assertEqual(done.stdout.strip(), url)

    def wrap_git(self, before):
        """Replace the world's `git` with a script that runs `before` (Python) and then the real git."""
        wrapper = self.world.bin / "git"
        wrapper.unlink()
        wrapper.write_text(
            f"#!{sys.executable}\nimport os, subprocess, sys, time\n{before}\n"
            f"os.execv({REAL_GIT!r}, [{REAL_GIT!r}] + sys.argv[1:])\n", encoding="utf-8")
        wrapper.chmod(0o755)

    def test_an_inherited_graft_file_never_makes_unrelated_commits_related(self):
        unrelated = self.origin.commit(write={"admin/app.py": "a", "admin/railway.toml": "t",
                                              "src/keep.txt": "k"})
        graft = self.world.root / "grafts"
        graft.write_text(f"{unrelated} {self.S}\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"GIT_GRAFT_FILE": str(graft)}):
            entry = self.admin(unrelated)
        self.assertEqual(entry["watch_evidence"], "serving_not_ancestor")
        self.assertIn(f"git:{SLUG}/{self.S}...{unrelated}", self.last["references"])
        self.assertEqual(self.compares(), [])

    def test_an_inherited_shallow_file_never_hides_the_released_commits_parent(self):
        released = self.origin.commit(self.S, write=F)
        shallow = self.world.root / "shallow"
        shallow.write_text(f"{released}\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"GIT_SHALLOW_FILE": str(shallow)}):
            entry = self.admin(released)
        self.assertEqual((entry["outcome"], entry["reason"]), ("satisfied", "skipped"))
        self.assertIn(f"git:{SLUG}/{self.S}...{released}", self.last["references"])

    def test_an_exported_git_config_neither_receives_the_cache_settings_nor_selects_them(self):
        M = self.origin.commit(self.S, write=F)
        other = self.world.root / "other-config"
        other.write_text("[remote \"origin\"]\n\turl = https://example.invalid/keep.git\n",
                         encoding="utf-8")
        before = other.read_bytes()
        with mock.patch.dict(os.environ, {"GIT_CONFIG": str(other)}):
            entry = self.admin(M)
        self.assertEqual((entry["outcome"], entry["reason"]), ("satisfied", "skipped"))
        self.assertIn(f"git:{SLUG}/{self.S}...{M}", self.last["references"])
        self.assertEqual(other.read_bytes(), before)
        done = subprocess.run([REAL_GIT, "--git-dir", str(self.store()), "config", "--get",
                               "remote.origin.url"], capture_output=True, text=True,
                              env={**git_isolation.git_env(), "GIT_CONFIG_GLOBAL": os.devnull})
        self.assertEqual(done.stdout.strip(), "https://github.com/fagenorn/nix-config.git")

    def test_a_host_that_refuses_bare_repository_discovery_still_reads_locally(self):
        self.world.gitconfig.write_text("[safe]\n\tbareRepository = explicit\n", encoding="utf-8")
        M = self.origin.commit(self.S, write=F)
        entry = self.admin(M)
        self.assertEqual((entry["outcome"], entry["reason"]), ("satisfied", "skipped"))
        self.assertIn(f"git:{SLUG}/{self.S}...{M}", self.last["references"])
        self.assertEqual(self.compares(), [])

    def test_a_timed_out_git_read_ends_the_descendants_it_started(self):
        M = self.origin.commit(self.S, write=F)
        pid_file = self.world.root / "descendant.pid"
        self.wrap_git(
            "if 'fetch' in sys.argv:\n"
            "    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
            f"    open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
            "    time.sleep(120)\n")
        self.world.compare(self.S, M, "docs/0.md")
        with mock.patch.object(adapter, "COLLECTION_BUDGET_SECONDS", 6):
            entry = self.admin(M)
        self.assertEqual((entry["outcome"], entry["reason"]), ("satisfied", "skipped"))
        self.assertIn(f"github:{SLUG}/compare/{self.S}...{M}", self.last["references"])
        pid = int(pid_file.read_text("utf-8"))
        deadline = time.monotonic() + 5
        alive = True
        while alive and time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                alive = False
        if alive:
            os.kill(pid, signal.SIGKILL)
        self.assertFalse(alive, "the descendant of a timed-out git read survived")

    def test_a_descendant_left_running_by_a_finished_git_child_is_ended(self):
        M = self.origin.commit(self.S, write=F)
        pid_file = self.world.root / "survivor.pid"
        self.wrap_git(
            "if 'merge-base' in sys.argv:\n"
            "    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'],\n"
            "                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
            f"    open({str(pid_file)!r}, 'w').write(str(child.pid))\n")
        entry = self.admin(M)
        self.assertEqual((entry["outcome"], entry["reason"]), ("satisfied", "skipped"))
        pid = int(pid_file.read_text("utf-8"))
        deadline = time.monotonic() + 5
        alive = True
        while alive and time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                alive = False
        if alive:
            os.kill(pid, signal.SIGKILL)
        self.assertFalse(alive, "the descendant of a finished git read survived")

    def test_a_rename_is_read_without_a_lazy_fetch_of_any_blob(self):
        body = "".join(f"line {n}\n" for n in range(60))
        S2 = self.origin.commit(self.S, write={"admin/moved.py": body})
        M = self.origin.commit(S2, write={**F, "docs/moved.py": body + "tail\n"},
                               delete=["admin/moved.py"])
        entry = self.admin(M, serving=S2)
        self.assertEqual((entry["outcome"], entry["reason"]), ("unknown", "skip_unexplained"))
        self.assertEqual(entry["watch_evidence"], "watched_path_changed")
        self.assertIn(f"git:{SLUG}/{S2}...{M}", self.last["references"])
        listing = subprocess.run(
            [REAL_GIT, "--git-dir", str(self.store()), "cat-file", "--batch-all-objects",
             "--batch-check"], capture_output=True, text=True, check=True,
            env={**git_isolation.git_env(), "GIT_NO_LAZY_FETCH": "1"}).stdout
        self.assertEqual([line for line in listing.splitlines() if " blob " in line], [])

    def test_a_name_status_stream_cut_short_is_not_a_complete_comparison(self):
        M = self.origin.commit(self.S, write=F)
        self.wrap_git(
            "if 'diff' in sys.argv:\n"
            "    sys.stdout.buffer.write(b'M\\0docs/readme')\n"
            "    sys.exit(0)\n")
        self.world.compare(self.S, M, "admin/app.py")
        entry = self.admin(M)
        self.assertEqual(entry["watch_evidence"], "watched_path_changed")
        self.assertIn(f"github:{SLUG}/compare/{self.S}...{M}", self.last["references"])
        self.assertFalse([r for r in self.last["references"] if r.startswith("git:")])

    def test_the_next_fetch_negotiates_from_what_the_store_already_holds(self):
        M1 = self.origin.commit(self.S, write={"docs/1.md": "1"})
        M2 = self.origin.commit(M1, write={"docs/2.md": "2"})
        self.admin(M1)
        trace = self.world.root / "packets.txt"
        with mock.patch.dict(os.environ, {"GIT_TRACE_PACKET": str(trace)}):
            entry = self.admin(M2, serving=M1)
        self.assertEqual((entry["outcome"], entry["reason"]), ("satisfied", "skipped"))
        self.assertIn(f"fetch> have {M1}", trace.read_text("utf-8", errors="replace"))

    def test_a_slow_local_read_leaves_githubs_compare_time_to_answer(self):
        M = self.origin.commit(self.S, write=F)
        stall = self.world.bin / "git"
        stall.unlink()
        stall.write_text(
            f"#!{sys.executable}\nimport os, sys, time\n"
            "if 'fetch' in sys.argv:\n    time.sleep(60)\n"
            f"os.execv({REAL_GIT!r}, [{REAL_GIT!r}] + sys.argv[1:])\n", encoding="utf-8")
        stall.chmod(0o755)
        self.world.compare(self.S, M, "docs/0.md")
        with mock.patch.object(adapter, "COLLECTION_BUDGET_SECONDS", 6):
            entry = self.admin(M)
        self.assertEqual((entry["outcome"], entry["reason"]), ("satisfied", "skipped"))
        self.assertIn(f"github:{SLUG}/compare/{self.S}...{M}", self.last["references"])


class ParkedReleaseReplayTest(unittest.TestCase):
    """The v0.68.0 shape that parked on a 314-file comparison resumes `satisfied` (D7)."""

    def test_the_parked_v0_68_0_shape_reads_satisfied_on_a_resume(self):
        world = RailwayWorld(self)
        world.status()
        origin = world.origin()
        S = origin.commit(write={"admin/app.py": "a", "admin/railway.toml": "t",
                                 "src/a.txt": "a"})
        H1 = origin.commit(S, write={f"src/{n}.txt": str(n) for n in range(120)})
        H2 = origin.commit(H1, write={f"web/{n}.txt": str(n) for n in range(120)})
        H3 = origin.commit(H2, write={f"docs/{n}.md": str(n) for n in range(40)},
                           delete=["src/a.txt"])
        B = origin.commit(H3, write={"CHANGELOG.md": "0.68.0"})
        api = {f"api/{n}.cs": str(n) for n in range(30)}
        C = origin.commit(B, write=api, rename={"web/0.txt": "web/renamed.txt"})
        M = origin.commit(B, C, write=api, rename={"web/0.txt": "web/renamed.txt"})
        world.merged(oid=M, parents=(B, C))
        world.check_runs(M, GREEN)
        world.deployments("api", deployment("api68", M, created="2026-12-06T20:00:00Z"))
        world.deployments(
            "admin",
            watched("adm68", M, "SKIPPED", "2026-12-06T20:00:00Z"),
            watched("admH3", H3, "SKIPPED", "2026-12-05T10:00:00Z"),
            watched("admH2", H2, "SKIPPED", "2026-12-04T10:00:00Z"),
            watched("admH1", H1, "SKIPPED", "2026-12-03T10:00:00Z"),
            watched("adm2bdd", S, created="2026-12-01T10:00:00Z"))
        world.compare(S, M, *(f"src/{n}.txt" for n in range(300)))
        value = request({"version": "v0.68.0", "commit": C, "merge": {"pr": PR, "base_tip": B}})

        parked = adapter.inspect(value)
        self.assertEqual((parked["outcome"], parked["reason"]), ("unknown", "skip_unexplained"))
        self.assertEqual(parked["references"][-1],
                         "railway-skip:admin/intervening_deployment/diff_over_limit")
        self.assertEqual(parked["facts"]["released"], M)

        world.use_git()
        resumed = adapter.inspect(value)
        self.assertEqual((resumed["outcome"], resumed["reason"]), ("satisfied", "deployed"))
        entry = resumed["facts"]["services"][1]
        self.assertEqual((entry["outcome"], entry["reason"]), ("satisfied", "skipped"))
        self.assertEqual(entry["skip_evidence"], "watch_paths_unchanged")
        self.assertEqual(resumed["facts"]["released"], M)
        self.assertIn(f"git:{SLUG}/{S}...{M}", resumed["references"])
        self.assertFalse([r for r in resumed["references"] if r.startswith("railway-skip:")])
