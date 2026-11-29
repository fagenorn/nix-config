"""A card blocked by an open issue is not ready: it adds nothing to the heading and is listed in `inbox.coming_up`."""
import dataclasses
import unittest

from agent_tools.console.view import InboxRecord, derive_view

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
                         {"text": "Not ready yet; the .NET sprint will tell you.", "issues": [BLOCKER]})
        alone = self.view(blocked_item("later", 22, [BLOCKER]))
        self.assertEqual(alone["statement"]["headline"], "You're done for now")
        self.assertEqual(alone["statement"]["inbox_items"], 0)
        self.assertEqual(alone["inbox"]["open"], [])

    def test_a_blocker_no_sprint_names_reads_as_coming_first(self):
        view = self.view(blocked_item("later", 22, [55, 41]), sprints={})
        self.assertEqual(view["inbox"]["coming_up"][0]["not_ready"],
                         {"text": "Not ready yet; #41 comes first.", "issues": [41, 55]})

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


if __name__ == "__main__":
    unittest.main()
