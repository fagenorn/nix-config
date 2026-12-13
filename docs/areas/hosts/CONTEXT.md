---
area: Hosts
budget: 200 lines
---

# Hosts

Hosts covers what each machine runs for the agents: the pinned Claude Code binary and its generated settings, the account launcher, the local cache proxy and the launchers on the path.

## Language

**Account binding**:
The recorded choice of which account profile a project runs under, kept in a per-user table. `claude` no longer reads it at launch: a new session starts under the console's profile choice (ADR-hosts-008). The commands that record it go in a later change, which supersedes ADR-hosts-005.
_Avoid_: account mapping

**Account profile**:
A directory under `~/.claude-accounts/profiles/` used as the Claude config directory for one account. The login is the profile's own, while settings, skills and plugins link to the shared ones. The launcher creates it with `claude-account add`, and the console creates it through that same command when the owner adds an account on the page (ADR-console-024). The owner removes it on the console page after typing its name; the console signs it out first and deletes it with `claude-account rm` (ADR-console-026).
_Avoid_: account

**Build slot**:
One of the host's `build_slots` (the host declaration's count; none declared means no bound; eleven-m5 declares 4, one per heavy process like its four verify slots, to be lowered if the memory floor or the runaway rule fires), a `flock` on `slot-<i>.lock` in the host directory `/tmp/agent-build-slots` that every account shares. A heavy start (an engine run's heavy command step, the step's processes only, `verify-slot run --build`, `fail-proof`, and an agent session of a repository the host declaration's optional `build_slot_wrapped_repositories` does not list, for its whole session, issue 2561) holds one and exports `AGENT_BUILD_SLOT=<file>:<descriptor>`, which only a descendant that kept the locked descriptor can use, so another process that reads the value gains nothing; the kernel frees the slot when the holder and every descendant that kept the descriptor have ended, so a killed holder's surviving work keeps it. Waiters are granted slots in arrival order: each announces its arrival, then takes a numbered `ticket-<12 digits>.lock` in the same directory under `queue.lock` stamped with it, and only the first waiter in line (live first, then arrival) takes a free slot, so a waiter is never passed by a later one. The contract's recipes that build or test (`just build`, `test`, `test-files`, `test-touched`, `test-proof`, `agent-workflow-tests` and `agent-tools-dotnet-build`) hold one per call through `build-slot run`, waiting at most 600 s and exiting 75 with nothing run when none frees; a nested start inherits it through the passed descriptor, a host with no `build_slots` is unbounded, and the nightly and CI-only recipes are outside the bound. `build_slot_wrapped_repositories` lists the `owner/repo` projects whose recipes take their own slot (eleven-m5: fagenorn/nix-config), so their agent sessions hold none; the `_github-runner-*` accounts' CI jobs take no build slot and stay unbounded. A process under a whole-run holder that hands nothing down (the engine installed before 2493) takes no second slot: when nothing was inherited and the environment carries no `AGENT_BUILD_SLOT_HANDED`, `build_slot.take` yields no slot if a process above the caller has a slot file of the directory open and locked (`agent_tools.hosts.slot_ancestry`). It reads the kernel's process and descriptor tables first, and a name no ancestor holds open is no holder. Only when the tables cannot be read (a sandboxed shell) does the name decide: `AGENT_BUILD_SLOT` names a regular `slot-<i>.lock` of the directory that is locked now, which is how an agent session's shell sees an engine-held slot (the Bash tool closes the descriptor and keeps the variable; issue 2561), so a leftover that inherited the name is then admitted while that slot is locked. With neither it answers false. The 2493 engine sets that marker on everything it starts, so it can only force admission and nothing readable lets another process skip it (issues 2447, 2492 and 2511, ADR-delivery-042). On a host whose declaration states `memory_budget_gib` (eleven-m5: 30) (the pool switch: nothing reads its figure) the slots are a pool of 12 files whose first waiter starts when live free memory is 8 GiB above the floor and no start came in the last 10 s, instead of by count, the long lane's non-CI `verify-slot` runs draw on the same pool, and the `_github-runner-*` accounts stay outside it on `verify_slots` and `verify_memory` (issues 2638 and 2787, ADR-delivery-051).
_Avoid_: agent slot (a session's slot in one run's directory), verify slot (one command's slot)

**Cache proxy**:
A loopback pass-through from Claude Code to the Anthropic API. It forwards requests unchanged and can keep idle conversations' caches warm, reorder a subagent's prefix or report limit readings to the console (ADR-hosts-007).
_Avoid_: gateway, relay

**Command table**:
The list in the agent-tools Nix library that maps each launcher name on the path to the Python module it runs, or to `dotnet` for a .NET `agent-tools` subcommand. The build import-checks every module in it.

**Keepalive ping**:
A replay of an idle subagent conversation's last request with one output token, sent by the cache proxy to refresh its prompt cache entry before it expires.
_Avoid_: heartbeat

**Launcher**:
A small store-built executable on the path that runs one agent-tools command in the pinned Python environment, or through the .NET `agent-tools` with its code-loading variables cleared.
_Avoid_: wrapper

**Limit sensing**:
The cache proxy's off-by-default reading of each response's unified rate-limit headers and each request's account and session, reported to the console as a limit reading (ADR-hosts-007).
_Avoid_: quota polling

**Prefix reorder**:
The cache proxy's rewrite of a subagent's first user message so that sibling subagents share one cacheable prefix. Every other request passes through untouched.
