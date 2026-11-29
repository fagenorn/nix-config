"""deliver-standard.js: a marked resume with no approved head carries the approval the console recorded (issue 1918).

Run: just agent-workflow-tests
"""

from __future__ import annotations

import unittest

from .test_deliver_standard_program import ARGS, AWAIT_REASON, B, D, LOOK_MERGED, MARKED, SHA, labels, prompt, run

TIER = "integration"


class RecordedLookResumeTest(unittest.TestCase):
    """The record names the pull request and no approved head; the forge's latest read names an approval at an earlier head."""

    APPROVED = {"verdict": "approved", "head": B, "comment_id": 7, "pr": 42}
    CARRIED = {"verdict": "carried", "from": B, "reason": None, "rule": "pictures", "comment_id": 501}

    def resume(self, replies=None):
        first, _ = run(patch={"setup": {"look": MARKED}})
        self.assertEqual(first["stage"], "awaiting-look")
        self.assertEqual(first["cont"]["look"], {"pr": 42, "head": SHA})
        replies = dict({"look-latest": self.APPROVED, "look-carry": self.CARRIED,
                        "look-status": {"verdict": "approved", "kept_from": B}}, **(replies or {}))
        return run(args=dict(ARGS, cont=first["cont"]), patch=LOOK_MERGED, replies=replies)

    def test_a_resume_with_no_approved_head_carries_the_recorded_approval_and_lands(self):
        result, calls = self.resume()
        got = labels(calls)
        self.assertEqual(result["stage"], "done", got)
        order = ["look-latest", "look-carry-verify", "look-carry", "merge"]
        self.assertEqual([l for l in got if l in order], order)
        self.assertNotIn("look-pr", got)
        self.assertFalse([l for l in got if l.startswith("look-checks-")], got)
        self.assertIn("look-approval latest --repo owner/repo --issue 9 --pr 42", prompt(calls, "look-latest"))
        self.assertIn("look-approval carry --repo owner/repo --issue 9 --pr 42 --from " + B + " --head " + D, prompt(calls, "look-carry"))
        self.assertIn("--match-head-commit " + D, prompt(calls, "merge"))
        stopped, _ = self.resume(replies={"merge": None})
        self.assertEqual(stopped["stage"], "merge")
        self.assertEqual(stopped["cont"]["look"], {"pr": 42, "head": D, "approved": D, "owner": B})


class RecordedLookStopTest(unittest.TestCase):
    """The resume's stop names what stopped the carry; a refused or failed read stores nothing (issue 1918)."""

    BARE = {"head": D, "clean": True, "merge_only": True,
            "results": [{"id": "build", "status": "pass", "summary": "ok"}]}
    LOOK = " ".join(("the approval of", B, "does not carry to", D))

    def stops(self, replies, reason, head=D):
        """A resume whose latest read names B: it stops at awaiting-look with no merge, and `reason` leads the stop's reason."""
        result, calls = RecordedLookResumeTest().resume(replies)
        got = labels(calls)
        self.assertEqual(result["stage"], "awaiting-look", got)
        self.assertEqual(result["reason"], reason + "; " + AWAIT_REASON)
        self.assertNotIn("merge", got)
        self.assertEqual(result["cont"]["look"], {"pr": 42, "head": head})
        return got

    def needed(self, reason, rule):
        return {"look-carry": {"verdict": "needed", "from": B, "reason": reason, "rule": rule, "comment_id": None}}

    def test_a_differing_picture_stops_naming_the_pictures_rule(self):
        self.stops(self.needed("pictures-differ", "pictures"), self.LOOK + ": pictures-differ")

    def test_a_changed_look_file_stops_naming_the_look_files_rule(self):
        replies = dict(self.needed("look-files-differ", "look-files"), **{"look-carry-verify": self.BARE})
        self.stops(replies, self.LOOK + ": look-files-differ")

    def test_a_touched_own_file_with_no_pictures_taken_stops_for_the_pictures_naming_the_own_files_rule(self):
        # With no pictures taken the CLI falls back to the own-files rule, and only pictures can settle its refusal.
        replies = dict(self.needed("own-files-touched", "own-files"), **{"look-carry-verify": self.BARE})
        result, calls = RecordedLookResumeTest().resume(replies)
        self.assertEqual(result["stage"], "look-pictures", labels(calls))
        self.assertEqual(result["reason"], "the approval of " + B + " may carry to " + D
                         + " when the pictures of " + D + " are identical to the ones the owner approved, which this "
                         "delivery did not take (own-files-touched); issue 9 needs the pictures of the head it names")
        self.assertNotIn("merge", labels(calls))

    def test_a_non_merge_commit_stops_naming_the_merges_rule(self):
        self.stops(self.needed("not-merges", "pictures"), self.LOOK + ": not-merges")

    def test_an_unreadable_recorded_approval_stops_naming_the_read(self):
        cases = {"error": ({"verdict": "error", "detail": "forge outage"}, ": forge outage"),
                 "missing": (None, ""),
                 "no verdict": ({"detail": "x"}, ": x"),
                 "throw": ("throw", ""),
                 "no pull request": (dict(RecordedLookResumeTest.APPROVED, pr=None), ""),
                 "malformed record": ({"verdict": "error", "error": "malformed", "detail": "the newest recorded approval "
                                       "(comment 7) names a head that is not a full sha"},
                                      ": the newest recorded approval (comment 7) names a head that is not a full sha")}
        for name, (reply, detail) in cases.items():
            with self.subTest(case=name):
                got = self.stops({"look-latest": reply}, "the recorded approval could not be read: look-approval latest answered "
                                 + ("nothing" if reply in (None, "throw") else reply.get("verdict") or "no verdict") + detail, head=SHA)
                self.assertNotIn("look-carry", got)
        with self.subTest(case="short head reported as approved"):
            self.stops({"look-latest": {"verdict": "approved", "head": "abc1234", "comment_id": 7, "pr": 42}},
                       "the recorded approval could not be read: look-approval latest answered approved", head=SHA)

    def test_another_pull_requests_approval_is_never_carried(self):
        got = self.stops({"look-latest": dict(RecordedLookResumeTest.APPROVED, pr=43)},
                         "the recorded approval is for PR #43, not PR #42: look-approval latest named another pull request", head=SHA)
        self.assertNotIn("look-carry", got)
        self.assertNotIn("look-carry-verify", got)
