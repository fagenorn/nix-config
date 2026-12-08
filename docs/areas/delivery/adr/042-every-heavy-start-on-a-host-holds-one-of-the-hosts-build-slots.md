# ADR-delivery-042 — Every heavy start on a host holds one of the host's build slots

- **Status:** accepted
- **Decided in:** issue 2447

## Context

Two engine runs of different issues, under different accounts, each ran their own builds, and the verify slots (ADR-delivery-014) bound single commands, not a whole run. ADR-delivery-018 rejected a host-wide slot directory because the bound was per root run, and a batch's runs share the batch's directory (ADR-delivery-031). Nothing bounded how many builds a host ran at once across sprints and projects, and the lead decided on 8 Dec 2026 that the engine's slot enforces that bound.

## Decision

- D1. The host declaration may carry `build_slots`, a plain int of 1 or more. A host that declares none has no build bound. eleven-m5 declares 2.
- D2. The build slots are `slot-<i>.lock` in one directory for the host, `/tmp/agent-build-slots` (`BUILD_SLOT_DIR` is the test seam), made with mode 1777 and files 0666 so every account shares them. A slot is an exclusive non-blocking `flock` on a descriptor the holder never lets a child inherit, so the kernel frees it when the holder dies. The files are never cleared: the next holder overwrites the token.
- D3. The holder writes a random token into the slot file and exports `AGENT_BUILD_SLOT=<file>:<token>` to its descendants. A descendant counts as already holding the slot only while that file is still locked and still contains that token, so a nested start takes no second slot and cannot deadlock against its parent, and the token of a dead holder grants nothing.
- D4. With every slot taken a start calls its wait callback once, polls every 0.2 seconds and calls its waited callback once when it gets one. A start given a wait limit that runs out raises `NoBuildSlot` and runs nothing.
- D5. Every heavy start on a host holds one build slot: `engine deliver` for its whole walk, and `verify-slot run --build` and `fail-proof` for their run. A plain `verify-slot run` takes none, so a CI job on the host cannot deadlock against an engine run that holds a slot while it waits for that job.

## Considered options

- **Plain `verify-slot run` as the build bound.** Rejected: eleven-m5's CI runners and the engine's own verify step run through it, so a run holding a slot while it waits for CI would deadlock against its own job, and a verify slot bounds one command, not a build.
- **A host-wide agent-slot directory.** Rejected: it counts sessions, not builds, and undoes the per-run session bound of ADR-delivery-018 and ADR-delivery-031, which still holds.

## Consequences

- This amends ADR-delivery-018's rejected host-wide directory for builds only; the agent slots stay per root run.
- A run holds its slot through review, CI and landing waits, so with two slots two runs waiting on CI keep a third out.
- There is no FIFO among build waiters, so a waiter can be overtaken repeatedly.
- A start that does not opt in, such as a hand-run trial without `--build`, takes no slot.
