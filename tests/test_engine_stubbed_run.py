"""Scenario tests for the setup of the shipped `deliver` procedure on the fixture project: the delivery that lands a
merged pull request, the lane, each refusal and the claim.

Each case runs `engine deliver` as a child process against a built fixture project, a fake tracker and a stubbed launcher
(`tests/engine_stubbed_world.py`), and reads what the run left. The module judges the coverage of `setup`; the rest of
the delivery is the scenario modules' `tests/test_engine_stubbed_*.py`.
"""

from __future__ import annotations

import ast
import importlib
import io
import json
import os
import shutil
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.claims import forge_markers
from tests.engine_fixture import AdoptedFixtures, FixtureProject
from tests.engine_plan_fixtures import REFUSED_REPLIES
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage, test_ids
from tests.engine_stubbed_scenario import Scenario, model_of
from tests.engine_stubbed_world import StubbedRun
from tests.guard_policy_world import REAL_GIT, install_platform_manifest_in_environ

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


STEPS = StepCoverage(PROCEDURES, ("setup",))
LOOK_BODY = ("Add a greet() function.\n\n## Acceptance criteria\n\n"
             "- [ ] [human] before merge: the greeting text — measured: the owner, on the pull request\n")
SETUP_WALK = [("contract", "ok"), ("review", "clear"), ("preflight", "clear"), ("existing", "absent"),
              ("applies", "applies"), ("acquire", "acquired"), ("worktree", "made"), ("look", "unmarked")]


class StubbedRunTest(Scenario):
    def test_a_stubbed_delivery_lands_a_merged_pull_request_and_closes_the_issue(self):
        run = self.stubbed()

        done = run.deliver()

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        self.assertLessEqual({"contract", "implement", "merge-pr", "close", "closing"}, run.visited())
        root = run.runs()[0]
        setup = run.children(root)[0]
        self.assertEqual(run.transitions(setup), SETUP_WALK)
        renewals = [e for e in run.events(setup) if e["event"] == "keep_alive_ran"]
        self.assertEqual([(e["step"], e["verdict"]) for e in renewals], [("worktree", "renewed")])
        self.assertEqual(run.transitions(root), [("start", "done"), ("issue", "read"), ("lane", "direct"),
                                                 ("direct-lane", "done"), ("verification", "done"),
                                                 ("landing", "done"), ("closing", "done")])
        direct = self.child(run, "direct")
        transitions = run.transitions(direct)
        for edge in (("implement", "done"), ("implemented", "lite"), ("lite-group", "pass"),
                     ("lite-tally", "clean")):
            self.assertIn(edge, transitions)
        renewed = [e for e in run.events(direct) if e["event"] == "keep_alive_ran" and e["step"] == "implement"]
        self.assertEqual([e["verdict"] for e in renewed], ["renewed"])
        commit = self.stored(direct, "implement")["commit"]
        checks = self.stored(self.child(run, "verify"), "checks")
        self.assertEqual((checks["verdict"], checks["clean"]), ("passed", True))
        self.assertEqual([r["id"] for r in checks["results"]], FixtureProject.VERIFICATION)
        self.assertEqual([r["status"] for r in checks["results"]], ["pass", "pass"])
        launches = run.launches()
        self.assertIn(run.title, launches[1]["prompt"])
        self.assertEqual(model_of(self.launch(run, "implement")), "sonnet")
        self.assertEqual(self.keys(run), ["applies", "implement", "lite-review"])
        pulls = run.pulls()
        self.assertEqual(len(pulls), 1)
        self.assertEqual(pulls[0]["state"], "MERGED")
        self.assertTrue(pulls[0]["body"].startswith("Closes #41."), pulls[0]["body"])
        merge = pulls[0]["mergeCommit"]["oid"]
        self.assertEqual(run.origin_tip("main"), merge)
        contains = subprocess.run([REAL_GIT, "-C", run.bare, "merge-base", "--is-ancestor", commit, merge],
                                  check=False)
        self.assertEqual(contains.returncode, 0)
        self.assertEqual(run.forge.issue()["state"], "closed")
        self.assertEqual(run.claims(), [])
        self.assertEqual(self.live_owner_actions(run), [])
        self.assertEqual(run.lock_refs(), {})
        self.assertFalse(run.worktree_path.exists())
        self.assertEqual(self.branches(run), "")
        self.assertIsNone(run.origin_tip(run.branch))
        self.assertEqual(run.world.git(run.fixture.root, "rev-parse", "main").strip(), run.origin_tip("main"))


class LaneTest(Scenario):
    OVER_THE_RULE = "Add greet().\n\n## Acceptance criteria\n\n" + "".join(f"- [ ] c{i}\n" for i in range(4))

    def test_a_body_over_the_rule_is_planned_and_asks_no_lane_agent(self):
        run = self.stubbed(body=self.OVER_THE_RULE, replies=REFUSED_REPLIES)

        self.stopped(run, run.deliver(), "plan-refused", "owner-decision")

        self.assertIn(("lane", "standard"), run.transitions(run.runs()[0]))
        self.assertEqual(self.keys(run)[:2], ["applies", "plan"])
        self.assertEqual(len(run.claims()), 1)
        self.assertEqual(self.branch_here(run, run.worktree_path), run.branch)

    def test_a_body_naming_a_lane_path_is_planned(self):
        run = self.stubbed(body="Fix `secrets/x.yaml`.\n\n## Acceptance criteria\n\n- [ ] c\n",
                           replies=REFUSED_REPLIES)

        self.stopped(run, run.deliver(), "plan-refused", "owner-decision")

        self.assertEqual(self.keys(run)[:2], ["applies", "plan"])

    def test_a_continued_plan_stop_reads_the_issue_again(self):
        # The behaviour, not the stop's `reenter` value: a continue re-plans from the issue as it stands now.
        run = self.stubbed(body=self.OVER_THE_RULE, replies=REFUSED_REPLIES)
        self.stopped(run, run.deliver(), "plan-refused", "owner-decision")

        self.stopped(run, run.deliver(), "plan-refused", "owner-decision")

        self.assertEqual(len(run.runs()), 1)
        events = run.events(run.runs()[0])
        self.assertEqual([e["event"] for e in events].count("run_continued"), 1)
        self.assertEqual(len([e for e in events if e["event"] == "step_entered" and e.get("step") == "plan-preflight"]), 2)

    def test_an_issue_with_a_look_marker_stops_at_look_not_on_engine_and_never_asks_the_lane(self):
        run = self.stubbed(body=LOOK_BODY)

        self.stopped(run, run.deliver(), "look-not-on-engine", "nothing")

        self.assertEqual(run.transitions(self.child(run, "setup"))[-1], ("look", "marked"))
        self.assertEqual(self.keys(run), ["applies"])

    def test_a_continued_run_reattaches_a_worktree_left_on_a_clean_detached_head_at_the_tip(self):
        run = self.stubbed(body=LOOK_BODY)
        self.stopped(run, run.deliver(), "look-not-on-engine", "nothing")
        run.world.git(run.worktree_path, "checkout", "--detach")
        self.assertEqual(self.branch_here(run, run.worktree_path), "")

        self.stopped(run, run.deliver(), "look-not-on-engine", "nothing")

        self.assertEqual(self.branch_here(run, run.worktree_path), run.branch)


class RefusalTest(Scenario):
    def nothing_started(self, run: StubbedRun) -> None:
        self.assertEqual(run.claims(), [])
        self.assertFalse(run.worktree_path.exists())
        self.assertEqual(self.branches(run), "")

    def test_a_procedure_that_fails_the_check_is_refused_before_its_first_step_with_the_validator_unimportable(self):
        run = self.stubbed()
        copy = run.tmp / "unchecked-procedures"
        shutil.copytree(PROCEDURES, copy)
        deliver = json.loads((copy / "deliver.json").read_text(encoding="utf-8"))
        next(item for item in deliver["steps"] if item["id"] == "issue")["stage"] = "testing"
        (copy / "deliver.json").write_text(json.dumps(deliver, indent=2) + "\n", encoding="utf-8")

        blocked = run.deliver(copy, validator_unimportable=True)

        self.assertEqual((blocked.returncode, blocked.stderr), (2, ""))
        self.assertEqual(json.loads(blocked.stdout), {"breaches": [], "refusals": [{
            "defect": "unknown_stage", "detail": "stage 'testing' is not one of the ten stages.",
            "procedure": "deliver", "step": "issue"}], "verdict": "refused"})
        self.assertEqual(run.runs(), [])
        self.assertEqual(run.launches(), [])
        self.assertEqual(run.claims(), [])

    def test_setup_refuses_a_closed_issue_and_makes_no_worktree(self):
        run = self.stubbed(state="closed")

        self.stopped(run, run.deliver(), "setup", "owner-decision")

        self.assertEqual(run.transitions(self.child(run, "setup"))[-1], ("preflight", "closed"))
        self.nothing_started(run)
        self.assertEqual(run.launches(), [])

    def test_setup_refuses_an_issue_with_an_open_pull_request_and_makes_no_worktree(self):
        pull = {"number": 12, "state": "OPEN", "headRefName": "someone-else", "closingIssuesReferences": []}
        run = self.stubbed(pulls=[pull])

        self.stopped(run, run.deliver(), "setup", "owner-decision")

        self.assertEqual(run.transitions(self.child(run, "setup"))[-1], ("preflight", "open-pr"))
        self.nothing_started(run)

    def test_setup_refuses_an_issue_that_no_longer_applies_comments_the_evidence_and_makes_no_worktree(self):
        evidence = "greet() already returns the greeting at origin/main."
        gone = {"verdict": "no-longer-applies", "details": "d", "evidence": evidence}
        run = self.stubbed(replies={"applies": gone})

        self.stopped(run, run.deliver(), "setup", "owner-decision")

        transitions = run.transitions(self.child(run, "setup"))
        self.assertIn(("applies", "no-longer-applies"), transitions)
        self.assertEqual(transitions[transitions.index(("applies", "no-longer-applies")) + 1],
                         ("note", "posted"))
        self.assertIn(evidence, [comment["body"] for comment in run.forge.stored()])
        self.nothing_started(run)

    def test_a_worktree_path_on_another_branch_stops_at_setup_and_takes_no_claim(self):
        run = self.stubbed()
        run.world.git(run.fixture.root, "worktree", "add", "--no-track", "-b", "other",
                      str(run.worktree_path), "origin/main")

        self.stopped(run, run.deliver(), "setup", "owner-decision")

        transitions = run.transitions(self.child(run, "setup"))
        self.assertEqual(transitions[-1], ("existing", "mismatch"))
        self.assertNotIn("acquire", [step for step, _ in transitions])
        self.assertEqual(run.claims(), [])
        self.assertEqual(run.forge.stored(), [])
        self.assertEqual(self.branch_here(run, run.worktree_path), "other")
        self.assertEqual(run.launches(), [])


class ClaimTest(Scenario):
    def test_a_claim_held_by_another_holder_stops_at_claimed(self):
        other = "other-host/41-20261101T000000Z-abcd"
        clock = "2026-11-06T10:00:00Z"
        held = {"id": 5, "created_at": clock, "updated_at": clock,
                "body": forge_markers.render("claim", {"issue": "41", "holder": other},
                                             f"Claimed by {other}.")}
        run = self.stubbed(comments=[held])

        self.stopped(run, run.deliver(), "claimed", "owner-decision")

        self.assertEqual(run.transitions(self.child(run, "setup"))[-1], ("acquire", "held_by"))
        self.assertEqual([claim.fields["holder"] for claim in run.claims()], [other])
        self.assertFalse(run.worktree_path.exists())

    def test_a_dirty_adopted_worktree_stops_at_dirty_and_keeps_the_change(self):
        run = self.stubbed()
        run.world.git(run.fixture.root, "worktree", "add", "--no-track", "-b", run.branch,
                      str(run.worktree_path), "origin/main")
        (run.worktree_path / "scratch.txt").write_text("keep\n", encoding="utf-8")

        self.stopped(run, run.deliver(), "dirty", "owner-decision")

        transitions = run.transitions(self.child(run, "setup"))
        self.assertEqual(transitions[transitions.index(("existing", "dirty")) + 1:][-1:],
                         [("worktree", "dirty")])
        self.assertTrue((run.worktree_path / "scratch.txt").exists())
        root = run.runs()[0]
        holder = f"{json.loads((root / 'run.json').read_text())['host']}/{root.name}"
        self.assertEqual([claim.fields["holder"] for claim in run.claims()], [holder])

    def test_an_incomplete_claim_stops_at_claim_and_a_continued_run_completes_it(self):
        run = self.stubbed()
        run.worktree_path.parent.mkdir(parents=True, exist_ok=True)
        run.worktree_path.write_text("in the way\n", encoding="utf-8")

        self.stopped(run, run.deliver(), "claim", "retry")

        transitions = run.transitions(self.child(run, "setup"))
        self.assertIn(("existing", "absent"), transitions)
        self.assertEqual(transitions[-1], ("worktree", "error"))
        first = run.claims()
        self.assertEqual(len(first), 1)
        run.worktree_path.unlink()

        done = run.deliver()

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        self.assertEqual(len(run.runs()), 1)
        root = run.runs()[0]
        self.assertEqual([e["event"] for e in run.events(root)].count("run_continued"), 1)
        second = run.transitions(self.child(run, "setup", last=True))
        self.assertIn(("acquire", "already_held"), second)
        self.assertTrue(("worktree", "made") in second or ("worktree", "adopted") in second, second)
        self.assertEqual(run.claims(), [])
        self.assertEqual([claim.comment_id for claim in self.released_claims(run)], [first[0].comment_id])


def flattened(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from flattened(test)
        else:
            yield test


SCENARIO_SUPPORT: tuple[str, ...] = ("tests/engine_stubbed_scenario.py", "tests/engine_planned_support.py",
                                     "tests/engine_close_out_support.py")


def stubbed_modules() -> tuple[types.ModuleType, ...]:
    """Every scenario module beside this one; the world's own tests build runs directly, so they are left out."""
    stems = sorted(path.stem for path in Path(__file__).parent.glob("test_engine_stubbed_*.py")
                   if path.stem != "test_engine_stubbed_world")
    return tuple(importlib.import_module(f"tests.{stem}") for stem in stems)


class StepCoverageTest(Scenario):
    ID = "m.T.test_a"

    def test_the_module_teardown_fails_naming_a_declared_step_no_run_visited(self):
        module = sys.modules[type(self).__module__]
        scope = {procedure for procedure, _ in module.STEPS.declared()}
        self.assertEqual(scope, {"setup"})
        coverage = StepCoverage(PROCEDURES, tuple(sorted(scope)))
        for test_id in test_ids(module):
            coverage.select(test_id)
        coverage.record(coverage.declared() - {("setup", "note")})

        with mock.patch.object(module, "STEPS", coverage), self.assertRaises(AssertionError) as raised:
            module.tearDownModule()

        self.assertIn("setup.note", str(raised.exception))

    def test_each_test_the_runner_selects_is_selected_on_the_module_coverage(self):
        self.assertIn(self.id(), STEPS.selected_ids())

    def test_every_test_class_of_the_module_is_a_scenario(self):
        for module in stubbed_modules():
            with self.subTest(module=module.__name__):
                loaded = list(flattened(unittest.TestLoader().loadTestsFromModule(module)))

                self.assertTrue(loaded)
                for test in loaded:
                    self.assertIsInstance(test, Scenario, test.id())

    def test_every_run_of_the_module_is_built_through_the_shared_helper(self):
        root = Path(__file__).resolve().parents[1]
        files = [Path(module.__file__) for module in stubbed_modules()] + [root / path for path in SCENARIO_SUPPORT]
        direct = []
        for file in files:
            tree = ast.parse(file.read_text("utf-8"))
            allowed = {id(call) for function in ast.walk(tree)
                       if isinstance(function, ast.FunctionDef) and function.name == "stubbed"
                       for call in ast.walk(function)}
            direct += [f"{file.resolve().relative_to(root)}:{call.lineno}" for call in ast.walk(tree)
                       if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                       and call.func.id == "StubbedRun" and id(call) not in allowed]

        self.assertEqual(direct, [], "build a run with self.stubbed so it adopts the shared fixture and records its steps")

    def test_a_stubbed_run_records_the_steps_it_visited_on_the_module_coverage(self):
        module = sys.modules[type(self).__module__]
        coverage = StepCoverage(PROCEDURES)

        with mock.patch.object(module, "STEPS", coverage), \
                mock.patch.object(StubbedRun, "visited_steps", return_value={("setup", "contract")}):
            self.stubbed()
            self.doCleanups()

        self.assertEqual(coverage.recorded(), {("setup", "contract")})

    def test_a_declared_step_no_run_visited_fails_the_coverage_check(self):
        coverage = StepCoverage(PROCEDURES)
        coverage.select(self.ID)
        coverage.record(coverage.declared() - {("direct", "escalated-settled")})

        with self.assertRaises(AssertionError) as raised:
            coverage.check([self.ID])

        self.assertIn("escalated-settled", str(raised.exception))

    def test_a_visited_step_no_procedure_declares_fails_the_coverage_check(self):
        coverage = StepCoverage(PROCEDURES)
        coverage.select(self.ID)
        coverage.record(coverage.declared() | {("direct", "retired-step")})

        with self.assertRaises(AssertionError) as raised:
            coverage.check([self.ID])

        self.assertIn("retired-step", str(raised.exception))

    def test_a_visited_step_of_a_procedure_the_coverage_does_not_name_is_ignored(self):
        coverage = StepCoverage(PROCEDURES, ("direct",))
        coverage.select(self.ID)
        coverage.record(coverage.declared() | {("land-attempt", "renew")})

        result = coverage.check([self.ID])

        self.assertIsNone(result)

    def test_the_module_test_ids_leave_out_a_test_not_of_the_given_base(self):
        fake = types.ModuleType("fake")
        base = type("Base", (unittest.TestCase,), {"__module__": "fake"})
        fake.T = type("T", (base,), {"__module__": "fake", "test_a": lambda self: None})
        fake.U = type("U", (unittest.TestCase,), {"__module__": "fake", "test_b": lambda self: None})

        kept = test_ids(fake, base)
        every = test_ids(fake)

        self.assertEqual(kept, {"fake.T.test_a"})
        self.assertEqual(every, {"fake.T.test_a", "fake.U.test_b"})

    def test_a_step_id_visited_in_one_procedure_does_not_cover_the_same_id_in_another(self):
        coverage = StepCoverage(PROCEDURES)
        coverage.select(self.ID)
        coverage.record(coverage.declared() - {("land", "release")})

        self.assertIn(("close-out", "release"), coverage.recorded())
        with self.assertRaises(AssertionError) as raised:
            coverage.check([self.ID])

        self.assertIn("land.release", str(raised.exception))
        self.assertNotIn("close-out.release", str(raised.exception))

    def test_a_selected_test_whose_class_setup_skipped_does_not_silence_the_coverage_check(self):
        coverage = StepCoverage(PROCEDURES)

        cannot_start = unittest.SkipTest("the class cannot start")

        def skipping(cls) -> None:
            raise cannot_start

        fake = types.ModuleType("fake")
        fake.STEPS = coverage
        fake.T = type("T", (Scenario,), {"__module__": "fake", "setUpClass": classmethod(skipping),
                                         "test_a": lambda self: None})
        home, directory = os.environ["HOME"], FIXTURES.directory
        result = self.run_fake(fake)
        with self.assertRaises(AssertionError) as raised:
            coverage.finish(fake, Scenario)

        self.assertEqual((result.testsRun, len(result.skipped)), (0, 1))
        self.assertIn("direct.escalated-settled", str(raised.exception))
        self.assertEqual((os.environ["HOME"], FIXTURES.directory), (home, directory))

    def test_a_test_the_runner_built_and_did_not_run_is_not_selected(self):
        coverage = StepCoverage(PROCEDURES)
        fake = types.ModuleType("fake")
        fake.STEPS = coverage
        fake.T = type("T", (Scenario,), {"__module__": "fake", "test_a": lambda self: None})
        with mock.patch.dict(sys.modules, {"fake": fake}):
            unittest.TestLoader().loadTestsFromModule(fake)
            test_ids(fake)

        self.assertEqual(coverage.selected_ids(), frozenset())

    def fake_module(self, coverage: StepCoverage, visits: list) -> types.ModuleType:
        fake = types.ModuleType("fake")
        fake.STEPS = coverage
        fake.A = type("A", (Scenario,), {"__module__": "fake", "test_a": lambda self: coverage.record(visits)})
        fake.B = type("B", (Scenario,), {"__module__": "fake", "test_b": lambda self: None})
        return fake

    def run_fake(self, fake: types.ModuleType, only: type | None = None) -> unittest.TestResult:
        """Load the fake module whole, then run the tests of `only` (all of them without it)."""
        with mock.patch.dict(sys.modules, {"fake": fake}):
            loaded = flattened(unittest.TestLoader().loadTestsFromModule(fake))
            suite = unittest.TestSuite(test for test in loaded if only is None or isinstance(test, only))
            return unittest.TextTestRunner(stream=io.StringIO()).run(suite)

    def test_a_class_run_from_a_module_loaded_whole_checks_no_coverage(self):
        coverage = StepCoverage(PROCEDURES)
        fake = self.fake_module(coverage, [])

        result = self.run_fake(fake, fake.B)

        self.assertEqual(result.testsRun, 1)
        self.assertIsNone(coverage.finish(fake, Scenario))

    def test_a_second_suite_of_the_module_checks_its_coverage_after_a_first_suite_did(self):
        coverage = StepCoverage(PROCEDURES)
        visits = list(coverage.declared())
        fake = self.fake_module(coverage, visits)
        self.run_fake(fake)
        self.assertIsNone(coverage.finish(fake, Scenario))
        visits.clear()

        self.run_fake(fake)
        with self.assertRaises(AssertionError) as raised:
            coverage.finish(fake, Scenario)

        self.assertIn("direct.escalated-settled", str(raised.exception))

    def test_a_full_suite_checks_its_coverage_after_a_suite_of_part_of_the_module(self):
        coverage = StepCoverage(PROCEDURES)
        fake = self.fake_module(coverage, [])
        self.run_fake(fake, fake.B)
        self.assertIsNone(coverage.finish(fake, Scenario))

        self.run_fake(fake)
        with self.assertRaises(AssertionError) as raised:
            coverage.finish(fake, Scenario)

        self.assertIn("direct.escalated-settled", str(raised.exception))

    def test_a_full_run_whose_runs_together_visit_every_declared_step_passes(self):
        coverage = StepCoverage(PROCEDURES)
        steps = sorted(coverage.declared())
        coverage.select(self.ID)
        coverage.record(steps[::2])
        coverage.record(steps[1::2])

        result = coverage.check([self.ID])

        self.assertIsNone(result)

    def test_a_run_of_part_of_the_module_checks_no_coverage(self):
        coverage = StepCoverage(PROCEDURES)
        coverage.select(self.ID)

        result = coverage.check([self.ID, "m.T.test_b"])

        self.assertIsNone(result)

    def test_a_test_skipped_by_a_decorator_does_not_silence_the_coverage_check(self):
        coverage = StepCoverage(PROCEDURES)
        fake = types.ModuleType("fake")
        fake.T = type("T", (unittest.TestCase,), {"__module__": "fake", "test_a": lambda self: None,
                                                  "test_b": unittest.skip("off")(lambda self: None)})
        fake.U = type("U", (unittest.TestCase,), {"__module__": "fake", "__unittest_skip__": True,
                                                  "test_c": lambda self: None})
        coverage.select("fake.T.test_a")

        self.assertEqual(test_ids(fake), {"fake.T.test_a"})
        with self.assertRaises(AssertionError) as raised:
            coverage.check(test_ids(fake))

        self.assertIn("escalated-settled", str(raised.exception))

    def test_a_name_filter_on_the_command_line_does_not_narrow_the_module_test_ids(self):
        fake = types.ModuleType("fake")
        fake.T = type("T", (unittest.TestCase,), {"__module__": "fake", "test_a": lambda self: None,
                                                  "test_b": lambda self: None})

        with mock.patch.object(unittest.defaultTestLoader, "testNamePatterns", ["*.test_a"]):
            ids = test_ids(fake)

        self.assertEqual(ids, {"fake.T.test_a", "fake.T.test_b"})

    def test_the_module_test_ids_name_the_tests_of_the_module(self):
        module = sys.modules[type(self).__module__]
        landing = (f"{StubbedRunTest.__module__}.StubbedRunTest."
                   "test_a_stubbed_delivery_lands_a_merged_pull_request_and_closes_the_issue")

        ids = test_ids(module)

        self.assertIn(self.id(), ids)
        self.assertIn(landing, ids)
        for test_id in ids:
            self.assertTrue(test_id.rsplit(".", 1)[-1].startswith("test_"), test_id)


if __name__ == "__main__":
    unittest.main()
