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
- Otherwise `counts` holds the number of its running sprints in each state, in the fixed order of `STATES`: a row counts sprints
  only (issue 2837), each once, in the state of its own reading, so its numbers add up to its running sprints. A sprint that reads
  `owner` is one `waiting_for_you`, with a card or without. A run that reads `since` is no unit of its own: it marks as `may_be_stuck`
  the running sprint whose issues include the run's issue, only when that sprint otherwise reads on track (a paused, waiting or owner
  sprint keeps its own state, and a run no running sprint builds marks nothing). `text` is "On track" when every one is on track (or
  none is running), else the distribution in that order, as "4 on track · 1 waiting for you · 1 paused".
- `settled` (default True) is the console's own first complete read since its start (`ConsoleService._home_settled`). While it is False a `stuck`
  reading counts as on track and a run reading `since` marks nothing, so no project is `may_be_stuck` and no stuck sentence is drawn.
- `state` is the first of `ATTENTION` the project holds (the one that most needs a look), `on_track` with nothing running.
- `sentence` is `STUCK_SENTENCE` naming the project for `may_be_stuck`, else None.

`project_health` also publishes `sprints`, `{sprint_id: state}` (issue 2844): every sprint of the project once. A running sprint has the
state of the `found` list `counts` is tallied from (after the `since` marking and the `settled` rule), so the two never differ; an ended
sprint (no turn, in `sprints` or in `finished_sprints`) reads `completed`; an `unable_to_confirm` project reads each running sprint
`unable_to_confirm`. A sprint entry with no `sprint_id` is left out.

`projects(entries, faults, accounts, settled)` is the view's `home.projects`: `{"active": [project_health ...], "quiet": <n>, "all": [...]}`, the quiet projects
counted for All. `all` is every project's `{project_id, name, state}` for the all-projects list: Home's active rows in their order, then the
quiet projects by name, each `on_track` with no work. `derive_view` publishes it on the owner's view only.

`decision_order(items, entries)` is the view's `home.decisions`, the one set of the owner's decisions behind "For you" and behind each
project's "waiting for you" (ADR-console-144): `{"order": [<key>, ...], "waiting": [{"project_id", "sprint_id"}, ...], "count": <n>,
"projects": {<project id>: <n>}, "asked": {<sprint id>: <key>}, "shown": {<key>: {...}}}`. `asked` holds, for each owner-reading sprint with a card, the first card of `order` that is for it (issue 2844: the project view shows that card's question and links to it); a wait is in `waiting` and not in `asked`. It holds each of the `items` (`inbox.open`, every kind of card) addressed to the owner (`to` null,
ADR-console-118; a card addressed to a colleague is not counted) and each running sprint whose turn reads the owner's (`turn` owner,
`turn_to` null) that no such card is for (the card's `sprint_id` is the sprint's, or one of its issues is the sprint's in the
project): that is `waiting`, a wait with no question asked yet. Counts are of questions the owner can answer (issue 2837): `count` is
the number of cards, and `projects` is each project's number of cards; a wait is listed in `waiting` but counted in neither, and the
page draws it as a plain queue line that keeps Home from caught up. A project's row does not read `projects`: it counts sprints, so
the two numbers differ by design (a card is a question, a row counts the sprints in each state). `order` is the cards' keys by, in turn:

A held check that is a command (`is_command_check`, ADR-console-146) is the manager's, not a decision on Home (issue 2837): a sprint entry's
`home_turn` (its turn read again without such checks, published only when it differs) is the reading Home takes for it, so such a sprint
is neither "waiting for you" in its row nor a wait; an owner member of a daily card that is a command is not answerable here, a card none
of whose owner members is answerable leaves `order` and `count`, and a card with some answerable members stays and `shown` maps its key to
`{"checks": [the answerable members' keys], "accept_all": {"members": <`shown_digest` of their pairs>, "count": <n>}}`. `_issues` ignores command members.

1. blocked work first: the item's sprint, or the sprint that builds the item's issue, reads the owner's turn (`turn` owner, `turn_to`
   null) in the project `entries`, or a
   run of the item's project reads `needs you` (`who` "you", ADR-console-127) for the item's issue, or for a check of the daily card;
2. then a stated deadline, the soonest first: `to_owner_at`, else a permission prompt's hold running out (`waiting_since` plus
   `prompt_card.HOLD_SECONDS`); an item with none follows every item with one;
3. then age, the oldest `waiting_since` first, an item with none last; the key settles a tie.
"""
import re
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath

from agent_tools.console import held_checks, prompt_card, turns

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
STUCK_SENTENCE = "{name} may be stuck. Work has stopped progressing."

READING_STATE = {
    "moving": ON_TRACK, "moved": ON_TRACK,
    "owner": WAITING_FOR_YOU,
    "colleague": WAITING_FOR_SOMEONE_ELSE, "lead": WAITING_FOR_SOMEONE_ELSE, "cards": WAITING_FOR_SOMEONE_ELSE,
    "paused": PAUSED, "paused_until": PAUSED,
    "stuck": MAY_BE_STUCK,
}


def reading_of(sprint: Mapping) -> str | None:
    """The key of `turns.READINGS` a sprint entry reads (None for an ended sprint), from its turn, words and addressee. A sprint
    entry carrying `home_turn` (the turn read again without the held checks that are commands, issue 2837) is read from that."""
    sprint = sprint.get("home_turn") or sprint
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


# A path into the repository: at least two segments, starting at no "~", no "/" and no part of a longer word or path.
_REPOSITORY_PATH = re.compile(r"(?<![\w~/.\-])[\w.\-]+(?:/[\w.\-]+)+")
_FLAG = re.compile(r"(?<![\w\-])--[A-Za-z][\w\-]*")
_EXIT_PHRASE = re.compile(r"\bexits?\s+\d+\b", re.IGNORECASE)


def is_command_check(text: str) -> bool:
    """Whether a held check's `text` is a command for the manager and no decision for Home (issue 2837, ADR-console-146): it holds a
    relative path of at least two segments (not starting with `~` or `/`) together with a `--flag` or an `exit N` phrase. A plain
    question that merely mentions a path or a flag is not one."""
    return _REPOSITORY_PATH.search(text) is not None and (_FLAG.search(text) is not None or _EXIT_PHRASE.search(text) is not None)


def check_text(item: Mapping, headline: str) -> str:
    """The text a held check is judged a command by (issue 2837): the criterion's whole text of an owner-review item, which its display `headline`
    has cut paths out of (`inbox.heading_text`), else the `headline`. The view, the service and `_answerable` all judge by this one text."""
    return item.get("criterion_text") or headline


def shown_digest(pairs: Iterable[tuple[str, str | None]]) -> str:
    """The digest of the `(key, version)` pairs Home's Accept all covers on a narrowed card: `held_checks.membership` under a `home:` mark, so a
    digest taken of the whole card (the desk's, or a Home's from before a command check joined) never matches it and is refused `CARD_CHANGED`."""
    return "home:" + held_checks.membership(list(pairs))


def _on_account(fault: Mapping, profile: str | None) -> bool:
    """Whether a listing fault's account label (the profile, a colleague's with its login in brackets) is `profile`."""
    account = fault["account"]
    return profile is not None and (account == profile or account.startswith(f"{profile} ("))


def _name(project: Mapping) -> str:
    return PurePosixPath(project["root"]).name or project["project_id"]


def project_health(project: Mapping, faults: Iterable[Mapping] = (), accounts: Mapping[str, str | None] | None = None,
                   settled: bool = True) -> dict:
    """The Home state of one project entry of the view, with the console `faults` (the `console_faults` argument).

    While `settled` is False (the console has not yet made its first complete read since its start, issue 2837) a sprint reading `stuck`
    counts as on track and a run reading `since` marks nothing, so no project is `may_be_stuck`.

    `accounts` is the account each sprint's manager runs under now (`manager.live_profile`, issue 2539): after a move the
    record's `manager_profile` still names the first one, so it is the account of a sprint `accounts` does not name."""
    accounts = accounts or {}
    name = _name(project)
    running = [s for s in project["sprints"] if s.get("turn") is not None]
    read = project.get("tracker_read")
    unreadable = [f for f in faults if f["kind"] == "listing_unreadable"]
    unable = (read is None or not read["ok"]
              or any(_on_account(f, accounts[s["sprint_id"]] if s.get("sprint_id") in accounts else s.get("manager_profile"))
                    for f in unreadable for s in running))
    health = {"project_id": project["project_id"], "name": name}
    ended = {s["sprint_id"]: COMPLETED for s in [*project["sprints"], *((project.get("finished_sprints") or {}).get("sprints") or ())]
             if s.get("turn") is None and s.get("sprint_id") is not None}
    if unable:
        return {**health, "state": UNABLE_TO_CONFIRM, "text": UNABLE_TEXT, "counts": {}, "sentence": None,
                "sprints": {**{s["sprint_id"]: UNABLE_TO_CONFIRM for s in running if s.get("sprint_id") is not None}, **ended}}
    found = [READING_STATE[reading_of(s)] for s in running]
    if not settled:
        found = [ON_TRACK if state == MAY_BE_STUCK else state for state in found]
    # A run stopped with its manager for over a day marks the on-track running sprint that builds its issue; it is no unit of its own.
    for run in project["engine_runs"] if settled else ():
        if run.get("since") is None:
            continue
        for at, sprint in enumerate(running):
            if found[at] == ON_TRACK and run.get("issue") in {i["issue"] for i in sprint.get("issues", ())}:
                found[at] = MAY_BE_STUCK
    counts = {state: found.count(state) for state in STATES if state in found}
    state = next((s for s in ATTENTION if s in counts), ON_TRACK)
    text = ON_TRACK_TEXT if set(counts) <= {ON_TRACK} else " · ".join(f"{n} {STATE_WORDS[s]}" for s, n in counts.items())
    sentence = STUCK_SENTENCE.format(name=name) if state == MAY_BE_STUCK else None
    sprints = {s["sprint_id"]: found[at] for at, s in enumerate(running) if s.get("sprint_id") is not None}
    return {**health, "state": state, "text": text, "counts": counts, "sentence": sentence, "sprints": {**sprints, **ended}}


def projects(entries: Iterable[Mapping], faults: Iterable[Mapping] = (), accounts: Mapping[str, str | None] | None = None,
             settled: bool = True) -> dict:
    """`home.projects`: the health of each active project among the view's `entries` (a quiet group's projects too), and
    how many are quiet."""
    faults = list(faults)
    every = [p for entry in entries for p in entry.get("projects", (entry,))]
    active = [project_health(p, faults, accounts, settled) for p in every if not p["quiet"]]
    quiet = sorted((p for p in every if p["quiet"]), key=lambda p: _name(p))
    return {"active": active, "quiet": len(quiet),
            "all": [{"project_id": h["project_id"], "name": h["name"], "state": h["state"]} for h in active]
                   + [{"project_id": p["project_id"], "name": _name(p), "state": ON_TRACK} for p in quiet]}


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


def _answerable(check: Mapping) -> bool:
    """Whether a member of a daily card is the owner's to answer on Home: addressed to the owner and no command (ADR-console-146)."""
    return check.get("to") is None and not is_command_check(check_text(check, check.get("headline") or ""))


def _issues(item: Mapping) -> list:
    """The issues a card is for: its own, its look's and each check of a daily card that is the owner's and no command."""
    look = item.get("look")
    return [item.get("issue"), look.get("issue") if isinstance(look, Mapping) else None,
            *(check.get("issue") for check in item.get("checks", ()) if _answerable(check))]


def _on_home(item: Mapping) -> bool:
    """Whether a card is a decision on Home: a daily card whose owner members are all commands is not (a card of no owner member never was)."""
    if item.get("reason") != held_checks.REASON:
        return True
    owners = [check for check in item.get("checks", ()) if check.get("to") is None]
    return not owners or any(_answerable(check) for check in owners)


def _shown(item: Mapping) -> dict | None:
    """What Home draws of a daily card some of whose displayed checks, the owner's or a colleague's, are commands: every check that is no
    command (the card's colleague members stay) and the Accept all of the owner's answerable ones."""
    if item.get("reason") != held_checks.REASON:
        return None
    members = list(item.get("checks", ()))
    owners = [check for check in members if check.get("to") is None]
    answerable = [check for check in owners if _answerable(check)]
    plain = [check for check in members if not is_command_check(check_text(check, check.get("headline") or ""))]
    if not answerable or len(plain) == len(members):
        return None
    return {"checks": [check["key"] for check in plain],
            "accept_all": {"members": shown_digest((check["key"], check.get("version")) for check in answerable),
                           "count": len(answerable)}}


def decision_order(items: Iterable[Mapping], entries: Iterable[Mapping]) -> dict:
    """`home.decisions`: the one set of the owner's decisions, the cards addressed to the owner (blocked work first, then by
    deadline, then by age) and the running sprints that read the owner's turn with no such card, which are listed as waits but counted in neither number."""
    projects = [p for entry in entries for p in entry.get("projects", (entry,)) if "sprints" in p]
    owners = [(p["project_id"], s) for p in projects for s in p["sprints"] if reading_of(s) == "owner"]
    held = {s["sprint_id"] for _, s in owners}
    open_issues = {(project, i["issue"]) for project, s in owners for i in s["issues"]}
    needed = {(p["project_id"], run["issue"]) for p in projects for run in p["engine_runs"] if run.get("who") == "you"}

    def blocked(item: Mapping) -> bool:
        return item.get("sprint_id") in held or any(
            (item.get("project_id"), issue) in needed | open_issues for issue in _issues(item))

    def rank(item: Mapping) -> tuple:
        deadline, since = _deadline(item), _instant(item.get("waiting_since"))
        return (not blocked(item), deadline is None, deadline or datetime.max.replace(tzinfo=timezone.utc),
                since is None, since or datetime.max.replace(tzinfo=timezone.utc), item["key"])

    mine = sorted((item for item in items if item.get("to") is None and _on_home(item)), key=rank)

    def asked(project: str, sprint: Mapping) -> str | None:
        """The key of the first card of `mine` (so the first of `order`) that is for the sprint, None for a wait with no card."""
        issues = {i["issue"] for i in sprint["issues"]}
        return next((item["key"] for item in mine if item.get("sprint_id") == sprint["sprint_id"]
                     or (item.get("project_id") == project and issues.intersection(_issues(item)))), None)

    firsts = {s["sprint_id"]: key for project, s in owners if (key := asked(project, s)) is not None}
    waiting = [{"project_id": project, "sprint_id": s["sprint_id"]} for project, s in owners if s["sprint_id"] not in firsts]
    counts = [item.get("project_id") for item in mine]
    return {"order": [item["key"] for item in mine], "waiting": waiting, "count": len(counts), "asked": firsts,
            "projects": {project: counts.count(project) for project in dict.fromkeys(counts) if project is not None},
            "shown": {item["key"]: narrowed for item in mine if (narrowed := _shown(item)) is not None}}
