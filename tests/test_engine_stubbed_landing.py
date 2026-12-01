"""Scenario tests for the landing of the shipped `deliver` procedure: the guard on the push and the merge, the wait and
the settled landing, each run as a whole stubbed `engine deliver` on the fixture project
(`tests/engine_stubbed_world.py`). The module checks the coverage of the `land` steps it judges (`JUDGED`)."""

from __future__ import annotations

import json
import re
import shutil
import sys
import unittest
from pathlib import Path

from tests.engine_fixture import AdoptedFixtures
from tests.engine_guards import payloads
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import RED, Landing, Scenario, committing
from tests.engine_stubbed_world import GREEN, IMPLEMENTED, StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

REPO_ROOT = Path(__file__).resolve().parents[1]
TIER = "integration"  # every case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


JUDGED = ("attempt", "waited", "release")
STEPS = StepCoverage(PROCEDURES, ("land",), only=JUDGED)


class LandGuardTest(Landing):
    def test_the_real_guard_allowed_the_push_the_pull_request_and_the_merge(self):
        run = self.stubbed()

        self.finish(run, "done")

        head = self.prepared_head(run)
        commands = [line["payload"]["tool_input"]["command"] for line in payloads(run.guard_log)]
        root = run.fixture.root
        create = (f"gh pr create --repo example/fixture --draft --base main --head {run.branch} "
                  '--title "Add a greeting" --body "Closes #41. Delivered by the engine.')
        push = f"git -C {root} push origin {run.branch}"
        self.assertEqual(commands.count(push), 2, commands)  # the publish call before the review, then the landing
        merge = f"gh pr merge 1 --repo example/fixture --merge --match-head-commit {head} --delete-branch"
        self.assertEqual(commands.count(merge), 1, commands)
        # The body goes on with the size findings, or says they are unavailable in a world with no standards.
        created = [c for c in commands if c.startswith(create) and c.endswith('"')]
        self.assertEqual(len(created), 1, commands)
        outcomes = dict(self.land_transitions(run))
        for step, outcome in (("push", "ok"), ("undraft", "ready"), ("merge-pr", "ok")):
            self.assertEqual(outcomes[step], outcome, step)
        self.assertNotIn("create", outcomes)  # the draft pull request was opened before the review

    def test_a_size_finding_of_the_change_reaches_the_guarded_pull_request_command(self):
        big = {"path": "fixture/$big.py", "text": "x = 1\n" * 1600}
        run = self.stubbed(replies={"implement": {**IMPLEMENTED, "commit": big}})
        standards = run.world.home / ".agents/standards"  # the rules the enforcers read, as an installed host has them
        shutil.copytree(REPO_ROOT / "home/common/agent-skills/standards", standards)

        self.finish(run, "done")

        commands = [line["payload"]["tool_input"]["command"] for line in payloads(run.guard_log)]
        # the guard refuses a dollar sign in a quoted word, so the path is encoded and reads back exactly
        findings = "Size findings: B17 fixture/%24big.py:1600 0->1600"
        created = [c for c in commands if c.startswith("gh pr create ")
                   and re.search(f" {re.escape(findings)} Accepted head: [0-9a-f]{{40}}\"", c)]
        self.assertEqual(len(created), 1, commands)

    def test_without_declared_required_checks_the_merge_is_refused_and_nothing_merges(self):
        run = self.stubbed(required_checks=())
        before = run.origin_tip("main")

        self.finish(run, "merge", "owner-decision")

        merge = self.stored(self.attempt(run), "merge-pr")
        self.assertEqual(merge["verdict"], "refused")
        self.assertIn("protection lookup failed", merge["reason"])
        self.assertEqual(self.land_transitions(run)[-2:], [("merge-pr", "refused"), ("merge-state", "other")])
        self.assertEqual(self.release_transitions(run)[-2:], [("attempt", "merge"), ("release", "merge")])
        self.assertEqual([p["state"] for p in run.pulls()], ["OPEN"])
        self.assertEqual(run.origin_tip("main"), before)
        self.assertEqual(run.forge.issue()["state"], "open")


class UndraftTest(Landing):
    def test_a_landing_marks_an_open_draft_pull_request_ready_before_it_merges(self):
        run = self.stubbed(draft_pull=True)

        self.finish(run, "done")

        head = self.prepared_head(run)
        walk = self.land_transitions(run)
        self.assertEqual(self.stored(self.attempt(run), "undraft")["verdict"], "ready")
        self.assertLess(walk.index(("undraft", "ready")), walk.index(("merge-pr", "ok")))
        self.assertEqual(walk[walk.index(("opened", "open")) + 1], ("undraft", "ready"))
        self.assertEqual(walk[walk.index(("undraft", "ready")) + 1][0], "probe")
        landed = run.pulls()
        self.assertEqual([(p["number"], p["state"], p["isDraft"], p["headRefOid"]) for p in landed],
                         [(1, "MERGED", False, head)])


class LandWaitTest(Landing):
    def test_the_land_run_records_a_started_and_ended_wait_for_the_lock_and_the_checks(self):
        run = self.stubbed()

        self.finish(run, "done")

        events = run.events(self.attempt(run))

        def at(kind: str, **match) -> list[int]:
            return [i for i, e in enumerate(events)
                    if e["event"] == kind and all(e.get(k) == v for k, v in match.items())]

        spans = {}
        for step, wait in (("gate", "checks"), ("lock", "lock")):
            started, ended = at("wait_started", wait=wait), at("wait_ended", wait=wait)
            self.assertEqual((len(started), len(ended)), (1, 1), step)
            entered, stored = at("step_entered", step=step)[0], at("result_stored", step=step)[0]
            self.assertTrue(entered < started[0] < ended[0] < stored, step)
            spans[step] = (started[0], ended[0])
        self.assertLess(spans["gate"][1], spans["lock"][0])


class SettledTest(Landing):
    def earlier_merge(self, run: StubbedRun) -> tuple[str, str]:
        """A merge commit and its side head in the origin's object store, on no ref."""
        git, bare = run.world.git, run.bare
        tree = git(bare, "rev-parse", "main^{tree}").strip()
        main = git(bare, "rev-parse", "main").strip()
        side = git(bare, "commit-tree", tree, "-p", main, "-m", "earlier work").strip()
        return git(bare, "commit-tree", tree, "-p", main, "-p", side, "-m", "earlier merge").strip(), side

    def test_an_earlier_merged_pull_request_at_another_head_does_not_settle_the_landing(self):
        run = self.stubbed()
        merge, side = self.earlier_merge(run)
        state = json.loads(run.pulls_state.read_text(encoding="utf-8"))
        state["pulls"].append({"number": 1, "state": "MERGED", "baseRefName": "main",
                               "headRefName": run.branch, "headRefOid": side,
                               "mergeCommit": {"oid": merge}, "title": "earlier",
                               "body": "Refs #41.", "url": "https://github.com/example/fixture/pull/1"})
        state["next"] = 2
        run.pulls_state.write_text(json.dumps(state), encoding="utf-8")

        self.finish(run, "done")

        walk = self.land_transitions(run)
        self.assertIn(("settled", "unmerged"), walk)
        self.assertIn(("merge-pr", "ok"), walk)
        self.assertEqual([pull["number"] for pull in run.pulls()], [1, 2])
        landed = run.pulls()[1]
        self.assertEqual((landed["state"], landed["headRefOid"]), ("MERGED", self.prepared_head(run)))
        self.assertNotEqual(self.prepared_head(run), side)


class CutCiFixTest(Landing):
    PASS = {"verdict": "pass", "findings": []}

    def test_a_ci_fix_that_commits_and_is_cut_goes_on_to_review_and_the_pull_request_checks(self):
        cut = {**committing("fixture/fix.py", "FIXED = 1\n", tests=[]), "result": "max-turns"}
        run = self.stubbed(rollups=[RED, GREEN], replies={"ci-fix": cut, "ci-review": self.PASS})

        self.finish(run, "done")

        walk = self.land_transitions(run)
        at = walk.index(("ci-fix", "out-of-bounds"))
        self.assertEqual(walk[at + 1], ("ci-fixed", "committed"))
        self.assertIn(("ci-review", "pass"), walk[at:])
        self.assertEqual(walk.count(("gate", "red")), 1)
        self.assertEqual(walk[walk.index(("ci-review", "pass")):].count(("gate", "green")), 1)
        fixed = self.stored(self.attempt(run), "ci-fixed")
        self.assertEqual(fixed["start_head"], self.prepared_head(run))
        self.assertIn("cut by its wall bound", fixed["notes"])
        self.assertEqual(run.pulls()[0]["headRefOid"], fixed["commit"])
        self.assertEqual(run.pulls()[0]["state"], "MERGED")

    def test_a_ci_fix_that_replies_done_with_a_commit_and_no_tests_still_stops_checks_fix(self):
        run = self.stubbed(rollups=[RED, GREEN], replies={
            "ci-fix": committing("fixture/fix.py", "FIXED = 1\n", tests=[]), "ci-review": self.PASS})

        self.finish(run, "checks-fix", "owner-decision")

        self.assertIn(("ci-fixed", "untested"), self.land_transitions(run))
        self.assertNotIn("ci-review", self.entered(run))


if __name__ == "__main__":
    unittest.main()
