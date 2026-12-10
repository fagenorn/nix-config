"""A running sprint's entry carries a lane of where its last day went, and the view a biggest-wait sentence (#1795)."""
import dataclasses
import unittest
from datetime import datetime, timedelta, timezone

from agent_tools.console import sprint_time
from agent_tools.console.activity import Fold
from agent_tools.console.event_log import (
    BRIEF_APPROVED, BRIEF_SENT, GOAL_STATED, INBOX_CHANGED, INBOX_GONE, INBOX_SEEN, SPRINT_CLOSED, SPRINT_REPORTED, Event)
from agent_tools.console.sprints import Question, sprint_states
from agent_tools.console.view import InboxRecord, derive_view, inbox_past, inbox_records
from agent_tools.delivery.engine_ledger import RunState

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_view import MIN, PARTS, R, check_item, item, iso, reported, started, state, with_manager
from .test_console_view_turns import refused, running

TIER = "fast"

NOW = R + 30 * 60 * MIN
NOW_AT = datetime.fromtimestamp(NOW / 1000, timezone.utc)
IDS = {name: name * 16 for name in "abcd"}


def ago(hours: float = 0) -> datetime:
    return NOW_AT - timedelta(hours=hours)


def at(hours: float) -> str:
    """A ledger time `hours` before the view's now."""
    return ago(hours).strftime("%Y-%m-%dT%H:%M:%SZ")


def shown(hours: float) -> str:
    """The same time as the lane writes it."""
    return ago(hours).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def ev(kind: str, hours: float, **members) -> dict:
    return {"event": kind, "at": at(hours), **members}


def entered(hours: float, stage: str) -> dict:
    return ev("step_entered", hours, step=stage.replace(" ", "-"), visit=1, stage=stage)


def run_of(issue: int, stage: str, wait: dict | None = None) -> RunState:
    return RunState(f"{issue}-20261112T100100Z-ab12", "p00", issue, stage, "step", wait, None, False, at(0), None,
                    True, engine_alive=True)


def record(issue: int, key: str, since_hours: float, answered_hours: float | None = None) -> InboxRecord:
    return InboxRecord({**item("p00", key, answered=answered_hours is not None), "issue": issue}, shown(since_hours),
                       iso(NOW), None if answered_hours is None else shown(answered_hours))


def titled(sprint, title: str):
    return dataclasses.replace(sprint, brief=dataclasses.replace(sprint.brief, parts={**PARTS, "title": title}))


# Four running sprints, each with one task: the owner's open check, a refused merge with an answered check and a lock
# wait, a free host slot, and a usage limit.
SPRINTS = {
    IDS["a"]: titled(running(IDS["a"], 4, 10), "Release"),
    IDS["b"]: refused(running(IDS["b"], 3, 11)),
    IDS["c"]: running(IDS["c"], 2, 12),
    IDS["d"]: running(IDS["d"], 1, 13),
}
SPRINTS[IDS["b"]] = dataclasses.replace(SPRINTS[IDS["b"]], report=dataclasses.replace(
    SPRINTS[IDS["b"]].report, at=shown(3)), holds=(sprint_time.Hold(sprint_time.REFUSED, shown(3), None),))
RUNS = [run_of(10, "final review"), run_of(11, "building"),
        run_of(12, "building", {"wait": "host-slot", "until": None}),
        run_of(13, "building", {"wait": "usage-limit", "until": shown(-3)})]
EVENTS = {
    RUNS[0].run: (entered(12, "building"), entered(11, "final review")),
    RUNS[1].run: (entered(9, "building"), ev("wait_started", 4, wait="lock", until=None),
                  ev("wait_ended", 3.5, wait="lock")),
    RUNS[2].run: (entered(8, "building"), ev("wait_started", 2, wait="host-slot", until=None)),
    RUNS[3].run: (entered(3, "building"), ev("wait_started", 2, wait="usage-limit", until=at(-3))),
}
RECORDS = {("p00", "k1"): record(10, "k1", 9 + 50 / 60), ("p00", "k2"): record(11, "k2", 8, answered_hours=6)}


def desk(events=EVENTS):
    return derive_view([state("p00", 1)], RECORDS, sprints=SPRINTS, now_ms=NOW, engine_runs=RUNS, engine_events=events)


def sprints_of(view) -> dict:
    return {s["sprint_id"]: s for e in view["entries"] for s in e["sprints"]}


def lane_of(sprint) -> list[tuple]:
    return [(s["bucket"], s["from"], s["to"], s["words"], s["label"]) for s in sprint["lane"]["stretches"]]


# The buckets a turn reads as at a lane's right edge.
EDGE = {"owner": {"owner"}, "lead": {"lead"}, "paused": {"pause"},
        "moving": {"working-build", "working-review", "working-checks", "merge-line", "idle"}}


class ViewLanesTest(unittest.TestCase):
    def test_rows_carry_lanes_only_with_figures_and_the_sentence_names_the_largest_wait(self):
        view = desk()
        got = sprints_of(view)
        self.assertEqual(lane_of(got[IDS["a"]]), [
            ("working-build", shown(12), shown(11), "building", "building 1 h 00"),
            ("working-review", shown(11), shown(9 + 50 / 60), "in review", "in review 1 h 10"),
            ("owner", shown(9 + 50 / 60), None, "waiting on you", None)])
        self.assertEqual(lane_of(got[IDS["b"]]), [
            ("working-build", shown(9), shown(8), "building", "building 1 h 00"),
            ("owner", shown(8), shown(6), "waiting on you", "waiting on you 2 h 00"),
            ("working-build", shown(6), shown(4), "building", "building 2 h 00"),
            ("merge-line", shown(4), shown(3.5), "in line to merge", None),
            ("working-build", shown(3.5), shown(3), "building", None),
            ("lead", shown(3), None, "waiting on the lead", None)])
        self.assertEqual(lane_of(got[IDS["c"]]), [
            ("working-build", shown(8), shown(2), "building", "building 6 h 00"),
            ("idle", shown(2), None, "idle or stuck", None)])
        self.assertEqual(lane_of(got[IDS["d"]]), [
            ("working-build", shown(3), shown(2), "building", "building 1 h 00"),
            ("pause", shown(2), None, "paused", None)])
        for sprint in got.values():  # the stretch that runs to now is open: its end and length are the page's, from its clock (#2590)
            self.assertEqual([p["open"] for p in sprint["lane"]["stretches"]],
                             [False] * (len(sprint["lane"]["stretches"]) - 1) + [True])
        self.assertEqual([[p["until"] for p in sprint["lane"]["stretches"]][-1] for sprint in got.values()],
                         [None, None, None, shown(-3)], "a usage-limit pause keeps the deadline its stretch ends before")
        for sprint in got.values():
            with self.subTest(sprint["sprint_id"]):
                self.assertIn(sprint["lane"]["stretches"][-1]["bucket"], EDGE[sprint["turn"]])
        self.assertEqual({s["turn"] for s in got.values()}, set(EDGE))

        self.assertEqual(view["time"]["text"], "12 hours went on waiting for you, mostly p00's Release")
        self.assertEqual([(e["bucket"], e["words"]) for e in view["time"]["legend"]], [
            ("working-build", "building"), ("working-review", "in review"), ("working-checks", "checking"),
            ("merge-line", "in line to merge"), ("owner", "waiting on you"), ("lead", "waiting on the lead"),
            ("idle", "idle or stuck"), ("pause", "paused"), ("colleague", "waiting on a colleague")])
        self.assertEqual([e["bucket"] for e in view["time"]["legend"]], list(sprint_time.BUCKETS))

        for label, events in (("no ledgers", {}), ("none kept", None)):
            with self.subTest(label):
                bare = desk(events) if events is not None else derive_view(
                    [state("p00", 1)], RECORDS, sprints=SPRINTS, now_ms=NOW, engine_runs=RUNS)
                self.assertIsNone(bare["time"])
                self.assertEqual([s["lane"] for s in sprints_of(bare).values()], [None] * 4)

    def test_a_busy_sprint_draws_no_idle_where_its_manager_works_and_the_idle_sentence_names_the_truly_idle_sprint(self):
        busy = dataclasses.replace(titled(reported(started(IDS["a"]), R, issues=((20, "building"), (21, "building"),
                                                                              (22, "building"))), "Busy one"),
                                   manager_session="m1")
        quiet = titled(running(IDS["b"], 1, 23), "Quiet one")
        stops = [dataclasses.replace(run_of(issue, "landing"), stop={"name": "claim-lost", "need": "retry"})
                 for issue in (20, 21, 22, 23)]
        events = {stop.run: (entered(6, "landing"), ev("stop_reached", 3, step="land", stop="claim-lost", need="retry"))
                  for stop in stops}
        sprints = {IDS["a"]: busy, IDS["b"]: quiet}

        def view(activity=None):
            kept = {} if activity is None else {"activity": activity}
            return derive_view([state("p00", 1)], {}, sprints=sprints, now_ms=NOW, engine_runs=stops,
                               engine_events=events, **kept)

        before = view()
        self.assertTrue(before["time"]["text"].startswith("6 hours went on sitting idle, mostly p00's "),
                        "without activity both sprints are idle, each counted once whatever its run count")
        self.assertIn("idle", {s["bucket"] for s in sprints_of(before)[IDS["a"]]["lane"]["stretches"]})

        hour = 60 * MIN
        working = Fold(working={"m1": ((NOW - 25 * hour, None),)})
        got = sprints_of(view(working))
        self.assertNotIn("idle", {s["bucket"] for s in got[IDS["a"]]["lane"]["stretches"]},
                         "no idle stretch while the manager works")
        self.assertEqual(got[IDS["a"]]["lane"]["stretches"][-1]["bucket"], "working-build")
        self.assertEqual(lane_of(got[IDS["b"]])[-1][0], "idle")
        self.assertEqual(view(working)["time"]["text"], "3 hours went on sitting idle, mostly p00's Quiet one")

        delivery = Fold(delivery={"m1": ((NOW - 4 * hour, NOW),)})
        self.assertEqual({s["bucket"] for s in sprints_of(view(delivery))[IDS["a"]]["lane"]["stretches"]},
                         {"working-checks", "working-build"}, "a delivery the manager's session moves is working time too")
        other = Fold(working={"m2": ((NOW - 25 * hour, None),)})
        self.assertEqual(view(other)["time"]["text"], before["time"]["text"], "another session's work is not the sprint's")

        alone = derive_view([state("p00", 1)], {}, sprints={IDS["a"]: busy}, now_ms=NOW, engine_runs=[],
                            engine_events={}, activity=Fold(working={"m1": ((NOW - 2 * hour, NOW - hour),)}))
        self.assertEqual(lane_of(sprints_of(alone)[IDS["a"]]), [
            ("working-build", shown(2), shown(1), "building", "building 1 h 00")], "activity alone gives a lane")

    def test_a_workers_delivery_of_the_sprints_issue_and_an_earlier_manager_are_the_sprints_working_time(self):
        busy = dataclasses.replace(titled(reported(started(IDS["a"]), R, issues=((20, "building"),)), "Busy one"),
                                   project_id="p00", manager_session="m2", manager_short_id=None)
        stop = dataclasses.replace(run_of(20, "landing"), stop={"name": "claim-lost", "need": "retry"})
        events = {stop.run: (entered(6, "landing"), ev("stop_reached", 3, step="land", stop="claim-lost", need="retry"))}
        hour = 60 * MIN

        def buckets(activity):
            got = sprints_of(derive_view([state("p00", 1)], {}, sprints={IDS["a"]: busy}, now_ms=NOW, engine_runs=[stop],
                                         engine_events=events, activity=activity))
            return [s["bucket"] for s in got[IDS["a"]]["lane"]["stretches"]]

        self.assertEqual(buckets(Fold())[-1], "idle")
        worker = Fold(issues={("p00", 20): ((NOW - 2 * hour, NOW),)})
        self.assertEqual(buckets(worker)[-1], "working-build", "a worker delivering issue 20 is the sprint's time")
        self.assertEqual(buckets(Fold(issues={("p00", 21): ((NOW - 2 * hour, NOW),)}))[-1], "idle", "another issue is not")
        self.assertEqual(buckets(Fold(issues={("p01", 20): ((NOW - 2 * hour, NOW),)}))[-1], "idle", "nor is another project's")
        earlier = Fold(working={"m1": ((NOW - 2 * hour, NOW - hour),)}, managed={"m1": ("p00", IDS["a"])})
        self.assertEqual(buckets(earlier)[-2:], ["working-build", "idle"], "an earlier manager's working time stays after a takeover")
        self.assertEqual(buckets(Fold(working={"m1": ((NOW - 2 * hour, NOW - hour),)}))[-1], "idle")

    def test_a_stopped_run_with_no_card_draws_idle_and_the_one_with_a_card_draws_owner(self):
        sprints = {IDS["a"]: running(IDS["a"], 2, 20), IDS["b"]: running(IDS["b"], 1, 21)}
        stops = [dataclasses.replace(run_of(issue, "landing"), stop={"name": "claim-lost", "need": "retry"})
                 for issue in (20, 21)]
        events = {stop.run: (entered(5, "landing"), ev("stop_reached", 3, step="land", stop="claim-lost", need="retry"))
                  for stop in stops}
        card = {("p00", "k21"): record(21, "k21", 3)}
        view = derive_view([state("p00", 1)], card, sprints=sprints, now_ms=NOW, engine_runs=stops, engine_events=events)
        got = sprints_of(view)
        self.assertEqual(lane_of(got[IDS["a"]]), [
            ("working-checks", shown(5), shown(3), "checking", "checking 2 h 00"),
            ("idle", shown(3), None, "idle or stuck", None)])
        self.assertEqual(lane_of(got[IDS["b"]]), [
            ("working-checks", shown(5), shown(3), "checking", "checking 2 h 00"),
            ("owner", shown(3), None, "waiting on you", None)])

    def test_a_stop_in_the_awaiting_look_stage_and_a_blocked_unanswered_record_draw_idle_not_owner(self):
        sprints = {IDS["a"]: running(IDS["a"], 1, 22)}
        stop = dataclasses.replace(run_of(22, "awaiting look"), stop={"name": "claim-lost", "need": "retry"})
        events = {stop.run: (entered(6, "awaiting look"), ev("stop_reached", 3, step="look", stop="claim-lost", need="retry"))}
        blocked = record(22, "k22", 3)
        blocked = dataclasses.replace(blocked, item={**blocked.item, "blocked_by": [99]})
        cases = {
            "no card at all": ({}, [("owner", shown(6), shown(3)), ("idle", shown(3), None)]),
            "a card the tracker blocks": ({("p00", "k22"): blocked},
                                          [("owner", shown(6), shown(3)), ("idle", shown(3), None)]),
            "an open card": ({("p00", "k22"): record(22, "k22", 3)}, [("owner", shown(6), None)]),
            "a card answered after the stop": (
                {("p00", "k22"): record(22, "k22", 3, answered_hours=2)},
                [("owner", shown(6), shown(2)), ("idle", shown(2), None)]),
        }
        for name, (records, expected) in cases.items():
            with self.subTest(name):
                got = derive_view([state("p00", 1)], records, sprints=sprints, now_ms=NOW, engine_runs=[stop],
                                  engine_events=events)
                self.assertEqual([(s["bucket"], s["from"], s["to"]) for s in sprints_of(got)[IDS["a"]]["lane"]["stretches"]],
                                 expected)

    def test_a_stop_whose_only_record_is_blocked_on_the_tracker_draws_idle(self):
        sprints = {IDS["a"]: running(IDS["a"], 1, 23)}
        stop = dataclasses.replace(run_of(23, "landing"), stop={"name": "claim-lost", "need": "retry"})
        events = {stop.run: (entered(5, "landing"), ev("stop_reached", 3, step="land", stop="claim-lost", need="retry"))}
        blocked = record(23, "k23", 3)
        blocked = dataclasses.replace(blocked, item={**blocked.item, "blocked_by": [99]})
        got = derive_view([state("p00", 1)], {("p00", "k23"): blocked}, sprints=sprints, now_ms=NOW, engine_runs=[stop],
                          engine_events=events)
        self.assertEqual(lane_of(sprints_of(got)[IDS["a"]]), [
            ("working-checks", shown(5), shown(3), "checking", "checking 2 h 00"),
            ("idle", shown(3), None, "idle or stuck", None)])

    def test_a_childs_run_done_leaves_the_sprints_lane_running_to_now_when_the_root_continues(self):
        family = {**EVENTS, RUNS[0].run: (*EVENTS[RUNS[0].run], ev("run_done", 10))}
        ends = lambda view: sprints_of(view)[IDS["a"]]["lane"]["stretches"][-1]
        self.assertEqual((ends(desk(family))["bucket"], ends(desk(family))["to"]), ("working-review", shown(10)),
                         "with no root events kept, the last decisive event ends the run")
        view = derive_view([state("p00", 1)], RECORDS, sprints=SPRINTS, now_ms=NOW, engine_runs=RUNS, engine_events=family,
                           engine_roots={RUNS[0].run: EVENTS[RUNS[0].run]})
        self.assertEqual((ends(view)["bucket"], ends(view)["to"]), ("owner", None))

    def test_an_answered_check_the_tracker_stopped_listing_still_counts_as_the_owners_time(self):
        check = {**item("p00", "k2"), "issue": 11}
        events = [Event(1, shown(8), INBOX_SEEN, "p00", check),
                  Event(2, shown(6), INBOX_CHANGED, "p00", {**check, "answered": True}),
                  Event(3, shown(5), INBOX_GONE, "p00", {"key": "k2"}),
                  Event(4, shown(9), INBOX_SEEN, "p00", {**check, "key": "k3", "issue": 99}),
                  Event(5, shown(7), INBOX_GONE, "p00", {"key": "k3"})]
        self.assertEqual(inbox_records(events), {}, "the live set forgets both checks")
        past = inbox_past(events, {})
        self.assertEqual({(key, r.waiting_since, r.answered_at) for (_, key, _), r in past.items()},
                         {("k2", shown(8), shown(6)), ("k3", shown(9), shown(7))},
                         "an answered check keeps its answer, an open one ends where it went")
        self.assertEqual(inbox_past(events[2:], inbox_records(events[:2]), inbox_past(events[:2], {})), past,
                         "folding in parts agrees with folding whole")

        kept = derive_view([state("p00", 1)], {("p00", "k1"): RECORDS[("p00", "k1")]}, sprints=SPRINTS, now_ms=NOW,
                           engine_runs=RUNS, engine_events=EVENTS, past_records=past)
        whole = desk()
        self.assertEqual(lane_of(sprints_of(kept)[IDS["b"]])[:3], lane_of(sprints_of(whole)[IDS["b"]])[:3])
        self.assertEqual(kept["time"]["text"], whole["time"]["text"])
        bare = derive_view([state("p00", 1)], {("p00", "k1"): RECORDS[("p00", "k1")]}, sprints=SPRINTS, now_ms=NOW,
                           engine_runs=RUNS, engine_events=EVENTS)
        self.assertNotEqual(lane_of(sprints_of(bare)[IDS["b"]])[:3], lane_of(sprints_of(whole)[IDS["b"]])[:3],
                            "without the past records the answered check's owner minutes revert to building")

    def test_a_later_report_neither_erases_an_earlier_pause_or_refusal_nor_moves_one_it_repeats(self):
        sid, goal = "e" * 16, "make the importer resumable"
        row = {"sprint_id": sid, "goal": goal}
        report = {"status": "one slice is building", "phase": "running", "milestone": "Importer resumes",
                  "tracker_url": "https://github.com/owner/p00/milestone/3", "issues": [{"issue": 14, "stage": "building"}],
                  "inbox": [], "next": "start the resume slice"}

        def sent(seq: int, hours: float, **members) -> Event:
            return Event(seq, at(hours), SPRINT_REPORTED, "p00", {**row, "report": {**report, **members}})

        events = [Event(1, at(13), GOAL_STATED, "p00", row),
                  Event(2, at(13), BRIEF_SENT, "p00", {**row, "version": 1, "brief": {
                      "done": "d", "excluded": ["x"], "slices": ["a"], "risks": ["r"], "asks": ["q"]}}),
                  Event(3, at(13), BRIEF_APPROVED, "p00", {**row, "version": 1}),
                  sent(4, 12), sent(5, 10, paused="the lead paused it"),
                  sent(6, 8, paused="the lead paused it", next="still paused"),
                  sent(7, 6, status="merge refused: the branch is behind main"),
                  sent(8, 5, status="merge refused: the branch is behind main", next="try again")]
        held = sprint_states(events)[sid].holds
        self.assertEqual(held, (sprint_time.Hold(sprint_time.PAUSED, at(10), at(6)),
                                sprint_time.Hold(sprint_time.REFUSED, at(6), None)),
                         "the pause runs from the first report that stated it to the one that dropped it")
        closed = sprint_states([*events, Event(9, at(4), SPRINT_CLOSED, "p00", {**row, "closing": {
            "summary": "done", "issues": [{"issue": 14, "stage": "landed"}], "differently": "x"}})])[sid].holds
        self.assertEqual(closed[1], sprint_time.Hold(sprint_time.REFUSED, at(6), at(4)), "a closing ends the refusal")

        sprints = sprint_states(events)
        gone = dataclasses.replace(run_of(14, "building"), engine_alive=False)  # a moving step outranks a stated pause
        view = derive_view([state("p00", 1)], {}, sprints=sprints, now_ms=NOW, engine_runs=[gone],
                           engine_events={gone.run: (entered(12, "building"), ev("result_stored", 11))})
        (stretches,) = [s["lane"]["stretches"] for s in sprints_of(view).values()]
        self.assertEqual([(p["bucket"], p["from"], p["to"]) for p in stretches], [
            ("working-build", shown(12), shown(11)), ("idle", shown(11), shown(10)), ("pause", shown(10), shown(6)),
            ("lead", shown(6), None)])

    def test_a_sprint_waiting_on_its_colleague_draws_that_persons_time_open_or_ended_and_the_owners_after_handover(self):
        login = "c1@example.com"

        def person_check(issue: int, ready: float, answered: float) -> InboxRecord:
            """A manual check ready `ready` hours ago and answered `answered` hours ago."""
            base = check_item("p00", f"k{issue}", issue, [], answered=True).item
            return InboxRecord({**base, "version": f"v{issue}"}, shown(ready), shown(answered), shown(answered), shown(ready))

        def sprint_of(sid: str, seq: int, issue: int, by: str | None):
            """A sprint owning building `issue`: its brief decided 11.5 h ago, a stall card 2 h old and a question answered 5 h ago."""
            asked = Question(41, 0, shown(6), False, "Which store?", "the slice", ("sqlite", "files"), "files",
                             answer="sqlite", chosen="sqlite", differs=True, answered_at=shown(5))
            sprint = running(sid, seq, issue, started_by=by, stalled="manager down", stalled_at=shown(2), questions=(asked,))
            return dataclasses.replace(sprint, brief=dataclasses.replace(sprint.brief, sent_at=shown(12),
                                                                         decided_at=shown(11.5)))

        # The run enters landing 22 h ago and stops 7 h ago; the check was ready 90 h ago, so it came to the owner 18 h ago, and
        # the owner answered it 17 h ago.
        sprints = {IDS["a"]: sprint_of(IDS["a"], 2, 20, login), IDS["b"]: sprint_of(IDS["b"], 1, 21, None)}
        runs = [run_of(20, "landing"), run_of(21, "landing")]
        events = {run.run: (entered(22, "landing"), ev("stop_reached", 7, step="land", stop="claim-lost", need="retry"))
                  for run in runs}
        records = {("p00", f"k{n}"): person_check(n, 90, 17) for n in (20, 21)}
        view = derive_view([state("p00", 1)], records, sprints=sprints, now_ms=NOW, engine_runs=runs, engine_events=events)
        got = sprints_of(view)

        who = f"waiting on {login}"
        self.assertEqual([(b, f, t, w) for b, f, t, w, _ in lane_of(got[IDS["a"]])], [
            ("colleague", shown(24), shown(18), who), ("owner", shown(18), shown(17), "waiting on you"),
            ("working-checks", shown(17), shown(12), "checking"), ("colleague", shown(12), shown(11.5), who),
            ("working-checks", shown(11.5), shown(7), "checking"), ("idle", shown(7), shown(6), "idle or stuck"),
            ("colleague", shown(6), shown(5), who), ("idle", shown(5), shown(2), "idle or stuck"),
            ("colleague", shown(2), None, who)], "the handed-over check's later time is the owner's, the rest the colleague's")
        self.assertEqual([(b, f, t) for b, f, t, _, _ in lane_of(got[IDS["b"]])], [
            ("owner", shown(22), shown(17)), ("working-checks", shown(17), shown(7)), ("idle", shown(7), None)],
            "the owner's own sprint has no colleague time")
        self.assertIn(("colleague", "waiting on a colleague"), [(e["bucket"], e["words"]) for e in view["time"]["legend"]])

        week, today = view["host_time"]["week"], view["host_time"]["today"]
        rows = {span: {r["sprint_id"]: r for r in found["rows"]} for span, found in (("week", week), ("today", today))}
        hours = lambda h: h * 60  # noqa: E731
        # Week: colleague 72 h of the check, 30 min of the brief, 1 h of the question and 2 h of the stall; the run's 15 h
        # (22 h to 7 h) leave 9.5 h checking under them and 1 h owner, and its 7 h after the stop leave 4 h idle.
        # Today (UTC midnight, 16 h 01 before now) holds 30 min of brief, the question and the stall, and 511 min checking.
        self.assertEqual(rows["week"][IDS["a"]]["buckets"], {
            **{b: 0 for b in sprint_time.BUCKETS}, "colleague": hours(72) + 30 + hours(3), "owner": hours(1),
            "working-checks": hours(9.5), "idle": hours(4)})
        self.assertEqual(rows["week"][IDS["b"]]["buckets"]["colleague"], 0)
        self.assertEqual(rows["today"][IDS["a"]]["buckets"], {
            **{b: 0 for b in sprint_time.BUCKETS}, "colleague": 30 + hours(3), "working-checks": 511, "idle": hours(4)})
        self.assertEqual(rows["today"][IDS["b"]]["buckets"]["colleague"], 0)
        self.assertEqual((rows["today"][IDS["a"]]["colleague"], rows["today"][IDS["b"]]["colleague"]), (login, None))

    def test_the_sentence_above_the_rows_names_the_colleague_when_their_wait_is_largest(self):
        first, second = "c1@example.com", "c2@example.com"
        # Two colleagues' sprints stall (an open card) when their runs stop, 10 h and 3 h ago; the owner's sprint stops 7 h ago
        # and sits idle. The colleagues' 13 h together beat its 7 h, but only the first colleague's 10 h does apart.
        sprints = {IDS["a"]: titled(running(IDS["a"], 3, 20, started_by=first, stalled="manager down", stalled_at=shown(10)), "Slow one"),
                   IDS["b"]: running(IDS["b"], 2, 21, started_by=second, stalled="manager down", stalled_at=shown(3)),
                   IDS["c"]: running(IDS["c"], 1, 22)}
        runs = [run_of(issue, "landing") for issue in (20, 21, 22)]
        stops = {20: (12, 10), 21: (4, 3), 22: (9, 7)}
        events = {run.run: (entered(stops[run.issue][0], "landing"),
                            ev("stop_reached", stops[run.issue][1], step="land", stop="claim-lost", need="retry"))
                  for run in runs}
        view = derive_view([state("p00", 1)], {}, sprints=sprints, now_ms=NOW, engine_runs=runs, engine_events=events)
        self.assertEqual(view["time"]["text"], f"10 hours went on waiting for {first}, mostly p00's Slow one")
        self.assertEqual(view["host_time"]["today"]["text"], f"Most waiting today: waiting on {first}, 10 h in p00's Slow one")
        self.assertEqual(view["host_time"]["week"]["text"],
                         f"Most waiting in the last 7 days: waiting on {first}, 10 h in p00's Slow one")

        quiet = {k: v for k, v in sprints.items() if k != IDS["a"]}
        view = derive_view([state("p00", 1)], {}, sprints=quiet, now_ms=NOW, engine_runs=runs[1:], engine_events=events)
        self.assertEqual(view["time"]["text"].split(",")[0], "7 hours went on sitting idle",
                         "the other colleague's 3 h do not count with anyone else's")
        self.assertTrue(view["host_time"]["today"]["text"].startswith("Most waiting today: idle or stuck, 7 h"))

    def test_a_colleagues_withdrawn_question_keeps_its_time_as_theirs_up_to_the_withdrawal(self):
        login = "c1@example.com"
        # The question was asked 6 h ago and withdrawn 5 h ago with no answer; the run stopped 7 h ago and sits idle.
        withdrawn = Question(41, 0, shown(6), False, "Which store?", "the slice", ("sqlite", "files"), "files",
                             withdrawn_at=shown(5))
        sprints = {IDS["a"]: running(IDS["a"], 1, 20, started_by=login, questions=(withdrawn,))}
        runs = [run_of(20, "landing")]
        events = {runs[0].run: (entered(22, "landing"), ev("stop_reached", 7, step="land", stop="claim-lost", need="retry"))}
        view = derive_view([state("p00", 1)], {}, sprints=sprints, now_ms=NOW, engine_runs=runs, engine_events=events)
        self.assertEqual([(b, f, t) for b, f, t, _, _ in lane_of(sprints_of(view)[IDS["a"]])], [
            ("working-checks", shown(22), shown(7)), ("idle", shown(7), shown(6)), ("colleague", shown(6), shown(5)),
            ("idle", shown(5), None)])
        (row,) = view["host_time"]["week"]["rows"]
        self.assertEqual(row["buckets"]["colleague"], 60)

    def test_a_colleagues_held_sprint_is_nobodys_turn_so_its_quiet_span_is_not_their_time(self):
        login = "c1@example.com"
        # The colleague's sprint has reported nothing for 30 h and holds work, so it reads a held card and `turn` moving; the
        # owner's sprint gives the view its one run.
        sprints = {IDS["a"]: with_manager(running(IDS["a"], 2, 20, started_by=login)), IDS["c"]: running(IDS["c"], 1, 22)}
        runs = [run_of(22, "landing")]
        events = {runs[0].run: (entered(12, "landing"), ev("stop_reached", 7, step="land", stop="claim-lost", need="retry"))}
        view = derive_view([state("p00", 1)], {}, sprints=sprints, now_ms=NOW, engine_runs=runs, engine_events=events)
        held = sprints_of(view)[IDS["a"]]
        self.assertEqual([c["reason"] for c in view["inbox"]["open"]], ["held_sprint"])
        self.assertEqual(held["turn"], "moving")
        self.assertIsNone(held["lane"], "a held sprint's quiet span is no one's wait")
        self.assertEqual({r["sprint_id"]: r["buckets"]["colleague"] for r in view["host_time"]["week"]["rows"]}, {IDS["c"]: 0})
        self.assertTrue(view["time"]["text"].startswith("7 hours went on sitting idle"), view["time"]["text"])


if __name__ == "__main__":
    unittest.main()
