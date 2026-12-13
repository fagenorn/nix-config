"""The stack steps of the shipped entry procedures, replayed in this process (issue 2176, ADR-delivery-040).

A dropped blocker stops the dependent: the `stack-sync` step is run in process through `issue_setup.main` over a git
world whose blocker branch was reset past the head the dependent started from, and the shipped procedures are replayed
over what it printed (`engine_core.replay`). The blocker's readings themselves are `tests/test_stacked_branch.py`'s."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_core, issue_setup, stacked_branch
from agent_tools.delivery.engine_core import Stop
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_route_walk import CLOSE_OUT_INPUTS, Replayed, reported
from tests.engine_stubbed_world import DEFAULT_BODY
from tests.integration_sync_world import SyncWorld
from tests.guard_policy_world import GuardPolicyWorld, install_platform_manifest_in_environ
from tests.outline_runs import RunTree
from tests.test_engine_check import load
from tests.test_engine_default_entry_on_dotnet import read_issue
from tests.test_engine_outline_route_steps import INPUTS

TIER = "integration"  # the stack-sync step runs in process over a real git project with a local bare origin

setUpModule = install_platform_manifest_in_environ

SLUG = "example/setup"
BLOCKER, DEPENDENT = 41, 43
BRANCH, BLOCKER_BRANCH = "issue-43-the-dependent", "issue-41-the-blocker"
RECORDS = "docs/areas/console/adr"
RENUMBER = "Renumber ADR-console-134 to ADR-console-135 after taking in main"
REPORT = "Renumbered ADR-console-134 to ADR-console-135 after taking in main."
DROPPED = "blocker-dropped"
GATE, UNLANDED = "land-gate", "blocker-unlanded"
SYNCED_PROCEDURES = ("default", "deliver", "outline", "restack")


def sync_steps(document: dict) -> list[dict]:
    """The steps of `document` that run `issue-setup stack-sync`: its sync steps and the restack check."""
    return [step for step in document["steps"] if step.get("subcommand") == "stack-sync"]


class StackStepsTest(unittest.TestCase):
    def setUp(self):
        self.world = GuardPolicyWorld(self)
        self.root = self.world.project(SLUG, SLUG, register=False)
        self.base = self.git("rev-parse", "origin/main")
        first = self.git("commit-tree", f"{self.base}^{{tree}}", "-p", self.base, "-m", "blocker one")
        self.head = self.git("commit-tree", f"{first}^{{tree}}", "-p", first, "-m", "blocker two")
        self.git("branch", BLOCKER_BRANCH, self.head)
        self.worktree = Path(self.world.home) / "dependent"
        self.git("worktree", "add", "--no-track", "-b", BRANCH, str(self.worktree), self.head)
        runs = RunTree(self, Path(self.world.home) / ".agents" / "state" / "engine" / "runs")
        run = runs.run("default", [{"id": "start", "kind": "command"}], issue=DEPENDENT, inputs={})
        stacked_branch.write(run, stacked_branch.Stack(BLOCKER, "41-20261127T120000Z-0001", BLOCKER_BRANCH, self.head))
        self.holder = f"host-a/{run.name}"

    @property
    def env(self) -> dict[str, str]:
        """The world's environment with no guessed git identity: a host with no identity configured (a CI runner) must
        still merge, so the steps are run with the identity this environment names and never one git derives."""
        return {**self.world.env, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "user.useConfigOnly",
                "GIT_CONFIG_VALUE_0": "true",
                "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}

    def git(self, *args: str) -> str:
        return self.world.git(self.root, *args).strip()

    def sync(self) -> tuple[int, dict]:
        """`issue-setup stack-sync` for the dependent, run in this process: (exit status, the document it printed)."""
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(out):
            code = issue_setup.main(["stack-sync", "--holder", self.holder, "--issue", str(DEPENDENT),
                                     "--worktree-path", str(self.worktree)])
        return code, json.loads(out.getvalue())

    def gate(self) -> tuple[int, dict]:
        """`issue-setup stack-landed` for the dependent, run in this process: (exit status, the document it printed)."""
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(out):
            code = issue_setup.main(["stack-landed", "--holder", self.holder, "--issue", str(DEPENDENT),
                                     "--worktree-path", str(self.worktree)])
        return code, json.loads(out.getvalue())

    def command(self, *argv: str) -> tuple[int, dict]:
        """`issue-setup <argv>`, run in this process: (exit status, the document it printed)."""
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(out):
            code = issue_setup.main(list(argv))
        return code, json.loads(out.getvalue())

    def land_blocker(self, *, own: str, upstream: str) -> str:
        """The dependent commits `own` to `shared.txt`; the blocker lands (a merge commit on origin/main) and origin/main then
        gains one more commit that writes `upstream` to `shared.txt`: the tip of origin/main."""
        (self.worktree / "shared.txt").write_text(own, encoding="utf-8")
        self.git("-C", str(self.worktree), "add", "shared.txt")
        self.git("-C", str(self.worktree), "commit", "-m", "the dependent's own change")
        merged = self.git("commit-tree", f"{self.head}^{{tree}}", "-p", self.base, "-p", self.head, "-m", "merge the blocker")
        other = Path(self.world.home) / "main-clone"
        self.git("worktree", "add", "--detach", str(other), merged)
        (other / "shared.txt").write_text(upstream, encoding="utf-8")
        self.git("-C", str(other), "add", "shared.txt")
        self.git("-C", str(other), "commit", "-m", "another change on main")
        tip = self.git("-C", str(other), "rev-parse", "HEAD")
        self.git("-C", str(other), "push", "origin", "HEAD:refs/heads/main")
        return tip

    def land_blocker_with_record(self, number: int, slug: str) -> str:
        """The blocker lands (a merge commit on origin/main) and origin/main then gains one commit that adds the record
        `<number>-<slug>`: the tip of origin/main."""
        other = Path(self.world.home) / "main-clone"
        self.git("worktree", "add", "--detach", str(other), self.base)
        self.git("-C", str(other), "merge", "--no-ff", "-m", "merge the blocker", self.head)
        path, text = SyncWorld.record(number, slug)
        (other / path).parent.mkdir(parents=True, exist_ok=True)
        (other / path).write_text(text, encoding="utf-8")
        self.git("-C", str(other), "add", path)
        self.git("-C", str(other), "commit", "-m", f"main adds {slug}")
        self.git("-C", str(other), "push", "origin", "HEAD:refs/heads/main")
        return self.git("-C", str(other), "rev-parse", "HEAD")

    def dependent_adds_record(self, number: int, slug: str, header: str | None = None) -> None:
        """The dependent commits the record `<number>-<slug>` (its `header` text when given) and a line citing it."""
        path, text = SyncWorld.record(number, slug)
        for name, content in ((path, header or text), ("docs/guides/cite.md", f"See ADR-console-{number:03d}.\n")):
            (self.worktree / name).parent.mkdir(parents=True, exist_ok=True)
            (self.worktree / name).write_text(content, encoding="utf-8")
            self.git("-C", str(self.worktree), "add", name)
        self.git("-C", str(self.worktree), "commit", "-m", f"the dependent adds {slug}")

    def last_commit(self) -> tuple[str, list[str]]:
        """(subject, sorted paths) of the commit at the dependent's HEAD."""
        subject = self.git("-C", str(self.worktree), "log", "-1", "--format=%s")
        paths = self.git("-C", str(self.worktree), "show", "--name-only", "--no-renames", "--format=").split()
        return subject, sorted(paths)

    def records(self) -> list[str]:
        """The record files the dependent's worktree holds."""
        return sorted(path.name for path in (self.worktree / RECORDS).glob("*.md"))

    def test_a_conflict_with_the_integration_branch_after_the_blocker_landed_is_given_to_the_resolver_and_resolves(self):
        tip = self.land_blocker(own="dependent\n", upstream="main\n")

        code, gate = self.gate()
        self.assertEqual((code, gate["verdict"], gate["files"]), (0, "conflict", ["shared.txt"]), gate)
        code, sync = self.sync()  # what the restack run's own sync answers for the same conflict
        self.assertEqual((code, sync["verdict"], sync["tip"], sync["files"]), (0, "conflict", tip, ["shared.txt"]), sync)
        self.assertEqual(self.git("-C", str(self.worktree), "status", "--porcelain"), "", "the merge was aborted")

        facts = {"verdict": "clear", "worktree_path": str(self.worktree), "branch": BRANCH, "integration_branch": "main"}
        replay = engine_core.replay(load(PROCEDURES, "restack"), CLOSE_OUT_INPUTS,  # the restack the landing gate calls
                                    reported("preflight", "clear", facts) + reported("sync", "conflict", sync))
        self.assertEqual(replay.action.step, "restack-resolve", "the resolver is given the integration commit to merge")
        self.git("-C", str(self.worktree), "merge", "--no-ff", "-X", "ours", "-m", "resolved", sync["tip"])  # the resolver's merge
        code, resynced = self.sync()
        self.assertEqual((code, resynced["verdict"]), (0, "current"), resynced)
        code, landed = self.gate()
        self.assertEqual((code, landed["verdict"]), (0, "landed"), landed)

    def test_a_blocker_commit_that_landed_before_the_build_reaches_the_dependent_at_its_sync(self):
        tip = self.land_blocker(own="dependent\n", upstream="main\n")
        self.git("-C", str(self.worktree), "rm", "-q", "-f", "shared.txt")
        self.git("-C", str(self.worktree), "commit", "-m", "the dependent drops its own change")

        code, sync = self.sync()

        self.assertEqual((code, sync["verdict"], sync["tip"]), (0, "merged", tip), sync)
        self.assertEqual(self.git("-C", str(self.worktree), "merge-base", "--is-ancestor", tip, "HEAD"), "")
        self.assertIn("Merge origin/main into", self.git("-C", str(self.worktree), "log", "-1", "--format=%s"))

    def test_a_merge_in_progress_in_the_worktree_is_left_as_it_is_and_reads_as_an_error(self):
        self.land_blocker(own="dependent\n", upstream="main\n")
        # the conflicted merge a resolver began and left half resolved
        merging = subprocess.run(["git", "-C", str(self.worktree), "merge", "--no-ff", "origin/main"],
                                 capture_output=True, text=True, env=self.env, check=False)
        self.assertNotEqual(merging.returncode, 0, merging.stdout)
        (self.worktree / "shared.txt").write_text("half resolved\n", encoding="utf-8")

        for command in (self.sync, self.gate):
            code, answer = command()
            self.assertEqual((code, answer["verdict"]), (1, "error"), answer)
            self.assertIn("merge is already in progress", json.dumps(answer))
            self.git("-C", str(self.worktree), "rev-parse", "-q", "--verify", "MERGE_HEAD")
            self.assertEqual((self.worktree / "shared.txt").read_text(encoding="utf-8"), "half resolved\n")

    def test_an_existing_branch_that_does_not_hold_the_recorded_head_is_not_adopted_by_the_worktree_step(self):
        flags = ("--repo-root", str(self.root), "--holder", self.holder)
        behind = Path(self.world.home) / "behind"
        self.git("branch", "issue-43-behind", self.base)
        code, answer = self.command("worktree", *flags, "--branch", "issue-43-behind", "--worktree-path", str(behind))
        self.assertEqual((code, answer["verdict"]), (0, "mismatch"), answer)
        self.assertIn(f"#{BLOCKER}", answer["detail"])
        self.assertIn(self.head[:12], answer["detail"])

        holding = Path(self.world.home) / "holding"
        self.git("branch", "issue-43-holding", self.head)
        code, answer = self.command("worktree", *flags, "--branch", "issue-43-holding", "--worktree-path", str(holding))
        self.assertEqual((code, answer["verdict"]), (0, "adopted"), answer)

        fresh = Path(self.world.home) / "fresh"
        code, answer = self.command("worktree", *flags, "--branch", "issue-43-fresh", "--worktree-path", str(fresh))
        self.assertEqual((code, answer["verdict"], answer["base_sha"]), (0, "made", self.head), answer)

    def test_the_own_base_of_a_stacked_run_is_what_it_holds_of_its_blocker_and_that_of_any_other_is_the_integration_branch(self):
        base = issue_setup.own_base(self.holder, str(self.root), "main")
        self.assertEqual(base, self.head)
        (self.worktree / "own.txt").write_text("own\n", encoding="utf-8")
        self.git("-C", str(self.worktree), "add", "own.txt")
        self.git("-C", str(self.worktree), "commit", "-m", "own work")
        self.assertEqual(self.git("-C", str(self.worktree), "diff", "--name-only", f"{base}...HEAD"), "own.txt")
        with mock.patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(issue_setup.own_base("host-a/41-none", str(self.root), "main"), "origin/main")
            self.assertEqual(issue_setup.own_base(None, str(self.root), "main"), "origin/main")

    def test_a_review_reads_the_run_s_own_diff_and_the_direct_implementer_the_code_the_run_starts_from(self):
        for name in ("direct-review.md", "direct-review-lite.md"):
            text = (PROCEDURES / name).read_text(encoding="utf-8")
            self.assertIn("git diff {{preflight.base}}...{{preflight.branch}}", text, name)
            self.assertNotIn("origin/{{preflight.integration_branch}}", text, name)
        self.assertIn("{{preflight.base}}", (PROCEDURES / "direct-implement.md").read_text(encoding="utf-8"))
        for name in ("direct", "outline-build"):
            for step in load(PROCEDURES, name)["steps"]:
                if step.get("prompt") in ("direct-review.md", "direct-review-lite.md") or step.get("command") == "independent-review":
                    self.assertIn("preflight.base", step["in"], f"{name}.{step['id']}")
        setup = {step["id"]: step for step in load(PROCEDURES, "setup")["steps"]}
        self.assertIn("run.holder", setup["preflight"]["in"])
        implement = {step["id"]: step for step in load(PROCEDURES, "direct")["steps"]}["implement"]
        self.assertIn("preflight.base", implement["in"])

    def test_landing_waits_for_the_blocker_then_lands_on_the_integration_branch_that_holds_it(self):
        for name in sorted(path.stem for path in PROCEDURES.glob("*.json")):  # every entry that calls `land` is gated
            document = load(PROCEDURES, name)
            if not any(step.get("procedure") == "land" for step in document.get("steps", ())):
                continue
            with self.subTest(procedure=name):
                steps = {step["id"]: step for step in document["steps"]}
                into = {step["id"] for step in document["steps"] if "landing" in step.get("on", {}).values()}
                self.assertEqual(into, {GATE}, "only the landing gate goes on to the landing")
                self.assertEqual(steps[GATE]["on"]["free"], "landing")
                self.assertEqual(steps[GATE]["on"]["landed"], "landing")
                self.assertEqual(steps[GATE]["on"]["merged"], "verification")
                self.assertEqual(steps[GATE]["on"]["waiting"], UNLANDED)
                self.assertEqual(steps[GATE]["on"]["dropped"], DROPPED)
                self.assertEqual(steps[steps[GATE]["on"]["conflict"]]["procedure"], "restack")
                self.assertEqual(document["stops"][UNLANDED], {"need": "retry", "reenter": GATE})
                for stepping in ("look-gate", "looking", "reverified"):
                    self.assertIn(GATE, steps[stepping]["on"].values(), stepping)

        code, free = self.gate()
        self.assertEqual((code, free["verdict"]), (0, "waiting"), free)
        self.assertIn(f"#{BLOCKER}", free["detail"])

        built = reported("direct-lane", "done", Replayed.ended("done")) + reported("stack-sync-verify", "free", {"verdict": "free"}) \
            + reported("verification", "done", Replayed.ended("done"))
        default = read_issue(DEFAULT_BODY) + reported("stack-sync-route", "free", {"verdict": "free"}) + built
        deliver = Replayed.events_to_direct_lane() + built
        for name, inputs, events in (("default", INPUTS, default), ("deliver", CLOSE_OUT_INPUTS, deliver)):
            waiting = engine_core.replay(load(PROCEDURES, name), inputs, events + reported(GATE, "waiting", free))
            self.assertEqual(waiting.action, Stop(UNLANDED, "retry", GATE), name)

        self.git("-C", str(self.worktree), "commit", "--allow-empty", "-m", "the dependent's own work")
        merged_main = self.git("commit-tree", f"{self.head}^{{tree}}", "-p", self.base, "-p", self.head, "-m", "merge the blocker")
        self.git("push", "origin", f"{merged_main}:refs/heads/main")
        code, moved = self.gate()
        self.assertEqual((code, moved["verdict"]), (0, "merged"), moved)
        self.assertEqual(self.git("-C", str(self.worktree), "merge-base", "--is-ancestor", merged_main, "HEAD"), "")
        self.assertEqual(self.git("-C", str(self.worktree), "rev-parse", "HEAD"), moved["head"])
        for name, inputs, events in (("default", INPUTS, default), ("deliver", CLOSE_OUT_INPUTS, deliver)):
            again = engine_core.replay(load(PROCEDURES, name), inputs, events + reported(GATE, "merged", moved))
            self.assertEqual(again.action.step, "verification", name)
        code, landed = self.gate()
        self.assertEqual((code, landed["verdict"]), (0, "landed"), landed)

    def test_a_landed_blocker_sync_renumbers_the_record_main_now_also_numbers(self):
        tip = self.land_blocker_with_record(134, "a")
        self.dependent_adds_record(134, "b")

        code, sync = self.sync()

        self.assertEqual((code, sync["verdict"], sync["tip"]), (0, "merged", tip), sync)
        self.assertEqual(self.last_commit(), (RENUMBER, [f"{RECORDS}/134-b.md", f"{RECORDS}/135-b.md", "docs/guides/cite.md"]))
        self.assertIn("Merge origin/main into", self.git("-C", str(self.worktree), "log", "-2", "--format=%s").splitlines()[1])
        head = self.git("-C", str(self.worktree), "rev-parse", "HEAD")
        self.assertEqual(sync["renumbered"], [{"from": "ADR-console-134", "to": "ADR-console-135", "commit": head,
                                               "record": f"{RECORDS}/135-b.md"}])
        self.assertEqual((sync["head"], sync["report"]), (head, REPORT))
        self.assertEqual(self.records(), ["134-a.md", "135-b.md"])
        self.assertEqual((self.worktree / "docs/guides/cite.md").read_text(encoding="utf-8"), "See ADR-console-135.\n")
        self.assertEqual(self.git("-C", str(self.worktree), "status", "--porcelain"), "")

    def test_the_landing_gate_renumbers_after_taking_in_main_and_sends_the_run_back_to_verification(self):
        self.land_blocker_with_record(134, "a")
        self.dependent_adds_record(134, "b")
        spare = Path(self.world.home) / "already-merged"  # a second dependent that took origin/main in before the gate
        self.git("worktree", "add", "--no-track", "-b", "issue-43-merged", str(spare), self.head)
        self.worktree, held = spare, self.worktree
        self.dependent_adds_record(134, "c")
        self.git("-C", str(spare), "merge", "--no-ff", "-m", "merged by hand", "origin/main")
        self.worktree = held

        code, moved = self.gate()

        self.assertEqual((code, moved["verdict"]), (0, "merged"), moved)
        self.assertEqual(self.last_commit()[0], RENUMBER)
        self.assertIn("Merge origin/main into", self.git("-C", str(self.worktree), "log", "-2", "--format=%s").splitlines()[1])
        head = self.git("-C", str(self.worktree), "rev-parse", "HEAD")
        self.assertEqual((moved["head"], [(m["from"], m["to"]) for m in moved["renumbered"]]),
                         (head, [("ADR-console-134", "ADR-console-135")]))
        self.assertEqual(moved["report"], REPORT)
        self.assertEqual(self.records(), ["134-a.md", "135-b.md"])

        self.worktree = spare  # HEAD already holds origin/main: `landed` before the change, `merged` once it renumbers
        code, again = self.gate()
        self.assertEqual((code, again["verdict"]), (0, "merged"), again)
        self.assertEqual(self.last_commit()[0], RENUMBER)
        self.assertEqual(again["head"], self.git("-C", str(spare), "rev-parse", "HEAD"))
        self.assertEqual(self.records(), ["134-a.md", "135-c.md"])
        code, settled = self.gate()
        self.assertEqual((code, settled["verdict"]), (0, "landed"), settled)

        built = reported("direct-lane", "done", Replayed.ended("done")) + reported("stack-sync-verify", "free", {"verdict": "free"}) \
            + reported("verification", "done", Replayed.ended("done"))
        default = read_issue(DEFAULT_BODY) + reported("stack-sync-route", "free", {"verdict": "free"}) + built
        deliver = Replayed.events_to_direct_lane() + built
        for name, inputs, events in (("default", INPUTS, default), ("deliver", CLOSE_OUT_INPUTS, deliver)):
            replay = engine_core.replay(load(PROCEDURES, name), inputs, events + reported(GATE, "merged", again))
            self.assertEqual(replay.action.step, "verification", name)

    def test_a_sync_against_a_live_blocker_head_renumbers_nothing(self):
        live = Path(self.world.home) / "blocker-clone"
        self.git("worktree", "add", str(live), BLOCKER_BRANCH)
        path, text = SyncWorld.record(134, "a")
        (live / path).parent.mkdir(parents=True, exist_ok=True)
        (live / path).write_text(text, encoding="utf-8")
        self.git("-C", str(live), "add", path)
        self.git("-C", str(live), "commit", "-m", "the blocker adds a")
        self.dependent_adds_record(134, "b")

        code, sync = self.sync()

        self.assertEqual((code, sync["verdict"]), (0, "merged"), sync)
        self.assertNotIn("renumbered", sync)
        self.assertIn("Merge #41 head into", self.last_commit()[0])
        self.assertEqual(self.records(), ["134-a.md", "134-b.md"])

    def test_a_refused_stack_renumber_stops_at_the_restack_stop_naming_the_tool_s_reason(self):
        self.land_blocker_with_record(134, "a")
        self.dependent_adds_record(134, "b", header="# ADR-console-999 \u2014 b\n\nThe b decision.\n")

        code, sync = self.sync()
        merge = self.git("-C", str(self.worktree), "rev-parse", "HEAD")
        code_gate, gate = self.gate()  # HEAD now holds origin/main: the `landed` read refuses the same renumber

        for answer, exit_code in ((sync, code), (gate, code_gate)):
            self.assertEqual((exit_code, answer["verdict"], answer["error"]), (1, "error", "renumber_refused"), answer)
            self.assertEqual(len(answer["named"]), 1)
            self.assertIn("adr-number refused: header_mismatch (", answer["named"][0]["restates"])
        self.assertIn("Merge origin/main into", self.last_commit()[0])
        self.assertEqual(self.git("-C", str(self.worktree), "rev-parse", "HEAD"), merge)
        self.assertEqual(self.records(), ["134-a.md", "134-b.md"])

        facts = {"verdict": "clear", "worktree_path": str(self.worktree), "branch": BRANCH, "integration_branch": "main"}
        replay = engine_core.replay(load(PROCEDURES, "restack"), CLOSE_OUT_INPUTS,
                                    reported("preflight", "clear", facts) + reported("sync", "error", sync))
        self.assertEqual((replay.action.name, replay.transitions[-1].step), ("restack", "sync"))
        direct = reported("direct-lane", "done", Replayed.ended("done"))
        built = reported("stack-sync-verify", "error", sync)
        stops = {
            "default": (INPUTS, read_issue(DEFAULT_BODY) + reported("stack-sync-route", "free", {"verdict": "free"}) + direct + built,
                        ("restack-verify", "stack-sync-verify")),
            "deliver": (CLOSE_OUT_INPUTS, Replayed.events_to_direct_lane(synced=False) + reported("stack-sync-build", "error", sync),
                        ("restack-build", "stack-sync-build")),
        }
        landed = direct + reported("stack-sync-verify", "free", {"verdict": "free"}) + reported("verification", "done", Replayed.ended("done"))
        stops["land-gate default"] = (INPUTS, read_issue(DEFAULT_BODY) + reported("stack-sync-route", "free", {"verdict": "free"})
                                      + landed + reported(GATE, "error", gate), ("restack-land", GATE))
        stops["land-gate deliver"] = (CLOSE_OUT_INPUTS, Replayed.events_to_direct_lane() + landed + reported(GATE, "error", gate),
                                      ("restack-land", GATE))
        for name, (inputs, events, (stop, step)) in stops.items():
            stopped = engine_core.replay(load(PROCEDURES, name.split()[-1]), inputs, events)
            self.assertEqual((stopped.action.name, stopped.transitions[-1].step), (stop, step), name)

    def test_a_dropped_blocker_stops_the_dependent_at_blocker_dropped_naming_it(self):
        code, live = self.sync()
        self.assertEqual((code, live["verdict"]), (0, "current"), live)

        self.git("update-ref", f"refs/heads/{BLOCKER_BRANCH}", self.base)  # reset past the head the dependent started from
        code, reset = self.sync()
        self.assertEqual((code, reset["verdict"]), (0, "dropped"), reset)
        self.assertIn(f"#{BLOCKER}", reset["detail"])
        self.assertIn("reset", reset["detail"])

        events = [*read_issue(DEFAULT_BODY), *reported("stack-sync-route", "dropped", reset)]
        replay = engine_core.replay(load(PROCEDURES, "default"), INPUTS, events)
        self.assertEqual(replay.action, Stop(DROPPED, "owner-decision", "issue"))
        self.assertEqual(replay.transitions[-1].step, "stack-sync-route")
        stored = [e["result"] for e in events if e["type"] == "outcome" and e["step"] == "stack-sync-route"]
        self.assertIn(f"#{BLOCKER}", stored[0]["detail"])

        self.git("update-ref", "-d", f"refs/heads/{BLOCKER_BRANCH}")  # a deleted branch reads dropped too
        code, deleted = self.sync()
        self.assertEqual((code, deleted["verdict"]), (0, "dropped"), deleted)
        self.assertIn("absent", deleted["detail"])

        walked = (Replayed.events_to_direct_lane() + reported("direct-lane", "done", Replayed.ended("done"))
                  + reported("stack-sync-verify", "dropped", reset))
        self.assertEqual(engine_core.replay(load(PROCEDURES, "deliver"), CLOSE_OUT_INPUTS, walked).action,
                         Stop(DROPPED, "owner-decision", "stack-sync-verify"))

        for name in SYNCED_PROCEDURES:  # every sync step and the restack check, in every procedure that has one
            document = load(PROCEDURES, name)
            self.assertIn(DROPPED, document["stops"], name)
            for step in sync_steps(document):
                self.assertEqual(step["on"]["dropped"], DROPPED, f"{name}.{step['id']}")
            for step in document["steps"]:
                if step.get("procedure") == "restack":  # a child that stopped at it ends the parent there
                    self.assertEqual(step["on"][DROPPED], DROPPED, f"{name}.{step['id']}")


if __name__ == "__main__":
    unittest.main()
