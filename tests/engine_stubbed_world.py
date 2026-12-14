"""A stubbed `engine deliver` run on the fixture project.

`StubbedRun(test_case, ...)` builds the adopted fixture project, a fake tracker (`ForgeWorld`) that
answers every `gh` call the run makes from the one scenario given to the constructor, and a
launcher stand-in (`tests/fixtures/engine-stubbed-run/claude_stub.py`) that answers each agent step
from the scenario's `replies`. `deliver()` runs `engine deliver <issue>` in the fixture checkout;
the other methods read what the run left: its result line, its run directories and events, the
claim comments and the launches. `replies` overrides the default replies by step id (an entry
`<step>.<visit>` answers that visit only); `review_code` is the answer list of the `codex-companion`
stand-in that makes the independent code review supported; `conditions` is the contract's
`verification_conditions`; `before_pull_request` makes the fixture declare the pre-pull-request
commands (lint and the touched-only test), and `slot_history()` reads the slot's history lines.
`fixtures` is an `AdoptedFixtures` that supplies the fixture as a copy of one adopted once; `None`
adopts a new one.

The run installs the real lifecycle guard on a confirmed row for the fixture (the fixture's owner is
not an authorized owner, so only the row authorizes it): `guard(text, cwd)` runs the installed hook
and `guard_log` holds every payload it judged. A fake pull-request forge
(`tests/fixtures/engine-stubbed-run/gh_pulls.py`) fronts the tracker's `gh` over the bare origin;
`pulls()`, `lock_refs()` and `origin_tip(branch)` read what it left, and `visited_steps()` the
(procedure, step) pairs every run entered (`visited()` their step ids). `required_checks` is the
contract's `merge.required_checks` (`()` declares none and the member is absent), `rollup` the pull
requests' `statusCheckRollup` (default: one green `Fixture Checks` run), `forge_events` the one-shot
events that fire on the first `statusCheckRollup` read of a pull request (`"move-head"` adds a commit
to the head branch, `"steal-lock"` hands the land lock of `main` to a second open pull request headed
at `stolen_sha`; `"steal-lock-at-head"` and `"drop-lock-at-head"` fire once each, before the answer,
on a read of `headRefOid` alone: the first as `steal-lock`, the second deleting the lock ref), and
`lock_release_fails` makes every compare-and-swap delete of the land lock refused.

`rollups` answers the i-th distinct head a pull request's rollup is read at with
`rollups[min(i, len(rollups) - 1)]` (`rollup` otherwise); `advance_main` commits once to the bare's
`main` after each of the first n reads of `statusCheckRollup` (`main_change`, `{"path", "text"}`, is
the first one's file, the others add `main-<k>.txt`); `merge_behind` makes each of the first n merges
commit to `main` and fail as not up to date; `merge_policy` makes each of the first n merges fail
on the base branch policy, after which one read of `mergeStateStatus` answers `BLOCKED`. A pull
request's `mergeStateStatus` is `BEHIND` while `main` is not an ancestor of its head, else `CLEAN`;
`strict=False` (default True) models a repository without branch protection's up-to-date rule: it
reads `CLEAN` while `main` is not an ancestor of the head, and a merge of such a head lands as a real
`--no-ff` merge.
The environment always sets `LANDING_BOUND_SECONDS` to 0 (no wait on a lock or a pending check).
The replies' `commit_again`, `merge`, `same_head`, `leave`, `switch` and `upstream` effects (see the launcher stand-in) are given the
run's worktree and bare origin when they name none. `screenshot` (a key of `engine_fixture.SCREENSHOTS`) makes the fixture declare `workflow.screenshot` with that stub
command. `tests` (a key of `engine_fixture.TESTS`) makes it declare `workflow.tests` over `checks/check_*.py` with that stub
adapter, which writes every test it is given as passing. `extra_files` (relative path to text) is passed to
`FixtureProject`: each file is committed on `main` after the adoption, outside every branch diff.
A resumed session that answered replays its recorded answer and runs no effect again. `deliver_until(cut)` starts
`engine deliver` and kills its process group once `cut()` holds; an entry's `sleep` keeps a session open until then.
`deliver` and `deliver_until` take `plan=` and pass `--plan <plan>`; the stand-in's `<step>#<k>` entries, `reads` and
`result` effects are described in its docstring.
`end_started()` kills every process a run recorded as started that is still that process, and `run_dirs()` lists every run directory.
`answer(step, entry)` sets `replies[step]` to `entry` with its effects filled the same way and rewrites
the scenario file (`self.scenario`) the stub reads, so the next `deliver()` answers `step` with `entry`.
`draft_pull` opens the branch's pull request as a draft in the fake forge before the run (number 1, into `main`, at no pushed head
yet): the fake refuses to merge a draft until `gh pr ready` marks it ready.
The issue read answers the issue's `repository_url`, so the engine reads it as the repository's own;
`edit_issue(body=, state=)` changes the body and/or state every later read of it answers, as an owner's edit would.

`shared` is another run of the same fake forge (`tests/engine_two_runs.py`): this run's checkout has that run's bare
as its `origin`, its `gh` front answers over that run's pull requests and `main`, and its ref calls (the land lock's)
go to that run's tracker fake, so the two runs contend for one lock; its issue, comments and claim stay its own.
`meet(other)` has each run's front answer a call about the other's issue from the other's tracker fake (a landing that
is refused the lock reads the claim of the pull request that holds it). `forge_clock` (default False) makes the front answer the forge's clock (`rate_limit`'s `date` header, the host's time),
which the land lock's queue reads; without it the queue is never read. `forge_clock_at` (an ISO instant, with `forge_clock`)
makes that header the instant instead: the comment store stamps every comment with its own clock (`2026-11-06T10:00:00Z`),
so a contended `forge-claim acquire` needs a clock that agrees with those stamps. `holds` is a set of numbers n: the push of the
(n + 1)th distinct head of this run's branch to the bare origin waits in the bare's `pre-receive` hook
(`tests/fixtures/engine-stubbed-run/push_hold.py`) until `release_hold(n)`, so a test holds a run just before its gate
(0 holds its first push, 1 the push after a sync); no forge call waits, so none meets its timeout.

`main_runs` is the check runs of `main` a landing's `main` step reads (issue 1999): one list of check-run dicts
(`name`, `status`, `conclusion`, `started_at`, `completed_at`) for each read of `main`'s newest commit, the last one
standing for every later read; none (the default) is one green `Fixture Checks` run. After a merge `main`'s newest commit
is the merge commit, so the close-out's `main-run` reads the next of the sequence (`tests/test_engine_close_out_main_red_on_dotnet.py`).

`forge_required` is the rulesets' required checks (`{"context", "integration_id"}` entries; none by
default): the fake forge's rules read answers them and its check-run and status reads answer the
rollup of the head asked about, so `verify_checks.pr_green_state` runs against the world. Compare and
contents reads are 404s. Between runs, `post_comment(body)` adds a trusted owner comment (its id),
`set_body(body)` makes the issue read answer a new body, `close_pull(n)` closes pull request `n`, `reopen_pull(n)` opens it again and
`commit_to_main(path, text)` commits to the bare's `main` and returns the new tip. The event
`close-pull` closes a pull request after its first `statusCheckRollup` read.

`blocker` (an issue number) prepares a stacked dependent (issue 2176): the fixture checkout gets the local branch
`blocker_branch` one commit past `main` (`blocker_head`), a finished blocker run in the run store (`blocker_run`, which
`run_dirs` leaves out) and the batch directory `batch`, whose `stacks/<issue>.json` records them, so `deliver` passes
`--batch` and the run it creates is stacked on that head. `blocker_tip()` reads the branch now. An entry's `blocker`
effect (see the launcher stand-in; `repo` and `branch` default to the fixture checkout and `blocker_branch`) commits to
that branch while its step runs, and a `merge` effect's `ref` names what a session merges (`blocker_branch` for a
`restack-resolve` entry).

`blocks` is the issue numbers the issue blocks (the answer to the hold path's blocking read; none by
default). The world also answers the `needs-verification` label creation of the hold path and of its
split children, and registers no `gh auth status`, so the close-out's `verify-pending run` does nothing. `fail_once` is the tracker's one-shot
failures, as `ForgeWorld.comment_store` takes them (a bare operation kind, or `add_label:<label>` for one label).
"""

from __future__ import annotations

import copy
import datetime
import fcntl
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from unittest import mock

from agent_tools.claims import forge_markers
from agent_tools.delivery import engine_ledger, engine_stop, engine_trials, issue_branch
from agent_tools.delivery.engine_guard import payload
from tests.engine_fixture import AdoptedFixtures, FixtureProject
from tests.engine_guards import script, standin_guard, write_settings
from tests.forge_world import ForgeWorld
from tests.guard_policy_world import REAL_GIT, REPO_ROOT, GuardPolicyWorld
from tests.test_issue_setup import gh_only

STUB = REPO_ROOT / "tests/fixtures/engine-stubbed-run/claude_stub.py"
PUSH_HOLD = REPO_ROOT / "tests/fixtures/engine-stubbed-run/push_hold.py"
COMPANION = REPO_ROOT / "tests/fixtures/engine-stubbed-run/codex_companion_stub.py"
GH_PULLS = REPO_ROOT / "tests/fixtures/engine-stubbed-run/gh_pulls.py"
GUARD_GIT = REPO_ROOT / "tests/fixtures/engine-stubbed-run/guard_git.py"
GUARD_SOURCE = REPO_ROOT / "home/common/claude-code/lifecycle_guard.py"
LOCKS = "refs/agent-locks/land/"
GREEN = [{"__typename": "CheckRun", "name": "Fixture Checks", "status": "COMPLETED",
          "conclusion": "SUCCESS", "startedAt": "2026-11-06T10:00:00Z", "workflowName": "Fixture"}]
ROLES = REPO_ROOT / "home/common/claude-code/agents"
CLEAN_LITE = {"verdict": "pass", "findings": [],
              "acceptance": [{"id": "AC1", "met": True, "evidence": "checks/check_greet.py:8"}],
              "escalate": False}
IMPLEMENTED = {
    "reply": {"status": "done", "notes": "Added farewell().",
              "acceptance": [{"id": "AC1", "text": "greet() returns the greeting", "kind": "code",
                              "result": "checks/check_greet.py fails without it"}],
              "sensitive": False, "ineligible": False, "tests": ["checks/check_greet.py"]},
    "commit": {"path": "fixture/farewell.py",
               "text": 'def farewell(name: str) -> str:\n    return f"Goodbye, {name}."\n'}}
VALIDATOR_UNIMPORTABLE_ENGINE = (
    "import sys\n"
    "sys.modules['agent_tools.delivery.procedure_check'] = None\n"
    "sys.modules['agent_tools.delivery.size_caps'] = None\n"
    "from agent_tools.delivery import engine\n"
    "sys.exit(engine.main(sys.argv[1:]))\n")
NOT_BEFORE = {"not_before": "2099-01-01T00:00:00Z"}
EVIDENCE_CHECK = {"ac": "AC2", "kind": "evidence", "host": "any", "when": NOT_BEFORE,
                  "run": {"command": "test"}}
EVIDENCE_BODY = ("Add a greet() function.\n\n## Acceptance criteria\n\n"
                 "- [ ] [code] greet() returns the greeting\n"
                 "- [ ] [evidence] the owner has seen the greeting\n")
REGRADED = {"verdict": "met", "code_unmet": [],
            "acceptance": [{"id": "AC1", "met": True, "evidence": "checks/check_greet.py:8"}]}


def drafted(*checks: dict) -> dict:
    """A `hold-draft` reply that drafted `checks`, each written under its criterion id."""
    return {"verdict": "drafted", "written": [{"ac": c["ac"], "check": json.dumps(c)} for c in checks],
            "detail": ""}


DEFAULT_REPLIES = {"implement": IMPLEMENTED, "lite-review": CLEAN_LITE,
                   "hold-draft": drafted(EVIDENCE_CHECK), "regrade": REGRADED}
DEFAULT_BODY = ("Add a greet() function to the fixture module.\n\n"
                "## Acceptance criteria\n\n- [ ] [code] greet() returns the greeting\n")
PULL_FIELDS = "number,state,headRefName,closingIssuesReferences,isCrossRepository,body"
DROPPED_ENV = ("AGENT_PLATFORM_ROOT", "GITHUB_TOKEN", "GH_TOKEN", "CLAUDE_ACCOUNT",
               "CLAUDE_CODE_SESSION_ID", engine_trials.ENV)  # a scenario opts into a trial switch itself
# The git configuration of a runner that guesses no author: `GIT_CONFIG_COUNT` entries still apply beside the suite's own.
NO_GUESSED_AUTHOR = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "user.useConfigOnly", "GIT_CONFIG_VALUE_0": "true"}
RUNNER_IDENTITY = {**NO_GUESSED_AUTHOR, "GIT_AUTHOR_NAME": "engine", "GIT_AUTHOR_EMAIL": "engine@example.invalid",
                   "GIT_COMMITTER_NAME": "engine", "GIT_COMMITTER_EMAIL": "engine@example.invalid"}


def issue_json(slug: str, issue: int, title: str, state: str, labels, body: str) -> dict:
    """An issue as the forge's issue read of `slug` answers it."""
    return {"number": issue, "title": title, "state": state, "labels": [{"name": name} for name in labels],
            "body": body, "repository_url": f"https://api.github.com/repos/{slug}"}


class StubbedRun:
    def __init__(self, test_case: unittest.TestCase, *, issue: int = 41, title: str = "Add a greeting",
                 body: str = DEFAULT_BODY, state: str = "open", labels=(), comments=(), pulls=(),
                 replies: dict | None = None, review_code: list | None = None,
                 conditions: dict | None = None, required_checks=FixtureProject.REQUIRED_CHECKS,
                 rollup: list | None = None, forge_events=(), lock_release_fails: bool = False,
                 before_pull_request: bool = False, rollups: list[list] | None = None,
                 advance_main: int = 0, main_change: dict | None = None, merge_behind: int = 0,
                 merge_policy: int = 0, strict: bool = True, blocks=(), fail_once=(),
                 forge_required: Sequence[dict] = (), draft_pull: bool = False,
                 fixtures: AdoptedFixtures | None = None,
                 extra_files: Mapping[str, str] | None = None, shared: StubbedRun | None = None,
                 forge_clock: bool = False, forge_clock_at: str | None = None, holds: Sequence[int] = (),
                 main_runs: Sequence[Sequence[dict]] | None = None, screenshot: str | None = None,
                 tests: str | None = None, blocker: int | None = None) -> None:
        self.test = test_case
        self.issue = issue
        self.title = title
        self.body = body
        self.world = GuardPolicyWorld(test_case)
        self.companion_log = self.world.tmp / "companion.log"
        if review_code is not None:
            self._install_companion(review_code)
        options = {"review_code": review_code is not None, "conditions": conditions,
                   "required_checks": required_checks, "before_pull_request": before_pull_request}
        if extra_files:
            options["extra_files"] = dict(extra_files)
        if screenshot is not None:
            options["screenshot"] = screenshot
        if tests is not None:
            options["tests"] = tests
        self.fixture = (FixtureProject(test_case, self.world, **options) if fixtures is None
                        else fixtures.project(test_case, self.world, **options))
        if shared is not None:  # one bare origin: this checkout pushes and fetches where the first run's do
            self.world.git(self.fixture.root, "remote", "set-url", "origin", shared.bare)
        self.forge = ForgeWorld(test_case)
        slug = self.fixture.slug
        self.forge.comment_store(slug, issue, comments, labels=list(labels), fail_once=list(fail_once))
        self._respond(slug, issue, title, state, labels, body, list(pulls), list(blocks))
        self.tmp = self.world.tmp / "stubbed-run"
        self.tmp.mkdir()
        self.branch: str = issue_branch.render(self.fixture.branch_pattern, issue,
                                               issue_branch.title_slug(title))
        self.worktree_path: Path = self.fixture.worktree_root / (self.fixture.worktree_prefix + self.branch)
        self.bare = self.world.git(self.fixture.root, "remote", "get-url", "origin").strip()
        self.blocker_branch: str | None = None if blocker is None else f"issue-{blocker}-the-blocker"
        self.blocker_run: Path | None = None
        self.batch: Path | None = None
        self.replies = self._with_worktree({**DEFAULT_REPLIES, **(replies or {})})
        self.scenario = self.tmp / "scenario.json"
        self.scenario.write_text(json.dumps(self.replies), encoding="utf-8")
        self.log = self.tmp / "launches.log"
        stub_bin = self.tmp / "bin"
        stub_bin.mkdir()
        launcher = stub_bin / "claude-account"
        launcher.write_text(f"#!/bin/sh\nexec {sys.executable} {STUB} {self.scenario} {self.log} \"$@\"\n",
                            encoding="utf-8")
        launcher.chmod(0o755)
        self.engine_bin = self.tmp / "engine-bin"  # the active `engine`: the current tree's
        self.engine_bin.mkdir()
        (self.engine_bin / "engine").write_text(
            f"#!{sys.executable}\nimport os\nimport sys\nos.environ['PYTHONPATH'] = {str(REPO_ROOT / 'python')!r}\n"
            "os.execv(sys.executable, [sys.executable, '-m', 'agent_tools.delivery.engine', *sys.argv[1:]])\n",
            encoding="utf-8")
        (self.engine_bin / "engine").chmod(0o755)
        self.env = {key: value for key, value in self.world.env.items() if key not in DROPPED_ENV}
        forge_gh = gh_only(self.forge, self.tmp / "gh") / "gh"
        self.env["LANDING_BOUND_SECONDS"] = "0"
        # A CI runner guesses no author from its account: the engine's own commits (the lane merges) name one in the
        # environment, and `user.useConfigOnly` makes every host refuse a guess, so a missing name fails here too.
        self.env.update(RUNNER_IDENTITY)
        self.stolen_sha: str | None = (hashlib.sha1(b"steal-lock").hexdigest() if any(
            name in forge_events for name in ("steal-lock", "steal-lock-at-head")) else None)
        self.hold_files = {after: self.tmp / f"hold-{after}" for after in holds}
        self.hold_state = self.tmp / "push-holds.json"
        if self.hold_files:
            self._install_push_hold(shared or self)
        pulls_bin = self._install_pulls(
            forge_gh, slug, GREEN if rollup is None else rollup, forge_events,
            {"rollups": rollups, "advance": advance_main, "main_change": main_change,
             "merge_behind": merge_behind, "merge_policy": merge_policy, "strict": strict,
             "forge_required": [dict(entry) for entry in forge_required], "clock": forge_clock,
             "clock_at": forge_clock_at,
             "main_runs": None if main_runs is None else [[dict(run) for run in read] for read in main_runs]}, draft_pull, shared)
        if shared is not None:
            self.env["FORGE_REFS_WORLD"] = str(shared.forge.state)
        self.env["PATH"] = os.pathsep.join(
            [str(stub_bin), str(pulls_bin), str(forge_gh.parent), self.world.env["PATH"]])
        self.env["FORGE_WORLD"] = str(self.forge.state)
        self.env["VERIFY_SLOT_DIR"] = str(self.tmp / "verify-slots")
        self.forge.ref_store(slug, {}, **({"refuse_to": ["0" * 40]} if lock_release_fails else {}))
        self._install_home(pulls_bin / "gh", slug)
        if blocker is not None:
            self._prepare_blocker(blocker)

    def _prepare_blocker(self, blocker: int) -> None:
        """The blocker's branch (one commit past `main`), its finished run and the batch file that stacks this run on it."""
        root, git = self.fixture.root, self.world.git
        scratch = self.tmp / "blocker-worktree"
        git(root, "worktree", "add", "-q", "-b", self.blocker_branch, str(scratch), "main")
        (scratch / "blocker_base.txt").write_text("the blocker's verified change\n", encoding="utf-8")
        git(scratch, "add", "blocker_base.txt")
        git(scratch, "commit", "-q", "-m", "blocker base")
        self.blocker_head = git(scratch, "rev-parse", "HEAD").strip()
        git(root, "worktree", "remove", "--force", str(scratch))
        procedures = self.tmp / "blocker-procedures"
        procedures.mkdir()
        (procedures / "default.json").write_text(json.dumps({"format": 1, "steps": [{"id": "start", "kind": "command"}]}),
                                                 encoding="utf-8")
        now = datetime.datetime(2026, 11, 27, 12, 0, 0, tzinfo=datetime.timezone.utc)
        runs = self.world.home / ".agents/state/engine/runs"
        self.blocker_run = engine_ledger.create_run(
            project=self.fixture.slug, issue=blocker, procedure="default", procedures_dir=procedures,
            platform_revision="0" * 40, host="host-a", inputs={}, now=now, token="blk0", root=runs)
        at = "2026-11-27T12:00:00Z"
        for step, result in (("start", {"branch": self.blocker_branch, "worktree_path": str(scratch)}),
                             ("verification", {"items": [{"end": "done", "item": None, "run": self.blocker_run.name}]})):
            engine_ledger.store_result(self.blocker_run, step=step, visit=1, result=result, at=at, wall_seconds=0, turns=0,
                                       tokens={"input": 0, "cache_write": 0, "cache_read": 0, "output": 0}, spend_usd=0)
        engine_ledger.append_event(self.blocker_run, {"event": "run_done", "at": at})
        self.batch = self.tmp / "batch"
        (self.batch / "stacks").mkdir(parents=True)
        (self.batch / "stacks" / f"{self.issue}.json").write_text(json.dumps(
            {"blocker": blocker, "branch": self.blocker_branch, "head": self.blocker_head, "run": self.blocker_run.name},
            sort_keys=True), encoding="utf-8")

    def blocker_tip(self) -> str:
        """The tip of the blocker's branch now."""
        return self.world.git(self.fixture.root, "rev-parse", f"refs/heads/{self.blocker_branch}").strip()

    def _install_pulls(self, forge_gh: Path, slug: str, rollup: list, events, knobs: dict,
                       draft_pull: bool = False, shared: StubbedRun | None = None) -> Path:
        """The directory of the `gh` front that answers pull-request calls over the bare origin. A run that
        `shared` another's has a front of its own over that run's state (its pull requests, its `main`)."""
        root = self.fixture.root
        git = self.world.git
        git(root, "remote", "set-head", "origin", "main")
        if shared is not None:
            self.pulls_state = shared.pulls_state
            return script(self.tmp / "pulls-bin" / "gh", sys.executable, str(GH_PULLS),
                          str(self.pulls_state), str(forge_gh)).parent
        self.pulls_state = self.tmp / "pulls.json"
        sha = self.stolen_sha
        pulls = [{"number": 1, "state": "OPEN", "baseRefName": "main", "headRefName": self.branch,
                  "headRefOid": "0" * 40, "title": self.title, "body": "", "isDraft": True,
                  "url": f"https://github.com/{slug}/pull/1"}] if draft_pull else []
        self.pulls_state.write_text(json.dumps({
            "slug": slug, "bare": self.bare, "git": REAL_GIT, "next": 1 + len(pulls), "pulls": pulls,
            "rollup": rollup,
            "events": [{"event": name, "sha": sha} for name in events],
            "rollup_heads": [], "advanced": 0, "main_moves": 0, "blocked_once": False, **knobs}),
            encoding="utf-8")
        return script(self.tmp / "pulls-bin" / "gh", sys.executable, str(GH_PULLS),
                      str(self.pulls_state), str(forge_gh)).parent

    def meet(self, other: StubbedRun) -> None:
        """Make each of the two runs' fake forges answer the calls about the other's issue from the other's tracker fake."""
        worlds = json.dumps({str(run.issue): str(run.forge.state) for run in (self, other)})
        self.env["FORGE_ISSUE_WORLDS"] = other.env["FORGE_ISSUE_WORLDS"] = worlds

    def _install_push_hold(self, owner: StubbedRun) -> None:
        """The bare's `pre-receive` hook, which holds each push a run's `holds` name; `owner`'s directory keeps the
        state of the holds of every run that shares the bare."""
        state = self.hold_state = owner.tmp / "push-holds.json"
        entries = json.loads(state.read_text(encoding="utf-8")) if state.is_file() else []
        entries += [{"branch": self.branch, "path": str(path), "after": after, "seen": []}
                    for after, path in self.hold_files.items()]
        state.write_text(json.dumps(entries), encoding="utf-8")
        script(Path(self.bare) / "hooks" / "pre-receive", sys.executable, str(PUSH_HOLD), str(state))

    def holding(self, after: int) -> bool:
        """Whether the push the hold `after` holds has reached the hook and still waits."""
        entries = json.loads(self.hold_state.read_text(encoding="utf-8")) if self.hold_state.is_file() else []
        return any(entry["branch"] == self.branch and entry["after"] == after and len(entry["seen"]) > after
                   for entry in entries) and not self.hold_files[after].exists()

    def release_hold(self, after: int) -> None:
        """Let the push the hold `after` holds go on."""
        self.hold_files[after].write_text("go\n", encoding="utf-8")

    def answer(self, step: str, entry: dict) -> None:
        """Answer `step` with `entry` from the next delivery on, every other entry unchanged."""
        self.replies[step] = self._with_worktree({step: entry})[step]
        self.scenario.write_text(json.dumps(self.replies), encoding="utf-8")

    def _with_worktree(self, replies: dict) -> dict:
        """The replies, each `commit`, `merge`, `same_head` and `leave` effect without a worktree made in
        the run's worktree and each `upstream` effect without a bare made in the bare origin."""
        filled = copy.deepcopy(replies)
        for entry in filled.values():
            for effect, member, value in (("commit", "worktree", self.worktree_path),
                                          ("commit_again", "worktree", self.worktree_path),
                                          ("merge", "worktree", self.worktree_path),
                                          ("same_head", "worktree", self.worktree_path),
                                          ("leave", "worktree", self.worktree_path),
                                          ("switch", "worktree", self.worktree_path),
                                          ("upstream", "bare", self.bare),
                                          ("blocker", "repo", self.fixture.root),
                                          ("blocker", "branch", self.blocker_branch)):
                if isinstance(entry.get(effect), dict) and member not in entry[effect]:
                    entry[effect][member] = str(value)
        return filled

    def _install_companion(self, answers: list) -> None:
        shims = self.world.tmp / "companion"
        shims.mkdir()
        answers_path = shims / "answers.json"
        answers_path.write_text(json.dumps(answers), encoding="utf-8")
        shim = shims / "codex-companion"
        shim.write_text(f"#!/bin/sh\nexec {sys.executable} {COMPANION} {answers_path} "
                        f"{self.companion_log} \"$@\"\n", encoding="utf-8")
        shim.chmod(0o755)
        self.world.env["PATH"] = os.pathsep.join([str(shims), self.world.env["PATH"]])

    def _respond(self, slug: str, issue: int, title: str, state: str, labels, body: str,
                 pulls: list, blocks: list, forge: ForgeWorld | None = None) -> None:
        """Register the tracker reads of `issue` in `forge` (this run's own tracker fake when none is given)."""
        if forge is None:
            self.state = state
            self.labels = list(labels)
        respond = (forge or self.forge).respond_json
        respond("gh", ["api", f"repos/{slug}/issues/{issue}"], issue_json(slug, issue, title, state, labels, body))
        respond("gh", ["api", "--paginate", "--slurp", f"repos/{slug}/pulls?state=open&per_page=100"],
                [[{"number": p["number"], "updated_at": "2026-11-06T10:00:00Z",
                   "head": {"ref": p["headRefName"], "repo": {"full_name": slug}},
                   "base": {"repo": {"full_name": slug}}}
                  for p in pulls if p["state"] == "OPEN"]])
        respond("gh", ["api", "-X", "POST", f"repos/{slug}/labels", "-f", "name=in-progress",
                       "-f", "color=FBCA04"], {"name": "in-progress"})
        respond("gh", ["pr", "list", "--repo", slug, "--state", "all", "--search", str(issue),
                       "--json", PULL_FIELDS], pulls)
        branch = issue_branch.render(self.fixture.branch_pattern, issue, issue_branch.title_slug(title))
        respond("gh", ["pr", "list", "--repo", slug, "--head", branch, "--state", "open",
                       "--json", "number,baseRefName"],
                [{"number": p["number"], "baseRefName": p.get("baseRefName", "main")}
                 for p in pulls if p["state"] == "OPEN" and p["headRefName"] == branch])
        respond("gh", ["api", f"repos/{slug}/issues/{issue}/dependencies/blocking"],
                [{"number": n} for n in blocks])
        respond("gh", ["api", "-X", "POST", f"repos/{slug}/labels", "-f", "name=needs-verification",
                       "-f", "color=1D76DB"], {"name": "needs-verification"})

    def _install_home(self, gh_bin: Path, slug: str) -> None:
        home = self.world.home
        root = self.fixture.root
        git_bin = script(self.tmp / "guard-git", sys.executable, str(GUARD_GIT), str(root),
                         f"git@github.com:{slug}.git", REAL_GIT)
        self.world.write_base(
            authorized_owners=["fagenorn"], integration_bases={}, git_bin=str(git_bin),
            gh_bin=str(gh_bin), jq_bin=shutil.which("jq") or "/usr/bin/jq")
        self.world.register({"project_id": "example/fixture", "root": str(root)})
        code, report, stderr = self.world.compile()
        self.test.assertEqual((code, report["derived"]), (0, [slug]), f"{report} {stderr}")
        row = self.world.policy()["derived_repositories"][slug]
        self.test.assertEqual(row["required_checks"], list(self.fixture.required_checks))
        look = self.tmp / "look-bin"
        look.write_text(
            f"#!{sys.executable}\nimport os\nimport sys\n"
            f"os.environ['PYTHONPATH'] = {str(REPO_ROOT / 'python')!r}\n"
            "os.execv(sys.executable, [sys.executable, '-m', 'agent_tools.delivery.look_approval',"
            " 'judge', *sys.argv[1:]])\n", encoding="utf-8")
        look.chmod(0o755)
        self.guard_log = self.tmp / "guard.log"
        real = script(self.tmp / "real-guard", sys.executable, "-I", str(GUARD_SOURCE),
                      "--base-policy", str(self.world.base), "--policy", str(self.world.output),
                      "--derive-bin", str(self.world.row_check()), "--look-bin", str(look),
                      "--derive-timeout-seconds", "25")
        write_settings(home, str(standin_guard(self.tmp, "tee-guard", "tee", str(self.guard_log),
                                               str(real))))
        declaration = home / ".agents/share/host-declaration.json"
        declaration.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO_ROOT / "home/common/agent-skills/host-declaration.json", declaration)
        (home / ".claude/agents").mkdir(parents=True, exist_ok=True)
        for name in ("planner", "implementer", "reviewer", "reviewer-lite"):
            shutil.copy(ROLES / f"{name}.md", home / ".claude/agents" / f"{name}.md")

    def deliver(self, procedures: Path | None = None, *, plan: str | None = "blueprint",
                validator_unimportable: bool = False, answer: Path | None = None,
                engine: Path | None = None, grant: str | None = None) -> subprocess.CompletedProcess:
        """`engine deliver <issue>` in the fixture checkout, with the procedures in `procedures` when given,
        `--plan <plan>` when `plan` is (`None`: the default entry), `--answer <answer>` when `answer` is and `--grant <grant>`
        when `grant` is. `engine` is
        the tree of an engine (`tests/engine_older.py`) the call runs on, its `python/` on `PYTHONPATH`;
        `validator_unimportable` runs the engine in a process that cannot import the check or the cap checker."""
        env = self._engine_env(engine)
        return subprocess.run(self._engine_argv(procedures, validator_unimportable, plan=plan, answer=answer,
                                                 grant=grant),
                              cwd=self.fixture.root, env=env, capture_output=True, text=True, timeout=600)

    def _engine_env(self, engine: Path | None) -> dict[str, str]:
        """The environment of a call. On an older `engine` tree the active `engine` on PATH is the current tree's;
        otherwise no directory that holds an `engine` is on PATH, so a stop at `engine-updated` stands."""
        paths = self.env["PATH"].split(os.pathsep)
        if engine is not None:
            return {**self.env, "PYTHONPATH": str(engine), "PATH": os.pathsep.join([str(self.engine_bin), *paths])}
        return {**self.env, "PATH": os.pathsep.join(
            entry for entry in paths if not (Path(entry) / "engine").exists())}

    def _engine_argv(self, procedures: Path | None, validator_unimportable: bool = False, *,
                     plan: str | None = "blueprint", answer: Path | None = None, grant: str | None = None) -> list[str]:
        extra = ["--procedures", str(procedures)] if procedures is not None else []
        extra += ["--plan", plan] if plan is not None else []
        extra += ["--answer", str(answer)] if answer is not None else []
        extra += ["--grant", grant] if grant is not None else []
        extra += ["--batch", str(self.batch)] if self.batch is not None else []
        entry = ["-c", VALIDATOR_UNIMPORTABLE_ENGINE] if validator_unimportable else ["-m", "agent_tools.delivery.engine"]
        return [sys.executable, *entry, "deliver", str(self.issue), *extra]

    def _issue_json(self) -> dict:
        """The issue as the forge's issue read answers it, from the repository the fixture names."""
        return issue_json(self.fixture.slug, self.issue, self.title, self.state, self.labels, self.body)

    def _answer_issue(self) -> None:
        self.forge.respond_json("gh", ["api", f"repos/{self.fixture.slug}/issues/{self.issue}"],
                                self._issue_json())

    def park(self) -> None:
        """From now on every read of the issue answers it with the `parked` label."""
        self.state, self.labels = "open", ["parked"]
        self._answer_issue()

    def edit_issue(self, *, body: str | None = None, state: str | None = None) -> None:
        """From now on every read of the issue answers with the new `body` and/or `state`."""
        self.body = self.body if body is None else body
        self.state = self.state if state is None else state
        self._answer_issue()

    def asleep(self, step: str) -> bool:
        """Whether the launcher stand-in has reached the wait before its answer for the first launch of `step`
        (it has then logged that launch): the point from which a kill leaves the session open."""
        return (Path(f"{self.log}.slept") / step).exists()

    def deliver_until(self, cut: Callable[[], bool], procedures: Path | None = None, *, plan: str | None = "blueprint",
                      wait: float = 120, poll: float = 0.05) -> None:
        """Start `engine deliver`, kill its process group with SIGKILL once `cut()` holds, and wait for it to end.

        The processes the run's steps started are left to the next `deliver()`, which ends them as a continue does;
        the test's cleanup kills any that are still alive."""
        engine = subprocess.Popen(self._engine_argv(procedures, plan=plan), cwd=self.fixture.root, env=self.env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        self.test.addCleanup(self.end_started)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and engine.poll() is None and not cut():
            time.sleep(poll)
        try:
            os.killpg(engine.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        engine.communicate()

    def end_started(self) -> None:
        """SIGKILL every process any run started that is still the process it recorded (the cleanup of
        `deliver_until`): a group id the host has since given to another process is left alone."""
        with mock.patch.dict(os.environ, {"PATH": self.env["PATH"]}):  # the fake forge leaves `ps` off this process's
            for run in self.run_dirs():
                for event in self.events(run):
                    if (event["event"] == "process_started"
                            and engine_stop.same_process(event["pid"], event["started"])):
                        try:
                            os.killpg(event["pid"], signal.SIGKILL)
                        except (ProcessLookupError, PermissionError):
                            pass

    def status(self) -> subprocess.CompletedProcess:
        """`engine status <issue>` in the fixture checkout."""
        return subprocess.run([sys.executable, "-m", "agent_tools.delivery.engine", "status", str(self.issue)],
                              cwd=self.fixture.root, env=self.env, capture_output=True, text=True, timeout=600)

    def slot_history(self) -> list[dict]:
        """The lines the verification slot recorded, `[]` when it recorded none."""
        path = Path(self.env["VERIFY_SLOT_DIR"]) / "history.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]

    @staticmethod
    def line(done: subprocess.CompletedProcess) -> dict:
        lines = done.stdout.splitlines()
        if len(lines) != 1:
            raise AssertionError(f"expected one result line, got {done.stdout!r} ({done.stderr!r})")
        return json.loads(lines[0])

    def run_dirs(self) -> list[Path]:
        root = self.world.home / ".agents/state/engine/runs"
        if not root.is_dir():
            return []
        return sorted(entry for entry in root.iterdir()
                      if (entry / "run.json").is_file() and entry != self.blocker_run)

    @staticmethod
    def _parent(run: Path) -> str | None:
        return json.loads((run / "run.json").read_text(encoding="utf-8")).get("parent")

    def runs(self) -> list[Path]:
        return [run for run in self.run_dirs() if self._parent(run) is None]

    def children(self, run: Path) -> list[Path]:
        return [child for child in self.run_dirs() if self._parent(child) == run.name]

    @staticmethod
    def events(run: Path) -> list[dict]:
        return [json.loads(line) for line in
                (run / "events.jsonl").read_text(encoding="utf-8").splitlines() if line]

    def visited_steps(self) -> set[tuple[str, str]]:
        """The (procedure, step) of every `step_entered` and `transition_taken` event of every run, root and child."""
        return {(json.loads((run / "run.json").read_text(encoding="utf-8"))["procedure"], event["step"])
                for run in self.run_dirs() for event in self.events(run)
                if event["event"] in ("step_entered", "transition_taken")}

    def visited(self) -> set[str]:
        """The step ids `visited_steps` holds, whatever procedure each belongs to."""
        return {step for _, step in self.visited_steps()}

    def transitions(self, run: Path) -> list[tuple[str, str]]:
        return [(event["step"], event["outcome"]) for event in self.events(run)
                if event["event"] == "transition_taken"]

    def claims(self) -> list:
        markers = (forge_markers.parse(comment) for comment in self.forge.stored())
        return [marker for marker in markers
                if marker is not None and marker.kind == "claim" and "released" not in marker.fields]

    def companion_launches(self) -> list[dict]:
        if not self.companion_log.exists():
            return []
        return [json.loads(line) for line in self.companion_log.read_text(encoding="utf-8").splitlines()]

    def launches(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def pulls(self) -> list[dict]:
        """The fake forge's pull requests now."""
        return json.loads(self.pulls_state.read_text(encoding="utf-8"))["pulls"]

    def rollup_heads(self) -> list[str]:
        """The head each check-rollup read of the fake forge was made at, in order."""
        return json.loads(self.pulls_state.read_text(encoding="utf-8"))["rollup_heads"]

    def post_comment(self, body: str) -> int:
        """Append a trusted (`OWNER`) comment with a fresh id to the issue, between two runs; its id."""
        path = self.forge.state / "store.json"
        store = json.loads(path.read_text(encoding="utf-8"))
        number = store["next_id"]
        store["next_id"] = number + 1
        path.write_text(json.dumps(store), encoding="utf-8")
        stamp = store["clock"]
        self.forge.append_comment({"id": number, "body": body, "author_association": "OWNER",
                                   "created_at": stamp, "updated_at": stamp})
        return number

    def set_body(self, body: str) -> None:
        """Answer the issue read with `body`, every other member (title, state, labels) unchanged.

        `ForgeWorld.respond` keys an answer by its argv, so registering the read again replaces it."""
        self.edit_issue(body=body)

    def close_pull(self, number: int) -> None:
        """Set pull request `number` to `CLOSED` in the fake forge's state, under the lock it takes."""
        self._set_pull_state(number, "CLOSED")

    def reopen_pull(self, number: int) -> None:
        """Set pull request `number` back to `OPEN`, as `close_pull` does the other way."""
        self._set_pull_state(number, "OPEN")

    def _set_pull_state(self, number: int, pull_state: str) -> None:
        with open(f"{self.pulls_state}.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = json.loads(self.pulls_state.read_text(encoding="utf-8"))
            found = [pull for pull in state["pulls"] if pull["number"] == number]
            self.test.assertEqual(len(found), 1, f"no pull request {number}")
            found[0]["state"] = pull_state
            scratch_file = Path(f"{self.pulls_state}.tmp")
            scratch_file.write_text(json.dumps(state), encoding="utf-8")
            os.replace(scratch_file, self.pulls_state)

    def commit_to_main(self, path: str, text: str) -> str:
        """Commit `path` with `text` onto the bare's `main` through a scratch clone, unsigned and with
        the fake forge's fixed identity; the new tip of `main`."""
        plain = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
                 "GIT_AUTHOR_NAME": "forge", "GIT_AUTHOR_EMAIL": "forge@example.invalid",
                 "GIT_COMMITTER_NAME": "forge", "GIT_COMMITTER_EMAIL": "forge@example.invalid"}

        def git(*args: str, cwd: str | None = None) -> str:
            done = subprocess.run([REAL_GIT, *args], cwd=cwd, env=plain, capture_output=True, text=True)
            self.test.assertEqual(done.returncode, 0, done.stderr)
            return done.stdout.strip()

        with tempfile.TemporaryDirectory(prefix="main-commit-") as clone:
            git("clone", "--quiet", "--branch", "main", self.bare, clone)
            target = Path(clone, path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
            git("-C", clone, "add", path)
            git("-C", clone, "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", f"move main: {path}")
            git("-C", clone, "push", "--quiet", self.bare, "HEAD:refs/heads/main")
        return self.origin_tip("main")

    def lock_refs(self) -> dict:
        """The land lock refs of the tracker fake's ref store now."""
        return {ref: sha for ref, sha in self.forge.refs().items() if ref.startswith(LOCKS)}

    def origin_tip(self, branch: str) -> str | None:
        """The tip of `branch` in the bare origin, or None when it is not there."""
        done = subprocess.run([REAL_GIT, "-C", self.bare, "rev-parse", "--verify", "--quiet",
                               f"refs/heads/{branch}^{{commit}}"], capture_output=True, text=True)
        return done.stdout.strip() if done.returncode == 0 else None

    def guard(self, text: str, cwd: Path) -> subprocess.CompletedProcess:
        """Run the installed settings hook as the engine does, with the Bash payload for `text`."""
        hook = json.loads((self.world.home / ".claude/settings.json").read_text("utf-8"))
        command = hook["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        return subprocess.run([command], cwd=cwd, env=self.env, capture_output=True, text=True,
                              input=payload(text, str(cwd)).decode("utf-8"), timeout=120)
