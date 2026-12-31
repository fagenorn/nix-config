# eleven-m5 inference settings

`omlx.nix` owns model aliases/defaults, selected performance settings, and the
patches required by the Homebrew oMLX installation. `omlx-configure` is generated
as a user command and called by system activation. It checks every patch before
applying any, recursively merges owned settings, preserves unrelated UI settings
and server secrets, and writes one reason line to `.omlx/.restart-needed` for each
change the server reads only at start: an applied patch, a changed declared key or a
created file. It prints the reasons as `restart_reasons`.
It also removes the preset directories an earlier version created (each marked by a
`.omlx-*-preset` file) and lists them as `removed_presets`; it refuses one that holds
anything but symlinks and JSON files.
Incompatible patches fail activation. It leaves the entries of undeclared models
untouched. When the admin UI makes an undeclared model (whose `is_default` is not
owned by `omlx.nix`) the default, the declared default yields to it so there stays
one default, and returns at the next activation after that default is cleared.

`omlx-restart` restarts the server only while it is idle or stopped. While `/health`
reports a loaded model, a preload or an answer it cannot read, it prints the
`oMLX: restart deferred (...)` line and keeps the marker; `omlx-restart --now`
applies it regardless. `omlx-restart --reactive`, which the memory watcher runs (see
"Reactive restart"), restarts only while `/api/status` shows no request in flight. Activation and the downloader both go through it, never
through a kill of their own. While a restart is deferred, an admin-UI save can
overwrite the declared change in the files; the next activation writes it again.
Applying `omlx-configure` alone does not restart active work.

`omlx-restart` signals the processes of the user the server runs as, so it works
under `sudo` too. A run whose kill ended no server process prints `oMLX: nothing was
restarted`, keeps the marker and exits non-zero (zero when `/health` found the server
down). After a formula upgrade the restart must not stay pending for long: Homebrew
deletes the old Cellar directory, so the old process runs deleted code and its
dashboard can already fail with TemplateNotFound.

`NemoChonk-Nano-95B-A7B-Uncensored-oQ4e-mtp`, installed by oMLX's admin
downloader under `models/dsif2012/`, is the single pinned default model with MTP
enabled and `max_context_window` capped at 409600 tokens. The scheduler declares
`scheduler.max_concurrent_requests = 10` (up from oMLX's default 8 to absorb
overlap bursts between local/tailnet Swarm traffic and owner-hosted JarBird
without hitting the wait-queue TTFS cliff observed above 8 active requests) with
`scheduler.chunked_prefill = true` and `server.burst_decode_mode = "off"`. The
memory guard stays `custom` at the 192 GB ceiling read from `memory-budget.nix`, and
`cache.ssd_cache_max_size` is capped at `"256GB"` so freeing disk space from retired
models (`TensorFold/GLM-5.3-Flash-MLX-oQ4-MTP`, `unsloth/Qwen3.8-Flash-Next-GGUF`,
and `incoai/Qwen3.8-Flash-Next-DFlash2`) does not let `"auto"` expand the SSD prefix
cache across half the free disk. `GLM-5.3-Flash-Abliterated-MLX-4bit` (under
`models/grant-ai/`, kept on disk for rollback/tunnel health) is explicitly unpinned,
and `NemoChonk-Nano-95B-A7B-Preview-oQ4e-mtp` is explicitly unpinned and cleared as
default so `omlx-configure` promotes `NemoChonk-Nano-95B-A7B-Uncensored-oQ4e-mtp`
without yielding.

## What else an activation restarts

nix-darwin reloads every launchd daemon whose plist changed, but an activation
never unloads `org.nixos.omlx` while it is loaded. It installs the changed plist
(the serve script embeds the store path of `secrets/secrets.yaml`, so any secrets
edit changes it) and adds `launchd plist changed: org.nixos.omlx` to
`.restart-needed`. `omlx-restart` applies it as an unload and `load -w` of the job
only while the server is idle, or with `omlx-restart --now`. While the reload is
pending, launchd keeps running the old generation's serve script. Each held
activation roots the script `launchctl print` shows launchd running (a reboot or a
manual unload and load changes it) at `/nix/var/nix/gcroots/omlx-held-serve`, so `just gc` cannot remove the
script KeepAlive relaunches after a crash or a jetsam kill. The reload removes the
root. A pending reload with a model loaded waits for an idle server, and
`omlx-restart --now` applies it at once.

oMLX is the only held daemon. Every other daemon still reloads when its plist
changes: `omlx-models`, `iogpu-wired-limit` (which re-runs the sysctl),
`colima` and `docker-socket`, the GitHub runners, `fseventsd-trim`, `memory-floor`, `memory-census`, `python-starts`, and the owner's
`agent-console`, `verify-pending`, `claude-cache-proxy`, `omlx-memory-watch` and
`sops-nix` daemons. The serve script carries the relaunch gate, so a changed
`floorGiB` or `fastSampleSeconds` becomes a pending oMLX reload at the next
activation; a changed `omlxJetsamPriority` restarts only `memory-floor`. Homebrew's
`onActivation.upgrade` can replace the oMLX install; the running server keeps its
loaded code, and the re-applied patches become a deferred restart.

`verify-pending`: a changed plist is unloaded and loaded with `load -w`. That loads a
job that was booted out and clears a `launchctl disable`, and RunAtLoad starts a pass.
An unchanged plist leaves a booted-out job out, and the postActivation kick's
`kickstart` of it fails harmlessly.

The Anthropic patch accepts Claude Code's `output_config.effort` and preserves
valid explicit `chat_template_kwargs.reasoning_effort`. Qwen4-exp templates
receive low→low, medium→medium, and unsupported high/max→xhigh. An advertised
high alias remains valid. Other model families receive their original tier.
Unknown API effort strings and invalid
effective Qwen template overrides fail explicitly. Omitted or null effort uses
the model setting. Forced model keys retain precedence, as do Anthropic thinking
controls over unforced enable_thinking values.

The served Qwen3.8 MLX model (`Jundot/Qwen3.8-Flash-Next-oQ4e-mtp`) defaults to
medium effort and a 4096-token thinking budget. This bounds routine reasoning while
preserving an explicit request's `thinking.budget_tokens` override. Disabled
thinking stays disabled even when the default budget is attached to generation
parameters. A budget is a reasoning-token bound, not a latency guarantee.

## Memory budget

The host has 256 GiB. oMLX is held to a fixed ceiling, 10 GiB is kept back as a
floor, and everything else (the Colima VM, verification runs, CI jobs and macOS)
must fit in what is left. `memory-budget.nix` declares every number below, and
oMLX, Colima and the watcher read theirs from it. `tests/test_memory_budget.py`
fails when the allowances no longer sum to at most the others budget, so a
number changed in one place cannot drift from the rest.

The budget is `totalGiB` - `omlxCeilingGiB` - `omlxOverCeilingGiB` - `floorGiB`
= 256 - 192 - 2 - 10 = 52 GiB for everything but the model. The allowances add
up to 8 + 1 + 4 x 3 + 4 x 3 + 12 + 5 = 50 GiB, so 2 GiB are unallocated. The
5 GiB for the agent's Claude sessions came from `verifyRunGiB` going from 6 to 4,
and on 26 Nov the owner moved it from 4 to 3 and `verify_slots` from 2 to 4,
because on 25 Nov 92 of 306 slot requests gave up after their 600 s wait; no
verify tree in the manager's sampler or the floor log passed 1.7 GiB. The 52 GiB others budget is the
owner's capacity number: whether it holds is a question for the lead.

| Name | Value | What it bounds | Source |
|---|---|---|---|
| `totalGiB` | 256 | The host's physical memory. | `sysctl -n hw.memsize` prints 274877906944. |
| `omlxCeilingGiB` | 192 | The oMLX memory guard's fixed (`custom`) ceiling. | `/health` shows `final_ceiling` 206158430208, which is 192 GiB. |
| `omlxOverCeilingGiB` | 2 | How far the server's footprint may pass its ceiling before the budget stops holding. | Estimate of the overshoot the guard allows; the server's footprint read 187360249992 B (174.5 GiB), under its ceiling. |
| `colimaGiB` | 8 | The Colima VM's memory, passed as `--memory`. | `~/.colima/default/colima.yaml` shows `memory: 8`. |
| `colimaOverheadGiB` | 1 | What the VM's host-side processes take beyond its memory. | Estimate, checked against the day line. |
| `verifySlots` | 4 | Verification runs that may hold a slot at once. | Read from `verify_slots` in `home/common/agent-skills/host-declarations/eleven-m5.json`. |
| `build_slots` | 4 | A concurrency limit outside the memory-budget calculation: builds that may hold the host at once, one slot per heavy start, per engine heavy step and per agent session of a repository not listed in `build_slot_wrapped_repositories` (next row). One slot per heavy process, matching the four verify slots; the lead lowers it if the memory floor or the runaway rule fires (issue 2492). | `build_slots` in `home/common/agent-skills/host-declarations/eleven-m5.json`; `memory-budget.nix` declares no such entry. |
| `memory_budget_gib` | 30 | The pool switch: its presence makes the host a pool host, and nothing reads its figure. The pool admits every non-CI heavy start in place of `build_slots` and of the long lane's `verify_slots` count and `verify_memory` wait: the first waiter starts when live free memory is at least 8 GiB above the floor and no job started in the last 10 s, at most 12 jobs at once. CI jobs of the `_github-runner-*` accounts stay outside it on `verify_slots` and `verify_memory`. `build_slots` stays declared for a host without the member (issues 2638 and 2787, ADR-delivery-051). | `memory_budget_gib` in `home/common/agent-skills/host-declarations/eleven-m5.json`; `memory-budget.nix` declares no such entry. |
| `build_slot_wrapped_repositories` | `fagenorn/nix-config` | The projects whose build and test recipes take their own build slot (`build-slot run`), so their agent sessions hold none; an agent session of any other repository (nodocom, jarbird) holds one build slot for its whole session. CI jobs of the `_github-runner-*` accounts take no build slot and stay unbounded (issue 2561, ADR-delivery-042). | `build_slot_wrapped_repositories` in `home/common/agent-skills/host-declarations/eleven-m5.json`, installed into the host declaration at `just switch`. |
| `verifyRunGiB` | 3 | One verification run's memory (provisional). | Owner's decision of 26 Nov; no verify tree passed 1.7 GiB in the manager's sampler or the floor log; those tree samples are the evidence for the per-run estimate. `peak_others_gib` in the day line combines all non-model memory, so it tests only the aggregate others budget, not this estimate. |
| `agentSessionsGiB` | 5 | What the agent's Claude sessions take together. | 4.5 GiB of Claude sessions at the 24 Nov panic. |
| `ciRunners` | 4 | CI jobs that may run at once, one per runner. | Counted in `default.nix` from `config.services.github-runners`, not declared in `memory-budget.nix`. |
| `ciJobGiB` | 3 | One CI job's memory (provisional). | Estimate; `peak_others_gib` in the day line tests it. |
| `macosGiB` | 12 | What macOS and its daemons take, fseventsd included (provisional). | Estimate; `peak_others_gib` in the day line tests it. |
| `fseventsdLimitGiB` | 4 | fseventsd's share inside `macosGiB`, enforced by `fseventsd-trim`. | See "What makes fseventsd grow". |
| `floorGiB` | 10 | Memory held back from every other use; a loaded sample with less available raises `low_memory`. | The owner's choice of 25 Nov, the lead's recommendation; see "Why the floor is 10 GiB". |
| `floorSamples` | 3 | Consecutive samples under `floorGiB` before `memory-floor` ends a workload. | The owner's choice. |
| `floorGraceSeconds` | 5 | How long a workload has to exit on SIGTERM before SIGKILL. | The owner's choice. |
| `floorMarginGiB` | 16 | How far above `floorGiB` `memory-floor` samples at the fast interval. | The owner's choice. |
| `floorFallGiB` | 2 | A fall in available memory between two samples that also earns the fast interval. | The owner's choice. |
| `floorPressureGiB` | 115 | Compressor plus unowned memory over which `memory-floor` ends one agent workload whatever memory is free. | The three recorded kernel kills of oMLX read 117.9 to 176.7 GiB, and 2 Dec's stretch before its kill sat at 117.9 to 119.6 GiB; available memory read 20 to 41 GiB throughout. |
| `floorPressureGapMinutes` | 30 | The shortest time between two pressure kills. | The lead's choice of 5 Dec: the same as `omlxRestartMinMinutes`. |
| `floorMinTreeGiB` | 1 | The smallest workload `memory-floor` ends under the floor; a smaller tree frees too little to matter. | The owner's choice; on 25 Nov the floor ended 47 trees of 0.0 to 0.1 GiB that freed nothing. |
| `fastSampleSeconds` | 2 | `memory-floor`'s sampling interval near the floor or while memory falls, and the relaunch gate's polling interval. | The owner's choice. |
| `slowSampleSeconds` | 10 | `memory-floor`'s sampling interval otherwise. | The owner's choice. |
| `runBoundGiB` | 24 | The footprint over which one workload is ended whatever memory is free: over `verifyRunGiB` and `ciJobGiB`, at most `othersBudgetGiB`. | Leaves a verification run or CI job its allowance several times over, and stops one workload from taking the whole others budget. |
| `othersBudgetGiB` | 52 | What the model and the floor leave for the rows above. | Computed: `totalGiB` - `omlxCeilingGiB` - `omlxOverCeilingGiB` - `floorGiB`. |
| `omlxJetsamPriority` | 190 | oMLX's jetsam priority; the kernel ends the lowest band first. 180 is its default band (`JETSAM_PRIORITY_DEFAULT`), where unmanaged processes such as the agents' test workers run. `memory-floor` raises the running pid to 190 and never lowers a higher value. | The xnu `kern_memorystatus.h` and `kern_memorystatus.c` sources linked in "The memory floor", and the 24 Nov `jetsam_priority ... from=180` line of `/var/log/memory-floor.log`. |
| `fseventsdRestartMinutes` | 60 | The shortest time between two `fseventsd-trim` restarts. | See "What makes fseventsd grow". |
| `unownedAlertGiB` | 5 | Unowned memory over which the watcher sends `unowned_memory`, once per episode. | The lead's 25 Nov reading: 35 GiB unowned before an oMLX restart, about 0 after. |
| `verifyAlertGiB` | 2.5 | The whole-tree footprint of one verification run over which the watcher sends `verify_tree`, once per run (provisional). | Under `verifyRunGiB`, so the lead hears of a run before it passes its allowance. |
| `omlxRestartTriggerGiB` | 25 | Unowned plus compressor memory over which a sample counts toward a reactive oMLX restart. | The lead's choice; unowned memory grew about 3 GiB an hour on 26 Nov. |
| `omlxRestartSamples` | 3 | Consecutive samples over the trigger before the watcher asks for the restart. | The lead's choice. |
| `omlxRestartRoomGiB` | 16 | Available memory the watcher needs before it asks for a restart (provisional). | Estimate: on 26 Nov 138 of 160 samples over the trigger had at least 16 GiB free. |
| `omlxRestartMinMinutes` | 30 | The shortest time between the end of one reactive restart and the next attempt. | The lead's choice. |

`verifyRunGiB`, `ciJobGiB` and `macosGiB` are provisional. The day line's
`peak_others_gib` shows whether their sum holds inside the others budget; it
cannot show that one verification run stayed within `verifyRunGiB`, because a
single run can pass its allowance while the total stays under 52 GiB. The
per-tree samples in the manager's sampler and the floor log are the evidence
for one run.

The `verify_memory` member of `eleven-m5.json` makes the budget bind at admission: a
verify slot admits a long-lane run only on a floor-record reading no older than 60 s,
judged by the record's `available_at` (the time the last successful read of memory
started; `at` moves on a failed read too), with available memory at least `floor_bytes` plus the repository's
bound, `repository_run_gib` (9 GiB for `elevenyellow/nodocom`) else `default_run_gib`
(equal to `verifyRunGiB`). Otherwise the run waits, printing one line that says memory
is under the floor plus the bound or one that says the reading is unread (missing,
unreadable, malformed, stamped after the current time or stale), and `--wait-limit` applies as for any wait.

### Why the floor is 10 GiB

The pinned model holds 175 of the host's 256 GiB, so an idle host has about 21 GiB
available. A 16 GiB floor left 5 GiB for every test, lint and CI run of the three
projects that share the host, and on 25 Nov it ended 47 workloads between 05:45 and
07:20 UTC. On 25 Nov the owner chose 10 GiB, the lead's recommendation, which leaves
about 11 GiB above the floor on an idle host.

The floor exists to act before the kernel's compressor fills and the watchdog
panics the host, as it did on 24 Nov. The fastest fall in available memory seen so far is about 39 GiB in one minute,
0.65 GiB a second, an average over that minute; a shorter burst can fall faster. At
its fast interval, `memory-floor` nominally needs about 11 s from the first sample
under the floor to SIGKILL: three samples 2 s apart (`floorSamples` x
`fastSampleSeconds`, 6 s) and a 5 s SIGTERM grace (`floorGraceSeconds`). That is
about 7 GiB at the fastest one-minute rate, so for a steady decline with an eligible
workload a 10 GiB floor leaves an estimated 3 GiB of margin where 16 GiB left 9.

The margin is an estimate, not a guarantee. A burst that drains more than 7 GiB in
under 11 s outruns it, and so does a fall with no eligible workload, one of at least
`floorMinTreeGiB` that frees enough to matter. The daemon also sleeps after each
sample, and it scans processes after each sample, so a scan slow under load adds to
the 11 s; peak sub-minute drain is unmeasured, and scan latency under load is named
by the `slow_reading` lines (see the memory floor below). If a
fall is ever seen that is faster than 39 GiB in one minute, or the reaction time
grows, raise the floor again in `memory-budget.nix`.

### How the numbers were measured

Read on 2026-11-24, with nothing restarted:

- Memory: `sysctl -n hw.memsize` printed 274877906944. `curl` of the server's
  `/health` showed `loaded_count` 1 and `final_ceiling` 206158430208.
- The server's footprint: `footprint -p <omlx-server pid> -f bytes
  --noCategories` printed `phys_footprint: 187360249992 B`. The pid is the one
  `launchctl print system/org.nixos.omlx` shows.
- Used and available memory: `vm_stat` (page size 16384) gave used 203.1 GiB and
  available 52.9 GiB, so everything but oMLX held 28.6 GiB (used minus the
  footprint above).
- Colima: `~/.colima/default/colima.yaml` has `memory: 8`.
- Jetsam priority: `launchctl print system/<label>` showed `jetsam priority =
  40` for oMLX, Colima, the console, `verify-pending` and the runners before
  this change, and 180 for `com.apple.fseventsd`. Those 40s are launchd's own
  band for the job, not the kernel's value: the helper read 180 from the
  kernel for the running oMLX.
- The 19 Nov kill: `/Library/Logs/DiagnosticReports/JetsamEvent-2026-11-19-002938.ips`
  lists oMLX at 174.82 GiB, then `dotnet` at 11.2 GiB, the VM at 7.63 GiB,
  `JarBird.Gateway.Tests` at 5.42 GiB and another `dotnet` at 4.34 GiB. Test
  processes of a CI job alone took 21 GiB.

"Others" is the memory used minus oMLX's own `phys_footprint`. The watcher counts
it only on samples with a model loaded and the footprint read. Each finished day
is one line of `~/.omlx/memory/memory-peaks.jsonl`: `peak_others_gib` against
`others_budget_gib` says whether the others budget held, and
`omlx_jetsam_priority` against `declared_jetsam_priority` says whether the
kernel held oMLX at or above the declared priority.
`~/.omlx/memory/memory-watch.json` holds today's
values so far.

Each sample also appends one line to `~/.omlx/memory/samples/<day>.jsonl`: the
used, available, wired, anonymous and compressed bytes, and, from a census no
older than 150 s, the system and process footprints, the unowned bytes and the
top owners. The files of the last 14 days are kept. The day's line in
`memory-peaks.jsonl` gains a `peak_<figure>_gib` and a `peak_<figure>_at` for
`sys_footprint`, `process_footprint`, `unowned`, `wired`, `anonymous`,
`compressions` and `verify` (for example `peak_unowned_gib` and `peak_unowned_at`),
the `peak_owners` of the day, `census_samples` (how many samples had a census) and
`records_since`, the day the records began, so an earlier line without them is
not a day with no peak. `peak_verify_gib` is the day's largest single verify-run
tree and `peak_verify_at` its time, and `verify_runs` is the verify runs read that day, except a run
whose peak is dated on another day. A run with no peak (no `tree_peak_bytes` or no `tree_peak_at`) is
counted in the day that reads it, so a nonzero `verify_runs` does not mean the day has a dated peak.
A run whose peak was before midnight and that the first sample after midnight reads
(a run that peaks at 23:58, ends at 00:03 and is first read by the 00:04 sample) is counted in the
finished day's line, not the new day's. A run whose peak is dated on another day and that is read later,
or that the first sample after midnight reads with a peak from neither day, is counted in no `verify_runs`:
it is in its `verify_run` event and its alert only.

### When you add a workload

1. Give it an allowance in `memory-budget.nix`. A VM gets a fixed memory flag
   read from that file, as Colima's `--memory` is, so its size cannot grow
   without changing the budget.
2. Keep `tests/test_memory_budget.py` green. It fails when the allowances exceed
   `othersBudgetGiB`; lower another allowance or the oMLX ceiling until it
   passes.
3. A new verification slot or CI runner is counted on its own: raise
   `verify_slots` in the host declaration or add the runner, and the budget
   counts one more of `verifyRunGiB` or `ciJobGiB`.
4. Update the table above.
5. Read the next day's line in `memory-peaks.jsonl`: `peak_others_gib` must stay
   under `others_budget_gib`.

### The memory floor

`memory-floor` is a root daemon (`KeepAlive`) that ends agent and CI workloads
when memory stays under `floorGiB`. It only ends a workload with a declared
owner: the agent user (`--agent-user`), whose processes count when their working
directory is under a worktree (`~/Projects/*/.worktrees/*`,
`~/.workbench/worktrees/*/*`) or a verification
run's temporary directory, or when it runs below a declared session program
(`claude`, `.claude-unwrapped`, `agy`, `codex`; `--agent-session`): the processes below the
session's child (the shell a tool call starts) are grouped as `agent:session:<pid>`
whatever their working directory, and a session's own processes are never
members of that session grouping (one inside a declared root still joins that
rooted workload). The CI runner accounts count too: a `Runner.Worker` starts a job's
workload. A process of any other user is never ended.

Protected, whatever its owner: pids 0 and 1, the oMLX server and everything it
started, each service process the host runs for the system, and any process
launchd started (its parent is pid 1 and its program is under `/System/`,
`/usr/libexec/`, `/usr/sbin/` or `/sbin/`, or is `/usr/bin/ssh-agent`), such as a
per-user `lsd`. A tree
below such a process is never a workload and never ended: an agent-user process
under it with its own working directory in a declared root is the root of its
own tree. The floor logs one `refused_root` line per such root, whatever its
size, the first time it sees it and again when it returns after leaving:
`refused_root reason=launchd_service owner= root_pid= root= processes=
tree_gib=`. A refused tree never holds a class back.

It samples available memory every `fastSampleSeconds` when it is under
`floorGiB` + `floorMarginGiB`, or fell by `floorFallGiB` since the last sample,
or is under the floor; otherwise every `slowSampleSeconds`. After
`floorSamples` samples in a row under the floor it ends workloads in a declared
class order: `agent_run` (unslotted agent runs), `verify_run` (runs holding a
verify slot, one tree per holder), `agent_session` (the declared session
programs, and a program a session starts itself rather than through its shell,
such as `caffeinate` or a tool server, with the tree below it) and `ci_job` (CI runner jobs), a larger tree first within a class. It
only ends trees that can help: trees under `floorMinTreeGiB` are passed over,
and while the trees of at least that size, added together and to available
memory, still leave memory under the floor, nothing is ended. A tree of a later
class waits while a tree of an earlier class is still present, for instance one
it signalled that has not left the process table yet; the next sample signals
that one again first. The wait holds whatever the earlier tree's size: a tree
under `floorMinTreeGiB` is never signalled, but it keeps every later class
waiting, so a CI job is not ended while a small agent session is still running
(the episode then logs `floor_unmet`). A tree that sits above another one (the shell
and `just` a session starts above a verify run) never holds that tree back. A
verify-slot holder started from a checkout outside every declared root, by a shell
that is no session, is still a `verify_run` tree (`agent:holder:<pid>`).
It signals the workload's processes with SIGTERM, deepest in the process tree
first (leaves first), waits `floorGraceSeconds`, and sends SIGKILL to what is
left, then reads memory again. If memory is still under the floor, it ends the
next in the order. A workload over
`runBoundGiB` is ended at once while memory is at or over the floor; under the
floor it waits like any later-class tree while an earlier-class tree exists.
When no workload
it may end would bring memory over the floor, it ends nothing and logs one
`floor_unmet available_gib=<n> largest_gib=<n>` line per episode (`largest_gib` is the largest
candidate, 0.0 with none), keeps it in its record, and the sampler sends one `floor_unmet`
alert. It logs again only when memory has been over the floor and a new episode starts.

The floor has a second trigger, pressure: the kernel ended oMLX three times while available memory
read 20 to 41 GiB, because the compressor had swollen. Each sample reads the compressor from the same
`vm_stat` output as available memory and the `unowned_bytes` of the census record (`--census-record`,
`/var/db/memory-watch/census.json`) when it is at most 150 s old; without a fresh census the compressor
counts alone. When that sum is over `floorPressureGiB` and the last pressure kill is at least
`floorPressureGapMinutes` old, the floor ends the first workload in the class order above (a larger tree
first within a class), under the same minimum-tree and earlier-class rules but without the sum that must
reach the floor. It ends at most one tree per sample, never oMLX or a process below it. The record's kill
entry carries `reason` `pressure` and `pressure_bytes`; the time of the last pressure kill is kept
in the record (`pressure_last_kill_at`), so a daemon restart keeps the gap.

A reading slower than `fastSampleSeconds` (available memory, the service list,
oMLX's pid, the process table or the verify-slot holder records) logs one
`slow_reading reading=<available|services|omlx_pid|table|holders> seconds=<n>` line and is
kept in the record (`slow_readings`, the count, and `slow_reading_recent`, the last
entries); it changes no decision.

Each kill is one line:

```
<time> memory_kill reason=<floor|run_bound|runaway> owner=<user> workload=<agent:dir|agent:session:pid|ci:user:pid|ci:user:orphans|runaway:tree:pid|runaway:command> root_pid=<pid> root="<command>" processes=<n> tree_gib=<size> available_before_gib=<n> available_after_gib=<n> signals=<term|term+kill> [runaway_by=<tree|command> bound=<n>] [class=<agent_run|verify_run|agent_session|ci_job>] local_processes=<n>
```

The workload key is percent-encoded (`/` and `:` kept), so a directory name with a
space or a newline stays on one line. `class` is the ended workload's class. A `reason=runaway` kill (more than 1000 signallable agent-user processes in one tree or on one command line, ended whatever memory reads) has `runaway_by=<tree|command> bound=1000` in place of `class` (`tree` for one tree, rooted at its topmost ancestor, and `command` for processes sharing one exact command line, rooted at the lowest pid), because it spans workloads; the record's `runaway_kills` counts such kills beside `kills`.
`local_processes` is the number of agent-user processes with a cwd in a declared
root that the kill leaves running, counted on a table read for that kill and
without the ended tree, protected pids, other users and cwds outside every root;
it counts a launchd-started process in a root, which the floor refuses to root a
tree at, and each verify-slot holder process wherever its working directory is. A daemon logs one `floor_start classes=agent_run,verify_run,agent_session,ci_job`
line when it starts, before anything else. The `memory-floor ci-order` verify
check anchors on the first `floor_start` line and is met when no
`reason=floor` `class=ci_job` kill in the following seven days has
`local_processes` above 0.

It lands at once in the root daemon's `/var/log/memory-floor.log`, and within a
minute in `~/.omlx/logs/memory-watch.log`, where the owner's sampler writes it:
the root daemon writes no path the agent user can write, so it cannot write the
watcher log itself. The daemon keeps its record at
`/var/db/memory-watch/floor.json` (the kill count, the last fifty kills and
oMLX's priority); the sampler reads it, queues one `memory_kill` alert for each
new kill, and sends it through the owner's alert settings.

A gate also holds oMLX's start: the serve script runs `memory-floor gate`
before it decrypts the key, and the gate waits, polling every
`fastSampleSeconds`, while available memory is under `floorGiB`. It only reads
memory and signals nothing, so a serving oMLX is never held, and launchd's
`KeepAlive` still owns the relaunch.

launchd ignores the `JetsamProperties` key in the oMLX plist: `launchctl print
system/org.nixos.omlx` shows `jetsam priority = 40` and `jetsamproperties
category = daemon` while the plist carried 100, and launchd takes a daemon's
priority from the category in the sealed
`/System/Library/LaunchDaemons/com.apple.jetsamproperties.Mac.plist`, whose
entries are Apple's labels. That 40 is launchd's own band for the job, not the
kernel's value for the running process. So the plist no longer carries the key,
and `memory-floor` sets `omlxJetsamPriority` on the running pid with
`memorystatus_control`, which needs root. It sets it on the first sample and
after each relaunch, so a changed `omlxJetsamPriority` needs a restart of
`memory-floor` only, and oMLX gets it without a restart.

The kernel ends the lowest band first, and a process nobody manages sits in its
default band, 180 (`JETSAM_PRIORITY_DEFAULT`), as the agents' test workers do.
`memory-floor` therefore only raises: it sets the priority when the kernel's
value is below `omlxJetsamPriority` and never lowers a higher one, which it logs
once per pid as `jetsam_priority_kept`. `memory-floor` refuses a declared value
outside 181 to 210, the highest band the kernel accepts. Each set logs the
value before it, the declared one and the value read back right after it
(`jetsam_priority ... from=180 to=190 after=190`). Sources:
[the bands](https://github.com/apple-oss-distributions/xnu/blob/f6217f891ac0bb64f3d375211650a4c1ff8ca1ea/bsd/sys/kern_memorystatus.h#L45-L84),
[the order jetsam ends them in](https://github.com/apple-oss-distributions/xnu/blob/f6217f891ac0bb64f3d375211650a4c1ff8ca1ea/bsd/kern/kern_memorystatus.c#L6497-L6551)
and [the set validation](https://github.com/apple-oss-distributions/xnu/blob/f6217f891ac0bb64f3d375211650a4c1ff8ca1ea/bsd/kern/kern_memorystatus.c#L3080-L3101).

The record keeps the priority the kernel holds after the sample's set (the value read back
right after it, or the value read at the start of the sample when nothing was set), and counts how
often it found the value below the declared one again after a successful set
(`omlx_priority_resets`). The read-back in the log line shows the set took; a record value under the
declared one means the kernel did not keep the raise. The sampler puts the record's value in
`omlx_jetsam_priority`, so the day line shows whether the kernel kept it, and queues
`jetsam_priority_unset` when the call failed or the resets are above zero, and
`jetsam_priority_mismatch` when the value differs from the declared one, whatever the resets count.
That record is the only source: the sampler never reads launchctl's `jetsam priority` field (it showed
40 while the kernel held 190), so a missing record, or one naming another pid, leaves the day line's
`omlx_jetsam_priority` null, which `omlx-memory-day` does not judge.

### Unowned memory

The `memory-census` daemon runs as root every minute and runs `footprint -a --sysFootprint
--noCategories` (only root can read every process's footprint). It replaces
`/var/db/memory-watch/census.json` (directory `0755`, file `0644`) and logs to
`/var/log/memory-census.log`.

Unowned memory is the `sys_footprint` of that report minus footprint's own `total footprint`, and may
be negative. The watcher never adds up the processes' footprints itself, because that double-counts
shared memory such as Postgres shared buffers. Each record carries `census_seconds`, the time
`footprint -a` took. A report with a non-empty `errors` list (processes whose read failed) is kept when it
has both totals and at least one process: the record carries `skipped_reads`, the number of errors, and
the sample line `census_skipped_reads`. The unowned figure then includes the skipped processes' footprint,
so it reads higher. A report with no totals or no process is an incomplete census: it records an `error`
and no figure, and so does a timeout, a failed run or output that is not parseable.

A census record with an `error` is an unread census: the unowned and top-owner figures stay null, never 0. After
two samples in a row found one (each census record counted once, by its `at`, and only within 150 s of the sample), the watcher queues one `census_unread` alert for the episode, naming the census's
error, the live process count per user (every user) and the five command lines held by the most processes (values of credential arguments and `NAME=value` words redacted), all from one
`ps -axwwo user=,pid=,args=` listing (a failed listing is said in the alert; `footprint` is never run for it). The
episode ends at the next census that reads, and a later run of two alerts again.

Each sample line also ends with `events`, what changed since the previous sample. `ram_disk_attached` and
`ram_disk_detached` come from `hdiutil info -plist` (the `ram://` images, named by their whole disk and
size, so a disk replaced at the same device by one of another size is a detach and an attach).
`vm_started` and `vm_stopped` come from the pid in Colima's own `~/.colima/_lima/colima/vz.pid`, counted while
that pid is a live process: other Virtualization processes are not Colima's. `ci_job_started` and
`ci_job_ended` come from the `Runner.Worker` pids of `ps -axwwo pid=,args=`, and `floor_kill` from the new
entries of the floor record. `verify_started` and `verify_ended` come from the live `verify-slot run`
local processes of that listing (not a remote run through `ssh`), and `verify_run` (when the slot was
held, from `held_from` to `held_until`, with `tree_peak_bytes` and `tree_peak_at`) from
the lines the verify-slot history gains. `verify-slot run` and `build-slot run` read their command's tree
with `footprint` 5 s after it starts and then every 30 s while it runs (one read never overlaps the next) and
write the largest reading into their history line, so a run shorter than 5 s records no peak and a peak
between two reads can be missed. A run started inside an already-sampled run starts no sampler: its line
carries a null peak and `tree_peak_outer` true, and the outer run's peak covers its tree. A peak before midnight read after it stays out
of both days. The first sample of a source records a baseline and no event, and a
source that could not be read changes nothing. A CI job or a RAM disk that starts and ends between two samples
is not recorded, because those are read as a snapshot each minute.

### Reactive restart

Unowned memory does not come back until oMLX restarts, so the watcher restarts it when the
growth is real and the server is idle.

- Trigger: the fresh census's unowned memory plus the compressor is over
  `omlxRestartTriggerGiB`. A sample over it adds one to the streak, a sample at or under it ends the
  episode, and a sample without a fresh census holds the streak and keeps the episode. A streak whose
  last fresh over sample is more than 15 minutes old is zeroed, so a stale reading never restarts oMLX.
- Episode: one restart per episode. The attempt is due once the streak reaches
  `omlxRestartSamples` and the episode has not restarted oMLX yet.
- Room: available memory under `omlxRestartRoomGiB` defers the attempt.
- Gap: a restart less than `omlxRestartMinMinutes` after the last restart's end (the time the
  gate returned) defers the attempt.
- Gate: the watcher runs `omlx-restart --reactive`. It reads the API key like the server does, asks
  the authenticated `/api/status` for `active_requests` and `waiting_requests`, and restarts only
  when both are zero and no model but the pinned one is loaded or loading. It sends the key only
  after `lsof` gives the pid and uid of each listener on port 8000 and
  `ps -o uid=,comm= -p <pid>` shows every one is this account's `omlx-server`, the name `pkill -x`
  matches (lsof's own name for the server is the kernel's `Python`, so it does not decide), because another
  account could answer `/health` there while oMLX is down. A ps that fails or a pid that has left defers.
  A server that is gone before the signal is a deferral, not a restart. Every state it cannot read defers. It never
  uses `--now`, never reloads a held plist, and leaves the `.restart-needed` marker untouched.
- Outcomes: a restarted or interrupted outcome ends the episode and sends `omlx_restarted` once. A
  deferred or failed one is only recorded, and the next due sample tries again.
- State: `~/.omlx/memory/omlx-restart.json`, apart from the watcher's own state. It is saved
  before the gate runs, so a run stopped after the gate may have signalled is recorded as
  interrupted and never signals twice; the gap then counts from the later of the next sample and
  the gate's start plus its 120-second timeout. A lock file beside it makes overlapping samples
  take turns.
- Records: `~/.omlx/memory/omlx-restarts.jsonl` holds one line per attempt.
- Card: a restart that keeps deferring for 24 hours queues one card in the state's outbox (the span,
  the reasons with their counts and the last figures). With `--card-repo fagenorn/nix-config` the watcher
  raises it through `gh`: it files one issue marked `<!-- agent:omlx-restart-deferred v1 -->`, or reuses
  the open one, and posts one `decision` owner-action on it, which the console inbox shows. Nothing acts
  on the answer; closing the issue or answering it lets the next day of deferral raise a new card. The
  daemon has the same `PATH` (gh and git first, from `owner-job-path.nix`) and `HOME` as `suite-upkeep`
  and no token or sops secret: `gh` reads its own login. A card `gh` cannot raise stays in the outbox
  and is retried every minute, with one stderr line in the watch log.
- Log: every attempt adds one `omlx_restart outcome=<outcome> available_gib=... unowned_gib=...
  compressor_gib=... reason=...` line to `~/.omlx/logs/memory-watch.log`.

### Alerts

Alerts go to the owner's Telegram bot. The owner sets it up on the console page:
the panel opens from the Alerts button at the top of the page and offers Find
chats, Send test and the on/off switch. It writes `~/.config/host-alerts/telegram.json` (mode `0600`, owned by the
owner) with `enabled`, `bot_token` and `chat_id`.

When the file is unreadable, too open or incomplete, or when Telegram does not
accept the post, the alert goes to `~/.local/state/host-alerts/alerts.log`, the
error is logged in `~/.omlx/logs/memory-watch.log`, and the watcher exits 3 on
every sample until the alert is sent. With `enabled` false, alerts are recorded
in the alerts log only.

When the file does not exist, alerts are not configured: the watcher holds its
alerts, logs `host alerts are not configured` once a day and exits 0, with or
without an alert to send. A held alert older than 24 hours is dropped with one
line in the alerts log, and the queue keeps the newest held alert of each kind
per day. A restart alert is held the same way. When the file appears, the
watcher sends one summary of the held alerts (counts per kind since the oldest
kept), not the backlog. An alert that failed while the file existed (Telegram
down, or the file refused) is never dropped or merged: it is retried until sent.

The kinds:

- `jetsam`: the kernel's memory killer ended oMLX.
- `low_memory`: available memory fell under `floorGiB` while a model was loaded
  (once per episode).
- `fseventsd_restarted`: `fseventsd-trim` restarted fseventsd.
- `fseventsd_held`: fseventsd was over its limit again inside the restart
  interval and was left running.
- `fseventsd_restart_failed`: the restart's kill failed, so fseventsd stays over
  its limit (once per episode).
- `memory_kill`: `memory-floor` ended an agent or CI workload; one alert per kill.
- `floor_unmet`: memory stayed under `floorGiB` and `memory-floor` had no
  workload it may end that would bring it over (once per episode).
- `jetsam_priority_unset`: `memory-floor` could not set oMLX's kernel jetsam
  priority, or the value did not hold after a set (once per episode).
- `jetsam_priority_mismatch`: the kernel priority the floor record read for oMLX differs from
  `omlxJetsamPriority`; the text names both values (once per episode, closed by a matching reading).
- `unowned_memory`: unowned memory passed `unownedAlertGiB` (once per episode).
- `verify_tree`: a verify run's whole process tree passed `verifyAlertGiB`; one
  alert per run, sent once its history line is read, naming its command
  (assignment values redacted), repository and peak.
- `omlx_restarted`: the watcher restarted oMLX, or a restart it began was interrupted
  (once per episode).

### CPU use

Each watch sample also records where the host's CPU went (`agent_tools.hosts.omlx_cpu_watch`). The
sample line (`samples/<day>.jsonl`) gains `user_pct`, `system_pct` and `idle_pct`, the shares of the
host's cumulative CPU ticks (read through `host_statistics`, so no process starts) that passed since the
previous sample, which makes them the exact average over the minute. They add up to 100, with `nice` time
counted as user. The line also gains `top_cpu`, the ten busiest processes from
`ps -axwwo pid=,%cpu=,comm=` as `{name, pid, pct}`, busiest first. `%cpu` is the kernel's decaying average over
about a minute, a share of one core (a process on four cores shows about 400), and `name` is the last path
component of `comm`, cut to 60 characters.

The shares are null on the first sample, on the sample after a reboot (a count lower than the last one, which
a wrap of the 32-bit counts also gives) and when the ticks
cannot be read; `top_cpu` is null when `ps` fails. Neither is a failed reading: the sample is still
recorded and exits 0. The state keeps the last counts in `cpu_ticks_seen` across days.

The day line (`memory-peaks.jsonl`) gains `peak_user_pct`, `peak_system_pct` and `peak_idle_pct`, each with
its `_at`, the first sample that held it (the idle peak is the day's highest idle share, its quietest minute),
and `peak_cpu_processes`, the day's ten largest `{name, pid, pct, at}`, each `(name, pid)` at its largest.
The peaks and the list reset at the day rollover.

### Python start-ups

The `python-starts` daemon (`omlx-memory-watch starts`) runs as root and counts the python processes that start,
under the name of each one's parent executable (the last component of its executable path and nothing else, so no argument, `argv[0]` included, is published). Every 250 ms it
reads the kernel process table (sysctl `KERN_PROC_ALL`, so no process starts) and counts each python (a `comm`
beginning `python`, a leading dot ignored so a nix wrapper counts) whose pid and start time it has not seen: a pid seen twice counts once, and a pid reused with
a new start time counts again. It counts only a process that started at or after the poller's own start, so a
restart (a switch or a crash) never counts the live table as new starts; it counts from nothing on disk, but a restart keeps the finished minutes the record already holds. Each minute it
replaces `/var/db/memory-watch/starts.json` (mode 0600, owned by the owner's account, `--owner`) with the last ten finished minutes, each `{minute, partial, by_parent}`
(`partial` for the minute the poller started in, for a minute the poll skipped over, where only the survivors count, and, after a gap of more than a minute without a successful poll, for the minute before the gap and the minute after it), and logs to `/var/log/python-starts.log`.

The watch's sampler (`--starts-record`) folds each finished minute newer than the last one it folded, so a minute
counts once. The sample line gains `python_starts` and `python_starts_by_parent`; the day line gains
`peak_python_starts` with `peak_python_starts_minute` and `top_start_parents` (that minute's five largest parents),
and `starts_minutes_covered` (the folded minutes that are not `partial`: how much of an hour the poller saw). A fully observed minute with no start sets the peak at 0, so a quiet day shows a peak of 0 and a day nothing covered shows none.
A record more than 150 s old, a missing one and one that is not JSON are stale: the sample's figures are null,
nothing is folded and the day's `starts_stale_samples` rises.

The count is a floor. A python that lives less than one poll (250 ms) is never seen. A minute in which the poller
was down, including the restart gap of a switch, has no entry: it shows as uncovered in `starts_minutes_covered`,
not as zero starts. A minute from before midnight that the sampler reads only after the rollover, or one of a day after the one being summarized, is in the sample's
figures, in no peak and no coverage of the day it is not of. The poller's own CPU share shows in `top_cpu`.

### What makes fseventsd grow

`fseventsd` is the macOS file-event daemon. `fseventsd-trim` runs as root every
minute, reads its `phys_footprint`, and restarts it when it passes 4 GiB, at most
once an hour (`fseventsdRestartMinutes`). Over the limit again inside that hour
it does not restart it and the `fseventsd_held` alert is sent. It writes the
size to `/var/db/memory-watch/fseventsd.json`, and the watcher puts the largest
in the day line as `peak_fseventsd_gib`. A restart is safe: launchd runs it with
`KeepAlive`, so it comes straight back, and its clients rescan.

Its jetsam priority, 180, is the kernel's default band and below oMLX's 190, so
under memory pressure the kernel ends fseventsd before oMLX. That is why a
growing fseventsd is ended before the model is.

What was read, re-read on 2026-11-24 with the same read-only commands
(`launchctl print system/com.apple.fseventsd`, `sudo -n /usr/bin/footprint -p
<pid> -f bytes --noCategories` and `find ~/Projects -name node_modules`):

- `phys_footprint: 5210544 B` at 10.5 h after the lead's restart, with 149
  `node_modules` directories and 116 worktree directories present. At 11.7 h
  it read `phys_footprint: 6504904 B` (peak 11796936 B) with 160 and 121.
- The lead's reading was 17.7 GB after 35 h and 10 MB after the restart.
- `JetsamEvent-2026-11-20-002944.ips` lists fseventsd as the largest process,
  at 51.53 GiB.
- Diagnostic reports exist for the 22 Nov `disk writes` and the 23 Nov `cpu usage`
  resource limits.
- About 110 `fsevent_add_client` registrations a minute came from command-line
  clients (`claude` among them).
- `/System/Volumes/Data/.fseventsd` held 2.1 GB.

The directory count is not the cause: the same directories were present at 5 MB
and at 51 GiB. So no exclusion is applied. An exclusion changes which paths are
indexed or logged, not fseventsd's buffering for each client. The trim's
record and `peak_fseventsd_gib` date the next growth, which is what to compare
with the clients running then.

## Background load

`background-load.nix` states the load that nothing on this host uses (issue 1790). Spotlight is left on: the
activation runs no `mdutil` command.

### audiomxd and configd

`background-load.nix` states, for each of the two daemons, `{ cause; share_pct; stop; routed; follow_up; }`, and
writes the statement to `/etc/memory-watch/background-load.json`. A `stop` is a command and the activation runs it
(its stop lines are built from the statement's non-null `stop`s, so a stated stop is a stop that runs); with no
`stop`, `routed` says where the stop went (`security-service`, `product-component` or `not-found`) and `follow_up`
is the issue that carries it.

Both entries are `not-found`, routed to #2443, from the investigation on 2026-12-08 (root `log show`, root `top`):

- `audiomxd` is a SIP-protected Apple system daemon (`csrutil status`: enabled), so the host cannot unload it.
  Its log shows one loop: `audioaccessoryd died`, then `UpdateAudioState ... failed to start XPC: kUnexpectedErr
  (No user logged in)`, then `TargetUserSession, but no console user?`, in bursts of about five a minute. That is
  too few events to explain a core, and the host has no console user. Highest earlier reading: 70.7% of one core.
- `configd` is a SIP-protected Apple system daemon too. Its log shows ordinary en1 traffic only (a DHCP renew about
  every fifteen minutes, IPv6 RDNSS expiry, an Apple80211 bind and close about every eight minutes) and no
  SCDynamicStore client loop. Highest earlier reading: 43.9% of one core.

Neither daemon was spinning when root `top` and the logs were read (both outside the top 40 processes), so the
spin under a delivery's load was not caught, and the stop is not known. `/bin/ps -axwwo pid=,%cpu=,comm=`, the CPU
reader's source, reads real shares on this macOS (checked on 2026-12-08 under load: python3 100.5, a .NET compiler
100.0); the `ps` first on a shell's PATH is the Nix `procps` one, which reads 0.0 for every process, so a manual
check names `/bin/ps`. #2443 carries both.

### Spotlight

Spotlight (`mds`, `mds_stores`) stays on, and its CPU share is not yet established. The earlier quiet-minute
reading may not have seen `mds` and `mds_stores` at all. The memory watch's per-minute `top_cpu` runs as the
owner. Before an `mds` or `mds_stores` figure goes to the owner, its first day line must show a non-zero CPU
figure for at least one root process, such as `configd`; without one the reading cannot be trusted. No Spotlight
share is stated here as measured.

## Daily proof run

`proof-run.nix` declares the `org.nixos.proof-run` daemon. At 06:00 each day, as the owner, it runs
`proof-run daily` for the delivery engine: when the platform repository's `main` tip is not yet
proven, it resets the fixture project, files its fixed issue and delivers it with the real model.
Nothing starts it at load or activation, so a switch spends no run. Its output goes to
`~/Library/Logs/proof-run.log`; the attempt and proven records are in `~/.agents/state/engine`.

To start a run at once, from a reset fixture, whatever `main` did:

    proof-run now --platform-repo fagenorn/nix-config --branch main --fixture fagenorn/engine-fixture --fixture-branch main

## Lock bumps

The console runs a lock bump pass for the fixture project every ten minutes. It reads the proven
revisions in `~/.agents/state/engine/proven.jsonl` and offers each to `fagenorn/engine-fixture` as one
pull request that it merges once the required checks are green. Its record is
`~/.agents/state/console/lock-bumps.json` and its `console: lock_bump ...` lines are in
`~/Library/Logs/agent-console.log`. Which projects get bumps is a separate decision of the owner.

## Retiring a model

Deleting a `models` entry stops its download and its declared settings, but leaves
its weights on the host: delete `~/.omlx/models/<directory>` (the repository name
after the slash, or the admin UI's directory) by hand, then apply the change with
`omlx-restart --now` when the server may pause. Its entry in `model_settings.json`
is left as the admin UI keeps it.

Run `nix build --no-link .#checks.aarch64-darwin.omlx-adapter` for the portable
adapter/configuration tests, then `just build eleven-m5` for the host. The restart
gate and the declaration (the pin, the memory guard and the restart wiring) are
covered by `tests/test_omlx_restart.py` and `tests/test_omlx_declaration.py` in
Agent Workflow Tests. CI builds
the corresponding x86_64-linux check as part of the required Nix Eval job. The
check uses the pinned oMLX flake input and immutable real Qwen template, parsing
the real schema and executing the real Anthropic endpoint to engine preflight.
GPU inference is covered separately by deployed Claude-shaped smoke requests.

After a Homebrew update, incompatible patches require checking upstream before
regenerating or removing them. Three patches are applied: the GLM fix tracks
upstream PR4644 (kept while `GLM-5.3-Flash-Abliterated-MLX-4bit` remains on disk),
the effort patch is the local compatibility change for nix-config issue410, and
the SSE patch adds `no-transform` to `Cache-Control` on streaming responses.
All three were last checked against oMLX 0.8.9 (pinned formula) and 0.8.10.dev2,
which still need all three.

## Host declaration and `prepare`

A short command's entry in `home/common/agent-skills/host-declarations/eleven-m5.json` may carry a
`prepare` argv that `verify-slot` runs before the command's bound (ADR-delivery-049). The declaration
carries one for nix-config's `just lint` (`just lint-tools`) and `just conformance`
(`just conformance-tools`), so each builds its tools in a build slot before its bound starts, and the
bound covers only the command. It landed in a second change (issue 2690), after the reader that accepts
it was switched on and every branch had taken it in, because an older reader (an installed platform
`verify-slot`, or an engine checkout copy from before that change) refuses a declaration with `prepare`.
