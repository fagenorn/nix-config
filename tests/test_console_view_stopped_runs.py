"""A run stopped for the owner's decision shows on its project's run line and raises no card (#2303, ADR-console-111)."""

import unittest

from agent_tools.console import clock_due, engine_runs, view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_engine_runs import LAST_AT, LAST_MS, bare_state

TIER = "fast"

PROJECTS = [view.ProjectState("acme/app", "/srv/app", 1, "2026-11-21T10:00:00Z", 0)]


class StoppedRunViewTest(unittest.TestCase):
    def test_a_run_stopped_for_the_owners_decision_raises_no_card_and_counts_nothing(self):
        state = bare_state(project="acme/app", issue=41, stage="landing", last_event=LAST_AT,
                           stop={"name": "claim-lost", "need": "owner-decision"})
        derived = view.derive_view(states=PROJECTS, now_ms=LAST_MS, engine_runs=[state])
        self.assertEqual([item for item in derived["inbox"]["open"] if item["reason"] == "stopped_run"], [])
        statement = derived["statement"]
        self.assertEqual((statement["inbox_items"], statement["headline"]), (0, "You're done for now"))
        (run_line,) = derived["entries"][0]["engine_runs"]
        self.assertEqual(run_line["text"], "its manager is working on it")

    def test_a_stopped_run_shows_on_its_projects_line_unless_its_issue_is_closed(self):
        state = bare_state(project="acme/app", issue=41, stage="landing", last_event=LAST_AT,
                           stop={"name": "claim-lost", "need": "owner-decision"})
        for name, closed, shown in (("closed", {"acme/app": {41}}, False), ("open", {"acme/app": set()}, True),
                                    ("unknown", {}, True)):
            with self.subTest(name):
                derived = view.derive_view(states=PROJECTS, now_ms=LAST_MS, engine_runs=[state],
                                           closed_issues=closed)
                entry = derived["entries"][0]
                self.assertEqual(len(entry["engine_runs"]), 1 if shown else 0)
                self.assertEqual(entry["quiet"], not shown)
                self.assertEqual(derived["statement"]["inbox_items"], 0)

    def test_a_run_that_stopped_before_its_first_step_shows_on_its_projects_line_unless_its_issue_is_closed(self):
        state = bare_state(project="acme/app", issue=41, stage=None, last_event=LAST_AT,
                           stop={"name": "claim-lost", "need": "owner-decision"})
        for name, closed, shown in (("closed", {"acme/app": {41}}, False), ("open", {"acme/app": set()}, True),
                                    ("unknown", {}, True)):
            with self.subTest(name):
                entry = view.derive_view(states=PROJECTS, now_ms=LAST_MS, engine_runs=[state],
                                         closed_issues=closed)["entries"][0]
                self.assertEqual([run["text"] for run in entry["engine_runs"]],
                                 ["its manager is working on it"] if shown else [])

    def test_a_run_stopped_with_its_manager_past_a_day_says_since_when(self):
        state = bare_state(project="acme/app", issue=41, stage="landing", last_event=LAST_AT,
                           stop={"name": "claim-lost", "need": "owner-decision"})
        for name, age, text, since in (
                ("past", engine_runs.STOPPED_SINCE_MS + 1, "stopped, with its manager, since", LAST_AT),
                ("under", engine_runs.STOPPED_SINCE_MS - 1, "its manager is working on it", None)):
            with self.subTest(name):
                derived = view.derive_view(states=PROJECTS, now_ms=LAST_MS + age, engine_runs=[state])
                (run_line,) = derived["entries"][0]["engine_runs"]
                self.assertEqual((run_line["text"], run_line["since"], run_line["who"]), (text, since, "manager"))
                self.assertEqual(derived["statement"]["inbox_items"], 0)

    def test_the_view_names_the_instant_a_run_stopped_with_its_manager_starts_saying_since_when(self):
        state = bare_state(project="acme/app", issue=41, stage="landing", last_event=LAST_AT,
                           stop={"name": "claim-lost", "need": "owner-decision"})
        flip = LAST_MS + engine_runs.STOPPED_SINCE_MS + 1  # the comparison is `>`: the first millisecond past the day
        for now_ms in (LAST_MS + 1, LAST_MS + engine_runs.STOPPED_SINCE_MS):
            with self.subTest(now_ms), clock_due.collecting() as found:
                (run_line,) = view.derive_view(states=PROJECTS, now_ms=now_ms, engine_runs=[state])["entries"][0]["engine_runs"]
                self.assertEqual((run_line["since"], found.at_ms), (None, flip))
        with clock_due.collecting() as found:
            (run_line,) = view.derive_view(states=PROJECTS, now_ms=flip, engine_runs=[state])["entries"][0]["engine_runs"]
        self.assertEqual((run_line["since"], found.at_ms), (LAST_AT, None))


def run_lines(*states):
    derived = view.derive_view(states=PROJECTS, now_ms=LAST_MS, engine_runs=list(states))
    return derived, [(run["issue"], run["reading"]) for run in derived["entries"][0]["engine_runs"]]


def merged_waiting(issue, stop="hold"):
    """A run past its landing (its stage is closing out) stopped on the reading its merged change waits for."""
    return bare_state(run=f"{issue}-20261121T160000Z-ab12", project="acme/app", issue=issue, stage="closing out",
                      last_event=LAST_AT, stop={"name": stop, "need": "owner-decision"})


def gone(issue):
    """A run whose engine is gone, stopped while being built."""
    return bare_state(run=f"{issue}-20261121T160000Z-ab12", project="acme/app", issue=issue, stage="building",
                      last_event=LAST_AT, stop={"name": "direct-review", "need": "owner-decision"})


def live(issue):
    return bare_state(run=f"{issue}-20261121T160000Z-ab12", project="acme/app", issue=issue, stage="building",
                      last_event=LAST_AT, engine_alive=True)


class MergedWaitingTest(unittest.TestCase):
    def test_a_merged_change_waiting_for_a_dated_reading_is_not_listed_as_stopped(self):
        waiting = [merged_waiting(issue, "hold") for issue in (11, 12)]
        derived, lines = run_lines(*waiting, live(1099), gone(7))
        self.assertEqual(lines, [(7, "stopped"), (1099, "moving")])
        self.assertEqual(derived["statement"]["inbox_items"], 0)

    def test_a_merged_change_stopped_on_anything_but_the_hold_still_reads_stopped(self):
        # `close-out` is a dirty worktree or an issue close that failed; `code-unmet` and `close-main-red` are the code's or main's own.
        stops = ("close-out", "close-main-red", "code-unmet", "claim-lost")
        held = merged_waiting(11 + len(stops), "hold")  # the one stop beside them that is a wait: it is not listed
        _, lines = run_lines(*[merged_waiting(11 + n, stop) for n, stop in enumerate(stops)], held)
        self.assertEqual(lines, [(11 + n, "stopped") for n in range(len(stops))])


class MovedAccountsTest(unittest.TestCase):
    def test_a_claim_lost_while_the_issues_engine_lives_or_a_newer_run_moves_is_not_listed_as_stopped(self):
        def lost(issue, run, **members):
            return bare_state(run=run, project="acme/app", issue=issue, stage="building", last_event=LAST_AT,
                              stop={"name": "claim-lost", "need": "owner-decision"}, **members)

        older = lost(21, "21-20261121T150000Z-ab12")
        newer = bare_state(run="21-20261121T160000Z-cd34", project="acme/app", issue=21, stage="landing",
                           last_event=LAST_AT, engine_alive=True)
        engine_lives = lost(22, "22-20261121T160000Z-ab12", engine_alive=True)  # its engine took the claim up again
        waiting = bare_state(run="23-20261121T160000Z-cd34", project="acme/app", issue=23, stage="landing",
                             last_event=LAST_AT, engine_alive=True,
                             wait={"wait": "usage-limit", "since": LAST_AT, "until": None})
        moved = lost(23, "23-20261121T150000Z-ab12")
        _, lines = run_lines(older, newer, engine_lives, moved, waiting)
        self.assertEqual(lines, [(21, "moving"), (23, "waiting")])

    def test_a_claim_lost_with_no_live_engine_and_no_newer_moving_run_still_reads_stopped(self):
        lost = bare_state(run="31-20261121T160000Z-ab12", project="acme/app", issue=31, stage="building",
                          last_event=LAST_AT, stop={"name": "claim-lost", "need": "owner-decision"})
        later_stopped = bare_state(run="31-20261121T170000Z-cd34", project="acme/app", issue=31, stage="building",
                                   last_event=LAST_AT, stop={"name": "direct-review", "need": "owner-decision"})
        other_issue = live(32)
        engine_lives = bare_state(run="33-20261121T160000Z-ab12", project="acme/app", issue=33, stage="building",
                                  last_event=LAST_AT, engine_alive=True,
                                  stop={"name": "claim-lost", "need": "owner-decision"})  # the one claim lost that is a wait: not listed
        _, lines = run_lines(lost, later_stopped, other_issue, engine_lives)
        self.assertEqual(lines, [(31, "stopped"), (31, "stopped"), (32, "moving")])


if __name__ == "__main__":
    unittest.main()
