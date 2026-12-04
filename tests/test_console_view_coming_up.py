"""A card blocked by an open issue is not ready: it adds nothing to the heading and is listed in `inbox.coming_up`."""
import dataclasses
import unittest

from agent_tools.console.event_log import Event
from agent_tools.console.view import INBOX_CHANGED, INBOX_SEEN, InboxRecord, derive_view, inbox_changes, inbox_records

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_view import A, MIN, PARTS, R, item, reported, started, state

TIER = "fast"
BLOCKER = 40


def blocked_item(key, issue, blockers, **fields):
    return InboxRecord({**item("p00", key), "issue": issue, "blocked_by": list(blockers), **fields}, "t2", "u2")


def dotnet(issues=((BLOCKER, "building"),)):
    sprint = reported(started(A), R, issues=issues)
    return dataclasses.replace(sprint, brief=dataclasses.replace(sprint.brief, parts={**PARTS, "title": ".NET"}))


READY = InboxRecord({**item("p00", "ready"), "issue": 21, "blocked_by": []}, "t1", "u1")


class ComingUpViewTest(unittest.TestCase):
    def view(self, *records, sprints=None):
        return derive_view([state("p00", 1)], {("p00", r.item["key"]): r for r in records},
                           sprints={A: dotnet()} if sprints is None else sprints, now_ms=R + MIN)

    def test_a_card_waiting_on_another_sprint_adds_nothing_to_the_heading(self):
        view = self.view(READY, blocked_item("later", 22, [BLOCKER]))
        self.assertEqual(view["statement"]["inbox_items"], 1)
        self.assertEqual(view["statement"]["headline"], "1 thing needs you")
        self.assertEqual([e["key"] for e in view["inbox"]["open"]], ["ready"])
        self.assertEqual([e["key"] for e in view["inbox"]["coming_up"]], ["later"])
        self.assertEqual(view["inbox"]["coming_up"][0]["not_ready"],
                         {"text": "Not ready yet; the .NET sprint will tell you.", "issues": [BLOCKER],
                          "elsewhere": []})
        alone = self.view(blocked_item("later", 22, [BLOCKER]))
        self.assertEqual(alone["statement"]["headline"], "You're done for now")
        self.assertEqual(alone["statement"]["inbox_items"], 0)
        self.assertEqual(alone["inbox"]["open"], [])

    def test_a_blocker_no_sprint_names_reads_as_coming_first(self):
        view = self.view(blocked_item("later", 22, [55, 41]), sprints={})
        self.assertEqual(view["inbox"]["coming_up"][0]["not_ready"],
                         {"text": "Not ready yet; #41 comes first.", "issues": [41, 55], "elsewhere": []})

    def test_a_card_blocked_only_by_another_repositorys_issue_is_coming_up_and_names_it(self):
        text = "Not ready yet; other/repo#7 comes first."
        sprint = dotnet(((7, "building"),))
        view = self.view(READY, blocked_item("later", 22, [], blocked_elsewhere=["other/repo#7"]),
                         sprints={A: sprint})
        self.assertEqual(view["statement"]["inbox_items"], 1)
        self.assertEqual([e["key"] for e in view["inbox"]["open"]], ["ready"])
        (entry,) = view["inbox"]["coming_up"]
        self.assertEqual(entry["not_ready"], {"text": text, "issues": [], "elsewhere": ["other/repo#7"]})
        both = self.view(blocked_item("later", 22, [55, 41], blocked_elsewhere=["other/repo#7"]), sprints={})
        self.assertEqual(both["inbox"]["coming_up"][0]["not_ready"],
                         {"text": "Not ready yet; #41 comes first.", "issues": [41, 55],
                          "elsewhere": ["other/repo#7"]})

    def test_a_card_without_blockers_or_with_the_member_missing_stays_a_card(self):
        bare = InboxRecord({**item("p00", "bare"), "issue": 23}, "t3", "u3")
        view = self.view(READY, bare, blocked_item("none", 24, []))
        self.assertEqual(view["statement"]["inbox_items"], 3)
        self.assertEqual(view["inbox"]["coming_up"], [])

    def test_coming_up_keeps_the_order_of_the_open_items(self):
        view = self.view(blocked_item("b", 22, [BLOCKER]), blocked_item("a", 23, [BLOCKER]))
        self.assertEqual([e["key"] for e in view["inbox"]["coming_up"]], ["a", "b"])

    def test_a_not_ready_card_is_no_row_that_waits_on_the_owner(self):
        view = self.view(blocked_item("named", BLOCKER, [BLOCKER + 1]))
        sprint = view["entries"][0]["sprints"][0]
        self.assertEqual(sprint["waiting"], 0)
        self.assertNotEqual(sprint["ball"], "owner")

    def test_a_not_ready_card_that_also_waits_is_still_listed_and_keeps_its_wait_in_the_row(self):
        wait = {"reason": "not_before", "until": "2026-11-12T10:00:00+00:00", "what": "after 10:00"}
        view = self.view(READY, blocked_item("later", 22, [BLOCKER], wait=wait))
        self.assertEqual(view["statement"]["inbox_items"], 1)
        self.assertEqual([e["key"] for e in view["inbox"]["open"]], ["ready"])
        (entry,) = view["inbox"]["coming_up"]
        self.assertEqual(entry["key"], "later")
        self.assertEqual(entry["not_ready"],
                         {"text": "Not ready yet; the .NET sprint will tell you.", "issues": [BLOCKER],
                          "elsewhere": [],
                          "wait": {"key": "later", "issue": 22, "url": "https://example.test/later",
                                   "until": "2026-11-12T10:00:00+00:00", "text": "after 10:00"}})
        plain = self.view(blocked_item("later", 22, [BLOCKER]))
        self.assertNotIn("wait", plain["inbox"]["coming_up"][0]["not_ready"])

    def test_a_malformed_blocked_by_reads_as_ready(self):
        for malformed in ([BLOCKER, None], [BLOCKER, "41"], [True], "40", {"40": 1}):
            with self.subTest(malformed=malformed):
                view = self.view(blocked_item("odd", 22, [], blocked_by=malformed))
                self.assertEqual(view["statement"]["inbox_items"], 1)
                self.assertEqual([e["key"] for e in view["inbox"]["open"]], ["odd"])
                self.assertEqual(view["inbox"]["coming_up"], [])

    def test_a_blocker_that_closes_drops_the_line(self):
        view = self.view(blocked_item("later", 22, []))
        self.assertEqual(view["inbox"]["coming_up"], [])
        self.assertEqual(view["statement"]["inbox_items"], 1)

    def test_a_refresh_that_clears_the_last_blocker_replaces_the_blocked_record_and_the_view_follows(self):
        blocked = {**item("p00", "later"), "issue": 22, "blocked_by": [BLOCKER]}
        records = inbox_records([Event(1, "t1", INBOX_SEEN, "p00", blocked)])
        self.assertEqual(self.view(*records.values())["statement"]["inbox_items"], 0)
        cleared = {**blocked, "blocked_by": []}
        ((kind, project, payload),) = inbox_changes(records, "p00", [cleared])
        self.assertEqual(kind, INBOX_CHANGED)
        records = inbox_records([Event(2, "t2", kind, project, payload)], records)
        view = self.view(*records.values())
        self.assertEqual(view["statement"]["inbox_items"], 1)
        self.assertEqual(view["statement"]["headline"], "1 thing needs you")
        self.assertEqual([e["key"] for e in view["inbox"]["open"]], ["later"])
        self.assertEqual(view["inbox"]["coming_up"], [])


if __name__ == "__main__":
    unittest.main()
