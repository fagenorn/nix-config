"""A sprint's manager: which profile it runs under and how it is launched (#888).

Reads no clock: capacity arrives as the `capacity.capacity_view` dict the caller built.

Launch profile (#1011). `choose_profile(capacity, last_use)` returns a profile name or a `Wait`.
With `capacity["all_out"]` set (every profile that is neither signed out nor excluded reads out) it is
`Wait(resumes_at)`; otherwise it is `session_profile(capacity, last_use)`, and `Wait(None)` when
that names nothing. The per-project account binding is not an input.

Session profile (#1011). `session_profile(capacity, last_use)` names the profile a new session
runs under, or None when nothing can be chosen; it never returns a `Wait` and ignores `all_out`.
An entry marked `excluded` (#1028, the owner's exclusion; it reaches this rule through
`capacity_view`, not as a parameter) is dropped first, before the room rule and the fallback, and
so is an entry with `duplicate_of` set (#1036, one account signed in under two profiles; it reaches
the rule through `capacity_view`, which gives every entry of the account the account's newest
reading): one account's allowance is never counted twice and a pin picks the profile, never the
reading.
Room is a profile whose state is `ok` or `reset`, whose sign-in is not `signed_out` (an entry
without a sign-in reading counts as `unknown`, P1) and which is not excluded: `has_room(entry)`.
An entry marked `pinned` (#1029, ADR-console-023; it reaches the rule through `capacity_view`, not
as a parameter) that has room answers first, whatever the others have left; a pinned entry without
room changes nothing, and the rule below applies. Otherwise the most `week_left`, then the most
`five_hour_left` (unknown below 0) wins, then the smallest name. With no room, the signed-in
profile used most recently (as an instant; a never-used one ranks below every used one, ties to
the smallest name) answers; with none signed in, None (P2). The entries are the accounts only (the
service lists the named profiles, #1016), so the unprofiled client directory is never chosen. A
name in `last_use` that is not an entry is ignored.
A colleague's account (#1344, ADR-console-087; an entry whose `owner` is the login that added it,
which `capacity_view` carries) serves his own sprints first and anyone's when it has room.
`starter` is the login that started the sprint (None for the owner's) and `waiting` the logins that
have a sprint waiting for a profile. After the pin, which outranks both, an account is dropped from
the room rule, the fallback below and `choose_profile`'s all-out wait while any login that owns a
profile on it is in `waiting` and is not `starter` (ownership is read across every profile on the
account, so an alias of a colleague's profile is his too); among the rest, the accounts `starter`
owns that have room answer for him (by the rule above), and otherwise every account with room is a
candidate. The no-room fallback names only an account no colleague owns or one `starter` owns: a
colleague's account without a confirmed room reading is never another starter's. `choose_profile`
waits (`Wait` of the earliest `out_until`) when every remaining signed-in account reads out, even
when a kept account has room. `colleague_account(capacity, profile)` says whether the account is a
colleague's. The owner's own accounts have no `owner` and are chosen as before.
Last use is folded from the log's session rows by `profile_use(events, use)` (a new `ProfileUse`
of `last`, profile to the `at` of its latest `session.seen`, `session.hook` or `session.profile`
row, and `owner`, live session id to profile) and outlives the session: a `session.gone` row only
drops the owner (P3). `write_choice(path, profile)` writes `<name>\n` atomically to the file
`CHOICE_FILE` names (`chosen-profile`) and removes the file for None; `read_choice(path)` reads it
back, None for a missing, empty or unreadable file.

Command (Linux and macOS; `launch_command` is None on any other host and `launcher_for` gives None).
On Linux the manager runs in its own transient systemd scope and in the background, so it outlives
the console unit and a restart of it does not end it:

    systemd-run --user --scope --quiet --collect --description=agent manager <name> --
        claude-account run --bg --name <name> --settings <file> "<prompt>"

On macOS the command is the client argv alone, `claude-account run --bg --name <name> --settings
<file> "<prompt>"`: `run_launch` starts it with `start_new_session`, so it is in its own session
and outside the console job's process group, and the console's launchd job sets
`AbandonProcessGroup`, so the job's group cleanup does not touch it (ADR-console-075).

The name is `<project> sprint <sprint id>`. The prompt is one argv element, `PROMPT_LEAD` (`You
are the manager of one sprint, started by the console. Run "sprint contract" first and follow
what it prints. The goal: `) followed by the goal verbatim; `sprint contract` prints the manager's
contract, a document of this package. The secret is on no argv element. A takeover launch (a
sprint whose manager is gone and has work, `Launch.takeover`) carries `TAKEOVER_LEAD` instead (`You
take over one sprint whose manager is gone, started by the console. Its earlier conversation could
not be continued, so you start fresh: say so in the status line of your first report. Run "sprint
contract" first, then "sprint recap", and follow what they print. The goal: `) followed by the
goal verbatim: that lead is the fresh one, used when the earlier conversation is not continued.
A takeover launch given `resume` (`new_launch(..., takeover=True, resume=<session id>)`; `resume`
without `takeover` is a `ValueError`) resumes the manager's earlier conversation instead: its
client argv is `claude-account run --resume <session id> --bg --name <name> --settings <file>
"<prompt>"` (the wake's order, nudge.py), wrapped in the same `systemd-run` scope on Linux, and
its prompt carries `RESUME_LEAD` (`The console resumed this conversation because the manager's
session had stopped while the sprint had work. You are still the manager of this sprint, and the
orders, answers and decisions above still hold. Run "sprint contract" first, then "sprint recap",
and follow what they print. The goal: `). Its `Launch.fallback` is the exact prompt the fresh
takeover launch (no `resume`) with the same blocks would have; every other launch has none.
`without_resume(launch)` is that fresh launch (`resume` None, `prompt` the fallback, no fallback)
and the launch itself when it has no `resume`. `transcript_exists(config_dir, session_id)` is true
only when `<config_dir>/projects/<slug>/<session_id>.jsonl` is a regular file for some slug (never
for an id that is empty, `.`, `..` or holds `/` or NUL, and never raising `OSError`);
`checked_resume(launch, config_dirs)` keeps the resume only when the transcript is there in the
first directory of `config_dirs` that is the launch's own profile (`sessions.account_name`; the
profiles share `projects` through `claude-account`, so a transcript one account wrote is readable
from another on the same host) and gives `without_resume(launch)` otherwise, also when no
directory names the profile. `Launch.recorded` (false by default, and reset by `without_resume`) says
the chosen account still holds the earlier session's background record: its client argv then carries
no `--name` and no `--settings` (`--resume <id> --bg "<prompt>"`), because the client keeps the
record's options and starts a copy of the session when they are passed again (the wake's rule, nudge.py).
`ResumeRefused` is a `LaunchFailed` that `run_launch` raises for a launch with `resume` whose client
exited non-zero with `No conversation found` on its last non-empty stderr line: the client never
reached its supervisor, so no session started. `launch_or_fresh(launcher, launch)` runs
`launcher(launch)` and, when that raises `ResumeRefused` for a launch with `resume`, runs
`launcher(without_resume(launch))` once; it returns `(the launch that ran, the launcher's result)`,
and any other exception, a timeout and any other `LaunchFailed` included (the supervisor may have
accepted the session), and an exception of the fresh call propagate.
A launch given `notices` (the service passes `sprints.notice_block` of the project's open notices
of the other sprints) and `unheld` (a block naming the work the stopped manager held) carries
the non-empty ones, in that order, between the lead's instruction and `The goal: `, a blank
line on each side and `The goal: ` starting its own line: the lead without its final `The goal: `,
a blank line, the blocks separated by blank lines, a blank line, then `The goal: ` and the goal.
With none the prompt is the lead and the goal as before. In either form the goal is the text after
the first `The goal: ` that is not on a line beginning with `- ` (a notice line may quote
`The goal: `) and runs to the end of the prompt, except that a launch given `goal_pictures` (the
absolute paths of the goal's pictures) ends its prompt, in every form (fresh, retry, takeover,
resume and the fallback), with the goal, a blank line, `GOAL_PICTURES_HEADER` and one `<n>. <path>` line
for each path in the order sent: then the goal ends before that final block. The console writes that
header last, after the goal: for a goal with pictures, and for a stored goal that holds the header line
(`holds_pictures_header`), where the block is the header alone when it has no pictures. `state_goal`
refuses a new goal that holds the line, and the paths are files of the console's picture store.
`GOAL_MARK` is that text.

Settings file. `claude --bg` hands the session to one supervisor per configuration directory,
and a supervisor that is already running may start the session with its own environment, not the
launching client's. So `run_launch` writes the sprint's id and secret as `{"env": {...}}` to a
per-sprint settings file (mode 0600, replaced on a retry) and passes `--settings <file>`; Claude
Code applies a settings file's `env` to that session. The `env` also holds the project root as
`CONSOLE_SPRINT_ROOT`, which the prompt hook reads (ADR-console-103). Only the path is on argv. The file holds
three more members (ADR-console-021, #973): `"worktree": {"bgIsolation": "none"}`, because a manager
writes no code and every delivery makes its own worktree, and `hooks`, which hold three. One `PermissionRequest`
command hook runs `PROMPT_COMMAND` (`sprint permit --prompt`, `timeout` `PROMPT_TIMEOUT`) and, should it
crash, prints the client's deny decision with `REFUSAL`, one fixed sentence, through `|| printf`
(#1424, ADR-console-021 as amended). A `PreToolUse` and a
`PostToolUse` command hook, each with matcher `Bash` and no `if` filter, run `PERMIT_COMMAND`
(`sprint permit`, `PERMIT_TIMEOUT` 60 seconds) and `LANDED_COMMAND` (`sprint permit --landed`,
`LANDED_TIMEOUT` 30 seconds): the console judges each Bash call of the session and allows only the
sprint's own merge and rerun (ADR-console-094) and the plain `release transaction run`, never abandon
or dispose (ADR-console-094); the console also allows, once, a command an owner-only card's answer
approved (`permit.judge_action`), over the signed body, with no settings change; an `if` filter would let a
spelling it missed fall to the owner's global `gh pr merge` allow. The third member is
`"permissions": {"defaultMode": <mode>, "deny": [...], "allow": [...]}`, the mode the launch's
`Permission` chose for the project (ADR-console-060, #1151), the `MANAGER_DENY` rules and the allow
rules. The 11 deny rules (an `--admin` merge matched at an argument boundary, bare and behind each
`env -u` credential spelling, and a `release transaction abandon`, which is defence in depth beside the
permit's own denial) block in every mode. The allow rules are generated per verb from the project's
facts: the merge (a valid slug and the strategy `merge`, `--delete-branch` per the binding) and the
rerun (a valid slug), each bare and behind each `env -u` credential spelling, and always `release
transaction run *`; there is no `unset` rule. A rule's `*` matches more than the grant, and the permit
hook decides every text a rule matches, so auto mode resolves the permitted forms without the classifier
while the hooks still judge each call (ADR-console-102). No rule names a `--dispose`, which the permit
judges from the parsed words (ADR-console-094). There is no ask rule, no `autoMode` and no
`disableAllHooks`. A launch built without a permission carries `permission.FALLBACK`,
so `auto`. `settings_document(env, permission, allow)` is that content and `write_settings(path, env,
permission, allow)` writes it (mode 0600, atomically); the console writes it again before every wake of a
stopped or removed session (`service._refresh_settings`). A manager's Bash prompt the permit does
not decide is held by its hook for `PROMPT_HOLD_SECONDS`, polled every `PROMPT_POLL_SECONDS`, and the hook's
`timeout` is `PROMPT_TIMEOUT` seconds (#1424); the constants live here so the cycle `sprint -> manager` stays
whole.

Runner. On macOS `run_launch` runs it with `run_in_own_group`, so a launch that times out ends the
wrapper and the client it waits for together, not the wrapper alone. `run_launch` starts the command with no terminal (`stdin` to the null
device, stdout and stderr each to a temporary file, never a pipe, so a detached child that keeps the
descriptors open cannot hold the launch), in its own session, in the project root, within
`LAUNCH_TIMEOUT` seconds. On success it returns `printed_short_id` of the launch's stdout, the
background session's short id (the first `SHORT_ID_LENGTH` characters of its session id, in
`SHORT_ID`'s form) from the one line `backgrounded · <id>` or `backgrounded · <id> · <name>` that
`claude --bg` prints, read after removing terminal escape sequences and surrounding whitespace; None
when no such line appears or two different ids do. The client's environment (`client_environment(profile, environ)`, shared with the nudge
commands) is the console's without `CLAUDE_CONFIG_DIR`, `CONSOLE_SPRINT_ID`
and `CONSOLE_SPRINT_SECRET`, plus `CLAUDE_ACCOUNT=<profile>` and `$HOME/.agents/bin` first on
`PATH` (where `sprint` and `resolve-project` are installed). `LAUNCH_TOOLS` names every program the
Linux launch runs by name on `PATH`; `launch_tools(platform)` is that tuple on Linux, without
`systemd-run` on macOS and empty elsewhere.

Identity. The launch record names the manager: the sprint's latest valid `manager.started` row's
`short_id` (`short_id_mark` writes it from what the launch printed, `launched_short_id` reads it back,
`SprintState.manager_short_id` holds it). When it is set, `is_manager_session` admits only a session
whose id starts with it, whatever a listing names; when it is not, it admits the listed
`manager_session`. The permit's refusal and the delivered fold both decide through it.
`earlier_session(sprint, session_ids)` is the session a takeover resumes: the one of `session_ids` and
the sprint's `manager_session` that `is_manager_session` admits (the lowest id when several), so a later
session of the same name never stands in for the launched one; None when none is admitted.
`transcript_ids(config_dirs, short)` is the ids of the transcripts (`projects/<slug>/<id>.jsonl`) whose id
starts with the launched short id `short` (empty for a `short` that `launched_short_id` refuses), which
is how the full id of a launched manager that is no longer listed is found; the service adds them to the
candidates of `earlier_session`.

Failures are `LaunchFailed` with a one-line reason, the secret shown as `<secret>`: the host is
neither Linux nor macOS (`UNAVAILABLE_TEXT`), `the project root <root> is not a directory`, `cannot write the
manager's settings: <reason>`, `<program> is not installed`, `the launch did not return within
<n> s`, the last non-empty stderr line of a launch that failed, or `the launch exited <n>`.
The view never shows a reason as given: `plain_reason` maps it to one of `PLAIN_TEXTS` (a table of
substrings, in order, first hit wins), while the `manager.failed` row and the `console:
manager_failed` stderr line keep it as given.

Stopping. A stop command runs with `run_stop` (`run_in_own_group` in its own session, registered), and
`reap_stops()`, which the console calls as it closes, kills every one still in flight, so a hung stop
does not outlive a console restart whose launchd job leaves process groups alone (ADR-console-075);
managers are not touched. A withdrawal appends `goal.withdrawn` and the console then stops the manager's background
session (ADR-console-018), so a check that states a real goal still stops its test manager first and
the withdrawal's own stop finds nothing listed (ADR-console-016).
`stop_session(session_id, profile)` runs `claude-account run stop <short id>` under the session's own
profile (`client_environment`), within `STOP_TIMEOUT` seconds. The short id is the first eight
characters of the session id (`short_id`): the stop command accepts only the id the session listing
prints for a background session, and answers `No job matching '<id>'` to the full one. A failed stop
is `StopFailed` with a one-line reason: `claude-account is not installed`, `the stop did not return
within <n> s`, the last non-empty stderr line, or `the stop exited <n>`. `stop_listed(names,
registry, stop)` reads `registry()` fresh and calls `stop(session_id, profile)` for each listed
session whose name is in `names` (profile `default` when the record has none), attempts every one
even after a failure, then raises the first `StopFailed`; a name not listed needs no stop.
`stopper_for(platform)` is `stop_session` where `supported(platform)` (Linux and macOS), else None: the owner's stop
of a sprint (#892) uses it through the console service.
`remove_session(session_id, profile)` runs `claude-account run rm <short id>` under the session's
own profile within `REMOVE_TIMEOUT` seconds, and its failures are `RemoveFailed` (a `StopFailed`)
with the four reasons. `stop_listed(..., stopped)` appends each stop that succeeded as
`{"session_id", "profile"}` unless an unremoved entry for that id under that profile is already
there (a retry that stops the same id under another profile records it too).
`remove_stopped(stopped, remove)` removes each entry not marked `"removed": true`, marks each
success, tries every one and raises the first failure. `mark_removed` marks a removal made outside
`remove_stopped`, matching the entry by id and profile. Both loops call an optional `before()`
ahead of each call and let its exception end the loop; `finish_guard(clock, run_start, budget,
save)` is that `before` for a check's finish: it saves the check's state, then raises
`OutOfTime` when one more 60-second call could end past
`max(FINISH_LIMIT, budget + FINISH_SECONDS)` seconds of the run (590 with the default budget of
540), because verify-pending kills a run after 600. The verify checks use these to remove the
record of each test manager they stopped. The console's own withdrawal removes nothing
(ADR-console-018).

`run_in_own_group(argv, *, timeout, check=False, **kwargs)` is the one runner nudges and probes
share for a command started in its own session: a timeout kills the whole process group, not only
the immediate child, because the account wrapper waits for its Claude child. Any exception that
leaves the call (an interrupt included) also ends the group first. `run_streaming` is the same with a reader
thread that hands each line of the child's `stdout` to an `on_line` callback while the child runs (#2783).
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import queue
import re
import select
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from agent_tools.console import permission as permissions
from agent_tools.console import permit, sprint_env
from agent_tools.system import github_remote
from agent_tools.console.event_log import Event
from agent_tools.console.sessions import DEFAULT_PROFILE, ENDED, GONE, HOOK, PROFILE, SEEN, WORKING, account_name

if TYPE_CHECKING:
    from agent_tools.console.sprints import SprintState

CHOICE_FILE = "chosen-profile"

GOAL_MARK = "The goal: "
GOAL_PICTURES_HEADER = "The goal's pictures, in the order sent:"


def holds_pictures_header(goal: str) -> bool:
    """True when some line of `goal`, once stripped, is `GOAL_PICTURES_HEADER`, which only the console writes last."""
    return any(line.strip() == GOAL_PICTURES_HEADER for line in goal.splitlines())

PROMPT_LEAD = ("You are the manager of one sprint, started by the console. "
               'Run "sprint contract" first and follow what it prints. ' + GOAL_MARK)
TAKEOVER_LEAD = ("You take over one sprint whose manager is gone, started by the console. "
                 "Its earlier conversation could not be continued, so you start fresh: "
                 "say so in the status line of your first report. "
                 'Run "sprint contract" first, then "sprint recap", and follow what they print. '
                 + GOAL_MARK)
RESUME_LEAD = ("The console resumed this conversation because the manager's session had stopped "
               "while the sprint had work. You are still the manager of this sprint, and the "
               "orders, answers and decisions above still hold. "
               'Run "sprint contract" first, then "sprint recap", and follow what they print. '
               + GOAL_MARK)
RESUME_REFUSED = "No conversation found"
ID_ENV = sprint_env.ID_ENV
SECRET_ENV = sprint_env.SECRET_ENV
ROOT_ENV = "CONSOLE_SPRINT_ROOT"
# A manager's session compacts its conversation at this many tokens (the owner's rule of 30 Nov 2026: a manager's
# session never goes above 400k of context). Every turn re-reads the whole conversation, so an 875k session made
# each turn cost several times a compacted one. Claude Code reads the window from this variable at launch.
COMPACT_ENV = "CLAUDE_CODE_AUTO_COMPACT_WINDOW"
COMPACT_TOKENS = 400_000
ACCOUNT_ENV = "CLAUDE_ACCOUNT"
LAUNCH_TIMEOUT = 60
STOP_TIMEOUT = 60
CANCEL_POLL_SECONDS = 0.25
REMOVE_TIMEOUT = 60
FINISH_LIMIT = 590
FINISH_SECONDS = 50
SHORT_ID_LENGTH = 8
SHORT_ID = re.compile(r"[0-9a-f]{8}")
_BACKGROUNDED = re.compile(r"backgrounded · ([0-9a-f]{8})(?: · .*)?")
_ESCAPE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
SETTINGS_SUFFIX = ".settings.json"
PERMIT_COMMAND = "sprint permit"
LANDED_COMMAND = "sprint permit --landed"
PERMIT_TIMEOUT = 60
LANDED_TIMEOUT = 30
PROMPT_COMMAND = "sprint permit --prompt"
PROMPT_HOLD_SECONDS = 600
PROMPT_POLL_SECONDS = 2
PROMPT_TIMEOUT = 660
ENV_SPELLINGS = tuple(spelling for spelling in permit.SCRUB_PREFIXES if spelling.startswith("env -u"))
MERGE_STRATEGY = "merge"
MANAGER_DENY = tuple(
    rule for prefix in ("", *ENV_SPELLINGS)
    for rule in (f"Bash({prefix}gh pr merge --admin*)", f"Bash({prefix}gh pr merge * --admin*)")
) + ("Bash(release transaction abandon*)",)
LAUNCH_TOOLS = ("bash", "dirname", "mkdir", "chmod", "ln", "systemd-run")

OUT_OF_TIME_TEXT = "this run has no time left for the next stop or removal"
REFUSAL = ("Nobody watches this session, so the permission prompt was refused: do the step "
           "another way that needs no permission, or bring the choice to the owner with "
           "`sprint ask`, marking the question `owner_only`.")

UNAVAILABLE_TEXT = "managers are not available on this host yet"
FAILED_TEXT = "could not start a manager"
ACCOUNT_OUT_PREFIX = "its account has no allowance left"
ACCOUNT_OUT_TEXT = ACCOUNT_OUT_PREFIX + " until"
ACCOUNT_OUT_UNKNOWN_TEXT = ACCOUNT_OUT_PREFIX + ", reset time unknown"
NO_ACCOUNT_REASON = "no_account"
NO_ACCOUNT_TEXT = "no account is signed in and included to run it"
MISSING_TEXT = "the manager is not running"

# The plain words a failed launch is shown with (ADR-console-042: never "stalled", which
# "installed" holds, so the missing-program text avoids that word).
UNTRUSTED_TEXT = "this account does not trust the project's folder"
NOT_INSTALLED_TEXT = "a program the manager needs is missing on this host"
SLOW_TEXT = "the launch did not answer in time"
NO_FOLDER_TEXT = "the project's folder is missing"
SETTINGS_TEXT = "the console could not write the manager's settings"
SECRET_TEXT = "the sprint's secret is missing"
REFUSED_TEXT = "the client refused to start the manager"
PLAIN_TEXTS: tuple[str, ...] = (
    UNTRUSTED_TEXT, NOT_INSTALLED_TEXT, SLOW_TEXT, NO_FOLDER_TEXT, SETTINGS_TEXT, SECRET_TEXT,
    REFUSED_TEXT, UNAVAILABLE_TEXT)

_PLAIN_TABLE = (
    ("not trusted", UNTRUSTED_TEXT),
    ("is not installed", NOT_INSTALLED_TEXT),
    ("did not return within", SLOW_TEXT),
    ("is not a directory", NO_FOLDER_TEXT),
    ("write the manager's settings", SETTINGS_TEXT),
    ("secret is missing", SECRET_TEXT),
)

# `AGENT_PLATFORM_ROOT` is the console launcher's own package root: a session's commands set it
# again through their launchers, and a source-run child must read `$HOME`'s manifest (ADR-system-005).
_DROPPED_ENV = ("CLAUDE_CONFIG_DIR", ID_ENV, SECRET_ENV, ROOT_ENV, "AGENT_PLATFORM_ROOT")


def plain_reason(reason: str | None) -> str:
    """The plain words for a failed launch's reason: always a member of `PLAIN_TEXTS`.

    A case-insensitive substring test over `_PLAIN_TABLE` in order, first hit wins; then
    `UNAVAILABLE_TEXT` by equality; anything else, `None` included, is `REFUSED_TEXT`. The reason
    itself is never returned, so a path or a client's words cannot reach the view.
    """
    if reason is None:
        return REFUSED_TEXT
    lowered = reason.lower()
    for needle, text in _PLAIN_TABLE:
        if needle in lowered:
            return text
    return UNAVAILABLE_TEXT if reason == UNAVAILABLE_TEXT else REFUSED_TEXT


class LaunchFailed(Exception):
    """The manager did not start; `str` is the one-line reason."""


class ResumeRefused(LaunchFailed):
    """The client found no conversation to resume, so it started no session."""


class StopFailed(Exception):
    """A manager's background session could not be stopped; `str` is the one-line reason."""


class RemoveFailed(StopFailed):
    """A stopped session's record could not be removed; `str` is the one-line reason."""


class OutOfTime(Exception):
    """A run has no time left for the next stop or removal (not a `StopFailed`)."""


@dataclass(frozen=True)
class Launch:
    sprint_id: str
    project_id: str
    cwd: str
    profile: str
    session_name: str
    prompt: str
    settings: Path
    env: Mapping[str, str] = field(repr=False)
    takeover: bool = False
    seen_after: int = 0
    permission: permissions.Permission = permissions.FALLBACK
    allow: tuple[str, ...] = ()
    resume: str | None = None
    fallback: str | None = None
    recorded: bool = False


@dataclass(frozen=True)
class Wait:
    """Where a manager waits: until `until` (None: no reset known); `reason` is `NO_ACCOUNT_REASON` when it waits for an
    account that is signed in and included, not for one to come back from out of allowance."""
    until: str | None
    reason: str | None = None


def session_name(project_id: str, sprint_id: str) -> str:
    return f"{project_id} sprint {sprint_id}"


def settings_path(directory: Path, sprint_id: str) -> Path:
    return directory / (sprint_id + SETTINGS_SUFFIX)


def remove_settings(directory: Path, sprint_id: str) -> None:
    settings_path(directory, sprint_id).unlink(missing_ok=True)


def new_launch(sprint_id: str, project_id: str, goal: str, root: str, profile: str,
               secret: str, settings_dir: Path, takeover: bool = False,
               seen_after: int = 0, notices: str = "",
               permission: permissions.Permission = permissions.FALLBACK,
               allow: tuple[str, ...] = (), resume: str | None = None,
               unheld: str = "", goal_pictures: Sequence[str] = ()) -> Launch:
    if resume is not None and not takeover:
        raise ValueError("a resume launch is a takeover launch")
    blocks = [block for block in (notices, unheld) if block]

    ending = "\n\n" + "\n".join(
        [GOAL_PICTURES_HEADER, *(f"{n}. {path}" for n, path in enumerate(goal_pictures, 1))]
    ) if goal_pictures or holds_pictures_header(goal) else ""

    def prompt_of(lead: str) -> str:
        if not blocks:
            return lead + goal + ending
        return (lead.removesuffix(GOAL_MARK).rstrip() + "\n\n" + "\n\n".join(blocks) + "\n\n"
                + GOAL_MARK + goal + ending)

    if resume is not None:
        lead, fallback = RESUME_LEAD, prompt_of(TAKEOVER_LEAD)
    else:
        lead, fallback = TAKEOVER_LEAD if takeover else PROMPT_LEAD, None
    return Launch(
        sprint_id=sprint_id, project_id=project_id, cwd=root, profile=profile,
        session_name=session_name(project_id, sprint_id),
        prompt=prompt_of(lead),
        settings=settings_path(settings_dir, sprint_id),
        env={ID_ENV: sprint_id, SECRET_ENV: secret, ROOT_ENV: root}, takeover=takeover,
        seen_after=seen_after, permission=permission, allow=allow, resume=resume,
        fallback=fallback)


def without_resume(launch: Launch) -> Launch:
    if launch.resume is None:
        return launch
    return dataclasses.replace(launch, resume=None, prompt=launch.fallback, fallback=None,
                               recorded=False)


def transcript_exists(config_dir: Path, session_id: str) -> bool:
    if not session_id or session_id in (".", "..") or "/" in session_id or "\0" in session_id:
        return False
    try:
        with os.scandir(config_dir / "projects") as entries:
            return any(os.path.isfile(os.path.join(entry.path, session_id + ".jsonl"))
                       for entry in entries)
    except OSError:
        return False


def checked_resume(launch: Launch, config_dirs: Iterable[Path]) -> Launch:
    if launch.resume is None:
        return launch
    for config_dir in config_dirs:
        if account_name(config_dir) == launch.profile:
            return launch if transcript_exists(config_dir, launch.resume) \
                else without_resume(launch)
    return without_resume(launch)


def launch_or_fresh(launcher: Callable[[Launch], object],
                    launch: Launch) -> tuple[Launch, object]:
    try:
        return launch, launcher(launch)
    except ResumeRefused:
        if launch.resume is None:
            raise
    fresh = without_resume(launch)
    return fresh, launcher(fresh)


def choose_profile(capacity: Mapping, last_use: Mapping[str, str], starter: str | None = None,
                   waiting: Collection[str] = frozenset()) -> str | Wait:
    if capacity["all_out"]:
        return Wait(capacity["resumes_at"])
    eligible, _ = _eligible(capacity, starter, waiting)
    considered = [entry for entry in eligible if _signin(entry) != "signed_out"]
    if (considered and all(entry["state"] == "out" for entry in considered)
            and not any(entry.get("pinned") and has_room(entry) for entry in capacity["profiles"])):
        until = [entry["out_until"] for entry in considered if entry["out_until"] is not None]
        return Wait(min(until) if until else None)
    chosen = session_profile(capacity, last_use, starter, waiting)
    return Wait(None, NO_ACCOUNT_REASON) if chosen is None else chosen


@dataclass(frozen=True)
class ProfileUse:
    last: Mapping[str, str]
    owner: Mapping[str, str]


def profile_use(events: Iterable[Event], use: ProfileUse | None = None) -> ProfileUse:
    last = dict(use.last) if use else {}
    owner = dict(use.owner) if use else {}
    for event in events:
        session_id = event.payload.get("session_id")
        if not isinstance(session_id, str):
            continue
        if event.kind == GONE:
            owner.pop(session_id, None)
            continue
        if event.kind not in (SEEN, HOOK, PROFILE):
            continue
        profile = event.payload.get("profile")
        if event.kind in (SEEN, PROFILE) and isinstance(profile, str):
            owner[session_id] = profile
        name = owner.get(session_id)
        if name is None:
            continue
        moment = _instant(event.at)
        if moment is None:
            continue
        known = _instant(last[name]) if name in last else None
        if known is None or moment > known:
            last[name] = event.at
    return ProfileUse(last=last, owner=owner)


def _instant(value) -> float | None:
    try:
        moment = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except (ValueError, TypeError, AttributeError):
        return None
    if moment.tzinfo is None:
        return None
    return moment.timestamp()


def _signin(entry: Mapping) -> str:
    return (entry.get("signin") or {}).get("state", "unknown")


def has_room(entry: Mapping) -> bool:
    return (entry["state"] in ("ok", "reset") and _signin(entry) != "signed_out"
            and not entry.get("excluded"))


def _account_owners(entry: Mapping, by_name: Mapping[str, Mapping]) -> frozenset[str]:
    """The logins that own any profile on the entry's account (#1344): its own and its aliases'."""
    names = [entry["profile"], *entry.get("same_account_as", ())]
    return frozenset(owner for name in names
                     if (owner := (by_name.get(name) or {}).get("owner")) is not None)


def _eligible(capacity: Mapping, starter: str | None, waiting: Collection[str]
              ) -> tuple[list[Mapping], Mapping[str, frozenset[str]]]:
    """The entries not excluded, not a duplicate and not kept for another login, with each one's owners.

    An account is a colleague's when any profile on it is (`_account_owners`); it is kept for
    `waiting` logins other than `starter`.
    """
    by_name = {entry["profile"]: entry for entry in capacity["profiles"]}
    live = [entry for entry in capacity["profiles"]
            if not (entry.get("excluded") or entry.get("duplicate_of"))]
    owners = {entry["profile"]: _account_owners(entry, by_name) for entry in live}
    kept = [entry for entry in live
            if not any(login in waiting and login != starter for login in owners[entry["profile"]])]
    return kept, owners


def colleague_account(capacity: Mapping, profile: str) -> bool:
    """Whether `profile`'s account is a colleague's (#1344): any profile on it has an owner."""
    by_name = {entry["profile"]: entry for entry in capacity["profiles"]}
    entry = by_name.get(profile)
    return entry is not None and bool(_account_owners(entry, by_name))


def session_profile(capacity: Mapping, last_use: Mapping[str, str], starter: str | None = None,
                    waiting: Collection[str] = frozenset(), own_first: bool = False) -> str | None:
    """The profile a new session starts under: the pinned one with room, else the `starter`'s own account with room, else the best with room.

    With `own_first` the `starter`'s own account with room is chosen ahead of the pin (a guest's question is asked
    on their own account whenever it has room, ADR-console-136); the pin, then the pool, serve one with none.
    """
    live = [entry for entry in capacity["profiles"]
            if not (entry.get("excluded") or entry.get("duplicate_of"))]
    entries, owners = _eligible(capacity, starter, waiting)
    own_room = own_first and starter is not None and any(
        has_room(entry) and starter in owners[entry["profile"]] for entry in entries)
    if not own_room:
        for entry in live:
            if entry.get("pinned") and has_room(entry):
                return entry["profile"]
    room = [entry for entry in entries if has_room(entry)]
    if room:
        own = [entry for entry in room
               if starter is not None and starter in owners[entry["profile"]]]
        room = own or room
        def key(entry):
            return (entry["week_left"] if entry["week_left"] is not None else -1,
                    entry["five_hour_left"] if entry["five_hour_left"] is not None else -1)
        best = max(key(entry) for entry in room)
        return min(entry["profile"] for entry in room if key(entry) == best)
    signed_in = [entry["profile"] for entry in entries if _signin(entry) == "signed_in"
                 and (not owners[entry["profile"]] or starter in owners[entry["profile"]])]
    if signed_in:
        def rank(name):
            instant = _instant(last_use.get(name))
            return (instant is not None, instant or 0.0)
        best = max(rank(name) for name in signed_in)
        return min(name for name in signed_in if rank(name) == best)
    return None


def write_choice(path: Path, profile: str | None) -> None:
    """Replace the file at `path` with `profile` and a newline; remove it for None. `OSError` propagates."""
    if profile is None:
        path.unlink(missing_ok=True)
        return
    temporary = None
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=".tmp")
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(profile + "\n")
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)


def read_choice(path: Path) -> str | None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    return (lines[0].strip() or None) if lines else None


def account_out_text(until: str | None, reason: str | None = None) -> str:
    """The row's words for a manager waiting on its account's reset (issue 2400): `ACCOUNT_OUT_TEXT`, which ends at
    "until" and so is shown only with its time beside it, when the reset time `until` is known, else
    `ACCOUNT_OUT_UNKNOWN_TEXT`; `NO_ACCOUNT_TEXT` when the `reason` of the wait is `NO_ACCOUNT_REASON`."""
    if reason == NO_ACCOUNT_REASON:
        return NO_ACCOUNT_TEXT
    return ACCOUNT_OUT_TEXT if until is not None else ACCOUNT_OUT_UNKNOWN_TEXT


def quota_wait(capacity: Mapping, profile: str | None) -> Wait | None:
    """Where a manager on `profile` waits for quota (#929): `Wait(out_until)` when `capacity`
    holds an entry for `profile` whose `state` is `out`, else None (no profile, an unknown one or
    one that has room)."""
    for entry in capacity["profiles"]:
        if entry["profile"] == profile:
            return Wait(entry["out_until"]) if entry["state"] == "out" else None
    return None


def supported(platform: str) -> bool:
    return platform.startswith("linux") or platform == "darwin"


def launch_tools(platform: str) -> tuple[str, ...]:
    if platform.startswith("linux"):
        return LAUNCH_TOOLS
    if platform == "darwin":
        return tuple(tool for tool in LAUNCH_TOOLS if tool != "systemd-run")
    return ()


def launch_command(launch: Launch, platform: str) -> list[str] | None:
    if not supported(platform):
        return None
    resuming = ["--resume", launch.resume] if launch.resume else []
    options = [] if launch.recorded else ["--name", launch.session_name,
                                          "--settings", str(launch.settings)]
    client = ["claude-account", "run", *resuming, "--bg", *options, launch.prompt]
    if not platform.startswith("linux"):
        return client
    return ["systemd-run", "--user", "--scope", "--quiet", "--collect",
            f"--description=agent manager {launch.session_name}", "--", *client]


def stopper_for(platform: str) -> Callable[[str, str], None] | None:
    return stop_session if supported(platform) else None


def launcher_for(platform: str) -> Callable[[Launch], str | None] | None:
    return run_launch if supported(platform) else None


def allow_rules(slug: str | None, strategy: str | None, delete_branch: bool) -> tuple[str, ...]:
    """The allow rules a manager's settings carry, from the project's facts (#1592, ADR-console-102).

    The merge rule needs a valid slug and the strategy `merge`, and ends `--delete-branch` when the binding
    deletes the branch; the rerun rule needs a valid slug; the release run needs neither. The merge and
    rerun rules come bare and behind each `ENV_SPELLINGS` member. A rule's `*` admits more than the grant,
    and the permit hook decides every text a rule matches. A slug `SLUG_PATTERN` does not fullmatch, or
    another strategy, is never interpolated.
    """
    valid = isinstance(slug, str) and github_remote.SLUG_PATTERN.fullmatch(slug) is not None
    prefixes = ("", *ENV_SPELLINGS)
    rules: list[str] = []
    if valid and strategy == MERGE_STRATEGY:
        merge = f"gh pr merge * --repo {slug} --merge --match-head-commit *"
        if delete_branch is True:
            merge += " --delete-branch"
        rules += [f"Bash({prefix}{merge})" for prefix in prefixes]
    if valid:
        rules += [f"Bash({prefix}gh run rerun * --failed --repo {slug})" for prefix in prefixes]
    rules.append("Bash(release transaction run *)")
    return tuple(rules)


def settings_document(env: Mapping[str, str], permission: permissions.Permission,
                      allow: Sequence[str] = ()) -> dict:
    """The settings a manager's session runs under: its environment, no isolation guard, a Bash prompt held for the owner, the mode, the permit hooks, the allow rules and the deny rules."""
    refusal = json.dumps({"hookSpecificOutput": {
        "hookEventName": "PermissionRequest",
        "decision": {"behavior": "deny", "message": REFUSAL}}})
    return {"env": {**env, COMPACT_ENV: str(COMPACT_TOKENS)},
            "worktree": {"bgIsolation": "none"},
            "hooks": {
                "PermissionRequest": [{"hooks": [{
                    "type": "command",
                    "command": f"{PROMPT_COMMAND} || printf '%s\\n' {shlex.quote(refusal)}",
                    "timeout": PROMPT_TIMEOUT}]}],
                "PreToolUse": [{"matcher": "Bash", "hooks": [{
                    "type": "command", "command": PERMIT_COMMAND, "timeout": PERMIT_TIMEOUT}]}],
                "PostToolUse": [{"matcher": "Bash", "hooks": [{
                    "type": "command", "command": LANDED_COMMAND, "timeout": LANDED_TIMEOUT}]}]},
            "permissions": {"defaultMode": permission.mode, "deny": list(MANAGER_DENY),
                            **({"allow": list(allow)} if allow else {})}}


def write_settings(path: Path, env: Mapping[str, str], permission: permissions.Permission,
                   allow: Sequence[str] = ()) -> None:
    """Replace the file at `path` with `settings_document(env, permission, allow)`; `LaunchFailed` when it cannot be written."""
    document = json.dumps(settings_document(env, permission, allow))
    temporary = None
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(
            dir=path.parent, prefix=".", suffix=".tmp")
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(document)
        os.replace(temporary, path)
        temporary = None
    except OSError as error:
        raise LaunchFailed(
            f"cannot write the manager's settings: {error.strerror or error}") from error
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)


def client_environment(profile: str, environ: Mapping[str, str]) -> dict[str, str]:
    env = {key: value for key, value in environ.items() if key not in _DROPPED_ENV}
    env[ACCOUNT_ENV] = profile
    home = environ.get("HOME")
    if home:
        path = environ.get("PATH")
        env["PATH"] = f"{home}/.agents/bin" + (f":{path}" if path else "")
    return env


def run_in_own_group(argv: list[str], *, timeout: float, check: bool = False,
                     cancel: threading.Event | None = None,
                     **kwargs) -> subprocess.CompletedProcess:
    """`subprocess.run` for a command started with `start_new_session`: a timeout ends its whole group.

    `subprocess.run` kills only the immediate child, and the account wrapper waits for its Claude
    child instead of replacing itself, so the child would outlive the failure and could still send.
    A `cancel` event that is set (checked every `CANCEL_POLL_SECONDS`) ends the whole group the same
    way, and the call returns with the killed status once the group is reaped. The result carries
    what `communicate` returned (`stdout` and `stderr` for the streams that were piped, None for the
    others and after a cancel), so a caller that pipes `stdout` reads it from the result.
    """
    assert not check, "the caller reads the exit status"
    with subprocess.Popen(argv, **kwargs) as process:
        deadline = time.monotonic() + timeout
        out = err = None
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    _kill_group(process)
                    break
                remaining = deadline - time.monotonic()
                try:
                    out, err = process.communicate(
                        timeout=remaining if cancel is None else min(remaining, CANCEL_POLL_SECONDS))
                    break
                except subprocess.TimeoutExpired:
                    if deadline - time.monotonic() <= 0:
                        _kill_group(process)
                        raise
        except BaseException:
            # An interrupt never reaches a child in its own session, and `Popen` assumes it did.
            if process.returncode is None:
                _kill_group(process)
            raise
        return subprocess.CompletedProcess(argv, process.returncode, out, err)


READER_JOIN_SECONDS = 5.0
READER_POLL_SECONDS = 0.1


def run_streaming(argv: list[str], *, timeout: float, check: bool = False,
                  cancel: threading.Event | None = None,
                  on_line: Callable[[bytes], object] | None = None,
                  **kwargs) -> subprocess.CompletedProcess:
    """`run_in_own_group` that also hands each line of the child's piped `stdout` to `on_line` as it arrives.

    The child starts with `Popen` (the caller passes `start_new_session=True` and `stdout=subprocess.PIPE`). A reader thread
    keeps every line and queues it, and a second thread calls `on_line(line)` for each, newline included, while the child
    runs, so a slow `on_line` never delays the reading; an exception of `on_line` ends nothing and the line is still kept.
    The timeout and the `cancel` event end the whole group exactly as in `run_in_own_group` (`CANCEL_POLL_SECONDS`,
    `TimeoutExpired` on the timeout). After the child is reaped the reader gets `READER_JOIN_SECONDS` to reach the end of the
    pipe and is then told to stop (it polls every `READER_POLL_SECONDS`), so a grandchild that keeps the pipe open neither
    hangs the call nor keeps a thread; the callbacks get the same bound. The result carries the whole `stdout` read, whatever
    ended the child, and `stderr` None.
    """
    assert not check, "the caller reads the exit status"
    process = subprocess.Popen(argv, **kwargs)
    chunks: list[bytes] = []
    queued: queue.SimpleQueue = queue.SimpleQueue()
    stop = threading.Event()

    def keep(line: bytes) -> None:
        chunks.append(line)
        if on_line is not None:
            queued.put(line)

    def read() -> None:
        descriptor, pending = process.stdout.fileno(), b""
        try:
            while not stop.is_set():
                if not select.select([descriptor], [], [], READER_POLL_SECONDS)[0]:
                    continue
                data = os.read(descriptor, 65536)
                if not data:
                    break
                *whole, pending = (pending + data).split(b"\n")
                for line in whole:
                    keep(line + b"\n")
            if pending:
                keep(pending)
        finally:
            queued.put(None)

    def call() -> None:
        while (line := queued.get()) is not None:
            with contextlib.suppress(Exception):
                on_line(line)

    reader = threading.Thread(target=read, daemon=True) if process.stdout is not None else None
    caller = threading.Thread(target=call, daemon=True) if reader is not None and on_line is not None else None
    try:
        for thread in (reader, caller):
            if thread is not None:
                thread.start()
        deadline = time.monotonic() + timeout
        while True:
            if cancel is not None and cancel.is_set():
                _kill_group(process)
                break
            remaining = deadline - time.monotonic()
            try:
                process.wait(timeout=remaining if cancel is None else min(remaining, CANCEL_POLL_SECONDS))
                break
            except subprocess.TimeoutExpired:
                if deadline - time.monotonic() <= 0:
                    _kill_group(process)
                    raise
    except BaseException:
        if process.returncode is None:
            _kill_group(process)
        raise
    finally:
        if reader is not None:
            reader.join(READER_JOIN_SECONDS)
            stop.set()
            reader.join(READER_POLL_SECONDS * 10)
            if caller is not None:
                caller.join(READER_JOIN_SECONDS)
        if process.stdout is not None and (reader is None or not reader.is_alive()):
            process.stdout.close()
    return subprocess.CompletedProcess(argv, process.returncode, b"".join(chunks) if reader else None, None)


def _kill_group(process: subprocess.Popen) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):  # gone, or only zombies left (macOS)
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


_STOPS_LOCK = threading.Lock()
_STOPS: set[threading.Event] = set()


def run_stop(argv: list[str], *, timeout: float, check: bool = False, **kwargs) -> subprocess.CompletedProcess:
    """`run_in_own_group` for a stop command, registered so `reap_stops` can end it.

    A stop in the console's own process group would survive the console on macOS, where the
    console's launchd job sets `AbandonProcessGroup` for the sake of its managers, and no timeout
    would be left to end it; in its own group it is one the console can find and kill.
    """
    cancel = threading.Event()
    with _STOPS_LOCK:
        _STOPS.add(cancel)
    try:
        return run_in_own_group(argv, timeout=timeout, check=check, cancel=cancel,
                                start_new_session=True, **kwargs)
    finally:
        with _STOPS_LOCK:
            _STOPS.discard(cancel)


def reap_stops(wait: float = 2.0) -> None:
    """End every stop command in flight (its whole group), waiting up to `wait` seconds for each to be reaped.

    The console calls it as it closes; the managers themselves are not touched.
    """
    with _STOPS_LOCK:
        pending = set(_STOPS)
    for cancel in pending:
        cancel.set()
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        with _STOPS_LOCK:
            if not pending & _STOPS:
                return
        time.sleep(0.02)


def printed_short_id(text: str) -> str | None:
    """The short id of the one `backgrounded · <id>` line `claude --bg` printed, else None."""
    found = {match[1] for line in text.splitlines()
             if (match := _BACKGROUNDED.fullmatch(_ESCAPE.sub("", line).strip()))}
    return found.pop() if len(found) == 1 else None


def launched_short_id(value: object) -> str | None:
    """`value` when it is a short id in `SHORT_ID`'s form, else None."""
    return value if isinstance(value, str) and SHORT_ID.fullmatch(value) else None


def short_id_mark(printed: object) -> dict[str, str]:
    """The `short_id` member of a `manager.started` row for what the launch printed, else none."""
    launched = launched_short_id(printed)
    return {} if launched is None else {"short_id": launched}


def is_manager_session(sprint: "SprintState", session_id: str) -> bool:
    """Whether `session_id` is the sprint's manager: the launched short id decides, else the listing."""
    if sprint.manager_short_id is not None:
        return isinstance(session_id, str) and short_id(session_id) == sprint.manager_short_id
    return sprint.manager_session is not None and session_id == sprint.manager_session


def _recency(session) -> int:
    """When the session's state was last asserted: `state_ms`, else its `last_at` (0 when that is no time)."""
    if session.state_ms is not None:
        return session.state_ms
    try:
        return int(datetime.fromisoformat(session.last_at).timestamp() * 1000)
    except (TypeError, ValueError):
        return 0


def _carrying(sprint: "SprintState", listed: Iterable) -> list:
    """The unended sessions of `listed` carrying the sprint's manager name, whatever their rank."""
    name = session_name(sprint.project_id, sprint.sprint_id)
    return [s for s in listed if s.name == name and s.state != ENDED]


def live_sessions(sprint: "SprintState", listed: Iterable) -> list:
    """The unended sessions of `listed` carrying the sprint's manager name that a move may resume (issue 2539): each working
    one, else the newest by `state_ms` (`last_at` without one), every session of that time when several tie. They pick the
    session a move resumes only; which account the manager runs under is `live_profile`'s check over every unended session
    of the name, whatever its rank (issue 2568)."""
    mine = _carrying(sprint, listed)
    working = [s for s in mine if s.state == WORKING]
    if working or not mine:
        return working
    newest = max(_recency(s) for s in mine)
    return [s for s in mine if _recency(s) == newest]


UNKNOWN_PROFILE = "(unknown)"
"""The profile the service gives a listed session whose account it cannot tell (`ConsoleService._accounted`): no account
name (`claude-account` takes `a-z`, `0-9`, `-`, `_`), so it never names a capacity entry. A session whose `profile` is
None says nothing about its account (a derivation given sessions with no profile reads the record's)."""


def live_profile(sprint: "SprintState", listed: Iterable) -> str | None:
    """The account the sprint's manager runs under (issue 2539), None with no manager or when it is not known.

    With no unended session of its name in `listed`, or none that says which account it runs under (`profile` None), it
    is the profile of the `manager.started` row. Otherwise it is the one profile every unended session of the name gives,
    whatever its rank (issue 2568: an older idle session on another account is a session the manager may still resume),
    and None (unknown: no move, no Move offer, no wait read from the record) when two of them name different profiles or
    one has the `UNKNOWN_PROFILE` (the service gives a session that, when no listing shows it either)."""
    if sprint.manager is None:
        return None
    profiles = {s.profile for s in _carrying(sprint, listed)}
    if profiles <= {None}:
        return sprint.manager.profile
    profiles.discard(None)
    return profiles.pop() if len(profiles) == 1 and UNKNOWN_PROFILE not in profiles else None


def live_session(sprint: "SprintState", listed: Iterable) -> str | None:
    """The id of the session the manager runs as (issue 2539), the one a move resumes: the newest of `live_sessions`
    when its account is known, else None."""
    pool = live_sessions(sprint, listed)
    if not pool or live_profile(sprint, listed) is None:
        return None
    return max(pool, key=lambda s: (_recency(s), s.session_id)).session_id


def listed_working(listed: Iterable) -> bool:
    """Whether a session of `listed` (the sprint's listed manager sessions) is working (issue 2539)."""
    return any(s.state == WORKING for s in listed)


def earlier_session(sprint: "SprintState", session_ids: Iterable[str]) -> str | None:
    """The earlier manager's full session id among `session_ids` and the sprint's `manager_session`, else None."""
    known = {*session_ids, sprint.manager_session} - {None}
    return next((found for found in sorted(known) if is_manager_session(sprint, found)), None)


def transcript_ids(config_dirs: Iterable[Path], short: str | None) -> set[str]:
    """The ids of the sessions with a transcript under `config_dirs` whose id starts with the launched `short` id."""
    if launched_short_id(short) is None:
        return set()
    found: set[str] = set()
    for config_dir in config_dirs:
        try:
            found.update(path.stem for path in config_dir.glob(f"projects/*/{short}*.jsonl")
                         if path.is_file())
        except OSError:
            continue
    return found


def run_launch(launch: Launch, *, platform: str = sys.platform, run=None,
               environ: Mapping[str, str] = os.environ) -> str | None:
    secret = launch.env[SECRET_ENV]

    def fail(reason: str, kind: type[LaunchFailed] = LaunchFailed) -> LaunchFailed:
        return kind(reason.replace(secret, "<secret>") if secret else reason)

    argv = launch_command(launch, platform)
    if argv is None:
        raise fail(UNAVAILABLE_TEXT)
    if not Path(launch.cwd).is_dir():
        raise fail(f"the project root {launch.cwd} is not a directory")
    try:
        write_settings(launch.settings, launch.env, launch.permission, launch.allow)
    except LaunchFailed as error:
        raise fail(str(error)) from error
    env = client_environment(launch.profile, environ)
    if run is None:
        # On macOS the account wrapper waits for its client; a timeout must end that whole group,
        # or the client could still start a manager after the failure is recorded.
        run = run_in_own_group if platform == "darwin" else subprocess.run
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            result = run(argv, cwd=launch.cwd, env=env, stdin=subprocess.DEVNULL,
                         stdout=out, stderr=err, start_new_session=True,
                         timeout=LAUNCH_TIMEOUT, check=False)
        except FileNotFoundError as error:
            raise fail(f"{argv[0]} is not installed") from error
        except subprocess.TimeoutExpired as error:
            raise fail(f"the launch did not return within {LAUNCH_TIMEOUT} s") from error
        out.seek(0)
        stdout = out.read().decode("utf-8", errors="replace")
        err.seek(0)
        stderr = err.read().decode("utf-8", errors="replace")
    if result.returncode != 0:
        lines = [line.strip() for line in stderr.splitlines() if line.strip()]
        refused = launch.resume is not None and bool(lines) and RESUME_REFUSED in lines[-1]
        raise fail(lines[-1] if lines else f"the launch exited {result.returncode}",
                   ResumeRefused if refused else LaunchFailed)
    return printed_short_id(stdout)


def short_id(session_id: str) -> str:
    return session_id[:SHORT_ID_LENGTH]


def stop_session(session_id: str, profile: str, *, run=run_stop,
                 environ: Mapping[str, str] = os.environ) -> None:
    argv = ["claude-account", "run", "stop", short_id(session_id)]
    with tempfile.TemporaryFile() as err:
        try:
            result = run(argv, env=client_environment(profile, environ),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err,
                         timeout=STOP_TIMEOUT, check=False)
        except FileNotFoundError:
            raise StopFailed(f"{argv[0]} is not installed") from None
        except subprocess.TimeoutExpired:
            raise StopFailed(f"the stop did not return within {STOP_TIMEOUT} s") from None
        err.seek(0)
        stderr = err.read().decode("utf-8", errors="replace")
    if result.returncode != 0:
        lines = [line.strip() for line in stderr.splitlines() if line.strip()]
        raise StopFailed(lines[-1] if lines else f"the stop exited {result.returncode}")


def remove_session(session_id: str, profile: str, *, run=subprocess.run,
                   environ: Mapping[str, str] = os.environ) -> None:
    argv = ["claude-account", "run", "rm", short_id(session_id)]
    with tempfile.TemporaryFile() as err:
        try:
            result = run(argv, env=client_environment(profile, environ),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err,
                         timeout=REMOVE_TIMEOUT, check=False)
        except FileNotFoundError:
            raise RemoveFailed(f"{argv[0]} is not installed") from None
        except subprocess.TimeoutExpired:
            raise RemoveFailed(f"the removal did not return within {REMOVE_TIMEOUT} s") from None
        err.seek(0)
        stderr = err.read().decode("utf-8", errors="replace")
    if result.returncode != 0:
        lines = [line.strip() for line in stderr.splitlines() if line.strip()]
        raise RemoveFailed(lines[-1] if lines else f"the removal exited {result.returncode}")


def stop_listed(names, registry: Callable[[], Mapping],
                stop: Callable[[str, str], None], stopped: list | None = None,
                before: Callable[[], None] | None = None) -> None:
    wanted = set(names)
    failure = None
    for observation in registry().values():
        if observation.name in wanted:
            profile = observation.profile or DEFAULT_PROFILE
            if before is not None:
                before()
            try:
                stop(observation.session_id, profile)
            except StopFailed as error:
                failure = failure or error
                continue
            if stopped is not None and not any(
                    entry["session_id"] == observation.session_id
                    and entry["profile"] == profile and not entry.get("removed")
                    for entry in stopped):
                stopped.append({"session_id": observation.session_id, "profile": profile})
    if failure is not None:
        raise failure


def remove_stopped(stopped: list, remove: Callable[[str, str], None],
                   before: Callable[[], None] | None = None) -> None:
    failure = None
    for entry in stopped:
        if entry.get("removed"):
            continue
        if before is not None:
            before()
        try:
            remove(entry["session_id"], entry["profile"])
        except StopFailed as error:
            failure = failure or error
            continue
        entry["removed"] = True
    if failure is not None:
        raise failure


def mark_removed(stopped: list, session_id: str, profile: str) -> None:
    for entry in stopped:
        if (entry["session_id"] == session_id and entry["profile"] == profile
                and not entry.get("removed")):
            entry["removed"] = True
            return
    stopped.append({"session_id": session_id, "profile": profile, "removed": True})


def finish_guard(clock: Callable[[], float], run_start: float, budget: float,
                 save: Callable[[], None]) -> Callable[[], None]:
    def before() -> None:
        save()
        limit = max(FINISH_LIMIT, budget + FINISH_SECONDS)
        if clock() - run_start + max(STOP_TIMEOUT, REMOVE_TIMEOUT) > limit:
            raise OutOfTime(OUT_OF_TIME_TEXT)

    return before
