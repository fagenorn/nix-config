"""Contract tests for `landing` (`agent_tools.delivery.landing`).

Each reading runs through `main` against a real git project with a local bare origin and a fake
`gh` (`ForgeWorld`): the pull-request readings answer exact argv, `prepare` and `pushed` read real
repositories. No reading changes anything.
"""

from __future__ import annotations

import json
import os
import shlex
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from email.utils import format_datetime
from io import StringIO
from pathlib import Path
from unittest import mock

from agent_tools.claims import forge_land_lock, forge_markers
from agent_tools.delivery import engine_commands, engine_ledger, landing
from agent_tools.project_contract import resolve_project
from agent_tools.system import forge_api
from agent_tools.verification import verified_tree

from .engine_fixture import FixtureProject
from .forge_world import ForgeWorld
from .guard_policy_world import GuardPolicyWorld
from .test_issue_setup import gh_only
from .test_land_tally import ZERO_TOKENS, LedgerMaker, answer

TIER = "integration"

SLUG = "example/fixture"
ISSUE = 41
BODY = "## Acceptance criteria\n\n- [ ] [code] greet() returns the greeting\n"
SHA = "1" * 40
OTHER = "2" * 40
PULL_LIST = ["pr", "list", "--repo", SLUG, "--head", "issue-41-x", "--state", "open", "--json",
             "number,headRefOid,baseRefName,url"]
PULL_VIEW = ["pr", "view", "7", "--repo", SLUG, "--json", "state,headRefOid,mergeCommit"]
CHECKS_VIEW = ["pr", "view", "7", "--repo", SLUG, "--json", "headRefOid,statusCheckRollup"]
LOCK_REF = "refs/agent-locks/land/main"
FORGE_NOW = ["api", "--include", "rate_limit"]


def criteria(*lines: str) -> str:
    return "Intro.\n\n## Acceptance criteria\n\n" + "\n".join(lines) + "\n\n## Notes\n\n- [ ] [human] later\n"


class LandingWorld:
    """The fixture project, its fake forge and an environment that reaches both."""

    def __init__(self, test: unittest.TestCase, title: str = "Add a greeting",
                 project: type[FixtureProject] = FixtureProject) -> None:
        self.test = test
        self.world = GuardPolicyWorld(test)
        self.fixture = project(test, self.world, slug=SLUG)
        self.forge = ForgeWorld(test)
        issue = {"number": ISSUE, "title": title, "state": "open", "labels": [], "body": BODY}
        self.forge.respond_json("gh", ["api", f"repos/{SLUG}/issues/{ISSUE}"], issue)
        self.forge.respond_json("gh", ["api", "--paginate", "--slurp",
                                       f"repos/{SLUG}/pulls?state=open&per_page=100"], [[]])
        tmp = self.world.tmp / "landing"
        tmp.mkdir()
        self.env = {**self.world.env, "FORGE_WORLD": str(self.forge.state),
                    "VERIFY_SLOT_DIR": str(tmp / "slots"),
                    "PATH": os.pathsep.join([str(gh_only(self.forge, tmp / "gh")),
                                             self.world.env["PATH"]])}

    def call(self, *args: str) -> tuple[int, dict]:
        """`main(args)` under this world's environment: (exit status, the one JSON line printed)."""
        out = StringIO()
        with mock.patch.dict(os.environ, self.env), redirect_stdout(out):
            status = landing.main(list(args))
        lines = out.getvalue().splitlines()
        self.test.assertEqual(len(lines), 1, out.getvalue())
        return status, json.loads(lines[0])

    def prepare(self) -> tuple[int, dict]:
        return self.call("prepare", "--repo-root", str(self.fixture.root), "--issue", str(ISSUE),
                         "--repo", SLUG)

    def worktree(self) -> Path:
        """Add the issue's worktree on its branch from `origin/main`."""
        with mock.patch.dict(os.environ, self.env):
            place = landing.placement(str(self.fixture.root), ISSUE)
        self.world.git(self.fixture.root, "worktree", "add", "--no-track", "-b", place["branch"],
                       place["worktree_path"], "origin/main")
        return Path(place["worktree_path"])

    def commit(self, root: Path, name: str) -> str:
        (root / name).write_text(f"{name}\n", encoding="utf-8")
        self.world.git(root, "add", name)
        self.world.git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                       "commit", "--quiet", "-m", name)
        return self.world.git(root, "rev-parse", "HEAD").strip()


def lock_main(test: unittest.TestCase, *args: str) -> tuple[int, dict]:
    """`landing.main(args)` with its one JSON line parsed: (exit status, answer)."""
    out = StringIO()
    with redirect_stdout(out):
        status = landing.main(list(args))
    lines = out.getvalue().splitlines()
    test.assertEqual(len(lines), 1, out.getvalue())
    return status, json.loads(lines[0])


def register_lock(forge: ForgeWorld, lock: str | None, pulls: dict[str, int] | None, **store) -> None:
    """Serve the land lock of `main` at `lock` and the open pull request of each head sha from `forge`."""
    forge.ref_store(SLUG, {LOCK_REF: lock} if lock else {}, **store)
    stamp = format_datetime(datetime(2026, 11, 6, 10, tzinfo=timezone.utc), usegmt=True)
    forge.respond("gh", FORGE_NOW, stdout=f"HTTP/2.0 200 OK\ndate: {stamp}\n\n{{}}")
    repo = {"full_name": SLUG}
    for sha in (SHA, OTHER):
        number = (pulls or {}).get(sha)
        forge.respond_json("gh", ["api", f"repos/{SLUG}/commits/{sha}/pulls?per_page=100"], [] if number is None else [
            {"number": number, "state": "open", "merged_at": None,
             "base": {"ref": "main", "repo": repo},
             "head": {"ref": f"issue-{number}-add-a-greeting", "sha": sha, "repo": repo}}])
    for number in set((pulls or {}).values()):  # the holder is read from the issues it closes
        forge.respond_json("gh", ["api", "graphql", "-f", f"query={forge_markers.CLOSING_ISSUES}",
                                  "-f", "owner=example", "-f", "name=fixture", "-F", f"number={number}"],
                           {"data": {"repository": {"pullRequest": {"closingIssuesReferences": {"nodes": []}}}}})
    forge.respond_json("gh", ["api", f"repos/{SLUG}/pulls?state=open&base=main&sort=updated"
                                     "&direction=desc&per_page=100&page=1"], [])


class LockTest(unittest.TestCase):
    """`lock` and `held` against the fake forge's ref store, answered in this process."""

    def world(self, lock: str | None = None, *, pulls: dict[str, int] | None = None, **store) -> ForgeWorld:
        """The fake forge: the land lock of `main` at `lock` and the open pull request of each head sha."""
        forge = ForgeWorld(self)
        forge.answer_in_process(forge_api)
        register_lock(forge, lock, pulls, **store)
        return forge

    def call(self, verb: str, sha: str = SHA) -> tuple[int, dict]:
        return lock_main(self, verb, "--repo", SLUG, "--integration-branch", "main", "--head", sha)

    def test_lock_and_held_take_and_keep_the_land_lock_at_the_head(self):
        forge = self.world(pulls={SHA: 7})
        status, taken = self.call("lock")
        self.assertEqual((status, taken["verdict"], taken["lock"]["verdict"]), (0, "held", "acquired"), taken)
        self.assertEqual(forge.refs()[LOCK_REF], SHA)
        status, kept = self.call("held")
        self.assertEqual((status, kept["verdict"]), (0, "held"), kept)
        self.assertEqual(forge.refs()[LOCK_REF], SHA)

    def test_held_answers_retaken_when_the_lock_was_lost_and_taken_again(self):
        forge = self.world(pulls={SHA: 7})
        status, answer = self.call("held")
        self.assertEqual((status, answer["verdict"]), (0, "retaken"), answer)
        self.assertEqual(forge.refs()[LOCK_REF], SHA)

    def test_held_and_lock_answer_no_pull_when_no_open_pull_request_is_headed_at_the_sha(self):
        forge = self.world(SHA)
        status, answer = self.call("held")
        self.assertEqual((status, answer["verdict"]), (0, "no-pull"), answer)
        self.assertEqual(forge.refs()[LOCK_REF], SHA)
        forge = self.world()
        with mock.patch.object(forge_land_lock, "BOUND", 0), mock.patch.object(forge_land_lock, "sleep"):
            status, answer = self.call("lock")
        self.assertEqual((status, answer["verdict"]), (0, "no-pull"), answer)
        self.assertEqual(forge.refs(), {})

    def test_lock_held_by_another_open_pull_request_is_contended_past_the_wait(self):
        forge = self.world(OTHER, pulls={SHA: 7, OTHER: 8})
        with mock.patch.object(forge_land_lock, "BOUND", 0), mock.patch.object(forge_land_lock, "sleep"):
            status, answer = self.call("lock")
        self.assertEqual((status, answer["verdict"]), (0, "contended"), answer)
        self.assertEqual(forge.refs()[LOCK_REF], OTHER)

    def test_lock_waits_for_the_holder_and_takes_the_lock_once_it_is_released(self):
        forge = self.world(OTHER, pulls={SHA: 7, OTHER: 8})
        with mock.patch.object(forge_land_lock, "sleep", lambda _: forge.set_ref(LOCK_REF, None)):
            status, answer = self.call("lock")
        self.assertEqual((status, answer["verdict"], answer["lock"]["verdict"]), (0, "held", "acquired"), answer)
        self.assertEqual(forge.refs()[LOCK_REF], SHA)


class HeldLookTest(LedgerMaker, unittest.TestCase):
    """`held` reads the look in a delivery that has a look run, and only then."""

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, {"HOME": tmp}))
        self.use_home(Path(tmp))
        forge = ForgeWorld(self)
        forge.answer_in_process(forge_api)
        register_lock(forge, SHA, {SHA: 12})
        self.read = self.enterContext(mock.patch.object(landing.look_approval, "read_status"))

    def holder(self, *, marked: bool) -> str:
        root = self.run_of("deliver")
        if marked:
            self.call(root, self.run_of("look", parent=root), 1)
        land = self.run_of("land", parent=root)
        self.call(root, land, 2)
        self.call(land, self.run_of("land-attempt", parent=land))
        return f"host-a/{root.name}"

    def held(self, holder: str) -> tuple[int, dict]:
        return lock_main(self, "held", "--repo", SLUG, "--integration-branch", "main", "--head", SHA,
                         "--holder", holder, "--issue", str(ISSUE), "--pr", "12")

    def test_held_in_a_marked_delivery_answers_look_when_the_head_needs_a_new_look(self):
        self.read.return_value = {"verdict": "needed", "pr": 12, "head": SHA}
        status, answer = self.held(self.holder(marked=True))
        self.assertEqual((status, answer["verdict"], answer["pr"], answer["head"]), (0, "look", 12, SHA), answer)
        self.assertEqual(answer["lock"]["verdict"], "already_held")
        self.read.assert_called_once_with(SLUG, ISSUE, 12, SHA)

    def test_held_in_a_marked_delivery_merges_an_approved_head(self):
        self.read.return_value = {"verdict": "approved", "pr": 12, "head": SHA}
        status, answer = self.held(self.holder(marked=True))
        self.assertEqual((status, answer["verdict"], answer["pr"], answer["head"]), (0, "held", 12, SHA), answer)

    def test_held_in_a_marked_delivery_refuses_an_unmarked_or_unreadable_look(self):
        for name, effect in (("unmarked", {"return_value": {"verdict": "unmarked"}}),
                             ("error", {"return_value": {"verdict": "error"}}),
                             ("forge", {"side_effect": forge_api.ForgeError("payload_invalid", "no body")})):
            with self.subTest(name):
                self.read.reset_mock(return_value=True, side_effect=True)
                self.read.configure_mock(**effect)
                status, answer = self.held(self.holder(marked=True))
                self.assertEqual((status, answer["verdict"]), (0, "look-refused"), answer)

    def test_held_in_an_unmarked_delivery_reads_no_look(self):
        status, answer = self.held(self.holder(marked=False))
        self.assertEqual((status, answer["verdict"]), (0, "held"), answer)
        self.read.assert_not_called()


class NoDeclaredChecks(FixtureProject):
    """A fixture whose contract declares no required check (the member is absent, never `[]`)."""

    def _draft(self) -> dict:
        draft = super()._draft()
        del draft["bindings"]["vcs"]["merge"]["required_checks"]
        return draft


def check_run(name: str, status: str = "COMPLETED", conclusion: str | None = "SUCCESS") -> dict:
    return {"__typename": "CheckRun", "name": name, "status": status, "conclusion": conclusion}


def stamped(entry: dict, clock: str, workflow: str = "Fixture", started: str | None = None) -> dict:
    """The entry as the rollup carries it: `startedAt` (`clock` on 2026-11-06 unless `started`) and `workflowName`."""
    return {**entry, "startedAt": started or f"2026-11-06T{clock}Z", "workflowName": workflow}


def status_context(name: str, state: str) -> dict:
    return {"__typename": "StatusContext", "context": name, "state": state}


class ChecksTest(unittest.TestCase):
    def read(self, land: LandingWorld, rollup: list, head: str = SHA) -> None:
        land.forge.respond_json("gh", CHECKS_VIEW, {"headRefOid": head, "statusCheckRollup": rollup})

    def checks(self, land: LandingWorld) -> tuple[int, dict]:
        args = ("checks", "--repo-root", str(land.fixture.root), "--repo", SLUG, "--pr", "7", "--head", SHA)
        with mock.patch.dict(os.environ, land.env), mock.patch.object(landing, "CHECK_BOUND_SECONDS", 90), \
                mock.patch.object(landing, "sleep"), mock.patch.object(landing, "monotonic", land.clock):
            return lock_main(self, *args)

    def world(self, project: type[FixtureProject] = FixtureProject) -> LandingWorld:
        land = LandingWorld(self, project=project)
        now = [0.0]
        land.clock = lambda: now.__setitem__(0, now[0] + 31) or now[0]  # every read moves a poll on
        return land

    def test_checks_green_only_when_every_declared_check_is_green(self):
        land = self.world()
        rows = (("green", [check_run("Fixture Checks")], "green", None),
                ("missing", [check_run("CI")], "pending", None),
                ("red", [check_run("Fixture Checks", conclusion="FAILURE"), check_run("CI")], "red",
                 ["Fixture Checks"]),
                ("one red of two runs", [check_run("Fixture Checks"),
                                         check_run("Fixture Checks", conclusion="FAILURE")], "red",
                 ["Fixture Checks"]),
                ("re-run green", [stamped(check_run("Fixture Checks", conclusion="FAILURE"), "10:00:00"),
                                  stamped(check_run("Fixture Checks"), "10:05:00")], "green", None),
                ("re-run red", [stamped(check_run("Fixture Checks"), "10:00:00"),
                                stamped(check_run("Fixture Checks", conclusion="FAILURE"), "10:05:00")],
                 "red", ["Fixture Checks"]),
                ("tie stays judged", [stamped(check_run("Fixture Checks", conclusion="FAILURE"), "10:00:00"),
                                      stamped(check_run("Fixture Checks"), "10:00:00")], "red",
                 ["Fixture Checks"]),
                ("another workflow's red stays", [
                    stamped(check_run("Fixture Checks", conclusion="FAILURE"), "10:00:00", "Other"),
                    stamped(check_run("Fixture Checks"), "10:05:00")], "red", ["Fixture Checks"]),
                ("unreadable start stays", [stamped(check_run("Fixture Checks", conclusion="FAILURE"),
                                                    "10:00:00", started="0001-01-01T00:00:00Z"),
                                            stamped(check_run("Fixture Checks"), "10:05:00")], "red",
                 ["Fixture Checks"]),
                ("running", [check_run("Fixture Checks", status="IN_PROGRESS", conclusion=None)], "pending",
                 None),
                ("skipped", [check_run("Fixture Checks", conclusion="SKIPPED")], "green", None))
        for name, rollup, want, failing in rows:
            with self.subTest(name):
                self.read(land, rollup)
                status, answer = self.checks(land)
                self.assertEqual((status, answer["verdict"]), (0, want), answer)
                if failing is not None:
                    self.assertEqual(answer["failing"], failing)

    def test_a_green_answer_names_the_head_it_read(self):
        land = self.world()
        self.read(land, [check_run("Fixture Checks")])
        status, answer = self.checks(land)
        self.assertEqual((status, answer), (0, {"verdict": "green", "head": SHA}))

    def test_checks_with_no_declared_check_need_every_entry_green(self):
        land = self.world(NoDeclaredChecks)
        with mock.patch.dict(os.environ, land.env):
            snapshot = resolve_project.resolve(str(land.fixture.root))
        self.assertNotIn("required_checks", snapshot["bindings"]["vcs"]["merge"])
        rows = (("empty", [], "pending"),
                ("one green", [check_run("CI")], "green"),
                ("green status", [status_context("ci/x", "SUCCESS")], "green"),
                ("one red", [check_run("CI"), status_context("ci/x", "FAILURE")], "red"),
                ("one running", [check_run("CI"), check_run("Lint", status="QUEUED", conclusion=None)],
                 "pending"))
        for name, rollup, want in rows:
            with self.subTest(name):
                self.read(land, rollup)
                status, answer = self.checks(land)
                self.assertEqual((status, answer["verdict"]), (0, want), answer)
        self.read(land, [check_run("CI"), status_context("ci/x", "FAILURE")])
        self.assertEqual(self.checks(land)[1]["failing"], ["ci/x"])

    def test_checks_answers_moved_for_a_rollup_of_another_head(self):
        land = self.world()
        self.read(land, [check_run("Fixture Checks")], head=OTHER)
        status, answer = self.checks(land)
        self.assertEqual((status, answer["verdict"], answer["remote"]), (0, "moved", OTHER), answer)

    def test_checks_polls_a_pending_rollup_until_it_turns_green(self):
        land = self.world()
        self.read(land, [check_run("Fixture Checks", status="IN_PROGRESS", conclusion=None)])
        green = [check_run("Fixture Checks")]
        args = ("checks", "--repo-root", str(land.fixture.root), "--repo", SLUG, "--pr", "7", "--head", SHA)
        with mock.patch.dict(os.environ, land.env), mock.patch.object(landing, "monotonic", land.clock), \
                mock.patch.object(landing, "sleep", lambda _: self.read(land, green)):
            status, answer = lock_main(self, *args)
        self.assertEqual((status, answer["verdict"]), (0, "green"), answer)
        reads = [argv for argv in land.forge.argvs("gh") if argv == CHECKS_VIEW]
        self.assertEqual(len(reads), 2)


class RequiredTest(unittest.TestCase):
    """`required`: the green read by the forge-required checks and their apps (`pr_green_state`)."""

    PULL = f"repos/{SLUG}/pulls/12"

    def world(self, runs: list[dict], *, required: list[tuple[str, int | None]] = (), remote: str = SHA,
              state: str = "open") -> LandingWorld:
        """A forge whose pull request (number 12) is `state`, headed at `remote`, into `main`, with the check
        runs `runs` at SHA; the rulesets of `main` require `required` (context, integration_id) and its classic
        protection answers an empty required list."""
        land = LandingWorld(self)
        respond = land.forge.respond_json
        respond("gh", ["api", self.PULL], {"state": state, "head": {"sha": remote}, "base": {"ref": "main"}})
        respond("gh", ["api", f"repos/{SLUG}/branches/main/protection/required_status_checks"],
                {"checks": [], "contexts": []})
        entries = [{"context": context, **({"integration_id": app} if app is not None else {})}
                   for context, app in required]
        respond("gh", ["api", "--paginate", "--slurp", f"repos/{SLUG}/rules/branches/main?per_page=100"],
                [[{"type": "required_status_checks", "parameters": {"required_status_checks": entries}}]])
        respond("gh", ["api", "--paginate", "--slurp", f"repos/{SLUG}/commits/{SHA}/check-runs?per_page=100"],
                [{"total_count": len(runs), "check_runs": runs}])
        respond("gh", ["api", "--paginate", "--slurp", f"repos/{SLUG}/commits/{SHA}/statuses?per_page=100"],
                [[]])
        return land

    def run_of(self, name: str, conclusion: str = "success", app: int = 15368) -> dict:
        return {"name": name, "status": "completed", "conclusion": conclusion,
                "completed_at": "2026-11-06T10:00:00Z", "app": {"id": app}}

    def required(self, land: LandingWorld, head: str = SHA, bound: int = 0) -> tuple[int, dict]:
        """`required` with a poll bound of `bound` seconds and no real sleep."""
        with mock.patch.object(landing, "CHECK_BOUND_SECONDS", bound), \
                mock.patch.object(landing, "sleep", side_effect=AssertionError("slept")):
            return land.call("required", "--repo", SLUG, "--pr", "12", "--head", head)

    def test_required_polls_a_pending_read_until_it_turns_green(self):
        """A required check that has not reported yet is waited for on the poll the contract's checks use, so
        a few quick reads never spend the look's pending waits before the forge has posted its first result."""
        land = self.world([self.run_of("Fixture Checks")], required=[("Fixture Checks", None), ("Nix Eval", None)])
        reported = [self.run_of("Fixture Checks"), self.run_of("Nix Eval")]
        slept, now = [], [0.0]

        def sleep(seconds: float) -> None:
            slept.append(seconds)
            now[0] += seconds
            land.forge.respond_json("gh", ["api", "--paginate", "--slurp",
                                           f"repos/{SLUG}/commits/{SHA}/check-runs?per_page=100"],
                                    [{"total_count": 2, "check_runs": reported}])

        with mock.patch.object(landing, "sleep", sleep), mock.patch.object(landing, "monotonic", lambda: now[0]):
            answer = land.call("required", "--repo", SLUG, "--pr", "12", "--head", SHA)
        self.assertEqual(answer, (0, {"verdict": "green"}))
        self.assertEqual(slept, [landing.CHECK_POLL_SECONDS])

    def test_required_answers_pending_when_the_poll_bound_is_spent(self):
        land = self.world([self.run_of("Fixture Checks")], required=[("Fixture Checks", None), ("Nix Eval", None)])
        now = [0.0]
        with mock.patch.object(landing, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds)), \
                mock.patch.object(landing, "monotonic", lambda: now[0]):
            status, answer = land.call("required", "--repo", SLUG, "--pr", "12", "--head", SHA)
        self.assertEqual((status, answer["verdict"], answer["pending"]), (0, "pending", ["Nix Eval"]))
        self.assertGreaterEqual(now[0], landing.CHECK_BOUND_SECONDS)

    def test_required_answers_closed_for_a_pull_request_that_is_no_longer_open(self):
        for state in ("closed", "merged"):
            with self.subTest(state):
                land = self.world([self.run_of("Nix Eval")], required=[("Nix Eval", None)], state=state)
                self.assertEqual(self.required(land), (0, {"verdict": "closed", "state": state}))
                self.assertEqual([argv for argv in land.forge.argvs("gh")
                                  if any("check-runs" in part for part in argv)], [])

    def test_required_answers_closed_before_moved_for_a_closed_pull_request_at_another_head(self):
        land = self.world([], required=[("Nix Eval", None)], remote=OTHER, state="closed")
        self.assertEqual(self.required(land), (0, {"verdict": "closed", "state": "closed"}))

    def test_required_reports_a_pull_request_with_no_state_as_an_error(self):
        land = self.world([], required=[("Nix Eval", None)])
        land.forge.respond_json("gh", ["api", self.PULL], {"head": {"sha": SHA}, "base": {"ref": "main"}})
        status, answer = self.required(land)
        self.assertEqual((status, answer["verdict"], answer["error"]), (1, "error", "payload_invalid"), answer)

    def test_required_is_pending_while_a_forge_required_check_has_not_reported(self):
        """The detail names the check that has not reported, so `pending` lists it."""
        land = self.world([self.run_of("Fixture Checks")], required=[("Fixture Checks", None), ("Nix Eval", None)])
        self.assertEqual(self.required(land), (0, {"verdict": "pending", "pending": ["Nix Eval"]}))

    def test_required_is_pending_when_only_another_apps_run_passed(self):
        land = self.world([self.run_of("Nix Eval", app=999)], required=[("Nix Eval", 15368)])
        self.assertEqual(self.required(land), (0, {"verdict": "pending", "pending": ["Nix Eval"]}))

    def test_required_is_red_and_names_the_failed_check(self):
        land = self.world([self.run_of("Fixture Checks"), self.run_of("Nix Eval", "failure")],
                          required=[("Fixture Checks", None), ("Nix Eval", None)])
        self.assertEqual(self.required(land), (0, {"verdict": "red", "failing": ["Nix Eval"]}))

    def test_required_answers_moved_for_another_head(self):
        land = self.world([], required=[("Nix Eval", None)], remote=OTHER)
        self.assertEqual(self.required(land), (0, {"verdict": "moved", "remote": OTHER}))
        self.assertEqual([argv for argv in land.forge.argvs("gh") if any("check-runs" in part for part in argv)], [])

    def test_required_answers_moved_when_the_pull_request_moves_between_its_two_reads(self):
        """`required` reads the head, then `pr_green_state` reads the pull request again: a head that moved
        in between is `moved`, never a verdict on the checks of a head `--head` does not name."""
        land = self.world([], required=[("Fixture Checks", None), ("Nix Eval", None)])
        land.forge.respond_json("gh", ["api", "--paginate", "--slurp",
                                       f"repos/{SLUG}/commits/{OTHER}/check-runs?per_page=100"],
                                [{"total_count": 2, "check_runs": [self.run_of("Fixture Checks"),
                                                                   self.run_of("Nix Eval")]}])
        land.forge.respond_json("gh", ["api", "--paginate", "--slurp",
                                       f"repos/{SLUG}/commits/{OTHER}/statuses?per_page=100"], [[]])
        real, reads = forge_api.api_get, []

        def moving(path: str, *rest, **keywords):
            if path != self.PULL:
                return real(path, *rest, **keywords)
            reads.append(path)
            return {"state": "open", "head": {"sha": SHA if len(reads) == 1 else OTHER}, "base": {"ref": "main"}}

        with mock.patch.object(forge_api, "api_get", moving):
            answer = self.required(land)
        self.assertEqual(answer, (0, {"verdict": "moved", "remote": OTHER}))
        self.assertEqual(len(reads), 2)

    def test_required_is_green_when_every_required_check_passed(self):
        land = self.world([self.run_of("Fixture Checks"), self.run_of("Nix Eval")],
                          required=[("Fixture Checks", None), ("Nix Eval", 15368)])
        self.assertEqual(self.required(land), (0, {"verdict": "green"}))

    def test_required_reports_a_forge_failure_as_an_error(self):
        land = self.world([])
        land.forge.not_found("gh", ["api", "--paginate", "--slurp",
                                    f"repos/{SLUG}/rules/branches/main?per_page=100"])
        status, answer = self.required(land)
        self.assertEqual((status, answer["verdict"]), (1, "error"), answer)


class PrepareTest(unittest.TestCase):
    def test_prepare_answers_ready_with_the_verified_head_only_for_the_recorded_tree(self):
        land = LandingWorld(self)
        worktree = land.worktree()
        with mock.patch.dict(os.environ, land.env):
            status, verified = verified_tree.run(worktree)
        self.assertEqual((status, verified["verdict"]), (0, "passed"), verified)
        code, ready = land.prepare()
        self.assertEqual((code, ready["verdict"]), (0, "ready"), ready)
        self.assertEqual(ready["head"], land.world.git(worktree, "rev-parse", "HEAD").strip())
        self.assertIs(ready["closes"], True)
        self.assertEqual(ready["body"], "Closes #41. Delivered by the engine.")
        self.assertEqual((ready["integration_branch"], ready["title"]), ("main", "Add a greeting"))
        land.commit(worktree, "more.txt")
        code, moved = land.prepare()
        self.assertEqual((code, moved["verdict"]), (0, "unverified"), moved)

    def test_prepare_is_unverified_for_a_dirty_worktree_of_the_recorded_tree(self):
        land = LandingWorld(self)
        worktree = land.worktree()
        with mock.patch.dict(os.environ, land.env):
            verified_tree.run(worktree)
        tracked = next(iter(land.world.git(worktree, "ls-files").split()))
        with (worktree / tracked).open("a", encoding="utf-8") as handle:
            handle.write("edit\n")
        self.assertEqual(land.prepare()[1]["verdict"], "unverified")

    def test_prepare_is_ready_with_an_untracked_file_the_verified_tree_leaves_out(self):
        land = LandingWorld(self)
        worktree = land.worktree()
        with mock.patch.dict(os.environ, land.env):
            verified_tree.run(worktree)
        (worktree / "stray.txt").write_text("x\n", encoding="utf-8")
        code, answer = land.prepare()
        self.assertEqual((code, answer["verdict"]), (0, "ready"), answer)

    def test_prepare_ignores_git_variables_naming_another_repository(self):
        land = LandingWorld(self)
        worktree = land.worktree()
        land.commit(worktree, "unverified.txt")
        other = land.fixture.root
        with mock.patch.dict(os.environ, land.env):
            tree = verified_tree.current_tree(other)
            record = verified_tree.record_path(other)
        record.write_text(json.dumps({"schema": verified_tree.SCHEMA, "tree": tree,
                                      "verification": ["x"]}) + "\n", encoding="utf-8")
        land.env = {**land.env, "GIT_DIR": str(other / ".git"), "GIT_WORK_TREE": str(other)}
        code, answer = land.prepare()
        self.assertEqual((code, answer["verdict"]), (0, "unverified"), answer)
        self.assertEqual(answer["head"], land.world.git(worktree, "rev-parse", "HEAD").strip())

    def test_the_criteria_close_only_when_every_open_criterion_is_code(self):
        rows = {
            "all code": (criteria("- [ ] [code] a", "- [x] [code] b"), True),
            "code and note": (criteria("- [ ] [code] a", "- [ ] [note] b"), True),
            "one evidence": (criteria("- [ ] [code] a", "- [ ] [evidence] b"), False),
            "one human": (criteria("- [ ] [code] a", "- [ ] [human] b"), False),
            "one untagged": (criteria("- [ ] [code] a", "- [ ] b"), False),
            "star bullet human": (criteria("- [ ] [code] a", "* [ ] [human] b"), False),
            "plus bullet evidence": (criteria("- [ ] [code] a", "+ [ ] [evidence] b"), False),
            "star bullet code": (criteria("* [ ] [code] a", "+ [x] [note] b"), True),
            "no section": ("Intro.\n\n- [ ] [code] a\n", False),
            "no criterion line": (criteria("prose only"), False),
        }
        for name, (body, want) in rows.items():
            with self.subTest(name):
                self.assertIs(landing.criteria_close(body), want)

    def test_the_title_and_body_hold_no_shell_active_character(self):
        land = LandingWorld(self, title="Say \"hi\" to $USER `now`! \\ ok\n  again")
        worktree = land.worktree()
        with mock.patch.dict(os.environ, land.env):
            verified_tree.run(worktree)
        _, ready = land.prepare()
        self.assertEqual(ready["title"], "Say hi to USER now ok again")
        argv = ["gh", "pr", "create", "--repo", SLUG, "--base", "main", "--head", ready["branch"],
                "--title", ready["title"], "--body", ready["body"]]
        self.assertEqual(shlex.split(engine_commands.command_text(argv)), argv)


class PushedTest(unittest.TestCase):
    def test_pushed_compares_origins_branch_with_the_head(self):
        land = LandingWorld(self)
        root = land.fixture.root
        land.world.git(root, "branch", "issue-41-x", "main")
        land.world.git(root, "push", "--quiet", "origin", "issue-41-x")
        head = land.world.git(root, "rev-parse", "issue-41-x").strip()

        def pushed(branch: str, sha: str) -> tuple[int, dict]:
            return land.call("pushed", "--repo-root", str(root), "--branch", branch, "--head", sha)

        self.assertEqual(pushed("issue-41-x", head), (0, {"verdict": "pushed"}))
        remote = land.world.advance(root, "issue-41-x")
        self.assertEqual(pushed("issue-41-x", head), (0, {"verdict": "head-moved", "remote": remote}))
        self.assertEqual(pushed("issue-41-absent", head), (0, {"verdict": "absent"}))


class PullTest(unittest.TestCase):
    def test_pull_finds_the_one_open_pull_request_into_the_integration_branch(self):
        forge = ForgeWorld(self)
        entry = {"number": 7, "headRefOid": SHA, "baseRefName": "main", "url": "https://x/pull/7"}
        args = ("pull", "--repo", SLUG, "--branch", "issue-41-x", "--integration-branch", "main")
        for name, listing, want in (
                ("one", [entry], {"verdict": "open", "pr": 7, "head": SHA, "url": "https://x/pull/7"}),
                ("none", [], {"verdict": "absent"}),
                ("another base", [{**entry, "baseRefName": "release"}], {"verdict": "absent"})):
            with self.subTest(name):
                forge.respond_json("gh", PULL_LIST, listing)
                out = StringIO()
                with redirect_stdout(out):
                    status = landing.main(list(args))
                self.assertEqual((status, json.loads(out.getvalue())), (0, want))
        forge.respond_json("gh", PULL_LIST, [entry, {**entry, "number": 8}])
        out = StringIO()
        with redirect_stdout(out):
            status = landing.main(list(args))
        self.assertEqual((status, json.loads(out.getvalue())["verdict"]), (1, "error"))


class MergedTest(unittest.TestCase):
    def test_merged_reads_the_merge_commit(self):
        forge = ForgeWorld(self)
        args = ("merged", "--repo", SLUG, "--pr", "7", "--head", SHA)
        for name, view, want in (
                ("merged", {"state": "MERGED", "headRefOid": SHA, "mergeCommit": {"oid": OTHER}},
                 {"verdict": "merged", "merge_commit": OTHER, "head": SHA}),
                ("open", {"state": "OPEN", "headRefOid": SHA, "mergeCommit": None},
                 {"verdict": "open", "head": SHA})):
            with self.subTest(name):
                forge.respond_json("gh", PULL_VIEW, view)
                out = StringIO()
                with redirect_stdout(out):
                    status = landing.main(list(args))
                self.assertEqual((status, json.loads(out.getvalue())), (0, want))


class TallyCommandTest(LedgerMaker, unittest.TestCase):
    """`pending`, `red`, `lock-budget` and `sync-fixes` answer from the delivery's run ledger."""

    def world(self) -> tuple[LandingWorld, str, Path]:
        """A landing world, the holder of a delivery two attempts deep and its current attempt run."""
        land = LandingWorld(self)
        self.use_home(Path(land.env["HOME"]))
        return land, *self.holder()

    def holder(self) -> tuple[str, Path]:
        root, _, _, _, current = self.delivery()
        return f"host-a/{root.name}", current

    def test_pending_answers_spent_on_the_third_pending_read_of_the_current_attempt(self):
        land, holder, attempt = self.world()
        self.visit(attempt, "gate", 1, "pending", {"verdict": "pending"})
        self.visit(attempt, "gate", 2, "pending", {"verdict": "pending"})
        self.assertEqual(land.call("pending", "--holder", holder), (0, {"verdict": "wait"}))
        self.visit(attempt, "gate", 3, "pending", {"verdict": "pending"})
        self.assertEqual(land.call("pending", "--holder", holder), (0, {"verdict": "spent"}))

    def test_red_answers_presync_behind_without_the_lock_sync_behind_with_it_and_carries_the_failing_names(self):
        land = LandingWorld(self)
        self.use_home(Path(land.env["HOME"]))
        worktree = land.worktree()
        land.world.advance(land.fixture.root, "main")
        red = {"verdict": "red", "failing": ["Fixture Checks"]}
        for name, held, want in (("without the lock", False, "presync"), ("with the lock", True, "sync")):
            with self.subTest(name):
                root, _, _, _, attempt = self.delivery()
                if held:
                    self.visit(attempt, "lock", 1, "held", {"verdict": "held"})
                self.visit(attempt, "gate", 1, "red", red)
                status, answer = land.call("red", "--holder", f"host-a/{root.name}", "--worktree-path",
                                           str(worktree), "--integration-branch", "main")
                self.assertEqual((status, answer["verdict"]), (0, want), answer)
                self.assertEqual(answer["failing"], ["Fixture Checks"])
                self.assertIs(answer["behind"], True)

    def test_red_answers_fix_with_no_earlier_fix_and_checks_after_one_in_an_earlier_attempt(self):
        land = LandingWorld(self)
        self.use_home(Path(land.env["HOME"]))
        worktree = land.worktree()
        root, _, first, _, attempt = self.delivery()
        self.visit(attempt, "gate", 1, "red", {"verdict": "red", "failing": ["Fixture Checks"]})
        args = ("red", "--holder", f"host-a/{root.name}", "--worktree-path", str(worktree),
                "--integration-branch", "main")
        status, answer = land.call(*args)
        self.assertEqual((status, answer["verdict"], answer["behind"]), (0, "fix", False), answer)
        self.enter(first, "ci-fix")
        self.assertEqual(land.call(*args)[1]["verdict"], "checks")
        self.visit(attempt, "ci-fixed", 1, "unchanged", {})
        self.visit(attempt, "gate", 2, "pending", {"verdict": "pending"})
        self.visit(attempt, "gate", 3, "red", {"verdict": "red", "failing": ["Fixture Checks"]})
        self.assertEqual(land.call(*args)[1]["verdict"], "stale")

    def test_lock_budget_and_sync_fixes_answer_from_the_ledger(self):
        land, holder, attempt = self.world()
        for visit in (1, 2, 3):
            self.visit(attempt, "lock", visit, "contended", {"verdict": "contended", "lock": answer(2)})
        self.assertEqual(land.call("lock-budget", "--holder", holder), (0, {"verdict": "again", "waits": 3}))
        self.visit(attempt, "lock", 4, "contended", {"verdict": "contended", "lock": answer(2)})
        self.assertEqual(land.call("lock-budget", "--holder", holder), (0, {"verdict": "spent", "waits": 4}))
        self.assertEqual(land.call("sync-fixes", "--holder", holder), (0, {"verdict": "fix"}))
        self.enter(attempt, "merge-fix")
        self.assertEqual(land.call("sync-fixes", "--holder", holder), (0, {"verdict": "spent"}))

    def called(self, parent: Path, procedure: str, visit: int) -> Path:
        child = self.run_of(procedure, parent=parent)
        self.call(parent, child, visit)
        return child

    def test_pending_in_a_look_run_counts_clean_stalls_without_reset(self):
        land = LandingWorld(self)
        self.use_home(Path(land.env["HOME"]))
        reads = [("gate", "pending"), ("stalled", "clean"), ("gate", "pending"), ("stalled", "clean"),
                 ("gate", "red"), ("red", "fix"), ("gate", "pending"), ("stalled", "clean")]
        for procedure, want in (("look", "spent"), ("land-attempt", "wait")):
            with self.subTest(procedure):
                root = self.run_of("deliver")
                run = self.called(root, procedure, 1)
                for visit, (step, outcome) in enumerate(reads, 1):
                    self.visit(run, step, visit, outcome, {"verdict": outcome})
                self.assertEqual(land.call("pending", "--holder", f"host-a/{root.name}"),
                                 (0, {"verdict": want}))

    def test_red_answers_checks_after_a_red_check_fix_in_the_look_run(self):
        land = LandingWorld(self)
        self.use_home(Path(land.env["HOME"]))
        worktree = land.worktree()
        root = self.run_of("deliver")
        self.enter(self.called(root, "look", 1), "ci-fix")
        attempt = self.called(root, "land-attempt", 2)
        self.visit(attempt, "gate", 1, "red", {"verdict": "red", "failing": ["Fixture Checks"]})
        status, answer = land.call("red", "--holder", f"host-a/{root.name}", "--worktree-path", str(worktree),
                                   "--integration-branch", "main")
        self.assertEqual((status, answer["verdict"]), (0, "checks"), answer)

    def test_sync_fixes_is_spent_by_a_merge_fix_in_the_look_run(self):
        land = LandingWorld(self)
        self.use_home(Path(land.env["HOME"]))
        root = self.run_of("deliver")
        self.enter(self.called(root, "look", 1), "merge-fix")
        self.called(root, "land-attempt", 2)
        self.assertEqual(land.call("sync-fixes", "--holder", f"host-a/{root.name}"),
                         (0, {"verdict": "spent"}))

    def test_a_holder_without_a_run_is_an_error(self):
        land, _, _ = self.world()
        status, answer = land.call("pending", "--holder", "host-a/9-20261124T090000Z-zzzz")
        self.assertEqual((status, answer["verdict"], answer["error"]), (1, "error", "no_run"))


class ReleaseTest(LedgerMaker, unittest.TestCase):
    """`free` and `release` free the land lock only at a sha the landing's lock steps held."""

    def world(self, lock: str) -> tuple[LandingWorld, str, Path]:
        land = LandingWorld(self)
        self.use_home(Path(land.env["HOME"]))
        register_lock(land.forge, lock, {SHA: 7, OTHER: 8})
        root, _, _, _, attempt = self.delivery()
        self.visit(attempt, "lock", 1, "held", {"verdict": "held", "lock": {"lock_sha": SHA}})
        return land, f"host-a/{root.name}", attempt

    def free(self, land: LandingWorld, holder: str) -> tuple[int, dict]:
        return land.call("free", "--repo", SLUG, "--integration-branch", "main", "--holder", holder)

    def test_free_releases_the_lock_only_at_a_sha_this_landing_held(self):
        land, holder, _ = self.world(SHA)
        status, answer = self.free(land, holder)
        self.assertEqual((status, answer["verdict"]), (0, "released"), answer)
        self.assertNotIn(LOCK_REF, land.forge.refs())
        land, holder, _ = self.world(OTHER)
        status, answer = self.free(land, holder)
        self.assertEqual((status, answer["verdict"]), (0, "released"), answer)
        self.assertEqual(land.forge.refs()[LOCK_REF], OTHER)

    def test_release_answers_the_attempt_end_once_the_lock_is_free(self):
        land, holder, attempt = self.world(SHA)
        items = json.dumps([{"end": "checks", "item": None, "run": attempt.name}])
        status, answer = land.call("release", "--repo-root", str(land.fixture.root), "--issue", str(ISSUE),
                                   "--repo", SLUG, "--holder", holder, "--items", items)
        self.assertEqual((status, answer["verdict"]), (0, "checks"), answer)
        self.assertNotIn(LOCK_REF, land.forge.refs())

    def test_release_passes_awaiting_look_on(self):
        land, holder, attempt = self.world(SHA)
        items = json.dumps([{"end": "awaiting-look", "item": None, "run": attempt.name}])
        status, answer = land.call("release", "--repo-root", str(land.fixture.root), "--issue", str(ISSUE),
                                   "--repo", SLUG, "--holder", holder, "--items", items)
        self.assertEqual((status, answer["verdict"]), (0, "awaiting-look"), answer)
        self.assertNotIn(LOCK_REF, land.forge.refs())

    def test_release_frees_a_lock_an_earlier_attempt_of_the_delivery_held(self):
        land = LandingWorld(self)
        self.use_home(Path(land.env["HOME"]))
        register_lock(land.forge, SHA, {SHA: 7, OTHER: 8})
        root, _, first, _, second = self.delivery()
        self.visit(first, "lock", 1, "held", {"verdict": "held", "lock": {"lock_sha": SHA}})
        items = json.dumps([{"end": "unreleased-lock", "item": None, "run": second.name}])
        status, answer = land.call("release", "--repo-root", str(land.fixture.root), "--issue", str(ISSUE),
                                   "--repo", SLUG, "--holder", f"host-a/{root.name}", "--items", items)
        self.assertEqual((status, answer["verdict"]), (0, "unreleased-lock"), answer)
        self.assertNotIn(LOCK_REF, land.forge.refs())

    def test_a_failed_release_answers_unreleased(self):
        land, holder, attempt = self.world(SHA)
        land.forge.ref_store(SLUG, {LOCK_REF: SHA}, refuse_to=["0" * 40])
        items = json.dumps([{"end": "checks", "item": None, "run": attempt.name}])
        status, answer = land.call("release", "--repo-root", str(land.fixture.root), "--issue", str(ISSUE),
                                   "--repo", SLUG, "--holder", holder, "--items", items)
        self.assertEqual((status, answer["verdict"]), (0, "unreleased"), answer)
        self.assertEqual(land.forge.refs()[LOCK_REF], SHA)


PULL_STATE = ["pr", "view", "12", "--repo", SLUG, "--json", "state,headRefOid"]


class LookedTest(LedgerMaker, unittest.TestCase):
    """`looked` answers from the delivery's look runs, the pull request and the worktree; `pull --holder` stops."""

    def world(self) -> tuple[LandingWorld, Path, str]:
        land = LandingWorld(self)
        self.use_home(Path(land.env["HOME"]))
        worktree = land.worktree()
        return land, worktree, land.world.git(worktree, "rev-parse", "HEAD").strip()

    def delivery(self, *runs: list[tuple[str, str, dict]]) -> str:
        """The holder of a delivery with one look run per list of `(step, outcome, result)` visits."""
        root = self.run_of("deliver")
        for visit, steps in enumerate(runs, 1):
            look = self.run_of("look", parent=root)
            self.call(root, look, visit)
            for at, (step, outcome, result) in enumerate(steps):
                self.visit(look, step, 1 + sum(1 for earlier, _, _ in steps[:at] if earlier == step), outcome, result)
        return f"host-a/{root.name}"

    def looked(self, land: LandingWorld, holder: str) -> tuple[int, dict]:
        return land.call("looked", "--repo-root", str(land.fixture.root), "--issue", str(ISSUE),
                         "--repo", SLUG, "--holder", holder)

    def reads(self, head: str, verdict: str = "needed") -> tuple[list, list]:
        """A look run that opened the pull request numbered 12 at `head` and read the look, then the current run."""
        return ([("opened", "open", {"verdict": "open", "pr": 12, "head": head}),
                 ("answer", verdict, {"verdict": verdict, "pr": 12, "head": head})], [])

    def test_looked_is_open_when_the_look_read_names_the_published_head(self):
        land, worktree, head = self.world()
        land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": head})
        status, answer = self.looked(land, self.delivery(*self.reads(head)))
        self.assertEqual((status, answer["verdict"], answer["pr"], answer["head"]), (0, "open", 12, head), answer)
        self.assertEqual({key: answer[key] for key in ("worktree_path", "integration_branch")},
                         {"worktree_path": str(worktree), "integration_branch": "main"})
        self.assertIn("branch", answer)

    def test_looked_is_first_with_no_look_read_of_the_published_head(self):
        land, _, head = self.world()
        land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": head})
        opened = [("opened", "open", {"verdict": "open", "pr": 12, "head": head})]
        status, answer = self.looked(land, self.delivery(opened, []))
        self.assertEqual((status, answer["verdict"]), (0, "first"), answer)
        self.assertIn("worktree_path", answer)

    def test_looked_is_first_with_no_published_pull_request(self):
        land, _, _ = self.world()
        status, answer = self.looked(land, self.delivery([]))
        self.assertEqual((status, answer["verdict"]), (0, "first"), answer)
        self.assertEqual([argv for argv in land.forge.argvs("gh") if argv == PULL_STATE], [])

    def test_looked_is_moved_for_a_commit_made_after_publishing_before_any_look_read(self):
        """A CI fix whose review stopped the first look leaves a local commit and no look read: a continue must not
        verify and push it."""
        land, worktree, head = self.world()
        local = land.commit(worktree, "fix.txt")
        land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": head})
        opened = [("opened", "open", {"verdict": "open", "pr": 12, "head": head})]
        rejected = [("ci-fixed", "committed", {}), ("ci-review", "findings", {})]
        status, answer = self.looked(land, self.delivery(opened, rejected))
        self.assertEqual((status, answer["verdict"], answer["worktree"], answer["remote"]),
                         (0, "moved", local, head), answer)

    def reviewed_fix(self, land: LandingWorld, worktree: Path, head: str, *after: tuple[str, str, dict],
                     remote: str | None = None) -> tuple[str, dict]:
        """`looked` over a look run that opened `head`, committed a CI fix that its review passed and then `after`."""
        local = land.commit(worktree, "fix.txt")
        land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": remote or head})
        opened = [("opened", "open", {"verdict": "open", "pr": 12, "head": head})]
        fixed = [("ci-fixed", "committed", {}), ("ci-review", "pass", {}), *after]
        status, answer = self.looked(land, self.delivery(opened, fixed))
        self.assertEqual(status, 0, answer)
        return local, answer

    def test_looked_is_first_for_a_reviewed_commit_a_later_stop_kept_from_the_push(self):
        """A CI fix whose review passed and whose reverify then stopped is published by the look run, not stopped
        at `head-moved` on every continue."""
        land, worktree, head = self.world()
        _, answer = self.reviewed_fix(land, worktree, head, ("prepare", "unverified", {}))
        self.assertEqual(answer["verdict"], "first", answer)
        self.assertIn("worktree_path", answer)

    def test_looked_is_first_for_a_reviewed_commit_whose_push_failed(self):
        land, worktree, head = self.world()
        _, answer = self.reviewed_fix(land, worktree, head, ("pushed", "absent", {}))
        self.assertEqual(answer["verdict"], "first", answer)

    def test_looked_is_first_when_the_owner_pushed_the_reviewed_commit(self):
        land, worktree, head = self.world()
        local = land.commit(worktree, "fix.txt")
        land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": local})
        opened = [("opened", "open", {"verdict": "open", "pr": 12, "head": head})]
        fixed = [("ci-fixed", "committed", {}), ("ci-review", "pass", {})]
        status, answer = self.looked(land, self.delivery(opened, fixed))
        self.assertEqual((status, answer["verdict"]), (0, "first"), answer)

    def test_looked_is_first_for_a_reviewed_commit_after_the_owner_was_asked_about_the_published_head(self):
        """An owner fix whose review passed and that a later stop kept from the push, or that the owner pushed,
        follows a look read of the published head: it is published by the look run, never read again as the
        owner's old answer."""
        for name, after, pushed in (("stopped", [("prepare", "unverified", {})], False),
                                    ("push failed", [("pushed", "absent", {})], False),
                                    ("pushed by hand", [], True)):
            with self.subTest(name):
                land, worktree, head = self.world()
                local = land.commit(worktree, "fix.txt")
                land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": local if pushed else head})
                read, current = self.reads(head)
                fixed = read + [("owner-fixed", "committed", {}), ("owner-review", "pass", {}),
                                ("owner-graded", "clear", {}), *after]
                status, answer = self.looked(land, self.delivery(fixed, current))
                self.assertEqual((status, answer["verdict"]), (0, "first"), answer)

    def test_looked_is_moved_for_a_commit_a_fix_left_that_no_review_passed(self):
        """A fix that stops untested, not done or silent may have committed: no review passed that commit, so a
        continue never answers first for it, whether or not the owner was asked about the published head."""
        for outcome in ("untested", "not-done", "silent"):
            for step, asked in (("ci-fixed", False), ("owner-fixed", True)):
                with self.subTest(outcome=outcome, step=step):
                    land, worktree, head = self.world()
                    local = land.commit(worktree, "fix.txt")
                    land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": head})
                    if asked:
                        read, current = self.reads(head)
                        holder = self.delivery(read + [(step, outcome, {})], current)
                    else:
                        opened = [("opened", "open", {"verdict": "open", "pr": 12, "head": head})]
                        holder = self.delivery(opened, [(step, outcome, {})])
                    status, answer = self.looked(land, holder)
                    self.assertEqual((status, answer["verdict"], answer["worktree"], answer["remote"]),
                                     (0, "moved", local, head), answer)

    def test_looked_is_moved_for_a_commit_a_land_attempt_merge_fix_left_untested(self):
        land, worktree, head = self.world()
        local = land.commit(worktree, "fix.txt")
        land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": head})
        root = self.run_of("deliver")
        look, attempt = self.run_of("look", parent=root), self.run_of("land-attempt", parent=root)
        self.call(root, look, 1)
        self.call(root, attempt, 2)
        self.visit(look, "opened", 1, "open", {"verdict": "open", "pr": 12, "head": head})
        self.visit(attempt, "merge-fixed", 1, "untested", {})
        status, answer = self.looked(land, f"host-a/{root.name}")
        self.assertEqual((status, answer["verdict"], answer["worktree"]), (0, "moved", local), answer)

    def test_looked_is_first_for_a_commit_a_reviewed_retry_replaced_after_an_untested_fix(self):
        land, worktree, head = self.world()
        land.commit(worktree, "fix.txt")
        land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": head})
        read, current = self.reads(head)
        fixed = read + [("owner-fixed", "untested", {}), ("owner-fixed", "committed", {}),
                        ("owner-review", "pass", {}), ("owner-graded", "clear", {})]
        status, answer = self.looked(land, self.delivery(fixed, current))
        self.assertEqual((status, answer["verdict"]), (0, "first"), answer)

    def test_looked_is_moved_for_a_reviewed_commit_when_the_remote_is_a_third_head(self):
        land, worktree, head = self.world()
        local, answer = self.reviewed_fix(land, worktree, head, remote=OTHER)
        self.assertEqual((answer["verdict"], answer["remote"], answer["worktree"]), ("moved", OTHER, local), answer)

    def test_looked_is_moved_for_a_rejected_commit_the_owner_pushed(self):
        land, worktree, head = self.world()
        local = land.commit(worktree, "fix.txt")
        land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": local})
        opened = [("opened", "open", {"verdict": "open", "pr": 12, "head": head})]
        rejected = [("ci-fixed", "committed", {}), ("ci-review", "findings", {})]
        status, answer = self.looked(land, self.delivery(opened, rejected))
        self.assertEqual((status, answer["verdict"], answer["remote"], answer["worktree"]),
                         (0, "moved", local, local), answer)

    def test_looked_is_moved_for_a_rejected_commit_a_passing_verify_run_followed(self):
        """A verify run that passes does not review a CI fix whose review stopped the look."""
        land, worktree, head = self.world()
        local = land.commit(worktree, "fix.txt")
        land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": head})
        root = self.run_of("deliver")
        look, verify = self.run_of("look", parent=root), self.run_of("verify", parent=root)
        self.call(root, look, 1)
        self.call(root, verify, 2)
        self.visit(look, "opened", 1, "open", {"verdict": "open", "pr": 12, "head": head})
        self.visit(look, "ci-fixed", 1, "committed", {})
        self.visit(look, "ci-review", 1, "findings", {})
        self.visit(verify, "round", 1, "passed", {})
        status, answer = self.looked(land, f"host-a/{root.name}")
        self.assertEqual((status, answer["verdict"], answer["worktree"]), (0, "moved", local), answer)

    def test_looked_is_moved_for_an_unreviewed_verify_fix_and_first_once_a_round_passed(self):
        land, worktree, head = self.world()
        land.commit(worktree, "fix.txt")
        land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": head})
        for later, want in (([], "moved"), ([("round", "passed", {})], "first")):
            with self.subTest(want):
                root = self.run_of("deliver")
                look, verify = self.run_of("look", parent=root), self.run_of("verify", parent=root)
                self.call(root, look, 1)
                self.call(root, verify, 2)
                self.visit(look, "opened", 1, "open", {"verdict": "open", "pr": 12, "head": head})
                self.visit(verify, "fixed", 1, "done", {})
                for step, outcome, result in later:
                    self.visit(verify, step, 1, outcome, result)
                self.assertEqual(self.looked(land, f"host-a/{root.name}")[1]["verdict"], want)

    def test_looked_ignores_an_error_read(self):
        land, _, head = self.world()
        land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": head})
        status, answer = self.looked(land, self.delivery(*self.reads(head, "error")))
        self.assertEqual((status, answer["verdict"]), (0, "first"), answer)

    def test_looked_is_closed_when_the_recorded_pull_request_is_not_open(self):
        land, _, head = self.world()
        land.forge.respond_json("gh", PULL_STATE, {"state": "CLOSED", "headRefOid": head})
        status, answer = self.looked(land, self.delivery(*self.reads(head)))
        self.assertEqual((status, answer), (0, {"verdict": "closed", "pr": 12, "state": "CLOSED"}))

    def test_looked_is_moved_when_the_remote_head_moved(self):
        land, _, head = self.world()
        land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": OTHER})
        status, answer = self.looked(land, self.delivery(*self.reads(head)))
        self.assertEqual((status, answer["verdict"], answer["remote"], answer["head"]), (0, "moved", OTHER, head))
        self.assertEqual((answer["worktree"], answer["dirty"]), (head, False))

    def test_looked_is_moved_for_an_unpublished_commit(self):
        land, worktree, head = self.world()
        local = land.commit(worktree, "local.txt")
        land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": head})
        read, current = self.reads(head)
        status, answer = self.looked(land, self.delivery(read + [("owner-fixed", "committed", {})], current))
        self.assertEqual((status, answer["verdict"], answer["worktree"], answer["remote"]),
                         (0, "moved", local, head), answer)

    def test_looked_is_moved_for_a_dirty_worktree(self):
        land, worktree, head = self.world()
        tracked = next(iter(land.world.git(worktree, "ls-files").split()))
        with (worktree / tracked).open("a", encoding="utf-8") as handle:
            handle.write("edit\n")
        land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": head})
        status, answer = self.looked(land, self.delivery(*self.reads(head)))
        self.assertEqual((status, answer["verdict"], answer["dirty"], answer["worktree"]),
                         (0, "moved", True, head), answer)

    def test_looked_is_first_when_a_newer_head_was_published(self):
        land, worktree, head = self.world()
        newer = land.commit(worktree, "newer.txt")
        land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": newer})
        published = [("opened", "open", {"verdict": "open", "pr": 12, "head": newer})]
        reads, current = self.reads(head)
        status, answer = self.looked(land, self.delivery(reads, published, current))
        self.assertEqual((status, answer["verdict"]), (0, "first"), answer)
        self.assertIn("worktree_path", answer)

    def test_looked_is_first_when_the_last_look_read_is_a_land_attempts_look(self):
        """A head that moved inside a land attempt was never verified or read for its required checks: the look
        run takes its first path (`prepare`, `reverify`, the checks) before the owner is asked about it."""
        land, _, head = self.world()
        land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": head})
        root = self.run_of("deliver")
        look, landing_run = self.run_of("look", parent=root), self.run_of("land", parent=root)
        self.call(root, look, 1)
        self.call(root, landing_run, 2)
        attempt = self.run_of("land-attempt", parent=landing_run)
        self.call(landing_run, attempt)
        self.visit(look, "opened", 1, "open", {"verdict": "open", "pr": 12, "head": head})
        self.visit(look, "answer", 1, "approved", {"verdict": "approved", "pr": 12, "head": head})
        self.visit(attempt, "recheck", 1, "look", {"verdict": "look", "pr": 12, "head": head})
        status, answer = self.looked(land, f"host-a/{root.name}")
        self.assertEqual((status, answer["verdict"]), (0, "first"), answer)
        self.assertIn("worktree_path", answer)

    def test_looked_stops_a_land_attempts_look_whose_pull_request_closed_or_moved(self):
        land, _, head = self.world()
        root = self.run_of("deliver")
        look, landing_run = self.run_of("look", parent=root), self.run_of("land", parent=root)
        self.call(root, look, 1)
        self.call(root, landing_run, 2)
        attempt = self.run_of("land-attempt", parent=landing_run)
        self.call(landing_run, attempt)
        self.visit(look, "opened", 1, "open", {"verdict": "open", "pr": 12, "head": head})
        self.visit(attempt, "recheck", 1, "look", {"verdict": "look", "pr": 12, "head": head})
        for state, remote, want in (("CLOSED", head, "closed"), ("OPEN", OTHER, "moved")):
            with self.subTest(want):
                land.forge.respond_json("gh", PULL_STATE, {"state": state, "headRefOid": remote})
                self.assertEqual(self.looked(land, f"host-a/{root.name}")[1]["verdict"], want)

    def test_pull_with_a_holder_is_closed_after_the_deliverys_pull_request_closed(self):
        land, _, head = self.world()
        land.forge.respond_json("gh", PULL_LIST, [])
        holder = self.delivery([("opened", "open", {"verdict": "open", "pr": 12, "head": head})], [])
        args = ("pull", "--repo", SLUG, "--branch", "issue-41-x", "--integration-branch", "main")
        self.assertEqual(land.call(*args, "--holder", holder), (0, {"verdict": "closed", "pr": 12}))
        self.assertEqual(land.call(*args), (0, {"verdict": "absent"}))
        self.assertEqual(land.call(*args, "--holder", self.delivery([])), (0, {"verdict": "absent"}))

    def test_a_later_opened_answer_without_a_pull_request_does_not_hide_the_opened_one(self):
        land, _, head = self.world()
        land.forge.respond_json("gh", PULL_LIST, [])
        land.forge.respond_json("gh", PULL_STATE, {"state": "CLOSED", "headRefOid": head})
        holder = self.delivery([("opened", "open", {"verdict": "open", "pr": 12, "head": head})],
                               [("opened", "error", {"verdict": "error", "code": "gh_failed"})],
                               [("opened", "absent", {"verdict": "absent"})], [])
        args = ("pull", "--repo", SLUG, "--branch", "issue-41-x", "--integration-branch", "main")
        self.assertEqual(land.call(*args, "--holder", holder), (0, {"verdict": "closed", "pr": 12}))
        status, answer = self.looked(land, holder)
        self.assertEqual((status, answer), (0, {"verdict": "closed", "pr": 12, "state": "CLOSED"}))
        reads = [("answer", "needed", {"verdict": "needed", "pr": 12, "head": head})]
        status, answer = self.looked(land, self.delivery(
            [("opened", "open", {"verdict": "open", "pr": 12, "head": head}), *reads],
            [("opened", "error", {"verdict": "error", "code": "gh_failed"})], []))
        self.assertEqual((status, answer), (0, {"verdict": "closed", "pr": 12, "state": "CLOSED"}))


def publish(land: LandingWorld, name: str, text: str) -> str:
    """Push a commit of `name` holding `text` onto origin's `main` from another clone; return its id."""
    git = land.world.git
    bare = git(land.fixture.root, "remote", "get-url", "origin").strip()
    other = land.world.tmp / f"publisher-{len(os.listdir(land.world.tmp))}"
    git(land.world.tmp, "clone", "--quiet", "--branch", "main", bare, str(other))
    (other / name).parent.mkdir(parents=True, exist_ok=True)
    (other / name).write_text(text, encoding="utf-8")
    git(other, "add", name)
    git(other, "commit", "--quiet", "-m", f"publish {name}")
    git(other, "push", "--quiet", "origin", "HEAD:refs/heads/main")
    return git(other, "rev-parse", "HEAD").strip()


def commit_text(land: LandingWorld, root: Path, name: str, text: str) -> str:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text, encoding="utf-8")
    land.world.git(root, "add", name)
    land.world.git(root, "commit", "--quiet", "-m", f"commit {name}")
    return land.world.git(root, "rev-parse", "HEAD").strip()


class HeadTest(unittest.TestCase):
    def test_head_answers_clean_for_an_untracked_file_and_dirty_for_a_tracked_edit(self):
        land = LandingWorld(self)
        worktree = land.worktree()
        head = land.world.git(worktree, "rev-parse", "HEAD").strip()
        args = ("head", "--worktree-path", str(worktree))
        self.assertEqual(land.call(*args), (0, {"verdict": "clean", "head": head}))
        (worktree / "stray.txt").write_text("x\n", encoding="utf-8")
        self.assertEqual(land.call(*args), (0, {"verdict": "clean", "head": head}))
        tracked = next(iter(land.world.git(worktree, "ls-files").split()))
        with (worktree / tracked).open("a", encoding="utf-8") as handle:
            handle.write("edit\n")
        self.assertEqual(land.call(*args), (0, {"verdict": "dirty", "head": head}))


class ProbeTest(unittest.TestCase):
    def probe(self, land: LandingWorld, worktree: Path, branch: str = "main") -> tuple[int, dict]:
        return land.call("probe", "--worktree-path", str(worktree), "--integration-branch", branch)

    def test_probe_answers_conflicted_with_the_files_when_the_base_changed_the_same_lines(self):
        land = LandingWorld(self)
        worktree = land.worktree()
        commit_text(land, worktree, "fixture/farewell.py", "one\n")
        publish(land, "fixture/farewell.py", "two\n")
        status, answer = self.probe(land, worktree)
        self.assertEqual((status, answer), (0, {"verdict": "conflicted", "files": ["fixture/farewell.py"]}))
        self.assertEqual(land.world.git(worktree, "status", "--porcelain"), "")

    def test_probe_answers_clean_when_up_to_date_and_behind_when_main_moved_without_a_conflict(self):
        land = LandingWorld(self)
        worktree = land.worktree()
        commit_text(land, worktree, "mine.txt", "mine\n")
        self.assertEqual(self.probe(land, worktree), (0, {"verdict": "clean", "files": []}))
        publish(land, "theirs.txt", "theirs\n")
        self.assertEqual(self.probe(land, worktree), (0, {"verdict": "behind", "files": []}))
        self.assertEqual(land.world.git(worktree, "status", "--porcelain"), "")

    def test_probe_answers_error_for_a_missing_integration_branch(self):
        land = LandingWorld(self)
        status, answer = self.probe(land, land.worktree(), "absent")
        self.assertEqual((status, answer["verdict"], answer["error"]), (1, "error", "probe_failed"), answer)


class FreshTest(LedgerMaker, unittest.TestCase):
    """`fresh` is `probe` plus the comparison of what `main` moved with what the change touched."""

    RULES = {"build_when": [], "covers": {"fixture/greet.py": ["checks/check_greet.py"]}, "dotnet_tests": False,
             "pairs": {}, "source_roots": [], "suite_file": "suite.just"}
    SUITE = "agent-workflow-tests *args:\n  runner {{args}} \\\n    checks/check_greet.py\n"
    VIEW = ["pr", "view", "7", "--repo", SLUG, "--json", "mergeStateStatus"]

    def world(self, rules: dict | None = None) -> tuple[LandingWorld, Path, str]:
        """A world whose branch changed `fixture/greet.py`, the worktree, and a holder that recorded `rules`."""
        land = LandingWorld(self)
        self.use_home(Path(land.env["HOME"]))
        worktree = land.worktree()
        commit_text(land, worktree, "suite.just", self.SUITE)
        commit_text(land, worktree, "fixture/greet.py", "GREET = 1\n")
        root = self.delivery()[0]
        if rules is not None:
            result = {"verdict": "passed", "results": [{"id": "lint", "status": "pass"},
                                                       {"id": "test-touched", "selection": {"rules": rules}}]}
            self.visit(root, "checks", 1, "passed", result)
        return land, worktree, f"host-a/{root.name}"

    def fresh(self, land: LandingWorld, worktree: Path, holder: str) -> tuple[int, dict]:
        return land.call("fresh", "--worktree-path", str(worktree), "--integration-branch", "main", "--repo", SLUG,
                         "--pr", "7", "--holder", holder)

    def test_fresh_answers_probes_clean_and_conflicted_verdicts_and_never_reads_the_merge_state(self):
        land, worktree, holder = self.world(self.RULES)
        self.assertEqual(self.fresh(land, worktree, holder), (0, {"verdict": "clean", "files": []}))
        commit_text(land, worktree, "fixture/farewell.py", "one\n")
        publish(land, "fixture/farewell.py", "two\n")
        self.assertEqual(self.fresh(land, worktree, holder),
                         (0, {"verdict": "conflicted", "files": ["fixture/farewell.py"]}))

    def test_a_behind_branch_with_no_recorded_rules_answers_behind_without_reading_the_merge_state(self):
        land, worktree, holder = self.world(None)
        publish(land, "notes.txt", "x\n")
        self.assertEqual(self.fresh(land, worktree, holder),
                         (0, {"verdict": "behind", "files": [], "overlap": [], "moved": []}))

    def test_main_moving_an_unrelated_file_is_forced_under_behind_and_disjoint_under_a_state_that_allows_the_merge(self):
        land, worktree, holder = self.world(self.RULES)
        publish(land, "notes.txt", "x\n")
        for state, want in (("BEHIND", "forced"), ("CLEAN", "disjoint"), ("UNSTABLE", "disjoint"),
                            ("HAS_HOOKS", "disjoint"), ("BLOCKED", "behind"), ("UNKNOWN", "behind")):
            with self.subTest(state):
                land.forge.respond_json("gh", self.VIEW, {"mergeStateStatus": state})
                status, answer = self.fresh(land, worktree, holder)
                self.assertEqual((status, answer["verdict"]), (0, want), answer)
                self.assertEqual((answer["overlap"], answer["moved"]), ([], ["notes.txt"]))
        land.forge.respond_json("gh", self.VIEW, {"mergeStateStatus": "BEHIND"})
        self.assertEqual(self.fresh(land, worktree, holder)[1]["rule"], "required_status_checks.strict")

    def test_main_moving_a_test_the_change_selects_is_behind_with_the_overlap_whatever_the_merge_state(self):
        land, worktree, holder = self.world(self.RULES)
        publish(land, "checks/check_greet.py", "import unittest\n")
        land.forge.respond_json("gh", self.VIEW, {"mergeStateStatus": "CLEAN"})
        status, answer = self.fresh(land, worktree, holder)
        self.assertEqual((status, answer["verdict"], answer["overlap"]), (0, "behind", ["checks/check_greet.py"]), answer)

    def test_a_caller_git_dir_does_not_redirect_the_comparison_to_another_repository(self):
        land, worktree, holder = self.world(self.RULES)
        publish(land, "checks/check_greet.py", "import unittest\n")
        land.forge.respond_json("gh", self.VIEW, {"mergeStateStatus": "CLEAN"})
        other = land.world.tmp / "other-repository"
        land.world.git(land.world.tmp, "init", "--quiet", str(other))
        with mock.patch.dict(os.environ, {"GIT_DIR": str(other / ".git")}):
            status, answer = self.fresh(land, worktree, holder)
        self.assertEqual((status, answer["verdict"], answer["overlap"]), (0, "behind", ["checks/check_greet.py"]), answer)

    def test_a_suite_file_that_cannot_be_read_is_a_compare_failed_error(self):
        land, worktree, holder = self.world({**self.RULES, "suite_file": "absent.just"})
        publish(land, "notes.txt", "x\n")
        status, answer = self.fresh(land, worktree, holder)
        self.assertEqual((status, answer["verdict"], answer["error"]), (1, "error", "compare_failed"), answer)

    def test_a_merge_state_that_is_not_a_string_is_an_error(self):
        land, worktree, holder = self.world(self.RULES)
        publish(land, "notes.txt", "x\n")
        land.forge.respond_json("gh", self.VIEW, {})
        status, answer = self.fresh(land, worktree, holder)
        self.assertEqual((status, answer["verdict"]), (1, "error"), answer)


class ForcedWaitTest(LedgerMaker, unittest.TestCase):
    """`forced-wait` pairs each forced `fresh` result with the first green check stored after it."""

    def world(self) -> tuple[LandingWorld, str, Path]:
        land = LandingWorld(self)
        self.use_home(Path(land.env["HOME"]))
        root, _, a1, _, a2 = self.delivery()
        self.attempts = (a1, a2)
        return land, f"host-a/{root.name}", a1

    def stamp(self, run: Path, step: str, visit: int, outcome: str, at: str, result: dict | None = None) -> None:
        self.enter(run, step, visit)
        engine_ledger.store_result(run, step=step, visit=visit, result=result or {"verdict": outcome}, at=at,
                                   wall_seconds=0, turns=0, tokens=dict(ZERO_TOKENS), spend_usd=0)
        engine_ledger.append_event(run, {"event": "outcome_graded", "at": at, "step": step, "visit": visit,
                                         "outcome": outcome})

    def test_a_forced_fresh_result_is_paired_with_the_next_green_check_across_attempts(self):
        land, holder, first = self.world()
        second = self.attempts[1]
        self.stamp(first, "gate", 1, "green", "2026-11-24T09:00:00Z")
        self.stamp(first, "fresh", 1, "forced", "2026-11-24T09:01:00Z",
                   {"verdict": "forced", "rule": "required_status_checks.strict"})
        self.stamp(first, "gate", 2, "pending", "2026-11-24T09:02:00Z")
        self.stamp(second, "retake", 1, "green", "2026-11-24T09:04:30Z")
        status, got = land.call("forced-wait", "--holder", holder)
        self.assertEqual((status, got["verdict"]), (0, "forced"), got)
        self.assertEqual(got["waits"], [{"rule": "required_status_checks.strict", "minutes": 3.5,
                                         "since": "2026-11-24T09:01:00Z", "until": "2026-11-24T09:04:30Z"}])
        for part in ("up-to-date rule", "required_status_checks.strict", "3.5 minutes", "merge queue",
                     "project lead and owner"):
            self.assertIn(part, got["report"])

    def test_a_green_check_of_the_head_the_forced_result_was_read_at_does_not_close_the_wait(self):
        land, holder, first = self.world()
        second = self.attempts[1]
        self.stamp(first, "expect", 1, "clean", "2026-11-24T09:00:00Z", {"verdict": "clean", "head": "a" * 40})
        self.stamp(first, "fresh", 1, "forced", "2026-11-24T09:01:00Z",
                   {"verdict": "forced", "rule": "required_status_checks.strict"})
        self.stamp(second, "expect", 1, "clean", "2026-11-24T09:02:00Z", {"verdict": "clean", "head": "a" * 40})
        self.stamp(second, "gate", 1, "green", "2026-11-24T09:03:00Z", {"verdict": "green", "head": "a" * 40})
        self.stamp(second, "expect", 2, "clean", "2026-11-24T09:08:00Z", {"verdict": "clean", "head": "b" * 40})
        self.stamp(second, "gate", 2, "green", "2026-11-24T09:10:00Z", {"verdict": "green", "head": "b" * 40})
        status, got = land.call("forced-wait", "--holder", holder)
        self.assertEqual((status, got["verdict"]), (0, "forced"), got)
        self.assertEqual(got["waits"], [{"rule": "required_status_checks.strict", "minutes": 9.0,
                                         "since": "2026-11-24T09:01:00Z", "until": "2026-11-24T09:10:00Z"}])

    def test_a_merge_refused_for_being_behind_after_a_fresh_that_let_it_through_is_a_forced_wait(self):
        land, holder, first = self.world()
        self.stamp(first, "fresh", 1, "disjoint", "2026-11-24T09:00:00Z")
        self.stamp(first, "merge-state", 1, "behind", "2026-11-24T09:01:00Z", {"verdict": "behind", "state": "BEHIND"})
        self.stamp(first, "gate", 2, "green", "2026-11-24T09:06:00Z")
        status, got = land.call("forced-wait", "--holder", holder)
        self.assertEqual((status, got["verdict"]), (0, "forced"), got)
        self.assertEqual(got["waits"], [{"rule": "required_status_checks.strict", "minutes": 5.0,
                                         "since": "2026-11-24T09:01:00Z", "until": "2026-11-24T09:06:00Z"}])

    def test_no_forced_result_or_one_with_no_green_check_after_it_is_none(self):
        land, holder, first = self.world()
        self.stamp(first, "fresh", 1, "disjoint", "2026-11-24T09:01:00Z")
        self.stamp(first, "gate", 1, "green", "2026-11-24T09:02:00Z")
        self.assertEqual(land.call("forced-wait", "--holder", holder), (0, {"verdict": "none", "waits": []}))
        self.stamp(first, "fresh", 2, "forced", "2026-11-24T09:03:00Z")
        self.stamp(first, "gate", 2, "red", "2026-11-24T09:04:00Z")
        self.assertEqual(land.call("forced-wait", "--holder", holder), (0, {"verdict": "none", "waits": []}))

    def test_a_holder_with_no_run_is_an_error(self):
        land, _, _ = self.world()
        status, got = land.call("forced-wait", "--holder", "host-a/missing")
        self.assertEqual((status, got["verdict"]), (1, "error"), got)


class MergeOfTest(unittest.TestCase):
    def merge_of(self, land: LandingWorld, worktree: Path) -> tuple[int, dict]:
        return land.call("merge-of", "--worktree-path", str(worktree), "--integration-branch", "main")

    def moved(self, land: LandingWorld) -> Path:
        """A worktree with one commit of its own and a fetched `origin/main` that moved on."""
        worktree = land.worktree()
        commit_text(land, worktree, "mine.txt", "mine\n")
        publish(land, "theirs.txt", "theirs\n")
        land.world.git(worktree, "fetch", "--quiet", "origin")
        return worktree

    def head(self, land: LandingWorld, worktree: Path) -> str:
        return land.world.git(worktree, "rev-parse", "HEAD").strip()

    def test_a_clean_merge_of_main_at_head_answers_clean(self):
        land = LandingWorld(self)
        worktree = self.moved(land)
        land.world.git(worktree, "merge", "--quiet", "--no-edit", "origin/main")
        head = self.head(land, worktree)
        self.assertEqual(self.merge_of(land, worktree), (0, {"verdict": "clean", "merge_commit": head, "head": head}))

    def test_a_conflicted_merge_answers_review_with_its_merge_commit(self):
        land = LandingWorld(self)
        worktree = land.worktree()
        commit_text(land, worktree, "fixture/farewell.py", "one\n")
        publish(land, "fixture/farewell.py", "two\n")
        land.world.git(worktree, "fetch", "--quiet", "origin")
        with self.assertRaises(Exception):
            land.world.git(worktree, "merge", "--no-edit", "origin/main")
        commit_text(land, worktree, "fixture/farewell.py", "resolved\n")
        head = self.head(land, worktree)
        self.assertEqual(self.merge_of(land, worktree), (0, {"verdict": "review", "merge_commit": head, "head": head}))

    def test_an_evil_merge_answers_review(self):
        land = LandingWorld(self)
        worktree = self.moved(land)
        land.world.git(worktree, "merge", "--quiet", "--no-commit", "--no-ff", "origin/main")
        commit_text(land, worktree, "extra.txt", "snuck in\n")
        head = self.head(land, worktree)
        self.assertEqual(self.merge_of(land, worktree), (0, {"verdict": "review", "merge_commit": head, "head": head}))

    def test_plain_commits_on_top_of_the_merge_answer_review_with_the_head(self):
        land = LandingWorld(self)
        worktree = self.moved(land)
        land.world.git(worktree, "merge", "--quiet", "--no-edit", "origin/main")
        merge = self.head(land, worktree)
        top = commit_text(land, worktree, "more.txt", "more\n")
        self.assertEqual(self.merge_of(land, worktree), (0, {"verdict": "review", "merge_commit": merge, "head": top}))

    def test_a_head_with_no_merge_of_the_moved_main_answers_none(self):
        land = LandingWorld(self)
        worktree = self.moved(land)
        head = self.head(land, worktree)
        self.assertEqual(self.merge_of(land, worktree), (0, {"verdict": "none", "merge_commit": "", "head": head}))
        land.world.git(worktree, "merge", "--quiet", "--no-edit", "origin/main")
        publish(land, "later.txt", "later\n")
        land.world.git(worktree, "fetch", "--quiet", "origin")
        verdict = self.merge_of(land, worktree)[1]
        self.assertEqual((verdict["verdict"], verdict["merge_commit"]), ("none", ""))


class FixedTest(unittest.TestCase):
    def test_each_reply_reads_its_verdict(self):
        tests = json.dumps(["python3 -m unittest"])
        rows = (("committed", "done", SHA, OTHER, tests, "", "committed"),
                ("committed with no test", "done", SHA, OTHER, "[]", "", "untested"),
                ("committed with tests not json", "done", SHA, OTHER, "not json", "", "untested"),
                ("committed with tests not strings", "done", SHA, OTHER, "[1]", "", "untested"),
                ("committed with a blank test", "done", SHA, OTHER, '[""]', "", "untested"),
                ("committed with only blank tests", "done", SHA, OTHER, '["  ", "\\t"]', "", "untested"),
                ("committed with one test among others", "done", SHA, OTHER, '["cmd", 1]', "", "committed"),
                ("committed with a blank and a real test", "done", SHA, OTHER, '["", "cmd"]', "", "committed"),
                ("untested before not-done", "blocked", SHA, OTHER, "[]", "", "untested"),
                ("blocked", "blocked", SHA, OTHER, tests, "", "not-done"),
                ("started elsewhere", "done", OTHER, SHA, tests, "", "not-done"),
                ("no commit", "done", SHA, "", tests, "", "not-done"),
                ("unchanged", "done", SHA, SHA, "[]", "already fine", "unchanged"),
                ("silent", "done", SHA, SHA, "[]", "  ", "silent"))
        for name, status, start, commit, given, notes, want in rows:
            with self.subTest(name):
                answer = lock_main(self, "fixed", "--status", status, "--start-head", start, "--commit", commit,
                                   "--tests", given, "--notes", notes, "--head", SHA)
                self.assertEqual(answer, (0, {"verdict": want}))


class FixedOneCommitTest(unittest.TestCase):
    """`fixed --worktree-path`: a reported commit must be the worktree's tip with the head as its sole parent."""

    def fixed(self, land: LandingWorld, worktree: Path, start: str, commit: str) -> dict:
        status, answer = land.call("fixed", "--status", "done", "--start-head", start, "--commit", commit,
                                   "--tests", json.dumps(["python3 -m unittest"]), "--notes", "n",
                                   "--head", start, "--worktree-path", str(worktree))
        self.assertEqual(status, 0, answer)
        return answer

    def test_a_fix_is_committed_only_when_it_is_one_commit_on_the_head_and_the_tip(self):
        land = LandingWorld(self)
        worktree = land.worktree()
        head = land.world.git(worktree, "rev-parse", "HEAD").strip()
        first = land.commit(worktree, "one.txt")
        self.assertEqual(self.fixed(land, worktree, head, first), {"verdict": "committed"})
        second = land.commit(worktree, "two.txt")
        self.assertEqual(self.fixed(land, worktree, head, second), {"verdict": "not-done"})
        self.assertEqual(self.fixed(land, worktree, head, first), {"verdict": "not-done"})
        self.assertEqual(self.fixed(land, worktree, head, "f" * 40), {"verdict": "not-done"})

    def test_a_fix_that_is_a_merge_commit_is_not_done(self):
        land = LandingWorld(self)
        worktree = land.worktree()
        head = land.world.git(worktree, "rev-parse", "HEAD").strip()
        land.world.git(worktree, "branch", "side")
        land.world.git(worktree, "checkout", "--quiet", "side")
        land.commit(worktree, "side.txt")
        land.world.git(worktree, "checkout", "--quiet", land.world.git(worktree, "rev-parse", "--abbrev-ref",
                                                                         "@{-1}").strip())
        land.commit(worktree, "main.txt")
        land.world.git(worktree, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "merge", "--quiet",
                       "--no-ff", "-m", "merge", "side")
        merge = land.world.git(worktree, "rev-parse", "HEAD").strip()
        self.assertEqual(self.fixed(land, worktree, head, merge), {"verdict": "not-done"})


class MergeStateTest(unittest.TestCase):
    def test_behind_blocked_and_any_other_state_read_their_verdicts(self):
        forge = ForgeWorld(self)
        view = ["pr", "view", "7", "--repo", SLUG, "--json", "mergeStateStatus"]
        for state, want in (("BEHIND", "behind"), ("BLOCKED", "blocked"), ("CLEAN", "other"), ("UNKNOWN", "other")):
            with self.subTest(state):
                forge.respond_json("gh", view, {"mergeStateStatus": state})
                self.assertEqual(lock_main(self, "merge-state", "--repo", SLUG, "--pr", "7"),
                                 (0, {"verdict": want, "state": state}))
        for name, payload in (("missing", {}), ("not a string", {"mergeStateStatus": 3})):
            with self.subTest(name):
                forge.respond_json("gh", view, payload)
                status, answer = lock_main(self, "merge-state", "--repo", SLUG, "--pr", "7")
                self.assertEqual((status, answer["verdict"]), (1, "error"), answer)


class PrHeadTest(unittest.TestCase):
    def test_pr_head_compares_the_pull_requests_head_with_the_expected_one(self):
        forge = ForgeWorld(self)
        view = ["pr", "view", "7", "--repo", SLUG, "--json", "headRefOid"]
        args = ("pr-head", "--repo", SLUG, "--pr", "7", "--head", SHA)
        forge.respond_json("gh", view, {"headRefOid": SHA})
        self.assertEqual(lock_main(self, *args), (0, {"verdict": "pushed", "remote": SHA}))
        forge.respond_json("gh", view, {"headRefOid": OTHER})
        self.assertEqual(lock_main(self, *args), (0, {"verdict": "head-moved", "remote": OTHER}))
        forge.respond_json("gh", view, {})
        status, answer = lock_main(self, *args)
        self.assertEqual((status, answer["verdict"]), (1, "error"), answer)


class FakeClock:
    """`monotonic` and `sleep` for forge_land_lock; `on_sleep(elapsed)` runs after each sleep."""

    def __init__(self, on_sleep=None):
        self.start = self.now = 1000.0
        self.on_sleep = on_sleep

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        if self.on_sleep:
            self.on_sleep(self.now - self.start)


class LockClockTest(LedgerMaker, unittest.TestCase):
    """The lock budget against real lock answers of whole waits on a fake clock. The holder stays live for the
    wait through its beat ref (D11); an unrefreshed lock is taken over by the idle watch (D4)."""

    def arrange(self, on_sleep=None):
        land = LandingWorld(self)
        self.use_home(Path(land.env["HOME"]))
        land.forge.answer_in_process(forge_api)
        register_lock(land.forge, OTHER, {SHA: 7, OTHER: 8})
        land.forge.respond_json("gh", ["api", f"repos/{SLUG}/pulls/8"], {"state": "open"})
        land.env.pop("LANDING_BOUND_SECONDS", None)
        clock = FakeClock(on_sleep)
        for name, value in (("BOUND", 3000), ("FAST_POLL", forge_land_lock.POLL),
                            ("monotonic", clock.monotonic), ("sleep", clock.sleep)):
            patcher = mock.patch.object(forge_land_lock, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        return land

    def lock(self, land: LandingWorld) -> tuple[int, dict]:
        return land.call("lock", "--repo", SLUG, "--integration-branch", "main", "--head", SHA)

    def test_contended_waits_on_a_fake_clock_stop_at_the_six_hour_ceiling(self):
        counter = iter(range(1, 10_000))
        land = self.arrange(lambda elapsed: land.forge.set_ref(
            forge_land_lock.beat_ref("main"), f"{next(counter):040x}"))
        root, _, _, _, attempt = self.delivery()
        holder = f"host-a/{root.name}"
        budget = []

        for i in range(1, 8):
            _, answer = self.lock(land)
            self.assertEqual(answer["verdict"], "contended", answer)
            self.assertEqual(answer["lock"]["verdict"], "land-contended")
            self.assertIsNone(answer["lock"].get("took_over"))
            self.assertEqual((answer["lock"]["waited_s"], answer["lock"]["position"]), (3000, 1))
            self.visit(attempt, "lock", i, "contended", answer)
            budget.append(land.call("lock-budget", "--holder", holder)[1]["verdict"])

        self.assertEqual(budget, ["again"] * 6 + ["spent"])
        self.assertEqual(land.forge.refs()[LOCK_REF], OTHER)

    def test_an_unrefreshed_holder_is_taken_over_by_the_idle_watch(self):
        land = self.arrange()

        _, answer = self.lock(land)

        self.assertEqual(answer["verdict"], "held", answer)
        self.assertEqual(answer["lock"]["took_over"], "idle")
        self.assertLessEqual(forge_land_lock.IDLE_AFTER, answer["lock"]["waited_s"])
        self.assertLess(answer["lock"]["waited_s"], forge_land_lock.BOUND)
        self.assertEqual(land.forge.refs()[LOCK_REF], SHA)


class BoundSeamTest(unittest.TestCase):
    def setUp(self):
        for module, name in ((landing, "CHECK_BOUND_SECONDS"), (forge_land_lock, "BOUND")):
            patcher = mock.patch.object(module, name, getattr(module, name))
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_zero_bound_answers_a_pending_rollup_after_one_read(self):
        land = LandingWorld(self)
        land.forge.respond_json("gh", CHECKS_VIEW, {"headRefOid": SHA, "statusCheckRollup": []})
        with mock.patch.dict(os.environ, {**land.env, "LANDING_BOUND_SECONDS": "0"}), \
                mock.patch.object(landing, "sleep", side_effect=AssertionError("slept")):
            status, answer = lock_main(self, "checks", "--repo-root", str(land.fixture.root), "--repo", SLUG,
                                       "--pr", "7", "--head", SHA)
        self.assertEqual((status, answer["verdict"]), (0, "pending"), answer)
        self.assertEqual(sum(argv == CHECKS_VIEW for argv in land.forge.argvs("gh")), 1)

    def test_a_zero_bound_answers_a_lock_another_pull_request_holds_as_contended_without_sleeping(self):
        forge = ForgeWorld(self)
        forge.answer_in_process(forge_api)
        register_lock(forge, OTHER, {SHA: 7, OTHER: 8})
        with mock.patch.dict(os.environ, {"LANDING_BOUND_SECONDS": "0"}), \
                mock.patch.object(forge_land_lock, "sleep", side_effect=AssertionError("slept")):
            status, answer = lock_main(self, "lock", "--repo", SLUG, "--integration-branch", "main", "--head", SHA)
        self.assertEqual((status, answer["verdict"]), (0, "contended"), answer)

    def test_a_bound_that_is_not_a_number_is_ignored(self):
        land = LandingWorld(self)
        land.forge.respond_json("gh", ["pr", "view", "7", "--repo", SLUG, "--json", "mergeStateStatus"],
                                {"mergeStateStatus": "CLEAN"})
        for text in ("soon", "-1", "1.5", ""):
            with self.subTest(text), mock.patch.dict(os.environ, {"LANDING_BOUND_SECONDS": text}):
                lock_main(self, "merge-state", "--repo", SLUG, "--pr", "7")
                self.assertEqual((landing.CHECK_BOUND_SECONDS, forge_land_lock.BOUND), (3000, 3000))


if __name__ == "__main__":
    unittest.main()
