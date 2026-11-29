# ADR-delivery-027 — A run reaches an engine update at a step boundary

Issue 2056. A continued run read its own `procedure/` copy against the active commands, so an engine update that gave a command a new outcome refused every open run with `unmapped_outcome`, mid-landing, with nothing written. An update now reaches a run only at a step boundary, and every piece of a run is either pinned at its start or re-read, with the ledger recording each change.

| Piece | Pinned or re-read | Rule |
| --- | --- | --- |
| The procedure copy and its prompts (`<run>/procedure/`) | Pinned at the run's start | A continue keeps the copy while it passes `engine check` against the active commands. When the active commands refuse it, the copy is migrated to its source: a root run's is the `--procedures` directory, a child run's is its parent's current copy. |
| The command outcome contract (`command_verdicts.json`) and the command code | Re-read: the code of the engine process that runs | The check above runs against them. A run never carries the contract or the code it started with. |

A migration needs the source to pass the checks a new run's set passes, caps included, and the run's ledger to replay through the source's procedure to the same pending action. It then records `procedure_migrated {from, to, changed}` (the sha256 of each copy's `SHA256SUMS`; each `<procedure>/<step>` whose `on` differs), keeps the old copy as `procedure-<from digest>/` and copies the source in as `procedure/`; the event is written first as the swap's intent, and a continue that finds the last event's `to` differing from the copy's digest finishes the swap from the staged `.procedure-next/`. Neither the kept copy nor the event is invalidated; housekeeping sweeps them with the run directory. A later migration replaces both again.

Rejected: a run that carries the command outcome contract or the command code it started with. Pinning only `command_verdicts.json` lets the copy pass its check while the active command code prints the new outcome (`closed` from `landing pull`), which faults mid-landing after the run has done work. Pinning the code means holding the old store path alive and running commands from it, and from source there is no store path.
