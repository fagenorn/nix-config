"""The hours summary kept over its past days gives the summary the whole way gives (#2750, ADR-console-137)."""
import contextlib
import dataclasses
import unittest
from datetime import timedelta

from agent_tools.console import clock_due, hours_keep
from agent_tools.console.activity import Fold
from agent_tools.console.sprint_time import PAUSED, REFUSED, Hold
from agent_tools.console.view import InboxRecord, host_time
from agent_tools.verification import verify_owner

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)
from .test_console_view import item, iso
from .test_console_view_host_time import EVENTS, IDS, NOW, NOW_AT, RECORDS, RUNS, SPRINTS, at, checks, entered, ev, run_of

TIER = "fast"

HOUR = 3600_000
MIDNIGHT = NOW_AT.replace(hour=0)  # 14 h before the fixtures' now
# Run 10 waits on checks from before midnight to after it and its stage runs on to now (an open stretch); run 14's stop opens
# before midnight and resumes after it; run 12 ended three days ago; run 30 belongs to no sprint.
STOPPED = dataclasses.replace(run_of(14), stop={"name": "claim-lost", "need": "retry"}, engine_alive=False)
LOOSE = run_of(30)
NEW_RUNS = [*RUNS, STOPPED, LOOSE]
NEW_EVENTS = {
    RUNS[0].run: (entered(20, "building"), *checks(17, 13)),
    RUNS[1].run: EVENTS[RUNS[1].run],
    RUNS[2].run: EVENTS[RUNS[2].run],
    STOPPED.run: (entered(18, "building"), ev("stop_reached", 16, step="step", stop="claim-lost", need="retry"),
                  ev("run_continued", 10)),
    LOOSE.run: (entered(30, "building"), ev("wait_started", 29, wait="host-slot", until=None)),
}
SPRINT_SET = {IDS["a"]: dataclasses.replace(SPRINTS[IDS["a"]], manager_session="m1"),
              IDS["b"]: dataclasses.replace(SPRINTS[IDS["b"]], report=dataclasses.replace(
                  SPRINTS[IDS["b"]].report, issues=((11, "building"), (12, "building"), (14, "building"))))}
ACTIVITY = Fold(working={"m1": ((NOW - 40 * HOUR, NOW - 15 * HOUR), (NOW - 13 * HOUR, NOW - 12 * HOUR))})


def _waits(sprint_id: str, since_hours: float, end_hours: float) -> dict:
    return {sprint_id: [(NOW_AT - timedelta(hours=since_hours), NOW_AT - timedelta(hours=end_hours))]}


def summary(now_ms: int = NOW, events=NEW_EVENTS, keep: hours_keep.HoursKeep | None = None, **inputs) -> tuple[dict | None, int | None]:
    """`host_time` over the fixtures' record (`inputs` replace its sprints, runs, records, roots, activity, colleague or closed), kept
    when `keep` is given, and the instant its clock comparison is next due."""
    given = {"sprints": SPRINT_SET, "runs": NEW_RUNS, "records": RECORDS, "activity": ACTIVITY,
             "colleague": _waits(IDS["b"], 16, 12), "closed": frozenset(), "roots": {}, **inputs}
    with clock_due.collecting() as due:
        with contextlib.ExitStack() as stack:
            if keep is not None:
                stack.enter_context(hours_keep.keeping(keep))
            found = host_time(given["sprints"].values(), given["records"].values(), given["runs"], events, now_ms, {"p00"},
                              roots=given["roots"], closed=given["closed"], activity=given["activity"], colleague=given["colleague"])
    return found, due.at_ms


class HoursKeepTest(unittest.TestCase):
    def test_the_kept_way_and_the_whole_way_give_the_same_summary_over_a_day_boundary_an_open_stretch_and_a_late_event(self):
        keep = hours_keep.HoursKeep()
        first = summary(keep=keep)
        self.assertEqual(first, summary(), "the first kept pass works the week out from the record")
        # a stretch open to now, runs crossing UTC midnight and a week with a past day: the rows are not all empty
        self.assertTrue(any(r["buckets"]["working-checks"] for r in first[0]["week"]["rows"]))
        self.assertEqual(summary(keep=keep), first, "a second pass over the same record")
        late = {**NEW_EVENTS, RUNS[2].run: (*NEW_EVENTS[RUNS[2].run], ev("run_continued", 60))}  # a past day changes after a kept pass
        changed = summary(events=late)
        self.assertNotEqual(changed[0]["week"], first[0]["week"])
        self.assertEqual(summary(events=late, keep=keep), changed)
        later = summary(NOW + 20 * 60_000, events=late)
        self.assertEqual(summary(NOW + 20 * 60_000, events=late, keep=keep), later, "twenty minutes later on the same day")

    def test_a_second_pass_over_an_unchanged_record_works_out_no_run_of_the_week(self):
        keep = hours_keep.HoursKeep()
        summary(keep=keep)
        # five runs place over the past window at first; run 12 ended three days ago, so only the other four reach today
        self.assertEqual((keep.placed.past, keep.placed.today, keep.placed.lanes), (5, 4, 3))
        minute_on = NOW + 60_000
        self.assertEqual(summary(minute_on, keep=keep), summary(minute_on), "a minute later on the same UTC day")
        self.assertEqual((keep.placed.past, keep.placed.today, keep.placed.lanes), (0, 4, 0),
                         "no run is worked out over the past window and no row's past lane is built again")

    def test_a_run_that_ended_before_the_week_is_placed_over_the_past_window_once_and_never_over_today(self):
        old = run_of(31)  # began 210 h and ended 200 h before now; the week began 158 h before it
        given = {"runs": [*NEW_RUNS, old], "events": {**NEW_EVENTS, old.run: (entered(210, "building"), ev("run_done", 200))}}
        keep = hours_keep.HoursKeep()
        first = summary(keep=keep, **given)
        self.assertEqual(first, summary(**given))
        self.assertEqual((keep.placed.past, keep.placed.today), (6, 4), "the old run reaches no today placement")
        summary(NOW + 60_000, keep=keep, **given)
        self.assertEqual((keep.placed.past, keep.placed.today), (0, 4), "nor on a second pass")

    def test_the_kept_way_gives_the_whole_ways_summary_at_exactly_utc_midnight_and_the_next_day(self):
        keep = hours_keep.HoursKeep()
        for name, when in (("midnight", int(MIDNIGHT.timestamp() * 1000)), ("a minute on", int(MIDNIGHT.timestamp() * 1000) + 60_000),
                           ("the next day", NOW + 24 * HOUR)):
            with self.subTest(name):
                self.assertEqual(summary(when, keep=keep), summary(when))


def _owning(sprint, *issues: tuple[int, str]):
    return dataclasses.replace(sprint, report=dataclasses.replace(sprint.report, issues=issues))


def _check(issue: int, since: float, answered: float | None) -> InboxRecord:
    """An owner check on `issue`, open from `since` hours before now and answered `answered` hours before it (None: still open)."""
    return InboxRecord({**item("p00", f"c{issue}", answered=answered is not None), "issue": issue, "reason": verify_owner.ASK,
                        "blocking": []}, at(since), iso(NOW), None if answered is None else at(answered))


# A run that began 30 h ago and is only building: its engine dying, or its issue read closed, ends it at that event.
BUILDING = {**NEW_EVENTS, LOOSE.run: (entered(30, "building"),)}
A, B = IDS["a"], IDS["b"]
LANDED = dataclasses.replace(SPRINT_SET[A], report=dataclasses.replace(SPRINT_SET[A].report, issues=((10, "landed"),)))
# Each way a past day changes: (name, the record before, the record after), the inputs `summary` takes.
WAYS = (
    ("a late event", {}, {"events": {**NEW_EVENTS, RUNS[2].run: (*NEW_EVENTS[RUNS[2].run], ev("run_continued", 60))}}),
    ("a run claimed by another sprint", {}, {"sprints": {A: _owning(SPRINT_SET[A], (10, "building"), (14, "building")),
                                                          B: _owning(SPRINT_SET[B], (11, "building"), (12, "building"))}}),
    ("a root event", {}, {"roots": {LOOSE.run: [ev("run_done", 20)]}}),
    ("a stated hold", {}, {"sprints": {**SPRINT_SET, A: dataclasses.replace(SPRINT_SET[A], holds=(Hold(PAUSED, at(16), at(15)),))}}),
    ("a merge refusal", {}, {"sprints": {**SPRINT_SET, A: dataclasses.replace(SPRINT_SET[A], holds=(Hold(REFUSED, at(16), None),))}}),
    ("a check answered", {"records": {**RECORDS, "c": _check(10, 18, None)}}, {"records": {**RECORDS, "c": _check(10, 18, 16)}}),
    ("a check handed over to the owner", {"sprints": {**SPRINT_SET, A: LANDED}, "records": {**RECORDS, "c": _check(10, 18, None)}},
     {"sprints": SPRINT_SET}),
    ("an engine that died", {"events": BUILDING}, {"events": BUILDING, "runs": [*RUNS, STOPPED, dataclasses.replace(LOOSE, engine_alive=False)]}),
    ("an issue read closed", {"events": BUILDING}, {"events": BUILDING, "closed": frozenset({LOOSE.run})}),
    ("a manager activity span", {"activity": Fold()}, {"activity": ACTIVITY}),
    ("a colleague wait", {"colleague": {}}, {"colleague": _waits(IDS["b"], 16, 12)}),
)


class HoursKeepLearnsTest(unittest.TestCase):
    def test_each_way_a_past_day_changes_reaches_the_kept_part(self):
        for name, before, after in WAYS:
            with self.subTest(name):
                keep = hours_keep.HoursKeep()
                first = summary(keep=keep, **before)
                self.assertEqual(first, summary(**before), "the first kept pass")
                whole = summary(**{**before, **after})
                self.assertNotEqual(whole[0]["week"], first[0]["week"], "the change reaches a past day of the week")
                self.assertEqual(summary(keep=keep, **{**before, **after}), whole, "the kept summary after the change")


class HoursKeepEditTest(unittest.TestCase):
    def test_a_past_event_edited_in_place_reaches_the_kept_part(self):
        events = {run: tuple(dict(event) for event in found) for run, found in NEW_EVENTS.items()}
        keep = hours_keep.HoursKeep()
        first = summary(events=events, keep=keep)
        events[RUNS[0].run][0]["stage"] = "plan review"  # the same dictionaries, a past stage corrected
        whole = summary(events=events)
        self.assertNotEqual(whole[0]["week"], first[0]["week"], "the edit reaches a past day of the week")
        self.assertEqual(summary(events=events, keep=keep), whole)


if __name__ == "__main__":
    unittest.main()
