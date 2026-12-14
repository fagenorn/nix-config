"""A project's state on Home (issue 2801, ADR-console-144): what the console already shows on each running sprint's own line, regrouped
into six states. Home has no threshold, wait or limit of its own; it reads the ones already decided, and a sprint has ONE state
(issue 2845), `sprint_state`, taken from the members the view publishes for its line (`state`, `turn`, `turn_text`, `turn_until`, `turn_to`; the owner's `home_line` in their place when held checks or failed checks alone make the sprint wait, a failed check counting as they do, issue 2892):

| the sprint's own line                                     | Home state                | decided in                                                       |
|-----------------------------------------------------------|---------------------------|------------------------------------------------------------------|
| ended (no `turn`)                                         | none, not counted         |                                                                  |
| turn reads `paused_until` and `turn_until` is after `now_ms` | `paused`               | ADR-console-149 (a deliberate pause, on any line; the instant it ends is named to `clock_due`; a run-out or unparsable time, or no time, falls through) |
| `state` quiet (`sprints.QUIET`, "may be stuck")           | `may_be_stuck`            | ADR-console-042: nothing the sprint reads moved for sixty minutes (`sprints.STUCK_AFTER_MS`, issue 2855) |
| `state` waiting (`sprints.WAITING`), `turn_to` null       | `waiting_for_you`         | ADR-console-118 (a card addressed to the reader)                 |
| `state` waiting, `turn_to` a colleague                    | `waiting_for_someone_else`| ADR-console-118                                                  |
| any other state, then its turn reading (`turns.READINGS`):|                           |                                                                  |
| `moving`, `moved`                                         | `on_track`                | ADR-console-050 (CI, commit, release and land-lock waits move), ADR-console-135 (moving a manager on quota is no pause) |
| `owner`                                                   | `waiting_for_you`         | ADR-console-118                                                  |
| `colleague`, `lead`, `cards`                              | `waiting_for_someone_else`| ADR-console-118, the merge refusal, #2401 (a stated wait beside its cards) |
| `paused`, `paused_until`                                  | `paused`                  | `turns.sprint_turn`: a stated pause or wait, a quota wait until its reset, a usage limit |
| on track line, `paused`, `paused_until`, `stuck`          | `on_track`                | ADR-console-144 (issue 2855: an on track line is on track whatever its turn's word is; a pause until a future time is `paused` above, ADR-console-149) |
| `stuck`, on any other line                                | `may_be_stuck`            | ADR-console-042 (a brief being drafted, a closing: the line has no quiet of its own) |
| a missing or failed tracker read, a failed movement read (`movement_failed`), or a `listing_unreadable` fault on the account of a running sprint | `unable_to_confirm` | ADR-console-111 (the readable tracker), ADR-console-144, the console fault (#2528) |

A run reading `since` (ADR-console-129) is no state of a sprint: the run exception is withdrawn (ADR-console-144). Every key of `turns.READINGS`
has a state (`READING_STATE`), so a reading added there without one fails `tests/test_console_home_state.py`. No manager sentence (`status`,
`now_text`, `work_text`) is read.

`project_health(project, faults, accounts, settled, now_ms, reader)` gives one active project's `{project_id, name, state, text, counts, sentence, sprints}`:

- `unable_to_confirm` is for the whole project, with `counts` empty and `text` "Unable to confirm": never a distribution of what was read.
- Otherwise `counts` holds the number of its running sprints in each state, in the fixed order of `STATES`: a row counts sprints
  only (issue 2837), each once, in the state `sprint_state` gives it, so its numbers add up to its running sprints. A sprint on the
  owner's turn is one `waiting_for_you`, with a card or without. `text` is "On track" when every one is on track (or none is running),
  else the distribution in that order, as "4 on track · 1 waiting for you · 1 paused".
- `settled` (default True) is the console's own first complete read since its start (`ConsoleService._home_settled`, issue 2845): a poll round
  has returned and every served project's tracker, runs and sessions have been read once since (a failed read is Unable to confirm and holds no one back). While it is False a sprint
  that reads `may_be_stuck` counts as on track, so no project is `may_be_stuck` and no stuck sentence is drawn.
- `state` is the first of `ATTENTION` the project holds (the one that most needs a look), `on_track` with nothing running.
- `sentence` is `STUCK_SENTENCE` naming the project for `may_be_stuck`, else None.
- `sprints` is `{sprint_id: state}` (issue 2844): every sprint of the project once. A running sprint has the state of the `found` list `counts`
  is tallied from (after the `settled` rule), so the two never differ; an ended sprint (no `turn`, in `sprints` or in `finished_sprints`) reads
  `completed`; an `unable_to_confirm` project reads each running sprint `unable_to_confirm`. A sprint entry with no `sprint_id` is left out.

`projects(entries, faults, accounts, settled, now_ms, reader)` is the view's `home.projects`: `{"active": [project_health ...], "quiet": <n>, "all": [...]}`, the
quiet projects counted for All. `all` is every project's `{project_id, name, state, text}` for the all-projects list: Home's active rows in their order,
then the quiet projects by name, each `on_track`. `text` is Home's own row text (`project_health`'s), or `NO_WORK_TEXT` "No active work" for a project with no running
sprint, quiet or active (issue 2844); the stalled project's `sentence` stays on `project_health` for the project's page. `derive_view` publishes it on the owner's view and on a guest's own `home` (`reader` the guest's login, issue 2894, ADR-console-152), where only the sprints whose `turn_to` is the reader read `waiting_for_you`.

`decision_order(items, entries, now_ms, addressee)` is the view's `home.decisions`, the one set of the owner's decisions behind "For you" and behind each
project's "waiting for you" (ADR-console-144): `{"order": [<key>, ...], "waiting": [{"project_id", "sprint_id"}, ...], "count": <n>,
"projects": {<project id>: <n>}, "asked": {<sprint id>: <key>}}`. `asked` holds, for each owner-reading sprint with a card among the cards that are Home decisions
(a daily card of held checks is none, ADR-console-146, so it is never named), the first card of `order` that is for it (issue 2844: the project view shows that card's question
and opens it); a wait is in `waiting` and not in `asked`. It holds each of the `items` (`inbox.open`, every kind of card but a daily card of held checks and a failed check) addressed to the owner (`to` null,
ADR-console-118; a card addressed to a colleague is not counted) and each running sprint whose `sprint_state` is `waiting_for_you` (its own line, issue 2845: `turn` owner,
`turn_to` null) that no such card is for (the card's `sprint_id` is the sprint's, or one of its issues is the sprint's in the
project): that is `waiting`, a wait with no question asked yet. Counts are of questions the owner can answer (issue 2837): `count` is
the number of cards, and `projects` is each project's number of cards; a wait is listed in `waiting` but counted in neither, and the
page draws it as a plain queue line that keeps Home from caught up. A project's row does not read `projects`: it counts sprints, so
the two numbers differ by design (a card is a question, a row counts the sprints in each state). `order` is the cards' keys by, in turn:

A daily card of held checks (`held_checks.REASON`) is no decision on Home, for the owner and a guest alike (issue 2845, ADR-console-146), and nor is a failed
check (`verify_owner.FAILURE`, issue 2892), `owner_decision` being the one place that says so: it is not featured, not queued and not counted, and the desk and
today's page still list it. It is still a question asked: `asked` counts it (its sprint, and the issue of each owner member, `_issues`), so a sprint whose only
card is a held check or a failed check is no wait.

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

from agent_tools.console import clock_due, held_checks, prompt_card, sprints, turns
from agent_tools.verification import verify_owner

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
COMPLETED = "completed"
NO_WORK_TEXT = "No active work"  # the row text of a project with no running sprint in the all-projects list
STUCK_SENTENCE = "{name} may be stuck. Work has stopped progressing."

READING_STATE = {
    "moving": ON_TRACK, "moved": ON_TRACK,
    "owner": WAITING_FOR_YOU,
    "colleague": WAITING_FOR_SOMEONE_ELSE, "lead": WAITING_FOR_SOMEONE_ELSE, "cards": WAITING_FOR_SOMEONE_ELSE,
    "paused": PAUSED, "paused_until": PAUSED,
    "stuck": MAY_BE_STUCK,  # a line that is not on track (a brief being drafted, a closing) has no quiet of its own: its turn says it
}


def _reading_of(sprint: Mapping, reader: str | None = None) -> str | None:
    """The key of `turns.READINGS` a sprint entry reads (None for an ended sprint), from its turn, words and addressee. `reader` is the login whose Home it is (None: the owner),
    and a turn on the owner is the reader's `owner` reading only when `turn_to` is the reader."""
    turn, text = sprint.get("turn"), sprint.get("turn_text")
    if turn is None:
        return None
    if turn == turns.MOVING:
        return "moved" if text == turns.MOVED_TEXT else "stuck" if text == turns.STUCK_TEXT else "moving"
    if turn == turns.OWNER:
        return "owner" if sprint.get("turn_to") == reader else "colleague"
    if turn == turns.LEAD:
        return "lead"
    if str(text).endswith(turns.CARD_OPEN_SUFFIX):
        return "cards"
    return "paused_until" if text == turns.PAUSED_UNTIL_TEXT else "paused"


def sprint_state(sprint: Mapping, now_ms: int | None = None, reader: str | None = None) -> str | None:
    """The one Home state of a sprint entry, taken from what its own line publishes (issue 2845, ADR-console-144), or from its `home_line`
    when the owner's view published one (the line read again without the owner's held checks and failed checks, issues 2855 and 2892); None for an ended
    sprint (no `turn`). In order: the line reads quiet (`sprints.QUIET`, "may be stuck"), so `MAY_BE_STUCK`; it reads waiting (`sprints.WAITING`),
    so `WAITING_FOR_SOMEONE_ELSE` when `turn_to` names a colleague (ADR-console-118), else `WAITING_FOR_YOU`; any other state takes
    the line's turn reading (`READING_STATE`), except that an on track line whose turn reads paused, paused until or may be stuck is `ON_TRACK` (its own quiet is `sprints.QUIET`).
    Before all of these (ADR-console-149), a turn that reads paused until a time later than `now_ms` is `PAUSED` on any line, and the instant it
    ends is named to `clock_due`; once it has passed, or with a time that is not one, the rules below read the sprint as any other.
    A run, a card or a manager's sentence is no state of a sprint.

    `reader` is the login whose Home it is, None for the owner's (issue 2894): a guest's Home reads the same line with the reader's own turn, so `turn_to` being `reader`
    is `WAITING_FOR_YOU` and any other set `turn_to` (the owner's null one included) is `WAITING_FOR_SOMEONE_ELSE`."""
    sprint = sprint.get("home_line") or sprint
    if sprint.get("turn") is None:
        return None
    until = _instant(sprint.get("turn_until")) if _reading_of(sprint, reader) == "paused_until" else None
    if until is not None:
        # A pause until a time still ahead is deliberate (ADR-console-149): paused on any line, and the view is published again when it ends.
        # With no clock the stated pause stands; a time that has passed or is no time falls through to the rules below.
        at_ms = until.timestamp() * 1000
        if now_ms is None or at_ms > now_ms:
            if now_ms is not None:
                clock_due.flips_at(now_ms, at_ms)
            return PAUSED
    line = sprint.get("state")
    if line == sprints.QUIET:
        return MAY_BE_STUCK
    if line == sprints.WAITING:
        return WAITING_FOR_YOU if sprint.get("turn_to") == reader else WAITING_FOR_SOMEONE_ELSE
    reading = READING_STATE[_reading_of(sprint, reader)]
    return ON_TRACK if line == sprints.ON_TRACK and reading in (PAUSED, MAY_BE_STUCK) else reading


def _on_account(fault: Mapping, profile: str | None) -> bool:
    """Whether a listing fault's account label (the profile, a colleague's with its login in brackets) is `profile`."""
    account = fault["account"]
    return profile is not None and (account == profile or account.startswith(f"{profile} ("))


def _name(project: Mapping) -> str:
    return PurePosixPath(project["root"]).name or project["project_id"]


def project_health(project: Mapping, faults: Iterable[Mapping] = (), accounts: Mapping[str, str | None] | None = None,
                   settled: bool = True, now_ms: int | None = None, reader: str | None = None) -> dict:
    """The Home state of one project entry of the view, with the console `faults` (the `console_faults` argument).

    While `settled` is False (the console has not yet read every served project since its start, issues 2837 and 2845) a sprint reading
    may be stuck counts as on track, so no project is `may_be_stuck`.

    `accounts` is the account each sprint's manager runs under now (`manager.live_profile`, issue 2539): after a move the
    record's `manager_profile` still names the first one, so it is the account of a sprint `accounts` does not name."""
    accounts = accounts or {}
    name = _name(project)
    running = [s for s in project["sprints"] if sprint_state(s, now_ms, reader) is not None]
    read = project.get("tracker_read")
    unreadable = [f for f in faults if f["kind"] == "listing_unreadable"]
    unable = (read is None or not read["ok"] or (project.get("movement_failed", False) and bool(running))
              or any(_on_account(f, accounts[s["sprint_id"]] if s.get("sprint_id") in accounts else s.get("manager_profile"))
                    for f in unreadable for s in running))
    health = {"project_id": project["project_id"], "name": name}
    ended = {s["sprint_id"]: COMPLETED for s in [*project["sprints"], *((project.get("finished_sprints") or {}).get("sprints") or ())]
             if sprint_state(s, now_ms, reader) is None and s.get("sprint_id") is not None}
    if unable:
        return {**health, "state": UNABLE_TO_CONFIRM, "text": UNABLE_TEXT, "counts": {}, "sentence": None,
                "sprints": {**{s["sprint_id"]: UNABLE_TO_CONFIRM for s in running if s.get("sprint_id") is not None}, **ended}}
    found = [sprint_state(s, now_ms, reader) for s in running]
    if not settled:
        found = [ON_TRACK if state == MAY_BE_STUCK else state for state in found]
    counts = {state: found.count(state) for state in STATES if state in found}
    state = next((s for s in ATTENTION if s in counts), ON_TRACK)
    text = ON_TRACK_TEXT if set(counts) <= {ON_TRACK} else " · ".join(f"{n} {STATE_WORDS[s]}" for s, n in counts.items())
    sentence = STUCK_SENTENCE.format(name=name) if state == MAY_BE_STUCK else None
    sprints_ = {s["sprint_id"]: found[at] for at, s in enumerate(running) if s.get("sprint_id") is not None}
    return {**health, "state": state, "text": text, "counts": counts, "sentence": sentence, "sprints": {**sprints_, **ended}}


def projects(entries: Iterable[Mapping], faults: Iterable[Mapping] = (), accounts: Mapping[str, str | None] | None = None,
             settled: bool = True, now_ms: int | None = None, reader: str | None = None) -> dict:
    """`home.projects`: the health of each active project among the view's `entries` (a quiet group's projects too), and
    how many are quiet."""
    faults = list(faults)
    every = [p for entry in entries for p in entry.get("projects", (entry,))]
    pairs = [(p, project_health(p, faults, accounts, settled, now_ms, reader)) for p in every if not p["quiet"]]
    quiet = sorted((p for p in every if p["quiet"]), key=_name)

    def listed(project: Mapping, health: Mapping) -> dict:
        # A project with no running sprint reads "No active work" (an unable one keeps its own words: Home cannot say there is none).
        idle = all(sprint_state(s, now_ms, reader) is None for s in project["sprints"]) and health["text"] != UNABLE_TEXT
        return {**{key: health[key] for key in ("project_id", "name", "state")}, "text": NO_WORK_TEXT if idle else health["text"]}

    return {"active": [health for _, health in pairs], "quiet": len(quiet),
            "all": [listed(p, health) for p, health in pairs]
                   + [{"project_id": p["project_id"], "name": _name(p), "state": ON_TRACK, "text": NO_WORK_TEXT} for p in quiet]}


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


def _issues(item: Mapping) -> list:
    """The issues a card is for: its own, its look's and each owner member of a daily card."""
    look = item.get("look")
    return [item.get("issue"), look.get("issue") if isinstance(look, Mapping) else None,
            *(check.get("issue") for check in item.get("checks", ()) if check.get("to") is None)]


def _sprint_issues(sprint: Mapping) -> set:
    """The issues a sprint entry holds as the view counts its waits: the ones its line shows and the report's `inbox` ones (`movement.issues`)."""
    return {i["issue"] for i in sprint["issues"]} | set(sprint.get("movement", {}).get("issues", ()))


def owner_decision(item: Mapping) -> bool:
    """Whether a card is a decision the owner holds on Home: False for a daily card of held checks (`held_checks.REASON`, issue 2845) and for a failed
    check (`verify_owner.FAILURE`, issue 2892), True for every other card. Neither is featured, queued or counted, and both still ask their sprint."""
    return item.get("reason") not in (held_checks.REASON, verify_owner.FAILURE)


def decision_order(items: Iterable[Mapping], entries: Iterable[Mapping], now_ms: int | None = None, addressee: str | None = None) -> dict:
    """`home.decisions`: the one set of the owner's decisions, the cards addressed to the owner (blocked work first, then by
    deadline, then by age) and the running sprints that read the owner's turn with no such card, which are listed as waits but counted in neither number.
    `addressee` is the login whose Home it is, None for the owner's (issue 2894, ADR-console-152): the cards are those whose `to` is the addressee (a guest's also the owner's, `to` null, of his projects: read-only to him unless `steer`; the sprints they ask are in `asked`), and
    a sprint is a wait when it reads `WAITING_FOR_YOU` for that reader. A card `owner_decision` rejects (a daily card of held checks, issue 2845, or a failed check, issue 2892) is none of them: it is not featured, queued or counted, though it still asks its sprints."""
    projects = [p for entry in entries for p in entry.get("projects", (entry,)) if "sprints" in p]
    owners = [(p["project_id"], s) for p in projects for s in p["sprints"] if sprint_state(s, now_ms, addressee) == WAITING_FOR_YOU]
    # A guest's Home also shows the owner's own cards of his projects (read-only unless he may answer): the sprints that read the owner's turn ask them.
    theirs = [(p["project_id"], s) for p in projects for s in p["sprints"]
              if addressee is not None and sprint_state(s, now_ms) == WAITING_FOR_YOU]
    held = {s["sprint_id"] for _, s in [*owners, *theirs]}
    open_issues = {(project, i["issue"]) for project, s in [*owners, *theirs] for i in s["issues"]}
    needed = {(p["project_id"], run["issue"]) for p in projects for run in p["engine_runs"] if run.get("who") == "you"}

    def blocked(item: Mapping) -> bool:
        return item.get("sprint_id") in held or any(
            (item.get("project_id"), issue) in needed | open_issues for issue in _issues(item))

    def rank(item: Mapping) -> tuple:
        deadline, since = _deadline(item), _instant(item.get("waiting_since"))
        return (not blocked(item), deadline is None, deadline or datetime.max.replace(tzinfo=timezone.utc),
                since is None, since or datetime.max.replace(tzinfo=timezone.utc), item["key"])

    owned = [item for item in items if item.get("to") in (None, addressee)]
    mine = sorted((item for item in owned if owner_decision(item)), key=rank)

    def first(project: str, sprint: Mapping) -> str | None:
        """The key of the first card of `mine` (so the first of `order`) that is for the sprint, None for a sprint no such card is for."""
        issues = _sprint_issues(sprint)
        return next((item["key"] for item in mine if item.get("sprint_id") == sprint["sprint_id"]
                     or (item.get("project_id") == project and issues.intersection(_issues(item)))), None)

    def asked(project: str, sprint: Mapping) -> bool:
        # A daily card of held checks is no decision on Home, but it asks its sprints a question: they are no wait.
        issues = _sprint_issues(sprint)
        return any(item.get("sprint_id") == sprint["sprint_id"]
                   or (item.get("project_id") == project and issues.intersection(_issues(item))) for item in owned)

    waiting = [{"project_id": project, "sprint_id": s["sprint_id"]} for project, s in owners if not asked(project, s)]
    counts = [item.get("project_id") for item in mine]
    firsts = {s["sprint_id"]: key for project, s in [*owners, *theirs] if (key := first(project, s)) is not None}
    return {"order": [item["key"] for item in mine], "waiting": waiting, "count": len(counts), "asked": firsts,
            "projects": {project: counts.count(project) for project in dict.fromkeys(counts) if project is not None}}
