"""The console's loopback service: the log-derived view and the desk page over HTTP.

The service binds `127.0.0.1` on one port (`DEFAULT_PORT`) and nothing else; no parameter names a bind address:
`host_name` (default `signin_run.default_host()`) is only the name the owner's view shows as `host`. `Host` must be
`127.0.0.1:<port>` or `localhost:<port>` for the bound port, else the answer is `403` `text/plain` `loopback only`.

Before the `Host` check and before any interim `100 Continue`, on every route and method of the
owner port, the lookup (`peer_reader`, default `peer.reader_for(sys.platform)`) must find a process
of `owner_uid` (default the service's own effective uid) holding the connection's client end and no
holder of another uid, else the answer is `403` `text/plain` `peer.NOT_OWNER_TEXT` or
`peer.UNREADABLE_TEXT`, `Connection: close`, with nothing read, appended or published, and one
stderr line `console: peer_refused <other_user|not_found|unreadable>` (ADR-console-076). A lookup
that reads `unreadable` or `not_found` is made once more, at once, as a whole try (slot, reader call, an exception read as
none); `other_user` and an admission are final after the first try, and a first try that fails writes no line, so the answer
and the one stderr line name the last try's kind. There is one lookup (at most two tries) per connection, and at most
`PEER_LOOKUPS` lookups run at once: a try that finds no free slot reads `unreadable` (fail closed) rather than queued. The guest door is not judged by this rule; it has its own (below). A request line or header block the
inherited parser refuses as malformed is answered `400` before this check; it is not a route of the port and carries nothing of the console.

Slow calls (#2473, `request_timing`): a manager route (`MANAGER_WRITES`: brief, report, close, inbox, inbox-confirm, message-reply,
ask, withdraw-question, notice, notices, withdraw-notice, live-fault, problem, problems, permit, permission-prompt, picture and recap) records, for the one request, the
seconds its endpoint method waited for `_ingest`, the seconds it held it, and the seconds the caller check (`_owner_peer`) took.
When the whole request took over 2 s it writes one stderr line `console: slow_request <path> wait=<s> held=<s> peer=<s>`.
The seconds are read from the service's `request_clock` (default `time.monotonic`, injected like `clock` and `monotonic`),
which `do_POST` hands to `request_timing.begin` and `_owner_peer` measures with, so a test steps the clock it passes.
`_publish(cause=...)` marks the page stale under a cause, and a pass counts each rebuild and its seconds in an in-memory tally per cause (`write` by default, the poll
step's own name for a poll step, `hook` for a hook, `permit` for a judged permit), lost on restart, and a rebuild over 1 s
writes `console: slow_rebuild <cause> <s>`. Neither line is persisted.

Reads (#2473, ADR-console-121): `recap`, `list_notices`, `list_problems` and `read_inbox` take no `_ingest`. They read `_reads` once, an
immutable snapshot of `_sprints`, `_owner_notices` and `_problems` that every fold replaces after replacing both (never changed in
place, memory only), and check the secret against it by `_manager_sprint`'s rule. `read_inbox` takes today's locked path
only when that snapshot shows unread messages. `retain()` re-folds neither mapping, so it replaces no snapshot.

Rebuilds (#2473, ADR-console-121; #2537, ADR-console-125): `_publish` only marks the view stale (the first cause since the last plan,
the guests ORed in, `due` forcing) and counts the mark in `_marked`. `_ingest` is `_IngestLock`: its release, with the view
stale and no pass pending, hands the passes to `rebuild_dispatch`. The default starts one daemon thread named `REBUILD_THREAD`
(`console-rebuild`) at a time, which keeps passing while the view is stale, so a write answers once its rows are stored and
folded. A pass starts at once when none has run yet or the last one ended `rebuild_interval` (`REBUILD_INTERVAL_SECONDS`, 1.5 s)
ago on `monotonic` (`_last_pass_end`, set when a pass ends drawn, skipped or failed, ADR-console-126), else it waits out the rest through `rebuild_wait` (default `_stop.wait`). After the stop the dispatch runs
the pass on the releasing thread, the thread skips the wait and drains every stale mark, and `close` joins it before the log
closes. A pass is claimed only while the view is stale and a reader is connected (`open_reader` and `close_reader`
around each owner and guest `/api/stream`) or a call asked for one (`need_view`, used by `GET /api/state`, a guest state read, a
stream before its first frame and `cancel_registration`, which waits for `_drawn` to reach the marks counted at the ask; the owner's
state read and stream wait only for `_owner_marked`, the writes the owner's served bytes do not draw between passes, #2818, ADR-console-143); with
neither, stored changes, hooks and poll rounds (their forced `due` marks too) only mark the view stale (ADR-console-126). The pass
plans under `_ingest`, releases it, derives and encodes from the unpickled key, and publishes under `_published`, setting `_drawn`
to the writes it covers; no derive runs inside `_ingest` (ADR-console-126): a key that cannot be pickled is replaced by a
`copy.deepcopy` of the derive arguments taken under the lock, and a derive runs under the lock only when both fail. The key is pickled
without `fast`, whose C pickler fails with a `KeyError` at the live sprints' frozensets (ADR-console-126). A pass is skipped when the
arguments of its `derive_view` calls (the owner's and the guests'), read at the real clock before `_due_ms` (no clock-held input has flipped, so one plan serves, #2794) and at the last rebuild's after it, equal the last rebuild's; the
service keeps only the 32-byte SHA-256 digest of the last key and its clock between passes (`_last_rebuild`), and the skip compares
digests; it derives, encodes, bumps and counts nothing. A pass records one plan's key and the signature read before that plan, never one read after it (#2805). Before anything is planned the pass compares a cheap signature (ADR-console-130):
`guests`, whether a guest server stands and each attribute of `VIEW_INPUTS` (what `_plan` and `_view_inputs` read; the clock is not one),
each by identity and then by equality against the last pass's, pinned beside `_last_rebuild` as `_last_signature` (a deep copy for an
`IN_PLACE_INPUTS` member, which the service changes in place). An equal signature on a mark that is not forced draws the writes with no
`_view_inputs`, `_input_key` or derive; a differing one runs the plan, the key compare and the derive as above. `_capacity` is compared
through `capacity.figures` (`QUIET_PROJECTIONS`, ADR-console-132): a reading equal in its figures to the account's last, apart from its time
(`at`) and session, is an equal member, so it asks for no pass (its `seq` counts through its rank against the other readings and the
`account_seq` of `_signins`, so a reading that falls on the other side of a sign-in boundary differs); the skip it makes re-pins only
`_capacity` and `_last_listed` of the signature, and the floor's
pass (below) draws the new time, so the age on the page is at most a floor plus one poll round old. A change in any figure differs at once.
`verify_signature` (on in `console_test_support`) also computes the key on an equal signature, with `_capacity` as the last drawn pass held
it (`_drawn_capacity`, which the quiet compare does not move) and `_last_listed` likewise (`_drawn_last_listed`, its pinned copy; a listing's time alone asks for no pass), and raises `SignatureMissed` when it differs. The clock forces no
pass (ADR-console-131): each pass that plans keeps `_due_ms`, the earliest instant a clock comparison of its plan or its derives flips (the
`clock_due` collector), and `poll_due` ends each `_poll_loop` round with a forced mark (cause `due`, never skipped, the signature compare
bypassed) only once the clock has reached it; a round before it marks nothing, so an idle host with a reader draws no pass by the clock
alone. `_due_ms` also holds the floor, `FULL_PASS_FLOOR_SECONDS` (60) after the plan's clock, so a pass the signature compare would
skip for good still runs in full within a floor plus one poll round of the last pass that planned, whatever an input the compare
misses did. A failed pass (`_abandon_pass`) and an account-numbers write that did not land (`_keep_numbers`) set a retry instant one
`session_poll_seconds` on, which the same round marks: each keeps a home and never spins. A restart builds the first view and sets a fresh
instant. `poll_pass_counts`, the last `_poll_loop` step, writes one `console: passes <hour> skipped <n> run <n> by <name>=<n>,... quiet capacity=<n> last_listed=<n> both=<n> writes <n> median <s> worst <s> peer unreadable=<n> not_found=<n> other_user=<n> rescued=<n> held <bytes> cpu process=<s> inside=<s> plan=<s> draw=<s> write=<s> rest=<s> reads=<n> at_bound=<n> read_cpu=<s>` line to
stderr when the UTC hour the counts began in has ended, then resets them (#2647): skipped is a write drawn with no derive, on a signature or key
match; run is a pass that planned and derived, published or failed. Each run pass is counted under the name of what asked for it (#2667),
the first of: `first` (no pass has planned in this process), `unkeyed` (the last pass left no signature), the first member of the signature
that differs from the last pass's (`guests`, `guest_server` or an attribute of `VIEW_INPUTS` without its leading underscore), then the term of
the forced mark: `floor`, `clock` or `retry` (`_due_term`, set with `_due_ms` from the earliest instant, a clock or a retry winning a tie with
the floor; a failed pass's re-force is `retry`). The names follow `by`, most frequent first and ties by name, or `by -` when no pass ran.
`quiet` follows it (#2701): of the skipped passes, those a quiet member (`capacity` or `last_listed`) differed raw on and no other member did.
Each member's count is the passes it would have asked for alone; `both` holds the shared ones, which neither asked for alone; the three
add up to the passes the quiet compare saved. A pass that runs because another input asked for it is counted in none of the three.
Each write to the desk made while a reader is connected is timed from its answer to the pass that draws or skips it, read on `request_clock`
(`note_write_answered`, `_resolve_writes`): the count, median and worst of the hour's follow `writes` with two decimals (`writes 0 median - worst -`
when none); a write whose pass failed waits for the retry's, and one still unresolved when the last reader leaves is not timed (#2667).
The size of the held copy follows `held`, in bytes: read once an hour under `_ingest` (`_held_bytes`), the deep size of the members of the pinned
signature that are not the live object, leaving out whatever the live inputs reach; 0 with no signature (#2667).
The `cpu` fields follow `held` (#2712), each in seconds with two decimals: `process` is the process's processor time (`process_cpu_clock`,
default `time.process_time`) since the counts began; `inside` is the processor time of each thread that ran a pass, read on its own
`thread_cpu_clock` (default `time.thread_time`) from the start of `_rebuild_pass` to its end, skipped, run or failed, so it leaves out the
HTTP handlers and the poll loop. `inside` is split into `plan` (the `_ingest` block of the pass, less a derive run under it when the key
cannot be pickled and the copy fails), `draw` (each `derive_view`, with the guest `scrub`, `mark_steer` and `picture_ids`) and `write`
(each `encode_view`); `rest` is `inside` less the three: the unpickle, the due compute, `_publish_derived` and `_resolve_writes`.
`process_time` counts this process's threads only, not its children. The totals and the baseline are in memory and reset with the counts.
The state reads follow `rest` (#2712): `reads` counts the `/api/state` answers of the owner and guest doors, `at_bound` those whose wait for the
pass (`need_view`) reached `state_wait`, and `read_cpu` is their processor time on the handler thread's `thread_cpu_clock`, from the start of
the request (the owner's peer check included) to the end of its answer, noted by `note_state_read`.
A second line follows the first at the same moment (#2723), `console: passes_cpu <hour> draw <part>=<s>,...,rest=<s> plan <step>=<s>,...,rest=<s> outside <part>=<s>,...,rest=<s> meter <s> timings <n>`,
and covers the same hour: `cpu_meter` (`cpu_parts.Meter`, on `thread_cpu_clock`) keeps the seconds each named part spent, and `poll_pass_counts`
takes and clears it with the counts, under `_pass_counts_lock`. `_rebuild_pass` runs as an `inside` frame, so what a pass run inline spends is
counted in no part of the thread that ran it. `draw` names the parts of drawing, largest first and ties by name, each `<name>=<s>`: the sections
`derive_view` laps (`held_checks`, `progress`, `cards`, `engine_lines`, `entries`, `lanes`, `host_time`, `statement`) and `guest`, the guest `scrub`,
`mark_steer` and `picture_ids`; its `rest` is the first line's `draw` less them. `plan` names the steps of planning, each timed by `_planned`:
`signature` (`_input_signature`), `compare` (`_same_signature`, `_check_signature`, `_same_member` and the digest compare), `plan` (each `_plan`,
its pickled key included, the one `_check_signature` makes too) and `copy` (`_pin_signature`, `_repin_quiet` and the deep copy snapshot); its
`rest` is the first line's `plan` less them, and a derive run under the lock is in neither. A group with no parts reads `-`, or its `rest` alone when its figure is not zero. `meter` is the processor
seconds the measuring itself cost and `timings` the parts and laps it timed, so the cost per pass is `meter` over `skipped` plus `run`.
`outside` names what the threads spend outside the passes, each charging itself on its own `thread_cpu_clock` (a thread cannot read another's
processor clock on darwin): `_poll_round` (the body of `_poll_loop`) runs each step of `POLLS` as a part named by its label (`session_poll`,
`engine_poll`, ..., `due_poll`), and the loops charge one part each, `spend` (`_spend_step`), `presence`, `tracker`, `activation`, `adoption`,
`movement`, `suite_time`, `retention`, `digest`, `probe`, `signin`, `serve` and `watch`. The owner's door charges `door_get` and `door_post` and the
guest door `guest_door`, per request; `_owner_peer` charges `peer`, nested in the door's part, so the door's own seconds leave it out. A stream is
charged by each write (`_write_stream`), so its seconds land in the hour they were spent, and its handshake and first draw wait likewise. A pass run
inline in any of these is an `inside` frame, so it is counted in no part here; `rest` is the process seconds less `inside` less the named parts, so a
thread that charges nothing (the accept loops, garbage collection, the guest admission before a stream) is in it.
The first line is unchanged and nothing is written per pass. The meter's state is in memory, so a restart starts it empty.
A third line follows at the same moment (#2778), `console: plan_cpu <hour> gather=<s> pack=<s> first=<s>/<n> second=<s>/<n> drew=<n> first_key=<n> signature=<n> meter <s> timings <n>`
(it starts `console: plan_cpu`, so a filter on `console: passes` still sees two lines): `_plan`, given a `key`, reads `thread_cpu_clock` directly
(beside `cpu_meter`, so the second line is unchanged) and a per-pass `request_timing.PlanTally`, opened by `_planning` under `_ingest`, takes the
seconds from entry to just before `_input_key` as `gather` and the `_input_key` call as `pack`; `_planning` commits it with the plan figure through
`_add_cpu` into an hourly tally that `poll_pass_counts` takes and clears under `_pass_counts_lock`. `_run_pass` also notes each pass's ending in it:
`signature`, `first_key`, or `drew` once the pass has published (counted straight into the hour, so a failed pass is none and a draw spanning
the hour is in the hour it ends in). A pass before `_due_ms` makes one plan, at the real clock (#2794), so `first=` reads 0.00/0 and `first_key=` 0: a pass that ends
at that plan's key being the last drawing's is charged to `second=` and counted under no ending (it is `skipped` in the first line); only a pass the poll round has not
yet marked due plans first, at the last drawing's clock. In memory only, lost on restart.
One more line is written once per start, at two minutes or at close: `agent_tools.console.start_cost` (#2728).
The counts live in memory, so a restart starts a new count and the first line after a start covers a partial hour. A due pass, like any, runs only while a pass is
claimed, that is while a reader is connected or a call asked for one. Every wait for the drawn page is bounded and says when its bound passes
(`console: view_wait_expired <seconds>` on stderr): a state read waits for the pass it asked for at most `state_wait` (`STATE_WAIT_SECONDS`,
3 s) and then answers from the published view, a stream's first frame does the same after `view_wait` (`VIEW_WAIT_SECONDS`, 10 s), and
`cancel_registration` is refused as `VIEW_NOT_DRAWN` after it.

Caller check once per command (#2473): a 200 answer to a manager route (`MANAGER_ROUTES`) or to `GET /api/sprint-status`
carries `Keep-Alive: timeout=5` and leaves the connection open for `MANAGER_IDLE_SECONDS`, so the next call of the same
`sprint` run over it skips `_owner_peer`'s lookup (the verdict lives on the connection, nothing is persisted). A refusal
still answers `Connection: close`, and a connection idle past the timeout is closed by the handler.

Routes (every response carries `Cache-Control: no-store`, except a picture read's 200, which
carries `Cache-Control: private`, and `X-Content-Type-Options: nosniff`, and every one but the
stream `Content-Length`):

    GET /           200 text/html; charset=utf-8, Home (`HOME_PAGE`: the page with its layout meta set to `home`), with `Content-Security-Policy: CSP`
    GET /work       200 text/html; charset=utf-8, today's page (`PAGE`, its layout meta `desk`, ADR-console-145), with `Content-Security-Policy: CSP`
    GET /projects   200 text/html; charset=utf-8, Home's file again (`HOME_PAGE`), the all-projects list's address (ADR-console-147), with `Content-Security-Policy: CSP`; the guest door serves its own `GUEST_HOME_PAGE` here (ADR-console-152)
    GET /project/<id> 200 text/html; charset=utf-8, Home's file again, one project's view; `<id>` is the project id URL-encoded and is never decoded here, with `Content-Security-Policy: CSP`
    GET /spend      200 text/html; charset=utf-8, the Spend page, with `Content-Security-Policy: CSP`
    GET /api/state  200 application/json, the encoded view (see `view.py`)
    GET /api/stream 200 text/event-stream; charset=utf-8, the update stream (below)
    POST /api/hooks 204, no body, a Claude Code hook's input (below)
    POST /api/readings 204, no body, the cache proxy's limit reading (below)
    POST /api/looked 204, no body, the page records that the owner looked (below)
    POST /api/answer 204, a JSON body, the page sends the owner's choice (below)
    POST /api/check-answer 204, a JSON body, the page answers one verification prompt (below)
    POST /api/check-accept-all 204, a JSON body, the page accepts the viewer's members of a daily card (below)
    POST /api/goal  204, a JSON body, the page states a goal (below)
    POST /api/withdraw 204, a JSON body, the page withdraws a goal (below)
    POST /api/exclusion 204, a JSON body, the page excludes or includes a profile (below)
    POST /api/pin   204, a JSON body, the page pins or unpins a profile (below)
    POST /api/approve 204, a JSON body, the page approves a brief (below)
    POST /api/reply 204, a JSON body, the page asks a brief for changes (below)
    POST /api/retry-manager 204, a JSON body, the page starts a sprint's manager again or moves it (below)
    POST /api/stop-copy 204, a JSON body, the owner's page stops a sprint's second manager the console could not stop (below)
    POST /api/message 204, a JSON body, the page sends the owner's message to a sprint (below)
    POST /api/stop  204, a JSON body, the page stops a sprint (below)
    POST /api/register-project 204, a JSON body, the page names a repository to adopt (below)
    POST /api/plan-answer 204, a JSON body, the page answers one question of the adoption plan (below)
    POST /api/plan-approve 204, a JSON body, the page approves a ready adoption plan (below)
    POST /api/adoption-merge 204, a JSON body, the page merges an adoption's pull request at its recorded head (below)
    POST /api/release-card 200 application/json, the lead posts a release candidate's card (below)
    POST /api/release-answer 204, a JSON body, the page approves or declines a release card (below)
    POST /api/plan-defer 204, a JSON body, the page answers Not now to an adoption's apply card (below)
    POST /api/register-confirm 204, a JSON body, the page answers the Register card of an adopted repository (below)
    POST /api/trust-check 204, a JSON body, the page answers a Check again card of a failed folder trust (below)
    POST /api/register-cancel 204, a JSON body, the page cancels a registration that was not applied yet (below)
    POST /api/project-question 204, a JSON body, the page asks a read-only question about a project (below)
    POST /api/project-question-delete 204, a JSON body, the page deletes a question thread (below)
    POST /api/brief 200 application/json, a manager sends a sprint's brief (below)
    POST /api/report 200 application/json, a manager sends a sprint's report (below)
    POST /api/close 200 application/json, a manager sends a sprint's closing report (below)
    POST /api/inbox 200 application/json, a manager reads a sprint's unread messages (below)
    POST /api/message-reply 200 application/json, a manager answers one message (below)
    POST /api/ask   200 application/json, a manager sends a round of questions (below)
    POST /api/withdraw-question 200 application/json, a manager takes back one open question (below)
    POST /api/notice 200 application/json, a manager posts one notice for its project (below)
    POST /api/notices 200 application/json, a manager lists its project's open notices (below)
    POST /api/withdraw-notice 200 application/json, a manager takes back one of its notices (below)
    POST /api/live-fault 200 application/json, a manager declares an issue a fault live in production (below)
    POST /api/live-fault-withdraw 204, a JSON body, the page withdraws a live fault (below)
    POST /api/problem 200 application/json, a manager reports or closes one problem (below)
    POST /api/problems 200 application/json, a manager reads the open problems it should see (below)
    POST /api/permit 200 application/json, the console judges a manager's merge, rerun or approved action (below)
    POST /api/permission-prompt 200 application/json, a manager's hook holds one Bash prompt on the console (below)
    POST /api/permission-answer 204, a JSON body, the page allows or refuses a manager's held prompt (below)
    POST /api/host-alerts-save, /api/host-alerts-switch, /api/host-alerts-chats and /api/host-alerts-test
                    204 or 200 application/json, the page sets up the Telegram alerts (below)
    POST /api/picture 200 application/json, a manager sends one PNG picture (below)
    POST /api/round-answer 204, a JSON body, the page answers one question (below)
    POST /api/recap 200 application/json, a manager reads what it needs to pick a sprint up (below)
    GET /api/sprint-status?sprint_id=<id> 200 application/json, what became of a brief (below)
    GET /api/picture/<id> 200 image/png, the page reads a stored picture (below)
    GET /api/profile[?all_out=1] 200 application/json, the profile a new session should use (below)
    GET /api/excluded 200 application/json, the profiles the owner excluded (below)
    GET /api/whoami 200 application/json, what the guest port received (guest port only; 404 on the owner's port)
    anything else   404
    other methods   405 with `Allow: GET` (`Allow: POST` on `/api/hooks`, `/api/readings`,
                    `/api/looked`, `/api/answer`, `/api/check-answer`, `/api/goal`, `/api/withdraw`,
                    `/api/approve`, `/api/reply`, `/api/retry-manager`, `/api/message`, `/api/stop`, `/api/stop-copy`, `/api/exclusion`, `/api/pin`, `/api/brief`, `/api/report`,
                    `/api/close`, `/api/inbox`, `/api/message-reply`, `/api/recap`, `/api/ask`, `/api/withdraw-question`, `/api/notice`, `/api/notices`, `/api/withdraw-notice`, `/api/live-fault`, `/api/problem`, `/api/problems`, `/api/permit`,
                    `/api/picture`, `/api/release-card`, `/api/release-answer`, `/api/permission-prompt`,
                    `/api/permission-answer`, `/api/host-alerts-save`, `/api/host-alerts-switch`, `/api/host-alerts-chats`, `/api/host-alerts-test` and `/api/round-answer`;
                    `Allow: GET` on `/api/picture/<id>`)

Guest door (#1237, ADR-console-066, #1299, ADR-console-077). With `guest_socket` (`console
--guest-socket PATH`, absolute) the service binds a Unix socket at PATH (`GuestServer`), served by
`GuestHandler` on its own thread, for Tailscale Serve to proxy to as `unix:PATH`; without it there
is no second server, no `guest-token` file and `guest_socket` is None. The service binds exactly two
listeners, the owner's TCP port and this socket. At start the console state folder, when the console
creates it, is mode 0700, the socket's folder is made mode 0700 (an existing one is tightened) and the
socket is chmod 0600 at once after the bind, both the owner's; a folder that is a symlink, not a
directory or not the owner's, or a non-socket file at PATH, is a `GuestSocketError` and the console
does not start. A socket file at PATH is removed only when a connect to it is refused (a stale file); a
connect that succeeds is `GuestSocketError` with `errno.EADDRINUSE` and leaves the running console's
file alone; any other connect error is a `GuestSocketError` and leaves the file. A path that is not
absolute is a `GuestSocketError` (`EINVAL`) before the console touches the file system or binds the
owner's port. The stale-file probe, the bind and the listen run under an exclusive `flock` on
`<socket>.lock` in the folder, so a second console never finds the first bound but not yet
listening and unlinks its file; `close` takes the same lock around its inode check and unlink, so a
console stopping never unlinks the socket of one starting at the same path. A folder that holds an
ACL allow entry (`guest_acl_reader`, default `guest.acl_reader_for(sys.platform)`; macOS only) is a
`GuestSocketError` (`EPERM`). `close` and a failed construction remove the socket file this console bound (the same device and inode) and nothing else.
Every guest connection is judged in `verify_request` before a byte is read: `guest.door_refusal` on
the `os.lstat` of the folder and the socket (any bit beyond 0700 or 0600, or not the owner's, refuses),
the socket path still naming the file this console bound (same device and inode, else the listener
is not the one the path names and the connection is refused as `door_wider`), no ACL allow entry on
the folder or the socket (a reader that raises counts as one), then the peer's uid (`guest_peer_reader`, default `peer.unix_reader_for(sys.platform)`; `peer.unix_refusal`
admits only root and `owner_uid`; an absent or failing reader refuses as `unreadable`). A refusal closes
the connection with no answer, appends nothing, records no reading and prints one stderr line `console:
guest_refused <door_wider|not_permitted|unreadable>`. A guest request is admitted by
`guest.admit` in this order, each refusal `403` `text/plain`, one line, `Connection: close`, with
nothing appended (the one thing a guest-door request may publish is the reading below): sharing
off, then a tailnet name this console cannot read (`guest.NAME_UNREAD_TEXT`: the name is read from
this host's Tailscale, ADR-console-078), a `Host` that is not exactly one `localhost` or an `X-Forwarded-Host` that is not exactly one and the read name (no port form; ADR-console-077), then not exactly one `Tailscale-User-Login` header of a listed colleague.
One request is judged by one `guest.Snapshot` (the switch, the list and the read name, with the scoped views
and picture ids derived under them): the handler reads `ConsoleService.guest_snapshot` once, in `parse_request`,
and the recorded reading, the decision and the picture check all use that snapshot; the
service replaces the snapshot as one assignment. The state read waits for the pass it asked for (`need_view`) and then reads the
views of the service's current snapshot, so it shows the writes stored before it; it does so only while that snapshot has the
admitting one's access, name and epoch, else it answers from the admitting snapshot's own view: a read already admitted keeps the policy
that admitted it, never a wider one, while a read not yet admitted when the name is revoked is refused at admission.
`GET /api/whoami` is answered to any request before admission, except `403` `guest.NAME_UNREAD_TEXT` while
sharing is on and no name is read: it reports the `Host` and the `X-Forwarded-Host` it saw, how many of each and of the login headers arrived, whether `X-Forwarded-For` did, and whether the login named
by `X-Console-Probe` arrived as a login header, and never repeats a login. After admission an
owner-only route (`OWNER_ONLY`: every page write, manager write, hook and reading route, `/spend`, `/work`,
`/api/sprint-status`, `/api/profile`, `/api/excluded`) is `403` `guest.OWNER_ONLY_TEXT` for any method, its body never read; so is any method but GET at a
project address (`GUEST_HOMES`: `/projects` and the routes under `PROJECT_PREFIX`, `/project/`), and a GET of `/project/<id>` whose one raw segment, URL-decoded, is not (whole)
a project id of the admitting snapshot's list for the login or has a `/` left in it (issue 2894, ADR-console-152); a GET of `/projects` or of such an own project's address
is `GUEST_HOME_PAGE`, Home's file with the guest door meta and the guest token, which draws the guest's own `home`; a request the door admits as the owner's own login (`guest.OWNER_ROLE`, issue 2903) is served the owner's reads instead: `AWAY_HOME_PAGE` (Home's file with the owner door meta, a `console-reach` meta of `away` and the guest token, never the owner's) at `/`, `/projects` and every `/project/<id>`, the owner's `view_bytes` at `GET /api/state`, the owner's change stream (re-admitted on every publish) and the pictures of the owner's view, while `OWNER_READS` stay `403`; a POST of the owner's login to a route of `OWNER_AWAY_WRITES` is the owner's own write, a route of `MAC_ONLY_WRITES` (the access list, the owner login, account sign-in and sign-out and the guest-account routes) is `403` `guest.MAC_ONLY_TEXT` before its body is read, and any other owner-only route is `403` `guest.OWNER_ONLY_TEXT` (ADR-console-155); the guest reads (`GUEST_READS` and `GET /api/picture/<id>`) answer the guest's
scoped view (`guest.scoped`, `guest.scrub`; it carries the pool and each running sprint's account label,
`guest.pool_view`, `guest.sprint_labels`, each reading `yours` for an account the colleague added
himself and `Account <n>` for every other, and `own_signin`, the state of his own profile's latest
sign-in run, #1343): `GET /` is `GUEST_HOME_PAGE` (`HOME_PAGE` with its door meta set to `guest`, built once at start beside `GUEST_PAGE`, the desk with the guest door, which no address serves now) carrying the guest token, `GET
/api/state` the colleague's view (`403` `guest.NOT_SHARED_TEXT` when none), `GET /api/stream` the
stream of it, which re-admits on every publish and ends when the colleague or the sharing is gone or the
read tailnet name moved or went, even when the change came and went while a frame was being written
(`guest.Snapshot.revoked`), and a picture read needs the guest token, an `Origin` (when sent) of `https://<the read name>`
and an id on the colleague's own view, else `404` `this picture is not known`. Every guest response closes
its connection, so a body or a second request sent on it is never parsed. `ROUTES` registers every
route: a handler compares `route` only with registered names, and a method other than GET on a guest
read is `405` `Allow: GET`. The owner's port refuses, on every route, a request carrying a
`Tailscale-*` header or `X-Forwarded-For` with `403` `guest.OWNER_PORT_TEXT`, after the `Host` check.
With `serve_reader` and `status_reader` (`console --tailscale PATH`, `guest.serve_reader`,
`guest.status_reader`) a daemon thread `SERVE_THREAD` (started for either reader) calls `poll_serve` at
once and then every `serve_seconds` (`SERVE_SECONDS`, 60): it reads this host's Tailscale client's `serve
status --json` and `status --json` outside the ingest lock, each in its own `try`, keeps the readings
(the Serve status, the name `guest.self_name` derives and the own addresses `guest.own_addresses`
derives, ADR-console-079) in memory only (never in the log, the name and the addresses
never printed) and publishes, so the owner's `sharing.state` (`guest.serve_state`) says whether Serve
proxies the read name to `unix:<the bound guest socket>`, and a name that moved or went is a publish
that ends an open guest stream. A Serve reader that raises is one stderr line `console:
serve_status_failed <Type>: <message>` and the reading is None (`unchecked`); a status reader that raises
is one stderr line `console: tailnet_status_failed <Type>` (the type only, as the message could carry the
name) and reads None (the name is unread, `unreadable`); without a reader no thread starts.
The guest token is `guest-token` beside `page-token`, made and checked as the page token is; it is
a different token, refused on every owner route, as the page token is on the guest picture read.
The service keeps the last guest-door request's `guest.reading` (every request the door parses,
whatever its method) in memory only (never logged, null after a restart) as the owner's
`sharing.last_request`, publishing only when it changed; a guest's view and stream never carry it. Its
`client` tells this host's own requests from another device's (ADR-console-079), and `sharing.other_device_seen`
becomes true on the first reading whose `client` is `other_device` and stays true until the service
stops or a poll reads own addresses that differ from the ones before, which drops the reading and the
flag taken under the old ones (memory only, false after a restart); a status read that gives no address
changes none of this. A reading of another device that would change what is shown is confirmed by one fresh
`status --json` read before it is kept (kept as `unknown` when that read gives no address, dropped when it
gives addresses other than the ones it was judged under, the poll then taking the new ones), and a poll that
reads a tailnet name other than the one a reading was judged under drops that reading, so a request sent just
before a change of address or name is never kept as one judged under the old. That read runs on one worker
thread, never on the request's thread (a guest request never waits on Tailscale), the latest waiting
reading alone kept; `settle_guest_readings` waits for it and `close` does.

Accept all (#2276). `POST /api/check-accept-all` is a page write on the owner's port and the guest door (in `PAGE_WRITES`
and `GUEST_WRITES`), read with `_json_body(MAX_ANSWER_BYTES)` whatever the card's size: the body is exactly `project_id`,
`card` (the daily card's key) and `members` (the digest the viewer was shown), `answer.parse_accept_all_request` (400
`bad answer`). `accept_all` re-derives the card for the viewer under the ingest lock and refuses `answer.CARD_CHANGED`
(409, nothing written) when it is gone, holds none of the viewer's members or its digest differs; it then answers `passed`
to each member in card order through `answer_check`, which judges each again as it reserves the slot (`member_of`). The first
refusal stops the rest and earlier answers stay; refusals are 409, a `ForgeError` 502 and anything else 500, as above.

Guest writes (#1263). Thirteen page writes are open to a listed colleague on the guest door, the members of
`GUEST_WRITES`: `POST /api/goal`, `/api/approve`, `/api/reply`, `/api/round-answer`, `/api/message`,
`/api/look-retry`, `/api/answer`, `/api/check-answer`, `/api/check-accept-all`, `/api/permission-answer`, `/api/retry-manager`,
`/api/continue` and `/api/project-question` (#2625, ADR-console-136: `ask_project_question` with `by`, `409`
`guest.NOT_YOUR_PROJECT_TEXT` for a project not on the guest's list, right after the credential check and before any other; the deletion of a thread,
`/api/project-question-delete`, stays the owner's). The last two are the starter's on a sprint they started (a stall, failed-start or no-progress card):
`retry_manager` and `continue_sprint` take `by`, refuse another's sprint with `guest.NOT_YOUR_SPRINT_TEXT` under the
ingest lock before anything is reserved or appended, and `sprint.continued` and every row the retry's launch appends
carry `by`. `/api/stop` and `/api/withdraw` stay the owner's.
`GuestHandler._guest_write` takes them in this order after admission: a method other than POST is `405`
`Allow: POST`; then `write_guard.refusal` with `https://<read name>` and the guest token (`403` `origin
refused` or `token refused`, the body unread, the owner's page token refused as `token refused`); then
the owner's body helper for the route with a `guest.GuestActor` (`411`, `415`, `413`, `400` `bad
<name>`); then, under the ingest lock and before anything is appended, the write-time re-check of the
sharing switch, the read tailnet name the request was admitted under, the access list, the project and the starter
(`409` `guest.NOT_YOUR_SPRINT_TEXT` unless the colleague started the sprint); success is an empty `204`. The starter
answers every question of their sprint: a look before merge (a `look` or a before-and-after pair) and a question marked
`owner_only` are theirs like any other, and their approval row carries `by`. A tracker item (`/api/answer`,
`/api/check-answer`: a held check, a release confirmation, a paid approval, a production hold) is theirs when
`guest.tracker_sprint` names a sprint they started, checked under the ingest lock before the slot is marked as sending
(`409` `guest.NOT_YOUR_SPRINT_TEXT` for any other, one no sprint names included, with nothing sent to the tracker); the
answered item's `inbox.changed` row carries `answered_by` (their login, nothing for the owner's answer), which a later
tracker read keeps while the prompt stays answered.
A guest's row carries `"by": <login>`, an owner's carries none; no refusal body or stderr line names a login.

Five more guest writes (#1343, #1345, ADR-console-087), the members of `GUEST_ACCOUNT_WRITES` (`POST /api/guest-account`,
`/api/guest-signin-code`, `/api/guest-signin-cancel`, `/api/guest-account-signout` and `/api/guest-account-remove`), are taken the same way by `_guest_write` and are page
writes: on the owner's port they pass `_page_write`'s guard and are then `404` `not found`, the body unread and nothing
appended. The add reads `{"consent": <bool>}` with, when the page presses Sign in again for a link it lacks, the shown
`"attempt"` (`MAX_ACCOUNT_BYTES`, 400 `bad account`; `false` is 409 `guest.CONSENT_TEXT` before anything else; with an
attempt nothing is created or started: his own live sign-in of that attempt hands out its link, else `NO_OWN_SIGNIN_TEXT`), the code `{"attempt", "code"}` and the cancel `{"attempt"}` (`MAX_SIGNIN_BYTES`, 400 `bad code` or
`bad cancel`; the attempt is the one the add answered and `own_signin` shows). Under `_adding` and one `_ingest` block the add
checks the access and the epoch, then takes his own live sign-in (the newest, the one his page shows), else his own profile not
signed in, else a new `colleague-<n>`: the console chooses it after a listing that was read (an unreadable listing
creates and records nothing, `AddFailed` `unavailable`), runs the adder, and reads the listing again. The name is his only then:
its `account.added` row, with `by` his login and `identity` that `account_add.mark` returned for the directory the launcher made (its inode, creation time where the platform gives one and a random marker file the console wrote there), is
appended in the block that stores that second listing, with no access check between. A profile is his only while its directory is
that one (`_owned_now`): the owner who removes it with the CLI and makes another of the name takes it from him, in the add's
choice, in his sign-in, code and cancel, and in both pages' labels (at the next listing). A launcher that fails leaves its name
reserved and unowned, so a profile that appears under it later (the owner's, made with the CLI) is never his, and his retry takes
a new name; a launcher that returned but whose listing could not be read keeps the name and the directory's identity for his
retry, which skips the adder and takes the profile only if its directory is still that one, else drops it and takes a new
name (with no other profile listed there is no directory to mark at once: a failed second listing then leaves the
profile unowned and his retry makes another); a new profile's status is read before its row (it must read signed out, else the add is `AddFailed`
`not_listed` and the profile stays unowned: a reused name can find the launcher's keychain entry), and an add whose marker
could not be written is `not_listed` too; then, still under `_adding` (a second add of his cannot pick the new profile before the grant is done), the trust grant and `start_signin(profile, by=...)`,
which refuses a profile that is not his (`guest.NO_OWN_SIGNIN_TEXT`) or being removed (`guest.ACCOUNT_BUSY_TEXT`), and, once the
link wait ends, refuses again when his access or epoch is gone or the live run of that attempt has ended (the runner no longer holds it, even
while the end callback's final status read has yet to clear it) or been replaced, or the profile is no longer his. The code and the
cancel act on his own live sign-in of that attempt only, else `NO_OWN_SIGNIN_TEXT`. A refusal is 409 with `guest.account_text`, a fixed text that names
no profile; the add answers `200` `{"attempt", "link", "route"}` (`signin_run.guest_answer_members`, no `port` or `forward`, the
link null for a loopback-only run), the other two `204`; `AddFailed` is 502 `the account could not be created: <kind>`, a failed
start 502 `the sign-in could not start: <kind>`, anything else 500. Stderr lines are `console: guest_account_refused <reason>` and
`console: guest_signin_refused <reason>` (reason one of `consent`, `access`, `no_run`, `busy`, `unavailable`), `console:
guest_account_failed <kind or Type>` and `console: guest_signin_failed <Type>`; the status read and the trust grant of his profile
print no profile name. No line names a login, a profile, a link or a code.
The sign-out and the removal (#1345) read `{"account": <number>, "ident": <token>}` (`MAX_ACCOUNT_BYTES`,
`account_remove.parse_guest_request`, 400 `bad account`), the number and the `ident` his pool row carries: a number is recycled,
so the request acts only while `guest.account_token` over the recorded directories of his profiles holding it is that token. Without a signer-out (and, for a removal, an account remover and a
sign-in reader) the refusal is `guest.CHANGE_UNAVAILABLE_TEXT` before any lock is taken. In one ingest block, with no `_adding`,
the access and epoch are checked and the targets are the profiles of his own (`_owned_now`, over a listing read afresh) that hold
that number; none (another colleague's account, the owner's, an unknown number, an unreadable listing, a token that no longer
names his account) is 409 `guest.NOT_YOUR_ACCOUNT_TEXT` with nothing run or appended. The targets, by name and with the ingest
lock released, go together to `_sign_out_profiles` or `_remove_profiles` with `by.login` and a check, `_still_his`, that the core
runs in the ingest block that marks each profile and again once the drain of that profile has ended (the drain releases the lock),
under `_adding`: access and epoch, then the profile still his, listed now and the token still his, so a directory the owner
replaced while the request waited, in either wait, is refused there and left untouched. Every target is checked, marked and
reserved before any is changed, so a busy second profile of one account leaves the first as it was. The moves of managers on his profile
are those of the owner's sign-out and removal. A refusal is 409 with `guest.account_text`; `SignOutFailed` is 502 `the account
could not be signed out: <kind>`, `RemoveFailed` 502 `the account could not be removed: <kind>`, `MoveFailed` 502
`account_remove.NOT_MOVED`, anything else 500 `changing the account failed`; success is an empty `204`. Stderr lines are `console:
guest_account_change_refused <reason>` and `console: guest_account_change_failed <kind or Type>`; the status read after a failed
sign-out during his removal prints no profile name. No answer or line names a login or a profile. `/api/exclusion` stays owner-only
on the guest door, his own profile included.

The owner's access-list writes: see guest.py.

The four Host alerts page writes (`HOST_ALERTS_WRITES`, `POST /api/host-alerts-save`,
`-switch`, `-chats` and `-test`) run behind the same guard, read `_json_body(host_alerts_panel.MAX_BYTES)`
and are answered by `ConsoleService.host_alerts_answer`; the wire format is `host_alerts_panel`'s docstring.

Two kinds of write exist. The hook and reading routes append what the proxies and hooks observe:
`POST /api/hooks` appends session observations, `POST /api/readings` the capacity kinds
`capacity.reading` and `capacity.stop` (see `capacity.py`). The hook route's checks run in this
order, each refusal closing the connection: a loopback `Host` (else 403 as above); no `Origin` header (a browser page sends one: 403 `text/plain` `origin refused`); a `Content-Type` whose media type is
`application/json` (else 415 `json only`); a `Content-Length` that is a non-negative integer (else 411 `length required`) of at most `MAX_HOOK_BYTES`
(else 413 `too large`, the body unread). Then the body is read, the `204` is written and flushed, and only then is the hook ingested (`ingest_hook`): the
session that sent it never waits for the log. The hook's time is taken from the service clock before the `204`, not when the log row is written, so a session
that updates its registry record after the answer is newer than the hook. A body that is not UTF-8 JSON
is one stderr line `console: hook_unreadable <message>`; any other failure is `console: hook_failed <Type>: <message>`; the handler never raises. An
ignored payload (an unknown event, a missing member) appends nothing. The
route carries no token: it records observations and answers nothing (ADR-console-004).

A page write (`PAGE_WRITES`, today `POST /api/looked`, `POST /api/answer`, `POST /api/check-answer`, `POST /api/check-accept-all`,
`POST /api/goal`, `POST /api/withdraw`, `POST /api/approve`, `POST /api/reply`,
`POST /api/retry-manager`, `POST /api/message`, `POST /api/stop`, `POST /api/stop-copy`, `POST /api/round-answer`, `POST /api/continue`, `POST /api/exclusion`, `POST /api/pin`, `POST /api/signin`,
`POST /api/signin-code`, `POST /api/signin-cancel`, `POST /api/signin-link`, `POST /api/account-add`, `POST /api/account-remove`, `POST /api/account-signout` and
`POST /api/register-project`, `POST /api/plan-answer`, `POST /api/plan-approve`,
`POST /api/adoption-register`, `POST /api/adoption-merge`, `POST /api/plan-defer`,
`POST /api/register-confirm`, `POST /api/trust-check`,
`POST /api/owner-notice`, `POST /api/owner-notice-withdraw`, `POST /api/live-fault-withdraw`, `POST /api/project-question`, `POST /api/activate`,
`POST /api/share-tailnet`, `POST /api/share-colleague`, `POST /api/share-remove`, `POST /api/share-owner`, the four `POST /api/host-alerts-*` (`HOST_ALERTS_WRITES`), `POST /api/guest-account`, `POST /api/guest-signin-code`, `POST /api/guest-signin-cancel`, `POST /api/guest-account-signout` and `POST /api/guest-account-remove` (the last five are the guest's, `GUEST_ACCOUNT_WRITES`: on the owner's port they pass this guard and are then 404 `not found`, the body unread); ADR-console-008, ADR-console-010, ADR-console-011, ADR-console-013) is made by the desk page
alone and goes through one guard, `_page_write`, whatever its route. After the loopback `Host`
check and before any body is read, exactly one `Origin` header must equal `http://<Host>` (else
403 `text/plain` `origin refused`) and exactly one `X-Console-Token` header must equal the
install's token (else 403 `token refused`; see `write_guard.py`), each refusal closing the
connection and appending nothing. The body rule is per route. `POST /api/looked` carries no body: a
`Content-Length` other than absent or `0`, or any `Transfer-Encoding`, is 400 `no body`; it then
appends one `page.looked` event (`record_look`) and answers an empty `204`. `POST /api/answer`
carries one JSON body, and after the guard these checks run in order, each refusal `text/plain`, one
line, closing the connection, appending nothing and ticking nothing: any `Transfer-Encoding` is 411
`length required`; a `Content-Type` whose media type is not `application/json` is 415 `json only`;
a `Content-Length` that is not ASCII digits is 411 `length required`, one above `MAX_ANSWER_BYTES`
(4096) is 413 `too large` (the body unread); a body `answer.parse_request` does not accept is 400
`bad answer`. Then `answer(project_id, key, choices)` runs, and each failure writes one stderr
line before it is translated: `answer.Refused` is `console: answer_refused <project_id> <key>
<reason>` and 409 with the reason; a `ForgeError` is `console: answer_tick_failed <project_id> <key>
<code>: <detail>` (whitespace runs collapsed to one space; the detail is what `gh` wrote to stderr)
and 502 with `answer.tracker_words(error)`, plain words that carry no raw tracker text (#1075); any
other exception is `console: answer_failed <Type>: <message>` and 500 `answer.UNEXPECTED_FAILURE`.
Before that final line, every retried transport failure writes `console: answer_tick_retry
<project_id> <key> <attempt> <code>: <detail>` (the detail's whitespace collapsed). `POST /api/check-answer` (#863) runs the same body checks in the same order, with
`answer.parse_check_request` as the parser, and calls `answer_check(project_id, key, answer, version,
note, confirm)`; an `answer.Refused` or a `verify_answer.Refused` is the same stderr line and 409, and a
`ForgeError` and any other exception are mapped and retried as above. Success is an empty `204`. No refusal
appends to the event log. `POST /api/goal` and `POST /api/withdraw` carry one JSON body each and run the same
checks, in the same order and with the same statuses and texts as the answer route (one helper
serves the three), with the limits `MAX_GOAL_BYTES` (16384 plus eight base64 2 MiB pictures; the guest door runs the same helper with the
same limit) and `MAX_WITHDRAW_BYTES` (4096). The goal body may carry `"pictures": [<base64 PNG>, ...]`; under
the ingest lock `state_goal` refuses with 409 and stores nothing, makes no secret and appends no row
(its docstring gives the order of the refusals). A body
`sprints.parse_goal` does not accept is 400 `bad goal`; `sprints.Refused` is one stderr line
`console: goal_refused <reason>` and 409 with the reason; any other exception is `console:
goal_failed <Type>: <message>` and 500 `goal failed`; success is an empty `204`. The withdraw route
is the same with `bad withdraw`, `console: withdraw_refused <reason>`, `console: withdraw_failed
<Type>: <message>` and 500 `withdraw failed`. No refusal appends a row, publishes or creates a
secret file. `POST /api/approve` and `POST /api/reply` run the same checks again (one helper), with
the limits `MAX_APPROVE_BYTES` (4096) and `MAX_REPLY_BYTES` (16384): a body `sprints.parse_approve`
or `sprints.parse_reply` does not accept is 400 `bad approve` or `bad reply`; `sprints.Refused` is
one stderr line `console: approve_refused <reason>` or `console: reply_refused <reason>` and 409
with the reason; any other exception is `console: approve_failed <Type>: <message>` or
`console: reply_failed <Type>: <message>` and 500 `approve failed` or `reply failed`; success is an
empty `204`. `POST /api/retry-manager` (#888) runs the same checks once more with `MAX_RETRY_BYTES`
(4096) and `sprints.parse_retry`: 400 `bad retry`, `sprints.Refused` is one stderr line `console:
retry_refused <reason>` and 409 with the reason, any other exception is `console: retry_failed
<Type>: <message>` and 500 `retry failed`; success is an empty `204`. `POST /api/message` (#889)
runs the same checks with `MAX_MESSAGE_BYTES` (16384) and `sprints.parse_message`: 400 `bad
message`, `sprints.Refused` is one stderr line `console: message_refused <reason>` and 409 with
the reason, any other exception is `console: message_failed <Type>: <message>` and 500 `message
failed`; success is an empty `204`. `POST /api/stop` (#892) runs the same checks with
`MAX_STOP_BYTES` (4096) and `sprints.parse_stop`: 400 `bad stop`, `sprints.Refused` is one stderr
line `console: stop_refused <reason>` and 409 with the reason, any other exception is `console:
stop_failed <Type>: <message>` and 500 `stop failed`; success is an empty `204`. `POST /api/round-answer` (#891) runs the same checks with
`MAX_ROUND_ANSWER_BYTES` (16384) and `sprints.parse_round_answer`: 400 `bad round answer`,
`sprints.Refused` is one stderr line `console: round_answer_refused <reason>` and 409 with the
reason, a `ForgeError` (the read of a look card's pull request, below) is 502 with
`answer.tracker_words`, any other exception is `console: round_answer_failed <Type>: <message>` and 500 `round
answer failed`; success is an empty `204`. `POST /api/look-retry` (#1260; a guest's too, when they started the sprint, and its `look.recorded` rows carry `by`) runs the same checks with
`MAX_LOOK_RETRY_BYTES` (4096) and `sprints.parse_look_retry`: 400 `bad look retry`, `sprints.Refused` is one
stderr line `console: look_retry_refused <reason>` and 409 with the reason, a `ForgeError` or `answer.Refused`
from the post is 502 with the plain reason recorded for it (`tracker_words`, or the refusal's text), any other
exception is `console: look_retry_failed <Type>: <message>` and 500 `look retry failed`; success is an empty `204`.

Approving a look card (#1260, ADR-console-074). An answer that chooses the `look.approve` option of a question
that carries a `look` and no `text` is recorded by the console on the issue itself, in this order (with `text` it is
`sprints.Refused(answer.LOOK_WORDS_REFUSED)` with nothing read or appended; the card's `look.fix` without it is
`sprints.Refused(answer.LOOK_FIX_WORDS)` with nothing read, reserved or appended). An answer that chooses the card's
`look.fix` option (#2754) with `text` takes the same path: the `question.answered` row keeps the option and its
`words`, the fold holds it, and `look_recorder` is called with `"fix"` and the words as two more positional
arguments (an approval gets the same six as ever), so the `fix` marker carries the owner's words; an answer that
chooses the card's `look.changes` option takes the same path with or without `text` and posts the `changes` marker
(`None` for words when it has none); `retry_look` posts the answer and words the held row keeps. The project's repository
is `slug_of(root)`; none is `sprints.Refused(LOOK_NO_REPOSITORY)` with nothing read or appended. The slot
`(sprint, round, index)` is reserved (a second approval or retry meanwhile is `LOOK_SENDING`), and the pull
request is read through `look_reader` with `answer.with_retries`, outside the ingest lock and before anything
is appended; a failed read appends nothing, logs `console: look_head_failed <sprint> <round> <index> <code>:
<detail>` and is the 502 above. A head that is not the card's, or a pull request that is closed or merged,
appends one `look.recorded moved` row and is a 409 with `LOOK_MOVED` or `LOOK_CLOSED`; the question stays open.
The repository is the one the card was issued for: `ask_questions` writes the project's `slug_of(root)` into the
round's `questions.asked` row as `look_repo` when a question carries a look, and an answer reads and posts to
that, never to the checkout's origin at answer time (a card issued without one is `LOOK_NO_REPOSITORY`).
Otherwise the refusals of any answer are checked again (a question withdrawn or answered meanwhile is refused
and nothing is posted), one `question.answered` row is appended with its `look` member (the repository too), and the approval is
posted through `look_recorder` with `str(<that row's seq>)` as the message and the ids of every picture on the
card as the sixth argument, each with its pair (the marker names their digest, #1566; the digest is no part of the answer's
identity, so a retry finds an earlier marker of the answer whatever it carries), outside the lock, retrying
transient failures (each retry logs `console: look_post_retry <sprint> <round> <index> <attempt> <code>:
<detail>`). It then appends `look.recorded posted` and nudges the manager, or `look.recorded failed` with the
plain reason after logging `console: look_post_failed <sprint> <round> <index> <code>: <detail>` (`refused:
<reason>` for `answer.Refused`); the answer is still 204 and the card stays on the page with Retry
(`retry_look` posts again, refusing `NOT_OPEN`, `UNKNOWN_QUESTION`, `ENDED`, `LOOK_NOT_PENDING` and `LOOK_SENDING`; it posts to the repository kept in the answer's row, never to the
checkout's repository now, and `answer.record_look` finds a trusted marker already posted for that message,
ended or not, and posts nothing, else reads the pull request again and posts nothing when it is not open at the
card's head, so no attempt, an automatic retry included, posts a stale approval). A post that finds the pull
request closed, merged or at another head (`answer.LookMoved`, on the first attempt or on a retry) appends
`look.recorded moved` with the answer's id: the fold takes the answer back and the question is open again for the
manager to replace, so the answer or the retry is a 409 with `LOOK_MOVED` or `LOOK_CLOSED` after logging
`console: look_post_moved <sprint> <round> <index>: <reason>`. Every post is followed by one more read of the pull
request (`look_reader`, retried the same way): a pull request that moved or closed between the read before the
post and the post is recorded as `moved` the same way, and a failed final read is recorded `failed` (a retry finds
the marker and reads again), so the answer is released to the manager only for a head still the card's at the last
read. A pull request found moved or closed at that last read has the approval already on the issue, so the console
ends it with a trusted `end` marker (`answer.end_look` through `look_ender`, retried the same way) before it records
`moved`: no later head that keeps the approved changes can pass the merge guard on it; an end that fails is a failed
post with Retry, whose attempt finds the marker, reads the head again and ends it. The tracker cannot make the read and
the post one step, so a push landing after that last read still leaves a marker that names the head the owner looked at,
which the merge guard judges against the head it then sees. Every attempt of a post, an automatic retry after a backoff
included, first finds the sprint still taking questions, else it posts nothing and records `failed` with `ENDED`.
Every `look.recorded moved` row, first read or last, reserves a nudge, so an idle manager is told by the sprint's
`look-moved` message (`sprints.MESSAGE_LOOK_MOVED`) that its card is stale. `retry_look` also refuses `ENDED` once the sprint
has ended or stopped, and posts nothing. The manager's answer message is
held until `posted`. At `start()`, before the threads, each approval left `posting` by a stopped console gets
`look.recorded failed` with `LOOK_INTERRUPTED`. An answer that does not approve a look card is unchanged. `POST /api/signin`, `POST /api/signin-code` and
`POST /api/signin-cancel` (#1026) run the same checks with `MAX_SIGNIN_BYTES` (4096) and
`signin_run.parse_profile_request` (start and cancel) or `signin_run.parse_code_request`: 400 `bad
sign-in`, `bad code` or `bad cancel`; a refusal is one stderr line `console: signin_refused <profile>
<reason>` and 409 with the reason (`sign-in is not available on this host` when the service has no
runs, `unknown profile` for a profile that is not listed, `no sign-in is running for <profile>` for a
code or a cancel with no live run); any other exception is `console: signin_failed <Type>` (never its
message) and 500 `sign-in failed`. Each accepted write appends exactly one `signin.acted` row and no
refusal appends one. The start route alone answers with a body: `200` `application/json`
`{"attempt": <int>, "forward": <string> | null, "link": <string> | null, "port": <int> | null,
"route": "manual" | "loopback" | "unknown" | null}` (the attempt is the `seq` of the started row, and a
start while a run is live answers that run's attempt and link and starts no second client), after
waiting for the link outside the service's lock; a failed start is a `signin.acted` row with outcome
`failed`, one stderr line `console: signin_start_failed <profile> <kind>` and 502 `the sign-in could
not start: <kind>`. The code route answers `204`; a write the client's input refuses is `console:
signin_code_failed <profile> <Type>` and 502 `the code could not be passed on`, appending nothing.
The cancel route answers `204`. `POST /api/signin-link` (#1035) hands a page opened after the start the
live run's link: the same body rule (`MAX_SIGNIN_BYTES`, `signin_run.parse_profile_request`, 400 `bad
link`) and the same refusals (`no sign-in is running for <profile>` when no run is live), and it
answers `200` `application/json` with the start route's five members after waiting for the
link outside the service's lock. It appends no row, starts no client, folds nothing and publishes
nothing; when the run it was asked of is replaced while it waits it is refused 409 `the sign-in for
<profile> changed while waiting for its link`, so an attempt is never answered with another run's link.

`route` is `manual` when the client offered its manual link, `loopback` with `port` and `forward` as `signin_run` gives them when the
browser link returns to a loopback port, `unknown` when its return cannot be read, and all of them
are null with no link. None of these members is in a row, the view or a stream frame.

POST /api/account-add: see account_add.py.

`POST /api/account-remove` (#1030) runs the same checks with `MAX_REMOVE_BYTES` (4096) and
`account_remove.parse_remove_request`: 400 `bad removal`. The service refuses, in this order, each
as 409 with the text, one stderr line `console: account_remove_refused <reason>`, appending and
running nothing: without a sign-out runner, an account remover or a sign-in reader, `removing an
account is not available on this host`; a typed name that is not the profile's, `the typed name
does not match`; then, under the lock `_adding` and in one block of the ingest lock, a profile not
among the directories as they are now (`default` never is), `no such profile`, and a profile whose
sign-in runs, `a sign-in is running for <profile>; cancel it first`. Still in that block the
profile is marked as being removed: from then until the removal ends the console's own runs leave
it alone (no probe of it starts, `_session_choice` and a manager launch's choice pass over it, the
stored choice is written again at once, a manager launch prepared earlier is chosen again,
`start_signin` refuses `<profile> is being removed`, and no manager launch, nudge, wake, full
listing, stop or sign-in status read of it starts: a nudge or stop fails with the same text, a
status read records nothing), and the removal waits (`account_remove.DRAIN_TIMEOUT`) for the probe
and every such client run of it already in flight to end, refusing `<profile> is still being read; try again in a
moment` (the mark dropped, no row) when they do not. It then runs, with no ingest lock held, the
sign-out under the profile (`account_remove.sign_out`) and only after it the launcher's own rm. A
failed sign-out is read again (`console: signin_remove_read_failed ...` when that read fails): a
profile that now reads signed out is removed anyway (outcome `removed_signed_out_already`, kind
the sign-out's), any other is kept, appends one `account.removal` row of outcome `signout_failed`,
one stderr line `console: account_remove_signout_failed <profile> <kind>` and 502 `the account was
not removed: its sign-out failed: <kind>`. A failed rm, or a profile still listed afterwards
(`still_listed`), appends the row of outcome `remove_failed`, one stderr line `console:
account_remove_failed <profile> <kind>` and 502 `the account was signed out but not removed:
<kind>`. Success is one `append` of, in order, `profile.exclusion` and `profile.pin` rows that lift
the profile's own exclusion or pin and the `account.removal` row (outcome `removed`, or the
sign-out's), then the fold, the publish and the choice written again over the profiles now listed;
the answer is an empty `204`. The mark is dropped on every way out, and the stored choice is
written again then. Any other exception is `console:
account_remove_failed <Type>` (never its message) and 500 `removing the account failed`. A running
session of the owner's own profile is not stopped. For a colleague's profile (one in `_owners_now()`
at the first block, #1345, ADR-console-087) the same block also reserves, as a `_MoveReservation`,
every started manager on it with no stop and no end, and refuses `<profile> is still being read; try
again in a moment` (nothing marked, signed out, stopped or launched) when such a sprint is launching,
nudged or stopping, and, for a sign-out and a removal alike, when a started manager on it has a stop pending or a
closing report to give, or a withdrawn sprint's stop is pending (`_pending`: its profile is not recorded): that
manager would keep running on the account the change leaves, and deleting the profile would delete the session
registry that stop reads. A started manager on it with no stopper refuses the same way. One conclusive
listing (`sessions.read_session_registry(..., strict=True)`: a directory or a session file it cannot read,
or a liveness it cannot judge or a pid-domain or proc read that fails, is a failure, never a manager gone) is read off the lock before the sign-out
for a colleague's profile, also when the record names no manager on it, and only the sessions on
that profile count: a manager's session it does not show on the profile whose `_settled` (the console's own
start when a restart lost it) is under `sprints.STOP_SETTLE_MS` old refuses the same way, as does one it
shows only on another profile or a session of another sprint's manager (recorded on another profile) shown
on this one, even when no manager is recorded on this profile, and a listing that
fails prints `console: manager_move_failed <Type>` and refuses the same way. Each profile is also checked
again, all together, once every profile of the change is marked and drained (`_recheck`), and the directory
the first block verified (its identity) is asked for again right before the sign-out, before the stops and
before the rm (`_still_bound`), so a directory the owner replaced under the name meanwhile is refused as busy
and left as it is. After the
sign-out (recorded `signed_out`, so no relaunch chooses the profile) each moved session shown is
stopped directly through the stopper, and only then does the launcher's rm run; a stop that fails
keeps that manager (`console: manager_move_failed <sprint_id> <Type>`), skips the rm and appends the
row of outcome `remove_failed`, kind `stop_failed` (502 `the account was signed out but not removed:
stop_failed`). Every other moved manager is started again as a takeover on the pool's choice, or
waits, once the mark is dropped, on every way out after the stops; a sprint is never launched twice. A launch
that cannot be dispatched appends `manager.failed` (takeover, reason `MOVE_NOT_STARTED`, which the retry offers
again) and the call ends with `account_remove.MoveFailed("launch_failed")` (502 `account_remove.NOT_MOVED`) when
nothing else failed. The owner's route prints no profile on stderr when it is a colleague's (`profile_named`).
`ConsoleService.sign_out_account(profile)` (the owner's entry, with a signer-out and a colleague's
profile, else `account_remove.SIGNOUT_UNAVAILABLE` or `NOT_COLLEAGUE`) runs the same moves around the
sign-out alone and appends one `signin.acted` row of action `signout`, outcome `signed_out` or
`failed`; a stop that failed is `account_remove.MoveFailed("stop_failed")` after that row.

`POST /api/account-signout` (#1345, ADR-console-087) is the owner's sign-out of a colleague's
account alone, the account staying in the pool and his. After the page-write guard the body is JSON
read with `MAX_REMOVE_BYTES` and `account_remove.parse_signout_request` (exactly one member,
`profile`, a non-empty string, and optionally `sprint_id`, the account-out card's sprint, #2400, `account_remove.parse_card_signout`;
else 400 `bad sign-out`), then `sign_out_account(profile, sprint_id)` runs with no lock held; with a `sprint_id` it also refuses (409
`account_remove.CARD_STALE`, nothing appended, checked again after the drain) unless that sprint is open with its manager on the profile,
waiting on its reset (not stopping), unmarked with no move offered, and `_move_target` still finds another account with room. Refusals are 409 with the text and one fixed stderr line `console:
account_signout_refused` (the text can name the profile, so it stays out of the line), appending
nothing: `account_remove.SIGNOUT_UNAVAILABLE` without a signer-out, `no such
profile` for a profile not listed, `account_remove.NOT_COLLEAGUE` for one no colleague added (the
owner's own account is never signed out here), the busy and running sign-in refusals of the
removal. A failed sign-out is 502 `the account was not signed out: <kind>` and one stderr line
`console: account_signout_failed <kind>`; a manager on the account that could not be stopped is 502
`account_remove.NOT_MOVED` with the same line; any other exception is 500 `signing the account out
failed` and `console: account_signout_failed <Type>`. No line names the profile, a colleague's.
Success is an empty `204`. The colleague's managers on the account move as the removal's do.

`POST /api/register-project` (#1052, ADR-console-028) runs the same checks with
`MAX_REGISTER_BYTES` (4096) and `register.parse_register_request`: 400 `bad registration`. The
service refuses, each as 409 with the text, one stderr line `console: registration_refused
<reason>`, appending and running nothing: without an adopter, `register.UNAVAILABLE`; a path
`register.refusal` rejects (not a full path, not a directory, not the top of a checkout, already
registered); and, under the ingest lock, a second registration while one runs
(`register.running`). With `"unless_open": true`, under the same lock, a registration the owner's view
shows open (`register.open_shown` of `derive_view` of the inputs `_publish` uses: not null and not
dismissed; a card that reduces the entry makes it open) is refused with `register.OPEN_SHOWN` (#1334,
ADR-console-084); the page never sends the member. Otherwise the answer is an empty `204` at once
and the run is dispatched: the adopter's plan. A fresh run first compares the checkout with its remote (`checkout_reader`, #1233,
ADR-console-070): a checkout behind a remote's default branch is one `behind` row (`register.behind`)
and the `register_behind` card, with no plan, no draft and no child; an unreadable remote runs today's
run and carries `remote` (`register.unread`) on its row, and each plan-answer row after it; no origin or no default branch runs today's
run. A `no_change` plan runs no register check: its row is the waiting row, `register.summary`
with no report (#1078, ADR-console-034), and the Register card waits for the owner (below). One
`registration.ended` row (also for a failed child) is appended, unless the
service is closed, in the same ingest section that clears the running mark, so the view's
`registration` stays `running` until no child of the run is left. The registry is written only by
the register child, never by the console. Any other exception is `console: registration_failed
<Type>` and 500 `registering failed`.

`POST /api/register-confirm` (#1078, ADR-console-034) is the answer to the Register card
(`register.confirm_items`) of a repository that is already adopted, and (#1085, ADR-console-035) to
the failure card (`register.failure_items`) of a registration that failed. It runs the same checks with
`MAX_REGISTER_CONFIRM_BYTES` (4096) and `register.parse_confirm_request`: 400 `bad registration
approval`. The service refuses, each as 409 with the text, one stderr line `console:
register_confirm_refused <reason>`, appending and running nothing, in this order: without an adopter,
`register.UNAVAILABLE`; while a run is under way, `register.running`; when the shown registration is
not the row the choice answers (`register` the waiting row, `try_again` the failing one,
`register.failing`, `not_now` either) or names another root, `register.NOT_WAITING`. `not_now`
appends that row again with the note `register.LATER_NOTE` (`register.dismissed`), which
writes no trust and runs no child, and answers `204`. `try_again` takes the same path as
`POST /api/register-project` (the fleet read, `register.refusal`, the running mark, the plan, and for a
`no_change` plan the Register card as today), with the shown row re-checked by its `at` under the ingest
lock before the mark is set; it grants no folder trust and never runs the register child directly.
`update` answers the behind card the same way (#1233, ADR-console-070): `checkout_updater` runs first,
`register.update_failed` is the row when it returns a reason (nothing else runs), and otherwise the
run is a fresh one that compares again; it grants no trust. `not_now` sets the behind card aside.
Both seams (`checkout_reader`, `checkout_updater`) are called as `(root, cancel=stop)` with the event
`close()` sets, so nothing starts after a shutdown; a failure either returns is logged as
`console: registration_error` with verb `compare` or `update`, its `step` and git's own words as
`detail`, and never reaches the page.
`register` also refuses an unreadable registry
and a root the registry already holds, as the first write does, and otherwise answers `204` at once
and dispatches the run: the folder's trust is granted in every profile (`_grant_trust`, cause
`register`, ADR-console-034), then the plan runs again and, for a `no_change` plan, the register
child. Nothing is granted or registered before this answer. Any other exception is `console:
register_confirm_failed <Type>` and 500 `registering failed`.

`POST /api/register-cancel` (#1088, ADR-console-037) is the owner's Cancel registration of the shown
registration, which was not applied yet or whose apply failed. It takes `{"root"}`, or `{"root", "restore":
true}` (#1334): a restoring Cancel writes the shown plan's row with `"restore": true` and gives the page
back the registration shown before the cancelled one (ADR-console-084) instead of none; the page sends
only `{"root"}`. The body has `MAX_REGISTER_CANCEL_BYTES` (4096) and goes through
`register.parse_cancel_request`: 400 `bad registration cancel`.
The service refuses, each as 409 with the text, one stderr line `console: register_cancel_refused
<reason>`, appending nothing, in this order: while a run is under way, `register.running`; when the shown
registration is none or names another root, `register.NOT_WAITING`; when `register.cancellable` is false
for it and its adoption (an applied, pushed or opened one), `register.CANCEL_REFUSED`; while the view
carries a failed commit's evidence card that no `/api/stream` client has been sent, `register.CANCEL_UNSEEN`
(a read of `/api/state` does not count and a new failure is a new card, ADR-console-071), so the kept copy
stays until the owner could read why the commit failed. When the plan's
adoption is `apply_failed`, or the shown failure names no plan id, the service looks at every plan of the
root whose apply failed: `approve.left_behind` finds any copy that attempt kept (its failure record, its
directory or its branch, whichever remains), and the service claims the run, has `Adopter.discard` remove
each outside the lock and releases the claim; an `error` result, a `register.RunFailed` or no adopter refuses
with `register.CANCEL_DISCARD_FAILED` and appends nothing. With no kept copy no child runs. Then it appends
one `registration.cancelled` row (`register.cancelled_row`) for the shown plan id, and one more for each
other failed apply of the root, clears the answer's refusal and answers `204`: the registration, deferral,
adoption and folder-trust folds each drop what the rows name (so registering the same repository again
offers a fresh Apply it, and its Check again cards are gone), after a restart too. A Check again under way
when the cancel lands writes nothing and logs no row (`console: trust_grant_skipped cancelled`), so it cannot
bring the cancelled card back. It writes no file of
its own, grants no trust and reads no registry. Any other exception is `console: register_cancel_failed
<Type>` and 500 `cancelling failed`.

A checkout with no `.agents/project.json` (ADR-console-031) is drafted instead of planned: the run
reads it (`draft_reader`, `contract_draft.read` by default), drafts the schema-3 contract and its facts,
and, while any field of the draft is open, appends one `drafting` row and runs no child. When none is open
the draft (given its facts from a fresh reading when it holds none and is no amendment) is written as JSON
to a file `console/drafts/<name>.json` under the state root (mode 0600,
never inside the checkout) that the adopter's plan takes as `--contract-draft`; the file is removed
after the child returns, on every outcome. A plan the resolver refused for a drafted value reopens
that value's card with the plan's plain reason; a refusal about a derived value or the project id
(`contract_draft.fact_refused`) is the failed row with its Retry card, on a run and an answer alike;
any other result is the plan's row, carrying the draft. A drafted checkout is never registered by the run.

`POST /api/plan-answer` (#1053, ADR-console-029) runs the same checks with `MAX_PLAN_ANSWER_BYTES`
(4096) and `plan_questions.parse_answer_request`: 400 `bad plan answer`. The service refuses, each
as 409 with the text, one stderr line `console: plan_answer_refused <reason>`, appending and
running nothing, in this order: without an adopter, `plan_questions.UNAVAILABLE`; while any
registration or answer run is under way (one mark, `register.running`); and when the shown
registration has no plan id or another one than the body's, `plan_questions.STALE`. Otherwise the
answer is an empty `204` at once and the run is dispatched: the adopter's plan again with every
answer the shown row holds, then the new one, and never the register child (no registry write from
an answer run). The original of a planner error, a failed child or any other exception is one
stderr line `console: plan_answer_error <json>` (with the traceback for an unexpected exception)
before it is shortened for the page. A plan appends one `registration.ended` row, as the first
run does; a refusal appends nothing and is kept in memory, naming the answered question (its id and
subject), shown by the view for the plan it answered until the next run starts. One line `console: plan_answer_ended <result>` (or `refused`)
ends the run. Any other exception is `console: plan_answer_failed <Type>` and 500 `answering
failed`. The console never reads or writes the plan store or the registry here.

An answer with the question id `contract-draft` (ADR-console-031) changes one field of the shown
row's draft instead of answering the plan. Beyond the three refusals above the service refuses,
each as 409 with the text, appending and running nothing: a row with no draft
(`contract_draft.NO_DRAFT`), and any value
`contract_draft.set_value` refuses (`none` for a lint or test command, a
command that cannot be read, JSON that does not parse). Otherwise the answer is a `204` and the run
drafts the plan again from the changed fields as a registration does, appending a `drafting` row
or the plan's row. An answer of any other question to a row that holds a draft plans it with the
draft file the same way, and the plan's row carries the draft.

A checkout that already has a contract proposes the commit environment a stranded hook needs (ADR-console-083). A fresh run (no draft, no
answers, not confirmed) reads its hooks once (`hook_reader`, `contract_draft.read_hooks` by default); when `contract_draft.reconcile_fields`
is non-empty the run plans with the one `commit-environment` record: the adopter's `--commit-environment` command, never a draft file, and
the row carries the record as its draft only when the plan took the command (`contract_draft.carried`). An answer run and a confirm run read
no hooks and resend the command the row's draft holds. Every planned row of a checkout is also checked for uninstalled devenv hooks
(`register.hooks_noted`). A `contract-draft` answer to such a row changes the record through `contract_draft.set_value`; `none` plans as
today, and the run never writes a draft file.

`POST /api/plan-approve` (#1054, ADR-console-030) runs the same checks with `MAX_PLAN_APPROVE_BYTES`
(4096) and `approve.parse_approve_request`: 400 `bad plan approval`. The service refuses, each as
409 with the text, one stderr line `console: plan_approve_refused <reason>`, appending and running
nothing, in this order: without an adopter or a forge, `approve.UNAVAILABLE`; while any registration,
answer or approval run is under way (`register.running`); when the shown registration has no plan id
or another one than the body's, `approve.STALE`; when it is not ready, `approve.NOT_READY`; and when
the plan's adoption is an opened pull request that is still open or ready (`approve.OPENED`) or was
merged (`approve.MERGED`). A closed pull request, a failed apply or no adoption at all is approved
again as a fresh apply. Otherwise the answer is an empty `204` at once and the run is dispatched on
a tracked thread (`APPROVAL_THREAD`) that `close` joins. A fresh approval (no adoption yet) first
grants the folder's client trust (#1078, ADR-console-034): `folder_trust.grant` for the main
checkout's key in `~/.claude.json` (when the service was given a `trust_home`) and in every profile,
one `trust.granted` owner-action row (cause `apply`; one profile and its result per entry, no file
content) and one stderr line `console: trust_granted <cause> <project> <n granted> <n already> <n
failed>`; a failed grant never stops the run, and a resumed approval (Try again, Apply it again)
grants nothing. `close` waits for a grant under way, so its row is kept, and a grant that starts
after `close` began writes nothing (`console: trust_grant_skipped closing`). A result for a profile that no longer exists when the row is
published (an account removal finished meanwhile) is dropped, and a grant left with no result appends
nothing. The run applies the plan (`Adopter.apply`,
acknowledging deletions only when the shown plan lists them; Apply it again passes
`--discard-retained`, and a plan run first has `adopt-project discard` remove every copy kept by a
failed apply of the same repository, so no copy is left behind unnamed) and appends `adoption.step` `applied`,
pushes only the one adoption branch, at the commit apply recorded (`approve.push`), then looks for the branch's pull request
before opening one and, when the open fails, looks once more (a pull request whose answer was lost
is found, never opened twice) and appends `opened`. A failure appends `apply_failed`,
`push_failed` or `open_failed` with plain words; the original error (code, detail, traceback) is one
stderr line `console: plan_approve_error <json>` and never reaches the page, except that a failed
adoption commit's row carries the page-safe `evidence` (`approve.commit_evidence`), shown as the
failure card's lines, while the raw `commit_output` goes only to the `plan_approve_error` line. A step in
`approve.RESUMABLE` is resumed by the next approval (the card's Try again or Apply it again) at the step that
failed: apply is never run twice for a pushed or kept branch, and an `open_failed` step resumes at
the open without pushing again. The console stops between steps and inside every child
and forge call when it closes, appending nothing for the stopped step, so the next approval resumes;
the one exception is the `applied` row, which is appended even when the close has begun, because
apply has already made its branch and a restarted console must not offer a fresh apply.
The console merges only on the owner's Merge (`POST /api/adoption-merge`, ADR-console-088): it
pushes the one branch and opens its pull request, Apply is refused while that pull request is open,
ready or failing, and the forge's required checks keep merge safety. One line `console: plan_approve_ended <step or stopped>` ends the
run. Any other exception is `console: plan_approve_failed <Type>` and 500 `approving failed`.

A `trust.granted` row that leaves a profile `failed` is folded (`folder_trust.failures`, at start,
on append and after retention) into a Check again card (`folder_trust.items`, `trust_items` of the
view) that a later `granted` or `already` for the same root and profile removes, as does the
removal of that profile (an `account.removal` row of outcome `removed` or `removed_signed_out_already`).

`POST /api/trust-check` (#1078, ADR-console-034) is that card's answer. It runs the same checks with
`MAX_TRUST_CHECK_BYTES` (4096) and `folder_trust.parse_check_request`: 400 `bad trust check`. The
service refuses with 409 `folder_trust.NOT_FAILED` and one stderr line `console:
trust_check_refused <reason>`, writing nothing, unless the `(root, profile)` pair is a folded failure
and the profile still has a target (`trust_home/.claude.json` for `default`, else the profile
directory of that name). Otherwise it runs the grant for that one pair on the handler thread
(`_grant_trust`, cause `check`, so `close` waits for it), appends one
`trust.granted` row for that pair and answers `204`. The key is resolved again from the card's root,
never taken from it: a failed row names the checkout path when its key never resolved, and the row
keeps that root, so a granted retry clears the card it answers. Any other exception is `console:
trust_check_failed <Type>` and 500 `checking failed`.

Folder trust at start (#1183, ADR-console-034): when the service is given `trust_at_start`,
`start()` starts `TRUST_START_THREAD`, which reads the registry once with `register.read_fleet` and runs
`_grant_trust` with cause `console-start` for every registered project in every target
(`~/.claude.json` when given a `trust_home`, and every profile), one row per project, in registry
order, off the ingest lock. A pair already trusted reads `already` and is not written; a `failed`
result is a Check again card like any other. It stops between projects once `close` began and
`close` joins it. An unreadable registry grants nothing (`console: trust_start_registry_unreadable`);
a failing project is `console: trust_start_failed <project> <Type>` and the sweep goes on.

`POST /api/adoption-register` (#1055, ADR-console-028) is the Retry of a refused registration
of a merged adoption. It runs the same checks with `MAX_ADOPTION_REGISTER_BYTES` (4096) and
`approve.parse_approve_request`: 400 `bad registration retry`. The service refuses, each as 409
with the text, one stderr line `console: adoption_register_refused <reason>`, appending and
running nothing, in this order: without an adopter, `register.UNAVAILABLE`; while the plan's
registration runs, `register.running(<name>)`; when no opened, merged adoption of that plan has a
refused registration, `approve.NOT_REFUSED`. Otherwise the answer is an empty `204` once the run
is dispatched on a tracked thread (`APPROVAL_THREAD`) that `close` joins, and the run appends its
outcome whatever it is (an identical refusal included, so the card is fresh). Any other exception
is `console: adoption_register_failed <Type>` and 500 `registering failed`.

`POST /api/adoption-merge` (#1338, ADR-console-088) is the owner's Merge on an adoption's card. It
is an owner-only page write (`OWNER_ONLY`; in neither `GUEST_WRITES` nor `MANAGER_WRITES`), so
`write_guard.refusal` runs first and a request without the page's `Origin` and exact token merges
and appends nothing. It runs the same checks with `MAX_ADOPTION_MERGE_BYTES` (4096) and
`approve.parse_merge_request` (`{"plan_id", "number", "commit"}`): 400 `bad adoption merge`. The
service refuses, each as 409 with the words, one stderr line `console: adoption_merge_refused
<words>`, no forge merge call and nothing appended, in this order: without a forge,
`approve.MERGE_UNAVAILABLE`; once the stop is set, `register.STOPPING`; while the plan is in
`_merging`, `approve.MERGING`; when the folded adoption is `opened` and its pull request number or
commit differs from the body's (a card of a replaced pull request), `approve.STALE_CARD`; then
`approve.merge_refusal` of the folded adoption (no pull request the console opened, merged, closed,
not made by the console, unread head, moved head, failing, not ready); the refusal for a plan with
no pull request (a re-applied step) is computed before any slug is read. Then, still outside the
ingest lock, one `forge.pull_request_reading` is taken (the forge's merge call pins only the head, so
a pull request retargeted since the page polled would land the same commit elsewhere): it is
recorded as a poll's reading is, and `approve.merge_refusal` of the refolded adoption decides again
(a reading rejected as stale is never used: a reading that differs from the folded state refuses
`approve.STALE_CARD`, one that names another forge id than the opened step recorded refuses
`approve.FOUND`; a failed read refuses `approve.merge_failure`, and a recorded `merged` also dispatches
registration); the target can still move between that read and the
merge call, which the forge cannot pin. Otherwise
`forge.merge_pull_request(slug, number, commit, cancel=<stop>)` runs outside the ingest lock with
the folded commit, never a head the forge showed; `_merging` holds the plan id from the check until
the outcome is recorded and registration dispatched, and `close` waits for it to be empty before it
closes the log. When the call returned, `_record_reading` appends the `merged` row at that commit,
`register_merged` is dispatched on the approval worker unless the stop is set (a dispatch that raises is one
line `console: adoption_register_dispatch_failed <Type>` and does not change the answer: the poll's
`register_merged` registers the recorded merge), the answer is an empty
`204` and one line `console: adoption_merge_ended <plan_id> merged` ends it. A call that failed
(any exception but `approve.Cancelled`, which refuses `register.STOPPING`) is first one line
`console: adoption_merge_error <json>` (the plan, the number, the exception and, for a `ForgeError`,
its code, detail and transience), then one `forge.pull_request_reading`, recorded as read, never as
requested, and only while no other reading was recorded since it began (a `merged` one always): `merged` at the folded commit and the adoption's base is success as above, `merged` into another branch is 409
`approve.MERGED_ELSEWHERE_BASE`, a reading that names another forge id is `approve.merge_failure(error)`, `merged` at another head is 409
`approve.MERGED_ELSEWHERE` (`merged` with no readable head is `approve.merge_failure(error)`) with
`register_merged` still dispatched, any other reading refuses with `approve.merge_refusal` of the
refolded adoption, else `approve.merge_failure(error)`; a failed re-read is one line `console:
adoption_poll_failed ...` and refuses `approve.merge_failure(error)`. Any other exception is
`console: adoption_merge_failed <Type>` and 500 `merging failed`.

`POST /api/plan-defer` (#1073, ADR-console-030) is the `Not now` of the apply card. It runs the
same checks with `MAX_PLAN_DEFER_BYTES` (4096) and `approve.parse_approve_request`: 400
`bad plan deferral`. The service refuses, each as 409 with the text, one stderr line
`console: plan_defer_refused <reason>`, appending and running nothing, in this order: when the
shown registration has no plan id or another one than the body's, `approve.DEFER_STALE`; when no
apply card is offered for that plan, `approve.NOT_OFFERED`. Otherwise it appends one
`adoption.deferred` row, which is folded into `_deferred` at start and on append, and the answer is
an empty `204`. A plan in `_deferred` gets no apply card until the shown plan id is another one; the
work line is unchanged. It runs nothing else. Any other exception is
`console: plan_defer_failed <Type>: <message>`, then its traceback, and 500 `deferring failed`.

`POST /api/release-card` (#1401, ADR-console-097) is the lead's post of a release card
(`release_card`), an owner-port route that is not a page write: loopback `Host` and the owner-peer
rule as every route, any `Origin` is 403 `origin refused`, a media type other than
`application/json` 415 `json only`, any `Transfer-Encoding` or a length that is not digits 411
`length required`, more than `MAX_RELEASE_CARD_BYTES` (1024) 413 `too large`, and a body
`release_card.parse_post` refuses (anything but `{"commit", "version"}` of a release candidate's
pattern, or exactly `{"commit", "version", "sprint_id", "secret"}` with both strings) 400
`bad release card`. A body naming a sprint is checked first under the ingest lock by
`_manager_sprint`, as a manager's write is: a wrong secret is 403 `secret refused`, an unknown
sprint 409 with its words, each with one stderr line `console: release_card_refused <sprint_id>
<words>` (never the secret) and nothing appended; the checked card's row carries `sprint_id` (never
the secret), and a standing card is returned unchanged whoever posts, so a repost never changes
whom the card names. Under the ingest lock it answers 200
`{"card": <int>, "state": "open" | "approved"}`: the standing card of the pair
(`release_card.standing`, nothing appended) when one is open or approved and posted inside the
retention window (`release_card.live`: the cards the release command still reads), else it appends one
`release_card.posted` row, folds and publishes it and answers its `seq` as `open`. Posting approves
nothing, and each refusal appends nothing. Any other exception is `console: release_card_failed
<Type>: <message>` and 500 `release card failed`.

`POST /api/release-answer` (#1401, ADR-console-097) is the owner's Approve release or Decline on a
release card. It is an owner-only page write (`OWNER_ONLY`; in neither `GUEST_WRITES` nor
`MANAGER_WRITES`), so `write_guard.refusal` runs first (no or a foreign `Origin` 403 `origin refused`,
no or a wrong token 403 `token refused`), then the same JSON and length checks with
`MAX_RELEASE_ANSWER_BYTES` (1024) and `release_card.parse_answer` (`{"card", "answer"}`, `answer`
`approve` or `decline`): 400 `bad release answer`. Under the ingest lock the folded card must exist, be open and be
posted inside the retention window (`release_card.live`), else 409 `release_card.NOT_OPEN` with one stderr line `console: release_answer_refused
<words>`; otherwise it appends one `release_card.answered` row, folds and publishes it, and the answer
is an empty `204`. When the card names a sprint (ADR-console-154) that is open and neither stopped nor ended, the same
append adds one `sprint.messaged` row in its project worded by `release_card.answer_text`, and after the lock is released the
manager is woken as `send_message` wakes it (`_wake_for_message`); a card naming no sprint, or an ended one, appends only the
answered row. The first answer wins: a later one is 409. Each refusal appends nothing. The
cards are folded (`release_card.cards`) at construction and on every append, so a restart shows the
same cards, and the view lists the open live ones through `release_items`; a card past the window is
never answered, never returned for a repost and never listed, between its expiry and the daily
retention pass, so the lead gets a fresh card.

`POST /api/readings` runs the same checks in the same order (loopback `Host`, no `Origin`,
`application/json`, a length, at most `MAX_READING_BYTES`), answers `204` and flushes, and only
then ingests (`ingest_reading`): `capacity.parse_report` keeps the whitelisted members of the body
(a body that is not UTF-8 JSON or not a report is one stderr line `console: reading_unreadable
<message>`; any other failure `console: reading_failed <Type>: <message>`; the handler never
raises). The reading's profile is the profile the console probed under the report's session (below),
else the `profile` of the session the report names when the registry
placed that session under a profile, else the profile its account was last attributed to (the folded
`(account, profile)` pairs of earlier readings), else the reading is dropped with one stderr line
`console: reading_unattributed` and no identifier. No credential file is opened and no subprocess
started to learn a profile. The attributed reading is appended with its `capacity.stop` when it was
a refusal, and published. Every poll of the session registry also lists the profile directories
(`profile_dirs()`, `default_profile_dirs()`: each directory of `profiles/` under
`$CLAUDE_ACCOUNTS_DIR`, else `$HOME/.claude-accounts`; only `is_dir` touches one; only the accounts
among them count, `sessions.account_name`, so the unprofiled `$HOME/.claude` is never listed, probed,
read for sign-in or chosen, #1016) so a profile never
used reads `unknown` and a removed one is no longer listed, and ends by publishing, so a reset that has passed shows within one poll.

Probes (#1009, ADR-console-006): with a `prober` (`probe.prober_for(sys.platform)` from `console.py`;
none elsewhere than Linux), `PROBE_LOOP_THREAD`, started by `start()`, calls `probe_round()` every
`probe_tick_seconds` (`PROBE_TICK_SECONDS`, 15 s). A round takes, under the ingest lock, the profiles
`probe.due_profiles` names (a first probe 30 s after the service started, then one every 600 s, never a
second while one is in flight), gives each a `probe.Probe` with a fresh UUID4 session id, remembers the
id (kept for as long as the probe is pending or running, then for the last `probe.PROBE_MEMORY` (256)
completed probes), and hands each probe, after releasing the lock, to
`probe_dispatch` (default: a new daemon thread named `PROBE_THREAD`) as a job that runs the prober. The
reading a probe's request makes arrives like any other and is credited to the profile probed under that
session id, before the session rule and the account rule. A probe is never a session: a hook whose
`session_id` is a remembered probe id appends nothing, and a registry entry with such an id is dropped
before `sessions.poll_changes`. A prober that raises `probe.ProbeFailed` is one stderr line `console:
probe_failed <profile> <kind>`, any other exception `console: probe_failed <profile> <Type>` (never its
message), without `<profile> ` for a colleague's profile; nothing is appended, so the last reading stays, and the profile's mark is released only once
the prober has returned or raised. A round that escapes is one stderr line `console: probe_round_failed
<Type>: <message>`. `close()` sets the stop event every `probe.Probe` carries and joins the probe loop and
the default dispatch's workers, so a probe still running is killed and reaped (`probe.py`'s Stop) before
it returns, and a probe not yet started runs nothing. The service keeps in memory, per profile, the latest outcome of its probe (issue 2466): the `probe.KINDS` kind of a `probe.ProbeFailed`, or no kind for any other exception (its type name stays on stderr), set when the job ends unless the stop is set, replaced when the next probe is marked in flight and dropped with a profile that leaves the list (a name listed again starts unread); a restart forgets it. A probe that returned without failing is remembered as returned until the next is marked. With a prober the published view's `capacity_view` gets `reads` from it: a profile in flight is running, else failed with its kind, else (no probe has returned for it) not run, with `probe.next_due` as the next read time; a profile whose probe returned has no read. `_dispatch_probes` publishes the marked probes as running and, when it fails, publishes again once it frees their marks; the end of each probe job publishes, so running and the outcome show at once. The service starts no client itself and opens no
credential file: the prober,
the sign-in reader, the sign-in runs and the account adder are the only seams that run a subprocess.

Sign-in (#1010, ADR-console-022): with a `signin_reader` (`signin.reader_for(sys.platform)` from
`console.py`; none elsewhere than Linux) the same probe job, under the same in-flight mark, schedule and
stop event, first reads the profile's sign-in with the same `probe.Probe`, then runs the prober when
there is one; a service with a reader and no prober still runs the loop and its rounds. The answer is
appended as one `signin.reading` row only when its `(state, ends_at, account)` differs from the folded
one (a profile with no folded sign-in counts as different), then folded and published. A `signin.StatusFailed`
is one stderr line `console: signin_unknown <profile> <kind>`, any other exception `console:
signin_unknown <profile> <Type>` (never its message); both record `unknown`, so the last answer wins
and an unknown sign-in asks nothing. A stop set during the read records nothing, and a reader that
fails never stops the prober of the same job. The published view and the manager's launch choice are
given the sign-ins, so a signed-out profile is never launched; the quota wait reads the capacity without them.

Sign-in runs (#1026): with `signin_runs` (`signin_run.runs_for(sys.platform)` from `console.py`, called
once as `signin_runs(on_end=...)`; none elsewhere than Linux) the owner starts a profile's own client
login from the page. Every status read of a profile takes a ticket first, and a reading is recorded
only when no reading from a later-ticketed read was recorded before it, so a scheduled read that
finishes after the exit read never overwrites it. When a run's client ends (on its watcher thread,
nothing when `close()` ended it) the service reads the profile's status once at once, with the same
reader and a stop-bound `probe.Probe`, and records the reading by the same rule; a failed end read is
one stderr line `console: signin_end_read_failed <profile> <kind or Type>` and records nothing, so the
profile's earlier reading, its open item and its Sign in action stay. The outcome is `timed_out` or
`cancelled` as the run ended, and for an exit `signed_in` only when the exit status was 0 and that
read says signed in, else `failed`. One `signin.ended` row, carrying the attempt of its start, is then
appended and the view's `signin_runs` is `running` for a live run's attempt, else the folded end. A
thread `SIGNIN_THREAD` calls `expire_signins()` every `SIGNIN_TICK_SECONDS` to enforce the run
deadline. A run that ends `signed_in` then starts one allowance probe of its profile at once (#2465): the round's probe job
with its in-flight mark and stop event, reserved with the end row and run without a second sign-in read, none while a probe of the
profile is in flight or without a prober, and the profile's next scheduled probe is a full round after it; any other end starts none. No row, stderr line, view or stream frame carries a link or a code; the link is in the start, add and link answers only.

The manager's route, `POST /api/brief`, is not a page write: it carries no token and the sprint's
secret takes the token's place. After the loopback `Host` check it runs the hook route's body checks
(`_checked_length(MAX_BRIEF_BYTES)`, 32768: any `Origin` is 403 `origin refused`, a media type that
is not `application/json` 415 `json only`, a length that is not ASCII digits 411 `length required`,
one over the limit 413 `too large`, the body unread), reads the body and runs
`sprints.parse_brief_request` (a body it does not accept is 400 `bad brief`), then `send_brief`, or
`check_brief` when the body carries `"dry_run": true` (the answer is then 200 `application/json`
`{"checked":true}` and nothing is appended, published or written). A
`sprints.SecretRefused` is one stderr line `console: brief_refused <sprint_id> secret refused` and
403 `secret refused`; any other `sprints.Refused` is `console: brief_refused <sprint_id> <reason>` and
409 with the reason; any other exception is `console: brief_failed <Type>: <message>` and 500 `brief
failed`. Success is 200 `application/json` `{"version":<n>}`. Every refusal is `text/plain`, one line,
closes the connection and appends nothing.
`GET /api/sprint-status?sprint_id=<id>` carries no write guard: its query must hold exactly one
parameter, `sprint_id`, matching `sprints.SPRINT_ID` (else 400 `bad sprint`); an id that is neither
open nor withdrawn is 404 `this sprint is not known`; else 200 `application/json`,
`sprint_status(sprint_id)` as compact JSON with sorted keys.

Briefs (#887): `send_brief(sprint_id, secret, brief)`, under the ingest lock, raises
`Refused(NOT_OPEN)` unless the sprint is open, `SecretRefused` unless `sprints.read_secret` holds a
secret equal (`hmac.compare_digest`) to the presented one, then applies `sprints.checked_brief`
(the six parts, `title` first, then a `pictures` list; the secret is checked before the parts), then
refuses each picture, from 1, that the sprint did not store (`sprints.PART_PICTURE_UNKNOWN`, or
`PART_PICTURE_FOREIGN` when another sprint did) or whose file is gone, with `owner` "brief". A brief
may carry up to eight `pictures` members as a question's round does (`picture`, `line`, `pair`).
The checks and the append all run under the ingest lock every sweep holds, and a refusal leaves
every picture file's age as it was. It appends exactly one `brief.sent` row `{"sprint_id",
"version", "goal", "brief"}` with the version one above the folded brief's (1 for none), plus the
top-level `"pictures"`, the unique ids in first-seen order, only when the brief names any (that
list keeps the files from the sweep); a brief with none logs exactly the six parts. It folds and
publishes, and returns the version. `recap` shows only the six parts. A brief after an approval or a reply replaces
the decision: the sprint waits again. `approve_brief(project_id, sprint_id, version)` and
`reply_brief(project_id, sprint_id, version, reply)`, under the lock, raise `Refused(NOT_OPEN)`
unless the sprint is open and belongs to that project, `NOT_WAITING` when it has no brief, `REPLACED`
when `version` is not the folded brief's, `NOT_WAITING` when its decision is not `none`, and for a
reply `sprints.checked_reply`; each appends exactly one `brief.approved` row `{"sprint_id",
"version", "goal"}` or `brief.replied` row with the reply exactly as sent. `sprint_status(sprint_id)`,
under the lock, is `{"sprint_id", "decision", "version", "reply"}`: `none`, `approved` or `changes`
for an open sprint (`reply` only with `changes`), `withdrawn` for an id in `_withdrawn` (the
`sprints.withdrawn_ids` fold of the log, kept beside the sprints), else `Refused(UNKNOWN)`. The
secret, presented or stored, appears in no stderr line, answer, view or row.

Messages (#889): `send_message(project_id, sprint_id, text, typed=False)`, under the ingest lock, raises
`Refused(NOT_OPEN)` unless the sprint is open and belongs to that project, then applies
`sprints.checked_message`; it appends exactly one `sprint.messaged` row `{"sprint_id", "goal",
"text"}` (and `"typed": true` when the page's Tell box sent it, ADR-console-149) with the text exactly as sent, folds and publishes, and returns the row's `seq`, the
message's id. An approval and a change request need no new code to become messages: the fold makes
them of the `brief.approved` and `brief.replied` rows. `POST /api/inbox` and `POST
/api/message-reply` are manager writes dispatched like `/api/brief`, before `PAGE_WRITES`:
`_checked_length(MAX_INBOX_BYTES)` (4096) or `_checked_length(MAX_MESSAGE_REPLY_BYTES)` (16384),
a body the parser does not accept is 400 `bad inbox` or `bad message reply`, a
`sprints.SecretRefused` is `console: inbox_refused <sprint_id> secret refused` or `console:
message_reply_refused <sprint_id> secret refused` and 403 `secret refused`, any other
`sprints.Refused` the same prefix with the reason and 409, any other exception `console:
inbox_failed <Type>: <message>` or `console: message_reply_failed <Type>: <message>` and 500
`inbox failed` or `message reply failed`. A read is two steps (#2462, ADR-console-119).
`read_inbox(sprint_id, secret, confirms)`, under the lock, is `_manager_sprint` (`NOT_OPEN`, then
`SecretRefused`), then `sprints.unread` (never a replied message, #2496); when that is not empty it appends exactly one
`sprint.fetched` row `{"sprint_id", "through": <last id>, "covers": [<ids>], "confirms": <bool>}`
in the same locked section and answers 200 `application/json` `{"messages": [...]}` of
`sprints.inbox_entry` dicts in id order (built before this fetch's row: one returned before carries `"repeat"`, the count of earlier fetches), as `json.dumps(answer, sort_keys=True, separators=(",",
":"))`. It appends no `sprint.read`: the message stays unread, so a reply that never reached the
manager, a timeout or a console stop between the two steps leaves it to the next fetch, whole.
A fetch with `confirms` false or absent (a reader built before #2462, which never confirms) is also a second,
implicit confirmation path: in the same locked section, the messages it returns that an earlier
`sprint.fetched` row already covered (`fetches` of 1 or more in the fold) are covered by one more
`sprint.read {"sprint_id", "through", "covers"}` appended after this fetch's own row, so the old reader's
second read confirms them and the unconfirmed-read nudge stops; the fold treats it as any `sprint.read`.
`POST /api/inbox` takes an optional bool `confirms` (`sprints.parse_fetch_request`; absent is false).
`POST /api/inbox-confirm {sprint_id, secret, through[, covers]}` (`INBOX_CONFIRM_PATH`, a manager write with
`_checked_length(MAX_INBOX_CONFIRM_BYTES)`; 400 `bad inbox confirm`, 403 `secret refused`, 409 with
the reason, 500 `inbox confirm failed`, each with a stderr line like the inbox route's) calls
`confirm_read(sprint_id, secret, through, ids)`: under the lock, `_manager_sprint`, then
`Refused(NOT_SENT)` unless `through` and every id of `covers` (`ids`, the ids the reader printed, which
the `sprint inbox` command always sends) is a message of the sprint with `fetches` of 1 or more (judged from the logged `sprint.fetched`
rows, so a restart does not lose it, and a confirmation keeps it, so a repeated one answers `{"covers":[]}`, #2496), then exactly one
`sprint.read` row `{"sprint_id", "through", "covers": [<ids>]}` over the fetched, unread messages
named by `ids`, or up to `through` when the request has none, and 200 `{"covers": [<ids>]}`; a repeated confirmation appends nothing and answers
`{"covers":[]}`. `answer_message(sprint_id, secret,
message_id, reply)`, under the lock, is `_manager_sprint`, `Refused(UNKNOWN_MESSAGE)` unless
`message_id` is one of the sprint's messages, `sprints.checked_reply`, then exactly one
`sprint.answered` row `{"sprint_id", "message", "reply"}` with the reply exactly as sent; it
answers 200 `{"at": <row at>}`. A reply exactly equal to a reply already stored to the same message (no time window) appends nothing and answers
200 `{"at": <that first reply's at>, "repeat": true}` (`reply_sent`, #2473, ADR-console-122). Every refusal appends and publishes nothing, and neither the
secret nor the owner's text appears in a stderr line.

Recap (#893): `POST /api/recap` is a manager write dispatched like `/api/inbox`, before `PAGE_WRITES`:
`_checked_length(MAX_RECAP_BYTES)` (4096; any `Origin` is 403 `origin refused`, a media type that
is not `application/json` 415 `json only`, a bad length 411 and one over the limit 413), a body
`sprints.parse_inbox_request` does not accept is 400 `bad recap`, a `sprints.SecretRefused` is
`console: recap_refused <sprint_id> secret refused` and 403 `secret refused`, any other
`sprints.Refused` the same prefix with the reason and 409, any other exception `console:
recap_failed <Type>: <message>` and 500 `recap failed`. `recap(sprint_id, secret)` runs under the
ingest lock and is `_manager_sprint` (`NOT_OPEN`, then `SecretRefused`) and a read: it appends
nothing, publishes nothing and marks nothing read. It answers 200 `application/json`,
`json.dumps(recap, sort_keys=True, separators=(",", ":"))` of `{"sprint_id", "goal", "brief",
"report", "live_faults", "unread"}`: `brief` is null until a brief is sent, else `{"version", "decision" ("none",
"approved" or "changes"), "reply" (the owner's words, or null), "parts"}` of the latest version;
`report` is null until a report is sent, else the last report `{"at", "status", "phase",
"milestone", "tracker_url", "issues": [{"issue", "stage"}, ...], "inbox", "next"}` and the
`wait_until`, `wait_reason`, `paused` and `wait_helper` (`{"kind", "id"}`, #2490) the report states, only when it states them (#1380), which a newer
brief does not remove; `live_faults` is `[sprints.fault_entry(f) for f in sprints.open_faults(sprint)]`,
the sprint's standing live-fault declarations in id order; `unread` is the number of the owner's messages not yet read.

Questions (#891): `POST /api/ask` is a manager write dispatched like `/api/brief`, before
`PAGE_WRITES`: `_checked_length(MAX_ASK_BYTES)` (65536: any `Origin` 403 `origin refused`, 415, 411,
413), a body `sprints.parse_ask_request` does not accept is 400 `bad round`, a `sprints.SecretRefused`
is `console: ask_refused <sprint_id> secret refused` and 403 `secret refused`, any other
`sprints.Refused` is `console: ask_refused <sprint_id> <reason>` and 409 with the reason, any other
exception is `console: ask_failed <Type>: <message>` and 500 `ask failed`; success is 200
`application/json` `{"questions":<n>,"round":<id>}` (sorted keys, compact), with `"no_steps"` (#2343: `card_parts.no_steps`, `[{"index":<i>,"lacks":[...]}]`) only when a question lacks steps; the round is taken all the same, and one whose questions all have steps answers as before. `ask_questions(sprint_id,
secret, round_)`, under the ingest lock, is `_manager_sprint` (`NOT_OPEN`, then `SecretRefused`),
`Refused(NOT_STARTED)` unless the sprint's brief is approved, `Refused(ENDED)` unless
`sprints.takes_questions` (a stopped, closed or ended sprint asks no more), `sprints.checked_round`
(each ask, context, option and optional card part (`what`, `why_you`, `steps` and `after`, #1798) within its limit, else `Refused` names the limit and nothing is
logged), then for each question `n` and picture `m` (from 1) `Refused(PICTURE_FOREIGN)` when the
picture is not among the sprint's own stored pictures but another sprint has stored it, else
`Refused(PICTURE_UNKNOWN)` when no sprint has, then `Refused(PICTURE_UNKNOWN)` when
`pictures.present` finds no regular file for it (the check writes nothing and runs under the lock
every sweep holds; a sprint's own pictures also include those a kept `questions.asked` row names, so
retention does not end the ownership), then, for a round identical to the sprint's still-open round (every question of one round open, the same questions in the same order, the same blocker, none with `replaces`, pictures compared by stored content, left out of the comparison for a dry run without `uploading`: `sprints.repeated_round`, ADR-console-122, #2473), it appends nothing and answers 200 with that round's id and size and `"repeat":true`, else `Refused(REPEATS_OPEN)` (#2307) for the first question
whose ask equals that of an open question its own `replaces` does not name (a twin already open beside the question it replaces, with that very ask, is no repeat unless `sprints.unchanged` finds the replacement equals that twin, #2343), then `Refused(REPLACES_UNCHANGED)` (#2332) for the first question whose `replaces` names an open question that
`sprints.unchanged` finds it equals (nothing to change: the open card stays as it is; not for a dry run without `uploading`, whose
question lacks its file members); it appends exactly one
`questions.asked` row `{"sprint_id", "goal", "blocker", "questions"}` (the checked round) plus a
top-level `"pictures"`, the round's unique picture ids, only when the round names any (the sweep
keeps those pictures), folds,
publishes and returns the row's `seq` (the round's id) and the question count; it nudges nobody.
A body that also carries `"dry_run": true` runs every one of those refusals through `check_round`
(the same `_checked_ask` under the same lock) and appends and publishes nothing; the 200 answer is
`{"questions":<n>}` without a round, and with the same `no_steps` member (`sprint ask` sends its round without its `file` members first, so a refusal comes before any upload). A dry run may also carry `"uploading": [<picture id>, ...]`, unique
picture ids (an empty list included: the round is whole) and only beside `dry_run` (else 400 `bad round`): `check_round(sprint_id, secret, round_,
uploading)` passes them to `_checked_ask`, which skips the ownership check (`PICTURE_FOREIGN`,
`PICTURE_UNKNOWN`) for exactly those ids, the ones the command is about to upload; every other picture is
checked as above. The round's picture rule (#1092), `Refused(LOOK_WITHOUT_PICTURE)`
for the first question whose ask or context names screenshots, a `.png` file or a screenshots folder
and carries no picture, and `LOOK_PAIR` for a look card without its before and after pair (the console passes `after_only=True`: a card with no `before` needs only its after picture), are `sprints.checked_round`'s, and for a look card whose pictures
mark an `after` and no `before`, `look_card.shoot_refusal` (#2707) refuses what the engine's recorded shoot does not list by picture id (the sha256 the shoot recorded on the stop), as `sprint ask` does, and sets the shoot's line on its `after` picture; a dry
run passes `files_withheld` and skips them only without `uploading` (a body whose round has its `file` members left out,
which `sprint ask` has already judged whole); with `uploading`, even empty, the round is whole and both rules apply.
`answer_question(project_id, sprint_id, round_id, index, choice, text)`, under the lock, raises
`Refused(NOT_OPEN)` unless the sprint is open and of that project, `ENDED` unless
`sprints.takes_questions`, `UNKNOWN_QUESTION` unless
`(round_id, index)` is one of its questions, `ANSWERED_ALREADY` when it is answered, with a choice
`NOT_AN_OPTION` unless it indexes an option, with text whatever `sprints.checked_message` refuses,
and with a choice whose option is in the question's `needs_words` and no text `WORDS_NEEDED`, and with the
question's `look.approve` and a text `answer.LOOK_WORDS_REFUSED`, with its `look.fix` and no text
`answer.LOOK_FIX_WORDS` (#2754, before the `needs_words` check; its `look.changes` is never held to `needs_words`), with its fix or changes and text holding a null character `answer.LOOK_WORDS_UNPOSTABLE` (nothing appended: `gh` cannot carry it);
the answer is the option or the text exactly (the option when both are given), `chosen` the option
or None, `differs` is `chosen` not being the recommendation. It appends exactly one
`question.answered` row `{"sprint_id", "goal", "round", "index", "question", "answer", "chosen",
"recommended", "differs"}`, plus `"words"` (the checked text) only when a choice and text were
both given, folds, publishes, nudges the manager as `send_message` does and returns the row's `seq`, the message's id.
Every refusal appends and publishes nothing, and neither the secret nor the owner's text appears in a stderr line.

Withdraw (#1099): `POST /api/withdraw-question` is a manager write dispatched like `/api/ask`, before
`PAGE_WRITES`: `_checked_length(MAX_WITHDRAW_QUESTION_BYTES)` (4096: any `Origin` 403 `origin refused`,
415, 411, 413), a body `sprints.parse_withdraw_question_request` does not accept (`sprint_id`, `secret`,
`round`, `index`) is 400 `bad withdraw question`, a `sprints.SecretRefused` is `console:
withdraw_question_refused <sprint_id> secret refused` and 403 `secret refused`, any other
`sprints.Refused` is the same prefix with the reason and 409 with the reason, any other exception is
`console: withdraw_question_failed <Type>: <message>` and 500 `withdraw question failed`; success is
200 `application/json` `{"index":<i>,"round":<r>}` (sorted keys, compact). `withdraw_question(sprint_id,
secret, round_id, index)`, under the ingest lock, is `_manager_sprint` (`NOT_OPEN`, then
`SecretRefused`), `Refused(ENDED)` unless `sprints.takes_questions`, then `sprints.withdrawable`
against every other folded sprint (`QUESTION_FOREIGN` or `UNKNOWN_QUESTION`, `ANSWERED_ALREADY`,
`WITHDRAWN_ALREADY`); it appends exactly one `question.withdrawn` row `{"sprint_id", "goal", "round",
"index", "question"}` (the ask), folds, publishes and returns the row's `seq`; it nudges nobody, and a
refusal appends and publishes nothing. A round's question may carry `"replaces": {"round", "index"}`:
`_checked_ask` (so `check_round`, the dry run, too) runs `sprints.withdrawable` for each mark, a refusal
being `Refused(REPLACES_REFUSED)` naming the question's number, the pair and the reason, and
`REPEATS_OPEN` as above, then (#2332) `Refused(REPLACES_UNCHANGED)` for a replacing question that equals the
open question it names (`sprints.unchanged`), after `REPEATS_OPEN`; `ask_questions` appends the one `questions.asked` row, which carries the marks and withdraws what they name in the fold, and no other row; for each card of a new round that marks pictures `unchanged` the console does not match to an approved card (`card_entries.matched_unchanged`, issue 2674) it then writes one stderr line `console: look_unchanged_shown <sprint> <round> <index>: <ids>` (the distinct ids, in card order), and a round answered as `again` writes none. `answer_question` answers a
question the manager took back (withdrawn or replaced) with `Refused(TAKEN_BACK)`, checked after
`NOT_OPEN` and before `ENDED` (withdrawing a done sprint's last open question ends the sprint, and the
owner is still told why), appending no row and storing no message; a question not taken back in an ended sprint is still `ENDED`.

Notices (#1117, ADR-console-044): `POST /api/notice`, `POST /api/notices` and `POST
/api/withdraw-notice` are manager writes dispatched like `/api/withdraw-question`, before
`PAGE_WRITES`, each through `_checked_length` with its own limit (`MAX_NOTICE_BYTES` 16384,
`MAX_NOTICES_BYTES` 4096, `MAX_WITHDRAW_NOTICE_BYTES` 4096: any `Origin` 403 `origin refused`, 415,
411, 413 `too large`). A body `sprints.parse_notice_request` (`sprint_id`, `secret`, `notice`),
`sprints.parse_inbox_request` (`sprint_id`, `secret`) or `sprints.parse_withdraw_notice_request`
(`sprint_id`, `secret`, `notice`) does not accept is 400 `bad notice`, `bad notices` or `bad withdraw
notice`; a `sprints.SecretRefused` is `console: <route>_refused <sprint_id> secret refused` and 403
`secret refused`; any other `sprints.Refused` is the same prefix with the reason and 409 with the
reason; any other exception is `console: <route>_failed <Type>: <message>` and 500 `notice failed`,
`notices failed` or `withdraw notice failed`. `<route>` is `notice`, `notices` or `withdraw_notice`.
The reason is always one of `sprints.py`'s fixed refusal texts, which never carry a key or value the
manager sent, so every stderr line is one line and neither the secret nor the notice text is printed.
Success is 200 `application/json` (sorted keys, compact): `{"notice":<id>}` for a post (the new row's
`seq`) and a withdrawal (the withdrawn id), `{"notices":[<sprints.notice_entry>...],"overlaps":
[<sprints.claim_overlaps of those entries>...]}` for the list.
`post_notice(sprint_id, secret, notice)`, under the ingest lock, is `_manager_sprint` (`NOT_OPEN`, then
`SecretRefused`), then `sprints.postable_notice` against every other folded sprint, with a folder test built from the
sprint's project root (a stat per part of a claim's `what`, so a claim naming a directory is refused; a project not
registered has no folder); it appends exactly one `notice.posted` row (project the sprint's project) `{"sprint_id",
"goal", "notice": <checked>}`, folds, publishes and returns the row's `seq`; a checked notice identical to an open notice of the sprint (`sprints.repeated_notice`, no time window) appends nothing and answers 200 `{"notice": <that id>, "repeat": true}` (ADR-console-122, #2473). `withdraw_notice` is `_manager_sprint`
then `sprints.withdrawable_notice` (first against one `_reads` snapshot without `_ingest`: a refusal `NOTICE_ENDED` answers at once, final because `withdrawn_at` and `ended_at` are never cleared, ADR-console-126; any other outcome takes the locked path); it appends exactly one `notice.withdrawn` row `{"sprint_id", "goal", "notice":
<id>}` and returns the id. `list_notices` is `_manager_sprint` then `sprints.project_notices` over every folded sprint
of the project, and appends and publishes nothing. None of the three nudges anybody, and none calls `tick`,
`owner_path` or any other tracker writer; a refusal appends and publishes nothing.

Problems (#2489, ADR-console-139): `POST /api/problem` is a manager write dispatched like `/api/live-fault`, before
`PAGE_WRITES`, through `_checked_length(MAX_PROBLEM_BYTES)` (16384: any `Origin` 403 `origin refused`, 415, 411, 413
`too large`). A body `problems.parse_request` does not accept (`{"sprint_id", "secret", "problem": {kind, what,
evidence}}` or `{"sprint_id", "secret", "closed": <id>}`, a kind outside `problems.KINDS`, a bad `what` or `evidence`) is
400 `bad problem`; a `sprints.SecretRefused` is `console: problem_refused <sprint_id> secret refused` and 403; a
`sprints.Refused` (the sprint is not open, or the id is unknown, one the sprint cannot see, or already closed) is
`console: problem_refused <sprint_id> <reason>` and 409 with the reason; any other exception is `console:
problem_failed <Type>: <message>` and 500 `problem failed`. No stderr line carries the secret or the evidence. Success
is 200 `application/json` (sorted keys, compact): `{"count":<n>,"problem":<id>}` for a report and `{"problem":<id>}`
for a close. `report_problem(sprint_id, secret, problem)`, under the ingest lock, is `_manager_sprint`, then
`problems.checked`, then exactly one `problem.reported` row (project the sprint's project) `{"sprint_id", "goal",
"problem": {kind, what, evidence}}`, folded into `_problems` by `problems.fold` (at start and in `_fold`); it answers the
key's open entry's id and count. `close_problem(sprint_id, secret, id)` is `_manager_sprint`, then `problems.closable`,
then exactly one `problem.closed` row `{"sprint_id", "goal", "problem": <id>}`. No view, card or sprint fold reads the
rows, so a report leaves every published card as it was.

`POST /api/problems` (#2489) is a manager read dispatched like `/api/notices`, through `_checked_length(MAX_PROBLEMS_BYTES)`
(4096) with `sprints.parse_inbox_request` (`sprint_id`, `secret`); a bad body is 400 `bad problems`, a wrong secret 403, a
sprint that is not open 409 with the reason, any other exception 500 `problems failed`. `list_problems(sprint_id, secret)`
takes no `_ingest`: it checks the secret against one `_reads` snapshot and answers `{"problems": [{"problem", "kind",
"count", "what"}]}` (sorted keys, compact), the snapshot's open entries the sprint sees (`problems.visible_entries`: every
`environment` and `credential` problem of the host, and the `task` and `tool` problems this sprint reported), oldest first,
without the evidence. It appends and publishes nothing. A console from before this route answers it 404, which `sprint
inbox` reads as no block.

Live faults (#1432): `POST /api/live-fault` is a manager write dispatched like `/api/notice`, before `PAGE_WRITES`,
through `_checked_length(MAX_LIVE_FAULT_BYTES)` (16384: any `Origin` 403 `origin refused`, 415, 411, 413 `too large`),
so it is owner-only on the guest port. A body `sprints.parse_live_fault_request` (`sprint_id`, `secret`, `fault`) does
not accept is 400 `bad live fault`; a `sprints.SecretRefused` is `console: live_fault_refused <sprint_id> secret
refused` and 403 `secret refused`; any other `sprints.Refused` is the same prefix with the reason and 409 with the
reason (a fixed `sprints.py` text: neither the secret nor the evidence text is printed); any other exception is
`console: live_fault_failed <Type>: <message>` and 500 `live fault failed`. Success is 200 `application/json` (sorted
keys, compact) `{"fault":<id>}`, the new row's `seq`. `declare_live_fault(sprint_id, secret, fault)`, under the ingest
lock, is `_manager_sprint` (`NOT_OPEN`, then `SecretRefused`), then `sprints.declarable_fault`; it appends exactly one
`fault.declared` row (project the sprint's project) `{"sprint_id", "goal", "fault": <checked>}`, folds, publishes and
returns the row's `seq`. It nudges nobody and calls no tracker writer; a refusal appends and publishes nothing.

The owner withdraws a live fault (#1432): `POST /api/live-fault-withdraw` (`{"project_id", "sprint_id", "fault"}`, at
most `MAX_LIVE_FAULT_WITHDRAW_BYTES` 4096) is a page write, so it passes `_page_write`'s guard before any body is read
(no or a foreign `Origin` 403 `origin refused`, a missing or wrong token 403 `token refused`, nothing appended) and is
owner-only on the guest port. A body `sprints.parse_live_fault_withdrawal` does not accept is 400 `bad live fault
withdrawal`; a `sprints.Refused` is 409 with the reason and the one line `console: live_fault_withdraw_refused
<sprint_id> <reason>`, where `<sprint_id>` is the id the parser checked as 16 lowercase hex and `<reason>` a fixed
`sprints.py` text: the request's `project_id`, which may hold any text, is never printed; any other exception is
`console: live_fault_withdraw_failed <Type>: <message>` and 500 `live fault withdrawal failed`. Success is 204.
`withdraw_live_fault(project_id, sprint_id, fault_id)`, under the ingest lock, takes the folded sprint (`NOT_OPEN` when
there is none or its project is not `project_id`), then `sprints.withdrawable_fault` (unknown or already withdrawn),
and appends exactly one `fault.withdrawn` row (project the sprint's project) `{"sprint_id", "goal", "fault": <id>}`,
folds, publishes and returns the id. It applies no stop or end gate: the owner withdraws a declaration of an ended
sprint too. It nudges nobody and sends no message; a refusal appends and publishes nothing.

Owner notice nudges (#1120, ADR-console-044): with a nudger, `post_owner_notice` records, still under the lock, in
`_notice_due[sprint_id]` the new row's seq for each sprint of the project with `sprints.takes_notices` and `_reachable`
(every `_nudgeable` condition but the unread message), and reserves in `_nudging` and dispatches
`_dispatch_notice_nudge` after the lock each of them not already reserved; a reserved sprint keeps the due notice for
later. `_nudge` and `_notice_nudge` pop the due id (`covered`) in their first lock block, so a nudge started after the
post covers it: one relay carries a queued message and a notice together, and a notice posted after that start is due
again. A failed message send puts `covered` back. Wherever either ends a reservation without scheduling a message
re-nudge, `_notice_follow` reserves the sprint again when a notice is still due (and drops it for a stopping service,
no nudger or a sprint no longer reachable), and the notice nudge is dispatched; `renudge` drains `_notice_due` the same
way for a sprint another holder (a wake, an idle nudge, a takeover) released without looking. `_notice_nudge` sends the
same fixed sentence through `_reach`, the routing `_nudge` shares (listing, wake settings, quota recheck, relay or
wake, `UNKNOWN_SESSION`), then appends one `notice.nudged {sprint_id, notice, route, ok[, reason][, listing_failed]}`
row for the sprint's project (a failure also prints `console: notice_nudge_failed <sprint_id> <reason>`); the row is
not kept and nothing folds it. A notice nudge is never retried after its own attempt, counts no `failed_nudges`, sets
no `last_nudge_at` and delivers no message; one that cannot be dispatched is the same row with route null and the
reason `the nudge could not start: <Type>: <message>`, and the post still answers 204.

Permit (#1377, #1401, ADR-console-094): `POST /api/permit` is a manager write dispatched beside `/api/notices`
through `_checked_length(MAX_PERMIT_BYTES)` (16384). Its body is `sprints.parse_permit_request`'s `{"sprint_id",
"secret", "phase": "judge" | "landed", "session_id", "tool_use_id", "command"}`, else 400 `bad permit`; a
`sprints.SecretRefused` is 403 `secret refused`, any other `sprints.Refused` 409 with its reason, any other
exception 500 `permit failed`, each with one stderr line `console: permit_refused <sprint_id> <reason>` or `console:
permit_failed <Type>: <message>`. Success is 200: phase `judge` answers `{"decision": "allow" | "deny" | null,
"reason": <str>}` and phase `landed` `{"recorded": <bool>}`. `permit(sprint_id, secret, session_id, tool_use_id,
command)` answers a `permit.Verdict`: under the ingest lock it checks the secret (`_manager_sprint`), returns no
decision (`decision` None, no row) for a command `permit.mentions` rejects (a command running a release is a mention:
the plain `release transaction run` is `allow` with verb `release` and target `{"commit", "version"}` and reads no
forge; abandon and dispose are `deny` with `permit.NO_ABANDON` and `permit.NO_DISPOSE`, whatever the program is named),
and denies `permit.NOT_ACTIVE` unless the sprint is `STARTING` and `sprints.takes_questions` (no closing, no stop
request, no stop, and not ended by a done report), and `permit.NOT_MANAGER` unless `manager.is_manager_session` admits
`session_id`. It takes the grant from the sprint (`issues`: the newest report's issues that a delivery of the manager's
own session carries, as `SprintState.delivered` records them, so a delivery run the console has since cleaned up still
counts, or that an engine run the manager's session started carries (`engine_runs.sprint_started`, issue 2166);
`others`: the issues the newest report of every other open sprint of the project lists) and, off the lock, the
project's slug (`slug_of`), branch pattern (`branch_pattern_of`) and merge binding (`merge_binding_of`), and from its
own `permit.judged` rows (`permit.rerun_record`, folded) and the reruns those engine runs made themselves
(`RunState.delivery_reruns`, listed first) each head's allowed reruns in the project (`Grant.reruns`, ADR-console-106,
ADR-console-108), judges with `permit.judge` over `permit.memoized(permit_forge)`, then under the lock again takes the
sprint, its checks and the grant afresh and judges once more over the memo's frozen replay: any refusal, any difference
or any read the memo did not hold is `permit.MOVED`. Each decided verdict appends one `permit.judged` row under that
lock `{"sprint_id", "session_id", "tool_use_id", "repo", "verb", "decision", "reason", "target"}` (an allowed rerun adds
`"rule"`, `permit.rule_member`); an allowed merge or rerun is also remembered by `permit.landing_key` with the service's
clock. `permit_landed(sprint_id, secret, session_id, tool_use_id, command)` is True, and appends one `permit.landed` row
of the same members less `"decision"` and `"reason"` (`target` `{"pr", "head"}` for a merge, `{"run"}` for a rerun),
only when the command is exactly that merge or the granted rerun and its call's allow was judged at most
`PERMIT_LANDED_SECONDS` (30 minutes) ago and has not landed; otherwise it is False and appends nothing.

An approved action (`action_permit`): a body with a `nonce` is a signed body that carries no secret and no
command text, which `action_permit.reply` answers through `permit_action` and `permit_action_landed`; only
that body decides an action: `permit` for a command that names no granted verb still has no decision and no row.

Permission card (#1424, `prompt_card`): `POST /api/permission-prompt` is a manager write dispatched beside
`/api/permit` through `_checked_length(MAX_PROMPT_BYTES)` (262144: twelve bytes for each of the
`prompt_card.MAX_COMMAND_CHARS` characters a command may have, as JSON escapes them, and 65536 more for the
rest); its body is `prompt_card.parse_ask`'s, else 400
`bad permission prompt`; a `sprints.SecretRefused` is 403, any other `sprints.Refused` 409, any other
exception 500 `permission prompt failed`, with one stderr line `console: permission_prompt_refused
<sprint_id> <reason>` or `console: permission_prompt_failed <Type>: <message>` (no line carries the command
or the secret). The body carries no secret: `prompt_secret` (the ingest lock; an unknown sprint is 409, a sprint
with no secret file or an `auth` that does not match 403) recomputes the request's `auth` from the secret it holds
(`prompt_card.request_auth` over the body's `signed_bytes`) and returns the secret to the handler, which then calls
the methods below with it. Success is 200 `{"prompt": <int|null>, "state": <str>, "mac": <hex>}`: phase `ask` calls
`ask_prompt`, `wait` `prompt_state` and `close` `close_prompt`, and `mac` is `prompt_card.reply_mac` for the request's
nonce, which the hook checks before it honours the reply, so whatever else listens on the port neither learns the secret
nor has a decision honoured. The `state` of a prompt the console closed
(`prompt.closed`, reason `ended`) is `ended`, not `closed` (`prompt_card.wire_state`), so the hook can say why. Each holds the ingest lock for its check, append and fold. `ask_prompt`
checks the secret first, then answers `(None, <state>)` and appends nothing when `prompt_card.ask_refusal` names one
(`refused` for a sprint that is not `prompt_card.active` or a session that is not its manager's, then `unexplained` for a prompt with no reason, #1622); else it appends one `prompt.asked` row, folds it,
remembers the console's time as the prompt's contact (`_prompt_contact`, memory only), publishes and answers
`(seq, open)`. It never closes another prompt: the prompts of one session are held side by side. `prompt_state`
refuses (`sprints.Refused`) a prompt that is unfolded or of another sprint or session, renews the contact of an
`open` one and answers `open` while `prompt_card.open_prompts` lists it, else appends `prompt.closed` with reason
`ended` and answers `closed`; any other folded state is returned as it is. `close_prompt` is the same check; an
`open` prompt gets `prompt.closed` with reason `expired` and `closed`, any other state is returned as it is (an
answer accepted before the close is what the hook gets) and the contact is dropped. `POST /api/permission-answer`
(`{"prompt", "answer"}`, at most `MAX_PROMPT_ANSWER_BYTES` 1024) is a page write the owner makes and the colleague who
started the prompt's sprint makes on the guest door (in `PAGE_WRITES` and `GUEST_WRITES`, in neither
`GUEST_ACCOUNT_WRITES` nor `MANAGER_WRITES`): 400 `bad permission answer`; 409
`prompt_card.NOT_OPEN` unless the prompt is listed by `open_prompts` now (one whose hook stopped asking, or any
prompt after a restart before its hook's next wait, takes no answer); for a guest, under the same lock, the
write-time re-check of the access and the prompt's project and 409 `guest.NOT_YOUR_SPRINT_TEXT` unless they started
its sprint, with nothing appended; 500 `permission answer failed`; otherwise
`answer_prompt` appends one `prompt.answered` row (a guest's carries `by`, the hook's reply is the same) and the shared 204 follows. The first answer wins. The prompts are folded
(`prompt_card.prompts`) at construction and on every append, and the view lists the open ones through
`prompt_items`. `/api/hooks` and the lifecycle guard are not touched.

Owner notices (#1120, ADR-console-044): `POST /api/owner-notice` (`{"project_id", "text"}`, at most
`MAX_OWNER_NOTICE_BYTES` 4096) and `POST /api/owner-notice-withdraw` (`{"project_id", "notice"}`, at most
`MAX_OWNER_NOTICE_WITHDRAW_BYTES` 4096) are page writes: both pass `_page_write`'s guard before any body is
read (no or a foreign `Origin` is 403 `origin refused`, a missing or wrong token 403 `token refused`,
nothing appended). A body `sprints.parse_owner_notice` or `sprints.parse_owner_notice_withdrawal` does not
accept is 400 `bad owner notice` or `bad owner notice withdrawal`; a `sprints.Refused` is `console:
owner_notice_refused <project_id> <reason>` (`owner_notice_withdraw_refused` for the withdrawal) and 409 with
the reason; any other exception is `console: owner_notice_failed <Type>: <message>` and 500 `owner notice
failed` (`owner_notice_withdraw_failed`, `owner notice withdrawal failed`). No stderr line carries the text
or the token; success is 204. `post_owner_notice(project_id, text)`, under the ingest lock, is
`sprints.postable_owner_notice` (registered, a running sprint, a checked heads-up, at most five open),
then exactly one `notice.posted` row (project the project) `{"poster": "owner", "notice": {"kind":
"heads-up", "text": <checked>}}`, folded and published; it returns the row's `seq` and nudges each running manager of the project once (below).
`withdraw_owner_notice(project_id, notice_id)` is `sprints.withdrawable_owner_notice`, then exactly one
`notice.withdrawn` row `{"poster": "owner", "notice": <id>}` and nudges nobody. The rows are folded per project into
`_owner_notices` (`sprints.owner_notices`, at start and in `_fold`) and touch no sprint. `list_notices`
and a new manager's launch prompt add `sprints.open_owner_notices` to `sprints.project_notices` (`owner`
entries), and a manager's `withdraw_notice` of an owner notice is refused (`owner_ids`).

Pictures (#1089, ADR-console-036): `POST /api/picture` is a manager write dispatched like `/api/brief`,
before `PAGE_WRITES`, whose body is one PNG and whose identity travels in headers. The checks run in
this order and each refusal appends nothing and writes no file: any `Origin` (the console's own
included) is 403 `origin refused`; a media type that is not `image/png` is 415 `png only`; a length
that is not ASCII digits is 411 `length required`; one over `MAX_PICTURE_BYTES` (2097152, 2 MiB) is
413 `too large`, answered before any body byte is read, and exactly 2 MiB is taken; then exactly one
`X-Console-Sprint` header matching `sprints.SPRINT_ID` and exactly one non-empty `X-Console-Secret`
header, else 400 `bad picture`; the body is then read, and fewer bytes than the length are 400
`bad picture` with nothing stored, else `store_picture(sprint_id, secret, data)`,
under the ingest lock, is `_manager_sprint` (`NOT_OPEN` is 409 with the reason, then `SecretRefused`
403 `secret refused`), then `pictures.checked_png` (`pictures.NotPng` is 400 with its reason), then
`pictures.store` into `pictures/` beside the event log (the file `pictures/<sha256>`, 0600 in a 0700
directory, written once; a resend keeps the file and renews its age), then one `picture.stored` row
`{"picture", "sprint_id"}` of the sprint's project, per accepted send, resend included. Success is
200 `application/json` `{"picture":"<id>"}` (sorted keys, compact). A refusal is a stderr line
`console: picture_refused <sprint_id> <reason>`; any other exception is `console: picture_failed
<Type>: <message>` and 500 `picture failed`. Neither the secret nor the bytes appear in a stderr line
or an answer. The page is not changed by this route. A brief or a report row references pictures
too: the ids its `pictures` members name are the row's top-level `pictures`, which keeps the files.

`GET /api/picture/<id>` (ADR-console-036) is the page's read of a stored picture, and the only
route that serves one. After the loopback `Host` check it runs `write_guard.read_refusal`: more
than one `Origin`, or one that is not the console's own, is 403 `origin refused`; a `Sec-Fetch-Site`
other than exactly one `same-origin` is 403 `origin refused`; the `X-Console-Token` header exactly
once with the install's token, else 403 `token refused`. A read with no `Origin` is admitted,
because a browser omits `Origin` on a same-origin GET. The guard runs before the id is looked at.
The id is the route after `PICTURE_PREFIX` (`/api/picture/`): a query string, or an id that does
not fully match `pictures.PICTURE_ID`, is 400 `bad picture id`. The file is read only as
`pictures_dir / <id>` through `pictures.read`: an unknown id, a symlink, a non-regular file or an
unreadable file is 404 `this picture is not known`. Success is 200 `image/png`, the stored bytes,
`X-Content-Type-Options: nosniff` and `Cache-Control: private`; a refusal keeps
`Cache-Control: no-store`. The token appears in no header or body. The page draws a picture from an object URL, so
CSP's img-src is data: blob: (ADR-console-038). A verification item's pictures (#1112) are stored in
the same directory by the tracker poll and read by this same route.

Reports (#890): `POST /api/report` is a manager write like the brief's: no token, the sprint's secret
in its place. After the loopback `Host` check it runs `_checked_length(MAX_REPORT_BYTES)`, 65536
(any `Origin` is 403 `origin refused`, a media type that is not `application/json` 415 `json only`,
a length that is not ASCII digits 411 `length required`, one over the limit 413 `too large`, the
body unread), then `sprints.parse_report_request` (a body it does not accept is 400 `bad report`),
then `send_report(sprint_id, secret, report)`, or `check_report` when the body carries
`"dry_run": true` (the answer is then 200 `application/json` `{"checked":true}` and nothing is
appended, published or written). `send_report` under the ingest lock raises
`Refused(NOT_OPEN)` unless the sprint is open, `SecretRefused` unless `sprints.read_secret` holds a
secret equal (`hmac.compare_digest`) to the presented one, `Refused(NOT_STARTED)` unless the
sprint's brief is approved, then whatever `sprints.checked_report` refuses (the secret is checked
before the members; the members, then a `pictures` list), then each picture, from 1, the sprint did
not store (`PART_PICTURE_UNKNOWN`, or `PART_PICTURE_FOREIGN` when another sprint did) or whose file
is gone, with `owner` "report". It appends exactly one `sprint.reported` row `{"sprint_id", "goal",
"report"}` with the checked report, plus the top-level `"pictures"` (the unique ids, first-seen
order) only when the report names any, folds and publishes, and returns the row's `at`. A checked report equal to the sprint's latest, stored at most 5 minutes
before the console clock, appends nothing and answers 200 `{"at": <that report's at>, "repeat": true}` (`report_sent`, #2473, ADR-console-122). A report
with none logs exactly today's row. A `sprints.SecretRefused`
is one stderr line `console: report_refused <sprint_id> secret refused` and 403 `secret refused`;
any other `sprints.Refused` is `console: report_refused <sprint_id> <reason>` and 409 with the
reason; any other exception is `console: report_failed <Type>: <message>` and 500 `report failed`.
Success is 200 `application/json` `{"at":"<the row's at>"}`. Every refusal is `text/plain`, one
line, closes the connection, appends nothing and publishes nothing. The secret appears in no stderr
line or answer.

A report may also state a `wait_until` time with its `wait_reason`, or a `paused` reason (#1380, ADR-console-020):
`_checked_report` passes `sprints.checked_report` the service's clock in milliseconds as an exact `Fraction`
(never truncated, so a deadline within the clock's own millisecond is judged as it stands), so a time that is
not after now or is more than 24 hours ahead (more than 30 minutes ahead for a `wait_helper`, #2490, which also needs a `wait_until`
and names a `kind` of delivery or session with its `id`), a wait with no `wait_reason` (a one-line text naming no issue number; a reason with no wait is refused too), a pause that names an issue number and a report that
states both are each 409 with the reason, on the send and on a dry run alike (a malformed member is
409 `the report has no valid <member>`; any other key is 400 `bad report`). The row's `report`
carries them only when stated. The fold judges nothing against a clock, so a stored wait whose time
has passed still folds and a restart changes no sprint's report.

Closing (#892): `POST /api/close` is a manager write like the report's: no token, the sprint's
secret in its place, `_checked_length(MAX_CLOSE_BYTES)` (65536, the same refusals as the report's:
any `Origin` is 403 `origin refused`, 415 `json only`, 411, 413), then `sprints.parse_close_request`
(a body it does not accept is 400 `bad closing`), then `send_closing(sprint_id, secret, closing)`,
which under the ingest lock refuses in this order, appending and publishing nothing:
`Refused(NOT_OPEN)` or `SecretRefused` (`_manager_sprint`), `Refused(ENDED)` when the sprint has a
closing or `stopped_at`, `Refused(NOT_STARTED)` unless the sprint is `STARTING` or has `stop_at`,
then whatever `sprints.checked_closing` refuses, given the issue numbers of the sprint's latest
report (a stopping sprint is held to the same coverage rule). It appends exactly one `sprint.closed` row
`{"sprint_id", "goal", "closing"}` with the checked closing, folds and publishes, and returns the
row's `at`. A `sprints.SecretRefused` is one stderr line `console: close_refused <sprint_id> secret
refused` and 403 `secret refused`; any other `sprints.Refused` is `console: close_refused
<sprint_id> <reason>` and 409 with the reason; any other exception is `console: close_failed
<Type>: <message>` and 500 `close failed`. Success is 200 `application/json`
`{"at":"<the row's at>"}`. Every refusal is `text/plain`, one line, closes the connection, appends
nothing and publishes nothing. The secret appears in no stderr line or answer.

Once the connection's peer is admitted (one lookup per connection, ADR-console-076), a state request reads only `view_bytes`, which is memory (after `need_view`'s wait for the pass it asked for, at most `state_wait`): no log access, no
registry read, no derivation, no file, no filesystem metadata call, no
subprocess. The view is rebuilt only by `refresh()`, which reads the fleet
registry, appends the difference to the event log and publishes the new view;
the page itself is read once, at import and given its token at construction. Home and today's page are that one file served at two
addresses (ADR-console-145): `GET /` is `HOME_PAGE` and `GET /work` (`WORK_PAGE_PATH`, an owner read: `OWNER_READS`, so `403` for a guest and `405` for any
other method) is `PAGE` unchanged, each with the install's token in its slot; both meet the loopback `Host` check. A project's view is the same `HOME_PAGE` at
`GET /projects` (`PROJECTS_PATH`) and at any route under `PROJECT_PREFIX` (`/project/<id>`, the id URL-encoded and matched as the raw route, ADR-console-147): both are in `GUEST_HOMES`, in `ROUTES` but not `OWNER_ONLY`: the owner's door answers `405` for any other method, and each meets the loopback `Host` check. A navigation carries no
header, so neither address asks for the token: the page is what hands it out. The guest door serves `GUEST_HOME_PAGE` at `/`, `/projects` and its own `/project/<id>` (ADR-console-152).
`GET /spend` serves the Spend page (`spend.html`) from memory with the page's CSP and no token;
it writes nothing and reads its data from `/api/stream` (#1135, ADR-console-052).

The stream carries `Connection: close` and no `Content-Length`. Its first frame is
the current view (the page takes its view from the stream alone, never from a
separate `/api/state` request that could answer after a newer frame); one frame
follows each later change of the view; a `: keepalive` comment follows
`KEEPALIVE_SECONDS` without one. A frame is

    event: view\\n
    data: <the bytes of /api/state>\\n
    \\n

A write error, or the service closing, ends the stream.

The registry is read, never written. An absent registry, or one that is not a
valid registry (unreadable, not UTF-8 or JSON, or a violation of
`agent_platform.validate_registry`), is not a reading: `refresh()` appends
nothing, so a registry that vanishes or is damaged never unregisters a project.
An unreadable one, as opposed to an absent one, writes one stderr line
`console: registry_unreadable <reason>`.

Registry changes are found by a watcher thread, `WATCH_THREAD`, started by
`start()`: every `poll_seconds` it takes the registry's `(st_mtime_ns, st_size,
st_ino)` (`None` when it cannot be read) and, when that differs from the last
one, calls `refresh()` and records it once that returns. A failing `refresh()` is
one stderr line `console: refresh_failed <Type>: <message>`; the loop goes on and
the signature is not recorded, so each later poll tries again (one line per
failed poll) until a refresh succeeds. A signature is sampled before the read it vouches for, so a
registry replaced between the two differs from the recorded signature and is
read again on the next poll.
The watcher only calls `os.stat`, so an idle service does no other I/O.

Sessions arrive by hooks and by a poll of the session registry (see
`sessions.py`). A hook is appended with its `repo` mapped by `repo_of` (the main
checkout of its `cwd` by default) and its `project` column set to the registered
project whose root is that repository, so the event is the project's activity.
`SESSION_THREAD`, started by `start()`, calls `poll_sessions()` every
`session_poll_seconds` (`SESSION_POLL_SECONDS`) over the directories
`session_dirs()` names, called on every poll: `default_session_dirs()` is
`$HOME/.claude/sessions` and the `sessions` directory of every profile under
`$CLAUDE_ACCOUNTS_DIR` (else `$HOME/.claude-accounts`). `poll_sessions` holds the
ingest lock from before it reads the registry until after it publishes, so no
hook is ingested between a reading and its application and an older reading
never overwrites a newer hook. An unchanged registry appends nothing. A failing
poll is one stderr line `console: session_poll_failed <Type>: <message>` and the
loop goes on.

Tracker (#859): when the service is given a `tracker`, a thread, `TRACKER_THREAD`, started by `start()`, calls
`poll_tracker()` at once and then every `tracker_seconds` (`TRACKER_SECONDS`, two minutes). One poll reads the tracker,
through `tracker(project_id, slug, cancelled=...)`, for each registered project that is active (`inbox.is_active`: a
log event or a git write within a day, or a waiting line or a not-ready card still shown, which only a read can
replace by its card) and has a GitHub checkout (`slug_of`), one project after another and never inside the ingest lock; a project costs at most
`inbox.MAX_CALLS` calls. The stop flag is checked between projects and, through `cancelled`, before every page, so
`close()` waits for at most the one `gh` call already running and a read cancelled or finished after the stop appends
and publishes nothing.
Settled (issues 2837 and 2845, ADR-console-144): `_home_settled` (not `_settled`, the sprints' settle times), a `VIEW_INPUTS` member held in memory only (never in the log), is False at each construction and set True once,
under `_ingest`, when `first_read.FirstRead` says the console's first complete read since its start is done. It never goes back to False until a restart. `derive_view` takes it as `settled` and publishes `home.settled`;
while it is False no project reads may be stuck. The read also lists held issues (#1129): the due evaluation's forge reads are outside
`inbox.MAX_CALLS`, and `cancelled` is asked before each of them too, so `close()` still waits for at most the one `gh`
call already running. What a read finds is appended as the four inbox events (`inbox.seen`, `inbox.changed`,
`inbox.gone`, `inbox.health`; see `view.py`) and the view is published; a held check without steps is left out of it,
and its sprint's manager is messaged once in the same append (`inbox.withhold`). A failed read is one stderr line
`console: tracker_failed <project_id> <Type>: <message>`; the project's items stay, now marked stale, and only a change
of read health is appended (`inbox.health`), so a failed read stays stale across a restart. A read that ends after its
project was unregistered appends nothing. An exception escaping a poll is one stderr line
`console: tracker_poll_failed <Type>: <message>` and the loop goes on. Without a tracker no thread starts and nothing
is read. After a read succeeds, outside the lock, every item holding a `check_id` is replaced by
`inbox.attach_pictures(item, [project root, *screenshot_dirs], pictures_dir)` (#1112; the roots are the project's
checkout and the `--screenshots` locations the command passes), after which the stop flag is checked again; an
exception from one item is one stderr line `console: picture_attach_failed <project_id> <Type>: <message>` and that
item is kept without its `pictures` and `missing_pictures`. The attach is deterministic, so unchanged files append no
row.

Activation (#1114): when the service is given an `activation_reader`, a thread, `ACTIVATION_THREAD`, started by
`start()`, calls `poll_activation()` at once and then every `activation_seconds` (`ACTIVATION_SECONDS`, one minute).
One poll calls the reader with the sorted roots of the registered projects, outside the ingest lock; the reading it
returns (an `activation.Activation` or None) is kept in memory only, never logged, and handed to `derive_view` as
`activation`; a reading equal to the last one publishes nothing. A reader that raises (the production reader raises
`activation.ReadFailed` for a failed read) keeps the previous reading, publishes nothing and is one stderr line
`console: activation_failed <Type>: <message>`; only a returned value replaces the reading. Each poll is dated by the
count of polls begun, and a reading older than the one kept is dropped, so a slow poll never overwrites a newer one.
When a run ends `ok`, the reading is withheld from the view and from Activate (`nothing to activate`) until a poll
that began after the run's end has returned a value, so a switch that succeeded never offers Activate for its own
commit again on a reading taken before it; a run that ended not `ok` withholds nothing. An exception escaping a poll
is one stderr line `console: activation_poll_failed <Type>: <message>` and the loop goes on. Without a reader no
thread starts and no line is shown.

After each poll that returned a reading (#2403, ADR-console-115), `_close_activated` reads the open questions with an
`activate` merge in the sprints of the project whose root is the reading's root, under the ingest lock, then asks
`activation.contains(root, merge, reading.revision)` for each distinct merge outside it. Under the lock again it
appends, in one append, a `question.withdrawn` row `{"sprint_id", "goal", "round", "index", "question", "activated":
{"merge", "revision"}}` for each whose answer was True and that is still open; False, None, a reading without a
revision and a card of another project's root append nothing. The same pass closes a tracker act card: an open,
unanswered record of that project whose item carries `activates` (the sha its held check probes, #2403) and no
`activated_at` mark, for which `contains` is True, gets one `inbox.activated` row `{"key", "comment_id", "merge",
"revision"}` in the same append, but only if under the lock the record still has that `comment_id` and `activates`.

The owner's Activate (#1193): `POST /api/activate`, a page write whose body is exactly one JSON
object `{"commit": <40 lowercase hex>}` of at most `MAX_ACTIVATE_BYTES` (the `_json_body` 411, 415
and 413 rules apply; any other body is 400 `bad activation`). It is answered 409 `text/plain`, one
line, appending nothing, in this order: `nothing to activate` (no `activator`, no reading, or a
reading with nothing pending whose commit is not that of a run that failed less than a day ago,
`view.offers_activate`);
`an activation is already running`;
`that version is no longer the latest main version on origin` (the body's commit is not the
shown reading's); then a fresh
`activator.tip(root)`, read outside the ingest lock, that cannot be read (`the latest main version on
origin could not be read`) or is not the commit (the same text as before). The claim on
the activation is one flag taken under the ingest lock together with the first three checks, so two
concurrent requests cannot both pass; the last check releases it when it refuses. An admitted request
calls `activator.start(root, commit, record)` on the request thread, `record` being what writes the
`activation.started` row. An `Outcome` (nothing was launched) is
one `activation.finished` row, the claim released and an empty `204`; the page shows the failure. A
`Run` is one `activation.started {root, commit, tree}` row, written by the activator's `record` callback
before the process is launched where the tree is named in advance (a scope) and right after it otherwise (a
failed write then kills the process group), a thread `ACTIVATE_THREAD` that runs
`activator.wait(run, stop)`, and an empty `204`. Any other exception from `start` is a failed
`activation.finished` row ("the activation could not run (<Type>: <message>)"), one stderr line
`console: activation_run_failed <Type>: <message>` and the claim released. The claim lasts until
`wait` returns an `Outcome`, which it does only once the run's whole process tree is gone, not when
its first process exits: then one `activation.finished {root, commit, ok, reason, next_step}` row is
appended, the claim released and the view published; the activation reading is read again just
before the row is appended (`poll_activation`), so the line never pairs a finished run with a reading taken
before it. `Stopped` (the service is closing) appends
nothing and keeps the claim; the run goes on. Any other exception from `wait` is one stderr line
`console: activation_wait_failed <Type>: <message>`, no row, the claim kept. The newest started and
finished rows are folded (`activation_run.fold`) into `_activation_run`, at construction and in
`_fold`. Resume: at `start()`, before the server listens, a run still `running` in the log whose
started row carries a `tree` takes the claim and a new `ACTIVATE_THREAD` waits for that tree (the run
outlived the old console, and its recorded exit decides); a `running` run with no `tree` is settled
by a failed `activation.finished` row, `activation_run.UNRECORDED_REASON`. `close()` sets the stop
flag and joins the thread, which raises `Stopped` within `activation_run.POLL_SECONDS`. Neither kind
is in `KEPT_KINDS`, but retention leaves the newest row of each kind whatever its age (`EventLog.retain`), so the last run folds after a restart, and the page token appears in no row, answer or line.

Adoption pull requests (#1054): when the service is given a `forge`, a thread, `ADOPTION_THREAD`,
started by `start()`, calls `poll_adoptions()` at once and then every `adoption_seconds`
(`ADOPTION_SECONDS`, two minutes). One poll reads, through `forge.pull_request_reading(slug, number,
cancel=...)` (the state, the head and the target branch), the pull request of each adoption whose step is `opened` and
whose state is still `open`, `ready` or `failing` (`approve.waiting`), in the repository its recorded link names
(`approve.pull_slug`, never the checkout's origin of the day), one after another and never inside the ingest lock; the
stop flag cancels the call in flight and a read finished after the stop appends nothing. Only a
state, head or target that differs from the folded one is appended (`_record_reading`), as one
`adoption.pull_request` row, and the view is published, so a ready or failing pull request is one
inbox item (`approve.inbox_entries`, see `view.py`) until it is merged, closed or reads open again;
a merged or closed one is read no more. Each plan has a mark bumped by every row appended; the poll
takes it under the lock before its read and its reading is recorded only while the mark is
unchanged, and nothing is recorded over `merged`, so a reading made before a click merged cannot
bring the card back. A failed read is one stderr line `console: adoption_poll_failed <plan_id> <Type>:
<message>` and the item stays as it was; a pull request whose head was read but whose checks were
not (`checks_error`) records that head and target with one such line, as `open` unless it was
`failing`, so a moved head never keeps its Merge. An exception escaping a round is one stderr line
`console: adoption_poll_loop_failed <Type>: <message>` and the loop goes on. The console merges only
on the owner's Merge (`POST /api/adoption-merge`, ADR-console-088).

The same round ends with the merged registration (#1055, ADR-console-028, ADR-project-contract-005):
`register_merged()` runs `Adopter.register(root, cancel=..., integration_branch=<the recorded pull
request base>, plan_id=<the adoption's plan id>)`, the bounded child, for each `opened`
adoption whose pull request reads `merged` and whose registration is absent or `waiting`
(`approve.enrolling`), one after another on the poll thread, never inside the ingest lock and
never for a closed, open or ready pull request; `_enrolling` keeps one run per plan id, and
the run does not take the one-registration mark. Its outcome (`approve.registration_outcome`) is
one `adoption.registration` row, appended by the poll only when the result or reason differs from
the folded one; `not_integrated` is `waiting` (the next look tries again), a registered project
is listed at once (`refresh()` runs after the row, outside the lock) and anything else is
`refused` in plain words with a Retry card. A run that ended because the console is closing
appends nothing. Every run that is not a green registration first writes one stderr line
`console: adoption_register_error <json>` holding the original (the failure kind, the exception
with its traceback, or the whole returned report with its failed `checks`); one line
`console: adoption_register_ended <plan_id> <result>` (` unchanged` when nothing was appended)
ends the run. The console never writes the registry: the child does.

Movement (#1110, the reading `movement.py` makes and ADR-console-042 uses):
when the service is given a `pull_reader` (or a `title_reader`, which then only reads titles), a thread, `MOVEMENT_THREAD`, started by `start()`, calls
`poll_movement()` at once and then every `movement_seconds` (`MOVEMENT_SECONDS`, two minutes). One
poll reads, one project after another and never inside the ingest lock, each registered project
with at least one sprint that has not ended (`sprints.ended_at` is None); first, under the lock, it
drops the reading of every project not in that set, so a project with no such sprint costs no
call. For a project it reads the local half, `local_reader(root, pattern)` (default
`movement.read_local`: the branch reflogs and the release store), where `pattern` is the project's
branch pattern, and the forge half, `pull_reader(slug, pattern, cancelled=...)` (`movement.read_pulls`:
two calls, the GraphQL pulls query and the REST lock listing), through `answer.with_retries`, so a transient `ForgeError`
is retried on ADR-console-032's schedule within its 30-second deadline and a non-transient one is
not. A forge read that cannot be made (no `pull_reader`, no slug) or that failed leaves `pulls`
None, and `movement.merged` keeps the last good reading of the pull requests: the sprint reads
its wait for the quiet window from the last time anything moved, then goes quiet. The fold also
receives the issues whose run is in a session not ended (`live`) and those of them in a lock step (`IssueStage.locking`,
#1184); a holding pull request's issues count only when live (a run that died holding the lock leaves its pull request
holding until a waiter takes it over, ADR-console-050); a lock step counts only in a good read that saw a pull request hold a lock, and a failed
read refreshes no lock time, a journal lock step's included, so a lock wait ages out with the rest
of the kept reading. The merged reading
is kept per project in memory only (a restart reads at once), published, and never appended to the
log. The stop flag cancels the read in flight and a read finished after the stop changes nothing.
Stderr lines: `console: movement_read_failed <project_id> <Type>: <message>` (a forge read that
failed), `console: movement_local_failed <project_id> <Type>: <message>` (the local read raised;
it reads as no movement), `console: movement_release_invalid <project_id> <transaction id>...` (the
release store holds a transaction that is not readable; one line until a good read, and it moves
nothing) and `console: movement_poll_failed <Type>: <message>` (an exception escaped a round; the
loop goes on). The cost is two forge calls per project with a running sprint per `MOVEMENT_SECONDS`.
Issue titles: with a `title_reader` (`movement.read_titles`) the thread then calls `poll_titles()`: at most one
forge call per project per `MOVEMENT_SECONDS`, none once its titles are known, `console: titles_read_failed <project_id> <Type>: <message>` on a failure (`movement.py`). The slug it reads from is kept per project (`issue_repos`) so the report's issue links name the repository, which the project id may not.
Issue states (#2357): with a `state_reader` (`movement.read_issue_states`) the thread then calls `poll_issue_states()` after `poll_titles()`. Under the ingest lock it takes,
per registered project, the issues of the shown stopped runs in the engine states and drops the kept reading of every project with none; outside the lock, per project, it reads those issues through
`_forge_read` (`console: issue_states_read_failed <project_id> <Type>: <message>`), at most `MAX_TITLES_PER_CALL` issues a poll across all the project's trackers, the others in the next polls in turn (`movement.states_batch`). Each issue is read in the tracker its run recorded in `run.json` (`RunState.tracker`, `movement.tracker_slug`); a legacy run that recorded none reads as `github:<inputs.repo>` (`engine_runs.run_tracker`), and the checkout's origin is never consulted: a run with no readable tracker leaves its issue unknown (`_stopped_trackers`). One poll reads one tracker of the project, the next the following one in sorted order (`_states_turn`). The cursor is kept per (project, tracker) and advances after every attempted batch, a failed one included, so a batch that keeps failing never keeps the others from being asked. A good read replaces the reading of its batch and keeps the rest of the project's, a failed read keeps the last one, and a read finished after the stop changes
nothing. A reading is kept with the tracker it was read in and counts only while the issue's run still names that tracker: the poll drops the others, the view ignores them, and a result finished after the run's tracker changed is not kept. `derive_view` gets the closed numbers per project as `closed_issues`, so a stopped run whose issue reads closed shows nowhere. The cost is one forge call per project with a shown stopped run per
`MOVEMENT_SECONDS`, and while a number of the batch does not resolve up to `2 * MAX_TITLES_PER_CALL - 1` calls (the halving of `movement._read_halving`), repeated each poll; the reading is kept in memory only and never logged, so a restart reads again and the run shows until the first good read.
Stop messages: after each engine read and each issue-state read, under the ingest lock (`_post_stops`), the console appends one `sprint.messaged` row carrying `engine_stop` (`engine_runs.stop_key`) and `engine_runs.stop_message`'s text for every shown stopped run whose stop waits on someone (`engine_runs.stop_awaited`: its need is not `nothing` and it is not `engine-updated`; a run `engine_runs.lapsed` names is no stopped work and posts nothing) in a registered project. A run whose tracker is readable posts only once its issue is read open by a read begun after the console first saw that stop (an earlier stop's reading does not count), never when it reads closed; a run with no readable tracker posts at its first engine read. The row goes to the newest open sprint that names the run's issue or whose manager started the run, and to none when there is no such sprint. A stop posts once per project, found by its key (the run, the stop's name, and the time and ledger position of its last decisive event) among the messages of all the project's sprints, so a re-read, a restart and a newer sprint post nothing and a later stop posts again. The message names the step of the stop's recorded `stop_reached`. The sprint is then reserved and nudged as `send_message` does, after the lock. No owner card is raised.
The sessions half (#1185): under the same lock the poll computes, per running project,
`view.sprint_sessions_of` (the live sessions that carry a running sprint's manager name, are its
`manager_session` or run a delivery of one of its issues); only for a project with at least one
such session, outside the lock, it reads the session registry once per poll for the pids, takes
`at = clock()` in milliseconds and calls `session_reader(projects_dirs, targets)` (default
`movement.read_sessions`: the newest transcript write and the CPU of the session's descendants),
(each target carries `replies`, the idle nudges of the sprints the session manages, so the fold leaves
the manager's reply out and keeps earlier movement) and merges the readings with `sessions_ms=at`, so a write after the read began is never counted as
seen. A running sprint's known `manager_session` that is not such a session (absent or ended; a console
restart finds it so) is added as a `held_only` target (`view.sprint_absent_managers`) that reads only
the transcript's held-peer-message flag (#1229). A project with neither calls neither the registry nor the reader. A reader that
raises prints `console: movement_sessions_failed <project_id> <Type>: <message>` and the project
merges with no session reading (the kept associations are not refreshed and age out; the forge
and local halves are unaffected). The sessions half is memory only. Its cost is one
transcript-tree walk per sprint session and one `/proc` scan per project per `MOVEMENT_SECONDS`.

Suite time (issue 2140, `suite_time.py`): with a `suite_time_reader` (`suite_time.read`), a thread, `SUITE_TIME_THREAD`, started
by `start()`, calls `poll_suite_time()` at once and then every `suite_time_seconds` (`SUITE_TIME_SECONDS`, fifteen minutes). One
poll reads, project after project and never inside the ingest lock, `suite_time_reader(root, clock())` of every registered project:
a local git read that calls no forge. The reading is kept per project in memory only, replaced on each poll, published as the
project's `suite_time` and never appended to the log; a project whose reading is None (no record declared) has none. A reader that
raises prints `console: suite_time_read_failed <project_id> <Type>: <message>` and the last reading is kept; one that escapes a round
prints `console: suite_time_poll_failed <Type>: <message>`.

Answers (#862, ADR-console-010): `answer(project_id, key, choices)` ticks one option under each
question of a decision item on the tracker, through `tick` (default `answer.tick_on_tracker`;
`tick(slug, issue, comment_id, questions, choices)`), and marks the item answered at once. It
raises `answer.Refused` with `NOT_OPEN` when the project is not registered, no record
`(project_id, key)` exists, or the item is answered, is not a decision, or has no questions; with
`CHOOSE` unless `choices` is a list of one `int` (not `bool`) per question within its options; with
`SENDING` while another answer to the same item runs. The tick runs through `answer.with_retries`
(#1075), with the service's `monotonic` clock (default `time.monotonic`, so a step of the system
clock never lengthens or ends the retries) and `write_sleep` (default `self._stop.wait`, so closing the
service ends the retries): a transport failure is tried again within the `answer.RETRY_BUDGET_SECONDS`
deadline, each retry writing one `answer_tick_retry` stderr line, and the slot stays in `_sending`
for the whole retry, so a second answer meanwhile is `SENDING`. A `ForgeError` of the tick propagates
only after the retries, or at once when it is not a transport failure. The tick runs outside the ingest lock, so a hook or a poll never waits for `gh`. On success, under the
lock, when the record still exists, is unanswered and holds the same `(question, options)`, one
`inbox.changed` event with the item answered (its `chosen` set) is appended and published, so the
count leaves the headline at once; otherwise, and once the service is stopping, nothing is appended.
On failure nothing is appended. The appended item is what the reader makes of the ticked comment, so
the next read appends nothing. A tracker read that began before an answer finished never turns that
item back to unanswered (each answer takes a generation; a read keeps the answered item when its
own generation is older), and a read that began after it is authoritative.

Verification answers (#863): `answer_check(project_id, key, answer, version, note, confirm)` answers one runner
prompt of the inbox (a manual check, a verdict, an approval or a stale check) through `owner_path`
(default `verify_answer.answer_prompt`; `owner_path(slug, issue, comment_id, answer, version=version,
note=note, paid=paid)`, where `version` is the one the page sent, so the owner path refuses a prompt that
changed since the owner read it), which runs outside the ingest lock. Under the lock, in order, it raises `answer.Refused`
with `NOT_OPEN` when the project is not registered, no record exists, the item is answered or the
item takes no answer; with `NOT_AN_ANSWER` when the word is not among the item's answers; with
`CONFIRM` when the word is `approve` and `confirm` is not exactly the item's own `confirm` text (an
item without one is never approved): every live or paid approval needs its typed confirmation; with
`SENDING` while another answer to the same item runs. No request answers more than one item, and no
multi-item route exists. A note posts the owner's text and leaves the item open; any other word marks
the item answered at once, as `answer` does and with the same generation bookkeeping, when the record
still exists, is unanswered and names the same comment. `owner_path` runs through the same
`answer.with_retries` as the tick, with the same deadline, `monotonic` clock, `write_sleep` and `SENDING` slot, except
that a note is tried once: posting it again would post the text twice. A failure of `owner_path`
propagates, only after the retries when it is a transport failure, and appends nothing.
A review item (#1113) is answered through `criterion_path` (default `answer.answer_criterion`) with the same
refusals, retries and marking.

Goals (#886, ADR-console-011): `state_goal(project_id, goal, pictures=())`, under the ingest lock, raises
`sprints.Refused` with `UNREGISTERED` when the project is not in the folded states, then applies
`sprints.checked_goal` (`EMPTY`, `TOO_LONG`); it then makes a new sprint id, creates the sprint's
secret (`sprints.create_secret`) in `sprint-secrets/` beside the event log (`sprint_secrets`, like
`page-token`), stores each of `pictures` (PNG bytes) into `pictures_dir`, appends exactly one
`goal.stated` row `{"sprint_id", "goal"}` (the stripped goal) plus `"pictures": [<sha256 ids in the order sent>]`
only when there are any (the fold reads them into `SprintState.goal_pictures`),
removing the secret and re-raising when the append fails, then folds and publishes; it returns the
id. `withdraw_goal(project_id, sprint_id)`, under the lock, raises `Refused(NOT_OPEN)` unless the
folded sprint exists and belongs to that project (registration is not checked: a sprint of a project
that left the registry is hidden, and withdrawing it is harmless), appends exactly one
`goal.withdrawn` row carrying the stated goal, folds and publishes, then removes the secret; a
failure to remove is one stderr line `console: sprint_secret_unremoved <sprint_id> <Type>:
<message>` and the withdrawal still succeeds; then, with a stopper, it stops the manager's session at
once, or once its launch or nudge in flight has ended (below), sending the manager no message and no
nudge. The sprints are folded at construction and in `_fold`
(`sprints.sprint_states`) and handed to `derive_view`; `retain()` re-folds nothing, because goal, brief,
report, closing, stop-request and `manager.stopped` rows are never removed. The secret's value appears in no answer, view, stream frame, row or stderr line.

Managers (#888): the service takes `launcher` (`manager.launcher_for(sys.platform)` from `console.py`;
None means managers are not available on this host, no launch is ever made, no manager row is
written and every sprint reads `unavailable`) and `dispatch` (default None: each launch runs on a new daemon thread named `MANAGER_THREAD`,
`console-manager-launch`; a test passes a stand-in). With a launcher, `state_goal` reserves the new
sprint (`_launching`, changed only under the ingest lock) in the critical section that appends
`goal.stated` and dispatches `_launch_reserved(sprint_id)` after releasing it. `retry_manager(
project_id, sprint_id)`, under the lock, raises `Refused` with `manager.UNAVAILABLE_TEXT` without a
launcher, `NOT_OPEN` unless the sprint is open and of that project, `LAUNCHING` while the sprint is
reserved for a launch or a nudge (`_nudging`; the two never overlap, so a wake never resumes the manager a
retry replaces), and, from `sprints.manager_status`, `HAS_MANAGER` when the manager is started or stalled and `TOO_SOON`
otherwise when no retry is offered (a stalled sprint, and a takeover's failed or waiting manager, offer retry: "try again"); else it reserves the sprint before the lock is released and
dispatches, so a second retry that arrives while the first is queued or running is refused
`LAUNCHING`. `start_manager(sprint_id)` reserves (returning when it cannot, a nudge reservation included) and launches in the
calling thread. `_launch_reserved`, under the lock, drops its own attempt's reservation (each reservation is one token, so a finished attempt never frees a later retry's) and returns when the sprint
is no longer open, has `stop_at` or `stopped_at` (a launch that has not started never starts after
a stop, #892) or its manager reads `started` (a stale or duplicate job never starts a second
manager), and a launch a retry reserved also returns when the sprint no longer offers retry (the
failed manager registered or briefed meanwhile); a missing secret appends `manager.failed` ("the sprint's secret is missing"); the profile
is chosen by `manager.choose_profile` over `capacity.capacity_view` of the profile directories read
at that moment (`_read_profiles`, never the last poll's) with the sign-ins and each profile's last use,
folded from the log's session rows (`manager.profile_use`, kept after a session leaves; ADR-console-023,
#1011) and the excluded profiles folded from the log's `profile.exclusion` rows (`exclusion.excluded_profiles`,
#1028), which `capacity_view` leaves out of the room, and the pinned profile (#1029), which it
answers first while it has room, with the sprint's starter and `_waiting_logins()` so that a colleague's account serves his own sprints first (#1344, ADR-console-087), and `Wait` appends `manager.waiting`. Otherwise the launcher is called outside the lock, and then,
under it, a sprint that was withdrawn meanwhile has its secret and settings file removed again and
no row appended, and otherwise, unless the service is stopping, `manager.started {sprint_id, profile, session_name,
short_id?}` or `manager.failed {sprint_id, reason}` is appended (the reason of a `LaunchFailed`, else `<Type>:
<message>`, the secret shown as `<secret>`), a failure is one stderr line `console: manager_failed
<sprint_id> <reason>`, and the view is published. `withdraw_goal` also removes the manager's
settings file. The sprint's secret appears in no row, view or stderr line. `_prepared_launch`
passes `manager.new_launch` `sprints.notice_block` of the project's open notices for the sprint
(every other sprint's, never its own, #1118), so a first launch, an owner retry and a takeover
all carry the block before the goal; a wake does not (the manager reads it with `sprint inbox`). It also passes `goal_pictures`, `str(pictures_dir / id)` for each id of the sprint's `goal_pictures`, which the prompt ends with after the goal.

Profile choice (#1011, ADR-console-023): `GET /api/profile` answers the profile a new session should
use, `manager.session_profile` over `capacity.capacity_view` of the profile directories read at that
moment (never the last poll's), the sign-ins, the excluded profiles (folded from the log's
`profile.exclusion` rows, #1028), the pinned profile (folded from the log's `profile.pin` rows,
#1029) and each profile's last use, folded from the log's
session rows (`manager.profile_use`, kept after a session leaves and rebuilt on restart); a profile
being removed (#1030) is never chosen. The body
is exactly `{"profile":"<name>"}` (`json.dumps` with sorted keys and compact separators), and
`{"profile":null}` when nothing can be chosen; the route needs no token and, like every GET route,
answers only a loopback `Host`. The service also keeps that choice in `choice_file`
(`default_choice_file()`: `$CLAUDE_ACCOUNTS_DIR/chosen-profile`, else
`~/.claude-accounts/chosen-profile`), one line holding the profile name: it is written, atomically
(`manager.write_choice`), at the end of every `poll_sessions` and on every route answer, only when
the choice differs from the last one written (at construction, what the file holds), and removed when
nothing can be chosen. A failed write is one stderr line `console: choice_unwritten <Type>:
<message>` until a write succeeds, and is tried again at the next choice. With `choice_file` None
no file is read or written. The opt-in query `?all_out=1` answers
`{"all_out":true,"profile":null,"resumes_at":<UTC time ending in Z, or null>}` when `capacity_view`
reads every considered profile out (the launcher sends it only for a caller that asked for an answer
file, ADR-system-006), and the plain body otherwise; the plain route never gains a member.

Exclusion (#1028): `set_exclusion(profile, excluded)` (`POST /api/exclusion`, body `{"profile",
"excluded"}` with `excluded` a bool, at most `MAX_EXCLUSION_BYTES`; a bad body is 400 `bad
exclusion`, a refusal 409 with the reason (`no such profile` unless the profile is among the
directories as they are now, `already excluded`, `already included`), any other failure 500
`exclusion failed`) appends one `profile.exclusion {profile, excluded}` row with no project, and
nothing for a refusal. Under the ingest lock it writes the choice file first, over the set the
toggle gives (`manager.write_choice` directly, not `_note_choice`, which swallows a failed write):
a failed write is a 500 with nothing appended or published and the file as it was, so a 204 never
leaves the file naming an excluded profile; a failed append puts the file back to the choice over the
old set and is a 500. Only then is the row appended, folded and published. The excluded profiles
are folded from the log at construction and by `_fold`, and rebuilt by `retain()`.
`GET /api/excluded` answers them, exactly `{"excluded":["<name>",...]}` in name order (`json.dumps`
with sorted keys and compact separators), behind the same loopback check with no token: the account
launcher asks it before its own fallback, so a profile the owner excluded is never started by the
launcher's guess either (ADR-hosts-008). A manager launch that was prepared before an exclusion is
checked again under the ingest lock immediately before the launcher runs: when its profile has been
excluded since, the choice is made again over the set now in force (a wait row when nothing can be
chosen), so an exclusion that succeeded is never followed by a launch under that profile that was
prepared before it.

Pin (#1029): `set_pin(profile, pinned)` (`POST /api/pin`, body `{"profile", "pinned"}` with `pinned`
a bool, at most `MAX_PIN_BYTES`; a bad body is 400 `bad pin`, a refusal 409 with the reason
(`no such profile` unless the profile is among the directories as they are now, `excluded; include
it first`, `already pinned`, `not pinned`: an unpin is checked against the pin alone), any other
failure 500 `pin failed`) appends one `profile.pin {profile, pinned}` row with no project, and
nothing for a refusal. A pin moves an earlier pin to the new profile. As for an exclusion, under the
ingest lock the choice file is written first, over the pin the change gives, so a failed write is a
500 with nothing appended or published, and a failed append puts the file back to the choice over
the old pin. The pin is folded from the log at construction and by `_fold`, and rebuilt by
`retain()`, so a restart and a retention pass give the same pin; the view's `pin_launches` is the
fold `pin.pin_launches` of the log, kept after an unpin and rebuilt at a restart and a retention
pass. Every choice path (the route, the
poll, an exclusion, a manager launch and a launch checked again after an exclusion) is made over
the folded pin. An exclusion of the pinned profile is refused `pinned; unpin it first`.

Nudges (#889): the service takes `nudger` (`nudge.nudger_for(sys.platform)` from `console.py`; None
means no nudge is ever made, no reservation, row or listing read) and `listing` (default: read
`sessions.read_session_registry(self._session_dirs())` when called). After `send_message`,
`approve_brief` and `reply_brief` append, still under the ingest lock, the sprint is reserved for a
nudge (`_nudging`) when there is a nudger, the sprint is open, its manager row is `started`, no
launch is reserved for it (`_launching`) and `sprints.unread(sprint)` is non-empty; a sprint already reserved is marked in `_nudge_again`
instead. The job is dispatched through `self._dispatch` after the lock is released. A dispatch that
raises is a failed nudge, never the caller's failure (the message is already stored): the
reservation is freed and, while the sprint is open, one `sprint.nudged {sprint_id, through, route:
null, ok: false, reason: "the nudge could not start: <Type>: <message>"}` is appended and
`console: nudge_failed <sprint_id> <reason>` printed, so the route still answers normally.
`_nudge(sprint_id)`, under the lock, drops the reservation and returns unless the sprint is open, its
manager started and something unread (the project's root is the working directory); off the lock
it lists the sessions named `manager.session_name(project, sprint)`: a listed one gets a `RELAY`
`nudge.Nudge` to the lowest session id, else the sprint's `manager_session` gets a `WAKE`, else
there is no nudger call and the reason is `nudge.UNKNOWN_SESSION` with a null route; a `NudgeFailed`
gives its text and any other exception (the listing's included) `<Type>: <message>`. Under the lock
again it releases the reservation and, while the sprint is open and the service is not stopping,
appends one `sprint.nudged {sprint_id, through: the last unread id, covers: the unread ids, route, ok[, reason]}` (a failure
also prints `console: nudge_failed <sprint_id> <reason>`); when the sprint was marked in
`_nudge_again` and now holds an unread message `covers` does not list (one above `through`, or an approval
released while the nudge ran), it is reserved and dispatched once
more (never after a success alone). An idle nudge's end (`_end_idle`, under the lock) honours the
mark as a relay's end does (#1380): it drops the reservation and the mark and, when the sprint was
marked and still has an unread message the service may nudge about, reserves it again and
dispatches the relay once the lock is released, at each of `_idle_nudge`'s exits, so a message or
an answer that waited behind a queued idle nudge goes at once and never waits for `renudge`.
`renudge()`, called by `_poll_loop` after `poll_deliveries` (a
failure is `console: renudge_failed <Type>: <message>`), reserves under the lock each open
unreserved sprint with a started manager, `failed_nudges < sprints.UNREACHABLE_AFTER`, an unread
message with no `delivered_at` whose `at` is at least `sprints.RENUDGE_AFTER_MS` before
`self._clock()` and a `last_nudge_at` that is None or as old, and dispatches each after the lock
(row times are compared as epoch milliseconds).

Unread after a relay (#1379, ADR-console-016): a sprint `renudge()` did not reserve by that rule is
asked `sprints.unread_step(sprint, now)`. `RELAY_AGAIN` reserves it and dispatches the ordinary message
nudge (so a manager listed meanwhile gets a relay and a gone one a wake), and it is also the step of a message fetched
and never confirmed (#2462, ADR-console-119): `UNREAD_AGAIN_MS` after the fetch, with no nudge since, one nudge per
unconfirmed fetch, the `unreachable` and recent-failure guards still applying (at `UNCONFIRMED_NUDGE_LIMIT` (2) `ok` nudges of an unconfirmed message the sprint is `unreachable` until it is read or replied, #2496); `WAKE_UNREAD` reserves it and
dispatches `_dispatch_unread_wake` after the lock. `_unread_wake` decides the step again under the lock
(a sprint no longer nudgeable, a project gone, no `manager_session` or another step drops the
reservation with no row), reads the running listing off the lock and, for a listed manager, goes on only
while the listing shows exactly one session of that name, the stored `manager_session` on the manager's
profile (a replacement session, a second one or another profile gets nothing: nothing is stopped), the step
still holds under the lock (a message the manager read meanwhile gets nothing) and it is idle by
`idle.IDLE_STATES`, by that fresh listing (`sessions.registry_state`) and by its folded session
(`_manager_session`): a manager working, or waiting at a permission or an answer prompt, gets
nothing and no row, so a pending prompt is never lost to a stop. It then stops that one session through
`_stop_one` (`manager.stop_listed`; with no stopper, or a session the listing still shows after the stop,
the reason is `sprints.STILL_RUNNING_TEXT`; a `manager.StopFailed` gives its text), reads the full
listing and settings as the WAKE route does (`_wake_settings`), drops the reservation when the profile
is out of quota, refreshes the settings file, reads the conclusive listing again (`_conclusive_listing`;
one that cannot be read is a failed wake) and sends one WAKE with `NUDGE_TEXT` only when it shows no
session of that name and, for a manager that was not stopped, the step still holds. A wake that sends
nothing releases its reservation and, like one that records a row, dispatches the nudge a message
sent while it ran asked for (`_nudge_again`, as `_nudge` does), whatever the count of failures. It appends one
`sprint.nudged` row with route `wake` and `covers` the unread ids, carrying the mode it wrote; a
dispatch that raises is the row `the wake could not start: <Type>: <message>`. Every failure counts in
`failed_nudges`, and the nudger, listing, full listing and stopper are never called with the ingest lock
held.

The WAKE route (#949) first asks the `full_listing`
seam (`nudge.full_lister_for(sys.platform)`, called `full_listing(profile, cwd)` with the manager row's
profile and the project's root; None means every wake is bare and no read is made) which sessions the
profile's full listing shows, stopped ones included, then each other scanned profile's until one does (`_wake_found`: the wake goes out under the profile that showed the session, #2445): `_wake_found` gives the wake's settings and profile from that scan, while `_wake_settings` (a launch's resume) reads only the launch's own profile, so a launch under another account than the one holding the record carries its name and settings: `Nudge.settings` None
(bare: no `--name`, no `--settings`) for a session the listing shows, and the sprint's settings file
(`manager.settings_path` in the sprint secrets directory) for one it does not show, because its
record was removed and the client would otherwise resume it under another name without its settings.
A listing that raises is a bare wake whose row carries `"listing_failed": <reason>` (a
`nudge.ListingUnreadable`'s text, else `<Type>: <message>`) and one stderr line `console:
listing_failed <sprint_id> <reason>`; the wake is still sent and `ok` is its own outcome. A wake's stdout is read (`nudge.CopyStarted`): when it prints the id of another session a copy was started, and `_send_nudge` stops that copy under the wake's profile (a stop that raises is tried once more after `COPY_STOP_RETRY_SECONDS`; a copy still standing is a console fault in memory per sprint that names it in the view with a "Stop the second session" button on its line (`POST /api/stop-copy`, owner-only, body `{"sprint_id"}`: `stop_copy` stops the copy as a wake does, with the same one retry, and removes the fault it stopped, a stop answering `No job matching` meaning the copy is already gone and counting as stopped; no fault for the sprint is 409 `NO_COPY`, a stop that fails twice is 409 with its reason and the fault stays), removed by a later wake that starts no copy or stops its copy, or when the sprint is no longer open, #2528), prints `console: wake_copy_started <sprint_id> <short id> <stopped | not stopped: why>` and fails the wake with the same words. Before every wake or revive, bare or not,
`_refresh_settings` writes the sprint's settings file again with `manager.write_settings` from the stored
secret (ADR-console-021), so a sprint started before that decision gets the isolation and permission members;
the refresh writes the mode `permission.read` chooses for the sprint's project, read again off the lock
before the write (ADR-console-060), and the row of that attempt (`sprint.nudged`, `notice.nudged` or
`manager.woken`) carries it as `"permission"`; the write runs under the ingest lock so a withdrawal cannot fall inside it; a file that cannot be written, a
missing secret and a sprint no longer open are each a failed wake (no wake is sent) with that reason. The full
listing is read only on the wake routes, never for a relay or when the running listing shows the
manager. The nudger, the listing and the full listing are never called with the
ingest lock held, and no `Nudge`, row or stderr line carries the owner's text. No nudge is made while the
sprint's session stop is reserved (`_stopping`) or once the sprint has `stopped_at` (a wake would resume
the stopped manager), and `send_message` refuses `Refused(ENDED)` (409 `this sprint has ended`) a
sprint with `stopped_at` or one that has ended (`sprints.ended_at`), after `NOT_OPEN` and before the
text check, appending nothing. No message nudge is made while the manager's profile is out of quota
(#929, see Idle managers): `_nudgeable` gives None, so `send_message`, `stop_sprint` and `renudge`
reserve nothing and `renudge` sends the held message once the profile is no longer out; `_nudge`
takes the lock again after its listings and, when the sprint is gone or its profile reads out by
then, drops the reservation and returns with no nudger call and no row.

Stops (#892): the service takes `stopper` (`manager.stopper_for(sys.platform)` from `console.py`;
None means a due stop is recorded without a call). `stop_sprint(project_id, sprint_id)`, under the
ingest lock, raises `Refused` with `NOT_OPEN` unless the sprint is open and of that project,
`ALREADY_STOPPING` when it has `stop_at`, `ENDED` when it has `stopped_at` or has ended, each with
nothing appended; else it appends one `sprint.stop_requested {sprint_id, goal}` row (the sprint's one
stop message), folds and publishes, and reserves and dispatches the nudge as `send_message` does.
A withdrawal leaves a pending stop (`_pending`, `sprints.pending_stops`, folded with the sprints at
construction, after the retention pass, and in `_fold`, and handed to `derive_view` as `pending`):
`withdraw_goal` calls `_reserve_stop` under the lock, with a stopper, and dispatches `_stop_session`
after releasing it when that reserved; while a launch or a nudge of the sprint is in flight nothing is
dispatched, the stop stays pending and the first `finish_stops` after they end takes it. A pending
stop is ended for good only by a `manager.stopped` row, which is kept, so it stays ended past
retention and a restart; a withdrawal recorded before this change, with no such row, is stopped on
the first `finish_stops`. A failure (`manager.stop_failed`) leaves it pending, shown in the view's
`unstopped`, and due again `sprints.STOP_RETRY_MS` after it. `finish_stops` also reserves each pending
stop for which `sprints.pending_due` holds, only with a stopper (without one a withdrawal appends
exactly its one `goal.withdrawn` row). `_stop_session` serves a pending stop as well (the open sprint
gone): the session name and the rows' project come from the pending stop, the settle window below
applies, and no row is appended for a sprint that is neither stopping nor pending.
One sprint's launch, nudge and session stop never overlap: `_reserve_stop(sprint_id)`, under the lock,
adds the sprint to `_stopping` only when it is in none of `_stopping`, `_launching` and `_nudging`
(a stop that cannot be reserved stays due and the next `finish_stops` takes it). `finish_stops()`,
called by `_poll_loop` after `renudge` (a failure is `console: stop_poll_failed <Type>: <message>`),
reserves under the lock every sprint for which `sprints.stop_due` or `sprints.done_stop_due` holds
and dispatches each after it; `send_closing` on a sprint with `stop_at` does the same for that
sprint at once. A closing on a sprint without `stop_at` (#980) leaves its session to `finish_stops`:
`done_stop_due` is true once the manager's folded session is idle (`idle.IDLE_STATES`) with a `state_ms`
(`sessions`: the time its state was asserted, not `last_at`) after the closing's, or `sprints.DONE_STOP_WAIT_MS` (two minutes) after the closing, whichever
comes first; `_stop_session` then stops it as below and the `manager.stopped` row folds into
`done_stopped_at`, so it is stopped exactly once, also across a restart. `_nudgeable` is None for a sprint with a closing and no
`stop_at`, so nothing wakes the stopped manager. `_stop_session(sprint_id)`, under the lock, drops the
reservation and returns unless the sprint has `stop_at` and not `stopped_at` (or is a done sprint
whose session is still to stop); off the lock, without
a stopper it makes no listing and no call (a success); with one it reads `listing()` once and, when
no listed session carries the manager's name and the sprint's last launch, nudge or wake (`_settled`, epoch
ms, set under the lock when a reservation ends and, at construction, for every sprint still to be stopped, so a restart keeps the window) ended less than `sprints.STOP_SETTLE_MS` ago, defers
(a session just made may not be listed yet); else `manager.stop_listed([name], ..., stopper)`. Under
the lock again, unless the service is stopping, a deferral appends nothing, a success appends one
`manager.stopped {sprint_id}` and a failure one `manager.stop_failed {sprint_id, reason}` (a
`StopFailed`'s text, else `<Type>: <message>`; one stderr line `console: manager_stop_failed
<sprint_id> <reason>`); a dispatch that raises is a failure with reason `the stop could not start:
<Type>: <message>`. Each row carries the project column and is published. The stopper and the listing
are never called with the ingest lock held. A sign-out or removal of a colleague's account (#1345) stops
a started manager on it through the stopper directly and relaunches it under a `_MoveReservation`, which
`_prepared_launch` treats as a takeover that passes the `STARTED` refusal.

Presence (#2445, ADR-console-123): a registry file with a live process id does not say the client still lists the session, so a removed
manager session showed idle. `read_presence()`, the step of `_presence_loop` (a thread of its own, not `_poll_loop`) (a failure is `console: presence_poll_failed
<Type>: <message>`, printed by `_presence_loop`), returns at once without a `full_listing` seam. For each open sprint `presence.due` names (a started manager with a known
`manager_session` whose folded session is not working, read at most once a minute) it reads `full_listing(profile, root)` under every scanned
profile, off the ingest lock, in parallel, within `PRESENCE_BOUND_SECONDS` and no more than once in `PRESENCE_CACHE_MS` for a profile and root
(`_presence_listings`; a listing that ends after its pass gave up is kept in memory as that key's late result and is the next pass's reading when its own read is late too, #2528), on the `_presence_loop` thread of its own so no listing holds up a poll, nudge or revive, and under the lock counts the readings that show the session under no profile (`_absences`, in memory: a restart
reads twice again). A profile whose listing cannot be read is one stderr line `console: listing_unreadable <profile> <root> <reason>` until a read succeeds (and, with no late result, a console fault in memory per `(profile, root)` that names its account, drops when it reads or its profile leaves, and publishes the view when the set changes, #2528), and is no reading when it is the manager's own profile or the profile that last showed the session (`_shown_under`, also set when a wake finds it; it keeps `(profile, ms)`, the time the listing that placed the session there was read (`_presence_observed` through the cache and the late result, the wake check's start, `_place_shown`), refreshed under an unchanged profile only when a registry row gave another profile since and the listing is newer than that row, so the view signature does not churn; in memory only, a restart lets the fold alone speak until the next listing, issue 2568; a session never seen under any profile needs the own profile alone), or when no listing was read; any profile that shows the session resets the count. The second
absent reading appends one `session.unlisted {session_id}` row, which `sessions.session_states` folds as the `ended` tombstone at the row's time,
so a registry reading that is not newer cannot bring the session back; a later SessionStart hook or a newer registry reading does. `_listing` and
`_conclusive_listing` (`_without_unlisted`) drop a session held as unlisted while its registry reading is not newer, so the wake and takeover
jobs never take the stale file for a manager. `_gone(sprint, now)` is `presence.is_gone`: a started manager, not listed, whose session is held
as unlisted or that no session carried for `revive.GONE_AFTER_MS`; `_manager_state` and the view's `gone_sprints` read it, so the sprint says
`gone` with Retry (`sprints.manager_status`), never `started` or an idle session.

Held lines (#2445): `_unreachable_reason(sprint_id)` names why a sprint cannot be nudged (launching, stopping, stopped, closing, no started
manager, its account out until the reset, its manager gone) and `_say_held` prints `console: nudge_held|wake_held <sprint_id> <reason>` for a message,
a re-nudge, a retry of a lost turn, a Continue or a dropped wake the console holds back, once per change of reason (`_held_said`, in memory, cleared by
a send that goes through); no line carries the owner's text or the secret. `renudge` also says `console: confirmed_unread <sprint_id> <message ids>` (`_say_unread`, #2657) once per change of the set of messages the relay delivered that stay unread past `sprints.CONFIRMED_UNREAD_AFTER_MS` (`_unread_said`, in memory, cleared when the set empties or the sprint ends); the view carries the same fact as the row's `unread_text` and `unread_since`, and no card is made.

Bring-back (#893, ADR-console-017, amended by ADR-console-124): a sprint's manager that is gone while the sprint has a cause (`revive.cause`:
work, an unread message, an open owner card, a usage-limit stop (`_limit_stopped`: the manager session's folded state is `sessions.LIMIT`, whichever window; the listed quota move `_listed_move_due` reads the cause with `cards=False` (#2520, ADR-console-153: a listed idle manager that only waits on an owner card is not moved when its account runs out, until work, a message or answer, a limit stop or an ended run arrives) and `_quota_target` reads it whole, so such a manager moves to an account with room while its sprint waits on the owner, with no Continue) or an ended run (`_ended_run_ms`: the latest `delivery.gone` or `engine_run.ended` row of the sprint's project for an issue of its report, `revive.run_endings`, kept in `_run_ended`; it counts when it is after the manager was last listed, and it passes a stated wait) is woken
or replaced. `send_message` to a sprint whose started manager is not listed and reads as gone, or whose account is out, calls `_revive_one(sprint_id)`
(`_manager_away`): the same decision as `revive()` for that sprint, so its wake or takeover is reserved and dispatched at once, and the message takes the
usual nudge only when that decision is no step yet. The owner's own ask (#2445): `retry_manager` on a sprint whose manager `_manager_state` reads `gone` with Retry,
and `continue_sprint` on one (the no-progress mark is not needed), append `sprint.continued` (Continue) and reserve the bring-back now through `_ask_revive`
(`_reserve_revive` with `asked`, kept in `_asked` while the reservation stands): `revive.next_step`'s `asked` skips the cause rule, a stated wait
and `GONE_AFTER_MS`, and keeps the stall and limit checks and the room check, so with the manager's account out and no account with room both refuse with
`capacity.NO_ROOM_REFUSAL`, and neither raises `HAS_MANAGER` or `NOT_STUCK` for such a manager; a stopped, stopping, closing or done sprint is not asked for
(`revive.askable`: Retry then keeps `HAS_MANAGER`, Continue `NOT_STUCK`). An ask skips the two minutes, so while the last wake is under way (#2520, ADR-console-153:
`revive.wake_in_flight` over `_wake_seen_ms`, the later of `_last_listed` and the manager session's folded reading; a revival's wake or a message's `woken_at`) both, and a Retry on a missing manager, are refused `WAKING` before they append
`sprint.continued` or reserve anything: a wake sent and the session not yet listed is not resumed a second time. The takeover of an asked bring-back is a `_TakeoverReservation`, which `_prepared_launch` lets
pass the `STARTED` refusal as a move does. A card brings its manager back once (#2520, ADR-console-153): `revive.cause` holds `CARD` only while no ok revival is at or after `_card_ms`, the time of the sprint's newest open card (`view.sprint_card_ms` over the records `_waiting` reads), which `_revive_step`, `_revive_cause` and `_quota_target` pass; a new card, a message or answer and an ended run make the next bring-back due. `_fold` notes (`_note_ended`) each sprint whose gone manager such a row concerns, and `poll_deliveries` and `poll_engine_runs`, once the ingest lock is free, run `_revive_one` for it (`_revive_ended`), so the bring-back passes the stated wait at once and not at the wait's time. `revive()`, called by `_poll_loop` after `renudge()` (a failure is `console:
revive_failed <Type>: <message>`) and returning at once without a launcher, runs under the ingest lock
over each open sprint: a manager listed (`_manager_listed`) sets `_last_listed[sprint_id]` to now and
the sprint is skipped, as is a sprint reserved for a launch or a nudge. `_revive_step(sprint, now)` is
the one decision (`_reserve_revive`, which `_revive_one` runs for one sprint), `revive.next_step` over the sprint, `view.sprint_waiting` of its project's open
inbox records (`_waiting`), the time the manager was last listed (in memory, starting at the service's
construction, so a restarted console waits two minutes first), `now`, whether there is a nudger and
whether the manager's profile is out of quota (`out`: no wake then, #929; a takeover is unchanged);
`revive()`, `_revive_wake` and a takeover's `_prepared_launch` all call it, so a queued job is
decided again when it runs. The no-progress mark (`no_progress_at`, #929) does not hold the bring-back (#2418): a marked sprint whose manager is gone is
woken or taken over, and after its account's reset brought back, as an unmarked one is, the owner's Continue is no longer the handoff; it
stays bounded by `revive.LIMIT` and the stall. A successful launch with `takeover` of a sprint that is still marked (a plain takeover, a gone quota move or a listed move)
appends the console's `sprint.continued {sprint_id, goal}` and the `manager.started` row, which carries `continued: true` (and `moved: true` for a gone manager's quota move and a sign-out or removal move too, which also leave `_quota_held`), in one `log.append`, in that order
(`_record_launch`): the fold clears the mark and sets `idle_nudges` to 0, so the new manager is nudged from zero and a takeover never inherits a count at the limit. A wake writes no
continued row: the woken session is the one that gave up and is nudged again only when it answers or its work moves (idle rule 9). One whose report states a wait still ahead is not brought back until then unless its account is out and another has room. `STALL` appends one `manager.stalled {sprint_id, goal, reason}` row and
no job; `WAKE` reserves the sprint in `_nudging` and queues `_revive_wake`; `TAKEOVER` reserves it in
`_launching` with a `_TakeoverReservation` and queues the launch. A wake dispatch that raises frees
the reservation and appends one failed `manager.woken` row ("the wake could not start: ..."). The
wake job, off the lock, reads a fresh `listing()` and sends no wake when it shows the manager's name
(it sets `_last_listed` instead and appends nothing); it then reads the full listing as the nudges'
WAKE route does (`_wake_settings`, off the lock, so `Nudge.settings` and the row's `listing_failed`
follow the same rule, #949) and decides again under the lock
(`_wake_due`: open, manager not listed, `_revive_step` still `WAKE`) and sends no wake, appending
nothing, when the sprint was withdrawn or stopped having work during the listing; otherwise it calls
the nudger with the `revive` route and appends `manager.woken {sprint_id, goal, session_id, ok[, reason][, back]}` while the
sprint is open and the service not stopping; a failure also prints `console: wake_failed <sprint_id>
<reason>`, and `back` is true when the wake succeeded and the manager was listed or seen (a newer
`manager_seen_seq`) while the command ran; the reservation's end after a wake was sent, or one that could not start, also sets `_settled`, so a stop that waited out the wake defers for the resumed session. A takeover job reads the listing off the lock (one that
raises ends the reservation and appends nothing), then launches only while the sprint is open,
neither the fresh listing nor the folded sessions show the manager and `_revive_step` is still a
takeover; a release because only the fresh listing shows the manager appends `manager.held {sprint_id, goal, reason}` and prints
`console: takeover_held <sprint_id> <reason>` once per run of releases (`_unmatched`, cleared when the folded sessions list the manager), any other release appends nothing. A takeover the bring-back reserves because the manager's
account is out (`_quota_target`: out, and the step would otherwise be a wake or, during a stated wait, a takeover) carries the profile it
chose as `target` on its `_TakeoverReservation`. The launch is prepared on that profile without
choosing again, and with the account identity (its sign-in account and its counted reading's account
id) and the owner's pin as they were when it was reserved. When it is prepared, and again after the
permission read (`_unexcluded_launch`), it must pass `_move_holds`: the manager's account still out
(`_quota_wait`, which reads the sign-in history, so a late reply from an account the profile left
does not count), the pin and the account identity unchanged, and `capacity.room_for_move`: another account
than the manager's, by sign-in and by the account ids the counted readings of the target and its
sign-in aliases carry, not a duplicate of any profile, not kept for another login's waiting sprint,
and room by `manager.has_room` (reads `ok` or `reset`, not signed out, not excluded). It must also
still be scanned and not being removed. Otherwise the reservation ends, nothing is appended and the
sprint is marked in `_move_cancelled` until the manager's account has room: no later poll decides a
move again. The started manager row stays, and the sprint waits to wake its session after the reset
(#1279). A listed manager waiting on quota is moved too (#1378, ADR-console-020): when it is idle
or at its limit, the sprint is open, not stalled and has work to do (the no-progress mark does not hold the move, #2418:
a marked sprint is moved as an unmarked one is, with no Continue, and the launch records it continued), fewer than
`revive.LIMIT` counted revivals sit in the window, a launcher and a stopper exist, the move was not
cancelled and `_move_target` finds an account with room, `revive()` reserves a `_ListedMoveReservation`
(a `_TakeoverReservation` that remembers the sessions it stopped). Its job reads the conclusive listing, and just before the stop checks again under the lock that the
move still holds, that no listed or folded session of the name works (a fresh busy reading, as
`_working_now` judges it, or a folded state other than idle or limit releases the reservation) and that
every listed one is on the profile the manager runs under (`_manager_profile`, pinned on the reservation when it is made and read to the end of the move, so the SessionEnd of the stopped session does not give the record's account back: `_ListedMoveReservation.mine`, and the session it resumes, `.session`, issue 2539; else the move is cancelled). That account is `manager.live_profile`'s: the one profile every unended session of the name gives, whatever its rank, and unknown (no move, no Move offer, no wait, a refused `retry_manager`) when two of them name different profiles or one has no known one (issue 2568). It then stops
every listed session carrying the manager's name through `_stop_one`, off the lock, and reads the
conclusive listing again. It launches only when that listing shows neither the name nor a session it
stopped, no folded session of that name is left unstopped, and the move still holds; the same is checked
again after the permission read, with a fresh conclusive listing. Nothing listed to stop only releases it, unless the owner asked for the move.
An early move (issue 2488, ADR-console-135, `low_allowance`) uses the same reservation before the account is out: when the account the manager runs under still reads 15 percent or less left and not out, the sprint holds the warning of its key, a report is newer than the warning or 10 minutes have passed since it, and that key's early move was not called off (`_low_move`; a called-off one is kept in the sprint's `low_cancelled` by its key (a `manager.held` row with `low_allowance`, so a restart keeps it), not in `_move_cancelled`; a paused or waiting sprint, and one whose manager started an engine run still moving or waiting, is not moved early; the `manager.started` of an early move carries `low_allowance` and is no revival of the 3 an hour), a listed idle or limit manager is moved with no cause for it, to the account with the most room that reads more than 15 percent left (`_move_target` with `low`); with none, nothing is reserved. An early move called off (`_cancel_move`), or due with no such account (`revive`), is ended for its key and the manager gets one plain message (`_call_off_early_move`, `low_allowance.CALLED_OFF_TEXT`, a `sprint.messaged` row with `low_allowance_off`) in the same append as the `manager.held` row, so the warned manager carries on here; a restart keeps both.
On each poll `revive()` first records `sprint.continued {sprint_id, goal}` by the console for each open sprint whose
`no_progress_at` is set, whose manager's account is read as having room now (`_quota_wait` is None and a reading of it, so a profile the
console lacks never counts) and whose `capacity.account_out_through` (the out stretches of the profiles on the manager's account,
and of those that left it, each cut at the first room reading of another of them) is open or at or after the mark (`_continue_at_reset`, issue 2400, ADR-console-117): the
reset clears the mark, so the return and the idle nudge are no longer blocked. A mark set while the account had room, with no
out reading after it, stays.
`revive()` also keeps in `_room` the ids of the open, not stopping sprints whose manager's account is out and for which `_move_target` finds another
account with room, whatever the no-progress mark (issue 2400): recomputed on every poll from the live capacity view, replaced and
published when it differs, so a restart loses nothing; the view reads it as each sprint's `room`.
`revive()` also keeps in `_no_room` (#2445, ADR-console-124) the open sprints whose manager waits on its account's reset with no account to move it to (`_move_target` None)
and is stopped (gone, or `_limit_stopped`) with a cause (`_stopped_without_room`): recomputed every poll from the live capacity view and the fold, published when it
changes, so a restart loses nothing; the view reads it as `no_room`: one `wait` account-out card for each such sprint, and its unread messages read `waiting` for the reset.
`_unmoved` holds those of them whose manager is listed and not due a listed move (no stopper, the revival limit reached, no cause: `revive.cause`, or its listed session working, issue 2539): the view words such a sprint's row as a wait on the reset, not as the console moving it (#2418).
`revive()` keeps in `_move_notes` a `capacity.MoveNote` for each sprint whose move would be due but for the cancel mark and says why it is not moving:
no other account has room (no move offered), its session is unmatched (`_unmatched`) or its move was called off (a move is offered). The sprint line shows the note and, with a move offered, `POST /api/retry-manager` moves the manager, not retries it: it clears the marks and reserves a
`_ListedMoveReservation` with `asked` set on `_move_target`, refusing with `capacity.NO_ROOM_REFUSAL` when none is left.
Any other outcome cancels the move as #1279 does and a failed stop or listing writes `console: quota_move_failed <sprint_id> <reason>`. A move cancelled after its stop (the reservation's `stopped` is not empty, issue 2568) keeps `(session, account, the record's manager_session)` in `_pinned_wake`, in memory only: `_revive_wake` then wakes that session under that account in place of the record's, only while the record still names the same manager session (a later `manager.started` makes it stale), names it in the `manager.woken` row, drops the pair once its nudge is sent, and while no session of the name is unended reads the pair's account as the manager's (`_manager_profile`), so the wake waits on the account it resumes under, and `nudge_idle` prunes it with the sprint. The takeover's `manager.started` row carries `"moved": true` and the sprint leaves `_quota_held`, so the digest says the
sprint moved to another account and the new manager's first send is not an after-the-reset resume. A launch is a takeover when it was reserved by the bring-back
or is a retry of a stalled sprint or of a manager row that is a takeover; every manager row it writes
(`manager.started`, `manager.failed` including the missing-secret one, `manager.waiting`) carries `"takeover": true` and `"goal"`, every `manager.started` carries `"seen_after"` (the sprint's
`manager_seen_seq` when the launch was prepared, 0 if none) so the fold keeps a session seen while the launcher returned, and the launch uses `manager.new_launch(..., takeover=True)`.
A takeover passes `resume=` `manager.earlier_session` (the session the sprint's recorded launch id names, never a later session of the same name) and, from the conclusive listing that a retry or a move also reads (a raise leaves none), `unheld=` the `revive.unheld_block` of the in-work issues (effective stage) no listed session or engine run holds. Under the lock `manager.checked_resume` judges the transcript on the launch's own profile; off it a resume sets `Launch.recorded` when the profile's full listing (`_wake_settings`) shows the session's record, and `manager.launch_or_fresh` follows a refused resume (`manager.ResumeRefused` only) with one fresh launch in the same job, recording only its outcome. The nudger, launcher and listing are never called with the ingest lock held; the owner's text and the secret appear in no new row or stderr line.

Idle managers (#929, ADR-console-020): a manager listed in state `idle` or `limit` while its sprint has
work is told to go on. `_quota_wait(sprint)`, under the ingest lock, is `manager.quota_wait` over
`capacity.capacity_view` of the last poll's profiles (what the view shows) and the manager row's
profile: a `Wait` while that profile reads out. It also keeps the quota mark `_quota_held` (in
memory, lost on a restart): a started manager with work and an account that is out joins it, a
sprint without work leaves it. `_moved` is `idle.last_moved` of the log, rebuilt at construction and
extended by `_fold`, so a run that moved and then ended (`delivery.gone`) still holds the nudge.
`_worked` (#2399) is `activity.fold` of the log (the working intervals of each session and the delivery-moving intervals of each
session's runs), kept in memory only and written nowhere: rebuilt from the log at construction beside `_moved`, extended by `_fold`
on every append, and pruned (`activity.prune`) of intervals that ended more than `HOST_WEEK_DAYS` + 2 days before the clock, the host
week window plus a day, an open one kept. It is handed to `derive_view` as `activity` in the owner's view and in each guest's view
(which names the sprints a guest can see, so another project's sessions reach none of them), so a sprint's lane draws its manager's
working time and its deliveries' moving time as working, and a service rebuilt from the same log draws the same.
`nudge_idle()`, called by `_poll_loop` after `revive()` in its own try (a failure is `console:
idle_nudge_failed <Type>: <message>`) and returning at once without a nudger, runs under the lock
over each open sprint that is in none of `_nudging`, `_launching` and `_stopping`: the manager's
folded session (`_manager_session`, lowest session id), `active` (the larger of that session's last
movement and the sprint's `_settled`, the last launch, nudge or wake), `run_ms` (`_run_moved`: the
latest movement of a run of that session that has not ended: the larger `moved_ms` of its
`_deliveries` rows and of `_run_moves`, which `poll_deliveries` rebuilds each poll with the journal
mtime of every unended run it read, whether or not the run names an issue; a manager with such a
run is not nudged until it has been still for `idle.RUN_STILL_MS`, 30 minutes, #974) and `run_wait`
(`_run_wait`: whether such a run reads a wait the movement reading shows, `view.fresh_wait` of
`view.wait_signals` of the sprint over the project's `_movement` narrowed to the issues of the
session's runs in `_deliveries`: CI on its pull request, a committing delivery, a release step or
the land lock seen within the quiet window; a manager whose run reads one is neither nudged nor
given up on, however long the run has been still, #1381), the sprint's
waiting count and its quota; a sprint not out whose manager row is not `started` or whose manager is seen
`working` leaves `_quota_held` (resumed without a send, no sentence). Then `idle.next_step` decides (it gives
nothing while the report's stated wait or pause holds, `sprints.stated_hold`, #1380: no nudge and
no `manager.no_progress` row are made then, while message, answer, brief and stop sends do not
read it; a typed wait whose helper `helper_wait.liveness` reads gone, over `_sessions` (and `_gone_sessions`) and `_engine_states` (and `_engine_earlier`), is
passed as `helper_gone` and holds nothing, #2490, so the first check rules 6 to 10 allow nudges): `GIVE_UP` appends one `manager.no_progress {sprint_id, goal, status}` (the report's status line or
null; a sprint already marked gets `None` there, so no second row, and the mark never holds a nudge: a marked sprint below
`idle.LIMIT`, or whose manager answered or whose work moved since the last nudge, is nudged as an unmarked one is, #2418), `NUDGE` reserves the sprint in `_nudging` and dispatches `_idle_nudge` after the lock. `idle.next_step` also gets
`answered_ms` and `moved_ms` (#2399), `view.sprint_progress`'s two readings (the manager session's latest working moment from `_worked`; the latest
movement of any delivery or engine run of the sprint, whichever session runs it), here and in `_idle_due`, so a manager that answered its last nudge,
or a sprint whose work moved since it, is nudged again, not given up on. Before it decides, a sprint whose `no_progress_at` is set
but for which `view.no_progress_shown` is false (the manager worked, or a delivery moved, after the card's window start) gets one
`manager.progressed {sprint_id}` row and nothing else that poll; the sprint fold clears `no_progress_at` and `idle_nudges` on it, so nudging resumes,
and it is not the owner's Continue (the digest and the thread ignore it). It is written once per stale card.
`_idle_nudge(sprint_id, forced)` decides again under the lock (`_idle_due`), reads the listing off
the lock (a manager not listed sends nothing and appends nothing: the bring-back owns a gone
manager), decides once more under the lock (the quota recheck, bound to the listed session: a folded manager session with another id sends nothing, #1381) and sends nothing when the fresh listing's reading of the manager shows it `working` (`_working_now`: a reading not newer than the session's newest hook does not count), calls the nudger off the lock with a
`continue` route `nudge.Nudge` to the lowest listed session, and appends one `manager.nudged
{sprint_id, goal, session_id, ok[, reason][, resumed]}` while the sprint is open and the service not
stopping (a failure also prints `console: idle_nudge_failed <sprint_id> <reason>`). A dispatch
that raises is a failed nudge with reason `the nudge could not start: <Type>: <message>`. After a
quota wait one send resumes the sprint: the first successful send recorded for a sprint in
`_quota_held` that still has work, whether a held message (`sprint.nudged`), an idle nudge or a wake
(`manager.woken`), carries `"resumed": true` and clears the mark (`_resume`); the idle nudge waits
`idle.IDLE_AFTER_MS` after any send because every send sets `_settled`. `continue_sprint(project_id,
sprint_id)` (`POST /api/continue`, body `{"project_id", "sprint_id"}`, at most `MAX_CONTINUE_BYTES`;
a bad body is 400 `bad continue`, a refusal 409, any other failure 500 `continue failed`) raises
`Refused(NOT_OPEN)` unless the sprint is open and of that project and `Refused(NOT_STUCK)` unless
its `no_progress_at` is set, appending nothing; else it appends one `sprint.continued {sprint_id,
goal}` and, with a nudger and the sprint in none of `_nudging`, `_launching` and `_stopping`,
reserves it and dispatches one forced idle nudge (the idle-time and spacing rules are skipped, every
other rule holds). The nudger, the listing and the full listing are never called with the ingest
lock held, and no row or stderr line carries the owner's text or the sprint's secret.

A manager turn that ended early (#2398, ADR-console-116): `ingest_hook`, for a `StopFailure` hook whose `error` is not `rate_limit`
from the session an open sprint holds as `manager_session`, calls `sprints.lost_reads` with the session's previous `turn_ms`
(read before the hook is folded), the hook's own time and the sprint's latest send (`_last_send_ms`: a message reply, the report, a
question round, a notice or the closing; a send anywhere in the turn ends the claim, and a project question is the owner's, so no
send) and, when it names messages, appends one `sprint.turn_lost` row in the same `log.append` call as the hook's own row.
`retry_lost()`, called by `_poll_loop` after `nudge_idle()` in
its own try (a failure is `console: retry_failed <Type>: <message>`) and returning at once without a nudger, reserves in
`_nudging` each reachable sprint (`_reachable`) that is in none of `_nudging`, `_launching` and `_stopping` and for which
`sprints.retry_step` gives `RETRY`, and dispatches `_retry`. The job decides again under the lock (`sprints.retry_due`) and
sends through `_reach` with `only_idle`: a listed manager that is idle (the registry and the folded session agree, and no fresh
reading shows it working, judged on the listing `_reach` itself sends from) gets a relay on the `retry` route, a listed working one
gets nothing, and one the listing does not show with a known
`manager_session` gets a wake on the `retry_wake` route with the settings refresh and listing checks of `_reach`, both carrying
`nudge.RETRY_TEXT`. The job appends one `sprint.retried {sprint_id, covers, route, ok[, reason][, permission]}` row when it sent or failed
(`permission` is the mode the wake's settings refresh wrote; the log's count resumes after a restart), sets `_settled`, releases
`_nudging` and dispatches any follow-up nudge a message that
arrived meanwhile asked for. `renudge` leaves a message a lost turn gave back to `retry_lost`. `sprint inbox` marks an entry the lost turn gave back with `earlier_turn_ended: true`.

Retention (ADR-console-001): construction runs one retention pass (`EventLog.retain`) after
opening the log and before reading its events, and `RETENTION_THREAD`, started by `start()`, calls
`retain()` every `retention_seconds` (`RETENTION_SECONDS`, one day). A pass that removed rows
re-folds the sessions, the inbox records and the project questions and re-derives the last look and the moments from the
log under the ingest lock, with the construction code, and publishes, so the running digest equals
the one a restart would publish, and a later change is judged against what the log still holds. A failing pass
is one stderr line `console: retention_failed <Type>: <message>` and the loop goes on. Each pass, the
construction's included, also sweeps `pictures/` (ADR-console-036): it removes every picture that no
row references (`pictures.referenced` of the log's events) once its age, by `self._clock()`, is more
than one day, whether or not the pass removed rows. A failing sweep is one stderr line
`console: picture_sweep_failed <Type>: <message>`; neither construction nor `retain()` raises for it.

Digest: the view carries `digest.digest(moments, last look, now)` (see `digest.py`). The last look
is the newest `page.looked` event of the log, the same for every client and across restarts; the
moments are folded from each appended batch against the sessions, inbox and sprints before it, and only those
after the current window start are kept. The window of a first visit moves with the clock, so
`DIGEST_THREAD`, started by `start()`, calls `expire_digest()` every `digest_seconds`
(`DIGEST_SECONDS`): it trims the moments to the window and publishes, which changes the view only
when a moment left. A failure is one stderr line `console: digest_expiry_failed <Type>: <message>`
and the loop goes on.

Deliveries (#858): after each `poll_sessions()` the same thread calls `poll_deliveries()`, which
reads the run journals (see `deliveries.py`) of every folded session that is not ended and has a
repository, under the `projects` directory beside each of `session_dirs()`, outside the ingest
lock, and then appends `delivery.seen` and `delivery.gone` rows and publishes under it (every
poll publishes, so the minutes since a run moved advance; an unchanged view bumps no version). A
journal is read incrementally; one that was truncated or replaced is folded again from its start.
A run leaves only when its final record exists or its journal is confirmed absent (its listing
succeeded without it); a journal or a listing that cannot be read keeps the run's last
observation. A run that names no issue is not listed. A branch names its issue through the
project's configured branch pattern, `branch_pattern_of(repo)` (default
`deliveries.configured_branch_pattern`, kept once resolved); while it is None no run of that
repository names an issue, and a run read under another pattern is folded again from its start.
A state request reads memory only. Stderr lines: `console: delivery_poll_failed <Type>: <message>`
(a poll that raised, once per failed poll), `console: branch_pattern_unresolved <repo>` (a
repository's pattern did not resolve, again only after it resolved in between), `console: journal_unreadable <path> <reason>` (a journal or its final record turned
unreadable, again only after it read successfully in between) and `console: journals_unreadable
<session_id> <reason>` (a session's journal listing turned unreadable, likewise).
Engine runs: right after `poll_deliveries()` the same thread calls `poll_engine_runs()`, which reads the runs
root with `engine_runs.EngineRuns` outside the ingest lock (none without `engine_runs_root`), holds the states in memory,
logs only the ending of a run (`engine_run.ended`, once per run, see `engine_runs.py` P10) and the poll date of a run with no recorded end (`engine_run.gone`, P16) and publishes. Stderr lines: `console: engine_run_unreadable <run> <reason>` (once, until it reads again)
and `console: engine_poll_failed <Type>: <message>`.

Spend (#1134): the thread named `SPEND_THREAD`, started by `start()`, calls `poll_spend()` every
`spend_seconds` (`SPEND_SECONDS`), the first poll `spend_first_seconds` after `start()` (default 0.0, so the
first read starts at once and not a minute later, #2606); construction never
reads a transcript, so the view's `spend` is null until that poll; a question job runs
no spend read of its own (#2606, ADR-console-128: it answers with `_spend_view` as it stands and the records say `spend_state`); the spend loop and a direct `poll_spend()` hold one lock so they
never read at once, and a deeper answer's after-read takes that lock only when it is free and is skipped while a read runs (ADR-console-101 D4). The view's `spend_state` (#2606), held in memory only, is `reading` from construction until a read publishes
(and again on every process start), `read` once `poll_spend` has published a view, and `unreadable` when a cold read finds every
transcript root unlistable (the state is set and published under the ingest lock before `poll_spend` raises); a warm service
that loses its roots keeps `read` and its view. `close()` joins that thread for at
most `SPEND_CLOSE_SECONDS` (2.0): the read is given `self._stop.is_set` and stops between files, a stopped read publishes
nothing, `_poll_spend` checks the stop under the ingest lock before it sets the view or publishes, and a thread still alive
after the bound is left behind with `console: spend_read_unstopped <seconds>` on stderr (#2606). `poll_spend()` reads the session,
session-subagent and workflow agent transcripts under the `projects` directory beside each of
`session_dirs()` and the run ledgers under `engine_runs_root` that attribute an engine session (see `spend.py`), and on darwin the keepalive ping log (`ping_log()`), outside the
ingest lock, then builds the spend view and publishes it under that lock; it appends nothing to the
log. The reader keeps a record, `spend-record.sqlite3` in the folder of `events.sqlite3` (`spend.RECORD_FILE`, #2619,
ADR-console-133): construction opens nothing, the first read opens it (a record that is missing, damaged or priced by
another table is replaced and read cold, the view staying `reading` and null until that read publishes), and a read
that found its record damaged and rebuilt it (`rebuilding`) publishes nothing, like a stopped one, the last view
staying; `close()` closes the record once no read runs. The account of a session is folded from the log's `session.seen` and `session.profile` rows
(`spend.session_profiles`) and is kept after `session.gone`, for as long as those rows are retained.
A question session's spend is the `questions` aspect, its sessions folded from the
`project_question.asked` rows' `session_id` and `profile` (`spend.question_sessions`), on
construction and on each append. The asked and answered rows are folded by
`project_question.asked_questions` into each project entry's `questions`, at construction and on
each append; a retention pass that removed rows re-folds them from the retained log, as a restart
would, so a follow-up is admitted and grouped against what the log still holds (#1178).
A failed iteration is one stderr line `console: spend_poll_failed <Type>: <message>` and the loop
goes on.

Construction order: bind the server (an `OSError` propagates and nothing else is
opened); load or create the page token (a `write_guard.TokenError` propagates: the service does
not start); open the event log; run one retention pass; fold the projects, the sessions, the inbox,
the read health, the deliveries, the sprints, the withdrawn ids and the pending stops, then the last look and the digest moments, from it; publish
the view; sample the registry's signature; `refresh()`; `poll_sessions()`; `poll_deliveries()`. The
absent set starts empty, so a restart drops a session only after two polls miss
it. On any failure after the bind, what was opened is closed and the exception
re-raised. `start()` serves on daemon threads named `console-http` and, with a guest socket, `console-guest-http`, each
polling for shutdown every `SERVE_POLL_SECONDS`, and starts the spend thread; `close()` sets the stop flag, then
`closing`, wakes every waiter, joins the watcher, the session poll, the probe loop, the tracker, movement,
retention, digest and spend threads and the folder-trust start thread, shuts both servers down together and tears the rest down; it is idempotent.

`POST /api/project-question` (#1176, ADR-console-058) carries one JSON body of `project_id` and
`question`, and optionally a non-empty string `thread_id` (#1178, ADR-console-062), an optional
`request_key` of 32 lowercase hex digits that the console asks once per project (ADR-console-089) and an
optional boolean `deep` (#1274, ADR-console-101)
(`MAX_PROJECT_QUESTION_BYTES`, 16384, the checks of the goal route): a body
`project_question.parse_ask` does not accept (a non-boolean `deep` included) is 400 `bad question`; `project_question.Refused` is
one stderr line `console: project_question_refused <reason>` and 409 with the reason; any other
exception is `console: project_question_failed <Type>: <message>` and 500 `question failed`;
success is an empty `204`, sent once the question is accepted and its job handed to
`project_question_dispatch` (default: a new daemon thread named `PROJECT_QUESTION_THREAD`), never
once it is answered. `ask_project_question(project_id, text, thread_id=None, request_key=None, *, deep=False)` admits a question under the ingest
lock, in this order: a credential-shaped text is `Refused` first (#1272, `project_question.CREDENTIAL`,
before the lock and every check below, never repeating the text), no `project_asker` is `Refused` "questions are not available on this host
yet", a set stop flag is `Refused` "the console is stopping", an unregistered project, the
question's own checks, with a `thread_id` only the follow-up checks of
`project_question.follow_up` (`deep_follow_up` for a `deep` one, which also refuses a thread whose last question is
already deep or has other text, `DEEP_STALE`) against the project's folded questions (an unknown thread, a thread
whose last question is not answered, a thread too long to carry), and no account the console would
start a session under (`_session_choice`); a refusal appends nothing and counts nothing. An
accepted question appends one `project_question.asked` row (`question_id`, `question`, `profile`,
`session_id`, the last also passed as the session's `--session-id`, and for a follow-up the
`thread_id` and `request_key` it was given, and `deep` true for a deeper question) and, for a keyed question, one `project_question.keyed` receipt row (`request_key`, `question_id`) in the same append, which retention never removes, so the key finds its question after the asked row is gone; it counts itself open in that same section. A follow-up's session gets
the turns `follow_up` returned at admission in its prompt and nothing else changes: its routes,
model, flags, settings and cap are a first question's (ADR-console-062). Its job reads the project's reach (its read-only routes and its GitHub repository,
`project_question.reach_of`; a contract that cannot be resolved is a
`failed` answer naming why, never "no routes", and starts no session; one stderr line `console:
project_question_contract_failed <question_id> <Type>: <message>`), then gathers the project's own
records (`question_records.project_records`, ADR-console-089, first reading spend when no poll has yet) after the reach and before the
session, which open with the `status` part (#2784, ADR-console-151): outside the ingest lock the job shows
`project_question.PRODUCTION_DOING` and runs `production_read.read_production` of the reach's routes through the `production_runner` seam
(default `project_question.run_route`; the console's environment less the repository variables and the reach's `unset`), reads the
releases through the `release_reader` seam (default `project_question.read_releases`; a failure is an unreadable entry with its
reason, one stderr line `console: project_question_releases_failed <question_id> <Type>: <message>`), and `_question_records` builds the
part from those two reads, the live deliveries and sprints, the held checks, the asker's own view cards (`_view_cards_and_notices`) and
`_now()`, a guest's scrubbed as the rest of their file. The session is given no route (`new_ask(routes=())`, `production_declared` true
when the reach has one), so its settings, hook and prompt hold none. Nothing is cached: each question reads again. A project question whose reach has no route appends one kept `project.production_gap` row when the fold (`_production_gaps`, `project_question.production_gaps`) shows no open gap for the project, and one whose reach has a route appends the `project.production_gap.closed` row when a gap is open (`_note_production_gap`, #2784, ADR-console-151); the owner's view publishes the open gaps as `home.production_gaps`. The records are gathered under the ingest lock and only while the project still holds the root the question was asked in (a deeper question then reads its project's transcript aggregates outside the lock, `transcript_digest.project_runs`, and after its answer is recorded its job reads spend once, so the session's own spend shows without waiting for the next poll); a gathering that raises (a root taken by another project included) is a `failed` answer with one stderr line `console:
project_question_records_failed <question_id> <Type>: <message>` and starts no session; then runs the asker under the
chosen profile's client-run count (`_client_run`), so an account removal waits for a running
question and a question whose profile is being removed or already removed fails without starting a
session (`claude-account` would otherwise recreate a removed profile directory). A job that finds
the stop flag set answers `failed` without a session. Every accepted question records exactly one
`project_question.answered` row (`question_id`, `outcome`, `answer` or `reason`) and releases its
count on every path; an outcome other than `answered` is also one stderr line `console:
project_question_unanswered <question_id> <reason>`, and a row that cannot be appended is one
`console: project_question_unrecorded <question_id> <Type>: <message>`. `close()` waits, after
the approval workers and before the server and the log close, until no accepted question is
unanswered and then joins the question workers; the stop flag, set first, also cancels a running
session. Nothing in this path reads the tracker or the forge.

A running question shows what its session is doing (#2783, ADR-console-142). `_question_progress` (question id to `view.QuestionProgress`, a
`VIEW_INPUTS` member) is in the console's memory only: never written to the log, lost on a restart. An accepted question gets
`project_question.START_DOING` in the same ingest section as its asked row, so the doing-line is on the page before the job is
dispatched. The job gives the `Ask` a `report` callback (`_report_question`): it stores the `Progress` each stream line folds to and
publishes, guests included, only when the doing-line or `project_question.progress_text` changed.
Between passes the owner's served bytes carry it already (#2818, ADR-console-143): the accept and each such report draw the project's `questions` member
again (`_draw_question_live`, `view.question_member` over the inputs a pass reads) and splice it into `_view` as the top-level `question_live` member beside
`_view_base`, the last pass's bytes, with a version bump, so the owner's stream sends a whole-view frame and `GET /api/state` serves it without a pass. These
two writes are `_publish(drawn_by_overlay=True)`: they count in `_marked` and leave `_owner_marked`, which every other write sets to `_marked`. A pass whose
`covered` reaches a member's mark drops it (`_publish_derived`, or a skipped pass, `_settle_question_live`; neither takes `_ingest` while it holds `_published`). The answered, failed and timed-out
row and a delete draw the member again too, as ordinary writes (`_owner_marked` follows them), so the final answer, or a stopped question's kept lines and `stopped_text`, stay served until a pass covers that row. The guests' snapshot is never touched:
a guest sees the progress a pass gives them. The overlay is in memory only and a restart loses it. `_record_project_answer` still stores
`project_question.stored_text(outcome.answer)` (`withhold`'s text, unless that would draw half of a split secret), and in the same section as the answered row drops the entry for an answer or keeps it marked
stopped for any other outcome (the view then keeps the shown lines and adds `view.ASK_STOPPED_MIDWAY_TEXT`);
`delete_question_thread` drops the thread's entries.

`POST /api/project-question-delete` (#1272, ADR-console-093) carries one JSON body of exactly
`project_id` and `thread_id` (`MAX_PROJECT_QUESTION_DELETE_BYTES`, 4096), is a page write and so
owner-only, and deletes one question thread: a body `project_question.parse_delete_request` does
not accept is 400 `bad delete`; `project_question.Refused` is one stderr line `console:
project_question_delete_refused <reason>` and 409 with the reason; any other exception is
`console: project_question_delete_failed <Type>: <message>` and 500 `delete failed`; success is an
empty `204`. `delete_question_thread(project_id, thread_id)` decides under the ingest lock, in
this order: an unregistered project, a thread id that is not one of the project's threads, and a
thread any of whose questions has a running session (`_project_questions_running`, the ids
counted open until `_record_project_answer` releases them) are each `Refused`, and a refusal
appends nothing; a question left working by a crash has no running session and is deletable. An
accepted delete has `EventLog.delete_question_thread` remove the thread's asked and answered rows
and write one `project_question.deleted` record holding only the question ids and the thread id,
kept forever, and applies that record through the fold, so the published view drops the thread
and a follow-up naming it is `THREAD_UNKNOWN`. It starts no session and reads no tracker. What
stays: a `project_question.keyed` receipt, so a keyed re-send returns the deleted question's id
and starts nothing, the session's own transcript outside the log, and the session's spend, which
`_spend_questions` keeps under Questions until a restart rebuilds it from the surviving asked rows.
"""

import contextlib
import copy
import dataclasses
import errno
import fcntl
import gc
import glob
import hashlib
import hmac
import io
import http.server
import json
import math
import socket
import socketserver
import stat
import sys
import os
import pickle
import threading
import tempfile
import time
import traceback
import types
import uuid
import collections
import concurrent.futures
from collections import OrderedDict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from datetime import datetime, timedelta, timezone, tzinfo
from fractions import Fraction
from pathlib import Path
from urllib.parse import parse_qsl, unquote

from agent_tools.console import (
    action_permit, card_entries, project_question, question_limits, account_add, account_remove, activation, card_parts, checkout_remote, clock_due, activation_run, answer, approve, capacity, contract_draft, deliveries, digest, engine_runs, exclusion, held_checks, helper_wait, idle, inbox, look_card, low_allowance,
    folder_trust, cpu_parts, first_read, guest, hours_keep, manager, movement, nudge, peer, permission, permit, pin, plan_questions, presence, probe, problems, production_read, question_records, prompt_card, register, release_card, request_timing, revive, pictures, sessions, signin, signin_run, spend, sprints, start_cost, suite_time, transcript_digest, write_guard)
from agent_tools.console import activity as worked_activity  # `ConsoleService` takes an `activity` reader: the module needs another name
from agent_tools.hosts import host_alerts_panel
from agent_tools.system import github_remote
from agent_tools.console.action_permit import PERMIT_LANDED_SECONDS, ActionPermit
from agent_tools.console.pictures import NotPng, checked_complete_png, store as store_png  # `state_goal` has a `pictures` parameter
from agent_tools.console.event_log import (
    BRIEF_APPROVED, BRIEF_REPLIED, BRIEF_SENT, FAULT_DECLARED, INBOX_ACTIVATED, FAULT_WITHDRAWN, GOAL_STATED, GOAL_WITHDRAWN, MANAGER_FAILED,
    MANAGER_HELD, MANAGER_NO_PROGRESS, MANAGER_NUDGED, MANAGER_PROGRESSED, MANAGER_STALLED, MANAGER_STARTED, MANAGER_STOP_FAILED,
    MANAGER_STOPPED, MANAGER_WAITING, MANAGER_WOKEN, NOTICE_NUDGED, NOTICE_POSTED, NOTICE_WITHDRAWN,
    PROBLEM_CLOSED, PROBLEM_REPORTED,
    LOOK_RECORDED, PERMIT_JUDGED, PERMIT_LANDED, PROJECT_PRODUCTION_GAP, PROJECT_PRODUCTION_GAP_CLOSED, PROJECT_QUESTION_ANSWERED, PROJECT_QUESTION_ASKED, PROJECT_QUESTION_KEYED,
    QUESTION_ANSWERED, QUESTION_WITHDRAWN, QUESTIONS_ASKED,
    SHARING_COLLEAGUE, SHARING_OWNER, SHARING_REMOVED, SHARING_TAILNET,
    SPRINT_ANSWERED, SPRINT_CONTINUED, SPRINT_FETCHED, SPRINT_MESSAGED, SPRINT_NUDGED, SPRINT_CLOSED,
    SPRINT_READ, SPRINT_REPORTED,
    SPRINT_RETRIED, SPRINT_STOP_REQUESTED, SPRINT_TURN_LOST, Event,
    EventLog, utc_now)
from agent_tools.console.view import (
    HOST_WEEK_DAYS, INBOX_CHANGED, InboxRecord, ReadState, derive_view, encode_view, fresh_wait, health_change, inbox_changes,
    inbox_past, inbox_records, is_waiting, offers_activate, project_for, project_states, read_states,
    QuestionProgress, question_member, registry_changes, no_progress_shown, sprint_absent_managers, sprint_issue_numbers, sprint_nudge_replies, sprint_progress,
    sprint_sessions_of,
    sprint_card_ms, sprint_waiting, tracker_sprint, wait_signals)
from agent_tools.project_contract import agent_platform
from agent_tools.system.forge_api import ForgeError
from agent_tools.verification import verify_answer


def _waits_on(item: Mapping) -> str:
    """Who an open card waits on: a held-checks card the people its checks are addressed to (each check's `to`, None the owner), else its `to`, else the owner."""
    if item.get("reason") == held_checks.REASON and item.get("checks"):
        return " and ".join(dict.fromkeys(check.get("to") or "owner" for check in item["checks"]))
    return item.get("to") or "owner"


def _view_cards_and_notices(shown: bytes, listed: Collection[str]) -> tuple[dict | None, dict | None]:
    """The open cards and notices of a published view, by listed project id, for a whole-console question (ADR-console-138).

    A card is an open `inbox.open` entry naming a listed project (`reason`, `headline`, `waiting_since`, and `waits_on`:
    the colleague it is with, for a held-checks card the people its checks are with, else the owner); a notice is one of a project entry's open notices (the poster as `title`,
    `text`, `at`). A view that cannot be read gives (None, None), unknown and never empty.
    """
    try:
        document = json.loads(shown)
        cards: dict[str, list[dict]] = {pid: [] for pid in listed}
        notices: dict[str, list[dict]] = {pid: [] for pid in listed}
        for item in document["inbox"]["open"]:
            if item.get("project_id") in cards and not item.get("answered"):
                cards[item["project_id"]].append({
                    "reason": item.get("reason"), "headline": item.get("headline"),
                    "waiting_since": item.get("waiting_since"), "waits_on": _waits_on(item)})
        for entry in document["entries"]:
            for project in entry["projects"] if entry.get("type") == "quiet_group" else (entry,):
                if project.get("project_id") in notices:
                    notices[project["project_id"]].extend(
                        {"title": note.get("poster"), "text": note.get("text"), "at": note.get("at")}
                        for note in project.get("notices") or ())
    except (ValueError, KeyError, TypeError, AttributeError):
        return None, None
    return cards, notices


def _by(actor: "guest.GuestActor | None") -> dict:
    """The `by` member a guest's row carries; an owner's row carries none."""
    return {} if actor is None else {"by": actor.login}


def _wait_reason(wait: "manager.Wait") -> dict:
    """The `reason` member of a `manager.waiting` row for `wait`: only a wait for an account that is signed in and included
    carries one (issue 2400), so the row never says its account is out of allowance."""
    return {"reason": wait.reason} if wait.reason is not None else {}


def _epoch_ms(at: str) -> int:
    return int(datetime.fromisoformat(at).timestamp() * 1000)


def _reduced(questions: list[dict]) -> list[tuple[str, list[str]]]:
    return [(q["question"], list(q["options"])) for q in questions]


HOST = "127.0.0.1"
DEFAULT_PORT = 27184
NUDGE_HELD = "nudge_held"  # the stderr line of a nudge held back (#2445)
WAKE_HELD = "wake_held"
PEER_LOOKUPS = 8  # concurrent holder lookups on the owner port (#1294)
CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
       "connect-src 'self'; img-src data: blob:; base-uri 'none'; form-action 'none'; "
       "frame-ancestors 'none'")
PAGE: bytes = Path(__file__).with_name("page.html").read_bytes()
DOOR_OWNER = b'<meta name="console-door" id="console-door" content="owner">'
DOOR_GUEST = b'<meta name="console-door" id="console-door" content="guest">'
GUEST_PAGE: bytes = PAGE.replace(DOOR_OWNER, DOOR_GUEST)
LAYOUT_DESK = b'<meta name="console-layout" id="console-layout" content="desk">'
LAYOUT_HOME = b'<meta name="console-layout" id="console-layout" content="home">'
HOME_PAGE: bytes = PAGE.replace(LAYOUT_DESK, LAYOUT_HOME)
GUEST_HOME_PAGE: bytes = HOME_PAGE.replace(DOOR_OWNER, DOOR_GUEST)
REACH_AWAY = b'<meta name="console-reach" id="console-reach" content="away">'
AWAY_HOME_PAGE: bytes = HOME_PAGE  # the owner's own login at the guest door (issue 2903): the owner door and the `away` reach
SPEND_PAGE: bytes = Path(__file__).with_name("spend.html").read_bytes()
BACKLOG = 16
POLL_SECONDS = 0.25
# serve_forever's poll: each shutdown() waits up to one poll for its loop to see the request.
SERVE_POLL_SECONDS = 0.05
DRAIN_POLL_SECONDS = 0.25
KEEPALIVE_SECONDS = 15.0
WATCH_THREAD = "console-registry-watch"
SPEND_PAGE_PATH = "/spend"
HOOK_PATH = "/api/hooks"
LOOKED_PATH = "/api/looked"
ANSWER_PATH = "/api/answer"
GOAL_PATH = "/api/goal"
WITHDRAW_PATH = "/api/withdraw"
APPROVE_PATH = "/api/approve"
REPLY_PATH = "/api/reply"
RETRY_PATH = "/api/retry-manager"
CONTINUE_PATH = "/api/continue"
EXCLUSION_PATH = "/api/exclusion"
PIN_PATH = "/api/pin"
BRIEF_PATH = "/api/brief"
REPORT_PATH = "/api/report"
CLOSE_PATH = "/api/close"
STOP_PATH = "/api/stop"
STOP_COPY_PATH = "/api/stop-copy"
NO_COPY = "no second manager stands for that sprint"
STATUS_PATH = "/api/sprint-status"
PROFILE_PATH = "/api/profile"
EXCLUDED_PATH = "/api/excluded"
MESSAGE_PATH = "/api/message"
INBOX_PATH = "/api/inbox"
INBOX_CONFIRM_PATH = "/api/inbox-confirm"
MESSAGE_REPLY_PATH = "/api/message-reply"
ASK_PATH = "/api/ask"
WITHDRAW_QUESTION_PATH = "/api/withdraw-question"
NOTICE_PATH = "/api/notice"
LIVE_FAULT_PATH = "/api/live-fault"
PROBLEM_PATH = "/api/problem"
PROBLEMS_PATH = "/api/problems"
LIVE_FAULT_WITHDRAW_PATH = "/api/live-fault-withdraw"
NOTICES_PATH = "/api/notices"
PERMIT_PATH = "/api/permit"
PROMPT_PATH = prompt_card.ASK_PATH
PROMPT_ANSWER_PATH = prompt_card.ANSWER_PATH
WITHDRAW_NOTICE_PATH = "/api/withdraw-notice"
OWNER_NOTICE_PATH = "/api/owner-notice"
OWNER_NOTICE_WITHDRAW_PATH = "/api/owner-notice-withdraw"
ACTIVATE_PATH = "/api/activate"
ACTIVATE_NOTHING = "nothing to activate"
ACTIVATE_RUNNING = "an activation is already running"
ACTIVATE_MOVED = "that version is no longer the latest main version on origin"
ACTIVATE_UNREADABLE = "the latest main version on origin could not be read"
ROUND_ANSWER_PATH = "/api/round-answer"
LOOK_RETRY_PATH = "/api/look-retry"
CHECK_PATH = "/api/check-answer"
ACCEPT_ALL_PATH = "/api/check-accept-all"
SIGNIN_PATH = "/api/signin"
SIGNIN_CODE_PATH = "/api/signin-code"
SIGNIN_CANCEL_PATH = "/api/signin-cancel"
SIGNIN_LINK_PATH = "/api/signin-link"
ACCOUNT_ADD_PATH = "/api/account-add"
ACCOUNT_REMOVE_PATH = "/api/account-remove"
ACCOUNT_SIGNOUT_PATH = "/api/account-signout"
REGISTER_PATH = "/api/register-project"
PLAN_ANSWER_PATH = "/api/plan-answer"
PLAN_APPROVE_PATH = "/api/plan-approve"
ADOPTION_REGISTER_PATH = "/api/adoption-register"
ADOPTION_MERGE_PATH = "/api/adoption-merge"
RELEASE_CARD_PATH = release_card.PATH
RELEASE_ANSWER_PATH = release_card.ANSWER_PATH
PLAN_DEFER_PATH = "/api/plan-defer"
REGISTER_CONFIRM_PATH = "/api/register-confirm"
TRUST_CHECK_PATH = "/api/trust-check"
REGISTER_CANCEL_PATH = "/api/register-cancel"
PROJECT_QUESTION_PATH = "/api/project-question"
PROJECT_QUESTION_THREAD = "console-project-question"
PROJECT_QUESTION_DELETE_PATH = "/api/project-question-delete"
MAX_PROJECT_QUESTION_DELETE_BYTES = 4096
SHARE_TAILNET_PATH = "/api/share-tailnet"
SHARE_COLLEAGUE_PATH = "/api/share-colleague"
SHARE_REMOVE_PATH = "/api/share-remove"
SHARE_OWNER_PATH = "/api/share-owner"
MAX_SHARE_BYTES = 4096
GUEST_ACCOUNT_PATH = "/api/guest-account"
GUEST_SIGNIN_CODE_PATH = "/api/guest-signin-code"
GUEST_SIGNIN_CANCEL_PATH = "/api/guest-signin-cancel"
GUEST_ACCOUNT_SIGNOUT_PATH = "/api/guest-account-signout"
GUEST_ACCOUNT_REMOVE_PATH = "/api/guest-account-remove"
HOST_ALERTS_WRITES = host_alerts_panel.ROUTES
PAGE_WRITES: frozenset[str] = frozenset({
    LOOKED_PATH, ANSWER_PATH, CHECK_PATH, ACCEPT_ALL_PATH, GOAL_PATH, WITHDRAW_PATH, APPROVE_PATH, REPLY_PATH,
    RETRY_PATH, MESSAGE_PATH, STOP_PATH, STOP_COPY_PATH, ROUND_ANSWER_PATH, CONTINUE_PATH, EXCLUSION_PATH,
    PIN_PATH, SIGNIN_PATH, SIGNIN_CODE_PATH, SIGNIN_CANCEL_PATH, SIGNIN_LINK_PATH, ACCOUNT_ADD_PATH,
    ACCOUNT_REMOVE_PATH, ACCOUNT_SIGNOUT_PATH, REGISTER_PATH, PLAN_ANSWER_PATH, PLAN_APPROVE_PATH,
    ADOPTION_REGISTER_PATH, ADOPTION_MERGE_PATH, PLAN_DEFER_PATH, REGISTER_CONFIRM_PATH,
    TRUST_CHECK_PATH,
    REGISTER_CANCEL_PATH, OWNER_NOTICE_PATH, OWNER_NOTICE_WITHDRAW_PATH, LIVE_FAULT_WITHDRAW_PATH,
    PROJECT_QUESTION_PATH, PROJECT_QUESTION_DELETE_PATH, ACTIVATE_PATH,
    LOOK_RETRY_PATH, SHARE_TAILNET_PATH, SHARE_COLLEAGUE_PATH, SHARE_REMOVE_PATH, SHARE_OWNER_PATH,
    GUEST_ACCOUNT_PATH, GUEST_SIGNIN_CODE_PATH, GUEST_SIGNIN_CANCEL_PATH,
    GUEST_ACCOUNT_SIGNOUT_PATH, GUEST_ACCOUNT_REMOVE_PATH, RELEASE_ANSWER_PATH,
    PROMPT_ANSWER_PATH}) | HOST_ALERTS_WRITES
MAX_SIGNIN_BYTES = 4096
MAX_ACCOUNT_BYTES = 4096
MAX_REMOVE_BYTES = 4096
MAX_REGISTER_BYTES = 4096
MAX_PLAN_ANSWER_BYTES = 4096
MAX_PLAN_APPROVE_BYTES = 4096
MAX_ADOPTION_REGISTER_BYTES = 4096
MAX_ADOPTION_MERGE_BYTES = 4096
MAX_PLAN_DEFER_BYTES = 4096
MAX_REGISTER_CONFIRM_BYTES = 4096
MAX_TRUST_CHECK_BYTES = 4096
MAX_REGISTER_CANCEL_BYTES = 4096
APPROVAL_THREAD = "console-adoption-approval"
SIGNIN_THREAD = "console-signin-deadline"
SIGNIN_TICK_SECONDS = 1.0
MAX_ANSWER_BYTES = 4096
MAX_GOAL_BYTES = 16384 + sprints.MAX_PICTURES * (-(-pictures.MAX_BYTES // 3) * 4)  # the text, plus eight base64 pictures
MAX_PROJECT_QUESTION_BYTES = 16384
MAX_WITHDRAW_BYTES = 4096
MAX_BRIEF_BYTES = 32768
MAX_REPORT_BYTES = 65536
MAX_CLOSE_BYTES = 65536
MAX_STOP_BYTES = 4096
MAX_STOP_COPY_BYTES = 4096
RECAP_PATH = "/api/recap"
PICTURE_PATH = "/api/picture"
PICTURE_PREFIX = PICTURE_PATH + "/"
SPRINT_HEADER = "X-Console-Sprint"
SECRET_HEADER = "X-Console-Secret"
MAX_PICTURE_BYTES = pictures.MAX_BYTES
MANAGER_WRITES: frozenset[str] = frozenset({BRIEF_PATH, REPORT_PATH, CLOSE_PATH, INBOX_PATH,
                                            INBOX_CONFIRM_PATH, MESSAGE_REPLY_PATH, RECAP_PATH, ASK_PATH, WITHDRAW_QUESTION_PATH,
                                            NOTICE_PATH, NOTICES_PATH, WITHDRAW_NOTICE_PATH,
                                            LIVE_FAULT_PATH, PROBLEM_PATH, PROBLEMS_PATH, PERMIT_PATH, PROMPT_PATH, PICTURE_PATH})
MAX_RECAP_BYTES = 4096
MAX_ASK_BYTES = card_parts.MAX_ASK_BYTES
MAX_WITHDRAW_QUESTION_BYTES = 4096
MAX_NOTICE_BYTES = 16384
MAX_LIVE_FAULT_BYTES = 16384
MAX_PROBLEM_BYTES = 16384
MAX_PROBLEMS_BYTES = 4096
MAX_LIVE_FAULT_WITHDRAW_BYTES = 4096
MAX_NOTICES_BYTES = 4096
MAX_PERMIT_BYTES = 16384
# The body is JSON with its default escaping, which writes one character as up to twelve bytes (an
# astral one is two `\uXXXX` escapes), so a command of `MAX_COMMAND_CHARS` characters needs that many.
MAX_PROMPT_BYTES = 12 * prompt_card.MAX_COMMAND_CHARS + 65536
MAX_PROMPT_ANSWER_BYTES = 1024
MAX_WITHDRAW_NOTICE_BYTES = 4096
MAX_OWNER_NOTICE_BYTES = 4096
MAX_OWNER_NOTICE_WITHDRAW_BYTES = 4096
MAX_ACTIVATE_BYTES = 4096
MAX_ROUND_ANSWER_BYTES = 16384
MAX_LOOK_RETRY_BYTES = 4096
MAX_MESSAGE_BYTES = 16384
MAX_INBOX_BYTES = 4096
MAX_INBOX_CONFIRM_BYTES = 65536
MAX_MESSAGE_REPLY_BYTES = 16384
MAX_APPROVE_BYTES = 4096
MAX_REPLY_BYTES = 16384
MAX_RETRY_BYTES = 4096
MAX_CONTINUE_BYTES = 4096
MAX_EXCLUSION_BYTES = 4096
MAX_PIN_BYTES = 4096
_FOLDED = object()
MAX_HOOK_BYTES = 8 * 1024 * 1024
READINGS_PATH = "/api/readings"
MAX_READING_BYTES = 64 * 1024
MAX_RELEASE_CARD_BYTES = 1024
MAX_RELEASE_ANSWER_BYTES = 1024
POST_LIMITS = {HOOK_PATH: MAX_HOOK_BYTES, READINGS_PATH: MAX_READING_BYTES,
               RELEASE_CARD_PATH: MAX_RELEASE_CARD_BYTES,
               RELEASE_ANSWER_PATH: MAX_RELEASE_ANSWER_BYTES}
PAGE_PATH = "/"
WORK_PAGE_PATH = "/work"
PROJECTS_PATH = "/projects"
PROJECT_PREFIX = "/project/"
STATE_PATH = "/api/state"
STREAM_PATH = "/api/stream"
WHOAMI_PATH = "/api/whoami"
OWNER_READS: frozenset[str] = frozenset({WORK_PAGE_PATH, SPEND_PAGE_PATH, STATUS_PATH, PROFILE_PATH, EXCLUDED_PATH})
GUEST_HOMES: frozenset[str] = frozenset({PROJECTS_PATH, PROJECT_PREFIX})  # Home's file at the project addresses: the owner's reads, and a guest's own (issue 2894, ADR-console-152)
GUEST_READS: frozenset[str] = frozenset({PAGE_PATH, STATE_PATH, STREAM_PATH, WHOAMI_PATH})
GUEST_WRITES: frozenset[str] = frozenset({GOAL_PATH, APPROVE_PATH, REPLY_PATH, ROUND_ANSWER_PATH,
                                          MESSAGE_PATH, LOOK_RETRY_PATH, ANSWER_PATH, CHECK_PATH,
                                          ACCEPT_ALL_PATH, PROMPT_ANSWER_PATH, RETRY_PATH, CONTINUE_PATH,
                                          PROJECT_QUESTION_PATH})
GUEST_ACCOUNT_WRITES: frozenset[str] = frozenset({GUEST_ACCOUNT_PATH, GUEST_SIGNIN_CODE_PATH,
                                                  GUEST_SIGNIN_CANCEL_PATH,
                                                  GUEST_ACCOUNT_SIGNOUT_PATH,
                                                  GUEST_ACCOUNT_REMOVE_PATH})
OWNER_AWAY_WRITES: frozenset[str] = PAGE_WRITES - GUEST_ACCOUNT_WRITES  # what an owner writes through the guest socket (issues 2903, 2908): every page write of the owner's own port, the access list, sign-in and Activate included
OWNER_AWAY_PAGES: frozenset[str] = frozenset({WORK_PAGE_PATH, SPEND_PAGE_PATH})  # the owner's other pages, served through the guest socket to an owner (issue 2908)
MAC_ONLY_WRITES: frozenset[str] = frozenset({
    SHARE_TAILNET_PATH, SHARE_COLLEAGUE_PATH, SHARE_REMOVE_PATH, SHARE_OWNER_PATH,
    SIGNIN_PATH, SIGNIN_CODE_PATH, SIGNIN_CANCEL_PATH, SIGNIN_LINK_PATH,
    ACCOUNT_ADD_PATH, ACCOUNT_REMOVE_PATH, ACCOUNT_SIGNOUT_PATH}) | GUEST_ACCOUNT_WRITES  # what stays on the console's own Mac (issue 2903): the access list, the owner login and account sign-in/out, refused through the guest socket for every login, the owner's own included
OWNER_ONLY: frozenset[str] = ((PAGE_WRITES - GUEST_WRITES - GUEST_ACCOUNT_WRITES) | MANAGER_WRITES
                              | frozenset(POST_LIMITS) | OWNER_READS)
MANAGER_ROUTES: frozenset[str] = frozenset({
    REPORT_PATH, CLOSE_PATH, INBOX_PATH, INBOX_CONFIRM_PATH, MESSAGE_REPLY_PATH, ASK_PATH,
    WITHDRAW_QUESTION_PATH, NOTICE_PATH, NOTICES_PATH, WITHDRAW_NOTICE_PATH, LIVE_FAULT_PATH, PROBLEM_PATH,
    PROBLEMS_PATH, PICTURE_PATH, RECAP_PATH})  # the routes that keep their connection open (`_keepable`)
ROUTES: frozenset[str] = (OWNER_ONLY | GUEST_HOMES | GUEST_WRITES | GUEST_ACCOUNT_WRITES | GUEST_READS
                          | {PICTURE_PREFIX})
SESSION_POLL_SECONDS = 5.0
MANAGER_IDLE_SECONDS = 5.0  # how long a manager connection kept open after a 200 waits for its next call
SESSION_THREAD = "console-session-poll"
PRESENCE_THREAD = "console-presence-poll"
PRESENCE_BOUND_SECONDS = 10.0  # the longest a presence pass waits for its listings (#2445)
COPY_STOP_RETRY_SECONDS = 2.0  # the wait before a copy a wake started is stopped once more (#2528)
PRESENCE_CACHE_MS = 30_000  # a listing of a profile and root is read again no sooner than this (#2445)
TRACKER_SECONDS = 120.0
TRACKER_THREAD = "console-tracker-poll"
ACTIVATION_SECONDS = 60.0
ACTIVATION_THREAD = "console-activation-poll"
ACTIVATE_THREAD = "console-activate"
ADOPTION_SECONDS = 120.0
ADOPTION_THREAD = "console-adoption-poll"
MOVEMENT_SECONDS = 120.0
MOVEMENT_THREAD = "console-movement-poll"
SUITE_TIME_SECONDS = 900.0
SUITE_TIME_THREAD = "console-suite-time-poll"
RETENTION_SECONDS = 86400.0
RETENTION_THREAD = "console-retention"
DIGEST_SECONDS = 60.0
DIGEST_THREAD = "console-digest"
SPEND_SECONDS = 60.0
SPEND_CLOSE_SECONDS = 2.0  # how long `close()` waits for the spend thread before it goes on (#2606)
SPEND_THREAD = "console-spend"
SERVE_SECONDS = 60.0
SERVE_THREAD = "console-serve-poll"
CONFIRM_THREAD = "console-guest-confirm"
MANAGER_THREAD = "console-manager-launch"
PROBE_TICK_SECONDS = 15.0
PROBE_LOOP_THREAD = "console-probe-poll"
PROBE_THREAD = "console-probe"
REBUILD_THREAD = "console-rebuild"
# A pass due sooner than this after the last one ended waits out the rest (ADR-console-125, ADR-console-126). At the measured pass cost
# of 1.2 to 1.72 s a change shows within 1.72 + 1.5 + 1.72 = 4.9 s, inside the 5 s bound, and under continuous change the console
# is idle about 47 percent of each cycle (1.5 of 3.22 s).
REBUILD_INTERVAL_SECONDS = 1.5
# The longest a view goes without a full pass (a forced `due` mark, no compare) after the last pass that planned: a backstop for an input the
# signature compare misses, drawn within this plus one poll round, at most 60 passes an hour (ADR-console-131).
FULL_PASS_FLOOR_SECONDS = 60
# A state read waits at most this long for the pass it asked for, then answers from the published view (ADR-console-126): the
# callers of `/api/state` time out at 5 s, and the rest of a running pass, the interval and one more pass can pass 4.9 s.
STATE_WAIT_SECONDS = 3.0
VIEW_NOT_DRAWN = "the page is not drawn yet from the latest changes; try again"
# Every other wait for the drawn page (a stream's first frame, the registration cancel) is bounded too, at several passes (ADR-console-126).
VIEW_WAIT_SECONDS = 10.0
TRUST_START_THREAD = "console-trust-start"


def default_store() -> Path:
    return agent_platform.state_root() / "console" / "events.sqlite3"


def default_registry() -> Path:
    return agent_platform.registry_path()


def default_session_dirs() -> list[Path]:
    """Every directory a Claude Code session registers in: the default config and each profile."""
    home = Path.home()
    accounts = os.environ.get("CLAUDE_ACCOUNTS_DIR") or str(home / ".claude-accounts")
    return [home / ".claude" / "sessions",
            *sorted(Path(accounts).glob("profiles/*/sessions"))]


def default_profile_dirs() -> list[Path]:
    """Every account's config directory: each directory of `profiles/`.

    The unprofiled `~/.claude` is not an account (#1016). A missing `profiles/` is no accounts; one
    that cannot be listed raises `OSError`, which is not the same thing (`glob` would hide it), so a
    caller decides what an unlistable folder means for it: the service names it on stderr and keeps
    its last reading, `register_check` names what it could not clean, and `cleanup_check` is not yet.
    """
    home = Path.home()
    accounts = os.environ.get("CLAUDE_ACCOUNTS_DIR") or str(home / ".claude-accounts")
    try:
        with os.scandir(Path(accounts) / "profiles") as entries:
            return sorted(Path(e.path) for e in entries if e.is_dir())
    except (FileNotFoundError, NotADirectoryError):
        return []


def default_choice_file() -> Path:
    """The file the console keeps its profile choice in: `chosen-profile` in the accounts directory."""
    accounts = os.environ.get("CLAUDE_ACCOUNTS_DIR") or str(Path.home() / ".claude-accounts")
    return Path(accounts) / manager.CHOICE_FILE


class ConsoleHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        """Silenced: the service writes no access log."""

    def _send(self, status: int, content_type: str, body: bytes, *headers: tuple[str, str],
              cache: str = "no-store"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in headers:
            self.send_header(name, value)
        if status == 200 and not self.close_connection_sent(headers) and self._keepable():
            self.send_header("Keep-Alive", f"timeout={MANAGER_IDLE_SECONDS:g}")
            self._kept = True
        self.end_headers()
        self.wfile.write(body)

    @staticmethod
    def close_connection_sent(headers) -> bool:
        return any(name.lower() == "connection" for name, _ in headers)

    _peer_admitted = False

    def _owner_peer(self) -> bool:
        """Whether this connection's peer is the owner's own process; a refusal is already sent."""
        if self._peer_admitted:
            return True
        console = self.server.console
        asked = console.request_clock()
        with console.cpu_meter.part("outside", "peer"):  # nested in the door's part, which leaves it out of its own (#2723)
            found = peer.refusal(self._peer_attempt(console), console.owner_uid)
            second = found is not None and found[0] in ("unreadable", "not_found")
            if second:
                found = peer.refusal(self._peer_attempt(console), console.owner_uid)
        request_timing.add_peer(console.request_clock() - asked)
        if found is not None or second:
            with console._pass_counts_lock:
                console._peer_counts["rescued" if found is None else found[0]] += 1
        if found is None:
            self._peer_admitted = True
            return True
        print(f"console: peer_refused {found[0]}", file=sys.stderr)
        self._refuse(403, found[1])
        return False

    def _peer_attempt(self, console):
        """One try: take a free slot without blocking, call the reader, read an exception as None."""
        reader = console.peer_reader
        if reader is None or not console.peer_slots.acquire(blocking=False):
            return None
        try:
            return reader(self.client_address[:2], self.server.server_address[:2])
        except Exception:
            return None
        finally:
            console.peer_slots.release()

    def handle_expect_100(self) -> bool:
        return self._owner_peer() and super().handle_expect_100()

    def _loopback(self) -> bool:
        if not self._owner_peer():
            return False
        port = self.server.server_address[1]
        if self.headers.get("Host") not in (f"{HOST}:{port}", f"localhost:{port}"):
            self.close_connection = True
            self._send(403, "text/plain", b"loopback only\n", ("Connection", "close"))
            return False
        text = guest.owner_port_refusal(self.headers.keys())
        if text is not None:
            self._refuse(403, text)
            return False
        return True

    def _refuse(self, status: int, text: str):
        self.close_connection = True
        self._send(status, "text/plain", text.encode() + b"\n", ("Connection", "close"))

    def _checked_length(self, limit: int, media: str = "application/json",
                        wrong_media: str = "json only") -> int | None:
        """The body length of a write that passed the shared checks, else None (already refused)."""
        if self.headers.get("Origin") is not None:
            self._refuse(403, "origin refused")
            return None
        sent = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if sent != media:
            self._refuse(415, wrong_media)
            return None
        length = self.headers.get("Content-Length", "")
        if not (length.isascii() and length.isdigit()):
            self._refuse(411, "length required")
            return None
        if int(length) > limit:
            self._refuse(413, "too large")
            return None
        return int(length)

    keeps_manager_connection = True  # the guest handler answers and closes
    _kept = False

    def _keepable(self) -> bool:
        """Whether this request is a manager call whose 200 answer leaves the connection open (#2473)."""
        route = self.path.split("?", 1)[0]
        return self.keeps_manager_connection and (
            (self.command == "POST" and route in MANAGER_ROUTES)
            or (self.command == "GET" and route == STATUS_PATH))

    def _keep(self) -> None:
        """After a 200 answer that said `Keep-Alive`, leave the connection open for the same command's next call.

        The caller check (`_owner_peer`) is made once per connection, so a second call on it skips the
        lookup (#2473, ADR-console-121). The connection idles out after `MANAGER_IDLE_SECONDS`, so a client
        that walks away leaves no handler thread blocked; a refusal closed the connection and keeps it so."""
        if self._kept:
            self.close_connection = False
            self.connection.settimeout(MANAGER_IDLE_SECONDS)

    def do_POST(self):
        """Answer one POST as the `door_post` part of `cpu_meter` (#2723)."""
        with self.server.console.cpu_meter.part("outside", "door_post"):
            self._answer_post()

    def _answer_post(self):
        request_timing.begin(self.server.console.request_clock)
        self._kept = False
        try:
            self._post()
            self._keep()
        finally:
            timing = request_timing.end()
            console = self.server.console
            if timing is not None:
                console.note_write_answered(timing[0].mark, console.request_clock())
            route = self.path.split("?", 1)[0]
            if (timing is not None and route in MANAGER_WRITES
                    and timing[1] > request_timing.SLOW_REQUEST_SECONDS):
                print(request_timing.slow_request_line(route, timing[0]), file=sys.stderr)

    def _post(self):
        if not self._loopback():
            return
        route = self.path.split("?", 1)[0]
        if route == BRIEF_PATH:
            return self._brief_request()
        if route == REPORT_PATH:
            return self._report_request()
        if route == CLOSE_PATH:
            return self._close_request()
        if route == INBOX_PATH:
            return self._inbox_request()
        if route == INBOX_CONFIRM_PATH:
            return self._inbox_confirm_request()
        if route == MESSAGE_REPLY_PATH:
            return self._message_reply_request()
        if route == ASK_PATH:
            return self._ask_request()
        if route == WITHDRAW_QUESTION_PATH:
            return self._withdraw_question_request()
        if route == NOTICE_PATH:
            return self._notice_request()
        if route == NOTICES_PATH:
            return self._notices_request()
        if route == LIVE_FAULT_PATH:
            return self._live_fault_request()
        if route == PROBLEM_PATH:
            return self._problem_request()
        if route == PROBLEMS_PATH:
            return self._problems_request()
        if route == PERMIT_PATH:
            return self._permit_request()
        if route == PROMPT_PATH:
            return self._prompt_request()
        if route == WITHDRAW_NOTICE_PATH:
            return self._withdraw_notice_request()
        if route == PICTURE_PATH:
            return self._picture_request()
        if route == RECAP_PATH:
            return self._recap_request()
        if route == RELEASE_CARD_PATH:
            return self._release_card_request()
        if route in PAGE_WRITES:
            return self._page_write(route)
        if route not in POST_LIMITS:
            return self._refuse_method()
        length = self._checked_length(POST_LIMITS[route])
        if length is None:
            return
        console = self.server.console
        self.close_connection = True
        try:
            body = self.rfile.read(length)
            received = console.received_ms()
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.flush()
        except OSError:
            return
        name = "hook" if route == HOOK_PATH else "reading"
        try:
            if route == HOOK_PATH:
                console.ingest_hook(body, received)
            else:
                console.ingest_reading(body)
        except ValueError as error:
            print(f"console: {name}_unreadable {error}", file=sys.stderr)
        except Exception as error:
            print(f"console: {name}_failed {type(error).__name__}: {error}", file=sys.stderr)

    def _json_body(self, limit: int) -> bytes | None:
        """Read the body of a JSON page write; None when it was refused (already answered)."""
        if self.headers.get("Transfer-Encoding") is not None:
            self._refuse(411, "length required")
            return None
        media = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if media != "application/json":
            self._refuse(415, "json only")
            return None
        length = self.headers.get("Content-Length", "")
        if not (length.isascii() and length.isdigit()):
            self._refuse(411, "length required")
            return None
        if int(length) > limit:
            self._refuse(413, "too large")
            return None
        return self.rfile.read(int(length))

    def _answer_request(self, console: "ConsoleService", route: str = ANSWER_PATH,
                        by: "guest.GuestActor | None" = None) -> bool:
        """Read and carry out an answer; False when it was refused (already answered to the page)."""
        body = self._json_body(MAX_ANSWER_BYTES)
        if body is None:
            return False
        try:
            if route == CHECK_PATH:
                project_id, key, *rest = answer.parse_check_request(body)
            else:
                project_id, key, choices = answer.parse_request(body)
        except ValueError:
            self._refuse(400, "bad answer")
            return False
        try:
            if route == CHECK_PATH:
                console.answer_check(project_id, key, *rest, by=by)
            else:
                console.answer(project_id, key, choices, by=by)
        except (answer.Refused, verify_answer.Refused, sprints.Refused) as error:
            print(f"console: answer_refused {project_id} {key} {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except ForgeError as error:
            detail = " ".join(error.detail.split())
            print(f"console: answer_tick_failed {project_id} {key} {error.code}: {detail}",
                  file=sys.stderr)
            self._refuse(502, answer.tracker_words(error))
            return False
        except Exception as error:
            print(f"console: answer_failed {type(error).__name__}: {error}", file=sys.stderr)
            self._refuse(500, answer.UNEXPECTED_FAILURE)
            return False
        return True

    def _accept_all_request(self, console: "ConsoleService",
                            by: "guest.GuestActor | None" = None) -> bool:
        """Read and carry out Accept all (#2276); False when it was refused (already answered to the page)."""
        body = self._json_body(MAX_ANSWER_BYTES)
        if body is None:
            return False
        try:
            project_id, card, shown = answer.parse_accept_all_request(body)
        except ValueError:
            self._refuse(400, "bad answer")
            return False
        try:
            console.accept_all(project_id, card, shown, by=by)
        except (answer.Refused, verify_answer.Refused, sprints.Refused) as error:
            print(f"console: accept_all_refused {project_id} {card} {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except ForgeError as error:
            detail = " ".join(error.detail.split())
            print(f"console: accept_all_failed {project_id} {card} {error.code}: {detail}", file=sys.stderr)
            self._refuse(502, answer.tracker_words(error))
            return False
        except Exception as error:
            print(f"console: accept_all_failed {type(error).__name__}: {error}", file=sys.stderr)
            self._refuse(500, answer.UNEXPECTED_FAILURE)
            return False
        return True

    def _goal_request(self, console: "ConsoleService", route: str,
                      by: "guest.GuestActor | None" = None) -> bool:
        """Read and carry out a goal or a withdrawal; False when it was refused."""
        name = "goal" if route == GOAL_PATH else "withdraw"
        body = self._json_body(MAX_GOAL_BYTES if route == GOAL_PATH else MAX_WITHDRAW_BYTES)
        if body is None:
            return False
        try:
            if route == GOAL_PATH:
                project_id, goal, goal_pictures = sprints.parse_goal(body)
            else:
                project_id, sprint_id = sprints.parse_withdraw(body)
        except ValueError:
            self._refuse(400, f"bad {name}")
            return False
        try:
            if route == GOAL_PATH:
                console.state_goal(project_id, goal, goal_pictures, by=by)
            else:
                console.withdraw_goal(project_id, sprint_id)
        except sprints.Refused as error:
            print(f"console: {name}_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: {name}_failed {type(error).__name__}: {error}", file=sys.stderr)
            self._refuse(500, f"{name} failed")
            return False
        return True

    def _project_question_request(self, console: "ConsoleService",
                                  by: "guest.GuestActor | None" = None) -> bool:
        """Read and carry out a project question, a guest's when `by` is given; False when it was refused."""
        body = self._json_body(MAX_PROJECT_QUESTION_BYTES)
        if body is None:
            return False
        try:
            project_id, question, thread_id, request_key, deep = project_question.parse_ask(body)
        except ValueError:
            self._refuse(400, "bad question")
            return False
        try:
            console.ask_project_question(project_id, question, thread_id, request_key, deep=deep, by=by)
        except project_question.Refused as error:
            print(f"console: project_question_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: project_question_failed {type(error).__name__}: {error}", file=sys.stderr)
            self._refuse(500, "question failed")
            return False
        return True

    def _project_question_delete_request(self, console: "ConsoleService") -> bool:
        """Read and carry out a question thread's deletion; False when it was refused."""
        body = self._json_body(MAX_PROJECT_QUESTION_DELETE_BYTES)
        if body is None:
            return False
        try:
            project_id, thread_id = project_question.parse_delete_request(body)
        except ValueError:
            self._refuse(400, "bad delete")
            return False
        try:
            console.delete_question_thread(project_id, thread_id)
        except project_question.Refused as error:
            print(f"console: project_question_delete_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: project_question_delete_failed {type(error).__name__}: {error}",
                  file=sys.stderr)
            self._refuse(500, "delete failed")
            return False
        return True

    def _signin_request(self, console: "ConsoleService", route: str) -> bool:
        """Carry out a sign-in write; True when the shared empty 204 is still to be sent."""
        name = {SIGNIN_PATH: "sign-in", SIGNIN_CODE_PATH: "code", SIGNIN_CANCEL_PATH: "cancel",
                SIGNIN_LINK_PATH: "link"}[route]
        body = self._json_body(MAX_SIGNIN_BYTES)
        if body is None:
            return False
        try:
            if route == SIGNIN_CODE_PATH:
                profile, code = signin_run.parse_code_request(body)
            else:
                profile = signin_run.parse_profile_request(body)
        except ValueError:
            self._refuse(400, f"bad {name}")
            return False
        answer = None
        try:
            if route in (SIGNIN_PATH, SIGNIN_LINK_PATH):
                attempt, link = (console.start_signin(profile) if route == SIGNIN_PATH
                                 else console.signin_link(profile))
                answer = json.dumps({"attempt": attempt, **signin_run.answer_members(link)},
                                    sort_keys=True, separators=(",", ":")).encode()
            elif route == SIGNIN_CODE_PATH:
                console.send_signin_code(profile, code)
            else:
                console.cancel_signin(profile)
        except sprints.Refused as error:
            print(f"console: signin_refused {profile} {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except signin_run.StartFailed as error:
            print(f"console: signin_start_failed {profile} {error.kind}", file=sys.stderr)
            self._refuse(502, f"the sign-in could not start: {error.kind}")
            return False
        except OSError as error:
            if route != SIGNIN_CODE_PATH:
                print(f"console: signin_failed {type(error).__name__}", file=sys.stderr)
                self._refuse(500, "sign-in failed")
                return False
            print(f"console: signin_code_failed {profile} {type(error).__name__}", file=sys.stderr)
            self._refuse(502, "the code could not be passed on")
            return False
        except Exception as error:
            print(f"console: signin_failed {type(error).__name__}", file=sys.stderr)
            self._refuse(500, "sign-in failed")
            return False
        if answer is None:
            return True
        try:
            self._send(200, "application/json", answer, ("Connection", "close"))
            self.wfile.flush()
        except OSError:
            pass
        return False

    def _account_request(self, console: "ConsoleService") -> bool:
        """Carry out the add-account write; it answers itself, so this is always False."""
        body = self._json_body(MAX_ACCOUNT_BYTES)
        if body is None:
            return False
        try:
            name = account_add.parse_add_request(body)
        except ValueError:
            self._refuse(400, "bad account")
            return False
        try:
            attempt, link = console.add_account(name)
        except sprints.Refused as error:
            print(f"console: account_add_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except account_add.AddFailed as error:
            print(f"console: account_add_failed {name} {error.kind}", file=sys.stderr)
            self._refuse(502, f"the account could not be created: {error.kind}")
            return False
        except signin_run.StartFailed as error:
            print(f"console: signin_start_failed {name} {error.kind}", file=sys.stderr)
            self._refuse(502, f"the account was added; its sign-in could not start: {error.kind}")
            return False
        except Exception as error:
            print(f"console: account_add_failed {type(error).__name__}", file=sys.stderr)
            self._refuse(500, "adding the account failed")
            return False
        answer = json.dumps({"attempt": attempt, **signin_run.answer_members(link),
                             "profile": name}, sort_keys=True, separators=(",", ":")).encode()
        try:
            self._send(200, "application/json", answer, ("Connection", "close"))
            self.wfile.flush()
        except OSError:
            pass
        return False

    def _removal_request(self, console: "ConsoleService") -> bool:
        """Carry out the remove-account write; it answers itself, so this is always False."""
        body = self._json_body(MAX_REMOVE_BYTES)
        if body is None:
            return False
        try:
            profile, typed = account_remove.parse_remove_request(body)
        except ValueError:
            self._refuse(400, "bad removal")
            return False
        named = console.profile_named(profile)
        shown = f" {profile}" if named else ""
        try:
            console.remove_account(profile, typed)
        except sprints.Refused as error:
            print(f"console: account_remove_refused{' ' + str(error) if named else ''}",
                  file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except account_remove.SignOutFailed as error:
            print(f"console: account_remove_signout_failed{shown} {error.kind}",
                  file=sys.stderr)
            self._refuse(502, f"the account was not removed: its sign-out failed: {error.kind}")
            return False
        except account_remove.RemoveFailed as error:
            print(f"console: account_remove_failed{shown} {error.kind}", file=sys.stderr)
            self._refuse(502, f"the account was signed out but not removed: {error.kind}")
            return False
        except account_remove.MoveFailed as error:
            print(f"console: account_remove_move_failed {error.kind}", file=sys.stderr)
            self._refuse(502, account_remove.NOT_MOVED)
            return False
        except Exception as error:
            print(f"console: account_remove_failed {type(error).__name__}", file=sys.stderr)
            self._refuse(500, "removing the account failed")
            return False
        try:
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.flush()
        except OSError:
            pass
        return False

    def _signout_request(self, console: "ConsoleService") -> bool:
        """Carry out the owner's sign-out write; it answers itself, so this is always False."""
        body = self._json_body(MAX_REMOVE_BYTES)
        if body is None:
            return False
        try:
            profile, sprint_id = account_remove.parse_card_signout(body)
        except ValueError:
            self._refuse(400, "bad sign-out")
            return False
        try:
            console.sign_out_account(profile, sprint_id)
        except sprints.Refused as error:
            print("console: account_signout_refused", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except account_remove.SignOutFailed as error:
            print(f"console: account_signout_failed {error.kind}", file=sys.stderr)
            self._refuse(502, f"the account was not signed out: {error.kind}")
            return False
        except account_remove.MoveFailed as error:
            print(f"console: account_signout_failed {error.kind}", file=sys.stderr)
            self._refuse(502, account_remove.NOT_MOVED)
            return False
        except Exception as error:
            print(f"console: account_signout_failed {type(error).__name__}", file=sys.stderr)
            self._refuse(500, "signing the account out failed")
            return False
        try:
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.flush()
        except OSError:
            pass
        return False

    def _register_request(self, console: "ConsoleService") -> bool:
        """Carry out the register-project write; True when the shared 204 is to be sent."""
        body = self._json_body(MAX_REGISTER_BYTES)
        if body is None:
            return False
        try:
            path, unless_open = register.parse_register_request(body)
        except ValueError:
            self._refuse(400, "bad registration")
            return False
        try:
            console.register_project(path, unless_open=unless_open)
        except sprints.Refused as error:
            print(f"console: registration_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: registration_failed {type(error).__name__}", file=sys.stderr)
            self._refuse(500, "registering failed")
            return False
        return True

    def _plan_answer_request(self, console: "ConsoleService") -> bool:
        """Carry out the plan-answer write; True when the shared 204 is to be sent."""
        body = self._json_body(MAX_PLAN_ANSWER_BYTES)
        if body is None:
            return False
        try:
            plan_id, question, subject, value = plan_questions.parse_answer_request(body)
        except ValueError:
            self._refuse(400, "bad plan answer")
            return False
        try:
            console.answer_plan(plan_id, question, subject, value)
        except sprints.Refused as error:
            print(f"console: plan_answer_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: plan_answer_failed {type(error).__name__}", file=sys.stderr)
            self._refuse(500, "answering failed")
            return False
        return True

    def _plan_approve_request(self, console: "ConsoleService") -> bool:
        """Carry out the plan-approve write; True when the shared 204 is to be sent."""
        body = self._json_body(MAX_PLAN_APPROVE_BYTES)
        if body is None:
            return False
        try:
            plan_id = approve.parse_approve_request(body)
        except ValueError:
            self._refuse(400, "bad plan approval")
            return False
        try:
            console.approve_plan(plan_id)
        except sprints.Refused as error:
            print(f"console: plan_approve_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: plan_approve_failed {type(error).__name__}", file=sys.stderr)
            self._refuse(500, "approving failed")
            return False
        return True

    def _adoption_register_request(self, console: "ConsoleService") -> bool:
        """Carry out the registration retry write; True when the shared 204 is to be sent."""
        body = self._json_body(MAX_ADOPTION_REGISTER_BYTES)
        if body is None:
            return False
        try:
            plan_id = approve.parse_approve_request(body)
        except ValueError:
            self._refuse(400, "bad registration retry")
            return False
        try:
            console.retry_registration(plan_id)
        except sprints.Refused as error:
            print(f"console: adoption_register_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: adoption_register_failed {type(error).__name__}", file=sys.stderr)
            self._refuse(500, "registering failed")
            return False
        return True

    def _adoption_merge_request(self, console: "ConsoleService") -> bool:
        """Carry out the owner's merge of an adoption's pull request; True when the 204 is to be sent."""
        body = self._json_body(MAX_ADOPTION_MERGE_BYTES)
        if body is None:
            return False
        try:
            plan_id, number, commit = approve.parse_merge_request(body)
        except ValueError:
            self._refuse(400, "bad adoption merge")
            return False
        try:
            console.merge_adoption(plan_id, number, commit)
        except sprints.Refused as error:
            print(f"console: adoption_merge_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: adoption_merge_failed {type(error).__name__}", file=sys.stderr)
            self._refuse(500, "merging failed")
            return False
        return True

    def _release_card_request(self):
        """The lead's post of a release card: no `Origin`, JSON, a bounded length, a valid pair."""
        if self.headers.get("Origin") is not None:
            return self._refuse(403, "origin refused")
        body = self._json_body(MAX_RELEASE_CARD_BYTES)
        if body is None:
            return
        try:
            commit, version, named = release_card.parse_post(body)
        except ValueError:
            return self._refuse(400, "bad release card")
        self.close_connection = True
        sprint_id, secret = named or (None, None)
        try:
            card, state = self.server.console.post_release_card(commit, version, sprint_id, secret)
        except sprints.SecretRefused:
            print(f"console: release_card_refused {sprint_id} {sprints.SECRET_REFUSED}",
                  file=sys.stderr)
            return self._refuse(403, sprints.SECRET_REFUSED)
        except sprints.Refused as error:
            print(f"console: release_card_refused {sprint_id} {error}", file=sys.stderr)
            return self._refuse(409, str(error))
        except Exception as error:
            print(f"console: release_card_failed {type(error).__name__}: {error}", file=sys.stderr)
            return self._refuse(500, "release card failed")
        self._send(200, "application/json",
                   json.dumps({"card": card, "state": state}, sort_keys=True,
                              separators=(",", ":")).encode(), ("Connection", "close"))

    def _release_answer_request(self, console: "ConsoleService") -> bool:
        """The owner's answer to a release card; True when the shared 204 is to be sent."""
        body = self._json_body(MAX_RELEASE_ANSWER_BYTES)
        if body is None:
            return False
        try:
            card, answer_word = release_card.parse_answer(body)
        except ValueError:
            self._refuse(400, "bad release answer")
            return False
        try:
            console.answer_release_card(card, answer_word)
        except release_card.Refused as error:
            print(f"console: release_answer_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: release_answer_failed {type(error).__name__}: {error}",
                  file=sys.stderr)
            self._refuse(500, "release answer failed")
            return False
        return True

    def _prompt_answer_request(self, console: "ConsoleService",
                               by: "guest.GuestActor | None" = None) -> bool:
        """An answer to a manager's held prompt; True when the shared 204 is to be sent."""
        body = self._json_body(MAX_PROMPT_ANSWER_BYTES)
        if body is None:
            return False
        try:
            prompt, answer_word = prompt_card.parse_answer(body)
        except ValueError:
            self._refuse(400, "bad permission answer")
            return False
        try:
            console.answer_prompt(prompt, answer_word, by=by)
        except (prompt_card.Refused, sprints.Refused) as error:
            print(f"console: permission_answer_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: permission_answer_failed {type(error).__name__}: {error}",
                  file=sys.stderr)
            self._refuse(500, "permission answer failed")
            return False
        return True

    def _plan_defer_request(self, console: "ConsoleService") -> bool:
        """Carry out the Not now write; True when the shared 204 is to be sent."""
        body = self._json_body(MAX_PLAN_DEFER_BYTES)
        if body is None:
            return False
        try:
            plan_id = approve.parse_approve_request(body)
        except ValueError:
            self._refuse(400, "bad plan deferral")
            return False
        try:
            console.defer_plan(plan_id)
        except sprints.Refused as error:
            print(f"console: plan_defer_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: plan_defer_failed {type(error).__name__}: {error}", file=sys.stderr)
            traceback.print_exception(error, file=sys.stderr)
            self._refuse(500, "deferring failed")
            return False
        return True

    def _register_confirm_request(self, console: "ConsoleService") -> bool:
        """Carry out the Register card's answer; True when the shared 204 is to be sent."""
        body = self._json_body(MAX_REGISTER_CONFIRM_BYTES)
        if body is None:
            return False
        try:
            root, choice = register.parse_confirm_request(body)
        except ValueError:
            self._refuse(400, "bad registration approval")
            return False
        try:
            console.confirm_registration(root, choice)
        except sprints.Refused as error:
            print(f"console: register_confirm_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: register_confirm_failed {type(error).__name__}", file=sys.stderr)
            self._refuse(500, "registering failed")
            return False
        return True

    def _register_cancel_request(self, console: "ConsoleService") -> bool:
        """Carry out Cancel registration; True when the shared 204 is to be sent."""
        body = self._json_body(MAX_REGISTER_CANCEL_BYTES)
        if body is None:
            return False
        try:
            root, restore = register.parse_cancel_request(body)
        except ValueError:
            self._refuse(400, "bad registration cancel")
            return False
        try:
            console.cancel_registration(root, restore=restore)
        except sprints.Refused as error:
            print(f"console: register_cancel_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: register_cancel_failed {type(error).__name__}", file=sys.stderr)
            self._refuse(500, "cancelling failed")
            return False
        return True

    def _trust_check_request(self, console: "ConsoleService") -> bool:
        """Carry out the Check again answer; True when the shared 204 is to be sent."""
        body = self._json_body(MAX_TRUST_CHECK_BYTES)
        if body is None:
            return False
        try:
            root, profile = folder_trust.parse_check_request(body)
        except ValueError:
            self._refuse(400, "bad trust check")
            return False
        try:
            console.check_trust(root, profile)
        except sprints.Refused as error:
            print(f"console: trust_check_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: trust_check_failed {type(error).__name__}", file=sys.stderr)
            self._refuse(500, "checking failed")
            return False
        return True

    def _brief_request(self):
        """The manager's route: a brief sent with the sprint's secret; no token, no page."""
        console = self.server.console
        length = self._checked_length(MAX_BRIEF_BYTES)
        if length is None:
            return
        self.close_connection = True
        try:
            sprint_id, secret, brief, dry_run = sprints.parse_brief_request(self.rfile.read(length))
        except ValueError:
            return self._refuse(400, "bad brief")
        try:
            if dry_run:
                console.check_brief(sprint_id, secret, brief)
            else:
                version = console.send_brief(sprint_id, secret, brief)
        except sprints.SecretRefused:
            print(f"console: brief_refused {sprint_id} {sprints.SECRET_REFUSED}", file=sys.stderr)
            return self._refuse(403, sprints.SECRET_REFUSED)
        except sprints.Refused as error:
            print(f"console: brief_refused {sprint_id} {error}", file=sys.stderr)
            return self._refuse(409, str(error))
        except Exception as error:
            print(f"console: brief_failed {type(error).__name__}: {error}", file=sys.stderr)
            return self._refuse(500, "brief failed")
        answer = {"checked": True} if dry_run else {"version": version}
        self._send(200, "application/json", json.dumps(answer, separators=(",", ":")).encode())

    def _report_request(self):
        """The manager's route: a report sent with the sprint's secret; no token, no page."""
        console = self.server.console
        length = self._checked_length(MAX_REPORT_BYTES)
        if length is None:
            return
        self.close_connection = True
        try:
            sprint_id, secret, report, dry_run = sprints.parse_report_request(
                self.rfile.read(length))
        except ValueError:
            return self._refuse(400, "bad report")
        try:
            if dry_run:
                console.check_report(sprint_id, secret, report)
            else:
                at, repeat = console.report_sent(sprint_id, secret, report)
        except sprints.SecretRefused:
            print(f"console: report_refused {sprint_id} {sprints.SECRET_REFUSED}", file=sys.stderr)
            return self._refuse(403, sprints.SECRET_REFUSED)
        except sprints.Refused as error:
            print(f"console: report_refused {sprint_id} {error}", file=sys.stderr)
            return self._refuse(409, str(error))
        except Exception as error:
            print(f"console: report_failed {type(error).__name__}: {error}", file=sys.stderr)
            return self._refuse(500, "report failed")
        answer = {"checked": True} if dry_run else {"at": at, **({"repeat": True} if repeat else {})}
        self._send(200, "application/json", json.dumps(answer, separators=(",", ":")).encode())

    def _close_request(self):
        """The manager's route: a closing report sent with the sprint's secret; no token, no page."""
        console = self.server.console
        length = self._checked_length(MAX_CLOSE_BYTES)
        if length is None:
            return
        self.close_connection = True
        try:
            sprint_id, secret, closing = sprints.parse_close_request(self.rfile.read(length))
        except ValueError:
            return self._refuse(400, "bad closing")
        try:
            at = console.send_closing(sprint_id, secret, closing)
        except sprints.SecretRefused:
            print(f"console: close_refused {sprint_id} {sprints.SECRET_REFUSED}", file=sys.stderr)
            return self._refuse(403, sprints.SECRET_REFUSED)
        except sprints.Refused as error:
            print(f"console: close_refused {sprint_id} {error}", file=sys.stderr)
            return self._refuse(409, str(error))
        except Exception as error:
            print(f"console: close_failed {type(error).__name__}: {error}", file=sys.stderr)
            return self._refuse(500, "close failed")
        self._send(200, "application/json", json.dumps({"at": at}, separators=(",", ":")).encode())

    def _inbox_request(self):
        """The manager's route: the unread messages, read with the sprint's secret."""
        length = self._checked_length(MAX_INBOX_BYTES)
        if length is None:
            return
        self.close_connection = True
        try:
            sprint_id, secret, confirms = sprints.parse_fetch_request(self.rfile.read(length))
        except ValueError:
            return self._refuse(400, "bad inbox")
        try:
            entries = self.server.console.read_inbox(sprint_id, secret, confirms)
        except sprints.SecretRefused:
            print(f"console: inbox_refused {sprint_id} {sprints.SECRET_REFUSED}", file=sys.stderr)
            return self._refuse(403, sprints.SECRET_REFUSED)
        except sprints.Refused as error:
            print(f"console: inbox_refused {sprint_id} {error}", file=sys.stderr)
            return self._refuse(409, str(error))
        except Exception as error:
            print(f"console: inbox_failed {type(error).__name__}: {error}", file=sys.stderr)
            return self._refuse(500, "inbox failed")
        self._send(200, "application/json", json.dumps(
            {"messages": entries}, sort_keys=True, separators=(",", ":")).encode())

    def _inbox_confirm_request(self):
        """The manager's route: it confirms the messages it fetched, up to the last id it got whole."""
        length = self._checked_length(MAX_INBOX_CONFIRM_BYTES)
        if length is None:
            return
        self.close_connection = True
        try:
            sprint_id, secret, through, ids = sprints.parse_confirm_request(self.rfile.read(length))
        except ValueError:
            return self._refuse(400, "bad inbox confirm")
        try:
            covers = self.server.console.confirm_read(sprint_id, secret, through, ids)
        except sprints.SecretRefused:
            print(f"console: inbox_confirm_refused {sprint_id} {sprints.SECRET_REFUSED}", file=sys.stderr)
            return self._refuse(403, sprints.SECRET_REFUSED)
        except sprints.Refused as error:
            print(f"console: inbox_confirm_refused {sprint_id} {error}", file=sys.stderr)
            return self._refuse(409, str(error))
        except Exception as error:
            print(f"console: inbox_confirm_failed {type(error).__name__}: {error}", file=sys.stderr)
            return self._refuse(500, "inbox confirm failed")
        self._send(200, "application/json", json.dumps(
            {"covers": covers}, sort_keys=True, separators=(",", ":")).encode())

    def _recap_request(self):
        """The manager's route: the sprint's record, read with the sprint's secret."""
        length = self._checked_length(MAX_RECAP_BYTES)
        if length is None:
            return
        self.close_connection = True
        try:
            sprint_id, secret = sprints.parse_inbox_request(self.rfile.read(length))
        except ValueError:
            return self._refuse(400, "bad recap")
        try:
            recap = self.server.console.recap(sprint_id, secret)
        except sprints.SecretRefused:
            print(f"console: recap_refused {sprint_id} {sprints.SECRET_REFUSED}", file=sys.stderr)
            return self._refuse(403, sprints.SECRET_REFUSED)
        except sprints.Refused as error:
            print(f"console: recap_refused {sprint_id} {error}", file=sys.stderr)
            return self._refuse(409, str(error))
        except Exception as error:
            print(f"console: recap_failed {type(error).__name__}: {error}", file=sys.stderr)
            return self._refuse(500, "recap failed")
        self._send(200, "application/json", json.dumps(
            recap, sort_keys=True, separators=(",", ":")).encode())

    def _message_reply_request(self):
        """The manager's route: an answer to one message, sent with the sprint's secret."""
        length = self._checked_length(MAX_MESSAGE_REPLY_BYTES)
        if length is None:
            return
        self.close_connection = True
        try:
            sprint_id, secret, message, reply = sprints.parse_message_reply_request(
                self.rfile.read(length))
        except ValueError:
            return self._refuse(400, "bad message reply")
        try:
            at, repeat = self.server.console.reply_sent(sprint_id, secret, message, reply)
        except sprints.SecretRefused:
            print(f"console: message_reply_refused {sprint_id} {sprints.SECRET_REFUSED}",
                  file=sys.stderr)
            return self._refuse(403, sprints.SECRET_REFUSED)
        except sprints.Refused as error:
            print(f"console: message_reply_refused {sprint_id} {error}", file=sys.stderr)
            return self._refuse(409, str(error))
        except Exception as error:
            print(f"console: message_reply_failed {type(error).__name__}: {error}",
                  file=sys.stderr)
            return self._refuse(500, "message reply failed")
        answer = {"at": at, **({"repeat": True} if repeat else {})}
        self._send(200, "application/json", json.dumps(answer, separators=(",", ":")).encode())

    def _ask_request(self):
        """The manager's route: a round of questions sent with the sprint's secret."""
        length = self._checked_length(MAX_ASK_BYTES)
        if length is None:
            return
        self.close_connection = True
        try:
            sprint_id, secret, round_, dry_run, uploading = sprints.parse_ask_request(
                self.rfile.read(length))
        except ValueError:
            return self._refuse(400, "bad round")
        try:
            if dry_run:
                count, no_steps = self.server.console.check_round(
                    sprint_id, secret, round_, uploading)
            else:
                round_id, count, no_steps, repeat = self.server.console.round_asked(sprint_id, secret, round_)
        except sprints.SecretRefused:
            print(f"console: ask_refused {sprint_id} {sprints.SECRET_REFUSED}", file=sys.stderr)
            return self._refuse(403, sprints.SECRET_REFUSED)
        except sprints.Refused as error:
            print(f"console: ask_refused {sprint_id} {error}", file=sys.stderr)
            return self._refuse(409, str(error))
        except Exception as error:
            print(f"console: ask_failed {type(error).__name__}: {error}", file=sys.stderr)
            return self._refuse(500, "ask failed")
        answer = {"questions": count, **({} if dry_run else {"round": round_id}), **({"no_steps": no_steps} if no_steps else {}),
                  **({"repeat": True} if not dry_run and repeat else {})}
        self._send(200, "application/json", json.dumps(
            answer, sort_keys=True, separators=(",", ":")).encode())

    def _withdraw_question_request(self):
        """The manager's route: one open question taken back, with the sprint's secret."""
        length = self._checked_length(MAX_WITHDRAW_QUESTION_BYTES)
        if length is None:
            return
        self.close_connection = True
        try:
            sprint_id, secret, round_id, index = sprints.parse_withdraw_question_request(
                self.rfile.read(length))
        except ValueError:
            return self._refuse(400, "bad withdraw question")
        try:
            self.server.console.withdraw_question(sprint_id, secret, round_id, index)
        except sprints.SecretRefused:
            print(f"console: withdraw_question_refused {sprint_id} {sprints.SECRET_REFUSED}",
                  file=sys.stderr)
            return self._refuse(403, sprints.SECRET_REFUSED)
        except sprints.Refused as error:
            print(f"console: withdraw_question_refused {sprint_id} {error}", file=sys.stderr)
            return self._refuse(409, str(error))
        except Exception as error:
            print(f"console: withdraw_question_failed {type(error).__name__}: {error}",
                  file=sys.stderr)
            return self._refuse(500, "withdraw question failed")
        self._send(200, "application/json", json.dumps(
            {"index": index, "round": round_id}, sort_keys=True, separators=(",", ":")).encode())

    def _notice_request(self):
        """The manager's route: one notice posted for its project, with the sprint's secret."""
        length = self._checked_length(MAX_NOTICE_BYTES)
        if length is None:
            return
        self.close_connection = True
        try:
            sprint_id, secret, notice = sprints.parse_notice_request(self.rfile.read(length))
        except ValueError:
            return self._refuse(400, "bad notice")
        try:
            notice_id, repeat = self.server.console.notice_posted(sprint_id, secret, notice)
        except sprints.SecretRefused:
            print(f"console: notice_refused {sprint_id} {sprints.SECRET_REFUSED}", file=sys.stderr)
            return self._refuse(403, sprints.SECRET_REFUSED)
        except sprints.Refused as error:
            print(f"console: notice_refused {sprint_id} {error}", file=sys.stderr)
            return self._refuse(409, str(error))
        except Exception as error:
            print(f"console: notice_failed {type(error).__name__}: {error}", file=sys.stderr)
            return self._refuse(500, "notice failed")
        self._send(200, "application/json", json.dumps(
            {"notice": notice_id, **({"repeat": True} if repeat else {})},
            sort_keys=True, separators=(",", ":")).encode())

    def _problem_request(self):
        """The manager's route: one problem reported or closed, with the sprint's secret (ADR-console-139)."""
        length = self._checked_length(MAX_PROBLEM_BYTES)
        if length is None:
            return
        self.close_connection = True
        try:
            sprint_id, secret, problem, closed = problems.parse_request(self.rfile.read(length))
        except ValueError:
            return self._refuse(400, "bad problem")
        try:
            if closed is None:
                problem_id, count = self.server.console.report_problem(sprint_id, secret, problem)
                answer = {"problem": problem_id, "count": count}
            else:
                answer = {"problem": self.server.console.close_problem(sprint_id, secret, closed)}
        except sprints.SecretRefused:
            print(f"console: problem_refused {sprint_id} {sprints.SECRET_REFUSED}", file=sys.stderr)
            return self._refuse(403, sprints.SECRET_REFUSED)
        except sprints.Refused as error:
            print(f"console: problem_refused {sprint_id} {error}", file=sys.stderr)
            return self._refuse(409, str(error))
        except Exception as error:
            print(f"console: problem_failed {type(error).__name__}: {error}", file=sys.stderr)
            return self._refuse(500, "problem failed")
        self._send(200, "application/json", json.dumps(answer, sort_keys=True, separators=(",", ":")).encode())

    def _problems_request(self):
        """The manager's route: the open problems the sprint sees, read with its secret (ADR-console-139)."""
        length = self._checked_length(MAX_PROBLEMS_BYTES)
        if length is None:
            return
        self.close_connection = True
        try:
            sprint_id, secret = sprints.parse_inbox_request(self.rfile.read(length))
        except ValueError:
            return self._refuse(400, "bad problems")
        try:
            entries = self.server.console.list_problems(sprint_id, secret)
        except sprints.SecretRefused:
            print(f"console: problems_refused {sprint_id} {sprints.SECRET_REFUSED}", file=sys.stderr)
            return self._refuse(403, sprints.SECRET_REFUSED)
        except sprints.Refused as error:
            print(f"console: problems_refused {sprint_id} {error}", file=sys.stderr)
            return self._refuse(409, str(error))
        except Exception as error:
            print(f"console: problems_failed {type(error).__name__}: {error}", file=sys.stderr)
            return self._refuse(500, "problems failed")
        self._send(200, "application/json", json.dumps(
            {"problems": entries}, sort_keys=True, separators=(",", ":")).encode())

    def _live_fault_request(self):
        """The manager's route: one live fault declared for its sprint, with the sprint's secret."""
        length = self._checked_length(MAX_LIVE_FAULT_BYTES)
        if length is None:
            return
        self.close_connection = True
        try:
            sprint_id, secret, fault = sprints.parse_live_fault_request(self.rfile.read(length))
        except ValueError:
            return self._refuse(400, "bad live fault")
        try:
            fault_id = self.server.console.declare_live_fault(sprint_id, secret, fault)
        except sprints.SecretRefused:
            print(f"console: live_fault_refused {sprint_id} {sprints.SECRET_REFUSED}",
                  file=sys.stderr)
            return self._refuse(403, sprints.SECRET_REFUSED)
        except sprints.Refused as error:
            print(f"console: live_fault_refused {sprint_id} {error}", file=sys.stderr)
            return self._refuse(409, str(error))
        except Exception as error:
            print(f"console: live_fault_failed {type(error).__name__}: {error}", file=sys.stderr)
            return self._refuse(500, "live fault failed")
        self._send(200, "application/json", json.dumps(
            {"fault": fault_id}, sort_keys=True, separators=(",", ":")).encode())

    def _notices_request(self):
        """The manager's route: the project's open notices, read with the sprint's secret."""
        length = self._checked_length(MAX_NOTICES_BYTES)
        if length is None:
            return
        self.close_connection = True
        try:
            sprint_id, secret = sprints.parse_inbox_request(self.rfile.read(length))
        except ValueError:
            return self._refuse(400, "bad notices")
        try:
            entries = self.server.console.list_notices(sprint_id, secret)
        except sprints.SecretRefused:
            print(f"console: notices_refused {sprint_id} {sprints.SECRET_REFUSED}", file=sys.stderr)
            return self._refuse(403, sprints.SECRET_REFUSED)
        except sprints.Refused as error:
            print(f"console: notices_refused {sprint_id} {error}", file=sys.stderr)
            return self._refuse(409, str(error))
        except Exception as error:
            print(f"console: notices_failed {type(error).__name__}: {error}", file=sys.stderr)
            return self._refuse(500, "notices failed")
        self._send(200, "application/json", json.dumps(
            {"notices": entries, "overlaps": sprints.claim_overlaps(entries)},
            sort_keys=True, separators=(",", ":")).encode())

    def _permit_request(self):
        """The manager's route: the console's judgement of one command of the sprint's manager session."""
        length = self._checked_length(MAX_PERMIT_BYTES)
        if length is None:
            return
        self.close_connection = True
        try:
            request = sprints.parse_permit_request(self.rfile.read(length))
        except ValueError:
            return self._refuse(400, "bad permit")
        try:
            if isinstance(request, sprints.ActionPermitRequest):
                reply = action_permit.reply(self.server.console, request)
            elif request.phase == "judge":
                verdict = self.server.console.permit(
                    request.sprint_id, request.secret, request.session_id, request.tool_use_id,
                    request.command)
                reply = {"decision": verdict.decision, "reason": verdict.reason}
            else:
                reply = {"recorded": self.server.console.permit_landed(
                    request.sprint_id, request.secret, request.session_id, request.tool_use_id,
                    request.command)}
        except sprints.SecretRefused:
            print(f"console: permit_refused {request.sprint_id} {sprints.SECRET_REFUSED}",
                  file=sys.stderr)
            return self._refuse(403, sprints.SECRET_REFUSED)
        except sprints.Refused as error:
            print(f"console: permit_refused {request.sprint_id} {error}", file=sys.stderr)
            return self._refuse(409, str(error))
        except Exception as error:
            print(f"console: permit_failed {type(error).__name__}: {error}", file=sys.stderr)
            return self._refuse(500, "permit failed")
        self._send(200, "application/json", json.dumps(
            reply, sort_keys=True, separators=(",", ":")).encode())

    def _prompt_request(self):
        """The manager's route: one Bash prompt of the sprint's manager held on the console."""
        length = self._checked_length(MAX_PROMPT_BYTES)
        if length is None:
            return
        self.close_connection = True
        try:
            request = prompt_card.parse_ask(self.rfile.read(length))
        except ValueError:
            return self._refuse(400, "bad permission prompt")
        console = self.server.console
        try:
            secret = console.prompt_secret(request.sprint_id, request.auth, request.signed)
            if request.phase == "ask":
                prompt, state = console.ask_prompt(
                    request.sprint_id, secret, request.session_id, request.command,
                    request.description)
                reply = {"prompt": prompt, "state": state}
            elif request.phase == "wait":
                reply = {"prompt": request.prompt, "state": console.prompt_state(
                    request.sprint_id, secret, request.session_id, request.prompt)}
            else:
                reply = {"prompt": request.prompt, "state": console.close_prompt(
                    request.sprint_id, secret, request.session_id, request.prompt)}
            reply["mac"] = prompt_card.reply_mac(
                secret, request.sprint_id, request.nonce, reply["prompt"], reply["state"])
        except sprints.SecretRefused:
            print(f"console: permission_prompt_refused {request.sprint_id} {sprints.SECRET_REFUSED}",
                  file=sys.stderr)
            return self._refuse(403, sprints.SECRET_REFUSED)
        except sprints.Refused as error:
            print(f"console: permission_prompt_refused {request.sprint_id} {error}",
                  file=sys.stderr)
            return self._refuse(409, str(error))
        except Exception as error:
            print(f"console: permission_prompt_failed {type(error).__name__}: {error}",
                  file=sys.stderr)
            return self._refuse(500, "permission prompt failed")
        self._send(200, "application/json", json.dumps(
            reply, sort_keys=True, separators=(",", ":")).encode())

    def _withdraw_notice_request(self):
        """The manager's route: one open notice of the sprint taken back, with its secret."""
        length = self._checked_length(MAX_WITHDRAW_NOTICE_BYTES)
        if length is None:
            return
        self.close_connection = True
        try:
            sprint_id, secret, notice_id = sprints.parse_withdraw_notice_request(
                self.rfile.read(length))
        except ValueError:
            return self._refuse(400, "bad withdraw notice")
        try:
            self.server.console.withdraw_notice(sprint_id, secret, notice_id)
        except sprints.SecretRefused:
            print(f"console: withdraw_notice_refused {sprint_id} {sprints.SECRET_REFUSED}",
                  file=sys.stderr)
            return self._refuse(403, sprints.SECRET_REFUSED)
        except sprints.Refused as error:
            print(f"console: withdraw_notice_refused {sprint_id} {error}", file=sys.stderr)
            return self._refuse(409, str(error))
        except Exception as error:
            print(f"console: withdraw_notice_failed {type(error).__name__}: {error}",
                  file=sys.stderr)
            return self._refuse(500, "withdraw notice failed")
        self._send(200, "application/json", json.dumps(
            {"notice": notice_id}, sort_keys=True, separators=(",", ":")).encode())

    def _picture_request(self):
        """The manager's route: one PNG picture sent with the sprint's secret in headers."""
        length = self._checked_length(MAX_PICTURE_BYTES, media="image/png", wrong_media="png only")
        if length is None:
            return
        sprint_ids = self.headers.get_all(SPRINT_HEADER) or []
        secrets_sent = self.headers.get_all(SECRET_HEADER) or []
        if not (len(sprint_ids) == 1 and sprints.SPRINT_ID.fullmatch(sprint_ids[0])
                and len(secrets_sent) == 1 and secrets_sent[0]):
            return self._refuse(400, "bad picture")
        sprint_id, secret = sprint_ids[0], secrets_sent[0]
        self.close_connection = True
        data = self.rfile.read(length)
        if len(data) != length:
            return self._refuse(400, "bad picture")
        try:
            picture_id = self.server.console.store_picture(sprint_id, secret, data)
        except sprints.SecretRefused:
            print(f"console: picture_refused {sprint_id} {sprints.SECRET_REFUSED}", file=sys.stderr)
            return self._refuse(403, sprints.SECRET_REFUSED)
        except pictures.NotPng as error:
            print(f"console: picture_refused {sprint_id} {error}", file=sys.stderr)
            return self._refuse(400, str(error))
        except sprints.Refused as error:
            print(f"console: picture_refused {sprint_id} {error}", file=sys.stderr)
            return self._refuse(409, str(error))
        except Exception as error:
            print(f"console: picture_failed {type(error).__name__}: {error}", file=sys.stderr)
            return self._refuse(500, "picture failed")
        self._send(200, "application/json", json.dumps(
            {"picture": picture_id}, sort_keys=True, separators=(",", ":")).encode())

    def _round_answer_request(self, console: "ConsoleService",
                              by: "guest.GuestActor | None" = None) -> bool:
        """Read and carry out the owner's answer to one question; False when it was refused."""
        body = self._json_body(MAX_ROUND_ANSWER_BYTES)
        if body is None:
            return False
        try:
            parsed = sprints.parse_round_answer(body)
        except ValueError:
            self._refuse(400, "bad round answer")
            return False
        try:
            console.answer_question(*parsed, by=by)
        except sprints.Refused as error:
            print(f"console: round_answer_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except ForgeError as error:
            self._refuse(502, answer.tracker_words(error))
            return False
        except Exception as error:
            print(f"console: round_answer_failed {type(error).__name__}: {error}",
                  file=sys.stderr)
            self._refuse(500, "round answer failed")
            return False
        return True

    def _look_retry_request(self, console: "ConsoleService",
                            by: "guest.GuestActor | None" = None) -> bool:
        """Read and carry out a retry of a look approval; False when it was refused."""
        body = self._json_body(MAX_LOOK_RETRY_BYTES)
        if body is None:
            return False
        try:
            parsed = sprints.parse_look_retry(body)
        except ValueError:
            self._refuse(400, "bad look retry")
            return False
        try:
            console.retry_look(*parsed, by=by)
        except sprints.Refused as error:
            print(f"console: look_retry_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except ForgeError as error:
            self._refuse(502, answer.tracker_words(error))
            return False
        except answer.Refused as error:
            self._refuse(502, str(error))
            return False
        except Exception as error:
            print(f"console: look_retry_failed {type(error).__name__}: {error}", file=sys.stderr)
            self._refuse(500, "look retry failed")
            return False
        return True

    def _message_request(self, console: "ConsoleService",
                         by: "guest.GuestActor | None" = None) -> bool:
        """Read and carry out an owner's message; False when it was refused."""
        body = self._json_body(MAX_MESSAGE_BYTES)
        if body is None:
            return False
        try:
            parsed = sprints.parse_message(body)
        except ValueError:
            self._refuse(400, "bad message")
            return False
        try:
            console.send_message(*parsed, by=by)
        except sprints.Refused as error:
            print(f"console: message_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: message_failed {type(error).__name__}: {error}", file=sys.stderr)
            self._refuse(500, "message failed")
            return False
        return True

    def _share_request(self, console: "ConsoleService", route: str) -> bool:
        """Read and carry out one of the owner's access-list writes; False when it was refused."""
        body = self._json_body(MAX_SHARE_BYTES)
        if body is None:
            return False
        if route == SHARE_TAILNET_PATH:
            bad, parse, write = "bad sharing", guest.parse_sharing, console.set_sharing
        elif route == SHARE_COLLEAGUE_PATH:
            bad, parse = "bad colleague", guest.parse_colleague
            write = lambda parsed: console.set_colleague(*parsed)
        elif route == SHARE_OWNER_PATH:
            bad, parse, write = "bad owner", guest.parse_owner, console.set_owner_login
        else:
            bad, parse, write = "bad removal", guest.parse_removal, console.remove_colleague
        try:
            action = parse(body)
        except ValueError:
            self._refuse(400, bad)
            return False
        try:
            write(action)
        except guest.Refused as error:
            print(f"console: share_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: share_failed {type(error).__name__}: {error}", file=sys.stderr)
            self._refuse(500, "share failed")
            return False
        return True

    def _owner_notice_request(self, console: "ConsoleService") -> bool:
        """Read and carry out the owner's heads-up for a project; False when it was refused."""
        body = self._json_body(MAX_OWNER_NOTICE_BYTES)
        if body is None:
            return False
        try:
            project_id, text = sprints.parse_owner_notice(body)
        except ValueError:
            self._refuse(400, "bad owner notice")
            return False
        try:
            console.post_owner_notice(project_id, text)
        except sprints.Refused as error:
            print(f"console: owner_notice_refused {project_id} {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: owner_notice_failed {type(error).__name__}: {error}",
                  file=sys.stderr)
            self._refuse(500, "owner notice failed")
            return False
        return True

    def _activate_request(self, console: "ConsoleService") -> bool:
        """Read and carry out the owner's Activate for the shown commit; False when it was refused."""
        body = self._json_body(MAX_ACTIVATE_BYTES)
        if body is None:
            return False
        try:
            commit = activation_run.parse_request(body)
        except ValueError:
            self._refuse(400, "bad activation")
            return False
        try:
            console.activate(commit)
        except sprints.Refused as error:
            print(f"console: activate_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: activate_failed {type(error).__name__}: {error}", file=sys.stderr)
            self._refuse(500, "activation failed")
            return False
        return True

    def _owner_notice_withdraw_request(self, console: "ConsoleService") -> bool:
        """Read and carry out the owner's withdrawal of a heads-up; False when it was refused."""
        body = self._json_body(MAX_OWNER_NOTICE_WITHDRAW_BYTES)
        if body is None:
            return False
        try:
            project_id, notice_id = sprints.parse_owner_notice_withdrawal(body)
        except ValueError:
            self._refuse(400, "bad owner notice withdrawal")
            return False
        try:
            console.withdraw_owner_notice(project_id, notice_id)
        except sprints.Refused as error:
            print(f"console: owner_notice_withdraw_refused {project_id} {error}",
                  file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: owner_notice_withdraw_failed {type(error).__name__}: {error}",
                  file=sys.stderr)
            self._refuse(500, "owner notice withdrawal failed")
            return False
        return True

    def _live_fault_withdraw_request(self, console: "ConsoleService") -> bool:
        """Read and carry out the owner's withdrawal of a live fault; False when it was refused."""
        body = self._json_body(MAX_LIVE_FAULT_WITHDRAW_BYTES)
        if body is None:
            return False
        try:
            project_id, sprint_id, fault_id = sprints.parse_live_fault_withdrawal(body)
        except ValueError:
            self._refuse(400, "bad live fault withdrawal")
            return False
        try:
            console.withdraw_live_fault(project_id, sprint_id, fault_id)
        except sprints.Refused as error:
            print(f"console: live_fault_withdraw_refused {sprint_id} {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: live_fault_withdraw_failed {type(error).__name__}: {error}",
                  file=sys.stderr)
            self._refuse(500, "live fault withdrawal failed")
            return False
        return True

    def _decision_request(self, console: "ConsoleService", route: str,
                          by: "guest.GuestActor | None" = None) -> bool:
        """Read and carry out an approval or a reply; False when it was refused."""
        name = "approve" if route == APPROVE_PATH else "reply"
        body = self._json_body(MAX_APPROVE_BYTES if route == APPROVE_PATH else MAX_REPLY_BYTES)
        if body is None:
            return False
        try:
            if route == APPROVE_PATH:
                parsed = sprints.parse_approve(body)
            else:
                parsed = sprints.parse_reply(body)
        except ValueError:
            self._refuse(400, f"bad {name}")
            return False
        try:
            if route == APPROVE_PATH:
                console.approve_brief(*parsed, by=by)
            else:
                console.reply_brief(*parsed, by=by)
        except sprints.Refused as error:
            print(f"console: {name}_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: {name}_failed {type(error).__name__}: {error}", file=sys.stderr)
            self._refuse(500, f"{name} failed")
            return False
        return True

    def _retry_request(self, console: "ConsoleService",
                       by: "guest.GuestActor | None" = None) -> bool:
        """Read and carry out a manager retry; False when it was refused."""
        body = self._json_body(MAX_RETRY_BYTES)
        if body is None:
            return False
        try:
            project_id, sprint_id = sprints.parse_retry(body)
        except ValueError:
            self._refuse(400, "bad retry")
            return False
        try:
            console.retry_manager(project_id, sprint_id, by=by)
        except sprints.Refused as error:
            print(f"console: retry_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: retry_failed {type(error).__name__}: {error}", file=sys.stderr)
            self._refuse(500, "retry failed")
            return False
        return True

    def _continue_request(self, console: "ConsoleService",
                          by: "guest.GuestActor | None" = None) -> bool:
        """Read and carry out a tell-it-to-continue; False when it was refused."""
        body = self._json_body(MAX_CONTINUE_BYTES)
        if body is None:
            return False
        try:
            project_id, sprint_id = sprints.parse_continue(body)
        except ValueError:
            self._refuse(400, "bad continue")
            return False
        try:
            console.continue_sprint(project_id, sprint_id, by=by)
        except sprints.Refused as error:
            print(f"console: continue_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: continue_failed {type(error).__name__}: {error}", file=sys.stderr)
            self._refuse(500, "continue failed")
            return False
        return True

    def _exclusion_request(self, console: "ConsoleService") -> bool:
        """Read and carry out the owner's exclusion or inclusion of a profile; False when refused."""
        body = self._json_body(MAX_EXCLUSION_BYTES)
        if body is None:
            return False
        try:
            profile, excluded = exclusion.parse_request(body)
        except ValueError:
            self._refuse(400, "bad exclusion")
            return False
        try:
            console.set_exclusion(profile, excluded)
        except exclusion.Refused as error:
            print(f"console: exclusion_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: exclusion_failed {type(error).__name__}: {error}", file=sys.stderr)
            self._refuse(500, "exclusion failed")
            return False
        return True

    def _pin_request(self, console: "ConsoleService") -> bool:
        """Read and carry out the owner's pin or unpin of a profile; False when refused."""
        body = self._json_body(MAX_PIN_BYTES)
        if body is None:
            return False
        try:
            profile, pinned = pin.parse_request(body)
        except ValueError:
            self._refuse(400, "bad pin")
            return False
        try:
            console.set_pin(profile, pinned)
        except pin.Refused as error:
            print(f"console: pin_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: pin_failed {type(error).__name__}: {error}", file=sys.stderr)
            self._refuse(500, "pin failed")
            return False
        return True

    def _stop_request(self, console: "ConsoleService") -> bool:
        """Read and carry out an owner's stop of a sprint; False when it was refused."""
        body = self._json_body(MAX_STOP_BYTES)
        if body is None:
            return False
        try:
            project_id, sprint_id = sprints.parse_stop(body)
        except ValueError:
            self._refuse(400, "bad stop")
            return False
        try:
            console.stop_sprint(project_id, sprint_id)
        except sprints.Refused as error:
            print(f"console: stop_refused {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: stop_failed {type(error).__name__}: {error}", file=sys.stderr)
            self._refuse(500, "stop failed")
            return False
        return True

    def _stop_copy_request(self, console: "ConsoleService") -> bool:
        """Read and carry out the owner's stop of a sprint's second manager (#2528); False when it was refused."""
        body = self._json_body(MAX_STOP_COPY_BYTES)
        if body is None:
            return False
        try:
            sprint_id = sprints.parse_stop_copy(body)
        except ValueError:
            self._refuse(400, "bad stop")
            return False
        try:
            console.stop_copy(sprint_id)
        except (sprints.Refused, manager.StopFailed) as error:
            print(f"console: stop_copy_refused {sprint_id} {error}", file=sys.stderr)
            self._refuse(409, str(error))
            return False
        except Exception as error:
            print(f"console: stop_copy_failed {type(error).__name__}: {error}", file=sys.stderr)
            self._refuse(500, "stop failed")
            return False
        return True

    def _status_request(self):
        query = self.path.partition("?")[2]
        try:
            pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=bool(query))
        except ValueError:
            pairs = []
        if (len(pairs) != 1 or pairs[0][0] != "sprint_id"
                or sprints.SPRINT_ID.fullmatch(pairs[0][1]) is None):
            return self._send(400, "text/plain", b"bad sprint\n")
        try:
            status = self.server.console.sprint_status(pairs[0][1])
        except sprints.Refused as error:
            return self._send(404, "text/plain", str(error).encode() + b"\n")
        self._send(200, "application/json",
                   json.dumps(status, sort_keys=True, separators=(",", ":")).encode())

    def _page_write(self, route: str):
        console = self.server.console
        refusal = write_guard.refusal(
            self.headers["Host"], self.headers.get_all("Origin") or [],
            self.headers.get_all(write_guard.TOKEN_HEADER) or [], console.page_token)
        if refusal is not None:
            return self._refuse(*refusal)
        if not self._page_dispatch(console, route):
            return
        self._no_content()

    def _no_content(self):
        """The shared 204 of a write that was carried out."""
        try:
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.flush()
        except OSError:
            return

    def _page_dispatch(self, console: "ConsoleService", route: str) -> bool | None:
        """Carry out the page write of `route` as the owner (`by` None); True when the shared 204 is to be sent.

        Shared by the owner's own port (`_page_write`) and the owner's own login at the guest door (`_away_write`, issue 2903)."""
        if route in GUEST_ACCOUNT_WRITES:
            self.close_connection = True
            return self._refuse(404, "not found")
        if route in (ANSWER_PATH, CHECK_PATH):
            self.close_connection = True
            return self._answer_request(console, route)
        elif route == ACCEPT_ALL_PATH:
            self.close_connection = True
            return self._accept_all_request(console)
        elif route in (GOAL_PATH, WITHDRAW_PATH):
            self.close_connection = True
            return self._goal_request(console, route)
        elif route == PROJECT_QUESTION_PATH:
            self.close_connection = True
            return self._project_question_request(console)
        elif route == PROJECT_QUESTION_DELETE_PATH:
            self.close_connection = True
            return self._project_question_delete_request(console)
        elif route in (APPROVE_PATH, REPLY_PATH):
            self.close_connection = True
            return self._decision_request(console, route)
        elif route == RETRY_PATH:
            self.close_connection = True
            return self._retry_request(console)
        elif route == CONTINUE_PATH:
            self.close_connection = True
            return self._continue_request(console)
        elif route == EXCLUSION_PATH:
            self.close_connection = True
            return self._exclusion_request(console)
        elif route == PIN_PATH:
            self.close_connection = True
            return self._pin_request(console)
        elif route == MESSAGE_PATH:
            self.close_connection = True
            return self._message_request(console)
        elif route == ROUND_ANSWER_PATH:
            self.close_connection = True
            return self._round_answer_request(console)
        elif route == LOOK_RETRY_PATH:
            self.close_connection = True
            return self._look_retry_request(console)
        elif route == STOP_PATH:
            self.close_connection = True
            return self._stop_request(console)
        elif route == STOP_COPY_PATH:
            self.close_connection = True
            return self._stop_copy_request(console)
        elif route in (SIGNIN_PATH, SIGNIN_CODE_PATH, SIGNIN_CANCEL_PATH, SIGNIN_LINK_PATH):
            self.close_connection = True
            return self._signin_request(console, route)
        elif route == ACCOUNT_ADD_PATH:
            self.close_connection = True
            return self._account_request(console)
        elif route == ACCOUNT_REMOVE_PATH:
            self.close_connection = True
            return self._removal_request(console)
        elif route == ACCOUNT_SIGNOUT_PATH:
            self.close_connection = True
            return self._signout_request(console)
        elif route == REGISTER_PATH:
            self.close_connection = True
            return self._register_request(console)
        elif route == PLAN_ANSWER_PATH:
            self.close_connection = True
            return self._plan_answer_request(console)
        elif route == PLAN_APPROVE_PATH:
            self.close_connection = True
            return self._plan_approve_request(console)
        elif route == ADOPTION_REGISTER_PATH:
            self.close_connection = True
            return self._adoption_register_request(console)
        elif route == ADOPTION_MERGE_PATH:
            self.close_connection = True
            return self._adoption_merge_request(console)
        elif route == RELEASE_ANSWER_PATH:
            self.close_connection = True
            return self._release_answer_request(console)
        elif route == PROMPT_ANSWER_PATH:
            self.close_connection = True
            return self._prompt_answer_request(console)
        elif route == PLAN_DEFER_PATH:
            self.close_connection = True
            return self._plan_defer_request(console)
        elif route == REGISTER_CONFIRM_PATH:
            self.close_connection = True
            return self._register_confirm_request(console)
        elif route == TRUST_CHECK_PATH:
            self.close_connection = True
            return self._trust_check_request(console)
        elif route == REGISTER_CANCEL_PATH:
            self.close_connection = True
            return self._register_cancel_request(console)
        elif route == OWNER_NOTICE_PATH:
            self.close_connection = True
            return self._owner_notice_request(console)
        elif route == OWNER_NOTICE_WITHDRAW_PATH:
            self.close_connection = True
            return self._owner_notice_withdraw_request(console)
        elif route == LIVE_FAULT_WITHDRAW_PATH:
            self.close_connection = True
            return self._live_fault_withdraw_request(console)
        elif route == ACTIVATE_PATH:
            self.close_connection = True
            return self._activate_request(console)
        elif route in (SHARE_TAILNET_PATH, SHARE_COLLEAGUE_PATH, SHARE_REMOVE_PATH, SHARE_OWNER_PATH):
            self.close_connection = True
            return self._share_request(console, route)
        elif route in HOST_ALERTS_WRITES:
            self.close_connection = True
            body = self._json_body(host_alerts_panel.MAX_BYTES)
            if body is None:
                return False
            reply = console.host_alerts_answer(route, body)
            if reply.status != 204:
                return self._send(reply.status, reply.media, reply.body, ("Connection", "close"))
        else:
            if (self.headers.get("Content-Length", "0") != "0"
                    or self.headers.get("Transfer-Encoding") is not None):
                return self._refuse(400, "no body")
            self.close_connection = True
            try:
                console.record_look()
            except Exception as error:
                print(f"console: look_failed {type(error).__name__}: {error}", file=sys.stderr)
                return self._refuse(500, "look failed")
        return True

    door_part = "door_get"  # the part a stream's writes are charged to (#2723)

    def do_GET(self):
        """Answer one GET as the `door_get` part of `cpu_meter` (#2723); a stream is charged by its writes (`_write_stream`), not as a whole."""
        if self.path.partition("?")[0] == STREAM_PATH:
            return self._get()
        with self.server.console.cpu_meter.part("outside", "door_get"):
            self._get()

    def _get(self):
        entered = self.server.console.thread_cpu_clock()  # before the peer check, which counts toward a state read (#2712)
        self._kept = False
        if not self._loopback():
            return
        route, _, query = self.path.partition("?")
        if route == PAGE_PATH:
            self._send(200, "text/html; charset=utf-8", self.server.console.home_page_bytes,
                       ("Content-Security-Policy", CSP))
        elif route == WORK_PAGE_PATH:
            self._send(200, "text/html; charset=utf-8", self.server.console.page_bytes,
                       ("Content-Security-Policy", CSP))
        elif route == PROJECTS_PATH or route.startswith(PROJECT_PREFIX):  # the raw route: an id's %2F is no segment (ADR-console-147)
            self._send(200, "text/html; charset=utf-8", self.server.console.home_page_bytes,
                       ("Content-Security-Policy", CSP))
        elif route == SPEND_PAGE_PATH:
            self._send(200, "text/html; charset=utf-8", SPEND_PAGE,
                       ("Content-Security-Policy", CSP))
        elif route == STATE_PATH:
            console = self.server.console
            drawn = console.need_view(console.state_wait, owner=True)  # drawn from every stored change, within the bound (ADR-console-126, -143)
            self._send(200, "application/json", console.view_bytes)
            console.note_state_read(console.thread_cpu_clock() - entered, at_bound=not drawn)
        elif route == STREAM_PATH:
            console = self.server.console
            self._stream(lambda seen: console.wait_for_change(seen, KEEPALIVE_SECONDS),
                         console.delivered)
        elif route == STATUS_PATH:
            self._status_request()
            self._keep()
        elif route == PROFILE_PATH:
            body = json.dumps(self.server.console.session_answer(query == "all_out=1"),
                              sort_keys=True, separators=(",", ":")).encode()
            self._send(200, "application/json", body)
        elif route == EXCLUDED_PATH:
            body = json.dumps({"excluded": self.server.console.excluded_profiles()},
                              sort_keys=True, separators=(",", ":")).encode()
            self._send(200, "application/json", body)
        elif route.startswith(PICTURE_PREFIX):
            self._picture_read(route)
        elif route in POST_LIMITS or route in PAGE_WRITES or route in MANAGER_WRITES:
            self._refuse_method()
        else:
            self._send(404, "text/plain", b"not found\n")

    def _picture_read(self, route: str):
        console = self.server.console
        refusal = write_guard.read_refusal(
            self.headers["Host"], self.headers.get_all("Origin") or [],
            self.headers.get_all(write_guard.FETCH_SITE_HEADER) or [],
            self.headers.get_all(write_guard.TOKEN_HEADER) or [], console.page_token)
        if refusal is not None:
            return self._refuse(*refusal)
        picture_id = route[len(PICTURE_PREFIX):]
        if "?" in self.path or not pictures.PICTURE_ID.fullmatch(picture_id):
            return self._refuse(400, "bad picture id")
        self._send_picture(picture_id)

    def _send_picture(self, picture_id: str):
        try:
            data = pictures.read(self.server.console.pictures_dir, picture_id)
        except OSError:
            data = None
        if data is None:
            return self._refuse(404, "this picture is not known")
        self._send(200, "image/png", data, cache="private")

    def _stream(self, wait: Callable[[int], tuple[int, bytes | None] | None],
                delivered: Callable[[int], None] | None = None):
        """Write views as they publish; `delivered` hears each version once written.

        Only the owner's stream passes it: a guest view never carries the evidence card, so a frame
        written to a colleague shows the owner nothing (ADR-console-071).
        """
        console = self.server.console
        self.close_connection = True
        console.open_reader()  # a connected reader keeps passes running; released when the connection ends (ADR-console-126)
        try:
            self._write_stream(console, wait, delivered)
        finally:
            console.close_reader()

    def _write_stream(self, console: "ConsoleService", wait: Callable[[int], tuple[int, bytes | None] | None],
                      delivered: Callable[[int], None] | None):
        charged = console.cpu_meter.part  # each write is a part of its own, so its seconds land in the hour they were spent (#2723)
        with charged("outside", self.door_part):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
        seen = -1
        try:
            with charged("outside", self.door_part):
                console.need_view(owner=delivered is not None)  # the first frame is drawn from every stored change (the owner's stream alone passes `delivered`, ADR-console-143)
            while not console.closing:
                change = wait(seen)
                if change is None:
                    if console.closing:
                        return
                    with charged("outside", self.door_part):
                        self.wfile.write(b": keepalive\n\n")
                    continue
                seen, view = change
                if view is None:
                    return
                with charged("outside", self.door_part):
                    self.wfile.write(b"event: view\ndata: " + view + b"\n\n")
                    if delivered is not None:
                        delivered(seen)
        except OSError:
            return

    def _refuse_method(self):
        if not self._loopback():
            return
        self.close_connection = True
        route = self.path.split("?", 1)[0]
        allow = "POST" if (route in POST_LIMITS or route in PAGE_WRITES
                           or route in MANAGER_WRITES) else "GET"
        self._send(405, "text/plain", b"method not allowed\n",
                   ("Allow", allow), ("Connection", "close"))

    do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _refuse_method

    def __getattr__(self, name: str):
        """Any other method (TRACE, CONNECT, an unknown one) is refused like the listed ones, never 501."""
        if name.startswith("do_"):
            return self._refuse_method
        raise AttributeError(name)


class GuestHandler(ConsoleHandler):
    """The guest port's one handler (#1237). Every login it admits is an owner (issue 2908, ADR-console-156): `_answer_away` serves the owner's pages and view and `_away_write` every page write."""

    keeps_manager_connection = False
    door_part = "guest_door"

    handle_expect_100 = http.server.BaseHTTPRequestHandler.handle_expect_100
    snapshot = guest.NO_SNAPSHOT

    def _send(self, status: int, content_type: str, body: bytes, *headers: tuple[str, str],
              cache: str = "no-store"):
        self.close_connection = True
        if not any(name.lower() == "connection" for name, _ in headers):
            headers = (*headers, ("Connection", "close"))
        super()._send(status, content_type, body, *headers, cache=cache)

    def _guest_request(self):
        """Answer one request as the `guest_door` part of `cpu_meter` (#2723); a stream is charged by its writes (`_write_stream`)."""
        if self.command == "GET" and self.path.partition("?")[0] == STREAM_PATH:
            return self._answer_guest()
        with self.server.console.cpu_meter.part("outside", "guest_door"):
            self._answer_guest()

    def _answer_guest(self):
        console = self.server.console
        entered = console.thread_cpu_clock()  # a state read's processor seconds begin here (#2712)
        snapshot = self.snapshot
        policy = snapshot.policy
        route = self.path.split("?", 1)[0]
        hosts = self.headers.get_all("Host") or []
        forwarded_hosts = self.headers.get_all(guest.FORWARDED_HOST_HEADER) or []
        logins = self.headers.get_all(guest.LOGIN_HEADER) or []
        if self.command == "GET" and route == WHOAMI_PATH:
            if policy.access.shared and policy.name is None:
                return self._refuse(403, guest.NAME_UNREAD_TEXT)
            body = json.dumps(
                guest.whoami(hosts, forwarded_hosts, logins,
                             self.headers.get_all("X-Forwarded-For") or [],
                             self.headers.get_all(guest.PROBE_HEADER) or []),
                sort_keys=True, separators=(",", ":"))
            return self._send(200, "application/json", body.encode())
        login, text = guest.admit(policy.access, policy.name, hosts, forwarded_hosts, logins)
        if text is not None:
            return self._refuse(403, text)
        if login == guest.OWNER_ROLE:
            return self._answer_away(snapshot, route, hosts, forwarded_hosts, logins, entered)
        if route in GUEST_WRITES or route in GUEST_ACCOUNT_WRITES:
            if self.command != "POST":
                return self._send(405, "text/plain", b"method not allowed\n", ("Allow", "POST"))
            return self._guest_write(route, policy, login, snapshot.epoch)
        home = route == PROJECTS_PATH or route.startswith(PROJECT_PREFIX)
        if route in OWNER_ONLY or (home and not self._own_home(snapshot, login, route)):
            return self._refuse(403, guest.OWNER_ONLY_TEXT)  # a write, or a project that is not the guest's own, is the owner's alone (ADR-console-152)
        if self.command != "GET":
            if route in GUEST_READS or route.startswith(PICTURE_PREFIX):
                return self._send(405, "text/plain", b"method not allowed\n", ("Allow", "GET"))
            return self._refuse(404, "not found")
        if route == PAGE_PATH or home:
            self._send(200, "text/html; charset=utf-8", console.guest_home_page_bytes,
                       ("Content-Security-Policy", CSP))
        elif route == STATE_PATH:
            drawn = console.need_view(console.state_wait)  # drawn from every stored change, within the bound (ADR-console-126)
            fresh = console.guest_snapshot  # drawn from the writes just waited for, but only under the policy that admitted this read
            kept = (fresh.policy.access == snapshot.policy.access and fresh.policy.name == snapshot.policy.name
                    and fresh.epoch == snapshot.epoch)  # the tailnet addresses move with a pass and are no part of what admitted it
            view = (fresh if kept else snapshot).views.get(login)  # a policy that moved in flight keeps the admitting snapshot's own view
            if view is None:
                return self._refuse(403, guest.NOT_SHARED_TEXT)
            self._send(200, "application/json", view)
            console.note_state_read(console.thread_cpu_clock() - entered, at_bound=not drawn)
        elif route == STREAM_PATH:
            self._stream(self._readmitting(snapshot, login, hosts, forwarded_hosts, logins))
        elif route.startswith(PICTURE_PREFIX):
            self._guest_picture(route, policy.name, snapshot.pictures.get(login, frozenset()))
        else:
            self._refuse(404, "not found")

    def _answer_away(self, snapshot: "guest.Snapshot", route: str, hosts: list[str], forwarded_hosts: list[str],
                     logins: list[str], entered: float):
        """Answer a request the door admitted as the owner's own login (`guest.OWNER_ROLE`, issue 2903) with the owner's reads.

        Home's file with the away reach and the guest token (`AWAY_HOME_PAGE`) at `/`, `/projects` and every `/project/<id>`, the owner's own
        view at `/api/state`, the owner's change stream (re-admitted on every publish), and a picture the owner's view carries. The owner's other
        reads (`OWNER_READS`) are refused as the guest refuses them. A POST to a route of `OWNER_AWAY_WRITES` is the owner's own write (`_away_write`).
        """
        console = self.server.console
        home = route == PROJECTS_PATH or route.startswith(PROJECT_PREFIX)
        if route in OWNER_AWAY_WRITES:
            if self.command != "POST":
                return self._send(405, "text/plain", b"method not allowed\n", ("Allow", "POST"))
            return self._away_write(route, snapshot.policy, snapshot.epoch, guest.owner_login(snapshot.policy.access, logins))
        if self.command == "GET" and route in OWNER_AWAY_PAGES:
            page = console.away_page_bytes if route == WORK_PAGE_PATH else SPEND_PAGE
            return self._send(200, "text/html; charset=utf-8", page, ("Content-Security-Policy", CSP))
        if route in OWNER_ONLY or route in GUEST_ACCOUNT_WRITES:
            return self._refuse(403, guest.OWNER_ONLY_TEXT)
        if self.command != "GET":
            if route in GUEST_READS or route.startswith(PICTURE_PREFIX):
                return self._send(405, "text/plain", b"method not allowed\n", ("Allow", "GET"))
            return self._refuse(404, "not found")
        if route == PAGE_PATH or home:
            self._send(200, "text/html; charset=utf-8", console.away_home_page_bytes, ("Content-Security-Policy", CSP))
        elif route == STATE_PATH:
            drawn = console.need_view(console.state_wait, owner=True)
            fresh = console.guest_snapshot  # the owner's view is read under the policy that admitted it, or not at all
            if guest.admit(fresh.policy.access, fresh.policy.name, hosts, forwarded_hosts, logins) != (guest.OWNER_ROLE, None):
                return self._refuse(403, guest.NOT_SHARED_TEXT)
            self._send(200, "application/json", console.view_bytes)
            console.note_state_read(console.thread_cpu_clock() - entered, at_bound=not drawn)
        elif route == STREAM_PATH:
            self._stream(self._readmitting_owner(snapshot, hosts, forwarded_hosts, logins), console.delivered)
        elif route.startswith(PICTURE_PREFIX):
            self._guest_picture(route, snapshot.policy.name, guest.picture_ids(json.loads(console.view_bytes)))
        else:
            self._refuse(404, "not found")

    def _away_write(self, route: str, policy: "guest.Policy", epoch: int, login: str):
        """One of the owner's own writes through the guest socket (`OWNER_AWAY_WRITES`, issue 2903): the guest write guard, then the owner's handlers.

        The guest token and an https origin of the tailnet name pass it. The write is dispatched as the owner's (`by` None, `_page_dispatch`),
        while this thread holds the away actor (the owner login, the name and the epoch it was admitted under) for the length of the write:
        the service method checks it again under its own ingest lock, in the same step as the write (`_guest_refusal(None, ...)`, or `_away_refusal` in `answer_plan` and `answer_release_card`)."""
        console = self.server.console
        refusal = write_guard.refusal(
            policy.name, self.headers.get_all("Origin") or [],
            self.headers.get_all(write_guard.TOKEN_HEADER) or [], console.guest_token,
            scheme="https")
        if refusal is not None:
            return self._refuse(*refusal)
        self.close_connection = True
        with console.away_actor(guest.GuestActor(login, policy.name, epoch)):
            done = self._page_dispatch(console, route)
        if done:
            self._no_content()

    def _readmitting_owner(self, admitted: "guest.Snapshot", hosts: list[str], forwarded_hosts: list[str],
                           logins: list[str]):
        """The owner's change stream for the owner's own login: the owner's view on each publish, ended when the request is no longer admitted as the owner's."""
        console = self.server.console
        last: list[bytes | None] = [None]

        def wait(seen: int):
            deadline = time.monotonic() + KEEPALIVE_SECONDS
            while True:
                remaining = deadline - time.monotonic()
                change = None if remaining <= 0 else console.wait_for_guest_change(seen, remaining)
                if change is None:
                    return None
                version, snapshot = change
                policy = snapshot.policy
                if (snapshot.revoked != admitted.revoked
                        or guest.admit(policy.access, policy.name, hosts, forwarded_hosts, logins)
                        != (guest.OWNER_ROLE, None)):
                    return version, None
                view = console.view_bytes
                if view == last[0]:
                    seen = version
                    continue
                last[0] = view
                return version, view

        return wait

    def _own_home(self, snapshot: "guest.Snapshot", login: str, route: str) -> bool:
        """Whether this request is a GET of Home's file at an address the guest may open: `/projects`, or `/project/<id>` for one id of his own list (issue 2894, ADR-console-152).
        The id is the one raw segment URL-decoded and compared whole to the admitting snapshot's list for the login: a `/` left in the segment, or an id not listed, is no match."""
        if self.command != "GET":
            return False
        if route == PROJECTS_PATH:
            return True
        segment = route[len(PROJECT_PREFIX):]
        return "/" not in segment and unquote(segment) in snapshot.policy.access.colleagues.get(login, ())

    def _guest_account_request(self, console: "ConsoleService", by: "guest.GuestActor") -> bool:
        """Carry out a colleague's add-account write; it answers itself, so this is always False."""
        body = self._json_body(MAX_ACCOUNT_BYTES)
        if body is None:
            return False
        try:
            consent, shown = account_add.parse_guest_add_request(body)
        except ValueError:
            self._refuse(400, "bad account")
            return False
        try:
            attempt, link = console.add_guest_account(by, consent, shown)
        except sprints.Refused as error:
            print(f"console: guest_account_refused {guest.account_reason(str(error))}",
                  file=sys.stderr)
            self._refuse(409, guest.account_text(str(error)))
            return False
        except account_add.AddFailed as error:
            print(f"console: guest_account_failed {error.kind}", file=sys.stderr)
            self._refuse(502, f"the account could not be created: {error.kind}")
            return False
        except signin_run.StartFailed as error:
            print(f"console: guest_signin_failed {type(error).__name__}", file=sys.stderr)
            self._refuse(502, f"the sign-in could not start: {error.kind}")
            return False
        except Exception as error:
            print(f"console: guest_account_failed {type(error).__name__}", file=sys.stderr)
            self._refuse(500, "adding the account failed")
            return False
        answer = json.dumps({"attempt": attempt, **signin_run.guest_answer_members(link)},
                            sort_keys=True, separators=(",", ":")).encode()
        try:
            self._send(200, "application/json", answer, ("Connection", "close"))
            self.wfile.flush()
        except OSError:
            pass
        return False

    def _guest_signin_request(self, console: "ConsoleService", route: str,
                              by: "guest.GuestActor") -> bool:
        """Carry out a colleague's code or cancel write; True when the shared empty 204 is still to be sent."""
        name = "code" if route == GUEST_SIGNIN_CODE_PATH else "cancel"
        body = self._json_body(MAX_SIGNIN_BYTES)
        if body is None:
            return False
        try:
            if route == GUEST_SIGNIN_CODE_PATH:
                attempt, code = signin_run.parse_guest_code_request(body)
            else:
                attempt, code = signin_run.parse_guest_cancel_request(body), None
        except ValueError:
            self._refuse(400, f"bad {name}")
            return False
        try:
            if route == GUEST_SIGNIN_CODE_PATH:
                console.guest_signin_code(by, attempt, code)
            else:
                console.guest_signin_cancel(by, attempt)
        except sprints.Refused as error:
            print(f"console: guest_signin_refused {guest.account_reason(str(error))}",
                  file=sys.stderr)
            self._refuse(409, guest.account_text(str(error)))
            return False
        except Exception as error:
            print(f"console: guest_signin_failed {type(error).__name__}", file=sys.stderr)
            self._refuse(500, "sign-in failed")
            return False
        return True

    def _guest_change_request(self, console: "ConsoleService", route: str,
                              by: "guest.GuestActor") -> bool:
        """Carry out a colleague's sign-out or removal of his own account; True when the shared 204 is to be sent."""
        body = self._json_body(MAX_ACCOUNT_BYTES)
        if body is None:
            return False
        try:
            number, ident = account_remove.parse_guest_request(body)
        except ValueError:
            self._refuse(400, "bad account")
            return False
        try:
            if route == GUEST_ACCOUNT_SIGNOUT_PATH:
                console.guest_sign_out(by, number, ident)
            else:
                console.guest_remove(by, number, ident)
        except sprints.Refused as error:
            print(f"console: guest_account_change_refused {guest.account_reason(str(error))}",
                  file=sys.stderr)
            self._refuse(409, guest.account_text(str(error)))
            return False
        except account_remove.SignOutFailed as error:
            print(f"console: guest_account_change_failed {error.kind}", file=sys.stderr)
            self._refuse(502, f"the account could not be signed out: {error.kind}")
            return False
        except account_remove.RemoveFailed as error:
            print(f"console: guest_account_change_failed {error.kind}", file=sys.stderr)
            self._refuse(502, f"the account could not be removed: {error.kind}")
            return False
        except account_remove.MoveFailed as error:
            print(f"console: guest_account_change_failed {error.kind}", file=sys.stderr)
            self._refuse(502, account_remove.NOT_MOVED)
            return False
        except Exception as error:
            print(f"console: guest_account_change_failed {type(error).__name__}", file=sys.stderr)
            self._refuse(500, "changing the account failed")
            return False
        return True

    def _guest_write(self, route: str, policy: "guest.Policy", login: str, epoch: int):
        """One of the seventeen guest writes (#1263, #1343, #1345, #2625): the owner's guard shape, the guest token and origin."""
        console = self.server.console
        refusal = write_guard.refusal(
            policy.name, self.headers.get_all("Origin") or [],
            self.headers.get_all(write_guard.TOKEN_HEADER) or [], console.guest_token,
            scheme="https")
        if refusal is not None:
            return self._refuse(*refusal)
        by = guest.GuestActor(login, policy.name, epoch)
        self.close_connection = True
        if route == GUEST_ACCOUNT_PATH:
            done = self._guest_account_request(console, by)
        elif route in (GUEST_SIGNIN_CODE_PATH, GUEST_SIGNIN_CANCEL_PATH):
            done = self._guest_signin_request(console, route, by)
        elif route in (GUEST_ACCOUNT_SIGNOUT_PATH, GUEST_ACCOUNT_REMOVE_PATH):
            done = self._guest_change_request(console, route, by)
        elif route == GOAL_PATH:
            done = self._goal_request(console, route, by)
        elif route == PROJECT_QUESTION_PATH:
            done = self._project_question_request(console, by)
        elif route in (APPROVE_PATH, REPLY_PATH):
            done = self._decision_request(console, route, by)
        elif route == ROUND_ANSWER_PATH:
            done = self._round_answer_request(console, by)
        elif route == LOOK_RETRY_PATH:
            done = self._look_retry_request(console, by)
        elif route in (ANSWER_PATH, CHECK_PATH):
            done = self._answer_request(console, route, by)
        elif route == ACCEPT_ALL_PATH:
            done = self._accept_all_request(console, by)
        elif route == PROMPT_ANSWER_PATH:
            done = self._prompt_answer_request(console, by)
        elif route == RETRY_PATH:
            done = self._retry_request(console, by)
        elif route == CONTINUE_PATH:
            done = self._continue_request(console, by)
        else:
            done = self._message_request(console, by)
        if not done:
            return
        try:
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.flush()
        except OSError:
            return

    def _readmitting(self, admitted: "guest.Snapshot", login: str, hosts: list[str],
                     forwarded_hosts: list[str], logins: list[str]):
        console = self.server.console
        last: list[bytes | None] = [None]

        def wait(seen: int):
            deadline = time.monotonic() + KEEPALIVE_SECONDS
            while True:
                remaining = deadline - time.monotonic()
                change = None if remaining <= 0 else console.wait_for_guest_change(
                    seen, remaining)
                if change is None:
                    return None
                version, snapshot = change
                policy, view = snapshot.policy, snapshot.views.get(login)
                if (snapshot.revoked != admitted.revoked
                        or guest.admit(policy.access, policy.name, hosts, forwarded_hosts, logins)
                        != (login, None)):
                    return version, None
                if view is None:  # still admitted, the narrowed snapshot has no view yet: wait for the pass that publishes it
                    seen = version
                    continue
                if view == last[0]:
                    seen = version
                    continue
                last[0] = view
                return version, view

        return wait

    def _guest_picture(self, route: str, name: str, known: frozenset[str]):
        console = self.server.console
        refusal = write_guard.read_refusal(
            name, self.headers.get_all("Origin") or [],
            self.headers.get_all(write_guard.FETCH_SITE_HEADER) or [],
            self.headers.get_all(write_guard.TOKEN_HEADER) or [], console.guest_token,
            scheme="https")
        if refusal is not None:
            return self._refuse(*refusal)
        picture_id = route[len(PICTURE_PREFIX):]
        if "?" in self.path or not pictures.PICTURE_ID.fullmatch(picture_id):
            return self._refuse(400, "bad picture id")
        if picture_id not in known:
            return self._refuse(404, "this picture is not known")
        self._send_picture(picture_id)

    def parse_request(self) -> bool:
        """Read every request the guest port parses, whatever its method, for the owner's state."""
        ok = super().parse_request()
        if ok:
            headers = self.headers
            console = self.server.console
            self.snapshot = console.guest_snapshot
            console.record_guest_request(guest.reading(
                self.snapshot.policy.access, self.snapshot.policy.name, headers.get_all("Host") or [],
                headers.get_all(guest.FORWARDED_HOST_HEADER) or [],
                headers.get_all(guest.LOGIN_HEADER) or [],
                headers.get_all("X-Forwarded-For") or [],
                headers.get_all(guest.PROBE_HEADER) or [], own=self.snapshot.policy.addresses),
                self.snapshot.policy)
        return ok

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _guest_request

    def __getattr__(self, name: str):
        """Any other method takes the same admission and owner-only refusals, never the 501."""
        if name.startswith("do_"):
            return self._guest_request
        raise AttributeError(name)


class GuestSocketError(OSError):
    """The guest socket could not be made; `path` is the one that failed."""

    def __init__(self, path: str, error: OSError):
        super().__init__(error.errno, error.strerror)
        self.path = path


class ConsoleServer(socketserver.ThreadingTCPServer):
    # Not http.server.HTTPServer, whose server_bind does a reverse lookup.
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = BACKLOG

    def __init__(self, port: int, console: "ConsoleService", handler=ConsoleHandler):
        self.console = console
        super().__init__((HOST, port), handler)


class GuestServer(socketserver.ThreadingUnixStreamServer):
    """The guest door: a Unix socket at `path` in a private folder, every connection judged first."""
    daemon_threads = True
    request_queue_size = BACKLOG

    def __init__(self, path: Path, console: "ConsoleService"):
        self.console = console
        self._path = Path(path)
        self._bound: tuple[int, int] | None = None
        self._lock_fd: int | None = None
        super().__init__(str(path), GuestHandler)

    @property
    def bound(self) -> tuple[int, int] | None:
        """The `(st_dev, st_ino)` of the socket file this server bound, None before the bind."""
        return self._bound

    def _lock(self) -> None:
        fd = os.open(self._path.with_name(self._path.name + ".lock"),
                     os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        except BaseException:
            os.close(fd)
            raise
        self._lock_fd = fd

    def _unlock(self) -> None:
        fd, self._lock_fd = self._lock_fd, None
        if fd is not None:
            os.close(fd)

    def server_bind(self) -> None:
        path = self._path
        folder = path.parent
        folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.mkdir(folder, 0o700)
        except FileExistsError:
            pass
        found = os.lstat(folder)
        if not stat.S_ISDIR(found.st_mode) or found.st_uid != self.console.owner_uid:
            raise PermissionError(
                errno.EPERM, "the guest socket folder is not the owner's own directory")
        os.chmod(folder, guest.FOLDER_MODE)
        if self.console.acl_grants(folder):
            raise PermissionError(
                errno.EPERM, "the guest socket folder grants access through an ACL")
        self._lock()
        try:
            held = os.lstat(path)
        except FileNotFoundError:
            held = None
        if held is not None:
            if not stat.S_ISSOCK(held.st_mode):
                raise FileExistsError(
                    errno.EEXIST, "a file that is not a socket holds the guest socket path")
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                probe.settimeout(1)
                probe.connect(str(path))
            except ConnectionRefusedError:
                os.unlink(path)
            else:
                raise OSError(errno.EADDRINUSE, "another console listens on the guest socket")
            finally:
                probe.close()
        super().server_bind()
        bound = os.lstat(path)
        self._bound = (bound.st_dev, bound.st_ino)
        os.chmod(path, guest.SOCKET_MODE)

    def server_activate(self) -> None:
        try:
            super().server_activate()
        finally:
            self._unlock()

    def verify_request(self, request, client_address) -> bool:
        code = self.console.guest_refusal(request)
        if code is not None:
            print(f"console: guest_refused {code}", file=sys.stderr)
        return code is None

    def server_close(self) -> None:
        super().server_close()
        try:
            self.remove_socket()
        finally:
            self._unlock()

    def remove_socket(self) -> None:
        if self._bound is None:
            return
        held = self._lock_fd is not None
        try:
            if not held:
                self._lock()
            found = os.lstat(self._path)
            if stat.S_ISSOCK(found.st_mode) and (found.st_dev, found.st_ino) == self._bound:
                os.unlink(self._path)
        except OSError:
            pass
        finally:
            if not held:
                self._unlock()


class _ProfileRemoving(Exception):
    """A client run under a profile was refused because the profile is being removed (#1030)."""


class _RetryReservation:
    """A launch reservation made by a retry: it runs only while the sprint still offers retry.

    `by` is the `by` member the retrying colleague's rows carry (`_by`), empty for the owner's.
    """

    def __init__(self, by: dict | None = None) -> None:
        self.by = by or {}


class _TakeoverReservation:
    """A launch reservation made by the bring-back: it runs only while the takeover is still decided.

    `target` is the profile a quota move (#1278) chose, None for every other takeover. Its launch
    runs only there, and only while that profile is another account with room (#1279). `account`
    is the identity of the chosen account and `pinned` the owner's pin, both as they were when the
    move was reserved: a launch that finds either changed starts nothing.
    """

    def __init__(self, target: str | None = None, account: tuple[str | None, str | None] | None = None,
                 pinned: str | None = None, by: dict | None = None) -> None:
        self.target = target
        self.account = account
        self.pinned = pinned
        self.by = by or {}


class _ListedMoveReservation(_TakeoverReservation):
    """The quota move of a listed manager (#1378): its session is stopped first, then the takeover runs only on `target`.

    `stopped` holds the ids of the sessions this move stopped, so a session still carrying the
    manager's name that it did not stop keeps the launch from starting a second manager. `mine` is the account the
    manager ran under and `session` the session that was live, both as they were when the move was reserved (issue 2539):
    the move reads that account to its end, whatever the fold says once the session has ended, and resumes that session.
    `low` is the warning key of an early move (issue 2488, `low_allowance`), None for a move off an account that is out.
    A cancel that comes after the stop (`stopped` not empty) leaves `session` and `mine` as the pair the wake resumes
    (`ConsoleService._pinned_wake`, issue 2568).
    """

    def __init__(self, target: str, account: tuple[str | None, str | None],
                 pinned: str | None, asked: bool = False, by: dict | None = None,
                 mine: str | None = None, session: str | None = None, low: str | None = None) -> None:
        super().__init__(target, account, pinned, by)
        self.stopped: set[str] = set()
        self.asked = asked
        self.mine = mine
        self.session = session
        self.low = low


LOW_MOVE_CALLED_OFF = "the early move for a low allowance no longer holds"
LOW_MOVE_NO_ROOM = "the early move for a low allowance has no account with room to go to"
MOVE_NOT_STARTED = "the manager could not be started again after its account was signed out or removed"


class _MoveReservation:
    """A launch reservation made by a move: the manager's account was signed out or removed, so it starts again (#1345)."""


def _read_only(members: dict) -> types.MappingProxyType:
    return types.MappingProxyType(members)


# The service attributes `_plan` and `_view_inputs` read (ADR-console-130): a pass compares them, through `_input_signature`, before it
# plans. The guard test `test_every_attribute_the_plan_reads_is_a_declared_view_input` traces a plan's reads and fails on one
# missing here. The clock stays out; `guests`, `_guest_server`'s presence and the pass's own bookkeeping are not attributes of it.
VIEW_INPUTS: tuple[str, ...] = (
    "_access", "_account_identities", "_account_numbers", "_account_owners", "_accounts_added", "_activation",
    "_activation_after", "_activation_run", "_adoptions", "_answer_refusal", "_answering", "_approving", "_capacity",
    "_closed_issues", "_copy_faults", "_deferred", "_deliveries", "_engine_earlier", "_engine_events", "_engine_roots",
    "_engine_states", "_enrolling", "_excluded", "_gone_sessions", "_guest_epoch", "_guest_reading", "_health", "_home_settled", "_host_alerts_entry",
    "_identities_seen", "_inbox", "_inbox_past", "_issue_repos", "_last_listed", "_listed_profiles", "_listing_faults",
    "_looked", "_moments", "_move_notes", "_movement", "_no_room", "_numbers_established", "_other_device_seen",
    "_owner_notices", "_pending", "_pin_launches", "_pinned", "_probe_failed", "_probe_returned", "_probe_started",
    "_probing", "_production_gaps", "_profiles_read", "_project_questions", "_project_questions_gone", "_prompt_contact", "_prompts", "_question_progress", "_question_zone", "_registering",
    "_registration", "_release_cards", "_retired_numbers", "_room", "_serve_status", "_sessions", "_shown_under", "_signin_ends",
    "_signin_generation", "_signin_live", "_signins", "_spend_state", "_spend_view", "_sprints", "_states", "_steps", "_suite_time",
    "_tailnet_addresses", "_tailnet_name", "_titles", "_trust_failures", "_unmoved", "_use", "_worked")
# The inputs the service changes in place (a key set or a nested entry), not by replacing the object a fold or a poll step
# gave: the signature pins a deep copy of each, since the object itself would always compare equal to itself.
IN_PLACE_INPUTS = frozenset({
    "_closed_issues", "_copy_faults", "_enrolling", "_health", "_identities_seen", "_issue_repos", "_last_listed",
    "_move_notes", "_movement", "_probe_failed", "_probe_returned", "_probe_started", "_probing", "_prompt_contact",
    "_shown_under", "_signin_generation", "_signin_live", "_suite_time", "_titles"})
# The names a pass is counted under when a member of the signature differs (#2667), in the signature's order.
SIGNATURE_NAMES: tuple[str, ...] = ("guests", "guest_server", *(name.removeprefix("_") for name in VIEW_INPUTS))
_UNPINNED = object()  # an input that cannot be copied: it equals nothing, so the pass that meets it plans


class SignatureMissed(BaseException):
    """`verify_signature`: a pass found its inputs unchanged by signature while its full key had changed (ADR-console-130).

    A `BaseException`, so that the pass loop's `except Exception` does not turn it into a `rebuild_failed` line."""


def _spliced(base: bytes, live: Mapping[str, tuple[dict | None, int]]) -> bytes:
    """`base`, the bytes of a pass, with the overlay `live` added as its top-level `question_live` member (ADR-console-143).

    With no overlay the result is `base` itself, so a view no question is live in is exactly what the pass encoded."""
    if not live or len(base) < 3 or not base.endswith(b"}"):
        return base
    return base[:-1] + b',"question_live":' + encode_view({pid: member for pid, (member, _) in live.items()}) + b"}"


def _pinned(name: str, value: object) -> object:
    if name not in IN_PLACE_INPUTS:
        return value
    try:
        return copy.deepcopy(value)
    except Exception:
        return _UNPINNED


def _same_member(pinned: object, current: object) -> bool:
    """Whether a member of a signature is the object pinned, or equals it (identity first, then equality); one that cannot be compared differs."""
    try:
        return pinned is current or bool(pinned == current)
    except Exception:
        return False


# The members compared through a projection that drops what the page does not derive from (#2701): signature name -> projection,
# called with the member and the pinned signature's `signins` (the page compares a reading's seq with each `account_seq`).
# `last_listed` keeps nothing: a listing's time never asks for a pass by itself (the floor's pass draws what it shows).
QUIET_PROJECTIONS: dict[str, Callable[[object, object], object]] = {"capacity": capacity.figures, "last_listed": lambda listed, signins: None}
QUIET_AT = tuple(SIGNATURE_NAMES.index(name) for name in QUIET_PROJECTIONS)  # their places in a signature
CAPACITY_AT = SIGNATURE_NAMES.index("capacity")
LAST_LISTED_AT = SIGNATURE_NAMES.index("last_listed")
SIGNINS_AT = SIGNATURE_NAMES.index("signins")
NUMBERS_AT = tuple(SIGNATURE_NAMES.index(name) for name in ("account_numbers", "numbers_established", "retired_numbers"))  # the members `_keep_numbers` sets from a plan


def _same_quiet(name: str, pinned: object, current: object, signins: object) -> bool:
    """`_same_member`, and for a member with a projection (`QUIET_PROJECTIONS`) also equal in what the projection keeps, with
    both sides ranked against the `account_seq` of `signins` (the pinned signature's: a signature whose `signins` differ is not
    the same whatever this says)."""
    if _same_member(pinned, current):
        return True
    project = QUIET_PROJECTIONS.get(name)
    if project is None:
        return False
    try:
        return bool(project(pinned, signins) == project(current, signins))
    except Exception:
        return False


def _same_signature(pinned: tuple, current: tuple) -> bool:
    """Whether every member of `current` is the object pinned, or equals it (`_same_quiet`: a member that differs only in what
    the page does not show counts as equal)."""
    return len(pinned) == len(current) and all(_same_quiet(n, a, b, pinned[SIGNINS_AT]) for n, a, b in zip(SIGNATURE_NAMES, pinned, current))


def _input_key(arguments: object) -> bytes:
    """The pickled bytes of a rebuild's arguments: equal bytes mean equal values, unequal bytes may still mean equal ones.

    The pickler keeps its memo: `fast` unbalances the C pickler's nesting count at each frozenset (the live sprints'
    `pictures` and `delivered`), and a later container then deletes a memo key it never added, a `KeyError` (ADR-console-126).
    With the memo, equal bytes still mean equal values, and values shared differently can only differ in bytes, a missed skip.
    """
    stream = io.BytesIO()
    pickler = pickle.Pickler(stream, protocol=pickle.HIGHEST_PROTOCOL)
    pickler.dispatch_table = {types.MappingProxyType: lambda proxy: (_read_only, (dict(proxy),))}
    pickler.dump(arguments)
    return stream.getvalue()


class _IngestLock:
    """`_ingest`: a `threading.Lock` whose release runs one pending rebuild pass (ADR-console-125).

    It keeps `acquire`, `release`, `locked` and the context protocol, so the `Condition`s built on it and
    `request_timing.timed` work as on a plain lock. `claim` is asked, with the lock still held, whether a pass
    is pending; the job it returns runs on the releasing thread once the lock is free.
    """

    def __init__(self, claim: Callable[[], Callable[[], None] | None]):
        self._lock = threading.Lock()
        self._claim = claim
        self._owner: int | None = None

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        got = self._lock.acquire(blocking, timeout)
        if got:
            self._owner = threading.get_ident()
        return got

    def release(self) -> None:
        job = self._claim() if self._lock.locked() else None
        self._owner = None
        self._lock.release()
        if job is not None:
            job()

    def locked(self) -> bool:
        return self._lock.locked()

    def held_here(self) -> bool:
        """True when the calling thread holds the lock."""
        return self._owner == threading.get_ident()

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *exc) -> None:
        self.release()


@dataclasses.dataclass(frozen=True)
class _Reads:
    """What a manager's read answers from without `_ingest`: the folded sprints, the owner notices and the problems of one fold (ADR-console-121).

    A fold replaces both mappings, never changes one in place, and then replaces this; it lives in memory only."""
    sprints: Mapping[str, sprints.SprintState]
    owner_notices: Mapping[str, tuple[sprints.Notice, ...]]
    problems: problems.Problems


@dataclasses.dataclass(frozen=True)
class _RebuildPlan:
    """What one rebuild derives from (`ConsoleService._plan`); `key` is the pickled argument set, None when unavailable."""
    at: float
    numbers: tuple[dict, dict, dict] | None
    owner: dict
    guests: list
    evidence_key: str | None
    access: object
    name: str | None
    key: bytes | None
    due_ms: int | None = None  # the earliest instant a clock comparison of the plan, and once derived of the views, flips (#2590)
    due_term: str = "floor"  # what `due_ms` is: `clock`, `retry` or `floor` (#2667)
    digest: bytes | None = None  # the SHA-256 of `key` when a compare has taken it, so publishing does not hash the key again (#2794)


def _earliest(*instants: int | None) -> int | None:
    """The smallest of the instants that are named, None when none is."""
    named = [at for at in instants if at is not None]
    return min(named) if named else None


def _earliest_term(*terms: tuple[str, int | None]) -> tuple[int, str]:
    """The earliest of the named instants and its term; of equal instants the term listed first wins. At least one is named."""
    return min((at, rank, name) for rank, (name, at) in enumerate(terms) if at is not None)[0::2]


def _without_clock(inputs: dict) -> dict:
    """A derive's arguments without `now_ms`, which the key leaves out: between two due instants it is the only part of them the clock moves."""
    return {name: value for name, value in inputs.items() if name != "now_ms"}


@dataclasses.dataclass
class _Move:
    """One started manager on a profile being signed out or removed, until its launch is dispatched or released."""
    sprint_id: str
    name: str
    token: _MoveReservation = dataclasses.field(default_factory=_MoveReservation)
    shown: bool = False
    launch: bool = False


def _retry_line(project_id: str, key: str) -> Callable[[int, ForgeError], None]:
    def on_retry(attempt: int, error: ForgeError) -> None:
        print(f"console: answer_tick_retry {project_id} {key} {attempt} {error.code}: "
              f"{' '.join(error.detail.split())}", file=sys.stderr)
    return on_retry


class ConsoleService(ActionPermit):
    def __init__(self, store: Path, registry: Path, *, port: int = DEFAULT_PORT,
                 poll_seconds: float = POLL_SECONDS,
                 session_dirs: Callable[[], Iterable[Path]] = default_session_dirs,
                 profile_dirs: Callable[[], Iterable[Path]] = default_profile_dirs,
                 session_poll_seconds: float = SESSION_POLL_SECONDS,
                 repo_of: Callable[[str], str | None] = sessions.main_checkout,
                 tracker: Callable[..., list[dict]] | None = None,
                 tracker_seconds: float = TRACKER_SECONDS,
                 adoption_seconds: float = ADOPTION_SECONDS,
                 pull_reader: Callable[..., tuple[movement.PullRequest, ...]] | None = None,
                 title_reader: Callable[..., Mapping[int, str]] | None = None,
                 state_reader: Callable[..., Mapping[int, bool]] | None = None,
                 local_reader: Callable[[str, str | None], movement.LocalReading] = movement.read_local,
                 session_reader: Callable[[Sequence[Path], Sequence[movement.SessionTarget]],
                                          tuple[movement.SessionReading, ...]] = movement.read_sessions,
                 movement_seconds: float = MOVEMENT_SECONDS,
                 suite_time_reader: Callable[[str, float], suite_time.SuiteTime | None] | None = None,
                 suite_time_seconds: float = SUITE_TIME_SECONDS,
                 activation_reader: Callable[[Iterable[str]], activation.Activation | None] | None = None,
                 activation_seconds: float = ACTIVATION_SECONDS,
                 activator: activation_run.Activator | None = None,
                 slug_of: Callable[[str], str | None] = github_remote.checkout_slug,
                 branch_pattern_of: Callable[[str], str | None] = deliveries.configured_branch_pattern,
                 permit_forge: permit.Forge = permit.FORGE,
                 merge_binding_of: Callable[[str], tuple[str | None, bool]] = permit.merge_binding,
                 activity: Callable[[str], float | None] = inbox.local_activity,
                 clock: Callable[[], float] = time.time,
                 retention_seconds: float = RETENTION_SECONDS,
                 digest_seconds: float = DIGEST_SECONDS,
                 spend_seconds: float = SPEND_SECONDS,
                 spend_first_seconds: float = 0.0,
                 ping_log: Callable[[], Path | None] = spend.default_ping_log,
                 log_clock: Callable[[], str] = utc_now,
                 token_path: Path | None = None,
                 sprint_secrets: Path | None = None,
                 tick: Callable[[str, int, int, list[dict], list[int]], bool | None] = answer.tick_on_tracker,
                 owner_path: Callable[..., None] = verify_answer.answer_prompt,
                 criterion_path: Callable[..., None] = answer.answer_criterion,
                 write_sleep: Callable[[float], object] | None = None,
                 monotonic: Callable[[], float] = time.monotonic,
                 request_clock: Callable[[], float] = time.monotonic,
                 thread_cpu_clock: Callable[[], float] = time.thread_time,
                 process_cpu_clock: Callable[[], float] = time.process_time,
                 started: float | None = None,
                 memory_reader: Callable[[], int | None] | None = start_cost.memory_reader_for(sys.platform),
                 look_reader: Callable[[str, int], tuple[str, str | None]] = answer.look_head,
                 look_recorder: Callable[..., int] = answer.record_look,
                 look_ender: Callable[[str, int, int], None] = answer.end_look,
                 launcher: Callable[[manager.Launch], str | None] | None = None,
                 dispatch: Callable[[Callable[[], None]], None] | None = None,
                 nudger: Callable[[nudge.Nudge], None] | None = None,
                 listing: Callable[[], Mapping[str, sessions.Observation]] | None = None,
                 stopper: Callable[[str, str], None] | None = None,
                 full_listing: Callable[[str, str], Collection[str]] | None = None,
                 permission_reader: Callable[[str, str], permission.Permission] = permission.read,
                 prober: Callable[[probe.Probe], None] | None = None,
                 signin_reader: Callable[[probe.Probe], signin.Status] | None = None,
                 signin_runs: Callable[..., signin_run.SignIns] | None = None,
                 account_adder: Callable[[str], None] | None = None,
                 signer_out: Callable[[probe.Probe], None] | None = None,
                 account_remover: Callable[[str], None] | None = None,
                 adopter=None,
                 draft_reader: Callable[[str], dict] | None = None,
                 hook_reader: Callable[[str], dict] | None = None,
                 checkout_reader: Callable[..., checkout_remote.Comparison] = checkout_remote.compare,
                 checkout_updater: Callable[..., checkout_remote.Updated] = checkout_remote.update,
                 forge=None,
                 pusher: Callable[..., None] = approve.push,
                 trust_home: Path | None = None,
                 trust_granter: Callable[[Path, str], str] = folder_trust.grant,
                 trust_at_start: bool = False,
                 approval_dispatch: Callable[[Callable[[], None]], None] | None = None,
                 probe_dispatch: Callable[[Callable[[], None]], None] | None = None,
                 rebuild_dispatch: Callable[[Callable[[], None]], None] | None = None,
                 rebuild_interval: float = REBUILD_INTERVAL_SECONDS,
                 verify_signature: bool = False,
                 rebuild_wait: Callable[[float], object] | None = None,
                 state_wait: float = STATE_WAIT_SECONDS,
                 view_wait: float = VIEW_WAIT_SECONDS,
                 project_asker: Callable[[project_question.Ask, threading.Event | None],
                                         project_question.Outcome] | None = None,
                 project_reach: Callable[[str], project_question.Reach] = project_question.reach_of,
                 production_runner: Callable[..., object] = project_question.run_route,
                 release_reader: Callable[[str, str | None], Sequence[Mapping]] = project_question.read_releases,
                 project_question_dispatch: Callable[[Callable[[], None]], None] | None = None,
                 question_zone: tzinfo | None = None,
                 probe_tick_seconds: float = PROBE_TICK_SECONDS,
                 choice_file: Path | None = None,
                 screenshot_dirs: Iterable[Path] = (),
                 guest_socket: Path | None = None,
                 guest_token_path: Path | None = None,
                 serve_reader: Callable[[], object | None] | None = None,
                 status_reader: Callable[[], object | None] | None = None,
                 serve_seconds: float = SERVE_SECONDS,
                 peer_reader: peer.PeerReader | None = peer.reader_for(sys.platform),
                 owner_uid: int | None = None,
                 peer_lookups: int = PEER_LOOKUPS,
                 guest_peer_reader: peer.UnixPeerReader | None = peer.unix_reader_for(sys.platform),
                 guest_acl_reader: Callable[[str], bool] | None = guest.acl_reader_for(
                     sys.platform),
                 engine_runs_root: Path | None = None,
                 host_alerts: host_alerts_panel.Panel | None = None, host_name: str | None = None):
        boot = process_cpu_clock()  # the processor seconds the interpreter, the imports and the arguments took before construction (#2728)
        if guest_socket is not None and not Path(guest_socket).is_absolute():
            raise GuestSocketError(str(guest_socket), OSError(
                errno.EINVAL, "the guest socket path is not absolute"))
        self.peer_reader, self._host_name = peer_reader, (signin_run.default_host() if host_name is None else host_name)
        self.peer_slots = threading.BoundedSemaphore(peer_lookups)
        self.owner_uid = os.geteuid() if owner_uid is None else owner_uid
        self.guest_peer_reader = guest_peer_reader
        self.guest_acl_reader = guest_acl_reader
        self._guest_socket_path = None if guest_socket is None else Path(guest_socket)
        self.registry = Path(registry)
        self._screenshot_dirs = tuple(Path(d) for d in screenshot_dirs)
        self._choice_file = choice_file
        self._choice = manager.read_choice(choice_file) if choice_file is not None else None
        self._prober = prober
        self._signin_reader = signin_reader
        self._account_adder = account_adder
        self._signer_out = signer_out
        self._account_remover = account_remover
        self._adopter = adopter
        self._draft_reader = draft_reader or self._read_draft
        self._hook_reader = hook_reader or self._read_hooks
        self._checkout_reader = checkout_reader
        self._checkout_updater = checkout_updater
        self._forge = forge
        self._pusher = pusher
        self._trust_home = None if trust_home is None else Path(trust_home)
        self._trust_granter = trust_granter
        self._trust_at_start = trust_at_start
        self._trust_start_thread: threading.Thread | None = None
        self._grants_running = 0
        self._cancelled: dict[str, int] = {}
        self._approving = False
        self._enrolling: set[str] = set()
        self._merging: set[str] = set()
        self._pull_marks: dict[str, int] = {}
        self._approval_workers: list[threading.Thread] = []
        self._approval_dispatch = (
            self._on_approval_thread if approval_dispatch is None else approval_dispatch)
        self._adoptions: dict[str, dict] = {}
        self._release_cards: dict[int, release_card.Card] = {}
        self._prompts: dict[int, prompt_card.Prompt] = {}
        self._prompt_contact: dict[int, int] = {}
        self._deferred: frozenset[str] = frozenset()
        self._registering: str | None = None
        self._answering = False
        self._answer_refusal: dict | None = None
        self._adding = threading.Lock()
        self._host_alerts = host_alerts
        self._host_alerts_lock = threading.Lock()
        self._host_alerts_entry = None if host_alerts is None else host_alerts_panel.entry(host_alerts)
        self._removing: set[str] = set()
        self._client_live: collections.Counter[str] = collections.Counter()  # client runs under a profile in flight
        self._probe_dispatch = self._on_probe_thread if probe_dispatch is None else probe_dispatch
        self._probe_tick_seconds = probe_tick_seconds
        self._probe_since = clock()
        self._probing: set[str] = set()
        self._probe_started: dict[str, float] = {}
        self._probe_failed: dict[str, str | None] = {}
        self._probe_returned: set[str] = set()
        self._probe_sessions: OrderedDict[str, str] = OrderedDict()
        self._probe_live: dict[str, str] = {}
        self._probe_workers: list[threading.Thread] = []
        self._project_asker = project_asker
        self._project_reach = project_reach
        self._production_runner = production_runner
        self._release_reader = release_reader
        self._question_zone = question_zone
        self._project_question_dispatch = (
            self._on_project_question_thread if project_question_dispatch is None
            else project_question_dispatch)
        self._question_keys: dict[tuple[str, str], str] = {}
        self._project_questions_open = 0  # accepted questions whose answered row is not yet written
        self._production_gaps: dict[str, dict] = {}  # project id to its open production gap (`project_question.production_gaps`)
        self._project_questions_running: set[str] = set()  # their ids: a session may still write
        self._project_question_workers: list[threading.Thread] = []
        self._probe_thread: threading.Thread | None = None
        self._nudger = nudger
        self._full_listing = full_listing
        self._permission_reader = permission_reader
        self._stopper = stopper
        self._stopping: set[str] = set()
        self._pending: dict[str, sprints.PendingStop] = {}
        self._settled: dict[str, int] = {}
        self._quota_held: set[str] = set()
        self._pinned_wake: dict[str, tuple[str, str, str | None]] = {}  # sprint id -> (session, account, record's manager_session) a cancelled move stopped (#2568), in memory only
        self._move_cancelled: set[str] = set()
        self._unmatched: set[str] = set()
        self._move_notes: dict[str, capacity.MoveNote] = {}
        self._room: frozenset[str] = frozenset()
        self._no_room: frozenset[str] = frozenset()
        self._unmoved: frozenset[str] = frozenset()
        self._home_settled = False  # Home's `settled`: True once `_first_read` is complete, memory only, never logged
        self._first_read = first_read.FirstRead(tracker is not None, pull_reader is not None)
        self._moved: dict[str, int] = {}
        self._worked = worked_activity.Fold()
        self._absences: dict[str, presence.Absence] = {}
        self._shown_under: dict[str, tuple[str, int]] = {}  # (profile whose full listing last showed a session, when it was placed there in ms) (#2445, #2568)
        self._presence_cache: dict[tuple[str, str], tuple[int, frozenset[str] | None, str | None]] = {}
        self._presence_reading: set[tuple[str, str]] = set()
        self._presence_late: dict[tuple[str, str], tuple[frozenset[str] | None, str | None]] = {}  # in memory, never written (#2528)
        self._presence_observed: dict[tuple[str, str], int] = {}  # (profile, root) -> when the last listing that read was started, in ms (#2568)
        self._copy_faults: dict[str, dict[str, str]] = {}  # sprint id -> {sprint_id, short_id, profile} of a copy that could not be stopped; in memory (#2528)
        self._listing_faults: dict[tuple[str, str], str] = {}  # (profile, root) of an unreadable listing -> its account label; in memory (#2528)
        listed = (
            (lambda: sessions.read_session_registry(self._session_dirs()))
            if listing is None else listing)
        conclusive = (
            (lambda: sessions.read_session_registry(self._session_dirs(), strict=True))
            if listing is None else listing)
        self._listing = lambda: self._without_unlisted(listed())
        self._conclusive_listing = lambda: self._without_unlisted(conclusive())
        self._nudging: set[str] = set()
        self._nudge_again: set[str] = set()
        self._held_said: dict[str, str] = {}
        self._unread_said: dict[str, tuple[int, ...]] = {}
        self._steps: dict[str, movement.OpenStep] = {}
        self._asked: set[str] = set()
        self._notice_due: dict[str, int] = {}
        self._launcher = launcher
        self._dispatch = self._on_new_thread if dispatch is None else dispatch
        self._launching: dict[str, object] = {}
        self._last_listed: dict[str, int] = {}
        self._tick = tick
        self._store = store
        self._owner_path = owner_path
        self._criterion_path = criterion_path
        self._sprint_secrets = (Path(store).with_name(sprints.SECRETS_DIR)
                                if sprint_secrets is None else Path(sprint_secrets))
        self._sending: set[tuple[str, str]] = set()
        self._answered: dict[tuple[str, str], int] = {}
        self._answer_generation = 0
        self._poll_seconds = poll_seconds
        self._session_dirs = session_dirs
        self._profile_dirs = profile_dirs
        self._listed_profiles: frozenset[str] = frozenset()
        self._capacity = capacity.CapacityState({}, {})
        self._numbers_path = Path(store).with_name(guest.NUMBERS_FILE)
        self._account_numbers = guest.read_numbers(self._numbers_path)
        self._retired_numbers = guest.read_retired(self._numbers_path)
        self._numbers_saved = (dict(self._account_numbers), dict(self._retired_numbers))
        self._numbers_established: dict[str, str] = {}
        self._profiles_read = False
        self._signins: dict[str, signin.SignIn] = {}
        self._excluded: frozenset[str] = frozenset()
        self._pinned: str | None = None
        self._signin_ends: dict[str, signin_run.Ended] = {}
        self._accounts_added: frozenset[str] = frozenset()
        # Under `_adding` only (#1343): names a colleague's add chose (`_guest_tried`, never chosen again) and
        # the ones whose launcher returned, awaiting their ownership row (`_guest_made`, name -> (login, the
        # identity of the directory the launcher made, None when it could not be read before the listing)).
        self._guest_tried: set[str] = set()
        self._guest_made: dict[str, tuple[str, str | None]] = {}
        self._account_owners: dict[str, str] = {}
        # The identity each colleague-owned profile's directory had when his add was recorded, and the identity
        # of every account directory at the last good listing (None before one): a name now given to another
        # directory is not his (#1343).
        self._account_identities: dict[str, str] = {}
        self._signin_generation: dict[str, int] = {}
        self._generation_epoch = uuid.uuid4().hex[:8]
        self._identities_seen: dict[str, str | None] | None = None
        self._trust_failures: dict[tuple[str, str], dict] = {}
        self._pin_launches: pin.PinLaunches = pin.pin_launches([])
        self._signin_live: dict[str, int] = {}
        self._signin_by_run: dict[int, tuple[str, int]] = {}
        self._signin_tickets: dict[str, int] = {}
        self._signin_recorded: dict[str, int] = {}
        self._signin_thread: threading.Thread | None = None
        self._session_poll_seconds = session_poll_seconds
        self._repo_of = repo_of
        self._sessions: dict[str, sessions.SessionState] = {}
        self._gone_sessions: Mapping[str, int | None] = {}  # sessions the registry poll confirmed gone -> when each ended (#2490, #2753)
        self._use = manager.ProfileUse({}, {})
        self._spend = spend.SpendReader(repo_of=repo_of, record=Path(store).with_name(spend.RECORD_FILE))  # opened by the first read (#2619)
        self._spend_view: dict | None = None
        self._spend_state = "reading"  # in memory only: `reading` again on every process start (#2606)
        self._spend_read_at: float | None = None  # the clock when the last complete read behind `_spend_view` began; None for a view set otherwise or before one
        self._spend_partial = False  # the last read published a view lacking what it could not list or read (`spend.SpendReader.some_root_unreadable`)
        self._question_ended_at: float | None = None  # the clock when the latest question session ended, answered or not
        # What each running question has shown, by question id (#2783, ADR-console-142): in memory only, never logged, replaced and never
        # changed in place (so `VIEW_INPUTS` sees it), set under `_ingest`, dropped when the answer is recorded or the thread is deleted.
        self._question_progress: dict[str, QuestionProgress] = {}
        self._spend_lock = threading.Lock()
        self._spend_owed = False  # a session's end found a read holding the spend lock: that read runs once more before it lets go; in memory only, under `_ingest` (#2889)
        self._spend_profiles: dict[str, str] = {}
        self._spend_questions: dict[str, str] = {}
        self._spend_scopes: dict[str, str] = {}  # session id -> the project column of its asked row (`spend.question_scopes`)
        self._absent: frozenset[str] = frozenset()
        self._deliveries: dict[tuple[str, str], deliveries.DeliveryState] = {}
        self._reader = deliveries.JournalReader()
        self._runs: dict[Path, deliveries.RunFold] = {}
        self._run_moves: dict[tuple[str, str], int] = {}
        self._finished: set[Path] = set()  # journals whose final record a poll handled (`deliveries.ended_unseen`)
        self._delivery_floor_ms = int(clock() * 1000)
        self._engine_ended: frozenset[str] = frozenset()
        self._engine_gone: dict[str, int] = {}  # run -> the poll date `engine_run.gone` rows hold (`engine_runs.gone_dates`)
        self._run_ended: dict[tuple[str, int], int] = {}
        self._ended_noted: set[str] = set()
        self._unreadable: set[str] = set()
        self._engine = None if engine_runs_root is None else engine_runs.EngineRuns(engine_runs_root, clock=clock)
        self._engine_states: tuple = ()
        self._engine_events: Mapping[str, tuple] = {}  # the latest poll's family events by shown run id (engine_runs P14)
        self._engine_roots: Mapping[str, tuple] = {}  # the same polls' root-run events by shown run id
        self._engine_earlier: tuple = ()  # the latest poll's older root runs of each issue (engine_runs P15)
        self._session_poller: threading.Thread | None = None
        self._presence_poller: threading.Thread | None = None
        self._tracker = tracker
        self._tracker_seconds = tracker_seconds
        self._adoption_seconds = adoption_seconds
        self._adoption_thread: threading.Thread | None = None
        self._pull_reader = pull_reader
        self._title_reader = title_reader
        self._titles: dict[str, dict[int, str]] = {}
        self._state_reader = state_reader
        # project id to each issue's (tracker slug, closed) last read
        self._closed_issues: dict[str, dict[int, tuple[str, bool]]] = {}
        # the keys (`engine_runs.stop_key`) of the awaited stops whose issue a read taken after the stop was seen found open
        self._stops_read_open: set[str] = set()
        self._states_turn: dict[str, str] = {}  # project id to the tracker slug its states were last asked of
        # (project id, tracker slug) to the last issue asked (`movement.states_batch`)
        self._states_cursor: dict[tuple[str, str], int] = {}
        self._titles_asked: dict[str, frozenset[int]] = {}
        self._issue_repos: dict[str, str] = {}  # project id to the repository slug its titles are read from
        self._local_reader = local_reader
        self._session_reader = session_reader
        self._movement_seconds = movement_seconds
        self._movement: dict[str, movement.ProjectMovement] = {}
        self._movement_thread: threading.Thread | None = None
        self._suite_time_reader = suite_time_reader
        self._suite_time_seconds = suite_time_seconds
        self._suite_time: dict[str, suite_time.SuiteTime] = {}
        self._suite_time_thread: threading.Thread | None = None
        self._activation_reader = activation_reader
        self._activation_seconds = activation_seconds
        self._activation: activation.Activation | None = None
        self._activation_polls = 0  # readings begun; a reading is dated by the count when it began
        self._activation_applied = 0  # the date of the reading kept
        self._activation_after: int | None = None  # a successful run's end: only a later reading shows
        self._activation_thread: threading.Thread | None = None
        self._activator = activator
        self._activation_run: activation_run.LastRun | None = None
        self._activating = False
        self._activate_thread: threading.Thread | None = None
        self._slug_of = slug_of
        self._branch_pattern_of = branch_pattern_of
        self._permit_forge = permit_forge
        self._merge_binding_of = merge_binding_of
        self._permit_allows: dict[tuple, float] = {}
        self._rerun_record: dict[tuple[str | None, str], tuple[permit.Rerun, ...]] = {}
        self._patterns: dict[str, str] = {}
        self._activity = activity
        self._real_clock = clock
        self._away = threading.local()  # `actor`: the owner's own login at the guest door, for the one write this thread is carrying out (issue 2903)
        self._holding = threading.local()  # the clock a rebuild's inputs are read at, on that thread only (ADR-console-121)
        self._clock = self._read_clock
        self._born_at = self._now()  # a question asked before this moment has dollars no view held yet (`question_limits.unjudged_refusal`)
        self._last_signature: tuple | None = None  # the inputs the last drawn pass compared, pinned (`_input_signature`); in memory only (ADR-console-130)
        self._drawn_capacity: capacity.CapacityState | None = None  # the `_capacity` the last drawn pass planned, for `verify_signature` (#2701); in memory only
        self._drawn_last_listed: dict[str, int] | None = None  # likewise its `_last_listed` (the pinned copy); in memory only
        self._last_rebuild: tuple[bytes, float] | None = None  # the SHA-256 digest of the last rebuild's input key, and its clock; in memory only (ADR-console-126)
        self._due_ms: int | None = None  # the instant the poll round next marks the view `due`: the last plan's earliest clock flip, or a retry; in memory only (ADR-console-131)
        self._due_term: str | None = None  # what `_due_ms` is, `clock`, `retry` or `floor`, for the hourly line's naming of a due pass; in memory only (#2667)
        self._forced_by: str | None = None  # the term a forced mark carries to the pass that plans it; cleared by that plan (#2667)
        self._planned_once = False  # a pass has planned in this process; the first one is named `first` (#2667)
        self._numbers_retry_ms: int | None = None  # the instant after which an account-numbers write that did not land is tried again (ADR-console-131)
        self._revive_since_ms = int(clock() * 1000)
        self._retention_seconds = retention_seconds
        self._digest_seconds = digest_seconds
        self._spend_seconds = spend_seconds
        self._spend_first_seconds = spend_first_seconds
        self._serve_reader = serve_reader
        self._status_reader = status_reader
        self._tailnet_name: str | None = None
        self._tailnet_addresses: frozenset = frozenset()
        self._other_device_seen = False
        self._confirm_pending: tuple[Mapping, guest.Policy] | None = None
        self._confirm_worker: threading.Thread | None = None
        self._guest_reading_name: str | None = None
        self._serve_seconds = serve_seconds
        self._serve_status: object | None = None
        self._guest_reading: dict | None = None
        self._serve_thread: threading.Thread | None = None
        self._ping_log = ping_log
        self._retention_thread: threading.Thread | None = None
        self._digest_thread: threading.Thread | None = None
        self._spend_thread: threading.Thread | None = None
        self._looked: str | None = None
        self._moments: list[digest.Moment] = []
        self._tracker_thread: threading.Thread | None = None
        self._closing = False
        self._stop = threading.Event()
        self._write_sleep = self._stop.wait if write_sleep is None else write_sleep
        self._monotonic = monotonic
        self.request_clock = request_clock
        self.thread_cpu_clock = thread_cpu_clock  # the processor seconds of the calling thread, for the hourly line (#2712)
        self.process_cpu_clock = process_cpu_clock  # the processor seconds of the whole process, for the hourly line (#2712)
        self._look_reader = look_reader
        self._look_recorder = look_recorder
        self._look_ender = look_ender
        self._look_sending: set[tuple[str, int, int]] = set()
        self._watcher: threading.Thread | None = None
        self._signature = None
        self.log: EventLog | None = None
        self._problems = problems.EMPTY  # the counted problem entries (`problems.fold`); no view reads them (ADR-console-139)
        # What a write marks and a pass clears, all set under `_ingest` and lost on restart (ADR-console-125).
        self._stale: list | None = None  # [first cause, guests, forced] since the last plan
        self._rebuilding = False  # a pass is pending or running
        self._starting = True  # `__init__` has not built the first view: no pass is handed to the dispatch seam until it has
        self._failed_guests: bool | None = None  # a pass failed after its plan: the guests it was to derive, carried into the next mark
        self._readers = 0  # the owner and guest streams open now (ADR-console-126); set under `_ingest`
        self._page_asked = False  # a call needs the page drawn: a pass is due though no reader is connected; cleared by the plan
        self._marked = 0  # the writes that marked the view stale so far
        self._owner_marked = 0  # the `_marked` of the last write the owner's served bytes do not draw between passes (#2818, `_publish`)
        self._drawn = 0  # the writes the published view covers (set under `_published`)
        self._rebuild_dispatch = self._on_rebuild_thread if rebuild_dispatch is None else rebuild_dispatch
        self._rebuild_interval = rebuild_interval
        self._verify_signature = verify_signature
        self._verify_key: bytes | None = None  # the last drawn key, kept only to compare values when verifying (ADR-console-131)
        self.signature_misses: list[str] = []
        self._rebuild_wait = self._stop.wait if rebuild_wait is None else rebuild_wait
        self.state_wait = state_wait  # how long a state read waits for the pass it asked for (ADR-console-126)
        self.view_wait = view_wait  # how long any other wait for the drawn page lasts (ADR-console-126)
        self._rebuild_thread: threading.Thread | None = None
        self._rebuild_start = threading.Lock()  # a rebuild thread is started and listed, or refused after the stop, under it
        self._last_pass_end: float | None = None  # `_monotonic` when the last pass ended, drawn, skipped or failed; in memory (ADR-console-126)
        self._ingest = self._ingest_lock = _IngestLock(self._claim_rebuild)
        self._reads = _Reads({}, {}, problems.EMPTY)  # replaced by every fold (`_fold`) and read without `_ingest` (ADR-console-121)
        self._pass_counts_lock = threading.Lock()
        self._passes_skipped = self._passes_run = 0  # passes since the hour began, for the hourly line; in memory, a restart starts a new count (#2647)
        self._pass_reasons: collections.Counter[str] = collections.Counter()  # the hour's run passes by the name of what asked for them (#2667)
        self._quiet_reasons: collections.Counter[str] = collections.Counter()  # the hour's quiet skips by `capacity`, `last_listed` or `both` (#2701)
        self._pending_writes: list[tuple[int, float]] = []  # (mark, request clock at its answer) of the writes whose view is not drawn yet (#2667)
        self._writes_resolved = 0  # the highest mark a published or skipped pass has covered, for `note_write_answered`
        self._write_seconds: list[float] = []  # the hour's write-to-view seconds, for the hourly line
        self._peer_counts: collections.Counter[str] = collections.Counter()  # the hour's final door refusals by kind and `rescued` requests, for the hourly line (#2691)
        self._cpu_inside = self._cpu_plan = self._cpu_draw = self._cpu_write = 0.0  # the hour's thread processor seconds inside passes, and the parts of them (#2712)
        self._state_reads = self._state_reads_at_bound = 0  # the hour's state reads, and those that reached `state_wait` (#2712)
        self._state_read_cpu = 0.0  # the hour's processor seconds of the handler threads answering state reads (#2712)
        self._process_cpu_base = process_cpu_clock()  # the process clock when the hour's counts began (#2712)
        self._hours_keep = hours_keep.HoursKeep()  # the owner's hours summary's past days, in memory only: empty at every start, rebuilt from the record by the first pass (#2750, ADR-console-137); no `VIEW_INPUTS` member
        self._plan_hour = request_timing.PlanTally()  # the hour's plan halves, keys and endings; `poll_pass_counts` takes and clears it (#2778)
        self._pass_tally: request_timing.PlanTally | None = None  # the running pass's, opened by `_planning` under `_ingest`
        self.cpu_meter = cpu_parts.Meter(thread_cpu_clock)  # the hour's seconds by named part; `poll_pass_counts` takes and clears it (#2723)
        self._start = start_cost.Start(started, monotonic, memory_reader, thread_cpu_clock, boot)
        self._passes_hour = int(clock() // 3600)  # the UTC hour (whole hours since the epoch) the counts began in
        self._rebuild_tally: dict[str, list] = {}  # cause -> [rebuild count, seconds]; in memory, lost on restart (#2473)
        # Keeps a sweep from deleting a picture an attach is storing; taken after `_ingest`, never before it.
        self._storing = threading.Lock()
        self._idle = threading.Condition(self._ingest)
        self._grants_done = threading.Condition(self._ingest)
        self._project_questions_done = threading.Condition(self._ingest)
        self._runs_done = threading.Condition(self._ingest)
        self._signin_runs = None if signin_runs is None else signin_runs(on_end=self._signin_ended)
        if self._signin_runs is not None:
            self._signin_runs.named = lambda profile: profile not in self._account_owners
        self._published = threading.Condition()
        self._view = b""  # the bytes served: `_view_base` with `_question_live` spliced in (under `_published`)
        self._view_base = b""  # the bytes of the last published pass, as the pass encoded them
        self._question_live: dict[str, tuple[dict | None, int]] = {}  # project id to its `questions` member and the `_marked` of the write that made it (#2818)
        self._reserved_roots: tuple[str, ...] = ()  # checkouts of registry entries named `project_question.ALL_PROJECTS`
        self._view_at: float | None = None  # the clock of the pass that built `_view` (set under `_published`)
        self._guest_view_at: float | None = None  # the clock of the pass that derived the guests' cached views (an owner-only pass leaves it)
        self._version = 0
        self._delivered = -1
        # The key of the failed commit's evidence card in the view and the first version that carried it.
        self._evidence_card: tuple[str, int] | None = None
        self._thread: threading.Thread | None = None
        self._closed = False
        self._access = guest.NO_ACCESS
        self._guest_epoch = 0  # revocations so far (`guest.revokes`, a name change): an admitted write checks it
        self._guest = guest.NO_SNAPSHOT
        self._guest_token: str | None = None
        self._guest_page: bytes | None = None
        self._guest_home_page: bytes | None = None
        self._away_home_page: bytes | None = None
        self._away_page: bytes | None = None  # the work page for an owner at the guest door (issue 2908)
        self._guest_server: GuestServer | None = None
        self._guest_thread: threading.Thread | None = None
        self._server = ConsoleServer(port, self)
        try:
            self._start.begin(self._stop, self.process_cpu_clock, self.cpu_meter.first)  # before the replay and the first polls, so a slow start is sampled at two minutes (#2728)
            if self._guest_socket_path is not None:
                try:
                    self._guest_server = GuestServer(self._guest_socket_path, self)
                except OSError as error:
                    raise GuestSocketError(str(self._guest_socket_path), error) from error
            self._token = write_guard.load_token(
                Path(store).with_name(write_guard.TOKEN_FILE) if token_path is None
                else token_path)
            self._page = PAGE.replace(write_guard.TOKEN_SLOT, self._token.encode("ascii"))
            self._home_page = HOME_PAGE.replace(write_guard.TOKEN_SLOT, self._token.encode("ascii"))
            if self._guest_server is not None:
                self._guest_token = write_guard.load_token(
                    Path(store).with_name(write_guard.GUEST_TOKEN_FILE)
                    if guest_token_path is None else guest_token_path)
                self._guest_page = GUEST_PAGE.replace(
                    write_guard.TOKEN_SLOT, self._guest_token.encode("ascii"))
                self._guest_home_page = GUEST_HOME_PAGE.replace(
                    write_guard.TOKEN_SLOT, self._guest_token.encode("ascii"))
                self._away_home_page = AWAY_HOME_PAGE.replace(
                    write_guard.TOKEN_SLOT, self._guest_token.encode("ascii"))
                self._away_page = PAGE.replace(write_guard.TOKEN_SLOT, self._guest_token.encode("ascii"))
            with self.cpu_meter.part("start", "store"):  # the start line's steps are parts of the `start` group (#2728)
                self.log = EventLog(store, clock=log_clock)
                self.log.retain()
                events = self.log.events()
            with self.cpu_meter.part("start", "fold"):
                self._sweep_pictures(events)
                self._states = project_states(events)
                self._rerun_record = permit.rerun_record(events)
                self._sessions, self._gone_sessions = sessions.session_and_gone_ends(events)
                self._use = manager.profile_use(events)
                self._spend_profiles = spend.session_profiles(events)
                self._spend_questions = spend.question_sessions(events)
                self._spend_scopes = spend.question_scopes(events)
                self._inbox = inbox_records(events)
                self._inbox_past = inbox_past(events, {})
                self._health = read_states(events)
                self._capacity = capacity.capacity_state(events)
                self._signins = signin.signin_state(events)
                self._excluded = exclusion.excluded_profiles(events)
                self._pinned = pin.pinned_profile(events)
                self._signin_ends = signin_run.ended_state(events)
                self._accounts_added = account_add.added_state(events)
                self._account_owners = account_add.owners_state(events)
                self._account_identities = account_add.identities_state(events)
                self._trust_failures = folder_trust.failures(events)
                self._registration_fold = register.fold(events)
                self._adoptions = approve.adoptions(events)
                self._registration = register.shown(self._registration_fold, self._adoptions)
                self._release_cards = release_card.cards(events)
                self._prompts = prompt_card.prompts(events)
                self._deferred = approve.deferrals(events)
                self._pin_launches = pin.pin_launches(events)
                self._derive_digest(events)
                self._deliveries = deliveries.delivery_states(events)
                self._engine_ended = engine_runs.ended_runs(events)
                self._engine_gone = engine_runs.gone_dates(events)
                if self._engine is not None:
                    self._engine.date_gone(self._engine_gone)
                self._run_ended = revive.run_endings(events)
                self._moved = idle.last_moved(events)
                self._worked = self._pruned_activity(worked_activity.fold(events))
                self._sprints = sprints.sprint_states(events)
                self._withdrawn = sprints.withdrawn_ids(events)
                self._owner_notices = sprints.owner_notices(events)
                self._problems = problems.fold(events)
                self._reads = _Reads(self._sprints, self._owner_notices, self._problems)
                self._project_questions = project_question.asked_questions(events)
                self._project_questions_gone = project_question.gone_questions(events)
                self._production_gaps = project_question.production_gaps(events)
                self._question_keys = project_question.question_keys(events)
                self._activation_run = activation_run.fold(events)
                self._pending = sprints.pending_stops(events)
                self._access = guest.access_list(events)
                self._settle_stops()
                self._publish()
            with self.cpu_meter.part("start", "first_polls"):
                self._signature = register.signature(self.registry)
                self.refresh()
                self.poll_sessions()
                self.poll_deliveries()
                self.poll_engine_runs()
            self._build_first_view()
            self._start.first_view_built()  # what the passes added so far is the first view's; later ones are `passes`
        except BaseException:
            self._stop.set()  # the start line's thread ends with a construction that failed
            if self.log is not None:
                self.log.close()
            self._server.server_close()
            if self._guest_server is not None:
                self._guest_server.server_close()
            raise

    @property
    def pictures_dir(self) -> Path:
        """The directory of the pictures managers sent, beside the event log."""
        return Path(self._store).with_name(pictures.DIRECTORY)

    @property
    def address(self) -> tuple[str, int]:
        return self._server.server_address[:2]

    @property
    def guest_socket(self) -> str | None:
        return None if self._guest_server is None else str(self._guest_socket_path)

    def guest_refusal(self, sock: socket.socket) -> str | None:
        """Why the guest connection `sock` is refused (door first, then peer), else None."""
        path = self._guest_socket_path
        stats = []
        for target in (path.parent, path):
            try:
                stats.append(os.lstat(target))
            except OSError:
                stats.append(None)
        refused = guest.door_refusal(stats[0], stats[1], self.owner_uid)
        if refused is not None:
            return refused
        server = self._guest_server
        if (server is None or server.bound is None
                or (stats[1].st_dev, stats[1].st_ino) != server.bound):
            return guest.DOOR_WIDER
        if self.acl_grants(path.parent) or self.acl_grants(path):
            return guest.DOOR_WIDER
        if self.guest_peer_reader is None:
            return "unreadable"
        try:
            uid = self.guest_peer_reader(sock)
        except Exception:
            uid = None
        return peer.unix_refusal(uid, self.owner_uid)

    def acl_grants(self, target: Path) -> bool:
        """Whether `target` grants through an ACL; a reader that fails counts as a grant."""
        if self.guest_acl_reader is None:
            return False
        try:
            return bool(self.guest_acl_reader(str(target)))
        except Exception:
            return True

    @property
    def guest_token(self) -> str | None:
        return self._guest_token

    @property
    def guest_snapshot(self) -> "guest.Snapshot":
        return self._guest

    @property
    def guest_page_bytes(self) -> bytes | None:
        return self._guest_page

    @property
    def guest_home_page_bytes(self) -> bytes | None:
        return self._guest_home_page

    @property
    def away_page_bytes(self) -> bytes | None:
        """The work page for an owner at the guest door: the owner's page with the guest token in its slot (issue 2908)."""
        return self._away_page

    @property
    def away_home_page_bytes(self) -> bytes | None:
        """Home's file for the owner's own login at the guest door: the away reach and the guest token in its slot."""
        return self._away_home_page

    def guest_view_bytes(self, login: str) -> bytes | None:
        """The login's guest view; None when the login is not listed or sharing is off."""
        with self._published:
            return self._guest.views.get(login)

    @property
    def view_bytes(self) -> bytes:
        return self._view

    @property
    def profiles(self) -> frozenset[str]:
        """The profile directories that existed at the last poll."""
        return self._profiles

    @property
    def page_bytes(self) -> bytes:
        """Today's page (the desk layout), with this install's token in its slot."""
        return self._page

    @property
    def home_page_bytes(self) -> bytes:
        """The same page with its layout meta set to home, with this install's token in its slot."""
        return self._home_page

    @property
    def page_token(self) -> str:
        return self._token

    @property
    def version(self) -> int:
        return self._version

    @property
    def closing(self) -> bool:
        return self._closing

    def wait_for_change(self, seen: int, timeout: float) -> tuple[int, bytes] | None:
        """The newest (version, view) once its version exceeds `seen`; None on timeout or close."""
        with self._published:
            self._published.wait_for(lambda: self._version > seen or self._closing, timeout)
            if self._closing or self._version <= seen:
                return None
            return self._version, self._view

    def wait_for_guest_change(self, seen: int, timeout: float
                              ) -> tuple[int, "guest.Snapshot"] | None:
        """Like `wait_for_change`, with the guest snapshot of that publish."""
        with self._published:
            self._published.wait_for(lambda: self._version > seen or self._closing, timeout)
            if self._closing or self._version <= seen:
                return None
            return self._version, self._guest

    def delivered(self, version: int) -> None:
        """Record that the view of `version` was written to a page stream (ADR-console-071)."""
        with self._published:
            self._delivered = max(self._delivered, version)

    def _read_clock(self) -> float:
        """The clock a rebuild holds on this thread while it reads its inputs, else the real clock."""
        held = getattr(self._holding, "at", None)
        return self._real_clock() if held is None else held

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self._clock(), timezone.utc)

    def _derive_digest(self, events: list[Event]) -> None:
        """Derive the last look and the moments from the whole log (construction and retention)."""
        self._looked = digest.last_looked(events)
        self._moments = digest.keep(digest.moments(events, {}, {}),
                                    digest.window_start(self._looked, self._now()))

    def _signin_view(self) -> dict[str, dict]:
        runs = {profile: {"state": end.outcome, "at": end.at, "attempt": end.attempt}
                for profile, end in self._signin_ends.items() if profile in self._profiles}
        for profile, attempt in self._signin_live.items():
            if profile in self._profiles:
                runs[profile] = {"state": "running", "at": None, "attempt": attempt}
        return runs

    def _approval_view(self) -> tuple[dict | None, str | None, list[dict]]:
        latest = self._registration
        if latest is None:
            return None, None, []
        plan_id = latest["plan_id"]
        found = self._adoptions.get(plan_id) if plan_id else None
        entry = approve.entry(found, running=self._approving, name=register.name_of(latest["root"]),
                              registering=bool(plan_id) and plan_id in self._enrolling)
        action = approve.action(
            latest, found, available=self._adopter is not None and self._forge is not None,
            running=self._registering is not None)
        return entry, action, approve.apply_items(
            latest, found, entry, action, deferred=self._deferred)

    def record_guest_request(self, reading: Mapping, judged: guest.Policy = guest.NO_POLICY) -> None:
        """Keep the latest guest-port request's reading for the owner; see the module docstring.

        Never reads Tailscale on the caller's thread. A reading of another device that would change what
        the owner is shown is handed to the confirming worker; a reading that would change nothing is
        not confirmed. A reading judged under addresses or a name other than the current ones is dropped.
        """
        if reading.get("client") == guest.OTHER_DEVICE:
            with self._ingest:
                if (reading == self._guest_reading and self._other_device_seen
                        and judged.addresses == self._tailnet_addresses):
                    return
                self._confirm_pending = (reading, judged)
                if self._confirm_worker is None:
                    self._confirm_worker = threading.Thread(
                        target=self._confirm_guest_readings, name=CONFIRM_THREAD, daemon=True)
                    self._confirm_worker.start()
            return
        self._keep_guest_reading(reading, judged)

    def _keep_guest_reading(self, reading: Mapping, judged: guest.Policy) -> None:
        with self._ingest:
            if judged.addresses != self._tailnet_addresses or (
                    judged.name is not None and self._tailnet_name is not None
                    and judged.name != self._tailnet_name):
                return
            seen = self._other_device_seen or reading.get("client") == guest.OTHER_DEVICE
            if reading == self._guest_reading and seen == self._other_device_seen:
                return
            self._guest_reading = dict(reading)
            self._guest_reading_name = judged.name
            self._other_device_seen = seen
            self._publish(guests=False)

    def _confirm_guest_readings(self) -> None:
        """Confirm each waiting reading of another device by a fresh status read, outside every lock."""
        while True:
            with self._ingest:
                pending, self._confirm_pending = self._confirm_pending, None
                if pending is None:
                    self._confirm_worker = None
                    return
            reading, judged = pending
            addresses = guest.own_addresses(self._tailnet_status())
            if not addresses:
                self._keep_guest_reading({**reading, "client": guest.UNKNOWN_CLIENT}, judged)
            elif addresses == judged.addresses:
                self._keep_guest_reading(reading, judged)
            else:
                self.poll_serve()  # the reading was judged under addresses that have moved: drop it

    def settle_guest_readings(self) -> None:
        """Wait until no guest reading waits to be confirmed."""
        while True:
            with self._ingest:
                worker = self._confirm_worker
            if worker is None:
                return
            worker.join()

    def _pruned_activity(self, folded: worked_activity.Fold) -> worked_activity.Fold:
        """`folded` without the intervals that ended before the host week window (`HOST_WEEK_DAYS` and the day of UTC midnight) plus a day."""
        return worked_activity.prune(folded, int(self._clock() * 1000) - (HOST_WEEK_DAYS + 2) * 86_400_000)

    def _every_question(self) -> Iterator[project_question.AskedQuestion]:
        """Every question the limits count: the folded rows and the deleted ones (`project_question.gone_questions`)."""
        for held in (self._project_questions, self._project_questions_gone):
            for items in held.values():
                yield from items

    def _spend_shown(self) -> dict | None:
        """The spend view with today's question budget (`question_limits.budget_figures`) as its `spend.QUESTIONS_BUDGET` member.

        The figures count the local date, so while any dollar is counted the view names the next local midnight as an instant its
        derive flips (`clock_due`, ADR-console-131); with none counted nothing shown changes at midnight, and no pass is due."""
        view = self._spend_view
        if view is None:
            return None
        now = self._now()
        figures = question_limits.budget_figures(
            self._every_question(), view, now, self._question_zone)
        if figures["all"] > 0:
            clock_due.flips_at(int(now.timestamp() * 1000),
                               question_limits.next_midnight(now, self._question_zone).timestamp() * 1000)
        return {**view, spend.QUESTIONS_BUDGET: figures}

    def _view_inputs(self) -> dict:
        """The `derive_view` inputs of the owner's view as they stand; `_ingest` held, no side effect."""
        adoption, action, apply_items = self._approval_view()
        latest = self._registration
        cancel = (self._registering is None and latest is not None
                  and register.cancellable(latest, self._adoptions.get(latest["plan_id"])))
        now = self._clock()
        cap = capacity.capacity_view(
            self._profiles, self._capacity, now, self._signins,
            excluded=self._excluded, pinned=self._pinned, owners=self._owners_now(),
            reads=self._read_attempts(now))
        inputs = dict(
            states=list(self._states.values()), records=self._inbox, past_records=self._inbox_past, health=self._health,
            sessions=[self._accounted(s) for s in self._sessions.values()], deliveries=self._deliveries,
            now_ms=int(self._clock() * 1000), sprints=self._sprints,
            owner_notices=self._owner_notices,
            project_questions=self._project_questions,
            production_gaps=self._production_gaps,
            question_progress=self._question_progress,
            digest=digest.digest(self._moments, self._looked, self._now()),
            spend=self._spend_shown(), spend_state=self._spend_state,
            capacity=cap, activation=self._shown_activation(),
            activation_run=self._activation_run,
            signin_runs=self._signin_view(), accounts_added=self._accounts_added,
            registration=register.view_entry(
                None if self._approving else self._registering, self._registration,
                again=self._answering, refusal=self._answer_refusal, adoption=adoption,
                approve=action, cancel=cancel),
            adoption_items=approve.inbox_entries(
                self._adoptions,
                shown_root=None if self._registration is None else self._registration["root"]),
            release_items=release_card.inbox_entries(
                release_card.live(self._release_cards, self._now())),
            prompt_items=prompt_card.inbox_entries(
                [*self._open_prompts(), *prompt_card.answered_prompts(
                    self._prompts, int(self._clock() * 1000), self._sprints)],
                self._sprints, {p: s.root for p, s in self._states.items()}),
            retry_items=approve.retry_entries(self._adoptions, self._enrolling), prompted_sprints=sorted({p.sprint_id for p in self._open_prompts()}),
            apply_items=apply_items,
            trust_items=folder_trust.items(self._trust_failures),
            confirm_items=register.confirm_items(
                self._registration, running=self._registering is not None),
            failure_items=register.failure_items(
                self._registration, running=self._registering is not None),
            pin=pin.note(self._pinned, cap, manager.session_profile(
                cap, self._use.last, None, self._waiting_logins())),
            pin_launches=self._pin_launches.launched,
            managers=self._launcher is not None, pending=self._pending,
            nudges=self._nudger is not None, looked=self._looked, movement=self._movement, suite_time=self._suite_time, engine_runs=self._engine_states,
            moves=self._move_notes, room=self._room, no_room=self._no_room, unmoved=self._unmoved, gone_sprints=self._gone_sprints(), issue_titles=self._titles, issue_repos=self._issue_repos, host_alerts=self._host_alerts_entry,
            closed_issues=self._closed_numbers(), steps=self._steps,
            console_faults=[{"kind": "listing_unreadable", "account": label, "root": root}
                            for (_, root), label in self._listing_faults.items()]
            + [{"kind": "copy_standing", **fault} for fault in self._copy_faults.values()],
            owner_view=True, settled=self._home_settled)
        return inputs

    @property
    def _profiles(self) -> frozenset[str]:
        return self._listed_profiles

    @_profiles.setter
    def _profiles(self, listed: frozenset[str]) -> None:
        """A profile that leaves the list takes its failed read with it, so a name recreated later starts unread."""
        self._listed_profiles = listed
        for gone in self._probe_failed.keys() - listed:
            del self._probe_failed[gone]
        self._probe_returned &= listed

    def _read_attempts(self, now: float) -> dict[str, capacity.ReadAttempt] | None:
        """The latest allowance read of each listed profile for the view; None without a prober; `_ingest` held.

        A profile whose probe returned without failing has no attempt: it is neither running, failed nor yet to run."""
        if self._prober is None:
            return None
        attempts = {}
        for profile in self._profiles:
            running = profile in self._probing
            if not running and profile in self._probe_returned:
                continue
            due = None if running else probe.next_due(profile, self._probe_started, self._probe_since, now)
            if due is not None:  # the view names it to the second: it holds until `now` passes that second (an overdue read tracks `now`)
                clock_due.passes(now * 1000, math.ceil(due) * 1000)
            attempts[profile] = capacity.ReadAttempt(
                running, profile in self._probe_failed, self._probe_failed.get(profile), due)
        return attempts

    def _publish(self, *, guests: bool = True, cause: str = "write", drawn_by_overlay: bool = False) -> None:
        """Mark the views stale; the release of `_ingest` runs one rebuild pass that publishes them (ADR-console-125).

        `cause` is `write` for a write, the poll step's own name for a poll step, `hook` for a hook,
        `permit` for a judged permit and `due` for the poll round that found the clock at the instant the last pass named.
        The mark keeps the first cause since the last plan, ORs the `guests` in and is forced by a `due` cause (a pass
        of a forced mark is never skipped: its change is the clock, which the signature leaves out, ADR-console-131).
        A caller that does not hold `_ingest` is given it for the mark.

        A write `drawn_by_overlay` (a question's accept or a progress report, `_draw_question_live`, #2818) counts in `_marked`, so a
        guest's read and the pass still wait for their pass, and leaves `_owner_marked` where it was: the owner's served bytes draw it already.
        Every other write sets `_owner_marked` to `_marked`, and the owner's state read waits for its pass (ADR-console-143).
        """
        if not self._ingest_lock.held_here():
            with self._ingest:
                self._publish(guests=guests, cause=cause, drawn_by_overlay=drawn_by_overlay)
            return
        self._marked += 1
        if not drawn_by_overlay:
            self._owner_marked = self._marked
        if cause == "write" and self._readers > 0:
            request_timing.mark(self._marked)  # a write made inside a request is timed from its answer to the view that shows it (#2667)
        forced = cause == "due"
        if forced:
            self._forced_by = self._due_term
        if self._failed_guests is not None:  # the next mark retries a failed pass, forced, with its guests
            guests, forced, self._failed_guests = guests or self._failed_guests, True, None
            self._forced_by = "retry"
        if self._stale is None:
            self._stale = [cause, guests, forced]
        else:
            self._stale[1] = self._stale[1] or guests
            self._stale[2] = self._stale[2] or forced

    def _claim_rebuild(self) -> Callable[[], None] | None:
        """The job that runs the pending passes, when the view is stale, wanted and no pass is pending; `_ingest` held."""
        if not self._wanted() or self._rebuilding or self._starting:
            return None
        self._rebuilding = True
        return lambda: self._rebuild_dispatch(self._run_passes)

    def _wanted(self) -> bool:
        """True when the view is stale and a reader is connected or a call asked for a pass (ADR-console-126); `_ingest` held."""
        return self._stale is not None and (self._readers > 0 or self._page_asked)

    def open_reader(self) -> None:
        """Count one connected reader (an owner or guest stream); passes run for the stale view while one is."""
        with self._ingest:
            self._readers += 1

    def close_reader(self) -> None:
        """Release one reader's count when its connection ends."""
        with self._ingest:
            self._readers = max(0, self._readers - 1)
            if self._readers == 0:
                with self._pass_counts_lock:
                    self._pending_writes.clear()  # a write whose desk closed is not timed (#2667)

    def need_view(self, wait: float | None = None, *, owner: bool = False) -> bool:
        """Return once the published view covers every write stored before this call (ADR-console-126).

        A stale view asks for a pass, which runs though no reader is connected; the wait holds no lock and ends on
        the `_drawn` mark of that pass (or a close), so the page a caller reads is drawn from every stored change.
        The wait is always bounded, by `wait` seconds or else `view_wait`: when the bound passes it writes
        `console: view_wait_expired <seconds>` to stderr and returns False, and the pass goes on. A state read is then
        answered from the published view rather than outlast its caller's timeout.

        The `owner` form (the owner's `GET /api/state` and the owner stream's first frame, #2818, ADR-console-143) still asks for the pass but
        returns at once when `_drawn` reaches `_owner_marked`: the owner's served bytes draw every write after it between passes (a question's
        accept and its progress reports, `_draw_question_live`), so for those writes the overlay is the drawing. The guest read keeps `_marked`.
        """
        wait = self.view_wait if wait is None else wait
        if self._stale is None and self._drawn >= self._marked:
            return True  # nothing is undrawn: answered without `_ingest`, so a writer that holds it is not waited for
        with self._ingest:
            if self._stale is not None:
                self._page_asked = True
            target = self._owner_marked if owner else self._marked
            if self._drawn >= target:
                return True
        with self._published:
            drawn = self._published.wait_for(lambda: self._drawn >= target or self._closing, wait)
        if not drawn:
            print(f"console: view_wait_expired {wait:g}", file=sys.stderr)
        return drawn

    def _build_first_view(self) -> None:
        """Build the first view on this thread, so no request is answered an empty one (ADR-console-125).

        The setup's marks hand no pass to the dispatch seam; this runs the one pass they are due, and a failing
        derive stops the start as the synchronous rebuild did.
        """
        with self._ingest:
            self._starting = False
            claimed = self._stale is not None and not self._rebuilding
            self._rebuilding = self._rebuilding or claimed
        if claimed:
            self._run_passes()

    def _on_rebuild_thread(self, job: Callable[[], None]) -> None:
        """The production `rebuild_dispatch`: one daemon thread runs the passes; after the stop `job` runs on the caller."""
        worker = threading.Thread(target=job, name=REBUILD_THREAD, daemon=True)
        with self._rebuild_start:
            # Started and listed under the lock `close` takes after the stop, so it joins every thread started.
            if not self._stop.is_set():
                try:
                    worker.start()
                except RuntimeError:
                    pass  # no thread to start: the pass runs here, as `close` stops its servers without one
                else:
                    self._rebuild_thread = worker
                    return
        try:
            job()
        except Exception as error:
            # The writer that released the lock is answered: its write is stored, the next mark retries the pass, and
            # a reservation it holds (a run's `_registering`) is dispatched, never left for `close` to wait on (#1330).
            print(f"console: rebuild_failed {type(error).__name__}", file=sys.stderr)

    def _wait_for_interval(self) -> None:
        """Wait out the rest of the interval since the last pass ended, unless it has passed or the stop is set."""
        if self._rebuild_interval <= 0:
            return
        last = self._last_pass_end
        if last is not None and not self._stop.is_set():
            remaining = self._rebuild_interval - (self._monotonic() - last)
            if remaining > 0:
                self._rebuild_wait(remaining)

    def _run_passes(self) -> None:
        """Run passes until no stale mark is left; the end of the last one clears the pending flag (ADR-console-125).

        A pass that fails while a write has marked the view stale again hands that mark on: the failure is
        written once as `console: rebuild_failed <error>` and the next pass follows at the rebuild interval, so
        a persistent error retries once per interval and never spins, and no waiter is left on a pass nothing
        runs. A pass that fails with no mark left ends the thread with the error, the next mark retrying it.
        """
        done = False  # the pending flag is cleared, under `_ingest`, by the same step that decides to stop
        try:
            while True:
                self._wait_for_interval()
                try:
                    try:
                        self._rebuild_pass()
                    finally:
                        self._last_pass_end = self._monotonic()  # drawn, skipped or failed (ADR-console-126)
                except Exception as error:
                    with self._ingest:
                        if not self._wanted():
                            self._rebuilding = False
                            done = True
                    if done:
                        raise
                    print(f"console: rebuild_failed {type(error).__name__}", file=sys.stderr)
                    continue
                with self._ingest:
                    if not self._wanted():
                        self._rebuilding = False
                        done = True
                        return
        except BaseException:
            if not done:
                with self._ingest:
                    self._rebuilding = False
            raise

    def _rebuild_pass(self) -> None:
        """One pass, run as an `inside` frame of `cpu_meter` (#2723): a part it runs inline in (a poll step, a door's request) leaves
        its seconds out of its own, and they are counted in no part. See `_run_pass`."""
        with self.cpu_meter.part("inside", cpu_parts.INSIDE):
            self._run_pass()

    def _run_pass(self) -> None:
        """One pass: plan under `_ingest`, derive and encode outside it, publish under `_published`.

        The plan clears the stale mark and records the writes it covers. A pass that is not forced is skipped
        (no derive, no encode, no version bump, no count) when the arguments of its `derive_view` calls equal the last rebuild's.
        Before `_due_ms` its one plan is made at the real clock and its key compared with the last rebuild's, which ends the pass with no draw and no run (#2794);
        from `_due_ms` a flip may have changed the key at the real clock alone, so the key at the last rebuild's clock is compared first. A pass records a signature and a key
        of one plan (#2805): the signature it pins is the one read before that plan (a skip pins it as read, a drawing takes only the account numbers the plan kept from the plan), never one read after it, so an
        input written outside `_ingest` while the pass ran is compared as a change by the next pass and is never recorded as held by a key that lacks it. A pass counts under the cause that first marked it
        (`due` when forced), and one over `request_timing.SLOW_REBUILD_SECONDS` writes
        `console: slow_rebuild <cause> <seconds>`. The derive runs outside `_ingest` from the key's unpickled bytes, or
        from a deep copy of the plan's derive arguments when the key cannot be pickled (ADR-console-126).
        """
        started = covered = reason = None
        entered = self.thread_cpu_clock()
        try:
            with self._ingest, self._planning() as derived_cpu:
                first, guests, forced = self._stale
                self._stale = None
                self._page_asked = False
                covered = self._marked
                cause = "due" if forced else first
                last = self._last_rebuild
                with self._planned("signature"):
                    signature = self._input_signature(guests)
                if not forced and last is not None:
                    with self._planned("compare"):
                        unchanged = self._last_signature is not None and _same_signature(self._last_signature, signature)
                    if unchanged:
                        if self._verify_signature:
                            with self._planned("compare"):
                                self._check_signature(guests, last)
                        with self._planned("compare"):
                            by_capacity, by_last_listed = (not _same_member(self._last_signature[at], signature[at]) for at in (CAPACITY_AT, LAST_LISTED_AT))
                        if by_capacity or by_last_listed:
                            self._count_quiet(by_capacity, by_last_listed)
                            with self._planned("copy"):
                                self._last_signature = self._repin_quiet(signature)  # the next reading is compared with this one (#2701)
                        self._count_skipped()
                        self._pass_tally.end("signature")  # ended at the unchanged signature (#2778)
                        with self._published:
                            self._settle_question_live(covered)
                            self._drawn = covered
                            self._published.notify_all()
                        self._resolve_writes(covered)
                        return
                real = self._real_clock()
                compares = not forced and last is not None
                once = compares and last[1] <= real and self._due_ms is not None and int(real * 1000) < self._due_ms  # no clock-held input has flipped since the last drawing
                if compares and not once:  # a flip may have changed the key at the real clock alone: the key at the last drawing's clock decides, as before (#2794)
                    with self._planned("plan"):
                        key = self._plan(guests, last[1], key="first").key
                    with self._planned("compare"):
                        same = key is not None and hashlib.sha256(key).digest() == last[0]
                    if same:
                        self._end_skipped(signature, covered, "first_key")  # ended at the same key (#2778)
                        return
                    real = self._real_clock()  # the first plan and its hash took time: the draw's plan reads the clock after them
                reason = self._pass_reason(signature)
                started = time.monotonic()
                with self._planned("plan"):
                    plan = self._plan(guests, real, key="second")
                if once:
                    with self._planned("compare"):
                        digest = hashlib.sha256(plan.key).digest() if plan.key is not None else None
                    plan = dataclasses.replace(plan, digest=digest)
                    if digest == last[0]:  # the one plan's key is the last drawing's: nothing to draw, and the pass is not a run or timed (#2794)
                        started = reason = None
                        self._last_rebuild = (digest, real)  # the pinned signature's key is the last drawing's at this clock, not the last drawing's own
                        self._end_skipped(signature, covered)
                        return
                self._keep_numbers(plan)
                with self._planned("copy"):
                    pinned = self._pin_signature(self._plan_signature(signature, plan))  # the numbers the plan kept are inputs too
                tailnet, epoch = self._tailnet_addresses, self._guest_epoch
                derived = snapshot = None
                if plan.key is None:  # unpicklable: a deep copy under the lock stands in for the key's snapshot
                    try:
                        with self._planned("copy"):
                            snapshot = copy.deepcopy((plan.owner, plan.guests))
                    except Exception as error:
                        self._warn_once("rebuild_copy", f"console: rebuild_copy_unavailable {type(error).__name__}: {error}")
                        before = self.thread_cpu_clock()
                        derived = self._derive(plan.owner, plan.guests, guests)  # neither works: derive under the lock
                        derived_cpu[0] += self.thread_cpu_clock() - before  # drawn and written, not planned
            if derived is None:
                if snapshot is None:  # the key leaves the clock out: the plan's own `now_ms` goes back into each derive's arguments
                    _, owner, members = pickle.loads(plan.key)
                    now_ms = plan.owner["now_ms"]
                    owner["now_ms"] = now_ms
                    members = [(login, {**inputs, "now_ms": now_ms}, *rest) for login, inputs, *rest in members]
                else:
                    owner, members = snapshot
                derived = self._derive(owner, members, guests)
            due_ms, due_term = _earliest_term(  # the plan's and the views' earliest flip, a numbers write's retry and the floor
                ("clock", _earliest(plan.due_ms, derived[3])), ("retry", self._numbers_retry_ms),
                ("floor", int(plan.at * 1000) + FULL_PASS_FLOOR_SECONDS * 1000))
            plan = dataclasses.replace(plan, due_ms=due_ms, due_term=due_term)
            self._publish_derived(plan, derived[:3], tailnet, epoch, guests, covered, pinned)
            self._count_drew()  # went on to the second key (forced, no last rebuild, or a changed key) and published (#2778)
        except BaseException:
            if covered is not None:
                self._abandon_pass(guests, covered)
            raise
        finally:
            self._add_cpu(inside=self.thread_cpu_clock() - entered)
            if started is not None:
                self._count_run(reason)
                seconds = time.monotonic() - started
                tally = self._rebuild_tally.setdefault(cause, [0, 0.0])
                tally[0] += 1
                tally[1] += seconds
                if seconds > request_timing.SLOW_REBUILD_SECONDS:
                    print(request_timing.slow_rebuild_line(cause, seconds), file=sys.stderr)

    def _planned(self, step: str):
        """The part of `step` (`signature`, `compare`, `plan` or `copy`) in the hourly parts line's plan group (#2723): a context timing the
        planning step it wraps on `cpu_meter`, its seconds taken from the part it runs inside."""
        return self.cpu_meter.part("plan", step)

    @contextlib.contextmanager
    def _planning(self):
        """Time the planning block of a pass on this thread's processor clock and add it to the hour's plan (#2712).

        Yields a one-item list the block adds to the processor seconds of a derive it ran under the lock, which are drawing
        and writing out, not planning, and are left out of the plan. It opens the pass's `PlanTally` (`_pass_tally`, under `_ingest`,
        which `_plan` fills when given a `key` and `_run_pass` ends with the pass's ending: `signature` or `first_key`; `drew` is counted in the hour once the pass has published) and commits it with the plan figure, in one `_add_cpu` step (#2778)."""
        derived_cpu = [0.0]
        tally = self._pass_tally = request_timing.PlanTally()
        began = self.thread_cpu_clock()
        try:
            yield derived_cpu
        finally:
            self._pass_tally = None
            self._add_cpu(plan=self.thread_cpu_clock() - began - derived_cpu[0], tally=tally)

    def _add_cpu(self, inside: float = 0.0, plan: float = 0.0, draw: float = 0.0, write: float = 0.0,
                 parts: "cpu_parts.Batch | None" = None, tally: "request_timing.PlanTally | None" = None) -> None:
        """Add processor seconds to the hour's totals for the hourly line (#2712), the `parts` batch that makes up the drawing's (#2723)
        and the pass's plan `tally` (#2778)."""
        with self._pass_counts_lock:
            if parts is not None:
                self.cpu_meter.commit(parts)
            if tally is not None:
                self._plan_hour.merge(tally)
            self._cpu_inside += inside
            self._start.add_pass(inside)  # the start line's `first_view` and `passes` (#2728)
            self._cpu_plan += plan
            self._cpu_draw += draw
            self._cpu_write += write

    def note_state_read(self, seconds: float, at_bound: bool) -> None:
        """Count one answered state read for the hourly line (#2712): its processor `seconds` on the handler's thread clock, from
        the start of the request, and whether the pass it waited for had not drawn when `state_wait` passed."""
        with self._pass_counts_lock:
            self._state_reads += 1
            self._state_reads_at_bound += at_bound
            self._state_read_cpu += seconds
        self._start.mark("state_read")  # outside the lock: it may read the process's memory (#2728)

    def _count_drew(self) -> None:
        """Count one pass for the hourly plan line as drew (#2778): in the hour its publication ends in, and not for a pass that failed."""
        with self._pass_counts_lock:
            self._plan_hour.end("drew")

    def _count_skipped(self) -> None:
        """Count one pass for the hourly line as skipped: drawn with no derive."""
        with self._pass_counts_lock:
            self._passes_skipped += 1

    def _count_quiet(self, by_capacity: bool, by_last_listed: bool) -> None:
        """Count a quiet skip (#2701) under what would have asked for it alone: `capacity`, `last_listed`, or `both` when each
        differed raw and so neither asked alone. Every other member is equal here, so the skip is counted under one of the three."""
        with self._pass_counts_lock:
            self._quiet_reasons["both" if by_capacity and by_last_listed else "capacity" if by_capacity else "last_listed"] += 1

    def _count_run(self, reason: str) -> None:
        """Count one pass for the hourly line as run (planned and derived, published or failed), under the name of what asked for it."""
        with self._pass_counts_lock:
            self._passes_run += 1
            self._pass_reasons[reason] += 1

    def _pass_reason(self, signature: tuple) -> str:
        """The name a pass that plans is counted under (#2667): `first`, `unkeyed`, the first member of `signature` that differs
        from the last pass's, else the term the forced mark carries. Clears that term; `_ingest` held."""
        forced_by, self._forced_by = self._forced_by, None
        if not self._planned_once:
            self._planned_once = True
            return "first"
        if self._last_signature is None:
            return "unkeyed"
        for name, pinned, current in zip(SIGNATURE_NAMES, self._last_signature, signature):
            if not _same_quiet(name, pinned, current, self._last_signature[SIGNINS_AT]):
                return name
        return forced_by or "floor"

    def note_write_answered(self, mark: int | None, sent: float) -> None:
        """A write to the desk was answered at `sent` on the request clock; `mark` is the write mark it made, or None (#2667).

        A pass that already drew or skipped past `mark` makes the time 0; otherwise the write is kept until one does
        (`_resolve_writes`) or the last reader leaves (`close_reader`)."""
        if mark is None:
            return
        with self._pass_counts_lock:
            if self._readers == 0:  # the last reader left before the answer: `close_reader` has cleared, and this one is not timed
                return
            if mark <= self._writes_resolved:
                self._write_seconds.append(0.0)
            else:
                self._pending_writes.append((mark, sent))

    def _resolve_writes(self, covered: int) -> None:
        """A pass drew or skipped every write up to `covered`: end the time of each pending one at the request clock now (#2667)."""
        now = self.request_clock()
        with self._pass_counts_lock:
            self._writes_resolved = max(self._writes_resolved, covered)
            for mark, sent in self._pending_writes:
                if mark <= covered:
                    self._write_seconds.append(now - sent)
            self._pending_writes = [(mark, sent) for mark, sent in self._pending_writes if mark > covered]

    def poll_pass_counts(self) -> None:
        """Write one `console: passes <hour> skipped <n> run <n> by <name>=<n>,... quiet capacity=<n> last_listed=<n> both=<n> writes <n> median <s> worst <s> peer unreadable=<n> not_found=<n> other_user=<n> rescued=<n> held <bytes> cpu process=<s> inside=<s> plan=<s> draw=<s> write=<s> rest=<s> reads=<n> at_bound=<n> read_cpu=<s>` line to stderr when the UTC hour the counts began in has ended, then reset them.

        The first line after a start covers the partial hour from the start (#2647). The quiet counts reset with the others: each
        member's is the passes it would have asked for alone, `both` the shared ones, and the three add up to the passes saved (#2701).
        The `cpu` seconds follow `held` (#2712): `process` is the process's processor time (`process_cpu_clock`) since the counts began,
        `inside` the processor time of the threads that ran passes while they ran one (`thread_cpu_clock`, skipped, run or failed),
        split into `plan` (the `_ingest` block, less a derive run under it), `draw` (`derive_view`, the guest `scrub`, `mark_steer`
        and `picture_ids`), `write` (`encode_view`) and `rest`, the unattributed remainder. The totals and the process baseline reset
        with the other counts. The state reads follow (#2712): `reads` answered, `at_bound` of them at the `state_wait` bound, and
        `read_cpu`, the handler threads' processor seconds in them (`note_state_read`), reset too.

        A second line follows it from the same values (#2723), `console: passes_cpu <hour> draw <part>=<s>,...,rest=<s> plan <step>=<s>,...,rest=<s> outside <part>=<s>,...,rest=<s>
        meter <s> timings <n>`: `cpu_meter.take()` is called once, in the same block, so its parts cover the hour the counts do. `outside` is the process seconds less
        `inside`, split by the parts the threads charge themselves (`_outside`: the poll round's steps, the loops, the doors, `peer`). Each group lists its
        parts largest first and ties by name, then its `rest`, the first line's figure less the parts, and reads `-` with none and a zero figure (its `rest` alone with seconds left); `meter` and
        `timings` are the measuring's own cost and count (`request_timing.pass_parts_line`).

        A third line follows (#2778), `console: plan_cpu <hour> gather=<s> pack=<s> first=<s>/<n> second=<s>/<n> drew=<n> first_key=<n> signature=<n> meter <s> timings <n>`
        (`request_timing.plan_cpu_line`): the hour's `PlanTally`, taken and cleared in the same block. `gather` and `pack` are the processor
        seconds of `_plan`'s two halves, read directly beside `cpu_meter` so the second line is unchanged.
        `drew`, `first_key` and `signature` count the passes by ending: one that went on to draw, one that ended at the same key at the last drawing's clock (only a pass
        past `_due_ms`, so 0 in a clean hour), and one that ended at the unchanged signature. A pass before `_due_ms` whose one plan, at the real clock, has the last drawing's key ends without drawing and is counted under no ending (#2794).
        """
        hour = int(self._real_clock() // 3600)
        with self._pass_counts_lock:
            if hour == self._passes_hour:
                return
        with self._ingest:  # taken before `_pass_counts_lock`, as `close_reader` does
            held = self._held_bytes()
        with self._pass_counts_lock:
            if hour == self._passes_hour:
                return
            process = self.process_cpu_clock()
            spent = process - self._process_cpu_base
            line = request_timing.pass_counts_line(self._passes_hour, self._passes_skipped, self._passes_run, self._pass_reasons,
                                                     self._quiet_reasons, self._write_seconds, self._peer_counts, held,
                                                     spent, self._cpu_inside, self._cpu_plan,
                                                     self._cpu_draw, self._cpu_write, self._state_reads,
                                                     self._state_reads_at_bound, self._state_read_cpu)
            taken = self.cpu_meter.take()  # the same hour as the counts above: both are cleared under this lock
            parts_line = request_timing.pass_parts_line(
                self._passes_hour, taken.totals.get("draw", {}), self._cpu_draw, taken.totals.get("plan", {}), self._cpu_plan,
                taken.totals.get("outside", {}), spent - self._cpu_inside, taken.cost, taken.count)
            plan_line = request_timing.plan_cpu_line(self._passes_hour, self._plan_hour)
            self._plan_hour = request_timing.PlanTally()
            self._passes_hour, self._passes_skipped, self._passes_run = hour, 0, 0
            self._cpu_inside = self._cpu_plan = self._cpu_draw = self._cpu_write = 0.0
            self._process_cpu_base = process
            self._state_reads = self._state_reads_at_bound = 0
            self._state_read_cpu = 0.0
            self._pass_reasons.clear()
            self._quiet_reasons.clear()
            self._write_seconds = []
            self._peer_counts.clear()
        print(line, file=sys.stderr)
        print(parts_line, file=sys.stderr)
        print(plan_line, file=sys.stderr)

    def _held_bytes(self) -> int:
        """The bytes the last pass's pinned signature holds of its own (#2667): the deep size of each member that is not the live
        object, leaving out every object reachable from the live `VIEW_INPUTS` values and counting each object once. `_ingest` held."""
        if self._last_signature is None:
            return 0
        seen: set[int] = set()
        skipped = (type, types.ModuleType, types.FunctionType, types.BuiltinFunctionType)

        def walk(roots: list, size: bool) -> int:
            total, pending = 0, list(roots)
            while pending:
                item = pending.pop()
                if id(item) in seen or isinstance(item, skipped):
                    continue
                seen.add(id(item))
                if size:
                    total += sys.getsizeof(item)
                pending.extend(gc.get_referents(item))
            return total

        live = [getattr(self, name) for name in VIEW_INPUTS]
        held = [member for member, current in zip(self._last_signature[2:], live) if member is not current]
        walk(live, False)
        return walk(held, True)

    def _input_signature(self, guests: bool) -> tuple:
        """The inputs a pass derives from, read before anything is planned: `guests`, whether a guest server stands, and
        each of `VIEW_INPUTS` as it is now. The clock is not one of them. `_ingest` held; nothing is read from disk (ADR-console-130)."""
        return (guests, self._guest_server is not None, *(getattr(self, name) for name in VIEW_INPUTS))

    @staticmethod
    def _plan_signature(signature: tuple, plan: "_RebuildPlan") -> tuple:
        """The signature a drawing records (#2805): the one read before the plan, with the numbers `_keep_numbers` set taken from `plan.numbers` (none: as read).
        No second read, so a write outside `_ingest` after the plan is compared as a change by the next pass, not recorded as held by the key."""
        moved = list(signature)
        for at, kept in zip(NUMBERS_AT, plan.numbers or ()):
            moved[at] = kept
        return tuple(moved)

    @staticmethod
    def _pin_signature(signature: tuple) -> tuple:
        """`signature` as a later pass compares against it: the objects themselves, and a copy of each input changed in place."""
        return (*signature[:2], *(_pinned(name, value) for name, value in zip(VIEW_INPUTS, signature[2:])))

    def _repin_quiet(self, signature: tuple) -> tuple:
        """The last signature with its `QUIET_PROJECTIONS` members (`_capacity`, `_last_listed`) pinned from `signature`: every
        other member is equal to the one pinned, so a quiet skip moves only these two."""
        moved = list(self._last_signature)
        for at in QUIET_AT:
            moved[at] = _pinned("_" + SIGNATURE_NAMES[at], signature[at])
        return tuple(moved)

    def _end_skipped(self, signature: tuple, covered: int, ending: str | None = None) -> None:
        """End a pass whose key is the last drawing's: pin `signature`, count it skipped (and under `ending` when given), and let the writes it covers be drawn."""
        with self._planned("copy"):
            self._last_signature = self._pin_signature(signature)
        self._count_skipped()
        if ending is not None:
            self._pass_tally.end(ending)
        with self._published:
            self._settle_question_live(covered)
            self._drawn = covered
            self._published.notify_all()
        self._resolve_writes(covered)

    def _settle_question_live(self, covered: int) -> None:
        """A pass that is skipped as its inputs are the last drawing's draws the writes it covers in that drawing: drop their members; `_published` held.

        The base is then the pass's drawing of those inputs, so the member whose write the pass covers is served no longer and the
        served bytes are the base's (ADR-console-143). A pass that failed drops none: its base does not draw the write.
        """
        kept = {pid: held for pid, held in self._question_live.items() if held[1] > covered}
        if len(kept) == len(self._question_live):
            return
        self._question_live = kept
        view = _spliced(self._view_base, kept)
        if view != self._view:
            self._view = view
            self._version += 1

    def _check_signature(self, guests: bool, last: tuple[bytes, float]) -> None:
        """`verify_signature`: a signature that says nothing changed must agree with the full key at the last rebuild's clock."""
        live = self._capacity, self._last_listed
        self._capacity, self._last_listed = self._drawn_capacity, self._drawn_last_listed  # the quiet members are the drawn pass's: the key holds them (#2701)
        try:
            with self._planned("plan"):
                key = self._plan(guests, last[1], key="first").key
        finally:
            self._capacity, self._last_listed = live
        if key is not None and hashlib.sha256(key).digest() != last[0] and not self._same_values(key):
            line = "console: signature_missed an input changed that VIEW_INPUTS does not see (changed in place?)"
            self.signature_misses.append(line)
            raise SignatureMissed(line)

    def _same_values(self, key: bytes) -> bool:
        """Whether `key` unpickles to values equal to the last drawn key's: equal values pickle to unequal bytes when one
        object stands in two places in one key and an equal copy in the other, which is no change in an input."""
        kept = self._verify_key
        return kept is not None and pickle.loads(key) == pickle.loads(kept)

    def _abandon_pass(self, guests: bool, covered: int) -> None:
        """A pass that failed after its plan counts its writes drawn, so nothing waits on it, and has the view retried.

        The view stays the last published one. A write that marked the view stale during the pass is the retry:
        its mark takes the guests the failed pass was to derive and is forced, and `_run_passes` runs it at the
        rebuild interval. With no such mark the next write, hook or poll round retries it the same way; nothing
        is marked here, since a mark made by the failing thread would retry without end. A waiter for `_drawn`
        (the registration cancel) is released by the end of the pass that was due to cover its mark, drawn or
        failed, and answers from the view it has; one whose mark a later pass is due to cover waits for that one.
        """
        with self._ingest:
            if self._stale is None:
                self._failed_guests = guests or bool(self._failed_guests)
            else:
                self._stale[1] = self._stale[1] or guests
                self._stale[2] = True
                self._forced_by = "retry"
            retry = self._retry_instant()  # the poll round that finds it marks the retry (ADR-console-131)
            if self._due_ms is None or retry < self._due_ms or (retry == self._due_ms and self._due_term != "clock"):
                self._due_ms, self._due_term = retry, "retry"
        with self._published:
            self._drawn = max(self._drawn, covered)
            self._published.notify_all()

    def _retry_instant(self) -> int:
        """The instant, in milliseconds, one `session_poll_seconds` after now: where a failed pass or an unwritten numbers write is tried again."""
        return int(self._real_clock() * 1000) + int(self._session_poll_seconds * 1000)

    def _keep_numbers(self, plan: "_RebuildPlan") -> None:
        """Keep the plan's account numbers and write them when they differ from the last written; `_ingest` held.

        The numbers are kept in `account-numbers.json` beside the event log, written when they change,
        and a failed write keeps them in memory and is retried on every rebuild while they differ from
        the last numbers written (ADR-console-086). A view that lists no profile before the profiles are
        first read leaves them as they are, so a restart does not forget them; once they are read, an
        empty list is a confirmed empty pool and ends the numbering, but a failed read of the profiles
        directory is not a list (`_scan_profiles`) and leaves them as they are. The number of a
        removed profile that a sprint still runs on is kept for that sprint, with the address the
        profile had, while a profile still on that address holds the number, so the sprint keeps
        its account label and a number given to another account never labels it; when none does,
        or none had, the sprint is kept detached (a None number) so a profile name recreated for
        another account never labels it. It is kept in
        `account-numbers.json` too, so a restart keeps the label, and by sprint, so a profile name
        given to another account later does not move it, with the profile the sprint's manager was on,
        so it ends when the manager runs on another profile (a takeover): the sprint is then labelled
        by the account of the profile it runs on. A write that fails and a profiles directory
        that cannot be listed are each named once on stderr until the next good one (`numbers_unwritten`,
        `profiles_unlistable`).
        """
        if plan.numbers is not None:
            self._account_numbers, self._numbers_established, self._retired_numbers = plan.numbers
        self._numbers_retry_ms = None
        if (self._account_numbers, self._retired_numbers) != self._numbers_saved:
            try:
                guest.write_numbers(self._numbers_path, self._account_numbers,
                                    self._retired_numbers)
            except OSError as error:
                self._numbers_retry_ms = self._retry_instant()  # a pass plans again one poll period on, with no write (ADR-console-131)
                self._warn_once(
                    "numbers", f"console: numbers_unwritten {type(error).__name__}: {error}")
            else:
                self._numbers_saved = (dict(self._account_numbers), dict(self._retired_numbers))
                self._unreadable.discard("numbers")

    def _derive(self, owner: dict, members: list, guests: bool) -> tuple[bytes, dict, dict, int | None]:
        """The owner's encoded view, and the guests' encoded views and picture ids when `guests`, then the earliest
        instant a clock comparison of any of those derives next flips (None when none named one, #2590).

        A guest view is derived from the clock (a sprint's age text), so recomputing it for a
        guest-port reading would change a guest's bytes: the cached guest views are kept.
        """
        clock = self.thread_cpu_clock
        draw = write = 0.0  # the processor seconds of this thread spent in the derives and in the encodes (#2712)
        views: dict[str, bytes] = {}
        seen_pictures: dict[str, frozenset[str]] = {}
        meter = self.cpu_meter
        held = None
        try:
            with clock_due.collecting() as due, cpu_parts.active(meter) as held:  # `derive_view` laps its sections to `held` (#2723)
                began = clock()
                try:
                    with hours_keep.keeping(self._hours_keep):  # the owner's only: a guest's view carries no ledger, so no host time
                        derived = derive_view(**owner)
                finally:
                    drawn = clock()
                    draw = drawn - began  # counted before the encode, so one that raises leaves no drawing's parts without it
                view = encode_view(derived)
                written = clock()
                write = written - drawn
                if guests:
                    for login, kwargs, pool, running, own, started, steered in members:
                        began = clock()
                        try:
                            derived = derive_view(**kwargs)
                            with meter.part("draw", "guest"):
                                derived = guest.mark_steer(guest.scrub(derived, pool, running, own_signin=own), login, started, steered)
                        finally:
                            drawn = clock()
                            draw += drawn - began
                        views[login] = encode_view(derived)
                        written = clock()
                        write += written - drawn
                        try:
                            with meter.part("draw", "guest"):
                                seen_pictures[login] = guest.picture_ids(derived)
                        finally:
                            draw += clock() - written
        finally:
            self._add_cpu(draw=draw, write=write, parts=held)  # the parts and their total reach the hour together
        return view, views, seen_pictures, due.at_ms

    def _publish_derived(self, plan: "_RebuildPlan", derived: tuple[bytes, dict, dict], tailnet: frozenset,
                         epoch: int, guests: bool, covered: int, signature: tuple | None = None) -> None:
        """Publish the derived views under `_published`, mark the writes up to `covered` drawn and remember the plan's key."""
        base, views, seen_pictures = derived
        with self._published:
            self._view_at = plan.at
            before_version = self._version
            # The pass's bytes are the base; a member of the overlay whose write the pass covers is drawn in them and drops out (ADR-console-143).
            self._view_base = base
            self._question_live = {pid: held for pid, held in self._question_live.items() if held[1] > covered}
            view = _spliced(base, self._question_live)
            if not guests:
                if view != self._view:
                    self._version += 1
                self._view = view
            elif epoch != self._guest_epoch:
                # a revocation landed since the plan: its snapshot stands and the pass it marked derives the next
                if view != self._view:
                    self._version += 1
                self._view = view
            else:
                before = self._guest
                revoked = before.revoked + (
                    before.policy.name != plan.name or (before.policy.access.shared and not plan.access.shared))
                if view != self._view or views != before.views or revoked != before.revoked:
                    self._version += 1
                self._view = view
                self._guest = guest.Snapshot(
                    guest.Policy(plan.access, plan.name, tailnet), views, seen_pictures, revoked, epoch)
                self._guest_view_at = plan.at
            self._track_evidence_card(plan.evidence_key)
            self._drawn = covered
            self._published.notify_all()
        if self._version != before_version:
            self._start.mark("view")  # the first bump of the version, outside `_published` (#2728)
        self._resolve_writes(covered)
        self._last_rebuild = (plan.digest or hashlib.sha256(plan.key).digest(), plan.at) if plan.key is not None else None
        self._last_signature = signature if plan.key is not None else None
        drawn = plan.key is not None and signature is not None
        self._drawn_capacity = signature[CAPACITY_AT] if drawn else None
        self._drawn_last_listed = signature[LAST_LISTED_AT] if drawn else None
        if self._verify_signature:
            self._verify_key = plan.key
        self._due_ms, self._due_term = plan.due_ms, plan.due_term  # replaced by each pass that plans (ADR-console-131)

    def _narrow_guest_snapshot(self) -> None:
        """Admit guests under the current access and name now, keeping the views of the logins whose projects are unchanged; `_ingest` held.

        A revocation is answered before the rebuild that derives the new snapshot has run (ADR-console-125), so
        the snapshot a guest request reads is narrowed in the write itself, as the synchronous rebuild did. A
        login whose projects changed is served no view until the rebuild publishes its new one, and an open
        stream is woken to readmit.
        """
        with self._published:
            before = self._guest
            access, name = self._access, self._tailnet_name
            kept = {login for login in before.views
                    if before.policy.access.colleagues.get(login) == access.colleagues.get(login)}
            revoked = before.revoked + (
                before.policy.name != name or (before.policy.access.shared and not access.shared))
            self._guest = guest.Snapshot(
                guest.Policy(access, name, before.policy.addresses),
                {login: before.views[login] for login in kept},
                {login: ids for login, ids in before.pictures.items() if login in kept},
                revoked, self._guest_epoch)
            self._version += 1
            self._published.notify_all()

    def _next_numbers(self, capacity: Mapping) -> tuple[dict, dict, dict]:
        """The account numbers, the profiles' established accounts and the retired numbers the capacity gives; nothing is kept."""
        numbers = guest.account_numbers(capacity, self._account_numbers, self._numbers_established)
        before = self._numbers_established
        established = {entry["profile"]: entry["account"] for entry in capacity["profiles"]
                       if entry["account"] is not None}
        managers = guest.running_managers(self._sprints)
        held = {sprint_id: entry for sprint_id, entry in self._retired_numbers.items()
                if managers.get(sprint_id) == entry[2]}
        gone = {**{sprint_id: (
                     (self._account_numbers[name], before[name], name)
                     if name in self._account_numbers and name in before else (None, "", name))
                   for sprint_id, name in managers.items()
                   if name not in numbers and sprint_id not in held},
                **held}
        retired = {
            sprint_id: (number, address, name) if number is not None and any(
                numbers[other] == number and now == address
                for other, now in established.items())
            else (None, address, name)
            for sprint_id, (number, address, name) in gone.items()}
        return numbers, established, retired

    def _plan(self, guests: bool, at: float, key: str | None = None) -> "_RebuildPlan":
        """Everything a rebuild derives from, read with the clock held at `at`; `_ingest` held, nothing is kept or written.

        `key` is the pickled argument set of the owner's and the guests' `derive_view` calls and what else
        the published bytes depend on (None when it cannot be pickled, which never equals another key).

        A `key` (`first` or `second`) names the plan's place in the pass; with a pass's tally open (`_planning`), the plan then reads
        the thread clock four times and records the processor seconds from entry to just before `_input_key` as `gather`, the
        `_input_key` call as `pack` and the reads' own cost as `meter` (#2778), and charges the two to the `key`: `second` is the plan at the real clock,
        the one plan of a pass before `_due_ms` (#2794), `first` the plan at the last redraw's clock that a pass from `_due_ms` makes to compare and `_check_signature` makes under `verify_signature` (off in production). Without a `key` nothing is read or recorded."""
        tally = self._pass_tally if key is not None else None
        clock = self.thread_cpu_clock
        entered = clock() if tally is not None else 0.0
        self._holding.at = at
        try:
            with clock_due.collecting() as due:
                inputs = self._view_inputs()
                numbers = None
                if inputs["capacity"]["profiles"] or self._profiles_read:
                    numbers = self._next_numbers(inputs["capacity"])
                account_numbers, _, retired = numbers or (
                    self._account_numbers, self._numbers_established, self._retired_numbers)
                latest = self._registration
                access = self._access
                name = self._tailnet_name
                owner = dict(inputs, engine_events=self._engine_events, engine_roots=self._engine_roots,
                             engine_earlier=self._engine_earlier, gone_sessions=self._gone_sessions, activity=self._worked, host=self._host_name,
                             sharing=guest.sharing_entry(
                                 access, name,
                                 guest.serve_state(access.shared, name, self._serve_status, self.guest_socket),
                                 self._guest_reading, self.guest_socket,
                                 other_device_seen=self._other_device_seen))
                found = self._adoptions.get(latest["plan_id"]) if latest is not None else None
                evidence_key = None
                if found is not None and found["step"] == "apply_failed" and found.get("evidence") is not None:
                    evidence_key = next((item["key"] for item in inputs["apply_items"]), None)
                members = []
                if guests and self._guest_server is not None and access.shared and name is not None:
                    tracker_starters = {}
                    for slot, record in self._inbox.items():
                        sprint = guest.tracker_sprint(self._sprints.values(), slot[0], record.item.get("issue"))
                        if sprint is not None and sprint.started_by is not None:
                            tracker_starters[slot] = sprint.started_by
                    owners = self._owners_now()
                    for login, projects in access.colleagues.items():
                        mine = {profile for profile, owner_login in owners.items() if owner_login == login}
                        started = frozenset(sprint_id for sprint_id, sprint in self._sprints.items()
                                            if sprint.started_by == login)
                        members.append((
                            login,
                            dict(guest.scoped(inputs, projects, started, login), activity=self._worked),
                            guest.pool_view(
                                inputs["capacity"], account_numbers, mine,
                                guest.own_tokens(account_numbers, self._bound_identities(), mine)),
                            guest.sprint_labels(
                                self._sprints, guest.profile_labels(account_numbers, mine),
                                guest.retired_labels(retired, account_numbers, mine)),
                            guest.own_signin(inputs["signin_runs"], owners, login),
                            started,
                            frozenset(slot for slot, starter in tracker_starters.items() if starter == login)))
                shared = (guests, evidence_key, access, name, self._tailnet_addresses, self._guest_epoch,
                          self._guest_server is not None)
                gathered = clock() if tally is not None else 0.0
                try:
                    pickled = _input_key((shared, _without_clock(owner), [(login, _without_clock(inputs), *rest) for login, inputs, *rest in members]))
                except Exception as error:
                    self._warn_once("rebuild_key", f"console: rebuild_key_unavailable {type(error).__name__}: {error}")
                    pickled = None
                packed = clock() if tally is not None else 0.0
                read = clock() if tally is not None else 0.0  # straight after `packed`: its distance is one read, and the build below is not the measuring
                plan = _RebuildPlan(at, numbers, owner, members, evidence_key, access, name, pickled, due.at_ms)
                if tally is not None:
                    tally.add_plan(key, gathered - entered, packed - gathered, read - packed, 4)
                return plan
        finally:
            self._holding.at = None

    def _track_evidence_card(self, evidence_key: str | None) -> None:
        """Remember the version at which the evidence card appeared (call under `_published`)."""
        if evidence_key is None:
            self._evidence_card = None
        elif self._evidence_card is None or self._evidence_card[0] != evidence_key:
            self._evidence_card = (evidence_key, self._version)

    def refresh(self) -> list[Event]:
        """Append the difference between the registry and the log, and publish."""
        with self._ingest:
            entries = register.read_fleet(self.registry)
            if entries is None:
                return []
            reserved = [entry for entry in entries if entry["project_id"] == project_question.ALL_PROJECTS]
            for entry in reserved:
                self._warn_once(f"reserved {entry['root']}", f"console: reserved_project_id {entry['root']}")
            self._reserved_roots = tuple(dict.fromkeys(entry["root"] for entry in reserved))
            entries = [entry for entry in entries if entry not in reserved]
            appended = self.log.append(registry_changes(self._states, entries))
            if appended:
                self._fold(appended)
                self._publish()
            return appended

    def _apply(self, appended: list[Event], *, cause: str = "write", drawn_by_overlay: bool = False) -> None:
        self._fold(appended)
        self._publish(cause=cause, drawn_by_overlay=drawn_by_overlay)

    def received_ms(self) -> int:
        """The time, in epoch milliseconds, a hook is received; taken before it is answered."""
        return int(self._clock() * 1000)

    def ingest_hook(self, body: bytes, received_ms: int | None = None) -> list[Event]:
        """Append the session event a hook's input document describes; ValueError if unreadable."""
        if received_ms is None:
            received_ms = self.received_ms()
        document = json.loads(body.decode("utf-8"))
        with self._ingest:
            if isinstance(document, dict):
                probed = document.get("session_id")
                if isinstance(probed, str) and self._probe_profile(probed) is not None:
                    return []
            entry = sessions.hook_entry(document, self._repo_of, received_ms)
            if entry is None:
                return []
            kind, payload = entry
            repo = payload["repo"]
            project = None if repo is None else project_for(repo, self._states)
            previous = self._sessions.get(payload["session_id"])
            rows = [(kind, project, payload)]
            if payload["event"] == "StopFailure" and payload.get("error") != "rate_limit":
                rows += self._lost_turn(payload["session_id"], payload.get("error"),
                                        None if previous is None else previous.turn_ms, received_ms)
            appended = self.log.append(rows)
            self._apply(appended, cause="hook")
            return appended

    def _lost_turn(self, session_id: str, error: str | None, since_ms: int | None, end_ms: int) -> list[tuple]:
        """Under the ingest lock: the `sprint.turn_lost` rows of the open sprints whose manager's turn ended early at `end_ms`.

        The turn began at `since_ms`, the session's previous turn end. No row is given when the session
        is no open sprint's manager session or the turn gave back no read message (ADR-console-116). The
        rows are appended in the same call as the hook's own, so a crash never keeps one without the other.
        """
        rows = []
        for sprint_id, sprint in self._sprints.items():
            if sprint.manager_session != session_id or sprint.stopped_at is not None:
                continue
            covers = sprints.lost_reads(sprint, since_ms, end_ms, self._last_send_ms(sprint))
            if covers:
                rows.append((SPRINT_TURN_LOST, sprint.project_id, {
                    "sprint_id": sprint_id, "covers": list(covers), "error": error or ""}))
        return rows

    def _last_send_ms(self, sprint: sprints.SprintState) -> int | None:
        """The time, in epoch milliseconds, of the sprint manager's latest send to the owner (#2398, ADR-console-116).

        A send is a message reply, the report, a question round's ask, a notice posted or the closing. A project
        question is the owner's, never the manager's, so it is no send. Under the ingest lock.
        """
        times = [message.reply_at for message in sprint.messages if message.reply_at is not None]
        times += [question.at for question in sprint.questions]
        times += [notice.at for notice in sprint.notices]
        times += [held.at for held in (sprint.report, sprint.closing) if held is not None]
        return max((_epoch_ms(at) for at in times), default=None)

    def ingest_reading(self, body: bytes) -> list[Event]:
        """Append the capacity rows a limit report describes; ValueError if it is not one.

        A reading equal to the profile's last one, apart from its time and session, is stored and folded but does not mark
        the view stale. Its new time changes `_capacity`, but the pass compares `_capacity` by its figures (`capacity.figures`),
        so no later mark asks for a pass for it either: the floor's pass draws the new time, within a minute plus one poll
        round (ADR-console-132, which reverses the rule of #2647 that the next poll round's mark draws it).
        """
        report = capacity.parse_report(json.loads(body.decode("utf-8")))
        with self._ingest:
            profile = self._probe_profile(report["session_id"])
            known = self._sessions.get(report["session_id"])
            if profile is None and known is not None:
                profile = known.profile
            if profile is None:
                profile = self._capacity.accounts.get(report["account"])
            if profile is None:
                print("console: reading_unattributed", file=sys.stderr)
                return []
            repeat = capacity.repeats(self._capacity.readings.get(profile), report)
            appended = self.log.append(capacity.report_entries(report, profile))
            if repeat:  # stored and folded, but the view is derived from what it already shows (#2537)
                self._fold(appended)
            else:
                self._apply(appended)
            return appended

    def record_look(self) -> list[Event]:
        """Append one `page.looked` event: the owner looked at the page."""
        with self._ingest:
            appended = self.log.append([(digest.LOOKED, None, {})])
            self._apply(appended)
            return appended

    def post_release_card(self, commit: str, version: str, sprint_id: str | None = None,
                          secret: str | None = None) -> tuple[int, str]:
        """The standing card of the pair as `(card, state)`, else a new open one; see the module docstring."""
        with self._ingest:
            if sprint_id is not None:
                self._manager_sprint(sprint_id, secret)
            standing = release_card.standing(
                release_card.live(self._release_cards, self._now()), commit, version)
            if standing is not None:
                return standing.card_id, standing.state
            (appended,) = self.log.append([release_card.posted_row(commit, version, sprint_id)])
            self._apply([appended])
            return appended.seq, release_card.OPEN

    def answer_release_card(self, card_id: int, answer: str) -> None:
        """Record the owner's answer to an open release card; see the module docstring."""
        with self._ingest:
            if (text := self._away_refusal()) is not None:
                raise release_card.Refused(text)
            found = release_card.live(self._release_cards, self._now()).get(card_id)
            if found is None or found.state != release_card.OPEN:
                raise release_card.Refused(release_card.NOT_OPEN)
            rows = [release_card.answered_row(card_id, answer)]
            sprint = self._sprints.get(found.sprint_id) if found.sprint_id is not None else None
            if sprint is not None and sprint.stopped_at is None and sprints.ended_at(sprint) is None:
                rows.append((SPRINT_MESSAGED, sprint.project_id, {
                    "sprint_id": sprint.sprint_id, "goal": sprint.goal,
                    "text": release_card.answer_text(found, answer)}))
            self._apply(self.log.append(rows))
            if len(rows) == 1:
                return
            away = self._manager_away(sprint.sprint_id)
            reserved = not away and self._reserve_nudge(sprint.sprint_id)
        self._wake_for_message(sprint.sprint_id, away, reserved)

    def _open_prompts(self) -> list[prompt_card.Prompt]:
        """The prompts a card is shown for now (the caller holds the ingest lock)."""
        return prompt_card.open_prompts(
            self._prompts, int(self._clock() * 1000), self._sprints, self._sessions,
            self._prompt_contact)

    def _held_prompt(self, sprint_id: str, secret: str, session_id: str,
                     prompt_id: int) -> prompt_card.Prompt:
        """The folded prompt of this sprint and session, else `sprints.Refused` (under the lock)."""
        self._manager_sprint(sprint_id, secret)
        prompt = self._prompts.get(prompt_id)
        if prompt is None or prompt.sprint_id != sprint_id or prompt.session_id != session_id:
            raise sprints.Refused(prompt_card.NOT_OPEN)
        return prompt

    def ask_prompt(self, sprint_id: str, secret: str, session_id: str, command: str,
                   description: str | None) -> tuple[int | None, str]:
        """Hold one prompt of the sprint's manager as a card; see the module docstring."""
        with request_timing.timed(self._ingest):
            sprint = self._manager_sprint(sprint_id, secret)
            if (refusal := prompt_card.ask_refusal(sprint, session_id, description)) is not None:
                return None, refusal
            (appended,) = self.log.append([prompt_card.asked_row(
                sprint.project_id, sprint_id, session_id, command, description)])
            self._prompt_contact[appended.seq] = int(self._clock() * 1000)
            self._apply([appended])
            return appended.seq, prompt_card.OPEN

    def prompt_secret(self, sprint_id: str, auth: str, signed: bytes) -> str:
        """The sprint's secret, when `auth` is the hook's HMAC under it of `signed` (the secret is never sent)."""
        with request_timing.timed(self._ingest):
            if sprint_id not in self._sprints:
                raise sprints.Refused(sprints.NOT_OPEN)
            expected = sprints.read_secret(self._sprint_secrets, sprint_id)
            if expected is None or not hmac.compare_digest(
                    prompt_card.request_auth(expected, signed).encode(), auth.encode()):
                raise sprints.SecretRefused(sprints.SECRET_REFUSED)
            return expected

    def prompt_state(self, sprint_id: str, secret: str, session_id: str, prompt_id: int) -> str:
        """The state of a held prompt as its hook's wait reads it; see the module docstring."""
        with request_timing.timed(self._ingest):
            prompt = self._held_prompt(sprint_id, secret, session_id, prompt_id)
            if prompt.state != prompt_card.OPEN:
                return prompt_card.wire_state(prompt)
            shown = any(open.prompt_id == prompt_id for open in self._open_prompts())
            self._prompt_contact[prompt_id] = int(self._clock() * 1000)
            if any(open.prompt_id == prompt_id for open in self._open_prompts()):
                if not shown:
                    self._publish()
                return prompt_card.OPEN
            self._apply(self.log.append([prompt_card.closed_row(prompt.project_id, prompt_id, "ended")]))
            return prompt_card.ENDED

    def close_prompt(self, sprint_id: str, secret: str, session_id: str, prompt_id: int) -> str:
        """The hook gives a prompt up: closed, unless the owner's answer was accepted first."""
        with request_timing.timed(self._ingest):
            prompt = self._held_prompt(sprint_id, secret, session_id, prompt_id)
            self._prompt_contact.pop(prompt_id, None)
            if prompt.state != prompt_card.OPEN:
                return prompt_card.wire_state(prompt)
            self._apply(self.log.append([prompt_card.closed_row(prompt.project_id, prompt_id, "expired")]))
            return prompt_card.CLOSED

    def answer_prompt(self, prompt_id: int, answer: str, *,
                      by: "guest.GuestActor | None" = None) -> None:
        """Record the owner's, or the starter's, answer to a prompt that is open now; see the module docstring."""
        with self._ingest:
            found = next((open for open in self._open_prompts() if open.prompt_id == prompt_id), None)
            if found is None:
                raise prompt_card.Refused(prompt_card.NOT_OPEN)
            self._guest_refusal(by, found.project_id)
            self._steered(by, found.project_id, found.sprint_id)
            self._apply(self.log.append([prompt_card.answered_row(
                found.project_id, prompt_id, answer, None if by is None else by.login)]))

    def defer_plan(self, plan_id: str) -> None:
        """Record `Not now` for the shown plan's apply card; see the module docstring."""
        with self._ingest:
            latest = self._registration
            if latest is None or latest["plan_id"] != plan_id:
                raise sprints.Refused(approve.DEFER_STALE)
            if not self._approval_view()[2]:
                raise sprints.Refused(approve.NOT_OFFERED)
            self._apply(self.log.append([approve.deferral_row(plan_id)]))

    def _tracker_steered(self, by: "guest.GuestActor | None", project_id: str, item: Mapping) -> None:
        """Under the ingest lock: for a guest, the check that they started the sprint the tracker item belongs to."""
        if by is not None:
            sprint = guest.tracker_sprint(self._sprints.values(), project_id, item.get("issue"))
            text = guest.steer_refusal(by.login, None if sprint is None else sprint.started_by)
            if text is not None:
                raise sprints.Refused(text)

    def answer(self, project_id: str, key: str, choices: list[int], *,
               by: "guest.GuestActor | None" = None) -> None:
        """Tick `choices` on the tracker and mark the item answered; see the module docstring."""
        slot = (project_id, key)
        with self._ingest:
            self._guest_refusal(by, project_id)
            record = self._inbox.get(slot) if project_id in self._states else None
            item = record.item if record is not None else None
            if (item is None or item["answered"] or item["reason"] != "decision"
                    or not item["questions"]):
                raise answer.Refused(answer.NOT_OPEN)
            questions = item["questions"]
            if (not isinstance(choices, list) or len(choices) != len(questions)
                    or any(isinstance(c, bool) or not isinstance(c, int) or not 0 <= c < len(q["options"])
                           for c, q in zip(choices, questions))):
                raise answer.Refused(answer.CHOOSE)
            self._tracker_steered(by, project_id, item)
            if slot in self._sending:
                raise answer.Refused(answer.SENDING)
            self._sending.add(slot)
        sent = False
        wrote = True
        try:
            def tick():
                nonlocal wrote
                # None, a double's return, is a write; only False says the comment already read these choices.
                wrote = self._tick(item["repo"], item["issue"], item["comment_id"], questions, choices) is not False

            answer.with_retries(tick, clock=self._monotonic, sleep=self._write_sleep,
                                on_retry=_retry_line(project_id, key))
            sent = True
        finally:
            with self._ingest:
                self._sending.discard(slot)
                if sent and not self._stop.is_set():
                    self._answer_generation += 1
                    self._mark_answered(slot, questions, choices, by if wrote else None)

    def answer_check(self, project_id: str, key: str, answer_word: str, version: str,
                     note: str | None = None, confirm: str | None = None, *,
                     by: "guest.GuestActor | None" = None,
                     member_of: Callable[[InboxRecord], bool] | None = None) -> None:
        """Answer one verification prompt through the owner path; see the module docstring.

        `member_of` (Accept all, #2276) is judged on the current record in the section that reserves the slot:
        False refuses `answer.CARD_CHANGED` before anything is sent."""
        slot = (project_id, key)
        with self._ingest:
            self._guest_refusal(by, project_id)
            record = self._inbox.get(slot) if project_id in self._states else None
            item = record.item if record is not None else None
            if item is None or item["answered"] or not item.get("answers", []):
                raise answer.Refused(answer.NOT_OPEN)
            if answer_word not in item["answers"]:
                raise answer.Refused(answer.NOT_AN_ANSWER)
            if answer_word == "approve" and (not item.get("confirm", "") or confirm != item["confirm"]):
                raise answer.Refused(answer.CONFIRM)
            self._tracker_steered(by, project_id, item)
            if member_of is not None and not member_of(record):
                raise answer.Refused(answer.CARD_CHANGED)
            if slot in self._sending:
                raise answer.Refused(answer.SENDING)
            self._sending.add(slot)
        sent = False
        try:
            def write():
                if item.get("kind") == inbox.REVIEW_KIND:
                    self._criterion_path(item["repo"], item["issue"], item["criterion"], answer_word,
                                         version=version, note=note)
                    return
                self._owner_path(item["repo"], item["issue"], item["comment_id"], answer_word,
                                 version=version, note=note, paid=bool(item.get("paid")))

            if answer_word == "note":
                write()
            else:
                answer.with_retries(write, clock=self._monotonic, sleep=self._write_sleep,
                                    on_retry=_retry_line(project_id, key))
            sent = True
        finally:
            with self._ingest:
                self._sending.discard(slot)
                if sent and answer_word not in verify_answer.OPEN_ANSWERS and not self._stop.is_set():
                    self._answer_generation += 1
                    self._mark_check_answered(slot, item["comment_id"], by)

    def accept_all(self, project_id: str, card: str, shown_digest: str, *,
                   by: "guest.GuestActor | None" = None) -> None:
        """Answer `passed` to every member of the daily card `card` addressed to the viewer; see `held_checks`.

        Under the ingest lock the card is derived again for the viewer from the current records, sprints and clock; it is
        refused `answer.CARD_CHANGED`, with nothing written, when the card is gone, none of its members is the viewer's
        or their digest is not `shown_digest`. Each member is then answered in card order through `answer_check`, which
        judges it again when it reserves the slot (still that version, eligible and addressed to the viewer); the tracker
        writes run outside the lock. The first refusal or failure stops the rest, and earlier answers stay."""
        viewer = None if by is None else by.login

        def sprint_of(project: str, issue: object):
            return tracker_sprint(self._sprints.values(), project, issue)

        with self._ingest:
            self._guest_refusal(by, project_id)
            if project_id not in self._states:
                raise answer.Refused(answer.NOT_OPEN)
            now_ms = int(self._clock() * 1000)
            cards = held_checks.daily_cards(
                [r for (p, _), r in self._inbox.items() if p == project_id and held_checks.eligible(r.item)],
                sprint_of, now_ms)
            found = next((c for c in cards if c.key == card), None)
            members = [] if found is None else held_checks.viewer_members(found, viewer)
            if by is not None:
                for member in members:
                    self._tracker_steered(by, project_id, member.record.item)
            current_digest = held_checks.membership(held_checks.pairs(members))
            if not members or current_digest != shown_digest:
                raise answer.Refused(answer.CARD_CHANGED)
            plan = held_checks.pairs(members)

        def still_a_member(version):
            def judged(record: InboxRecord) -> bool:
                return (record.item.get("version") == version and held_checks.eligible(record.item)
                        and held_checks.addressee(record, sprint_of, int(self._clock() * 1000)) == viewer)
            return judged

        for key, version in plan:
            self.answer_check(project_id, key, held_checks.ACCEPT, version, by=by,
                              member_of=still_a_member(version))

    def _mark_check_answered(self, slot: tuple[str, str], comment_id: int,
                             by: "guest.GuestActor | None" = None) -> None:
        record = self._inbox.get(slot)
        if record is None or record.item["comment_id"] != comment_id:
            return
        if record.item["answered"] and (by is None or "answered_by" in record.item):
            return
        appended = self.log.append([(INBOX_CHANGED, slot[0], {
            **record.item, "answered": True, **({"answered_by": by.login} if by is not None else {})})])
        self._fold(appended)
        self._answered[slot] = self._answer_generation
        self._publish()

    @contextlib.contextmanager
    def away_actor(self, actor: "guest.GuestActor"):
        """Hold `actor`, the owner's own login at the guest door (login, tailnet name, epoch), on this thread for one write; nothing persists."""
        self._away.actor = actor
        try:
            yield
        finally:
            self._away.actor = None

    def _away_refusal(self) -> str | None:
        """Under the ingest lock: `REVOKED_TEXT` when this thread's away actor no longer holds (sharing off, another name, the owner login changed or the epoch moved); None with no actor."""
        actor = getattr(self._away, "actor", None)
        if actor is None:
            return None
        if (self._access.shared and self._tailnet_name == actor.tailnet and guest.holds_owner(self._access, actor.login)
                and actor.epoch == self._guest_epoch):
            return None
        return guest.REVOKED_TEXT

    def _guest_refusal(self, by: "guest.GuestActor | None", project_id: str) -> None:
        """Under the ingest lock: refuse a guest whose access is gone or does not cover the project, or whose project is no longer registered.

        With no guest (`by` None) it checks the owner's away actor, when this thread holds one (`away_actor`)."""
        if by is None:
            text = self._away_refusal()
            if text is not None:
                raise sprints.Refused(text)
        if by is not None:
            text = guest.write_refusal(guest.Policy(self._access, self._tailnet_name), by, project_id)
            if text is not None:
                raise sprints.Refused(text)
            if project_id not in self._states:
                raise sprints.Refused(sprints.UNREGISTERED)
            if by.epoch is not None and by.epoch != self._guest_epoch:
                raise sprints.Refused(guest.REVOKED_TEXT)

    def _steered(self, by: "guest.GuestActor | None", project_id: str,
                 sprint_id: str) -> sprints.SprintState:
        """Under the ingest lock: the sprint, and for a guest the check that they started it."""
        sprint = self._project_sprint(project_id, sprint_id)
        if by is not None:
            text = guest.steer_refusal(by.login, sprint.started_by)
            if text is not None:
                raise sprints.Refused(text)
        return sprint

    def state_goal(self, project_id: str, goal: str, pictures: Sequence[bytes] = (), *,
                   by: "guest.GuestActor | None" = None) -> str:
        """Append one `goal.stated` event for a registered project and return the new sprint id.

        Each of `pictures` is stored with `store_png` (`pictures.store`) before the row, whose `pictures` member lists
        their ids in the order sent, only when there are any. Before anything is stored, a secret made or a row
        appended it refuses with `sprints.Refused`: a goal holding the pictures header line
        (`GOAL_HOLDS_PICTURES_HEADER`, right after `checked_goal`), then more than `sprints.MAX_PICTURES` (`GOAL_TOO_MANY_PICTURES`), then
        picture m over `MAX_PICTURE_BYTES` (`GOAL_PICTURE_BIG`), then picture m failing `checked_complete_png`
        (`GOAL_PICTURE_BAD`, with the `NotPng` reason: a PNG cut short is refused like any other bad one). When the
        row's append (or a later store) fails, the sprint secret is removed and so is each picture file this call
        wrote; a file already stored before the call stays.
        """
        with self._ingest:
            self._guest_refusal(by, project_id)
            if project_id not in self._states:
                raise sprints.Refused(sprints.UNREGISTERED)
            goal = sprints.checked_goal(goal)
            if manager.holds_pictures_header(goal):
                raise sprints.Refused(sprints.GOAL_HOLDS_PICTURES_HEADER)
            if len(pictures) > sprints.MAX_PICTURES:
                raise sprints.Refused(sprints.GOAL_TOO_MANY_PICTURES)
            for m, data in enumerate(pictures, 1):
                if len(data) > MAX_PICTURE_BYTES:
                    raise sprints.Refused(sprints.GOAL_PICTURE_BIG.format(m=m))
            for m, data in enumerate(pictures, 1):
                try:
                    checked_complete_png(data)
                except NotPng as error:
                    raise sprints.Refused(sprints.GOAL_PICTURE_BAD.format(m=m, reason=error)) from error
            sprint_id = sprints.new_sprint_id()
            sprints.create_secret(self._sprint_secrets, sprint_id)
            created: list[str] = []
            try:
                ids = []
                for data in pictures:
                    picture_id, written = store_png(self.pictures_dir, data)
                    ids.append(picture_id)
                    if written:
                        created.append(picture_id)
                appended = self.log.append(
                    [(GOAL_STATED, project_id, {"sprint_id": sprint_id, "goal": goal,
                                                **({"pictures": ids} if ids else {}),
                                                **_by(by)})])
            except BaseException:
                sprints.remove_secret(self._sprint_secrets, sprint_id)
                for picture_id in created:  # only the files this request wrote; a stored one a resend found stays
                    with contextlib.suppress(OSError):
                        os.unlink(self.pictures_dir / picture_id)
                raise
            self._apply(appended)
            if self._launcher is not None:
                self._launching[sprint_id] = object()
        if self._launcher is not None:
            self._dispatch_launch(sprint_id)
        return sprint_id

    def _admit_run(self, root: str) -> None:
        """Reserve the run of `root`, or refuse once the console stops (ADR-console-028); `_ingest` held."""
        if self._stop.is_set():
            raise sprints.Refused(register.STOPPING)
        self._registering = root

    def _announce_run(self) -> None:
        """Publish an admitted run, releasing it when the publication fails; `_ingest` held (#1330).

        Nothing is dispatched yet at that point, so no worker would ever release the reservation
        and `close` would wait on it for good.
        """
        try:
            self._publish()
        except BaseException:
            self._answering = False
            self._approving = False
            self._end_run()
            raise

    def _read_draft(self, root: str) -> dict:
        """Read a checkout for its draft, its git children ended by the stop (#1330)."""
        return contract_draft.read(root, cancel=self._stop)

    def _read_hooks(self, root: str) -> dict:
        """Read a contract checkout's installed commit hooks, its git children ended by the stop (#1333)."""
        return contract_draft.read_hooks(root, cancel=self._stop)

    def _end_run(self) -> None:
        """Release the reservation and wake the drain of `close` (ADR-console-028); `_ingest` held."""
        self._registering = None
        self._runs_done.notify_all()

    def _on_new_thread(self, job: Callable[[], None]) -> None:
        threading.Thread(target=job, name=MANAGER_THREAD, daemon=True).start()

    def _on_probe_thread(self, job: Callable[[], None]) -> None:
        worker = threading.Thread(target=job, name=PROBE_THREAD, daemon=True)
        with self._ingest:
            # Started inside the lock and listed only once started, and none after the stop: `close`
            # joins every listed worker; a job refused here runs below, where its checks skip the work.
            if not self._stop.is_set():
                self._probe_workers = [w for w in self._probe_workers if w.is_alive()]
                worker.start()
                self._probe_workers.append(worker)
                return
        job()

    def _on_approval_thread(self, job: Callable[[], None]) -> None:
        worker = threading.Thread(target=job, name=APPROVAL_THREAD, daemon=True)
        with self._ingest:
            # Started inside the lock and listed only once started: the list never holds an
            # unstarted thread, which `close` could not join (and a failed start lists nothing).
            self._approval_workers = [w for w in self._approval_workers if w.is_alive()]
            worker.start()
            self._approval_workers.append(worker)

    def _on_project_question_thread(self, job: Callable[[], None]) -> None:
        """Run a question's job on a tracked daemon thread; `close` joins every one it started."""
        worker = threading.Thread(target=job, name=PROJECT_QUESTION_THREAD, daemon=True)
        with self._ingest:
            # Started inside the lock and listed only once started: the list never holds an
            # unstarted thread, which `close` could not join (and a failed start lists nothing).
            self._project_question_workers = [
                w for w in self._project_question_workers if w.is_alive()]
            worker.start()
            self._project_question_workers.append(worker)

    def ask_project_question(self, project_id: str, text: str,
                             thread_id: str | None = None, request_key: str | None = None,
                             *, deep: bool = False,
                             by: "guest.GuestActor | None" = None) -> str:
        """Accept one question about a registered project and return its id (#1176, ADR-console-058).

        Admission, the asked row and the open count are one section under the ingest lock; the
        session runs on a job handed to `project_question_dispatch` outside it. A `thread_id`
        makes it a follow-up (#1178, ADR-console-062): it is checked against the project's folded
        questions after the question's own checks and before the profile choice, and its thread's
        turns go to the job. A `request_key` already on a folded question of the project returns
        that question's id, or a receipt of one, and appends, counts and dispatches nothing (ADR-console-089); the
        check precedes the follow-up check, so a re-sent follow-up is not refused. Refusals are
        `project_question.Refused` and append and count nothing. A credential-shaped text is
        refused first, before every other check and before the request-key replay (#1272). A `deep`
        question (#1274, ADR-console-101) with a `thread_id` is checked by `project_question.deep_follow_up`
        in this same section, so a stale Dig deeper confirmation appends nothing; one without a thread is a
        new thread. `question_limits.budget_refusal` joins the rate check with the money ceiling of the
        asker and of all askers, read from the spend view and the asked rows (`question_zone`: the zone whose midnight
        ends the day, default this computer's). A `by` is the guest asking (None for the owner); its login is kept on the asked row, and
        `question_limits.rate_refusal` runs after the question's own checks and before the profile choice
        (#2625, ADR-console-136), so a refused question appends nothing and starts no session. A follow-up continues
        only a thread its own asker started (`THREAD_NOT_YOURS`): the owner's session never answers on a guest's thread. A guest's question is
        refused first by `guest.write_refusal` (a project not on their list is `guest.NOT_YOUR_PROJECT_TEXT`; `ALL_PROJECTS` is admitted
        when they have a listed project, and its records are `_console_records(login)`, ADR-console-138), takes
        the profile of `_session_choice` with their login as `starter` (their own account with room first, ahead of the owner's pin,
        ADR-console-087 and -135; with none, the pin or the pool's best), and
        its session's roots are their listed projects' checkouts (`_question_roots`) and its records file is the
        guest's (`question_records.project_records(guest=True)`).
        """
        if project_question.credential_shaped(text):
            raise project_question.Refused(project_question.CREDENTIAL)
        with self._ingest:
            away = self._away_refusal() if by is None else None
            if away is not None:
                raise project_question.Refused(away)
            if by is not None:  # a guest's first check: only a listed project, before any check or session
                refused = guest.write_refusal(guest.Policy(self._access, self._tailnet_name), by, project_id)
                if refused is None and by.epoch is not None and by.epoch != self._guest_epoch:
                    refused = guest.REVOKED_TEXT
                if refused is not None:
                    raise project_question.Refused(refused)
            if self._project_asker is None:
                raise project_question.Refused(project_question.UNAVAILABLE_TEXT)
            if self._stop.is_set():
                raise project_question.Refused(project_question.STOPPING)
            console = project_id == project_question.ALL_PROJECTS
            if not (self._states if console else project_id in self._states):
                raise project_question.Refused(project_question.UNREGISTERED)
            text = project_question.checked_question(text)
            if request_key is not None:
                known = self._question_keys.get((project_id, request_key)) or next(
                    (item.question_id for item in self._project_questions.get(project_id, ())
                     if item.request_key == request_key), None)
                if known is not None:
                    return known
            thread = () if thread_id is None else (
                project_question.deep_follow_up if deep else project_question.follow_up)(
                    self._project_questions.get(project_id, ()), thread_id, text,
                    None if by is None else by.login,
                    self._console_projects(by.login) if console and by is not None else None)
            limited = question_limits.rate_refusal(
                self._every_question(),
                self._project_questions_running, None if by is None else by.login, self._now(), deep,
                self._question_zone)
            limited = limited or question_limits.budget_refusal(
                self._every_question(),
                self._spend_view, None if by is None else by.login, self._now(), self._question_zone)
            limited = limited or question_limits.unjudged_refusal(
                self._every_question(), None if self._spend_unjudgeable() else self._spend_view,
                self._now(), self._question_zone, self._born_at)
            if limited is None and self._question_spend_unread():
                limited = question_limits.UNREAD_TEXT  # the read just made failed or has not landed: the ceiling cannot be judged
            if limited is not None:
                raise project_question.Refused(limited)
            profile = self._session_choice(
                self._read_profiles(), starter=None if by is None else by.login, own_first=by is not None)
            if profile is None:
                raise project_question.Refused(project_question.NO_PROFILE)
            root = "" if console else self._states[project_id].root
            question_id = project_question.new_question_id()
            session_id = project_question.new_session_id()
            payload = {"question_id": question_id, "question": text, "profile": profile,
                       "session_id": session_id}
            if thread_id is not None:
                payload["thread_id"] = thread_id
            if request_key is not None:
                payload["request_key"] = request_key
            if deep:
                payload["deep"] = True
            if console:  # the projects the answer's records hold: a guest whose access narrows later no longer reads this thread
                payload["covers"] = sorted(self._console_projects(None if by is None else by.login))
            payload.update(_by(by))
            rows = [(PROJECT_QUESTION_ASKED, project_id, payload)]
            if request_key is not None:
                rows.append((PROJECT_QUESTION_KEYED, project_id,
                             {"request_key": request_key, "question_id": question_id}))
            appended = self.log.append(rows)
            self._apply(appended, drawn_by_overlay=True)  # the owner's served bytes draw the new thread at once, below (ADR-console-143)
            self._project_questions_open += 1
            self._project_questions_running.add(question_id)
            self._question_progress = {**self._question_progress, question_id: QuestionProgress(project_question.Progress())}
            drawing = None
            try:
                self._draw_question_live(project_id)
            except Exception as error:  # the accepted question is still answered once, below, so its open count falls
                drawing = error
        try:
            if drawing is not None:
                raise drawing
            self._project_question_dispatch(
                lambda: self._run_project_question(
                    question_id, project_id, root, text, profile, session_id, thread, deep,
                    by))
        except BaseException as error:
            self._record_project_answer(question_id, project_id, project_question.Outcome(
                project_question.FAILED, reason=f"{type(error).__name__}: {error}"))
            raise
        return question_id

    def delete_question_thread(self, project_id: str, thread_id: str) -> None:
        """Delete one question thread of a registered project from the log (#1272, ADR-console-093).

        Under the ingest lock and in this order: an unregistered project, a thread id that is not
        one of the project's threads and a thread any of whose questions has a running session
        are each `project_question.Refused`, and a refusal appends nothing. An accepted delete
        has the log remove the thread's asked and answered rows and keep one text-free
        `project_question.deleted` record, applied through the fold so the published view drops the
        thread. It starts no session and reads no tracker.
        """
        with self._ingest:
            if project_id != project_question.ALL_PROJECTS and project_id not in self._states:
                raise project_question.Refused(project_question.UNREGISTERED)
            ids = project_question.thread_question_ids(
                self._project_questions.get(project_id, ()), thread_id)
            if any(one in self._project_questions_running for one in ids):
                raise project_question.Refused(project_question.THREAD_WORKING)
            facts = project_question.asking_facts(
                item for item in self._project_questions.get(project_id, ()) if item.question_id in ids)
            self._question_progress = {one: held for one, held in self._question_progress.items() if one not in ids}
            self._apply([self.log.delete_question_thread(project_id, thread_id, ids, facts)])
            if project_id in self._question_live:  # a member the pass has not covered would still draw the deleted thread
                self._draw_question_live(project_id)

    def _run_project_question(self, question_id: str, project_id: str, root: str, text: str,
                              profile: str, session_id: str,
                              thread: "tuple[project_question.Turn, ...]" = (),
                              deep: bool = False, by: "guest.GuestActor | None" = None) -> None:
        """The job of one accepted question: stop check, routes, the session, then the one answer.

        A guest's question is authorised again just before its session starts (`_guest_still_allowed`): access
        revoked since admission, while the job waited, ends it as a failed answer with `guest.REVOKED_TEXT`.
        """
        guest_login = None if by is None else by.login
        console = project_id == project_question.ALL_PROJECTS
        outcome = None
        try:
            if self._stop.is_set():
                outcome = project_question.Outcome(
                    project_question.FAILED, reason=project_question.STOPPED_TEXT)
            else:
                try:
                    reach = project_question.Reach((), None) if console else self._project_reach(root)
                except Exception as error:
                    print(f"console: project_question_contract_failed {question_id} "
                          f"{type(error).__name__}: {error}", file=sys.stderr)
                    outcome = project_question.Outcome(
                        project_question.FAILED,
                        reason=project_question.CONTRACT_UNREADABLE.format(
                            detail=f"{type(error).__name__}: {error}"))
                else:
                    refusal = self._queued_refusal(project_id, root, console, by)
                    if refusal is not None:
                        outcome = project_question.Outcome(project_question.FAILED, reason=refusal)
                    else:
                        if not console:
                            self._note_production_gap(question_id, project_id, reach)
                        try:
                            if console:
                                records = self._console_records(guest_login)
                            else:
                                production, releases = self._status_reads(question_id, root, reach)
                                records = self._question_records(
                                    project_id, root, deep, guest_login, production=production, releases=releases)
                        except Exception as error:
                            print(f"console: project_question_records_failed {question_id} "
                                  f"{type(error).__name__}: {error}", file=sys.stderr)
                            outcome = project_question.Outcome(
                                project_question.FAILED,
                                reason=project_question.RECORDS_FAILED.format(
                                    detail=f"{type(error).__name__}: {error}"))
                        else:
                            try:
                                with self._client_run(profile):
                                    if profile not in self._read_profiles():
                                        outcome = project_question.Outcome(
                                            project_question.FAILED,
                                            reason=project_question.PROFILE_GONE.format(profile=profile))
                                    elif (refusal := self._queued_refusal(project_id, root, console, by)) is not None:
                                        outcome = project_question.Outcome(project_question.FAILED, reason=refusal)
                                    else:
                                        ask = project_question.new_ask(
                                            question_id, project_id, root, text, profile, (),
                                            Path(self._store).with_name(project_question.SETTINGS_DIR),
                                            session_id=session_id, thread=thread, repo=reach.repo,
                                            unset=reach.unset, records=records, deep=deep,
                                            roots=self._question_roots(guest_login),
                                            unlisted=(self._every_checkout() if console
                                                      else self._question_unlisted(guest_login)),
                                            console=console, production_declared=bool(reach.routes))
                                        ask = dataclasses.replace(ask, report=lambda progress: self._report_question(question_id, progress))
                                        try:
                                            outcome = self._project_asker(ask, self._stop)
                                        except Exception as error:
                                            outcome = project_question.Outcome(
                                                project_question.FAILED,
                                                reason=f"{type(error).__name__}: {error}")
                                        self._scrub_session(session_id)
                            except _ProfileRemoving as error:
                                outcome = project_question.Outcome(
                                    project_question.FAILED, reason=str(error))
        except Exception as error:
            # Never raised on: a dispatch that runs the job inline would answer the question twice.
            traceback.print_exc()
            outcome = project_question.Outcome(
                project_question.FAILED, reason=f"{type(error).__name__}: {error}")
        finally:
            if outcome is None:  # interrupted: the question is still answered once
                outcome = project_question.Outcome(
                    project_question.FAILED, reason=project_question.STOPPED_TEXT)
            self._record_project_answer(question_id, project_id, outcome)
            if deep or self._spend_read_at is not None or self._spend_partial:
                self._spend_step(wait=False)  # the session's own spend shows now, not at the next poll; a read that runs is owed one more (ADR-console-128)
            else:
                self._spend_owe()  # before a first read lands none starts here, but the one that runs does not cover this end

    def _queued_refusal(self, project_id: str, root: str, console: bool, by: "guest.GuestActor | None") -> str | None:
        """Why a question that waited must not run anything now, else None (#2784 review): the project no longer holds `root`
        (`project_question.CHECKOUT_MOVED`) or the guest may no longer ask (`guest.REVOKED_TEXT`). Asked before the console
        runs a production command or notes the project's gap, and again just before the session starts."""
        if not console and not self._holds_checkout(project_id, root):
            return project_question.CHECKOUT_MOVED
        if by is not None and not self._guest_still_allowed(project_id, by):
            return guest.REVOKED_TEXT
        return None

    def _note_production_gap(self, question_id: str, project_id: str, reach: "project_question.Reach") -> None:
        """Keep the project's production gap as its question's reach shows it (#2784, ADR-console-151).

        A reach with no route and no open gap in the fold appends one `project.production_gap` row; a reach with a route
        and an open gap appends the `project.production_gap.closed` row. Anything else appends nothing, so a thread's
        later questions leave one row. A failed append is one stderr line `console: project_question_gap_unrecorded
        <question_id> <Type>: <message>` and never stops the question."""
        try:
            with self._ingest:
                open_gap = project_id in self._production_gaps
                if not reach.routes and not open_gap:
                    row = (PROJECT_PRODUCTION_GAP, project_id, {"reason": project_question.PRODUCTION_GAP_REASON})
                elif reach.routes and open_gap:
                    row = (PROJECT_PRODUCTION_GAP_CLOSED, project_id, {})
                else:
                    return
                self._fold(self.log.append([row]))  # no pass of its own: the question's answered row publishes it
        except Exception as error:
            print(f"console: project_question_gap_unrecorded {question_id} {type(error).__name__}: {error}", file=sys.stderr)

    def _status_reads(self, question_id: str, root: str, reach: "project_question.Reach") -> tuple[list[dict] | str, list[dict] | str]:
        """The console's own reads for a project question's `status` part, outside the ingest lock: (production, releases).

        Production is `production_read.read_production` of the reach's routes through `production_runner` (the session's
        repository variables and the reach's `unset` removed from the console's environment), `PRODUCTION_DOING` shown while it
        runs (then `START_DOING` again), or `NOT_DECLARED` when the reach has none. Releases are `release_reader(root, repo)`, or, when it fails, the
        failure's reason as text (an unreadable entry). A failed route is a result of its own, never an exception.
        """
        if not reach.routes:
            production: list[dict] | str = question_records.NOT_DECLARED
        else:
            self._report_question(question_id, project_question.Progress(doing=project_question.PRODUCTION_DOING))
            try:
                production = production_read.read_production(
                    reach.routes, run=self._production_runner,
                    env=project_question.production_environment(os.environ, reach.unset),
                    clock=lambda: self._now().isoformat(timespec="seconds"), cancel=self._stop)
            finally:
                self._report_question(question_id, project_question.Progress())
        try:
            releases: list[dict] | str = list(self._release_reader(root, reach.repo))
        except Exception as error:
            print(f"console: project_question_releases_failed {question_id} {type(error).__name__}: {error}", file=sys.stderr)
            releases = project_question.shown_text(f"{type(error).__name__}: {error}")
        return production, releases

    def _report_question(self, question_id: str, progress: "project_question.Progress") -> None:
        """Keep what a running question has shown so far and publish, guests included, when its doing-line or shown text changed."""
        with self._ingest:
            held = self._question_progress.get(question_id)
            if held is None or held.stopped:
                return
            # The shown text is judged only when the complete lines (or the end of the answer) changed: a delta that only grows
            # the line under way would otherwise rescan every line of a long answer under the ingest lock.
            before = held.progress
            changed = (before.doing != progress.doing
                       or ((before.lines != progress.lines or before.final != progress.final)
                           and project_question.progress_text(before) != project_question.progress_text(progress)))
            self._question_progress = {**self._question_progress, question_id: QuestionProgress(progress)}
            if changed:
                self._publish(guests=True, drawn_by_overlay=True)
                project_id = next((pid for pid, items in self._project_questions.items()
                                   if any(item.question_id == question_id for item in items)), None)
                if project_id is not None:
                    self._draw_question_live(project_id)

    def _draw_question_live(self, project_id: str) -> None:
        """Draw the project's `questions` member again from the progress held now and serve it to the owner at once; `_ingest` held (#2818).

        The member is `view.question_member` over the same inputs a pass reads (`_project_questions`, `_question_progress` and `_spend_shown`),
        so a pass that draws the write that made it draws the same member. It is kept with the `_marked` of that write, spliced into the
        served bytes as the top-level `question_live` member beside `_view_base`, and sent as one whole-view frame (the version bumps). Only
        the owner's bytes carry it: the guests' snapshot is neither read nor changed (ADR-console-143). The member is built under `_ingest`
        and spliced under `_published`, the order `_narrow_guest_snapshot` takes them in.
        """
        member = question_member(
            self._project_questions.get(project_id, ()), self._spend_shown(), True, self._question_progress)
        with self._published:
            self._question_live = {**self._question_live, project_id: (member, self._marked)}
            self._view = _spliced(self._view_base, self._question_live)
            self._version += 1
            self._published.notify_all()

    def _scrub_session(self, session_id: str) -> None:
        """Mask what the answer's withholding drops in the files the finished session left (`project_question.scrub_session_files`)."""
        try:
            project_question.scrub_session_files(self._projects_dirs(), session_id)
        except Exception as error:  # never raised on: the answer is still recorded, and what could not be scrubbed stays named here
            print(f"console: project_question_scrub_failed {session_id} {type(error).__name__}: {error}", file=sys.stderr)

    def _question_roots(self, guest_login: str | None = None) -> tuple[str, ...]:
        """The paths a question session may read: the checkout of each project it may ask about and, for the owner
        only, the engine run directories whose run names one of those projects (ADR-console-136): the owner's every
        registered project, a guest's the projects listed for them now. A run's ledger holds spend and account names,
        which stay the owner's (ADR-console-086), so no run directory is a guest's root."""
        with self._ingest:
            listed = (frozenset(self._states) if guest_login is None
                      else self._access.colleagues.get(guest_login, frozenset()))
            roots = [state.root for project, state in self._states.items() if project in listed]
            if self._engine is not None and guest_login is None:
                roots += [str(self._engine.root / run.run) for run in self._engine_states
                          if run.project in listed and run.project in self._states]
        return tuple(dict.fromkeys(roots))

    def _question_unlisted(self, guest_login: str | None = None) -> tuple[str, ...]:
        """The checkouts of the registered projects the asker is not listed for, which the hook keeps out of reach even
        where one lies inside a listed checkout (ADR-console-136): none for the owner."""
        with self._ingest:
            listed = (frozenset(self._states) if guest_login is None
                      else self._access.colleagues.get(guest_login, frozenset()))
            held = [state.root for project, state in self._states.items() if project not in listed]
            roots = {state.root for project, state in self._states.items() if project in listed}
        return tuple(root for root in dict.fromkeys(held) if root not in roots)

    def _every_checkout(self) -> tuple[str, ...]:
        """The checkout of every registered project: a whole-console session may read none of them (ADR-console-138)."""
        with self._ingest:
            return tuple(dict.fromkeys(
                [state.root for state in self._states.values()] + list(self._reserved_roots)))

    def _console_projects(self, guest_login: str | None = None) -> frozenset[str]:
        """Under the ingest lock: the registered projects a whole-console question reads: the owner's every one, a guest's those listed for them now."""
        listed = (frozenset(self._states) if guest_login is None
                  else self._access.colleagues.get(guest_login, frozenset()))
        return frozenset(pid for pid in self._states if pid in listed)

    def _console_records(self, guest_login: str | None = None) -> str:
        """The encoded records of a whole-console question: every listed project's sections in one document (ADR-console-138).

        Under the ingest lock it reads the listed projects' roots, the events, the live runs, the sprints and the inbox
        (the owner's every registered project, a guest's the projects listed for them now). Cards, notices and the build
        time are those of the view the asker's page shows (the owner's last published view, a guest's own), read under
        `_published` as it stands; while none is built they are None and `view_at` is null, which says unknown. The spend
        is never read.
        """
        with self._ingest:
            listed = (frozenset(self._states) if guest_login is None
                      else self._access.colleagues.get(guest_login, frozenset()))
            projects = [(pid, state.root) for pid, state in self._states.items() if pid in listed]
            events = self.log.events()
            sprint_states, inbox = self._sprints, self._inbox
            live_runs = {
                key for key in self._deliveries
                if (held := self._sessions.get(key[0])) is not None and held.state != sessions.ENDED
                and held.repo is not None and project_for(held.repo, self._states) in listed}
        with self._published:
            shown = self._view if guest_login is None else self._guest.views.get(guest_login)
            built = self._view_at if guest_login is None else self._guest_view_at
        cards, notices = _view_cards_and_notices(shown, listed) if shown and built is not None else (None, None)
        return question_records.encode(question_records.console_records(
            projects, events=events, live_runs=live_runs, sprint_states=sprint_states, inbox=inbox,
            cards=cards, notices=notices,
            view_at=None if cards is None else datetime.fromtimestamp(built, timezone.utc).isoformat(timespec="seconds"),
            written_at=self._now().isoformat(timespec="seconds"), guest=guest_login is not None))

    def _question_spend_unread(self) -> bool:
        """Under the ingest lock: whether a question session ended after the read that built the spend view began (ADR-console-136).

        Such a view cannot show that session's dollars, so the budget is not judged from it: the question is refused with
        `question_limits.UNREAD_TEXT` until the read the session's end asks for lands. A view set otherwise than by a
        read (no read time) is taken as it stands. With no view at all, a session that ended in this process has dollars no
        read holds yet, so the next question waits for the first read to land, pending or failing.
        """
        if self._question_ended_at is None:
            return False
        if self._spend_view is None or self._spend_unjudgeable():
            return True
        return self._spend_read_at is not None and self._question_ended_at > self._spend_read_at

    def _spend_unjudgeable(self) -> bool:
        """Under the ingest lock: whether the spend view is only a partial first read (ADR-console-136).

        A read that could not list or open everything under a transcript root publishes what it found but never
        sets `_spend_read_at`; with no complete read before it, the view holds none of the dollars of what was
        not read, so it judges nothing: it stands for no view at all, and a question whose cost is unknown waits.
        """
        return self._spend_partial and self._spend_read_at is None

    def _guest_still_allowed(self, project_id: str, by: "guest.GuestActor") -> bool:
        """Whether, now and under the ingest lock, the guest may still ask about `project_id` (the admission's checks again)."""
        with self._ingest:
            return (guest.write_refusal(guest.Policy(self._access, self._tailnet_name), by, project_id) is None
                    and (by.epoch is None or by.epoch == self._guest_epoch))

    def _holds_checkout(self, project_id: str, root: str) -> bool:
        """Whether, now and under the ingest lock, `project_id` is registered with `root` as its checkout."""
        with self._ingest:
            held = self._states.get(project_id)
            return held is not None and held.root == root

    def _question_records(self, project_id: str, root: str, deep: bool = False, guest_login: str | None = None, *,
                          production: Sequence[Mapping] | str = question_records.NOT_DECLARED,
                          releases: Sequence[Mapping] | str = ()) -> str:
        """The encoded document of the console's own records of one project (ADR-console-089).

        The events and the folded state are read in one section under the ingest lock, so a delivery
        that finishes while the records are gathered shows either before or after, never half of each.
        That section also rechecks that `project_id` still holds `root`: a checkout path taken by another
        project since the question was admitted would put the next owner's activations after the cutoff,
        so the gathering raises and the question is a failed answer. The spend is the view as it stands, read
        without the spend lock and never forced or waited for (ADR-console-128, #2606): null while no read has landed,
        and the records' `spend_state` (`reading`, `read` or `unreadable`) says why, so a null spend is never read
        as nothing spent. A `deep` question also reads its project's own
        delivery transcripts, aggregated (`transcript_digest.project_runs`, #1274, ADR-console-101), from the
        later of the spend window's first day and the day the project began to hold `root`, outside the lock,
        mapped by a copy of the states taken in the section; a read that raises (every root unreadable
        included) fails the question like any other gathering. After that read the ownership of every
        checkout is compared once more under the lock with the copy: a registry that changed meanwhile (a
        checkout taken by another project included) fails the question, so no later owner's records enter the
        answer of an earlier one. `_run_project_question` checks once more, just before the session starts,
        that the project still holds `root` (`project_question.CHECKOUT_MOVED`). A `guest`'s records are `question_records.project_records(guest=True)`: no
        spend, which stays the owner's (ADR-console-086), and no account or profile name.

        The document opens with the `status` part (#2784, ADR-console-151): `question_records.status_part` of the two reads the
        caller made (`production`, `releases`; `_status_reads`), the project's live deliveries, sprints not ended and held checks
        as this gathering reads them, the asker's own open cards from the view their page shows (`_view_cards_and_notices`, the
        owner's last published view or the guest's own; none while it is not built) and `_now()`. A guest's part passes the same
        scrub as the rest of their file. Nothing is kept between questions.
        """
        guest = guest_login is not None
        with self._ingest:
            held_state = self._states.get(project_id)
            if held_state is None or held_state.root != root:
                raise RuntimeError(project_question.CHECKOUT_MOVED)
            events = self.log.events()
            spend_view, spend_state = self._spend_view, self._spend_state
            sprint_states, inbox = self._sprints, self._inbox
            states = dict(self._states) if deep else None
            live_runs = {
                key for key in self._deliveries
                if (held := self._sessions.get(key[0])) is not None and held.state != sessions.ENDED
                and held.repo is not None and project_for(held.repo, self._states) == project_id}
        runs = None
        if deep:
            today = datetime.fromtimestamp(self._clock(), timezone.utc).date()
            window = (today - timedelta(days=spend.WINDOW_DAYS - 1)).isoformat()
            owned = question_records.owner_since(events, project_id, root)
            runs = transcript_digest.project_runs(
                self._projects_dirs(), project_id, lambda repo: project_for(repo, states),
                max(window, owned) if owned else window,
                question_records.run_issues(events, project_id))
            with self._ingest:
                if {pid: state.root for pid, state in self._states.items()} != {
                        pid: state.root for pid, state in states.items()}:
                    raise RuntimeError(
                        "the projects' checkouts changed while the transcripts were read")
        written_at = self._now().isoformat(timespec="seconds")
        document = question_records.project_records(
            project_id, root=root, events=events, spend=spend_view, spend_state=spend_state, live_runs=live_runs,
            sprint_states=sprint_states, inbox=inbox, transcripts=runs, guest=guest, written_at=written_at)
        with self._published:
            shown = self._view if guest_login is None else self._guest.views.get(guest_login)
            built = self._view_at if guest_login is None else self._guest_view_at
        cards = (_view_cards_and_notices(shown, {project_id})[0] or {}) if shown and built is not None else {}
        status = question_records.status_part(
            written_at, releases=releases if isinstance(releases, str) else list(releases), production=production,
            deliveries=document["deliveries"], sprints=document["sprints"], cards=cards.get(project_id, []),
            held_checks=document["held_checks"], guest=guest)
        return question_records.encode({**document, question_records.STATUS: status})

    def _record_project_answer(self, question_id: str, project_id: str,
                               outcome: "project_question.Outcome") -> None:
        """Append the one answered row of an accepted question and release its open count."""
        try:
            payload = {"question_id": question_id, "outcome": outcome.outcome}
            if outcome.outcome == project_question.ANSWERED:
                payload["answer"] = project_question.stored_text(outcome.answer)
            else:
                # A failure's reason can carry the client's own error text or stderr: `shown_text` (not `stored_text`) drops a
                # secret split over two lines from the stored bytes and the log line too, not only at draw time.
                payload["reason"] = project_question.shown_text(outcome.reason)
                print(f"console: project_question_unanswered {question_id} {payload['reason']}",
                      file=sys.stderr)
            try:
                with self._ingest:
                    held = self._question_progress.get(question_id)
                    if held is not None:  # the stored answer takes over; what a stopped question showed is kept, marked stopped
                        self._question_progress = (
                            {one: kept for one, kept in self._question_progress.items() if one != question_id}
                            if outcome.outcome == project_question.ANSWERED
                            else {**self._question_progress, question_id: held._replace(stopped=True)})
                    self._apply(self.log.append(
                        [(PROJECT_QUESTION_ANSWERED, project_id, payload)]))
                    self._draw_question_live(project_id)  # the answered row, drawn as a pass draws it, stays served until a pass covers it (ADR-console-143)
            except Exception as error:
                print(f"console: project_question_unrecorded {question_id} "
                      f"{type(error).__name__}: {error}", file=sys.stderr)
        finally:
            with self._ingest:
                self._question_ended_at = self._clock()
                self._project_questions_open -= 1
                self._project_questions_running.discard(question_id)
                self._project_questions_done.notify_all()

    def _probe_profile(self, session_id: str) -> str | None:
        """Under the ingest lock: the profile a pending, running or remembered probe session probed."""
        profile = self._probe_live.get(session_id)
        return profile if profile is not None else self._probe_sessions.get(session_id)

    def _retire_probe(self, one: probe.Probe) -> None:
        """Under the ingest lock: a probe that is over moves to the bounded history of probes."""
        if self._probe_live.pop(one.session_id, None) is not None:
            self._probe_sessions[one.session_id] = one.profile
        while len(self._probe_sessions) > probe.PROBE_MEMORY:
            self._probe_sessions.popitem(last=False)

    def probe_round(self) -> list[probe.Probe]:
        """Start a probe of every profile that is due and return them in profile order.

        A dispatch that fails frees the in-flight mark of its probe and of every probe not yet
        dispatched, so those profiles are probed again at the next due time.
        """
        if self._prober is None and self._signin_reader is None:
            return []
        with self._ingest:
            now = self._clock()
            probes = []
            for profile in probe.due_profiles(
                    self._profiles - self._removing, self._probing, self._probe_started, self._probe_since, now):
                probes.append(self._mark_probe(profile, now))
        self._dispatch_probes(probes)
        return probes

    def _mark_probe(self, profile: str, now: float) -> probe.Probe:
        """Under the ingest lock: mark `profile` in flight and started at `now`, and name its probe."""
        one = probe.Probe(profile, str(uuid.uuid4()), self._stop)
        self._probing.add(profile)
        self._probe_started[profile] = now
        self._probe_failed.pop(profile, None)
        self._probe_returned.discard(profile)
        self._probe_live[one.session_id] = profile
        return one

    def _dispatch_probes(self, probes: list[probe.Probe], read: bool = True) -> None:
        """Publish the probes as running, then dispatch each; a failure frees the marks of those not run and publishes."""
        at = 0
        try:
            if probes:
                with self._ingest:
                    self._publish()
            for at, one in enumerate(probes):
                self._probe_dispatch(lambda one=one: self._run_probe(one, read))
        except BaseException:
            with self._ingest:
                for unrun in probes[at:]:
                    self._probing.discard(unrun.profile)
                    self._retire_probe(unrun)
                self._idle.notify_all()
                self._publish()
            raise

    def _reserve_probe_after_signin(self, profile: str) -> probe.Probe | None:
        """Under the ingest lock: the probe a sign-in that ended signed in takes at once (#2465).

        It is the round's probe job with the round's marks, run without the sign-in read the end
        already made. None when there is no prober, the profile is not listed or is being removed,
        or a probe of it is in flight; its next scheduled probe is a full round after this one.
        """
        if (self._prober is None or profile not in self._profiles or profile in self._removing
                or profile in self._probing):
            return None
        return self._mark_probe(profile, self._clock())

    def _signin_ticket(self, profile: str) -> int:
        with self._ingest:
            ticket = self._signin_tickets.get(profile, 0) + 1
            self._signin_tickets[profile] = ticket
            return ticket

    def _read_signin(self, one: probe.Probe) -> None:
        """Read the profile's sign-in and record it; a failed read records `unknown`."""
        ticket = self._signin_ticket(one.profile)
        try:
            status = self._signin_reader(one)
        except signin.StatusFailed as error:
            status = signin.UNKNOWN
            if not self._stop.is_set():
                print(f"console: signin_unknown {one.profile} {error.kind}", file=sys.stderr)
        except Exception as error:
            status = signin.UNKNOWN
            if not self._stop.is_set():
                print(f"console: signin_unknown {one.profile} {type(error).__name__}",
                      file=sys.stderr)
        if not self._stop.is_set():
            self._record_signin(one.profile, status, ticket)

    def _record_signin(self, profile: str, status: signin.Status, ticket: int) -> None:
        with self._ingest:
            if ticket < self._signin_recorded.get(profile, 0):
                return
            self._signin_recorded[profile] = ticket
            folded = self._signins.get(profile)
            newest = self._capacity.readings.get(profile)
            left = capacity.left_candidate(self._capacity, profile, folded)
            row = signin.entry(profile, status, folded, newest.seq if newest is not None else None,
                               left.account if left is not None else None,
                               left.seq if left is not None else 0)
            if folded is not None and (folded.state, folded.ends_at, folded.account) == (
                    row[2]["state"], row[2]["ends_at"], row[2]["account"]):
                return
            if (status.state == "signed_out" and (folded is None or folded.state != "signed_out")
                    or folded is not None and folded.account is not None
                    and status.account not in (None, folded.account)):
                self._begin_generation(profile)
            self._fold(self.log.append([row]))
            self._publish()

    @contextlib.contextmanager
    def _client_run(self, profile: str):
        """Hold the profile's client-run count around one launcher call under it (#1030).

        Raises `_ProfileRemoving` without running anything while the profile is marked as being
        removed; the removal waits for the count to reach zero before it signs the profile out.
        """
        with self._ingest:
            if profile in self._removing:
                raise _ProfileRemoving(account_remove.removing(profile))
            self._client_live[profile] += 1
        try:
            yield
        finally:
            with self._ingest:
                self._client_live[profile] -= 1
                if self._client_live[profile] <= 0:
                    del self._client_live[profile]
                self._idle.notify_all()

    def _send_nudge(self, sent: nudge.Nudge) -> None:
        """The nudger's call under the nudge's profile; `NudgeFailed` while that profile is being removed."""
        try:
            with self._client_run(sent.profile):
                self._nudger(sent)
            self._held_said.pop(sent.sprint_id, None)
            if sent.route in (nudge.WAKE, nudge.REVIVE, nudge.RETRY_WAKE):  # a wake that started no copy (#2528)
                self._clear_copy_fault(sent.sprint_id)
        except _ProfileRemoving as error:
            raise nudge.NudgeFailed(str(error)) from None
        except nudge.CopyStarted as copy:
            self._stop_copy(sent, copy)

    def _stop_copy(self, sent: nudge.Nudge, copy: nudge.CopyStarted) -> None:
        """Off the ingest lock: stop the copy `sent`'s wake started, print the fault and raise it as the wake's reason (#2445).

        The line is `console: wake_copy_started <sprint_id> <short id> <stopped | not stopped: why>`; the raised `NudgeFailed`
        carries the same words, so the `manager.woken` row records a wake that failed, not one that went.
        A stop that raises is tried once more after `COPY_STOP_RETRY_SECONDS` waited on `_stop`; if that stops the copy the
        outcome is `stopped`. If not, the outcome is `not stopped: <why>` and the service keeps a copy fault for the sprint
        (`{sprint_id, short_id, profile}`, in memory) and publishes; a later wake of the sprint that starts no copy or stops its
        copy, or the sprint leaving the open sprints, removes it (#2528).
        """
        try:
            self._stop_copy_session(copy.short_id, sent.profile)
            outcome = "stopped"
            self._clear_copy_fault(sent.sprint_id)
        except Exception as error:
            outcome = f"not stopped: {error}"
            with self._ingest:
                if sent.sprint_id in self._sprints:
                    self._copy_faults[sent.sprint_id] = {
                        "sprint_id": sent.sprint_id, "short_id": copy.short_id, "profile": sent.profile}
                    self._publish()
        print(f"console: wake_copy_started {sent.sprint_id} {copy.short_id} {outcome}", file=sys.stderr)
        raise nudge.NudgeFailed(f"{copy} and was {outcome}") from None

    def _stop_copy_session(self, short_id: str, profile: str) -> None:
        """Off the ingest lock: stop a copy under its profile, once more after `COPY_STOP_RETRY_SECONDS` when the first stop raises (#2528)."""
        if self._stopper is None:
            raise manager.StopFailed("no stopper")
        try:
            self._stop_one(short_id, profile)
        except Exception:
            if self._stop.wait(COPY_STOP_RETRY_SECONDS):
                raise
            self._stop_one(short_id, profile)

    def stop_copy(self, sprint_id: str) -> None:
        """The owner's button on a console fault: stop the sprint's standing second manager, retrying the stop as a wake's does (#2528).

        `sprints.Refused` (`NO_COPY`) when no copy fault stands for the sprint; a stop that fails twice raises its `StopFailed`
        and the fault stays; a stop that answers `No job matching` means the copy is already gone and counts as stopped. A copy that stops
        removes the fault if it still names that copy, and publishes.
        """
        with self._ingest:
            fault = self._copy_faults.get(sprint_id)
        if fault is None:
            raise sprints.Refused(NO_COPY)
        try:
            self._stop_copy_session(fault["short_id"], fault["profile"])
        except manager.StopFailed as error:
            if "No job matching" not in str(error):  # the session no longer exists: the copy is gone
                raise
        self._clear_copy_fault(sprint_id, fault["short_id"])

    def _clear_copy_fault(self, sprint_id: str, short_id: str | None = None) -> None:
        """Off the ingest lock: remove the sprint's copy fault, if it has one, and publish (#2528).

        With `short_id`, only a fault that still names that copy goes: a wake that recorded another copy meanwhile keeps its own.
        """
        with self._ingest:
            fault = self._copy_faults.get(sprint_id)
            if fault is not None and (short_id is None or fault["short_id"] == short_id):
                del self._copy_faults[sprint_id]
                self._publish()

    def _stop_one(self, session_id: str, profile: str) -> None:
        """The stopper's call under the session's profile; `StopFailed` while that profile is being removed."""
        try:
            with self._client_run(profile):
                self._stopper(session_id, profile)
        except _ProfileRemoving as error:
            raise manager.StopFailed(str(error)) from None

    def _read_signin_now(self, profile: str, when: str, *,
                         named: bool = True) -> signin.Status | None:
        """The status read at once (`when` is "end", "add" or "remove"); a failed read records nothing.

        The removal's own read ("remove") is the only one that runs while the profile is marked as
        being removed; any other is held in the profile's client-run count and is not run (None)
        once the mark is set. With `named` False the stderr line carries no profile name (a
        colleague's profile, #1343).
        """
        ticket = self._signin_ticket(profile)
        label = f"{profile} " if named else ""
        try:
            with (contextlib.nullcontext() if when == "remove" else self._client_run(profile)):
                status = self._signin_reader(probe.Probe(profile, str(uuid.uuid4()), self._stop))
        except _ProfileRemoving:
            return None
        except signin.StatusFailed as error:
            print(f"console: signin_{when}_read_failed {label}{error.kind}", file=sys.stderr)
            return None
        except Exception as error:
            print(f"console: signin_{when}_read_failed {label}{type(error).__name__}",
                  file=sys.stderr)
            return None
        self._record_signin(profile, status, ticket)
        return status

    def _signin_ended(self, profile: str, run: int, end: str, returncode: int | None) -> None:
        """A client ended (called on the run's watcher thread): read once, then one `ended` row."""
        if self._stop.is_set():
            return
        with self._ingest:
            found = self._signin_by_run.pop(run, None)
        if found is None:
            return
        attempt = found[1]
        status = None
        if self._signin_reader is not None:
            status = self._read_signin_now(profile, "end",
                                           named=profile not in self._account_owners)
        if end != "exited":
            outcome = end
        elif returncode == 0 and status is not None and status.state == "signed_in":
            outcome = "signed_in"
        else:
            outcome = "failed"
        if self._stop.is_set():
            return
        with self._ingest:
            self._fold(self.log.append([signin_run.ended(profile, outcome, attempt)]))
            if self._signin_live.get(profile) == attempt:
                del self._signin_live[profile]
            self._publish()
            after = self._reserve_probe_after_signin(profile) if outcome == "signed_in" else None
            # Asked while reserving: a failed dispatch frees the mark, and a removal waiting on it may clear the owner before the line below.
            label = "" if profile in self._account_owners else f"{profile} "
        if after is not None:
            try:
                self._dispatch_probes([after], read=False)
            except Exception as error:
                # Never out of the watcher thread: its default excepthook prints the thread's name, which carries the profile.
                print(f"console: probe_failed {label}{type(error).__name__}", file=sys.stderr)

    def _signin_refuse_unless_listed(self, profile: str) -> signin_run.SignIns:
        if self._signin_runs is None:
            raise sprints.Refused("sign-in is not available on this host")
        if profile not in self._profiles:
            raise sprints.Refused("unknown profile")
        return self._signin_runs

    def _record_signin_action(self, profile: str, action: str, outcome: str,
                              by: str = "owner") -> Event:
        appended = self.log.append([signin_run.acted(profile, action, outcome, by)])
        self._fold(appended)
        return appended[0]

    def start_signin(self, profile: str, *, by: "guest.GuestActor | None" = None
                     ) -> tuple[int, signin_run.Link | None]:
        """Start the profile's client login, or join the live one; the attempt and the routed link.

        With `by` (a colleague, #1343) the profile must be one he added and its client is started
        only for him; his refusals carry no profile name.
        Without `by` (the owner) a profile a colleague added is refused: signing it in is his (#1361).
        """
        runs = self._signin_refuse_unless_listed(profile)
        who = "owner" if by is None else by.login
        with self._ingest:
            if by is not None:
                self._guest_account_refusal(by)
                accounts = self._scan_accounts()
                if accounts is None or profile not in self._owned_now(by, accounts):
                    raise sprints.Refused(guest.NO_OWN_SIGNIN_TEXT)
                if profile in self._removing:
                    raise sprints.Refused(guest.ACCOUNT_BUSY_TEXT)
            elif profile in self._removing:
                raise sprints.Refused(account_remove.removing(profile))
            else:
                colleague = self._owners_now().get(profile)
                if colleague is not None:
                    raise sprints.Refused(guest.colleague_signin_text(profile, colleague))
            try:
                started = runs.start(profile)
            except signin_run.StartFailed:
                self._record_signin_action(profile, "start", "failed", who)
                self._publish()
                raise
            if started.fresh:
                attempt = self._record_signin_action(profile, "start", "started", who).seq
                self._signin_live[profile] = attempt
                self._signin_by_run[started.run] = (profile, attempt)
            else:
                self._record_signin_action(profile, "start", "running", who)
                attempt = self._signin_live[profile]
            self._publish()
        link = runs.wait_link(profile)
        if by is not None:
            self._guest_link_still_his(by, runs, profile, attempt)
        return attempt, link

    def _guest_link_still_his(self, by: "guest.GuestActor", runs: signin_run.SignIns, profile: str,
                              attempt: int) -> None:
        """After a link wait: refuse when his access is gone, the run of `attempt` ended or was replaced, or the
        profile is no longer his (the owner removed it and made another of the name while he waited).

        The end callback clears `_signin_live` only after the client's final status read, so the runner's
        own liveness is checked too: a client that has ended hands out no link (#1343).
        """
        with self._ingest:
            self._guest_account_refusal(by)
            if self._own_live_signin(by, runs, attempt) != profile:
                raise sprints.Refused(guest.NO_OWN_SIGNIN_TEXT)

    def signin_link(self, profile: str) -> tuple[int, signin_run.Link | None]:
        """The live run's attempt and routed link, for a page opened after the start; no row, no client."""
        runs = self._signin_refuse_unless_listed(profile)
        with self._ingest:
            attempt = self._signin_live.get(profile)
            if attempt is None or profile not in runs.running():
                raise sprints.Refused(f"no sign-in is running for {profile}")
        link = runs.wait_link(profile)
        with self._ingest:
            if self._signin_live.get(profile) != attempt:
                raise sprints.Refused(f"the sign-in for {profile} changed while waiting for its link")
        return attempt, link

    def add_account(self, name: str) -> tuple[int, signin_run.Link | None]:
        """Create the account through the launcher, then start its sign-in; the attempt and routed link."""
        if self._account_adder is None or self._signin_runs is None or self._signin_reader is None:
            raise sprints.Refused(account_add.UNAVAILABLE)
        reason = account_add.refusal(name)
        if reason is not None:
            raise sprints.Refused(reason)
        with self._adding:
            if name in self._read_profiles():
                raise sprints.Refused(account_add.already_exists(name))
            self._account_adder(name)
            listed = self._read_profiles()
            if name not in listed:
                raise account_add.AddFailed("not_listed")
            with self._ingest:
                self._profiles = listed
                self._profiles_read = True
                self._fold(self.log.append([account_add.added(name)]))
                self._publish()
        self._grant_registered_projects(name)
        self._read_signin_now(name, "add")
        return self.start_signin(name)

    def _guest_account_refusal(self, by: "guest.GuestActor") -> None:
        """Under the ingest lock: refuse a colleague whose access is gone or changed since his request was admitted."""
        text = guest.account_refusal(guest.Policy(self._access, self._tailnet_name), by)
        if text is not None:
            raise sprints.Refused(text)
        if by.epoch is not None and by.epoch != self._guest_epoch:
            raise sprints.Refused(guest.REVOKED_TEXT)

    def _owners_now(self) -> dict[str, str]:
        """Under the ingest lock: the owners map less each profile whose name the last good listing found on
        another directory than the one his add recorded (the whole map before any listing)."""
        seen = self._identities_seen
        if seen is None:
            return dict(self._account_owners)
        return {profile: login for profile, login in self._account_owners.items()
                if self._account_identities.get(profile) in (None, seen.get(profile))}

    def _owned_now(self, by: "guest.GuestActor", accounts: Mapping[str, Path]) -> list[str]:
        """Under the ingest lock: the profiles `by` added and still owns among the listed `accounts`, sorted.

        A profile is his only while its directory is the one his add recorded: one the owner removed
        and made again under the name is not, and a row that recorded no directory proves none, so
        it gives him no write (#1343).
        """
        return sorted(
            profile for profile, owner in self._account_owners.items()
            if owner == by.login and profile in accounts
            and self._account_identities.get(profile) is not None
            and self._account_identities.get(profile) == account_add.identity(accounts[profile]))

    def add_guest_account(self, by: "guest.GuestActor", consent: bool, attempt: int | None = None
                          ) -> tuple[int, signin_run.Link | None]:
        """A colleague's add: sign in again a profile of his, else create one he owns; the attempt and link.

        `consent` False is refused before anything else. With `attempt` (the sign-in his page shows with
        no link yet) nothing is created or started: his own live sign-in of that attempt hands out its
        link, any other attempt is refused with `guest.NO_OWN_SIGNIN_TEXT`. Else, under `_adding`, the
        choice of profile and the checks are made under one `_ingest` block. A new profile is his only once
        this console saw the launcher return for a name it chose after a listing that did not hold it and
        then read the name listed on the very directory the launcher made, its sign-in status read signed out (a
        credential left under a reused name, or a read that fails, makes nothing his): its `account.added` row, with
        his login and that directory's identity (marked by the console as soon as the launcher returned, and an add whose exclusive marker could not be
        written is refused, so a directory made later under the name, whatever inode it gets, holds no marker), is appended in the block
        that stores that second listing, with no access check between. A listing that cannot be read creates and records nothing; a launcher
        that fails leaves its name reserved and unowned, whatever a later listing shows; a launcher that
        returned but whose listing could not be read keeps the name and the directory's identity for his
        retry, which takes the profile only if its directory is still that one, else drops the name and
        makes another; with no other profile listed there is no directory to mark at once, so a listing that fails
        after the launcher returned leaves the profile unowned and his retry makes another (#1343, ADR-console-087).
        """
        if not consent:
            raise sprints.Refused(guest.CONSENT_TEXT)
        if self._account_adder is None or self._signin_runs is None or self._signin_reader is None:
            raise sprints.Refused(guest.ACCOUNT_UNAVAILABLE_TEXT)
        runs = self._signin_runs
        if attempt is not None:
            with self._ingest:
                self._guest_account_refusal(by)
                profile = self._own_live_signin(by, runs, attempt)
            link = runs.wait_link(profile)
            self._guest_link_still_his(by, runs, profile, attempt)
            return attempt, link
        with self._adding:
            with self._ingest:
                self._guest_account_refusal(by)
                accounts = self._scan_accounts()
                if accounts is None:
                    raise account_add.AddFailed("unavailable")
                own = self._owned_now(by, accounts)
                live = [p for p in own if p in self._signin_live and p in runs.running()]
                target = max(live, key=lambda p: self._signin_live[p], default=None)
                if target is None:
                    target = next((p for p in own if getattr(
                        self._signins.get(p), "state", None) != "signed_in"), None)
                if target is None:
                    pending = next(((n, kept[1]) for n, kept in sorted(self._guest_made.items())
                                    if kept[0] == by.login), None)
                    if pending is not None and (pending[0] not in accounts or pending[1] is None
                                                or account_add.identity(accounts[pending[0]])
                                                != pending[1]):
                        del self._guest_made[pending[0]]
                        pending = None
                    if pending is not None:
                        name, recorded = pending
                    else:
                        name = account_add.guest_name(
                            set(accounts) | set(self._account_owners) | set(self._accounts_added)
                            | self._guest_tried | set(self._guest_made))
                        self._guest_tried.add(name)
                        recorded = None
                        root = next((d.parent for d in accounts.values()), None)
            if target is None:
                if pending is None:
                    self._account_adder(name)
                    recorded = None if root is None else account_add.mark(root / name)
                    if root is not None and recorded is None:
                        # The exclusive marker was not written, so a marker found later is not the one this
                        # add made: the name stays reserved and unowned.
                        raise account_add.AddFailed("not_listed")
                    self._guest_made[name] = (by.login, recorded)
                accounts = self._scan_accounts()
                if accounts is None:
                    if recorded is None:
                        del self._guest_made[name]
                    raise account_add.AddFailed("not_listed")
                if recorded is None and root is None and name in accounts:
                    bound = account_add.mark(accounts[name])  # no other profile showed where to mark early
                else:
                    bound = account_add.identity(accounts[name]) if name in accounts else None
                if bound is None or (recorded is not None and bound != recorded):
                    del self._guest_made[name]
                    raise account_add.AddFailed("not_listed")
                # A fresh credential slot only: a name the owner removed with the CLI can still find the
                # launcher's keychain entry of the earlier profile, which must not become his.
                status = self._read_signin_now(name, "add", named=False)
                if status is None or status.state != "signed_out":
                    del self._guest_made[name]
                    raise account_add.AddFailed("not_listed")
                with self._ingest:
                    self._profiles = frozenset(accounts)
                    self._profiles_read = True
                    if self._identities_seen is not None:
                        # The listing above saw the directory before its marker was written: the marked
                        # identity is published with the row, or the owner's start would find it unowned (#1361).
                        self._identities_seen[name] = bound
                    self._fold(self.log.append([account_add.added(name, by=by.login, identity=bound)]))
                    del self._guest_made[name]
                    self._publish()
                target = name
                # Still under `_adding`: another add of his cannot pick the new profile and start its
                # client before this one has granted the folder trust.
                self._grant_registered_projects(target, named=False)
        return self.start_signin(target, by=by)

    def _grant_registered_projects(self, name: str, *, named: bool = True) -> None:
        """Grant a page-added profile every registered project's folder trust (#1078).

        Runs after the adder returned, so the add deadline bounds creation only, and before the
        sign-in starts. Nothing here fails the add: an unreadable registry grants nothing.
        """
        entries = register.read_fleet(self.registry)
        if entries is None:
            if os.path.lexists(self.registry):
                print(f"console: trust_account_registry_unreadable{' ' + name if named else ''}",
                      file=sys.stderr)
            return
        found = [d for d in self._dirs() if sessions.account_name(d) == name]
        if not found:
            return
        for entry in entries:
            try:
                self._grant_trust("account", entry["root"], entry["project_id"],
                                  profiles=[(name, found[0] / ".claude.json")], named=named)
            except Exception as error:
                print(f"console: trust_account_failed {name + ' ' if named else ''}"
                      f"{type(error).__name__}", file=sys.stderr)

    def _grant_at_start(self) -> None:
        """Grant every registered project's folder trust in every target, once (#1183).

        Runs on `TRUST_START_THREAD` and holds no lock of its own: `_grant_trust` takes `_ingest`
        only around its bookkeeping, and every write goes through the folder-trust writer lock.
        Stops between projects once `close` began; one failing project does not stop the rest.
        """
        entries = register.read_fleet(self.registry)
        if entries is None:
            if os.path.lexists(self.registry):
                print("console: trust_start_registry_unreadable", file=sys.stderr)
            return
        for entry in entries:
            if self._stop.is_set():
                return
            try:
                self._grant_trust(folder_trust.START_CAUSE, entry["root"], entry["project_id"])
            except Exception as error:
                print(f"console: trust_start_failed {entry['project_id']} {type(error).__name__}",
                      file=sys.stderr)

    def register_project(self, path: str, *, unless_open: bool = False) -> None:
        """Dispatch the adoption plan of a repository; refusals are `sprints.Refused`.

        With `unless_open`, a registration the owner's view shows open refuses it (#1334).
        """
        if self._adopter is None:
            raise sprints.Refused(register.UNAVAILABLE)
        entries = register.read_fleet(self.registry)
        if entries is None:
            if os.path.lexists(self.registry):
                raise sprints.Refused(register.registry_unreadable())
            entries = []
        reason, root = register.refusal(path, entries, home=os.environ.get("HOME", ""))
        if reason is not None:
            raise sprints.Refused(reason)
        with self._ingest:
            if self._registering is not None:
                raise sprints.Refused(register.running(register.name_of(self._registering)))
            if unless_open and register.open_shown(
                    derive_view(**self._view_inputs())["registration"]):
                raise sprints.Refused(register.OPEN_SHOWN)
            self._admit_run(str(root))
            self._announce_run()
        try:
            self._dispatch(lambda: self._run_registration(str(root), entries))
        except BaseException:
            with self._ingest:
                self._end_run()
                self._publish()
            raise

    def confirm_registration(self, root: str, choice: str) -> None:
        """Answer the Register card or the failure card of a repository; refusals are `sprints.Refused`."""
        if self._adopter is None:
            raise sprints.Refused(register.UNAVAILABLE)
        with self._ingest:
            latest = self._check_answerable(root, choice)
            if choice == register.LATER_VALUE:
                self._fold(self.log.append([register.ended(register.dismissed(latest))]))
                self._publish()
                return
        entries = register.read_fleet(self.registry)
        if entries is None:
            if os.path.lexists(self.registry):
                raise sprints.Refused(register.registry_unreadable())
            entries = []
        reason, _ = register.refusal(root, entries, home=os.environ.get("HOME", ""))
        if reason is not None:
            raise sprints.Refused(reason)
        project = latest["project_id"] or register.name_of(root)
        with self._ingest:
            if self._check_answerable(root, choice)["at"] != latest["at"]:
                raise sprints.Refused(register.NOT_WAITING)
            self._admit_run(root)
            self._announce_run()

        remote = latest["remote"] if isinstance(latest.get("remote"), str) else None

        def run() -> None:
            if choice in (register.TRY_VALUE, register.UPDATE_VALUE):
                self._run_registration(root, entries, update=choice == register.UPDATE_VALUE)
                return
            try:
                self._grant_trust("register", root, project)
            except Exception as error:
                print(f"console: trust_grant_failed {type(error).__name__}", file=sys.stderr)
            self._run_registration(root, entries, confirmed=True,
                                   answers=latest["answered"], draft=latest["draft"], remote=remote)

        try:
            self._dispatch(run)
        except BaseException:
            with self._ingest:
                self._end_run()
                self._publish()
            raise

    def cancel_registration(self, root: str, *, restore: bool = False) -> None:
        """Cancel the shown registration of `root` before apply; refusals are `sprints.Refused`.

        With `restore` the page gets back the registration shown before it (#1334).

        Every failed apply of the root is cleaned and forgotten, not only the shown plan's: a shown
        failure can carry no plan id while an earlier attempt still keeps its copy (#1088).

        The answer reads the published evidence card, so it waits, holding no lock, until the view is drawn
        from every write stored before the cancel (#2537, ADR-console-125): the answer is the one a
        synchronous rebuild gives. The wait is bounded by `view_wait`; when it passes the cancel is refused, since the
        card it would read is not drawn from those writes (ADR-console-126).
        """
        if not self.need_view():
            raise sprints.Refused(VIEW_NOT_DRAWN)
        with self._ingest:
            latest = self._cancellable(root)
            failed = self._failed_applies(root)
        pending = [plan_id for plan_id in failed if approve.left_behind(plan_id, root)]
        if pending:
            with self._ingest:
                if self._cancellable(root) is not latest:
                    raise sprints.Refused(register.NOT_WAITING)
                self._admit_run(root)
                self._announce_run()
            try:
                if self._adopter is None:
                    refused = True
                else:
                    refused = any("error" in self._adopter.discard(plan_id, cancel=self._stop)
                                  for plan_id in pending)
            except register.RunFailed:
                refused = True
            except BaseException:
                with self._ingest:
                    self._end_run()
                    self._publish()
                raise
            # The reservation stays through the log append: a registration admitted between the
            # discard and the row would otherwise find the copy gone and no cancellation (#1330).
            with self._ingest:
                try:
                    if refused:
                        raise sprints.Refused(register.CANCEL_DISCARD_FAILED)
                    self._record_cancel(root, latest, held=True, restore=restore)
                finally:
                    self._end_run()
                    self._publish()
            return
        with self._ingest:
            self._record_cancel(root, latest, held=False, restore=restore)
            self._publish()

    def _record_cancel(self, root: str, latest: dict, *, held: bool, restore: bool = False) -> None:
        """Append the cancellation rows of `root`; `held` is the caller's own reservation; `_ingest` held."""
        if self._cancellable(root, held=held) is not latest:
            raise sprints.Refused(register.NOT_WAITING)
        plan_ids = [latest["plan_id"], *(one for one in self._failed_applies(root)
                                         if one != latest["plan_id"])]
        self._cancelled[root] = self._cancelled.get(root, 0) + 1
        self._fold(self.log.append([register.cancelled_row(root, one, restore and index == 0)
                                    for index, one in enumerate(plan_ids)]))
        self._answer_refusal = None

    def _failed_applies(self, root: str) -> list[str]:
        """The plan ids of `root` whose apply failed, held under the ingest lock."""
        return sorted(plan_id for plan_id, found in self._adoptions.items()
                      if found["root"] == root and found["step"] == "apply_failed")

    def _cancellable(self, root: str, *, held: bool = False) -> dict:
        """The shown registration of `root` when it may be cancelled, held under the ingest lock.

        `held` is a cancel that keeps its own reservation, which is not another run.
        """
        if self._registering is not None and not held:
            raise sprints.Refused(register.running(register.name_of(self._registering)))
        latest = self._registration
        if latest is None or latest["root"] != root:
            raise sprints.Refused(register.NOT_WAITING)
        if not register.cancellable(latest, self._adoptions.get(latest["plan_id"])):
            raise sprints.Refused(register.CANCEL_REFUSED)
        with self._published:
            unseen = self._evidence_card is not None and self._delivered < self._evidence_card[1]
        if unseen:
            raise sprints.Refused(register.CANCEL_UNSEEN)
        return latest

    def _check_answerable(self, root: str, choice: str) -> dict:
        """The registration row `choice` answers for `root`, held under the ingest lock.

        `register` answers the waiting row, `try_again` the failing one, `update` the behind row and
        `not_now` the waiting, the failing or the behind one.
        """
        if self._registering is not None:
            raise sprints.Refused(register.running(register.name_of(self._registering)))
        latest = self._registration
        if latest is None or latest["root"] != root:
            raise sprints.Refused(register.NOT_WAITING)
        asks = ((choice in (register.CONFIRM_VALUE, register.LATER_VALUE) and register.waiting(latest))
                or (choice in (register.TRY_VALUE, register.LATER_VALUE) and register.failing(latest))
                or (choice in (register.UPDATE_VALUE, register.LATER_VALUE)
                    and register.behind_waiting(latest)))
        if not asks:
            raise sprints.Refused(register.NOT_WAITING)
        return latest

    def _run_registration(self, root: str, entries: list[dict], *, confirmed: bool = False,
                          answers: list[dict] | None = None, draft: list[dict] | None = None,
                          update: bool = False, remote: str | None = None) -> None:
        """Plan and, when confirmed, register; a confirmed run plans with the waiting row's answers.

        A fresh run compares the checkout with its remote first (#1233, ADR-console-070): a checkout
        behind a remote that has a contract is one `behind` row and nothing else runs; `update` moves
        the checkout forward first. A confirmed run and an answer run never compare; a confirmed run
        keeps the waiting row's `remote` sentence, as an answer run does, because it still uses the
        checkout that was never compared.

        The Register card can follow an answer run, and a plan without those answers goes back to
        `reconcile` (a `retain` answer adds no operation), so `register` would never run.
        """
        verb = "plan"
        unread = False
        try:
            left = self._discard_left(root)
            if left is not None:
                self._log_registration_error({"root": root, "verb": "discard",
                                              "error": left["error"]})
                payload = register.summary(root, left)
            else:
                done = None
                if update:
                    done = self._checkout_updater(root, cancel=self._stop)
                    self._log_checkout(root, "update", done.failure)
                    if self._stop.is_set():
                        raise register.RunFailed("cancelled")
                if done is not None and done.reason is not None:
                    payload = register.update_failed(root, done.reason)
                else:
                    seen = None if confirmed else self._checkout_reader(root, cancel=self._stop)
                    if seen is not None:
                        self._log_checkout(root, "compare", seen.failure)
                    if self._stop.is_set():
                        raise register.RunFailed("cancelled")
                    unread = seen is not None and seen.state == checkout_remote.UNREADABLE
                    if seen is not None and seen.state == checkout_remote.BEHIND:
                        payload = register.behind(root, seen.behind, seen.contract)
                    elif not os.path.lexists(os.path.join(root, ".agents/project.json")):
                        reading = self._draft_reader(root)
                        fields = contract_draft.draft(root, reading)
                        payload = self._plan_draft(root, fields, [])
                    else:
                        proposal = []
                        if draft is None and answers is None and not confirmed:
                            proposal = contract_draft.reconcile_fields(
                                root, self._hook_reader(root))
                        start = draft if draft is not None else (proposal or None)
                        plan = (self._plan_with(root, start, answers or [])
                                if answers or start else self._adopter.plan(root, cancel=self._stop))
                        report = None
                        if confirmed and plan.get("plan", {}).get("outcome") == "no_change":
                            verb = "register"
                            report = self._adopter.register(root, cancel=self._stop)
                        self._log_registration_failure(root, plan, report)
                        payload = (register.summary(
                            root, plan, report, draft=contract_draft.carried(proposal, plan))
                            if proposal else register.summary(root, plan, report))
        except register.RunFailed as error:
            self._log_registration_error({"root": root, "verb": verb, "failure": error.kind,
                                          "cause": repr(error.__cause__)})
            payload = register.failed(root, error.kind, verb)
        except Exception as error:
            self._log_registration_error({"root": root, "verb": verb,
                                          "exception": type(error).__name__,
                                          "detail": str(error)})
            traceback.print_exception(error, file=sys.stderr)
            payload = register.failed(root, type(error).__name__, verb)
        payload = register.hooks_noted(payload, self._stop)
        if unread:
            payload = register.unread(payload)
        elif remote is not None:
            payload = {**payload, "remote": remote}
        with self._ingest:
            try:
                if not self._closed:
                    self._fold(self.log.append([register.ended(payload)]))
            finally:
                self._end_run()
            if not self._closed:
                self._publish()
        if not self._closed:
            self.refresh()
        print(f"console: registration_ended {payload['result']}", file=sys.stderr)

    @staticmethod
    def _log_registration_error(record: dict) -> None:
        print(f"console: registration_error {json.dumps(record, sort_keys=True)}", file=sys.stderr)

    def _log_checkout(self, root: str, verb: str, failure: checkout_remote.Failure | None) -> None:
        """Git's own words of a failed comparison or update, before the page shows plain ones."""
        if failure is not None:
            self._log_registration_error({"root": root, "verb": verb, "step": failure.step,
                                          "detail": failure.detail})

    def _log_registration_failure(self, root: str, plan: Mapping, report: Mapping | None) -> None:
        """The child's own words of a failed plan or registration, before the page shows plain ones."""
        if "error" in plan:
            self._log_registration_error({"root": root, "verb": "plan", "error": plan["error"]})
        elif report is not None and report.get("registered") is not True:
            self._log_registration_error({"root": root, "verb": "register", "report": report})

    def answer_plan(self, plan_id: str, question: str, subject: str, value: str) -> None:
        """Plan the shown registration again with one more answer; refusals are `sprints.Refused`."""
        if self._adopter is None:
            raise sprints.Refused(plan_questions.UNAVAILABLE)
        with self._ingest:
            if (text := self._away_refusal()) is not None:
                raise sprints.Refused(text)
            if self._registering is not None:
                raise sprints.Refused(register.running(register.name_of(self._registering)))
            latest = self._registration
            if latest is None or latest["plan_id"] != plan_id:
                raise sprints.Refused(plan_questions.STALE)
            adopted = self._adoptions.get(plan_id)
            if adopted is not None and not register.plans_again(adopted["step"],
                                                                adopted["pull_state"]):
                raise sprints.Refused(plan_questions.ADOPTED)
            root = latest["root"]
            changed = None
            if question == contract_draft.QUESTION_ID:
                if latest["draft"] is None:
                    raise sprints.Refused(contract_draft.NO_DRAFT)
                changed, refusal = contract_draft.set_value(latest["draft"], subject, value)
                if refusal is not None:
                    raise sprints.Refused(refusal)
                answers = list(latest["answered"])
            else:
                answers = [*latest["answered"], {"id": question, "subject": subject, "value": value}]
            asked = {"id": question, "subject": subject}
            draft = latest["draft"]
            remote = latest["remote"] if isinstance(latest.get("remote"), str) else None
            self._admit_run(root)
            self._answering = True
            self._answer_refusal = None
            self._announce_run()
        try:
            self._dispatch(lambda: self._run_answer(root, plan_id, answers, asked, draft, changed, remote))
        except BaseException:
            with self._ingest:
                self._end_run()
                self._answering = False
                self._publish()
            raise

    def _discard_left(self, root: str) -> dict | None:
        """Remove every copy a failed apply of `root` kept; the first failure's error document.

        A plan run of the root leaves those copies behind, so each is discarded first (#1088).
        With none kept, no child runs.
        """
        with self._ingest:
            plan_ids = sorted(plan_id for plan_id, found in self._adoptions.items()
                              if found["root"] == root and found["step"] == "apply_failed")
        for plan_id in plan_ids:
            if self._stop.is_set():
                # A run queued behind a kept copy starts no cleanup once the console stops (#1330).
                raise register.RunFailed("cancelled")
            if not approve.left_behind(plan_id, root):
                continue
            try:
                result = self._adopter.discard(plan_id, cancel=self._stop)
            except register.RunFailed:
                result = {"error": {
                    "code": "adopt_failure", "repair_id": approve.DISCARD_REPAIR,
                    "violations": [{"pointer": "", "message": approve.DISCARD_REASON}]}}
            if "error" in result:
                return result
        return None

    def _write_draft(self, fields: list[dict]) -> Path:
        directory = agent_platform.ensure_directory(agent_platform.state_root() / "console" / "drafts")
        handle, name = tempfile.mkstemp(dir=directory, suffix=".json")
        try:
            with os.fdopen(handle, "w") as stream:
                stream.write(json.dumps(contract_draft.contract(fields), sort_keys=True))
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise
        return Path(name)

    def _plan_with(self, root: str, fields: list[dict] | None, answers: list[dict]) -> dict:
        """The adopter's plan: the drafted contract as a file that is gone when it returns, or an amendment's command (#1333)."""
        if fields is None:
            return self._adopter.plan(root, cancel=self._stop, answers=answers)
        if contract_draft.amends(fields):
            command = contract_draft.environment(fields)
            if command is None:
                return self._adopter.plan(root, cancel=self._stop, answers=answers)
            return self._adopter.plan(root, cancel=self._stop, answers=answers,
                                      environment=command)
        path = self._write_draft(fields)
        try:
            return self._adopter.plan(root, cancel=self._stop, answers=answers, contract=str(path))
        finally:
            path.unlink(missing_ok=True)

    def _plan_draft(self, root: str, fields: list[dict], answers: list[dict],
                    *, refusals: bool = False) -> dict:
        """The row of a drafted checkout: its open cards, else its plan (ADR-console-031).

        A saved draft without facts gets them from a fresh reading first. With `refusals`, a plan error
        that names no drafted or derived value is the plan document, not a failed row.
        """
        if contract_draft.open_fields(fields):
            return register.drafting(root, fields, answers)
        if not contract_draft.amends(fields) and not contract_draft.has_facts(fields):
            fields = contract_draft.with_facts(fields, self._draft_reader(root), root)
        plan = self._plan_with(root, fields, answers)
        if "error" in plan:
            refused = contract_draft.refused_field(plan["error"])
            if refused is not None:
                return register.drafting(
                    root, contract_draft.mark_refused(fields, *refused), answers)
            if refusals and not contract_draft.fact_refused(plan["error"]):
                return plan
            self._log_registration_error({"root": root, "verb": "plan", "error": plan["error"]})
        return register.summary(root, plan, None, draft=contract_draft.carried(fields, plan))

    def _run_answer(self, root: str, plan_id: str, answers: list[dict], asked: dict,
                    draft: list[dict] | None = None, changed: list[dict] | None = None,
                    remote: str | None = None) -> None:
        """Plan again with one more answer; the row keeps the shown row's `remote` sentence (#1233).

        The sentence says the registration used a checkout whose remote was never read, which stays
        true of every later plan of that run.
        """
        payload = None
        text = None
        try:
            left = self._discard_left(root)
            if left is not None:
                self._log_answer_error({"root": root, "discard": left["error"]})
                payload = register.summary(root, left)
            else:
                if changed is not None:
                    result = self._plan_draft(root, changed, answers, refusals=True)
                else:
                    result = self._plan_with(root, draft, answers)
                    refused = (contract_draft.refused_field(result["error"])
                               if draft is not None and "error" in result else None)
                    if refused is not None:
                        result = register.drafting(
                            root, contract_draft.mark_refused(draft, *refused), answers)
                    elif "error" not in result:
                        result = register.summary(
                            root, result, draft=contract_draft.carried(draft, result))
                if "error" in result:
                    self._log_answer_error({"root": root, "error": result["error"]})
                    text = plan_questions.refusal_text(result["error"])
                else:
                    payload = result if remote is None else {**result, "remote": remote}
        except register.RunFailed as error:
            self._log_answer_error(
                {"root": root, "failure": error.kind, "cause": repr(error.__cause__)})
            text = plan_questions.rerun_failed(
                register.RUN_WORDS.get(error.kind, register.UNEXPECTED))
        except Exception as error:
            self._log_answer_error(
                {"root": root, "exception": type(error).__name__, "detail": str(error)})
            traceback.print_exception(error, file=sys.stderr)
            text = plan_questions.rerun_failed(register.UNEXPECTED)
        payload = register.hooks_noted(payload, self._stop)
        with self._ingest:
            try:
                if payload is not None and not self._closed:
                    self._fold(self.log.append([register.ended(payload)]))
                elif payload is None:
                    self._answer_refusal = {
                        "plan_id": plan_id, "text": text,
                        "id": asked["id"], "subject": asked["subject"]}
            finally:
                self._end_run()
                self._answering = False
            if not self._closed:
                self._publish()
        if not self._closed:
            self.refresh()
        print(f"console: plan_answer_ended {payload['result'] if payload else 'refused'}",
              file=sys.stderr)

    @staticmethod
    def _log_answer_error(record: dict) -> None:
        print(f"console: plan_answer_error {json.dumps(record, sort_keys=True)}", file=sys.stderr)

    def approve_plan(self, plan_id: str) -> None:
        """Apply, push and open the pull request of the shown ready plan; refusals are `sprints.Refused`."""
        if self._adopter is None or self._forge is None:
            raise sprints.Refused(approve.UNAVAILABLE)
        with self._ingest:
            if self._registering is not None:
                raise sprints.Refused(register.running(register.name_of(self._registering)))
            latest = self._registration
            if latest is None or latest["plan_id"] != plan_id:
                raise sprints.Refused(approve.STALE)
            if latest["state"] != "ready":
                raise sprints.Refused(approve.NOT_READY)
            found = self._adoptions.get(plan_id)
            if found is not None and found["step"] == "opened":
                if found["pull_state"] in ("open", "ready", "failing"):
                    raise sprints.Refused(approve.OPENED)
                if found["pull_state"] == "merged":
                    raise sprints.Refused(approve.MERGED)
            root = latest["root"]
            again = latest.get("replan") is True and (found is None or found["step"] == "apply_failed")
            if again:
                answers, draft = list(latest["answered"]), latest["draft"]
                remote = latest["remote"] if isinstance(latest.get("remote"), str) else None
                self._admit_run(root)
                self._answering = True
                self._answer_refusal = None
                self._announce_run()
            else:
                shown = dict(latest)
                adoption = None if found is None else dict(found)
                self._admit_run(root)
                self._approving = True
                self._announce_run()
        if again:
            # A plan made from a draft that held a retired record (#1449) is never applied: approving
            # it plans again from the refreshed draft, and the owner approves the new plan shown.
            try:
                self._dispatch(lambda: self._run_answer(
                    root, plan_id, answers, {"id": "plan-approve", "subject": plan_id}, draft,
                    None, remote))
            except BaseException:
                with self._ingest:
                    self._end_run()
                    self._answering = False
                    self._publish()
                raise
            return
        try:
            self._approval_dispatch(lambda: self._run_approval(root, shown, adoption))
        except BaseException:
            with self._ingest:
                self._end_run()
                self._approving = False
                self._publish()
            raise

    @staticmethod
    def _log_approval_error(record: dict) -> None:
        print(f"console: plan_approve_error {json.dumps(record, sort_keys=True)}", file=sys.stderr)

    def _log_forge_error(self, stage: str, error: BaseException, where: dict) -> None:
        record = {"stage": stage, **where}
        if isinstance(error, ForgeError):
            record.update({"code": error.code, "detail": error.detail,
                           "transient": error.transient})
            self._log_approval_error(record)
            return
        record.update({"exception": type(error).__name__, "detail": str(error)})
        self._log_approval_error(record)
        traceback.print_exception(error, file=sys.stderr)

    def _step(self, shown: Mapping, plan_id: str, root: str, step: str, **members) -> dict:
        payload = {"by": "owner", "plan_id": plan_id, "root": root,
                   "project_id": shown["project_id"], "step": step, "branch": None,
                   "commit": None, "base": None, "pull_request": None, "reason": None,
                   "note": None, "kept": None, "evidence": None, **members}
        approve.step_row(payload)
        return payload

    def _grant_trust(self, cause: str, root: str, project: str,
                     profiles: Sequence[tuple[str, Path]] | None = None,
                     slot: str | None = None, epoch: int | None = None,
                     named: bool = True) -> list[tuple[str, str]]:
        """Grant the folder's client trust in every target and log one `trust.granted` row.

        The key is read from `root` every time. The row names the key, or `slot` when the caller
        answers a failed row (a failure whose key never resolved names the checkout path, and the
        retry must clear that very pair). A result for a profile that no longer exists when the row
        is published is dropped, so an account removal that finished first leaves no card behind.

        The row is kept even when `close` has begun, the files being written already; a grant that
        starts after `close` began writes nothing. `close` waits for every grant under way.

        With `named` False the stderr line of a failed write carries no profile name (a colleague's
        profile, #1343).

        A retry passes the `epoch` it read of the root's cancellations (#1088): once the owner has
        cancelled the root's registration, nothing is written and no row is logged, so a Check again
        that was under way cannot bring the cancelled card back.
        """
        with self._ingest:
            if self._closed:
                print("console: trust_grant_skipped closing", file=sys.stderr)
                return []
            if epoch is not None and self._cancelled.get(root, 0) != epoch:
                print("console: trust_grant_skipped cancelled", file=sys.stderr)
                return []
            self._grants_running += 1
        try:
            found = (folder_trust.targets(self._trust_home, self._dirs())
                     if profiles is None else list(profiles))
            if not found:
                return []
            key = folder_trust.trust_key(root)
            results = []
            for name, path in found:
                if key is None:
                    results.append((name, folder_trust.FAILED))
                    continue
                try:
                    results.append((name, self._trust_granter(path, key)))
                except Exception as error:
                    print(f"console: trust_grant_error {name + ' ' if named else ''}"
                          f"{type(error).__name__}",
                          file=sys.stderr)
                    results.append((name, folder_trust.FAILED))
            named = slot if slot is not None else (
                key if key is not None else os.path.realpath(root))
            with self._ingest:
                if epoch is not None and self._cancelled.get(root, 0) != epoch:
                    print("console: trust_grant_skipped cancelled", file=sys.stderr)
                    return []
                present = self._read_profiles()
                results = [(name, result) for name, result in results
                           if name == "default" or name in present]
                if not results:
                    return []
                row = folder_trust.granted_row(cause, project, named, results)
                self._fold(self.log.append([row]))
                if not self._closed:
                    self._publish()
            counts = [sum(1 for _, result in results if result == one)
                      for one in folder_trust.RESULTS]
            print(f"console: trust_granted {cause} {project} {counts[0]} {counts[1]} {counts[2]}",
                  file=sys.stderr)
            return results
        finally:
            with self._ingest:
                self._grants_running -= 1
                self._grants_done.notify_all()

    def check_trust(self, root: str, profile: str) -> None:
        """Grant the trust again for one failed pair, as the Check again card asks (#1078).

        Refused with `folder_trust.NOT_FAILED` unless a logged `trust.granted` row left
        `(root, profile)` failed and the profile's file is still a target; nothing else is granted.
        """
        with self._ingest:
            failed = self._trust_failures.get((root, profile))
            epoch = self._cancelled.get(root, 0)
        found = [pair for pair in folder_trust.targets(self._trust_home, self._dirs())
                 if pair[0] == profile]
        if failed is None or not found:
            raise sprints.Refused(folder_trust.NOT_FAILED)
        self._grant_trust("check", root, failed["project"], found, slot=root, epoch=epoch)

    def _run_approval(self, root: str, shown: dict, adoption: dict | None) -> None:
        final = None
        try:
            if adoption is None:
                self._grant_trust("apply", root, shown["project_id"] or register.name_of(root))
            final = self._approval_steps(root, shown, adoption)
        except Exception as error:
            self._log_approval_error({"stage": "run", "root": root,
                                      "exception": type(error).__name__, "detail": str(error)})
            traceback.print_exception(error, file=sys.stderr)
        appended = False
        with self._ingest:
            try:
                if final is not None and not self._closed:
                    self._fold(self.log.append([approve.step_row(final)]))
                    appended = True
            finally:
                self._end_run()
                self._approving = False
            if not self._closed:
                self._publish()
        if not self._closed:
            self.refresh()
        print(f"console: plan_approve_ended {final['step'] if appended else 'stopped'}",
              file=sys.stderr)

    def _append_applied(self, payload: dict) -> None:
        # Apply has already made its branch, so its row is kept even when `close` has begun: the
        # log is closed only after every approval worker is joined.
        with self._ingest:
            self._fold(self.log.append([approve.step_row(payload)]))
            if not self._closed:
                self._publish()

    def _approval_steps(self, root: str, shown: dict, adoption: dict | None) -> dict | None:
        """The run's stages; the payload of the last row to append, or None when stopped."""
        stop = self._stop
        plan_id = shown["plan_id"]
        name = register.name_of(root)
        acknowledge = approve.acknowledges(shown)
        resume = adoption is not None and adoption["step"] in approve.RESUMABLE
        again = adoption is not None and adoption["step"] == "apply_failed"
        if resume:
            branch, commit, base = adoption["branch"], adoption["commit"], adoption["base"]
        else:
            try:
                result = self._adopter.apply(plan_id, cancel=stop, acknowledge_deletions=acknowledge,
                                             discard_retained=again)
            except register.RunFailed as error:
                self._log_approval_error({"stage": "apply", "root": root, "plan_id": plan_id,
                                          "failure": error.kind, "cause": repr(error.__cause__)})
                reason, note = approve.run_failure(name, error.kind)
                return self._step(shown, plan_id, root, "apply_failed",
                                         reason=approve.reason_of(reason), note=note)
            except Exception as error:
                self._log_approval_error({"stage": "apply", "root": root, "plan_id": plan_id,
                                          "exception": type(error).__name__,
                                          "detail": str(error)})
                traceback.print_exception(error, file=sys.stderr)
                reason, note = approve.run_failure(name, type(error).__name__)
                return self._step(shown, plan_id, root, "apply_failed",
                                         reason=approve.reason_of(reason), note=note)
            if "error" in result:
                self._log_approval_error({"stage": "apply", "root": root, "plan_id": plan_id,
                                          "error": result["error"]})
                kept = approve.retained(plan_id)
                reason, note = approve.apply_failure(name, result["error"], kept)
                evidence = approve.commit_evidence(result["error"], kept)
                return self._step(shown, plan_id, root, "apply_failed",
                                         reason=approve.reason_of(reason), note=note, kept=kept,
                                         evidence=evidence)
            branch, commit = result["branch"], result["commit"]
            base = result.get("integration_branch")
            self._append_applied(self._step(
                shown, plan_id, root, "applied", branch=branch, commit=commit, base=base))
        if stop.is_set():
            return None
        where = {"root": root, "plan_id": plan_id, "branch": branch, "base": base}
        if not (resume and adoption["step"] == "open_failed"):
            try:
                self._pusher(root, branch, commit, cancel=stop)
            except approve.PushFailed as error:
                self._log_approval_error({"stage": "push", "root": root, "plan_id": plan_id,
                                          "branch": branch, "reason": error.reason,
                                          "detail": error.detail})
                return self._step(
                    shown, plan_id, root, "push_failed", branch=branch, commit=commit, base=base,
                    reason=error.reason, note=approve.PUSH_NOTE)
        if stop.is_set():
            return None
        slug = self._slug_of(root)
        pushed = {"branch": branch, "commit": commit, "base": base}
        if slug is None:
            return self._step(
                shown, plan_id, root, "open_failed", **pushed, reason=approve.NO_SLUG,
                note=approve.NO_SLUG_NOTE)
        if base is None:
            return self._step(
                shown, plan_id, root, "open_failed", **pushed, reason=approve.NO_BASE,
                note=approve.NO_BASE_NOTE)
        try:
            pull, error = self._pull_request(slug, branch, base, name, shown, stop, where)
        except approve.Cancelled:
            return None
        if pull is None:
            reason, note = approve.forge_failure(error, base)
            return self._step(shown, plan_id, root, "open_failed", **pushed,
                                     reason=approve.reason_of(reason), note=note)
        return self._step(shown, plan_id, root, "opened", **pushed, pull_request=pull)

    def _pull_request(self, slug: str, branch: str, base: str, name: str, shown: Mapping,
                      stop: threading.Event, where: dict) -> tuple[dict | None, Exception | None]:
        """The branch's pull request, found or opened; (None, the failure) when neither worked.

        One found before the console tried to open any is not the console's, whatever its words say
        (a person can open one with the same title and plan sentence); one found after its own open
        failed is the console's only when it carries the console's title, its plan sentence and the
        marker of this create attempt (a token made here, fresh for the attempt, and never stored: a
        person's pull request opened at the same time cannot carry it, and a restart before the
        console recorded the pull request leaves it not established, so Merge is not offered).
        """
        try:
            found = self._forge.find_pull_request(slug, branch, base, cancel=stop)
        except approve.Cancelled:
            raise
        except Exception as error:
            self._log_forge_error("find", error, where)
            return None, error
        plan_id = shown["plan_id"]
        if found is not None:
            return self._recorded(found, False), None
        attempt = uuid.uuid4().hex
        try:
            return self._recorded(self._forge.open_pull_request(
                slug, branch, base, approve.title(name), approve.body(shown, attempt),
                cancel=stop), True), None
        except approve.Cancelled:
            raise
        except Exception as error:
            self._log_forge_error("open", error, where)
            failure = error
        try:
            found = self._forge.find_pull_request(slug, branch, base, cancel=stop)
        except approve.Cancelled:
            raise
        except Exception as error:
            self._log_forge_error("find", error, where)
            found = None
        if found is None:
            return None, failure
        return self._recorded(found, approve.console_made(found, name, plan_id, attempt)), None

    @staticmethod
    def _recorded(pull: Mapping, created: bool) -> dict:
        """The pull request as the opened step stores it: its link, whether the console made it and the forge's id."""
        recorded = {"number": pull["number"], "url": pull["url"], "created": created}
        if "id" in pull:
            recorded["id"] = pull["id"]
        return recorded

    def remove_account(self, profile: str, typed: str) -> None:
        """Sign the profile out, then remove it through the launcher; refusals are `sprints.Refused`.

        The profile is marked as being removed from the checks until the removal ends, the
        console's own probes and client runs under it (manager launches, nudges, wakes, stops and
        sign-in status reads) already in flight are waited for, and no
        ingest lock is held while the sign-out or the launcher runs.
        """
        if (self._signer_out is None or self._account_remover is None
                or self._signin_reader is None):
            raise sprints.Refused(account_remove.UNAVAILABLE)
        if typed != profile:
            raise sprints.Refused(account_remove.MISMATCH)
        self._remove_profiles([profile], "owner", lambda _: None)

    def sign_out_account(self, profile: str, sprint_id: str | None = None) -> None:
        """The owner signs a colleague's account out and keeps it his; refusals are `sprints.Refused`.

        With `sprint_id` (the account-out card's, #2400) the sprint must still wait on `profile`'s reset with another
        account having room, else `account_remove.CARD_STALE`, so a stale click signs no one out."""
        if self._signer_out is None:
            raise sprints.Refused(account_remove.SIGNOUT_UNAVAILABLE)

        def check(name: str) -> None:
            self._colleague_only(name)
            if sprint_id is not None:
                self._card_current(sprint_id, name)
        self._sign_out_profiles([profile], "owner", check)

    def _card_current(self, sprint_id: str, profile: str) -> None:
        """Under the ingest lock: refuse unless the card still names Sign out: the sprint is open and not stopping, its
        manager is on `profile`, it waits on its account's reset, another account has room for it, and neither a move
        is offered (the card would then name Move). The no-progress mark does not change it (#2418)."""
        sprint = self._sprints.get(sprint_id)
        if (sprint is None or sprint.manager is None or self._manager_profile(sprint) != profile
                or not self._awaits_reset(sprint) or self._move_target(sprint) is None):
            raise sprints.Refused(account_remove.CARD_STALE)
        note = self._move_note(sprint, int(self._clock() * 1000))
        if note is not None and note.offer:
            raise sprints.Refused(account_remove.CARD_STALE)

    def profile_named(self, profile: str) -> bool:
        """Whether a stderr line may name `profile`: never a colleague's (#1343, #1345)."""
        with self._ingest:
            return profile not in self._account_owners

    def _colleague_only(self, profile: str) -> None:
        """Under the ingest lock: refuse a profile that is not listed or that no colleague added."""
        if profile not in self._read_profiles():
            raise sprints.Refused(account_remove.UNKNOWN)
        if profile not in self._owners_now():
            raise sprints.Refused(account_remove.NOT_COLLEAGUE)

    def _begin_change(self, profile: str, check: Callable[[], None], removal: bool = False
                      ) -> tuple[bool, list[_Move], str | None]:
        """Under `_adding`: check, mark the profile as being removed, drain, reserve the moves.

        One block of the ingest lock holds `check()`, the listed and sign-in checks, the mark and
        the reservations; the drain releases the lock, so `check()` and the listed check run again
        once it ends (the owner may have replaced the directory meanwhile). For a colleague's
        profile each started manager on it is reserved (a `_MoveReservation`) and the colleague
        flag is True; a manager whose launch, nudge or stop is reserved refuses the change as busy,
        and so does a sign-out or a removal while a started manager on it has a stop pending or a
        closing report to give, or a withdrawn sprint's stop is pending (its profile is not
        recorded): that manager would keep running on the account the change leaves, and deleting
        the profile would delete the session registry that stop reads. A started manager on it
        when there is no stopper refuses the change as busy too. The third value is the identity
        of the profile's directory as verified here (None when it carries none): every destructive
        step that follows is bound to it (`_still_bound`).
        """
        with self._ingest:
            check()
            if profile not in self._read_profiles():
                raise sprints.Refused(account_remove.UNKNOWN)
            if self._signin_runs is not None and profile in self._signin_runs.running():
                raise sprints.Refused(account_remove.running(profile))
            self._removing.add(profile)
            self._note_choice(self._session_choice(self._read_profiles()))
            if not self._idle.wait_for(
                    lambda: profile not in self._probing and self._client_live[profile] == 0,
                    timeout=account_remove.DRAIN_TIMEOUT):
                raise sprints.Refused(account_remove.busy(profile))
            check()
            if profile not in self._read_profiles():
                raise sprints.Refused(account_remove.UNKNOWN)
            colleague = profile in self._owners_now()
            bound = (self._identities_seen or {}).get(profile)
            if not colleague:
                return colleague, [], bound
            on_profile = [
                sprint for sprint in self._sprints.values()
                if sprint.manager is not None and sprint.manager.state == sprints.STARTED
                and sprint.manager.profile == profile]
            found = [sprint for sprint in on_profile
                     if sprint.stop_at is None and sprints.ended_at(sprint) is None]
            if self._stopper is None and on_profile:
                raise sprints.Refused(account_remove.busy(profile))
            if any(sprint.sprint_id in self._launching or sprint.sprint_id in self._nudging
                   or sprint.sprint_id in self._stopping for sprint in found) or self._pending or any(
                    self._stoppable(sprint.sprint_id) is not None for sprint in on_profile):
                raise sprints.Refused(account_remove.busy(profile))
            moves = [_Move(sprint.sprint_id,
                           manager.session_name(sprint.project_id, sprint.sprint_id))
                     for sprint in found]
            for move in moves:
                self._launching[move.sprint_id] = move.token
            return colleague, moves, bound

    def _still_bound(self, profile: str, bound: str | None) -> None:
        """Refuse as busy unless `profile`'s directory is still the one `_begin_change` verified.

        The owner can remove a profile and make it again under the name at any time, and the
        launcher acts on a name: each destructive step asks again right before it runs, so a
        replacement is never signed out, stopped or removed in the colleague's place. A
        directory that carried no identity (the owner's own) binds nothing.
        """
        if bound is None:
            return
        with self._ingest:
            if profile not in self._read_profiles() or (self._identities_seen or {}).get(
                    profile) != bound:
                raise sprints.Refused(account_remove.busy(profile))

    def _recheck(self, plan: list, check: Callable[[str], None]) -> None:
        """Under one ingest block, after every profile is marked and drained: check each one again.

        A profile is checked last in the block that marked it, and a later profile's drain releases
        the lock, so the owner may have replaced its directory since: it must still be listed, still
        the verified directory, still of the same ownership and still pass `check`.
        """
        with self._ingest:
            for profile, colleague, _, bound in plan:
                check(profile)
                if profile not in self._read_profiles():
                    raise sprints.Refused(account_remove.UNKNOWN)
                if ((self._identities_seen or {}).get(profile) != bound
                        or (profile in self._owners_now()) != colleague):
                    raise sprints.Refused(account_remove.busy(profile))

    def _read_moved(self, profile: str, moves: list[_Move], colleague: bool = False
                    ) -> Mapping[str, sessions.Observation]:
        """Off the lock: the sessions on `profile` the moves are stopped from.

        A colleague's profile is listed even when the record names no manager on it: a manager the
        record puts on another profile but the listing shows here (ADR-console-087) refuses the
        change as busy, instead of its registry being deleted under a manager nobody stops.

        The listing is conclusive (a session file it cannot read refuses the change as busy, so a
        manager it merely failed to read is never taken for gone). A manager not yet listed on the
        profile refuses the change as busy; so does one whose session is listed on another profile,
        and so does a session of another sprint's manager listed on this profile: the record and the
        listing disagree, so nothing is stopped or launched on a guess.
        """
        if not moves and not (colleague and self._stopper is not None):
            return {}
        try:
            listed = self._conclusive_listing()
        except Exception as error:
            print(f"console: manager_move_failed {type(error).__name__}", file=sys.stderr)
            raise sprints.Refused(account_remove.busy(profile)) from None
        here = {key: one for key, one in listed.items()
                if (one.profile or sessions.DEFAULT_PROFILE) == profile}
        names = {one.name for one in here.values()}
        elsewhere = {one.name for key, one in listed.items() if key not in here}
        now = int(self._clock() * 1000)
        moved = {move.name for move in moves}
        with self._ingest:
            # A restart loses `_settled`: a manager launched before it may not be listed yet, so
            # the console's own start opens the window.
            settled = {move.sprint_id: self._settled.get(move.sprint_id, self._revive_since_ms)
                       for move in moves}
            strays = {manager.session_name(sprint.project_id, sprint.sprint_id)
                      for sprint in self._sprints.values()
                      if sprint.manager is not None and sprint.manager.state == sprints.STARTED
                      and sprint.manager.profile != profile}
        if strays & names - moved:
            raise sprints.Refused(account_remove.busy(profile))
        for move in moves:
            move.shown = move.name in names
            if not move.shown and move.name in elsewhere:
                raise sprints.Refused(account_remove.busy(profile))
            if not move.shown and now - settled[move.sprint_id] < sprints.STOP_SETTLE_MS:
                raise sprints.Refused(account_remove.busy(profile))
        return here

    def _stop_moved(self, moves: list[_Move], listed: Mapping[str, sessions.Observation]) -> bool:
        """Off the lock: stop each moved session the listing shows; whether any stop failed.

        The stopper is called directly: `_stop_one` refuses while the profile is marked. A manager
        whose stop succeeded, or whose session is gone, is to be launched again.
        """
        failed = False
        for move in moves:
            if move.shown:
                try:
                    manager.stop_listed([move.name], lambda: listed, self._stopper)
                except Exception as error:
                    failed = True
                    print(f"console: manager_move_failed {move.sprint_id} "
                          f"{type(error).__name__}", file=sys.stderr)
                    continue
            move.launch = True
        return failed

    def _end_change(self, profile: str, moves: list[_Move]) -> bool:
        """Drop the mark, release the reservations not to be launched, then dispatch the others.

        Whether a launch could not be dispatched: that manager's state is then recorded as failed
        (retryable) and the caller says so.
        """
        with self._ingest:
            if profile in self._removing:
                self._removing.discard(profile)
                self._note_choice(self._session_choice(self._read_profiles()))
                self._idle.notify_all()
            for move in moves:
                if not move.launch:
                    self._release(move.sprint_id, move.token)
        failed = False
        for move in moves:
            if move.launch:
                try:
                    self._dispatch_launch(move.sprint_id)
                except Exception as error:
                    failed = True
                    print(f"console: manager_move_failed {move.sprint_id} "
                          f"{type(error).__name__}", file=sys.stderr)
                    self._record_move_failed(move)
        return failed

    def _record_move_failed(self, move: _Move) -> None:
        """A moved manager whose relaunch could not be dispatched is a failed takeover, which the retry offers again."""
        with self._ingest:
            sprint = self._sprints.get(move.sprint_id)
            if sprint is None or self._stop.is_set():
                return
            self._append_manager(MANAGER_FAILED, sprint.project_id, {
                "sprint_id": move.sprint_id, "reason": MOVE_NOT_STARTED, "takeover": True,
                "goal": sprint.goal}, move.token)

    def _change_profiles(self, profiles: Sequence[str], check: Callable[[str], None], removal: bool,
                         act: Callable[[str, bool, list[_Move], Mapping[str, sessions.Observation],
                                        str | None], None]) -> None:
        """Under `_adding`: check, mark and reserve every profile before changing any, then `act` on each.

        Refusals are raised before anything is changed, so a busy second profile leaves the first
        as it was. `check(profile)` runs first in the ingest block that marks that profile and
        again, for every profile, once all are marked (`_recheck`). Each
        mark is dropped, each reservation ended and each relaunch dispatched on every way out; a
        relaunch that could not be dispatched is `MoveFailed("launch_failed")` when nothing else
        raised.
        """
        with self._adding:
            held: list[tuple[str, list[_Move]]] = []
            failed: list[bool] = []
            try:
                plan = []
                for profile in profiles:
                    entry: tuple[str, list[_Move]] = (profile, [])
                    held.append(entry)
                    colleague, moves, bound = self._begin_change(
                        profile, lambda one=profile: check(one), removal)
                    entry[1].extend(moves)
                    plan.append((profile, colleague, moves, bound))
                self._recheck(plan, check)
                reads = [self._read_moved(profile, moves, colleague)
                         for profile, colleague, moves, _ in plan]
                for (profile, colleague, moves, bound), listed in zip(plan, reads):
                    act(profile, colleague, moves, listed, bound)
            finally:
                failed = [self._end_change(profile, moves) for profile, moves in held]
        if any(failed):
            raise account_remove.MoveFailed("launch_failed")

    def _remove_profiles(self, profiles: Sequence[str], by_login: str,
                         check: Callable[[str], None]) -> None:
        """Sign each profile out, move a colleague's managers off it, then remove it (`check` runs first, under the lock).

        The caller holds neither `_adding` nor the ingest lock; the rows carry `by_login`.
        """
        def act(profile, colleague, moves, listed, bound):
            self._still_bound(profile, bound)
            outcome, kind = self._sign_out_first(profile, by_login)
            if colleague:
                self._record_signin(profile, signin.Status("signed_out", None),
                                    self._signin_ticket(profile))
            self._still_bound(profile, bound)
            if self._stop_moved(moves, listed):
                self._record_removal(profile, "remove_failed", "stop_failed", by_login)
                raise account_remove.RemoveFailed("stop_failed")
            self._still_bound(profile, bound)
            try:
                self._account_remover(profile)
            except account_remove.RemoveFailed as error:
                self._record_removal(profile, "remove_failed", error.kind, by_login)
                raise
            scanned = self._scan_profiles()
            if scanned is None or profile in scanned:
                self._record_removal(profile, "remove_failed", "still_listed", by_login)
                raise account_remove.RemoveFailed("still_listed")
            with self._ingest:
                self._profiles = scanned
                self._profiles_read = True
                rows = []
                if profile in self._excluded:
                    rows.append(exclusion.entry(profile, False))
                if profile == self._pinned:
                    rows.append(pin.entry(profile, False))
                rows.append(account_remove.removed(profile, outcome, kind, by=by_login))
                self._fold(self.log.append(rows))
                self._removing.discard(profile)
                self._publish()
                self._note_choice(self._session_choice(scanned))
        self._change_profiles(profiles, check, True, act)

    def _sign_out_profiles(self, profiles: Sequence[str], by_login: str,
                           check: Callable[[str], None]) -> None:
        """Sign each listed profile out, and move the managers off it when it is a colleague's.

        Refusals are `sprints.Refused`; a failed sign-out is `SignOutFailed` after its `failed`
        row, a manager whose stop failed is `MoveFailed` after the `signed_out` row.
        """
        def act(profile, colleague, moves, listed, bound):
            self._still_bound(profile, bound)
            try:
                self._signer_out(probe.Probe(profile, str(uuid.uuid4()), self._stop))
            except account_remove.SignOutFailed:
                self._record_signout(profile, "failed", by_login)
                raise
            self._record_signout(profile, "signed_out", by_login)
            if colleague:
                self._record_signin(profile, signin.Status("signed_out", None),
                                    self._signin_ticket(profile))
            self._still_bound(profile, bound)
            if self._stop_moved(moves, listed):
                raise account_remove.MoveFailed("stop_failed")
        self._change_profiles(profiles, check, False, act)

    def _record_signout(self, profile: str, outcome: str, by_login: str) -> None:
        with self._ingest:
            if outcome == "signed_out":
                self._begin_generation(profile)
            self._record_signin_action(profile, "signout", outcome, by_login)
            self._publish()

    def _sign_out_first(self, profile: str, by_login: str) -> tuple[str, str | None]:
        """Run the sign-out; the outcome and kind to record when the removal goes on, else raise."""
        try:
            self._signer_out(probe.Probe(profile, str(uuid.uuid4()), self._stop))
        except account_remove.SignOutFailed as error:
            status = self._read_signin_now(profile, "remove",
                                           named=profile not in self._account_owners)
            if status is not None and status.state == "signed_out":
                return "removed_signed_out_already", error.kind
            self._record_removal(profile, "signout_failed", error.kind, by_login)
            raise
        return "removed", None

    def _record_removal(self, profile: str, outcome: str, kind: str, by_login: str) -> None:
        with self._ingest:
            self._fold(self.log.append([account_remove.removed(profile, outcome, kind,
                                                               by=by_login)]))
            self._publish()

    def _send_code_locked(self, profile: str, runs: signin_run.SignIns, code: str,
                          by_login: str) -> None:
        """Under the ingest lock: pass the code to the live client and record it; NotRunning escapes."""
        runs.send_code(profile, code)
        self._record_signin_action(profile, "code", "sent", by_login)
        self._publish()

    def _cancel_locked(self, profile: str, runs: signin_run.SignIns, by_login: str) -> None:
        """Under the ingest lock: cancel the live client and record it; NotRunning escapes."""
        runs.cancel(profile)
        self._record_signin_action(profile, "cancel", "cancelled", by_login)
        self._publish()

    def send_signin_code(self, profile: str, code: str) -> None:
        runs = self._signin_refuse_unless_listed(profile)
        with self._ingest:
            if profile not in runs.running():
                raise sprints.Refused(f"no sign-in is running for {profile}")
            try:
                self._send_code_locked(profile, runs, code, "owner")
            except signin_run.NotRunning:
                raise sprints.Refused(f"no sign-in is running for {profile}") from None

    def cancel_signin(self, profile: str) -> None:
        runs = self._signin_refuse_unless_listed(profile)
        with self._ingest:
            if profile not in runs.running():
                raise sprints.Refused(f"no sign-in is running for {profile}")
            try:
                self._cancel_locked(profile, runs, "owner")
            except signin_run.NotRunning:
                raise sprints.Refused(f"no sign-in is running for {profile}") from None

    def _own_live_signin(self, by: "guest.GuestActor", runs: signin_run.SignIns,
                         attempt: int) -> str:
        """Under the ingest lock: the profile of a colleague's own live sign-in of `attempt`, else the fixed refusal."""
        accounts = self._scan_accounts()
        for profile in () if accounts is None else self._owned_now(by, accounts):
            if self._signin_live.get(profile) == attempt and profile in runs.running():
                return profile
        raise sprints.Refused(guest.NO_OWN_SIGNIN_TEXT)

    def guest_signin_code(self, by: "guest.GuestActor", attempt: int, code: str) -> None:
        """Pass a colleague's code to his own live sign-in of `attempt`; refusals carry only fixed texts."""
        runs = self._signin_runs
        if runs is None:
            raise sprints.Refused(guest.ACCOUNT_UNAVAILABLE_TEXT)
        with self._ingest:
            self._guest_account_refusal(by)
            profile = self._own_live_signin(by, runs, attempt)
            try:
                self._send_code_locked(profile, runs, code, by.login)
            except signin_run.NotRunning:
                raise sprints.Refused(guest.NO_OWN_SIGNIN_TEXT) from None

    def guest_signin_cancel(self, by: "guest.GuestActor", attempt: int) -> None:
        """Cancel a colleague's own live sign-in of `attempt`; refusals carry only fixed texts."""
        runs = self._signin_runs
        if runs is None:
            raise sprints.Refused(guest.ACCOUNT_UNAVAILABLE_TEXT)
        with self._ingest:
            self._guest_account_refusal(by)
            profile = self._own_live_signin(by, runs, attempt)
            try:
                self._cancel_locked(profile, runs, by.login)
            except signin_run.NotRunning:
                raise sprints.Refused(guest.NO_OWN_SIGNIN_TEXT) from None

    def _begin_generation(self, profile: str) -> None:
        """Under the ingest lock: the profile was signed out or now holds another Claude account, so every token drawn before names the account that left."""
        self._signin_generation[profile] = self._signin_generation.get(profile, 0) + 1

    def _bound_identity(self, profile: str) -> str | None:
        """Under the ingest lock: the directory identity of the profile's recorded add, with its sign-in generation.

        A token over the directory alone would outlive a sign-out and a sign-in as another account
        of the same profile (the directory and the pool number both persist); the generation, kept
        under this process's epoch, ends it with the sign-out.
        """
        found = self._account_identities.get(profile)
        if found is None:
            return None
        return f"{found}:{self._generation_epoch}:{self._signin_generation.get(profile, 0)}"

    def _bound_identities(self) -> dict[str, str]:
        """Under the ingest lock: `_bound_identity` of every profile with a recorded identity."""
        return {profile: bound for profile in self._account_identities
                if (bound := self._bound_identity(profile)) is not None}

    def _his_account(self, by: "guest.GuestActor", number: int, ident: str) -> list[str]:
        """Under the ingest lock: the profiles of his own holding account `number` when `ident` still names it.

        `ident` is the token his pool row carried (`guest.account_token` over the directories of
        his profiles holding the number): a number is the account's, and it is recycled, so the
        number alone could name an account made after the page was drawn.
        """
        self._guest_account_refusal(by)
        accounts = self._scan_accounts()
        targets = [] if accounts is None else [
            profile for profile in self._owned_now(by, accounts)
            if self._account_numbers.get(profile) == number]
        if not targets or guest.account_token(
                self._bound_identity(profile) for profile in targets) != ident:
            raise sprints.Refused(guest.NOT_YOUR_ACCOUNT_TEXT)
        return targets

    def _still_his(self, by: "guest.GuestActor", profile: str, number: int, ident: str) -> None:
        """Under the ingest lock: refuse unless `profile` is still his, listed now, and still the account `ident` names."""
        if profile not in self._his_account(by, number, ident):
            raise sprints.Refused(guest.NOT_YOUR_ACCOUNT_TEXT)

    def _his_targets(self, by: "guest.GuestActor", number: int, ident: str) -> list[str]:
        """The profiles of his own account `number` that `ident` names, by name; none refuses with the fixed text."""
        with self._ingest:
            return self._his_account(by, number, ident)

    def guest_sign_out(self, by: "guest.GuestActor", number: int, ident: str) -> None:
        """Sign out his own account `number` (and move the managers on it); refusals carry only fixed texts."""
        if self._signer_out is None:
            raise sprints.Refused(guest.CHANGE_UNAVAILABLE_TEXT)
        self._sign_out_profiles(self._his_targets(by, number, ident), by.login,
                                lambda profile: self._still_his(by, profile, number, ident))

    def guest_remove(self, by: "guest.GuestActor", number: int, ident: str) -> None:
        """Remove his own account `number` (and move the managers on it); refusals carry only fixed texts."""
        if (self._signer_out is None or self._account_remover is None
                or self._signin_reader is None):
            raise sprints.Refused(guest.CHANGE_UNAVAILABLE_TEXT)
        self._remove_profiles(self._his_targets(by, number, ident), by.login,
                              lambda profile: self._still_his(by, profile, number, ident))

    def expire_signins(self) -> list[str]:
        """End every sign-in run past its deadline; the profiles ended."""
        return [] if self._signin_runs is None else self._signin_runs.expire()

    def _signin_loop(self) -> None:
        while not self._stop.wait(SIGNIN_TICK_SECONDS):
            try:
                with self._outside("signin"):
                    self.expire_signins()
            except Exception as error:
                print(f"console: signin_expire_failed {type(error).__name__}", file=sys.stderr)

    def _probe_label(self, one: probe.Probe) -> str:
        return f"{one.profile} " if self.profile_named(one.profile) else ""

    def _run_probe(self, one: probe.Probe, read: bool = True) -> None:
        failed: tuple[str | None] | None = None
        try:
            if read and self._signin_reader is not None and not self._stop.is_set():
                self._read_signin(one)
            if self._prober is not None and not self._stop.is_set():
                self._prober(one)
        except probe.ProbeFailed as error:
            if not self._stop.is_set():
                failed = (error.kind,)
                print(f"console: probe_failed {self._probe_label(one)}{error.kind}", file=sys.stderr)
        except Exception as error:
            if not self._stop.is_set():
                failed = (None,)
                print(f"console: probe_failed {self._probe_label(one)}{type(error).__name__}",
                      file=sys.stderr)
        finally:
            with self._ingest:
                self._probing.discard(one.profile)
                self._retire_probe(one)
                if one.profile in self._profiles and not self._stop.is_set():
                    if failed is None:
                        self._probe_returned.add(one.profile)
                    else:
                        self._probe_failed[one.profile] = failed[0]
                self._idle.notify_all()
                if not self._stop.is_set():
                    self._publish()

    def _probe_loop(self) -> None:
        while not self._stop.wait(self._probe_tick_seconds):
            try:
                with self._outside("probe"):
                    self.probe_round()
            except Exception as error:
                print(f"console: probe_round_failed {type(error).__name__}: {error}",
                      file=sys.stderr)

    def _dispatch_launch(self, sprint_id: str) -> None:
        """Hand a reserved sprint's launch to the dispatcher; a dispatch that fails frees the reservation."""
        with self._ingest:
            token = self._launching.get(sprint_id)
        try:
            self._dispatch(lambda: self._launch_reserved(sprint_id))
        except BaseException:
            with self._ingest:
                self._release(sprint_id, token)
            raise

    def _release(self, sprint_id: str, token: object) -> None:
        """Under the ingest lock: end the reservation `token` names; a later attempt's stays."""
        if token is not None and self._launching.get(sprint_id) is token:
            del self._launching[sprint_id]
            self._asked.discard(sprint_id)

    def _manager_session(self, sprint: sprints.SprintState) -> sessions.SessionState | None:
        """The folded session a listed manager is: the lowest session id carrying its name, or None."""
        return min(self._manager_sessions(sprint), key=lambda s: s.session_id, default=None)

    def _manager_sessions(self, sprint: sprints.SprintState,
                          ended: bool = False) -> Iterable[sessions.SessionState]:
        """The folded sessions of the sprint's project named for its manager, unended (with `ended`, any)."""
        name = manager.session_name(sprint.project_id, sprint.sprint_id)
        return (s for s in self._sessions.values()
                if s.name == name and (ended or s.state != sessions.ENDED) and s.repo is not None
                and project_for(s.repo, self._states) == sprint.project_id)

    def _accounted(self, session: sessions.SessionState) -> sessions.SessionState:
        """`session` with the account it is known under: the profile of the listing that shows it (`_shown_under`, issue 2539)
        when the fold has none, or when that listing placed it there after the row that gave the fold's profile (`profile_ms`,
        issue 2568: a session resumed under another account reads the newer reading at once; a later row says otherwise
        again); else the fold's profile, and `manager.UNKNOWN_PROFILE` when neither has one."""
        shown = self._shown_under.get(session.session_id)
        if shown is not None and (session.profile is None
                                  or (session.profile_ms is not None and shown[1] > session.profile_ms)):
            return dataclasses.replace(session, profile=shown[0])
        if session.profile is not None:
            return session
        return dataclasses.replace(session, profile=manager.UNKNOWN_PROFILE)

    def _accounted_sessions(self, sprint: sprints.SprintState) -> list[sessions.SessionState]:
        """The unended folded sessions carrying the sprint's manager name, each with the account it is known under."""
        return [self._accounted(s) for s in self._manager_sessions(sprint)]

    def _manager_profile(self, sprint: sprints.SprintState, token: object = None) -> str | None:
        """The account the sprint's manager runs under (issue 2539, `manager.live_profile`), None when unknown or with no manager.

        A listed move reads the account it pinned when it was reserved (`_ListedMoveReservation.mine`): the stop ends the
        session, and the account the record gives then is not the one the manager was moved off. While a cancelled move's pair
        holds the wake (`_pinned_account`, issue 2568) and no session of the name is unended, it is the account that wake
        resumes under, so the wait and the wake read the same account."""
        if isinstance(token, _ListedMoveReservation) and token.mine is not None:
            return token.mine
        accounted = self._accounted_sessions(sprint)
        return (None if accounted else self._pinned_account(sprint)) or manager.live_profile(sprint, accounted)

    def _place_shown(self, session_id: str, profile: str, observed_ms: int) -> None:
        """Under the ingest lock: keep `profile` as the one whose full listing, read at `observed_ms`, showed the session (issue 2568).

        A listing that shows the session under another profile than the stored one replaces it. One under the stored profile
        changes nothing, so the view signature does not churn, unless a registry row has since given the session another
        profile (`profile_ms`) and this listing is newer than that row: then it is stored again at its own time, and the listing
        is the newest reading (`_accounted`)."""
        stored, folded = self._shown_under.get(session_id), self._sessions.get(session_id)
        if (stored is None or stored[0] != profile
                or (folded is not None and folded.profile not in (None, profile) and folded.profile_ms is not None
                    and stored[1] <= folded.profile_ms < observed_ms)):
            self._shown_under[session_id] = (profile, observed_ms)

    def _pinned_account(self, sprint: sprints.SprintState) -> str | None:
        """Under the ingest lock: the account of the pair a move cancelled after its stop keeps for the wake, None when the
        sprint holds none or the record names another manager session since (`_pinned_wake`, issue 2568)."""
        pinned = self._pinned_wake.get(sprint.sprint_id)
        return pinned[1] if pinned is not None and pinned[2] == sprint.manager_session else None

    def _manager_listed(self, sprint: sprints.SprintState) -> bool:
        """Whether a listed session of the sprint's project carries the sprint's manager name."""
        return self._manager_session(sprint) is not None

    def _waiting_records(self, sprint: sprints.SprintState) -> list[InboxRecord]:
        """Under the ingest lock: the open records of the sprint's project that wait on the owner. A record
        that is a not-due wait or not ready is a line, never the owner's item (`is_waiting`, `inbox.is_not_ready`),
        and neither is one the console closed because this host runs its merge (`activated_at`, #2403)."""
        return [r for r in self._inbox.values()
                if r.item.get("project_id") == sprint.project_id and not r.item["answered"]
                and not is_waiting(r.item) and not inbox.is_not_ready(r.item) and r.activated_at is None]

    def _waiting(self, sprint: sprints.SprintState) -> int:
        """Under the ingest lock: how many open records of the sprint's project wait on the owner (`_waiting_records`)."""
        return sprint_waiting(sprint, self._waiting_records(sprint))

    def _card_ms(self, sprint: sprints.SprintState) -> int | None:
        """Under the ingest lock: the time of the sprint's newest open card, over the records `_waiting` reads (#2520, ADR-console-153)."""
        return sprint_card_ms(sprint, self._waiting_records(sprint))

    def _waiting_logins(self) -> frozenset[str]:
        """Under the ingest lock: the logins with an open sprint whose manager waits for a profile (#1344).

        A colleague's account is kept for them: another starter's sprint does not take it while
        one of the owner's waits (ADR-console-087).
        """
        return frozenset(
            sprint.started_by for sprint in self._sprints.values()
            if sprint.started_by is not None and sprint.manager is not None
            and sprint.manager.state == sprints.WAITING and sprint.stop_at is None
            and sprints.ended_at(sprint) is None)

    def _quota_wait(self, sprint: sprints.SprintState, token: object = None) -> manager.Wait | None:
        """Under the ingest lock: where the sprint's manager waits for quota, None when its account has room.

        The account is the one the manager runs under (`_manager_profile`, issue 2539), the record's only when no
        session of it is listed; none when a listed one's account is not known.

        Also keeps the quota mark (`_quota_held`): a started manager with work and an account that is
        out joins it, a sprint without work leaves it.
        """
        wait = manager.quota_wait(
            capacity.capacity_view(self._profiles, self._capacity, self._clock(), self._signins),
            self._manager_profile(sprint, token))
        if wait is None:
            self._move_cancelled.discard(sprint.sprint_id)
        if wait is not None or sprint.sprint_id in self._quota_held:
            if not idle.has_work(sprint, self._waiting(sprint)):
                self._quota_held.discard(sprint.sprint_id)
            elif wait is not None and sprint.manager.state == sprints.STARTED:
                self._quota_held.add(sprint.sprint_id)
        return wait

    def _resume(self, sprint_id: str) -> bool:
        """Under the ingest lock, for a send that succeeded: whether it resumes a sprint held for quota."""
        held = sprint_id in self._quota_held
        self._quota_held.discard(sprint_id)
        sprint = self._sprints.get(sprint_id)
        return held and sprint is not None and idle.has_work(sprint, self._waiting(sprint))

    def _held_for_quota(self, sprint_id: str) -> bool:
        """Under the ingest lock: whether a send to the sprint must not go: it is gone or its account is out."""
        sprint = self._sprints.get(sprint_id)
        return sprint is None or self._quota_wait(sprint) is not None

    def _without_unlisted(self, listing: Mapping[str, sessions.Observation]
                          ) -> Mapping[str, sessions.Observation]:
        """`listing` without each session the log holds as unlisted (#2445) whose reading is not newer than that row."""
        held = self._sessions
        return {sid: seen for sid, seen in listing.items()
                if (held.get(sid) is None or held[sid].unlisted_ms is None
                    or (seen.updated_ms is not None and seen.updated_ms > held[sid].unlisted_ms))}

    def _gone(self, sprint: sprints.SprintState, now: int) -> bool:
        """Under the ingest lock: whether the sprint's started manager reads as gone (`presence.is_gone`, #2445).

        Only a sprint the owner may ask a manager for (`revive.askable`) has one gone, so the row never offers a Retry that
        the ask would refuse; and only the session the sprint holds as its manager (`manager_session`) counts as unlisted,
        never an older session of the same name that a takeover replaced.
        """
        held = self._sessions.get(sprint.manager_session) if sprint.manager_session is not None else None
        return (revive.askable(sprint, self._waiting(sprint)) and presence.is_gone(
            sprint, self._manager_listed(sprint), held is not None and held.unlisted_ms is not None,
            self._last_listed.get(sprint.sprint_id, self._revive_since_ms), now, revive.GONE_AFTER_MS))

    def _gone_sprints(self) -> frozenset[str]:
        """Under the ingest lock: the open sprints whose manager reads as gone, for the view."""
        now = int(self._clock() * 1000)
        return frozenset(sprint_id for sprint_id, sprint in self._sprints.items() if self._gone(sprint, now))

    def _manager_state(self, sprint: sprints.SprintState) -> tuple[str, str | None, bool]:
        now = int(self._clock() * 1000)
        return sprints.manager_status(
            sprint, self._manager_listed(sprint), now, True, self._gone(sprint, now))

    def start_manager(self, sprint_id: str) -> None:
        """Reserve the sprint's launch and run it in this thread; nothing when it cannot be reserved."""
        with self._ingest:
            if (self._launcher is None or sprint_id not in self._sprints
                    or sprint_id in self._launching or sprint_id in self._nudging):
                return
            self._launching[sprint_id] = object()
        self._launch_reserved(sprint_id)

    def retry_manager(self, project_id: str, sprint_id: str, *,
                      by: "guest.GuestActor | None" = None) -> None:
        """Reserve a new launch for an open sprint whose manager failed, waits or is missing.

        A guest's retry is the starter's: refused before anything is reserved unless the sprint is
        theirs, and every row the launch appends carries their `by`.
        """
        with self._ingest:
            self._guest_refusal(by, project_id)
            if by is not None:
                self._steered(by, project_id, sprint_id)
            if self._launcher is None:
                raise sprints.Refused(manager.UNAVAILABLE_TEXT)
            sprint = self._sprints.get(sprint_id)
            if sprint is None or sprint.project_id != project_id:
                raise sprints.Refused(sprints.NOT_OPEN)
            if sprint_id in self._launching or sprint_id in self._nudging:
                raise sprints.Refused(sprints.LAUNCHING)
            asked = None
            state, _, retry = self._manager_state(sprint)
            offered = self._move_notes.get(sprint_id)
            if state == sprints.GONE and retry:
                if not revive.askable(sprint, self._waiting(sprint)):
                    raise sprints.Refused(sprints.HAS_MANAGER)
                self._ask_waking(sprint)
                step = self._ask_revive(sprint, by)
                if step is None:
                    return
                asked = step
            elif not retry and offered is not None and offered.offer:
                target = self._move_target(sprint)
                if target is None:
                    raise sprints.Refused(capacity.NO_ROOM_REFUSAL)
                self._move_cancelled.discard(sprint_id)
                self._unmatched.discard(sprint_id)
                self._move_notes.pop(sprint_id)
                self._launching[sprint_id] = _ListedMoveReservation(
                    target, capacity.move_account(self._move_view(), self._capacity, self._signins, target),
                    self._pinned, asked=True, by=_by(by), mine=self._manager_profile(sprint),
                    session=manager.live_session(sprint, self._accounted_sessions(sprint)))
            elif not retry:
                raise sprints.Refused(
                    sprints.HAS_MANAGER if state in (sprints.STARTED, sprints.STALLED)
                    else sprints.TOO_SOON)
            else:
                if state == sprints.MISSING:
                    self._ask_waking(sprint)
                self._launching[sprint_id] = _RetryReservation(_by(by))
        if asked is not None:
            self._dispatch_revive(asked, sprint_id)
        else:
            self._dispatch_launch(sprint_id)

    def _ask_revive(self, sprint: sprints.SprintState, by: "guest.GuestActor | None") -> str | None:
        """Under the ingest lock: the owner's Continue or Retry on a gone manager reserves its bring-back now (#2445, ADR-console-124).

        The decision is `_reserve_revive` with `asked`: it skips the cause rule and the wait of `GONE_AFTER_MS` and
        keeps the stall, the limit and the room checks. Returns `WAKE`, `TAKEOVER`, or None when the decision is
        the stall (its row is appended) or no step; refuses with `capacity.NO_ROOM_REFUSAL` when the manager's account
        is out and no account has room to take it over, and drops the owner's cancelled-move mark, as asking a move does.
        """
        sprint_id = sprint.sprint_id
        self._ask_room(sprint)
        self._move_cancelled.discard(sprint_id)
        step = self._reserve_revive(sprint, int(self._clock() * 1000), asked=True)
        if step == sprints.TAKEOVER and by is not None:
            self._launching[sprint_id].by = _by(by)
        return step

    def _wake_seen_ms(self, sprint: sprints.SprintState) -> int:
        """Under the ingest lock: the last sign of the sprint's manager (#2520): the later of when it was last listed and the
        time of its session's latest folded reading; `revive.wake_in_flight` counts only a sign after the wake."""
        seen = self._last_listed.get(sprint.sprint_id, self._revive_since_ms)
        held = self._sessions.get(sprint.manager_session) if sprint.manager_session is not None else None
        reading = None if held is None else sessions.at_ms(held.last_at)
        return seen if reading is None else max(seen, reading)

    def _ask_waking(self, sprint: sprints.SprintState) -> None:
        """Under the ingest lock: refuse an asked bring-back while the last wake is under way (#2520, ADR-console-153)."""
        if revive.wake_in_flight(sprint, self._wake_seen_ms(sprint), int(self._clock() * 1000)):
            raise sprints.Refused(sprints.WAKING)

    def _ask_room(self, sprint: sprints.SprintState) -> None:
        """Under the ingest lock: refuse an asked bring-back of a manager whose account is out while no account has room (#2445)."""
        if self._quota_wait(sprint) is not None and not self._room_elsewhere(sprint):
            raise sprints.Refused(capacity.NO_ROOM_REFUSAL)

    def _launch_reserved(self, sprint_id: str) -> None:
        """Start the reserved sprint's manager and record the outcome; the reservation ends here."""
        with self._ingest:
            token = self._launching.get(sprint_id)
        if token is None:
            return
        try:
            listed = None
            if isinstance(token, _ListedMoveReservation):
                listed = self._stop_for_move(sprint_id, token)
                if listed is None:
                    return
            elif isinstance(token, _TakeoverReservation):
                try:
                    listed = self._conclusive_listing()
                except Exception as error:
                    print(f"console: revive_failed {type(error).__name__}: {error}",
                          file=sys.stderr)
                    return
            else:
                with self._ingest:
                    sprint = self._sprints.get(sprint_id)
                    takeover = sprint is not None and self._replaces_manager(sprint, token)
                if takeover:
                    with contextlib.suppress(Exception):
                        listed = self._conclusive_listing()
            with self._ingest:
                launch = self._prepared_launch(sprint_id, token, listed)
                prepared_pin = self._pinned
            if launch is None:
                return
            launch = dataclasses.replace(
                launch, permission=self._read_permission(launch.project_id, launch.cwd),
                allow=self._allow_rules(launch.cwd))
            listed = None
            if isinstance(token, _ListedMoveReservation):
                try:
                    listed = self._conclusive_listing()
                except Exception as error:
                    self._move_failed(sprint_id, token, f"{type(error).__name__}: {error}")
                    return
            with self._ingest:
                if listed is not None and not self._move_manager_gone(sprint_id, token, listed):
                    self._cancel_move(sprint_id, token)
                    launch = None
                else:
                    launch = self._unexcluded_launch(launch, token, prepared_pin)
                if launch is not None:
                    launch = manager.checked_resume(launch, self._dirs())
                    self._client_live[launch.profile] += 1
            if launch is None:
                return
            try:
                reason = printed = None
                try:
                    if launch.resume is not None:
                        launch = dataclasses.replace(launch, recorded=self._wake_settings(
                            launch.sprint_id, launch.resume, launch.profile, launch.cwd)[0] is None)
                    launch, printed = manager.launch_or_fresh(self._launcher, launch)
                except Exception as error:
                    reason = (str(error) if isinstance(error, manager.LaunchFailed)
                              else f"{type(error).__name__}: {error}")
                self._record_launch(launch, reason, token, printed)
            finally:
                with self._ingest:
                    self._client_live[launch.profile] -= 1
                    if self._client_live[launch.profile] <= 0:
                        del self._client_live[launch.profile]
                    self._idle.notify_all()
        finally:
            with self._ingest:
                self._release(sprint_id, token)
                self._settled[sprint_id] = int(self._clock() * 1000)

    @staticmethod
    def _replaces_manager(sprint: sprints.SprintState, token: object) -> bool:
        """Whether the reserved launch replaces a manager that is gone (the first launch does not)."""
        return isinstance(token, (_TakeoverReservation, _MoveReservation)) or (
            isinstance(token, _RetryReservation)
            and (sprint.stalled is not None
                 or (sprint.manager is not None and sprint.manager.takeover)))

    def _prepared_launch(self, sprint_id: str, token: object,
                         listed: Mapping[str, sessions.Observation] | None = None
                         ) -> manager.Launch | None:
        """Under the ingest lock: the launch to run, or None after dropping the reservation."""
        sprint = self._sprints.get(sprint_id)
        if (sprint is None or sprint.stop_at is not None or sprint.stopped_at is not None
                or sprint.closing is not None):
            self._release(sprint_id, token)
            return None
        if isinstance(token, _ListedMoveReservation):
            if (not self._move_manager_gone(sprint_id, token, listed or {})
                    or not self._listed_move_due(sprint, int(self._clock() * 1000), token=token)):
                self._cancel_move(sprint_id, token)
                return None
        elif isinstance(token, _TakeoverReservation):
            now = int(self._clock() * 1000)
            name = manager.session_name(sprint.project_id, sprint_id)
            shown = any(o.name == name for o in (listed or {}).values())
            if shown:
                self._last_listed[sprint_id] = now
            if shown or self._manager_listed(sprint):
                if shown and not self._manager_listed(sprint) and sprint_id not in self._unmatched:
                    self._unmatched.add(sprint_id)
                    self._apply(self.log.append([(MANAGER_HELD, sprint.project_id, {
                        "sprint_id": sprint_id, "goal": sprint.goal, "reason": capacity.UNMATCHED_REASON})]))
                    print(f"console: takeover_held {sprint_id} {capacity.UNMATCHED_REASON}", file=sys.stderr)
                self._release(sprint_id, token)
                return None
            if self._revive_step(sprint, now) != sprints.TAKEOVER:
                if token.target is not None and self._quota_wait(sprint) is not None:
                    self._cancel_move(sprint_id, token)
                else:
                    self._release(sprint_id, token)
                return None
        elif not isinstance(token, _MoveReservation) and (
                self._manager_state(sprint)[0] == sprints.STARTED
                or (isinstance(token, _RetryReservation) and not self._manager_state(sprint)[2])):
            self._release(sprint_id, token)
            return None
        takeover = self._replaces_manager(sprint, token)
        marks = {"takeover": True, "goal": sprint.goal} if takeover else {}
        project_id = sprint.project_id
        secret = sprints.read_secret(self._sprint_secrets, sprint_id)
        if secret is None:
            self._append_manager(MANAGER_FAILED, project_id, {
                "sprint_id": sprint_id, "reason": "the sprint's secret is missing", **marks}, token)
            return None
        project = self._states.get(project_id)
        if project is None:
            self._release(sprint_id, token)
            return None
        view = capacity.capacity_view(
            self._read_profiles() - self._removing, self._capacity, self._clock(), self._signins,
            excluded=self._excluded, pinned=self._pinned, owners=self._owners_now())
        target = token.target if isinstance(token, _TakeoverReservation) else None
        if target is not None:
            if not self._move_holds(view, sprint, token):
                self._cancel_move(sprint_id, token)
                return None
            choice = target
        else:
            choice = manager.choose_profile(
                view, self._use.last, sprint.started_by, self._waiting_logins())
        if isinstance(choice, manager.Wait):
            self._append_manager(MANAGER_WAITING, project_id, {
                "sprint_id": sprint_id, "until": choice.until, **_wait_reason(choice), **marks}, token)
            return None
        notices = sprints.notice_block(
            sprints.project_notices(self._sprints.values(), project_id,
                                    owner=sprints.open_owner_notices(self._owner_notices,
                                                                     project_id)), sprint_id,
            int(self._clock() * 1000))
        resumed = {"resume": token.session if isinstance(token, _ListedMoveReservation) and token.session is not None
                   else manager.earlier_session(sprint, {
                       *(s.session_id for s in self._manager_sessions(sprint, True)),
                       *manager.transcript_ids(self._dirs(), sprint.manager_short_id)})} if takeover else {}
        if takeover and listed is not None:
            resumed["unheld"] = revive.unheld_block(revive.unheld(
                sprint, self._deliveries.values(), listed, self._engine_states))
        return manager.new_launch(sprint_id, project_id, sprint.goal, project.root, choice,
                                  secret, self._sprint_secrets, takeover=takeover,
                                  seen_after=sprint.manager_seen_seq or 0, notices=notices,
                                  goal_pictures=[str(self.pictures_dir / picture)
                                                 for picture in sprint.goal_pictures],
                                  **resumed)

    def _unexcluded_launch(self, launch: manager.Launch, token: object,
                           prepared_pin: str | None) -> manager.Launch | None:
        """Under the ingest lock: `launch`, or its replacement when its profile was excluded, is being removed or gone, or the pin moved after it was prepared, or it is a colleague's account (room and reservation are read again, #1344).

        `prepared_pin` is the pin in force when it was prepared. The choice is made again over the
        set and the pin now in force; with nothing to choose a wait row is appended (as
        `_prepared_launch` does) and None returned. A quota move's launch (a `target` on its token)
        never chooses again: it is kept while `_move_holds`, else the
        reservation ends with no row and the sprint's move is cancelled (#1279).
        """
        sprint = self._sprints.get(launch.sprint_id)
        view = capacity.capacity_view(
            self._read_profiles() - self._removing, self._capacity, self._clock(), self._signins,
            excluded=self._excluded, pinned=self._pinned, owners=self._owners_now())
        if isinstance(token, _TakeoverReservation) and token.target is not None:
            if (sprint is None or launch.profile != token.target
                    or launch.profile in self._removing
                    or launch.profile not in self._read_profiles()
                    or not self._move_holds(view, sprint, token)):
                self._cancel_move(launch.sprint_id, token)
                return None
            return launch
        kept = (launch.profile not in self._excluded and self._pinned == prepared_pin
                and launch.profile not in self._removing
                and launch.profile in self._read_profiles()
                and not manager.colleague_account(view, launch.profile))
        if kept:
            return launch
        if sprint is None:
            self._release(launch.sprint_id, token)
            return None
        choice = manager.choose_profile(view, self._use.last, sprint.started_by,
                                        self._waiting_logins())
        if isinstance(choice, manager.Wait):
            marks = {"takeover": True, "goal": sprint.goal} if launch.takeover else {}
            self._append_manager(MANAGER_WAITING, launch.project_id, {
                "sprint_id": launch.sprint_id, "until": choice.until, **_wait_reason(choice), **marks}, token)
            return None
        return dataclasses.replace(launch, profile=choice)

    def _append_manager(self, kind: str, project_id: str, payload: dict, token: object,
                        before: tuple = ()) -> None:
        """Under the ingest lock: append one manager row, release the attempt's hold, publish. `before` rows
        go in the same `log.append`, ahead of it."""
        self._release(payload["sprint_id"], token)
        self._apply(self.log.append([*before, (kind, project_id, {**payload, **getattr(token, "by", {})})]))

    def _record_launch(self, launch: manager.Launch, reason: str | None, token: object, printed: object = None) -> None:
        secret = launch.env[manager.SECRET_ENV]
        with self._ingest:
            self._settled[launch.sprint_id] = int(self._clock() * 1000)
            asked = launch.sprint_id in self._asked
            self._release(launch.sprint_id, token)
            if launch.sprint_id not in self._sprints:
                self._drop_sprint_files(launch.sprint_id)
                return
            if self._stop.is_set():
                return
            marks = ({"takeover": True, "goal": self._sprints[launch.sprint_id].goal}
                     if launch.takeover else {})
            if isinstance(token, _ListedMoveReservation) and token.low is not None:
                marks[sprints.LOW_ALLOWANCE] = token.low  # an early move is no revival of the 3 an hour (issue 2488)
            if reason is None:
                quota_move = isinstance(token, _TakeoverReservation) and token.target is not None
                if isinstance(token, _ListedMoveReservation) or (asked and quota_move):
                    # the owner's Continue or Retry on a gone manager whose account is out moves it (#2445)
                    marks["moved"] = True
                if quota_move:
                    self._quota_held.discard(launch.sprint_id)
                before = ()
                if launch.takeover and self._sprints[launch.sprint_id].no_progress_at is not None:
                    # a takeover of a marked sprint records it continued in the same append as the new manager
                    # (#2418): the fold clears the mark and the count, so the new manager is nudged from zero;
                    # a gone manager's quota move is also said moved, as the account switch it is
                    marks["continued"] = True
                    if quota_move or isinstance(token, _MoveReservation):
                        # a sign-out or removal move is an account switch too, and ends the quota hold as a quota move does
                        marks["moved"] = True
                        self._quota_held.discard(launch.sprint_id)
                    before = ((SPRINT_CONTINUED, launch.project_id, {
                        "sprint_id": launch.sprint_id, "goal": self._sprints[launch.sprint_id].goal}),)
                self._append_manager(MANAGER_STARTED, launch.project_id, {
                    "sprint_id": launch.sprint_id, "profile": launch.profile,
                    "session_name": launch.session_name, "seen_after": launch.seen_after,
                    "permission": launch.permission.payload(), **marks, **manager.short_id_mark(printed)},
                    token, before)
                return
            if secret:
                reason = reason.replace(secret, "<secret>")
            self._append_manager(MANAGER_FAILED, launch.project_id, {
                "sprint_id": launch.sprint_id, "reason": reason, **marks}, token)
            print(f"console: manager_failed {launch.sprint_id} {reason}", file=sys.stderr)

    def withdraw_goal(self, project_id: str, sprint_id: str) -> None:
        """Append one `goal.withdrawn` event for an open sprint of that project, drop its secret, stop its manager."""
        with self._ingest:
            sprint = self._sprints.get(sprint_id)
            if sprint is None or sprint.project_id != project_id:
                raise sprints.Refused(sprints.NOT_OPEN)
            appended = self.log.append(
                [(GOAL_WITHDRAWN, project_id, {"sprint_id": sprint_id, "goal": sprint.goal})])
            self._apply(appended)
            self._drop_sprint_files(sprint_id)
            reserved = self._stopper is not None and self._reserve_stop(sprint_id)
        if reserved:
            self._dispatch_stop(sprint_id)

    def _drop_sprint_files(self, sprint_id: str) -> None:
        """Remove a sprint's secret and its manager's settings file; a failure is logged, not raised."""
        for remove in (sprints.remove_secret, manager.remove_settings):
            try:
                remove(self._sprint_secrets, sprint_id)
            except Exception as error:
                print(f"console: sprint_secret_unremoved {sprint_id} "
                      f"{type(error).__name__}: {error}", file=sys.stderr)

    def send_brief(self, sprint_id: str, secret: str, brief: dict) -> int:
        """Append one `brief.sent` event for an open sprint whose secret is presented; its version."""
        with request_timing.timed(self._ingest):
            sprint, checked = self._checked_brief(sprint_id, secret, brief)
            version = (sprint.brief.version if sprint.brief else 0) + 1
            payload = {"sprint_id": sprint_id, "version": version, "goal": sprint.goal,
                       "brief": checked}
            if "pictures" in checked:
                payload["pictures"] = sprints.picture_ids(checked["pictures"])
            appended = self.log.append([(BRIEF_SENT, sprint.project_id, payload)])
            self._apply(appended)
            return version

    def _checked_brief(self, sprint_id: str, secret: str,
                       brief: dict) -> tuple[sprints.SprintState, dict]:
        """Every refusal of a brief, in order, with nothing written (the caller holds the lock)."""
        sprint = self._manager_sprint(sprint_id, secret)
        if sprint.stopped_at is not None or sprint.closing is not None:
            raise sprints.Refused(sprints.ENDED)  # a card for it would show and no decision would take it (#1263)
        if sprint.stop_at is not None:
            raise sprints.Refused(sprints.ALREADY_STOPPING)  # the page hides it and no decision takes it (#1263)
        checked = sprints.checked_brief(brief)
        for m, member in enumerate(checked.get("pictures", ()), 1):
            self._own_picture(sprint, member["picture"],
                              sprints.PART_PICTURE_UNKNOWN.format(owner="brief", m=m),
                              sprints.PART_PICTURE_FOREIGN.format(owner="brief", m=m))
        return sprint, checked

    def check_brief(self, sprint_id: str, secret: str, brief: dict) -> None:
        """Refuse a brief `send_brief` would refuse now; nothing is written."""
        with request_timing.timed(self._ingest):
            self._checked_brief(sprint_id, secret, brief)

    def store_picture(self, sprint_id: str, secret: str, data: bytes) -> str:
        """Keep one PNG of an open sprint whose secret is presented and log it; the picture's id."""
        with request_timing.timed(self._ingest):
            sprint = self._manager_sprint(sprint_id, secret)
            pictures.checked_png(data)
            picture_id, _ = pictures.store(self.pictures_dir, data)
            self._apply(self.log.append(
                [pictures.entry(sprint.project_id, sprint_id, picture_id)]))
            return picture_id

    def _sweep_pictures(self, events: Iterable[Event]) -> None:
        try:
            with self._storing:
                pictures.sweep(self.pictures_dir, pictures.referenced(events), self._clock())
        except Exception as error:
            print(f"console: picture_sweep_failed {type(error).__name__}: {error}",
                  file=sys.stderr)

    def _manager_sprint(self, sprint_id: str, secret: str,
                        folded: Mapping[str, sprints.SprintState] | None = None) -> sprints.SprintState:
        """The open sprint whose secret is presented (the caller holds the ingest lock, or passes one `_reads` snapshot's sprints)."""
        sprint = (self._sprints if folded is None else folded).get(sprint_id)
        if sprint is None:
            raise sprints.Refused(sprints.NOT_OPEN)
        expected = sprints.read_secret(self._sprint_secrets, sprint_id)
        if expected is None or not hmac.compare_digest(expected.encode(), secret.encode()):
            raise sprints.SecretRefused(sprints.SECRET_REFUSED)
        return sprint

    def send_report(self, sprint_id: str, secret: str, report: dict) -> str:
        """Append one `sprint.reported` event for an approved sprint whose secret is presented; its at."""
        return self.report_sent(sprint_id, secret, report)[0]

    def report_sent(self, sprint_id: str, secret: str, report: dict) -> tuple[str, bool]:
        """`send_report`'s at and whether the report was a repeat: the same as the sprint's latest, stored at most 5 minutes ago, answered with that at and not stored again (ADR-console-122)."""
        with request_timing.timed(self._ingest):
            sprint, checked = self._checked_report(sprint_id, secret, report)
            repeated = sprints.repeated_report(sprint, checked, self._clock())
            if repeated is not None and not low_allowance.unanswered(sprint):  # a repeat answers a low-allowance warning (issue 2488)
                return repeated, True
            payload = {"sprint_id": sprint_id, "goal": sprint.goal, "report": checked}
            if "pictures" in checked:
                payload["pictures"] = sprints.picture_ids(checked["pictures"])
            appended = self.log.append([(SPRINT_REPORTED, sprint.project_id, payload)])
            self._apply(appended)
            return appended[-1].at, False

    def _checked_report(self, sprint_id: str, secret: str,
                        report: dict) -> tuple[sprints.SprintState, dict]:
        """Every refusal of a report, in order, with nothing written (the caller holds the lock)."""
        sprint = self._manager_sprint(sprint_id, secret)
        if sprint.state != sprints.STARTING:
            raise sprints.Refused(sprints.NOT_STARTED)
        checked = sprints.checked_report(report, Fraction(self._clock()) * 1000)
        for m, member in enumerate(checked.get("pictures", ()), 1):
            self._own_picture(sprint, member["picture"],
                              sprints.PART_PICTURE_UNKNOWN.format(owner="report", m=m),
                              sprints.PART_PICTURE_FOREIGN.format(owner="report", m=m))
        return sprint, checked

    def check_report(self, sprint_id: str, secret: str, report: dict) -> None:
        """Refuse a report `send_report` would refuse now; nothing is written."""
        with request_timing.timed(self._ingest):
            self._checked_report(sprint_id, secret, report)

    def send_closing(self, sprint_id: str, secret: str, closing: dict) -> str:
        """Append one `sprint.closed` event for a sprint that may close; its at."""
        with request_timing.timed(self._ingest):
            sprint = self._manager_sprint(sprint_id, secret)
            if sprint.closing is not None or sprint.stopped_at is not None:
                raise sprints.Refused(sprints.ENDED)
            if sprint.state != sprints.STARTING and sprint.stop_at is None:
                raise sprints.Refused(sprints.NOT_STARTED)
            reported = [issue for issue, _ in sprint.report.issues] if sprint.report else []
            checked = sprints.checked_closing(closing, reported)
            appended = self.log.append([(SPRINT_CLOSED, sprint.project_id, {
                "sprint_id": sprint_id, "goal": sprint.goal, "closing": checked})])
            self._apply(appended)
            reserved = sprint.stop_at is not None and self._reserve_stop(sprint_id)
        if reserved:
            self._dispatch_stop(sprint_id)
        return appended[-1].at

    def _project_sprint(self, project_id: str, sprint_id: str) -> sprints.SprintState:
        sprint = self._sprints.get(sprint_id)
        if sprint is None or sprint.project_id != project_id:
            raise sprints.Refused(sprints.NOT_OPEN)
        return sprint

    def _waiting_brief(self, sprint: sprints.SprintState, version: int) -> sprints.SprintState:
        if not sprints.takes_questions(sprint):
            raise sprints.Refused(sprints.ENDED)
        if sprint.stop_at is not None:
            raise sprints.Refused(sprints.ALREADY_STOPPING)
        if sprint.brief is None:
            raise sprints.Refused(sprints.NOT_WAITING)
        if version != sprint.brief.version:
            raise sprints.Refused(sprints.REPLACED)
        if sprint.brief.decision != sprints.NONE:
            raise sprints.Refused(sprints.NOT_WAITING)
        return sprint

    def approve_brief(self, project_id: str, sprint_id: str, version: int, *,
                      by: "guest.GuestActor | None" = None) -> None:
        """Append one `brief.approved` event for the waiting brief of that version."""
        with self._ingest:
            self._guest_refusal(by, project_id)
            sprint = self._waiting_brief(self._steered(by, project_id, sprint_id), version)
            appended = self.log.append([(BRIEF_APPROVED, project_id, {
                "sprint_id": sprint_id, "version": version, "goal": sprint.goal,
                **_by(by)})])
            self._apply(appended)
            reserved = self._reserve_nudge(sprint_id)
        if reserved:
            self._dispatch_nudge(sprint_id)

    def reply_brief(self, project_id: str, sprint_id: str, version: int, reply: str, *,
                    by: "guest.GuestActor | None" = None) -> None:
        """Append one `brief.replied` event carrying the owner's words exactly as sent."""
        with self._ingest:
            self._guest_refusal(by, project_id)
            sprint = self._waiting_brief(self._steered(by, project_id, sprint_id), version)
            sprints.checked_reply(reply)
            appended = self.log.append([(BRIEF_REPLIED, project_id, {
                "sprint_id": sprint_id, "version": version, "goal": sprint.goal,
                "reply": reply, **_by(by)})])
            self._apply(appended)
            reserved = self._reserve_nudge(sprint_id)
        if reserved:
            self._dispatch_nudge(sprint_id)

    def send_message(self, project_id: str, sprint_id: str, text: str, typed: bool = False, *,
                     by: "guest.GuestActor | None" = None) -> int:
        """Append one `sprint.messaged` event with the owner's text exactly as sent; its id. `typed` (the page's Tell box, ADR-console-149)
        stores `"typed": true` on the row, and a message sent without it stores no member."""
        with self._ingest:
            self._guest_refusal(by, project_id)
            sprint = self._steered(by, project_id, sprint_id)
            if sprint.stopped_at is not None or sprints.ended_at(sprint) is not None:
                raise sprints.Refused(sprints.ENDED)
            sprints.checked_message(text)
            appended = self.log.append([(SPRINT_MESSAGED, project_id, {
                "sprint_id": sprint_id, "goal": sprint.goal, "text": text, **({"typed": True} if typed else {}), **_by(by)})])
            self._apply(appended)
            away = self._manager_away(sprint_id)
            reserved = not away and self._reserve_nudge(sprint_id)
        self._wake_for_message(sprint_id, away, reserved)
        return appended[-1].seq

    def _wake_for_message(self, sprint_id: str, away: bool, reserved: bool) -> None:
        """After a new message's lock is released: bring back an away manager, else dispatch the reserved nudge, else say why it is held.

        `away` and `reserved` are `_manager_away` and `_reserve_nudge` as decided under the lock that appended
        the message (`send_message`, `answer_release_card`); no ingest lock is held here.
        """
        revived = away and self._revive_one(sprint_id)
        if not reserved and not revived:
            with self._ingest:
                self._say_held(NUDGE_HELD, sprint_id)
        if reserved:
            self._dispatch_nudge(sprint_id)

    def _manager_away(self, sprint_id: str) -> bool:
        """Under the ingest lock: whether the sprint's manager is not listed and reads as gone or its account is out (#2445).

        A message to such a manager is the bring-back's business (`_revive_one`) as the poll's `revive()` would
        decide it, not a nudge that only relays to a session nobody lists.
        """
        sprint = self._sprints.get(sprint_id)
        return (sprint is not None and self._launcher is not None and not self._manager_listed(sprint)
                and (self._quota_wait(sprint) is not None
                     or self._gone(sprint, int(self._clock() * 1000))))

    def _reserve_revive(self, sprint: sprints.SprintState, now: int, asked: bool = False) -> str | None:
        """Under the ingest lock: decide the sprint's bring-back and reserve it; `WAKE`, `TAKEOVER` or None (`STALL` appends its row, no job).

        The one decision `revive()` makes for each sprint whose manager is not listed and `_revive_one`
        makes for one: a sprint already reserved for a launch or a nudge is skipped. `asked` is the owner's
        Continue or Retry (#2445): the reservation then carries the mark `_revive_step` reads while it stands.
        """
        sprint_id = sprint.sprint_id
        if sprint_id in self._launching or sprint_id in self._nudging:
            return None
        self._asked.discard(sprint_id)
        step = self._revive_step(sprint, now, asked)
        if asked and step in (sprints.WAKE, sprints.TAKEOVER):
            self._asked.add(sprint_id)
        if step == revive.STALL:
            self._apply(self.log.append([(MANAGER_STALLED, sprint.project_id, {
                "sprint_id": sprint_id, "goal": sprint.goal,
                "reason": revive.stall_reason(sprint)})]))
        elif step == sprints.WAKE:
            self._nudging.add(sprint_id)
            return step
        elif step == sprints.TAKEOVER:
            self._launching[sprint_id] = self._takeover_reservation(sprint, now)
            return step
        return None

    def _revive_one(self, sprint_id: str) -> bool:
        """The decision of `revive()` for one sprint now (#2445): its wake or takeover is reserved and dispatched at once; whether one was."""
        with self._ingest:
            sprint = self._sprints.get(sprint_id)
            if (sprint is None or self._launcher is None or self._stop.is_set()
                    or self._manager_listed(sprint)):
                return False
            step = self._reserve_revive(sprint, int(self._clock() * 1000))
        if step is None:
            return False
        self._dispatch_revive(step, sprint_id)
        return True

    def _dispatch_revive(self, step: str, sprint_id: str) -> None:
        """Hand a reserved wake or takeover to the dispatcher; one that cannot start is reported, never raised."""
        try:
            if step == sprints.WAKE:
                self._dispatch_wake(sprint_id)
            else:
                self._dispatch_launch(sprint_id)
        except Exception as error:
            print(f"console: revive_failed {type(error).__name__}: {error}", file=sys.stderr)

    def _reachable(self, sprint_id: str) -> sprints.SprintState | None:
        """Under the ingest lock: the open sprint when its manager can be nudged, unread or not.

        A sprint with a launch reserved is not reachable: a wake would resume the manager the launch replaces.
        Nor is one whose session stop is reserved or whose manager is stopped (#892): a wake would resume it.
        Nor is one ended by a closing report (#980): its manager is stopped, and stays stopped.
        Nor is one whose manager's account is out of quota (#929): the message waits for the reset.
        """
        sprint = self._sprints.get(sprint_id)
        if (sprint is None or sprint_id in self._launching or sprint_id in self._stopping
                or sprint.stopped_at is not None or sprint.manager is None
                or sprint.manager.state != sprints.STARTED
                or (sprint.closing is not None and sprint.stop_at is None)
                or self._quota_wait(sprint) is not None):
            return None
        return sprint

    def _unreachable_reason(self, sprint_id: str) -> str | None:
        """Under the ingest lock: why the open sprint cannot be nudged, None when it can or is not open (#2445).

        The reasons, in the order `_reachable` tests them, then a manager that reads as gone: launching,
        stopping, stopped, closing, no started manager, its account out until the reset. No reason carries the
        owner's text or the sprint's secret.
        """
        sprint = self._sprints.get(sprint_id)
        if sprint is None:
            return None
        if sprint_id in self._launching:
            return "its manager is launching"
        if sprint_id in self._stopping:
            return "its manager is stopping"
        if sprint.stopped_at is not None:
            return "its manager is stopped"
        if sprint.closing is not None and sprint.stop_at is None:
            return "the sprint is closing"
        if sprint.manager is None or sprint.manager.state != sprints.STARTED:
            return "it has no started manager"
        wait = self._quota_wait(sprint)
        if wait is not None:
            return ("its account is out until " + wait.until if wait.until is not None
                    else "its account is out and no reset time is known")
        if self._gone(sprint, int(self._clock() * 1000)):
            return "its manager is gone"
        return None

    def _say_held(self, kind: str, sprint_id: str) -> None:
        """Under the ingest lock: print `console: <kind> <sprint_id> <reason>` once per change of the sprint's reason (#2445).

        `kind` is `NUDGE_HELD` or `WAKE_HELD`; `_held_said` keeps the last reason printed for each sprint
        and a send that goes through (`_send_nudge`) clears it, so the poll does not repeat a line.
        """
        reason = self._unreachable_reason(sprint_id)
        if reason is None or self._held_said.get(sprint_id) == reason:
            return
        self._held_said[sprint_id] = reason
        print(f"console: {kind} {sprint_id} {reason}", file=sys.stderr)

    def _say_unread(self, sprint_id: str, now: int) -> None:
        """Under the ingest lock: print `console: confirmed_unread <sprint_id> <message ids>` once per change of the sprint's set (#2657).

        The set is the messages the relay delivered that are still unread past `sprints.CONFIRMED_UNREAD_AFTER_MS`;
        `_unread_said` keeps the last set printed and is cleared when the set empties or the sprint ends, so a restart may print it once more."""
        sprint = self._sprints.get(sprint_id)
        ids = () if sprint is None or sprints.ended_at(sprint) is not None else tuple(
            message.message_id for message in sprints.confirmed_unread(sprint, now))
        if not ids:
            self._unread_said.pop(sprint_id, None)
        elif self._unread_said.get(sprint_id) != ids:
            self._unread_said[sprint_id] = ids
            print(f"console: confirmed_unread {sprint_id} {' '.join(map(str, ids))}", file=sys.stderr)

    def _nudgeable(self, sprint_id: str) -> tuple[sprints.SprintState, tuple[sprints.Message, ...]] | None:
        """Under the ingest lock: the reachable sprint and its unread messages when there are any."""
        sprint = self._reachable(sprint_id)
        if sprint is None:
            return None
        unread = sprints.unread(sprint)
        return (sprint, unread) if unread else None

    def _reserve_nudge(self, sprint_id: str) -> bool:
        """Under the ingest lock: reserve the sprint for a nudge; a reserved sprint is marked to nudge again."""
        if self._nudger is None or self._nudgeable(sprint_id) is None:
            return False
        if sprint_id in self._nudging:
            self._nudge_again.add(sprint_id)
            return False
        self._nudging.add(sprint_id)
        return True

    def _dispatch_nudge(self, sprint_id: str) -> None:
        """Hand a reserved sprint's nudge to the dispatcher; one that cannot start is a failed nudge."""
        try:
            self._dispatch(lambda: self._nudge(sprint_id))
        except Exception as error:
            reason = f"the nudge could not start: {type(error).__name__}: {error}"
            with self._ingest:
                self._nudging.discard(sprint_id)
                self._nudge_again.discard(sprint_id)
                self._settled[sprint_id] = int(self._clock() * 1000)
                self._record_nudge(sprint_id, None, None, reason)

    def _wake_settings(self, sprint_id: str, session_id: str, profile: str,
                       cwd: str) -> tuple[str | None, str | None]:
        """Off the ingest lock: the settings path a launch or wake under `profile` of `session_id` must carry, and why it is unknown.

        Only `profile`'s own full listing (stopped sessions included) answers: it shows the session, so the launch is bare
        `(None, None)`; it does not (the record was removed, or another account holds it), so it passes the sprint's name and
        settings file again, `(path, None)`. No seam, or a listing that cannot be read, is a bare launch (a copy is the worse
        failure); an unreadable one also returns its reason.
        """
        if self._full_listing is None:
            return None, None
        shown, failed = self._listing_shows(profile, cwd, session_id)
        if shown is None:
            return None, failed
        if shown:
            return None, None
        return str(manager.settings_path(self._sprint_secrets, sprint_id)), None

    def _listing_shows(self, profile: str, cwd: str, session_id: str) -> tuple[bool | None, str | None]:
        """Off the ingest lock: whether `profile`'s full listing shows `session_id`; None and why when it cannot be read."""
        try:
            with self._client_run(profile):
                return session_id in self._full_listing(profile, cwd), None
        except (_ProfileRemoving, nudge.ListingUnreadable) as error:
            return None, str(error)
        except Exception as error:
            return None, f"{type(error).__name__}: {error}"

    def _wake_found(self, sprint_id: str, session_id: str, profile: str,
                    cwd: str) -> tuple[str | None, str | None, str]:
        """Off the ingest lock: `(settings, why unknown, profile)` for a wake of `session_id`: the profile it is found under (#2445).

        The row's `profile` and every other scanned profile are read in parallel, each full listing (stopped sessions
        included) through `_listing_shows` on a worker of its own, and all of them are waited for within one
        `PRESENCE_BOUND_SECONDS`, never one bound each (#2528); they are taken in that order and the wait ends at the
        first that shows the session, so a profile that answers at once never waits on a slower one. The profile picked is the first in that order
        (the row's own, then the others by name) whose listing shows the session: the wake is bare `(None, None, <that
        profile>)` under it, and that profile is kept as the one that last showed the session (`_shown_under`: `(profile, the time the listing was started in ms)` by `_place_shown`, issue 2568). None
        does: the record was removed, so the wake passes the sprint's name and settings file again, `(path, None,
        profile)`. A listing not back in time is unreadable ("did not return within"), and its worker is left to end
        (the pool is shut down without waiting). No seam, or a profile whose listing cannot be read while none shows the
        session, is a bare wake under `profile` (a copy is the worse failure) with the first reason.
        """
        if self._full_listing is None:
            return None, None, profile
        with self._ingest:
            others = sorted(self._profiles - self._removing - {profile})
        candidates = [profile, *others]
        started_ms = int(self._clock() * 1000)
        pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=len(candidates), thread_name_prefix="console-wake-listing")
        try:
            futures = {candidate: pool.submit(self._listing_shows, candidate, cwd, session_id)
                       for candidate in candidates}
            deadline = time.monotonic() + PRESENCE_BOUND_SECONDS
            failed = None
            for candidate in candidates:
                try:
                    shown, why = futures[candidate].result(timeout=max(0.0, deadline - time.monotonic()))
                except (concurrent.futures.TimeoutError, concurrent.futures.CancelledError):
                    shown, why = None, f"the listing did not return within {PRESENCE_BOUND_SECONDS:g} s"
                if shown is None:
                    failed = failed or why
                elif shown:
                    with self._ingest:
                        self._place_shown(session_id, candidate, started_ms)
                    return None, None, candidate
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        if failed is not None:
            return None, failed, profile
        return str(manager.settings_path(self._sprint_secrets, sprint_id)), None, profile

    def _read_permission(self, project_id: str, root: str) -> permission.Permission:
        """Off the ingest lock: the mode the project's manager runs in; a reader that raises is `FALLBACK`."""
        try:
            return self._permission_reader(project_id, root)
        except Exception as error:
            print(f"console: permission_unreadable {project_id} {type(error).__name__}: {error}",
                  file=sys.stderr)
            return permission.FALLBACK

    def _refresh_settings(self, sprint_id: str, root: str) -> permission.Permission:
        """Write the sprint's manager settings file again before a wake (ADR-console-021); the mode it wrote.

        The content is what a launch writes, from the sprint's stored secret, the project's root as `CONSOLE_SPRINT_ROOT` (ADR-console-103), the mode the project's
        production rules choose now (ADR-console-060) and the allow rules its slug and merge binding give now
        (ADR-console-102), each read off the lock again, never copied from the launch. The write runs under the ingest lock,
        as `withdraw_goal` removes the secret and the file, so a withdrawal can never fall between the read
        and the write and leave a file holding the secret. `NudgeFailed` when the sprint is no longer open,
        when its secret is missing (the wake is not sent without the isolation and permission members) or when
        the file cannot be written (the write's reason).
        """
        with self._ingest:
            sprint = self._sprints.get(sprint_id)
            if sprint is None:
                raise nudge.NudgeFailed("the sprint is no longer open")
            project_id = sprint.project_id
        chosen = self._read_permission(project_id, root)
        allow = self._allow_rules(root)
        with self._ingest:
            if sprint_id not in self._sprints:
                raise nudge.NudgeFailed("the sprint is no longer open")
            secret = sprints.read_secret(self._sprint_secrets, sprint_id)
            if secret is None:
                raise nudge.NudgeFailed("the sprint's secret is missing")
            try:
                manager.write_settings(manager.settings_path(self._sprint_secrets, sprint_id),
                                       {manager.ID_ENV: sprint_id, manager.SECRET_ENV: secret, manager.ROOT_ENV: root},
                                       chosen, allow)
            except manager.LaunchFailed as error:
                raise nudge.NudgeFailed(str(error)) from error
        return chosen

    def _relays_in_bypass(self, sprint_id: str) -> bool:
        """Under the ingest lock: whether the sprint's newest logged mode (ADR-console-060) is bypass, so its relay must come from a bypassing sender (ADR-console-068)."""
        sprint = self._sprints.get(sprint_id)
        return (sprint is not None and sprint.permission is not None
                and sprint.permission.mode == permission.BYPASS)

    def _record_nudge(self, sprint_id: str, through: int | None, route: str | None,
                      reason: str | None, listing_failed: str | None = None,
                      written: permission.Permission | None = None,
                      covers: list[int] | None = None) -> None:
        """Under the ingest lock: append one `sprint.nudged` row for the open sprint and fold it."""
        sprint = self._sprints.get(sprint_id)
        if sprint is None or self._stop.is_set():
            return
        if through is None:
            unread = sprints.unread(sprint)
            if not unread:
                return
            through = unread[-1].message_id
            covers = [message.message_id for message in unread]
        payload = {"sprint_id": sprint_id, "through": through, "covers": covers, "route": route,
                   "ok": reason is None}
        if reason is not None:
            payload["reason"] = reason
        elif self._resume(sprint_id):
            payload["resumed"] = True
        if listing_failed is not None:
            payload["listing_failed"] = listing_failed
        if written is not None:
            payload["permission"] = written.payload()
        self._apply(self.log.append([(SPRINT_NUDGED, sprint.project_id, payload)]))
        if reason is not None:
            print(f"console: nudge_failed {sprint_id} {reason}", file=sys.stderr)
        if listing_failed is not None:
            print(f"console: listing_failed {sprint_id} {listing_failed}", file=sys.stderr)

    def _listed(self, name: str) -> list[sessions.Observation]:
        """Off the ingest lock: the sessions the running listing shows under `name`, lowest session id first."""
        return sorted((o for o in self._listing().values() if o.name == name), key=lambda o: o.session_id)

    def _listed_ids(self, name: str) -> list[str]:
        """Off the ingest lock: the session ids the running listing shows under `name`, lowest first."""
        return [o.session_id for o in self._listed(name)]

    def _working_listed(self, sprint_id: str, observed: list[sessions.Observation]) -> bool:
        """Under the ingest lock: whether the listed manager is not idle (registry, folded session or a fresh reading)."""
        folded = self._manager_session(self._sprints[sprint_id]) if sprint_id in self._sprints else None
        return not (all(sessions.registry_state(o) in idle.IDLE_STATES for o in observed)
                    and (folded is None or folded.state in idle.IDLE_STATES)
                    and not any(self._working_now(o) for o in observed))

    def _reach(self, sprint_id: str, name: str, profile: str, known: str | None,
               cwd: str, relay_route: str = nudge.RELAY, wake_route: str = nudge.WAKE,
               only_idle: bool = False) -> tuple[str | None, str | None, str | None, permission.Permission | None] | None:
        """Off the ingest lock: send the one nudge; `(route, reason, listing_failed, written)`, None when held for quota.

        `written` is the mode the attempt's settings refresh wrote, None when it wrote no file. With `only_idle`
        a manager the final listing shows and that is not idle is sent nothing: `(None, None, None, None)`.
        """
        route, reason, listing_failed, written = None, None, None, None
        try:
            observed, settings, wake_profile = self._listed(name), None, profile
            if not observed and known is not None:
                settings, listing_failed, wake_profile = self._wake_found(sprint_id, known, profile, cwd)
                observed = self._listed(name)  # the full listing is slow: the manager may be running now
            listed = [o.session_id for o in observed]
            with self._ingest:
                if self._held_for_quota(sprint_id):
                    return None
                bypass = self._relays_in_bypass(sprint_id)
                if only_idle and observed and self._working_listed(sprint_id, observed):
                    return None, None, None, None
            if listed:
                route, listing_failed = relay_route, None
                self._send_nudge(nudge.Nudge(sprint_id, route, name, listed[0], profile, cwd,
                                             sender_bypass=bypass))
            elif known is not None:
                route = wake_route
                written = self._refresh_settings(sprint_id, cwd)
                self._send_nudge(nudge.Nudge(sprint_id, route, name, known, wake_profile, cwd, settings))
            else:
                reason = nudge.UNKNOWN_SESSION
        except Exception as error:
            reason = (str(error) if isinstance(error, nudge.NudgeFailed)
                      else f"{type(error).__name__}: {error}")
        return route, reason, listing_failed, written

    def _nudge(self, sprint_id: str) -> None:
        """Tell the sprint's manager to read its inbox, then record the attempt; the reservation ends here."""
        with self._ingest:
            found = self._nudgeable(sprint_id)
            project = None if found is None else self._states.get(found[0].project_id)
            if found is None or project is None:
                self._nudging.discard(sprint_id)
                self._nudge_again.discard(sprint_id)
                follow = self._notice_follow(sprint_id)
            else:
                follow = False
                sprint, unread = found
                covered = self._notice_due.pop(sprint_id, None)
                through = unread[-1].message_id
                heard = {message.message_id for message in unread}
                name = manager.session_name(sprint.project_id, sprint_id)
                profile, known, cwd = sprint.manager.profile, sprint.manager_session, project.root
        if found is None or project is None:
            if follow:
                self._dispatch_notice_nudge(sprint_id)
            return
        reached = self._reach(sprint_id, name, profile, known, cwd)
        if reached is None:
            with self._ingest:
                self._nudging.discard(sprint_id)
                self._nudge_again.discard(sprint_id)
                follow = self._notice_follow(sprint_id)
            if follow:
                self._dispatch_notice_nudge(sprint_id)
            return
        route, reason, listing_failed, written = reached
        again = False
        with self._ingest:
            self._nudging.discard(sprint_id)
            self._settled[sprint_id] = int(self._clock() * 1000)
            wanted = sprint_id in self._nudge_again
            self._nudge_again.discard(sprint_id)
            self._record_nudge(sprint_id, through, route, reason, listing_failed, written,
                               sorted(heard))
            if covered is not None and reason is not None:
                self._notice_due[sprint_id] = max(covered, self._notice_due.get(sprint_id, 0))
            found = self._nudgeable(sprint_id)
            if wanted and found is not None and not self._stop.is_set() \
                    and any(message.message_id not in heard for message in found[1]):
                self._nudging.add(sprint_id)
                again = True
            else:
                follow = self._notice_follow(sprint_id)
        if again:
            self._dispatch_nudge(sprint_id)
        elif follow:
            self._dispatch_notice_nudge(sprint_id)

    def _notice_follow(self, sprint_id: str) -> bool:
        """Under the ingest lock: reserve the sprint for the nudge of a notice still due; whether it did.

        A stopping service, no nudger, an unreachable sprint or one whose project left the registry drops the
        due notice: no nudge can carry it.
        """
        sprint = None if self._stop.is_set() or self._nudger is None else self._reachable(sprint_id)
        if sprint is None or sprint.project_id not in self._states:
            self._notice_due.pop(sprint_id, None)
            return False
        if sprint_id in self._notice_due and sprint_id not in self._nudging:
            self._nudging.add(sprint_id)
            return True
        return False

    def _dispatch_notice_nudge(self, sprint_id: str) -> None:
        """Hand a reserved sprint's notice nudge to the dispatcher; one that cannot start is a failed nudge."""
        try:
            self._dispatch(lambda: self._notice_nudge(sprint_id))
        except Exception as error:
            reason = f"the nudge could not start: {type(error).__name__}: {error}"
            with self._ingest:
                self._nudging.discard(sprint_id)
                self._nudge_again.discard(sprint_id)
                self._settled[sprint_id] = int(self._clock() * 1000)
                self._record_notice_nudge(
                    sprint_id, self._notice_due.pop(sprint_id, None), None, reason)

    def _record_notice_nudge(self, sprint_id: str, covered: int | None, route: str | None,
                             reason: str | None, listing_failed: str | None = None,
                             written: permission.Permission | None = None) -> None:
        """Under the ingest lock: append one `notice.nudged` row for the open sprint and fold it."""
        sprint = self._sprints.get(sprint_id)
        if sprint is None or covered is None or self._stop.is_set():
            return
        payload = {"sprint_id": sprint_id, "notice": covered, "route": route, "ok": reason is None}
        if reason is not None:
            payload["reason"] = reason
        if listing_failed is not None:
            payload["listing_failed"] = listing_failed
        if written is not None:
            payload["permission"] = written.payload()
        self._apply(self.log.append([(NOTICE_NUDGED, sprint.project_id, payload)]))
        if reason is not None:
            print(f"console: notice_nudge_failed {sprint_id} {reason}", file=sys.stderr)
        if listing_failed is not None:
            print(f"console: listing_failed {sprint_id} {listing_failed}", file=sys.stderr)

    def _notice_nudge(self, sprint_id: str) -> None:
        """Tell the sprint's manager to read its inbox for the owner's notice; the reservation ends here."""
        with self._ingest:
            sprint = self._reachable(sprint_id)
            project = None if sprint is None else self._states.get(sprint.project_id)
            if sprint is None or project is None:
                self._nudging.discard(sprint_id)
                self._nudge_again.discard(sprint_id)
                covered = None
            else:
                covered = self._notice_due.pop(sprint_id, None)
                if covered is None:
                    self._nudging.discard(sprint_id)
            if covered is None:
                follow = self._notice_follow(sprint_id)
            else:
                name = manager.session_name(sprint.project_id, sprint_id)
                profile, known, cwd = sprint.manager.profile, sprint.manager_session, project.root
        if covered is None:
            if follow:
                self._dispatch_notice_nudge(sprint_id)
            return
        reached = self._reach(sprint_id, name, profile, known, cwd)
        if reached is None:
            with self._ingest:
                self._nudging.discard(sprint_id)
                self._nudge_again.discard(sprint_id)
                follow = self._notice_follow(sprint_id)
            if follow:
                self._dispatch_notice_nudge(sprint_id)
            return
        route, reason, listing_failed, written = reached
        again = False
        with self._ingest:
            self._nudging.discard(sprint_id)
            self._settled[sprint_id] = int(self._clock() * 1000)
            wanted = sprint_id in self._nudge_again
            self._nudge_again.discard(sprint_id)
            self._record_notice_nudge(sprint_id, covered, route, reason, listing_failed, written)
            if wanted and self._nudgeable(sprint_id) is not None and not self._stop.is_set():
                self._nudging.add(sprint_id)
                again = True
            else:
                follow = self._notice_follow(sprint_id)
        if again:
            self._dispatch_nudge(sprint_id)
        elif follow:
            self._dispatch_notice_nudge(sprint_id)

    def renudge(self) -> None:
        """Nudge again the managers whose message went unread and undelivered for a minute."""
        if self._nudger is None:
            return
        due, noticed, woken = [], [], []
        with self._ingest:
            now = int(self._clock() * 1000)
            for sprint_id in list(self._notice_due):
                if sprint_id not in self._nudging and self._notice_follow(sprint_id):
                    noticed.append(sprint_id)
            for sprint_id, sprint in self._sprints.items():
                self._say_unread(sprint_id, now)
                found = self._nudgeable(sprint_id)
                if found is None and sprints.unread(sprint) and self._reachable(sprint_id) is None:
                    self._say_held(NUDGE_HELD, sprint_id)
                if (found is None or sprint_id in self._nudging
                        or sprints.unreachable(sprint)):
                    continue
                if any(message.delivered_at is None and message.lost_at is None
                       and now - _epoch_ms(message.at) >= sprints.RENUDGE_AFTER_MS
                       for message in found[1]):
                    if sprint.last_nudge_at is not None and \
                            now - _epoch_ms(sprint.last_nudge_at) < sprints.RENUDGE_AFTER_MS:
                        continue
                    self._nudging.add(sprint_id)
                    due.append(sprint_id)
                    continue
                step = sprints.unread_step(sprint, now)
                if step == sprints.RELAY_AGAIN:
                    self._nudging.add(sprint_id)
                    due.append(sprint_id)
                elif step == sprints.WAKE_UNREAD and not self._low_move_starts(sprint):  # a due early move (issue 2488) is not a wake in place
                    self._nudging.add(sprint_id)
                    woken.append(sprint_id)
        for sprint_id in noticed:
            self._dispatch_notice_nudge(sprint_id)
        for sprint_id in due:
            self._dispatch_nudge(sprint_id)
        for sprint_id in woken:
            self._dispatch_unread_wake(sprint_id)

    def _dispatch_unread_wake(self, sprint_id: str) -> None:
        """Hand a reserved sprint's wake for an unread message to the dispatcher; one that cannot start is a failed wake."""
        try:
            self._dispatch(lambda: self._unread_wake(sprint_id))
        except Exception as error:
            reason = f"the wake could not start: {type(error).__name__}: {error}"
            with self._ingest:
                self._nudging.discard(sprint_id)
                self._settled[sprint_id] = int(self._clock() * 1000)
                self._record_nudge(sprint_id, None, nudge.WAKE, reason)

    def _wake_still_due(self, sprint_id: str) -> bool:
        """Under the ingest lock: whether the sprint still needs the wake for an unread message."""
        found = self._nudgeable(sprint_id)
        return (found is not None and found[0].manager_session is not None
                and sprints.unread_step(found[0], int(self._clock() * 1000)) == sprints.WAKE_UNREAD
                and not self._low_move_starts(found[0]))

    def _wake_dropped(self, sprint_id: str, heard: set[int]) -> None:
        """Off the ingest lock: end a wake that sent and recorded nothing, still dispatching a message that arrived meanwhile."""
        with self._ingest:
            self._nudging.discard(sprint_id)
            self._say_held(WAKE_HELD, sprint_id)
            again, follow = self._wake_follow(sprint_id, heard)
        self._dispatch_follow(sprint_id, again, follow)

    def _wake_follow(self, sprint_id: str, heard: set[int]) -> tuple[bool, bool]:
        """Under the ingest lock, the reservation just released: `(again, follow)` as the ordinary nudge decides them."""
        wanted = sprint_id in self._nudge_again
        self._nudge_again.discard(sprint_id)
        found = self._nudgeable(sprint_id)
        if wanted and found is not None and not self._stop.is_set() \
                and any(message.message_id not in heard for message in found[1]):
            self._nudging.add(sprint_id)
            return True, False
        return False, self._notice_follow(sprint_id)

    def _dispatch_follow(self, sprint_id: str, again: bool, follow: bool) -> None:
        if again:
            self._dispatch_nudge(sprint_id)
        elif follow:
            self._dispatch_notice_nudge(sprint_id)

    def _unread_wake(self, sprint_id: str) -> None:
        """Stop the manager's listed session and wake it in place for a message it left unread; the reservation ends here (ADR-console-016)."""
        heard: set[int] = set()
        with self._ingest:
            found = self._nudgeable(sprint_id)
            sprint = None if found is None else found[0]
            project = None if sprint is None else self._states.get(sprint.project_id)
            if (sprint is None or project is None or sprint.manager_session is None
                    or sprints.unread_step(sprint, int(self._clock() * 1000)) != sprints.WAKE_UNREAD
                    or self._low_move_starts(sprint)):
                self._nudging.discard(sprint_id)
                self._say_held(WAKE_HELD, sprint_id)
                again, follow = self._wake_follow(sprint_id, heard)
            else:
                again = follow = None
                name = manager.session_name(sprint.project_id, sprint_id)
                profile, known, cwd = sprint.manager.profile, sprint.manager_session, project.root
                through = found[1][-1].message_id
                heard = {message.message_id for message in found[1]}
        if again is not None:
            self._dispatch_follow(sprint_id, again, follow)
            return
        reason, listing_failed, written, stopped = None, None, None, False
        try:
            listed = self._listing()
            observed = [o for o in listed.values() if o.name == name]
            if observed:
                with self._ingest:
                    sprint = self._sprints.get(sprint_id)
                    folded = None if sprint is None else self._manager_session(sprint)
                    # one session, the one the wake resumes, on the manager's profile, idle, and the
                    # answer still unread: anything else stops nothing (a replacement session, a read inbox)
                    ours = (len(observed) == 1 and observed[0].session_id == known
                            and observed[0].profile in (None, profile))
                    due = (ours and self._wake_still_due(sprint_id)
                           and sessions.registry_state(observed[0]) in idle.IDLE_STATES
                           and (folded is None or folded.state in idle.IDLE_STATES))
                if not due:
                    self._wake_dropped(sprint_id, heard)
                    return
                if self._stopper is None:
                    reason = sprints.STILL_RUNNING_TEXT
                else:
                    try:
                        manager.stop_listed([name], lambda: {known: dataclasses.replace(observed[0], profile=profile)},
                                            self._stop_one)
                        stopped = True
                    except manager.StopFailed as error:
                        reason = str(error)
                if reason is None and self._listed_ids(name):
                    reason = sprints.STILL_RUNNING_TEXT
            if reason is None:
                settings, listing_failed, wake_profile = self._wake_found(sprint_id, known, profile, cwd)
                with self._ingest:
                    held = self._held_for_quota(sprint_id)
                if held:
                    self._wake_dropped(sprint_id, heard)
                    return
                written = self._refresh_settings(sprint_id, cwd)
                shown = self._conclusive_listing()  # fresh and conclusive: the manager may have restarted meanwhile
                with self._ingest:
                    running = any(o.name == name for o in shown.values())
                    gone = not stopped and not self._wake_still_due(sprint_id)
                if running or gone:
                    self._wake_dropped(sprint_id, heard)
                    return
                self._send_nudge(nudge.Nudge(
                    sprint_id, nudge.WAKE, name, known, wake_profile, cwd, settings))
        except Exception as error:
            reason = (str(error) if isinstance(error, nudge.NudgeFailed)
                      else f"{type(error).__name__}: {error}")
        with self._ingest:
            self._nudging.discard(sprint_id)
            self._settled[sprint_id] = int(self._clock() * 1000)
            self._record_nudge(sprint_id, through, nudge.WAKE, reason, listing_failed, written,
                               sorted(heard))
            again, follow = self._wake_follow(sprint_id, heard)
        self._dispatch_follow(sprint_id, again, follow)

    def stop_sprint(self, project_id: str, sprint_id: str) -> None:
        """Append the owner's stop request for an open sprint and nudge its manager with the stop message."""
        with self._ingest:
            sprint = self._sprints.get(sprint_id)
            if sprint is None or sprint.project_id != project_id:
                raise sprints.Refused(sprints.NOT_OPEN)
            if sprint.stop_at is not None:
                raise sprints.Refused(sprints.ALREADY_STOPPING)
            if sprint.stopped_at is not None or sprints.ended_at(sprint) is not None:
                raise sprints.Refused(sprints.ENDED)
            appended = self.log.append([(SPRINT_STOP_REQUESTED, project_id, {
                "sprint_id": sprint_id, "goal": sprint.goal})])
            self._apply(appended)
            reserved = self._reserve_nudge(sprint_id)
        if reserved:
            self._dispatch_nudge(sprint_id)

    def _settle_stops(self) -> None:
        """Start the settle window of every session still to be stopped: a restart loses `_settled`."""
        now = int(self._clock() * 1000)
        for sprint_id, sprint in self._sprints.items():
            if (sprint.stop_at is not None and sprint.stopped_at is None) \
                    or self._done_stop_pending(sprint):
                self._settled[sprint_id] = now
        for sprint_id in self._pending:
            self._settled[sprint_id] = now

    @staticmethod
    def _done_stop_pending(sprint: sprints.SprintState) -> bool:
        """Whether a sprint ended by a closing report still has its manager's session to stop (#980)."""
        return (sprint.closing is not None and sprint.stop_at is None
                and sprint.done_stopped_at is None)

    def _turn_ended(self, sprint: sprints.SprintState) -> bool:
        """Under the ingest lock: whether the manager's session went idle after the sprint's closing report: its state's own time is later."""
        session = self._manager_session(sprint)
        return (session is not None and sprint.closing is not None
                and session.state in idle.IDLE_STATES and session.state_ms is not None
                and session.state_ms > sprints._ms(sprint.closing.at))

    def _reserve_stop(self, sprint_id: str) -> bool:
        """Under the ingest lock: reserve the sprint's session stop unless a launch, nudge or stop holds it."""
        if (sprint_id in self._stopping or sprint_id in self._launching
                or sprint_id in self._nudging):
            return False
        self._stopping.add(sprint_id)
        return True

    def finish_stops(self) -> None:
        """Stop the session of every sprint whose stop is due and not held by a launch, nudge or stop."""
        due = []
        with self._ingest:
            now = int(self._clock() * 1000)
            for sprint_id, sprint in self._sprints.items():
                if (sprints.stop_due(sprint, now)
                        or sprints.done_stop_due(sprint, now, self._turn_ended(sprint))) \
                        and self._reserve_stop(sprint_id):
                    due.append(sprint_id)
            if self._stopper is not None:
                for sprint_id, pending in self._pending.items():
                    if sprints.pending_due(pending, now) and self._reserve_stop(sprint_id):
                        due.append(sprint_id)
        for sprint_id in due:
            self._dispatch_stop(sprint_id)

    def _dispatch_stop(self, sprint_id: str) -> None:
        """Hand a reserved sprint's session stop to the dispatcher; one that cannot start is a failed stop."""
        try:
            self._dispatch(lambda: self._stop_session(sprint_id))
        except Exception as error:
            reason = f"the stop could not start: {type(error).__name__}: {error}"
            with self._ingest:
                self._stopping.discard(sprint_id)
                self._record_stop_failure(sprint_id, reason)

    def _stoppable(self, sprint_id: str) -> str | None:
        """Under the ingest lock: the project of a sprint whose session is to be stopped, else None.

        That is a stopping sprint not yet stopped, or a withdrawn sprint whose stop is pending.
        """
        sprint = self._sprints.get(sprint_id)
        if sprint is not None:
            stopping = sprint.stop_at is not None and sprint.stopped_at is None
            return sprint.project_id if stopping or self._done_stop_pending(sprint) else None
        pending = self._pending.get(sprint_id)
        return pending.project_id if pending is not None else None

    def _record_stop_failure(self, sprint_id: str, reason: str) -> None:
        """Under the ingest lock: append one `manager.stop_failed` row for a stopping sprint, say it, publish."""
        project_id = self._stoppable(sprint_id)
        if project_id is None or self._stop.is_set():
            return
        self._apply(self.log.append([(MANAGER_STOP_FAILED, project_id, {
            "sprint_id": sprint_id, "reason": reason})]))
        print(f"console: manager_stop_failed {sprint_id} {reason}", file=sys.stderr)

    def _stop_session(self, sprint_id: str) -> None:
        """End the stopping sprint's manager session and record the outcome; the reservation ends here."""
        with self._ingest:
            project_id = self._stoppable(sprint_id)
            if project_id is None:
                self._stopping.discard(sprint_id)
                return
            name = manager.session_name(project_id, sprint_id)
            settled = self._settled.get(sprint_id)
        deferred, reason = False, None
        if self._stopper is not None:
            try:
                listed = self._listing()
                if (not any(o.name == name for o in listed.values()) and settled is not None
                        and int(self._clock() * 1000) - settled < sprints.STOP_SETTLE_MS):
                    deferred = True
                else:
                    manager.stop_listed([name], lambda: listed, self._stop_one)
            except manager.StopFailed as error:
                reason = str(error)
            except Exception as error:
                reason = f"{type(error).__name__}: {error}"
        with self._ingest:
            self._stopping.discard(sprint_id)
            if deferred or self._stop.is_set():
                return
            if reason is not None:
                self._record_stop_failure(sprint_id, reason)
            elif self._stoppable(sprint_id) is not None:
                self._apply(self.log.append([(MANAGER_STOPPED, project_id, {
                    "sprint_id": sprint_id})]))

    def _revive_step(self, sprint: sprints.SprintState, now: int, asked: bool = False) -> str | None:
        """Under the ingest lock: the one bring-back decision for the sprint at `now` (milliseconds).

        `asked` (or a reservation the owner's Continue or Retry holds, `_asked`, #2445) is `revive.next_step`'s.
        """
        sprint_id = sprint.sprint_id
        asked = asked or (sprint_id in self._asked and (sprint_id in self._nudging or sprint_id in self._launching))
        out = self._quota_wait(sprint) is not None
        return revive.next_step(
            sprint, self._waiting(sprint),
            self._last_listed.get(sprint.sprint_id, self._revive_since_ms), now,
            self._nudger is not None, out,
            out and sprint.sprint_id not in self._move_cancelled and self._room_elsewhere(sprint),
            self._limit_stopped(sprint), self._ended_run_ms(sprint), asked=asked,
            helper_gone=self._helper_gone(sprint), card_ms=self._card_ms(sprint))

    def _limit_stopped(self, sprint: sprints.SprintState) -> bool:
        """Under the ingest lock: whether the sprint's manager session stopped on a usage limit, either window (#2445).

        The folded state is `sessions.LIMIT`, a StopFailure with error `rate_limit`, whichever window the
        capacity reading names; it is the `limit_stopped` input of `revive.cause`.
        """
        session = self._sessions.get(sprint.manager_session) if sprint.manager_session else None
        session = session or self._manager_session(sprint)
        return session is not None and session.state == sessions.LIMIT

    def _revive_cause(self, sprint: sprints.SprintState, cards: bool = True) -> str | None:
        """Under the ingest lock: `revive.cause` of the sprint, the reason its manager is needed (#2445), None when none.

        A card already answered by an ok revival is spent (`_card_ms`, #2520); with `cards=False` a card is no cause at all."""
        return revive.cause(sprint, self._waiting(sprint), self._limit_stopped(sprint), self._ended_run_ms(sprint),
                            self._last_listed.get(sprint.sprint_id, self._revive_since_ms), self._card_ms(sprint), cards)

    def _room_elsewhere(self, sprint: sprints.SprintState) -> bool:
        """Under the ingest lock: whether a takeover would land on another account with room (#1278).

        The view is the launch's own (`_prepared_launch`: signed in, not removing, the owner's
        exclusions and pin), so the decision and the launch agree. The chosen profile must not be
        the manager's, must share no account with it, and must read as having room: an unread
        profile or the launcher's last-used fallback is no reason to leave a session that only waits.
        The accounts are also compared by the proxy account id of each profile's counted reading
        (#1279), because a profile known only by that id has no sign-in account to group it. A late
        reply from an account a profile left does not count.
        """
        return self._move_target(sprint) is not None

    def _quota_target(self, sprint: sprints.SprintState, now: int) -> str | None:
        """Under the ingest lock: the profile a takeover moves to because the manager's account is out, else None."""
        if (self._quota_wait(sprint) is not None
                and revive.quota_move(sprint, self._waiting(sprint),
                                      self._last_listed.get(sprint.sprint_id,
                                                            self._revive_since_ms),
                                      now, self._nudger is not None, self._limit_stopped(sprint),
                                      self._ended_run_ms(sprint), self._card_ms(sprint))):
            return self._move_target(sprint)
        return None

    def _move_view(self) -> Mapping:
        """Under the ingest lock: the capacity view a quota move reads its target and accounts from."""
        return capacity.capacity_view(self._profiles - self._removing, self._capacity, self._clock(),
                                      self._signins, excluded=self._excluded, pinned=self._pinned,
                                      owners=self._owners_now())

    def _takeover_reservation(self, sprint: sprints.SprintState, now: int) -> "_TakeoverReservation":
        """Under the ingest lock: the reservation of a takeover, a quota move carrying its target, account and pin."""
        target = self._quota_target(sprint, now)
        if target is None:
            return _TakeoverReservation()
        view = self._move_view()
        return _TakeoverReservation(target, capacity.move_account(view, self._capacity, self._signins, target), self._pinned)

    def _listed_move_due(self, sprint: sprints.SprintState, now: int, cancelled: bool = False,
                         token: object = None) -> bool:
        """Under the ingest lock: whether a listed manager of the sprint waits on quota and may be moved (#1378).

        Everything the move needs but the session's own state: a launcher and a stopper, a started
        manager on an open sprint that is not stalled, a cause for its manager (`revive.cause` with `cards=False`: work, an unread
        message or answer, a usage-limit stop or an ended run, #2445; an open owner card is no cause, so a manager whose sprint only
        waits on the owner stays where it is until one of those arrives, #2520, ADR-console-153), fewer than `revive.LIMIT` counted
        revivals in the window, an account that is out and no cancelled move for it (`cancelled=True`
        does not read that mark). The no-progress mark does not hold the move (#2418): a marked sprint
        is moved as an unmarked one is, and `_record_launch` records it continued. The early move (`_low_move`, issue 2488) is due
        in place of the quota wait, with no cause for the manager and no `cancelled` reading of its own mark. A manager whose listed session
        is working is not moved, offered no Move and left to the reset's row (issue 2539): only a later idle reading
        makes the move due. With the `token` of a move under way it reads the account that move pinned (`_manager_profile`).
        """
        return (self._launcher is not None and self._stopper is not None
                and not manager.listed_working(self._manager_sessions(sprint))
                and sprint.manager is not None and sprint.manager.state == sprints.STARTED
                and sprint.stop_at is None and sprint.stopped_at is None
                and sprint.closing is None and sprint.stalled is None
                and revive.counted(sprint, now) < revive.LIMIT
                and ((self._revive_cause(sprint, cards=False) is not None
                      and self._quota_wait(sprint, token) is not None
                      and (cancelled or sprint.sprint_id not in self._move_cancelled))
                     or (not cancelled and self._low_move(sprint, token) is not None)))

    def _move_note(self, sprint: sprints.SprintState, now: int) -> "capacity.MoveNote | None":
        """Under the ingest lock: why a manager whose listed move would be due but for the cancel mark is not moving."""
        if not self._listed_move_due(sprint, now, cancelled=True):
            return None
        return capacity.move_note(self._move_target(sprint), sprint.sprint_id in self._move_cancelled,
                                  sprint.sprint_id in self._unmatched)

    def _listed_move_reservation(self, sprint: sprints.SprintState,
                                 now: int) -> "_ListedMoveReservation | None":
        """Under the ingest lock: the reservation moving a listed, idle manager off an account that is out or low (`_low_move`), else None."""
        if not self._listed_move_due(sprint, now):
            return None
        session = self._manager_session(sprint)
        if session is None or session.state not in idle.IDLE_STATES:
            return None
        low = self._low_move(sprint)
        target = self._move_target(sprint, low is not None)
        if target is None:
            return None
        view = self._move_view()
        return _ListedMoveReservation(
            target, capacity.move_account(view, self._capacity, self._signins, target), self._pinned,
            mine=self._manager_profile(sprint), session=manager.live_session(sprint, self._accounted_sessions(sprint)),
            low=low)

    def _unstopped_manager(self, sprint: sprints.SprintState, stopped: set[str]) -> bool:
        """Under the ingest lock: whether a folded session carrying the manager's name is not one the move stopped."""
        return any(s.session_id not in stopped for s in self._manager_sessions(sprint))

    def _move_manager_gone(self, sprint_id: str, token: "_ListedMoveReservation",
                           listed: Mapping[str, sessions.Observation]) -> bool:
        """Under the ingest lock: whether `listed` and the folded sessions show no manager of the sprint left after its stop.

        A listed session that carries the manager's name or is one the move stopped (whatever
        name it shows now) is a manager left, and so is a folded session of that name the move did
        not stop. Seeing the name listed marks the sprint as listed just now.
        """
        sprint = self._sprints.get(sprint_id)
        if sprint is None:
            return False
        name = manager.session_name(sprint.project_id, sprint_id)
        if any(o.name == name for o in listed.values()):
            self._last_listed[sprint_id] = int(self._clock() * 1000)
            return False
        return not (any(o.session_id in token.stopped for o in listed.values())
                    or self._unstopped_manager(sprint, token.stopped))

    def _move_failed(self, sprint_id: str, token: object, reason: str) -> None:
        """End the move as cancelled and write `console: quota_move_failed <sprint_id> <reason>`."""
        print(f"console: quota_move_failed {sprint_id} {reason}", file=sys.stderr)
        with self._ingest:
            self._cancel_move(sprint_id, token)

    def _move_standing(self, sprint_id: str, token: "_ListedMoveReservation",
                       listed: Mapping[str, sessions.Observation] | None = None
                       ) -> sprints.SprintState | None:
        """Under the ingest lock: the sprint when its move still stands, else None after ending the reservation.

        The move stands while it is still due and `_move_holds`. With `listed` (the listing just
        read) the manager must also be safe to stop: every listed session carrying its name
        shows no fresh busy reading (`_working_now`) and every folded one is idle or at its limit
        (else the reservation is released, the manager works), and every listed one is on the
        profile the move pinned (`_manager_profile`, else the move is cancelled, the profile
        and the listing disagree).
        """
        sprint = self._sprints.get(sprint_id)
        if sprint is None or not self._listed_move_due(sprint, int(self._clock() * 1000), token=token):
            self._release(sprint_id, token)
            return None
        view = capacity.capacity_view(
            self._read_profiles() - self._removing, self._capacity, self._clock(),
            self._signins, excluded=self._excluded, pinned=self._pinned,
            owners=self._owners_now())
        if not self._move_holds(view, sprint, token):
            self._cancel_move(sprint_id, token)
            return None
        if listed is None:
            return sprint
        name = manager.session_name(sprint.project_id, sprint_id)
        mine = [o for o in listed.values() if o.name == name]
        if (any(self._working_now(o) for o in mine)
                or any(s.state not in idle.IDLE_STATES for s in self._manager_sessions(sprint))):
            self._release(sprint_id, token)
            return None
        running = self._manager_profile(sprint, token)
        if any((o.profile or sessions.DEFAULT_PROFILE) != running for o in mine):
            self._cancel_move(sprint_id, token)
            return None
        return sprint

    def _stop_for_move(self, sprint_id: str, token: "_ListedMoveReservation"
                       ) -> Mapping[str, sessions.Observation] | None:
        """Stop the listed manager's sessions for its move, off the lock; the listing after the stop, or None.

        Both listings are conclusive (a session file that cannot be read fails the move, it is
        never taken for a manager that is gone). The move is checked under the lock before the
        listing and again after it, just before the stop (`_move_standing`). None ends the
        reservation: released when the move no longer applies, the manager works again or nothing
        was listed to stop (the bring-back owns a gone manager), cancelled when the move no longer
        holds or a listing or a stop failed, which also writes `console: quota_move_failed
        <sprint_id> <reason>`.
        """
        with self._ingest:
            if self._move_standing(sprint_id, token) is None:
                return None

        def stop(session_id: str, profile: str) -> None:
            self._stop_one(session_id, profile)
            token.stopped.add(session_id)

        try:
            listed = self._conclusive_listing()
            with self._ingest:
                sprint = self._move_standing(sprint_id, token, listed)
                if sprint is None:
                    return None
                name = manager.session_name(sprint.project_id, sprint_id)
            manager.stop_listed([name], lambda: listed, stop)
            if not token.stopped and not token.asked:
                with self._ingest:
                    self._release(sprint_id, token)
                return None
            return self._conclusive_listing()
        except Exception as error:
            self._move_failed(sprint_id, token, str(error) if isinstance(error, manager.StopFailed)
                              else f"{type(error).__name__}: {error}")
            return None

    def _cancel_move(self, sprint_id: str, token: object) -> None:
        """Under the ingest lock: end a quota move that no longer holds, and keep it from being decided again.

        The mark stays until the manager's account has room (`_quota_wait`), so the sprint waits
        for the reset with its session kept to wake instead of being replaced by a later poll (#1279). An early move (issue 2488)
        is recorded by its warning key instead (`manager.held`, `SprintState.low_cancelled`): `_quota_wait` clears `_move_cancelled` while the account has room.

        A cancel after the stop (`token.stopped` not empty, `session` and `mine` known, issue 2568) leaves the manager's session
        stopped and not the record's: the move keeps `(session, account, the record's manager_session)` in `_pinned_wake` so that
        `_revive_wake` resumes that session under that account, while the record still names the same manager session.
        """
        if (isinstance(token, _ListedMoveReservation) and token.stopped
                and token.session is not None and token.mine is not None):
            sprint = self._sprints.get(sprint_id)
            if sprint is not None:
                self._pinned_wake[sprint_id] = (token.session, token.mine, sprint.manager_session)
        if isinstance(token, _ListedMoveReservation) and token.low is not None:
            sprint = self._sprints.get(sprint_id)
            if sprint is not None:
                self._call_off_early_move(sprint, token.low, LOW_MOVE_CALLED_OFF)
        else:
            self._move_cancelled.add(sprint_id)
        self._release(sprint_id, token)

    def _call_off_early_move(self, sprint: sprints.SprintState, key: str, reason: str) -> None:
        """Under the ingest lock: end the early move of the warning `key` for good and tell the manager it carries on here.

        One append holds the `manager.held` row that keeps `key` in `SprintState.low_cancelled` and the plain message
        (`low_allowance.CALLED_OFF_TEXT`) that the move will not happen, so a warning gets one message, a restart keeps it,
        and the manager the warning told to start no new delivery is not left idle. A key already called off adds nothing."""
        if key in sprint.low_cancelled:
            return
        self._apply(self.log.append([
            (MANAGER_HELD, sprint.project_id, {
                "sprint_id": sprint.sprint_id, "goal": sprint.goal, "reason": reason, sprints.LOW_ALLOWANCE: key}),
            (SPRINT_MESSAGED, sprint.project_id, {
                "sprint_id": sprint.sprint_id, "goal": sprint.goal, "text": low_allowance.CALLED_OFF_TEXT,
                sprints.LOW_ALLOWANCE_OFF: key})]))

    def _move_holds(self, view: Mapping, sprint: sprints.SprintState,
                    token: "_TakeoverReservation") -> bool:
        """Under the ingest lock: whether the reserved quota move still stands (#1279).

        The manager's account is still out, the owner's pin is the one in force when it was
        reserved, the target is still the same account, and it is still another account with room. An early move
        (`_low_move`) stands in place of the account being out, and its target must still read more than 15 percent left.
        """
        return (token.target is not None
                and (self._quota_wait(sprint, token) is not None
                     or (isinstance(token, _ListedMoveReservation) and token.low is not None
                         and self._low_move(sprint, token) is not None
                         and low_allowance.room(next((e for e in view["profiles"] if e["profile"] == token.target), None))))
                and self._pinned == token.pinned
                and capacity.move_account(view, self._capacity, self._signins, token.target) == token.account
                and capacity.room_for_move(view, self._capacity, self._signins,
                                           self._waiting_logins(), sprint, self._manager_profile(sprint, token),
                                           token.target))

    def _awaits_reset(self, sprint: sprints.SprintState) -> bool:
        """Under the ingest lock: whether the sprint is open, not stopping, and its manager waits on its account's reset
        (a stop requested is not yet an end, `ended_at`, but nothing then resumes by itself)."""
        return (sprints.ended_at(sprint) is None and sprint.stop_at is None
                and self._quota_wait(sprint) is not None)

    def _move_target(self, sprint: sprints.SprintState, low: bool = False) -> str | None:
        """Under the ingest lock: the profile a quota move would take over on, else None.

        With `low`, the early move's (issue 2488): the choice must also read more than 15 percent of its week left."""
        view = self._move_view()
        waiting, mine = self._waiting_logins(), self._manager_profile(sprint)
        if low:  # rank only the accounts the move may take (not the manager's own, even one its starter owns); a pin stays in force
            view = {**view, "profiles": [
                e if e.get("pinned") or (low_allowance.room(e) and capacity.room_for_move(
                    view, self._capacity, self._signins, waiting, sprint, mine, e["profile"]))
                else {**e, "excluded": True} for e in view["profiles"]]}
        choice = manager.choose_profile(view, self._use.last, sprint.started_by, waiting)
        return choice if capacity.room_for_move(view, self._capacity, self._signins, waiting, sprint, mine,
                                                choice) and (not low or low_allowance.room(
                                                    next((e for e in view["profiles"] if e["profile"] == choice), None))) else None

    def _continue_at_reset(self) -> None:
        """Under the ingest lock: record `sprint.continued` by the console for each open sprint whose no-progress mark the
        reset of its manager's account clears (issue 2400, ADR-console-117): marked, its manager's account read as having
        room now (a reading of it, not a profile the console lacks) and `capacity.account_out_through` open or at or after
        the mark. The fold is persisted, so a reset that came while the console was down is recorded on the first poll
        after start."""
        view = capacity.capacity_view(self._profiles, self._capacity, self._clock(), self._signins)
        for sprint_id, sprint in list(self._sprints.items()):
            if (sprint.no_progress_at is None or sprint.manager is None or sprints.ended_at(sprint) is not None
                    or self._quota_wait(sprint) is not None):
                continue
            mine = self._manager_profile(sprint)
            room = next((e for e in view["profiles"] if e["profile"] == mine), None)
            if room is None or room["state"] not in ("ok", "reset") or room["signin"]["state"] == "signed_out":
                continue
            through = capacity.account_out_through(view, self._capacity, self._signins, mine)
            if through is not None and through >= datetime.fromisoformat(sprint.no_progress_at).timestamp():
                self._apply(self.log.append([(SPRINT_CONTINUED, sprint.project_id, {
                    "sprint_id": sprint_id, "goal": sprint.goal})]))

    def _stopped_without_room(self, sprint: sprints.SprintState, now: int) -> bool:
        """Under the ingest lock: whether the sprint's manager is stopped on an out account with no account to move it to (#2445).

        The caller has read that the manager waits on its account's reset (`_awaits_reset`) and that `_move_target`
        finds no account with room. The manager is stopped when it is gone (`_gone`) or stopped on its usage limit
        (`_limit_stopped`), the sprint is not stalled and has a cause for its manager (`revive.cause`).
        """
        return (sprint.manager is not None and sprint.manager.state == sprints.STARTED and sprint.stalled is None
                and (self._limit_stopped(sprint) or self._gone(sprint, now))
                and self._revive_cause(sprint) is not None)

    def revive(self) -> None:
        """Bring back each manager that is gone while its sprint has work (#893)."""
        if self._launcher is None:
            return
        jobs: list[tuple[str, str]] = []
        with self._ingest:
            if self._stop.is_set():
                return
            now = int(self._clock() * 1000)
            for sprint_id in [key for key in self._last_listed if key not in self._sprints]:
                del self._last_listed[sprint_id]
            self._move_cancelled.intersection_update(self._sprints)
            self._unmatched.intersection_update(self._sprints)
            self._continue_at_reset()
            warned = self._post_low_allowance()
            notes = {}
            room = set()
            no_room = set()
            unmoved = set()
            for sprint_id, sprint in list(self._sprints.items()):
                if self._awaits_reset(sprint):
                    if self._move_target(sprint) is not None:
                        room.add(sprint_id)
                        if self._manager_listed(sprint) and not self._listed_move_due(sprint, now, cancelled=True):
                            unmoved.add(sprint_id)  # a listed manager moves only through `_listed_move_due`: no card promises a move
                    elif self._stopped_without_room(sprint, now):
                        no_room.add(sprint_id)
                if (note := self._move_note(sprint, now)) is not None:
                    notes[sprint_id] = note
                if self._manager_listed(sprint):
                    self._unmatched.discard(sprint_id)
                    if (sprint_id not in self._launching and sprint_id not in self._nudging
                            and sprint_id not in self._stopping):
                        moved = self._listed_move_reservation(sprint, now)
                        if moved is not None:
                            self._launching[sprint_id] = moved
                            jobs.append((sprints.TAKEOVER, sprint_id))
                        elif ((low := self._low_move(sprint)) is not None and self._listed_move_due(sprint, now)
                              and self._move_target(sprint, True) is None):
                            self._call_off_early_move(sprint, low, LOW_MOVE_NO_ROOM)
                    if sprint_id not in self._launching:  # a move that stands keeps the time it read its cause at: the ended run it moves for
                        self._last_listed[sprint_id] = now
                    continue
                if sprint_id in self._launching or sprint_id in self._nudging:
                    continue
                step = self._reserve_revive(sprint, now)
                if step is not None:
                    jobs.append((step, sprint_id))
            if notes != self._move_notes or room != self._room or unmoved != self._unmoved or no_room != self._no_room:
                self._move_notes, self._room, self._unmoved = notes, frozenset(room), frozenset(unmoved)
                self._no_room = frozenset(no_room)
                self._publish()
        for sprint_id in warned:
            self._dispatch_nudge(sprint_id)
        for step, sprint_id in jobs:
            self._dispatch_revive(step, sprint_id)

    def _low_keys(self, view: Mapping, profile: str) -> tuple[str, ...]:
        """The warning keys of the account `profile` runs under in `view` (`low_allowance.warning_keys`), `()` when it has room
        or its reading has no week reset time."""
        entry = next((e for e in view["profiles"] if e["profile"] == profile), None)
        return low_allowance.warning_keys(entry, capacity.move_account(view, self._capacity, self._signins, profile)[1])

    def _low_move(self, sprint: sprints.SprintState, token: object = None) -> str | None:
        """Under the ingest lock: the warning key of the sprint's early move (issue 2488) when it holds, else None.

        It holds when the account the manager runs under (`_manager_profile`, the pinned one during a move) still reads 15 percent
        or less left and is not out, `low_allowance.move_due` holds for that key, that key's early move was not called off
        (`SprintState.low_cancelled`), the sprint's report states no pause or wait that holds, and no engine run the manager
        started is moving or waiting (its session's stop would cut a delivery that runs as its background task)."""
        profile = self._manager_profile(sprint, token)
        if profile is None or sprints.stated_hold(
                sprint, int(self._clock() * 1000), self._helper_gone(sprint)) is not None or any(
                state.project == sprint.project_id and state.starter is not None
                and manager.is_manager_session(sprint, state.starter)
                and engine_runs.reading(state) in ("moving", "waiting") for state in self._engine_states):
            return None
        keys = self._low_keys(capacity.capacity_view(self._profiles, self._capacity, self._clock(), self._signins), profile)
        key = low_allowance.move_due(sprint, keys, self._clock())
        return None if key is None or key in sprint.low_cancelled else key

    def _low_move_starts(self, sprint: sprints.SprintState) -> bool:
        """Under the ingest lock: whether the sprint's early move would start now (`_listed_move_reservation`: the gates of
        `_listed_move_due`, an idle reading and an account to go to); otherwise an unread message is still woken in place."""
        reservation = self._listed_move_reservation(sprint, int(self._clock() * 1000))
        return reservation is not None and reservation.low is not None

    def _post_low_allowance(self) -> list[str]:
        """Under the ingest lock: post the low-allowance warning (issue 2488, `low_allowance`) to each open sprint whose started
        manager runs under an account that reads 15 percent or less left and holds no warning of that key yet.

        The sprint ids returned are reserved for a nudge, which the caller dispatches after the lock. A manager that is not
        listed is not reserved: its wake or takeover (`_reserve_revive`) delivers the warning and is not skipped by a nudge."""
        view, rows = None, []
        for sprint in self._sprints.values():
            if (sprint.manager is None or sprint.manager.state != sprints.STARTED or sprint.stop_at is not None
                    or sprints.ended_at(sprint) is not None or (profile := self._manager_profile(sprint)) is None):
                continue
            if view is None:
                view = capacity.capacity_view(self._profiles, self._capacity, self._clock(), self._signins)
            keys = self._low_keys(view, profile)
            if keys and low_allowance.find(sprint, keys) is None:
                rows.append((SPRINT_MESSAGED, sprint.project_id, {
                    "sprint_id": sprint.sprint_id, "goal": sprint.goal, "text": low_allowance.WARNING_TEXT,
                    sprints.LOW_ALLOWANCE: keys[0]}))
        if not rows:
            return []
        self._apply(self.log.append(rows))
        return [row[2]["sprint_id"] for row in rows
                if self._manager_listed(self._sprints[row[2]["sprint_id"]])
                and self._reserve_nudge(row[2]["sprint_id"])]

    def _dispatch_wake(self, sprint_id: str) -> None:
        """Hand a reserved sprint's wake to the dispatcher; one that cannot start is a failed wake."""
        try:
            self._dispatch(lambda: self._revive_wake(sprint_id))
        except Exception as error:
            reason = f"the wake could not start: {type(error).__name__}: {error}"
            with self._ingest:
                self._nudging.discard(sprint_id)
                self._settled[sprint_id] = int(self._clock() * 1000)
                self._record_wake(sprint_id, False, reason, False)

    def _record_wake(self, sprint_id: str, ok: bool, reason: str | None, back: bool,
                     listing_failed: str | None = None,
                     written: permission.Permission | None = None, session_id: str | None = None) -> None:
        """Under the ingest lock: append one `manager.woken` row for the open sprint and fold it.

        The row names `session_id`, the session a wake resumed in place of the record's (issue 2568), else the record's."""
        sprint = self._sprints.get(sprint_id)
        if sprint is None or self._stop.is_set():
            return
        payload = {"sprint_id": sprint_id, "goal": sprint.goal,
                   "session_id": session_id or sprint.manager_session or "", "ok": ok}
        if reason is not None:
            payload["reason"] = reason
        if back:
            payload["back"] = True
        if ok and self._resume(sprint_id):
            payload["resumed"] = True
        if listing_failed is not None:
            payload["listing_failed"] = listing_failed
        if written is not None:
            payload["permission"] = written.payload()
        self._apply(self.log.append([(MANAGER_WOKEN, sprint.project_id, payload)]))
        if not ok:
            print(f"console: wake_failed {sprint_id} {reason}", file=sys.stderr)
        if listing_failed is not None:
            print(f"console: listing_failed {sprint_id} {listing_failed}", file=sys.stderr)

    def _wake_due(self, sprint_id: str) -> sprints.SprintState | None:
        """Under the ingest lock: the open sprint when a wake of its manager is still the step."""
        sprint = self._sprints.get(sprint_id)
        if (sprint is None or sprint.manager is None or self._manager_listed(sprint)
                or self._revive_step(sprint, int(self._clock() * 1000)) != sprints.WAKE):
            return None
        return sprint

    def _revive_wake(self, sprint_id: str) -> None:
        """Resume the sprint's stopped manager in place, then record the attempt; the reservation ends here.

        It wakes the record's session under the record's account, unless a move cancelled after its stop kept the session it
        stopped and the account it ran under (`_pinned_wake`, issue 2568) and the record still names the manager session it
        had then: that pair is woken instead, named in the `manager.woken` row, and dropped once its nudge is sent."""
        with self._ingest:
            sprint = self._wake_due(sprint_id)
            project = None if sprint is None else self._states.get(sprint.project_id)
            if sprint is None or project is None:
                self._nudging.discard(sprint_id)
                self._say_held(WAKE_HELD, sprint_id)
                return
            name = manager.session_name(sprint.project_id, sprint_id)
            session_id, profile, root = sprint.manager_session, sprint.manager.profile, project.root
            pinned = self._pinned_wake.get(sprint_id)
            if pinned is not None and pinned[2] == sprint.manager_session:
                session_id, profile = pinned[0], pinned[1]
            else:
                pinned = None
            seen_before = sprint.manager_seen_seq
        reason, listing_failed, written = None, None, None
        try:
            if any(o.name == name for o in self._listing().values()):
                with self._ingest:
                    self._last_listed[sprint_id] = int(self._clock() * 1000)
                    self._nudging.discard(sprint_id)
                return
            settings, listing_failed, wake_profile = self._wake_found(sprint_id, session_id, profile, root)
            with self._ingest:
                if self._wake_due(sprint_id) is None:
                    self._nudging.discard(sprint_id)
                    self._say_held(WAKE_HELD, sprint_id)
                    return
            written = self._refresh_settings(sprint_id, root)
            self._send_nudge(nudge.Nudge(
                sprint_id, nudge.REVIVE, name, session_id, wake_profile, root, settings))
            if pinned is not None:
                with self._ingest:
                    self._pinned_wake.pop(sprint_id, None)
        except Exception as error:
            reason = (str(error) if isinstance(error, nudge.NudgeFailed)
                      else f"{type(error).__name__}: {error}")
        with self._ingest:
            self._nudging.discard(sprint_id)
            self._asked.discard(sprint_id)
            self._settled[sprint_id] = int(self._clock() * 1000)
            sprint = self._sprints.get(sprint_id)
            back = (reason is None and sprint is not None
                    and (self._manager_listed(sprint) or sprint.manager_seen_seq != seen_before))
            self._record_wake(sprint_id, reason is None, reason, back, listing_failed, written,
                              None if pinned is None else session_id)

    def _active_ms(self, sprint: sprints.SprintState,
                   session: sessions.SessionState | None) -> int | None:
        """Under the ingest lock: the latest movement of the manager's runs or send to it, else None."""
        times = [self._settled.get(sprint.sprint_id)]
        if session is not None:
            times.append(self._moved.get(session.session_id))
        known = [t for t in times if t is not None]
        return max(known) if known else None

    def _run_moved(self, session: sessions.SessionState | None) -> int | None:
        """Under the ingest lock: the latest movement of a run of the session still in progress, else None."""
        if session is None:
            return None
        moved = [state.moved_ms for (sid, _), state in self._deliveries.items()
                 if sid == session.session_id]
        moved += [ms for (sid, _), ms in self._run_moves.items() if sid == session.session_id]
        return max(moved) if moved else None

    def _run_wait(self, sprint: sprints.SprintState, session: sessions.SessionState | None,
                  now_ms: int) -> bool:
        """Under the ingest lock: whether a run of the session still in progress reads a wait of
        ADR-console-050 inside the quiet window (#1381)."""
        if session is None or self._run_moved(session) is None:
            return False
        issues = {issue.issue for (sid, _), state in self._deliveries.items()
                  if sid == session.session_id for issue in state.issues}
        waits = wait_signals(sprint, self._movement.get(sprint.project_id), issues=issues)
        return fresh_wait(waits, now_ms) is not None

    def nudge_idle(self) -> None:
        """Tell each idle manager whose sprint has work to go on, and give up after too many tries (#929)."""
        if self._nudger is None:
            return
        jobs: list[str] = []
        with self._ingest:
            if self._stop.is_set():
                return
            now = int(self._clock() * 1000)
            self._quota_held.intersection_update(self._sprints)
            for sprint_id in [s for s in self._pinned_wake if s not in self._sprints]:
                del self._pinned_wake[sprint_id]
            for sprint_id, sprint in list(self._sprints.items()):
                if (sprint_id in self._nudging or sprint_id in self._launching
                        or sprint_id in self._stopping):
                    continue
                session = self._manager_session(sprint)
                waiting = self._waiting(sprint)
                quota = self._quota_wait(sprint)
                if quota is None and (
                        sprint.manager is None or sprint.manager.state != sprints.STARTED
                        or (session is not None and session.state == sessions.WORKING)):
                    self._quota_held.discard(sprint_id)
                answered, moved = sprint_progress(sprint, self._worked, self._deliveries, self._engine_states,
                                                  self._engine_events, now)
                if sprint.no_progress_at is not None and not no_progress_shown(sprint, answered, moved):
                    # the card is no longer true: the manager answered or a delivery moved since its window start
                    self._apply(self.log.append([(MANAGER_PROGRESSED, sprint.project_id, {"sprint_id": sprint_id})]))
                    continue
                step = idle.next_step(sprint, waiting, session, self._active_ms(sprint, session),
                                      quota is not None, now, run_ms=self._run_moved(session),
                                      run_wait=self._run_wait(sprint, session, now), answered_ms=answered,
                                      moved_ms=moved, helper_gone=self._helper_gone(sprint))
                if step == idle.GIVE_UP:
                    status = sprint.report.status if sprint.report is not None else None
                    self._apply(self.log.append([(MANAGER_NO_PROGRESS, sprint.project_id, {
                        "sprint_id": sprint_id, "goal": sprint.goal, "status": status})]))
                elif step == idle.NUDGE:
                    self._nudging.add(sprint_id)
                    jobs.append(sprint_id)
        for sprint_id in jobs:
            self._dispatch_idle(sprint_id)

    def retry_lost(self) -> None:
        """Send the manager whose turn ended early after it read a message the sentence of the retry, a bounded number of times (#2398)."""
        if self._nudger is None:
            return
        jobs: list[str] = []
        with self._ingest:
            if self._stop.is_set():
                return
            now = int(self._clock() * 1000)
            for sprint_id in list(self._sprints):
                sprint = self._reachable(sprint_id)
                if sprint is None:
                    if sprints.retry_step(self._sprints[sprint_id], now) == sprints.RETRY:
                        self._say_held(NUDGE_HELD, sprint_id)
                    continue
                if sprint_id in self._nudging or sprints.retry_step(sprint, now) != sprints.RETRY:
                    continue
                self._nudging.add(sprint_id)
                jobs.append(sprint_id)
        for sprint_id in jobs:
            self._dispatch_retry(sprint_id)

    def _dispatch_retry(self, sprint_id: str) -> None:
        """Hand a reserved sprint's retry to the dispatcher; one that cannot start is a failed try."""
        try:
            self._dispatch(lambda: self._retry(sprint_id))
        except Exception as error:
            reason = f"the retry could not start: {type(error).__name__}: {error}"
            with self._ingest:
                found = self._retry_covers(sprint_id)
                self._nudging.discard(sprint_id)
                self._settled[sprint_id] = int(self._clock() * 1000)
                self._record_retry(sprint_id, found, None, reason)

    def _retry_covers(self, sprint_id: str) -> tuple[int, ...]:
        """Under the ingest lock: the ids of the given-back messages due a try now, none when the sprint is not reachable."""
        sprint = self._reachable(sprint_id)
        return () if sprint is None else sprints.retry_due(sprint, int(self._clock() * 1000))

    def _record_retry(self, sprint_id: str, covers: tuple[int, ...], route: str | None,
                      reason: str | None, written: permission.Permission | None = None) -> None:
        """Under the ingest lock: append one `sprint.retried` row for the open sprint and fold it."""
        sprint = self._sprints.get(sprint_id)
        if sprint is None or not covers or self._stop.is_set():
            return
        payload = {"sprint_id": sprint_id, "covers": list(covers), "route": route,
                   "ok": reason is None}
        if reason is not None:
            payload["reason"] = reason
        if written is not None:
            payload["permission"] = written.payload()
        self._apply(self.log.append([(SPRINT_RETRIED, sprint.project_id, payload)]))
        if reason is not None:
            print(f"console: retry_failed {sprint_id} {reason}", file=sys.stderr)

    def _retry(self, sprint_id: str) -> None:
        """Send the retry sentence to the manager of a sprint, then record the try; the reservation ends here.

        A listed idle manager is relayed to, an unlisted one with a known session is woken in place with
        the wake's listing checks and settings refresh, a listed working one is sent nothing (the next
        poll decides again); `_reach` judges that on the listing it sends from.
        """
        with self._ingest:
            sprint = self._reachable(sprint_id)
            project = None if sprint is None else self._states.get(sprint.project_id)
            covers = () if sprint is None or project is None else self._retry_covers(sprint_id)
            if covers:
                name = manager.session_name(sprint.project_id, sprint_id)
                profile, known, cwd = sprint.manager.profile, sprint.manager_session, project.root
        route = reason = listing_failed = written = None
        if covers:
            reached = self._reach(sprint_id, name, profile, known, cwd, nudge.RETRY, nudge.RETRY_WAKE, only_idle=True)
            if reached is None or reached[0] is None and reached[1] is None:
                covers = ()
            else:
                route, reason, listing_failed, written = reached
        with self._ingest:
            self._nudging.discard(sprint_id)
            self._settled[sprint_id] = int(self._clock() * 1000)
            self._record_retry(sprint_id, covers, route, reason, written)
            if listing_failed is not None:
                print(f"console: listing_failed {sprint_id} {listing_failed}", file=sys.stderr)
            again, follow = self._wake_follow(sprint_id, set(covers))
        self._dispatch_follow(sprint_id, again, follow)

    def continue_sprint(self, project_id: str, sprint_id: str, *,
                        by: "guest.GuestActor | None" = None) -> None:
        """Clear a sprint's no-progress item and send its manager one idle nudge at once (#929); a guest's row carries their `by`."""
        with self._ingest:
            self._guest_refusal(by, project_id)
            self._steered(by, project_id, sprint_id)
            sprint = self._sprints.get(sprint_id)
            if sprint is None or sprint.project_id != project_id:
                raise sprints.Refused(sprints.NOT_OPEN)
            gone = (self._launcher is not None and sprint_id not in self._launching
                    and sprint_id not in self._nudging and revive.askable(sprint, self._waiting(sprint))
                    and self._manager_state(sprint)[0::2] == (sprints.GONE, True))
            if sprint.no_progress_at is None and not gone:
                raise sprints.Refused(sprints.NOT_STUCK)
            step = None
            if gone:
                self._ask_waking(sprint)
                self._ask_room(sprint)
            self._apply(self.log.append([(SPRINT_CONTINUED, project_id, {
                "sprint_id": sprint_id, "goal": sprint.goal, **_by(by)})]))
            if gone:
                step = self._ask_revive(sprint, by)
                reserved = False
            else:
                reserved = (self._nudger is not None and sprint_id not in self._nudging
                            and sprint_id not in self._launching and sprint_id not in self._stopping)
            if reserved:
                self._nudging.add(sprint_id)
            if not gone and self._reachable(sprint_id) is None:
                self._say_held(NUDGE_HELD, sprint_id)
        if step is not None:
            self._dispatch_revive(step, sprint_id)
        elif reserved:
            self._dispatch_idle(sprint_id, forced=True)

    def _dispatch_idle(self, sprint_id: str, forced: bool = False) -> None:
        """Hand a reserved sprint's idle nudge to the dispatcher; one that cannot start is a failed nudge."""
        try:
            self._dispatch(lambda: self._idle_nudge(sprint_id, forced))
        except Exception as error:
            self._finish_idle(sprint_id, None,
                              f"the nudge could not start: {type(error).__name__}: {error}")

    def _helper_gone(self, sprint: sprints.SprintState) -> bool:
        """Under the ingest lock: whether the helper the sprint's typed wait names reads gone (#2490)."""
        report = sprint.report
        return report is not None and helper_wait.liveness(
            report.wait_helper, self._sessions.values(), (*self._engine_states, *self._engine_earlier),
            self._gone_sessions) is False

    def _idle_due(self, sprint_id: str, forced: bool,
                  selected: str | None = None) -> tuple[sprints.SprintState, str] | None:
        """Under the ingest lock: the open sprint and its project's root while an idle nudge is still the step.

        `selected` is the session the fresh listing chose to nudge: a folded manager session that is a
        different one is not the one being sent to, so nothing is due (the next poll decides again).
        """
        sprint = self._sprints.get(sprint_id)
        project = None if sprint is None else self._states.get(sprint.project_id)
        if sprint is None or project is None:
            return None
        session = self._manager_session(sprint)
        if selected is not None and session is not None and session.session_id != selected:
            return None
        now = int(self._clock() * 1000)
        answered, moved = sprint_progress(sprint, self._worked, self._deliveries, self._engine_states,
                                          self._engine_events, now)
        step = idle.next_step(
            sprint, self._waiting(sprint), session, self._active_ms(sprint, session),
            self._quota_wait(sprint) is not None, now, forced, self._run_moved(session),
            run_wait=self._run_wait(sprint, session, now), answered_ms=answered, moved_ms=moved,
            helper_gone=self._helper_gone(sprint))
        return (sprint, project.root) if step == idle.NUDGE else None

    def _working_now(self, observed: sessions.Observation) -> bool:
        """Under the ingest lock: whether a fresh registry reading shows the session working.

        A reading older than, or as old as, the session's newest hook does not count: hooks win.
        """
        if sessions.registry_state(observed) != sessions.WORKING:
            return False
        known = self._sessions.get(observed.session_id)
        return (known is None or known.hook_ms is None
                or (observed.updated_ms is not None and observed.updated_ms > known.hook_ms))

    def _idle_nudge(self, sprint_id: str, forced: bool) -> None:
        """Tell the idle manager to go on, then record the attempt; the reservation ends here."""
        with self._ingest:
            due = self._idle_due(sprint_id, forced)
            if due is None:
                again = self._end_idle(sprint_id)
            else:
                sprint, cwd = due
                name = manager.session_name(sprint.project_id, sprint_id)
                profile, session_id = sprint.manager.profile, sprint.manager_session or ""
        if due is None:
            if again:
                self._dispatch_nudge(sprint_id)
            return
        reason = None
        try:
            listed = sorted((o for o in self._listing().values() if o.name == name),
                            key=lambda o: o.session_id)
            if not listed:
                with self._ingest:
                    again = self._end_idle(sprint_id)
                if again:
                    self._dispatch_nudge(sprint_id)
                return
            session_id = listed[0].session_id
            with self._ingest:
                if (self._idle_due(sprint_id, forced, session_id) is None
                        or self._working_now(listed[0])):
                    again = self._end_idle(sprint_id)
                else:
                    again = None
                    bypass = self._relays_in_bypass(sprint_id)
            if again is not None:
                if again:
                    self._dispatch_nudge(sprint_id)
                return
            self._send_nudge(nudge.Nudge(sprint_id, nudge.CONTINUE, name, session_id, profile, cwd,
                                         sender_bypass=bypass))
        except Exception as error:
            reason = (str(error) if isinstance(error, nudge.NudgeFailed)
                      else f"{type(error).__name__}: {error}")
        self._finish_idle(sprint_id, session_id, reason)

    def _finish_idle(self, sprint_id: str, session_id: str | None, reason: str | None) -> None:
        """Record an idle nudge's attempt and end its reservation, whatever the record does (#1380).

        `session_id` None is the sprint's own manager session (a nudge that never started). The
        reservation ends, and a relay marked meanwhile is dispatched, even when the record raises
        (a locked database): a stale reservation would hold every later send until a restart.
        """
        try:
            with self._ingest:
                self._settled[sprint_id] = int(self._clock() * 1000)
                if session_id is None:
                    sprint = self._sprints.get(sprint_id)
                    session_id = "" if sprint is None else sprint.manager_session or ""
                self._record_idle(sprint_id, session_id, reason)
        finally:
            with self._ingest:
                again = self._end_idle(sprint_id)
            if again:
                self._dispatch_nudge(sprint_id)

    def _end_idle(self, sprint_id: str) -> bool:
        """Under the ingest lock: end an idle nudge's reservation; whether a relay asked for meanwhile is reserved.

        A relay asked for while the idle job held the reservation is marked in `_nudge_again`
        (`_reserve_nudge`); the mark is honoured here as `_nudge` honours it, so a message or an
        answer is never left to `renudge`. A true result is the caller's to dispatch with
        `_dispatch_nudge` after leaving the lock.
        """
        self._nudging.discard(sprint_id)
        wanted = sprint_id in self._nudge_again
        self._nudge_again.discard(sprint_id)
        if wanted and not self._stop.is_set() and self._nudgeable(sprint_id) is not None:
            self._nudging.add(sprint_id)
            return True
        return False

    def _record_idle(self, sprint_id: str, session_id: str, reason: str | None) -> None:
        """Under the ingest lock: append one `manager.nudged` row for the open sprint and fold it."""
        sprint = self._sprints.get(sprint_id)
        if sprint is None or self._stop.is_set():
            return
        payload = {"sprint_id": sprint_id, "goal": sprint.goal, "session_id": session_id,
                   "ok": reason is None}
        if reason is not None:
            payload["reason"] = reason
        elif self._resume(sprint_id):
            payload["resumed"] = True
        self._apply(self.log.append([(MANAGER_NUDGED, sprint.project_id, payload)]))
        if reason is not None:
            print(f"console: idle_nudge_failed {sprint_id} {reason}", file=sys.stderr)

    def read_inbox(self, sprint_id: str, secret: str, confirms: bool = False) -> list[dict]:
        """The unread messages in id order; the same locked section logs one `sprint.fetched` row.

        With `confirms` true it marks nothing read. With it false or absent (a reader built before #2462) it
        also appends one `sprint.read` covering the messages an earlier fetch had already returned: the old
        reader's second read is its confirmation."""
        if not sprints.unread(self._manager_sprint(sprint_id, secret, self._reads.sprints)):
            return []  # nothing unread in the last fold: answered without `_ingest` (ADR-console-121)
        with request_timing.timed(self._ingest):
            sprint = self._manager_sprint(sprint_id, secret)
            unread = sprints.unread(sprint)
            if not unread:
                return []
            rows = [(SPRINT_FETCHED, sprint.project_id, {
                "sprint_id": sprint_id, "through": unread[-1].message_id,
                "covers": [message.message_id for message in unread], "confirms": confirms})]
            again = [message.message_id for message in unread if message.fetches >= 1]
            if not confirms and again:
                rows.append((SPRINT_READ, sprint.project_id, {
                    "sprint_id": sprint_id, "through": again[-1], "covers": again}))
            self._apply(self.log.append(rows))
            return [sprints.inbox_entry(message) for message in unread]

    def confirm_read(self, sprint_id: str, secret: str, through: int, ids: list[int] | None = None) -> list[int]:
        """Mark read the fetched, unread messages the confirmation names; the ids marked, none when confirmed.

        `ids` is what the reader got whole; without it every fetched, unread message up to `through` is named."""
        with request_timing.timed(self._ingest):
            sprint = self._manager_sprint(sprint_id, secret)
            sent = {message.message_id for message in sprint.messages if message.fetches >= 1}
            if not {through, *(ids or ())} <= sent:
                raise sprints.Refused(sprints.NOT_SENT)
            covers = [message.message_id for message in sprints.unread(sprint)
                      if message.fetched_at is not None
                      and (message.message_id in ids if ids is not None else message.message_id <= through)]
            if not covers:
                return []
            self._apply(self.log.append([(SPRINT_READ, sprint.project_id, {
                "sprint_id": sprint_id, "through": through, "covers": covers})]))
            return covers

    def recap(self, sprint_id: str, secret: str) -> dict:
        """What a manager needs to pick the sprint up; a read that appends and marks nothing."""
        sprint = self._manager_sprint(sprint_id, secret, self._reads.sprints)  # one snapshot, no `_ingest` (ADR-console-121)
        brief, report = sprint.brief, sprint.report
        return {
            "sprint_id": sprint_id,
            "goal": sprint.goal,
            "brief": None if brief is None else {
                "version": brief.version, "decision": brief.decision,
                "reply": brief.reply, "parts": brief.parts},
            "report": None if report is None else {
                "at": report.at, "status": report.status, "phase": report.phase,
                "milestone": report.milestone, "tracker_url": report.tracker_url,
                "issues": [{"issue": issue, "stage": stage} for issue, stage in report.issues],
                "inbox": list(report.inbox), "next": report.next_step,
                **{key: value for key, value in (("wait_until", report.wait_until), (
                    "wait_reason", report.wait_reason), ("paused", report.paused)) if value},
                **({} if report.wait_helper is None else {
                    "wait_helper": {"kind": report.wait_helper[0], "id": report.wait_helper[1]}})},
            "live_faults": [sprints.fault_entry(fault) for fault in sprints.open_faults(sprint)],
            "unread": len(sprints.unread(sprint))}

    def answer_message(self, sprint_id: str, secret: str, message_id: int, reply: str) -> str:
        """Append one `sprint.answered` event under a message of the sprint; its at."""
        return self.reply_sent(sprint_id, secret, message_id, reply)[0]

    def reply_sent(self, sprint_id: str, secret: str, message_id: int, reply: str) -> tuple[str, bool]:
        """`answer_message`'s at and whether the reply was a repeat: the same as any stored reply to the message, answered with that reply's at and not stored again (ADR-console-122)."""
        with request_timing.timed(self._ingest):
            sprint = self._manager_sprint(sprint_id, secret)
            found = next((message for message in sprint.messages if message.message_id == message_id), None)
            if found is None:
                raise sprints.Refused(sprints.UNKNOWN_MESSAGE)
            sprints.checked_reply(reply)
            repeated = sprints.repeated_reply(found, reply)
            if repeated is not None:
                return repeated, True
            appended = self.log.append([(SPRINT_ANSWERED, sprint.project_id, {
                "sprint_id": sprint_id, "message": message_id, "reply": reply})])
            self._apply(appended)
            return appended[-1].at, False

    def _own_picture(self, sprint: sprints.SprintState, picture_id: str, unknown: str,
                     foreign: str) -> None:
        """Refuse a picture the sprint did not store or that is no longer a regular file."""
        if picture_id not in sprint.pictures:
            if any(picture_id in other.pictures for other in self._sprints.values()):
                raise sprints.Refused(foreign)
            raise sprints.Refused(unknown)
        if not pictures.present(self.pictures_dir, picture_id):
            raise sprints.Refused(unknown)

    def _checked_ask(self, sprint_id: str, secret: str, round_: dict,
                     files_withheld: bool = False, uploading: frozenset[str] = frozenset()
                     ) -> tuple[sprints.SprintState, dict, int | None]:
        """Every refusal of a round, in order, with nothing written (the caller holds the lock), and the id of the open round it repeats, else None.

        `uploading` names the pictures a dry run is about to upload: they are not yet the sprint's own,
        so only they skip the ownership check. A round identical to the sprint's open round (ADR-console-122)
        is judged after the picture ownership check and returns at once: its questions repeat open ones, which
        the refusals below would refuse."""
        sprint = self._manager_sprint(sprint_id, secret)
        if sprint.state != sprints.STARTING:
            raise sprints.Refused(sprints.NOT_STARTED)
        if not sprints.takes_questions(sprint):
            raise sprints.Refused(sprints.ENDED)
        checked = sprints.checked_round(round_, files_withheld=files_withheld, after_only=True)  # `look_card` reads them below
        for n, question in enumerate(checked["questions"], 1):
            for m, member in enumerate(question.get("pictures", ()), 1):
                if member["picture"] in uploading:
                    continue
                self._own_picture(sprint, member["picture"],
                                  sprints.PICTURE_UNKNOWN.format(n=n, m=m),
                                  sprints.PICTURE_FOREIGN.format(n=n, m=m))
            if not files_withheld and (why := look_card.shoot_refusal(n, question, look_card.run_dirs_in(
                    None if self._engine is None else self._engine.root, sprint.project_id))) is not None:
                raise sprints.Refused(why)  # #2707: an after-only look card stands only as the engine's shoot made it
            if not files_withheld:
                checked["questions"][n - 1] = look_card.with_shoot_line(question)  # #2707: and with the shoot's own line
        again = sprints.repeated_round(sprint, checked, None if files_withheld else self._same_picture)
        if again is not None:
            return sprint, checked, again
        others = [other for key, other in self._sprints.items() if key != sprint_id]
        replaced = {}
        for n, question in enumerate(checked["questions"], 1):
            mark = question.get("replaces")
            if mark is None:
                continue
            try:
                replaced[n] = sprints.withdrawable(sprint, mark["round"], mark["index"], others)
            except sprints.Refused as error:
                raise sprints.Refused(sprints.REPLACES_REFUSED.format(
                    n=n, round=mark["round"], index=mark["index"], reason=str(error))) from None
        for n, question in enumerate(checked["questions"], 1):
            own = question.get("replaces", {})
            for open_ in sprints.open_questions(sprint):
                if (open_.question == question["question"]
                        and (open_.round_id, open_.index) != (own.get("round"), own.get("index"))
                        and not (n in replaced and replaced[n].question == question["question"] and (
                            files_withheld or not sprints.unchanged(question, open_, checked["blocker"])))):
                    raise sprints.Refused(sprints.REPEATS_OPEN.format(
                        n=n, round=open_.round_id, index=open_.index))
        for n, old in replaced.items():
            # A dry run that left its file members out is not the whole question: a picture may be coming.
            if not files_withheld and sprints.unchanged(checked["questions"][n - 1], old, checked["blocker"]):
                raise sprints.Refused(sprints.REPLACES_UNCHANGED.format(
                    n=n, round=old.round_id, index=old.index))
        return sprint, checked, None

    def _same_picture(self, new: str, old: str) -> bool:
        """Whether two picture ids name one picture: the same id, or stored files with the same content."""
        if new == old:
            return True
        found, was = (pictures.read(self.pictures_dir, new), pictures.read(self.pictures_dir, old))
        return found is not None and found == was

    def check_round(self, sprint_id: str, secret: str, round_: dict,
                    uploading: frozenset[str] | None = None) -> tuple[int, list[dict]]:
        """The question count and the `no_steps` list of a round `ask_questions` would take now; nothing is written.

        `uploading` None means the round's file members were left out; a set, even an empty one, means it is whole."""
        with request_timing.timed(self._ingest):
            checked = self._checked_ask(sprint_id, secret, round_, uploading is None, uploading or frozenset())[1]["questions"]
            return len(checked), card_parts.no_steps(checked)

    def ask_questions(self, sprint_id: str, secret: str, round_: dict) -> tuple[int, int, list[dict]]:
        """Append one `questions.asked` event for an approved sprint; the round's id and size and its `no_steps`."""
        return self.round_asked(sprint_id, secret, round_)[:3]

    def round_asked(self, sprint_id: str, secret: str, round_: dict) -> tuple[int, int, list[dict], bool]:
        """`ask_questions`'s answer and whether the round was a repeat: identical to the sprint's open round, answered with that round's id and not stored again (ADR-console-122)."""
        with request_timing.timed(self._ingest):
            sprint, checked, again = self._checked_ask(sprint_id, secret, round_)
            if again is not None:
                return again, len(checked["questions"]), card_parts.no_steps(checked["questions"]), True
            payload = {"sprint_id": sprint_id, "goal": sprint.goal, "blocker": checked["blocker"],
                       "questions": checked["questions"]}
            if listed := sprints.round_pictures(checked):
                payload["pictures"] = listed
            if any("look" in question for question in checked["questions"]):
                state = self._states.get(sprint.project_id)
                bound = self._slug_of(state.root) if state is not None else None
                if bound is not None:
                    payload["look_repo"] = bound
            appended = self.log.append([(QUESTIONS_ASKED, sprint.project_id, payload)])
            self._apply(appended)
            self._log_unmatched_unchanged(sprint_id, appended[-1].seq)
            return appended[-1].seq, len(checked["questions"]), card_parts.no_steps(checked["questions"]), False

    def _log_unmatched_unchanged(self, sprint_id: str, round_id: int) -> None:
        """One stderr line `console: look_unchanged_shown <sprint> <round> <index>: <ids>` for each card of the round that marks
        pictures `unchanged` the console does not match to an approved card (issue 2674): the distinct ids, in card order."""
        approved = card_entries.approved_pictures(self._sprints.values())
        sprint = self._sprints[sprint_id]
        for question in sprint.questions:
            if question.round_id != round_id:
                continue
            matched = card_entries.matched_unchanged(sprint.project_id, question, approved)
            ids = list(dict.fromkeys(picture.picture for picture in question.pictures
                                     if picture.unchanged and picture.picture not in matched))
            if ids:
                print(f"console: look_unchanged_shown {sprint_id} {round_id} {question.index}: {' '.join(ids)}",
                      file=sys.stderr)

    def withdraw_question(self, sprint_id: str, secret: str, round_id: int, index: int) -> int:
        """Append one `question.withdrawn` event for an open question of the sprint; its seq."""
        with request_timing.timed(self._ingest):
            sprint = self._manager_sprint(sprint_id, secret)
            if not sprints.takes_questions(sprint):
                raise sprints.Refused(sprints.ENDED)
            others = [other for key, other in self._sprints.items() if key != sprint_id]
            asked = sprints.withdrawable(sprint, round_id, index, others)
            appended = self.log.append([(QUESTION_WITHDRAWN, sprint.project_id, {
                "sprint_id": sprint_id, "goal": sprint.goal, "round": round_id, "index": index,
                "question": asked.question})])
            self._apply(appended)
            return appended[-1].seq

    def post_notice(self, sprint_id: str, secret: str, notice: dict) -> int:
        """Append one `notice.posted` event for the sprint's project; its seq, the notice's id."""
        return self.notice_posted(sprint_id, secret, notice)[0]

    def notice_posted(self, sprint_id: str, secret: str, notice: dict) -> tuple[int, bool]:
        """`post_notice`'s id and whether the notice was a repeat: identical to an open notice of the sprint, answered with that id and not stored again (ADR-console-122)."""
        with request_timing.timed(self._ingest):
            sprint = self._manager_sprint(sprint_id, secret)
            others = [other for key, other in self._sprints.items() if key != sprint_id]
            project = self._states.get(sprint.project_id)
            root = project.root if project is not None else None

            def is_folder(path: str) -> bool:
                return root is not None and any(
                    os.path.isdir(match) for match in glob.glob(
                        os.path.join(glob.escape(root), path)))

            checked = sprints.postable_notice(sprint, notice, others, is_folder)
            repeated = sprints.repeated_notice(sprint, checked)
            if repeated is not None:
                return repeated, True
            appended = self.log.append([(NOTICE_POSTED, sprint.project_id, {
                "sprint_id": sprint_id, "goal": sprint.goal, "notice": checked})])
            self._apply(appended)
            return appended[-1].seq, False

    def declare_live_fault(self, sprint_id: str, secret: str, fault: dict) -> int:
        """Append one `fault.declared` event for the sprint's project; its seq, the fault's id."""
        with request_timing.timed(self._ingest):
            sprint = self._manager_sprint(sprint_id, secret)
            checked = sprints.declarable_fault(sprint, fault)
            appended = self.log.append([(FAULT_DECLARED, sprint.project_id, {
                "sprint_id": sprint_id, "goal": sprint.goal, "fault": checked})])
            self._apply(appended)
            return appended[-1].seq

    def report_problem(self, sprint_id: str, secret: str, problem: dict) -> tuple[int, int]:
        """Append one `problem.reported` event; the id of the key's open entry and its count (ADR-console-139)."""
        with request_timing.timed(self._ingest):
            sprint = self._manager_sprint(sprint_id, secret)
            checked = problems.checked(problem)
            appended = self.log.append([(PROBLEM_REPORTED, sprint.project_id, {
                "sprint_id": sprint_id, "goal": sprint.goal, "problem": checked})])
            self._apply(appended)
            entry = problems.open_for(self._problems, checked["kind"], checked["what"])
            return entry.problem_id, entry.count

    def close_problem(self, sprint_id: str, secret: str, problem_id: int) -> int:
        """Append one `problem.closed` event for an open problem the sprint may see; its id (ADR-console-139)."""
        with request_timing.timed(self._ingest):
            sprint = self._manager_sprint(sprint_id, secret)
            problems.closable(self._problems, problem_id, sprint_id)
            appended = self.log.append([(PROBLEM_CLOSED, sprint.project_id, {
                "sprint_id": sprint_id, "goal": sprint.goal, "problem": problem_id})])
            self._apply(appended)
            return problem_id

    def withdraw_live_fault(self, project_id: str, sprint_id: str, fault_id: int) -> int:
        """Append one `fault.withdrawn` event for a standing live fault; the fault's id."""
        with self._ingest:
            sprint = self._sprints.get(sprint_id)
            if sprint is None or sprint.project_id != project_id:
                raise sprints.Refused(sprints.NOT_OPEN)
            sprints.withdrawable_fault(sprint, fault_id)
            appended = self.log.append([(FAULT_WITHDRAWN, sprint.project_id, {
                "sprint_id": sprint_id, "goal": sprint.goal, "fault": fault_id})])
            self._apply(appended)
            return fault_id

    def post_owner_notice(self, project_id: str, text: str) -> int:
        """Append one owner `notice.posted` event for the project; its seq, the notice's id."""
        with self._ingest:
            checked = sprints.postable_owner_notice(
                project_id, text, project_id in self._states, self._sprints.values(),
                self._owner_notices)
            appended = self.log.append([(NOTICE_POSTED, project_id, {
                "poster": sprints.NOTICE_OWNER, "notice": checked})])
            self._apply(appended)
            seq = appended[-1].seq
            reserved = []
            if self._nudger is not None:
                for sprint_id, sprint in self._sprints.items():
                    if (sprint.project_id == project_id and sprints.takes_notices(sprint)
                            and self._reachable(sprint_id) is not None):
                        self._notice_due[sprint_id] = seq
                        if sprint_id not in self._nudging:
                            self._nudging.add(sprint_id)
                            reserved.append(sprint_id)
        for sprint_id in reserved:
            self._dispatch_notice_nudge(sprint_id)
        return seq

    def host_alerts_answer(self, route: str, body: bytes) -> host_alerts_panel.Reply:
        """Answer one Host alerts write on the handler's thread, holding no console lock."""
        reply, _ = host_alerts_panel.respond(
            self._host_alerts, route, body, lock=self._host_alerts_lock,
            publish=self._publish_host_alerts)
        if reply.log is not None:
            print(reply.log, file=sys.stderr)
        return reply

    def _publish_host_alerts(self, entry: dict) -> None:
        """Publish the panel's entry; called under the settings lock so a later write is never overtaken."""
        with self._ingest:
            self._host_alerts_entry = entry
            self._publish()

    def set_sharing(self, shared: bool) -> None:
        """Append one `sharing.tailnet` row: the guest door's switch, on or off."""
        with self._ingest:
            self._apply(self.log.append([(SHARING_TAILNET, None, {"shared": shared})]))

    def set_colleague(self, login: str, projects: tuple[str, ...]) -> None:
        """Append one `sharing.colleague` row: the login's whole project list (it replaces)."""
        with self._ingest:
            if any(project not in self._states for project in projects):
                raise guest.Refused("that project is not registered")
            self._apply(self.log.append([(SHARING_COLLEAGUE, None, {
                "login": login, "projects": list(projects)})]))

    def remove_colleague(self, login: str) -> None:
        """Append one `sharing.removed` row for a listed colleague."""
        with self._ingest:
            if login not in self._access.colleagues:
                raise guest.Refused("that colleague is not listed")
            self._apply(self.log.append([(SHARING_REMOVED, None, {"login": login})]))

    def set_owner_login(self, login: str | None) -> None:
        """Append one `sharing.owner` row: the owner's own login at the guest door, or None to clear it."""
        with self._ingest:
            self._apply(self.log.append([(SHARING_OWNER, None, {"login": login})]))

    def withdraw_owner_notice(self, project_id: str, notice_id: int) -> int:
        """Append one owner `notice.withdrawn` event for an open owner notice; the notice's id."""
        with self._ingest:
            sprints.withdrawable_owner_notice(
                project_id, notice_id, self._owner_notices, self._sprints.values())
            appended = self.log.append([(NOTICE_WITHDRAWN, project_id, {
                "poster": sprints.NOTICE_OWNER, "notice": notice_id})])
            self._apply(appended)
            return notice_id

    def list_problems(self, sprint_id: str, secret: str) -> list[dict]:
        """The open problems the sprint sees, oldest first; appends and publishes nothing (ADR-console-139)."""
        reads = self._reads  # one snapshot, no `_ingest` (ADR-console-121)
        self._manager_sprint(sprint_id, secret, reads.sprints)
        return problems.listing(problems.visible_entries(reads.problems, sprint_id))

    def list_notices(self, sprint_id: str, secret: str) -> list[dict]:
        """The open notices of the sprint's project in id order; appends and publishes nothing."""
        reads = self._reads  # one snapshot, no `_ingest` (ADR-console-121)
        sprint = self._manager_sprint(sprint_id, secret, reads.sprints)
        return sprints.project_notices(
            reads.sprints.values(), sprint.project_id,
            owner=sprints.open_owner_notices(reads.owner_notices, sprint.project_id))

    @staticmethod
    def _permit_active(sprint: sprints.SprintState) -> bool:
        return (sprint.state == sprints.STARTING and sprints.takes_questions(sprint)
                and sprint.stop_at is None)

    def _permit_refusal(self, sprint: sprints.SprintState, session_id: str,
                        verb: str | None) -> permit.Verdict | None:
        """Under the ingest lock: the verdict that refuses the caller before a grant is judged, else None."""
        if not self._permit_active(sprint):
            return permit.Verdict(permit.DENY, permit.NOT_ACTIVE, verb, {})
        if not manager.is_manager_session(sprint, session_id):
            return permit.Verdict(permit.DENY, permit.NOT_MANAGER, verb, {})
        if sprint.project_id not in self._states:
            return permit.Verdict(permit.DENY, permit.NOT_GRANTED, verb, {})
        return None

    def _permit_sets(self, sprint: sprints.SprintState) -> tuple[frozenset[int], frozenset[int], Mapping]:
        """Under the ingest lock: the issues the sprint may merge, its siblings' issues, the project's reruns.

        The issues are the reported ones that a delivery of the manager's session carried or an engine run it started
        opened (`engine_runs.sprint_started`); the reruns also hold the delivery's own, from those runs
        (ADR-console-108)."""
        reported = {number for number, _ in sprint.report.issues} if sprint.report else set()

        def is_manager(session: str) -> bool:
            return manager.is_manager_session(sprint, session)
        started = engine_runs.sprint_started(self._engine_states, sprint.project_id, is_manager)
        reruns = permit.reruns_of(self._rerun_record, sprint.project_id)
        for state in self._engine_states:
            if state.project == sprint.project_id and state.starter is not None and is_manager(state.starter):
                for rerun in state.delivery_reruns:
                    reruns[rerun.head] = (permit.Rerun(rerun.run, rerun.members),
                                          *(reruns.get(rerun.head) or ()))
        others = {number for key, other in self._sprints.items()
                  if key != sprint.sprint_id and other.project_id == sprint.project_id
                  and sprints.takes_questions(other) and other.report is not None
                  for number, _ in other.report.issues}
        return (frozenset(reported & (sprint.delivered | started)), frozenset(others), reruns)

    def _permit_reads(self, root: str | None) -> tuple[str | None, str | None, str | None, bool]:
        """Off the lock: the project's slug, branch pattern, merge strategy and whether a merge deletes its branch."""
        return permit.reads(root, self._slug_of, self._branch_pattern_of, self._merge_binding_of)

    def _allow_rules(self, root: str | None) -> tuple[str, ...]:
        """Off the lock: the allow rules the project's slug and merge binding give a manager's settings (ADR-console-102)."""
        slug, _, strategy, delete_branch = self._permit_reads(root)
        return manager.allow_rules(slug, strategy, delete_branch)

    def _permit_record(self, sprint: sprints.SprintState, session_id: str, tool_use_id: str,
                       slug: str | None, verdict: permit.Verdict) -> permit.Verdict:
        """Under the ingest lock: append the `permit.judged` row of a decided verdict and return it."""
        self._apply(self.log.append([(PERMIT_JUDGED, sprint.project_id, {
            "sprint_id": sprint.sprint_id, "session_id": session_id, "tool_use_id": tool_use_id,
            "repo": slug, "verb": verdict.verb, "decision": verdict.decision, "reason": verdict.reason,
            "target": dict(verdict.target), **permit.rule_member(verdict, slug)})]), cause="permit")
        return verdict

    def permit(self, sprint_id: str, secret: str, session_id: str, tool_use_id: str,
               command: str) -> permit.Verdict:
        """The console's verdict on one command of the sprint's manager session (#1377, ADR-console-094)."""
        verb = permit.verb_of(command)
        with request_timing.timed(self._ingest):
            sprint = self._manager_sprint(sprint_id, secret)
            if verb is None:
                return permit.Verdict(None, "", None, {})
            refusal = self._permit_refusal(sprint, session_id, verb)
            state = self._states.get(sprint.project_id)
            root = None if state is None else state.root
            sets = None if refusal is not None else self._permit_sets(sprint)
        slug, pattern, strategy, delete_branch = self._permit_reads(root)
        if refusal is not None:
            with request_timing.timed(self._ingest):
                return self._permit_record(sprint, session_id, tool_use_id, slug, refusal)
        memo = permit.memoized(self._permit_forge)
        first = permit.judge(command, permit.Grant(
            slug, root, strategy, delete_branch, pattern, *sets), memo)
        with request_timing.timed(self._ingest):
            verdict = first
            try:
                fresh = self._manager_sprint(sprint_id, secret)
                state = self._states.get(fresh.project_id)
                if (self._permit_refusal(fresh, session_id, verb) is not None
                        or state is None or state.root != root
                        or permit.judge(command, permit.Grant(
                            slug, root, strategy, delete_branch, pattern, *self._permit_sets(fresh)),
                            memo.frozen()) != first):
                    verdict = permit.Verdict(permit.DENY, permit.MOVED, verb, {})
            except sprints.Refused:
                verdict = permit.Verdict(permit.DENY, permit.MOVED, verb, {})
            recorded = self._permit_record(sprint, session_id, tool_use_id, slug, verdict)
            if (key := permit.landing_key(verdict)) is not None:
                self._permit_allows[(sprint_id, session_id, tool_use_id, slug, *key)] = self._clock()
            return recorded

    def permit_landed(self, sprint_id: str, secret: str, session_id: str, tool_use_id: str,
                      command: str) -> bool:
        """Record a merge or rerun the console allowed and the manager's session ran; False records nothing."""
        with request_timing.timed(self._ingest):
            sprint = self._manager_sprint(sprint_id, secret)
            state = self._states.get(sprint.project_id)
            root = None if state is None else state.root
        if root is None or permit.verb_of(command) not in (permit.MERGE, permit.RERUN):
            return False
        slug, _, strategy, delete_branch = self._permit_reads(root)
        landing = permit.landing_of(command, permit.Grant(
            slug, root, strategy, delete_branch, None, frozenset(), frozenset()))
        if landing is None:
            return False
        key = (sprint_id, session_id, tool_use_id, slug, *landing[1])
        with request_timing.timed(self._ingest):
            self._manager_sprint(sprint_id, secret)
            judged = self._permit_allows.get(key)
            if judged is None or self._clock() - judged > PERMIT_LANDED_SECONDS:
                return False
            self._apply(self.log.append([(PERMIT_LANDED, sprint.project_id, {
                "sprint_id": sprint_id, "session_id": session_id, "tool_use_id": tool_use_id,
                "repo": slug, "verb": landing[0], "target": dict(landing[2])})]))
            return self._permit_allows.pop(key) is not None

    def withdraw_notice(self, sprint_id: str, secret: str, notice_id: int) -> int:
        """Append one `notice.withdrawn` event for an open notice of the sprint; the notice's id.

        A notice that has ended or been withdrawn is refused from one `_reads` snapshot without `_ingest`: `withdrawn_at` and
        `ended_at` are never cleared, so the refusal is final (ADR-console-126). Any other outcome takes the locked path.
        """
        try:
            sprints.withdrawable_notice(self._manager_sprint(sprint_id, secret, self._reads.sprints), notice_id, ())
        except sprints.SecretRefused:
            pass
        except sprints.Refused as error:
            if str(error) == sprints.NOTICE_ENDED:
                raise
        with request_timing.timed(self._ingest):
            sprint = self._manager_sprint(sprint_id, secret)
            others = [other for key, other in self._sprints.items() if key != sprint_id]
            sprints.withdrawable_notice(
                sprint, notice_id, others,
                owner_ids={n.notice_id for ns in self._owner_notices.values() for n in ns})
            appended = self.log.append([(NOTICE_WITHDRAWN, sprint.project_id, {
                "sprint_id": sprint_id, "goal": sprint.goal, "notice": notice_id})])
            self._apply(appended)
            return notice_id

    def _open_question(self, project_id: str, sprint_id: str, round_id: int,
                       index: int) -> tuple[sprints.SprintState, sprints.Question]:
        """Under the ingest lock: the sprint and the unanswered question, or the usual refusal."""
        sprint = self._sprints.get(sprint_id)
        if sprint is None or sprint.project_id != project_id:
            raise sprints.Refused(sprints.NOT_OPEN)
        asked = next((question for question in sprint.questions
                      if (question.round_id, question.index) == (round_id, index)), None)
        if asked is not None and asked.withdrawn_at is not None:
            raise sprints.Refused(sprints.TAKEN_BACK)
        if not sprints.takes_questions(sprint):
            raise sprints.Refused(sprints.ENDED)
        if asked is None:
            raise sprints.Refused(sprints.UNKNOWN_QUESTION)
        if asked.answer is not None:
            raise sprints.Refused(sprints.ANSWERED_ALREADY)
        return sprint, asked

    def _answered_row(self, project_id: str, sprint: sprints.SprintState, asked: sprints.Question,
                      chosen: str | None, text: str, **extra) -> tuple:
        return (QUESTION_ANSWERED, project_id, {
            "sprint_id": sprint.sprint_id, "goal": sprint.goal, "round": asked.round_id,
            "index": asked.index, "question": asked.question, "answer": text, "chosen": chosen,
            "recommended": asked.recommended, "differs": chosen != asked.recommended, **extra})

    def answer_question(self, project_id: str, sprint_id: str, round_id: int, index: int,
                        choice: int | None, text: str | None, *,
                        by: "guest.GuestActor | None" = None) -> int:
        """Append one `question.answered` event, a message to the manager; its id."""
        slot = (sprint_id, round_id, index)
        with self._ingest:
            self._guest_refusal(by, project_id)
            self._steered(by, project_id, sprint_id)
            sprint, asked = self._open_question(project_id, sprint_id, round_id, index)
            if text is not None and asked.need is not None and asked.need.get("credential") is True:
                raise sprints.Refused(sprints.CREDENTIAL_ANSWER)
            words = None
            if choice is not None:
                if not 0 <= choice < len(asked.options):
                    raise sprints.Refused(sprints.NOT_AN_OPTION)
                chosen = said = asked.options[choice]
                if text is not None:
                    words = sprints.checked_message(text)
                elif asked.look is not None and asked.look.fix is not None and chosen == asked.look.fix:
                    raise sprints.Refused(answer.LOOK_FIX_WORDS)
                elif chosen in asked.needs_words and not (asked.look is not None and chosen == asked.look.changes):
                    raise sprints.Refused(sprints.WORDS_NEEDED)
            else:
                chosen, said = None, sprints.checked_message(text)
            look, extra = asked.look, ({} if words is None else {"words": words})
            if look is not None and chosen == look.approve and words is not None:
                raise sprints.Refused(answer.LOOK_WORDS_REFUSED)
            if (look is not None and words is not None and "\0" in words and chosen is not None
                    and chosen in (look.fix, look.changes)):
                raise sprints.Refused(answer.LOOK_WORDS_UNPOSTABLE)
            plain = look is None or not (chosen == look.approve
                                         or (chosen is not None and chosen == look.fix and words is not None)
                                         or (chosen is not None and chosen == look.changes))
            if plain:
                appended = self.log.append([self._answered_row(
                    project_id, sprint, asked, chosen, said, **extra, **_by(by))])
                self._apply(appended)
                reserved = self._reserve_nudge(sprint_id)
            else:
                slug = look.repo
                if slug is None:
                    raise sprints.Refused(answer.LOOK_NO_REPOSITORY)
                if slot in self._look_sending:
                    raise sprints.Refused(answer.LOOK_SENDING)
                self._look_sending.add(slot)
        if plain:
            if reserved:
                self._dispatch_nudge(sprint_id)
            return appended[-1].seq
        try:
            return self._approve_look(project_id, sprint_id, round_id, index, slug, look, chosen, said,
                                      extra, by)
        finally:
            with self._ingest:
                self._look_sending.discard(slot)

    def _approve_look(self, project_id: str, sprint_id: str, round_id: int, index: int, slug: str,
                      look: sprints.QuestionLook, chosen: str, said: str, extra: dict,
                      by: "guest.GuestActor | None" = None) -> int:
        """Read the pull request head, record the answer when it is the head shown, then post it.

        `chosen` is the card's approve option, its fix option with the owner's words in `extra`, or its changes
        option with or without them (#2754)."""
        key = f"{sprint_id} {round_id} {index}"
        try:
            state, head = answer.with_retries(
                lambda: self._look_reader(slug, look.pr), clock=self._monotonic,
                sleep=self._write_sleep)
        except ForgeError as error:
            print(f"console: look_head_failed {key} {error.code}: {' '.join(error.detail.split())}",
                  file=sys.stderr)
            raise
        with self._ingest:
            self._guest_refusal(by, project_id)
            self._steered(by, project_id, sprint_id)
            sprint, asked = self._open_question(project_id, sprint_id, round_id, index)
            moved = state != "open" or head != look.head
            if moved:
                appended = self.log.append([(LOOK_RECORDED, project_id, {
                    "sprint_id": sprint_id, "round": round_id, "index": index,
                    "outcome": sprints.LOOK_MOVED, "found": head, "state": state, **_by(by)})])
                self._apply(appended)
                reserved = self._reserve_nudge(sprint_id)
            else:
                appended = self.log.append([self._answered_row(
                    project_id, sprint, asked, chosen, said,
                    look={"issue": look.issue, "pr": look.pr, "head": look.head, "repo": slug},
                    **extra, **_by(by))])
                self._apply(appended)
                # The question as answered: the post reads the chosen option and the words from it.
                asked = next(question for question in self._sprints[sprint_id].questions
                             if (question.round_id, question.index) == (round_id, index))
        if moved:
            # The manager is told the card is stale (an idle one would never ask), outside the lock.
            if reserved:
                self._dispatch_nudge(sprint_id)
            raise sprints.Refused(
                answer.LOOK_CLOSED.format(state=state) if state != "open"
                else answer.LOOK_MOVED.format(found=head[:7], head=look.head[:7]))
        seq = appended[-1].seq
        try:
            self._post_look(project_id, sprint_id, round_id, index, slug, look, seq, asked, by)
        except answer.LookMoved as error:
            raise sprints.Refused(str(error)) from None
        except (ForgeError, answer.Refused):
            pass
        return seq

    def _post_look(self, project_id: str, sprint_id: str, round_id: int, index: int, slug: str,
                   look: sprints.QuestionLook, seq: int, asked: sprints.Question,
                   by: "guest.GuestActor | None" = None) -> None:
        """Post the approval of the answer `seq` and record the outcome; a failure is raised after it is recorded.

        The marker names the digest of the ids of every picture on `asked`, the card the owner answered.

        A pull request found closed or at another head is recorded as `moved` with the answer's id, which
        takes the answer back and opens the question again; `answer.LookMoved` is raised after it."""
        key = f"{sprint_id} {round_id} {index}"
        ids = tuple((picture.pair, picture.picture) for picture in asked.pictures)
        named = ("fix" if look.fix is not None and asked.chosen == look.fix
                 else "changes" if look.changes is not None and asked.chosen == look.changes else None)

        def on_retry(attempt: int, error: ForgeError) -> None:
            print(f"console: look_post_retry {key} {attempt} {error.code}: "
                  f"{' '.join(error.detail.split())}", file=sys.stderr)

        def record() -> int:
            # Every attempt, an automatic retry after a backoff included, finds the sprint still taking
            # questions: a sprint the manager closed meanwhile posts nothing.
            with self._ingest:
                current = self._sprints.get(sprint_id)
                if current is None or not sprints.takes_questions(current):
                    raise answer.Refused(sprints.ENDED)
            if named is not None:
                return self._look_recorder(slug, look.issue, look.pr, look.head, str(seq), ids, named,
                                           asked.words)
            return self._look_recorder(slug, look.issue, look.pr, look.head, str(seq), ids)

        try:
            comment = answer.with_retries(
                record, clock=self._monotonic, sleep=self._write_sleep, on_retry=on_retry)
            # The tracker offers no way to make the read and the post one step, so the pull request is
            # read once more before the answer is declared recorded (ADR-console-074).
            state, found = answer.with_retries(
                lambda: self._look_reader(slug, look.pr), clock=self._monotonic,
                sleep=self._write_sleep, on_retry=on_retry)
            if state != "open" or found != look.head:
                # The marker is already on the issue: end it, so a later head that keeps the approved
                # changes cannot pass the merge guard on it. A failed end is a failed post with Retry,
                # whose next attempt finds the marker, reads the head again and ends it.
                answer.with_retries(
                    lambda: self._look_ender(slug, look.issue, comment), clock=self._monotonic,
                    sleep=self._write_sleep, on_retry=on_retry)
                raise answer.LookMoved(state, found, look.head)
        except answer.LookMoved as error:
            print(f"console: look_post_moved {key}: {error}", file=sys.stderr)
            reserved = False
            with self._ingest:
                if not self._stop.is_set():
                    self._apply(self.log.append([(LOOK_RECORDED, project_id, {
                        "sprint_id": sprint_id, "round": round_id, "index": index,
                        "outcome": sprints.LOOK_MOVED, "message": seq, "found": error.found,
                        "state": error.state, **_by(by)})]))
                    reserved = self._reserve_nudge(sprint_id)
            if reserved:
                self._dispatch_nudge(sprint_id)
            raise
        except (ForgeError, answer.Refused) as error:
            if isinstance(error, ForgeError):
                print(f"console: look_post_failed {key} {error.code}: "
                      f"{' '.join(error.detail.split())}", file=sys.stderr)
                reason = answer.tracker_words(error)
            else:
                print(f"console: look_post_failed {key} refused: {error}", file=sys.stderr)
                reason = str(error)
            with self._ingest:
                if not self._stop.is_set():
                    self._apply(self.log.append([(LOOK_RECORDED, project_id, {
                        "sprint_id": sprint_id, "round": round_id, "index": index,
                        "outcome": sprints.LOOK_FAILED, "message": seq, "reason": reason,
                        **_by(by)})]))
            raise
        with self._ingest:
            if self._stop.is_set():
                return
            self._apply(self.log.append([(LOOK_RECORDED, project_id, {
                "sprint_id": sprint_id, "round": round_id, "index": index,
                "outcome": sprints.LOOK_POSTED, "message": seq, "comment_id": comment,
                **_by(by)})]))
            reserved = self._reserve_nudge(sprint_id)
        if reserved:
            self._dispatch_nudge(sprint_id)

    def retry_look(self, project_id: str, sprint_id: str, round_id: int, index: int, *,
                   by: "guest.GuestActor | None" = None) -> int:
        """Post a look approval again; the id of the answer it records. See the module docstring."""
        slot = (sprint_id, round_id, index)
        with self._ingest:
            self._guest_refusal(by, project_id)
            self._steered(by, project_id, sprint_id)
            sprint = self._sprints.get(sprint_id)
            if sprint is None or sprint.project_id != project_id:
                raise sprints.Refused(sprints.NOT_OPEN)
            asked = next((question for question in sprint.questions
                          if (question.round_id, question.index) == (round_id, index)), None)
            if asked is None:
                raise sprints.Refused(sprints.UNKNOWN_QUESTION)
            if not sprints.takes_questions(sprint):
                raise sprints.Refused(sprints.ENDED)
            if (asked.look is None or asked.answer is None
                    or asked.look_state not in (sprints.LOOK_POSTING, sprints.LOOK_FAILED)
                    or asked.look_message is None):
                raise sprints.Refused(answer.LOOK_NOT_PENDING)
            if slot in self._look_sending:
                raise sprints.Refused(answer.LOOK_SENDING)
            look, seq, slug = asked.look, asked.look_message, asked.look_repo
            if slug is None:
                raise sprints.Refused(answer.LOOK_NOT_PENDING)
            self._look_sending.add(slot)
        try:
            self._post_look(project_id, sprint_id, round_id, index, slug, look, seq, asked, by)
        except answer.LookMoved as error:
            raise sprints.Refused(str(error)) from None
        finally:
            with self._ingest:
                self._look_sending.discard(slot)
        return seq

    def sprint_status(self, sprint_id: str) -> dict:
        """What became of a sprint's brief: its decision, version and the reply asking for changes."""
        with self._ingest:
            sprint = self._sprints.get(sprint_id)
            if sprint is not None:
                brief = sprint.brief
                decision = brief.decision if brief else sprints.NONE
                return {"sprint_id": sprint_id, "decision": decision,
                        "version": brief.version if brief else None,
                        "reply": brief.reply if decision == sprints.CHANGES else None}
            if sprint_id in self._withdrawn:
                return {"sprint_id": sprint_id, "decision": sprints.WITHDRAWN,
                        "version": None, "reply": None}
            raise sprints.Refused(sprints.UNKNOWN)

    def _mark_answered(self, slot: tuple[str, str], questions: list[dict], choices: list[int],
                       by: "guest.GuestActor | None" = None) -> None:
        record = self._inbox.get(slot)
        if record is None or _reduced(record.item["questions"]) != _reduced(questions):
            return
        chosen = [{**q, "chosen": q["options"][c]} for q, c in zip(record.item["questions"], choices)]
        if record.item["answered"] and (
                by is None or "answered_by" in record.item or record.item["questions"] != chosen):
            return  # a poll that read the forge's answer first keeps it, and names the starter only for the same choices
        item = {**record.item, "answered": True, "questions": chosen,
                **({"answered_by": by.login} if by is not None else {})}
        appended = self.log.append([(INBOX_CHANGED, slot[0], item)])
        self._fold(appended)
        self._answered[slot] = self._answer_generation
        self._publish()

    def poll_sessions(self) -> list[Event]:
        """Append what the session registry shows that the folded sessions do not, and publish.

        A session that waits is then read once more outside the ingest lock: when its transcripts
        (its own and its agents') hold a turn newer than the wait, a row puts it back to working,
        unless a row was folded for it since (`last_seq`), which the transcript read never beats (#1424).

        The same read, off the lock, finds the open step of each open sprint that has an unread message the relay delivered
        (`delivered_at`) and a `manager_session` whose folded session is working: `movement.open_step(dirs, session)`, kept as
        `_steps` (sprint id to `OpenStep`, in memory, replaced at every poll, so a sprint that no longer qualifies or has ended
        is dropped and a restart reads it afresh). `_steps` is a view input (`VIEW_INPUTS`), so a changed reading publishes
        and an unchanged one costs no pass (ADR-console-130); `derive_view` says the step under the Tell box (#2657).
        """
        with self._ingest:
            observations = {
                session_id: seen
                for session_id, seen in sessions.read_session_registry(self._session_dirs()).items()
                if self._probe_profile(session_id) is None}

            def project_of(repo: str | None) -> str | None:
                return None if repo is None else project_for(repo, self._states)

            changes, absent = sessions.poll_changes(
                self._sessions, observations, self._absent, self._repo_of, project_of)
            appended = self.log.append(changes)
            self._absent = absent
            scanned = self._scan_profiles()
            if scanned is not None:
                self._profiles, self._profiles_read = scanned, True
            if appended:
                self._fold(appended)
            self._publish(cause="poll_sessions")
            self._note_choice(self._session_choice(self._profiles))
            waits = sessions.waiting_snapshot(self._sessions)
            # The registry's own time of a wait it still shows: a session first read late is not newer than it.
            marks = {sid: seen.updated_ms for sid, seen in observations.items()
                     if sid in waits and seen.updated_ms is not None
                     and sessions.registry_state(seen) == self._sessions[sid].state}
            dirs = self._projects_dirs()
            # The managers a relayed message waits for while their session works: the ones read for an open step (#2657).
            asked = {sprint.sprint_id: sprint.manager_session for sprint in self._sprints.values()
                     if sprint.manager_session is not None and sprints.ended_at(sprint) is None
                     and any(message.delivered_at is not None and message.lost_at is None for message in sprints.unread(sprint))
                     and (held := self._sessions.get(sprint.manager_session)) is not None
                     and held.state == sessions.WORKING}
        turns = {sid: (seq, turn) for sid, seq in waits.items()
                 if (turn := movement.transcript_turn_ms(dirs, sid)) is not None}
        steps = {sprint_id: step for sprint_id, session_id in asked.items()
                 if (step := movement.open_step(dirs, session_id)) is not None}
        if not turns and steps == self._steps:
            return appended
        with self._ingest:
            moved = self.log.append(sessions.moved_on(self._sessions, turns, project_of, marks)) if turns else []
            if moved:
                self._fold(moved)
            changed = steps != self._steps
            self._steps = steps
            if moved or changed:
                self._publish(cause="poll_sessions")
        return appended + moved

    def _session_view(self, profiles: frozenset[str], excluded: frozenset[str] | None = None,
                      pinned: object = _FOLDED) -> dict:
        """Under the ingest lock: the capacity view a session choice is made over, over `profiles`.

        `excluded` is the set the view is made over, the folded one when None; `pinned` is the
        pin it is made over, the folded one when left out and no pin when None.
        """
        return capacity.capacity_view(profiles - self._removing, self._capacity, self._clock(),
                                      self._signins,
                                      excluded=self._excluded if excluded is None else excluded,
                                      pinned=self._pinned if pinned is _FOLDED else pinned,
                                      owners=self._owners_now())

    def _choice_over(self, view: dict, starter: str | None = None, own_first: bool = False) -> str | None:
        """Under the ingest lock: the profile a new session should use, over `view`; a `starter`'s own account first
        (ahead of the pin too with `own_first`)."""
        return manager.session_profile(view, self._use.last, starter, self._waiting_logins(), own_first)

    def _session_choice(self, profiles: frozenset[str], excluded: frozenset[str] | None = None,
                        pinned: object = _FOLDED, starter: str | None = None, own_first: bool = False) -> str | None:
        """Under the ingest lock: the profile a new session should use, over `profiles`.

        `excluded` and `pinned` are as in `_session_view`; `starter` is the guest asking, whose own account is
        chosen first (ADR-console-087), ahead of the pin with `own_first`.
        """
        return self._choice_over(self._session_view(profiles, excluded, pinned), starter, own_first)

    def set_exclusion(self, profile: str, excluded: bool) -> list[Event]:
        """Exclude `profile` from the console's choice, or put it back; `exclusion.Refused` when it cannot.

        Under the ingest lock: the profile must be among the directories as they are now and the
        toggle must change something. The choice file is written first, over the set the toggle
        gives, so a failed write appends and publishes nothing; a failed append puts the file back
        to the choice over the old set.
        """
        with self._ingest:
            profiles = self._read_profiles()
            if profile not in profiles:
                raise exclusion.Refused(exclusion.UNKNOWN)
            if excluded and profile in self._excluded:
                raise exclusion.Refused(exclusion.ALREADY_EXCLUDED)
            if excluded and profile == self._pinned:
                raise exclusion.Refused(exclusion.PINNED)
            if not excluded and profile not in self._excluded:
                raise exclusion.Refused(exclusion.ALREADY_INCLUDED)
            after = self._excluded | {profile} if excluded else self._excluded - {profile}
            choice = self._session_choice(profiles, after)
            if self._choice_file is not None and choice != self._choice:
                manager.write_choice(self._choice_file, choice)
                self._choice = choice
                self._unreadable.discard("choice")
            try:
                appended = self.log.append([exclusion.entry(profile, excluded)])
            except Exception:
                self._note_choice(self._session_choice(profiles))
                raise
            self._apply(appended)
            return appended

    def set_pin(self, profile: str, pinned: bool) -> list[Event]:
        """Pin `profile` as the console's choice, or lift its pin; `pin.Refused` when it cannot.

        Under the ingest lock: a pin needs a profile among the directories as they are now, not
        excluded and not already pinned; an unpin needs the profile to be the pinned one. The
        choice file is written first, over the pin the change gives, so a failed write appends and
        publishes nothing; a failed append puts the file back to the choice over the old pin.
        """
        with self._ingest:
            profiles = self._read_profiles()
            if pinned:
                if profile not in profiles:
                    raise pin.Refused(pin.UNKNOWN)
                if profile in self._excluded:
                    raise pin.Refused(pin.EXCLUDED)
                if profile == self._pinned:
                    raise pin.Refused(pin.ALREADY_PINNED)
            elif profile != self._pinned:
                raise pin.Refused(pin.NOT_PINNED)
            choice = self._session_choice(profiles, pinned=profile if pinned else None)
            if self._choice_file is not None and choice != self._choice:
                manager.write_choice(self._choice_file, choice)
                self._choice = choice
                self._unreadable.discard("choice")
            try:
                appended = self.log.append([pin.entry(profile, pinned)])
            except Exception:
                self._note_choice(self._session_choice(profiles))
                raise
            self._apply(appended)
            return appended

    def excluded_profiles(self) -> list[str]:
        """The profiles the owner excluded, in name order."""
        with self._ingest:
            return sorted(self._excluded)

    def session_profile(self) -> str | None:
        """The profile a new session should use now, over the profile directories as they are; kept in the choice file."""
        with self._ingest:
            profile = self._session_choice(self._read_profiles())
            self._note_choice(profile)
            return profile

    def session_answer(self, all_out: bool) -> dict:
        """The answer to `GET /api/profile`: `{"profile": name}`, or with `all_out` and every profile out
        `{"all_out": True, "profile": None, "resumes_at": <UTC time ending in Z, or None>}`.

        One capacity view serves both the answer and the choice, which is kept in the choice file as
        `session_profile` keeps it.
        """
        with self._ingest:
            view = self._session_view(self._read_profiles())
            profile = self._choice_over(view)
            self._note_choice(profile)
            if all_out and view["all_out"]:
                resumes = view["resumes_at"]
                return {"all_out": True, "profile": None,
                        "resumes_at": None if resumes is None else datetime.fromisoformat(resumes)
                        .astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
            return {"profile": profile}

    def _note_choice(self, profile: str | None) -> None:
        """Under the ingest lock: write the choice file when `profile` differs from the last value written."""
        if self._choice_file is None or profile == self._choice:
            return
        try:
            manager.write_choice(self._choice_file, profile)
        except OSError as error:
            self._warn_once("choice", f"console: choice_unwritten {type(error).__name__}: {error}")
            return
        self._choice = profile
        self._unreadable.discard("choice")

    def _listed_dirs(self) -> list[Path] | None:
        """The profile directories, None (one stderr line until the next good listing) when they cannot be listed."""
        try:
            found = list(self._profile_dirs())
        except OSError as error:
            self._warn_once(
                "profiles", f"console: profiles_unlistable {type(error).__name__}: {error}")
            return None
        self._unreadable.discard("profiles")
        return found

    def _dirs(self) -> list[Path]:
        """The profile directories, none when they cannot be listed."""
        return self._listed_dirs() or []

    def _scan_accounts(self) -> dict[str, Path] | None:
        """The account directories by name as they are now; None when they cannot be listed.

        A good listing also keeps each directory's identity (`_identities_seen`) for the views.
        """
        found = self._listed_dirs()
        if found is None:
            return None
        accounts = {}
        for directory in found:
            name = sessions.account_name(directory)
            if name is not None and directory.is_dir():
                accounts[name] = directory
        self._identities_seen = {name: account_add.identity(directory)
                                 for name, directory in accounts.items()}
        return accounts

    def _scan_profiles(self) -> frozenset[str] | None:
        """The accounts among the profile directories as they are now; None when they cannot be listed.

        A directory that cannot be listed is not an empty one: the numbering is not ended by a read
        that failed, and `_read_profiles` answers no account rather than a stale one.
        """
        accounts = self._scan_accounts()
        return None if accounts is None else frozenset(accounts)

    def _read_profiles(self) -> frozenset[str]:
        """The accounts among the profile directories as they are now; none when they cannot be listed."""
        scanned = self._scan_profiles()
        return frozenset() if scanned is None else scanned

    def _warn_once(self, key: str, line: str) -> None:
        """Print `line` unless `key` is already unreadable; `_unreadable` is cleared by a good read."""
        if key not in self._unreadable:
            self._unreadable.add(key)
            print(line, file=sys.stderr)

    def _branch_pattern(self, repo: str) -> str | None:
        """The repository's branch pattern, kept once resolved; None (one stderr line) while it does not resolve."""
        pattern = self._patterns.get(repo)
        if pattern is None:
            pattern = self._branch_pattern_of(repo)
            if pattern is None:
                self._warn_once(f"pattern {repo}", f"console: branch_pattern_unresolved {repo}")
                return None
            self._patterns[repo] = pattern
        self._unreadable.discard(f"pattern {repo}")
        return pattern

    def _projects_dirs(self) -> list[Path]:
        """The transcript trees beside the registry directories, in order and without repeats."""
        found: list[Path] = []
        for directory in self._session_dirs():
            projects = Path(directory).parent / "projects"
            if projects not in found:
                found.append(projects)
        return found

    def read_presence(self) -> None:
        """Append one `session.unlisted` row for each manager session the full listing shows under no profile twice (#2445).

        For each sprint `presence.due` names (started manager, known session, not working, last read at least
        `PRESENCE_EVERY_MS` ago) the project's `full_listing(profile, root)` is read under every scanned profile,
        off the ingest lock, in parallel and within `PRESENCE_BOUND_SECONDS`, once per profile and root in a pass
        and no more than once in `PRESENCE_CACHE_MS` (`_presence_listings`); `_presence_loop` runs it, never the poll loop.
        A listing that ends after its pass gave up is that key's late result: the next pass takes it as the reading when its
        own read is late too, so a listing slower than the bound still gives a reading on every pass after the first (#2528).
        A listing that cannot be read is one `console: listing_unreadable` line until a read succeeds, and it hides no manager
        except one that listing could show: the profiles that must be read for a session (`presence.reading`'s `must_read`) are
        the row's own and the one that last showed it (`_shown_under`, also set by the wake check), so a live manager is never
        marked gone because the profile that shows it was unreadable; each such listing with no late result to fall back on is also a
        console fault kept in memory per `(profile, root)` with its account label (a colleague's account by that name, never the
        profile), removed when the listing reads, its profile leaves the scanned ones or no manager is left on its root to read it for, and the view is published when that set changes (#2528); a session never seen under any profile needs the row's alone. The counts (`_absences`) are in memory: a restart
        reads twice again. The row is written only if the session is still folded as it was read.
        """
        if self._full_listing is None:
            return
        with self._ingest:
            if self._stop.is_set():
                return
            now = int(self._clock() * 1000)
            profiles = sorted(self._profiles - self._removing)
            for session_id in [sid for sid in self._absences if sid not in self._sessions]:
                del self._absences[session_id]
            for session_id in [sid for sid in self._shown_under if sid not in self._sessions]:
                del self._shown_under[session_id]
            due = [(sprint_id, session_id, self._states[self._sprints[sprint_id].project_id].root,
                    self._sprints[sprint_id].manager.profile)
                   for sprint_id, session_id in presence.due(self._sprints, self._sessions, self._absences, now)
                   if self._sprints[sprint_id].project_id in self._states]
            watched = {self._states[self._sprints[sprint_id].project_id].root
                       for sprint_id, _ in presence.due(self._sprints, self._sessions, {}, now)
                       if self._sprints[sprint_id].project_id in self._states}
            if self._drop_listing_faults(profiles, watched):
                self._publish()
        if not due or not profiles:
            return
        listed = self._presence_listings(sorted({(profile, root) for _, _, root, _ in due for profile in profiles}), now)
        with self._ingest:
            if self._stop.is_set():
                return
            now = int(self._clock() * 1000)
            faults = dict(self._listing_faults)
            for (profile, root), (shown, fault) in listed.items():
                key = f"presence {profile} {root}"
                if shown is not None:
                    self._unreadable.discard(key)
                    faults.pop((profile, root), None)
                elif fault is not None:
                    label = "a colleague's account" if profile in self._account_owners else profile
                    self._warn_once(key, f"console: listing_unreadable {label} {root} {fault}")
                    login = self._account_owners.get(profile)  # the view is the owner's: the account as its list names it
                    faults[profile, root] = profile if login is None else f"{profile} ({login})"
            faults = {key: label for key, label in faults.items() if key[0] in profiles}
            if faults != self._listing_faults:
                self._listing_faults = faults
                self._publish()
            rows = []
            for sprint_id, session_id, root, own in due:
                sprint, folded = self._sprints.get(sprint_id), self._sessions.get(session_id)
                if (sprint is None or sprint.manager_session != session_id or folded is None
                        or folded.state not in sessions.STATES or folded.state == sessions.WORKING):
                    continue
                readings = [listed[profile, root][0] for profile in profiles]
                shown = [profile for profile, reading in zip(profiles, readings)
                         if reading is not None and session_id in reading]
                stored = self._shown_under.get(session_id)
                if shown:
                    place = stored[0] if stored is not None and stored[0] in shown else shown[0]
                    self._place_shown(session_id, place, self._presence_observed.get((place, root), now))
                    stored = self._shown_under.get(session_id)
                self._absences[session_id], unlisted = presence.reading(
                    self._absences, session_id, readings, now,
                    [profiles.index(profile) for profile in {own, stored[0] if stored else None}
                     if profile in profiles])
                if unlisted:
                    rows.append((sessions.UNLISTED, sprint.project_id, {"session_id": session_id}))
            if rows:
                self._apply(self.log.append(rows), cause="read_presence")

    def _drop_listing_faults(self, profiles: list[str], watched: Collection[str]) -> bool:
        """Under the ingest lock: drop the listing faults of a profile no longer scanned and of a root no manager is left to watch (#2528).

        `watched` is the roots of the sprints `presence.due` would name if none had been read lately (started manager, known
        session, not working): a fault on any other root is one no later read can clear. True when one was dropped.
        """
        kept = {key: label for key, label in self._listing_faults.items() if key[0] in profiles and key[1] in watched}
        changed = kept != self._listing_faults
        self._listing_faults = kept
        return changed

    def _presence_listings(self, keys: list[tuple[str, str]], now: int
                           ) -> dict[tuple[str, str], tuple[frozenset[str] | None, str | None]]:
        """Off the ingest lock: `(listing, fault)` for each `(profile, root)` of `keys`, the listing None when it was not read (#2445).

        A listing read less than `PRESENCE_CACHE_MS` ago is answered from `_presence_cache`; one still being read by an earlier
        pass is not read again and answers its late result, else `(None, None)`; the rest are read in parallel and one not
        back within `PRESENCE_BOUND_SECONDS` answers its late result, else `(None, <why>)` (only that is a fault), while its
        thread goes on and, when it ends, fills the cache and keeps its reading as the key's late result (#2528). The late
        result is in memory, held for one pass: the next pass that asks for the key takes it, a read back in time drops it.
        A key whose submit raised, and the keys after it, answer `(None, '<Type>: <message>')`; a future cancelled at shutdown
        (pending or among `done`) answers its late result, else `(None, <why>)`, and its read never ran, so each of those
        keys leaves `_presence_reading` here and the next pass reads it again; `result()` is never called on a cancelled
        future (#2528).
        """
        found: dict[tuple[str, str], tuple[frozenset[str] | None, str | None]] = {}
        fresh = []
        with self._ingest:
            late = {key: self._presence_late.pop(key) for key in keys if key in self._presence_late}
            for key in keys:
                cached = self._presence_cache.get(key)
                if cached is not None and now - cached[0] < PRESENCE_CACHE_MS:
                    found[key] = cached[1:]
                elif key in self._presence_reading:
                    found[key] = late.get(key, (None, None))
                else:
                    self._presence_reading.add(key)
                    fresh.append(key)
        if fresh:
            pool = concurrent.futures.ThreadPoolExecutor(
                max_workers=len(fresh), thread_name_prefix=PRESENCE_THREAD)
            futures: dict[concurrent.futures.Future, tuple[str, str]] = {}
            unread: dict[tuple[str, str], tuple[frozenset[str] | None, str | None]] = {}
            for position, key in enumerate(fresh):
                try:
                    futures[pool.submit(self._presence_listing, *key)] = key
                except Exception as error:  # this key and the ones after it were never submitted (#2528)
                    why = f"{type(error).__name__}: {error}"
                    unread = {skipped: (None, why) for skipped in fresh[position:]}
                    break
            done, pending = concurrent.futures.wait(futures, timeout=PRESENCE_BOUND_SECONDS)
            pool.shutdown(wait=False, cancel_futures=True)
            cancelled = {future for future in futures if future.cancelled()}  # its read never ran, so it never left the set
            with self._ingest:
                for key in (*unread, *(futures[future] for future in cancelled)):
                    self._presence_reading.discard(key)
                for future in done - cancelled:
                    self._presence_late.pop(futures[future], None)  # a timely read leaves no late result
            found.update(unread)
            for future in done - cancelled:
                found[futures[future]] = future.result()
            for future in pending | cancelled:
                why = ("the listing was cancelled" if future in cancelled
                       else f"the listing did not return within {PRESENCE_BOUND_SECONDS:g} s")
                found[futures[future]] = late.get(futures[future]) or (None, why)
        return found

    def _presence_listing(self, profile: str, root: str) -> tuple[frozenset[str] | None, str | None]:
        """Off the ingest lock: one full listing for the presence pass, kept in `_presence_cache`; never raises.

        The time the read was started is kept in `_presence_observed` when it gave a listing: the cache and the late result
        answer that reading later, and a session it shows is placed at that time, not at the pass that takes it (issue 2568)."""
        started_ms = int(self._clock() * 1000)
        try:
            with self._client_run(profile):
                result = (frozenset(self._full_listing(profile, root)), None)
        except (_ProfileRemoving, nudge.ListingUnreadable) as error:
            result = (None, str(error))
        except Exception as error:
            result = (None, f"{type(error).__name__}: {error}")
        with self._ingest:
            self._presence_reading.discard((profile, root))
            self._presence_cache[profile, root] = (int(self._clock() * 1000), *result)
            if result[0] is not None:
                self._presence_observed[profile, root] = started_ms
                self._presence_late[profile, root] = result  # kept for the next pass if this read ended after its pass gave up
        return result

    def poll_deliveries(self) -> list[Event]:
        """Append what the run journals of the live sessions show that the log does not, and publish."""
        folded, floor_ms = self._deliveries, int(self._clock() * 1000)
        scanned = {sid: s for sid, s in self._sessions.items()
                   if s.state != sessions.ENDED and s.repo is not None}
        projects_dirs = self._projects_dirs()
        readings: dict[tuple[str, str], deliveries.DeliveryState] = {}
        runs: dict[Path, deliveries.RunFold] = {}
        run_moves: dict[tuple[str, str], int] = {}
        terminal: list[tuple[str, str]] = []
        for sid in sorted(scanned):
            listing = deliveries.run_journals(projects_dirs, sid)
            if isinstance(listing, deliveries.Unreadable):
                readings.update({k: v for k, v in folded.items() if k[0] == sid})
                runs.update({j: f for j, f in self._runs.items() if j.parents[3].name == sid})
                run_moves.update({k: v for k, v in self._run_moves.items() if k[0] == sid})
                self._warn_once(f"listing {sid}",
                                f"console: journals_unreadable {sid} {listing.reason}")
                continue
            self._unreadable.discard(f"listing {sid}")
            pattern = self._branch_pattern(scanned[sid].repo)
            for journal in listing:
                key = (sid, journal.parent.name)
                path = str(journal)
                final = deliveries.has_final_record(journal)
                # A run that ended between two polls (it may have started in between too), or while the console
                # was down (the log still holds it), is read once more, so its close-out reaches the log.
                ended = final is True and (journal in self._runs or key in folded
                                           or deliveries.ended_unseen(journal, self._finished, self._delivery_floor_ms))
                if final is True and not ended:
                    self._finished.add(journal)
                    self._reader.forget(journal)
                    self._unreadable.discard(path)
                    continue
                known = self._runs.get(journal)
                if known is not None and known.branch_pattern != pattern:
                    self._reader.forget(journal)
                chunk = final if isinstance(final, deliveries.Unreadable) else self._reader.read(journal)
                if ended:
                    self._reader.forget(journal)
                if isinstance(chunk, deliveries.Unreadable):
                    for t, s, k in ((readings, folded, key), (runs, self._runs, journal), (run_moves, self._run_moves, key)):
                        if k in s:
                            t[k] = s[k]
                    self._warn_once(path, f"console: journal_unreadable {path} {chunk.reason}")
                    continue
                self._unreadable.discard(path)
                if chunk is None:
                    continue
                if not ended:
                    run_moves[key] = chunk.moved_ms
                fold = self._runs.get(journal)
                if fold is None or chunk.from_start or fold.branch_pattern != pattern:
                    fold = deliveries.RunFold(pattern)
                fold.apply(chunk.records)
                issues = fold.issues()
                if issues:
                    readings[key] = deliveries.DeliveryState(sid, key[1], chunk.moved_ms, issues)
                if ended:
                    self._finished.add(journal)
                    if issues:
                        terminal.append(key)
                else:
                    runs[journal] = fold
        for journal in self._runs.keys() - runs.keys():
            self._reader.forget(journal)
        self._runs = runs
        self._finished, self._delivery_floor_ms = {j for j in self._finished if j.parents[3].name in scanned}, floor_ms
        with self._ingest:
            self._run_moves = run_moves
            appended = self.log.append(deliveries.delivery_changes(
                self._deliveries, readings, scanned, lambda sid: project_for(scanned[sid].repo, self._states), terminal))
            if appended:
                self._fold(appended)
            self._publish(cause="poll_deliveries")
        self._revive_ended()
        return appended

    def poll_engine_runs(self) -> None:
        """Read the engine runs and publish; nothing is read or logged without a runs root."""
        if self._engine is None:
            return
        poll = self._engine.poll()
        for run, reason in poll.unreadable:
            self._warn_once(f"engine {run}", f"console: engine_run_unreadable {run} {reason}")
        failed = {run for run, _ in poll.unreadable}
        self._unreadable.difference_update(f"engine {s.run}" for s in poll.states if s.run not in failed)
        with self._ingest:
            self._engine_states = poll.states
            self._engine_events = poll.events
            self._engine_roots = poll.roots
            self._engine_earlier = poll.earlier
            appended = self.log.append(engine_runs.ended_changes(poll.states, self._engine_ended, int(self._clock() * 1000))
                                       + engine_runs.gone_changes((*poll.states, *poll.earlier), self._engine_gone))
            if appended:
                self._fold(appended)
            self._publish(cause="poll_engine_runs")
            reserved = self._post_stops()
        for sprint_id in reserved:
            self._dispatch_nudge(sprint_id)
        self._revive_ended()

    def _post_stops(self) -> list[str]:
        """Under the ingest lock: post one message per awaited stop of a shown run to its sprint's manager.

        The sprint ids returned are reserved for a nudge, which the caller dispatches after the lock.
        """
        if self._closed or self._stop.is_set():
            return []
        now_ms = int(self._clock() * 1000)
        rows: list[tuple[str, str, dict]] = []
        seen: set[str] = set()  # the keys of the awaited stops now shown, posted or not
        lapsed = engine_runs.lapsed(self._engine_states)  # a merged change waiting for a reading, a claim the engine took up again: no stopped work (P18)
        for state in self._engine_states:
            if (state.project not in self._states or state.run in lapsed or engine_runs.engine_entry(state, now_ms) is None
                    or not engine_runs.stop_awaited(state)):
                continue
            events = self._engine_roots.get(state.run, ())
            key = engine_runs.stop_key(state, events)
            seen.add(key)
            slug = movement.tracker_slug(state.tracker)
            # a reading taken for an earlier stop of the run does not clear this one: the issue may have closed since
            if (self._state_reader is not None and slug is not None
                    and (key not in self._stops_read_open
                         or self._closed_issues.get(state.project, {}).get(state.issue) != (slug, False))):
                continue
            named = [s for s in self._sprints.values()
                     if s.project_id == state.project and s.stopped_at is None and sprints.ended_at(s) is None
                     and (state.issue in sprint_issue_numbers(s)
                          or (state.starter is not None and manager.is_manager_session(s, state.starter)))]
            if not named:
                continue
            sprint = max(named, key=lambda s: s.stated_seq)
            if any(m.engine_stop == key for s in self._sprints.values() if s.project_id == state.project
                   for m in s.messages) or any(row[2][sprints.ENGINE_STOP] == key for row in rows):
                continue  # posted already, to whichever sprint of the project was newest then
            rows.append((SPRINT_MESSAGED, state.project, {
                "sprint_id": sprint.sprint_id, "goal": sprint.goal, "text": engine_runs.stop_message(state, events),
                sprints.ENGINE_STOP: key}))
        self._stops_read_open &= seen
        if not rows:
            return []
        self._apply(self.log.append(rows))
        return [sid for sid in dict.fromkeys(row[2]["sprint_id"] for row in rows) if self._reserve_nudge(sid)]

    def poll_due(self) -> None:
        """Mark the view `due`, ending each poll round, once the clock has reached the instant the last pass named (ADR-console-131).

        That instant is the earliest at which a clock comparison of the plan or the derive flips, a retry one
        `session_poll_seconds` after a failed pass or an unwritten numbers write, or the floor, `FULL_PASS_FLOOR_SECONDS`
        after the last pass that planned. Before it the round marks nothing: the clock alone forces no pass, and the floor
        forces one at most a floor plus one poll round on. The mark is forced, so the pass plans and derives, and it clears the instant, which the
        pass it runs replaces.
        """
        with self._ingest:
            due = self._due_ms
            if self._closed or due is None or int(self._clock() * 1000) < due:
                return
            self._due_ms = None
            self._publish(cause="due")

    def _outside(self, name: str):
        """The part of `name` in the hourly parts line's outside group (#2723): a context timing what a thread spends outside the passes
        on `cpu_meter`. A pass run inside it is an `inside` frame and leaves its seconds out of this part's."""
        return self.cpu_meter.part("outside", name)

    POLLS = (("poll_sessions", "session_poll"), ("poll_deliveries", "delivery_poll"),
             ("poll_engine_runs", "engine_poll"), ("renudge", "renudge"), ("finish_stops", "stop_poll"),
             ("revive", "revive"), ("nudge_idle", "idle_nudge"), ("retry_lost", "retry"),
             ("poll_due", "due_poll"), ("poll_pass_counts", "pass_counts_poll"))

    def _poll_round(self) -> None:
        """One round of `_poll_loop`: each of `POLLS` in turn, run as an `outside` part named by its label, a failure printed and the round on (#2723)."""
        for method, label in self.POLLS:
            try:
                with self._outside(label):
                    getattr(self, method)()
            except Exception as error:
                print(f"console: {label}_failed {type(error).__name__}: {error}", file=sys.stderr)
        self._note_settled(poll_round=True)

    def _note_settled(self, *, poll_round: bool = False, tracker: str | None = None, movement: str | None = None) -> None:
        """Note a poll round returned, a project's tracker read or its movement stored; the one that completes the first read settles Home, once. The caller does not hold `_ingest`."""
        with self._ingest:
            running = {sprint.project_id for sprint in self._sprints.values() if sprints.ended_at(sprint) is None}
            if self._first_read.note(self._states, running, poll_round=poll_round, tracker=tracker, movement=movement) and not self._home_settled:
                self._home_settled = True
                self._publish(cause="settled")

    def _poll_loop(self) -> None:
        while not self._stop.wait(self._session_poll_seconds):
            self._poll_round()

    def _presence_loop(self) -> None:
        """Read presence (#2445) every poll period on a thread of its own, so its listings never hold up a poll, nudge or revive."""
        while not self._stop.wait(self._session_poll_seconds):
            try:
                with self._outside("presence"):
                    self.read_presence()
            except Exception as error:
                print(f"console: presence_poll_failed {type(error).__name__}: {error}", file=sys.stderr)

    def _note_ended(self, appended: list[Event]) -> None:
        """Under the ingest lock: keep each run ending of `appended` (`revive.run_endings`) and note the sprints whose gone manager it concerns (#2445).

        A sprint is noted when an issue of its report has a row in `appended` and its started manager reads as gone; the poll
        that appended the row runs `_revive_ended` for it once the lock is free, so the bring-back does not wait for the next poll.
        """
        before = self._run_ended
        self._run_ended = revive.run_endings(appended, before)
        if self._run_ended == before:
            return
        now = int(self._clock() * 1000)
        for sprint_id, sprint in self._sprints.items():
            if (self._ended_run_ms(sprint) != self._ended_run_ms(sprint, before)
                    and self._gone(sprint, now)):
                self._ended_noted.add(sprint_id)

    def _ended_run_ms(self, sprint: sprints.SprintState, endings: Mapping[tuple[str, int], int] | None = None) -> int | None:
        """The latest ending of a run of an issue of the sprint's report (`revive.run_endings`), None when none (#2445)."""
        endings = self._run_ended if endings is None else endings
        found = [endings[(sprint.project_id, issue)] for issue in sprint_issue_numbers(sprint)
                 if (sprint.project_id, issue) in endings]
        return max(found, default=None)

    def _revive_ended(self) -> None:
        """Off the ingest lock: bring back each noted sprint whose gone manager a run ending concerns, at once (#2445, ADR-console-124)."""
        with self._ingest:
            noted, self._ended_noted = self._ended_noted, set()
        for sprint_id in sorted(noted):
            self._revive_one(sprint_id)

    def _fold(self, appended: list[Event]) -> None:
        new = digest.moments(appended, self._sessions, self._inbox, self._sprints, self._deliveries)
        self._looked = digest.last_looked(appended, self._looked)
        self._states = project_states(appended, self._states)
        self._rerun_record = permit.rerun_record(appended, self._rerun_record)
        self._sessions, self._gone_sessions = sessions.session_and_gone_ends(appended, self._sessions, self._gone_sessions)
        self._use = manager.profile_use(appended, self._use)
        self._spend_profiles = spend.session_profiles(appended, self._spend_profiles)
        self._spend_questions = spend.question_sessions(appended, self._spend_questions)
        self._spend_scopes = spend.question_scopes(appended, self._spend_scopes)
        self._inbox_past = inbox_past(appended, self._inbox, self._inbox_past)
        self._inbox = inbox_records(appended, self._inbox)
        self._health = read_states(appended, self._health)
        self._capacity = capacity.capacity_state(appended, self._capacity)
        self._signins = signin.signin_state(appended, self._signins)
        self._excluded = exclusion.excluded_profiles(appended, self._excluded)
        self._pinned = pin.pinned_profile(appended, self._pinned)
        self._signin_ends = signin_run.ended_state(appended, self._signin_ends)
        self._accounts_added = account_add.added_state(appended, self._accounts_added)
        self._account_owners = account_add.owners_state(appended, self._account_owners)
        self._account_identities = account_add.identities_state(appended, self._account_identities)
        self._trust_failures = folder_trust.failures(appended, self._trust_failures)
        self._registration_fold = register.fold(appended, self._registration_fold)
        self._adoptions = approve.adoptions(appended, self._adoptions)
        self._registration = register.shown(self._registration_fold, self._adoptions)
        self._release_cards = release_card.cards(appended, self._release_cards)
        self._prompts = prompt_card.prompts(appended, self._prompts)
        self._deferred = approve.deferrals(appended, self._deferred)
        self._pin_launches = pin.pin_launches(appended, self._pin_launches)
        self._deliveries = deliveries.delivery_states(appended, self._deliveries)
        self._engine_ended = engine_runs.ended_runs(appended, self._engine_ended)
        self._engine_gone = engine_runs.gone_dates(appended, self._engine_gone)
        self._moved = idle.last_moved(appended, self._moved)
        self._worked = self._pruned_activity(worked_activity.fold(appended, self._worked))
        self._sprints = sprints.sprint_states(appended, self._sprints)
        self._copy_faults = {key: fault for key, fault in self._copy_faults.items() if key in self._sprints}  # the sprint is still open (#2528)
        self._withdrawn = sprints.withdrawn_ids(appended, self._withdrawn)
        self._owner_notices = sprints.owner_notices(appended, self._owner_notices)
        self._problems = problems.fold(appended, self._problems)
        self._reads = _Reads(self._sprints, self._owner_notices, self._problems)
        self._project_questions = project_question.asked_questions(appended, self._project_questions)
        self._project_questions_gone = project_question.gone_questions(appended, self._project_questions_gone)
        self._production_gaps = project_question.production_gaps(appended, self._production_gaps)
        self._question_keys = project_question.question_keys(appended, self._question_keys)
        self._activation_run = activation_run.fold(appended, self._activation_run)
        self._pending = sprints.pending_stops(appended, self._pending)
        epoch = self._guest_epoch
        for event in appended:
            after = guest.access_list([event], self._access)
            if guest.revokes(self._access, after):
                self._guest_epoch += 1
            self._access = after
        if self._guest_epoch != epoch:
            self._narrow_guest_snapshot()
        self._moments = digest.keep([*self._moments, *new],
                                    digest.window_start(self._looked, self._now()))
        self._note_ended(appended)

    def retain(self) -> int:
        """One retention pass; when it removed rows, re-fold the digest's baselines and publish.

        The folded sessions, inbox records and project questions are rebuilt from the retained
        log, as a restart would, so a later change is judged against what the log still holds.
        """
        with self._ingest:
            removed = self.log.retain()
            events = self.log.events()
            if removed:
                self._sessions, self._gone_sessions = sessions.session_and_gone_ends(events)
                self._use = manager.profile_use(events)
                self._spend_profiles = spend.session_profiles(events)
                self._inbox = inbox_records(events)
                self._inbox_past = inbox_past(events, {})
                self._capacity = capacity.capacity_state(events)
                self._signins = signin.signin_state(events)
                self._excluded = exclusion.excluded_profiles(events)
                self._pinned = pin.pinned_profile(events)
                self._signin_ends = signin_run.ended_state(events)
                self._accounts_added = account_add.added_state(events)
                self._account_owners = account_add.owners_state(events)
                self._account_identities = account_add.identities_state(events)
                self._trust_failures = folder_trust.failures(events)
                self._registration_fold = register.fold(events)
                self._adoptions = approve.adoptions(events)
                self._registration = register.shown(self._registration_fold, self._adoptions)
                self._release_cards = release_card.cards(events)
                self._prompts = prompt_card.prompts(events)
                self._deferred = approve.deferrals(events)
                self._pin_launches = pin.pin_launches(events)
                self._project_questions = project_question.asked_questions(events)
                self._project_questions_gone = project_question.gone_questions(events)
                self._production_gaps = project_question.production_gaps(events)
                self._question_keys = project_question.question_keys(events)
                self._derive_digest(events)
                self._publish()
            self._sweep_pictures(events)
            return removed

    def expire_digest(self) -> None:
        """Trim the moments to the current window and publish."""
        with self._ingest:
            self._moments = digest.keep(
                self._moments, digest.window_start(self._looked, self._now()))
            self._publish()

    def _retain_loop(self) -> None:
        while not self._stop.wait(self._retention_seconds):
            try:
                with self._outside("retention"):
                    self.retain()
            except Exception as error:
                print(f"console: retention_failed {type(error).__name__}: {error}",
                      file=sys.stderr)

    def _expire_loop(self) -> None:
        while not self._stop.wait(self._digest_seconds):
            try:
                with self._outside("digest"):
                    self.expire_digest()
            except Exception as error:
                print(f"console: digest_expiry_failed {type(error).__name__}: {error}",
                      file=sys.stderr)

    def poll_spend(self) -> None:
        """Read the transcripts, rebuild the spend view and publish it; see the module docstring."""
        self._spend_lock.acquire()
        self._spend_locked()

    def _spend_locked(self) -> None:
        """With the spend lock held: one read, one more while a session's end that found the lock held is owed a read, then let the lock go (#2889).

        The flag is cleared as each read begins (the ends before it are covered), so an end that finds the lock held during
        that read is owed another. The last look at the flag and the release are one step under the ingest lock, and an end
        asks for the lock under it too, so an end finds the lock held, with its flag seen, or free, and never between.
        """
        released = False
        try:
            while True:
                with self._ingest:
                    self._spend_owed = False
                self._poll_spend()
                with self._ingest:
                    if not self._spend_owed or self._stop.is_set():
                        self._spend_lock.release()
                        released = True
                        return
        finally:
            if not released:
                self._spend_lock.release()

    def _poll_spend(self) -> None:
        projects_dirs: list[Path] = []
        for directory in self._session_dirs():
            projects = Path(directory).parent / "projects"
            if projects not in projects_dirs:
                projects_dirs.append(projects)
        began = self._clock()
        today = datetime.fromtimestamp(began, timezone.utc).date()
        since = (today - timedelta(days=spend.WINDOW_DAYS - 1)).isoformat()
        self._spend.read(projects_dirs, since, self._ping_log(), engine_root=None if self._engine is None else self._engine.root,
                         stop=self._spend_stop)
        if self._spend.stopped or self._spend.rebuilding:
            return  # a stopped read publishes nothing, nor does one that found its record damaged: the next read is cold (#2619)
        if self._spend.roots_unreadable and self._spend_view is None:
            # A cold start whose only transcript roots cannot be listed knows no spend: publishing the empty totals
            # would show 30 zero days, so the view stays absent and the records' spend stays null; the state says why.
            with self._ingest:
                if not self._stop.is_set():
                    self._spend_state = "unreadable"
                    self._publish(cause="poll_spend")
            raise OSError("the transcript directories cannot be listed")
        snapshot = self._spend.snapshot()
        with self._ingest:
            if self._stop.is_set():
                return  # a read that outlives close never publishes into a closed service
            self._spend_view = spend.spend_view(
                snapshot, today=today.isoformat(),
                project_of=lambda repo: project_for(repo, self._states),
                profiles=self._spend_profiles, questions=self._spend_questions,
                scopes=self._spend_scopes)
            self._spend_state = "read"
            self._spend_partial = self._spend.some_root_unreadable
            if not self._spend.some_root_unreadable:  # a view re-drawn from stale totals, or lacking one root's sessions, does not cover the sessions that ended since
                self._spend_read_at = began
            readable = self._monotonic()  # the spend mark's moment; its memory is read after the lock is let go (#2728)
            self._publish(cause="poll_spend")
        self._start.mark("spend", at=readable)

    def _spend_stop(self) -> bool:
        """The spend read's stop check, before each file: it first charges the scan's seconds so far to its part, so a scan open at the start line's sample is in it (#2728)."""
        self.cpu_meter.checkpoint()
        return self._stop.is_set()

    def _spend_step(self, *, wait: bool = True) -> None:
        """One spend read under the spend lock; with `wait` false and a read holding the lock, that read is owed one more (#2889).

        A lock not waited for is asked for under the ingest lock, where the holder looks at the flag and lets the lock go.
        """
        if wait:
            self._spend_lock.acquire()
        else:
            with self._ingest:
                if not self._spend_lock.acquire(blocking=False):
                    self._spend_owed = True
                    return
        try:
            with self._outside("spend"):
                self._spend_locked()
        except Exception as error:
            print(f"console: spend_poll_failed {type(error).__name__}: {error}",
                  file=sys.stderr)

    def _spend_owe(self) -> None:
        """A read holding the spend lock is owed one more; no read starts (#2889)."""
        with self._ingest:
            if self._spend_lock.locked():
                self._spend_owed = True

    def _spend_loop(self) -> None:
        wait = self._spend_first_seconds
        while not self._stop.wait(wait):
            self._spend_step()
            wait = self._spend_seconds

    def poll_tracker(self) -> None:
        """One refresh of the inbox of every active project; see the module docstring."""
        if self._tracker is None:
            return
        now = self._clock()
        with self._ingest:
            # An open check that needs a person is read too (#2276): an answer given on the tracker during a colleague's
            # three days must be seen before the check comes to the owner.
            waiting = {project_id for (project_id, _), record in self._inbox.items()
                       if is_waiting(record.item) or held_checks.eligible(record.item)
                       or (not record.item.get("answered") and inbox.is_not_ready(record.item))}
        for project_id, state in sorted(dict(self._states).items()):
            if self._stop.is_set():
                return
            if project_id not in waiting and not inbox.is_active(state.last_at, self._activity(state.root), now):
                self._note_settled(tracker=project_id)
                continue
            slug = self._slug_of(state.root)
            if slug is None:
                self._note_settled(tracker=project_id)
                continue
            generation = self._answer_generation
            began = utc_now()
            try:
                items = self._tracker(project_id, slug, cancelled=self._stop.is_set)
            except ForgeError as error:
                if error.code == "cancelled" or self._stop.is_set():
                    return
                self._read_failed(project_id, error)
            except Exception as error:
                if self._stop.is_set():
                    return
                self._read_failed(project_id, error)
            else:
                items = self._with_pictures(project_id, state.root, items)
                if self._stop.is_set():
                    return
                self._read_succeeded(project_id, items, generation, began)
            self._note_settled(tracker=project_id)
        self._note_settled()  # a pass over no project at all has read them all

    def _with_pictures(self, project_id: str, root: str, items: list[dict]) -> list[dict]:
        """Each verification item with its pictures attached; one that fails is kept without them."""
        roots = [Path(root), *self._screenshot_dirs]
        attached = []
        for entry in items:
            if "check_id" in entry:
                try:
                    with self._storing:
                        entry = inbox.attach_pictures(entry, roots, self.pictures_dir)
                except Exception as error:
                    print(f"console: picture_attach_failed {project_id} {type(error).__name__}: {error}",
                          file=sys.stderr)
            attached.append(entry)
        return attached

    def poll_activation(self) -> None:
        """One activation reading over the registered roots; see the module docstring."""
        if self._activation_reader is None:
            return
        with self._ingest:
            roots = sorted(state.root for state in self._states.values())
            self._activation_polls += 1
            began = self._activation_polls
        try:
            found = self._activation_reader(roots)
        except Exception as error:
            print(f"console: activation_failed {type(error).__name__}: {error}", file=sys.stderr)
            return
        with self._ingest:
            if began < self._activation_applied:
                return
            self._activation_applied = began
            before = self._shown_activation()
            if self._activation_after is not None and began > self._activation_after:
                self._activation_after = None
            if found != self._activation or self._shown_activation() != before:
                self._activation = found
                self._publish(cause="poll_activation")
        if found is not None:
            self._close_activated(found, began)

    def _close_activated(self, reading: activation.Activation, began: int) -> None:
        """Close each open activation card of the reading's project whose merge this host runs (#2403).

        A card is a manager's question with an `activate` merge (withdrawn) or a tracker act prompt whose item
        carries `activates` (marked by an `inbox.activated` row). `activation.contains` runs git, so it runs outside
        the ingest lock; a card is closed only if it is still open under the lock, so an owner's answer meanwhile
        is never overwritten, and only if no later reading (poll number above `began`) has been applied meanwhile,
        so a rollback it saw is never overtaken by this older reading's closure.
        """
        revision = reading.revision
        if revision is None:
            return
        with self._ingest:
            cards = [(sprint.sprint_id, question.round_id, question.index, question.activate)
                     for sprint in self._sprints.values()
                     if (project := self._states.get(sprint.project_id)) is not None
                     and project.root == reading.root
                     for question in sprints.activation_cards(sprint)]
            prompts = [(project_id, record.item["key"], record.item.get("comment_id"), record.item["activates"])
                       for (project_id, _), record in self._inbox.items()
                       if (project := self._states.get(project_id)) is not None and project.root == reading.root
                       and record.activated_at is None and record.item.get("answered") is not True
                       and isinstance(record.item.get("activates"), str)
                       and isinstance(record.item.get("key"), str) and "comment_id" in record.item]
        merges = {merge: activation.contains(reading.root, merge, revision)
                  for merge in {*(card[3] for card in cards), *(prompt[3] for prompt in prompts)}}
        contained = [card for card in cards if merges[card[3]] is True]
        reached = [prompt for prompt in prompts if merges[prompt[3]] is True]
        if not contained and not reached:
            return
        with self._ingest:
            if began < self._activation_applied:
                return
            rows = []
            for sprint_id, round_id, index, merge in contained:
                sprint = self._sprints.get(sprint_id)
                still = sprint is not None and any(
                    (question.round_id, question.index, question.activate) == (round_id, index, merge)
                    for question in sprints.activation_cards(sprint))
                if still:
                    asked = next(q for q in sprint.questions if (q.round_id, q.index) == (round_id, index))
                    rows.append((QUESTION_WITHDRAWN, sprint.project_id, {
                        "sprint_id": sprint_id, "goal": sprint.goal, "round": round_id, "index": index,
                        "question": asked.question, "activated": {"merge": merge, "revision": revision}}))
            for project_id, key, comment_id, merge in reached:
                record = self._inbox.get((project_id, key))
                if (record is not None and record.activated_at is None and record.item.get("answered") is not True
                        and record.item.get("comment_id") == comment_id and record.item.get("activates") == merge):
                    rows.append((INBOX_ACTIVATED, project_id, {
                        "key": key, "comment_id": comment_id, "merge": merge, "revision": revision}))
            if rows:
                self._apply(self.log.append(rows))

    def _shown_activation(self) -> activation.Activation | None:
        """The reading the page and Activate go by: none while a successful run awaits a reading begun after it."""
        return None if self._activation_after is not None else self._activation

    def _tailnet_status(self) -> object:
        """One `status --json` reading, None when there is no reader or it raised."""
        if self._status_reader is None:
            return None
        try:
            return self._status_reader()
        except Exception as error:
            print(f"console: tailnet_status_failed {type(error).__name__}", file=sys.stderr)
            return None

    def poll_serve(self) -> None:
        """One reading of Tailscale Serve's status and of this host's name; see the module docstring (guest door).

        A read that gives no address keeps the addresses before it, so a failed read moves nothing.
        """
        if self._serve_reader is None and self._status_reader is None:
            return
        found = None
        if self._serve_reader is not None:
            try:
                found = self._serve_reader()
            except Exception as error:
                print(f"console: serve_status_failed {type(error).__name__}: {error}",
                      file=sys.stderr)
        status = self._tailnet_status()
        name = guest.self_name(status)
        addresses = guest.own_addresses(status)
        with self._ingest:
            self._serve_status = found
            renamed = name != self._tailnet_name
            if renamed:
                self._guest_epoch += 1
            self._tailnet_name = name
            if renamed:
                self._narrow_guest_snapshot()
            if addresses and addresses != self._tailnet_addresses:
                # a reading and the other-device flag were judged against the old addresses: a
                # self-probe from a moved address read as another device (ADR-console-079)
                self._guest_reading = None
                self._other_device_seen = False
                self._tailnet_addresses = addresses
            if (name is not None and self._guest_reading_name is not None
                    and name != self._guest_reading_name):
                self._guest_reading = None  # judged under a name that has gone (ADR-console-079)
            self._publish(cause="poll_serve")

    def activate(self, commit: str) -> None:
        """Start one activation of `commit`, the shown tip; see the module docstring."""
        with self._ingest:
            reading = self._shown_activation()
            if self._activator is None or not offers_activate(
                    reading, self._activation_run, self.received_ms()):
                raise sprints.Refused(ACTIVATE_NOTHING)
            if self._activating:
                raise sprints.Refused(ACTIVATE_RUNNING)
            if reading.commit != commit:
                raise sprints.Refused(ACTIVATE_MOVED)
            self._activating = True
            root = reading.root
        try:
            try:
                tip = self._activator.tip(root)
            except activation.ReadFailed:
                tip = None
            if tip is None:
                raise sprints.Refused(ACTIVATE_UNREADABLE)
            if tip != commit:
                raise sprints.Refused(ACTIVATE_MOVED)
        except BaseException:
            self._release_activation()
            raise
        try:
            started = self._activator.start(root, commit, self._record_started)
        except Exception as error:
            print(f"console: activation_run_failed {type(error).__name__}: {error}", file=sys.stderr)
            started = activation_run.Outcome(
                commit, False, f"the activation could not run ({type(error).__name__}: {error})",
                activation_run.NEXT_STEP.format(log=self._activation_log()))
        if isinstance(started, activation_run.Outcome):
            try:
                self._finish_activation(root, started)
            finally:
                self._release_activation()
            return
        self._wait_for_activation(started)

    def _record_started(self, run: activation_run.Run) -> None:
        """Persist the run's ownership; the activator calls it before a scope's launch, so no run lacks a record."""
        with self._ingest:
            self._apply(self.log.append([activation_run.started_row(run)]))

    def _release_activation(self) -> None:
        with self._ingest:
            self._activating = False

    def _activation_log(self) -> Path:
        if self._activator is not None:
            return self._activator.log_path
        return Path(self._store).parent / activation_run.LOG_FILE

    def _finish_activation(self, root: str, outcome: activation_run.Outcome) -> None:
        with self._ingest:
            self._apply(self.log.append([activation_run.finished_row(root, outcome)]))

    def _wait_for_activation(self, run: activation_run.Run) -> None:
        with self._ingest:
            if self._stop.is_set():
                return  # close() has read the worker handle; the stopped wait would only return
            self._activate_thread = threading.Thread(
                target=self._await_activation, args=(run,), name=ACTIVATE_THREAD, daemon=True)
            self._activate_thread.start()

    def _await_activation(self, run: activation_run.Run) -> None:
        try:
            outcome = self._activator.wait(run, self._stop)
        except activation_run.Stopped:
            return
        except Exception as error:
            print(f"console: activation_wait_failed {type(error).__name__}: {error}", file=sys.stderr)
            return
        if outcome.ok:
            with self._ingest:
                self._activation_after = self._activation_polls
        self.poll_activation()
        try:
            self._finish_activation(run.root, outcome)
        except Exception as error:
            print(f"console: activation_finish_failed {type(error).__name__}: {error}",
                  file=sys.stderr)
            return
        self._release_activation()

    def _resume_activation(self) -> None:
        """Settle or keep waiting for a run the log still holds as running; see the module docstring."""
        last = self._activation_run
        if last is None or last.state != "running":
            return
        if last.tree is None:
            outcome = activation_run.Outcome(
                last.commit, False, activation_run.UNRECORDED_REASON,
                activation_run.NEXT_STEP.format(log=self._activation_log()))
            self._finish_activation(last.root, outcome)
        elif self._activator is not None:
            with self._ingest:
                self._activating = True
            self._wait_for_activation(activation_run.Run(last.root, last.commit, last.tree))

    def _read_failed(self, project_id: str, error: Exception) -> None:
        print(f"console: tracker_failed {project_id} {type(error).__name__}: {error}", file=sys.stderr)
        with self._ingest:
            if project_id not in self._states:
                return
            previous = self._health.get(project_id)
            appended = self.log.append(health_change(
                self._health, project_id, False, previous.read_at if previous else None))
            self._fold(appended)
            self._publish()

    def _read_succeeded(self, project_id: str, items: list[dict], generation: int,
                        began: str | None = None) -> None:
        with self._ingest:
            if project_id not in self._states:
                return
            items = [self._kept_answered(project_id, i, generation) for i in items]
            self._answered = {k: g for k, g in self._answered.items()
                              if k[0] != project_id or g > generation}
            items, asks = inbox.withhold(project_id, items, self._sprints.values())
            appended = self.log.append([*inbox_changes(self._inbox, project_id, items),
                                        *[(SPRINT_MESSAGED, project_id, row) for row in asks],
                                        *health_change(self._health, project_id, True)])
            self._fold(appended)
            self._health[project_id] = ReadState(True, utc_now(), began)
            self._publish()
            reserved = [row["sprint_id"] for row in asks if self._reserve_nudge(row["sprint_id"])]
        for sprint_id in reserved:
            self._dispatch_nudge(sprint_id)

    def _kept_answered(self, project_id: str, item: dict, generation: int) -> dict:
        """A read that began before the item's answer finished does not undo the answer."""
        if item["answered"] or self._answered.get((project_id, item["key"]), 0) <= generation:
            return item
        record = self._inbox.get((project_id, item["key"]))
        return record.item if record is not None and record.item["answered"] else item

    def poll_adoptions(self) -> None:
        """One read of every adopted pull request still waiting; see the module docstring."""
        if self._forge is None:
            return
        with self._ingest:
            waiting = approve.waiting(self._adoptions)
        for entry in waiting:
            if self._stop.is_set():
                return
            slug = approve.pull_slug(entry["pull_request"])
            if slug is None:
                continue
            number = entry["pull_request"]["number"]
            plan_id = entry["plan_id"]
            with self._ingest:
                mark = self._pull_marks.get(plan_id, 0)
            try:
                reading = self._forge.pull_request_reading(slug, number, cancel=self._stop)
            except approve.Cancelled:
                return
            except Exception as error:
                print(f"console: adoption_poll_failed {plan_id} "
                      f"{type(error).__name__}: {error}", file=sys.stderr)
                continue
            if self._stop.is_set():
                return
            self._record_reading(plan_id, number, reading, mark)
        self.register_merged()

    def _record_reading(self, plan_id: str, number: int, reading: Mapping,
                        mark: int | None = None) -> bool:
        """Append the forge's reading of a pull request when it differs; True when it appended.

        A reading is refused for a plan whose pull request is not that number, is already
        merged, already reads the same, or (when `mark` is given) has recorded another reading
        since the mark was taken: a poll that read before a click merged must not undo it, and a
        read that finished after a newer one was recorded must not replace it (a `merged` reading
        is final and is never refused for that). A reading whose checks could not be read keeps a
        `failing` pull request failing, and still records the head and target it saw.
        """
        unread = reading.get("checks_error")
        if unread is not None:
            print(f"console: adoption_poll_failed {plan_id} "
                  f"{type(unread).__name__}: {unread}", file=sys.stderr)
        with self._ingest:
            found = self._adoptions.get(plan_id)
            if found is None:
                return False
            if (found["step"] == "opened" and found["pull_request"].get("id") is not None
                    and "id" in reading and reading["id"] != found["pull_request"]["id"]):
                return False
            state = reading["state"]
            if unread is not None and found["pull_state"] == "failing":
                state = "failing"
            base = reading.get("base")
            if (found["step"] != "opened"
                    or found["pull_request"]["number"] != number
                    or found["pull_state"] == "merged"
                    or (found["pull_state"], found["pull_head"], found["pull_base"])
                    == (state, reading["head"], base)
                    or (mark is not None and state != "merged"
                        and self._pull_marks.get(plan_id, 0) != mark)):
                return False
            appended = self.log.append(
                [approve.pull_row(plan_id, number, found["pull_request"]["url"],
                                  state, reading["head"], base)])
            self._pull_marks[plan_id] = self._pull_marks.get(plan_id, 0) + 1
            self._fold(appended)
            self._publish()
            return True

    def merge_adoption(self, plan_id: str, number: int, commit: str) -> None:
        """Merge the adoption's pull request at its recorded commit; refusals are `sprints.Refused`."""
        if self._forge is None:
            raise sprints.Refused(approve.MERGE_UNAVAILABLE)
        with self._ingest:
            if self._stop.is_set():
                raise sprints.Refused(register.STOPPING)
            if plan_id in self._merging:
                raise sprints.Refused(approve.MERGING)
            found = self._adoptions.get(plan_id)
            if (found is not None and found["step"] == "opened"
                    and (found["pull_request"]["number"] != number or found["commit"] != commit)):
                raise sprints.Refused(approve.STALE_CARD)
            refusal = approve.merge_refusal(found)
            if refusal is not None:
                raise sprints.Refused(refusal)
            slug = approve.pull_slug(found["pull_request"])
            if slug is None:
                raise sprints.Refused(approve.NO_PULL)
            self._merging.add(plan_id)
        try:
            self._merge_and_record(plan_id, number, commit, slug)
        finally:
            with self._ingest:
                self._merging.discard(plan_id)
                self._runs_done.notify_all()

    def _read_before_merging(self, plan_id: str, number: int, commit: str, slug: str) -> None:
        """Refuse unless the forge shows, now, a ready pull request at `commit` and the recorded base.

        The forge's merge call pins only the head, so a pull request retargeted since the page
        polled would land the same commit on the new branch; this read is the check that the
        target is still the recorded one. What it read is recorded like a poll's reading.
        """
        with self._ingest:
            mark = self._pull_marks.get(plan_id, 0)
        try:
            reading = self._forge.pull_request_reading(slug, number, cancel=self._stop)
        except approve.Cancelled:
            raise sprints.Refused(register.STOPPING) from None
        except Exception as error:
            print(f"console: adoption_poll_failed {plan_id} {type(error).__name__}: {error}",
                  file=sys.stderr)
            raise sprints.Refused(approve.merge_failure(error)) from None
        self._record_reading(plan_id, number, reading, mark)
        with self._ingest:
            found = self._adoptions.get(plan_id)
            if found is None or found["step"] != "opened":
                refusal = approve.NO_PULL
            elif self._other_pull_request(found, reading):
                refusal = approve.FOUND
            else:
                refusal = approve.merge_refusal(found)
                if refusal is None and (found["pull_state"], found["pull_head"],
                                        found["pull_base"]) != (
                        reading["state"], reading["head"], reading["base"]):
                    refusal = approve.STALE_CARD
            merged = found is not None and found["pull_state"] == "merged"
        if merged:
            self._dispatch_registration()
        if refusal is not None:
            raise sprints.Refused(refusal)

    @staticmethod
    def _other_pull_request(found: Mapping, reading: Mapping) -> bool:
        """Whether the forge's reading names another pull request than the one recorded (a reused name and number)."""
        recorded = found["pull_request"].get("id")
        return recorded is not None and reading["id"] != recorded

    def _merge_and_record(self, plan_id: str, number: int, commit: str, slug: str) -> None:
        self._read_before_merging(plan_id, number, commit, slug)
        try:
            self._forge.merge_pull_request(slug, number, commit, cancel=self._stop)
        except approve.Cancelled:
            raise sprints.Refused(register.STOPPING) from None
        except Exception as error:
            self._confirm_merged(plan_id, number, commit, slug, error)
        else:
            self._record_reading(plan_id, number, {"state": "merged", "head": commit})
        self._dispatch_registration()
        print(f"console: adoption_merge_ended {plan_id} merged", file=sys.stderr)

    def _confirm_merged(self, plan_id: str, number: int, commit: str, slug: str,
                        error: Exception) -> None:
        """After a failed merge call, return only when the forge shows it merged at `commit`.

        Anything else raises `sprints.Refused` with what the forge showed; the head recorded is
        the one read, never the one requested.
        """
        record = {"plan_id": plan_id, "number": number, "exception": type(error).__name__}
        if isinstance(error, ForgeError):
            record.update({"code": error.code, "detail": error.detail,
                           "transient": error.transient})
        else:
            record["detail"] = str(error)
        print(f"console: adoption_merge_error {json.dumps(record, sort_keys=True)}",
              file=sys.stderr)
        if not isinstance(error, ForgeError):
            traceback.print_exception(error, file=sys.stderr)
        with self._ingest:
            mark = self._pull_marks.get(plan_id, 0)
        try:
            reading = self._forge.pull_request_reading(slug, number, cancel=self._stop)
        except approve.Cancelled:
            raise sprints.Refused(register.STOPPING) from None
        except Exception as again:
            print(f"console: adoption_poll_failed {plan_id} {type(again).__name__}: {again}",
                  file=sys.stderr)
            raise sprints.Refused(approve.merge_failure(error)) from None
        self._record_reading(plan_id, number, reading, mark)
        with self._ingest:
            found = self._adoptions.get(plan_id)
            if found is not None and found["step"] == "opened" and self._other_pull_request(
                    found, reading):
                raise sprints.Refused(approve.merge_failure(error))
            targeted = None if found is None else found["base"]
        if reading["state"] == "merged":
            if reading["head"] == commit and reading["base"] == targeted:
                return
            self._dispatch_registration()
            if reading["head"] is None or reading["base"] is None:
                raise sprints.Refused(approve.merge_failure(error))
            raise sprints.Refused(approve.MERGED_ELSEWHERE if reading["head"] != commit
                                  else approve.MERGED_ELSEWHERE_BASE)
        with self._ingest:
            refusal = approve.merge_refusal(self._adoptions.get(plan_id))
        raise sprints.Refused(refusal if refusal is not None else approve.merge_failure(error))

    def _dispatch_registration(self) -> None:
        """Register what the forge merged, on the approval worker, unless the console is stopping."""
        if self._stop.is_set():
            return
        try:
            self._approval_dispatch(self.register_merged)
        except Exception as error:
            print(f"console: adoption_register_dispatch_failed {type(error).__name__}: {error}",
                  file=sys.stderr)

    def register_merged(self) -> None:
        """One round of merged registrations; see the module docstring."""
        if self._adopter is None:
            return
        with self._ingest:
            plans = [found["plan_id"] for found in approve.enrolling(self._adoptions)
                     if found["plan_id"] not in self._enrolling]
        for plan_id in plans:
            if self._stop.is_set():
                return
            with self._ingest:
                found = self._adoptions.get(plan_id)
                if (self._closed or plan_id in self._enrolling or found is None
                        or not any(one["plan_id"] == plan_id
                                   for one in approve.enrolling(self._adoptions))):
                    continue
                entry = dict(found)
                self._enrolling.add(plan_id)
                self._publish()
            try:
                self._register_adoption(entry, retry=False)
            finally:
                with self._ingest:
                    self._enrolling.discard(plan_id)
                    if not self._closed:
                        self._publish()

    @staticmethod
    def _log_register_error(record: dict) -> None:
        print(f"console: adoption_register_error {json.dumps(record, sort_keys=True)}",
              file=sys.stderr)

    def _register_adoption(self, entry: dict, *, retry: bool) -> None:
        """Run the registration of one merged adoption, append its outcome, list the project."""
        root, plan_id = entry["root"], entry["plan_id"]
        where = {"stage": "register", "root": root, "plan_id": plan_id}
        try:
            report = self._adopter.register(
                root, cancel=self._stop, integration_branch=entry["base"], plan_id=plan_id)
        except register.RunFailed as failure:
            if self._stop.is_set():
                return
            self._log_register_error({**where, "failure": failure.kind,
                                      "cause": repr(failure.__cause__)})
            outcome = approve.run_outcome(root, failure.kind)
        except Exception as error:
            self._log_register_error({**where, "exception": type(error).__name__,
                                      "detail": str(error)})
            traceback.print_exception(error, file=sys.stderr)
            outcome = approve.run_outcome(root, type(error).__name__)
        else:
            project_id = report.get("project_id") if isinstance(report, Mapping) else None
            if not (isinstance(report, Mapping) and report.get("registered") is True
                    and isinstance(project_id, str) and project_id != ""):
                try:
                    json.dumps(report)
                    whole = report
                except (TypeError, ValueError):
                    whole = repr(report)
                self._log_register_error({**where, "report": whole})
            outcome = approve.registration_outcome(root, report)
        appended = False
        with self._ingest:
            if not self._closed:
                folded = self._adoptions.get(plan_id)
                current = folded.get("registration") if folded is not None else None
                same = (current is not None
                        and (current["result"], current["reason"])
                        == (outcome["result"], outcome["reason"]))
                if retry or not same:
                    row = approve.registration_row({
                        "plan_id": plan_id, "number": entry["pull_request"]["number"], **outcome})
                    self._fold(self.log.append([row]))
                    appended = True
                self._publish()
            listed = outcome["result"] == "registered" and not self._closed
        if listed:
            self.refresh()
        print(f"console: adoption_register_ended {plan_id} {outcome['result']}"
              f"{'' if appended else ' unchanged'}", file=sys.stderr)

    def retry_registration(self, plan_id: str) -> None:
        """Run a refused registration again on a tracked worker; refusals are `sprints.Refused`."""
        if self._adopter is None:
            raise sprints.Refused(register.UNAVAILABLE)
        with self._ingest:
            if self._stop.is_set():
                raise sprints.Refused(register.STOPPING)
            found = self._adoptions.get(plan_id)
            if plan_id in self._enrolling:
                name = register.name_of(found["root"]) if found is not None else plan_id
                raise sprints.Refused(register.running(name))
            if (found is None or found["step"] != "opened" or found["pull_state"] != "merged"
                    or found.get("registration") is None
                    or found["registration"]["result"] != "refused"):
                raise sprints.Refused(approve.NOT_REFUSED)
            entry = dict(found)
            self._enrolling.add(plan_id)
            self._publish()
        try:
            self._approval_dispatch(lambda: self._retry_job(entry))
        except BaseException:
            with self._ingest:
                self._enrolling.discard(plan_id)
                self._publish()
            raise

    def _retry_job(self, entry: dict) -> None:
        try:
            self._register_adoption(entry, retry=True)
        except Exception as error:
            print(f"console: adoption_register_failed {type(error).__name__}", file=sys.stderr)
        finally:
            with self._ingest:
                self._enrolling.discard(entry["plan_id"])
                if not self._closed:
                    self._publish()

    def _adopt(self) -> None:
        while True:
            try:
                with self._outside("adoption"):
                    self.poll_adoptions()
            except Exception as error:
                print(f"console: adoption_poll_loop_failed {type(error).__name__}: {error}",
                      file=sys.stderr)
            if self._stop.wait(self._adoption_seconds):
                return

    def poll_movement(self) -> None:
        """One read of the movement of every project with a running sprint; see the module docstring."""
        with self._ingest:
            running = {sprint.project_id for sprint in self._sprints.values()
                       if sprints.ended_at(sprint) is None}
            roots = {project_id: state.root for project_id, state in self._states.items()
                     if project_id in running}
            belonging = {project_id: sprint_sessions_of(
                project_id, self._sprints.values(), self._sessions.values(), self._deliveries,
                self._states) for project_id in roots}
            nudged = {project_id: sprint_nudge_replies(
                project_id, self._sprints.values(), self._sessions.values(), self._states)
                for project_id in roots}
            absent = {project_id: sprint_absent_managers(
                project_id, self._sprints.values(), belonging[project_id]) for project_id in roots}
            dropped = [project_id for project_id in self._movement if project_id not in roots]
            for project_id in dropped:
                del self._movement[project_id]
            if dropped and not self._closed:
                self._publish(cause="poll_movement")
        registry = None
        for project_id, root in sorted(roots.items()):
            if self._stop.is_set():
                return
            pattern = self._branch_pattern(root)
            try:
                local = self._local_reader(root, pattern)
            except Exception as error:
                print(f"console: movement_local_failed {project_id} {type(error).__name__}: {error}",
                      file=sys.stderr)
                local = movement.LocalReading((), False, failed=True)
            belong = belonging[project_id]
            if belong or absent[project_id]:
                try:
                    if belong and registry is None:
                        registry = sessions.read_session_registry(self._session_dirs())
                    targets = movement.session_targets(
                        belong, absent[project_id], nudged[project_id], registry or {})
                    at = int(self._clock() * 1000)
                    readings = self._session_reader(self._projects_dirs(), targets)
                    local = dataclasses.replace(local, sessions=tuple(readings), sessions_ms=at)
                except Exception as error:
                    print(f"console: movement_sessions_failed {project_id} "
                          f"{type(error).__name__}: {error}", file=sys.stderr)
                    local = dataclasses.replace(local, failed=True)
            slug = self._slug_of(root) if self._pull_reader is not None else None
            ended, pulls = (False, None) if slug is None else self._forge_read(
                project_id, "movement_read_failed",
                lambda: self._pull_reader(slug, pattern, cancelled=self._stop.is_set))
            if ended or self._stop.is_set():
                return
            key = f"release {project_id}"
            if local.invalid:
                self._warn_once(key, f"console: movement_release_invalid {project_id} "
                                     f"{' '.join(local.invalid)}")
            else:
                self._unreadable.discard(key)
            with self._ingest:
                if project_id not in self._states or self._closed:
                    continue
                live, locking = self._live_issues(project_id)
                self._movement[project_id] = movement.merged(
                    self._movement.get(project_id), pulls, int(self._clock() * 1000), local,
                    locking=locking, live=live, failed=slug is not None and pulls is None)
                self._publish(cause="poll_movement")
            self._note_settled(movement=project_id)  # a failed local, session or pull read is stored as `failed`: the project is read, Unable to confirm on Home
        self._note_settled()  # a pass over no project with a running sprint reads them all

    def poll_suite_time(self) -> None:
        """One local read of the suite time of every registered project; see the module docstring."""
        if self._suite_time_reader is None:
            return
        with self._ingest:
            roots = {project_id: state.root for project_id, state in self._states.items()}
        for project_id, root in sorted(roots.items()):
            if self._stop.is_set():
                return
            try:
                reading = self._suite_time_reader(root, self._clock())
                failed = False
            except Exception as error:
                print(f"console: suite_time_read_failed {project_id} {type(error).__name__}: {error}",
                      file=sys.stderr)
                reading, failed = None, True
            with self._ingest:
                if project_id not in self._states or self._closed:
                    continue
                if failed or self._suite_time.get(project_id) == reading:
                    continue
                if reading is None:
                    del self._suite_time[project_id]
                else:
                    self._suite_time[project_id] = reading
                self._publish(cause="poll_suite_time")
        with self._ingest:
            dropped = [project_id for project_id in self._suite_time if project_id not in roots]
            for project_id in dropped:
                del self._suite_time[project_id]
            if dropped and not self._closed:
                self._publish(cause="poll_suite_time")

    def _forge_read(self, project_id: str, line: str, read: Callable[[], object]) -> tuple[bool, object]:
        """`read()` with retries: (True, None) when the poll ended, (False, None) on a failure, else (False, answer)."""
        try:
            return False, answer.with_retries(read, clock=self._monotonic, sleep=self._write_sleep)
        except Exception as error:
            if (isinstance(error, ForgeError) and error.code == "cancelled") or self._stop.is_set():
                return True, None
            print(f"console: {line} {project_id} {type(error).__name__}: {error}", file=sys.stderr)
            return False, None

    def poll_titles(self) -> None:
        """One read of the issue titles of every project with a running sprint; see the module docstring."""
        if self._title_reader is None:
            return
        with self._ingest:
            plan = movement.titles_plan(self._sprints.values(), self._states, self._titles, self._titles_asked)
            for table in (self._titles, self._titles_asked, self._issue_repos):
                for project_id in table.keys() - plan.keys():
                    del table[project_id]
            roots = {project_id: self._states[project_id].root for project_id in plan}
        for project_id, (batch, asked) in sorted(plan.items()):
            if self._stop.is_set():
                return
            slug = self._slug_of(roots[project_id]) if batch else None
            if slug is None:
                continue
            with self._ingest:
                self._issue_repos[project_id] = slug
            ended, found = self._forge_read(
                project_id, "titles_read_failed",
                lambda: self._title_reader(slug, batch, cancelled=self._stop.is_set))
            if ended:
                return
            with self._ingest:
                if project_id in self._states and not self._closed:
                    if found:
                        self._titles.setdefault(project_id, {}).update(found)
                    self._titles_asked[project_id] = asked
                    self._publish(cause="poll_titles")

    def poll_issue_states(self) -> None:
        """One read of the states of the issues of the shown stopped runs; see the module docstring."""
        if self._state_reader is None:
            return
        with self._ingest:
            wanted = self._stopped_trackers()
            asked_stops = self._awaited_stops()  # the stops a read finished from here on may clear
            changed = False
            for project_id in list(self._closed_issues):
                current = wanted.get(project_id, {})
                kept = {n: read for n, read in self._closed_issues[project_id].items() if current.get(n) == read[0]}
                if kept != self._closed_issues[project_id]:
                    changed = True
                    if kept:
                        self._closed_issues[project_id] = kept
                    else:
                        del self._closed_issues[project_id]
            for key in [key for key in self._states_cursor if key[0] not in wanted]:
                del self._states_cursor[key]
            for project_id in self._states_turn.keys() - wanted.keys():
                del self._states_turn[project_id]
            if changed and not self._closed:
                self._publish(cause="poll_issue_states")
        for project_id, trackers in sorted(wanted.items()):
            if self._stop.is_set():
                return
            by_slug: dict[str, list[int]] = {}
            for number, slug in trackers.items():
                by_slug.setdefault(slug, []).append(number)
            slugs = sorted(by_slug)
            after = self._states_turn.get(project_id)
            # one tracker a poll: the limit is the project's
            slug = next((s for s in slugs if after is None or s > after), slugs[0])
            asked = movement.askable(by_slug[slug])
            batch, cursor = movement.states_batch(asked, self._states_cursor.get((project_id, slug), 0))
            ended, found = self._forge_read(
                project_id, "issue_states_read_failed",
                lambda: self._state_reader(slug, batch, cancelled=self._stop.is_set))
            if ended:
                return
            reserved: list[str] = []
            with self._ingest:
                if project_id in self._states and not self._closed and not self._stop.is_set():
                    self._states_turn[project_id] = slug  # a failed batch is not asked again at once
                    self._states_cursor[(project_id, slug)] = cursor
                    if found is None:
                        continue
                    self._stops_read_open.update(
                        key for key, (project, issue, tracker) in asked_stops.items()
                        if project == project_id and tracker == slug and found.get(issue) is False)
                    # the trackers as they are now, not as they were asked
                    current = self._stopped_trackers().get(project_id, {})
                    kept = {n: read for n, read in self._closed_issues.get(project_id, {}).items()
                            if current.get(n) == read[0] and not (read[0] == slug and n in batch)}
                    kept.update({n: (slug, closed) for n, closed in found.items() if current.get(n) == slug})
                    if self._closed_issues.get(project_id, {}) != kept:
                        if kept:
                            self._closed_issues[project_id] = kept
                        else:
                            self._closed_issues.pop(project_id, None)
                        self._publish(cause="poll_issue_states")
                    reserved = self._post_stops()
            for sprint_id in reserved:
                self._dispatch_nudge(sprint_id)

    def _awaited_stops(self) -> dict[str, tuple[str, int, str | None]]:
        """Under the ingest lock: the stop key of each shown awaited stop of a registered project, mapped to its
        project, issue and the tracker slug its run recorded (None when unreadable)."""
        now_ms = int(self._clock() * 1000)
        return {engine_runs.stop_key(state, self._engine_roots.get(state.run, ())):
                (state.project, state.issue, movement.tracker_slug(state.tracker))
                for state in self._engine_states
                if state.project in self._states and engine_runs.engine_entry(state, now_ms) is not None
                and engine_runs.stop_awaited(state)}

    def _stopped_trackers(self) -> dict[str, dict[int, str]]:
        """Under the ingest lock: per registered project, each issue whose shown run is stopped, mapped to the tracker
        slug its run recorded; an issue whose tracker cannot be read from here is absent."""
        lines = engine_runs.project_lines(self._engine_states, int(self._clock() * 1000))
        recorded = {state.run: state.tracker for state in self._engine_states}
        found: dict[str, dict[int, str]] = {}
        for project_id, entries in lines.items():
            if project_id not in self._states:
                continue
            trackers: dict[int, str] = {}
            for entry in entries:
                if entry["reading"] == "stopped":
                    slug = movement.tracker_slug(recorded.get(entry["run_id"]))
                    if slug is not None:
                        trackers[entry["issue"]] = slug
            if trackers:
                found[project_id] = trackers
        return found

    def _closed_numbers(self) -> dict[str, frozenset[int]]:
        """Under the ingest lock: per project, the issues read closed in the tracker their stopped run still names."""
        current = self._stopped_trackers() if self._closed_issues else {}
        return {project_id: frozenset(n for n, (slug, closed) in read.items()
                                      if closed and current.get(project_id, {}).get(n) == slug)
                for project_id, read in self._closed_issues.items()}

    def _live_issues(self, project_id: str) -> tuple[frozenset[int], frozenset[int]]:
        """Under the ingest lock: the issues of the runs in sessions not ended, and those of them sitting in a lock step."""
        sids = {sid for sid, session in self._sessions.items()
                if session.state != sessions.ENDED and session.repo is not None
                and project_for(session.repo, self._states) == project_id}
        stages = [stage for (sid, _), state in self._deliveries.items() if sid in sids
                  for stage in state.issues]
        return (frozenset(stage.issue for stage in stages),
                frozenset(stage.issue for stage in stages if stage.locking))

    def _move(self) -> None:
        while True:
            try:
                with self._outside("movement"):
                    if self._pull_reader is not None:
                        self.poll_movement()
                    self.poll_titles()
                    self.poll_issue_states()
            except Exception as error:
                print(f"console: movement_poll_failed {type(error).__name__}: {error}", file=sys.stderr)
            if self._stop.wait(self._movement_seconds):
                return

    def _suite_times(self) -> None:
        while True:
            try:
                with self._outside("suite_time"):
                    self.poll_suite_time()
            except Exception as error:
                print(f"console: suite_time_poll_failed {type(error).__name__}: {error}", file=sys.stderr)
            if self._stop.wait(self._suite_time_seconds):
                return

    def _track(self) -> None:
        while True:
            try:
                with self._outside("tracker"):
                    self.poll_tracker()
            except Exception as error:
                print(f"console: tracker_poll_failed {type(error).__name__}: {error}", file=sys.stderr)
            if self._stop.wait(self._tracker_seconds):
                return

    def _serve_loop(self) -> None:
        while True:
            with self._outside("serve"):
                self.poll_serve()
            if self._stop.wait(self._serve_seconds):
                return

    def _activate(self) -> None:
        while True:
            try:
                with self._outside("activation"):
                    self.poll_activation()
            except Exception as error:
                print(f"console: activation_poll_failed {type(error).__name__}: {error}",
                      file=sys.stderr)
            if self._stop.wait(self._activation_seconds):
                return

    def _watch(self) -> None:
        while not self._stop.wait(self._poll_seconds):
            with self._outside("watch"):
                current = register.signature(self.registry)
                if current == self._signature:
                    continue
                try:
                    self.refresh()
                except Exception as error:
                    print(f"console: refresh_failed {type(error).__name__}: {error}", file=sys.stderr)
                else:
                    self._signature = current

    def _settle_looks(self) -> None:
        """Mark each approval a stopped console left posting as failed, so it shows Retry."""
        with self._ingest:
            rows = [(LOOK_RECORDED, sprint.project_id, {
                        "sprint_id": sprint.sprint_id, "round": question.round_id,
                        "index": question.index, "outcome": sprints.LOOK_FAILED,
                        "message": question.look_message, "reason": answer.LOOK_INTERRUPTED})
                    for sprint in self._sprints.values() for question in sprints.pending_looks(sprint)
                    if question.look_state == sprints.LOOK_POSTING]
            if rows:
                self._apply(self.log.append(rows))

    def start(self) -> None:
        self._settle_looks()
        self._resume_activation()
        self._watcher = threading.Thread(target=self._watch, name=WATCH_THREAD, daemon=True)
        self._watcher.start()
        self._session_poller = threading.Thread(
            target=self._poll_loop, name=SESSION_THREAD, daemon=True)
        self._session_poller.start()
        self._presence_poller = threading.Thread(
            target=self._presence_loop, name=PRESENCE_THREAD, daemon=True)
        self._presence_poller.start()
        if self._tracker is not None:
            self._tracker_thread = threading.Thread(
                target=self._track, name=TRACKER_THREAD, daemon=True)
            self._tracker_thread.start()
        if self._activation_reader is not None:
            self._activation_thread = threading.Thread(
                target=self._activate, name=ACTIVATION_THREAD, daemon=True)
            self._activation_thread.start()
        if self._forge is not None:
            self._adoption_thread = threading.Thread(
                target=self._adopt, name=ADOPTION_THREAD, daemon=True)
            self._adoption_thread.start()
        if self._pull_reader is not None or self._title_reader is not None or self._state_reader is not None:
            self._movement_thread = threading.Thread(
                target=self._move, name=MOVEMENT_THREAD, daemon=True)
            self._movement_thread.start()
        if self._suite_time_reader is not None:
            self._suite_time_thread = threading.Thread(
                target=self._suite_times, name=SUITE_TIME_THREAD, daemon=True)
            self._suite_time_thread.start()
        self._retention_thread = threading.Thread(
            target=self._retain_loop, name=RETENTION_THREAD, daemon=True)
        self._retention_thread.start()
        self._digest_thread = threading.Thread(
            target=self._expire_loop, name=DIGEST_THREAD, daemon=True)
        self._digest_thread.start()
        self._spend_thread = threading.Thread(
            target=self._spend_loop, name=SPEND_THREAD, daemon=True)
        self._spend_thread.start()
        if self._prober is not None or self._signin_reader is not None:
            self._probe_thread = threading.Thread(
                target=self._probe_loop, name=PROBE_LOOP_THREAD, daemon=True)
            self._probe_thread.start()
        if self._signin_runs is not None:
            self._signin_thread = threading.Thread(
                target=self._signin_loop, name=SIGNIN_THREAD, daemon=True)
            self._signin_thread.start()
        if self._trust_at_start:
            self._trust_start_thread = threading.Thread(
                target=self._grant_at_start, name=TRUST_START_THREAD, daemon=True)
            self._trust_start_thread.start()
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": SERVE_POLL_SECONDS},
            name="console-http", daemon=True)
        self._thread.start()
        if self._guest_server is not None:
            self._guest_thread = threading.Thread(
                target=self._guest_server.serve_forever, kwargs={"poll_interval": SERVE_POLL_SECONDS},
                name="console-guest-http", daemon=True)
            self._guest_thread.start()
        if self._serve_reader is not None or self._status_reader is not None:
            self._serve_thread = threading.Thread(
                target=self._serve_loop, name=SERVE_THREAD, daemon=True)
            self._serve_thread.start()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._stop.set()  # both before the start line's I/O: a worker the stop wakes must find the close begun
        self._start.write("closed", self.process_cpu_clock, self.cpu_meter.first)
        with self._published:
            self._closing = True
            self._published.notify_all()
        with self._ingest:  # a worker registers under this lock and not once the stop is set
            activate = self._activate_thread
        if self._spend_thread is not None:
            self._spend_thread.join(SPEND_CLOSE_SECONDS)  # a read in a file may outlive the stop; close goes on without it
            if self._spend_thread.is_alive():
                print(f"console: spend_read_unstopped {SPEND_CLOSE_SECONDS}", file=sys.stderr)
        if self._spend_lock.acquire(blocking=False):  # no read runs: the record's connection closes with the service (#2619)
            try:
                self._spend.close()
            finally:
                self._spend_lock.release()
        for thread in (
            self._watcher, self._session_poller, self._presence_poller, self._tracker_thread, self._activation_thread, activate,
            self._adoption_thread, self._movement_thread, self._suite_time_thread, self._retention_thread, self._digest_thread,
            self._serve_thread, self._probe_thread, self._signin_thread,
            self._trust_start_thread,
        ):
            if thread is not None:
                thread.join()
        self._start.join()
        if self._signin_runs is not None:
            self._signin_runs.close()
        with self._ingest:
            workers = list(self._probe_workers)
        for worker in workers:
            worker.join()
        with self._ingest:
            while self._registering is not None or self._enrolling or self._merging:
                self._runs_done.wait(DRAIN_POLL_SECONDS)
            workers = list(self._approval_workers)
        for worker in workers:
            worker.join()
        self.settle_guest_readings()
        with self._ingest:
            while self._project_questions_open:
                self._project_questions_done.wait()
            workers = list(self._project_question_workers)
        for worker in workers:
            worker.join()
        # Both shutdown requests go out before either wait, so close pays one poll, not one per server.
        stoppers = []
        for server, thread in ((self._server, self._thread), (self._guest_server, self._guest_thread)):
            if thread is None:
                continue
            stopper = threading.Thread(target=server.shutdown, daemon=True)
            try:
                stopper.start()
            except RuntimeError:
                server.shutdown()  # no thread to start: stop it here, then finish the cleanup below
            else:
                stoppers.append(stopper)
        for stopper in stoppers:
            stopper.join()
        self._server.server_close()
        if self._guest_server is not None:
            self._guest_server.server_close()
        manager.reap_stops()
        with self._rebuild_start:  # no rebuild thread starts once the stop is set and this is taken
            rebuilder = self._rebuild_thread
        if rebuilder is not None:
            rebuilder.join()  # it drains every stale mark before it ends
        with self._ingest:
            while self._grants_running:
                self._grants_done.wait()
            self.log.close()
