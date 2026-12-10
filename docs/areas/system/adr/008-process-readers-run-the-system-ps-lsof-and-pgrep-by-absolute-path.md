# ADR-system-008 — Process readers run the system `ps`, `lsof` and `pgrep` by absolute path

- **Status:** accepted
- **Decided in:** #2576

## Context

The claude-code package puts a procps `ps` first on `PATH`. It is built without setuid, and on darwin it drops the first letter of the state column: a lone `S` or `T` prints blank, `Ss` prints `s`. A process table read through that `ps` loses a stopped process, because its row has too few words, and lists a zombie whose state carries a flag as live. Children of a Claude Code session are niced, so there the misread is a flagged zombie listed as live (`ZN` read as `N`), not a blank row. P3 of `docs/standards/agent-helpers.md` told every outside executable to run by its name on `PATH`, which is what let the package's `ps` shadow the system one in every session and every engine step.

## Decision

- **D1, one home.** `agent_tools.system.process_programs` holds `PS`, `LSOF` and `PGREP`, each an absolute path fixed when the module is imported. On darwin they are `/bin/ps`, `/usr/sbin/lsof` and `/usr/bin/pgrep`. On Linux each is the first existing path among `/run/current-system/sw/bin/<tool>`, `/usr/bin/<tool>` and `/bin/<tool>`, else the last candidate, so a read through a missing program fails and its caller reads the table as unread.
- **D2, the readers.** `engine_stop`, `engine_strays`, `console/manager_check`, `console/peer` and `project_contract/host_readiness` run those constants. Nothing looks the tool up on `PATH`.
- **D3, the rule.** `tests/test_process_programs_by_path.py` scans every module under `python/` and refuses a list or tuple argv whose first element is the literal `ps`, `lsof` or `pgrep`, and any `which` of those names. It checks itself against a planted module. P3 carries the exception.
- **D4, absolute literals stay allowed.** The scan refuses names, not paths, so a module that spells `/bin/ps` still passes.

## Listed, not changed

- Other tools the package may shadow are not known and not touched.
- Bare `ps` in `dotnet/Console/SessionRegistry.cs` and `dotnet/Claims/LandOwner.cs` (ADR-system-007 is replacing the Python, so the .NET path keeps reading the `PATH` `ps` until its own change).
- Bare `ps` in the test helpers `tests/process_liveness.py` and `tests/test_engine_slots.py`, outside `python/`.
- The `--lsof` argument defaults of the verification modules, and the `--ps` and `--cpu-ps` defaults of `memory_floor` and `omlx_memory_watch`, which are already absolute paths.

## Consequences

- `slot_ancestry` (#2561) carries its own `PS = "/bin/ps"`. Pointing it at `process_programs.PS` is the follow-up once #2561 is on `main`; the scan allows its literal meanwhile, so `main` stays green whichever lands first.
- In an environment with none of the Linux candidates, every process read fails and the engine treats it as an unread table.
