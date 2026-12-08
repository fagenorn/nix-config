"""The shared base of the close-out scenario modules (`tests/test_engine_stubbed_close_out*.py`): the `CloseOut` case, which
reads what a run that posted nothing leaves behind."""

from __future__ import annotations

from tests.engine_stubbed_scenario import Landing
from tests.engine_stubbed_world import StubbedRun


class CloseOut(Landing):
    def posted_nothing(self, run: StubbedRun) -> None:
        """A refused hold or an unmet code criterion posts nothing and keeps the claim and worktree."""
        stored = run.forge.stored()
        self.assertEqual(len(stored), 1, [comment["body"] for comment in stored])
        self.assertTrue(stored[0]["body"].startswith("<!-- agent:claim v1 issue=41 "), stored[0]["body"])
        issue = run.forge.issue()
        self.assertEqual((issue["state"], issue["labels"], issue["created"]), ("open", ["in-progress"], []))
        self.assertEqual(len(run.claims()), 1)
        self.assertTrue(run.worktree_path.exists())
