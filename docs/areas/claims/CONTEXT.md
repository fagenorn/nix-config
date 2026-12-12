---
area: Claims
budget: 200 lines
---

# Claims

Claims keeps concurrent deliveries from colliding. It holds the race-safe state written as comments on forge issues: who is delivering an issue, who may land, what the owner is asked, and which issues block which. `forge-claim` (the claim, land-lock and owner-action commands) is a .NET command: its `"dotnet"` row in `lib/agent-tools.nix` runs the platform's .NET `agent-tools` executable, as do the engine, the batch runner and the land-lock adapter.

## Language

**Abandoned claim**:
A claim idle for 72 hours (no renewal, push or pull request activity). The next status or acquire of another holder releases it (an `abandoned` end, then `released=abandoned`); a holder's own claim is never released this way.
_Avoid_: expired claim

**Blocking edge**:
A recorded dependency between two issues, stored through the forge's native dependency endpoints instead of prose. An issue with an open blocker is not grabbable.
_Avoid_: dependency note

**Claim**:
A marker saying one holder is delivering one issue on one branch. It stays live while the holder renews it and ends when released or landed. It may also name the session that holds it and that session's sprint.
_Avoid_: lock, reservation

**Decision prompt**:
An owner-action marker that carries questions a batch needs the owner to answer, each with tick boxes. A fully ticked prompt waits for a run to read it.

**Early takeover**:
Taking a live claim over at once, without the 72 hours' wait, because its holder is a session of this host that provably no longer runs (this host's session registry, read whole, holds no running record of it) and the taker is a manager of the same sprint. A batch claim records its runner's process and is read the same way, and a stale claim that records no process is read gone when no running session of this host holds it. Anything that cannot be proved keeps the wait. The takeover reports the claimed worktree's uncommitted edits and never discards them.
_Avoid_: steal, forced release

**Handover**:
Retired by issue 2644: a claim parked `stopped=<stop>` is now held like any other: the ordinary takeover rule applies to it (`forge-claim acquire` answers `held_by` unless the same-host, same-sprint holder is provably gone, which takes it over as `holder-gone`). Parking (`forge-claim park`, cleared by the run's own renew) stays, though no code reads the `stopped=<stop>` mark now, because it is the one trace on the forge, readable from any host, that the holder stopped for the owner's decision instead of going silent, while the run journal recording the stop is local to its host. It was giving a live claim to a fresh run of the same issue without a manual release, because the run that holds it stopped for the owner's decision and marked its claim `stopped=<stop>` (`forge-claim park`). The taker must be on the holder's host and in the claim's sprint; no session or process is read, and a claim that is not marked, or is another host's or sprint's, stays held. The handover ends the claim (`end` reason `handover`, `successor`, `sprint`) and the taker's claim records `took`. The stopped run's own renew on a continue removes the mark, so a run continued first keeps its claim.
_Avoid_: release, steal

**Land lock**:
The single claim-like lease a delivery must hold to merge into the integration branch, so that two deliveries do not land at once. It is acquired with a wait and released after the merge; waiters register and a free lock goes to the one that has waited longest. A delivery holds it as a lease from the moment its pull request is green and, when needed, approved until its merge; the lease beats, and a holder whose beats stop for 3 minutes or that holds past 40 minutes loses it to the first waiter and waits again at the back. A release holds it too, from its fixed head until it has merged into the default branch, so that no delivery lands meanwhile; a release or a batch train holds it without a lease.
_Avoid_: merge lock

**Marker**:
Race-safe machine state held in an issue comment whose first line is an HTML comment naming an `agent:` kind and its key-value fields. Among live markers of one kind the smallest comment id wins.
_Avoid_: bot comment

**Owner-action marker**:
A marker that asks the owner to do something and carries a reason and tick boxes. The owner answers by ticking, and the next call honours the tick.
_Avoid_: owner ask

**Stale claim**:
A claim whose holder stopped renewing it for 24 hours. It asks nobody: the status call answers `stale`, posts no owner-action marker and withdraws one posted before, and only an early takeover ends it before it is abandoned.
_Avoid_: dead claim
