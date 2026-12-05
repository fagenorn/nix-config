"""The card of a reactive oMLX restart deferred for a day reaches the console inbox as one decision item (#2280).

A fake `gh` that keeps one repository's issues and comments answers the card's REST calls; the inbox reads
the same state through its GraphQL search. Run: just agent-workflow-tests
"""
import json
import re
import unittest
from unittest import mock

from agent_tools.claims import forge_markers as fm
from agent_tools.console import inbox
from agent_tools.hosts import omlx_restart_card
from agent_tools.system import forge_api

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_inbox import PROJECT, SLUG, comment_node, held_issue, page

TIER = "fast"

CARD = ("eleven-m5: the reactive oMLX restart has been deferred since 2026-12-04T12:02:00-08:00 (24.0 hours). "
        "Reasons: 1 active, 0 waiting requests x1441. Last figures: unowned 98.0 GiB, available 40.0 GiB")
FIRST_COMMENT = 6803141410


class FakeForge:
    """One repository's issues and comments behind the `gh` calls the card makes, recording every argv."""

    def __init__(self):
        self.issues = {}
        self.argvs = []
        self.next_id = FIRST_COMMENT
        self.next_number = 100

    def run_gh(self, argv, allow=(), cancelled=None, cli="gh"):
        self.argvs.append(list(argv))
        out = self.answer(list(argv))
        return 0, json.dumps(out)

    def answer(self, argv):
        repo = f"repos/{SLUG}"
        if argv == ["api", "user"]:
            return {"login": "octo"}
        if argv == ["api", repo]:
            return {"owner": {"login": "octo", "type": "User"}}
        if argv == ["api", "--paginate", "--slurp", f"{repo}/issues?state=open&per_page=100"]:
            return [[{"number": n, "body": i["body"], "user": {"login": "octo"}, "author_association": "OWNER"}
                     for n, i in sorted(self.issues.items()) if i["open"]]]
        if argv[:3] == ["api", "-X", "POST"] and argv[3] == f"{repo}/issues":
            fields = dict(a.split("=", 1) for a in argv[4:] if a != "-f")
            self.next_number += 1
            self.issues[self.next_number] = {"body": fields["body"], "open": True, "comments": [], "labels": set()}
            return {"number": self.next_number}
        found = re.fullmatch(rf"{repo}/issues/(\d+)/(comments|labels)", argv[-1].split("?")[0]) or \
            re.fullmatch(rf"{repo}/issues/(\d+)/(comments|labels)", argv[3] if len(argv) > 3 else "")
        if found and found[2] == "comments":
            issue = self.issues[int(found[1])]
            if argv[:3] == ["api", "-X", "POST"]:
                self.next_id += 10
                issue["comments"].append({"id": self.next_id, "body": argv[5].split("=", 1)[1],
                                          "updated_at": "2026-12-05T09:00:00Z", "author_association": "OWNER",
                                          "user": {"login": "octo"}})
                return issue["comments"][-1]
            return [issue["comments"]]
        if found and found[2] == "labels":
            self.issues[int(found[1])]["labels"].add(argv[5].split("=", 1)[1])
            return []
        if argv[:4] == ["api", "-X", "POST", f"{repo}/labels"]:
            return {}
        raise AssertionError(f"unexpected gh call {argv}")

    def graphql(self, argv):
        search = next(a for a in argv if a.startswith("search="))
        if "label:owner-action" not in search:
            return page([])
        return page([
            held_issue(n, i["body"], [comment_node(c["id"], c["body"]) for c in i["comments"]],
                       labels=sorted(i["labels"]))
            for n, i in sorted(self.issues.items()) if i["open"] and "owner-action" in i["labels"]])

    def live_markers(self, number):
        markers = [m for m in (fm.parse(c) for c in self.issues[number]["comments"]) if m]
        return [m for m in markers if m.kind == "owner-action" and fm.is_live(m, markers)]


class RestartCardInboxTest(unittest.TestCase):
    def test_a_day_of_deferrals_shows_one_inbox_item(self):
        forge = FakeForge()
        with mock.patch.object(forge_api, "run_gh", forge.run_gh):
            self.assertTrue(omlx_restart_card.raise_card(SLUG, CARD))
            self.assertTrue(omlx_restart_card.raise_card(SLUG, CARD))
            items = inbox.read_items(PROJECT, SLUG, call=forge.graphql)
        (number,) = forge.issues
        self.assertTrue(any(line == omlx_restart_card.MARKER for line in forge.issues[number]["body"].splitlines()))
        (live,) = forge.live_markers(number)
        self.assertEqual(live.fields["reason"], "decision")
        (item,) = items
        self.assertEqual((item["issue"], item["reason"], item["comment_id"]), (number, "decision", live.comment_id))
        (question,) = item["questions"]
        self.assertIn("deferred since 2026-12-04T12:02:00-08:00", question["question"])
        self.assertIn("1 active, 0 waiting requests x1441", question["question"])
        self.assertEqual(len(question["options"]), 2)


if __name__ == "__main__":
    unittest.main()
