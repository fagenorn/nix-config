"""The console reads whether the issues of its stopped runs are closed from the tracker.

Run: just agent-workflow-tests
"""

import unittest

from agent_tools.console import movement

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "fast"

QUERY = """query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    i3: issueOrPullRequest(number: 3) { ... on Issue { number state } }
    i7: issueOrPullRequest(number: 7) { ... on Issue { number state } }
    i9: issueOrPullRequest(number: 9) { ... on Issue { number state } }
    i12: issueOrPullRequest(number: 12) { ... on Issue { number state } }
  }
}"""


class IssueStatesReadTest(unittest.TestCase):
    def test_an_answer_reads_each_issue_closed_or_open_and_leaves_the_rest_unknown(self):
        calls = []

        def call(argv):
            calls.append(argv)
            # A pull request matches no `... on Issue` fragment, so its node is empty.
            return {"data": {"repository": {"i3": {"number": 3, "state": "CLOSED"},
                                            "i7": {"number": 7, "state": "OPEN"},
                                            "i9": {}, "i12": None}}}

        self.assertEqual(movement.read_issue_states("owner/p00", [12, 3, 9, 7], call=call), {3: True, 7: False})
        (argv,) = calls
        self.assertEqual(argv[argv.index("-f") + 1], "query=" + QUERY)
        self.assertIn("owner=owner", argv)
        self.assertIn("name=p00", argv)


if __name__ == "__main__":
    unittest.main()
