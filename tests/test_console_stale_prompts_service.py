"""The first view a restarted console publishes holds no stale-check prompt, before any tracker read (#2276).

Run: just agent-workflow-tests
"""
import json
import unittest

from agent_tools.console import inbox
from agent_tools.console.event_log import EventLog

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_inbox import comment_node, issue_node, stale
from .test_console_tracker import Case, Scripted
from agent_tools.system.forge_api import ForgeError

TIER = "integration"  # a live console service and its sqlite log


class StaleRestartTest(Case):
    def test_the_first_published_view_after_a_restart_has_no_stale_check(self):
        (found,) = inbox.items_from_node("owner/p00", "octo/p00", issue_node(7, [comment_node(50, stale())]))
        EventLog(self.store).append([("inbox.seen", "owner/p00", found)])
        svc = self.open(Scripted(ForgeError("gh_failed", "tracker is down")))
        view = json.loads(svc.view_bytes)
        self.assertEqual(view["statement"]["inbox_items"], 0)
        self.assertNotIn(found["key"], [i["key"] for i in view["inbox"]["open"]])
        self.assertNotIn(found["key"], json.dumps(view))


if __name__ == "__main__":
    unittest.main()
