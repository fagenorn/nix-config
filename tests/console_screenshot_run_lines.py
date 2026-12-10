"""The `project-run-lines` screenshot (tests/console_screenshots.py): one project's run lines, each kind of who acts on a run (#2453).

The state is `owner/web` with an engine-runs root (`fixture.engine_runs`, `RUNS`) of fourteen runs of open issues, each recording the tracker identity
of `owner/web`: seven stopped at a stop of each kind (`STOP_ISSUES`: the request stop, a contended land, the owner's look at the pictures, a hold, a
close-out, a refused plan and an ineligible issue), one moving (`MOVING_ISSUE`, building) and six done (`DONE_ISSUES`). The stand-in tracker reads all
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
MOVING_ISSUE = FIRST_ISSUE + len(STOPS)
DONE_ISSUES = tuple(range(MOVING_ISSUE + 1, MOVING_ISSUE + 7))
ISSUES = (*STOP_ISSUES.values(), MOVING_ISSUE, *DONE_ISSUES)
# Each run's events as (hours before now, event), the shape `write_lane_runs` takes.
_BUILD = {"event": "step_entered", "stage": "building", "step": "build", "visit": 1}
RUNS = {
    **{STOP_ISSUES[name]: [(5, _BUILD), (4, {"event": "stop_reached", "need": need, "step": "build", "stop": name})]
       for name, need in STOPS},
    MOVING_ISSUE: [(1, _BUILD)],
    **{issue: [(5, {"event": "step_entered", "stage": "closing out", "step": "close", "visit": 1}), (4, {"event": "run_done"})]
       for issue in DONE_ISSUES}}
