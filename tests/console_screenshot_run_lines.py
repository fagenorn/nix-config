"""The `project-run-lines` screenshot (tests/console_screenshots.py): one project's run lines, each kind of who acts on a run (#2453).

The state is `owner/web` with an engine-runs root (`fixture.engine_runs`, `RUNS`) of seventeen runs of open issues, each recording the tracker identity
of `owner/web`: eight stopped (`STOP_ISSUES`: the request stop, a contended land, the owner's look at the pictures, a hold, a close-out, a refused plan and
an ineligible issue; and `UNCARDED_ISSUE`, a second run stopped for the owner's look), one moving (`MOVING_ISSUE`, building), six done
(`DONE_ISSUES`), and two for #2603: `STALE_ISSUE`, a run stopped with its manager since four days ago (it reads "stopped, with its manager, since"
and a day), and `UNREAD_ISSUE`, a run stopped with its manager four hours ago whose answer no step took up (its unread words end its line). The
hold stop of `STOP_ISSUES` is the run stopped today, four hours ago, which reads "its manager is working on it". The seed gives the first look run (`CARDED_ISSUE`) an open card, a check on its issue, and the second none: the first reads
needs you and the second its manager is working on it (#2453). The stand-in tracker reads all
of those issues open (`ISSUES`, `console_screenshot_stand_ins`), so the console draws a line for each on the project's run line.

The shot is taken at 1440 and 390 px (`WIDTHS`, whatever `--widths` says when it is left to its default). A base console draws each stopped run as
"stopped at <stop>, <need>" and each done run on its own, which is the before picture; the branch's console names who acts and folds the done runs
behind one count line.

This module imports only the standard library, so the screenshots can run it beside the base commit's `python/`.
"""
STATE = "project-run-lines"
WIDTHS = (1440, 390)
# The stops, in the order their issues are numbered from `FIRST_ISSUE`, each with the need the ledger records for it.
STOPS = (("stopped-by-request", "retry"), ("land-contended", "retry"), ("awaiting-look", "owner-look"), ("hold", "owner-decision"),
         ("close-out", "owner-decision"), ("plan-refused", "owner-decision"), ("ineligible", "owner-decision"))
FIRST_ISSUE = 101
STOP_ISSUES = {name: FIRST_ISSUE + n for n, (name, _) in enumerate(STOPS)}
CARDED_ISSUE = STOP_ISSUES["awaiting-look"]
UNCARDED_ISSUE = FIRST_ISSUE + len(STOPS)
MOVING_ISSUE = UNCARDED_ISSUE + 1
DONE_ISSUES = tuple(range(MOVING_ISSUE + 1, MOVING_ISSUE + 7))
STALE_ISSUE = DONE_ISSUES[-1] + 1
UNREAD_ISSUE = STALE_ISSUE + 1
ISSUES = (*STOP_ISSUES.values(), UNCARDED_ISSUE, MOVING_ISSUE, *DONE_ISSUES, STALE_ISSUE, UNREAD_ISSUE)
# Each run's events as (hours before now, event), the shape `write_lane_runs` takes.
_BUILD = {"event": "step_entered", "stage": "building", "step": "build", "visit": 1}
RUNS = {
    **{STOP_ISSUES[name]: [(5, _BUILD), (4, {"event": "stop_reached", "need": need, "step": "build", "stop": name})]
       for name, need in STOPS},
    UNCARDED_ISSUE: [(5, _BUILD), (4, {"event": "stop_reached", "need": "owner-look", "step": "build", "stop": "awaiting-look"})],
    MOVING_ISSUE: [(1, _BUILD)],
    STALE_ISSUE: [(100, _BUILD), (96, {"event": "stop_reached", "need": "owner-decision", "step": "build", "stop": "hold"})],
    UNREAD_ISSUE: [(5, _BUILD), (4, {"event": "stop_reached", "need": "owner-decision", "step": "build", "stop": "hold"}),
                   (3, {"event": "answer_unread", "stop": "hold"})],
    **{issue: [(5, {"event": "step_entered", "stage": "closing out", "step": "close", "visit": 1}), (4, {"event": "run_done"})]
       for issue in DONE_ISSUES}}
