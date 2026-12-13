"""`sprint`: a manager sends its sprint's brief, report and closing report and reads the owner's answer.

    sprint brief [--sprint <id>] [--secret-file <path>] --brief-file <path | -> [--port N]
    sprint report [--sprint <id>] [--secret-file <path>] --report-file <path | -> [--port N]
    sprint ask [--sprint <id>] [--secret-file <path>] --round-file <path | -> [--port N]
    sprint close [--sprint <id>] [--secret-file <path>] --closing-file <path | -> [--port N]
    sprint inbox [--sprint <id>] [--secret-file <path>] [--port N]
    sprint recap [--sprint <id>] [--secret-file <path>] [--port N]
    sprint withdraw-question [--sprint <id>] [--secret-file <path>] --round <id> --index <n> [--port N]
    sprint notice [--sprint <id>] [--secret-file <path>] --notice-file <path | -> [--port N]
    sprint notices [--sprint <id>] [--secret-file <path>] [--port N]
    sprint withdraw-notice [--sprint <id>] [--secret-file <path>] --notice <id> [--port N]
    sprint live-fault [--sprint <id>] [--secret-file <path>] --fault-file <path | -> [--port N]
    sprint problem [--sprint <id>] [--secret-file <path>] --kind <kind> --what <line> --evidence <text> [--port N]
    sprint problem [--sprint <id>] [--secret-file <path>] --problem-file <path | -> [--port N]
    sprint problem [--sprint <id>] [--secret-file <path>] --closed <id> [--port N]
    sprint reply [--sprint <id>] [--secret-file <path>] --message <id> --reply-file <path | -> [--port N]
    sprint picture [--sprint <id>] [--secret-file <path>] --file <path> [--port N]
    sprint status [--sprint <id>] [--secret-file <path>] [--port N]
    sprint limits [--sprint <id>] [--port N]
    sprint permit [--landed | --prompt] [--sprint <id>] [--secret-file <path>] [--port N]
    sprint contract

`--sprint` is the sprint id (16 lowercase hex characters, `agent_tools.console.sprints.SPRINT_ID`),
else exit 2. Without `--sprint` the id is `$CONSOLE_SPRINT_ID`, the variable the console sets in
the manager session it starts; without `--secret-file` the secret is `$CONSOLE_SPRINT_SECRET`
(one trailing newline is removed, as from the file). A flag always wins over the environment. No id is stderr
`sprint: no sprint id: pass --sprint or set CONSOLE_SPRINT_ID`, an id from the environment that
is not a sprint id is stderr `sprint: CONSOLE_SPRINT_ID is not a sprint id (16 lowercase hex
characters)`, and, for `brief`, `report`, `ask`, `withdraw-question`, `notice`, `notices`, `withdraw-notice`, `live-fault`, `problem`, `close`, `inbox`, `recap`, `reply` and `picture`, no secret is stderr `sprint: no secret: pass --secret-file or set
CONSOLE_SPRINT_SECRET`; each is exit 2 with no request sent. `--port` is the console's loopback
port (0-65535; default 27184); the command only ever talks to 127.0.0.1.

`sprint brief` reads the sprint's secret from `--secret-file` (the file the console made for the
sprint; one trailing newline is removed) or the environment, and the brief from `--brief-file` (`-` reads stdin), a JSON
object of six parts, `title` first (one line of at most 60 characters), then `done`, `excluded`,
`slices`, `risks` and `asks`, and optionally `pictures`, and sends `POST /api/brief` with
`{"sprint_id", "secret", "brief"}`, no `Origin`. On success it prints `sprint: brief version <n>
sent` and exit 0. The command validates no part beyond the pictures' own rules: the console
decides, in one place.

`sprint report` reads the secret the same way and the report from `--report-file` (`-` reads stdin),
a JSON object, and sends `POST /api/report` with `{"sprint_id", "secret", "report"}`, no `Origin`.
On success it prints `sprint: report sent` and exit 0. The command validates no member beyond the
pictures' own rules: the console decides, in one place.
After the console accepts it, the command prints to stderr one line `sprint: warning: rewrite
"<sentence>" without "<word>"; write instead: <write instead>` per listed word
(`WORD_ROWS`) that the status line or the next step uses, once each and in list order; the text is
sent and stored as before and the exit stays 0.

`pictures` is optional on a brief and on a report, at most 8, each member
`{"file": "<path>", "line": "<one line, at most 140 characters>", "pair": "before" | "after"}`
with `pair` optional. As `sprint ask` does for a round, the command uploads each `file` and sends
the member with `"picture": "<id>"` in place of `"file"`; a member with `"picture"` and no `"file"`
is sent as given, and a brief or report with no `file` member goes as given with no local check. With
a `file` member, in this order and stopping at the first refusal: it checks the brief or report with
the console's own rules (`agent_tools.console.sprints.checked_brief` or `checked_report`) and the
size of the whole request with each picture's id in place (the console takes at most 32768 bytes
for a brief and 65536 for a report), and a refusal is stderr `sprint: refused before sending:
<reason>` and exit 1, including
`the brief is larger than <limit> bytes` and
`the report is larger than <limit> bytes`; it checks that the secret is printable ASCII, because
the uploads carry it in a header (stderr `sprint: the secret is not printable ASCII, so it cannot
go in a header: no request sent`, exit 2, nothing uploaded or sent; a brief or report with no
`file` member carries the secret in its body and is not subject to this check); it reads every file
before it uploads any, and a file that cannot be read, or one over 2 MiB, is exit 2 with nothing
uploaded or sent; before it uploads anything it asks the
console to check the brief or report with its `file` members left out (`"dry_run": true`, which
writes nothing), and a refusal there is exit 1 with nothing uploaded; then it uploads each file in
order. A picture refused while uploading (for example one that is not a PNG) is exit 1, and the
brief or report is not sent: a picture refused while uploading stops the command before the brief
or report is sent; the pictures uploaded before it stay stored, named by nothing, until the console's
sweep removes them.

`sprint ask` reads the secret the same way and the round from `--round-file` (`-` reads stdin), a
JSON object, and sends `POST /api/ask` with `{"sprint_id", "secret", "round"}`, no `Origin`. The
round is

    {"questions": [{"question": "<the ask, at most 140 characters>",
                    "context": "<optional, at most 400 characters>", "blocks": "<one line>",
                    "what": "<optional, one line, at most 140 characters>",
                    "why_you": "<optional, one line, at most 200 characters>",
                    "steps": "<optional, at most 400 characters, may span lines>",
                    "after": "<optional, one line, at most 200 characters>",
                    "options": ["<one line, at most 80 characters>", ...],
                    "recommended": "<exact text of one option>",
                    "needs_words": ["<exact text of an option>", ...],
                    "owner_only": true,
                    "action": {"command": "<the exact Bash command>", "approve": "<exact text of one option>"},
                    "consequential": true,
                    "pictures": [{"file": "<path>", "line": "<one line, at most 140 characters>",
                                  "pair": "before" | "after"}, ...],
                    "look": {"issue": <n>, "pr": <n>, "head": "<40-hex>", "approve": "<exact text of one option>"},
                    "replaces": {"round": <id>, "index": <n>},
                    "need": {"issue": <n>, "credential": true, "start": true}}, ...],
     "blocker": true | false}                   (blocker optional, default false)

`need` is optional and marks the question as something only a person can supply for one issue: `issue` is
a whole number of at least 1, `credential` (a key or account, given as `true`) and `start` (asked in the
sprint's start round, as `true`) are optional, and any other member or value is refused (`NEED_SHAPE`). A
question whose need is a `credential` may offer exactly one option and takes no `needs_words`
(`CREDENTIAL_WORDS`); every other question offers two to four options. A round with `need` marks is an ordinary
round: taken beside any open question and at most ten questions. The console records the mark, and the close-out
lists a need with no `start` as missed at the start. The command sends it as given.

`look` is optional and marks the question as the owner's look at a pull request before merge: the console
checks it and records the owner's approval itself when that option is picked with no words typed beside it
(see the manager contract). A question with a `look` must carry a picture marked `"pair": "after"` and one marked `"pair":
"before"` unless it is the shoot's new page state; `ask` reads a card with no `before` against that shoot (`look_card`, #2707).

`needs_words` is optional and holds the exact text of each option that needs the owner's own words:
the page refuses that option until the owner writes what to change, the console checks it
(`NEEDS_WORDS_SHAPE`) and the command sends it as given.

`owner_only` is optional and, when given, must be `true`: it marks a question only the console's owner
answers, never a colleague who started the sprint (`OWNER_ONLY_SHAPE`); the command sends it as given. The
manager contract requires it on a question whose answer is itself a go-ahead (a release, a production step,
spend, a permission escalation), never on a design choice.

A question with an `action` must be `owner_only`: the action names one exact Bash command, one line of
at most 4096 characters, that is no merge, rerun or release, and `approve` names the option that approves
it (`ACTION_*` refusals). When the owner, or the sprint's starter, picks that option with no words, the manager's `sprint permit`
hook lets that exact command run once within 60 minutes of the answer
(`agent_tools.console.permit.judge_action`); the command sends it as given.

`replaces` is optional: it names one open question of this sprint by its round id and its index (from 0,
in the order the round was sent), and the console takes that question back in the write that
accepts the new one. The command sends it as given and validates no more than it did: the console decides.

`consequential` is optional and, when given, must be `true` (`CONSEQUENTIAL_SHAPE`): the owner's card opens with no
option picked and nothing sends until the owner picks or types; without it a card that is not a look card opens
with the recommended option picked. A look card is consequential without it. The command sends it as given.

`pictures` is optional, at most 8 to a question, and `pair` is optional; a question whose ask or context
names screenshots, a `.png` file or a screenshots folder must carry one, else the console refuses the
round with the question named (`sprint: refused 409: ...`), and a round with `file` members is
refused before sending. The command uploads each
`file` as `sprint picture` does (a relative path is read from the current directory) and sends the
member with `"picture": "<id>"` in place of `"file"`; a member with `"picture"` and no `"file"` is
sent as given. Before it reads or sends anything it checks the round's pictures with the console's
own rules (`agent_tools.console.sprints.checked_round`) and the size of the whole request with
each picture's id in place (the console takes at most 65536 bytes): a refusal is stderr `sprint:
refused before sending: <reason>` and exit 1. It then reads every file before it uploads any: a file that
cannot be read, or one over 2 MiB, is exit 2 and nothing is uploaded or sent. Whether a picture
belongs to the sprint, and the sprint's state, stay the console's to decide: before it uploads
anything it asks the console to check the round (`"dry_run": true`, which writes nothing), naming
each held-back `file` by its content hash (the sha256 of its bytes, which is its id) and listing
those ids in `"uploading"`, so a refusal there, an unchanged `replaces` included, is exit 1 with
nothing uploaded. The size check runs twice: on the round with placeholder ids before any file is read, and
on the dry-run body as sent, the larger of the two.

On success it prints `sprint: round <id> sent, <n> questions` (`1 question` when n is 1) and exit
0; a 200 answer without integer `round` and `questions` is `sprint: refused 200: unreadable
answer: <error>` and exit 1. Beyond the pictures' own rules the command validates no member of the
round: the console decides, in one place.
After the console accepts it, the command prints to stderr one line `sprint: warning: rewrite
"<sentence>" without "<word>"; write instead: <write instead>` per listed word
(`WORD_ROWS`) that a question's ask, context or options uses, once each and in list
order; the text is sent and stored as before and the exit stays 0. After those it prints, from the
console's final 200 answer only (never from the dry run), one more stderr line for each entry of its `no_steps` list
(#2343), a question whose card would say "No steps given": `sprint: warning: question <n> "<ask>" has no steps;
send it again with steps<, what, why_you as the entry lacks them> and "replaces": {"round": <id>, "index": <i>}`
(`<n>` counts from 1, `<i>` from 0, `<id>` is the round just sent; `"<ask>"` is the ask JSON-quoted, so a newline in it
stays on the one line). The round is stored and the exit stays 0; an answer without the member prints nothing, and a
member that is not a list (or an entry that is not well formed, its `lacks` not `steps` then optionally `what`,
`why_you`) is ignored.

`sprint withdraw-question` reads the secret the same way and sends `POST /api/withdraw-question` with
`{"sprint_id", "secret", "round", "index"}`, no `Origin`, for the question `--index` (an integer of at
least 0, counting from 0 in the order the round was sent) of the round `--round` (an integer of at
least 1); anything else is exit 2 with no request sent. On success it prints `sprint: round <r>
question <i> withdrawn` and exit 0; a refusal (an answered question, one already withdrawn, another
sprint's question, a wrong secret) is `sprint: refused <status>: <text>` and exit 1, and a 200 answer
without integer `round` and `index` is `sprint: refused 200: unreadable answer: <error>` and exit 1.

`sprint notice` reads the secret the same way and the notice from `--notice-file` (`-` reads stdin),
a JSON object (`kind` and the members of that kind), and sends `POST /api/notice` with
`{"sprint_id", "secret", "notice"}`, no `Origin`. On success it prints `sprint: notice <id> posted`
and exit 0. The command validates no member of the notice: the console decides, in one place, and a
refusal is `sprint: refused <status>: <text>` and exit 1. A file that cannot be read or is not a JSON
object is exit 2 with no request sent; a 200 answer without an integer `notice` is `sprint: refused
200: unreadable answer: <error>` and exit 1. After the console accepts it, the command prints to stderr
one line `sprint: warning: rewrite "<sentence>" without "<word>"; write instead: <write instead>` per
listed word (`WORD_ROWS`) that the notice's text, area or end time uses, once each and in list order;
the text is sent and stored as before and the exit stays 0.

`sprint problem` (#2489, ADR-console-139) reads the secret the same way and sends `POST /api/problem`, no `Origin`:
with `--kind`, `--what` and `--evidence` the body is `{"sprint_id", "secret", "problem": {"kind", "what",
"evidence"}}`, which records one problem (`kind` one of environment, tool, task or credential; `what` one line of at
most 200 characters; evidence at most 2000 characters, never a secret); with `--closed <id>` (an integer of at least 1,
the id a report printed) the body is `{"sprint_id", "secret", "closed": <id>}`. With `--problem-file` (`-` reads stdin;
the step engine's way, since text in argv cannot carry a NUL or start with `--`) the JSON object `{"kind", "what",
"evidence"}` is the problem, sent as read. `--closed`, `--kind` and `--problem-file` are mutually exclusive, and none given, or
`--kind` without `--what` and `--evidence` (or either with another mode), is exit 2 with no request sent. The body is
UTF-8 JSON, so 2000 characters of evidence stay within the console's 16384 bytes. The command validates no member: the console decides. On success it prints `sprint: problem
<id> reported, count <n>` or `sprint: problem <id> closed` and exit 0; a refusal (a kind outside the four, a bad
`what` or evidence, an unknown or already closed id, a wrong secret) is `sprint: refused <status>: <text>` and exit 1,
and a 200 answer without an integer `problem` (and `count` for a report) is `sprint: refused 200: unreadable answer:
<error>` and exit 1. A report is never a card and never reaches the owner. A repeat of a report counts again, so a
timeout is not a reason to send it twice.

`sprint notices` reads the secret the same way and sends `POST /api/notices` with `{"sprint_id",
"secret"}`, no `Origin`. It prints the console's answer as returned, one JSON line `{"notices":
[...], "overlaps": [...]}`: the open notices of the sprint's project, oldest first, and the console's
reading of the claims that overlap, and exit 0.

`sprint withdraw-notice` reads the secret the same way and sends `POST /api/withdraw-notice` with
`{"sprint_id", "secret", "notice"}`, no `Origin`, for the notice `--notice` (an integer of at least
1, the id `sprint notice` printed); anything else is exit 2 with no request sent. On success it prints
`sprint: notice <id> withdrawn` and exit 0; a refusal (a notice already ended, another sprint's
notice, a wrong secret) is `sprint: refused <status>: <text>` and exit 1, and a 200 answer without an
integer `notice` is `sprint: refused 200: unreadable answer: <error>` and exit 1. A refusal is sent
once and never again, and the refusal `sprint: refused 409: this notice has ended` is final: the notice
is already gone, so do not run `sprint withdraw-notice` for it again.

`sprint live-fault` reads the secret the same way and the live fault from `--fault-file` (`-` reads
stdin), a JSON object (`issue`, `observed`, `when`, `proven`), and sends `POST /api/live-fault` with
`{"sprint_id", "secret", "fault"}`, no `Origin`. On success it prints `sprint: live fault <id>
declared` and exit 0. The command validates no member of the fault: the console decides, in one
place, and a refusal (a missing or blank member, an issue not in the sprint's latest report, an issue
already declared, a wrong secret) is `sprint: refused <status>: <text>` and exit 1. A file that
cannot be read or is not a JSON object is exit 2 with no request sent; a 200 answer without an
integer `fault` is `sprint: refused 200: unreadable answer: <error>` and exit 1.

`sprint report --help` and `sprint close --help` list the members of the report and of the closing
report, each with one line and an example, the same lists `sprint contract` prints.

`sprint close` reads the secret the same way and the closing report from `--closing-file` (`-` reads
stdin), a JSON object, and sends `POST /api/close` with `{"sprint_id", "secret", "closing"}`, no
`Origin`. On success it prints `sprint: closing report sent` and exit 0. The command validates no
member of the closing report: the console decides, in one place.

`sprint inbox` reads the secret the same way, first sends `POST /api/notices` with `{"sprint_id", "secret"}` (a
refused notices request is the command's refusal and no message is read), then sends `POST /api/inbox` with
`{"sprint_id", "secret", "confirms": true}`, no `Origin`. It prints, in this order, the console's answer as one line of
JSON, `{"messages": [{"id", "kind", "version", "text", "at"}, ...]}` (the unread messages of the sprint, in id
order; an entry a former read already returned also carries `"repeat"`, the number of those reads, #2496), then `sprints.notice_block` of the notices answer (the open notices of the project's other sprints, the head
line and then one line each, and nothing when there are none), then `problems.block` of a `POST /api/problems` answer (#2489: the
open problems the sprint sees, the head line and then `- problem <id>, <kind>, count <n>: <what>` each; nothing when there are
none, and nothing, not a failure, when a console from before that route answers it 404 or 405), then a last line `sprint: <n> messages, end of inbox`
(n may be 0), so the JSON line stays line 1. An entry from a listed colleague who started the sprint also carries the
optional `"by"` login; a message without `by` is the owner's, and one with `by` is never the owner's
authorization. An answer to one of the manager's questions (kind
`answer`) also carries `"question"` (the question's text), `"round"` (the round id) and `"chosen"`
(the option's text, or null for the owner's own words) and `"words"` (the owner's words, or null for
an option alone). A notice from the console that a look card is stale (kind `look-moved`, #1260) carries its text only. An inbox with
nothing unread is `{"messages": []}`. A message counts as read only when the console is told so (#2462, ADR-console-119): the command
writes all of its output to stdout and flushes it, and only then, when n is above 0, sends `POST /api/inbox-confirm` with
`{"sprint_id", "secret", "through": <the last printed id>, "covers": [<every printed id>]}`. A `BrokenPipeError` or other `OSError` while writing or flushing
confirms nothing: it writes `sprint: inbox output was cut; nothing confirmed` to stderr, points stdout at the null device so the
interpreter's exit flush cannot raise, and exits 1; the next `sprint inbox` returns the messages again. A refused confirmation
writes its refusal to stderr and exits 1, and the messages come back at the next read. A console from before #2462 refuses the
fetch itself with 400 `bad inbox` (it does not know `confirms`): the command then writes the one line `OLD_CONSOLE_TEXT` (the console
still runs the version before the confirm step, nothing was read, run `sprint inbox` again after it restarts) to stderr and exits 1
having sent no other request, so the console still holds every message unread (#2496). Exit 0 otherwise.

`sprint recap` reads the secret the same way and sends `POST /api/recap` with `{"sprint_id",
"secret"}`, no `Origin`. It prints the console's answer as one line of JSON, `{"sprint_id", "goal",
"brief", "report", "live_faults", "unread"}`, and exit 0: the goal, the latest brief (`version`,
`decision`, `reply`, `parts`, or null), the last report (or null), the sprint's standing live-fault
declarations (`id`, `issue`, `observed`, `when`, `proven`, `at`; `[]` when none) and the number of
the owner's unread messages. It marks nothing read; a manager that was restarted or takes a sprint over runs it, then
`sprint inbox`.

`sprint reply` reads the secret the same way and the reply from `--reply-file` (`-` reads stdin) as
UTF-8 text with one trailing newline removed, and sends `POST /api/message-reply` with
`{"sprint_id", "secret", "message", "reply"}`, no `Origin`. `--message` is the id of a message
`sprint inbox` printed: an integer of at least 1, else exit 2. On success it prints
`sprint: reply to message <id> sent` and exit 0. The command validates nothing about a message or a
reply beyond reading it: the console decides, in one place.

`sprint picture` reads the secret the same way and the picture's bytes from `--file`, refuses a file
larger than 2 MiB (2097152 bytes) before sending (the console closes such a connection unread), and
sends `POST /api/picture` with the bytes as `Content-Type: image/png`, the sprint id in
`X-Console-Sprint` and the secret in `X-Console-Secret`, no `Origin`. On success it prints the
picture's id (64 lowercase hex characters) alone and exit 0; a 200 answer whose `picture` is not
64 lowercase hex characters is `sprint: refused 200: unreadable answer: <error>` and exit 1. The
command checks nothing about the PNG: the console decides, in one place.

`sprint status` sends `GET /api/sprint-status?sprint_id=<id>` and prints the console's answer as one
line of JSON, `{"decision", "reply", "sprint_id", "version"}`, and exit 0. `decision` is `none`
(no answer yet), `approved`, `changes` (the owner's exact words are `reply`) or `withdrawn`. The
secret is `--secret-file`'s file, else `$CONSOLE_SPRINT_SECRET` only when the sprint id also comes
from `$CONSOLE_SPRINT_ID` (not beside `--sprint`), else none; with none, or when `decision` is
`withdrawn`, the line is all it prints and no secret is read. With a secret it also sends `POST
/api/notices` as `sprint inbox` does and prints the same `sprints.notice_block` after the line;
a refused notices request is exit 1. A status with no secret is not an error.

`sprint permit` is the hook a manager's settings run before (and, with `--landed`, after) each Bash call
(#1377, ADR-console-094). It reads the hook input document from stdin (a JSON object with a string
`session_id` and a string `tool_input.command`), resolves the sprint and secret as `sprint inbox` does and
sends `POST /api/permit` with `{"sprint_id", "secret", "phase": "judge" | "landed", "session_id",
"tool_use_id", "command"}`; it prints at most one line and is always exit 0. For a command that
`agent_tools.console.permit.mentions` rejects it sends the signed body `{"sprint_id", "phase", "session_id",
"tool_use_id", "command_sha256", "nonce", "auth"}`, never the secret and never the command text,
prints the console's decision only when the reply's `mac` proves it, and prints nothing on any failure, with no
`tool_use_id`, or for a reply that is not signed; a mention is a
merge, a rerun, the plain `release transaction run` (allowed, ADR-console-094) or a release abandon or
dispose (denied). The request also
carries the hook input's string `tool_use_id`, which names the one tool call, so a landed merge or rerun is paired
with the allow of that same call; a command `mentions` accepts whose input has none is the failure below.
Otherwise, in the
judge phase, the console's `allow` or `deny` is printed as `{"hookSpecificOutput": {"hookEventName":
"PreToolUse", "permissionDecision": <decision>, "permissionDecisionReason": <reason>}}` and a null
decision prints nothing; any failure (stdin that is not such an object, no sprint id or secret, a console
that is unreachable or answers other than 200, a reply that is not `{"decision", "reason"}`) prints the
same object with `deny` and the reason `the console could not judge this command: <why>`. With
`--landed` the command tells the console the merge or rerun ran and prints nothing in every case.

`sprint permit --prompt` is the manager's `PermissionRequest` hook (#1424, ADR-console-021 as amended): the
client runs it when a tool call needs a permission and takes the one line it prints as the decision. It reads the
hook input from stdin and holds only a Bash prompt, a JSON object with `tool_name` `Bash`, a string `session_id`
and a `tool_input.command` of 1 to `prompt_card.MAX_COMMAND_CHARS` characters (the optional string
`tool_input.description` goes along), resolving the sprint and secret as `sprint inbox` does. A `tool_input` that
asks to run outside the sandbox (`dangerouslyDisableSandbox` other than absent, null or `false`, `0` included) prints one deny line
with `prompt_card.SANDBOX_TEXT` and sends nothing: Allow once would approve the whole input, the exception included,
while the card shows only the command. Before asking the console it allows, with the client's allow and no request,
a Bash prompt that `agent_tools.console.own_reads.allowed` admits with `$CONSOLE_SPRINT_ROOT` and the host's transcript
stores (a plain `sed -n`, `head`, `tail`, `cat`, `grep` or `wc` read of the session's own saved tool output or the
manager's project root, #1620, ADR-console-103); anything else goes to the card as before. It sends `POST /api/permission-prompt` with phase `ask` and, when the reply is
`{"prompt": <n>, "state": <str>, "mac": <hex>}` with a number, repeats phase `wait` every `prompt_card.POLL_SECONDS` while the
reply is `open` (a failed wait is polled again), up to `prompt_card.HOLD_SECONDS` after the ask: `allowed` prints the
client's allow decision, `refused` its deny with `prompt_card.OWNER_REFUSED_TEXT`, `closed` its deny with
`prompt_card.EXPIRED_TEXT` and `ended` (the console closed the prompt: the sprint was stopped or ended, or the
session ended) its deny with `prompt_card.ENDED_TEXT`. A reply counts only when its `prompt` is the number of the
prompt asked: one naming another prompt is a failed request. When the hold runs out it sends phase `close` once and
prints what that reply says, which the console decides together with the owner's answer: `allowed` allows, `refused`
denies with the owner's refusal, `ended` with the console's closure, and `closed`, any other reply or a failed request
denies with the expiry. The secret is never sent: each request carries a fresh `nonce` and `auth`, the HMAC
under the secret of its other members (`prompt_card.request_auth`), and a reply counts only when its `mac` is the
console's HMAC under the secret for that nonce, prompt and state (`prompt_card.reply_mac`): whatever else listens on
the loopback port (another local account's process while the console restarts) learns no secret and has no decision
honoured. A reply whose `mac` is not that one ends the hold with one deny line with `manager.REFUSAL`. A reply
`{"prompt": null, "state": "unexplained"}` (the console found no reason in the description, #1622) prints one deny line
with `prompt_card.NO_REASON_TEXT`, which asks the manager to describe the call and run it again, and sends nothing
further. Everything else prints one deny line with
`manager.REFUSAL` and sends nothing further: stdin that is not such an object, any other tool, a command that is missing, empty or too long, no
session, sprint id or secret, a console that is unreachable or answers other than 200 to the ask, a reply that is
not `{"prompt", "state", "mac"}` and any other null `prompt`. It prints exactly one line, always exit 0. The allow carries no rule,
so the deny rules and the `PreToolUse` hooks keep judging the call.

`sprint limits` (#2479) sends `GET /api/state` (the view the page draws, which needs no secret) and prints plain lines
(`agent_tools.console.limits` says which and in what order): the manager's account and the share of its weekly allowance
left, every other account with room, the sprint's age, each running delivery's issue, stage and age, which of the
sprint's deliveries wait for a build slot (with the wait's age, the longest first) and which do not, one line per build slot
of the host (taken, with the holder its claim records, or free) and the host's whole waiting line in order (the host
lines read the slots only through `build_slot.read_slots`, which takes no lock and writes nothing), and last
`console answered in <n> ms`, how long the console took to answer the call (measured around the request). It reads only
the console's published copy and that reading, never takes the console's ingest lock and writes nothing, so it answers while the
console is busy writing. A sprint the view does not list is
`sprint: refused: the console's state does not list this sprint` and exit 1.

`sprint contract` prints the manager's contract, the document `manager-contract.md` packaged
beside this module, to stdout exactly as packaged and exit 0. It takes no sprint id, secret or
port, reads no environment and sends no request; the console's launch prompt tells the manager to
run it first (ADR-console-015).

Any other HTTP status is stderr `sprint: refused <status>: <text>` (the console's reason) and
exit 1. A console that cannot be reached is stderr
`sprint: console unreachable on 127.0.0.1:<port>: <error>` and exit 1. A secret, brief, report, closing report, round or reply file
or a picture file that cannot be read, or a brief, report, closing report or round that is not a JSON object, is stderr `sprint: cannot read <path>:
<reason>` and exit 2, with no request sent, as is a picture file larger than 2 MiB, stderr
`sprint: cannot send <path>: it is larger than 2 MiB` (a `sprint ask`, `sprint brief` or
`sprint report` picture file is the same exit 2, before any upload); a `picture` or `ask` secret,
or a `brief` or `report` secret when the object names a `file` member, that is not printable
ASCII (it travels in a header) is stderr `sprint: the secret is not printable ASCII, so it cannot go
in a header: no request sent` and exit 2, with no request sent; bad arguments are exit 2. The secret is printed nowhere.

The plain-words check: the console's runtime copy of the do-not-write list, and the rule that finds a listed word in a text.

Why it exists: `docs/guides/owner-words.md` is the source of the list, but the console package does not ship
`docs/`, so `WORD_ROWS` is a copy of that table, row for row and in table order, plus the forms each row finds.
`tests/test_console_owner_words.py` fails when the first two cells of the two differ.

The match rule: each pattern of a row is compiled as a whole-word, case-insensitive match. The word characters
are ASCII letters and digits only, case folding is ASCII only, and a space in a pattern matches any run of the
six ASCII separators (space, tab, newline, carriage return, form feed, vertical tab), never `\\s`. Where a
pattern has a group named `w`, the reported word is that group and the rest of the pattern is only the context
that must surround it; otherwise the whole match is reported. Of the matches that overlap, the longest wins.
Words that are also ordinary English are listed only in their internal form, so the patterns carry that form.
The page of ordinary sentences in `tests/fixtures/console/owner-words-ordinary.txt` and the cases in
`tests/fixtures/console/owner-words-cases.json` hold the rule to what it finds and what it leaves alone.

Nothing clears a word: a text that also explains the word, in brackets or elsewhere, still has the word found.

The four names: `WORD_ROWS` (the `(do_not_write, write_instead, patterns)` rows), `WordFound` (a `row`, `pattern`,
`word` and `sentence`), `words_found(text)` (the first match of each pattern in `text`, in list order) and
`words_found_in(texts)` (the first `WordFound` of each pattern across `texts`, in list order). A word that
two patterns of a row both find is one word. `WORD_SEPARATORS`, `WORD_MAIN`, `WORD_GUARD` and `WORD_CHANGE` are the shared fragments.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import sys
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import NamedTuple

from agent_tools.canonical import reject_duplicate_keys, reject_nonfinite_literal
from agent_tools.console import (card_parts, limits, look_card, manager, own_reads, permit, project_question_hook,
                                 problems, prompt_card, service, sprints)
from agent_tools.console.console import port_number
from agent_tools.hosts import build_slot

TIMEOUT_SECONDS = 10
UNLISTED = "sprint: refused: the console's state does not list this sprint"
PICTURE_ID = re.compile(r"[0-9a-f]{64}")
REPORT_HELP = """the report's members, all required:
  status:      one line, at most 500 characters; it names no issue number (no # and a digit)
  phase:       one of running, closing, done
  milestone:   one line, the tracker milestone of the sprint's issues
  tracker_url: the milestone's link, starting with https://
  issues:      every issue of the sprint, [{"issue": 12, "stage": "building"}, ...], no issue
               twice; a stage is one of queued, planning, plan review, building, final review,
               verifying, landing, working, landed, held; at most 200 issues not landed
               (landed and held ones do not count)
  inbox:       the numbers of the issues waiting on the owner, [12], empty when none
  next:        one line, what the manager does next

optional:
  wait_until:  an ISO 8601 UTC time, "2027-01-15T10:00:00Z": after now and at most 24 hours
               ahead, at most 30 minutes for a wait on a helper you started (name the helper in
               wait_reason); send wait_reason with it; until then the console sends no idle nudge
               and brings nothing back, and the page reads: waiting until <time>: <reason>
  wait_reason: one line, what the sprint waits for, no issue number; only with wait_until
  wait_helper: {"kind": "delivery" | "session", "id": "<run id or session id>"}: the helper a
               wait on a helper you started is for, with wait_until and wait_reason; a delivery
               is the run id engine deliver names, a session its session id; the console reads
               whether it still runs, and a helper found gone ends the wait
  paused:      one line, why the lead paused the sprint, no issue number; it stands until a
               report without it. Send wait_until or paused, never both
  pictures:    at most 8, [{"file": "<path to a PNG>", "line": "<one line, at most 140
               characters>", "pair": "before" | "after"}, ...]; the command uploads each file
               and sends its id

example:
  {"status": "two parts of the job are being built and one is finished", "phase": "running",
   "milestone": "Importer resumes after a crash",
   "tracker_url": "https://github.com/example/importer/milestone/3",
   "issues": [{"issue": 12, "stage": "building"}, {"issue": 13, "stage": "landed"}],
   "inbox": [12], "next": "start the resume part when 12 is finished"}
"""
CLOSING_HELP = """the closing report's members, all required:
  summary:     what the sprint did, at most 4000 characters; its first line is at most
               500 characters and one plain sentence with no issue number (no # and a digit)
  issues:      every issue of the sprint, [{"issue": 12, "stage": "landed"}, ...], no issue
               twice; a stage is one of landed, held, dropped, and every issue of the last
               report needs one
  differently: what the manager would do differently next time, at most 4000 characters

example:
  {"summary": "The importer resumes after a crash.\\nSlice 12 landed and slice 13 was dropped.",
   "issues": [{"issue": 12, "stage": "landed"}, {"issue": 13, "stage": "dropped"}],
   "differently": "I would cut the checkpoint slice smaller."}
"""
CONTRACT = Path(__file__).with_name("manager-contract.md")


class Unreadable(Exception):
    """An input the command cannot read; `str` is the stderr line."""


Refused = look_card.Refused  # also what the console answered with other than 200, or could not be reached


def sprint_id(text: str) -> str:
    if sprints.SPRINT_ID.fullmatch(text) is None:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a sprint id (16 lowercase hex characters)")
    return text


def message_id(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value < 1:
        raise argparse.ArgumentTypeError(f"{text!r} is not a message id (an integer of at least 1)")
    return value


def round_id(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value < 1:
        raise argparse.ArgumentTypeError(f"{text!r} is not a round id (an integer of at least 1)")
    return value


def notice_id(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value < 1:
        raise argparse.ArgumentTypeError(f"{text!r} is not a notice id (an integer of at least 1)")
    return value


def problem_id(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value < 1:
        raise argparse.ArgumentTypeError(f"{text!r} is not a problem id (an integer of at least 1)")
    return value


def question_index(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = -1
    if value < 0:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a question index (an integer of at least 0)")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sprint", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("brief", "send the sprint's brief to the console"),
                       ("report", "send the sprint's report to the console"),
                       ("ask", "send one round of questions to the owner"),
                       ("withdraw-question", "take back one of the sprint's open questions"),
                       ("notice", "post one notice for the sprint's project"),
                       ("notices", "print the project's open notices"),
                       ("withdraw-notice", "take back one of the sprint's notices"),
                       ("live-fault", "declare an issue of the sprint a fault live in production"),
                       ("problem", "report a problem the work met, or close one"),
                       ("close", "send the sprint's closing report"),
                       ("inbox", "print the unread messages to the sprint, the owner's and a colleague's"),
                       ("recap", "print what a manager needs to pick the sprint up"),
                       ("reply", "answer one of the owner's messages"),
                       ("picture", "send one PNG picture to the console"),
                       ("permit", "judge one Bash command of the manager's session (a hook)"),
                       ("limits", "print the limits the manager works under and the sprint's build slots"),
                       ("status", "print the owner's answer to the sprint's brief")):
        epilog = {"report": REPORT_HELP, "close": CLOSING_HELP}.get(name)
        each = commands.add_parser(
            name, help=text, epilog=epilog,
            formatter_class=argparse.RawDescriptionHelpFormatter if epilog else
            argparse.HelpFormatter)
        each.add_argument("--sprint", type=sprint_id, default=None,
                          help=f"the sprint id (default: ${manager.ID_ENV})")
        each.add_argument("--port", type=port_number, default=service.DEFAULT_PORT,
                          help="the console's loopback port (default: %(default)s)")
        if name != "limits":
            each.add_argument("--secret-file", type=Path, default=None,
                              help="the file holding the sprint's secret "
                                   f"(default: ${manager.SECRET_ENV})")
        if name != "status":
            if name in ("brief", "report", "ask"):
                flag, what = (("--round-file", "round") if name == "ask"
                              else (f"--{name}-file", name))
                each.add_argument(flag, required=True,
                                  help=f"the {what} as a JSON object; - reads stdin")
            if name == "notice":
                each.add_argument("--notice-file", required=True,
                                  help="the notice as a JSON object; - reads stdin")
            if name == "live-fault":
                each.add_argument("--fault-file", required=True,
                                  help="the live fault as a JSON object; - reads stdin")
            if name == "close":
                each.add_argument("--closing-file", required=True,
                                  help="the closing report as a JSON object; - reads stdin")
        if name == "problem":
            mode = each.add_mutually_exclusive_group(required=True)
            mode.add_argument("--kind", default=None,
                              help="what the problem is: environment, tool, task or credential")
            mode.add_argument("--problem-file", default=None,
                              help="the problem as a JSON object of kind, what and evidence; - reads stdin")
            mode.add_argument("--closed", type=problem_id, default=None,
                              help="the id of the problem being closed")
            each.add_argument("--what", default=None, help="one line that names the problem")
            each.add_argument("--evidence", default=None,
                              help="what shows it (never a secret)")
        if name == "permit":
            mode = each.add_mutually_exclusive_group()
            mode.add_argument("--landed", action="store_true",
                              help="report that the permitted merge ran; prints nothing")
            mode.add_argument("--prompt", action="store_true",
                              help="hold a Bash permission prompt for the owner's answer")
        if name == "picture":
            each.add_argument("--file", type=Path, required=True, help="the PNG file to send")
        if name == "withdraw-question":
            each.add_argument("--round", type=round_id, required=True,
                              help="the id of the round holding the question")
            each.add_argument("--index", type=question_index, required=True,
                              help="the question's index in its round, counting from 0")
        if name == "withdraw-notice":
            each.add_argument("--notice", type=notice_id, required=True,
                              help="the id of the notice being taken back")
        if name == "reply":
            each.add_argument("--message", type=message_id, required=True,
                              help="the id of the message being answered")
            each.add_argument("--reply-file", required=True,
                              help="the reply as text; - reads stdin")
    commands.add_parser("contract", help="print the manager's contract")
    return parser


def read_secret(path: Path) -> str:
    try:
        return path.read_text().removesuffix("\n")
    except (OSError, UnicodeDecodeError) as error:
        raise Unreadable(f"sprint: cannot read {path}: {error}") from error


def read_text(name: str) -> str:
    """The reply text, stdin for `-`, with one trailing newline removed."""
    try:
        text = sys.stdin.read() if name == "-" else Path(name).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise Unreadable(f"sprint: cannot read {name}: {error}") from error
    return text.removesuffix("\n")


def read_object(name: str, what: str) -> dict:
    try:
        text = sys.stdin.read() if name == "-" else Path(name).read_text()
        value = json.loads(text, object_pairs_hook=reject_duplicate_keys,
                           parse_constant=reject_nonfinite_literal)
    except RecursionError as error:
        raise Unreadable(f"sprint: cannot read {name}: the {what} is nested too deeply") from error
    except (OSError, ValueError) as error:
        raise Unreadable(f"sprint: cannot read {name}: {error}") from error
    if not isinstance(value, dict):
        raise Unreadable(f"sprint: cannot read {name}: the {what} is not a JSON object")
    return value


CHECK_RECAP = "run `sprint recap` to see whether it was stored"
CHECK_AGAIN = "send the same again: the console answers a repeat without storing it twice"
CHECK_REFUSAL = ("send the same again: a refusal that says it was already taken back or has ended "
                 "means the console had it")  # a withdrawal or a close repeated is refused, never answered as a repeat


def ask(port: int, method: str, path: str, body: bytes | None = None,
        headers: dict[str, str] | None = None, check: str | None = None, retry: bool = False) -> str:
    """The console's answer text to one request, or `Refused` carrying the stderr line.

    Given `headers`, exactly those are sent; otherwise a body is sent as JSON. Given `check` (a send the
    console may have taken), a timeout names it, else says the console is unreachable. Given `retry`
    (a call safe to repeat), a timed-out request is sent once more; a refusal or non-200 answer is not (#2473)."""
    try:
        return ask_once(port, method, path, body, headers, check)
    except Refused as refused:
        if retry and isinstance(refused.__cause__, TimeoutError):
            return ask_once(port, method, path, body, headers, check)
        raise


OPEN_CONNECTIONS: dict[int, http.client.HTTPConnection] = {}


def drop_connection(port: int) -> None:
    connection = OPEN_CONNECTIONS.pop(port, None)
    if connection is not None:
        connection.close()


def close_connections() -> None:
    """Close every connection this command run kept open; `main` calls it when the run ends."""
    for port in list(OPEN_CONNECTIONS):
        drop_connection(port)


def ask_once(port: int, method: str, path: str, body: bytes | None, headers: dict[str, str] | None,
             check: str | None) -> str:
    """One request; see `ask`.

    A command run's calls share one connection, so the caller check runs once per command (#2473). It is
    kept only when the answer says `Keep-Alive` (an older console says nothing); a refusal, a timeout
    or any failure closes it, and the next call opens a new one."""
    if headers is None:
        headers = {"Content-Type": "application/json"} if body is not None else {}
    connection = OPEN_CONNECTIONS.get(port)
    if connection is None:
        connection = http.client.HTTPConnection(service.HOST, port, timeout=TIMEOUT_SECONDS)
        OPEN_CONNECTIONS[port] = connection
    try:
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        text = response.read().decode("utf-8", "replace").strip()
    except (OSError, http.client.HTTPException) as error:
        drop_connection(port)
        if check is not None and isinstance(error, TimeoutError):
            raise Refused(f"sprint: the console on {service.HOST}:{port} did not answer in "
                          f"{TIMEOUT_SECONDS:g} s and may have taken this send: {check}") from error
        raise Refused(f"sprint: console unreachable on {service.HOST}:{port}: {error}") from error
    if response.will_close or response.status != 200 or response.getheader("Keep-Alive") is None:
        drop_connection(port)
    if response.status != 200:
        raise Refused(f"sprint: refused {response.status}: {text}")
    return text


def repeat_answer(text: str) -> dict | None:
    """The answer when the console says it already had this send (`"repeat": true`), else None (#2473)."""
    try:
        answer = json.loads(text)
    except ValueError:
        return None
    return answer if isinstance(answer, dict) and answer.get("repeat") is True else None


def resolve_sprint(args: argparse.Namespace) -> str:
    """The sprint id: the flag, else the manager's environment, else `Unreadable`."""
    if args.sprint is not None:
        return args.sprint
    text = os.environ.get(manager.ID_ENV)
    if text is None:
        raise Unreadable(f"sprint: no sprint id: pass --sprint or set {manager.ID_ENV}")
    if sprints.SPRINT_ID.fullmatch(text) is None:
        raise Unreadable(f"sprint: {manager.ID_ENV} is not a sprint id "
                         "(16 lowercase hex characters)")
    return text


def resolve_secret(args: argparse.Namespace) -> str:
    """The secret: the flag's file, else the manager's environment, else `Unreadable`."""
    if args.secret_file is not None:
        return read_secret(args.secret_file)
    secret = os.environ.get(manager.SECRET_ENV)
    if secret is None:
        raise Unreadable(f"sprint: no secret: pass --secret-file or set {manager.SECRET_ENV}")
    return secret.removesuffix("\n")


PERMIT_FAILED = "the console could not judge this command: {reason}"
WARNING = 'sprint: warning: rewrite "{sentence}" without "{word}"; write instead: {instead}'


def report_texts(report: dict) -> list[str]:
    return [report[k] for k in ("status", "next") if isinstance(report.get(k), str)]


def round_texts(round_: dict) -> list[str]:
    questions = round_.get("questions")
    texts: list[str] = []
    for question in questions if isinstance(questions, list) else []:
        if not isinstance(question, dict):
            continue
        texts += [question[k] for k in ("question", "context") if isinstance(question.get(k), str)]
        options = question.get("options")
        texts += [o for o in options if isinstance(o, str)] if isinstance(options, list) else []
    return texts


def notice_texts(notice: dict) -> list[str]:
    return [notice[k] for k in ("text", "what", "until") if isinstance(notice.get(k), str)]


WORD_SEPARATORS = "[ \t\n\r\f\v]+"

WORD_MAIN = ("(?-i:main)(?! (?!(?:and|or|but|now|yet|again|already|since|after|before|first|today|too|so|then"
        "|is|was|with|by|at|in|for|yesterday|tomorrow|tonight)(?![0-9A-Za-z]))[A-Za-z])")
# "the guard", unless a person is meant: a verb of a person at a gate, or a gate, door or post later in the sentence.
WORD_GUARD = ("the guard(?:['’]s)?(?! (?:opened|closed|watched|stood|waved|walked|nodded|smiled|patrolled|locked|unlocked"
         "|yawned|saluted|looked|waited)(?![0-9A-Za-z]))"
         "(?![^.!?]*(?<![0-9A-Za-z])(?:gates?|doors?|prison|castle|palace|museum|bank|duty|shift|uniform|badge)"
         "(?![0-9A-Za-z]))(?: (?:policy|policies|rules?|hooks?|decisions?))?")
WORD_CHANGE = "(?:changes?|fix(?:es)?|PRs?|pull requests?|deliver(?:y|ies)|issues?)"
WORD_ROWS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("land lock, merge lock", "its turn to merge", ("land locks?", "merge locks?")),
    ("pull request, PR", "the proposed change", ("pull requests?", "PRs?")),
    ("rerun", "ran the failed check again", ("re-?run(?:s|ning)?",)),
    ("CI", "the automatic checks", ("CI",)),
    ("held issue", "merged, waiting for proof it works in real use", ("held issues?",)),
    ("verify, verification", "testing the change (before it goes in); checking it works in real use (after)",
     ("verif(?:y|ies|ied|ying)", "verifications?")),
    ("landed, landing (a change)", "went in, is going in",
     ("(?:[0-9]+|" + WORD_CHANGE + ") (?:(?:is|are|was|were|has|have|had|just|now|already|been|being|still) )*"
      "(?P<w>landed|landing)",
      "(?P<w>landed|landing) (?:(?:the|this|that|a|its|their) )?" + WORD_CHANGE,
      "(?P<w>landed|landing) (?:on|in|into) " + WORD_MAIN)),
    ("slice", "step", ("slices?",)),
    ("brief version", "the new version of the plan", ("brief versions?",)),
    ("the guard, a guard refusal", "the safety check", (WORD_GUARD, "guard refusals?")),
    ("a claim on files", "a note of the files it is working on",
     ("claims? on (?:(?:the|its|their|these|those) )?files?",)),
    ("look card", "your look at how it appears", ("look cards?",)),
    ("live fault", "a problem users are hitting now", ("live faults?",)),
    ("commit, sha, the head", "the latest version of the change",
     ("commit(?:s|ted|ting)?", "shas?", "(?:the|" + WORD_CHANGE + "['’]s) head(?! of(?![0-9A-Za-z]))")),
    ("on main, the branch", "the main version, the change's own copy", ("on " + WORD_MAIN, "into " + WORD_MAIN, "the branch(?:es)?")),
    ("issue plus a number", "the task, named by its title", ("issues? #?[0-9]+",)),
    ("milestone", "the sprint's task list", ("milestones?",)),
    ("Conformance, lint", "the house-rule checks", ("conformance", "lint(?:s|ed|ing)?")),
    ("fix wave", "a round of fixes", ("fix waves?",)),
    ("activation of the host", "switching this computer to the new version",
     ("activat(?:e|es|ed|ing|ion) (?:of )?(?:the|this) host", "host activations?")),
    ("AC plus a number", "say what must be true", ("AC(?: )?[0-9]+",)),
    ("stage names used as nouns (final-review, verify-fix and the like)", "say what is happening",
     ("final-review", "plan-review", "verify-fix", "fix-wave", "fix-ci", "look-fix", "ws-check")),
    ("ready mode", "built and tested, not yet proposed", ("ready(?:-| )mode",)),
    ("sync (with main)", "brought up to date with the main version",
     ("(?P<w>sync(?:s|ed|ing)?) (?:[A-Za-z']+ ){0,3}?(?:with|to|onto|from|into|against) (?:the |origin/)?" + WORD_MAIN,)),
    ("flaky", "fails now and then for no real reason", ("flaky", "flakiness")),
    ("tokens", "say the cost in dollars, or leave it out", ("tokens",)),
    ("worktree, engine, workflow, delivery program", "leave it out; say what is being done",
     ("worktrees?", "engines?", "workflows?", "delivery programs?")),
)


class WordFound(NamedTuple):
    row: int
    pattern: int
    word: str
    sentence: str


def _compile_word(fragment: str) -> re.Pattern[str]:
    return re.compile("(?<![0-9A-Za-z])" + fragment.replace(" ", WORD_SEPARATORS) + "(?![0-9A-Za-z])",
                      re.IGNORECASE | re.ASCII)


_WORD_PATTERNS = tuple(tuple(_compile_word(p) for p in patterns) for _, _, patterns in WORD_ROWS)
_WORD_SEPARATOR = re.compile(WORD_SEPARATORS)
_SENTENCE_END = re.compile(r"[.!?](?=[ \t\n\r\f\v]|\Z)")


def _fold_space(text: str) -> str:
    return _WORD_SEPARATOR.sub(" ", text).strip()


def _sentence_of(text: str, start: int, end: int) -> str:
    before = [m.end() for m in _SENTENCE_END.finditer(text) if m.end() <= start]
    after = _SENTENCE_END.search(text, end)
    return _fold_space(text[before[-1] if before else 0:after.end() if after else len(text)])


def words_found(text: str) -> list[WordFound]:
    """The first match of each pattern in `text`, longest first among overlaps, in list order.

    One word that two patterns find counts once.
    """
    matches = []
    for row, patterns in enumerate(_WORD_PATTERNS):
        for pattern, rx in enumerate(patterns):
            for m in rx.finditer(text):
                start, end = m.span("w") if "w" in rx.groupindex else m.span()
                matches.append((start, end, row, pattern))
    kept: list[tuple[int, int, int, int]] = []
    for start, end, row, pattern in sorted(matches, key=lambda m: (-(m[1] - m[0]), m[0], m[2], m[3])):
        if all(end <= k[0] or k[1] <= start for k in kept):
            kept.append((start, end, row, pattern))
    # One warning per pattern, then one per surface word of a row: two patterns that find one word warn once.
    firsts: dict[tuple[int, int], tuple[int, int]] = {}
    for start, end, row, pattern in sorted(kept, key=lambda k: (k[0], k[2], k[3])):
        firsts.setdefault((row, pattern), (start, end))
    seen: dict[tuple[int, str], tuple[int, int, int]] = {}
    for (row, pattern), (start, end) in sorted(firsts.items(), key=lambda i: (i[1], i[0])):
        seen.setdefault((row, _fold_space(text[start:end]).casefold()), (pattern, start, end))
    return [WordFound(row, pattern, _fold_space(text[start:end]), _sentence_of(text, start, end))
            for (row, _), (pattern, start, end) in sorted(seen.items(), key=lambda i: (i[0][0], i[1][0]))]


def words_found_in(texts: Iterable[str]) -> list[WordFound]:
    """The first `WordFound` of each pattern across `texts`, in list order; one word two patterns find is one."""
    patterns: set[tuple[int, int]] = set()
    words: set[tuple[int, str]] = set()
    first: dict[tuple[int, int], WordFound] = {}
    for text in texts:
        for f in words_found(text):
            if (f.row, f.pattern) in patterns:
                continue
            patterns.add((f.row, f.pattern))
            if (f.row, f.word.casefold()) not in words:
                words.add((f.row, f.word.casefold()))
                first[(f.row, f.pattern)] = f
    return [first[key] for key in sorted(first)]


def warn(texts: Iterable[str]) -> None:
    for f in words_found_in(texts):
        print(WARNING.format(sentence=f.sentence, word=f.word, instead=WORD_ROWS[f.row][1]), file=sys.stderr)


NO_STEPS_WARNING = ('sprint: warning: question {n} {ask} has no steps; send it again with {lacks} '
                    'and "replaces": {{"round": {round}, "index": {index}}}')
LINE_BREAKS = {0x85: "\\u0085", 0x2028: "\\u2028", 0x2029: "\\u2029"}


def warn_no_steps(round_id: int, no_steps: object, round_: dict) -> None:
    """One stderr line per question the console's final answer says lacks steps (#2343); a bad member is ignored.

    The ask is printed JSON-quoted, with the line breaks JSON leaves literal (`LINE_BREAKS`) escaped too, so no line
    break in it splits the one line; an entry whose `lacks` is not one
    of `card_parts.LACKS` (the names `card_parts.lacking` gives, `steps` always first) is a bad member."""
    if not isinstance(no_steps, list):
        return
    asked = round_.get("questions")
    for entry in no_steps:
        if not (isinstance(entry, dict) and type(entry.get("index")) is int
                and entry.get("lacks") in card_parts.LACKS):
            continue
        index = entry["index"]
        question = asked[index] if isinstance(asked, list) and 0 <= index < len(asked) else None
        ask_text = question.get("question") if isinstance(question, dict) else None
        if not isinstance(ask_text, str):
            continue
        print(NO_STEPS_WARNING.format(n=index + 1, ask=json.dumps(ask_text, ensure_ascii=False).translate(LINE_BREAKS),
                                      lacks=", ".join(entry["lacks"]), round=round_id, index=index), file=sys.stderr)


class HookFailure(Exception):
    """A hook input or a console reply `sprint permit` cannot use; `str(error)` is the reason."""


class SandboxRequested(HookFailure):
    """A Bash prompt that asks to run outside the sandbox."""


class Unproven(HookFailure):
    """Whatever answered on the console's port did not sign its reply with the sprint's secret."""


def hook_command(text: str) -> tuple[str, str | None, str]:
    """The session id, tool call id (None when absent) and Bash command of a hook input, else `HookFailure`."""
    try:
        document = json.loads(text, object_pairs_hook=reject_duplicate_keys,
                              parse_constant=reject_nonfinite_literal)
    except ValueError as error:
        raise HookFailure(f"the hook input is not JSON: {error}") from error
    tool = document.get("tool_input") if isinstance(document, dict) else None
    session = document.get("session_id") if isinstance(document, dict) else None
    command = tool.get("command") if isinstance(tool, dict) else None
    call = document.get("tool_use_id") if isinstance(document, dict) else None
    if not isinstance(session, str) or not isinstance(command, str):
        raise HookFailure("the hook input has no session_id and tool_input.command")
    return session, call if isinstance(call, str) and call else None, command


def permit_reply(text: str) -> tuple[str | None, str]:
    """The decision and reason of the console's judge answer, else `HookFailure`."""
    try:
        reply = json.loads(text)
    except ValueError as error:
        raise HookFailure(f"the console's answer is not JSON: {error}") from error
    decision = reply.get("decision") if isinstance(reply, dict) else None
    reason = reply.get("reason") if isinstance(reply, dict) else None
    if (not isinstance(reply, dict) or "decision" not in reply
            or decision not in ("allow", "deny", None) or not isinstance(reason, str)):
        raise HookFailure("the console's answer is not a decision")
    return decision, reason


def action_reply(text: str, secret: str, sprint: str, nonce: str, digest: str) -> tuple[str | None, str]:
    """The decision and reason of the console's judge reply to the action request that carried `nonce`.

    A reply of another shape is `HookFailure`; one whose `mac` is not the console's HMAC under `secret`
    for this sprint, nonce, digest, decision and reason is `Unproven`, so no decision of whatever else
    answered is used."""
    try:
        reply = json.loads(text)
    except ValueError as error:
        raise HookFailure(f"the console's answer is not JSON: {error}") from error
    if not isinstance(reply, dict) or set(reply) != {"decision", "reason", "mac"}:
        raise HookFailure("the console's answer is not a decision")
    decision, reason, given = reply["decision"], reply["reason"], reply["mac"]
    if decision not in ("allow", "deny", None) or not isinstance(reason, str):
        raise HookFailure("the console's answer is not a decision")
    wanted = permit.action_reply_mac(secret, sprint, nonce, digest, decision, reason)
    if not isinstance(given, str) or not hmac.compare_digest(given.encode(), wanted.encode()):
        raise Unproven("the listener on the console's port did not sign its answer with the sprint's secret")
    return decision, reason


def run_action_permit(args: argparse.Namespace, session: str, call: str | None, command: str) -> int:
    """The signed request for a command `permit.mentions` rejects: prints a proven decision, else nothing."""
    try:
        if call is None:
            return 0
        sprint, secret = resolve_sprint(args), resolve_secret(args)
        digest = permit.command_digest(command)
        fields = {"sprint_id": sprint, "phase": "landed" if args.landed else "judge",
                  "session_id": session, "tool_use_id": call, "command_sha256": digest,
                  "nonce": secrets.token_hex(16)}
        sent = {**fields, "auth": permit.action_request_auth(secret, permit.signed_bytes(fields))}
        text = ask(args.port, "POST", service.PERMIT_PATH, json.dumps(sent).encode())
        if args.landed:
            return 0
        decision, reason = action_reply(text, secret, sprint, fields["nonce"], digest)
    except (HookFailure, Unreadable, Refused, UnicodeError):
        return 0
    if decision is not None:
        print(permit_line(decision, reason))
    return 0


def permit_line(decision: str, reason: str) -> str:
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": decision,
        "permissionDecisionReason": reason}})


def run_permit(args: argparse.Namespace) -> int:
    """The `sprint permit` hook: at most one printed line, always exit 0."""
    try:
        session, call, command = hook_command(sys.stdin.read())
        if not permit.mentions(command):
            return run_action_permit(args, session, call, command)
        if call is None:
            raise HookFailure("the hook input has no tool_use_id")
        body = json.dumps({"sprint_id": resolve_sprint(args), "secret": resolve_secret(args),
                           "phase": "landed" if args.landed else "judge", "session_id": session,
                           "tool_use_id": call, "command": command}).encode()
        text = ask(args.port, "POST", service.PERMIT_PATH, body)
        decision, reason = (None, "") if args.landed else permit_reply(text)
    except (HookFailure, Unreadable, Refused, UnicodeDecodeError) as error:
        if not args.landed:
            print(permit_line("deny", PERMIT_FAILED.format(
                reason=str(error).removeprefix("sprint: "))))
        return 0
    if decision is not None:
        print(permit_line(decision, reason))
    return 0


def prompt_hook(text: str) -> tuple[str, str, str | None, str | None]:
    """The session id, Bash command, description and cwd (None when absent or not a string) of a hook input.

    Anything else is `HookFailure`; a request to leave the sandbox is `SandboxRequested`."""
    try:
        document = json.loads(text, object_pairs_hook=reject_duplicate_keys,
                              parse_constant=reject_nonfinite_literal)
    except (ValueError, RecursionError) as error:
        raise HookFailure(f"the hook input is not JSON: {error}") from error
    if not isinstance(document, dict) or document.get("tool_name") != "Bash":
        raise HookFailure("the prompt is not for a Bash command")
    tool = document.get("tool_input")
    command = tool.get("command") if isinstance(tool, dict) else None
    session = document.get("session_id")
    if (not isinstance(command, str) or not 0 < len(command) <= prompt_card.MAX_COMMAND_CHARS
            or not isinstance(session, str) or not session):
        raise HookFailure("the hook input has no session_id and a usable tool_input.command")
    flag = tool.get("dangerouslyDisableSandbox")
    if not (flag is None or flag is False):
        raise SandboxRequested("the prompt asks to run outside the sandbox")
    description, cwd = tool.get("description"), document.get("cwd")
    return (session, command, description if isinstance(description, str) else None,
            cwd if isinstance(cwd, str) else None)


def prompt_reply(text: str, secret: str, sprint: str, nonce: str) -> tuple[int | None, str]:
    """The prompt number and state of the console's reply to the request that carried `nonce`.

    A reply of another shape is `HookFailure`; one whose `mac` is not the console's HMAC under `secret`
    for this sprint, nonce, prompt and state is `Unproven`, so no decision of whatever else answered is used."""
    try:
        reply = json.loads(text)
    except ValueError as error:
        raise HookFailure(f"the console's answer is not JSON: {error}") from error
    prompt = reply.get("prompt") if isinstance(reply, dict) else None
    state = reply.get("state") if isinstance(reply, dict) else None
    if (not isinstance(reply, dict) or set(reply) - {"mac"} != {"prompt", "state"}
            or not isinstance(state, str)
            or not (prompt is None or (type(prompt) is int and prompt >= 1))):
        raise HookFailure("the console's answer is not a prompt state")
    wanted = prompt_card.reply_mac(secret, sprint, nonce, prompt, state)
    given = reply.get("mac")
    if not isinstance(given, str) or not hmac.compare_digest(given.encode(), wanted.encode()):
        raise Unproven("the listener on the console's port did not sign its answer with the sprint's secret")
    return prompt, state


def ask_signed(port: int, sprint: str, secret: str, body: dict) -> tuple[int | None, str]:
    """The prompt number and state the console answers to `body`, sent with a fresh nonce and an `auth`.

    The secret itself is not sent.
    """
    fields = {**body, "nonce": secrets.token_hex(16)}
    sent = {**fields, "auth": prompt_card.request_auth(secret, prompt_card.signed_bytes(fields))}
    text = ask(port, "POST", prompt_card.ASK_PATH, json.dumps(sent).encode())
    return prompt_reply(text, secret, sprint, fields["nonce"])


def run_prompt(args: argparse.Namespace, *, clock: Callable[[], float] | None = None,
               sleep: Callable[[float], None] | None = None) -> int:
    """The `sprint permit --prompt` hook: one printed line, always exit 0."""
    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    refused = prompt_card.hook_output("deny", manager.REFUSAL)
    try:
        session, command, description, cwd = prompt_hook(sys.stdin.read())
        if own_reads.allowed(command, cwd, session, os.environ.get(manager.ROOT_ENV),
                             project_question_hook.transcript_dirs(os.environ), os.environ):
            print(prompt_card.hook_output("allow"))
            return 0
        sprint, secret = resolve_sprint(args), resolve_secret(args)
        body = {"sprint_id": sprint, "phase": "ask", "session_id": session, "command": command}
        if description is not None:
            body["description"] = description
        prompt, state = ask_signed(args.port, sprint, secret, body)
        if prompt is None and state == prompt_card.UNEXPLAINED:
            print(prompt_card.hook_output("deny", prompt_card.NO_REASON_TEXT))
            return 0
        if prompt is None:
            raise HookFailure("the console holds no card for this prompt")
    except SandboxRequested:
        print(prompt_card.hook_output("deny", prompt_card.SANDBOX_TEXT))
        return 0
    except (HookFailure, Unreadable, Refused, UnicodeDecodeError):
        print(refused)
        return 0

    def phase(name: str) -> str:
        """The state of the prompt after one `wait` or `close` request, "failed" when it did not answer."""
        try:
            sent = {"sprint_id": sprint, "phase": name, "session_id": session, "prompt": prompt}
            named, state = ask_signed(args.port, sprint, secret, sent)
        except Unproven:
            raise
        except (HookFailure, Refused):
            return "failed"
        return state if named == prompt else "failed"

    def printed(state: str) -> str | None:
        if state == prompt_card.ALLOWED:
            return prompt_card.hook_output("allow")
        if state == prompt_card.REFUSED:
            return prompt_card.hook_output("deny", prompt_card.OWNER_REFUSED_TEXT)
        if state == prompt_card.CLOSED:
            return prompt_card.hook_output("deny", prompt_card.EXPIRED_TEXT)
        if state == prompt_card.ENDED:
            return prompt_card.hook_output("deny", prompt_card.ENDED_TEXT)
        return None

    deadline = clock() + prompt_card.HOLD_SECONDS
    try:
        while clock() < deadline:
            line = printed(phase("wait"))
            if line is not None:
                print(line)
                return 0
            sleep(prompt_card.POLL_SECONDS)
        state = phase("close")
    except Unproven:
        print(refused)
        return 0
    print(printed(state) if state in (prompt_card.ALLOWED, prompt_card.REFUSED, prompt_card.ENDED)
          else prompt_card.hook_output("deny", prompt_card.EXPIRED_TEXT))
    return 0


def part_pictures(value: dict) -> list[dict]:
    """The members of a brief's or report's `pictures` list that name a `file`, in order."""
    listed = value.get("pictures")
    return [m for m in listed if isinstance(m, dict) and isinstance(m.get("file"), str)
            ] if isinstance(listed, list) else []


def with_part_ids(value: dict, ids: dict[int, str]) -> dict:
    """A copy of `value` in which each picture member (by `id()`) names its picture id, not its file."""
    def named(member):
        if id(member) not in ids:
            return member
        return {**{k: v for k, v in member.items() if k != "file"}, "picture": ids[id(member)]}
    if not isinstance(value.get("pictures"), list):
        return dict(value)
    return {**value, "pictures": [named(m) for m in value["pictures"]]}


def without_part_files(value: dict) -> dict:
    """A copy of `value` keeping only the picture members that already name a picture id."""
    if not isinstance(value.get("pictures"), list):
        return dict(value)
    return {**value, "pictures": [m for m in value["pictures"]
                                  if not (isinstance(m, dict) and isinstance(m.get("file"), str))]}


def send_part(args: argparse.Namespace, sprint: str, secret: str, what: str, value: dict) -> str:
    """Send a brief or a report (`what`), uploading each picture `file` first; the 200 answer text."""
    path = service.BRIEF_PATH if what == "brief" else service.REPORT_PATH
    members = part_pictures(value)
    if members:
        check = sprints.checked_brief if what == "brief" else sprints.checked_report
        named = with_part_ids(value, {id(m): "0" * 64 for m in members})
        try:
            check(named)
        except sprints.Refused as error:
            raise Refused(f"sprint: refused before sending: {error}") from error
        limit = service.MAX_BRIEF_BYTES if what == "brief" else service.MAX_REPORT_BYTES
        # An id is as long as its placeholder, so the whole request's size is known before an upload.
        if len(json.dumps({"sprint_id": sprint, "secret": secret, what: named}).encode()) > limit:
            raise Refused(f"sprint: refused before sending: the {what} is larger than {limit} bytes")
        check_header_secret(secret)
        files = [read_picture(Path(m["file"])) for m in members]
        # The console judges the named pictures and the sprint's state now, so a refusal leaves
        # nothing uploaded; the uploads are the first write.
        ask(args.port, "POST", path, json.dumps(
            {"sprint_id": sprint, "secret": secret, what: without_part_files(value),
             "dry_run": True}).encode())
        ids = {id(m): upload(args.port, sprint, secret, data) for m, data in zip(members, files)}
        value = with_part_ids(value, ids)
    body = json.dumps({"sprint_id": sprint, "secret": secret, what: value}).encode()
    return ask(args.port, "POST", path, body, check=CHECK_RECAP)


def send_brief(args: argparse.Namespace, sprint: str) -> str:
    secret = resolve_secret(args)
    brief = read_object(args.brief_file, "brief")
    text = send_part(args, sprint, secret, "brief", brief)
    try:
        return f"sprint: brief version {json.loads(text)['version']} sent"
    except (ValueError, KeyError, TypeError) as error:
        raise Refused(f"sprint: refused 200: unreadable answer: {error}") from error


def round_pictures(round_: dict) -> list[dict]:
    """The members of a round's `pictures` lists that name a `file`, in question then picture order."""
    questions = round_.get("questions")
    members: list[dict] = []
    for question in questions if isinstance(questions, list) else ():
        listed = question.get("pictures") if isinstance(question, dict) else None
        for member in listed if isinstance(listed, list) else ():
            if isinstance(member, dict) and isinstance(member.get("file"), str):
                members.append(member)
    return members


def with_ids(round_: dict, ids: dict[int, str]) -> dict:
    """A copy of `round_` in which each member (by `id()`) names its picture id, not its file."""
    def named(member):
        if id(member) not in ids:
            return member
        return {**{k: v for k, v in member.items() if k != "file"}, "picture": ids[id(member)]}
    return {**round_, "questions": [
        {**question, "pictures": [named(m) for m in question["pictures"]]}
        if isinstance(question, dict) and isinstance(question.get("pictures"), list) else question
        for question in round_["questions"]]}


def send_round(args: argparse.Namespace, sprint: str) -> str:
    secret = resolve_secret(args)
    round_ = look_card.checked_against_shoot(read_object(args.round_file, "round"), root=os.environ.get(manager.ROOT_ENV))
    members = round_pictures(round_)
    if members:
        named = with_ids(round_, {id(m): "0" * 64 for m in members})
        try:
            sprints.checked_round(named, after_only=True)  # `checked_against_shoot` read the after-only cards
        except sprints.Refused as error:
            raise Refused(f"sprint: refused before sending: {error}") from error
        # An id is as long as its placeholder, so the whole request's size is known before a file is read.
        if len(json.dumps({"sprint_id": sprint, "secret": secret, "round": named}).encode()
               ) > service.MAX_ASK_BYTES:
            raise Refused("sprint: refused before sending: the round is larger than "
                          f"{service.MAX_ASK_BYTES} bytes")
        check_header_secret(secret)
        files = [read_picture(Path(m["file"])) for m in members]
        # A picture's id is the sha256 of its bytes, so the console judges the whole round now, an
        # unchanged `replaces` included, and a refusal leaves nothing uploaded; the uploads are
        # the first write. An id is as long as the one it names, so the dry run, the larger of the
        # two bodies, is measured as sent: one id per distinct content, not per file.
        local = {id(m): hashlib.sha256(data).hexdigest() for m, data in zip(members, files)}
        dry_run = json.dumps(
            {"sprint_id": sprint, "secret": secret, "round": with_ids(round_, local),
             "dry_run": True, "uploading": sorted(set(local.values()))}).encode()
        if len(dry_run) > service.MAX_ASK_BYTES:
            raise Refused("sprint: refused before sending: the round is larger than "
                          f"{service.MAX_ASK_BYTES} bytes")
        ask(args.port, "POST", service.ASK_PATH, dry_run)
        ids = {id(m): upload(args.port, sprint, secret, data) for m, data in zip(members, files)}
        round_ = with_ids(round_, ids)
    body = json.dumps({"sprint_id": sprint, "secret": secret, "round": round_}).encode()
    text = ask(args.port, "POST", service.ASK_PATH, body, check=CHECK_AGAIN)
    try:
        answer = json.loads(text)
        sent, questions = answer["round"], answer["questions"]
        if any(type(n) is not int for n in (sent, questions)):
            raise TypeError("round and questions are not both integers")
    except (ValueError, KeyError, TypeError) as error:
        raise Refused(f"sprint: refused 200: unreadable answer: {error}") from error
    noun = "question" if questions == 1 else "questions"
    if answer.get("repeat") is True:
        return f"sprint: the console already had this round: round {sent}, {questions} {noun}"
    warn(round_texts(round_))
    warn_no_steps(sent, answer.get("no_steps"), round_)
    return f"sprint: round {sent} sent, {questions} {noun}"


def send_withdrawal(args: argparse.Namespace, sprint: str) -> str:
    secret = resolve_secret(args)
    body = json.dumps({"sprint_id": sprint, "secret": secret, "round": args.round,
                       "index": args.index}).encode()
    text = ask(args.port, "POST", service.WITHDRAW_QUESTION_PATH, body, check=CHECK_REFUSAL)
    try:
        answer = json.loads(text)
        round_, index = answer["round"], answer["index"]
        if any(type(n) is not int for n in (round_, index)):
            raise TypeError("round and index are not both integers")
    except (ValueError, KeyError, TypeError) as error:
        raise Refused(f"sprint: refused 200: unreadable answer: {error}") from error
    return f"sprint: round {round_} question {index} withdrawn"


def send_notice(args: argparse.Namespace, sprint: str) -> str:
    secret = resolve_secret(args)
    notice = read_object(args.notice_file, "notice")
    body = json.dumps({"sprint_id": sprint, "secret": secret, "notice": notice}).encode()
    text = ask(args.port, "POST", service.NOTICE_PATH, body, check=CHECK_AGAIN)
    posted = answered_notice(text)
    if repeat_answer(text) is not None:
        return f"sprint: the console already had this notice: notice {posted}"
    warn(notice_texts(notice))
    return f"sprint: notice {posted} posted"


def answered_notice(text: str) -> int:
    try:
        notice = json.loads(text)["notice"]
        if type(notice) is not int:
            raise TypeError("notice is not an integer")
    except (ValueError, KeyError, TypeError) as error:
        raise Refused(f"sprint: refused 200: unreadable answer: {error}") from error
    return notice


def send_live_fault(args: argparse.Namespace, sprint: str) -> str:
    secret = resolve_secret(args)
    fault = read_object(args.fault_file, "live fault")
    body = json.dumps({"sprint_id": sprint, "secret": secret, "fault": fault}).encode()
    text = ask(args.port, "POST", service.LIVE_FAULT_PATH, body, check=CHECK_RECAP)
    try:
        declared = json.loads(text)["fault"]
        if type(declared) is not int:
            raise TypeError("fault is not an integer")
    except (ValueError, KeyError, TypeError) as error:
        raise Refused(f"sprint: refused 200: unreadable answer: {error}") from error
    return f"sprint: live fault {declared} declared"


CHECK_PROBLEM = "a repeat of a report counts again, so look at `sprint inbox` before sending it twice"


def send_problem(args: argparse.Namespace, sprint: str) -> str:
    """Report one problem, or close one with `--closed` (ADR-console-139); the console checks every member."""
    given = [args.what, args.evidence]
    if args.closed is not None or args.problem_file is not None:
        if any(value is not None for value in given):
            raise Unreadable("sprint: problem: --closed and --problem-file take no --what or --evidence")
    if args.closed is not None:
        member = {"closed": args.closed}
    elif args.problem_file is not None:
        member = {"problem": read_object(args.problem_file, "problem")}
    else:
        if any(value is None for value in given):
            raise Unreadable("sprint: problem: --kind needs --what and --evidence")
        member = {"problem": {"kind": args.kind, "what": args.what, "evidence": args.evidence}}
    secret = resolve_secret(args)
    payload = {"sprint_id": sprint, "secret": secret, **member}
    try:  # UTF-8, not `\uXXXX` escapes: 2000 emoji are 8000 bytes, not 24000
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError:  # a lone surrogate has no UTF-8 form
        body = json.dumps(payload).encode()
    text = ask(args.port, "POST", service.PROBLEM_PATH, body, check=CHECK_PROBLEM)
    try:
        answer = json.loads(text)
        problem = answer["problem"]
        count = answer["count"] if args.closed is None else 0
        if type(problem) is not int or type(count) is not int:
            raise TypeError("problem and count are not integers")
    except (ValueError, KeyError, TypeError) as error:
        raise Refused(f"sprint: refused 200: unreadable answer: {error}") from error
    if args.closed is not None:
        return f"sprint: problem {problem} closed"
    return f"sprint: problem {problem} reported, count {count}"


def read_notices(args: argparse.Namespace, sprint: str) -> str:
    secret = resolve_secret(args)
    body = json.dumps({"sprint_id": sprint, "secret": secret}).encode()
    return ask(args.port, "POST", service.NOTICES_PATH, body, retry=True)


def send_notice_withdrawal(args: argparse.Namespace, sprint: str) -> str:
    secret = resolve_secret(args)
    body = json.dumps({"sprint_id": sprint, "secret": secret, "notice": args.notice}).encode()
    text = ask(args.port, "POST", service.WITHDRAW_NOTICE_PATH, body, check=CHECK_REFUSAL)
    return f"sprint: notice {answered_notice(text)} withdrawn"


def send_report(args: argparse.Namespace, sprint: str) -> str:
    secret = resolve_secret(args)
    report = read_object(args.report_file, "report")
    answer = repeat_answer(send_part(args, sprint, secret, "report", report))
    if answer is not None:
        return f"sprint: the console already had this report, stored at {answer.get('at')}"
    warn(report_texts(report))
    return "sprint: report sent"


def send_closing(args: argparse.Namespace, sprint: str) -> str:
    secret = resolve_secret(args)
    closing = read_object(args.closing_file, "closing report")
    body = json.dumps({"sprint_id": sprint, "secret": secret, "closing": closing}).encode()
    ask(args.port, "POST", service.CLOSE_PATH, body, check=CHECK_REFUSAL)
    return "sprint: closing report sent"


def read_notice_block(port: int, sprint: str, secret: str) -> str:
    """The open-notice block of the sprint's project, or `""` when no other sprint has a notice."""
    body = json.dumps({"sprint_id": sprint, "secret": secret}).encode()
    text = ask(port, "POST", service.NOTICES_PATH, body, retry=True)
    try:
        entries = json.loads(text)["notices"]
        if not isinstance(entries, list):
            raise TypeError("notices is not a list")
        return sprints.notice_block(entries, sprint, int(time.time() * 1000))
    except (ValueError, KeyError, TypeError) as error:
        raise Refused(f"sprint: refused 200: unreadable answer: {error}") from error


# The console before the route answers it 404 or 405 (its unknown-route answer).
OLD_CONSOLE_NO_PROBLEMS = ("sprint: refused 404:", "sprint: refused 405:")


def read_problem_block(port: int, sprint: str, secret: str) -> str:
    """The host's open-problem block for the sprint, or `""` for none or for a console from before the route (#2489)."""
    body = json.dumps({"sprint_id": sprint, "secret": secret}).encode()
    try:
        text = ask(port, "POST", service.PROBLEMS_PATH, body, retry=True)
    except Refused as error:
        if str(error).startswith(OLD_CONSOLE_NO_PROBLEMS):
            return ""
        raise
    try:
        entries = json.loads(text)["problems"]
        if not isinstance(entries, list):
            raise TypeError("problems is not a list")
        return problems.block(entries)
    except (ValueError, KeyError, TypeError) as error:
        raise Refused(f"sprint: refused 200: unreadable answer: {error}") from error


def with_block(line: str, block: str) -> str:
    return line if block == "" else f"{line}\n{block}"


CUT_TEXT = "sprint: inbox output was cut; nothing confirmed"
OLD_CONSOLE_TEXT = ("sprint: the console still runs the version before the confirm step, so nothing was read; "
                    "run `sprint inbox` again after the console restarts")
OLD_CONSOLE_REFUSAL = "sprint: refused 400: bad inbox"


def inbox_whole(args: argparse.Namespace, sprint: str) -> tuple[str, list[int]]:
    """The whole inbox output (JSON line, notice block, problem block, count line) and the ids of its messages."""
    secret = resolve_secret(args)
    block = "\n".join(part for part in (read_notice_block(args.port, sprint, secret),
                                        read_problem_block(args.port, sprint, secret)) if part)
    body = json.dumps({"sprint_id": sprint, "secret": secret, "confirms": True}).encode()
    try:
        line = ask(args.port, "POST", service.INBOX_PATH, body)
    except Refused as error:
        # Only a console from before #2462 answers its own well-formed confirming fetch with 400 `bad inbox`; it
        # would mark the messages read at an unconfirmed fetch, so the command sends nothing more (#2496).
        if str(error) == OLD_CONSOLE_REFUSAL:
            raise Refused(OLD_CONSOLE_TEXT) from error
        raise
    try:
        messages = json.loads(line)["messages"]
        ids = [message["id"] for message in messages]
        if any(type(item) is not int for item in ids):
            raise TypeError("a message id is not an integer")
    except (ValueError, KeyError, TypeError) as error:
        raise Refused(f"sprint: refused 200: unreadable answer: {error}") from error
    end = f"sprint: {len(messages)} messages, end of inbox"
    return f"{with_block(line, block)}\n{end}\n", ids


def read_inbox(args: argparse.Namespace, sprint: str) -> int:
    """Print the inbox whole, flush, and only then confirm its last id; a cut write confirms nothing (#2462)."""
    text, ids = inbox_whole(args, sprint)
    try:
        sys.stdout.write(text)
        sys.stdout.flush()
    except OSError:
        print(CUT_TEXT, file=sys.stderr)
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError):
            pass  # a stdout with no descriptor has no exit flush to fail
        return 1
    if ids:
        body = json.dumps({"sprint_id": sprint, "secret": resolve_secret(args), "through": ids[-1],
                           "covers": ids}).encode()
        ask(args.port, "POST", service.INBOX_CONFIRM_PATH, body)
    return 0


def read_status(args: argparse.Namespace, sprint: str) -> str:
    line = ask(args.port, "GET", f"{service.STATUS_PATH}?sprint_id={sprint}", retry=True)
    try:
        decision = json.loads(line)["decision"]
    except (ValueError, KeyError, TypeError) as error:
        raise Refused(f"sprint: refused 200: unreadable answer: {error}") from error
    if decision == "withdrawn":
        return line
    if args.secret_file is not None:
        secret = read_secret(args.secret_file)
    elif args.sprint is None and manager.SECRET_ENV in os.environ:
        secret = os.environ[manager.SECRET_ENV].removesuffix("\n")
    else:
        return line
    return with_block(line, read_notice_block(args.port, sprint, secret))


def read_recap(args: argparse.Namespace, sprint: str) -> str:
    secret = resolve_secret(args)
    body = json.dumps({"sprint_id": sprint, "secret": secret}).encode()
    return ask(args.port, "POST", service.RECAP_PATH, body, retry=True)


def send_reply(args: argparse.Namespace, sprint: str) -> str:
    secret = resolve_secret(args)
    reply = read_text(args.reply_file)
    body = json.dumps({"sprint_id": sprint, "secret": secret, "message": args.message,
                       "reply": reply}).encode()
    answer = repeat_answer(ask(args.port, "POST", service.MESSAGE_REPLY_PATH, body, check=CHECK_AGAIN))
    if answer is not None:
        return (f"sprint: the console already had this reply to message {args.message}, "
                f"stored at {answer.get('at')}")
    return f"sprint: reply to message {args.message} sent"


def now() -> float:
    """The clock `sprint limits` reads the sprint's and the deliveries' ages against (a seam for tests)."""
    return time.time()


def read_limits(args: argparse.Namespace, sprint: str) -> str:
    """The lines of `limits.limits_lines` and the console's answer time: the console's published view and the host's slot
    state, which is read only through `build_slot.read_slots`."""
    started = time.monotonic()
    text = ask(args.port, "GET", service.STATE_PATH)
    took = round((time.monotonic() - started) * 1000)
    try:
        lines = limits.limits_lines(json.loads(text), sprint, now(), build_slot.read_slots())
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise Refused(f"sprint: refused 200: unreadable answer: {error}") from error
    if lines is None:
        raise Refused(UNLISTED)
    return "\n".join([*lines, f"console answered in {took} ms"])


def check_header_secret(secret: str) -> None:
    if not (secret.isascii() and secret.isprintable()):
        # A header cannot carry a newline or a non-ASCII character; naming the value would print it.
        raise Unreadable("sprint: the secret is not printable ASCII, so it cannot go in a header: "
                         "no request sent")


def read_picture(path: Path) -> bytes:
    try:
        data = path.read_bytes()
    except OSError as error:
        raise Unreadable(f"sprint: cannot read {path}: {error}") from error
    if len(data) > service.MAX_PICTURE_BYTES:
        raise Unreadable(f"sprint: cannot send {path}: it is larger than 2 MiB")
    return data


def upload(port: int, sprint: str, secret: str, data: bytes) -> str:
    """Send one picture's bytes and return its id; the secret is checked as a header value."""
    check_header_secret(secret)
    text = ask(port, "POST", service.PICTURE_PATH, data,
               {"Content-Type": "image/png", service.SPRINT_HEADER: sprint,
                service.SECRET_HEADER: secret}, check=CHECK_AGAIN)
    try:
        picture = json.loads(text)["picture"]
        if not isinstance(picture, str) or PICTURE_ID.fullmatch(picture) is None:
            raise ValueError(f"{picture!r} is not a picture id (64 lowercase hex characters)")
    except (ValueError, KeyError, TypeError) as error:
        raise Refused(f"sprint: refused 200: unreadable answer: {error}") from error
    return picture


def send_picture(args: argparse.Namespace, sprint: str) -> str:
    secret = resolve_secret(args)
    check_header_secret(secret)
    return upload(args.port, sprint, secret, read_picture(args.file))


def main(argv: list[str] | None = None) -> int:
    try:
        return run(argv)
    finally:
        close_connections()


def run(argv: list[str] | None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "contract":
        sys.stdout.write(CONTRACT.read_text(encoding="utf-8"))
        return 0
    if args.command == "permit":
        return run_prompt(args) if args.prompt else run_permit(args)
    try:
        sprint = resolve_sprint(args)
        if args.command == "brief":
            line = send_brief(args, sprint)
        elif args.command == "report":
            line = send_report(args, sprint)
        elif args.command == "ask":
            line = send_round(args, sprint)
        elif args.command == "withdraw-question":
            line = send_withdrawal(args, sprint)
        elif args.command == "notice":
            line = send_notice(args, sprint)
        elif args.command == "notices":
            line = read_notices(args, sprint)
        elif args.command == "withdraw-notice":
            line = send_notice_withdrawal(args, sprint)
        elif args.command == "live-fault":
            line = send_live_fault(args, sprint)
        elif args.command == "problem":
            line = send_problem(args, sprint)
        elif args.command == "close":
            line = send_closing(args, sprint)
        elif args.command == "inbox":
            return read_inbox(args, sprint)
        elif args.command == "recap":
            line = read_recap(args, sprint)
        elif args.command == "reply":
            line = send_reply(args, sprint)
        elif args.command == "picture":
            line = send_picture(args, sprint)
        elif args.command == "limits":
            line = read_limits(args, sprint)
        else:
            line = read_status(args, sprint)
    except Unreadable as error:
        print(error, file=sys.stderr)
        return 2
    except Refused as error:
        print(error, file=sys.stderr)
        return 1
    print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
