"""The hours summary kept over its past days gives the summary the whole way gives (#2750, ADR-console-137)."""
import dataclasses
import unittest
from datetime import timedelta

from agent_tools.console import clock_due, hours_keep
from agent_tools.console.activity import Fold
from agent_tools.console.view import host_time

from .test_console_view_host_time import EVENTS, IDS, NOW, NOW_AT, RECORDS, RUNS, SPRINTS, checks, entered, ev, run_of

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


def summary(now_ms: int = NOW, events=NEW_EVENTS, keep: hours_keep.HoursKeep | None = None) -> tuple[dict | None, int | None]:
    """`host_time` over the fixtures' record, kept when `keep` is given, and the instant its clock comparison is next due."""
    with clock_due.collecting() as due:
        if keep is None:
            found = host_time(SPRINT_SET.values(), RECORDS.values(), NEW_RUNS, events, now_ms, {"p00"}, activity=ACTIVITY,
                              colleague=_waits(IDS["b"], 16, 12))
        else:
            with hours_keep.keeping(keep):
                found = host_time(SPRINT_SET.values(), RECORDS.values(), NEW_RUNS, events, now_ms, {"p00"}, activity=ACTIVITY,
                                  colleague=_waits(IDS["b"], 16, 12))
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

    def test_the_kept_way_gives_the_whole_ways_summary_at_exactly_utc_midnight_and_the_next_day(self):
        keep = hours_keep.HoursKeep()
        for name, when in (("midnight", int(MIDNIGHT.timestamp() * 1000)), ("a minute on", int(MIDNIGHT.timestamp() * 1000) + 60_000),
                           ("the next day", NOW + 24 * HOUR)):
            with self.subTest(name):
                self.assertEqual(summary(when, keep=keep), summary(when))


if __name__ == "__main__":
    unittest.main()
