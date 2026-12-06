"""forge-claim's early takeover of a claim with no recorded holder process (the old shape) and of a batch claim, whose holder is a runner process."""
import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.claims import forge_markers as fm

from agent_tools.claims import forge_claim

from .claim_takeover_support import BRANCH, DEAD, SPRINT, TAKER_SESSION, WT, claim_takeover, running
from .test_forge_claims_takeover import (ADD, ENSURE, HOST, LIST, PD, STALE_ONLY, T0, TAKER, TakeoverWorld,
                                         claim_body,
                                         comment, common, patch, post, run)

TIER = "fast"

OLD_SHAPE = claim_body(f"{HOST}/session-dead", branch=BRANCH, session=DEAD, sprint=SPRINT)
BATCH = f"{HOST}/batch-7"
BATCH_TAKER = f"{HOST}/batch-8"
RUNNER_SESSION = "0b0b0b0b-runner"
GONE_RUNNER = {"pid": "2165", "pstart": "976"}  # absent from the process table
LIVE_RUNNER = {"pid": "2166", "pstart": "976"}  # running in it


def batch_claim(holder=BATCH, **extra):
    return claim_body(holder, branch=BRANCH, sprint=SPRINT, **GONE_RUNNER, **extra)


class OldShapeWorld(TakeoverWorld):
    def ready(self, claim, updated_at=STALE_ONLY):
        self.git_ready()
        self.status_ready()
        self.store(comment(5, claim, updated_at))

    def acquire(self, holder=TAKER):
        return run(*common("acquire", holder), "--branch", BRANCH)

    def taken(self, code, out):
        return (code, out["verdict"]) == (0, "acquired") and out["takeover"] is not None


class OldShapeTakeoverTest(OldShapeWorld):
    def test_a_stale_claim_with_no_process_and_no_live_holder_is_taken_over_at_once(self):
        self.ready(OLD_SHAPE)

        code, out = self.acquire()

        self.assertTrue(self.taken(code, out), out)
        self.assertEqual(out["takeover"]["claim"], 5)
        self.assertEqual(self.mutations()[:2], [
            post(fm.end_body(5, "holder-gone", successor=TAKER_SESSION, sprint=SPRINT)),
            patch(5, claim_body(f"{HOST}/session-dead", branch=BRANCH, session=DEAD, sprint=SPRINT,
                                released="holder-gone"))])

    def test_a_claim_with_no_process_keeps_the_day_unless_it_is_stale_and_unheld(self):
        for label, updated_at, record in (
            ("not stale", T0, None),
            ("a live session holds it", STALE_ONLY, self.running_record),
        ):
            with self.subTest(label):
                self.fresh_world()
                self.ready(OLD_SHAPE, updated_at)
                self.registry_only(self.taker_record(), *([record()] if record else []))

                code, out = self.acquire()

                self.assertFalse(self.taken(code, out), out)
                self.assertEqual(out["verdict"], "held_by")
                self.assertNotIn(post(fm.end_body(5, "holder-gone", successor=TAKER_SESSION, sprint=SPRINT)),
                                 self.mutations())

    def test_status_reports_such_a_claim_takeover_eligible_only_when_stale(self):
        self.ready(OLD_SHAPE)
        self.assertEqual(run(*common("status", TAKER))[1]["verdict"], "takeover-eligible")
        self.fresh_world()
        self.ready(OLD_SHAPE, T0)
        self.assertEqual(run(*common("status", TAKER))[1]["verdict"], "held_by")

    def test_a_claim_from_another_host_is_never_read_gone_by_this_rule(self):
        for label, claim in (
            ("old shape", claim_body("not-" + HOST + "/session-dead", branch=BRANCH, session=DEAD, sprint=SPRINT)),
            ("batch", batch_claim(f"not-{HOST}/batch-7")),
            ("session", claim_body("not-" + HOST + "/session-dead", branch=BRANCH, session=DEAD, sprint=SPRINT,
                                   **PD)),
        ):
            with self.subTest(label):
                self.fresh_world()
                self.ready(claim)

                code, out = self.acquire()

                self.assertFalse(self.taken(code, out), out)
                self.assertEqual(out["verdict"], "held_by")
                self.assertNotIn(post(fm.end_body(5, "holder-gone", successor=TAKER_SESSION, sprint=SPRINT)),
                                 self.mutations())


class WorktreeHolderTest(OldShapeWorld):
    def in_worktree(self, cwd, session="0b0b0b0b-renamed", pid=2166):
        return {**self.record(session, pid), "cwd": cwd}

    def test_a_session_renamed_by_clear_that_runs_in_the_claimed_worktree_keeps_the_claim(self):
        for label, cwd in (("the worktree", WT), ("a directory under it", WT + "/python")):
            with self.subTest(label):
                self.fresh_world()
                self.ready(OLD_SHAPE)
                self.registry_only(self.taker_record(), self.in_worktree(cwd))

                code, out = self.acquire()

                self.assertFalse(self.taken(code, out), out)
                self.assertEqual(out["verdict"], "held_by")
                self.assertEqual(self.mutations(), [])

    def test_a_running_session_elsewhere_does_not_hold_the_claimed_worktree(self):
        self.ready(OLD_SHAPE)
        self.registry_only(self.taker_record(), self.in_worktree(WT + "-other"))

        code, out = self.acquire()

        self.assertTrue(self.taken(code, out), out)

    def test_a_dead_session_that_ran_in_the_claimed_worktree_does_not_hold_it(self):
        self.ready(OLD_SHAPE)
        self.registry_only(self.taker_record(), self.in_worktree(WT, pid=2165))

        code, out = self.acquire()

        self.assertTrue(self.taken(code, out), out)

    def test_the_callers_own_session_in_the_claimed_worktree_does_not_hold_it(self):
        self.ready(OLD_SHAPE)
        self.registry_only({**self.taker_record(), "cwd": WT})

        code, out = self.acquire()

        self.assertTrue(self.taken(code, out), out)

    def test_a_registry_that_cannot_be_read_whole_keeps_the_claim(self):
        self.ready(OLD_SHAPE)
        self.registry_only(self.taker_record(), junk="{")

        code, out = self.acquire()

        self.assertFalse(self.taken(code, out), out)


class RenewalDuringReadTest(OldShapeWorld):
    """A renewal that lands while the takeover reads branch activity and server time must not be overwritten."""

    def renew_on_second_activity_read(self):
        real, seen = forge_claim.branch_activity, [0]

        def read(*args, **kwargs):
            result = real(*args, **kwargs)
            seen[0] += 1
            if seen[0] == 2:
                path = self.world.state / "store.json"
                store = json.loads(path.read_text("utf-8"))
                for stored in store["comments"]:
                    if stored["id"] == 5:
                        stored["updated_at"] = T0
                path.write_text(json.dumps(store), encoding="utf-8")
            return result
        patcher = mock.patch.object(forge_claim, "branch_activity", read)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_claim_renewed_during_the_activity_read_is_not_taken_over(self):
        for label, body, holder in (
            ("another holder", OLD_SHAPE, TAKER),
            ("the same holder", claim_body(TAKER, branch=BRANCH, session=DEAD, sprint=SPRINT), TAKER),
        ):
            with self.subTest(label):
                self.fresh_world()
                self.ready(body)
                self.renew_on_second_activity_read()

                code, out = self.acquire(holder if label == "the same holder" else BATCH_TAKER)

                self.assertFalse(self.taken(code, out), out)
                self.assertEqual([m for m in self.mutations() if "/comments" in m[3]], [])


class BatchClaimTest(OldShapeWorld):
    def test_a_batch_claim_whose_runner_process_is_gone_is_taken_over_at_once(self):
        self.ready(batch_claim(), T0)

        code, out = self.acquire(BATCH_TAKER)

        self.assertTrue(self.taken(code, out), out)
        self.assertEqual(self.mutations()[0],
                         post(fm.end_body(5, "holder-gone", successor=TAKER_SESSION, sprint=SPRINT)))
        self.assertEqual(self.world.argvs("gh")[0], LIST)

    def test_a_batch_claim_whose_runner_lives_is_not_taken_over(self):
        self.ready(claim_body(BATCH, branch=BRANCH, sprint=SPRINT, **LIVE_RUNNER), STALE_ONLY)

        code, out = self.acquire(BATCH_TAKER)

        self.assertFalse(self.taken(code, out), out)
        self.assertEqual(out["verdict"], "held_by")
        self.assertNotIn(post(fm.end_body(5, "holder-gone", successor=TAKER_SESSION, sprint=SPRINT)),
                         self.mutations())

    def runner_world(self):
        """A caller whose own session is unregistered and whose parent is a running, registered runner."""
        os.environ.pop("CLAUDE_CODE_SESSION_ID")
        self.registry_only(self.record(RUNNER_SESSION, 2166), self.taker_record())
        ancestors = mock.patch.object(claim_takeover, "_ancestors", return_value=[2167, 2166])
        ancestors.start()
        self.addCleanup(ancestors.stop)

    def test_a_batch_claim_records_the_runner_process_at_acquire(self):
        self.runner_world()
        self.store()

        code, out = self.acquire(BATCH_TAKER)

        self.assertEqual((code, out["verdict"]), (0, "acquired"))
        self.assertEqual(self.mutations()[0],
                         post(claim_body(BATCH_TAKER, branch=BRANCH, sprint=SPRINT, **LIVE_RUNNER)))

    def test_a_batch_claim_records_the_runner_process_at_renew(self):
        self.runner_world()
        self.store(comment(5, batch_claim(BATCH_TAKER)))

        code, out = run(*common("renew", BATCH_TAKER))

        self.assertEqual((code, out["verdict"]), (0, "renewed"))
        self.assertEqual(self.mutations()[0],
                         patch(5, claim_body(BATCH_TAKER, branch=BRANCH, renewed="1", sprint=SPRINT, **LIVE_RUNNER)))

    def test_the_runner_alone_decides_whatever_the_callers_session_does(self):
        for label, session_record, runner, taken in (
            ("runner gone, caller session still running", self.running_record, GONE_RUNNER, True),
            ("runner lives, caller session gone", self.dead_record, LIVE_RUNNER, False),
        ):
            with self.subTest(label):
                self.fresh_world()
                self.ready(claim_body(BATCH, branch=BRANCH, session=DEAD, sprint=SPRINT, **runner), T0)
                self.registry_only(self.taker_record(), session_record())

                code, out = self.acquire(BATCH_TAKER)

                self.assertEqual(self.taken(code, out), taken, out)

    def test_a_caller_with_no_identifiable_runner_records_no_process_of_its_own(self):
        """A registered caller whose ancestors show no running record must not stand in for the runner."""
        with mock.patch.object(claim_takeover, "_ancestors", return_value=[]):
            self.assertEqual(claim_takeover.process_fields(dict(os.environ), BATCH), {})
            self.assertEqual(claim_takeover.process_fields(dict(os.environ), TAKER),
                             {"pid": "2164", "pstart": "976"})

    def test_a_session_claim_never_records_a_runner_process(self):
        self.runner_world()
        self.store()

        code, out = self.acquire(TAKER)

        self.assertEqual(out["verdict"], "acquired")
        self.assertEqual(self.mutations()[0], post(claim_body(TAKER, branch=BRANCH, sprint=SPRINT)))


class ClaimShapeTest(OldShapeWorld):
    """Which markers may be read gone at all: only a batch may lack a session; the legacy shape has no process."""

    def test_a_marker_outside_the_two_shapes_is_never_taken_over(self):
        for label, body in (
            ("a session holder with no session and a dead process",
             claim_body(f"{HOST}/session-dead", branch=BRANCH, sprint=SPRINT, **GONE_RUNNER)),
            ("a start time with no pid", claim_body(f"{HOST}/session-dead", branch=BRANCH, session=DEAD,
                                                    sprint=SPRINT, pstart="976")),
            ("a batch with a start time and no pid", claim_body(BATCH, branch=BRANCH, session=DEAD, sprint=SPRINT,
                                                                pstart="976")),
        ):
            with self.subTest(label):
                self.fresh_world()
                self.ready(body)

                code, out = self.acquire()

                self.assertFalse(self.taken(code, out), out)
                self.assertEqual(self.mutations(), [])


class RunnerProcessTest(OldShapeWorld):
    def stat(self, pid, parent):
        path = Path(claim_takeover.PROC) / str(pid) / "stat"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{pid} (a b) S {parent} " + " ".join(["0"] * 18) + " 976 0 0\n")

    def test_ancestors_follow_the_parent_chain_up_to_init(self):
        self.stat(2166, 2164)
        self.stat(2164, 1)

        with mock.patch.object(claim_takeover.os, "getppid", return_value=2166):
            self.assertEqual(claim_takeover._ancestors(), [2166, 2164])

    def test_ancestors_without_procfs_ask_ps(self):
        answers = [subprocess.CompletedProcess([], 0, stdout=" 2164\n"),
                   subprocess.CompletedProcess([], 0, stdout=" 1\n")]
        with mock.patch.object(claim_takeover, "PROC", self.tmp / "no-proc"), \
                mock.patch.object(claim_takeover.os, "getppid", return_value=2166), \
                mock.patch.object(claim_takeover.subprocess, "run", side_effect=answers) as ps:
            self.assertEqual(claim_takeover._ancestors(), [2166, 2164])
        self.assertEqual(ps.call_args_list[0].args[0][:2], ["ps", "-o"])

    def test_the_runner_is_the_nearest_ancestor_with_a_running_record(self):
        running(claim_takeover.PROC, 2167)
        self.registry_only(self.record(RUNNER_SESSION, 2166), self.record("0c0c0c0c-other", 2167),
                           self.taker_record())
        with mock.patch.object(claim_takeover, "_ancestors", return_value=[2168, 2167, 2166]):
            self.assertEqual(claim_takeover.runner_fields(), {"pid": "2167", "pstart": "976"})
        with self.subTest("none registered"):
            with mock.patch.object(claim_takeover, "_ancestors", return_value=[2168]):
                self.assertEqual(claim_takeover.runner_fields(), {})


if __name__ == "__main__":
    unittest.main()
