"""`omlx-memory-watch`: the eleven-m5 memory watcher, one sample per run.

`omlx-memory-watch sample --state-dir DIR --floor-gib N --others-budget-gib N
--unowned-alert-gib N --verify-alert-gib N --omlx-jetsam-priority N --host NAME [--label org.nixos.omlx]
[--health-url URL] [--vm-stat PATH] [--sysctl PATH] [--launchctl PATH] [--ps PATH] [--cpu-ps PATH] [--footprint PATH]
[--hdiutil PATH] [--slot-history FILE] [--colima-pid-file FILE] [--alert-settings FILE] [--alert-log FILE] [--telegram-api URL] [--census-record FILE] [--starts-record FILE]
[--now ISO8601]` takes one reading of the host and
records it. Used memory is (anonymous pages - purgeable pages + wired pages + compressor pages)
x the page size of `vm_stat`; available is `hw.memsize` minus used. A model is loaded when the
health URL (read without any proxy, 5 s) answers `engine_pool.loaded_count >= 1`. The oMLX
footprint is `phys_footprint` of `footprint -p <pid>` for the pid `launchctl print
system/<label>` shows, unknown when that is missing or fails; the memory of everything else is
used minus that footprint, counted only on a loaded sample whose footprint is known. CI jobs
are the `Runner.Worker` processes of `ps -axwwo pid=,args=` (the `ww` keeps a ps whose output is not a
terminal from cutting the args), every user's, since a job runs under a runner account and other accounts'
processes show as `(name)`.

`DIR/memory-watch.json` (mode 0600 in a 0700 directory, replaced atomically) holds the day's
`since`, `day`, `peak_used_bytes`, `peak_others_bytes`, `peak_omlx_bytes`,
`min_available_bytes`, `samples`, `loaded_samples`, `min_loaded_available_bytes`,
`peak_ci_jobs`, `jetsam_exits`, `jetsam_exit_ats` (the sample time of each of those exits, in order; a state an
older watcher wrote has fewer times than exits, which a reader takes as not dated), `jetsam_exit_earliest_ats` (for
each of those exits the time of the sample before it, the earliest the exit could have happened: an exit is learned
of at the next sample, so a gap between samples leaves it anywhere between the two; the exit's own time when no sample
came before), `omlx_runs`, `omlx_jetsam_priority`,
`low_memory_open` and
`pending` (alerts not yet delivered, each `{kind, text, logged}`). `DIR/memory-peaks.jsonl`
gets one line per finished day: `day`, the peaks and minimum in GiB (null where unmeasured),
`others_budget_gib`, `over_budget`, `jetsam_exits`, `jetsam_exit_ats`, `jetsam_exit_earliest_ats`, `peak_ci_jobs`, `samples`,
`loaded_samples`, `min_loaded_available_gib`, `floor_gib`, `omlx_jetsam_priority` and
`declared_jetsam_priority`, then `peak_fseventsd_gib` and `fseventsd_restarts`, then for each of
`sys_footprint`, `process_footprint`, `unowned`, `wired`, `anonymous`, `compressions` and `verify` a
`peak_<name>_gib` and a `peak_<name>_at` (the first sample, as ISO 8601, that held that peak; null
where unmeasured; for `verify` the largest single verify-run tree and the run's own peak time, kept
only on its local day; the first sample after midnight also folds a run whose peak was on the finished
day into that day's line, where it counts as one of its `verify_runs`; a run read later whose peak
was on another day is in its event and alert only and counts in no `verify_runs`), `peak_owners` (the day's five
largest `{name, pid, gib, at}`), `census_samples`, `records_since` and `verify_runs` (the verify runs
read that day), then `peak_user_pct` and `peak_user_at` (likewise `system` and `idle`: the highest share and the
first sample that held it, null where no sample had a share), `peak_cpu_processes` (the day's ten largest
`{name, pid, pct, at}`), then `peak_python_starts`, `peak_python_starts_minute`, `top_start_parents`,
`starts_minutes_covered` and `starts_stale_samples` (the python start-ups; see `agent_tools.hosts.omlx_cpu_watch`). The state keeps them in `cpu_peaks` and `peak_cpu_processes`, reset each day, and the last
tick counts in `cpu_ticks_seen`, carried across days and replaced by every sample that read the ticks.

Each successful sample also appends one line to `DIR/samples/<day>.jsonl` (directory 0700, file 0600):
`at`, `used_bytes`, `available_bytes`, `loaded`, `omlx_bytes`, `ci_jobs`, `wired_bytes`,
`anonymous_bytes`, `compressions_bytes` (null when `vm_stat` prints no `Compressions` line), `compressor_bytes`,
`floor_kills` (the floor record's `kills`, null when the record was not read, so a line holds proof its floor
events were collected), then
`sys_footprint_bytes`, `process_footprint_bytes`, `unowned_bytes`, `top_owners`, `census_at` and
`census_seconds` and `census_skipped_reads`, which are null without a fresh census, then `user_pct`, `system_pct`, `idle_pct` and
`top_cpu` (the host's CPU split over the minute since the last sample and its ten busiest processes, `{name, pid, pct}`;
the shares are null on a first sample, after a reboot or when the ticks cannot be read, and the list is null when
`--cpu-ps` (default `/bin/ps`, `-axwwo pid=,%cpu=,comm=`) fails: neither is a failed reading; see `agent_tools.hosts.omlx_cpu_watch`),
then `python_starts` and `python_starts_by_parent` (the python start-ups of the minutes newly folded from `--starts-record`, null without a fresh record),
and last `events`, the list of changes since the previous
sample (RAM disks from `hdiutil info -plist`, the Colima VM from the pid in `--colima-pid-file`, default
`~/.colima/_lima/colima/vz.pid`, CI jobs and live `verify-slot run` processes from the ps listing, finished
verify runs from `--slot-history`, default the verify-slot history of the slot directory, and the floor kills
of the floor record). Their shapes and the baseline, unreadable-source and history-offset rules are in
`agent_tools.hosts.omlx_memory_events`; the watcher never takes a slot's lock. The state keeps what each
source last showed in `ci_pids_seen`, `vm_seen`, `ram_disks_seen`, `verify_live_seen` and `history_seen`.
RAM disks, CI jobs and live verify runs are snapshots: one that starts and ends between two samples is not
recorded. A failed `hdiutil`, an unreadable pid file or an unreadable history is not a failed reading. A census record with an `error` is unread; a missing, non-JSON or stale record is neither read nor unread, and a record counts once, by its `at` (`census_unread_at`). A census is fresh when its `error` is null,
its three figures are integers and its `at` is within 150 s of the sample. A finished day deletes the
files more than 14 days older than the new day. The state holds `census_peaks` (each figure's largest
`{bytes, at}`; a later equal value keeps the earlier time; the three vm figures fold on every sample,
the census figures only from a fresh census), `peak_owners` (each `(name, pid)` at its largest size,
earliest on a tie, the five largest kept), `census_samples` (samples with a fresh census), all three
reset each day, and `records_since`, the day of the first sample that kept them: it is set once and
carried across days, so a day rolled over from a state without it reports null. `records_since_at`,
that first sample's time, is kept with it for the post-deploy check. `verify_runs` (reset each day) counts
the `verify_run` events read that day except a run whose peak is dated on another day (a run with no peak
is counted in the day that reads it, as the line's description above says) and `verify_records_since` is the day of the first sample that kept them, set
once and carried across days like `records_since`, so an upgrade dates them from its own day. The state also keeps `last_sample`,
`{day, line}`, the last sample line: the state is replaced first and the line appended after, so a run
stopped between the two leaves the line in the state, and the next run appends it if the file does not
end with it before it reads anything else.

An alert is queued when the service's `runs` changed and its last exit reason is the memory
killer's (`jetsam`), and when available memory falls under the floor while a model is loaded
(`low_memory`, once per episode). `unowned_memory` is queued once per episode when a fresh census's
unowned memory is over `--unowned-alert-gib` (strictly); an unowned figure at or under the line closes
the episode, and a sample without a fresh census changes nothing. `census_unread` is queued once per
episode when two samples in a row (`census_unread_streak`) found an unread census: it carries the census's `error`,
the live process count per user and the five command lines held by the most processes with their counts, from one
`ps -axwwo user=,pid=,args=` listing (every user, credential arguments redacted) (`agent_tools.hosts.omlx_census_unread`; never `footprint`), or says the listing
failed, also when `ps` cannot run for the whole sample (the alert is then queued from the previous state, with no sample line). A fresh census ends the streak and the episode (`census_unread_open`), so a later run of two alerts again; an
unread census leaves every figure derived from the census null. `verify_tree` is queued once per
`verify_run` event whose `tree_peak_bytes` is an integer strictly over `--verify-alert-gib` (a finite
number above 0): each history line is read once, so a run alerts once, whatever day its peak belongs
to. It names the run's first three command words, with the value of a `NAME=value` word, a credential option or header replaced by
`<redacted>` (`agent_tools.hosts.omlx_census_unread.shown_words`, shared with `census_unread`) and any word cut to 60 characters, and its repository cut to 100. The first sample only
records a baseline for the other alerts. Each queued alert
is delivered through `agent_tools.hosts.host_alerts`, in order, before the state is written;
one that fails stays queued, is logged once and is retried by the next sample. A missing settings file
means alerts are not configured: the queue holds its alerts (`held`), the watch logs
`host alerts are not configured` to stderr once a day and the sample exits 0; an unreadable, wrongly
owned, too open or malformed file is still a refusal, on a sample with no alert too (exit 3). The settings are
read once per sample, without blocking on a FIFO; each delivery's own outcome says whether the file was
missing. Each queued alert carries `at`. Each sample drops a held alert older than 24 hours (or with no `at`)
with one line in the alert log, and keeps the newest of each kind per day with its `count`, before and after
delivery; the rules are in `agent_tools.hosts.omlx_alert_queue`. An alert that failed with settings present
(a refusal, a Telegram outage) is neither bounded nor expired: it is retried until sent. A restart alert the
reactive restart could not deliver for want of a settings file moves from its outbox to this queue, held.
When settings exist, held alerts standing for more than one are replaced by one `alert_backlog` summary alert.

`fseventsd --record FILE --limit-gib N [--min-restart-minutes 60] [--label com.apple.fseventsd]
[--launchctl PATH] [--footprint PATH] [--kill PATH] [--now ISO8601]` runs as root: it reads the
`pid` of `launchctl print system/<label>` and its `footprint`, and sends `kill -TERM` when the
footprint is known and over the limit (strictly) and the last restart is null or at least the
interval ago; over the limit inside the interval it holds. It replaces FILE (default
`/var/db/memory-watch/fseventsd.json`, directory 0755, file 0644, atomically) with `at`, `pid`,
`footprint_bytes` (null when unread), `limit_bytes`, `restarts`, `last_restart_at`, `held` and
`restart_failed`. Exit 1 when the kill fails (the record says `restart_failed`) or launchctl
shows no pid (no record). It never reads the alert settings and sends nothing: `sample
[--fseventsd-record FILE]` reads the record once per run, keeps `fseventsd_bytes`,
`peak_fseventsd_bytes`, `fseventsd_restarts_seen`, `fseventsd_restarts_today`,
`fseventsd_held_open` and `fseventsd_failed_open` in the state, writes `peak_fseventsd_gib` and
`fseventsd_restarts` to the day line, and queues `fseventsd_restarted` when `restarts` rose, and
`fseventsd_held` and `fseventsd_restart_failed` (the record says `restart_failed`) once per
episode each. A missing or non-JSON record is not a failed reading.

`census --record FILE [--footprint PATH] [--timeout-seconds N] [--now ISO8601]` runs as root: it
runs `footprint -a --sysFootprint --noCategories -j <path>`, with `<path>` inside a fresh private
temporary directory, and replaces FILE (default `/var/db/memory-watch/census.json`, directory 0755,
file 0644, atomically) with `at`, `seconds` (how long footprint took), `footprint_exit` (null when it
did not finish), `error` (null or text), `warnings` (the length of footprint's `warnings`),
`sys_footprint_bytes`, `process_footprint_bytes`, `unowned_bytes`, `processes`, `top_owners` (at
most five `{name, pid, bytes}`, largest first) and `skipped_reads` (the length of footprint's `errors`
list, the processes whose read failed; the unowned figure then includes their footprint). Unowned memory is `sys_footprint` minus footprint's own
`total footprint`, never a sum of the processes (which double-counts shared memory), and may be
negative. A report is a census when it is counted in bytes, carries both totals and has at least one
process, even when its `errors` list is not empty; footprint's exit code never decides on its own. Any other
outcome writes the record with `error` set and every figure null, prints `omlx-memory-watch: <error>`
to stderr and exits 1: `footprint timed out after <N> s`, `footprint could not run (<class>)` or
`footprint output not parseable (exit <code>)`.

`sample [--census-record FILE]` (default `/var/db/memory-watch/census.json`) reads the census record once per run.

`starts --owner NAME [--record FILE] [--poll-ms N]` runs as a root KeepAlive daemon and counts the python processes that start, by
parent command, replacing FILE (default `/var/db/memory-watch/starts.json`, mode 0600 owned by NAME, the sampler's account) each minute; `sample --starts-record FILE`
folds it into the sample line and the day line. The rules are in `agent_tools.hosts.omlx_cpu_watch`.

`sample [--floor-record FILE]` (default `/var/db/memory-watch/floor.json`, written by the root memory
floor daemon, which never writes this watcher's log or alerts) reads the floor record once per run
and keeps `floor_kills_seen`, `floor_unmet_seen`, `priority_unset_open` and `floor_log` (kill lines not yet printed) in
the state. Each `recent` entry whose `seq` is above `floor_kills_seen` queues one `memory_kill`
alert, in `seq` order, and puts its `kill_line` in `floor_log`; an entry with reason `pressure` and
`pressure_bytes` is worded by that figure (compressor plus unowned memory) and the record's
`pressure_line_bytes`, not as under the floor, and its `floor_kill` event carries `pressure_gib`; an entry with `unread_processes` (members whose footprint was unread, so `tree_bytes` is only the bytes measured) words its size as `<n> GiB measured, <u> unread`, adds ` unread_processes=<u>` to its `kill_line` and carries `unread_processes` in its event; `sample` prints `floor_log` to
stdout, the watch log, and empties it before the state is written. The first sight of the record
only sets `floor_kills_seen` to its `kills`. When the record's `omlx_pid` is launchctl's pid, its
`omlx_kernel_priority` is an integer, whatever `omlx_priority_resets` counts, that kernel priority is the
sample's `omlx_jetsam_priority`, the only source (launchctl's own `jetsam priority` field is never read,
so a missing or foreign record reads as null). A reading different from `--omlx-jetsam-priority` queues
`jetsam_priority_mismatch` (both values in the text) once per episode (`priority_mismatch_open`); a
matching reading closes the episode, a null one judges nothing. `omlx_priority_error` or `omlx_priority_resets` above 0
queues `jetsam_priority_unset` once per episode. Each `floor_unmet_recent` entry whose `seq` is above
`floor_unmet_seen` queues one `floor_unmet` alert, in `seq` order (the first sight only sets
`floor_unmet_seen` to `floor_unmets`, which a record without it counts as 0, so the first episode after
a healthy sample alerts). A missing or non-JSON record queues nothing.

With `--restart-command` (and the four `--restart-*` numbers) `sample` also runs `omlx_reactive_restart.step`
after `decide`: it restarts oMLX through that command once unowned plus compressor memory stays over the
trigger while the server serves no request. Its state is `omlx-restart.json` and its records are
`omlx-restarts.jsonl` in the state directory; the module docstring has the rules. Without the option
nothing of it is read or written. With `--card-repo OWNER/NAME` the card a restart deferred for 24 hours queues
is raised on that repository's forge by `omlx_restart_card` (one marked issue and one decision prompt, through `gh`);
without it no card is raised and the entry is dropped with one stderr line.

Exit 0: recorded, every alert delivered, recorded or held for want of a settings file. 3: recorded, at least
one alert refused (stderr `host alert not sent: <reason>`) or the restart state unreadable. 1: `vm_stat`, `sysctl`, `launchctl` or `ps` failed
or printed nothing parseable (stderr names it; nothing is written). 2: usage. A failed
`footprint` is not a failed reading.
"""

import argparse
import copy
import http.client
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path

from agent_tools.delivery import verify_history, verify_slot
from agent_tools.hosts import (
    host_alerts, omlx_alert_queue, omlx_census_unread, omlx_cpu_watch, omlx_memory_events, omlx_reactive_restart,
    omlx_restart_card,
)

GIB = 1024**3
PROG = "omlx-memory-watch"
FSEVENTSD_RECORD = "/var/db/memory-watch/fseventsd.json"
FSEVENTSD_LABEL = "com.apple.fseventsd"
FSEVENTSD_MINUTES = 60
FSEVENTSD_DEFAULTS = {
    "fseventsd_bytes": None, "peak_fseventsd_bytes": None, "fseventsd_restarts_seen": None,
    "fseventsd_restarts_today": 0, "fseventsd_held_open": False, "fseventsd_failed_open": False,
}
CENSUS_RECORD = "/var/db/memory-watch/census.json"
CENSUS_TIMEOUT = 50
CENSUS_FRESH_SECONDS = 150
SAMPLE_DAYS = 14
SAMPLES_DIR = "samples"
PEAK_FIGURES = ("sys_footprint", "process_footprint", "unowned", "wired", "anonymous", "compressions", "verify")
CENSUS_DEFAULTS = {
    "census_peaks": {}, "peak_owners": [], "census_samples": 0, "records_since": None, "records_since_at": None,
    "unowned_open": False, "last_sample": None, "census_unread_streak": 0, "census_unread_open": False,
    "census_unread_at": None,
}
VERIFY_DEFAULTS = {"verify_runs": 0, "verify_records_since": None}
TOP_OWNERS = 5
UNREAD_ALERT_SAMPLES = 2
FLOOR_RECORD = "/var/db/memory-watch/floor.json"
FLOOR_DEFAULTS = {"floor_kills_seen": None, "floor_unmet_seen": None, "priority_unset_open": False, "priority_mismatch_open": False,
                  "floor_log": []}
ALERT_DEFAULTS = {"alerts_unconfigured_day": None}
JETSAM_DEFAULTS = {"jetsam_exit_ats": [], "jetsam_exit_earliest_ats": []}
COLIMA_PID_FILE = ".colima/_lima/colima/vz.pid"
PID_FILE_BYTES = 64
STATE_NAME = "memory-watch.json"
PEAKS_NAME = "memory-peaks.jsonl"
RUN_TIMEOUT = 30
HEALTH_TIMEOUT = 5
DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))
VM_FIELDS = {
    "Anonymous pages": "anonymous",
    "Pages purgeable": "purgeable",
    "Pages wired down": "wired",
    "Pages occupied by compressor": "compressor",
}
LAUNCHCTL_FIELDS = {"runs": "runs", "pid": "pid"}
FOOTPRINT_LINE = re.compile(r"^\s*phys_footprint:\s*(\d+) B\s*$", re.MULTILINE)
SEE = "See hosts/darwin/eleven-m5/README.md, Memory budget."
ALERT_REPOSITORY = 100


class ReadingError(Exception):
    pass


class CommandFailed(ReadingError):
    def __init__(self, message: str, code: int):
        super().__init__(message)
        self.code = code


def parse_vm_stat(text: str) -> dict:
    header = re.search(r"page size of (\d+) bytes", text)
    found = {"page_size": int(header.group(1))} if header else {}
    compressions = None
    for line in text.splitlines():
        name, separator, value = line.partition(":")
        key = VM_FIELDS.get(name.strip())
        if separator and re.fullmatch(r"\s*\d+\.?\s*", value):
            if key:
                found[key] = int(value.strip().rstrip("."))
            elif name.strip() == "Compressions":
                compressions = int(value.strip().rstrip("."))
    if len(found) != len(VM_FIELDS) + 1:
        raise ValueError("vm_stat output lacks the page size or a memory field")
    found["compressions"] = compressions
    return found


def used_bytes(vm: dict) -> int:
    pages = vm["anonymous"] - vm["purgeable"] + vm["wired"] + vm["compressor"]
    return pages * vm["page_size"]


def parse_launchctl(text: str) -> dict:
    found = {"runs": None, "pid": None, "last_exit_reason": None}
    for line in text.splitlines():
        match = re.fullmatch(r"\t([^\t=][^=]*?) = (.*)", line)
        if not match:
            continue
        name, value = match.group(1), match.group(2).strip()
        if name == "last exit reason":
            found["last_exit_reason"] = value
        elif name in LAUNCHCTL_FIELDS and re.fullmatch(r"\d+", value):
            found[LAUNCHCTL_FIELDS[name]] = int(value)
    if found["runs"] is None:
        raise ValueError("launchctl output has no runs line")
    return found


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def parse_census(document) -> dict:
    """The figures of a `footprint -a --sysFootprint -j` report, or ValueError.

    A report with both totals and at least one process is kept when footprint lists per-process read
    errors: `skipped_reads` counts them, and the unowned figure then includes those processes' footprint."""
    if not isinstance(document, dict) or document.get("unit") != "byte":
        raise ValueError("footprint report is not counted in bytes")
    per_unit = document.get("bytes per unit")
    if not _is_int(per_unit) or per_unit != 1:
        raise ValueError("footprint report is not counted in bytes")
    auxiliary = document.get("auxiliary")
    system = auxiliary.get("sys_footprint") if isinstance(auxiliary, dict) else None
    total = document.get("total footprint")
    if not _is_int(total) or not _is_int(system):
        raise ValueError("footprint report has no system or process total")
    errors, listed = document.get("errors"), document.get("processes")
    if not isinstance(errors, list) or not isinstance(listed, list):
        raise ValueError("footprint report has no errors or processes list")
    owners = [
        {"name": entry["name"], "pid": entry["pid"], "bytes": entry["footprint"]}
        for entry in listed
        if isinstance(entry, dict) and isinstance(entry.get("name"), str)
        and _is_int(entry.get("pid")) and _is_int(entry.get("footprint"))
    ]
    if not owners:
        raise ValueError("footprint report has no process")
    owners.sort(key=lambda owner: (-owner["bytes"], owner["pid"]))
    warnings = document.get("warnings")
    return {
        "warnings": len(warnings) if isinstance(warnings, list) else 0,
        "sys_footprint_bytes": system, "process_footprint_bytes": total, "unowned_bytes": system - total,
        "processes": len(owners), "top_owners": owners[:TOP_OWNERS], "skipped_reads": len(errors),
    }


def parse_footprint(text: str) -> int | None:
    match = FOOTPRINT_LINE.search(text)
    return int(match.group(1)) if match else None


def fresh_day(since: str, day: str) -> dict:
    return {
        "since": since, "day": day, "peak_used_bytes": 0, "peak_others_bytes": None,
        "peak_omlx_bytes": None, "min_available_bytes": None, "samples": 0, "loaded_samples": 0,
        "min_loaded_available_bytes": None, "peak_ci_jobs": 0, "jetsam_exits": 0, "omlx_runs": None,
        "omlx_jetsam_priority": None, "low_memory_open": False, "pending": [],
        **FSEVENTSD_DEFAULTS, **FLOOR_DEFAULTS, **ALERT_DEFAULTS, "floor_log": [], **copy.deepcopy(CENSUS_DEFAULTS),
        **VERIFY_DEFAULTS, **omlx_memory_events.EVENT_DEFAULTS, **copy.deepcopy(JETSAM_DEFAULTS),
        **copy.deepcopy(omlx_cpu_watch.DEFAULTS),
    }


def _gib(value: int | None) -> float | None:
    return None if value is None else round(value / GIB, 1)


def _lower(current: int | None, value: int) -> int:
    return value if current is None else min(current, value)


def _higher(current: int | None, value: int) -> int:
    return value if current is None else max(current, value)


def _day_line(state: dict, floor_bytes: int, others_budget_bytes: int, declared: int) -> dict:
    peak_others = state["peak_others_bytes"]
    return {
        "day": state["day"],
        "peak_used_gib": _gib(state["peak_used_bytes"]),
        "peak_others_gib": _gib(peak_others),
        "peak_omlx_gib": _gib(state["peak_omlx_bytes"]),
        "min_available_gib": _gib(state["min_available_bytes"]),
        "others_budget_gib": others_budget_bytes // GIB,
        "over_budget": peak_others is not None and peak_others > others_budget_bytes,
        "jetsam_exits": state["jetsam_exits"],
        "jetsam_exit_ats": state["jetsam_exit_ats"],
        "jetsam_exit_earliest_ats": state["jetsam_exit_earliest_ats"],
        "peak_ci_jobs": state["peak_ci_jobs"],
        "samples": state["samples"],
        "loaded_samples": state["loaded_samples"],
        "min_loaded_available_gib": _gib(state["min_loaded_available_bytes"]),
        "floor_gib": floor_bytes // GIB,
        "omlx_jetsam_priority": state["omlx_jetsam_priority"],
        "declared_jetsam_priority": declared,
        "peak_fseventsd_gib": _gib(state["peak_fseventsd_bytes"]),
        "fseventsd_restarts": state["fseventsd_restarts_today"],
        **_peak_figures(state["census_peaks"]),
        "peak_owners": [
            {"name": owner["name"], "pid": owner["pid"], "gib": _gib(owner["bytes"]), "at": owner["at"]}
            for owner in state["peak_owners"]
        ],
        "census_samples": state["census_samples"],
        "records_since": state["records_since"],
        "verify_runs": state["verify_runs"],
        **omlx_cpu_watch.day_figures(state),
    }


def _peak_figures(peaks: dict) -> dict:
    figures = {}
    for name in PEAK_FIGURES:
        held = peaks.get(name)
        figures[f"peak_{name}_gib"] = None if held is None else _gib(held["bytes"])
        figures[f"peak_{name}_at"] = None if held is None else held["at"]
    return figures


def fresh_census(found: dict | None, now: datetime) -> dict | None:
    """The census record when it has no error, carries its three figures and is within the freshness window."""
    if not isinstance(found, dict) or found.get("error") is not None:
        return None
    if not all(_is_int(found.get(key)) for key in ("sys_footprint_bytes", "process_footprint_bytes", "unowned_bytes")):
        return None
    return found if _within_window(found, now) else None


def _within_window(found: dict, now: datetime) -> bool:
    """True when the record's `at` is a time within the freshness window of `now`."""
    try:
        return abs((now - datetime.fromisoformat(found["at"])).total_seconds()) <= CENSUS_FRESH_SECONDS
    except (KeyError, TypeError, ValueError):
        return False


def _fold_peak(state: dict, name: str, value: int, at: str) -> None:
    held = state["census_peaks"].get(name)
    if held is None or value > held["bytes"]:
        state["census_peaks"][name] = {"bytes": value, "at": at}


def alert_command(command: str) -> str:
    """The first words of `command` for an alert: credential values redacted, long words cut."""
    words = omlx_census_unread.shown_words(command.split()[:verify_history.COMMAND_WORDS])
    return " ".join(words) or "(no command)"


def alert_repository(repository: str | None) -> str:
    """The repository an alert names: the placeholder for none, a long name cut."""
    if repository is None:
        return verify_history.NO_REPOSITORY
    return repository if len(repository) <= ALERT_REPOSITORY else repository[:ALERT_REPOSITORY] + "…"


def _queue_verify_tree(state: dict, event: dict, peak: int, reading: dict, alert_bytes: int) -> None:
    state["pending"].append({
        "kind": "verify_tree", "logged": False,
        "text": f"{reading['host']}: a verify run's process tree reached {peak / GIB:.1f} GiB, over the "
                f"{alert_bytes / GIB:.1f} GiB alert line: {alert_command(event['command'])} in "
                f"{alert_repository(event['repository'])}. {SEE}",
    })


def _local_day(at: str, now: datetime) -> str:
    """The local day of the instant `at`: the host's zone with its own offset at `at`, else `now`'s zone."""
    zone = None if now.astimezone().utcoffset() == now.utcoffset() else now.tzinfo
    return datetime.fromisoformat(at).astimezone(zone).date().isoformat()


def _amend_day_line(line: dict, peak: int, at: str) -> None:
    """Count a run into the finished day's line and keep its peak there when it is the day's highest."""
    line["verify_runs"] += 1
    if line["peak_verify_gib"] is None or _gib(peak) > line["peak_verify_gib"]:
        line["peak_verify_gib"], line["peak_verify_at"] = _gib(peak), at


def _fold_verify(state: dict, events: list[dict], reading: dict, now: datetime, alert_bytes: int,
                 line: dict | None) -> None:
    """Alert on each tree over the line; count each `verify_run` and fold its peak into the day the peak is dated in.

    That day is the state's, or the finished day's `line` when this sample rolled the day over. A run whose peak is
    dated on any other day is in its event and alert only: counting it would give the day a run with no peak.
    """
    for event in events:
        if event["kind"] != "verify_run":
            continue
        peak, at = event.get("tree_peak_bytes"), event.get("tree_peak_at")
        if _is_int(peak) and peak > alert_bytes:
            _queue_verify_tree(state, event, peak, reading, alert_bytes)
        day = _local_day(at, now) if _is_int(peak) and isinstance(at, str) else None
        if line is not None and day == line["day"]:
            _amend_day_line(line, peak, at)
            continue
        if day is not None and day != state["day"]:
            continue
        state["verify_runs"] += 1
        if day == state["day"]:
            _fold_peak(state, "verify", peak, at)


def _fold_owners(state: dict, owners, at: str) -> None:
    kept = {(owner["name"], owner["pid"]): owner for owner in state["peak_owners"]}
    for owner in owners if isinstance(owners, list) else []:
        if not (isinstance(owner, dict) and isinstance(owner.get("name"), str)
                and _is_int(owner.get("pid")) and _is_int(owner.get("bytes"))):
            continue
        held = kept.get((owner["name"], owner["pid"]))
        if held is None or owner["bytes"] > held["bytes"]:
            kept[(owner["name"], owner["pid"])] = {
                "name": owner["name"], "pid": owner["pid"], "bytes": owner["bytes"], "at": at}
    state["peak_owners"] = sorted(kept.values(), key=lambda owner: (-owner["bytes"], owner["pid"]))[:TOP_OWNERS]


def _sample_line(reading: dict, now: datetime, census: dict | None, events: list, cpu: dict) -> dict:
    keys = ("sys_footprint_bytes", "process_footprint_bytes", "unowned_bytes", "top_owners")
    found = census or {}
    return {
        "at": now.isoformat(), "used_bytes": reading["used_bytes"], "available_bytes": reading["available_bytes"],
        "loaded": reading["loaded"], "omlx_bytes": reading["omlx_bytes"], "ci_jobs": reading["ci_jobs"],
        "wired_bytes": reading["wired_bytes"], "anonymous_bytes": reading["anonymous_bytes"],
        "compressions_bytes": reading["compressions_bytes"], "compressor_bytes": reading["compressor_bytes"],
        "floor_kills": _int((reading["floor"] or {}).get("kills")),
        **{key: found.get(key) for key in keys},
        "census_at": found.get("at"), "census_seconds": found.get("seconds"),
        "census_skipped_reads": found.get("skipped_reads"), "events": events, **cpu,
    }


def _int(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _gib_text(value) -> str:
    return "unknown" if _int(value) is None else f"{value / GIB:.1f}"


def _minutes_since(last, at) -> int:
    try:
        return max(0, int((datetime.fromisoformat(at) - datetime.fromisoformat(last)).total_seconds() // 60))
    except (TypeError, ValueError):
        return FSEVENTSD_MINUTES


def _fold_fseventsd(state: dict, found: dict | None, host: str) -> None:
    found = found or {}
    size = _int(found.get("footprint_bytes"))
    state["fseventsd_bytes"] = size
    if size is not None:
        state["peak_fseventsd_bytes"] = _higher(state["peak_fseventsd_bytes"], size)
    limit = _int(found.get("limit_bytes"))
    limit_text = "unknown" if limit is None else str(limit // GIB)
    restarts = _int(found.get("restarts"))
    if restarts is not None:
        seen = state["fseventsd_restarts_seen"]
        if seen is not None and restarts > seen:
            state["fseventsd_restarts_today"] += restarts - seen
            state["pending"].append({
                "kind": "fseventsd_restarted", "logged": False,
                "text": f"{host}: fseventsd was restarted at {_gib_text(size)} GiB "
                        f"(limit {limit_text} GiB). {SEE}",
            })
        state["fseventsd_restarts_seen"] = restarts
    if found.get("held") is True:
        if not state["fseventsd_held_open"]:
            state["fseventsd_held_open"] = True
            minutes = _minutes_since(found.get("last_restart_at"), found.get("at"))
            state["pending"].append({
                "kind": "fseventsd_held", "logged": False,
                "text": f"{host}: fseventsd is at {_gib_text(size)} GiB, over {limit_text} GiB within "
                        f"{minutes} minutes of its last restart, and was not restarted. {SEE}",
            })
    else:
        state["fseventsd_held_open"] = False
    if found.get("restart_failed") is True:
        if not state["fseventsd_failed_open"]:
            state["fseventsd_failed_open"] = True
            state["pending"].append({
                "kind": "fseventsd_restart_failed", "logged": False,
                "text": f"{host}: fseventsd is at {_gib_text(size)} GiB, over {limit_text} GiB, "
                        f"and its restart failed. {SEE}",
            })
    else:
        state["fseventsd_failed_open"] = False


def _fold_floor(state: dict, found: dict | None, reading: dict, events: list) -> None:
    found = found or {}
    host = reading["host"]
    kills = _int(found.get("kills"))
    if kills is not None:
        seen = state["floor_kills_seen"]
        if seen is not None:
            entries = [entry for entry in found.get("recent") or []
                       if isinstance(entry, dict) and _int(entry.get("seq")) is not None and entry["seq"] > seen]
            for entry in sorted(entries, key=lambda entry: entry["seq"]):
                pressure = _int(entry.get("pressure_bytes")) if entry["reason"] == "pressure" else None
                if pressure is not None:
                    line = _int(found.get("pressure_line_bytes"))
                    why = (f"compressor plus unowned memory {pressure / GIB:.1f} GiB"
                           + (f" over the {line // GIB} GiB pressure line" if line is not None else ""))
                elif entry["reason"] == "runaway" and _int(entry.get("runaway_bound")) is not None:
                    why = f"over the {entry['runaway_bound']} process runaway bound"
                elif entry["reason"] == "run_bound":
                    why = f"over the {found['run_bound_bytes'] // GIB} GiB run bound"
                else:
                    why = f"under the {found['floor_bytes'] // GIB} GiB floor"
                unread = _int(entry.get("unread_processes")) or 0
                size = f"{entry['tree_bytes'] / GIB:.1f} GiB" + (f" measured, {unread} unread" if unread else "")
                state["floor_log"].append(kill_line(entry))
                events.append({
                    "kind": "floor_kill", "at": entry["at"], "reason": entry["reason"], "owner": entry["owner"],
                    "root_pid": entry["root_pid"], "signals": entry["signals"],
                    "tree_gib": round(entry["tree_bytes"] / GIB, 1),
                    **({"pressure_gib": round(pressure / GIB, 1)} if pressure is not None else {}),
                    **({"unread_processes": unread} if unread else {}),
                })
                state["pending"].append({
                    "kind": "memory_kill", "logged": False,
                    "text": f"{host}: the memory floor ended {entry['owner']}'s workload "
                            f"{entry['root_command'][:200]} ({entry['processes']} processes, "
                            f"{size}, {why}). Available "
                            f"{entry['available_before_bytes'] / GIB:.1f} GiB before, "
                            f"{entry['available_after_bytes'] / GIB:.1f} GiB after. {SEE}",
                })
        state["floor_kills_seen"] = kills
    unmets = _int(found.get("floor_unmets"))
    if unmets is None and kills is not None:
        unmets = 0
    if unmets is not None:
        seen = state["floor_unmet_seen"]
        if seen is not None:
            entries = [entry for entry in found.get("floor_unmet_recent") or []
                       if isinstance(entry, dict) and _int(entry.get("seq")) is not None and entry["seq"] > seen]
            for entry in sorted(entries, key=lambda entry: entry["seq"]):
                state["pending"].append({
                    "kind": "floor_unmet", "logged": False,
                    "text": f"{host}: the memory floor has no workload it may end that would bring available "
                            f"memory over the {found['floor_bytes'] // GIB} GiB floor. Available "
                            f"{entry['available_bytes'] / GIB:.1f} GiB, largest candidate "
                            f"{entry['largest_bytes'] / GIB:.1f} GiB. {SEE}",
                })
        state["floor_unmet_seen"] = unmets
    error, resets = found.get("omlx_priority_error"), _int(found.get("omlx_priority_resets")) or 0
    if error or resets > 0:
        if not state["priority_unset_open"]:
            state["priority_unset_open"] = True
            declared = _int(found.get("declared_priority"))
            declared = reading["declared_jetsam_priority"] if declared is None else declared
            current = _int(found.get("omlx_kernel_priority"))
            state["pending"].append({
                "kind": "jetsam_priority_unset", "logged": False,
                "text": f"{host}: oMLX's jetsam priority could not be set to {declared} "
                        f"({error or f'put back {resets} times'}); it is "
                        f"{'unknown' if current is None else current}. {SEE}",
            })
    else:
        state["priority_unset_open"] = False


def _fold_priority(state: dict, reading: dict) -> None:
    """Queue jetsam_priority_mismatch once per episode when the kernel reading differs from the declared one."""
    priority, declared = reading["jetsam_priority"], reading["declared_jetsam_priority"]
    if priority is None:
        return
    if priority == declared:
        state["priority_mismatch_open"] = False
    elif not state["priority_mismatch_open"]:
        state["priority_mismatch_open"] = True
        state["pending"].append({
            "kind": "jetsam_priority_mismatch", "logged": False,
            "text": f"{reading['host']}: oMLX's kernel jetsam priority is {priority}, not the declared {declared}. {SEE}",
        })


def _fold_unowned(state: dict, census: dict | None, reading: dict, alert_bytes: int) -> None:
    if census is None:
        return
    unowned = census["unowned_bytes"]
    if unowned <= alert_bytes:
        state["unowned_open"] = False
    elif not state["unowned_open"]:
        state["unowned_open"] = True
        state["pending"].append({
            "kind": "unowned_memory", "logged": False,
            "text": f"{reading['host']}: {unowned / GIB:.1f} GiB of memory is in use but held by no process, "
                    f"over the {alert_bytes // GIB} GiB alert line (system footprint "
                    f"{census['sys_footprint_bytes'] / GIB:.1f} GiB, process footprints "
                    f"{census['process_footprint_bytes'] / GIB:.1f} GiB, wired {reading['wired_bytes'] / GIB:.1f} GiB, "
                    f"anonymous {reading['anonymous_bytes'] / GIB:.1f} GiB). {SEE}",
        })


def _fold_unread(state: dict, found, census: dict | None, host: str, listing, now: datetime) -> None:
    """Count each census record with an `error` once; alert once when two in a row are unread, until a census reads.

    A fresh census ends the run and the episode. A record that is missing, stale (its `at` outside the freshness
    window), errorless-but-unfresh or the one already counted (`census_unread_at`) changes nothing."""
    if census is not None:
        state["census_unread_streak"], state["census_unread_open"] = 0, False
        return
    if not (isinstance(found, dict) and found.get("error") is not None and _within_window(found, now)):
        return
    if found["at"] == state["census_unread_at"]:
        return
    state["census_unread_at"] = found["at"]
    state["census_unread_streak"] += 1
    if state["census_unread_streak"] < UNREAD_ALERT_SAMPLES or state["census_unread_open"]:
        return
    state["census_unread_open"] = True
    try:
        figures = omlx_census_unread.summarize(listing())
    except (ReadingError, ValueError) as error:
        figures = f"The process listing failed ({error})."
    state["pending"].append({
        "kind": "census_unread", "logged": False,
        "text": f"{host}: the memory census could not read for {state['census_unread_streak']} samples in a "
                f"row ({found['error']}), so no process is named as holding memory. {figures} {SEE}",
    })


def decide(state, reading: dict, now: datetime, floor_bytes: int, others_budget_bytes: int,
           unowned_alert_bytes: int, verify_alert_bytes: int):
    """Fold one reading into the state; answer the new state, the finished day's line or None, and the sample line."""
    day = now.date().isoformat()
    line = None
    early = {"python_starts": None, "python_starts_by_parent": None}
    if state is None:
        state = fresh_day(day, day)
    else:
        state = {**FSEVENTSD_DEFAULTS, **FLOOR_DEFAULTS, **ALERT_DEFAULTS, **copy.deepcopy(CENSUS_DEFAULTS),
                 **VERIFY_DEFAULTS,
                 **omlx_memory_events.EVENT_DEFAULTS, **copy.deepcopy(JETSAM_DEFAULTS),
                 **copy.deepcopy(omlx_cpu_watch.DEFAULTS), **state,
                 "pending": [dict(entry) for entry in state["pending"]]}
        state["jetsam_exit_ats"] = list(state["jetsam_exit_ats"])
        state["jetsam_exit_earliest_ats"] = list(state["jetsam_exit_earliest_ats"])
        state["floor_log"] = list(state["floor_log"])
        if state["day"] != day:
            # The minutes that finished before midnight belong to the finished day, whichever sample reads them.
            early = omlx_cpu_watch.fold_starts(
                state, reading["starts"], reading["starts_asked"], now,
                before=now.replace(hour=0, minute=0, second=0, microsecond=0))
            line = _day_line(state, floor_bytes, others_budget_bytes, reading["declared_jetsam_priority"])
            carried = fresh_day(state["since"], day)
            for key in ("omlx_runs", "omlx_jetsam_priority", "low_memory_open", "pending",
                        "fseventsd_restarts_seen", "fseventsd_held_open", "fseventsd_failed_open",
                        "floor_kills_seen", "floor_unmet_seen", "priority_unset_open", "priority_mismatch_open",
                        "floor_log", "records_since", "records_since_at", "unowned_open", "last_sample",
                        "census_unread_streak", "census_unread_open", "census_unread_at",
                        "verify_records_since", "cpu_ticks_seen", "starts_minute_seen", *omlx_memory_events.EVENT_DEFAULTS):
                carried[key] = state[key]
            state = carried
    if state["records_since"] is None:
        state["records_since"] = day
        state["records_since_at"] = now.isoformat()
    if state["verify_records_since"] is None:
        state["verify_records_since"] = day
    used, available, loaded = reading["used_bytes"], reading["available_bytes"], reading["loaded"]
    omlx = reading["omlx_bytes"]
    footprint = "unknown" if omlx is None else f"{omlx / GIB:.1f}"
    memory = f"Used {used / GIB:.1f} GiB, available {available / GIB:.1f} GiB, oMLX footprint {footprint} GiB."
    at = now.isoformat()
    census = fresh_census(reading["census"], now)
    for name, key in (("wired", "wired_bytes"), ("anonymous", "anonymous_bytes"),
                      ("compressions", "compressions_bytes")):
        if reading[key] is not None:
            _fold_peak(state, name, reading[key], at)
    if census is not None:
        state["census_samples"] += 1
        for name in ("sys_footprint", "process_footprint", "unowned"):
            _fold_peak(state, name, census[f"{name}_bytes"], at)
        _fold_owners(state, census.get("top_owners"), at)
    cpu = {**omlx_cpu_watch.fold(state, reading["cpu_ticks"], reading["cpu_top"], now),
           **omlx_cpu_watch.merge_starts(
               early, omlx_cpu_watch.fold_starts(state, reading["starts"], reading["starts_asked"], now))}
    state["samples"] += 1
    state["peak_used_bytes"] = max(state["peak_used_bytes"], used)
    state["min_available_bytes"] = _lower(state["min_available_bytes"], available)
    state["peak_ci_jobs"] = max(state["peak_ci_jobs"], reading["ci_jobs"])
    state["omlx_jetsam_priority"] = reading["jetsam_priority"]
    _fold_priority(state, reading)
    if loaded:
        state["loaded_samples"] += 1
        state["min_loaded_available_bytes"] = _lower(state["min_loaded_available_bytes"], available)
        if omlx is not None:
            state["peak_others_bytes"] = _higher(state["peak_others_bytes"], max(0, used - omlx))
            state["peak_omlx_bytes"] = _higher(state["peak_omlx_bytes"], omlx)
    runs = reading["runs"]
    if state["omlx_runs"] is not None and runs != state["omlx_runs"] \
            and reading["last_exit_reason"] == "OS_REASON_JETSAM":
        state["jetsam_exits"] += 1
        state["jetsam_exit_ats"].append(at)
        held = state.get("last_sample")
        before = held["line"].get("at") if isinstance(held, dict) and isinstance(held.get("line"), dict) else None
        state["jetsam_exit_earliest_ats"].append(before or at)
        state["pending"].append({
            "kind": "jetsam", "logged": False,
            "text": f"{reading['host']}: the memory killer ended oMLX (runs {runs}). {memory} {SEE}",
        })
    state["omlx_runs"] = runs
    if loaded and available < floor_bytes:
        if not state["low_memory_open"]:
            state["low_memory_open"] = True
            state["pending"].append({
                "kind": "low_memory", "logged": False,
                "text": f"{reading['host']}: available memory fell under {floor_bytes // GIB} GiB "
                        f"while a model was loaded. {memory} {SEE}",
            })
    else:
        state["low_memory_open"] = False
    _fold_fseventsd(state, reading["fseventsd"], reading["host"])
    events = omlx_memory_events.fold_events(state, reading["observed"])
    _fold_verify(state, events, reading, now, verify_alert_bytes, line)
    _fold_floor(state, reading["floor"], reading, events)
    _fold_unowned(state, census, reading, unowned_alert_bytes)
    _fold_unread(state, reading["census"], census, reading["host"], reading["unread_listing"], now)
    return state, line, _sample_line(reading, now, census, events, cpu)


def read_health(url: str) -> bool:
    try:
        with DIRECT.open(url, timeout=HEALTH_TIMEOUT) as response:
            count = json.loads(response.read())["engine_pool"]["loaded_count"]
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        return False
    return isinstance(count, int) and not isinstance(count, bool) and count >= 1


def read_footprint(footprint: str, pid: int | None) -> int | None:
    if pid is None:
        return None
    try:
        done = subprocess.run(
            [footprint, "-p", str(pid), "-f", "bytes", "--noCategories"],
            capture_output=True, text=True, timeout=RUN_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_footprint(done.stdout) if done.returncode == 0 else None


def read_fseventsd_record(path: Path) -> dict | None:
    try:
        document = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return document if isinstance(document, dict) else None


def fseventsd_step(record, pid, footprint_bytes, now, limit_bytes, min_interval):
    """Decide one fseventsd check; answer the new record (as if a restart succeeds) and whether to kill."""
    record = record or {}
    restarts = _int(record.get("restarts")) or 0
    last = record.get("last_restart_at")
    over = footprint_bytes is not None and footprint_bytes > limit_bytes
    due = True
    if over and last is not None:
        try:
            due = now - datetime.fromisoformat(last) >= min_interval
        except (TypeError, ValueError):
            due = True
    restart = over and due
    if restart:
        restarts, last = restarts + 1, now.isoformat()
    return {
        "at": now.isoformat(), "pid": pid, "footprint_bytes": footprint_bytes,
        "limit_bytes": limit_bytes, "restarts": restarts, "last_restart_at": last,
        "held": over and not due, "restart_failed": False,
    }, restart


def write_record(path: Path, document: dict) -> None:
    if not path.parent.exists():
        path.parent.mkdir(parents=True)
        path.parent.chmod(0o755)
    temporary = path.parent / f".{path.name}.{os.getpid()}.tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        os.fchmod(descriptor, 0o644)
        with os.fdopen(descriptor, "w") as handle:
            handle.write(json.dumps(document, indent=2) + "\n")
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def kill_line(entry: dict) -> str:
    """The one-line wire format of a floor kill, shared by the floor daemon's log and the watch log."""
    workload = (
        f" workload={urllib.parse.quote(entry['workload'], safe='/:')}" if "workload" in entry else ""
    )
    tail = (
        (f" runaway_by={entry['runaway_by']} bound={entry['runaway_bound']}" if "runaway_by" in entry else "")
        + (f" unread_processes={entry['unread_processes']}" if entry.get("unread_processes") else "")
        + (f" class={entry['class']}" if "class" in entry else "")
        + (f" local_processes={entry['local_processes']}" if "local_processes" in entry else "")
    )  # the ci-order check reads ` class=<c> local_processes=<n>` at the end of the line
    return (
        f"{entry['at']} memory_kill reason={entry['reason']} owner={entry['owner']}{workload}"
        f" root_pid={entry['root_pid']} root={json.dumps(entry['root_command'][:200])}"
        f" processes={entry['processes']} tree_gib={entry['tree_bytes'] / GIB:.1f}"
        f" available_before_gib={entry['available_before_bytes'] / GIB:.1f}"
        f" available_after_gib={entry['available_after_bytes'] / GIB:.1f}"
        f" signals={entry['signals']}{tail}\n"
    )


def kernel_priority(service: dict, found: dict | None) -> int | None:
    """The floor daemon's kernel reading when it is oMLX's own, else None; a reset count does not discard it.

    The record's value is the one read back after the floor's raise, so a raise the kernel did not keep shows. launchctl's `jetsam priority` field is never read: it showed 40 while the kernel held 190."""
    found = found or {}
    kernel = _int(found.get("omlx_kernel_priority"))
    if kernel is not None and service["pid"] is not None and found.get("omlx_pid") == service["pid"]:
        return kernel
    return None


def fseventsd(args) -> int:
    now = args.now if args.now is not None else datetime.now().astimezone()
    try:
        service = parse_launchctl(_run("launchctl", [args.launchctl, "print", f"system/{args.label}"]))
    except (ReadingError, ValueError) as error:
        print(f"{PROG}: {error}", file=sys.stderr)
        return 1
    pid = service["pid"]
    if pid is None:
        print(f"{PROG}: launchctl shows no pid for {args.label}", file=sys.stderr)
        return 1
    previous = read_fseventsd_record(args.record)
    document, restart = fseventsd_step(
        previous, pid, read_footprint(args.footprint, pid), now, args.limit_gib * GIB,
        timedelta(minutes=args.min_restart_minutes))
    status = 0
    if restart:
        try:
            killed = subprocess.run(
                [args.kill, "-TERM", str(pid)], capture_output=True, text=True, timeout=RUN_TIMEOUT)
            failure = None if killed.returncode == 0 else f"kill exited {killed.returncode}"
        except (OSError, subprocess.SubprocessError) as error:
            failure = f"kill could not run ({type(error).__name__})"
        if failure:
            print(f"{PROG}: {failure}", file=sys.stderr)
            before = previous or {}
            document = {**document, "restarts": _int(before.get("restarts")) or 0,
                        "last_restart_at": before.get("last_restart_at"), "restart_failed": True}
            status = 1
    write_record(args.record, document)
    return status


def census(args) -> int:
    start = time.monotonic()
    code, error, figures = None, None, {}
    with tempfile.TemporaryDirectory() as scratch:
        target = Path(scratch) / "footprint.json"
        try:
            done = subprocess.run(
                [args.footprint, "-a", "--sysFootprint", "--noCategories", "-j", str(target)],
                capture_output=True, text=True, timeout=args.timeout_seconds)
            code = done.returncode
            try:
                figures = parse_census(json.loads(target.read_text()))
            except (OSError, ValueError):
                error = f"footprint output not parseable (exit {code})"
        except subprocess.TimeoutExpired:
            error = f"footprint timed out after {args.timeout_seconds} s"
        except (OSError, subprocess.SubprocessError) as failure:
            error = f"footprint could not run ({type(failure).__name__})"
    seconds = round(time.monotonic() - start, 1)
    at = args.now if args.now is not None else datetime.now().astimezone()
    keys = ("warnings", "sys_footprint_bytes", "process_footprint_bytes", "unowned_bytes", "processes", "top_owners",
            "skipped_reads")
    write_record(args.record, {
        "at": at.isoformat(), "seconds": seconds, "footprint_exit": code, "error": error,
        **{key: figures.get(key) for key in keys},
    })
    if error:
        print(f"{PROG}: {error}", file=sys.stderr)
    return 1 if error else 0


def _run(name: str, argv: list[str]) -> str:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=RUN_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as error:
        raise ReadingError(f"{name} could not run ({type(error).__name__})") from None
    if done.returncode != 0:
        raise CommandFailed(f"{name} exited {done.returncode}", done.returncode)
    return done.stdout


def _read_pid_file(path: Path) -> str | None:
    """The first bytes of Colima's pid file, None when absent; `OSError` or `UnicodeDecodeError` when unreadable."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    try:
        return os.read(descriptor, PID_FILE_BYTES).decode()
    finally:
        os.close(descriptor)


def _observe(args, processes: dict[int, str], seen) -> dict:
    """What the sources of `omlx_memory_events` show now; None (or `UNREAD`) for one that could not be read."""
    try:
        ram_disks = omlx_memory_events.parse_ram_disks(_run("hdiutil", [args.hdiutil, "info", "-plist"]))
    except (ReadingError, ValueError):
        ram_disks = None
    pid_file = args.colima_pid_file or Path.home() / COLIMA_PID_FILE
    try:
        vm_pid = omlx_memory_events.colima_vm_pid(_read_pid_file(pid_file), processes)
    except (OSError, UnicodeDecodeError):
        vm_pid = omlx_memory_events.UNREAD
    identity, offset = (seen["identity"], seen["offset"]) if seen else (None, 0)
    path = args.slot_history or verify_history.history_path(verify_slot.slot_dir())
    try:
        records, found, consumed = verify_history.read_from(path, identity, offset, baseline=not seen)
        history = {"records": records, "identity": found, "offset": consumed}
    except (OSError, ValueError):
        history = None
    return {
        "ci_pids": omlx_memory_events.ci_pids(processes), "ram_disks": ram_disks, "vm_pid": vm_pid,
        "verify_live": omlx_memory_events.verify_runs_live(processes), "history": history,
    }


def _unread_listing(args):
    """The reader of the `user=,pid=,args=` listing the `census_unread` alert is made from."""
    return lambda: _run("ps", [args.ps, "-axwwo", "user=,pid=,args="])


def _read_cpu(args, read_ticks) -> tuple[dict | None, list | None]:
    """The host's cumulative CPU ticks and its ten busiest processes; None for each one that cannot be read."""
    try:
        ticks = read_ticks()
    except (OSError, ValueError):
        ticks = None
    try:
        top = omlx_cpu_watch.parse_top(_run("ps", [args.cpu_ps, "-axwwo", "pid=,%cpu=,comm="]))
    except ReadingError:
        top = None
    return ticks, top


def take_reading(args, previous: dict | None = None, read_ticks=omlx_cpu_watch.read_host_ticks) -> dict:
    try:
        vm = parse_vm_stat(_run("vm_stat", [args.vm_stat]))
        total = int(_run("sysctl", [args.sysctl, "-n", "hw.memsize"]).strip())
        service = parse_launchctl(_run("launchctl", [args.launchctl, "print", f"system/{args.label}"]))
    except ValueError as error:
        raise ReadingError(f"output not parseable ({error})") from None
    listing = _run("ps", [args.ps, "-axwwo", "pid=,args="])
    if not listing.strip():
        raise ReadingError("ps printed nothing")
    processes = omlx_memory_events.parse_listing(listing)
    used = used_bytes(vm)
    page = vm["page_size"]
    compressions = vm["compressions"]
    floor = read_fseventsd_record(args.floor_record)
    cpu_ticks, cpu_top = _read_cpu(args, read_ticks)
    return {
        "host": args.host, "used_bytes": used, "available_bytes": total - used,
        "loaded": read_health(args.health_url), "ci_jobs": len(omlx_memory_events.ci_pids(processes)),
        "omlx_bytes": read_footprint(args.footprint, service["pid"]),
        "runs": service["runs"], "last_exit_reason": service["last_exit_reason"],
        "jetsam_priority": kernel_priority(service, floor),
        "declared_jetsam_priority": args.omlx_jetsam_priority,
        "fseventsd": read_fseventsd_record(args.fseventsd_record), "floor": floor,
        "wired_bytes": vm["wired"] * page, "anonymous_bytes": vm["anonymous"] * page,
        "compressions_bytes": None if compressions is None else compressions * page,
        "compressor_bytes": vm["compressor"] * page,
        "census": read_fseventsd_record(args.census_record),
        "unread_listing": _unread_listing(args),
        "observed": _observe(args, processes, (previous or {}).get("history_seen")),
        "cpu_ticks": cpu_ticks, "cpu_top": cpu_top,
        "starts": read_fseventsd_record(args.starts_record) if args.starts_record else None,
        "starts_asked": args.starts_record is not None,
    }


def read_state(path: Path):
    try:
        text = path.read_text()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise ReadingError(f"state file {path} is unreadable ({type(error).__name__})") from None
    try:
        document = json.loads(text)
        document["pending"]
    except (ValueError, TypeError, KeyError):
        raise ReadingError(f"state file {path} is not a state document") from None
    return document


def _append(path: Path, document: dict) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(descriptor, (json.dumps(document) + "\n").encode())
    finally:
        os.close(descriptor)


def _prune_samples(samples: Path, day: str) -> None:
    oldest = date.fromisoformat(day) - timedelta(days=SAMPLE_DAYS)
    for path in samples.glob("*.jsonl"):
        try:
            if date.fromisoformat(path.stem) < oldest:
                path.unlink()
        except (ValueError, FileNotFoundError):
            continue


def _holds_last(path: Path, data: bytes) -> bool:
    try:
        with path.open("rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            if size < len(data):
                return False
            handle.seek(size - len(data))
            return handle.read() == data
    except FileNotFoundError:
        return False


def _append_sample(directory: Path, day: str, sample: dict, only_if_missing: bool = False) -> None:
    samples = directory / SAMPLES_DIR
    samples.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = samples / f"{day}.jsonl"
    if only_if_missing and _holds_last(path, (json.dumps(sample) + "\n").encode()):
        return
    _append(path, sample)


def recover_sample(directory: Path, previous: dict | None) -> None:
    """Append the state's last sample line to its day file when a stopped run wrote the state but not the line."""
    held = (previous or {}).get("last_sample")
    if held is not None:
        _append_sample(directory, held["day"], held["line"], only_if_missing=True)


def write_state(directory: Path, document: dict, line: dict | None, sample: dict | None = None) -> None:
    """Replace the state (it keeps `last_sample`), then append the sample; `recover_sample` finishes a stop between."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    samples = directory / SAMPLES_DIR
    if line is not None:
        _append(directory / PEAKS_NAME, line)
        _prune_samples(samples, document["day"])
    temporary = directory / f".{STATE_NAME}.{os.getpid()}.tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w") as handle:
            handle.write(json.dumps(document, indent=2) + "\n")
        os.replace(temporary, directory / STATE_NAME)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    if sample is not None:
        _append_sample(directory, document["day"], sample)


def _probe_settings(args) -> tuple[str | None, str | None]:
    """One read of the settings file: (why it is missing, why it is refused); both None when it reads."""
    try:
        host_alerts.read_settings(args.alert_settings)
    except host_alerts.SettingsMissing as error:
        return str(error), None
    except host_alerts.SettingsError as error:
        return None, str(error)
    return None, None


def _bound_pending(state: dict, args, now: datetime) -> None:
    """Stamp the alerts, drop expired held ones with one log line and keep the newest of a kind per day."""
    for entry in state["pending"]:
        if "at" not in entry:
            entry["at"] = now.isoformat()
    state["pending"], expired = omlx_alert_queue.compact(state["pending"], now)
    if expired:
        host_alerts.record_note(
            "memory_watch", omlx_alert_queue.expiry_line(expired), log=args.alert_log, now=now)


def deliver_pending(state: dict, args, now: datetime) -> bool:
    """Deliver the queue; True when the settings refuse. A missing settings file holds the alerts, logged once a day.

    The settings are read once up front, for a sample with nothing to send, and each delivery's own outcome
    says whether the file was missing, so a file that appears or changes mid-sample is classified as it was read.
    """
    _bound_pending(state, args, now)
    missing, refusal = _probe_settings(args)
    entries = state["pending"]
    if missing is None and refusal is None:
        entries = omlx_alert_queue.summarize(entries, args.host, now)
    if entries:
        missing = None
    kept, failed = [], False
    for entry in entries:
        outcome = host_alerts.deliver(
            entry["kind"], entry["text"], settings=args.alert_settings, log=args.alert_log,
            api=args.telegram_api or host_alerts.API, now=now, record_failure=not entry["logged"])
        if outcome.status == "failed":
            if outcome.missing:
                missing = outcome.error
                kept.append({**entry, "logged": True, "held": True})
                continue
            failed = True
            print(f"host alert not sent: {outcome.error}", file=sys.stderr)
            kept.append({**entry, "logged": True})
    state["pending"] = kept
    _bound_pending(state, args, now)
    if not entries and refusal is not None:
        failed = True
        print(f"host alert not sent: {refusal}", file=sys.stderr)
    if missing is not None and state["alerts_unconfigured_day"] != state["day"]:
        state["alerts_unconfigured_day"] = state["day"]
        held = sum(1 for entry in state["pending"] if entry.get("held"))
        print(f"host alerts are not configured ({missing}); {held} held", file=sys.stderr)
    return failed


def _restart_limits(args) -> omlx_reactive_restart.Limits | None:
    """The reactive restart's limits, None without `--restart-command`; a missing number is a usage error."""
    if args.restart_command is None:
        return None
    numbers = (args.restart_trigger_gib, args.restart_samples, args.restart_room_gib, args.restart_min_minutes)
    if any(number is None for number in numbers):
        build_parser().error(
            "--restart-command needs --restart-trigger-gib, --restart-samples, --restart-room-gib "
            "and --restart-min-minutes")
    return omlx_reactive_restart.Limits(
        str(args.restart_command), args.restart_trigger_gib * GIB, args.restart_samples,
        args.restart_room_gib * GIB, timedelta(minutes=args.restart_min_minutes))


def _restart_step(
    args, limits, directory: Path, reading: dict, now: datetime, started: float, persist, state: dict,
) -> bool:
    def send(kind: str, text: str, logged: bool) -> str:
        outcome = host_alerts.deliver(
            kind, text, settings=args.alert_settings, log=args.alert_log,
            api=args.telegram_api or host_alerts.API, now=now, record_failure=not logged)
        if outcome.status != "failed":
            return outcome.status
        if outcome.missing:
            # No settings file: the watch's own queue holds the alert, so its bound and summary apply to it.
            state["pending"].append(
                {"kind": kind, "text": text, "logged": True, "held": True, "at": now.isoformat()})
            return "held"
        print(f"host alert not sent: {outcome.error}", file=sys.stderr)
        return outcome.status

    return omlx_reactive_restart.step(
        directory, fresh_census(reading["census"], now), reading, now, limits,
        elapsed=lambda: timedelta(seconds=time.monotonic() - started),
        gate=partial(omlx_reactive_restart.run_gate, timeout=omlx_reactive_restart.GATE_TIMEOUT_SECONDS),
        deliver=send, persist=persist, raise_card=omlx_restart_card.card_raiser(args.card_repo))


def _unread_without_reading(args, previous: dict | None, now: datetime) -> None:
    """A sample that cannot take its reading (`ps` itself failed) still counts and alerts a census that cannot read.

    Only the unread-census fields and the queue change; there is no sample line and no state to start from
    when there is no previous state."""
    if previous is None:
        return
    state = {**copy.deepcopy(CENSUS_DEFAULTS), **previous, "pending": [dict(entry) for entry in previous["pending"]]}
    found = read_fseventsd_record(args.census_record)
    queued = len(state["pending"])
    _fold_unread(state, found, fresh_census(found, now), args.host, _unread_listing(args), now)
    if len(state["pending"]) == queued and state["census_unread_at"] == previous.get("census_unread_at") \
            and state["census_unread_streak"] == previous.get("census_unread_streak", 0):
        return
    try:
        deliver_pending(state, args, now)
        write_state(args.state_dir, state, None)
    except OSError as error:
        print(f"{PROG}: the unread census was not recorded ({type(error).__name__}: {error})", file=sys.stderr)


def sample(args, read_ticks=omlx_cpu_watch.read_host_ticks) -> int:
    started = time.monotonic()
    limits = _restart_limits(args)
    now = args.now if args.now is not None else datetime.now().astimezone()
    directory = args.state_dir
    previous = None
    try:
        previous = read_state(directory / STATE_NAME)
        reading = take_reading(args, previous, read_ticks)
    except ReadingError as error:
        print(f"{PROG}: {error}", file=sys.stderr)
        _unread_without_reading(args, previous, now)
        return 1
    try:
        recover_sample(directory, previous)
    except OSError as error:
        print(f"{PROG}: the last sample line was not recovered ({type(error).__name__}: {error})", file=sys.stderr)
    state, line, record = decide(
        previous, reading, now, args.floor_gib * GIB, args.others_budget_gib * GIB, args.unowned_alert_gib * GIB,
        int(args.verify_alert_gib * GIB))
    for entry in state["floor_log"]:
        print(entry, end="", flush=True)
    state["floor_log"] = []
    state["last_sample"] = {"day": state["day"], "line": record}
    saved = []

    def persist() -> None:
        # The restart step calls this once its attempt is saved, so the sample line it counts can be recovered.
        saved.append(True)
        write_state(directory, state, line, record)

    restart_failed = limits is not None and _restart_step(
        args, limits, directory, reading, now, started, persist, state)
    failed = deliver_pending(state, args, now) or restart_failed
    if saved:
        write_state(directory, state, None)
    else:
        write_state(directory, state, line, record)
    return 3 if failed else 0


def _alert_gib(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError(f"{text!r} is not a finite number above 0")
    return value


def _positive(text: str) -> int:
    """An argparse type: a whole number above zero."""
    number = int(text)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be above zero")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=PROG, description="Record the eleven-m5 memory watcher's sample.")
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("sample", help="take one reading, record it and send the alerts it queues")
    one.add_argument("--state-dir", type=Path, required=True)
    one.add_argument("--floor-gib", type=int, required=True)
    one.add_argument("--others-budget-gib", type=int, required=True)
    one.add_argument("--unowned-alert-gib", type=int, required=True)
    one.add_argument("--verify-alert-gib", type=_alert_gib, required=True)
    one.add_argument("--omlx-jetsam-priority", type=int, required=True)
    one.add_argument("--host", required=True)
    one.add_argument("--label", default="org.nixos.omlx")
    one.add_argument("--health-url", default="http://127.0.0.1:8000/health")
    one.add_argument("--vm-stat", default="/usr/bin/vm_stat")
    one.add_argument("--sysctl", default="/usr/sbin/sysctl")
    one.add_argument("--launchctl", default="/bin/launchctl")
    one.add_argument("--ps", default="/bin/ps")
    one.add_argument("--cpu-ps", default="/bin/ps")
    one.add_argument("--footprint", default="/usr/bin/footprint")
    one.add_argument("--hdiutil", default="/usr/bin/hdiutil")
    one.add_argument("--slot-history", type=Path, default=None)
    one.add_argument("--colima-pid-file", type=Path, default=None)
    one.add_argument("--alert-settings", type=Path, default=None)
    one.add_argument("--alert-log", type=Path, default=None)
    one.add_argument("--telegram-api", default=None)
    one.add_argument("--fseventsd-record", type=Path, default=Path(FSEVENTSD_RECORD))
    one.add_argument("--floor-record", type=Path, default=Path(FLOOR_RECORD))
    one.add_argument("--census-record", type=Path, default=Path(CENSUS_RECORD))
    one.add_argument("--starts-record", type=Path, default=None)
    one.add_argument("--restart-command", type=Path, default=None)
    for name in ("trigger-gib", "samples", "room-gib", "min-minutes"):
        one.add_argument(f"--restart-{name}", type=int, default=None)
    one.add_argument("--card-repo", default=None)
    one.add_argument("--now", type=datetime.fromisoformat, default=None)
    trim = commands.add_parser("fseventsd", help="restart fseventsd above its limit and record its size")
    trim.add_argument("--record", type=Path, required=True)
    trim.add_argument("--limit-gib", type=int, required=True)
    trim.add_argument("--min-restart-minutes", type=int, default=FSEVENTSD_MINUTES)
    trim.add_argument("--label", default=FSEVENTSD_LABEL)
    trim.add_argument("--launchctl", default="/bin/launchctl")
    trim.add_argument("--footprint", default="/usr/bin/footprint")
    trim.add_argument("--kill", default="/bin/kill")
    trim.add_argument("--now", type=datetime.fromisoformat, default=None)
    count = commands.add_parser("census", help="record footprint -a's system and process footprints")
    count.add_argument("--record", type=Path, required=True)
    count.add_argument("--footprint", default="/usr/bin/footprint")
    count.add_argument("--timeout-seconds", type=int, default=CENSUS_TIMEOUT)
    count.add_argument("--now", type=datetime.fromisoformat, default=None)
    poll = commands.add_parser("starts", help="count the python processes that start, by parent, until stopped")
    poll.add_argument("--record", type=Path, default=Path(omlx_cpu_watch.STARTS_RECORD))
    poll.add_argument("--owner", required=True, help="the account that owns the record and alone reads it (mode 0600)")
    poll.add_argument("--poll-ms", type=_positive, default=omlx_cpu_watch.STARTS_POLL_MS)
    return parser


def starts(args) -> int:
    return omlx_cpu_watch.run_starts(args, lambda path, document: omlx_cpu_watch.write_private(path, document, args.owner))


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return {"fseventsd": fseventsd, "census": census, "starts": starts}.get(args.command, sample)(args)


if __name__ == "__main__":
    sys.exit(main())
