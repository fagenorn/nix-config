"""The inbox reader lists the open issues that block each item as `blocked_by` and refuses an unreadable answer."""
import unittest

from agent_tools.system.forge_api import ForgeError

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_inbox import (
    C1, C2, C3, SLUG, ask, bullet_body, comment_node, decision_body, graphql_read, issue_node, page, pr_node, read)

TIER = "fast"


def blocker(number, state, repo=SLUG):
    return {"number": number, "state": state, "repository": {"nameWithOwner": repo}}


class BlockedByReadTest(unittest.TestCase):
    def test_an_item_lists_the_open_issues_that_block_it(self):
        blockers = [blocker(13, "CLOSED"), blocker(12, "OPEN"), blocker(12, "OPEN", SLUG.upper()),
                    blocker(40, "OPEN", "someone/else")]
        nodes = [issue_node(7, [comment_node(C1, decision_body())], blockers=blockers),
                 issue_node(8, [comment_node(C2, ask())]),
                 pr_node(9, [comment_node(C3, bullet_body("needs-label", ["needs the label"]))])]
        items = graphql_read(page(nodes))
        self.assertEqual({i["issue"]: i["blocked_by"] for i in items}, {7: [12], 8: [], 9: []})

    def test_an_unreadable_blocker_connection_fails_the_read(self):
        no_connection = issue_node(7, [])
        del no_connection["blockedBy"]
        table = [
            ("no blockedBy connection", page([no_connection]), "payload_invalid"),
            ("blockedBy truncated", page([{**issue_node(7, []), "blockedBy": {"totalCount": 101, "nodes": []}}]),
             "payload_incomplete"),
            ("blockedBy nodes is not a list", page([{**issue_node(7, []), "blockedBy": {"totalCount": 0,
                                                                                         "nodes": None}}]),
             "payload_invalid"),
            ("a blocker with no state", page([issue_node(7, [], blockers=[{
                "number": 5, "repository": {"nameWithOwner": SLUG}}])]), "payload_invalid"),
        ]
        for name, answer, code in table:
            with self.subTest(name):
                with self.assertRaises(ForgeError) as raised:
                    read(answer)
                self.assertEqual(raised.exception.code, code)


if __name__ == "__main__":
    unittest.main()
