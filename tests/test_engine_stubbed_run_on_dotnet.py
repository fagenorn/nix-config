"""Tests of the setup of the shipped `deliver` procedure on the fixture project: the delivery that lands a merged pull
request, the lane, each refusal and the claim.

The one whole delivery here is reference row 1 of the test pass, the small route: a stubbed `engine deliver` run as a
child process against a built fixture project, a fake tracker and a stubbed launcher (`tests/engine_stubbed_world.py`),
which reads what the run left. Every refusal, claim and lane branch is the step that decides it, replayed in this
process: `engine_core.replay` walks the shipped `setup` and `deliver` procedures over prepared `entered` and `outcome`
events (`tests/engine_route_walk.py`), the core grading the review and the lane with the real `GRADERS` itself, and a
procedure refused by the check is `engine_shell._validate`'s answer. The gates of the preflight, the worktree check, the
note and the claim are `tests/test_issue_setup.py`'s and `dotnet/Claims.Tests`'s. The module judges the coverage of
`setup`; the rest of the delivery is the scenario modules' `tests/test_engine_stubbed_*.py`.
"""

from __future__ import annotations

import importlib
import inspect
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_core, engine_shell
from agent_tools.delivery.engine_commands import PLATFORM_MODULES, CommandTable
from agent_tools.delivery.engine_core import Stop
from agent_tools.delivery.engine_graders import GRADERS
from tests.engine_fixture import AdoptedFixtures, FixtureProject
from tests.engine_plan_fixtures import PLAN_FINDINGS
from tests.engine_planned_support import PlannedWalk, asked, planning_setup, revised
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import PREFLIGHT, Replayed, preflighted, reported
from tests.engine_step_coverage import StepCoverage, test_ids
from tests.engine_guards import payloads
from tests.engine_stubbed_scenario import (FINDING, Landing, Scenario, committing, direct_stubbed_runs, lite_findings,
                                           model_of)
from tests.engine_stubbed_world import StubbedRun
from tests.guard_policy_world import REAL_GIT, install_platform_manifest_in_environ
from tests.test_engine_check import SHIPPED_INPUTS, load

TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], (Scenario, Replayed))


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], (Scenario, Replayed))


STEPS = StepCoverage(PROCEDURES, ("setup",))
GONE = {"reply": {"status": "no-longer-applies", "start_head": "", "commit": "", "notes": "", "acceptance": [],
                  "sensitive": False, "ineligible": False, "tests": [],
                  "obsolete_facts": "fixture/greet.py already returns the greeting."}}
SETUP_WALK = [("contract", "ok"), ("review", "clear"), ("preflight", "clear"), ("existing", "absent"),
              ("acquire", "acquired"), ("worktree", "made"), ("look", "unmarked")]


class StubbedRunTest(Landing):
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
                                                 ("direct-lane", "done"), ("stack-sync-verify", "free"), ("verification", "done"),
                                                 ("look-gate", "unmarked"), ("land-gate", "free"), ("landing", "done"),
                                                 ("closing", "done")])
        direct =self.child(run, "direct")
        transitions = run.transitions(direct)
        for edge in (("implement", "done"), ("implemented", "lite"), ("lite-group", "pass"),
                     ("lite-tally", "clean")):
            self.assertIn(edge, transitions)
        renewed = [e for e in run.events(direct) if e["event"] == "keep_alive_ran" and e["step"] == "implement"]
        self.assertEqual([e["verdict"] for e in renewed], ["renewed"])
        commit = self.stored(direct, "implement")["commit"]
        checks = self.stored(self.child(run, "verify"), "early")  # the checks that ran beside the review still speak
        self.assertEqual((checks["verdict"], checks["reading"], checks["clean"]), ("current", "passed", True))
        self.assertEqual([r["id"] for r in checks["results"]], FixtureProject.VERIFICATION)
        self.assertEqual([r["status"] for r in checks["results"]], ["pass", "pass"])
        launches = run.launches()
        self.assertIn(run.title, launches[0]["prompt"])
        self.assertEqual(model_of(self.launch(run, "implement")), "sonnet")
        self.assertEqual(self.keys(run), ["implement", "lite-review"])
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
        # The real guard judged the three lifecycle commands, and the merge is pinned to the prepared head.
        head = self.prepared_head(run)
        commands = [line["payload"]["tool_input"]["command"] for line in payloads(run.guard_log)]
        push = f"git -C {run.fixture.root} push origin {run.branch}"
        self.assertEqual(commands.count(push), 2, commands)  # the publish call before the review, then the landing
        create = (f"gh pr create --repo example/fixture --draft --base main --head {run.branch} "
                  f'--title "{run.title}" --body "Closes #41. ')
        self.assertEqual(len([c for c in commands if c.startswith(create) and c.endswith('"')]), 1, commands)
        merge = f"gh pr merge 1 --repo example/fixture --merge --match-head-commit {head} --delete-branch"
        self.assertEqual(commands.count(merge), 1, commands)
        outcomes = dict(self.land_transitions(run))
        for step, outcome in (("push", "ok"), ("undraft", "ready"), ("merge-pr", "ok")):
            self.assertEqual(outcomes[step], outcome, step)
        self.assertNotIn("create", outcomes)  # the draft pull request was opened before the review


    def test_a_no_longer_applies_answer_after_the_run_published_its_draft_is_refused_and_posts_no_note(self):
        run = self.stubbed(replies={
            "lite-review": lite_findings(),
            "lite-fix": committing("fixture/second.py", "SECOND = 2\n"),
            "lite-rereview": {"verdict": "findings", "findings": [dict(FINDING, restates="lite-review:1")]}})
        self.finish(run, "direct-review", "owner-decision")  # lite-publish opened the draft before the review
        (draft,) = run.pulls()
        self.assertEqual(draft["state"], "OPEN")
        run.answer("implement", GONE)
        run.answer("answer-apply", committing("fixture/third.py", "THIRD = 3\n"))
        answer = run.tmp / "answer.txt"
        answer.write_text("Decline lite-review:1.", encoding="utf-8")

        done = run.deliver(answer=answer)

        self.stopped(run, done, "task", "owner-decision")
        direct = self.child(run, "direct", last=True)  # the continued run's own direct run
        graded = [e["outcome"] for e in run.events(direct) if e["event"] == "outcome_graded" and e["step"] == "implement"]
        self.assertEqual(graded, ["no-reply"])
        problems = [json.loads(path.read_text("utf-8"))["problem"]
                    for path in sorted((direct / "sessions").glob("implement.1*.json"))]
        self.assertEqual(problems, ["reply.status 'no-longer-applies' is refused: preflight.published is set"] * 2)
        self.assertNotIn("gone-note", {e.get("step") for e in run.events(direct)})
        self.assertEqual([c for c in run.forge.stored() if GONE["reply"]["obsolete_facts"] in c["body"]], [])
        self.assertEqual([(p["number"], p["state"]) for p in run.pulls()], [(draft["number"], "OPEN")])

    def test_a_stubbed_delivery_started_inside_a_split_part_stores_its_verified_pass_and_lands(self):
        # the variables a split part (`suite_runner`) sets for its member; `verified_tree` stores no pass while
        # `SUITE_RUNNER_PART` is set, so a delivery that inherited them stopped at `land` (issue 2567)
        part = {"SUITE_RUNNER_PART": "1/2", "SUITE_RUNNER_PART_DIR": "/part-dir",
                "SUITE_RUNNER_PART_MEMBER": "/part-member.py"}
        with mock.patch.dict(os.environ, part):
            run = self.stubbed()
            done = run.deliver()

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        self.assertEqual([pull["state"] for pull in run.pulls()], ["MERGED"])

    def test_a_stubbed_delivery_started_with_the_selection_variables_removes_them_and_names_each(self):
        # `verified_tree` stores no verified pass while one of `SELECTION_ENVIRONMENT` is set, so a delivery started
        # from a shell that has one stopped at `land` and said nothing (issue 2564)
        run = self.stubbed()
        selection = ("SUITE_RUNNER_SHARD", "SUITE_RUNNER_PART", "SUITE_RUNNER_MEMBER_ENV", "PYTEST_ADDOPTS")
        run.env.update({name: "1/2" for name in selection})

        done = run.deliver()

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        self.assertEqual([pull["state"] for pull in run.pulls()], ["MERGED"])
        self.assertEqual([line for line in done.stderr.splitlines() if "removed" in line],
                         [f"engine: removed {name} from the delivery's environment: its verification is never narrowed"
                          for name in selection])


class ProcessRefusalTest(Scenario):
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


SETUP_INPUTS = {"holder": "h/41-20261130T000000Z-abcd", "issue": 41, "repo": "o/r", "repo_root": "/r"}
SETUP_CLEAR = {"issue_text": "t", "branch": "issue-41-add-a-greeting", "worktree_path": "/w",
               "integration_branch": "main", "base": "origin/main"}
OTHER_HOLDER = "other-host/41-20261101T000000Z-abcd"


def checked(*steps: tuple) -> list[dict]:
    """The events of a setup from its contract through the preflight, then the `(step, outcome[, result])` of `steps`."""
    return (reported("contract", "ok", {"capabilities": {}}) + reported("preflight", "clear", SETUP_CLEAR)
            + [event for step in steps for event in reported(*step)])


class SetupWalk(Replayed):
    """The shipped `setup` procedure replayed in this process over prepared outcomes: the core grades the review
    itself, and the action it takes next, with the transitions it took, is what a case reads."""

    def setup(self, *events: list[dict]) -> engine_core.Replay:
        return self.replay("setup", SETUP_INPUTS, *events)

    def walked(self, replay: engine_core.Replay) -> list[str]:
        return [taken.step for taken in replay.transitions]


class RefusalTest(SetupWalk):
    def test_a_procedure_that_fails_the_check_is_refused_by_the_shell_validation_before_any_run_is_made(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "unchecked-procedures"
            shutil.copytree(PROCEDURES, copy)
            deliver = json.loads((copy / "deliver.json").read_text(encoding="utf-8"))
            next(item for item in deliver["steps"] if item["id"] == "issue")["stage"] = "testing"
            (copy / "deliver.json").write_text(json.dumps(deliver, indent=2) + "\n", encoding="utf-8")

            with self.assertRaises(engine_shell.ProcedureRefused) as raised:
                engine_shell._validate(copy, CommandTable(PLATFORM_MODULES, {}, "unused"), caps=True, entry="deliver")

        self.assertEqual(raised.exception.document, {"breaches": [], "refusals": [{
            "defect": "unknown_stage", "detail": "stage 'testing' is not one of the ten stages.",
            "procedure": "deliver", "step": "issue"}], "verdict": "refused"})

    def test_setup_refuses_a_closed_issue_or_one_with_an_open_pull_request_and_makes_no_worktree(self):
        for verdict in ("closed", "open-pr"):
            with self.subTest(verdict=verdict):
                replay = self.setup(reported("contract", "ok", {"capabilities": {}}),
                                    reported("preflight", verdict, {"verdict": verdict}))

                self.assertEqual(replay.action, Stop("setup", "owner-decision", "contract"))
                self.assertEqual(self.walked(replay)[-1], "preflight")
                self.assertFalse({"existing", "acquire", "worktree"} & set(self.walked(replay)))

    def test_setup_ends_a_change_already_merged_at_merged_already_asking_no_one_and_makes_no_worktree(self):
        replay = self.setup(reported("contract", "ok", {"capabilities": {}}),
                            reported("preflight", "duplicate", {"verdict": "duplicate", "pr": 7}))

        self.assertEqual(replay.action, Stop("merged-already", "nothing", "contract"))
        self.assertFalse({"existing", "acquire", "worktree"} & set(self.walked(replay)))

    def test_the_direct_implementer_answering_no_longer_applies_comments_the_facts_and_stops_the_run_for_the_owner(self):
        facts = "greet() already returns the greeting."
        gone = {"status": "no-longer-applies", "obsolete_facts": facts}
        events = preflighted(PREFLIGHT) + reported("implement", "no-longer-applies", gone) + reported("gone-note", "posted")

        replay = engine_core.replay(load(PROCEDURES, "direct"), {**SHIPPED_INPUTS, "rounds": [], "answers": []}, events)

        self.assertEqual(self.edges(replay)[-2:], [("implement", "no-longer-applies"), ("gone-note", "posted")])
        self.assertEqual(replay.action, Stop("gone", "owner-decision", "implement"))
        self.assertFalse({"prove", "implemented", "lite-group", "lite-publish", "lite-checks"} & set(self.walked(replay)))

    def test_a_worktree_path_on_another_branch_stops_at_setup_and_takes_no_claim(self):
        replay = self.setup(checked(("existing", "mismatch")))

        self.assertEqual(self.edges(replay)[-1], ("existing", "mismatch"))
        self.assertEqual(replay.action, Stop("setup", "owner-decision", "contract"))
        self.assertNotIn("acquire", self.walked(replay))

    def edges(self, replay: engine_core.Replay) -> list[tuple[str, str]]:
        return [(taken.step, taken.outcome) for taken in replay.transitions]


class ClaimTest(SetupWalk):
    def test_a_claim_held_by_another_holder_stops_at_claimed(self):
        replay = self.setup(checked(("existing", "absent"), ("acquire", "held_by")))

        self.assertEqual(replay.action, Stop("claimed", "owner-decision", "contract"))
        self.assertEqual(self.walked(replay)[-1], "acquire")
        self.assertNotIn("worktree", self.walked(replay))

    def test_a_dirty_adopted_worktree_stops_at_dirty_after_the_claim_was_taken(self):
        replay = self.setup(checked(("existing", "dirty"), ("acquire", "acquired"),
                                    ("worktree", "dirty")))

        self.assertEqual(replay.action, Stop("dirty", "owner-decision", "worktree"))
        self.assertIn(("existing", "dirty"), [(t.step, t.outcome) for t in replay.transitions])
        self.assertLess(self.walked(replay).index("acquire"), self.walked(replay).index("worktree"))

    def test_an_incomplete_claim_stops_at_claim_and_a_continued_run_completes_it(self):
        taken = checked(("existing", "absent"), ("acquire", "acquired"), ("worktree", "error"))
        stopped = self.setup(taken)

        again = self.setup(taken, [{"type": "continued", "step": stopped.action.reenter, "visit": 1}])
        done = self.setup(taken, [{"type": "continued", "step": stopped.action.reenter, "visit": 1}],
                          reported("acquire", "already_held"), reported("worktree", "made"),
                          reported("look", "unmarked"))

        self.assertEqual(stopped.action, Stop("claim", "retry", "acquire"))
        self.assertEqual((again.action.step, again.action.visit), ("acquire", 2))
        self.assertEqual([t.outcome for t in stopped.transitions if t.step == "acquire"], ["acquired"])
        self.assertEqual([t.outcome for t in done.transitions if t.step == "acquire"], ["already_held"])
        self.assertEqual(done.action, engine_core.Done())


class LaneTest(PlannedWalk):
    OVER_THE_RULE = "Add greet().\n\n## Acceptance criteria\n\n" + "".join(f"- [ ] c{i}\n" for i in range(4))

    def test_a_body_over_the_rule_is_planned_and_asks_no_lane_agent(self):
        lane_paths = {"secrets": ["secrets/"]}
        lane = {item["id"]: item for item in load(PROCEDURES, "deliver")["steps"]}["lane"]

        replay = self.deliver(planning_setup(body=self.OVER_THE_RULE, lane_paths=lane_paths))

        self.assertEqual((lane["kind"], lane["grader"]), ("decide", "lane-rule"))
        self.assertEqual(GRADERS["lane-rule"].grade({"issue.body": self.OVER_THE_RULE, "issue.marked": False,
                                                     "issue.lane_paths": lane_paths}), "standard")
        self.assertIn(("lane", "standard"), self.edges(replay))
        self.assertEqual((replay.action.step, replay.action.role), ("plan", "planner"))

    def test_a_continued_plan_refused_stop_revises_from_the_open_findings_and_plans_no_more(self):
        # The behaviour, not the stop's `reenter` value: a continue goes to the revise step with the last findings.
        walked = (asked(PLAN_FINDINGS), revised(PLAN_FINDINGS))
        stopped = self.deliver(*walked)

        again = self.deliver(*walked, [{"type": "continued", "step": stopped.action.reenter, "visit": 1}])

        self.assertEqual(stopped.action, Stop("plan-refused", "owner-decision", "open-findings"))
        self.assertEqual((again.action.step, again.action.visit), ("open-findings", 2))
        edges = self.edges(again)
        self.assertEqual((edges.count(("plan-preflight", "clear")), edges.count(("plan", "planned"))), (1, 1))


def flattened(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from flattened(test)
        else:
            yield test


SCENARIO_SUPPORT: tuple[str, ...] = ("tests/engine_stubbed_scenario.py", "tests/engine_planned_support.py",
                                     "tests/engine_close_out_support.py")


NOT_SCENARIO_MODULES: frozenset[str] = frozenset({
    "test_engine_stubbed_world",  # the world's own tests build runs directly
    "test_engine_stubbed_landing_stops_on_dotnet",  # replays the landing stops in process: no stubbed run, no Scenario
    "test_engine_stubbed_landing_on_dotnet",  # its in-process classes build no stubbed run; the slices to come drop the rest
})


def stubbed_modules() -> tuple[types.ModuleType, ...]:
    """Every scenario module beside this one; the modules of `NOT_SCENARIO_MODULES` build no stubbed run, so they are
    left out."""
    stems = sorted(path.stem for path in Path(__file__).parent.glob("test_engine_stubbed_*.py")
                   if path.stem not in NOT_SCENARIO_MODULES)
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
        coverage.record(coverage.declared() - {("setup", "look")})

        with mock.patch.object(module, "STEPS", coverage), self.assertRaises(AssertionError) as raised:
            module.tearDownModule()

        self.assertIn("setup.look", str(raised.exception))

    def test_each_test_the_runner_selects_is_selected_on_the_module_coverage(self):
        self.assertIn(self.id(), STEPS.selected_ids())

    def test_a_module_with_a_whole_delivery_and_replayed_cases_judges_its_coverage_over_both(self):
        for name in ("test_engine_default_entry_on_dotnet", "test_engine_stubbed_planned_on_dotnet", "test_engine_stubbed_run_on_dotnet"):
            module = importlib.import_module(f"tests.{name}")
            with self.subTest(module=name):
                self.assertTrue(test_ids(module, Scenario))
                self.assertTrue(test_ids(module, Replayed))
                self.assertIn("(Scenario, Replayed)", inspect.getsource(module.tearDownModule))
                self.assertIn("(Scenario, Replayed)", inspect.getsource(module.part_finished))

    def test_every_test_class_of_the_module_is_a_scenario_or_a_replayed_case(self):
        for module in stubbed_modules():
            with self.subTest(module=module.__name__):
                loaded = list(flattened(unittest.TestLoader().loadTestsFromModule(module)))

                self.assertTrue(loaded)
                for test in loaded:
                    self.assertIsInstance(test, (Scenario, Replayed), test.id())

    def test_every_run_of_the_module_is_built_through_the_shared_helper(self):
        root = Path(__file__).resolve().parents[1]
        files = [Path(module.__file__) for module in stubbed_modules()] + [root / path for path in SCENARIO_SUPPORT]
        direct = []
        for file in files:
            relative = file.resolve().relative_to(root).as_posix()
            direct += [f"{relative}:{line}" for line in direct_stubbed_runs(file.read_text("utf-8"), relative)]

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

    def test_a_tuple_base_names_the_scenario_and_the_replayed_tests_of_the_module(self):
        fake = types.ModuleType("fake")
        fake.S = type("S", (Scenario,), {"__module__": "fake", "test_s": lambda self: None})
        fake.R = type("R", (Replayed,), {"__module__": "fake", "test_r": lambda self: None})
        fake.U = type("U", (unittest.TestCase,), {"__module__": "fake", "test_u": lambda self: None})

        self.assertEqual(test_ids(fake, Scenario), {"fake.S.test_s"})
        self.assertEqual(test_ids(fake, (Scenario, Replayed)), {"fake.S.test_s", "fake.R.test_r"})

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
