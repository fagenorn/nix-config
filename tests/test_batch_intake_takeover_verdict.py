"""A batch's intake accepts and carries the `takeover-eligible` claim verdict of `forge-claim status` through to acquisition.

Run: just agent-workflow-tests
"""
import re
import unittest

from .look_gate_world import BATCH_ID, PROGRAMS, UNMARKED, LookGateWorld
from .program_bridge import run_program


TIER = "fast"

VERDICT = "takeover-eligible"


class BatchIntakeTakeoverVerdictTest(unittest.TestCase):
    def test_an_abandoned_claim_reads_takeover_eligible_and_the_issue_goes_on_to_acquire(self):
        world = LookGateWorld(self)
        seen = []

        def actor(message):
            seen.append(message)
            reply = world.actor(message)
            if re.fullmatch(r"facts-\d+", message["label"] or ""):
                reply["claim"] = {"verdict": VERDICT, "by": "h1/session-gone"}
            return reply

        run = run_program(PROGRAMS / "deliver-batch.js", {
            "repo_root": str(world.clone), "batch_id": BATCH_ID, "child_script": str(PROGRAMS / "deliver-standard.js"),
            "issues": [UNMARKED]}, actor)

        self.assertIsNone(run["error"])
        facts = next(m for m in seen if re.fullmatch(r"facts-\d+", m["label"] or ""))
        self.assertIn(VERDICT, facts["schema"]["properties"]["claim"]["properties"]["verdict"]["enum"])
        self.assertIn(VERDICT, facts["prompt"])
        self.assertIn(f"acquire-{UNMARKED}", [m["label"] for m in seen])
        rows = {row.get("issue"): row for row in (run["result"] or {}).get("table", []) if isinstance(row, dict)}
        self.assertEqual(rows[UNMARKED]["outcome"], "landed")


if __name__ == "__main__":
    unittest.main()
