"""A project's state on Home (issue 2801, ADR-console-144): the turn readings the console already gives every running sprint,
regrouped into six states. Home has no threshold, wait or limit of its own; it reads the ones already decided.

| reading (`turns.READINGS`)  | Home state                | decided in                                                       |
|-----------------------------|---------------------------|------------------------------------------------------------------|
| `moving`, `moved`           | `on_track`                | ADR-console-050 (CI, commit, release and land-lock waits move), ADR-console-135 (moving a manager on quota is no pause) |
| `owner`                     | `waiting_for_you`         | ADR-console-118 (a card addressed to the reader)                 |
| `colleague`, `lead`, `cards`| `waiting_for_someone_else`| ADR-console-118, the merge refusal, #2401 (a stated wait beside its cards) |
| `paused`, `paused_until`    | `paused`                  | `turns.sprint_turn`: a stated pause or wait, a quota wait until its reset, a usage limit |
| `stuck`                     | `may_be_stuck`            | ADR-console-042: nothing the sprint reads moved for fifteen minutes |
| (a run) `since`             | `may_be_stuck`            | ADR-console-129: a run stopped with its manager for `STOPPED_SINCE_MS` (one day) |
| a missing or failed tracker read, or a `listing_unreadable` fault on the account of a running sprint | `unable_to_confirm` | ADR-console-111 (the readable tracker), the console fault (#2528) |

A sprint that ended has no reading and is left out. Every key of `turns.READINGS` has a state (`READING_STATE`), so a reading
added there without one fails `tests/test_console_home_state.py`. No manager sentence (`status`, `now_text`, `work_text`) is read.

`project_health(project, faults)` gives one active project's `{project_id, name, state, text, counts, sentence}`:

- `unable_to_confirm` is for the whole project, with `counts` empty and `text` "Unable to confirm": never a distribution of what was read.
- Otherwise `counts` holds the number of its running sprints in each state, plus one `may_be_stuck` for each of its runs that reads
  `since` (a run is work of its own), in the fixed order of `STATES`. `text` is "On track" when every one is on track (or none
  is running), else the distribution in that order, as "4 on track · 1 waiting for you · 1 paused".
- The page does not show `waiting_for_you` from here: it counts each project's waiting from the same owner-addressed decisions it
  counts "For you" from (`decisions.order`, less the ones just answered), so the two cannot disagree and an answer clears its wait at once.
  The other counts and the `sentence` are shown as published.
- `state` is the first of `ATTENTION` the project holds (the one that most needs a look), `on_track` with nothing running.
- `sentence` is `STUCK_SENTENCE` naming the project for `may_be_stuck`, else None.

`projects(entries, faults, accounts)` is the view's `home.projects`: `{"active": [project_health ...], "quiet": <n>}`, the quiet projects
counted for All. `derive_view` publishes it on the owner's view only.

`decision_order(items, entries)` is the view's `home.decisions`, `{"order": [<key>, ...], "count": <n>}`: the keys of the
`items` (`inbox.open`, every kind of card) addressed to the owner (`to` null, ADR-console-118; a card addressed to a colleague is
not counted), ordered by, in turn:

1. blocked work first: the item's sprint, or the sprint that builds the item's issue, reads the owner's turn (`turn` owner, `turn_to`
   null) in the project `entries`, or a
   run of the item's project reads `needs you` (`who` "you", ADR-console-127) for the item's issue, or for a check of the daily card;
2. then a stated deadline, the soonest first: `to_owner_at`, else a permission prompt's hold running out (`waiting_since` plus
   `prompt_card.HOLD_SECONDS`); an item with none follows every item with one;
3. then age, the oldest `waiting_since` first, an item with none last; the key settles a tie.
"""
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath

from agent_tools.console import prompt_card, turns

ON_TRACK, WAITING_FOR_YOU, WAITING_FOR_SOMEONE_ELSE = "on_track", "waiting_for_you", "waiting_for_someone_else"
PAUSED, MAY_BE_STUCK, UNABLE_TO_CONFIRM = "paused", "may_be_stuck", "unable_to_confirm"

# The order a distribution reads in, and the words of each state in it.
STATES = (ON_TRACK, WAITING_FOR_YOU, WAITING_FOR_SOMEONE_ELSE, PAUSED, MAY_BE_STUCK)
STATE_WORDS = {ON_TRACK: "on track", WAITING_FOR_YOU: "waiting for you", WAITING_FOR_SOMEONE_ELSE: "waiting for someone else",
               PAUSED: "paused", MAY_BE_STUCK: "may be stuck"}
# The state a project reads when it holds several: the one that most needs a look first.
ATTENTION = (MAY_BE_STUCK, WAITING_FOR_YOU, WAITING_FOR_SOMEONE_ELSE, PAUSED, ON_TRACK)
ON_TRACK_TEXT = "On track"
UNABLE_TEXT = "Unable to confirm"
STUCK_SENTENCE = "{name} may be stuck. Work has stopped progressing."

READING_STATE = {
    "moving": ON_TRACK, "moved": ON_TRACK,
    "owner": WAITING_FOR_YOU,
    "colleague": WAITING_FOR_SOMEONE_ELSE, "lead": WAITING_FOR_SOMEONE_ELSE, "cards": WAITING_FOR_SOMEONE_ELSE,
    "paused": PAUSED, "paused_until": PAUSED,
    "stuck": MAY_BE_STUCK,
}


def reading_of(sprint: Mapping) -> str | None:
    """The key of `turns.READINGS` a sprint entry reads (None for an ended sprint), from its turn, words and addressee."""
    turn, text = sprint.get("turn"), sprint.get("turn_text")
    if turn is None:
        return None
    if turn == turns.MOVING:
        return "moved" if text == turns.MOVED_TEXT else "stuck" if text == turns.STUCK_TEXT else "moving"
    if turn == turns.OWNER:
        return "owner" if sprint.get("turn_to") is None else "colleague"
    if turn == turns.LEAD:
        return "lead"
    if str(text).endswith(turns.CARD_OPEN_SUFFIX):
        return "cards"
    return "paused_until" if text == turns.PAUSED_UNTIL_TEXT else "paused"


def _on_account(fault: Mapping, profile: str | None) -> bool:
    """Whether a listing fault's account label (the profile, a colleague's with its login in brackets) is `profile`."""
    account = fault["account"]
    return profile is not None and (account == profile or account.startswith(f"{profile} ("))


def project_health(project: Mapping, faults: Iterable[Mapping] = (), accounts: Mapping[str, str | None] | None = None) -> dict:
    """The Home state of one project entry of the view, with the console `faults` (the `console_faults` argument).

    `accounts` is the account each sprint's manager runs under now (`manager.live_profile`, issue 2539): after a move the
    record's `manager_profile` still names the first one, so it is the account of a sprint `accounts` does not name."""
    accounts = accounts or {}
    name = PurePosixPath(project["root"]).name or project["project_id"]
    running = [s for s in project["sprints"] if s.get("turn") is not None]
    read = project.get("tracker_read")
    unreadable = [f for f in faults if f["kind"] == "listing_unreadable"]
    unable = (read is None or not read["ok"]
              or any(_on_account(f, accounts[s["sprint_id"]] if s.get("sprint_id") in accounts else s.get("manager_profile"))
                    for f in unreadable for s in running))
    health = {"project_id": project["project_id"], "name": name}
    if unable:
        return {**health, "state": UNABLE_TO_CONFIRM, "text": UNABLE_TEXT, "counts": {}, "sentence": None}
    found = [READING_STATE[reading_of(s)] for s in running]
    found += [MAY_BE_STUCK for run in project["engine_runs"] if run.get("since") is not None]
    counts = {state: found.count(state) for state in STATES if state in found}
    state = next((s for s in ATTENTION if s in counts), ON_TRACK)
    text = ON_TRACK_TEXT if set(counts) <= {ON_TRACK} else " · ".join(f"{n} {STATE_WORDS[s]}" for s, n in counts.items())
    sentence = STUCK_SENTENCE.format(name=name) if state == MAY_BE_STUCK else None
    return {**health, "state": state, "text": text, "counts": counts, "sentence": sentence}


def projects(entries: Iterable[Mapping], faults: Iterable[Mapping] = (), accounts: Mapping[str, str | None] | None = None) -> dict:
    """`home.projects`: the health of each active project among the view's `entries` (a quiet group's projects too), and
    how many are quiet."""
    faults = list(faults)
    every = [p for entry in entries for p in entry.get("projects", (entry,))]
    return {"active": [project_health(p, faults, accounts) for p in every if not p["quiet"]],
            "quiet": sum(1 for p in every if p["quiet"])}


def _instant(text: str | None) -> datetime | None:
    try:
        at = datetime.fromisoformat(text) if text else None
    except ValueError:
        return None
    return at if at is None or at.tzinfo else at.replace(tzinfo=timezone.utc)


def _deadline(item: Mapping) -> datetime | None:
    """The time an item states it needs the owner by: `to_owner_at`, else a permission prompt's hold running out."""
    stated = _instant(item.get("to_owner_at"))
    if stated is not None or item.get("reason") != "permission":
        return stated
    since = _instant(item.get("waiting_since"))
    return None if since is None else since + timedelta(seconds=prompt_card.HOLD_SECONDS)


def decision_order(items: Iterable[Mapping], entries: Iterable[Mapping]) -> dict:
    """`home.decisions`: the keys of the `items` addressed to the owner, blocked work first, then by deadline, then by age."""
    projects = [p for entry in entries for p in entry.get("projects", (entry,)) if "sprints" in p]
    owners = [(p["project_id"], s) for p in projects for s in p["sprints"]
              if s.get("turn") == turns.OWNER and s.get("turn_to") is None]
    held = {s["sprint_id"] for _, s in owners}
    open_issues = {(project, i["issue"]) for project, s in owners for i in s["issues"]}
    needed = {(p["project_id"], run["issue"]) for p in projects for run in p["engine_runs"] if run.get("who") == "you"}

    def blocked(item: Mapping) -> bool:
        look = item.get("look")
        issues = [item.get("issue"), look.get("issue") if isinstance(look, Mapping) else None,
                  *(check.get("issue") for check in item.get("checks", ()) if check.get("to") is None)]
        return item.get("sprint_id") in held or any(
            (item.get("project_id"), issue) in needed | open_issues for issue in issues)

    def rank(item: Mapping) -> tuple:
        deadline, since = _deadline(item), _instant(item.get("waiting_since"))
        return (not blocked(item), deadline is None, deadline or datetime.max.replace(tzinfo=timezone.utc),
                since is None, since or datetime.max.replace(tzinfo=timezone.utc), item["key"])

    mine = sorted((item for item in items if item.get("to") is None), key=rank)
    return {"order": [item["key"] for item in mine], "count": len(mine)}
