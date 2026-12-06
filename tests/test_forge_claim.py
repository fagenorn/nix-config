"""forge-claim (issue 623): acquire, renew and release against the fake gh."""
import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.claims import forge_claim
from agent_tools.claims import forge_markers as fm
from .forge_world import ForgeWorld, host_clock

SLUG, ISSUE = "octo/widgets", 7
ME, OTHER = "mbp/session-a", "eleven-m5/session-b"
T0 = "2026-11-06T10:00:00Z"
MATCH = {"issue": str(ISSUE)}
LIST = ["api", "--paginate", "--slurp", f"repos/{SLUG}/issues/{ISSUE}/comments?per_page=100"]
ENSURE = ["api", "-X", "POST", f"repos/{SLUG}/labels", "-f", "name=in-progress", "-f", "color=FBCA04"]
ADD = ["api", "-X", "POST", f"repos/{SLUG}/issues/{ISSUE}/labels", "-f", "labels[]=in-progress"]
REMOVE = ["api", "-X", "DELETE", f"repos/{SLUG}/issues/{ISSUE}/labels/in-progress"]
OA_ENSURE = ["api", "-X", "POST", f"repos/{SLUG}/labels", "-f", "name=owner-action", "-f", "color=D93F0B"]
OA_ADD = ["api", "-X", "POST", f"repos/{SLUG}/issues/{ISSUE}/labels", "-f", "labels[]=owner-action"]
OA_REMOVE = ["api", "-X", "DELETE", f"repos/{SLUG}/issues/{ISSUE}/labels/owner-action"]


def claim_body(holder, **extra):
    return fm.render("claim", {"issue": str(ISSUE), "holder": holder, **extra}, f"Claimed by {holder}.")


def oa_body(claim_id, holder, ticked=False):
    return fm.render("owner-action", {"issue": str(ISSUE), "reason": "stale-claim", "claim": str(claim_id)},
                     f"The claim of {holder} has had no renewal, push or pull request activity for 24 hours.",
                     f"- [{'x' if ticked else ' '}] Release this claim")


def comment(cid, body, updated_at=T0):
    return {"id": cid, "body": body, "updated_at": updated_at, "created_at": updated_at}


def post(body):
    return ["api", "-X", "POST", f"repos/{SLUG}/issues/{ISSUE}/comments", "-f", f"body={body}"]


def patch(cid, body):
    return ["api", "-X", "PATCH", f"repos/{SLUG}/issues/comments/{cid}", "-f", f"body={body}"]


def common(command, holder=ME):
    return [command, "--repo", SLUG, "--issue", str(ISSUE), "--holder", holder]


def run(*argv):
    """In-process: policy and clock rows."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = forge_claim.main(list(argv))
    return code, json.loads(out.getvalue())


def start_cli(*argv):
    """A child `python -m agent_tools.claims.forge_claim` in the current (fake) world."""
    return subprocess.Popen([sys.executable, "-m", "agent_tools.claims.forge_claim", *argv], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env=dict(os.environ))


def finish(proc):
    stdout, _ = proc.communicate(timeout=120)
    lines = stdout.splitlines()
    assert len(lines) == 1, stdout  # exactly one JSON object, one line (D8)
    return proc.returncode, json.loads(lines[0])


def run_cli(*argv):
    return finish(start_cli(*argv))


def interleave(test, after_listing, action):
    """Run `action` once, right after the `after_listing`-th listing of the module under test returns:
    another caller's whole command lands between that read and the caller's next write."""
    real, seen = fm.list_markers, [0]

    def listing(*args, **kwargs):
        result = real(*args, **kwargs)
        seen[0] += 1
        if seen[0] == after_listing:
            action()
        return result
    patcher = mock.patch.object(fm, "list_markers", listing)
    patcher.start()
    test.addCleanup(patcher.stop)


class Base(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        os.environ.pop("CONSOLE_SPRINT_ID", None)
        self.slept = []
        patcher = mock.patch.object(forge_claim, "sleep", self.slept.append)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.fresh_world()

    def fresh_world(self):
        self.world = ForgeWorld(self)
        for argv in (ENSURE, ADD, REMOVE, OA_ENSURE, OA_ADD, OA_REMOVE):
            self.world.respond("gh", argv)
        self.world.respond("gh", NOW, stdout="HTTP/2.0 200 OK\nDate: Fri, 06 Nov 2026 10:00:00 GMT\n\n{}")

    def store(self, *comments, next_id=40, schedule=(), lose_reply=()):
        self.world.comment_store(SLUG, ISSUE, list(comments), next_id=next_id, schedule=schedule,
                                 lose_reply=lose_reply, default_association="OWNER")

    def mutations(self):
        return [argv for argv in self.world.argvs("gh") if "-X" in argv]

    def live(self, kind="claim"):
        markers = [m for m in (fm.parse(c) for c in self.world.stored()) if m]
        return [m for m in markers if m.kind == kind and fm.is_live(m, markers)]


class AcquireTest(Base):
    def test_free_issue_is_acquired_and_labelled(self):
        self.store(next_id=11)
        code, out = run(*common("acquire"))
        self.assertEqual((code, out["verdict"], out["comment_id"], out["by"]), (0, "acquired", 11, None))
        self.assertEqual(self.mutations(), [post(claim_body(ME)), ENSURE, ADD])
        self.assertEqual([m.fields["holder"] for m in self.live()], [ME])

    def test_branch_is_recorded(self):
        self.store(next_id=11)
        code, out = run(*common("acquire"), "--branch", "issue-7-x")
        self.assertEqual((code, out["verdict"]), (0, "acquired"))
        self.assertEqual(self.live()[0].fields["branch"], "issue-7-x")

    def test_own_claim_resumes(self):
        self.store(comment(5, claim_body(ME)))
        code, out = run(*common("acquire"))
        self.assertEqual((code, out["verdict"], out["comment_id"]), (0, "already_held", 5))
        self.assertEqual(self.mutations(), [ENSURE, ADD])

    def test_other_claim_is_held_by_and_untouched(self):
        self.store(comment(5, claim_body(OTHER)))
        code, out = run(*common("acquire"))
        self.assertEqual((code, out["verdict"], out["by"]), (3, "held_by", OTHER))
        self.assertEqual(self.mutations(), [])

    def test_acquire_releases_an_abandoned_claim_and_takes_the_issue(self):
        self.store(comment(5, claim_body(OTHER), OLD), next_id=30)
        code, out = run(*common("acquire"))
        self.assertEqual((code, out["verdict"], out["comment_id"], out["released_abandoned"]),
                         (0, "acquired", 31, [5]))
        self.assertEqual(self.mutations(), [post(fm.end_body(5, "abandoned")), REMOVE,
                                            patch(5, claim_body(OTHER, released="abandoned")),
                                            post(claim_body(ME)), ENSURE, ADD])
        self.assertEqual([m.fields["holder"] for m in self.live()], [ME])

    def test_acquire_against_a_stale_but_not_abandoned_claim_is_held_by(self):
        self.store(comment(5, claim_body(OTHER), STALE_ONLY))
        code, out = run(*common("acquire"))
        self.assertEqual((code, out["verdict"], out["by"], out["released_abandoned"]), (3, "held_by", OTHER, []))
        self.assertEqual(self.mutations(), [])

    def test_an_own_idle_claim_is_resumed_not_released(self):
        self.store(comment(5, claim_body(ME), OLD))
        code, out = run(*common("acquire"))
        self.assertEqual((code, out["verdict"], out["comment_id"], out["released_abandoned"]),
                         (0, "already_held", 5, []))
        self.assertEqual(self.mutations(), [ENSURE, ADD])

    def test_forge_error_is_exit_1(self):
        self.world.respond("gh", LIST, exit=1, stderr="gh: Server Error (HTTP 500)")
        code, out = run(*common("acquire"))
        self.assertEqual((code, out["verdict"], out["error"]), (1, "error", "gh_failed"))

    def test_usage_errors_are_json_exit_2(self):
        for argv in (common("acquire", holder="no-slash"), ["steal", "--repo", SLUG], []):
            with self.subTest(argv=argv):
                with contextlib.redirect_stderr(io.StringIO()):
                    code, out = run(*argv)
                self.assertEqual((code, out["verdict"], out["error"]), (2, "error", "usage"))
                self.assertTrue(out["detail"])
        self.assertEqual(self.world.argvs("gh"), [])


class CliTest(Base):
    """`python -m agent_tools.claims.forge_claim` as a child process (docs/standards/agent-helpers.md rule 5)."""

    def test_acquire_exit_0_one_json_line(self):
        self.store(next_id=11)
        code, out = run_cli(*common("acquire"))
        self.assertEqual((code, out["verdict"], out["comment_id"]), (0, "acquired", 11))

    def test_held_by_exit_3(self):
        self.store(comment(5, claim_body(OTHER)))
        code, out = run_cli(*common("acquire"))
        self.assertEqual((code, out["verdict"], out["by"]), (3, "held_by", OTHER))

    def test_forge_error_exit_1(self):
        self.world.respond("gh", LIST, exit=1, stderr="gh: Forbidden (HTTP 403)")
        code, out = run_cli(*common("acquire"))
        self.assertEqual((code, out["error"], out["transient"]), (1, "gh_failed", False))

    def test_usage_error_exit_2(self):
        code, out = run_cli(*common("acquire", holder="no-slash"))
        self.assertEqual((code, out["verdict"], out["error"]), (2, "error", "usage"))

    def test_racing_acquires_leave_one_claim(self):
        self.store(next_id=101, schedule=["list", "list", f"post:holder={ME}", f"post:holder={OTHER}",
                                          "list", "list"])
        mine, theirs = start_cli(*common("acquire")), start_cli(*common("acquire", holder=OTHER))
        (my_code, my_out), (their_code, their_out) = finish(mine), finish(theirs)
        self.assertEqual((my_code, my_out["verdict"], my_out["comment_id"]), (0, "acquired", 101))
        self.assertEqual((their_code, their_out["verdict"], their_out["by"]), (3, "lost_to", ME))
        self.assertEqual([m.fields["holder"] for m in self.live()], [ME])
        self.assertNotIn(102, [c["id"] for c in self.world.stored()])


class ReleaseRenewTest(Base):
    def test_renew_edits_the_same_comment(self):
        for before, after in (({}, "1"), ({"renewed": "1"}, "2")):
            with self.subTest(before=before):
                self.fresh_world()
                self.store(comment(5, claim_body(ME, **before)))
                code, out = run(*common("renew"))
                self.assertEqual((code, out["verdict"], out["comment_id"]), (0, "renewed", 5))
                self.assertEqual(self.mutations(), [patch(5, claim_body(ME, renewed=after))])
                self.assertEqual([c["id"] for c in self.world.stored()], [5])

    def test_renew_by_another_holder_is_not_held(self):
        self.store(comment(5, claim_body(OTHER)))
        code, out = run(*common("renew"))
        self.assertEqual((code, out["verdict"], out["by"]), (3, "not_held", OTHER))
        self.assertEqual(self.mutations(), [])

    def test_renew_retires_the_owner_action_on_its_claim(self):
        self.store(comment(5, claim_body(ME)), comment(30, oa_body(5, ME)))
        code, out = run(*common("renew"))
        self.assertEqual((code, out["verdict"]), (0, "renewed"))
        self.assertEqual(self.mutations(), [patch(5, claim_body(ME, renewed="1")),
                                            post(fm.end_body(30, "renewed")), OA_REMOVE])
        self.assertEqual(self.live("owner-action"), [])

    def test_release_removes_the_label_when_no_live_claim_remains(self):
        self.store(comment(5, claim_body(ME)))
        code, out = run(*common("release"))
        self.assertEqual((code, out["verdict"], out["comment_id"], out["label_removed"]),
                         (0, "released", 5, True))
        self.assertEqual(self.mutations(), [post(fm.end_body(5, "done")),
                                            patch(5, claim_body(ME, released="done")), REMOVE])
        self.assertEqual(self.live(), [])

    def test_release_keeps_the_label_while_another_live_claim_remains(self):
        self.store(comment(5, claim_body(ME)), comment(9, claim_body(OTHER)))
        code, out = run(*common("release"), "--reason", "merged")
        self.assertEqual((code, out["verdict"], out["label_removed"]), (0, "released", False))
        self.assertEqual(self.mutations(), [post(fm.end_body(5, "merged")),
                                            patch(5, claim_body(ME, released="merged"))])

    def test_release_retires_the_owner_action_and_its_label(self):
        self.store(comment(5, claim_body(ME)), comment(30, oa_body(5, ME)))
        code, out = run(*common("release"))
        self.assertEqual((code, out["verdict"]), (0, "released"))
        self.assertEqual(self.mutations(), [post(fm.end_body(5, "done")), patch(5, claim_body(ME, released="done")),
                                            post(fm.end_body(30, "released")), OA_REMOVE, REMOVE])
        self.assertEqual(self.live("owner-action"), [])

    def test_release_ends_only_the_claim_of_its_own_holder(self):
        self.store(comment(3, claim_body(OTHER)), comment(5, claim_body(ME)))
        code, out = run(*common("release"))
        self.assertEqual((code, out["verdict"], out["comment_id"], out["label_removed"]),
                         (0, "released", 5, False))
        self.assertEqual(self.mutations(), [post(fm.end_body(5, "done")),
                                            patch(5, claim_body(ME, released="done"))])

    def test_renew_leaves_an_owner_action_of_another_claim(self):
        self.store(comment(5, claim_body(ME)), comment(30, oa_body(99, OTHER)))
        code, out = run(*common("renew"))
        self.assertEqual((code, out["verdict"]), (0, "renewed"))
        self.assertEqual(self.mutations(), [patch(5, claim_body(ME, renewed="1"))])
        self.assertEqual([m.comment_id for m in self.live("owner-action")], [30])

    def test_release_without_a_claim_is_not_held(self):
        self.store()
        code, out = run(*common("release"))
        self.assertEqual((code, out["verdict"]), (3, "not_held"))
        self.assertEqual(self.mutations(), [REMOVE])  # a free issue carries no in-progress label

    def test_a_delayed_renewal_cannot_revive_a_released_claim(self):
        # renew reads claim 5; release ends it; OTHER acquires; only then does renew's PATCH land.
        self.store(comment(5, claim_body(ME)),
                   schedule=["list", "post:agent:end v1 of=5 ", f"post:holder={OTHER}", "patch:5:renewed=1"])
        renewal = start_cli(*common("renew"))
        self.world.wait_cursor(1)
        code, out = run_cli(*common("release"))
        self.assertEqual((code, out["verdict"]), (0, "released"))
        code, out = run_cli(*common("acquire", holder=OTHER))
        self.assertEqual((code, out["verdict"]), (0, "acquired"))
        code, out = finish(renewal)
        self.assertEqual((code, out["verdict"], out["comment_id"]), (3, "not_held", 5))
        claim5 = next(c["body"] for c in self.world.stored() if c["id"] == 5)
        self.assertEqual(claim5, claim_body(ME, renewed="1"))  # the stale PATCH dropped `released` ...
        self.assertEqual([m.fields["holder"] for m in self.live()], [OTHER])  # ... and the end still holds

    def test_release_does_not_strip_the_label_from_a_claim_acquired_meanwhile(self):
        # COR-002: release lists no live claim, OTHER acquires and labels, then release removes the label.
        self.store(comment(5, claim_body(ME)))
        interleave(self, 2, lambda: run(*common("acquire", holder=OTHER)))
        code, out = run(*common("release"))
        self.assertEqual((code, out["verdict"], out["label_removed"]), (0, "released", False))
        self.assertEqual(self.mutations()[-3:], [REMOVE, ENSURE, ADD])
        self.assertEqual([m.fields["holder"] for m in self.live()], [OTHER])

    def test_release_retry_finishes_after_the_comment_edit_failed(self):
        # COR-003: the end marker is written, the PATCH fails; the same release again completes it.
        self.store(comment(5, claim_body(ME)))
        with mock.patch.object(fm, "edit", side_effect=fm.ForgeError("gh_failed", "boom")):
            code, out = run(*common("release"))
        self.assertEqual((code, out["verdict"]), (1, "error"))
        self.assertEqual(self.mutations(), [post(fm.end_body(5, "done"))])
        code, out = run(*common("release"))
        self.assertEqual((code, out["verdict"], out["comment_id"], out["label_removed"]),
                         (0, "released", 5, True))
        self.assertEqual(self.mutations(), [post(fm.end_body(5, "done")),
                                            patch(5, claim_body(ME, released="done")), REMOVE])
        self.assertEqual([c["id"] for c in self.world.stored()], [5, 40])  # no second end marker

    def test_release_retry_removes_the_label_after_its_removal_failed(self):
        # COR-003: everything is written, only the label removal failed; the retry removes it.
        self.store(comment(5, claim_body(ME)))
        self.world.respond("gh", REMOVE, exit=1, stderr="gh: Server Error (HTTP 500)")
        code, out = run(*common("release"))
        self.assertEqual((code, out["verdict"], out["error"]), (1, "error", "gh_failed"))
        self.world.respond("gh", REMOVE)
        code, out = run(*common("release"))
        self.assertEqual((code, out["verdict"], out["comment_id"], out["label_removed"]), (0, "released", 5, True))
        self.assertEqual(self.mutations()[-1], REMOVE)
        self.assertEqual(len(self.world.stored()), 2)  # no second end marker, no second edit
        self.assertEqual(self.mutations().count(patch(5, claim_body(ME, released="done"))), 1)

    def test_release_retry_finishes_retiring_the_owner_actions(self):
        # Finding 3a: the claim is ended and edited, then retirement fails at the marker's end or at
        # the label removal; the same release again ends the marker and removes the label.
        for failing in ("end", "label"):
            with self.subTest(failing=failing):
                self.fresh_world()
                self.store(comment(5, claim_body(ME)), comment(30, oa_body(5, ME)))
                if failing == "label":
                    self.world.respond("gh", OA_REMOVE, exit=1, stderr="gh: Server Error (HTTP 500)")
                    code, out = run(*common("release"))
                    self.world.respond("gh", OA_REMOVE)
                else:
                    real_end = fm.end
                    with mock.patch.object(fm, "end", side_effect=lambda s, i, of, r: (
                            real_end(s, i, of, r) if of == 5 else (_ for _ in ()).throw(fm.ForgeError("gh_failed", "boom")))):
                        code, out = run(*common("release"))
                self.assertEqual((code, out["verdict"]), (1, "error"))
                code, out = run(*common("release"))
                self.assertEqual((code, out["verdict"], out["comment_id"]), (0, "released", 5))
                self.assertEqual(self.live("owner-action"), [])
                self.assertEqual(self.mutations()[-2:], [OA_REMOVE, REMOVE])
                self.assertEqual(self.mutations().count(post(fm.end_body(5, "done"))), 1)

    def test_release_after_a_later_claim_does_not_touch_an_old_claim(self):
        # Finding 3b: claim 5 was released, a delayed renew PATCH dropped its `released` field and
        # OTHER claimed since; a release by ME now holds nothing and leaves claim 5 as it is.
        dropped = claim_body(ME, renewed="1")
        self.store(comment(5, dropped), comment(6, fm.end_body(5, "done")), comment(7, claim_body(OTHER)))
        code, out = run(*common("release"))
        self.assertEqual((code, out["verdict"], out["comment_id"], out["label_removed"]),
                         (3, "not_held", None, False))
        self.assertEqual(self.mutations(), [])
        self.assertEqual(next(c["body"] for c in self.world.stored() if c["id"] == 5), dropped)

    def test_release_by_a_non_holder_leaves_the_label_of_a_live_claim(self):
        self.store(comment(5, claim_body(OTHER)))
        code, out = run(*common("release"))
        self.assertEqual((code, out["verdict"], out["label_removed"]), (3, "not_held", False))
        self.assertEqual(self.mutations(), [])


NOW = ["api", "--include", "rate_limit"]
PUSH = ["api", f"repos/{SLUG}/activity?ref=refs/heads/topic&activity_type=push&per_page=1"]
PRS = ["api", f"repos/{SLUG}/pulls?state=all&head=octo:topic&per_page=100"]
WRONG_CLOCKS = (datetime(1970, 1, 1, tzinfo=timezone.utc), datetime(2100, 1, 1, tzinfo=timezone.utc))
OLD = "2026-11-01T00:00:00Z"  # server now is 2026-11-06T10:00:00Z
STALE_ONLY = "2026-11-04T10:00:00Z"  # 48 hours before the server now: stale, not abandoned


class StatusTest(Base):
    def under_wrong_clocks(self, *argv):
        results = []
        for instant in WRONG_CLOCKS:
            with host_clock(instant, forge_claim, fm):
                results.append(run(*argv))
        return results

    def comment_posts(self):
        return [a for a in self.world.argvs("gh")
                if a[:4] == ["api", "-X", "POST", f"repos/{SLUG}/issues/{ISSUE}/comments"]]

    VERIFY_PROMPT = fm.render(
        "owner-action", {"reason": "verify-ask", "block": "10.0123456789abcdef", "check": "0", "host": "mbp"},
        "AC1: the owner's answer is needed.", "Is the dock icon bright?\n\n- [ ] Accept\n- [ ] Reject")

    def test_a_stale_status_leaves_a_verify_pending_prompt_and_its_label(self):
        self.store(comment(5, claim_body(OTHER), STALE_ONLY), comment(31, self.VERIFY_PROMPT), next_id=40)
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"]), (0, "stale"))
        ended = [a for a in self.mutations() if a[:4] == post("")[:4] and "agent:end v1 of=31 " in a[5]]
        self.assertEqual(ended, [])
        self.assertNotIn(OA_REMOVE, self.mutations())
        self.assertIn(31, [m.comment_id for m in self.live("owner-action")])

    def test_a_fresh_status_with_an_obsolete_claim_prompt_keeps_the_label_for_a_verify_prompt(self):
        self.store(comment(5, claim_body(OTHER, renewed="1")), comment(30, oa_body(5, OTHER)),
                   comment(31, self.VERIFY_PROMPT))
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"]), (0, "held_by"))
        self.assertEqual(self.mutations(), [post(fm.end_body(30, "renewed"))])

    def test_the_clock_seam_reaches_both_modules(self):
        for instant in WRONG_CLOCKS:
            with host_clock(instant, forge_claim, fm):
                self.assertEqual(forge_claim.datetime.now(timezone.utc), instant)
                self.assertEqual(fm.datetime.now(timezone.utc), instant)

    def test_free(self):
        self.store()
        for code, out in self.under_wrong_clocks(*common("status")):
            self.assertEqual((code, out["verdict"], out["released_by_owner"]), (0, "free", []))
        self.assertNotIn(NOW, self.world.argvs("gh"))

    def test_fresh_claim_is_held_by_whatever_the_host_clock(self):
        self.store(comment(5, claim_body(OTHER), "2026-11-05T10:00:01Z"))
        for code, out in self.under_wrong_clocks(*common("status")):
            self.assertEqual((code, out["verdict"], out["by"], out["comment_id"]), (0, "held_by", OTHER, 5))
        self.assertEqual(self.mutations(), [])

    def test_branch_push_or_pr_event_keeps_a_claim_fresh(self):
        for push, prs in (([{"timestamp": "2026-11-06T09:00:00Z"}], []),
                          ([], [{"updated_at": "2026-11-06T09:00:00Z"}])):
            with self.subTest(push=push, prs=prs):
                self.fresh_world()
                self.store(comment(5, claim_body(OTHER, branch="topic"), OLD))
                self.world.respond_json("gh", PUSH, push)
                self.world.respond_json("gh", PRS, prs)
                for code, out in self.under_wrong_clocks(*common("status")):
                    self.assertEqual((code, out["verdict"], out["activity_at"]),
                                     (0, "held_by", "2026-11-06T09:00:00Z"))

    def test_a_stale_claim_posts_no_owner_action_and_adds_no_label(self):
        self.store(comment(5, claim_body(OTHER), STALE_ONLY), next_id=30)
        for code, out in self.under_wrong_clocks(*common("status")):
            self.assertEqual((code, out["verdict"], out["by"], out["released_abandoned"]), (0, "stale", OTHER, []))
            self.assertNotIn("owner_action_comment_id", out)
            self.assertNotIn("owner_action_posted", out)
        self.assertEqual(self.comment_posts(), [])
        self.assertNotIn(OA_ENSURE, self.mutations())
        self.assertNotIn(OA_ADD, self.mutations())
        self.assertEqual([m.fields["holder"] for m in self.live()], [OTHER])

    def test_a_stale_status_withdraws_a_prompt_posted_before(self):
        self.store(comment(5, claim_body(OTHER), STALE_ONLY), comment(30, oa_body(5, OTHER)), next_id=40)
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"], out["by"]), (0, "stale", OTHER))
        self.assertEqual(self.mutations(), [post(fm.end_body(30, "withdrawn")), OA_REMOVE])
        self.assertEqual(self.live("owner-action"), [])
        self.assertEqual([m.fields["holder"] for m in self.live()], [OTHER])

    def test_an_abandonment_marker_of_an_untrusted_author_persists_nothing_on_the_claim(self):
        # C4: the end marker alone is removable; recovery must not turn it into a `released` edit that is not.
        fresh = "2026-11-05T10:00:01Z"
        stranger = {**comment(6, fm.end_body(5, "abandoned"), fresh), "author_association": "NONE"}
        self.store(comment(5, claim_body(OTHER), fresh), stranger, next_id=40)
        code, out = run(*common("status"))
        self.assertEqual((code, out["released_abandoned"]), (0, []))
        self.assertEqual([a for a in self.mutations() if a[2:3] == ["PATCH"]], [])
        self.assertEqual(next(c["body"] for c in self.world.stored() if c["id"] == 5), claim_body(OTHER))
        self.store(comment(5, claim_body(OTHER), fresh), next_id=40)  # the stranger deletes the comment
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"], out["by"]), (0, "held_by", OTHER))

    def test_an_abandonment_marker_of_a_trusted_collaborator_is_finished(self):
        collaborator = {**comment(6, fm.end_body(5, "abandoned"), OLD), "author_association": "COLLABORATOR"}
        self.store(comment(5, claim_body(OTHER), OLD), collaborator, next_id=40)
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"], out["released_abandoned"]), (0, "free", [5]))
        self.assertEqual(next(c["body"] for c in self.world.stored() if c["id"] == 5),
                         claim_body(OTHER, released="abandoned"))

    def test_a_withdrawal_interrupted_at_the_owner_action_label_is_repaired_by_the_next_status(self):
        # I3: the 48-hour claim's only prompt is ended, then the label removal fails; the next status finds no live
        # prompt, ends none, and still removes the label, the claim staying live.
        self.store(comment(5, claim_body(OTHER), STALE_ONLY), comment(30, oa_body(5, OTHER)), next_id=40)
        self.world.respond("gh", OA_REMOVE, exit=1, stderr="gh: Forbidden (HTTP 403)")
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"]), (1, "error"))
        self.assertIn(post(fm.end_body(30, "withdrawn")), self.mutations())
        self.world.respond("gh", OA_REMOVE)
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"], out["by"]), (0, "stale", OTHER))
        self.assertEqual(self.mutations().count(post(fm.end_body(30, "withdrawn"))), 1)
        self.assertGreaterEqual(self.mutations().count(OA_REMOVE), 2)
        self.assertEqual(self.mutations()[-1], OA_REMOVE)
        self.assertEqual([m.fields["holder"] for m in self.live()], [OTHER])
        self.assertEqual(self.live("owner-action"), [])

    def test_status_releases_a_claim_idle_for_72_hours(self):
        self.store(comment(5, claim_body(OTHER), "2026-11-03T10:00:00Z"), next_id=30)
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"], out["released_abandoned"]), (0, "free", [5]))
        self.assertEqual(self.mutations(), [post(fm.end_body(5, "abandoned")), REMOVE,
                                            patch(5, claim_body(OTHER, released="abandoned"))])
        self.assertEqual(self.live(), [])

    def test_an_abandoned_release_interrupted_at_the_owner_action_label_is_repaired_by_the_next_status(self):
        # B6: the prompt is ended, then its label removal fails; the next status finishes the release
        # and removes the label, though it ends no prompt itself, and a third status has nothing left.
        self.store(comment(5, claim_body(OTHER), OLD), comment(30, oa_body(5, OTHER)), next_id=40)
        self.world.respond("gh", OA_REMOVE, exit=1, stderr="gh: Forbidden (HTTP 403)")
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"]), (1, "error"))
        self.assertIn(post(fm.end_body(30, "released")), self.mutations())
        self.world.respond("gh", OA_REMOVE)
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"], out["released_abandoned"]), (0, "free", [5]))
        self.assertEqual(self.mutations().count(OA_REMOVE), 2)
        self.assertEqual(self.mutations().count(post(fm.end_body(30, "released"))), 1)
        before = self.mutations().count(OA_REMOVE)
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"], out["released_abandoned"]), (0, "free", []))
        self.assertEqual(self.mutations().count(OA_REMOVE), before)

    def test_status_keeps_a_claim_one_second_short_of_72_hours(self):
        self.store(comment(5, claim_body(OTHER), "2026-11-03T10:00:01Z"), next_id=30)
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"], out["released_abandoned"]), (0, "stale", []))
        self.assertEqual(self.mutations(), [])

    def test_a_push_inside_72_hours_keeps_a_stale_claim(self):
        self.store(comment(5, claim_body(OTHER, branch="topic"), OLD))
        self.world.respond_json("gh", PUSH, [{"timestamp": STALE_ONLY}])
        self.world.respond_json("gh", PRS, [])
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"], out["released_abandoned"], out["activity_at"]),
                         (0, "stale", [], STALE_ONLY))
        self.assertEqual(self.mutations(), [])

    def test_a_claim_renewed_before_the_fresh_listing_is_not_released(self):
        self.store(comment(5, claim_body(OTHER), "2026-11-03T10:00:00Z"))
        # listings: status, the release's fresh one (the renewal lands between them), the one after
        interleave(self, 1, lambda: fm.edit(SLUG, 5, claim_body(OTHER, renewed="1")))
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"], out["by"], out["released_abandoned"]), (0, "held_by", OTHER, []))
        self.assertNotIn(post(fm.end_body(5, "abandoned")), self.mutations())
        self.assertEqual([m.fields["holder"] for m in self.live()], [OTHER])

    def test_a_release_whose_end_lost_its_reply_is_finished_on_the_retry(self):
        self.store(comment(5, claim_body(OTHER), OLD), lose_reply=["post"])
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"], out["released_abandoned"]), (0, "free", [5]))
        self.assertEqual(self.slept, [20])
        self.assertEqual(self.mutations().count(post(fm.end_body(5, "abandoned"))), 1)
        self.assertEqual(next(c["body"] for c in self.world.stored() if c["id"] == 5),
                         claim_body(OTHER, released="abandoned"))
        self.assertIn(REMOVE, self.mutations())
        self.assertEqual(self.live(), [])

    def test_a_failed_label_removal_is_finished_by_the_next_verb_and_keeps_a_new_claims_label(self):
        self.store(comment(5, claim_body(OTHER), OLD), comment(30, oa_body(5, OTHER)), next_id=40)
        self.world.respond("gh", REMOVE, exit=1, stderr="gh: Forbidden (HTTP 403)")
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"], out["error"]), (1, "error", "gh_failed"))
        self.assertEqual(next(c["body"] for c in self.world.stored() if c["id"] == 5), claim_body(OTHER))
        self.assertIn(post(fm.end_body(5, "abandoned")), self.mutations())
        self.assertIn(post(fm.end_body(30, "released")), self.mutations())
        self.world.respond("gh", REMOVE)
        newer = "kyoto/session-c"
        self.store(*self.world.stored(), comment(7, claim_body(newer), T0), next_id=50)
        before = len(self.world.argvs("gh"))
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"], out["by"], out["released_abandoned"]), (0, "held_by", newer, [5]))
        later = self.world.argvs("gh")[before:]
        self.assertNotIn(REMOVE, later)  # the new claim is live: its label stays
        self.assertEqual(next(c["body"] for c in self.world.stored() if c["id"] == 5),
                         claim_body(OTHER, released="abandoned"))
        self.assertEqual([m.fields["holder"] for m in self.live()], [newer])

    def test_a_fresh_claim_retires_an_obsolete_owner_action(self):
        self.store(comment(5, claim_body(OTHER, renewed="1")), comment(30, oa_body(5, OTHER)))
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"]), (0, "held_by"))
        self.assertEqual(self.mutations(), [post(fm.end_body(30, "renewed")), OA_REMOVE])

    def test_a_tick_after_the_holder_renewed_releases_nothing(self):
        self.store(comment(5, claim_body(OTHER), STALE_ONLY), comment(30, oa_body(5, OTHER)), next_id=40)
        self.assertEqual(run(*common("renew", holder=OTHER))[1]["verdict"], "renewed")  # ends marker 30
        fm.edit(SLUG, 30, oa_body(5, OTHER, ticked=True))  # the owner ticks the old box afterwards
        code, out = run(*common("acquire"))
        self.assertEqual((code, out["verdict"], out["by"], out["released_by_owner"]), (3, "held_by", OTHER, []))
        self.assertEqual(self.mutations()[-1], patch(30, oa_body(5, OTHER, ticked=True)))  # acquire mutated nothing
        self.assertEqual([m.fields["holder"] for m in self.live()], [OTHER])
        self.assertEqual(self.live("owner-action"), [])

    def test_a_tick_on_a_claim_that_is_no_longer_stale_releases_nothing(self):
        self.store(comment(5, claim_body(OTHER, branch="topic"), OLD), comment(30, oa_body(5, OTHER, ticked=True)))
        self.world.respond_json("gh", PUSH, [{"timestamp": "2026-11-06T09:00:00Z"}])
        self.world.respond_json("gh", PRS, [])
        with host_clock(WRONG_CLOCKS[1], forge_claim, fm):
            code, out = run(*common("acquire"))
        self.assertEqual((code, out["verdict"], out["released_by_owner"]), (3, "held_by", []))
        self.assertEqual(self.mutations(), [post(fm.end_body(30, "renewed")), OA_REMOVE])
        self.assertEqual([m.fields["holder"] for m in self.live()], [OTHER])

    def test_acquire_against_an_unticked_stale_claim_is_held_by(self):
        self.store(comment(5, claim_body(OTHER), STALE_ONLY), comment(30, oa_body(5, OTHER)))
        for code, out in self.under_wrong_clocks(*common("acquire")):
            self.assertEqual((code, out["verdict"], out["by"]), (3, "held_by", OTHER))
        self.assertEqual(self.mutations(), [])

    def test_ticked_box_releases_and_acquire_proceeds(self):
        self.store(comment(5, claim_body(OTHER), OLD), comment(30, oa_body(5, OTHER, ticked=True)))
        with host_clock(WRONG_CLOCKS[0], forge_claim, fm):
            code, out = run(*common("acquire"))
        self.assertEqual((code, out["verdict"], out["comment_id"], out["released_by_owner"]),
                         (0, "acquired", 42, [5]))
        self.assertEqual(self.mutations(), [
            post(fm.end_body(5, "owner-action")), patch(5, claim_body(OTHER, released="owner-action")),
            post(fm.end_body(30, "released")), REMOVE, OA_REMOVE, post(claim_body(ME)), ENSURE, ADD])
        self.assertEqual([m.fields["holder"] for m in self.live()], [ME])

    def test_ticked_box_makes_status_free(self):
        self.store(comment(5, claim_body(OTHER), OLD), comment(30, oa_body(5, OTHER, ticked=True)))
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"], out["released_by_owner"]), (0, "free", [5]))
        self.assertEqual(self.live(), [])

    def test_a_tick_on_an_already_released_claim_only_ends_the_marker(self):
        self.store(comment(5, claim_body(OTHER, released="done"), OLD), comment(30, oa_body(5, OTHER, ticked=True)))
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"], out["released_by_owner"]), (0, "free", []))
        self.assertEqual(self.mutations(), [post(fm.end_body(30, "released")), OA_REMOVE])

    def test_a_delayed_renewal_cannot_revive_a_claim_released_by_the_box(self):
        # OTHER's renew reads claim 5; ME's acquire honours the tick and acquires; then the PATCH lands.
        self.store(comment(5, claim_body(OTHER), OLD), comment(30, oa_body(5, OTHER, ticked=True)),
                   schedule=["list", "post:agent:end v1 of=5 ", f"post:holder={ME}", "patch:5:renewed=1"])
        renewal = start_cli(*common("renew", holder=OTHER))
        self.world.wait_cursor(1)
        code, out = run_cli(*common("acquire"))
        self.assertEqual((code, out["verdict"], out["released_by_owner"]), (0, "acquired", [5]))
        code, out = finish(renewal)
        self.assertEqual((code, out["verdict"], out["comment_id"]), (3, "not_held", 5))
        self.assertEqual([m.fields["holder"] for m in self.live()], [ME])

    def test_an_honour_does_not_strip_the_label_from_a_claim_acquired_meanwhile(self):
        # Finding 1: status honours the box and lists no live claim; OTHER acquires and labels before
        # the label removal; the removal must be followed by a restore.
        self.store(comment(5, claim_body(ME), OLD), comment(30, oa_body(5, ME, ticked=True)))
        # listings: status, the honour's fresh re-check, the honour's closing listing
        interleave(self, 3, lambda: self.assertEqual(run(*common("acquire", holder=OTHER))[1]["verdict"],
                                                     "acquired"))
        code, out = run(*common("status"))
        self.assertEqual((code, out["verdict"], out["by"], out["released_by_owner"]), (0, "held_by", OTHER, [5]))
        labels = [a for a in self.mutations() if a in (REMOVE, ADD)]
        self.assertEqual(labels[-2:], [REMOVE, ADD])  # the label ends on the issue
        self.assertEqual([m.fields["holder"] for m in self.live()], [OTHER])

    def test_the_honour_reads_nothing_between_its_fresh_listing_and_the_end(self):
        # Finding 2: branch activity and server time are read before the fresh listing, so only the
        # `updated_at` comparison sits between that listing and the irreversible end of the claim.
        self.store(comment(5, claim_body(OTHER, branch="topic"), OLD),
                   comment(30, oa_body(5, OTHER, ticked=True)))
        self.world.respond_json("gh", PUSH, [])
        self.world.respond_json("gh", PRS, [])
        code, out = run(*common("acquire"))
        self.assertEqual((code, out["verdict"], out["released_by_owner"]), (0, "acquired", [5]))
        argvs = self.world.argvs("gh")
        ending = argvs.index(post(fm.end_body(5, "owner-action")))
        self.assertEqual(argvs[ending - 1], LIST)
        self.assertEqual((argvs[:ending].count(PUSH), argvs[:ending].count(PRS)), (1, 1))  # one read each

    def test_the_fresh_listing_is_judged_when_the_box_stays_ticked(self):
        # The claim moves between the first listing and the fresh one while its box stays ticked:
        # a renewal (updated_at moves) or a branch change (judged a renewal even at an old clock).
        for clock, fields in ((T0, {"renewed": "1"}), (STALE_ONLY, {"branch": "other"})):
            with self.subTest(fields=fields):
                self.fresh_world()
                self.world.comment_store(SLUG, ISSUE, [comment(5, claim_body(OTHER, branch="topic"), OLD),
                                                       comment(30, oa_body(5, OTHER, ticked=True))],
                                         next_id=40, clock=clock)
                self.world.respond_json("gh", PUSH, [])
                self.world.respond_json("gh", PRS, [])
                moved = claim_body(OTHER, branch=fields.get("branch", "topic"),
                                   **{k: v for k, v in fields.items() if k != "branch"})
                interleave(self, 1, lambda: fm.edit(SLUG, 5, moved))
                code, out = run(*common("acquire"))
                self.assertEqual((code, out["verdict"], out["by"], out["released_by_owner"]),
                                 (3, "held_by", OTHER, []))
                self.assertIn(post(fm.end_body(30, "renewed")), self.mutations())
                self.assertEqual([m.fields["holder"] for m in self.live()], [OTHER])

    def test_a_tick_read_before_the_holder_renewed_releases_nothing(self):
        # COR-001: acquire reads the stale claim and the ticked box, then OTHER renews (ending the box)
        # before acquire writes; the stale snapshot must not end the renewed claim.
        self.store(comment(5, claim_body(OTHER), OLD), comment(30, oa_body(5, OTHER, ticked=True)))
        interleave(self, 1, lambda: self.assertEqual(run(*common("renew", holder=OTHER))[1]["verdict"],
                                                     "renewed"))
        code, out = run(*common("acquire"))
        self.assertEqual((code, out["verdict"], out["by"], out["released_by_owner"]), (3, "held_by", OTHER, []))
        self.assertEqual([m.fields["holder"] for m in self.live()], [OTHER])
        self.assertNotIn(post(fm.end_body(5, "owner-action")), self.mutations())


class TransientRetryTest(Base):
    """Issue 740: a transport error retries the whole verb (D3, D4); tries running out is transient (D5)."""

    def test_two_network_failures_then_success_acquires(self):
        self.store(next_id=11)
        self.world.outage(2)
        code, out = run(*common("acquire"))
        self.assertEqual((code, out["verdict"], out["comment_id"]), (0, "acquired", 11))
        self.assertNotIn("transient", out)
        self.assertEqual(self.slept, [20, 40])
        self.assertEqual([m.fields["holder"] for m in self.live()], [ME])

    def test_two_network_failures_then_success_renews(self):
        self.store(comment(5, claim_body(ME)))
        self.world.outage(2)
        code, out = run(*common("renew"))
        self.assertEqual((code, out["verdict"], out["comment_id"]), (0, "renewed", 5))
        self.assertEqual(self.slept, [20, 40])
        self.assertEqual(self.live()[0].fields["renewed"], "1")  # the failed tries changed nothing

    def test_a_lasting_outage_is_error_transient_after_three_tries(self):
        for verb in ("acquire", "renew", "release", "status"):
            with self.subTest(verb=verb):
                self.fresh_world()
                self.slept.clear()
                self.store(comment(5, claim_body(ME)))
                self.world.outage()
                code, out = run(*common(verb))
                self.assertEqual((code, out["verdict"], out["error"], out["transient"]),
                                 (1, "error", "gh_failed", True))
                self.assertEqual(self.slept, [20, 40])
                self.assertEqual(self.world.argvs("gh"), [LIST] * 3)  # each try stops at its first listing

    def test_a_non_transport_error_is_not_retried(self):
        self.world.respond("gh", LIST, exit=1, stderr="gh: Forbidden (HTTP 403)")
        code, out = run(*common("acquire"))
        self.assertEqual((code, out["error"], out["transient"]), (1, "gh_failed", False))
        self.assertEqual(self.slept, [])
        self.assertEqual(self.world.argvs("gh"), [LIST])

    def test_contention_is_never_retried(self):
        self.store(comment(5, claim_body(OTHER)))
        self.assertEqual(run(*common("acquire"))[1]["verdict"], "held_by")
        self.assertEqual(run(*common("renew"))[1]["verdict"], "not_held")
        self.assertEqual(self.slept, [])

    def test_acquire_retried_after_its_claim_post_lost_its_reply_is_already_held(self):
        self.store(next_id=11, lose_reply=["post"])
        code, out = run(*common("acquire"))
        self.assertEqual((code, out["verdict"], out["comment_id"]), (0, "already_held", 11))
        self.assertEqual(self.slept, [20])
        self.assertEqual([c["id"] for c in self.world.stored()], [11])  # one claim, no second post
        self.assertEqual(self.mutations()[-2:], [ENSURE, ADD])

    def test_renew_retried_after_its_edit_lost_its_reply_renews_again(self):
        self.store(comment(5, claim_body(ME)), lose_reply=["edit"])
        code, out = run(*common("renew"))
        self.assertEqual((code, out["verdict"], out["comment_id"]), (0, "renewed", 5))
        self.assertEqual(self.slept, [20])
        self.assertEqual([c["id"] for c in self.world.stored()], [5])
        self.assertEqual(self.live()[0].fields["renewed"], "2")

    def test_renew_retried_after_its_owner_action_end_lost_its_reply_removes_the_label(self):
        # The end marker landed, its reply was lost; the retry finds no live marker and must still
        # shed the owner-action label before it reports renewed.
        self.store(comment(5, claim_body(ME)), comment(30, oa_body(5, ME)), next_id=40, lose_reply=["post"])
        code, out = run(*common("renew"))
        self.assertEqual((code, out["verdict"], out["comment_id"]), (0, "renewed", 5))
        self.assertEqual(self.slept, [20])
        self.assertEqual(self.live("owner-action"), [])
        self.assertEqual(self.mutations().count(post(fm.end_body(30, "renewed"))), 1)
        self.assertEqual(self.mutations()[-1], OA_REMOVE)

    def test_release_retried_after_its_end_post_lost_its_reply_ends_once(self):
        self.store(comment(5, claim_body(ME)), lose_reply=["post"])
        code, out = run(*common("release"))
        self.assertEqual((code, out["verdict"], out["comment_id"], out["label_removed"]),
                         (0, "released", 5, True))
        self.assertEqual(self.slept, [20])
        self.assertEqual(self.mutations().count(post(fm.end_body(5, "done"))), 1)
        self.assertEqual(self.live(), [])

class NoHostClockTest(unittest.TestCase):
    def test_cli_reads_no_host_clock(self):
        source = Path(forge_claim.__file__).read_text("utf-8")
        for spelling in ("time.time", ".now(", "utcnow", "date.today", "localtime"):
            self.assertNotIn(spelling, source)
        self.assertIn("from datetime import datetime", source)


if __name__ == "__main__":
    unittest.main()
