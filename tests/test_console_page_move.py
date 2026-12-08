"""The desk page's sprint line offering a move to another account."""

import json
import unittest

from agent_tools.console import capacity

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_page import (
    GOAL_HEADERS, SPRINT, frame, full, has_class, life_entry, life_frame, nodes, render, sprint_lines, START,
    with_sprints)

TIER = "fast"


class PageMoveTest(unittest.TestCase):
    def test_a_sprint_line_offering_a_move_posts_it_and_says_a_failure(self) -> None:
        sprint = {**SPRINT, "state": "quota", "state_text": "its account has no allowance left until",
                  "now_text": capacity.CALLED_OFF_TEXT, "manager_state": "started",
                  "manager_text": None, "retry": False, "move": True}
        (snap,) = render([
            START, {"frame": with_sprints([sprint])},
            {"respond": {"status": 409, "text": "no other account has room\n"}},
            {"click": "move"}, {"frame": with_sprints([sprint])}, {"snapshot": True},
        ])
        (line,) = sprint_lines(snap)
        self.assertIn(capacity.CALLED_OFF_TEXT, full(line))
        buttons = [n for n in nodes(line) if n["tag"] == "button"]
        (move,) = [n for n in buttons if has_class(n, "move")]
        self.assertEqual(full(move), "Move to another account")
        self.assertEqual([n for n in buttons if has_class(n, "retry")], [])
        (post,) = [p for p in snap["posts"] if p["url"] == "/api/retry-manager"]
        self.assertEqual(post["headers"], GOAL_HEADERS)
        self.assertEqual(json.loads(post["body"]), {"project_id": "owner/p00", "sprint_id": "a" * 16})
        self.assertIn("Could not move: no other account has room", full(line))
        (quiet,) = render([START, {"frame": with_sprints([{**sprint, "move": False}])}, {"snapshot": True}])
        (line,) = sprint_lines(quiet)
        self.assertEqual([n for n in nodes(line) if n["tag"] == "button" and has_class(n, "move")], [])

    def account_out(self, action: str, **extra: object) -> dict:
        """An account-out card as the view builds it (issue 2400), its parts given by the step it names."""
        steps = {"move": "Press Move to another account", "signout": "Sign out work"}
        return {"type": "inbox_item", "reason": "account_out", "key": "account-out/" + "a" * 16,
                "project_id": "owner/p00", "sprint_id": "a" * 16, "title": "make the importer resumable",
                "headline": "make the importer resumable waits for its account to reset", "action": action,
                "profile": "work", "until": "2026-11-13T09:30:00+00:00",
                "card_parts": [{"part": "what", "label": "What: ", "text": "its manager waits for its account"},
                               {"part": "why", "label": "Why: ", "text": "Optional: you can leave it"},
                               {"part": "steps", "label": "Your steps: ", "text": steps[action]},
                               {"part": "after", "label": "After: ", "text": "the sprint resumes by itself at the reset"}],
                "steps_missing": False, "answered": False, "waiting_since": "2026-11-10T08:00:00+00:00", **extra}

    def test_the_account_out_card_shows_its_step_and_the_resume_and_its_button_posts_it(self) -> None:
        (snap,) = render([
            START, {"frame": frame([self.account_out("signout")])},
            {"respond": {"status": 409, "text": "this sprint's manager is not waiting for you\n"}},
            {"click": "account-out-step"}, {"snapshot": True},
        ])
        (card,) = [n for n in nodes(snap["inbox"]) if has_class(n, "account-out")]
        self.assertEqual((card["tag"], has_class(card, "card")), ("article", True))
        shown = full(card)
        for expected in ("waits for its account to reset", "its manager waits for its account", "Optional: you can leave it",
                         "Sign out work", "the sprint resumes by itself at the reset", "Fri 09:30"):
            self.assertIn(expected, shown)
        self.assertEqual([full(n) for n in nodes(card) if n["tag"] == "button"], ["Sign out"])
        (post,) = snap["posts"]
        self.assertEqual((post["url"], post["method"], post["headers"]), ("/api/account-signout", "POST", GOAL_HEADERS))
        self.assertEqual(json.loads(post["body"]), {"profile": "work", "sprint_id": "a" * 16})
        self.assertEqual([full(n) for n in nodes(card) if has_class(n, "fail")],
                         ["Could not sign out: this sprint's manager is not waiting for you"])
        (stale,) = render([START, {"frame": frame([{**self.account_out("signout"), "action": "continue"}])},
                           {"snapshot": True}])
        (card,) = [n for n in nodes(stale["inbox"]) if has_class(n, "account-out")]
        self.assertEqual([n for n in nodes(card) if n["tag"] == "button"], [])

    def test_the_account_out_card_posts_the_move_and_the_sign_out_to_their_endpoints(self) -> None:
        for action, label, url, body in (
                ("move", "Move to another account", "/api/retry-manager", {"project_id": "owner/p00", "sprint_id": "a" * 16}),
                ("signout", "Sign out", "/api/account-signout", {"profile": "work", "sprint_id": "a" * 16})):
            with self.subTest(action=action):
                (snap,) = render([START, {"frame": frame([self.account_out(action)])},
                                  {"click": "account-out-step"}, {"snapshot": True}])
                (card,) = [n for n in nodes(snap["inbox"]) if has_class(n, "account-out")]
                self.assertEqual([full(n) for n in nodes(card) if n["tag"] == "button"], [label])
                (post,) = snap["posts"]
                self.assertEqual((post["url"], post["headers"]), (url, GOAL_HEADERS))
                self.assertEqual(json.loads(post["body"]), body)

    def test_a_waiting_message_line_shows_the_manager_return_followed_by_its_time(self) -> None:
        waiting = life_entry(3, "waiting", "waiting for the manager's return", state_until="2026-11-13T09:30:00+00:00")
        (snap,) = render([START, {"frame": life_frame([waiting])}, {"snapshot": True}])
        (line,) = sprint_lines(snap)
        (state,) = [n for n in nodes(line) if has_class(n, "message-state")]
        self.assertEqual(full(state), "waiting for the manager's return")
        (until,) = [n for n in nodes(line) if has_class(n, "message-until")]
        self.assertEqual(full(until), "Fri 09:30")


if __name__ == "__main__":
    unittest.main()
