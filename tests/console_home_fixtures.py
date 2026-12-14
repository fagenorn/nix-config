"""The fixture views Home's browser tests load (issue 2801): each is `derive_view` over fixture sprints, so the page reads
what the console derives; the cards of the decision frames are the page tests' own builders (`question`) and the
view tests' own items, and their published order is `home.decision_order` over them. Each fixture is added by the first test
that draws it.

`home_page_text()` is the page the service serves at `/`: `page.html` with its layout meta set to home and the token slot filled,
which a test serves from a route-fulfilled `http://console.test/` (the page the browser tier loads without a service).
"""
import dataclasses

from agent_tools.console import project_question, service
from agent_tools.console.sprints import MESSAGE_RUN_STOPPED, MESSAGE_TEXT, LiveFault, Manager, Message
from agent_tools.console.view import InboxRecord, ReadState, derive_view

from .test_console_page import ask, look_of, question, thread
from .test_console_view import (
    ADOPTION_ITEM, APPLY_ITEM, ASK_A, MIN, R, RELEASE_ITEM, RETRY_ITEM, T0, first_screen_view, item as base_item, iso, open_item,
    out, permission_item, register_item, reported, session, started, state)


def home_page_text() -> str:
    """The page served at `/` (read when a test serves it, so a tree with no Home fails that test, not the collection)."""
    return service.HOME_PAGE.replace(b"__CONSOLE_TOKEN__", b"test-token").decode("utf-8")


def work_page_text() -> str:
    """The page served at `/work`: the desk, `page.html` with its layout meta left at desk and the token slot filled."""
    return service.PAGE.replace(b"__CONSOLE_TOKEN__", b"test-token").decode("utf-8")


NOW = R + 10 * MIN  # under ADR-console-042's fifteen minutes, so every sprint below moved a moment ago
READ = ReadState(True, "2026-11-12T10:19:00.000000+00:00")
# Three projects with work, each held by one sprint whose manager moved a moment ago: (project id, folder name, sprint id).
HEALTHY = (("p00", "nix-config", "a" * 16), ("p01", "jarbird", "b" * 16), ("p02", "nodo", "c" * 16))


def healthy_project(project_id: str, folder: str, sprint_id: str, seq: int):
    """The project state, its running sprint and its idle manager session."""
    name = f"{project_id} sprint {sprint_id}"
    running = reported(dataclasses.replace(
        started(sprint_id), project_id=project_id, manager=Manager("started", T0, "work", name)), R)
    project = dataclasses.replace(state(project_id, seq, work=1), root=f"/srv/{folder}")
    return project, running, session(f"s{seq}", "idle", repo=f"/srv/{folder}", seq=seq, name=name)


def home_caught_up() -> dict:
    """Three healthy projects: no card is open and every one reads On track."""
    made = [healthy_project(*each, seq) for seq, each in enumerate(HEALTHY, 1)]
    return derive_view([project for project, _, _ in made], sprints={s.sprint_id: s for _, s, _ in made}, now_ms=NOW,
                       sessions=[session for _, _, session in made], health={p: READ for p, _, _ in HEALTHY})


# The reviewed workload (issue 2801, the Look section): five projects, three with work. nix-config holds seven sprints, four on
# track, one waiting for the owner, one paused and one done; Jarbird and Nodo hold one each, Nodo's waiting for the owner.
FOLDERS = (("p00", "nix-config"), ("p01", "jarbird"), ("p02", "nodo"), ("p03", "arcwave"), ("p04", "engine-fixture"))
STATUS = {"going": "The importer's first two slices are building and the third waits for review.",
          "paused": "Paused until the account's allowance returns.",
          "asking": "A question about the next step is waiting for you.",
          "done": "Every slice landed and the closing report is written."}
LOOK_SPRINT, NODO_SPRINT = "e" * 16, "n" * 16
PAUSED_PROFILE = "reserve"  # the account of the paused sprints' managers; the views below read it out of quota
LOOK_ISSUE, NODO_ISSUE = 41, 60


def running_sprint(project_id: str, folder: str, sprint_id: str, seq: int, issue: int, mode: str, reported_at: int = R):
    """A sprint of `project_id` and its idle manager session; `mode` is `going`, `asking`, `paused` or `done`, and its manager last reported at `reported_at`."""
    name = f"{folder} sprint {sprint_id[:4]}"
    # A paused sprint is a genuine pause, its manager's account out of quota: its turn reads paused until the reset, which Home counts paused whatever its line reads (ADR-console-149).
    profile = PAUSED_PROFILE if mode == "paused" else "work"
    sprint = dataclasses.replace(started(sprint_id), project_id=project_id, manager=Manager("started", T0, profile, name))
    sprint = reported(sprint, reported_at, issues=((issue, "building"),), status=STATUS[mode])
    if mode == "done":
        sprint = dataclasses.replace(sprint, stopped_at=iso(R + MIN))
    return sprint, session(f"s{seq}", "idle", repo=f"/srv/{folder}", seq=seq, name=name)


def reviewed_workload(checks: dict | None = None) -> dict:
    """The five projects over their eleven sprints, with no card yet; `checks` are records of checks that need a person."""
    folders = dict(FOLDERS)
    modes = (("p00", "a" * 16, 100, "going"), ("p00", "b" * 16, 101, "going"), ("p00", "c" * 16, 102, "going"),
             ("p00", "d" * 16, 103, "going"), ("p00", LOOK_SPRINT, LOOK_ISSUE, "asking"), ("p00", "f" * 16, 105, "paused"),
             ("p00", "g" * 16, 106, "done"), ("p01", "h" * 16, 70, "going"), ("p02", NODO_SPRINT, NODO_ISSUE, "asking"))
    made = [(each[1], *running_sprint(each[0], folders[each[0]], each[1], seq, each[2], each[3]))
            for seq, each in enumerate(modes, 1)]
    projects = [dataclasses.replace(state(pid, seq, work={"p00": 7, "p01": 1, "p02": 1}.get(pid, 0)), root=f"/srv/{folder}")
                for seq, (pid, folder) in enumerate(FOLDERS, 1)]
    records = {("p00", "look"): open_item("p00", "look", LOOK_ISSUE), ("p02", "buy"): open_item("p02", "buy", NODO_ISSUE),
               **(checks or {})}
    return derive_view(projects, records, sprints={sid: sprint for sid, sprint, _ in made}, now_ms=NOW,
                       sessions=[session for _, _, session in made], health={pid: READ for pid, _ in FOLDERS},
                       capacity=out(PAUSED_PROFILE))


def with_cards(view: dict, cards: list) -> dict:
    """`view` holding `cards` as its open decisions, with the one set of decisions the console publishes for them and the projects'
    states, which count sprints and read nothing of it."""
    from agent_tools.console import home  # imported here: a tree with no `home` module fails the test that draws Home, not the collection
    decisions = home.decision_order(cards, view["entries"])
    return {**view, "inbox": {**view["inbox"], "open": cards},
            "home": {**view["home"], "projects": home.projects(view["entries"], ()), "decisions": decisions}}


def purchase_question() -> dict:
    """The renewal is a consequential card (issue 2837): it opens with nothing chosen and names its recommendation only by the badge."""
    asked = question(0, "Renew nodo.example for $48 a year?", ["Renew for $48", "Not this month"],
                     "Renew for $48", key=f"question/{NODO_SPRINT}/{NODO_ISSUE}/0", project_id="p02", sprint_id=NODO_SPRINT,
                     title="Renew the Nodo domain", blocks="the renewal slice", issue=NODO_ISSUE, consequential=True,
                     context="The registration ends on 3 January. If you choose Not this month, nodo.example stops loading that day "
                             "and the registrar keeps the name for 30 days before it can be taken.",
                     waiting_since=iso(NOW - 5 * 60 * MIN))
    asked["questions"] = [{**asked["questions"][0], "badge_index": 0, "recommended": None, "recommended_index": None}]
    return asked


LONG_QUESTION = ("Does the new invoice list keep the customer name, the amount due and the date it is due in view when a person on a "
                 "small phone scrolls down through more than forty invoices in one long sitting, today?")  # 200 characters, one sentence
SHORT_QUESTION = "Does the empty invoices list tell a new customer what to do?"  # 60 characters


def long_question(text: str) -> dict:
    """A plain question card of Nodo's, asking `text`, with no context of its own: the text's length is what a test varies."""
    return question(0, text, ["Yes", "No"], "Yes", key=f"question/{NODO_SPRINT}/{NODO_ISSUE}/0", project_id="p02", sprint_id=NODO_SPRINT,
                    title="Check the invoice list", blocks="the invoice slice", issue=NODO_ISSUE, waiting_since=iso(NOW - 5 * 60 * MIN))


def home_long_question() -> dict:
    """The reviewed workload with one decision, a question of 200 characters."""
    return with_cards(reviewed_workload(), [long_question(LONG_QUESTION)])


def home_short_question() -> dict:
    """The reviewed workload with one decision, a question of 60 characters."""
    return with_cards(reviewed_workload(), [long_question(SHORT_QUESTION)])


def repeated_look() -> dict:
    options = ["approve", "approve with one fix", "ask for changes"]
    asked = question(0, "Does the settings page look right now?", options, "approve", key=f"question/{LOOK_SPRINT}/{LOOK_ISSUE}/0",
                     project_id="p00", sprint_id=LOOK_SPRINT, title="Redo the settings page", blocks="the merge of the settings page",
                     issue=LOOK_ISSUE, look=look_of("open", None), waiting_since=iso(NOW - 4 * 60 * MIN),
                     context="This is the second time the pictures were taken; the first set showed the old header.")
    asked["questions"] = [{**asked["questions"][0], "needs_words_index": [1, 2]}]
    return asked


# The daily card of nix-config holds two checks and Jarbird's one: the real card holds several checks of one project.
CHECK_QUESTIONS = (("p00", 102, "Is the invoice list easy to read?"), ("p00", 103, "Does the empty invoice list say what to do next?"),
                   ("p01", 70, "Is the export button easy to find?"))


def held_checks() -> list:
    """The cards of two manual checks as `derive_view` builds them: one daily card for each project that holds one, never one card
    for each check (`held_checks.daily_cards`), so the reviewed workload's two checks are two cards, one in each of two projects, which Home does not count (issue 2845)."""
    records = {}
    for n, (project, issue, text) in enumerate(CHECK_QUESTIONS):
        ready = iso(NOW - (3 - n) * 60 * MIN)
        key = f"{project}/manual-check/{issue}"
        item = {**base_item(project, key), "issue": issue, "version": f"v{issue}", "reason": "verify-ask", "kind": "manual-check",
                "question": text, "answers": ["passed", "failed", "note"]}
        records[(project, key)] = InboxRecord(item, ready, ready, None, ready)
    return [item for item in reviewed_workload(records)["inbox"]["open"] if item["reason"] == "held_checks"]


def home_reviewed() -> dict:
    """The reviewed workload with its two decisions, the Nodo purchase question and the repeated look, beside two daily cards of held checks
    that the desk lists and Home does not: no daily card of held checks is a decision on Home (issue 2845)."""
    return with_cards(reviewed_workload(), [*held_checks(), repeated_look(), purchase_question()])


def home_one() -> dict:
    """The reviewed workload with one decision."""
    return with_cards(reviewed_workload(), [purchase_question()])


def every_kind() -> list:
    """One card of every kind the fixtures can build, in an order whose first is not the one Home features."""
    brief_view, _ = first_screen_view()
    drawn = {item["reason"]: item for item in brief_view["inbox"]["open"]}
    return [drawn["brief"], drawn["manager"], drawn["progress"], permission_item(), ADOPTION_ITEM, RELEASE_ITEM,
            register_item(0, ASK_A), RETRY_ITEM, APPLY_ITEM, repeated_look(), purchase_question()]


def home_every_kind() -> dict:
    """The reviewed workload with a card of every kind the fixtures can build."""
    return with_cards(reviewed_workload(), every_kind())


STUCK_NOW = R + 70 * MIN  # past ADR-console-042's sixty minutes (`sprints.STUCK_AFTER_MS`) since the sprints last reported
UNREAD = ReadState(False, "2026-11-12T10:19:00.000000+00:00")


def home_stuck() -> dict:
    """Three projects: nix-config's sprint is quiet past sixty minutes, jarbird's is paused, and nodo's tracker read failed."""
    folders = dict(FOLDERS)
    # A sprint's line reads quiet past sixty minutes whatever its turn (issue 2845): the paused sprint reported a moment ago, so it reads paused.
    made = [(pid, *running_sprint(pid, folders[pid], sid, seq, issue, mode, at))
            for seq, (pid, sid, issue, mode, at) in enumerate((("p00", "a" * 16, 100, "going", R), ("p01", "h" * 16, 70, "paused", STUCK_NOW - MIN),
                                                               ("p02", NODO_SPRINT, NODO_ISSUE, "going", R)), 1)]
    projects = [dataclasses.replace(state(pid, seq, work=1), root=f"/srv/{folders[pid]}") for seq, (pid, _, _) in enumerate(made, 1)]
    return derive_view(projects, sprints={sprint.sprint_id: sprint for _, sprint, _ in made}, now_ms=STUCK_NOW,
                       sessions=[session for _, _, session in made],
                       health={"p00": READ, "p01": READ, "p02": UNREAD}, capacity=out(PAUSED_PROFILE))


def _published(sprint_id: str, state: str, state_text: str, turn: str, turn_text: str, issues: tuple, turn_to: str | None = None) -> dict:
    """A sprint entry as the view publishes it, with only the members Home reads: its line (`state`, `state_text`), its turn and its issues."""
    return {"sprint_id": sprint_id, "state": state, "state_text": state_text, "turn": turn, "turn_text": turn_text, "turn_to": turn_to,
            "issues": [{"issue": issue} for issue in issues], "manager_profile": "work"}


def live_reading() -> list:
    """The live reading of Home's table (issue 2845): seven published sprint entries in three projects, and the lines each sprint shows.
    The turn alone gives nix-config two paused, jarbird paused and nodocom waiting for someone else, and the two engine runs reading `since`
    (issues 2837 and 2801) mark the three moving sprints that carry those issues, so the turn and the runs read nix-config
    '2 paused · 3 may be stuck'; the lines give '3 on track · 2 may be stuck', jarbird 1 may be stuck and nodocom
    1 waiting for you."""
    quiet = ("quiet", "quiet for 25 min \u2014 may be stuck", "paused", "paused")
    sprints = {"p00": [_published("n1", "on_track", "on track", "moving", "moving on its own", (2837, 2801)),
                       _published("n3", "on_track", "on track", "moving", "moving on its own", (2837,)),
                       _published("n4", "on_track", "on track", "moving", "moving on its own", (2801,)),
                       _published("n5", *quiet, (2701,)), _published("n6", *quiet, (2702,))],
               "p01": [_published("j1", *quiet, (310,))],
               "p02": [_published("o1", "waiting", "waiting on you (2)", "paused", "2 cards open", (60,))]}
    since = "2026-11-20T10:00:00Z"
    runs = {"p00": [{"issue": 2837, "since": since}, {"issue": 2801, "since": since}], "p01": [], "p02": []}
    return [{"project_id": pid, "root": f"/srv/{folder}", "quiet": False, "sprints": sprints[pid], "engine_runs": runs[pid],
             "tracker_read": {"ok": True, "read_at": "t", "began_at": None}}
            for pid, folder in (("p00", "nix-config"), ("p01", "jarbird"), ("p02", "nodocom"))]


MIXED_NOW = R + 70 * MIN  # past ADR-console-042's sixty minutes since the quiet sprint last reported at R, so its line reads may be stuck (issue 2855)
MIXED_SPRINTS = (("a" * 16, 100, "going"), ("b" * 16, 101, "going"), (LOOK_SPRINT, LOOK_ISSUE, "asking"), ("s" * 16, 103, "quiet"),
                 ("c" * 16, 104, "wait"), ("f" * 16, 105, "paused"), ("g" * 16, 106, "done"))
MIXED_TITLES = {"a" * 16: "Import the invoices", "b" * 16: "Resume after a crash", LOOK_SPRINT: "Redo the settings page",
                "s" * 16: "Speed up the export", "c" * 16: "Review the new login", "f" * 16: "Move the billing page", "g" * 16: "Fix the empty list"}


def project_mixed(**extra) -> dict:
    """nix-config holding a sprint in each state a running project shows but waiting for someone else and unable to confirm: two on track, two
    waiting for the owner (one asks its card's question, one has no card yet), one that has stopped progressing and one paused, and one
    ended sprint, each titled; arcwave has no work. `extra` is what `derive_view` is also given (its deliveries and their issue titles)."""
    made, records = [], {("p00", "look"): open_item("p00", "look", LOOK_ISSUE)}
    for seq, (sid, issue, mode) in enumerate(MIXED_SPRINTS, 1):
        # A paused sprint is a quota pause (its manager's account is out, `capacity` below): its turn reads paused until the reset, which Home counts paused whatever its line reads (ADR-console-149).
        sprint, held = running_sprint("p00", "nix-config", sid, seq, issue, "going" if mode in ("quiet", "wait") else mode)
        at = R if mode == "quiet" else MIXED_NOW - MIN
        sprint = reported(sprint, at, issues=((issue, "building"),), status=STATUS[{"quiet": "going", "wait": "asking"}.get(mode, mode)])
        if mode == "wait":
            records[("p00", "wait")] = open_item("p00", "wait", issue)
        sprint = dataclasses.replace(sprint, brief=dataclasses.replace(sprint.brief, parts={**sprint.brief.parts, "title": MIXED_TITLES[sid]}))
        made.append((sid, sprint, held))
    projects = [dataclasses.replace(state("p00", 1, work=len(made)), root="/srv/nix-config"),
                dataclasses.replace(state("p01", 2), root="/srv/arcwave")]
    view = derive_view(projects, records, sprints={sid: sprint for sid, sprint, _ in made}, now_ms=MIXED_NOW,
                       sessions=[run for _, _, run in made], health={"p00": READ, "p01": READ},
                       **{"capacity": out(PAUSED_PROFILE), **extra})
    return with_cards(view, [repeated_look()])


DAY = 24 * 60 * MIN
HISTORY_OUTCOMES = {n: f"Outcome {n}" for n in range(1, 8)}  # finished sprint n ended n days before the run began, so sprint 1 is the newest


def project_history() -> dict:
    """`project_mixed` whose nix-config also holds seven finished sprints (so `home.outcomes` keeps its five newest), three question threads and
    three messages to the managers, six conversations in all at 1, 2, 5, 10, 30 and 48 hours before the view, of which `home.conversations`
    keeps the five newest (the fixture publishes the member as the owner's view does, ADR-console-149); arcwave holds none."""
    view = project_mixed()
    ago = lambda hours: iso(MIXED_NOW - hours * 60 * MIN)  # noqa: E731
    threads = [thread(ask(id=f"t{n}", question=f"What did the import do {n}?", asked_at=ago(hours), state="answered", state_text="Answered",
                          answered_at=ago(hours), answer="It imported them."))
               for n, hours in ((1, 2), (2, 5), (3, 30))]
    message = lambda n, hours: {"id": f"m{n}", "kind": "text", "version": 1, "text": f"Please check the totals {n}", "at": ago(hours),  # noqa: E731
                                "state": "picked_up", "state_text": "picked up", "state_until": None, "action_text": None, "read_at": ago(hours),
                                "reply": None, "reply_at": None, "words": None, "new": False, "by": None, "question": None}
    for entry in view["entries"]:
        if entry["project_id"] == "p00":
            entry["questions"] = {"label": "Questions", "count": len(threads), "threads": threads}
            entry["sprints"][0]["messages"] = [message(3, 48), message(1, 1)]
            entry["sprints"][1]["messages"] = [message(2, 10)]
    view["home"]["outcomes"]["p00"] = [{"kind": "sprint", "text": text, "at": iso(R - n * DAY)} for n, text in list(HISTORY_OUTCOMES.items())[:5]]
    first, second = view["entries"][0]["sprints"][:2]
    view["home"]["conversations"]["p00"] = [
        {"kind": "message", "subject": "Please check the totals 1", "at": ago(1), "sprint_id": first["sprint_id"]},
        {"kind": "thread", "subject": "What did the import do 1?", "at": ago(2), "thread_id": "t1"},
        {"kind": "thread", "subject": "What did the import do 2?", "at": ago(5), "thread_id": "t2"},
        {"kind": "message", "subject": "Please check the totals 2", "at": ago(10), "sprint_id": second["sprint_id"]},
        {"kind": "thread", "subject": "What did the import do 3?", "at": ago(30), "thread_id": "t3"}]
    return view


# The reviewed project (issue 2865, AC5): nix-config holds one owner Ask thread, two messages the lead posted with no typed mark and one
# console message to the manager (low allowance), and nothing else. The owner-typed case is added by the test that needs it.
REVIEW_QUESTION = ("Does the invoice list keep the customer name and the amount due in view on a phone? "
                   "Please look at it before the release goes out.")
REVIEW_SUBJECT = "Does the invoice list keep the customer name and the amount due in view on a phone?"


# The sprint's question (issue 2865, AC2): 140 characters in one sentence, over the 90 at which Home cuts a heading, and a context of two sentences.
REVIEW_ASK = "Does the invoice list still truly show the customer name and the amount due on a small phone when a person scrolls on through it all, today?"
REVIEW_CONTEXT_FIRST = "The list was rebuilt this week to fit the narrow screens."
REVIEW_CONTEXT = REVIEW_CONTEXT_FIRST + " The pictures of the phone were taken after the last slice landed."


# The reviewed project's other sprints (issue 2865, AC1 and AC3): one paused until a time ahead on a line quiet for over an hour, one whose update is
# 120 characters in one sentence, one whose update is two sentences, and one finished. `REVIEW_NOW` is past the sixty minutes of `sprints.STUCK_AFTER_MS`.
REVIEW_NOW = R + 70 * MIN
REVIEW_PAUSED, REVIEW_LONG, REVIEW_TWO, REVIEW_DONE = "p" * 16, "l" * 16, "w" * 16, "d" * 16
REVIEW_LONG_UPDATE = "This importer reads each invoice, checks every total against its order and files the odd ones for a person to read next."
REVIEW_TWO_UPDATE = "The importer is building. The third slice waits for review."
REVIEW_TITLES = {"a" * 16: "Check the invoice list", REVIEW_PAUSED: "Move the billing page", REVIEW_LONG: "Import the invoices",
                 REVIEW_TWO: "Resume after a crash", REVIEW_DONE: "Fix the empty list"}
REVIEW_FAULT_OBSERVED = "the invoice list shows no amount due on a phone"
assert len(REVIEW_LONG_UPDATE) == 120 and len(REVIEW_TWO_UPDATE) <= 100


def project_reviewed() -> dict:
    """One sprint of nix-config waiting for the owner on a 140-character question, holding the AC5 inputs (`home.conversations` lists the thread alone),
    and beside it a sprint paused until a time ahead on a quiet line, a sprint with a 120-character update, one with a two-sentence update and a finished one."""
    running, held = running_sprint("p00", "nix-config", "a" * 16, 1, LOOK_ISSUE, "asking", REVIEW_NOW - MIN)
    said = lambda n, kind, text, **extra: Message(n, kind, iso(R + n * MIN), None, text, read_at=iso(R + n * MIN), **extra)  # noqa: E731
    running = dataclasses.replace(running, messages=(
        said(1, MESSAGE_TEXT, "Slice one is ready for review"), said(2, MESSAGE_TEXT, "Slice two is building"),
        said(3, MESSAGE_RUN_STOPPED, "Your allowance is low", low_allowance="k1")))
    made = [(running.sprint_id, running, held)]
    for seq, (sid, issue, mode, status, at) in enumerate((
            (REVIEW_PAUSED, 105, "going", "Waiting for the build to finish.", R),
            (REVIEW_LONG, 100, "going", REVIEW_LONG_UPDATE, REVIEW_NOW - MIN),
            (REVIEW_TWO, 101, "going", REVIEW_TWO_UPDATE, REVIEW_NOW - MIN),
            (REVIEW_DONE, 106, "done", STATUS["done"], REVIEW_NOW - MIN)), 2):
        sprint, other = running_sprint("p00", "nix-config", sid, seq, issue, mode, at)
        sprint = reported(sprint, at, issues=((issue, "building"),), status=status)
        if sid == REVIEW_DONE:  # ended more than a day before the view, so it is a finished sprint and an outcome
            sprint = dataclasses.replace(sprint, stopped_at=iso(REVIEW_NOW - 2 * DAY))
        if sid == REVIEW_PAUSED:
            sprint = dataclasses.replace(sprint, report=dataclasses.replace(sprint.report, wait_until=iso(REVIEW_NOW + 30 * MIN), wait_reason="the build"))
        made.append((sid, sprint, other))
    made = [(sid, dataclasses.replace(sprint, brief=dataclasses.replace(sprint.brief, parts={**sprint.brief.parts, "title": REVIEW_TITLES[sid]})), other)
            for sid, sprint, other in made]
    # The waiting sprint declares a live fault, and its task list is its own title (issue 2865, AC4): the detail draws the notice in Details and no task-list line.
    made[0] = (made[0][0], dataclasses.replace(
        made[0][1], faults=(LiveFault(1, iso(R + 5 * MIN), LOOK_ISSUE, REVIEW_FAULT_OBSERVED, "12:10 UTC today", "the invoice list lost its amount column"),),
        report=dataclasses.replace(made[0][1].report, milestone=REVIEW_TITLES["a" * 16])), made[0][2])
    asked = project_question.AskedQuestion("q1", REVIEW_QUESTION, iso(R + 5 * MIN), 1, state=project_question.ANSWERED, answer="Yes.",
                                           answered_at=iso(R + 6 * MIN))
    project = dataclasses.replace(state("p00", 1, work=len(made)), root="/srv/nix-config")
    view = derive_view([project], {("p00", "look"): open_item("p00", "look", LOOK_ISSUE)}, sprints={sid: sprint for sid, sprint, _ in made},
                       now_ms=REVIEW_NOW, sessions=[other for _, _, other in made], health={"p00": READ}, project_questions={"p00": [asked]})
    card = question(0, REVIEW_ASK, ["Yes", "No"], "Yes", key=f"question/{running.sprint_id}/{LOOK_ISSUE}/0", project_id="p00",
                    sprint_id=running.sprint_id, title="Check the invoice list", issue=LOOK_ISSUE, context=REVIEW_CONTEXT,
                    waiting_since=iso(REVIEW_NOW - 4 * 60 * MIN))
    return with_cards(view, [card])


ROWS_SPRINTS = (("a" * 16, 100, "going", "Import the invoices", STATUS["going"]), ("b" * 16, 101, "going", "Resume after a crash", ""),
                ("c" * 16, 102, "wait", "Review the new login", "The login pages are ready for you to read."),
                ("f" * 16, 105, "until", "Move the billing page", "Waiting for the build to finish."))


def project_rows() -> dict:
    """nix-config holding four running sprints, the rows' edge cases: one on track with the manager's status, one on track whose manager wrote no
    status, one on the owner's turn with no card, and one paused with a stated until; no card is open."""
    made, records = [], {("p00", "wait"): open_item("p00", "wait", 102)}
    for seq, (sid, issue, mode, title, status) in enumerate(ROWS_SPRINTS, 1):
        sprint, held = running_sprint("p00", "nix-config", sid, seq, issue, "going")
        sprint = reported(sprint, MIXED_NOW - MIN, issues=((issue, "building"),), status=status)
        if mode == "until":
            sprint = dataclasses.replace(sprint, report=dataclasses.replace(sprint.report, wait_until=iso(MIXED_NOW + 30 * MIN),
                                                                            wait_reason="the build"))
        sprint = dataclasses.replace(sprint, brief=dataclasses.replace(sprint.brief, parts={**sprint.brief.parts, "title": title}))
        made.append((sid, sprint, held))
    projects = [dataclasses.replace(state("p00", 1, work=len(made)), root="/srv/nix-config")]
    view = derive_view(projects, records, sprints={sid: sprint for sid, sprint, _ in made}, now_ms=MIXED_NOW,
                       sessions=[held for _, _, held in made], health={"p00": READ})
    return with_cards(view, [])


ON_TRACK_TITLES = (("a" * 16, "Import the invoices"), ("b" * 16, "Send the monthly statements"), ("c" * 16, "Tidy the settings page"))


# The owner's question threads of the on-track project (issue 2885): one question asked twice in different letter case, one of 160 characters
# in one sentence and one of 160 characters in two sentences, so Conversations lists the repeat once and cuts the two long ones (ADR-console-150).
ON_TRACK_REPEAT = "Is the import still on schedule?"
ON_TRACK_ONE_SENTENCE = ("Could you go through every open issue in the tracker and tell me which of them are blocked on decisions from me, "
                         "with the tokens for issues, and why it matters?")
ON_TRACK_TWO_SENTENCES = ("Does the invoice list keep the customer name and the amount due in view on a phone? "
                          "Do look at this before the release goes out Friday and tell me how it looks.")
assert len(ON_TRACK_ONE_SENTENCE) == len(ON_TRACK_TWO_SENTENCES) == 160
ON_TRACK_QUESTIONS = [
    project_question.AskedQuestion(f"q{seq}", text, iso(MIXED_NOW - hours * 60 * MIN), seq, state=project_question.ANSWERED, answer="Yes.",
                                   answered_at=iso(MIXED_NOW - hours * 60 * MIN))
    for seq, (text, hours) in enumerate(((ON_TRACK_REPEAT, 5), (ON_TRACK_TWO_SENTENCES, 3), (ON_TRACK_REPEAT.upper(), 2), (ON_TRACK_ONE_SENTENCE, 1)), 1)]


def project_on_track() -> dict:
    """nix-config holding three running sprints that are all on track, each titled and each moving a moment ago, and four owner question threads
    (`ON_TRACK_QUESTIONS`); arcwave has no work."""
    made = []
    for seq, (sid, title) in enumerate(ON_TRACK_TITLES, 1):
        sprint, held = running_sprint("p00", "nix-config", sid, seq, 100 + seq, "going")
        sprint = reported(sprint, MIXED_NOW - MIN, issues=((100 + seq, "building"),), status=STATUS["going"])
        sprint = dataclasses.replace(sprint, brief=dataclasses.replace(sprint.brief, parts={**sprint.brief.parts, "title": title}))
        made.append((sid, sprint, held))
    projects = [dataclasses.replace(state("p00", 1, work=len(made)), root="/srv/nix-config"),
                dataclasses.replace(state("p01", 2), root="/srv/arcwave")]
    view = derive_view(projects, {}, sprints={sid: sprint for sid, sprint, _ in made}, now_ms=MIXED_NOW,
                       sessions=[held for _, _, held in made], health={"p00": READ, "p01": READ}, project_questions={"p00": ON_TRACK_QUESTIONS})
    return with_cards(view, [])


def with_desk_parts(view: dict) -> dict:
    """`view` with the parts only today's page draws: a session digest, a reply total and a project notice (its fold opened by the test)."""
    notice = {"id": "n1", "kind_text": "Notice", "poster": "owner", "sprint_id": None, "owner": True, "text": "Keep out of the billing folder.",
              "at": iso(NOW - 5 * MIN)}
    entries = [{**entry, "notices": [notice], "notice_post": True} if entry["project_id"] == "p00" else entry for entry in view["entries"]]
    digest = {"first_visit": True, "since": None, "omitted": 0, "earlier": [],
              "recent": [{"at": iso(NOW - 2 * MIN), "sentence": "Import the invoices went to review."}]}
    return {**view, "entries": entries, "digest": digest, "new_replies_text": "1 new reply"}


FIXTURES = {"project-history": project_history, "project-reviewed": project_reviewed, "home-caught-up": home_caught_up, "home-stuck": home_stuck, "home-reviewed": home_reviewed, "home-one": home_one,
            "home-every-kind": home_every_kind, "project-mixed": project_mixed, "project-rows": project_rows,
            "project-on-track": project_on_track,
            "home-long-question": home_long_question, "home-short-question": home_short_question}
