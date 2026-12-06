"""Both stale reasons address no owner, on the tracker and in the console (#2276).

A silent host's check and a stale claim post no owner-action marker any more; one posted before
(a legacy `verify-stale-check` or `stale-claim` prompt) reaches no console view. Each case runs the
tool against ForgeWorld, then reads what the forge holds through the console's own reader and view.
Run: just agent-workflow-tests
"""
import unittest

from agent_tools.claims import forge_markers as fm
from agent_tools.console.view import InboxRecord, derive_view

from .test_console_inbox import PROJECT, comment_node, decision_body, held_issue, page, read
from .test_console_view import state
from .test_forge_claim import (OA_ADD, OLD, OTHER, STALE_ONLY, Base, claim_body, comment, common, oa_body, run)
from .test_verify_pending import ISSUE, SLUG, block, bkey, hold, line, ok_check, stored_comment
from .test_verify_pending_owner import OwnerBase

TIER = "integration"  # its cases run PassBase passes and the claim tool against ForgeWorld

SEEN_AT = "2026-11-12T10:00:00+00:00"


def read_stored(stored, extra=(), labels=("needs-verification",)):
    """The console inbox items the issue's stored comments, and `extra` comments, read as."""
    nodes = [{**comment_node(c["id"], c["body"]), "createdAt": c["created_at"]} for c in [*stored, *extra]]
    node = held_issue(ISSUE, "", nodes, labels=labels)
    return read(page([{**node, "repository": {"defaultBranchRef": {"name": "main"}}}]))


def view_of(items):
    """The console view `derive_view` makes of items the reader found, each as a record seen at SEEN_AT."""
    records = {(PROJECT, i["key"]): InboxRecord(i, SEEN_AT, SEEN_AT) for i in items}
    return derive_view([state(PROJECT, 1)], records)


def shown_in(view):
    """Every dict of the view's inbox, whatever its depth."""
    found, pending = [], [view["inbox"]]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            found.append(node)
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)
    return found


def reasons_in(view):
    return {d["reason"] for d in shown_in(view) if "reason" in d}


def keys_in(view):
    return {d["key"] for d in shown_in(view) if "key" in d}


class StaleCheckReasonTest(OwnerBase):
    OLD = "2026-10-20T10:00:00Z"  # server now is 2026-11-06T10:00:00Z
    HEADLESS = dict(host="eleven-m5")

    def test_a_silent_hosts_check_posts_no_owner_prompt(self):
        offline = ok_check(**self.HEADLESS)
        self.world.comment_store(SLUG, ISSUE, [stored_comment(10, hold(block(offline)), at=self.OLD)],
                                 labels=["needs-verification"])
        self.assertEqual(self.run_pass("mbp"), [line(0, "AC1", "pending", "not_this_host")])
        self.assertEqual(self.prompts("verify-stale-check"), [])
        self.assertEqual(len(self.prompts("verify-failure")), 1)  # the 2290 failure card: the positive control
        legacy = fm.render("owner-action", {"reason": "verify-stale-check", "block": bkey(offline), "check": "0",
                                            "host": "eleven-m5", "cause": "silent", "last": "never"},
                           "AC1 waits on eleven-m5, which last reported never.", "- [ ] Accept without eleven-m5")
        stored = self.world.stored()
        extra = [stored_comment(max(c["id"] for c in stored) + 1, legacy)]
        items = read_stored(stored, extra)
        self.assertIn("verify-stale-check", {i["reason"] for i in items})  # the reader still reads the old prompt
        view = view_of(items)
        failure, = [i for i in items if i["reason"] == "verify-failure"]
        self.assertIn(failure["key"], keys_in(view))
        self.assertNotIn("verify-stale-check", reasons_in(view))
        self.assertNotIn("stale-check", {d.get("kind") for d in shown_in(view)})


class StaleClaimReasonTest(Base):
    def test_a_stale_claim_posts_no_owner_prompt(self):
        for label, updated, verdict, released in (("48 hours", STALE_ONLY, "stale", []),
                                                  ("five days", OLD, "free", [5])):
            with self.subTest(label):
                self.fresh_world()
                self.store(comment(5, claim_body(OTHER), updated), next_id=30)
                code, out = run(*common("status"))
                self.assertEqual((code, out["verdict"], out["released_abandoned"]), (0, verdict, released))
                self.assertNotIn(OA_ADD, self.mutations())
                self.assertEqual([m for m in self.world.stored()
                                  if "reason=stale-claim" in m["body"].split("\n", 1)[0]], [])
        legacy = comment(90, oa_body(5, OTHER))
        decision = comment(91, decision_body())
        items = read_stored(self.world.stored(), [legacy, decision], labels=("owner-action",))
        self.assertEqual([i["reason"] for i in items], ["decision"])  # the reader raises no item for a stale claim
        view = view_of(items)
        self.assertEqual([i["key"] for i in view["inbox"]["open"]], [items[0]["key"]])
        self.assertNotIn("stale-claim", reasons_in(view))
        self.assertEqual(view["statement"]["inbox_items"], 1)


if __name__ == "__main__":
    unittest.main()
