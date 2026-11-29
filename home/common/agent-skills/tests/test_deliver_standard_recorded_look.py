"""deliver-standard.js: a marked resume with no approved head carries the approval the console recorded (issue 1918).

Run: just agent-workflow-tests
"""

from __future__ import annotations

import unittest

from .test_deliver_standard_program import ARGS, B, D, LOOK_MERGED, MARKED, SHA, labels, prompt, run

TIER = "integration"


class RecordedLookResumeTest(unittest.TestCase):
    """The record names the pull request and no approved head; the forge's latest read names an approval at an earlier head."""

    APPROVED = {"verdict": "approved", "head": B, "comment_id": 7}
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
