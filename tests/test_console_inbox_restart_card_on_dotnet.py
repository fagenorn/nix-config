"""The card of a reactive oMLX restart deferred for a day reaches the console inbox as one decision item (#2280).

The card's own issue calls are answered by `FakeForge`; its decision marker is posted by a `forge-claim owner-action
post` child (#2204) against a fake `gh` on the child's PATH (`ForgeWorld`) that keeps the issue's comments and
labels. The inbox reads the same state through its GraphQL search. Run: just agent-workflow-tests
"""
import json
import os
import re
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.claims import forge_markers as fm
from agent_tools.claims import forge_owner_action
from agent_tools.console import inbox
from agent_tools.hosts import omlx_restart_card
from agent_tools.system import forge_api, siblings

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .forge_world import ForgeWorld
from .test_console_inbox import PROJECT, SLUG, comment_node, held_issue, page

TIER = "fast"

CARD = ("eleven-m5: the reactive oMLX restart has been deferred since 2026-12-04T12:02:00-08:00 (24.0 hours). "
        "Reasons: 1 active, 0 waiting requests x1441. Last figures: unowned 98.0 GiB, available 40.0 GiB")
FIRST_COMMENT = 6803141410


class FakeForge:
    """One repository's issues behind the `gh` calls the card makes in process, recording every argv; the comments of
    its issues live in the `ForgeWorld` the child's `gh` serves."""

    def __init__(self):
        self.issues = {}
        self.argvs = []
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
            self.issues[self.next_number] = {"body": fields["body"], "open": True}
            return {"number": self.next_number}
        raise AssertionError(f"unexpected gh call {argv}")


class RestartCardWorld:
    """The card's forge: `FakeForge` in process and, for the child, a `ForgeWorld` keeping the comments and labels of
    the one issue the card files."""

    def __init__(self, case):
        self.forge = FakeForge()
        self.world = ForgeWorld(case)
        self.world.comment_store(SLUG, self.forge.next_number + 1, labels=[], next_id=FIRST_COMMENT)
        self.world.respond_json("gh", ["api", "-X", "POST", f"repos/{SLUG}/labels", "-f", "name=owner-action",
                                       "-f", "color=D93F0B"], {})
        patch = mock.patch.dict(os.environ, {"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "python")})
        patch.start()
        case.addCleanup(patch.stop)

    def graphql(self, argv):
        search = next(a for a in argv if a.startswith("search="))
        labels = self.world.issue()["labels"]
        if "label:owner-action" not in search or "owner-action" not in labels:
            return page([])
        return page([held_issue(n, i["body"], [comment_node(c["id"], c["body"]) for c in self.world.stored()],
                                labels=sorted(labels))
                     for n, i in sorted(self.forge.issues.items()) if i["open"]])

    def live_markers(self):
        markers = [m for m in (fm.parse(c) for c in self.world.stored()) if m]
        return [m for m in markers if m.kind == "owner-action" and fm.is_live(m, markers)]


class RestartCardInboxTest(unittest.TestCase):
    def test_a_day_of_deferrals_shows_one_inbox_item(self):
        forge = RestartCardWorld(self)
        with mock.patch.object(forge_api, "run_gh", forge.forge.run_gh), \
                mock.patch.object(forge_owner_action, "run", side_effect=AssertionError("posted in process")):
            self.assertTrue(omlx_restart_card.raise_card(SLUG, CARD))
            self.assertTrue(omlx_restart_card.raise_card(SLUG, CARD))
            items = inbox.read_items(PROJECT, SLUG, call=forge.graphql)
        (number,) = forge.forge.issues
        self.assertTrue(any(line == omlx_restart_card.MARKER
                            for line in forge.forge.issues[number]["body"].splitlines()))
        (live,) = forge.live_markers()
        self.assertEqual(live.fields["reason"], "decision")
        (item,) = items
        self.assertEqual((item["issue"], item["reason"], item["comment_id"]), (number, "decision", live.comment_id))
        (question,) = item["questions"]
        self.assertIn("deferred since 2026-12-04T12:02:00-08:00", question["question"])
        self.assertIn("1 active, 0 waiting requests x1441", question["question"])
        self.assertEqual(len(question["options"]), 2)
        posts = [c for c in forge.world.argvs("gh")
                 if c[:4] == ["api", "-X", "POST", f"repos/{SLUG}/issues/{number}/comments"]]
        self.assertEqual(len(posts), 1)  # the retry's child adopted the live prompt: no second marker was posted

    def test_a_child_that_cannot_run_or_fails_keeps_the_card(self):
        unset = siblings.DotnetToolUnset("unset")
        for name, fault in (("no .NET tool", mock.patch.object(siblings, "platform_argv", side_effect=unset)),
                            ("a failing child", mock.patch.object(siblings, "platform_argv", return_value=["false"]))):
            with self.subTest(name), mock.patch.object(forge_api, "run_gh", FakeForge().run_gh), \
                    fault, mock.patch("sys.stderr") as stderr:
                self.assertFalse(omlx_restart_card.raise_card(SLUG, CARD))
                lines = "".join(call.args[0] for call in stderr.write.call_args_list).splitlines()
                self.assertEqual(len(lines), 1, lines)
                self.assertTrue(lines[0].startswith("omlx-restart-card: the card was not raised"))


if __name__ == "__main__":
    unittest.main()
