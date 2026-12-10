"""Where a sprint's minutes went (#1795): each task's window falls in one bucket or stays unplaced, and a sprint is its tasks."""
import unittest
from datetime import datetime, timedelta, timezone

from agent_tools.console import sprint_time as st

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "fast"

START = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
WINDOW = (START, START + timedelta(hours=8))
WINDOW_MINUTES = 480


def at(hours: float) -> str:
    """The ledger time `hours` after the window's start."""
    return (START + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def hm(hours: int, minutes: int = 0) -> str:
    return at(hours + minutes / 60)


def ev(kind: str, when: str, **members) -> dict:
    return {"event": kind, "at": when, **members}


def entered(when: str, stage: str) -> dict:
    return ev("step_entered", when, step=stage.replace(" ", "-"), visit=1, stage=stage)


def stretches(task: st.TaskTime) -> list[tuple[str, str, str]]:
    return [(s.bucket, s.start.strftime("%H:%M"), s.end.strftime("%H:%M")) for s in task.stretches]


def minutes(**buckets: float) -> dict[str, float]:
    return {bucket: buckets.get(bucket.replace("-", "_"), 0) for bucket in st.BUCKETS}


# A fixture task is `(events, inbox, holds, engine_alive)`.
BUILD_REVIEW_CHECKS = ([
    entered(hm(0), "setup"), entered(hm(1), "plan review"), entered(hm(2), "building"),
    ev("wait_started", hm(3), wait="checks", until=None), ev("wait_ended", hm(3, 30), wait="checks"),
    entered(hm(5), "final review"), entered(hm(7), "verifying"), ev("run_done", hm(7, 30)),
], [], [], True)

LOCK_STOP = ([
    entered(hm(0), "building"),
    ev("wait_started", hm(1), wait="lock", until=None), ev("wait_ended", hm(2), wait="lock"),
    ev("stop_reached", hm(3), step="verify", stop="verify", need="owner-decision"),
    ev("run_continued", hm(3, 45)), entered(hm(3, 45), "final review"), ev("run_done", hm(4)),
], [{"waiting_since": hm(2, 50), "answered_at": hm(3, 40)}], [], True)

RETRY = ([
    entered(hm(0), "building"),
    ev("stop_reached", hm(1), step="verify", stop="verify-fix", need="retry"),
    ev("run_continued", hm(2)), entered(hm(2), "building"),
], [], [], True)

REFUSED = st.Hold(st.REFUSED, hm(3, 45), None)  # the sprint's report from 03:45, shown still
LOCK_STOP_AND_REFUSAL = LOCK_STOP[:2] + ([REFUSED], True)
RETRY_AND_REFUSAL = RETRY[:2] + ([REFUSED], True)

USAGE_HOST_PAUSE = ([
    entered(hm(0), "building"),
    ev("wait_started", hm(1), wait="usage-limit", until=hm(3)),
    ev("wait_started", hm(5), wait="host-slot", until=None), ev("wait_ended", hm(6), wait="host-slot"),
], [], [st.Hold(st.PAUSED, hm(7), None)], True)

DEAD_ENGINE = ([
    entered(hm(2), "building"), entered(hm(3), "final review"), ev("result_stored", hm(5)),
], [], [], False)

NOTHING_STOP = ([
    entered(hm(0), "building"),
    ev("stop_reached", hm(6), step="done-check", stop="nothing-left", need="nothing"),
], [], [], True)


def place(task) -> st.TaskTime:
    events, inbox, holds, alive = task
    return st.place_task(events, inbox, holds, alive, WINDOW)


class SprintTimeTest(unittest.TestCase):
    def test_each_minute_of_a_task_falls_in_one_bucket_or_stays_unplaced_and_the_tasks_sum_to_the_sprint(self):
        build = place(BUILD_REVIEW_CHECKS)
        self.assertEqual(stretches(build), [
            ("working-build", "00:00", "01:00"), ("working-review", "01:00", "02:00"),
            ("working-build", "02:00", "03:00"), ("working-checks", "03:00", "03:30"),
            ("working-build", "03:30", "05:00"), ("working-review", "05:00", "07:00"),
            ("working-checks", "07:00", "07:30")])
        self.assertEqual(build.minutes, minutes(working_build=210, working_review=180, working_checks=60))
        self.assertEqual(build.unplaced, 30)

        lock_stop, retry = place(LOCK_STOP_AND_REFUSAL), place(RETRY_AND_REFUSAL)
        self.assertEqual(stretches(lock_stop), [
            ("working-build", "00:00", "01:00"), ("merge-line", "01:00", "02:00"),
            ("working-build", "02:00", "02:50"), ("owner", "02:50", "03:40"), ("idle", "03:40", "03:45"),
            ("lead", "03:45", "04:00")])
        self.assertEqual(lock_stop.minutes, minutes(working_build=110, merge_line=60, owner=50, idle=5, lead=15))
        self.assertEqual(lock_stop.unplaced, 240)
        self.assertEqual(stretches(retry), [
            ("working-build", "00:00", "01:00"), ("idle", "01:00", "02:00"),
            ("working-build", "02:00", "03:45"), ("lead", "03:45", "08:00")])
        self.assertEqual(retry.minutes, minutes(working_build=165, idle=60, lead=255))
        self.assertEqual(retry.unplaced, 0)

        usage, dead, nothing = place(USAGE_HOST_PAUSE), place(DEAD_ENGINE), place(NOTHING_STOP)
        self.assertEqual(stretches(usage), [
            ("working-build", "00:00", "01:00"), ("pause", "01:00", "03:00"),
            ("working-build", "03:00", "05:00"), ("idle", "05:00", "06:00"),
            ("working-build", "06:00", "08:00")])
        self.assertEqual(usage.minutes, minutes(working_build=300, pause=120, idle=60))
        self.assertEqual(usage.unplaced, 0)
        self.assertEqual(stretches(dead), [
            ("working-build", "02:00", "03:00"), ("working-review", "03:00", "05:00"), ("idle", "05:00", "08:00")])
        self.assertEqual(dead.minutes, minutes(working_build=60, working_review=120, idle=180))
        self.assertEqual(dead.unplaced, 120)
        self.assertEqual(stretches(nothing), [("working-build", "00:00", "06:00")])
        self.assertEqual(nothing.minutes, minutes(working_build=360))
        self.assertEqual(nothing.unplaced, 120)

        tasks = [build, lock_stop, retry, usage, dead, nothing]
        for task in tasks:
            self.assertEqual(sum(task.minutes.values()) + task.unplaced, WINDOW_MINUTES)

        sprint_b, unplaced_b, _ = st.sprint_minutes([lock_stop, retry])
        self.assertEqual(sprint_b, minutes(working_build=275, merge_line=60, owner=50, idle=65, lead=270))
        self.assertEqual(unplaced_b, 240)
        sprint_c, unplaced_c, _ = st.sprint_minutes([usage, dead, nothing])
        self.assertEqual(sprint_c, minutes(working_build=720, working_review=120, pause=120, idle=240))
        self.assertEqual(unplaced_c, 240)
        self.assertEqual(st.sprint_minutes([build]), (build.minutes, build.unplaced, build.unknown))

    def test_unknown_counts_only_the_unplaced_minutes_inside_the_tasks_own_span(self):
        gap = ([entered(hm(1), "building"), entered(hm(2), "a stage no bucket names"), entered(hm(4), "final review"),
                ev("run_done", hm(6))], [], [], True)
        task = place(gap)
        self.assertEqual(stretches(task), [("working-build", "01:00", "02:00"), ("working-review", "04:00", "06:00")])
        # 02:00-04:00 lies between two placed stages: unknown. 00:00-01:00 (before the first event) and 06:00-08:00
        # (after run_done) lie outside the task's span: unplaced only.
        self.assertEqual(task.unknown, 120)
        self.assertEqual(task.unplaced, 300)
        self.assertEqual(place(([], [], [], True)).unknown, 0)
        self.assertEqual(place(BUILD_REVIEW_CHECKS).unknown, 0, "the minutes after its run_done are not unknown")
        self.assertEqual(place(DEAD_ENGINE).unknown, 0, "the minutes before its first event are not unknown")
        self.assertEqual(st.sprint_minutes([task, place(gap)])[2], 240)

    def test_a_sprints_lane_takes_the_highest_ranked_bucket_of_its_tasks_each_minute(self):
        lane = st.sprint_lane([place(LOCK_STOP_AND_REFUSAL), place(RETRY_AND_REFUSAL)])
        self.assertEqual([(s.bucket, s.start.strftime("%H:%M"), s.end.strftime("%H:%M")) for s in lane], [
            ("working-build", "00:00", "01:00"), ("merge-line", "01:00", "02:00"),
            ("working-build", "02:00", "02:50"), ("owner", "02:50", "03:40"), ("working-build", "03:40", "03:45"),
            ("lead", "03:45", "08:00")])
        self.assertEqual(st.sprint_lane([place(NOTHING_STOP)]), [
            st.Stretch(st.WORKING_BUILD, START, START + timedelta(hours=6))])
        self.assertEqual(st.sprint_lane([]), [])

    def test_an_active_interval_turns_a_stopped_runs_idle_into_working_and_lane_minutes_count_each_minute_once(self):
        stopped = ([entered(hm(0), "building"), ev("stop_reached", hm(0), step="verify", stop="verify", need="owner-decision")],
                   [], [], True)
        twins = [place(stopped), place(stopped)]
        first_half = [(START, START + timedelta(hours=4))]
        lane = st.sprint_lane(twins, first_half)
        self.assertEqual([(s.bucket, s.start.hour, s.end.hour) for s in lane], [("working-build", 0, 4), ("idle", 4, 8)])
        self.assertEqual(st.lane_minutes(lane), minutes(working_build=240, idle=240),
                         "the uncovered half is idle once, not once for each run")
        self.assertEqual(st.lane_minutes([]), minutes())
        carded = place((stopped[0], [{"waiting_since": hm(2), "answered_at": None}], [], True))
        self.assertEqual([(s.bucket, s.start.hour, s.end.hour) for s in st.sprint_lane([carded], first_half)],
                         [("working-build", 0, 2), ("owner", 2, 8)], "an open owner record wins over the activity")
        paused = place((stopped[0], [], [st.Hold(st.PAUSED, hm(1), None)], True))
        self.assertEqual([(s.bucket, s.start.hour, s.end.hour) for s in st.sprint_lane([paused], first_half)],
                         [("working-build", 0, 1), ("pause", 1, 8)], "a stated hold wins over the activity")
        beyond = [(START + timedelta(hours=6), START + timedelta(hours=10))]
        self.assertEqual([(s.bucket, s.start.hour, s.end.hour) for s in st.sprint_lane([], beyond, WINDOW)],
                         [("working-build", 6, 8)], "the activity fills minutes no task places, clipped to the window")

    def test_a_colleague_wait_takes_its_minutes_from_idle_and_activity_up_to_its_end_or_its_handover(self):
        stopped = ([entered(hm(0), "building"), ev("stop_reached", hm(0), step="verify", stop="verify", need="owner-decision")],
                   [], [], True)
        hour = timedelta(hours=1)
        first_half = [(START, START + 4 * hour)]

        def lane(waits, now, active=(), window=WINDOW):
            intervals = st.colleague_intervals(waits, now)
            task = st.place_task(stopped[0], [], [], True, window)
            return [(s.bucket, (s.start - START) / hour, (s.end - START) / hour)
                    for s in st.sprint_lane([task], active, window, colleague=intervals)]

        self.assertEqual(lane([(START + hour, None)], START + 3 * hour, first_half), [
            ("working-build", 0, 1), ("colleague", 1, 3), ("working-build", 3, 4), ("idle", 4, 8)],
            "an open wait runs to now and beats the activity under it")
        self.assertEqual(lane([(START + 5 * hour, START + 6 * hour)], START + 8 * hour, first_half), [
            ("working-build", 0, 4), ("idle", 4, 5), ("colleague", 5, 6), ("idle", 6, 8)],
            "an answered wait ends at its answer")
        week = (START, START + timedelta(days=4))
        self.assertEqual(lane([(START + hour, None)], START + timedelta(days=4), window=week), [
            ("idle", 0, 1), ("colleague", 1, 73), ("idle", 73, 96)], "an open wait is handed over after three days")
        self.assertEqual(st.colleague_intervals([(START + hour, START + 2 * hour), (START + 3 * hour, START + timedelta(days=9))],
                                                START + timedelta(days=5)),
                         [(START + hour, START + 2 * hour), (START + 3 * hour, START + 3 * hour + timedelta(days=3))],
                         "each wait is cut at the earliest of its end, the handover and now")
        self.assertEqual(st.colleague_intervals([(START + 3 * hour, None)], START + hour), [], "a wait not yet addressed is none")
        handed = st.sprint_lane([st.place_task(stopped[0], [], [], True, week)], (), week,
                                colleague=st.colleague_intervals([(START + hour, None)], START + timedelta(days=4)))
        self.assertEqual(st.lane_minutes(handed), minutes(colleague=72 * 60, idle=24 * 60), "no idle counts under the wait")
        self.assertEqual(st.lane_unknown([st.place_task(stopped[0], [], [], True, week)], handed), 0)
        self.assertEqual(lane([(START, None)], START + 8 * hour, window=WINDOW), [("colleague", 0, 8)])

    def test_a_childs_run_done_does_not_end_the_task_while_the_root_run_goes_on(self):
        root = [entered(hm(0), "building")]
        child = [entered(hm(1), "landing"), ev("run_done", hm(3))]
        family = root + child
        self.assertEqual(stretches(st.place_task(family, [], [], True, WINDOW, root)),
                         [("working-build", "00:00", "01:00"), ("working-checks", "01:00", "08:00")])
        self.assertEqual(stretches(st.place_task(family, [], [], True, WINDOW, root + [ev("run_done", hm(6))])),
                         [("working-build", "00:00", "01:00"), ("working-checks", "01:00", "06:00")])
        self.assertEqual(stretches(st.place_task(family, [], [], True, WINDOW)),
                         [("working-build", "00:00", "01:00"), ("working-checks", "01:00", "03:00")])

    def test_a_stop_with_no_open_card_is_idle_and_a_refusal_and_a_moving_step_outrank_a_stated_hold(self):
        card = [{"waiting_since": hm(1), "answered_at": None}]
        for need in ("owner-decision", "retry"):
            stop = [entered(hm(0), "building"), ev("stop_reached", hm(1), step="verify", stop="verify", need=need)]
            with self.subTest(need=need):
                self.assertEqual(stretches(place((stop, [], [], True))),
                                 [("working-build", "00:00", "01:00"), ("idle", "01:00", "08:00")],
                                 "a stop with no open record is idle, though its engine lives")
                self.assertEqual(stretches(place((stop, card, [], True))),
                                 [("working-build", "00:00", "01:00"), ("owner", "01:00", "08:00")])
        building = [entered(hm(0), "building")]
        refusal = st.Hold(st.REFUSED, hm(4), None)
        self.assertEqual(stretches(place((building, [], [st.Hold(st.PAUSED, hm(2), hm(6)), refusal], True))), [
            ("working-build", "00:00", "04:00"), ("lead", "04:00", "08:00")])
        usage = building + [ev("wait_started", hm(1), wait="usage-limit", until=hm(5))]
        self.assertEqual(stretches(place((usage, [], [refusal], True))), [
            ("working-build", "00:00", "01:00"), ("pause", "01:00", "04:00"), ("lead", "04:00", "08:00")])
        self.assertEqual(stretches(place((building, [], [st.Hold(st.PAUSED, hm(2), hm(6))], True))),
                         [("working-build", "00:00", "08:00")], "a moving step outranks a stated hold")

    def test_a_stop_in_the_awaiting_look_stage_is_owner_only_while_a_card_is_open(self):
        stop = [entered(hm(0), "building"), entered(hm(1), "awaiting look"),
                ev("stop_reached", hm(2), step="look", stop="claim-lost", need="retry")]
        self.assertEqual(stretches(place((stop, [], [], True))),
                         [("working-build", "00:00", "01:00"), ("owner", "01:00", "02:00"), ("idle", "02:00", "08:00")],
                         "the look was waited on until the stop, then no card is open")
        answered = [{"waiting_since": hm(2), "answered_at": hm(3)}]
        self.assertEqual(stretches(place((stop, answered, [], True))),
                         [("working-build", "00:00", "01:00"), ("owner", "01:00", "03:00"), ("idle", "03:00", "08:00")])
        self.assertEqual(stretches(place((stop, [{"waiting_since": hm(2), "answered_at": None}], [], True))),
                         [("working-build", "00:00", "01:00"), ("owner", "01:00", "08:00")])

    def test_a_pause_still_running_keeps_the_deadline_the_window_clips(self):
        stated = place(([entered(hm(0), "building"), ev("result_stored", hm(5))], [],
                        [st.Hold(st.PAUSED, hm(6), hm(11))], False))
        self.assertEqual([(s.bucket, s.start.hour, s.end.hour, s.until) for s in stated.stretches],
                         [("working-build", 0, 5, None), ("idle", 5, 6, None), ("pause", 6, 8, START + timedelta(hours=11))])
        usage = place(([entered(hm(0), "building"), ev("wait_started", hm(5), wait="usage-limit", until=hm(9))], [], [], True))
        self.assertEqual([(s.bucket, s.until) for s in usage.stretches],
                         [("working-build", None), ("pause", START + timedelta(hours=9))])
        self.assertEqual([s.until for s in st.sprint_lane([stated])], [None, None, START + timedelta(hours=11)])


if __name__ == "__main__":
    unittest.main()
