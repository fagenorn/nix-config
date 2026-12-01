# ADR-delivery-031 — A batch's runs hold the batch's agent slots

- **Status:** accepted
- **Decided in:** issue 2063
- **Extends:** ADR-delivery-018

## Context

ADR-delivery-018 bounds the live agent sessions per root run: its slots are the files of `slots/` under the root run's directory, so two root runs on one host each hold their own slots. `engine batch` (issue 2063) runs one `engine deliver` process for each issue of a batch, each issue a root run of its own, and the host must still run no more sessions at once than it declares.

## Decision

- D1. `engine deliver <n>` takes the internal flag `--batch <dir>`. With it, every agent session of the run, child runs included, takes its slot from `slot-0.lock` to `slot-<count-1>.lock` in `<dir>/slots/` (mode 0700), not from the root run's directory. The count is the host's declared engine slots, as before. The flag is the batch's own and `engine batch` is its only caller.
- D2. The files keep every other rule of ADR-delivery-018 (D6 to D8): an exclusive non-blocking `flock` on a descriptor the engine opens and closes itself, taken only for an agent step, with one `host-slot` wait recorded in the waiting run's ledger. A killed process frees its slot at once, so the files are never cleared.
- D3. The reload exec after an engine update passes `--batch` on, so a reloaded run keeps the batch's slots. A continued run is given the flag again by its caller.
- D4. A deliver without the flag is unchanged: it holds the slots of its own root run's directory.

## Considered options

- **A host-wide slot directory.** Rejected as in ADR-delivery-018: the bound stays per root run, and a batch is the one group that shares it.
- **Ledger child runs of a batch root run, which would share the root's slots with no flag.** Rejected for the reasons of issue 2063: a ledger child takes the root's issue, inputs and holder, and `find_runs` hides child runs.

## Consequences

- Without the flag a continued run would silently take its own slots and the batch would exceed the declared count; the flag must reach every deliver and reload of a batch's child.
- A batch directory's slot files are left behind with the directory until a sweep removes it.
