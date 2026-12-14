"""A project's state on Home is derived from its sprints' turn readings, its runs, its tracker read and the console's faults,
never from a manager's sentence (issue 2801, ADR-console-144)."""

import copy
import dataclasses
import unittest

from agent_tools.console import engine_runs, home, turns
from agent_tools.console.view import ProjectState, ReadState, derive_view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_engine_runs import LAST_AT, LAST_MS, bare_state
from .test_console_view import (
    A, MIN, R, U, idle_session, open_item, out, reported, started, state, with_manager)
from .test_console_view_turns import BASE, LOGIN, NOW, REFUSED, DAY, asked_at

TIER = "fast"

READ = ReadState(True, "2026-11-12T10:19:00.000000+00:00")
EARLY = R + 10 * MIN  # under ADR-console-042's fifteen minutes
OPEN_QUESTION = {("p00", "k1"): open_item("p00", "k1", 4)}


def home_of(sprint_state, now=NOW, tracker=READ, faults=(), **extra):
    """The one active project's Home entry over `sprint_state`, its manager's session idle."""
    shown = derive_view([state("p00", 1)], sprints={A: sprint_state}, now_ms=now, sessions=[idle_session],
                        health={} if tracker is None else {"p00": tracker}, console_faults=faults, **extra)
    (project,) = shown["home"]["projects"]["active"]
    return project


def sprint_row(turn, text, to=None):
    return {"turn": turn, "turn_text": text, "turn_to": to, "manager_profile": "work"}


def project_row(sprints, runs=(), read=None, root="/srv/app"):
    return {"project_id": "acme/app", "root": root, "quiet": False, "sprints": list(sprints), "engine_runs": list(runs),
            "tracker_read": {"ok": True, "read_at": "t", "began_at": None} if read is None else read}


class ProjectHealthTest(unittest.TestCase):
    def test_each_state_and_the_mixed_distribution_come_from_the_work_and_never_from_a_manager_sentence(self):
        listing = {"kind": "listing_unreadable", "account": "work", "root": "/srv/p00"}
        cases = (
            ("a sprint that moved under fifteen minutes ago", home_of(BASE, EARLY), "on_track", "On track"),
            ("a sprint quiet past fifteen minutes", home_of(BASE), "may_be_stuck", "1 may be stuck"),
            ("a quota wait", home_of(BASE, capacity=out()), "paused", "1 paused"),
            ("a quota move", home_of(BASE, capacity=out(), room={A}), "on_track", "On track"),
            ("a wait on its owner", home_of(BASE, records=OPEN_QUESTION), "waiting_for_you", "1 waiting for you"),
            ("a wait addressed to a colleague", home_of(asked_at(BASE, NOW - DAY)), "waiting_for_someone_else",
             "1 waiting for someone else"),
            ("a merge refusal", home_of(REFUSED), "waiting_for_someone_else", "1 waiting for someone else"),
            ("a failed tracker read", home_of(BASE, EARLY, tracker=ReadState(False, "r1")), "unable_to_confirm",
             "Unable to confirm"),
            ("no tracker read", home_of(BASE, EARLY, tracker=None), "unable_to_confirm", "Unable to confirm"),
            ("an unreadable listing on its manager's account", home_of(BASE, EARLY, faults=[listing]),
             "unable_to_confirm", "Unable to confirm"),
            ("an unreadable listing on a colleague's account of its manager's profile",
             home_of(BASE, EARLY, faults=[{**listing, "account": f"work ({LOGIN})"}]), "unable_to_confirm",
             "Unable to confirm"),
            ("an unreadable listing on another account", home_of(BASE, EARLY, faults=[{**listing, "account": "other"}]),
             "on_track", "On track"),
        )
        for label, got, expected, text in cases:
            with self.subTest(label):
                self.assertEqual((got["state"], got["text"]), (expected, text))
        self.assertIn("p00", home_of(BASE)["sentence"])
        self.assertEqual([home_of(BASE, EARLY)["sentence"], home_of(BASE, capacity=out())["sentence"]], [None, None])
        self.assertEqual(home_of(BASE, EARLY, tracker=None)["counts"], {})

        moving, owner, paused = (sprint_row("moving", "moving on its own"), sprint_row("owner", "waits on you"),
                                 sprint_row("paused", "paused"))
        ended = sprint_row(None, None)
        mixed = home.project_health(project_row([*[moving] * 4, owner, paused, ended]))
        self.assertEqual((mixed["state"], mixed["text"], mixed["counts"]), (
            "waiting_for_you", "4 on track · 1 waiting for you · 1 paused",
            {"on_track": 4, "waiting_for_you": 1, "paused": 1}))
        self.assertEqual(home.project_health(project_row([*[moving] * 3, ended]))["text"], "On track")
        everything = home.project_health(project_row([
            moving, sprint_row("moving", "moving to another account"), owner, sprint_row("owner", "waits on " + LOGIN, LOGIN),
            sprint_row("lead", "waits on the lead"), sprint_row("paused", "2 cards open"),
            sprint_row("paused", "paused until"), sprint_row("paused", "paused"), sprint_row("moving", "may be stuck")]))
        self.assertEqual(everything["text"], "2 on track · 1 waiting for you · 3 waiting for someone else · 2 paused · 1 may be stuck")
        self.assertEqual((everything["state"], everything["sentence"] is not None), ("may_be_stuck", True))

    def test_an_unreadable_listing_counts_on_the_account_the_manager_runs_under_now_not_the_one_it_started_under(self):
        """After an account move the manager's record names its first profile while its session is listed under the new one (`manager.live_profile`)."""
        moved = dataclasses.replace(idle_session, profile="other")
        for account, expected in (("work", "on_track"), ("other", "unable_to_confirm")):
            with self.subTest(account):
                shown = derive_view([state("p00", 1)], sprints={A: BASE}, now_ms=EARLY, sessions=[moved], health={"p00": READ},
                                    console_faults=[{"kind": "listing_unreadable", "account": account, "root": "/srv/p00"}])
                (got,) = shown["home"]["projects"]["active"]
                self.assertEqual(got["state"], expected)

    def test_a_run_stopped_with_its_manager_past_a_day_marks_the_sprint_that_builds_its_issue_and_a_younger_one_does_not(self):
        run = bare_state(project="p00", issue=41, stage="landing", last_event=LAST_AT,
                         stop={"name": "claim-lost", "need": "owner-decision"})
        for label, age, expected, text in (
                ("past a day", engine_runs.STOPPED_SINCE_MS + 1, "may_be_stuck", "1 may be stuck"),
                ("under a day", engine_runs.STOPPED_SINCE_MS - 1, "on_track", "On track")):
            with self.subTest(label):
                # The sprint moved a minute ago and builds the run's issue 41: only the run's age decides whether it is marked.
                building = reported(with_manager(started(A)), LAST_MS + age - MIN, issues=((41, "building"),))
                shown = derive_view([state("p00", 1)], sprints={A: building}, now_ms=LAST_MS + age, engine_runs=[run],
                                    sessions=[idle_session], health={"p00": READ})
                (got,) = shown["home"]["projects"]["active"]
                self.assertEqual((got["state"], got["text"], sum(got["counts"].values())), (expected, text, 1))
        # A run whose issue no running sprint builds adds nothing, however old.
        shown = derive_view([state("p00", 1)], now_ms=LAST_MS + engine_runs.STOPPED_SINCE_MS + 1, engine_runs=[run],
                            health={"p00": READ})
        (got,) = shown["home"]["projects"]["active"]
        self.assertEqual((got["state"], got["counts"]), ("on_track", {}))

    def test_a_project_of_six_sprints_with_many_runs_and_cards_counts_each_sprint_once_and_adds_up_to_six(self):
        def sprint(sid, turn, text, issue):
            return {**sprint_row(turn, text), "sprint_id": sid, "issues": [{"issue": issue}]}

        sprints = [*[sprint(f"s{n}", "moving", "moving on its own", 10 + n) for n in range(4)],
                   sprint("s4", "owner", "waits on you", 20), sprint("s5", "paused", "paused", 30)]
        # Eight runs read `since`: two on the issues of one moving sprint, six on the issues of no running sprint.
        runs = [{"issue": 10, "since": "2026-11-20T10:00:00Z"}, {"issue": 10, "since": "2026-11-20T11:00:00Z"},
                *[{"issue": 90 + n, "since": "2026-11-20T10:00:00Z"} for n in range(6)]]
        project = project_row(sprints, runs)
        cards = [{"key": f"k{n}", "project_id": "acme/app", "sprint_id": "s4", "to": None, "issue": 20} for n in range(3)]
        got = home.projects([project])["active"][0]
        self.assertEqual(got["counts"], {"on_track": 3, "waiting_for_you": 1, "paused": 1, "may_be_stuck": 1})
        self.assertEqual(sum(got["counts"].values()), len(sprints))
        self.assertEqual(got["text"], "3 on track · 1 waiting for you · 1 paused · 1 may be stuck")
        self.assertEqual(home.decision_order(cards, [project])["count"], 3)  # the cards count in For you, never in the row

    def test_every_reading_of_the_turns_table_has_a_home_state_and_every_turn_the_console_gives_reads_it(self):
        self.assertEqual(set(home.READING_STATE), set(turns.READINGS))
        self.assertLessEqual(set(home.READING_STATE.values()), set(home.STATES))
        quota_until = "2026-11-13T09:30:00+00:00"
        rules = (
            (turns.sprint_turn(turns.RULE_MOVED, "owner"), "moved"),
            (turns.sprint_turn(turns.RULE_CARD_WAIT, "owner", cards=2), "cards"),
            (turns.sprint_turn(turns.RULE_OWNER, "owner"), "owner"),
            (turns.sprint_turn(turns.RULE_OWNER, "owner", to=LOGIN), "colleague"),
            (turns.sprint_turn(turns.RULE_QUOTA, "owner", quota_until), "paused_until"),
            (turns.sprint_turn(turns.RULE_QUOTA, "owner"), "paused"),
            (turns.sprint_turn(turns.RULE_PAUSED, "owner"), "paused"),
            (turns.sprint_turn(turns.RULE_REFUSED, "owner"), "lead"),
            (turns.sprint_turn(turns.RULE_OTHER, "nobody"), "stuck"),
            (turns.sprint_turn(turns.RULE_OTHER, "owner"), "moving"),
        )
        for got, expected in rules:
            with self.subTest(expected):
                row = {"turn": got.turn, "turn_text": got.text, "turn_to": got.to}
                self.assertEqual(home.reading_of(row), expected)
                self.assertEqual(got.text, turns.READINGS[expected].text.format(login=got.to, cards=2, plural="s"))
        self.assertIsNone(home.reading_of({"turn": None, "turn_text": None}))

    def test_changing_every_manager_sentence_changes_no_state(self):
        shown = derive_view([state("p00", 1)], sprints={A: BASE}, now_ms=NOW, sessions=[idle_session], health={"p00": READ})
        (project,) = [e for e in shown["entries"] if e["type"] == "project"]
        before = home.project_health(project)
        changed = copy.deepcopy(project)
        for sprint in changed["sprints"]:
            sprint.update(status="Everything is on fire.", now_text="Blocked on the lead.", work_text="Nothing is moving.")
        self.assertEqual(home.project_health(changed), before)
        spoken = dataclasses.replace(BASE, report=dataclasses.replace(BASE.report, status="Done, nothing is left."))
        self.assertEqual(home_of(spoken)["state"], home_of(BASE)["state"])


class ProjectSectionsTest(unittest.TestCase):
    def test_six_sprints_in_four_states_are_each_read_once_and_add_up_to_the_rows_counts(self):
        def sprint(sid, turn, text, issue=None):
            return {**sprint_row(turn, text), "sprint_id": sid, "issues": [] if issue is None else [{"issue": issue}]}

        running = [sprint("moving-1", "moving", "moving on its own"), sprint("moving-2", "moving", "moving on its own"),
                   sprint("owner", "owner", "waits on you"), sprint("colleague", "owner", "waits on " + LOGIN),
                   sprint("paused", "paused", "paused"), sprint("stuck", "moving", "moving on its own", issue=41)]
        running[3]["turn_to"] = LOGIN
        ended = sprint("ended", None, None)
        project = project_row([*running, ended], runs=[{"issue": 41, "since": "2026-11-20T10:00:00Z"}])
        quiet = {**project_row([]), "project_id": "acme/quiet", "root": "/srv/quiet", "quiet": True, "tracker_read": None}

        got = home.project_health(project)
        self.assertEqual(sorted(got["sprints"]), sorted(s["sprint_id"] for s in [*running, ended]))
        self.assertEqual(got["sprints"]["ended"], "completed")
        self.assertEqual(got["sprints"]["stuck"], "may_be_stuck")
        self.assertEqual(got["sprints"]["colleague"], "waiting_for_someone_else")
        tally = {}
        for one in running:
            state = got["sprints"][one["sprint_id"]]
            tally[state] = tally.get(state, 0) + 1
        self.assertEqual(tally, got["counts"])
        self.assertEqual(tally, {"on_track": 2, "waiting_for_you": 1, "waiting_for_someone_else": 1, "paused": 1, "may_be_stuck": 1})

        every = home.projects([quiet, project])
        self.assertEqual(every["all"], [{"project_id": "acme/app", "name": "app", "state": "may_be_stuck"},
                                        {"project_id": "acme/quiet", "name": "quiet", "state": "on_track"}])
        self.assertEqual(every["active"][0]["sprints"], got["sprints"])

    def test_an_unable_project_reads_each_running_sprint_unable_and_an_ended_one_completed(self):
        running, ended = ({"sprint_id": "run", **sprint_row("moving", "moving on its own")}, {"sprint_id": "end", **sprint_row(None, None)})
        got = home.project_health(project_row([running, ended], read={"ok": False, "read_at": None, "began_at": None}))
        self.assertEqual(got["sprints"], {"run": "unable_to_confirm", "end": "completed"})


class HomeProjectsTest(unittest.TestCase):
    def test_the_owners_view_publishes_active_projects_and_counts_the_quiet_ones_and_a_colleagues_view_has_none(self):
        projects = [state("p00", 1, work=1), state("p01", 2), state("p02", 3)]
        shown = derive_view(projects, sprints={A: BASE}, now_ms=EARLY, sessions=[idle_session], health={"p00": READ})
        self.assertEqual([p["project_id"] for p in shown["home"]["projects"]["active"]], ["p00"])
        self.assertEqual(shown["home"]["projects"]["quiet"], 2)
        guest = derive_view(projects, sprints={A: BASE}, now_ms=EARLY, sessions=[idle_session], owner_view=False)
        self.assertNotIn("home", guest)


class HomeSettledTest(unittest.TestCase):
    def test_before_the_first_complete_read_no_project_is_marked_may_be_stuck_and_after_it_the_stuck_sprint_is(self):
        run = bare_state(project="p00", issue=41, stage="landing", last_event=LAST_AT,
                         stop={"name": "claim-lost", "need": "owner-decision"})
        late = LAST_MS + engine_runs.STOPPED_SINCE_MS + 1
        building = reported(with_manager(started(A)), late - MIN, issues=((41, "building"),))
        # A stuck sprint (quiet past fifteen minutes) and a sprint whose run reads `since`.
        for label, build in (
                ("a stuck sprint", lambda settled: derive_view([state("p00", 1)], sprints={A: BASE}, now_ms=NOW, sessions=[idle_session],
                                                              health={"p00": READ}, **settled)),
                ("a run reading since", lambda settled: derive_view([state("p00", 1)], sprints={A: building}, now_ms=late, engine_runs=[run],
                                                                    sessions=[idle_session], health={"p00": READ}, **settled))):
            with self.subTest(label):
                before, after = build({"settled": False}), build({"settled": True})
                (unsettled,), (marked,) = before["home"]["projects"]["active"], after["home"]["projects"]["active"]
                self.assertIs(before["home"]["settled"], False)
                self.assertEqual((unsettled["state"], unsettled["sentence"], unsettled["counts"]), ("on_track", None, {"on_track": 1}))
                self.assertIs(after["home"]["settled"], True)
                self.assertEqual((marked["state"], marked["counts"]), ("may_be_stuck", {"may_be_stuck": 1}))
        self.assertIs(build({})["home"]["settled"], True)  # the default leaves existing callers as they were


if __name__ == "__main__":
    unittest.main()
