"""Contract tests for `landing` (`agent_tools.delivery.landing`).

Each reading runs through `main` against a real git project with a local bare origin and a fake
`gh` (`ForgeWorld`): the pull-request readings answer exact argv, `prepare` and `pushed` read real
repositories. No reading changes anything.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext, redirect_stdout
from datetime import datetime, timezone
from email.utils import format_datetime
from io import StringIO
from pathlib import Path
from unittest import mock

from agent_tools.claims import forge_markers, land_lock_adapter
from agent_tools.delivery import engine_commands, engine_ledger, issue_branch, land_tally, landing, main_merge
from agent_tools.project_contract import resolve_project, size_findings
from agent_tools.system import forge_api, siblings
from agent_tools.verification import verified_tree

from . import engine_fixture
from .class_scope import ClassScope
from .engine_fixture import AdoptedFixtures, FixtureProject
from .forge_world import ForgeWorld
from .guard_policy_world import GuardPolicyWorld
from .land_lock_child import ScriptedChild, install
from . import land_ledger_support
from .land_ledger_support import LedgerMaker
from .test_issue_setup import gh_only
from .test_land_tally import answer

REPO_ROOT = Path(__file__).resolve().parents[1]

TIER = "integration"

FIXTURES = AdoptedFixtures()  # each fixture variant of this module, adopted once and copied into every world

SLUG = "example/fixture"
ISSUE = 41
BODY = "## Acceptance criteria\n\n- [ ] [code] greet() returns the greeting\n"
SHA = "1" * 40
OTHER = "2" * 40
PULL_LIST = ["pr", "list", "--repo", SLUG, "--head", "issue-41-x", "--state", "open", "--json",
             "number,headRefOid,baseRefName,url"]
PULL_VIEW = ["pr", "view", "7", "--repo", SLUG, "--json", "state,headRefOid,mergeCommit"]
CHECKS_VIEW = ["pr", "view", "7", "--repo", SLUG, "--json", "headRefOid,mergeable,statusCheckRollup"]
LOCK_REF = "refs/agent-locks/land/main"
FORGE_NOW = ["api", "--include", "rate_limit"]


# A fixture whose contract declares no required check (the member is absent, never `[]`).
NO_DECLARED_CHECKS = {"required_checks": []}
# The variants whose adoption (about 2.5 s each) the module needs: adopted at once, one thread each, and no later
# world adopts again. A fixture that only differs by files on `main` (`extra_files`) is no variant: a world
# commits them itself on the base one.
ADOPTED = ({}, NO_DECLARED_CHECKS, {"before_pull_request": True})
ADOPTIONS: list = []  # the working directory of each adoption this module's cache ran, in the order they ran


class Scratch:
    """The `test` of a world that lives for one adoption: its cleanups run when the adoption is done."""

    def __init__(self) -> None:
        self.cleanups: list = []

    def addCleanup(self, function, /, *args, **kwargs) -> None:
        self.cleanups.append((function, args, kwargs))

    def close(self) -> None:
        while self.cleanups:
            function, args, kwargs = self.cleanups.pop()
            function(*args, **kwargs)


def adopt(options: dict) -> None:
    scratch = Scratch()
    try:
        FIXTURES.project(scratch, GuardPolicyWorld(scratch), slug=SLUG, **options)
    finally:
        scratch.close()


def adoptions_counted(into: list):
    """Patch `engine_fixture`'s `subprocess.run` so that each adoption (`adopt-project apply`) is listed in `into`."""
    real = engine_fixture.subprocess.run

    def counting(argv, *args, **kwargs):
        if "apply" in argv and argv[: len(engine_fixture.ADOPT)] == engine_fixture.ADOPT:
            into.append(kwargs.get("cwd"))
        return real(argv, *args, **kwargs)

    return mock.patch.object(engine_fixture.subprocess, "run", counting)


def setUpModule() -> None:
    unittest.addModuleCleanup(FIXTURES.close)
    with adoptions_counted(ADOPTIONS), ThreadPoolExecutor(max_workers=len(ADOPTED)) as pool:
        for future in [pool.submit(adopt, options) for options in ADOPTED]:
            future.result()


def criteria(*lines: str) -> str:
    return "Intro.\n\n## Acceptance criteria\n\n" + "\n".join(lines) + "\n\n## Notes\n\n- [ ] [human] later\n"


class LandingWorld:
    """The fixture project, its fake forge and an environment that reaches both."""

    def __init__(self, test: unittest.TestCase, title: str = "Add a greeting",
                 fixtures: AdoptedFixtures | None = None, **options) -> None:
        """`fixtures` is the caller's cache: each distinct `options` is adopted once there and copied into
        every later world. With none, the project is adopted afresh (the modules that own no cache)."""
        self.test = test
        self.world = GuardPolicyWorld(test)
        extra_files = options.pop("extra_files", None)
        if fixtures is None:
            self.fixture = FixtureProject(test, self.world, slug=SLUG, **options)
        else:
            self.fixture = fixtures.project(test, self.world, slug=SLUG, **options)
        if extra_files:
            self.commit_files(self.fixture.root, extra_files, "fixture extra files")
            self.world.git(self.fixture.root, "push", "--quiet", "origin", "main")
            self.fixture.extra_files = dict(extra_files)
        self.forge = ForgeWorld(test)
        self.title = title
        self.answer_defaults()
        # the rules the size enforcers read, as an installed host has them, so no case depends on the machine's own
        shutil.copytree(REPO_ROOT / "home/common/agent-skills/standards", self.world.home / ".agents/standards")
        tmp = self.world.tmp / "landing"
        tmp.mkdir()
        gh_dir = gh_only(self.forge, tmp / "gh")
        # the copy of the fake gh on PATH is answered in this process too, as the one in `forge.bin` is
        self.forge.answer_in_process(forge_api, also=[gh_dir])
        self.env = {**self.world.env, "FORGE_WORLD": str(self.forge.state),
                    "VERIFY_SLOT_DIR": str(tmp / "slots"),
                    "PATH": os.pathsep.join([str(gh_dir), self.world.env["PATH"]])}

    def answer_defaults(self) -> None:
        """The forge's answers every landing world starts with: the open issue and no open pull request."""
        issue = {"number": ISSUE, "title": self.title, "state": "open", "labels": [], "body": BODY}
        self.forge.respond_json("gh", ["api", f"repos/{SLUG}/issues/{ISSUE}"], issue)
        self.forge.respond_json("gh", ["api", "--paginate", "--slurp",
                                       f"repos/{SLUG}/pulls?state=open&per_page=100"], [[]])

    def call(self, *args: str) -> tuple[int, dict]:
        """`main(args)` under this world's environment: (exit status, the one JSON line printed)."""
        out = StringIO()
        with mock.patch.dict(os.environ, self.env), redirect_stdout(out):
            status = landing.main(list(args))
        lines = out.getvalue().splitlines()
        self.test.assertEqual(len(lines), 1, out.getvalue())
        return status, json.loads(lines[0])

    def prepare(self, holder: str) -> tuple[int, dict]:
        return self.call("prepare", "--repo-root", str(self.fixture.root), "--issue", str(ISSUE),
                         "--repo", SLUG, "--holder", holder)

    def placement(self) -> tuple[str, Path]:
        """The branch and worktree path of the issue, as `landing.placement` derives them from the contract's
        patterns and the issue's title, without the fetch and the forge reads that command makes."""
        fixture = self.fixture
        branch = issue_branch.render(fixture.branch_pattern, ISSUE, issue_branch.title_slug(self.title))
        return branch, fixture.worktree_root / (fixture.worktree_prefix + branch)

    def worktree(self) -> Path:
        """Add the issue's worktree on its branch from `origin/main`."""
        branch, path = self.placement()
        self.world.git(self.fixture.root, "worktree", "add", "--no-track", "-b", branch, str(path), "origin/main")
        self.issue_branch, self.issue_worktree = branch, path
        return self.issue_worktree

    def seal(self) -> None:
        """Take this world as its tests' common start: what `reset` returns every test to."""
        git, root = self.world.git, self.fixture.root
        self.base = git(root, "rev-parse", "origin/main").strip()
        self.origin = self.origin_path()
        self.git_dir = root / ".git"
        worktree = getattr(self, "issue_worktree", None)
        if worktree is not None:
            self.worktree_git_dir = Path(git(worktree, "rev-parse", "--absolute-git-dir").strip())
        self.pristine_home = self.world.tmp / "pristine-home"
        shutil.copytree(self.world.home, self.pristine_home, symlinks=True)

    @staticmethod
    def ref_file(path: Path) -> str | None:
        """What the loose ref or HEAD file at `path` holds, None when it is no file (a packed ref, say)."""
        try:
            return path.read_text(encoding="utf-8").strip()
        except OSError:
            return None

    def at_seal(self, checkout: Path, git_dir: Path, branch: str, *, ignored: bool) -> bool:
        """True when `checkout` is on `branch` at the seal's commit with nothing changed, staged or untracked
        (nor ignored, when `ignored`): read from its HEAD and the branch's ref file, then one `status`. False
        whenever those files cannot say so, and the caller does the work."""
        if self.ref_file(git_dir / "HEAD") != f"ref: refs/heads/{branch}":
            return False
        if self.ref_file(self.git_dir / "refs/heads" / branch) != self.base:
            return False
        status = self.world.git(checkout, "status", "--porcelain", *(["--ignored"] if ignored else []))
        return status == ""

    def local_branches(self) -> list[str]:
        """The checkout's local branches, listed from the loose ref files unless refs are packed."""
        heads = self.git_dir / "refs/heads"
        if (self.git_dir / "packed-refs").exists():
            return self.world.git(self.fixture.root, "for-each-ref", "--format=%(refname:short)",
                                  "refs/heads").split()
        return [path.relative_to(heads).as_posix() for path in heads.rglob("*") if path.is_file()]

    def reset(self) -> None:
        """Return a sealed world to its start: origin and the checkout at `origin/main`, the issue worktree
        on its branch there with nothing dirty, no other branch, the forge's own answers only, a fresh HOME.
        Git is only run where the ref files and `status` say the seal was left."""
        git, root = self.world.git, self.fixture.root
        if self.ref_file(self.origin / "refs/heads/main") != self.base:
            git(self.origin, "update-ref", "refs/heads/main", self.base)
        if self.ref_file(self.git_dir / "refs/remotes/origin/main") != self.base:
            git(root, "update-ref", "refs/remotes/origin/main", self.base)
        worktree = getattr(self, "issue_worktree", None)
        if worktree is not None and not self.at_seal(worktree, self.worktree_git_dir, self.issue_branch,
                                                      ignored=True):
            git(worktree, "checkout", "--force", "--quiet", "--no-track", "-B", self.issue_branch, "origin/main")
            git(worktree, "clean", "--force", "-d", "-x", "--quiet")
        if not self.at_seal(root, self.git_dir, "main", ignored=False):
            git(root, "checkout", "--force", "--quiet", "-B", "main", self.base)
            git(root, "clean", "--force", "-d", "--quiet")
        keep = {"main", getattr(self, "issue_branch", None)}
        for branch in self.local_branches():
            if branch not in keep:
                git(root, "branch", "-D", "--quiet", branch)
        self.forge.reset()
        self.answer_defaults()
        shutil.rmtree(self.world.home)
        shutil.copytree(self.pristine_home, self.world.home, symlinks=True)
        shutil.rmtree(self.world.tmp / "landing" / "slots", ignore_errors=True)

    def origin_path(self) -> Path:
        return Path(self.world.git(self.fixture.root, "remote", "get-url", "origin").strip())

    def commit_files(self, root: Path, files: dict[str, str], message: str) -> None:
        for relative, text in files.items():
            (root / relative).write_text(text, encoding="utf-8")
        self.world.git(root, "add", "-A")
        self.world.git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                       "commit", "--quiet", "-m", message)

    def commit(self, root: Path, name: str) -> str:
        (root / name).write_text(f"{name}\n", encoding="utf-8")
        self.world.git(root, "add", name)
        self.world.git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                       "commit", "--quiet", "-m", name)
        return self.world.git(root, "rev-parse", "HEAD").strip()


class SharedLandingWorld:
    """A test class's one `LandingWorld`, with its issue worktree, built once for the class's run and sealed:
    `setUp` returns it to the seal (`LandingWorld.reset`), so a test starts as it would in a world of its own
    and never reads what an earlier one committed, dirtied or recorded. The class cleanup removes it."""

    world_options: dict = {}  # the fixture variant the class's world is made of

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.shared = LandingWorld(ClassScope(cls), fixtures=FIXTURES, **cls.world_options)
        cls.shared_worktree = cls.shared.worktree()
        cls.shared.seal()

    def setUp(self) -> None:
        super().setUp()
        self.fresh()

    def fresh(self) -> None:
        """Start again from the seal, as a new test's first line would."""
        self.shared.reset()
        if isinstance(self, LedgerMaker):
            self.use_home(Path(self.shared.env["HOME"]))  # the ledger of this test alone, on the fresh HOME


class Holders(LedgerMaker):
    """A `LedgerMaker` that hands out the holder of a delivery two attempts deep and its current attempt run."""

    def holder(self) -> tuple[str, Path]:
        root, _, _, _, current = self.delivery()
        return f"host-a/{root.name}", current


class LandingWorldTest(unittest.TestCase):
    def test_a_reset_class_world_leaves_no_commit_dirt_or_ledger_of_the_previous_test(self):
        land = LandingWorld(self, fixtures=FIXTURES)
        worktree = land.worktree()
        land.seal()
        base = land.world.git(worktree, "rev-parse", "origin/main").strip()
        maker = LedgerMaker()
        stray = ["api", "repos/example/fixture/pulls/99"]
        for number in (1, 2):  # a first test's doing, then a second test's, each undone by the reset
            maker.use_home(Path(land.env["HOME"]))  # each test's own ledger, made again on the fresh HOME
            land.commit(worktree, f"left-{number}.txt")
            tracked = land.world.git(worktree, "ls-files").split()[0]
            (worktree / tracked).write_text("dirt\n", encoding="utf-8")
            (worktree / "untracked.txt").write_text("x\n", encoding="utf-8")
            land.world.git(land.fixture.root, "branch", f"left-{number}", base)
            maker.run_of("deliver")
            land.forge.respond_json("gh", stray, {"state": "open"})
            land.forge.answer(["gh", *stray], env=land.forge.env())
            land.reset()
            self.assertEqual(land.world.git(worktree, "rev-parse", "HEAD").strip(), base)
            self.assertEqual(land.world.git(worktree, "status", "--porcelain", "--ignored"), "")
            self.assertNotIn(f"left-{number}", land.world.git(land.fixture.root, "branch", "--list"))
            self.assertEqual(list((Path(land.env["HOME"]) / ".agents/state/engine/runs").rglob("*.json*")), [])
            self.assertEqual(land.forge.argvs("gh"), [])
            self.assertEqual(sorted(json.loads((land.forge.state / "responses.json").read_text("utf-8"))),
                             sorted(json.dumps(["gh", *argv]) for argv in (
                                 ["api", f"repos/{SLUG}/issues/{ISSUE}"],
                                 ["api", "--paginate", "--slurp", f"repos/{SLUG}/pulls?state=open&per_page=100"])))
            status, answer = land.call("merge-state", "--repo", SLUG, "--pr", "7")
            self.assertEqual(status, 1, answer)  # no response is registered for it: nothing of an earlier test answers

    def test_a_reset_returns_a_worktree_a_test_left_on_another_branch_and_tracking_nothing(self):
        land = LandingWorld(self, fixtures=FIXTURES)
        worktree = land.worktree()
        land.seal()
        git = land.world.git
        git(worktree, "checkout", "--quiet", "-b", "side")  # the branch a test of a fix leaves its worktree on
        land.commit(worktree, "on-side.txt")
        git(worktree, "branch", "--set-upstream-to=origin/main", "--quiet")

        land.reset()

        self.assertEqual(git(worktree, "rev-parse", "--abbrev-ref", "HEAD").strip(), land.issue_branch)
        self.assertEqual(git(worktree, "rev-parse", "HEAD").strip(), land.base)
        self.assertNotIn("side", git(land.fixture.root, "branch", "--list"))
        with self.assertRaises(subprocess.CalledProcessError):  # the issue branch tracks nothing, as in a new world
            git(worktree, "rev-parse", "--abbrev-ref", f"{land.issue_branch}@{{upstream}}")

    def test_a_worlds_placement_is_what_the_placement_command_derives(self):
        land = LandingWorld(self, fixtures=FIXTURES)
        with mock.patch.dict(os.environ, land.env):
            derived = landing.placement(str(land.fixture.root), ISSUE)
        branch, path = land.placement()
        self.assertEqual(branch, "issue-41-add-a-greeting")
        self.assertEqual(path, land.fixture.root / ".worktrees" / "worktree-issue-41-add-a-greeting")
        self.assertEqual({"branch": derived["branch"], "worktree_path": derived["worktree_path"]},
                         {"branch": branch, "worktree_path": str(path)})
        self.assertEqual(derived["integration_branch"], "main")
        self.assertEqual(derived["slug"], SLUG)

    def test_a_landing_forge_read_is_answered_in_process_without_a_gh_child(self):
        land = LandingWorld(self, fixtures=FIXTURES)
        view = ["pr", "view", "7", "--repo", SLUG, "--json", "mergeStateStatus"]
        land.forge.respond_json("gh", view, {"mergeStateStatus": "BEHIND"})
        real, started = subprocess.run, []

        def spy(argv, *args, **kwargs):
            started.append(list(argv))
            return real(argv, *args, **kwargs)

        with mock.patch.object(subprocess, "run", spy):
            status, answer = land.call("merge-state", "--repo", SLUG, "--pr", "7")

        self.assertEqual((status, answer), (0, {"verdict": "behind", "state": "BEHIND"}))
        self.assertEqual(land.forge.argvs("gh"), [view])
        self.assertEqual([argv for argv in started if Path(argv[0]).name == "gh"], [])

    def test_two_worlds_of_one_variant_adopt_the_fixture_once_and_keep_separate_checkouts(self):
        self.assertEqual(len(ADOPTIONS), len(ADOPTED), ADOPTIONS)  # each variant of the module, adopted once
        adopted = []
        with adoptions_counted(adopted):
            first = LandingWorld(self, fixtures=FIXTURES)
            second = LandingWorld(self, fixtures=FIXTURES)
            other = LandingWorld(self, fixtures=FIXTURES, **NO_DECLARED_CHECKS)
        self.assertEqual(adopted, [], "a world of an adopted variant adopted it again")
        pushed = first.commit(first.fixture.root, "only-in-first.txt")
        first.world.git(first.fixture.root, "push", "--quiet", "origin", "main")
        self.assertEqual(first.world.git(first.fixture.root, "rev-parse", "origin/main").strip(), pushed)
        for world in (second, other):
            root = world.fixture.root
            self.assertNotEqual(root, first.fixture.root)
            self.assertFalse((root / "only-in-first.txt").exists())
            self.assertNotEqual(world.world.git(root, "rev-parse", "HEAD").strip(), pushed)
            self.assertNotIn(pushed, world.world.git(root, "ls-remote", "origin"))
        self.assertEqual(second.fixture.required_checks, FixtureProject.REQUIRED_CHECKS)
        self.assertEqual(other.fixture.required_checks, [])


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


def lock_line(verdict: str, sha: str = SHA, **more) -> dict:
    """The one JSON line a `forge-claim land` child prints for `verdict` at `sha`."""
    return {"verdict": verdict, "lock_sha": sha, "pr": 7, "by": None, **more}


NO_OPEN_PR = {"verdict": "error", "error": "no_open_pr", "detail": "no_open_pr: none is headed at the sha",
              "lock_sha": None, "pr": None, "by": None}


class LockTest(unittest.TestCase):
    """`lock` and `held` grade the one answer of a scripted `forge-claim land acquire` child (what the lock does to its
    refs, and its waits, are the .NET tool's own: its ForgeLand tests)."""

    def acquire(self, verb: str, *answers: dict, sha: str = SHA) -> tuple[tuple[int, dict], ScriptedChild]:
        child = ScriptedChild({"acquire": list(answers)})
        install(self, child)
        base = siblings.platform_argv(land_lock_adapter.NAME, land_lock_adapter.ROW)
        got = lock_main(self, verb, "--repo", SLUG, "--integration-branch", "main", "--head", sha)
        self.assertTrue(all(argv[:len(base)] == base for argv in child.argvs), child.argvs)
        return got, child

    def test_lock_and_held_take_and_keep_the_land_lock_at_the_head(self):
        (status, taken), child = self.acquire("lock", lock_line("acquired"))
        self.assertEqual((status, taken["verdict"], taken["lock"]["verdict"]), (0, "held", "acquired"), taken)
        self.assertEqual([argv[argv.index("land"):] for argv in child.argvs],
                         [["land", "acquire", "--repo", SLUG, "--branch", "main", "--sha", SHA, "--wait"]])
        (status, kept), child = self.acquire("held", lock_line("already_held"))
        self.assertEqual((status, kept["verdict"]), (0, "held"), kept)
        self.assertEqual([argv[argv.index("land"):] for argv in child.argvs],
                         [["land", "acquire", "--repo", SLUG, "--branch", "main", "--sha", SHA, "--tries", "1"]])

    def test_held_answers_retaken_when_the_lock_was_lost_and_taken_again(self):
        (status, answer), _ = self.acquire("held", lock_line("acquired"))
        self.assertEqual((status, answer["verdict"]), (0, "retaken"), answer)

    def test_held_and_lock_answer_no_pull_when_no_open_pull_request_is_headed_at_the_sha(self):
        for verb in ("held", "lock"):
            with self.subTest(verb):
                (status, answer), _ = self.acquire(verb, NO_OPEN_PR)
                self.assertEqual((status, answer["verdict"]), (0, "no-pull"), answer)

    def test_a_lock_another_open_pull_request_holds_is_contended(self):
        for verdict in ("land-contended", "held_by", "lost_to"):
            with self.subTest(verdict):
                (status, answer), _ = self.acquire("lock", lock_line(verdict, OTHER, pr=8))
                self.assertEqual((status, answer["verdict"], answer["lock"]["verdict"]), (0, "contended", verdict),
                                 answer)


class HeldLookTest(LedgerMaker, unittest.TestCase):
    """`held` reads the look in a delivery that has a look run, and only then."""

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, {"HOME": tmp}))
        self.use_home(Path(tmp))
        install(self, ScriptedChild({"acquire": lock_line("already_held", pr=12)}))
        self.read = self.enterContext(mock.patch.object(landing.look_approval, "read_status"))
        self.carry = self.enterContext(mock.patch.object(landing.look_approval, "carry_own_files",
                                                         return_value={"verdict": "needed"}))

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

    def test_held_in_a_marked_delivery_reads_again_when_the_carry_finds_the_head_approved_meanwhile(self):
        self.read.side_effect = [{"verdict": "needed", "pr": 12, "head": SHA},
                                 {"verdict": "approved", "pr": 12, "head": SHA}]
        self.carry.return_value = {"verdict": "approved"}
        status, answer = self.held(self.holder(marked=True))
        self.assertEqual((status, answer["verdict"], answer["pr"], answer["head"]), (0, "held", 12, SHA), answer)
        self.assertEqual(self.read.call_count, 2)

    def test_held_in_a_marked_delivery_asks_again_when_an_earlier_head_approval_is_not_carried(self):
        kept = {"verdict": "approved", "pr": 12, "head": SHA, "answer": "approved", "kept_from": "1" * 40}
        for name, carried, verdict in (("refused", {"verdict": "needed"}, "look"),
                                       ("carried", {"verdict": "carried"}, "held")):
            with self.subTest(name):
                self.read.reset_mock(side_effect=True)
                self.read.return_value = kept
                self.carry.return_value = carried
                status, answer = self.held(self.holder(marked=True))
                self.assertEqual((status, answer["verdict"]), (0, verdict), answer)
                self.carry.assert_called_with(SLUG, ISSUE, 12, SHA)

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

    def world(self, **options) -> LandingWorld:
        land = LandingWorld(self, fixtures=FIXTURES, **options)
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
        land = self.world(**NO_DECLARED_CHECKS)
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
        land = LandingWorld(self, fixtures=FIXTURES)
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
        clock = FakeClock()
        reads = tick_on_forge_reads(self, land.forge, clock, READ_SECONDS)
        with mock.patch.object(landing, "sleep", clock.sleep), mock.patch.object(landing, "monotonic", clock.monotonic):
            status, answer = land.call("required", "--repo", SLUG, "--pr", "12", "--head", SHA)
        self.assertEqual((status, answer["verdict"], answer["pending"]), (0, "pending", ["Nix Eval"]))
        self.assertGreaterEqual(clock.now - clock.start, landing.CHECK_BOUND_SECONDS)
        check_runs = [argv for argv in reads if any("check-runs" in part for part in argv)]
        self.assertTrue(check_runs)
        self.assertLessEqual(len(check_runs), landing.CHECK_BOUND_SECONDS // landing.CHECK_POLL_SECONDS + 1)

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


class PrepareTest(SharedLandingWorld, Holders, unittest.TestCase):
    ISSUE_READ = ["api", f"repos/{SLUG}/issues/{ISSUE}"]
    ISSUE = {"number": ISSUE, "title": "Add a greeting", "state": "open", "labels": [], "body": BODY}

    @classmethod
    def setUpClass(cls) -> None:
        """One verified worktree for the tests that only read it, each back to it by `setUp`; `shared_runs`
        lists each `run` of it. Its record lives in the worktree's git directory, which a reset leaves."""
        super().setUpClass()
        cls.shared_runs = []
        real = verified_tree.run

        def counting(root, *args, **kwargs):
            if Path(root) == cls.shared_worktree:
                cls.shared_runs.append(Path(root))
            return real(root, *args, **kwargs)

        patcher = mock.patch.object(verified_tree, "run", counting)
        patcher.start()
        cls.addClassCleanup(patcher.stop)
        with mock.patch.dict(os.environ, cls.shared.env):
            status, verified = verified_tree.run(cls.shared_worktree)
        if (status, verified["verdict"]) != (0, "passed"):
            raise AssertionError(verified)

    def read_issue(self, **fields) -> None:
        """The shared forge answers the issue read with `fields` changed, for this test only."""
        self.shared.forge.respond_json("gh", self.ISSUE_READ, {**self.ISSUE, **fields})

    def test_prepare_answers_ready_with_the_verified_head_only_for_the_recorded_tree(self):
        land, worktree = self.shared, self.shared_worktree
        code, ready = land.prepare(self.holder()[0])
        self.assertEqual((code, ready["verdict"]), (0, "ready"), ready)
        self.assertEqual(ready["head"], land.world.git(worktree, "rev-parse", "HEAD").strip())
        self.assertIs(ready["closes"], True)
        self.assertEqual(ready["body"], f"Closes #41. Delivered by the engine. Accepted head: {ready['head']}")
        self.assertEqual((ready["integration_branch"], ready["title"]), ("main", "Add a greeting"))
        land.commit(worktree, "more.txt")
        code, moved = land.prepare(self.holder()[0])
        self.assertEqual((code, moved["verdict"]), (0, "unverified"), moved)

    def test_prepare_is_ready_for_the_synced_tree_a_skipped_verification_recorded(self):
        land = LandingWorld(self, fixtures=FIXTURES, before_pull_request=True)
        worktree = land.worktree()
        land.commit(worktree, "pr.txt")
        with mock.patch.dict(os.environ, land.env):
            status, first = verified_tree.run(worktree)
        self.assertEqual((status, first["verdict"]), (0, "passed"), first)
        root = land.fixture.root
        (root / "README.md").write_text((root / "README.md").read_text("utf-8") + "more\n", "utf-8")
        land.world.git(root, "commit", "-qam", "unrelated")
        land.world.git(root, "push", "-q", "origin", "main")
        land.world.git(worktree, "fetch", "-q", "origin")
        land.world.git(worktree, "merge", "-q", "-m", f"Merge origin/main into the branch (landing sync of {first['head']})",
                       "origin/main")  # the message the landing sync agent's own merge writes
        with mock.patch.dict(os.environ, land.env):
            status, skipped = verified_tree.run(worktree)
        self.assertEqual((status, skipped["synced_since"]), (0, first["head"]), skipped)
        self.assertNotEqual(skipped["head"], first["head"])
        self.assertEqual({r["status"] for r in skipped["results"]}, {"skipped"})
        self.use_home(Path(land.env["HOME"]))
        holder, attempt = self.holder()  # the merge of main was made by the delivery's own landing sync
        self.visit(attempt, "lock-sync", 1, "done",
                   {"status": "done", "notes": "n", "tests": [], "merge": skipped["head"]})

        code, ready = land.prepare(holder)

        self.assertEqual((code, ready["verdict"]), (0, "ready"), ready)
        self.assertEqual(ready["head"], skipped["head"])

    def test_prepare_refs_an_issue_with_a_criterion_measured_by_a_posted_result_so_the_merge_does_not_close_it(self):
        land = self.shared
        self.read_issue(body=BODY + "- [ ] [code] it is faster, measured: post the before and after numbers\n")
        code, answer = land.prepare(self.holder()[0])
        self.assertEqual(code, 0, answer)
        self.assertIs(answer["closes"], True)
        self.assertEqual(answer["body"], f"Refs #41. Delivered by the engine. Accepted head: {answer['head']}")

    def test_prepare_with_a_holder_naming_no_run_keeps_the_body(self):
        land = self.shared
        self.assertEqual(self.shared_runs, [self.shared_worktree])  # built once, never per test
        _, plain = land.prepare(self.holder()[0])
        code, held = land.call("prepare", "--repo-root", str(land.fixture.root), "--issue", str(ISSUE),
                               "--repo", SLUG, "--holder", "host-a/9-20261124T090000Z-zzzz")
        self.assertEqual((code, held["verdict"], held["reason"]), (0, "unreviewed", "no_run"), held)
        self.assertEqual(held["body"], plain["body"])

    def test_prepare_is_unverified_for_a_dirty_worktree_of_the_recorded_tree(self):
        land, worktree = self.shared, self.shared_worktree
        tracked = next(iter(land.world.git(worktree, "ls-files").split()))
        with (worktree / tracked).open("a", encoding="utf-8") as handle:
            handle.write("edit\n")
        self.assertEqual(land.prepare(self.holder()[0])[1]["verdict"], "unverified")

    def test_prepare_is_ready_with_an_untracked_file_the_verified_tree_leaves_out(self):
        land = self.shared
        stray = self.shared_worktree / "stray.txt"
        stray.write_text("x\n", encoding="utf-8")
        code, answer = land.prepare(self.holder()[0])
        self.assertEqual((code, answer["verdict"]), (0, "ready"), answer)

    def test_prepare_ignores_git_variables_naming_another_repository(self):
        land = LandingWorld(self, fixtures=FIXTURES)
        worktree = land.worktree()
        land.commit(worktree, "unverified.txt")
        other = land.fixture.root
        with mock.patch.dict(os.environ, land.env):
            tree = verified_tree.current_tree(other)
            record = verified_tree.record_path(other)
        record.write_text(json.dumps({"schema": verified_tree.SCHEMA, "tree": tree,
                                      "verification": ["x"]}) + "\n", encoding="utf-8")
        land.env = {**land.env, "GIT_DIR": str(other / ".git"), "GIT_WORK_TREE": str(other)}
        self.use_home(Path(land.env["HOME"]))
        code, answer = land.prepare(self.holder()[0])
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
        land = self.shared
        self.read_issue(title="Say \"hi\" to $USER `now`! \\ ok\n  again")
        _, ready = land.prepare(self.holder()[0])
        self.assertEqual(ready["title"], "Say hi to USER now ok again")
        argv = ["gh", "pr", "create", "--repo", SLUG, "--base", "main", "--head", ready["branch"],
                "--title", ready["title"], "--body", ready["body"]]
        self.assertEqual(shlex.split(engine_commands.command_text(argv)), argv)


# The fixture whose `origin/main` already holds a file just under the size line.
BIG_BASE = {"extra_files": {"big.py": "x = 1\n" * 1490}}


class PrepareFindingsTest(SharedLandingWorld, Holders, unittest.TestCase):
    world_options = BIG_BASE

    def test_prepare_lists_every_size_finding_in_the_body(self):
        land, worktree = self.shared, self.shared_worktree
        (worktree / "big.py").write_text("x = 1\n" * 1530, encoding="utf-8")
        wide = "# " + "w" * 130
        (worktree / "notes.py").write_text(
            "".join(f"n{i} = {i}\n{wide}\n" for i in range(9)), encoding="utf-8")
        land.world.git(worktree, "add", "big.py", "notes.py")
        land.world.git(worktree, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                       "commit", "--quiet", "-m", "grow")
        with mock.patch.dict(os.environ, land.env):
            status, verified = verified_tree.run(worktree)
        self.assertEqual((status, verified["verdict"]), (0, "passed"), verified)
        code, ready = land.prepare(self.holder()[0])
        self.assertEqual((code, ready["verdict"]), (0, "ready"), ready)
        findings = ["B17 big.py:1530 1490->1530"] + [f"B19 notes.py:{line} 0->9"
                                                      for line in range(2, 19, 2)]
        self.assertEqual(
            ready["body"],
            "Closes #41. Delivered by the engine. Size findings: " + "; ".join(findings)
            + f" Accepted head: {ready['head']}")
        argv = ["gh", "pr", "create", "--repo", SLUG, "--base", "main", "--head", ready["branch"],
                "--title", ready["title"], "--body", ready["body"]]
        self.assertEqual(shlex.split(engine_commands.command_text(argv)), argv)

    def test_the_engine_breaches_are_the_worktrees_not_the_running_installations(self):
        land, worktree = self.shared, self.shared_worktree
        engine = shutil.copytree(REPO_ROOT / "python/agent_tools", worktree / "python/agent_tools",
                                 ignore=shutil.ignore_patterns("__pycache__"))
        (engine / "delivery/procedures/oversize.md").write_bytes(b"x" * 8193)
        with mock.patch.dict(os.environ, land.env), landing._own_repository():
            found = size_findings.worktree_size_findings(
                worktree, landing._resolve(str(land.fixture.root)), landing.GIT_TIMEOUT)
        self.assertIn(("engine", "prompt oversize.md 8193 of 8192 bytes"), [(f.rule, f.text) for f in found])
        self.assertEqual([f for f in found if f.rule == "engine"],
                         [size_findings.SizeFinding("engine", None, None, None, 8192,
                                                    "prompt oversize.md 8193 of 8192 bytes")])


class PrepareBodyTest(SharedLandingWorld, Holders, unittest.TestCase):
    """The pull request body's suite line (issue 2140), from the declared timings record of the merge base and the head."""

    TIMINGS, CATCHES = "suite_timings.json", "suite_catches.json"
    world_options = {"extra_files": {TIMINGS: '{"chg.py": 20.0, "gone.py": 3.0, "same.py": 10.0}\n'}}

    def declared(self, snapshot, timings):
        """The contract as the resolver gives it, its tests member now declaring a record at `timings`."""
        tests = {"paths": ["*.py"], "run": "test-proof", "results": {"file": "out/results.json"},
                 "record": {"timings": timings, "catches": self.CATCHES, "case_separator": "::"}}
        return {**snapshot, "bindings": {**snapshot["bindings"], "workflow": {
            **snapshot["bindings"]["workflow"], "tests": tests}}}

    def prepare_declaring(self, timings):
        resolve, worktree = landing._resolve, os.path.realpath(self.shared_worktree)

        def declared_in_the_worktree(root):  # the primary checkout's contract has no record: the delivery adds it
            found = resolve(root)
            return self.declared(found, timings) if os.path.realpath(root) == worktree else found

        with mock.patch.object(landing, "_resolve", declared_in_the_worktree):
            code, answer = self.shared.prepare(self.holder()[0])
        self.assertEqual(code, 0, answer)
        return answer["body"]

    def test_the_body_carries_the_suite_seconds_before_and_after_and_the_added_changed_and_removed_tests_seconds(self):
        land, worktree = self.shared, self.shared_worktree
        self.assertEqual(self.prepare_declaring(self.TIMINGS),
                         f"Closes #41. Delivered by the engine. Suite time: 33.0 s before, 33.0 s after; "
                         f"tests added 0.0 s, changed 0.0 s, removed 0.0 s. Accepted head: "
                         f"{land.world.git(worktree, 'rev-parse', 'HEAD').strip()}")
        land.commit_files(worktree, {self.TIMINGS: '{"chg.py": 21.5, "new.py": 0.5, "same.py": 10.0}\n',
                                     "chg.py": "changed\n"}, "change a test, add one and remove one")
        head = land.world.git(worktree, "rev-parse", "HEAD").strip()
        self.assertEqual(self.prepare_declaring(self.TIMINGS),
                         "Closes #41. Delivered by the engine. Suite time: 33.0 s before, 32.0 s after; "
                         f"tests added 0.5 s, changed 21.5 s, removed 3.0 s. Accepted head: {head}")
        land.commit_files(worktree, {"other.json": '{"new.py": 0.5}\n'}, "a record the base lacks")
        self.assertIn("Suite time: no record at the merge base; 0.5 s after. Accepted head:",
                      self.prepare_declaring("other.json"))
        code, plain = land.prepare(self.holder()[0])
        self.assertNotIn("Suite time", plain["body"])


class PushedTest(unittest.TestCase):
    def test_pushed_compares_origins_branch_with_the_head(self):
        land = LandingWorld(self, fixtures=FIXTURES)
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
        forge.answer_in_process(forge_api)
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
        forge.answer_in_process(forge_api)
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


class TallyCommandTest(SharedLandingWorld, LedgerMaker, unittest.TestCase):
    """`pending`, `red`, `lock-budget` and `sync-fixes` answer from the delivery's run ledger."""

    def world(self) -> tuple[LandingWorld, str, Path]:
        """A landing world, the holder of a delivery two attempts deep and its current attempt run."""
        return self.shared, *self.holder()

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

    def test_prepare_answers_unreviewed_while_the_head_holds_a_merge_no_landing_review_passed(self):
        land, worktree = self.shared, self.shared_worktree
        with mock.patch.dict(os.environ, land.env):  # record the verified tree, so the worktree is `ready` but for the merge
            status, verified = verified_tree.run(worktree)
        self.assertEqual((status, verified["verdict"]), (0, "passed"), verified)
        head = land.world.git(worktree, "rev-parse", "HEAD").strip()
        findings = {"verdict": "findings", "findings": [
            {"severity": "important", "file": "a.py:1", "failing_input": "x", "finding": "drops a side"}]}
        holder, attempt = self.holder()
        self.visit(attempt, "merge-of", 1, "review", {"verdict": "review", "merge_commit": head, "head": head})
        self.visit(attempt, "merge-review", 1, "findings", findings)

        def prepare(holder: str) -> tuple[int, dict]:
            return land.call("prepare", "--repo-root", str(land.fixture.root), "--issue", str(ISSUE), "--repo", SLUG,
                             "--holder", holder)

        code, answer = prepare(holder)
        self.assertEqual((code, answer["verdict"], answer["merge_commit"]), (0, "unreviewed", head), answer)
        self.assertIn(head, answer["detail"])
        self.assertEqual(answer["head"], head)
        self.assertEqual(answer["named"], land_tally.refusal_named(head))

        # a refused merge the head does not hold: a commit of the head's tree that no ref reaches
        other = land.world.git(worktree, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "commit-tree", "HEAD^{tree}", "-m", "elsewhere").strip()
        holder2, attempt2 = self.holder()
        self.visit(attempt2, "merge-of", 1, "review", {"verdict": "review", "merge_commit": other, "head": other})
        self.visit(attempt2, "merge-review", 1, "findings", findings)
        code, answer = prepare(holder2)
        self.assertEqual((code, answer["verdict"]), (0, "ready"), answer)

        self.visit(attempt, "merge-rereview", 1, "pass", {"verdict": "pass", "findings": []})
        code, answer = prepare(holder)
        self.assertEqual((code, answer["verdict"]), (0, "ready"), answer)

    def refuse(self, attempt: Path, merge: str, visit: int = 1) -> None:
        findings = {"verdict": "findings", "findings": [
            {"severity": "important", "file": "a.py:1", "failing_input": "x", "finding": "drops a side"}]}
        self.visit(attempt, "merge-of", visit, "review", {"verdict": "review", "merge_commit": merge, "head": merge})
        self.visit(attempt, "merge-review", visit, "findings", findings)

    def test_head_answers_unreviewed_with_the_sha_it_hands_on_while_that_head_holds_a_refused_merge(self):
        land, worktree = self.shared, self.shared_worktree
        head = land.world.git(worktree, "rev-parse", "HEAD").strip()
        holder, attempt = self.holder()
        self.refuse(attempt, head)
        args = ("head", "--worktree-path", str(worktree))

        code, answer = land.call(*args, "--holder", holder)

        self.assertEqual((code, answer), (0, {"verdict": "unreviewed", "head": head, "merge_commit": head,
                                              "reason": "refused", "named": land_tally.refusal_named(head)}))
        self.assertEqual(land.call(*args), (0, {
            "verdict": "unreviewed", "head": head, "merge_commit": "", "reason": "no_holder",
            "named": main_merge.standing_named(main_merge.Standing("unreviewed", "", "no_holder"), "main")}))
        self.visit(attempt, "merge-rereview", 1, "pass", {"verdict": "pass", "findings": []})
        self.assertEqual(land.call(*args, "--holder", holder), (0, {"verdict": "clean", "head": head}))

    def verified(self, land: LandingWorld, worktree: Path) -> None:
        """Record the worktree's current tree as verified, so `prepare` is `ready` but for the rule under test."""
        with mock.patch.dict(os.environ, land.env):
            status, verified = verified_tree.run(worktree)
        self.assertEqual((status, verified["verdict"]), (0, "passed"), verified)

    def hand_settled(self, land: LandingWorld, worktree: Path, fetch=("fetch", "--quiet", "origin"),
                     source="origin/main") -> str:
        """The worktree's branch and origin's main both add `shared.txt`; the worktree merges `source` and settles the
        conflict by hand: the merge commit M."""
        git = land.world.git
        land.commit_files(worktree, {"shared.txt": "branch\n"}, "the branch's side")
        publish(land, "shared.txt", "main\n")
        git(worktree, *fetch)
        with self.assertRaises(subprocess.CalledProcessError):
            git(worktree, "merge", "--no-edit", source)
        (worktree / "shared.txt").write_text("both\n", encoding="utf-8")
        git(worktree, "add", "shared.txt")
        git(worktree, "commit", "--quiet", "--no-edit")
        return git(worktree, "rev-parse", "HEAD").strip()

    def asked(self, land: LandingWorld, worktree: Path, command: str, holder: str | None) -> tuple[int, dict]:
        """`prepare` or `head` of the world's worktree, with `holder` when it has one."""
        args = (("prepare", "--repo-root", str(land.fixture.root), "--issue", str(ISSUE), "--repo", SLUG)
                if command == "prepare" else ("head", "--worktree-path", str(worktree)))
        return land.call(*args, *(() if holder is None else ("--holder", holder)))

    @staticmethod
    def named(merge: str, reason: str = "unreviewed") -> list[dict]:
        return main_merge.standing_named(main_merge.Standing("unreviewed", merge, reason), "main")

    def test_head_answers_unreviewed_for_a_hand_settled_merge_of_main_no_review_read(self):
        land, worktree = self.shared, self.shared_worktree
        merge = self.hand_settled(land, worktree)
        holder, _ = self.holder()  # no `merge-of` read

        code, answer = land.call("head", "--worktree-path", str(worktree), "--holder", holder)

        self.assertEqual((code, answer), (0, {"verdict": "unreviewed", "head": merge, "merge_commit": merge,
                                              "reason": "unreviewed", "named": self.named(merge)}))

    def test_prepare_answers_unreviewed_for_a_hand_settled_merge_of_main_no_review_read(self):
        land, worktree = self.shared, self.shared_worktree
        merge = self.hand_settled(land, worktree)
        self.verified(land, worktree)
        holder, _ = self.holder()

        code, answer = land.prepare(holder)

        self.assertEqual((code, answer["verdict"], answer["merge_commit"], answer["reason"], answer["head"]),
                         (0, "unreviewed", merge, "unreviewed", merge), answer)
        self.assertEqual(answer["named"], self.named(merge))
        self.assertIn(merge, answer["detail"])

    def test_prepare_answers_unreviewed_when_main_already_holds_the_head(self):
        land, worktree = self.shared, self.shared_worktree
        git = land.world.git
        merge = self.hand_settled(land, worktree)
        self.verified(land, worktree)
        git(worktree, "push", "--quiet", "origin", f"{merge}:refs/heads/side")
        other = Path(tempfile.mkdtemp(dir=land.world.tmp)) / "taker"
        git(land.world.tmp, "clone", "--quiet", "--branch", "main",
            git(land.fixture.root, "remote", "get-url", "origin").strip(), str(other))
        git(other, "merge", "--quiet", "--no-ff", "-m", "take the branch", "origin/side")
        git(other, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        git(worktree, "push", "--quiet", "origin", ":refs/heads/side")
        holder, _ = self.holder()

        code, answer = land.prepare(holder)

        self.assertEqual((code, answer["verdict"], answer["merge_commit"]), (0, "unreviewed", merge), answer)

    def test_prepare_and_head_answer_unreviewed_when_the_judge_cannot_read(self):
        land, worktree = self.shared, self.shared_worktree
        git = land.world.git
        self.verified(land, worktree)
        head = git(worktree, "rev-parse", "HEAD").strip()

        def corrupt() -> str:
            root, _, _, _, attempt = self.delivery()
            with (attempt / "events.jsonl").open("a", encoding="utf-8") as events:
                events.write("not json\n")
            return f"host-a/{root.name}"

        def short() -> str:
            root, child, *_ = self.delivery()
            seen = len(engine_ledger.replay(child / "events.jsonl")) + 1
            engine_ledger.append_event(root, {"event": "run_continued", "at": "2026-11-24T09:00:00Z", "step": "call",
                                              "carry": {"step": "call", "child": child.name, "seen": seen}})
            return f"host-a/{root.name}"

        def graded_prove(result: object) -> str:
            root, *_ = self.delivery()
            direct = self.run_of("direct", parent=root)
            self.call(root, direct, 3)
            self.visit(direct, "prove", 1, "proved", {"verdict": "proved"})
            stored = direct / "results" / "prove.1.json"
            if result is None:
                stored.unlink()
            elif result != {"verdict": "proved"}:
                stored.write_text(json.dumps(result), encoding="utf-8")
            return f"host-a/{root.name}"

        @contextmanager
        def unreachable():  # only the worktree's own origin: `prepare` places the branch through the primary checkout's
            rewrite = f"url.{land.world.tmp / 'no-such-origin'}.insteadOf"
            git(worktree, "config", "extensions.worktreeConfig", "true")
            git(worktree, "config", "--worktree", rewrite, git(worktree, "remote", "get-url", "origin").strip())
            try:
                yield
            finally:
                git(worktree, "config", "--worktree", "--unset", rewrite)
                git(worktree, "config", "--unset", "extensions.worktreeConfig")

        @contextmanager
        def shallow():
            land.commit(worktree, "after.txt")  # a head off main's line, so the walk reaches it
            name = git(worktree, "rev-parse", "--path-format=absolute", "--git-path", "shallow").strip()
            Path(name).write_text(git(worktree, "rev-parse", "HEAD").strip() + "\n", encoding="utf-8")
            try:
                yield
            finally:
                Path(name).unlink()
                git(worktree, "reset", "--quiet", "--hard", head)

        for command in ("prepare", "head"):
            for name, reason, holder, around in (
                    ("no holder", "no_holder", lambda: None, nullcontext),
                    ("no run", "no_run", lambda: "host-a/no-such-run", nullcontext),
                    ("unreadable ledger", "ledger_unreadable", corrupt, nullcontext),
                    ("short ledger", "ledger_short", short, nullcontext),
                    ("prove result deleted", "ledger_unreadable", lambda: graded_prove(None), nullcontext),
                    ("prove result an array", "ledger_unreadable", lambda: graded_prove([]), nullcontext),
                    ("fetch failed", "fetch_failed", lambda: self.holder()[0], unreachable),
                    ("shallow boundary", "shallow_history", lambda: self.holder()[0], shallow)):
                with self.subTest(f"{command}: {name}"), around():
                    code, answer = self.asked(land, worktree, command, holder())
                    self.assertEqual((code, answer["verdict"]), (0, "unreviewed"), answer)
                    self.assertEqual((code, answer["verdict"], answer["merge_commit"], answer["reason"]),
                                     (0, "unreviewed", "", reason), answer)
                    self.assertEqual(answer["named"], self.named("", reason))
            with self.subTest(f"{command}: a readable record with no sync is the control"):
                code, answer = self.asked(land, worktree, command, graded_prove({"verdict": "proved"}))
                self.assertEqual((code, answer["verdict"]), (0, "ready" if command == "prepare" else "clean"), answer)

    def test_prepare_and_head_answer_unreviewed_for_a_plain_merge_of_main_made_outside_the_run_until_this_runs_review_accepts_it(self):
        land, worktree = self.shared, self.shared_worktree
        git = land.world.git
        publish(land, "other.txt", "main\n")
        git(worktree, "fetch", "--quiet", "origin")
        before = git(worktree, "rev-parse", "HEAD").strip()
        git(worktree, "merge", "--no-ff", "-m", f"Merge origin/main into the branch (landing sync of {before})", "origin/main")
        merge = git(worktree, "rev-parse", "HEAD").strip()
        self.verified(land, worktree)

        def answers(holder: str) -> tuple[dict, dict]:
            return self.asked(land, worktree, "prepare", holder)[1], self.asked(land, worktree, "head", holder)[1]

        def refused(holder: str) -> None:
            prepared, headed = answers(holder)
            self.assertEqual((prepared["verdict"], prepared["merge_commit"], prepared["reason"]),
                             ("unreviewed", merge, "unreviewed"), prepared)
            self.assertEqual(headed, {"verdict": "unreviewed", "head": merge, "merge_commit": merge,
                                      "reason": "unreviewed", "named": self.named(merge)})

        def cleared(holder: str) -> None:
            prepared, headed = answers(holder)
            self.assertEqual(prepared["verdict"], "ready", prepared)
            self.assertEqual(headed, {"verdict": "clean", "head": merge})

        holder, attempt = self.holder()
        refused(holder)  # no record of it
        other, *_ = self.delivery()
        self.visit(other, "continue-sync", 1, "merged", {"verdict": "merged", "head": merge})
        refused(holder)  # another run's record is no credit
        self.visit(attempt, "lock-sync", 1, "done", {"status": "done", "notes": "n", "tests": [], "merge": ""})
        self.visit(attempt, "merge-of", 1, "clean", {"verdict": "clean", "merge_commit": merge, "head": merge})
        refused(holder)  # a `merge-of` `clean` reads history that main's merge came from outside
        with self.subTest("this run's own recorded plain sync merge"):
            own_holder, own = self.holder()
            self.visit(own, "lock-sync", 1, "done", {"status": "done", "notes": "n", "tests": [], "merge": merge})
            cleared(own_holder)
        self.visit(attempt, "merge-of", 2, "review", {"verdict": "review", "merge_commit": merge, "head": merge})
        self.visit(attempt, "merge-review", 1, "pass", {"verdict": "pass", "findings": []})
        cleared(holder)

    def test_a_sync_agents_reply_naming_a_merge_its_own_merge_did_not_sign_is_no_credit_at_prepare_and_head(self):
        land, worktree = self.shared, self.shared_worktree
        git = land.world.git
        for name, signed in (("no sign: a merge a person made", None), ("another head's sign", "f" * 40),
                             ("the sign of its own head", "")):
            with self.subTest(name):
                self.fresh()
                publish(land, "other.txt", "main\n")
                git(worktree, "fetch", "--quiet", "origin")
                before = git(worktree, "rev-parse", "HEAD").strip()
                message = ("Merge remote-tracking branch 'origin/main'" if signed is None else
                           f"Merge origin/main into the branch (landing sync of {signed or before})")
                git(worktree, "merge", "--no-ff", "-m", message, "origin/main")
                merge = git(worktree, "rev-parse", "HEAD").strip()
                self.verified(land, worktree)
                holder, attempt = self.holder()
                self.visit(attempt, "lock-sync", 1, "done", {"status": "done", "notes": "n", "tests": [], "merge": merge})

                prepared = self.asked(land, worktree, "prepare", holder)[1]
                headed = self.asked(land, worktree, "head", holder)[1]

                if name.startswith("the sign"):
                    self.assertEqual((prepared["verdict"], headed), ("ready", {"verdict": "clean", "head": merge}))
                else:
                    self.assertEqual((prepared["verdict"], prepared["merge_commit"], prepared["reason"]),
                                     ("unreviewed", merge, "unreviewed"), prepared)
                    self.assertEqual(headed["verdict"], "unreviewed", headed)

    def test_prepare_and_head_answer_unreviewed_for_a_hand_settled_merge_whose_first_parent_is_mains_tip(self):
        land, worktree = self.shared, self.shared_worktree
        git = land.world.git
        branch = git(worktree, "rev-parse", "--abbrev-ref", "HEAD").strip()
        land.commit_files(worktree, {"shared.txt": "branch\n"}, "the branch's side")
        publish(land, "shared.txt", "main\n")
        git(worktree, "fetch", "--quiet", "origin")
        git(worktree, "checkout", "--quiet", "--detach", "origin/main")  # a person merges the branch into main's tip
        with self.assertRaises(subprocess.CalledProcessError):
            git(worktree, "merge", "--no-edit", branch)
        (worktree / "shared.txt").write_text("both\n", encoding="utf-8")
        git(worktree, "add", "shared.txt")
        git(worktree, "commit", "--quiet", "--no-edit")
        merge = git(worktree, "rev-parse", "HEAD").strip()
        git(worktree, "checkout", "--quiet", "-B", branch)
        self.assertEqual(git(worktree, "rev-parse", f"{merge}^1").strip(), git(worktree, "rev-parse", "origin/main").strip())
        self.verified(land, worktree)
        holder, attempt = self.holder()

        for command in ("prepare", "head"):
            with self.subTest(command):
                answer = self.asked(land, worktree, command, holder)[1]
                self.assertEqual((answer["verdict"], answer["merge_commit"], answer["reason"]),
                                 ("unreviewed", merge, "unreviewed"), answer)
        self.visit(attempt, "merge-of", 1, "review", {"verdict": "review", "merge_commit": merge, "head": merge})
        self.visit(attempt, "merge-review", 1, "pass", {"verdict": "pass", "findings": []})
        self.assertEqual(self.asked(land, worktree, "head", holder)[1], {"verdict": "clean", "head": merge})

    def test_head_reads_the_merge_against_a_fresh_tip_under_a_restricted_fetch_refspec(self):
        land, worktree = self.shared, self.shared_worktree
        git = land.world.git
        wanted = git(worktree, "config", "--get-all", "remote.origin.fetch").split()
        git(worktree, "config", "--replace-all", "remote.origin.fetch", "+refs/heads/other:refs/remotes/origin/other")
        self.addCleanup(git, worktree, "config", "--replace-all", "remote.origin.fetch", wanted[0])
        merge = self.hand_settled(land, worktree, fetch=("fetch", "--quiet", "origin", "main"), source="FETCH_HEAD")
        self.assertEqual(git(worktree, "rev-parse", "refs/remotes/origin/main").strip(), land.base)  # the stale ref
        holder, _ = self.holder()

        code, answer = land.call("head", "--worktree-path", str(worktree), "--holder", holder)

        self.assertEqual((code, answer["verdict"], answer["merge_commit"]), (0, "unreviewed", merge), answer)

    def test_prepare_and_head_judge_the_sha_they_captured_when_the_branch_moves_during_the_read(self):
        land, worktree = self.shared, self.shared_worktree
        git = land.world.git
        merge = self.hand_settled(land, worktree)
        self.verified(land, worktree)
        holder, _ = self.holder()
        real = land_tally.merge_reviews

        def moving(*args, **kwargs):
            git(worktree, "reset", "--quiet", "--hard", f"{merge}^1")
            return real(*args, **kwargs)

        with mock.patch.object(land_tally, "merge_reviews", moving):
            code, prepared = land.prepare(holder)
        self.assertEqual((code, prepared["verdict"], prepared["head"], prepared["merge_commit"]),
                         (0, "unreviewed", merge, merge), prepared)
        git(worktree, "reset", "--quiet", "--hard", merge)
        with mock.patch.object(land_tally, "merge_reviews", moving):
            code, headed = land.call("head", "--worktree-path", str(worktree), "--holder", holder)
        self.assertEqual((code, headed["verdict"], headed["head"], headed["merge_commit"]),
                         (0, "unreviewed", merge, merge), headed)

    def test_a_later_refusal_never_hides_an_earlier_one_in_head(self):
        land, worktree = self.shared, self.shared_worktree
        first = land.world.git(worktree, "rev-parse", "HEAD").strip()
        other = land.world.git(worktree, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "commit-tree", "HEAD^{tree}", "-m", "elsewhere").strip()
        holder, attempt = self.holder()
        self.refuse(attempt, first)
        self.refuse(attempt, other, visit=2)  # the replacement merge's refusal overwrote the first in a single-slot read

        code, answer = land.call("head", "--worktree-path", str(worktree), "--holder", holder)

        self.assertEqual((code, answer["verdict"], answer["merge_commit"]), (0, "unreviewed", first), answer)

    def test_a_refused_merge_missing_from_the_repository_is_held_by_nothing(self):
        land, worktree = self.shared, self.shared_worktree
        head = land.world.git(worktree, "rev-parse", "HEAD").strip()
        holder, attempt = self.holder()
        self.refuse(attempt, "1" * 40)  # a merge git pruned: no such object

        code, answer = land.call("head", "--worktree-path", str(worktree), "--holder", holder)

        self.assertEqual((code, answer), (0, {"verdict": "clean", "head": head}))

    def test_release_at_sync_review_names_the_refused_merge_the_head_holds(self):
        land, worktree = self.shared, self.shared_worktree
        head = land.world.git(worktree, "rev-parse", "HEAD").strip()
        holder, attempt = self.holder()
        self.refuse(attempt, head)
        args = ("release", "--repo-root", str(land.fixture.root), "--issue", str(ISSUE), "--repo", SLUG,
                "--holder", holder)

        code, answer = land.call(*args, "--items", json.dumps([{"end": "sync-review"}]))

        self.assertEqual((code, answer), (0, {"verdict": "sync-review", "merge_commit": head,
                                              "named": land_tally.refusal_named(head)}))
        code, answer = land.call(*args, "--items", json.dumps([{"end": "land"}]))
        self.assertEqual((code, answer), (0, {"verdict": "land"}))

    def test_red_answers_presync_behind_without_the_lock_sync_behind_with_it_and_carries_the_failing_names(self):
        land, worktree = self.shared, self.shared_worktree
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
        land, worktree = self.shared, self.shared_worktree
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
        land = self.shared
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
        land, worktree = self.shared, self.shared_worktree
        root = self.run_of("deliver")
        self.enter(self.called(root, "look", 1), "ci-fix")
        attempt = self.called(root, "land-attempt", 2)
        self.visit(attempt, "gate", 1, "red", {"verdict": "red", "failing": ["Fixture Checks"]})
        status, answer = land.call("red", "--holder", f"host-a/{root.name}", "--worktree-path", str(worktree),
                                   "--integration-branch", "main")
        self.assertEqual((status, answer["verdict"]), (0, "checks"), answer)

    def test_sync_fixes_is_spent_by_a_merge_fix_in_the_look_run(self):
        land = self.shared
        root = self.run_of("deliver")
        self.enter(self.called(root, "look", 1), "merge-fix")
        self.called(root, "land-attempt", 2)
        self.assertEqual(land.call("sync-fixes", "--holder", f"host-a/{root.name}"),
                         (0, {"verdict": "spent"}))

    def test_a_holder_without_a_run_is_an_error(self):
        land, _, _ = self.world()
        status, answer = land.call("pending", "--holder", "host-a/9-20261124T090000Z-zzzz")
        self.assertEqual((status, answer["verdict"], answer["error"]), (1, "error", "no_run"))


class Unstartable(ScriptedChild):
    """A child the adapter cannot start."""

    def run(self, argv, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", argv[0])


class ReleaseTest(SharedLandingWorld, LedgerMaker, unittest.TestCase):
    """`free` and `release` free the land lock only at a sha the landing's lock steps held. The lock is scripted: its
    `status` reads `self.lock` (free when none), a `release` frees it and an `acquire` takes it at the head."""

    def world(self, lock: str | None) -> tuple[LandingWorld, str, Path]:
        land = self.shared
        self.lock = lock
        self.child = ScriptedChild({"acquire": self.take, "status": self.status, "release": self.give,
                                    "forget": {"verdict": "forgotten"}})
        install(self, self.child)
        root, _, _, _, attempt = self.delivery()
        self.visit(attempt, "lock", 1, "held", {"verdict": "held", "lock": {"lock_sha": SHA}})
        return land, f"host-a/{root.name}", attempt

    def take(self, argv) -> dict:
        self.lock = SHA
        return lock_line("acquired")

    def status(self, argv) -> dict:
        return lock_line("held_by", self.lock) if self.lock else lock_line("free", None)

    def give(self, argv) -> dict:
        self.lock = None
        return lock_line("released", None)

    def free(self, land: LandingWorld, holder: str) -> tuple[int, dict]:
        return land.call("free", "--repo", SLUG, "--integration-branch", "main", "--holder", holder)

    def release(self, land: LandingWorld, holder: str, attempt: Path, end: str = "checks") -> tuple[int, dict]:
        items = json.dumps([{"end": end, "item": None, "run": attempt.name}])
        return land.call("release", "--repo-root", str(land.fixture.root), "--issue", str(ISSUE),
                         "--repo", SLUG, "--holder", holder, "--items", items)

    def test_free_releases_the_lock_only_at_a_sha_this_landing_held(self):
        land, holder, _ = self.world(SHA)
        status, answer = self.free(land, holder)
        self.assertEqual((status, answer["verdict"]), (0, "released"), answer)
        self.assertEqual((self.lock, self.child.actions()), (None, ["status", "release"]))
        land, holder, _ = self.world(OTHER)
        status, answer = self.free(land, holder)
        self.assertEqual((status, answer["verdict"]), (0, "released"), answer)
        self.assertEqual((self.lock, self.child.actions()), (OTHER, ["status"]))  # another pull request's: left alone

    def test_lock_and_free_take_and_release_the_lock_through_forge_claim_land_children(self):
        land, holder, _ = self.world(None)
        for module, name in ((landing, "CHECK_BOUND_SECONDS"), (landing, "LOCK_BOUND")):
            patcher = mock.patch.object(module, name, getattr(module, name))
            patcher.start()
            self.addCleanup(patcher.stop)
        base = siblings.platform_argv(land_lock_adapter.NAME, land_lock_adapter.ROW)
        tail = ["--repo", SLUG, "--branch", "main", "--sha", SHA]
        with mock.patch.dict(os.environ, {"LANDING_BOUND_SECONDS": "0"}):
            status, taken = land.call("lock", "--repo", SLUG, "--integration-branch", "main", "--head", SHA)
            self.assertEqual((status, taken["verdict"], taken["lock"]["verdict"]), (0, "held", "acquired"), taken)
            self.assertEqual(self.child.argvs, [[*base, "land", "acquire", *tail, "--wait", "--bound", "0"]])
            status, freed = self.free(land, holder)
        self.assertEqual((status, freed["verdict"]), (0, "released"), freed)
        self.assertEqual(self.child.argvs[1:],
                         [[*base, "land", "status", *tail], [*base, "land", "release", *tail, "--tries", "1"]])

    def test_a_status_answer_without_a_sha_is_an_unreleased_lock_not_a_release_or_a_crash(self):
        land, holder, _ = self.world(SHA)
        for line in ({"verdict": "held_by"}, {"verdict": "held_by", "lock_sha": [SHA]}, {"verdict": "bogus"}):
            with self.subTest(line=line):
                children = ScriptedChild({"status": line})
                install(self, children)
                status, freed = self.free(land, holder)
                self.assertEqual((status, freed["verdict"]), (0, "unreleased"), freed)
                self.assertIn("payload_invalid", freed["detail"])
                self.assertEqual(children.actions(), ["status"])

    def test_a_land_lock_child_that_cannot_start_is_a_closed_failure_and_an_unreleased_lock(self):
        land, holder, _ = self.world(SHA)
        install(self, Unstartable())
        status, freed = self.free(land, holder)
        self.assertEqual((status, freed["verdict"]), (0, "unreleased"), freed)
        self.assertIn("payload_invalid", freed["detail"])
        status, taken = land.call("lock", "--repo", SLUG, "--integration-branch", "main", "--head", SHA)
        self.assertEqual((status, taken["verdict"], taken["error"]), (1, "error", "payload_invalid"), taken)

    def test_release_forgets_the_return_registration_through_land_forget(self):
        land, holder, attempt = self.world(SHA)
        self.visit(attempt, "opened", 1, "open", {"verdict": "open", "pr": 7, "head": SHA})
        status, answer = self.release(land, holder, attempt)
        self.assertEqual((status, answer["verdict"]), (0, "checks"), answer)
        base = siblings.platform_argv(land_lock_adapter.NAME, land_lock_adapter.ROW)
        forgets = [argv for argv in self.child.argvs if "forget" in argv]
        self.assertEqual(forgets, [[*base, "land", "forget", "--repo", SLUG, "--branch", "main", "--pr", "7"]])
        self.assertEqual(self.child.argvs[-1], forgets[0])  # after the lock is freed

    def test_release_answers_the_attempt_end_once_the_lock_is_free(self):
        land, holder, attempt = self.world(SHA)
        status, answer = self.release(land, holder, attempt)
        self.assertEqual((status, answer["verdict"]), (0, "checks"), answer)
        self.assertIsNone(self.lock)

    def test_release_passes_awaiting_look_on(self):
        land, holder, attempt = self.world(SHA)
        status, answer = self.release(land, holder, attempt, "awaiting-look")
        self.assertEqual((status, answer["verdict"]), (0, "awaiting-look"), answer)
        self.assertIsNone(self.lock)

    def test_release_frees_a_lock_an_earlier_attempt_of_the_delivery_held(self):
        land = self.shared
        self.lock = SHA
        self.child = ScriptedChild({"status": self.status, "release": self.give, "forget": {"verdict": "forgotten"}})
        install(self, self.child)
        root, _, first, _, second = self.delivery()
        self.visit(first, "lock", 1, "held", {"verdict": "held", "lock": {"lock_sha": SHA}})
        status, answer = self.release(land, f"host-a/{root.name}", second, "unreleased-lock")
        self.assertEqual((status, answer["verdict"]), (0, "unreleased-lock"), answer)
        self.assertIsNone(self.lock)

    def test_a_failed_release_answers_unreleased(self):
        land, holder, attempt = self.world(SHA)
        self.child.script("release", {"verdict": "error", "error": "gh_failed", "detail": "refused", "lock_sha": None,
                                      "pr": None, "by": None})
        status, answer = self.release(land, holder, attempt)
        self.assertEqual((status, answer["verdict"]), (0, "unreleased"), answer)
        self.assertIn("gh_failed", answer["detail"])
        self.assertEqual(self.lock, SHA)


PULL_STATE = ["pr", "view", "12", "--repo", SLUG, "--json", "state,headRefOid"]


class LookedTest(SharedLandingWorld, LedgerMaker, unittest.TestCase):
    """`looked` answers from the delivery's look runs, the pull request and the worktree; `pull --holder` stops."""

    def world(self) -> tuple[LandingWorld, Path, str]:
        """The shared world and its issue worktree as the test starts: a second call in one test starts again."""
        if self.called_world:
            self.fresh()
        self.called_world = True
        land, worktree = self.shared, self.shared_worktree
        return land, worktree, land.world.git(worktree, "rev-parse", "HEAD").strip()

    def fresh(self) -> None:
        super().fresh()
        self.called_world = False

    def delivery(self, *runs: list[tuple[str, str, dict]]) -> str:
        """The holder of a delivery with one look run per list of `(step, outcome, result)` visits."""
        root = self.run_of("deliver")
        for visit, steps in enumerate(runs, 1):
            look = self.run_of("look", parent=root)
            self.call(root, look, visit)
            for at, (step, outcome, result) in enumerate(steps):
                self.visit(look, step, 1 + sum(1 for earlier, _, _ in steps[:at] if earlier == step), outcome, result)
        return f"host-a/{root.name}"

    def looked(self, land: LandingWorld, holder: str, commit: str | None = None) -> tuple[int, dict]:
        extra = ("--commit", commit) if commit else ()
        return land.call("looked", "--repo-root", str(land.fixture.root), "--issue", str(ISSUE),
                         "--repo", SLUG, "--holder", holder, *extra)

    def placed(self, land: LandingWorld, worktree: Path, base: str, head: str) -> tuple[str, str, dict]:
        """The `answer-placed` visit of a look run that placed an answer fix over `base` with the worktree at `head`."""
        branch = land.world.git(worktree, "rev-parse", "--abbrev-ref", "HEAD").strip()
        return ("answer-placed", "placed", {"verdict": "placed", "worktree_path": str(worktree), "branch": branch,
                                             "integration_branch": "main", "head": head, "base": base, "read": False})

    def rejected(self, land: LandingWorld, worktree: Path, h0: str, a: str) -> str:
        """The holder of a delivery whose first look run placed an answer fix at `h0`, committed `a` and had the
        review reject it before any pull request was opened, and whose second run is the plain continue."""
        return self.delivery([self.placed(land, worktree, h0, h0), ("answer-bound", "answer", {}),
                              ("answer-fix", "done", {}),
                              ("answer-fixed", "committed", {"verdict": "committed", "start_head": h0, "commit": a,
                                                             "notes": "n"}),
                              ("answer-review", "pass", {}), ("answer-graded", "findings", {})], [])

    def reads(self, head: str, verdict: str = "needed") -> tuple[list, list]:
        """A look run that opened the pull request numbered 12 at `head` and read the look, then the current run."""
        return ([("opened", "open", {"verdict": "open", "pr": 12, "head": head}),
                 ("answer", verdict, {"verdict": verdict, "pr": 12, "head": head})], [])

    def test_looked_is_open_when_the_look_read_names_the_published_head(self):
        land, worktree, _ = self.world()
        head = land.commit(worktree, "published.txt")
        reads = self.reads(head)
        self.assertEqual(reads[0][1][2], {"verdict": "needed", "pr": 12, "head": head})
        land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": head})
        status, answer = self.looked(land, self.delivery(*reads))
        self.assertEqual((status, answer["verdict"], answer["pr"], answer["head"]), (0, "open", 12, head), answer)
        self.assertEqual({key: answer[key] for key in ("worktree_path", "integration_branch")},
                         {"worktree_path": str(worktree), "integration_branch": "main"})
        self.assertIn("branch", answer)
        self.assertEqual(land.world.git(worktree, "rev-parse", answer["branch"]).strip(), head)
        with self.assertRaises(subprocess.CalledProcessError) as merged:
            land.world.git(worktree, "merge-base", "--is-ancestor", head, "origin/main")
        self.assertEqual(merged.exception.returncode, 1, "the published head is already merged into origin/main")

    def test_looked_is_open_for_the_published_head_whether_or_not_the_base_moved_since_the_owner_was_asked(self):
        land, _, head = self.world()
        land.world.advance(land.fixture.root, "main")
        land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": head})
        status, answer = self.looked(land, self.delivery(*self.reads(head)))
        self.assertEqual((status, answer["verdict"], answer["pr"], answer["head"]), (0, "open", 12, head), answer)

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

    def answer_place(self, land: LandingWorld, holder: str) -> tuple[int, dict]:
        return land.call("answer-place", "--repo-root", str(land.fixture.root), "--issue", str(ISSUE),
                         "--holder", holder)

    def test_answer_place_names_the_worktree_its_head_and_the_published_base(self):
        land, worktree, head = self.world()
        local = land.commit(worktree, "earlier.txt")
        opened = [("opened", "open", {"verdict": "open", "pr": 12, "head": head})]
        holder = self.delivery(opened)
        land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": head})
        _, where = self.looked(land, holder)

        status, answer = self.answer_place(land, holder)

        self.assertEqual(status, 0, answer)
        self.assertEqual(answer, {"verdict": "placed", "worktree_path": str(worktree), "branch": where["branch"],
                                  "integration_branch": where["integration_branch"], "head": local, "base": head,
                                  "read": True})

    def test_answer_place_takes_the_base_from_the_ledger_when_the_remote_tracking_ref_is_gone(self):
        land, worktree, head = self.world()
        land.commit(worktree, "earlier.txt")
        branch = land.world.git(worktree, "rev-parse", "--abbrev-ref", "HEAD").strip()
        ref = f"refs/remotes/origin/{branch}"
        if land.world.git(worktree, "for-each-ref", ref).strip():
            land.world.git(worktree, "update-ref", "-d", ref)
        self.assertEqual(land.world.git(worktree, "for-each-ref", ref).strip(), "")
        opened = [("opened", "open", {"verdict": "open", "pr": 12, "head": head})]
        status, answer = self.answer_place(land, self.delivery(opened))
        self.assertEqual((status, answer["verdict"], answer["base"]), (0, "placed", head), answer)
        land, worktree, head = self.world()
        status, answer = self.answer_place(land, self.delivery([]))
        self.assertEqual((status, answer["verdict"], answer["base"]), (0, "placed", answer["head"]), answer)
        self.assertEqual(answer["head"], head)

    def test_answer_place_refuses_a_worktree_with_uncommitted_tracked_edits(self):
        land, worktree, head = self.world()
        tracked = land.world.git(worktree, "ls-files").split()[0]
        (worktree / tracked).write_text("edited\n", encoding="utf-8")
        opened = [("opened", "open", {"verdict": "open", "pr": 12, "head": head})]
        status, answer = self.answer_place(land, self.delivery(opened))
        self.assertEqual((status, answer["verdict"], answer["error"]), (1, "error", "dirty_worktree"), answer)

    def test_answer_place_refuses_a_published_head_that_is_not_under_head(self):
        land, worktree, head = self.world()
        tree = land.world.git(worktree, "rev-parse", "HEAD^{tree}").strip()
        side = land.world.git(worktree, "commit-tree", tree, "-m", "side").strip()
        opened = [("opened", "open", {"verdict": "open", "pr": 12, "head": side})]
        status, answer = self.answer_place(land, self.delivery(opened))
        self.assertEqual((status, answer["verdict"], answer["error"]), (1, "error", "base_unreachable"), answer)

    def test_answer_place_refuses_a_worktree_checked_out_on_another_branch_at_the_same_commit(self):
        land, worktree, head = self.world()
        land.world.git(worktree, "checkout", "-b", "elsewhere")
        status, answer = self.answer_place(land, self.delivery([]))
        self.assertEqual((status, answer["verdict"], answer["error"]), (1, "error", "wrong_branch"), answer)

    def test_answer_place_works_in_the_worktree_it_is_bound_to_not_the_one_the_issue_derives(self):
        land, worktree, head = self.world()
        other = worktree.parent / "bound-elsewhere"
        land.world.git(land.fixture.root, "worktree", "add", "--no-track", "-b", "bound-branch", str(other), "origin/main")
        self.addCleanup(lambda: (land.world.git(land.fixture.root, "worktree", "remove", "--force", str(other)),
                                 land.world.git(land.fixture.root, "branch", "-D", "bound-branch")))
        land.world.git(other, "config", "user.email", "t@example.test")
        land.world.git(other, "config", "user.name", "t")
        moved = land.commit(other, "bound.txt")
        flags = ("--worktree-path", str(other), "--branch", "bound-branch", "--integration-branch", "main")

        status, answer = land.call("answer-place", "--repo-root", str(land.fixture.root), "--issue", str(ISSUE),
                                   "--holder", self.delivery([]), *flags)

        self.assertEqual(status, 0, answer)
        self.assertEqual(answer, {"verdict": "placed", "worktree_path": str(other), "branch": "bound-branch",
                                  "integration_branch": "main", "head": moved, "base": moved, "read": True})
        self.assertNotEqual(moved, head)

    def answered_build(self, *, applied: bool) -> str:
        """The holder of a direct build the owner answered at its `task` stop, whose `answer-apply` session started (its
        process read the answer) and was cut; with `applied` the session also finished and took its transition."""
        root = self.run_of("direct")
        stamp = {"at": land_ledger_support.AT}
        for event in ({"event": "stop_reached", "step": "implement", "stop": "task", "need": "owner-decision"},
                      {"event": "run_continued", "step": "implement", "answer": "use the other name\n"},
                      {"event": "process_started", "step": "answer-apply", "visit": 1, "pid": 5,
                       "started": land_ledger_support.AT, "answered": True}):
            engine_ledger.append_event(root, {**stamp, **event})
        self.enter(root, "answer-apply", 1)
        if applied:
            engine_ledger.append_event(root, {**stamp, "event": "transition_taken", "step": "answer-apply", "visit": 1,
                                              "outcome": "done", "to": "implement"})
        return f"host-a/{root.name}"

    def test_answer_place_places_a_cut_answer_apply_again_as_unread(self):
        """The `answer-apply` session was killed and the preflight rewound the run: the session's process read the
        answer, but its change was never made, so the placement after the rewind must not call the answer read."""
        land, worktree, head = self.world()

        status, answer = self.answer_place(land, self.answered_build(applied=False))

        self.assertEqual((status, answer["verdict"], answer["head"], answer["read"]), (0, "placed", head, False), answer)

    def test_answer_place_places_a_cut_answer_apply_over_the_edits_it_left(self):
        """The killed session left uncommitted edits: the placement is the one that lets the next session finish them,
        not the `dirty_worktree` error that would drop the answer."""
        land, worktree, head = self.world()
        tracked = land.world.git(worktree, "ls-files").split()[0]
        (worktree / tracked).write_text("edited\n", encoding="utf-8")

        status, answer = self.answer_place(land, self.answered_build(applied=False))

        self.assertEqual((status, answer["verdict"], answer["head"], answer["read"]), (0, "placed", head, False), answer)

    def test_answer_place_calls_a_finished_answer_apply_read_and_refuses_edits_after_it(self):
        land, worktree, head = self.world()
        holder = self.answered_build(applied=True)

        status, answer = self.answer_place(land, holder)
        self.assertEqual((status, answer["verdict"], answer["read"]), (0, "placed", True), answer)

        tracked = land.world.git(worktree, "ls-files").split()[0]
        (worktree / tracked).write_text("edited\n", encoding="utf-8")
        status, answer = self.answer_place(land, holder)
        self.assertEqual((status, answer["verdict"], answer["error"]), (1, "error", "dirty_worktree"), answer)

    def test_answer_place_refuses_a_binding_that_is_not_all_three_flags(self):
        land, worktree, _ = self.world()
        status, answer = land.call("answer-place", "--repo-root", str(land.fixture.root), "--issue", str(ISSUE),
                                   "--holder", self.delivery([]), "--worktree-path", str(worktree))
        self.assertEqual((status, answer["verdict"], answer["error"]), (1, "error", "usage"), answer)

    def test_an_answer_fix_cut_before_its_check_is_placed_again_as_unread_and_holds_a_plain_looked(self):
        """The fixer committed and the run was cut before `answer-fixed` recorded a verdict: the fixer's process marked
        the answer read, but the fix was never checked or reviewed. A resume places it again as unread over the
        original placement's base (the review covers the fixer's commit), and a plain `looked` stops at the commit."""
        land, worktree, head = self.world()
        local = land.commit(worktree, "fix.txt")
        cut = [self.placed(land, worktree, head, head), ("answer-bound", "answer", {}), ("answer-fix", "done", {})]
        holder = self.delivery(cut)

        status, answer = self.answer_place(land, holder)
        self.assertEqual(status, 0, answer)
        self.assertEqual({key: answer[key] for key in ("verdict", "head", "base", "read")},
                         {"verdict": "placed", "head": local, "base": head, "read": False})
        status, answer = self.looked(land, holder)
        self.assertEqual((status, answer["verdict"], answer["worktree"]), (0, "moved", local), answer)

        checked = [*cut, ("answer-fixed", "committed", {"commit": local}), ("answer-review", "pass", {}),
                   ("answer-graded", "clear", {})]
        status, answer = self.answer_place(land, self.delivery(checked))
        self.assertEqual((status, answer["read"], answer["base"]), (0, True, local), answer)

    def test_a_cut_answer_fix_that_made_no_commit_leaves_no_answer_commit_owed(self):
        """The fix was cut after its fixer started, resumed and checked `unchanged` over an empty range: a reviewed
        commit made since is not held by an answer flag that nothing could lower, before or after publication."""
        for cut in (False, True):
            with self.subTest(cut=cut, published=False):
                land, worktree, head = self.world()
                fix = [self.placed(land, worktree, head, head), ("answer-bound", "answer", {}),
                       ("answer-fix", "done", {})]
                run = [*(fix if cut else []), *fix,
                       ("answer-fixed", "unchanged", {"verdict": "unchanged", "start_head": head, "commit": head}),
                       ("relooked", "first", {"verdict": "first"})]
                land.commit(worktree, "verified-fix.txt")
                status, answer = self.looked(land, self.delivery(run, []))
                self.assertEqual((status, answer["verdict"]), (0, "first"), answer)
            with self.subTest(cut=cut, published=True):
                land, worktree, head = self.world()
                fix = [self.placed(land, worktree, head, head), ("answer-bound", "answer", {}),
                       ("answer-fix", "done", {})]
                run = [*(fix if cut else []), *fix,
                       ("answer-fixed", "unchanged", {"verdict": "unchanged", "start_head": head, "commit": head}),
                       ("relooked", "first", {"verdict": "first"})]
                opened = [("opened", "open", {"verdict": "open", "pr": 12, "head": head})]
                made = land.commit(worktree, "owner.txt")
                owner = [("owner-fix", "done", {}),
                         ("owner-fixed", "committed", {"verdict": "committed", "start_head": head, "commit": made}),
                         ("owner-review", "pass", {}), ("owner-graded", "clear", {})]
                land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": head})
                status, answer = self.looked(land, self.delivery(opened, run, owner, []))
                self.assertEqual((status, answer["verdict"]), (0, "first"), answer)

    def test_an_unchanged_answer_fix_over_an_unreviewed_answer_commit_is_committed_for_its_review(self):
        """The owner answers that the commit an earlier answer fix left (its review returned no reply) already
        satisfies the request: the fixer changes nothing, and the pending range goes to the answer review."""
        land, worktree, head = self.world()
        local = land.commit(worktree, "fix.txt")
        reply = {"status": "done", "start_head": local, "commit": local, "tests": [], "notes": "already done"}
        first = [self.placed(land, worktree, head, head), ("answer-fix", "done", {}),
                 ("answer-fixed", "committed", {"commit": local}), ("answer-review", "no-reply", {})]
        args = ("--worktree-path", str(worktree), "--head", local)
        for name, runs, extra, want in (
                ("pending", [first, [("answer-fix", "done", reply)]], ("--base", head), "committed"),
                ("no base given", [first, [("answer-fix", "done", reply)]], (), "unchanged"),
                ("base is head", [first, [("answer-fix", "done", reply)]], ("--base", local), "unchanged"),
                ("reviewed", [[*first, ("answer-graded", "clear", {})], [("answer-fix", "done", reply)]],
                 ("--base", head), "unchanged")):
            with self.subTest(name):
                status, answer = land.call("fixed", "--holder", self.delivery(*runs), *args, *extra)
                self.assertEqual((status, answer["verdict"], answer["commit"]), (0, want, local), answer)

    def test_looked_without_a_commit_stays_moved_for_a_worktree_past_the_commit_a_moved_relook_covered(self):
        """The reviewed commit stays held after `relooked` stopped `moved`: a continue's plain `looked` cannot take a
        later commit no review passed, and takes the reviewed commit again once the worktree is back at it."""
        for name, advanced, want in (("advanced", True, "moved"), ("at the reviewed commit", False, "first")):
            with self.subTest(name):
                land, worktree, head = self.world()
                reviewed = later = land.commit(worktree, "a.txt")
                if advanced:
                    later = land.commit(worktree, "b.txt")
                run = [self.placed(land, worktree, head, head), ("answer-fix", "done", {}),
                       ("answer-fixed", "committed", {"commit": reviewed}), ("answer-review", "pass", {}),
                       ("answer-graded", "clear", {}), ("relooked", "moved", {"verdict": "moved"})]
                status, answer = self.looked(land, self.delivery(run, []))
                self.assertEqual((status, answer["verdict"]), (0, want), answer)
                if advanced:
                    self.assertEqual((answer["worktree"], answer["head"]), (later, None))

    def test_a_cut_answer_fix_is_judged_from_the_worktree(self):
        land, worktree, head = self.world()
        tip = land.commit(worktree, "fix.txt")
        args = ("--worktree-path", str(worktree), "--head", head)
        cut = self.delivery([("answer-fix", "no-reply", {})])
        status, answer = land.call("fixed", "--holder", cut, *args)
        self.assertEqual((status, answer), (0, {"verdict": "committed", "start_head": head, "commit": tip,
                                                "notes": landing.CUT_FIX_NOTES}))
        reply = {"status": "done", "start_head": head, "commit": tip, "tests": ["t"], "notes": "n", "declines": []}
        replied = self.delivery([("answer-fix", "done", reply)])
        status, answer = land.call("fixed", "--holder", replied, *args)
        self.assertEqual((status, answer), (0, {"verdict": "committed", "start_head": head, "commit": tip,
                                                "notes": "n"}))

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

    def test_looked_is_first_for_a_repair_commit_after_a_verify_fix_retested_in_the_looks_own_verify_run(self):
        """A CI fix passed its review, the look's nested verify run fixed a failure and retested, and the owner then
        committed a repair: the worktree is a commit distinct from the reviewed fix, and `looked` still answers
        `first` for it; a verify fix no retest followed stays `moved`."""
        for retest, want in ((True, "first"), (False, "moved")):
            with self.subTest(retest=retest):
                land, worktree, head = self.world()
                land.commit(worktree, "fix.txt")
                repair = land.commit(worktree, "repair.txt")
                land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": head})
                root = self.run_of("deliver")
                look = self.run_of("look", parent=root)
                verify = self.run_of("verify", parent=look)
                self.call(root, look, 1)
                self.call(look, verify, 1)
                self.visit(look, "opened", 1, "open", {"verdict": "open", "pr": 12, "head": head})
                for step, outcome in (("ci-fixed", "committed"), ("ci-review", "pass"), ("prepare", "unverified")):
                    self.visit(look, step, 1, outcome, {})
                self.visit(verify, "fixed", 1, "done", {})
                if retest:
                    self.visit(verify, "retested", 1, "done", {})
                status, answer = self.looked(land, f"host-a/{root.name}")
                self.assertEqual((status, answer["verdict"]), (0, want), answer)
                self.assertNotEqual(repair, head)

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
            for step, asked in (("ci-fixed", False), ("owner-fixed", True), ("answer-fixed", False)):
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

    def test_looked_holds_a_rejected_answer_commit_before_the_first_publication(self):
        land, worktree, h0 = self.world()
        a = land.commit(worktree, "answer.txt")
        holder = self.rejected(land, worktree, h0, a)
        before = land.world.git(worktree, "ls-remote", "origin")

        status, answer = self.looked(land, holder)
        placed = land.call("answer-place", "--repo-root", str(land.fixture.root), "--issue", str(ISSUE),
                           "--holder", holder)

        self.assertEqual((status, answer["verdict"], answer["worktree"]), (0, "moved", a), answer)
        self.assertEqual(land.world.git(worktree, "ls-remote", "origin"), before)
        self.assertEqual((placed[1]["base"], placed[1]["head"]), (h0, a), placed)

    def test_looked_is_moved_when_the_worktree_left_the_commit_the_answer_review_covered(self):
        with self.subTest(case="published"):
            land, worktree, h = self.world()
            land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": h})
            a = land.commit(worktree, "answer.txt")
            holder = self.delivery([("opened", "open", {"verdict": "open", "pr": 12, "head": h})],
                                   [("answer-fixed", "committed", {}), ("answer-graded", "clear", {})])
            self.assertEqual(self.looked(land, holder, commit=a)[1]["verdict"], "first")
            b = land.commit(worktree, "other.txt")
            status, answer = self.looked(land, holder, commit=a)
            self.assertEqual((status, answer["verdict"], answer["worktree"]), (0, "moved", b), answer)
        with self.subTest(case="unchanged"):
            land, worktree, h = self.world()
            land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": h})
            holder = self.delivery([("opened", "open", {"verdict": "open", "pr": 12, "head": h})],
                                   [("answer-fixed", "unchanged", {})])
            land.commit(worktree, "other.txt")
            status, answer = self.looked(land, holder, commit=h)
            self.assertEqual((status, answer["verdict"]), (0, "moved"), answer)
        with self.subTest(case="not published"):
            land, worktree, h0 = self.world()
            a = land.commit(worktree, "answer.txt")
            holder = self.delivery([self.placed(land, worktree, h0, h0), ("answer-fixed", "committed", {}),
                                    ("answer-graded", "clear", {})])
            self.assertEqual(self.looked(land, holder, commit=a)[1]["verdict"], "first")
            land.commit(worktree, "other.txt")
            status, answer = self.looked(land, holder, commit=a)
            self.assertEqual((status, answer["verdict"], answer["pr"], answer["head"], answer["remote"]),
                             (0, "moved", None, None, None), answer)

    def test_looked_is_moved_after_an_answer_fix_whose_check_failed(self):
        for outcome in ("error", "refused"):
            with self.subTest(outcome=outcome):
                land, worktree, h = self.world()
                land.forge.respond_json("gh", PULL_STATE, {"state": "OPEN", "headRefOid": h})
                a = land.commit(worktree, "answer.txt")
                holder = self.delivery([("opened", "open", {"verdict": "open", "pr": 12, "head": h})],
                                       [("answer-fixed", outcome, {})])
                status, answer = self.looked(land, holder)
                self.assertEqual((status, answer["verdict"], answer["worktree"], answer["remote"]),
                                 (0, "moved", a, h), answer)

    def test_answer_place_takes_the_base_a_pending_review_must_cover(self):
        with self.subTest(case="pending"):
            land, worktree, h0 = self.world()
            a = land.commit(worktree, "answer.txt")
            holder = self.rejected(land, worktree, h0, a)
            self.assertEqual(self.answer_place(land, holder)[1]["base"], h0)
            b = land.commit(worktree, "next.txt")
            holder = self.delivery([self.placed(land, worktree, h0, h0), ("answer-fixed", "committed", {}),
                                    ("answer-graded", "findings", {})], [],
                                   [self.placed(land, worktree, h0, a), ("answer-fixed", "committed", {}),
                                    ("answer-graded", "findings", {})])
            status, answer = self.answer_place(land, holder)
            self.assertEqual((status, answer["base"], answer["head"]), (0, h0, b), answer)
        with self.subTest(case="settled"):
            land, worktree, h0 = self.world()
            a = land.commit(worktree, "answer.txt")
            holder = self.delivery([self.placed(land, worktree, h0, h0), ("answer-fixed", "committed", {}),
                                    ("answer-graded", "clear", {})], [])
            status, answer = self.answer_place(land, holder)
            self.assertEqual((status, answer["base"]), (0, a), answer)
        with self.subTest(case="unknown"):
            land, worktree, _ = self.world()
            land.commit(worktree, "answer.txt")
            status, answer = self.answer_place(land, self.delivery([("answer-fixed", "committed", {})]))
            self.assertEqual((status, answer["verdict"], answer["error"]), (1, "error", "review_base_unknown"), answer)

    def verify_fix_pending(self, *earlier: list[tuple[str, str, dict]]) -> str:
        """The holder of a delivery whose look run, before any publication, called a verify child that committed a
        fix (`fixed` `done`) whose review said nothing (`fix-review` `no-reply`), after the `earlier` look runs."""
        root = self.run_of("deliver")
        for visit, steps in enumerate(earlier, 1):
            past = self.run_of("look", parent=root)
            self.call(root, past, visit)
            for at, (step, outcome, result) in enumerate(steps):
                self.visit(past, step, 1 + sum(1 for before, _, _ in steps[:at] if before == step), outcome, result)
        look = self.run_of("look", parent=root)
        self.call(root, look, len(earlier) + 1)
        verify = self.run_of("verify", parent=look)
        self.call(look, verify, 1)
        self.visit(verify, "fixed", 1, "done", {})
        self.visit(verify, "fix-review", 1, "no-reply", {})
        return f"host-a/{root.name}"

    def test_looked_is_first_before_publication_for_a_verify_fix_no_answer_fix_made(self):
        with self.subTest(case="no placement"):
            land, worktree, _ = self.world()
            land.commit(worktree, "verify-fix.txt")
            status, answer = self.looked(land, self.verify_fix_pending())
            self.assertEqual((status, answer["verdict"]), (0, "first"), answer)
        with self.subTest(case="after a settled answer fix"):
            land, worktree, h0 = self.world()
            a = land.commit(worktree, "answer.txt")
            land.commit(worktree, "verify-fix.txt")
            holder = self.verify_fix_pending([self.placed(land, worktree, h0, h0), ("answer-fixed", "committed", {}),
                                              ("answer-graded", "clear", {})])
            status, answer = self.looked(land, holder)
            self.assertEqual((status, answer["verdict"]), (0, "first"), answer)
            self.assertNotEqual(a, answer.get("worktree"))

    def test_answer_place_places_over_the_head_for_a_verify_fix_no_answer_fix_made(self):
        land, worktree, _ = self.world()
        fix = land.commit(worktree, "verify-fix.txt")
        status, answer = self.answer_place(land, self.verify_fix_pending())
        self.assertEqual((status, answer["verdict"], answer["base"], answer["head"]), (0, "placed", fix, fix), answer)

    def test_looked_is_first_for_a_failed_answer_check_that_left_no_commit(self):
        land, worktree, h0 = self.world()
        holder = self.delivery([self.placed(land, worktree, h0, h0), ("answer-fixed", "error", {})])
        status, answer = self.looked(land, holder)
        self.assertEqual((status, answer["verdict"]), (0, "first"), answer)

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


class HeadTest(Holders, unittest.TestCase):
    def test_head_answers_clean_for_an_untracked_file_and_dirty_for_a_tracked_edit(self):
        land = LandingWorld(self, fixtures=FIXTURES)
        worktree = land.worktree()
        head = land.world.git(worktree, "rev-parse", "HEAD").strip()
        self.use_home(Path(land.env["HOME"]))
        args = ("head", "--worktree-path", str(worktree), "--holder", self.holder()[0])
        self.assertEqual(land.call(*args), (0, {"verdict": "clean", "head": head}))
        (worktree / "stray.txt").write_text("x\n", encoding="utf-8")
        self.assertEqual(land.call(*args), (0, {"verdict": "clean", "head": head}))
        with (worktree / "README.md").open("a", encoding="utf-8") as handle:  # not a projection, which the resolver reads
            handle.write("edit\n")
        self.assertEqual(land.call(*args), (0, {"verdict": "dirty", "head": head}))


class ProbeTest(SharedLandingWorld, unittest.TestCase):
    def probe(self, land: LandingWorld, worktree: Path, branch: str = "main") -> tuple[int, dict]:
        return land.call("probe", "--worktree-path", str(worktree), "--integration-branch", branch)

    def test_probe_answers_conflicted_with_the_files_when_the_base_changed_the_same_lines(self):
        land, worktree = self.shared, self.shared_worktree
        commit_text(land, worktree, "fixture/farewell.py", "one\n")
        publish(land, "fixture/farewell.py", "two\n")
        status, answer = self.probe(land, worktree)
        self.assertEqual((status, answer), (0, {"verdict": "conflicted", "files": ["fixture/farewell.py"]}))
        self.assertEqual(land.world.git(worktree, "status", "--porcelain"), "")

    def test_probe_answers_clean_when_up_to_date_and_behind_when_main_moved_without_a_conflict(self):
        land, worktree = self.shared, self.shared_worktree
        commit_text(land, worktree, "mine.txt", "mine\n")
        self.assertEqual(self.probe(land, worktree), (0, {"verdict": "clean", "files": []}))
        publish(land, "theirs.txt", "theirs\n")
        self.assertEqual(self.probe(land, worktree), (0, {"verdict": "behind", "files": []}))
        self.assertEqual(land.world.git(worktree, "status", "--porcelain"), "")

    def test_probe_answers_error_for_a_missing_integration_branch(self):
        status, answer = self.probe(self.shared, self.shared_worktree, "absent")
        self.assertEqual((status, answer["verdict"], answer["error"]), (1, "error", "probe_failed"), answer)


class FixedTest(unittest.TestCase):
    def test_each_reply_reads_its_verdict(self):
        tests = json.dumps(["python3 -m unittest"])
        # with no `--worktree-path` a fix that is not the head cannot be seen to be one commit on it: never accepted
        rows = (("committed", "done", SHA, OTHER, tests, "", "not-done"),
                ("committed with no test", "done", SHA, OTHER, "[]", "", "untested"),
                ("committed with tests not json", "done", SHA, OTHER, "not json", "", "untested"),
                ("committed with tests not strings", "done", SHA, OTHER, "[1]", "", "untested"),
                ("committed with a blank test", "done", SHA, OTHER, '[""]', "", "untested"),
                ("committed with only blank tests", "done", SHA, OTHER, '["  ", "\\t"]', "", "untested"),
                ("committed with one test among others", "done", SHA, OTHER, '["cmd", 1]', "", "not-done"),
                ("committed with a blank and a real test", "done", SHA, OTHER, '["", "cmd"]', "", "not-done"),
                ("untested before not-done", "blocked", SHA, OTHER, "[]", "", "untested"),
                ("blocked", "blocked", SHA, OTHER, tests, "", "not-done"),
                ("started elsewhere", "done", OTHER, SHA, tests, "", "not-done"),
                ("no commit", "done", SHA, "", tests, "", "not-done"),
                # nor can an unchanged reply be seen to leave the worktree at the head: a fixer's second commit hides there
                ("unchanged", "done", SHA, SHA, "[]", "already fine", "not-done"),
                ("silent", "done", SHA, SHA, "[]", "  ", "not-done"))
        for name, status, start, commit, given, notes, want in rows:
            with self.subTest(name):
                answer = lock_main(self, "fixed", "--status", status, "--start-head", start, "--commit", commit,
                                   "--tests", given, "--notes", notes, "--head", SHA)
                self.assertEqual(answer, (0, {"verdict": want}))


class FixedOneCommitTest(SharedLandingWorld, unittest.TestCase):
    """`fixed --worktree-path`: a reported commit must be the worktree's tip with the head as its sole parent."""

    def fixed(self, land: LandingWorld, worktree: Path, start: str, commit: str) -> dict:
        status, answer = land.call("fixed", "--status", "done", "--start-head", start, "--commit", commit,
                                   "--tests", json.dumps(["python3 -m unittest"]), "--notes", "n",
                                   "--head", start, "--worktree-path", str(worktree))
        self.assertEqual(status, 0, answer)
        return answer

    def test_a_fix_is_committed_only_when_it_is_one_commit_on_the_head_and_the_tip(self):
        land, worktree = self.shared, self.shared_worktree
        head = land.world.git(worktree, "rev-parse", "HEAD").strip()
        first = land.commit(worktree, "one.txt")
        self.assertEqual(self.fixed(land, worktree, head, first), {"verdict": "committed"})
        second = land.commit(worktree, "two.txt")
        self.assertEqual(self.fixed(land, worktree, head, second), {"verdict": "not-done"})
        self.assertEqual(self.fixed(land, worktree, head, first), {"verdict": "not-done"})
        self.assertEqual(self.fixed(land, worktree, head, "f" * 40), {"verdict": "not-done"})

    def test_an_unchanged_reply_whose_worktree_tip_moved_is_not_done(self):
        land, worktree = self.shared, self.shared_worktree
        head = land.world.git(worktree, "rev-parse", "HEAD").strip()
        land.commit(worktree, "hidden.txt")
        self.assertEqual(self.fixed(land, worktree, head, head), {"verdict": "not-done"})
        self.fresh()
        self.assertEqual(land.world.git(worktree, "rev-parse", "HEAD").strip(), head)
        self.assertEqual(self.fixed(land, worktree, head, head), {"verdict": "unchanged"})

    def test_a_fix_that_is_a_merge_commit_is_not_done(self):
        land, worktree = self.shared, self.shared_worktree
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
        forge.answer_in_process(forge_api)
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


class BodyRefreshTest(unittest.TestCase):
    """`body` replaces the findings of the engine's own pull request body, and only that body."""

    LEAD = "Closes #41. Delivered by the engine."
    VIEW = ["api", f"repos/{SLUG}/pulls/7"]
    PATCH = ["api", "-X", "PATCH", f"repos/{SLUG}/pulls/7"]

    def refresh(self, current: str, fresh: str) -> tuple[int, dict, list[list[str]]]:
        forge = ForgeWorld(self)
        forge.answer_in_process(forge_api)
        forge.respond_json("gh", self.VIEW, {"body": current})
        forge.respond_json("gh", [*self.PATCH, "-f", f"body={fresh}"], {})
        status, answer = lock_main(self, "body", "--repo", SLUG, "--pr", "7", "--body", fresh)
        return status, answer, [a for a in forge.argvs("gh") if a[:3] == self.PATCH[:3]]

    def test_a_stale_findings_section_is_replaced_by_the_pushed_heads(self):
        fresh = f"{self.LEAD} Size findings: B17 big.py:1600 0->1600"
        status, answer, writes = self.refresh(f"{self.LEAD} Size findings: B17 old.py:1520 0->1520", fresh)
        self.assertEqual((status, answer), (0, {"verdict": "refreshed"}))
        self.assertEqual(writes, [[*self.PATCH, "-f", f"body={fresh}"]])

    def test_a_section_that_is_gone_is_removed_and_an_equal_one_is_left(self):
        status, answer, writes = self.refresh(f"{self.LEAD} Size findings: B17 old.py:1520 0->1520", self.LEAD)
        self.assertEqual((status, answer, len(writes)), (0, {"verdict": "refreshed"}, 1))
        status, answer, writes = self.refresh(self.LEAD, self.LEAD)
        self.assertEqual((status, answer, writes), (0, {"verdict": "unchanged"}, []))

    def test_a_body_someone_else_wrote_is_left(self):
        status, answer, writes = self.refresh("A reviewer's own words.", f"{self.LEAD} Size findings: B17 a.py:1 0->1")
        self.assertEqual((status, answer, writes), (0, {"verdict": "unchanged"}, []))


class LandingBodyTest(Holders, unittest.TestCase):
    """The body of a land attempt's pull request ends in the head the attempt pushed."""

    LEAD = "Closes #41. Delivered by the engine."
    VIEW = ["api", f"repos/{SLUG}/pulls/7"]
    PATCH = ["api", "-X", "PATCH", f"repos/{SLUG}/pulls/7"]
    OLD, NEW = "a" * 40, "b" * 40

    def test_a_landing_body_ends_in_the_accepted_head(self):
        land = LandingWorld(self, fixtures=FIXTURES)
        worktree = land.worktree()
        with mock.patch.dict(os.environ, land.env):
            verified_tree.run(worktree)
        self.use_home(Path(land.env["HOME"]))
        code, ready = land.prepare(self.holder()[0])
        self.assertEqual((code, ready["verdict"]), (0, "ready"), ready)
        self.assertEqual(ready["body"], f"{self.LEAD} Accepted head: {ready['head']}")

        findings = f"{self.LEAD} Size findings: B17 big.py:1600 0->1600"
        forge = ForgeWorld(self)
        forge.respond_json("gh", self.VIEW, {"body": f"{findings} Accepted head: {self.OLD}"})
        fresh = f"{findings} Accepted head: {self.NEW}"
        forge.respond_json("gh", [*self.PATCH, "-f", f"body={fresh}"], {})
        status, answer = lock_main(self, "body", "--repo", SLUG, "--pr", "7", "--head", self.NEW,
                                   "--body", f"{findings} Accepted head: {self.OLD}")
        self.assertEqual((status, answer), (0, {"verdict": "refreshed"}))
        writes = [a for a in forge.argvs("gh") if a[:3] == self.PATCH[:3]]
        self.assertEqual(writes, [[*self.PATCH, "-f", f"body={fresh}"]])

    def test_a_refresh_at_the_head_the_body_names_is_unchanged_and_a_foreign_body_is_left(self):
        for current, head, name in ((f"{self.LEAD} Accepted head: {self.NEW}", self.NEW, "equal"),
                                    ("A reviewer's own words.", self.NEW, "foreign")):
            with self.subTest(name):
                forge = ForgeWorld(self)
                forge.respond_json("gh", self.VIEW, {"body": current})
                status, answer = lock_main(self, "body", "--repo", SLUG, "--pr", "7", "--head", head,
                                           "--body", f"{self.LEAD} Accepted head: {self.OLD}")
                self.assertEqual((status, answer), (0, {"verdict": "unchanged"}))
                self.assertEqual([a for a in forge.argvs("gh") if a[:3] == self.PATCH[:3]], [])


class FindingsTextTest(unittest.TestCase):
    def findings(self, texts: list[str]):
        return [size_findings.SizeFinding("B17", "p.py", 1, 0, 1, text) for text in texts]

    def text_of(self, texts: list[str]) -> str:
        with mock.patch.object(landing.size_findings, "worktree_size_findings",
                               return_value=tuple(self.findings(texts))), \
                mock.patch.object(landing, "_resolve", return_value={}):
            return landing.findings_text("/repo", "/worktree")

    def test_a_path_with_a_character_the_guard_refuses_reads_back_exactly(self):
        path = "src/$schema `x` \"q\" it's 100%!.py"
        text = self.text_of([f"B17 {path}:1530 0->1530"])
        self.assertFalse(set(text) & set("\"'$`\\!\r\n"), text)
        self.assertEqual(urllib.parse.unquote(text), f"Size findings: B17 {path}:1530 0->1530")

    def test_a_report_too_large_for_one_argument_keeps_what_fits_and_counts_the_rest(self):
        texts = [f"B17 src/module_{n}.py:1600 0->1600" for n in range(2000)]
        text = self.text_of(texts)
        self.assertLessEqual(len(text.encode("utf-8")), landing.FINDINGS_BYTES + 200)
        match = re.fullmatch(r"Size findings: (.*); and (\d+) more; the conformance ci job log lists every one", text)
        self.assertIsNotNone(match, text[-120:])
        kept = match.group(1).split("; ")
        self.assertEqual(kept, texts[:len(kept)])
        self.assertEqual(int(match.group(2)), 2000 - len(kept))

    def test_findings_that_fit_are_all_listed(self):
        texts = ["B17 a.py:1600 0->1600", "B19 b.py:2 0->1"]
        self.assertEqual(self.text_of(texts), "Size findings: " + "; ".join(texts))


class PrHeadTest(unittest.TestCase):
    def test_pr_head_compares_the_pull_requests_head_with_the_expected_one(self):
        forge = ForgeWorld(self)
        forge.answer_in_process(forge_api)
        view = ["pr", "view", "7", "--repo", SLUG, "--json", "headRefOid"]
        args = ("pr-head", "--repo", SLUG, "--pr", "7", "--head", SHA)
        forge.respond_json("gh", view, {"headRefOid": SHA})
        self.assertEqual(lock_main(self, *args), (0, {"verdict": "pushed", "remote": SHA}))
        forge.respond_json("gh", view, {"headRefOid": OTHER})
        self.assertEqual(lock_main(self, *args), (0, {"verdict": "head-moved", "remote": OTHER}))
        forge.respond_json("gh", view, {})
        status, answer = lock_main(self, *args)
        self.assertEqual((status, answer["verdict"]), (1, "error"), answer)


# One forge read costs this long on the fake clock.
READ_SECONDS = 1


def tick_on_forge_reads(test: unittest.TestCase, forge: ForgeWorld, clock: "FakeClock", seconds: float) -> list[list[str]]:
    """Every in-process answer of `forge` moves `clock` on by `seconds`; the argv of each one, in order."""
    answer, reads = forge.answer, []

    def ticking(command, **kwargs):
        reads.append(list(command))
        clock.now += seconds
        return answer(command, **kwargs)

    patcher = mock.patch.object(forge, "answer", ticking)
    patcher.start()
    test.addCleanup(patcher.stop)
    return reads


class FakeClock:
    """`monotonic` and `sleep` for a module's clock; `on_sleep(elapsed)` runs after each sleep."""

    def __init__(self, on_sleep=None):
        self.start = self.now = 1000.0
        self.on_sleep = on_sleep

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        if self.on_sleep:
            self.on_sleep(self.now - self.start)


class LockBudgetTest(LedgerMaker, unittest.TestCase):
    """The lock budget against the contended answers of whole waits, scripted as the child prints them (a wait up to
    its 3000 s bound, at the first place in the queue); how long the child waits and when it takes a lock over are the
    .NET tool's own (its ForgeLand tests)."""

    def test_contended_waits_stop_at_the_six_hour_ceiling(self):
        land = LandingWorld(self, fixtures=FIXTURES)
        self.use_home(Path(land.env["HOME"]))
        install(self, ScriptedChild({"acquire": lock_line("land-contended", OTHER, pr=8, waited_s=3000, position=1)}))
        root, _, _, _, attempt = self.delivery()
        holder = f"host-a/{root.name}"
        budget = []

        for i in range(1, 8):
            _, answer = land.call("lock", "--repo", SLUG, "--integration-branch", "main", "--head", SHA)
            self.assertEqual(answer["verdict"], "contended", answer)
            self.assertEqual(answer["lock"]["verdict"], "land-contended")
            self.assertEqual((answer["lock"]["waited_s"], answer["lock"]["position"]), (3000, 1))
            self.visit(attempt, "lock", i, "contended", answer)
            budget.append(land.call("lock-budget", "--holder", holder)[1]["verdict"])

        self.assertEqual(budget, ["again"] * 6 + ["spent"])


class BoundSeamTest(unittest.TestCase):
    def setUp(self):
        for name, value in (("CHECK_BOUND_SECONDS", landing.CHECK_BOUND_SECONDS), ("LOCK_BOUND", None)):
            patcher = mock.patch.object(landing, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_zero_bound_answers_a_pending_rollup_after_one_read(self):
        land = LandingWorld(self, fixtures=FIXTURES)
        land.forge.respond_json("gh", CHECKS_VIEW, {"headRefOid": SHA, "statusCheckRollup": []})
        with mock.patch.dict(os.environ, {**land.env, "LANDING_BOUND_SECONDS": "0"}), \
                mock.patch.object(landing, "sleep", side_effect=AssertionError("slept")):
            status, answer = lock_main(self, "checks", "--repo-root", str(land.fixture.root), "--repo", SLUG,
                                       "--pr", "7", "--head", SHA)
        self.assertEqual((status, answer["verdict"]), (0, "pending"), answer)
        self.assertEqual(sum(argv == CHECKS_VIEW for argv in land.forge.argvs("gh")), 1)

    def test_a_zero_bound_answers_a_lock_another_pull_request_holds_as_contended_without_sleeping(self):
        child = ScriptedChild({"acquire": lock_line("held_by", OTHER, pr=8)})
        install(self, child)
        with mock.patch.dict(os.environ, {"LANDING_BOUND_SECONDS": "0"}), \
                mock.patch.object(landing, "sleep", side_effect=AssertionError("slept")):
            status, answer = lock_main(self, "lock", "--repo", SLUG, "--integration-branch", "main", "--head", SHA)
        self.assertEqual((status, answer["verdict"]), (0, "contended"), answer)
        self.assertEqual(child.argvs[0][-3:], ["--wait", "--bound", "0"])

    def test_a_bound_that_is_not_a_number_is_ignored(self):
        land = LandingWorld(self, fixtures=FIXTURES)
        land.forge.respond_json("gh", ["pr", "view", "7", "--repo", SLUG, "--json", "mergeStateStatus"],
                                {"mergeStateStatus": "CLEAN"})
        for text in ("soon", "-1", "1.5", ""):
            with self.subTest(text), mock.patch.dict(os.environ, {"LANDING_BOUND_SECONDS": text}):
                lock_main(self, "merge-state", "--repo", SLUG, "--pr", "7")
                self.assertEqual((landing.CHECK_BOUND_SECONDS, landing.LOCK_BOUND), (3000, None))


if __name__ == "__main__":
    unittest.main()
