"""A project's state on Home is derived from its sprints' turn readings, its runs, its tracker read and the console's faults,
never from a manager's sentence (issue 2801, ADR-console-144)."""

import ast
import copy
import dataclasses
import unittest
from pathlib import Path

from agent_tools.console import clock_due, engine_runs, home, sprints, turns
from agent_tools.console.view import ProjectState, ReadState, derive_view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .console_home_fixtures import live_reading
from .test_console_engine_runs import LAST_AT, LAST_MS, bare_state
from .test_console_view import (
    A, MIN, NAME, R, U, idle_session, iso, open_item, out, reported, session, sprint, started, state, with_manager)
from .test_console_view_held_checks import by_key, check
from .test_console_view_turns import BASE, LOGIN, NOW, PAUSED, REFUSED, STATED, DAY, asked_at

TIER = "fast"

READ = ReadState(True, "2026-11-12T10:19:00.000000+00:00")
EARLY = R + 10 * MIN  # under ADR-console-042's fifteen minutes
LATE = R + 61 * MIN  # past its sixty minutes (`sprints.STUCK_AFTER_MS`, issue 2855)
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
            ("a sprint quiet from fifteen to sixty minutes", home_of(BASE), "on_track", "On track"),
            ("a sprint quiet past sixty minutes", home_of(BASE, LATE), "may_be_stuck", "1 may be stuck"),
            ("a quota wait", home_of(BASE, capacity=out()), "paused", "1 paused"),
            ("a quota move", home_of(BASE, capacity=out(), room={A}), "on_track", "On track"),
            ("a wait on its owner", home_of(BASE, records=OPEN_QUESTION), "waiting_for_you", "1 waiting for you"),
            ("a wait addressed to a colleague", home_of(asked_at(BASE, NOW - DAY)), "waiting_for_someone_else",
             "1 waiting for someone else"),
            ("a merge refusal", home_of(REFUSED, EARLY), "waiting_for_someone_else", "1 waiting for someone else"),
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
        self.assertIn("p00", home_of(BASE, LATE)["sentence"])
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

    def test_a_run_stopped_with_its_manager_past_a_day_leaves_the_on_track_sprint_that_builds_its_issue_on_track(self):
        run = bare_state(project="p00", issue=41, stage="landing", last_event=LAST_AT,
                         stop={"name": "claim-lost", "need": "owner-decision"})
        late = LAST_MS + engine_runs.STOPPED_SINCE_MS + 1
        # The sprint moved a minute ago and builds the run's issue 41; the run reads `since`, but a run is no state of a sprint (issue 2845).
        building = reported(with_manager(started(A)), late - MIN, issues=((41, "building"),))
        shown = derive_view([state("p00", 1)], sprints={A: building}, now_ms=late, engine_runs=[run],
                            sessions=[idle_session], health={"p00": READ})
        (entry,) = [e for e in shown["entries"] if e["type"] == "project"]
        self.assertIsNotNone(entry["engine_runs"][0]["since"])
        (got,) = shown["home"]["projects"]["active"]
        self.assertEqual((got["state"], got["text"], got["counts"], got["sentence"]), ("on_track", "On track", {"on_track": 1}, None))

    def test_a_quiet_sprint_whose_turn_reads_paused_is_may_be_stuck(self):
        quiet = home_of(PAUSED, LATE)  # its line reads "quiet for 61 min \u2014 may be stuck" while its turn reads paused
        self.assertEqual((quiet["state"], quiet["text"]), ("may_be_stuck", "1 may be stuck"))

    def test_an_on_track_line_counts_on_track_whatever_pause_with_no_time_its_turn_reads_and_a_drafting_sprint_nobody_runs_is_may_be_stuck(self):
        # A pause until a time still ahead is `paused` (ADR-console-149, PausedUntilTest); one with no time is a pause no one dated.
        got = home_of(PAUSED, EARLY)  # the line reads on track, the turn reads paused
        self.assertEqual((got["state"], got["text"], got["counts"]), ("on_track", "On track", {"on_track": 1}))
        drafting = home_of(with_manager(sprint(A)), LATE)  # the line says drafting, which has no quiet of its own: only its turn can say stuck
        self.assertEqual((drafting["state"], drafting["text"]), ("may_be_stuck", "1 may be stuck"))
        soon = home_of(with_manager(sprint(A)), R + 30 * MIN)  # the same brief nobody runs, quiet 31 minutes: not yet an hour (issue 2855)
        self.assertEqual((soon["state"], soon["text"]), ("on_track", "On track"))

    def test_a_project_of_six_sprints_with_many_runs_and_cards_counts_each_sprint_once_and_adds_up_to_six(self):
        def sprint(sid, turn, text, issue):
            return {**sprint_row(turn, text), "sprint_id": sid, "issues": [{"issue": issue}]}

        sprints = [*[sprint(f"s{n}", "moving", "moving on its own", 10 + n) for n in range(4)],
                   sprint("s4", "owner", "waits on you", 20), sprint("s5", "paused", "paused", 30)]
        # Eight runs read `since`: two on the issues of one moving sprint, six on the issues of no running sprint; none is a state (issue 2845).
        runs = [{"issue": 10, "since": "2026-11-20T10:00:00Z"}, {"issue": 10, "since": "2026-11-20T11:00:00Z"},
                *[{"issue": 90 + n, "since": "2026-11-20T10:00:00Z"} for n in range(6)]]
        project = project_row(sprints, runs)
        cards = [{"key": f"k{n}", "project_id": "acme/app", "sprint_id": "s4", "to": None, "issue": 20} for n in range(3)]
        got = home.projects([project])["active"][0]
        self.assertEqual(got["counts"], {"on_track": 4, "waiting_for_you": 1, "paused": 1})
        self.assertEqual(sum(got["counts"].values()), len(sprints))
        self.assertEqual(got["text"], "4 on track · 1 waiting for you · 1 paused")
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
                self.assertEqual(home.sprint_state(row), home.READING_STATE[expected])
                self.assertEqual(got.text, turns.READINGS[expected].text.format(login=got.to, cards=2, plural="s"))
        self.assertIsNone(home.sprint_state({"turn": None, "turn_text": None}))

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


class PausedUntilTest(unittest.TestCase):
    def test_a_sprint_paused_until_a_future_time_is_paused_alone_and_read_as_any_other_once_it_passes(self):
        # STATED's turn reads paused until R+120 min; at LATE (R+61) its line reads quiet, at EARLY (R+10) on track (ADR-console-149).
        end_ms = R + 120 * MIN
        for label, now in (("a quiet line", LATE), ("an on track line", EARLY)):
            with self.subTest(label):
                got = home_of(STATED, now)
                self.assertEqual((got["state"], got["text"], got["counts"], got["sentence"]), ("paused", "1 paused", {"paused": 1}, None))
                self.assertEqual(list(got["sprints"].values()), ["paused"])
        over = home_of(STATED, end_ms + 1)  # the pause has run out: the quiet line reads may be stuck again
        self.assertEqual((over["state"], over["counts"]), ("may_be_stuck", {"may_be_stuck": 1}))
        # The view is published again when the pause ends: the state names the pause's end to `clock_due`.
        for line, quiet in ((sprints.QUIET, True), (sprints.ON_TRACK, False)):
            with self.subTest(line):
                row = {**sprint_row("paused", turns.PAUSED_UNTIL_TEXT), "sprint_id": "s", "state": line, "turn_until": iso(end_ms)}
                with clock_due.collecting() as due:
                    got = home.project_health(project_row([row]), now_ms=end_ms - 5 * MIN)
                self.assertEqual((got["sprints"], due.at_ms), ({"s": "paused"}, end_ms))
                self.assertEqual(home.sprint_state(row, end_ms), "may_be_stuck" if quiet else "on_track")
                self.assertEqual(home.sprint_state(row), "paused")  # no clock: the stated pause stands
                self.assertEqual(home.sprint_state({**row, "turn_until": "no time"}, end_ms - MIN),
                                 "may_be_stuck" if quiet else "on_track")  # an unparsable time falls through to today's rules


class HeldCheckRowTest(unittest.TestCase):
    def test_a_sprint_whose_only_owner_wait_is_a_held_check_card_is_not_waiting_for_you_and_one_with_a_question_is(self):
        # A held check on issue 12 blocks the open issue 7: the sprint's line reads "waiting on you (1)" (the check is a wait of its sprint).
        sprint = reported(with_manager(started(A)), R, issues=((7, "building"),), inbox=(12,))
        check_only = by_key(check("p00", "p00/k12", 12, iso(R + MIN), blocking=[7]))
        asked = {**check_only, ("p00", "k1"): open_item("p00", "k1", 7)}

        def shown(records):
            frame = derive_view([state("p00", 1, work=1)], records, sprints={A: sprint}, now_ms=R + 5 * MIN, managers=True,
                                health={"p00": READ}, sessions=[session("s1", "idle", name=NAME)])
            (project,) = frame["home"]["projects"]["active"]
            (entry,) = [s for e in frame["entries"] for p in e.get("projects", (e,)) for s in p["sprints"]]
            return project, entry

        project, entry = shown(check_only)
        self.assertEqual((entry["state"], entry["state_text"], entry["turn"]), ("waiting", "waiting on you (1)", "owner"))  # the entry's own line is unchanged
        self.assertEqual((project["state"], project["text"], project["counts"]), ("on_track", "On track", {"on_track": 1}))
        project, entry = shown(asked)
        self.assertEqual((entry["state"], entry["turn"]), ("waiting", "owner"))
        self.assertEqual((project["state"], project["text"]), ("waiting_for_you", "1 waiting for you"))


class FailedCheckRowTest(unittest.TestCase):
    def test_a_sprint_whose_only_open_card_is_a_failed_check_is_not_waiting_for_you_nor_is_its_project_row(self):
        # A failed check on issue 12 blocks the open issue 7: the sprint's own line reads waiting, turn owner (issue 2892).
        sprint = reported(with_manager(started(A)), R, issues=((7, "building"),), inbox=(12,))
        failed = by_key(check("p00", "p00/k12", 12, iso(R + MIN), blocking=[7], kind="failed-check", reason="verify-failure",
                              answers=["fix", "rerun", "accept"]))
        asked = {**failed, ("p00", "k1"): open_item("p00", "k1", 7)}

        def shown(records):
            frame = derive_view([state("p00", 1, work=1)], records, sprints={A: sprint}, now_ms=R + 5 * MIN, managers=True,
                                health={"p00": READ}, sessions=[session("s1", "idle", name=NAME)])
            (project,) = frame["home"]["projects"]["active"]
            (entry,) = [s for e in frame["entries"] for p in e.get("projects", (e,)) for s in p["sprints"]]
            return project, entry

        project, entry = shown(failed)
        self.assertEqual((entry["state"], entry["turn"]), ("waiting", "owner"))  # the desk's own line is unchanged
        self.assertNotEqual(home.sprint_state(entry), home.WAITING_FOR_YOU)
        self.assertEqual((project["state"], project["text"]), ("on_track", "On track"))
        project, entry = shown(asked)
        self.assertEqual(home.sprint_state(entry), home.WAITING_FOR_YOU)
        self.assertEqual((project["state"], project["text"]), ("waiting_for_you", "1 waiting for you"))


class HeldCheckPauseTest(unittest.TestCase):
    def test_a_timed_pause_a_held_check_hid_is_paused_with_its_time_on_the_home_line(self):
        # The line waits on the held check (issue 12 blocks issue 7); without it the sprint's turn reads paused until R+120 min (issue 2865).
        end_ms = R + 120 * MIN
        base = reported(with_manager(started(A)), R, issues=((7, "building"),), inbox=(12,))
        stated = dataclasses.replace(base, report=dataclasses.replace(base.report, wait_until=iso(end_ms)))
        frame = derive_view([state("p00", 1, work=1)], by_key(check("p00", "p00/k12", 12, iso(R + MIN), blocking=[7])),
                            sprints={A: stated}, now_ms=R + 5 * MIN, managers=True, health={"p00": READ},
                            sessions=[session("s1", "idle", name=NAME)])
        (project,) = frame["home"]["projects"]["active"]
        (entry,) = [s for e in frame["entries"] for p in e.get("projects", (e,)) for s in p["sprints"]]
        self.assertEqual((entry["turn"], entry["turn_until"]), ("owner", None))  # the entry's own line is unchanged
        self.assertEqual(entry["home_line"]["turn_until"], iso(end_ms))
        self.assertEqual((project["state"], project["counts"]), ("paused", {"paused": 1}))


class LiveReadingTest(unittest.TestCase):
    def test_the_seven_sprints_of_the_live_reading_count_under_the_state_their_own_lines_show(self):
        rows = {row["name"]: row for row in home.projects(live_reading())["active"]}
        self.assertEqual({name: row["text"] for name, row in rows.items()},
                         {"nix-config": "3 on track · 2 may be stuck", "jarbird": "1 may be stuck", "nodocom": "1 waiting for you"})
        self.assertEqual(rows["nix-config"]["counts"], {"on_track": 3, "may_be_stuck": 2})
        self.assertEqual((rows["jarbird"]["counts"], rows["nodocom"]["counts"]), ({"may_be_stuck": 1}, {"waiting_for_you": 1}))


STATE_KEYS = {"state", "state_text", "turn", "turn_text", "turn_to", "home_turn"}
HOME = Path(home.__file__)
ALLOWED = {"sprint_state", "_reading_of"}  # the one function and its private helper
READING_HELPERS = {"_reading_of", "READING_STATE"}  # used by `sprint_state` alone: any other use skips the line's precedence


def state_key_reads(source: str) -> list[tuple[str | None, int, str]]:
    """The (enclosing function, line, key) of every read of a sprint's state key in `source`: a `[...]` load or a `.get(...)` with a constant key."""
    tree = ast.parse(source)
    reads = []

    def visit(node: ast.AST, function: str | None) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        key = None
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load) and isinstance(node.slice, ast.Constant):
            key = node.slice.value
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
              and node.args and isinstance(node.args[0], ast.Constant)):
            key = node.args[0].value
        if key in STATE_KEYS:
            reads.append((function, node.lineno, key))
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(tree, None)
    return reads


def reading_uses(source: str) -> list[tuple[str | None, int, str]]:
    """The (enclosing function, line, name) of every use of the turn-reading helpers, `_reading_of` and `READING_STATE`, which give a state without the line's precedence."""
    reads = []

    def visit(node: ast.AST, function: str | None) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in READING_HELPERS:
            reads.append((function, node.lineno, node.id))
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(ast.parse(source), None)
    return reads


def calls_of(source: str, function: str) -> set[str]:
    (node,) = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.FunctionDef) and n.name == function]
    return {c.func.id for c in ast.walk(node) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}


class SingleSourceTest(unittest.TestCase):
    def test_home_reads_a_sprints_state_only_through_sprint_state(self):
        source = HOME.read_text()
        reads = state_key_reads(source)
        self.assertTrue(reads)  # the scan finds the reads sprint_state makes
        self.assertEqual([r for r in reads if r[0] not in ALLOWED], [])
        for function in ("project_health", "decision_order"):
            self.assertIn("sprint_state", calls_of(source, function), function)
        uses = reading_uses(source)
        self.assertTrue(uses)  # the scan finds the use sprint_state makes
        self.assertEqual([u for u in uses if u[0] != "sprint_state"], [])
        bypass = "def count(s):\n    return READING_STATE[_reading_of(s)]\n"
        self.assertEqual([(f, name) for f, _, name in reading_uses(bypass)], [("count", "READING_STATE"), ("count", "_reading_of")])
        planted = "def other(s):\n    return s.get('turn_to'), s['state']\n"
        self.assertEqual([(f, key) for f, _, key in state_key_reads(planted)], [("other", "turn_to"), ("other", "state")])


class ProjectSectionsTest(unittest.TestCase):
    def test_six_sprints_in_four_states_are_each_read_once_and_add_up_to_the_rows_counts(self):
        def sprint(sid, turn, text, **members):
            return {**sprint_row(turn, text), "sprint_id": sid, **members}

        running = [sprint("moving-1", "moving", "moving on its own"), sprint("moving-2", "moving", "moving on its own"),
                   sprint("owner", "owner", "waits on you"), sprint("colleague", "owner", "waits on " + LOGIN, turn_to=LOGIN),
                   sprint("paused", "paused", "paused"), sprint("stuck", "moving", "moving on its own", state=sprints.QUIET)]
        ended = sprint("ended", None, None)
        finished = sprint("finished", None, None)
        project = {**project_row([*running, ended]), "finished_sprints": {"sprints": [finished]}}
        quiet = {**project_row([]), "project_id": "acme/quiet", "root": "/srv/quiet", "quiet": True, "tracker_read": None}

        got = home.project_health(project)
        self.assertEqual(sorted(got["sprints"]), sorted(s["sprint_id"] for s in [*running, ended, finished]))
        self.assertEqual((got["sprints"]["ended"], got["sprints"]["finished"]), ("completed", "completed"))
        self.assertEqual(got["sprints"]["stuck"], "may_be_stuck")
        self.assertEqual(got["sprints"]["colleague"], "waiting_for_someone_else")
        tally = {}
        for one in running:
            state = got["sprints"][one["sprint_id"]]
            tally[state] = tally.get(state, 0) + 1
        self.assertEqual(tally, got["counts"])
        self.assertEqual(tally, {"on_track": 2, "waiting_for_you": 1, "waiting_for_someone_else": 1, "paused": 1, "may_be_stuck": 1})

        unsettled = home.project_health(project, settled=False)  # the settled rule: the stuck sprint is counted on track, so it reads on track
        self.assertEqual(unsettled["sprints"]["stuck"], "on_track")
        self.assertEqual(unsettled["counts"]["on_track"], 3)

        # `all` carries Home's row text and state; a project with no running sprint, quiet or active, reads "No active work" (issue 2844).
        idle = {**project_row([ended]), "project_id": "acme/idle", "root": "/srv/idle"}
        every = home.projects([quiet, project, idle])
        self.assertEqual(every["all"], [
            {"project_id": "acme/app", "name": "app", "state": "may_be_stuck", "text": "2 on track · 1 waiting for you · 1 waiting for someone else · 1 paused · 1 may be stuck"},
            {"project_id": "acme/idle", "name": "idle", "state": "on_track", "text": "No active work"},
            {"project_id": "acme/quiet", "name": "quiet", "state": "on_track", "text": "No active work"}])
        self.assertEqual(every["active"][0]["sprints"], got["sprints"])
        self.assertEqual(every["active"][0]["text"], every["all"][0]["text"])  # Home's own row text, not a second reading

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
        def build(settled):
            return derive_view([state("p00", 1)], sprints={A: BASE}, now_ms=LATE, sessions=[idle_session], health={"p00": READ}, **settled)

        before, after = build({"settled": False}), build({"settled": True})
        (unsettled,), (marked,) = before["home"]["projects"]["active"], after["home"]["projects"]["active"]
        self.assertIs(before["home"]["settled"], False)
        self.assertEqual((unsettled["state"], unsettled["sentence"], unsettled["counts"]), ("on_track", None, {"on_track": 1}))
        self.assertIs(after["home"]["settled"], True)
        self.assertEqual((marked["state"], marked["counts"]), ("may_be_stuck", {"may_be_stuck": 1}))
        self.assertIs(build({})["home"]["settled"], True)  # the default leaves existing callers as they were


if __name__ == "__main__":
    unittest.main()
