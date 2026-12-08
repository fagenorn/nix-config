---
area: Project contract
budget: 200 lines
---

# Project contract

Project contract is how a repository tells the agent skills everything project-specific. A project authors one contract, every command reads it through one resolved snapshot, and adoption moves a repository onto a platform version.

## Language

**Adoption**:
Moving a repository onto a platform version by planning and then applying a set of file moves, rewritten links and generated projections, and, for a project with a devenv lock, the platform lock entry, the conformance workflow and the required Conformance check. Adoption plans first and edits nothing without an answer.
_Avoid_: onboarding

**Deprecation**:
A platform-manifest entry naming a project file or key that a newer platform version no longer accepts, with its successor and the migration that converts it.

**Fleet preflight**:
The read-only check `just switch` runs between the build and the activation, judging every **Fleet registry** project with the tree's resolver against the tree's platform manifest; any project that cannot run on it stops the switch, and there is no force flag (ADR-project-contract-011).

**Fleet registry**:
The per-host list of the projects the agent tooling manages. Verification passes and the guard's compiled policy both read it.
_Avoid_: project list

**Lock bump**:
The one change that moves a project to a **Proven revision**: its platform lock entry, any migration that revision requires and the regenerated projections. The console service opens one lock bump pull request per project and revision with the forge credential of its adoption pull requests, merges it on green required checks with no owner approval, closes it when a newer proven revision arrives and files one nix-config issue for a red one and raises one decision card for each cause that keeps refusing a project; only the fixture project gets bumps so far.
_Avoid_: platform upgrade, lock update

**Migration**:
One pure, named executor the platform manifest lists, which rewrites a checkout in place from one contract shape to the next.
_Avoid_: upgrade script

**Never-rise check**:
The conformance check that runs each enforcer on the merge base and on the branch head and fails when a rule's violation count rises. The baseline is computed on every run and has no raise path (ADR-project-contract-017).
_Avoid_: ratchet, baseline file

**Platform manifest**:
The versioned JSON file the platform ships, listing its deprecations and migrations. A project's contract schema version is checked against it.

**Platform package**:
The one flake package nix-config publishes for Linux and macOS, holding the agent commands, the standards directory and the platform manifest. A project's CI fetches it and every host installs the same build; every merge to main is a revision (ADR-system-005), and it ships the Python and .NET commands side by side while areas move (ADR-system-007).
_Avoid_: platform bundle

**Platform command**:
A command the platform defines once under one id, which every ResolvedProject carries in `bindings.commands`; in project schema 2 a contract entry under the same id replaces it, and in project schema 3 such an entry is refused (ADR-project-contract-010, ADR-project-contract-013).
_Avoid_: built-in command, default command

**Platform constant**:
A contract value that is the same in every project, which project schema 3 leaves out of the contract and the resolver fills into the ResolvedProject; a schema-3 contract that authors one is refused (ADR-project-contract-013).
_Avoid_: default, built-in setting

**Pre-pull-request verification**:
`workflow.verification_before_pull_request` is an optional list of declared command ids that the delivery programs run before a pull request exists, instead of `workflow.verification`; the pull request's required checks gate landing. When it is absent or null, the programs run `workflow.verification` as before. Every id must be a declared command and the list must not be empty. While it is set, every step of the delivery programs that runs tests is told these commands by name instead of the full verification, before and after the pull request exists, and a clean landing sync that changes none of the pull request's files runs none.
_Avoid_: smoke verification

**Production rules**:
The optional `production` section of a project contract: the commands, key files and MCP tools that change the project's production, the routes that only read it, and the release profile through which a change is allowed, or the declaration that the project has no production. A contract without the section has no production rules, which is not the same as declaring no production. A rules section may name one of its changing commands as its console activation, the command the console's Activate runs (ADR-system-004).
_Avoid_: deploy rules, production config

**Project contract**:
The authored `.agents/project.json` of a repository: its tracker, branches, commands, paths, release profiles and production rules. Policy lives here and is never defaulted.
_Avoid_: project config, settings

**Projection**:
A file generated from the contract or its instruction source, such as an agent's entry file. A projection is regenerated, never hand-edited.
_Avoid_: generated file

**Proven revision**:
A nix-config `main` revision whose real-model run on the fixture project ended green: `engine deliver`, built at that revision, delivered the fixed issue to `done`, its pull request merged and its issue closed. `proof-run` records each one in `~/.agents/state/engine/proven.jsonl`; only a proven revision is offered to projects.
_Avoid_: green revision, verified revision

**Removal**:
The step of a platform version that deletes a deprecated surface once its migration has run. A removal is announced as a deprecation first.

**ResolvedProject**:
The one retained snapshot that `resolve-project resolve` prints: the contract with every path made absolute and every command addressed by id. Every command and skill reads it and never the contract file.
_Avoid_: snapshot, config

**Unknown binding**:
A member of `bindings.workflow` or `bindings.workflow.orchestration` that the installed platform does not know, taken as an optional binding of a newer platform. The resolver ignores it and names it in a warning. An unknown member anywhere else is refused.
_Avoid_: unknown key
