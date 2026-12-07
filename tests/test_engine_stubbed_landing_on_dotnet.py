"""The landing of the shipped `deliver` procedure, one branch per case and none a whole stubbed `engine deliver`: the
refused merge, the size finding, the undraft, the wait, the settled landing and the cut or untested ci-fix. The shipped
`land-attempt` and `land` procedures are replayed in process over a ledger and a fake forge, and each `landing` or
`closing` step runs as its procedure names it. The module checks the coverage of the `land` steps it judges
(`JUDGED`)."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from agent_tools.delivery import closing, engine_commands, engine_core, engine_shell, landing
from agent_tools.delivery.engine_commands import PLATFORM_MODULES, CommandTable
from agent_tools.delivery.engine_core import Stop
from agent_tools.system import forge_api
from agent_tools.verification import verified_tree
from tests.engine_fixture import AdoptedFixtures
from tests.engine_land_replay import (BASE, H1, H2, H3, PASS, PR, RED as GATE_RED, UNDRAFTED, LandReplay, document,
                                      lock_held, merged, published, pushed, read, republished)
from tests.engine_look_support import WORKTREE, edges_of, ended, step_argv
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.land_ledger_support import LedgerMaker
from tests.test_engine_deliver_on_dotnet import EngineProject, step
from tests.test_landing import SLUG, LandingWorld

TIER = "integration"  # cases build git worktrees and a repository of their own (EngineProject, LandingWorld)

FIXTURES = AdoptedFixtures()


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


JUDGED = ("attempt", "waited", "release")
STEPS = StepCoverage(PROCEDURES, ("land",), only=JUDGED)


class Replayed(LandReplay):
    """The in-process cases of the module: the shipped procedures replayed, and the `land` steps each reaches recorded
    for the module's coverage."""

    steps = STEPS

    def landed(self, *steps: tuple) -> engine_core.Replay:
        result = super().landed(*steps)
        reached = {step for step, _ in edges_of(result)}
        self.addCleanup(lambda: self.steps.record({("land", step) for step in reached}))
        return result


class SizeFindingTest(LedgerMaker, unittest.TestCase):
    def test_a_size_finding_of_the_change_ends_the_body_and_is_one_word_of_the_create_command(self):
        land = LandingWorld(self, fixtures=FIXTURES)  # the repository's standards are installed under its home
        worktree = land.worktree()
        (worktree / "fixture/$big.py").write_text("x = 1\n" * 1600, encoding="utf-8")
        land.world.git(worktree, "add", "fixture/$big.py")
        land.world.git(worktree, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                       "commit", "--quiet", "-m", "grow")
        with mock.patch.dict(os.environ, land.env):
            status, verified = verified_tree.run(worktree)
        self.assertEqual((status, verified["verdict"]), (0, "passed"), verified)

        self.use_home(Path(land.env["HOME"]))  # `prepare` reads the delivery's record: the holder names a run of it
        root, *_ = self.delivery()

        code, ready = land.prepare(f"host-a/{root.name}")

        self.assertEqual((code, ready["verdict"]), (0, "ready"), ready)
        # the guard refuses a dollar sign in a quoted word, so the path is encoded and reads back exactly
        self.assertTrue(ready["body"].endswith(
            f"Size findings: B17 fixture/%24big.py:1600 0->1600 Accepted head: {ready['head']}"), ready["body"])
        args = (("run.repo", SLUG), ("prepare.integration_branch", ready["integration_branch"]),
                ("prepare.branch", ready["branch"]), ("prepare.title", ready["title"]), ("prepare.body", ready["body"]))
        for name in ("pr-create-draft", "pr-create"):
            with self.subTest(name):
                argv = CommandTable(PLATFORM_MODULES, {}, "/root").invocation(name, None, args).argv
                words = shlex.split(engine_commands.command_text(argv))
                self.assertEqual(words, list(argv))
                self.assertEqual(words[words.index("--body") + 1], ready["body"])  # the body is one word


class MergeRefusedTest(Replayed):
    def test_a_refused_merge_reads_merge_state_other_and_stops_at_merge_for_the_owner(self):
        refused = {"verdict": "refused", "reason": "protection lookup failed"}
        before = [*published(), *read(), lock_held(), ("fresh", "clean"), ("head", "pushed"), ("recheck", "held"),
                  ("merge-pr", "refused", refused)]
        holder = self.ledger(before)
        forge = self.forge(H1)
        forge.respond_json("gh", ["pr", "view", str(PR), "--repo", SLUG, "--json", "mergeStateStatus"],
                           {"mergeStateStatus": "CLEAN"})  # the pull request is open, and clean
        merge_state = self.command("land-attempt", "merge-state", holder)
        self.assertEqual(merge_state, {"verdict": "other", "state": "CLEAN"})

        result = self.attempt(*before, ("merge-state", "other", merge_state))

        self.assertEqual(result.action, Stop("merge", "owner-decision", "renew"))
        self.assertEqual(edges_of(result)[-3:], [("recheck", "held"), ("merge-pr", "refused"), ("merge-state", "other")])
        self.assertNotIn("merged", {step for step, _ in edges_of(result)})  # no merge step follows the refusal
        released = self.released(holder, "merge")
        self.assertEqual(released["verdict"], "merge")
        stopped = self.landed(("attempt", "merge", {"items": [{"end": "merge"}]}), ("release", "merge", released))
        self.assertEqual(stopped.action, Stop("merge", "owner-decision", "attempt"))
        self.assertEqual(edges_of(stopped), [("attempt", "merge"), ("release", "merge")])
        self.assertEqual(forge.refs(), {})  # the lock the landing took is free again


class UndraftTest(Replayed):
    def test_landing_ready_marks_an_open_draft_ready_at_the_same_head(self):
        forge = self.forge(None)
        pull = {"number": PR, "state": "OPEN", "isDraft": True, "headRefOid": H1}
        view = ["pr", "view", str(PR), "--repo", SLUG, "--json"]

        def serve() -> None:  # the pull request as the forge holds it now
            forge.respond_json("gh", [*view, "state,isDraft"], {k: pull[k] for k in ("state", "isDraft")})
            forge.respond_json("gh", [*view, "headRefOid"], {"headRefOid": pull["headRefOid"]})

        def marks_ready(command, **kwargs):
            done = answers(command, **kwargs)
            if command[1:3] == ["pr", "ready"] and not done.returncode:
                pull["isDraft"] = False
                serve()
            return done

        answers = forge_api.subprocess.run
        self.enterContext(mock.patch.object(forge_api.subprocess, "run", side_effect=marks_ready))
        forge.respond("gh", ["pr", "ready", str(PR), "--repo", SLUG])
        serve()

        ready = self.command("land-attempt", "undraft", "host-a/delivery")

        self.assertEqual(ready, {"verdict": "ready"})
        self.assertEqual([argv[:3] for argv in forge.argvs("gh") if argv[:2] == ["pr", "ready"]],
                         [["pr", "ready", str(PR)]])
        self.assertEqual((pull["isDraft"], pull["headRefOid"]), (False, H1))
        again = self.command("land-attempt", "undraft", "host-a/delivery")  # the forge now holds it as not a draft
        self.assertEqual(again, {"verdict": "already"})
        self.assertEqual(len([argv for argv in forge.argvs("gh") if argv[:2] == ["pr", "ready"]]), 1)

    def test_a_landing_marks_the_draft_ready_before_it_probes_and_merges(self):
        opened = [*published()[:-1], ("undraft", "ready")]

        result = self.attempt(*opened, *read(), *merged())

        walk = edges_of(result)
        self.assertEqual(walk[walk.index(("opened", "open")) + 1], ("undraft", "ready"))
        self.assertEqual(walk[walk.index(("undraft", "ready")) + 1][0], "probe")
        self.assertLess(walk.index(("undraft", "ready")), walk.index(("merge-pr", "ok")))

    def test_a_land_that_waited_after_its_attempt_records_the_waited_step(self):
        result = self.landed(("attempt", "done", ended("done")), ("waited", "none"), ("release", "done"))

        self.assertEqual([step for step, _ in edges_of(result)], ["attempt", "waited", "release"])


class LandWaitTest(unittest.TestCase):
    def test_each_waiting_command_step_brackets_its_process_with_a_started_and_ended_wait(self):
        project = EngineProject(self)
        procedures = project.procedures([
            {**step("gate", "standin-record", "lock"), "wait": "checks"},
            {**step("lock", "standin-record", "done"), "wait": "lock"}])

        with project.inside():
            engine_shell.deliver(1512, procedures)

        (run,) = project.runs()
        events = project.events(run)

        def at(kind: str, **match) -> list[int]:
            return [i for i, e in enumerate(events)
                    if e["event"] == kind and all(e.get(k) == v for k, v in match.items())]

        spans = {}
        for name, wait in (("gate", "checks"), ("lock", "lock")):
            started, ended = at("wait_started", wait=wait), at("wait_ended", wait=wait)
            self.assertEqual((len(started), len(ended)), (1, 1), name)
            entered, stored = at("step_entered", step=name)[0], at("result_stored", step=name)[0]
            self.assertTrue(entered < started[0] < ended[0] < stored, name)
            spans[name] = (started[0], ended[0])
        self.assertLess(spans["gate"][1], spans["lock"][0])

    def test_the_shipped_land_attempt_declares_the_checks_wait_on_gate_and_the_lock_wait_on_lock(self):
        steps = {s["id"]: s for s in json.loads((PROCEDURES / "land-attempt.json").read_text("utf-8"))["steps"]}

        self.assertEqual((steps["gate"]["wait"], steps["lock"]["wait"]), ("checks", "lock"))
        # A green gate reads `main` before the lock (issue 1999, ADR-delivery-033); that reading declares no wait.
        self.assertEqual((steps["gate"]["on"]["green"], steps["main"]["on"]["green"]), ("main", "lock"))
        self.assertNotIn("wait", steps["main"])


class SettledTest(Replayed):
    BRANCH = "issue-41-add-a-greeting"

    def settled(self) -> dict:
        """`closing read` as the shipped `settled` step names it, with the head H1 prepared."""
        self.enterContext(mock.patch.object(landing, "placement", return_value={
            "branch": self.BRANCH, "worktree_path": "/w", "integration_branch": "main", "slug": SLUG}))
        values = {**BASE, "prepare.head": H1}
        argv = step_argv(document("land-attempt"), "settled", values)
        out = StringIO()
        with redirect_stdout(out):
            status = closing.main(argv)
        self.assertEqual(status, 0, out.getvalue())
        return json.loads(out.getvalue())

    def test_an_earlier_merged_pull_request_at_another_head_answers_unmerged(self):
        forge = self.forge(None)
        earlier = {"number": 3, "mergeCommit": {"oid": H3}, "headRefOid": H2}  # merged, at a head that is not H1
        forge.respond_json("gh", ["pr", "list", "--repo", SLUG, "--head", self.BRANCH, "--state", "merged",
                                  "--json", closing.MERGED_FIELDS], [earlier])

        answer = self.settled()

        self.assertEqual(answer, {"verdict": "unmerged"})
        steps = [("renew", "renewed"), ("prepare", "ready", {**WORKTREE, "head": H1}), ("settled", "unmerged", answer),
                 *pushed(H1), ("find-pull", "open", {"pr": PR}), ("refresh", "unchanged"),
                 ("opened", "open", {"pr": PR}), UNDRAFTED, *read(), *merged()[:-2]]
        walk = edges_of(self.attempt(*steps, ("merge-pr", "ok"), ("merged", "merged")))
        self.assert_in_order(walk, ("settled", "unmerged"), ("expect", "clean"), ("merge-pr", "ok"))
        merging = self.attempt(*steps).action  # the step the walk stands at before it merges
        self.assertEqual(merging.step, "merge-pr")
        argv = CommandTable(PLATFORM_MODULES, {}, "/root").invocation(merging.command, None, merging.args).argv
        self.assertEqual(argv[argv.index("--match-head-commit") + 1], H1)
        self.assertNotIn(H2, argv)


class CutCiFixTest(Replayed):
    def test_a_cut_ci_fix_that_committed_answers_committed_with_the_new_head(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        worktree = tmp / "worktree"

        def git(*args: str) -> str:
            identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false")
            return subprocess.run(["git", "-C", str(worktree), *identity, *args], check=True, text=True,
                                  capture_output=True).stdout.strip()

        subprocess.run(["git", "init", "--quiet", str(worktree)], check=True)
        (worktree / "base.txt").write_text("base\n", encoding="utf-8")
        git("add", "base.txt")
        git("commit", "--quiet", "-m", "base")
        head = git("rev-parse", "HEAD")  # the prepared head
        (worktree / "fix.py").write_text("FIXED = 1\n", encoding="utf-8")
        git("add", "fix.py")
        git("commit", "--quiet", "-m", "fix")  # the one commit the cut session left, the tree clean
        commit = git("rev-parse", "HEAD")
        red = ("red", "fix", {"verdict": "fix", "failing": ["Fixture Checks"], "behind": False})
        cut = ("ci-fix", "out-of-bounds", {"bound": "wall-time"})
        before = [*published(head), ("probe", "clean"), GATE_RED, red, ("unrelated", "related"), ("fix-unlock", "released"),
                  cut]
        holder = self.ledger(before)

        fixed = self.command("land-attempt", "ci-fixed", holder,
                             **{"prepare.worktree_path": str(worktree), "expect.head": head})

        self.assertEqual(fixed, {"verdict": "committed", "start_head": head, "commit": commit,
                                 "notes": landing.CUT_FIX_NOTES})
        self.assertIn("cut by its wall bound", fixed["notes"])
        steps = [*before, ("ci-fixed", "committed", fixed), ("ci-review", "pass", PASS), *republished(commit),
                 *read(commit), *merged()[:-2]]
        walk = edges_of(self.attempt(*steps, ("merge-pr", "ok"), ("merged", "merged")))
        at = walk.index(("ci-fix", "out-of-bounds"))
        self.assertEqual(walk[at + 1], ("ci-fixed", "committed"))
        self.assert_in_order(walk, ("ci-fix", "out-of-bounds"), ("ci-fixed", "committed"), ("ci-review", "pass"),
                             ("expect", "clean"), ("push", "ok"), ("gate", "green"), ("merge-pr", "ok"))
        self.assertEqual(walk.count(("gate", "red")), 1)
        self.assertEqual(walk[walk.index(("ci-review", "pass")):].count(("gate", "green")), 1)
        merging = self.attempt(*steps).action  # the step the walk stands at before it merges
        self.assertEqual(merging.step, "merge-pr")
        argv = CommandTable(PLATFORM_MODULES, {}, "/root").invocation(merging.command, None, merging.args).argv
        self.assertEqual(argv[argv.index("--match-head-commit") + 1], commit)


    def test_a_ci_fix_that_replies_done_with_a_commit_and_no_tests_stops_at_checks_fix(self):
        red = ("red", "fix", {"verdict": "fix", "failing": ["Fixture Checks"], "behind": False})
        reply = {"status": "done", "start_head": H1, "commit": H2, "notes": "fixed it", "tests": []}
        before = [*published(H1), ("probe", "clean"), GATE_RED, red, ("unrelated", "related"), ("fix-unlock", "released"),
                  ("ci-fix", "done", reply)]
        holder = self.ledger(before)

        fixed = self.command("land-attempt", "ci-fixed", holder,
                             **{"prepare.worktree_path": "/w", "expect.head": H1})

        self.assertEqual(fixed, {"verdict": "untested", "start_head": H1, "commit": H2, "notes": "fixed it"})
        result = self.attempt(*before, ("ci-fixed", "untested", fixed))
        self.assertEqual(result.action, Stop("checks-fix", "owner-decision", "renew"))
        walk = edges_of(result)
        self.assertEqual(walk[-2:], [("ci-fix", "done"), ("ci-fixed", "untested")])
        self.assertNotIn("ci-review", {step for step, _ in walk})  # the fix is never reviewed


if __name__ == "__main__":
    unittest.main()
