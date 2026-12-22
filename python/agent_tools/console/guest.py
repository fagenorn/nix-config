"""The guest door's policy (#1237): the access list, admission, scoping, the owner-port rule and the probe.

A guest is a listed colleague who reaches the console through Tailscale Serve, which proxies to the
console's guest socket (ADR-console-066, ADR-console-077). This module holds the pure rules only; `service.py` documents the
routes and applies them. It uses the standard library alone.

The access list is kept in the event log as three kinds (`event_log` records them and keeps the
newest rows in force through the retention pass): `sharing.tailnet` (`{"shared"}`: the switch, true
for on and false for off; a legacy `{"tailnet": <valid name>}` row still folds to on and the name it
carries is never used), `sharing.colleague` (`{"login", "projects"}`: the login's whole project
list) and `sharing.removed` (`{"login"}`). `access_list` folds rows in sequence order on top of a
previous `Access(shared, colleagues)` and never mutates it. A switch row with a `shared` member is
on only when that member is exactly `True`; a row without one is on only when its `tailnet` is a
valid name; a payload that is not an object is off. A colleague row whose login is not already in
normal form (lowercase) or whose projects are not a non-empty list of non-empty strings removes
that login (fail closed); a row whose login is not a string is ignored.

The owner's own login (issue 2903) is a fourth kind, `sharing.owner` (`{"login": <login in normal form> | null}`), kept beside
the list: `Access(shared, colleagues, owner)` carries `owner`, the login or None. A later row replaces an earlier one; a
null login clears it, and a row whose payload is not an object or whose login is neither a string in normal form nor null
folds to None (fail closed). `parse_owner` reads the owner's write body as the strict object `{"login": <email-style login> | null}`
(the login in its normal form; `ValueError` on any other body). `owner_of(access, logins)` is true only for exactly one login header
(`LOGIN_HEADER`) that is byte-equal to `access.owner`: no case folding, trimming or normalisation, so a login that differs by
case, by a trailing dot, by padding or by a look-alike character (a Cyrillic letter, a fullwidth `@`, a Kelvin sign) is not the
owner's, and two headers are never the owner's even when both carry it; with no owner login set nobody is the owner.

The tailnet name the door admits is never configured and never stored: it is read from this host's
Tailscale client (ADR-console-078). `self_name(status)` takes the parsed `tailscale status
--json` and returns `Self.DNSName` with exactly one trailing dot removed and lowercased, only when
the raw string is ASCII (checked before any case change, because `str.lower` maps U+212A to an
ASCII `k`) and the result is exactly `<host>.<tailnet>.ts.net`, two labels before `.ts.net` and no
more (a name with an extra label admits nothing); every other shape is None.
The owner's access-list writes (#1237) are three page writes, `POST /api/share-tailnet`, `POST
/api/share-colleague` and `POST /api/share-remove` (`SHARE_TAILNET_PATH`, `SHARE_COLLEAGUE_PATH`,
`SHARE_REMOVE_PATH`), each behind the `_page_write` guard and then `_json_body(MAX_SHARE_BYTES)`
(4096; 411, 415, 411, 413 as every JSON page write). Their bodies are the exactly-keyed objects
`guest.parse_sharing` (`{"shared": true|false}`), `guest.parse_colleague`
(`{"login", "projects"}`) and `guest.parse_removal` (`{"login"}`) read; a body they refuse is `400`
`bad sharing`, `bad colleague` or `bad removal`. A write refused on its merits (`guest.Refused`:
a project that is not registered, a login that is not listed) is one stderr line `console:
share_refused <reason>` and `409` with the reason; any other failure is `console: share_failed
<Type>: <message>` and `500` `share failed`; no stderr line carries a login or a tailnet name.
Success appends one row under the console's ingest lock, applies it and answers an empty `204`:
`ConsoleService.set_sharing` a `sharing.tailnet` row (`{"shared"}`), `set_colleague` a `sharing.colleague` row
that replaces the login's whole project list, `remove_colleague` a `sharing.removed` row. A
refusal appends nothing and publishes nothing. A fourth page write, `POST /api/share-owner` (`SHARE_OWNER_PATH`, issue 2903),
sets the owner login: its body is `guest.parse_owner`'s (`400` `bad owner`), `ConsoleService.set_owner_login` appends one
`sharing.owner` row, and, being in `PAGE_WRITES` and not `GUEST_WRITES`, it is the owner's alone and the guest socket refuses it. Each write publishes, and the guest stream
re-admits on every publish, so a removed colleague's open stream and a switched-off one's end before any further frame
(a moved or gone name ends one on the Serve thread's publish), and the next guest request is `403`.

`status_reader(path)` is the reader of that status: a callable that runs the client at `path` as
`status --json` (no shell, no other argument, `SERVE_TIMEOUT_SECONDS`) and returns the parsed JSON,
or None on a nonzero exit, output that is not JSON, an `OSError` or a timeout; it never raises. The
name is kept in memory only, never in the log and never printed. The same status gives this host's own
addresses (ADR-console-079): `own_addresses(status)` is the set of `Self.TailscaleIPs` addresses, an
IPv4-mapped IPv6 address as its IPv4 address, and is empty unless that member is a non-empty list of
strings that all parse as addresses without a zone; they are kept in memory only, never in the log, the
reading, a view or stderr. `Policy(access, name, addresses)` is one immutable snapshot of the switch,
the list, the read name and the own addresses (`NO_POLICY` is off with no name and no address; a change
of addresses alone revokes nothing and changes no admission, but the service drops the reading and the
`other_device_seen` flag judged under the old ones); a request is judged by one policy.
`Snapshot(policy, views, pictures, revoked)` carries with that policy
the colleagues' scoped views, their picture ids and `revoked`, a count the service raises each time
the read name changes or sharing goes off, so a request is answered from the one snapshot that
admitted it and an open stream can tell a revocation that came and went while it was blocked.

`admit(access, name, hosts, forwarded_hosts, logins)` returns `(login, None)` for an admitted request
and `(None, text)` for a refused one (ADR-console-077, ADR-console-078). The checks run in this
order: sharing is off (`SHARING_OFF_TEXT`); the name is unread (`NAME_UNREAD_TEXT`); the request
carries exactly one `Host` that, lowercased, is `LOCAL_HOST` (`localhost`, no port) and exactly one
`X-Forwarded-Host` (`FORWARDED_HOST_HEADER`) that, lowercased, is the read name exactly, with no port
form (`HOST_TEXT`); it carries exactly one login header (`LOGIN_HEADER`) whose normal form is a
listed colleague (`NOT_SHARED_TEXT`). Every admitted request is an owner's (issue 2908, ADR-console-156): `owner_login` names the login it holds the
role under (the owner login byte for byte, or a listed colleague's normal form) and `admit` returns `(OWNER_ROLE, None)`
(`OWNER_ROLE` is `owner`, never a login, which holds an `@`); the door refuses an owner no page write. No text names a project or echoes a login or a host. Each text
is answered as `403 text/plain` with a trailing newline.

The guest door is a Unix socket (ADR-console-077). `door_refusal(folder, sock, owner_uid)` takes the
`os.lstat` of the socket's folder and of the socket (None when absent) and returns None only when the
folder is a directory and the socket a socket, both the owner's, the folder with no mode bit outside
`FOLDER_MODE` (0700) and the socket none outside `SOCKET_MODE` (0600); a narrower mode is not wider,
and an execute bit on the socket, setuid, setgid or sticky is. Anything else is `DOOR_WIDER`. It
reads the two stat results only. On macOS an ACL is kept beside the mode bits and can grant another
account a folder whose mode is 0700, so `acl_grants(path)` (`acl_reader_for(sys.platform)`; None
elsewhere, where the group bits already hold an ACL's mask) is True when the path itself, never what
a symlink names, carries an allow entry; a deny-only ACL grants nothing. It raises `OSError` when the
ACL cannot be read, which the service treats as a grant.

The owner's port refuses a request that carries any header whose name, lowercased, starts with
`tailscale-` or is `x-forwarded-for` (`owner_port_refusal`, `OWNER_PORT_TEXT`): a request through
Serve must never reach the owner's port, and a forged header gains a local process nothing.

`whoami` is the probe's answer (`PROBE_HEADER` carries a forged login the probe sends to learn
whether Serve strips it): the `Host` and the forwarded host it saw (each only when exactly one
arrived), how many of each arrived, and counts and flags only for the logins, never their values.

A guest sees a scoped copy of the owner's view (`scoped`, `scrub`). The scoped view carries the guest's own `home` (issue 2894, ADR-console-152): `scoped` sets `viewer` to the `login` given (none without one, so no `home`), and `view.derive_view` builds `home` from the scoped data by the code the owner's uses, told the reader is that login, so his `home` holds his own projects, the cards addressed to him and his own conversations. `scoped(inputs, projects, own_sprints, login)`
takes the keyword inputs of `view.derive_view` and a guest's project ids and returns inputs that
hold only those projects: `states`, `records`, `health`, `movement`, `owner_notices`, `suite_time`, `issue_repos`, `sprints` and
`pending` keep the members of a listed project; `sessions` keep only those whose repository is a
kept project's root (so no unmanaged entry, no other repository); `deliveries` keep only those of a
kept session; `prompted_sprints` (the ids of sprints with an open permission card, never the card) keeps
the ids of a kept sprint, so a guest's view raises no held-sprint card for a sprint the owner already has a
card for; `gone_sprints` (the ids of sprints whose manager reads as gone, #2445) keeps the ids of a kept sprint, so a guest's sprint row reads gone too; `engine_runs` keeps the runs of a listed project and `closed_issues` (the issues the tracker reads closed, which a stopped run's sprint also reads) those of a listed project, `steps` (a sprint id to the step its manager is in the middle of, #2657) those of a kept sprint, and `engine_lines` is reset so a guest
sees no engine run line while its sprint reads their movement, and `past_records` (the owner's gone check records a lane keeps, #1795) is reset so a guest's view has no lane, and `unmoved` (the sprints whose listed manager the console cannot move, #2418) is reset like `room`, as is `no_room` (#2445). `PASSED_INPUTS` pass as given and every `OWNER_ONLY_INPUTS` key is reset to its listed
empty value whether or not it was given, except `prompt_items`: the permission cards of a listed project whose
`sprint_id` is in `own_sprints` (the sprints the guest started, none by default) are kept, so the starter sees the held prompts of their own sprints and no other;
`project_questions` (#2625, ADR-console-107, ADR-console-136) keeps, for a listed project (and for `project_question.ALL_PROJECTS`, whose threads are the login's own, ADR-console-138) and the `login` given, only the threads whose first asked row's `by` is that login (`own_questions`; none without a login), so a guest's chat box shows their own conversations and never the owner's, and the guest's derive has no spend, so no question carries a `spend_text`; `production_gaps` (#2784, ADR-console-151) keeps the gaps of the listed projects, which read in the guest's own `home` (issue 2894, ADR-console-152); `question_progress` (#2783, ADR-console-142) keeps only the entries of the questions `own_questions` kept, so another login's doing-line, shown lines and stopped flag never reach a guest's view;
and `capacity` (issue 2400), which is the empty capacity but for an `out` entry, with its reset, of the profile of each started manager of a kept sprint that the owner's capacity reads out (`_reset_capacity`; None when none is out), so a guest's sprint whose manager waits on its account's reset reads so, with no no-progress card. The input set is closed: a key of none of the three sets
is refused with `ValueError("unscoped view input <name>")`, so a view input added later must be
classified before a guest can see it. `scrub(view, pool, sprint_accounts)` then drops what the inputs
cannot: the `sharing` and `host` members (a guest's view carries no `host` key; the page names the owner's
console to a guest), the unmanaged list, the per-profile session counts, the sign-in,
account, pin and registration members, the digest, the activation line, the spend view and the
capacity profiles, and puts in their place the `pool` member (#1341, ADR-console-086). `pool_view`
builds it from the owner's capacity view: `POOL_MEMBERS` are `state`, `tight`, `all_out`,
`resumes_at`, `no_reading`, `words` and `accounts`; each account row carries exactly `ACCOUNT_MEMBERS`: a
neutral `label` (`Account <n>`, or `yours` on the page of a colleague holding a profile of that
account, ADR-console-087), the account's `number` (an `int`, the `<n>` of `Account <n>`, and
the number of a `yours` row's account too: how a guest names an account in a write, #1345), its
`ident` (a `yours` row's token, `own_tokens` of the account's profiles' recorded directory identities, each with its
profile's sign-in generation, through `account_token`, else None: a number is recycled and a profile can be signed in
again as another account, so a destructive write sends both and acts only when the token still names his account), `state`, the percent left and reset of the week and the session,
`next_reset`, `out_until`, `in_use` (not signed out and not excluded) and `read` (issue 2466: the counted
entry's `read`, how the latest allowance read of an account with no reading stands, or None; only a `state`, a
`kind` and a `next_at` time, never a profile name, an address or an organisation). One row stands for one
account: a profile whose `duplicate_of` is set (signed in to an address another profile counts) has
no row and shares its account's label. `tight`, `all_out`, `resumes_at` and `no_reading` are the
capacity view's own (`words` is its `words` table, the fixed phrases the pool line says, #1799); `state` is None while no row in use has a reading, else `out`, `tight` or
`fine`. A number belongs to an account, not a profile (`account_numbers`): the accounts that hold a
number in the previous numbering keep it, those with an address first, then by their smallest
profile name, and every other account takes the smallest positive integer none holds, so an alias,
a pin or a removal never moves a label. When several profiles of one account hold numbers (a profile
numbered before it signed in, then signed in to an address another already holds), the number of a
profile in `established` (those that had an address at the previous numbering) is kept over a
smaller one, so the established account and its running sprints keep their label. When several
accounts claim one number (an alias moved from one account to another, or a profile left a shared
account for a new address), it goes to the account whose profiles holding it kept their address
(`established` given as a Mapping of profile to the address it had), then to the one with more
holders, then to the one whose counted profile held it, then by the order above; the others keep
another number they held or take a free one. The numbering lives in `NUMBERS_FILE`, beside the event
log (`read_numbers`, `read_retired`, `write_numbers`; an unreadable file numbers afresh). The file
holds the numbers and, for each running sprint whose profile was removed, the number and address
its sprint keeps while another profile still holds that address, with the removed profile's name
(`retired`, by sprint id, so a restart keeps the label and a profile name given to another account
later never moves it); once no profile holds the address, or none did, the entry stays with a None
number, so the sprint is detached from the name for good and has no label. The entry ends when the
sprint's manager runs on another profile than the one named in it, and the sprint is then labelled
by that profile's account.
`sprint_labels` gives the label of the account each running sprint's manager is on, a `retired` one
first (a detached one has none), and `scrub` adds it as `account_label` to
every sprint node (None for a sprint it does not know) and replaces a sprint's `stop_text` with
`STOP_FAILED_TEXT`, and each `unstopped` item's `text` with `UNSTOPPED_TEXT`, which carry no reason: a stop failure's reason can name a profile. `scrub` sets `console_faults` to `[]`: those faults name accounts and are the owner's to act on (#2528). A sprint whose `tell_since` is a string (the step form of the Tell line, #2657) has its `tell_text` replaced by the fixed `TELL_STEP_GUEST_TEXT`, which says the manager is in the middle of a step and reads this when it ends without naming it, since the step's name is copied from the manager's own command description and is the owner's alone; The same sprint's `unread_text`, which in the step form names the step, is likewise replaced by the fixed `UNREAD_STEP_GUEST_TEXT`; `tell_since`, `PICKUP_STEP_TEXT` and `unread_since` pass through, as they carry no manager words. A stalled sprint's `manager_text` is likewise cut to `STALLED_TEXT` and the stall card's `last_reason` becomes `MANAGER_REASON_TEXT`, since a recorded stall can read `<profile> is being removed` (a failed start's text is already `manager.plain_reason`, never the reason). `scrub` hides the other repositories' blockers of a coming-up card (`not_ready.elsewhere` and the item's own `blocked_elsewhere` become `ELSEWHERE_HIDDEN` for each, and the text `NOT_READY_ELSEWHERE_TEXT` names becomes `NOT_READY_ELSEWHERE_GUEST_TEXT`), since such a repository may not be shared; the card stays not ready. `scrub` also sets `own_signin`, a copy of its argument or None:
the run of the profiles the guest added that his page shows, the newest running one else the newest (`own_signin`: `state`, `at`, `attempt`, never
a profile name). `profile_labels(numbers, mine)` and `retired_labels(retired, numbers, mine)` apply
the `yours` rule to a sprint's label as `pool_view` does to a row's, so every profile of a
colleague's account, counted or duplicate, reads `yours` for him. No profile name, address,
organisation or
proxy account id reaches a guest, and `spend` stays None: money is the owner's bill, and a spend
per account or per project would show work on projects the colleague is not listed for. `host_time` (#1796) stays None too: the scoped inputs carry no engine ledger events, and `scrub` clears it, since the host's minutes are the spend page's, the owner's (ADR-console-112).
`picture_ids(view)` is the set of every picture id in the scoped view, found by walking every list
stored under a key `pictures` or `goal_pictures` (a sprint's goal pictures): a picture read is answered to a guest only for an id this walk
finds in that guest's scoped view.

`reading(access, name, hosts, forwarded_hosts, logins, forwarded, probes)` is what one guest-door request
showed, for the owner's `sharing.last_request` (`READING_MEMBERS`): whether it was admitted and, if
not, the `REASON_CODES` code (`sharing_off`, `name_unread`, `host`, `not_shared`); how many `Host`, `X-Forwarded-Host`
and login headers arrived; each of the `Host` and the forwarded host only when exactly one arrived and
it is one of the names the door knows (`localhost`, the read name, or the read name with `:443`, case
aside); any other value is recorded by its `forwarded_host_form` or `host_local` alone and never by its
text, so no address in any spelling, and no name built on one, is ever kept (no check of a client-sent
name can tell every spelling of an address from a name);
`host_local` (exactly one `Host`, `localhost` lowercased); and the
`forwarded_host_form` (`HOST_FORMS`: `exact` the read name, `with_port` the name with `:443`,
`other`, `none`) of the forwarded host; whether
`X-Forwarded-For` arrived; `probe` (exactly one probe header carrying `PROBE_LOGIN`) and
`probe_login_arrived` (`PROBE_LOGIN` arrived as a login, whatever the probe header said); `login_valid`
(at least one login header arrived and every one is a well-formed login, so a combined value such as
two logins joined by a comma is false); `admitted` is true for the owner's login too; and `client` (`CLIENT_FORMS`, `client_of(forwarded, own)`,
ADR-console-079; a value is trimmed of spaces and tabs only): `this_host` when exactly one `X-Forwarded-For` value is one of this host's own
addresses, `other_device` when it is one address and not one of them, and `unknown` otherwise (none,
more than one header, a list, a value that is no address, one carrying an IPv6 zone, or no own address
read); an IPv4-mapped IPv6 value compares as its IPv4 address. Only that comparison is kept, never an
address. No member is ever a login, a probe value or an address. It does not change admission. `whoami` is unchanged; the service
refuses the probe `NAME_UNREAD_TEXT` when sharing is on and no name is read.

`sharing_entry(access, name, state, last_request, socket, other_device_seen)` is the owner's `sharing`
view member (`shared`, `tailnet` the read name or None, `colleagues`, `owner` the stored owner login or None, `state`, `last_request`,
`socket`, `other_device_seen`); `last_request` is the latest `reading` or None, `socket` the bound
guest socket path or None and `other_device_seen` whether any reading since this service began had
`client` `other_device` (memory only, false after a restart; ADR-console-079).
`state` is one of `SERVE_STATES`: `off` (sharing is off), `unreadable` (sharing is on and no name is
read), `unchecked` (the Serve status was not read), `not_proxying` (it was read and does not proxy
the read name on 443 to the guest socket) and `serving`. `serve_state(shared, name, status,
guest_socket)` reads the parsed `tailscale serve status --json` ServeConfig, `{"Web":
{"<name>:443": {"Handlers": {"/": {"Proxy": "unix:<guest socket>"}}}}}`, and treats any other shape,
or a proxy that is not exactly `unix:` plus the bound socket path, as not proxying.

`serve_reader(path)` is the reader of that status: a callable that runs this host's Tailscale client
at `path` as `serve status --json` (no shell, no other argument, `SERVE_TIMEOUT_SECONDS`) and returns
the parsed JSON, or None on a nonzero exit, output that is not JSON, an `OSError` or a timeout; it
never raises.

A guest's writes (#1263) are decided by `write_refusal(policy, actor, project_id)`, where `actor` is
a `GuestActor` (the login and the read tailnet name the request was admitted under). The checks run in
this order and the first that fails gives its text: sharing is off (`SHARING_OFF_TEXT`); no tailnet
name is read from this host's Tailscale client (`NAME_UNREAD_TEXT`); the name read from this host's
Tailscale client is not the one the request was admitted under (`HOST_TEXT`); the login is no longer
listed (`NOT_SHARED_TEXT`); the project is not on the login's list (`NOT_YOUR_PROJECT_TEXT`; for `project_question.ALL_PROJECTS`, #2626,
ADR-console-138, the login has no listed project); otherwise None. The service adds a last check under its ingest lock: the actor's `epoch` is the count of
revocations (`revokes`: sharing switched off, a colleague or one of their projects removed, the owner login changed or cleared, or the read
name changed) when its request was admitted, and a write whose epoch is no longer the current count is
refused with `REVOKED_TEXT` even when sharing, the name, the login and the project look as they did, so a
write admitted before a revocation never lands after the access came back. `Snapshot.epoch` carries the
count the admitting snapshot was published with. `steer_refusal(login, started_by)` is None
exactly when the sprint was started by that login (`NOT_YOUR_SPRINT_TEXT`; a sprint with no starter
is the owner's). The starter of a sprint answers every question of it: a `brief` or `question` item of a sprint the
login started is steerable whatever it carries, a look before merge (a before-and-after pair or a `look`) and a question
the manager marked `owner_only` included, and the answer's row carries `by`. `mark_steer(view, login, own_sprints,
own_tracker)` marks the items whose `sprint_id` is in `own_sprints` (the ids of the sprints the login started, which the
service computes for each colleague). The stall, failed-start, no-progress and held-sprint cards (`manager`,
`failed_start`, `progress`, `held_sprint`) of a sprint the login started are steerable too: Try again, Retry and Continue
are theirs (`POST /api/retry-manager`, `/api/continue`, whose rows carry `by`), while `/api/stop` and `/api/withdraw`
stay the owner's. A tracker item (a held check, a release confirmation, a paid approval, a
production hold) belongs to the newest sprint of its project whose latest report names its issue
(`tracker_sprint`, an item no sprint names stays the owner's); `own_tracker` is the `(project id, item key)` pairs
whose sprint the login started, which the service computes with it, and `mark_steer` marks those items steerable too.
The service answers a write refused on these merits as `409`. No text names a project or a login.

Three more guest writes (#1343, ADR-console-087), `POST /api/guest-account`, `/api/guest-signin-code` and
`/api/guest-signin-cancel`, let a listed colleague add his own account and sign it in. The first four checks of
`write_refusal` are `account_refusal(policy, actor)`, which they use alone (sharing off, no name read, another
name, login not listed). The add takes `{"consent": true}` and at most the `attempt` the page shows with no link yet: without the tick it is
refused with `CONSENT_TEXT` before anything is created, and with an attempt it creates and starts nothing, only handing
out that live sign-in's link (any other attempt is `NO_OWN_SIGNIN_TEXT`). The service picks the profile: the colleague's own live
sign-in (the newest, the one his page shows), else one of his own profiles that is not signed in, else a new
`colleague-<n>` it names itself; no body names a profile, the code and the cancel carry the attempt the add
answered and act on that attempt only, and no sign-in of a profile that is not his own is ever started, passed a code or
cancelled. A refusal is read by a guest only as one of the fixed texts `CONSENT_TEXT`, `NO_OWN_SIGNIN_TEXT`,
`ACCOUNT_BUSY_TEXT`, `ACCOUNT_UNAVAILABLE_TEXT`, `NOT_SHARED_TEXT`, `REVOKED_TEXT`, `NOT_YOUR_ACCOUNT_TEXT`
(the number names no account of his) or `CHANGE_UNAVAILABLE_TEXT` (signing out or removing is not available on this
host; `account_reason` names them `not_yours` and `unavailable`) (`account_text` maps any
other text, such as one that names a profile, to `ACCOUNT_BUSY_TEXT`). No answer names a profile, a login, a
code or the client's output.

`mark_steer(view, login, own_sprints)` returns a copy of a scrubbed guest view in which every sprint mapping
gains `steer` (started by that login) and every `inbox.open` and `inbox.answered` item gains `steer`
(a brief or a question of a sprint in `own_sprints`, the ones that login started: a look and an `owner_only`
question included; a tracker item in `own_tracker`, the ones of a sprint that login started). The marks are the server's and
are applied to a scrubbed guest view only; it adds the login nowhere and never mutates its argument.
A sprint whose `turn_to` is `login` reads `turns.OWNER_TEXT` ("waits on you") in `turn_text` in the copy (#2402).
A message's `action_text` that is `NUDGE_ACTION_TEXT` reads `NUDGE_ACTION_TEXT_GUEST` ("Tell the
manager again.") in the copy: a colleague cannot drop a sprint, so the line offers no drop.

`parse_sharing` (`{"shared": true|false}`, nothing else), `parse_colleague` and `parse_removal` read the owner's write bodies as strict
JSON (a duplicate key, a non-object or an extra or missing key is refused) and raise
`ValueError` on a malformed body. Whether each project of a colleague is registered is checked by
the service, which raises `Refused` for a write refused on its merits.
"""

import ctypes
import errno
import ipaddress
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from agent_tools.canonical import reject_duplicate_keys, reject_nonfinite_literal
from agent_tools.console.capacity import EMPTY
from agent_tools.console.manager import live_profile, quota_wait
from agent_tools.console.event_log import (
    LOGIN_MAX, SHARING_COLLEAGUE, SHARING_OWNER, SHARING_REMOVED, SHARING_TAILNET, Event, normal_login)
from agent_tools.console.sprints import (
    NUDGE_ACTION_TEXT, STALLED_TEXT, STARTED, SprintState, ended_at, is_look)  # noqa: F401 -- `guest.is_look` is the view's predicate
from agent_tools.console.inbox import NOT_READY_ELSEWHERE_TEXT
from agent_tools.console import held_checks, turns
from agent_tools.console.project_question import ALL_PROJECTS, AskedQuestion, covered_by, threads
from agent_tools.console.view import project_for, tracker_sprint  # noqa: F401 -- `guest.tracker_sprint` is the service's reader

OWNER_ONLY_INPUTS: Mapping[str, object] = MappingProxyType({
    "owner_view": False,
    "capacity": None, "digest": None, "spend": None, "spend_state": None, "activation": None,
    "activation_run": None, "signin_runs": None, "accounts_added": (), "pin": None,
    "pin_launches": (), "registration": None, "adoption_items": (), "release_items": (), "prompt_items": (), "retry_items": (),
    "apply_items": (), "confirm_items": (), "trust_items": (), "failure_items": (),
    "sharing": None, "engine_lines": False,
    "moves": None, "room": (), "no_room": (), "unmoved": (), "host_alerts": None, "past_records": None,
    "console_faults": ()})
PASSED_INPUTS = frozenset({"now_ms", "managers", "nudges", "looked", "settled"})
FILTERED_INPUTS = frozenset({"states", "records", "health", "sessions", "deliveries", "sprints",
                             "pending", "movement", "owner_notices", "engine_runs", "issue_titles",
                             "issue_repos", "prompted_sprints", "gone_sprints", "suite_time",
                             "closed_issues", "project_questions", "question_progress", "steps", "production_gaps"})
SERVE_TIMEOUT_SECONDS = 15.0
SERVE_STATES = ("off", "unreadable", "unchecked", "not_proxying", "serving")
DOOR_WIDER = "door_wider"
FOLDER_MODE = 0o700
SOCKET_MODE = 0o600

LOGIN_HEADER = "Tailscale-User-Login"
PROBE_HEADER = "X-Console-Probe"
PROBE_LOGIN = "forged-probe@example.invalid"

LOCAL_HOST = "localhost"
FORWARDED_HOST_HEADER = "X-Forwarded-Host"

SHARING_OFF_TEXT = "Sharing is off on this console."
NAME_UNREAD_TEXT = "This console cannot read its tailnet name, so it lets nobody in."
HOST_TEXT = "This console is shared only at its tailnet name."
NOT_SHARED_TEXT = "This console is not shared with you. Ask its owner to add your Tailscale login."
OWNER_ONLY_TEXT = "Only the console's owner can do that."
MAC_ONLY_TEXT = "That is done on the console's own Mac."  # the owner's own login at the guest door, refused a write that stays on the Mac (issue 2903)
OWNER_ROLE = "owner"  # what `admit` returns, in place of a colleague's login, for the owner's own login (never a login: those hold an @)
NUDGE_ACTION_TEXT_GUEST = "Tell the manager again."
NOT_YOUR_PROJECT_TEXT = "That project is not shared with you."
NOT_YOUR_SPRINT_TEXT = "You can steer only the sprints you started."
MANAGER_ONLY_ENTRY = ("manager_profile", "running")  # `sprint limits` reads these (#2479); a guest never sees them
REVOKED_TEXT = "Your access changed while you were sending that. Reload the page and try again."
CONSENT_TEXT = "Tick that you agree before you sign in."
NO_OWN_SIGNIN_TEXT = "No sign-in of yours is running."


def colleague_signin_text(profile: str, login: str) -> str:
    """The owner's refusal to start a sign-in of a profile a colleague added (#1361, ADR-console-087)."""
    return f"{profile} is {login}'s account, so only {login} can sign it in. You can sign it out or remove it."
ACCOUNT_BUSY_TEXT = "That cannot be done right now. Try again in a moment."
NOT_YOUR_ACCOUNT_TEXT = "That account is not yours."
CHANGE_UNAVAILABLE_TEXT = "Signing out or removing an account is not available on this host."
ACCOUNT_UNAVAILABLE_TEXT = "Adding an account is not available on this host."
OWNER_PORT_TEXT = ("This is the console owner's port. "
                   "Point Tailscale Serve at the console's guest socket.")

HOST_FORMS = ("exact", "with_port", "other", "none")
THIS_HOST = "this_host"
OTHER_DEVICE = "other_device"
UNKNOWN_CLIENT = "unknown"
CLIENT_FORMS = (THIS_HOST, OTHER_DEVICE, UNKNOWN_CLIENT)
REASON_CODES: Mapping[str, str] = MappingProxyType({
    SHARING_OFF_TEXT: "sharing_off", NAME_UNREAD_TEXT: "name_unread", HOST_TEXT: "host",
    NOT_SHARED_TEXT: "not_shared"})
READING_MEMBERS = ("admitted", "client", "forwarded_for", "forwarded_host", "forwarded_host_form",
                   "forwarded_hosts", "host", "host_local", "hosts", "login_headers", "login_valid",
                   "probe", "probe_login_arrived", "reason")

TAILNET_MAX = 253
PROJECTS_MAX = 50
PROJECT_MAX = 200

_TAILNET = re.compile(r"([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.){2,}ts\.net")
_SELF_NAME = re.compile(r"([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.){2}ts\.net")


class Refused(Exception):
    """A write refused on its merits (an unregistered project, a name that cannot be kept)."""


@dataclass(frozen=True)
class Access:
    shared: bool
    colleagues: Mapping[str, frozenset[str]]
    owner: str | None = None


NO_ACCESS = Access(False, MappingProxyType({}))


@dataclass(frozen=True)
class Policy:
    """One immutable snapshot of the switch, the list and the name read from Tailscale."""
    access: Access
    name: str | None
    addresses: frozenset = frozenset()


NO_POLICY = Policy(NO_ACCESS, None)


@dataclass(frozen=True)
class Snapshot:
    """One policy with the views and picture ids derived under it, and the revocation count."""
    policy: Policy
    views: Mapping[str, bytes]
    pictures: Mapping[str, frozenset[str]]
    revoked: int
    epoch: int = 0


NO_SNAPSHOT = Snapshot(NO_POLICY, MappingProxyType({}), MappingProxyType({}), 0)


@dataclass(frozen=True)
class GuestActor:
    """Who acts on the guest port: the login, the tailnet name and the revocation epoch the request was admitted under.

    `epoch` is the service's count of revocations at admission (None for a caller that has no admission, which is
    never checked); a write whose epoch is not the service's current one is refused with `REVOKED_TEXT`.
    """

    login: str
    tailnet: str
    epoch: int | None = None


def valid_tailnet(text: object) -> bool:
    return (isinstance(text, str) and len(text) <= TAILNET_MAX
            and _TAILNET.fullmatch(text) is not None)


def self_name(status: object) -> str | None:
    node: object = status
    for step in ("Self", "DNSName"):
        node = node.get(step) if isinstance(node, Mapping) else None
    if not isinstance(node, str) or not node.isascii():
        return None
    name = node.removesuffix(".").lower()
    return name if valid_tailnet(name) and _SELF_NAME.fullmatch(name) is not None else None


_OWS = " \t"  # HTTP optional whitespace; no other character pads a field value


def _address(text: object) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """One address from `text`, an IPv4-mapped one as its IPv4 address; `ValueError` for a zone or no address."""
    if not isinstance(text, str):
        raise ValueError("not a string")
    found = ipaddress.ip_address(text.strip(_OWS))
    if isinstance(found, ipaddress.IPv6Address):
        if found.scope_id is not None:
            raise ValueError("zoned address")
        if found.ipv4_mapped is not None:
            return found.ipv4_mapped
    return found


def _kept_host(value: str, allowed: Sequence[str]) -> bool:
    """Whether a host value is one of the `allowed` names, ignoring case: the only forms the reading keeps (ADR-console-079).

    Anything else is recorded by its form alone, never by its text, because no check of a client-sent
    name can tell every spelling of an address from a name (hex, octal, integer, padded or unpadded dash forms).
    """
    return value.lower() in allowed


def own_addresses(status: object) -> frozenset:
    """This host's own tailnet addresses from the parsed `status --json`; empty unless all of them read."""
    node: object = status
    for step in ("Self", "TailscaleIPs"):
        node = node.get(step) if isinstance(node, Mapping) else None
    if not isinstance(node, list) or not node:
        return frozenset()
    try:
        return frozenset(_address(member) for member in node)
    except ValueError:
        return frozenset()


def client_of(forwarded: Sequence[str], own: frozenset) -> str:
    """Whether the one forwarded address is this host's, another device's or unknown; never the address."""
    if len(forwarded) != 1 or not own:
        return UNKNOWN_CLIENT
    try:
        found = _address(forwarded[0])
    except ValueError:
        return UNKNOWN_CLIENT
    return THIS_HOST if found in own else OTHER_DEVICE


def _switch(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    if "shared" in payload:
        return payload["shared"] is True
    return valid_tailnet(payload.get("tailnet"))


def _projects_in_force(projects: object) -> bool:
    return (isinstance(projects, list) and bool(projects)
            and all(isinstance(project, str) and project for project in projects))


def access_list(events: Iterable[Event], previous: Access = NO_ACCESS) -> Access:
    shared = previous.shared
    colleagues = dict(previous.colleagues)
    owner = previous.owner
    for event in events:
        payload = event.payload
        if event.kind == SHARING_TAILNET:
            shared = _switch(payload)
        elif event.kind == SHARING_COLLEAGUE:
            login = payload.get("login") if isinstance(payload, dict) else None
            if not isinstance(login, str):
                continue
            projects = payload.get("projects")
            if normal_login(login) == login and _projects_in_force(projects):
                colleagues[login] = frozenset(projects)
            else:
                colleagues.pop(login, None)
        elif event.kind == SHARING_REMOVED:
            login = payload.get("login") if isinstance(payload, dict) else None
            if isinstance(login, str):
                colleagues.pop(login, None)
        elif event.kind == SHARING_OWNER:
            login = payload.get("login") if isinstance(payload, dict) else None
            owner = login if isinstance(login, str) and normal_login(login) == login else None
    return Access(shared, MappingProxyType(colleagues), owner)


def _object(body: bytes, members: set[str]) -> dict:
    try:
        value = json.loads(body.decode("utf-8"), object_pairs_hook=reject_duplicate_keys,
                           parse_constant=reject_nonfinite_literal)
    except RecursionError as error:
        raise ValueError("the body is nested too deeply") from error
    if not isinstance(value, dict) or set(value) != members:
        raise ValueError(f"the body must be an object of exactly {', '.join(sorted(members))}")
    return value


def parse_sharing(body: bytes) -> bool:
    shared = _object(body, {"shared"})["shared"]
    if type(shared) is not bool:
        raise ValueError("shared must be true or false")
    return shared


def _login(value: object) -> str:
    login = normal_login(value)
    if login is None:
        raise ValueError("login must be an email-style Tailscale login")
    return login


def parse_colleague(body: bytes) -> tuple[str, tuple[str, ...]]:
    value = _object(body, {"login", "projects"})
    login = _login(value["login"])
    projects = value["projects"]
    if (not isinstance(projects, list) or not 1 <= len(projects) <= PROJECTS_MAX
            or not all(isinstance(project, str) and 0 < len(project) <= PROJECT_MAX
                       for project in projects)
            or len(set(projects)) != len(projects)):
        raise ValueError(
            f"projects must be 1 to {PROJECTS_MAX} distinct non-empty strings")
    return login, tuple(sorted(projects))


def parse_removal(body: bytes) -> str:
    return _login(_object(body, {"login"})["login"])


def parse_owner(body: bytes) -> str | None:
    """The owner login a write sets (its normal form), or None for `{"login": null}`, which clears it."""
    login = _object(body, {"login"})["login"]
    return None if login is None else _login(login)


def owner_login(access: Access, logins: Sequence[str]) -> str | None:
    """The login a request holds the owner role under, or None (issue 2908): exactly one login header that is the owner login
    byte for byte, or whose normal form is a listed colleague. Every listed colleague is an owner: the door draws no line
    between the owner at the Mac and a listed person who comes in over the tailnet."""
    if len(logins) != 1:
        return None
    if access.owner is not None and logins[0] == access.owner:
        return access.owner
    login = normal_login(logins[0])
    return login if login is not None and login in access.colleagues else None


def holds_owner(access: Access, login: str) -> bool:
    """Whether `login`, as `owner_login` returned it, still holds the owner role under `access`."""
    return login == access.owner or login in access.colleagues


def owner_of(access: Access, logins: Sequence[str]) -> bool:
    """Whether a request is an owner's: `owner_login` names a login for it."""
    return owner_login(access, logins) is not None


def admit(access: Access, name: str | None, hosts: Sequence[str], forwarded_hosts: Sequence[str],
          logins: Sequence[str]) -> tuple[str | None, str | None]:
    if not access.shared:
        return None, SHARING_OFF_TEXT
    if name is None:
        return None, NAME_UNREAD_TEXT
    if len(hosts) != 1 or hosts[0].lower() != LOCAL_HOST:
        return None, HOST_TEXT
    if len(forwarded_hosts) != 1 or forwarded_hosts[0].lower() != name:
        return None, HOST_TEXT
    if owner_of(access, logins):
        return OWNER_ROLE, None
    if len(logins) != 1:
        return None, NOT_SHARED_TEXT
    login = normal_login(logins[0])
    if login is None or login not in access.colleagues:
        return None, NOT_SHARED_TEXT
    return login, None


ACCESS_TEXTS = frozenset({SHARING_OFF_TEXT, NAME_UNREAD_TEXT, HOST_TEXT, NOT_SHARED_TEXT, REVOKED_TEXT})
ACCOUNT_TEXTS = frozenset({CONSENT_TEXT, NO_OWN_SIGNIN_TEXT, ACCOUNT_BUSY_TEXT,
                           ACCOUNT_UNAVAILABLE_TEXT, NOT_SHARED_TEXT, REVOKED_TEXT,
                           NOT_YOUR_ACCOUNT_TEXT, CHANGE_UNAVAILABLE_TEXT})


def account_refusal(policy: Policy, actor: GuestActor) -> str | None:
    if not policy.access.shared:
        return SHARING_OFF_TEXT
    if policy.name is None:
        return NAME_UNREAD_TEXT
    if policy.name != actor.tailnet:
        return HOST_TEXT
    if actor.login not in policy.access.colleagues:
        return NOT_SHARED_TEXT
    return None


def account_text(text: str) -> str:
    """The text a guest reads for a refusal of an account write: only a fixed guest text, else the busy text."""
    return text if text in ACCOUNT_TEXTS else ACCOUNT_BUSY_TEXT


def account_reason(text: str) -> str:
    """The stderr reason of a refused account write: one of consent, access, no_run, busy, unavailable, not_yours."""
    return {CONSENT_TEXT: "consent", NO_OWN_SIGNIN_TEXT: "no_run",
            ACCOUNT_UNAVAILABLE_TEXT: "unavailable", CHANGE_UNAVAILABLE_TEXT: "unavailable",
            NOT_YOUR_ACCOUNT_TEXT: "not_yours", ACCOUNT_BUSY_TEXT: "busy"}.get(
                text, "access" if text in ACCESS_TEXTS else "busy")


def write_refusal(policy: Policy, actor: GuestActor, project_id: str) -> str | None:
    text = account_refusal(policy, actor)
    if text is not None:
        return text
    listed = policy.access.colleagues[actor.login]
    if not listed if project_id == ALL_PROJECTS else project_id not in listed:
        return NOT_YOUR_PROJECT_TEXT  # All projects (#2626, ADR-console-138) asks about whatever is listed: at least one project
    return None


def revokes(before: Access, after: Access) -> bool:
    """Whether going from `before` to `after` takes something away: the switch goes off, a login or one of its projects goes,
    or the owner login changes or is cleared."""
    if before.shared and not after.shared:
        return True
    if before.owner is not None and after.owner != before.owner:
        return True
    return any(login not in after.colleagues or not projects <= after.colleagues[login]
               for login, projects in before.colleagues.items())


def steer_refusal(login: str, started_by: str | None) -> str | None:
    return None if started_by == login else NOT_YOUR_SPRINT_TEXT


def reading(access: Access, name: str | None, hosts: Sequence[str], forwarded_hosts: Sequence[str],
            logins: Sequence[str], forwarded: Sequence[str], probes: Sequence[str],
            *, own: frozenset = frozenset()) -> dict:
    """What one guest-door request showed, for the owner's `sharing.last_request`; never a login or an address."""
    _, text = admit(access, name, hosts, forwarded_hosts, logins)
    known = (LOCAL_HOST,) if name is None else (LOCAL_HOST, name, name + ":443")
    host = hosts[0] if len(hosts) == 1 else None
    one = forwarded_hosts[0] if len(forwarded_hosts) == 1 else None
    if one is None:
        form = "none"
    elif name is not None and one.lower() == name:
        form = "exact"
    elif name is not None and one.lower() == name + ":443":
        form = "with_port"
    else:
        form = "other"
    return {"admitted": text is None,
            "client": client_of(forwarded, own),
            "forwarded_for": bool(forwarded),
            "forwarded_host": one if one is not None and _kept_host(one, known) else None,
            "forwarded_host_form": form,
            "forwarded_hosts": len(forwarded_hosts),
            "host": host if host is not None and _kept_host(host, known) else None,
            "host_local": host is not None and host.lower() == LOCAL_HOST,
            "hosts": len(hosts),
            "login_headers": len(logins),
            "login_valid": bool(logins) and all(normal_login(value) is not None for value in logins),
            "probe": len(probes) == 1 and normal_login(probes[0]) == PROBE_LOGIN,
            "probe_login_arrived": any(normal_login(value) == PROBE_LOGIN for value in logins),
            "reason": None if text is None else REASON_CODES[text]}


def owner_port_refusal(names: Iterable[str]) -> str | None:
    for name in names:
        lowered = name.lower()
        if lowered.startswith("tailscale-") or lowered == "x-forwarded-for":
            return OWNER_PORT_TEXT
    return None


def whoami(hosts: Sequence[str], forwarded_hosts: Sequence[str], logins: Sequence[str],
           forwarded: Sequence[str], probes: Sequence[str]) -> dict:
    return {"host": hosts[0] if len(hosts) == 1 else None,
            "hosts": len(hosts),
            "forwarded_host": forwarded_hosts[0] if len(forwarded_hosts) == 1 else None,
            "forwarded_hosts": len(forwarded_hosts),
            "login_headers": len(logins),
            "forwarded_for": bool(forwarded),
            "probe_login_arrived": len(probes) == 1 and probes[0] in logins}


def _reset_capacity(capacity: Mapping | None, sprints: Mapping[str, SprintState], projects: frozenset[str],
                    sessions: Sequence = ()) -> Mapping | None:
    """The capacity a guest's derivation reads (issue 2400): the empty one (None when no profile is out), but for an `out` entry, with its reset, of the profile
    of each started manager of a kept sprint (the account it runs under, `live_profile` over the kept `sessions`, the record's when none is listed, issue 2539) whose profile the owner's `capacity` reads out, so the guest's row, ball and
    cards read such a sprint as waiting on its account's reset as the owner's do. Nothing else of it, and `scrub` replaces
    the member in what the guest gets."""
    if capacity is None:
        return None
    live = {sprint.sprint_id: live_profile(sprint, sessions) for sprint in sprints.values()
            if sprint.project_id in projects and sprint.manager is not None and sprint.manager.state == STARTED}
    waits = {profile: quota_wait(capacity, profile) for profile in live.values()}
    out = [{"profile": profile, "state": "out", "out_until": wait.until}
           for profile, wait in sorted(waits.items()) if wait is not None]
    return {**EMPTY, "profiles": out} if out else None


def own_questions(folded: Mapping[str, Sequence[AskedQuestion]] | None, projects: frozenset[str],
                  login: str | None) -> dict[str, tuple[AskedQuestion, ...]] | None:
    """The folded questions of the threads `login` started (the first asked row's `by`), on `projects` only (ADR-console-107, #2625).

    None without a login or a fold. A thread is kept whole: a follow-up belongs to the thread its first question started. An All projects thread is kept only while every
    project its questions covered (`AskedQuestion.covers`) is still in `projects` (ADR-console-138), so narrowed access hides the answers about a project no longer listed.
    `spend_text` is not read here: the guest's derive has no spend, so no question of theirs carries one.
    """
    if folded is None or login is None:
        return None
    return {project: tuple(question for thread in threads(items) if thread[0].by == login
                           and (project != ALL_PROJECTS or covered_by(thread, projects)) for question in thread)
            for project, items in folded.items() if project in projects or project == ALL_PROJECTS}


def scoped(inputs: Mapping[str, object], projects: frozenset[str],
           own_sprints: frozenset[str] = frozenset(), login: str | None = None) -> dict:
    for name in inputs:
        if name not in FILTERED_INPUTS | PASSED_INPUTS | OWNER_ONLY_INPUTS.keys():
            raise ValueError(f"unscoped view input {name}")
    result: dict = {name: inputs[name] for name in PASSED_INPUTS if name in inputs}
    result.update(OWNER_ONLY_INPUTS)
    result["project_questions"] = own_questions(inputs.get("project_questions"), projects, login)
    mine = {question.question_id for items in (result["project_questions"] or {}).values() for question in items}
    result["question_progress"] = {question_id: held for question_id, held in (inputs.get("question_progress") or {}).items()
                                   if question_id in mine}
    if "prompt_items" in inputs:
        result["prompt_items"] = tuple(
            item for item in inputs["prompt_items"] or ()
            if item.get("sprint_id") in own_sprints and item.get("project_id") in projects)
    states = [state for state in inputs.get("states") or () if state.project_id in projects]
    kept = {state.project_id: state for state in states}
    sessions = [session for session in inputs.get("sessions") or ()
                if session.repo is not None and project_for(session.repo, kept) is not None]
    session_ids = {session.session_id for session in sessions}

    def keep(name: str, wanted) -> None:
        folded = inputs.get(name)
        if name in inputs:
            result[name] = None if folded is None else {
                key: value for key, value in folded.items() if wanted(key, value)}

    if login is not None:
        result["viewer"] = login
    result["states"] = states
    result["sessions"] = sessions
    result["capacity"] = _reset_capacity(inputs.get("capacity"), inputs.get("sprints") or {}, projects, sessions)
    keep("records", lambda key, _: key[0] in projects)
    keep("health", lambda key, _: key in projects)
    keep("movement", lambda key, _: key in projects)
    keep("owner_notices", lambda key, _: key in projects)
    keep("issue_titles", lambda key, _: key in projects)
    keep("issue_repos", lambda key, _: key in projects)
    keep("suite_time", lambda key, _: key in projects)
    keep("closed_issues", lambda key, _: key in projects)
    keep("production_gaps", lambda key, _: key in projects)
    keep("sprints", lambda _, value: value.project_id in projects)
    keep("pending", lambda _, value: value.project_id in projects)
    keep("steps", lambda key, _: key in (result.get("sprints") or {}))
    keep("deliveries", lambda _, value: value.session_id in session_ids)
    if "prompted_sprints" in inputs:
        kept_sprints = result.get("sprints") or {}
        result["prompted_sprints"] = tuple(
            sprint_id for sprint_id in inputs["prompted_sprints"] or () if sprint_id in kept_sprints)
    if "gone_sprints" in inputs:
        kept_sprints = result.get("sprints") or {}
        result["gone_sprints"] = frozenset(
            sprint_id for sprint_id in inputs["gone_sprints"] or () if sprint_id in kept_sprints)
    if "engine_runs" in inputs:
        result["engine_runs"] = tuple(s for s in inputs["engine_runs"] or () if s.project in projects)
    return result


ACCOUNT_MEMBERS = ("label", "number", "ident", "state", "week_left", "five_hour_left", "week_reset",
                   "five_hour_reset", "next_reset", "out_until", "in_use", "read")
POOL_MEMBERS = ("state", "tight", "all_out", "resumes_at", "no_reading", "words", "accounts")
NUMBERS_FILE = "account-numbers.json"
STOP_FAILED_TEXT = "could not stop the manager; trying again"
MANAGER_REASON_TEXT = "the owner has the details"
NOT_READY_ELSEWHERE_GUEST_TEXT = "Not ready yet; an issue of another repository comes first."
ELSEWHERE_HIDDEN = "another repository"
UNSTOPPED_TEXT = "The manager of a dropped sprint could not be stopped; trying again"
TELL_STEP_GUEST_TEXT = "The manager is in the middle of a step. It reads this when that step ends."
UNREAD_STEP_GUEST_TEXT = "the manager has not yet read a message it was handed; it is in the middle of a step"


def _accounts(capacity: Mapping) -> list[tuple[bool, list[str], str]]:
    """Each account as (has an address, its profiles sorted, its counted profile), in no order."""
    accounts = []
    for entry in capacity["profiles"]:
        if entry["duplicate_of"] is None:
            accounts.append((entry["account"] is not None,
                             sorted({entry["profile"], *entry["same_account_as"]}),
                             entry["profile"]))
    return accounts


def account_numbers(capacity: Mapping, previous: Mapping[str, int],
                    established: Collection[str] = ()) -> dict[str, int]:
    accounts = sorted(_accounts(capacity), key=lambda account: (not account[0], account[1][0]))
    address = {entry["profile"]: entry["account"] for entry in capacity["profiles"]}
    before = established if isinstance(established, Mapping) else {}
    claims = []
    for index, (_, profiles, counted) in enumerate(accounts):
        for number in {previous[name] for name in profiles if name in previous}:
            holders = [name for name in profiles if previous.get(name) == number]
            claims.append((
                not any(name in established for name in holders),
                -sum(address[name] is not None and before.get(name) == address[name]
                     for name in holders),
                -len(holders), previous.get(counted) != number, number, index))
    numbered: dict[int, int] = {}
    taken: set[int] = set()
    for *_, number, index in sorted(claims):
        if index not in numbered and number not in taken:
            numbered[index] = number
            taken.add(number)
    for index, _ in sorted(enumerate(accounts), key=lambda item: item[1][1][0]):
        if index not in numbered:
            number = 1
            while number in taken:
                number += 1
            numbered[index] = number
            taken.add(number)
    return {name: numbered[index] for index, (_, profiles, _) in enumerate(accounts)
            for name in profiles}


YOURS = "yours"


def _label(number: int, own: Collection[int]) -> str:
    return YOURS if number in own else f"Account {number}"


def _own_numbers(numbers: Mapping[str, int], mine: Collection[str]) -> set[int]:
    return {numbers[profile] for profile in mine if profile in numbers}


def profile_labels(numbers: Mapping[str, int],
                   mine: Collection[str] = frozenset()) -> dict[str, str]:
    """Each profile's label: `yours` when its account's number is one a profile of `mine` holds."""
    own = _own_numbers(numbers, mine)
    return {profile: _label(number, own) for profile, number in numbers.items()}


def retired_labels(retired: Mapping[str, tuple[int | None, str, str]], numbers: Mapping[str, int],
                   mine: Collection[str] = frozenset()) -> dict[str, str | None]:
    """The `retired` argument of `sprint_labels` for one page: None for a detached sprint, else the
    label of its kept number, `yours` when a profile of `mine` holds that account."""
    own = _own_numbers(numbers, mine)
    return {sprint_id: None if number is None else _label(number, own)
            for sprint_id, (number, _, _) in retired.items()}


def own_signin(signin_runs: Mapping[str, Mapping], owners: Mapping[str, str],
               login: str) -> dict | None:
    """The run a colleague's page shows among the profiles `login` added: the highest `attempt` of the
    running ones, else of all, as a copy of its `state`, `at` and `attempt`; None when there is none.
    It never carries a profile name."""
    runs = [signin_runs[profile] for profile, owner in owners.items()
            if owner == login and profile in signin_runs]
    if not runs:
        return None
    latest = max(runs, key=lambda run: (run["state"] == "running", run["attempt"]))
    return {key: latest[key] for key in ("state", "at", "attempt")}


def account_token(identities: Iterable[str]) -> str:
    """An opaque token of the directories behind one account of his (their recorded identities, in any order)."""
    return hashlib.sha256("\n".join(sorted(identities)).encode()).hexdigest()[:32]


def own_tokens(numbers: Mapping[str, int], identities: Mapping[str, str],
               mine: Collection[str]) -> dict[int, str]:
    """The token of each account of `mine`, by its number; a profile with no recorded identity gives none."""
    held: dict[int, list[str]] = {}
    for profile in mine:
        if profile in numbers and identities.get(profile) is not None:
            held.setdefault(numbers[profile], []).append(identities[profile])
    return {number: account_token(found) for number, found in held.items()}


def pool_view(capacity: Mapping, numbers: Mapping[str, int],
              mine: Collection[str] = frozenset(),
              tokens: Mapping[int, str] = MappingProxyType({})) -> dict:
    own = _own_numbers(numbers, mine)
    entries = sorted((entry for entry in capacity["profiles"] if entry["duplicate_of"] is None),
                     key=lambda entry: (numbers[entry["profile"]], entry["profile"]))
    rows = [{"label": _label(numbers[entry["profile"]], own), "number": numbers[entry["profile"]],
             "ident": tokens.get(numbers[entry["profile"]]), "state": entry["state"],
             "week_left": entry["week_left"], "five_hour_left": entry["five_hour_left"],
             "week_reset": entry["week_reset"], "five_hour_reset": entry["five_hour_reset"],
             "next_reset": entry["next_reset"], "out_until": entry["out_until"],
             "in_use": entry["signin"]["state"] != "signed_out" and not entry["excluded"],
             "read": entry["read"]}
            for entry in entries]
    read = any(row["in_use"] and row["state"] != "unknown" for row in rows)
    state = (None if not read else "out" if capacity["all_out"]
             else "tight" if capacity["tight"] else "fine")
    return {"state": state, "tight": capacity["tight"], "all_out": capacity["all_out"],
            "resumes_at": capacity["resumes_at"], "no_reading": capacity["no_reading"],
            "words": dict(capacity["words"]), "accounts": rows}


EMPTY_POOL: dict = pool_view(EMPTY, {})


def running_managers(sprints: Mapping[str, SprintState]) -> dict[str, str]:
    """Each running sprint's id with the profile its manager is on."""
    return {sprint_id: state.manager.profile for sprint_id, state in sprints.items()
            if state.manager is not None and state.manager.state == STARTED
            and ended_at(state) is None}


def sprint_labels(sprints: Mapping[str, SprintState], labels: Mapping[str, str],
                  retired: Mapping[str, str | None] = MappingProxyType({})) -> dict[str, str]:
    """The account label of each running sprint: `retired[sprint_id]` when the sprint's profile left
    while it ran (a profile name can be given to another account since; a None one is detached and
    has no label, never its name's), else its profile's label."""
    found = {}
    for sprint_id, profile in running_managers(sprints).items():
        label = retired[sprint_id] if sprint_id in retired else labels.get(profile)
        if label is not None:
            found[sprint_id] = label
    return found


def _read_numbering(path: Path) -> tuple[dict[str, int], dict[str, tuple[int | None, str, str]]]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"),
                              object_pairs_hook=reject_duplicate_keys,
                              parse_constant=reject_nonfinite_literal)
    except (OSError, ValueError, RecursionError):
        return {}, {}

    def number(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and value >= 1

    numbers = document.get("numbers") if isinstance(document, dict) else None
    retired = document.get("retired") if isinstance(document, dict) else None
    if (not isinstance(numbers, dict) or not isinstance(retired, dict)
            or not all(isinstance(key, str) and number(value) for key, value in numbers.items())
            or not all(isinstance(key, str) and isinstance(value, list) and len(value) == 3
                       and (value[0] is None or number(value[0])) and isinstance(value[1], str)
                       and isinstance(value[2], str)
                       for key, value in retired.items())):
        return {}, {}
    return dict(numbers), {key: (value[0], value[1], value[2]) for key, value in retired.items()}


def read_numbers(path: Path) -> dict[str, int]:
    return _read_numbering(path)[0]


def read_retired(path: Path) -> dict[str, tuple[int | None, str, str]]:
    return _read_numbering(path)[1]


def write_numbers(path: Path, numbers: Mapping[str, int],
                  retired: Mapping[str, tuple[int | None, str, str]] = MappingProxyType({})) -> None:
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(json.dumps({"numbers": dict(numbers), "retired": dict(retired)},
                                sort_keys=True))
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def _hidden_elsewhere(reason: Mapping) -> dict:
    """A coming-up `not_ready` with the names of the other repositories' blockers hidden: the card stays not ready."""
    named = reason["elsewhere"]
    text = reason.get("text")
    if text == NOT_READY_ELSEWHERE_TEXT.format(blocker=named[0]):
        text = NOT_READY_ELSEWHERE_GUEST_TEXT
    return {**reason, "text": text, "elsewhere": [ELSEWHERE_HIDDEN] * len(named)}


def scrub(view: Mapping, pool: Mapping | None = None,
          sprint_accounts: Mapping[str, str] | None = None,
          own_signin: Mapping | None = None) -> dict:
    accounts = sprint_accounts or {}

    def labelled(node: object) -> object:
        if isinstance(node, Mapping):
            result = {key: labelled(member) for key, member in node.items()}
            if node.get("type") == "sprint":
                result["account_label"] = accounts.get(node.get("sprint_id"))
                for owner_only in MANAGER_ONLY_ENTRY:
                    result.pop(owner_only, None)
                if result.get("stop_text") is not None:
                    result["stop_text"] = STOP_FAILED_TEXT
                if node.get("manager_state") == "stalled":
                    result["manager_text"] = STALLED_TEXT
                if isinstance(node.get("tell_since"), str):
                    result["tell_text"] = TELL_STEP_GUEST_TEXT
                    if isinstance(node.get("unread_text"), str):
                        result["unread_text"] = UNREAD_STEP_GUEST_TEXT
            if node.get("type") == "inbox_item" and node.get("reason") == "manager":
                result["last_reason"] = MANAGER_REASON_TEXT
            reason = node.get("not_ready")
            if isinstance(reason, Mapping) and reason.get("elsewhere"):
                result["not_ready"] = _hidden_elsewhere(reason)
            if isinstance(node.get("blocked_elsewhere"), list):
                result["blocked_elsewhere"] = [ELSEWHERE_HIDDEN] * len(node["blocked_elsewhere"])
            return result
        if isinstance(node, list):
            return [labelled(member) for member in node]
        return node

    scrubbed = labelled({name: member for name, member in view.items()
                         if name not in ("sharing", "host")})
    scrubbed["unstopped"] = [{**item, "text": UNSTOPPED_TEXT} for item in view.get("unstopped", ())]
    shown = EMPTY_POOL if pool is None else pool
    scrubbed.update({"unmanaged": [], "profile_sessions": {}, "signin_runs": {},
                     "accounts_added": [], "pin": None, "pin_launches": [],
                     "registration": None, "digest": None, "activation": None, "spend": None, "spend_state": None, "host_time": None,
                     "host_alerts": None, "console_faults": [], "capacity": dict(EMPTY),
                     "own_signin": None if own_signin is None else dict(own_signin),
                     "pool": {**shown, "accounts": [dict(row) for row in shown["accounts"]]}})
    return scrubbed


SPRINT_REASONS = ("brief", "question", "permission", "manager", "failed_start", "progress",
                  "held_sprint")


def mark_steer(view: Mapping, login: str, own_sprints: frozenset[str],
               own_tracker: frozenset[tuple[str, str]] = frozenset()) -> dict:
    """The view with `steer` set: true on the sprints `login` started, on every `brief`, `question`, `permission`, stall (`manager`), `failed_start`, `progress` and `held_sprint` item of a sprint in `own_sprints` and on every tracker item whose `(project_id, key)` is in `own_tracker`.

    A `held_checks` card (#2276), in `open` or `coming_up`, is marked member by member: a member's `steer` is its
    `(project_id, key)` in `own_tracker`; the card's `steer` is any member's, `waits_on_you` is any member's `to` being
    `login`, `waits_on_owner` any member's `to` being None, and `accept_all` covers the members addressed to `login`
    that it may steer (the digest of their `(key, version)` pairs, `held_checks.membership`), None with none. Every other
    item also gains `waits_on_you`, true when its `to` (a sprint card's addressee, #2402) is `login`."""
    def steers(item: Mapping) -> bool:
        if item.get("reason") in SPRINT_REASONS:
            return item.get("sprint_id") in own_sprints
        return (item.get("project_id"), item.get("key")) in own_tracker

    def held(item: Mapping) -> dict:
        checks = [{**check, "steer": (check.get("project_id"), check.get("key")) in own_tracker}
                  for check in item.get("checks", ())]
        mine = [check for check in checks if check.get("to") == login and check["steer"]]
        return {**item, "checks": checks, "steer": any(check["steer"] for check in checks),
                "waits_on_you": any(check.get("to") == login for check in checks),
                "waits_on_owner": any(check.get("to") is None for check in checks),
                "accept_all": ({"members": held_checks.membership([(c["key"], c.get("version")) for c in mine]),
                                "count": len(mine)} if mine else None)}

    def mark(item: Mapping) -> dict:
        copied = copy(item)
        if copied.get("reason") == held_checks.REASON:
            return held(copied)
        return {**copied, "steer": steers(item), "waits_on_you": copied.get("to") == login}

    def copy(node: object) -> object:
        if isinstance(node, Mapping):
            result = {key: copy(member) for key, member in node.items()}
            if result.get("action_text") == NUDGE_ACTION_TEXT:
                result["action_text"] = NUDGE_ACTION_TEXT_GUEST
            if node.get("type") == "sprint":
                result["steer"] = node.get("started_by") == login
                if node.get("turn_to") == login:
                    result["turn_text"] = turns.OWNER_TEXT
            return result
        if isinstance(node, list):
            return [copy(member) for member in node]
        return node

    marked = copy(view)
    inbox = view.get("inbox")
    if isinstance(inbox, Mapping):
        for part in ("open", "answered"):
            if part in inbox:
                marked["inbox"][part] = [mark(item) for item in inbox[part]]
        if "coming_up" in inbox:
            marked["inbox"]["coming_up"] = [
                held(item) if item.get("reason") == held_checks.REASON else item
                for item in marked["inbox"]["coming_up"]]
    return marked


def picture_ids(view: object) -> frozenset[str]:
    found: set[str] = set()

    def walk(node: object, pictures: bool) -> None:
        if isinstance(node, Mapping):
            if pictures:
                identifier = node.get("id")
                if isinstance(identifier, str):
                    found.add(identifier)
            for key, member in node.items():
                if key in ("pictures", "goal_pictures") and isinstance(member, list):
                    for picture in member:
                        walk(picture, True)
                else:
                    walk(member, False)
        elif isinstance(node, list):
            for member in node:
                walk(member, False)

    walk(view, False)
    return frozenset(found)


def door_refusal(folder: os.stat_result | None, sock: os.stat_result | None,
                 owner_uid: int) -> str | None:
    if (folder is not None and stat.S_ISDIR(folder.st_mode) and folder.st_uid == owner_uid
            and stat.S_IMODE(folder.st_mode) & ~FOLDER_MODE == 0
            and sock is not None and stat.S_ISSOCK(sock.st_mode) and sock.st_uid == owner_uid
            and stat.S_IMODE(sock.st_mode) & ~SOCKET_MODE == 0):
        return None
    return DOOR_WIDER


ACL_TYPE_EXTENDED = 0x100
ACL_FIRST_ENTRY, ACL_NEXT_ENTRY = 0, -1
ACL_EXTENDED_ALLOW = 1


def acl_grants(path: str) -> bool:
    """Whether the macOS ACL of `path` (not what a symlink names) has an allow entry."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.acl_get_link_np.argtypes = [ctypes.c_char_p, ctypes.c_int]
    libc.acl_get_link_np.restype = ctypes.c_void_p
    libc.acl_get_entry.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
    libc.acl_get_entry.restype = ctypes.c_int
    libc.acl_get_tag_type.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
    libc.acl_get_tag_type.restype = ctypes.c_int
    libc.acl_free.argtypes = [ctypes.c_void_p]
    libc.acl_free.restype = ctypes.c_int
    ctypes.set_errno(0)
    acl = libc.acl_get_link_np(os.fsencode(path), ACL_TYPE_EXTENDED)
    if not acl:
        code = ctypes.get_errno()
        if code in (0, errno.ENOENT):
            return False
        raise OSError(code, os.strerror(code), path)
    try:
        entry, which = ctypes.c_void_p(), ACL_FIRST_ENTRY
        while libc.acl_get_entry(acl, which, ctypes.byref(entry)) == 0:
            which = ACL_NEXT_ENTRY
            tag = ctypes.c_int()
            if libc.acl_get_tag_type(entry, ctypes.byref(tag)) != 0:
                raise OSError(errno.EIO, "an ACL entry has no readable tag", path)
            if tag.value == ACL_EXTENDED_ALLOW:
                return True
        return False
    finally:
        libc.acl_free(acl)


def acl_reader_for(platform: str) -> Callable[[str], bool] | None:
    return acl_grants if platform == "darwin" else None


def serve_state(shared: bool, name: str | None, status: object, guest_socket: str | None) -> str:
    if not shared:
        return "off"
    if name is None:
        return "unreadable"
    if status is None:
        return "unchecked"
    node: object = status
    for step in ("Web", f"{name}:443", "Handlers", "/", "Proxy"):
        node = node.get(step) if isinstance(node, Mapping) else None
    if isinstance(guest_socket, str) and guest_socket and node == "unix:" + guest_socket:
        return "serving"
    return "not_proxying"


def _json_reader(path: str, args: Sequence[str],
                 run: Callable[..., subprocess.CompletedProcess]) -> Callable[[], object | None]:
    def read() -> object | None:
        try:
            done = run([path, *args], capture_output=True, text=True,
                       timeout=SERVE_TIMEOUT_SECONDS, check=False)
            if done.returncode != 0:
                return None
            return json.loads(done.stdout)
        except (OSError, subprocess.TimeoutExpired, ValueError, RecursionError):
            return None

    return read


def serve_reader(path: str, run: Callable[..., subprocess.CompletedProcess] = subprocess.run
                 ) -> Callable[[], object | None]:
    return _json_reader(path, ("serve", "status", "--json"), run)


def status_reader(path: str, run: Callable[..., subprocess.CompletedProcess] = subprocess.run
                  ) -> Callable[[], object | None]:
    return _json_reader(path, ("status", "--json"), run)


def sharing_entry(access: Access, name: str | None, state: str, last_request: Mapping | None = None,
                  socket: str | None = None, other_device_seen: bool = False) -> dict:
    return {"shared": access.shared,
            "tailnet": name,
            "colleagues": [{"login": login, "projects": sorted(access.colleagues[login])}
                           for login in sorted(access.colleagues)],
            "owner": access.owner,
            "state": state,
            "last_request": last_request,
            "socket": socket,
            "other_device_seen": other_device_seen}
