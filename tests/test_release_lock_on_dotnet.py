"""The integration land lock of a two-branch release (issue 875), through the real driver, the
real forge adapter and the real `forge-claim land` (run in process behind the adapter) against the fake gh and its ref store.

The caller acquires the lock before the first preview; `preview` takes it one-shot when it is
free (issue 1376), `run` re-checks it right before it may merge, proceeds only on
`already_held`, and releases it on every ending but a `confirm` or `wait` that can still merge.
"""
import contextlib
import io
import json
import unittest
from types import SimpleNamespace
from unittest import mock

from agent_tools.claims import forge_claim, land_lock_adapter
from agent_tools.claims import forge_markers as fm
from agent_tools.system import siblings
from agent_tools.release import release_driver, release_lock
from . import release_driver_support as rs
from . import release_test_support as support
from . import forge_world
from .forge_world import CANONICAL, LAND_LOCK, SYNC_ROWS, ForgeWorld

SLUG, COMMIT = CANONICAL["slug"], CANONICAL["commit"]
REF = LAND_LOCK.format(branch="dev")
OTHER = "b" * 40
HELD = {"verdict": "already_held", "lock_sha": COMMIT, "detail": None}
RELEASED = {"verdict": "released", "lock_sha": None, "detail": None}


TIER = "integration"  # git worlds and fake-forge children, over the release driver


class RecordedChild:
    """Stands in for the adapter's `subprocess`: records each argv and answers a canned stdout line."""

    def __init__(self, line: dict | str):
        self.stdout = line if isinstance(line, str) else json.dumps(line) + "\n"
        self.argvs: list[list[str]] = []

    def run(self, argv, **kwargs):
        self.argvs.append(list(argv))
        return SimpleNamespace(stdout=self.stdout, returncode=0)


class InProcessChild:
    """Stands in for the adapter's `subprocess`: runs `forge_claim.main` on the argv from `land` on.

    The argv is parsed for real; the fake gh answers the forge calls, and `forge_claim.sleep` is
    recorded, not slept, so a retry's 20 s backoff costs nothing."""

    def __init__(self, test: unittest.TestCase):
        self.argvs: list[list[str]] = []
        self.slept: list[float] = []
        patch = mock.patch.object(forge_claim, "sleep", self.slept.append)
        patch.start()
        test.addCleanup(patch.stop)

    def run(self, argv, **kwargs):
        self.argvs.append(list(argv))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = forge_claim.main(argv[argv.index("land"):])
        return SimpleNamespace(stdout=out.getvalue(), returncode=code)


class MergeInProgress(rs.StatefulForge):
    """A forge whose merge is seen under way: the release waits before it has merged."""

    def inspect(self, request):
        observed = super().inspect(request)
        if request.get("kind") == "effect" and request.get("operation") == "pr_merge":
            observed = {**observed, "outcome": "in_progress"}
        return observed


class ReleaseLockCallTest(unittest.TestCase):
    """`call` is one `forge-claim land` child through the adapter, not the land lock in this process."""

    def run_call(self, action, line):
        child = RecordedChild(line)
        with mock.patch.object(land_lock_adapter, "subprocess", child):
            return release_lock.call(action, SLUG, "dev", COMMIT), child.argvs

    def test_acquire_and_release_each_run_one_forge_claim_land_child(self):
        base = siblings.platform_argv(land_lock_adapter.NAME, land_lock_adapter.ROW)
        tail = ["--repo", SLUG, "--branch", "dev", "--sha", COMMIT]
        acquired, argvs = self.run_call("acquire", {"verdict": "acquired", "lock_sha": COMMIT, "pr": 21,
                                                    "by": None})
        self.assertEqual(argvs, [[*base, "land", "acquire", *tail, "--release", "--tries", "2"]])
        self.assertEqual(acquired, {"verdict": "acquired", "lock_sha": COMMIT, "detail": None})
        released, argvs = self.run_call("release", {"verdict": "released", "lock_sha": None, "pr": None,
                                                    "by": None})
        self.assertEqual(argvs, [[*base, "land", "release", *tail, "--tries", "1"]])
        self.assertEqual(released, RELEASED)

    def test_a_held_by_answer_names_its_pull_request_and_holder_in_the_detail(self):
        lock, _ = self.run_call("acquire", {"verdict": "held_by", "lock_sha": OTHER, "pr": 77,
                                            "by": "host/session"})
        self.assertEqual(lock, {"verdict": "held_by", "lock_sha": OTHER,
                                "detail": "pull request 77, host/session"})

    def test_an_error_answer_names_its_code_and_detail(self):
        lock, _ = self.run_call("acquire", {"verdict": "error", "error": "no_open_pr", "detail": "no_open_pr: x",
                                            "lock_sha": None, "pr": None, "by": None})
        self.assertEqual(lock["verdict"], "error")
        self.assertEqual(lock["detail"], "no_open_pr: no_open_pr: x")

    def test_an_acquire_that_does_not_name_the_requested_sha_is_an_error_verdict(self):
        for verdict in ("already_held", "acquired"):
            for lock_sha in (None, OTHER, [COMMIT]):
                with self.subTest(verdict=verdict, lock_sha=lock_sha):
                    lock, _ = self.run_call("acquire", {"verdict": verdict, "lock_sha": lock_sha, "pr": None,
                                                        "by": None})
                    self.assertEqual((lock["verdict"], lock["lock_sha"]), ("error", None))
                    self.assertIn("not " + COMMIT, lock["detail"])

    def test_a_malformed_line_or_a_failed_child_is_an_error_verdict_not_a_raise(self):
        for stdout in ("", "not json\n", '{"verdict": "released"}\n'):
            with self.subTest(stdout=stdout):
                lock, _ = self.run_call("release", stdout)
                self.assertEqual((lock["verdict"], lock["lock_sha"]), ("error", None))
        with mock.patch.object(land_lock_adapter, "subprocess") as broken:
            broken.run.side_effect = OSError("no such program")
            self.assertEqual(release_lock.call("release", SLUG, "dev", COMMIT)["detail"],
                             "OSError: no such program")


class LockCase(unittest.TestCase):
    def setUp(self):
        self.world = ForgeWorld(self)
        self.world.verification_ready(integration="dev")
        self.world.merge_observation_ready()
        self.clock = rs.Clock()
        self.forge = rs.StatefulForge(self.world)
        self.world.merge_ready()
        self.world.sync_ready()
        self.world.land_lock_ready()
        self.child = InProcessChild(self)
        patch = mock.patch.object(land_lock_adapter, "subprocess", self.child)
        patch.start()
        self.addCleanup(patch.stop)

    def driver(self, forge=None):
        project = rs.project(self, profiles={"two-branch": support.merge_profile()},
                             integration="dev")
        return release_driver.Driver(project, approvals=rs.approve_all, registry={"github-forge": forge or self.forge},
                                     clock=self.clock)

    def index(self, matches):
        return next(i for i, call in enumerate(self.world.calls()) if matches(call["argv"]))

    def swaps(self):
        return [c["argv"] for c in self.world.calls()
                if c["argv"][:2] == ["api", "graphql"] and "updateRefs(" in c["argv"][3]]

    def merges(self):
        return [c for c in self.world.calls() if c["argv"][:2] == ["pr", "merge"]]

    def lock_reads(self):
        return [c for c in self.world.calls() if "agent-locks" in " ".join(c["argv"])]

    def held_by_other(self):
        """Another pull request (77) is the open one at the sha `OTHER`."""
        repo = {"full_name": SLUG}
        self.world.respond_json("gh", ["api", f"repos/{SLUG}/commits/{OTHER}/pulls?per_page=100"], [{
            "number": 77, "state": "open", "merged_at": None, "base": {"ref": "dev", "repo": repo},
            "head": {"ref": "issue-77-x", "sha": OTHER, "repo": repo}}])
        owner, name = SLUG.split("/")
        self.world.respond_json(
            "gh", ["api", "graphql", "-f", f"query={fm.CLOSING_ISSUES}", "-f", f"owner={owner}",
                   "-f", f"name={name}", "-F", "number=77"],
            {"data": {"repository": {"pullRequest": {"closingIssuesReferences": {"nodes": []}}}}})

    def refused(self, code, driver, between=None):
        shown = driver.preview(rs.candidate())
        self.assertTrue(shown["runnable"])
        if between is not None:
            between()
        with self.assertRaises(release_driver.Refusal) as caught:
            driver.run(rs.candidate(), [c["token"] for c in shown["confirmations"]])
        self.assertEqual(caught.exception.code, code)
        self.assertFalse((driver.project.common_dir / "agent-release").exists())
        self.assertEqual(self.merges(), [])
        return caught.exception.detail


class HeldLockTest(LockCase):
    def test_a_held_lock_lets_the_release_merge_and_is_released_before_the_sync(self):
        driver = self.driver()
        _, result = rs.release(driver, rs.candidate())
        self.assertEqual((result["state"], result["next"]), ("succeeded", "done"))
        self.assertEqual((result["lock"], self.world.refs()), (RELEASED, {}))
        self.assertEqual(result["sync"]["status"], "done")
        merge = self.index(lambda argv: argv[:2] == ["pr", "merge"])
        release = self.index(lambda argv: argv[:2] == ["api", "graphql"] and "updateRefs(" in argv[3])
        sync = self.index(lambda argv: argv == SYNC_ROWS["sync.contained"]["argv"][1:])
        self.assertLess(merge, release)
        self.assertLess(release, sync)
        self.assertIn("--match-head-commit", self.merges()[0]["argv"])
        rerun = driver.run(None, [])
        self.assertEqual((rerun["next"], rerun["lock"]), ("done", None))
        self.assertEqual(len(self.swaps()), 1)

    def test_a_release_that_waits_before_its_merge_keeps_the_lock(self):
        _, result = rs.release(self.driver(MergeInProgress(self.world)), rs.candidate())
        self.assertEqual((result["next"], result["lock"], result["sync"]), ("wait", HELD, None))
        self.assertEqual((self.world.refs(), self.swaps()), ({REF: COMMIT}, []))

    def test_a_release_parked_before_its_merge_releases_the_lock(self):
        self.world.merge_ready(merge_exit=1, merge_stderr="GraphQL: Head branch is out of date")
        _, result = rs.release(self.driver(), rs.candidate())
        self.assertEqual((result["state"], result["next"]), ("attention_required", "attention"))
        self.assertEqual((result["lock"], result["sync"], self.world.refs()), (RELEASED, None, {}))

    def test_abandon_releases_the_lock(self):
        driver = self.driver()
        rs.seed(driver, merge=support.MERGE)
        result = driver.abandon()
        self.assertEqual((result["state"], result["lock"], self.world.refs()),
                         ("abandoned", RELEASED, {}))

    def crashed(self, operation):
        """A release whose run died right after `operation` took effect, ready to resume."""
        driver = self.driver(rs.CrashAt(self.forge, operation, after=True))
        shown = driver.preview(rs.candidate())
        with self.assertRaises(rs.Crash):
            driver.run(rs.candidate(), [c["token"] for c in shown["confirmations"]])
        self.assertEqual(self.world.refs(), {REF: COMMIT})  # a raised effect releases nothing
        self.clock.advance(release_driver.CUSTODY_TTL_MS + 1)
        return driver, [c["token"] for c in driver.preview(None)["confirmations"]]

    def test_a_resume_that_finds_the_merge_done_releases_without_checking(self):
        driver, tokens = self.crashed("pr_merge")
        self.world.respond_json("gh", ["api", f"repos/{SLUG}/commits/{COMMIT}/pulls?per_page=100"], [])
        result = driver.run(None, tokens)
        self.assertEqual((result["next"], result["lock"], self.world.refs()), ("done", RELEASED, {}))

    def test_a_run_that_starts_after_the_merge_makes_no_lock_call(self):
        driver, tokens = self.crashed("tag")
        before = len(self.lock_reads())
        self.assertIsNone(driver.preview(None)["lock"])
        self.assertEqual(len(self.lock_reads()), before)
        result = driver.run(None, tokens)
        self.assertEqual((result["next"], result["lock"]), ("done", None))
        self.assertEqual((len(self.lock_reads()), self.swaps()), (before, []))
        self.assertEqual(self.world.refs(), {REF: COMMIT})  # stale: its pull request is merged

    def test_a_resumed_release_checks_the_lock_before_it_invokes_the_merge(self):
        driver = self.driver()
        rs.seed(driver, merge=support.MERGE)
        tokens = [c["token"] for c in driver.preview(None)["confirmations"]]
        self.world.set_ref(REF, None)
        with self.assertRaises(release_driver.Refusal) as caught:
            driver.run(None, tokens)
        self.assertEqual(caught.exception.code, "land_lock_lost")
        self.assertEqual((self.merges(), self.world.refs()), ([], {REF: COMMIT}))
        self.assertIsNone(driver.current()[1].custody)
        tokens = [c["token"] for c in driver.preview(None)["confirmations"]]
        result = driver.run(None, tokens)
        self.assertEqual((result["next"], result["lock"], len(self.merges())), ("done", RELEASED, 1))


class PreviewLockTest(LockCase):
    """Issue 1376 (ADR-release-008): `preview` takes the land lock the run will hold."""

    def test_a_run_right_after_a_preview_of_a_free_lock_merges(self):
        self.world.land_lock_ready(lock=None)
        driver = self.driver()
        shown = driver.preview(rs.candidate())
        self.assertTrue(shown["runnable"])
        self.assertEqual(shown["lock"]["verdict"], "acquired")
        self.assertEqual(self.world.refs(), {REF: COMMIT})
        result = driver.run(rs.candidate(), [c["token"] for c in shown["confirmations"]])
        self.assertEqual((result["state"], result["next"]), ("succeeded", "done"))
        self.assertEqual(result["lock"], RELEASED)
        self.assertEqual(len(self.merges()), 1)

    def test_a_preview_of_the_held_lock_leaves_the_ref_unchanged(self):
        shown = self.driver().preview(rs.candidate())
        self.assertEqual(shown["lock"], HELD)
        self.assertEqual((self.world.refs(), self.swaps()), ({REF: COMMIT}, []))

    def test_a_resumed_preview_takes_the_lock_its_merge_needs(self):
        self.world.land_lock_ready(lock=None)
        driver = self.driver()
        rs.seed(driver, merge=support.MERGE)
        shown = driver.preview(None)
        self.assertEqual((shown["runnable"], shown["lock"]["verdict"]), (True, "acquired"))
        result = driver.run(None, [c["token"] for c in shown["confirmations"]])
        self.assertEqual((result["next"], result["lock"]), ("done", RELEASED))
        self.assertEqual(len(self.merges()), 1)

    def test_a_preview_another_pull_request_holds_is_not_runnable(self):
        self.world.land_lock_ready(lock=OTHER)
        self.held_by_other()
        driver = self.driver()
        shown = driver.preview(rs.candidate())
        self.assertEqual((shown["runnable"], shown["refusal"]["code"]), (False, "land_lock_held"))
        self.assertIn(f"held_by {OTHER} (pull request 77)", shown["refusal"]["detail"])
        self.assertEqual((shown["confirmations"], shown["lock"]["verdict"]), ([], "held_by"))
        self.assertEqual((self.world.refs(), self.swaps()), ({REF: OTHER}, []))
        self.assertFalse((driver.project.common_dir / "agent-release").exists())

    def test_a_preview_whose_lock_cannot_be_checked_is_not_runnable(self):
        self.world.respond_json("gh", ["api", f"repos/{SLUG}/commits/{COMMIT}/pulls?per_page=100"], [])
        shown = self.driver().preview(rs.candidate())
        self.assertEqual((shown["runnable"], shown["refusal"]["code"]),
                         (False, "land_lock_unavailable"))
        self.assertIn("no_open_pr", shown["refusal"]["detail"])
        self.assertEqual(shown["confirmations"], [])
        self.assertEqual(self.world.refs(), {REF: COMMIT})

    def test_every_lock_verdict_the_preview_cannot_keep_is_reported_in_the_document(self):
        for verdict, code in (("already_held", None), ("acquired", None),
                              ("moved", "land_lock_lost"), ("held_by", "land_lock_held"),
                              ("lost_to", "land_lock_held"), ("error", "land_lock_unavailable")):
            with self.subTest(verdict=verdict):
                seen = []
                answer = {"verdict": verdict, "lock_sha": OTHER if verdict != "error" else None,
                          "detail": "d"}

                def recorder(*args):
                    seen.append(args)
                    return answer

                with mock.patch.object(release_lock, "call", side_effect=recorder):
                    shown = self.driver().preview(rs.candidate())
                self.assertEqual(seen, [("acquire", SLUG, "dev", COMMIT)])
                self.assertEqual(shown["lock"], answer)
                self.assertEqual(shown["runnable"], code is None)
                self.assertEqual(None if code is None else shown["refusal"]["code"], code)
                if code is not None:
                    self.assertEqual(shown["confirmations"], [])

    def test_an_unrunnable_preview_makes_no_lock_call(self):
        self.world.merge_observation_ready(prs=[])
        shown = self.driver().preview(rs.candidate())
        self.assertEqual(shown["refusal"]["code"], "release_pr_missing")
        self.assertIsNone(shown["lock"])
        self.assertEqual(self.lock_reads(), [])
        self.assertFalse(any(f"commits/{COMMIT}/pulls" in " ".join(c["argv"])
                             for c in self.world.calls()))


class RefusedLockTest(LockCase):
    def test_a_lock_the_run_had_to_take_refuses_and_creates_nothing(self):
        """`acquired` exits 0 too, but means the lock was lost: the head may have moved."""
        detail = self.refused("land_lock_lost", self.driver(),
                              between=lambda: self.world.set_ref(REF, None))
        self.assertIn("(acquired)", detail)
        self.assertIn("preview again", detail)
        self.assertEqual(self.world.refs(), {REF: COMMIT})

    def test_a_lock_another_pull_request_holds_refuses_and_creates_nothing(self):
        self.held_by_other()
        detail = self.refused("land_lock_held", self.driver(),
                              between=lambda: self.world.set_ref(REF, OTHER))
        self.assertIn(f"held_by {OTHER} (pull request 77)", detail)
        self.assertEqual((self.world.refs(), self.swaps()), ({REF: OTHER}, []))

    def test_a_resumed_release_whose_head_moved_parks_and_can_be_abandoned(self):
        """Review of PR 879: the commit of a resumed release is fixed, so a pull request that
        moved past it must park, never refuse on every run."""
        driver = self.driver()
        tid = rs.seed(driver, merge=support.MERGE)
        self.world.respond_json("gh", ["api", f"repos/{SLUG}/commits/{COMMIT}/pulls?per_page=100"], [])
        reason = f"merge: release pull request no longer at {COMMIT}"
        for _ in range(3):
            shown = driver.preview(None)
            self.assertTrue(shown["runnable"])
            self.assertEqual(shown["lock"]["verdict"], "error")
            self.assertTrue(release_lock.gone(shown["lock"]))
            tokens = [c["token"] for c in shown["confirmations"]]
            result = driver.run(None, tokens)
            self.assertEqual((result["state"], result["next"], result["sync"]),
                             ("attention_required", "attention", None))
            self.assertIn(result["lock"]["verdict"], ("released", "not_held"))
            status = driver.status()["release"]
            self.assertEqual((status["reason"], status["parked_from"]), (reason, "publishing"))
            self.assertIsNone(driver.current()[1].custody)
        self.assertEqual((self.merges(), self.world.refs()), ([], {}))
        self.assertEqual((driver.abandon()["state"], driver.current()[1].transaction_id),
                         ("abandoned", tid))
        self.assertTrue(driver.preview(rs.candidate())["mode"] == "new")

    def lock_actions(self):
        return [argv[argv.index("land") + 1] for argv in self.child.argvs]

    def test_a_transient_failure_of_the_check_is_retried_once_by_the_child(self):
        run, failed = self.child.run, []

        def flaky(argv, **kwargs):
            if not failed:  # the first lock child's first gh call fails, and no other gh call does
                failed.append(argv)
                self.world.outage(1)
            return run(argv, **kwargs)

        with mock.patch.object(self.child, "run", flaky):
            _, result = rs.release(self.driver(), rs.candidate())
        self.assertEqual((result["next"], result["lock"]), ("done", RELEASED))
        self.assertEqual((self.lock_actions(), self.child.slept),
                         (["acquire", "acquire", "release"], [forge_claim.BACKOFF[0]]))

    def test_a_failure_that_is_not_transient_or_repeats_is_not_retried_again(self):
        def deny():
            self.world.forbidden("gh", ["api", f"repos/{SLUG}/commits/{COMMIT}/pulls?per_page=100"])

        for name, arrange, slept, freed in (("denied", deny, [], "released"),
                                            ("outage", lambda: self.world.outage(), [forge_claim.BACKOFF[0]],
                                             "error")):
            with self.subTest(name):
                self.child.argvs.clear()
                self.child.slept.clear()
                arrange()
                lock = release_lock.call("acquire", SLUG, "dev", COMMIT)
                self.assertEqual(release_lock.call("release", SLUG, "dev", COMMIT)["verdict"], freed)
                self.assertEqual((lock["verdict"], self.lock_actions(), self.child.slept),
                                 ("error", ["acquire", "release"], slept))
                self.assertFalse(release_lock.gone(lock))

    def test_a_lock_that_cannot_be_checked_refuses_and_creates_nothing(self):
        detail = self.refused(
            "land_lock_unavailable", self.driver(),
            between=lambda: self.world.respond_json(
                "gh", ["api", f"repos/{SLUG}/commits/{COMMIT}/pulls?per_page=100"], []))
        self.assertIn("no_open_pr", detail)
        self.assertEqual(self.world.refs(), {REF: COMMIT})


class LockFailureTest(LockCase):
    def test_a_lock_that_cannot_be_released_never_fails_the_published_release(self):
        run = self.child.run

        def failing(argv, **kwargs):
            if argv[argv.index("land") + 1] == "release":
                raise OSError("the network is gone")
            return run(argv, **kwargs)

        driver = self.driver()
        with mock.patch.object(self.child, "run", failing):
            _, result = rs.release(driver, rs.candidate())
        self.assertEqual((result["state"], result["next"]), ("succeeded", "done"))
        self.assertEqual(result["lock"], {"verdict": "error", "lock_sha": None,
                                          "detail": "OSError: the network is gone"})
        self.assertEqual(result["sync"]["status"], "done")
        self.assertIsNotNone(driver.status()["release"]["receipt"])

    def test_a_lock_that_moved_during_the_run_is_left_alone(self):
        class Moved(rs.StatefulForge):
            def land(inner, request):
                super().land(request)
                if request["operation"] == "pr_merge":
                    self.world.set_ref(REF, OTHER)

        self.world.respond_json("gh", ["api", f"repos/{SLUG}/commits/{OTHER}/pulls?per_page=100"], [])
        owner = SLUG.split("/")[0]
        for listing in (f"pulls?state=open&base=dev&sort=updated&direction=desc&per_page=100&page=1",
                        f"pulls?state=closed&base=dev&sort=updated&direction=desc&per_page=100&page=1",
                        f"pulls?state=all&head={owner}:dev&sort=updated&direction=desc&per_page=100"):
            self.world.respond_json("gh", ["api", f"repos/{SLUG}/{listing}"], [])
        _, result = rs.release(self.driver(Moved(self.world)), rs.candidate())
        self.assertEqual((result["state"], result["next"]), ("succeeded", "done"))
        self.assertEqual(result["lock"], {"verdict": "not_held", "lock_sha": OTHER, "detail": None})
        self.assertEqual(self.world.refs(), {REF: OTHER})


class SingleBranchTest(unittest.TestCase):
    """A profile whose integration branch is its default branch has no lock."""

    def test_no_lock_call_and_no_lock_member(self):
        world = ForgeWorld(self)
        world.verification_ready()
        driver = release_driver.Driver(rs.project(self), approvals=rs.approve_all, clock=rs.Clock(),
                                       registry={"github-forge": rs.StatefulForge(world)})
        _, result = rs.release(driver, rs.candidate())
        self.assertEqual((result["next"], "lock" in result), ("done", False))
        self.assertNotIn("lock", driver.preview(rs.candidate()))
        self.assertFalse(any("agent-locks" in " ".join(c["argv"]) or c["argv"][:2] == ["api", "graphql"]
                             for c in world.calls()))
        seeded = release_driver.Driver(rs.project(self), approvals=rs.approve_all, clock=rs.Clock())
        rs.seed(seeded)
        self.assertNotIn("lock", seeded.abandon())


if __name__ == "__main__":
    unittest.main()


GUARD = "claude-bash-lifecycle-guard"


class TagDenied(rs.StatefulForge):
    """A forge whose guard starts refusing right after the merge landed."""

    def land(self, request):
        super().land(request)
        if request["operation"] == "pr_merge":
            self.world.respond(GUARD, [], exit=2, stderr="lifecycle guard: refused")


class DeniedMergeTest(LockCase):
    def deny(self):
        self.world.respond(GUARD, [], exit=2, stderr="lifecycle guard: refused")

    def admit(self):
        self.world.respond(GUARD, [], exit=0)

    def again(self, driver):
        self.clock.advance(16_200_000)
        tokens = [c["token"] for c in driver.preview(None)["confirmations"]]
        return driver.run(None, tokens)

    def merge_asks(self):
        return [c for c in self.world.calls()
                if c["tool"] == GUARD and "pr merge" in c["stdin"]]

    def action(self, driver, name):
        return next(a for a in driver.status()["release"]["actions"] if a["name"] == name)

    def test_a_merge_the_guard_refused_runs_again_and_merges_once_the_guard_admits_it(self):
        self.deny()
        driver = self.driver()
        prefix = "merge: absent after rejected authorization_denied: guard:"
        _, result = rs.release(driver, rs.candidate())
        self.assertEqual((result["state"], result["next"]), ("attention_required", "attention"))
        self.assertTrue(driver.status()["release"]["reason"].startswith(prefix))
        self.assertEqual((self.merges(), result["lock"]), ([], RELEASED))
        self.assertEqual(driver.current()[1].events[0]["rerun_denied"], ["merge"])
        result = self.again(driver)
        self.assertEqual((result["state"], result["next"]), ("attention_required", "attention"))
        self.assertTrue(driver.status()["release"]["reason"].startswith(prefix))
        self.assertEqual(self.action(driver, "merge")["attempts"], 2)
        self.admit()
        result = self.again(driver)
        self.assertEqual((result["state"], result["next"]), ("succeeded", "done"))
        self.assertEqual(len(self.merges()), 1)
        self.assertEqual(self.action(driver, "merge")["attempts"], 3)
        self.assertEqual(result["lock"], RELEASED)
        self.assertEqual(len(self.merge_asks()), 3)

    def test_a_release_parked_before_the_names_were_stored_runs_again_too(self):
        self.deny()
        driver = self.driver()
        _, result = rs.release(driver, rs.candidate())
        self.assertEqual(result["next"], "attention")
        transaction = driver.current()[1]
        state = driver.store().root / transaction.transaction_id / "state.json"
        document = json.loads(state.read_text())
        del document["events"][0]["rerun_denied"]
        state.write_text(json.dumps(document))
        self.assertNotIn("rerun_denied", driver.current()[1].events[0])
        self.admit()
        result = self.again(driver)
        self.assertEqual((result["state"], result["next"]), ("succeeded", "done"))
        self.assertEqual(len(self.merges()), 1)
        self.assertEqual(driver.current()[1].events[0]["rerun_denied"], ["merge"])

    def test_a_merge_refused_for_another_class_still_parks_not_retryable(self):
        floor = forge_world.FLOOR_PROTECTION
        self.world.merge_ready(protection={**floor, "enforce_admins": {"enabled": False}})
        driver = self.driver()
        _, result = rs.release(driver, rs.candidate())
        self.assertEqual(result["next"], "attention")
        self.assertEqual(driver.status()["release"]["reason"],
                         "merge: absent after rejected precondition_failed: "
                         "protection_floor_unmet: enforce_admins")
        self.assertEqual(self.merges(), [])
        self.world.merge_ready()
        result = self.again(driver)
        self.assertEqual(result["next"], "attention")
        self.assertEqual(driver.status()["release"]["reason"], "merge: refused not_retryable")
        self.assertEqual(self.merges(), [])

    def test_a_guard_refusal_of_an_action_other_than_the_merge_stays_not_retryable(self):
        driver = self.driver(TagDenied(self.world))
        _, result = rs.release(driver, rs.candidate())
        self.assertEqual(result["next"], "attention")
        self.assertTrue(driver.status()["release"]["reason"].startswith(
            "tag: absent after rejected authorization_denied"))
        self.assertEqual(self.action(driver, "merge")["status"], "satisfied")
        self.admit()
        result = self.again(driver)
        self.assertEqual(result["next"], "attention")
        self.assertEqual(driver.status()["release"]["reason"], "tag: refused not_retryable")
