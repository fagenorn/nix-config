"""The console's view of the fleet: pure functions from events to what the page shows.

Nothing here reads a clock, a file or the environment. `project_states` folds
the event log onto per-project state; `registry_changes` turns a difference
between that state and the fleet registry into events to append; `derive_view`
orders and folds the state into the wire view; `encode_view` renders it as one
line of JSON.

Events: `project.registered` (payload `{"root": ...}`) sets a project, keeping
its open work; `project.unregistered` (payload `{"root": ...}`, the root the registry
no longer holds, #1334) removes it; a project question's asked, answered, keyed or deleted
event (#1178, #1272) changes nothing, so a question, a follow-up or the deletion of a thread
neither reorders projects nor resets a project's untouched age; any other event that names a
project updates only that project's last sequence and time; an event naming no
project, or a project not registered, is ignored.

Sessions: only a listed session counts. A session that has ended (a tombstone)
or whose `repo` is `None` (outside any git repository) is not listed under any
project, makes no unmanaged entry and counts in no line. A listed session
belongs to the project whose `root` equals its `repo` (`project_for`), else to
the unmanaged entry for its `repo`. Sessions never touch the statement or
`project_count`: a waiting session is not an inbox item.

Inbox events name a project and carry the tracker's owner-action items. `inbox.seen`
(payload: an item, with its `key`) records the item with `waiting_since` and
`updated_at` both the event's time, and `answered_at` the event's time when the item is
answered, else null; `inbox.changed` (payload: the item) replaces the item and
`updated_at` but keeps `waiting_since` (an unknown key is treated as seen); its `answered_at`
is the event's time when the new item is answered and the old one was not, the old
`answered_at` when both are answered, null when the new item is not answered, so it moves only
when the item turns answered and a later change of any other member keeps it; an answered item's
`answered_by` (the login of the colleague who answered it, absent for the owner's answer) is kept by `inbox_changes`
while a later read gives the same prompt (its `comment_id`) answered again, and ends when the item is gone; `inbox.gone`
(payload `{"key"}`) removes the item; `project.unregistered` removes every item of that
project; an inbox event whose payload has no string `key` is ignored. `inbox.activated` (#2403, ADR-console-115;
payload `{"key", "comment_id", "merge", "revision"}`) marks the record `activated_at` (the event's time) only while the
record's item has that `comment_id`; the mark is kept by an `inbox.changed` that keeps the `comment_id` and ends
with a new one, with `inbox.gone` and with `project.unregistered`. A marked record is out of `inbox.open`,
`inbox_items`, the headline, the sprint's `waiting` and its ball, as if it were not listed (`derive_view` leaves it
out of every reader). A record also carries `ready_since`
(#2276), the time of the first `inbox.seen` or `inbox.changed` whose item was open, had no open blocker and no
`wait` member, kept once set (null before): the clock of a check's handoff to the owner (`held_checks`), which
the event log's retention keeps by keeping the rows of an open person check. `inbox.health`
(payload `{"ok": true}` or `{"ok": false, "read_at": <time of the last good read> | null}`)
is logged only when a project's tracker read changes between good and failed: `ok` true
folds to a read at the event's time, `ok` false to a failed read at `read_at`, a payload
whose `ok` is not a bool is ignored, `project.unregistered` removes the project's health.
Every inbox event also moves its registered project's last sequence and time.

Ordering and folding: a project is active when `open_work > 0`, it has a
listed session, it has a shown sprint or it has a waiting line of its own (`waits` of its entry), and
quiet otherwise. Each group is sorted by newest `last_seq` first, then `project_id`.
The entries are the active projects, then the quiet projects, except that more
than `FOLD_AFTER` quiet projects are replaced by one `quiet_group` entry.

Wire format, one object:

    {"statement": {"inbox_items": <open items>, "headline": "<headline>",
                   "sentence": "<sentence>", "stale": <bool>}, "next_expected": "<ISO time>" | null,
     "new_replies": [{"project_id", "sprint_id", "title", "message_id", "reply_at"}, ...],
     "new_replies_text": "<text>" | null,
     "capacity": {"tight": <bool>, "all_out": <bool>, "resumes_at": <ISO time> | null,
                  "no_reading": "<n> with no reading yet" | null,
                  "profiles": [<profile capacity>, ...],
                  "words": {<fixed capacity phrase>: str, ...}},
     "turns": {"text": "<count line>", "until": "<ISO time>" | null, "order": ["<sprint id>", ...]} | null,
     "time": {"legend": [{"bucket", "words"}, ...], "text": "<biggest-wait sentence>"} | null,
     "inbox": {"open": [<inbox item>, ...], "answered": [<inbox item>, ...]},
     "project_count": <int>,
     "entries": [<project entry> | <group entry>, ...],
     "unmanaged": [<unmanaged entry>, ...],
     "recent_projects": ["<project id>", ...],
     "digest": <digest> | null,
     "managers": <bool>,
     "pin": <pin note> | null,
     "pin_launches": ["<profile>", ...],
     "profile_sessions": {"<profile>": <int>, ...},
     "unstopped": [{"project_id", "sprint_id", "title", "text", "failed_at"}, ...],
     "console_faults": [{"kind": "listing_unreadable" | "copy_standing", "text"}, ...],
     "home": {"projects": {"active": [<project health>, ...], "quiet": <int>,
                           "all": [{"project_id", "name", "state", "text"}, ...]},
              "decisions": {"order": [<key>, ...], "waiting": [{"project_id", "sprint_id"}, ...],
                           "count": <int>, "projects": {"<project id>": <int>, ...},
                           "asked": {"<sprint id>": <key>, ...}},
              "outcomes": {"<project id>": [{"kind", "text", "at"}, ...]},
              "production_gaps": {"<project id>": {"reason", "since"}, ...}},
     "activation": <activation line> | null,
     "spend": <spend view> | null,
     "spend_state": "reading" | "read" | "unreadable" | null,
     "host_time": {"legend": [...], "today": <span>, "week": <span>} | null,
     "host_alerts": {"token_set": <bool>, "chat_id": "<id>" | null, "enabled": <bool>, "problem": "<text>" | null} | null,
     "sharing": {"shared": <bool>, "tailnet": <this host's read name> | null,
                 "colleagues": [{"login", "projects"}, ...],
                 "state": "off" | "unreadable" | "unchecked" | "not_proxying" | "serving",
                 "last_request": <guest-door reading> | null, "socket": <guest socket path> | null,
                 "other_device_seen": <bool>}}

`home` (issue 2801, ADR-console-144) is on the owner's view (`owner_view`) and on a guest's own (`viewer`, a login: `guest.scoped(..., login)` sets it, issue 2894, ADR-console-152), and a colleague view with neither has none. The same code builds both, told who the reader is: `home.decision_order` takes the cards whose `to` is the reader and, for a guest, the owner's (`to` null) of his projects (read-only unless `steer`), `home.sprint_state`, `project_health` and `projects` read `waiting_for_you` when a sprint's `turn_to` is the reader and any other set `turn_to` (the owner's null one included, for a guest) `waiting_for_someone_else`, `conversations.recent` takes the threads and typed messages whose `by` is the reader, and `outcomes.recent` and `home.production_gaps` read the entries and the input the view was given, which a guest's `guest.scoped` already filtered to his projects. `home.projects` is `home.projects` is `home.projects` over the entries and
`console_faults`, each active project's Home state (`home.project_health`, each running sprint counted once by `home.sprint_state`, the one state of its own line, its table in `home.py`) and
the number of quiet projects, which Home counts for All. Each project health carries `sprints` (`{sprint_id: state}`, every sprint of the project once: a running sprint in the state its row counts it in, an ended one `completed`, issue 2844)
and `home.projects.all` lists every project, the quiet ones too, as `{project_id, name, state, text}` (a quiet one `on_track`; `text` is Home's row text, or `No active work` for a project with no running sprint). `home.decisions` is `home.decision_order` over `inbox.open` and the entries, the one set of the owner's decisions: the keys (`order`) of the
cards addressed to the owner (a colleague's are not counted, ADR-console-118; no daily card of held checks and no failed check is one, for the owner and a guest alike, issues 2845 and 2892: each still asks its sprints, so they are no wait), blocked work first, then a stated deadline, then age, and
`waiting`, each running sprint that reads the owner's turn with no card (a wait with no question asked yet, counted in neither number), and `asked`, each owner-reading sprint's first card of `order` (a held check or a failed check is none, so it is never named, issues 2844 and 2892); `count` is the number of cards and `projects`
each project's number of them. `home.outcomes` is `outcomes.recent` (issue 2844, ADR-console-148, amended by issue 2865): for every project, quiet ones too, at most five finished sprints, newest first, each `{kind, text, at}` (`kind` `sprint`, `text` the sprint's title alone, `at` the UTC instant it ended, which the page draws as its day), read from the entries' finished sprints and from nothing else: no landed issue, no activation, no release (a release card names no project) and no purchase row (the console holds no purchase record), so a project with no finished sprint has an empty list. `home.conversations` is `conversations.recent` (issue 2865, ADR-console-149): for every project, at most five of the owner's own conversations, newest first, each `{kind, subject, at, thread_id | sprint_id}` (`kind` `thread` for an Ask thread no guest started, `message` for a kind-text message the owner typed in a Tell box, that is `typed` and sent by no guest; the lead's posts, the console's own messages, answers and a guest's message are none; `subject` is the first question or message whole when at most 100 characters, else its first sentence when that is at most 100, else cut at its last whole word and ended with an ellipsis, 100 characters at most with it (ADR-console-150); a question asked again, its first line the same in any letter case, is listed once as its newest conversation, before the five are taken). A guest's own `home` lists his own threads and typed messages (`by` his login), and a message entry carries no `typed` member. `home.production_gaps` (issue 2784, ADR-console-151) is `derive_view`'s `production_gaps` (the service's fold of the `project.production_gap` and `.closed` rows, `project_question.production_gaps`): the projects whose contract declares no read-only production command and whose gap is open, each `{reason, since}` (`since` the time of the row that opened it), `{}` when none is; the lead reads it through `GET /api/state` on the owner port, the page draws nothing for it, and a guest's `home` holds the gaps of his own projects. A project's row in `home.projects` counts sprints only (issue 2837): each running sprint once, in the state
of its own line (`state` quiet is may be stuck, waiting is waiting for you or for the colleague `turn_to` names, any other state its turn), so a sprint on the owner's turn is one `waiting_for_you` with a card or without; a run stopped with its manager is no state of a sprint (ADR-console-144). No held check is a Home decision (ADR-console-146): `inbox.open` keeps every daily card whole, and a sprint entry keeps its own `state` and `turn` on the
desk. On the owner's view only, a sprint those cards' owner members hold up, or a failed check does (it counts as they do, issue 2892), carries `home_line` (`state`, `turn`, `turn_text`, `turn_until`, `turn_to`: its line read again without them, set only when it differs, issue 2855), which `home.sprint_state` reads in their place. A `checks` line ("Your check") whose record `home.owner_decision` rejects (a failed check, issue 2892) carries `decision` false, left out of every other line, so the project view draws none for it; `sprint_checks`, `waiting`, `asked` and the ball are unchanged. The row does not read `home.decisions`: "For you" counts questions, a row counts sprints, and the two differ by design.
A sprint whose turn reads paused until a time after `now_ms` is `paused` on any line, in Home's row, its counts and `home.projects` sprints, and raises no stuck sentence; its end is named to `clock_due` (`home.sprint_state`, ADR-console-149).
`home.settled` is `derive_view`'s `settled` (default True, so a caller that passes none is unchanged): the service passes `ConsoleService._home_settled`, False from a start until
one `_poll_round` has returned and every served project's tracker and movement have been read since (the console's own first complete read, per-project marks held in memory and never logged; a failed read counts as read).
While it is False no project is `may_be_stuck`: a sprint that reads may be stuck counts as on track.

`host_alerts` is null without a panel, is never on a guest's view (`guest.scrub`) and never holds the bot token.
`sharing` is the owner's access list for the guest door and its Serve state (#1237,
`guest.sharing_entry`), `SHARING_OFF` when none is given; it is never on a guest's view
(`guest.scrub`). `last_request` is the last guest-door request's `guest.reading` (counts and flags,
never a login; its `client` is a comparison with this host's own addresses, never an address), null
before the first one. `other_device_seen` is true once any reading since the service began had `client`
`other_device` (ADR-console-079), false after a restart.

`activation` is the one line the page shows about activating this host (#1114, #1193,
ADR-console-043): `{"text", "state": "pending" | "running" | "activated" | "failed", "commit": <40 hex>,
"root", "activate": <bool>}`. `pending` is a reading (the `activation.py` `Activation`) whose
`Activation.pending` is true; `activation_run` is the newest run (`activation_run.LastRun`). The first
match wins: a `running` run is `running` (ACTIVATING_TEXT, its commit, no Activate); a settled run is
`activated` (ACTIVATED_TEXT) or `failed` (ACTIVATION_FAILED_TEXT with its reason and next step) when
`offers_activate` holds for that very commit (a `failed` run only: a reading that still names a pending
change after an `activated` run is a fresh one, such as a rollback, and is `pending`; the service
reads again before it records a run's end), or when nothing is pending and it finished less than
OUTCOME_MS before `now_ms`, and only a `failed` one for the reading's commit has `activate` true (so
nothing pending clears a failed run's line OUTCOME_MS after it finished, Activate included); a
pending change is `pending` (the reading's commit, `activate` true); otherwise null. `offers_activate`
is the one rule the service's admission of Activate shares: a reading with a pending change, or a
`failed` run whose commit is the reading's and that finished less than OUTCOME_MS before `now_ms`, even
with nothing pending, because the host's revision can reach the commit before the switch fails
(ADR-system-004); a day later, with the host at that commit, the line goes (ADR-console-073). The pending text is ACTIVATION_TEXT when
the reading names a changed console file; else ACTIVATION_TOOLING_TEXT when every other path starts
with a member of AGENT_TOOLING (`python/`, `home/common/agent-`, `home/common/claude-code/`,
`home/common/codex/`, `patches/agent-plugins/`, `lib/agent-`); else ACTIVATION_CONFIGURATION_TEXT.
Every text shows the commit as its first 12 characters. The member is on every view. It is a line beside the statement, not an inbox item: it is not counted in `inbox_items` and never changes the headline, the sentence
or `stale`.

`spend` is the `spend.spend_view` the caller passes (members defined in `spend.py`), null when none;
it is a reading beside the statement, never counted in `inbox_items` (#1134).
`spend_state` (#2606) is the service's word for why `spend` is null or not: `reading` (no read has landed yet, the
state at every process start), `read` (a spend view was published) or `unreadable` (a cold read found every transcript
root unlistable); the caller passes it, and it is null on a guest's view, where spend is not shown.

`digest` is what changed since the owner last looked (see `digest.py`):
`{"since": <last look> | null, "first_visit": <bool>, "recent": [<moment>, ...],
"earlier": [<moment>, ...], "omitted": <int>}` with a moment `{"at", "kind", "sentence"}`; it is
null when `derive_view` is given none.

The headline is "1 card needs you" or "<n> cards need you" (an optional account-out card, below, is not counted), `inbox_items` being the length of `inbox.open` (a waiting brief is one,
and so is each open question of the registration's plan, and each retry, apply, confirm,
failure or trust card, see below, and each open permission card, and each held sprint card (`held_sprint`);
a run stopped with a need and a sprint whose manager cannot hear the console count nothing, #2303, ADR-console-111;
a stale-check prompt (`inbox.addresses_nobody`), restored from the log or past, is dropped before any reader and counts nowhere, #2276. A manager's
waiting state alone (a session waiting for an answer or a permission) counts nothing, #1424: only an open permission card does), else
`ALL_OUT_HEADLINE` ("No account has allowance left", #1799) when every profile is out of usage, else `STALE_HEADLINE` when a registered
project's tracker cannot be read, else `DEAF_HEADLINE` ("A sprint's manager cannot hear the console", `DEAF_HEADLINE_MANY` for several,
#1247) with `DEAF_SENTENCE` when a running sprint whose `ball` is `owner` has no card and no item above counts it, else
`inbox.DONE_HEADLINE` when a project is registered, else "Nothing needs you".
A tracker item that is not ready (`inbox.is_not_ready`) counts nowhere and is listed in `inbox.coming_up`, a waiting check
(`is_waiting`) that is also not ready included: its `not_ready` then carries `wait`, the whole wait entry (`_wait_entry`: key, issue, url, until, text), which the
page draws as the ordinary dated wait line. Its `not_ready` is `{"text", "issues", "elsewhere"}`: `issues` this repository's open blockers,
`elsewhere` the other repositories' (`<owner/repo>#<n>`), and only this repository's can name a running sprint
in `text` (`inbox.not_ready_reason`).
Each sentence about sprint cards is two templates, filled by `named_sentence` from the sprints of that kind (each sprint once):
`X_SENTENCE` names the sprint's title (trimmed of `SENTENCE_STOPS`) when one sprint has such a card, `X_SENTENCE_MANY` says "<n> sprints" when
several do; none says "the manager" or "the sprint" bare (#2402). They are the brief, stall (`MANAGER`), failed-start, progress, cannot-be-woken, question
(its look, go-ahead and action included), permission, held (`card_entries.HELD_SENTENCE`, `HELD_MIXED_SENTENCE`), account-out and deaf sentences.
A sprint card (brief, question with its look, go-ahead and action, permission, stall, failed start, no progress, cannot be woken, held sprint) carries
`to` and `to_owner_at` (#2402, ADR-console-118, amending ADR-console-111): `to` is the login of the guest who started its sprint for
`held_checks.TO_OWNER_AFTER_MS` from when the card began to wait (its `waiting_since`: the brief's `sent_at`, a question's `first_asked` or `at`,
the prompt's `at`, `stalled_at`, `no_progress_at`, the manager's `at`, `held_since`), else null, the owner (`held_checks.card_address`, from
the pure `held_checks.addressed`); `to_owner_at` is when it comes to the owner, null when `to` is null. With no clock the three days never
pass. On the owner's view (`owner_view` True) a card with `to` set goes after every other card of `inbox.open`, carries `waits_on`
(`WAITS_ON_TEXT`, "Waits on <login>; you may answer too") and loses its `why` card part (a cannot-be-woken card its `why_you`); it is left out of `inbox_items` and of every branch of the
sentence ladder, and with `inbox_items` 0 the headline follows `_headline`'s order (done when nothing else applies) and the sentence, after the
deaf one, is `COLLEAGUE_SENTENCE` ("1 card waits on <login>") or `COLLEAGUE_SENTENCE_MANY` ("<n> cards wait on <login>", logins sorted and joined
with " and "). A colleague view (`owner_view` False) leaves every card where it is, counted, with `to`; the page draws, for every reader, every card addressed to someone but that reader after all of the reader's own cards, whatever its kind, and never as the lead card or the card Enter answers (with none of the reader's own, nothing leads). Tracker items (release confirmations, paid
approvals, production holds) and the held-check daily card keep their routing.
The sentence is `ALL_OUT_SENTENCE` when every profile is out of usage, else `STALE_SENTENCE` naming those projects when any is
stale, else `BRIEF_SENTENCE` when any brief is open, else `MANAGER_SENTENCE` when a sprint is
stalled, else `FAILED_START_SENTENCE` when a manager failed to start, else `PROGRESS_SENTENCE`
when a manager stopped making progress, else `SIGNIN_SENTENCE`
when a profile's sign-in asks, else `ADOPTION_SENTENCE` when an adoption's pull request is ready to
merge, else `QUESTION_SENTENCE` when any manager question is open, else `PERMISSION_SENTENCE` when any permission card is open (a
held prompt is refused when its ten minutes run out, so it outranks every item below, a tracker
item that waits included), else `card_entries.HELD_SENTENCE` when only held sprint cards are counted, else
`REGISTER_SENTENCE` when a plan question, a retry, apply, confirm, failure or trust item offers an option (the page
can answer it), else
`REGISTER_TYPE_SENTENCE` when a plan question takes a typed answer (`text`), else
`CHOOSE_SENTENCE` when an open item is a decision with questions (the page can answer it), else
`ANSWER_SENTENCE` when an open item has answers (a verification prompt the page can answer), else
`REGISTER_STEP_SENTENCE` when only plan questions with no offered answer are open, else
`RELEASE_SENTENCE` when only release cards are open (their buttons answer here, no GitHub link), else
`card_entries.ACCOUNT_OUT_SENTENCE` (`ACCOUNT_OUT_SENTENCE_MANY` for several sprints) when only account-out cards are open (optional, answered on the card, no GitHub link, #2400), else
`NEEDS_SENTENCE` when something is open (`card_entries.HELD_MIXED_SENTENCE` beside a held card), else, with no project registered, `ADOPTING_SENTENCE` ("An adoption is
under way; nothing is waiting on you.") when the view's `registration` (below) is running or holds
an adoption, else `inbox.done_sentence` (how many sprints are working). The
all-out promotion never changes `inbox_items`, and the statement keeps exactly its four keys; `next_expected` is `inbox.next_expected`.
`capacity` is the `capacity_view` the caller passes (`capacity.py` defines its members, among them the `words`
table of fixed capacity phrases the page shows as they are, #1799), else the
empty capacity, the same bytes as `capacity_view` over no profile. `stale` is true
when any registered project's last read failed. An inbox item is every stored member
except `question`, plus `{"type": "inbox_item", "waiting_since", "stale", "read_at",
"headline", "more_questions", "answered_at"}`: `stale` is that project's failed read, `read_at`
the time of its last good read (the item's last update when the read time is unknown),
`headline` and `more_questions` come from `item_headline` (the first question of an item that
has questions and the count of the others; `UNREAD_DECISION` for a decision with none; else
the stored `question`), and `answered_at` is the record's (null while open). The stored
`question` is no wire member (a decision's is a fixed sentence). Only items of
registered projects are shown. Open tracker items are sorted by most held work first, then
`waiting_since`, then `key`; answered items are listed apart, never counted, by
`waiting_since` then `key`.

A check that needs a person (#2276, `held_checks.eligible`) is not a single item: every such open check of a project is a
member of that project's one daily card, `{"type": "inbox_item", "reason": "held_checks", "kind": "held-checks",
"key": "held-checks/<project_id>/<day>", "project_id", "day", "headline" (`HELD_CHECKS_ONE`, `HELD_CHECKS_MANY`),
"more_questions": 0, "waiting_since" (the earliest member's), "answered": false, "answers": [], "questions": [],
"items": [], "accept_all": {"members": <digest>, "count": <n>} | null, "checks": [<member>, ...]}`. A member is its
record's inbox item (every field of it, evidence included) plus `to` (the colleague's login it is addressed to, null for
the owner) and `to_owner_at` (the time it comes to the owner, null when `to` is null). `derive_view(owner_view=True)`, the owner's
view, puts a card with an owner member in `inbox.open` (it counts 1) and Accept all covers the owner's members
(`held_checks.membership`); a card whose members are all a colleague's is an `inbox.coming_up` entry reading
`WITH_COLLEAGUE_TEXT` (`WITH_COLLEAGUE_UNDATED` when no member has a ready time to date its handoff by), counts nothing and has no Accept all. A colleague view (`owner_view` False, `guest.scoped`) puts
every card in `inbox.open` and `guest.mark_steer` adds each colleague's own Accept all. The records stay whole for
the sprints, except that in the owner view a check a colleague holds is not the owner's turn: it is left out of
the sprint's `waiting`, `checks` ("Your check" lines) and `ball`, and of the lane's owner time, but it still counts as
asked (`card_entries.held_since`, whatever its issue's stage), so a quiet sprint holding it is not one that has asked nobody;
once it comes to the owner its lane time starts at the handoff (`held_checks.handoff_ms`), never at its earlier `waiting_since`,
and a colleague's check answered (or gone) at or before its handoff draws no owner time at all.
Answered and not-ready checks stay single items as before.

A waiting check (#1129) is an open inbox item of a shown project whose `wait` member is a mapping
(`is_waiting`, which takes no time): an owner check that is not due, or whose wording states a wait its
verify block does not date. It is a line and nothing else: it is no card, it is not in `inbox.open`,
and it changes no `inbox_items`, headline, sentence, sprint `waiting` or `ball`, and no `checks` line
(a waiting item is taken out before `sprint_checks` reads the records, ADR-console-051). Its wait entry has the
item's `key`, `issue` and `url`; a dated wait (`reason` `not_before` or `window`, with a string `until`)
has that `until` and its `what` as `text`, every other wait has `until` null and the `WAIT_TEXT` of its
reason (`unknown` for any other): `window_opening`, `not_released`, `not_deployed`, `ci_not_passed`,
`unknown`, `no_when` and `due`. The line sits in the `waits` of the first shown sprint of its project,
newest `stated_seq` first, that has not ended (no `ended_at`) and whose report names its issue (its
`issues` or `inbox`, as `waiting` reads them), else in its project entry's `waits`: the page draws an
ended sprint as a finished line that reads no `waits`. A finished sprint's `waits` is `[]`, and every list is
sorted by `key`. No clock ends a wait here: `now_ms` is the host's, and a wait changes only when a
tracker read, which evaluates with the forge's clock (`inbox.read_items`), changes or drops the item's
`wait`, so a dated line whose day has passed stays until that read. A project with a `waits` line is
active, never quiet and never folded into the quiet group.

A waiting brief (a shown sprint whose `brief` is not None and whose decision is `none`) is one
entry of `inbox.open`, before every tracker item, ordered by `waiting_since` then `sprint_id`, and
counts in `inbox_items` and the headline. Its entry is

    {"type": "inbox_item", "reason": "brief", "key": "brief/<sprint id>", "project_id",
     "sprint_id", "title", "version": <int>, "brief": {"title", "done", "excluded", "slices",
     "risks", "asks"}, "pictures": [{"id", "line", "pair"}], "answered": false,
     "waiting_since": "<time the brief was sent>", "started_by": "<login>" | null}

`started_by` is the login of the guest who stated the sprint's goal, null for the owner (#1263). The entry
also carries `card_parts`, a list of `{"part": "what" | "why" | "steps" | "after", "text"}` in that order, and
`steps_missing` (a bool), from `card_parts.brief_parts` (#1798); a question entry and a permission entry carry
the same two members, from `card_parts.question_parts` and `prompt_card.inbox_entries`: a part the manager wrote
wins, else the console fills what it knows, and a card with no steps shows "No steps given: ask the manager"
with `steps_missing` true.

A sprint entry's `goal_pictures` is one `{id, line, pair}` per id of `SprintState.goal_pictures`, in order: the
line is `Picture <n> of the goal` (`GOAL_PICTURE_LINE`, n from 1) and `pair` is null; it is `[]` for a goal with none.

`pictures` is `_picture_entries(brief.pictures)`, `[]` for a brief with none, each line cut to
`MAX_PICTURE_LINE_CHARS` and never refused; `brief` holds the six parts only.

Every item names its sprint by `title` (`sprints.sprint_title`: the brief's title, else the goal's
first sentence, whole: the brief's title is at most 60 characters) and none carries the goal: the sprint entry is the only
place the goal text is on the wire (ADR-console-027).

A stalled sprint (a shown sprint whose `stalled` is not None, `sprints.py`) is one entry of
`inbox.open`, after the briefs and before every tracker item, ordered by `waiting_since` then
`sprint_id`, and counts in `inbox_items` and the headline. Its entry is

    {"type": "inbox_item", "reason": "manager", "key": "manager/<sprint id>", "project_id",
     "sprint_id", "title", "headline": "managers keep failing on <title>", "last_reason": <str>,
     "answered": false, "waiting_since": "<time the sprint stalled>"}

`MANAGER_SENTENCE` (naming the stalled sprint, `MANAGER_SENTENCE_MANY` counting several) says what the page offers. The sentence precedence is all out, stale, briefs, stalls,
then the existing ones. A restart or a takeover adds no item, only a stall does.

A shown, drafted sprint whose manager failed to start (#1182: `sprints.failed_start`, the one rule
the block's Retry and the service's retry gate read too: a `failed` manager row that is not a
takeover's, no brief, no listed session of its own, `managers` true, not stalled and not stopping)
is one entry of `inbox.open`, after the stalls and before the progress entries, ordered by
`(waiting_since, sprint_id)`, and counts in `inbox_items` and the headline. Its entry is

    {"type": "inbox_item", "reason": "failed_start", "key": "failed-start/<sprint id>",
     "project_id", "sprint_id", "title", "headline": "The manager for <title> failed to start.",
     "last_reason": <manager.plain_reason of the failure>, "answered": false,
     "waiting_since": "<time the manager failed>"}

`FAILED_START_SENTENCE` (with a `_MANY` form) says what the page offers. The sentence precedence is all out, stale,
briefs, stalls, failed starts, then the progress ones below. A later `manager.started`, a
withdrawal, a brief, a listed own session or a takeover removes the card.

A shown sprint whose `no_progress_at` is set (#929, a manager that stopped making progress) and for which
`no_progress_shown` holds (#2399: nothing came after the card's window start, the last nudge `idle_nudged_at`, else
`no_progress_at`; a working moment of the sprint's manager session in `activity`, a `DeliveryState.moved_ms` of a run of its
manager session or its issues, or an event of an engine run it claims, is something that came after), unless its manager
waits on its account's reset (`waits_on_reset`, issue 2400: while the wait lasts the mark makes neither the card nor the
owner's ball), is one entry of `inbox.open`, after the stalls and the failed starts and before the questions, ordered by
`(no_progress_at, sprint_id)`, and counts in `inbox_items` and the headline. Its entry is

    {"type": "inbox_item", "reason": "progress", "key": "progress/<sprint id>", "project_id",
     "sprint_id", "title", "headline": "the manager has stopped making progress on <title>",
     "last_status": <report status> | null, "answered": false,
     "waiting_since": "<time the stop was noticed>"}

An account-out card (issue 2400) is one entry of `inbox.open`, right after the progress entries, for a sprint whose manager
(read against the account it runs under, issue 2539: `manager.live_profile`: the one profile of every unended listed session of its name, whatever its rank, the `manager.started` row's
only when none says, and unknown (no wait, no card, no move) when one of them has no known profile or two name different ones, issue 2568; the row's wait, the card's `profile` and its `owner` all read it)
waits on its account's reset (`waits_on_reset`) and that is in the `room` argument (another account has room; none on a guest's
view), when a step holds: the first of `move` (the sprint's `moves` note offers the move) and `signout` (the capacity entry of the
manager's live profile has a colleague's `owner`); a `moves` note that offers no move gives none, and a note offered while the account is unknown (above) gives no `move` flag either (issue 2568). A sprint whose listed manager is working (`manager.listed_working`, or `working_managers`) is never offered the move and never drawn as
moving (issue 2539): its card, if any, is `signout`, its row reads the reset. A sprint the console moves itself (no `moves` note, not stalled,
not in the `unmoved` argument, a listed manager the console cannot move now: no stopper, the revival limit reached, no work or its session working, and its profile has no
colleague's `owner`, whose sign-out card stays) gets no card, #2418:
its headline stays calm and its row (`now_text`, `state_text`, `manager_text`, no `until`) says `MOVING_TO_ROOM_TEXT`, the manager being moved to an account
with room; once moved, the manager's account has room and the row reads as any working sprint's. The no-progress mark does not change the card (#2418): a marked sprint
gets the card an unmarked one gets, and no card names Continue. The card is optional: it counts
in neither `inbox_items` nor the "needs you" headline, nor in the ball. When it is all that is open the headline is
`OPTIONAL_HEADLINE` ("Nothing needs you; 1 optional step", "<n> optional steps"; after the all-out, stale and deaf headlines, so a
sprint whose manager cannot hear the console still reads its own headline and sentence beside it) and the sentence `card_entries.ACCOUNT_OUT_SENTENCE` (`ACCOUNT_OUT_SENTENCE_MANY` for several sprints). Its entry is

    {"type": "inbox_item", "reason": "account_out", "key": "account-out/<sprint id>", "project_id", "sprint_id", "title",
     "headline": "<title> waits for its account to reset", "action": "move" | "signout" | "wait",
     "profile": "<the manager's profile>" | null, "until": "<ISO time>" | null, "card_parts": [...],
     "steps_missing": false, "answered": false, "waiting_since": "<time the manager's wait began>"}

The no-room form (#2445, ADR-console-124): a sprint in the `no_room` argument of `derive_view` (the service's set of open sprints whose manager is
stopped, gone or on its usage limit, on an account that is out while no account has room to move it to; none on a guest's view) gets one more account-out
card with `action` `wait` in place of any other: its `headline` says the manager is stopped until its account resets (`card_entries.NO_ROOM_HEADLINE`, or
`NO_ROOM_HEADLINE_UNKNOWN` when no reset time is known), `until` is the reset (null when unknown), its parts (`card_entries.no_room_parts`) say to sign in or
add an account with room, after which the console moves the manager, or to wait for the reset, and the page draws the steps with no button. It is optional
as the others are. The sprint's unread, unheld messages read `waiting` with `state_until` the reset and `state_text` `card_entries.NO_ROOM_MESSAGE_TEXT`,
never `not_picked_up`.

`PROGRESS_SENTENCE` (with a `_MANY` form) says what the page offers. The sentence precedence is all out, stale, briefs,
stalls, progress, sign-in, questions, then the existing ones.

A shown sprint for which `sprints.unwakeable_since` gives a time (#2398, ADR-console-116, a manager that cannot be woken)
is one entry of `inbox.open`, right after the no-progress ones, ordered by `(that time, sprint_id)`, and counts in
`inbox_items` and the headline. Its entry is

    {"type": "inbox_item", "reason": "unwakeable", "key": "unwakeable/<sprint id>", "project_id",
     "sprint_id", "title", "headline": "The manager of <title> cannot be woken", "what", "why_you", "steps",
     "after", "answered": false, "waiting_since": "<time of the first lost turn>"}

(the card parts are `UNWAKEABLE_WHAT`, `UNWAKEABLE_WHY_YOU`, `UNWAKEABLE_STEPS` and `UNWAKEABLE_AFTER` of `sprints`).
The sentence is `UNWAKEABLE_SENTENCE` (with a `_MANY` form) right after `PROGRESS_SENTENCE`'s place, the sprint's ball and turn are the
owner's and its now-sentence is `NOW_UNWAKEABLE_TEXT`, after the no-progress one. A later owner message removes the card.
Like every sprint card it carries `to` and `to_owner_at`, and when addressed to a colleague on the owner's view it carries
`waits_on` in place of `why_you` and its `what` is `UNWAKEABLE_WHAT_THEIRS` (the message was not the reader's); it is then
drawn after the owner's cards, never the lead, and not counted (#2402, ADR-console-118).

A held sprint is one entry of `inbox.open`, derived as the `card_entries` module docstring says. Its quiet reading
counts a working session associated with the sprint by `sprint_sessions_of` (a worker running a delivery of its
issues, a manager known by session id alone), not only one carrying the manager's name, and restarts when its last
open question is answered or taken back. `prompted_sprints` (sprint ids, default none) names sprints an owner-only
permission card already asks about, so a guest view, which carries no card, raises no held card for them; it changes
no ball and no count.

A profile whose sign-in asks (#1010: `capacity["profiles"][i]["signin"]["ask"]` is true, a read of
`entry.get("signin")` so a capacity without that member shows none) and that no colleague added (#1361,
ADR-console-087: its entry's `owner` is none, a read of `entry.get("owner")`; signing a colleague's
account in is his, so it raises no card) is one entry of `inbox.open`,
after the progress entries and before the questions, ordered by profile, and counts in
`inbox_items` and the headline. Its entry is

    {"type": "inbox_item", "reason": "signin", "key": "signin/<profile>", "project_id": null,
     "profile": "<profile>", "headline": "Sign in to <profile>" | "Sign in to <profile> again",
     "action": "signin",
     "run": <signin_runs.get(profile)> | null, "signin": <the entry's signin>,
     "answered": false, "waiting_since": <signin["since"]>}

The headline is `SIGNIN_HEADLINE` ("... again") when the entry's `signin["ever_signed_in"]` is
true and `SIGNIN_FIRST_HEADLINE` ("Sign in to <profile>") otherwise, a profile never signed in
having nothing to sign in to again; the item's `signin` carries `ever_signed_in`.

`SIGNIN_SENTENCE` says what the page offers: its Sign in action, which posts the profile to
`/api/signin`, then a code to `/api/signin-code` or a cancel to `/api/signin-cancel`. The item
carries no terminal command. `run` is the profile's latest sign-in run from the `signin_runs`
argument, `{"state": "running" | "signed_in" | "failed" | "timed_out" | "cancelled", "at":
<ISO string> | null, "attempt": <positive int>}`, and the view's top-level `signin_runs` member
is that mapping, `{profile: run}`, copied (an empty object when none is given). The sign-in
link is never in the view: the page holds it from the start answer, the add answer and the
link answer of `POST /api/signin-link` alone, each a guarded page request.

An adoption with a card (#1054, #1338, `approve.inbox_entries`) arrives through the
`adoption_items` argument, one mapping each, and is one entry of `inbox.open`, copied, after the
sign-in entries and before the questions, in the order given. It counts in `inbox_items` and the
headline and is not filtered by the registered projects: the adoption's project is not registered
yet. Its entry is

    {"type": "inbox_item", "reason": "adoption", "key": "adoption/<plan id>",
     "project_id": "<the contract's project id>" | null, "name": "<the checkout's name>",
     "headline": "The adoption of <project> is ready to merge", "url": "<pull request url>",
     "number": <pull request number>, "answered": false, "waiting_since": "<time the pull request
     was first read as ready>", "plan_id": "<plan id>", "commit": "<sha>",
     "merge": <bool>, "why": "<plain words>" | null}

The item is listed per `approve.inbox_entries`, and Merge is offered (`merge` true, `why` null) only per
`approve.merge_refusal`; otherwise `why` says in plain words why the card offers no Merge.

A permission card (#1424, `prompt_card.inbox_entries`) arrives through the `prompt_items` argument, one mapping
each, and is one entry of `inbox.open`, copied, right after the release entries, in the order given. It counts once
in `inbox_items` and the headline, is not filtered by the registered projects, and its `sprint_id` marks that sprint
`prompted` (its ball is `owner`, its now-sentence `NOW_PERMISSION_TEXT`, and it is never counted a second time). A
guest view never carries one. Its entry, whose `summary` is null for a short command and else what
`command_summary.summarize` reads from the command against the project's root, is

    {"type": "inbox_item", "reason": "permission", "key": "permission/<prompt>", "project_id": "<project>",
     "sprint_id": "<sprint>", "prompt": <prompt number>, "title": "<sprint title>",
     "headline": "The manager of <title> asks to run a command", "words": "<what the command is for>",
     "command": "<the command>", "summary": null | <summary>, "answered": false,
     "waiting_since": "<time the prompt opened>"}

A release card (#1401, `release_card.inbox_entries`) arrives through the `release_items` argument, one mapping each,
and is one entry of `inbox.open`, copied, right after the adoption entries, in the order given. It counts in
`inbox_items` and the headline, is not filtered by the registered projects, and sets no sentence of its own. Its
entry is

    {"type": "inbox_item", "reason": "release", "key": "release/<card>", "project_id": null,
     "card": <card number>, "commit": "<40 hex>", "version": "<vMAJOR.MINOR.PATCH>",
     "headline": "Approve release <version> at <first 12 of the commit>", "answered": false,
     "waiting_since": "<time the card was posted>"}

`ADOPTION_SENTENCE` says what the page offers: merging the adoption from its card, which says why when it cannot.
It follows `SIGNIN_SENTENCE` and precedes `QUESTION_SENTENCE` in the precedence.

The top-level `accounts_added` member (#1027) is the sorted, de-duplicated list of the profile names
the owner added from the page and the retained log still holds, from the `accounts_added` argument
(`account_add.added_state`; an empty list when none is given).

The top-level `registration` member (#1052, ADR-console-028, #1053, ADR-console-029) is the entry
`register.view_entry` gives, copied, from the `registration` argument, and null when none is given:
`{"root", "name", "project_id", "status": "running" | "done", "result", "outcome", "headline",
"lines", "note", "at", "plan_id", "state", "questions", "refusal", "line", "refused", "draft",
"draft_more", "adoption", "approve", "cancel", "remote"}`, the owner's latest registration of a repository from the page
(twenty-two keys; `remote`, #1233, is the sentence that the remote could not be read, else null, and
the reduced entry keeps it beside the needs-you line), with the plan's plain open questions and, when the plan refused the last answer, the
refusal's text and the question it answered (`refused`, `{"id", "subject"}`); `draft` is the drafted
contract's lines (`contract_draft.shown`, ADR-console-031; `fact` is true for a derived value, which has no Change) when the latest row holds a draft, else
null; `draft_more` is the counted line for the shown settings outside the main ones
(`contract_draft.more_line`), null when there are none or no draft. `adoption` is the approved adoption's `approve.entry` (#1054) and `approve` the action the
page offers (`approve`, `retry` or null); with an adoption the `lines` are `[]`, `draft` and `draft_more` are
null, and the `line` is the adoption's headline, then its note (ADR-console-037).
The member is the entry given, copied, under three rules (#1085, ADR-console-035). It is null when
the given entry is null, or is `done` and its `root` is the root of a registered project: the
project's entry and the digest say so, and a finished result of a root now registered has nothing
left to say. Else, when any retry, apply, confirm or failure item has a reason in `ASKING_REASONS`
and the entry's `root`, a card already says what is asked, so the entry's `line` is
`NEEDS_LINE` ("Register <name>: needs you"), its `lines` are `[]` and its `note`, `adoption`,
`draft` and `draft_more` null. Otherwise it is a plain copy. A plan question (reason `register`) never reduces the line. `cancel` (#1088) is
true when the page may offer Cancel registration (`register.cancellable`, no run under way); the reduced entry keeps it.

The top-level `pin` member (#1029) is the pin note `pin.note` gives, copied, from the `pin`
argument, and null with no pin. The top-level `pin_launches` member is the sorted list of profiles
under which a new session or manager started while the owner's pin of that profile was in force, from the `pin_launches` argument (`pin.pin_launches` over the retained log; an empty list when none
is given).

The top-level `profile_sessions` member (#1030) maps each profile of the capacity view to the number of
sessions under it that have not ended (`{}` for an empty capacity; a session with no profile counts for
none): the page states it before a removal, since a running session keeps running. The top-level `host` member is the `host` argument, the short name of the machine the console is served from, and null without it; a guest's view is derived without it.

A sprint's `state` is `quota` ("its account has no allowance left until", or "..., reset time unknown" with no known reset) when its manager is `started` and the
capacity view holds an `out` entry for the manager's profile (`manager.quota_wait`), unless the
sprint is waiting on you, closing (fresh), done, drafting, stopping or stopped; `state_until` is
then that entry's `out_until` (null when unknown), else null. Digest and bring-back read the
state without the quota. `view` reads no clock.

`BRIEF_SENTENCE` ("Press Enter to approve the brief for <title>, or write a reply to ask for changes.", with a `_MANY` form) says
what the page offers. An approved or changes-asked brief, or one of a sprint with a stop requested (the console
refuses its decision), is no inbox item; only registered
projects' briefs appear, as for sprints.

Each open question of a shown sprint (`sprints.open_questions`; a registered project, as briefs) is
one entry of `inbox.open` too, after the briefs and before every tracker item, ordered by
`(first_asked or at, sprint_id, round, index)` (a replacing question sorts by the time the question it
replaces was first asked, #2332), and counts in `inbox_items` and the headline; an answered question
is none. Its entry is

    {"type": "inbox_item", "reason": "question", "key": "question/<sprint id>/<round>/<index>",
     "project_id", "sprint_id", "title", "round": <int>, "index": <int>, "blocker": <bool>,
     "blocks": "<text>", "headline": "<ask>", "context": "<text>" | null, "more_questions": 0,
     "questions": [{"question": "<ask>", "options": [<str>, ...], "chosen": null,
                    "recommended": "<option>", "recommended_index": <int>,
                    "needs_words_index": [<int>, ...]}],
     "pictures": [{"id": "<picture id>", "line": "<text>", "pair": "before" | "after" | null}],
     "look": null | {"issue", "pr", "head", "state": "open" | "moved" | "posting" | "failed",
                     "line": <str>, "approve_index": <int> | null},
     "items": [], "answers": [], "answered": false, "waiting_since": "<time it was first asked>",
     "started_by": "<login>" | null, "owner_only"?: true, "consequential"?: true, "credential"?: true,
     "action"?: {"command": "<text>", "approve_index": <int> | null, "line": "<text>"},
     "activate"?: "<40 hex merge>"}

`activate` (#2403) is present only on a question whose manager named the merge it asks the owner to switch on
(`Question.activate`).

`waiting_since` is the time the question was first asked, through its replacements (#2332): a question
that replaces another shows the replaced question's `Question.first_asked`, else the round's own `at`.
`owner_only` is present, and true, only on a question the manager marked for the owner alone
(#1263); a colleague never answers it. `credential` (#2175) is present, and true, only on a question whose `need` is a credential: the
page draws no words box on it and the console refuses typed words (`sprints.CREDENTIAL_ANSWER`). `consequential` is present, and true, on a question the
manager marked consequential and on every look card (a `look`, or a before and an after picture);
the page opens such a card with no option picked (#1265, ADR-console-092). Absent, the card opens
with its recommendation picked, as before. On a consequential card the question's `recommended` and
`recommended_index` are null and `badge_index` (an `int`, present only there) names the option that
carries the Recommended badge, so a page still open from before the mark preselects nothing.

`action` is present only on a question that carries an action (`Question.action`), and such a question is
consequential too. Its `command` is the whole command the owner's approval lets the manager run, never cut
(the card shows exactly what is approved); `approve_index` is the index of the approving option among the
logged options, or null when it is absent; `line` is `answer.ACTION_APPROVES`, naming that option.

`look` (#1260) is null for a question that carries no look. For one that does, `approve_index` is the index
among the logged options of the option that approves the head (the page never starts that option picked, so
an approval is always the owner's own choice; `fix_index` and `changes_index` (#2754) are the same for the card's
`look.fix` and `look.changes` options, present only when the look names them), and `state` is `open`
(`line` is `answer.LOOK_APPROVES`: the console's own words naming the option that approves, the head and
pull request it approves, so a manager's option text cannot hide that choosing it approves), `moved` (the pull request moved or ended before the owner approved; `line` is
`answer.LOOK_MOVED`, or `answer.LOOK_CLOSED` when the found state is not open), `posting` (`line` is
`answer.LOOK_RECORDING`, or for a fix or changes answer (#2754) `answer.LOOK_RECORDING_FIX` or
`answer.LOOK_RECORDING_CHANGES`) or `failed` (`line` is the recorded reason). Each question of
`sprints.pending_looks` (an approval answered but not yet on the tracker) is an entry too, with
`answered` true, `chosen` the option chosen and the `look` above; they are ordered with the open
questions by `(first_asked or at, sprint_id, round, index)` and counted in `inbox_items` and the headline.

Who answered (#2157). Every answered card of a sprint carries `answered_by`, the login of the colleague who
answered it, or null when the owner did (a card nobody answered has no such member): an answered question or look
entry (above) from `Question.answered_by`, an answered tracker item (`inbox.answered`, and a pending item in
`inbox.open`) from the `answered_by` of its `inbox.changed` row, and an answered permission card from the folded
prompt's `by`. A permission card arrives answered through `prompt_items` as an entry with `answered` true: it is an
entry of `inbox.answered`, never counted and never `prompted`. The first answer wins, so the member never changes.

The texts are shown cut, never refused, though a round logged before the limits can exceed them
(ADR-console-027): the ask and the headline to `MAX_ASK_CHARS` (140), `context` to
`MAX_CONTEXT_CHARS` (400), each option and the recommendation to `MAX_OPTION_CHARS` (80), each
with `sprints.cut`; each picture's line to `MAX_PICTURE_LINE_CHARS` (140), and `pictures`
is `[]` when the question has none. A look card that repeats an earlier ask (issue 2546) lists in `pictures` every
picture but those the console matches itself (issue 2674): a picture marked `unchanged` that is on the approved (`posted`)
card of the same project, issue, pull request and the head the look repeats, found by its id
(`card_entries.approved_pictures`, `matched_unchanged`, built once per derive from all its sprints). Its `context` ends
with one line counting those matched pictures (`card_entries.shown_pictures`, `unchanged_line`, `context_text`); a marked
picture that is not matched is listed like any other. `recommended_index` is the recommendation's index among the
logged options, so it names the right option even when two cut options read the same; the owner's
answer is still an option index into the full logged options. `needs_words_index` (a look's `changes` option never in it, #2754) lists, ascending,
the indices among the logged options of the options the manager marked `needs_words` (`[]` when
none): the page refuses such an option until the owner has written words with it.

`QUESTION_SENTENCE` ("Choose an option for <title> with its number and press Enter, or answer in your own
words.", with a `_MANY` form counting the sprints that ask) says what the page offers.

Each open question of a done registration's plan (#1066, ADR-console-029; `registration.status`
is `done` and `registration.questions` is not empty) is one entry of `inbox.open` too, after the
manager questions and before every tracker item, in the plan's order, and counts in `inbox_items` and the headline; a running registration, one with no question and none at all add nothing. Its
entry is

    {"type": "inbox_item", "reason": "register", "key": "register/<plan id>/<index>",
     "project_id": null, "root", "name", "title": "Register <name>", "plan_id", "id", "subject",
     "headline": "<ask>", "why": "<text>" | null, "refusal": "<text>" | null,
     "more_questions": 0, "text": <bool>, "placeholder": "<words>" | null,
     "questions": [] | [{"question": "<ask>", "options": ["<label>", ...], "chosen": null,
                         "recommended": null, "recommended_index": null}],
     "values": ["<value>", ...], "items": [], "answers": [], "answered": false,
     "waiting_since": "<the registration's at>"}

`key` is the plan id and the question's index, so an answer that makes a new plan replaces the
items; `options` are the plan's labels and `values` the values they send, in order, and nothing is
preselected. A question the plan offers no answer to has `questions` `[]`, `values` `[]` and its
`why`, and still counts; `text` is true for a drafted-contract question the owner answers by typing
(a text question with no options is still an item, ADR-console-031) and `placeholder` is
`contract_draft.placeholder(subject)`, the words that card's empty box shows, for a `contract-draft`
text question and null on every other. `refusal` is the registration's refusal on the question
`registration.refused` names and null on every other. The items are never cut and carry no `stale`
or `read_at`. `REGISTER_SENTENCE` ("Choose an option with its number and press Enter.") says what
the page offers; `REGISTER_TYPE_SENTENCE` ("Type the answer on its card and press Enter.") stands
when no register item offers options but one takes a typed answer; `REGISTER_STEP_SENTENCE` ("Each one says what to do next.") stands when no plan
question offers an answer and nothing else is open.

Each retry item a caller passes (`retry_items`; #1055, ADR-console-028) is one entry of
`inbox.open` too: a registration the remote refused after its adoption merged, offering the one
option `Retry`. It is copied as given and not filtered by the registered projects (the project is
not registered yet), sits after the manager questions and before the plan questions, in the order
given, and counts in `inbox_items` and the headline. Its entry is

    {"type": "inbox_item", "reason": "register_retry", "key": "register-retry/<plan id>/<at>",
     "project_id": null, "root", "name", "title": "Register <name>", "plan_id", "id": null,
     "subject": null, "headline": "<name> was not registered: <reason>.", "why": "<note>",
     "refusal": null, "more_questions": 0,
     "questions": [{"question": "<headline>", "options": ["Retry"], "chosen": null,
                    "recommended": null, "recommended_index": null}],
     "values": ["retry"], "items": [], "answers": [], "answered": false,
     "waiting_since": "<at>"}

While one is open the sentence is `REGISTER_SENTENCE`, at the slot it already has (after
`QUESTION_SENTENCE`, before `CHOOSE_SENTENCE`). Without `retry_items` the view is unchanged.

Each apply item a caller passes (`apply_items`; #1073, ADR-console-030) is one entry of
`inbox.open` too: the owner's approval to apply a ready adoption, as the question card
`approve.apply_items` builds. It has reason `register_apply` and the shape of a retry item, with
`lines` (what applying will do, from the plan), `text` false and `values` led by the apply (or
retry) value, then `not_now`. It is copied as given and not filtered by the registered projects,
sits right after the plan questions and before the tracker items, in the order given, and counts
once in `inbox_items` and the headline; it is never cut. While one is open the sentence is
`REGISTER_SENTENCE`, in the slot the retry items use. Without `apply_items` the view is unchanged.

Each confirm item a caller passes (`confirm_items`; #1078, ADR-console-034) is one entry of
`inbox.open` too: the Register card of an already-adopted repository, as `register.confirm_items`
builds it. It has reason `register_confirm`, key `register-confirm/<root>/<at>`, `plan_id` null,
the options `Register it` and `Not now` with the values `register` and `not_now`, and the
folder-trust sentence as its `why`. It is copied as given and not filtered by the registered
projects, sits right after the apply items, and counts once in `inbox_items` and the headline.
While one is open the sentence is `REGISTER_SENTENCE`. It also carries the behind card of a checkout
behind its remote (#1233, ADR-console-070): reason `register_behind`, key `register-behind/<root>/<at>`,
`plan_id` null, the options `Update it` and `Not now` with the values `update` and `not_now`. Without
`confirm_items` the view is unchanged.

Each failure item a caller passes (`failure_items`; #1085, ADR-console-035) is one entry of
`inbox.open` too: a registration that failed in plain words, as `register.failure_items` builds it.
It has reason `register_failed`, key `register-failed/<root>/<at>`, the options `Try again` and
`Not now` with the values `try_again` and `not_now`, the failure's headline and its next step as
`why`. It is copied as given, sits right after the confirm items and before the tracker items, and
counts once in `inbox_items` and the headline. While one is open the sentence is
`REGISTER_SENTENCE`. Without `failure_items` the view is unchanged.

Each trust item a caller passes (`trust_items`; #1078, ADR-console-034) is one entry of `inbox.open`
too: a profile whose folder trust could not be read back, as `folder_trust.items` builds it. It has
reason `trust_failed`, key `trust/<profile>/<root>/<at>`, `project_id` null, the `root`, `profile`
and `command`, the terminal command as its `why`, and the one option `Check again` with the value
`check`. It is copied as given, sits right after the retry items and before the plan questions, in
the order given, and counts once in `inbox_items` and the headline. While one is open the sentence
is `REGISTER_SENTENCE`. Without `trust_items` the view is unchanged.

A project entry is `{"type": "project", "project_id", "root", "quiet",
"open_work", "last_activity", "sprints": [<sprint entry>, ...],
"finished_sprints": null | {"label": "Finished sprints", "count": <int>,
"sprints": [<sprint entry>, ...]}, "outside_sprints": <line>,
"notices": [<notice entry>, ...], "notice_post": <bool>,
"overlaps": [<overlap entry>, ...], "waits": [<wait entry>, ...],
"engine_runs": [<engine run entry>, ...],
["suite_time": {"weeks": [<seconds>, ...], "text": "<text>"},]
"questions": null | {"label": "Questions", "count": <int>,
"threads": [{"id", "questions": [<question entry>, ...], "follow_up": <bool>}, ...]},
"tracker_read": {"ok": <bool>, "read_at": "<ISO time>" | null,
"began_at": "<ISO time>" | null} | null, ["movement_failed": true]}`; a group entry is
`{"type": "quiet_group", "label": "<n> quiet projects", "count": <n>,
"projects": [<project entry>]}`. `project_count` counts registered projects
only. `unmanaged` is always present, possibly empty, sorted by `root`.

    `tracker_read` is the project's last tracker read, copied from its `ReadState` and
    changing no statement, inbox count, headline or sentence. The service sets `read_at` to the time each
    successful read finished and `began_at` to the time it began, before it fetched anything (a read that began
    at or after a moment has seen the tracker as it was then); after a restart `read_at` is the time of the last
    logged change between good and failed reads and `began_at` is null. It is null before any read, never a guessed time.

    `engine_runs` is the `engine_runs` argument's runs of this project as `engine_runs.project_lines` gives them (each with
    its `spend`), in issue order; it is empty without the argument, a run of an unregistered project shows nowhere, and a project with one is active.
    A run stopped with a `need` other than `nothing` shows on its project's run line only and counts nowhere in `inbox_items` or the headline (#2303).
    A run whose stop is no stopped work (`engine_runs.lapsed`, issue 2770, P18: a merged change waiting for a reading, a claim lost while its engine lives or a newer run of its issue moves) shows on no run line and the page adds no line for it: its held checks already show.
    A stopped run whose issue the tracker reads closed (the `closed_issues` argument: a project id to the issue numbers read closed, None
    by default) shows nowhere: no run line, no active project, no count, and its time in the sprint lane and the host totals ends at its last event
    (`sprint_time.place_task(closed=...)`), keeping what was worked; an open or unknown one shows on its project's run line only (#2357).
    With `engine_lines` false (a guest's view) no engine run line is shown or counted, while the states still feed each sprint's movement.

    `suite_time` is present only with a reading (`suite_time.py`): the project's suite seconds over the last weeks, oldest
    first, and the week's change in plain words; the `suite_time` argument of `derive_view` maps a project id to its `SuiteTime`.

    <wait entry> = {"key", "issue": <int>, "url", "until": "<ISO time>" | null, "text": "<text>"}
    <notice entry> = {"id": <int>, "sprint_id", "poster": "<sprint title>",
                      "kind": "claim" | "heads-up" | "hand-off", "kind_text": "<text>",
                      "text": "<text>", "what": "<text>" | null, "until_text": "<text>" | null,
                      "to_text": "<text>" | null, "at": "<time>", "owner": <bool>}
    <live fault entry> = {"id": <int>, "issue": <int>, "observed", "when", "proven",
                          "at": "<time>", "text": "<text>", "hit_text": "<text>", "evidence_text": "<text>"}
    <overlap entry> = {"sprints": [<earlier-started sprint id>, <other sprint id>],
                       "files": ["<path>", ...], "text": "<text>"}
    <sprint entry> = {"type": "sprint", "sprint_id", "title", "goal",
                      "state": "drafting" | "starting" | "on_track" | "waiting" | "quota" | "quiet"
                               | "closing" | "done" | "stopping" | "stopped",
                      "state_text": "<text>",
                      "ball": "manager" | "owner" | "nobody" | "waiting" | "paused" | null,
                      "ball_text": "<text>" | null, "held_since": "<ISO time>" | null, "now_text": "<sentence>" | null,
                      "now_until": "<time>" | null, "now_reason": "<text>" | null, "stated_until": "<time>" | null,
                      "helper": {"kind": "delivery" | "session", "name": "<wait_reason>", "alive": true | false | null,
                                 "since": "<ISO time>", "waited_text": "waited 12 min"} | null,
                      "stated_at", "started_by": "<login>" | null, "age_text",
                      "manager_text": <text> | null,
                      "manager_state": "none" | "started" | "missing" | "gone" | "failed" | "waiting"
                                       | "stalled" | "unavailable",
                      "manager_until": "<time>" | null,
                      "manager_profile": "<the profile the manager's latest start named>" | null,
                      "running": [{"issue": <int>, "run", "started_at": "<ISO time>" | null, "stage_text": "<text>",
                                   "build_wait_since": "<time>" | null}, ...],
                      "retry": <bool>, "move": <bool>,
                      "permission_text": "<bypass|auto>: <reason>" | null,
                      "progress": {"landed", "in_delivery", "queued", "held", "total"} | null,
                      "progress_text": "<text>" | null, "work_text": "<sentence>" | null,
                      "now_titled": <bool>, "legend": [{"group", "count", "text"}, ...] | null,
                      "finished_text": "<sentence>" | null, "next_text": "<sentence>" | null,
                      "done_text": "<text>" | null,
                      "report_groups": [{"group", "text", "issues": [{"issue", "title", "url" | null}, ...]}, ...] | null,
                      "status": "<status line>" | null, "status_at": "<report time>" | null,
                      "next": "<text>" | null, "milestone": "<text>" | null,
                      "tracker_url": "<url>" | null,
                      "issues": [{"issue": <int>, "stage": "<stage>", "stage_text": "<text>"}, ...],
                      "waiting": <int>,
                      "checks": [{"project_id", "key", "issue", "question", "text", "decision"?}, ...],
                      "waits": [<wait entry>, ...],
                      "live_faults": [<live fault entry>, ...],
                      "sessions": [<session entry>, ...],
                      "messages": [<message entry>, ...],
                      "reach_text": "manager not reachable" | null,
                      "tell_text": "<text>" | null, "tell_since": "<ISO time>" | null,
                      "unread_text": "<text>" | null, "unread_since": "<ISO time>" | null,
                      "stoppable": <bool>, "ended_at": "<time>" | null,
                      "stop_text": "<text>" | null,
                      "closing": null | {"at", "summary", "first_line", "differently",
                                         "landed": [<int>], "held": [<int>], "dropped": [<int>],
                                         "counts_text": "<text>",
                                         "missed_needs": [{"issue", "question", "at"}, ...]},
                      "state_until": "<time>" | null,
                      "pictures": [{"id", "line", "pair"}, ...],
                      "goal_pictures": [{"id", "line": "Picture <n> of the goal", "pair": null}, ...],
                      "movement": {"sessions": [{"session_id", "manager": <bool>,
                                                 "read_at": "<ISO time>" | null}, ...],
                                   "nudged_at": "<time>" | null, "base_at": "<ISO time>",
                                   "issues": [<int>], "engine": {"moving": <bool>, "waits": [<wait kind>]},
                                   "engine_issues": [<int>],
                                   "waits": {"ci_at", "commit_at", "release_at", "lock_at":
                                             "<ISO time>" | null}}}
    <message entry> = {"id": <int>, "kind": "approved" | "changes" | "text" | "stop" | "answer",
                       "version": <int> | null, "text": <str> | null, "at": "<time>",
                       "state": "sent" | "picked_up" | "replied" | "not_picked_up" | "waiting",
                       "state_text": "<text>", "state_until": "<ISO time>" | null, "action_text": "<text>" | null,
                       "read_at": "<time>" | null, "reply": <str> | null,
                       "reply_at": "<time>" | null, "words": <str> | null, "new": <bool>,
                       "by": "<login>" | null, "question": <str> | null}
    <line> = {"label": "Outside sprints", "working": <int>, "waiting": <int>,
              "summary": "<text>", "sessions": [<session entry>, ...]}
    <session entry> = {"session_id", "name", "state", "state_text", "cwd",
                       "deliveries": [<delivery entry>, ...]}
    <delivery entry> = {"run_id", "quiet": <bool>, "moved_text": "<text>",
                        "wait_text": "<text>" | null,
                        "summary": "<one sentence>", "moved_at": "<ISO time>",
                        "journal_at": "<ISO time>", "reading_at": "<ISO time>",
                        "issues": [{"issue": <int>, "stage", "stage_text"}, ...]}
    <unmanaged entry> = {"type": "unmanaged", "root": "<repo>", "name": "<name>",
                         "label": "Not yet managed", "outside_sprints": <line>}

`working` counts working sessions and `waiting` counts those waiting for an
answer or a permission. `summary` joins, with ", ", the non-zero parts
"<n> working", "<n> waiting", "<n> stopped on a usage limit", "<n> idle", in
that order, and is "No sessions" with none. Sessions are ordered by state rank
(waiting_answer, waiting_permission, working, limit, idle), then newest
`last_seq`, then `session_id`; `name` is the session's name, else the first 8
characters of its id.

`deliveries` (always present, possibly empty) are the in-flight workflow runs of that listed
session, from the delivery states `derive_view` is given: the states whose `session_id` equals the
session's id, newest `moved_ms` first, then `run_id`; each run's issues are ordered by number.
`quiet` and `moved_text` come from `moved_text(now_ms - latest)` where `latest` is the run's
reading (#1212, ADR-console-005): the journal's `moved_ms` alone for a run outside a running
sprint. A run belongs to the first of the project's shown sprints (newest stated first) that has
not ended and either names one of the run's issue numbers (`sprint_issue_numbers`) or lists the
run's session (a session of its `sessions`, or its `manager_session`); it then also reads the
sprint's own signals for that run alone (`wait_signals` narrowed to the run's issues and session):
the newest of its session's transcript write and running check (with the journal, the run's
`base`), and of CI, a commit, a release step and the land lock of the run's issues. `moved_text`
and `latest` follow `moved_text(now_ms - latest)` as before; the wait is named (`wait_text` set,
`moved_text` equal to it, `quiet` false) only with a clock, when the journal and the session
signals alone are `QUIET_AFTER_MS` old and a wait is not: the first of CI, a commit, a release step
and the land lock (the order of `sprint_wait`) whose time is inside the window. `wait_text` is null
otherwise and always outside a sprint. `summary` is the run as one
sentence, `run_summary(issues, moved_text)`: "<n> issue(s) in delivery: <count> <stage>, ...,
<moved_text>" with the stages in a fixed order and no issue number, or "No issue in delivery yet,
<moved_text>" with none; `reading_at` is the reading's latest movement as an ISO UTC time, which lets
the page age the sentence's end itself, and `moved_at` and `journal_at` are the run journal's own
last movement (`moved_at` keeps the meaning a pinned verify script reads; `reading_at` equals both
outside a sprint). An unmanaged entry's `name` is the last segment of its `root` (the root
itself when it has none). `now_ms` is injected by the
caller (this module still reads no clock) and `None` counts as no time elapsed. The runs of an
ended or unlisted session appear nowhere, and they change no count, summary, order or the
statement. The word "stalled" is never written: a quiet run is only quiet.
`sprints` (always present, possibly empty) are the open sprints `derive_view` is given whose
`project_id` is that project, newest `stated_seq` first; a sprint of a project that is not
registered appears nowhere and changes no count, order or statement. `age_text` is
`age_text(elapsed)`, where `elapsed` is `now_ms` minus the stated time (`None` counts as no time
elapsed). A project with a shown sprint is never quiet and never folded into the quiet group.
`manager_profile` and `running` (#2479) are read by `sprint limits` and drawn nowhere, and `guest.scrub` drops both
(`MANAGER_ONLY_ENTRY`): `manager_profile` is the profile the manager's latest start named, null with none, and `running`
is `SprintEngine.running_view()`, one entry per shown engine run of the sprint that is moving or waiting, with the run
id, its start (the run id's stamp, null for a name that is no run id), its stage text (the wait's words before a first
stage) and, for a run queued for a build slot, the `since` of that wait.

A shown sprint reads its manager's latest report (`SprintState.report`); with none, `progress`,
`progress_text`, `status`, `status_at`, `next`, `milestone` and `tracker_url` are null,
`issues` is `[]` and `waiting` is 0. A sprint ended by a closing report (#980) shows its closing
only: `progress`, `progress_text`, `status`, `status_at` and `next` are null whatever its last report
said, and each of `issues`, ordered by number, is an issue of the closing with its closing stage
(`landed`, `held` or `dropped`) and `stage_text` `went in`, `merged, not yet proven` or `dropped`;
`milestone` and `tracker_url` stay the report's. The report's pictures are shown only while its
status is (a report and no closing), as `pictures`, else `[]`. Each reported issue, ordered by number, has an effective
`stage`: the report's own when it is `landed` or `held` (an outcome the manager reported is kept
against any run), else the stage of the sprint's observation of that issue (`SprintState.observed`),
where a run's `done` reads `closed out` and any other run stage is that stage with its
`stage_text`, else the report's stage. `progress` counts the effective stages: `landed`, `held`,
`queued`, `in_delivery` (every other stage, `closed out` included) and `total`;
`progress_text` is `deliveries.progress_text` of those counts and `legend` is `deliveries.progress_legend` of them
(null exactly when `progress` is). An issue with no observation takes the stage of its engine run (`SprintEngine.stages`) when
that is not `landed`, `held`, `queued` or `dropped`. One classification serves the counts, the legend and the work sentence:
each issue not `dropped` is `landed`, `held`, `queued` or else `delivery`. The work sentence (`deliveries.work_sentence`) names
by issue title (`issue_titles`, project id to issue number to title, read from the tracker, never from the report) the issues
in work, those the latest report moved to landed (`Report.finished`) and the next queued one; a title is left out when it
is missing, names an issue or repeats the sprint's title, and an issue left out is counted, never numbered. `now_text` is that
sentence (or its `NOW_QUIET_TEXT` form) with `now_titled` true when the sprint is progressing and no earlier rule spoke;
`work_text` is the sentence when progressing and `now_text` is some other rule's, else null.
`finished_text` and `next_text` (#1794) are the `Just finished:` and `Next:` clauses of that sentence
(`deliveries.work_parts`), each null when the sprint is not progressing or the clause has nothing to say. `done_text` is
`deliveries.DONE_TEXT` over the landed and the not-dropped issues ("1 of 5 tasks done", `task` when one), null when the sprint is not
progressing. `report_groups` is null then too; otherwise it is the not-dropped issues in the groups `delivery` ("Working now"),
`queued` ("Next"), `landed` ("Done") and `held` ("Waiting for proof it works") in that order, an empty group left out,
each `{"group", "text", "issues": [{"issue", "title", "url"}, ...]}` with `title` the `shown_title` or null and `url`
`ISSUE_URL` over the project's repository slug (`issue_repos`, project id to `owner/name`, the slug the titles were read from; the
project id can differ from it) and the issue number, null while the project's slug is not known. Observations come only from the sprint's fold,
never from the `deliveries` mapping: a run leaves that mapping once its final record exists, while
the fold keeps its last stage and movement, so they outlive the run. `waiting` is the number of
open inbox items of registered projects whose project is the sprint's and whose issue is one of the
report's issues or its `inbox` numbers, plus the sprint's open questions and its answered look cards whose approval is
not yet on the tracker (`pending_looks`, #1260). An open owner check (a
verification prompt or a held-issue review card, ADR-console-051, ADR-console-054) whose `blocking`
list meets none of the sprint's open issues (report issues not landed, held, dropped or closed
out) is not counted and is listed in `checks`
instead; a missing or malformed `blocking` counts as blocking. `checks` is ordered by
`waiting_since` then `key`, and each check stays an inbox item.
A running sprint's movement (#1109, `sprint_quiet_for`) is one reading. With no clock (`now_ms` None) or while one of the
sprint's listed sessions works, it moves. Else it is the latest of the approved brief's time (`decided_at`, else the sent time),
the report's time, the fold's `moved_ms` (the latest movement of any run of the sprint, before or after its report) and the
goal's stated time, plus the wait signals of #1110 (`wait_signals`); it is quiet once `now_ms` minus that reaches
`QUIET_AFTER_MS`. A `failed` manager with no listed session drops only the stated time (a run, report, approval or wait signal
still moves the sprint whatever its order against the failure); with nothing else left it reads quiet at once. The wait signals
are the last time CI ran on a pull request (`ci_ms`), the last time a commit landed on a pull request or a delivery's branch
(`commit_ms`), the last time a release was in progress (`release_ms`) and the last time a delivery of the sprint held or waited
for the land lock (`lock_ms`, #1184), each read from the project's `ProjectMovement`, which keeps the last time a signal was
seen after it disappears. A pull request belongs to the sprint when its issues meet the issues of the report and its `inbox`
numbers; a branch belongs when its issue is one of them; a release belongs whatever the issues. Each signal moves the sprint for
`QUIET_AFTER_MS` after its time. Two session signals (#1185) join the reading the same way: the last time one of the sprint's
sessions wrote its transcript (`output_ms`), and the last time a process under one of them used CPU (`check_ms`), each read from
the project's `ProjectMovement.sessions` associations of this sprint (`sprint_sessions_of`: the session carries the sprint's
manager name, is its `manager_session`, or runs a delivery of one of its issues). A time of a manager session inside
`NUDGE_REPLY_MS` (five minutes) after the sprint's `idle_nudged_at` is its reply to the nudge and moves nothing; a delivery
session's time always does. The two signals add no sentence: they are part of the base reading, so they never name or replace a
wait. An engine run of the sprint's issues (`engine_runs.sprint_engine`) moves it while its line reads moving or waiting, at
once and with no window; a run reading not running, stopped or done adds nothing at once, and the run's session ids
(`RunState.sessions`) are left out of the session signals while a manager's own session counts as before. For an issue an engine
run carries (`SprintEngine.issues`) the forge's pulls, the branches, the land locks and the queue places are not read, the run's
open wait event being its wait; the release reading is read whatever the issues. An engine run the sprint's manager session
started (`RunState.starter`) is the sprint's even when the report does not name its issue (issue 2166): it is read and shown
like the others, and `movement.engine_issues` lists the issues of the runs the sprint reads. `movement.engine` is the sprint's engine
reading. The state's `quiet`, the ball's `nobody` and the now-sentence's `last seen` prefix are all this one reading, and
none decides movement itself.
The state is the first that holds: `stopped_at` is set, `stopped` ("stopped by you"); `stop_at` is
set, `stopping` ("stopping"); the sprint has a closing, `done`; the brief is not approved,
`drafting` ("drafting the brief");
the report's phase is `done` and no question is open and no look approval is still to be recorded, `done`; `waiting` is above 0, `waiting` ("waiting on you (<n>)");
the movement reading is quiet for `STUCK_AFTER_MS` (sixty minutes, ADR-console-042), `quiet` ("quiet for <n> min \u2014 may be stuck"), and from `QUIET_AFTER_MS` up to it `on_track` ("quiet for <n> min"); the
phase is `closing`, `closing`; no report, `starting`; else `on_track` ("on track").
`status_at` is the report's own time, which the page words against its own clock.
`ball`, `ball_text` and `now_text` (#1086) are null for an ended sprint (`ended_at` set); a running sprint has exactly one ball
and a non-empty now-sentence, and `state` and `state_text` are unchanged. `ball` (`sprint_ball`) is the first that holds:
`owner` ("waiting on you") when `waiting` is above 0, the brief waits on the owner (decision none), the sprint is stalled,
`no_progress_shown` holds for it (`no_progress_at` is set and nothing moved or answered since the last nudge, #2399; not while its manager waits on its account's reset, which reads `paused` until the reset), its manager failed to start with no brief (`sprints.failed_start`), the sprint has an open permission
card (`prompted`, #1424; a listed session waiting for an answer or a permission is no longer read here), or its manager cannot
hear the console (below); `manager` ("manager working") while the movement reading moves; else `nobody` ("nothing running, may
be stuck"), except that a stated pause (`paused`, "paused") or a stated wait whose time is ahead (`waiting`, "waiting";
`sprints.stated_hold`, #1380) holds it, after the owner's rules and before the movement reading, until the stated time has
passed. `ball_text` is `sprints.ball_words(ball, manager_working, wait)` (#1799): `BALL_TEXT[ball]`, except that the manager's
reads "manager working" only when a listed session of the sprint's managers is working, else the wait sentence
(`sprint_wait`), else `BALL_MOVING_TEXT`; the nobody ball reads "nothing running" (`BALL_NOBODY_CALM_TEXT`) until the sprint has been quiet for `STUCK_AFTER_MS`, and the desk's turn reads moving until then. `now_text` (`sprint_now`) is the first that holds: a stop requested,
`NOW_STOPPING_TEXT`; a manager that cannot hear the console (#1229: the sprint's manager session has `SessionMovement.held`, its
transcript's last peer message being one the client held and did not deliver), `NOW_DEAF_TEXT`; an open permission card of the
sprint, `NOW_PERMISSION_TEXT`; a manager that failed to start, `NOW_FAILED_START_TEXT` (`state` stays `drafting`); no brief while its first manager waits for an account with room (a recorded `manager.waiting`), `manager.account_out_text` of the wait (`its account has no allowance left until`, or `, reset time unknown`; `now_until` is its `until`, and the turn is paused until it); no brief or
one the owner asked to change, `NOW_DRAFTING_TEXT`; a brief waiting on the owner, `NOW_BRIEF_TEXT`; an open question,
`NOW_QUESTION_TEXT` with the first one's text; a waiting item (`waiting` above 0) while an answered look card's approval failed
to post (#1260), `NOW_LOOK_RETRY_TEXT` (`NOW_LOOK_RETRY_FIX_TEXT` or `NOW_LOOK_RETRY_CHANGES_TEXT` for a fix or changes answer, #2754, by `sprints.look_retry_text`), or is being recorded, `NOW_LOOK_RECORDING_TEXT` (`NOW_LOOK_RECORDING_FIX_TEXT` or `NOW_LOOK_RECORDING_CHANGES_TEXT` for a fix or changes answer, #2754, by `sprints.look_recording_text` of the first pending look); any other waiting item,
`NOW_DECISION_TEXT` (for those three card waits, a stated wait still ahead with its `wait_reason`, #2401, stands in their sentence, `NOW_WAIT_TEXT`
with `now_until` and `now_reason`, after the moving sentence and before `NOW_IDLE_TEXT`, and the rule is `RULE_CARD_WAIT`, whose turn is `paused` and whose label counts the sprint's open cards ("1 card open", quiet; the wait is the manager's, not the reader's); below the stated wait and above `NOW_IDLE_TEXT`, work finished since the sprint's oldest open owner card opened, `Report.finished_at` later than that card's age, a question's `first_asked` else its `at` (an answered look card not yet posted counts) or a record's `waiting_since`, compared as instants, stands in the same sentences as the just-finished clause, `deliveries.work_parts`' second part, the rule still `owner`); a stall, `NOW_STALLED_TEXT`; no progress, `NOW_NO_PROGRESS_TEXT`; a quota wait, `manager.account_out_text` (`now_until` its reset); with a run
that reads `moving` (`SprintEngine.moving_issues`, #2303), the moving sentence (`deliveries.moving_sentence`, "Building 3 issues:
\u201cA\u201d, \u201cB\u201d and 1 more") in place of every sentence above it that is not a stop, a draft or the brief's, and of every
one below it, followed by `; ` and the refusal when the merge was refused; else a shown merge refusal (`sprints.merge_refused`),
`NOW_REFUSED_TEXT` with its reason, below the quota and above every stated hold (#2303; `NOW_QUIET_TEXT` prefixes it when the ball is `nobody`); a stated pause (`sprints.stated_hold`, #1380), `NOW_PAUSED_TEXT` with its reason; a stated wait whose time is ahead
(or with no clock), `NOW_WAIT_TEXT`, with `now_until` its time and `now_reason` its reason (null for a wait stated without one, and
under the moving sentence; beside an open card it stands in the card's sentence only with its reason, above; `stated_until` is the time of that wait whatever sentence shows, which `inbox.next_expected` reads; a typed wait, `Report.wait_helper`, whose helper reads gone, `helper_wait.liveness` False, #2490, holds nothing, as a wait whose time has passed, and the published `helper` is that wait's `{kind, name: wait_reason, alive, since: helper_since, waited_text}` while its time is ahead, else null); an unread message the console delivered
(`sprints.unread`, `delivered_at` set, #1379), `NOW_UNREAD_TEXT`; a wait signal that alone moves
the sprint (`sprint_wait`), the first of `NOW_CI_TEXT`, `NOW_COMMITTING_TEXT`, `NOW_RELEASE_TEXT` and `NOW_LOCK_TEXT` whose
signal is inside the window (`NOW_LOCK_POSITION_TEXT`, the place in the queue, in place of `NOW_LOCK_TEXT` when the sprint's
smallest `ProjectMovement.positions` is known), where an open engine wait of CI or the lock counts as fresh in the same place
with the same words, then a usage limit and a free session slot on this host in the words of the run line
(`engine_runs.wait_text`), a usage limit with `now_until` the earliest end time its runs' lines show (`SprintEngine.later_until`); no report, `NOW_STARTING_TEXT`; else the work sentence (`deliveries.work_sentence`, see the report rules above); prefixed by `NOW_QUIET_TEXT` when the
ball is `nobody`. With work queued, no run moving and the sprint quiet (#2303, `sprint_quiet_for`), `NOW_IDLE_TEXT` writes an open question, a waiting item and the quiet work sentence (the card-wait rules keep `owner`). The sentence is never the status line but for a merge refusal, and never shortened (the page holds it to two lines).
`turn`, `turn_text`, `turn_until`, `turn_to` and `faults_text` (#1806) are null for an ended sprint. `turn` is whose turn it is, decided
by the rule that wrote `now_text` (`sprint_reading` returns the rule beside the sentence; `turns.sprint_turn` maps it, so the label
and the sentence never disagree): `owner` ("waits on you") for an owner rule, `paused` for the manager's quota (its sentence or
move note, or the moving sentence in their place; `turn_until` is the quota's end), a stated pause (no time) or a stated wait still
ahead (`turn_until` is its time) when no run moves, and the usage-limit sentence (`turn_until` is its end, `SprintEngine.later_until`),
`lead` ("waits on the lead") for a shown merge refusal (`sprints.merge_refused`; ranked above a stated pause, a stated wait and a usage limit, below the manager's quota,
which a refusal does not change: it reads paused until its end), else `moving`; a moving run keeps a stated wait, a stated pause and a usage limit from labelling it. `turn_text` is "waits on you", "waits on the lead", "moving on its own" ("may be stuck" when the ball is `nobody`),
"paused" or, with a `turn_until`, "paused until"; "<n> card(s) open" (turn `paused`, no time, #2401) when a stated wait with its reason stands in the sentence of an open card. An `owner` sprint whose cards are all addressed to the colleague who started it
(each within `held_checks.TO_OWNER_AFTER_MS`, and no open tracker item of the owner's among its waiting items; #2402, ADR-console-118) keeps `owner`
and its rank but reads `turn_text` "waits on <login>" with `turn_to` that login (null otherwise); `guest.mark_steer`
rewrites it to "waits on you" for that login, and the page reads the row's now-sentence's "you" and "your" as that login's for every reader but
that login ("waiting for <login>'s approval of the brief"; the login's own page keeps "your"), so no reader sees the owner's approval under a tag naming another person. The count line counts under "wait on you" only what waits on its reader, and a row that waits on someone else is never dropped:
it is counted in the part "<n> waiting, not on you" (#2401), the part that counts a sprint waiting beside open cards. The owner's view counts such a
sprint there (`turns.count_line` with `elsewhere`), because it waits on its colleague. A colleague view's `turns` counts it as it counts every owner-turn sprint, because the view does not know its reader; the page
then rewrites the line by whom each row waits on: "<n> waits on you" for the rows that wait on the reader (`turn_to` is the reader's login), and every other owner-turn row, the owner's with no
`turn_to` and another colleague's with theirs, in "<n> waiting, not on you" with the rows already counted there; no visible row is counted nowhere. A host-slot wait, CI, the land lock and an idle sprint are all moving. A manager's quota wait the console moves itself (`MOVING_TO_ROOM_TEXT`) is moving too, `turn_text` "moving to another account" and `sign` `moving`, never paused: `paused` is only for a sprint someone paused (#2418).
`sign` (#2399, #2452) is what the row's icon shows, null for an ended sprint: the `sign` of the same `turns.READINGS` row that gives the
`turn_text`, which `sprint_entry` copies from the `Turn`, so the words and the icon agree for every reading and work that moves beside
a reading changes neither: `moving` for "moving on its own" and "moving to another account", `nobody` for "may be stuck", `owner` for
"waits on you" and "waits on <login>", `lead` for "waits on the lead", and `paused` for "<n> card(s) open", "paused" and "paused until".
A working manager session, a moving run or a delivery that moved lately no longer changes the sign, and a stated pause beside a moving
run, which reads "moving on its own", signs `moving`; the page draws the play icon only for `moving` (`SIGN_BALLS`).
`turns` (#1806) is null with no running sprint; else over the running sprints of every project entry, quiet groups included,
`text` is the count line (`turns.count_line`: the sprints by turn in rank order, an empty turn left out, "1 waits on you",
"2 wait on you", "1 on the lead", "4 moving on their own", "<n> moving to another account" (#2418: the moving sprints whose `turn_text` is "moving to another account", the console moving the manager itself, counted apart right after the moving part), "<n> may be stuck" (#2270: the moving sprints whose `turn_text` is "may be stuck", counted apart right after the moving part, which counts only the rest and is left out when none is left), "<n> waiting, not on you" (#2401: the paused sprints whose `turn_text` counts open cards, counted apart right before the paused part, which counts only the sprints someone paused), "1 paused until", "<n> paused, the first until" when several are
paused and one has a time, else "<n> paused"), `until` the earliest pause time the line names (the page writes it in weekday form)
and `order` the running sprints' ids by rank owner, lead, moving, paused, in the view's order within a rank (`turns.order`).
`faults_text` is "1 problem users are hitting" or "<n> problems users are hitting" for the sprint's open live faults, null with none.
`lane` (#1795) is `{"stretches": [{"bucket", "from", "to", "open", "words", "label", "until"}, ...]}` for a running sprint with a placed minute in the
last 24 hours, else null (an ended sprint, no ledger kept for its issues, a guest's view, or no `now_ms`). Its stretches come from
`sprint_time.sprint_lane` over the sprint's tasks and its activity (`derive_view`'s `activity`: the working and delivery-moving intervals of the sessions `sprint_session` ties to the sprint (its current manager and any earlier manager the log named for it) and of the deliveries naming its issues, whichever session runs them, drawn as working time just above idle, so a sprint with activity and no engine run has a lane too, #2399) (each shown engine run of its issues, with the events `derive_view`'s `engine_events`
holds for the run id (its child runs' included; only `engine_roots`' own events, when it has the run, end the task), the issue's owner inbox records outside the sprint's check lines, and the sprint's hold history (`SprintState.holds`: each pause, stated wait and merge refusal its reports stated, from the report that first stated it, a repeat never moving it), and, for a sprint a colleague started (`started_by`), its waits on that person (`colleague_waits`, #2458: each open sprint card but a held sprint's, from its `waiting_since`, each answered or withdrawn question, the decided brief and each person check the sprint names, an ended one to its end, each cut at the three days after it began: `sprint_time.colleague_intervals`) drawn as `colleague` just below the owner's rank, in time order, clipped to the 24 hours before `now_ms`: `bucket` is one of `sprint_time.BUCKETS`, `from` and `to` ISO times,
`words` the bucket's words for hover (`LANE_WORDS`; a `colleague` stretch reads "waiting on <login>", the sprint's `started_by`) and `label` the words with the length ("waiting on you 9 h 50") for a stretch of at
least `LABEL_MINUTES` minutes, else null, and `until` the ISO deadline a pause stretch states (a stated wait's time or a usage limit's) when it lies past `to`, else null.
The stretch that runs to now is `open` (#2590): its `to` and `label` are null and its `until` is the stated deadline whole (or null), because each of those would change with `now_ms` alone;
the page draws its end, width, title and "<words> <h> h <mm>" length (from `LABEL_MINUTES` minutes on) from its own clock in `tick`, with the same words, and places every stretch and the axis again then.
Every other stretch ends before now and keeps `to`, `label` and `until` as stated. The inventory of the view's texts computed from `now_ms` for the page (#2590): the open stretch (`to`, width, `label`, `until`'s test) now moves on the page;
what stays server-computed, and so changes with `now_ms` (a due instant of its own, ADR-console-131): the `from` of a stretch begun before the window (the window's start, `LANE_HOURS` back from now) and the lanes' minutes and the `time` sentence that sum the window's stretches (rounded to the hour or minute). A minute no signal places has no stretch (ADR-console-110). The last stretch's bucket agrees with
`turn`: `owner` to owner, `lead` to lead, `paused` to pause, `moving` to a working, merge-line or idle bucket.
`time` (#1795) is null when no sprint has a lane; else `legend` lists every bucket with its words (`LANE_WORDS`, in `sprint_time.BUCKETS`
order) and `text` is the biggest-wait sentence: the minutes of the last 24 hours that the lanes' sprints spent in owner, lead, merge-line
colleague and idle (each colleague ranked apart by login, named in the sentence: "65 hours went on waiting for c1@example.com, mostly p00's Release", and Idle then counts only minutes where no one was asked; each sprint's `sprint_time.lane_minutes`, the same stretches its lane draws, each minute once, not the sum of its tasks, #2399: ADR-console-110's 'a sprint sums its tasks' is stale on this), the largest bucket named with its amount ("12 hours", "1 hour",
"30 minutes") and the sprint with most of that bucket ("12 hours went on waiting for you, mostly p00's Release"), or `NO_WAIT_TEXT`
when none went.
`host_time` (#1796, ADR-console-112; a sprint row counts its lane's minutes, activity included, #2399) is null with no `now_ms`, no kept engine ledger event or in a guest's view (money and time are the owner's);
else `legend` is the same as `time`'s and `today` (UTC midnight to now) and `week` (UTC midnight six days ago to now) are each
`{"buckets": {bucket: minutes}, "unknown", "rows": [{"sprint_id", "project_id", "title", "colleague", "buckets", "unknown"}, ...], "text"}`,
where a row's `colleague` is the login that started its sprint (null for the owner's sprint and the outside row) and its `colleague` bucket holds that sprint's waits on them (#2458), the same minutes the lane draws.
Each running or finished sprint's tasks are placed over the span (`sprint_time.place_task`), each engine run once, for the first sprint (by id) that
shows it; the runs of a registered project no sprint shows are one row with `sprint_id` and `project_id` null and the title `OUTSIDE_TITLE`.
`rows` hold the rows with a placed minute, most waiting first (the wait set `HOST_WAITS`: checking, in line to merge, waiting on you, waiting on a colleague, waiting on the lead and idle or stuck),
and `buckets` and `unknown` are the sums of the rows. A row's `unknown` is `sprint_time.lane_unknown`: the minutes inside its tasks' own spans that its lane (activity
included) places nowhere, each once. `text` is "Most waiting today: checking, 6 h across 2 sprints" (the largest wait bucket by its table label (`LANE_WORDS`; each colleague is ranked apart and named: "waiting on c1@example.com", their rows' `colleague`), its amount, and the sprints with minutes in
it: "in p00's Quiet one" naming the sprint when exactly one has; the 7-day sentence reads "in the last 7 days", an outside row is no sprint), or "Nothing waited today." / "Nothing waited in the last 7 days." when no wait reached half a minute.
`ended_at` is `sprints.ended_at` for every route to done (a stop, a closing, or a latest report of
phase `done`), so the `done` state and `ended_at` never disagree; `stoppable` is true exactly when
the sprint has no stop request, is not stopped and has not ended; `stop_text` is `STOP_FAILED_TEXT`
over `stop_reason` while that is set and the sprint is not stopped, else null; `closing` lists the closing report's issue numbers by stage, ascending, and `counts_text` is `closing_text` of their
counts. `missed_needs` (#2175) lists, in the order asked, one `{issue, question, at}` for each question of
the sprint whose `need` mark has no `start: true`: a need the start missed, whether the question was answered,
withdrawn or still open. A need marked start is never listed. A question a replacing round replaced is listed only when
no other question of the sprint that no round replaced carries a need mark for its issue (the replacement stands for it).
A sprint is finished when it has ended and `now_ms` (not None) is at least `FINISHED_AFTER_MS` past
`ended_at`. Finished sprints leave `sprints` for the project's `finished_sprints` (same order;
null with none): only a sprint that is not finished makes a project active, blocks `quiet` or puts
its brief in the inbox, and a quiet project's entry still carries its `finished_sprints`. A
finished sprint's manager session renders inside it, not in `outside_sprints`.
`unstopped` (always present) lists each pending stop of a registered project that has a `reason`,
ordered by `(failed_at, sprint_id)`, with `text` `UNSTOPPED_TEXT` over that reason; `derive_view`
reads them from its `pending` argument (default none).
`console_faults` (always present, `[]` with none, #2528) lists the console's own faults beside the statement, from the `console_faults` argument of
`derive_view` (a sequence of structured entries, default none): `listing_unreadable {account, root}` has the text `CONSOLE_FAULT_LISTING_TEXT`
(the account's listing could not be read, so managers on it that stopped may not be noticed; `account` is the name the accounts list shows, the profile, and a
colleague's account its profile with the login beside it) and `copy_standing {sprint_id, short_id}` has `CONSOLE_FAULT_COPY_TEXT` (names the sprint by its goal title
with no closing stop and no session code, and says in plain words that, if it is left, two managers answer the same sprint; it names no control).
Each member is `{"kind", "text"}`, a copy fault also with its `sprint_id`, which the page's "Stop the second session" button posts to `POST /api/stop-copy`.
Listing faults come first by `(account, root)`, then copy faults by sprint id. A console fault counts in no `inbox_items` and changes neither the
sentence nor `stale`; it changes the headline only when that would be "You're done for now" or "Nothing needs you": then it is `CONSOLE_FAULT_HEADLINE`,
so the fault leads the statement.
`manager_state`, `manager_text` and `retry` are all `sprints.manager_status` (its docstring holds
the rules, so the view and the service's retry agree) over the sprint, whether it has a listed
session of its own (below), `now_ms` and whether the sprint is in the `gone_sprints` argument of `derive_view` (#2445, the service's
set of open sprints whose started manager reads as gone, `presence.is_gone`); `manager_until` is the `until` of a `waiting` manager or the reset of a `started` manager whose profile is out (whose
`manager_text` is then that wait's words, `manager.account_out_text`), else null. A `moves` note (`capacity.MoveNote`) for the sprint replaces `now_text` with its text and makes
`move` (always present) true when it offers a move: the sprint's manager is out of quota and not moving. `room` (always present, issue 2400) is true when
the sprint is in the `room` argument of `derive_view` (the service's set of open sprints whose manager's account is out while another account has room), false
otherwise and on a guest's view.
`permission_text` (always present) is the mode the manager's settings file was last written
with and its reason (`SprintState.permission`, ADR-console-060), null when the sprint has none
logged. `derive_view(..., managers=False)` is a host that cannot start managers: every sprint is `unavailable` with `UNAVAILABLE_TEXT` and no retry, and the view's top-level `managers` is the flag
(default true).
A listed session of the sprint's project whose name is `manager.session_name(project_id,
sprint_id)` is one of that sprint's `sessions` (ordered and shaped as in the line), not of the
project's `outside_sprints`, and is counted in none of its numbers or its summary; inside a sprint a session waiting for an answer or a permission reads "waiting for an answer" or "waiting for a
permission".
`messages` are the `SHOWN_MESSAGES` (10) newest of the sprint's messages (`SprintState.messages`)
and every older one whose reply is `new`, oldest first (so a reply to an old message is never
cut); a look approval the console still holds (`Message.held`, #1260), the manager's `look-moved` notice (#1260) and an approval the manager picked up without a reply are left out and take no slot, while one
it replied to stays, its reply `new` until a later look and listed in `new_replies`. `approval` is the sprint's earliest approval message as one `messages` entry (same members), whether or not `messages` shows it, else null: the read receipt the verify check reads, which the presentation filter must not hide. `state` is `sprints.message_state` over `now_ms`: `replied` once the manager answered, else `picked_up` once it read the message, else `not_confirmed` (`NOT_CONFIRMED_TEXT`, "not picked up yet: the manager's read did not finish"; #2462, ADR-console-119) once a fetch handed it over and no confirmation came, with no `action_text` because the console nudges again by itself, else `not_picked_up` five minutes after the message was
sent, else `sent`; a nudge never changes it. The pick-up is the minute form (`PICKUP_MINUTE_TEXT`)
exactly when `derive_view(..., nudges=True)` (default; the service passes whether it has a nudger)
and the sprint's manager is a `started` row, else the turn form (`PICKUP_TURN_TEXT`). `state_text` is
`"sent, "` and the pick-up for `sent`, else `PICKED_UP_TEXT`, `REPLIED_TEXT` or
`NOT_PICKED_UP_TEXT`; on an ended sprint a `sent` message reads `SENT_ENDED_TEXT` alone, with no
pick-up promise. With `steps` (#2657: a sprint id to the `movement.OpenStep` the service read from the manager's own transcript) and
a sprint that has not ended whose unread, unheld messages include one with `delivered_at` set (a text message or a card answer), the sprint is in
its step form: a relayed message's pick-up is the fixed `PICKUP_STEP_TEXT` (it names no step), `tell_text` is `TELL_STEP_TEXT` built from the
step's text (the manager is in the middle of a step, named, and reads this when that step ends; no minute and no next turn) and `tell_since` is
the step's start as an ISO time (null in every other case; the page draws the age from its own clock, ADR-console-131). `unread_text` and `unread_since` (#2657) are `UNREAD_DELIVERED_TEXT` (in the step form `UNREAD_STEP_TEXT` built from the same step text, its start being `tell_since`; the page draws neither) and the earliest `delivered_at` once `sprints.confirmed_unread_since` finds a delivered message still unread (the relay confirmed it `CONFIRMED_UNREAD_AFTER_MS` ago or more), else null, and null on an ended sprint; the guest scrub replaces the step form with `UNREAD_STEP_GUEST_TEXT`. Without such a step or such a message the
minute and turn forms below stay. An unread, unheld message of a sprint whose manager waits on its account's reset (`waits_on_reset`,
issue 2400; not on an ended sprint) is `waiting` instead of `sent` or `not_picked_up`, whatever its age: `state_text`
`MESSAGE_WAITING_TEXT` ("waiting for the manager's return"), `state_until` the reset (null when unknown, else null for
every state), and no `action_text`. `action_text` is null unless the message is `not_picked_up` on a sprint that has
not ended (an ended one has no Tell box and no stop or drop control to point at); then
`RETRY_ACTION_TEXT` when the sprint's `retry` is true, else `NUDGE_ACTION_TEXT` with the minute
pick-up, else `TURN_ACTION_TEXT`. `tell_text` is null for an ended sprint, else `TELL_STEP_TEXT` in the step form, else `TELL_MINUTE_TEXT` or
`TELL_TURN_TEXT` by the same pick-up (the page adds no colour to any of them). `reach_text` is `UNREACHABLE_TEXT` once `sprints.unreachable` holds, else null; it never
changes `retry` and never hides a message.
`words` is the message's own `words` (the owner's words sent with an option, on an `answer`
message), else null; the page reads the option and the words together.
`new` is true exactly when the message has a `reply_at` and `derive_view(..., looked=<ISO time>)`
(the owner's last look; the service passes its own) is None or earlier than `reply_at`, compared as
aware datetimes. `new_replies` (always present, possibly empty) lists every message entry with `new`
true across the built project entries (their `sprints`, ended ones included, and
`finished_sprints.sprints`; a sprint of an unregistered project is never built, so never listed),
ordered by `(reply_at, message_id)`. `new_replies_text` is null with none, `NEW_REPLY_TEXT` over
the sprint's title with one and `NEW_REPLIES_TEXT` over the count with more. A reply never changes
`statement`: it is not an inbox item, and a later look clears `new` with no other write.
`recent_projects` is every registered project id, newest `last_seq` first, then `project_id`
(always present, possibly empty); it derives from the states alone.
Every project entry, quiet ones and those inside a quiet group too, carries `notices`: the open
notices (`open_notices`, so never a withdrawn or an ended one) of every sprint the view is given for
that project, its drafted and its finished sprints, newest first by descending `id` across all of
them, `[]` when none is open. `poster` is the posting sprint's title, `kind_text` is
`NOTICE_KIND_TEXT` of the kind, `what` is a claim's `what` and else null, `until_text` is
`NOTICE_UNTIL_TEXT` over a claim's `until` and else null, and `to_text` is null unless the notice
is a hand-off: then `NOTICE_OWNER_TEXT` when it is to the owner, `NOTICE_FOR_TEXT` over the title
of the target when it is to a sprint in the given sprints, else `NOTICE_OTHER_TEXT`. `at` is the
notice's own time, unchanged: the page ages it with its own clock. A notice is never an inbox item
and changes no count, headline, sentence or `stale` (#1119).
Every project entry, quiet ones and those inside a quiet group too, carries `overlaps` after
`notice_post`: one entry for each reading of `claim_overlaps` over the project's open claims
(`project_notices` of its drafted and finished sprints, so a withdrawn claim or one whose slice
landed gives none) whose rule is `OVERLAP_UNSETTLED`, in `claim_overlaps` order, `[]` when none.
`sprints` are the reading's two sprint ids, the earlier-started first, `files` its files and `text`
is `OVERLAP_UNSETTLED_TEXT` over the two sprints' titles in that order and the files joined with
`", "`. A settled overlap gives no entry. An overlap entry is never an inbox item and changes no
`inbox`, count, headline, sentence or `stale` (#1347, ADR-console-085).
Every sprint entry, running or finished, carries `live_faults`: the sprint's standing live-fault
declarations (`open_faults`, so never a withdrawn one) in id order, `[]` when none. `text` is
`LIVE_FAULT_TEXT` over the issue, `observed`, `when` and `proven`; `hit_text` (#1794) is `LIVE_FAULT_HIT_TEXT` over `observed`
("Users hit: <observed>") and `evidence_text` is `LIVE_FAULT_EVIDENCE_TEXT` ("Seen <when> on #<issue>, proven by <proven>"); `at` is the declaration's own time, unchanged. A live fault is never an inbox item and changes no `inbox`, count, headline, sentence or
`stale` (#1432).
Every entry carries `owner`, false for a sprint's notice. The project's open owner notices
(`owner_notices`, a map from project id to its folded owner notices, default none; only
`open_owner_notices` of them, so never a withdrawn one) join the same list, ordered by `id` with the
sprints' ones: an owner entry is `{"id", "sprint_id": null, "poster": NOTICE_YOU_TEXT, "kind":
"heads-up", "kind_text": "Heads-up", "text", "what": null, "until_text": null, "to_text": null,
"at", "owner": true}` (#1120). Every project entry also carries `notice_post`: true when one of its
open (not finished) sprints `takes_notices`, so the page offers the owner's post, and false for a
quiet project, one whose only sprints are finished or stopping, and every entry in a quiet group.
The view's top level carries `console_questions` (#2626, ADR-console-138): the threads of the questions asked under
`project_question.ALL_PROJECTS` ("*"), shaped like a project entry's `questions` below (null when none), with no goal,
sprint message or delivery beside it. `derive_view` never writes the top-level `question_live` member (#2818, ADR-console-143): the console's service
splices it into the owner's served bytes between passes, a map from a project id (or `ALL_PROJECTS`) to that project's `questions` member as
`question_member` draws it from the progress held at that moment, and drops a project's entry when a pass has drawn the write that made it.
A guest's view never carries it.
Every project entry, quiet ones and those inside a quiet group too, carries `questions`
(`project_questions`, a map from project id to its folded `AskedQuestion`s, default none): null
when the project has no question, else `{"label": QUESTIONS_LABEL, "count", "threads"}` with one
thread per `project_question.threads` group, newest first by the last question's `seq`, `count`
their number. A thread is `{"id", "questions", "follow_up"}`: `id` is its first question's
`thread_id` (its own id when it has none), `questions` its question entries ascending by `seq`, and
`follow_up` true exactly when its last question is answered and, on the owner's view, the owner asked the thread (#1178, ADR-console-059; a colleague's thread on the owner's page is not the owner's to continue, `THREAD_NOT_YOURS`, #2625).
A question entry is `{"id", "question", "asked_at",
"state": "working" | "answered" | "timed_out" | "failed", "state_text", "answered_at": <time> |
null, "answer": <str> | null, "read_text", "ran_text", "unknown_text", "back_text",
"back_choices", "production_text", "request_key", "deep", "spend_text", "deep_offer", "deep_text", "doing_text",
"shown_answer", "stopped_text"}`.
`state_text` is `ASK_WORKING_TEXT` (`ASK_DEEP_WORKING_TEXT` for a working deeper question), `ASK_ANSWERED_TEXT`, or
for a timed-out or failed question `ASK_TIMED_OUT_TEXT` or `ASK_FAILED_TEXT` and `": "` and the
reason when the reason is a non-empty string, else the bare text. The last seven members are null unless the question is
answered: `answer` is the parsed answer part, `read_text`, `ran_text`, `unknown_text` and
`back_text` are `ASK_READ_TEXT`, `ASK_RAN_TEXT`, `ASK_UNKNOWN_TEXT` and `ASK_BACK_TEXT` over their
part and each null when the part is, `back_choices` is the back part's choices as a list (empty
when it has none), and `production_text` is the parsed production line as is. `deep` is the question's
deeper flag. `spend_text` is `ASK_SPENT_TEXT` over the tokens (thousands commas) and dollars (two
decimals) of `question_spend` (the question's own session in the spend view's days), set on every
question that is no longer working, answered, failed or timed out alike, and null while it works or when
that spend is unknown or has no tokens. `deep_offer` is true exactly when the question is its thread's
last, answered with a non-empty parsed answer, and not deep (and, on the owner's view, in a thread the owner asked); `deep_text` is then `ASK_DEEP_ESTIMATE_TEXT`
over the integer mean tokens and mean dollars of the project's newest `DEEP_ESTIMATE_COUNT` deeper
questions that are not working and spent above 0 tokens, or `ASK_DEEP_NO_ESTIMATE_TEXT` when none did
(`DEEP_TIMEOUT_SECONDS // 60` minutes), and null otherwise.
`question_progress` (#2783, ADR-console-142; a map from question id to `QuestionProgress`, the `project_question.Progress` the console
holds in memory for a running question and whether the session stopped, default none) adds three members, each null otherwise:
`doing_text` is the working question's doing-line, one of `project_question.DOING_TEXTS`; `shown_answer` is the answer part of
`project_question.progress_text` (null when empty) for a working question, or for a failed or timed-out one that kept shown text;
`stopped_text` is `ASK_STOPPED_MIDWAY_TEXT`, one plain sentence with no reason, on a failed or timed-out question whose session had written anything (shown or still waiting for its pair). An answered question
ignores its progress: the stored row is drawn, through `project_question.shown_text`, so a secret split over two lines is drawn on
neither half while the stored answer keeps both (a follow-up and the refusal checks still read the stored text). A colleague's view
(`guest.scoped` keeps only the progress of their own questions) says a stopped question's `state_text` as it always did, without the stored
reason, and `stopped_text` never carries it.
A question is never an inbox item; it changes no count, headline, sentence, `stale`, `quiet` or
order (#1177, #1178, ADR-console-059).
Every comparison of `now_ms` with a threshold names the instant it next flips to `clock_due` (#2590, ADR-console-131): the
quiet reading (`sprint_quiet_for`, `QUIET_AFTER_MS`, its minutes text), `fresh_wait`, a run's moved text, `waits_on_reset`,
`stated_hold`, `manager_status`'s overdue time, a message's pick-up time, the held sprint's hour, `_finished`, a goal's age text,
the check cards' three days (`held_checks.addressed`) and UTC day, an engine run shown for a day after it ended, an activation
outcome's day, and the lanes' and host time's windows, which slide with the clock (to the minute: a stretch cut at the window's
start reads from that minute's start). `derive_view` run in a `clock_due.collecting()` block gives the earliest of them, and the view
is byte-equal at every instant before it.
`encode_view` writes sorted keys, compact separators, non-ASCII kept, NaN
refused, no newline.
"""

import json
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import NamedTuple

from agent_tools.console import (
    card_entries, card_parts, clock_due, contract_draft, conversations, cpu_parts, engine_runs as engine_runs_module, held_checks,
    helper_wait, home, inbox, outcomes,
    project_question, question_records, spend as spend_module)
from agent_tools.console import deliveries as work_words
from agent_tools.console.activation import Activation
from agent_tools.console.activation_run import LastRun
from agent_tools.console.activity import Fold as ActivityFold
from agent_tools.console.capacity import EMPTY, MoveNote
from agent_tools.console.deliveries import (
    DONE as RUN_DONE,
    QUEUED,
    QUIET_AFTER_MS,
    DeliveryState,
    moved_text,
    run_summary,
    stage_text, stage_words,
)
from agent_tools.console.event_log import (
    Event, INBOX_ACTIVATED, INBOX_CHANGED, INBOX_GONE, INBOX_SEEN, PROJECT_QUESTION_ANSWERED,
    PROJECT_QUESTION_ASKED, PROJECT_QUESTION_DELETED, PROJECT_QUESTION_KEYED,
    PROJECT_UNREGISTERED as UNREGISTERED)
from agent_tools.console.manager import (
    ACCOUNT_OUT_PREFIX, ACCOUNT_OUT_TEXT, ACCOUNT_OUT_UNKNOWN_TEXT, NO_ACCOUNT_REASON, Wait, account_out_text, is_manager_session, listed_working, live_profile, plain_reason, quota_wait, session_name)
from agent_tools.console.movement import NUDGE_REPLY_MS, OpenStep, ProjectMovement, SessionMovement
from agent_tools.canonical import parse_rfc3339_utc
from agent_tools.console import hours_keep, sprint_time
from agent_tools.console.suite_time import SuiteTime, wire as suite_time_wire
from agent_tools.console.turns import (
    RULE_LATER,
    RULE_MOVED,
    RULE_OTHER,
    RULE_CARD_WAIT,
    RULE_OWNER,
    RULE_PAUSED,
    RULE_QUOTA,
    RULE_REFUSED,
    RULE_STOPPING,
    RULE_WAIT_UNTIL,
    count_line,
    faults_text,
    order as turn_order,
    sprint_turn,
)
from agent_tools.console.sessions import (
    ENDED,
    IDLE,
    LIMIT,
    STATE_TEXT,
    WAITING_ANSWER,
    WAITING_PERMISSION,
    WORKING,
    SessionState,
    at_ms as _at_ms,
)
from agent_tools.console.sprints import (
    confirmed_unread_since,
    APPROVED,
    BALL_MANAGER,
    BALL_NOBODY,
    BALL_OWNER,
    BALL_PAUSED,
    BALL_WAITING,
    ball_words,
    CHECK_LINE_TEXT,
    CLOSED_OUT,
    CLOSING,
    CLOSING_TEXT,
    DONE,
    DONE_TEXT,
    DRAFTING,
    DRAFTING_TEXT,
    DROPPED,
    FAILED,
    FINISHED_AFTER_MS,
    HELD,
    LANDED,
    LOOK_FAILED,
    MAX_ASK_CHARS,
    MAX_CONTEXT_CHARS,
    MAX_OPTION_CHARS,
    MAX_PICTURE_LINE_CHARS,
    MESSAGE_APPROVED,
    MESSAGE_LOOK_MOVED, MESSAGE_RUN_STOPPED, MESSAGE_STEPS,
    NO_PROGRESS_TEXT,
    UNWAKEABLE_AFTER,
    UNWAKEABLE_STEPS,
    UNWAKEABLE_TEXT,
    UNWAKEABLE_WHAT,
    UNWAKEABLE_WHAT_THEIRS,
    UNWAKEABLE_WHY_YOU,
    unwakeable_since,
    NUDGE_ACTION_TEXT,
    NONE,
    MESSAGE_WAITING,
    MESSAGE_WAITING_TEXT,
    NOT_PICKED_UP,
    NOT_ANSWERED,
    NOT_ANSWERED_TEXT,
    NOT_CONFIRMED,
    NOT_CONFIRMED_TEXT,
    NOT_PICKED_UP_TEXT,
    NOW_BRIEF_TEXT,
    NOW_CI_TEXT,
    NOW_COMMITTING_TEXT,
    NOW_DEAF_TEXT,
    NOW_DECISION_TEXT,
    NOW_DRAFTING_TEXT,
    NOW_FAILED_START_TEXT,
    NOW_LOCK_POSITION_TEXT,
    NOW_LOCK_TEXT,
    NOW_NO_PROGRESS_TEXT,
    NOW_UNWAKEABLE_TEXT,
    NOW_PAUSED_TEXT,
    NOW_PERMISSION_TEXT,
    NOW_QUESTION_TEXT,
    NOW_IDLE_TEXT,
    NOW_QUIET_TEXT,
    NOW_REFUSED_TEXT,
    NOW_RELEASE_TEXT,
    NOW_STALLED_TEXT,
    NOW_STARTING_TEXT,
    NOW_UNREAD_TEXT,
    NOW_STOPPING_TEXT,
    NOW_WAIT_TEXT,
    ON_TRACK,
    ON_TRACK_TEXT,
    PAUSED,
    PICKED_UP,
    PICKED_UP_TEXT,
    PICKUP_MINUTE_TEXT,
    PICKUP_STEP_TEXT,
    PICKUP_TURN_TEXT,
    QUIET,
    QUIET_FOR_TEXT,
    QUIET_TEXT,
    QUOTA,
    REPLIED,
    REPLIED_TEXT,
    RETRY_ACTION_TEXT,
    SENT,
    SENT_ENDED_TEXT,
    STARTED,
    STARTING,
    STARTING_TEXT,
    STOP_FAILED_TEXT,
    STOPPED,
    STOPPED_TEXT,
    STOPPING,
    STOPPING_TEXT,
    STUCK_AFTER_MS,
    TELL_MINUTE_TEXT,
    TELL_STEP_TEXT,
    TELL_TURN_TEXT,
    TURN_ACTION_TEXT,
    UNREAD_DELIVERED_TEXT,
    UNREAD_STEP_TEXT,
    UNSTOPPED_TEXT,
    WAITING,
    WAITING_TEXT,
    UNREACHABLE_TEXT,
    Closing,
    Message,
    Notice,
    Question,
    QuestionPicture,
    PendingStop,
    SprintState,
    WAIT_UNTIL,
    age_text,
    fault_entry,
    closing_text,
    cut,
    ended_at,
    failed_start,
    goal_title,
    is_look,
    look_recording_text,
    look_retry_text,
    manager_status,
    merge_refused,
    message_state,
    open_questions,
    pending_looks,
    open_faults,
    open_owner_notices,
    sprint_title,
    stated_hold,
    takes_notices,
    takes_questions,
    unread,
    unreachable,
)
from agent_tools.verification import verify_owner

SHOWN_MESSAGES = 10
GOAL_PICTURE_LINE = "Picture {n} of the goal"
REGISTERED = "project.registered"
FOLD_AFTER = 3
NEW_REPLY_TEXT = "New reply from the manager of {title}"
NEW_REPLIES_TEXT = "{n} new replies from managers"
HEADLINE = "Nothing needs you"
OUTSIDE_LABEL = "Outside sprints"
CLOSING_OUTCOME_TEXT = {LANDED: "went in", HELD: "merged, not yet proven", DROPPED: "dropped"}
FINISHED_LABEL = "Finished sprints"
QUESTIONS_LABEL = "Questions"
UNMANAGED_LABEL = "Not yet managed"
LIVE_FAULT_TEXT = "Fault users meet now in production on #{issue}: {observed}, seen {when}, proven by {proven}"
LIVE_FAULT_HIT_TEXT = "Users hit: {observed}"
LIVE_FAULT_EVIDENCE_TEXT = "Seen {when} on #{issue}, proven by {proven}"
ISSUE_URL = "https://github.com/{repo}/issues/{issue}"
OVERLAP_UNSETTLED_TEXT = card_entries.OVERLAP_UNSETTLED_TEXT
ASK_WORKING_TEXT = "Working on it"
ASK_ANSWERED_TEXT = "Answered"
ASK_TIMED_OUT_TEXT = "Timed out"
ASK_FAILED_TEXT = "Could not answer"
ASK_READ_TEXT = "Read: {text}"
ASK_RAN_TEXT = "Ran: {text}"
ASK_UNKNOWN_TEXT = "Could not find out: {text}"
ASK_BACK_TEXT = "Question for you: {text}"
ASK_DEEP_WORKING_TEXT = "Digging deeper"
ASK_STOPPED_MIDWAY_TEXT = "It stopped before it finished."
ASK_SPENT_TEXT = "Spent about ${dollars}"
ASK_DEEP_ESTIMATE_TEXT = ("Dig deeper asks again on a stronger model for up to {minutes} minutes. "
                          "Earlier deeper answers here spent about ${dollars} each.")
ASK_DEEP_NO_ESTIMATE_TEXT = ("Dig deeper asks again on a stronger model for up to {minutes} minutes. "
                             "No earlier deeper answer here to estimate its spend from.")
DEEP_ESTIMATE_COUNT = 5
_ASK_STATE_TEXT = {project_question.WORKING: ASK_WORKING_TEXT,
                   project_question.ANSWERED: ASK_ANSWERED_TEXT,
                   project_question.TIMED_OUT: ASK_TIMED_OUT_TEXT,
                   project_question.FAILED: ASK_FAILED_TEXT}

_RANK = {state: rank for rank, state in enumerate(
    (WAITING_ANSWER, WAITING_PERMISSION, WORKING, LIMIT, IDLE))}
_WAITING = (WAITING_ANSWER, WAITING_PERMISSION)
_SUMMARY_PARTS = (
    ("working", (WORKING,)),
    ("waiting", _WAITING),
    ("stopped on a usage limit", (LIMIT,)),
    ("idle", (IDLE,)),
)
CONSOLE_FAULT_LISTING_TEXT = (
    "The sessions of {account} could not be read, so managers on it that stopped may not be noticed")
CONSOLE_FAULT_COPY_TEXT = (
    "A second manager may be running for {title}: if it is left, two managers answer the same sprint")
CONSOLE_FAULT_HEADLINE = "The console has a fault"
STALE_HEADLINE = "The tracker cannot be read"
ALL_OUT_HEADLINE = "No account has allowance left"
ALL_OUT_SENTENCE = "Everything resumes when the first account's allowance comes back; nothing is asked of you."
NEEDS_SENTENCE = "Answer each one on GitHub: its card has the link."
RELEASE_SENTENCE = "Approve or decline the release on its card."
# Each sentence about sprint cards is two templates: `X_SENTENCE` for one sprint, naming its title, and `X_SENTENCE_MANY`
# for several, saying how many (`named_sentence` fills them). None says "the manager" or "the sprint" bare (#2402).
BRIEF_SENTENCE = "Press Enter to approve the brief for {title}, or write a reply to ask for changes."
BRIEF_SENTENCE_MANY = "Press Enter to approve a brief, or write a reply to ask for changes, in each of {n} sprints."
QUESTION_SENTENCE = "Choose an option for {title} with its number and press Enter, or answer in your own words."
QUESTION_SENTENCE_MANY = ("Choose an option with its number and press Enter, or answer in your own words, "
                          "in each of {n} sprints.")
MANAGER_SENTENCE = "Try again to start a new manager for {title}, or drop it."
MANAGER_SENTENCE_MANY = "Try again to start a new manager, or drop it, in each of {n} sprints."
PROGRESS_SENTENCE = "Tell {title}'s manager to continue, or drop it."
PROGRESS_SENTENCE_MANY = "Tell a manager to continue, or drop it, in each of {n} sprints."
UNWAKEABLE_SENTENCE = "Send the message to {title} again, or drop it."
UNWAKEABLE_SENTENCE_MANY = "Send the message again, or drop it, in each of {n} sprints."
MOVING_TO_ROOM_TEXT = f"{ACCOUNT_OUT_PREFIX}; the console is moving the manager to an account with room"
ACCOUNT_OUT_HEADLINE = "{title} waits for its account to reset"
OPTIONAL_HEADLINE = "Nothing needs you; {n} optional {steps}"
FAILED_START_HEADLINE = "The manager for {title} failed to start."
SENTENCE_STOPS = " .!?"
FAILED_START_SENTENCE = "Retry to start a manager for {title}, or drop it."
FAILED_START_SENTENCE_MANY = "Retry to start a manager, or drop it, in each of {n} sprints."
SIGNIN_HEADLINE = "Sign in to {profile} again"
SIGNIN_FIRST_HEADLINE = "Sign in to {profile}"
SIGNIN_SENTENCE = "Press Sign in, then finish signing in in your browser."
DEAF_SENTENCE = "Bring {title}'s manager back, or drop it."
DEAF_SENTENCE_MANY = "Bring a manager back, or drop it, in each of {n} sprints."
DEAF_HEADLINE = "A sprint's manager cannot hear the console"
DEAF_HEADLINE_MANY = "{n} sprints' managers cannot hear the console"
PERMISSION_SENTENCE = "Allow {title}'s command once or refuse it on its card."
PERMISSION_SENTENCE_MANY = "Allow each command once or refuse it on its card, in {n} sprints."
# The owner's view of a sprint card addressed to a colleague (#2402, ADR-console-118): open, uncounted, after the owner's.
WAITS_ON_TEXT = "Waits on {login}; you may answer too"
COLLEAGUE_SENTENCE = "1 card waits on {logins}"
COLLEAGUE_SENTENCE_MANY = "{n} cards wait on {logins}"
ADOPTION_SENTENCE = "Merge the adoption from its card; when it cannot be merged there, the card says why."
REGISTER_TITLE = "Register {name}"
REGISTER_SENTENCE = "Choose an option with its number and press Enter."
REGISTER_STEP_SENTENCE = "Each one says what to do next."
ADOPTING_SENTENCE = "An adoption is under way; nothing is waiting on you."
ASKING_REASONS = ("register_failed", "register_apply", "register_retry", "register_confirm",
                  "register_behind")
NEEDS_LINE = "Register {name}: needs you"
REGISTER_TYPE_SENTENCE = "Type the answer on its card and press Enter."
CHOOSE_SENTENCE = "Choose an option with its number and press Enter, or answer on GitHub."
ANSWER_SENTENCE = "Answer it here, or on the tracker."
WAIT_TEXT = {
    "window_opening": "Waiting for the next check that it works in real use to start its wait: what it waits for has been seen",
    "not_released": "Waiting for the release to be seen: no release yet includes its merge",
    "not_deployed": "Waiting for the deploy to be seen: no deploy is known to include its merge",
    "ci_not_passed": "Waiting for GitHub's automatic checks to pass on the latest version of the change",
    "unknown": "Waiting: the tracker could not say whether it is due yet",
    "no_when": "Waiting with no date: its wording states a wait, but its check after release names no date for that wait",
    "due": "Due now: the next check that it works in real use asks you here",
    "due_command": ("Due now: the next check that it works in real use asks you here, "
                    "unless it refuses the command as not one of its own"),
}
STALE_SENTENCE = ("The tracker could not be read for {projects}; "
                  "each item shows when it was last read.")
UNREAD_DECISION = "A decision waits on the tracker, but its questions could not be read."
HELD_CHECKS_ONE = "1 check needs a person"
HELD_CHECKS_MANY = "{n} checks need a person"
WITH_COLLEAGUE_TEXT = "With {who} until {date}; it comes to you if it is still open then."
WITH_COLLEAGUE_UNDATED = "With {who}."
INBOX_HEALTH = "inbox.health"
ACTIVATE_COMMAND = "just switch"
ACTIVATION_TEXT = "A console change merged at {commit} is not active on this host."
ACTIVATION_TOOLING_TEXT = "A change to the agent tooling merged at {commit} and is not active on this host."
ACTIVATION_CONFIGURATION_TEXT = "A change to the host configuration merged at {commit} and is not active on this host."
AGENT_TOOLING = ("python/", "home/common/agent-", "home/common/claude-code/", "home/common/codex/",
                 "patches/agent-plugins/", "lib/agent-")
ACTIVATING_TEXT = "Switching this computer to the new version ({commit}). The console may restart before it reports."
ACTIVATED_TEXT = "Switched this computer to the new version ({commit})."
ACTIVATION_FAILED_TEXT = "Switching this computer to the new version ({commit}) failed: {reason}. {next_step}"
ACTIVATE_LABEL = "Activate"
OUTCOME_MS = 24 * 3600 * 1000
SHARING_OFF = MappingProxyType({
    "shared": False, "tailnet": None, "colleagues": [], "state": "off", "last_request": None,
    "socket": None, "other_device_seen": False})


@dataclass(frozen=True)
class ProjectState:
    project_id: str
    root: str
    last_seq: int
    last_at: str
    open_work: int = 0


def project_states(
    events: Iterable[Event],
    states: Mapping[str, ProjectState] | None = None,
) -> dict[str, ProjectState]:
    result = dict(states or {})
    for event in events:
        project = event.project
        if event.kind == REGISTERED and project is not None:
            previous = result.get(project)
            result[project] = ProjectState(
                project, event.payload["root"], event.seq, event.at,
                previous.open_work if previous else 0)
        elif event.kind == UNREGISTERED:
            result.pop(project, None)
        elif event.kind in (PROJECT_QUESTION_ASKED, PROJECT_QUESTION_ANSWERED, PROJECT_QUESTION_KEYED,
                            PROJECT_QUESTION_DELETED):
            continue
        elif project in result:
            result[project] = replace(
                result[project], last_seq=event.seq, last_at=event.at)
    return result


@dataclass(frozen=True)
class InboxRecord:
    item: dict
    waiting_since: str
    updated_at: str
    answered_at: str | None = None
    ready_since: str | None = None
    activated_at: str | None = None


def _became_ready(payload: Mapping) -> bool:
    """Whether the item `payload` is open, has no open blocker and does not wait: it can be answered."""
    return (payload.get("answered") is not True and not inbox.is_not_ready(payload)
            and not isinstance(payload.get("wait"), Mapping))


def is_waiting(item: Mapping) -> bool:
    """Whether `item` is an owner check that waits (a `wait` member) and is not answered. No clock is read."""
    return isinstance(item.get("wait"), Mapping) and not item.get("answered")


def _wait_entry(record: InboxRecord) -> dict:
    item, wait = record.item, record.item["wait"]
    reason, until, what = wait.get("reason"), wait.get("until"), wait.get("what")
    dated = reason in ("not_before", "window") and isinstance(until, str) and isinstance(what, str)
    text = WAIT_TEXT["unknown"] if not isinstance(reason, str) else WAIT_TEXT.get(reason, WAIT_TEXT["unknown"])
    return {"key": item["key"], "issue": item.get("issue"), "url": item.get("url"),
            "until": until if dated else None, "text": what if dated else text}


@dataclass(frozen=True)
class ReadState:
    ok: bool
    read_at: str | None
    began_at: str | None = None


def inbox_records(
    events: Iterable[Event],
    records: Mapping[tuple[str, str], InboxRecord] | None = None,
) -> dict[tuple[str, str], InboxRecord]:
    """Records keyed by (owning project, item key): item keys are global to a repository,
    and two registered projects can resolve to the same one."""
    result = dict(records or {})
    for event in events:
        if event.kind == UNREGISTERED:
            result = {k: record for k, record in result.items()
                      if k[0] != event.project}
            continue
        if event.kind not in (INBOX_SEEN, INBOX_CHANGED, INBOX_GONE, INBOX_ACTIVATED):
            continue
        name = event.payload.get("key")
        if not isinstance(name, str) or event.project is None:
            continue
        key = (event.project, name)
        if event.kind == INBOX_ACTIVATED:
            record = result.get(key)
            comment = event.payload.get("comment_id")
            if (record is not None and record.activated_at is None and comment is not None
                    and record.item.get("comment_id") == comment):
                result[key] = replace(record, activated_at=event.at)
        elif event.kind == INBOX_GONE:
            result.pop(key, None)
        elif event.kind == INBOX_CHANGED and key in result:
            record = result[key]
            if event.payload.get("answered") is not True:
                answered_at = None
            elif record.item.get("answered") is True:
                answered_at = record.answered_at
            else:
                answered_at = event.at
            result[key] = replace(
                record, item=event.payload, updated_at=event.at, answered_at=answered_at,
                ready_since=record.ready_since
                or (event.at if _became_ready(event.payload) else None),
                activated_at=(record.activated_at
                              if record.item.get("comment_id") == event.payload.get("comment_id") else None))
        else:
            answered = event.payload.get("answered") is True
            before = result.get(key)
            result[key] = InboxRecord(
                event.payload, event.at, event.at, event.at if answered else None,
                (before.ready_since if before is not None else None)
                or (event.at if _became_ready(event.payload) else None))
    return result


def inbox_past(
    events: Iterable[Event],
    records: Mapping[tuple[str, str], InboxRecord],
    past: Mapping[tuple[str, str, str], InboxRecord] | None = None,
) -> dict[tuple[str, str, str], InboxRecord]:
    """The records `INBOX_GONE` removed, keyed by (owning project, item key, the gone event's time), each as it stood when
    it went, an open one answered at that time: the owner's time a lane keeps after the tracker stops listing the check
    (#1795). `records` is the live set before `events`, which are folded in order."""
    found = dict(past or {})
    live = dict(records)
    for event in events:
        if event.kind not in (INBOX_SEEN, INBOX_CHANGED, INBOX_GONE, INBOX_ACTIVATED, UNREGISTERED):
            continue
        if event.kind == INBOX_GONE:
            record = live.get((event.project, event.payload.get("key")))
            if record is not None and record.activated_at is None:
                found[(event.project, record.item["key"], event.at)] = replace(
                    record, answered_at=record.answered_at or event.at)
        live = inbox_records([event], live)
    return found


def inbox_changes(
    records: Mapping[tuple[str, str], InboxRecord],
    project_id: str,
    items: Sequence[dict],
) -> list[tuple[str, str, dict]]:
    changes: list[tuple[str, str, dict]] = []
    named = set()
    for item in sorted(items, key=lambda i: i["key"]):
        named.add(item["key"])
        record = records.get((project_id, item["key"]))
        if (record is not None and item.get("answered") is True and record.item.get("answered") is True
                and "answered_by" in record.item and "answered_by" not in item
                and record.item.get("comment_id") == item.get("comment_id")):
            item = {**item, "answered_by": record.item["answered_by"]}
        if record is None:
            changes.append((INBOX_SEEN, project_id, item))
        elif record.item != item:
            changes.append((INBOX_CHANGED, project_id, item))
    changes.extend(
        (INBOX_GONE, project_id, {"key": key})
        for (owner, key) in sorted(records)
        if owner == project_id and key not in named)
    return changes


def read_states(
    events: Iterable[Event],
    health: Mapping[str, ReadState] | None = None,
) -> dict[str, ReadState]:
    result = dict(health or {})
    for event in events:
        if event.kind == UNREGISTERED:
            result.pop(event.project, None)
        elif event.kind == INBOX_HEALTH and event.project is not None:
            ok = event.payload.get("ok")
            if ok is True:
                result[event.project] = ReadState(True, event.at)
            elif ok is False:
                read_at = event.payload.get("read_at")
                result[event.project] = ReadState(
                    False, read_at if isinstance(read_at, str) else None)
    return result


def health_change(
    health: Mapping[str, ReadState],
    project_id: str,
    ok: bool,
    read_at: str | None = None,
) -> list[tuple[str, str, dict]]:
    known = health.get(project_id)
    if ok and (known is None or not known.ok):
        return [(INBOX_HEALTH, project_id, {"ok": True})]
    if not ok and (known is None or known.ok):
        return [(INBOX_HEALTH, project_id, {"ok": False, "read_at": read_at})]
    return []


def registry_changes(
    states: Mapping[str, ProjectState],
    entries: Sequence[Mapping[str, str]],
) -> list[tuple[str, str, dict]]:
    wanted = {entry["project_id"]: entry["root"] for entry in entries}
    changes: list[tuple[str, str, dict]] = [
        (REGISTERED, project_id, {"root": root})
        for project_id, root in sorted(wanted.items())
        if project_id not in states or states[project_id].root != root
    ]
    changes.extend((UNREGISTERED, project_id, {"root": states[project_id].root})
                   for project_id in sorted(states) if project_id not in wanted)
    return changes


def _order(states: Iterable[ProjectState]) -> list[ProjectState]:
    return sorted(states, key=lambda s: (-s.last_seq, s.project_id))


def project_for(repo: str, states: Mapping[str, ProjectState]) -> str | None:
    matches = [project_id for project_id, state in states.items()
               if state.root == repo]
    return min(matches) if matches else None


def repo_name(root: str) -> str:
    """A repository's name: the last segment of its path, or the path itself when it has none."""
    return PurePosixPath(root).name or root


def _delivery_entry(state: DeliveryState, now_ms: int | None,
                    waits: "WaitSignals | None" = None) -> dict:
    reading = run_reading(state, now_ms, waits)
    return {
        "run_id": state.run_id,
        "quiet": reading.quiet,
        "moved_text": reading.moved_text,
        "wait_text": reading.wait_text,
        "summary": run_summary(state.issues, reading.moved_text),
        "moved_at": _utc(state.moved_ms),
        "journal_at": _utc(state.moved_ms),
        "reading_at": _utc(reading.moved_ms),
        "issues": [
            {"issue": i.issue, "stage": i.stage, "stage_text": stage_text(i)}
            for i in sorted(state.issues, key=lambda i: i.issue)
        ],
    }


def _session_entry(session: SessionState,
                   deliveries: Mapping[str, Sequence[DeliveryState]],
                   now_ms: int | None,
                   texts: Mapping[str, str] = STATE_TEXT,
                   waits_of: "Callable[[DeliveryState], WaitSignals | None]" = lambda run: None,
                   ) -> dict:
    runs = sorted(deliveries.get(session.session_id, ()),
                  key=lambda d: (-d.moved_ms, d.run_id))
    return {
        "session_id": session.session_id,
        "name": session.name or session.session_id[:8],
        "state": session.state,
        "state_text": texts[session.state],
        "cwd": session.cwd,
        "deliveries": [_delivery_entry(d, now_ms, waits_of(d)) for d in runs],
    }


def _ordered(sessions: Iterable[SessionState]) -> list[SessionState]:
    return sorted(sessions, key=lambda s: (_RANK[s.state], -s.last_seq, s.session_id))


def _line(sessions: Iterable[SessionState],
          deliveries: Mapping[str, Sequence[DeliveryState]],
          now_ms: int | None,
          waits_of: "Callable[[DeliveryState], WaitSignals | None]" = lambda run: None) -> dict:
    ordered = _ordered(sessions)
    summary = ", ".join(
        f"{n} {text}" for text, members in _SUMMARY_PARTS
        if (n := sum(s.state in members for s in ordered)))
    return {
        "label": OUTSIDE_LABEL,
        "working": sum(s.state == WORKING for s in ordered),
        "waiting": sum(s.state in _WAITING for s in ordered),
        "summary": summary or "No sessions",
        "sessions": [_session_entry(s, deliveries, now_ms, waits_of=waits_of) for s in ordered],
    }


def _millis(text: str) -> int:
    return int(datetime.fromisoformat(text).timestamp() * 1000)


def effective_stages(
        state: SprintState,
        engine: engine_runs_module.SprintEngine = engine_runs_module.NO_ENGINE) -> list[tuple[int, str, str]]:
    seen = {item.issue: item.stage for item in state.observed}
    running = {issue: (name, text) for issue, name, text in engine.stages
               if name not in (LANDED, HELD, QUEUED, DROPPED)}
    rows = []
    for issue, stage in sorted(state.report.issues):
        run = seen.get(issue)
        if stage in (LANDED, HELD) or (run is None and issue not in running):
            rows.append((issue, stage, CLOSING_OUTCOME_TEXT.get(stage, stage_words(stage))))
        elif run is None:
            rows.append((issue, *running[issue]))
        elif run.stage == RUN_DONE:
            rows.append((issue, CLOSED_OUT, CLOSED_OUT))
        else:
            rows.append((issue, run.stage, stage_text(run)))
    return rows


def owner_check(item: Mapping) -> bool:
    """Whether a tracker item is a verification owner prompt or a held-issue review card
    (ADR-console-051, ADR-console-054)."""
    return item.get("reason") in verify_owner.REASONS or item.get("reason") == inbox.REVIEW_REASON


def sprint_open_issues(state: SprintState) -> frozenset[int]:
    """The issues of the sprint's report that are not landed, held, dropped or closed out; empty
    with no report."""
    if state.report is None:
        return frozenset()
    return frozenset(issue for issue, stage, _ in effective_stages(state)
                     if stage not in (LANDED, HELD, DROPPED, CLOSED_OUT))


def _sprint_named(state: SprintState, records: Iterable[InboxRecord]) -> list[InboxRecord]:
    named = sprint_issue_numbers(state)
    return [r for r in records if r.item.get("issue") in named]


def sprint_checks(state: SprintState, records: Iterable[InboxRecord]) -> list[InboxRecord]:
    """The sprint's open owner checks that block none of its open issues (ADR-console-051), ordered
    by `waiting_since` then `key`. A check on an issue that is itself open (building, verifying or
    queued) blocks it, and a `blocking` that is missing or not a list counts as blocking."""
    open_issues = sprint_open_issues(state)
    checks = [r for r in _sprint_named(state, records)
              if owner_check(r.item) and isinstance(r.item.get("blocking"), list)
              and r.item.get("issue") not in open_issues
              and open_issues.isdisjoint(r.item["blocking"])]
    return sorted(checks, key=lambda r: (r.waiting_since, r.item["key"]))


def sprint_waiting(state: SprintState, records: Iterable[InboxRecord]) -> int:
    """How many open items wait on the sprint: `records` naming an issue its report names, minus
    its check lines (`sprint_checks`), plus its open questions and its answered look cards whose approval
    is not yet on the tracker (`pending_looks`, #1260: a failed post waits on the owner's Retry)."""
    named = _sprint_named(state, records)
    checks = sprint_checks(state, named)
    return len(named) - len(checks) + len(open_questions(state)) + len(pending_looks(state))


def sprint_card_ms(state: SprintState, records: Iterable[InboxRecord]) -> int | None:
    """The time of the newest open card of the sprint, in milliseconds (#2520, ADR-console-153): the newest of the `waiting_since`
    of the records `sprint_waiting` counts (those naming an issue its report names, minus its check lines), the `at` of its open
    questions and the `at` of its pending looks. `None` when it has no such card or none carries a readable time."""
    named = _sprint_named(state, records)
    checks = {id(r) for r in sprint_checks(state, named)}
    times = [_at_ms(r.waiting_since) for r in named if id(r) not in checks]
    times += [_at_ms(q.at) for q in (*open_questions(state), *pending_looks(state))]
    known = [t for t in times if t is not None]
    return max(known) if known else None


@dataclass(frozen=True)
class WaitSignals:
    """The last time each wait of #1110 and #1184 was seen for one sprint, None when never."""
    ci_ms: int | None = None
    commit_ms: int | None = None
    release_ms: int | None = None
    lock_ms: int | None = None
    lock_position: int | None = None
    output_ms: int | None = None
    check_ms: int | None = None
    engine: engine_runs_module.SprintEngine = engine_runs_module.NO_ENGINE
    unnoticed_ms: int | None = None  # the instant an ended helper's wait nobody picked up reads as needing the manager (`helper_wait.unnoticed`)
    picked_ms: int | None = None  # the manager's pickup of an ended helper's wait, a movement signal


NO_WAITS = WaitSignals()


def sprint_sessions_of(project_id: str, sprints: Iterable[SprintState],
                       sessions: Iterable[SessionState],
                       deliveries: Mapping[tuple[str, str], DeliveryState],
                       states: Mapping[str, ProjectState]) -> dict[str, frozenset[str]]:
    """The running sprints of `project_id` each live session belongs to (#1185). A session of the
    project's repository belongs to a sprint when it carries the sprint's manager name, is its
    `manager_session`, or runs a delivery of one of its issues (report issues united with `inbox`).
    A session that belongs to no sprint is absent."""
    running = [s for s in sprints if s.project_id == project_id and ended_at(s) is None]
    delivering: dict[str, set[int]] = {}
    for (session_id, _), delivery in deliveries.items():
        delivering.setdefault(session_id, set()).update(stage.issue for stage in delivery.issues)
    found: dict[str, frozenset[str]] = {}
    for session in sessions:
        if (session.state == ENDED or session.repo is None
                or project_for(session.repo, states) != project_id):
            continue
        mine = set()
        for sprint in running:
            issues = sprint_issue_numbers(sprint)
            if (session.name == session_name(project_id, sprint.sprint_id)
                    or session.session_id == sprint.manager_session
                    or delivering.get(session.session_id, set()) & issues):
                mine.add(sprint.sprint_id)
        if mine:
            found[session.session_id] = frozenset(mine)
    return found


def sprint_absent_managers(project_id: str, sprints: Iterable[SprintState],
                           belonging: Mapping[str, frozenset[str]]) -> dict[str, frozenset[str]]:
    """The running sprints of `project_id` each known `manager_session` that is not a live session of
    theirs (absent from the registry or ended, so absent from `belonging`) manages (#1229). Its
    transcript is still read for a held peer message, whatever became of the session."""
    found: dict[str, set[str]] = {}
    for sprint in sprints:
        if (sprint.project_id == project_id and ended_at(sprint) is None
                and sprint.manager_session is not None
                and sprint.sprint_id not in belonging.get(sprint.manager_session, ())):
            found.setdefault(sprint.manager_session, set()).add(sprint.sprint_id)
    return {sid: frozenset(ids) for sid, ids in found.items()}


def sprint_nudge_replies(project_id: str, sprints: Iterable[SprintState],
                         sessions: Iterable[SessionState],
                         states: Mapping[str, ProjectState]) -> dict[str, tuple[tuple[str, int], ...]]:
    """For each live session of `project_id` that manages a running sprint which was nudged for being
    idle (`idle_nudged_at`), the `(sprint_id, nudge time in ms)` pairs. A session manages a sprint
    when it carries the sprint's manager name or is its `manager_session`. The movement fold leaves
    the manager's reply to that nudge out (#1185)."""
    running = [s for s in sprints if s.project_id == project_id and ended_at(s) is None
               and s.idle_nudged_at is not None]
    found: dict[str, list[tuple[str, int]]] = {}
    for session in sessions:
        if (session.state == ENDED or session.repo is None
                or project_for(session.repo, states) != project_id):
            continue
        for sprint in running:
            if (session.name == session_name(project_id, sprint.sprint_id)
                    or session.session_id == sprint.manager_session):
                try:
                    found.setdefault(session.session_id, []).append(
                        (sprint.sprint_id, _millis(sprint.idle_nudged_at)))
                except (TypeError, ValueError):
                    continue
    return {sid: tuple(sorted(pairs)) for sid, pairs in found.items()}


def sprint_issue_numbers(state: SprintState) -> set[int]:
    """The sprint's issues as the movement reads them: the report's issue numbers united with its
    `inbox` numbers (none without a report)."""
    report = state.report
    return (set() if report is None
            else {issue for issue, _ in report.issues} | set(report.inbox))


def tracker_sprint(sprints: Iterable[SprintState], project_id: str, issue: object) -> SprintState | None:
    """The sprint a tracker item of `issue` belongs to: the newest (largest `stated_seq`) sprint of `project_id` whose latest report names `issue`, ended sprints included, else None."""
    naming = [sprint for sprint in sprints
              if sprint.project_id == project_id and issue in sprint_issue_numbers(sprint)]
    return max(naming, key=lambda sprint: sprint.stated_seq, default=None)


def wait_signals(state: SprintState, movement: ProjectMovement | None,
                 manager_ids: Collection[str] = (), *, issues: Collection[int] | None = None,
                 session_id: str | None = None,
                 engine: engine_runs_module.SprintEngine = engine_runs_module.NO_ENGINE) -> WaitSignals:
    """The sprint's wait signals out of its project's movement. The sprint's issues are the
    report's issue numbers united with its `inbox` numbers (none without a report); a pull request
    belongs when its issues meet them, a branch when its issue is one of them, a land lock time
    when its issue is one of them, and the release whatever the issues; the issues an engine run
    carries are left out of the first four. The session signals are the newest transcript write and the newest
    running check among the associations of this sprint; a manager session's time inside the reply
    window of an idle nudge (`NUDGE_REPLY_MS` from `idle_nudged_at`) is left out. `issues` replaces
    the sprint's issues with the given ones (a run's own, #1212) and `session_id` keeps only the
    associations of that session; both default to the whole sprint. `engine` is the reading of the
    sprint's engine runs: it rides on the result and its session ids are left out of the
    session signals, a manager's own session counting as before."""
    if movement is None:
        return WaitSignals(engine=engine)
    issues = (sprint_issue_numbers(state) if issues is None else set(issues)) - engine.issues
    pulls = [pull for pull in movement.pulls if issues & pull.issues]
    running = [pull.running_ms for pull in pulls if pull.running_ms is not None]
    commits = [pull.committed_ms for pull in pulls if pull.committed_ms is not None]
    commits += [moved for issue, moved in movement.branches if issue in issues]
    locks = [moved for issue, moved in movement.locks if issue in issues]
    places = [place for issue, place in movement.positions if issue in issues]
    nudged = None if state.idle_nudged_at is None else _millis(state.idle_nudged_at)

    def counted(own: SessionMovement, ms: int | None) -> int | None:
        if (ms is not None and nudged is not None and own.session_id in manager_ids
                and nudged <= ms < nudged + NUDGE_REPLY_MS):
            return None
        return ms

    mine = [own for own in movement.sessions if own.sprint_id == state.sprint_id
            and (session_id is None or own.session_id == session_id)
            and own.session_id not in engine.sessions]
    outputs = [ms for own in mine if (ms := counted(own, own.output_ms)) is not None]
    checks = [ms for own in mine if (ms := counted(own, own.check_ms)) is not None]
    return WaitSignals(max(running, default=None), max(commits, default=None),
                       movement.release_ms, max(locks, default=None), min(places, default=None),
                       max(outputs, default=None), max(checks, default=None), engine)


def _utc(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()


def _base_ms(state: SprintState) -> int:
    """The newest of the sprint's own signals: the approved brief, the report, the fold's
    `moved_ms` and the goal's stated time. A time that does not read as one is left out, so a
    shown entry never fails on it."""
    brief, report = state.brief, state.report
    texts = [state.stated_at]
    if brief is not None and brief.decision == APPROVED:
        texts.append(brief.decided_at or brief.sent_at)
    if report is not None:
        texts.append(report.at)
    times = [] if state.moved_ms is None else [state.moved_ms]
    for text in texts:
        try:
            times.append(_millis(text))
        except (TypeError, ValueError):
            continue
    return max(times, default=0)


def _closed_ms(state: SprintState) -> int | None:
    """The latest time a question of the sprint was answered or taken back, else None; a time that
    does not read as one is left out."""
    times = []
    for question in state.questions:
        for text in (question.answered_at, question.withdrawn_at):
            if text is None:
                continue
            try:
                times.append(_millis(text))
            except (TypeError, ValueError):
                continue
    return max(times, default=None)


def sprint_quiet_for(state: SprintState, now_ms: int | None, listed: Collection[str],
                     waits: WaitSignals = NO_WAITS) -> int | None:
    """The one movement reading of a running sprint (#1109): None while it moves, else the
    milliseconds since it last moved, never negative. The state's quiet, the ball's nobody and the
    now-sentence's `last seen` prefix all follow it, so they cannot disagree. It moves with no
    clock and while one of the sprint's own listed sessions works. Else the signals are the
    approved brief's time (`decided_at`, else the sent time), the report's time, the fold's
    `moved_ms` (the latest movement of any run of the sprint, kept across reports) and the goal's
    stated time, and each wait signal of `waits` (#1110) and session signal (#1185) that is set. A `failed` manager with no
    listed session drops only the stated time (its launch is known to have failed, so a fresh goal
    is no sign of life); a run, a report, an approval or a wait signal inside the window still
    moves the sprint whatever its order against the failure. With no signal left, the sprint reads
    quiet at once, for the time since the goal was stated. A moving engine run of its issues moves it
    at once whatever its age. A typed wait on an ended helper reads from `waits.unnoticed_ms` as `helper_wait.unnoticed` says
    (#2753; a session's output or check after the end is the pickup `picked_ms`, one more signal, and one before it moves nothing)."""
    if now_ms is None or WORKING in listed or waits.engine.moves:
        return None
    brief, report = state.brief, state.report
    signals = []
    if brief is not None and brief.decision == APPROVED:
        signals.append(_millis(brief.decided_at or brief.sent_at))
    if report is not None:
        signals.append(_millis(report.at))
    if state.moved_ms is not None:
        signals.append(state.moved_ms)
    signals += [ms for ms in (waits.ci_ms, waits.commit_ms, waits.release_ms, waits.lock_ms,
                              waits.output_ms, waits.check_ms, waits.picked_ms) if ms is not None]
    failed = state.manager is not None and state.manager.state == FAILED and not listed
    if not failed:
        signals.append(_millis(state.stated_at))
    elif not signals:
        return max(0, now_ms - _millis(state.stated_at))
    elapsed = max(0, now_ms - max(signals))
    clock_due.flips_at(now_ms, max(signals) + QUIET_AFTER_MS)  # the sprint reads quiet from then (#2590)
    if waits.unnoticed_ms is not None:  # a gone helper's wait nobody picked up: moving until then, quiet from then (#2753)
        clock_due.flips_at(now_ms, waits.unnoticed_ms)
        return elapsed if now_ms >= waits.unnoticed_ms else None
    return elapsed if elapsed >= QUIET_AFTER_MS else None


def sprint_wait(state: SprintState, now_ms: int | None, listed: Collection[str],
                waits: WaitSignals) -> str | None:
    """The wait sentence of #1110, or None. It names the wait only when the wait signals alone
    move the sprint (the session signals are part of the base reading and never name a wait): with
    no clock, or when something else moves it, or when it is quiet whatever
    the waits say, it is None. Else the first of CI, a committing delivery, a release step and the
    land lock whose signal is inside `QUIET_AFTER_MS` or whose engine wait is open, then the engine's
    usage limit and free host slot."""
    base = WaitSignals(output_ms=waits.output_ms, check_ms=waits.check_ms, unnoticed_ms=waits.unnoticed_ms,
                       picked_ms=waits.picked_ms, engine=replace(waits.engine, waits=frozenset()))
    if (now_ms is None or sprint_quiet_for(state, now_ms, listed, base) is None
            or sprint_quiet_for(state, now_ms, listed, waits) is not None):
        return None
    return fresh_wait(waits, now_ms)


def fresh_wait(waits: WaitSignals, now_ms: int) -> str | None:
    """The first of CI, a committing delivery, a release step and the land lock whose signal is
    inside `QUIET_AFTER_MS` or whose engine wait is open, then the engine's usage limit and free host
    slot. The idle hold of an in-progress run reads it too. The land lock reads `NOW_LOCK_POSITION_TEXT`
    when `lock_position` is known."""
    for ms, text in ((waits.ci_ms, NOW_CI_TEXT), (waits.commit_ms, NOW_COMMITTING_TEXT),
                     (waits.release_ms, NOW_RELEASE_TEXT), (waits.lock_ms, NOW_LOCK_TEXT)):
        if (ms is not None and now_ms - ms < QUIET_AFTER_MS) or text in waits.engine.texts:
            if ms is not None and text not in waits.engine.texts:
                clock_due.flips_at(now_ms, ms + QUIET_AFTER_MS)  # the signal goes stale and the wait ends (#2590)
            if text == NOW_LOCK_TEXT and waits.lock_position is not None:
                return NOW_LOCK_POSITION_TEXT.format(n=waits.lock_position)
            return text
    return waits.engine.later


@dataclass(frozen=True)
class RunReading:
    """One run line's movement reading (#1212): whether it reads quiet, its sentence, the time of
    its latest movement and the wait it names, None when it names none."""
    quiet: bool
    moved_text: str
    moved_ms: int
    wait_text: str | None


def run_reading(run: DeliveryState, now_ms: int | None,
                waits: WaitSignals | None = None) -> RunReading:
    """A run's reading. Without `waits` it is the journal's alone. With them its base is the newest
    of the journal and the run's session output and running check, and its latest also takes the
    wait signals; the wait is named only with a clock when the base is `QUIET_AFTER_MS` old and a
    wait is not (ADR-console-050, ADR-console-005)."""
    signals = [run.moved_ms]
    if waits is not None:
        signals += [ms for ms in (waits.output_ms, waits.check_ms) if ms is not None]
    base = max(signals)
    latest = base
    if waits is not None:
        latest = max([base] + [ms for ms in (waits.ci_ms, waits.commit_ms, waits.release_ms,
                                             waits.lock_ms) if ms is not None])
    quiet, text = moved_text(0 if now_ms is None else now_ms - latest)
    if now_ms is not None:  # the text counts whole minutes since the latest movement; the wait names itself once the base is old (#2590)
        clock_due.counts(now_ms, latest, clock_due.MINUTE_MS)
        if waits is not None:
            clock_due.flips_at(now_ms, base + QUIET_AFTER_MS)
    wait = None
    if (waits is not None and now_ms is not None and now_ms - base >= QUIET_AFTER_MS
            and now_ms - latest < QUIET_AFTER_MS):
        wait = fresh_wait(waits, now_ms)
    if wait is not None:
        quiet, text = False, wait
    return RunReading(quiet, text, latest, wait)


def run_sprint(run: DeliveryState, sprints: Iterable[SprintState],
               manager_ids: Mapping[str, Collection[str]]) -> SprintState | None:
    """The sprint a run belongs to: the first of `sprints` (newest stated first) that has not ended
    and either names one of the run's issues or lists the run's session (ADR-console-042)."""
    numbers = {i.issue for i in run.issues}
    return next((s for s in sprints
                 if ended_at(s) is None
                 and (sprint_issue_numbers(s) & numbers
                      or run.session_id in manager_ids.get(s.sprint_id, ()))), None)


def sprint_state(state: SprintState, now_ms: int | None, waiting: int,
                 quota: Wait | None = None, listed: Collection[str] = (),
                 waits: WaitSignals = NO_WAITS) -> tuple[str, str]:
    """The sprint's one shown state and its text; with `now_ms` None the sprint is never quiet. A quiet reading (`sprint_quiet_for`)
    is `QUIET` ("may be stuck") only from `STUCK_AFTER_MS` (issue 2855); from fifteen minutes up to it the line is `ON_TRACK` with `QUIET_FOR_TEXT`.
    A `quota` (its manager's profile is out, #929) replaces every state but waiting on the owner,
    closing and the ones before them. `listed` is the `state` of each of the sprint's own sessions (the listed ones and those
    `sprint_sessions_of` associates, issue 2855) and `waits` the sprint's wait signals, which `sprint_quiet_for` reads."""
    brief, report = state.brief, state.report
    if state.stopped_at is not None:
        return STOPPED, STOPPED_TEXT
    if state.stop_at is not None:
        return STOPPING, STOPPING_TEXT
    if state.closing is not None:
        return DONE, DONE_TEXT
    if brief is None or brief.decision != APPROVED:
        return DRAFTING, DRAFTING_TEXT
    if (report is not None and report.phase == DONE and not open_questions(state)
            and not pending_looks(state)):
        return DONE, DONE_TEXT
    if waiting:
        return WAITING, WAITING_TEXT.format(n=waiting)
    if quota is not None and (report is None or report.phase != CLOSING):
        return QUOTA, account_out_text(quota.until)
    quiet_for = sprint_quiet_for(state, now_ms, listed, waits)
    if quiet_for is not None:
        clock_due.counts(now_ms, now_ms - quiet_for, clock_due.MINUTE_MS)  # the text counts whole minutes (#2590)
        minutes = quiet_for // 60_000
        if quiet_for >= STUCK_AFTER_MS:  # stuck only from an hour of quiet (issue 2855); from fifteen minutes it is quiet, still on track
            return QUIET, QUIET_TEXT.format(minutes=minutes)
        clock_due.flips_at(now_ms, now_ms - quiet_for + STUCK_AFTER_MS)  # the line reads may be stuck from then (#2590)
        return ON_TRACK, QUIET_FOR_TEXT.format(minutes=minutes)
    if report is not None and report.phase == CLOSING:
        return CLOSING, CLOSING_TEXT
    if report is None:
        return STARTING, STARTING_TEXT
    return ON_TRACK, ON_TRACK_TEXT


def brief_pending(state: SprintState) -> bool:
    """Whether the sprint's brief waits on a decision the console still takes: the one rule that
    makes it an inbox item and the owner's ball (a sprint with a stop requested or one that takes
    no question refuses the decision, so its brief is neither)."""
    return (state.brief is not None and state.brief.decision == NONE and state.stop_at is None
            and takes_questions(state))


def waits_on_reset(state: SprintState, quota: Wait | None, now_ms: int | None = None) -> bool:
    """Whether the sprint's manager waits on its account's reset (issue 2400): a started manager whose profile is out (`quota`,
    `manager.quota_wait`) or a manager row in the waiting state whose `reason` is not `NO_ACCOUNT_REASON` (a wait for an account that is signed in and
    included, which reads `NO_ACCOUNT_TEXT` and is no wait on a reset) and whose `until`, when known, is not behind `now_ms`: a launch
    that waited is not retried by itself, so a row whose reset has passed waits on no reset any more. The no-progress mark then
    makes neither the owner's ball nor the no-progress card."""
    if quota is not None:
        return True
    manager = state.manager
    if manager is None or manager.state != WAITING or manager.reason == NO_ACCOUNT_REASON:
        return False
    if manager.until is None or now_ms is None:
        return True
    try:
        reset = _millis(manager.until)
        clock_due.flips_at(now_ms, reset)  # the wait ends at the reset (#2590)
        return now_ms < reset
    except ValueError:  # a time no clock reads ("unknown"): no reset is known to have passed, so it still waits
        return True


def started_quota(state: SprintState, capacity: Mapping, listed: Iterable[SessionState] = ()) -> Wait | None:
    """The wait of a started manager whose profile `capacity` reads out (`manager.quota_wait`), else None.

    The profile is the one the manager runs under (`manager.live_profile` over the sprint's `listed` sessions, issue 2539),
    the record's only when none is listed, None when the listed session's account is not known."""
    return (quota_wait(capacity, live_profile(state, listed))
            if state.manager is not None and state.manager.state == STARTED else None)


def no_progress_shown(state: SprintState, answered_ms: int | None, moved_ms: int | None) -> bool:
    """Whether the sprint's no-progress card (#929) shows (#2399): `no_progress_at` is set and nothing came after the card's
    window start, the last nudge (`idle_nudged_at`), else `no_progress_at`. `answered_ms` is the manager's latest working
    moment and `moved_ms` the latest movement of a delivery of the sprint (`sprint_progress`); each is None when there is none,
    and one at or before the window start leaves the card. The card, its owner ball, its now-rule and the inbox count read this."""
    if state.no_progress_at is None:
        return False
    start = _millis(state.idle_nudged_at or state.no_progress_at)
    return not any(ms is not None and ms > start for ms in (answered_ms, moved_ms))


NO_SIGNALS: tuple[int | None, int | None] = (None, None)


def sprint_delivery_moves(sprint: SprintState, deliveries: Mapping[tuple[str, str], DeliveryState]) -> list[int]:
    """The `DeliveryState.moved_ms` of each run of the sprint's project that its manager session runs or that names one of its issues."""
    named = sprint_issue_numbers(sprint)
    return [d.moved_ms for d in deliveries.values()
            if d.project in (None, sprint.project_id)
            and (is_manager_session(sprint, d.session_id) or named & {i.issue for i in d.issues})]


def sprint_progress(sprint: SprintState, activity: ActivityFold, deliveries: Mapping[tuple[str, str], DeliveryState],
                    runs: Iterable[engine_runs_module.RunState], events: Mapping[str, Sequence[Mapping]],
                    now_ms: int | None) -> tuple[int | None, int | None]:
    """`(answered_ms, moved_ms)` of a sprint for `no_progress_shown` (#2399). `answered_ms` is the latest working moment of
    the sessions `sprint_session` ties to it (`activity`; an interval still open reads `now_ms`, else its start). `moved_ms`
    is the latest `DeliveryState.moved_ms` of a run of its project that its manager session runs or that names one of its issues,
    the sprint's own kept `moved_ms` (the same movement, which outlives a run that ended since the last poll), or the latest event of an engine run it claims (`_claimed_runs`). Only a working reading or a movement counts, so the row
    a nudge itself causes (a resume's idle SessionStart) never does."""
    worked = [now_ms if stop is None and now_ms is not None else stop if stop is not None else start
              for session_id, spans in activity.working.items() if sprint_session(sprint, activity, session_id)
              for start, stop in spans]
    moved = sprint_delivery_moves(sprint, deliveries)
    if sprint.moved_ms is not None:  # kept after a run ends (`delivery.gone`), so a run that moved and ended between polls counts
        moved.append(sprint.moved_ms)
    for run in _claimed_runs(sprint, runs, events):
        for event in events[run.run]:
            try:
                moved.append(_millis(event["at"]))
            except (KeyError, TypeError, ValueError):
                continue
    return max(worked, default=None), max(moved, default=None)


def sprint_ball(state: SprintState, now_ms: int | None, waiting: int,
                listed: Collection[str], waits: WaitSignals = NO_WAITS,
                failed_start: bool = False, deaf: bool = False,
                prompted: bool = False, account_out: bool = False,
                signals: tuple[int | None, int | None] = NO_SIGNALS, helper_gone: bool = False) -> str | None:
    """Who holds a running sprint's ball (#1086), or None once it has ended. `listed` is the
    `state` of each of the sprint's own listed sessions. The owner when anything waits on them: an
    open item (`waiting`), a brief awaiting a decision, a stall, no progress, an open permission
    card of its manager (`prompted`, #1424; a session's own waiting state is never read here), or a
    manager that failed to start with no brief (`failed_start`, the owner's retry card). Else the manager while `sprint_quiet_for` reads the sprint moving, else
    nobody (`listed` also holds the sessions `sprint_sessions_of` associates, as the line's reading counts them); a `failed` manager with no listed session drops only the goal's stated time from the
    signals, so the ball reads nobody at once only when no approval, report or run has moved, and a
    run, report, approval or wait signal inside the window keeps it manager whatever its order
    against the failure. A stated pause or a stated wait whose time is ahead
    (`sprints.stated_hold`, #1380) reads `paused` or `waiting`, not the manager's: nothing is
    running, and the manager has said so, so the nothing-running line returns only once the stated
    time has passed with nothing running. `waits` are the sprint's wait signals. A `deaf` manager (its transcript
    shows a held, undelivered peer message, #1229) waits on the owner too. `account_out` (`waits_on_reset`, issue 2400): the
    no-progress mark alone is not the owner's ball while the manager waits on its account's reset. `helper_gone` (#2490)
    releases a typed wait whose helper `helper_wait.liveness` reads gone."""
    if ended_at(state) is not None:
        return None
    if (waiting or deaf or prompted or brief_pending(state) or state.stalled is not None
            or (no_progress_shown(state, *signals) and not account_out)
            or unwakeable_since(state) is not None or failed_start):
        return BALL_OWNER
    hold = stated_hold(state, now_ms, helper_gone)
    if hold is not None:
        return BALL_PAUSED if hold[0] == PAUSED else BALL_WAITING
    quiet_for = sprint_quiet_for(state, now_ms, listed, waits)
    return BALL_MANAGER if quiet_for is None else BALL_NOBODY


def shows_moving(state: SprintState) -> bool:
    """Whether the moving sentence may stand in the now-sentence: not for a stop, a brief being drafted or a brief waiting
    on the owner, which keep their own words."""
    return state.stop_at is None and state.brief is not None and state.brief.decision == APPROVED


def with_refusal(state: SprintState, moving: str | None) -> str | None:
    """The moving sentence followed by `; ` and the merge refusal the sprint shows (#2303), the sentence itself with none."""
    reason = merge_refused(state)
    return moving if moving is None or reason is None else f"{moving}; {NOW_REFUSED_TEXT.format(reason=reason)}"


def sprint_reading(state: SprintState, quota: Wait | None, listed: Collection[str], waiting: int,
                   stages: Sequence[tuple[int, str, str]], ball: str | None,
                   wait: str | None = None, failed_start: bool = False,
                   deaf: bool = False, prompted: bool = False,
                   hold: tuple[str, str] | None = None, work: str | None = None,
                   moving: str | None = None, idle: bool = False, account_out: bool = False,
                   finished: str | None = None,
                   signals: tuple[int | None, int | None] = NO_SIGNALS) -> tuple[str | None, str | None]:
    """The rule that wrote a running sprint's now-sentence and the sentence, `(None, None)` once it has ended. The one
    place the order of the rules lives (the view docstring gives it); `turns.sprint_turn` maps the rule to whose turn it
    is, so the label and the sentence never disagree. The rule is a `turns.RULE_*` name: the owner's rules `owner`, a
    stop `stopping`, the quota sentence `quota`, a stated pause `paused`, a stated wait `wait_until`, a merge refusal
    `refused`, every other `other` (the wait sentence, the usage limit's `later` told apart by the entry). `moving` is the
    moving sentence (`deliveries.moving_sentence`): once the sprint is not stopping, drafting or waiting on its brief it
    stands in every sentence below the brief's, whatever rule's label it keeps. `idle` (work queued, no run moving, the
    sprint quiet, #2303, a working session tied to it by a delivery counting as moving) writes `NOW_IDLE_TEXT` for a card
    wait (a stalled or unprogressed manager's included) and for the last quiet fallback, the rule unchanged. `account_out`
    (`waits_on_reset`, issue 2400): the no-progress mark does not write its sentence, the quota rule does, with the wait's
    reset (the manager row's own `until` when no profile reads out). A stated wait
    still ahead with its reason (`hold` a WAIT_UNTIL and the report's `wait_reason`, #2401) stands in the sentence of the
    open-question and waiting-item rules after `moving` and before `idle`, the rule `RULE_CARD_WAIT` (the manager's wait, not the
    reader's, so the turn counts the open cards instead of reading "waits on you"). `finished` (the
    just-finished clause, passed only when the report's `finished_at` is later than the sprint's oldest open owner card, #2401)
    stands in the same sentences after the stated wait and before `idle`."""
    if ended_at(state) is not None:
        return None, None
    brief, report = state.brief, state.report
    if state.stop_at is not None:
        return RULE_STOPPING, NOW_STOPPING_TEXT
    moving = with_refusal(state, moving if shows_moving(state) else None)
    if deaf:
        return RULE_OWNER, moving or NOW_DEAF_TEXT
    if prompted:
        return RULE_OWNER, moving or NOW_PERMISSION_TEXT
    if failed_start:
        return RULE_OWNER, NOW_FAILED_START_TEXT
    if brief is None and state.manager is not None and state.manager.state == WAITING:
        return RULE_QUOTA, account_out_text(state.manager.until, state.manager.reason)
    if brief is None or brief.decision not in (APPROVED, NONE):
        return RULE_OTHER, NOW_DRAFTING_TEXT
    if brief.decision == NONE:
        return RULE_OWNER, NOW_BRIEF_TEXT
    stated_wait = (hold is not None and hold[0] == WAIT_UNTIL and report is not None
                   and report.wait_reason is not None)
    standing = moving or (NOW_WAIT_TEXT if stated_wait else None) or finished
    card_rule = RULE_CARD_WAIT if standing == NOW_WAIT_TEXT else RULE_OWNER
    if questions := open_questions(state):
        return card_rule, standing or (NOW_IDLE_TEXT if idle else NOW_QUESTION_TEXT.format(question=questions[0].question))
    if waiting > 0:
        # An approval the console holds is the owner's Retry on the page (#1260), never an answer on the tracker.
        looks = pending_looks(state)
        if failed := [question for question in looks if question.look_state == LOOK_FAILED]:
            return card_rule, standing or (NOW_IDLE_TEXT if idle else look_retry_text(failed[0]))
        if looks:
            return card_rule, standing or (NOW_IDLE_TEXT if idle else look_recording_text(looks[0]))
        return card_rule, standing or (NOW_IDLE_TEXT if idle else NOW_DECISION_TEXT)
    if state.stalled is not None:
        return RULE_OWNER, moving or (NOW_IDLE_TEXT if idle else NOW_STALLED_TEXT)
    if no_progress_shown(state, *signals) and not account_out:
        return RULE_OWNER, moving or (NOW_IDLE_TEXT if idle else NOW_NO_PROGRESS_TEXT)
    if unwakeable_since(state) is not None:
        return RULE_OWNER, moving or (NOW_IDLE_TEXT if idle else NOW_UNWAKEABLE_TEXT)
    if quota is not None or account_out:
        until = quota.until if quota is not None else state.manager.until
        return RULE_QUOTA, moving or account_out_text(until)
    reason = merge_refused(state)
    if moving is not None:
        return (RULE_OTHER if reason is None else RULE_REFUSED), moving
    if reason is not None:
        phrase = NOW_REFUSED_TEXT.format(reason=reason)
        return RULE_REFUSED, NOW_QUIET_TEXT.format(phrase=phrase) if ball == BALL_NOBODY else phrase
    if hold is not None:
        if hold[0] == PAUSED:
            return RULE_PAUSED, NOW_PAUSED_TEXT.format(reason=hold[1])
        return RULE_WAIT_UNTIL, NOW_WAIT_TEXT
    if any(m.delivered_at is not None and m.kind not in (MESSAGE_STEPS, MESSAGE_RUN_STOPPED)
           for m in unread(state)):
        return RULE_OTHER, NOW_UNREAD_TEXT
    if wait is not None:
        return RULE_OTHER, wait
    if report is None:
        return RULE_OTHER, NOW_STARTING_TEXT
    if work is not None and ball == BALL_NOBODY:
        if idle:
            return RULE_OTHER, NOW_IDLE_TEXT
        return RULE_OTHER, NOW_QUIET_TEXT.format(phrase=work[0].lower() + work[1:])
    return RULE_OTHER, work


def sprint_now(state: SprintState, quota: Wait | None, listed: Collection[str], waiting: int,
               stages: Sequence[tuple[int, str, str]], ball: str | None,
               wait: str | None = None, failed_start: bool = False,
               deaf: bool = False, prompted: bool = False,
               hold: tuple[str, str] | None = None, work: str | None = None,
               moving: str | None = None) -> str | None:
    """What a running sprint is doing right now as one sentence (#1086), or None once it has ended; the first rule
    that holds, in the order the view docstring gives (`sprint_reading` holds it and returns the rule too). `waiting`,
    `stages`, `ball`, `wait` (`sprint_wait`), `failed_start`, `deaf` (the manager holds the console's wake behind a
    prompt no one answers, #1229), `prompted` (an open permission card of its manager, #1424), `hold`
    (`sprints.stated_hold`, #1380), `work` (the last rule's words), `moving` (the moving sentence): the entry's own."""
    return sprint_reading(state, quota, listed, waiting, stages, ball, wait, failed_start, deaf, prompted,
                          hold, work, moving)[1]


def _is_new(message: Message, looked: str | None) -> bool:
    if message.reply_at is None:
        return False
    return looked is None or (datetime.fromisoformat(message.reply_at)
                              > datetime.fromisoformat(looked))


def _shown_messages(messages: Sequence[Message], looked: str | None) -> list[Message]:
    """The `SHOWN_MESSAGES` newest messages, plus any older one whose reply is new (#1086), once
    every approval the manager picked up without a reply is left out: it takes no slot. A held look
    approval (#1260) is left out too: it was never offered to the manager, so it is neither sent nor
    unpicked-up until it is released."""
    kept = [m for m in messages if not m.held and m.kind not in (MESSAGE_LOOK_MOVED, MESSAGE_STEPS, MESSAGE_RUN_STOPPED)
            and not (m.kind == MESSAGE_APPROVED and m.read_at is not None and m.reply is None)]
    first = len(kept) - SHOWN_MESSAGES
    return [m for i, m in enumerate(kept) if i >= first or _is_new(m, looked)]


def _message_entry(message: Message, now_ms: int | None, minute: bool, retry: bool,
                   looked: str | None = None, ended: bool = False, reset_wait: bool = False,
                   reset: str | None = None, no_room: bool = False, in_step: bool = False) -> dict:
    """A message entry. `reset_wait` (`waits_on_reset`, issue 2400) and the reset time `reset` (None when unknown) make an
    unread, unheld message `waiting`, with `state_until` the reset; `state_until` is null for every other state. `no_room`
    (#2445) words that wait as the one for an account with room, `card_entries.NO_ROOM_MESSAGE_TEXT`.
    `in_step` (#2657: the manager is in a step) gives a relayed message the fixed `PICKUP_STEP_TEXT`, which names no step."""
    shown = message_state(message, now_ms, reset_wait and not ended)
    pickup = (PICKUP_STEP_TEXT if in_step and message.delivered_at is not None
              else PICKUP_MINUTE_TEXT if minute else PICKUP_TURN_TEXT)
    text = {PICKED_UP: PICKED_UP_TEXT, REPLIED: REPLIED_TEXT, NOT_PICKED_UP: NOT_PICKED_UP_TEXT,
            MESSAGE_WAITING: card_entries.NO_ROOM_MESSAGE_TEXT if no_room else MESSAGE_WAITING_TEXT, NOT_ANSWERED: NOT_ANSWERED_TEXT,
            NOT_CONFIRMED: NOT_CONFIRMED_TEXT,
            SENT: SENT_ENDED_TEXT if ended else "sent, " + pickup}[shown]
    action = None
    if shown == NOT_PICKED_UP and not ended:
        action = (RETRY_ACTION_TEXT if retry else NUDGE_ACTION_TEXT if minute
                  else TURN_ACTION_TEXT)
    return {"id": message.message_id, "kind": message.kind, "version": message.version,
            "text": message.text, "at": message.at, "state": shown, "state_text": text,
            "state_until": reset if shown == MESSAGE_WAITING else None,
            "action_text": action, "read_at": message.read_at, "reply": message.reply,
            "reply_at": message.reply_at, "words": message.words,
            "new": _is_new(message, looked), "by": message.by, "question": message.question}


def _approval_entry(state: SprintState, now_ms: int | None, minute: bool, retry: bool,
                    looked: str | None, ended: bool, reset_wait: bool = False,
                    reset: str | None = None, no_room: bool = False, in_step: bool = False) -> dict | None:
    """The sprint's earliest approval as a message entry, whether or not `messages` shows it (a
    read approval with no reply is left out of `messages`), else None."""
    first = next((m for m in state.messages if m.kind == MESSAGE_APPROVED), None)
    return None if first is None else _message_entry(first, now_ms, minute, retry, looked, ended, reset_wait, reset, no_room, in_step)


def _missed_needs(state: SprintState) -> list[dict]:
    carried = {q.need["issue"] for q in state.questions if q.need is not None and q.replaced_by is None}
    asked = sorted((q for q in state.questions if q.need is not None and q.need.get("start") is not True
                    and not (q.replaced_by is not None and q.need["issue"] in carried)),
                   key=lambda q: (q.round_id, q.index))
    return [{"issue": q.need["issue"], "question": q.question, "at": q.at} for q in asked]


def _closing_entry(closing: Closing, state: SprintState) -> dict:
    by_stage = {stage: sorted(issue for issue, row in closing.issues if row == stage)
                for stage in (LANDED, HELD, DROPPED)}
    return {"at": closing.at, "summary": closing.summary, "first_line": closing.first_line,
            "differently": closing.differently, "landed": by_stage[LANDED],
            "held": by_stage[HELD], "dropped": by_stage[DROPPED],
            "counts_text": closing_text(len(by_stage[LANDED]), len(by_stage[HELD]),
                                        len(by_stage[DROPPED])),
            "missed_needs": _missed_needs(state)}


def _finished(state: SprintState, now_ms: int | None) -> bool:
    ended = ended_at(state)
    return (ended is not None and now_ms is not None
            and clock_due.reaches(now_ms, _millis(ended), FINISHED_AFTER_MS))


LANE_HOURS = 24
LABEL_MINUTES = 60
LANE_WORDS = {sprint_time.WORKING_BUILD: "building", sprint_time.WORKING_REVIEW: "in review",
              sprint_time.WORKING_CHECKS: "checking", sprint_time.MERGE_LINE: "in line to merge",
              sprint_time.OWNER: "waiting on you", sprint_time.LEAD: "waiting on the lead",
              sprint_time.IDLE: "idle or stuck", sprint_time.PAUSE: "paused",
              sprint_time.COLLEAGUE: "waiting on a colleague"}
# The buckets the biggest-wait sentence sums, in the order a tie is decided, with the words each is named by.
WAIT_PHRASES = {sprint_time.OWNER: "waiting for you", sprint_time.COLLEAGUE: "waiting for {login}",
                sprint_time.LEAD: "waiting for the lead", sprint_time.MERGE_LINE: "waiting in line to merge", sprint_time.IDLE: "sitting idle"}
WAIT_TEXT_SENTENCE = "{amount} went on {phrase}, mostly {project}'s {title}"
NO_WAIT_TEXT = "Nothing waited in the last 24 hours."


def _amount(minutes: float) -> str:
    if minutes < 60:
        n = round(minutes)
        return f"{n} minute{'' if n == 1 else 's'}"
    n = round(minutes / 60)
    return f"{n} hour{'' if n == 1 else 's'}"


def _stretch_entry(stretch: sprint_time.Stretch, colleague: str | None = None, window_start: datetime | None = None) -> dict:
    """The lane's entry for a stretch. One cut at `window_start` (the window slides with the clock) reads `from` as that minute's start,
    which the page's axis clamps and its "since" time, to the minute, shows alike: the entry changes once a minute, not each millisecond (#2590)."""
    words = f"waiting on {colleague}" if stretch.bucket == sprint_time.COLLEAGUE and colleague else LANE_WORDS[stretch.bucket]
    start = stretch.start
    shown = start.replace(second=0, microsecond=0) if window_start is not None and start <= window_start else start
    if stretch.open:  # runs to now: no end, no length and no deadline test, which the page makes from its clock (#2590)
        return {"bucket": stretch.bucket, "from": shown.isoformat(), "to": None, "open": True, "words": words, "label": None,
                "until": stretch.until.isoformat() if stretch.until is not None else None}
    minutes = int((stretch.end - start).total_seconds() // 60)
    return {"bucket": stretch.bucket, "from": shown.isoformat(), "to": stretch.end.isoformat(), "open": False, "words": words,
            "label": f"{words} {minutes // 60} h {minutes % 60:02d}" if minutes >= LABEL_MINUTES else None,
            "until": stretch.until.isoformat() if stretch.until is not None and stretch.until > stretch.end else None}


def _claimed_runs(sprint: SprintState, runs: Iterable[engine_runs_module.RunState],
                  events: Mapping[str, Sequence[Mapping]]) -> list[engine_runs_module.RunState]:
    """The engine runs with kept events that the sprint shows: a run of its issues or one its manager session started."""
    named = sprint_issue_numbers(sprint)
    return [run for run in sorted(runs, key=lambda r: (r.issue, r.run))
            if run.project == sprint.project_id and run.run in events
            and (run.issue in named or (run.starter is not None and is_manager_session(sprint, run.starter)))]


def _owned_records(run: engine_runs_module.RunState, records: Sequence[InboxRecord], lines: Collection[int]) -> list[dict]:
    """The owner records `_run_task` reads for `run`: its issue's, less the sprint's check lines, answered or still asked."""
    return [{"waiting_since": r.waiting_since, "answered_at": r.answered_at} for r in records
            if r.item.get("issue") == run.issue and id(r) not in lines
            and (r.answered_at is not None or not r.item["answered"])]


def _run_task(run: engine_runs_module.RunState, records: Sequence[InboxRecord], holds: Iterable[sprint_time.Hold],
              events: Mapping[str, Sequence[Mapping]], window: tuple[datetime, datetime],
              roots: Mapping[str, Sequence[Mapping]], lines: Collection[int] = frozenset(),
              closed: Collection[str] = frozenset()) -> sprint_time.TaskTime:
    return sprint_time.place_task(events[run.run], _owned_records(run, records, lines), holds, run.engine_alive, window,
                                  roots.get(run.run), run.run in closed)


def _sprint_tasks(sprint: SprintState, records: Sequence[InboxRecord], runs: Iterable[engine_runs_module.RunState],
                  events: Mapping[str, Sequence[Mapping]], window: tuple[datetime, datetime],
                  roots: Mapping[str, Sequence[Mapping]] = EMPTY,
                  closed: Collection[str] = frozenset()) -> list[sprint_time.TaskTime]:
    """The time of each task of a sprint over `window`: its shown engine runs with kept events."""
    lines = {id(r) for r in sprint_checks(sprint, records)}
    return [_run_task(run, records, sprint.holds, events, window, roots, lines, closed)
            for run in _claimed_runs(sprint, runs, events)]


NO_ACTIVITY = ActivityFold()


def sprint_session(sprint: SprintState, activity: ActivityFold, session_id: str) -> bool:
    """Whether `session_id` is a manager of `sprint`: its current one (`is_manager_session`) or one the log named for it
    (`ActivityFold.managed`), so an earlier manager's time stays the sprint's after a takeover."""
    return is_manager_session(sprint, session_id) or activity.managed.get(session_id) == (sprint.project_id, sprint.sprint_id)


def _sprint_active(sprint: SprintState, activity: ActivityFold, end: datetime) -> list[tuple[datetime, datetime]]:
    """The working and delivery-moving intervals of the sprint's manager sessions (`sprint_session`) and of the deliveries of its
    issues (`sprint_issue_numbers`) whichever session runs them, all of its project; an open one runs to `end`."""
    spans: list[tuple[int, int | None]] = []
    for intervals in (activity.working, activity.delivery):
        spans.extend(span for session_id, found in intervals.items() if sprint_session(sprint, activity, session_id)
                     for span in found)
    named = sprint_issue_numbers(sprint)
    spans.extend(span for (project, issue), found in activity.issues.items()
                 if project in (None, sprint.project_id) and issue in named for span in found)
    return [(datetime.fromtimestamp(start / 1000, timezone.utc),
             end if stop is None else datetime.fromtimestamp(stop / 1000, timezone.utc)) for start, stop in spans]


ColleagueWaits = Mapping[str, Sequence[tuple[datetime, datetime | None]]]


def _when(text: object) -> datetime | None:
    """The UTC time of the ISO `text`, or None when it is not one."""
    try:
        found = datetime.fromisoformat(text)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return found if found.tzinfo is not None else found.replace(tzinfo=timezone.utc)


def colleague_waits(sprints: Iterable[SprintState], cards: Iterable[Mapping], records: Iterable[InboxRecord],
                    sprint_of: Callable[[str, object], SprintState | None]) -> dict[str, list[tuple[datetime, datetime | None]]]:
    """The `(since, end)` waits on the colleague who started each sprint, by sprint id (a sprint the owner started has none; `end`
    None while open; `sprint_time.colleague_intervals` cuts each at its handover): every open `cards` entry of a sprint from its
    `waiting_since` (`derive_view` passes no held sprint's card: it is nobody's turn); each answered or withdrawn question from `first_asked or at` to the end; the decided brief from `sent_at` to
    `decided_at`; and each person check `sprint_of` names to a sprint, from `ready_since` (else `waiting_since`) to `answered_at`
    (open: no end), read from the whole `records` before the owner's handoff clips them (`derive_view`'s `owner_time`, #2458)."""
    starters = {s.sprint_id: s for s in sprints if s.started_by is not None}
    waits: dict[str, list[tuple[datetime, datetime | None]]] = {}

    def add(sprint_id: str, since: object, end: object = None) -> None:
        start, stop = _when(since), None if end is None else _when(end)
        if start is not None and (end is None or stop is not None):
            waits.setdefault(sprint_id, []).append((start, stop))

    for card in cards:
        if card["sprint_id"] in starters:
            add(card["sprint_id"], card["waiting_since"])
    for sprint in starters.values():
        for question in sprint.questions:
            end = question.answered_at if question.answer is not None else question.withdrawn_at
            if end is not None:
                add(sprint.sprint_id, question.first_asked or question.at, end)
        if sprint.brief is not None and sprint.brief.decided_at is not None:
            add(sprint.sprint_id, sprint.brief.sent_at, sprint.brief.decided_at)
    for record in records:
        named = sprint_of(record.item.get("project_id"), record.item.get("issue"))
        if named is None or named.sprint_id not in starters:
            continue
        if held_checks.person_check(record.item) and record.answered_at is not None:
            add(named.sprint_id, record.ready_since or record.waiting_since, record.answered_at)
        elif held_checks.eligible(record.item):
            add(named.sprint_id, record.ready_since or record.waiting_since)
    return waits


def lanes(sprints: Iterable[SprintState], records: Iterable[InboxRecord], runs: Sequence[engine_runs_module.RunState],
          events: Mapping[str, Sequence[Mapping]], now_ms: int | None,
          roots: Mapping[str, Sequence[Mapping]] = EMPTY,
          closed: Collection[str] = frozenset(), activity: ActivityFold = NO_ACTIVITY,
          colleague: ColleagueWaits | None = None) -> tuple[dict[str, dict], dict | None]:
    """The lane of each running sprint with a placed minute, by sprint id, and the view's `time` (None with no lane).
    A run in `closed` (stopped, its issue read closed, #2357) ends at its last event, so it accrues no more time.
    `activity` adds each sprint's manager sessions' intervals to its lane (#2399), so a sprint with activity and no run has a lane too;
    the sentence reads each sprint's `lane_minutes`, the same stretches the lane draws. `colleague` adds each sprint's waits on its
    starter (`colleague_waits`, #2458), so a sprint whose brief waits and has no run has a lane too."""
    colleague = colleague or {}
    if now_ms is None or not (events or activity.working or activity.delivery or colleague):
        return {}, None
    found: dict[str, dict] = {}
    waited: list[tuple[SprintState, dict[str, float]]] = []
    for sprint in sprints:
        if ended_at(sprint) is not None:
            continue
        named = [r for r in records if r.item.get("project_id") == sprint.project_id and not is_waiting(r.item)]
        window_end = datetime.fromtimestamp(now_ms / 1000, timezone.utc)
        window = (window_end - timedelta(hours=LANE_HOURS), window_end)
        tasks = _sprint_tasks(sprint, named, runs, events, window, roots, closed)
        stretches = sprint_time.sprint_lane(tasks, _sprint_active(sprint, activity, window_end), window, sprint_time.colleague_intervals(
            colleague.get(sprint.sprint_id, ()), window_end))
        if stretches:
            found[sprint.sprint_id] = {"stretches": [_stretch_entry(s, sprint.started_by, window[0]) for s in stretches]}
            waited.append((sprint, sprint_time.lane_minutes(stretches)))
    if not found:
        return {}, None
    clock_due.minute(now_ms)  # the window slides with the clock: the lanes' `from` and the sentence's rounded minutes, to the minute (#2590)
    # Each colleague is ranked apart, one entry per login (after the owner, before the lead), so the amount is that person's.
    ranked = []
    for bucket, phrase in WAIT_PHRASES.items():
        for login in (sorted({s.started_by for s, _ in waited if s.started_by}) if bucket == sprint_time.COLLEAGUE else (None,)):
            mine = [(s, m[bucket]) for s, m in waited if login is None or s.started_by == login]
            ranked.append((phrase.format(login=login), sum(minutes for _, minutes in mine), mine))
    phrase, total, mine = max(ranked, key=lambda entry: entry[1])
    top = max(mine, key=lambda pair: pair[1])[0]
    text = (WAIT_TEXT_SENTENCE.format(amount=_amount(total), phrase=phrase, project=top.project_id, title=sprint_title(top))
            if total >= 0.5 else NO_WAIT_TEXT)
    return found, {"legend": [{"bucket": b, "words": LANE_WORDS[b]} for b in sprint_time.BUCKETS], "text": text}


# The buckets a host-time span ranks as waiting, in the order a tie is decided; the sentence names one by its table label, `LANE_WORDS` (ADR-console-112).
HOST_WAITS = (sprint_time.WORKING_CHECKS, sprint_time.MERGE_LINE, sprint_time.OWNER, sprint_time.COLLEAGUE, sprint_time.LEAD,
              sprint_time.IDLE)
HOST_WEEK_DAYS = 6
OUTSIDE_TITLE = "Outside a sprint"


def _hours(minutes: float) -> str:
    n = int(minutes + 0.5)  # half up, as the page's `Math.round` does, never round-half-even
    return f"{n} min" if n < 60 else f"{n // 60} h" if n % 60 == 0 else f"{n // 60} h {n % 60:02d}"


def _host_span(rows: list[dict], label: str) -> dict:
    """One span of `host_time`: the host's buckets as the sum of the rows, the rows by waiting minutes, and the sentence."""
    shown = sorted((r for r in rows if r["unknown"] > 0 or any(r["buckets"].values())),
                   key=lambda r: (-sum(r["buckets"][b] for b in HOST_WAITS), -sum(r["buckets"].values()),
                                  r["sprint_id"] or "", r["project_id"] or ""))
    buckets = {bucket: sum(r["buckets"][bucket] for r in shown) for bucket in sprint_time.BUCKETS}
    # Each colleague is ranked apart, one entry per login, so the amount is that person's (#2458).
    ranked = []
    for bucket in HOST_WAITS:
        for login in (sorted({r["colleague"] for r in shown if r["colleague"]}) if bucket == sprint_time.COLLEAGUE else (None,)):
            mine = [r for r in shown if login is None or r["colleague"] == login]
            ranked.append((LANE_WORDS[bucket] if login is None else f"waiting on {login}", bucket,
                           sum(r["buckets"][bucket] for r in mine), mine))
    words, biggest, amount, mine = max(ranked, key=lambda entry: entry[2])
    if amount < 0.5:
        text = f"Nothing waited {label}."
    else:
        named = [r for r in mine if r["sprint_id"] is not None and r["buckets"][biggest] > 0]
        across = (" outside a sprint" if not named else f" in {named[0]['project_id']}'s {named[0]['title']}" if len(named) == 1
                  else f" across {len(named)} sprints")
        text = f"Most waiting {label}: {words}, {_hours(amount)}{across}"
    return {"buckets": buckets, "unknown": sum(r["unknown"] for r in shown), "rows": shown, "text": text}


def _claim_order(sprint: SprintState, first: datetime | None) -> tuple[bool, bool, str]:
    """The order among the sprints that show one run: the one alive at the run's first event, a running one, then the id."""
    ended = ended_at(sprint)
    alive = (first is not None and datetime.fromisoformat(sprint.stated_at) <= first
             and (ended is None or first <= datetime.fromisoformat(ended)))
    return (not alive, ended is not None, sprint.sprint_id)


def _row_feeds(sprint: SprintState | None, mine: Sequence[engine_runs_module.RunState], records: Sequence[InboxRecord],
               ) -> tuple[tuple[sprint_time.Hold, ...], list[tuple[engine_runs_module.RunState, list[InboxRecord], Collection[int]]]]:
    """What a `host_time` row reads: its holds and, for each of its runs, the owner records and check lines `_run_task` takes."""
    if sprint is None:
        return (), [(run, [r for r in records if r.item.get("project_id") == run.project and not is_waiting(r.item)], frozenset())
                    for run in mine]
    named = [r for r in records if r.item.get("project_id") == sprint.project_id and not is_waiting(r.item)]
    lines = {id(r) for r in sprint_checks(sprint, named)}
    return tuple(sprint.holds), [(run, named, lines) for run in mine]


def _host_row(sprint: SprintState | None, placed: dict[str, float], unknown: float) -> dict:
    return {"sprint_id": None if sprint is None else sprint.sprint_id,
            "project_id": None if sprint is None else sprint.project_id,
            "title": OUTSIDE_TITLE if sprint is None else sprint_title(sprint),
            "colleague": None if sprint is None else sprint.started_by,
            "buckets": placed, "unknown": unknown}


def _row_intervals(sprint: SprintState | None, activity: ActivityFold, colleague: ColleagueWaits, end: datetime,
                   ) -> tuple[list[tuple[datetime, datetime]], list[tuple[datetime, datetime]]]:
    """A row's activity and colleague intervals as `sprint_lane` takes them (a sprint's; the outside-a-sprint row has none)."""
    if sprint is None:
        return [], []
    return _sprint_active(sprint, activity, end), sprint_time.colleague_intervals(colleague.get(sprint.sprint_id, ()), end)


def _whole_spans(windows: Mapping[str, tuple[datetime, datetime]],
                 owners: Sequence[tuple[SprintState | None, list[engine_runs_module.RunState]]], records: Sequence[InboxRecord],
                 events: Mapping[str, Sequence[Mapping]], roots: Mapping[str, Sequence[Mapping]], closed: Collection[str],
                 activity: ActivityFold, colleague: ColleagueWaits, end: datetime) -> tuple[dict[str, dict], bool]:
    """`host_time`'s spans, each window's rows worked out whole from the record, and whether a stretch or a span runs to now."""
    spans = {}
    to_now = False  # a stretch or a span of unknown runs to now, so the minutes grow with the clock
    for name, window in windows.items():
        rows = []
        for sprint, mine in owners:
            if not mine and sprint is None:
                continue
            holds, feeds = _row_feeds(sprint, mine, records)
            tasks = [_run_task(run, named, holds, events, window, roots, lines, closed) for run, named, lines in feeds]
            active, waited = _row_intervals(sprint, activity, colleague, end)
            lane = sprint_time.sprint_lane(tasks, active, window, waited)
            placed, unknown = sprint_time.lane_minutes(lane), sprint_time.lane_unknown(tasks, lane)
            to_now = to_now or any(s.open for s in lane) or any(t.span is not None and t.span[1] >= end for t in tasks)
            rows.append(_host_row(sprint, placed, unknown))
        spans[name] = _host_span(rows, "today" if name == "today" else "in the last 7 days")
    return spans, to_now


def _clipped(intervals: Iterable[tuple[datetime, datetime]], window: tuple[datetime, datetime]) -> list[tuple[datetime, datetime]]:
    return [(max(start, window[0]), min(stop, window[1])) for start, stop in intervals
            if max(start, window[0]) < min(stop, window[1])]


def _run_inputs(run: engine_runs_module.RunState, records: Sequence[InboxRecord], lines: Collection[int],
                holds: Sequence[sprint_time.Hold], events: Mapping[str, Sequence[Mapping]], roots: Mapping[str, Sequence[Mapping]],
                closed: Collection[str]) -> tuple:
    """The value of everything `_run_task` reads for `run`, which the keep compares to know its past `TaskTime` still holds."""
    return (tuple(events[run.run]), None if roots.get(run.run) is None else tuple(roots[run.run]), run.engine_alive,
            run.run in closed, holds, _owned_records(run, records, lines))


def _past_run(run: engine_runs_module.RunState, records: Sequence[InboxRecord], lines: Collection[int],
              holds: Sequence[sprint_time.Hold], events: Mapping[str, Sequence[Mapping]], roots: Mapping[str, Sequence[Mapping]],
              closed: Collection[str], window: tuple[datetime, datetime]) -> hours_keep.PastRun:
    """`_run_task` over the past `window`, and whether the run is over before its end (UTC midnight): its span ends before it, or it has
    none and began before it, so it ended before the week (a run that began at or after midnight has none too)."""
    task = _run_task(run, records, holds, events, window, roots, lines, closed)
    if task.span is not None:
        return hours_keep.PastRun(task, task.span[1] < window[1])
    first = min((parse_rfc3339_utc(e["at"]) for e in events[run.run]), default=None)
    return hours_keep.PastRun(task, first is None or first < window[1])


def _ended_before(window: tuple[datetime, datetime]) -> sprint_time.TaskTime:
    """What `place_task` gives over `window` for a task that ended before it: no segment, its whole window unplaced, no span."""
    return sprint_time.TaskTime([], dict.fromkeys(sprint_time.BUCKETS, 0.0), (window[1] - window[0]).total_seconds() / 60, [])


def _kept_spans(keep: hours_keep.HoursKeep,
                owners: Sequence[tuple[SprintState | None, list[engine_runs_module.RunState]]], records: Sequence[InboxRecord],
                events: Mapping[str, Sequence[Mapping]], roots: Mapping[str, Sequence[Mapping]], closed: Collection[str],
                activity: ActivityFold, colleague: ColleagueWaits, midnight: datetime, end: datetime) -> tuple[dict[str, dict], bool]:
    """`_whole_spans` with each row's part before `midnight` kept (ADR-console-137): today's part is worked out each pass and is both
    the today span's row and the week row's last part; the week row joins it to the kept past part, the same stretches and spans the
    whole way builds, so its minutes and unknown come out equal. A row's past part is reused while the value of everything it reads
    (its runs' events, roots, liveness, closing and owner records, its holds, its activity and colleague intervals) compares equal.
    The keep has two levels: a run's past `TaskTime` by that run's own inputs, and the row's past lane by its runs' past segments and spans
    and its clipped intervals, so a new event today of a live run places only that run again and leaves the row's lane kept."""
    past_window, today_window = (midnight - timedelta(days=HOST_WEEK_DAYS), midnight), (midnight, end)
    rows: dict[str, list[dict]] = {"today": [], "week": []}
    to_now = False
    with keep.session(past_window) as session:
        for sprint, mine in owners:
            if not mine and sprint is None:
                continue
            holds, feeds = _row_feeds(sprint, mine, records)
            active, waited = _row_intervals(sprint, activity, colleague, end)
            past_active, past_waited = _clipped(active, past_window), _clipped(waited, past_window)

            row = None if sprint is None else (sprint.project_id, sprint.sprint_id)
            kept = [session.run((row, run.run), _run_inputs(run, named, lines, holds, events, roots, closed),
                                lambda run=run, named=named, lines=lines:
                                _past_run(run, named, lines, holds, events, roots, closed, past_window))
                    for run, named, lines in feeds]
            tasks = [past.task for past in kept]
            # a run over before midnight places nothing for today: its today part is the empty one `place_task` gives
            today = [_ended_before(today_window) if past.over
                     else session.today(lambda run=run, named=named, lines=lines:
                                        _run_task(run, named, holds, events, today_window, roots, lines, closed))
                     for past, (run, named, lines) in zip(kept, feeds)]
            today_lane = sprint_time.sprint_lane(today, active, today_window, waited)

            def past_part() -> hours_keep.Past:
                return hours_keep.Past(tuple(sprint_time.sprint_lane(tasks, past_active, past_window, past_waited)),
                                       tuple(t.span for t in tasks if t.span is not None))

            inputs = ([(tuple(t.segments), t.span) for t in tasks], past_active, past_waited)
            past = session.row(row, inputs, past_part)
            week_lane = hours_keep.join(past.stretches, today_lane, midnight, end)
            week_spans = [*past.spans, *(t.span for t in today if t.span is not None)]
            week = [sprint_time.TaskTime([], {}, 0.0, [], 0.0, span) for span in week_spans]
            rows["today"].append(_host_row(sprint, sprint_time.lane_minutes(today_lane), sprint_time.lane_unknown(today, today_lane)))
            rows["week"].append(_host_row(sprint, sprint_time.lane_minutes(week_lane), sprint_time.lane_unknown(week, week_lane)))
            to_now = (to_now or any(s.open for s in today_lane) or any(s.open for s in week_lane)
                      or any(span[1] >= end for span in week_spans))
    return ({"today": _host_span(rows["today"], "today"), "week": _host_span(rows["week"], "in the last 7 days")}, to_now)


def host_time(sprints: Iterable[SprintState], records: Iterable[InboxRecord], runs: Sequence[engine_runs_module.RunState],
              events: Mapping[str, Sequence[Mapping]], now_ms: int | None, registered: Collection[str],
              roots: Mapping[str, Sequence[Mapping]] = EMPTY, closed: Collection[str] = frozenset(),
              activity: ActivityFold = NO_ACTIVITY, colleague: ColleagueWaits | None = None) -> dict | None:
    """The host's minutes over today (UTC midnight to now) and the last 7 days (UTC midnight six days ago to now): None with no clock
    or no kept ledger. Each engine run is placed once, for the sprint that shows it and was alive at its first event, else a running
    one, else the first by id; a run no sprint shows is the outside-a-sprint row.
    A row's buckets are `sprint_time.lane_minutes` of its runs' tasks plus, for a sprint, its activity (`activity`, #2399: the
    working and delivery-moving intervals `_sprint_active` gives), resolved per minute, the same stretches the desk lane draws, and its
    `unknown` is `sprint_time.lane_unknown` of the same lane: a row never counts more than the span, a working manager leaves no idle
    and no unknown, and runs idle or unknown together count once. `colleague` (`colleague_waits`, #2458) adds each sprint's waits on
    its starter, drawn as `COLLEAGUE` time, and a row's `colleague` is that starter. A sprint with activity and no run has its row too; the
    outside-a-sprint row has no activity. ADR-console-110's 'a sprint sums its tasks' is stale on every row.
    Under `hours_keep.keeping` (ADR-console-137, #2750) each row's part before UTC midnight is kept in memory, by the value of the
    inputs it read, and joined at midnight to today's part, worked out every pass for both spans; the summary is the same whole dict,
    clock instant included, as with no keep, where the week is worked out whole each pass."""
    if now_ms is None or not events:
        return None
    colleague = colleague or {}
    records, sprints = list(records), list(sprints)
    end = datetime.fromtimestamp(now_ms / 1000, timezone.utc)
    midnight = end.replace(hour=0, minute=0, second=0, microsecond=0)
    windows = {"today": (midnight, end), "week": (midnight - timedelta(days=HOST_WEEK_DAYS), end)}
    claimants: dict[str, list[SprintState]] = {}
    for sprint in sprints:
        for run in _claimed_runs(sprint, runs, events):
            claimants.setdefault(run.run, []).append(sprint)
    owned: dict[str, list[engine_runs_module.RunState]] = {}
    for run in sorted(runs, key=lambda r: (r.issue, r.run)):
        if run.run in claimants:
            first = min((parse_rfc3339_utc(e["at"]) for e in events[run.run]), default=None)
            owned.setdefault(min(claimants[run.run], key=lambda s: _claim_order(s, first)).sprint_id, []).append(run)
    owners: list[tuple[SprintState | None, list[engine_runs_module.RunState]]] = [
        (sprint, owned.get(sprint.sprint_id, [])) for sprint in sorted(sprints, key=lambda s: s.sprint_id)]
    owners.append((None, [run for run in sorted(runs, key=lambda r: (r.issue, r.run))
                          if run.project in registered and run.run in events and run.run not in claimants]))
    keep = hours_keep.active()
    if keep is None:
        spans, to_now = _whole_spans(windows, owners, records, events, roots, closed, activity, colleague, end)
    else:
        spans, to_now = _kept_spans(keep, owners, records, events, roots, closed, activity, colleague, midnight, end)
    # Both windows start at a UTC midnight: with nothing running to now their minutes and sentences change only at the next one (#2590)
    (clock_due.minute if to_now else clock_due.midnight)(now_ms)
    return {"legend": [{"bucket": b, "words": LANE_WORDS[b]} for b in sprint_time.BUCKETS], **spans}


def _sprint_entry(state: SprintState, now_ms: int | None, managers: bool, sessions: Sequence[SessionState],
                  deliveries: Mapping[str, Sequence[DeliveryState]], records: Sequence[InboxRecord] = (),
                  capacity: Mapping = EMPTY, nudges: bool = True, looked: str | None = None,
                  movement: ProjectMovement | None = None, wait_lines: Sequence[Mapping] = (),
                  waits_of: Callable[[DeliveryState], WaitSignals | None] = lambda run: None, prompted: bool = False,
                  engine: engine_runs_module.SprintEngine = engine_runs_module.NO_ENGINE,
                  move: MoveNote | None = None, titles: Mapping[int, str] = EMPTY,
                  associated: Sequence[str] = (), permission_held: bool = False, repo: str | None = None,
                  lane: Mapping | None = None, held_away: Collection[tuple[str, str]] = (),
                  home_away: Collection[tuple[str, str]] = (),
                  manager_known_working: bool = False, colleague: str | None = None, room: bool = False,
                  unmoved: bool = False, gone: bool = False, no_room: bool = False, signals: tuple[int | None, int | None] = NO_SIGNALS,
                  steps: Mapping[str, OpenStep] | None = None, registry: Sequence[SessionState] = (),
                  runs: Sequence[engine_runs_module.RunState] = (), gone_sessions: Collection[str] = ()) -> dict:
    stated_ms = _millis(state.stated_at)
    elapsed = 0 if now_ms is None else now_ms - stated_ms
    if now_ms is not None:
        clock_due.ago(now_ms, stated_ms)  # `age_text` counts minutes, then hours, then days (#2590)
    report = state.report
    closing = state.closing
    stages = (sorted((issue, stage, CLOSING_OUTCOME_TEXT[stage])
                     for issue, stage in closing.issues) if closing is not None
              else [] if report is None else effective_stages(state, engine))
    # A check addressed to a colleague is not the owner's turn: the owner's lines, waiting and ball leave it out,
    # but it has asked someone (`asked`), so a quiet sprint holding it is not one that has asked nobody (#2276).
    mine = [r for r in records if (r.item["project_id"], r.item["key"]) not in held_away]
    waiting = sprint_waiting(state, mine)
    checks = sprint_checks(state, mine)
    asked = bool(checks) or len(_sprint_named(state, mine)) < len(_sprint_named(state, records))
    groups = [(issue, stage if stage in (LANDED, HELD, QUEUED) else "delivery")
              for issue, stage, _ in stages if stage != DROPPED]
    counts = {
        "landed": sum(group == LANDED for _, group in groups),
        "in_delivery": sum(group == "delivery" for _, group in groups),
        "queued": sum(group == QUEUED for _, group in groups),
        "held": sum(group == HELD for _, group in groups),
        "total": len(stages),
    }
    progressing = report is not None and closing is None
    manager_state, manager_text, retry = manager_status(state, bool(sessions), now_ms, managers, gone)
    quota = started_quota(state, capacity, sessions)
    live = live_profile(state, sessions)
    account_out = quota is not None and manager_state == STARTED
    listed = [s.state for s in sessions]
    manager_ids = {s.session_id for s in sessions}
    if state.manager_session is not None:
        manager_ids.add(state.manager_session)
    waits = wait_signals(state, movement, manager_ids, engine=engine)
    # The helper a typed wait names (#2490): read from every session and engine run the console holds, fresh on each derive.
    alive = helper_wait.liveness(None if report is None else report.wait_helper, registry, runs, gone_sessions)
    helper_gone = alive is False
    unnoticed, picked = helper_wait.unnoticed(state, registry, runs, sprint_issue_numbers(state), now_ms, (waits.output_ms, waits.check_ms), gone_sessions) if helper_gone else (None, None)
    waits = replace(waits, unnoticed_ms=unnoticed, picked_ms=picked)
    own_sessions = [*listed, *associated]  # the line's quiet reading counts a worker running a delivery of its issues, as `quiet` below (issue 2855)
    name, text = sprint_state(state, now_ms, waiting, quota, listed=own_sessions, waits=waits)
    ended = ended_at(state)
    failed = failed_start(state, bool(sessions), managers)
    own = sorted((m for m in (() if movement is None else movement.sessions)
                  if m.sprint_id == state.sprint_id), key=lambda m: m.session_id)
    deaf = any(m.held and m.session_id in manager_ids for m in own)
    reset_wait = waits_on_reset(state, quota, now_ms)
    # A manager listed as working is never moved nor drawn as moving (issue 2539): the row reads the reset.
    manager_working = manager_known_working or listed_working(sessions)
    # An account that is not known (`live` None, issue 2568) offers no move either: the note was made for another reading.
    if (manager_working or live is None) and move is not None and move.offer:
        move = None
    # Another account has room and the console moves this manager itself (#2418): the row says so, not the reset.
    self_moved = (reset_wait and room and not manager_working and move is None and state.stalled is None and not unmoved
                  and not any(e.get("owner") for e in capacity["profiles"] if e["profile"] == live))
    if self_moved and name == QUOTA:
        text = MOVING_TO_ROOM_TEXT
    wait = sprint_wait(state, now_ms, own_sessions, waits)
    quiet = sprint_quiet_for(state, now_ms, own_sessions, waits)
    closed = _closed_ms(state)
    if quiet is not None and closed is not None:
        quiet = min(quiet, max(0, now_ms - closed))
    standing = stated_hold(state, now_ms)  # the stated wait before its helper is read, which names the instant it ends
    hold = stated_hold(state, now_ms, helper_gone)
    helper = None
    if (report is not None and report.wait_helper is not None and standing is not None and standing[0] == WAIT_UNTIL
            and ended_at(state) is None):
        since = None if report.helper_since is None else _millis(report.helper_since)
        if now_ms is not None and since is not None:
            clock_due.ago(now_ms, since)  # `waited_text` counts minutes, then hours, then days
        helper = {"kind": report.wait_helper[0], "name": report.wait_reason, "alive": alive, "since": report.helper_since,
                  "waited_text": None if now_ms is None or since is None else helper_wait.waited_text(now_ms - since)}
    work = (None if report is None
            else work_words.work_sentence(groups, report.finished, titles, sprint_title(state)))
    idle = (any(group in ("delivery", QUEUED) for _, group in groups) and not engine.moving_issues
            and quiet is not None)
    parts = (None, None, None) if report is None else work_words.work_parts(
        groups, report.finished, titles, sprint_title(state))
    finished_since_card = None
    if report is not None and report.finished_at is not None:
        # The card's age as the card shows it: a replacing question keeps the first one's, and an answered look
        # card whose approval is not yet posted still waits (the cards `sprint_waiting` counts).
        opened = [datetime.fromisoformat(q.first_asked or q.at) for q in (*open_questions(state), *pending_looks(state))]
        opened += [datetime.fromisoformat(r.waiting_since) for r in _sprint_named(state, mine)
                   if r not in checks and not r.item.get("answered")]
        if opened and datetime.fromisoformat(report.finished_at) > min(opened):
            finished_since_card = parts[1]
    building = (work_words.moving_sentence(engine.moving_issues, titles, sprint_title(state))
                if engine.moving_issues else None)
    reset = (quota.until if quota is not None else state.manager.until) if reset_wait and not self_moved else None

    # The quiet minutes of a sprint quiet for under the hour (None otherwise): its ball is nobody, yet it reads moving. An ended
    # helper's wait nobody picked up (#2753) is quiet from its own moment and reads stuck at once.
    calm = (q if waits.unnoticed_ms is None and (q := sprint_quiet_for(state, now_ms, own_sessions, waits)) is not None
            and q < STUCK_AFTER_MS else None)

    def read(waiting: int) -> tuple:
        """The ball, the reading and the turn of the sprint with `waiting` items waiting on it: (ball, now_text, until, turn)."""
        ball = sprint_ball(state, now_ms, waiting, own_sessions, waits, failed_start=failed, deaf=deaf,
                           prompted=prompted, account_out=reset_wait, signals=signals, helper_gone=helper_gone)
        rule, now_text = ((RULE_QUOTA, with_refusal(state, building) if building and shows_moving(state) else move.text)
                          if move is not None else sprint_reading(
            state, quota, listed, waiting, stages, ball, wait,
            failed_start=failed, deaf=deaf, prompted=prompted, hold=hold, work=work, moving=building, idle=idle,
            account_out=reset_wait, finished=finished_since_card, signals=signals))
        limit = rule == RULE_OTHER and "usage-limit" in engine.waits and now_text == engine.later
        if self_moved and rule == RULE_QUOTA and now_text in (ACCOUNT_OUT_TEXT, ACCOUNT_OUT_UNKNOWN_TEXT):
            now_text = MOVING_TO_ROOM_TEXT
        until = reset if rule == RULE_QUOTA else (
            hold[1] if rule == RULE_WAIT_UNTIL and hold is not None else engine.later_until if limit else None)
        # Every card of the sprint is addressed to its starter (`colleague`) and no open tracker item of the owner's waits on
        # it (`waiting` less its own open questions and pending looks, which are cards): the owner's turn is read as the colleague's.
        theirs = (colleague if rule == RULE_OWNER and not deaf
                  and waiting - len(open_questions(state)) - len(pending_looks(state)) == 0 else None)
        moved = self_moved and rule == RULE_QUOTA
        # A quiet sprint reads moving until it has been quiet for an hour, a brief being drafted included, and the line's
        # deadline for that is noted here too, as drafting returns before the state notes it.
        stuck_ball = BALL_MANAGER if ball == BALL_NOBODY and calm is not None else ball
        if stuck_ball != ball:
            clock_due.flips_at(now_ms, now_ms - calm + STUCK_AFTER_MS)
        return ball, now_text, until, sprint_turn(None if ended is not None else RULE_LATER if limit else RULE_MOVED if moved else rule,
                                                  stuck_ball, until, theirs, waiting)

    ball, now_text, until, turn = read(waiting)
    # The owner's Home reads the line again without the owner's held checks (`home_away`, issue 2855): they ask their sprints
    # and are no wait of its own, so a sprint they alone hold up counts by what its line would read without them.
    home_line = None
    if home_away:
        home_waiting = sprint_waiting(state, [r for r in mine if (r.item["project_id"], r.item["key"]) not in home_away])
        if home_waiting != waiting:
            home_name, _ = sprint_state(state, now_ms, home_waiting, quota, listed=own_sessions, waits=waits)
            home_turn = read(home_waiting)[3]
            reread = {"state": home_name, "turn": home_turn.turn, "turn_text": home_turn.text, "turn_until": home_turn.until, "turn_to": home_turn.to}
            if reread != {"state": name, "turn": turn.turn, "turn_text": turn.text, "turn_until": turn.until, "turn_to": turn.to}:
                home_line = reread
    blocked = (ball != BALL_NOBODY or permission_held or state.stop_at is not None or quota is not None or asked
               or engine.stopped or not sprint_open_issues(state)
               or (state.manager is not None and state.manager.state == WAITING))
    if now_ms is not None and quiet is not None and not blocked:
        clock_due.flips_at(now_ms, now_ms - quiet + card_entries.HELD_AFTER_MS)  # the sprint is held from then (#2590)
    held = card_entries.held_since(now_ms, quiet, blocked)
    now_titled = (progressing and work is not None and now_text is not None and now_text in (
        work, NOW_QUIET_TEXT.format(phrase=work[0].lower() + work[1:])))
    minute = nudges and state.manager is not None and state.manager.state == STARTED
    # The manager is in a step and a relayed message waits for it (#2657): the step form of the Tell line and pick-up.
    step = (None if ended is not None or not any(m.delivered_at is not None and m.lost_at is None for m in unread(state))
            else (steps or {}).get(state.sprint_id))
    # A message the relay delivered that stays unread past `CONFIRMED_UNREAD_AFTER_MS` (#2657); the bound names its next change.
    unread_since = (None if ended is not None or now_ms is None else confirmed_unread_since(state, now_ms))
    stated = hold is not None and hold[0] == WAIT_UNTIL and now_text == NOW_WAIT_TEXT
    stated_until = hold[1] if hold is not None and hold[0] == WAIT_UNTIL and ended is None else None
    return {
        "type": "sprint",
        "sprint_id": state.sprint_id,
        "title": sprint_title(state),
        "goal": state.goal,
        "goal_pictures": [{"id": picture, "line": GOAL_PICTURE_LINE.format(n=n), "pair": None}
                          for n, picture in enumerate(state.goal_pictures, 1)],
        "state": name,
        "state_text": text,
        "ball": ball,
        "ball_text": None if ball is None else ball_words(ball, manager_working, wait, stuck=not (ball == BALL_NOBODY and calm is not None)),
        "held_since": None if held is None else _utc(held),
        "now_text": now_text,
        "now_until": (hold[1] if stated else until if now_text == ACCOUNT_OUT_TEXT
                      else engine.later_until if now_text == engine.later else None),
        "now_reason": report.wait_reason if stated else None,
        "stated_until": stated_until,
        "helper": helper,
        "turn": turn.turn, "turn_text": turn.text, "turn_until": turn.until, "turn_to": turn.to, "sign": turn.sign,
        **({} if home_line is None else {"home_line": home_line}),
        "faults_text": None if ended is not None else faults_text(len(open_faults(state))),
        "lane": lane,
        "stated_at": state.stated_at,
        "started_by": state.started_by,
        "age_text": age_text(elapsed),
        "manager_text": (MOVING_TO_ROOM_TEXT if self_moved and account_out
                         else account_out_text(quota.until) if account_out else manager_text),
        "manager_state": manager_state,
        "permission_text": None if state.permission is None else state.permission.text,
        "manager_until": (None if self_moved and account_out else quota.until if account_out else state.manager.until
                          if manager_state == WAITING and state.manager is not None else None),
        "manager_profile": None if state.manager is None else state.manager.profile,
        "running": engine.running_view(),
        "retry": retry, "move": move is not None and move.offer, "room": room,
        "progress": counts if progressing else None,
        "progress_text": work_words.progress_text(counts) if progressing else None,
        "work_text": work if progressing and not now_titled else None, "now_titled": now_titled,
        "legend": work_words.progress_legend(counts) if progressing else None,
        "finished_text": parts[1] if progressing else None,
        "next_text": parts[2] if progressing else None,
        "done_text": work_words.done_text(counts["landed"], len(groups)) if progressing else None,
        "report_groups": (work_words.report_groups(
            groups, titles, sprint_title(state),
            lambda issue: None if repo is None else ISSUE_URL.format(repo=repo, issue=issue)) if progressing else None),
        "status": report.status if progressing else None,
        "status_at": report.at if progressing else None,
        "next": report.next_step if progressing else None,
        "milestone": None if report is None else report.milestone,
        "tracker_url": None if report is None else report.tracker_url,
        "issues": [{"issue": issue, "stage": stage, "stage_text": text}
                   for issue, stage, text in stages],
        "waiting": waiting,
        "checks": [{"project_id": r.item["project_id"], "key": r.item["key"],
                    "issue": r.item["issue"], "question": r.item["question"],
                    "text": CHECK_LINE_TEXT.format(question=r.item["question"]),
                    **({} if home.owner_decision(r.item) else {"decision": False})}
                   for r in checks],
        "waits": [dict(w) for w in wait_lines],
        "live_faults": [{**fault_entry(f), "text": LIVE_FAULT_TEXT.format(
            issue=f.issue, observed=f.observed, when=f.when, proven=f.proven),
                         "hit_text": LIVE_FAULT_HIT_TEXT.format(observed=f.observed),
                         "evidence_text": LIVE_FAULT_EVIDENCE_TEXT.format(
                             when=f.when, issue=f.issue, proven=f.proven)}
                        for f in open_faults(state)],
        "sessions": [_session_entry(s, deliveries, now_ms, STATE_TEXT, waits_of)
                     for s in _ordered(sessions)],
        "messages": [_message_entry(m, now_ms, minute, retry, looked, ended is not None, reset_wait, reset, no_room,
                                    step is not None)
                     for m in _shown_messages(state.messages, looked)],
        "approval": _approval_entry(state, now_ms, minute, retry, looked, ended is not None, reset_wait, reset, no_room,
                                    step is not None),
        "tell_text": (None if ended is not None
                      else TELL_STEP_TEXT.format(step=step.text) if step is not None
                      else TELL_MINUTE_TEXT if minute else TELL_TURN_TEXT),
        "tell_since": None if step is None else _utc(step.since_ms),
        "unread_text": (None if unread_since is None else UNREAD_DELIVERED_TEXT if step is None
                        else UNREAD_STEP_TEXT.format(step=step.text)),
        "unread_since": unread_since,
        "reach_text": UNREACHABLE_TEXT if unreachable(state) else None,
        "stoppable": (state.stop_at is None and state.stopped_at is None and ended is None),
        "ended_at": ended,
        "stop_text": (STOP_FAILED_TEXT.format(reason=state.stop_reason)
                      if state.stop_reason is not None and state.stopped_at is None else None),
        "closing": None if state.closing is None else _closing_entry(state.closing, state),
        "state_until": quota.until if name == QUOTA and not self_moved else None,
        "pictures": _picture_entries(report.pictures) if progressing else [],
        "movement": {
            "sessions": [{"session_id": m.session_id, "manager": m.session_id in manager_ids,
                          "read_at": None if m.read_ms is None else _utc(m.read_ms)}
                         for m in own],
            "nudged_at": state.idle_nudged_at,
            "issues": sorted(sprint_issue_numbers(state)), "engine": waits.engine.as_json(),
            "engine_issues": sorted(waits.engine.issues),
            "waits": {"ci_at": None if waits.ci_ms is None else _utc(waits.ci_ms),
                      "commit_at": None if waits.commit_ms is None else _utc(waits.commit_ms),
                      "release_at": None if waits.release_ms is None else _utc(waits.release_ms),
                      "lock_at": None if waits.lock_ms is None else _utc(waits.lock_ms)},
            "base_at": _utc(_base_ms(state)),
        },
    }


def _project_entry(state: ProjectState, sessions: Sequence[SessionState],
                   deliveries: Mapping[str, Sequence[DeliveryState]], now_ms: int | None,
                   sprints: Sequence[SprintState] = (), managers: bool = True,
                   sprint_sessions: Mapping[str, Sequence[SessionState]] | None = None,
                   records: Sequence[InboxRecord] = (), finished: Sequence[SprintState] = (),
                   capacity: Mapping = EMPTY, nudges: bool = True, looked: str | None = None,
                   movement: ProjectMovement | None = None, notices: Sequence[Mapping] = (),
                   notice_post: bool = False, overlaps: Sequence[Mapping] = (),
                   sprint_waits: Mapping[str, Sequence[Mapping]] | None = None,
                   waits: Sequence[Mapping] = (), read: ReadState | None = None,
                   questions: Mapping | None = None, prompted: Collection[str] = (),
                   engine_runs: Sequence[Mapping] = (), engine_states: Sequence[engine_runs_module.RunState] = (),
                   closed_issues: Collection[int] = (),
                   moves: Mapping[str, MoveNote] | None = None, titles: Mapping[int, str] = EMPTY,
                   repo: str | None = None, associated: Mapping[str, Sequence[str]] | None = None,
                   permission_held: Collection[str] = (), suite_time: SuiteTime | None = None,
                   lane_of: Mapping[str, Mapping] | None = None,
                   held_away: Collection[tuple[str, str]] = (), home_away: Collection[tuple[str, str]] = (),
                   working_managers: Collection[str] = (), room: Collection[str] = (),
                   unmoved: Collection[str] = (), gone: Collection[str] = (), no_room: Collection[str] = (), colleague_of: Mapping[str, str] | None = None,
                   progress: Mapping[str, tuple[int | None, int | None]] | None = None,
                   steps: Mapping[str, OpenStep] | None = None,
                   registry: Sequence[SessionState] = (), earlier: Sequence[engine_runs_module.RunState] = (),
                   gone_sessions: Collection[str] = ()) -> dict:
    manager_ids: dict[str, set[str]] = {}
    for sprint in sprints:
        ids = {s.session_id for s in (sprint_sessions or {}).get(sprint.sprint_id, ())}
        if sprint.manager_session is not None:
            ids.add(sprint.manager_session)
        manager_ids[sprint.sprint_id] = ids

    def waits_of(run: DeliveryState) -> WaitSignals | None:
        sprint = run_sprint(run, sprints, manager_ids)
        if sprint is None:
            return None
        return wait_signals(sprint, movement, manager_ids[sprint.sprint_id],
                            issues={i.issue for i in run.issues}, session_id=run.session_id)

    def entries(group: Sequence[SprintState]) -> list[dict]:
        return [_sprint_entry(s, now_ms, managers, (sprint_sessions or {}).get(s.sprint_id, ()),
                              deliveries, records, capacity, nudges, looked, movement,
                              (sprint_waits or {}).get(s.sprint_id, ()), waits_of,
                              prompted=s.sprint_id in prompted,
                              engine=engine_runs_module.sprint_engine(
                                  engine_states, s.project_id, sprint_issue_numbers(s), now_ms,
                                  lambda session, sprint=s: is_manager_session(sprint, session),
                                  closed_issues),
                              move=(moves or {}).get(s.sprint_id), titles=titles,
                              associated=(associated or {}).get(s.sprint_id, ()),
                              permission_held=s.sprint_id in permission_held, repo=repo,
                              lane=(lane_of or {}).get(s.sprint_id), held_away=held_away, home_away=home_away,
                              manager_known_working=s.sprint_id in working_managers,
                              colleague=(colleague_of or {}).get(s.sprint_id),
                              room=s.sprint_id in room, unmoved=s.sprint_id in unmoved, gone=s.sprint_id in gone, no_room=s.sprint_id in no_room,
                              signals=(progress or {}).get(s.sprint_id, NO_SIGNALS), steps=steps,
                              registry=registry, runs=[*engine_states, *earlier], gone_sessions=gone_sessions)
                for s in group]

    return {
        "type": "project",
        "project_id": state.project_id,
        "root": state.root,
        "quiet": state.open_work == 0 and not sessions and not sprints and not waits and not engine_runs,
        "open_work": state.open_work,
        "last_activity": state.last_at,
        "sprints": entries(sprints),
        "finished_sprints": (None if not finished else
                             {"label": FINISHED_LABEL, "count": len(finished), "sprints": entries(finished)}),
        "outside_sprints": _line(sessions, deliveries, now_ms, waits_of),
        "notices": [dict(n) for n in notices],
        "notice_post": notice_post,
        "overlaps": [dict(o) for o in overlaps],
        "waits": [dict(w) for w in waits],
        "engine_runs": [dict(e) for e in engine_runs],
        "questions": questions,
        "tracker_read": None if read is None else {"ok": read.ok, "read_at": read.read_at, "began_at": read.began_at},
        **({} if suite_time is None else {"suite_time": suite_time_wire(suite_time)}),
        **({"movement_failed": True} if movement is not None and movement.failed else {}),
    }


def question_spend(question: project_question.AskedQuestion,
                   spend: Mapping | None) -> spend_module.Tokens | None:
    """The tokens of the question's own session across the spend view's days; None when it is unknown."""
    if question.session_id is None or spend is None:
        return None
    found = None
    for day in spend.get("days", ()):
        wire = (day.get("session") or {}).get(question.session_id)
        if wire is not None:
            tokens = spend_module.Tokens(**wire)
            found = tokens if found is None else found + tokens
    return found


def _deep_text(questions: Sequence[project_question.AskedQuestion], spend: Mapping | None) -> str:
    minutes = project_question.DEEP_TIMEOUT_SECONDS // 60
    figures = []
    for question in sorted(questions, key=lambda q: -q.seq):
        if not question.deep or question.state == project_question.WORKING:
            continue
        tokens = question_spend(question, spend)
        if tokens is not None and question_records.figure(tokens)["tokens"] > 0:
            figures.append(tokens)
        if len(figures) == DEEP_ESTIMATE_COUNT:
            break
    if not figures:
        return ASK_DEEP_NO_ESTIMATE_TEXT.format(minutes=minutes)
    mean_tokens = sum(question_records.figure(t)["tokens"] for t in figures) // len(figures)
    mean_dollars = sum(t.dollars for t in figures) / len(figures)
    return ASK_DEEP_ESTIMATE_TEXT.format(minutes=minutes, tokens=f"{mean_tokens:,}",
                                         dollars=f"{round(mean_dollars, 2):.2f}")


class QuestionProgress(NamedTuple):
    """What a running question has shown (`project_question.Progress`) and whether its session stopped without an answer."""
    progress: project_question.Progress
    stopped: bool = False


def question_member(questions: Sequence[project_question.AskedQuestion],
                    spend: Mapping | None = None, owner_view: bool = True,
                    question_progress: Mapping[str, QuestionProgress] | None = None) -> dict | None:
    """The project's `questions` member: its question threads; on the owner's view only a thread the owner asked can be continued.

    Public because the service draws it again between passes, for the owner's `question_live` member (#2818, ADR-console-143): the one
    place `project_questions` and `question_progress` are read, so an overlay member and the pass's are the same drawing of the same inputs.

    A follow-up and Dig deeper are refused on a thread another person started (`project_question.THREAD_NOT_YOURS`),
    so a colleague's thread on the owner's page has `follow_up` and its `deep_offer` false. A colleague's view holds
    only their own threads (`guest.own_questions`), so there every thread is theirs to continue. A thread carries its last
    question's log `last_seq`, which orders threads of different projects asked within one millisecond. On a
    colleague's view a failed or timed-out question says only its state: the reason the console stored may name an
    account (`project_question.PROFILE_GONE`), which stays the owner's (ADR-console-086, ADR-console-136). The same holds
    for `stopped_text`, which is one plain sentence on both views, and for `question_progress` (ADR-console-142).
    """
    deep_text = _deep_text(questions, spend)
    groups = project_question.threads(questions)
    continuable = lambda group: not owner_view or group[0].by is None  # noqa: E731 -- a one-line predicate over `owner_view`, used twice below
    lasts = {group[-1].question_id for group in groups if continuable(group)}

    def one(question: project_question.AskedQuestion) -> dict:
        # A row stored before the lines were withheld at write time may still hold a credential or an address (#2625); what is
        # drawn withholds again, which changes nothing in a row already withheld, and also drops a secret split over two lines
        # (`shown_text`, as for an answer). The stored text stays as it is, so a thread that holds a credential is still
        # refused a follow-up.
        reason = None if question.reason is None else project_question.shown_text(question.reason)
        state_text = _ASK_STATE_TEXT[question.state]
        if question.state == project_question.WORKING and question.deep:
            state_text = ASK_DEEP_WORKING_TEXT
        if owner_view and question.state in (project_question.TIMED_OUT, project_question.FAILED) and reason:
            state_text = f"{state_text}: {reason}"
        parts = (project_question.answer_parts(project_question.shown_text(question.answer))
                 if question.state == project_question.ANSWERED and question.answer is not None
                 else None)
        held = (question_progress or {}).get(question.question_id)
        doing = shown = stopped_text = None
        if held is not None and question.state == project_question.WORKING and not held.stopped:
            doing = held.progress.doing
        if held is not None and question.state != project_question.ANSWERED:
            kept = project_question.answer_parts(project_question.progress_text(held.progress)).answer
            if kept and (question.state == project_question.WORKING or held.stopped):
                shown = kept
            if held.stopped and question.state != project_question.WORKING and (
                    kept or held.progress.lines or held.progress.partial):
                stopped_text = ASK_STOPPED_MIDWAY_TEXT  # a line still waiting for its neighbour was written too
        offer = (question.question_id in lasts and parts is not None and bool(parts.answer)
                 and not question.deep)
        spent = None if question.state == project_question.WORKING else question_spend(question, spend)
        figure = None if spent is None else question_records.figure(spent)

        def said(template: str, text: str | None) -> str | None:
            return None if text is None else template.format(text=text)

        return {
            "id": question.question_id,
            "question": question.question,
            "asked_at": question.asked_at,
            "state": question.state,
            "state_text": state_text,
            "answered_at": question.answered_at,
            "answer": None if parts is None else parts.answer,
            "read_text": None if parts is None else said(ASK_READ_TEXT, parts.read),
            "ran_text": None if parts is None else said(ASK_RAN_TEXT, parts.ran),
            "unknown_text": None if parts is None else said(ASK_UNKNOWN_TEXT, parts.unknown),
            "back_text": None if parts is None else said(ASK_BACK_TEXT, parts.back),
            "back_choices": None if parts is None else list(parts.choices),
            "production_text": None if parts is None else parts.production,
            "request_key": question.request_key,
            "deep": question.deep,
            "spend_text": (None if figure is None or figure["tokens"] <= 0 else ASK_SPENT_TEXT.format(
                tokens=f"{figure['tokens']:,}", dollars=f"{figure['dollars']:.2f}")),
            "deep_offer": offer,
            "deep_text": deep_text if offer else None,
            "doing_text": doing,
            "shown_answer": shown,
            "stopped_text": stopped_text,
        }

    if not groups:
        return None
    return {"label": QUESTIONS_LABEL, "count": len(groups),
            "threads": [{"id": group[0].thread_id or group[0].question_id,
                         "questions": [one(q) for q in group],
                         "last_seq": group[-1].seq,
                         "follow_up": group[-1].state == project_question.ANSWERED and continuable(group)}
                        for group in groups]}


def _sentence(count: int, adopting: bool = False, working: int = 0) -> str:
    return inbox.done_sentence(working) if count else ADOPTING_SENTENCE if adopting else "No project is registered yet."


def item_headline(item: Mapping) -> tuple[str, int]:
    questions = item.get("questions")
    if questions:
        return questions[0]["question"], len(questions) - 1
    if item.get("reason") == "decision":
        return UNREAD_DECISION, 0
    return item.get("question", ""), 0


def _inbox_entry(record: InboxRecord,
                 health: Mapping[str, ReadState]) -> dict:
    known = health.get(record.item["project_id"])
    stale = known is not None and not known.ok
    read_at = known.read_at if known is not None and known.read_at is not None \
        else record.updated_at
    headline, more = item_headline(record.item)
    return {**{k: v for k, v in record.item.items() if k != "question"},
            "type": "inbox_item", "waiting_since": record.waiting_since,
            "stale": stale, "read_at": read_at, "headline": headline,
            "more_questions": more, "answered_at": record.answered_at,
            **({"answered_by": record.item.get("answered_by")} if record.item["answered"] else {})}


def _held_card_entry(card: held_checks.HeldCard, health: Mapping[str, ReadState], owner_view: bool) -> dict:
    """The one daily card of a project's checks that need a person (#2276). Each member is its record's inbox entry
    with its own routing (`to`, `to_owner_at`); the owner view's Accept all covers the members addressed to the owner,
    a colleague view carries none (`guest.mark_steer` adds the colleague's own)."""
    mine = held_checks.viewer_members(card, None)
    return {"type": "inbox_item", "reason": held_checks.REASON, "kind": held_checks.KIND, "key": card.key,
            "project_id": card.project_id, "day": card.day,
            "headline": (HELD_CHECKS_ONE if len(card.members) == 1
                         else HELD_CHECKS_MANY.format(n=len(card.members))),
            "more_questions": 0, "waiting_since": min(m.record.waiting_since for m in card.members),
            "answered": False, "answers": [], "questions": [], "items": [],
            "accept_all": ({"members": held_checks.membership(held_checks.pairs(mine)), "count": len(mine)}
                           if owner_view and mine else None),
            "checks": [{**_inbox_entry(m.record, health), "to": m.to, "to_owner_at": m.to_owner_at}
                       for m in card.members]}


def _with_colleague_text(card: held_checks.HeldCard) -> str:
    who = " and ".join(dict.fromkeys(m.to for m in card.members if m.to is not None))
    dates = [m.to_owner_at for m in card.members if m.to_owner_at is not None]
    # A member with no ready time never moves to the owner (`held_checks`): with no date among them, none is named.
    return WITH_COLLEAGUE_TEXT.format(who=who, date=min(dates)[:10]) if dates else WITH_COLLEAGUE_UNDATED.format(who=who)


def _picture_entries(pictures: Iterable[QuestionPicture]) -> list[dict]:
    return [{"id": p.picture, "line": cut(p.line, MAX_PICTURE_LINE_CHARS), "pair": p.pair}
            for p in pictures]


def _brief_entry(sprint: SprintState) -> dict:
    brief = sprint.brief
    return {"type": "inbox_item", "reason": "brief", "key": f"brief/{sprint.sprint_id}",
            "project_id": sprint.project_id, "sprint_id": sprint.sprint_id,
            "title": sprint_title(sprint), "version": brief.version, "brief": brief.parts,
            "pictures": _picture_entries(brief.pictures),
            "answered": False, "waiting_since": brief.sent_at,
            "started_by": sprint.started_by, **card_parts.brief_parts(sprint)}


def _question_entry(sprint: SprintState, question: Question, approved: card_entries.Approved | None = None) -> dict:
    matched = card_entries.matched_unchanged(sprint.project_id, question, approved or {})
    ask = cut(question.question, MAX_ASK_CHARS)
    answered = question.answer is not None
    entry = {"type": "inbox_item", "reason": "question",
            "key": f"question/{sprint.sprint_id}/{question.round_id}/{question.index}",
            "project_id": sprint.project_id, "sprint_id": sprint.sprint_id,
            "title": sprint_title(sprint),
            "round": question.round_id, "index": question.index, "blocker": question.blocker,
            "blocks": question.blocks, "headline": ask,
            "context": card_entries.context_text(question, MAX_CONTEXT_CHARS, matched),
            "more_questions": 0,
            "questions": [{"question": ask,
                           "options": [cut(o, MAX_OPTION_CHARS) for o in question.options],
                           "chosen": (cut(question.chosen, MAX_OPTION_CHARS)
                                      if question.chosen is not None else None),
                           "recommended": cut(question.recommended,
                                                              MAX_OPTION_CHARS),
                           "recommended_index": question.options.index(question.recommended),
                           "needs_words_index": [i for i, option in enumerate(question.options)
                                                 if option in question.needs_words
                                                 and not (question.look is not None
                                                          and option == question.look.changes)]}],
            "pictures": _picture_entries(card_entries.shown_pictures(question, matched)),
            "look": card_entries.look_entry(question),
            "items": [], "answers": [], "answered": answered,
            "waiting_since": question.first_asked or question.at,
            "started_by": sprint.started_by, **card_parts.question_parts(question, sprint_title(sprint))}
    if answered:
        entry["answered_by"] = question.answered_by
    if question.owner_only:
        entry["owner_only"] = True
    if question.need is not None and question.need.get("credential") is True:
        entry["credential"] = True
    if question.action is not None:
        entry["action"] = card_entries.action_entry(question)
    if question.activate is not None:
        entry["activate"] = question.activate
    if (question.consequential or question.look is not None or question.action is not None
            or is_look(picture.pair for picture in question.pictures)):
        entry["consequential"] = True
        # A page from before the mark preselects `recommended_index`, or `recommended` by text:
        # the badge travels only in `badge_index`, so such a page picks nothing (#1265).
        shown = entry["questions"][0]
        shown["badge_index"] = shown["recommended_index"]
        shown["recommended"] = shown["recommended_index"] = None
    return entry


def _stall_entry(sprint: SprintState) -> dict:
    title = sprint_title(sprint)
    return {"type": "inbox_item", "reason": "manager", "key": f"manager/{sprint.sprint_id}",
            "project_id": sprint.project_id, "sprint_id": sprint.sprint_id,
            "title": title, "headline": f"managers keep failing on {title}",
            "last_reason": sprint.stalled,
            "answered": False, "waiting_since": sprint.stalled_at}


def _failed_start_entry(sprint: SprintState) -> dict:
    title = sprint_title(sprint)
    return {"type": "inbox_item", "reason": "failed_start", "key": f"failed-start/{sprint.sprint_id}",
            "project_id": sprint.project_id, "sprint_id": sprint.sprint_id,
            "title": title, "headline": FAILED_START_HEADLINE.format(title=title.rstrip(SENTENCE_STOPS)),
            "last_reason": plain_reason(sprint.manager.reason),
            "answered": False, "waiting_since": sprint.manager.at}


def _progress_entry(sprint: SprintState) -> dict:
    report = sprint.report
    title = sprint_title(sprint)
    return {"type": "inbox_item", "reason": "progress", "key": f"progress/{sprint.sprint_id}",
            "project_id": sprint.project_id, "sprint_id": sprint.sprint_id,
            "title": title, "headline": NO_PROGRESS_TEXT.format(title=title),
            "last_status": None if report is None else report.status,
            "answered": False, "waiting_since": sprint.no_progress_at}


def _account_out_entry(sprint: SprintState, action: str, until: str | None, owner: str | None, profile: str | None) -> dict:
    title = sprint_title(sprint)
    return {"type": "inbox_item", "reason": "account_out", "key": f"account-out/{sprint.sprint_id}",
            "project_id": sprint.project_id, "sprint_id": sprint.sprint_id, "title": title,
            "headline": ACCOUNT_OUT_HEADLINE.format(title=title.rstrip(SENTENCE_STOPS)),
            "action": action, "profile": profile, "until": until,
            **card_parts.account_out_parts(title, action, profile, owner, until),
            "answered": False, "waiting_since": sprint.manager.at}


def _no_room_entry(sprint: SprintState, until: str | None, profile: str | None) -> dict:
    title = sprint_title(sprint)
    return {"type": "inbox_item", "reason": "account_out", "key": f"account-out/{sprint.sprint_id}",
            "project_id": sprint.project_id, "sprint_id": sprint.sprint_id, "title": title,
            "headline": card_entries.no_room_headline(title.rstrip(SENTENCE_STOPS), until),
            "action": card_entries.NO_ROOM_ACTION, "profile": profile, "until": until,
            **card_entries.no_room_parts(title, until),
            "answered": False, "waiting_since": sprint.manager.at}


def _account_out_cards(drafted: Mapping[str, Sequence[SprintState]], capacity: Mapping, moves: Mapping[str, MoveNote],
                       room: Collection[str], now_ms: int | None, no_room: Collection[str] = (),
                       in_sprint: Mapping[str, Sequence[SessionState]] = EMPTY,
                       working: Collection[str] = ()) -> list[dict]:
    """The account-out cards (issue 2400): one for each shown sprint in `room` whose manager waits on its account's reset
    and for which a step holds, by `(waiting_since, sprint_id)`, and one `wait` card (#2445) for each shown sprint in
    `no_room`, whose manager is stopped with no account to move it to. A card names the account the manager runs under
    (`manager.live_profile` over the sprint's `in_sprint` sessions, issue 2539), the record's when none is listed. A sprint
    whose listed manager is working (`manager.listed_working` over `in_sprint`, or in `working`) never gets the `move` action."""
    owners = {e["profile"]: e.get("owner") for e in capacity["profiles"]}
    cards = []
    for group in drafted.values():
        for sprint in group:
            listed = in_sprint.get(sprint.sprint_id, ())
            quota = started_quota(sprint, capacity, listed)
            profile = live_profile(sprint, listed)
            if sprint.sprint_id in no_room and sprint.manager is not None:
                cards.append(_no_room_entry(sprint, quota.until if quota is not None else sprint.manager.until, profile))
                continue
            if sprint.sprint_id not in room or sprint.manager is None or not waits_on_reset(sprint, quota, now_ms):
                continue
            owner = owners.get(profile)
            note = moves.get(sprint.sprint_id)
            moves_it = (note is not None and note.offer and sprint.sprint_id not in working
                        and not listed_working(listed))
            action = "move" if moves_it else "signout" if owner is not None else None
            if action is not None:
                cards.append(_account_out_entry(sprint, action, quota.until if quota is not None else sprint.manager.until,
                                                owner, profile))
    return sorted(cards, key=lambda c: (c["waiting_since"], c["sprint_id"]))


def _unwakeable_entry(sprint: SprintState, since: str) -> dict:
    title = sprint_title(sprint)
    return {"type": "inbox_item", "reason": "unwakeable", "key": f"unwakeable/{sprint.sprint_id}",
            "project_id": sprint.project_id, "sprint_id": sprint.sprint_id,
            "title": title, "headline": UNWAKEABLE_TEXT.format(title=title),
            "what": UNWAKEABLE_WHAT, "why_you": UNWAKEABLE_WHY_YOU, "steps": UNWAKEABLE_STEPS,
            "after": UNWAKEABLE_AFTER, "answered": False, "waiting_since": since}


def _waiting_on_colleague(card: dict) -> dict:
    """`card`, addressed to a colleague, as the owner reads it: `waits_on` in place of its why-you line (#2402).

    A manager that cannot be woken has no `why` card part but a `why_you` one, dropped, and its `what` says "the message",
    not "your message": the message was the colleague's, not the reader's."""
    shown = {**card, "waits_on": WAITS_ON_TEXT.format(login=card["to"])}
    if "card_parts" in card:
        shown["card_parts"] = [p for p in card["card_parts"] if p["part"] != "why"]
    if card["reason"] == "unwakeable":
        del shown["why_you"]
        shown["what"] = UNWAKEABLE_WHAT_THEIRS
    return shown


def _signin_entry(entry: Mapping, runs: Mapping[str, Mapping]) -> dict:
    profile = entry["profile"]
    signin = entry["signin"]
    headline = SIGNIN_HEADLINE if signin.get("ever_signed_in") is True else SIGNIN_FIRST_HEADLINE
    return {"type": "inbox_item", "reason": "signin", "key": f"signin/{profile}",
            "project_id": None, "profile": profile,
            "headline": headline.format(profile=profile),
            "action": "signin", "run": runs.get(profile) or None, "signin": signin,
            "answered": False, "waiting_since": signin["since"]}


def _register_entries(registration: Mapping | None) -> list[dict]:
    if not isinstance(registration, Mapping) or registration.get("status") != "done":
        return []
    questions = registration.get("questions")
    if not isinstance(questions, list) or not questions:
        return []
    name, plan_id = registration.get("name"), registration.get("plan_id")
    refused = registration.get("refused")
    return [{"type": "inbox_item", "reason": "register", "key": f"register/{plan_id}/{index}",
             "project_id": None, "root": registration.get("root"), "name": name,
             "title": REGISTER_TITLE.format(name=name), "plan_id": plan_id, "id": q["id"],
             "subject": q["subject"], "headline": q["ask"], "why": q["why"],
             "refusal": (registration.get("refusal")
                         if refused == {"id": q["id"], "subject": q["subject"]} else None),
             "more_questions": 0, "text": q.get("text") is True,
             "placeholder": (contract_draft.placeholder(q["subject"])
                             if q["id"] == contract_draft.QUESTION_ID and q.get("text") is True
                             else None),
             "questions": [] if not q["options"] else [{
                 "question": q["ask"], "options": [o["label"] for o in q["options"]],
                 "chosen": None, "recommended": None, "recommended_index": None}],
             "values": [o["value"] for o in q["options"]],
             "items": [], "answers": [], "answered": False,
             "waiting_since": registration.get("at")}
            for index, q in enumerate(questions)]


def _shown_registration(registration: Mapping | None, states: list[ProjectState],
                        cards: Iterable[Mapping]) -> dict | None:
    if registration is None:
        return None
    root = registration.get("root")
    if registration.get("status") == "done" and any(s.root == root for s in states):
        return None
    if any(c.get("reason") in ASKING_REASONS and c.get("root") == root for c in cards):
        return {**registration, "line": NEEDS_LINE.format(name=registration["name"]),
                "lines": [], "note": None, "adoption": None, "draft": None,
                "draft_more": None}
    return dict(registration)


def named_sentence(one: str, many: str, titles: Iterable[str]) -> str:
    """`one` with the title (trimmed of its stop, kept whole when only stops) when `titles` holds one sprint's, else `many` with how many."""
    found = list(titles)
    if len(found) == 1:
        return one.format(title=found[0].rstrip(SENTENCE_STOPS) or found[0])
    return many.format(n=len(found))


def _home(inbox_open: Iterable[Mapping], entries: list, console_faults: Iterable[Mapping], accounts: Mapping[str, str | None],
          settled: bool = True, recent: Mapping[str, list] | None = None, now_ms: int | None = None,
          talked: Mapping[str, list] | None = None, gaps: Mapping[str, Mapping] | None = None, reader: str | None = None) -> dict:
    """The `home` of the owner (`reader` None) or of a guest (`reader` his login, issue 2894, ADR-console-152), built by the same code from the inputs the view is given: the one set of decisions derived once (`home.decision_order`), and the projects' states, which count
    each project's sprints and read nothing of that set (issues 2801 and 2837, ADR-console-144). `settled` is published as `home.settled`,
    and `recent` (`outcomes.recent`, issue 2844) as `home.outcomes`. `now_ms` reaches `home.sprint_state`, which reads a pause until a later time as paused (ADR-console-149)."""
    return {"projects": home.projects(entries, console_faults, accounts, settled, now_ms, reader),
            "decisions": home.decision_order(inbox_open, entries, now_ms, reader),
            "settled": settled, "outcomes": recent or {}, "conversations": talked or {},
            "production_gaps": {project: {"reason": gap["reason"], "since": gap["since"]}
                                for project, gap in sorted((gaps or {}).items())}}


def _console_fault_entries(faults: Iterable[Mapping], sprints: Mapping[str, SprintState]) -> list[dict]:
    """The `console_faults` member: one `{"kind", "text"}` per fault, listing faults first (by account, root), then copy faults (by sprint id); a listing fault whose text is already shown is not shown again."""
    faults = list(faults)
    listing = sorted((f for f in faults if f["kind"] == "listing_unreadable"),
                     key=lambda f: (f["account"], f["root"]))
    copies = sorted((f for f in faults if f["kind"] == "copy_standing"), key=lambda f: f["sprint_id"])
    entries = []
    for fault in listing:
        text = CONSOLE_FAULT_LISTING_TEXT.format(account=fault["account"])
        if not any(entry["text"] == text for entry in entries):  # one account on two roots, or two colleagues, reads once
            entries.append({"kind": "listing_unreadable", "text": text})
    for fault in copies:
        sprint = sprints.get(fault["sprint_id"])
        title = goal_title(sprint.goal).rstrip(SENTENCE_STOPS) if sprint is not None else "a sprint"
        entries.append({"kind": "copy_standing", "sprint_id": fault["sprint_id"],
                        "text": CONSOLE_FAULT_COPY_TEXT.format(title=title)})
    return entries


def _headline(open_count: int, stale: bool, all_out: bool, registered: int, deaf: int = 0, optional: int = 0) -> str:
    if open_count == 1:
        return "1 card needs you"
    if open_count > 1:
        return f"{open_count} cards need you"
    if all_out:
        return ALL_OUT_HEADLINE
    if stale:
        return STALE_HEADLINE
    if deaf:
        return DEAF_HEADLINE if deaf == 1 else DEAF_HEADLINE_MANY.format(n=deaf)
    if optional:
        return OPTIONAL_HEADLINE.format(n=optional, steps="step" if optional == 1 else "steps")
    return inbox.DONE_HEADLINE if registered else HEADLINE


def derive_view(
    states: Iterable[ProjectState],
    records: Mapping[tuple[str, str], InboxRecord] | None = None,
    health: Mapping[str, ReadState] | None = None,
    sessions: Iterable[SessionState] = (),
    capacity: Mapping | None = None,
    digest: Mapping | None = None,
    deliveries: Mapping[tuple[str, str], DeliveryState] | None = None,
    now_ms: int | None = None,
    sprints: Mapping[str, SprintState] | None = None,
    managers: bool = True, pending: Mapping[str, PendingStop] | None = None,
    signin_runs: Mapping[str, Mapping] | None = None, accounts_added: Iterable[str] = (),
    pin: Mapping | None = None, pin_launches: Iterable[str] = (),
    registration: Mapping | None = None,
    adoption_items: Iterable[Mapping] = (), release_items: Iterable[Mapping] = (),
    prompt_items: Iterable[Mapping] = (), retry_items: Iterable[Mapping] = (),
    apply_items: Iterable[Mapping] = (), confirm_items: Iterable[Mapping] = (),
    trust_items: Iterable[Mapping] = (), failure_items: Iterable[Mapping] = (),
    nudges: bool = True, looked: str | None = None,
    movement: Mapping[str, ProjectMovement] | None = None,
    activation: Activation | None = None, activation_run: LastRun | None = None,
    owner_notices: Mapping[str, tuple[Notice, ...]] | None = None,
    spend: Mapping | None = None, spend_state: str | None = None,
    project_questions: Mapping[str, Sequence[project_question.AskedQuestion]] | None = None,
    question_progress: Mapping[str, QuestionProgress] | None = None,
    production_gaps: Mapping[str, Mapping] | None = None,
    sharing: Mapping | None = None, moves: Mapping[str, MoveNote] | None = None,
    engine_runs: Iterable[engine_runs_module.RunState] | None = None, engine_lines: bool = True,
    issue_titles: Mapping[str, Mapping[int, str]] | None = None, issue_repos: Mapping[str, str] | None = None,
    closed_issues: Mapping[str, Collection[int]] | None = None,
    suite_time: Mapping[str, SuiteTime] | None = None,
    prompted_sprints: Iterable[str] = (), host_alerts: Mapping | None = None, host: str | None = None,
    engine_events: Mapping[str, Sequence[Mapping]] | None = None,
    engine_roots: Mapping[str, Sequence[Mapping]] | None = None,
    engine_earlier: Iterable[engine_runs_module.RunState] = (), gone_sessions: Collection[str] = (),
    past_records: Mapping[tuple[str, str, str], InboxRecord] | None = None,
    owner_view: bool = True, room: Collection[str] = (), unmoved: Collection[str] = (), gone_sprints: Collection[str] = (), no_room: Collection[str] = (), activity: ActivityFold = NO_ACTIVITY,
    console_faults: Iterable[Mapping] = (), steps: Mapping[str, OpenStep] | None = None, settled: bool = True,
    viewer: str | None = None,
) -> dict:
    lap = cpu_parts.laps("draw")  # charges each section below to the hourly line's drawing parts; a no-op with no meter (#2723)
    states = list(states)
    sessions = list(sessions)
    # A stale-check prompt addresses nobody (`inbox.addresses_nobody`): a restored or past one reaches no reader below.
    # A record the console closed because this host runs the merge it asks to switch on (`activated_at`) is left out too.
    records = {k: r for k, r in (records or {}).items()
               if not inbox.addresses_nobody(r.item) and r.activated_at is None}
    past_records = {k: r for k, r in (past_records or {}).items()
                    if not inbox.addresses_nobody(r.item) and r.activated_at is None}
    signin_runs = {profile: dict(run) for profile, run in (signin_runs or {}).items()}
    capacity = EMPTY if capacity is None else capacity
    running = Counter(s.profile for s in sessions if s.state != ENDED)
    profile_sessions = {e["profile"]: running[e["profile"]] for e in capacity["profiles"]}
    registered = {s.project_id for s in states}
    health = health or {}
    shown = [r for r in (records or {}).values() if r.item.get("project_id") in registered]
    ready_items, coming = inbox.split_not_ready(sorted(
        (r for r in shown if not r.item["answered"]),
        key=lambda r: (-r.item["held_work"], r.waiting_since, r.item["key"], r.item["project_id"])))
    open_items = [r for r in ready_items if not is_waiting(r.item)]
    # The checks that need a person are one card per project (`held_checks`, #2276). Three inputs stay apart:
    # `placed` (the single items of `inbox`), `open_items` (whole: every project's records reach its sprints) and
    # `held_away` (the checks a colleague holds, which the owner's view of a sprint leaves out).
    def check_sprint(project: str, issue: object) -> SprintState | None:
        return tracker_sprint((sprints or {}).values(), project, issue)

    check_cards = held_checks.daily_cards(open_items, check_sprint, now_ms)
    carded = {id(m.record) for card in check_cards for m in card.members}
    placed = [r for r in open_items if id(r) not in carded]
    held_away = frozenset((m.record.item["project_id"], m.record.item["key"])
                          for card in check_cards for m in card.members if m.to is not None and owner_view)
    # The owner's own members of those cards: their sprints read again for Home (`home_away`, issue 2855), on the owner's view only.
    # A failed check is no decision on Home either (`home.owner_decision`, issue 2892): the owner's own open records it rejects join them.
    home_away = frozenset((m.record.item["project_id"], m.record.item["key"])
                          for card in check_cards for m in card.members if m.to is None and owner_view) | frozenset(
        (r.item["project_id"], r.item["key"]) for r in placed
        if owner_view and r.item.get("to") is None and not home.owner_decision(r.item))
    card_entries_open, card_entries_coming = [], []
    for card in check_cards:
        built = _held_card_entry(card, health, owner_view)
        if not owner_view or any(m.to is None for m in card.members):
            card_entries_open.append(built)
        else:
            card_entries_coming.append({**built, "not_ready": {
                "text": _with_colleague_text(card), "issues": [], "elsewhere": []}})
    lap("held_checks")
    waiting_items = [r for r in shown if is_waiting(r.item)]
    answered = sorted((r for r in shown if r.item["answered"]),
                      key=lambda r: (r.waiting_since, r.item["key"], r.item["project_id"]))
    stale_projects = sorted(p for p in registered if p in health and not health[p].ok)
    engine_states = list(engine_runs or ())
    drafted: dict[str, list[SprintState]] = {}
    finished: dict[str, list[SprintState]] = {}
    for sprint in sorted((sprints or {}).values(), key=lambda s: (-s.stated_seq, s.sprint_id)):
        if sprint.project_id in registered:
            kept = finished if _finished(sprint, now_ms) else drafted
            kept.setdefault(sprint.project_id, []).append(sprint)

    briefs = sorted((s for group in drafted.values() for s in group if brief_pending(s)),
                    key=lambda s: (s.brief.sent_at, s.sprint_id))
    asked = sorted(((s, q) for group in drafted.values() for s in group
                    for q in (*open_questions(s), *pending_looks(s))),
                   key=lambda pair: (pair[1].first_asked or pair[1].at, pair[0].sprint_id,
                                     pair[1].round_id, pair[1].index))
    stalls = sorted((s for group in drafted.values() for s in group if s.stalled is not None),
                    key=lambda s: (s.stalled_at, s.sprint_id))
    progress = {s.sprint_id: sprint_progress(s, activity, deliveries or {}, engine_states, engine_events or {}, now_ms)
                for group in drafted.values() for s in group if s.no_progress_at is not None}
    lap("progress")
    unwakeable = sorted(((since, s) for group in drafted.values() for s in group
                         if (since := unwakeable_since(s)) is not None),
                        key=lambda pair: (pair[0], pair[1].sprint_id))
    signins = sorted((e for e in capacity["profiles"] if isinstance(e.get("signin"), Mapping)
                      and e["signin"].get("ask") and not e.get("owner")), key=lambda e: e["profile"])
    adoptions = [dict(item) for item in adoption_items]
    releases = [dict(item) for item in release_items]
    prompts: list[dict] = []
    answered_prompts: list[dict] = []
    for item in prompt_items:
        (answered_prompts if item.get("answered") else prompts).append(dict(item))
    prompted = {item["sprint_id"] for item in prompts}
    retries = [dict(item) for item in retry_items]
    applies = [dict(item) for item in apply_items]
    confirms = [dict(item) for item in confirm_items]
    trusts = [dict(item) for item in trust_items]
    failures = [dict(item) for item in failure_items]
    registering = _register_entries(registration)
    shown_registration = _shown_registration(registration, states,
                                             (*retries, *applies, *confirms, *failures))
    adopting = (shown_registration is not None
                and (shown_registration.get("status") == "running"
                     or shown_registration.get("adoption") is not None))
    by_id = {state.project_id: state for state in states}
    owned: dict[str, list[SessionState]] = {}
    unmanaged: dict[str, list[SessionState]] = {}
    for session in sessions:
        if session.state == ENDED or session.repo is None:
            continue
        project_id = project_for(session.repo, by_id)
        if project_id is None:
            unmanaged.setdefault(session.repo, []).append(session)
        else:
            owned.setdefault(project_id, []).append(session)

    in_sprint: dict[str, list[SessionState]] = {}
    working_managers: set[str] = set()
    for project_id in sorted({*drafted, *finished}):
        live_of_project = owned.get(project_id, ())
        for sprint in drafted.get(project_id, []) + finished.get(project_id, []):
            name = session_name(project_id, sprint.sprint_id)
            if any(s.state == WORKING and (s.name == name or s.session_id == sprint.manager_session)
                   for s in live_of_project):
                working_managers.add(sprint.sprint_id)
            mine = [s for s in owned.get(project_id, ()) if s.name == name]
            if mine:
                in_sprint[sprint.sprint_id] = mine
                owned[project_id] = [s for s in owned[project_id] if s.name != name]

    unprogressed = sorted((s for group in drafted.values() for s in group
                           if no_progress_shown(s, *progress.get(s.sprint_id, NO_SIGNALS))
                           and not waits_on_reset(s, started_quota(s, capacity, in_sprint.get(s.sprint_id, ())), now_ms)),
                          key=lambda s: (s.no_progress_at, s.sprint_id))
    account_outs = _account_out_cards(drafted, capacity, moves or {}, room, now_ms, no_room, in_sprint, working_managers)

    associated: dict[str, list[str]] = {}
    live = {s.session_id: s.state for s in sessions}
    for project_id in drafted:
        found = sprint_sessions_of(project_id, drafted[project_id], sessions, deliveries or {}, by_id)
        for session_id, sprint_ids in found.items():
            for sprint_id in sprint_ids:
                associated.setdefault(sprint_id, []).append(live[session_id])
    permission_held = set(prompted_sprints)

    starts = sorted((s for group in drafted.values() for s in group
                     if failed_start(s, bool(in_sprint.get(s.sprint_id)), managers)),
                    key=lambda s: (s.manager.at, s.sprint_id))
    runs: dict[str, list[DeliveryState]] = {}
    for delivery in (deliveries or {}).values():
        runs.setdefault(delivery.session_id, []).append(delivery)
    titles = {s.sprint_id: sprint_title(s) for s in (sprints or {}).values()}
    notices = {pid: card_entries.notice_entries(drafted.get(pid, []) + finished.get(pid, []), titles,
                                    open_owner_notices(owner_notices or {}, pid))
               for pid in registered}
    overlaps = {pid: card_entries.overlap_entries(drafted.get(pid, []) + finished.get(pid, []), titles, pid)
                for pid in registered}
    notice_post = {pid: any(takes_notices(s) for s in drafted.get(pid, ())) for pid in registered}
    asks = {pid: question_member(
        (project_questions or {}).get(pid, ()), spend, owner_view, question_progress) for pid in registered}
    console_asks = question_member(
        (project_questions or {}).get(project_question.ALL_PROJECTS, ()), spend, owner_view, question_progress)

    sprint_waits: dict[str, list[dict]] = {}
    project_waits: dict[str, list[dict]] = {}
    for record in sorted(waiting_items, key=lambda r: r.item["key"]):
        owner = next((s for s in drafted.get(record.item["project_id"], ())
                      if ended_at(s) is None and record.item.get("issue") in sprint_issue_numbers(s)), None)
        into = (project_waits.setdefault(record.item["project_id"], []) if owner is None
                else sprint_waits.setdefault(owner.sprint_id, []))
        into.append(_wait_entry(record))

    def is_active(state: ProjectState) -> bool:
        return (state.open_work > 0 or bool(owned.get(state.project_id))
                or state.project_id in drafted or bool(project_waits.get(state.project_id))
                or bool(lines.get(state.project_id)))

    gone = [r for r in (past_records or {}).values() if r.item.get("project_id") in registered]
    # An open card the tracker blocks is not the owner's yet (`coming_up`), so it draws no owner time in a lane.
    # Nor does a check a colleague holds (`held_away`) draw the owner's time.
    # A check that came to the owner at its handoff is the owner's from then: its earlier days were a colleague's,
    # open or answered (`owner_time`); one a colleague answered before the handoff drew none.
    handed_over = {id(m.record): at for card in check_cards for m in card.members if m.to is None and owner_view
                   if (at := held_checks.handoff_ms(m.record, check_sprint)) is not None}

    def owner_time(record: InboxRecord) -> InboxRecord | None:
        """`record` as far as it drew owner time: from the handoff on, or None when a colleague answered it first."""
        at = handed_over.get(id(record))
        if at is None and owner_view and record.answered_at is not None and held_checks.person_check(record.item):
            at = held_checks.handoff_ms(record, check_sprint)
        if at is None:
            return record
        try:
            since = _millis(record.waiting_since)
            answered = None if record.answered_at is None else _millis(record.answered_at)
        except ValueError:
            return record
        if answered is not None and answered <= at:
            return None
        return record if since >= at else replace(record, waiting_since=_utc(at))

    owned_records = [r for r in (owner_time(r) for r in shown
                                 if (r.item["answered"] or not inbox.is_not_ready(r.item))
                                 and (r.item["project_id"], r.item["key"]) not in held_away) if r is not None]
    owned_gone = [r for r in (owner_time(r) for r in gone) if r is not None]
    closed_runs = {run.run for run in (*engine_states, *engine_earlier)
                   if engine_runs_module.reading(run) == "stopped" and run.issue in (closed_issues or {}).get(run.project, ())}
    open_by_project: dict[str, list[InboxRecord]] = {}
    for record in open_items:
        open_by_project.setdefault(record.item["project_id"], []).append(record)
    # Each sprint card is addressed to the colleague who started its sprint for three days from when it began to wait
    # (`held_checks.card_address`, #2402); on the owner's view such a card is open, uncounted and last (`waits_on`).
    def address(card: dict) -> dict:
        sprint = (sprints or {}).get(card["sprint_id"])
        to, to_owner_at = held_checks.card_address(
            None if sprint is None else sprint.started_by, card["waiting_since"], now_ms)
        return {**card, "to": to, "to_owner_at": to_owner_at}

    def theirs(card: dict) -> bool:
        return owner_view and card["to"] is not None

    brief_cards = [address(_brief_entry(s)) for s in briefs]
    stall_cards = [address(_stall_entry(s)) for s in stalls]
    start_cards = [address(_failed_start_entry(s)) for s in starts]
    progress_cards = [address(_progress_entry(s)) for s in unprogressed]
    unwakeable_cards = [address(_unwakeable_entry(s, since)) for since, s in unwakeable]
    prompt_cards = [address(card) for card in prompts]
    approved = card_entries.approved_pictures((sprints or {}).values())
    question_cards = [address(_question_entry(s, q, approved)) for s, q in asked]
    lap("cards")
    # A run stopped for the owner's look reads "needs you" only while a card for its issue is open for the viewer: a
    # tracker card, a check on the daily card, or a look question (`engine_runs.who`).
    carded: dict[str, set[int]] = {}
    for record in placed:
        carded.setdefault(record.item["project_id"], set()).add(record.item.get("issue"))
    for card in check_cards:
        for member in card.members:
            if member.to is None:
                carded.setdefault(card.project_id, set()).add(member.record.item.get("issue"))
    for card in question_cards:
        if card["look"] is not None and not theirs(card):
            carded.setdefault(card["project_id"], set()).add(card["look"]["issue"])
    lines = engine_runs_module.project_lines(engine_states, now_ms, spend, carded) if engine_lines else {}
    for project_id, closed in (closed_issues or {}).items():
        kept = [e for e in lines.get(project_id, ()) if not (e["reading"] == "stopped" and e["issue"] in closed)]
        if kept:
            lines[project_id] = kept
        else:
            lines.pop(project_id, None)
    lap("engine_lines")
    active = _order(s for s in states if is_active(s))
    quiet = _order(s for s in states if not is_active(s))
    # A sprint whose every card is addressed to its starter reads "waits on <login>" (`turns.sprint_turn`, #2402); the
    # held sprint is quiet, nobody's turn, so it is no part of the row.
    addressees: dict[str, set[str | None]] = {}
    for card in (*brief_cards, *stall_cards, *start_cards, *progress_cards, *unwakeable_cards, *prompt_cards,
                 *question_cards):
        addressees.setdefault(card["sprint_id"], set()).add(card["to"])
    colleague_of = {sprint_id: next(iter(found)) for sprint_id, found in addressees.items()
                    if len(found) == 1 and None not in found}
    entries = [_project_entry(s, owned.get(s.project_id, ()), runs, now_ms, drafted.get(s.project_id, ()), managers, in_sprint,
                              open_by_project.get(s.project_id, ()), finished.get(s.project_id, ()), capacity, nudges, looked,
                              (movement or {}).get(s.project_id), notices=notices[s.project_id],
                              notice_post=notice_post[s.project_id], overlaps=overlaps[s.project_id],
                              sprint_waits=sprint_waits, waits=project_waits.get(s.project_id, ()),
                              read=health.get(s.project_id), questions=asks[s.project_id], prompted=prompted,
                              engine_runs=lines.get(s.project_id, ()), engine_states=engine_states, moves=moves, room=room, unmoved=unmoved, gone=gone_sprints, no_room=no_room,
                              closed_issues=(closed_issues or {}).get(s.project_id, ()),
                              titles=(issue_titles or {}).get(s.project_id, EMPTY),
                              repo=(issue_repos or {}).get(s.project_id),
                              associated=associated, permission_held=permission_held,
                              suite_time=(suite_time or {}).get(s.project_id),
                              held_away=held_away, home_away=home_away, working_managers=working_managers, colleague_of=colleague_of,
                              progress=progress, steps=steps, registry=sessions, earlier=list(engine_earlier),
                              gone_sessions=gone_sessions)
               for s in active]
    quiet_entries = [_project_entry(s, (), runs, now_ms, (), managers, in_sprint,
                                    finished=finished.get(s.project_id, ()), capacity=capacity,
                                    nudges=nudges, looked=looked, notices=notices[s.project_id],
                                    notice_post=notice_post[s.project_id], overlaps=overlaps[s.project_id],
                                    read=health.get(s.project_id), questions=asks[s.project_id], prompted=prompted,
                                    titles=(issue_titles or {}).get(s.project_id, EMPTY),
                                    repo=(issue_repos or {}).get(s.project_id),
                                    suite_time=(suite_time or {}).get(s.project_id),
                                    working_managers=working_managers, colleague_of=colleague_of)
                     for s in quiet]
    lap("entries")
    held = [address(card) for card in card_entries.held_cards(entries, SENTENCE_STOPS)]
    sprint_cards = (*brief_cards, *stall_cards, *start_cards, *progress_cards, *unwakeable_cards, *held, *prompt_cards, *question_cards)
    colleague_cards = [_waiting_on_colleague(card) for card in sprint_cards if theirs(card)]
    # The time each sprint's starter was waited on is the whole record of its checks and every open card, whoever they now
    # wait on, so it is built here, after the held cards (which need the entries), and each running sprint's lane is set last.
    # A held sprint's card is no one's turn (it is no part of `addressees`), so its quiet span is not the starter's wait.
    waited = colleague_waits((s for group in (*drafted.values(), *finished.values()) for s in group),
                             (*brief_cards, *stall_cards, *start_cards, *progress_cards, *unwakeable_cards, *prompt_cards,
                              *question_cards), [*shown, *gone], check_sprint)
    sprint_lanes, time_entry = lanes((s for group in drafted.values() for s in group), [*owned_records, *owned_gone],
                                     engine_states, engine_events or {}, now_ms, engine_roots or {}, closed_runs, activity, waited)
    lap("lanes")
    host_spans = host_time((s for group in (*drafted.values(), *finished.values()) for s in group),
                           [*owned_records, *owned_gone], [*engine_states, *engine_earlier], engine_events or {}, now_ms, registered,
                           engine_roots or {}, closed_runs, activity, waited)
    lap("host_time")
    for project in entries:
        for sprint in project["sprints"]:
            sprint["lane"] = sprint_lanes.get(sprint["sprint_id"])
    (brief_cards, stall_cards, start_cards, progress_cards, unwakeable_cards, held, prompt_cards,
     question_cards) = (
        [card for card in group if not theirs(card)]
        for group in (brief_cards, stall_cards, start_cards, progress_cards, unwakeable_cards, held, prompt_cards,
                      question_cards))
    # A sprint with a card counted on the owner's desk is not left alone, nor is one whose cards are all a colleague's
    # (`turn_to`, set only for a manager that can hear); a deaf manager under a colleague's card still is.
    counted = {card["sprint_id"] for group in (brief_cards, stall_cards, start_cards, progress_cards, unwakeable_cards, prompt_cards,
                         question_cards)
               for card in group}
    deaf = {sprint["sprint_id"]: sprint["title"] for project in (*entries, *quiet_entries) for sprint in project["sprints"]
            if sprint["ball"] == BALL_OWNER and not sprint["waiting"] and sprint["turn_to"] is None
            and sprint["sprint_id"] not in counted}
    open_count = (len(brief_cards) + len(stall_cards) + len(start_cards) + len(progress_cards) + len(unwakeable_cards) + len(signins)
                  + len(adoptions) + len(releases) + len(prompt_cards) + len(question_cards) + len(retries)
                  + len(registering) + len(applies) + len(confirms)
                  + len(failures) + len(trusts) + len(placed) + len(card_entries_open) + len(held))
    all_out = bool(capacity["all_out"])
    console_faults = list(console_faults)
    headline = _headline(open_count, bool(stale_projects), all_out, len(states), len(deaf), len(account_outs))
    next_expected = inbox.next_expected(entries + quiet_entries, headline)
    if console_faults and headline in (inbox.DONE_HEADLINE, HEADLINE):  # the console's own fault leads a calm headline (#2528)
        headline = CONSOLE_FAULT_HEADLINE
    if all_out:
        sentence = ALL_OUT_SENTENCE
    elif stale_projects:
        sentence = STALE_SENTENCE.format(projects=", ".join(stale_projects))
    elif brief_cards:
        sentence = named_sentence(BRIEF_SENTENCE, BRIEF_SENTENCE_MANY, (titles[c["sprint_id"]] for c in brief_cards))
    elif stall_cards:
        sentence = named_sentence(MANAGER_SENTENCE, MANAGER_SENTENCE_MANY, (titles[c["sprint_id"]] for c in stall_cards))
    elif start_cards:
        sentence = named_sentence(FAILED_START_SENTENCE, FAILED_START_SENTENCE_MANY,
                                  (titles[c["sprint_id"]] for c in start_cards))
    elif progress_cards:
        sentence = named_sentence(PROGRESS_SENTENCE, PROGRESS_SENTENCE_MANY,
                                  (titles[c["sprint_id"]] for c in progress_cards))
    elif unwakeable_cards:
        sentence = named_sentence(UNWAKEABLE_SENTENCE, UNWAKEABLE_SENTENCE_MANY,
                                  (titles[c["sprint_id"]] for c in unwakeable_cards))
    elif signins:
        sentence = SIGNIN_SENTENCE
    elif adoptions:
        sentence = ADOPTION_SENTENCE
    elif question_cards:
        sentence = named_sentence(QUESTION_SENTENCE, QUESTION_SENTENCE_MANY,
                                  (titles[sprint_id] for sprint_id in dict.fromkeys(c["sprint_id"] for c in question_cards)))
    elif prompt_cards:
        sentence = named_sentence(PERMISSION_SENTENCE, PERMISSION_SENTENCE_MANY,
                                  dict((p["sprint_id"], titles.get(p["sprint_id"], p.get("title", ""))) for p in prompt_cards).values())
    elif held and open_count == len(held):
        sentence = named_sentence(card_entries.HELD_SENTENCE, card_entries.HELD_SENTENCE_MANY,
                                  (card["title"] for card in held))
    elif retries or applies or confirms or failures or trusts or any(e["questions"] for e in registering):
        sentence = REGISTER_SENTENCE
    elif any(e["text"] for e in registering):
        sentence = REGISTER_TYPE_SENTENCE
    elif any(r.item["reason"] == "decision" and r.item["questions"] for r in placed):
        sentence = CHOOSE_SENTENCE
    elif card_entries_open or any(r.item.get("answers") for r in placed):
        sentence = ANSWER_SENTENCE
    elif registering and not placed:
        sentence = REGISTER_STEP_SENTENCE
    elif releases and open_count == len(releases):
        sentence = RELEASE_SENTENCE
    elif account_outs and not open_count and not deaf:
        sentence = named_sentence(card_entries.ACCOUNT_OUT_SENTENCE, card_entries.ACCOUNT_OUT_SENTENCE_MANY,
                                  (titles[card["sprint_id"]] for card in account_outs))
    elif open_count:
        sentence = (named_sentence(card_entries.HELD_MIXED_SENTENCE, card_entries.HELD_MIXED_SENTENCE_MANY,
                                   (card["title"] for card in held)) if held else NEEDS_SENTENCE)
    elif deaf:
        sentence = named_sentence(DEAF_SENTENCE, DEAF_SENTENCE_MANY, deaf.values())
    elif colleague_cards:
        sentence = (COLLEAGUE_SENTENCE if len(colleague_cards) == 1 else COLLEAGUE_SENTENCE_MANY).format(
            n=len(colleague_cards), logins=" and ".join(sorted({c["to"] for c in colleague_cards})))
    else:
        sentence = _sentence(len(states), adopting, inbox.working(entries + quiet_entries))
    new_replies = sorted(
        ({"project_id": project["project_id"], "sprint_id": sprint["sprint_id"],
          "title": sprint["title"], "message_id": message["id"], "reply_at": message["reply_at"]}
         for project in (*entries, *quiet_entries)
         for sprint in (*project["sprints"],
                        *(project["finished_sprints"] or {"sprints": ()})["sprints"])
         for message in sprint["messages"] if message["new"]),
        key=lambda r: (datetime.fromisoformat(r["reply_at"]), r["message_id"]))
    if len(quiet_entries) <= FOLD_AFTER:
        entries.extend(quiet_entries)
    else:
        entries.append({
            "type": "quiet_group",
            "label": f"{len(quiet_entries)} quiet projects",
            "count": len(quiet_entries),
            "projects": quiet_entries,
        })
    running = [sprint for entry in entries for project in entry.get("projects", (entry,))
               for sprint in project["sprints"]]
    # The owner's count line counts under "wait on you" what waits on the owner: a sprint whose cards are a colleague's waits
    # on them and is counted as waiting, not on you, never dropped (#2402). A colleague's view is counted by its page.
    counted = count_line(running, elsewhere=owner_view)
    lap("statement")
    inbox_open = (brief_cards + stall_cards + start_cards + progress_cards + unwakeable_cards
                  + account_outs
                  + held
                  + [_signin_entry(e, signin_runs) for e in signins]
                  + adoptions
                  + releases
                  + prompt_cards
                  + question_cards
                  + retries
                  + trusts
                  + registering
                  + applies
                  + confirms
                  + failures
                  + card_entries_open
                  + [_inbox_entry(r, health) for r in placed]
                  + colleague_cards)
    return {
        "statement": {"inbox_items": open_count, "headline": headline,
                      "sentence": sentence, "stale": bool(stale_projects)},
        "turns": None if counted is None else {"text": counted[0], "until": counted[1], "order": turn_order(running)},
        "next_expected": next_expected,
        "new_replies": new_replies,
        "new_replies_text": (None if not new_replies else
                             NEW_REPLY_TEXT.format(title=new_replies[0]["title"])
                             if len(new_replies) == 1
                             else NEW_REPLIES_TEXT.format(n=len(new_replies))),
        "capacity": capacity,
        "time": time_entry, "host_time": host_spans,
        "inbox": {"open": inbox_open,
                  "answered": [_inbox_entry(r, health) for r in answered] + answered_prompts,
                  "coming_up": [{**_inbox_entry(r, health), "not_ready": {
                      **inbox.not_ready_reason(r.item, drafted.get(r.item["project_id"], ()), sprint_issue_numbers),
                      **({"wait": _wait_entry(r)} if is_waiting(r.item) else {})}} for r in coming]
                                + card_entries_coming},
        "signin_runs": signin_runs,
        "accounts_added": sorted(set(accounts_added)),
        "registration": shown_registration,
        "pin": dict(pin) if pin is not None else None,
        "pin_launches": sorted(set(pin_launches)),
        "profile_sessions": profile_sessions,
        "project_count": len(states),
        "entries": entries,
        "unmanaged": [
            {"type": "unmanaged", "root": root, "name": repo_name(root),
             "label": UNMANAGED_LABEL,
             "outside_sprints": _line(unmanaged[root], runs, now_ms)}
            for root in sorted(unmanaged)],
        "recent_projects": [s.project_id for s in _order(states)],
        "console_questions": console_asks,
        "digest": dict(digest) if digest is not None else None,
        "managers": managers,
        "unstopped": [
            {"project_id": stop.project_id, "sprint_id": stop.sprint_id,
             "title": goal_title(stop.goal),
             "text": UNSTOPPED_TEXT.format(reason=stop.reason), "failed_at": stop.failed_at}
            for stop in sorted(
                (p for p in (pending or {}).values()
                 if p.reason is not None and p.project_id in registered),
                key=lambda p: (p.failed_at, p.sprint_id))],
        "console_faults": _console_fault_entries(console_faults, sprints or {}),
        **({"home": _home(inbox_open, entries, console_faults, {
            sprint.sprint_id: live_profile(sprint, in_sprint.get(sprint.sprint_id, ())) for group in drafted.values() for sprint in group}, settled,
            outcomes.recent(entries), now_ms, conversations.recent(entries, sprints, project_questions, viewer), production_gaps, viewer)}
           if owner_view or viewer is not None else {}),
        "activation": _activation_line(activation, activation_run, now_ms),
        "spend": dict(spend) if spend is not None else None, "spend_state": spend_state,
        "host_alerts": dict(host_alerts) if host_alerts is not None else None,
        "sharing": _sharing_copy(SHARING_OFF if sharing is None else sharing), "host": host,
    }


def offers_activate(activation: Activation | None, run: LastRun | None, now_ms: int | None) -> bool:
    """Whether Activate is offered: a pending change, or a failed run for the reading's commit that finished
    less than OUTCOME_MS before `now_ms`."""
    if activation is None:
        return False
    if run is not None and now_ms is not None and run.finished_ms is not None:
        clock_due.flips_at(now_ms, run.finished_ms + OUTCOME_MS)  # the failed run's Activate goes (#2590)
    return activation.pending or (
        run is not None and run.state == "failed" and run.commit == activation.commit
        and now_ms is not None and run.finished_ms is not None and now_ms - run.finished_ms < OUTCOME_MS)


def _pending_text(activation: Activation) -> str:
    if activation.changed:
        return ACTIVATION_TEXT
    if all(path.startswith(AGENT_TOOLING) for path in activation.other):
        return ACTIVATION_TOOLING_TEXT
    return ACTIVATION_CONFIGURATION_TEXT


def _sharing_copy(sharing: Mapping) -> dict:
    last = sharing["last_request"]
    return {**sharing, "colleagues": list(sharing["colleagues"]),
            "last_request": None if last is None else dict(last)}


def _activation_line(activation: Activation | None, run: LastRun | None, now_ms: int | None) -> dict | None:
    """The activation line by the precedence in the module docstring; None when there is nothing to say."""
    pending = activation is not None and activation.pending

    def line(text: str, state: str, commit: str, root: str, activate: bool) -> dict:
        return {"text": text, "state": state, "commit": commit, "root": root, "activate": activate}

    if run is not None and run.state == "running":
        return line(ACTIVATING_TEXT.format(commit=run.commit[:12]), "running", run.commit, run.root, False)
    if run is not None and run.state in ("activated", "failed"):
        same = (activation is not None and activation.commit == run.commit
                and (run.state == "failed" or not pending) and offers_activate(activation, run, now_ms))
        if now_ms is not None and run.finished_ms is not None:
            clock_due.flips_at(now_ms, run.finished_ms + OUTCOME_MS)  # the outcome's line goes (#2590)
        recent = (not pending and now_ms is not None and run.finished_ms is not None
                  and now_ms - run.finished_ms < OUTCOME_MS)
        if same or recent:
            if run.state == "activated":
                return line(ACTIVATED_TEXT.format(commit=run.commit[:12]), "activated", run.commit, run.root, False)
            text = ACTIVATION_FAILED_TEXT.format(
                commit=run.commit[:12], reason=run.reason or "", next_step=run.next_step or "")
            return line(text, "failed", run.commit, run.root, same)
    if pending:
        return line(_pending_text(activation).format(commit=activation.commit[:12]), "pending",
                    activation.commit, activation.root, True)
    return None


def encode_view(view: Mapping) -> bytes:
    return json.dumps(view, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")
