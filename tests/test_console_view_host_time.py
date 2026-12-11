"""The view's `host_time` places the host's minutes over today and the last 7 days, per bucket and per sprint (#1796)."""
import dataclasses
import unittest
from datetime import datetime, timedelta, timezone

from agent_tools.console import clock_due, guest, sprint_time
from agent_tools.console.activity import Fold
from agent_tools.console.view import InboxRecord, _host_span, derive_view
from agent_tools.delivery.engine_ledger import RunState

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_view import PARTS, item, iso, state
from .test_console_view_turns import running

TIER = "fast"

NOW_AT = datetime(2026, 11, 12, 14, 0, tzinfo=timezone.utc)
NOW = int(NOW_AT.timestamp() * 1000)
IDS = {name: name * 16 for name in "abc"}
WAITS = ("working-checks", "merge-line", "owner", "lead", "idle")


def at(hours: float) -> str:
    """A ledger time `hours` before the view's now."""
    return (NOW_AT - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def ev(kind: str, hours: float, **members) -> dict:
    return {"event": kind, "at": at(hours), **members}


def entered(hours: float, stage: str) -> dict:
    return ev("step_entered", hours, step=stage.replace(" ", "-"), visit=1, stage=stage)


def checks(started: float, ended: float) -> list[dict]:
    return [ev("wait_started", started, wait="checks", until=None), ev("wait_ended", ended, wait="checks")]


def run_of(issue: int, project: str = "p00") -> RunState:
    return RunState(f"{issue}-20261112T100100Z-ab12", project, issue, "building", "step", None, None, False, at(0), None,
                    True, engine_alive=True)


def owner_card(issue: int, since: float, answered: float) -> InboxRecord:
    return InboxRecord({**item("p00", f"k{issue}", answered=True), "issue": issue}, at(since), iso(NOW), at(answered))


def titled(sprint, title: str):
    return dataclasses.replace(sprint, brief=dataclasses.replace(sprint.brief, parts={**PARTS, "title": title}))


def owning(sprint, *issues: int):
    return dataclasses.replace(sprint, report=dataclasses.replace(sprint.report, issues=tuple((n, "building") for n in issues)))


# Sprint a (issue 10) waited 4 h on checks today. Sprint b (issues 11 and 12) waited 2 h on checks and 1 h on the owner
# today, and issue 12 ran a 4 h checks wait three days ago, which only the 7-day span holds.
SPRINTS = {IDS["a"]: running(IDS["a"], 2, 10), IDS["b"]: owning(running(IDS["b"], 1, 11), 11, 12)}
RUNS = [run_of(10), run_of(11), run_of(12)]
EVENTS = {
    RUNS[0].run: (entered(6, "building"), *checks(5, 1)),
    RUNS[1].run: (entered(6, "building"), *checks(5, 3)),
    RUNS[2].run: (entered(73, "building"), *checks(72, 68), ev("run_done", 67)),
}
RECORDS = {("p00", "k11"): owner_card(11, 3, 2)}


def view_of(sprints=SPRINTS, runs=RUNS, events=EVENTS, records=RECORDS, **inputs):
    return derive_view([state("p00", 1)], records, sprints=sprints, now_ms=NOW, engine_runs=runs, engine_events=events, **inputs)


def minutes(**buckets: float) -> dict:
    return {bucket: float(buckets.get(bucket.replace("-", "_"), 0)) for bucket in sprint_time.BUCKETS}


def rows_of(span) -> list[tuple]:
    return [(r["sprint_id"], r["project_id"], r["title"], r["buckets"], r["unknown"]) for r in span["rows"]]


class ViewHostTimeTest(unittest.TestCase):
    def test_two_sprints_ledgers_give_the_hosts_buckets_each_sprints_row_and_the_largest_wait(self):
        host = view_of()["host_time"]
        self.assertEqual([e["bucket"] for e in host["legend"]], list(sprint_time.BUCKETS))
        self.assertEqual({e["bucket"]: e["words"] for e in host["legend"]}["working-checks"], "checking")

        title = "Ship the importer"
        today = [(IDS["a"], "p00", title, minutes(working_build=120, working_checks=240), 0.0),
                 (IDS["b"], "p00", title, minutes(working_build=180, working_checks=120, owner=60), 0.0)]
        week = [(IDS["b"], "p00", title, minutes(working_build=300, working_checks=360, owner=60), 0.0),
                (IDS["a"], "p00", title, minutes(working_build=120, working_checks=240), 0.0)]
        for name, span, rows, text in (
                ("today", host["today"], today, "Most waiting today: checking, 6 h across 2 sprints"),
                ("week", host["week"], week, "Most waiting in the last 7 days: checking, 10 h across 2 sprints")):
            with self.subTest(name):
                self.assertEqual(rows_of(span), rows)
                self.assertEqual(span["text"], text)
                self.assertEqual(span["unknown"], 0.0)
                self.assertEqual(span["buckets"], {b: sum(row[3][b] for row in rows) for b in sprint_time.BUCKETS})
        self.assertEqual(host["today"]["buckets"], minutes(working_build=300, working_checks=360, owner=60))
        self.assertEqual(host["week"]["buckets"], minutes(working_build=420, working_checks=600, owner=60))

    def test_a_stopped_run_whose_issue_reads_closed_keeps_its_worked_time_and_stops_accruing_idle_time(self):
        run = dataclasses.replace(run_of(10), stop={"name": "claim-lost", "need": "owner-decision"}, engine_alive=False)
        events = {run.run: (entered(6, "building"), ev("stop_reached", 5, step="step", stop="claim-lost", need="owner-decision"))}
        sprints = {IDS["a"]: SPRINTS[IDS["a"]]}
        for name, closed, idle in (("open", {"p00": set()}, 300), ("unknown", {}, 300), ("closed", {"p00": {10}}, 0)):
            with self.subTest(name):
                view = view_of(sprints=sprints, runs=[run], events=events, records={}, closed_issues=closed)
                self.assertEqual(view["host_time"]["today"]["buckets"], minutes(working_build=60, idle=idle))
                self.assertEqual(view["host_time"]["week"]["buckets"], minutes(working_build=60, idle=idle))
                (sprint,) = (s for e in view["entries"] for s in e["sprints"])
                self.assertEqual([(s["bucket"], s["words"]) for s in sprint["lane"]["stretches"]],
                                 [("working-build", "building")] + ([("idle", "idle or stuck")] if idle else []))

    def test_a_working_sprint_is_not_the_idle_row_and_no_row_counts_more_than_the_span(self):
        stops = [dataclasses.replace(run_of(issue), stop={"name": "claim-lost", "need": "retry"}, engine_alive=False)
                 for issue in (10, 11, 12, 13)]
        events = {stop.run: (entered(6, "building"), ev("stop_reached", 5, step="step", stop="claim-lost", need="retry"))
                  for stop in stops}
        busy = dataclasses.replace(titled(owning(running(IDS["a"], 2, 10), 10, 11, 12), "Busy one"), manager_session="m1")
        sprints = {IDS["a"]: busy, IDS["b"]: titled(running(IDS["b"], 1, 13), "Quiet one")}
        hour = 3600_000

        def today(**inputs):
            return view_of(sprints=sprints, runs=stops, events=events, records={}, **inputs)["host_time"]["today"]

        before = {r["sprint_id"]: r["buckets"]["idle"] for r in today()["rows"]}
        self.assertEqual(before, {IDS["a"]: 300.0, IDS["b"]: 300.0}, "three runs idle together are idle once, not 900 minutes")
        span = today(activity=Fold(working={"m1": ((NOW - 20 * hour, None),)}))
        rows = {r["sprint_id"]: r for r in span["rows"]}
        self.assertEqual(rows[IDS["a"]]["buckets"]["idle"], 0.0, "no idle while its manager works")
        self.assertEqual(rows[IDS["b"]]["buckets"]["idle"], 300.0)
        self.assertEqual([r["sprint_id"] for r in span["rows"]], [IDS["b"], IDS["a"]], "the idle sprint ranks first")
        for row in span["rows"]:
            self.assertLessEqual(sum(row["buckets"].values()), 14 * 60, "a row never counts more than the span")
        self.assertEqual(span["text"], "Most waiting today: idle or stuck, 5 h in p00's Quiet one",
                         "a single sprint is named, the idle one and not the working one")

    def test_a_working_sprint_with_no_engine_run_has_its_row_and_parallel_runs_count_each_minute_once(self):
        runs = [run_of(10), run_of(11)]
        events = {run.run: (ev("process_started", 6),) for run in runs}  # no layer places any of the six hours
        sprints = {IDS["a"]: dataclasses.replace(owning(running(IDS["a"], 2, 10), 10, 11), manager_session="m1"),
                   IDS["b"]: dataclasses.replace(running(IDS["b"], 1, 14), manager_session="m3")}
        hour = 3600_000
        got = view_of(sprints=sprints, runs=runs, events=events, records={},
                      activity=Fold(working={"m1": ((NOW - 2 * hour, None),), "m3": ((NOW - 3 * hour, NOW - hour),)}))["host_time"]
        for name in ("today", "week"):
            rows = {r["sprint_id"]: r for r in got[name]["rows"]}
            self.assertEqual(rows[IDS["a"]]["unknown"], 240.0, "two runs unknown together are unknown once, and not where working")
            self.assertEqual(rows[IDS["a"]]["buckets"]["working-build"], 120.0)
            self.assertLessEqual(rows[IDS["a"]]["unknown"] + sum(rows[IDS["a"]]["buckets"].values()), 6 * 60)
            self.assertEqual(rows[IDS["b"]]["buckets"]["working-build"], 120.0, "a sprint with no run has its row")
            self.assertEqual(rows[IDS["b"]]["unknown"], 0.0)
        quiet = view_of(sprints=sprints, runs=runs, events=events, records={})["host_time"]["today"]
        self.assertEqual([(r["sprint_id"], r["unknown"]) for r in quiet["rows"]], [(IDS["a"], 360.0)])

    def test_the_host_time_is_due_each_minute_only_while_a_stretch_runs_to_now_else_at_the_next_midnight(self):
        """#2590 I1: both windows start at a UTC midnight, so with nothing running to now their minutes change only at midnight."""
        midnight = (NOW // clock_due.DAY_MS + 1) * clock_due.DAY_MS
        loose = [run_of(30)]
        ended = {loose[0].run: (entered(4, "building"), *checks(3, 1), ev("run_done", 0.5))}
        running_on = {loose[0].run: (entered(4, "building"), *checks(3, 1))}
        for name, events, due in (("an ended run", ended, midnight), ("a run still going", running_on, (NOW // 60_000 + 1) * 60_000)):
            with self.subTest(name), clock_due.collecting() as found:
                view_of(sprints={}, runs=loose, events=events, records={})
            self.assertEqual(found.at_ms, due)

    def test_parallel_runs_outside_a_sprint_count_each_minute_once(self):
        loose = [run_of(30), run_of(34)]
        events = {run.run: (entered(4, "building"), *checks(3, 1)) for run in loose}
        today = view_of(sprints={}, runs=loose, events=events, records={})["host_time"]["today"]
        (outside,) = today["rows"]
        self.assertEqual(outside["buckets"], minutes(working_build=120, working_checks=120), "two runs' checks overlap: one 2 h")
        self.assertEqual(today["text"], "Most waiting today: checking, 2 h outside a sprint")

    def test_the_headline_names_every_wait_bucket_by_the_words_of_its_table_row(self):
        legend = {e["bucket"]: e["words"] for e in view_of()["host_time"]["legend"]}
        for bucket in WAITS:
            with self.subTest(bucket):
                row = {"sprint_id": IDS["a"], "project_id": "p00", "title": "t", "colleague": None,
                       "buckets": minutes(**{bucket.replace("-", "_"): 90}), "unknown": 0.0}
                self.assertEqual(_host_span([row], "today")["text"], f"Most waiting today: {legend[bucket]}, 1 h 30 in p00's t")

    def test_a_run_no_sprint_claims_is_its_own_row_and_a_run_two_sprints_claim_counts_once(self):
        loose = run_of(30)
        shared = {IDS["a"]: SPRINTS[IDS["a"]], IDS["b"]: owning(SPRINTS[IDS["b"]], 10, 11, 12)}
        events = {**EVENTS, loose.run: (entered(4, "building"), ev("wait_started", 3, wait="host-slot", until=None))}
        host = view_of(sprints=shared, runs=[*RUNS, loose], events=events)["host_time"]
        today = host["today"]
        self.assertEqual(len(today["rows"]), 3)
        outside = [r for r in today["rows"] if r["sprint_id"] is None]
        self.assertEqual([(r["project_id"], r["title"], r["buckets"]) for r in outside],
                         [(None, "Outside a sprint", minutes(working_build=60, idle=180))])
        self.assertEqual(today["buckets"]["working-checks"], 360, "run 10 is counted once, not once for each sprint")
        self.assertEqual(today["buckets"], {b: sum(r["buckets"][b] for r in today["rows"]) for b in sprint_time.BUCKETS})
        self.assertEqual(today["text"], "Most waiting today: checking, 6 h across 2 sprints")

    def test_a_run_goes_to_the_sprint_whose_life_covers_it_not_to_an_ended_one_with_an_earlier_id(self):
        old, now = "1" * 16, "9" * 16
        ended = dataclasses.replace(running(old, 2, 40), stated_at=at(100), stopped_at=at(72))
        live = dataclasses.replace(running(now, 1, 40), stated_at=at(7))
        run = run_of(40)
        events = {run.run: (entered(6, "building"), *checks(5, 1))}
        today = view_of(sprints={old: ended, now: live}, runs=[run], events=events, records={})["host_time"]["today"]
        self.assertEqual([(r["sprint_id"], r["buckets"]["working-checks"]) for r in today["rows"]], [(now, 240.0)])
        later = dataclasses.replace(live, stopped_at=at(1))
        today = view_of(sprints={old: ended, now: later}, runs=[run], events=events, records={})["host_time"]["today"]
        self.assertEqual([r["sprint_id"] for r in today["rows"]], [now], "two ended sprints: the one alive at the run's start")

    def test_a_run_outside_every_sprint_ignores_a_deferred_check_and_the_headline_says_it_is_outside_a_sprint(self):
        loose = run_of(30)
        events = {loose.run: (entered(4, "building"), *checks(3, 1))}
        deferred = InboxRecord({**item("p00", "w30"), "issue": 30, "wait": {"reason": "not_before", "until": iso(NOW + 9 * 3600_000),
                                                                           "what": "the window"}}, at(3), iso(NOW), None)
        today = view_of(sprints={}, runs=[loose], events=events, records={("p00", "w30"): deferred})["host_time"]["today"]
        (outside,) = today["rows"]
        self.assertEqual(outside["buckets"], minutes(working_build=120, working_checks=120), "a waiting record is not owner time")
        self.assertEqual(today["text"], "Most waiting today: checking, 2 h outside a sprint")

    def test_the_headline_rounds_half_a_minute_up_as_the_page_table_does(self):
        run = run_of(31)
        events = {run.run: (entered(1, "building"), ev("wait_started", 360 / 3600, wait="checks", until=None),
                            ev("wait_ended", 330 / 3600, wait="checks"))}
        today = view_of(sprints={}, runs=[run], events=events, records={})["host_time"]["today"]
        self.assertEqual(today["buckets"]["working-checks"], 0.5)
        self.assertEqual(today["text"], "Most waiting today: checking, 1 min outside a sprint")

    def test_a_wait_crossing_utc_midnight_or_the_week_start_counts_only_the_part_inside_each_span(self):
        # NOW is 14:00 UTC on 12 Nov: today starts 14 h back and the week 158 h back (midnight of 6 Nov), not 24 h and 168 h.
        day, week = run_of(32), run_of(33)
        events = {day.run: (entered(17, "building"), *checks(16, 12)), week.run: (entered(161, "building"), *checks(160, 156), ev("run_done", 155))}  # it ends before the first runs, which share no minute
        host = view_of(sprints={}, runs=[day, week], events=events, records={})["host_time"]
        self.assertEqual((host["today"]["buckets"]["working-checks"], host["week"]["buckets"]["working-checks"]),
                         (120.0, 120.0 + 240.0), "the first wait is half inside today, the second is outside it; the second is half inside the week")

    def test_an_earlier_run_of_a_reworked_issue_still_counts_in_the_week_for_the_sprint_that_shows_it(self):
        first = dataclasses.replace(run_of(10), run="10-20261108T100100Z-cd34", engine_alive=False)
        events = {**EVENTS, first.run: (entered(73, "building"), *checks(72, 68), ev("run_done", 67))}
        sprints = {IDS["a"]: SPRINTS[IDS["a"]]}
        host = view_of(sprints=sprints, runs=[RUNS[0]], events=events, records={}, engine_earlier=[first])["host_time"]
        self.assertEqual([(r["sprint_id"], r["buckets"]["working-checks"]) for r in host["today"]["rows"]], [(IDS["a"], 240.0)])
        self.assertEqual([(r["sprint_id"], r["buckets"]["working-checks"]) for r in host["week"]["rows"]], [(IDS["a"], 480.0)])
        self.assertEqual(host["week"]["text"], "Most waiting in the last 7 days: checking, 8 h in p00's Ship the importer")

    def test_there_is_no_host_time_without_a_clock_or_ledgers_and_a_guests_view_has_none(self):
        self.assertIsNone(view_of(events={})["host_time"])
        self.assertIsNone(derive_view([state("p00", 1)], RECORDS, sprints=SPRINTS, engine_runs=RUNS,
                                      engine_events=EVENTS)["host_time"])
        quiet = view_of(sprints={}, runs=[], events={"x": (entered(1, "building"),)})["host_time"]
        self.assertEqual(quiet["today"]["text"], "Nothing waited today.")
        self.assertEqual(quiet["week"]["text"], "Nothing waited in the last 7 days.")
        scoped = guest.scoped({"states": [state("p00", 1)], "sprints": SPRINTS, "engine_runs": RUNS, "now_ms": NOW},
                              frozenset({"p00"}))
        self.assertIsNone(derive_view(**scoped)["host_time"])
        self.assertIsNone(guest.scrub({**view_of(), "host_time": view_of()["host_time"]})["host_time"])


if __name__ == "__main__":
    unittest.main()
